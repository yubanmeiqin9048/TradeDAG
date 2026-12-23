"""
本机工作台正式装配：一个时钟、一套传输与同一 SQLite 工作单元。
"""

from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, OperationalError
from threading import Event, Lock, Thread
from typing import Literal

from fastapi import FastAPI

from api.application import create_app
from api.web import mount_web
from app.assembly import assemble
from app.data_directory import DataDirectory
from app.events import ChangeFeed
from app.plugin_admin import PluginAdmin
from app.plugin_api import PluginDescriptor, SystemClock
from app.plugin_api.market import MARKET_CAPABILITY_ID, MarketCapability
from app.plugin_api.sources import SOURCES_CAPABILITY_ID
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from app.plugins import CapabilityRegistry, ManagedMarketReader, PluginManager
from contracts.boundaries import UntrustedBoundary, UntrustedFailure
from contracts.common import BEIJING, Clock, Rejected
from contracts.workbench import ServiceStatus
from diagnostics import logger
from diagnostics.writer import workbench_logs
from execution_rules.terminal import WorkbenchTerminal
from factors.builtin_formulas import BUILTIN_FORMULAS
from market.service import MarketService
from market.updates import MarketUpdates
from sources.service import MultiSourceService, SourcePluginEntry
from storage.backups import Backups
from storage.database import FormatError, WorkbenchDatabase
from storage.execution import ExecutionStore
from storage.settings import Settings
from storage.sources import SourceStore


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


def _is_database_busy(exc: OperationalError) -> bool:
    return (getattr(exc, "sqlite_errorcode", 0) & 255) in (SQLITE_BUSY, SQLITE_LOCKED)


def _worker_failure_status(
    worker: str, previous_state: str, failure: UntrustedFailure
) -> tuple[Literal["limited", "failed"], str]:
    if isinstance(failure, Rejected):
        if previous_state != "limited":
            logger.warning("worker.rejected", worker=worker, error_code=failure.problem.code)
        return "limited", "本次动作被拒绝，下周期重新核对"
    if isinstance(failure, OperationalError):
        if _is_database_busy(failure):
            if previous_state != "limited":
                logger.warning("worker.busy", worker=worker)
            return "limited", "数据库暂时被锁，下周期读取最新状态"
        logger.exception("worker.failed", worker=worker)
        return "failed", "数据库异常，后台任务已停止，请检查现场"
    logger.exception("worker.failed", worker=worker)
    return "failed", "后台任务异常停止，请检查现场"


@contextmanager
def open_workbench(
    directory: Path,
    *,
    port: int,
    clock: Clock | None = None,
    plugins: tuple[PluginDescriptor, ...] | None = None,
    plugin_directory: Path | None = None,
    plugin_store_root: Path | None = None,
    capabilities: CapabilityRegistry | None = None,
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
        db = WorkbenchDatabase.open(directory) if any(directory.iterdir()) else WorkbenchDatabase.initialize(directory)
        db = replace(db, on_change=feed.publish, synchronous=synchronous)
        stack.enter_context(workbench_logs(directory))
        settings = Settings(db)
        plugin_manager = PluginManager(
            settings,
            clock,
            capabilities=capabilities,
            plugins=plugins,
            directory=plugin_directory,
            install_root=plugin_store_root,
        )
        stack.callback(plugin_manager.close)
        sources = MultiSourceService(clock, db, _build_source_entries(plugin_manager), store=SourceStore())
        stack.callback(sources.close)
        stack.callback(plugin_manager.drain)
        stack.callback(sources.stop_accepting)
        attached_market = plugin_manager.single_capability(MARKET_CAPABILITY_ID)
        if isinstance(attached_market, ManagedMarketReader):
            market = MarketService(clock, attached_market, source=attached_market.plugin_id)
        elif isinstance(attached_market, MarketCapability):
            selected_market = plugin_manager.active_selection(MARKET_CAPABILITY_ID)
            source_id = selected_market if isinstance(selected_market, str) else ""
            market = MarketService(clock, attached_market, source=source_id)
        else:
            market = MarketService(clock, reader=None, source="")
        stack.callback(market.drain)
        terminal = WorkbenchTerminal(
            db, clock, plugin_manager.single_capability(TERMINAL_CAPABILITY_ID), store=ExecutionStore()
        )
        stack.callback(terminal.close)

        def capability_observation(capability_id: str) -> tuple[datetime, bool] | None:
            if capability_id == SOURCES_CAPABILITY_ID:
                return sources.observation
            if capability_id == MARKET_CAPABILITY_ID:
                return market.observation
            if capability_id == TERMINAL_CAPABILITY_ID:
                return terminal.observation
            return None

        services = assemble(db, clock, sources, market, terminal)
        workflows, watchlists, execution = services.workflows, services.watchlists, services.execution
        ledger, account, formulas, collection, orchestrator = (
            services.ledger,
            services.account,
            services.formulas,
            services.collection,
            services.orchestrator,
        )
        stack.callback(workflows.close)
        market_updates = MarketUpdates(market, db)
        market_updates.bind(execution.market_demands, execution.consume_market_update)
        stack.callback(market_updates.close)
        with db.write() as tx:
            for builtin in BUILTIN_FORMULAS:
                if formulas.store.get_definition(tx, builtin.formula_id) is None:
                    formulas.store.save_definition(tx, builtin)
        workflows.recover()
        execution.recover()
        workflows.prune_expired_details(clock.now())
        last_prune_day = clock.now().astimezone(BEIJING).date()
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
                failure_status: tuple[str, str] | None = None

                def record_failure(failure: UntrustedFailure) -> None:
                    nonlocal failure_status
                    failure_status = _worker_failure_status(name, workers[name].state, failure)

                with UntrustedBoundary(on_failure=record_failure, catch_system_exit=False) as boundary:
                    outcome = action()
                    checked_at = outcome if isinstance(outcome, datetime) else None
                    if outcome == "idle":
                        state, reason = "idle", "暂无核对任务"
                if boundary.failure is not None:
                    assert failure_status is not None
                    state, reason = failure_status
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
            nonlocal last_prune_day
            now = clock.now()
            today = now.astimezone(BEIJING).date()
            if today != last_prune_day:
                workflows.prune_expired_details(now)
                last_prune_day = today
            execution.settle_simulated_sessions(now)
            if (
                execution.has_simulated_work()
                or collection.lifecycle_due(now)
                or execution.resource_retry_due(now)
                or collection.tracking_due(now)
            ):
                reconciliation_wake.set()
            workflows.tick(now)
            execution.expire_due_plans(now)
            market_updates.tick(now)
            workflows.dispatch_queued_events(now)
            return now

        def reconcile() -> datetime | Literal["idle"] | None:
            orchestrator.retry_simulated_plans()
            lifecycle = collection.run_lifecycle(clock.now())
            tracking = collection.tracking_due(clock.now())
            if not (tracking or execution.has_pending_work()):
                return "idle" if lifecycle is None else lifecycle.checked_at
            retry_first = tracking and execution.resource_retry_due(clock.now())
            if tracking and not retry_first:
                orchestrator.collect()
            orchestrator.retry_authorized_plans()
            if retry_first:
                orchestrator.collect()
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
            watchlists=watchlists,
            formulas=formulas,
            ledger=ledger,
            account=account,
            execution=execution,
            orchestrator=orchestrator,
            sources=sources,
            market=market,
            backups=Backups(db, settings),
            calendar=market,
            clock=clock,
            plugins=PluginAdmin(plugin_manager, capability_observation),
            feed=feed,
            worker_status=worker_status,
            reconcile=collection.reconnect,
            port=port,
        )
        mount_web(app, Path(__file__).resolve().parents[1] / "web" / "static")
        app.state.market_updates = market_updates
        logger.info("workbench.ready")
        yield app
