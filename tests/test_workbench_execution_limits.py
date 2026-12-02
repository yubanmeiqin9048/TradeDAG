"""
账户跨单元冲突、申报上下限、成交证据和北京时间边界的独立示例。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from threading import Barrier
from typing import Literal

import pytest

from contracts.common import Problem, Rejected, Security
from contracts.execution import Batch, Fill, OrderEvidence, PlanDecision
from contracts.ledger import AccountHolding, FeeRule, Position, Unit
from contracts.workflows import Pricing, TradeRule
from execution_rules import WorkbenchExecution
from execution_rules.rules import buy_quantity
from storage.workbench import WorkbenchDatabase
from tests.test_workbench_execution import Scene


def blocker_ref(decision: PlanDecision) -> tuple[str, str, str]:
    assert decision.blocker is not None
    return decision.node_id, decision.blocker.kind, decision.blocker.id


@pytest.mark.parametrize(
    ("code", "market", "cash", "expected"),
    [
        ("600001", "SH", 1004, 0),
        ("600001", "SH", 1005, 100),
        ("688001", "SH", 1999, 0),
        ("688001", "SH", 2025, 202),
        ("300001", "SZ", 4_000_000, 0),
        ("688001", "SH", 2_000_000, 0),
        ("600001", "SH", 12_000_000, 0),
        ("510001", "SH", 60000, 0),
    ],
)
def test_legal_limit_quantities_without_splitting(
    code: str, market: Literal["SH", "SZ"], cash: int, expected: int
) -> None:
    """
    最小量、增量、含费预算和单笔上限直接验证数量规则，不生成计划。
    """

    def quantity() -> int:
        return buy_quantity(
            D(cash), D(10), Security(market, code), lambda amount: max(D(5), (amount * D(".001")).quantize(D(".01")))
        )

    if code == "510001":
        with pytest.raises(Rejected) as rejected:
            quantity()
        assert rejected.value.problem.code == "unsupported"
    else:
        assert quantity() == expected


def test_odd_lot_sell_priority_across_units_and_batches(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    sell = s.intent("600001", "sell", 2, side="sell")
    buy = replace(s.intent("600001", "buy", 1), position=replace(sell.position, unit_id="other"))
    main = s.books.units

    def units(tx, ids):
        (one,) = main(tx, ())
        return tuple(u for u in (one, replace(one, unit_id="other")) if not ids or u.unit_id in ids)

    monkeypatch.setattr(s.books, "units", units)
    s.books.holdings = (Position(sell.position, 75, 75, 0, D(9)),)
    s.terminal.snapshot = replace(s.terminal.snapshot, holdings=(AccountHolding(sell.position.security, 75, 75),))
    (p,) = s.execution.plan_batch(
        Batch("b", "w", "r", (buy, sell, replace(sell, node_id="s2", intent_id="other-sale")))
    )
    assert p.side == "sell" and p.shares == 75 and len(p.intent_ids) == 2
    o = s.execution.confirm_plan(p.plan_id)
    assert o.reconciliation == "needs_evidence"
    s.books.holdings = ()
    s.clock.at += timedelta(days=1)
    buy = replace(buy, deadline=s.clock.at + timedelta(seconds=60))
    assert not s.execution.plan_batch(Batch("second", "w", "new", (buy,)))
    assert s.execution.track_open()[0].order_id == o.order_id
    assert s.terminal.sent == [o.order_id]


def test_current_gate_and_input_deadline_with_no_authorization_backlog(tmp_path: Path):
    s = Scene(tmp_path / "db")
    s.gate.authorized = False
    i = s.intent("600001", "n", 1, TradeRule(1, Pricing("fixed", price=D(10)), "auto"))
    i = replace(i, deadline=s.clock.at + timedelta(seconds=7))
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (i,), 45))
    assert p.status == "invalid" and p.deadline == i.deadline
    s.gate.authorized = True
    with pytest.raises(Rejected):
        s.execution.confirm_plan(p.plan_id)
    assert not s.terminal.sent


def test_incomplete_and_conflicting_evidence_does_not_unlock_order(tmp_path: Path):
    s = Scene(tmp_path / "db")
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    o = s.execution.confirm_plan(p.plan_id)
    now = s.clock.at
    e = OrderEvidence("e", o.order_id, "001", now, now.date(), "原委托", "accepted", 100, None, ())
    busy = s.execution.reconcile_order(o.order_id, e, "key")
    assert busy.filled_shares == 0 and busy.reconciliation == "needs_evidence"
    f = Fill("f", o.order_id, "001", now.date(), 100, D(1000))
    for change in (
        {"fact": "not_sent"},
        {"fact": "remainder_cancelled", "cancelled_shares": 1},
        {"external_order_id": "002"},
        {"fills": (replace(f, trading_date=now.date() - timedelta(days=1)),)},
        {"fills": (replace(f, amount=D(1001)),)},
    ):
        with pytest.raises(Rejected):
            s.execution.reconcile_order(o.order_id, replace(e, evidence_id="bad", **change))
    with pytest.raises(Rejected):
        s.execution.reconcile_order(o.order_id, replace(e, evidence_id="new", fills=(f,)), "key")
    assert s.execution.get_order(o.order_id) == busy


def test_existing_plan_blocks_duplicate_and_cross_unit_reverse_intents(tmp_path: Path):
    s = Scene(tmp_path / "db")
    buy = s.intent("600001", "buy", 1)
    (original,) = s.execution.plan_batch(Batch("first", "workflow-a", "run-a", (buy,)))
    assert s.execution.decisions("first")[0].plan_id == original.plan_id

    assert not s.execution.plan_batch(Batch("duplicate", "workflow-b", "run-b", (buy,)))
    duplicate = s.execution.decisions("duplicate")
    assert [(d.reason, *blocker_ref(d)) for d in duplicate] == [("已有同向计划", "buy", "plan", original.plan_id)]

    other_unit = replace(buy, position=replace(buy.position, unit_id="other"), side="sell", node_id="sell")
    assert not s.execution.plan_batch(Batch("reverse", "workflow-c", "run-c", (other_unit,)))
    reverse = s.execution.decisions("reverse")
    assert [(d.reason, *blocker_ref(d)) for d in reverse] == [("已有反向计划", "sell", "plan", original.plan_id)]

    mixed_buy = replace(buy, intent_id="mixed-buy", result_id="mixed-run", node_id="mixed-buy")
    mixed_sell = replace(other_unit, intent_id="mixed-sell", result_id="mixed-run", node_id="mixed-sell")
    assert not s.execution.plan_batch(Batch("mixed", "workflow-d", "mixed-run", (mixed_buy, mixed_sell)))
    mixed = {decision.node_id: decision for decision in s.execution.decisions("mixed")}
    assert mixed["mixed-buy"].reason == "本批同证券卖出优先"
    assert mixed["mixed-sell"].blocker is not None
    assert (mixed["mixed-sell"].reason, mixed["mixed-sell"].blocker.id) == (
        "已有反向计划",
        original.plan_id,
    )
    assert s.execution.get_plan(original.plan_id) == original


def test_unknown_buy_order_blocks_later_sell_until_proven_not_sent(tmp_path: Path):
    s = Scene(tmp_path / "db")
    buy = s.intent("600001", "buy", 1)
    (plan,) = s.execution.plan_batch(Batch("buy", "workflow-a", "run-a", (buy,)))
    order = s.execution.confirm_plan(plan.plan_id)
    assert order.reconciliation == "needs_evidence"

    sell = s.intent("600001", "sell", 2, side="sell")
    s.books.holdings = (Position(sell.position, 100, 100, 0, D(9)),)
    s.terminal.snapshot = replace(
        s.terminal.snapshot,
        holdings=(AccountHolding(sell.position.security, 100, 100),),
    )
    assert not s.execution.plan_batch(Batch("reverse", "workflow-b", "run-b", (sell,)))
    (skipped,) = s.execution.decisions("reverse")
    assert skipped.blocker is not None
    assert (skipped.reason, skipped.blocker.kind, skipped.blocker.id) == (
        "已有反向未决原单",
        "order",
        order.order_id,
    )

    s.clock.at += timedelta(minutes=5)
    fresh = replace(sell, deadline=s.clock.at + timedelta(minutes=3))
    assert not s.execution.plan_batch(Batch("later", "workflow-c", "run-c", (fresh,)))
    assert s.execution.get_plan(plan.plan_id).status == "submitted"
    assert s.execution.get_order(order.order_id) == order

    ended = OrderEvidence(
        "not-sent",
        order.order_id,
        None,
        s.clock.at,
        s.clock.at.date(),
        "终端明确未发送",
        "not_sent",
        0,
        0,
        (),
    )
    assert s.execution.reconcile_order(order.order_id, ended).reconciliation == "reconciled"
    (sell_plan,) = s.execution.plan_batch(Batch("new", "workflow-d", "run-d", (fresh,)))
    assert (sell_plan.side, sell_plan.shares) == ("sell", 100)
    assert s.execution.decisions("later")[0].reason == "已有反向未决原单"


def test_concurrent_reverse_planning_keeps_exactly_one_side(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    sell_position = replace(s.intent("600001", "sell", 1, side="sell").position, unit_id="sell-unit")
    buy = replace(s.intent("600001", "buy", 1), position=replace(sell_position, unit_id="buy-unit"))
    sell = replace(s.intent("600001", "sell", 1, side="sell"), position=sell_position)
    s.books.holdings = (Position(sell_position, 100, 100, 0, D(9)),)
    s.terminal.snapshot = replace(
        s.terminal.snapshot,
        holdings=(AccountHolding(sell_position.security, 100, 100),),
    )

    def units(tx, ids):
        return tuple(
            Unit(unit_id, s.books.config, False, D(60000), D(0), 0, ())
            for unit_id in ("buy-unit", "sell-unit")
            if not ids or unit_id in ids
        )

    monkeypatch.setattr(s.books, "units", units)
    other = WorkbenchExecution(WorkbenchDatabase.open(s.db.directory), s.gate, s.books, s.market, s.terminal, s.clock)
    barrier = Barrier(2)

    def plan(execution, batch):
        barrier.wait()
        return execution.plan_batch(batch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        buy_result = pool.submit(plan, s.execution, Batch("buy", "workflow-a", "run-a", (buy,)))
        sell_result = pool.submit(plan, other, Batch("sell", "workflow-b", "run-b", (sell,)))
        results = (buy_result.result(), sell_result.result())

    assert sum(bool(plans) for plans in results) == 1
    winner = next(plans[0] for plans in results if plans)
    loser = s.execution.decisions("sell" if winner.side == "buy" else "buy")
    assert len(loser) == 1
    assert loser[0].blocker is not None
    assert (loser[0].reason, loser[0].blocker.kind, loser[0].blocker.id) == (
        "已有反向计划",
        "plan",
        winner.plan_id,
    )


def test_plans_do_not_reserve_and_confirmation_rejects_second_insufficient_plan(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    rules = TradeRule(1, Pricing("fixed", price=D(10)), "manual")
    left = replace(
        s.intent("600001", "left", 1, rules), position=replace(s.intent("600001", "l", 1).position, unit_id="left")
    )
    right = replace(
        s.intent("600002", "right", 1, rules), position=replace(s.intent("600002", "r", 1).position, unit_id="right")
    )
    s.terminal.snapshot = replace(s.terminal.snapshot, available_cash=D(100000))

    def units(tx, ids):
        return tuple(
            Unit(unit_id, s.books.config, False, D(60000), D(0), 0, ())
            for unit_id in ("left", "right")
            if not ids or unit_id in ids
        )

    zero = FeeRule(D(0), D(0), D(0), D(0))
    reserved = D(0)
    reserve = s.books.reserve

    def checked_reserve(tx, order_id, plan, account):
        nonlocal reserved
        required = plan.limit_price * plan.shares + plan.estimated_fee
        if reserved + required > D(100000):
            raise Rejected(Problem("insufficient_assets", "账户可用资金不足"))
        order = reserve(tx, order_id, plan, account)
        reserved += required
        return order

    monkeypatch.setattr(s.books, "units", units)
    monkeypatch.setattr(s.books, "fee_rule", lambda tx: zero)
    monkeypatch.setattr(s.books, "cumulative_fee", lambda rule, side, amount: D(0))
    monkeypatch.setattr(s.books, "reserve", checked_reserve)

    (first,) = s.execution.plan_batch(Batch("left", "workflow-a", "run-a", (left,)))
    (second,) = s.execution.plan_batch(Batch("right", "workflow-b", "run-b", (right,)))
    assert (first.shares * first.limit_price, second.shares * second.limit_price) == (D(60000), D(60000))
    assert s.execution.plan_batch(Batch("right", "workflow-b", "run-b", (right,))) == (second,)

    s.execution.confirm_plan(first.plan_id)
    with pytest.raises(Rejected) as rejected:
        s.execution.confirm_plan(second.plan_id)
    assert rejected.value.problem.code == "insufficient_assets"
    saved = s.execution.get_plan(second.plan_id)
    assert (saved.status, saved.shares, saved.deadline) == ("invalid", 6000, second.deadline)
    assert len(s.terminal.sent) == 1


def test_terminal_contradiction_after_release_blocks_unit_without_recharging(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    o = s.execution.confirm_plan(p.plan_id)
    now = s.clock.at
    e = OrderEvidence("end", o.order_id, "001", now, now.date(), "撤余凭证", "remainder_cancelled", 0, p.shares, ())
    assert s.execution.reconcile_order(o.order_id, e).reconciliation == "reconciled"
    f = Fill("late", o.order_id, "001", now.date(), 100, D(999))
    contrary = replace(
        e, evidence_id="contradiction", fact="accepted", cumulative_shares=100, cancelled_shares=None, fills=(f,)
    )
    observed = contrary
    monkeypatch.setattr(s.terminal, "query", lambda order, deadline: observed)
    checked = s.execution.query_order(o.order_id)
    assert checked.reconciliation == "needs_evidence" and checked.filled_shares == 0
    s.clock.at += timedelta(seconds=7)
    observed = replace(contrary, evidence_id="repeat-contradiction", observed_at=s.clock.now())
    assert s.execution.query_order(o.order_id) == checked
    assert not s.execution.plan_batch(Batch("new", "w", "another", (s.intent("600002", "other", 1),)))
    with s.db.read() as tx:
        assert tx.execute("SELECT kind FROM ledger_events ORDER BY rowid").fetchall() == [("预占",), ("释放",)]
        assert tx.execute(
            "SELECT json_extract(body,'$.evidence_id'), json_extract(body,'$.observed_at') FROM ex_dispute"
        ).fetchall() == [(contrary.evidence_id, observed.observed_at.isoformat())]


def test_phase_end_and_stale_book_have_no_fallback(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    s.clock.at = s.clock.at.replace(hour=14, minute=56, second=59)
    original = s.market.quote

    def book(sec, deadline):
        q = original(sec, deadline)
        return replace(
            q,
            book_stamp=replace(q.stamp, received_at=s.clock.at - timedelta(seconds=5 if sec.code.endswith("1") else 6)),
        )

    monkeypatch.setattr(s.market, "quote", book)
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "a", 1), s.intent("600002", "b", 2))))
    assert p.deadline == s.clock.at + timedelta(seconds=1)
    s.clock.at = p.deadline
    with pytest.raises(Rejected):
        s.execution.confirm_plan(p.plan_id)
    assert not s.terminal.sent
