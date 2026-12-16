"""
基于同一账本快照和共享报价，分别核算真实证券账户与交易单元的资产和盈亏。
"""

from collections import defaultdict
from decimal import Decimal
from typing import Literal

from contracts.common import Security, Side
from contracts.data import Quote
from contracts.ledger import AccountResources, Lot, Unit
from contracts.workbench import OverviewLiveAccount, OverviewUnit, ServiceStatus

_ZERO = Decimal(0)


def live_account_overview(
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


def overview_unit(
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
