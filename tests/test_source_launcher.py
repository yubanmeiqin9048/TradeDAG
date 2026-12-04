"""
从独立工作目录运行 Windows 源码脚本，不使用真实账户或业务目录。
"""

import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from time import monotonic, sleep
from venv import EnvBuilder

import pytest

from main import main


def test_invalid_argument_is_not_echoed_and_creates_no_data_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "isolated data"
    with pytest.raises(SystemExit) as exited:
        main(["--data-dir", str(directory), "--port", "argument-value"])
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


@pytest.mark.parametrize("exit_code", [0, 17])
def test_source_launcher_checks_existing_venv_and_forwards_data_directory(tmp_path: Path, exit_code: int) -> None:
    source = tmp_path / "source checkout"
    source.mkdir()
    launcher = source / "start-trading.cmd"
    shutil.copyfile(Path(__file__).resolve().parents[1] / launcher.name, launcher)
    (source / "main.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "assert sys.argv[1] == '--data-dir'\n"
        "Path(sys.argv[2]).mkdir()\n"
        f"raise SystemExit({exit_code})\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "isolated data"

    def launch() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["cmd.exe", "/d", "/c", "call", str(launcher), "--data-dir", str(data_dir)],
            cwd=tmp_path,
            capture_output=True,
            encoding="utf-8",
            input="\n",
            timeout=15,
            check=False,
        )

    missing_venv = launch()
    assert missing_venv.returncode == 1 and "未找到项目虚拟环境" in missing_venv.stdout
    assert "按任意键退出" in missing_venv.stdout
    assert not data_dir.exists()

    venv = source / ".venv"
    EnvBuilder(with_pip=False).create(venv)
    missing_deps = launch()
    assert missing_deps.returncode == 1 and "依赖" in missing_deps.stdout
    assert "按任意键退出" in missing_deps.stdout
    assert not data_dir.exists()

    packages = sysconfig.get_path("purelib")
    project_dependencies = Path("Lib/site-packages/project-test.pth")
    dependency_path = f"import site; site.addsitedir({packages!r})\n"
    (venv / project_dependencies).write_text(dependency_path, encoding="utf-8")
    ready = launch()
    assert ready.returncode == exit_code, (ready.stdout, ready.stderr)
    assert ("按任意键退出" in ready.stdout) == (exit_code != 0)
    assert data_dir.is_dir()


def test_source_launcher_keeps_failure_visible_until_input(tmp_path: Path) -> None:
    """
    缺少虚拟环境时保留错误并等待按键，确认后仍返回原失败码。
    """
    launcher = tmp_path / "start-trading.cmd"
    shutil.copyfile(Path(__file__).resolve().parents[1] / launcher.name, launcher)
    output = tmp_path / "launcher.log"
    with (
        output.open("w", encoding="utf-8") as log,
        subprocess.Popen(
            ["cmd.exe", "/d", "/c", "call", str(launcher)],
            cwd=tmp_path,
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
        ) as process,
    ):
        try:
            deadline = monotonic() + 15
            while "按任意键退出" not in output.read_text(encoding="utf-8"):
                assert process.poll() is None, output.read_text(encoding="utf-8")
                assert monotonic() < deadline, "启动脚本未显示按键提示"
                sleep(0.05)
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.2)
            process.communicate("\n", timeout=5)
            assert process.returncode == 1
            assert "未找到项目虚拟环境" in output.read_text(encoding="utf-8")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
