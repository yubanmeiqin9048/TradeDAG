"""
Windows 源码入口隔离启动，验证同一生命周期的 API、静态产物与目录独占。
"""

import os
import socket
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import httpx

from app.workbench import WorkbenchRuntime
from storage.workbench import CONFIG_FILE


def test_windows_source_entry_serves_new_workbench(tmp_path: Path) -> None:
    runtime = WorkbenchRuntime(tmp_path)
    runtime.start()
    assert runtime.store is not None
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    configuration = runtime.store.configuration.model_copy(update={"port": port})
    runtime.close()
    (tmp_path / CONFIG_FILE).write_text(configuration.model_dump_json(), encoding="utf-8")
    script = """
import signal, sys
from threading import Thread
from main import main

def stop():
    sys.stdin.readline()
    signal.raise_signal(signal.SIGBREAK)

Thread(target=stop, daemon=True).start()
raise SystemExit(main(sys.argv[1:]))
"""
    source = Path(__file__).resolve().parents[2]
    process = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-c", script, "--data-dir", str(tmp_path)],
        cwd=source,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=1, trust_env=False) as client:
            deadline = monotonic() + 15
            while True:
                if process.poll() is not None:
                    assert process.stdout is not None
                    raise AssertionError(process.stdout.read())
                try:
                    response = client.get("/api/workflows")
                    break
                except httpx.TransportError:
                    if monotonic() >= deadline:
                        raise
                    sleep(0.05)
            assert response.status_code == 200
            assert response.json()["items"] == []
            created = client.post(
                "/api/workflows",
                json={"name": "入口隔离", "request_id": str(uuid4())},
                headers={"origin": str(client.base_url)},
            )
            assert created.status_code == 201
            assert client.get("/").content == (source / "web/static/index.html").read_bytes()
            assert client.get("/workflows").status_code == 200
            assert client.get("/pools").status_code == 404
            assert client.get("/api/pools").status_code == 404
            for asset in (source / "web/static/assets").iterdir():
                assert client.get(f"/assets/{asset.name}").content == asset.read_bytes()
        rejected = subprocess.run(
            [sys.executable, "-X", "utf8", "main.py", "--data-dir", str(tmp_path)],
            cwd=source,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
        assert rejected.returncode == 1 and "占用" in rejected.stderr
        assert process.stdin is not None
        process.stdin.write("exit\n")
        process.stdin.flush()
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
    runtime = WorkbenchRuntime(tmp_path)
    runtime.start()
    try:
        assert runtime.workflows is not None
        assert runtime.workflows.list().items[0].name == "入口隔离"
    finally:
        runtime.close()
