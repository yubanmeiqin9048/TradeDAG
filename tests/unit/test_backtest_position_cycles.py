from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal

from tradedag_sdk.types import BEIJING, PositionKey, Security

from tradedag.backtest.analysis import attribution
from tradedag.backtest.metrics import compute_scope_performance
from tradedag.backtest.models import (
    BacktestDailyPosition,
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestExposure,
    BacktestFillRecord,
    BacktestLotMatch,
    BacktestOrderRecord,
    BacktestTradingAnalysis,
)
from tradedag.trading.analytics.trades import TradeSample, by_order, trade_stats
from tradedag.trading.models import DEFAULT_SIMULATION_FEE, Order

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


def test_holding_days_stats_and_by_order_preserves_first_non_null_days() -> None:
    merged = by_order(
        (
            TradeSample("o1", Decimal("10.00"), Decimal("100.00"), None, None, None),
            TradeSample("o1", Decimal("20.00"), Decimal("100.00"), None, None, 3),
            TradeSample("o1", Decimal("5.00"), Decimal("100.00"), None, None, 7),
            TradeSample("o2", Decimal("-15.00"), Decimal("100.00"), None, None, 0),
            TradeSample("o2", Decimal("-5.00"), Decimal("100.00"), None, None, 4),
            TradeSample("o3", Decimal("-10.00"), Decimal("100.00"), None, None, 2),
        )
    )
    assert [sample.holding_trading_days for sample in merged] == [3, 0, 2]
    stats = trade_stats(merged)
    assert stats.avg_holding_days == Decimal("1.67")
    assert stats.avg_win_holding_days == Decimal("3.00")
    assert stats.avg_loss_holding_days == Decimal("1.00")

    no_days = trade_stats((TradeSample("o4", Decimal("10.00"), Decimal("100.00"), None, None, None),))
    assert no_days.avg_holding_days is None
    assert no_days.avg_win_holding_days is None
    assert no_days.avg_loss_holding_days is None


def test_position_cycles_record_open_and_close_run_and_node_ids() -> None:
    open_buy = replace(_buy("open", FRIDAY), run_id="run-open", main_node_id="node-buy-open")
    add_buy = replace(_buy("add", MONDAY, price=11), run_id="run-add", main_node_id="node-buy-add")
    partial_sell = replace(_sell(open_buy, MONDAY, price=12), run_id="run-part", main_node_id="node-sell-part")
    close_sell = replace(
        _sell(add_buy, TUESDAY, price=12, removed="1105.00"), run_id="run-close", main_node_id="node-sell-close"
    )
    still_open = replace(
        _buy("hold", TUESDAY, position=PositionKey("a", Security("SZ", "000001"))),
        run_id="run-hold",
        main_node_id="node-buy-hold",
    )
    cycles = _analysis((open_buy, add_buy, partial_sell, close_sell, still_open)).position_cycles
    assert cycles is not None
    (closed,) = cycles.closed
    assert closed.open_run_id == "run-open"
    assert closed.open_node_id == "node-buy-open"
    assert closed.close_run_id == "run-close"
    assert closed.close_node_id == "node-sell-close"
    assert cycles.stats.avg_holding_days == Decimal("2.00")
    assert cycles.stats.avg_win_holding_days == Decimal("2.00")
    assert cycles.stats.avg_loss_holding_days is None

    (holding,) = cycles.holding
    assert holding.open_run_id == "run-hold"
    assert holding.open_node_id == "node-buy-hold"
    assert holding.close_run_id is None
    assert holding.close_node_id is None


def test_node_attribution_identities_and_concentration_without_inflation() -> None:
    buy_a = replace(_buy("buy-a", FRIDAY, price=10), workflow_id="wf-entry", main_node_id="n-buy-a")
    buy_b = replace(
        _buy("buy-b", FRIDAY, position=PositionKey("a", Security("SZ", "000001")), price=10),
        workflow_id="wf-entry",
        main_node_id="n-buy-b",
    )
    sell_a1 = replace(
        _sell(buy_a, MONDAY, shares=40, price=12, removed="402.00", fee=5),
        fill_id="sell-a-1",
        order_id="ord-sell-a1",
        workflow_id="wf-exit",
        main_node_id="n-sell-tp",
    )
    sell_a2 = replace(
        _sell(buy_a, TUESDAY, shares=60, price=13, removed="603.00", fee=5),
        fill_id="sell-a-2",
        order_id="ord-sell-a2",
        workflow_id="wf-exit",
        main_node_id="n-sell-tp",
    )
    sell_b = replace(
        _sell(buy_b, WEDNESDAY, shares=100, price=8, removed="1005.00", fee=5),
        fill_id="sell-b-1",
        order_id="ord-sell-b",
        workflow_id="wf-exit",
        main_node_id="n-sell-sl",
    )

    def _order_rec(fill: BacktestFillRecord, wf_name: str) -> BacktestOrderRecord:
        assert fill.filled_at is not None
        return BacktestOrderRecord(
            order_id=fill.order_id,
            plan_id=fill.plan_id,
            batch_id=fill.batch_id,
            workflow_id=fill.workflow_id,
            workflow_name=wf_name,
            run_id=fill.run_id,
            node_id=fill.main_node_id,
            unit_id=fill.position.unit_id,
            unit_name="单元A",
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
        for day in SESSIONS
    )
    node_names = {
        ("wf-entry", "n-buy-a"): "趋势突破买入",
        ("wf-exit", "n-sell-tp"): "分批止盈卖出",
        ("wf-exit", "n-sell-sl"): "止损清仓卖出",
    }
    workflow_names = {"wf-entry": "开仓工作流", "wf-exit": "平仓工作流"}
    perf = compute_scope_performance(
        scope_id="portfolio",
        name="组合汇总",
        initial_capital=Decimal(10_000),
        daily_snapshots=snapshots,
        complete_through=WEDNESDAY,
        benchmark_nav_by_day={},
        benchmark_available=False,
        orders=(_order_rec(sell_a1, "平仓工作流"), _order_rec(sell_a2, "平仓工作流"), _order_rec(sell_b, "平仓工作流")),
        fills=(sell_a1, sell_a2, sell_b),
        dividends=(),
        fee_rules_by_unit={"a": DEFAULT_SIMULATION_FEE},
        opening_cash=Decimal(7_990),
        node_names=node_names,
        workflow_names=workflow_names,
    )
    nodes = {(n.workflow_id, n.node_id, n.side): n for n in perf.analysis.nodes}
    assert ("wf-entry", "n-buy-a", "buy") in nodes
    assert ("wf-entry", "n-buy-b", "buy") in nodes
    buy_a_node = nodes["wf-entry", "n-buy-a", "buy"]
    assert buy_a_node.node_name == "趋势突破买入"
    assert buy_a_node.workflow_name == "开仓工作流"
    assert buy_a_node.execution.submitted_order_count == 0 and buy_a_node.rejected == 0
    assert buy_a_node.realized is not None and buy_a_node.realized.count == 1
    assert buy_a_node.realized.realized_pnl == Decimal("245.00")
    buy_b_node = nodes["wf-entry", "n-buy-b", "buy"]
    assert buy_b_node.node_name == "n-buy-b"
    assert buy_b_node.realized is not None and buy_b_node.realized.realized_pnl == Decimal("-210.00")

    sell_realized_sum = sum(
        (n.realized.realized_pnl for n in perf.analysis.nodes if n.side == "sell" and n.realized is not None),
        ZERO,
    )
    buy_realized_sum = sum(
        (n.realized.realized_pnl for n in perf.analysis.nodes if n.side == "buy" and n.realized is not None),
        ZERO,
    )
    assert sell_realized_sum == perf.analysis.orders.realized_pnl == Decimal("35.00")
    assert buy_realized_sum == perf.analysis.orders.realized_pnl

    attr = attribution(
        MONDAY,
        WEDNESDAY,
        Decimal(10_000),
        Decimal("10035.00"),
        ("a",),
        (),
        (sell_a1, sell_a2, sell_b),
        (),
        node_names=node_names,
        workflow_names=workflow_names,
    )
    assert attr.positive_security_count == 1
    assert attr.negative_security_count == 1
    assert attr.ex_top_one_pnl == Decimal("-210.00")
    assert attr.ex_top_one_return == Decimal("-0.021000")
    assert attr.ex_top_three_pnl == Decimal("-210.00")
    assert attr.ex_top_three_return == Decimal("-0.021000")
    assert [row.stats.realized_pnl for row in attr.by_node] == [
        Decimal("245.00"),
        Decimal("245.00"),
        Decimal("-210.00"),
        Decimal("-210.00"),
    ]
    assert {(row.node_id, row.side): row.node_name for row in attr.by_node} == {
        ("n-buy-a", "buy"): "趋势突破买入",
        ("n-sell-tp", "sell"): "分批止盈卖出",
        ("n-buy-b", "buy"): "n-buy-b",
        ("n-sell-sl", "sell"): "止损清仓卖出",
    }

    all_loss = attribution(
        WEDNESDAY,
        WEDNESDAY,
        Decimal(10_000),
        Decimal("9790.00"),
        ("a",),
        (),
        (sell_b,),
        (),
    )
    assert all_loss.positive_security_count == 0
    assert all_loss.negative_security_count == 1
    assert all_loss.ex_top_one_pnl == all_loss.total_pnl == Decimal("-210.00")
    assert all_loss.ex_top_three_pnl == all_loss.total_pnl == Decimal("-210.00")

    four_winners_positions = tuple(
        BacktestDailyPosition(
            trading_date=WEDNESDAY,
            unit_id="a",
            unit_name="单元A",
            security=Security("SH", f"60000{idx}"),
            shares=100,
            sellable_shares=100,
            cost_price=Decimal(10),
            valuation_price=Decimal(10) + Decimal(gain) / 100,
            market_value=Decimal(1000 + gain),
            unrealized_pnl=Decimal(gain),
            return_rate=Decimal(gain) / 1000,
            weight=Decimal("0.1"),
            earliest_buy_date=MONDAY,
            held_days=2,
        )
        for idx, gain in ((1, 400), (2, 300), (3, 200), (4, 100), (5, -50))
    )
    conc = attribution(
        MONDAY,
        WEDNESDAY,
        Decimal(10_000),
        Decimal(10_950),
        ("a",),
        four_winners_positions,
        (),
        (),
    )
    assert conc.positive_security_count == 4
    assert conc.negative_security_count == 1
    assert conc.ex_top_one_pnl == Decimal(550)
    assert conc.ex_top_one_return == Decimal("0.055000")
    assert conc.ex_top_three_pnl == Decimal(50)
    assert conc.ex_top_three_return == Decimal("0.005000")
