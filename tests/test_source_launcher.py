"""
从独立工作目录运行 Windows 源码脚本，不使用真实账户或业务目录。
"""

import json
import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from time import monotonic, sleep
from venv import EnvBuilder

import pytest

from main import main

ROOT = Path(__file__).resolve().parents[1]


def _isolated_env(profile: Path) -> dict[str, str]:
    """
    为独立子进程构造隔离临时配置目录环境变量，避免读写宿主用户目录。
    """
    return {
        **os.environ,
        "PYTHONUTF8": "1",
        "USERPROFILE": str(profile),
        "LOCALAPPDATA": str(profile / "AppData/Local"),
    }


def test_invalid_argument_is_not_echoed_and_creates_no_data_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "isolated data"
    with pytest.raises(SystemExit) as exited:
        main(["--data-dir", str(directory), "--port", "argument-value"])
    error = capsys.readouterr().err
    assert exited.value.code == 2 and "参数非法" in error and "argument-value" not in error
    assert not directory.exists()


def test_source_entry_parses_without_runtime_dependencies(tmp_path: Path) -> None:
    """
    禁用 site-packages 后，同一入口的单次隔离进程即可探测帮助与非法端口参数，不创建数据目录。
    """
    cases = (
        (("--help",), 0, "启动 TradeDAG 本机交易工作台"),
        (("--port", "0"), 2, "参数非法"),
        (("--port", "65536"), 2, "参数非法"),
    )
    probe = """
import contextlib, io, json, sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from main import main

cases = json.loads(sys.argv[1])
root = Path(sys.argv[2])
results = []
for idx, args in enumerate(cases):
    data_dir = root / f"probe-{idx}"
    out, err = io.StringIO(), io.StringIO()
    code = None
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            main([*args, "--data-dir", str(data_dir)]) if "--help" not in args else main(list(args))
        except SystemExit as exited:
            code = exited.code
    results.append({"code": code, "stdout": out.getvalue(), "stderr": err.getvalue(), "created": data_dir.exists()})
print(json.dumps(results, ensure_ascii=False))
"""
    data_root = tmp_path / "probe-data"
    result = subprocess.run(
        [sys.executable, "-S", "-X", "utf8", "-c", probe, json.dumps([c[0] for c in cases]), str(data_root)],
        cwd=ROOT,
        env=_isolated_env(tmp_path / "entry profile"),
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        check=True,
    )
    observed = json.loads(result.stdout)
    assert len(observed) == len(cases)
    for item, (_, expected_code, expected_message) in zip(observed, cases, strict=True):
        assert item["code"] == expected_code
        assert expected_message in (item["stdout"] if expected_code == 0 else item["stderr"])
        assert item["created"] is False


def test_source_launcher_checks_existing_venv_and_forwards_data_directory(tmp_path: Path) -> None:
    """
    共用一次虚拟环境创建，使用独立临时目录验证缺环境、缺运行依赖及没有 httpx2 时的退出码转发。
    """
    source = tmp_path / "source checkout"
    source.mkdir()
    launcher = source / "start-tradedag.cmd"
    shutil.copyfile(ROOT / launcher.name, launcher)
    stub = (
        "import os, sys\nfrom pathlib import Path\n"
        "assert sys.argv[1] == '--data-dir'\n"
        "Path(sys.argv[2]).mkdir()\n"
        "raise SystemExit(int(os.environ['LAUNCHER_TEST_EXIT_CODE']))\n"
    )
    (source / "main.py").write_text(stub, encoding="utf-8")

    def launch(name: str, exit_code: int = 0) -> tuple[subprocess.CompletedProcess[str], Path]:
        data_dir = tmp_path / f"isolated data {name}"
        env = {**_isolated_env(tmp_path / f"profile {name}"), "LAUNCHER_TEST_EXIT_CODE": str(exit_code)}
        completed = subprocess.run(
            ["cmd.exe", "/d", "/c", "call", str(launcher), "--data-dir", str(data_dir)],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            encoding="utf-8",
            input="\n",
            timeout=15,
            check=False,
        )
        return completed, data_dir

    missing_venv, missing_venv_dir = launch("missing-venv")
    assert missing_venv.returncode == 1 and "未找到项目虚拟环境" in missing_venv.stdout
    assert "按任意键退出" in missing_venv.stdout
    assert not missing_venv_dir.exists()

    venv = source / ".venv"
    EnvBuilder(with_pip=False).create(venv)
    missing_deps, missing_deps_dir = launch("missing-deps")
    assert missing_deps.returncode == 1 and "依赖" in missing_deps.stdout
    assert "按任意键退出" in missing_deps.stdout
    assert not missing_deps_dir.exists()

    packages = sysconfig.get_path("purelib")
    site_packages = venv / "Lib" / "site-packages"
    dependency_path = f"import site; site.addsitedir({packages!r})\n"
    (site_packages / "project-test.pth").write_text(dependency_path, encoding="utf-8")
    (site_packages / "httpx2.py").write_text('raise ModuleNotFoundError("未安装 httpx2")\n', encoding="utf-8")

    for exit_code in (0, 17):
        ready, ready_dir = launch(f"exit-{exit_code}", exit_code=exit_code)
        assert ready.returncode == exit_code, (ready.stdout, ready.stderr)
        assert ("按任意键退出" in ready.stdout) == (exit_code != 0)
        assert ready_dir.is_dir()


def test_source_launcher_keeps_failure_visible_until_input(tmp_path: Path) -> None:
    """
    缺少虚拟环境时保留错误并等待按键，确认后仍返回原失败码。
    """
    launcher = tmp_path / "start-tradedag.cmd"
    shutil.copyfile(ROOT / launcher.name, launcher)
    output = tmp_path / "launcher.log"
    with (
        output.open("w", encoding="utf-8") as log,
        subprocess.Popen(
            ["cmd.exe", "/d", "/c", "call", str(launcher)],
            cwd=tmp_path,
            env=_isolated_env(tmp_path / "wait profile"),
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
