"""
本机工作台正式装配：一个时钟、一套传输与同一 SQLite 工作单元。
"""

from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, Connection, OperationalError
from threading import Event, Lock, Thread
from typing import Any, Literal

from fastapi import FastAPI

from app.data_directory import DataDirectory
from app.plugin_api import Plugin, SystemClock
from app.plugin_api.market import MARKET_CAPABILITY_ID
from app.plugin_api.sources import SOURCES_CAPABILITY_ID
from app.plugins import PluginManager
from app.terminal_bridge import TerminalBridge
from app.workbench import assemble
from contracts.common import Clock, Rejected
from execution_rules.store import initialize_schema as execution_schema
from execution_rules.terminal import WorkbenchTerminal
from factors.service import initialize_tables
from management.web import mount_web
from management.workbench_api import create_app
from management.workbench_events import ChangeFeed
from management.workbench_forms import ServiceStatus
from market import source_store
from market.market import EltdxMarket
from market.service import MarketService
from market.source_service import MultiSourceService, SourcePluginEntry
from portfolio.storage import initialize_schema as ledger_schema
from scheduler.store import create_tables
from storage.workbench import FormatError, WorkbenchDatabase
from storage.workbench_backups import Backups
from storage.workbench_revisions import install_change_tracking
from storage.workbench_settings import DEFAULTS, ConnectionId, Settings


def _schema(tx: Connection) -> None:
    initialize_tables(tx)
    create_tables(tx)
    ledger_schema(tx)
    execution_schema(tx)
    source_store.create_tables(tx)
    install_change_tracking(tx)


def _build_source_entries(plugin_manager: PluginManager) -> tuple[SourcePluginEntry, ...]:
    selected = plugin_manager.active_selection(SOURCES_CAPABILITY_ID)
    selected_ids = selected if isinstance(selected, tuple) else ()
    active_readers = plugin_manager.multiple_capabilities(SOURCES_CAPABILITY_ID)
    entries: list[SourcePluginEntry] = []
    for plugin_id in selected_ids:
        record = plugin_manager.record(plugin_id)
        plugin_name = record.name if record is not None else plugin_id
        reader = active_readers.get(plugin_id)
        digest = plugin_manager.config_digest(plugin_id)
        if reader is not None and digest is not None:
            entries.append(
                SourcePluginEntry(
                    plugin_id=plugin_id,
                    plugin_name=plugin_name,
                    reader=reader,
                    config_digest=digest,
                )
            )
            continue
        cap_status = record.capabilities.get(SOURCES_CAPABILITY_ID) if record is not None else None
        reason = (
            (cap_status.reason if cap_status is not None and cap_status.reason else None)
            or (record.reason if record is not None and record.reason else None)
            or "选股来源插件不可用"
        )
        entries.append(
            SourcePluginEntry(
                plugin_id=plugin_id,
                plugin_name=plugin_name,
                reader=None,
                config_digest=None,
                reason=reason,
            )
        )
    return tuple(entries)


def _market_limited_reason(manager: PluginManager) -> str:
    if manager.directory_error:
        return manager.directory_error
    active = manager.active_selection(MARKET_CAPABILITY_ID)
    if not isinstance(active, str):
        return "未选择行情插件，请在设置中选择兼容行情插件并重启"
    record = manager.record(active)
    if record is None:
        return "未找到所选行情插件，请确认源码目录存在后重启"
    cap = record.capabilities.get(MARKET_CAPABILITY_ID)
    if cap is not None and cap.reason:
        return cap.reason
    if record.reason:
        return record.reason
    return "行情插件当前不可用，请检查设置后重启"


def _market_status(manager: PluginManager, market: MarketService) -> ServiceStatus:
    if manager.capability_restart_required(MARKET_CAPABILITY_ID):
        return ServiceStatus(
            service="eltdx",
            state="limited",
            checked_at=None,
            reason="行情插件设置已保存，请重启工作台后生效",
        )
    if manager.single_capability(MARKET_CAPABILITY_ID) is None:
        return ServiceStatus(
            service="eltdx",
            state="limited",
            checked_at=None,
            reason=_market_limited_reason(manager),
        )
    evidence = market.observation
    if evidence is not None:
        checked, ok = evidence
        return ServiceStatus(
            service="eltdx",
            state="available" if ok else "failed",
            checked_at=checked,
            reason=None if ok else "最近读取失败",
        )
    return ServiceStatus(
        service="eltdx",
        state="unknown",
        checked_at=None,
        reason="尚无可验证的行情读取证据",
    )


@contextmanager
def open_workbench(
    directory: Path,
    *,
    port: int,
    clock: Clock | None = None,
    client: Any = None,
    plugins: tuple[type[Plugin], ...] | None = None,
    plugin_directory: Path | None = None,
    change_feed: ChangeFeed | None = None,
    scheduler_interval: float = 0.25,
    reconciliation_interval: float = 5.0,
    scheduler_wake: Event | None = None,
    synchronous: Literal["FULL", "NORMAL", "OFF"] = "FULL",
) -> Generator[FastAPI]:
    """
    仅空目录初始化；在目录独占期间装配真实服务，测试可传入插件类、时钟、唤醒信号与同步级别。
    """
    clock = clock or SystemClock()
    feed = change_feed if change_feed is not None else ChangeFeed()
    with ExitStack() as stack:
        directory = stack.enter_context(DataDirectory(directory)).path
        stack.callback(feed.close)
        if (directory / "manifest.json").exists():
            raise FormatError("备份不是运行现场，请先隔离恢复")
        if any(directory.iterdir()):
            db = WorkbenchDatabase.open(directory)
        else:
            db = WorkbenchDatabase.initialize(directory, _schema)
        db = replace(db, on_change=feed.publish, synchronous=synchronous)
        settings = Settings(db)
        plugin_manager = PluginManager(settings, clock, plugins=plugins, directory=plugin_directory)
        stack.callback(plugin_manager.close)
        stack.callback(plugin_manager.drain)
        sources = MultiSourceService(clock, db, _build_source_entries(plugin_manager))
        stack.callback(sources.close)
        market_status: Callable[[], ServiceStatus] | None
        if client is not None:
            market: MarketService = EltdxMarket(clock, client=client)
            stack.callback(market.drain)
            market_status = None
        else:
            attached_market = plugin_manager.single_capability(MARKET_CAPABILITY_ID)
            if attached_market is not None:
                market = attached_market
            else:
                market = MarketService(clock, reader=None, source="")
                stack.callback(market.drain)

            def _current_market_status() -> ServiceStatus:
                return _market_status(plugin_manager, market)

            market_status = _current_market_status
        terminal = WorkbenchTerminal(db, clock)
        terminal_bridge = TerminalBridge(plugin_manager, terminal, settings)
        stack.callback(terminal.close)

        def observation(kind: ConnectionId) -> tuple[datetime, bool] | None:
            return {"eltdx": market, "gushi": sources}[kind].observation

        services = assemble(db, clock, sources, market, terminal)
        workflows, execution = services.workflows, services.execution
        ledger, formulas, collection = services.ledger, services.formulas, services.collection
        stack.callback(workflows.close)
        workflows.recover()
        execution.recover()
        stop = Event()
        reconciliation_wake = Event()

        type Worker = Literal["scheduler", "reconciliation"]
        lock = Lock()
        workers: dict[Worker, ServiceStatus] = {}

        def worker_status() -> tuple[ServiceStatus, ...]:
            with lock:
                result = dict(workers)
            status = result["reconciliation"]
            if status.state == "failed":
                return tuple(result.values())
            checked_at, reason = collection.status_evidence()
            if reason:
                result["reconciliation"] = ServiceStatus(
                    service="reconciliation",
                    state="limited",
                    reason=reason,
                    checked_at=status.checked_at,
                )
            elif checked_at is not None:
                result["reconciliation"] = status.model_copy(
                    update={"state": "available", "reason": None, "checked_at": checked_at}
                )
            elif status.state == "available":
                result["reconciliation"] = status.model_copy(
                    update={"state": "unknown", "reason": "等待账户活动采集与核对"}
                )
            return tuple(result.values())

        def run_periodically(
            name: Worker, action: Callable[[], datetime | Literal["idle"] | None], seconds: float, wake: Event
        ) -> None:
            while not stop.is_set():
                wake.wait(seconds)
                wake.clear()
                if stop.is_set():
                    return
                state, reason = "available", None
                checked_at = None
                try:
                    outcome = action()
                    checked_at = outcome if isinstance(outcome, datetime) else None
                    if outcome == "idle":
                        state, reason = "idle", "暂无核对任务"
                except Rejected:
                    state, reason = "limited", "本次动作被拒绝，下周期重新核对"
                except OperationalError as exc:
                    if (getattr(exc, "sqlite_errorcode", 0) & 255) in (SQLITE_BUSY, SQLITE_LOCKED):
                        state, reason = "limited", "数据库暂时被锁，下周期读取最新状态"
                    else:
                        state, reason = "failed", "数据库异常，后台任务已停止，请检查现场"
                except Exception:  # noqa: BLE001 — 后台边界公开故障并停止，不重试不明异常或回显账户信息。
                    state, reason = "failed", "后台任务异常停止，请检查现场"
                next_status = ServiceStatus(
                    service=name,
                    state=state,
                    reason=reason,
                    checked_at=checked_at,
                )
                with lock:
                    previous = workers.get(name)
                    workers[name] = next_status
                if previous is None or (previous.state, previous.reason) != (next_status.state, next_status.reason):
                    feed.publish(("status",))
                if state == "failed":
                    return

        def tick() -> datetime:
            now = clock.now()
            if collection.lifecycle_due(now) or execution.resource_retry_due(now) or collection.tracking_due(now):
                reconciliation_wake.set()
            workflows.tick(now)
            execution.expire_due_plans(now)
            return now

        def reconcile() -> datetime | Literal["idle"] | None:
            lifecycle = collection.run_lifecycle(clock.now())
            tracking = collection.tracking_due(clock.now())
            if not (tracking or execution.has_pending_work()):
                return "idle" if lifecycle is None else lifecycle.checked_at
            retry_first = tracking and execution.resource_retry_due(clock.now())
            if tracking and not retry_first:
                collection.collect()
            execution.retry_authorized_plans()
            if retry_first:
                collection.collect()
            return lifecycle.checked_at if lifecycle is not None else None

        for name, action, seconds in (
            ("scheduler", tick, scheduler_interval),
            ("reconciliation", reconcile, reconciliation_interval),
        ):
            with lock:
                workers[name] = ServiceStatus(service=name, state="unknown", reason="尚未执行周期任务", checked_at=None)
            wake = reconciliation_wake if name == "reconciliation" else (scheduler_wake or Event())
            if name == "reconciliation":
                execution.notify_authorized_plans = wake.set
                wake.set()
            worker = Thread(target=run_periodically, args=(name, action, seconds, wake), name="workbench-" + name)
            worker.start()
            stack.callback(worker.join)
            stack.callback(wake.set)
            stack.callback(stop.set)
        app = create_app(
            workflows=workflows,
            formulas=formulas,
            ledger=ledger,
            execution=execution,
            sources=sources,
            market=market,
            settings=settings,
            backups=Backups(db, settings),
            calendar=market,
            clock=clock,
            terminal=terminal_bridge,
            feed=feed,
            active_connections={name: settings.parameters(name) for name in DEFAULTS},
            observation=observation,
            worker_status=worker_status,
            reconcile=collection.reconnect,
            port=port,
            market_status=market_status,
        )
        mount_web(app, Path(__file__).resolve().parents[1] / "web" / "static")
        yield app
