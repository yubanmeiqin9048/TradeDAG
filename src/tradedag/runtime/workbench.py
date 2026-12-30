"""
工作台无环装配与正式运行现场生命周期：组合存储集群、能力热切换槽位、后台监督器与 HTTP 应用。
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Literal

from fastapi import FastAPI
from tradedag_sdk import Clock, PluginDescriptor, SystemClock

from tradedag.advice import AdviceRouter, AdviceService
from tradedag.backtest import BacktestService
from tradedag.formula import FormulaService
from tradedag.kernel.tx import UnitOfWork
from tradedag.market import HistoricalMarketCache, MarketData, MarketUpdates
from tradedag.platform import ChangeFeed, get_workbench_setting, set_workbench_setting
from tradedag.platform.logging import logger
from tradedag.plugin_host import (
    CapabilityRegistry,
    DependencyManager,
    GitRunner,
    PluginManager,
    PluginPackageBackend,
)
from tradedag.runtime.capabilities import bind_capability_slots, mount_workbench_app, open_runtime_storage
from tradedag.runtime.supervisor import WorkerSupervisor
from tradedag.sources import Sources
from tradedag.trading import (
    AccountCollection,
    AccountReadiness,
    AccountService,
    TradingCoordinator,
    WorkbenchExecution,
    WorkbenchLedger,
    WorkbenchTerminal,
)
from tradedag.watchlist import WatchlistService
from tradedag.workflow import WorkflowReferences, WorkflowService, WorkflowSubmissionGate


@dataclass(frozen=True)
class Workbench:
    """
    已完成单向依赖接线的工作台业务对象集合；共享单库、时钟、有界外部适配器与交易编排器。
    """

    workflows: WorkflowService
    watchlists: WatchlistService
    formulas: FormulaService
    ledger: WorkbenchLedger
    account: AccountService
    execution: WorkbenchExecution
    collection: AccountCollection
    coordinator: TradingCoordinator
    sources: Sources
    market: MarketData
    advice: AdviceService | AdviceRouter | None = None


def assemble_workbench(
    uow: UnitOfWork,
    clock: Clock,
    sources: Sources,
    market: MarketData,
    terminal: WorkbenchTerminal,
    *,
    advice: AdviceService | AdviceRouter | None = None,
    on_authorized_plans: Callable[[], None] | None = None,
) -> Workbench:
    """
    使用已打开的工作单元与外部适配器按严格单向依赖顺序装配业务服务，不启动线程或调用终端。
    """
    refs = WorkflowReferences()
    formulas = FormulaService(uow, refs)
    ledger = WorkbenchLedger(uow, market, clock)
    account = AccountService(uow, ledger, clock)
    readiness = AccountReadiness(account, clock)
    execution = WorkbenchExecution(
        uow,
        WorkflowSubmissionGate(),
        ledger,
        market,
        terminal,
        clock,
        account_submission_check=readiness.require_submission,
        submission_resources=account.account_resources,
        on_authorized_plans=on_authorized_plans,
    )
    collection = AccountCollection(execution, ledger, terminal, account, readiness=readiness)
    coordinator = TradingCoordinator(
        uow, clock, ledger, account, execution, collection, workflow_unit_references=refs.unit_references
    )
    watchlists = WatchlistService(uow, clock, market, workflow_references=refs.watchlist_references)
    workflows = WorkflowService(
        uow,
        sources,
        market,
        formulas,
        ledger,
        execution,
        clock,
        watchlists=watchlists,
        advice=advice,
        read_setting=get_workbench_setting,
        write_setting=set_workbench_setting,
        cancel_order=coordinator.cancel_order,
    )
    return Workbench(
        workflows, watchlists, formulas, ledger, account, execution, collection, coordinator, sources, market, advice
    )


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
    独占锁定数据目录并装配真实存储集群、插件能力槽位、后台监督线程与 FastAPI 应用。
    """
    resolved_clock = clock or SystemClock()
    feed = change_feed if change_feed is not None else ChangeFeed()
    with ExitStack() as stack:
        storage = open_runtime_storage(stack, directory, feed, synchronous)
        backtests_holder: list[BacktestService] = []
        stack.callback(lambda: backtests_holder[0].close() if backtests_holder else None)
        plugin_manager = PluginManager(
            storage.cluster.settings,
            resolved_clock,
            capabilities=capabilities,
            plugins=plugins,
            state_root=plugin_state_root,
            package_backend=package_backend,
            dependency_manager=dependency_manager,
            git_runner=git_runner,
            on_restart_requested=on_restart_requested,
        )
        stack.callback(plugin_manager.close)
        reconciliation_wake = Event()
        bound = bind_capability_slots(
            stack,
            plugin_manager,
            storage.cluster.workbench,
            resolved_clock,
            feed,
            reconciliation_wake,
            source_store=storage.source_history_store,
            advice_store=storage.source_history_store,
        )
        history_cache = HistoricalMarketCache(bound.market, storage.history_store, resolved_clock)
        services = assemble_workbench(
            storage.cluster.workbench,
            resolved_clock,
            bound.sources,
            bound.market,
            bound.terminal,
            advice=bound.advice,
            on_authorized_plans=reconciliation_wake.set,
        )
        bound.bind_collection(services.collection)
        stack.callback(services.workflows.close)

        market_updates = MarketUpdates(bound.market, storage.cluster.workbench)
        stack.callback(market_updates.close)
        services.formulas.ensure_builtins()
        services.workflows.recover()
        services.execution.recover()
        services.workflows.prune_expired_details(resolved_clock.now())

        supervisor = WorkerSupervisor(
            clock=resolved_clock,
            workflows=services.workflows,
            execution=services.execution,
            collection=services.collection,
            coordinator=services.coordinator,
            market_updates=market_updates,
            feed=feed,
            plugin_manager=plugin_manager,
            auto_check_updates=auto_check_updates,
            update_check_interval=update_check_interval,
            scheduler_interval=scheduler_interval,
            reconciliation_interval=reconciliation_interval,
            scheduler_wake=scheduler_wake,
            reconciliation_wake=reconciliation_wake,
        )
        supervisor.start()
        stack.callback(supervisor.stop)

        app, backtests = mount_workbench_app(
            services=services,
            bound=bound,
            storage=storage,
            history_cache=history_cache,
            market_updates=market_updates,
            plugin_manager=plugin_manager,
            supervisor=supervisor,
            clock=resolved_clock,
            feed=feed,
            port=port,
        )
        backtests_holder.append(backtests)
        backtests.recover_interrupted_on_startup()
        stack.callback(backtests.request_shutdown)
        logger.info("workbench.ready")
        yield app


__all__ = ["Workbench", "assemble_workbench", "open_workbench"]
