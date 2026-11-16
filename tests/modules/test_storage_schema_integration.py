"""
验证当前 DB12 身份、筛选、恢复、卖出、行情缓存、调度与验收证据共存，普通打开不迁移。
"""

import json
import sqlite3
import tomllib
from pathlib import Path

import pytest

from acceptance.service import AcceptanceService
from contracts.errors import StorageUnavailable
from storage.config import CONFIGURATION_VERSION, DATABASE_VERSION, FORMAT_ID
from storage.sqlite.repositories import SQLiteStorage
from tests.modules.test_acceptance import acceptance_fixture
from tests.modules.test_factors import factor, screen, setup


def test_current_initialization_preserves_screening_and_acceptance_evidence_after_reopen(tmp_path: Path) -> None:
    app, storage, _, _ = setup(
        tmp_path, (factor("volume_ratio", period=2, threshold=2), factor("opening_change", threshold=-2))
    )
    task = screen(app)
    assert task.screening is not None
    history, opening = task.screening.candidates[0].factors
    assert history.history and history.calendar is not None and opening.opening is not None
    source, request = acceptance_fixture()
    service = AcceptanceService(storage)
    for record in source.records():
        service.record(record, storage)
    storage.close()

    path = tmp_path / "data"
    with (path / "config.toml").open("rb") as file:
        configuration = tomllib.load(file)
    with sqlite3.connect(path / "trading.sqlite3") as connection:
        identity = connection.execute(
            "SELECT format_id, configuration_version, database_version, instance_id FROM database_identity"
        ).fetchone()
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert DATABASE_VERSION == configuration["database_version"] == 12
    assert configuration["configuration_version"] == CONFIGURATION_VERSION
    assert identity == (FORMAT_ID, CONFIGURATION_VERSION, DATABASE_VERSION, configuration["instance_id"])
    assert tables == {
        "database_identity",
        "configurations",
        "tasks",
        "ledger",
        "pool_days",
        "acceptance_evidence",
        "recovery",
        "market_cache",
        "baostock_quota",
        "scheduler",
    }

    before = {item.name: item.read_bytes() for item in path.iterdir()}
    reopened = SQLiteStorage.open(path)
    try:
        assert reopened.get_task("screen") == task
        assert reopened.acceptance_records() == source.records()
        assert AcceptanceService(reopened).evaluate(request).allowed
    finally:
        reopened.close()
    assert {item.name: item.read_bytes() for item in path.iterdir()} == before


@pytest.mark.parametrize("relabelled", [False, True])
def test_db10_without_scheduler_state_is_preserved_and_rejected_even_if_relabelled(
    tmp_path: Path, relabelled: bool
) -> None:
    _, storage, _, _ = setup(tmp_path, ())
    storage.close()
    directory = tmp_path / "data"
    if not relabelled:
        config = directory / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                f"database_version = {DATABASE_VERSION}", "database_version = 10"
            ),
            encoding="utf-8",
        )
    with sqlite3.connect(directory / "trading.sqlite3") as connection:
        connection.execute("DROP TABLE scheduler")
        if not relabelled:
            connection.execute("UPDATE database_identity SET database_version=10")
    before = {file.name: file.read_bytes() for file in directory.iterdir()}
    with pytest.raises(StorageUnavailable, match="重新初始化"):
        SQLiteStorage.open(directory)
    assert {file.name: file.read_bytes() for file in directory.iterdir()} == before


@pytest.mark.parametrize("old_schema", ["issue_43", "issue_45"])
@pytest.mark.parametrize("toml_database_version,identity_database_version", [(3, 3), (4, 3), (3, 4), (4, 4)])
def test_old_db3_schemas_and_relabelled_pairs_are_rejected_without_changes(
    tmp_path: Path, old_schema: str, toml_database_version: int, identity_database_version: int
) -> None:
    app, storage, _, _ = setup(tmp_path, (factor("volume_ratio", period=2, threshold=2),))
    screen(app)
    if old_schema == "issue_45":
        source, _ = acceptance_fixture()
        for record in source.records():
            AcceptanceService(storage).record(record, storage)
    storage.close()

    path = tmp_path / "data"
    configuration = path / "config.toml"
    configuration.write_text(
        configuration.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", f"database_version = {toml_database_version}"
        ),
        encoding="utf-8",
    )
    with sqlite3.connect(path / "trading.sqlite3") as connection:
        connection.execute("UPDATE database_identity SET database_version=?", (identity_database_version,))
        if old_schema == "issue_43":
            # #43 的 DB3 有完整筛选证据，但尚无 #45 的独立验收表。
            connection.execute("DROP TABLE acceptance_evidence")
        else:
            # #45 的 DB3 有验收表，筛选记录仍只有 #43 扩展前的七个字段。
            payload = json.loads(
                connection.execute("SELECT payload FROM tasks WHERE request_id='screen'").fetchone()[0]
            )
            for candidate in payload[5][1]:
                candidate[2] = [result[:7] for result in candidate[2]]
            connection.execute(
                "UPDATE tasks SET payload=? WHERE request_id='screen'", (json.dumps(payload, ensure_ascii=False),)
            )
    before = {item.name: item.read_bytes() for item in path.iterdir()}
    with pytest.raises(StorageUnavailable, match="保留原目录.*重新初始化"):
        SQLiteStorage.open(path)
    assert {item.name: item.read_bytes() for item in path.iterdir()} == before


@pytest.mark.parametrize("old_schema", ["issue_49", "issue_50"])
@pytest.mark.parametrize("relabelled", [False, True])
def test_both_previous_db7_schemas_are_preserved_and_rejected_even_if_relabelled(
    tmp_path: Path,
    old_schema: str,
    relabelled: bool,
) -> None:
    app, storage, _, _ = setup(tmp_path, (factor("volume_ratio", period=2, threshold=2),))
    screen(app)
    storage.close()
    path = tmp_path / "data"
    version = DATABASE_VERSION if relabelled else 7
    configuration = path / "config.toml"
    configuration.write_text(
        configuration.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", f"database_version = {version}"
        ),
        encoding="utf-8",
    )
    with sqlite3.connect(path / "trading.sqlite3") as connection:
        connection.execute("UPDATE database_identity SET database_version=?", (version,))
        if old_schema == "issue_49":
            connection.execute("DROP TABLE recovery")
        else:
            payload = json.loads(connection.execute("SELECT payload FROM ledger").fetchone()[0])
            connection.execute("UPDATE ledger SET payload=?", (json.dumps(payload[:6], ensure_ascii=False),))
    before = {item.name: item.read_bytes() for item in path.iterdir()}
    with pytest.raises(StorageUnavailable, match="保留原目录.*重新初始化"):
        SQLiteStorage.open(path)
    assert {item.name: item.read_bytes() for item in path.iterdir()} == before
