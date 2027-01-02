from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from statistics import stdev

import pytest
from tradedag_sdk.types import Security

from tradedag.backtest.metrics import compute_scope_performance
from tradedag.backtest.models import BacktestDailySnapshot, BacktestExposure, BacktestScopePerformance
from tradedag.kernel import calendar
from tradedag.trading.analytics.valuation import _ClosedTradeRecord, _daily_curve
from tradedag.trading.models import OverviewClosedTrade


@pytest.fixture
def days(local_sessions: tuple[date, ...]) -> tuple[date, ...]:
    return tuple(day for day in local_sessions if day.year == 2024)


def _performance(
    days: Sequence[date],
    equities: Sequence[int],
    benchmark: Sequence[Decimal] = (),
    *,
    fees: Mapping[date, Decimal] | None = None,
    complete_through: date = date.max,
) -> BacktestScopePerformance:
    dates = days[: len(equities)]
    fees_by_day = fees or {}
    snapshots = tuple(
        BacktestDailySnapshot(
            exposure=BacktestExposure(Decimal(0), Decimal(0), Decimal(0), Decimal(0), None, None, 0, 0),
            trading_date=day,
            cash=Decimal(equity),
            reserved_cash=Decimal(0),
            market_value=Decimal(0),
            total_equity=Decimal(equity),
            nav=Decimal(equity) / 100,
            daily_pnl=Decimal(equity - previous),
            daily_return=(Decimal(equity) / previous - 1).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
            holding_count=0,
            order_count=0,
            fill_count=0,
            turnover_amount=Decimal(0),
            fee_amount=fees_by_day.get(day, Decimal(0)),
        )
        for day, (previous, equity) in zip(dates, pairwise((100, *equities)), strict=True)
    )
    return compute_scope_performance(
        scope_id="portfolio",
        name="组合汇总",
        initial_capital=Decimal(100),
        daily_snapshots=snapshots,
        complete_through=complete_through,
        benchmark_nav_by_day=dict(zip(dates, benchmark, strict=True)) if benchmark else {},
        benchmark_available=bool(benchmark),
        orders=(),
        fills=(),
        dividends=(),
        fee_rules_by_unit={},
    )


def test_initial_loss_recovery_equal_peaks_and_first_trough(days: tuple[date, ...]) -> None:
    performance = _performance(days, [95, 90, 90, 100, 100, 99, 98, 99])
    risk = performance.risk
    first, current = risk.drawdowns
    assert first.initial_peak and first.is_longest
    assert first.peak_date == first.start_date == performance.metrics.max_drawdown_peak_date == days[0]
    assert first.trough_date == performance.metrics.max_drawdown_trough_date == days[1]
    assert first.recovery_date == performance.metrics.max_drawdown_recovery_date == days[3]
    assert first.underwater_days == 3
    assert first.loss_amount == 10
    assert first.depth == performance.metrics.max_drawdown == -performance.equity_curve[1].drawdown == Decimal("0.1")
    assert not current.initial_peak and not current.is_longest
    assert current.peak_date == days[4]
    assert current.start_date == days[5]
    assert current.trough_date == days[6]
    assert current.recovery_date is None
    assert current.underwater_days == 3
    assert current.loss_amount == 2
    assert risk.worst_day_date == days[1]
    assert risk.worst_day_pnl == -5
    assert risk.worst_day_return == Decimal("-0.052632")


def test_top_five_include_separate_longest_and_current_only_once(days: tuple[date, ...]) -> None:
    equities = [80, 100, 82, 100, 78, 100, 79, 100, 81, 100, 90, 100, 99, 99, 99, 100, 98]
    drawdowns = _performance(days, equities).risk.drawdowns
    assert [item.loss_amount for item in drawdowns] == [22, 21, 20, 19, 18, 1, 2]
    assert drawdowns[5].is_longest and drawdowns[5].underwater_days == 3
    assert drawdowns[6].recovery_date is None
    still_underwater = _performance(days, equities[:-2]).risk.drawdowns
    assert len(still_underwater) == 6
    assert still_underwater[-1].is_longest and still_underwater[-1].recovery_date is None


def test_calendar_periods_use_preceding_close_and_include_first_day(days: tuple[date, ...]) -> None:
    dates = (date(2023, 12, 29), *days, date(2025, 1, 2))
    equities = [110, *([121] * len(days)), 110]
    benchmark = [Decimal("1.25"), *([Decimal("1.50")] * len(days)), Decimal("1.20")]
    fees = {
        dates[0]: Decimal("0.73"),
        days[0]: Decimal("1.21"),
        days[1]: Decimal("0.05"),
        days[-1]: Decimal("3.32"),
        dates[-1]: Decimal("0.80"),
    }
    risk = _performance(dates, equities, benchmark, fees=fees).risk
    before, year, after = risk.yearly_returns
    assert before.fees == Decimal("0.73") and after.fees == Decimal("0.80")
    assert year.fees == Decimal("4.58")
    assert before.partial and after.partial and not year.partial
    assert before.trading_days == after.trading_days == 1
    assert before.return_rate == Decimal("0.1")
    assert before.benchmark_return == Decimal("0.25")
    assert year.start_date == days[0] and year.end_date == days[-1]
    assert year.trading_days == len(days)
    assert after.return_rate == Decimal("-0.090909")
    assert after.benchmark_return == Decimal("-0.2")
    assert len(risk.monthly_returns) == 14
    assert all(not month.partial for month in risk.monthly_returns[1:-1])
    january = risk.monthly_returns[1]
    assert january.fees == Decimal("1.26")
    assert risk.monthly_returns[2].fees == 0
    assert risk.monthly_returns[-2].fees == Decimal("3.32")
    assert january.start_date == date(2024, 1, 2) and january.end_date == date(2024, 1, 31)
    assert january.return_rate == year.return_rate == Decimal("0.1")
    assert january.pnl == year.pnl == 11
    assert risk.complete_months == 12 and risk.positive_months == 1
    assert risk.monthly_win_rate == Decimal("0.083333")
    assert risk.worst_month == risk.monthly_returns[2]
    assert january.benchmark_return == year.benchmark_return == Decimal("0.2")
    assert january.excess_return == year.excess_return == Decimal("-0.1")


def test_missing_session_or_calendar_is_partial_and_no_benchmark_stays_unknown(
    days: tuple[date, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    gap = _performance(days[:3] + days[4:], [100] * (len(days) - 1)).risk
    assert gap.monthly_returns[0].partial and gap.yearly_returns[0].partial
    assert gap.monthly_returns[0].benchmark_return is None
    assert gap.yearly_returns[0].excess_return is None
    monkeypatch.setattr(calendar, "_sessions", lambda: ())
    unavailable = _performance(days, [100] * len(days)).risk
    assert all(period.partial for period in (*unavailable.monthly_returns, *unavailable.yearly_returns))


def test_rolling_uses_sixty_unrounded_daily_returns_and_sample_volatility(days: tuple[date, ...]) -> None:
    equities = [91] * 59 + [98, 98]
    assert not _performance(days, equities[:59]).risk.rolling
    risk = _performance(days, equities).risk
    first, second = risk.rolling
    assert first.trading_date == days[59] and second.trading_date == days[60]
    assert first.return_rate == Decimal("-0.02")
    assert second.return_rate == Decimal("0.076923")
    returns = [Decimal("-0.09"), *([Decimal(0)] * 58), Decimal(7) / 91, Decimal(0)]
    for actual, sample in (
        (first.annualized_volatility, returns[:60]),
        (second.annualized_volatility, returns[1:]),
        (risk.annualized_volatility, returns),
    ):
        assert actual == (stdev(sample) * Decimal(250).sqrt()).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def test_intraday_year_end_keeps_pnl_but_excludes_unfinished_window(days: tuple[date, ...]) -> None:
    risk = _performance(days, [100] * (len(days) - 1) + [90], complete_through=days[-2]).risk
    assert risk.yearly_returns[-1].partial and risk.monthly_returns[-1].partial
    assert risk.monthly_returns[-1].return_rate == Decimal("-0.1")
    assert not risk.monthly_returns[-2].partial
    assert risk.complete_months == 11 and risk.monthly_win_rate == 0
    assert risk.worst_day_date == days[0] and risk.annualized_volatility == 0
    assert risk.rolling[-1].trading_date == days[-2]
    assert risk.rolling[-1].return_rate == 0
    assert not _performance(days, [100] * 60, complete_through=days[58]).risk.rolling


def test_empty_single_day_and_flat_curve(days: tuple[date, ...]) -> None:
    empty = _performance(days, []).risk
    assert not empty.drawdowns and not empty.monthly_returns and not empty.yearly_returns and not empty.rolling
    assert empty.annualized_volatility is empty.worst_day_date is empty.worst_day_return is empty.worst_day_pnl is None
    single = _performance(days, [100]).risk
    assert single.annualized_volatility is None and single.worst_day_date == days[0]
    assert single.complete_months == 0 and single.monthly_win_rate is None and single.worst_month is None
    flat = _performance(days, [100] * 60).risk
    assert not flat.drawdowns and flat.annualized_volatility == 0
    assert len(flat.rolling) == 1 and flat.rolling[0].annualized_volatility == 0
    assert flat.worst_day_date == days[0] and flat.worst_day_return == 0
    assert flat.downside_volatility == 0
    assert len(flat.rolling_short) == 41
    assert flat.rolling[0].sharpe_ratio is None
    assert flat.rolling_short[0].sharpe_ratio is None


def test_sortino_downside_volatility_and_dual_rolling_windows(days: tuple[date, ...]) -> None:
    all_up = _performance(days, [101, 102, 103, 104, 105])
    assert all_up.metrics.sortino_ratio is None
    assert all_up.risk.downside_volatility == Decimal("0.000000")
    assert all_up.risk.rolling_short == ()

    single = _performance(days, [95])
    assert single.metrics.sortino_ratio is None
    assert single.risk.downside_volatility is None

    equities = [95, 100, 96, 104, 102]
    perf = _performance(days, equities)
    returns = [equity / prev - 1.0 for prev, equity in pairwise((100, *equities))]
    mean_r = sum(returns) / len(returns)
    downside_dev = math.sqrt(sum(min(r, 0.0) ** 2 for r in returns) / len(returns))
    expected_sortino = Decimal(str((mean_r / downside_dev) * math.sqrt(250))).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    expected_downside_vol = Decimal(str(downside_dev * math.sqrt(250))).quantize(
        Decimal("0.000001"), rounding=ROUND_HALF_UP
    )
    assert perf.metrics.sortino_ratio == expected_sortino
    assert perf.risk.downside_volatility == expected_downside_vol

    intraday_perf = _performance(days, equities, complete_through=days[3])
    closed_returns = returns[:4]
    closed_downside = math.sqrt(sum(min(r, 0.0) ** 2 for r in closed_returns) / len(closed_returns) * 250)
    assert intraday_perf.risk.downside_volatility == Decimal(str(closed_downside)).quantize(
        Decimal("0.000001"), rounding=ROUND_HALF_UP
    )

    series = [100 + (i % 5) - (2 if i % 4 == 0 else 0) for i in range(61)]
    assert not _performance(days, series[:19]).risk.rolling_short
    short_only = _performance(days, series[:20]).risk
    assert len(short_only.rolling_short) == 1 and not short_only.rolling
    assert short_only.rolling_short[0].trading_date == days[19]

    full_risk = _performance(days, series).risk
    assert len(full_risk.rolling) == 2
    assert len(full_risk.rolling_short) == 42
    assert full_risk.rolling_short[0].trading_date == days[19]
    assert full_risk.rolling_short[-1].trading_date == days[60]
    series_returns = [equity / prev - 1.0 for prev, equity in pairwise((100, *series))]
    for window, sample in (
        (full_risk.rolling_short[0], series_returns[:20]),
        (full_risk.rolling_short[-1], series_returns[41:61]),
        (full_risk.rolling[0], series_returns[:60]),
        (full_risk.rolling[1], series_returns[1:61]),
    ):
        sample_mean = sum(sample) / len(sample)
        sample_std = math.sqrt(sum((r - sample_mean) ** 2 for r in sample) / (len(sample) - 1))
        expected_sharpe = Decimal(str((sample_mean / sample_std) * math.sqrt(250))).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        assert window.sharpe_ratio == expected_sharpe

    cutoff_risk = _performance(days, series, complete_through=days[59]).risk
    assert len(cutoff_risk.rolling) == 1 and cutoff_risk.rolling[-1].trading_date == days[59]
    assert len(cutoff_risk.rolling_short) == 41 and cutoff_risk.rolling_short[-1].trading_date == days[59]


def test_overview_uses_realized_pnl_and_counts_only_observed_days(days: tuple[date, ...]) -> None:
    records = []
    for day, pnl in ((days[0], -5), (days[4], -3), (days[7], 8), (days[10], -1)):
        trade = OverviewClosedTrade(
            fill_id=day.isoformat(),
            order_id="sell",
            plan_id="plan",
            unit_id="unit",
            unit_name="单元",
            environment="simulated",
            security=Security("SH", "600000"),
            trading_date=day,
            shares=100,
            cost=Decimal(100),
            proceeds=Decimal(100 + pnl),
            fee=Decimal(0),
            realized_pnl=Decimal(pnl),
        )
        records.append(_ClosedTradeRecord(trade, "sh_main", None, "manual", None))
    curve, maximum, rate, duration, current = _daily_curve([], records, Decimal(100))
    assert [point.drawdown_amount for point in curve] == [5, 8, 0, 1]
    assert (maximum, rate, duration, current) == (8, Decimal("0.08"), 2, 1)
    unknown, maximum, rate, duration, current = _daily_curve([], records, None)
    assert all(point.drawdown_ratio is None for point in unknown)
    assert (maximum, rate, duration, current) == (8, None, 2, 1)
