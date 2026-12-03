"""
在同一隔离库装配真实 P05/P06，通过管理服务及公开读取边界核对现金、批次、费用与占用。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from contracts.common import Rejected, Side
from contracts.execution import Batch, Fill, OrderEvidence
from contracts.ledger import AccountHolding, FeeRule, UnitConfig
from execution_rules import WorkbenchExecution
from execution_rules.store import EVIDENCE, FILLS
from management.workbench_forms import AllocateLot, Allocation
from portfolio import WorkbenchLedger, initialize_schema
from tests.test_workbench_execution import Scene
from tests.test_workbench_ledger import allocate


@pytest.mark.parametrize("final_first", [True, False])
@pytest.mark.parametrize(("side", "detail_amount"), [("sell", 5000), ("sell", 600), ("buy", 450)])
def test_final_amount_constrains_partial_details_across_reports(
    tmp_path: Path, side: Side, detail_amount: int, final_first: bool
) -> None:
    """
    直接核对跨凭证的累计与逐笔金额；冲突不能改变原单、账本、占用或已存凭证。
    """
    scene = Scene(tmp_path / "db")
    with scene.db.write() as tx:
        initialize_schema(tx)
    ledger = WorkbenchLedger(scene.db, scene.market, scene.terminal, scene.clock)
    execution = WorkbenchExecution(
        scene.db,
        scene.gate,
        ledger,
        scene.market,
        scene.terminal,
        scene.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    unit = ledger.create_unit(UnitConfig("测试", 1, "equal_batch"), "create")
    ledger.set_fee_rule(FeeRule(D(".001"), D(5), D(0), D(".001")), "fees")
    intent = scene.intent("600001", "trade", 0, side=side)
    intent = replace(intent, position=replace(intent.position, unit_id=unit.unit_id))
    lots = ()
    if side == "sell":
        security = intent.position.security
        scene.terminal.snapshot = replace(scene.terminal.snapshot, holdings=(AccountHolding(security, 200, 200),))
        lots = (
            AllocateLot(
                security=security,
                shares=200,
                amount=D(1800),
                fee=D(0),
                bought=scene.clock.now().date() - timedelta(days=1),
            ),
        )
    allocate(ledger, unit.unit_id, cash=0 if side == "sell" else 2005, lots=lots)
    (plan,) = execution.plan_batch(Batch("batch", "workflow", "run", (intent,)))
    assert (plan.shares, plan.limit_price) == (200, 10)
    order = execution.confirm_plan(plan.plan_id)
    now = scene.clock.now()
    fill = Fill("F1", order.order_id, "0001", now.date(), 50, D(detail_amount))
    detail = OrderEvidence(
        "detail", order.order_id, "0001", now, now.date(), "逐笔凭证", "accepted", None, None, (fill,)
    )
    final = replace(
        detail,
        evidence_id="final",
        source_reference="累计凭证",
        fact="filled",
        cumulative_shares=200,
        cumulative_amount=D(2000),
        fills=(),
    )

    def state():
        with scene.db.read() as tx:
            return (
                execution.get_order(order.order_id),
                ledger.get_unit(tx, unit.unit_id),
                ledger.lots(tx, ()),
                ledger.positions(tx, ()),
                ledger.reservations(tx, ()),
                FILLS.select(tx),
                EVIDENCE.select(tx),
            )

    observed = execution.reconcile_order(order.order_id, final if final_first else detail)
    assert (observed.reconciliation, observed.filled_shares) == (
        ("needs_evidence", 0) if final_first else ("tracking", 50)
    )
    before = state()
    with pytest.raises(Rejected) as rejected:
        execution.reconcile_order(order.order_id, detail if final_first else final)
    assert rejected.value.problem.code == "invalid"
    assert state() == before


def test_isolated_ledger_execution_commit_and_late_remainder(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    with s.db.write() as tx:
        initialize_schema(tx)
    ledger = WorkbenchLedger(s.db, s.market, s.terminal, s.clock)
    ex = WorkbenchExecution(
        s.db,
        s.gate,
        ledger,
        s.market,
        s.terminal,
        s.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    u = ledger.create_unit(UnitConfig("测试单元", 2, "equal_batch"), "create")
    ledger.set_fee_rule(FeeRule(D(".001"), D(5), D(0), D(".001")), "fees")
    preview = ledger.preview_allocation(
        Allocation(
            unit_id=u.unit_id, account_snapshot_id=ledger.account_snapshot().account_snapshot_id, cash=D(6000), lots=()
        ),
        "preview",
    )
    ledger.confirm_allocation(preview.allocation_id, "allocate")
    i = s.intent("600001", "n", 1)
    (p,) = ex.plan_batch(Batch("b", "w", "r", (replace(i, position=replace(i.position, unit_id=u.unit_id)),)))
    assert (p.shares, p.estimated_fee) == (500, D("5.00"))
    with s.db.read() as tx:
        assert ledger.reservations(tx, ()) == ()
    original_account = s.terminal.account(s.clock.at + timedelta(seconds=5))
    s.clock.at += timedelta(seconds=1)
    s.terminal.snapshot = replace(original_account, account_snapshot_id="newer")
    ledger.account_snapshot()
    with monkeypatch.context() as patch:
        patch.setattr(s.terminal, "account", lambda deadline: original_account)
        with pytest.raises(Rejected):
            ex.confirm_plan(p.plan_id)
    assert ex.get_plan(p.plan_id).status == "authorized"
    assert s.terminal.sent == []
    o = ex.confirm_plan(p.plan_id)
    now = s.clock.now()
    a = Fill("a", o.order_id, "007", now.date(), 100, D(995))
    b = replace(a, fill_id="b", shares=200, amount=D(1998))
    e = OrderEvidence(
        "e1", o.order_id, "007", now, now.date(), "已撤余量并附首笔成交", "remainder_cancelled", 300, 200, (a,)
    )
    apply = ledger.apply_fill

    def interrupted(*args):
        apply(*args)
        raise RuntimeError("记账后提交前中断")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "apply_fill", interrupted)
        with pytest.raises(RuntimeError):
            ex.reconcile_order(o.order_id, e)
    with s.db.read() as tx:
        before = ledger.get_unit(tx, u.unit_id)
        assert (before.cash, before.reserved_cash, ledger.positions(tx, ())) == (6000, 5005, ())
    assert ex.get_order(o.order_id).filled_shares == 0
    assert ex.reconcile_order(o.order_id, e).reconciliation == "needs_evidence"
    with s.db.read() as tx:
        partial = ledger.get_unit(tx, u.unit_id)
        assert (partial.cash, partial.reserved_cash) == (5000, 4000)
    final = replace(e, evidence_id="e2", fills=(a, b))
    assert ex.reconcile_order(o.order_id, final).reconciliation == "reconciled"
    assert ex.reconcile_order(o.order_id, final).calculated_fee == 5
    with s.db.read() as tx:
        complete = ledger.get_unit(tx, u.unit_id)
        assert (complete.cash, complete.reserved_cash) == (3002, 0)
        assert ledger.positions(tx, ())[0].shares == 300
        assert {lot.remaining_shares: lot.remaining_fee for lot in ledger.lots(tx, ())} == {100: D(5), 200: D(0)}
        assert ledger.reservations(tx, ())[0].status == "released"
