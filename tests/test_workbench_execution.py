"""
通过新库、可控时钟和外部合同替身验证同批计划与原单；不连接真实账户。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from sqlite3 import Connection
from threading import Event
from typing import Literal

import pytest

from contracts.common import PositionKey, Problem, Rejected, Security, Side
from contracts.data import BookLevel, MarketData, Quote, SecurityFacts, Stamp
from contracts.execution import Batch, Fill, Intent, Order, OrderEvidence, Plan
from contracts.ledger import AccountSnapshot, FeeRule, Ledger, Position, Reservation, Unit, UnitConfig
from contracts.workflows import Pricing, TradeRule
from execution_rules import WorkbenchExecution, initialize_schema
from storage.workbench import WorkbenchDatabase


class Clock:
    at = datetime(2026, 11, 20, 10, 0, tzinfo=timezone(timedelta(hours=8)))

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.at.timestamp()


class Market(MarketData):
    def __init__(self, clock: Clock):
        self.clock = clock

    def history(self, *args, **kwargs):
        raise AssertionError("规划不应读取历史行情")

    def held_days(self, bought: date, as_of: date) -> int:
        raise AssertionError("持有日数由账本负责")

    def stamp(self, kind: str) -> Stamp:
        return Stamp(kind, self.clock.at, None, self.clock.at.date(), "行情替身")

    def trading_day(self, day: date) -> Literal["open"]:
        return "open"

    def quote(self, security: Security, deadline: datetime) -> Quote:
        levels = tuple(BookLevel(i, D(9 + i), D(200)) for i in range(1, 6))
        return Quote(
            security, self.stamp("报价"), D(10), None, D(10), None, D(15), D(8), levels, levels, self.stamp("盘口")
        )

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        return SecurityFacts(security, self.stamp("状态"), "股票", True, False, False)


class Books(Ledger):
    config = UnitConfig("甲", 3, "equal_batch")
    holdings: tuple[Position, ...] = ()
    cash = D(60000)
    fail_fill = False

    def units(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        return (Unit("u", self.config, False, self.cash, D(0), len(self.holdings), ()),)

    def positions(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Position, ...]:
        return self.holdings

    def context(self, *args, **kwargs):
        raise AssertionError("规划不应计算公式上下文")

    def reservations(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]:
        return ()

    def fee_rule(self, tx: Connection) -> FeeRule:
        return FeeRule(D(".001"), D(5), D(0), D(0))

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: D) -> D:
        return max(D(5), (amount * D(".001")).quantize(D(".01"))) if amount else D(0)

    def available_cash(self, tx: Connection, account: AccountSnapshot) -> D:
        if account.available_cash is None:
            raise Rejected(Problem("read_failed", "现金证据不可用"))
        return account.available_cash

    def available_shares(self, tx: Connection, account: AccountSnapshot, security: Security) -> int:
        return next((h.sellable_shares for h in account.holdings if h.security == security), 0)

    def reserve(self, tx: Connection, order_id: str, plan: Plan, account: AccountSnapshot) -> Reservation:
        if plan.side == "buy" and account.available_cash is None:
            raise Rejected(Problem("read_failed", "现金证据不可用"))
        if plan.side == "buy" and plan.limit_price * plan.shares + plan.estimated_fee > min(
            self.cash, self.available_cash(tx, account)
        ):
            raise Rejected(Problem("insufficient_assets", "账本替身拒绝资金不足的预占"))
        tx.execute("INSERT INTO ledger_events VALUES (?,?)", (order_id, "预占"))
        return Reservation(order_id, order_id, plan.position, plan.limit_price * plan.shares, 0, "active")

    def apply_fill(self, tx: Connection, plan: Plan, fill: Fill, previous_amount: D) -> None:
        tx.execute("INSERT INTO ledger_events VALUES (?,?)", (fill.fill_id, "成交"))
        if self.fail_fill:
            raise RuntimeError("模拟记账中断")

    def release_remainder(self, tx: Connection, order_id: str) -> None:
        tx.execute("INSERT INTO ledger_events VALUES (?,?)", (order_id, "释放"))


class Gate:
    authorized = True

    def require_submission(self, tx: Connection, workflow_id: str, run_id: str, now: datetime) -> None:
        if not self.authorized:
            raise Rejected(Problem("unauthorized", "本轮未获授权"))


class Terminal:
    def __init__(self, clock: Clock):
        self.clock = clock
        self.sent: list[str] = []
        self.snapshot = AccountSnapshot("账户", clock.now(), D(60000), (), D(0))

    def account(self, deadline: datetime) -> AccountSnapshot:
        return replace(self.snapshot, received_at=self.clock.at)

    def send(self, order_id: str, plan: Plan, deadline: datetime) -> OrderEvidence:
        self.sent.append(order_id)
        raise TimeoutError

    def query(self, order: Order, deadline: datetime) -> OrderEvidence:
        raise TimeoutError

    def cancel(self, order: Order, deadline: datetime) -> OrderEvidence:
        raise TimeoutError


class Scene:
    def __init__(self, directory: Path):
        self.db = WorkbenchDatabase.initialize(directory)
        with self.db.write() as tx:
            initialize_schema(tx)
            tx.execute("CREATE TABLE ledger_events(id TEXT, kind TEXT, PRIMARY KEY(id,kind))")
        self.clock, self.books, self.gate = Clock(), Books(), Gate()
        self.terminal, self.market = Terminal(self.clock), Market(self.clock)
        self.execution = WorkbenchExecution(self.db, self.gate, self.books, self.market, self.terminal, self.clock)

    def intent(self, code: str, node: str, priority: int, rule: TradeRule | None = None, side: Side = "buy") -> Intent:
        return Intent(
            node + code,
            "r" + node,
            node,
            0,
            PositionKey("u", Security("SH", code)),
            side,
            rule or TradeRule(priority, Pricing("ask", 1)),
            self.clock.at + timedelta(minutes=3),
        )


@pytest.fixture
def scene(tmp_path: Path) -> Scene:
    return Scene(tmp_path / "db")


@pytest.mark.parametrize(("allocation", "shares"), [("equal_batch", 2900), ("remaining_slots", 1900)])
def test_batch_selects_main_manual_and_allocates_including_fees(scene, allocation, shares):
    scene.books.config = replace(scene.books.config, allocation=allocation)
    first = scene.intent("600001", "main", 1)
    lower = scene.intent("600001", "other", 2, TradeRule(2, Pricing("fixed", price=D(9)), "auto"))
    second = scene.intent("600002", "next", 1)
    batch = Batch("batch", "graph", "run", (lower, second, first))
    a, b = scene.execution.plan_batch(batch)
    assert (a.main_node_id, a.intent_ids, a.limit_price, a.status) == (
        "main",
        (first.intent_id, lower.intent_id),
        D(10),
        "pending",
    )
    assert a.shares == b.shares == shares
    assert scene.execution.plan_batch(batch) == (a, b)
    assert scene.terminal.sent == []


def test_confirm_persists_possible_send_and_never_replays_after_restart(scene):
    (p,) = scene.execution.plan_batch(Batch("batch", "graph", "run", (scene.intent("600001", "main", 1),)))
    order = scene.execution.confirm_plan(p.plan_id)
    assert (order.send_state, order.reconciliation) == ("possibly_sent", "needs_evidence")
    reopened = WorkbenchExecution(
        WorkbenchDatabase.open(scene.db.directory), scene.gate, scene.books, scene.market, scene.terminal, scene.clock
    )
    reopened.recover()
    assert reopened.confirm_plan(p.plan_id).order_id == order.order_id
    assert scene.terminal.sent == [order.order_id]


def test_cancel_wins_race_before_confirmation_write(scene):
    """取消先提交后，已经完成外部读取的确认必须失效且不得生成原单或发送。"""
    (plan,) = scene.execution.plan_batch(Batch("batch", "graph", "run", (scene.intent("600001", "main", 1),)))
    read, release = Event(), Event()
    account = scene.terminal.account

    def paused_account(deadline):
        snapshot = account(deadline)
        read.set()
        assert release.wait(2)
        return snapshot

    scene.terminal.account = paused_account
    with ThreadPoolExecutor(max_workers=1) as workers:
        confirmation = workers.submit(scene.execution.confirm_plan, plan.plan_id)
        assert read.wait(2)
        result = scene.execution.cancel_plan(plan.plan_id, "cancel-wins")
        release.set()
        with pytest.raises(Rejected):
            confirmation.result(2)

    saved = scene.execution.get_plan(plan.plan_id)
    assert (result.outcome, result.order_id, result.reason) == ("cancelled", None, "用户已取消计划")
    assert (saved.status, saved.reason) == ("invalid", "用户已取消计划")
    with scene.db.read() as tx:
        assert tx.execute("SELECT * FROM ex_order").fetchall() == []
    assert scene.terminal.sent == []


def test_send_wins_race_and_cancel_points_to_the_existing_order(scene):
    """原单事务先提交后，取消只能返回可能已发送并保留原单、预占和唯一发送身份。"""
    (plan,) = scene.execution.plan_batch(Batch("batch", "graph", "run", (scene.intent("600001", "main", 1),)))
    entered, release = Event(), Event()
    send = scene.terminal.send

    staged: dict[str, str] = {}

    def paused_send(order_id, saved_plan, deadline):
        staged["order_id"] = order_id
        entered.set()
        assert release.wait(2)
        return send(order_id, saved_plan, deadline)

    scene.terminal.send = paused_send
    with ThreadPoolExecutor(max_workers=1) as workers:
        confirmation = workers.submit(scene.execution.confirm_plan, plan.plan_id)
        assert entered.wait(2)
        order = scene.execution.get_order(staged["order_id"])
        result = scene.execution.cancel_plan(plan.plan_id, "send-wins")
        same = scene.execution.cancel_plan(plan.plan_id, "send-wins")
        different = scene.execution.cancel_plan(plan.plan_id, "send-wins-again")
        release.set()
        confirmation.result(2)

    saved = scene.execution.get_plan(plan.plan_id)
    assert (result.outcome, result.order_id) == ("possibly_sent", order.order_id)
    assert same == result
    assert (different.outcome, different.order_id) == ("possibly_sent", order.order_id)
    assert (saved.status, saved.reason) == ("submitted", None)
    assert scene.execution.get_order(order.order_id) == order
    with scene.db.read() as tx:
        assert tx.execute("SELECT id FROM ledger_events WHERE kind='预占'").fetchall() == [(order.order_id,)]
    assert scene.terminal.sent == [order.order_id]


def test_cancel_expired_plan_preserves_reason_and_never_revives_it(scene):
    (plan,) = scene.execution.plan_batch(Batch("batch", "graph", "run", (scene.intent("600001", "main", 1),)))
    scene.clock.at = plan.deadline

    result = scene.execution.cancel_plan(plan.plan_id, "cancel-expired")

    assert (result.outcome, result.order_id, result.reason) == ("already_cancelled", None, "固定计划已过期")
    saved = scene.execution.get_plan(plan.plan_id)
    assert (saved.status, saved.reason) == ("invalid", "固定计划已过期")
    assert scene.execution.cancel_plan(plan.plan_id, "cancel-expired") == result
    assert scene.terminal.sent == []


@pytest.mark.parametrize("change", ["cash", "authorization", "time", "unit"])
def test_confirmation_invalidates_without_adjusting_plan(scene, change):
    (p,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    if change == "cash":
        scene.terminal.snapshot = replace(scene.terminal.snapshot, available_cash=D(1))
    elif change == "authorization":
        scene.gate.authorized = False
    elif change == "time":
        scene.clock.at = p.deadline
    else:
        scene.books.cash = D(1)
    with pytest.raises(Rejected):
        scene.execution.confirm_plan(p.plan_id)
    assert scene.execution.get_plan(p.plan_id).status == "invalid"
    assert not scene.terminal.sent


def test_atomic_late_fills_after_cancel_total_and_replay(scene):
    (p,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    o = scene.execution.confirm_plan(p.plan_id)
    now = scene.clock.at
    a = Fill("a", o.order_id, "007", now.date(), 100, D(990))
    b = replace(a, fill_id="b", amount=D(1000))
    cancelled = OrderEvidence(
        "e1", o.order_id, "007", now, now.date(), "柜台成交和撤余凭证", "remainder_cancelled", 200, p.shares - 200, (a,)
    )
    scene.books.fail_fill = True
    with pytest.raises(RuntimeError):
        scene.execution.reconcile_order(o.order_id, cancelled)
    assert scene.execution.get_order(o.order_id).filled_shares == 0
    scene.books.fail_fill = False
    partial = scene.execution.reconcile_order(o.order_id, cancelled)
    assert (partial.filled_shares, partial.reconciliation) == (100, "needs_evidence")
    later = replace(cancelled, evidence_id="e2", fact="accepted", cancelled_shares=None, fills=(a, b))
    final = scene.execution.reconcile_order(o.order_id, later)
    assert (
        final.termination,
        final.cancel_state,
        final.reconciliation,
        final.filled_shares,
        final.filled_amount,
        final.calculated_fee,
    ) == ("remainder_cancelled", "confirmed", "reconciled", 200, D(1990), D(5))
    assert scene.execution.reconcile_order(o.order_id, later) == final
    with pytest.raises(Rejected):
        scene.execution.reconcile_order(
            o.order_id, replace(later, evidence_id="wrong", fills=(replace(a, amount=D(100)),))
        )
    with scene.db.read() as tx:
        assert tx.execute("SELECT kind FROM ledger_events ORDER BY rowid").fetchall() == [
            ("预占",),
            ("成交",),
            ("成交",),
            ("释放",),
        ]
