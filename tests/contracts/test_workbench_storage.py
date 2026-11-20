"""
新存储公开合同覆盖短事务回滚与新格式备份恢复，不查询业务表。
"""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from contracts.errors import StorageUnavailable
from contracts.workbench import Workflow
from storage.workbench import WorkbenchStore


def test_workbench_unit_of_work_and_backup_preserve_identity(tmp_path: Path) -> None:
    directory = tmp_path / "new"
    directory.mkdir()
    store = WorkbenchStore.open(directory)
    now = datetime(2026, 11, 20, tzinfo=UTC)
    workflow = Workflow(workflow_id=uuid4(), revision=1, name="独立新库", created_at=now, updated_at=now)
    try:
        with store.transaction() as unit:
            unit.workflows.insert(workflow, uuid4())
        with store.transaction() as unit:
            assert unit.workflows.get(workflow.workflow_id) is None
            unit.workflows.insert(workflow, uuid4())
            unit.commit()
        backup = tmp_path / "backup"
        store.backup_to(backup)
    finally:
        store.close()
    restored = tmp_path / "restored"
    WorkbenchStore.restore_to(backup, restored)
    reopened = WorkbenchStore.open(restored)
    try:
        with reopened.transaction() as unit:
            assert unit.workflows.get(workflow.workflow_id) == workflow
    finally:
        reopened.close()
    legacy = tmp_path / "legacy-backup"
    legacy.mkdir()
    (legacy / "manifest.json").write_text('{"format":"local-trading-sqlite"}', encoding="utf-8")
    before = (legacy / "manifest.json").read_bytes()
    with pytest.raises(StorageUnavailable, match="备份"):
        WorkbenchStore.restore_to(legacy, tmp_path / "rejected")
    assert (legacy / "manifest.json").read_bytes() == before
    assert not (tmp_path / "rejected").exists()


class CommitFailure(sqlite3.Connection):
    """
    在真实驱动提交边界注入故障，模拟提交前失败和提交后回执丢失。
    """

    committed = False

    def commit(self) -> None:
        if self.committed:
            super().commit()
        raise sqlite3.OperationalError("driver-secret")


@pytest.mark.parametrize("committed", [False, True])
def test_commit_failure_requires_reopen_with_original_identity(tmp_path: Path, committed: bool) -> None:
    from storage.workbench import DATABASE_FILE

    store = WorkbenchStore.open(tmp_path)
    store.connection.close()
    connection = sqlite3.connect(tmp_path / DATABASE_FILE, factory=CommitFailure, isolation_level=None)
    connection.committed = committed
    store.connection = connection
    now = datetime(2026, 11, 20, tzinfo=UTC)
    workflow = Workflow(workflow_id=uuid4(), revision=1, name="提交故障", created_at=now, updated_at=now)
    try:
        with pytest.raises(StorageUnavailable) as failure, store.transaction() as unit:
            unit.workflows.insert(workflow, uuid4())
            unit.commit()
        assert "driver-secret" not in str(failure.value)
    finally:
        store.close()
    reopened = WorkbenchStore.open(tmp_path)
    try:
        with reopened.transaction() as unit:
            assert unit.workflows.get(workflow.workflow_id) == (workflow if committed else None)
    finally:
        reopened.close()
