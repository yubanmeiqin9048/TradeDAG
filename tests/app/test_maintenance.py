"""
停机 CLI 与重开存储的维护边界，全部使用隔离数据目录。
"""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from app.data_directory import DataDirectory
from app.permissions import restrict_to_current_user
from cli import main
from contracts.errors import StorageUnavailable
from storage.config import DATABASE_VERSION
from storage.sqlite.repositories import SQLiteStorage


def test_cli_backup_restore_keeps_configuration_and_requires_catch_up(tmp_path: Path) -> None:
    directory, backup = tmp_path / "data", tmp_path / "backup"
    assert main(["init", "--data-dir", str(directory)]) == 0
    original = (directory / "config.toml").read_bytes()
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    (directory / "config.toml").write_bytes(original.replace(b"8765", b"8766"))
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    storage = SQLiteStorage.open(directory)
    try:
        assert (directory / "config.toml").read_bytes() == original
        assert storage.get_recovery().sources[0].trusted
        assert storage.get_recovery().sources[0].status == "failed"
        assert storage.get_ledger().pauses
        assert not storage.get_recovery().authorization.buy.enabled
        assert not storage.get_recovery().authorization.sell.enabled
    finally:
        storage.close()


@pytest.mark.parametrize("version", [8, 9, 10])
def test_explicit_new_format_migration_converts_records_and_preserves_original(tmp_path: Path, version: int) -> None:
    directory = tmp_path / "data"
    assert main(["init", "--data-dir", str(directory)]) == 0
    # 独立历史格式夹具来自 DB8/9 的九项配置与 DB10 的旧恢复映射。
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        connection.execute("UPDATE database_identity SET database_version=?", (version,))
        connection.execute("DROP TABLE scheduler")
        payload = json.loads(connection.execute("SELECT payload FROM recovery").fetchone()[0])
        del payload["recovery_version"]
        connection.execute("UPDATE recovery SET payload=?", (json.dumps(payload),))
        if version < 10:
            config = json.loads(connection.execute("SELECT payload FROM configurations").fetchone()[0])
            connection.execute("UPDATE configurations SET payload=?", (json.dumps(config[:9]),))
        if version == 8:
            connection.execute("DROP TABLE market_cache")
            connection.execute("DROP TABLE baostock_quota")
    config_path = directory / "config.toml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", f"database_version = {version}"
        ),
        encoding="utf-8",
    )
    with pytest.raises(StorageUnavailable):
        SQLiteStorage.open(directory)
    assert main(["migrate", "--data-dir", str(directory)]) == 0
    storage = SQLiteStorage.open(directory)
    try:
        assert storage.get_recovery().sources == ()
        assert storage.read_market_cache().histories == ()
        preserved = next(directory.glob("maintenance-*/before-migrate/trading.sqlite3"))
        with closing(sqlite3.connect(preserved)) as connection:
            assert connection.execute("SELECT database_version FROM database_identity").fetchone() == (version,)
    finally:
        storage.close()


def test_permission_failure_precedes_backup_copy_and_restore_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    directory, backup = tmp_path / "data", tmp_path / "backup"
    assert main(["init", "--data-dir", str(directory)]) == 0
    original = (directory / "trading.sqlite3").read_bytes()

    def deny(path: Path) -> None:
        if path == backup:
            raise OSError("isolated-secret")
        restrict_to_current_user(path)

    monkeypatch.setattr("app.maintenance.restrict_to_current_user", deny)
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 1
    assert not (backup / "config.toml").exists()
    assert not (backup / "trading.sqlite3").exists()
    assert (directory / "trading.sqlite3").read_bytes() == original
    assert "isolated-secret" not in capsys.readouterr().err


def test_forced_exit_between_database_and_configuration_keeps_guard_and_lock_boundary(tmp_path: Path) -> None:
    directory, backup = tmp_path / "data", tmp_path / "backup"
    assert main(["init", "--data-dir", str(directory)]) == 0
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    config_path = directory / "config.toml"
    config_path.write_bytes(config_path.read_bytes().replace(b"8765", b"8766"))
    script = """
import os, sys
from pathlib import Path
from cli import main
real = os.replace
def replace(source, destination):
    real(source, destination)
    if Path(destination).name == 'trading.sqlite3':
        os._exit(23)
os.replace = replace
main(['restore', '--data-dir', sys.argv[1], '--backup', sys.argv[2]])
"""
    process = subprocess.run(
        [sys.executable, "-c", script, str(directory), str(backup)], timeout=10, capture_output=True, check=False
    )
    assert process.returncode == 23
    guard = json.loads((directory / "maintenance.json").read_text(encoding="utf-8"))
    original_guard = (directory / "maintenance.json").read_bytes()
    assert guard["operation"] == "restore" and set(guard["pair"]) == {"config.toml", "trading.sqlite3"}
    assert b"8766" in config_path.read_bytes()
    with pytest.raises(StorageUnavailable, match="未完成"):
        SQLiteStorage.open(directory)
    assert main(["init", "--data-dir", str(directory)]) == 1
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    assert b"8765" in config_path.read_bytes()
    assert any(
        path.read_bytes() == original_guard for path in directory.glob("maintenance-*/original-maintenance.json")
    )


def test_bad_backup_preserves_current_bytes_and_blocks_open_and_init(tmp_path: Path) -> None:
    directory, backup = tmp_path / "data", tmp_path / "backup"
    assert main(["init", "--data-dir", str(directory)]) == 0
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    original = (directory / "trading.sqlite3").read_bytes()
    (backup / "trading.sqlite3").write_bytes(b"broken")
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 1
    assert (directory / "trading.sqlite3").read_bytes() == original
    with pytest.raises(StorageUnavailable, match="未完成"):
        SQLiteStorage.open(directory)
    assert main(["init", "--data-dir", str(directory)]) == 1


@pytest.mark.parametrize("fault", ["format", "version", "extra", "missing", "hash", "size", "instance"])
def test_exact_manifest_rejects_mismatches_without_covering_current(tmp_path: Path, fault: str) -> None:
    directory, backup = tmp_path / "data", tmp_path / "backup"
    assert main(["init", "--data-dir", str(directory)]) == 0
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    manifest_path = backup / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if fault == "format":
        manifest["format"] = 1
    elif fault == "version":
        manifest["database_version"] = 999
    elif fault == "extra":
        (backup / "extra.txt").write_text("extra", encoding="utf-8")
    elif fault == "missing":
        del manifest["files"]["config.toml"]
    elif fault == "instance":
        manifest["instance_id"] = "wrong"
    else:
        manifest["files"]["config.toml"]["sha256" if fault == "hash" else "size"] = (
            "0" * 64 if fault == "hash" else True
        )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    original = (directory / "trading.sqlite3").read_bytes(), (directory / "config.toml").read_bytes()
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 1
    assert ((directory / "trading.sqlite3").read_bytes(), (directory / "config.toml").read_bytes()) == original


def test_second_process_maintenance_cannot_enter_held_runtime_directory(tmp_path: Path) -> None:
    directory, backup = tmp_path / "data", tmp_path / "backup"
    assert main(["init", "--data-dir", str(directory)]) == 0
    with DataDirectory(directory):
        process = subprocess.run(
            [sys.executable, "-m", "cli", "backup", "--data-dir", str(directory), "--backup", str(backup)],
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert process.returncode == 1
        assert not backup.exists()


def test_initialization_forced_exit_before_configuration_blocks_ordinary_open(tmp_path: Path) -> None:
    directory = tmp_path / "data"
    script = """
import os, sys
from pathlib import Path
from cli import main
real = Path.open
def opened(path, *args, **kwargs):
    if path.name == 'config.toml' and args and args[0] == 'x':
        os._exit(24)
    return real(path, *args, **kwargs)
Path.open = opened
main(['init', '--data-dir', sys.argv[1]])
"""
    process = subprocess.run(
        [sys.executable, "-c", script, str(directory)], capture_output=True, timeout=10, check=False
    )
    assert process.returncode == 24
    assert (directory / "trading.sqlite3").is_file()
    with pytest.raises(StorageUnavailable, match="未完成"):
        SQLiteStorage.open(directory)
    assert main(["init", "--data-dir", str(directory)]) == 1


@pytest.mark.parametrize("fault", ["wrong_label", "nested_config", "extra_table", "task_nested"])
def test_migration_rejects_false_version_and_bad_nested_records_before_changes(tmp_path: Path, fault: str) -> None:
    from contracts.core import OperationRequest
    from tests.app.test_configuration import configuration_text
    from tests.core.test_buying import buying_scenario

    scenario, storage = buying_scenario(tmp_path)
    scenario.application().submit(OperationRequest("old-task", "pool-1"))
    storage.close()
    directory = tmp_path / "data"
    config_path = directory / "config.toml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", "database_version = 9"
        )
        + configuration_text(),
        encoding="utf-8",
    )
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        connection.execute("UPDATE database_identity SET database_version=9")
        connection.execute("DROP TABLE scheduler")
        if fault != "wrong_label":
            recovery = json.loads(connection.execute("SELECT payload FROM recovery").fetchone()[0])
            del recovery["recovery_version"]
            connection.execute("UPDATE recovery SET payload=?", (json.dumps(recovery),))
            config = json.loads(connection.execute("SELECT payload FROM configurations").fetchone()[0])[:9]
            if fault == "nested_config":
                config[8]["buying"]["budget_yuan"] = "invalid"
            connection.execute("UPDATE configurations SET payload=?", (json.dumps(config),))
            task = json.loads(connection.execute("SELECT payload FROM tasks").fetchone()[0])[:15]
            task[0] = task[0][:6]
            task[2] = task[2][:9]
            if fault == "task_nested":
                task[2][5].append(["bad-factor"])
            connection.execute("UPDATE tasks SET payload=?", (json.dumps(task),))
            if fault == "extra_table":
                connection.execute("CREATE TABLE scheduler_state(id INTEGER, payload TEXT)")
    original = (directory / "trading.sqlite3").read_bytes(), config_path.read_bytes()
    assert main(["migrate", "--data-dir", str(directory)]) == 1
    assert ((directory / "trading.sqlite3").read_bytes(), config_path.read_bytes()) == original
    assert not list(directory.glob("maintenance-*"))


def test_db9_migration_converts_task_snapshot_and_keeps_bad_audit_side_and_raw_status(tmp_path: Path) -> None:
    from dataclasses import replace

    from contracts.common import Side
    from tests.app.test_configuration import configuration_text
    from tests.core.test_external_reconciliation import external_fill, external_scenario, request_for

    scenario, storage, app = external_scenario(tmp_path)
    bad = replace(external_fill(scenario, "bad-side", 100), side=None)
    raw_order = replace(scenario.terminal.result.orders[0], status="raw-invalid-status")
    scenario.terminal.result = replace(
        scenario.terminal.result, fills=(*scenario.terminal.result.fills, bad), orders=(raw_order,)
    )
    audit = app.reconcile_external(request_for(scenario, "bad", (replace(bad, side=Side.BUY),)))
    assert audit.status == "failed"
    task = storage.get_task("system-buy")
    ledger, recovery = storage.get_ledger(), storage.get_recovery()
    storage.close()
    directory = tmp_path / "data"
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        connection.execute("UPDATE database_identity SET database_version=9")
        connection.execute("DROP TABLE scheduler")
        for pool_id, payload in connection.execute("SELECT pool_id,payload FROM configurations").fetchall():
            connection.execute(
                "UPDATE configurations SET payload=? WHERE pool_id=?", (json.dumps(json.loads(payload)[:9]), pool_id)
            )
        for sequence, payload in connection.execute("SELECT sequence,payload FROM tasks").fetchall():
            old = json.loads(payload)[:15]
            old[0] = old[0][:6]
            old[2] = old[2][:9]
            connection.execute("UPDATE tasks SET payload=? WHERE sequence=?", (json.dumps(old), sequence))
        old_recovery = json.loads(connection.execute("SELECT payload FROM recovery").fetchone()[0])
        del old_recovery["recovery_version"]
        connection.execute("UPDATE recovery SET payload=?", (json.dumps(old_recovery),))
    config_path = directory / "config.toml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", "database_version = 9"
        )
        + configuration_text(),
        encoding="utf-8",
    )
    assert main(["migrate", "--data-dir", str(directory)]) == 0
    reopened = SQLiteStorage.open(directory)
    try:
        assert reopened.get_task("system-buy") == task
        assert reopened.get_ledger() == ledger
        assert reopened.get_recovery() == recovery
        observation = reopened.get_recovery().audits[-1].observation
        assert observation is not None and observation.result is not None
        assert observation.result.fills[-1].side is None
        assert observation.result.orders[0].status == "raw-invalid-status"
    finally:
        reopened.close()


def test_backup_staging_and_forensic_have_current_user_only_permissions(tmp_path: Path) -> None:
    directory, backup = tmp_path / "data", tmp_path / "backup"
    assert main(["init", "--data-dir", str(directory)]) == 0
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    (directory / "trading.sqlite3").write_bytes(b"forensic-private")
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    paths = [
        directory,
        *backup.rglob("*"),
        backup,
        *directory.glob("maintenance-*"),
        *directory.glob("maintenance-*/*"),
        *directory.glob("maintenance-*/*/*"),
        directory / "config.toml",
        directory / "trading.sqlite3",
    ]
    if os.name != "nt":
        assert all(path.stat().st_mode & 0o077 == 0 for path in paths)
        return
    powershell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = "$PSHOME\Modules"
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$paths = ConvertFrom-Json $env:MAINTENANCE_PERMISSION_PATHS
@($paths | ForEach-Object {
  $acl = Get-Acl -LiteralPath $_
  [pscustomobject]@{
    expected = $sid
    protected = $acl.AreAccessRulesProtected
    rules = @($acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | ForEach-Object {
      [pscustomobject]@{ sid=$_.IdentityReference.Value; allow=($_.AccessControlType -eq 'Allow'); full=($_.FileSystemRights -eq 'FullControl') }
    })
  }
}) | ConvertTo-Json -Depth 4 -Compress
"""
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "MAINTENANCE_PERMISSION_PATHS": json.dumps(list(map(str, paths)))},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0
    records = json.loads(result.stdout)
    assert len(records) == len(paths)
    for record in records:
        assert record["rules"] == [{"sid": record["expected"], "allow": True, "full": True}]


def test_corrupt_current_is_preserved_as_private_original_bytes(tmp_path: Path) -> None:
    directory, backup = tmp_path / "data", tmp_path / "backup"
    assert main(["init", "--data-dir", str(directory)]) == 0
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    (directory / "trading.sqlite3").write_bytes(b"original corrupt bytes")
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    storage = SQLiteStorage.open(directory)
    try:
        source = storage.get_recovery().sources[-1]
        preserved = directory / source.preserved_id
        assert (preserved / "trading.sqlite3").read_bytes() == b"original corrupt bytes"
        assert json.loads((preserved / "forensic.json").read_text(encoding="utf-8"))["restorable"] is False
        assert source.differences[0].table == "unreadable_current"
        if os.name != "nt":
            assert preserved.stat().st_mode & 0o777 == 0o700
    finally:
        storage.close()
