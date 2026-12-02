"""
从独立工作目录运行 Windows 源码脚本，不使用真实账户或业务目录。
"""

import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from venv import EnvBuilder

import pytest

from main import main


def test_retired_module_cannot_run() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "cli", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0


@pytest.mark.parametrize("legacy", ["init", "serve", "backup", "restore", "migrate", "--config", "--host"])
def test_source_entry_rejects_legacy_arguments_before_opening_data(
    tmp_path: Path, legacy: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """
    旧参数逐项直接验证入口解析，独立子进程另验无运行依赖时的启动边界。
    """
    directory = tmp_path / "isolated data"
    with pytest.raises(SystemExit) as exited:
        main(["--data-dir", str(directory), legacy, "argument-value"])
    error = capsys.readouterr().err
    assert exited.value.code == 2 and "参数非法" in error and "argument-value" not in error
    assert not directory.exists()


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (("--help",), 0, "启动本机交易工作台"),
        (("--port", "0"), 2, "参数非法"),
        (("--port", "65536"), 2, "参数非法"),
    ],
)
def test_source_entry_parses_without_runtime_dependencies(args: tuple[str, ...], code: int, message: str) -> None:
    """
    禁用 site-packages 后，帮助和参数错误仍须由入口直接处理。
    """
    result = subprocess.run(
        [sys.executable, "-S", "-X", "utf8", "main.py", *args],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert result.returncode == code
    assert message in (result.stdout if code == 0 else result.stderr)


def test_source_launcher_checks_existing_venv_and_forwards_data_directory(tmp_path: Path) -> None:
    source = tmp_path / "source checkout"
    source.mkdir()
    launcher = source / "start-trading.cmd"
    shutil.copyfile(Path(__file__).resolve().parents[1] / launcher.name, launcher)
    (source / "main.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "assert sys.argv[1] == '--data-dir'\n"
        "Path(sys.argv[2]).mkdir()\n"
        "raise SystemExit(17)\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "isolated data"
    local_app_data = tmp_path / "local app data"

    def launch() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["cmd.exe", "/d", "/c", "call", str(launcher), "--data-dir", str(data_dir)],
            cwd=tmp_path,
            env={**os.environ, "LOCALAPPDATA": str(local_app_data)},
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )

    missing_venv = launch()
    assert missing_venv.returncode == 1 and "未找到工作台虚拟环境" in missing_venv.stdout
    assert not data_dir.exists()

    venv = source / ".venv"
    EnvBuilder(with_pip=False).create(venv)
    missing_deps = launch()
    assert missing_deps.returncode == 1 and "依赖" in missing_deps.stdout
    assert not data_dir.exists()

    packages = sysconfig.get_path("purelib")
    project_dependencies = Path("Lib/site-packages/project-test.pth")
    dependency_path = f"import site; site.addsitedir({packages!r})\n"
    (venv / project_dependencies).write_text(dependency_path, encoding="utf-8")
    ready = launch()
    assert ready.returncode == 17, (ready.stdout, ready.stderr)
    assert data_dir.is_dir()

    data_dir.rmdir()
    (venv / project_dependencies).unlink()
    user_venv = local_app_data / "tradingworkbench-venv"
    EnvBuilder(with_pip=False).create(user_venv)
    (user_venv / project_dependencies).write_text(dependency_path, encoding="utf-8")
    preferred = launch()
    assert preferred.returncode == 17, (preferred.stdout, preferred.stderr)
    assert data_dir.is_dir()
