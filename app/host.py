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
from app.plugin_deps import DependencyManager
from app.plugin_packages import PluginPackageBackend
from app.plugin_sources import GitRunner
from app.plugins import CapabilityRegistry, ManagedMarketReader, PluginManager, PluginSwitchPlan
from backtest.replay import CanvasReplayManager
from backtest.service import BacktestService
from contracts.boundaries import UntrustedBoundary, UntrustedFailure
from contracts.common import BEIJING, Clock, Problem, Rejected
from contracts.workbench import ServiceStatus
from diagnostics import logger
from diagnostics.writer import workbench_logs
from execution_rules.session import TerminalSession
from execution_rules.terminal import WorkbenchTerminal
from factors.builtin_formulas import BUILTIN_FORMULAS
from market.historical_cache import HistoricalMarketCache
from market.service import MarketRouter, MarketService
from market.updates import MarketUpdates
from sources.publication import SourcePublicationService
from sources.service import MultiSourceService, SourcePluginEntry, SourcesRouter
from storage.backtests import BacktestStore
from storage.backups import Backups
from storage.database import FormatError, WorkbenchDatabase
from storage.execution import ExecutionStore
from storage.market_history import MarketHistoryCacheStore
from storage.settings import Settings
from storage.sources import SourceStore


def _is_database_busy(exc: OperationalError) -> bool:
    return (getattr(exc, "sqlite_errorcode", 0) & 255) in (SQLITE_BUSY, SQLITE_LOCKED)


_TERMINAL_SWITCH_WAIT_SECONDS = 1.0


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
    plugin_state_root: Path | None = None,
    package_backend: PluginPackageBackend | None = None,
    capabilities: CapabilityRegistry | None = None,
    dependency_manager: DependencyManager | None = None,
    git_runner: GitRunner | None = None,
    on_restart_requested: Callable[[], None] | None = None,
    auto_check_updates: bool = False,
    update_check_interval: float = 3600.0,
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
        wal_sync: Literal["NORMAL", "OFF"] = "OFF" if synchronous == "OFF" else "NORMAL"
        history_cache_store = MarketHistoryCacheStore(directory, synchronous=wal_sync)
        stack.callback(history_cache_store.close)
        backtest_store = BacktestStore(directory, synchronous=wal_sync)
        stack.callback(backtest_store.close)
        backtests_ref: list[BacktestService | None] = [None]
        stack.callback(lambda: backtests_ref[0].close() if backtests_ref[0] is not None else None)
        stack.enter_context(workbench_logs(directory))
        settings = Settings(db)
        plugin_manager = PluginManager(
            settings,
            clock,
            capabilities=capabilities,
            plugins=plugins,
            state_root=plugin_state_root,
            package_backend=package_backend,
            dependency_manager=dependency_manager,
            git_runner=git_runner,
            on_restart_requested=on_restart_requested,
        )
        stack.callback(plugin_manager.close)
        source_store = SourceStore()
        switch_lock = Lock()
        active_source_pubs: dict[str, tuple[int, SourcePublicationService]] = {}
        active_sources_order: list[tuple[str, ...]] = [()]
        active_market_state: list[tuple[str | None, int | None]] = [(None, None)]
        active_terminal_state: list[tuple[str | None, int | None]] = [(None, None)]

        def build_sources_snapshot(
            revoked_ids: frozenset[str] = frozenset(),
        ) -> tuple[MultiSourceService, tuple[Callable[[], None], ...], tuple[SourcePublicationService, ...]]:
            selected = plugin_manager.active_selection(SOURCES_CAPABILITY_ID)
            selected_ids = selected if isinstance(selected, tuple) else ()
            with switch_lock:
                previous_by_plugin = dict(active_source_pubs)
                next_by_plugin: dict[str, tuple[int, SourcePublicationService]] = {}
                reused_services: dict[str, SourcePublicationService] = {}
                entries: list[SourcePluginEntry] = []
                releases: list[Callable[[], None]] = []
                revokes: list[SourcePublicationService] = []
                for plugin_id in selected_ids:
                    record = plugin_manager.record(plugin_id)
                    plugin_name = record.name if record is not None else plugin_id
                    gen = plugin_manager.active_generation(plugin_id)
                    reader = gen.capability(SOURCES_CAPABILITY_ID) if gen is not None else None
                    if gen is not None and reader is not None:
                        prev = previous_by_plugin.get(plugin_id)
                        if prev is not None and prev[0] == gen.generation_id and plugin_id not in revoked_ids:
                            pub_service = prev[1]
                        else:
                            pub_service = SourcePublicationService(
                                clock,
                                db,
                                reader,
                                plugin_id=plugin_id,
                                plugin_name=plugin_name,
                                context=gen.config_digest,
                                store=source_store,
                            )
                            gen.add_resource_hooks(
                                drain=pub_service.close,
                                has_in_flight=lambda svc=pub_service: svc.has_in_flight,
                                revoke=pub_service.revoke,
                            )
                        reused_services[plugin_id] = pub_service
                        next_by_plugin[plugin_id] = (gen.generation_id, pub_service)
                        releases.append(gen.acquire())
                        entries.append(
                            SourcePluginEntry(
                                plugin_id=plugin_id,
                                plugin_name=plugin_name,
                                reader=reader,
                                config_digest=gen.config_digest,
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
                for plugin_id in revoked_ids:
                    prev = previous_by_plugin.get(plugin_id)
                    if prev is not None:
                        revokes.append(prev[1])
                active_source_pubs.clear()
                active_source_pubs.update(next_by_plugin)
                active_sources_order[0] = selected_ids
            service = MultiSourceService(
                clock,
                db,
                entries,
                store=source_store,
                existing_services=reused_services,
            )
            return service, tuple(releases), tuple(revokes)

        def build_market_service() -> tuple[
            MarketService, Callable[[], Callable[[], None]] | None, tuple[str | None, int | None]
        ]:
            entry = plugin_manager.single_capability_entry(MARKET_CAPABILITY_ID)
            if entry is None:
                return MarketService(clock, reader=None, source=""), None, (None, None)
            plugin_id, attached_market = entry
            gen = plugin_manager.active_generation(plugin_id)
            if isinstance(attached_market, ManagedMarketReader):
                svc = MarketService(clock, attached_market, source=attached_market.plugin_id)
            elif isinstance(attached_market, MarketCapability):
                svc = MarketService(clock, attached_market, source=plugin_id)
            else:
                return MarketService(clock, reader=None, source=""), None, (None, None)
            if gen is not None:
                svc_gen = gen
                svc_gen.add_resource_hooks(
                    drain=svc.drain,
                    has_in_flight=lambda s=svc: s.in_flight > 0,
                    revoke=svc.revoke,
                )
                return svc, svc_gen.acquire, (plugin_id, svc_gen.generation_id)
            return svc, None, (plugin_id, None)

        def build_terminal_session() -> tuple[TerminalSession | None, tuple[str | None, int | None]]:
            entry = plugin_manager.single_capability_entry(TERMINAL_CAPABILITY_ID)
            if entry is None:
                return None, (None, None)
            plugin_id, attached_terminal = entry
            gen = plugin_manager.active_generation(plugin_id)
            session = TerminalSession(attached_terminal, clock)
            if gen is not None:
                gen.add_resource_hooks(
                    drain=session.close,
                    has_in_flight=lambda s=session: s.has_in_flight,
                    revoke=session.revoke,
                )
                return session, (plugin_id, gen.generation_id)
            return session, (plugin_id, None)

        initial_sources, initial_source_releases, _ = build_sources_snapshot()
        sources = SourcesRouter(initial_sources, releases=initial_source_releases)
        stack.callback(sources.close)
        stack.callback(plugin_manager.drain)
        stack.callback(sources.stop_accepting)

        initial_market, initial_market_acquire, initial_market_state = build_market_service()
        active_market_state[0] = initial_market_state
        market = MarketRouter(initial_market, acquire=initial_market_acquire)
        stack.callback(market.drain)
        historical_market_cache = HistoricalMarketCache(market, history_cache_store, clock)

        initial_terminal, initial_terminal_state = build_terminal_session()
        active_terminal_state[0] = initial_terminal_state
        terminal = WorkbenchTerminal(db, clock, initial_terminal, store=ExecutionStore())
        stack.callback(terminal.close)
        paused_terminal_sessions: list[TerminalSession] = []
        revoked_terminal: TerminalSession | None = None

        def _affects_terminal(plan: PluginSwitchPlan) -> bool:
            prev_term_id = active_terminal_state[0][0]
            return (
                TERMINAL_CAPABILITY_ID in plan.attached_capabilities
                or TERMINAL_CAPABILITY_ID in plan.removed_capabilities
                or (prev_term_id is not None and prev_term_id in plan.replaced_plugins)
            )

        def before_plugin_switch(plan: PluginSwitchPlan) -> None:
            nonlocal revoked_terminal
            if not _affects_terminal(plan):
                return
            if revoked_terminal is not None:
                if revoked_terminal.has_in_flight_trade:
                    raise Rejected(Problem("blocked", "原终端仍有未完成的下单或撤单调用，请等待原调用结束后重试"))
                revoked_terminal = None
            current_session = terminal.session
            if current_session is None:
                return
            if not current_session.begin_switch(_TERMINAL_SWITCH_WAIT_SECONDS):
                raise Rejected(Problem("blocked", "终端仍有未完成的下单或撤单调用，暂不能切换，请等待原调用结束后重试"))
            with switch_lock:
                paused_terminal_sessions.append(current_session)

        def on_plugin_switch_abort(plan: PluginSwitchPlan) -> None:
            if not _affects_terminal(plan):
                return
            with switch_lock:
                to_resume = list(paused_terminal_sessions)
                paused_terminal_sessions.clear()
            for session in to_resume:
                session.resume_new_calls()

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

        def on_plugin_switch(plan: PluginSwitchPlan) -> None:
            nonlocal revoked_terminal
            revoked = frozenset(plan.revoked_plugins)
            with sources.switch_lock:
                current_sources = plugin_manager.active_selection(SOURCES_CAPABILITY_ID)
                current_sources_ids = current_sources if isinstance(current_sources, tuple) else ()
                if (
                    SOURCES_CAPABILITY_ID in plan.attached_capabilities
                    or SOURCES_CAPABILITY_ID in plan.removed_capabilities
                    or bool(revoked)
                    or current_sources_ids != active_sources_order[0]
                ):
                    next_sources, next_releases, revoke_services = build_sources_snapshot(revoked_ids=revoked)
                    sources.swap(next_sources, releases=next_releases, revoke_services=revoke_services)

                market_entry = plugin_manager.single_capability_entry(MARKET_CAPABILITY_ID)
                next_market_id = market_entry[0] if market_entry is not None else None
                next_market_gen = (
                    plugin_manager.active_generation(next_market_id) if next_market_id is not None else None
                )
                next_market_key = (
                    next_market_id,
                    next_market_gen.generation_id if next_market_gen is not None else None,
                )
                if (
                    MARKET_CAPABILITY_ID in plan.attached_capabilities
                    or MARKET_CAPABILITY_ID in plan.removed_capabilities
                    or next_market_key != active_market_state[0]
                ):
                    prev_market_id = active_market_state[0][0]
                    next_market, next_acquire, resolved_key = build_market_service()
                    active_market_state[0] = resolved_key
                    market.swap(
                        next_market,
                        acquire=next_acquire,
                        revoke_previous=(prev_market_id is not None and prev_market_id in revoked),
                    )

            terminal_entry = plugin_manager.single_capability_entry(TERMINAL_CAPABILITY_ID)
            next_term_id = terminal_entry[0] if terminal_entry is not None else None
            next_term_gen = plugin_manager.active_generation(next_term_id) if next_term_id is not None else None
            next_term_key = (next_term_id, next_term_gen.generation_id if next_term_gen is not None else None)
            if (
                TERMINAL_CAPABILITY_ID in plan.attached_capabilities
                or TERMINAL_CAPABILITY_ID in plan.removed_capabilities
                or next_term_key != active_terminal_state[0]
            ):
                with switch_lock:
                    paused_terminal_sessions.clear()
                was_connected = collection.is_connected
                prev_term_id = active_terminal_state[0][0]
                next_session, resolved_term_key = build_terminal_session()
                active_terminal_state[0] = resolved_term_key
                previous_session = terminal.replace_session(
                    next_session,
                    revoke_previous=(prev_term_id is not None and prev_term_id in revoked),
                )
                if previous_session is not None and previous_session.has_in_flight_trade:
                    revoked_terminal = previous_session
                collection.terminal_switched(
                    available=(next_session is not None),
                    was_connected=was_connected,
                )
                if next_session is not None and was_connected:
                    reconciliation_wake.set()
                feed.publish(("status",))

        plugin_manager.set_switch_hooks(
            before_switch=before_plugin_switch,
            on_switch=on_plugin_switch,
            on_switch_abort=on_plugin_switch_abort,
        )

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
            if lifecycle is not None:
                feed.publish(("status",))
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
        if auto_check_updates and plugin_manager.store is not None:

            def _check_updates_loop() -> None:
                while not stop.is_set():
                    with UntrustedBoundary(
                        on_failure=lambda _: logger.warning("plugin.update_check_failed"),
                        catch_system_exit=False,
                    ):
                        updates = plugin_manager.check_git_updates()
                        if any(value is not None for value in updates.values()):
                            feed.publish(("status",))
                    stop.wait(update_check_interval)

            updater = Thread(target=_check_updates_loop, name="workbench-plugin-updates", daemon=True)
            updater.start()
            stack.callback(updater.join, 1.0)
            stack.callback(stop.set)

        canvas_replay = CanvasReplayManager(
            workflows=workflows,
            watchlists=watchlists,
            formulas=formulas,
            ledger=ledger,
            sources=sources,
            market_history_cache=historical_market_cache,
            clock=clock,
            calendar=market,
        )
        backtests = BacktestService(
            store=backtest_store,
            workflows=workflows,
            watchlists=watchlists,
            formulas=formulas,
            ledger=ledger,
            sources=sources,
            market_history_cache=historical_market_cache,
            clock=clock,
            calendar=market,
            on_change=feed.publish,
        )
        backtests_ref[0] = backtests
        backtests.recover_interrupted_on_startup()
        stack.callback(backtests.request_shutdown)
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
            plugins=PluginAdmin(
                plugin_manager,
                capability_observation,
                terminal_status=collection.terminal_session_status,
            ),
            feed=feed,
            worker_status=worker_status,
            reconcile=collection.reconnect,
            port=port,
            market_history_cache=historical_market_cache,
            canvas_replay=canvas_replay,
            backtests=backtests,
        )
        mount_web(app, Path(__file__).resolve().parents[1] / "web" / "static")
        app.state.market_updates = market_updates
        logger.info("workbench.ready")
        yield app
