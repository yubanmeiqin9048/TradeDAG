"""
与真实存储复用同一事务合同的内存替身，数据均为不可变合同值。
"""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from threading import RLock

from contracts.configuration import ConfigurationSnapshot
from contracts.core import TaskProgress, validate_task_facts
from contracts.errors import RequestConflict
from contracts.pools import PoolDay
from contracts.portfolio import Ledger
from contracts.recovery import RecoveryState, validate_recovery_facts
from contracts.scheduler import SchedulerState
from contracts.storage import CommitOutcome, Transaction


class MemoryTransaction:
    """
    使用独立暂存数据，可靠提交后统一发布任务、配置与账本。
    """

    def __init__(self, storage: "MemoryStorage") -> None:
        self._storage = storage
        self._tasks = dict(storage._tasks)
        self._configurations = dict(storage._configurations)
        self._pool_days = dict(storage._pool_days)
        self._ledger = storage._ledger
        self._recovery = storage._recovery
        self._scheduler = storage._scheduler
        self._finished = False

    def configurations(self) -> tuple[ConfigurationSnapshot, ...]:
        """
        返回事务内全部配置。
        """
        return tuple(self._configurations.values())

    def get_scheduler(self) -> SchedulerState:
        """
        返回事务内独立调度状态。
        """
        return self._scheduler

    def put_scheduler(self, state: SchedulerState) -> None:
        """
        只允许追加原轮次与审计，复用真实存储约束。
        """
        previous = self._scheduler
        if (
            state.epoch < previous.epoch
            or state.admissions[: len(previous.admissions)] != previous.admissions
            or state.audits[: len(previous.audits)] != previous.audits
        ):
            raise RequestConflict("已保存调度轮次或审计不可抹除。")
        self._scheduler = state

    def get_recovery(self) -> RecoveryState:
        """
        返回暂存恢复状态。
        """
        return self._recovery

    def put_recovery(self, state: RecoveryState) -> None:
        """
        与账本共同暂存恢复状态。
        """
        validate_recovery_facts(state, self._recovery)
        self._recovery = state

    def get_pool_day(self, pool_id: str, trading_date: date, source_id: str | None = None) -> PoolDay | None:
        """
        返回暂存或原有的日期记录。
        """
        return self._pool_days.get((pool_id, trading_date, source_id))

    def put_pool_day(self, day: PoolDay) -> None:
        """
        暂存日期记录，退出未提交时丢弃。
        """
        self._pool_days[(day.pool_id, day.trading_date, day.source_id)] = day

    def get_task(self, request_id: str) -> TaskProgress | None:
        """
        读取暂存任务，未接收请求返回空值。
        """
        return self._tasks.get(request_id)

    def put_task(self, task: TaskProgress) -> None:
        """
        暂存进度，禁止改写原请求与快照。
        """
        if task.context.request_id != task.request.request_id or any(
            item.context.operation_id == task.context.operation_id and item.request != task.request
            for item in self._tasks.values()
        ):
            raise RequestConflict("操作身份与请求不一致或已用于其他请求。")
        previous = self._tasks.get(task.request.request_id)
        validate_task_facts(task, previous)
        identities = {order.order_id for order in task.orders} | {order.plan.plan_id for order in task.orders}
        if identities and any(
            identities & ({order.order_id for order in other.orders} | {order.plan.plan_id for order in other.orders})
            for other in self._tasks.values()
            if other.request != task.request
        ):
            raise RequestConflict("每单执行身份已用于其他任务。")
        if previous is not None and (
            previous.request != task.request
            or previous.snapshot != task.snapshot
            or previous.context.operation_id != task.context.operation_id
        ):
            raise RequestConflict("同一请求不能覆盖原目标或配置快照。")
        self._tasks[task.request.request_id] = task

    def get_configuration(self, pool_id: str) -> ConfigurationSnapshot:
        """
        读取事务内当前配置。
        """
        return self._configurations[pool_id]

    def put_configuration(self, snapshot: ConfigurationSnapshot) -> None:
        """
        暂存已校验的配置，提交前不对外发布。
        """
        self._configurations[snapshot.pool_id] = snapshot

    def get_ledger(self) -> Ledger:
        """
        返回事务内账本。
        """
        return self._ledger

    def put_ledger(self, ledger: Ledger) -> None:
        """
        暂存账本，随任务和配置一起提交。
        """
        self._ledger = ledger

    def commit(self) -> CommitOutcome:
        """
        一次性发布或保留原数据，模拟提交回执丢失的两种情况。
        """
        if self._finished:
            raise RuntimeError("事务已经结束。")
        outcome, persist = CommitOutcome.COMMITTED, True
        if self._storage._fault_after is not None:
            if self._storage._fault_after == 0:
                outcome, persist = self._storage._next_outcome
                self._storage._fault_after = None
            else:
                self._storage._fault_after -= 1
        if outcome == CommitOutcome.COMMITTED or (outcome == CommitOutcome.UNKNOWN and persist):
            self._storage._tasks = dict(self._tasks)
            self._storage._configurations = dict(self._configurations)
            self._storage._pool_days = dict(self._pool_days)
            self._storage._ledger = self._ledger
            self._storage._recovery = self._recovery
            self._storage._scheduler = self._scheduler
        self._finished = True
        return outcome

    def rollback(self) -> None:
        """
        丢弃未提交暂存；重复调用不会撤销已发布数据。
        """
        self._finished = True


class MemoryStorage:
    """
    同一锁保护读写；事务退出不会自动提交。
    """

    def __init__(self, configuration: ConfigurationSnapshot, ledger: Ledger) -> None:
        self._tasks: dict[str, TaskProgress] = {}
        self._configurations = {configuration.pool_id: configuration}
        self._pool_days: dict[tuple[str, date, str | None], PoolDay] = {}
        self._ledger = ledger
        self._recovery = RecoveryState()
        self._scheduler = SchedulerState()
        self._lock = RLock()
        self._next_outcome = (CommitOutcome.COMMITTED, True)
        self._fault_after: int | None = None

    def fail_next_commit(self, outcome: CommitOutcome, *, persist: bool = False) -> None:
        """
        模拟确认未提交或提交回执未知；persist 只对 UNKNOWN 有效。
        """
        self.fail_commit_after(0, outcome, persist=persist)

    def fail_commit_after(self, successful_commits: int, outcome: CommitOutcome, *, persist: bool = False) -> None:
        """
        在指定数量成功提交后注入一次故障，用于控制业务提交间隙。
        """
        self._fault_after = successful_commits
        self._next_outcome = (outcome, persist)

    @contextmanager
    def transaction(self) -> Generator[Transaction]:
        """
        串行创建暂存事务，退出自动回滚未提交修改。
        """
        with self._lock:
            transaction = MemoryTransaction(self)
            try:
                yield transaction
            finally:
                transaction.rollback()

    def get_task(self, request_id: str) -> TaskProgress | None:
        """
        返回已发布任务，未保存请求返回空值。
        """
        with self._lock:
            return self._tasks.get(request_id)

    def get_operation(self, operation_id: str) -> TaskProgress | None:
        """
        返回操作身份对应的已提交任务，不存在时返回空值。
        """
        with self._lock:
            return next((task for task in self._tasks.values() if task.context.operation_id == operation_id), None)

    def tasks(self) -> tuple[TaskProgress, ...]:
        """
        按可靠接收顺序返回已保存任务。
        """
        with self._lock:
            return tuple(self._tasks.values())

    def get_ledger(self) -> Ledger:
        """
        返回已发布的不可变账本。
        """
        with self._lock:
            return self._ledger

    def get_recovery(self) -> RecoveryState:
        """
        返回已发布恢复状态。
        """
        with self._lock:
            return self._recovery
