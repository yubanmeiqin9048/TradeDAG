"""
总览交易数据分析看板聚合查询路由；单次只读事务读取账本记账、持仓批次与工作状态统计，
配合非阻断现价估值返回完整交易绩效、收益曲线、历史买入收益与归因排行，绝不触发外部终端访问。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from api.forms import OverviewCounts, WorkbenchOverview
from contracts.boundaries import capture_untrusted
from contracts.common import BEIJING, Clock, Problem, Rejected, Security
from contracts.data import MarketData, Quote
from contracts.ledger import TradingEnvironment
from contracts.workbench import OverviewRange
from execution_rules.service import WorkbenchExecution
from portfolio.ledger import WorkbenchLedger
from portfolio.valuation import build_overview_analytics
from scheduler.service import WorkflowService

_QUOTE_TIMEOUT = timedelta(seconds=2)


async def _execution(request: Request) -> WorkbenchExecution:
    return request.app.state.execution


async def _workflows(request: Request) -> WorkflowService:
    return request.app.state.workflows


async def _ledger(request: Request) -> WorkbenchLedger:
    return request.app.state.ledger


async def _market(request: Request) -> MarketData:
    return request.app.state.market


async def _clock(request: Request) -> Clock:
    return request.app.state.clock


type ExecutionDep = Annotated[WorkbenchExecution, Depends(_execution)]
type WorkflowsDep = Annotated[WorkflowService, Depends(_workflows)]
type LedgerDep = Annotated[WorkbenchLedger, Depends(_ledger)]
type MarketDep = Annotated[MarketData, Depends(_market)]
type ClockDep = Annotated[Clock, Depends(_clock)]

router = APIRouter(prefix="/api/workbench", tags=["P08"])


def _fetch_quotes(
    market: MarketData,
    securities: tuple[Security, ...],
    now: datetime,
) -> tuple[dict[Security, Quote], str | None]:
    """
    以短截止批量读取未平仓持仓估值所需现价；行情不可用或超时时降级为空映射并说明原因，不阻塞总览返回。
    """
    if not securities:
        return {}, None
    outcome = capture_untrusted(
        lambda: market.quote_many(securities, now + _QUOTE_TIMEOUT, fields=("last",)),
        catch_system_exit=False,
    )
    if outcome.failure is not None:
        if isinstance(outcome.failure, Rejected):
            return {}, outcome.failure.problem.message or "行情服务暂不可用"
        return {}, "行情读取暂不可用"
    raw = outcome.value
    assert raw is not None
    quotes: dict[Security, Quote] = {}
    for security, entry in raw.items():
        if isinstance(entry, Quote):
            quotes[security] = entry
        elif isinstance(entry, Problem):
            continue
    return quotes, None


@router.get("/overview", operation_id="workbench_overview")
def workbench_overview(
    execution: ExecutionDep,
    workflows: WorkflowsDep,
    ledger: LedgerDep,
    market: MarketDep,
    clock: ClockDep,
    environment: TradingEnvironment | None = None,
    range: OverviewRange = "all",
) -> WorkbenchOverview:
    """
    聚合总览交易数据分析看板快照：全范围工作状态脉搏计数、核心交易绩效 KPI、
    收益曲线与每日盈亏、每笔平仓收益明细、历史买入归因收益及单元/标的归因排行。
    普通只读访问绝不触发外部终端连接或账户刷新，行情缺失时严格返回空值与中文原因。

    :param execution: 交易执行服务，提供计划与原单只读计数。
    :param workflows: 工作流服务，提供运行中工作流与当日异常轮次统计。
    :param ledger: 资产账本服务，提供交易单元、活动持仓批次与按入账次序排列的成交记账。
    :param market: 共享行情服务，用于当前未平仓持仓现价估值。
    :param clock: 工作台统一时钟。
    :param environment: 可选交易环境筛选（live 或 simulated）；为空时统计全部活跃单元。
    :param range: 统计时间范围（7d、30d、90d 或 all，默认 all）。
    :return: 单一快照一致的交易数据分析总览视图。
    """
    now = clock.now()
    today = now.astimezone(BEIJING).date()
    execution.expire_due_plans(now)

    with execution.uow.read() as tx:
        active_workflows, running_workflows = workflows.workflow_activity_counts_in_tx(tx)
        pending_plans_total = len(execution.pending_plans_in_tx(tx))
        order_summary = execution.order_summary_in_tx(tx)
        open_orders_total = order_summary.tracking + order_summary.needs_evidence
        unknown_orders_total = len(execution.unknown_orders_in_tx(tx))
        evidence_orders_total = len(execution.evidence_orders_in_tx(tx))
        all_failed_runs = workflows.runs_in_tx(tx, status="failed", limit=None)
        all_timed_out_runs = workflows.runs_in_tx(tx, status="timed_out", limit=None)
        today_failed_total = sum(1 for r in all_failed_runs if r.started_at.astimezone(BEIJING).date() == today)
        today_timed_out_total = sum(1 for r in all_timed_out_runs if r.started_at.astimezone(BEIJING).date() == today)

        all_units = ledger.units(tx, ())
        scoped_units = tuple(
            u for u in all_units if not u.archived and (environment is None or u.environment == environment)
        )
        scoped_unit_ids = tuple(u.unit_id for u in scoped_units)
        scoped_lots = ledger.lots(tx, scoped_unit_ids) if scoped_unit_ids else ()
        scoped_postings = ledger.ledger_postings_in_tx(tx, scoped_unit_ids) if scoped_unit_ids else ()

    needed_securities = tuple(dict.fromkeys(lot.position.security for lot in scoped_lots if lot.remaining_shares > 0))
    quotes, market_error = _fetch_quotes(market, needed_securities, clock.now())

    analytics = build_overview_analytics(
        units=scoped_units,
        postings=scoped_postings,
        active_lots=scoped_lots,
        quotes=quotes,
        market_error=market_error,
        today=today,
        span=range,
    )

    anomalies_total = unknown_orders_total + evidence_orders_total + today_failed_total + today_timed_out_total

    return WorkbenchOverview(
        counts=OverviewCounts(
            running_workflows=running_workflows,
            active_workflows=active_workflows,
            pending_plans=pending_plans_total,
            open_orders=open_orders_total,
            anomalies=anomalies_total,
            unknown_orders=unknown_orders_total,
            evidence_orders=evidence_orders_total,
            failed_runs=today_failed_total,
            timed_out_runs=today_timed_out_total,
        ),
        summary=analytics.summary,
        equity_curve=analytics.equity_curve,
        closed_trades=analytics.closed_trades,
        buy_records=analytics.buy_records,
        unit_stats=analytics.unit_stats,
        security_stats=analytics.security_stats,
        environment=environment,
        range=range,
        refreshed_at=clock.now(),
    )
