from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from tradedag_sdk.types import BEIJING, PositionKey, Security, Side

from tradedag.backtest.models import (
    BacktestAttribution,
    BacktestBatchDeleteResult,
    BacktestComparisonResponse,
    BacktestConfigPreview,
    BacktestDailyPosition,
    BacktestDecision,
    BacktestDecisionCategory,
    BacktestDeleteResult,
    BacktestDividendRecord,
    BacktestFillRecord,
    BacktestOrderRecord,
    BacktestReportDetail,
    BacktestReportSortKey,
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
from tradedag.backtest.replay import CanvasReplayManager
from tradedag.backtest.service import BacktestService
from tradedag.http.core import AdminDep, Key
from tradedag.http.forms import (
    BacktestPreviewRequest,
    BatchDeleteBacktestsRequest,
    CanvasReplayCancelRequest,
    CanvasReplayRequest,
    CompareBacktestsRequest,
    CreateBacktestRequest,
    SaveCanvasReplayReportRequest,
    UpdateBacktestReportRequest,
)
from tradedag.kernel.types import Page, SortOrder
from tradedag.trading.models import OrderTermination
from tradedag.workflow.models import Member, MemberTrace, PortResult, RunStockTrace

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
    """
    预检多工作流历史回测配置，提取关联回测单元默认参数与手动触发入口。
    """
    return service.preview_config(
        workflows=body.workflows,
    )


@router.post("/backtests/compare", operation_id="compare_backtest_reports")
def compare_backtest_reports(
    service: BacktestsDep,
    body: CompareBacktestsRequest,
) -> BacktestComparisonResponse:
    """
    并排对比 2 至 5 个已完成回测组合或单元的配置、净值、回撤、绩效与成交。
    """
    return service.compare_reports(
        report_ids=body.report_ids,
        targets=body.targets,
        benchmark=body.benchmark,
    )


@router.post("/backtests/batch-delete", operation_id="batch_delete_backtest_reports")
def batch_delete_backtest_reports(
    service: BacktestsDep,
    body: BatchDeleteBacktestsRequest,
) -> BacktestBatchDeleteResult:
    """
    批量删除多份已终结的历史回测报告。
    """
    return service.delete_reports(body.report_ids)


@router.post("/backtests", operation_id="create_backtest")
def create_backtest(
    service: BacktestsDep,
    body: CreateBacktestRequest,
) -> BacktestReportSummary:
    """
    创建并提交后台异步历史回测任务。
    """
    return service.create_backtest(
        name=body.name,
        notes=body.notes,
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
    status: Annotated[list[BacktestTaskStatus] | None, Query()] = None,
    workflow_id: str | None = None,
    query: str | None = None,
    sort: BacktestReportSortKey = "created_at",
    order: SortOrder = "desc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestReportSummary]:
    """
    分页列出历史回测任务与持久化报告摘要，支持多状态筛选（重复传 `status` 查询参数）与排序。
    """
    return service.list_reports(
        statuses=status,
        workflow_id=workflow_id,
        query=query,
        sort=sort,
        order=order,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}", operation_id="get_backtest_report")
def get_backtest_report(
    service: BacktestsDep,
    report_id: str,
    benchmark: Annotated[str | None, Query(description="可选切换对比基准指数或场内 ETF 代码")] = None,
) -> BacktestReportDetail:
    """
    读取单份回测报告详情并支持按基准动态重算超额收益曲线。
    """
    return service.get_report_detail(report_id, benchmark=benchmark)


@router.patch("/backtests/{report_id}", operation_id="update_backtest_report")
def update_backtest_report(
    service: BacktestsDep,
    report_id: str,
    body: UpdateBacktestReportRequest,
) -> BacktestReportSummary:
    """
    重命名回测报告或修改备注说明。
    """
    return service.update_report(report_id, name=body.name, notes=body.notes)


@router.post("/backtests/{report_id}/cancel", operation_id="cancel_backtest")
def cancel_backtest(
    service: BacktestsDep,
    report_id: str,
) -> BacktestReportSummary:
    """
    协作取消正在排队或运行中的异步回测任务。
    """
    return service.cancel_backtest(report_id)


@router.delete("/backtests/{report_id}", operation_id="delete_backtest_report")
def delete_backtest_report(
    service: BacktestsDep,
    report_id: str,
) -> BacktestDeleteResult:
    """
    删除已终结的历史回测报告。
    """
    return service.delete_report(report_id)


@router.get("/backtests/{report_id}/attribution", operation_id="get_backtest_attribution")
def get_backtest_attribution(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> BacktestAttribution:
    """
    查询含首尾日期的报告区间收益归因，按单元和跨单元合并的证券汇总。
    """
    return service.get_attribution(report_id, unit_id=unit_id, start_date=start_date, end_date=end_date)


@router.get("/backtests/{report_id}/orders", operation_id="list_backtest_orders")
def list_backtest_orders(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    symbol: str | None = None,
    side: Side | None = None,
    termination: OrderTermination | None = None,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestOrderRecord]:
    """
    分页查询回测报告委托账本。
    """
    return service.list_orders(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        start_date=start_date,
        end_date=end_date,
        symbol=symbol,
        side=side,
        termination=termination,
        order=order,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/fills", operation_id="list_backtest_fills")
def list_backtest_fills(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    symbol: str | None = None,
    side: Side | None = None,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestFillRecord]:
    """
    分页查询回测报告成交账本。
    """
    return service.list_fills(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        start_date=start_date,
        end_date=end_date,
        symbol=symbol,
        side=side,
        order=order,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/cancels", operation_id="list_backtest_cancels")
def list_backtest_cancels(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    symbol: str | None = None,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[ReplayCancelRecord]:
    """
    分页查询回测报告撤单记录。
    """
    return service.list_cancels(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        start_date=start_date,
        end_date=end_date,
        symbol=symbol,
        order=order,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/dividends", operation_id="list_backtest_dividends")
def list_backtest_dividends(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    symbol: str | None = None,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestDividendRecord]:
    """
    分页查询回测报告除权派息与送转股流水。
    """
    return service.list_dividends(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        start_date=start_date,
        end_date=end_date,
        symbol=symbol,
        order=order,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/positions", operation_id="list_backtest_positions")
def list_backtest_positions(
    service: BacktestsDep,
    report_id: str,
    unit_id: str | None = None,
    trading_date: date | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    symbol: str | None = None,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestDailyPosition]:
    """
    分页查询回测报告每日收盘持仓快照。
    """
    return service.list_daily_positions(
        report_id,
        unit_id=unit_id,
        trading_date=trading_date,
        start_date=start_date,
        end_date=end_date,
        symbol=symbol,
        order=order,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/decisions", operation_id="list_backtest_decisions")
def list_backtest_decisions(
    service: BacktestsDep,
    report_id: str,
    category: BacktestDecisionCategory,
    reason: str | None = None,
    workflow_id: str | None = None,
    entry_id: str | None = None,
    unit_id: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestDecision]:
    """
    分页查询回测报告规划跳过和仓位调整记录。
    """
    return service.list_decisions(
        report_id,
        category=category,
        reason=reason,
        workflow_id=workflow_id,
        entry_id=entry_id,
        unit_id=unit_id,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/runs", operation_id="list_backtest_runs")
def list_backtest_runs(
    service: BacktestsDep,
    report_id: str,
    trading_date: date | None = None,
    run_id: str | None = None,
    workflow_id: str | None = None,
    entry_id: str | None = None,
    has_trade_action: bool | None = None,
    has_issue: bool | None = None,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BacktestRoundSummary]:
    """
    分页查询回测报告运行轮次摘要列表。
    """
    return service.list_rounds(
        report_id,
        trading_date=trading_date,
        run_id=run_id,
        workflow_id=workflow_id,
        entry_id=entry_id,
        has_trade_action=has_trade_action,
        has_issue=has_issue,
        order=order,
        offset=offset,
        limit=limit,
    )


@router.get("/backtests/{report_id}/runs/{run_id}", operation_id="get_backtest_run")
def get_backtest_run(
    service: BacktestsDep,
    report_id: str,
    run_id: str,
) -> BacktestRunDetail:
    """
    查询回测报告单轮完整复盘详情。
    """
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
    """
    查询回测报告单轮指定节点输出端口的执行摘要。
    """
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
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    """
    分页查询回测报告单轮指定节点输出端口的有效成员列表。
    """
    return service.port_members(report_id, run_id, node_id, port_id, order=order, offset=offset, limit=limit)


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
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    """
    分页查询回测报告单轮指定节点输出端口的跳过成员列表。
    """
    return service.port_members(
        report_id,
        run_id,
        node_id,
        port_id,
        order=order,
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
    """
    在回测报告单轮中按证券代码或简称检索流向轨迹与交易证据。
    """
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
    """
    在回测报告单轮中反查单个证券或持仓主体的逐节点求值轨迹。
    """
    sec = Security(market, code)
    subject = PositionKey(unit_id, sec) if unit_id else sec
    return service.member_trace(report_id, run_id, subject)


@router.post("/workflows/{workflow_id}/replay", operation_id="start_canvas_replay")
def start_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    body: CanvasReplayRequest,
) -> CanvasReplaySessionSummary:
    """
    对指定工作流草稿或已保存修订执行历史画布回放。
    """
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
    """
    协作取消工作流在途画布回放执行。
    """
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
    """
    将画布回放临时会话零重算转存为持久化正式回测报告。
    """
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
    """
    读取画布回放临时会话摘要与逐日轮次时间轴。
    """
    return manager.get_summary(workflow_id, session_id)


@router.delete("/workflows/{workflow_id}/replay/{session_id}", operation_id="delete_canvas_replay")
def delete_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
) -> CanvasReplayDeleteResult:
    """
    清除画布回放临时会话。
    """
    return manager.delete_session(workflow_id, session_id)


@router.get("/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}", operation_id="get_canvas_replay_run")
def get_canvas_replay_run(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
) -> CanvasReplayRunDetail:
    """
    读取画布回放单轮完整追溯详情。
    """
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
    """
    读取画布回放单轮指定节点输出端口摘要。
    """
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
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    """
    分页查询画布回放单轮指定节点输出端口有效成员。
    """
    return manager.port_members(
        workflow_id, session_id, run_id, node_id, port_id, order=order, offset=offset, limit=limit
    )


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
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    """
    分页查询画布回放单轮指定节点输出端口跳过成员。
    """
    return manager.port_members(
        workflow_id,
        session_id,
        run_id,
        node_id,
        port_id,
        order=order,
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
    """
    在画布回放单轮中按证券代码或简称检索流向轨迹与交易证据。
    """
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
    """
    在画布回放单轮中反查单个证券或持仓主体的逐节点求值轨迹。
    """
    sec = Security(market, code)
    subject = PositionKey(unit_id, sec) if unit_id else sec
    return manager.member_trace(workflow_id, session_id, run_id, subject)
