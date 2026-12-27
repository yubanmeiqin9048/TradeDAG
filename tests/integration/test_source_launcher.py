from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep
from venv import EnvBuilder

import pytest

from tradedag.cli import main

ROOT = Path(__file__).resolve().parents[2]


def _isolated_env(profile: Path) -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONUTF8": "1",
        "HOME": str(profile),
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
    cases = (
        (("--help",), 0, "启动 TradeDAG 本机交易工作台"),
        (("--port", "0"), 2, "参数非法"),
        (("--port", "65536"), 2, "参数非法"),
    )
    probe = """
import contextlib, io, json, sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "src"))
from tradedag.cli import main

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
    source = tmp_path / "source checkout"
    source.mkdir()
    is_windows = sys.platform == "win32"
    launcher = source / ("start-tradedag.cmd" if is_windows else "start-tradedag.sh")
    shutil.copy2(ROOT / launcher.name, launcher)
    if not is_windows:
        assert os.access(ROOT / launcher.name, os.X_OK)
    stub = (
        "import os, sys\nfrom pathlib import Path\n"
        "assert sys.argv[1] == '--data-dir'\n"
        "Path(sys.argv[2]).mkdir(exist_ok=True)\n"
        "marker = Path(sys.argv[2]) / 'restarted'\n"
        "code = int(os.environ['LAUNCHER_TEST_EXIT_CODE'])\n"
        "if code == 75 and not marker.exists():\n"
        "    marker.write_text('1', encoding='utf-8')\n"
        "    raise SystemExit(75)\n"
        "raise SystemExit(0 if code == 75 else code)\n"
    )

    def launch(
        name: str,
        exit_code: int = 0,
        *,
        entry: Path | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        data_dir = tmp_path / f"isolated data {name}"
        env = {**_isolated_env(tmp_path / f"profile {name}"), "LAUNCHER_TEST_EXIT_CODE": str(exit_code)}
        target = entry or launcher
        command = (
            ["cmd.exe", "/d", "/c", "call", str(target), "--data-dir", str(data_dir)]
            if is_windows
            else [str(target), "--data-dir", str(data_dir)]
        )
        completed = subprocess.run(
            command,
            cwd=tmp_path,
            env=env,
            capture_output=True,
            encoding="utf-8",
            input="\n" if is_windows else None,
            timeout=15,
            check=False,
        )
        return completed, data_dir

    missing_venv, missing_venv_dir = launch("missing-venv")
    missing_output = missing_venv.stdout if is_windows else missing_venv.stderr
    assert missing_venv.returncode == 1 and "未找到项目虚拟环境" in missing_output
    if is_windows:
        assert "按任意键退出" in missing_venv.stdout
    assert not missing_venv_dir.exists()

    venv = source / ".venv"
    if not is_windows:
        fake_python = venv / "bin" / "python"
        fake_python.parent.mkdir(parents=True)
        fake_python.write_text("#!/usr/bin/env sh\nexit 1\n", encoding="utf-8")
        fake_python.chmod(0o755)
        bad_python, bad_python_dir = launch("bad-python")
        assert bad_python.returncode == 1 and "项目虚拟环境不可用" in bad_python.stderr
        assert not bad_python_dir.exists()
        shutil.rmtree(venv)

    EnvBuilder(with_pip=False).create(venv)
    site_packages = next(venv.glob("**/site-packages"))
    stub_pkg = site_packages / "tradedag"
    stub_pkg.mkdir(parents=True, exist_ok=True)
    (stub_pkg / "__init__.py").write_text("", encoding="utf-8")
    (stub_pkg / "__main__.py").write_text(stub, encoding="utf-8")

    for exit_code in (0, 17, 75):
        ready, ready_dir = launch(f"exit-{exit_code}", exit_code=exit_code)
        expected_code = 0 if exit_code == 75 else exit_code
        assert ready.returncode == expected_code, (ready.stdout, ready.stderr)
        if is_windows:
            assert ("按任意键退出" in ready.stdout) == (expected_code != 0)
        assert ready_dir.is_dir()
        if exit_code == 75:
            assert (ready_dir / "restarted").is_file()

    if not is_windows:
        symlink = tmp_path / "run-tradedag"
        symlink.symlink_to(launcher)
        via_link, via_link_dir = launch("symlink", exit_code=0, entry=symlink)
        assert via_link.returncode == 0, (via_link.stdout, via_link.stderr)
        assert via_link_dir.is_dir()

    (stub_pkg / "__main__.py").write_text("import missing_runtime_dependency\n", encoding="utf-8")
    missing_deps, missing_deps_dir = launch("missing-deps")
    assert missing_deps.returncode == 1
    assert "ModuleNotFoundError: No module named 'missing_runtime_dependency'" in missing_deps.stderr
    if is_windows:
        assert "按任意键退出" in missing_deps.stdout
    assert not missing_deps_dir.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows cmd.exe 启动脚本按键等待")
def test_source_launcher_keeps_failure_visible_until_input(tmp_path: Path) -> None:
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
