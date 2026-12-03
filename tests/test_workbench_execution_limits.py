"""
账户跨单元冲突、申报上下限、成交证据和北京时间边界的独立示例。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Literal

import pytest

from contracts.common import Rejected, Security
from contracts.execution import Batch, Fill, OrderEvidence
from contracts.ledger import AccountHolding, Position
from contracts.workflows import Pricing, TradeRule
from execution_rules.rules import buy_quantity
from tests.test_workbench_execution import Scene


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
    assert s.execution.query_order(o.order_id, "cross-day-check").order_id == o.order_id
    assert s.terminal.sent == [o.order_id]


def test_current_gate_and_input_deadline_with_no_authorization_backlog(tmp_path: Path):
    s = Scene(tmp_path / "db")
    s.gate.authorized = False
    i = s.intent("600001", "n", 1, TradeRule(1, Pricing("fixed", price=D(10)), "auto"))
    i = replace(i, deadline=s.clock.at + timedelta(seconds=7))
    with pytest.raises(Rejected) as refused:
        s.execution.plan_batch(Batch("b", "w", "r", (i,), 45))
    assert refused.value.problem.code == "unauthorized"
    s.gate.authorized = True
    assert s.execution.track_open() == () and not s.terminal.sent
    (p,) = s.execution.plan_batch(Batch("new", "w", "next", (i,), 45))
    assert p.deadline == i.deadline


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
