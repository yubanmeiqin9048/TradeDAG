"""
通过公开核心、隔离 SQLite 和模拟终端迁入卖出业务断言，金额使用独立算例。
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.common import Exchange, Security
from contracts.configuration import SellingConfiguration, TimedSell
from contracts.core import OperationAction, OperationRequest, TaskStatus
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.execution_rules import SellPlan
from contracts.market import CalendarDay, CalendarResult, QuoteField, QuoteValue, ResultStatus
from contracts.portfolio import Holding, HoldingLot, Ledger
from contracts.storage import CommitOutcome
from contracts.terminal import (
    AccountPosition,
    ExternalOrderReference,
    FillEvidence,
    HistoryCoverage,
    OrderEvidence,
    OrderStatus,
    SendStatus,
    Side,
)
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import BuyingScenario
from tests.fakes.scenario import FixedMarket
from tests.fakes.sqlite import CommitFaults


class SellingMarket(FixedMarket):
    """
    显式日期表及可控盘口，不连接真实行情或按工作日猜测日历。
    """

    def __init__(self, clock) -> None:
        super().__init__(clock)
        self.days: dict[date, bool | None] = {
            date(2026, 11, 13): True,
            date(2026, 11, 14): False,
            date(2026, 11, 15): False,
            date(2026, 11, 16): True,
            date(2026, 11, 17): True,
            date(2026, 11, 18): True,
        }
        self.bid = Decimal("10.50")
        self.price = Decimal("10.50")
        self.preclose = Decimal(10)
        self.trading = True
        self.age = 0

    def is_trading_date(self, trading_date):
        return self.days.get(trading_date) is True

    def calendar(self, request, deadline, *, refresh=False):
        count = (request.end - request.start).days + 1
        days = tuple(
            CalendarDay(request.start + timedelta(days=i), self.days.get(request.start + timedelta(days=i)))
            for i in range(count)
        )
        return CalendarResult(
            request,
            days,
            ResultStatus.AVAILABLE if all(day.is_trading_day is not None for day in days) else ResultStatus.PARTIAL,
        )

    def quote(self, request, deadline, *, refresh=False):
        value = super().quote(request, deadline, refresh=refresh)
        current = self.clock.now().time()
        phase = (
            "opening_auction"
            if current.hour == 9 and current.minute < 25
            else "afternoon"
            if current.hour >= 13
            else "morning"
        )
        evidence = tuple(
            replace(
                item,
                phase=phase,
                source_time=self.clock.now() - timedelta(seconds=self.age),
                fetched_at=item.fetched_at - timedelta(seconds=self.age),
                fetched_monotonic=item.fetched_monotonic - self.age,
            )
            for item in value.fields[0].evidence
        )
        fields = (
            QuoteValue(QuoteField.LAST, self.price, evidence, True),
            QuoteValue(QuoteField.TRADING, self.trading, evidence, True),
            QuoteValue(QuoteField.PRECLOSE, self.preclose, evidence, True),
        )
        assert value.book is not None
        book = replace(value.book, evidence=evidence, bids=(replace(value.book.bids[0], price=self.bid),))
        return replace(value, fields=fields, book=book)


class SellingScenario(BuyingScenario):
    """
    在外部行情边界注入卖出专用日历与盘口。
    """

    market: SellingMarket

    def __init__(self) -> None:
        super().__init__()
        self.market = SellingMarket(self.clock)


def selling_scenario(
    tmp_path: Path, selling: SellingConfiguration | None = None
) -> tuple[SellingScenario, SQLiteStorage]:
    """
    两池各九百股、各本金 8910 元；账户另有外部五百股，不归入股池。
    """
    scenario = SellingScenario()
    from contracts.configuration import PoolConfiguration

    configuration = PoolConfiguration(
        "卖出池",
        "source-1",
        1,
        False,
        "09:30",
        "15:00",
        30,
        "source",
        selling=selling or SellingConfiguration(Decimal(5), max_holding_days=1, timed=TimedSell(1, "09:45")),
    )
    scenario.snapshot = replace(scenario.snapshot, configuration=configuration, factors=())
    lots = tuple(
        HoldingLot(
            f"lot-{pool}",
            f"buy-{pool}",
            pool,
            scenario.security,
            f"fill-{pool}",
            date(2026, 11, 13),
            900,
            Decimal(8910),
            Decimal(8915),
        )
        for pool in ("pool-1", "pool-2")
    )
    ledger = Ledger(
        Decimal(10000),
        tuple(Holding(lot.pool_id, lot.security, lot.quantity, lot.cost, lot.principal) for lot in lots),
        lots=lots,
    )
    scenario.storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, ledger)
    with scenario.storage.transaction() as transaction:
        transaction.put_configuration(replace(scenario.snapshot, pool_id="pool-2", snapshot_id="snapshot-2"))
        transaction.commit()
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 2300, 2300),)
    )
    return scenario, scenario.storage


def test_multiple_conditions_send_one_pool_order_and_preserve_share_allocation(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    app = scenario.application()
    request = OperationRequest("sell", "pool-1", OperationAction.SELL)
    app.submit(request)
    task = app.run_next()
    assert task is not None and task.status == TaskStatus.AWAITING_FILLS
    assert [(item.side, item.quantity, item.limit_price) for item in scenario.terminal.sent] == [
        ("sell", 900, Decimal("10.50"))
    ]
    assert isinstance(task.orders[0].plan, SellPlan)
    assert set(task.orders[0].plan.triggers) == {"duration", "timed", "take_profit"}
    assert app.get_ledger().sell_reservations[0].remaining_quantity == 900
    assert [(item.lot_id, item.quantity) for item in app.get_ledger().sell_reservations[0].allocations] == [
        ("lot-pool-1", 900)
    ]
    assert app.submit(request) == task
    app.submit(OperationRequest("sell-again", "pool-1", OperationAction.SELL))
    app.run_next()
    assert len(scenario.terminal.sent) == 1
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("sell") == task
    assert reopened.get_ledger().sell_reservations[0].remaining_quantity == 900
    assert reopened.get_ledger().lots[0].timed_due
    reopened.close()


def run_sell(app, request_id="sell", pool_id="pool-1"):
    app.submit(OperationRequest(request_id, pool_id, OperationAction.SELL))
    return app.run_next()


def test_average_includes_same_day_lot_but_t_plus_one_only_allocates_previous_fill(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path, SellingConfiguration(take_profit_pct=Decimal(1)))
    first = replace(storage.get_ledger().lots[0], quantity=400, principal=Decimal(3960), cost=Decimal(3962))
    second = replace(
        first,
        lot_id="same-day",
        filled_on=scenario.clock.now().date(),
        quantity=500,
        principal=Decimal(5000),
        cost=Decimal(5003),
    )
    with storage.transaction() as transaction:
        transaction.put_ledger(
            Ledger(
                Decimal(10000),
                (Holding("pool-1", scenario.security, 900, Decimal(8965), Decimal(8960)),),
                lots=(first, second),
            )
        )
        transaction.commit()
    scenario.market.price = scenario.market.bid = Decimal("10.04")
    app = scenario.application()
    assert run_sell(app).status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    scenario.market.price = scenario.market.bid = Decimal("10.06")
    task = run_sell(app, "higher")
    assert task.status == TaskStatus.AWAITING_FILLS
    assert scenario.terminal.sent[0].quantity == 400
    assert [(item.lot_id, item.quantity) for item in app.get_ledger().sell_reservations[0].allocations] == [
        ("lot-pool-1", 400)
    ]
    publish_sell(scenario, 400, Decimal(4024), Decimal(2))
    app.query("higher")
    assert app.get_ledger().holdings[0].principal == Decimal(5000)
    assert app.get_ledger().lots == (second,)
    storage.close()


@pytest.mark.parametrize(
    "change,setting",
    [
        ("10.50", SellingConfiguration(take_profit_pct=Decimal(5))),
        ("9.50", SellingConfiguration(stop_loss_pct=Decimal(5))),
    ],
)
def test_profit_and_loss_thresholds_include_equality(
    tmp_path: Path, change: str, setting: SellingConfiguration
) -> None:
    scenario, storage = selling_scenario(tmp_path, setting)
    with storage.transaction() as transaction:
        ledger = transaction.get_ledger()
        transaction.put_ledger(
            replace(
                ledger,
                holdings=tuple(replace(item, principal=Decimal(9000)) for item in ledger.holdings),
                lots=tuple(replace(item, principal=Decimal(9000)) for item in ledger.lots),
            )
        )
        transaction.commit()
    scenario.market.price = scenario.market.bid = Decimal(change)
    assert run_sell(scenario.application()).status == TaskStatus.AWAITING_FILLS
    assert len(scenario.terminal.sent) == 1
    storage.close()


@pytest.mark.parametrize("failed", ["auction", "suspended", "stale"])
def test_timed_due_persists_through_unusable_quote_and_reopen(tmp_path: Path, failed: str) -> None:
    scenario, storage = selling_scenario(tmp_path, SellingConfiguration(timed=TimedSell(1, "09:15")))
    if failed == "auction":
        scenario.clock.current = scenario.clock.current.replace(hour=9, minute=16)
    elif failed == "suspended":
        scenario.market.trading = False
    else:
        scenario.market.age = 6
    app = scenario.application()
    assert run_sell(app).status == TaskStatus.BLOCKED
    assert app.get_ledger().lots[0].timed_due
    assert scenario.terminal.sent == []
    storage.close()
    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    scenario.clock.current = scenario.clock.current.replace(hour=10, minute=0) + timedelta(days=1)
    scenario.market.trading = True
    scenario.market.age = 0
    scenario.market.bid = Decimal("9.70")
    assert run_sell(scenario.application(), "fresh").status == TaskStatus.AWAITING_FILLS
    assert scenario.terminal.sent[0].limit_price == Decimal("9.70")
    reopened.close()


def test_unknown_calendar_and_same_day_fills_never_sell_or_borrow_other_pool(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    scenario.market.days[date(2026, 11, 14)] = None
    app = scenario.application()
    assert run_sell(app).status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    scenario.market.days[date(2026, 11, 14)] = False
    with storage.transaction() as transaction:
        ledger = transaction.get_ledger()
        transaction.put_ledger(
            replace(
                ledger,
                lots=tuple(
                    replace(lot, filled_on=scenario.clock.now().date()) if lot.pool_id == "pool-1" else lot
                    for lot in ledger.lots
                ),
            )
        )
        transaction.commit()
    assert run_sell(app, "same-day").status == TaskStatus.BLOCKED
    assert run_sell(app, "other", "pool-2").status == TaskStatus.AWAITING_FILLS
    assert scenario.terminal.sent[0].quantity == 900
    storage.close()


@pytest.mark.parametrize("changed", ["sellable", "price", "condition", "configuration", "pause"])
def test_send_rechecks_fixed_plan_and_blocks_whole_order_on_change(tmp_path: Path, changed: str) -> None:
    scenario, storage = selling_scenario(tmp_path, SellingConfiguration(take_profit_pct=Decimal(5)))
    query = scenario.terminal.query
    calls = 0

    def queried(order_date, *, call=None):
        nonlocal calls
        calls += 1
        result = query(order_date, call=call)
        if calls == 2:
            if changed == "sellable":
                result = replace(result, positions=(AccountPosition(scenario.security, 2300, 100),))
            elif changed == "price":
                scenario.market.bid = Decimal("10.49")
            elif changed == "condition":
                scenario.market.price = Decimal(10)
            else:
                with storage.transaction() as transaction:
                    if changed == "configuration":
                        transaction.put_configuration(replace(scenario.snapshot, version=2))
                    else:
                        from contracts.portfolio import TradingPause

                        ledger = transaction.get_ledger()
                        transaction.put_ledger(
                            replace(ledger, pauses=(TradingPause(None, None, "人工暂停", scenario.clock.now()),))
                        )
                    transaction.commit()
        return result

    scenario.terminal.query = queried
    app = scenario.application()
    task = run_sell(app)
    assert task.status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    assert app.get_ledger().sell_reservations == ()
    assert task.orders[0].plan.quantity == 900
    assert len(task.queries) == 2
    storage.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
@pytest.mark.parametrize("stage", [1, 2, 3])
def test_sell_atomic_reserve_and_possible_commit_gaps_never_retry(
    tmp_path: Path, outcome: CommitOutcome, persist: bool, stage: int
) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage = selling_scenario(tmp_path)
        app = scenario.application()
        app.submit(OperationRequest("sell", "pool-1", OperationAction.SELL))
        faults.fail_commit_after(stage, outcome, persist=persist)
        with pytest.raises(StorageUnavailable):
            app.run_next()
        assert len(scenario.terminal.sent) == (1 if stage == 3 else 0)
        saved = app.get_progress("sell")
        assert saved is not None
        assert len(saved.orders) == len(app.get_ledger().sell_reservations)
        storage.close()
        scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
        rebuilt = scenario.application()
        assert rebuilt.submit(OperationRequest("sell", "pool-1", OperationAction.SELL)) == saved
        assert rebuilt.run_next() is None
        assert len(scenario.terminal.sent) == (1 if stage == 3 else 0)
        reopened.close()


def publish_sell(
    scenario: BuyingScenario, quantity: int, amount: Decimal, fee: Decimal, *, cancelled: bool = False
) -> None:
    """
    发布原卖单累计及真实逐笔；账户总量含另一池与外部份额。
    """
    request = scenario.terminal.sent[-1]
    reference = ExternalOrderReference(
        scenario.terminal.account_id, request.order_date, f"{len(scenario.terminal.sent):05d}"
    )
    state = (
        OrderStatus.CANCELLED
        if cancelled
        else OrderStatus.FILLED
        if quantity == request.quantity
        else OrderStatus.PARTIALLY_FILLED
    )
    order = OrderEvidence(
        reference,
        request.security,
        Side.SELL,
        request.quantity,
        request.limit_price,
        quantity,
        amount,
        quantity == request.quantity,
        state,
        request.quantity - quantity if cancelled else 0,
    )
    fill = FillEvidence(reference, request.order_date, "sell-fill", request.security, Side.SELL, quantity, amount, fee)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(order,),
        fills=(fill,),
        positions=(AccountPosition(request.security, 2300 - quantity, 2300 - quantity),),
    )


def test_partial_sell_releases_original_principal_and_fee_cost_separately(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("sell", "pool-1", OperationAction.SELL))
    app.run_next()
    publish_sell(scenario, 200, Decimal(2100), Decimal(2))
    task = app.query("sell")
    assert task.orders[0].state == "partial"
    ledger = app.get_ledger()
    own = next(item for item in ledger.holdings if item.pool_id == "pool-1")
    assert (own.quantity, own.principal, own.cost) == (700, Decimal(6930), Decimal("6933.89"))
    assert ledger.cash == Decimal(12098)
    assert ledger.sell_reservations[0].remaining_quantity == 700
    assert next(item for item in ledger.holdings if item.pool_id == "pool-2").principal == Decimal(8910)
    app.query("sell")
    assert app.get_ledger() == ledger
    request = scenario.terminal.sent[0]
    original = scenario.terminal.result
    second = replace(original.fills[0], fill_id="sell-rest", quantity=700, amount=Decimal(7350), fee=Decimal(3))
    scenario.terminal.result = replace(
        original,
        orders=(
            replace(
                original.orders[0],
                filled_quantity=900,
                filled_amount=Decimal(9450),
                full_fill=True,
                status=OrderStatus.FILLED,
            ),
        ),
        fills=(*original.fills, second),
        positions=(AccountPosition(request.security, 1400, 1400),),
    )
    task = app.query("sell")
    assert task.orders[0].state == "filled"
    assert app.get_ledger().sell_reservations == ()
    assert not any(item.pool_id == "pool-1" for item in app.get_ledger().holdings)
    assert not any(item.pool_id == "pool-1" for item in app.get_ledger().lots)
    assert app.get_ledger().cash == Decimal(19445)
    storage.close()


def test_cancelled_remaining_requires_manual_original_order_resume_at_fresh_price(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("sell", "pool-1", OperationAction.SELL))
    original = app.run_next()
    assert original is not None
    publish_sell(scenario, 100, Decimal(1050), Decimal(1), cancelled=True)
    task = app.query("sell")
    assert task.orders[0].state == "cancelled_remaining"
    assert next(item for item in app.get_ledger().holdings if item.pool_id == "pool-1").principal == Decimal(7920)
    assert app.get_ledger().sell_reservations == ()
    assert any(item.pool_id == "pool-1" and item.sell_only for item in app.get_ledger().pauses)
    app.submit(OperationRequest("ordinary", "pool-1", OperationAction.SELL))
    app.run_next()
    assert len(scenario.terminal.sent) == 1
    scenario.market.bid = Decimal("9.80")
    app.sell_resume("resume", original.orders[0].order_id)
    resumed = app.run_next()
    assert resumed is not None and resumed.status == TaskStatus.AWAITING_FILLS
    assert [(item.quantity, item.limit_price) for item in scenario.terminal.sent] == [
        (900, Decimal("10.50")),
        (800, Decimal("9.80")),
    ]
    assert resumed.request.resume_order_id == original.orders[0].order_id
    assert app.sell_resume("resume", original.orders[0].order_id) == resumed
    storage.close()


@pytest.mark.parametrize(
    "setting,expected,auction",
    [
        (SellingConfiguration(max_holding_days=1, sell_slippage_pct=Decimal("0.01")), "9.99", False),
        (SellingConfiguration(max_holding_days=1, sell_slippage_pct=Decimal(100)), "9.00", False),
        (SellingConfiguration(max_holding_days=1, auction_discount_pct=Decimal(2)), "9.80", True),
    ],
)
def test_continuous_floor_and_native_bounds_and_explicit_auction_price(
    tmp_path: Path, setting: SellingConfiguration, expected: str, auction: bool
) -> None:
    scenario, storage = selling_scenario(tmp_path, setting)
    scenario.market.bid = Decimal(10)
    if auction:
        scenario.clock.current = scenario.clock.current.replace(hour=9, minute=16)
        original = scenario.market.quote

        def no_book(request, deadline, *, refresh=False):
            return replace(original(request, deadline, refresh=refresh), book=None)

        scenario.market.quote = no_book
    task = run_sell(scenario.application())
    assert task.status == TaskStatus.AWAITING_FILLS
    assert scenario.terminal.sent[0].limit_price == Decimal(expected)
    storage.close()


@pytest.mark.parametrize(
    "exchange,code,quantity,total,expected",
    [
        (Exchange.SZ, "000001", 50, 50, True),
        (Exchange.SZ, "000001", 50, 1400, False),
        (Exchange.SZ, "000001", 99, 1400, False),
        (Exchange.SZ, "000001", 100, 1400, True),
        (Exchange.SZ, "000001", 101, 1400, False),
        (Exchange.SZ, "000001", 1000000, 1000000, True),
        (Exchange.SZ, "000001", 1000001, 1000001, False),
        (Exchange.SZ, "300001", 300000, 300000, True),
        (Exchange.SZ, "300001", 300001, 300001, False),
        (Exchange.SH, "688001", 199, 1400, False),
        (Exchange.SH, "688001", 200, 1400, True),
        (Exchange.SH, "688001", 201, 1400, True),
        (Exchange.SH, "688001", 100000, 100000, True),
        (Exchange.SH, "688001", 100001, 100001, False),
        (Exchange.BJ, "920001", 99, 1400, False),
        (Exchange.BJ, "920001", 100, 1400, True),
        (Exchange.BJ, "920001", 101, 1400, True),
        (Exchange.BJ, "920001", 1000000, 1000000, True),
        (Exchange.BJ, "920001", 1000001, 1000001, False),
    ],
)
def test_sell_consumes_market_quantity_rules_without_splitting_or_pool_oddlot_exception(
    tmp_path: Path, exchange: Exchange, code: str, quantity: int, total: int, expected: bool
) -> None:
    scenario, storage = selling_scenario(tmp_path)
    security = Security(exchange, code, True)
    scenario.security = security
    with storage.transaction() as transaction:
        lot = replace(
            transaction.get_ledger().lots[0],
            security=security,
            quantity=quantity,
            principal=Decimal(quantity * 10),
            cost=Decimal(quantity * 10),
        )
        transaction.put_ledger(
            Ledger(Decimal(10000), (Holding("pool-1", security, quantity, lot.cost, lot.principal),), lots=(lot,))
        )
        transaction.commit()
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(security, total, quantity),)
    )
    task = run_sell(scenario.application())
    assert len(scenario.terminal.sent) == int(expected)
    assert task.status == (TaskStatus.AWAITING_FILLS if expected else TaskStatus.BLOCKED)
    if not expected:
        assert "零股" in task.sell_items[0].reason
    storage.close()


def test_other_pool_sell_reservation_is_deducted_from_account_sellable(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    from contracts.execution_rules import LotAllocation
    from contracts.portfolio import SellReservation

    with storage.transaction() as transaction:
        ledger = transaction.get_ledger()
        transaction.put_ledger(
            replace(
                ledger,
                sell_reservations=(
                    SellReservation(
                        "other-order",
                        "other-plan",
                        "pool-2",
                        scenario.security,
                        800,
                        (LotAllocation("lot-pool-2", 800),),
                    ),
                ),
            )
        )
        transaction.commit()
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 2300, 1000),)
    )
    task = run_sell(scenario.application())
    assert task.status == TaskStatus.AWAITING_FILLS
    assert scenario.terminal.sent[0].quantity == 200
    assert [item.remaining_quantity for item in storage.get_ledger().sell_reservations] == [800, 200]
    storage.close()


@pytest.mark.parametrize("stop", [False, True])
def test_unknown_sell_and_stop_keep_reservation_across_reopen_and_empty_history(tmp_path: Path, stop: bool) -> None:
    scenario, storage = selling_scenario(tmp_path)
    scenario.terminal.receipt_status = SendStatus.UNKNOWN
    if stop:
        scenario.send_gate.stop()
    app = scenario.application()
    task = run_sell(app)
    assert task.status == TaskStatus.REVIEW_REQUIRED
    assert len(scenario.terminal.sent) == int(not stop)
    assert app.get_ledger().sell_reservations[0].remaining_quantity == 900
    with pytest.raises(ContractViolation):
        app.sell_resume("invalid-resume", task.orders[0].order_id)
    storage.close()
    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    original_date = scenario.clock.now().date()
    scenario.clock.current += timedelta(days=1)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        history=HistoryCoverage(
            original_date,
            scenario.clock.now().date(),
            original_date,
            scenario.clock.now().date(),
            True,
            "完整历史空查询",
        ),
    )
    app = scenario.application()
    task = app.query("sell")
    assert task.status == TaskStatus.REVIEW_REQUIRED
    assert app.get_ledger().sell_reservations[0].remaining_quantity == 900
    run_sell(app, "another")
    assert len(scenario.terminal.sent) == int(not stop)
    reopened.close()


def test_new_account_shortfall_pauses_security_and_preserves_original_lots(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 1700, 1700),)
    )
    app = scenario.application()
    task = run_sell(app)
    assert task.status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    assert any(item.security == scenario.security and item.pool_id is None for item in app.get_ledger().pauses)
    assert app.get_ledger().lots[0].principal == Decimal(8910)
    storage.close()


@pytest.mark.parametrize("change", ["elapsed", "midnight", "rule_version"])
def test_slow_capability_or_rule_change_blocks_before_send(tmp_path: Path, change: str) -> None:
    scenario, storage = selling_scenario(tmp_path)
    if change != "rule_version":
        capabilities = scenario.terminal.capabilities

        def slow_capabilities():
            result = capabilities()
            if change == "elapsed":
                scenario.clock.current += timedelta(seconds=6)
                scenario.clock.seconds += 6
            elif change == "midnight":
                scenario.clock.current += timedelta(days=1)
            return result

        scenario.terminal.capabilities = slow_capabilities
    else:
        original = scenario.rules.evaluate_trade
        count = 0

        def reversion(request):
            nonlocal count
            count += 1
            result = original(request)
            return replace(result, rule_version="changed") if count > 3 else result

        scenario.rules.evaluate_trade = reversion
    task = run_sell(scenario.application())
    assert task.status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    assert storage.get_ledger().sell_reservations == ()
    storage.close()


def test_sell_cancel_echo_keeps_allocation_and_subsequent_fill_before_terminal_release(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    from contracts.terminal import SendEvidence

    scenario.terminal.cancel = lambda request, call=None: SendEvidence(SendStatus.ECHO, request.reference, "撤单回显")
    app = scenario.application()
    original = run_sell(app)
    task = app.cancel("sell", original.orders[0].order_id, "cancel-sell")
    assert task.orders[0].cancel_actions[0].state == "echo"
    assert storage.get_ledger().sell_reservations[0].remaining_quantity == 900
    publish_sell(scenario, 100, Decimal(1050), Decimal(1), cancelled=True)
    task = app.query("sell")
    assert task.orders[0].state == "cancelled_remaining"
    assert storage.get_ledger().sell_reservations == ()
    assert next(item for item in storage.get_ledger().holdings if item.pool_id == "pool-1").principal == Decimal(7920)
    storage.close()


@pytest.mark.parametrize("fault", ["missing_fee", "low_amount", "duplicate_conflict"])
def test_sell_fill_validation_rolls_back_principal_lots_and_reservation(tmp_path: Path, fault: str) -> None:
    scenario, storage = selling_scenario(tmp_path)
    app = scenario.application()
    run_sell(app)
    publish_sell(scenario, 200, Decimal(2100), Decimal(2))
    original = scenario.terminal.result
    fill = original.fills[0]
    if fault == "missing_fee":
        scenario.terminal.result = replace(original, fills=(replace(fill, fee=None),))
    elif fault == "low_amount":
        scenario.terminal.result = replace(
            original,
            orders=(replace(original.orders[0], filled_amount=Decimal(2099)),),
            fills=(replace(fill, amount=Decimal(2099)),),
        )
    else:
        scenario.terminal.result = replace(original, fills=(fill, replace(fill, fee=Decimal(3))))
    before = app.get_ledger()
    with pytest.raises(ContractViolation):
        app.query("sell")
    after = app.get_ledger()
    assert replace(after, pauses=before.pauses) == before
    task = app.get_progress("sell")
    assert task is not None and task.queries[-1].result is not None
    assert any(item.security is None for item in after.pauses)
    storage.close()


def test_sell_request_uses_one_deadline_across_lots_quotes_and_terminal(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    deadlines = []
    calendar, quote = scenario.market.calendar, scenario.market.quote
    query, submit = scenario.terminal.query, scenario.terminal.submit

    def calendar_with_budget(request, deadline, *, refresh=False):
        deadlines.append(deadline.expires_at)
        scenario.clock.seconds += 1
        return calendar(request, deadline, refresh=refresh)

    def quote_with_budget(request, deadline, *, refresh=False):
        deadlines.append(deadline.expires_at)
        return quote(request, deadline, refresh=refresh)

    def query_with_budget(order_date, *, call=None):
        if call is not None:
            deadlines.append(call.deadline)
        return query(order_date, call=call)

    def submit_with_budget(request, *, call=None):
        assert call is not None
        deadlines.append(call.deadline)
        return submit(request, call=call)

    scenario.market.calendar = calendar_with_budget
    scenario.market.quote = quote_with_budget
    scenario.terminal.query = query_with_budget
    scenario.terminal.submit = submit_with_budget
    task = run_sell(scenario.application())
    assert task.status == TaskStatus.AWAITING_FILLS
    assert len(deadlines) >= 7 and set(deadlines) == {105.0}
    storage.close()
