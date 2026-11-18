"""
从独立工作目录运行 Windows 源码脚本，不使用真实账户或业务目录。
"""

import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from venv import EnvBuilder

import pytest


def test_retired_module_cannot_run() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "cli", "--help"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0


@pytest.mark.parametrize("legacy", ["init", "serve", "backup", "restore", "migrate", "--config", "--host", "--port"])
def test_source_entry_rejects_legacy_arguments_before_opening_data(tmp_path: Path, legacy: str) -> None:
    directory = tmp_path / "isolated data"
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "main.py", "--data-dir", str(directory), legacy, "argument-value"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert result.returncode == 2 and "参数非法" in result.stderr and "argument-value" not in result.stderr
    assert not directory.exists()


def test_source_launcher_checks_existing_venv_and_forwards_data_directory(tmp_path: Path) -> None:
    source = tmp_path / "source checkout"
    source.mkdir()
    launcher = source / "start-trading.cmd"
    shutil.copyfile(Path(__file__).resolve().parents[2] / launcher.name, launcher)
    (source / "main.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "assert sys.argv[1] == '--data-dir'\n"
        "Path(sys.argv[2]).mkdir()\n"
        "raise SystemExit(17)\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "isolated data"

    def launch() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["cmd.exe", "/d", "/c", "call", str(launcher), "--data-dir", str(data_dir)],
            cwd=tmp_path,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )

    missing_venv = launch()
    assert missing_venv.returncode == 1 and ".venv" in missing_venv.stdout
    assert not data_dir.exists()

    venv = source / ".venv"
    EnvBuilder(with_pip=False).create(venv)
    missing_deps = launch()
    assert missing_deps.returncode == 1 and "依赖" in missing_deps.stdout
    assert not data_dir.exists()

    packages = sysconfig.get_path("purelib")
    (venv / "Lib" / "site-packages" / "project-test.pth").write_text(
        f"import site; site.addsitedir({packages!r})\n", encoding="utf-8"
    )
    ready = launch()
    assert ready.returncode == 17, (ready.stdout, ready.stderr)
    assert data_dir.is_dir()
