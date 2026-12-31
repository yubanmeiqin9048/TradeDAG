"""
历史回测双层（组合汇总与单回测单元）净值曲线、对比基准、核心绩效指标、除权派息结算与收盘盯市估值核算。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import uuid4

from tradedag_sdk.data import (
    CapitalChanges,
    CorporateAction,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalIntraday,
    HistoricalOpeningAuction,
    Quote,
)
from tradedag_sdk.types import (
    BEIJING,
    Problem,
    Rejected,
    Security,
    etf_market_for,
    is_etf_security,
    is_index_security,
    price_tick,
)

from tradedag.backtest.clock import CLOSE_AUCTION_TIME, OPEN_AUCTION_TIME, PRE_OPEN_SETTLEMENT_TIME
from tradedag.backtest.models import (
    BacktestAlignedComparisonPoint,
    BacktestAssumptionsSummary,
    BacktestComparisonResponse,
    BacktestConfigDiffRow,
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestEquityPoint,
    BacktestHoldingSummary,
    BacktestMetricComparisonRow,
    BacktestMetrics,
    BacktestOrderRecord,
    BacktestReportSummary,
    BacktestScopePerformance,
    BacktestUnitConfig,
    ComparedBacktestReport,
    HoldingValuationStatus,
    LockedBacktestConfig,
    UnsettledHoldingStatus,
    UnsettledHoldingWarning,
)
from tradedag.kernel.types import REFERENCE_INDICES, deadline_after
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.market.point_in_time import PointInTimeMarketData
from tradedag.trading.ledger.state import LedgerState
from tradedag.trading.models import FeeRule, FillRecord, Lot, Plan, Position

_CENT = Decimal("0.01")
_COST_QUANT = Decimal("0.0001")
_NAV_QUANT = Decimal("0.000001")
_RATIO_QUANT = Decimal("0.000001")
_SCORE_QUANT = Decimal("0.0001")
_RATE_QUANT = Decimal("0.0001")
_TEN = Decimal(10)
_TRADING_DAYS_PER_YEAR = 250
_MIN_HISTORY_DATE = date(1990, 12, 19)
_READ_DEADLINE_BUFFER = timedelta(seconds=30)

DEFAULT_BENCHMARK_SECURITY = Security("SH", "000300", "沪深300")

_INDEX_NAMES: dict[tuple[str, str], str] = {
    (mkt, code): label.split("（", 1)[0] for mkt, code, label in REFERENCE_INDICES
}


def parse_benchmark_security(raw: str | Security | None) -> Security:
    """
    解析并校验对比基准证券标识（默认沪深 300 `SH000300`），仅允许沪深参考指数或标的范围内的场内 ETF。
    """
    if raw is None:
        return DEFAULT_BENCHMARK_SECURITY
    if isinstance(raw, Security):
        sec = raw
    else:
        token = raw.strip().upper()
        if not token:
            return DEFAULT_BENCHMARK_SECURITY
        normalized = token.replace(".", "")
        market: Literal["SH", "SZ"] | None = None
        code = ""
        if normalized.startswith("SH") and len(normalized) == 8:
            market = "SH"
            code = normalized[2:]
        elif normalized.startswith("SZ") and len(normalized) == 8:
            market = "SZ"
            code = normalized[2:]
        elif len(normalized) == 6 and normalized.isdigit():
            etf_mkt = etf_market_for(normalized)
            if etf_mkt is not None:
                market = etf_mkt
                code = normalized
            else:
                for ref_mkt, ref_code, _ in REFERENCE_INDICES:
                    if ref_code == normalized:
                        market = ref_mkt
                        code = normalized
                        break
        if market is None or len(code) != 6 or not code.isdigit():
            raise Rejected(
                Problem("invalid", f"对比基准 {raw!r} 格式无效，须为沪深指数或场内 ETF 代码", field="benchmark")
            )
        sec = Security(market, code, _INDEX_NAMES.get((market, code)))

    if not (is_index_security(sec) or is_etf_security(sec)):
        raise Rejected(
            Problem(
                "invalid",
                f"对比基准 {sec.market}.{sec.code} 不在支持的沪深参考指数或场内 ETF 范围内",
                field="benchmark",
                subject=sec,
            )
        )
    if sec.name is None:
        known = _INDEX_NAMES.get((sec.market, sec.code))
        if known is not None:
            sec = Security(sec.market, sec.code, known)
    return sec


def load_benchmark_nav_series(
    market_cache: HistoricalMarketCache | None,
    benchmark: Security,
    trading_days: Sequence[date],
    now: datetime,
) -> tuple[dict[date, Decimal], bool]:
    """
    通过本地历史行情缓存读取对比基准日线序列，并以回测首日有效昨收（缺失时取首日开盘价或收盘价）归一为 `1.0`。
    若末个交易日为当前自然日且真实时刻尚未达 `15:00` 收盘，当日基准点位仅按 `<= now` 已完成分时/竞价合成，不偷看当日收盘日线。
    """
    if market_cache is None or not trading_days:
        return {}, False

    first_day = trading_days[0]
    last_day = trading_days[-1]
    now_bj = now.astimezone(BEIJING)
    intraday_live_last_day = last_day == now_bj.date() and now_bj.time() < CLOSE_AUCTION_TIME
    daily_end = last_day - timedelta(days=1) if intraday_live_last_day else last_day
    lookback_start = first_day - timedelta(days=35)
    deadline = deadline_after(market_cache.market.clock.now(), 30)
    ident = Security(benchmark.market, benchmark.code)

    raw_bars = ()
    if lookback_start <= daily_end:
        try:
            daily = market_cache.daily_bars_range(ident, lookback_start, daily_end, deadline)
            raw_bars = tuple(b for b in daily.bars if b.trading_date <= daily_end)
        except Rejected:
            if not intraday_live_last_day:
                return {}, False

    valid_bars = sorted((b for b in raw_bars if b.close > Decimal(0)), key=lambda b: b.trading_date)
    intraday_live_mark: Decimal | None = None
    intraday_live_open: Decimal | None = None
    intraday_live_prev_close: Decimal | None = None
    if intraday_live_last_day:
        pit = PointInTimeMarketData(market_cache, as_of=now_bj)
        try:
            quote = pit.quote(ident, deadline)
            if (
                quote.previous_close is not None
                and quote.previous_close.is_finite()
                and quote.previous_close > Decimal(0)
            ):
                intraday_live_prev_close = quote.previous_close
            if quote.open is not None and quote.open.is_finite() and quote.open > Decimal(0):
                intraday_live_open = quote.open
            if quote.last is not None and quote.last.is_finite() and quote.last > Decimal(0):
                intraday_live_mark = quote.last
            elif now_bj.time() >= OPEN_AUCTION_TIME and intraday_live_open is not None:
                intraday_live_mark = intraday_live_open
            elif intraday_live_prev_close is not None:
                intraday_live_mark = intraday_live_prev_close
        except Rejected:
            intraday_live_mark = None

    in_range_bars = [b for b in valid_bars if first_day <= b.trading_date <= daily_end]
    if not in_range_bars and intraday_live_mark is None:
        return {}, False

    prior_bars = [b for b in valid_bars if b.trading_date < first_day]
    base_price: Decimal | None = prior_bars[-1].close if prior_bars else None
    if (base_price is None or base_price <= Decimal(0)) and first_day == last_day and intraday_live_last_day:
        base_price = intraday_live_prev_close or intraday_live_open or intraday_live_mark
    if base_price is None or base_price <= Decimal(0):
        if in_range_bars:
            first_bar = in_range_bars[0]
            base_price = first_bar.open if first_bar.open > Decimal(0) else first_bar.close
        else:
            base_price = intraday_live_mark

    if base_price is None or base_price <= Decimal(0):
        return {}, False

    bars_by_day = {b.trading_date: b for b in in_range_bars}
    nav_by_day: dict[date, Decimal] = {}
    carried_close = base_price
    for day in trading_days:
        if intraday_live_last_day and day == last_day:
            if intraday_live_mark is not None and intraday_live_mark > Decimal(0):
                carried_close = intraday_live_mark
        else:
            bar = bars_by_day.get(day)
            if bar is not None and bar.close > Decimal(0):
                carried_close = bar.close
        nav_by_day[day] = (carried_close / base_price).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP)
    return nav_by_day, True


@dataclass
class _FifoLotSlice:
    seq: int
    bought_date: date
    remaining_shares: int
    remaining_amount: Decimal
    remaining_fee: Decimal


def _proportional_part(total: Decimal, take: int, shares: int, remaining: int) -> Decimal:
    if remaining == 0:
        return total
    return (total * Decimal(take) / Decimal(shares)).quantize(_CENT, rounding=ROUND_HALF_UP)


def _compute_fifo_closed_pnls(
    fills: Sequence[FillRecord],
    dividends: Sequence[BacktestDividendRecord],
) -> list[Decimal]:
    if not fills:
        return []
    fills_by_day: dict[date, list[FillRecord]] = defaultdict(list)
    for fill in fills:
        fills_by_day[fill.trading_date].append(fill)

    divs_by_day: dict[date, list[BacktestDividendRecord]] = defaultdict(list)
    for div in dividends:
        if div.bonus_shares_per_10 > Decimal(0):
            divs_by_day[div.ex_date].append(div)

    all_days = sorted(set(fills_by_day) | set(divs_by_day))
    open_lots: dict[tuple[str, str, str], list[_FifoLotSlice]] = defaultdict(list)
    closed_pnls: list[Decimal] = []
    lot_seq = 0

    for day in all_days:
        for div in divs_by_day.get(day, ()):
            key = (div.unit_id, div.security.market, div.security.code)
            overnight = [lot for lot in open_lots.get(key, ()) if lot.remaining_shares > 0 and lot.bought_date < day]
            if not overnight:
                continue
            overnight.sort(key=lambda item: (item.bought_date, item.seq))
            base_shares = sum(item.remaining_shares for item in overnight)
            if base_shares <= 0:
                continue
            ratio = div.bonus_shares_per_10 / _TEN
            total_added = int((Decimal(base_shares) * ratio).to_integral_value(rounding=ROUND_FLOOR))
            if total_added > 0:
                adds = [
                    int((Decimal(item.remaining_shares) * ratio).to_integral_value(rounding=ROUND_FLOOR))
                    for item in overnight
                ]
                adds[0] += total_added - sum(adds)
                for item, add_qty in zip(overnight, adds, strict=True):
                    item.remaining_shares += add_qty

        for fill in fills_by_day.get(day, ()):
            key = (fill.position.unit_id, fill.position.security.market, fill.position.security.code)
            if fill.side == "buy":
                lot_seq += 1
                open_lots[key].append(
                    _FifoLotSlice(
                        seq=lot_seq,
                        bought_date=fill.trading_date,
                        remaining_shares=fill.shares,
                        remaining_amount=fill.amount,
                        remaining_fee=fill.fee,
                    )
                )
                continue

            candidates = [lot for lot in open_lots.get(key, ()) if lot.remaining_shares > 0]
            candidates.sort(key=lambda item: (item.bought_date, item.seq))
            needed = fill.shares
            cost_taken = Decimal(0)
            for lot in candidates:
                if needed <= 0:
                    break
                take = min(needed, lot.remaining_shares)
                left = lot.remaining_shares - take
                amt_part = _proportional_part(lot.remaining_amount, take, lot.remaining_shares, left)
                fee_part = _proportional_part(lot.remaining_fee, take, lot.remaining_shares, left)
                lot.remaining_shares = left
                lot.remaining_amount -= amt_part
                lot.remaining_fee -= fee_part
                cost_taken += amt_part + fee_part
                needed -= take
            open_lots[key] = [lot for lot in candidates if lot.remaining_shares > 0]
            net_proceeds = fill.amount - fill.fee
            closed_pnls.append((net_proceeds - cost_taken).quantize(_CENT, rounding=ROUND_HALF_UP))

    return closed_pnls


def _split_order_fees(
    orders: Sequence[BacktestOrderRecord],
    fee_rules_by_unit: Mapping[str, FeeRule],
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    total_commission = Decimal("0.00")
    total_stamp_tax = Decimal("0.00")
    total_transfer = Decimal("0.00")

    for rec in orders:
        filled_amt = rec.order.filled_amount
        if filled_amt <= Decimal(0):
            continue
        rule = fee_rules_by_unit.get(rec.unit_id)
        if rule is None:
            total_commission += rec.order.calculated_fee.quantize(_CENT, rounding=ROUND_HALF_UP)
            continue
        if is_etf_security(rec.security):
            comm = max(rule.etf_minimum_commission, filled_amt * rule.etf_commission_rate).quantize(
                _CENT, rounding=ROUND_HALF_UP
            )
            total_commission += comm
        else:
            comm = max(rule.minimum_commission, filled_amt * rule.commission_rate).quantize(
                _CENT, rounding=ROUND_HALF_UP
            )
            transfer = (filled_amt * rule.transfer_fee_rate).quantize(_CENT, rounding=ROUND_HALF_UP)
            stamp = (
                (filled_amt * rule.stamp_tax_rate).quantize(_CENT, rounding=ROUND_HALF_UP)
                if rec.side == "sell"
                else Decimal("0.00")
            )
            total_commission += comm
            total_transfer += transfer
            total_stamp_tax += stamp

    total_fees = (total_commission + total_stamp_tax + total_transfer).quantize(_CENT, rounding=ROUND_HALF_UP)
    return total_fees, total_commission, total_stamp_tax, total_transfer


def _compute_drawdown_episodes(
    daily_snapshots: Sequence[BacktestDailySnapshot],
    initial_capital: Decimal,
) -> tuple[list[Decimal], Decimal, date | None, date | None, date | None]:
    if not daily_snapshots or initial_capital <= Decimal(0):
        return [Decimal(0) for _ in daily_snapshots], Decimal(0), None, None, None

    point_drawdowns: list[Decimal] = []
    cur_peak_nav = Decimal(1)
    cur_peak_date = daily_snapshots[0].trading_date
    in_drawdown = False
    ep_peak_nav = Decimal(1)
    ep_peak_date = cur_peak_date
    ep_trough_date = cur_peak_date
    ep_max_dd = Decimal(0)
    episodes: list[tuple[Decimal, date, date, date | None]] = []

    running_peak_nav = Decimal(1)
    for snap in daily_snapshots:
        raw_nav = snap.total_equity / initial_capital
        running_peak_nav = max(running_peak_nav, raw_nav)
        dd_neg = raw_nav / running_peak_nav - Decimal(1) if running_peak_nav > Decimal(0) else Decimal(0)
        dd_neg = min(dd_neg, Decimal(0))
        point_drawdowns.append(dd_neg.quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP))

        if not in_drawdown:
            if raw_nav >= cur_peak_nav:
                cur_peak_nav = raw_nav
                cur_peak_date = snap.trading_date
            else:
                in_drawdown = True
                ep_peak_nav = cur_peak_nav
                ep_peak_date = cur_peak_date
                ep_trough_date = snap.trading_date
                ep_max_dd = Decimal(1) - raw_nav / ep_peak_nav
        else:
            if raw_nav >= ep_peak_nav:
                episodes.append((ep_max_dd, ep_peak_date, ep_trough_date, snap.trading_date))
                in_drawdown = False
                cur_peak_nav = raw_nav
                cur_peak_date = snap.trading_date
            else:
                dd_pos = Decimal(1) - raw_nav / ep_peak_nav
                if dd_pos > ep_max_dd:
                    ep_max_dd = dd_pos
                    ep_trough_date = snap.trading_date

    if in_drawdown:
        episodes.append((ep_max_dd, ep_peak_date, ep_trough_date, None))

    if not episodes:
        return point_drawdowns, Decimal(0), None, None, None

    best_dd = Decimal(0)
    best_ep: tuple[Decimal, date, date, date | None] | None = None
    for ep in episodes:
        if ep[0] > best_dd:
            best_dd = ep[0]
            best_ep = ep

    if best_ep is None or best_dd <= Decimal(0):
        return point_drawdowns, Decimal(0), None, None, None
    return point_drawdowns, best_dd, best_ep[1], best_ep[2], best_ep[3]


def compute_scope_performance(
    *,
    scope_id: str,
    name: str,
    initial_capital: Decimal,
    daily_snapshots: Sequence[BacktestDailySnapshot],
    benchmark_nav_by_day: Mapping[date, Decimal],
    benchmark_available: bool,
    orders: Sequence[BacktestOrderRecord],
    fills: Sequence[FillRecord],
    dividends: Sequence[BacktestDividendRecord],
    fee_rules_by_unit: Mapping[str, FeeRule],
    unit_config: BacktestUnitConfig | None = None,
    holdings: Sequence[BacktestHoldingSummary] = (),
    unsettled_holdings: Sequence[UnsettledHoldingWarning] = (),
) -> BacktestScopePerformance:
    """
    统一核算组合汇总（`scope_id = "portfolio"`）或单个回测单元的日度净值、基准曲线、水下回撤与全套绩效指标。
    """
    n_days = len(daily_snapshots)
    point_drawdowns, raw_max_dd, dd_peak_date, dd_trough_date, dd_recovery_date = _compute_drawdown_episodes(
        daily_snapshots, initial_capital
    )

    curve: list[BacktestEquityPoint] = []
    daily_returns: list[float] = []
    prev_eq = initial_capital
    prev_holdings = 0
    active_days = 0
    positive_days = 0
    equity_sum = Decimal(0)

    for idx, snap in enumerate(daily_snapshots):
        dd_ratio = point_drawdowns[idx]
        bench_nav = benchmark_nav_by_day.get(snap.trading_date) if benchmark_available else None
        raw_nav = (
            (snap.total_equity / initial_capital).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP)
            if initial_capital > Decimal(0)
            else Decimal("1.000000")
        )
        curve.append(
            BacktestEquityPoint(
                trading_date=snap.trading_date,
                cash=snap.cash,
                market_value=snap.market_value,
                total_equity=snap.total_equity,
                nav=raw_nav,
                benchmark_nav=bench_nav,
                drawdown=dd_ratio,
                daily_pnl=snap.daily_pnl,
                daily_return=snap.daily_return,
                holding_count=snap.holding_count,
                order_count=snap.order_count,
                fill_count=snap.fill_count,
                turnover_amount=snap.turnover_amount,
                fee_amount=snap.fee_amount,
            )
        )
        ret = float(snap.total_equity / prev_eq - Decimal(1)) if prev_eq > Decimal(0) else 0.0
        daily_returns.append(ret)
        if snap.holding_count > 0 or prev_holdings > 0 or snap.fill_count > 0 or snap.daily_pnl != Decimal(0):
            active_days += 1
            if snap.daily_pnl > Decimal(0):
                positive_days += 1
        prev_eq = snap.total_equity
        prev_holdings = snap.holding_count
        equity_sum += snap.total_equity

    if daily_snapshots:
        last_snap = daily_snapshots[-1]
        ending_cash = last_snap.cash
        ending_mv = last_snap.market_value
        ending_eq = last_snap.total_equity
    else:
        ending_cash = initial_capital
        ending_mv = Decimal("0.00")
        ending_eq = initial_capital

    raw_end_nav = ending_eq / initial_capital if initial_capital > Decimal(0) else Decimal(1)
    ending_nav = raw_end_nav.quantize(_NAV_QUANT, rounding=ROUND_HALF_UP)
    raw_total_return = raw_end_nav - Decimal(1)
    total_return = raw_total_return.quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)

    raw_cagr: Decimal | None = None
    cagr: Decimal | None = None
    if n_days >= 2 and raw_end_nav > Decimal(0):
        cagr_float = math.pow(float(raw_end_nav), _TRADING_DAYS_PER_YEAR / n_days) - 1.0
        if math.isfinite(cagr_float):
            raw_cagr = Decimal(str(cagr_float))
            cagr = raw_cagr.quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)

    benchmark_total_return: Decimal | None = None
    excess_return: Decimal | None = None
    if benchmark_available and daily_snapshots:
        last_bench = benchmark_nav_by_day.get(daily_snapshots[-1].trading_date)
        if last_bench is not None:
            benchmark_total_return = (last_bench - Decimal(1)).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)
            excess_return = (raw_total_return - (last_bench - Decimal(1))).quantize(
                _RATIO_QUANT, rounding=ROUND_HALF_UP
            )

    max_drawdown = raw_max_dd.quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)

    sharpe_ratio: Decimal | None = None
    if n_days >= 2:
        mean_r = sum(daily_returns) / n_days
        variance = sum((r - mean_r) ** 2 for r in daily_returns) / (n_days - 1)
        std_r = math.sqrt(variance) if variance > 0.0 else 0.0
        if std_r > 1e-15:
            sharpe_val = (mean_r / std_r) * math.sqrt(_TRADING_DAYS_PER_YEAR)
            if math.isfinite(sharpe_val):
                sharpe_ratio = Decimal(str(sharpe_val)).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

    calmar_ratio: Decimal | None = None
    if raw_cagr is not None and raw_max_dd > Decimal(0):
        calmar_ratio = (raw_cagr / raw_max_dd).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

    daily_win_rate = (
        (Decimal(positive_days) / Decimal(active_days)).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)
        if active_days > 0
        else None
    )

    closed_pnls = _compute_fifo_closed_pnls(fills, dividends)
    closed_cnt = len(closed_pnls)
    win_cnt = sum(1 for p in closed_pnls if p > Decimal(0))
    loss_cnt = sum(1 for p in closed_pnls if p < Decimal(0))
    trade_win_rate = (
        (Decimal(win_cnt) / Decimal(closed_cnt)).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)
        if closed_cnt > 0
        else None
    )
    profit_loss_ratio: Decimal | None = None
    if win_cnt > 0 and loss_cnt > 0:
        avg_win = sum((p for p in closed_pnls if p > Decimal(0)), Decimal(0)) / Decimal(win_cnt)
        avg_loss_abs = abs(sum((p for p in closed_pnls if p < Decimal(0)), Decimal(0))) / Decimal(loss_cnt)
        if avg_loss_abs > Decimal(0):
            profit_loss_ratio = (avg_win / avg_loss_abs).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

    total_turnover = sum((f.amount for f in fills), Decimal(0))
    annualized_turnover = Decimal(0)
    if n_days >= 1 and equity_sum > Decimal(0):
        avg_equity = equity_sum / Decimal(n_days)
        if avg_equity > Decimal(0):
            annualized_turnover = (
                ((total_turnover / Decimal(2)) / avg_equity) * (Decimal(_TRADING_DAYS_PER_YEAR) / Decimal(n_days))
            ).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)

    total_fees, commission_fees, stamp_tax_fees, transfer_fees = _split_order_fees(orders, fee_rules_by_unit)
    total_cash_div = sum((d.cash_payout for d in dividends), Decimal("0.00")).quantize(_CENT, rounding=ROUND_HALF_UP)
    cancelled_cnt = sum(1 for rec in orders if rec.order.termination == "remainder_cancelled")

    metrics = BacktestMetrics(
        total_return=total_return,
        cagr=cagr,
        benchmark_total_return=benchmark_total_return,
        excess_return=excess_return,
        max_drawdown=max_drawdown,
        max_drawdown_peak_date=dd_peak_date,
        max_drawdown_trough_date=dd_trough_date,
        max_drawdown_recovery_date=dd_recovery_date,
        sharpe_ratio=sharpe_ratio,
        calmar_ratio=calmar_ratio,
        daily_win_rate=daily_win_rate,
        active_trading_days=active_days,
        positive_trading_days=positive_days,
        trade_win_rate=trade_win_rate,
        profit_loss_ratio=profit_loss_ratio,
        closed_trade_count=closed_cnt,
        win_trade_count=win_cnt,
        loss_trade_count=loss_cnt,
        annualized_turnover=annualized_turnover,
        total_fees=total_fees,
        commission_fees=commission_fees,
        stamp_tax_fees=stamp_tax_fees,
        transfer_fees=transfer_fees,
        total_cash_dividend=total_cash_div,
    )

    return BacktestScopePerformance(
        scope_id=scope_id,
        name=name,
        unit_config=unit_config,
        initial_capital=initial_capital.quantize(_CENT, rounding=ROUND_HALF_UP),
        ending_cash=ending_cash,
        ending_market_value=ending_mv,
        ending_equity=ending_eq,
        ending_nav=ending_nav,
        order_count=len(orders),
        fill_count=len(fills),
        cancelled_order_count=cancelled_cnt,
        dividend_count=len(dividends),
        metrics=metrics,
        equity_curve=tuple(curve),
        holdings=tuple(holdings),
        unsettled_holdings=tuple(unsettled_holdings),
    )


def _format_fee_rule(rule: FeeRule) -> str:
    return (
        f"股佣{rule.commission_rate.normalize()}(低{rule.minimum_commission})/印{rule.stamp_tax_rate.normalize()}"
        f"/过{rule.transfer_fee_rate.normalize()} | ETF佣{rule.etf_commission_rate.normalize()}(低{rule.etf_minimum_commission})"
    )


def _build_config_diffs(
    entries: Sequence[tuple[BacktestReportSummary, LockedBacktestConfig]],
) -> tuple[BacktestConfigDiffRow, ...]:
    dimensions: list[tuple[str, str, dict[str, str]]] = []

    wf_vals = {
        s.report_id: ", ".join(f"{w.workflow_name}@{w.revision_id[:8]}({w.source_kind})" for w in cfg.workflows)
        for s, cfg in entries
    }
    dimensions.append(("workflows", "工作流与修订版本", wf_vals))

    date_vals = {
        s.report_id: f"{s.start_date.isoformat()} ~ {s.end_date.isoformat()} ({s.trading_days_count}日)"
        for s, _ in entries
    }
    dimensions.append(("date_range", "回测起止区间", date_vals))

    cap_vals = {s.report_id: ", ".join(f"{u.name}:{u.initial_capital}" for u in cfg.units) for s, cfg in entries}
    dimensions.append(("unit_capital", "回测单元与初始资金", cap_vals))

    fee_vals = {
        s.report_id: "; ".join(f"{u.name}[{_format_fee_rule(u.fee_rule)}]" for u in cfg.units) for s, cfg in entries
    }
    dimensions.append(("fee_rules", "交易费用规则", fee_vals))

    mode_vals = {
        s.report_id: (f"精细模式({cfg.matching.fine_fallback})" if cfg.matching.matching_mode == "fine" else "标准模式")
        for s, cfg in entries
    }
    dimensions.append(("matching_mode", "回测撮合模式", mode_vals))

    slip_vals = {
        s.report_id: f"{cfg.matching.slippage_value.normalize()} {'跳' if cfg.matching.slippage_mode == 'ticks' else 'bps'}"
        for s, cfg in entries
    }
    dimensions.append(("slippage", "滑点配置", slip_vals))

    cap_part_vals = {
        s.report_id: (
            f"{(cfg.matching.volume_participation_cap * Decimal(100)).normalize()}%"
            if cfg.matching.volume_participation_cap is not None
            else "不限"
        )
        for s, cfg in entries
    }
    dimensions.append(("volume_participation_cap", "成交量参与比例上限", cap_part_vals))

    approx_vals = {
        s.report_id: (
            f"盘口定价={'开' if cfg.approximations.book_pricing else '关'}, "
            f"静态属性={'开' if cfg.approximations.static_facts else '关'}, "
            f"非时点选股={'开' if cfg.approximations.non_pit_sources else '关'}"
        )
        for s, cfg in entries
    }
    dimensions.append(("approximations", "历史近似开关", approx_vals))

    return tuple(
        BacktestConfigDiffRow(
            key=key,
            label=label,
            has_diff=len(set(vals.values())) > 1,
            values=vals,
        )
        for key, label, vals in dimensions
    )


_COMPARISON_METRIC_FIELDS: tuple[tuple[str, str], ...] = (
    ("total_return", "累计收益率"),
    ("cagr", "年化收益率（CAGR）"),
    ("benchmark_total_return", "基准累计收益率"),
    ("excess_return", "累计超额收益率"),
    ("max_drawdown", "最大回撤"),
    ("sharpe_ratio", "夏普比率"),
    ("calmar_ratio", "卡玛比率"),
    ("daily_win_rate", "日胜率"),
    ("trade_win_rate", "交易胜率（FIFO）"),
    ("profit_loss_ratio", "盈亏比（FIFO）"),
    ("annualized_turnover", "年化换手率"),
    ("total_fees", "累计总费用"),
    ("commission_fees", "累计佣金"),
    ("stamp_tax_fees", "累计印花税"),
    ("transfer_fees", "累计过户费"),
)


def build_comparison_response(
    *,
    benchmark_security: Security,
    aligned_benchmark_nav: Mapping[date, Decimal],
    aligned_benchmark_available: bool,
    report_bundles: Sequence[
        tuple[
            BacktestReportSummary,
            LockedBacktestConfig,
            BacktestAssumptionsSummary | None,
            BacktestScopePerformance,
        ]
    ],
) -> BacktestComparisonResponse:
    """
    组装 2 至 5 份已完成回测报告的配置差异高亮、对齐交易日净值基准序列与并排绩效指标对比结果。
    """
    compared_reports = tuple(
        ComparedBacktestReport(
            summary=summary,
            locked_config=locked_cfg,
            assumptions=assumptions,
            metrics=portfolio_perf.metrics,
        )
        for summary, locked_cfg, assumptions, portfolio_perf in report_bundles
    )

    config_diffs = _build_config_diffs(tuple((s, cfg) for s, cfg, _, _ in report_bundles))

    all_dates_set: set[date] = set()
    points_by_report: dict[str, dict[date, BacktestEquityPoint]] = {}
    for summary, _, _, perf in report_bundles:
        pt_map = {pt.trading_date: pt for pt in perf.equity_curve}
        points_by_report[summary.report_id] = pt_map
        all_dates_set.update(pt_map)

    aligned_dates = tuple(sorted(all_dates_set))
    report_ids = tuple(s.report_id for s, _, _, _ in report_bundles)
    aligned_series = tuple(
        BacktestAlignedComparisonPoint(
            trading_date=day,
            benchmark_nav=aligned_benchmark_nav.get(day) if aligned_benchmark_available else None,
            nav_by_report={
                rid: (points_by_report[rid][day].nav if day in points_by_report[rid] else None) for rid in report_ids
            },
            drawdown_by_report={
                rid: (points_by_report[rid][day].drawdown if day in points_by_report[rid] else None)
                for rid in report_ids
            },
        )
        for day in aligned_dates
    )

    metric_rows = tuple(
        BacktestMetricComparisonRow(
            key=field_key,
            label=label,
            values={summary.report_id: getattr(perf.metrics, field_key) for summary, _, _, perf in report_bundles},
        )
        for field_key, label in _COMPARISON_METRIC_FIELDS
    )

    return BacktestComparisonResponse(
        benchmark_security=benchmark_security,
        benchmark_available=aligned_benchmark_available,
        reports=compared_reports,
        config_diffs=config_diffs,
        aligned_dates=aligned_dates,
        aligned_series=aligned_series,
        metric_rows=metric_rows,
    )


@dataclass(frozen=True)
class _CarriedCloseState:
    valuation_price: Decimal
    last_traded_date: date | None
    adjusted_through: date


@dataclass(frozen=True)
class _TerminalSecurityStatus:
    valuation_status: HoldingValuationStatus
    unsettled_status: UnsettledHoldingStatus | None
    reason_template: str | None


def _aggregate_actions_between(
    actions: tuple[CorporateAction, ...],
    *,
    after_date: date,
    through_date: date,
) -> tuple[tuple[date, Decimal, Decimal], ...]:
    by_day: dict[date, tuple[Decimal, Decimal]] = {}
    for action in sorted(actions, key=lambda item: item.ex_date):
        if action.ex_date <= after_date:
            continue
        if action.ex_date > through_date:
            break
        cash_add = max(Decimal(0), action.cash_dividend_per_10)
        bonus_add = max(Decimal(0), action.bonus_shares_per_10)
        if cash_add <= Decimal(0) and bonus_add <= Decimal(0):
            continue
        prev = by_day.get(action.ex_date)
        if prev is None:
            by_day[action.ex_date] = (cash_add, bonus_add)
        else:
            by_day[action.ex_date] = (prev[0] + cash_add, prev[1] + bonus_add)
    return tuple((ex_day, vals[0], vals[1]) for ex_day, vals in sorted(by_day.items()))


def _apply_suspended_ex_reference(
    carried_close: Decimal,
    cash_per_10: Decimal,
    bonus_per_10: Decimal,
    tick: Decimal,
) -> Decimal:
    denominator = _TEN + bonus_per_10
    if denominator <= Decimal(0):
        return carried_close
    raw = (carried_close * _TEN - cash_per_10) / denominator
    if raw <= Decimal(0):
        return tick
    return raw.quantize(tick, rounding=ROUND_HALF_UP)


def _resolve_security_display(lots: Sequence[Lot], cached_name: str | None) -> Security:
    first_sec = lots[0].position.security
    named = next((lot.position.security.name for lot in reversed(lots) if lot.position.security.name), None)
    return Security(first_sec.market, first_sec.code, named or cached_name)


def settle_pre_open_corporate_actions(
    ledger: LedgerState,
    pit_market: PointInTimeMarketData,
    trading_date: date,
) -> tuple[BacktestDividendRecord, ...]:
    """
    在回测交易日盘前开盘结算阶段，拉取隔夜持仓证券的除权除息记录并委托 `LedgerState.apply_corporate_actions`
    完成现金分红入账与送转股批次分配，返回标准除权派息流水。
    """
    pre_open_at = datetime.combine(trading_date, PRE_OPEN_SETTLEMENT_TIME, BEIJING)
    deadline = pre_open_at + _READ_DEADLINE_BUFFER
    overnight_keys = sorted(
        {
            (lot.position.security.market, lot.position.security.code)
            for lot in ledger.lots()
            if lot.remaining_shares > 0 and lot.trading_date < trading_date
        }
    )
    if not overnight_keys:
        return ()

    overnight_idents = tuple(Security("SH" if m == "SH" else "SZ", code) for m, code in overnight_keys)
    fetched = pit_market.capital_changes_many(overnight_idents, deadline)
    actions_by_sec: dict[tuple[str, str], tuple[CorporateAction, ...]] = {}
    for sec_key, ident in zip(overnight_keys, overnight_idents, strict=True):
        entry = fetched.get(ident)
        if isinstance(entry, CapitalChanges):
            actions_by_sec[sec_key] = entry.actions
        elif isinstance(entry, Problem):
            if entry.code in ("missing_input", "unsupported"):
                actions_by_sec[sec_key] = ()
            else:
                raise Rejected(entry)
        else:
            actions_by_sec[sec_key] = ()

    settlements = ledger.apply_corporate_actions(
        trading_date,
        actions_by_sec,
        subscribe_rights=False,
        resolve_name=pit_market.cached_name,
    )
    return tuple(
        BacktestDividendRecord(
            dividend_id=f"btdiv-{uuid4().hex}",
            unit_id=item.unit_id,
            security=item.security,
            ex_date=item.ex_date,
            base_shares=item.base_shares,
            cash_dividend_per_10=item.cash_dividend_per_10,
            bonus_shares_per_10=item.bonus_shares_per_10,
            cash_payout=item.cash_payout,
            added_shares=item.added_shares,
        )
        for item in settlements
    )


def resolve_buy_fill_same_day_sellable(
    plan: Plan,
    pit_market: PointInTimeMarketData,
    filled_at: datetime,
) -> bool:
    """
    判定回测买入成交生成的持仓批次是否支持买入当日卖出（`T+0` 交收）。
    """
    security = plan.position.security
    if not is_etf_security(security):
        return False
    if plan.same_day_sellable:
        return True
    if plan.input_ids:
        return False
    try:
        facts = pit_market.facts(security, filled_at + _READ_DEADLINE_BUFFER)
    except Rejected:
        return False
    return facts.t_plus_zero is True


class BacktestValuationTracker:
    """
    跨交易日维护持仓证券最近有效收盘价、停牌期除权参考价结转及期末停牌/退市未了结持仓警示。
    """

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], _CarriedCloseState] = {}
        self._unit_last_close: dict[tuple[str, str, str], tuple[Decimal, date]] = {}

    @staticmethod
    def _latest_daily_bar_before(
        pit_market: PointInTimeMarketData,
        ident: Security,
        before_day: date,
        deadline: datetime,
    ) -> HistoricalDailyBar | None:
        end_date = before_day - timedelta(days=1)
        if end_date < _MIN_HISTORY_DATE:
            return None
        for lookback_days in (35, 365):
            start_date = max(_MIN_HISTORY_DATE, end_date - timedelta(days=lookback_days))
            try:
                bars = pit_market.daily_bars_range(ident, start_date, end_date, deadline)
            except Rejected as exc:
                if exc.problem.code not in ("missing_input", "unsupported", "not_found", "history_short"):
                    raise
                return None
            candidates = [bar for bar in bars if start_date <= bar.trading_date <= end_date and bar.close > Decimal(0)]
            if candidates:
                return candidates[-1]
            if start_date == _MIN_HISTORY_DATE:
                break
        return None

    def resolve_eod_valuation_price(
        self,
        *,
        ledger: LedgerState,
        pit_market: PointInTimeMarketData,
        unit_id: str,
        security: Security,
        trading_date: date,
        virtual_ceiling: datetime | None = None,
    ) -> Decimal:
        """
        计算回测单元持仓在指定交易日 `15:00` 收盘后的盯市估值单价。
        当日停牌或无后续行情时沿用最近一次有效收盘价，并按停牌期间除权参考价修正结转。
        """
        ident = Security(security.market, security.code)
        sec_key = (ident.market, ident.code)
        unit_sec_key = (unit_id, ident.market, ident.code)
        tick = price_tick(ident)

        existing = self._states.get(sec_key)
        if existing is not None and existing.adjusted_through == trading_date:
            self._unit_last_close[unit_sec_key] = (
                existing.valuation_price,
                existing.last_traded_date or trading_date,
            )
            return existing.valuation_price

        close_at = datetime.combine(trading_date, CLOSE_AUCTION_TIME, BEIJING)
        if virtual_ceiling is not None and close_at > virtual_ceiling:
            close_at = virtual_ceiling
        deadline = close_at + _READ_DEADLINE_BUFFER
        prev_as_of = pit_market.as_of
        direct_close: Decimal | None = None
        quote: Quote | None = None
        actions: tuple[CorporateAction, ...] = ()
        prior_bar: HistoricalDailyBar | None = None
        try:
            pit_market.set_as_of(close_at)
            if close_at.time() >= CLOSE_AUCTION_TIME:
                try:
                    today_bars = pit_market.daily_bars_range(ident, trading_date, trading_date, deadline)
                except Rejected as exc:
                    if exc.problem.code not in ("missing_input", "unsupported", "not_found", "history_short"):
                        raise
                    today_bars = ()
                for bar in today_bars:
                    if bar.trading_date == trading_date and bar.close.is_finite() and bar.close > Decimal(0):
                        direct_close = bar.close
                        break

            if direct_close is None:
                try:
                    q_entry = pit_market.quote_many((ident,), deadline, fields=("last", "previous_close")).get(ident)
                except Rejected as exc:
                    if exc.problem.code not in ("missing_input", "unsupported", "not_found", "history_short"):
                        raise
                    q_entry = None
                if isinstance(q_entry, Quote):
                    quote = q_entry
                    if quote.last is not None and quote.last.is_finite() and quote.last > Decimal(0):
                        direct_close = quote.last
                elif isinstance(q_entry, Problem) and q_entry.code not in (
                    "missing_input",
                    "unsupported",
                    "not_found",
                    "history_short",
                ):
                    raise Rejected(q_entry)

            if direct_close is None:
                try:
                    actions = pit_market.capital_changes(ident, deadline).actions
                except Rejected as exc:
                    if exc.problem.code not in ("missing_input", "unsupported", "not_found", "history_short"):
                        raise
                    actions = ()
                if existing is None and self._unit_last_close.get(unit_sec_key) is None:
                    prior_bar = self._latest_daily_bar_before(pit_market, ident, trading_date, deadline)
        finally:
            pit_market.set_as_of(prev_as_of)

        if direct_close is not None:
            close_px = direct_close.quantize(tick, rounding=ROUND_HALF_UP)
            self._states[sec_key] = _CarriedCloseState(
                valuation_price=close_px,
                last_traded_date=trading_date,
                adjusted_through=trading_date,
            )
            self._unit_last_close[unit_sec_key] = (close_px, trading_date)
            return close_px

        base_state = existing
        if base_state is None:
            unit_prior = self._unit_last_close.get(unit_sec_key)
            if unit_prior is not None and unit_prior[0] > Decimal(0):
                base_state = _CarriedCloseState(
                    valuation_price=unit_prior[0].quantize(tick, rounding=ROUND_HALF_UP),
                    last_traded_date=unit_prior[1],
                    adjusted_through=unit_prior[1],
                )
            elif prior_bar is not None:
                base_state = _CarriedCloseState(
                    valuation_price=prior_bar.close.quantize(tick, rounding=ROUND_HALF_UP),
                    last_traded_date=prior_bar.trading_date,
                    adjusted_through=prior_bar.trading_date,
                )
            elif (
                quote is not None
                and quote.previous_close is not None
                and quote.previous_close.is_finite()
                and quote.previous_close > Decimal(0)
            ):
                base_state = _CarriedCloseState(
                    valuation_price=quote.previous_close.quantize(tick, rounding=ROUND_HALF_UP),
                    last_traded_date=None,
                    adjusted_through=trading_date,
                )
            else:
                pos = next(
                    (
                        p
                        for p in ledger.positions((unit_id,), as_of=trading_date)
                        if p.position.security.market == ident.market and p.position.security.code == ident.code
                    ),
                    None,
                )
                fallback_px = pos.cost_price.quantize(tick, rounding=ROUND_HALF_UP) if pos is not None else Decimal(0)
                earliest_lot_day = min(
                    (
                        lot.trading_date
                        for lot in ledger.lots((unit_id,))
                        if lot.remaining_shares > 0
                        and lot.position.security.market == ident.market
                        and lot.position.security.code == ident.code
                    ),
                    default=None,
                )
                base_state = _CarriedCloseState(
                    valuation_price=fallback_px,
                    last_traded_date=earliest_lot_day,
                    adjusted_through=earliest_lot_day or (trading_date - timedelta(days=1)),
                )

        carried = base_state.valuation_price
        if base_state.adjusted_through < trading_date and actions and carried > Decimal(0):
            for _ex_day, cash_per_10, bonus_per_10 in _aggregate_actions_between(
                actions,
                after_date=base_state.adjusted_through,
                through_date=trading_date,
            ):
                carried = _apply_suspended_ex_reference(carried, cash_per_10, bonus_per_10, tick)

        updated_state = _CarriedCloseState(
            valuation_price=carried,
            last_traded_date=base_state.last_traded_date,
            adjusted_through=trading_date,
        )
        self._states[sec_key] = updated_state
        self._unit_last_close[unit_sec_key] = (carried, updated_state.last_traded_date or trading_date)
        return carried

    @staticmethod
    def _auction_has_trade(auction: HistoricalOpeningAuction | Problem | None) -> bool:
        if not isinstance(auction, HistoricalOpeningAuction):
            return False
        if auction.matched_shares == 0:
            return False
        return (auction.matched_shares is not None and auction.matched_shares > 0) or (
            auction.price is not None and auction.price.is_finite() and auction.price > Decimal(0)
        )

    def _classify_terminal_security(
        self,
        pit_market: PointInTimeMarketData,
        ident: Security,
        first_day: date,
        last_day: date,
        earliest_buy_date: date,
        real_dl: datetime,
        *,
        mark_at: datetime | None = None,
        preloaded_intraday: Mapping[Security, HistoricalIntraday | Problem] | None = None,
        preloaded_auctions: Mapping[Security, HistoricalOpeningAuction | Problem] | None = None,
        preloaded_daily: Mapping[Security, HistoricalDailyBars | Problem] | None = None,
    ) -> _TerminalSecurityStatus:
        intraday_missing = False
        has_trade = False
        intraday: HistoricalIntraday | None = None
        if preloaded_intraday is not None and ident in preloaded_intraday:
            entry = preloaded_intraday[ident]
            if isinstance(entry, HistoricalIntraday):
                intraday = entry
            elif entry.code in ("missing_input", "unsupported", "not_found", "history_short"):
                intraday_missing = True
            else:
                raise Rejected(entry)
        else:
            try:
                intraday = pit_market.cache.intraday_bars(ident, last_day, real_dl)
            except Rejected as exc:
                if exc.problem.code in ("missing_input", "unsupported", "not_found", "history_short"):
                    intraday_missing = True
                else:
                    raise

        if intraday is not None:
            bars_in_window = (
                any(bar.end.astimezone(BEIJING) <= mark_at for bar in intraday.bars)
                if mark_at is not None
                else bool(intraday.bars)
            )
            auction_reached = mark_at is None or mark_at.astimezone(BEIJING).time() >= OPEN_AUCTION_TIME
            if bars_in_window:
                has_trade = True
            elif auction_reached:
                if preloaded_auctions is not None:
                    auc_entry = preloaded_auctions.get(ident)
                else:
                    auc_entry = pit_market.cache.opening_auctions_many((ident,), last_day, real_dl).get(ident)
                if isinstance(auc_entry, Problem) and auc_entry.code not in (
                    "missing_input",
                    "unsupported",
                    "not_found",
                    "history_short",
                    "read_failed",
                ):
                    raise Rejected(auc_entry)
                has_trade = self._auction_has_trade(auc_entry)

        if has_trade:
            return _TerminalSecurityStatus(
                valuation_status="normal",
                unsettled_status=None,
                reason_template=None,
            )

        daily_missing = False
        is_delisted = False
        if preloaded_daily is not None and ident in preloaded_daily:
            d_entry = preloaded_daily[ident]
            if isinstance(d_entry, HistoricalDailyBars):
                is_delisted = d_entry.delisted
            elif d_entry.code in ("missing_input", "unsupported", "not_found", "history_short"):
                daily_missing = True
            else:
                raise Rejected(d_entry)
        else:
            lookup_start = min(first_day, earliest_buy_date)
            try:
                daily_bars = pit_market.cache.daily_bars_range(ident, lookup_start, last_day, real_dl)
                is_delisted = daily_bars.delisted
            except Rejected as exc:
                if exc.problem.code in ("missing_input", "unsupported", "not_found", "history_short"):
                    daily_missing = True
                else:
                    raise

        if is_delisted:
            return _TerminalSecurityStatus(
                valuation_status="delisted",
                unsettled_status="delisted",
                reason_template=f"证券截至期末 {last_day.isoformat()} 已退市且无成交行情，按最后有效价格冻结估值",
            )
        if intraday_missing or daily_missing:
            return _TerminalSecurityStatus(
                valuation_status="no_subsequent_data",
                unsettled_status="no_subsequent_data",
                reason_template=f"证券截至期末 {last_day.isoformat()} 缺少后续历史行情数据无法卖出，按最后有效价格冻结估值",
            )
        return _TerminalSecurityStatus(
            valuation_status="suspended",
            unsettled_status="suspended",
            reason_template=f"证券在期末交易日 {last_day.isoformat()} 处于停牌无成交状态，按最近有效价格估值",
        )

    def inspect_terminal_holdings(
        self,
        *,
        ledger: LedgerState,
        pit_market: PointInTimeMarketData,
        units: Sequence[BacktestUnitConfig],
        trading_days: Sequence[date],
        virtual_ceiling: datetime | None = None,
    ) -> tuple[
        dict[str, tuple[BacktestHoldingSummary, ...]],
        dict[str, tuple[UnsettledHoldingWarning, ...]],
        tuple[UnsettledHoldingWarning, ...],
    ]:
        """
        在回测或回放结束时汇总各回测单元的期末剩余持仓摘要，并对期末无成交的停牌、退市或无后续历史行情持仓输出警示清单。
        """
        if not trading_days:
            return {}, {}, ()
        first_day = trading_days[0]
        last_day = trading_days[-1]
        close_at = datetime.combine(last_day, CLOSE_AUCTION_TIME, BEIJING)
        if virtual_ceiling is not None and close_at > virtual_ceiling:
            close_at = virtual_ceiling
        prev_as_of = pit_market.as_of
        try:
            pit_market.set_as_of(close_at)
            real_dl = pit_market.real_deadline(close_at + _READ_DEADLINE_BUFFER)
        finally:
            pit_market.set_as_of(prev_as_of)

        all_positions = ledger.positions((), as_of=last_day)
        by_unit_pos: dict[str, list[Position]] = defaultdict(list)
        for pos in all_positions:
            by_unit_pos[pos.position.unit_id].append(pos)

        held_idents = tuple(
            dict.fromkeys(
                Security(pos.position.security.market, pos.position.security.code)
                for cfg in units
                for pos in by_unit_pos.get(cfg.unit_id, ())
            )
        )
        preloaded_intraday: dict[Security, HistoricalIntraday | Problem] = {}
        preloaded_auctions: dict[Security, HistoricalOpeningAuction | Problem] = {}
        preloaded_daily: dict[Security, HistoricalDailyBars | Problem] = {}
        if held_idents:
            preloaded_intraday = pit_market.cache.intraday_bars_many(held_idents, last_day, real_dl)
            auction_reached = close_at.astimezone(BEIJING).time() >= OPEN_AUCTION_TIME
            need_auction: list[Security] = []
            for ident in held_idents:
                entry = preloaded_intraday.get(ident)
                if isinstance(entry, HistoricalIntraday):
                    bars_in_window = any(bar.end.astimezone(BEIJING) <= close_at for bar in entry.bars)
                    if not bars_in_window and auction_reached:
                        need_auction.append(ident)
            if need_auction:
                preloaded_auctions = pit_market.cache.opening_auctions_many(tuple(need_auction), last_day, real_dl)
            need_daily: list[Security] = []
            for ident in held_idents:
                entry = preloaded_intraday.get(ident)
                if isinstance(entry, HistoricalIntraday):
                    bars_in_window = any(bar.end.astimezone(BEIJING) <= close_at for bar in entry.bars)
                    if bars_in_window or (auction_reached and self._auction_has_trade(preloaded_auctions.get(ident))):
                        continue
                need_daily.append(ident)
            if need_daily:
                earliest_buy_all = min(
                    (lot.trading_date for lot in ledger.lots() if lot.remaining_shares > 0),
                    default=last_day,
                )
                lookup_start = min(first_day, earliest_buy_all)
                preloaded_daily = pit_market.cache.daily_bars_range_many(
                    tuple(need_daily), lookup_start, last_day, real_dl
                )

        status_cache: dict[tuple[str, str], _TerminalSecurityStatus] = {}
        holdings_by_unit: dict[str, tuple[BacktestHoldingSummary, ...]] = {}
        warnings_by_unit: dict[str, tuple[UnsettledHoldingWarning, ...]] = {}
        all_warnings: list[UnsettledHoldingWarning] = []

        for cfg in units:
            uid = cfg.unit_id
            unit_lots = ledger.lots((uid,))
            unit_holdings: list[BacktestHoldingSummary] = []
            unit_warnings: list[UnsettledHoldingWarning] = []

            for pos in by_unit_pos.get(uid, ()):
                sec = pos.position.security
                ident = Security(sec.market, sec.code)
                sec_key = (ident.market, ident.code)
                sec_lots = [
                    lot
                    for lot in unit_lots
                    if lot.remaining_shares > 0
                    and lot.position.security.market == ident.market
                    and lot.position.security.code == ident.code
                ]
                earliest_buy = sec_lots[0].trading_date if sec_lots else last_day
                display_sec = (
                    _resolve_security_display(sec_lots, pit_market.cached_name(ident))
                    if sec_lots
                    else Security(ident.market, ident.code, sec.name or pit_market.cached_name(ident))
                )

                val_price = self.resolve_eod_valuation_price(
                    ledger=ledger,
                    pit_market=pit_market,
                    unit_id=uid,
                    security=display_sec,
                    trading_date=last_day,
                    virtual_ceiling=virtual_ceiling,
                )
                carried_state = self._states.get(sec_key)
                last_price_day = carried_state.last_traded_date if carried_state is not None else None

                term_status = status_cache.get(sec_key)
                if term_status is None:
                    term_status = self._classify_terminal_security(
                        pit_market,
                        ident,
                        first_day,
                        last_day,
                        earliest_buy,
                        real_dl,
                        mark_at=close_at,
                        preloaded_intraday=preloaded_intraday,
                        preloaded_auctions=preloaded_auctions,
                        preloaded_daily=preloaded_daily,
                    )
                    status_cache[sec_key] = term_status

                mv = (val_price * Decimal(pos.shares)).quantize(_CENT, rounding=ROUND_HALF_UP)
                total_cost = sum(
                    (lot.remaining_amount + lot.remaining_fee for lot in sec_lots),
                    Decimal(0),
                )
                unrealized_pnl = (mv - total_cost.quantize(_CENT, rounding=ROUND_HALF_UP)).quantize(
                    _CENT, rounding=ROUND_HALF_UP
                )
                cost_px = pos.cost_price.quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
                ret_rate = (
                    (val_price / pos.cost_price - Decimal(1)).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
                    if pos.cost_price > Decimal(0)
                    else Decimal(0)
                )
                held_cnt = pit_market.held_days(earliest_buy, last_day)

                unit_holdings.append(
                    BacktestHoldingSummary(
                        unit_id=uid,
                        security=display_sec,
                        shares=pos.shares,
                        sellable_shares=pos.sellable_shares,
                        cost_price=cost_px,
                        valuation_price=val_price,
                        market_value=mv,
                        unrealized_pnl=unrealized_pnl,
                        return_rate=ret_rate,
                        earliest_buy_date=earliest_buy,
                        held_days=held_cnt,
                        valuation_status=term_status.valuation_status,
                        last_price_date=last_price_day,
                        warning_reason=term_status.reason_template,
                    )
                )

                if term_status.unsettled_status is not None and term_status.reason_template is not None:
                    warning = UnsettledHoldingWarning(
                        unit_id=uid,
                        security=display_sec,
                        shares=pos.shares,
                        status=term_status.unsettled_status,
                        last_valuation_price=val_price,
                        market_value=mv,
                        last_price_date=last_price_day,
                        reason=term_status.reason_template,
                    )
                    unit_warnings.append(warning)
                    all_warnings.append(warning)

            holdings_by_unit[uid] = tuple(unit_holdings)
            warnings_by_unit[uid] = tuple(unit_warnings)

        return holdings_by_unit, warnings_by_unit, tuple(all_warnings)


__all__ = [
    "DEFAULT_BENCHMARK_SECURITY",
    "BacktestValuationTracker",
    "build_comparison_response",
    "compute_scope_performance",
    "load_benchmark_nav_series",
    "parse_benchmark_security",
    "resolve_buy_fill_same_day_sellable",
    "settle_pre_open_corporate_actions",
]
