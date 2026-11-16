"""
从共享核心入口观察候选到成交核算的离线闭环。
"""

import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from contracts.core import OperationRequest, TaskStatus
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.factors import FactorVerdict
from contracts.pools import BatchStatus
from contracts.storage import CommitOutcome
from contracts.terminal import SendStatus, Side
from tests.fakes.scenario import Scenario


class WorkflowTests(unittest.TestCase):
    def test_receipt_for_another_account_is_not_used_for_fill_accounting(self) -> None:
        scenario = Scenario()
        scenario.terminal.reference_account = "other-account"
        application = scenario.application()
        application.submit(OperationRequest("request-1", "pool-1"))
        progress = application.run_next()
        assert progress is not None
        self.assertEqual(progress.status, TaskStatus.REVIEW_REQUIRED)
        self.assertEqual(application.get_ledger().holdings, ())
        self.assertEqual(len(application.get_ledger().reservations), 1)

    def test_plan_from_different_run_cannot_reserve_or_send(self) -> None:
        scenario = Scenario()
        scenario.buying.snapshot_override = "wrong-snapshot"
        application = scenario.application()
        application.submit(OperationRequest("request-1", "pool-1"))
        task = application.run_next()
        assert task is not None
        self.assertEqual(task.status, TaskStatus.BLOCKED)
        self.assertEqual(application.get_ledger().reservations, ())
        self.assertEqual(scenario.terminal.sent, [])

    def test_failed_fill_commit_rolls_back_deduplication_ledger_and_status(self) -> None:
        scenario = Scenario()
        application = scenario.application()
        request = OperationRequest("request-1", "pool-1")
        application.submit(request)
        application.run_next()
        scenario.terminal.publish_fill()
        before = application.get_ledger()
        progress = application.get_progress(request.request_id)
        scenario.storage.fail_next_commit(CommitOutcome.FAILED)
        with self.assertRaises(StorageUnavailable):
            application.reconcile(request.request_id)
        self.assertEqual(replace(application.get_ledger(), pauses=before.pauses), before)
        saved = application.get_progress(request.request_id)
        assert saved is not None and progress is not None
        self.assertEqual(saved.orders, progress.orders)
        self.assertTrue(saved.queries[-1].error)
        self.assertTrue(any(pause.security is None for pause in application.get_ledger().pauses))
        completed = application.reconcile(request.request_id)
        self.assertEqual(completed.status, TaskStatus.COMPLETED)
        self.assertEqual(application.get_ledger().cash, Decimal(8998))
        self.assertEqual(len(application.get_ledger().fills), 1)

    def test_conflicting_duplicate_fill_cannot_overwrite_accounted_cost(self) -> None:
        scenario = Scenario()
        application = scenario.application()
        request = OperationRequest("request-1", "pool-1")
        application.submit(request)
        application.run_next()
        scenario.terminal.publish_fill()
        application.reconcile(request.request_id)
        before = application.get_ledger()
        original = scenario.terminal.result
        scenario.terminal.result = replace(original, fills=(replace(original.fills[0], fee=Decimal(3)),))
        with self.assertRaises(ContractViolation):
            application.reconcile(request.request_id)
        self.assertEqual(replace(application.get_ledger(), pauses=before.pauses), before)

    def test_cross_day_empty_query_keeps_unresolved_order_and_reservation(self) -> None:
        scenario = Scenario()
        scenario.terminal.receipt_status = SendStatus.ECHO
        application = scenario.application()
        request = OperationRequest("request-1", "pool-1")
        application.submit(request)
        application.run_next()
        scenario.clock.current += timedelta(days=1)
        rebuilt = scenario.application()
        progress = rebuilt.reconcile(request.request_id)
        self.assertEqual(progress.status, TaskStatus.REVIEW_REQUIRED)
        self.assertEqual(len(rebuilt.get_ledger().reservations), 1)
        self.assertEqual(rebuilt.get_ledger().holdings, ())
        self.assertEqual(rebuilt.submit(request), progress)
        self.assertIsNone(rebuilt.run_next())
        self.assertEqual(len(scenario.terminal.sent), 1)

    def test_possible_send_blocks_another_request_for_same_pool_stock(self) -> None:
        scenario = Scenario()
        application = scenario.application()
        application.submit(OperationRequest("request-1", "pool-1"))
        scenario.storage.fail_commit_after(2, CommitOutcome.FAILED)
        with self.assertRaises(StorageUnavailable):
            application.run_next()
        original = application.get_progress("request-1")
        assert original is not None
        self.assertEqual(original.status, TaskStatus.POSSIBLY_SENT)
        self.assertIsNone(original.send_evidence)
        self.assertEqual(len(scenario.terminal.sent), 1)
        application.submit(OperationRequest("request-2", "pool-1"))
        second = application.run_next()
        assert second is not None
        self.assertEqual(second.status, TaskStatus.BLOCKED)
        self.assertEqual(len(scenario.terminal.sent), 1)
        self.assertEqual(len(application.get_ledger().reservations), 1)

    def test_screening_from_another_run_cannot_create_plan(self) -> None:
        scenario = Scenario()
        scenario.screening.context_override = "another-snapshot"
        application = scenario.application()
        application.submit(OperationRequest("request-1", "pool-1"))
        progress = application.run_next()
        assert progress is not None
        self.assertEqual(progress.status, TaskStatus.BLOCKED)
        self.assertEqual(scenario.terminal.sent, [])
        self.assertEqual(application.get_ledger().reservations, ())

    def test_send_timeout_preserves_possible_send_and_reservation(self) -> None:
        scenario = Scenario()
        scenario.terminal.raise_after_send = True
        application = scenario.application()
        request = OperationRequest("request-1", "pool-1")
        application.submit(request)
        progress = application.run_next()
        assert progress is not None
        self.assertEqual(progress.status, TaskStatus.REVIEW_REQUIRED)
        self.assertEqual(len(scenario.terminal.sent), 1)
        self.assertEqual(len(application.get_ledger().reservations), 1)
        self.assertEqual(application.get_ledger().holdings, ())
        rebuilt = scenario.application()
        rebuilt.submit(request)
        self.assertIsNone(rebuilt.run_next())
        self.assertEqual(len(scenario.terminal.sent), 1)

    def test_unconfirmed_or_stale_send_inputs_cannot_send(self) -> None:
        cases = ("day", "market", "account", "rule", "acceptance", "configuration", "authorization")
        for case in cases:
            with self.subTest(case=case):
                scenario = Scenario()
                if case == "day":
                    scenario.clock.current += timedelta(days=1)
                    scenario.candidates.batch = replace(
                        scenario.candidates.batch, trading_date=scenario.clock.now().date()
                    )
                elif case == "market":
                    scenario.market.price = Decimal("NaN")
                elif case == "account":
                    scenario.terminal.account_complete = False
                elif case == "rule":
                    scenario.rules.allowed = False
                elif case == "acceptance":
                    scenario.acceptance.allowed = False
                application = scenario.application()
                application.submit(OperationRequest("request-1", "pool-1"))
                if case in ("configuration", "authorization"):
                    with scenario.storage.transaction() as transaction:
                        snapshot = scenario.snapshot
                        current = (
                            replace(snapshot, version=2)
                            if case == "configuration"
                            else replace(snapshot, authorization_generation=2)
                        )
                        transaction.put_configuration(current)
                        transaction.commit()
                task = application.run_next()
                assert task is not None
                self.assertEqual(task.status, TaskStatus.BLOCKED)
                self.assertEqual(scenario.terminal.sent, [])

    def test_preparation_and_send_record_failures_never_call_terminal(self) -> None:
        for step in (0, 1):
            for outcome, persist in (
                (CommitOutcome.FAILED, False),
                (CommitOutcome.UNKNOWN, False),
                (CommitOutcome.UNKNOWN, True),
            ):
                with self.subTest(step=step, outcome=outcome, persist=persist):
                    scenario = Scenario()
                    application = scenario.application()
                    request = OperationRequest("request-1", "pool-1")
                    application.submit(request)
                    scenario.storage.fail_commit_after(step, outcome, persist=persist)
                    with self.assertRaises(StorageUnavailable):
                        application.run_next()
                    self.assertEqual(scenario.terminal.sent, [])
                    progress = application.get_progress(request.request_id)
                    assert progress is not None
                    ledger = application.get_ledger()
                    if step == 0 and not persist:
                        self.assertEqual(progress.status, TaskStatus.QUEUED)
                        self.assertIsNone(progress.plan)
                        self.assertEqual(ledger.reservations, ())
                    else:
                        self.assertIsNotNone(progress.plan)
                        self.assertEqual(ledger.reservations[0].order_id, progress.order_id)
                    rebuilt = scenario.application()
                    rebuilt.submit(request)
                    self.assertIsNone(rebuilt.run_next())
                    self.assertEqual(scenario.terminal.sent, [])

    def test_invalid_batch_and_nonpassing_screening_do_not_send(self) -> None:
        cases = ("empty", "pending", "failed", "conflict", "source", "pool", "security", "reject", "uncomputable")
        for case in cases:
            with self.subTest(case=case):
                scenario = Scenario()
                batch = scenario.candidates.batch
                if case == "empty":
                    scenario.candidates.batch = replace(batch, candidates=())
                elif case in ("pending", "failed", "conflict"):
                    scenario.candidates.batch = replace(batch, status=BatchStatus(case))
                elif case == "source":
                    scenario.candidates.batch = replace(batch, source_id="another-source")
                elif case == "pool":
                    scenario.candidates.batch = replace(batch, pool_id="another-pool")
                elif case == "security":
                    candidate = replace(batch.candidates[0], security=replace(scenario.security, confirmed=False))
                    scenario.candidates.batch = replace(batch, candidates=(candidate,))
                else:
                    scenario.screening.verdict = FactorVerdict(case)
                application = scenario.application()
                application.submit(OperationRequest("request-1", "pool-1"))
                task = application.run_next()
                assert task is not None
                self.assertIn(task.status, (TaskStatus.COMPLETED, TaskStatus.BLOCKED))
                self.assertEqual(scenario.terminal.sent, [])
                self.assertEqual(application.get_ledger().reservations, ())

    def test_stale_candidate_batch_is_blocked_before_reservation_or_send(self) -> None:
        scenario = Scenario()
        scenario.candidates.batch = replace(
            scenario.candidates.batch, trading_date=scenario.clock.now().date() - timedelta(days=1)
        )
        application = scenario.application()
        application.submit(OperationRequest("request-1", "pool-1"))
        task = application.run_next()
        assert task is not None
        self.assertEqual(task.status, TaskStatus.BLOCKED)
        self.assertEqual(scenario.terminal.sent, [])
        self.assertEqual(application.get_ledger().reservations, ())

    def test_unrelated_or_invalid_fill_cannot_change_ledger(self) -> None:
        scenario = Scenario()
        application = scenario.application()
        request = OperationRequest("request-1", "pool-1")
        application.submit(request)
        application.run_next()
        scenario.terminal.publish_fill()
        result = scenario.terminal.result
        fill = result.fills[0]
        invalid_fills = (
            replace(fill, reference=replace(fill.reference, account_id="other-account")),
            replace(fill, reference=replace(fill.reference, order_date=fill.reference.order_date - timedelta(days=1))),
            replace(fill, reference=replace(fill.reference, contract_number="1")),
            replace(fill, security=replace(fill.security, code="000002")),
            replace(fill, side=Side.SELL),
            replace(fill, quantity=101),
            replace(fill, fee=None),
            replace(fill, amount=Decimal("NaN")),
        )
        before = application.get_ledger()
        for invalid in invalid_fills:
            with self.subTest(invalid=invalid):
                scenario.terminal.result = replace(result, fills=(invalid,))
                with self.assertRaises(ContractViolation):
                    application.reconcile(request.request_id)
                self.assertEqual(replace(application.get_ledger(), pauses=before.pauses), before)
                progress = application.get_progress(request.request_id)
                assert progress is not None
                self.assertEqual(progress.status, TaskStatus.AWAITING_FILLS)

    def test_repeated_request_and_fill_remain_idempotent_after_new_core(self) -> None:
        scenario = Scenario()
        application = scenario.application()
        request = OperationRequest("request-1", "pool-1")
        application.submit(request)
        application.run_next()
        scenario.terminal.publish_fill()
        original = application.reconcile(request.request_id)
        rebuilt = scenario.application()
        self.assertEqual(rebuilt.submit(request), original)
        self.assertIsNone(rebuilt.run_next())
        rebuilt.reconcile(request.request_id)
        self.assertEqual(rebuilt.get_ledger().cash, Decimal(8998))
        self.assertEqual(len(scenario.terminal.sent), 1)

    def test_candidate_becomes_holding_only_after_queried_fill(self) -> None:
        scenario = Scenario()
        application = scenario.application()
        request = OperationRequest("request-1", "pool-1")

        queued = application.submit(request)
        self.assertEqual(queued.status, TaskStatus.QUEUED)
        self.assertEqual(scenario.terminal.sent, [])
        application.run_next()

        progress = application.get_progress(request.request_id)
        assert progress is not None
        assert progress.batch is not None and progress.screening is not None
        self.assertEqual(progress.status, TaskStatus.AWAITING_FILLS)
        self.assertEqual(progress.snapshot.snapshot_id, "snapshot-1")
        self.assertEqual(progress.batch.batch_id, "batch-1")
        self.assertEqual(progress.screening.context, progress.context)
        self.assertEqual(len(scenario.terminal.sent), 1)
        self.assertEqual(application.get_ledger().holdings, ())
        self.assertEqual(application.get_ledger().reservations[0].amount, Decimal(1005))

        scenario.terminal.publish_fill()
        completed = application.reconcile(request.request_id)
        self.assertEqual(completed.status, TaskStatus.COMPLETED)
        holding = application.get_ledger().holdings[0]
        self.assertEqual((holding.pool_id, holding.security, holding.quantity), ("pool-1", scenario.security, 100))
        self.assertEqual(holding.cost, Decimal(1002))
        self.assertEqual(application.get_ledger().reservations, ())
        self.assertEqual(application.get_ledger().cash, Decimal(8998))


if __name__ == "__main__":
    unittest.main()
