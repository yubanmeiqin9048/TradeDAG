"""
真实 SQLite 复用内存存储合同，故障仅在实际驱动 COMMIT 边界注入。
"""

import tempfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from app.data_directory import DataDirectory
from contracts.common import RunContext
from contracts.core import OperationRequest, TaskProgress, TaskStatus
from contracts.portfolio import Ledger
from contracts.storage import CommitOutcome
from storage.sqlite.repositories import SQLiteStorage
from tests.contracts import storage_checks
from tests.fakes.scenario import Scenario
from tests.fakes.sqlite import CommitFaults


@dataclass
class SQLiteFixture:
    """
    向共用合同提供真实存储及驱动故障边界。
    """

    storage: SQLiteStorage
    task: TaskProgress
    faults: CommitFaults

    def fail_next_commit(self, outcome: CommitOutcome, *, persist: bool = False) -> None:
        """
        注入一次实际提交错误，UNKNOWN 可发生于持久化前后。
        """
        self.faults.fail_next_commit(outcome, persist=persist)


class SQLiteStorageTests(storage_checks.StorageChecksTestCase):
    def make_fixture(self) -> SQLiteFixture:
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        directory = self.enterContext(DataDirectory(Path(temporary)))
        faults = CommitFaults()
        self.enterContext(faults.connection_patch())
        scenario = Scenario()
        storage = SQLiteStorage.initialize(directory.path, scenario.snapshot, Ledger(Decimal(10000)))
        self.addCleanup(storage.close)
        request = OperationRequest("request-1", "pool-1")
        context = RunContext("request-1", "operation-1", "pool-1", scenario.clock.now().date(), 1, "snapshot-1")
        task = TaskProgress(request, context, scenario.snapshot, TaskStatus.QUEUED)
        return SQLiteFixture(storage, task, faults)
