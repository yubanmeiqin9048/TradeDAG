import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from storage.workbench import DATABASE_NAME, FormatError, WorkbenchDatabase
from storage.workbench_revisions import ChangeTopic


def test_only_new_empty_directory_can_be_initialized(tmp_path: Path) -> None:
    original = tmp_path / "config.json"
    original.write_bytes(b"old")
    with pytest.raises(FormatError):
        WorkbenchDatabase.initialize(tmp_path)
    assert list(tmp_path.iterdir()) == [original]
    assert original.read_bytes() == b"old"

    directory = tmp_path / "new"
    database = WorkbenchDatabase.initialize(directory)
    assert WorkbenchDatabase.open(directory).store_id == database.store_id
    with pytest.raises(FormatError):
        WorkbenchDatabase.initialize(directory)


def test_two_owners_share_one_commit_or_rollback(tmp_path: Path) -> None:
    database = WorkbenchDatabase.initialize(tmp_path)
    with database.write() as tx:
        tx.execute("CREATE TABLE fills (id TEXT PRIMARY KEY)")
        tx.execute("CREATE TABLE ledger (shares INTEGER)")
        tx.execute("INSERT INTO fills VALUES ('F1')")
        tx.execute("INSERT INTO ledger VALUES (100)")
    with pytest.raises(RuntimeError), database.write() as tx:
        tx.execute("INSERT INTO fills VALUES ('F2')")
        tx.execute("INSERT INTO ledger VALUES (50)")
        raise RuntimeError("模拟成交记账未完成")
    with WorkbenchDatabase.open(tmp_path).read() as view:
        assert view.execute("SELECT * FROM fills").fetchall() == [("F1",)]
        assert view.execute("SELECT * FROM ledger").fetchall() == [(100,)]


def test_crash_inside_write_leaves_journal_that_reopen_rolls_back(tmp_path: Path) -> None:
    database = WorkbenchDatabase.initialize(tmp_path)
    with database.write() as tx:
        tx.execute("CREATE TABLE fills (id TEXT PRIMARY KEY)")
    # 缩小页缓存迫使事务中途把脏页写入主库，使残留日志成为必须回滚的 hot journal。
    crash = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from storage.workbench import WorkbenchDatabase\n"
        "with WorkbenchDatabase.open(Path(sys.argv[1])).write() as tx:\n"
        "    tx.execute('PRAGMA cache_size=1')\n"
        "    for n in range(500):\n"
        "        tx.execute('INSERT INTO fills VALUES (?)', (str(n) + 'x' * 4000,))\n"
        "    os._exit(0)\n"
    )
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-c", crash, str(tmp_path)], cwd=root, check=True)
    assert (tmp_path / f"{DATABASE_NAME}-journal").exists()
    with WorkbenchDatabase.open(tmp_path).read() as view:
        assert view.execute("SELECT * FROM fills").fetchall() == []


def test_replaced_database_is_refused_even_by_an_open_handle(tmp_path: Path) -> None:
    first = WorkbenchDatabase.initialize(tmp_path / "first")
    second = WorkbenchDatabase.initialize(tmp_path / "second")
    replacement = (second.directory / DATABASE_NAME).read_bytes()
    (first.directory / DATABASE_NAME).write_bytes(replacement)
    with pytest.raises(FormatError):
        WorkbenchDatabase.open(first.directory)
    with pytest.raises(FormatError), first.write() as tx:
        tx.execute("CREATE TABLE unexpected (id TEXT)")
    assert (first.directory / DATABASE_NAME).read_bytes() == replacement


def test_upgrade_preserves_legacy_data_and_read_only_verification(tmp_path: Path) -> None:
    WorkbenchDatabase.initialize(tmp_path)
    with sqlite3.connect(tmp_path / DATABASE_NAME) as tx:
        tx.execute("DROP TABLE wb_change_revision")
        tx.execute("CREATE TABLE original(id TEXT PRIMARY KEY, value TEXT)")
        tx.execute("INSERT INTO original VALUES('order','preserved')")
        tx.execute("PRAGMA user_version=1")
        tx.execute("DROP TABLE wb_account_revision")
    before = (tmp_path / DATABASE_NAME).read_bytes()
    verified = WorkbenchDatabase.open(tmp_path, upgrade=False)
    with verified.read() as tx:
        assert tx.execute("SELECT value FROM original").fetchone() == ("preserved",)
    assert (tmp_path / DATABASE_NAME).read_bytes() == before
    upgraded = WorkbenchDatabase.open(tmp_path)
    with upgraded.read() as tx:
        assert tx.execute("PRAGMA user_version").fetchone() == (3,)
        assert tx.execute("SELECT value FROM original").fetchone() == ("preserved",)


def test_change_topics_survive_upgrade_and_only_publish_committed_changes(tmp_path: Path) -> None:
    def schema(tx: sqlite3.Connection) -> None:
        tx.execute("CREATE TABLE ex_plan(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        tx.execute("CREATE TABLE ex_evidence(id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    WorkbenchDatabase.initialize(tmp_path, schema)
    with sqlite3.connect(tmp_path / DATABASE_NAME) as tx:
        tx.execute("DROP TRIGGER ex_plan_change_insert")
        tx.execute("DROP TRIGGER ex_plan_change_update")
        tx.execute("DROP TRIGGER ex_plan_change_delete")
        tx.execute("DROP TRIGGER ex_evidence_change_insert")
        tx.execute("DROP TRIGGER ex_evidence_change_update")
        tx.execute("DROP TRIGGER ex_evidence_change_delete")
        tx.execute("DROP TABLE wb_change_revision")
        tx.execute("INSERT INTO ex_plan VALUES ('p','before')")
        tx.execute("PRAGMA user_version=2")

    db = WorkbenchDatabase.open(tmp_path)
    observed: list[tuple[tuple[str, ...], str]] = []

    def changed(topics: tuple[ChangeTopic, ...]) -> None:
        with db.read() as tx:
            observed.append((topics, tx.execute("SELECT body FROM ex_plan WHERE id='p'").fetchone()[0]))

    db = replace(db, on_change=changed)
    with pytest.raises(RuntimeError), db.write() as tx:
        tx.execute("UPDATE ex_plan SET body='rolled back'")
        raise RuntimeError
    with db.write() as tx:
        tx.execute("UPDATE ex_plan SET body=body")
        tx.execute("SAVEPOINT test_observation")
        tx.execute("INSERT INTO ex_evidence VALUES ('discarded','evidence')")
        tx.execute("ROLLBACK TO test_observation")
        tx.execute("RELEASE test_observation")
    assert observed == []

    with db.write() as tx:
        assert tx.execute("SELECT body FROM ex_plan").fetchone() == ("before",)
        tx.execute("UPDATE ex_plan SET body='after'")
        tx.execute("INSERT INTO ex_evidence VALUES ('e','evidence')")
    assert len(observed) == 1
    topics, body = observed[0]
    assert set(topics) == {"plans", "orders"} and body == "after"
