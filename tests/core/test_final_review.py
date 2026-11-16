"""
最终审查通过公共核心、持久存储与隔离账户证据验证交易门禁。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.common import Exchange, Side
from contracts.core import OperationRequest
from contracts.lifecycle import ExecutionMode
from contracts.market import CalendarDay, CalendarDayStatus, CalendarRequest, CalendarResult, ResultStatus
from contracts.market_rules import Board
from contracts.recovery import AccountQueryScope, ResumeRequest
from contracts.storage import CommitOutcome
from contracts.terminal import (
    AccountPosition,
    EvidenceKind,
    ExternalOrderReference,
    FillEvidence,
    HistoryCoverage,
    OrderEvidence,
    OrderStatus,
)
from core.application import Application
from core.workflow import Workflow
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import buying_scenario


def test_typed_calendar_conflict_survives_normal_refresh_and_core_reopen(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    day = scenario.clock.now().date()
    conflict = CalendarDay(day, None, reason="替代实现确认两个来源日期矛盾", status=CalendarDayStatus.CONFLICT)
    result = CalendarResult(CalendarRequest(Exchange.SZ, day, day), (conflict,), ResultStatus.UNAVAILABLE)
    storage.put_calendar_cache(result)
    storage.put_calendar_cache(replace(result, days=(CalendarDay(day, True),), status=ResultStatus.AVAILABLE))
    storage.close()
    storage = SQLiteStorage.open(tmp_path / "data")
    scenario.storage = storage
    try:
        workflow = Workflow(
            storage,
            scenario.clock,
            scenario.candidates,
            scenario.screening,
            scenario.market,
            scenario.rules,
            scenario.buying,
            scenario.portfolio,
            scenario.terminal,
            scenario.acceptance,
            rule_inputs=scenario.rule_inputs,
            mode=ExecutionMode.SIMULATION,
            send_gate=scenario.send_gate,
        )
        core = Application(storage, scenario.clock, workflow, market_cache=storage)
        core.prepare_recovery()
        assert any(pause.scope == "calendar" for pause in core.schedule_view().state.pauses)
        assert storage.read_market_cache().calendar_days == (conflict,)
    finally:
        storage.close()


@pytest.mark.parametrize("kind", ["unknown_order", "old_order", "fill", "missing_orders", "missing_fills"])
def test_external_evidence_and_incomplete_account_never_admit_buy(tmp_path: Path, kind: str) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    day = scenario.clock.now().date()
    original = day - timedelta(days=1) if kind == "old_order" else day
    reference = ExternalOrderReference(scenario.terminal.account_id, original, "external")
    order = OrderEvidence(reference, scenario.security, Side.BUY, 100, Decimal(10), 0, Decimal(0), False)
    fill = FillEvidence(reference, day, "external-fill", scenario.security, Side.BUY, 100, Decimal(1000), Decimal(5))
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(order,) if kind.endswith("order") else (),
        fills=(fill,) if kind == "fill" else (),
    )
    query = scenario.terminal.query

    def incomplete(order_date, *, call=None):
        result = query(order_date, call=call)
        missing = EvidenceKind.ORDERS if kind == "missing_orders" else EvidenceKind.FILLS
        return (
            replace(
                result,
                coverage=tuple(
                    replace(item, complete=False) if item.kind == missing else item for item in result.coverage
                ),
            )
            if kind.startswith("missing")
            else result
        )

    scenario.terminal.query = incomplete
    core = scenario.application()
    core.submit(OperationRequest(kind, "pool-1"))
    core.run_next()
    assert scenario.terminal.sent == []
    assert core.get_ledger().pauses
    assert core.get_recovery().observations
    storage.close()


def test_external_pending_order_prevents_resume_even_after_complete_history_query(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    day = scenario.clock.now().date()
    scenario.terminal.result = replace(scenario.terminal.result, history=HistoryCoverage(day, day, day, day, True))
    core.query_account(AccountQueryScope(scenario.security, Board.MAIN))
    reference = ExternalOrderReference(scenario.terminal.account_id, day, "external")
    order = OrderEvidence(
        reference, scenario.security, Side.BUY, 100, Decimal(10), 0, Decimal(0), False, OrderStatus.ACCEPTED
    )
    scenario.terminal.result = replace(scenario.terminal.result, orders=(order,))
    core.query_account(AccountQueryScope(scenario.security, Board.MAIN))
    assert core.resume(ResumeRequest("pending-resume", "account")).status == "failed"
    scenario.clock.current += timedelta(days=1)
    scenario.clock.seconds += 86400
    requests = []
    query = scenario.terminal.query

    def capture(order_date, *, call=None):
        requests.append(order_date)
        return query(order_date, call=call)

    scenario.terminal.query = capture
    scenario.terminal.result = replace(scenario.terminal.result, orders=(), history=None)
    core.query_account(AccountQueryScope(scenario.security, Board.MAIN))
    assert requests[-1].history_start == day
    assert scenario.security in core.get_recovery().unresolved_stocks
    assert any(
        order in observation.result.orders for observation in core.get_recovery().observations if observation.result
    )
    storage.close()


def test_other_pool_can_buy_same_stock_when_account_exactly_matches_owned_fills(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    core = scenario.application()
    core.submit(OperationRequest("first-pool", "pool-1"))
    core.run_next()
    sent = scenario.terminal.sent[0]
    reference = ExternalOrderReference(scenario.terminal.account_id, sent.order_date, "00001")
    fill = FillEvidence(
        reference, sent.order_date, "owned-fill", scenario.security, Side.BUY, 900, Decimal(9000), Decimal(5)
    )
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(
            OrderEvidence(
                reference, scenario.security, Side.BUY, 900, Decimal(10), 900, Decimal(9000), True, OrderStatus.FILLED
            ),
        ),
        fills=(fill,),
        positions=(AccountPosition(scenario.security, 900, 0),),
    )
    core.reconcile("first-pool")
    assert core.get_ledger().holdings[0].quantity == 900
    assert not core.get_ledger().pauses
    second = replace(scenario.snapshot, pool_id="pool-2", snapshot_id="snapshot-2")
    with storage.transaction() as transaction:
        transaction.put_configuration(second)
        assert transaction.commit() == CommitOutcome.COMMITTED
    scenario.candidates.batch = replace(scenario.candidates.batch, pool_id="pool-2", batch_id="batch-2")
    core.submit(OperationRequest("second-pool", "pool-2"))
    core.run_next()
    assert len(scenario.terminal.sent) == 2
    assert core.get_ledger().reservations[0].pool_id == "pool-2"
    storage.close()


def test_new_database_external_pending_order_blocks_and_survives_empty_query_reopen(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    reference = ExternalOrderReference(scenario.terminal.account_id, scenario.clock.now().date(), "external-00001")
    evidence = OrderEvidence(
        reference, scenario.security, Side.BUY, 100, Decimal(10), 0, Decimal(0), False, OrderStatus.ACCEPTED
    )
    scenario.terminal.result = replace(scenario.terminal.result, orders=(evidence,))
    core = scenario.application()
    core.submit(OperationRequest("external-pending", "pool-1"))
    core.run_next()
    assert scenario.terminal.sent == []
    assert scenario.security in core.get_recovery().unresolved_stocks
    assert any(evidence in item.result.orders for item in core.get_recovery().observations if item.result)
    storage.close()
    storage = SQLiteStorage.open(tmp_path / "data")
    scenario.storage = storage
    try:
        scenario.terminal.result = replace(scenario.terminal.result, orders=())
        core = scenario.application()
        core.submit(OperationRequest("empty-after-reopen", "pool-1"))
        core.run_next()
        assert scenario.terminal.sent == []
        assert scenario.security in core.get_recovery().unresolved_stocks
        assert any(evidence in item.result.orders for item in core.get_recovery().observations if item.result)
    finally:
        storage.close()


@pytest.mark.parametrize("conflict", ["security", "side", "quantity", "limit_price"])
def test_system_reference_cannot_hide_conflicting_order_identity_after_reopen(tmp_path: Path, conflict: str) -> None:
    scenario, storage = buying_scenario(tmp_path)
    first = scenario.candidates.batch.candidates[0]
    second = scenario.candidates.batch.candidates[1]
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=(first,))
    core = scenario.application()
    core.submit(OperationRequest("original", "pool-1"))
    core.run_next()
    sent = scenario.terminal.sent[0]
    reference = ExternalOrderReference(scenario.terminal.account_id, sent.order_date, "00001")
    rejected = OrderEvidence(
        reference, first.security, Side.BUY, sent.quantity, sent.limit_price, 0, Decimal(0), False, OrderStatus.REJECTED
    )
    scenario.terminal.result = replace(scenario.terminal.result, orders=(rejected,))
    core.reconcile("original")
    if conflict == "security":
        conflicting = replace(rejected, security=second.security, status=OrderStatus.ACCEPTED)
        candidate = second
    elif conflict == "side":
        conflicting = replace(rejected, side=Side.SELL, status=OrderStatus.ACCEPTED)
        candidate = first
    elif conflict == "quantity":
        conflicting = replace(rejected, quantity=sent.quantity + 100, status=OrderStatus.ACCEPTED)
        candidate = first
    else:
        conflicting = replace(rejected, limit_price=sent.limit_price + 1, status=OrderStatus.ACCEPTED)
        candidate = first
    scenario.terminal.result = replace(scenario.terminal.result, orders=(conflicting,))
    with storage.transaction() as transaction:
        transaction.put_configuration(replace(scenario.snapshot, pool_id="pool-2", snapshot_id="snapshot-2"))
        assert transaction.commit() == CommitOutcome.COMMITTED
    scenario.candidates.batch = replace(
        scenario.candidates.batch, pool_id="pool-2", batch_id="batch-2", candidates=(candidate,)
    )
    core.submit(OperationRequest("conflicting", "pool-2"))
    core.run_next()
    assert len(scenario.terminal.sent) == 1
    assert candidate.security in core.get_recovery().unresolved_stocks
    assert first.security in core.get_recovery().unresolved_stocks
    storage.close()
    scenario.storage = SQLiteStorage.open(tmp_path / "data")
    try:
        scenario.terminal.result = replace(scenario.terminal.result, orders=())
        core = scenario.application()
        core.submit(OperationRequest("reopened-conflict", "pool-2"))
        core.run_next()
        assert len(scenario.terminal.sent) == 1
        assert candidate.security in core.get_recovery().unresolved_stocks
        assert any(conflicting in item.result.orders for item in core.get_recovery().observations if item.result)
    finally:
        scenario.storage.close()


@pytest.mark.parametrize("missing_history", [False, True])
def test_system_accepted_query_keeps_internal_ownership_and_allows_proven_resume(
    tmp_path: Path, missing_history: bool
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    day = scenario.clock.now().date()
    scenario.terminal.result = replace(scenario.terminal.result, history=HistoryCoverage(day, day, day, day, True))
    core = scenario.application()
    scope = AccountQueryScope(scenario.security, Board.MAIN)
    core.query_account(scope)
    core.submit(OperationRequest("system-buy", "pool-1"))
    core.run_next()
    sent = scenario.terminal.sent[0]
    reference = ExternalOrderReference(scenario.terminal.account_id, day, "00001")
    accepted = OrderEvidence(
        reference,
        scenario.security,
        Side.BUY,
        sent.quantity,
        sent.limit_price,
        0,
        Decimal(0),
        False,
        OrderStatus.ACCEPTED,
    )
    scenario.terminal.result = replace(scenario.terminal.result, orders=(accepted,))
    core.query_account(scope)
    assert scenario.security not in core.get_recovery().unresolved_stocks
    if missing_history:
        scenario.clock.current += timedelta(days=1)
        scenario.clock.seconds += 86400
        scenario.terminal.result = replace(scenario.terminal.result, orders=(), history=None)
        core.query_account(scope)
        progress = core.reconcile("system-buy")
        assert progress.orders[0].state == "accepted"
        assert progress.orders[0].status == "review_required"
        assert core.get_ledger().reservations
        assert core.resume(ResumeRequest("missing-history", "stock:000001")).status == "failed"
    else:
        fill = FillEvidence(
            reference,
            day,
            "system-fill",
            scenario.security,
            Side.BUY,
            sent.quantity,
            sent.limit_price * sent.quantity,
            Decimal(5),
        )
        scenario.terminal.result = replace(
            scenario.terminal.result,
            orders=(
                replace(
                    accepted,
                    filled_quantity=sent.quantity,
                    filled_amount=fill.amount,
                    full_fill=True,
                    status=OrderStatus.FILLED,
                ),
            ),
            fills=(fill,),
            positions=(AccountPosition(scenario.security, sent.quantity, 0),),
        )
        core.reconcile("system-buy")
        assert core.resume(ResumeRequest("proven-resume", "stock:000001")).status == "passed"
        assert not core.get_ledger().pauses
    assert len(scenario.terminal.sent) == 1
    storage.close()


@pytest.mark.parametrize("conflict", ["terminal", "filled_quantity", "filled_amount", "same_query"])
def test_system_order_observation_conflict_survives_later_evidence_and_reopen(tmp_path: Path, conflict: str) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    day = scenario.clock.now().date()
    scenario.terminal.result = replace(scenario.terminal.result, history=HistoryCoverage(day, day, day, day, True))
    core = scenario.application()
    scope = AccountQueryScope(scenario.security, Board.MAIN)
    core.query_account(scope)
    core.submit(OperationRequest("observed-order", "pool-1"))
    core.run_next()
    sent = scenario.terminal.sent[0]
    reference = ExternalOrderReference(scenario.terminal.account_id, day, "00001")
    rejected = OrderEvidence(
        reference,
        scenario.security,
        Side.BUY,
        sent.quantity,
        sent.limit_price,
        0,
        Decimal(0),
        False,
        OrderStatus.REJECTED,
    )
    if conflict == "terminal":
        earlier = replace(rejected, status=OrderStatus.CANCELLED, cancelled_quantity=sent.quantity)
        later = rejected
    elif conflict == "same_query":
        earlier = replace(rejected, status=OrderStatus.ACCEPTED)
        later = replace(earlier, status=OrderStatus.PARTIALLY_FILLED, filled_quantity=100, filled_amount=Decimal(1000))
    else:
        earlier = replace(
            rejected,
            status=OrderStatus.PARTIALLY_FILLED,
            filled_quantity=200 if conflict == "filled_quantity" else 100,
            filled_amount=Decimal(1000),
        )
        later = replace(
            earlier, filled_quantity=100, filled_amount=Decimal(900 if conflict == "filled_amount" else 1000)
        )
    queries = ((earlier, later),) if conflict == "same_query" else ((earlier,), (later,))
    for orders in queries:
        scenario.terminal.result = replace(scenario.terminal.result, orders=orders)
        core.query_account(scope)
    progress = core.get_progress("observed-order")
    assert progress is not None and progress.orders[0].order_evidence is None
    assert scenario.security in core.get_recovery().unresolved_stocks
    scenario.terminal.result = replace(scenario.terminal.result, orders=(rejected,))
    core.reconcile("observed-order")
    scenario.terminal.result = replace(scenario.terminal.result, orders=())
    core.query_account(scope)
    storage.close()
    scenario.storage = SQLiteStorage.open(tmp_path / "data")
    try:
        core = scenario.application()
        scenario.terminal.result = replace(scenario.terminal.result, orders=(rejected,))
        core.query_account(scope)
        assert core.resume(ResumeRequest("observed-conflict-resume", "stock:000001")).status == "failed"
        assert scenario.security in core.get_recovery().unresolved_stocks
        assert all(
            any(evidence in item.result.orders for item in core.get_recovery().observations if item.result)
            for evidence in (earlier, later)
        )
        with scenario.storage.transaction() as transaction:
            transaction.put_configuration(replace(scenario.snapshot, pool_id="pool-2", snapshot_id="snapshot-2"))
            assert transaction.commit() == CommitOutcome.COMMITTED
        scenario.candidates.batch = replace(scenario.candidates.batch, pool_id="pool-2", batch_id="batch-2")
        core.submit(OperationRequest("after-observed-conflict", "pool-2"))
        core.run_next()
        assert len(scenario.terminal.sent) == 1
    finally:
        scenario.storage.close()
