"""
执行存储与固定计划接纳、确认、发送及事务参与查询的集中测试。
"""

from __future__ import annotations

import ast
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import Literal, cast

import pytest

from account import AccountService
from app.plugin_api.terminal import (
    AccountEvidence,
    CommandContext,
    ExternalOrderReference,
    ManagedSession,
    OrderRequest,
    SendEvidence,
    SendStatus,
)
from contracts.common import PositionKey, Rejected, Security
from contracts.data import MarketData
from contracts.execution import Batch, Intent, Order, Plan, PlanCancellationConflict, PlanningSkip
from contracts.ledger import FeeRule, UnitConfig
from contracts.runtime import TransactionError, UnitOfWork, WriteTx
from contracts.workflows import (
    Edge,
    Graph,
    ManualSchedule,
    Node,
    Pricing,
    Revision,
    Run,
    SourceNode,
    TradeRule,
    TriggerNode,
    Workflow,
)
from execution_rules.service import WorkbenchExecution
from execution_rules.terminal import WorkbenchTerminal
from portfolio.ledger import WorkbenchLedger
from scheduler.store import SubmissionGate
from storage import _legacy_bridge
from storage.account_state import resource_revision
from storage.change_tracking import ChangeTopic
from storage.database import WorkbenchDatabase
from storage.execution import (
    EXECUTION_SCHEMA,
    BoundOrigin,
    ExecutionStore,
    OrderOrigin,
    PlanningDecision,
    PlanStatus,
    ReconciliationStatus,
    SendState,
)
from storage.registry import SCHEMA_COMPONENTS
from storage.workflows import WorkflowStore
from tests.memory_uow import MemoryUnitOfWork
from tests.terminal_fake import Control, OfflineTerminal
from tests.test_execution import Clock, Market, Terminal
from tests.test_execution_faults import FaultyDriver
from tests.test_ledger import allocate, wire_fixture_reconciliation

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
STOCK_A = Security("SH", "600001")
STOCK_B = Security("SH", "600002")
FEE = FeeRule(D("0.001"), D(5), D(0), D("0.001"))
RULE = TradeRule(1, Pricing("ask", 1), "manual")

EXPECTED_EXECUTION_TABLES = (
    "ex_batch",
    "ex_plan",
    "ex_order",
    "ex_fill",
    "ex_evidence",
    "ex_account",
    "ex_origin",
    "ex_command",
    "ex_manual_evidence",
    "ex_resource_rejection",
    "ex_decision",
)


def _sample_batch(batch_id: str = "batch-1", run_id: str = "run-1") -> Batch:
    intent_a = Intent(
        "i-1",
        "res-1",
        "node-1",
        0,
        PositionKey("unit-1", STOCK_A),
        "buy",
        RULE,
        NOW + timedelta(minutes=3),
    )
    intent_b = Intent(
        "i-2",
        "res-1",
        "node-1",
        1,
        PositionKey("unit-1", STOCK_B),
        "buy",
        RULE,
        NOW + timedelta(minutes=3),
    )
    return Batch(batch_id, "wf-1", run_id, (intent_a, intent_b), plan_seconds=60)


def _sample_plan(
    plan_id: str = "plan-1",
    batch_id: str = "batch-1",
    *,
    unit_id: str = "unit-1",
    status: PlanStatus = "pending",
    reason: str | None = None,
    deadline: datetime | None = None,
) -> Plan:
    return Plan(
        plan_id=plan_id,
        batch_id=batch_id,
        intent_ids=("i-1",),
        main_node_id="node-1",
        position=PositionKey(unit_id, STOCK_A),
        side="buy",
        limit_price=D("10.00"),
        shares=200,
        estimated_fee=D("5.00"),
        fee_rule=FEE,
        rule=RULE,
        input_ids=("q-1",),
        generated_at=NOW,
        deadline=deadline or (NOW + timedelta(seconds=60)),
        status=status,
        reason=reason,
    )


def _sample_order(
    order_id: str = "order-1",
    plan_id: str = "plan-1",
    *,
    external_order_id: str | None = None,
    send_state: SendState = "possibly_sent",
    termination: Literal["unknown", "open", "filled", "remainder_cancelled", "rejected", "not_sent"] = "unknown",
    reconciliation: ReconciliationStatus = "needs_evidence",
) -> Order:
    return Order(
        order_id=order_id,
        plan_id=plan_id,
        external_order_id=external_order_id,
        send_state=send_state,
        acceptance="unknown",
        termination=termination,
        cancel_state="none",
        filled_shares=0,
        filled_amount=D(0),
        calculated_fee=D(0),
        reconciliation=reconciliation,
    )


def test_execution_schema_registered_and_removed_from_legacy_bridge() -> None:
    assert EXECUTION_SCHEMA in SCHEMA_COMPONENTS
    assert EXECUTION_SCHEMA.tables == EXPECTED_EXECUTION_TABLES
    assert EXECUTION_SCHEMA.indexes == ("ex_one_batch", "ex_one_order")
    assert EXECUTION_SCHEMA.resource_triggers == ("ex_order",)
    assert {rule.table: rule.topics for rule in EXECUTION_SCHEMA.change_rules} == {
        "ex_batch": ("runs",),
        "ex_plan": ("plans",),
        "ex_order": ("orders",),
        "ex_fill": ("orders",),
        "ex_evidence": ("orders",),
        "ex_account": ("account",),
    }
    assert all(component.name != "legacy_execution" for component in _legacy_bridge.LEGACY_SCHEMA_COMPONENTS)


def test_execution_store_round_trip_notifications_triggers_and_savepoint() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    store = ExecutionStore()
    try:
        batch = _sample_batch()
        plan_a = _sample_plan("plan-1", batch.batch_id, status="pending")
        plan_b = _sample_plan("plan-2", batch.batch_id, unit_id="unit-2", status="authorized")
        order = _sample_order("order-1", plan_a.plan_id, send_state="possibly_sent", reconciliation="tracking")

        with uow.write() as tx:
            store.save_batch(tx, batch)
            store.insert_decisions(
                tx,
                batch.batch_id,
                (
                    PlanningDecision("i-1", "已规划"),
                    PlanningDecision("i-2", "已有同向计划", blocking_plan_id="plan-0", blocking_order_id=None),
                ),
            )
            store.save_plan(tx, plan_a)
            store.save_plan(tx, plan_b)
            store.save_order(tx, order)
            store.insert_origin(tx, order.order_id, date(2026, 11, 20))
            assert store.bind_account_id(tx, "acct-1") == "acct-1"

        assert published == [("plans", "orders", "runs", "account")]

        # 原值覆写与重复绑定同一账户不产生虚假通知。
        with uow.write() as tx:
            store.save_batch(tx, batch)
            store.save_plan(tx, plan_a)
            store.save_order(tx, order)
            assert store.bind_account_id(tx, "acct-1") == "acct-1"
            assert store.bind_account_id(tx, "acct-other") == "acct-1"

        assert published == [("plans", "orders", "runs", "account")]

        # 查询批次、跳过、未发计划、原单、原单来源、摘要与账户绑定。
        with uow.read() as tx:
            assert store.get_batch(tx, batch.batch_id) == batch
            assert store.list_batches(tx, run_id="run-1") == (batch,)
            assert store.list_batch_skips(tx, batch.batch_id, exclude_reason="已规划") == (
                PlanningSkip("i-2", "已有同向计划", "plan-0", None),
            )
            assert store.get_plan(tx, plan_a.plan_id) == plan_a
            assert store.list_unsent_plans(tx) == (plan_a, plan_b)
            assert store.list_plans(tx, unit_id="unit-2") == (plan_b,)
            assert store.find_order_by_plan(tx, plan_a.plan_id) == order
            assert store.find_order_by_plan(tx, plan_b.plan_id) is None
            assert store.list_orders(tx, unit_id="unit-1") == (order,)
            assert store.list_orders(tx, unit_id="unit-2") == ()
            assert store.list_unreconciled_orders(tx) == (order,)
            assert store.get_bound_account_id(tx) == "acct-1"
            assert store.get_order_origin(tx, order.order_id) == OrderOrigin(order, plan_a, date(2026, 11, 20), None)
            assert store.list_order_origins(tx) == (OrderOrigin(order, plan_a, date(2026, 11, 20), None),)
            assert store.list_bound_origins(tx) == ()
            summary = store.order_summary(tx, refreshed_at=NOW)
            assert (
                summary.total,
                summary.tracking,
                summary.needs_evidence,
                summary.reconciled,
                summary.possibly_sent,
            ) == (
                1,
                1,
                0,
                0,
                1,
            )
            assert resource_revision(tx) == 0

            # 只读事务禁止写入。
            with pytest.raises(TransactionError):
                store.save_plan(cast(WriteTx, tx), plan_a)

            # 不存在的记录抛出 not_found。
            with pytest.raises(Rejected) as missing:
                store.get_plan(tx, "missing-plan")
            assert missing.value.problem.code == "not_found"

        # 局部 SAVEPOINT 回滚同时撤销执行写入、资源版本与通知。
        with uow.write() as tx:
            with pytest.raises(RuntimeError), tx.savepoint("rollback_exec"):
                store.save_order(tx, replace(order, termination="filled", reconciliation="reconciled"))
                assert resource_revision(tx) == 1
                raise RuntimeError("回滚保存点")
            assert resource_revision(tx) == 0
            assert store.get_order(tx, order.order_id) == order

        assert published == [("plans", "orders", "runs", "account")]

        # 终结态更新正常推进资源版本并发布 orders 通知；绑定外部编号后可按 bound_origins 查到。
        with uow.write() as tx:
            filled = replace(order, external_order_id="EXT-001", termination="filled", reconciliation="reconciled")
            store.save_order(tx, filled)
            store.bind_origin_external_id(tx, order.order_id, "EXT-001")
            assert resource_revision(tx) == 1

        assert published == [("plans", "orders", "runs", "account"), ("orders",)]
        with uow.read() as tx:
            assert store.list_bound_origins(tx) == (BoundOrigin(date(2026, 11, 20), "EXT-001", order.order_id, plan_a),)

        # 唯一索引阻止同 run_id 重复批次或同 plan_id 重复原单。
        with pytest.raises(sqlite3.IntegrityError), uow.write() as tx:
            store.save_batch(tx, _sample_batch("batch-dup", run_id="run-1"))
        with pytest.raises(sqlite3.IntegrityError), uow.write() as tx:
            store.save_order(tx, _sample_order("order-dup", plan_a.plan_id))
    finally:
        uow.close()


def _seed_authorized_run(
    uow: UnitOfWork,
    wf_store: WorkflowStore,
    *,
    workflow_id: str = "wf-1",
    run_id: str = "run-1",
    entry_id: str = "entry-1",
    authorized: bool = True,
    permitted: bool = True,
) -> None:
    trigger = TriggerNode("trigger", "手动入口", ManualSchedule("manual"))
    graph = Graph(
        nodes=(
            Node(entry_id, 0, 0, True, trigger),
            Node("src", 10, 0, True, SourceNode("source", "gushi", "s1")),
        ),
        edges=(Edge("e1", entry_id, "src", "start"),),
    )
    rev_id = f"rev-{workflow_id}"
    wf = Workflow(workflow_id, "工作流", rev_id, paused=False, authorized=authorized, archived=False)
    rev = Revision(workflow_id, rev_id, graph)
    run = Run(
        run_id=run_id,
        workflow_id=workflow_id,
        revision_id=rev_id,
        entry_id=entry_id,
        node_ids=("src",),
        run_seconds=300,
        result_seconds=60,
        plan_seconds=60,
        trigger_id="trig-" + run_id,
        started_at=NOW,
        deadline=NOW + timedelta(seconds=300),
        ended_at=None,
        status="running",
    )
    with uow.write() as tx:
        if wf_store.get_workflow(tx, workflow_id) is None:
            wf_store.insert_workflow(tx, wf)
            wf_store.insert_revision(tx, rev)
            wf_store.upsert_entry(tx, workflow_id, entry_id, trigger)
            wf_store.set_entry_paused(tx, workflow_id, entry_id, False)
        wf_store.set_entry_authorized(tx, workflow_id, entry_id, authorized)
        wf_store.insert_run(tx, run, permitted=permitted)


def test_planning_and_terminal_modules_have_no_legacy_bridge_or_store_imports() -> None:
    root = Path(__file__).resolve().parent.parent
    for rel in ("execution_rules/planning.py", "execution_rules/terminal.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert "legacy_bridge" not in mod, f"{rel} still imports {mod}"
                assert mod != "store" and not mod.endswith(".store"), f"{rel} still imports {mod}"


def test_plan_admission_shares_gate_and_ledger_without_early_reservations_and_supports_read_tx_queries() -> None:
    uow = MemoryUnitOfWork()
    try:
        clock = Clock()
        market = Market(clock)
        terminal = Terminal(clock, uow)
        wf_store = WorkflowStore()
        exec_store = ExecutionStore()
        ledger = WorkbenchLedger(uow, cast(MarketData, market), clock)
        account = AccountService(uow, ledger, clock)
        wire_fixture_reconciliation(account, ledger, terminal.account)
        execution = WorkbenchExecution(
            uow,
            SubmissionGate(wf_store),
            ledger,
            market,
            terminal,
            clock,
            store=exec_store,
            submission_resources=account.account_resources,
            account_submission_check=lambda tx, plan: None,
        )
        unit = ledger.create_unit(UnitConfig("主单元", 2, "remaining_holding_quota"))
        ledger.set_fee_rule(FEE)
        allocate(account, unit.unit_id, cash=40000)

        # 未授权轮次接纳失败时整体回滚，不残留批次、计划或决策。
        _seed_authorized_run(
            uow, wf_store, workflow_id="wf-unauth", run_id="run-unauth", authorized=False, permitted=False
        )
        unauth_intent = Intent(
            "i-unauth", "r-u", "n-1", 0, PositionKey(unit.unit_id, STOCK_A), "buy", RULE, NOW + timedelta(minutes=3)
        )
        with pytest.raises(Rejected) as refused:
            execution.plan_batch(Batch("batch-unauth", "wf-unauth", "run-unauth", (unauth_intent,)))
        assert refused.value.problem.code == "unauthorized"
        with uow.read() as tx:
            assert execution.batches_in_tx(tx) == ()
            assert execution.plans_in_tx(tx) == ()

        # 已授权轮次一次提交批次、固定计划和同批跳过决策，且不建立预占。
        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-ok", authorized=True, permitted=True)
        buy_a = Intent(
            "i-buy-a", "r-1", "n-1", 0, PositionKey(unit.unit_id, STOCK_A), "buy", RULE, NOW + timedelta(minutes=3)
        )
        buy_b_conflict = Intent(
            "i-buy-b", "r-1", "n-1", 1, PositionKey(unit.unit_id, STOCK_B), "buy", RULE, NOW + timedelta(minutes=3)
        )
        sell_b = Intent(
            "i-sell-b", "r-2", "n-2", 0, PositionKey(unit.unit_id, STOCK_B), "sell", RULE, NOW + timedelta(minutes=3)
        )
        (plan_a,) = execution.plan_batch(Batch("batch-ok", "wf-1", "run-ok", (buy_a, buy_b_conflict, sell_b)))
        assert plan_a.position == PositionKey(unit.unit_id, STOCK_A)
        assert plan_a.status == "pending"

        # 同一 ReadTx 快照跨执行、账本、工作流组合读取，不暗自开启嵌套事务。
        with uow.read() as tx:
            assert ledger.reservations(tx, ()) == ()
            assert execution.get_batch_in_tx(tx, "batch-ok").run_id == "run-ok"
            assert execution.batches_in_tx(tx, run_id="run-ok") == (execution.get_batch_in_tx(tx, "batch-ok"),)
            skips = execution.batch_skips_in_tx(tx, "batch-ok")
            assert {skip.intent_id for skip in skips} == {"i-buy-b", "i-sell-b"}
            assert execution.get_plan_in_tx(tx, plan_a.plan_id) == plan_a
            assert execution.plans_in_tx(tx, batch_id="batch-ok", unit_id=unit.unit_id, status="pending") == (plan_a,)
            assert execution.find_order_by_plan_in_tx(tx, plan_a.plan_id) is None
            assert execution.orders_in_tx(tx) == ()
            assert execution.order_summary_in_tx(tx).total == 0
            assert execution.unit_references(tx, unit.unit_id) == (plan_a.plan_id,)

        # 同事务撤权失效只作用于未发计划，不影响外部确认。
        with uow.write() as tx:
            execution.invalidate_unsent(tx, "wf-1", "工作流已暂停", run_ids=frozenset({"run-ok"}))
        with uow.read() as tx:
            invalid = execution.get_plan_in_tx(tx, plan_a.plan_id)
            assert (invalid.status, invalid.reason) == ("invalid", "工作流已暂停")
            assert execution.plans_in_tx(tx, status="invalid") == (invalid,)
            assert execution.plans_in_tx(tx, expired=True) == ()
    finally:
        uow.close()


def _build_offline_stack(
    uow: UnitOfWork,
    *,
    account_id: str = "acct-main",
    control: Control | None = None,
    bind_account: bool = True,
) -> tuple[
    Clock,
    Market,
    WorkflowStore,
    ExecutionStore,
    WorkbenchLedger,
    AccountService,
    WorkbenchTerminal,
    WorkbenchExecution,
    Control,
]:
    clock = Clock()
    market = Market(clock)
    wf_store = WorkflowStore()
    exec_store = ExecutionStore()
    ctrl = control if control is not None else Control(clock)
    ctrl.account_id = account_id
    offline = OfflineTerminal({"account_id": account_id}, clock, control=ctrl)
    session = ManagedSession(offline, clock)
    terminal = WorkbenchTerminal(uow, clock, session, store=exec_store)
    ledger = WorkbenchLedger(uow, cast(MarketData, market), clock)
    account = AccountService(uow, ledger, clock)
    account_stub = Terminal(clock, uow)
    wire_fixture_reconciliation(account, ledger, account_stub.account)
    execution = WorkbenchExecution(
        uow,
        SubmissionGate(wf_store),
        ledger,
        market,
        terminal,
        clock,
        store=exec_store,
        submission_resources=account.account_resources,
        account_submission_check=lambda tx, plan: None,
    )
    terminal.submission_permit = execution.permit_send
    terminal.on_dispatch = execution.mark_dispatched
    if bind_account:
        terminal.account_evidence(
            AccountEvidence(account_id, clock.now(), D(60000), D(0), (), ()),
            0,
        )
    return clock, market, wf_store, exec_store, ledger, account, terminal, execution, ctrl


def test_confirm_stage_rollback_and_commit_unknown_never_call_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    uow = MemoryUnitOfWork()
    try:
        clock, market, wf_store, exec_store, ledger, account, terminal, execution, ctrl = _build_offline_stack(uow)
        unit = ledger.create_unit(UnitConfig("主单元", 2, "remaining_holding_quota"))
        ledger.set_fee_rule(FEE)
        allocate(account, unit.unit_id, cash=40000)
        _seed_authorized_run(uow, wf_store, run_id="run-1")
        intent = Intent(
            "i-1", "r-1", "n-1", 0, PositionKey(unit.unit_id, STOCK_A), "buy", RULE, NOW + timedelta(minutes=3)
        )
        (plan,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent,)))

        # 暂存事务中途故障时，账本预占、原单、原单来源与计划状态整体回滚，且不调用终端。
        def fail_origin(tx: WriteTx, order_id: str, trading_date: date) -> None:
            raise RuntimeError("模拟写入原单来源失败")

        with monkeypatch.context() as patch:
            patch.setattr(exec_store, "insert_origin", fail_origin)
            with pytest.raises(RuntimeError, match="模拟写入原单来源失败"):
                execution.confirm_plan(plan.plan_id)

        with uow.read() as tx:
            assert ledger.reservations(tx, ()) == ()
            assert execution.orders_in_tx(tx) == ()
            assert execution.get_plan_in_tx(tx, plan.plan_id).status == "pending"
        assert ctrl.commands == []

        # 提交前中断（commit_unknown）不调用终端，账本与计划保持原状。
        faulty_before = WorkbenchExecution(
            cast(UnitOfWork, FaultyDriver(uow, "before")),
            SubmissionGate(wf_store),
            ledger,
            market,
            terminal,
            clock,
            store=exec_store,
            submission_resources=account.account_resources,
            account_submission_check=lambda tx, plan: None,
        )
        with pytest.raises(Rejected) as err:
            faulty_before.confirm_plan(plan.plan_id)
        assert err.value.problem.code == "commit_unknown"
        assert ctrl.commands == []
        with uow.read() as tx:
            assert ledger.reservations(tx, ()) == ()
            assert execution.get_plan_in_tx(tx, plan.plan_id).status == "pending"

        # 提交后回执丢失按稳定计划身份核对并恢复原单，不调用终端且不重复建单。
        faulty_after = WorkbenchExecution(
            cast(UnitOfWork, FaultyDriver(uow, "after")),
            SubmissionGate(wf_store),
            ledger,
            market,
            terminal,
            clock,
            store=exec_store,
            submission_resources=account.account_resources,
            account_submission_check=lambda tx, plan: None,
        )
        recovered = faulty_after.confirm_plan(plan.plan_id)
        assert (recovered.send_state, recovered.reconciliation) == ("possibly_sent", "needs_evidence")
        assert ctrl.commands == []
        assert execution.confirm_plan(plan.plan_id) == recovered
        assert ctrl.commands == []
        with uow.read() as tx:
            assert len(execution.orders_in_tx(tx)) == 1
            assert len(ledger.reservations(tx, ())) == 1
            assert execution.get_plan_in_tx(tx, plan.plan_id).status == "submitted"
            origin_plan, origin_day = execution.order_origin_in_tx(tx, recovered.order_id)
            assert origin_plan.plan_id == plan.plan_id and origin_day == date(2026, 11, 20)
    finally:
        uow.close()


def test_permit_send_exits_read_tx_before_dispatch_and_blocks_on_concurrent_revocation() -> None:
    uow = MemoryUnitOfWork()
    try:
        tx_closed_during_dispatch: list[bool] = []
        _clock, _market, wf_store, _exec_store, ledger, account, _terminal, execution, ctrl = _build_offline_stack(uow)
        unit = ledger.create_unit(UnitConfig("主单元", 2, "remaining_holding_quota"))
        ledger.set_fee_rule(FEE)
        allocate(account, unit.unit_id, cash=40000)

        # 场景 1：正常发送时，原生 dispatch 阶段 permit_send 的 ReadTx 已退出，允许并发/同链新事务。
        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-1")
        intent1 = Intent(
            "i-1", "r-1", "n-1", 0, PositionKey(unit.unit_id, STOCK_A), "buy", RULE, NOW + timedelta(minutes=3)
        )
        (plan1,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent1,)))

        orig_send = ctrl.send

        def checking_send(request: OrderRequest, context: CommandContext) -> SendEvidence:
            def dispatch() -> None:
                # 若 permit_send 的只读事务尚未退出，此处开启短事务会触发同调用链嵌套 TransactionError。
                with uow.read() as inner_tx:
                    assert inner_tx.read_only is True
                tx_closed_during_dispatch.append(True)
                ctrl.commands.append(
                    f"{request.side.value} {request.security.code} {request.limit_price:.2f} {request.quantity} -notip"
                )

            context.before_send(dispatch, verify_identity=lambda: None)
            return SendEvidence(
                SendStatus.ECHO,
                ExternalOrderReference(ctrl.account_id, request.order_date, ctrl.contract),
                "回显",
            )

        ctrl.send = checking_send  # type: ignore[method-assign]
        order1 = execution.confirm_plan(plan1.plan_id)
        assert tx_closed_during_dispatch == [True]
        assert len(ctrl.commands) == 1
        assert order1.send_state == "terminal_received"

        # 场景 2：在 _stage 提交后、permit_send 最终许可复核前撤销工作流授权，阻止原生发送并释放预占。
        _seed_authorized_run(uow, wf_store, workflow_id="wf-2", run_id="run-2")
        unit2 = ledger.create_unit(UnitConfig("二号单元", 2, "equal_batch"))
        allocate(account, unit2.unit_id, cash=20000)
        intent2 = Intent(
            "i-2", "r-2", "n-1", 0, PositionKey(unit2.unit_id, STOCK_B), "buy", RULE, NOW + timedelta(minutes=3)
        )
        (plan2,) = execution.plan_batch(Batch("batch-2", "wf-2", "run-2", (intent2,)))

        def revoke_before_permit(request: OrderRequest, context: CommandContext) -> SendEvidence:
            with uow.write() as tx:
                wf_store.revoke_workflow_runs(tx, "wf-2")
            return orig_send(request, context)

        ctrl.send = revoke_before_permit  # type: ignore[method-assign]
        order2 = execution.confirm_plan(plan2.plan_id)
        assert len(ctrl.commands) == 1  # 未发出第二笔原生命令
        assert (order2.send_state, order2.termination, order2.reconciliation) == ("not_sent", "not_sent", "reconciled")
        with uow.read() as tx:
            res = [r for r in ledger.reservations(tx, ()) if r.order_id == order2.order_id]
            assert len(res) == 1 and res[0].status == "released"
    finally:
        uow.close()


def test_send_unknown_preserves_order_and_reservation_and_fixed_plan_invariants() -> None:
    uow = MemoryUnitOfWork()
    try:
        _clock, market, wf_store, _exec_store, ledger, account, _terminal, execution, ctrl = _build_offline_stack(uow)
        unit = ledger.create_unit(UnitConfig("主单元", 2, "remaining_holding_quota"))
        ledger.set_fee_rule(FEE)
        allocate(account, unit.unit_id, cash=40000)

        # 1. 发送阶段抛出未知异常：保留原单身份与活动预占，重复确认返回同一原单不重发。
        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-1")
        intent1 = Intent(
            "i-1", "r-1", "n-1", 0, PositionKey(unit.unit_id, STOCK_A), "buy", RULE, NOW + timedelta(minutes=3)
        )
        (plan1,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent1,)))
        orig_send = ctrl.send

        def timeout_after_dispatch(request: OrderRequest, context: CommandContext) -> SendEvidence:
            orig_send(request, context)
            raise TimeoutError("回报超时")

        ctrl.send = timeout_after_dispatch  # type: ignore[method-assign]
        order1 = execution.confirm_plan(plan1.plan_id)
        assert (order1.send_state, order1.reconciliation) == ("possibly_sent", "needs_evidence")
        assert len(ctrl.commands) == 1
        assert execution.confirm_plan(plan1.plan_id) == order1
        assert len(ctrl.commands) == 1
        with uow.read() as tx:
            res = [r for r in ledger.reservations(tx, ()) if r.order_id == order1.order_id]
            assert len(res) == 1 and res[0].status == "active"

        # 已建单计划不可取消，拒绝时附上该原单。
        with pytest.raises(Rejected) as conflict:
            execution.cancel_plan(plan1.plan_id)
        assert isinstance(conflict.value.problem, PlanCancellationConflict)
        assert conflict.value.problem.order == order1

        # 2. 行情价变动时固定计划不得静默改价或缩量，确认直接拒绝失效且不调用终端。
        ctrl.send = orig_send  # type: ignore[method-assign]
        _seed_authorized_run(uow, wf_store, workflow_id="wf-2", run_id="run-2")
        intent2 = Intent(
            "i-2", "r-2", "n-1", 0, PositionKey(unit.unit_id, STOCK_B), "buy", RULE, NOW + timedelta(minutes=3)
        )
        (plan2,) = execution.plan_batch(Batch("batch-2", "wf-2", "run-2", (intent2,)))
        orig_quote = market.quote
        market.quote = lambda security, deadline: replace(  # type: ignore[method-assign]
            orig_quote(security, deadline),
            asks=tuple(replace(lv, price=lv.price + D("0.50")) for lv in orig_quote(security, deadline).asks),
        )
        with pytest.raises(Rejected, match="定价依据已变更"):
            execution.confirm_plan(plan2.plan_id)
        assert len(ctrl.commands) == 1
        assert execution.get_plan(plan2.plan_id).status == "invalid"

        # 3. 计划取消幂等；未发送即取消不会调用终端。
        market.quote = orig_quote  # type: ignore[method-assign]
        _seed_authorized_run(uow, wf_store, workflow_id="wf-3", run_id="run-3")
        intent3 = Intent(
            "i-3", "r-3", "n-1", 0, PositionKey(unit.unit_id, STOCK_B), "buy", RULE, NOW + timedelta(minutes=3)
        )
        (plan3,) = execution.plan_batch(Batch("batch-3", "wf-3", "run-3", (intent3,)))
        cancelled = execution.cancel_plan(plan3.plan_id)
        assert cancelled.status == "invalid" and cancelled.reason == "用户已取消计划"
        assert execution.cancel_plan(plan3.plan_id) == cancelled
        assert len(ctrl.commands) == 1
    finally:
        uow.close()


def test_terminal_account_binding_and_disk_reopen_persistence(tmp_path: Path) -> None:
    db_dir = tmp_path / "workbench"
    db = replace(WorkbenchDatabase.initialize(db_dir), synchronous="OFF")
    clock, _market, wf_store, exec_store, ledger, account, terminal, execution, ctrl = _build_offline_stack(
        db, account_id="acct-A", bind_account=False
    )
    unit = ledger.create_unit(UnitConfig("实盘单元", 2, "equal_batch"))
    ledger.set_fee_rule(FEE)
    allocate(account, unit.unit_id, cash=20000)
    _seed_authorized_run(db, wf_store, workflow_id="wf-1", run_id="run-1")
    intent = Intent("i-1", "r-1", "n-1", 0, PositionKey(unit.unit_id, STOCK_A), "buy", RULE, NOW + timedelta(minutes=3))
    (plan_unbound,) = execution.plan_batch(Batch("batch-unbound", "wf-1", "run-1", (intent,)))

    # 未建立账户绑定前发送被拒为 not_sent，不发出原生命令。
    unbound_order = execution.confirm_plan(plan_unbound.plan_id)
    assert (unbound_order.send_state, unbound_order.termination, unbound_order.reconciliation) == (
        "not_sent",
        "not_sent",
        "reconciled",
    )
    assert ctrl.commands == []

    # 首次账户证据建立绑定后正常发送并记录外部合同号。
    terminal.account_evidence(AccountEvidence("acct-A", clock.now(), D(60000), D(0), (), ()), 0)
    _seed_authorized_run(db, wf_store, workflow_id="wf-2", run_id="run-2")
    intent2 = Intent(
        "i-2", "r-2", "n-1", 0, PositionKey(unit.unit_id, STOCK_A), "buy", RULE, NOW + timedelta(minutes=3)
    )
    (plan_bound,) = execution.plan_batch(Batch("batch-bound", "wf-2", "run-2", (intent2,)))
    bound_order = execution.confirm_plan(plan_bound.plan_id)
    assert bound_order.external_order_id == "0007"
    assert len(ctrl.commands) == 1

    # 重新打开磁盘数据库校验 schema 完整且原单、来源、账户绑定均持久保留；不同账户会话被拒绝。
    reopened = replace(WorkbenchDatabase.open(db_dir), synchronous="OFF")
    with reopened.read() as tx:
        assert exec_store.get_bound_account_id(tx) == "acct-A"
        assert exec_store.get_order(tx, bound_order.order_id) == bound_order
        assert exec_store.list_bound_origins(tx) == (
            BoundOrigin(date(2026, 11, 20), "0007", bound_order.order_id, replace(plan_bound, status="submitted")),
        )

    other_ctrl = Control(clock)
    other_ctrl.account_id = "acct-B"
    other_terminal = WorkbenchTerminal(
        reopened,
        clock,
        ManagedSession(OfflineTerminal({"account_id": "acct-B"}, clock, control=other_ctrl), clock),
        store=exec_store,
    )
    with pytest.raises(Rejected, match="不属于本库已核验的账户"):
        other_terminal.account_evidence(AccountEvidence("acct-B", clock.now(), D(60000), D(0), (), ()), 0)
    assert other_ctrl.commands == []
