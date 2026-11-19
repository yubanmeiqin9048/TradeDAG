"""
通过公开核心与 SQLite 重开验证显式恢复，不访问真实账户。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.core import CancelAction, OperationRequest, OrderState, TaskStatus
from contracts.errors import RequestConflict, StorageUnavailable
from contracts.recovery import ManualReconciliation, ReconciledFill
from contracts.storage import CommitOutcome
from contracts.terminal import AccountPosition, CancelRequest, HistoryCoverage, OrderStatus, SendStatus
from core.application import Application
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import BuyingScenario, buying_scenario
from tests.fakes.sqlite import CommitFaults


def cross_day_unknown_manual(
    tmp_path: Path,
) -> tuple[BuyingScenario, SQLiteStorage, Application, ManualReconciliation]:
    """
    构造昨日未知原单与当日完整四类查询，人工申报 200 股撤单余量。
    """
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    scenario.terminal.receipt_status = SendStatus.UNKNOWN
    app = scenario.application()
    app.submit(OperationRequest("manual-cross-day", "pool-1"))
    task = app.run_next()
    assert task is not None
    order = task.orders[0]
    assert order.state == OrderState.UNKNOWN and order.send_evidence is not None
    reference = order.send_evidence.reference
    assert reference is not None
    original_date = reference.order_date
    scenario.clock.current += timedelta(days=1)
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 200, 0),)
    )
    request = ManualReconciliation(
        "manual-cross-day",
        order.order_id,
        reference.contract_number,
        original_date,
        "cancelled",
        200,
        Decimal(1980),
        Decimal(2),
        "pool-1",
        200,
        "隔离跨日人工核对",
        (ReconciledFill("real-1", original_date, 200, Decimal(1980), Decimal(2)),),
    )
    return scenario, storage, app, request


@pytest.mark.parametrize(
    "history_state",
    [
        "missing",
        "unsupported",
        "unknown",
        "incomplete",
        "requested",
        "requested_end",
        "covered_start",
        "covered_end",
    ],
)
def test_cross_day_manual_without_complete_history_keeps_order_and_reservation(
    tmp_path: Path, history_state: str
) -> None:
    scenario, storage, app, request = cross_day_unknown_manual(tmp_path)
    original_date = request.trading_date
    today = scenario.clock.now().date()
    history = {
        "missing": None,
        "unsupported": HistoryCoverage(original_date, today, None, None, False, "终端不支持历史"),
        "unknown": HistoryCoverage(original_date, today, None, None, True, "历史覆盖未知"),
        "incomplete": HistoryCoverage(original_date, today, original_date, today, False, "历史不完整"),
        "requested": HistoryCoverage(today, today, original_date, today, True, "实际请求未覆盖原委托日"),
        "requested_end": HistoryCoverage(original_date, original_date, original_date, today, True, "实际请求未到今日"),
        "covered_start": HistoryCoverage(original_date, today, today, today, True, "实际覆盖未到原委托日"),
        "covered_end": HistoryCoverage(original_date, today, original_date, original_date, True, "实际覆盖未到今日"),
    }[history_state]
    scenario.terminal.result = replace(scenario.terminal.result, history=history)
    before = app.get_ledger()
    audit = app.reconcile_manual(request)
    assert audit.status == "failed"
    ledger = app.get_ledger()
    assert ledger.reservations == before.reservations and ledger.reservations
    assert ledger.holdings == before.holdings and ledger.fills == before.fills
    assert any(item.security == scenario.security for item in ledger.pauses)
    saved = app.get_progress("manual-cross-day")
    assert saved is not None
    assert saved.orders[0].state == OrderState.UNKNOWN
    assert saved.orders[0].status == TaskStatus.REVIEW_REQUIRED
    assert saved.orders[0].order_evidence is None
    assert app.get_recovery().unresolved_stocks == (scenario.security,)
    assert app.reconcile_manual(request) == audit
    storage.close()


def test_cross_day_manual_with_complete_history_accounts_fill_and_releases(tmp_path: Path) -> None:
    scenario, storage, app, request = cross_day_unknown_manual(tmp_path)
    original_date = request.trading_date
    today = scenario.clock.now().date()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        history=HistoryCoverage(original_date, today, original_date, today, True, "隔离完整历史"),
    )
    audit = app.reconcile_manual(request)
    assert audit.status == "passed"
    assert app.reconcile_manual(request) == audit
    ledger = app.get_ledger()
    assert ledger.reservations == () and ledger.fills[0].quantity == 200
    assert ledger.holdings[0].quantity == 200 and ledger.holdings[0].principal == Decimal(1980)
    saved = app.get_progress("manual-cross-day")
    assert saved is not None
    assert saved.orders[0].state == OrderState.CANCELLED_REMAINING
    assert saved.orders[0].order_evidence is not None
    storage.close()


def test_explicit_recovery_interrupts_queued_and_preserves_unknown_across_empty_history(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    scenario.terminal.receipt_status = SendStatus.UNKNOWN
    app = scenario.application()
    app.submit(OperationRequest("unknown", "pool-1"))
    task = app.run_next()
    assert task is not None
    app.submit(OperationRequest("queued", "pool-1"))
    before = app.get_ledger()
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    scenario.storage = reopened
    rebuilt = scenario.application()
    queued = rebuilt.get_progress("queued")
    assert queued is not None and queued.status == "queued"
    state = rebuilt.prepare_recovery()
    assert not state.authorization.buy.enabled and not state.authorization.sell.enabled
    queued = rebuilt.get_progress("queued")
    assert queued is not None and queued.status == "blocked"
    assert rebuilt.run_next() is None
    assert rebuilt.get_ledger().reservations == before.reservations
    original_date = scenario.clock.now().date()
    scenario.clock.current += timedelta(days=1)
    today = scenario.clock.now().date()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        history=HistoryCoverage(original_date, today, original_date, today, True),
    )
    updated = rebuilt.query("unknown")
    assert updated.orders[0].state == "unknown"
    assert updated.orders[0].send_evidence == task.orders[0].send_evidence
    assert updated.context == task.context and updated.snapshot == task.snapshot
    assert rebuilt.get_ledger().reservations == before.reservations
    assert len(scenario.terminal.sent) == 1
    assert rebuilt.submit(OperationRequest("unknown", "pool-1")) == updated
    assert rebuilt.run_next() is None
    with reopened.transaction() as transaction:
        assert not transaction.get_configuration("pool-1").trading_enabled
        assert transaction.commit() == CommitOutcome.COMMITTED
    reopened.close()


def test_manual_partial_cancel_accounts_real_fill_once_and_persists_failed_audit(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    scenario.terminal.receipt_status = SendStatus.UNKNOWN
    app = scenario.application()
    app.submit(OperationRequest("manual", "pool-1"))
    task = app.run_next()
    assert task is not None
    order = task.orders[0]
    assert order.send_evidence is not None and order.send_evidence.reference is not None
    reference = order.send_evidence.reference
    request = ManualReconciliation(
        "manual-1",
        order.order_id,
        reference.contract_number,
        reference.order_date,
        "cancelled",
        200,
        Decimal(1980),
        Decimal(2),
        "pool-1",
        200,
        "隔离券商逐笔证据",
        (ReconciledFill("real-1", reference.order_date, 200, Decimal(1980), Decimal(2)),),
    )
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 200, 0),)
    )
    audit = app.reconcile_manual(request)
    assert audit.status == "passed"
    assert app.reconcile_manual(request) == audit
    ledger = app.get_ledger()
    assert ledger.holdings[0].quantity == 200 and ledger.holdings[0].principal == Decimal(1980)
    assert ledger.reservations == () and ledger.fills[0].fee == Decimal(2)
    assert ledger.pauses
    reconciled = app.get_progress("manual")
    assert reconciled is not None and reconciled.orders[0].state == "cancelled_remaining"
    bad = replace(request, request_id="bad-fee", filled_fee_yuan=Decimal(3))
    failure = app.reconcile_manual(bad)
    assert failure.status == "failed" and app.reconcile_manual(bad) == failure
    assert app.get_ledger().holdings == ledger.holdings and app.get_ledger().fills == ledger.fills
    with pytest.raises(RequestConflict):
        app.reconcile_manual(replace(bad, filled_fee_yuan=Decimal(2)))
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_recovery().audits == (audit, failure)
    assert reopened.get_ledger().fills == ledger.fills
    reopened.close()


@pytest.mark.parametrize("state", [OrderState.ACCEPTED, OrderState.PARTIAL])
@pytest.mark.parametrize("cancel_pending", [False, True])
def test_restart_empty_complete_history_keeps_accepted_partial_and_cancel_facts(
    tmp_path: Path,
    state: OrderState,
    cancel_pending: bool,
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    app = scenario.application()
    app.submit(OperationRequest("retained", "pool-1"))
    task = app.run_next()
    assert task is not None
    if state == OrderState.PARTIAL:
        scenario.terminal.publish_fill()
        scenario.terminal.result = replace(
            scenario.terminal.result,
            orders=(
                replace(
                    scenario.terminal.result.orders[0],
                    quantity=900,
                    full_fill=False,
                    status=OrderStatus.PARTIALLY_FILLED,
                ),
            ),
            positions=(AccountPosition(scenario.security, 100, 0),),
        )
        task = app.query("retained")
    if cancel_pending:
        order = task.orders[0]
        assert order.send_evidence is not None and order.send_evidence.reference is not None
        action = CancelAction(
            CancelRequest(
                "pending-cancel",
                order.send_evidence.reference,
                scenario.security,
                order.side,
                order.plan.quantity,
                order.plan.limit_price,
            ),
            scenario.clock.now(),
        )
        task = replace(task, orders=(replace(order, cancel_actions=(action,)),))
        with storage.transaction() as transaction:
            transaction.put_task(task)
            assert transaction.commit() == CommitOutcome.COMMITTED
    before = app.get_ledger()
    original_date = task.context.trading_date
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    scenario.storage = reopened
    rebuilt = scenario.application()
    rebuilt.prepare_recovery()
    scenario.clock.current += timedelta(days=1)
    today = scenario.clock.now().date()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(),
        fills=(),
        history=HistoryCoverage(original_date, today, original_date, today, True),
    )
    current = rebuilt.query("retained")
    assert current.orders[0].state == state
    assert current.orders[0].order_evidence == task.orders[0].order_evidence
    assert current.orders[0].send_evidence == task.orders[0].send_evidence
    assert current.orders[0].cancel_actions == task.orders[0].cancel_actions
    assert current.context == task.context and current.snapshot == task.snapshot
    assert rebuilt.get_ledger().reservations == before.reservations
    assert rebuilt.get_ledger().fills == before.fills and rebuilt.get_ledger().lots == before.lots
    assert len(scenario.terminal.sent) == 1 and rebuilt.run_next() is None
    reopened.close()


def test_restart_clears_only_proven_not_sent_preparation(tmp_path: Path) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage = buying_scenario(tmp_path)
        scenario.candidates.batch = replace(
            scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1]
        )
        app = scenario.application()
        app.submit(OperationRequest("prepared", "pool-1"))
        faults.fail_commit_after(1, CommitOutcome.FAILED)
        with pytest.raises(StorageUnavailable):
            app.run_next()
        task = app.get_progress("prepared")
        assert task is not None and task.status == TaskStatus.PREPARED
        assert app.get_ledger().reservations
        assert not scenario.terminal.sent
        storage.close()
        reopened = SQLiteStorage.open(tmp_path / "data")
        scenario.storage = reopened
        rebuilt = scenario.application()
        rebuilt.prepare_recovery()
        assert rebuilt.get_ledger().reservations == ()
        current = rebuilt.get_progress("prepared")
        assert current is not None and current.status == TaskStatus.BLOCKED
        assert not scenario.terminal.sent and rebuilt.run_next() is None
        reopened.close()


@pytest.mark.parametrize(
    "fault", ["known_fee", "known_quantity", "known_reference", "pool", "terminal_state", "account_quantity"]
)
def test_manual_cannot_overwrite_known_or_current_terminal_facts(tmp_path: Path, fault: str) -> None:
    scenario, storage = buying_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    app = scenario.application()
    app.submit(OperationRequest("known", "pool-1"))
    app.run_next()
    scenario.terminal.publish_fill()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(
            replace(
                scenario.terminal.result.orders[0], quantity=900, full_fill=False, status=OrderStatus.PARTIALLY_FILLED
            ),
        ),
        positions=(AccountPosition(scenario.security, 100, 0),),
    )
    task = app.query("known")
    order = task.orders[0]
    assert order.send_evidence is not None and order.send_evidence.reference is not None
    reference = order.send_evidence.reference
    request = ManualReconciliation(
        "conflict",
        order.order_id,
        reference.contract_number,
        reference.order_date,
        "cancelled",
        100,
        Decimal(1000),
        Decimal(2),
        "pool-1",
        100,
        "隔离人工核对",
        (ReconciledFill("fill-1", reference.order_date, 100, Decimal(1000), Decimal(2)),),
    )
    if fault == "known_fee":
        request = replace(request, filled_fee_yuan=Decimal(3), fills=(replace(request.fills[0], fee_yuan=Decimal(3)),))
    elif fault == "known_quantity":
        request = replace(
            request, filled_quantity=0, filled_amount_yuan=Decimal(0), filled_fee_yuan=Decimal(0), fills=()
        )
    elif fault == "known_reference":
        request = replace(request, contract_no="000010")
    elif fault == "pool":
        request = replace(request, pool_quantity=101)
    elif fault == "account_quantity":
        scenario.terminal.result = replace(scenario.terminal.result, positions=())
    if fault != "terminal_state":
        scenario.terminal.result = replace(scenario.terminal.result, orders=())
    before = app.get_ledger()
    assert app.reconcile_manual(request).status == "failed"
    after = app.get_ledger()
    assert after.holdings == before.holdings and after.lots == before.lots and after.fills == before.fills
    assert after.reservations == before.reservations
    saved = app.get_progress("known")
    assert saved is not None and saved.orders == task.orders
    storage.close()


def test_lost_reference_is_manually_bound_without_rewriting_original_receipt_and_queries_deduplicate(
    tmp_path: Path,
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    scenario.terminal.raise_after_send = True
    app = scenario.application()
    app.submit(OperationRequest("lost", "pool-1"))
    task = app.run_next()
    assert task is not None and task.orders[0].send_evidence is not None
    assert task.orders[0].send_evidence.reference is None
    day = task.context.trading_date
    request = ManualReconciliation(
        "bind",
        task.orders[0].order_id,
        "0000123",
        day,
        "cancelled",
        200,
        Decimal(1980),
        Decimal(2),
        "pool-1",
        200,
        "隔离原合同核验",
        (ReconciledFill("real-1", day, 200, Decimal(1980), Decimal(2)),),
    )
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 200, 0),)
    )
    assert app.reconcile_manual(request).status == "passed"
    bound = app.get_progress("lost")
    assert bound is not None and bound.orders[0].reconciled_reference is not None
    assert bound.orders[0].send_evidence == task.orders[0].send_evidence
    fill = app.get_ledger().fills[0]
    scenario.terminal.result = replace(
        scenario.terminal.result, orders=(bound.orders[0].order_evidence,), fills=(fill,)
    )
    app.query("lost")
    assert len(app.get_ledger().fills) == len(app.get_ledger().lots) == 1
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    saved = reopened.get_task("lost")
    assert saved is not None and saved.orders[0].reconciled_reference == fill.reference
    reopened.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
def test_manual_commit_gaps_preserve_original_or_committed_facts_with_audit(
    tmp_path: Path, outcome: CommitOutcome, persist: bool
) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage = buying_scenario(tmp_path)
        capabilities = scenario.terminal.capabilities
        scenario.terminal.capabilities = lambda: replace(
            capabilities(),
            features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
        )
        scenario.candidates.batch = replace(
            scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1]
        )
        app = scenario.application()
        app.submit(OperationRequest("commit", "pool-1"))
        task = app.run_next()
        assert task is not None
        order = task.orders[0]
        assert order.send_evidence is not None and order.send_evidence.reference is not None
        reference = order.send_evidence.reference
        scenario.terminal.result = replace(
            scenario.terminal.result, positions=(AccountPosition(scenario.security, 200, 0),)
        )
        request = ManualReconciliation(
            "commit-manual",
            order.order_id,
            reference.contract_number,
            reference.order_date,
            "cancelled",
            200,
            Decimal(1980),
            Decimal(2),
            "pool-1",
            200,
            "隔离事务核对",
            (ReconciledFill("real-1", reference.order_date, 200, Decimal(1980), Decimal(2)),),
        )
        faults.fail_next_commit(outcome, persist=persist)
        audit = app.reconcile_manual(request)
        assert audit.status == ("passed" if persist else "failed")
        assert len(app.get_ledger().fills) == int(persist)
        assert bool(app.get_ledger().reservations) != persist
        assert app.get_ledger().pauses and app.reconcile_manual(request) == audit
        storage.close()
