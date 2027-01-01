from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from tradedag.trading.analytics.trades import (
    ExecutionSample,
    FeeSample,
    TradeSample,
    by_order,
    execution_stats,
    fee_stats,
    trade_distributions,
    trade_stats,
)


def _sample(order_id: str, pnl: str, cost: int = 100) -> TradeSample:
    return TradeSample(order_id, Decimal(pnl), Decimal(cost), None, None, None)


def test_order_stats_use_last_fill_sequence_and_break_streaks_on_flat_trades() -> None:
    samples = (
        _sample("a", "11"),
        _sample("b", "-2"),
        _sample("c", "-2"),
        _sample("a", "-10", 150),
        _sample("d", "3"),
        _sample("e", "0"),
        _sample("f", "-2"),
    )
    fills = trade_stats(samples)
    assert fills.max_loss_streak == 3
    orders = by_order(samples)
    assert [s.order_id for s in orders] == ["b", "c", "a", "d", "e", "f"]
    assert orders[2] == _sample("a", "1", 250)
    stats = trade_stats(orders)
    assert stats.realized_pnl == fills.realized_pnl == Decimal(-2)
    assert stats.win_count == 2
    assert stats.loss_count == 3
    assert stats.flat_count == 1
    assert stats.win_rate == Decimal("0.3333")
    assert stats.max_win_streak == stats.max_loss_streak == 2
    assert stats.current_streak == -1


def test_trade_stats_round_ratios_only_after_dividing_unrounded_means() -> None:
    samples = (_sample("a", "0.01", 3), _sample("b", "0.02", 3), _sample("c", "-0.07", 3))
    overview = trade_stats(samples)
    assert overview.avg_win == Decimal("0.02")
    assert overview.profit_loss_ratio == Decimal("0.21")
    assert overview.profit_factor == Decimal("0.43")
    assert overview.win_rate == Decimal("0.6667")
    detailed = trade_stats(samples, rate_quant=Decimal("0.000001"), score_quant=Decimal("0.0001"))
    assert detailed.win_rate == Decimal("0.666667")
    assert detailed.avg_return == Decimal("-0.004444")
    assert detailed.profit_loss_ratio == Decimal("0.2143")
    assert detailed.profit_factor == Decimal("0.4286")
    assert detailed.avg_pnl == Decimal("-0.01")


def test_distributions_respect_return_boundaries_beijing_time_and_missing_cost() -> None:
    monday = date(2026, 11, 23)
    samples = (
        TradeSample("a", Decimal(-7), Decimal(100), datetime(2026, 11, 23, 1, 30, tzinfo=UTC), monday, 0),
        TradeSample("b", Decimal(7), Decimal(100), datetime(2026, 11, 23, 14, 30), monday, 5),
        _sample("c", "2", 0),
    )
    buckets = trade_distributions(samples)
    assert {b.key for b in buckets.return_buckets if b.count} == {"-7_-3", "gt_7"}
    assert {b.key for b in buckets.holding_days_buckets if b.count} == {"d1", "d4_5"}
    assert {b.key for b in buckets.session_buckets if b.count} == {"open_30m", "close_30m", "unknown"}
    assert buckets.weekday_buckets[0].count == 2
    assert buckets.weekday_buckets[0].win_rate == Decimal("0.5000")
    assert buckets.monthly_pnl == ()
    assert trade_stats(samples).avg_return == Decimal(0)


def test_minimum_commission_uses_aggregate_order_amount_and_fee_drag_uses_winning_fills() -> None:
    rate = Decimal("0.001")
    fills = (
        FeeSample("a", Decimal(3000), Decimal(5), rate, Decimal(5)),
        FeeSample("b", Decimal(100), Decimal(2), rate, Decimal(2)),
        FeeSample("a", Decimal(2000), Decimal(0), rate, Decimal(5)),
    )
    stats = fee_stats(fills, (_sample("a", "10"), _sample("a", "-9")))
    assert stats.total_turnover == Decimal(5100)
    assert stats.total_fees == Decimal(7)
    assert stats.fee_drag_ratio == Decimal("0.7000")
    assert stats.fee_turnover_bps == Decimal("13.73")
    assert stats.min_commission_ratio == Decimal("0.5000")


def test_execution_rates_distinguish_quantity_any_fill_and_equal_order_weights() -> None:
    orders = (ExecutionSample(200, 200), ExecutionSample(600, 100), ExecutionSample(100, 0))
    stats = execution_stats(orders)
    assert stats.submitted_order_count == 3
    assert stats.any_filled_order_count == 2
    assert stats.fully_filled_count == stats.partial_count == stats.unfilled_count == 1
    assert stats.fill_rate == Decimal("0.3333")
    assert stats.order_fill_rate == Decimal("0.6667")
    assert stats.mean_completion_rate == Decimal("0.3889")
    assert execution_stats(()).mean_completion_rate is None
