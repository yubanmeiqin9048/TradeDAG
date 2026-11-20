"""
隔离进程在真实可能发送记录之后强退；重开仅恢复不确定事实且不重发。
"""

import subprocess
import sys
from pathlib import Path
from queue import Queue
from threading import Thread

import pytest

from app.runtime import Runtime
from contracts.common import Deadline
from contracts.core import OperationRequest, TaskStatus
from tests.app.test_runtime import initialized_directory, isolated_assembly
from tests.fakes.scenario import Scenario, SimulatedTerminal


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
