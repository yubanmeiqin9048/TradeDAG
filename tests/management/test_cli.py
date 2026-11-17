"""
源码 CLI 的进程、配置端口和退出码行为，仅使用隔离目录。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import load_configuration
from cli import main


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    """
    从仓库根启动源码命令，不继承旧 TRADING_* 别名。
    """
    return subprocess.run(
        [sys.executable, "-m", "cli", *args],
        cwd=Path(__file__).resolve().parents[2],
        env={
            **{key: value for key, value in os.environ.items() if not key.startswith("TRADING_")},
            "PYTHONIOENCODING": "utf-8",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )


def test_cli_initialization_help_and_errors_keep_shape_exit_codes_and_no_secrets(tmp_path: Path) -> None:
    initialized = run_cli("init", "--data-dir", str(tmp_path))
    assert initialized.returncode == 0 and "初始化完成" in initialized.stdout
    config = load_configuration(tmp_path, environment={})
    assert config.host == "127.0.0.1" and config.port == 8765 and not config.terminal.configured
    assert config.market.host is None and config.market.port is None
    assert run_cli("init", "--data-dir", str(tmp_path)).returncode == 1
    help_result = run_cli("--help")
    assert help_result.returncode == 0 and "停机备份或恢复" in help_result.stdout
    assert "--config" in help_result.stdout and "--backup" in help_result.stdout
    illegal = run_cli("serve", "--host", "0.0.0.0", "--data-dir", str(tmp_path))
    assert illegal.returncode == 1 and "仅允许" in illegal.stderr
    bad_argument = run_cli("serve", "--unknown", "secret-value")
    assert bad_argument.returncode == 2 and "secret-value" not in bad_argument.stderr
    assert run_cli("restore", "--data-dir", str(tmp_path)).returncode == 1
    assert run_cli("backup", "--data-dir", str(tmp_path)).returncode == 0


def test_program_port_is_loaded_and_non_loopback_file_rejected(tmp_path: Path) -> None:
    assert main(["init", "--data-dir", str(tmp_path)]) == 0
    path = tmp_path / "config.toml"
    path.write_text(path.read_text(encoding="utf-8").replace("port = 8765", "port = 9876"), encoding="utf-8")
    assert load_configuration(tmp_path, environment={}).port == 9876
    path.write_text(
        path.read_text(encoding="utf-8").replace('host = "127.0.0.1"', 'host = "0.0.0.0"', 1), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="仅允许"):
        load_configuration(tmp_path, environment={})
    assert main(["serve", "--data-dir", str(tmp_path)]) == 1
