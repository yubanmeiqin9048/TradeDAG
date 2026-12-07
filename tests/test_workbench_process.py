"""
隔离 Windows 进程使用正式入口和真实套接字；只发本机管理请求。
"""

import os
import socket
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

import httpx2

from storage.workbench import CONFIG_NAME, DATABASE_NAME

ROOT = Path(__file__).resolve().parents[1]


def test_real_socket_singleton_static_and_shutdown(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    home = tmp_path / "user profile"
    directory = home / ".config" / "tradingworkbench"
    args = ["--port", str(port)]
    env = {**os.environ, "PYTHONUTF8": "1", "USERPROFILE": str(home), "LOCALAPPDATA": str(home / "AppData/Local")}
    harness = """
import importlib.abc
import signal
import sys
from threading import Thread

import uvicorn

class WithoutOptionalPackages(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'httpx2', 'trading_terminal_api', 'trading_terminal_xiadan', 'pywinauto'}:
            raise ModuleNotFoundError('未安装可选依赖')

sys.meta_path.insert(0, WithoutOptionalPackages())
from main import main
run_server = uvicorn.Server.run

def run_with_stop(server, *args, **kwargs):
    # 入口完成依赖加载及信号注册后才阻塞读取管道，避免卡住 Windows 原生依赖初始化。
    Thread(target=lambda: (sys.stdin.readline(), signal.raise_signal(signal.SIGBREAK)), daemon=True).start()
    return run_server(server, *args, **kwargs)

uvicorn.Server.run = run_with_stop
sys.exit(main())
"""
    process = subprocess.Popen(
        [sys.executable, "-c", harness, *args],
        cwd=ROOT,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
            end = monotonic() + 20
            while True:
                assert process.poll() is None, process.communicate()[0].decode("utf-8")
                try:
                    page = http.get("/")
                    break
                except httpx2.TransportError:
                    if monotonic() > end:
                        raise
                    sleep(0.1)
            assert page.content == (ROOT / "web/static/index.html").read_bytes()
            assert (directory / CONFIG_NAME).is_file() and (directory / DATABASE_NAME).is_file()
            for asset in (ROOT / "web/static/assets").iterdir():
                assert http.get("/assets/" + asset.name).content == asset.read_bytes()
            assert http.get("/api/workbench/formulas").json()["total"] == 23
            assert http.get("/", headers={"Host": "elsewhere.invalid"}).status_code == 403
            assert (
                http.post("/api/workbench/backups", headers={"Origin": "http://elsewhere.invalid"}).status_code == 403
            )
            other_home = tmp_path / "other profile"
            other_env = {
                **os.environ,
                "PYTHONUTF8": "1",
                "USERPROFILE": str(other_home),
                "LOCALAPPDATA": str(other_home / "AppData/Local"),
            }
            other = subprocess.run(
                [sys.executable, str(ROOT / "main.py"), *args, "--data-dir", str(directory)],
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
                # 客户端保持订阅时，正式入口仍要正常回收 HTTP、后台线程和数据锁，事件流随服务停止正常结束。
                assert process.communicate(b"stop\n", timeout=12) is not None and process.returncode == 0
                remaining = list(lines)
                assert all(line in {"", "event: change", 'data: ["status"]'} for line in remaining)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
