"""
通过公开核心与 SQLite 验证查询、核算、撤单及重开，不连接真实账户。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, Thread
from typing import cast

import pytest

from contracts.acceptance import AcceptanceAction
from contracts.core import OperationRequest, TaskProgress
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.storage import CommitOutcome
from contracts.terminal import (
    AccountPosition,
    EvidenceKind,
    HistoryCoverage,
    LateEvidence,
    OrderStatus,
    SendEvidence,
    SendStatus,
)
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import buying_scenario
from tests.fakes.sqlite import CommitFaults


def test_query_preserves_full_evidence_and_external_state_after_reopen(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    task = app.run_next()
    assert task is not None
    scenario.terminal.publish_fill()
    original = scenario.terminal.result
    order = replace(
        original.orders[0],
        quantity=900,
        filled_quantity=100,
        full_fill=False,
        status=OrderStatus.PARTIALLY_FILLED,
    )
    scenario.terminal.result = replace(
        original,
        orders=(order,),
        positions=(AccountPosition(scenario.security, 100, 0),),
    )
    task = app.reconcile("query")
    assert task.orders[0].state == "partial"
    assert task.orders[0].order_evidence == order
    observed = task.queries[-1].result
    assert observed is not None
    assert observed.positions[0].quantity == 100
    assert observed.account is not None
    assert len(observed.coverage) == 4
    assert app.get_ledger().holdings[0].principal == Decimal(1000)
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("query") == task
    assert reopened.get_ledger().lots[0].filled_on == original.fills[0].fill_date
    reopened.close()


def test_invalid_terminal_status_is_preserved_with_failed_query_after_sqlite_reopen(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    app = scenario.application()
    app.submit(OperationRequest("invalid-status", "pool-1"))
    app.run_next()
    scenario.terminal.publish_fill()
    original = scenario.terminal.result
    # 原始异常状态与已撤余量矛盾，core 拒绝后仍须保存完整观察。
    order = replace(
        original.orders[0],
        quantity=900,
        full_fill=False,
        status=cast(OrderStatus, "bad-status"),
        cancelled_quantity=800,
    )
    scenario.terminal.result = replace(original, orders=(order,))
    before = app.get_ledger()
    with pytest.raises(ContractViolation, match="状态或累计成交冲突"):
        app.query("invalid-status")
    task = app.get_progress("invalid-status")
    assert task is not None and task.queries[-1].error
    observed = task.queries[-1].result
    assert observed is not None and observed.orders == (order,)
    assert task.orders[0].state == "accepted" and task.orders[0].order_evidence is None
    ledger = app.get_ledger()
    assert replace(ledger, pauses=before.pauses) == before
    assert any(item.security is None for item in ledger.pauses)
    storage.close()

    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    rebuilt = scenario.application()
    assert rebuilt.get_progress("invalid-status") == task and rebuilt.get_ledger() == ledger
    saved = rebuilt.get_progress("invalid-status")
    assert saved is not None and saved.queries[-1].result is not None
    assert saved.queries[-1].result.orders[0].status == "bad-status"
    assert type(saved.queries[-1].result.orders[0].status) is str
    scenario.terminal.result = saved.queries[-1].result
    with pytest.raises(ContractViolation, match="状态或累计成交冲突"):
        rebuilt.query("invalid-status")
    assert rebuilt.get_ledger() == ledger and len(scenario.terminal.sent) == 1
    reopened.close()


def test_identical_fills_in_one_query_account_once_and_conflicts_roll_back_all_orders(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    app.run_next()
    scenario.terminal.publish_fill()
    original = scenario.terminal.result
    first = replace(original.orders[0], quantity=400, full_fill=False, status=OrderStatus.PARTIALLY_FILLED)
    second_request = scenario.terminal.sent[1]
    second_ref = replace(first.reference, contract_number="00002")
    second = replace(first, reference=second_ref, security=second_request.security)
    fill = original.fills[0]
    bad = replace(fill, reference=second_ref, security=second.security, fill_id="fill-2", fee=None)
    scenario.terminal.result = replace(original, orders=(first, second), fills=(fill, fill, bad))
    before = app.get_ledger()
    with pytest.raises(ContractViolation):
        app.query("query")
    after = app.get_ledger()
    assert replace(after, pauses=before.pauses) == before
    saved = app.get_progress("query")
    assert saved is not None and saved.queries[-1].result == scenario.terminal.query(scenario.clock.now().date())
    assert any(item.security is None for item in after.pauses)
    scenario.terminal.result = replace(scenario.terminal.result, fills=(fill, fill, replace(bad, fee=Decimal(2))))
    task = app.query("query")
    assert [order.state for order in task.orders] == ["partial", "partial"]
    assert len(app.get_ledger().fills) == len(app.get_ledger().lots) == 2
    assert app.get_ledger().cash == Decimal(7996)
    app.query("query")
    assert len(app.get_ledger().fills) == 2
    storage.close()


@pytest.mark.parametrize("history_complete", [False, True])
def test_cross_day_query_uses_today_and_independent_history(tmp_path: Path, history_complete: bool) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    app.run_next()
    scenario.terminal.publish_fill()
    original = scenario.terminal.result
    original_date = scenario.clock.now().date()
    scenario.clock.current += timedelta(days=1)
    today = scenario.clock.now().date()
    scenario.terminal.result = replace(
        original,
        orders=(replace(original.orders[0], quantity=900, full_fill=False, status=OrderStatus.PARTIALLY_FILLED),),
        history=HistoryCoverage(
            original_date,
            today,
            original_date if history_complete else None,
            today if history_complete else None,
            history_complete,
            "隔离历史覆盖",
        ),
    )
    task = app.query("query")
    assert task.queries[-1].request.trading_date == today
    assert task.queries[-1].request.history_start == original_date
    assert len(app.get_ledger().fills) == int(history_complete)
    assert task.orders[0].state == ("partial" if history_complete else "accepted")
    assert app.get_ledger().reservations[0].remaining_quantity == (800 if history_complete else 900)
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("query") == task
    reopened.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
@pytest.mark.parametrize("stage", [0, 1])
def test_cancel_commit_gaps_preserve_unknown_without_retry(
    tmp_path: Path,
    outcome: CommitOutcome,
    persist: bool,
    stage: int,
) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage = buying_scenario(tmp_path)
        app = scenario.application()
        app.submit(OperationRequest("query", "pool-1"))
        task = app.run_next()
        assert task is not None
        capabilities = scenario.terminal.capabilities
        scenario.terminal.capabilities = lambda: replace(
            capabilities(),
            features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
        )
        calls = []

        def cancel(request, *, call=None):
            calls.append(request)
            return SendEvidence(SendStatus.ACCEPTED, request.reference, "离线受理")

        scenario.terminal.cancel = cancel
        faults.fail_commit_after(stage, outcome, persist=persist)
        with pytest.raises(StorageUnavailable):
            app.cancel("query", task.orders[0].order_id, "cancel-1")
        assert len(calls) == stage
        saved = app.get_progress("query")
        assert saved is not None
        assert app.get_ledger().reservations[0].remaining_quantity == 400
        storage.close()
        reopened = SQLiteStorage.open(tmp_path / "data")
        assert reopened.get_task("query") == saved
        if stage == 1 or persist:
            scenario.storage = reopened
            scenario.application().cancel("query", task.orders[0].order_id, "cancel-1")
            assert len(calls) == stage
        reopened.close()


def test_late_query_and_cancel_receipts_survive_reopen(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    app.run_next()
    task = app.query("query")
    result = task.queries[-1].result
    assert result is not None
    late = LateEvidence("query", task.queries[-1].request.request_id, result)
    task = app.save_late_evidence("query", late)
    assert isinstance(task, TaskProgress)
    assert app.save_late_evidence("query", late) == task
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    scenario.send_gate.stop()
    task = app.cancel("query", task.orders[0].order_id, "cancel-late")
    send = task.orders[0].send_evidence
    assert send is not None
    receipt = SendEvidence(SendStatus.ECHO, send.reference, "迟到撤单回显")
    task = app.save_late_evidence("query", LateEvidence("cancel", "cancel-late", receipt))
    assert isinstance(task, TaskProgress)
    assert task.orders[0].cancel_actions[0].state == "unknown"
    assert len(task.late_evidence) == 2
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("query") == task
    reopened.close()


def test_query_and_cancel_evaluate_their_own_acceptance_and_external_calls_have_no_write_transaction(
    tmp_path: Path,
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    task = app.run_next()
    assert task is not None
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    actions = []
    evaluate = scenario.acceptance.evaluate

    def evaluated(request):
        actions.append(request.action)
        return evaluate(request)

    scenario.acceptance.evaluate = evaluated
    query = scenario.terminal.query

    def independent_write():
        independent = SQLiteStorage.open(tmp_path / "data")
        with independent.transaction() as transaction:
            transaction.put_ledger(transaction.get_ledger())
            assert transaction.commit() == CommitOutcome.COMMITTED
        independent.close()

    def queried(order_date, *, call=None):
        independent_write()
        return query(order_date, call=call)

    def cancelled(request, *, call=None):
        independent_write()
        return SendEvidence(SendStatus.ACCEPTED, request.reference, "离线受理")

    scenario.terminal.query = queried
    scenario.terminal.cancel = cancelled
    app.query("query")
    app.cancel("query", task.orders[0].order_id, "cancel-1")
    assert AcceptanceAction.QUERY in actions and AcceptanceAction.CANCEL in actions
    scenario.acceptance.allowed = False
    with pytest.raises(ContractViolation):
        app.cancel("query", task.orders[1].order_id, "cancel-2")
    scenario.terminal.query = lambda order_date, call=None: pytest.fail("验收拒绝后不能调用终端")
    assert app.query("query").queries[-1].error
    storage.close()


@pytest.mark.parametrize("kind", list(EvidenceKind))
@pytest.mark.parametrize("fault", ["incomplete", "old", "future", "span", "date", "naive"])
def test_each_current_coverage_is_independently_required(
    tmp_path: Path,
    kind: EvidenceKind,
    fault: str,
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    app.run_next()
    query = scenario.terminal.query

    def bad_query(order_date, *, call=None):
        result = query(order_date, call=call)
        coverage = []
        for item in result.coverage:
            if item.kind == kind:
                if fault == "incomplete":
                    item = replace(item, complete=False)
                elif fault == "old":
                    item = replace(
                        item,
                        started_at=item.started_at - timedelta(seconds=6),
                        completed_at=item.completed_at - timedelta(seconds=6),
                    )
                elif fault == "future":
                    item = replace(item, completed_at=item.completed_at + timedelta(seconds=1))
                elif fault == "span":
                    item = replace(item, started_at=item.started_at - timedelta(seconds=6))
                elif fault == "date":
                    item = replace(item, trading_date=item.trading_date - timedelta(days=1))
                else:
                    item = replace(item, started_at=item.started_at.replace(tzinfo=None))
            coverage.append(item)
        return replace(result, coverage=tuple(coverage))

    scenario.terminal.query = bad_query
    before = app.get_ledger()
    task = app.query("query")
    assert replace(app.get_ledger(), pauses=before.pauses) == before
    assert task.queries[-1].error
    assert any(item.security is None for item in app.get_ledger().pauses)
    storage.close()


def test_cancel_stop_barrier_before_call_keeps_unknown_and_query_has_no_write_transaction(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    task = app.run_next()
    assert task is not None
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    entered, proceed = Event(), Event()
    release = scenario.send_gate.release

    def blocked_release():
        entered.set()
        assert proceed.wait(3)
        return release()

    scenario.send_gate.release = blocked_release
    results = []
    errors = []

    def run():
        try:
            results.append(app.cancel("query", task.orders[0].order_id, "cancel-1"))
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    worker = Thread(target=run)
    worker.start()
    assert entered.wait(3)
    saved = storage.get_task("query")
    assert saved is not None and saved.orders[0].cancel_actions[0].state == "unknown"
    with storage.transaction() as transaction:
        transaction.put_ledger(transaction.get_ledger())
        assert transaction.commit() == CommitOutcome.COMMITTED
    scenario.send_gate.stop()
    proceed.set()
    worker.join(3)
    assert not worker.is_alive() and not errors
    assert results[0] == saved
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("query") == saved
    reopened.close()


@pytest.mark.parametrize("status", [OrderStatus.REJECTED, OrderStatus.CANCELLED])
def test_only_reliable_terminal_order_releases_remaining(tmp_path: Path, status: OrderStatus) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    app.run_next()
    scenario.terminal.publish_fill()
    original = scenario.terminal.result
    order = replace(
        original.orders[0],
        quantity=900,
        filled_quantity=0,
        filled_amount=Decimal(0),
        full_fill=False,
        status=status,
        cancelled_quantity=900 if status == OrderStatus.CANCELLED else 0,
    )
    scenario.terminal.result = replace(original, orders=(order,), fills=())
    task = app.query("query")
    assert task.orders[0].state == ("rejected" if status == OrderStatus.REJECTED else "cancelled_remaining")
    assert app.get_ledger().reservations == ()
    assert app.get_ledger().holdings == ()
    storage.close()


def test_cancel_echo_retains_reservation_then_accounts_later_fill_before_releasing(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    app = scenario.application()
    app.submit(OperationRequest("query", "pool-1"))
    task = app.run_next()
    assert task is not None
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    calls = []

    def cancel(request, *, call=None):
        calls.append(request)
        return SendEvidence(SendStatus.ECHO, request.reference, "离线撤单回显")

    scenario.terminal.cancel = cancel
    task = app.cancel("query", task.orders[0].order_id, "cancel-1")
    assert task.orders[0].cancel_actions[0].state == "echo"
    assert app.get_ledger().reservations[0].remaining_quantity == 900
    app.cancel("query", task.orders[0].order_id, "cancel-1")
    assert len(calls) == 1
    scenario.terminal.publish_fill()
    original = scenario.terminal.result
    scenario.terminal.result = replace(
        original,
        orders=(
            replace(
                original.orders[0],
                quantity=900,
                full_fill=False,
                status=OrderStatus.CANCELLED,
                cancelled_quantity=800,
            ),
        ),
    )
    task = app.query("query")
    assert task.orders[0].state == "cancelled_remaining"
    ledger = app.get_ledger()
    assert ledger.reservations == ()
    assert ledger.holdings[0].quantity == 100
    assert ledger.holdings[0].cost == Decimal(1002)
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("query") == task
    assert reopened.get_ledger() == ledger
    reopened.close()
