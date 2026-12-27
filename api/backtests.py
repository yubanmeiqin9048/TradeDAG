"""
历史回测与画布回放集中式 HTTP 路由。
"""

from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query, Request

from api.dependencies import AdminDep
from api.forms import (
    BacktestPreviewRequest,
    CanvasReplayCancelRequest,
    CanvasReplayRequest,
    CompareBacktestsRequest,
    CreateBacktestRequest,
    SaveCanvasReplayReportRequest,
    UpdateBacktestReportRequest,
)
from api.http import Key
from backtest.replay import CanvasReplayManager
from backtest.service import BacktestService
from contracts.backtest import (
    BacktestComparisonResponse,
    BacktestConfigPreview,
    BacktestDailyPosition,
    BacktestDeleteResult,
    BacktestDividendRecord,
    BacktestOrderRecord,
    BacktestReportDetail,
    BacktestReportSummary,
    BacktestRoundSummary,
    BacktestRunDetail,
    BacktestTaskStatus,
    CanvasReplayCancelResult,
    CanvasReplayDeleteResult,
    CanvasReplayRunDetail,
    CanvasReplaySessionSummary,
    ReplayCancelRecord,
)
from contracts.common import BEIJING, Page, PositionKey, Security, Side
from contracts.execution import FillRecord
from contracts.trace import RunStockTrace
from contracts.workflows import Member, MemberTrace, PortResult

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


async def _canvas_replay(request: Request) -> CanvasReplayManager:
    return request.app.state.canvas_replay


async def _backtests(request: Request) -> BacktestService:
    return request.app.state.backtests


type CanvasReplayDep = Annotated[CanvasReplayManager, Depends(_canvas_replay)]
type BacktestsDep = Annotated[BacktestService, Depends(_backtests)]

router = APIRouter(prefix="/api/workbench", tags=["Backtest"])


@router.get("/backtests/trading-days", operation_id="recent_backtest_trading_days")
def recent_backtest_trading_days(admin: AdminDep) -> tuple[date, ...]:
    """
    返回北京当日之前最近十个交易日，供回测和画布回放选择日期范围。
    """
    yesterday = admin.clock.now().astimezone(BEIJING).date() - timedelta(days=1)
    return admin.calendar.previous_trading_days(yesterday, 10)


@router.post("/backtests/preview", operation_id="preview_backtest_config")
def preview_backtest_config(
    service: BacktestsDep,
    body: BacktestPreviewRequest,
) -> BacktestConfigPreview:
    return service.preview_config(
        workflow_ids=body.workflow_ids,
        workflows=body.workflows,
    )


@router.post("/backtests/compare", operation_id="compare_backtest_reports")
def compare_backtest_reports(
    service: BacktestsDep,
    body: CompareBacktestsRequest,
) -> BacktestComparisonResponse:
    return service.compare_reports(
        report_ids=body.report_ids,
        benchmark=body.benchmark,
    )


@router.post("/backtests", operation_id="create_backtest")
def create_backtest(
    service: BacktestsDep,
    body: CreateBacktestRequest,
) -> BacktestReportSummary:
    return service.create_backtest(
        name=body.name,
        notes=body.notes,
        workflow_ids=body.workflow_ids,
        workflows=body.workflows,
        start_date=body.start_date,
        end_date=body.end_date,
        benchmark=body.benchmark,
        unit_overrides=body.unit_overrides,
        manual_schedules=body.manual_schedules,
        matching=body.matching,
        approximations=body.approximations,
        retain_all_node_traces=body.retain_all_node_traces,
    )


@router.get("/backtests", operation_id="list_backtests")
def list_backtests(
    service: BacktestsDep,
    status: BacktestTaskStatus | None = None,
    workflow_id: str | None = None,
    query: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestReportSummary]:
    return service.list_reports(
        status=status,
        workflow_id=workflow_id,
        query=query,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}", operation_id="get_backtest_report")
def get_backtest_report(
    service: BacktestsDep,
    report_id: str,
    benchmark: Annotated[str | None, Query(description="可选切换对比基准指数或场内 ETF 代码")] = None,
) -> BacktestReportDetail:
    return service.get_report_detail(report_id, benchmark=benchmark)


@router.patch("/backtests/{report_id}", operation_id="update_backtest_report")
def update_backtest_report(
    service: BacktestsDep,
    report_id: str,
    body: UpdateBacktestReportRequest,
) -> BacktestReportSummary:
    return service.update_report(report_id, name=body.name, notes=body.notes)


@router.post("/backtests/{report_id}/cancel", operation_id="cancel_backtest")
def cancel_backtest(
    service: BacktestsDep,
    report_id: str,
) -> BacktestReportSummary:
    return service.cancel_backtest(report_id)


@router.delete("/backtests/{report_id}", operation_id="delete_backtest_report")
def delete_backtest_report(
    service: BacktestsDep,
    report_id: str,
) -> BacktestDeleteResult:
    return service.delete_report(report_id)


@router.get("/backtests/{report_id}/orders", operation_id="list_backtest_orders")
def list_backtest_orders(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    side: Side | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestOrderRecord]:
    return service.list_orders(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        side=side,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/fills", operation_id="list_backtest_fills")
def list_backtest_fills(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    side: Side | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[FillRecord]:
    return service.list_fills(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        side=side,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/cancels", operation_id="list_backtest_cancels")
def list_backtest_cancels(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[ReplayCancelRecord]:
    return service.list_cancels(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/dividends", operation_id="list_backtest_dividends")
def list_backtest_dividends(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestDividendRecord]:
    return service.list_dividends(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/positions", operation_id="list_backtest_positions")
def list_backtest_positions(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestDailyPosition]:
    return service.list_daily_positions(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/runs", operation_id="list_backtest_runs")
def list_backtest_runs(
    service: BacktestsDep,
    report_id: str,
    trading_date: date | None = None,
    workflow_id: str | None = None,
    entry_id: str | None = None,
    has_trade_action: bool | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestRoundSummary]:
    return service.list_rounds(
        report_id,
        trading_date=trading_date,
        workflow_id=workflow_id,
        entry_id=entry_id,
        has_trade_action=has_trade_action,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/runs/{run_id}", operation_id="get_backtest_run")
def get_backtest_run(
    service: BacktestsDep,
    report_id: str,
    run_id: str,
) -> BacktestRunDetail:
    return service.get_run_detail(report_id, run_id)


@router.get(
    "/backtests/{report_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}",
    operation_id="backtest_run_port_result",
)
def backtest_run_port_result(
    service: BacktestsDep,
    report_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
) -> PortResult:
    return service.port_result(report_id, run_id, node_id, port_id)


@router.get(
    "/backtests/{report_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/members",
    operation_id="backtest_run_port_members",
)
def backtest_run_port_members(
    service: BacktestsDep,
    report_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    return service.port_members(report_id, run_id, node_id, port_id, offset=offset, limit=limit)


@router.get(
    "/backtests/{report_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members",
    operation_id="backtest_run_port_skipped_members",
)
def backtest_run_port_skipped_members(
    service: BacktestsDep,
    report_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    return service.port_members(
        report_id,
        run_id,
        node_id,
        port_id,
        offset=offset,
        limit=limit,
        skipped=True,
    )


@router.get(
    "/backtests/{report_id}/runs/{run_id}/trace",
    operation_id="trace_backtest_run_stock",
)
def trace_backtest_run_stock(
    service: BacktestsDep,
    report_id: str,
    run_id: str,
    query: Annotated[str, Query(min_length=1, description="按证券代码或证券简称检索")],
) -> RunStockTrace:
    return service.trace_run_stock(report_id, run_id, query)


@router.get(
    "/backtests/{report_id}/runs/{run_id}/member-trace",
    operation_id="backtest_run_member_trace",
)
def backtest_run_member_trace(
    service: BacktestsDep,
    report_id: str,
    run_id: str,
    market: Literal["SH", "SZ"],
    code: str,
    unit_id: str | None = None,
) -> MemberTrace:
    sec = Security(market, code)
    subject = PositionKey(unit_id, sec) if unit_id else sec
    return service.member_trace(report_id, run_id, subject)


@router.post("/workflows/{workflow_id}/replay", operation_id="start_canvas_replay")
def start_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    body: CanvasReplayRequest,
) -> CanvasReplaySessionSummary:
    return manager.run_replay(
        workflow_id,
        start_date=body.start_date,
        end_date=body.end_date,
        source_kind=body.source_kind,
        graph=body.graph,
        revision_id=body.revision_id,
        session_id=body.session_id,
        unit_overrides=body.unit_overrides,
        manual_schedules=body.manual_schedules,
        matching=body.matching,
        approximations=body.approximations,
    )


@router.post("/workflows/{workflow_id}/replay/cancel", operation_id="cancel_canvas_replay")
def cancel_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    body: Annotated[CanvasReplayCancelRequest | None, Body()] = None,
) -> CanvasReplayCancelResult:
    return manager.cancel_replay(
        workflow_id,
        session_id=body.session_id if body is not None else None,
    )


@router.post(
    "/workflows/{workflow_id}/replay/{session_id}/save-report",
    operation_id="save_canvas_replay_report",
)
def save_canvas_replay_report(
    manager: CanvasReplayDep,
    service: BacktestsDep,
    workflow_id: str,
    session_id: str,
    key: Key,
    body: Annotated[SaveCanvasReplayReportRequest | None, Body()] = None,
) -> BacktestReportSummary:
    req = body if body is not None else SaveCanvasReplayReportRequest()
    return service.promote_canvas_replay(
        replay_manager=manager,
        workflow_id=workflow_id,
        session_id=session_id,
        idempotency_key=key,
        name=req.name,
        notes=req.notes,
        benchmark=req.benchmark,
    )


@router.get("/workflows/{workflow_id}/replay/{session_id}", operation_id="get_canvas_replay")
def get_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
) -> CanvasReplaySessionSummary:
    return manager.get_summary(workflow_id, session_id)


@router.delete("/workflows/{workflow_id}/replay/{session_id}", operation_id="delete_canvas_replay")
def delete_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
) -> CanvasReplayDeleteResult:
    return manager.delete_session(workflow_id, session_id)


@router.get("/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}", operation_id="get_canvas_replay_run")
def get_canvas_replay_run(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
) -> CanvasReplayRunDetail:
    return manager.get_run_detail(workflow_id, session_id, run_id)


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}",
    operation_id="canvas_replay_port_result",
)
def canvas_replay_port_result(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
) -> PortResult:
    return manager.port_result(workflow_id, session_id, run_id, node_id, port_id)


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/members",
    operation_id="canvas_replay_port_members",
)
def canvas_replay_port_members(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    return manager.port_members(workflow_id, session_id, run_id, node_id, port_id, offset=offset, limit=limit)


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members",
    operation_id="canvas_replay_port_skipped_members",
)
def canvas_replay_port_skipped_members(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    return manager.port_members(
        workflow_id,
        session_id,
        run_id,
        node_id,
        port_id,
        offset=offset,
        limit=limit,
        skipped=True,
    )


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/trace",
    operation_id="trace_canvas_replay_run_stock",
)
def trace_canvas_replay_run_stock(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    query: Annotated[str, Query(min_length=1, description="按证券代码或证券简称检索")],
) -> RunStockTrace:
    return manager.trace_run_stock(workflow_id, session_id, run_id, query)


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/member-trace",
    operation_id="canvas_replay_member_trace",
)
def canvas_replay_member_trace(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    market: Literal["SH", "SZ"],
    code: str,
    unit_id: str | None = None,
) -> MemberTrace:
    sec = Security(market, code)
    subject = PositionKey(unit_id, sec) if unit_id else sec
    return manager.member_trace(workflow_id, session_id, run_id, subject)
