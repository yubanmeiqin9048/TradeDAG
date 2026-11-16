"""
只使用隔离目录验证新基线身份，拒绝旧格式和不匹配组合且保留原文件。
"""

import sqlite3
from pathlib import Path

import pytest

from app.data_directory import DataDirectory
from contracts.errors import StorageUnavailable
from contracts.portfolio import Ledger
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import Scenario


@pytest.mark.parametrize("name,content", [("config.toml", b"[old]\nenabled=true\n"), ("old.db", b"old database")])
def test_initialize_refuses_existing_files_unchanged(tmp_path: Path, name: str, content: bytes) -> None:
    (tmp_path / name).write_bytes(content)
    scenario = Scenario()
    with DataDirectory(tmp_path), pytest.raises(StorageUnavailable, match="新.*空.*重新初始化"):
        SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    assert (tmp_path / name).read_bytes() == content
    assert {item.name for item in tmp_path.iterdir()} == {name, ".trading.lock"}


@pytest.mark.parametrize("fault", ["old_config", "unknown_config", "unknown_database", "wrong_pair", "old_database"])
def test_open_refuses_old_unknown_or_mismatched_pair_without_changes(tmp_path: Path, fault: str) -> None:
    scenario = Scenario()
    with DataDirectory(tmp_path):
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
        storage.close()
        configuration = tmp_path / "config.toml"
        database = tmp_path / "trading.sqlite3"
        if fault == "old_config":
            configuration.write_text("[trading]\nenabled=true\n", encoding="utf-8")
        elif fault == "unknown_config":
            configuration.write_text(
                configuration.read_text(encoding="utf-8").replace(
                    "configuration_version = 1", "configuration_version = 999"
                ),
                encoding="utf-8",
            )
        elif fault == "unknown_database":
            with sqlite3.connect(database) as connection:
                connection.execute("UPDATE database_identity SET database_version=999")
        elif fault == "wrong_pair":
            other = tmp_path / "other"
            with DataDirectory(other):
                SQLiteStorage.initialize(other, scenario.snapshot, Ledger(scenario.snapshot.budget)).close()
                configuration.write_bytes((other / "config.toml").read_bytes())
        else:
            database.write_bytes(b"not a sqlite database")
        before = (configuration.read_bytes(), database.read_bytes())
        with pytest.raises(StorageUnavailable, match="保留原目录.*重新初始化"):
            SQLiteStorage.open(tmp_path)
        assert (configuration.read_bytes(), database.read_bytes()) == before


def test_initialize_never_overwrites_an_existing_new_database(tmp_path: Path) -> None:
    scenario = Scenario()
    with DataDirectory(tmp_path):
        storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
        storage.close()
        before = {item.name: item.read_bytes() for item in tmp_path.iterdir() if item.name != ".trading.lock"}
        with pytest.raises(StorageUnavailable, match="不能覆盖"):
            SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
        assert {item.name: item.read_bytes() for item in tmp_path.iterdir() if item.name != ".trading.lock"} == before


def test_open_missing_database_does_not_create_one(tmp_path: Path) -> None:
    with DataDirectory(tmp_path), pytest.raises(StorageUnavailable, match="重新初始化"):
        SQLiteStorage.open(tmp_path)
    assert {item.name for item in tmp_path.iterdir()} == {".trading.lock"}


@pytest.mark.parametrize("table", ["configurations", "ledger"])
def test_unknown_record_format_is_rejected_with_reinitialization_guidance(tmp_path: Path, table: str) -> None:
    scenario = Scenario()
    with DataDirectory(tmp_path):
        SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget)).close()
        with sqlite3.connect(tmp_path / "trading.sqlite3") as connection:
            connection.execute(f"UPDATE {table} SET payload='{{}}'")
        before = (tmp_path / "trading.sqlite3").read_bytes()
        with pytest.raises(StorageUnavailable, match="重新初始化"):
            SQLiteStorage.open(tmp_path)
        assert (tmp_path / "trading.sqlite3").read_bytes() == before
