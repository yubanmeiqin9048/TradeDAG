from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from tradedag_sdk.terminal import AccountEvidence, AccountPosition, OrderFreeze, TerminalSecurity

from tests.support.terminal_fake import Control, OfflineTerminal, fill_fact, order_fact, position_fact
from tests.unit.test_execution import Scene
from tests.unit.test_ledger import fixture_orchestrator, register_fixture_orchestrator
from tradedag.kernel.types import Rejected
from tradedag.trading.account import AccountCollection, AccountReadiness, AccountService
from tradedag.trading.coordinator import TradingCoordinator
from tradedag.trading.execution._sql import ExecutionStore
from tradedag.trading.execution.service import WorkbenchExecution, create_execution_origin_store
from tradedag.trading.ledger import WorkbenchLedger
from tradedag.trading.models import Allocation, Batch, FeeRule, Fill, TerminalOrderEvidence, UnitConfig
from tradedag.trading.venues.terminal import TerminalSession, WorkbenchTerminal


def test_terminal_positions_and_freezes_match_across_renames() -> None:
    scene = Scene()
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        OfflineTerminal({"account_id": "test"}, scene.clock),
        origin_store=create_execution_origin_store(),
    )
    security = TerminalSecurity("SZ", "000001", " 持仓简称 ")
    position = AccountPosition(security, 200, 100)
    assert asdict(position) == {
        "security": {"market": "SZ", "code": "000001", "name": "持仓简称"},
        "quantity": 200,
        "sellable_quantity": 100,
    }
    assert replace(security, name=" ").name is None
    frozen = order_fact(
        "000001",
        "SZ",
        "卖出",
        "0007",
        "20261120",
        quantity=100,
        filled=0,
        price=10,
        status="已报",
        cancelled=0,
        amount=0,
    )
    frozen = replace(frozen, security=replace(security, name="委托简称"))
    assert len({security, frozen.security, TerminalSecurity("SZ", "000001")}) == 1
    evidence = AccountEvidence("test", scene.clock.now(), D(0), D(0), (position,), (OrderFreeze(frozen, D(0), 100),))
    (holding,) = terminal.account_evidence(evidence, 0).holdings
    assert holding.security.name == "持仓简称"
    assert holding.frozen_sell_shares == 100


def test_echo_not_acceptance_and_query_independent_fill_without_fee(tmp_path: Path):
    scene = Scene(tmp_path / "db")
    control = Control(scene.clock)
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        TerminalSession(OfflineTerminal({"account_id": "test"}, scene.clock, control=control), scene.clock),
        origin_store=create_execution_origin_store(),
    )
    ex = WorkbenchExecution(
        scene.db,
        scene.gate,
        scene.books,
        scene.market,
        terminal,
        scene.clock,
        submission_resources=scene.submission_resources,
        account_submission_check=lambda tx, plan: None,
    )
    terminal.capture_activity(scene.clock.at.date(), scene.clock.at.date(), scene.clock.at.replace(minute=1))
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
    control.orders = (replace(control.orders[0], security=TerminalSecurity("SH", "600001", "委托简称")),)
    control.fills = (
        replace(control.fills[0], security=TerminalSecurity("SH", "600001", "成交简称"), occurred_at=scene.clock.at),
    )
    day = scene.clock.at.date()
    activity = terminal.capture_activity(day, day, scene.clock.at.replace(minute=1)).activity
    assert activity is not None
    assert activity.orders[0].security.name == "委托简称"
    assert activity.fills[0].security.name == "成交简称"
    assert terminal.order_evidence_from_activity(o, activity).fact == "accepted"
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
        TerminalSession(OfflineTerminal({"account_id": "test"}, scene.clock, control=control), scene.clock),
        origin_store=create_execution_origin_store(),
    )
    ex = WorkbenchExecution(
        scene.db,
        scene.gate,
        scene.books,
        scene.market,
        terminal,
        scene.clock,
        submission_resources=scene.submission_resources,
        account_submission_check=lambda tx, plan: None,
    )
    terminal.capture_activity(scene.clock.at.date(), scene.clock.at.date(), scene.clock.at.replace(minute=1))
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
    monkeypatch.setattr(control, "identity", lambda: "another")
    rebound = WorkbenchTerminal(
        scene.db,
        scene.clock,
        TerminalSession(OfflineTerminal({"account_id": "another"}, scene.clock, control=control), scene.clock),
        origin_store=create_execution_origin_store(),
    )
    reopened = WorkbenchExecution(
        scene.db,
        scene.gate,
        scene.books,
        scene.market,
        rebound,
        scene.clock,
        submission_resources=scene.submission_resources,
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
        TerminalSession(OfflineTerminal({"account_id": "test"}, scene.clock, control=control), scene.clock),
        origin_store=create_execution_origin_store(),
    )
    ledger = WorkbenchLedger(scene.db, scene.market, scene.clock)
    account = AccountService(scene.db, ledger, scene.clock)
    readiness = AccountReadiness(account, scene.clock)
    ex = WorkbenchExecution(
        scene.db,
        scene.gate,
        ledger,
        scene.market,
        terminal,
        scene.clock,
        submission_resources=account.account_resources,
        account_submission_check=readiness.require_submission,
    )
    collection = AccountCollection(ex, ledger, terminal, account, readiness=readiness)
    orchestrator = TradingCoordinator(scene.db, scene.clock, ledger, account, ex, collection)
    register_fixture_orchestrator(account, orchestrator)
    unit = ledger.create_unit(UnitConfig("测试", 1))
    ledger.set_fee_rule(FeeRule(D(".001"), D(5), D(0), D(0), D("0.00025"), D(5)))
    snapshot = collection.reconcile().snapshot
    assert snapshot is not None
    alloc = Allocation(unit_id=unit.unit_id, account_snapshot_id=snapshot.account_snapshot_id, cash=D(2005), lots=())
    orchestrator.confirm_allocation(account.preview_allocation(alloc).allocation_id)
    i = scene.intent("600001", "n", 1)
    (p,) = ex.plan_batch(Batch("b", "w", "r", (replace(i, position=replace(i.position, unit_id=unit.unit_id)),)))
    assert p.shares == 200
    return scene, control, ledger, account, ex, ex.confirm_plan(p.plan_id), unit


@pytest.mark.parametrize("manual_first", [True, False])
def test_same_broker_fill_is_booked_once(original, manual_first):
    scene, control, ledger, _account, ex, order, unit = original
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
    occurred_at = now - timedelta(seconds=30)
    control.fills = (replace(control.fills[-1], occurred_at=occurred_at),)
    oid = order.order_id
    proof = TerminalOrderEvidence(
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
        (booked,) = ExecutionStore().list_fills(tx, order_id=oid)
        assert booked.broker_fill_id == "F1" and booked.fill_id != booked.broker_fill_id
        (record,) = ex.list_fill_records_in_tx(tx, order_id=oid, fee_by_fill={})
        assert record.filled_at == booked.occurred_at == occurred_at
        u = ledger.get_unit(tx, unit.unit_id)
        assert (u.cash, u.reserved_cash, ledger.positions(tx, ())[0].shares) == (1005, 1000, 100)
        assert ledger.lots(tx, ())[0].fill_id == booked.fill_id


@pytest.mark.parametrize("invalid_time", ["naive", "previous_day", "after_observation"])
def test_invalid_fill_time_rejected_before_booking(original, invalid_time):
    scene, _, ledger, _, execution, order, unit = original
    now = scene.clock.now()
    occurred_at = {
        "naive": now.replace(tzinfo=None),
        "previous_day": now - timedelta(days=1),
        "after_observation": now + timedelta(seconds=1),
    }[invalid_time]
    fill = Fill("F1", order.order_id, "0007", now.date(), 100, D(995), occurred_at=occurred_at)
    proof = TerminalOrderEvidence(
        "manual", order.order_id, "0007", now, now.date(), "柜台", "accepted", 100, None, (fill,)
    )
    with pytest.raises(Rejected, match="成交时刻"):
        execution.reconcile_order(order.order_id, proof)
    with scene.db.read() as tx:
        assert execution.list_order_fills_in_tx(tx, order.order_id) == ()
        assert ledger.get_unit(tx, unit.unit_id).cash == D(2005)


def test_conflicting_known_fill_times_do_not_replace_booked_fact(original):
    scene, _, _, _, execution, order, _ = original
    now = scene.clock.now()
    fill = Fill("F1", order.order_id, "0007", now.date(), 100, D(995), occurred_at=now)
    proof = TerminalOrderEvidence(
        "first", order.order_id, "0007", now, now.date(), "柜台", "accepted", 100, None, (fill,)
    )
    execution.reconcile_order(order.order_id, proof)
    conflict = replace(fill, occurred_at=now - timedelta(seconds=1))
    with pytest.raises(Rejected, match="同一成交身份"):
        execution.reconcile_order(order.order_id, replace(proof, evidence_id="second", fills=(conflict,)))
    with scene.db.read() as tx:
        (record,) = execution.list_fill_records_in_tx(tx, order_id=order.order_id, fee_by_fill={})
        assert (record.shares, record.filled_at) == (100, now)


@pytest.mark.parametrize("manual", [False, True])
def test_inconsistent_partial_amount_preserves_cash_and_reservation(original, manual):
    scene, control, ledger, _account, ex, order, unit = original
    oid, now = order.order_id, scene.clock.now()
    if manual:
        proof = TerminalOrderEvidence(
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
    from datetime import timedelta

    scene, control, _ledger, account_svc, *_ = original
    scene.clock.at += timedelta(seconds=6)
    if case == "sellable_exceeds_total":
        control.holdings = (position_fact("600001", "SH", 100, 200),)
    elif case == "duplicate_position":
        position = position_fact("600001", "SH", 100, 100)
        control.holdings = (position, replace(position, security=replace(position.security, name="新名称")))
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
        account = OfflineTerminal.account
        monkeypatch.setattr(
            OfflineTerminal,
            "account",
            lambda self, deadline, *, stop=None: replace(
                account(self, deadline, stop=stop), freezes=(OrderFreeze(frozen, D(0), 100),)
            ),
        )
    result = fixture_orchestrator(account_svc).refresh_account()
    assert result.checks.holdings.reason == "账户证据时间、现金、持仓或冻结不一致"


def test_cancelled_remainder_uses_final_quantity_money_and_deduplicated_details(original):
    scene, _, ledger, _account, ex, order, unit = original
    oid, now = order.order_id, scene.clock.now()
    report = TerminalOrderEvidence("early", oid, "0007", now, now.date(), "历史累计", "accepted", 20, None, (), D(180))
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
    scene, _, ledger, _account, ex, order, unit = original
    oid, now = order.order_id, scene.clock.now()
    a = Fill("F1", oid, "0007", now.date(), 100, D(900))
    cumulative = TerminalOrderEvidence(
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
