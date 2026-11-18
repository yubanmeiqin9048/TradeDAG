"""
无 ORM 的类型化事务；只有可靠提交成功才能视作已保存。
"""

from contextlib import AbstractContextManager
from datetime import date
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from contracts.scheduler import SchedulerState

from contracts.acceptance import AcceptanceRecord
from contracts.configuration import ConfigurationSnapshot
from contracts.core import TaskProgress
from contracts.pools import PoolDay
from contracts.portfolio import Ledger
from contracts.recovery import RecoveryState


class CommitOutcome(StrEnum):
    """
    FAILED 确认未提交；UNKNOWN 可能提交也可能未提交，调用方不得猜测。
    """

    COMMITTED = "committed"
    FAILED = "failed"
    UNKNOWN = "unknown"


class Transaction(Protocol):
    """
    同一事务内的任务、防重、配置与账本能力，退出未提交事务必须回滚。
    """

    def get_scheduler(self) -> "SchedulerState":
        """
        查询本事务内调度设置、时间暂停及不可变审计。
        """
        ...

    def put_scheduler(self, state: "SchedulerState") -> None:
        """
        与请求或授权同事务保存，不自行重排未来触发。
        """
        ...

    def get_pool_day(self, pool_id: str, trading_date: date, source_id: str | None = None) -> PoolDay | None:
        """
        按池、日期和策略读取原批次与最近尝试；空策略读取旧记录，不跨策略回退。
        """
        ...

    def configurations(self) -> tuple[ConfigurationSnapshot, ...]:
        """
        返回全部当前配置，用于显式恢复关闭旧授权，任务快照不变。
        """
        ...

    def get_recovery(self) -> RecoveryState:
        """
        返回事务内恢复状态，与成交核算共同提交。
        """
        ...

    def put_recovery(self, state: RecoveryState) -> None:
        """
        暂存类型化恢复状态，不自行决定核对或授权。
        """
        ...

    def put_pool_day(self, day: PoolDay) -> None:
        """
        暂存股池日期记录，与该次任务进度共同提交。
        """
        ...

    def get_task(self, request_id: str) -> TaskProgress | None:
        """
        查询事务内任务。
        """
        ...

    def put_task(self, task: TaskProgress) -> None:
        """
        保存任务及执行身份；相同请求不得改写成另一请求或快照，操作身份不得跨请求复用。
        """
        ...

    def get_configuration(self, pool_id: str) -> ConfigurationSnapshot:
        """
        读取当前激活快照。
        """
        ...

    def put_configuration(self, snapshot: ConfigurationSnapshot) -> None:
        """
        保存已由所属模块校验的快照。
        """
        ...

    def get_ledger(self) -> Ledger:
        """
        查询事务内账本。
        """
        ...

    def put_ledger(self, ledger: Ledger) -> None:
        """
        保存账本，与任务状态及成交去重共同提交。
        """
        ...

    def commit(self) -> CommitOutcome:
        """
        返回可靠性结果；失败与无法确认禁止继续外部动作，flush 不算成功。
        """
        ...

    def rollback(self) -> None:
        """
        回滚未提交修改，可重复调用；无法撤销已经发生但回执未知的提交。
        """
        ...


class Storage(Protocol):
    """
    单一交易存储合同，读接口仅返回已提交值，写事务不得跨越外部调用。
    """

    def transaction(self) -> AbstractContextManager[Transaction]:
        """
        创建短事务，退出时处理回滚并释放资源。
        """
        ...

    def get_recovery(self) -> RecoveryState:
        """
        查询已可靠提交的恢复状态。
        """
        ...

    def get_task(self, request_id: str) -> TaskProgress | None:
        """
        读取已提交任务。
        """
        ...

    def tasks(self) -> tuple[TaskProgress, ...]:
        """
        按可靠接收顺序返回任务，用于显式驱动单队列。
        """
        ...

    def get_ledger(self) -> Ledger:
        """
        读取已提交账本。
        """
        ...


class AcceptanceReader(Protocol):
    """
    独立验收读取能力，不要求行情和核心持有存储实现。
    """

    def acceptance_records(self) -> tuple[AcceptanceRecord, ...]:
        """
        返回已可靠提交的不可变验收记录。
        """
        ...


class AcceptanceTransaction(Protocol):
    """
    显式验收工作单元，不扩展交易核心的最小事务需求。
    """

    def put_acceptance_record(self, record: AcceptanceRecord, /) -> None:
        """
        暂存不可变证据；相同 evidence_id 不同内容须冲突。
        """
        ...

    def commit(self) -> CommitOutcome:
        """
        返回可靠提交结果，不确定不能当成功。
        """
        ...


class AcceptanceStorage(AcceptanceReader, Protocol):
    """
    验收持久化的独立入口，复用存储事务可靠性。
    """

    def acceptance_transaction(self) -> AbstractContextManager[AcceptanceTransaction]:
        """
        退出未提交工作单元时回滚。
        """
        ...
