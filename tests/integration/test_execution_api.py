from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import Literal, NoReturn

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradedag_sdk import BookLevel, LimitEvents, Problem, Quote, Rejected, Security, SecurityFacts, Stamp

from tests.support.memory_uow import MemoryUnitOfWork
from tradedag.formula.models import ConstantValue
from tradedag.http.routes.execution import router
from tradedag.kernel.tx import ReadTx, UnitOfWork, WriteTx
from tradedag.kernel.types import PositionKey, Side
from tradedag.market.models import DragonBoard, MarketData
from tradedag.platform.db import WorkbenchDatabase, get_workbench_setting, set_workbench_setting
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading.account._sql import resource_revision
from tradedag.trading.execution._sql import ExecutionStore
from tradedag.trading.execution.service import WorkbenchExecution
from tradedag.trading.models import (
    AccountResources,
    AccountSnapshot,
    Batch,
    FeeRule,
    Fill,
    Intent,
    Ledger,
    Order,
    Plan,
    Position,
    ProjectedAccountHolding,
    Reservation,
    TerminalOrderEvidence,
    TradingEnvironment,
    Unit,
    UnitConfig,
)
from tradedag.trading.venues import TerminalDispatchHooks
from tradedag.workflow.models import Pricing, SubmissionPermissions, TradeRule, TradeSizing


class _Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 11, 20, 10, 0, tzinfo=timezone(timedelta(hours=8)))

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.at.timestamp()


class _Market(MarketData):
    def __init__(self, clock: _Clock) -> None:
        self.clock = clock

    def history(self, *args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("规划不应读取历史行情")

    def history_many(self, *args: object, **kwargs: object) -> NoReturn:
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


class _Books(Ledger):
    config = UnitConfig("甲", 3)
    holdings: tuple[Position, ...] = ()
    cash = D(60000)
    fail_fill = False

    def __init__(self, clock: _Clock, *, record_events: bool = True) -> None:
        self._clock = clock
        self.record_events = record_events
        self._event_seq = 0

    def _record_event(self, tx: WriteTx, target_id: str, kind: str) -> None:
        key = f"test_books_event:{target_id}:{kind}"
        if get_workbench_setting(tx, key) is not None:
            raise AssertionError(f"重复写入账本事件：{(target_id, kind)}")
        self._event_seq += 1
        set_workbench_setting(tx, key, str(self._event_seq))

    def units(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        del tx, unit_ids
        return (Unit("u", self.config, False, self.cash, D(0), len(self.holdings), ()),)

    def positions(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Position, ...]:
        del tx, unit_ids
        return self.holdings

    def day_start_positions(
        self, tx: ReadTx, unit_ids: tuple[str, ...], *, as_of: date | None = None
    ) -> dict[PositionKey, int]:
        del tx, unit_ids, as_of
        return {p.position: p.shares for p in self.holdings}

    def context(self, *args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("规划不应计算公式上下文")

    def reservations(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]:
        del tx, unit_ids
        return ()

    def fee_rule(self, tx: ReadTx) -> FeeRule:
        del tx
        return FeeRule(D(".001"), D(5), D(0), D(0), D(".001"), D(5))

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: D, security: Security) -> D:
        del rule, side, security
        return max(D(5), (amount * D(".001")).quantize(D(".01"))) if amount else D(0)

    def reserve(self, tx: WriteTx, order_id: str, plan: Plan, account: AccountResources | None) -> Reservation:
        assert account is not None
        if plan.side == "buy" and account.available_cash is None:
            raise Rejected(Problem("read_failed", "现金证据不可用"))
        if plan.side == "buy" and plan.limit_price * plan.shares + plan.estimated_fee > min(
            self.cash, account.available_cash or D(0)
        ):
            raise Rejected(Problem("insufficient_assets", "账本替身拒绝资金不足的预占"))
        if self.record_events:
            self._record_event(tx, order_id, "预占")
        return Reservation(order_id, order_id, plan.position, plan.limit_price * plan.shares, 0, "active")

    def apply_fill(self, tx: WriteTx, plan: Plan, fill: Fill, previous_shares: int, previous_amount: D) -> None:
        del plan, previous_shares, previous_amount
        if self.record_events:
            self._record_event(tx, fill.fill_id, "成交")
        if self.fail_fill:
            raise RuntimeError("模拟记账中断")

    def check_reserved_submission(
        self, tx: ReadTx, order_id: str, plan: Plan, account: AccountResources
    ) -> AccountResources:
        del tx, order_id, plan
        return account

    def release_remainder(self, tx: WriteTx, order_id: str) -> None:
        if self.record_events:
            self._record_event(tx, order_id, "释放")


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


class _Terminal:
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
        self,
        order_id: str,
        plan: Plan,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
        del plan, deadline, hooks
        self.sent.append(order_id)
        raise TimeoutError

    def query(
        self,
        order: Order,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
        del order, deadline, hooks
        raise TimeoutError

    def cancel(
        self,
        order: Order,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
        del order, deadline, hooks
        raise TimeoutError


class _ExecutionScene:
    def __init__(self, directory: Path | None = None, *, persistent: bool = False) -> None:
        if persistent:
            assert directory is not None
            self.db: UnitOfWork = replace(
                WorkbenchDatabase.initialize(directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF"
            )
        else:
            self.db = MemoryUnitOfWork()
        self.clock = _Clock()
        self.books = _Books(self.clock, record_events=not persistent)
        self.gate = _Gate()
        self.terminal = _Terminal(self.clock, self.db)
        self.market = _Market(self.clock)
        self.execution = WorkbenchExecution(
            self.db,
            self.gate,
            self.books,
            self.market,
            self.terminal,
            self.clock,
            submission_resources=self.submission_resources,
            account_submission_check=lambda tx, plan: None,
        )

    def submission_resources(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> AccountResources:
        del tx, exclude_order_id
        snapshot = self.terminal.snapshot
        return AccountResources(
            None,
            snapshot.available_cash,
            tuple(ProjectedAccountHolding(h.security, h.shares, h.sellable_shares) for h in snapshot.holdings),
            (),
        )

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


def test_every_unplanned_hit_has_a_reason_in_its_batch(tmp_path: Path) -> None:
    scene = _ExecutionScene(tmp_path / "db")
    hits = tuple(scene.intent(f"60000{i}", f"b{i}", i, shares=1000) for i in range(1, 5))
    batch = Batch("limited", "w", "run-1", hits)
    plans = scene.execution.plan_batch(batch)
    assert len(plans) == 3
    scene.clock.at += timedelta(minutes=4)
    scene.execution.plan_batch(Batch("expired", "w", "run-2", (hits[0],)))
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        for bid, intent, reason in (("limited", hits[3], "名额"), ("expired", hits[0], "到期")):
            (skip,) = client.get(f"batches/{bid}/skips").json()["items"]
            assert reason in skip["reason"] and skip["intent_id"] == intent.intent_id
            assert skip["blocking_plan_id"] is None and skip["blocking_order_id"] is None


def test_fixed_plan_routes_and_no_replay(tmp_path: Path) -> None:
    scene = _ExecutionScene(tmp_path / "db")
    scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "main", 1),)))
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        assert client.get("batches", params={"run_id": "other"}).json()["total"] == 0
        page = client.get("plans", params={"unit_id": "u", "status": "pending"}).json()
        p = page["items"][0]
        assert page["total"] == 1 and p["limit_price"] == "10"
        path = f"plans/{p['plan_id']}/confirm"
        result = client.post(path)
        assert result.status_code == 200
        oid = result.json()["order_id"]
        assert client.post(path).json()["order_id"] == oid
        assert client.get("orders", params={"unit_id": "u", "reconciliation": "needs_evidence"}).json()["total"] == 1
        assert client.get(f"orders/{oid}/fills").json()["items"] == []
        now = scene.clock.now()
        scene.execution.reconcile_order(
            oid,
            TerminalOrderEvidence(
                "fill",
                oid,
                "007",
                now,
                now.date(),
                "逐笔凭证",
                "accepted",
                100,
                None,
                (Fill("F1", oid, "007", now.date(), 100, D(1000)),),
            ),
        )
        fills = client.get(f"orders/{oid}/fills").json()
        (booked,) = fills["items"]
        assert fills["total"] == 1 and booked["broker_fill_id"] == "F1"
        assert booked["fill_id"] != booked["broker_fill_id"]
        assert scene.terminal.sent == [oid]


def test_expired_filter_keeps_plan_visible_after_leaving_queue(tmp_path: Path) -> None:
    scene = _ExecutionScene(tmp_path / "db")
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "main", 1),)))
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        assert client.get("plans", params={"expired": True}).json()["total"] == 0
        scene.clock.at = plan.deadline
        expired = client.get("plans", params={"expired": True}).json()
        assert expired["total"] == 1
        (item,) = expired["items"]
        assert (item["plan_id"], item["status"], item["reason"]) == (plan.plan_id, "invalid", "固定计划已过期")
        assert client.get("plans", params={"status": "pending"}).json()["total"] == 0
        assert not scene.terminal.sent


def test_cancel_plan_route_is_idempotent_without_idempotency_key(tmp_path: Path) -> None:
    scene = _ExecutionScene(tmp_path / "db")
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "main", 1),)))
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        first = client.post(f"plans/{plan.plan_id}/cancel")
        second = client.post(f"plans/{plan.plan_id}/cancel")
        assert first.status_code == 200 and second.status_code == 200
        assert first.json()["status"] == "invalid" and second.json() == first.json()


def test_ex_command_prunes_reconciled_prior_day_orders_only(tmp_path: Path) -> None:
    scene = _ExecutionScene(tmp_path / "db")
    p1, p2, p3 = scene.execution.plan_batch(
        Batch(
            "b1",
            "w",
            "r1",
            (
                scene.intent("600001", "m1", 1, shares=1000),
                scene.intent("600002", "m2", 2, shares=1000),
                scene.intent("600003", "m3", 3, shares=1000),
            ),
        )
    )
    o1 = scene.execution.confirm_plan(p1.plan_id)
    o2 = scene.execution.confirm_plan(p2.plan_id)
    o3 = scene.execution.confirm_plan(p3.plan_id)
    now = scene.clock.now()
    a1 = p1.shares * p1.limit_price
    a2 = p2.shares * p2.limit_price
    a3 = p3.shares * p3.limit_price
    scene.execution.reconcile_order(
        o1.order_id,
        TerminalOrderEvidence(
            "ev-o1",
            o1.order_id,
            "ext-1",
            now,
            now.date(),
            "人工补录",
            "filled",
            p1.shares,
            None,
            (Fill("F1", o1.order_id, "ext-1", now.date(), p1.shares, a1),),
            cumulative_amount=a1,
        ),
        key="k-o1",
    )
    scene.execution.reconcile_order(
        o2.order_id,
        TerminalOrderEvidence("ev-o2", o2.order_id, "ext-2", now, now.date(), "人工补录", "accepted", 0, None, ()),
        key="k-o2",
    )
    scene.execution.reconcile_order(
        o3.order_id,
        TerminalOrderEvidence(
            "ev-o3",
            o3.order_id,
            "ext-3",
            now,
            now.date(),
            "人工补录",
            "filled",
            p3.shares,
            None,
            (Fill("F3", o3.order_id, "ext-3", now.date(), p3.shares, a3),),
            cumulative_amount=a3,
        ),
        key="k-o3",
    )

    store = ExecutionStore()
    tracked_commands = (
        (o1.order_id, "k-o1"),
        (o2.order_id, "k-o2"),
        (o2.order_id, "k-o2-done"),
        (o3.order_id, "k-o3"),
    )

    def command_targets() -> set[str]:
        with scene.db.read() as tx:
            return {
                target for target, key in tracked_commands if store.find_evidence_command(tx, target, key) is not None
            }

    scene.execution.recover()
    assert command_targets() == {o1.order_id, o2.order_id, o3.order_id}

    scene.clock.at += timedelta(days=1)
    day2 = scene.clock.now()
    scene.execution.reconcile_order(
        o2.order_id,
        TerminalOrderEvidence(
            "ev-o2-done",
            o2.order_id,
            "ext-2",
            day2,
            now.date(),
            "人工补录",
            "filled",
            p2.shares,
            None,
            (Fill("F2", o2.order_id, "ext-2", now.date(), p2.shares, a2),),
            cumulative_amount=a2,
        ),
        key="k-o2-done",
    )
    assert command_targets() == {o2.order_id}

    scene.execution.recover()
    assert command_targets() == set()


def test_pruning_ex_command_preserves_manual_evidence_protection(tmp_path: Path) -> None:
    scene = _ExecutionScene(tmp_path / "db")
    (plan,) = scene.execution.plan_batch(Batch("b1", "w", "r1", (scene.intent("600001", "m1", 1),)))
    order = scene.execution.confirm_plan(plan.plan_id)
    now = scene.clock.now()
    amount = plan.shares * plan.limit_price
    manual = TerminalOrderEvidence(
        "ev-manual",
        order.order_id,
        "ext-1",
        now,
        now.date(),
        "同源回执",
        "filled",
        plan.shares,
        None,
        (Fill("F1", order.order_id, "ext-1", now.date(), plan.shares, amount),),
        cumulative_amount=amount,
    )
    scene.execution.reconcile_order(order.order_id, manual, key="k-manual")

    scene.clock.at += timedelta(days=1)
    scene.execution.recover()
    store = ExecutionStore()
    with scene.db.read() as tx:
        assert store.find_evidence_command(tx, order.order_id, "k-manual") is None

    later = scene.clock.now()
    auto = replace(manual, evidence_id="ev-auto-later", observed_at=later)
    observed, conflict = scene.execution.observe_terminal(order.order_id, auto)
    assert not conflict and observed.reconciliation == "reconciled"
    with scene.db.read() as tx:
        rows = store.list_evidence(tx, order_id=order.order_id)
    assert rows == (manual, auto)
    assert scene.execution.reconcile_order(order.order_id, manual, key="k-manual").reconciliation == "reconciled"


def test_order_summary_counts_by_reconciliation_and_possibly_sent(tmp_path: Path) -> None:
    scene = _ExecutionScene(tmp_path / "db")
    p1, p2, p3 = scene.execution.plan_batch(
        Batch(
            "b-sum",
            "w",
            "r-sum",
            (
                scene.intent("600001", "m1", 1, shares=1000),
                scene.intent("600002", "m2", 2, shares=1000),
                scene.intent("600003", "m3", 3, shares=1000),
            ),
        )
    )
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        empty = client.get("orders/summary").json()
        assert (
            empty["total"],
            empty["tracking"],
            empty["needs_evidence"],
            empty["reconciled"],
            empty["possibly_sent"],
        ) == (0, 0, 0, 0, 0)

        o1 = scene.execution.confirm_plan(p1.plan_id)
        o2 = scene.execution.confirm_plan(p2.plan_id)
        o3 = scene.execution.confirm_plan(p3.plan_id)
        now = scene.clock.now()
        amount = p1.shares * p1.limit_price
        scene.execution.reconcile_order(
            o1.order_id,
            TerminalOrderEvidence(
                "ev-sum-1",
                o1.order_id,
                "ext-1",
                now,
                now.date(),
                "交割单",
                "filled",
                p1.shares,
                None,
                (Fill("F1", o1.order_id, "ext-1", now.date(), p1.shares, amount),),
                cumulative_amount=amount,
            ),
            key="k-sum-1",
        )
        scene.execution.reconcile_order(
            o2.order_id,
            TerminalOrderEvidence(
                "ev-sum-2", o2.order_id, "ext-2", now, now.date(), "终端回执", "accepted", 0, None, ()
            ),
            key="k-sum-2",
        )
        store = ExecutionStore()
        with scene.db.write() as tx:
            store.save_order(tx, replace(store.get_order(tx, o2.order_id), send_state="possibly_sent"))
        assert o3.reconciliation == "needs_evidence"

        summary = client.get("orders/summary").json()
        assert (
            summary["total"],
            summary["tracking"],
            summary["needs_evidence"],
            summary["reconciled"],
            summary["possibly_sent"],
        ) == (3, 1, 1, 1, 1)
