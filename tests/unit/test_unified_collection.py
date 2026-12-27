from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from tradedag_sdk.terminal import (
    AccountEvidence,
    ActivityEvidence,
    ExternalOrderRef,
    FillEvidence,
    ReconciliationEvidence,
    SendEvidence,
    StopSignal,
    TerminalSecurity,
)

from tests.support.terminal_fake import OfflineTerminal, order_fact, position_fact
from tests.unit.test_execution import Scene
from tests.unit.test_ledger import RULE, allocate, register_fixture_orchestrator
from tradedag.kernel.types import Rejected
from tradedag.trading.account import AccountCollection, AccountReadiness, AccountService
from tradedag.trading.account._sql import AccountStore
from tradedag.trading.coordinator import TradingCoordinator
from tradedag.trading.execution.service import WorkbenchExecution, create_execution_origin_store
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.models import Batch, UnitConfig
from tradedag.trading.venues.terminal import TerminalDispatchHooks, TerminalSession, WorkbenchTerminal


class ActivityPlugin(OfflineTerminal):
    cash = D(60000)
    complete = True
    cash_available = True
    activity_error: str | None = None
    omit_activity = False
    omit_freezes = False

    def __init__(self, config, clock):
        super().__init__(config, clock)
        self.ranges: list[tuple[date, date]] = []

    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        return replace(
            super().account(deadline, stop=stop),
            available_cash=self.cash if self.cash_available else None,
            frozen_cash=D(0) if self.cash_available else None,
            freezes=None if self.omit_freezes else (),
        )

    def activity(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ActivityEvidence:
        self.ranges.append((start_date, end_date))
        return replace(super().activity(start_date, end_date, deadline, stop=stop), complete=self.complete)

    def reconciliation(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ReconciliationEvidence:
        evidence = super().reconciliation(start_date, end_date, deadline, stop=stop)
        if self.omit_activity:
            return replace(evidence, activity=None, activity_error=self.activity_error)
        if self.activity_error is not None:
            return replace(evidence, activity_error=self.activity_error)
        return evidence


def setup_collection(tmp_path: Path):
    scene = Scene(tmp_path / "db")
    plugin = ActivityPlugin({"account_id": "test"}, scene.clock)
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        TerminalSession(plugin, scene.clock),
        origin_store=create_execution_origin_store(),
    )
    ledger = WorkbenchLedger(scene.db, scene.market, scene.clock)
    account = AccountService(scene.db, ledger, scene.clock)
    readiness = AccountReadiness(account, scene.clock)
    ledger.set_fee_rule(RULE)
    unit = ledger.create_unit(UnitConfig("甲", 2))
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
    orchestrator = TradingCoordinator(scene.db, scene.clock, ledger, account, execution, collection)
    register_fixture_orchestrator(account, orchestrator)
    allocate(account, unit.unit_id, 50000)
    return scene, plugin, ledger, execution, collection, unit


def test_failed_activity_backs_off_and_unchanged_success_resets_cadence(tmp_path: Path, monkeypatch) -> None:
    scene, plugin, _ledger, execution, collection, unit = setup_collection(tmp_path)
    intent = scene.intent("600001", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    order = execution.confirm_plan(plan.plan_id, hooks=TerminalDispatchHooks(on_dispatch=execution.mark_dispatched))
    assert order.external_order_id is not None
    sent = scene.clock.now()
    plugin.control.orders = (
        order_fact(
            "600001",
            "SH",
            "买入",
            order.external_order_id,
            "20261120",
            quantity=plan.shares,
            filled=0,
            price=plan.limit_price,
            status="已报",
            cancelled=0,
            amount=0,
        ),
    )
    activity_reads: list[datetime] = []
    asset_reads: list[datetime] = []
    activity_fails = True
    original_activity, original_account = plugin.activity, plugin.account

    def activity(start: date, end: date, deadline: datetime, *, stop: StopSignal | None = None) -> ActivityEvidence:
        activity_reads.append(scene.clock.now())
        if activity_fails:
            raise TimeoutError
        return original_activity(start, end, deadline, stop=stop)

    def account(deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        asset_reads.append(scene.clock.now())
        return original_account(deadline, stop=stop)

    monkeypatch.setattr(plugin, "activity", activity)
    monkeypatch.setattr(plugin, "account", account)
    scene.clock.at = sent + timedelta(seconds=1.9)
    assert not collection.tracking_due(scene.clock.now())
    for count, (due, early) in enumerate(((2, 5.9), (6, 13.9), (14, 29.9), (30, 45.9)), start=1):
        scene.clock.at = sent + timedelta(seconds=due)
        assert collection.tracking_due(scene.clock.now())
        collection.collect()
        assert len(activity_reads) == count
        assert collection.status_evidence()[1] is not None
        scene.clock.at = sent + timedelta(seconds=early)
        assert not collection.tracking_due(scene.clock.now())
        collection.collect()
        assert len(activity_reads) == count

    activity_fails = False
    for due, count in ((46, 5), (48, 6)):
        scene.clock.at = sent + timedelta(seconds=due)
        assert collection.tracking_due(scene.clock.now())
        collection.collect()
        assert len(activity_reads) == count
        assert collection.status_evidence() == (scene.clock.now(), None)
        assert execution.get_order(order.order_id).acceptance == "accepted"
        scene.clock.at += timedelta(seconds=1.9)
        assert not collection.tracking_due(scene.clock.now())
    assert activity_reads == [sent + timedelta(seconds=n) for n in (2, 6, 14, 30, 46, 48)]
    assert asset_reads == []


def test_cross_day_backfill_preserves_identity_and_never_reallocates(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    collection.reconcile()
    baseline_day = scene.clock.now().date()
    scene.clock.at += timedelta(days=3)
    fill = FillEvidence(
        ExternalOrderRef("test", baseline_day, "007"),
        baseline_day,
        "f1",
        TerminalSecurity("SH", "600001"),
        "buy",
        200,
        D(12000),
        scene.clock.now() - timedelta(days=3) + timedelta(seconds=1),
    )
    plugin.control.fills = (fill,)
    plugin.control.holdings = (position_fact("600001", "SH", 200, 200),)
    plugin.cash = D(47976)
    collection.reconcile()
    assert plugin.ranges[-1] == (baseline_day, scene.clock.now().date())
    with scene.db.read() as tx:
        assert ledger.get_unit(tx, unit.unit_id).cash == D(47976)
        assert ledger.positions(tx, ()) == ()
    scene.clock.at += timedelta(seconds=6)
    collection.reconcile()
    with scene.db.read() as tx:
        assert ledger.get_unit(tx, unit.unit_id).cash == D(47976)
    intent = replace(
        scene.intent("600002", "n", 0), position=replace(scene.intent("600002", "n", 0).position, unit_id=unit.unit_id)
    )
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    plugin.complete = False
    scene.clock.at += timedelta(seconds=6)
    collection.reconcile()
    with pytest.raises(Rejected):
        execution.confirm_plan(plan.plan_id)
    assert plugin.control.commands == []


def test_incomplete_history_cannot_advance_coverage_after_restart(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, _unit = setup_collection(tmp_path)
    collection.reconcile()
    start = scene.clock.now().date()
    scene.clock.at += timedelta(days=4)
    plugin.complete = False
    restarted = AccountCollection(execution, ledger, collection.terminal, collection.account)
    restarted.reconcile()
    plugin.complete = True
    scene.clock.at += timedelta(seconds=6)
    restarted.reconcile()
    assert plugin.ranges[-2:] == [(start, scene.clock.now().date())] * 2


def test_unknown_submission_cannot_be_reclassified_as_manual(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    assert collection.reconcile().complete
    intent = scene.intent("600001", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    plugin.control.send = lambda request, gate: SendEvidence("unknown", None, "未确认发送结果")
    order = execution.confirm_plan(plan.plan_id)
    scene.clock.at += timedelta(seconds=6)
    plugin.control.fills = (
        FillEvidence(
            ExternalOrderRef("test", scene.clock.now().date(), "007"),
            scene.clock.now().date(),
            "f",
            TerminalSecurity("SH", "600001"),
            "buy",
            100,
            D(1000),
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


def test_contradiction_after_reconciliation_blocks_only_affected_assets(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    assert collection.reconcile().complete
    intent = scene.intent("600001", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    order = execution.confirm_plan(plan.plan_id)
    assert order.external_order_id is not None
    day = scene.clock.now().date()

    def original(status: str, filled: int, cancelled: int, amount: int):
        return order_fact(
            "600001",
            "SH",
            "买入",
            order.external_order_id,
            day.strftime("%Y%m%d"),
            quantity=plan.shares,
            filled=filled,
            price=str(plan.limit_price),
            status=status,
            cancelled=cancelled,
            amount=amount,
        )

    plugin.control.orders = (original("已撤", 0, plan.shares, 0),)
    scene.clock.at += timedelta(seconds=7)
    collection.collect()
    assert execution.get_order(order.order_id).reconciliation == "reconciled"

    scene.clock.at += timedelta(seconds=7)
    plugin.control.orders = (original("已报", 100, 0, 1000),)
    plugin.control.fills = (
        FillEvidence(
            ExternalOrderRef("test", day, order.external_order_id),
            day,
            "late",
            TerminalSecurity("SH", "600001"),
            "buy",
            100,
            D(1000),
            scene.clock.now(),
        ),
    )
    plugin.control.holdings = (position_fact("600001", "SH", 100, 0),)
    collection.reconcile()
    assert execution.get_order(order.order_id).reconciliation == "reconciled"
    with scene.db.read() as tx:
        assert ledger.positions(tx, ()) == ()
        assert ledger.get_unit(tx, unit.unit_id).cash == 50000
        scopes = {
            (
                issue.scope,
                issue.security.market if issue.security else "",
                issue.security.code if issue.security else "",
            )
            for issue in AccountStore().list_blockers(tx)
        }
    assert scopes == {("cash", "", ""), ("security", "SH", "600001")}


def test_cash_blocker_recovers_without_a_new_fill(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    collection.reconcile()
    intent = scene.intent("600002", "n", 0)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    plugin.cash_available = False
    restarted = AccountCollection(execution, ledger, collection.terminal, collection.account)
    assert not restarted.reconcile().complete
    with scene.db.read() as tx, pytest.raises(Rejected):
        restarted.require_submission(tx, plan)
    plugin.cash_available = True
    scene.clock.at += timedelta(seconds=6)
    assert restarted.reconcile().complete
    with scene.db.read() as tx:
        restarted.require_submission(tx, plan)


def test_asset_mismatch_keeps_rolled_back_trade_scopes(tmp_path: Path) -> None:
    scene, plugin, ledger, _, collection, _ = setup_collection(tmp_path)
    collection.reconcile()
    scene.clock.at += timedelta(seconds=6)
    plugin.control.fills = (
        FillEvidence(
            ExternalOrderRef("test", scene.clock.now().date(), "manual"),
            scene.clock.now().date(),
            "f",
            TerminalSecurity("SH", "600001"),
            "buy",
            100,
            D(1000),
            scene.clock.now(),
        ),
    )
    plugin.cash = D(58995)
    plugin.control.holdings = (position_fact("600001", "SH", 100, 0), position_fact("600002", "SH", 100, 100))
    collection.reconcile()
    with scene.db.read() as tx:
        assert ledger.external_trades(tx) == ()
        scopes = {
            (
                issue.scope,
                issue.security.market if issue.security else "",
                issue.security.code if issue.security else "",
            )
            for issue in AccountStore().list_blockers(tx)
        }
        assert {("security", "SH", "600001"), ("security", "SH", "600002")} <= scopes


def test_reconnect_cannot_reuse_a_recent_collection(tmp_path: Path) -> None:
    _, plugin, _, _, collection, _ = setup_collection(tmp_path)
    collection.reconcile()
    before = len(plugin.ranges)
    collection.reconnect()
    assert len(plugin.ranges) == before + 1


def test_transient_activity_read_failure_preserves_reason_and_schedules_retry(tmp_path: Path) -> None:
    scene, plugin, ledger, execution, collection, _ = setup_collection(tmp_path)
    plugin.omit_activity = True
    plugin.omit_freezes = True
    plugin.activity_error = "当日委托读取失败：表格未复制成功（账户test）"
    restarted = AccountCollection(execution, ledger, collection.terminal, collection.account)

    failed = restarted.run_lifecycle(scene.clock.now())
    assert failed is not None and not failed.complete
    assert failed.checks.activity.state == "failed"
    assert failed.checks.activity.reason == "当日委托读取失败：表格未复制成功（账户***）"
    assert failed.checks.cash.state == "verified"
    assert failed.checks.holdings.state == "verified"
    assert failed.checks.freezes.state == "failed"
    assert not restarted.lifecycle_due(scene.clock.now() + timedelta(seconds=4))
    assert restarted.lifecycle_due(scene.clock.now() + timedelta(seconds=6))

    plugin.omit_activity = False
    plugin.omit_freezes = False
    plugin.activity_error = None
    scene.clock.at += timedelta(seconds=6)
    recovered = restarted.run_lifecycle(scene.clock.now())
    assert recovered is not None and recovered.complete


def test_history_read_failure_still_reconciles_today_order_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, plugin, ledger, execution, collection, unit = setup_collection(tmp_path)
    collection.reconcile()
    day = scene.clock.now().date()
    intent = replace(
        scene.intent("600001", "n", 0),
        position=replace(scene.intent("600001", "n", 0).position, unit_id=unit.unit_id),
    )
    (plan,) = execution.plan_batch(Batch("b", "w", "r", (intent,)))
    order = execution.confirm_plan(plan.plan_id)
    assert order.reconciliation == "tracking" and order.external_order_id is not None
    plugin.control.orders = (
        order_fact(
            "600001",
            "SH",
            "买入",
            order.external_order_id,
            day.strftime("%Y%m%d"),
            quantity=plan.shares,
            filled=0,
            price=plan.limit_price,
            status="已撤",
            cancelled=plan.shares,
            amount=0,
        ),
    )
    account_store = AccountStore()
    with scene.db.write() as tx:
        cov = account_store.get_coverage(tx)
        assert cov.baseline_at is not None and cov.checked_at is not None
        account_store.save_coverage(
            tx,
            baseline_at=cov.baseline_at,
            covered_through=day - timedelta(days=1),
            checked_at=cov.checked_at,
        )

    current = ActivityEvidence(
        "test",
        day,
        day,
        scene.clock.now(),
        plugin.control.orders,
        (),
        True,
    )

    def reconciliation_with_history_read_error(
        start_date: date, end_date: date, deadline: datetime, *, stop: StopSignal | None = None
    ) -> ReconciliationEvidence:
        account = plugin.account(deadline, stop=stop)
        incomplete = ActivityEvidence(
            "test",
            start_date,
            end_date,
            scene.clock.now(),
            (),
            (),
            False,
            "历史委托读取失败：表格未复制成功",
            current=current,
        )
        return ReconciliationEvidence(incomplete, account, activity_error="历史委托读取失败：表格未复制成功")

    monkeypatch.setattr(plugin, "reconciliation", reconciliation_with_history_read_error)
    restarted = AccountCollection(execution, ledger, collection.terminal, collection.account)
    failed = restarted.run_lifecycle(scene.clock.now())
    assert failed is not None and not failed.complete
    assert failed.checks.activity.reason == "历史委托读取失败：表格未复制成功"
    assert execution.get_order(order.order_id).reconciliation == "reconciled"
    assert restarted.lifecycle_due(scene.clock.now() + timedelta(seconds=6))
