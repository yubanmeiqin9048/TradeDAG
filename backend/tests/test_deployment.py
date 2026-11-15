import json
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from conftest import OfflineMarketSource
from trading.config import Settings, StartupError
from trading.deployment import initialize_database, open_runtime


def assert_private_paths(paths: list[Path]) -> None:
    if sys.platform != "win32":
        for path in paths:
            assert path.stat().st_mode & 0o077 == 0, path
        return
    powershell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    script = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = "$PSHOME\Modules"
$currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$paths = ConvertFrom-Json $env:TRADING_PERMISSION_PATHS
@($paths | ForEach-Object {
    $acl = Get-Acl -LiteralPath $_
    [pscustomobject]@{
        current_sid = $currentSid
        protected = $acl.AreAccessRulesProtected
        rules = @($acl.GetAccessRules($true, $true,
            [System.Security.Principal.SecurityIdentifier]) | ForEach-Object {
            [pscustomobject]@{
                sid = $_.IdentityReference.Value
                allow = ($_.AccessControlType -eq 'Allow')
                full_control = ($_.FileSystemRights -eq 'FullControl')
            }
        })
    }
}) | ConvertTo-Json -Depth 4 -Compress
"""
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        env={
            **os.environ,
            "TRADING_PERMISSION_PATHS": json.dumps(list(map(str, paths))),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    records = json.loads(result.stdout)
    if isinstance(records, dict):
        records = [records]
    assert len(records) == len(paths)
    for path, record in zip(paths, records, strict=True):
        assert record["protected"], path
        assert record["rules"] == [
            {"sid": record["current_sid"], "allow": True, "full_control": True}
        ], path


def test_first_start_requires_explicit_initialization_and_defaults_to_trading_off(
    tmp_path: Path,
    market_source: OfflineMarketSource,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    with pytest.raises(StartupError, match="初始化"):
        with open_runtime(settings, market_source=market_source):
            pass
    initialize_database(settings)
    with open_runtime(settings, market_source=market_source) as runtime:
        assert runtime.overview()["automation"] == {"buy": False, "sell": False}
        assert runtime.status()["configuration"]["valid"] is True
    with pytest.raises(StartupError, match="已存在"):
        initialize_database(settings)


def test_second_core_process_cannot_open_the_same_data_directory(
    tmp_path: Path,
    market_source: OfflineMarketSource,
) -> None:
    import subprocess
    import sys

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    script = """
import sys
from pathlib import Path
from trading.config import Settings
from trading.deployment import open_runtime
from trading.market_data import SourceError

class Source:
    def query_trade_dates(self, start, end):
        raise SourceError("source_failure", "离线测试")
    def query_history(self, code, start, end):
        return []
    def close(self):
        pass

runtime = open_runtime(Settings(data_dir=Path(sys.argv[1])), market_source=Source())
runtime.__enter__()
print("ready", flush=True)
sys.stdin.readline()
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(settings.data_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        with pytest.raises(StartupError, match="已有核心进程"):
            with open_runtime(settings, market_source=market_source):
                pass
    finally:
        process.communicate("stop\n", timeout=5)
    with open_runtime(settings, market_source=market_source):
        pass


def test_cli_initializes_migrates_and_rejects_non_loopback_without_secrets(
    tmp_path: Path,
    market_source: OfflineMarketSource,
) -> None:
    import os
    import subprocess
    import sys

    env = {**os.environ, "TRADING_DATA_DIR": str(tmp_path / "data")}
    result = subprocess.run(
        [sys.executable, "-m", "trading", "init"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "初始化完成" in result.stdout
    migration = subprocess.run(
        [sys.executable, "-m", "trading", "migrate"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert migration.returncode == 0, migration.stderr
    invalid = subprocess.run(
        [sys.executable, "-m", "trading", "serve"],
        env={**env, "TRADING_HOST": "0.0.0.0", "TRADING_SOURCE_TOKEN": "never-print"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert invalid.returncode != 0
    assert "host" in invalid.stderr
    assert "never-print" not in invalid.stderr + invalid.stdout


def test_startup_rejects_incompatible_database_and_unwritable_data_directory(
    tmp_path: Path,
    market_source: OfflineMarketSource,
) -> None:
    import sqlite3

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    with sqlite3.connect(settings.data_dir / "trading.sqlite3") as connection:
        connection.execute("UPDATE alembic_version SET version_num = 'future-version'")
    with pytest.raises(StartupError, match="版本不兼容"):
        with open_runtime(settings, market_source=market_source):
            pass
    blocked_directory = tmp_path / "not-directory"
    blocked_directory.write_text("existing file", encoding="utf-8")
    with pytest.raises(StartupError, match="不可写"):
        initialize_database(Settings(data_dir=blocked_directory))


def test_bounded_shutdown_retains_directory_until_worker_really_exits(
    tmp_path: Path,
) -> None:
    from threading import Event
    from time import monotonic

    from trading.services import OperationRequest, RequestConflict

    entered, release = Event(), Event()

    class BlockedSource(OfflineMarketSource):
        def query_trade_dates(self, start, end):
            entered.set()
            release.wait(5)
            return super().query_trade_dates(start, end)

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    manager = open_runtime(settings, market_source=BlockedSource())
    runtime = manager.__enter__()
    assert entered.wait(2)
    start = monotonic()
    assert runtime.close(timeout=0.02) is False
    assert monotonic() - start < 0.5
    with pytest.raises(RequestConflict, match="停止"):
        runtime.tasks.submit(
            OperationRequest(request_id="closed", action="status_check"), "manual"
        )
    with pytest.raises(StartupError, match="已有核心进程"):
        with open_runtime(settings, market_source=OfflineMarketSource()):
            pass
    release.set()
    runtime.tasks.wait()
    manager.__exit__(None, None, None)
    with open_runtime(settings, market_source=OfflineMarketSource()):
        pass


def test_consistent_backup_restore_preserves_current_and_blocks_failed_restore(
    tmp_path: Path, market_source: OfflineMarketSource
) -> None:
    import json
    import sqlite3

    from trading.deployment import backup_data, restore_data

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    config = settings.data_dir / "config.toml"
    config.write_text('port = 8123\nsource_token = "local-secret"\n', encoding="utf-8")
    backup = backup_data(settings)
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["database_revision"] == "0010_external_reconciliation"
    assert manifest["config_version"] == 1
    assert "local-secret" not in (backup / "manifest.json").read_text(encoding="utf-8")
    assert_private_paths(
        [
            backup.parent,
            backup,
            *(backup / name for name in manifest["files"]),
            backup / "manifest.json",
        ]
    )
    config.write_text("port = 8234\n", encoding="utf-8")
    with (
        closing(sqlite3.connect(settings.data_dir / "trading.sqlite3")) as connection,
        connection,
    ):
        connection.execute("UPDATE business_settings SET auto_buy=1, auto_sell=1")
    preserved = restore_data(settings, backup)
    assert_private_paths(
        [
            preserved,
            preserved / "config.toml",
            settings.data_dir / "trading.sqlite3",
            config,
        ]
    )
    assert (preserved / "config.toml").read_text(encoding="utf-8") == "port = 8234\n"
    assert config.read_text(encoding="utf-8").startswith("port = 8123")
    with open_runtime(settings, market_source=market_source) as runtime:
        assert runtime.overview()["automation"] == {"buy": False, "sell": False}
        assert "account" in {row["scope"] for row in runtime.orders.view()["pauses"]}
        assert runtime.orders.view()["recoveries"][0]["preserved_backup"] == str(
            preserved
        )
    (backup / "trading.sqlite3").write_bytes(b"broken")
    with pytest.raises(StartupError, match="恢复"):
        restore_data(settings, backup)
    with pytest.raises(StartupError, match="未完成"):
        with open_runtime(settings, market_source=market_source):
            pass
    with pytest.raises(StartupError, match="未完成"):
        initialize_database(settings)


def test_restore_old_backup_requires_detailed_catchup_even_with_same_account_total(
    tmp_path: Path,
) -> None:
    from dataclasses import replace
    from decimal import Decimal

    from test_buying import NOW, SimulatedAccount, SimulatedQuotes, run
    from test_orders import SimulatedTerminal, trading_runtime
    from test_pools import TradingCalendar
    from trading.deployment import backup_data, restore_data
    from trading.orders import RecoveryCatchupRequest, ResumeRequest
    from trading.terminal import TerminalFill

    terminal = SimulatedTerminal()
    with trading_runtime(tmp_path, terminal) as runtime:
        run(runtime, "a", "buy_check", "buy-before")
        settings = runtime.settings
    backup = backup_data(settings)
    terminal.fills = [
        TerminalFill(
            "f-after",
            "0000123",
            "000001",
            NOW.date(),
            200,
            Decimal("1980"),
            Decimal("2"),
            original_order_date=NOW.date(),
        )
    ]
    terminal.orders[0] = replace(
        terminal.orders[0],
        status="cancelled",
        filled_quantity=200,
        filled_amount_yuan=Decimal("1980"),
    )
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        terminal=terminal,
    ) as runtime:
        run(runtime, "", "order_query", "after-fill")
        assert runtime.orders.view()["fills"][0]["quantity"] == 200
    restore_data(settings, backup)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: NOW,
        account_source=SimulatedAccount(),
        quote_source=SimulatedQuotes(),
        terminal=terminal,
    ) as runtime:
        recovery = runtime.orders.view()["recoveries"][0]
        assert recovery["differences"]
        assert (
            runtime.orders.resume(
                ResumeRequest(request_id="too-early", scope="account")
            )["status"]
            == "failed"
        )
        request = RecoveryCatchupRequest(
            request_id="catch-up",
            recovery_id=recovery["recovery_id"],
            confirmed_differences=[
                item["identity"] for item in recovery["differences"]
            ],
            source="逐笔核对保留副本、历史委托与股池份额",
        )
        assert runtime.orders.catch_up(request)["status"] == "failed"
        terminal.history_complete = True
        assert (
            runtime.orders.catch_up(
                request.model_copy(update={"request_id": "complete-history"})
            )["status"]
            == "passed"
        )
        view = runtime.orders.view()
        assert view["orders"][0]["filled_quantity"] == 200
        assert len(view["fills"]) == 1
        assert runtime.selling.view()["positions"][0]["quantity"] == 200
        assert (
            runtime.orders.resume(
                ResumeRequest(request_id="account-resume", scope="account")
            )["status"]
            == "passed"
        )


def test_valid_backup_restores_after_corruption_preserving_forensic_current(
    tmp_path: Path, market_source: OfflineMarketSource
) -> None:
    from trading.deployment import backup_data, restore_data

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    backup = backup_data(settings)
    (settings.data_dir / "trading.sqlite3").write_bytes(b"corrupted current evidence")
    preserved = restore_data(settings, backup)
    assert (preserved / "trading.sqlite3").read_bytes() == b"corrupted current evidence"
    assert_private_paths(
        [
            preserved,
            preserved / "trading.sqlite3",
            preserved / "maintenance.json",
            preserved / "forensic.json",
        ]
    )
    with open_runtime(settings, market_source=market_source) as runtime:
        runtime.tasks.wait()
        record = runtime.orders.view()["recoveries"][0]
        assert record["status"] == "pending"
        assert record["differences"][0]["table"] == "unreadable_current"


def test_migration_backup_failure_prevents_mutation_and_migration_failure_leaves_guard(
    tmp_path: Path, market_source: OfflineMarketSource
) -> None:
    import sqlite3

    from trading.deployment import migrate_database

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    database = settings.data_dir / "trading.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TABLE recovery_records")
        connection.execute("DROP TABLE reconciliation_records")
        connection.execute("UPDATE alembic_version SET version_num='0007_selling'")
    # 文件系统边界故障：备份目录被普通文件占用，不能先开始迁移。
    (settings.data_dir / "backups").write_text("故障注入", encoding="utf-8")
    with pytest.raises(StartupError, match="迁移失败"):
        migrate_database(settings)
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone() == ("0007_selling",)
        connection.execute("CREATE TABLE recovery_records (injected TEXT)")
    (settings.data_dir / "backups").unlink()
    # 合法版本但 DDL 冲突：已完成备份后迁移失败，必须留下 guard。
    with pytest.raises(StartupError, match="迁移失败"):
        migrate_database(settings)
    assert list((settings.data_dir / "backups").glob("before-migrate-*/manifest.json"))
    assert (settings.data_dir / "maintenance.json").is_file()
    assert_private_paths([settings.data_dir / "maintenance.json"])
    with pytest.raises(StartupError, match="未完成"):
        with open_runtime(settings, market_source=market_source):
            pass


def test_daemon_worker_does_not_hold_interpreter_exit_for_stuck_source(
    tmp_path: Path,
) -> None:
    import subprocess
    import sys

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    script = """
from pathlib import Path
from threading import Event
import sys
from trading.config import Settings
from trading.deployment import open_runtime
class Source:
    def query_trade_dates(self, start, end):
        Event().wait()
    def query_history(self, code, start, end):
        return []
    def close(self):
        pass
manager = open_runtime(Settings(data_dir=Path(sys.argv[1])), market_source=Source())
runtime = manager.__enter__()
assert runtime.close(timeout=0.01) is False
print('bounded', flush=True)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(settings.data_dir)],
        capture_output=True,
        text=True,
        timeout=3,
    )
    assert result.returncode == 0 and result.stdout.strip() == "bounded"


def test_maintenance_guard_is_flushed_with_a_writable_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading.backups import write_guard

    fsync = os.fsync
    synced = []

    def sync(descriptor: int) -> None:
        # 零字节写入不会改变内容，但在只读句柄上会失败。
        os.write(descriptor, b"")
        synced.append(
            json.loads((tmp_path / "maintenance.json").read_text(encoding="utf-8"))
        )
        fsync(descriptor)

    monkeypatch.setattr("trading.backups.os.fsync", sync)
    write_guard(tmp_path, "restore")
    assert len(synced) == 1
    assert synced[0]["operation"] == "restore"
    assert_private_paths([tmp_path / "maintenance.json"])


def test_backup_permission_failure_stops_before_copying_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trading.deployment import backup_data

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    config = settings.data_dir / "config.toml"
    config.write_text('source_token = "local-secret"\n', encoding="utf-8")

    def deny(path: Path) -> None:
        raise PermissionError("权限设置失败")

    monkeypatch.setattr("trading.backups.restrict_to_current_user", deny)
    with pytest.raises(StartupError, match="权限") as error:
        backup_data(settings)
    assert "local-secret" not in str(error.value)
    assert not list((settings.data_dir / "backups").rglob("config.toml"))
    assert not list((settings.data_dir / "backups").rglob("trading.sqlite3"))
