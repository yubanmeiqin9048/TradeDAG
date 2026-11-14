from pathlib import Path

import pytest
from conftest import OfflineMarketSource
from trading.config import Settings, StartupError
from trading.deployment import initialize_database, open_runtime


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
