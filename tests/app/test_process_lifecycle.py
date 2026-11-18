"""
隔离进程在真实可能发送记录之后强退；重开仅恢复不确定事实且不重发。
"""

import os
import socket
import subprocess
import sys
import tomllib
from dataclasses import replace
from pathlib import Path
from queue import Queue
from threading import Thread
from time import monotonic, sleep

import httpx
import pytest

from app.runtime import Runtime
from contracts.common import Deadline
from contracts.core import OperationRequest, TaskStatus
from contracts.management import AutomationSettings
from contracts.recovery import AutomaticAuthorization, SideAuthorization
from contracts.storage import CommitOutcome
from storage.sqlite.repositories import SQLiteStorage
from tests.app.test_maintenance_versions import historical_directory
from tests.app.test_runtime import initialized_directory, isolated_assembly
from tests.fakes.scenario import Scenario, SimulatedTerminal


def test_source_entry_serves_recovered_state_on_configured_port_and_excludes_other_processes(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    config = tmp_path / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("[program]", f"[program]\nport = {port}"), encoding="utf-8"
    )
    storage = SQLiteStorage.open(tmp_path)
    try:
        with storage.transaction() as transaction:
            enabled = SideAuthorization(True, 1)
            transaction.put_recovery(
                replace(transaction.get_recovery(), authorization=AutomaticAuthorization(enabled, enabled))
            )
            transaction.put_scheduler(replace(transaction.get_scheduler(), settings=AutomationSettings(17, False)))
            assert transaction.commit() == CommitOutcome.COMMITTED
    finally:
        storage.close()

    script = """
import signal, sys
from threading import Thread
from main import main
from tests.app.test_runtime import isolated_assembly
from tests.fakes.scenario import Scenario

def stop():
    sys.stdin.readline()
    signal.raise_signal(signal.SIGBREAK)

Thread(target=stop, daemon=True).start()
raise SystemExit(main(sys.argv[1:], assemble=isolated_assembly(Scenario())))
"""
    original_config = config.read_bytes()
    args = ["--data-dir", str(tmp_path)]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    process = subprocess.Popen(
        [sys.executable, "-c", script, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=1) as client:
            limit = monotonic() + 12
            while True:
                if process.poll() is not None:
                    assert process.stdout is not None
                    pytest.fail(process.stdout.read())
                try:
                    response = client.get("/api/overview")
                    break
                except httpx.TransportError:
                    if monotonic() >= limit:
                        raise
                    sleep(0.05)
            assert response.json()["automation"] == {"buy": False, "sell": False}
            deployment = client.get("/api/status").json()["deployment"]
            assert (deployment["host"], deployment["port"], deployment["data_dir"]) == (
                "127.0.0.1",
                port,
                str(tmp_path),
            )
            assert deployment["mode"] == "simulation" and deployment["operation_timeout_seconds"] == 5
            assert deployment["source_credentials_configured"] and deployment["account_configured"]
            assert "isolated-secret" not in str(deployment) and "xiadan.exe" not in str(deployment)
            assert client.get("/settings").status_code == 200
            live_backup = client.post("/api/settings/backups", headers={"origin": str(client.base_url)}).json()
            assert client.get("/api/settings/backups").json() == [live_backup]
        for command in (["main.py", *args], ["-m", "cli", "backup", *args]):
            rejected = subprocess.run(
                [sys.executable, *command],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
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
    backup = subprocess.run(
        [sys.executable, "-m", "cli", "backup", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=10,
        check=False,
    )
    assert backup.returncode == 0, backup.stderr
    assert config.read_bytes() == original_config
    storage = SQLiteStorage.open(tmp_path)
    try:
        with storage.transaction() as transaction:
            assert transaction.get_scheduler().settings == AutomationSettings(17, False)
    finally:
        storage.close()


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("missing-config", "配置缺失"),
        ("missing-database", "不匹配"),
        ("unrelated-file", "配置缺失"),
        ("instance", "实例不匹配"),
        ("format", "不匹配"),
        ("future-version", "不匹配"),
        ("old-version", "不匹配"),
        ("maintenance", "未完成维护"),
    ],
)
def test_source_entry_refuses_incomplete_or_incompatible_directories_without_rewriting_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fault: str, message: str
) -> None:
    if fault == "old-version":
        tmp_path, _ = historical_directory(tmp_path, "11-53")
    elif fault != "unrelated-file":
        initialized_directory(tmp_path)
    config = tmp_path / "config.toml"
    if fault == "missing-config":
        config.unlink()
    elif fault == "missing-database":
        (tmp_path / "trading.sqlite3").unlink()
    elif fault == "unrelated-file":
        (tmp_path / "notes.txt").write_text("保留现场", encoding="utf-8")
    elif fault == "maintenance":
        (tmp_path / "maintenance.json").write_text("未完成", encoding="utf-8")
    elif fault != "old-version":
        text = config.read_text(encoding="utf-8")
        fields = tomllib.loads(text)
        if fault == "instance":
            text = text.replace(fields["instance_id"], "different-instance")
        elif fault == "format":
            text = text.replace(fields["format"], "unknown-format")
        else:
            version = fields["database_version"]
            text = text.replace(f"database_version = {version}", "database_version = 999")
        config.write_text(text, encoding="utf-8")
    original = {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.name != ".trading.lock"}
    from main import main

    assert main(["--data-dir", str(tmp_path)], assemble=isolated_assembly(Scenario())) == 1
    assert message in capsys.readouterr().err
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.name != ".trading.lock"} == original


def test_forced_exit_recovers_possible_send_without_replay(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    script = """
import os, sys
from pathlib import Path
from threading import Event
from time import monotonic
from app.runtime import Runtime
from contracts.core import OperationRequest
from tests.app.test_runtime import isolated_assembly
from tests.fakes.scenario import Scenario, SimulatedTerminal

scenario = Scenario()
class Terminal(SimulatedTerminal):
    def submit(self, request, *, call=None):
        print("possible", flush=True)
        sys.stdin.readline()
        os._exit(23)
scenario.terminal = Terminal(scenario.clock)
anchor = monotonic()
class Clock:
    def now(self):
        return scenario.clock.now()
    def monotonic(self):
        return 100 + monotonic() - anchor
runtime = Runtime(Path(sys.argv[1]), assemble=isolated_assembly(scenario), clock=Clock())
runtime.start()
runtime.core.submit(OperationRequest("forced", "pool-1"))
runtime.core.submit(OperationRequest("unsent", "pool-1"))
Event().wait(10)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        stdout = process.stdout
        output: Queue[str] = Queue()
        Thread(target=lambda: output.put(stdout.readline()), daemon=True).start()
        assert output.get(timeout=5).strip() == "possible"
        assert process.stdin is not None
        process.stdin.write("exit\n")
        process.stdin.flush()
        assert process.wait(timeout=5) == 23
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
    scenario = Scenario()
    queries = []

    class Terminal(SimulatedTerminal):
        def query(self, order_date, *, call=None):
            queries.append(order_date)
            return super().query(order_date, call=call)

        def cancel(self, request, *, call=None):
            pytest.fail("重启核对不得自动撤单。")

    scenario.terminal = Terminal(scenario.clock)
    runtime = Runtime(tmp_path, assemble=isolated_assembly(scenario), clock=scenario.clock)
    runtime.start()
    try:
        task = runtime.core.get_progress("forced")
        assert task is not None and task.status == TaskStatus.REVIEW_REQUIRED
        assert task.orders[0].possibly_sent_at is not None
        reservations = runtime.core.get_ledger().reservations
        assert reservations
        assert runtime.core.submit(OperationRequest("unsent", "pool-1")).status == TaskStatus.BLOCKED
        assert runtime.core.run_next() is None
        reconciled = runtime.core.reconcile("forced")
        assert queries and reconciled.status == TaskStatus.REVIEW_REQUIRED
        assert runtime.core.get_ledger().reservations == reservations
        assert not scenario.terminal.sent
    finally:
        assert runtime.close(Deadline(110))


def test_forced_exit_preserves_clock_pause_and_restart_disables_both_sides(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    script = """
import os, sys
from datetime import timedelta
from pathlib import Path
from app.runtime import Runtime
from tests.app.test_runtime import isolated_assembly
from tests.fakes.scenario import Scenario
scenario = Scenario()
runtime = Runtime(Path(sys.argv[1]), assemble=isolated_assembly(scenario), clock=scenario.clock)
runtime.start()
scenario.clock.current += timedelta(seconds=60)
assert runtime.core.schedule_view().state.pauses[0].scope == 'clock'
os._exit(24)
"""
    process = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], check=False, timeout=10, capture_output=True
    )
    assert process.returncode == 24, process.stderr.decode(errors="replace")
    scenario = Scenario()
    runtime = Runtime(tmp_path, assemble=isolated_assembly(scenario), clock=scenario.clock)
    runtime.start()
    try:
        assert runtime.core.get_management().time_pauses[0][0] == "clock"
        assert not runtime.core.get_recovery().authorization.buy.enabled
        assert not runtime.core.get_recovery().authorization.sell.enabled
        assert not scenario.terminal.sent
    finally:
        assert runtime.close(Deadline(110))
