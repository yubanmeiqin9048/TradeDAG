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


def test_open_rejects_unsupported_database_without_modifying_files(tmp_path: Path) -> None:
    WorkbenchDatabase.initialize(tmp_path)
    with sqlite3.connect(tmp_path / DATABASE_NAME) as tx:
        tx.execute("CREATE TABLE original(id TEXT PRIMARY KEY, value TEXT)")
        tx.execute("INSERT INTO original VALUES('order','preserved')")
        tx.execute("PRAGMA user_version=99")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    with pytest.raises(FormatError):
        WorkbenchDatabase.open(tmp_path)
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_change_topics_only_publish_committed_changes(tmp_path: Path) -> None:
    from app.host import _schema

    db = WorkbenchDatabase.initialize(tmp_path, _schema)
    with db.write() as tx:
        tx.execute("INSERT INTO ex_plan VALUES ('p','before')")
        tx.execute("""INSERT INTO ex_batch VALUES ('b','{"run_id":"r","state":"waiting"}')""")
    observed: list[tuple[tuple[str, ...], str]] = []

    def changed(topics: tuple[ChangeTopic, ...]) -> None:
        with db.read() as tx:
            observed.append((topics, tx.execute("SELECT body FROM ex_plan WHERE id='p'").fetchone()[0]))

    db = replace(db, on_change=changed)
    with pytest.raises(RuntimeError), db.write() as tx:
        tx.execute("UPDATE ex_plan SET body='rolled back'")
        tx.execute("UPDATE ex_batch SET body='{}'")
        raise RuntimeError
    with db.write() as tx:
        tx.execute("UPDATE ex_plan SET body=body")
        tx.execute("UPDATE ex_batch SET body=body")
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
    with db.write() as tx:
        tx.execute("""UPDATE ex_batch SET body='{"run_id":"r","state":"done"}'""")
    assert observed[1:] == [(("runs",), "after")]


def test_extended_change_topics_cover_account_workflows_formulas_and_status(tmp_path: Path) -> None:
    from app.host import _schema

    db = WorkbenchDatabase.initialize(tmp_path, _schema)
    published: list[tuple[ChangeTopic, ...]] = []
    db = replace(db, on_change=published.append)

    with pytest.raises(RuntimeError), db.write() as tx:
        tx.execute("INSERT INTO wb_unit VALUES ('u1','{}',0,'0')")
        raise RuntimeError
    with db.write() as tx:
        tx.execute("UPDATE wb_unit SET config='{}' WHERE id='missing'")
    assert published == []

    with db.write() as tx:
        tx.execute("INSERT INTO wb_unit VALUES ('u1','{}',0,'0')")
    with db.write() as tx:
        tx.execute("INSERT INTO wf_workflows VALUES ('w1','r1','{}')")
    with db.write() as tx:
        tx.execute("INSERT INTO formula_definition VALUES ('f1', X'7B7D')")
    with db.write() as tx:
        tx.execute("INSERT INTO wb_collection VALUES (1, NULL, NULL, NULL, 'blocked')")

    assert published == [("account",), ("workflows",), ("formulas",), ("account", "status")]
