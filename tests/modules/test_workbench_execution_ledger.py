"""
在同一隔离库装配真实 P05/P06，通过管理服务及公开读取边界核对现金、批次、费用与占用。
"""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest

from contracts.workbench.execution import Batch, Fill, OrderEvidence
from contracts.workbench.ledger import FeeRule, UnitConfig
from execution_rules.workbench import WorkbenchExecution
from management.workbench_forms import Allocation
from portfolio.workbench import WorkbenchLedger, initialize_schema
from tests.modules.test_workbench_execution import Scene


def test_isolated_ledger_execution_commit_and_late_remainder(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    with s.db.write() as tx:
        initialize_schema(tx)
    ledger = WorkbenchLedger(s.db, s.market, s.terminal, s.clock)
    ex = WorkbenchExecution(s.db, s.gate, ledger, s.market, s.terminal, s.clock)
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
