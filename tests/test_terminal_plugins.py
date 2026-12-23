from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from account import AccountCollection, AccountReadiness, AccountService
from app.orchestration import WorkbenchOrchestrator
from app.plugin_api import ConfigValue, PluginContext
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from app.plugins import PluginManager
from contracts.execution import Batch
from contracts.ledger import UnitConfig
from execution_rules import WorkbenchExecution
from execution_rules.terminal import WorkbenchTerminal
from portfolio import WorkbenchLedger
from storage.database import WorkbenchDatabase
from storage.settings import Settings
from tests.terminal_fake import Control, OfflinePlugin, offline_descriptor
from tests.test_execution import Scene
from tests.test_ledger import RULE, allocate, register_fixture_orchestrator


@contextmanager
def _services(
    scene: Scene, control: Control, *, available: bool = True
) -> Generator[tuple[WorkbenchTerminal, WorkbenchLedger, AccountService, WorkbenchExecution, AccountCollection]]:
    class Plugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

    assert isinstance(scene.db, WorkbenchDatabase)
    settings = Settings(scene.db)
    manager = PluginManager(settings, scene.clock, plugins=(offline_descriptor(Plugin),) if available else ())
    terminal = WorkbenchTerminal(scene.db, scene.clock, manager.single_capability(TERMINAL_CAPABILITY_ID))
    try:
        ledger = WorkbenchLedger(scene.db, scene.market, scene.clock)
        account = AccountService(scene.db, ledger, scene.clock)
        readiness = AccountReadiness(account, scene.clock)
        execution = WorkbenchExecution(
            scene.db,
            scene.gate,
            ledger,
            scene.market,
            terminal,
            scene.clock,
            submission_resources=account.account_resources,
            account_submission_check=readiness.require_submission,
        )
        collection = AccountCollection(execution, ledger, terminal, account, readiness=readiness)
        orchestrator = WorkbenchOrchestrator(scene.db, scene.clock, account, execution, collection)
        register_fixture_orchestrator(account, orchestrator)
        execution.recover()
        yield terminal, ledger, account, execution, collection
    finally:
        manager.close()


@pytest.fixture
def terminal_setup(tmp_path: Path) -> tuple[Scene, Control]:
    scene = Scene(tmp_path / "db", persistent=True)
    assert isinstance(scene.db, WorkbenchDatabase)
    settings = Settings(scene.db)
    settings.save_plugin_config("xiadan", {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"})
    settings.set_single_selection("terminal", "xiadan")
    return scene, Control(scene.clock)


def test_configuration_reconnects_and_preserves_unit_after_restart(terminal_setup) -> None:
    scene, control = terminal_setup
    with _services(scene, control) as (_, ledger, account, _, _):
        unit = ledger.create_unit(UnitConfig("原单元", 2))
        allocate(account, unit.unit_id, 2005)
        with scene.db.read() as tx:
            before = ledger.get_unit(tx, unit.unit_id)
    with _services(scene, control) as (terminal, ledger, _account, _, collection):
        assert isinstance(scene.db, WorkbenchDatabase)
        assert terminal.session is not None
        control.identity = lambda: (_ for _ in ()).throw(RuntimeError("尚未登录"))
        assert collection.reconnect().checks.identity.state == "unverified"
        control.identity = lambda: "test"
        assert collection.reconnect().complete
        assert terminal.observation is not None and terminal.observation[1] is True
        with scene.db.read() as tx:
            assert ledger.get_unit(tx, unit.unit_id) == before
        control.identity = lambda: "other"
        assert not collection.reconnect().complete
        assert control.commands == []


def test_unknown_send_preserves_reservation_through_reconnect_and_missing_plugin(terminal_setup, monkeypatch) -> None:
    scene, control = terminal_setup
    with _services(scene, control) as (terminal, ledger, account, execution, collection):
        unit = ledger.create_unit(UnitConfig("原单元", 2))
        ledger.set_fee_rule(RULE)
        allocate(account, unit.unit_id, 6000)
        intent = scene.intent("600001", "buy", 0)
        intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
        (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
        assert collection.reconcile().complete
        send = control.send

        def lost_reply(command, context):
            send(command, context)
            raise TimeoutError("已发送但回报丢失")

        monkeypatch.setattr(control, "send", lost_reply)
        order = execution.confirm_plan(plan.plan_id)
        assert order.external_order_id is None and order.termination == "unknown"
        with scene.db.read() as tx:
            reserves = ledger.reservations(tx, ())
        assert reserves
        assert collection.reconnect().complete
        assert terminal.observation is not None and terminal.observation[1] is True
        assert execution.confirm_plan(plan.plan_id).order_id == order.order_id
        with scene.db.read() as tx:
            assert ledger.reservations(tx, ()) == reserves
    for available in (False, True):
        with _services(scene, control, available=available) as (terminal, ledger, _account, execution, collection):
            assert collection.reconnect().complete == available
            assert (terminal.session is not None) == available
            with scene.db.read() as tx:
                assert ledger.reservations(tx, ()) == reserves
            assert execution.get_order(order.order_id).termination == "unknown"
    assert len(control.commands) == 1
