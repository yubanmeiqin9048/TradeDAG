"""
历史回测双层（组合汇总与单回测单元）净值曲线、对比基准、核心绩效指标、除权派息结算与收盘盯市估值核算。
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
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

from tradedag.backtest.analysis import cash_flows, trading_analysis
from tradedag.backtest.clock import CLOSE_AUCTION_TIME, OPEN_AUCTION_TIME, PRE_OPEN_SETTLEMENT_TIME
from tradedag.backtest.comparison import compare_fills
from tradedag.backtest.models import (
    BacktestAlignedComparisonPoint,
    BacktestAssumptionsSummary,
    BacktestCommonPeriod,
    BacktestComparisonResponse,
    BacktestComparisonTarget,
    BacktestConfigDiffRow,
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestEquityPoint,
    BacktestFillRecord,
    BacktestHoldingSummary,
    BacktestMetricComparisonRow,
    BacktestMetrics,
    BacktestOrderRecord,
    BacktestOutsidePeriod,
    BacktestReportQuality,
    BacktestReportSummary,
    BacktestScopePerformance,
    BacktestUnitConfig,
    ComparedBacktestReport,
    HoldingValuationStatus,
    LockedBacktestConfig,
    UnsettledHoldingStatus,
    UnsettledHoldingWarning,
)
from tradedag.backtest.risk import compute_drawdown_episodes, compute_risk
from tradedag.kernel.calendar import closed_session_cutoff
from tradedag.kernel.types import REFERENCE_INDICES, deadline_after
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.market.point_in_time import PointInTimeMarketData
from tradedag.trading.analytics.trades import rate
from tradedag.trading.ledger.state import LedgerState
from tradedag.trading.models import FeeRule, Lot, Plan, Position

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
) -> tuple[dict[date, Decimal], bool, tuple[date, ...]]:
    """
    通过本地历史行情缓存读取对比基准日线序列，并以回测首日有效昨收（缺失时取首日开盘价或收盘价）归一为 `1.0`。
    若末个交易日为当前自然日且真实时刻尚未达 `15:00` 收盘，当日基准点位仅按 `<= now` 已完成分时/竞价合成，不偷看当日收盘日线。
    """
    if market_cache is None or not trading_days:
        return {}, False, ()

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
                return {}, False, ()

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
        return {}, False, ()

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
        return {}, False, ()

    bars_by_day = {b.trading_date: b for b in in_range_bars}
    nav_by_day: dict[date, Decimal] = {}
    carried_days: list[date] = []
    carried_close = base_price
    for day in trading_days:
        if intraday_live_last_day and day == last_day:
            if intraday_live_mark is not None and intraday_live_mark > Decimal(0):
                carried_close = intraday_live_mark
            else:
                carried_days.append(day)
        else:
            bar = bars_by_day.get(day)
            if bar is not None and bar.close > Decimal(0):
                carried_close = bar.close
            else:
                carried_days.append(day)
        nav_by_day[day] = (carried_close / base_price).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP)
    return nav_by_day, True, tuple(carried_days)


def compute_scope_performance(
    *,
    scope_id: str,
    name: str,
    initial_capital: Decimal,
    daily_snapshots: Sequence[BacktestDailySnapshot],
    complete_through: date,
    benchmark_nav_by_day: Mapping[date, Decimal],
    benchmark_available: bool,
    orders: Sequence[BacktestOrderRecord],
    fills: Sequence[BacktestFillRecord],
    dividends: Sequence[BacktestDividendRecord],
    fee_rules_by_unit: Mapping[str, FeeRule],
    opening_cash: Decimal | None = None,
    unit_config: BacktestUnitConfig | None = None,
    holdings: Sequence[BacktestHoldingSummary] = (),
    unsettled_holdings: Sequence[UnsettledHoldingWarning] = (),
    node_names: Mapping[tuple[str, str], str] | None = None,
    workflow_names: Mapping[str, str] | None = None,
) -> BacktestScopePerformance:
    """
    统一核算组合汇总（`scope_id = "portfolio"`）或单个回测单元的日度净值、基准曲线、水下回撤与全套绩效指标。
    """
    n_days = len(daily_snapshots)
    point_drawdowns, raw_max_dd, drawdowns = compute_drawdown_episodes(daily_snapshots, initial_capital)
    deepest = drawdowns[0] if drawdowns else None

    prior_cash = opening_cash if opening_cash is not None else initial_capital
    cash_by_day = cash_flows(daily_snapshots, fills, dividends, prior_cash)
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
                cash_flow=cash_by_day[snap.trading_date],
                exposure=snap.exposure,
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
    sortino_ratio: Decimal | None = None
    if n_days >= 2:
        mean_r = sum(daily_returns) / n_days
        variance = sum((r - mean_r) ** 2 for r in daily_returns) / (n_days - 1)
        std_r = math.sqrt(variance) if variance > 0.0 else 0.0
        if std_r > 1e-15:
            sharpe_val = (mean_r / std_r) * math.sqrt(_TRADING_DAYS_PER_YEAR)
            if math.isfinite(sharpe_val):
                sharpe_ratio = Decimal(str(sharpe_val)).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)
        downside_dev = math.sqrt(sum(min(r, 0.0) ** 2 for r in daily_returns) / n_days)
        if downside_dev > 1e-15:
            sortino_val = (mean_r / downside_dev) * math.sqrt(_TRADING_DAYS_PER_YEAR)
            if math.isfinite(sortino_val):
                sortino_ratio = Decimal(str(sortino_val)).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

    calmar_ratio: Decimal | None = None
    if raw_cagr is not None and raw_max_dd > Decimal(0):
        calmar_ratio = (raw_cagr / raw_max_dd).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

    daily_win_rate = (
        (Decimal(positive_days) / Decimal(active_days)).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)
        if active_days > 0
        else None
    )

    analysis = trading_analysis(
        daily_snapshots,
        orders,
        fills,
        fee_rules_by_unit,
        unsettled_holdings,
        dividends,
        starts_flat=opening_cash is None,
        node_names=node_names,
        workflow_names=workflow_names,
    )
    total_turnover = analysis.fees.total_turnover
    annualized_turnover = Decimal(0)
    if n_days >= 1 and equity_sum > Decimal(0):
        avg_equity = equity_sum / Decimal(n_days)
        if avg_equity > Decimal(0):
            annualized_turnover = (
                ((total_turnover / Decimal(2)) / avg_equity) * (Decimal(_TRADING_DAYS_PER_YEAR) / Decimal(n_days))
            ).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)

    total_cash_div = sum((d.cash_payout for d in dividends), Decimal("0.00")).quantize(_CENT, rounding=ROUND_HALF_UP)
    cancelled_cnt = sum(1 for rec in orders if rec.order.termination == "remainder_cancelled")

    metrics = BacktestMetrics(
        total_return=total_return,
        cagr=cagr,
        benchmark_total_return=benchmark_total_return,
        excess_return=excess_return,
        max_drawdown=max_drawdown,
        max_drawdown_peak_date=deepest.peak_date if deepest else None,
        max_drawdown_trough_date=deepest.trough_date if deepest else None,
        max_drawdown_recovery_date=deepest.recovery_date if deepest else None,
        sharpe_ratio=sharpe_ratio,
        calmar_ratio=calmar_ratio,
        daily_win_rate=daily_win_rate,
        active_trading_days=active_days,
        positive_trading_days=positive_days,
        trade_win_rate=analysis.orders.win_rate,
        profit_loss_ratio=analysis.orders.profit_loss_ratio,
        closed_trade_count=analysis.orders.count,
        win_trade_count=analysis.orders.win_count,
        loss_trade_count=analysis.orders.loss_count,
        annualized_turnover=annualized_turnover,
        total_fees=analysis.fees.total_fees,
        commission_fees=sum((r.commission for r in analysis.asset_fees), Decimal(0)),
        stamp_tax_fees=sum((r.stamp_tax for r in analysis.asset_fees), Decimal(0)),
        transfer_fees=sum((r.transfer for r in analysis.asset_fees), Decimal(0)),
        total_cash_dividend=total_cash_div,
        sortino_ratio=sortino_ratio,
    )

    risk = compute_risk(
        curve=curve,
        complete_through=complete_through,
        initial_capital=initial_capital,
        daily_returns=daily_returns,
        drawdowns=drawdowns,
        trading_days_per_year=_TRADING_DAYS_PER_YEAR,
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
        analysis=analysis,
        risk=risk,
        equity_curve=tuple(curve),
        holdings=tuple(holdings),
        unsettled_holdings=tuple(unsettled_holdings),
    )


def _format_fee_rule(rule: FeeRule) -> str:
    return (
        f"股佣{rule.commission_rate.normalize()}(低{rule.minimum_commission})/印{rule.stamp_tax_rate.normalize()}"
        f"/过{rule.transfer_fee_rate.normalize()} | ETF佣{rule.etf_commission_rate.normalize()}(低{rule.etf_minimum_commission})"
    )


def _format_limit(value: Decimal | None) -> str:
    return f"{(value * 100).normalize():f}%" if value is not None else "不限"


def _build_config_diffs(
    entries: Sequence[ComparedBacktestReport],
) -> tuple[BacktestConfigDiffRow, ...]:
    rows: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    for entry in entries:
        column = entry.comparison_id
        summary = entry.summary
        config = entry.locked_config
        matching = config.matching
        approx = config.approximations
        units = config.units
        if entry.scope_id != "portfolio":
            units = tuple(u for u in units if u.unit_id == entry.scope_id)
        rows["workflows", "工作流与修订版本"][column] = ", ".join(
            f"{w.workflow_name}@{w.revision_id[:8]}({w.source_kind})" for w in config.workflows
        )
        rows["date_range", "回测起止区间"][column] = (
            f"{summary.start_date} ~ {summary.end_date} ({summary.trading_days_count}日)"
        )
        rows["unit_capital", "回测单元与初始资金"][column] = ", ".join(f"{u.name}:{u.initial_capital}" for u in units)
        rows["fee_rules", "交易费用规则"][column] = "; ".join(
            f"{u.name}[{_format_fee_rule(u.fee_rule)}]" if len(units) > 1 else _format_fee_rule(u.fee_rule)
            for u in units
        )
        rows["position_limits", "持股与仓位上限"][column] = "; ".join(
            (f"{u.name} " if len(units) > 1 else "")
            + f"持股 {u.max_holdings} 只，总仓位 {_format_limit(u.base_position_limit_pct)}，"
            + f"单股 {_format_limit(u.max_single_position_pct)}"
            for u in units
        )
        rows["matching_mode", "回测撮合模式"][column] = (
            f"精细模式({matching.fine_fallback})" if matching.matching_mode == "fine" else "标准模式"
        )
        rows["slippage", "滑点配置"][column] = (
            f"{matching.slippage_value.normalize():f} {'跳' if matching.slippage_mode == 'ticks' else 'bps'}"
        )
        rows["volume_participation_cap", "成交量参与比例上限"][column] = _format_limit(
            matching.volume_participation_cap
        )
        rows["approximations", "历史近似开关"][column] = (
            f"盘口定价={'开' if approx.book_pricing else '关'}, "
            f"静态属性={'开' if approx.static_facts else '关'}, "
            f"非时点选股={'开' if approx.non_pit_sources else '关'}"
        )

    return tuple(
        BacktestConfigDiffRow(key=key, label=label, has_diff=len(set(values.values())) > 1, values=values)
        for (key, label), values in rows.items()
    )


_COMPARISON_METRIC_FIELDS: tuple[tuple[str, str], ...] = (
    ("total_return", "累计收益率"),
    ("cagr", "年化收益率（CAGR）"),
    ("benchmark_total_return", "基准累计收益率"),
    ("excess_return", "累计超额收益率"),
    ("max_drawdown", "最大回撤"),
    ("sharpe_ratio", "夏普比率"),
    ("sortino_ratio", "索提诺比率"),
    ("calmar_ratio", "卡玛比率"),
    ("daily_win_rate", "日胜率"),
    ("trade_win_rate", "卖出原单胜率"),
    ("profit_loss_ratio", "卖出原单盈亏比"),
    ("annualized_turnover", "年化换手率"),
    ("total_fees", "累计总费用"),
    ("commission_fees", "累计佣金"),
    ("stamp_tax_fees", "累计印花税"),
    ("transfer_fees", "累计过户费"),
)


type ScopeLedger = tuple[
    Sequence[BacktestDailySnapshot],
    Sequence[BacktestOrderRecord],
    Sequence[BacktestFillRecord],
    Sequence[BacktestDividendRecord],
]


def _comparison_rows(
    performances: Mapping[str, BacktestScopePerformance],
    *,
    opening_label: str,
) -> tuple[BacktestMetricComparisonRow, ...]:
    return (
        BacktestMetricComparisonRow(
            key="initial_capital",
            label=opening_label,
            values={rid: perf.initial_capital for rid, perf in performances.items()},
        ),
        BacktestMetricComparisonRow(
            key="ending_equity",
            label="期末总资产",
            values={rid: perf.ending_equity for rid, perf in performances.items()},
        ),
        BacktestMetricComparisonRow(
            key="average_position",
            label="日终平均仓位",
            values={rid: perf.analysis.average_position for rid, perf in performances.items()},
        ),
        BacktestMetricComparisonRow(
            key="maximum_position",
            label="日终最高仓位",
            values={rid: perf.analysis.maximum_position for rid, perf in performances.items()},
        ),
        *(
            BacktestMetricComparisonRow(
                key=field_key,
                label=label,
                values={rid: getattr(perf.metrics, field_key) for rid, perf in performances.items()},
            )
            for field_key, label in _COMPARISON_METRIC_FIELDS
        ),
    )


def _comparison_series(
    performances: Mapping[str, BacktestScopePerformance],
    days: Sequence[date],
    benchmark_nav: Mapping[date, Decimal],
) -> tuple[BacktestAlignedComparisonPoint, ...]:
    curves = {rid: {p.trading_date: p for p in perf.equity_curve} for rid, perf in performances.items()}
    return tuple(
        BacktestAlignedComparisonPoint(
            trading_date=day,
            benchmark_nav=benchmark_nav.get(day),
            nav_by_report={rid: curve[day].nav if day in curve else None for rid, curve in curves.items()},
            drawdown_by_report={rid: curve[day].drawdown if day in curve else None for rid, curve in curves.items()},
        )
        for day in days
    )


def _common_benchmark(
    days: Sequence[date],
    aligned_dates: Sequence[date],
    aligned_benchmark_nav: Mapping[date, Decimal],
    performances: Mapping[str, BacktestScopePerformance],
) -> dict[date, Decimal]:
    start_index = aligned_dates.index(days[0])
    base = aligned_benchmark_nav.get(aligned_dates[start_index - 1]) if start_index else Decimal(1)
    if base and base > 0 and all(day in aligned_benchmark_nav for day in days):
        return {day: (aligned_benchmark_nav[day] / base).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP) for day in days}

    for perf in performances.values():
        base = Decimal(1)
        series: dict[date, Decimal] = {}
        for point in perf.equity_curve:
            if point.trading_date < days[0]:
                base = point.benchmark_nav
            elif point.trading_date <= days[-1] and point.benchmark_nav is not None and base and base > 0:
                series[point.trading_date] = (point.benchmark_nav / base).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP)
        if len(series) == len(days):
            return series
    return {}


def _report_quality(reports: Sequence[ComparedBacktestReport]) -> dict[str, BacktestReportQuality]:
    results: dict[str, BacktestReportQuality] = {}
    for report in reports:
        summary = report.summary
        assumptions = report.assumptions
        if summary.report_id in results or assumptions is None:
            continue
        skip_runs = sum(entry.skip_runs for entry in assumptions.entry_activity)
        fine_orders = summary.progress.order_count if summary.matching.matching_mode == "fine" else 0
        results[summary.report_id] = BacktestReportQuality(
            planning_skip_runs=skip_runs,
            planning_skip_rate=rate(skip_runs, summary.progress.run_count),
            fine_degradation_rate=rate(assumptions.fine_degraded_order_count, fine_orders),
            strict_rejection_rate=rate(assumptions.strict_rejections, fine_orders),
        )
    return results


def _outside_periods(
    snapshots: Sequence[BacktestDailySnapshot], start: date, end: date
) -> tuple[BacktestOutsidePeriod, ...]:
    before = [snap for snap in snapshots if snap.trading_date < start]
    after = [snap for snap in snapshots if snap.trading_date > end]
    return tuple(
        BacktestOutsidePeriod(
            trading_dates=tuple(snap.trading_date for snap in segment),
            order_count=sum(snap.order_count for snap in segment),
            fill_count=sum(snap.fill_count for snap in segment),
        )
        for segment in (before, after)
        if segment
    )


def _common_period(
    reports: Sequence[ComparedBacktestReport],
    performances: Mapping[str, BacktestScopePerformance],
    ledgers: Mapping[str, ScopeLedger],
    aligned_dates: Sequence[date],
    aligned_benchmark_nav: Mapping[date, Decimal],
    valuation_at: datetime,
) -> BacktestCommonPeriod | None:
    cutoff = closed_session_cutoff(valuation_at)
    common_days = {day for day in aligned_dates if day <= cutoff}
    unit_ids = None
    if all(report.scope_id == "portfolio" for report in reports):
        unit_ids = {unit.unit_id for unit in reports[0].locked_config.units}
    for report in reports:
        snapshots, _, _, _ = ledgers[report.comparison_id]
        common_days.intersection_update(snap.trading_date for snap in snapshots)
        if unit_ids is not None:
            unit_ids.intersection_update(unit.unit_id for unit in report.locked_config.units)
    if not common_days:
        return None

    days = sorted(common_days)
    if any(day not in common_days for day in aligned_dates if days[0] < day < days[-1]):
        return None

    benchmark_nav = _common_benchmark(days, aligned_dates, aligned_benchmark_nav, performances)
    period_performances: dict[str, BacktestScopePerformance] = {}
    fills_by_report: dict[str, Sequence[BacktestFillRecord]] = {}
    outside_periods: dict[str, tuple[BacktestOutsidePeriod, ...]] = {}
    for report in reports:
        rid = report.comparison_id
        snapshots, orders, fills, dividends = ledgers[rid]
        outside_periods[rid] = _outside_periods(snapshots, days[0], days[-1])
        opening = next((snap for snap in reversed(snapshots) if snap.trading_date < days[0]), None)
        fills_by_report[rid] = fills
        period_performances[rid] = compute_scope_performance(
            scope_id=report.scope_id,
            name=report.scope_name,
            unit_config=performances[rid].unit_config,
            initial_capital=opening.total_equity if opening else performances[rid].initial_capital,
            daily_snapshots=tuple(snap for snap in snapshots if snap.trading_date in common_days),
            complete_through=cutoff,
            benchmark_nav_by_day=benchmark_nav,
            benchmark_available=bool(benchmark_nav),
            orders=tuple(order for order in orders if order.trading_date in common_days),
            fills=tuple(fill for fill in fills if fill.trading_date in common_days),
            dividends=tuple(div for div in dividends if div.ex_date in common_days),
            opening_cash=opening.cash if opening else None,
            fee_rules_by_unit={unit.unit_id: unit.fee_rule for unit in report.locked_config.units},
            workflow_names={wf.workflow_id: wf.workflow_name for wf in report.locked_config.workflows},
        )

    return BacktestCommonPeriod(
        benchmark_available=bool(benchmark_nav),
        aligned_series=_comparison_series(period_performances, days, benchmark_nav),
        metric_rows=_comparison_rows(period_performances, opening_label="期初总资产"),
        execution_by_target={rid: perf.analysis.execution for rid, perf in period_performances.items()},
        outside_periods=outside_periods,
        comparable_unit_ids=tuple(sorted(unit_ids)) if unit_ids is not None else (),
        fill_diffs=compare_fills(fills_by_report, common_days, unit_ids),
    )


def build_comparison_response(
    *,
    benchmark_security: Security,
    aligned_benchmark_nav: Mapping[date, Decimal],
    aligned_benchmark_available: bool,
    valuation_at: datetime,
    report_ledgers: Mapping[str, ScopeLedger],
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
    组装 2 至 5 个组合或单元的原区间比较，并按最早的估值截止时刻重算共同完整区间。
    """
    compared_reports = tuple(
        ComparedBacktestReport(
            comparison_id=BacktestComparisonTarget(summary.report_id, perf.scope_id).comparison_id,
            scope_id=perf.scope_id,
            scope_name=perf.name,
            summary=summary,
            locked_config=locked_cfg,
            assumptions=assumptions,
            metrics=perf.metrics,
        )
        for summary, locked_cfg, assumptions, perf in report_bundles
    )

    config_diffs = _build_config_diffs(compared_reports)

    performances = {
        report.comparison_id: perf for report, (_, _, _, perf) in zip(compared_reports, report_bundles, strict=True)
    }
    aligned_dates = tuple(sorted({p.trading_date for perf in performances.values() for p in perf.equity_curve}))
    benchmark_nav = aligned_benchmark_nav if aligned_benchmark_available else {}

    return BacktestComparisonResponse(
        benchmark_security=benchmark_security,
        benchmark_available=aligned_benchmark_available,
        reports=compared_reports,
        config_diffs=config_diffs,
        aligned_dates=aligned_dates,
        aligned_series=_comparison_series(performances, aligned_dates, benchmark_nav),
        metric_rows=_comparison_rows(performances, opening_label="起始总本金"),
        execution_by_target={rid: perf.analysis.execution for rid, perf in performances.items()},
        report_quality=_report_quality(compared_reports),
        common_period=_common_period(
            compared_reports, performances, report_ledgers, aligned_dates, benchmark_nav, valuation_at
        ),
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
    "ScopeLedger",
    "build_comparison_response",
    "compute_scope_performance",
    "load_benchmark_nav_series",
    "parse_benchmark_security",
    "resolve_buy_fill_same_day_sellable",
    "settle_pre_open_corporate_actions",
]
