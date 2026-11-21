"""
用窗口控制替身验证工作台 xiadan 协议，不访问真实窗口或账户。
"""

from pathlib import Path

from contracts.workbench.execution import Batch
from execution_rules.workbench import WorkbenchExecution
from execution_rules.workbench.xiadan import WorkbenchXiadanTerminal
from terminal.xiadan.commands import CommandContext
from terminal.xiadan.win32 import QueryIdentity
from tests.modules.test_workbench_execution import Clock, Scene


class Control:
    def __init__(self, clock: Clock):
        self.clock = clock
        self.commands: list[str] = []
        self.orders = (
            "证券代码\t市场\t操作\t合同编号\t委托日期\t委托数量\t成交数量\t委托价格\t备注\t撤消数量\t成交金额\n"
        )
        self.fills = "证券代码\t市场\t操作\t合同编号\t委托日期\t成交日期\t成交编号\t成交数量\t成交金额\n"

    def identity(self, context: CommandContext) -> QueryIdentity:
        return QueryIdentity("test", self.clock.at.date())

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


def test_echo_not_acceptance_and_query_independent_fill_without_fee(tmp_path: Path):
    scene = Scene(tmp_path / "db")
    control = Control(scene.clock)
    terminal = WorkbenchXiadanTerminal(scene.db, "test", scene.clock, control=control)
    ex = WorkbenchExecution(scene.db, scene.gate, scene.books, scene.market, terminal, scene.clock)
    (p,) = ex.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    o = ex.confirm_plan(p.plan_id)
    assert control.commands == ["buy 600001 10.00 5900 -notip"]
    assert o.external_order_id == "0007" and o.acceptance == "unknown"
    control.orders += "600001\tSH\t买入\t0007\t20261120\t5900\t100\t10.00\t已报\t0\t995\n"
    control.fills += "600001\tSH\t买入\t0007\t20261120\t20261120\t0008\t100\t995\n"
    o = ex.query_order(o.order_id)
    assert (o.acceptance, o.filled_shares, o.filled_amount, o.calculated_fee) == ("accepted", 100, 995, 5)
    cancelled = ex.cancel_order(o.order_id, "cancel")
    assert cancelled.cancel_state == "requested" and cancelled.termination == "open"
    assert control.commands[-1] == "cancel -h 0007"
    assert ex.cancel_order(o.order_id, "cancel") == cancelled and len(control.commands) == 2


def test_matching_contract_from_different_account_is_not_evidence(tmp_path: Path, monkeypatch):
    scene = Scene(tmp_path / "db")
    control = Control(scene.clock)
    terminal = WorkbenchXiadanTerminal(scene.db, "test", scene.clock, control=control)
    ex = WorkbenchExecution(scene.db, scene.gate, scene.books, scene.market, terminal, scene.clock)
    (p,) = ex.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    o = ex.confirm_plan(p.plan_id)
    control.orders += "600001\tSH\t买入\t0007\t20261120\t5900\t0\t10.00\t已报\t5900\t0\n"
    monkeypatch.setattr(control, "identity", lambda ctx: QueryIdentity("another", scene.clock.at.date()))
    rebound = WorkbenchXiadanTerminal(scene.db, "another", scene.clock, control=control)
    reopened = WorkbenchExecution(scene.db, scene.gate, scene.books, scene.market, rebound, scene.clock)
    observed = reopened.query_order(o.order_id)
    assert observed.reconciliation == "needs_evidence" and observed.termination == "unknown"
