"""
仅经公共存储接口观察原子提交、回滚与不确定性，不读取实现数据库。
"""

import unittest
from dataclasses import replace
from decimal import Decimal
from typing import Protocol

from contracts.core import TaskProgress
from contracts.errors import RequestConflict
from contracts.storage import CommitOutcome, Storage


class StorageFixture(Protocol):
    """
    实际存储测试可在此边界替换故障注入，不改变合同断言。
    """

    @property
    def storage(self) -> Storage:
        """
        返回隔离存储实现，只读能力允许具体 fixture 注入更窄的实现类型。
        """
        ...

    task: TaskProgress

    def fail_next_commit(self, outcome: CommitOutcome, *, persist: bool = False) -> None:
        """
        控制下一次可靠提交结果；UNKNOWN 可模拟提交前或提交后丢失回执。
        """
        ...


class StorageChecks:
    """
    与 unittest.TestCase 混用；实现仅提供 fixture 和系统边界故障注入。
    """

    def make_fixture(self) -> StorageFixture:
        """
        返回新隔离存储及尚未保存的任务。
        """
        raise NotImplementedError

    def test_committed_values_are_atomic_and_keep_request_order(self: "StorageChecksTestCase") -> None:
        fixture = self.make_fixture()
        storage, task = fixture.storage, fixture.task
        with storage.transaction() as transaction:
            transaction.put_task(task)
            transaction.put_configuration(replace(task.snapshot, version=2, snapshot_id="snapshot-2"))
            transaction.put_ledger(replace(transaction.get_ledger(), cash=Decimal(9000)))
            self.assertEqual(transaction.get_task(task.request.request_id), task)
            self.assertIsNone(storage.get_task(task.request.request_id))
            self.assertEqual(storage.get_ledger().cash, Decimal(10000))
            self.assertEqual(transaction.commit(), CommitOutcome.COMMITTED)
        second = replace(
            task,
            request=replace(task.request, request_id="request-2"),
            context=replace(task.context, request_id="request-2", operation_id="operation-2"),
        )
        with storage.transaction() as transaction:
            transaction.put_task(second)
            transaction.put_task(replace(task, message="进度已更新"))
            self.assertEqual(transaction.commit(), CommitOutcome.COMMITTED)
        self.assertEqual(tuple(item.request.request_id for item in storage.tasks()), ("request-1", "request-2"))
        self.assertEqual(storage.tasks()[0].message, "进度已更新")
        self.assertEqual(storage.get_ledger().cash, Decimal(9000))
        with storage.transaction() as transaction:
            self.assertEqual(transaction.get_configuration(task.request.pool_id).snapshot_id, "snapshot-2")
        self.assertEqual(storage.tasks()[0].snapshot.version, 1)

    def test_same_request_cannot_replace_original_target_or_snapshot(self: "StorageChecksTestCase") -> None:
        fixture = self.make_fixture()
        storage, task = fixture.storage, fixture.task
        with storage.transaction() as transaction:
            transaction.put_task(task)
            self.assertEqual(transaction.commit(), CommitOutcome.COMMITTED)
        for conflicting in (
            replace(task, request=replace(task.request, pool_id="other-pool")),
            replace(task, snapshot=replace(task.snapshot, snapshot_id="other-snapshot")),
            replace(task, context=replace(task.context, operation_id="other-operation")),
        ):
            with (
                self.subTest(conflicting=conflicting),
                self.assertRaises(RequestConflict),
                storage.transaction() as transaction,
            ):
                transaction.put_task(conflicting)
                transaction.commit()
        self.assertEqual(storage.get_task(task.request.request_id), task)

    def test_execution_identity_cannot_move_to_another_request(self: "StorageChecksTestCase") -> None:
        fixture = self.make_fixture()
        storage, task = fixture.storage, fixture.task
        with storage.transaction() as transaction:
            transaction.put_task(task)
            self.assertEqual(transaction.commit(), CommitOutcome.COMMITTED)
        conflicting = replace(
            task,
            request=replace(task.request, request_id="another-request"),
            context=replace(task.context, request_id="another-request"),
        )
        with self.assertRaises(RequestConflict), storage.transaction() as transaction:
            transaction.put_task(conflicting)
            transaction.commit()
        self.assertIsNone(storage.get_task("another-request"))
        self.assertEqual(storage.get_task(task.request.request_id), task)

    def test_failed_commit_rolls_back_task_configuration_and_ledger(self: "StorageChecksTestCase") -> None:
        fixture = self.make_fixture()
        storage, task = fixture.storage, fixture.task
        fixture.fail_next_commit(CommitOutcome.FAILED)
        with storage.transaction() as transaction:
            transaction.put_task(task)
            transaction.put_configuration(replace(task.snapshot, version=2))
            transaction.put_ledger(replace(transaction.get_ledger(), cash=Decimal(1)))
            self.assertEqual(transaction.commit(), CommitOutcome.FAILED)
        self.assertIsNone(storage.get_task(task.request.request_id))
        self.assertEqual(storage.get_ledger().cash, Decimal(10000))
        with storage.transaction() as transaction:
            self.assertEqual(transaction.get_configuration(task.request.pool_id).version, 1)

    def test_unknown_commit_preserves_atomicity_before_and_after_publication(self: "StorageChecksTestCase") -> None:
        for persist in (False, True):
            with self.subTest(persist=persist):
                fixture = self.make_fixture()
                storage, task = fixture.storage, fixture.task
                fixture.fail_next_commit(CommitOutcome.UNKNOWN, persist=persist)
                with storage.transaction() as transaction:
                    transaction.put_task(task)
                    transaction.put_ledger(replace(transaction.get_ledger(), cash=Decimal(9000)))
                    self.assertEqual(transaction.commit(), CommitOutcome.UNKNOWN)
                self.assertEqual(storage.get_task(task.request.request_id), task if persist else None)
                self.assertEqual(storage.get_ledger().cash, Decimal(9000) if persist else Decimal(10000))

    def test_exit_or_explicit_rollback_discards_all_uncommitted_changes(self: "StorageChecksTestCase") -> None:
        fixture = self.make_fixture()
        storage, task = fixture.storage, fixture.task
        with storage.transaction() as transaction:
            transaction.put_task(task)
            transaction.put_ledger(replace(transaction.get_ledger(), cash=Decimal(1)))
        self.assertIsNone(storage.get_task(task.request.request_id))
        self.assertEqual(storage.get_ledger().cash, Decimal(10000))
        with storage.transaction() as transaction:
            transaction.put_task(task)
            transaction.rollback()
            transaction.rollback()
        self.assertIsNone(storage.get_task(task.request.request_id))


class StorageChecksTestCase(StorageChecks, unittest.TestCase):
    """
    仅供类型检查的组合基类；具体测试实现继承并提供隔离 fixture。
    """
