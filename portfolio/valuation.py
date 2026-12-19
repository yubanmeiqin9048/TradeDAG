"""
基于同一账本事务快照与共享报价，重放 FIFO 成交成本并计算总览交易数据分析指标：
核心绩效 KPI、每日收益曲线与回撤、每笔平仓收益、历史买入归因收益及单元/标的归因排行。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from contracts.common import Security
from contracts.data import Quote
from contracts.ledger import Lot, TradingEnvironment, Unit
from contracts.workbench import (
    OverviewBuyPerformance,
    OverviewClosedTrade,
    OverviewDailyPnl,
    OverviewPerformanceSummary,
    OverviewRange,
    OverviewSecurityPerformance,
    OverviewUnitPerformance,
)
from storage.portfolio import LedgerPosting

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_CENT = Decimal("0.01")
_COST_QUANT = Decimal("0.001")
_DAYS_QUANT = Decimal("0.1")

_RANGE_DAYS: dict[OverviewRange, int | None] = {
    "7d": 7,
    "30d": 30,
    "90d": 90,
    "all": None,
}


@dataclass(frozen=True)
class OverviewAnalytics:
    """
    总览数据分析聚合结果，供 `GET /api/workbench/overview` 直接组装响应。
    """

    summary: OverviewPerformanceSummary
    equity_curve: tuple[OverviewDailyPnl, ...]
    closed_trades: tuple[OverviewClosedTrade, ...]
    buy_records: tuple[OverviewBuyPerformance, ...]
    unit_stats: tuple[OverviewUnitPerformance, ...]
    security_stats: tuple[OverviewSecurityPerformance, ...]


@dataclass
class _BuyLotReplay:
    fill_id: str
    order_id: str
    plan_id: str
    unit_id: str
    unit_name: str
    environment: TradingEnvironment
    security: Security
    bought_date: date
    bought_shares: int
    bought_cost: Decimal
    remaining_shares: int
    remaining_amount: Decimal
    remaining_fee: Decimal
    sold_shares: int = 0
    sold_realized_pnl: Decimal = _ZERO
    last_sold_date: date | None = None


@dataclass(frozen=True)
class _OpenValuation:
    holding_count: int
    cost: Decimal
    market_value: Decimal | None
    unrealized: Decimal | None
    unrealized_pct: Decimal | None
    valuation_reason: str | None
    unit_unrealized: dict[str, Decimal]
    unit_unrealized_reason: dict[str, str]
    unit_open_positions: dict[str, int]
    sec_unrealized: dict[Security, Decimal]
    sec_unrealized_reason: dict[Security, str]
    sec_known_obj: dict[tuple[str, str], Security]


def _pct(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator <= _ZERO:
        return None
    return ((numerator * _HUNDRED) / denominator).quantize(_CENT, rounding=ROUND_HALF_UP)


def _ratio(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator <= _ZERO:
        return None
    return (numerator / denominator).quantize(_CENT, rounding=ROUND_HALF_UP)


def _cutoff_date(today: date, span: OverviewRange) -> date | None:
    days = _RANGE_DAYS[span]
    if days is None:
        return None
    return today - timedelta(days=days - 1)


def _allocate_part(total: Decimal, take: int, shares: int, *, final: bool) -> Decimal:
    if final:
        return total
    return (total * take / shares).quantize(_CENT, rounding=ROUND_HALF_UP)


def _replay_fifo(
    postings: tuple[LedgerPosting, ...], unit_map: dict[str, Unit]
) -> tuple[list[_BuyLotReplay], list[OverviewClosedTrade]]:
    all_buys: list[_BuyLotReplay] = []
    open_buys_by_key: defaultdict[tuple[str, str | None, str, str], list[_BuyLotReplay]] = defaultdict(list)
    all_closed: list[OverviewClosedTrade] = []
    for posting in postings:
        unit = unit_map.get(posting.unit_id)
        if unit is None:
            continue
        key = (posting.unit_id, posting.cycle_id, posting.security.market, posting.security.code)
        if posting.side == "buy":
            replay = _BuyLotReplay(
                fill_id=posting.fill_id,
                order_id=posting.order_id,
                plan_id=posting.plan_id,
                unit_id=posting.unit_id,
                unit_name=unit.config.name,
                environment=posting.environment,
                security=posting.security,
                bought_date=posting.trading_date,
                bought_shares=posting.shares,
                bought_cost=posting.amount + posting.fee,
                remaining_shares=posting.shares,
                remaining_amount=posting.amount,
                remaining_fee=posting.fee,
            )
            all_buys.append(replay)
            open_buys_by_key[key].append(replay)
            continue
        net_proceeds = posting.amount - posting.fee
        realized_pnl = net_proceeds - posting.cost_removed
        eligible = [b for b in open_buys_by_key[key] if b.remaining_shares > 0 and b.bought_date < posting.trading_date]
        earliest_buy: date | None = None
        needed = posting.shares
        matched_shares = 0
        allocated_proceeds = _ZERO
        total_eligible = sum(b.remaining_shares for b in eligible)
        can_match_all = total_eligible >= needed
        for buy in eligible:
            take = min(needed, buy.remaining_shares)
            if take <= 0:
                continue
            if earliest_buy is None:
                earliest_buy = buy.bought_date
            left = buy.remaining_shares - take
            amt_part = _allocate_part(buy.remaining_amount, take, buy.remaining_shares, final=left == 0)
            fee_part = _allocate_part(buy.remaining_fee, take, buy.remaining_shares, final=left == 0)
            cost_part = amt_part + fee_part
            matched_shares += take
            if can_match_all and matched_shares == posting.shares:
                proceeds_part = net_proceeds - allocated_proceeds
            else:
                proceeds_part = _allocate_part(net_proceeds, take, posting.shares, final=False)
            allocated_proceeds += proceeds_part
            buy.remaining_shares = left
            buy.remaining_amount -= amt_part
            buy.remaining_fee -= fee_part
            buy.sold_shares += take
            buy.sold_realized_pnl += proceeds_part - cost_part
            buy.last_sold_date = posting.trading_date
            needed -= take
            if needed == 0:
                break
        holding_days = max(0, (posting.trading_date - earliest_buy).days) if earliest_buy is not None else None
        all_closed.append(
            OverviewClosedTrade(
                fill_id=posting.fill_id,
                order_id=posting.order_id,
                plan_id=posting.plan_id,
                unit_id=posting.unit_id,
                unit_name=unit.config.name,
                environment=posting.environment,
                security=posting.security,
                trading_date=posting.trading_date,
                buy_date=earliest_buy,
                holding_days=holding_days,
                shares=posting.shares,
                cost=posting.cost_removed,
                proceeds=net_proceeds,
                fee=posting.fee,
                realized_pnl=realized_pnl,
                return_pct=_pct(realized_pnl, posting.cost_removed),
            )
        )
    return all_buys, all_closed


def _daily_curve(postings: list[LedgerPosting]) -> tuple[tuple[OverviewDailyPnl, ...], Decimal]:
    daily_realized: defaultdict[date, Decimal] = defaultdict(lambda: _ZERO)
    daily_buys: defaultdict[date, int] = defaultdict(int)
    daily_sells: defaultdict[date, int] = defaultdict(int)
    daily_fees: defaultdict[date, Decimal] = defaultdict(lambda: _ZERO)
    for p in postings:
        daily_fees[p.trading_date] += p.fee
        if p.side == "buy":
            daily_buys[p.trading_date] += 1
        else:
            daily_sells[p.trading_date] += 1
            daily_realized[p.trading_date] += p.amount - p.fee - p.cost_removed
    curve: list[OverviewDailyPnl] = []
    cumulative = _ZERO
    peak = _ZERO
    max_drawdown = _ZERO
    for day in sorted(set(daily_fees.keys())):
        day_pnl = daily_realized[day]
        cumulative += day_pnl
        peak = max(peak, cumulative)
        dd = peak - cumulative
        max_drawdown = max(max_drawdown, dd)
        curve.append(
            OverviewDailyPnl(
                trading_date=day,
                realized_pnl=day_pnl,
                cumulative_pnl=cumulative,
                drawdown=dd,
                buy_count=daily_buys[day],
                sell_count=daily_sells[day],
                fees=daily_fees[day],
            )
        )
    return tuple(curve), max_drawdown


def _build_buy_views(
    scoped_buys: list[_BuyLotReplay],
    quotes: dict[Security, Quote],
    market_error: str | None,
    today: date,
) -> list[OverviewBuyPerformance]:
    buy_views: list[OverviewBuyPerformance] = []
    for buy in reversed(scoped_buys):
        avg_buy_price = (buy.bought_cost / Decimal(buy.bought_shares)).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
        if buy.remaining_shares == 0:
            status: Literal["open", "partial", "closed"] = "closed"
            last_price: Decimal | None = None
            unrealized: Decimal | None = _ZERO
            total_pnl: Decimal | None = buy.sold_realized_pnl
            reason: str | None = None
            end_day = buy.last_sold_date or buy.bought_date
        else:
            status = "partial" if buy.sold_shares > 0 else "open"
            end_day = today
            quote = quotes.get(buy.security)
            if quote is None or quote.last is None:
                last_price = None
                unrealized = None
                total_pnl = None
                reason = market_error or "缺少有效现价"
            else:
                last_price = quote.last
                rem_cost = buy.remaining_amount + buy.remaining_fee
                unrealized = quote.last * buy.remaining_shares - rem_cost
                total_pnl = buy.sold_realized_pnl + unrealized
                reason = None
        buy_views.append(
            OverviewBuyPerformance(
                fill_id=buy.fill_id,
                order_id=buy.order_id,
                plan_id=buy.plan_id,
                unit_id=buy.unit_id,
                unit_name=buy.unit_name,
                environment=buy.environment,
                security=buy.security,
                bought_date=buy.bought_date,
                bought_shares=buy.bought_shares,
                avg_buy_price=avg_buy_price,
                bought_cost=buy.bought_cost,
                status=status,
                sold_shares=buy.sold_shares,
                remaining_shares=buy.remaining_shares,
                last_price=last_price,
                holding_days=max(0, (end_day - buy.bought_date).days),
                realized_pnl=buy.sold_realized_pnl,
                unrealized_pnl=unrealized,
                total_pnl=total_pnl,
                return_pct=_pct(total_pnl, buy.bought_cost) if total_pnl is not None else None,
                valuation_reason=reason,
            )
        )
    return buy_views


def _value_open_positions(
    active_lots: tuple[Lot, ...],
    unit_map: dict[str, Unit],
    quotes: dict[Security, Quote],
    market_error: str | None,
) -> _OpenValuation:
    lots_by_unit_sec: defaultdict[tuple[str, Security], list[Lot]] = defaultdict(list)
    for lot in active_lots:
        if lot.remaining_shares > 0 and lot.position.unit_id in unit_map:
            lots_by_unit_sec[(lot.position.unit_id, lot.position.security)].append(lot)
    open_holding_count = len(lots_by_unit_sec)
    open_cost = _ZERO
    open_mv = _ZERO
    open_unrealized = _ZERO
    open_missing_reason: str | None = None
    unit_unrealized: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    unit_unrealized_reason: dict[str, str] = {}
    unit_open_positions: dict[str, int] = defaultdict(int)
    sec_unrealized: dict[Security, Decimal] = defaultdict(lambda: _ZERO)
    sec_unrealized_reason: dict[Security, str] = {}
    sec_known_obj: dict[tuple[str, str], Security] = {}
    for (uid, sec), sec_lots in lots_by_unit_sec.items():
        unit_open_positions[uid] += 1
        sec_key = (sec.market, sec.code)
        if sec.name or sec_key not in sec_known_obj:
            sec_known_obj[sec_key] = sec
        shares_qty = sum(item.remaining_shares for item in sec_lots)
        cost_qty = sum((item.remaining_amount + item.remaining_fee for item in sec_lots), _ZERO)
        open_cost += cost_qty
        quote = quotes.get(sec)
        if quote is None or quote.last is None:
            reason = market_error or "部分持仓缺少有效现价"
            if open_missing_reason is None:
                open_missing_reason = reason
            unit_unrealized_reason.setdefault(uid, reason)
            sec_unrealized_reason.setdefault(sec, reason)
        else:
            mv = quote.last * shares_qty
            unreal = mv - cost_qty
            open_mv += mv
            open_unrealized += unreal
            unit_unrealized[uid] += unreal
            sec_unrealized[sec] += unreal
    if open_holding_count == 0:
        summary_mv: Decimal | None = _ZERO
        summary_unrealized: Decimal | None = _ZERO
        summary_unrealized_pct: Decimal | None = None
    elif open_missing_reason is not None:
        summary_mv = None
        summary_unrealized = None
        summary_unrealized_pct = None
    else:
        summary_mv = open_mv
        summary_unrealized = open_unrealized
        summary_unrealized_pct = _pct(open_unrealized, open_cost)
    return _OpenValuation(
        open_holding_count,
        open_cost,
        summary_mv,
        summary_unrealized,
        summary_unrealized_pct,
        open_missing_reason,
        unit_unrealized,
        unit_unrealized_reason,
        unit_open_positions,
        sec_unrealized,
        sec_unrealized_reason,
        sec_known_obj,
    )


def _build_summary(
    scoped_postings: list[LedgerPosting],
    scoped_closed: list[OverviewClosedTrade],
    open_valuation: _OpenValuation,
    max_drawdown: Decimal,
) -> OverviewPerformanceSummary:
    buy_count = sum(1 for p in scoped_postings if p.side == "buy")
    sell_count = len(scoped_closed)
    total_fees = sum((p.fee for p in scoped_postings), _ZERO)
    realized_total = sum((t.realized_pnl for t in scoped_closed), _ZERO)
    wins = [t.realized_pnl for t in scoped_closed if t.realized_pnl > _ZERO]
    losses = [t.realized_pnl for t in scoped_closed if t.realized_pnl < _ZERO]
    flat_count = sell_count - len(wins) - len(losses)
    gross_profit = sum(wins, _ZERO)
    gross_loss = abs(sum(losses, _ZERO))
    win_rate_pct = _pct(Decimal(len(wins)), Decimal(sell_count)) if sell_count > 0 else None
    avg_trade_pnl = (
        (realized_total / Decimal(sell_count)).quantize(_CENT, rounding=ROUND_HALF_UP) if sell_count > 0 else None
    )
    valid_returns = [t.return_pct for t in scoped_closed if t.return_pct is not None]
    avg_trade_return_pct = (
        (sum(valid_returns, _ZERO) / Decimal(len(valid_returns))).quantize(_CENT, rounding=ROUND_HALF_UP)
        if valid_returns
        else None
    )
    profit_factor = _ratio(gross_profit, gross_loss) if gross_loss > _ZERO else None
    avg_win = (gross_profit / Decimal(len(wins))).quantize(_CENT, rounding=ROUND_HALF_UP) if wins else None
    avg_loss = (sum(losses, _ZERO) / Decimal(len(losses))).quantize(_CENT, rounding=ROUND_HALF_UP) if losses else None
    best_trade_pnl = max((t.realized_pnl for t in scoped_closed), default=None)
    worst_trade_pnl = min((t.realized_pnl for t in scoped_closed), default=None)
    valid_days = [t.holding_days for t in scoped_closed if t.holding_days is not None]
    avg_holding_days = (
        (Decimal(sum(valid_days)) / Decimal(len(valid_days))).quantize(_DAYS_QUANT, rounding=ROUND_HALF_UP)
        if valid_days
        else None
    )
    return OverviewPerformanceSummary(
        realized_pnl=realized_total,
        unrealized_pnl=open_valuation.unrealized,
        unrealized_pnl_pct=open_valuation.unrealized_pct,
        total_pnl=realized_total + open_valuation.unrealized if open_valuation.unrealized is not None else None,
        total_fees=total_fees,
        buy_count=buy_count,
        sell_count=sell_count,
        trade_count=buy_count + sell_count,
        win_count=len(wins),
        loss_count=len(losses),
        flat_count=flat_count,
        win_rate_pct=win_rate_pct,
        avg_trade_pnl=avg_trade_pnl,
        avg_trade_return_pct=avg_trade_return_pct,
        profit_factor=profit_factor,
        avg_win=avg_win,
        avg_loss=avg_loss,
        best_trade_pnl=best_trade_pnl,
        worst_trade_pnl=worst_trade_pnl,
        max_drawdown=max_drawdown,
        avg_holding_days=avg_holding_days,
        open_holding_count=open_valuation.holding_count,
        open_cost=open_valuation.cost,
        open_market_value=open_valuation.market_value,
        valuation_reason=open_valuation.valuation_reason,
    )


def _build_unit_stats(
    units: tuple[Unit, ...],
    scoped_postings: list[LedgerPosting],
    scoped_closed: list[OverviewClosedTrade],
    open_valuation: _OpenValuation,
) -> list[OverviewUnitPerformance]:
    unit_buys: defaultdict[str, int] = defaultdict(int)
    unit_fees: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
    unit_closed: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
    for p in scoped_postings:
        unit_fees[p.unit_id] += p.fee
        if p.side == "buy":
            unit_buys[p.unit_id] += 1
    for t in scoped_closed:
        unit_closed[t.unit_id].append(t)
    unit_views: list[OverviewUnitPerformance] = []
    for unit in units:
        uid = unit.unit_id
        u_closed = unit_closed.get(uid, [])
        u_buys = unit_buys.get(uid, 0)
        u_sells = len(u_closed)
        u_open = open_valuation.unit_open_positions.get(uid, 0)
        u_realized = sum((t.realized_pnl for t in u_closed), _ZERO)
        u_wins = sum(1 for t in u_closed if t.realized_pnl > _ZERO)
        u_reason = open_valuation.unit_unrealized_reason.get(uid)
        u_unrealized: Decimal | None = None if u_reason is not None else open_valuation.unit_unrealized.get(uid, _ZERO)
        u_total: Decimal | None = u_realized + u_unrealized if u_unrealized is not None else None
        unit_views.append(
            OverviewUnitPerformance(
                unit_id=uid,
                name=unit.config.name,
                environment=unit.environment,
                buy_count=u_buys,
                sell_count=u_sells,
                win_rate_pct=_pct(Decimal(u_wins), Decimal(u_sells)) if u_sells > 0 else None,
                realized_pnl=u_realized,
                unrealized_pnl=u_unrealized,
                total_pnl=u_total,
                total_fees=unit_fees.get(uid, _ZERO),
                open_positions=u_open,
                valuation_reason=u_reason,
            )
        )
    unit_views.sort(
        key=lambda item: (
            item.total_pnl is None,
            -(item.total_pnl if item.total_pnl is not None else item.realized_pnl),
            item.name,
        )
    )
    return unit_views


def _build_security_stats(
    scoped_postings: list[LedgerPosting],
    scoped_closed: list[OverviewClosedTrade],
    open_valuation: _OpenValuation,
) -> list[OverviewSecurityPerformance]:
    sec_known_obj = dict(open_valuation.sec_known_obj)
    sec_buys: defaultdict[tuple[str, str], int] = defaultdict(int)
    sec_closed: defaultdict[tuple[str, str], list[OverviewClosedTrade]] = defaultdict(list)
    for p in scoped_postings:
        sk = (p.security.market, p.security.code)
        if p.security.name or sk not in sec_known_obj:
            sec_known_obj[sk] = p.security
        if p.side == "buy":
            sec_buys[sk] += 1
    for t in scoped_closed:
        sk = (t.security.market, t.security.code)
        if t.security.name or sk not in sec_known_obj:
            sec_known_obj[sk] = t.security
        sec_closed[sk].append(t)
    sec_unrealized_by_key: defaultdict[tuple[str, str], Decimal] = defaultdict(lambda: _ZERO)
    sec_reason_by_key: dict[tuple[str, str], str] = {}
    for sec, val in open_valuation.sec_unrealized.items():
        sec_unrealized_by_key[(sec.market, sec.code)] += val
    for sec, reason in open_valuation.sec_unrealized_reason.items():
        sec_reason_by_key.setdefault((sec.market, sec.code), reason)
    sec_views: list[OverviewSecurityPerformance] = []
    for sk, sec_obj in sec_known_obj.items():
        s_closed = sec_closed.get(sk, [])
        s_buys = sec_buys.get(sk, 0)
        s_sells = len(s_closed)
        s_realized = sum((t.realized_pnl for t in s_closed), _ZERO)
        s_wins = sum(1 for t in s_closed if t.realized_pnl > _ZERO)
        s_reason = sec_reason_by_key.get(sk)
        s_unrealized: Decimal | None = None if s_reason is not None else sec_unrealized_by_key.get(sk, _ZERO)
        s_total: Decimal | None = s_realized + s_unrealized if s_unrealized is not None else None
        sec_views.append(
            OverviewSecurityPerformance(
                security=sec_obj,
                buy_count=s_buys,
                sell_count=s_sells,
                win_rate_pct=_pct(Decimal(s_wins), Decimal(s_sells)) if s_sells > 0 else None,
                realized_pnl=s_realized,
                unrealized_pnl=s_unrealized,
                total_pnl=s_total,
                valuation_reason=s_reason,
            )
        )
    sec_views.sort(
        key=lambda item: (
            item.total_pnl is None,
            -(item.total_pnl if item.total_pnl is not None else item.realized_pnl),
            item.security.market,
            item.security.code,
        )
    )
    return sec_views


def build_overview_analytics(
    *,
    units: tuple[Unit, ...],
    postings: tuple[LedgerPosting, ...],
    active_lots: tuple[Lot, ...],
    quotes: dict[Security, Quote],
    market_error: str | None,
    today: date,
    span: OverviewRange,
) -> OverviewAnalytics:
    """
    对活动账本记账记录执行完整 FIFO 重放并按时间范围汇总绩效 KPI、收益曲线、每笔平仓收益、历史买入收益与归因排行。
    缺失有效现价的未平仓持仓严格保持空值与中文原因，绝不以零替代未知。

    :param units: 当前环境筛选范围内的未归档交易单元。
    :param postings: 当前筛选范围内按入账次序排列的全部活动账本成交记账。
    :param active_lots: 当前筛选范围内仍有剩余份额的持仓批次（含外部分配批次）。
    :param quotes: 批量读取的证券现价映射。
    :param market_error: 行情服务不可用时的中文原因。
    :param today: 北京时间当日交易日。
    :param span: 统计时间范围（7d、30d、90d 或 all）。
    :return: 完整的交易数据分析结果。
    """
    unit_map = {u.unit_id: u for u in units}
    all_buys, all_closed = _replay_fifo(postings, unit_map)

    cutoff = _cutoff_date(today, span)
    scoped_postings = [p for p in postings if p.unit_id in unit_map and (cutoff is None or p.trading_date >= cutoff)]
    scoped_closed = [t for t in all_closed if cutoff is None or t.trading_date >= cutoff]
    scoped_buys = [b for b in all_buys if cutoff is None or b.bought_date >= cutoff]

    open_valuation = _value_open_positions(active_lots, unit_map, quotes, market_error)

    curve, max_drawdown = _daily_curve(scoped_postings)

    buy_views = _build_buy_views(scoped_buys, quotes, market_error, today)

    summary = _build_summary(scoped_postings, scoped_closed, open_valuation, max_drawdown)

    unit_views = _build_unit_stats(units, scoped_postings, scoped_closed, open_valuation)

    sec_views = _build_security_stats(scoped_postings, scoped_closed, open_valuation)

    closed_views = tuple(reversed(scoped_closed))

    return OverviewAnalytics(
        summary=summary,
        equity_curve=curve,
        closed_trades=closed_views,
        buy_records=tuple(buy_views),
        unit_stats=tuple(unit_views),
        security_stats=tuple(sec_views),
    )
