"""
通过停机 CLI 和重开存储验证精确历史格式，夹具只修改隔离副本。
"""

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from cli import main
from contracts.core import OperationAction, OperationRequest, OperationTrigger
from contracts.errors import StorageUnavailable
from contracts.management import AutomationChange, AutomationSettings, CommandResult
from contracts.market import CalendarDayStatus
from contracts.recovery import AutomaticAuthorization, SideAuthorization
from contracts.scheduler import ScheduledTrigger, SchedulerAudit, SchedulerState, TimePause
from contracts.storage import CommitOutcome
from storage.config import DATABASE_VERSION
from storage.sqlite.backups import validate_backup
from storage.sqlite.repositories import SQLiteStorage
from tests.app.test_configuration import configuration_text
from tests.core.test_buying import buying_scenario


def historical_directory(tmp_path: Path, layout: str) -> tuple[Path, SchedulerState]:
    """
    在独立 SQLite 夹具构造每版固定表与嵌套记录，不调用产品迁移构造预期。
    """
    scenario, storage = buying_scenario(tmp_path)
    scenario.application().submit(OperationRequest("old-task", "pool-1"))
    state = SchedulerState(
        AutomationSettings(7, False),
        (
            TimePause("clock", scenario.clock.now(), "旧时钟暂停"),
            TimePause("calendar", scenario.clock.now(), "旧日历暂停"),
        ),
        5,
        (
            ScheduledTrigger(
                OperationRequest("admitted", "pool-1", OperationAction.POOL_POLL, OperationTrigger.AUTOMATIC),
                scenario.clock.now(),
                1,
                3,
                4,
            ),
        ),
        (
            SchedulerAudit(
                AutomationChange("closed", "buy", False), CommandResult("passed", "旧授权审计"), scenario.clock.now()
            ),
        ),
    )
    with storage.transaction() as transaction:
        transaction.put_scheduler(state)
        recovery = transaction.get_recovery()
        transaction.put_recovery(
            replace(
                recovery, authorization=AutomaticAuthorization(SideAuthorization(True, 3), SideAuthorization(True, 8))
            )
        )
        assert transaction.commit() == CommitOutcome.COMMITTED
    storage.close()
    version = DATABASE_VERSION if layout == "current" else int(layout.split("-")[0])
    scheduler = layout in ("11-53", "12", "current")
    recovery_v2 = layout in ("11-54", "12", "current")
    directory = tmp_path / "data"
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        connection.execute("UPDATE database_identity SET database_version=?", (version,))
        if not scheduler:
            connection.execute("DROP TABLE scheduler")
        if not recovery_v2:
            payload = json.loads(connection.execute("SELECT payload FROM recovery").fetchone()[0])
            del payload["recovery_version"]
            connection.execute("UPDATE recovery SET payload=?", (json.dumps(payload),))
        if version in (8, 9):
            for pool_id, payload in connection.execute("SELECT pool_id,payload FROM configurations").fetchall():
                connection.execute(
                    "UPDATE configurations SET payload=? WHERE pool_id=?",
                    (json.dumps(json.loads(payload)[:9]), pool_id),
                )
            for sequence, payload in connection.execute("SELECT sequence,payload FROM tasks").fetchall():
                task = json.loads(payload)[:15]
                task[0] = task[0][:6]
                task[2] = task[2][:9]
                connection.execute("UPDATE tasks SET payload=? WHERE sequence=?", (json.dumps(task), sequence))
        if version == 8:
            connection.execute("DROP TABLE market_cache")
            connection.execute("DROP TABLE baostock_quota")
    config = directory / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", f"database_version = {version}"
        )
        + configuration_text(),
        encoding="utf-8",
    )
    return directory, state if scheduler else SchedulerState()


@pytest.mark.parametrize("layout", ["8", "9", "10", "11-53", "11-54", "12"])
def test_exact_history_backup_migrate_restore_roundtrip(tmp_path: Path, layout: str) -> None:
    directory, scheduler = historical_directory(tmp_path, layout)
    original = (directory / "trading.sqlite3").read_bytes(), (directory / "config.toml").read_bytes()
    backup = tmp_path / "backup"
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    assert main(["migrate", "--data-dir", str(directory)]) == 0
    storage = SQLiteStorage.open(directory)
    task, ledger = storage.get_task("old-task"), storage.get_ledger()
    with storage.transaction() as transaction:
        assert transaction.get_scheduler() == scheduler
    assert storage.get_recovery().authorization.buy.generation == 3
    assert storage.get_recovery().authorization.sell.generation == 8
    storage.close()
    assert (backup / "config.toml").read_bytes() == original[1]
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    reopened = SQLiteStorage.open(directory)
    try:
        assert reopened.get_task("old-task") == task
        assert replace(reopened.get_ledger(), pauses=ledger.pauses) == ledger
        with reopened.transaction() as transaction:
            assert transaction.get_scheduler() == scheduler
        authorization = reopened.get_recovery().authorization
        assert not authorization.buy.enabled and not authorization.sell.enabled
        assert (authorization.buy.generation, authorization.sell.generation) == (3, 8)
    finally:
        reopened.close()


@pytest.mark.parametrize("layout", ["9", "10", "11-53", "11-54", "12"])
def test_legacy_calendar_conflict_payload_survives_backup_migrate_restore(tmp_path: Path, layout: str) -> None:
    directory, _ = historical_directory(tmp_path, layout)
    payload = json.dumps(
        {
            "exchange": "SZ",
            "start": "2026-11-16",
            "end": "2026-11-16",
            "status": "unavailable",
            "calendar_basis": "上交所来源共用 A 股日历",
            "issues": [],
            "days": [{"trading_date": "2026-11-16", "is_trading_day": None, "reason": "日历来源冲突", "evidence": []}],
        },
        ensure_ascii=False,
    )
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        connection.execute(
            "INSERT INTO market_cache VALUES (?, ?, ?)",
            (
                "calendar",
                json.dumps(["SZ", "2026-11-16", "2026-11-16"]),
                payload,
            ),
        )
        connection.execute("INSERT INTO market_cache VALUES (?, ?, ?)", ("calendar_day", "2026-11-16", payload))
    backup = tmp_path / "legacy-backup"
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    assert main(["migrate", "--data-dir", str(directory)]) == 0
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    storage = SQLiteStorage.open(directory)
    try:
        assert storage.read_market_cache().calendar_days[0].status == CalendarDayStatus.CONFLICT
        assert storage.read_market_cache().calendars[0].days[0].status == CalendarDayStatus.CONFLICT
    finally:
        storage.close()


@pytest.mark.parametrize(
    "fault",
    [
        "11-both",
        "11-neither",
        "10-scheduler",
        "10-v2",
        "12-no-scheduler",
        "12-old-recovery",
        "scheduler-extra",
        "scheduler-bad-audit",
        "task-history",
        "configuration-history",
        "generation-bool",
        "epoch-float",
        "scheduler-column-type",
        "scheduler-primary-key",
        "task-unique",
    ],
)
def test_false_labels_and_nested_contracts_refuse_all_maintenance_before_mutation(tmp_path: Path, fault: str) -> None:
    directory, _ = historical_directory(tmp_path, "12")
    version = 11 if fault.startswith("11-") else 10 if fault.startswith("10-") else 12
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        connection.execute("UPDATE database_identity SET database_version=?", (version,))
        if fault in ("11-neither", "10-v2", "12-no-scheduler"):
            connection.execute("DROP TABLE scheduler")
        if fault in ("11-neither", "10-scheduler", "12-old-recovery"):
            payload = json.loads(connection.execute("SELECT payload FROM recovery").fetchone()[0])
            del payload["recovery_version"]
            connection.execute("UPDATE recovery SET payload=?", (json.dumps(payload),))
        if fault in ("scheduler-extra", "scheduler-bad-audit"):
            payload = json.loads(connection.execute("SELECT payload FROM scheduler").fetchone()[0])
            if fault == "scheduler-extra":
                payload["admissions"][0].append("extra")
            else:
                payload["audits"][0][1][1] = "invalid"
            connection.execute("UPDATE scheduler SET payload=?", (json.dumps(payload),))
        if fault == "task-history":
            payload = json.loads(connection.execute("SELECT payload FROM tasks").fetchone()[0])
            payload[2][10] = [[1, None, {"invalid": "history"}]]
            connection.execute("UPDATE tasks SET payload=?", (json.dumps(payload),))
        if fault == "configuration-history":
            payload = json.loads(connection.execute("SELECT payload FROM configurations").fetchone()[0])
            payload[10] = [[1, None, {"invalid": "history"}]]
            connection.execute("UPDATE configurations SET payload=?", (json.dumps(payload),))
        if fault == "generation-bool":
            payload = json.loads(connection.execute("SELECT payload FROM recovery").fetchone()[0])
            payload["authorization"][0][1] = True
            connection.execute("UPDATE recovery SET payload=?", (json.dumps(payload),))
        if fault == "epoch-float":
            payload = json.loads(connection.execute("SELECT payload FROM scheduler").fetchone()[0])
            payload["epoch"] = 5.0
            connection.execute("UPDATE scheduler SET payload=?", (json.dumps(payload),))
        if fault in ("scheduler-column-type", "scheduler-primary-key"):
            connection.execute("ALTER TABLE scheduler RENAME TO old_scheduler")
            connection.execute(
                "CREATE TABLE scheduler (id INTEGER NOT NULL PRIMARY KEY, payload BLOB NOT NULL)"
                if fault == "scheduler-column-type"
                else "CREATE TABLE scheduler (id INTEGER NOT NULL, payload TEXT NOT NULL)"
            )
            connection.execute("INSERT INTO scheduler SELECT * FROM old_scheduler")
            connection.execute("DROP TABLE old_scheduler")
        if fault == "task-unique":
            connection.execute("ALTER TABLE tasks RENAME TO old_tasks")
            connection.execute(
                "CREATE TABLE tasks (sequence INTEGER NOT NULL PRIMARY KEY, request_id VARCHAR NOT NULL, operation_id VARCHAR NOT NULL, plan_id VARCHAR, order_id VARCHAR, payload TEXT NOT NULL)"
            )
            connection.execute("INSERT INTO tasks SELECT * FROM old_tasks")
            connection.execute("DROP TABLE old_tasks")
    config = directory / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", f"database_version = {version}"
        ),
        encoding="utf-8",
    )
    original = (directory / "trading.sqlite3").read_bytes(), config.read_bytes()
    with pytest.raises(StorageUnavailable):
        SQLiteStorage.open(directory)
    assert main(["backup", "--data-dir", str(directory), "--backup", str(tmp_path / "bad-backup")]) == 1
    assert main(["migrate", "--data-dir", str(directory)]) == 1
    assert ((directory / "trading.sqlite3").read_bytes(), config.read_bytes()) == original
    assert not list(directory.glob("maintenance-*"))


def test_restore_retains_newer_generations_time_pauses_and_append_only_scheduler_facts(tmp_path: Path) -> None:
    directory, prior = historical_directory(tmp_path, "current")
    backup = tmp_path / "backup"
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    storage = SQLiteStorage.open(directory)
    current = replace(
        prior,
        epoch=8,
        admissions=(
            *prior.admissions,
            replace(
                prior.admissions[0], request=replace(prior.admissions[0].request, request_id="new-admission"), epoch=7
            ),
        ),
        audits=(*prior.audits, replace(prior.audits[0], request=AutomationChange("new-audit", "sell", False))),
    )
    with storage.transaction() as transaction:
        transaction.put_scheduler(current)
        state = transaction.get_recovery()
        transaction.put_recovery(
            replace(
                state, authorization=AutomaticAuthorization(SideAuthorization(True, 9), SideAuthorization(False, 12))
            )
        )
        assert transaction.commit() == CommitOutcome.COMMITTED
    storage.close()
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    reopened = SQLiteStorage.open(directory)
    try:
        with reopened.transaction() as transaction:
            assert transaction.get_scheduler() == current
        state = reopened.get_recovery()
        assert (state.authorization.buy.generation, state.authorization.sell.generation) == (9, 12)
        assert not state.authorization.buy.enabled and not state.authorization.sell.enabled
    finally:
        reopened.close()


@pytest.mark.parametrize("fault", ["both-v11", "neither-v11", "mixed-columns", "recovery-v1"])
def test_false_backup_identity_refuses_restore_even_with_rehashed_manifest(tmp_path: Path, fault: str) -> None:
    directory, _ = historical_directory(tmp_path, "12")
    backup = tmp_path / "backup"
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    with closing(sqlite3.connect(backup / "trading.sqlite3")) as connection, connection:
        if fault in ("both-v11", "neither-v11"):
            connection.execute("UPDATE database_identity SET database_version=11")
        if fault == "neither-v11":
            connection.execute("DROP TABLE scheduler")
        if fault in ("neither-v11", "recovery-v1"):
            payload = json.loads(connection.execute("SELECT payload FROM recovery").fetchone()[0])
            del payload["recovery_version"]
            connection.execute("UPDATE recovery SET payload=?", (json.dumps(payload),))
        if fault == "mixed-columns":
            connection.execute("ALTER TABLE scheduler ADD COLUMN unrelated TEXT")
    if fault in ("both-v11", "neither-v11"):
        config = backup / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace("database_version = 12", "database_version = 11"),
            encoding="utf-8",
        )
    manifest_path = backup / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["database_version"] = 11 if fault in ("both-v11", "neither-v11") else 12
    for name in ("config.toml", "trading.sqlite3"):
        data = (backup / name).read_bytes()
        manifest["files"][name] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(StorageUnavailable):
        validate_backup(backup)
    original = (directory / "trading.sqlite3").read_bytes(), (directory / "config.toml").read_bytes()
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 1
    assert ((directory / "trading.sqlite3").read_bytes(), (directory / "config.toml").read_bytes()) == original
    with pytest.raises(StorageUnavailable, match="未完成"):
        SQLiteStorage.open(directory)


def test_restore_conflicting_scheduler_identity_keeps_current_pair_and_guard(tmp_path: Path) -> None:
    directory, _ = historical_directory(tmp_path, "12")
    backup = tmp_path / "backup"
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    # 独立模拟同一实例不同分叉，普通交易事务不允许改写原审计。
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        payload = json.loads(connection.execute("SELECT payload FROM scheduler").fetchone()[0])
        payload["audits"][0][3] = "分叉审计"
        connection.execute("UPDATE scheduler SET payload=?", (json.dumps(payload),))
    original = (directory / "trading.sqlite3").read_bytes(), (directory / "config.toml").read_bytes()
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 1
    assert ((directory / "trading.sqlite3").read_bytes(), (directory / "config.toml").read_bytes()) == original
    with pytest.raises(StorageUnavailable, match="未完成"):
        SQLiteStorage.open(directory)
