"""
迁入 #17/#38 已确认遗漏的交易断言，通过公开 Core、真实买卖核算和临时 SQLite 验证。
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from contracts.common import Deadline, Security, Side
from contracts.configuration import BuyingConfiguration
from contracts.core import OperationAction, OperationRequest, OrderState, TaskStatus
from contracts.errors import ContractViolation
from contracts.execution_rules import BuyPlan
from contracts.market import OpeningRequest, OpeningResult, QuoteRequest, QuoteResult
from contracts.market_rules import Board
from contracts.pools import Candidate
from contracts.portfolio import Holding, HoldingLot
from contracts.recovery import AccountQueryScope
from contracts.storage import CommitOutcome
from contracts.terminal import (
    AccountPosition,
    AccountSnapshot,
    FillEvidence,
    HistoryCoverage,
    OrderEvidence,
    OrderStatus,
    TerminalCall,
)
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import BuyingScenario, buying_scenario
from tests.core.test_external_reconciliation import external_fill, request_for
from tests.core.test_selling import publish_sell, selling_scenario


def _set_available_cash(scenario: BuyingScenario, cash: Decimal) -> None:
    account = scenario.terminal.account

    def funded_account(trading_date: date, *, call: TerminalCall | None = None) -> AccountSnapshot:
        return replace(account(trading_date, call=call), available_cash=cash)

    scenario.terminal.account = funded_account


def test_nonzero_transfer_fee_preserves_principal_budget_and_unreserved_account_cash(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    configuration = scenario.snapshot.configuration
    assert configuration is not None and configuration.buying is not None
    scenario.snapshot = replace(
        scenario.snapshot,
        configuration=replace(
            configuration,
            buying=replace(
                configuration.buying,
                commission_rate=Decimal("0.0003"),
                transfer_rate=Decimal("0.00001"),
            ),
        ),
    )
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        assert transaction.commit() == CommitOutcome.COMMITTED
    _set_available_cash(scenario, Decimal(30000))
    app = scenario.application()
    request = OperationRequest("transfer-fees", "pool-1")
    app.submit(request)
    task = app.run_next()
    assert task is not None and task.status == TaskStatus.AWAITING_FILLS
    assert len(task.orders) == 2
    for order in task.orders:
        assert isinstance(order.plan, BuyPlan)
        assert (order.plan.principal, order.plan.fee) == (Decimal(4000), Decimal("5.04"))
    ledger = app.get_ledger()
    assert sum(item.principal for item in ledger.reservations) == Decimal(8000)
    assert sum(item.fee for item in ledger.reservations) == Decimal("10.08")
    assert task.snapshot.budget - sum(item.principal for item in ledger.reservations) == Decimal(2000)
    assert ledger.cash == Decimal(30000)
    assert ledger.cash - sum(item.amount for item in ledger.reservations) == Decimal("21989.92")
    assert ledger.holdings == () and ledger.fills == ()
    storage.close()
    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    rebuilt = scenario.application()
    assert rebuilt.get_ledger() == ledger
    assert rebuilt.submit(request) == task and rebuilt.run_next() is None
    assert len(scenario.terminal.sent) == 2
    reopened.close()


def test_bad_quote_is_excluded_before_the_remaining_candidate_receives_fixed_allocation(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    quote = scenario.market.quote

    def unavailable_quote(request: QuoteRequest, deadline: Deadline, *, refresh: bool = False) -> QuoteResult:
        if request.security == scenario.security:
            raise TimeoutError("隔离行情：首只候选没有有效报价。")
        return quote(request, deadline, refresh=refresh)

    scenario.market.quote = unavailable_quote
    app = scenario.application()
    app.submit(OperationRequest("initial-bad-quote", "pool-1"))
    task = app.run_next()
    assert task is not None and task.status == TaskStatus.AWAITING_FILLS
    assert task.buy_items[0].plan is None and task.buy_items[0].reason
    assert [(item.security.code, item.quantity) for item in scenario.terminal.sent] == [("000002", 900)]
    assert isinstance(task.orders[0].plan, BuyPlan)
    assert task.orders[0].plan.allocation == Decimal(10000)
    assert app.get_ledger().reservations[0].principal == Decimal(9000)
    storage.close()


def test_unknown_order_blocks_the_same_security_in_another_pool_after_sqlite_reopen(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    with storage.transaction() as transaction:
        transaction.put_configuration(replace(scenario.snapshot, pool_id="pool-2", snapshot_id="snapshot-2"))
        assert transaction.commit() == CommitOutcome.COMMITTED
    scenario.terminal.raise_after_send = True
    app = scenario.application()
    app.submit(OperationRequest("unknown-first-pool", "pool-1"))
    task = app.run_next()
    assert task is not None and task.status == TaskStatus.REVIEW_REQUIRED
    assert task.orders[0].state == OrderState.UNKNOWN
    reservations = app.get_ledger().reservations
    assert len(reservations) == 1 and reservations[0].principal == Decimal(9000)
    assert any(item.security == scenario.security and item.pool_id is None for item in app.get_ledger().pauses)
    storage.close()
    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    rebuilt = scenario.application()
    assert rebuilt.get_progress("unknown-first-pool") == task
    scenario.candidates.batch = replace(scenario.candidates.batch, pool_id="pool-2", batch_id="batch-2")
    rebuilt.submit(OperationRequest("unknown-second-pool", "pool-2"))
    second = rebuilt.run_next()
    assert second is not None and second.status == TaskStatus.BLOCKED
    assert second.orders == () and second.buy_items[0].plan is None
    assert len(scenario.terminal.sent) == 1
    assert rebuilt.get_ledger().reservations == reservations and rebuilt.get_ledger().holdings == ()
    reopened.close()


def test_cancelled_cumulative_fill_without_details_preserves_the_entire_reservation(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    app = scenario.application()
    app.submit(OperationRequest("cancelled-missing-fill", "pool-1"))
    app.run_next()
    before = app.get_ledger()
    scenario.terminal.publish_fill()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(
            replace(
                scenario.terminal.result.orders[0],
                quantity=900,
                full_fill=False,
                status=OrderStatus.CANCELLED,
                cancelled_quantity=800,
            ),
        ),
        fills=(),
    )
    with pytest.raises(ContractViolation, match="累计成交与完整逐笔明细不一致"):
        app.query("cancelled-missing-fill")
    task = app.get_progress("cancelled-missing-fill")
    assert task is not None and task.orders[0].state == OrderState.ACCEPTED
    observed = task.queries[-1].result
    assert observed is not None and observed.fills == ()
    assert (observed.orders[0].filled_quantity, observed.orders[0].filled_amount) == (100, Decimal(1000))
    ledger = app.get_ledger()
    assert ledger.reservations == before.reservations
    assert ledger.reservations[0].principal == Decimal(9000)
    assert ledger.holdings == () and ledger.fills == () and ledger.cash == before.cash
    assert any(item.security == scenario.security for item in ledger.pauses)
    storage.close()
    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    rebuilt = scenario.application()
    assert rebuilt.get_progress("cancelled-missing-fill") == task
    assert rebuilt.get_ledger() == ledger and len(scenario.terminal.sent) == 1
    reopened.close()


def test_quantity_above_single_order_maximum_blocks_the_whole_plan_without_splitting(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    security: Security = replace(scenario.security, code="300001")
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=(Candidate(security, 0),))
    configuration = scenario.snapshot.configuration
    assert configuration is not None and configuration.buying is not None
    scenario.snapshot = replace(
        scenario.snapshot,
        budget=Decimal(4000000),
        configuration=replace(configuration, buying=replace(configuration.buying, budget_yuan=Decimal(4000000))),
    )
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        assert transaction.commit() == CommitOutcome.COMMITTED
    _set_available_cash(scenario, Decimal(5000000))
    app = scenario.application()
    app.submit(OperationRequest("over-single-order-limit", "pool-1"))
    task = app.run_next()
    assert task is not None and task.status == TaskStatus.BLOCKED
    assert task.orders == () and task.buy_items[0].plan is None
    assert "单笔上限" in task.buy_items[0].reason
    assert scenario.terminal.sent == [] and app.get_ledger().reservations == ()
    storage.close()


def test_active_sell_occupies_one_slot_until_final_fill_releases_it_for_a_new_security(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    configuration = scenario.snapshot.configuration
    assert configuration is not None
    scenario.snapshot = replace(
        scenario.snapshot,
        configuration=replace(
            configuration,
            buying=BuyingConfiguration(Decimal(10000), "slots", 1, Decimal(0), Decimal(5), Decimal(0), "隔离费率"),
        ),
    )
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        assert transaction.commit() == CommitOutcome.COMMITTED
    scenario.candidates.batch = replace(
        scenario.candidates.batch, candidates=(Candidate(replace(scenario.security, code="000002"), 0),)
    )
    app = scenario.application()
    app.submit(OperationRequest("active-slot-sell", "pool-1", OperationAction.SELL))
    sell = app.run_next()
    assert sell is not None and sell.status == TaskStatus.AWAITING_FILLS
    ledger = app.get_ledger()
    assert len({item.security for item in ledger.holdings if item.pool_id == "pool-1"}) == 1
    assert ledger.sell_reservations[0].remaining_quantity == 900
    app.submit(OperationRequest("buy-while-selling", "pool-1"))
    blocked = app.run_next()
    assert blocked is not None and blocked.status == TaskStatus.BLOCKED
    assert "槽位已占满" in blocked.buy_items[0].reason
    assert [(item.side, item.quantity) for item in scenario.terminal.sent] == [("sell", 900)]
    publish_sell(scenario, 900, Decimal(9450), Decimal(5))
    completed = app.query("active-slot-sell")
    assert completed.orders[0].state == OrderState.FILLED
    ledger = app.get_ledger()
    assert len({item.security for item in ledger.holdings if item.pool_id == "pool-1"}) == 0
    assert ledger.sell_reservations == ()
    assert next(item for item in ledger.holdings if item.pool_id == "pool-2").principal == Decimal(8910)
    storage.close()
    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    rebuilt = scenario.application()
    assert rebuilt.get_progress("active-slot-sell") == completed and rebuilt.get_ledger() == ledger
    rebuilt.submit(OperationRequest("buy-after-final-sell", "pool-1"))
    buy = rebuilt.run_next()
    assert buy is not None and buy.status == TaskStatus.AWAITING_FILLS
    assert [(item.side, item.security.code, item.quantity) for item in scenario.terminal.sent] == [
        ("sell", "000001", 900),
        ("buy", "000002", 900),
    ]
    reopened.close()


def test_different_opening_values_and_source_ties_use_only_slots_left_by_previous_day_holding(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    third = replace(scenario.security, code="000003")
    held = replace(scenario.security, code="000004")
    scenario.candidates.batch = replace(
        scenario.candidates.batch, candidates=(*scenario.candidates.batch.candidates, Candidate(third, 2))
    )
    configuration = scenario.snapshot.configuration
    assert configuration is not None and configuration.buying is not None
    scenario.snapshot = replace(
        scenario.snapshot,
        budget=Decimal(15000),
        configuration=replace(
            configuration,
            sort="open_rise_desc",
            buying=replace(configuration.buying, budget_yuan=Decimal(15000), allocation="slots", slots=3),
        ),
    )
    lot = HoldingLot(
        "previous-day",
        "previous-buy",
        "pool-1",
        held,
        "previous-fill",
        date(2026, 11, 13),
        400,
        Decimal(4000),
        Decimal(4005),
    )
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        transaction.put_ledger(
            replace(
                transaction.get_ledger(),
                holdings=(Holding("pool-1", held, 400, Decimal(4005), Decimal(4000)),),
                lots=(lot,),
            )
        )
        assert transaction.commit() == CommitOutcome.COMMITTED
    scenario.terminal.result = replace(scenario.terminal.result, positions=(AccountPosition(held, 400, 400),))
    opening = scenario.market.opening

    def ranked_opening(request: OpeningRequest, deadline: Deadline, *, refresh: bool = False) -> OpeningResult:
        value = opening(request, deadline, refresh=refresh)
        percent = Decimal(3) if request.security == third else Decimal(2)
        price = Decimal("10.3") if request.security == third else Decimal("10.2")
        return replace(value, opening=replace(value.opening, value=price), percent=percent)

    scenario.market.opening = ranked_opening
    app = scenario.application()
    app.submit(OperationRequest("rank-remaining-slots", "pool-1"))
    task = app.run_next()
    assert task is not None and task.status == TaskStatus.AWAITING_FILLS
    assert [(item.security.code, item.quantity) for item in scenario.terminal.sent] == [
        ("000003", 400),
        ("000001", 400),
    ]
    assert task.buy_items[1].plan is None and "槽位已占满" in task.buy_items[1].reason
    assert [(item.opening.percent, item.opening.version) for item in task.buy_items if item.opening] == [
        (Decimal(2), "opening-1"),
        (Decimal(2), "opening-1"),
        (Decimal(3), "opening-1"),
    ]
    ledger = app.get_ledger()
    assert ledger.lots == (lot,)
    assert len({item.security for item in (*ledger.holdings, *ledger.reservations) if item.pool_id == "pool-1"}) == 3
    assert sum(item.principal for item in ledger.reservations) == Decimal(8000)
    assert task.snapshot.budget - sum(item.principal for item in (*ledger.holdings, *ledger.reservations)) == Decimal(
        3000
    )
    storage.close()


@pytest.mark.parametrize("fault", ["missing_terminal_side", "duplicate_terminal_fill", "incomplete_history"])
def test_unproven_terminal_external_fills_fail_atomically_and_keep_the_original_evidence(
    tmp_path: Path, fault: str
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    day = scenario.clock.now().date()
    scenario.terminal.result = replace(scenario.terminal.result, history=HistoryCoverage(day, day, day, day, True))
    app = scenario.application()
    boundary = app.query_account(AccountQueryScope(scenario.security, Board.MAIN)).boundary
    assert boundary is not None and boundary.trusted
    app.submit(OperationRequest("external-system-buy", "pool-1"))
    bought = app.run_next()
    assert bought is not None and bought.status == TaskStatus.AWAITING_FILLS
    receipt = bought.orders[0].send_evidence
    assert receipt is not None and receipt.reference is not None
    system_fill = FillEvidence(
        receipt.reference, day, "system-buy", scenario.security, Side.BUY, 900, Decimal(8910), Decimal(5)
    )
    system_order = OrderEvidence(
        receipt.reference, scenario.security, Side.BUY, 900, Decimal(10), 900, Decimal(8910), True, OrderStatus.FILLED
    )
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(system_order,),
        fills=(system_fill,),
        positions=(AccountPosition(scenario.security, 900, 0),),
    )
    assert app.query("external-system-buy").status == TaskStatus.COMPLETED
    fill = external_fill(scenario, "unproven-external", 100)
    declared = request_for(scenario, "external-" + fault, (fill,))
    # 故意模拟终端缺失真实方向；人工声明仍是 BUY，不能替真实证据补值。
    real_fill = replace(fill, side=cast(Side, None)) if fault == "missing_terminal_side" else fill
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(system_fill, real_fill, real_fill) if fault == "duplicate_terminal_fill" else (system_fill, real_fill),
        positions=(AccountPosition(scenario.security, 1000, 100),),
        history=HistoryCoverage(day, day, day, day, fault != "incomplete_history"),
    )
    before = app.get_ledger()
    recovery_before = app.get_recovery()
    audit = app.reconcile_external(declared)
    assert audit.status == "failed" and app.reconcile_external(declared) == audit
    ledger = app.get_ledger()
    assert replace(ledger, pauses=before.pauses) == before
    assert (ledger.holdings[0].quantity, ledger.holdings[0].principal) == (900, Decimal(8910))
    assert any(item.security == scenario.security for item in ledger.pauses)
    recovery = app.get_recovery()
    assert recovery.boundary == recovery_before.boundary
    assert recovery.system_fills == recovery_before.system_fills
    assert recovery.external_fills == ()
    quantity = recovery.quantities[0]
    assert (quantity.observed_quantity, quantity.expected_quantity, quantity.external_quantity) == (1000, 900, 0)
    assert recovery.unresolved_stocks == (scenario.security,)
    assert audit.observation is not None and audit.observation.result is not None
    assert audit.observation.result.fills == scenario.terminal.result.fills
    assert audit.observation.result.history == scenario.terminal.result.history
    storage.close()
    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    rebuilt = scenario.application()
    assert rebuilt.get_ledger() == ledger and rebuilt.get_recovery() == recovery
    assert rebuilt.reconcile_external(declared) == audit
    assert len(scenario.terminal.sent) == 1
    reopened.close()
