from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import Literal

import pytest

from contracts.common import PositionKey, Problem, Rejected, Security, Side
from contracts.data import (
    BookLevel,
    DragonBoard,
    LimitEvents,
    MarketBreadth,
    MarketBreadthHistory,
    MarketData,
    Quote,
    SecurityFacts,
    Stamp,
)
from contracts.execution import Batch, Fill, Intent, Order, OrderEvidence, Plan
from contracts.formulas import ConstantValue
from contracts.ledger import (
    AccountResources,
    AccountSnapshot,
    FeeRule,
    Ledger,
    Position,
    ProjectedAccountHolding,
    Reservation,
    TradingEnvironment,
    Unit,
    UnitConfig,
)
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.workflows import Pricing, SubmissionPermissions, TradeRule, TradeSizing
from execution_rules import WorkbenchExecution
from storage.account_state import resource_revision
from storage.database import WorkbenchDatabase
from storage.sources import Publication, SourceStore
from tests.memory_uow import MemoryUnitOfWork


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

    def previous_trading_days(self, as_of: date, count: int) -> tuple[date, ...]:
        return tuple(as_of - timedelta(days=offset) for offset in reversed(range(count)))

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        return tuple(DragonBoard(self.stamp("龙虎榜"), day, None) for day in days)

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        return LimitEvents(self.stamp("事件"), frozenset(days), (), days)

    def supplement_limit_events(
        self, security: Security, events: LimitEvents, as_of: datetime, deadline: datetime
    ) -> LimitEvents:
        return events

    def cached_name(self, security: Security) -> str | None:
        return None

    def quote(self, security: Security, deadline: datetime) -> Quote:
        levels = tuple(BookLevel(i, D(9 + i), D(200)) for i in range(1, 6))
        return Quote(
            security,
            self.stamp("报价"),
            D(10),
            None,
            D(10),
            None,
            D(15),
            D(8),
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
        return SecurityFacts(replace(security, name="股票"), self.stamp("状态"), True, False, False)

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        return {security: self.quote(security, deadline) for security in securities}

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        return {security: self.facts(security, deadline) for security in securities}

    def market_breadth(self, deadline: datetime) -> MarketBreadth:
        return MarketBreadth(
            trading_date=self.clock.at.date(),
            stamp=self.stamp("广度"),
            up_count=None,
            down_count=None,
            flat_count=None,
            up_ratio=None,
            limit_up_count=None,
            limit_down_count=None,
            broken_limit_count=None,
            seal_rate=None,
            highest_board=None,
            total_amount=None,
        )

    def market_breadth_history(
        self, days: tuple[date, ...], as_of: datetime, deadline: datetime
    ) -> MarketBreadthHistory:
        return MarketBreadthHistory(stamp=self.stamp("广度历史"), records=())


class Books(Ledger):
    config = UnitConfig("甲", 3)
    holdings: tuple[Position, ...] = ()
    cash = D(60000)
    fail_fill = False

    def __init__(self, *, record_events: bool = True) -> None:
        self.record_events = record_events
        self._event_store = SourceStore()
        self._event_seq = 0

    def _record_event(self, tx: WriteTx, target_id: str, kind: str) -> None:
        key = ("test_books_event", target_id, kind, "")
        if self._event_store.get_publication(tx, key) is not None:
            raise AssertionError(f"重复写入账本事件：{(target_id, kind)}")
        self._event_seq += 1
        self._event_store.save_publication(
            tx,
            key,
            Publication((), None, Clock.at, plugin_id=str(self._event_seq)),
        )

    def events(self, tx: ReadTx) -> list[str]:
        rows = [
            (int(pub.plugin_id), key[2])
            for key, pub in self._event_store.list_publications(tx)
            if key[0] == "test_books_event"
        ]
        rows.sort(key=lambda item: item[0])
        return [kind for _, kind in rows]

    def units(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        return (Unit("u", self.config, False, self.cash, D(0), len(self.holdings), ()),)

    def positions(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Position, ...]:
        return self.holdings

    def day_start_positions(
        self, tx: ReadTx, unit_ids: tuple[str, ...], *, as_of: date | None = None
    ) -> dict[PositionKey, int]:
        return {p.position: p.shares for p in self.holdings}

    def context(self, *args, **kwargs):
        raise AssertionError("规划不应计算公式上下文")

    def reservations(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]:
        return ()

    def fee_rule(self, tx: ReadTx) -> FeeRule:
        return FeeRule(D(".001"), D(5), D(0), D(0))

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: D) -> D:
        return max(D(5), (amount * D(".001")).quantize(D(".01"))) if amount else D(0)

    def reserve(
        self,
        tx: WriteTx,
        order_id: str,
        plan: Plan,
        account: AccountResources | None,
        *,
        valuation_prices: Mapping[Security, D] | None = None,
    ) -> Reservation:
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
        if self.record_events:
            self._record_event(tx, fill.fill_id, "成交")
        if self.fail_fill:
            raise RuntimeError("模拟记账中断")

    def check_reserved_submission(
        self,
        tx: ReadTx,
        order_id: str,
        plan: Plan,
        account: AccountResources,
        *,
        valuation_prices: Mapping[Security, D] | None = None,
    ) -> AccountResources:
        return account

    def release_remainder(self, tx: WriteTx, order_id: str) -> None:
        if self.record_events:
            self._record_event(tx, order_id, "释放")


class Gate:
    authorized = True

    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions:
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
        if not self.authorized:
            raise Rejected(Problem("unauthorized", "本轮未获授权"))


class Terminal:
    def __init__(self, clock: Clock, db: UnitOfWork) -> None:
        self.clock = clock
        self.db = db
        self.sent: list[str] = []
        self.snapshot = AccountSnapshot("账户", clock.now(), D(60000), (), D(0), 0)

    def account(self, deadline: datetime) -> AccountSnapshot:
        with self.db.read() as tx:
            revision = resource_revision(tx)
        return replace(
            self.snapshot,
            received_at=self.clock.at,
            resource_revision=revision,
            account_snapshot_id=f"{self.snapshot.account_snapshot_id}:revision={revision}",
        )

    def send(self, order_id: str, plan: Plan, deadline: datetime) -> OrderEvidence:
        self.sent.append(order_id)
        raise TimeoutError

    def query(self, order: Order, deadline: datetime) -> OrderEvidence:
        raise TimeoutError

    def cancel(self, order: Order, deadline: datetime) -> OrderEvidence:
        raise TimeoutError


class Scene:
    def __init__(self, directory: Path | None = None, *, persistent: bool = False):
        if persistent:
            assert directory is not None
            self.db: UnitOfWork = replace(WorkbenchDatabase.initialize(directory), synchronous="OFF")
        else:
            self.db = MemoryUnitOfWork()
        self.clock, self.books, self.gate = Clock(), Books(record_events=not persistent), Gate()
        self.terminal, self.market = Terminal(self.clock, self.db), Market(self.clock)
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
            rule or TradeRule(priority, Pricing("ask", 1)),
            self.clock.at + timedelta(minutes=3),
        )


@pytest.fixture
def scene() -> Scene:
    return Scene()


def test_batch_selects_higher_priority_and_allocates_including_fees(scene):
    first = scene.intent("600001", "main", 1, shares=2900)
    lower = scene.intent("600001", "other", 2, TradeRule(2, Pricing("fixed", price=D(9)), "auto"), shares=2900)
    second = scene.intent("600002", "next", 1, shares=2900)
    batch = Batch("batch", "graph", "run", (lower, second, first))
    a, b = scene.execution.plan_batch(batch)
    assert a.position.security.name == b.position.security.name == "股票"
    with scene.db.read() as tx:
        saved = scene.execution.get_batch_in_tx(tx, batch.batch_id)
        (skip,) = scene.execution.batch_skips_in_tx(tx, batch.batch_id)
    assert all(intent.position.security.name == "股票" for intent in saved.intents)
    assert (a.main_node_id, a.intent_ids, a.limit_price, a.status) == (
        "main",
        (first.intent_id,),
        D(10),
        "pending",
    )
    assert skip.intent_id == lower.intent_id and "main" in skip.conflicting_node_ids
    assert a.shares == b.shares == 2900
    assert scene.terminal.sent == []


def test_confirm_persists_possible_send_and_never_replays_after_restart(tmp_path: Path):
    scene = Scene(tmp_path / "db", persistent=True)
    assert isinstance(scene.db, WorkbenchDatabase)
    (p,) = scene.execution.plan_batch(Batch("batch", "graph", "run", (scene.intent("600001", "main", 1),)))
    order = scene.execution.confirm_plan(p.plan_id)
    assert (order.send_state, order.reconciliation) == ("possibly_sent", "needs_evidence")
    reopened = WorkbenchExecution(
        replace(WorkbenchDatabase.open(scene.db.directory), synchronous="OFF"),
        scene.gate,
        scene.books,
        scene.market,
        scene.terminal,
        scene.clock,
        submission_resources=scene.submission_resources,
        account_submission_check=lambda tx, plan: None,
    )
    reopened.recover()
    assert reopened.confirm_plan(p.plan_id).order_id == order.order_id
    assert scene.terminal.sent == [order.order_id]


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
        assert scene.books.events(tx) == ["预占", "成交", "成交", "释放"]
