"""
工作台插件能力热切换与运行态应用辅助装配：使用通用 Single/MultiCapabilitySlot 装配行情、选股来源与实盘终端路由。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Any, Literal

from fastapi import FastAPI
from tradedag_sdk.advice import ADVICE_CAPABILITY_ID
from tradedag_sdk.market import MARKET_CAPABILITY_ID, MarketCapability
from tradedag_sdk.sources import SOURCES_CAPABILITY_ID
from tradedag_sdk.terminal import TERMINAL_CAPABILITY_ID
from tradedag_sdk.types import Clock

from tradedag.advice import AdviceResponseStore, AdviceRouter, AdviceService
from tradedag.backtest import BacktestService, CanvasReplayManager
from tradedag.http import create_app, mount_web
from tradedag.kernel.errors import FormatError
from tradedag.kernel.tx import UnitOfWork
from tradedag.market import HistoricalMarketCache, MarketHistoryCacheStore, MarketRouter, MarketService, MarketUpdates
from tradedag.platform import Backups, ChangeFeed, DataDirectory, StorageCluster, workbench_logs
from tradedag.plugin_host.admin import PluginAdmin
from tradedag.plugin_host.admin import TerminalSessionStatus as PluginTerminalSessionStatus
from tradedag.plugin_host.manager import ManagedMarketReader, PluginGenerationHandle, PluginManager
from tradedag.plugin_host.slots import (
    CapabilitySlotCoordinator,
    MultiCapabilitySlot,
    MultiSlotEntry,
    MultiSwapResult,
    SingleCapabilitySlot,
    SingleSwapResult,
    SlotResourceHooks,
    TradeSwitchGuard,
)
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.supervisor import WorkerSupervisor
from tradedag.sources import (
    MultiSourceService,
    SourceHistoryCacheStore,
    SourcePluginEntry,
    SourcePublicationService,
    SourceResponseStore,
    SourcesRouter,
)
from tradedag.trading.account.reconciliation import AccountCollection
from tradedag.trading.execution.service import create_execution_origin_store
from tradedag.trading.venues.terminal import TerminalSession, WorkbenchTerminal


@dataclass(frozen=True)
class BoundCapabilities:
    """
    已绑定到插件管理器的能力路由与热切换协调器集合。
    """

    sources: SourcesRouter
    market: MarketRouter
    advice: AdviceRouter
    terminal: WorkbenchTerminal
    coordinator: CapabilitySlotCoordinator
    bind_collection: Callable[[AccountCollection], None]


@dataclass(frozen=True)
class RuntimeStorage:
    """
    已独占锁定并初始化完成的工作台存储集群与本地历史缓存存储句柄。
    """

    directory: Path
    cluster: StorageCluster
    history_store: MarketHistoryCacheStore
    source_history_store: SourceHistoryCacheStore
    wal_sync: Literal["NORMAL", "OFF"]


def open_runtime_storage(
    stack: ExitStack,
    directory: Path,
    feed: ChangeFeed,
    synchronous: Literal["FULL", "NORMAL", "OFF"],
) -> RuntimeStorage:
    """
    锁定数据目录、打开三库存储集群与日志写入器，并按退出顺序登记释放回调。
    """
    locked_dir = stack.enter_context(DataDirectory(directory)).path
    stack.callback(feed.close)
    if (locked_dir / "manifest.json").exists():
        raise FormatError("备份不是运行现场，请先隔离恢复")
    cluster = StorageCluster.open(
        locked_dir,
        components=ALL_SCHEMA_COMPONENTS,
        initialize_if_empty=True,
        on_change=feed.publish,
        synchronous=synchronous,
    )
    stack.callback(cluster.close)
    wal_sync: Literal["NORMAL", "OFF"] = "OFF" if synchronous == "OFF" else "NORMAL"
    history_store = MarketHistoryCacheStore(locked_dir, synchronous=wal_sync)
    cluster.register_closer(history_store.close)
    source_history_store = SourceHistoryCacheStore(locked_dir, synchronous=wal_sync)
    cluster.register_closer(source_history_store.close)
    stack.enter_context(workbench_logs(locked_dir))
    return RuntimeStorage(locked_dir, cluster, history_store, source_history_store, wal_sync)


def bind_capability_slots(
    stack: ExitStack,
    plugin_manager: PluginManager,
    uow: UnitOfWork,
    clock: Clock,
    feed: ChangeFeed,
    reconciliation_wake: Event,
    *,
    source_store: SourceResponseStore | None = None,
    advice_store: AdviceResponseStore | None = None,
) -> BoundCapabilities:
    """
    基于通用单选/多选能力槽位构造选股来源、行情、仓位建议与实盘终端路由，并登记释放顺序到 ExitStack。
    """
    sources_ref: list[SourcesRouter] = []
    market_ref: list[MarketRouter] = []
    advice_ref: list[AdviceRouter] = []
    terminal_ref: list[WorkbenchTerminal] = []
    collection_ref: list[AccountCollection] = []
    resolved_advice_store: AdviceResponseStore | None = (
        advice_store
        if advice_store is not None
        else (source_store if isinstance(source_store, SourceHistoryCacheStore) else None)
    )

    def _build_source_entry(pid: str, name: str, cap: Any, _gen: PluginGenerationHandle) -> SourcePublicationService:
        return SourcePublicationService(
            clock,
            cap,
            plugin_id=pid,
            plugin_name=name,
            store=source_store,
        )

    def _build_sources_snapshot(
        entries: tuple[MultiSlotEntry[SourcePublicationService], ...],
        reused: Mapping[str, SourcePublicationService],
    ) -> MultiSourceService:
        plugin_entries = tuple(SourcePluginEntry(e.plugin_id, e.plugin_name, e.capability, e.reason) for e in entries)
        return MultiSourceService(
            clock,
            plugin_entries,
            store=source_store,
            existing_services=reused,
        )

    def _on_sources_swap(res: MultiSwapResult[SourcePublicationService, MultiSourceService]) -> None:
        if sources_ref:
            sources_ref[0].swap(res.snapshot, releases=res.releases, revoke_services=res.revoked_entries)

    def _build_market(pid: str, cap: Any, _gen: PluginGenerationHandle | None) -> MarketService:
        if isinstance(cap, ManagedMarketReader):
            return MarketService(clock, cap, source=cap.plugin_id)
        if isinstance(cap, MarketCapability):
            return MarketService(clock, cap, source=pid)
        return MarketService(clock, reader=None, source="")

    def _on_market_swap(res: SingleSwapResult[MarketService]) -> None:
        if market_ref:
            market_ref[0].swap(res.current, acquire=res.acquire, revoke_previous=res.revoke_previous)

    def _build_advice(pid: str, cap: Any, _gen: PluginGenerationHandle | None) -> AdviceService:
        record = plugin_manager.record(pid)
        plugin_name = record.name if record is not None else pid
        return AdviceService(
            clock,
            cap,
            plugin_id=pid,
            plugin_name=plugin_name,
            store=resolved_advice_store,
        )

    def _build_empty_advice() -> AdviceService:
        selected = plugin_manager.active_selection(ADVICE_CAPABILITY_ID)
        selected_id = selected if isinstance(selected, str) and selected else None
        if selected_id is None:
            return AdviceService(clock, reader=None, store=resolved_advice_store)
        record = plugin_manager.record(selected_id)
        plugin_name = record.name if record is not None else selected_id
        cap_status = record.capabilities.get(ADVICE_CAPABILITY_ID) if record is not None else None
        reason = (
            (cap_status.reason if cap_status is not None and cap_status.reason else None)
            or (record.reason if record is not None and record.reason else None)
            or "仓位建议插件不可用"
        )
        return AdviceService(
            clock,
            reader=None,
            plugin_id=selected_id,
            plugin_name=plugin_name,
            reason=reason,
            store=resolved_advice_store,
        )

    def _on_advice_swap(res: SingleSwapResult[AdviceService]) -> None:
        if advice_ref:
            advice_ref[0].swap(res.current, acquire=res.acquire, revoke_previous=res.revoke_previous)

    def _on_terminal_swap(res: SingleSwapResult[TerminalSession | None]) -> None:
        if not terminal_ref:
            return
        was_connected = bool(collection_ref and collection_ref[0].is_connected)
        terminal_ref[0].replace_session(res.current, revoke_previous=res.revoke_previous)
        if collection_ref:
            collection_ref[0].terminal_switched(available=(res.current is not None), was_connected=was_connected)
        if res.current is not None and was_connected:
            reconciliation_wake.set()
        feed.publish(("status",))

    sources_slot = MultiCapabilitySlot[SourcePublicationService, MultiSourceService](
        plugin_manager,
        SOURCES_CAPABILITY_ID,
        build_entry=_build_source_entry,
        build_snapshot=_build_sources_snapshot,
        resource_hooks=SlotResourceHooks(
            drain=lambda s: s.close(), has_in_flight=lambda s: s.has_in_flight, revoke=lambda s: s.revoke()
        ),
        unavailable_reason="选股来源插件不可用",
        observation_getter=lambda _: sources_ref[0].observation if sources_ref else None,
        on_swap=_on_sources_swap,
    )
    sources = SourcesRouter(sources_slot.current, releases=sources_slot.initial_releases)
    sources_ref.append(sources)
    stack.callback(sources.close)
    stack.callback(plugin_manager.drain)
    stack.callback(sources.stop_accepting)

    market_slot = SingleCapabilitySlot[MarketService](
        plugin_manager,
        MARKET_CAPABILITY_ID,
        build=_build_market,
        build_empty=lambda: MarketService(clock, reader=None, source=""),
        resource_hooks=SlotResourceHooks(
            drain=lambda s: s.drain(), has_in_flight=lambda s: s.in_flight > 0, revoke=lambda s: s.revoke()
        ),
        observation_getter=lambda _: market_ref[0].observation if market_ref else None,
        on_swap=_on_market_swap,
        switch_lock=sources.switch_lock,
    )
    market = MarketRouter(market_slot.current, acquire=market_slot.acquire_fn)
    market_ref.append(market)
    stack.callback(market.drain)

    advice_slot = SingleCapabilitySlot[AdviceService](
        plugin_manager,
        ADVICE_CAPABILITY_ID,
        build=_build_advice,
        build_empty=_build_empty_advice,
        resource_hooks=SlotResourceHooks(
            drain=lambda s: s.close(),
            has_in_flight=lambda s: s.has_in_flight,
            revoke=lambda s: s.revoke(),
        ),
        observation_getter=lambda _: advice_ref[0].observation if advice_ref else None,
        on_swap=_on_advice_swap,
        switch_lock=sources.switch_lock,
    )
    advice = AdviceRouter(advice_slot.current, acquire=advice_slot.acquire_fn)
    advice_ref.append(advice)
    stack.callback(advice.close)
    stack.callback(advice.stop_accepting)

    terminal_slot = SingleCapabilitySlot[TerminalSession | None](
        plugin_manager,
        TERMINAL_CAPABILITY_ID,
        build=lambda _pid, cap, _gen: TerminalSession(cap, clock),
        build_empty=lambda: None,
        resource_hooks=SlotResourceHooks(
            drain=lambda s: s.close() if s is not None else None,
            has_in_flight=lambda s: s.has_in_flight if s is not None else False,
            revoke=lambda s: s.revoke() if s is not None else None,
        ),
        trade_guard=TradeSwitchGuard(
            begin_switch=lambda s, wait: s.begin_switch(wait) if s is not None else True,
            resume_new_calls=lambda s: s.resume_new_calls() if s is not None else None,
            has_in_flight_trade=lambda s: s.has_in_flight_trade if s is not None else False,
        ),
        observation_getter=lambda _: terminal_ref[0].observation if terminal_ref else None,
        on_swap=_on_terminal_swap,
    )
    terminal = WorkbenchTerminal(uow, clock, terminal_slot.current, origin_store=create_execution_origin_store())
    terminal_ref.append(terminal)
    stack.callback(terminal.close)

    coordinator = CapabilitySlotCoordinator(
        plugin_manager, (sources_slot, market_slot, advice_slot, terminal_slot), shared_lock=sources.switch_lock
    )
    return BoundCapabilities(
        sources=sources,
        market=market,
        advice=advice,
        terminal=terminal,
        coordinator=coordinator,
        bind_collection=collection_ref.append,
    )


def mount_workbench_app(
    *,
    services: Any,
    bound: BoundCapabilities,
    storage: RuntimeStorage,
    history_cache: HistoricalMarketCache,
    market_updates: MarketUpdates,
    plugin_manager: PluginManager,
    supervisor: WorkerSupervisor,
    clock: Clock,
    feed: ChangeFeed,
    port: int,
) -> tuple[FastAPI, BacktestService]:
    """
    构造画布回放与历史回测服务、装配 FastAPI 应用并挂载静态构建目录与行情更新句柄。
    """
    replay = CanvasReplayManager(
        workflows=services.workflows,
        watchlists=services.watchlists,
        formulas=services.formulas,
        ledger=services.ledger,
        sources=bound.sources,
        market_history_cache=history_cache,
        clock=clock,
        calendar=bound.market,
        advice=bound.advice,
    )
    backtests = BacktestService(
        directory=storage.directory,
        synchronous=storage.wal_sync,
        workflows=services.workflows,
        watchlists=services.watchlists,
        formulas=services.formulas,
        ledger=services.ledger,
        sources=bound.sources,
        market_history_cache=history_cache,
        clock=clock,
        calendar=bound.market,
        advice=bound.advice,
        on_change=feed.publish,
    )
    app = create_app(
        workflows=services.workflows,
        watchlists=services.watchlists,
        formulas=services.formulas,
        ledger=services.ledger,
        account=services.account,
        execution=services.execution,
        coordinator=services.coordinator,
        sources=bound.sources,
        market=bound.market,
        advice=bound.advice,
        backups=Backups(storage.cluster.workbench, storage.cluster.settings),
        calendar=bound.market,
        clock=clock,
        plugins=PluginAdmin(
            plugin_manager,
            bound.coordinator.observation,
            terminal_status=lambda: PluginTerminalSessionStatus.model_validate(
                services.collection.terminal_session_status().model_dump()
            ),
        ),
        feed=feed,
        worker_status=supervisor.worker_status,
        reconcile=services.collection.reconnect,
        port=port,
        market_history_cache=history_cache,
        canvas_replay=replay,
        backtests=backtests,
    )
    mount_web(app, Path(__file__).resolve().parents[3] / "web" / "static")
    app.state.market_updates = market_updates
    return app, backtests


__all__ = [
    "BoundCapabilities",
    "RuntimeStorage",
    "bind_capability_slots",
    "mount_workbench_app",
    "open_runtime_storage",
]
