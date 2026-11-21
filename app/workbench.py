"""
显式装配新工作台，不接入旧 Core 或正式入口。调用方持有并关闭传输；构造不触发业务。
"""

from dataclasses import dataclass

from contracts.common import Clock
from contracts.workbench.data import MarketData, Sources
from contracts.workbench.execution import Execution, TradingTerminal
from contracts.workbench.formulas import Formulas
from contracts.workbench.ledger import Ledger
from contracts.workbench.runtime import ServiceFactory, UnitOfWork, WorkflowControl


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
    接受已打开的新库和显式适配器，仅连接依赖。最终产品由 P08 提供真实工厂并管理生命周期。
    """
    formulas = factory.formulas(uow, factory.references(uow))
    ledger = factory.ledger(uow, market, terminal, clock)
    execution = factory.execution(uow, factory.gate(uow), ledger, market, terminal, clock)
    workflows = factory.workflows(uow, sources, market, formulas, ledger, execution, clock)
    return Workbench(workflows, formulas, ledger, execution, sources, market)
