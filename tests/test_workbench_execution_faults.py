"""
隔离新库中注入驱动提交故障；只从服务结果、账本替身和终端发送观察后果。
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from sqlite3 import OperationalError
from threading import Barrier, Event

import pytest

from contracts.common import Rejected, Security
from contracts.execution import Batch, Fill, OrderEvidence, PlanCancellationConflict
from contracts.ledger import AccountHolding, Position
from contracts.workflows import Pricing, TradeRule
from execution_rules import WorkbenchExecution
from execution_rules.rules import phase_end, price_at
from tests.test_workbench_execution import Clock, Market, Scene


class FaultyDriver:
    def __init__(self, db, mode):
        self.db, self.mode = db, mode

    def read(self):
        return self.db.read()

    @contextmanager
    def write(self):
        mode, self.mode = self.mode, None
        with self.db.write() as tx:
            yield tx
            if mode == "before":
                raise OperationalError("模拟提交前中断")
        if mode == "after":
            raise OperationalError("模拟提交回执丢失")


@pytest.mark.parametrize("mode", ["before", "after"])
def test_unconfirmed_commit_never_calls_terminal(tmp_path: Path, mode):
    s = Scene(tmp_path / "db")
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    ex = WorkbenchExecution(
        FaultyDriver(s.db, mode),
        s.gate,
        s.books,
        s.market,
        s.terminal,
        s.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    if mode == "before":
        with pytest.raises(Rejected, match="事务未确认"):
            ex.confirm_plan(p.plan_id)
        assert s.execution.get_plan(p.plan_id).status == "pending"
    else:
        o = ex.confirm_plan(p.plan_id)
        assert (o.send_state, o.reconciliation) == ("possibly_sent", "needs_evidence")
        assert s.execution.confirm_plan(p.plan_id) == o
    with s.db.read() as tx:
        assert tx.execute("SELECT count(*) FROM ledger_events").fetchone() == (int(mode == "after"),)
    assert not s.terminal.sent


@pytest.mark.parametrize("mode", ["before", "after"])
def test_unconfirmed_fill_commit_rereads_stable_evidence(tmp_path: Path, mode):
    s = Scene(tmp_path / "db")
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    o = s.execution.confirm_plan(p.plan_id)
    ex = WorkbenchExecution(
        FaultyDriver(s.db, mode),
        s.gate,
        s.books,
        s.market,
        s.terminal,
        s.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    now = s.clock.at
    f = Fill("f", o.order_id, "007", now.date(), 100, D(990))
    e = OrderEvidence("e", o.order_id, "007", now, now.date(), "原始券商明细", "accepted", 100, None, (f,))
    if mode == "before":
        with pytest.raises(Rejected) as err:
            ex.reconcile_order(o.order_id, e)
        assert err.value.problem.code == "commit_unknown"
        assert s.execution.get_order(o.order_id).filled_shares == 0
    else:
        assert ex.reconcile_order(o.order_id, e).filled_shares == 100
    assert s.execution.reconcile_order(o.order_id, e).filled_shares == 100


@pytest.mark.parametrize(
    ("pricing", "hour", "minute", "flags", "expected"),
    [
        (Pricing("bid", 5), 10, 30, {}, D(14)),
        (Pricing("ask", 2), 10, 30, {}, D(11)),
        (Pricing("ask", 6), 10, 30, {}, None),
        (Pricing("ask", 1), 9, 27, {"pre_submit": True}, None),
        (Pricing("fixed", price=D(10)), 9, 27, {}, None),
        (Pricing("open"), 9, 27, {"pre_submit": True}, None),
        (Pricing("previous_close", offset_pct=D(1)), 9, 27, {"pre_submit": True}, D("10.10")),
        (Pricing("upper_limit"), 9, 15, {"opening_auction": True}, D(15)),
        (Pricing("lower_limit"), 14, 57, {"closing_auction": True}, D(8)),
        (Pricing("lower_limit"), 15, 0, {"closing_auction": True}, None),
        (Pricing("fixed", price=D("10.001")), 10, 0, {}, None),
        (Pricing("fixed", price=D(16)), 10, 0, {}, None),
    ],
)
def test_price_and_phase_contract(
    pricing: Pricing, hour: int, minute: int, flags: dict[str, bool], expected: D | None
) -> None:
    """
    价格与时段边界直接调用规则函数，不初始化执行服务或数据库。
    """
    clock = Clock()
    clock.at = clock.at.replace(hour=hour, minute=minute, second=45)
    rule = TradeRule(1, pricing, "auto", **flags)
    market = Market(clock)
    security = Security("SH", "600001")

    def quote() -> D:
        phase_end(clock.now(), rule)
        return price_at(
            security, rule, market.quote(security, clock.now()), market.facts(security, clock.now()), clock.now()
        )[0]

    if expected is None:
        with pytest.raises(Rejected):
            quote()
    else:
        assert quote() == expected


def test_auto_plan_applies_price_phase_and_original_lifetime(tmp_path: Path) -> None:
    """
    用一条真实计划验证定价、时段及批次期限接线，边界组合由纯规则测试覆盖。
    """
    scene = Scene(tmp_path / "db")
    rule = TradeRule(1, Pricing("ask", 2), "auto")
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 1, rule),), 17))
    assert plan.limit_price == 11 and plan.status == "authorized" and not scene.terminal.sent
    scene.execution.track_open()
    assert scene.execution.get_plan(plan.plan_id).status == "submitted" and len(scene.terminal.sent) == 1
    assert plan.deadline == scene.clock.at + timedelta(seconds=17)
    scene.clock.at = scene.clock.at.replace(hour=15)
    assert scene.execution.plan_batch(Batch("closed", "w", "closed-run", (scene.intent("600002", "n", 1, rule),))) == ()
    assert len(scene.terminal.sent) == 1


def test_concurrent_confirmation_returns_the_same_precommitted_original(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    rendezvous = Barrier(2, timeout=3)
    snapshot = s.terminal.account

    def account(deadline):
        rendezvous.wait()
        return snapshot(deadline)

    monkeypatch.setattr(s.terminal, "account", account)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = tuple(workers.map(s.execution.confirm_plan, (p.plan_id, p.plan_id)))
    assert len({o.order_id for o in results}) == 1
    assert s.terminal.sent == [results[0].order_id]


def test_cancel_at_deadline_records_expiry_and_preserves_that_reason_on_retry(tmp_path: Path) -> None:
    s = Scene(tmp_path / "db")
    (plan,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    s.clock.at = plan.deadline
    for _ in range(2):
        with pytest.raises(Rejected, match="固定计划已过期") as refused:
            s.execution.cancel_plan(plan.plan_id)
        assert refused.value.problem.code == "expired"
        assert s.execution.get_plan(plan.plan_id) == replace(plan, status="invalid", reason="固定计划已过期")
    assert not s.terminal.sent


@pytest.mark.parametrize("send_first", [False, True])
def test_cancel_races_authorized_plan_retry_at_terminal_boundary(tmp_path: Path, monkeypatch, send_first: bool) -> None:
    s = Scene(tmp_path / "db")
    (plan,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    snapshot = s.terminal.snapshot
    s.terminal.snapshot = replace(snapshot, available_cash=None)
    with pytest.raises(Rejected, match="等待有效现金证据"):
        s.execution.confirm_plan(plan.plan_id)
    assert s.execution.get_plan(plan.plan_id).status == "authorized"
    s.terminal.snapshot = snapshot

    entered, resume = Event(), Event()
    boundary = "send" if send_first else "account"
    original = getattr(s.terminal, boundary)

    def wait_for_cancel(*args):
        entered.set()
        assert resume.wait(timeout=5)
        return original(*args)

    monkeypatch.setattr(s.terminal, boundary, wait_for_cancel)
    with ThreadPoolExecutor(max_workers=1) as worker:
        retry = worker.submit(s.execution.track_open)
        try:
            assert entered.wait(timeout=5)
            if send_first:
                with pytest.raises(Rejected) as refused:
                    s.execution.cancel_plan(plan.plan_id)
                conflict = refused.value.problem
                assert isinstance(conflict, PlanCancellationConflict) and conflict.order
                assert conflict.order.plan_id == plan.plan_id and conflict.order.send_state == "possibly_sent"
                order_id = conflict.order.order_id
            else:
                assert s.execution.cancel_plan(plan.plan_id).reason == "用户已取消计划"
        finally:
            resume.set()
        retry.result(timeout=5)

    if send_first:
        assert s.execution.confirm_plan(plan.plan_id).order_id == order_id
        assert s.terminal.sent == [order_id]
    else:
        assert s.execution.get_plan(plan.plan_id).status == "invalid"
        with pytest.raises(Rejected, match="用户已取消计划"):
            s.execution.confirm_plan(plan.plan_id)
        assert not s.terminal.sent


def test_does_not_replace_failed_first_target_or_rebalance(tmp_path: Path):
    s = Scene(tmp_path / "db")
    s.books.config = replace(s.books.config, max_holdings=2)
    a = s.intent("600001", "a", 0, TradeRule(0, Pricing("open")))
    b = s.intent("600002", "b", 1)
    c = s.intent("600003", "c", 2)
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (a, b, c)))
    assert p.position == b.position and p.shares == 2900


def test_concurrent_opposite_batches_admit_only_one_plan(tmp_path: Path, monkeypatch) -> None:
    s = Scene(tmp_path / "db")
    buy = s.intent("600001", "buy", 0)
    sell = replace(s.intent("600001", "sell", 0, side="sell"), position=replace(buy.position, unit_id="seller"))
    with s.db.read() as tx:
        (buyer,) = s.books.units(tx, ())
    monkeypatch.setattr(s.books, "units", lambda tx, ids: (buyer, replace(buyer, unit_id="seller")))
    s.books.holdings = (Position(sell.position, 100, 100, 0, D(9)),)
    s.terminal.snapshot = replace(s.terminal.snapshot, holdings=(AccountHolding(sell.position.security, 100, 100),))
    rendezvous = Barrier(2, timeout=5)
    snapshot = s.terminal.account

    def account(deadline):
        rendezvous.wait()
        return snapshot(deadline)

    monkeypatch.setattr(s.terminal, "account", account)
    second = WorkbenchExecution(
        s.db,
        s.gate,
        s.books,
        s.market,
        s.terminal,
        s.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(s.execution.plan_batch, Batch("a", "buyer", "run-a", (buy,)))
        b = pool.submit(second.plan_batch, Batch("b", "seller", "run-b", (sell,)))
        (admitted,) = a.result() + b.result()
    assert s.execution.get_plan(admitted.plan_id).status == "pending"
    assert not s.terminal.sent
