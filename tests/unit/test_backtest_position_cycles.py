from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal

from tradedag_sdk.types import BEIJING, PositionKey, Security

from tradedag.backtest.metrics import compute_scope_performance
from tradedag.backtest.models import (
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestExposure,
    BacktestFillRecord,
    BacktestLotMatch,
    BacktestTradingAnalysis,
)
from tradedag.trading.models import DEFAULT_SIMULATION_FEE

SESSIONS = tuple(date(2026, 3, day) for day in (6, 9, 10, 11))
FRIDAY, MONDAY, TUESDAY, WEDNESDAY = SESSIONS
ETF = Security("SH", "518880", "黄金ETF")
POSITION = PositionKey("a", ETF)
ZERO = Decimal(0)


def _buy(name: str, day: date, *, position: PositionKey = POSITION, price: int = 10) -> BacktestFillRecord:
    return BacktestFillRecord(
        fill_id=name,
        broker_fill_id="",
        order_id=name,
        plan_id="plan",
        batch_id="batch",
        workflow_id="workflow",
        run_id="run",
        main_node_id="node",
        cycle_id=None,
        environment="simulated",
        position=position,
        side="buy",
        trading_date=day,
        filled_at=datetime.combine(day, time(10), BEIJING),
        shares=100,
        amount=Decimal(100 * price),
        price=Decimal(price),
        fee=Decimal(5),
        realized_pnl=None,
        cost_removed=ZERO,
        matches=(),
    )


def _sell(
    buy: BacktestFillRecord,
    day: date,
    *,
    shares: int = 100,
    price: int = 11,
    removed: str = "1005.00",
    fee: int = 5,
) -> BacktestFillRecord:
    cost = Decimal(removed)
    amount = Decimal(shares * price)
    match = BacktestLotMatch(
        buy.fill_id,
        buy.workflow_id,
        buy.run_id,
        buy.main_node_id,
        buy.trading_date,
        buy.filled_at,
        SESSIONS.index(day) - SESSIONS.index(buy.trading_date),
        shares,
        cost,
    )
    return replace(
        buy,
        fill_id=f"sell-{buy.fill_id}-{shares}",
        order_id=f"sell-{buy.fill_id}",
        side="sell",
        trading_date=day,
        filled_at=datetime.combine(day, time(10), BEIJING),
        shares=shares,
        amount=amount,
        price=Decimal(price),
        fee=Decimal(fee),
        realized_pnl=amount - fee - cost,
        cost_removed=cost,
        matches=(match,),
    )


def _analysis(
    fills: tuple[BacktestFillRecord, ...],
    dividends: tuple[BacktestDividendRecord, ...] = (),
    *,
    opening_cash: Decimal | None = None,
) -> BacktestTradingAnalysis:
    days = SESSIONS if opening_cash is None else SESSIONS[2:]
    snapshots = tuple(
        BacktestDailySnapshot(
            trading_date=day,
            cash=Decimal(10_000),
            reserved_cash=ZERO,
            market_value=ZERO,
            total_equity=Decimal(10_000),
            nav=Decimal(1),
            daily_pnl=ZERO,
            daily_return=ZERO,
            holding_count=0,
            exposure=BacktestExposure(ZERO, ZERO, ZERO, ZERO, None, None, 0, 0),
            order_count=0,
            fill_count=0,
            turnover_amount=ZERO,
            fee_amount=ZERO,
        )
        for day in days
    )
    return compute_scope_performance(
        scope_id="portfolio",
        name="组合汇总",
        initial_capital=Decimal(10_000),
        daily_snapshots=snapshots,
        complete_through=days[-1],
        benchmark_nav_by_day={},
        benchmark_available=False,
        orders=(),
        fills=fills,
        dividends=dividends,
        fee_rules_by_unit={fill.position.unit_id: DEFAULT_SIMULATION_FEE for fill in fills},
        opening_cash=opening_cash,
    ).analysis


def test_intraday_reentry_follows_ledger_sequence_and_separates_positions() -> None:
    first = _buy("first", FRIDAY)
    other_unit = _buy("other", FRIDAY, position=PositionKey("b", ETF))
    stock = _buy("stock", FRIDAY, position=PositionKey("a", Security("SZ", "000001")))
    second = _buy("second", FRIDAY)
    last = _buy("last", FRIDAY)
    cycles = _analysis(
        (
            first,
            other_unit,
            stock,
            _sell(first, FRIDAY),
            second,
            _sell(second, FRIDAY, price=9),
            last,
        )
    ).position_cycles
    assert cycles is not None
    assert [row.net_pnl for row in cycles.closed] == [-110, 90]
    assert all(row.held_days == 0 and row.remaining_shares == 0 for row in cycles.closed)
    assert cycles.stats.count == 2 and cycles.stats.win_rate == Decimal("0.5")
    assert cycles.stats.realized_pnl == -20 and cycles.stats.current_streak == -1
    assert [row.position for row in cycles.holding] == [last.position, stock.position, other_unit.position]
    assert all(row.held_days == 3 and row.net_pnl == 0 and row.return_rate is None for row in cycles.holding)


def test_added_shares_dividends_and_partial_fills_extend_original_cycle_until_flat() -> None:
    first = _buy("first", FRIDAY)
    addition = _buy("addition", MONDAY, price=11)
    ex_day = BacktestDividendRecord(
        "div", "a", Security("SH", ETF.code), TUESDAY, 100, Decimal(2), Decimal(2), Decimal(20), 20
    )
    fills = (
        first,
        addition,
        _sell(first, MONDAY, price=9),
        _sell(addition, TUESDAY, price=10, removed="920.84"),
    )
    partial = _analysis(fills, (ex_day,)).position_cycles
    assert partial is not None and partial.stats.count == 0 and partial.stats.win_rate is None
    (holding,) = partial.holding
    assert holding.closed_at is None and holding.held_days == 3 and holding.remaining_shares == 20
    assert holding.net_pnl == Decimal("-15.84") and holding.return_rate is None

    final = _sell(addition, TUESDAY, shares=20, removed="184.16", fee=0)
    reopened = _buy("reopened", TUESDAY)
    analysis = _analysis((*fills, final, reopened), (ex_day,))
    cycles = analysis.position_cycles
    assert cycles is not None
    (closed,) = cycles.closed
    assert closed.opened_at == first.filled_at and closed.closed_at == final.filled_at and closed.held_days == 2
    assert (closed.bought_shares, closed.added_shares, closed.sold_shares, closed.remaining_shares) == (200, 20, 220, 0)
    assert closed.buy_fees == closed.sell_fees == 10 and closed.dividends == 20
    assert closed.net_pnl == cycles.stats.realized_pnl == 20
    assert closed.return_rate == cycles.stats.avg_return == Decimal("0.009479")
    assert analysis.fills.count == 3 and analysis.orders.count == 2 and analysis.orders.realized_pnl == 0
    (holding,) = cycles.holding
    assert holding.opened_at == reopened.filled_at and holding.held_days == 1
    assert holding.added_shares == holding.dividends == holding.net_pnl == 0
    assert analysis.fees.total_fees == closed.buy_fees + closed.sell_fees + holding.buy_fees


def test_comparison_with_opening_position_keeps_sell_statistics_without_creating_cycles() -> None:
    carried = _buy("carried", MONDAY)
    analysis = _analysis((_sell(carried, TUESDAY),), opening_cash=Decimal(8995))
    assert analysis.position_cycles is None
    assert analysis.orders.count == 1 and analysis.orders.realized_pnl == 90
