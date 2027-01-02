from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from unittest.mock import Mock

import pytest
from tradedag_sdk.types import BEIJING, PositionKey, Security

from tradedag.backtest._sql import BacktestStore, StoredBenchmark, StoredReportCore
from tradedag.backtest.comparison import compare_fills
from tradedag.backtest.metrics import DEFAULT_BENCHMARK_SECURITY
from tradedag.backtest.models import (
    BacktestAssumptionsSummary,
    BacktestComparisonResponse,
    BacktestDailySnapshot,
    BacktestEntryActivity,
    BacktestExposure,
    BacktestFillRecord,
    BacktestFineFallback,
    BacktestLedgerTotals,
    BacktestLotMatch,
    BacktestOrderRecord,
    BacktestOutsidePeriod,
    BacktestReportSummary,
    BacktestTaskProgress,
    BacktestUnitConfig,
    LockedBacktestConfig,
)
from tradedag.backtest.service import BacktestService
from tradedag.kernel.types import HistoricalApproximations
from tradedag.trading.models import DEFAULT_SIMULATION_FEE, BacktestMatchingConfig, Order

DAY1, DAY2, DAY3, DAY4 = (date(2026, 3, day) for day in range(2, 6))
UNIT = BacktestUnitConfig("unit", "模拟组合", "simulated", 5, None, Decimal(10000), DEFAULT_SIMULATION_FEE)
BUY = BacktestFillRecord(
    fill_id="buy-fill",
    broker_fill_id="",
    order_id="buy-order",
    plan_id="plan",
    batch_id="batch",
    workflow_id="workflow",
    run_id="run",
    main_node_id="node",
    cycle_id=None,
    environment="simulated",
    position=PositionKey(UNIT.unit_id, Security("SH", "600000")),
    side="buy",
    trading_date=DAY1,
    filled_at=datetime.combine(DAY1, time(10), BEIJING),
    shares=100,
    amount=Decimal(1000),
    price=Decimal(10),
    fee=Decimal("5.01"),
    realized_pnl=None,
    cost_removed=Decimal(0),
    matches=(),
)
SELL = replace(
    BUY,
    fill_id="sell-fill",
    order_id="sell-order",
    side="sell",
    trading_date=DAY3,
    filled_at=datetime.combine(DAY3, time(10), BEIJING),
    amount=Decimal(900),
    price=Decimal(9),
    fee=Decimal("5.46"),
    realized_pnl=Decimal("-110.47"),
    cost_removed=Decimal("1005.01"),
    matches=(
        BacktestLotMatch(
            BUY.fill_id, BUY.workflow_id, BUY.run_id, BUY.main_node_id, DAY1, BUY.filled_at, 2, 100, Decimal("1005.01")
        ),
    ),
)


def _order(fill: BacktestFillRecord) -> BacktestOrderRecord:
    assert fill.filled_at is not None
    return BacktestOrderRecord(
        order_id=fill.order_id,
        plan_id=fill.plan_id,
        batch_id=fill.batch_id,
        workflow_id=fill.workflow_id,
        workflow_name="工作流",
        run_id=fill.run_id,
        node_id=fill.main_node_id,
        unit_id=fill.position.unit_id,
        unit_name=UNIT.name,
        security=fill.position.security,
        side=fill.side,
        trading_date=fill.trading_date,
        submitted_at=fill.filled_at,
        limit_price=fill.price,
        shares=fill.shares,
        estimated_fee=fill.fee,
        impediments=None,
        order=Order(
            order_id=fill.order_id,
            plan_id=fill.plan_id,
            external_order_id=None,
            send_state="terminal_received",
            acceptance="accepted",
            termination="filled",
            cancel_state="none",
            filled_shares=fill.shares,
            filled_amount=fill.amount,
            calculated_fee=fill.fee,
            reconciliation="reconciled",
            environment="simulated",
        ),
    )


def _report(
    rid: str,
    days: tuple[date, ...],
    *,
    unit: BacktestUnitConfig = UNIT,
    fills: tuple[BacktestFillRecord, ...] = (),
    benchmark: tuple[str, ...] = (),
    valuation_time: time = time(15),
) -> StoredReportCore:
    valuation_at = datetime.combine(days[-1], valuation_time, BEIJING)
    config = LockedBacktestConfig(
        (), (), (unit,), {}, BacktestMatchingConfig(), HistoricalApproximations(), DEFAULT_BENCHMARK_SECURITY
    )
    summary = BacktestReportSummary(
        report_id=rid,
        name=rid,
        notes="",
        origin="formal",
        status="completed",
        created_at=valuation_at,
        workflows=(),
        units=config.units,
        start_date=days[0],
        end_date=days[-1],
        trading_days_count=len(days),
        benchmark_security=config.benchmark_security,
        matching=config.matching,
        approximations=config.approximations,
        retain_all_node_traces=False,
        progress=BacktestTaskProgress(),
        initial_capital=unit.initial_capital,
    )
    previous = cash = unit.initial_capital
    snapshots: list[BacktestDailySnapshot] = []
    close_values = {DAY1: Decimal("1505.01"), DAY2: Decimal("1400.01")} if fills else {}
    for day in days:
        today = [fill for fill in fills if fill.trading_date == day]
        for fill in today:
            cash += (fill.amount if fill.side == "sell" else -fill.amount) - fill.fee
        value = close_values.get(day, Decimal(0))
        equity = cash + value
        ratio = value / equity
        snapshots.append(
            BacktestDailySnapshot(
                trading_date=day,
                cash=cash,
                reserved_cash=Decimal(0),
                market_value=value,
                total_equity=equity,
                nav=equity / unit.initial_capital,
                daily_pnl=equity - previous,
                daily_return=equity / previous - 1,
                holding_count=int(bool(value)),
                exposure=BacktestExposure(ratio, ratio, ratio, Decimal(0), None, None, 0, 0),
                order_count=len(today),
                fill_count=len(today),
                turnover_amount=sum((fill.amount for fill in today), Decimal(0)),
                fee_amount=sum((fill.fee for fill in today), Decimal(0)),
            )
        )
        previous = equity
    nav = dict(zip(days, map(Decimal, benchmark), strict=True)) if benchmark else {}
    return StoredReportCore(
        summary=summary,
        locked_config=config,
        locked_workflows=(),
        assumptions=None,
        benchmark=StoredBenchmark(valuation_at, nav, bool(nav), ()),
        daily_snapshots_by_scope={"portfolio": tuple(snapshots), unit.unit_id: tuple(snapshots)},
        orders=tuple(_order(fill) for fill in fills),
        fills=fills,
        dividends=(),
        terminal_holdings_by_unit={},
        unsettled_holdings_by_unit={},
        ledger_totals=BacktestLedgerTotals(orders=len(fills), fills=len(fills)),
    )


def _service(*cores: StoredReportCore) -> BacktestService:
    lookup = {core.summary.report_id: core for core in cores}
    store = Mock(spec=BacktestStore)
    store.load_report_core.side_effect = lookup.get
    service = BacktestService.__new__(BacktestService)
    service._store = store
    service._market_cache = None
    return service


def _compare(*cores: StoredReportCore) -> BacktestComparisonResponse:
    return _service(*cores).compare_reports(report_ids=tuple(core.summary.report_id for core in cores))


@pytest.mark.parametrize("count", [2, 3, 4, 5])
def test_compare_rebases_previous_equity_benchmark_and_carries_buy_lots(count: int) -> None:
    first = _report("first", (DAY1, DAY2, DAY3, DAY4), fills=(BUY, SELL), benchmark=("1.1", "1.122", "1.144", "1.15"))
    peers = [_report(str(i), (DAY2, DAY3), unit=replace(UNIT, name="改名")) for i in range(1, count)]
    result = _compare(first, *peers)
    assert result.aligned_dates == (DAY1, DAY2, DAY3, DAY4)
    assert result.aligned_series[0].nav_by_report["1"] is None
    assert result.aligned_series[-1].nav_by_report["1"] is None
    period = result.common_period
    assert period is not None and period.benchmark_available
    assert [p.trading_date for p in period.aligned_series] == [DAY2, DAY3]
    assert [p.benchmark_nav for p in period.aligned_series] == [Decimal("1.02"), Decimal("1.04")]
    assert period.aligned_series[0].nav_by_report["first"] == Decimal("0.99")
    assert period.aligned_series[0].drawdown_by_report["first"] == Decimal("-0.01")
    metrics = {row.key: row.values for row in period.metric_rows}
    metric_keys = [row.key for row in period.metric_rows]
    assert metric_keys[metric_keys.index("sharpe_ratio") + 1] == "sortino_ratio"
    full_metric_keys = [row.key for row in result.metric_rows]
    assert full_metric_keys[full_metric_keys.index("sharpe_ratio") + 1] == "sortino_ratio"
    assert metrics["sortino_ratio"]["first"] is not None
    assert metrics["sortino_ratio"]["1"] is None
    assert metrics["initial_capital"]["first"] == Decimal(10500)
    assert metrics["initial_capital"]["1"] == UNIT.initial_capital
    assert metrics["ending_equity"]["first"] == Decimal("9889.53")
    assert metrics["total_return"]["first"] == Decimal("-0.058140")
    assert metrics["max_drawdown"]["first"] == Decimal("0.058140")
    assert metrics["excess_return"]["first"] == Decimal("-0.098140")
    assert metrics["trade_win_rate"]["first"] == 0
    assert metrics["trade_win_rate"]["1"] is None
    assert metrics["total_fees"]["first"] == SELL.fee
    assert metrics["commission_fees"]["first"] == 5
    assert metrics["stamp_tax_fees"]["first"] == Decimal("0.45")
    expected_turnover = (Decimal(900 * 125) / Decimal("20284.53")).quantize(Decimal("0.000001"))
    assert metrics["annualized_turnover"]["first"] == expected_turnover
    (diff,) = period.fill_comparisons
    assert diff.trading_date == DAY3 and diff.side == "sell"
    assert diff.differences == ("presence",)
    assert len(diff.values) == count and diff.values["1"] is None
    assert diff.values["first"] is not None and diff.values["first"].amount == SELL.amount
    assert period.outside_periods["first"] == (
        BacktestOutsidePeriod((DAY1,), 1, 1),
        BacktestOutsidePeriod((DAY4,), 0, 0),
    )
    assert period.outside_periods["1"] == ()


@pytest.mark.parametrize("fallback", ["strict", "downgrade"])
def test_compare_execution_uses_selected_days_but_quality_uses_all_orders_and_rounds(
    fallback: BacktestFineFallback,
) -> None:
    core = _report("a", (DAY1, DAY2, DAY3), fills=(BUY, SELL))
    strict = fallback == "strict"
    matching = BacktestMatchingConfig(matching_mode="fine", fine_fallback=fallback)
    buy, sell = core.orders
    partial = replace(buy, shares=400, order=replace(buy.order, termination="remainder_cancelled"))
    unfilled = replace(
        buy,
        order_id="unfilled",
        order=replace(
            buy.order,
            order_id="unfilled",
            acceptance="rejected" if strict else "accepted",
            termination="rejected" if strict else "remainder_cancelled",
            filled_shares=0,
            filled_amount=Decimal(0),
            calculated_fee=Decimal(0),
        ),
    )
    activity = BacktestEntryActivity(
        workflow_id="workflow",
        workflow_name="工作流",
        entry_id="entry",
        entry_name="每日",
        runs=3,
        timeouts=0,
        plans=3,
        skips=5,
        skip_runs=1,
        skip_reasons=(),
        submitted=3,
        detail_runs=2,
    )
    first = replace(
        core,
        orders=(partial, unfilled, sell),
        daily_snapshots_by_scope={
            scope: (replace(days[0], order_count=2), *days[1:]) for scope, days in core.daily_snapshots_by_scope.items()
        },
        locked_config=replace(core.locked_config, matching=matching),
        summary=replace(core.summary, matching=matching, progress=BacktestTaskProgress(run_count=3, order_count=3)),
        ledger_totals=replace(core.ledger_totals, orders=3, runs=3),
        assumptions=BacktestAssumptionsSummary(
            approximations=core.summary.approximations,
            entry_activity=(activity,),
            source_coverage=(),
            planning_skip_count=activity.skips,
            fine_degraded_order_count=0 if strict else 2,
            strict_rejections=1 if strict else 0,
        ),
    )
    peer = replace(
        _report("b", (DAY3,)), assumptions=BacktestAssumptionsSummary(HistoricalApproximations(), source_coverage=())
    )
    result = _compare(first, peer)
    execution = result.execution_by_target["a"]
    assert execution.submitted_order_count == 3 and execution.any_filled_order_count == 2
    assert execution.order_fill_rate == Decimal("0.6667")
    assert execution.fill_rate == Decimal("0.3333")
    assert execution.mean_completion_rate == Decimal("0.4167")
    quality = result.report_quality["a"]
    assert quality.planning_skip_runs == 1 and quality.planning_skip_rate == Decimal("0.3333")
    assert quality.fine_degradation_rate == (0 if strict else Decimal("0.6667"))
    assert quality.strict_rejection_rate == (Decimal("0.3333") if strict else 0)
    assert result.report_quality["b"].planning_skip_rate is None
    assert result.report_quality["b"].fine_degradation_rate is None
    assert result.report_quality["b"].strict_rejection_rate is None
    period = result.common_period
    assert period is not None
    assert period.outside_periods["a"] == (BacktestOutsidePeriod((DAY1, DAY2), 2, 1),)
    common = period.execution_by_target["a"]
    assert common.submitted_order_count == common.any_filled_order_count == 1
    assert common.fill_rate == common.mean_completion_rate == common.order_fill_rate == 1
    empty = period.execution_by_target["b"]
    assert empty.submitted_order_count == 0
    assert empty.fill_rate is empty.mean_completion_rate is empty.order_fill_rate is None


def test_compare_excludes_intraday_close_and_nonmatching_units_without_zero_filling() -> None:
    first = _report("a", (DAY1, DAY2, DAY3), fills=(BUY, SELL))
    partial = _report("b", (DAY2, DAY3), valuation_time=time(14, 59))
    service = _service(first, partial)
    assert service.get_report_detail("a").intraday_cutoff is None
    assert service.get_report_detail("b").intraday_cutoff == datetime.combine(DAY3, time(14, 59), BEIJING)
    period = _compare(first, partial).common_period
    assert period is not None and not period.benchmark_available
    assert [p.trading_date for p in period.aligned_series] == [DAY2]
    assert period.aligned_series[0].benchmark_nav is None
    assert period.outside_periods["b"] == (BacktestOutsidePeriod((DAY3,), 0, 0),)
    assert period.execution_by_target["a"].submitted_order_count == 0
    assert not period.fill_comparisons
    different = _report("c", (DAY3,), unit=replace(UNIT, unit_id="another"))
    period = _compare(first, different).common_period
    assert period is not None and not period.comparable_unit_ids and not period.fill_comparisons
    assert _compare(partial, different).common_period is None
    assert _compare(first, _report("d", (DAY4,))).common_period is None


def test_fill_comparison_retains_identical_fills_and_separates_economic_changes_from_splits() -> None:
    second = replace(BUY, fill_id="second", shares=200, price=Decimal(11), amount=Decimal(2200), fee=Decimal("0.02"))
    renamed = replace(BUY, position=PositionKey(UNIT.unit_id, Security("SH", "600000", "浦发银行")), workflow_id="wf2")
    split = replace(second, order_id="second-order")
    identical = replace(renamed, shares=300, amount=Decimal(3200), price=Decimal(3200) / 300, fee=Decimal("5.03"))
    (matched,) = compare_fills({"a": (BUY,), "b": (renamed,)}, {DAY1}, {UNIT.unit_id})
    assert matched.differences == ()
    assert not matched.split_only
    assert matched.security.name == "浦发银行"
    assert matched.values["a"] is not None and matched.values["b"] is not None
    assert matched.values["a"].shares == matched.values["b"].shares == 100
    (row,) = compare_fills({"a": (BUY, second), "b": (identical,)}, {DAY1}, {UNIT.unit_id})
    assert row.split_only and row.differences == ("fill_count",)
    a, b = row.values["a"], row.values["b"]
    assert a and b and a.order_count == b.order_count == 1 and a.fill_count == 2 and b.fill_count == 1
    (row,) = compare_fills({"a": (BUY, second), "b": (renamed, split)}, {DAY1}, {UNIT.unit_id})
    assert row.split_only and row.differences == ("order_count",)
    a, b = row.values["a"], row.values["b"]
    assert a and b and a.order_count == 1 and b.order_count == 2
    assert a.shares == 300 and a.amount == Decimal(3200) and a.fees == Decimal("5.03")
    assert a.weighted_price == Decimal(3200) / 300

    changed = replace(split, fee=Decimal("5.02"), price=Decimal(12), amount=Decimal(2400))
    (row,) = compare_fills({"a": (BUY, second), "b": (renamed, changed)}, {DAY1}, {UNIT.unit_id})
    assert not row.split_only
    assert row.differences == ("amount", "weighted_price", "fees", "order_count")


def test_fill_diff_groups_by_unit_security_day_and_side_only() -> None:
    another_unit = replace(BUY, position=PositionKey("other", BUY.position.security))
    other_market = replace(BUY, position=PositionKey(UNIT.unit_id, Security("SZ", BUY.position.security.code)))
    later = replace(BUY, trading_date=DAY2)
    sale = replace(SELL, trading_date=DAY1)
    smaller = replace(BUY, shares=50, amount=Decimal(500))
    reports = {"a": (BUY, sale, later, another_unit, other_market, SELL), "b": (smaller,)}
    rows = compare_fills(reports, {DAY1, DAY2}, {UNIT.unit_id, "other"})
    assert len(rows) == 5
    assert all(row.trading_date != DAY3 for row in rows)
    assert [row.differences for row in rows].count(("presence",)) == 4
    assert ("shares", "amount") in [row.differences for row in rows]
