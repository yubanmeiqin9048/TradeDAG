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

from account.api import router as account_router
from account.service import AccountService
from app.orchestration import WorkbenchOrchestrator
from app.plugin_admin import PluginAdmin
from contracts.common import Clock
from contracts.data import MarketData, Sources
from contracts.ledger import AccountReconciliation
from execution_rules.api import router as execution_router
from execution_rules.service import WorkbenchExecution
from factors.api import router as formula_router
from factors.service import FormulaService
from management.admin import AdminState
from management.admin import router as admin_router
from management.events import ChangeFeed
from management.events import router as events_router
from management.forms import ServiceStatus
from management.http import create_http_app, create_http_shell
from management.pending import router as pending_router
from market.api import router as source_router
from market.calendar import XshgCalendar
from portfolio.api import router as ledger_router
from portfolio.ledger import WorkbenchLedger
from scheduler.api import router as workflow_router
from scheduler.service import WorkflowService
from storage.backups import Backups


@cache
def _shared_template() -> tuple[tuple[BaseRoute, ...], dict[str, Any]]:
    """
    只构建并预热一次全部业务路由及 OpenAPI 合同，避免每次装配重复编译 FastAPI/Pydantic 模型。
    """
    template = create_http_app(
        (
            admin_router,
            pending_router,
            source_router,
            formula_router,
            workflow_router,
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
) -> FastAPI:
    """
    绑定当前实例依赖到 `app.state` 并挂载预热后的业务路由；依赖仅在请求到达时读取。
    """
    api_routes, template_schema = _shared_template()
    app = create_http_shell(port)
    app.state.workflows = workflows
    app.state.formulas = formulas
    app.state.ledger = ledger
    app.state.account = account
    app.state.execution = execution
    if orchestrator is not None:
        app.state.orchestrator = orchestrator
    app.state.sources = sources
    app.state.market = market
    app.state.clock = clock
    app.state.feed = feed

    app.state.admin = AdminState(
        backups=backups,
        calendar=calendar,
        clock=clock,
        worker_status=worker_status,
        plugins=plugins,
        reconcile=reconcile,
        on_status_change=lambda: feed.publish(("status",)),
    )
    app.router.routes.extend(api_routes)

    def cached_openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = copy.deepcopy(template_schema)
        return app.openapi_schema

    app.openapi = cached_openapi  # type: ignore[method-assign]
    return app


def openapi_contract() -> dict[str, Any]:
    """
    以未绑定运行态依赖的共享路由导出真实 OpenAPI 合同；仅用于内省，不处理请求。
    """
    return copy.deepcopy(_shared_template()[1])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从真实路由导出工作台 OpenAPI，不启动运行现场")
    parser.add_argument("--output", type=Path, help="输出 UTF-8 JSON 文件；省略时输出到标准输出")
    args = parser.parse_args()
    document = json.dumps(openapi_contract(), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(document, encoding="utf-8")
    else:
        print(document, end="")
