"""
用窗口控制替身验证工作台 xiadan 协议，不访问真实窗口或账户。
"""

from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

import pytest
from trading_terminal_xiadan.commands import CommandContext
from trading_terminal_xiadan.plugin import XiadanSession
from trading_terminal_xiadan.win32 import QueryIdentity

from contracts.execution import Batch, Fill, OrderEvidence
from contracts.ledger import FeeRule, UnitConfig
from execution_rules import WorkbenchExecution
from execution_rules.terminal import WorkbenchTerminal
from management.workbench_forms import Allocation
from portfolio import WorkbenchLedger, initialize_schema
from tests.test_workbench_execution import Clock, Scene


class Control:
    def __init__(self, clock: Clock):
        self.clock = clock
        self.commands: list[str] = []
        self.orders = (
            "证券代码\t市场\t操作\t合同编号\t委托日期\t委托数量\t成交数量\t委托价格\t备注\t撤消数量\t成交金额\n"
        )
        self.fills = "证券代码\t市场\t操作\t合同编号\t委托日期\t成交日期\t成交编号\t成交数量\t成交金额\n"

    def identity(self, context: CommandContext) -> QueryIdentity:
        return QueryIdentity("test")

    def balance(self, context: CommandContext) -> str:
        return "60000"

    def frozen_cash(self, context: CommandContext) -> str:
        return "0"

    def table(self, page: str, context: CommandContext) -> str:
        return {"当日委托": self.orders, "当日成交": self.fills, "资金股票": "证券代码\t市场\t股票余额\t可用余额\n"}[
            page
        ]

    def send(self, command: str, context: CommandContext) -> str:
        context.before_send()
        self.commands.append(command)
        return "委托编号：0007"

    def close(self) -> None:
        pass


@pytest.mark.parametrize("fee", [None, "--", "无效"])
def test_echo_not_acceptance_and_query_independent_fill_without_fee(tmp_path: Path, fee):
    scene = Scene(tmp_path / "db")
    control = Control(scene.clock)
    terminal = WorkbenchTerminal(scene.db, scene.clock, XiadanSession("test", scene.clock, control=control))
    ex = WorkbenchExecution(scene.db, scene.gate, scene.books, scene.market, terminal, scene.clock)
    (p,) = ex.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    o = ex.confirm_plan(p.plan_id)
    assert control.commands == ["buy 600001 10.00 5900 -notip"]
    assert o.external_order_id == "0007" and o.acceptance == "unknown"
    control.orders += "600001\tSH\t买入\t0007\t20261120\t5900\t100\t10.00\t已报\t0\t995\n"
    control.fills += "600001\tSH\t买入\t0007\t20261120\t20261120\t0008\t100\t995\n"
    if fee is not None:
        header, row = control.fills.splitlines()
        control.fills = f"{header}\t手续费\n{row}\t{fee}\n"
    o = ex.query_order(o.order_id)
    assert (o.acceptance, o.filled_shares, o.filled_amount, o.calculated_fee) == ("accepted", 100, 995, 5)
    cancelled = ex.cancel_order(o.order_id, "cancel")
    assert cancelled.cancel_state == "requested" and cancelled.termination == "open"
    assert control.commands[-1] == "cancel -h 0007"
    assert ex.cancel_order(o.order_id, "cancel") == cancelled and len(control.commands) == 2


def test_matching_contract_from_different_account_is_not_evidence(tmp_path: Path, monkeypatch):
    scene = Scene(tmp_path / "db")
    control = Control(scene.clock)
    terminal = WorkbenchTerminal(scene.db, scene.clock, XiadanSession("test", scene.clock, control=control))
    ex = WorkbenchExecution(scene.db, scene.gate, scene.books, scene.market, terminal, scene.clock)
    (p,) = ex.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    o = ex.confirm_plan(p.plan_id)
    control.orders += "600001\tSH\t买入\t0007\t20261120\t5900\t0\t10.00\t已报\t5900\t0\n"
    monkeypatch.setattr(control, "identity", lambda ctx: QueryIdentity("another"))
    rebound = WorkbenchTerminal(scene.db, scene.clock, XiadanSession("another", scene.clock, control=control))
    reopened = WorkbenchExecution(scene.db, scene.gate, scene.books, scene.market, rebound, scene.clock)
    observed = reopened.query_order(o.order_id)
    assert observed.reconciliation == "needs_evidence" and observed.termination == "unknown"


@pytest.fixture
def original(tmp_path):
    scene = Scene(tmp_path / "db")
    with scene.db.write() as tx:
        initialize_schema(tx)
    control = Control(scene.clock)
    terminal = WorkbenchTerminal(scene.db, scene.clock, XiadanSession("test", scene.clock, control=control))
    ledger = WorkbenchLedger(scene.db, scene.market, terminal, scene.clock)
    ex = WorkbenchExecution(scene.db, scene.gate, ledger, scene.market, terminal, scene.clock)
    unit = ledger.create_unit(UnitConfig("测试", 1, "equal_batch"), "create")
    ledger.set_fee_rule(FeeRule(D(".001"), D(5), D(0), D(0)), "fees")
    alloc = Allocation(
        unit_id=unit.unit_id, account_snapshot_id=ledger.account_snapshot().account_snapshot_id, cash=D(2005), lots=()
    )
    ledger.confirm_allocation(ledger.preview_allocation(alloc, "preview").allocation_id, "confirm")
    i = scene.intent("600001", "n", 1)
    (p,) = ex.plan_batch(Batch("b", "w", "r", (replace(i, position=replace(i.position, unit_id=unit.unit_id)),)))
    assert p.shares == 200
    return scene, control, ledger, ex, ex.confirm_plan(p.plan_id), unit


@pytest.mark.parametrize("manual_first", [True, False])
def test_same_broker_fill_is_booked_once(original, manual_first):
    scene, control, ledger, ex, order, unit = original
    control.orders += "600001\tSH\t买入\t0007\t20261120\t200\t100\t10.00\t已报\t0\t995\n"
    control.fills += "600001\tSH\t买入\t0007\t20261120\t20261120\tF1\t100\t995\n"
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
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from execution_rules.api import router

    app = FastAPI()
    app.include_router(router(ex))
    with TestClient(app) as http:
        response = http.get(f"/api/workbench/orders/{oid}/fills").json()
    (booked,) = response["items"]
    assert response["total"] == 1 and booked["broker_fill_id"] == "F1"
    assert booked["fill_id"] != booked["broker_fill_id"]
    with scene.db.read() as tx:
        u = ledger.get_unit(tx, unit.unit_id)
        assert (u.cash, u.reserved_cash, ledger.positions(tx, ())[0].shares) == (1005, 1000, 100)
        assert ledger.lots(tx, ())[0].fill_id == booked["fill_id"]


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
        control.orders += "600001\tSH\t买入\t0007\t20261120\t200\t100\t10.00\t已报\t0\t400\n"
        control.fills += "600001\tSH\t买入\t0007\t20261120\t20261120\tF1\t50\t450\n"
        assert ex.query_order(oid).filled_shares == 0
    with scene.db.read() as tx:
        u = ledger.get_unit(tx, unit.unit_id)
        assert (u.cash, u.reserved_cash, ledger.positions(tx, ())) == (2005, 2005, ())


def test_native_account_keeps_ineligible_holdings_visible(original, monkeypatch):
    _, control, ledger, *_ = original
    table = control.table
    monkeypatch.setattr(
        control,
        "table",
        lambda page, ctx: (
            table(page, ctx) + ("689009\tSH\t100\t100\n510300\tSH\t200\t200\n" if page == "资金股票" else "")
        ),
    )
    assert {h.security.code for h in ledger.unassigned_assets().holdings} == {"689009", "510300"}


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
            return QueryIdentity("test")

    control = WaitingControl(scene.clock)
    terminal = WorkbenchTerminal(scene.db, clock, XiadanSession("test", clock, control=control))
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
