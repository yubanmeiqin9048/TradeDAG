"""
通过存储与核心入口验证隔离 SQLite 的关闭重开和持久防重。
"""

import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.data_directory import DataDirectory
from contracts.common import Security
from contracts.configuration import ConfigurationSnapshot
from contracts.core import OperationRequest, TaskStatus
from contracts.errors import StorageUnavailable
from contracts.lifecycle import ExecutionMode
from contracts.market import MarketSnapshot
from contracts.pools import CandidateBatch
from contracts.portfolio import Ledger
from contracts.storage import CommitOutcome
from contracts.terminal import (
    AccountSnapshot,
    QueryRequest,
    QueryResult,
    SendEvidence,
    SendStatus,
    SubmitRequest,
    TerminalCall,
)
from core.application import Application
from core.workflow import Workflow
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import Scenario
from tests.fakes.sqlite import CommitFaults


def application(scenario: Scenario, storage: SQLiteStorage) -> Application:
    """
    固定其他离线能力，只替换存储，不改变核心。
    """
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
        rule_inputs=scenario.rule_inputs,
        mode=ExecutionMode.SIMULATION,
        send_gate=scenario.send_gate,
    )
    return Application(storage, scenario.clock, workflow)


class SQLiteWorkflowTests(unittest.TestCase):
    def test_reopening_keeps_task_snapshot_reservation_and_fill_idempotency(self) -> None:
        scenario = Scenario()
        with (
            tempfile.TemporaryDirectory() as temporary,
            DataDirectory(Path(temporary)) as directory,
            ExitStack() as resources,
        ):
            storage = SQLiteStorage.initialize(directory.path, scenario.snapshot, Ledger(Decimal(10000)))
            request = OperationRequest("request-1", "pool-1")
            core = application(scenario, storage)
            core.submit(request)
            core.run_next()
            pending = core.get_progress(request.request_id)
            self.assertIsNotNone(pending)
            self.assertEqual(core.get_ledger().reservations[0].amount, Decimal(1005))
            storage.close()

            storage = SQLiteStorage.open(directory.path)
            resources.callback(storage.close)
            rebuilt = application(scenario, storage)
            self.assertEqual(rebuilt.submit(request), pending)
            self.assertIsNone(rebuilt.run_next())
            with storage.transaction() as transaction:
                self.assertEqual(transaction.get_configuration("pool-1"), scenario.snapshot)
            scenario.terminal.publish_fill()
            completed = rebuilt.reconcile(request.request_id)
            self.assertEqual(completed.status, TaskStatus.COMPLETED)
            self.assertEqual(rebuilt.get_ledger().cash, Decimal(8998))
            storage.close()

            storage = SQLiteStorage.open(directory.path)
            resources.callback(storage.close)
            rebuilt = application(scenario, storage)
            self.assertEqual(rebuilt.submit(request), completed)
            self.assertIsNone(rebuilt.run_next())
            rebuilt.reconcile(request.request_id)
            self.assertEqual(rebuilt.get_ledger().cash, Decimal(8998))
            self.assertEqual(rebuilt.get_ledger().holdings[0].cost, Decimal(1002))
            self.assertEqual(rebuilt.get_ledger().reservations, ())
            self.assertEqual(len(scenario.terminal.sent), 1)


@pytest.mark.parametrize("step", [0, 1, 2])
@pytest.mark.parametrize(
    "outcome,persist",
    [
        (CommitOutcome.FAILED, False),
        (CommitOutcome.UNKNOWN, False),
        (CommitOutcome.UNKNOWN, True),
    ],
)
def test_failed_or_unknown_stage_commit_survives_reopen_without_second_send(
    tmp_path: Path,
    step: int,
    outcome: CommitOutcome,
    persist: bool,
) -> None:
    scenario = Scenario()
    faults = CommitFaults()
    with DataDirectory(tmp_path), faults.connection_patch():
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(Decimal(10000)))
        core = application(scenario, storage)
        request = OperationRequest("request-1", "pool-1")
        core.submit(request)
        faults.fail_commit_after(step, outcome, persist=persist)
        with pytest.raises(StorageUnavailable):
            core.run_next()
        assert len(scenario.terminal.sent) == (1 if step == 2 else 0)
        storage.close()
        storage = SQLiteStorage.open(tmp_path)
        try:
            rebuilt = application(scenario, storage)
            progress = rebuilt.submit(request)
            assert rebuilt.run_next() is None
            assert len(scenario.terminal.sent) == (1 if step == 2 else 0)
            if step == 0 and not persist:
                assert progress.status == TaskStatus.QUEUED
                assert progress.plan is None
                assert rebuilt.get_ledger().reservations == ()
            else:
                assert progress.plan is not None
                reservation = rebuilt.get_ledger().reservations[0]
                assert (reservation.order_id, reservation.plan_id) == (progress.order_id, progress.plan.plan_id)
            if step == 2 and not persist:
                assert progress.status == TaskStatus.POSSIBLY_SENT
                assert progress.send_evidence is None
        finally:
            storage.close()


@pytest.mark.parametrize(
    "outcome,persist",
    [
        (CommitOutcome.FAILED, False),
        (CommitOutcome.UNKNOWN, False),
        (CommitOutcome.UNKNOWN, True),
    ],
)
def test_fill_state_deduplication_holdings_and_reservation_commit_together(
    tmp_path: Path,
    outcome: CommitOutcome,
    persist: bool,
) -> None:
    scenario = Scenario()
    faults = CommitFaults()
    with DataDirectory(tmp_path), faults.connection_patch():
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(Decimal(10000)))
        core = application(scenario, storage)
        request = OperationRequest("request-1", "pool-1")
        core.submit(request)
        core.run_next()
        before = core.get_ledger()
        scenario.terminal.publish_fill()
        faults.fail_next_commit(outcome, persist=persist)
        with pytest.raises(StorageUnavailable):
            core.reconcile(request.request_id)
        storage.close()
        storage = SQLiteStorage.open(tmp_path)
        try:
            rebuilt = application(scenario, storage)
            progress = rebuilt.get_progress(request.request_id)
            assert progress is not None
            if persist:
                assert progress.status == TaskStatus.COMPLETED
                assert rebuilt.get_ledger().cash == Decimal(8998)
                assert len(rebuilt.get_ledger().fills) == 1
                assert rebuilt.get_ledger().reservations == ()
            else:
                assert progress.status == TaskStatus.AWAITING_FILLS
                assert replace(rebuilt.get_ledger(), pauses=before.pauses) == before
                assert progress.queries[-1].result is not None
                assert progress.queries[-1].error
            rebuilt.reconcile(request.request_id)
            rebuilt.reconcile(request.request_id)
            assert rebuilt.get_ledger().cash == Decimal(8998)
            assert len(rebuilt.get_ledger().fills) == 1
            assert len(scenario.terminal.sent) == 1
        finally:
            storage.close()


def test_cross_day_reopen_without_external_record_keeps_pending_facts(tmp_path: Path) -> None:
    scenario = Scenario()
    scenario.terminal.receipt_status = SendStatus.ECHO
    with DataDirectory(tmp_path):
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(Decimal(10000)))
        core = application(scenario, storage)
        request = OperationRequest("request-1", "pool-1")
        core.submit(request)
        core.run_next()
        before = core.get_ledger()
        storage.close()
        scenario.clock.current += timedelta(days=1)
        storage = SQLiteStorage.open(tmp_path)
        try:
            rebuilt = application(scenario, storage)
            progress = rebuilt.reconcile(request.request_id)
            assert progress.status == TaskStatus.REVIEW_REQUIRED
            assert replace(rebuilt.get_ledger(), pauses=before.pauses) == before
            assert rebuilt.submit(request) == progress
            assert rebuilt.run_next() is None
            assert len(scenario.terminal.sent) == 1
        finally:
            storage.close()


def test_external_calls_allow_an_independent_database_writer(tmp_path: Path) -> None:
    scenario = Scenario()
    with DataDirectory(tmp_path):
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(Decimal(10000)))
        observer = SQLiteStorage.open(tmp_path)

        def write_probe() -> None:
            with observer.transaction() as transaction:
                transaction.put_configuration(replace(scenario.snapshot, pool_id="probe-pool"))
                assert transaction.commit() == CommitOutcome.COMMITTED

        acquire = scenario.candidates.acquire
        account = scenario.terminal.account
        snapshot = scenario.market.snapshot
        submit = scenario.terminal.submit
        query = scenario.terminal.query

        def checked_acquire(snapshot: ConfigurationSnapshot, trading_date: date) -> CandidateBatch:
            write_probe()
            return acquire(snapshot, trading_date)

        def checked_account(trading_date: date, *, call: TerminalCall | None = None) -> AccountSnapshot:
            write_probe()
            return account(trading_date, call=call)

        def checked_snapshot(security: Security, trading_date: date) -> MarketSnapshot:
            write_probe()
            return snapshot(security, trading_date)

        def checked_submit(request: SubmitRequest, *, call: TerminalCall | None = None) -> SendEvidence:
            write_probe()
            return submit(request, call=call)

        def checked_query(order_date: date | QueryRequest, *, call: TerminalCall | None = None) -> QueryResult:
            write_probe()
            return query(order_date, call=call)

        scenario.candidates.acquire = checked_acquire
        scenario.terminal.account = checked_account
        scenario.market.snapshot = checked_snapshot
        scenario.terminal.submit = checked_submit
        scenario.terminal.query = checked_query
        try:
            core = application(scenario, storage)
            core.submit(OperationRequest("request-1", "pool-1"))
            progress = core.run_next()
            assert progress is not None and progress.status == TaskStatus.AWAITING_FILLS
            scenario.terminal.publish_fill()
            assert core.reconcile("request-1").status == TaskStatus.COMPLETED
        finally:
            observer.close()
            storage.close()


def test_flush_constraint_failure_rolls_back_task_and_ledger(tmp_path: Path) -> None:
    scenario = Scenario()
    with DataDirectory(tmp_path):
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(Decimal(10000)))
        try:
            core = application(scenario, storage)
            core.submit(OperationRequest("request-1", "pool-1"))
            core.run_next()
            original = core.get_progress("request-1")
            assert original is not None and original.plan is not None
            before = core.get_ledger()
            second = replace(
                original,
                request=replace(original.request, request_id="request-2"),
                context=replace(original.context, request_id="request-2", operation_id="operation-2"),
                order_id="order-2",
                orders=(),
                buy_items=(),
            )
            with storage.transaction() as transaction:
                transaction.put_task(second)
                transaction.put_ledger(replace(before, cash=Decimal(1)))
                assert transaction.commit() == CommitOutcome.FAILED
            assert storage.get_task("request-2") is None
            assert storage.get_ledger() == before
            assert storage.get_task("request-1") == original
        finally:
            storage.close()
