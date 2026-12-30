"""
工作台 FastAPI 应用装配：复用缓存的路由与 OpenAPI 模板，仅在请求到达时读取 `app.state` 运行态依赖。
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI
from tradedag_sdk.types import Clock

from tradedag.advice import AdviceRouter, AdviceService
from tradedag.backtest.replay import CanvasReplayManager
from tradedag.backtest.service import BacktestService
from tradedag.formula.service import FormulaService
from tradedag.http.core import AdminState, create_http_shell
from tradedag.http.openapi import CachedOpenAPIApp, shared_http_template
from tradedag.kernel.calendar import XshgCalendar
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.market.models import MarketData
from tradedag.platform.db import Backups
from tradedag.platform.events import ChangeFeed
from tradedag.plugin_host.admin import PluginAdmin
from tradedag.sources.models import Sources
from tradedag.trading.account.service import AccountService
from tradedag.trading.analytics.valuation import OverviewSnapshotCache
from tradedag.trading.coordinator import TradingCoordinator
from tradedag.trading.execution.service import WorkbenchExecution
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.models import AccountReconciliation, ServiceStatus
from tradedag.watchlist.service import WatchlistService
from tradedag.workflow.service import WorkflowService


def create_app(
    *,
    workflows: WorkflowService,
    watchlists: WatchlistService | None = None,
    formulas: FormulaService,
    ledger: WorkbenchLedger,
    account: AccountService,
    execution: WorkbenchExecution,
    coordinator: TradingCoordinator | None = None,
    sources: Sources,
    market: MarketData,
    advice: AdviceService | AdviceRouter | None = None,
    backups: Backups,
    calendar: XshgCalendar,
    clock: Clock,
    plugins: PluginAdmin,
    feed: ChangeFeed,
    worker_status: Callable[[], tuple[ServiceStatus, ...]],
    reconcile: Callable[[], AccountReconciliation],
    port: int,
    market_history_cache: HistoricalMarketCache | None = None,
    canvas_replay: CanvasReplayManager | None = None,
    backtests: BacktestService | None = None,
) -> FastAPI:
    """
    绑定当前实例依赖到 `app.state` 并挂载预热后的业务路由与缓存 OpenAPI 合同。
    """
    api_routes, template_schema = shared_http_template()
    app = create_http_shell(port, app_cls=CachedOpenAPIApp)
    app.state.workflows = workflows
    if watchlists is not None:
        app.state.watchlists = watchlists
    app.state.formulas = formulas
    app.state.ledger = ledger
    app.state.account = account
    app.state.execution = execution
    if coordinator is not None:
        app.state.coordinator = coordinator
        app.state.orchestrator = coordinator
    app.state.sources = sources
    app.state.market = market
    app.state.advice = advice
    resolved_replay = (
        canvas_replay
        if canvas_replay is not None
        else CanvasReplayManager(
            workflows=workflows,
            watchlists=watchlists,
            formulas=formulas,
            ledger=ledger,
            sources=sources,
            market_history_cache=market_history_cache,
            clock=clock,
            calendar=calendar,
            advice=advice,
        )
    )
    resolved_backtests = (
        backtests
        if backtests is not None
        else BacktestService(
            workflows=workflows,
            watchlists=watchlists,
            formulas=formulas,
            ledger=ledger,
            sources=sources,
            market_history_cache=market_history_cache,
            clock=clock,
            calendar=calendar,
            advice=advice,
            on_change=feed.publish,
        )
    )
    app.state.market_history_cache = market_history_cache
    app.state.canvas_replay = resolved_replay
    app.state.backtests = resolved_backtests
    app.state.clock = clock
    app.state.feed = feed
    app.state.overview_snapshot_cache = OverviewSnapshotCache()

    app.state.admin = AdminState(
        backups=backups,
        calendar=calendar,
        clock=clock,
        worker_status=worker_status,
        plugins=plugins,
        reconcile=reconcile,
        on_status_change=lambda: feed.publish(("status",)),
        market_history_cache=market_history_cache,
        canvas_replay=resolved_replay,
        backtests=resolved_backtests,
    )
    app.router.routes.extend(api_routes)

    if isinstance(app, CachedOpenAPIApp):
        app.template_schema = template_schema
    return app


__all__ = ["create_app"]
