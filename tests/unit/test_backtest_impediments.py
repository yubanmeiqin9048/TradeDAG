from dataclasses import replace
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import Mock, patch

import pytest
from tradedag_sdk.data import HistoricalMinuteBar, HistoricalTrades, HistoricalTradeTick, Stamp
from tradedag_sdk.types import BEIJING, PositionKey, Security

from tradedag.backtest.analysis import trading_analysis
from tradedag.backtest.clock import CompiledSchedulePlan
from tradedag.backtest.models import (
    BacktestImpedimentGroup,
    BacktestMatchImpediment,
    BacktestOrderImpediments,
    BacktestOrderRecord,
    BacktestUnitConfig,
)
from tradedag.backtest.runner import BacktestRunner, PreparedBacktestConfig
from tradedag.kernel.types import HistoricalApproximations
from tradedag.market.models import CloseAuctionMatchingSnapshot, FineMatchingDayContext, MinuteMatchingSnapshot
from tradedag.platform.db.codec import canonical_json, load_json
from tradedag.trading.analytics.trades import ExecutionSample, execution_stats
from tradedag.trading.models import DEFAULT_SIMULATION_FEE, BacktestMatchingConfig, Batch, Order, Plan, TradeRule

STOCK = Security("SH", "600000")
OPEN = datetime(2026, 3, 2, 9, 30, tzinfo=BEIJING)
SUBMITTED = OPEN.replace(second=15)
CLOSE = OPEN.replace(hour=15, minute=0)
DAY = OPEN.date()
UNIT = BacktestUnitConfig("unit", "回测单元", "simulated", 5, None, Decimal(10000), DEFAULT_SIMULATION_FEE)


def _runner(config: BacktestMatchingConfig, effective: datetime = SUBMITTED) -> BacktestRunner:
    runner = BacktestRunner(
        PreparedBacktestConfig(
            workflows=(),
            workflow_steps={},
            entry_steps={},
            formula_snapshots={},
            units=(UNIT,),
            watchlists=(),
            trading_days=(DAY,),
            schedule_plan=CompiledSchedulePlan({}, (), ()),
            matching=config,
            approximations=HistoricalApproximations(),
        ),
        market_cache=Mock(),
        sources_backend=Mock(),
        formulas=Mock(),
    )
    batch = Batch("batch", "workflow", "run", ())
    plan = Plan(
        plan_id="plan",
        batch_id=batch.batch_id,
        intent_ids=(),
        main_node_id="node",
        position=PositionKey(UNIT.unit_id, STOCK),
        side="buy",
        limit_price=Decimal(10),
        shares=300,
        estimated_fee=Decimal(6),
        fee_rule=UNIT.fee_rule,
        rule=TradeRule(),
        input_ids=(),
        generated_at=effective,
        deadline=CLOSE,
        status="submitted",
        reason=None,
        environment="simulated",
        cycle_id=runner.ledger.get_unit(UNIT.unit_id).cycle_id,
    )
    order = Order(
        order_id="order",
        plan_id=plan.plan_id,
        external_order_id="order",
        send_state="terminal_received",
        acceptance="accepted",
        termination="open",
        cancel_state="none",
        filled_shares=0,
        filled_amount=Decimal(0),
        calculated_fee=Decimal(0),
        reconciliation="tracking",
        environment="simulated",
        effective_at=effective,
        remaining_shares=plan.shares,
        waiting_reason="等待撮合",
    )
    runner.ledger.reserve(order.order_id, plan, as_of=DAY)
    with runner._uow.write() as tx:
        runner._planning_store.save_batch(tx, batch)
        runner._planning_store.save_plan(tx, plan)
        runner._planning_store.save_order(tx, order)
    return runner


def _minute(minute: int, price: str, volume: int) -> MinuteMatchingSnapshot:
    end = OPEN.replace(minute=minute)
    px = Decimal(price)
    bar = HistoricalMinuteBar(end - timedelta(minutes=1), end, px, px, px, px, Decimal(volume), px * volume)
    return MinuteMatchingSnapshot(STOCK, DAY, bar, "ohlc", Decimal(11), Decimal(9), False)


def test_standard_skips_ineligible_minute_and_counts_repeated_blocks_before_partial_and_eod() -> None:
    runner = _runner(BacktestMatchingConfig())
    minutes = [_minute(32, "10.20", 800), _minute(33, "10.20", 800), _minute(34, "10", 400), _minute(35, "10", 0)]
    with patch.object(runner.pit_market, "minute_matching_snapshot", side_effect=minutes):
        runner._process_market_and_inflight_orders(OPEN.replace(minute=31))
        assert runner._build_order_records()[0].impediments is None
        for minute in range(32, 36):
            runner._process_market_and_inflight_orders(OPEN.replace(minute=minute))
            if minute == 34:
                evidence = runner._build_order_records()[0].impediments
                assert evidence and evidence.last.reason == "成交量或步长受限"
                assert "本次成交 100" in evidence.last.detail

    missing = CloseAuctionMatchingSnapshot(STOCK, DAY, None, None, None, None, False)
    with patch.object(runner.pit_market, "close_auction_matching_snapshot", return_value=missing):
        runner._process_market_and_inflight_orders(CLOSE)
    (record,) = runner._build_order_records()
    assert record.order.waiting_reason is None and record.order.remaining_shares == 0
    assert record.order.termination == "remainder_cancelled" and record.order.filled_shares == 100
    evidence = record.impediments
    assert evidence and evidence.count == 4
    assert evidence.first.reason == "未触价" and evidence.first.at == OPEN.replace(minute=32)
    assert "分钟最低价 10.20" in evidence.first.detail
    assert evidence.last.reason == "无成交量" and evidence.last.at == OPEN.replace(minute=35)
    assert load_json(BacktestOrderRecord, canonical_json(record)) == record


@pytest.mark.parametrize("observe", [False, True])
def test_fine_records_each_causal_tick_including_partial_fill_and_subsequent_block(observe: bool) -> None:
    runner = _runner(BacktestMatchingConfig(matching_mode="fine"))
    ticks = tuple(
        HistoricalTradeTick(second, OPEN.replace(second=second), Decimal(price), volume, "neutral", "continuous")
        for second, price, volume in [
            (15, "11", 900),
            (20, "10.2", 400),
            (25, "10", 400),
            (30, "10", 100),
            (45, "11", 400),
        ]
    )
    trades = HistoricalTrades(STOCK, DAY, Stamp("trades", CLOSE, None, DAY, "memory"), Decimal(10), ticks)
    context = FineMatchingDayContext(STOCK, DAY, trades, None, Decimal(11), Decimal(9), None, False)
    with patch.object(runner.pit_market, "fine_matching_day_context", return_value=context):
        if observe:
            for second in (16, 26, 50):
                runner._process_market_and_inflight_orders(OPEN.replace(second=second))
            assert runner._planning_store.orders["order"].filled_shares == 100
        runner._process_market_and_inflight_orders(OPEN.replace(minute=31))
        (record,) = runner._build_order_records()
        assert record.order.filled_shares == 100
        evidence = record.impediments
        assert evidence and evidence.count == 4
        assert evidence.first.reason == "未触价" and evidence.first.at == OPEN.replace(second=20)
        assert evidence.last.reason == "涨停封板" and evidence.last.at == OPEN.replace(second=45)
        assert "分笔成交价 11" in evidence.last.detail
        runner._process_market_and_inflight_orders(OPEN.replace(minute=32))
        runner._process_market_and_inflight_orders(CLOSE)
    (ended,) = runner._build_order_records()
    assert ended.order.waiting_reason is None
    assert ended.impediments and ended.impediments.count == 5 and ended.impediments.last.reason == "无分笔成交"


@pytest.mark.parametrize("at", [time(9, 20), time(9, 27), time(11, 30), time(12), time(14, 57)])
def test_blocked_cancel_preserves_order_and_reservation(at: time) -> None:
    runner = _runner(BacktestMatchingConfig(), OPEN.replace(minute=18))
    runner.clock.set(datetime.combine(DAY, at, BEIJING))
    original = runner._planning_store.orders["order"]
    before = runner.ledger.get_unit(UNIT.unit_id)
    order, result, reason, released = runner._request_order_cancel("order")
    assert result == "rejected" and released == 0 and reason and "不排队" in reason
    assert order == original == runner._planning_store.open_orders["order"]
    assert runner.ledger.get_unit(UNIT.unit_id) == before


def test_close_auction_retains_block_after_rejected_cancel() -> None:
    runner = _runner(BacktestMatchingConfig(), CLOSE - timedelta(minutes=2))
    runner.clock.set(CLOSE - timedelta(minutes=1))
    runner._request_order_cancel("order")
    assert runner._build_order_records()[0].impediments is None
    snapshot = CloseAuctionMatchingSnapshot(STOCK, DAY, Decimal("10.5"), 10000, None, None, False)
    with patch.object(runner.pit_market, "close_auction_matching_snapshot", return_value=snapshot):
        runner._process_market_and_inflight_orders(CLOSE)
    (record,) = runner._build_order_records()
    assert record.order.cancel_state == "none" and record.order.waiting_reason is None
    assert record.impediments and record.impediments.count == 1
    assert record.impediments.last.reason == "未触价" and record.impediments.last.at == CLOSE


def test_strict_missing_trades_is_explicit_rejection() -> None:
    runner = _runner(BacktestMatchingConfig(matching_mode="fine", fine_fallback="strict"))
    context = FineMatchingDayContext(STOCK, DAY, None, "数据缺失", None, None, None, False)
    with (
        patch.object(runner.pit_market, "fine_matching_day_context", return_value=context),
        patch.object(runner.pit_market, "has_matching_activity", return_value=True),
    ):
        runner._process_market_and_inflight_orders(OPEN.replace(second=45))
        assert runner._planning_store.orders["order"].termination == "open"
        runner._process_market_and_inflight_orders(OPEN.replace(minute=31))
    (record,) = runner._build_order_records()
    assert record.order.termination == "rejected" and record.order.remaining_shares == 0
    assert record.impediments and record.impediments.count == 1
    assert record.impediments.first.reason == "拒单" and "数据缺失" in record.impediments.first.detail
    analysis = trading_analysis((), (record,), (), {UNIT.unit_id: UNIT.fee_rule}, ())
    assert analysis.impediments == (BacktestImpedimentGroup("拒单", 1, 0, 300),)


def test_execution_uses_original_quantities_and_ranks_each_unfinished_order_once() -> None:
    runner = _runner(BacktestMatchingConfig())
    runner.clock.set(OPEN.replace(second=20))
    runner._request_order_cancel("order")
    (cancelled,) = runner._build_order_records()
    assert cancelled.impediments is None
    first = BacktestMatchImpediment(OPEN.replace(minute=32), "涨停封板", "分钟最低价 11 元")
    last = BacktestMatchImpediment(OPEN.replace(minute=33), "未触价", "分钟最低价 10.5 元")
    partial = replace(
        cancelled,
        order_id="partial",
        unit_id="second",
        security=replace(STOCK, name="浦发银行"),
        order=replace(cancelled.order, order_id="partial", filled_shares=100, filled_amount=Decimal(1000)),
        impediments=BacktestOrderImpediments(first, last, 200),
    )
    full = replace(
        partial,
        order_id="filled",
        shares=100,
        order=replace(partial.order, order_id="filled", termination="filled", cancel_state="none"),
    )
    etf = replace(
        cancelled,
        order_id="etf",
        security=Security("SH", "510300"),
        order=replace(cancelled.order, order_id="etf"),
        impediments=BacktestOrderImpediments(last, last, 1),
    )
    analysis = trading_analysis(
        (), (cancelled, partial, full, etf), (), {UNIT.unit_id: UNIT.fee_rule, "second": UNIT.fee_rule}, ()
    )
    assert analysis.impediments == (
        BacktestImpedimentGroup("未触价", 2, 1, 500),
        BacktestImpedimentGroup(None, 1, 0, 300),
    )
    stock_stats = execution_stats([ExecutionSample(300, 0), ExecutionSample(300, 100), ExecutionSample(100, 100)])
    etf_stats = execution_stats([ExecutionSample(300, 0)])
    assert analysis.execution_by_asset == {"stock": stock_stats, "etf": etf_stats}
    assert [(row.security, row.execution) for row in analysis.execution_by_security] == [
        (STOCK, stock_stats),
        (etf.security, etf_stats),
    ]
