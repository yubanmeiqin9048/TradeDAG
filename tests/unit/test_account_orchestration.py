from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from threading import Event, Thread
from typing import cast

import pytest
from tradedag_sdk.terminal import (
    ExternalOrderRef,
    FillEvidence,
    QueryEvidence,
    ReconciliationEvidence,
    SendEvidence,
    StopSignal,
    TerminalSecurity,
)

from tests.support.memory_uow import MemoryUnitOfWork
from tests.support.terminal_fake import Control, OfflineTerminal, order_fact, position_fact
from tests.unit.test_execution import Clock as FakeClock
from tests.unit.test_execution import Market, Scene
from tests.unit.test_execution_faults import FaultyDriver
from tradedag.formula.models import ConstantValue
from tradedag.kernel.tx import UnitOfWork
from tradedag.kernel.types import PositionKey, Rejected, Security
from tradedag.platform.db.cluster import WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.workbench import assemble_workbench
from tradedag.sources.models import Sources
from tradedag.trading.account import (
    AccountCollection,
    AccountDifference,
    AccountReadiness,
    AccountService,
    TrackingCollectionResult,
)
from tradedag.trading.coordinator import TradingCoordinator
from tradedag.trading.execution.service import ResourceCheckDemand, create_execution_origin_store
from tradedag.trading.models import AccountRefreshNeeded, Allocation, Batch, FeeRule, Intent, UnitConfig
from tradedag.trading.venues.terminal import TerminalSession, WorkbenchTerminal
from tradedag.workflow._sql import WorkflowStore
from tradedag.workflow.models import (
    Edge,
    Graph,
    ManualSchedule,
    Node,
    Pricing,
    Revision,
    Run,
    SourceNode,
    TradeRule,
    TradeSizing,
    TriggerNode,
    Workflow,
)


def _seed_run(uow, now: datetime, workflow_id: str, run_id: str) -> None:
    wf_store = WorkflowStore()
    trigger = TriggerNode("trigger", "手动入口", ManualSchedule("manual"))
    graph = Graph(
        nodes=(
            Node("e1", 0, 0, True, trigger),
            Node("src", 10, 0, True, SourceNode("source", "demo", "s1")),
        ),
        edges=(Edge("edge-1", "e1", "start", "src", "start", "start"),),
    )
    rev_id = f"rev-{workflow_id}"
    with uow.write() as tx:
        if wf_store.get_workflow(tx, workflow_id) is None:
            wf_store.insert_workflow(tx, Workflow(workflow_id, "工作流", rev_id, False, True, False, False))
            wf_store.insert_revision(tx, Revision(workflow_id, rev_id, graph))
            wf_store.upsert_entry(tx, workflow_id, "e1", trigger)
            wf_store.set_entry_paused(tx, workflow_id, "e1", False)
            wf_store.set_entry_authorized(tx, workflow_id, "e1", "live", True)
        wf_store.insert_run(
            tx,
            Run(
                run_id=run_id,
                workflow_id=workflow_id,
                revision_id=rev_id,
                entry_id="e1",
                node_ids=("src",),
                run_seconds=300,
                result_seconds=60,
                plan_seconds=60,
                trigger_id=f"trig-{run_id}",
                started_at=now,
                deadline=now + timedelta(seconds=300),
                ended_at=None,
                status="running",
            ),
            live_permitted=True,
            simulated_permitted=False,
        )


def test_account_module_replaces_execution_collection_without_callback_attributes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "assembled")
    control = Control(scene.clock)
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        TerminalSession(OfflineTerminal({"account_id": "test"}, scene.clock, control=control), scene.clock),
        origin_store=create_execution_origin_store(),
    )
    wb = assemble_workbench(
        scene.db, scene.clock, sources=cast(Sources, object()), market=scene.market, terminal=terminal
    )

    assert isinstance(wb.account, AccountService)
    assert isinstance(wb.collection, AccountCollection)
    assert isinstance(wb.coordinator, TradingCoordinator)
    assert isinstance(wb.collection.readiness, AccountReadiness)

    for forbidden in ("reconcile_account", "require_account_allocation"):
        assert not hasattr(wb.account, forbidden)
    for forbidden in ("block_rejected_resource", "check_resources", "resolve_resource_rejection"):
        assert not hasattr(wb.execution, forbidden)

    unit = wb.ledger.create_unit(UnitConfig("编排归属", 2))
    wb.ledger.set_fee_rule(FeeRule(D("0.001"), D(5), D(0), D("0.001"), D("0.00025"), D(5)))
    refreshed = wb.coordinator.refresh_account()
    assert refreshed.complete and refreshed.snapshot is not None

    preview = wb.account.preview_allocation(
        Allocation(
            unit_id=unit.unit_id,
            account_snapshot_id=refreshed.snapshot.account_snapshot_id,
            cash=D("3000.00"),
            lots=(),
        )
    )
    confirmed = wb.coordinator.confirm_allocation(preview.allocation_id)
    assert confirmed.status == "confirmed"
    reconcile_calls = 0
    orig_reconcile = wb.collection.reconcile

    def count_reconcile():
        nonlocal reconcile_calls
        reconcile_calls += 1
        return orig_reconcile()

    monkeypatch.setattr(wb.collection, "reconcile", count_reconcile)
    assert wb.coordinator.confirm_allocation(preview.allocation_id) == confirmed
    assert reconcile_calls == 0
    assert AccountDifference is not None
    assert TrackingCollectionResult is not None
    assert AccountRefreshNeeded is not None
    assert ResourceCheckDemand is not None


def test_stage2_failure_preserves_stage1_confirmed_order_and_rolls_back_manual_attribution(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "staged")
    control = Control(scene.clock)
    control.available_cash = D("10000.00")
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        TerminalSession(OfflineTerminal({"account_id": "test"}, scene.clock, control=control), scene.clock),
        origin_store=create_execution_origin_store(),
    )
    wb = assemble_workbench(
        scene.db, scene.clock, sources=cast(Sources, object()), market=scene.market, terminal=terminal
    )
    wb.ledger.set_fee_rule(FeeRule(D("0.001"), D(5), D(0), D("0.001"), D("0.00025"), D(5)))
    unit = wb.ledger.create_unit(UnitConfig("分阶段单元", 2))

    initial = wb.coordinator.refresh_account()
    assert initial.complete and initial.snapshot is not None
    preview = wb.account.preview_allocation(
        Allocation(
            unit_id=unit.unit_id,
            account_snapshot_id=initial.snapshot.account_snapshot_id,
            cash=D("3000.00"),
            lots=(),
        )
    )
    wb.coordinator.confirm_allocation(preview.allocation_id)

    _seed_run(scene.db, scene.clock.now(), "w", "r")

    intent = replace(
        scene.intent("600001", "n", 0),
        position=replace(scene.intent("600001", "n", 0).position, unit_id=unit.unit_id),
    )
    (plan,) = wb.execution.plan_batch(Batch("b1", "w", "r", (intent,)))
    order = wb.coordinator.confirm_plan(plan.plan_id)
    assert order.external_order_id is not None
    assert order.reconciliation == "tracking"

    scene.clock.at += timedelta(seconds=2)
    day = scene.clock.now().date()
    day_str = day.strftime("%Y%m%d")
    control.orders = (
        order_fact(
            "600001",
            "SH",
            "买入",
            order.external_order_id,
            day_str,
            quantity=plan.shares,
            filled=plan.shares,
            price=str(plan.limit_price),
            status="已成",
            cancelled=0,
            amount=str(plan.limit_price * plan.shares),
        ),
    )
    control.fills = (
        FillEvidence(
            ExternalOrderRef("test", day, order.external_order_id),
            day,
            "local-f1",
            TerminalSecurity("SH", "600001"),
            "buy",
            plan.shares,
            plan.limit_price * plan.shares,
            scene.clock.now(),
        ),
        FillEvidence(
            ExternalOrderRef("test", day, "manual-99"),
            day,
            "manual-f1",
            TerminalSecurity("SH", "600002"),
            "buy",
            100,
            D("1000.00"),
            scene.clock.now(),
        ),
    )
    control.available_cash = D("6990.00")
    control.holdings = (
        position_fact("600001", "SH", plan.shares, 0),
        position_fact("600002", "SH", 100, 0),
        position_fact("600003", "SH", 100, 100),
    )

    with scene.db.read() as tx:
        old_baseline = wb.account.account_resources(tx).baseline
    failed = wb.coordinator.refresh_account()
    assert not failed.complete
    assert failed.checks.holdings.state == "failed"

    confirmed_order = wb.execution.get_order(order.order_id)
    assert confirmed_order.reconciliation == "reconciled"
    assert confirmed_order.termination == "filled"
    assert confirmed_order.filled_shares == plan.shares
    with scene.db.read() as tx:
        assert wb.ledger.get_unit(tx, unit.unit_id).cash == D("995.00")
        assert wb.ledger.get_unit(tx, unit.unit_id).reserved_cash == D(0)
        assert wb.ledger.positions(tx, (unit.unit_id,))[0].shares == plan.shares
        assert wb.ledger.reservations(tx, (unit.unit_id,))[0].status == "consumed"
        assert wb.ledger.external_trades(tx) == ()
        assert wb.account.account_resources(tx).baseline == old_baseline
        blockers = wb.account.list_blockers(tx)
        assert any(issue.scope == "security" and issue.security == Security("SH", "600003") for issue in blockers)


def test_external_capture_wait_allows_concurrent_local_writes_and_rejects_stale_overwrite(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "concurrency")
    control = Control(scene.clock)
    control.available_cash = D("10000.00")
    block_capture = Event()
    capture_entered = Event()
    release_capture = Event()

    class BlockingTerminal(OfflineTerminal):
        def reconciliation(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ReconciliationEvidence:
            evidence = super().reconciliation(start_date, end_date, deadline, stop=stop)
            if block_capture.is_set():
                capture_entered.set()
                assert release_capture.wait(5)
            return evidence

    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        TerminalSession(BlockingTerminal({"account_id": "test"}, scene.clock, control=control), scene.clock),
        origin_store=create_execution_origin_store(),
    )
    wb = assemble_workbench(
        scene.db, scene.clock, sources=cast(Sources, object()), market=scene.market, terminal=terminal
    )
    unit = wb.ledger.create_unit(UnitConfig("并发写单元", 2))
    initial = wb.coordinator.refresh_account()
    assert initial.complete and initial.snapshot is not None
    preview = wb.account.preview_allocation(
        Allocation(
            unit_id=unit.unit_id,
            account_snapshot_id=initial.snapshot.account_snapshot_id,
            cash=D("4000.00"),
            lots=(),
        )
    )
    wb.coordinator.confirm_allocation(preview.allocation_id)
    with scene.db.read() as tx:
        old_baseline = wb.account.account_resources(tx).baseline

    scene.clock.at += timedelta(seconds=2)
    block_capture.set()
    outcome: list = []

    def run_refresh() -> None:
        outcome.append(wb.coordinator.refresh_account())

    worker = Thread(target=run_refresh)
    worker.start()
    try:
        assert capture_entered.wait(5)
        updated = wb.ledger.return_unit_cash(unit.unit_id, D("500.00"))
        assert updated.cash == D("3500.00")
    finally:
        release_capture.set()
        worker.join(timeout=5)

    assert len(outcome) == 1
    stale_result = outcome[0]
    assert not stale_result.complete
    assert stale_result.checks.activity.reason is not None and "资源变化" in stale_result.checks.activity.reason
    with scene.db.read() as tx:
        assert wb.ledger.get_unit(tx, unit.unit_id).cash == D("3500.00")
        assert wb.account.account_resources(tx).baseline == old_baseline


def test_outer_orchestration_handles_rejection_and_ondemand_refresh_without_holding_locks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow = MemoryUnitOfWork()
    try:
        fake_clock = FakeClock()
        market = Market(fake_clock)
        control = Control(fake_clock)
        control.available_cash = D("3000.00")

        reject_next_send = False
        orig_send = control.send

        def custom_send(request, gate):
            result = orig_send(request, gate)
            if reject_next_send:
                return SendEvidence(
                    "rejected",
                    ExternalOrderRef("test", request.order_date, "rej-01"),
                    "可用资金不足拒单",
                    resource_rejected=True,
                )
            return result

        monkeypatch.setattr(control, "send", custom_send)
        terminal = WorkbenchTerminal(
            uow,
            fake_clock,
            TerminalSession(OfflineTerminal({"account_id": "test"}, fake_clock, control=control), fake_clock),
            origin_store=create_execution_origin_store(),
        )
        wb = assemble_workbench(uow, fake_clock, sources=cast(Sources, object()), market=market, terminal=terminal)
        wb.ledger.set_fee_rule(FeeRule(D("0.001"), D(5), D(0), D("0.001"), D("0.00025"), D(5)))
        unit = wb.ledger.create_unit(UnitConfig("外层编排单元", 2))

        snap = wb.coordinator.refresh_account().snapshot
        assert snap is not None
        preview = wb.account.preview_allocation(
            Allocation(unit_id=unit.unit_id, account_snapshot_id=snap.account_snapshot_id, cash=D("3000.00"), lots=())
        )
        wb.coordinator.confirm_allocation(preview.allocation_id)

        _seed_run(uow, fake_clock.now(), "w1", "r1")

        lock_free_checks: list[bool] = []
        seen_deadlines: list[datetime] = []
        orig_check_resources = wb.collection.check_resources

        def spy_check_resources(plan, deadline: datetime) -> None:
            lock_free_checks.append(not wb.collection._lock.locked())
            seen_deadlines.append(deadline)
            with uow.read() as _probe_tx:
                pass
            orig_check_resources(plan, deadline)

        monkeypatch.setattr(wb.collection, "check_resources", spy_check_resources)

        rule = TradeRule(1, Pricing("counterparty", 1))
        intent1 = Intent(
            "i1",
            "res1",
            "n1",
            0,
            PositionKey(unit.unit_id, Security("SH", "600001")),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
            rule,
            fake_clock.now() + timedelta(minutes=2),
        )
        (plan1,) = wb.execution.plan_batch(Batch("b1", "w1", "r1", (intent1,)))
        reject_next_send = True
        rejected_order = wb.coordinator.confirm_plan(plan1.plan_id)
        reject_next_send = False
        assert rejected_order.termination == "rejected" and rejected_order.reconciliation == "reconciled"
        assert lock_free_checks == [True]
        with uow.read() as tx:
            assert wb.execution.pending_resource_rejections_in_tx(tx) == ()

        lock_free_checks.clear()
        seen_deadlines.clear()
        with uow.write() as tx:
            wb.collection.block_rejected_resource_in_tx(tx, plan1)

        _seed_run(uow, fake_clock.now(), "w2", "r2")
        intent2 = Intent(
            "i2",
            "res2",
            "n2",
            0,
            PositionKey(unit.unit_id, Security("SH", "600002")),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
            rule,
            fake_clock.now() + timedelta(seconds=30),
        )
        (plan2,) = wb.execution.plan_batch(Batch("b2", "w2", "r2", (intent2,)))
        fake_clock.at += timedelta(seconds=1)
        confirmed = wb.coordinator.confirm_plan(plan2.plan_id)
        assert confirmed.external_order_id is not None
        assert lock_free_checks == [True]
        assert seen_deadlines == [plan2.deadline]
        assert wb.execution.get_plan(plan2.plan_id).deadline == plan2.deadline
    finally:
        uow.close()


@pytest.mark.parametrize("fault", [None, "after", "replace"], ids=["ordinary", "lost-receipt", "cash-deficit"])
def test_query_order_records_blocker_and_pending_rejection_without_synchronous_full_capture(
    tmp_path: Path, fault: str | None
) -> None:
    db = replace(WorkbenchDatabase.initialize(tmp_path / "db", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    fake_clock = FakeClock()
    market = Market(fake_clock)
    control = Control(fake_clock)
    control.available_cash = D("3000.00")
    reconciliations = 0
    queries = 0

    class QueryDriver(FaultyDriver):
        @contextmanager
        def write(self):
            replace_blocker = self.mode == "replace"
            with super().write() as tx:
                yield tx
            if replace_blocker:
                control.available_cash = D("2000.00")
                assert not wb.coordinator.refresh_account().complete

    driver = QueryDriver(db, None)
    uow = cast(UnitOfWork, driver)

    class CountingTerminal(OfflineTerminal):
        def query(
            self,
            reference: ExternalOrderRef,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> QueryEvidence:
            nonlocal queries
            queries += 1
            driver.mode = fault
            return super().query(reference, deadline, stop=stop)

        def reconciliation(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ReconciliationEvidence:
            nonlocal reconciliations
            reconciliations += 1
            return super().reconciliation(start_date, end_date, deadline, stop=stop)

    terminal = WorkbenchTerminal(
        uow,
        fake_clock,
        TerminalSession(CountingTerminal({"account_id": "test"}, fake_clock, control=control), fake_clock),
        origin_store=create_execution_origin_store(),
    )
    wb = assemble_workbench(uow, fake_clock, sources=cast(Sources, object()), market=market, terminal=terminal)
    wb.ledger.set_fee_rule(FeeRule(D("0.001"), D(5), D(0), D("0.001"), D("0.00025"), D(5)))
    unit = wb.ledger.create_unit(UnitConfig("查询不触发核对", 2))

    snap = wb.coordinator.refresh_account().snapshot
    assert snap is not None
    preview = wb.account.preview_allocation(
        Allocation(unit_id=unit.unit_id, account_snapshot_id=snap.account_snapshot_id, cash=D("3000.00"), lots=())
    )
    wb.coordinator.confirm_allocation(preview.allocation_id)

    _seed_run(uow, fake_clock.now(), "w-q", "r-q")
    rule = TradeRule(1, Pricing("counterparty", 1))
    intent = Intent(
        "i-q",
        "res-q",
        "n-q",
        0,
        PositionKey(unit.unit_id, Security("SH", "600001")),
        "buy",
        TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
        rule,
        fake_clock.now() + timedelta(minutes=2),
    )
    (plan,) = wb.execution.plan_batch(Batch("b-q", "w-q", "r-q", (intent,)))
    order = wb.coordinator.confirm_plan(plan.plan_id)
    assert order.external_order_id is not None

    day_str = fake_clock.now().strftime("%Y%m%d")
    control.orders = (
        replace(
            order_fact(
                "600001",
                "SH",
                "买入",
                order.external_order_id,
                day_str,
                quantity=plan.shares,
                filled=0,
                price=str(plan.limit_price),
                status="已撤",
                cancelled=0,
                amount=0,
            ),
            status="rejected",
            resource_rejected=True,
        ),
    )
    reconciliations = 0
    queried = wb.coordinator.query_order(order.order_id, key="q-rej-1")
    assert queried.termination == "rejected" and queried.reconciliation == "reconciled"
    assert wb.coordinator.query_order(order.order_id, key="q-rej-1") == queried
    assert queries == 1 and len(control.commands) == 1
    assert reconciliations == int(fault == "replace")

    if fault == "after":
        with uow.read() as tx:
            evidence_count = len(wb.execution.list_order_evidence_in_tx(tx, order.order_id))
        assert wb.coordinator.query_order(order.order_id, key="q-rej-2") == queried
        with uow.read() as tx:
            assert len(wb.execution.list_order_evidence_in_tx(tx, order.order_id)) == evidence_count
        assert queries == 2 and len(control.commands) == 1

    with uow.read() as tx:
        assert [issue.scope for issue in wb.account.list_blockers(tx)] == ["cash"]
        assert [r.order_id for r in wb.execution.pending_resource_rejections_in_tx(tx)] == [order.order_id]
        if fault == "replace":
            with pytest.raises(Rejected, match="亏空") as blocked:
                wb.collection.require_submission(tx, plan)
            assert not isinstance(blocked.value, AccountRefreshNeeded)
        else:
            with pytest.raises(AccountRefreshNeeded):
                wb.collection.require_submission(tx, plan)

    if fault != "replace":
        wb.coordinator.retry_authorized_plans()
        assert reconciliations == 1
        with uow.read() as tx:
            assert wb.execution.pending_resource_rejections_in_tx(tx) == ()


@pytest.mark.parametrize("manual_fill", [False, True], ids=["rejection-only", "with-manual-fill"])
def test_timed_out_rejection_check_reconciles_again_only_for_independent_evidence(manual_fill: bool) -> None:
    uow = MemoryUnitOfWork()
    try:
        fake_clock = FakeClock()
        market = Market(fake_clock)
        control = Control(fake_clock)
        control.available_cash = D("10000.00")
        reconcile_calls = 0
        fail_next_reconcile = False

        class FlakyTerminal(OfflineTerminal):
            def reconciliation(
                self,
                start_date: date,
                end_date: date,
                deadline: datetime,
                *,
                stop: StopSignal | None = None,
            ) -> ReconciliationEvidence:
                nonlocal reconcile_calls, fail_next_reconcile
                reconcile_calls += 1
                if fail_next_reconcile:
                    fail_next_reconcile = False
                    raise TimeoutError("5秒资源拒单补查超时")
                return super().reconciliation(start_date, end_date, deadline, stop=stop)

        terminal = WorkbenchTerminal(
            uow,
            fake_clock,
            TerminalSession(FlakyTerminal({"account_id": "test"}, fake_clock, control=control), fake_clock),
            origin_store=create_execution_origin_store(),
        )
        wb = assemble_workbench(uow, fake_clock, sources=cast(Sources, object()), market=market, terminal=terminal)
        wb.ledger.set_fee_rule(FeeRule(D("0.001"), D(5), D(0), D("0.001"), D("0.00025"), D(5)))
        unit = wb.ledger.create_unit(UnitConfig("拒单超时不吞全核对", 2))

        snap = wb.coordinator.refresh_account().snapshot
        assert snap is not None
        preview = wb.account.preview_allocation(
            Allocation(unit_id=unit.unit_id, account_snapshot_id=snap.account_snapshot_id, cash=D("3000.00"), lots=())
        )
        wb.coordinator.confirm_allocation(preview.allocation_id)

        _seed_run(uow, fake_clock.now(), "w-tr", "r-tr")
        rule = TradeRule(1, Pricing("counterparty", 1))
        intent = Intent(
            "i-tr",
            "res-tr",
            "n-tr",
            0,
            PositionKey(unit.unit_id, Security("SH", "600001")),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
            rule,
            fake_clock.now() + timedelta(minutes=2),
        )
        (plan,) = wb.execution.plan_batch(Batch("b-tr", "w-tr", "r-tr", (intent,)))
        order = wb.coordinator.confirm_plan(plan.plan_id)
        assert order.external_order_id is not None

        fake_clock.at += timedelta(seconds=3)
        day = fake_clock.now().date()
        day_str = day.strftime("%Y%m%d")
        control.orders = (
            replace(
                order_fact(
                    "600001",
                    "SH",
                    "买入",
                    order.external_order_id,
                    day_str,
                    quantity=plan.shares,
                    filled=0,
                    price=str(plan.limit_price),
                    status="已撤",
                    cancelled=0,
                    amount=0,
                ),
                status="rejected",
                resource_rejected=True,
            ),
        )
        if manual_fill:
            control.fills = (
                FillEvidence(
                    ExternalOrderRef("test", day, "manual-88"),
                    day,
                    "manual-fill-88",
                    TerminalSecurity("SH", "600002"),
                    "buy",
                    100,
                    D("1000.00"),
                    fake_clock.now(),
                ),
            )
            control.available_cash = D("8995.00")
            control.holdings = (position_fact("600002", "SH", 100, 0),)

        reconcile_calls = 0
        fail_next_reconcile = True
        wb.coordinator.collect()

        assert reconcile_calls == (2 if manual_fill else 1)
        with uow.read() as tx:
            assert len(wb.ledger.external_trades(tx)) == int(manual_fill)
            assert [r.order_id for r in wb.execution.pending_resource_rejections_in_tx(tx)] == [order.order_id]
    finally:
        uow.close()


@pytest.mark.parametrize("fault", ["before", "after"])
def test_full_refresh_reports_only_committed_cash_sync(tmp_path: Path, fault: str) -> None:
    db = replace(WorkbenchDatabase.initialize(tmp_path / "db", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    driver = FaultyDriver(db, None)
    uow = cast(UnitOfWork, driver)
    clock = FakeClock()
    control = Control(clock)
    control.available_cash = D(10000)
    fail_next_commit = False

    class CashTerminal(OfflineTerminal):
        def reconciliation(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ReconciliationEvidence:
            evidence = super().reconciliation(start_date, end_date, deadline, stop=stop)
            if fail_next_commit:
                driver.mode = fault
            return evidence

    terminal = WorkbenchTerminal(
        uow,
        clock,
        TerminalSession(CashTerminal({"account_id": "test"}, clock, control=control), clock),
        origin_store=create_execution_origin_store(),
    )
    wb = assemble_workbench(uow, clock, sources=cast(Sources, object()), market=Market(clock), terminal=terminal)
    first = wb.coordinator.refresh_account()
    assert first.complete and first.cash_sync is None

    clock.at += timedelta(seconds=1)
    control.available_cash = D(9000)
    fail_next_commit = True
    result = wb.coordinator.refresh_account()

    assert wb.account.latest_reconciliation() == result
    with uow.read() as tx:
        assert result.cash_sync == wb.ledger.latest_cash_sync(tx)
    if fault == "before":
        assert not result.complete and result.cash_sync is None
        assert wb.account.latest_account() == first.snapshot
    else:
        assert result.complete and result.cash_sync is not None
        assert result.cash_sync.delta == D(-1000)
        assert wb.account.latest_account() == result.snapshot


def test_reconcile_order_preserves_retryable_blocker_on_lost_commit_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tradedag.trading.models import Plan, TerminalOrderEvidence

    uow = MemoryUnitOfWork()
    try:
        fake_clock = FakeClock()
        market = Market(fake_clock)
        control = Control(fake_clock)
        control.available_cash = D("3000.00")
        terminal = WorkbenchTerminal(
            uow,
            fake_clock,
            TerminalSession(OfflineTerminal({"account_id": "test"}, fake_clock, control=control), fake_clock),
            origin_store=create_execution_origin_store(),
        )
        wb = assemble_workbench(uow, fake_clock, sources=cast(Sources, object()), market=market, terminal=terminal)
        wb.ledger.set_fee_rule(FeeRule(D("0.001"), D(5), D(0), D("0.001"), D("0.00025"), D(5)))
        unit = wb.ledger.create_unit(UnitConfig("回执丢失保留重试阻断", 2))

        snap = wb.coordinator.refresh_account().snapshot
        assert snap is not None
        preview = wb.account.preview_allocation(
            Allocation(unit_id=unit.unit_id, account_snapshot_id=snap.account_snapshot_id, cash=D("3000.00"), lots=())
        )
        wb.coordinator.confirm_allocation(preview.allocation_id)

        _seed_run(uow, fake_clock.now(), "w-lost", "r-lost")
        rule = TradeRule(1, Pricing("counterparty", 1))
        intent = Intent(
            "i-lost",
            "res-lost",
            "n-lost",
            0,
            PositionKey(unit.unit_id, Security("SH", "600001")),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
            rule,
            fake_clock.now() + timedelta(minutes=2),
        )
        (plan,) = wb.execution.plan_batch(Batch("b-lost", "w-lost", "r-lost", (intent,)))
        order = wb.coordinator.confirm_plan(plan.plan_id)
        assert order.external_order_id is not None

        resolve_calls: list[str] = []
        retryable_before_resolve: list[bool] = []
        orig_resolve = wb.collection.resolve_resource_rejection

        def spy_resolve(order_id: str, plan: Plan) -> bool:
            resolve_calls.append(order_id)
            with uow.read() as tx:
                try:
                    wb.collection.require_submission(tx, plan)
                except AccountRefreshNeeded:
                    retryable_before_resolve.append(True)
                else:
                    retryable_before_resolve.append(False)
            return orig_resolve(order_id, plan)

        monkeypatch.setattr(wb.collection, "resolve_resource_rejection", spy_resolve)
        faulty_uow = cast(UnitOfWork, FaultyDriver(uow, "after"))
        wb.coordinator.uow = faulty_uow
        wb.execution.uow = faulty_uow

        rejected_evidence = TerminalOrderEvidence(
            evidence_id="ev-lost-commit-rej",
            order_id=order.order_id,
            external_order_id=order.external_order_id,
            observed_at=fake_clock.now(),
            trading_date=fake_clock.now().date(),
            source_reference="可用资金不足拒单",
            fact="rejected",
            cumulative_shares=0,
            cancelled_shares=None,
            fills=(),
            resource_rejected=True,
        )
        result = wb.coordinator.reconcile_order(order.order_id, rejected_evidence)
        assert result.termination == "rejected" and result.reconciliation == "reconciled"
        assert resolve_calls == [order.order_id]
        assert retryable_before_resolve == [True]
        with uow.read() as tx:
            assert wb.execution.pending_resource_rejections_in_tx(tx) == ()
    finally:
        uow.close()
