"""
用终端事实替身验证工作台账户绑定、原单核对与成交入账。
"""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest

from app.terminal_api.session import ManagedSession
from contracts.execution import Batch, Fill, OrderEvidence
from contracts.ledger import FeeRule, UnitConfig
from execution_rules import WorkbenchExecution
from execution_rules.collection import AccountCollection
from execution_rules.store import FILLS
from execution_rules.terminal import WorkbenchTerminal
from management.workbench_forms import Allocation
from portfolio import WorkbenchLedger
from tests.terminal_fake import Control, OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_workbench_execution import Scene


def test_echo_not_acceptance_and_query_independent_fill_without_fee(tmp_path: Path):
    scene = Scene(tmp_path / "db")
    control = Control(scene.clock)
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        ManagedSession(OfflinePlugin({"account_id": "test"}, scene.clock, control=control), scene.clock),
    )
    ex = WorkbenchExecution(
        scene.db,
        scene.gate,
        scene.books,
        scene.market,
        terminal,
        scene.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    (p,) = ex.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    o = ex.confirm_plan(p.plan_id)
    assert control.commands == ["buy 600001 10.00 5900 -notip"]
    assert o.external_order_id == "0007" and o.acceptance == "unknown"
    control.orders += (
        order_fact(
            "600001",
            "SH",
            "买入",
            "0007",
            "20261120",
            quantity="5900",
            filled="100",
            price="10.00",
            status="已报",
            cancelled="0",
            amount="995",
        ),
    )
    control.fills += (
        fill_fact(
            "600001",
            "SH",
            "买入",
            "0007",
            "20261120",
            filled_day="20261120",
            identity="0008",
            quantity="100",
            amount="995",
        ),
    )
    o = ex.query_order(o.order_id)
    assert (o.acceptance, o.filled_shares, o.filled_amount, o.calculated_fee) == ("accepted", 100, 995, 5)
    cancelled = ex.cancel_order(o.order_id, "cancel")
    assert cancelled.cancel_state == "requested" and cancelled.termination == "open"
    assert control.commands[-1] == "cancel -h 0007"
    assert ex.cancel_order(o.order_id, "cancel") == cancelled and len(control.commands) == 2


def test_matching_contract_from_different_account_is_not_evidence(tmp_path: Path, monkeypatch):
    scene = Scene(tmp_path / "db")
    control = Control(scene.clock)
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        ManagedSession(OfflinePlugin({"account_id": "test"}, scene.clock, control=control), scene.clock),
    )
    ex = WorkbenchExecution(
        scene.db,
        scene.gate,
        scene.books,
        scene.market,
        terminal,
        scene.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    (p,) = ex.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    o = ex.confirm_plan(p.plan_id)
    control.orders += (
        order_fact(
            "600001",
            "SH",
            "买入",
            "0007",
            "20261120",
            quantity="5900",
            filled="0",
            price="10.00",
            status="已报",
            cancelled="5900",
            amount="0",
        ),
    )
    monkeypatch.setattr(control, "identity", lambda ctx: "another")
    rebound = WorkbenchTerminal(
        scene.db,
        scene.clock,
        ManagedSession(OfflinePlugin({"account_id": "another"}, scene.clock, control=control), scene.clock),
    )
    reopened = WorkbenchExecution(
        scene.db,
        scene.gate,
        scene.books,
        scene.market,
        rebound,
        scene.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    observed = reopened.query_order(o.order_id)
    assert observed.reconciliation == "needs_evidence" and observed.termination == "unknown"


@pytest.fixture
def original(tmp_path):
    scene = Scene(tmp_path / "db")
    control = Control(scene.clock)
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        ManagedSession(OfflinePlugin({"account_id": "test"}, scene.clock, control=control), scene.clock),
    )
    ledger = WorkbenchLedger(scene.db, scene.market, terminal, scene.clock)
    ex = WorkbenchExecution(
        scene.db,
        scene.gate,
        ledger,
        scene.market,
        terminal,
        scene.clock,
        collect_account=lambda: (),
        account_submission_check=lambda tx, plan: None,
    )
    collection = AccountCollection(ex, ledger, terminal)
    ledger.reconcile_account = collection.reconcile
    ledger.require_account_allocation = collection.require_allocation
    unit = ledger.create_unit(UnitConfig("测试", 1, "equal_batch"))
    ledger.set_fee_rule(FeeRule(D(".001"), D(5), D(0), D(0)))
    alloc = Allocation(
        unit_id=unit.unit_id, account_snapshot_id=ledger.account_snapshot().account_snapshot_id, cash=D(2005), lots=()
    )
    ledger.confirm_allocation(ledger.preview_allocation(alloc).allocation_id)
    i = scene.intent("600001", "n", 1)
    (p,) = ex.plan_batch(Batch("b", "w", "r", (replace(i, position=replace(i.position, unit_id=unit.unit_id)),)))
    assert p.shares == 200
    return scene, control, ledger, ex, ex.confirm_plan(p.plan_id), unit


@pytest.mark.parametrize("manual_first", [True, False])
def test_same_broker_fill_is_booked_once(original, manual_first):
    scene, control, ledger, ex, order, unit = original
    control.orders += (
        order_fact(
            "600001",
            "SH",
            "买入",
            "0007",
            "20261120",
            quantity="200",
            filled="100",
            price="10.00",
            status="已报",
            cancelled="0",
            amount="995",
        ),
    )
    control.fills += (
        fill_fact(
            "600001",
            "SH",
            "买入",
            "0007",
            "20261120",
            filled_day="20261120",
            identity="F1",
            quantity="100",
            amount="995",
        ),
    )
    now = scene.clock.now()
    oid = order.order_id
    proof = OrderEvidence(
        "manual",
        oid,
        "0007",
        now,
        now.date(),
        "交割凭证",
        "accepted",
        100,
        None,
        (Fill("F1", oid, "0007", now.date(), 100, D(995)),),
    )
    if manual_first:
        ex.reconcile_order(oid, proof)
        result = ex.query_order(oid)
    else:
        ex.query_order(oid)
        result = ex.reconcile_order(oid, proof)
    assert (result.filled_shares, result.filled_amount, result.termination) == (100, 995, "open")
    with scene.db.read() as tx:
        (booked,) = FILLS.select(tx, order_id=oid)
        assert booked.broker_fill_id == "F1" and booked.fill_id != booked.broker_fill_id
        u = ledger.get_unit(tx, unit.unit_id)
        assert (u.cash, u.reserved_cash, ledger.positions(tx, ())[0].shares) == (1005, 1000, 100)
        assert ledger.lots(tx, ())[0].fill_id == booked.fill_id


@pytest.mark.parametrize("manual", [False, True])
def test_inconsistent_partial_amount_preserves_cash_and_reservation(original, manual):
    from contracts.common import Rejected

    scene, control, ledger, ex, order, unit = original
    oid, now = order.order_id, scene.clock.now()
    if manual:
        proof = OrderEvidence(
            "manual",
            oid,
            "0007",
            now,
            now.date(),
            "柜台",
            "accepted",
            100,
            None,
            (Fill("F1", oid, "0007", now.date(), 50, D(450)),),
            cumulative_amount=D(400),
        )
        with pytest.raises(Rejected):
            ex.reconcile_order(oid, proof)
    else:
        control.orders += (
            order_fact(
                "600001",
                "SH",
                "买入",
                "0007",
                "20261120",
                quantity="200",
                filled="100",
                price="10.00",
                status="已报",
                cancelled="0",
                amount="400",
            ),
        )
        control.fills += (
            fill_fact(
                "600001",
                "SH",
                "买入",
                "0007",
                "20261120",
                filled_day="20261120",
                identity="F1",
                quantity="50",
                amount="450",
            ),
        )
        assert ex.query_order(oid).filled_shares == 0
    with scene.db.read() as tx:
        u = ledger.get_unit(tx, unit.unit_id)
        assert (u.cash, u.reserved_cash, ledger.positions(tx, ())) == (2005, 2005, ())


@pytest.mark.parametrize("case", ["sellable_exceeds_total", "duplicate_position", "buy_freeze_with_shares"])
def test_account_boundary_rejects_inconsistent_plugin_facts(original, monkeypatch, case):
    """
    插件持仓与逐单冻结只在终端适配边界校验一次，账本计算不再重验。
    """
    from datetime import timedelta

    from app.terminal_api.plugin import OrderFreeze
    from contracts.common import Rejected

    scene, control, ledger, *_ = original
    scene.clock.at += timedelta(seconds=6)
    if case == "sellable_exceeds_total":
        control.holdings = (position_fact("600001", "SH", 100, 200),)
    elif case == "duplicate_position":
        control.holdings = (position_fact("600001", "SH", 100, 100),) * 2
    else:
        frozen = order_fact(
            "600001",
            "SH",
            "买入",
            "0007",
            "20261120",
            quantity="200",
            filled="0",
            price="10.00",
            status="已报",
            cancelled="0",
            amount="0",
        )
        account = OfflinePlugin.account
        monkeypatch.setattr(
            OfflinePlugin,
            "account",
            lambda self, context: replace(account(self, context), freezes=(OrderFreeze(frozen, D(0), 100),)),
        )
    with pytest.raises(Rejected) as rejected:
        ledger.account_snapshot()
    assert rejected.value.problem.code == "insufficient_evidence"


def test_cancelled_remainder_uses_final_quantity_money_and_deduplicated_details(original):
    from contracts.common import Rejected

    scene, _, ledger, ex, order, unit = original
    oid, now = order.order_id, scene.clock.now()
    report = OrderEvidence("early", oid, "0007", now, now.date(), "历史累计", "accepted", 20, None, (), D(180))
    ex.reconcile_order(oid, report)
    ex.reconcile_order(oid, replace(report, evidence_id="gross", cumulative_shares=150, cumulative_amount=D(1400)))
    ex.reconcile_order(
        oid,
        replace(
            report,
            evidence_id="end",
            fact="remainder_cancelled",
            cumulative_shares=150,
            cancelled_shares=50,
            cumulative_amount=None,
        ),
    )
    first = Fill("F1", oid, "0007", now.date(), 50, D(440))
    details = replace(report, evidence_id="one", cumulative_shares=None, cumulative_amount=None, fills=(first,))
    partial = ex.reconcile_order(oid, details)
    assert (partial.reconciliation, partial.filled_amount, partial.filled_shares) == ("needs_evidence", 440, 50)
    assert ex.reconcile_order(oid, replace(details, evidence_id="repeat")) == partial
    # 两笔分别可行，但合并后剩余 50 股不可能以买入限价 10 元成交 520 元。
    with pytest.raises(Rejected):
        ex.reconcile_order(oid, replace(details, evidence_id="bad", fills=(replace(first, fill_id="F2"),)))
    assert ex.get_order(oid) == partial
    with scene.db.read() as tx:
        u = ledger.get_unit(tx, unit.unit_id)
        assert (u.cash, u.reserved_cash, ledger.positions(tx, ())[0].shares) == (1560, 1500, 50)
    last = replace(first, fill_id="F2", shares=100, amount=D(960))
    complete = ex.reconcile_order(oid, replace(details, evidence_id="complete", fills=(first, last)))
    assert (complete.reconciliation, complete.filled_amount, complete.filled_shares) == ("reconciled", 1400, 150)


def test_late_detail_cannot_close_order_against_known_cumulative_money(original):
    from contracts.common import Rejected

    scene, _, ledger, ex, order, unit = original
    oid, now = order.order_id, scene.clock.now()
    a = Fill("F1", oid, "0007", now.date(), 100, D(900))
    cumulative = OrderEvidence(
        "first", oid, "0007", now, now.date(), "柜台累计及首笔", "accepted", 200, None, (a,), D(1900)
    )
    assert ex.reconcile_order(oid, cumulative).filled_shares == 100
    b = replace(a, fill_id="F2", amount=D(950))
    later = replace(cumulative, evidence_id="last", cumulative_shares=None, cumulative_amount=None, fills=(b,))
    with pytest.raises(Rejected):
        ex.reconcile_order(oid, later)
    with scene.db.read() as tx:
        u = ledger.get_unit(tx, unit.unit_id)
        assert (u.cash, u.reserved_cash, ledger.positions(tx, ())[0].shares) == (1100, 1000, 100)


def test_concurrent_account_wait_consumes_its_own_deadline(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import suppress
    from datetime import timedelta
    from threading import Event
    from time import monotonic

    from app.host import SystemClock
    from contracts.common import Rejected

    scene = Scene(tmp_path / "db")
    clock = SystemClock()
    entered, release = Event(), Event()

    class WaitingControl(Control):
        def identity(self, context):
            entered.set()
            assert release.wait(2)
            return "test"

    control = WaitingControl(scene.clock)
    terminal = WorkbenchTerminal(
        scene.db, clock, ManagedSession(OfflinePlugin({"account_id": "test"}, clock, control=control), clock)
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(terminal.account, clock.now() + timedelta(seconds=1))
        assert entered.wait(1)
        started = monotonic()
        try:
            with pytest.raises(Rejected):
                terminal.account(clock.now() + timedelta(seconds=0.02))
            assert monotonic() - started < 0.3
        finally:
            release.set()
            with suppress(Rejected):
                first.result()
            terminal.close()
