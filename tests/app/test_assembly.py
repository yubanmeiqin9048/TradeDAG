"""
实际模块装配使用离线 SDK/HTTP/窗口传输，不能借模式或能力宣称生产验收。
"""

from pathlib import Path
from threading import enumerate as enumerate_threads
from time import monotonic
from types import SimpleNamespace

import httpx
import pytest

from app.assembly import IsolatedTransports, SystemClock, assemble_modules
from app.config import load_configuration
from app.runtime import Runtime
from contracts.common import Deadline
from contracts.errors import ContractViolation
from contracts.lifecycle import ExecutionMode
from contracts.management import AutomationSettings
from tests.app.test_runtime import initialized_directory
from tests.modules.market.test_history import BaoSDK, TdxSDK
from tests.modules.test_terminal import OfflineWindows


class IsolatedBao(BaoSDK):
    def login(self):
        return SimpleNamespace(error_code="0")


def test_actual_assembly_constructs_without_work_then_starts_shared_core(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    calls = []
    transports = IsolatedTransports(
        httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(503)),
        TdxSDK(),
        IsolatedBao(),
        OfflineWindows(),
    )

    def assembly(config, storage, clock, gate, supervisor):
        return assemble_modules(config, storage, clock, gate, supervisor, isolated=transports)

    threads_before = {thread.ident for thread in enumerate_threads()}
    runtime = Runtime(tmp_path, assemble=assembly)
    assert {thread.ident for thread in enumerate_threads()} == threads_before
    assert not calls
    runtime.start()
    assert runtime.status().management_available
    assert runtime.core.get_pool("pool-1").configuration.source_id == "source-1"
    assert runtime.core.get_recovery().authorization.sell.enabled is False
    assert not calls
    assert runtime.close(Deadline(monotonic() + 2))


def test_explicit_simulation_rejects_unisolated_transports_before_constructing_modules(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    runtime = Runtime(tmp_path)
    with pytest.raises(ContractViolation, match="启动"):
        runtime.start()
    assert runtime.close(Deadline(monotonic() + 2))


def test_account_mismatch_preserves_database_before_starting_external_services(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    login_calls = []

    class Bao(IsolatedBao):
        def login(self):
            login_calls.append("login")
            return super().login()

    transports = IsolatedTransports(
        httpx.MockTransport(lambda request: httpx.Response(503)), TdxSDK(), Bao(), OfflineWindows()
    )

    def assembly(config, storage, clock, gate, supervisor):
        return assemble_modules(config, storage, clock, gate, supervisor, isolated=transports)

    runtime = Runtime(tmp_path, assemble=assembly)
    runtime.start()
    assert runtime.close(Deadline(monotonic() + 2))
    login_calls.clear()
    config = tmp_path / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("isolated-account", "different-account"), encoding="utf-8"
    )
    database = tmp_path / "trading.sqlite3"
    previous = database.read_bytes()
    rejected = Runtime(tmp_path, assemble=assembly)
    try:
        with pytest.raises(ContractViolation, match="启动"):
            rejected.start()
    finally:
        assert rejected.close(Deadline(monotonic() + 2))
    assert not login_calls
    assert database.read_bytes() == previous


def test_actual_query_works_with_failed_source_and_independent_simulated_record(tmp_path: Path) -> None:
    from acceptance.service import AcceptanceService
    from contracts.acceptance import (
        AcceptanceCapability,
        AcceptanceRecord,
        AcceptanceScope,
        ImplementationIdentity,
        Verification,
    )
    from contracts.common import Exchange, Security
    from contracts.market_rules import Board
    from contracts.recovery import AccountQueryScope
    from storage.sqlite.repositories import SQLiteStorage
    from tests.fakes.scenario import ControlledClock

    initialized_directory(tmp_path)
    config = tmp_path / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("isolated-account", "offline-account"), encoding="utf-8"
    )
    clock = ControlledClock()
    storage = SQLiteStorage.open(tmp_path)
    record = AcceptanceRecord(
        "independent-query",
        "terminal",
        "query",
        "当前查询",
        "passed",
        Verification.SIMULATED,
        "2023.03.30.0/contract-1",
        "isolated-independent-evidence",
        "独立隔离查询记录",
        clock.now(),
        ImplementationIdentity("xiadan", "2023.03.30.0/contract-1", True),
        AcceptanceCapability.QUERY,
        AcceptanceScope(
            Exchange.SZ, Board.MAIN, clock.now().date(), clock.now().date(), "原生日期", "", "offline-account"
        ),
        reviewed_by="independent-reviewer",
    )
    AcceptanceService(storage).record(record, storage)
    storage.close()

    class UnavailableBao(IsolatedBao):
        def login(self):
            raise RuntimeError("isolated-secret")

    transports = IsolatedTransports(
        httpx.MockTransport(lambda request: httpx.Response(503)), TdxSDK(), UnavailableBao(), OfflineWindows()
    )

    def assembly(config, storage, clock, gate, supervisor):
        return assemble_modules(config, storage, clock, gate, supervisor, isolated=transports)

    runtime = Runtime(tmp_path, assemble=assembly, clock=clock)
    runtime.start()
    try:
        assert runtime.status().management_available
        state = runtime.core.query_account(AccountQueryScope(Security(Exchange.SZ, "000001", True), Board.MAIN))
        assert "验收" in state.observations[-1].error
        assert state.observations[-1].result is not None and state.observations[-1].result.complete
        assert "isolated-secret" not in repr(runtime.status())
    finally:
        assert runtime.close(Deadline(110))


@pytest.mark.parametrize("default_servers", [False, True])
def test_production_constructor_does_not_create_sdk_threads_or_call_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, default_servers: bool
) -> None:
    from eltdx import transport

    original_transport = transport.SocketTransport
    selected_hosts = []

    def create_transport(**kwargs):
        selected_hosts.append(kwargs["hosts"])
        return original_transport(**kwargs)

    monkeypatch.setattr(transport, "SocketTransport", create_transport)
    initialized_directory(tmp_path)
    config_file = tmp_path / "config.toml"
    text = config_file.read_text(encoding="utf-8").replace('mode = "simulation"', 'mode = "production"')
    if default_servers:
        text = text.replace('host = "127.0.0.1"\nport = 7709\n', "")
    config_file.write_text(
        text,
        encoding="utf-8",
    )
    assert load_configuration(tmp_path, environment={}).mode == ExecutionMode.PRODUCTION
    from app.supervisor import Supervisor
    from core.send_gate import SynchronizedSendGate
    from storage.sqlite.repositories import SQLiteStorage

    clock = SystemClock()
    storage = SQLiteStorage.open(tmp_path)
    supervisor = Supervisor(clock)
    threads_before = {thread.ident for thread in enumerate_threads()}
    core = assemble_modules(
        load_configuration(tmp_path, environment={}), storage, clock, SynchronizedSendGate(), supervisor
    )
    assert selected_hosts == [None if default_servers else ["127.0.0.1:7709"]]
    assert {thread.ident for thread in enumerate_threads()} == threads_before
    assert core.get_ledger().cash == 10000
    assert core.automation_preview("buy").blockers
    assert core.save_automation_settings(AutomationSettings(8, False)).sell_interval_seconds == 8
    assert supervisor.close_resources(Deadline(monotonic() + 2))
    storage.close()
