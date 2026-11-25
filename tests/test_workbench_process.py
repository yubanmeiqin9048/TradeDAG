"""
隔离 Windows 进程使用正式入口和真实套接字；只发本机管理请求。
"""

import os
import socket
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

import httpx

ROOT = Path(__file__).resolve().parents[1]


def test_real_socket_singleton_static_and_shutdown(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    args = ["--port", str(port), "--data-dir", str(tmp_path / "data")]
    harness = "import signal,sys; from threading import Thread; from main import main; Thread(target=lambda:(sys.stdin.readline(),signal.raise_signal(signal.SIGBREAK)),daemon=True).start(); sys.exit(main())"
    process = subprocess.Popen(
        [sys.executable, "-c", harness, *args],
        cwd=ROOT,
        env={**os.environ, "PYTHONUTF8": "1"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
            end = monotonic() + 20
            while True:
                assert process.poll() is None, process.communicate()[0].decode("utf-8")
                try:
                    page = http.get("/")
                    break
                except httpx.TransportError:
                    if monotonic() > end:
                        raise
                    sleep(0.1)
            assert page.content == (ROOT / "web/static/index.html").read_bytes()
            for asset in (ROOT / "web/static/assets").iterdir():
                assert http.get("/assets/" + asset.name).content == asset.read_bytes()
                assert http.get("/api/workbench/formulas").json()["total"] == 23
            assert http.get("/", headers={"Host": "elsewhere.invalid"}).status_code == 403
            assert (
                http.post("/api/workbench/backups", headers={"Origin": "http://elsewhere.invalid"}).status_code == 403
            )
            other = subprocess.run(
                [sys.executable, "-X", "utf8", str(ROOT / "main.py"), *args],
                capture_output=True,
                check=False,
                timeout=15,
            )
            assert other.returncode == 1 and "占用" in other.stderr.decode("utf-8")
        assert process.communicate(b"stop\n", timeout=12) is not None and process.returncode == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
