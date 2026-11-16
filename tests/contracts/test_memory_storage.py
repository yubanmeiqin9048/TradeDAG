"""
内存存储执行可复用合同检查，后续 SQLite 实现复用同一断言。
"""

from dataclasses import dataclass

from contracts.common import RunContext
from contracts.core import OperationRequest, TaskProgress, TaskStatus
from contracts.storage import CommitOutcome
from tests.contracts import storage_checks
from tests.fakes.scenario import Scenario
from tests.fakes.storage import MemoryStorage


@dataclass
class MemoryFixture:
    """
    内存系统边界的测试故障注入。
    """

    storage: MemoryStorage
    task: TaskProgress

    def fail_next_commit(self, outcome: CommitOutcome, *, persist: bool = False) -> None:
        self.storage.fail_next_commit(outcome, persist=persist)


class MemoryStorageTests(storage_checks.StorageChecksTestCase):
    def make_fixture(self) -> MemoryFixture:
        scenario = Scenario()
        request = OperationRequest("request-1", "pool-1")
        context = RunContext("request-1", "operation-1", "pool-1", scenario.clock.now().date(), 1, "snapshot-1")
        task = TaskProgress(request, context, scenario.snapshot, TaskStatus.QUEUED)
        return MemoryFixture(scenario.storage, task)
