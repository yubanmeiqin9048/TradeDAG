"""
生产与离线导出共用真实路由装配；导出不打开运行现场或启动后台任务。
"""

import argparse
import copy
import json
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Receive, Scope, Send

from app.terminal_plugins import TerminalPlugins
from contracts.common import Clock
from contracts.data import MarketData, Sources
from contracts.ledger import AccountReconciliation
from execution_rules.api import router as execution_router
from execution_rules.service import WorkbenchExecution
from factors.api import create_router as formula_router
from factors.service import FormulaService
from management.workbench_admin import router as admin_router
from management.workbench_events import ChangeFeed
from management.workbench_events import router as events_router
from management.workbench_forms import ServiceStatus
from management.workbench_http import create_http_app, create_http_shell
from management.workbench_pending import router as pending_router
from market.api import router as source_router
from market.calendar import XshgCalendar
from portfolio.api import router as ledger_router
from portfolio.ledger import WorkbenchLedger
from scheduler.api import router as workflow_router
from scheduler.service import WorkflowService
from storage.workbench_backups import Backups
from storage.workbench_settings import ConnectionId, Settings


@dataclass(frozen=True)
class _WorkbenchRuntime:
    workflows: WorkflowService
    formulas: FormulaService
    ledger: WorkbenchLedger
    execution: WorkbenchExecution
    sources: Sources
    market: MarketData
    settings: Settings
    backups: Backups
    calendar: XshgCalendar
    clock: Clock
    terminal: TerminalPlugins
    feed: ChangeFeed
    active_connections: dict[ConnectionId, tuple[str, str]]
    observation: Callable[[ConnectionId], tuple[datetime, bool] | None]
    worker_status: Callable[[], tuple[ServiceStatus, ...]]
    reconcile: Callable[[], AccountReconciliation]


_CURRENT_RUNTIME: ContextVar[_WorkbenchRuntime | None] = ContextVar("workbench_runtime", default=None)


def _runtime() -> _WorkbenchRuntime:
    runtime = _CURRENT_RUNTIME.get()
    if runtime is None:
        raise RuntimeError("工作台请求缺少运行态依赖上下文")
    return runtime


class _ServiceProxy:
    def __init__(self, field_name: str) -> None:
        self._field_name = field_name

    def __getattr__(self, name: str) -> Any:
        return getattr(getattr(_runtime(), self._field_name), name)


class _ActiveConnectionsProxy:
    def __iter__(self) -> Iterator[ConnectionId]:
        return iter(_runtime().active_connections)

    def items(self) -> Any:
        return _runtime().active_connections.items()


class _RuntimeMiddleware:
    """
    在每个 ASGI 请求生命周期内绑定当前应用对应的工作台依赖，隔离并发或多次打开的实例。
    """

    def __init__(self, app: ASGIApp, runtime: _WorkbenchRuntime) -> None:
        self.app = app
        self.runtime = runtime

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = _CURRENT_RUNTIME.set(self.runtime)
        try:
            await self.app(scope, receive, send)
        finally:
            _CURRENT_RUNTIME.reset(token)


@cache
def _shared_template() -> tuple[tuple[BaseRoute, ...], dict[str, Any]]:
    """
    只构建并预热一次全部业务路由及 OpenAPI 合同，避免每次装配重复编译 FastAPI/Pydantic 模型。
    """
    template = create_http_app(
        (
            admin_router(
                cast(Settings, _ServiceProxy("settings")),
                cast(Backups, _ServiceProxy("backups")),
                cast(XshgCalendar, _ServiceProxy("calendar")),
                cast(Clock, _ServiceProxy("clock")),
                lambda kind: _runtime().observation(kind),
                lambda: _runtime().worker_status(),
                cast(TerminalPlugins, _ServiceProxy("terminal")),
                lambda: _runtime().reconcile(),
                cast(dict[ConnectionId, tuple[str, str]], _ActiveConnectionsProxy()),
                lambda: _runtime().feed.publish(("status",)),
            ),
            pending_router(
                cast(WorkbenchExecution, _ServiceProxy("execution")),
                cast(WorkflowService, _ServiceProxy("workflows")),
                cast(WorkbenchLedger, _ServiceProxy("ledger")),
                cast(Clock, _ServiceProxy("clock")),
            ),
            source_router(cast(Sources, _ServiceProxy("sources"))),
            formula_router(
                cast(FormulaService, _ServiceProxy("formulas")),
                cast(MarketData, _ServiceProxy("market")),
                cast(WorkbenchLedger, _ServiceProxy("ledger")),
                cast(Clock, _ServiceProxy("clock")),
            ),
            workflow_router(cast(WorkflowService, _ServiceProxy("workflows"))),
            ledger_router(cast(WorkbenchLedger, _ServiceProxy("ledger"))),
            execution_router(cast(WorkbenchExecution, _ServiceProxy("execution"))),
            events_router(cast(ChangeFeed, _ServiceProxy("feed"))),
        ),
        port=9001,
    )
    # 触发一次 OpenAPI 导出，顺带预热全部 _IncludedRouter 的有效路由上下文。
    schema = template.openapi()
    api_routes = tuple(route for route in template.router.routes if getattr(route, "path", None) != "/openapi.json")
    return api_routes, schema


def create_app(
    *,
    workflows: WorkflowService,
    formulas: FormulaService,
    ledger: WorkbenchLedger,
    execution: WorkbenchExecution,
    sources: Sources,
    market: MarketData,
    settings: Settings,
    backups: Backups,
    calendar: XshgCalendar,
    clock: Clock,
    terminal: TerminalPlugins,
    feed: ChangeFeed,
    active_connections: dict[ConnectionId, tuple[str, str]],
    observation: Callable[[ConnectionId], tuple[datetime, bool] | None],
    worker_status: Callable[[], tuple[ServiceStatus, ...]],
    reconcile: Callable[[], AccountReconciliation],
    port: int,
) -> FastAPI:
    """
    只注册路由并保留启动连接快照；业务依赖仅在请求到达时使用。
    """
    api_routes, template_schema = _shared_template()
    runtime = _WorkbenchRuntime(
        workflows=workflows,
        formulas=formulas,
        ledger=ledger,
        execution=execution,
        sources=sources,
        market=market,
        settings=settings,
        backups=backups,
        calendar=calendar,
        clock=clock,
        terminal=terminal,
        feed=feed,
        active_connections=active_connections,
        observation=observation,
        worker_status=worker_status,
        reconcile=reconcile,
    )
    app = create_http_shell(port)
    app.add_middleware(_RuntimeMiddleware, runtime=runtime)
    app.router.routes.extend(api_routes)

    def cached_openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = copy.deepcopy(template_schema)
        return app.openapi_schema

    app.openapi = cached_openapi  # type: ignore[method-assign]
    return app


def openapi_contract() -> dict[str, Any]:
    """
    以未绑定的运行依赖导出真实路由类型；此应用只供内省，不处理请求。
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
