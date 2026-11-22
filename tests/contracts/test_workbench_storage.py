from pathlib import Path

import pytest

from storage.workbench import DATABASE_NAME, FormatError, WorkbenchDatabase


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
