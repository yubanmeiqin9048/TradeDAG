"""
生产与离线导出共用真实路由装配；导出不打开运行现场或启动后台任务。
"""

import argparse
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI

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
from management.workbench_http import create_http_app
from market.api import router as source_router
from market.calendar import XshgCalendar
from portfolio.api import router as ledger_router
from portfolio.ledger import WorkbenchLedger
from scheduler.api import router as workflow_router
from scheduler.service import WorkflowService
from storage.workbench_backups import Backups
from storage.workbench_settings import ConnectionId, Settings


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
    return create_http_app(
        (
            admin_router(
                settings, backups, calendar, clock, observation, worker_status, terminal, reconcile, active_connections
            ),
            source_router(sources),
            formula_router(formulas, market, ledger, clock),
            workflow_router(workflows),
            ledger_router(ledger),
            execution_router(execution),
            events_router(feed),
        ),
        port,
    )


def openapi_contract() -> dict[str, Any]:
    """
    以未绑定的运行依赖导出真实路由类型；此应用只供内省，不处理请求。
    """
    app = create_app(
        workflows=cast(WorkflowService, None),
        formulas=cast(FormulaService, None),
        ledger=cast(WorkbenchLedger, None),
        execution=cast(WorkbenchExecution, None),
        sources=cast(Sources, None),
        market=cast(MarketData, None),
        settings=cast(Settings, None),
        backups=cast(Backups, None),
        calendar=cast(XshgCalendar, None),
        clock=cast(Clock, None),
        terminal=cast(TerminalPlugins, None),
        feed=cast(ChangeFeed, None),
        active_connections={},
        observation=lambda kind: None,
        worker_status=lambda: (),
        reconcile=cast(Callable[[], AccountReconciliation], None),
        port=9001,
    )
    return app.openapi()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从真实路由导出工作台 OpenAPI，不启动运行现场")
    parser.add_argument("--output", type=Path, help="输出 UTF-8 JSON 文件；省略时输出到标准输出")
    args = parser.parse_args()
    document = json.dumps(openapi_contract(), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(document, encoding="utf-8")
    else:
        print(document, end="")
