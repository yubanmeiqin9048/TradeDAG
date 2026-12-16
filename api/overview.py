"""
总览默认首页聚合查询路由；在单次短只读事务读取账本、执行与工作流快照后，配合非阻断行情估值返回一致视图，绝不触发外部终端访问。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from account.service import AccountService
from api.dependencies import AdminDep
from api.forms import OverviewCounts, OverviewFill, WorkbenchOverview
from api.status import _capability_service_status
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from contracts.common import Clock, Problem, Rejected, Security
from contracts.data import MarketData, Quote
from contracts.ledger import Lot, TradingEnvironment
from execution_rules.service import WorkbenchExecution
from portfolio.ledger import WorkbenchLedger
from portfolio.valuation import live_account_overview, overview_unit
from scheduler.service import WorkflowService

_BEIJING = timezone(timedelta(hours=8))
_ZERO = Decimal(0)
_QUOTE_TIMEOUT = timedelta(seconds=2)


async def _execution(request: Request) -> WorkbenchExecution:
    return request.app.state.execution


async def _workflows(request: Request) -> WorkflowService:
    return request.app.state.workflows


async def _ledger(request: Request) -> WorkbenchLedger:
    return request.app.state.ledger


async def _account(request: Request) -> AccountService:
    return request.app.state.account


async def _market(request: Request) -> MarketData:
    return request.app.state.market


async def _clock(request: Request) -> Clock:
    return request.app.state.clock


type ExecutionDep = Annotated[WorkbenchExecution, Depends(_execution)]
type WorkflowsDep = Annotated[WorkflowService, Depends(_workflows)]
type LedgerDep = Annotated[WorkbenchLedger, Depends(_ledger)]
type AccountDep = Annotated[AccountService, Depends(_account)]
type MarketDep = Annotated[MarketData, Depends(_market)]
type ClockDep = Annotated[Clock, Depends(_clock)]
type FillsLimit = Annotated[int, Query(ge=1, le=50)]

router = APIRouter(prefix="/api/workbench", tags=["P08"])


def _fetch_quotes(
    market: MarketData,
    securities: tuple[Security, ...],
    now: datetime,
) -> tuple[dict[Security, Quote], str | None]:
    """
    以短截止批量读取估值所需现价与昨收；行情不可用或超时时降级为空映射并说明原因，不阻塞总览返回。
    """
    if not securities:
        return {}, None
    try:
        raw = market.quote_many(securities, now + _QUOTE_TIMEOUT, fields=("last", "previous_close"))
    except Rejected as exc:
        return {}, exc.problem.message or "行情服务暂不可用"
    except Exception:  # noqa: BLE001  只读总览隔离行情异常，未知估值以空值与中文原因呈现。
        return {}, "行情读取暂不可用"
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
    account: AccountDep,
    market: MarketDep,
    clock: ClockDep,
    admin: AdminDep,
    environment: TradingEnvironment | None = None,
    fills_limit: FillsLimit = 10,
) -> WorkbenchOverview:
    """
    聚合工作台默认首页快照：真实账户四项资产指标、全范围四项工作状态统计、可筛选活跃交易单元表与最近成交。
    普通只读访问绝不触发外部终端连接或账户刷新，行情缺失或终端未连接时明确返回空值与中文原因。

    :param execution: 交易执行服务，提供计划、原单与成交只读查询。
    :param workflows: 工作流服务，提供运行中工作流与当日异常轮次统计。
    :param ledger: 资产账本服务，提供交易单元、持仓批次、已实现盈亏与费用映射。
    :param account: 账户服务，提供已保存账户推算基准与资源视图。
    :param market: 共享行情服务，用于持仓估值与当日盈亏。
    :param clock: 工作台统一时钟。
    :param admin: 后台管理依赖，用于被动读取终端能力状态。
    :param environment: 可选交易单元表环境筛选（live 或 simulated）；为空时返回全部活跃单元。
    :param fills_limit: 最近成交返回条数上限（默认 10，最大 50）。
    :return: 单一快照一致的总览视图。
    """
    now = clock.now()
    today = now.astimezone(_BEIJING).date()
    execution.expire_due_plans(now)

    with execution.uow.read() as tx:
        resources = account.account_resources(tx)
        projected_total_cash = account.projected_total_cash_in_tx(tx)
        today_live_fills = ledger.live_fills_on_day_in_tx(tx, today)

        active_workflows, running_workflows = workflows.workflow_activity_counts_in_tx(tx)
        pending_plans_total = len(execution.pending_plans_in_tx(tx))
        order_summary = execution.order_summary_in_tx(tx)
        open_orders_total = order_summary.tracking + order_summary.needs_evidence
        unknown_orders_total = len(execution.unknown_orders_in_tx(tx))
        evidence_orders_total = len(execution.evidence_orders_in_tx(tx))
        all_failed_runs = workflows.runs_in_tx(tx, status="failed", limit=None)
        all_timed_out_runs = workflows.runs_in_tx(tx, status="timed_out", limit=None)
        today_failed_total = sum(1 for r in all_failed_runs if r.started_at.astimezone(_BEIJING).date() == today)
        today_timed_out_total = sum(1 for r in all_timed_out_runs if r.started_at.astimezone(_BEIJING).date() == today)

        all_units = ledger.units(tx, ())
        unit_name_map = {u.unit_id: u.config.name for u in all_units}
        scoped_units = tuple(
            u for u in all_units if not u.archived and (environment is None or u.environment == environment)
        )
        scoped_unit_ids = tuple(u.unit_id for u in scoped_units)
        scoped_lots = ledger.lots(tx, scoped_unit_ids) if scoped_unit_ids else ()
        realized_by_unit = ledger.unit_realized_pnl_in_tx(tx, scoped_unit_ids) if scoped_unit_ids else {}

        fee_by_fill = ledger.fill_fees_in_tx(tx)
        all_fills = execution.list_fill_records_in_tx(tx, fee_by_fill=fee_by_fill)

    terminal_status = _capability_service_status(admin, TERMINAL_CAPABILITY_ID)

    # 收集需要估值的去重证券集合（仅在需要时发起一次批量行情读取）。
    needed_securities: list[Security] = []
    if (
        terminal_status.state == "available"
        and resources.baseline is not None
        and not any(issue.scope in ("all", "holdings", "security") for issue in resources.issues)
    ):
        needed_securities.extend(holding.security for holding in resources.holdings if holding.shares)
        needed_securities.extend(sec for sec, _, _, _, _ in today_live_fills)
    needed_securities.extend(lot.position.security for lot in scoped_lots if lot.remaining_shares > 0)
    unique_securities = tuple(dict.fromkeys(needed_securities))
    quotes, market_error = _fetch_quotes(market, unique_securities, clock.now())

    live_account = live_account_overview(
        terminal_status=terminal_status,
        resources=resources,
        projected_total_cash=projected_total_cash,
        today_live_fills=today_live_fills,
        quotes=quotes,
        market_error=market_error,
    )

    lots_by_unit: defaultdict[str, list[Lot]] = defaultdict(list)
    for lot in scoped_lots:
        lots_by_unit[lot.position.unit_id].append(lot)

    unit_views = tuple(
        overview_unit(
            unit,
            lots_by_unit.get(unit.unit_id, []),
            realized_by_unit.get(unit.unit_id, _ZERO),
            quotes,
            market_error,
        )
        for unit in scoped_units
    )

    recent_fills = tuple(
        OverviewFill(
            fill_id=record.fill_id,
            order_id=record.order_id,
            plan_id=record.plan_id,
            unit_id=record.position.unit_id,
            unit_name=unit_name_map.get(record.position.unit_id, record.position.unit_id),
            environment=record.environment,
            security=record.position.security,
            side=record.side,
            price=record.price,
            shares=record.shares,
            amount=record.amount,
            fee=record.fee,
            trading_date=record.trading_date,
            filled_at=record.filled_at,
        )
        for record in all_fills[:fills_limit]
    )

    anomalies_total = unknown_orders_total + evidence_orders_total + today_failed_total + today_timed_out_total

    return WorkbenchOverview(
        live_account=live_account,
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
        units=unit_views,
        units_total=len(unit_views),
        recent_fills=recent_fills,
        fills_total=len(all_fills),
        environment=environment,
        refreshed_at=clock.now(),
    )
