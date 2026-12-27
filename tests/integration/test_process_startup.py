from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

import httpx2
import pytest

from tradedag import cli
from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.platform.db import CONFIG_NAME, DATABASE_NAME

ROOT = Path(__file__).resolve().parents[2]


def test_real_socket_singleton_static_and_shutdown(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    home = tmp_path / "user profile"
    directory = home / ".config" / "tradedag"
    args = ["--port", str(port)]
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home / "AppData/Local"),
    }
    harness = """
import importlib.abc
import signal
import sys
from functools import partial
from threading import Thread

import uvicorn

class WithoutOptionalPackages(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'httpx2', 'trading_terminal_api', 'trading_terminal_xiadan', 'pywinauto'}:
            raise ModuleNotFoundError('未安装可选依赖')

sys.meta_path.insert(0, WithoutOptionalPackages())
import tradedag.runtime.workbench as workbench_mod
from tradedag import cli

workbench_mod.open_workbench = partial(workbench_mod.open_workbench, plugins=(), synchronous="OFF")
run_server = uvicorn.Server.run

def run_with_stop(server, *args, **kwargs):
    stop_signal = signal.SIGBREAK if sys.platform == "win32" else signal.SIGTERM
    Thread(target=lambda: (sys.stdin.readline(), signal.raise_signal(stop_signal)), daemon=True).start()
    return run_server(server, *args, **kwargs)

uvicorn.Server.run = run_with_stop
sys.exit(cli.main())
"""
    output_path = tmp_path / "server.log"
    with output_path.open("wb") as output:
        process = subprocess.Popen(
            [sys.executable, "-c", harness, *args],
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
            end = monotonic() + 20
            while True:
                assert process.poll() is None, output_path.read_text(encoding="utf-8", errors="replace")
                try:
                    page = http.get("/")
                    break
                except httpx2.TransportError as exc:
                    if monotonic() > end:
                        exc.add_note(output_path.read_text(encoding="utf-8", errors="replace"))
                        raise
                    sleep(0.1)
            assert page.content == (ROOT / "web/static/index.html").read_bytes()
            assert (directory / CONFIG_NAME).is_file() and (directory / DATABASE_NAME).is_file()
            for asset in (ROOT / "web/static/assets").iterdir():
                assert http.get("/assets/" + asset.name).content == asset.read_bytes()
            assert http.get("/api/workbench/formulas").json()["total"] == len(BUILTIN_FORMULAS)
            assert http.get("/", headers={"Host": "elsewhere.invalid"}).status_code == 403
            assert (
                http.post("/api/workbench/backups", headers={"Origin": "http://elsewhere.invalid"}).status_code == 403
            )
            other_home = tmp_path / "other profile"
            other_env = {
                **os.environ,
                "PYTHONUTF8": "1",
                "HOME": str(other_home),
                "XDG_CACHE_HOME": str(other_home / ".cache"),
                "USERPROFILE": str(other_home),
                "LOCALAPPDATA": str(other_home / "AppData/Local"),
            }
            other = subprocess.run(
                [sys.executable, "-m", "tradedag", *args, "--data-dir", str(directory)],
                cwd=ROOT,
                env=other_env,
                capture_output=True,
                check=False,
                timeout=15,
            )
            assert other.returncode == 1 and "占用" in other.stderr.decode("utf-8")
            with http.stream("GET", "/api/workbench/events") as events:
                assert events.headers["content-type"].startswith("text/event-stream")
                assert events.headers["cache-control"] == "no-store"
                lines = events.iter_lines()
                assert next(lines) == ": connected"
                assert next(lines) == ""
                process.communicate(b"stop\n", timeout=12)
                assert process.returncode == 0, output_path.read_text(encoding="utf-8", errors="replace")
                remaining = list(lines)
                assert all(line in {"", "event: change", 'data: ["status"]'} for line in remaining)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def test_cli_bootstrap_returns_restart_exit_code_under_launcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TRADEDAG_LAUNCHER", "1")
    monkeypatch.setattr(cli, "apply_pending_plugin_upgrades", lambda: ("demo_plugin",))
    assert cli.main(["--data-dir", str(tmp_path), "--port", "9001"]) == cli.RESTART_EXIT_CODE == 75
