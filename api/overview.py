"""
总览默认首页聚合查询路由；在单次短只读事务读取账本、执行与工作流快照后，配合非阻断行情估值返回一致视图，绝不触发外部终端访问。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from account.service import AccountService
from api.dependencies import AdminDep
from api.forms import (
    OverviewCounts,
    OverviewFill,
    OverviewLiveAccount,
    OverviewUnit,
    WorkbenchOverview,
)
from api.status import _capability_service_status
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from contracts.common import Clock, Problem, Rejected, Security, Side
from contracts.data import MarketData, Quote
from contracts.ledger import AccountResources, Lot, TradingEnvironment, Unit
from contracts.workbench import ServiceStatus
from execution_rules.service import WorkbenchExecution
from portfolio.ledger import WorkbenchLedger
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


def _live_account_overview(
    *,
    terminal_status: ServiceStatus,
    resources: AccountResources,
    projected_total_cash: Decimal | None,
    today_live_fills: tuple[tuple[Security, Side, int, Decimal, Decimal], ...],
    quotes: dict[Security, Quote],
    market_error: str | None,
) -> OverviewLiveAccount:
    """
    严格基于真实证券账户推算基准与有效行情计算四项实盘指标；未连接或任一依赖缺失时返回空值与原因，绝不补零。
    """
    terminal_state: Literal["available", "limited", "failed", "unknown"] = (
        terminal_status.state if terminal_status.state in ("available", "limited", "failed", "unknown") else "unknown"
    )
    snapshot_received_at = resources.baseline.snapshot_received_at if resources.baseline is not None else None
    covered_through = resources.baseline.covered_through if resources.baseline is not None else None

    if terminal_state != "available":
        reason = terminal_status.reason or (
            "未启用终端插件，实盘账户未连接"
            if terminal_status.plugin_state in ("unselected", "unavailable")
            else "真实账户终端未连接"
        )
        return OverviewLiveAccount(
            connected=False,
            terminal_state=terminal_state,
            status_reason=reason,
            total_asset=None,
            total_asset_reason=reason,
            available_cash=None,
            available_cash_reason=reason,
            market_value=None,
            market_value_reason=reason,
            daily_pnl=None,
            daily_pnl_reason=reason,
            snapshot_received_at=snapshot_received_at,
            covered_through=covered_through,
        )

    all_issue = next((issue.reason for issue in resources.issues if issue.scope == "all"), None)
    if resources.baseline is None or all_issue is not None:
        reason = all_issue or "尚无当日实盘账户核对基准，请先刷新核对账户"
        return OverviewLiveAccount(
            connected=True,
            terminal_state=terminal_state,
            status_reason=reason,
            total_asset=None,
            total_asset_reason=reason,
            available_cash=None,
            available_cash_reason=reason,
            market_value=None,
            market_value_reason=reason,
            daily_pnl=None,
            daily_pnl_reason=reason,
            snapshot_received_at=snapshot_received_at,
            covered_through=covered_through,
        )

    cash_issue = next((issue.reason for issue in resources.issues if issue.scope == "cash"), None)
    available_cash = resources.available_cash
    available_cash_reason: str | None = None
    if available_cash is None:
        available_cash_reason = cash_issue or "现金证据不可用"
    elif projected_total_cash is None:
        available_cash_reason = cash_issue or "快照缺少冻结现金证据"

    holdings_issue = next((issue.reason for issue in resources.issues if issue.scope in ("holdings", "security")), None)
    holdings_known = holdings_issue is None and all(h.shares is not None for h in resources.holdings)

    market_value: Decimal | None = None
    market_value_reason: str | None = None
    if not holdings_known:
        market_value_reason = holdings_issue or "实盘持仓证据不可用"
    elif not resources.holdings:
        market_value = _ZERO
    else:
        mv_total = _ZERO
        missing_last = False
        for holding in resources.holdings:
            assert holding.shares is not None
            quote = quotes.get(holding.security)
            if quote is None or quote.last is None:
                missing_last = True
                break
            mv_total += quote.last * holding.shares
        if missing_last:
            market_value_reason = market_error or "部分实盘持仓缺少有效现价"
        else:
            market_value = mv_total

    total_asset: Decimal | None = None
    total_asset_reason: str | None = None
    if projected_total_cash is not None and market_value is not None:
        total_asset = projected_total_cash + market_value
    else:
        total_asset_reason = available_cash_reason or market_value_reason or "实盘总资产依赖现金与持仓市值"

    daily_pnl: Decimal | None = None
    daily_pnl_reason: str | None = None
    if not holdings_known:
        daily_pnl_reason = holdings_issue or "实盘持仓证据不可用"
    else:
        end_shares: dict[Security, int] = {
            h.security: h.shares for h in resources.holdings if h.shares is not None and h.shares > 0
        }
        bought_shares: defaultdict[Security, int] = defaultdict(int)
        sold_shares: defaultdict[Security, int] = defaultdict(int)
        bought_cost: defaultdict[Security, Decimal] = defaultdict(lambda: _ZERO)
        sold_proceeds: defaultdict[Security, Decimal] = defaultdict(lambda: _ZERO)
        for sec, side, qty, amount, fee in today_live_fills:
            if side == "buy":
                bought_shares[sec] += qty
                bought_cost[sec] += amount + fee
            else:
                sold_shares[sec] += qty
                sold_proceeds[sec] += amount - fee

        involved = set(end_shares) | set(bought_shares) | set(sold_shares)
        if not involved:
            daily_pnl = _ZERO
        else:
            pnl_total = _ZERO
            pnl_problem: str | None = None
            for sec in involved:
                end_q = end_shares.get(sec, 0)
                start_q = end_q - bought_shares[sec] + sold_shares[sec]
                if start_q < 0:
                    pnl_problem = "实盘持仓与当日成交口径待核对"
                    break
                quote = quotes.get(sec)
                end_val = _ZERO
                if end_q > 0:
                    if quote is None or quote.last is None:
                        pnl_problem = market_error or "部分实盘持仓缺少有效现价"
                        break
                    end_val = quote.last * end_q
                start_val = _ZERO
                if start_q > 0:
                    if quote is None or quote.previous_close is None:
                        pnl_problem = market_error or "部分实盘证券缺少有效昨收价"
                        break
                    start_val = quote.previous_close * start_q
                pnl_total += (end_val - start_val) + sold_proceeds[sec] - bought_cost[sec]
            if pnl_problem is None:
                daily_pnl = pnl_total
            else:
                daily_pnl_reason = pnl_problem

    status_reason = cash_issue or holdings_issue
    return OverviewLiveAccount(
        connected=True,
        terminal_state=terminal_state,
        status_reason=status_reason,
        total_asset=total_asset,
        total_asset_reason=total_asset_reason,
        available_cash=available_cash,
        available_cash_reason=available_cash_reason,
        market_value=market_value,
        market_value_reason=market_value_reason,
        daily_pnl=daily_pnl,
        daily_pnl_reason=daily_pnl_reason,
        snapshot_received_at=snapshot_received_at,
        covered_through=covered_through,
    )


def _overview_unit(
    unit: Unit,
    lots: list[Lot],
    realized_pnl: Decimal,
    quotes: dict[Security, Quote],
    market_error: str | None,
) -> OverviewUnit:
    """
    基于单元现金、活跃持仓批次、当期已实现盈亏与有效现价计算单元总资产、持仓数与盈亏（排除资金调整）。
    """
    available_cash = max(_ZERO, unit.cash - unit.reserved_cash)
    by_security: defaultdict[Security, list[Lot]] = defaultdict(list)
    for lot in lots:
        if lot.remaining_shares > 0:
            by_security[lot.position.security].append(lot)
    position_count = len(by_security)

    if position_count == 0:
        market_value: Decimal | None = _ZERO
        total_asset: Decimal | None = unit.cash
        unrealized_pnl: Decimal | None = _ZERO
        pnl: Decimal | None = realized_pnl
        valuation_reason: str | None = None
    else:
        mv_total = _ZERO
        cost_total = _ZERO
        missing_quote = False
        for sec, sec_lots in by_security.items():
            quote = quotes.get(sec)
            if quote is None or quote.last is None:
                missing_quote = True
                break
            sec_shares = sum(item.remaining_shares for item in sec_lots)
            mv_total += quote.last * sec_shares
            cost_total += sum((item.remaining_amount + item.remaining_fee for item in sec_lots), _ZERO)
        if missing_quote:
            market_value = None
            total_asset = None
            unrealized_pnl = None
            pnl = None
            valuation_reason = market_error or "部分持仓缺少有效现价"
        else:
            market_value = mv_total
            total_asset = unit.cash + mv_total
            unrealized_pnl = mv_total - cost_total
            pnl = realized_pnl + unrealized_pnl
            valuation_reason = None

    return OverviewUnit(
        unit_id=unit.unit_id,
        name=unit.config.name,
        environment=unit.environment,
        archived=unit.archived,
        cash=unit.cash,
        reserved_cash=unit.reserved_cash,
        available_cash=available_cash,
        position_count=position_count,
        market_value=market_value,
        total_asset=total_asset,
        realized_pnl=realized_pnl,
        unrealized_pnl=unrealized_pnl,
        pnl=pnl,
        valuation_reason=valuation_reason,
        occupied_holding_quota=unit.occupied_holding_quota,
        max_holdings=unit.config.max_holdings,
        has_blockers=bool(unit.blockers),
        submission_paused=unit.submission_paused,
    )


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

    live_account = _live_account_overview(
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
        _overview_unit(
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
