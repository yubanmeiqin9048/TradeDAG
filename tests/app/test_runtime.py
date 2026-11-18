"""
公开 runtime 生命周期验证，使用真实 SQLite 与隔离来源/终端边界。
"""

from pathlib import Path
from threading import Event
from time import monotonic

import pytest

from app.config import LocalConfiguration, load_configuration
from app.data_directory import DataDirectory
from app.runtime import Assembly, Runtime
from app.supervisor import Supervisor
from contracts.common import Clock, Deadline
from contracts.core import Core, OperationAction, OperationRequest
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.storage import CommitOutcome, Storage
from contracts.terminal import TerminalCall
from core.application import Application
from core.send_gate import SynchronizedSendGate
from core.workflow import Workflow
from pools.service import PoolService
from storage.sqlite.repositories import SQLiteStorage
from terminal.config import XiadanConfig
from terminal.xiadan.adapter import XiadanTerminal
from tests.app.test_configuration import configuration_text
from tests.fakes.scenario import FixedCandidates, Scenario, SimulatedTerminal
from tests.fakes.sqlite import CommitFaults
from tests.modules.test_terminal import OfflineWindows


def initialized_directory(path: Path) -> None:
    scenario = Scenario()
    with DataDirectory(path):
        storage = SQLiteStorage.initialize(path, scenario.snapshot, scenario.storage.get_ledger())
        storage.close()
    config = path / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + configuration_text(), encoding="utf-8")


def test_constructor_does_not_open_resources_and_start_opens_one_core(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    scenario = Scenario()
    runtime = Runtime(tmp_path, assemble=isolated_assembly(scenario))
    assert runtime.status().state == "created"
    with DataDirectory(tmp_path):
        pass
    runtime.start()
    assert runtime.status().state == "running"
    assert runtime.core.get_ledger().cash == 10000
    assert runtime.core.get_recovery().authorization.buy.enabled is False
    assert runtime.close(Deadline(monotonic() + 2))
    assert runtime.close(Deadline(monotonic() + 2))
    with DataDirectory(tmp_path):
        pass


def test_first_start_initializes_directory_with_only_the_lock_file(tmp_path: Path) -> None:
    directory = tmp_path / "new-data"
    with DataDirectory(directory):
        pass
    scenario = Scenario()
    runtime = Runtime(directory, assemble=isolated_assembly(scenario))
    try:
        runtime.start()
        assert runtime.core.get_ledger().cash == 0
        authorization = runtime.core.get_recovery().authorization
        assert not authorization.buy.enabled and not authorization.sell.enabled
        assert not scenario.terminal.sent
        assert not load_configuration(directory).terminal.configured
    finally:
        assert runtime.close(Deadline(monotonic() + 2))


def isolated_assembly(scenario: Scenario, *, pools: PoolService | None = None) -> Assembly:
    def assemble(
        config: LocalConfiguration, storage: Storage, clock: Clock, gate: SynchronizedSendGate, supervisor: Supervisor
    ) -> Core:
        workflow = Workflow(
            storage,
            clock,
            scenario.candidates,
            scenario.screening,
            scenario.market,
            scenario.rules,
            scenario.buying,
            scenario.portfolio,
            scenario.terminal,
            scenario.acceptance,
            rule_inputs=scenario.rule_inputs,
            mode=config.mode,
            send_gate=gate,
        )
        return Application(storage, clock, workflow, timeout_seconds=config.operation_timeout_seconds, pools=pools)

    return assemble


def test_single_task_commit_failure_does_not_leave_following_query_permanently_queued(tmp_path: Path) -> None:
    from time import sleep

    initialized_directory(tmp_path)
    scenario = Scenario()
    entered, release = Event(), Event()

    class Source(FixedCandidates):
        def acquire(self, snapshot, trading_date):
            entered.set()
            assert release.wait(3)
            return scenario.candidates.batch

    scenario.candidates = Source(scenario.candidates.batch)
    faults = CommitFaults()
    with faults.connection_patch():
        runtime = Runtime(tmp_path, assemble=isolated_assembly(scenario))
        runtime.start()
        try:
            runtime.core.submit(OperationRequest("failed", "pool-1"))
            assert entered.wait(2)
            faults.fail_next_commit(CommitOutcome.FAILED)
            release.set()
            limit = monotonic() + 2
            while not runtime.status().errors and monotonic() < limit:
                sleep(0.01)
            assert runtime.status().errors
            runtime.core.submit(OperationRequest("next-query", "pool-1", OperationAction.STATUS_CHECK))
            limit = monotonic() + 2
            while monotonic() < limit:
                progress = runtime.core.get_progress("next-query")
                if progress is not None and progress.status.value != "queued":
                    break
                sleep(0.01)
            assert progress is not None and progress.status.value != "queued"
            assert scenario.terminal.sent == []
        finally:
            release.set()
            assert runtime.close(Deadline(monotonic() + 3))


def test_close_deadline_keeps_storage_and_lock_until_real_source_exits(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    scenario = Scenario()
    entered, release = Event(), Event()

    class SlowSource(FixedCandidates):
        def acquire(self, snapshot, trading_date):
            entered.set()
            assert release.wait(5)
            return scenario.candidates.batch

    scenario.candidates = SlowSource(scenario.candidates.batch)
    runtime = Runtime(tmp_path, assemble=isolated_assembly(scenario))
    runtime.start()
    try:
        runtime.core.submit(OperationRequest("slow", "pool-1"))
        assert entered.wait(2)
        runtime.core.submit(OperationRequest("queued-behind", "pool-1"))
        start = monotonic()
        assert not runtime.close(Deadline(start + 0.03))
        assert monotonic() - start < 0.5
        assert runtime.core.get_ledger().cash == 10000
        pending = runtime.core.get_progress("queued-behind")
        assert pending is not None and pending.status == "blocked"
        with pytest.raises(StorageUnavailable):
            DataDirectory(tmp_path).acquire()
    finally:
        release.set()
        assert runtime.close(Deadline(monotonic() + 3))


def test_invalid_configuration_releases_directory_lock(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    (tmp_path / "config.toml").write_text("token='secret'", encoding="utf-8")
    runtime = Runtime(tmp_path)
    with pytest.raises(ContractViolation, match="配置"):
        runtime.start()
    with DataDirectory(tmp_path):
        pass
    assert runtime.close(Deadline(monotonic() + 1))


@pytest.mark.parametrize("preparation_seconds", [0, 0.2])
def test_core_worker_exit_does_not_release_lock_before_bottom_terminal_exit(
    tmp_path: Path, preparation_seconds: float
) -> None:
    from time import sleep

    initialized_directory(tmp_path)
    scenario = Scenario()
    entered, release = Event(), Event()
    windows = OfflineWindows()

    class Source(FixedCandidates):
        def acquire(self, snapshot, trading_date):
            # 显式覆盖准备耗时超过终端超时预算的情形，不能依赖 CI 机器速度。
            sleep(preparation_seconds)
            return super().acquire(snapshot, trading_date)

    scenario.candidates = Source(scenario.candidates.batch)

    def send(command, call):
        call.before_send()
        clock.started_at = monotonic()
        entered.set()
        assert release.wait(5)
        windows.commands.append(command)
        return windows.response

    windows.send = send

    class Clock:
        started_at: float | None = None

        def now(self):
            return scenario.clock.now()

        def monotonic(self):
            # 准备阶段不消耗人为缩短的预算，进入底层后才推进超时计时。
            return 100 if self.started_at is None else 100 + monotonic() - self.started_at

    clock = Clock()
    terminal = XiadanTerminal(XiadanConfig("offline-account"), windows=windows, clock=clock)

    class DelegatingTerminal(SimulatedTerminal):
        def submit(self, request, *, call=None):
            # 底层适配器取得同一绝对截止；缩短公开请求预算来隔离超时等待。
            return terminal.submit(request, call=call)

    scenario.terminal = DelegatingTerminal(scenario.clock)

    def assembly(config, storage, active_clock, gate, supervisor):
        supervisor.acquire(
            "terminal-bottom", lambda deadline: terminal.close(call=TerminalCall(deadline.expires_at)).closed
        )
        supervisor.observe_terminal(terminal)
        core = isolated_assembly(scenario)(config, storage, active_clock, gate, supervisor)
        return core

    config = tmp_path / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("operation_timeout_seconds = 5", "operation_timeout_seconds = 0.1"),
        encoding="utf-8",
    )
    runtime = Runtime(tmp_path, assemble=assembly, clock=clock)
    runtime.start()
    try:
        runtime.core.submit(OperationRequest("late", "pool-1"))
        assert entered.wait(10)
        assert not runtime.close(Deadline(clock.monotonic() + 0.15))
        limit = monotonic() + 3
        unfinished = runtime.status().unfinished
        while "core-worker" in unfinished and monotonic() < limit:
            sleep(0.01)
            unfinished = runtime.status().unfinished
        assert "core-worker" not in unfinished
        assert "terminal-bottom" in unfinished
        with pytest.raises(StorageUnavailable):
            DataDirectory(tmp_path).acquire()
        assert runtime.core.get_ledger().reservations
    finally:
        release.set()
        assert runtime.close(Deadline(clock.monotonic() + 3))
    storage = SQLiteStorage.open(tmp_path)
    task = storage.get_task("late")
    assert task is not None and len(task.late_evidence) == 1
    assert task.late_evidence[0].request_id == task.orders[0].order_id
    assert len(windows.commands) == 1
    storage.close()


def test_partial_start_failure_attempts_all_resources_and_keeps_failed_cleanup_locked(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    attempted = []
    release, failed = Event(), Event()

    def assembly(config, storage, clock, gate, supervisor):
        def close_first(deadline):
            attempted.append("first")
            return True

        def close_last(deadline):
            attempted.append("last")
            failed.set()
            if not release.is_set():
                raise RuntimeError("isolated-secret")
            return True

        supervisor.acquire("first", close_first)
        supervisor.acquire("last", close_last)
        raise RuntimeError("isolated-secret")

    runtime = Runtime(tmp_path, assemble=assembly)
    try:
        with pytest.raises(ContractViolation) as failure:
            runtime.start()
        assert "isolated-secret" not in str(failure.value)
        assert failed.wait(1)
        assert attempted[:2] == ["last", "first"]
        assert not runtime.close(Deadline(monotonic() + 0.02))
        with pytest.raises(StorageUnavailable):
            DataDirectory(tmp_path).acquire()
    finally:
        release.set()
        assert runtime.close(Deadline(monotonic() + 2))
    assert attempted.count("first") == 1


def test_direct_management_query_is_supervised_after_worker_has_stopped(tmp_path: Path) -> None:
    from threading import Thread

    from contracts.market_rules import Board
    from contracts.recovery import AccountQueryScope

    initialized_directory(tmp_path)
    scenario = Scenario()
    entered, release = Event(), Event()

    class Terminal(SimulatedTerminal):
        def query(self, order_date, *, call=None):
            entered.set()
            assert release.wait(3)
            return super().query(order_date, call=call)

        def capabilities(self):
            from dataclasses import replace

            result = super().capabilities()
            return replace(
                result, features=tuple(replace(item, supported=True, available=True) for item in result.features)
            )

    scenario.terminal = Terminal(scenario.clock)
    runtime = Runtime(tmp_path, assemble=isolated_assembly(scenario))
    runtime.start()
    query = Thread(target=lambda: runtime.core.query_account(AccountQueryScope(scenario.security, Board.MAIN)))
    query.start()
    try:
        assert entered.wait(2)
        assert not runtime.close(Deadline(monotonic() + 0.02))
        assert runtime.core.get_ledger().cash == 10000
        with pytest.raises(StorageUnavailable):
            DataDirectory(tmp_path).acquire()
    finally:
        release.set()
        query.join(2)
        assert runtime.close(Deadline(monotonic() + 2))
