from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Literal

import pytest
from tradedag_sdk import (
    BEIJING,
    BookLevel,
    ConfigValue,
    History,
    InputSpec,
    PluginContext,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.terminal import TERMINAL_CAPABILITY_ID, OrderRequest, SendEvidence, SendGate

from tests.support.scenes import Clock
from tests.support.terminal_fake import Control, OfflinePlugin, offline_descriptor
from tradedag.formula.models import ConstantValue
from tradedag.kernel.tx import ReadTx
from tradedag.kernel.types import PositionKey, Side
from tradedag.market.models import DragonBoard, LimitEvents, MarketData
from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.plugin_host import PluginManager
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading import (
    AccountCollection,
    AccountReadiness,
    AccountService,
    TradingCoordinator,
    WorkbenchExecution,
    WorkbenchLedger,
    WorkbenchTerminal,
    create_execution_origin_store,
)
from tradedag.trading.models import (
    Allocation,
    Batch,
    FeeRule,
    Intent,
    Pricing,
    SubmissionPermissions,
    TradeRule,
    TradeSizing,
    TradingEnvironment,
    UnitConfig,
)

RULE = FeeRule(D("0.002"), D(5), D(0), D("0.001"), D("0.00025"), D(5))


class _Market(MarketData):
    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> History:
        del security, spec, as_of, deadline, refresh
        raise AssertionError("规划不应读取历史行情")

    def history_many(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> dict[Security, History | Problem]:
        del securities, spec, as_of, deadline, refresh
        raise AssertionError("规划不应读取历史行情")

    def held_days(self, bought: date, as_of: date) -> int:
        raise AssertionError("持有日数由账本负责")

    def stamp(self, kind: str) -> Stamp:
        return Stamp(kind, self.clock.at, None, self.clock.at.astimezone(BEIJING).date(), "行情替身")

    def trading_day(self, day: date) -> Literal["open"]:
        del day
        return "open"

    def previous_trading_days(self, as_of: date, count: int) -> tuple[date, ...]:
        return tuple(as_of - timedelta(days=offset) for offset in reversed(range(count)))

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        del as_of, deadline
        return tuple(DragonBoard(self.stamp("龙虎榜"), day, None) for day in days)

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        del as_of, deadline
        return LimitEvents(self.stamp("事件"), frozenset(days), (), days)

    def supplement_limit_events(
        self, security: Security, events: LimitEvents, as_of: datetime, deadline: datetime
    ) -> LimitEvents:
        del security, as_of, deadline
        return events

    def cached_name(self, security: Security) -> str | None:
        del security
        return None

    def quote(self, security: Security, deadline: datetime) -> Quote:
        del deadline
        levels = tuple(BookLevel(i, D(9 + i), D(200)) for i in range(1, 6))
        return Quote(
            security,
            self.stamp("报价"),
            D(10),
            None,
            D(10),
            None,
            levels,
            levels,
            self.stamp("盘口"),
            None,
            None,
            None,
            None,
            (),
        )

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        del deadline, financial
        return SecurityFacts(
            replace(security, name="股票"),
            self.stamp("状态"),
            True,
            False,
            False,
            upper_limit=D(15),
            lower_limit=D(8),
        )

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        del fields
        return {security: self.quote(security, deadline) for security in securities}

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        del fields
        return {security: self.facts(security, deadline) for security in securities}


class _Gate:
    authorized = True

    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions:
        del tx, workflow_id, run_id, now
        return SubmissionPermissions(live=self.authorized, simulated=self.authorized)

    def require_submission(
        self,
        tx: ReadTx,
        workflow_id: str,
        run_id: str,
        now: datetime,
        *,
        environment: TradingEnvironment = "live",
    ) -> None:
        del tx, workflow_id, run_id, now, environment
        if not self.authorized:
            raise Rejected(Problem("unauthorized", "本轮未获授权"))


class _Scene:
    def __init__(self, directory: Path) -> None:
        self.db = replace(WorkbenchDatabase.initialize(directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
        self.clock = Clock()
        self.gate = _Gate()
        self.market = _Market(self.clock)

    def intent(
        self,
        code: str,
        node: str,
        priority: int,
        rule: TradeRule | None = None,
        side: Side = "buy",
        shares: int = 5900,
    ) -> Intent:
        sizing = (
            TradeSizing("fixed_shares", ConstantValue(float(shares), "shares")) if side == "buy" else TradeSizing("all")
        )
        return Intent(
            node + code,
            "r" + node,
            node,
            0,
            PositionKey("u", Security("SH", code)),
            side,
            sizing,
            rule or TradeRule(priority, Pricing("counterparty", 1)),
            self.clock.at + timedelta(minutes=3),
        )


def _allocate(coordinator: TradingCoordinator, account: AccountService, uid: str, cash: int) -> None:
    reconciled = coordinator.refresh_account()
    assert reconciled.snapshot is not None
    preview = account.preview_allocation(
        Allocation(unit_id=uid, account_snapshot_id=reconciled.snapshot.account_snapshot_id, cash=D(cash), lots=())
    )
    coordinator.confirm_allocation(preview.allocation_id)


@contextmanager
def _services(
    scene: _Scene, control: Control, *, available: bool = True
) -> Generator[
    tuple[WorkbenchTerminal, WorkbenchLedger, AccountService, WorkbenchExecution, AccountCollection, TradingCoordinator]
]:
    class Plugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

    settings = Settings(scene.db)
    manager = PluginManager(settings, scene.clock, plugins=(offline_descriptor(Plugin),) if available else ())
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        manager.single_capability(TERMINAL_CAPABILITY_ID),
        origin_store=create_execution_origin_store(),
    )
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
        coordinator = TradingCoordinator(scene.db, scene.clock, ledger, account, execution, collection)
        execution.recover()
        yield terminal, ledger, account, execution, collection, coordinator
    finally:
        manager.close()


@pytest.fixture
def terminal_setup(tmp_path: Path) -> tuple[_Scene, Control]:
    scene = _Scene(tmp_path / "db")
    settings = Settings(scene.db)
    settings.save_plugin_config("xiadan", {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"})
    settings.set_single_selection("terminal", "xiadan")
    return scene, Control(scene.clock)


def test_configuration_reconnects_and_preserves_unit_after_restart(
    terminal_setup: tuple[_Scene, Control], monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, control = terminal_setup
    with _services(scene, control) as (_, ledger, account, _, _, coordinator):
        unit = ledger.create_unit(UnitConfig("原单元", 2))
        _allocate(coordinator, account, unit.unit_id, 2005)
        with scene.db.read() as tx:
            before = ledger.get_unit(tx, unit.unit_id)
    with _services(scene, control) as (terminal, ledger, _account, _, collection, _):
        assert terminal.session is not None
        monkeypatch.setattr(control, "identity", lambda: (_ for _ in ()).throw(RuntimeError("尚未登录")))
        assert collection.reconnect().checks.identity.state == "unverified"
        monkeypatch.setattr(control, "identity", lambda: "test")
        assert collection.reconnect().complete
        assert terminal.observation is not None and terminal.observation[1] is True
        with scene.db.read() as tx:
            assert ledger.get_unit(tx, unit.unit_id) == before
        monkeypatch.setattr(control, "identity", lambda: "other")
        assert not collection.reconnect().complete
        assert control.commands == []


def test_unknown_send_preserves_reservation_through_reconnect_and_missing_plugin(
    terminal_setup: tuple[_Scene, Control], monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, control = terminal_setup
    with _services(scene, control) as (terminal, ledger, account, execution, collection, coordinator):
        unit = ledger.create_unit(UnitConfig("原单元", 2))
        ledger.set_fee_rule(RULE)
        _allocate(coordinator, account, unit.unit_id, 6000)
        intent = scene.intent("600001", "buy", 0)
        intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
        (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
        assert collection.reconcile().complete
        send = control.send

        def lost_reply(command: OrderRequest, context: SendGate) -> SendEvidence:
            send(command, context)
            raise TimeoutError("已发送但回报丢失")

        monkeypatch.setattr(control, "send", lost_reply)
        order = coordinator.confirm_plan(plan.plan_id)
        assert order.external_order_id is None and order.termination == "unknown"
        with scene.db.read() as tx:
            reserves = ledger.reservations(tx, ())
        assert reserves
        assert collection.reconnect().complete
        assert terminal.observation is not None and terminal.observation[1] is True
        assert coordinator.confirm_plan(plan.plan_id).order_id == order.order_id
        with scene.db.read() as tx:
            assert ledger.reservations(tx, ()) == reserves
    for available in (False, True):
        with _services(scene, control, available=available) as (terminal, ledger, _account, execution, collection, _):
            assert collection.reconnect().complete == available
            assert (terminal.session is not None) == available
            with scene.db.read() as tx:
                assert ledger.reservations(tx, ()) == reserves
            assert execution.get_order(order.order_id).termination == "unknown"
    assert len(control.commands) == 1
