"""
历史回测双层（组合汇总与单回测单元）净值序列、可切换对比基准曲线、核心绩效指标与多报告对比核算。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Literal

from contracts.backtest import (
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
    LockedBacktestConfig,
    UnsettledHoldingWarning,
)
from contracts.common import (
    BEIJING,
    REFERENCE_INDICES,
    Problem,
    Rejected,
    Security,
    deadline_after,
    etf_market_for,
    is_etf_security,
    is_index_security,
)
from contracts.execution import FillRecord
from contracts.ledger import FeeRule
from market.historical_cache import HistoricalMarketCache

_CENT = Decimal("0.01")
_NAV_QUANT = Decimal("0.000001")
_RATIO_QUANT = Decimal("0.000001")
_SCORE_QUANT = Decimal("0.0001")
_PCT_QUANT = Decimal("0.0001")
_TEN = Decimal(10)
_TRADING_DAYS_PER_YEAR = 250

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
    from market.point_in_time import PointInTimeMarketData

    from .clock import CLOSE_AUCTION_TIME, OPEN_AUCTION_TIME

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
) -> tuple[list[tuple[Decimal, Decimal]], Decimal, date | None, date | None, date | None]:
    if not daily_snapshots or initial_capital <= Decimal(0):
        return [(Decimal(0), Decimal(0)) for _ in daily_snapshots], Decimal(0), None, None, None

    point_drawdowns: list[tuple[Decimal, Decimal]] = []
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
        point_drawdowns.append(
            (
                dd_neg.quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP),
                (dd_neg * Decimal(100)).quantize(_PCT_QUANT, rounding=ROUND_HALF_UP),
            )
        )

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
        dd_ratio, dd_pct = point_drawdowns[idx]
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
                drawdown_pct=dd_pct,
                daily_pnl=snap.daily_pnl,
                daily_return_pct=snap.daily_return_pct,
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
