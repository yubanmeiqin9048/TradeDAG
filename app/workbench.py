"""
工作台业务装配和正式工厂。调用方持有并关闭传输；构造不触发业务。
"""

from dataclasses import dataclass
from sqlite3 import Connection

from contracts.common import Clock
from contracts.workbench.data import MarketData, Sources
from contracts.workbench.execution import Execution, TradingTerminal
from contracts.workbench.formulas import Formulas
from contracts.workbench.ledger import Ledger
from contracts.workbench.runtime import ServiceFactory, UnitOfWork, WorkflowControl
from contracts.workbench.workflows import WorkflowGate
from execution_rules.workbench.service import WorkbenchExecution
from factors.workbench.service import FormulaService
from portfolio.workbench.ledger import WorkbenchLedger
from scheduler.workbench.service import WorkflowService
from scheduler.workbench.store import SubmissionGate, WorkflowReferences


@dataclass(frozen=True)
class Workbench:
    """
    供管理路由与调度调用的业务服务，同一装配共享单库、时钟和各有界资源。
    """

    workflows: WorkflowControl
    formulas: Formulas
    ledger: Ledger
    execution: Execution
    sources: Sources
    market: MarketData


def assemble(
    uow: UnitOfWork,
    clock: Clock,
    sources: Sources,
    market: MarketData,
    terminal: TradingTerminal,
    factory: ServiceFactory,
) -> Workbench:
    """
    接受已打开的新库和显式适配器，仅连接依赖。宿主负责恢复、调度和收尾。
    """
    formulas = factory.formulas(uow, factory.references(uow))
    ledger = factory.ledger(uow, market, terminal, clock)
    execution = factory.execution(uow, factory.gate(uow), ledger, market, terminal, clock)
    workflows = factory.workflows(uow, sources, market, formulas, ledger, execution, clock)
    return Workbench(workflows, formulas, ledger, execution, sources, market)


class ProductionFactory:
    """
    每次启动使用独立工厂。单元归档在同一事务查看当前图与执行占用。
    """

    formulas = FormulaService
    workflows = WorkflowService

    def references(self, uow: UnitOfWork) -> WorkflowReferences:
        """
        创建当前图的只读引用视图。
        """
        self.refs = WorkflowReferences()
        return self.refs

    def gate(self, uow: UnitOfWork) -> SubmissionGate:
        """
        创建在实际发送事务中检查的授权视图。
        """
        return SubmissionGate()

    def ledger(self, uow: UnitOfWork, market: MarketData, terminal: TradingTerminal, clock: Clock) -> WorkbenchLedger:
        """
        组合图和未决原单对单元的引用；回调在完成装配后才执行。
        """

        def references(tx: Connection, unit_id: str) -> tuple[str, ...]:
            return self.refs.unit_references(tx, unit_id) + self.orders.unit_references(tx, unit_id)

        return WorkbenchLedger(uow, market, terminal, clock, unit_references=references)

    def execution(
        self,
        uow: UnitOfWork,
        gate: WorkflowGate,
        ledger: Ledger,
        market: MarketData,
        terminal: TradingTerminal,
        clock: Clock,
    ) -> WorkbenchExecution:
        """
        执行和账本使用同一工作单元。
        """
        self.orders = WorkbenchExecution(uow, gate, ledger, market, terminal, clock)
        return self.orders
