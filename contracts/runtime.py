"""
新工作台的依赖注入合同。跨职责写入传同一 Connection；事务不跨网络、SDK 或终端等待。
"""

from contextlib import AbstractContextManager
from datetime import date, datetime
from sqlite3 import Connection
from typing import Protocol

from contracts.common import Clock
from contracts.data import MarketData, Sources
from contracts.execution import Execution, TradingTerminal
from contracts.formulas import Formulas, References
from contracts.ledger import Ledger
from contracts.workflows import Run, WorkflowGate


class UnitOfWork(Protocol):
    """
    write 在校验前取得写权限并于退出时提交或回滚；read 提供一致只读快照。
    """

    def read(self) -> AbstractContextManager[Connection]: ...
    def write(self) -> AbstractContextManager[Connection]: ...


class WorkflowControl(Protocol):
    """
    供宿主接纳入口轮次、检查期限和恢复控制。请求重试沿用 trigger_id。
    """

    def trigger(self, workflow_id: str, entry_id: str, revision_id: str, trigger_id: str) -> Run: ...
    def tick(self, now: datetime) -> None: ...
    def recover(self, trading_date: date) -> None: ...


class ServiceFactory(Protocol):
    """
    集成方按具体业务构造器提供工厂；装配不启动调度、不执行恢复或外部调用。
    先建图引用/授权只读视图以消除公式和执行对工作流运行器的循环依赖。
    """

    def references(self, uow: UnitOfWork) -> References: ...
    def gate(self, uow: UnitOfWork) -> WorkflowGate: ...
    def formulas(self, uow: UnitOfWork, references: References) -> Formulas: ...
    def ledger(self, uow: UnitOfWork, market: MarketData, terminal: TradingTerminal, clock: Clock) -> Ledger: ...
    def execution(
        self,
        uow: UnitOfWork,
        gate: WorkflowGate,
        ledger: Ledger,
        market: MarketData,
        terminal: TradingTerminal,
        clock: Clock,
    ) -> Execution: ...
    def workflows(
        self,
        uow: UnitOfWork,
        sources: Sources,
        market: MarketData,
        formulas: Formulas,
        ledger: Ledger,
        execution: Execution,
        clock: Clock,
    ) -> WorkflowControl: ...
