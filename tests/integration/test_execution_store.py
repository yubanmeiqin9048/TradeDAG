from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import Literal, cast
from weakref import WeakKeyDictionary

import pytest
from tradedag_sdk import BookLevel, History, InputSpec, Quote, Security, SecurityFacts, Stamp
from tradedag_sdk.terminal import AccountEvidence, ExternalOrderRef, OrderRequest, SendEvidence, SendGate
from tradedag_sdk.types import PositionKey, Problem, Rejected

from tests.support.memory_uow import MemoryUnitOfWork
from tests.support.terminal_fake import Control, OfflineTerminal
from tradedag.formula.models import ConstantValue
from tradedag.kernel.tx import ReadTx, TransactionError, UnitOfWork, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.market.models import DragonBoard, LimitEvents, MarketData
from tradedag.platform.db import WorkbenchDatabase, resource_revision
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading import (
    AccountCollection,
    AccountService,
    TerminalDispatchHooks,
    WorkbenchExecution,
    WorkbenchLedger,
    WorkbenchTerminal,
)
from tradedag.trading.execution._sql import (
    EXECUTION_SCHEMA,
    ExecutionStore,
    PendingResourceRejection,
    PlanningDecision,
    PlanStatus,
    ReconciliationStatus,
    SendState,
)
from tradedag.trading.execution.service import CollectionObservation, ResourceRejectionDemand
from tradedag.trading.models import (
    AccountBaseline,
    AccountReconciliation,
    AccountSnapshot,
    AllocateLot,
    Allocation,
    AllocationView,
    Batch,
    BookedFill,
    BoundOrigin,
    FeeRule,
    Fill,
    Intent,
    Order,
    OrderOrigin,
    Plan,
    PlanCancellationConflict,
    PlanningSkip,
    ReconciliationCheck,
    ReconciliationChecks,
    TerminalOrderEvidence,
    UnitConfig,
)
from tradedag.trading.venues.terminal import CapturedActivity, TerminalSession
from tradedag.workflow import WorkflowSubmissionGate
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

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
STOCK_A = Security("SH", "600001")
STOCK_B = Security("SH", "600002")
FEE = FeeRule(D("0.001"), D(5), D(0), D("0.001"), D("0.00025"), D(5))
RULE = TradeRule(1, Pricing("counterparty", 1), "manual")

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
    "ex_sim_consumption",
    "ex_sim_match",
    "ex_sim_baseline",
)


class _Clock:
    def __init__(self) -> None:
        self.at = NOW

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.at.timestamp()


class _Market(MarketData):
    def __init__(self, clock: _Clock) -> None:
        self.clock = clock

    def history(
        self, security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, *, refresh: bool = False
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
        return Stamp(kind, self.clock.at, None, self.clock.at.date(), "行情替身")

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


class _TerminalStub:
    def __init__(self, clock: _Clock, db: UnitOfWork) -> None:
        self.clock = clock
        self.db = db
        self.sent: list[str] = []
        self.snapshot = AccountSnapshot("账户", clock.now(), D(60000), (), D(0), 0)

    def account(self, deadline: datetime) -> AccountSnapshot:
        del deadline
        with self.db.read() as tx:
            revision = resource_revision(tx)
        return replace(
            self.snapshot,
            received_at=self.clock.at,
            resource_revision=revision,
            account_snapshot_id=f"{self.snapshot.account_snapshot_id}:revision={revision}",
        )

    def send(
        self, order_id: str, plan: Plan, deadline: datetime, *, hooks: TerminalDispatchHooks | None = None
    ) -> TerminalOrderEvidence:
        del plan, deadline, hooks
        self.sent.append(order_id)
        raise TimeoutError

    def query(
        self, order: Order, deadline: datetime, *, hooks: TerminalDispatchHooks | None = None
    ) -> TerminalOrderEvidence:
        del order, deadline, hooks
        raise TimeoutError

    def cancel(
        self, order: Order, deadline: datetime, *, hooks: TerminalDispatchHooks | None = None
    ) -> TerminalOrderEvidence:
        del order, deadline, hooks
        raise TimeoutError


class _FaultyDriver:
    def __init__(self, db: UnitOfWork, mode: Literal["before", "after"]) -> None:
        self.db = db
        self.mode: Literal["before", "after"] | None = mode

    def read(self) -> AbstractContextManager[ReadTx]:
        return self.db.read()

    @contextmanager
    def write(self) -> Generator[WriteTx]:
        mode, self.mode = self.mode, None
        with self.db.write() as tx:
            yield tx
            if mode == "before":
                raise sqlite3.OperationalError("模拟提交前中断")
        if mode == "after":
            raise sqlite3.OperationalError("模拟提交回执丢失")


class _FixtureAccountOrchestrator:
    def __init__(
        self,
        account: AccountService,
        ledger: WorkbenchLedger,
        read_account: Callable[[datetime], AccountSnapshot],
    ) -> None:
        self.account = account
        self.ledger = ledger
        self.read_account = read_account

    def refresh_account(self) -> AccountReconciliation:
        now = self.ledger.clock.now()
        snapshot = self.read_account(now + timedelta(seconds=5))
        day = now.date()
        verified = ReconciliationCheck("verified", None)
        cash = verified if snapshot.available_cash is not None else ReconciliationCheck("failed", "现金证据不可用")
        checks = ReconciliationChecks(verified, verified, cash, verified, verified)
        result = AccountReconciliation(cash == verified, now, day, checks, snapshot)
        if not result.complete:
            return result
        with self.ledger.uow.write() as tx:
            self.account.save_reconciled_account(tx, snapshot)
            self.ledger.establish_external_baseline(tx, snapshot)
            self.account.save_account_baseline(
                tx,
                AccountBaseline(
                    snapshot.account_snapshot_id, snapshot.received_at, now, now, day, day, snapshot.resource_revision
                ),
            )
            self.account.save_reconciliation(tx, result)
        return result

    def require_allocation(self, tx: ReadTx, result: AccountReconciliation) -> None:
        if not result.complete:
            raise Rejected(Problem("read_failed", result.checks.cash.reason or "账户证据不可用"))
        assert result.snapshot is not None
        assert self.account.basis_matches(tx, result.snapshot.account_snapshot_id)

    def confirm_allocation(self, allocation_id: str) -> AllocationView:
        view = self.account.get_allocation(allocation_id)
        if view.status == "confirmed":
            return view
        result = self.refresh_account()
        with self.ledger.uow.write() as tx:
            view = self.account.get_allocation_in_tx(tx, allocation_id)
            if view.status == "confirmed":
                return view
            self.require_allocation(tx, result)
            assert result.snapshot is not None
            return self.account.commit_confirmed_allocation(tx, allocation_id, result.snapshot.account_snapshot_id)


_FIXTURE_ORCHESTRATORS: WeakKeyDictionary[AccountService, _FixtureAccountOrchestrator] = WeakKeyDictionary()


def _wire_fixture_reconciliation(
    account: AccountService,
    ledger: WorkbenchLedger,
    read_account: Callable[[datetime], AccountSnapshot],
) -> _FixtureAccountOrchestrator:
    orchestrator = _FixtureAccountOrchestrator(account, ledger, read_account)
    _FIXTURE_ORCHESTRATORS[account] = orchestrator
    return orchestrator


def _allocate(
    account: AccountService, uid: str, cash: int | str | D = 0, lots: tuple[AllocateLot, ...] = ()
) -> AllocationView:
    result = _FIXTURE_ORCHESTRATORS[account].refresh_account()
    assert result.snapshot is not None
    preview = account.preview_allocation(
        Allocation(unit_id=uid, account_snapshot_id=result.snapshot.account_snapshot_id, cash=D(cash), lots=lots)
    )
    return _FIXTURE_ORCHESTRATORS[account].confirm_allocation(preview.allocation_id)


def _dispatch_hooks(execution: WorkbenchExecution) -> TerminalDispatchHooks:
    return TerminalDispatchHooks(
        permit_send=execution.permit_send,
        on_dispatch=execution.mark_dispatched,
    )


def _sample_batch(batch_id: str = "batch-1", run_id: str = "run-1") -> Batch:
    intent_a = Intent(
        "i-1",
        "res-1",
        "node-1",
        0,
        PositionKey("unit-1", STOCK_A),
        "buy",
        TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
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
        TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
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


def test_execution_schema_registered_with_expected_tables_and_triggers() -> None:
    assert EXECUTION_SCHEMA in ALL_SCHEMA_COMPONENTS
    assert EXECUTION_SCHEMA.tables == EXPECTED_EXECUTION_TABLES
    assert EXECUTION_SCHEMA.indexes == ("ex_one_batch", "ex_one_order", "ex_sim_match_order")
    assert tuple(trigger.table for trigger in EXECUTION_SCHEMA.resource_triggers) == ("ex_order",)
    assert {rule.table: rule.topics for rule in EXECUTION_SCHEMA.change_rules} == {
        "ex_batch": ("runs",),
        "ex_plan": ("plans",),
        "ex_order": ("orders",),
        "ex_fill": ("orders",),
        "ex_evidence": ("orders",),
        "ex_sim_match": ("orders",),
        "ex_account": ("account",),
    }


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

        with uow.write() as tx:
            store.save_batch(tx, batch)
            store.save_plan(tx, plan_a)
            store.save_order(tx, order)
            assert store.bind_account_id(tx, "acct-1") == "acct-1"
            assert store.bind_account_id(tx, "acct-other") == "acct-1"

        assert published == [("plans", "orders", "runs", "account")]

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

            with pytest.raises(TransactionError):
                store.save_plan(cast(WriteTx, tx), plan_a)

            with pytest.raises(Rejected) as missing:
                store.get_plan(tx, "missing-plan")
            assert missing.value.problem.code == "not_found"

        with uow.write() as tx:
            with pytest.raises(RuntimeError), tx.savepoint("rollback_exec"):
                store.save_order(tx, replace(order, termination="filled", reconciliation="reconciled"))
                assert resource_revision(tx) == 1
                raise RuntimeError("回滚保存点")
            assert resource_revision(tx) == 0
            assert store.get_order(tx, order.order_id) == order

        assert published == [("plans", "orders", "runs", "account")]

        with uow.write() as tx:
            filled = replace(order, external_order_id="EXT-001", termination="filled", reconciliation="reconciled")
            store.save_order(tx, filled)
            store.bind_origin_external_id(tx, order.order_id, "EXT-001")
            assert resource_revision(tx) == 1

        assert published == [("plans", "orders", "runs", "account"), ("orders",)]
        with uow.read() as tx:
            assert store.list_bound_origins(tx) == (BoundOrigin(date(2026, 11, 20), "EXT-001", order.order_id, plan_a),)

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
    paused: bool = False,
) -> None:
    trigger = TriggerNode("trigger", "手动入口", ManualSchedule("manual"))
    graph = Graph(
        nodes=(
            Node(entry_id, 0, 0, True, trigger),
            Node("src", 10, 0, True, SourceNode("source", "niulai", "s1")),
        ),
        edges=(Edge("e1", entry_id, "start", "src", "start", "start"),),
    )
    rev_id = f"rev-{workflow_id}"
    wf = Workflow(
        workflow_id,
        "工作流",
        rev_id,
        paused=paused,
        live_authorized=authorized,
        simulated_authorized=False,
        archived=False,
    )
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
            wf_store.set_entry_paused(tx, workflow_id, entry_id, paused)
        wf_store.set_entry_authorized(tx, workflow_id, entry_id, "live", authorized)
        wf_store.insert_run(tx, run, live_permitted=permitted, simulated_permitted=False)


def test_plan_admission_shares_gate_and_ledger_without_early_reservations_and_supports_read_tx_queries() -> None:
    uow = MemoryUnitOfWork()
    try:
        clock = _Clock()
        market = _Market(clock)
        terminal = _TerminalStub(clock, uow)
        wf_store = WorkflowStore()
        exec_store = ExecutionStore()
        ledger = WorkbenchLedger(uow, market, clock)
        account = AccountService(uow, ledger, clock)
        _wire_fixture_reconciliation(account, ledger, terminal.account)
        execution = WorkbenchExecution(
            uow,
            WorkflowSubmissionGate(_store=wf_store),
            ledger,
            market,
            terminal,
            clock,
            store=exec_store,
            submission_resources=account.account_resources,
            account_submission_check=lambda tx, plan: None,
        )
        unit = ledger.create_unit(UnitConfig("主单元", 2))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=40000)

        _seed_authorized_run(
            uow, wf_store, workflow_id="wf-paused", run_id="run-paused", authorized=False, permitted=False, paused=True
        )
        paused_intent = Intent(
            "i-paused",
            "r-p",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        with pytest.raises(Rejected) as refused:
            execution.plan_batch(Batch("batch-paused", "wf-paused", "run-paused", (paused_intent,)))
        assert refused.value.problem.code == "paused"
        with uow.read() as tx:
            assert execution.batches_in_tx(tx) == ()
            assert execution.plans_in_tx(tx) == ()

        _seed_authorized_run(
            uow, wf_store, workflow_id="wf-unauth", run_id="run-unauth", authorized=False, permitted=False
        )
        unauth_intent = Intent(
            "i-unauth",
            "r-u",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (preview_plan,) = execution.plan_batch(Batch("batch-unauth", "wf-unauth", "run-unauth", (unauth_intent,)))
        assert preview_plan.status == "preview"
        with pytest.raises(Rejected) as refused:
            execution.confirm_plan(preview_plan.plan_id, hooks=_dispatch_hooks(execution))
        assert refused.value.problem.code == "unauthorized"

        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-ok", authorized=True, permitted=True)
        buy_a = Intent(
            "i-buy-a",
            "r-1",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        buy_b_conflict = Intent(
            "i-buy-b",
            "r-1",
            "n-1",
            1,
            PositionKey(unit.unit_id, STOCK_B),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        sell_b = Intent(
            "i-sell-b",
            "r-2",
            "n-2",
            0,
            PositionKey(unit.unit_id, STOCK_B),
            "sell",
            TradeSizing("all"),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan_a,) = execution.plan_batch(Batch("batch-ok", "wf-1", "run-ok", (buy_a, buy_b_conflict, sell_b)))
        assert plan_a.position == PositionKey(unit.unit_id, STOCK_A)
        assert plan_a.status == "pending"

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
    _Clock,
    _Market,
    WorkflowStore,
    ExecutionStore,
    WorkbenchLedger,
    AccountService,
    WorkbenchTerminal,
    WorkbenchExecution,
    Control,
]:
    clock = _Clock()
    market = _Market(clock)
    wf_store = WorkflowStore()
    exec_store = ExecutionStore()
    ctrl = control if control is not None else Control(clock)
    ctrl.account_id = account_id
    offline = OfflineTerminal({"account_id": account_id}, clock, control=ctrl)
    session = TerminalSession(offline, clock)
    terminal = WorkbenchTerminal(uow, clock, session, origin_store=exec_store)
    ledger = WorkbenchLedger(uow, market, clock)
    account = AccountService(uow, ledger, clock)
    account_stub = _TerminalStub(clock, uow)
    _wire_fixture_reconciliation(account, ledger, account_stub.account)
    execution = WorkbenchExecution(
        uow,
        WorkflowSubmissionGate(_store=wf_store),
        ledger,
        market,
        terminal,
        clock,
        store=exec_store,
        submission_resources=account.account_resources,
        account_submission_check=lambda tx, plan: None,
    )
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
        hooks = _dispatch_hooks(execution)
        unit = ledger.create_unit(UnitConfig("主单元", 2))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=40000)
        _seed_authorized_run(uow, wf_store, run_id="run-1")
        intent = Intent(
            "i-1",
            "r-1",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent,)))

        def fail_origin(tx: WriteTx, order_id: str, trading_date: date) -> None:
            del tx, order_id, trading_date
            raise RuntimeError("模拟写入原单来源失败")

        with monkeypatch.context() as patch:
            patch.setattr(exec_store, "insert_origin", fail_origin)
            with pytest.raises(RuntimeError, match="模拟写入原单来源失败"):
                execution.confirm_plan(plan.plan_id, hooks=hooks)

        with uow.read() as tx:
            assert ledger.reservations(tx, ()) == ()
            assert execution.orders_in_tx(tx) == ()
            assert execution.get_plan_in_tx(tx, plan.plan_id).status == "pending"
        assert ctrl.commands == []

        faulty_before = WorkbenchExecution(
            cast(UnitOfWork, _FaultyDriver(uow, "before")),
            WorkflowSubmissionGate(_store=wf_store),
            ledger,
            market,
            terminal,
            clock,
            store=exec_store,
            submission_resources=account.account_resources,
            account_submission_check=lambda tx, plan: None,
        )
        with pytest.raises(Rejected) as err:
            faulty_before.confirm_plan(plan.plan_id, hooks=_dispatch_hooks(faulty_before))
        assert err.value.problem.code == "commit_unknown"
        assert ctrl.commands == []
        with uow.read() as tx:
            assert ledger.reservations(tx, ()) == ()
            assert execution.get_plan_in_tx(tx, plan.plan_id).status == "pending"

        faulty_after = WorkbenchExecution(
            cast(UnitOfWork, _FaultyDriver(uow, "after")),
            WorkflowSubmissionGate(_store=wf_store),
            ledger,
            market,
            terminal,
            clock,
            store=exec_store,
            submission_resources=account.account_resources,
            account_submission_check=lambda tx, plan: None,
        )
        recovered = faulty_after.confirm_plan(plan.plan_id, hooks=_dispatch_hooks(faulty_after))
        assert (recovered.send_state, recovered.reconciliation) == ("possibly_sent", "needs_evidence")
        assert ctrl.commands == []
        assert execution.confirm_plan(plan.plan_id, hooks=hooks) == recovered
        assert ctrl.commands == []
        with uow.read() as tx:
            assert len(execution.orders_in_tx(tx)) == 1
            assert len(ledger.reservations(tx, ())) == 1
            assert execution.get_plan_in_tx(tx, plan.plan_id).status == "submitted"
            origin_plan, origin_day = execution.order_origin_in_tx(tx, recovered.order_id)
            assert origin_plan.plan_id == plan.plan_id and origin_day == date(2026, 11, 20)
    finally:
        uow.close()


def test_permit_send_exits_read_tx_before_dispatch_and_blocks_on_concurrent_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow = MemoryUnitOfWork()
    try:
        tx_closed_during_dispatch: list[bool] = []
        _clock, _market, wf_store, _exec_store, ledger, account, _terminal, execution, ctrl = _build_offline_stack(uow)
        hooks = _dispatch_hooks(execution)
        unit = ledger.create_unit(UnitConfig("主单元", 2))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=40000)

        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-1")
        intent1 = Intent(
            "i-1",
            "r-1",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan1,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent1,)))

        orig_send = ctrl.send

        def checking_send(request: OrderRequest, gate: SendGate) -> SendEvidence:
            def dispatch() -> None:
                with uow.read() as inner_tx:
                    assert inner_tx.read_only is True
                tx_closed_during_dispatch.append(True)
                ctrl.commands.append(
                    f"{request.side} {request.security.code} {request.limit_price:.2f} {request.quantity} -notip"
                )

            gate.dispatch(dispatch, verify_identity=lambda: None)
            return SendEvidence(
                "echo",
                ExternalOrderRef(ctrl.account_id, request.order_date, ctrl.contract),
                "回显",
            )

        monkeypatch.setattr(ctrl, "send", checking_send)
        order1 = execution.confirm_plan(plan1.plan_id, hooks=hooks)
        assert tx_closed_during_dispatch == [True]
        assert len(ctrl.commands) == 1
        assert order1.send_state == "terminal_received"

        _seed_authorized_run(uow, wf_store, workflow_id="wf-2", run_id="run-2")
        unit2 = ledger.create_unit(UnitConfig("二号单元", 2))
        _allocate(account, unit2.unit_id, cash=20000)
        intent2 = Intent(
            "i-2",
            "r-2",
            "n-1",
            0,
            PositionKey(unit2.unit_id, STOCK_B),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan2,) = execution.plan_batch(Batch("batch-2", "wf-2", "run-2", (intent2,)))

        def revoke_before_permit(request: OrderRequest, gate: SendGate) -> SendEvidence:
            with uow.write() as tx:
                wf_store.revoke_workflow_runs(tx, "wf-2")
            return orig_send(request, gate)

        monkeypatch.setattr(ctrl, "send", revoke_before_permit)
        order2 = execution.confirm_plan(plan2.plan_id, hooks=hooks)
        assert len(ctrl.commands) == 1
        assert (order2.send_state, order2.termination, order2.reconciliation) == ("not_sent", "not_sent", "reconciled")
        with uow.read() as tx:
            res = [r for r in ledger.reservations(tx, ()) if r.order_id == order2.order_id]
            assert len(res) == 1 and res[0].status == "released"
    finally:
        uow.close()


def test_send_unknown_preserves_order_and_reservation_and_fixed_plan_invariants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow = MemoryUnitOfWork()
    try:
        _clock, market, wf_store, _exec_store, ledger, account, _terminal, execution, ctrl = _build_offline_stack(uow)
        hooks = _dispatch_hooks(execution)
        unit = ledger.create_unit(UnitConfig("主单元", 2))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=40000)

        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-1")
        intent1 = Intent(
            "i-1",
            "r-1",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan1,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent1,)))
        orig_send = ctrl.send

        def timeout_after_dispatch(request: OrderRequest, gate: SendGate) -> SendEvidence:
            orig_send(request, gate)
            raise TimeoutError("回报超时")

        with monkeypatch.context() as patch:
            patch.setattr(ctrl, "send", timeout_after_dispatch)
            order1 = execution.confirm_plan(plan1.plan_id, hooks=hooks)
            assert (order1.send_state, order1.reconciliation) == ("possibly_sent", "needs_evidence")
            assert len(ctrl.commands) == 1
            assert execution.confirm_plan(plan1.plan_id, hooks=hooks) == order1
            assert len(ctrl.commands) == 1
            with uow.read() as tx:
                res = [r for r in ledger.reservations(tx, ()) if r.order_id == order1.order_id]
                assert len(res) == 1 and res[0].status == "active"

            with pytest.raises(Rejected) as conflict:
                execution.cancel_plan(plan1.plan_id)
            assert isinstance(conflict.value.problem, PlanCancellationConflict)
            projected_order1 = execution.project_order(order1)
            assert conflict.value.problem.order == projected_order1
            assert projected_order1.security == plan1.position.security
            assert projected_order1.side == plan1.side
            assert projected_order1.unit_id == plan1.position.unit_id
            assert projected_order1.planned_shares == plan1.shares
            assert projected_order1.limit_price == plan1.limit_price
            assert projected_order1.trading_date == NOW.date()

        _seed_authorized_run(uow, wf_store, workflow_id="wf-2", run_id="run-2")
        intent2 = Intent(
            "i-2",
            "r-2",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_B),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan2,) = execution.plan_batch(Batch("batch-2", "wf-2", "run-2", (intent2,)))
        orig_facts = market.facts
        with monkeypatch.context() as patch:
            patch.setattr(
                market,
                "facts",
                lambda security, deadline, *, financial=False: replace(
                    orig_facts(security, deadline, financial=financial),
                    upper_limit=plan2.limit_price - D("0.10"),
                ),
            )
            with pytest.raises(Rejected, match="涨跌停"):
                execution.confirm_plan(plan2.plan_id, hooks=hooks)
            assert len(ctrl.commands) == 1
            assert execution.get_plan(plan2.plan_id).status == "invalid"
        _seed_authorized_run(uow, wf_store, workflow_id="wf-3", run_id="run-3")
        intent3 = Intent(
            "i-3",
            "r-3",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_B),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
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
    db = replace(WorkbenchDatabase.initialize(db_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    clock, _market, wf_store, exec_store, ledger, account, terminal, execution, ctrl = _build_offline_stack(
        db, account_id="acct-A", bind_account=False
    )
    hooks = _dispatch_hooks(execution)
    unit = ledger.create_unit(UnitConfig("实盘单元", 2))
    ledger.set_fee_rule(FEE)
    _allocate(account, unit.unit_id, cash=20000)
    _seed_authorized_run(db, wf_store, workflow_id="wf-1", run_id="run-1")
    intent = Intent(
        "i-1",
        "r-1",
        "n-1",
        0,
        PositionKey(unit.unit_id, STOCK_A),
        "buy",
        TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
        RULE,
        NOW + timedelta(minutes=3),
    )
    (plan_unbound,) = execution.plan_batch(Batch("batch-unbound", "wf-1", "run-1", (intent,)))

    unbound_order = execution.confirm_plan(plan_unbound.plan_id, hooks=hooks)
    assert (unbound_order.send_state, unbound_order.termination, unbound_order.reconciliation) == (
        "not_sent",
        "not_sent",
        "reconciled",
    )
    assert ctrl.commands == []

    terminal.account_evidence(AccountEvidence("acct-A", clock.now(), D(60000), D(0), (), ()), 0)
    _seed_authorized_run(db, wf_store, workflow_id="wf-2", run_id="run-2")
    intent2 = Intent(
        "i-2",
        "r-2",
        "n-1",
        0,
        PositionKey(unit.unit_id, STOCK_A),
        "buy",
        TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
        RULE,
        NOW + timedelta(minutes=3),
    )
    (plan_bound,) = execution.plan_batch(Batch("batch-bound", "wf-2", "run-2", (intent2,)))
    bound_order = execution.confirm_plan(plan_bound.plan_id, hooks=hooks)
    assert bound_order.external_order_id == "0007"
    assert len(ctrl.commands) == 1

    reopened = replace(WorkbenchDatabase.open(db_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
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
        TerminalSession(OfflineTerminal({"account_id": "acct-B"}, clock, control=other_ctrl), clock),
        origin_store=exec_store,
    )
    with pytest.raises(Rejected, match="不属于本库已核验的账户"):
        other_terminal.account_evidence(AccountEvidence("acct-B", clock.now(), D(60000), D(0), (), ()), 0)
    assert other_ctrl.commands == []


def test_execution_store_fills_evidence_commands_manual_and_resource_rejections() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    store = ExecutionStore()
    try:
        batch = _sample_batch()
        plan_a = _sample_plan("plan-1", batch.batch_id, status="submitted")
        plan_b = _sample_plan("plan-2", batch.batch_id, unit_id="unit-2", status="submitted")
        plan_c = _sample_plan("plan-3", batch.batch_id, unit_id="unit-3", status="submitted")
        order_a = _sample_order(
            "order-1",
            plan_a.plan_id,
            external_order_id="EXT-1",
            send_state="terminal_received",
            reconciliation="reconciled",
        )
        order_b = _sample_order(
            "order-2",
            plan_b.plan_id,
            external_order_id="EXT-2",
            send_state="terminal_received",
            reconciliation="tracking",
        )
        order_c = _sample_order(
            "order-3",
            plan_c.plan_id,
            external_order_id="EXT-3",
            send_state="terminal_received",
            reconciliation="reconciled",
        )
        day1 = date(2026, 11, 20)
        day2 = date(2026, 11, 21)

        with uow.write() as tx:
            store.save_batch(tx, batch)
            for plan in (plan_a, plan_b, plan_c):
                store.save_plan(tx, plan)
            for order in (order_a, order_b, order_c):
                store.save_order(tx, order)
            store.insert_origin(tx, order_a.order_id, day1)
            store.insert_origin(tx, order_b.order_id, day1)
            store.insert_origin(tx, order_c.order_id, day2)
            store.bind_origin_external_id(tx, order_a.order_id, "EXT-1")
            store.bind_origin_external_id(tx, order_b.order_id, "EXT-2")
            store.bind_origin_external_id(tx, order_c.order_id, "EXT-3")

        published.clear()

        with pytest.raises(Rejected) as conflict_bind, uow.write() as tx:
            store.bind_origin_external_id(tx, order_b.order_id, "EXT-1")
        assert conflict_bind.value.problem.code == "invalid"

        fill_a = BookedFill("local-f1", order_a.order_id, "EXT-1", day1, 100, D(1000), "F001")
        fill_b = BookedFill("local-f2", order_b.order_id, "EXT-2", day1, 100, D(1000), "F002")
        ev_a = TerminalOrderEvidence(
            "ev-1",
            order_a.order_id,
            "EXT-1",
            NOW,
            day1,
            "交割单",
            "filled",
            200,
            None,
            (Fill("F001", order_a.order_id, "EXT-1", day1, 100, D(1000)),),
        )
        ev_b = TerminalOrderEvidence(
            "ev-2", order_b.order_id, "EXT-2", NOW, day1, "终端回报", "accepted", 100, None, ()
        )

        with uow.write() as tx:
            store.save_fill(tx, fill_a)
            store.save_fill(tx, fill_b)
            store.save_evidence(tx, ev_a)
            store.save_evidence(tx, ev_b)
            store.mark_manual_evidence(tx, ev_a.evidence_id)
            store.mark_manual_evidence(tx, ev_a.evidence_id)
            store.record_evidence_command(tx, order_a.order_id, "k-ev-a", ev_a)
            store.record_evidence_command(tx, order_b.order_id, "k-ev-b", ev_b)
            store.record_evidence_command(tx, order_c.order_id, "k-ev-c", replace(ev_a, order_id=order_c.order_id))
            assert store.try_record_query_command(tx, order_b.order_id, "k-q-1") is True
            assert store.try_record_query_command(tx, order_b.order_id, "k-q-1") is False
            assert store.has_cancel_command(tx, order_b.order_id, "k-c-1") is False
            store.record_cancel_command(tx, order_b.order_id, "k-c-1")
            assert store.has_cancel_command(tx, order_b.order_id, "k-c-1") is True

        assert published == [("orders",)]

        with uow.write() as tx:
            store.save_fill(tx, fill_a)
            store.save_evidence(tx, ev_a)
        assert published == [("orders",)]

        with uow.read() as tx:
            assert store.find_fill(tx, fill_a.fill_id) == fill_a
            assert store.find_fill(tx, "missing") is None
            assert store.list_fills(tx, order_id=order_a.order_id) == (fill_a,)
            assert store.list_fills(tx) == (fill_a, fill_b)
            assert store.find_evidence(tx, ev_a.evidence_id) == ev_a
            assert store.find_evidence(tx, "missing") is None
            assert store.list_evidence(tx, order_id=order_a.order_id) == (ev_a,)
            assert store.list_evidence(tx) == (ev_a, ev_b)
            assert store.is_manual_evidence(tx, ev_a.evidence_id) is True
            assert store.is_manual_evidence(tx, ev_b.evidence_id) is False
            assert store.find_evidence_command(tx, order_a.order_id, "k-ev-a") == ev_a
            assert store.find_evidence_command(tx, order_a.order_id, "missing") is None
            assert len(store.list_orders(tx, limit=2)) == 2
            with pytest.raises(TransactionError):
                store.save_fill(cast(WriteTx, tx), fill_a)

        with uow.write() as tx:
            store.delete_query_command(tx, order_b.order_id, "k-q-1")
            assert store.try_record_query_command(tx, order_b.order_id, "k-q-1") is True
            store.prune_commands(tx, day2, exclude_order_id=order_a.order_id)
            assert store.find_evidence_command(tx, order_a.order_id, "k-ev-a") == ev_a
            store.prune_commands(tx, day2)
            assert store.find_evidence_command(tx, order_a.order_id, "k-ev-a") is None
            assert store.find_evidence_command(tx, order_b.order_id, "k-ev-b") == ev_b
            assert store.find_evidence_command(tx, order_c.order_id, "k-ev-c") is not None

        with uow.write() as tx:
            assert store.has_pending_resource_rejection(tx) is False
            assert store.record_resource_rejection(tx, order_a.order_id) is True
            assert store.record_resource_rejection(tx, order_a.order_id) is False
            assert store.has_pending_resource_rejection(tx) is True
            assert store.list_pending_resource_rejections(tx) == (PendingResourceRejection(order_a.order_id, plan_a),)
            assert store.claim_resource_rejection(tx, order_a.order_id) is True
            assert store.claim_resource_rejection(tx, order_a.order_id) is False
            assert store.has_pending_resource_rejection(tx) is False
            store.reset_checking_resource_rejections(tx)
            assert store.has_pending_resource_rejection(tx) is True
            assert store.claim_resource_rejection(tx, order_a.order_id) is True
            store.update_resource_rejection_state(tx, order_a.order_id, "checked")
            assert store.has_pending_resource_rejection(tx) is False

        published.clear()
        ev_c = TerminalOrderEvidence(
            "ev-sp", order_c.order_id, "EXT-3", NOW, day2, "保存点回滚", "unknown", None, None, ()
        )
        with uow.write() as tx:
            with pytest.raises(RuntimeError), tx.savepoint("rollback_ev"):
                store.save_evidence(tx, ev_c)
                assert store.record_resource_rejection(tx, order_c.order_id) is True
                raise RuntimeError("回滚证据保存点")
            assert store.find_evidence(tx, "ev-sp") is None
            assert store.has_pending_resource_rejection(tx) is False
        assert published == []
    finally:
        uow.close()


def test_evidence_atomic_fill_rollback_dedup_late_fills_non_finality_and_notifications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    try:
        clock, _market, wf_store, exec_store, ledger, account, _terminal, execution, _ctrl = _build_offline_stack(uow)
        hooks = _dispatch_hooks(execution)
        unit = ledger.create_unit(UnitConfig("主单元", 2))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=10000)
        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-1")
        intent = Intent(
            "i-1",
            "r-1",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent,)))
        order = execution.confirm_plan(plan.plan_id, hooks=hooks)
        assert order.external_order_id == "0007"
        day = clock.now().date()
        fill_at = clock.now() - timedelta(seconds=4)
        fill_a = Fill("F001", order.order_id, "0007", day, 100, D(995), occurred_at=fill_at)
        fill_b = Fill("F002", order.order_id, "0007", day, 200, D(1998))

        with uow.read() as tx:
            rev_before = resource_revision(tx)
            unit_before = ledger.get_unit(tx, unit.unit_id)
        published.clear()
        orig_apply = ledger.apply_fill

        def fail_mid_fill(*args: object) -> None:
            orig_apply(*cast(tuple, args))
            raise RuntimeError("模拟记账中途故障")

        ev_partial = TerminalOrderEvidence(
            "ev-partial",
            order.order_id,
            "0007",
            clock.now(),
            day,
            "部分成交加撤余",
            "remainder_cancelled",
            300,
            plan.shares - 300,
            (fill_a,),
        )
        with monkeypatch.context() as patch:
            patch.setattr(ledger, "apply_fill", fail_mid_fill)
            with pytest.raises(RuntimeError, match="模拟记账中途故障"):
                execution.reconcile_order(order.order_id, ev_partial)

        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == rev_before
            assert ledger.get_unit(tx, unit.unit_id) == unit_before
            assert ledger.positions(tx, ()) == ()
            assert execution.get_order_in_tx(tx, order.order_id).filled_shares == 0
            assert execution.list_order_fills_in_tx(tx, order.order_id) == ()
            assert exec_store.find_evidence(tx, "ev-partial") is None

        needs_ev = execution.reconcile_order(order.order_id, ev_partial)
        assert needs_ev.reconciliation == "needs_evidence"
        assert needs_ev.filled_shares == 100
        assert published[-1] == ("orders", "account")
        with uow.read() as tx:
            assert ledger.reservations(tx, ())[0].status == "active"
            assert resource_revision(tx) == rev_before + 2

        clock.at = plan.deadline + timedelta(hours=6)
        with uow.read() as tx:
            assert ledger.reservations(tx, ())[0].status == "active"

        clock.at = NOW + timedelta(seconds=10)
        ev_complete = replace(ev_partial, evidence_id="ev-complete", observed_at=clock.now(), fills=(fill_b, fill_a))
        published.clear()
        done = execution.reconcile_order(order.order_id, ev_complete)
        assert (done.reconciliation, done.termination, done.filled_shares, done.calculated_fee) == (
            "reconciled",
            "remainder_cancelled",
            300,
            D("5.00"),
        )
        assert published == [("orders", "account")]
        with uow.read() as tx:
            assert ledger.reservations(tx, ())[0].status == "released"
            assert len(execution.list_order_fills_in_tx(tx, order.order_id)) == 2
            assert len(execution.list_order_evidence_in_tx(tx, order.order_id)) >= 2
            assert ledger.get_unit(tx, unit.unit_id).reserved_cash == D(0)
            records = exec_store.list_fill_records(tx, order_id=order.order_id)
            assert next(record for record in records if record.fill.broker_fill_id == "F001").filled_at == fill_at
            assert ledger.get_unit(tx, unit.unit_id).cash == D(10000) - D(995) - D(1998) - D(5)
    finally:
        uow.close()


def test_observe_collection_savepoint_rollback_and_callback_free_rejection_demand() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    try:
        clock, _market, wf_store, _exec_store, ledger, account, _terminal, execution, _ctrl = _build_offline_stack(uow)
        hooks = _dispatch_hooks(execution)
        unit = ledger.create_unit(UnitConfig("主单元", 2))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=20000)

        assert not hasattr(execution, "block_rejected_resource")
        assert not hasattr(execution, "check_resources")

        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-1")
        intent = Intent(
            "i-1",
            "r-1",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent,)))
        order = execution.confirm_plan(plan.plan_id, hooks=hooks)
        day = clock.now().date()

        with uow.read() as tx:
            rev_before = resource_revision(tx)
        published.clear()
        rejected_ev = TerminalOrderEvidence(
            "ev-rej",
            order.order_id,
            "0007",
            clock.now(),
            day,
            "券商可用资金不足拒单",
            "rejected",
            0,
            None,
            (),
            resource_rejected=True,
        )
        obs = execution.observe_collection(order.order_id, rejected_ev, rev_before)
        assert isinstance(obs, CollectionObservation)
        assert obs.conflict is False
        assert obs.order.termination == "rejected" and obs.order.reconciliation == "reconciled"
        assert obs.resource_revision > rev_before
        assert obs.rejection_demand == ResourceRejectionDemand(order.order_id, replace(plan, status="submitted"))
        assert execution.has_pending_work() is True
        with uow.read() as tx:
            assert len(execution.pending_resource_rejections_in_tx(tx)) == 1
        assert published == [("orders", "account")]

        published.clear()
        rev_reconciled = obs.resource_revision
        contradiction = TerminalOrderEvidence(
            "ev-conflict",
            order.order_id,
            "0007",
            clock.now() + timedelta(seconds=1),
            day,
            "矛盾成交",
            "accepted",
            100,
            None,
            (Fill("LATE", order.order_id, "0007", day, 100, D(1000)),),
        )
        conflict_obs = execution.observe_collection(order.order_id, contradiction, rev_reconciled)
        assert conflict_obs == CollectionObservation(obs.order, True, rev_reconciled, None)
        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == rev_reconciled
            assert execution.list_order_fills_in_tx(tx, order.order_id) == ()
            assert all(
                ev.evidence_id != "ev-conflict" for ev in execution.list_order_evidence_in_tx(tx, order.order_id)
            )
            assert ledger.positions(tx, ()) == ()
    finally:
        uow.close()


def test_cancel_order_runs_terminal_outside_tx_and_preserves_remainder_on_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow = MemoryUnitOfWork()
    try:
        _clock, _market, wf_store, _exec_store, ledger, account, terminal, execution, ctrl = _build_offline_stack(uow)
        hooks = _dispatch_hooks(execution)
        unit = ledger.create_unit(UnitConfig("主单元", 2))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=20000)
        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-1")
        intent = Intent(
            "i-1",
            "r-1",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        (plan,) = execution.plan_batch(Batch("batch-1", "wf-1", "run-1", (intent,)))
        order = execution.confirm_plan(plan.plan_id, hooks=hooks)

        cancel_calls = 0

        def cancel_outside_tx(
            _order: Order, _deadline: datetime, *, hooks: TerminalDispatchHooks | None = None
        ) -> TerminalOrderEvidence:
            del hooks
            nonlocal cancel_calls
            cancel_calls += 1
            with uow.read() as inner_tx:
                assert execution.get_order_in_tx(inner_tx, _order.order_id).cancel_state == "requested"
            raise TimeoutError("撤单回报超时")

        monkeypatch.setattr(terminal, "cancel", cancel_outside_tx)
        unknown = execution.cancel_order(order.order_id, "cancel-key-1", hooks=hooks)
        assert unknown.cancel_state == "unknown"
        assert unknown.reconciliation != "reconciled"
        assert cancel_calls == 1
        assert execution.cancel_order(order.order_id, "cancel-key-1", hooks=hooks) == unknown
        assert execution.cancel_order(order.order_id, "cancel-key-2", hooks=hooks) == unknown
        assert cancel_calls == 1
        with uow.read() as tx:
            assert ledger.reservations(tx, ())[0].status == "active"
            assert len(ctrl.commands) == 1
    finally:
        uow.close()


def test_execution_read_tx_pending_overview_queries_and_collection_handles_rejection_unlocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow = MemoryUnitOfWork()
    try:
        _clock, _market, wf_store, _exec_store, ledger, account, _terminal, execution, ctrl = _build_offline_stack(uow)
        hooks = _dispatch_hooks(execution)
        unit = ledger.create_unit(UnitConfig("主单元", 5))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=50000)

        _seed_authorized_run(uow, wf_store, workflow_id="wf-1", run_id="run-1")
        i_pend = Intent(
            "i-p",
            "r-1",
            "n-1",
            0,
            PositionKey(unit.unit_id, STOCK_A),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            RULE,
            NOW + timedelta(minutes=3),
        )
        i_auto = Intent(
            "i-a",
            "r-1",
            "n-2",
            1,
            PositionKey(unit.unit_id, STOCK_B),
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
            TradeRule(1, Pricing("counterparty", 1), "auto"),
            NOW + timedelta(minutes=2),
        )
        p_pend, p_auto = execution.plan_batch(Batch("b-1", "wf-1", "run-1", (i_pend, i_auto)))
        _seed_authorized_run(uow, wf_store, workflow_id="wf-2", run_id="run-2")
        (p_inv,) = execution.plan_batch(
            Batch(
                "b-2",
                "wf-2",
                "run-2",
                (
                    Intent(
                        "i-inv",
                        "r-2",
                        "n-1",
                        0,
                        PositionKey(unit.unit_id, Security("SH", "600003")),
                        "buy",
                        TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
                        RULE,
                        NOW + timedelta(minutes=3),
                    ),
                ),
            )
        )
        p_inv = execution.cancel_plan(p_inv.plan_id)

        _seed_authorized_run(uow, wf_store, workflow_id="wf-3", run_id="run-3")
        (p_ord,) = execution.plan_batch(
            Batch(
                "b-3",
                "wf-3",
                "run-3",
                (
                    Intent(
                        "i-ord",
                        "r-3",
                        "n-1",
                        0,
                        PositionKey(unit.unit_id, Security("SH", "600004")),
                        "buy",
                        TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
                        RULE,
                        NOW + timedelta(minutes=3),
                    ),
                ),
            )
        )

        def unknown_send(request: OrderRequest, gate: SendGate) -> SendEvidence:
            del request, gate
            return SendEvidence("unknown", None, "未知")

        with monkeypatch.context() as patch:
            patch.setattr(ctrl, "send", unknown_send)
            ord_needs = execution.confirm_plan(p_ord.plan_id, hooks=hooks)

        with uow.read() as tx:
            assert execution.pending_plans_in_tx(tx, limit=10) == (p_pend,)
            assert execution.authorized_plans_in_tx(tx, limit=10) == (p_auto,)
            assert execution.recent_invalid_plans_in_tx(tx, limit=10) == (p_inv,)
            assert execution.evidence_orders_in_tx(tx, limit=10) == (ord_needs,)
            assert execution.unknown_orders_in_tx(tx, limit=10) == ()
            assert execution.list_order_fills_in_tx(tx, ord_needs.order_id) == ()
            assert len(execution.list_order_evidence_in_tx(tx, ord_needs.order_id)) == 1
            with pytest.raises(Rejected) as not_found:
                execution.list_order_fills_in_tx(tx, "missing-order")
            assert not_found.value.problem.code == "not_found"
    finally:
        uow.close()


def test_collection_handles_resource_rejection_demand_after_releasing_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow = MemoryUnitOfWork()
    try:
        clock, _market, wf_store, _exec_store, ledger, account, terminal, execution, _ctrl = _build_offline_stack(uow)
        hooks = _dispatch_hooks(execution)
        unit = ledger.create_unit(UnitConfig("主单元", 5))
        ledger.set_fee_rule(FEE)
        _allocate(account, unit.unit_id, cash=50000)

        collection = AccountCollection(execution, ledger, terminal, account)
        lock_free_during_reconcile: list[bool] = []
        orig_reconcile = collection._reconcile

        def spy_reconcile(
            *,
            reconnect: bool = False,
            automatic_at: datetime | None = None,
            deadline: datetime | None = None,
        ) -> AccountReconciliation | None:
            lock_free_during_reconcile.append(not collection._lock.locked())
            return orig_reconcile(reconnect=reconnect, automatic_at=automatic_at, deadline=deadline)

        monkeypatch.setattr(collection, "_reconcile", spy_reconcile)
        assert collection.reconcile().complete
        lock_free_during_reconcile.clear()

        _seed_authorized_run(uow, wf_store, workflow_id="wf-4", run_id="run-4")
        (p_rej,) = execution.plan_batch(
            Batch(
                "b-4",
                "wf-4",
                "run-4",
                (
                    Intent(
                        "i-rej",
                        "r-4",
                        "n-1",
                        0,
                        PositionKey(unit.unit_id, Security("SH", "600005")),
                        "buy",
                        TradeSizing("fixed_shares", ConstantValue(float(500), "shares")),
                        RULE,
                        NOW + timedelta(minutes=3),
                    ),
                ),
            )
        )
        ord_rej = execution.confirm_plan(p_rej.plan_id, hooks=hooks)
        assert ord_rej.external_order_id is not None
        day = clock.now().date()
        rejected_ev = TerminalOrderEvidence(
            "ev-col-rej",
            ord_rej.order_id,
            ord_rej.external_order_id,
            clock.now() + timedelta(seconds=5),
            day,
            "资金不足废单",
            "rejected",
            0,
            None,
            (),
            resource_rejected=True,
        )
        orig_order_ev = terminal.order_evidence_from_activity

        def fake_order_evidence(order: Order, activity: CapturedActivity) -> TerminalOrderEvidence:
            if order.order_id == ord_rej.order_id:
                return rejected_ev
            return orig_order_ev(order, activity)

        monkeypatch.setattr(terminal, "order_evidence_from_activity", fake_order_evidence)
        clock.at += timedelta(seconds=5)
        collection.collect()
        assert lock_free_during_reconcile == [True]
        assert execution.get_order(ord_rej.order_id).termination == "rejected"
        assert execution.has_pending_work() is False
        with uow.read() as tx:
            assert execution.pending_resource_rejections_in_tx(tx) == ()
    finally:
        uow.close()
