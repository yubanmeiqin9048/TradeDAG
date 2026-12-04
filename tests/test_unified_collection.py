"""
从公共执行与账本接口验证全账户活动覆盖、归属和恢复准入。
"""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
from sqlite3 import Connection

import pytest

from app.terminal_api.context import CommandContext
from app.terminal_api.models import (
    Exchange,
    ExternalOrderReference,
    FillEvidence,
    Security,
    SendEvidence,
    SendStatus,
    Side,
)
from app.terminal_api.plugin import AccountEvidence, ActivityEvidence
from app.terminal_api.session import ManagedSession
from contracts.common import Rejected
from contracts.execution import Batch, Order
from contracts.ledger import UnitConfig
from execution_rules import WorkbenchExecution
from execution_rules.collection import AccountCollection
from execution_rules.store import EVIDENCE, ORDERS
from execution_rules.terminal import WorkbenchTerminal
from portfolio.ledger import WorkbenchLedger
from portfolio.storage import initialize_schema
from storage.workbench import WorkbenchDatabase
from tests.terminal_fake import OfflinePlugin, order_fact, position_fact
from tests.test_workbench_execution import Scene
from tests.test_workbench_ledger import RULE, allocate


class ActivityPlugin(OfflinePlugin):
    cash = D(60000)
    complete = True
    cash_available = True

    def __init__(self, config, clock):
        super().__init__(config, clock)
        self.ranges: list[tuple[date, date]] = []

    def account(self, context: CommandContext) -> AccountEvidence:
        return replace(
            super().account(context),
            available_cash=self.cash if self.cash_available else None,
            frozen_cash=D(0) if self.cash_available else None,
        )

    def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
        self.ranges.append((start_date, end_date))
        return replace(super().activity(start_date, end_date, context), complete=self.complete)


def setup_collection(tmp_path: Path):
    scene = Scene(tmp_path / "db")
    with scene.db.write() as tx:
        initialize_schema(tx)
    plugin = ActivityPlugin({"account_id": "test"}, scene.clock)
    terminal = WorkbenchTerminal(scene.db, scene.clock, ManagedSession(plugin, scene.clock))
    ledger = WorkbenchLedger(scene.db, scene.market, terminal, scene.clock)
    ledger.set_fee_rule(RULE, "fees")
    unit = ledger.create_unit(UnitConfig("甲", 2, "equal_batch"), "unit")
    allocate(ledger, unit.unit_id, 50000)
    execution = WorkbenchExecution(
        scene.db,
        scene.gate,
        ledger,
        scene.market,
        terminal,
        scene.clock,
        collect_account=lambda: collection.collect(),
        account_submission_check=lambda tx, plan: collection.require_submission(tx, plan),
    )
    collection = AccountCollection(execution, ledger, terminal)
    return scene, plugin, ledger, execution, collection, unit


def test_cross_day_backfill_preserves_identity_and_never_reallocates(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    collection.collect()
    baseline_day = scene.clock.now().date()
    scene.clock.at += timedelta(days=3)
    fill = FillEvidence(
        ExternalOrderReference("test", baseline_day, "007"),
        baseline_day,
        "f1",
        Security(Exchange.SH, "600001"),
        Side.BUY,
        200,
        D(12000),
        None,
        scene.clock.now() - timedelta(days=3) + timedelta(seconds=1),
    )
    plugin.control.fills = (fill,)
    plugin.control.holdings = (position_fact("600001", "SH", 200, 200),)
    plugin.cash = D(47976)
    collection.collect()
    assert plugin.ranges[-1] == (baseline_day, scene.clock.now().date())
    with scene.db.read() as tx:
        assert ledger.get_unit(tx, unit.unit_id).cash == D(47976)
        assert ledger.positions(tx, ()) == ()
    scene.clock.at += timedelta(seconds=6)
    collection.collect()
    with scene.db.read() as tx:
        assert ledger.get_unit(tx, unit.unit_id).cash == D(47976)
    intent = replace(
        scene.intent("600002", "n", 0), position=replace(scene.intent("600002", "n", 0).position, unit_id=unit.unit_id)
    )
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    plugin.complete = False
    scene.clock.at += timedelta(seconds=6)
    collection.collect()
    with pytest.raises(Rejected):
        execution.confirm_plan(plan.plan_id)
    assert plugin.control.commands == []


def test_incomplete_history_cannot_advance_coverage_after_restart(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, _unit = setup_collection(tmp_path)
    collection.collect()
    start = scene.clock.now().date()
    scene.clock.at += timedelta(days=4)
    plugin.complete = False
    restarted = AccountCollection(execution, ledger, collection.terminal)
    restarted.collect()
    plugin.complete = True
    scene.clock.at += timedelta(seconds=6)
    restarted.collect()
    assert plugin.ranges[-2:] == [(start, scene.clock.now().date())] * 2


def test_unknown_submission_cannot_be_reclassified_as_manual(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    collection.collect()
    intent = scene.intent("600001", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    plugin.control.send = lambda request, context: SendEvidence(SendStatus.UNKNOWN, None, "未确认发送结果")
    order = execution.confirm_plan(plan.plan_id)
    scene.clock.at += timedelta(seconds=6)
    plugin.control.fills = (
        FillEvidence(
            ExternalOrderReference("test", scene.clock.now().date(), "007"),
            scene.clock.now().date(),
            "f",
            Security(Exchange.SH, "600001"),
            Side.BUY,
            100,
            D(1000),
            None,
            scene.clock.now(),
        ),
    )
    plugin.control.holdings = (position_fact("600001", "SH", 100, 0),)
    plugin.cash = D(58995)
    collection.collect()
    with scene.db.read() as tx:
        assert ledger.get_unit(tx, unit.unit_id).cash == 50000
        assert ledger.get_unit(tx, unit.unit_id).reserved_cash > 0
        assert ledger.positions(tx, ()) == ()
    assert execution.get_order(order.order_id).external_order_id is None


def test_repeated_consumers_do_not_postpone_collection_round(tmp_path: Path) -> None:
    scene, plugin, _, _, collection, _ = setup_collection(tmp_path)
    collection.collect()
    initial = len(plugin.ranges)
    for _ in range(5):
        scene.clock.at += timedelta(seconds=1)
        collection.collect()
    assert len(plugin.ranges) == initial + 1


def test_repeated_terminal_observations_refresh_evidence_without_appending(tmp_path: Path) -> None:
    scene, plugin, _, execution, collection, unit = setup_collection(tmp_path)
    collection.collect()
    intent = scene.intent("600001", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    order = execution.confirm_plan(plan.plan_id)
    assert order.external_order_id is not None
    for status, fact, reconciliation in (
        ("已报", "accepted", "tracking"),
        ("已撤", "remainder_cancelled", "reconciled"),
    ):
        plugin.control.orders = (
            order_fact(
                "600001",
                "SH",
                "买入",
                order.external_order_id,
                scene.clock.now().strftime("%Y%m%d"),
                quantity=plan.shares,
                filled=0,
                price=str(plan.limit_price),
                status=status,
                cancelled=plan.shares if status == "已撤" else 0,
                amount=0,
            ),
        )
        scene.clock.at += timedelta(seconds=7)
        collection.collect()
        with scene.db.read() as tx:
            before = EVIDENCE.select(tx, order_id=order.order_id)
        assert before[-1].fact == fact
        assert execution.get_order(order.order_id).reconciliation == reconciliation

        scene.clock.at += timedelta(seconds=7)
        collection.collect()
        with scene.db.read() as tx:
            after = EVIDENCE.select(tx, order_id=order.order_id)
        assert after == (*before[:-1], replace(before[-1], observed_at=scene.clock.now()))
        assert execution.get_order(order.order_id).reconciliation == reconciliation

    assert {e.fact for e in after} >= {"accepted", "remainder_cancelled"}

    manual = replace(after[-1], evidence_id="manual")
    execution.reconcile_order(order.order_id, manual, "manual-key")
    scene.clock.at += timedelta(seconds=7)
    collection.collect()
    with scene.db.read() as tx:
        rows = EVIDENCE.select(tx, order_id=order.order_id)
    assert rows[:-1] == (*after, manual)
    assert rows[-1].observed_at == scene.clock.now()
    assert execution.reconcile_order(order.order_id, manual, "manual-key").reconciliation == "reconciled"


def test_cash_blocker_recovers_without_a_new_fill(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    collection.collect()
    intent = scene.intent("600002", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    plugin.cash_available = False
    restarted = AccountCollection(execution, ledger, collection.terminal)
    restarted.collect()
    with scene.db.read() as tx, pytest.raises(Rejected):
        restarted.require_submission(tx, plan)
    plugin.cash_available = True
    scene.clock.at += timedelta(seconds=6)
    restarted.collect()
    with scene.db.read() as tx:
        restarted.require_submission(tx, plan)


def test_late_contract_during_classification_cannot_double_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    分类快照关闭后提交迟到合同号，身份重验须阻止同一成交被归为人工成交。
    """
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    collection.collect()
    intent = scene.intent("600001", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    plugin.control.send = lambda request, context: SendEvidence(SendStatus.UNKNOWN, None, "未知")
    order = execution.confirm_plan(plan.plan_id)
    scene.clock.at += timedelta(seconds=6)
    plugin.control.fills = (
        FillEvidence(
            ExternalOrderReference("test", scene.clock.now().date(), "007"),
            scene.clock.now().date(),
            "f",
            Security(Exchange.SH, "600001"),
            Side.BUY,
            100,
            D(1000),
            None,
            scene.clock.now(),
        ),
    )
    original, original_read = ORDERS.select, WorkbenchDatabase.read
    calls = 0
    late_contract = False

    def select(tx: Connection, **fields: str) -> tuple[Order, ...]:
        nonlocal calls, late_contract
        calls += 1
        if calls == 2:
            late_contract = True
        return original(tx, **fields)

    @contextmanager
    def read(db: WorkbenchDatabase) -> Generator[Connection]:
        nonlocal late_contract
        with original_read(db) as tx:
            yield tx
        if db is scene.db and late_contract:
            late_contract = False
            # 必须释放分类快照的读锁后再提交，否则只会触发 SQLite 锁超时。
            with scene.db.write() as writer:
                current = ORDERS.get(writer, order.order_id)
                ORDERS.put(writer, order.order_id, replace(current, external_order_id="007"))
                writer.execute("UPDATE ex_origin SET external_id='007' WHERE id=?", (order.order_id,))

    monkeypatch.setattr(ORDERS, "select", select)
    monkeypatch.setattr(WorkbenchDatabase, "read", read)
    collection.collect()
    with scene.db.read() as tx:
        assert ORDERS.get(tx, order.order_id).external_order_id == "007"
        assert tx.execute("SELECT external_id FROM ex_origin WHERE id=?", (order.order_id,)).fetchone() == ("007",)
        assert ledger.external_trades(tx) == ()
        assert ledger.positions(tx, ()) == ()
        assert (
            tx.execute("SELECT reason FROM wb_collection").fetchone()[0]
            == "人工成交分类期间本地原单身份变化，等待重新核对"
        )


def test_asset_mismatch_keeps_rolled_back_trade_scopes(tmp_path: Path) -> None:
    scene, plugin, ledger, _, collection, _ = setup_collection(tmp_path)
    collection.collect()
    scene.clock.at += timedelta(seconds=6)
    plugin.control.fills = (
        FillEvidence(
            ExternalOrderReference("test", scene.clock.now().date(), "manual"),
            scene.clock.now().date(),
            "f",
            Security(Exchange.SH, "600001"),
            Side.BUY,
            100,
            D(1000),
            None,
            scene.clock.now(),
        ),
    )
    plugin.cash = D(58995)
    plugin.control.holdings = (position_fact("600001", "SH", 100, 0), position_fact("600002", "SH", 100, 100))
    collection.collect()
    with scene.db.read() as tx:
        assert ledger.external_trades(tx) == ()
        scopes = set(tx.execute("SELECT scope,market,code FROM wb_collection_blocker"))
        assert {("security", "SH", "600001"), ("security", "SH", "600002")} <= scopes


def test_reconnect_cannot_reuse_a_recent_collection(tmp_path: Path) -> None:
    _, plugin, _, _, collection, _ = setup_collection(tmp_path)
    collection.collect()
    before = len(plugin.ranges)
    collection.reconnect()
    assert len(plugin.ranges) == before + 1


def test_authorized_plan_retry_preserves_fixed_plan_without_collecting_activity(tmp_path: Path) -> None:
    scene, plugin, _, execution, collection, unit = setup_collection(tmp_path)
    collection.collect()
    intent = scene.intent("600001", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    plugin.cash_available = False
    collection.terminal.invalidate_account()
    with pytest.raises(Rejected):
        execution.confirm_plan(plan.plan_id)
    assert execution.get_plan(plan.plan_id) == replace(plan, status="authorized", reason="等待有效账户证据")

    plugin.cash_available = True
    collection.terminal.invalidate_account()
    reads = len(plugin.ranges)
    execution.retry_authorized_plans()
    execution.retry_authorized_plans()

    assert execution.get_plan(plan.plan_id) == replace(plan, status="submitted")
    assert len(plugin.control.commands) == 1
    assert len(plugin.ranges) == reads


def test_single_reconciliation_books_manual_fill_without_changing_collection_cooldown(tmp_path: Path) -> None:
    scene, plugin, ledger, _, collection, unit = setup_collection(tmp_path)
    collection.collect()
    reads = len(plugin.ranges)
    scene.clock.at += timedelta(seconds=1)
    plugin.control.fills = (
        FillEvidence(
            ExternalOrderReference("test", scene.clock.now().date(), "manual"),
            scene.clock.now().date(),
            "f1",
            Security(Exchange.SH, "600001"),
            Side.BUY,
            200,
            D(12000),
            None,
            scene.clock.now(),
        ),
    )
    plugin.control.holdings = (position_fact("600001", "SH", 200, 0),)
    plugin.cash = D(47976)

    collection.reconciliation.reconcile()
    with scene.db.read() as tx:
        assert ledger.get_unit(tx, unit.unit_id).cash == D(47976)
        assert len(ledger.external_trades(tx)) == 1
        assert ledger.positions(tx, ()) == ()
    assert len(plugin.ranges) == reads + 1

    collection.collect()
    assert len(plugin.ranges) == reads + 1
    scene.clock.at += timedelta(seconds=4)
    collection.collect()
    assert len(plugin.ranges) == reads + 2
    with scene.db.read() as tx:
        assert ledger.get_unit(tx, unit.unit_id).cash == D(47976)
        assert len(ledger.external_trades(tx)) == 1
