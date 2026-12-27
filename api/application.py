"""
生产与离线导出共用真实路由装配；导出不打开运行现场或启动后台任务。
"""

import argparse
import copy
import json
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.routing import BaseRoute

from account.service import AccountService
from api.account import router as account_router
from api.backtests import router as backtests_router
from api.backups import router as backups_router
from api.dependencies import AdminState
from api.events import router as events_router
from api.execution import router as execution_router
from api.factors import router as formula_router
from api.http import create_http_app, create_http_shell
from api.market import router as market_router
from api.overview import router as overview_router
from api.pending import router as pending_router
from api.plugins import router as plugins_router
from api.portfolio import router as ledger_router
from api.sources import router as source_router
from api.status import router as status_router
from api.terminal import router as terminal_router
from api.watchlists import router as watchlist_router
from api.workflows import field_catalog
from api.workflows import router as workflow_router
from app.events import ChangeFeed
from app.orchestration import WorkbenchOrchestrator
from app.plugin_admin import PluginAdmin
from backtest.replay import CanvasReplayManager
from backtest.service import BacktestService
from contracts.common import Clock
from contracts.data import MarketData
from contracts.ledger import AccountReconciliation
from contracts.sources import Sources
from contracts.workbench import ServiceStatus
from execution_rules.service import WorkbenchExecution
from factors.service import FormulaService
from market.calendar import XshgCalendar
from market.historical_cache import HistoricalMarketCache
from portfolio.ledger import WorkbenchLedger
from portfolio.valuation import OverviewSnapshotCache
from scheduler.service import WorkflowService
from scheduler.watchlists import WatchlistService
from storage.backups import Backups


class _CachedOpenAPIApp(FastAPI):
    template_schema: dict[str, Any]

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is None:
            self.openapi_schema = copy.deepcopy(self.template_schema)
        return self.openapi_schema


@cache
def _shared_template() -> tuple[tuple[BaseRoute, ...], dict[str, Any]]:
    """
    只构建并预热一次全部业务路由及 OpenAPI 合同，避免每次装配重复编译 FastAPI/Pydantic 模型。
    """
    template = create_http_app(
        (
            plugins_router,
            terminal_router,
            status_router,
            backups_router,
            overview_router,
            pending_router,
            source_router,
            market_router,
            formula_router,
            watchlist_router,
            workflow_router,
            backtests_router,
            ledger_router,
            account_router,
            execution_router,
            events_router,
        ),
        port=9001,
    )
    schema = template.openapi()
    api_routes = tuple(route for route in template.router.routes if getattr(route, "path", None) != "/openapi.json")
    return api_routes, schema


def create_app(
    *,
    workflows: WorkflowService,
    watchlists: WatchlistService | None = None,
    formulas: FormulaService,
    ledger: WorkbenchLedger,
    account: AccountService,
    execution: WorkbenchExecution,
    orchestrator: WorkbenchOrchestrator | None = None,
    sources: Sources,
    market: MarketData,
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
    绑定当前实例依赖到 `app.state` 并挂载预热后的业务路由；依赖仅在请求到达时读取。
    """
    api_routes, template_schema = _shared_template()
    app = create_http_shell(port, app_cls=_CachedOpenAPIApp)
    app.state.workflows = workflows
    if watchlists is not None:
        app.state.watchlists = watchlists
    app.state.formulas = formulas
    app.state.ledger = ledger
    app.state.account = account
    app.state.execution = execution
    if orchestrator is not None:
        app.state.orchestrator = orchestrator
    app.state.sources = sources
    app.state.market = market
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

    if isinstance(app, _CachedOpenAPIApp):
        app.template_schema = template_schema
    return app


def openapi_contract() -> dict[str, Any]:
    """
    以未绑定运行态依赖的共享路由导出真实 OpenAPI 合同；仅用于内省，不处理请求。
    """
    return copy.deepcopy(_shared_template()[1])


def field_catalog_contract() -> dict[str, Any]:
    """
    导出业务字段目录、公式语言、变更主题与基础规则合同，供前端共享单一事实来源。
    """
    return field_catalog().model_dump(mode="json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从真实路由导出工作台 OpenAPI，不启动运行现场")
    parser.add_argument("--output", type=Path, help="输出 UTF-8 JSON 文件；省略时输出到标准输出")
    args = parser.parse_args()
    document = json.dumps(openapi_contract(), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(document, encoding="utf-8")
    else:
        print(document, end="")
