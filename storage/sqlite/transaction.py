"""
短 SQLite 工作单元；先 flush 校验约束，再按真实 COMMIT 结果报告可靠性。
"""

from datetime import date
from sqlite3 import Connection as SQLiteConnection
from sqlite3 import Error as SQLiteError

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from contracts.acceptance import AcceptanceRecord
from contracts.configuration import ConfigurationSnapshot
from contracts.core import TaskProgress, validate_task_facts
from contracts.errors import RequestConflict, StorageUnavailable
from contracts.pools import PoolDay
from contracts.portfolio import Ledger
from contracts.recovery import RecoveryState, validate_recovery_facts
from contracts.scheduler import SchedulerState
from contracts.storage import CommitOutcome
from storage.sqlite.acceptance_records import dump_acceptance, load_acceptance
from storage.sqlite.models import (
    AcceptanceEvidenceRecord,
    ConfigurationRecord,
    LedgerRecord,
    PoolDayRecord,
    RecoveryRecord,
    SchedulerRecord,
    TaskRecord,
)
from storage.sqlite.records import (
    dump_configuration,
    dump_ledger,
    dump_pool_day,
    dump_task,
    load_configuration,
    load_ledger,
    load_pool_day,
    load_task,
    pool_day_key,
)
from storage.sqlite.recovery_records import dump_recovery, load_recovery
from storage.sqlite.scheduler_records import dump_scheduler, load_scheduler


class SQLiteTransaction:
    """
    只返回不可变合同值；退出或异常回滚，绝不自动提交或决定业务状态。
    """

    def __init__(self, session: Session) -> None:
        self._session = session
        self._finished = False

    def _check_active(self) -> None:
        if self._finished:
            raise StorageUnavailable("事务已经结束，请重新创建事务。")

    def get_scheduler(self) -> SchedulerState:
        """
        读取独立调度记录，仍使用同一个交易工作单元。
        """
        self._check_active()
        record = self._session.get(SchedulerRecord, 1)
        assert record is not None
        return load_scheduler(record.payload)

    def put_scheduler(self, state: SchedulerState) -> None:
        """
        原轮次与审计只追加，时间 epoch 不回退。
        """
        previous = self.get_scheduler()
        if (
            state.epoch < previous.epoch
            or state.admissions[: len(previous.admissions)] != previous.admissions
            or state.audits[: len(previous.audits)] != previous.audits
        ):
            raise RequestConflict("已保存调度轮次、审计或时间代次不可抹除。")
        record = self._session.get(SchedulerRecord, 1)
        assert record is not None
        record.payload = dump_scheduler(state)

    def configurations(self) -> tuple[ConfigurationSnapshot, ...]:
        """
        返回事务内全部已激活配置。
        """
        self._check_active()
        return tuple(load_configuration(item.payload) for item in self._session.scalars(select(ConfigurationRecord)))

    def get_recovery(self) -> RecoveryState:
        """
        读取与账本共事务的类型化恢复记录。
        """
        self._check_active()
        record = self._session.get(RecoveryRecord, 1)
        assert record is not None
        return load_recovery(record.payload)

    def put_recovery(self, state: RecoveryState) -> None:
        """
        暂存恢复记录，不自行提交或解除暂停。
        """
        self._check_active()
        record = self._session.get(RecoveryRecord, 1)
        assert record is not None
        validate_recovery_facts(state, load_recovery(record.payload))
        record.payload = dump_recovery(state)

    def put_acceptance_record(self, evidence: AcceptanceRecord) -> None:
        """
        暂存不可变证据，重复一致幂等，同标识不同内容报冲突；不自行提交。
        """
        self._check_active()
        record = next(
            (
                item
                for item in self._session.new
                if isinstance(item, AcceptanceEvidenceRecord) and item.evidence_id == evidence.evidence_id
            ),
            None,
        )
        if record is None:
            record = self._session.get(AcceptanceEvidenceRecord, evidence.evidence_id)
        if record is not None:
            if load_acceptance(record.payload) != evidence:
                raise RequestConflict("该验收证据标识已绑定其他内容，不能覆盖原记录。")
            return
        self._session.add(AcceptanceEvidenceRecord(evidence_id=evidence.evidence_id, payload=dump_acceptance(evidence)))

    def _pool_day_record(self, pool_id: str, trading_date: date) -> PoolDayRecord | None:
        for record in self._session.new:
            if (
                isinstance(record, PoolDayRecord)
                and record.pool_id == pool_id
                and record.trading_date == trading_date.isoformat()
            ):
                return record
        return self._session.get(PoolDayRecord, (pool_id, trading_date.isoformat()))

    def get_pool_day(self, pool_id: str, trading_date: date, source_id: str | None = None) -> PoolDay | None:
        """
        查询指定日的原批次及最近尝试；不存在不回退。
        """
        self._check_active()
        record = self._pool_day_record(pool_day_key(pool_id, source_id), trading_date)
        return load_pool_day(record.payload) if record else None

    def put_pool_day(self, day: PoolDay) -> None:
        """
        暂存候选日期记录，随本次任务原子提交。
        """
        self._check_active()
        key = pool_day_key(day.pool_id, day.source_id)
        record = self._pool_day_record(key, day.trading_date)
        if record is None:
            record = PoolDayRecord(pool_id=key, trading_date=day.trading_date.isoformat())
            self._session.add(record)
        record.payload = dump_pool_day(day)

    def get_task(self, request_id: str) -> TaskProgress | None:
        """
        查询本事务已保存或暂存的任务。
        """
        self._check_active()
        record = self._task_record(request_id)
        return load_task(record.payload) if record is not None else None

    def _task_record(self, request_id: str) -> TaskRecord | None:
        for record in self._session.new:
            if isinstance(record, TaskRecord) and record.request_id == request_id:
                return record
        return self._session.scalar(select(TaskRecord).where(TaskRecord.request_id == request_id))

    def put_task(self, task: TaskProgress) -> None:
        """
        保存完整阶段；相同请求不能替换原目标、快照或操作身份。
        """
        self._check_active()
        record = self._task_record(task.request.request_id)
        validate_task_facts(task, load_task(record.payload) if record is not None else None)
        identities = {order.order_id for order in task.orders} | {order.plan.plan_id for order in task.orders}
        if identities and any(
            identities & ({order.order_id for order in other.orders} | {order.plan.plan_id for order in other.orders})
            for other in (
                load_task(item.payload)
                for item in self._session.scalars(select(TaskRecord))
                if item.request_id != task.request.request_id
            )
        ):
            raise RequestConflict("每单执行身份已用于其他任务。")
        owner = self._session.scalar(
            select(TaskRecord).where(
                TaskRecord.operation_id == task.context.operation_id,
                TaskRecord.request_id != task.request.request_id,
            )
        )
        if (
            task.context.request_id != task.request.request_id
            or owner is not None
            or any(
                isinstance(item, TaskRecord)
                and item.operation_id == task.context.operation_id
                and item.request_id != task.request.request_id
                for item in self._session.new
            )
        ):
            raise RequestConflict("操作身份与请求不一致或已用于其他请求。")
        if record is not None:
            previous = load_task(record.payload)
            if (
                previous.request != task.request
                or previous.snapshot != task.snapshot
                or previous.context.operation_id != task.context.operation_id
            ):
                raise RequestConflict("同一请求不能覆盖原目标、配置快照或操作身份。")
        else:
            record = TaskRecord(request_id=task.request.request_id, operation_id=task.context.operation_id)
            self._session.add(record)
        record.plan_id = task.plan.plan_id if task.plan is not None else None
        record.order_id = task.order_id
        record.payload = dump_task(task)

    def get_configuration(self, pool_id: str) -> ConfigurationSnapshot:
        """
        查询本事务激活配置，未配置股池抛出 KeyError。
        """
        self._check_active()
        record = self._configuration_record(pool_id)
        if record is None:
            raise KeyError(pool_id)
        return load_configuration(record.payload)

    def _configuration_record(self, pool_id: str) -> ConfigurationRecord | None:
        for record in self._session.new:
            if isinstance(record, ConfigurationRecord) and record.pool_id == pool_id:
                return record
        return self._session.get(ConfigurationRecord, pool_id)

    def put_configuration(self, snapshot: ConfigurationSnapshot) -> None:
        """
        原子激活调用方已校验配置，不修改旧任务内的快照。
        """
        self._check_active()
        record = self._configuration_record(snapshot.pool_id)
        if record is None:
            record = ConfigurationRecord(pool_id=snapshot.pool_id)
            self._session.add(record)
        record.payload = dump_configuration(snapshot)

    def get_ledger(self) -> Ledger:
        """
        读取本事务账本；暂存变更对其他读者不可见。
        """
        self._check_active()
        record = self._session.get(LedgerRecord, 1)
        assert record is not None
        return load_ledger(record.payload)

    def put_ledger(self, ledger: Ledger) -> None:
        """
        将份额、预占和成交去重随任务共同暂存。
        """
        self._check_active()
        record = self._session.get(LedgerRecord, 1)
        assert record is not None
        record.payload = dump_ledger(ledger)

    def commit(self) -> CommitOutcome:
        """
        flush 失败且回滚成功为 FAILED；COMMIT 出错仅在仍在原事务且回滚成功时确认失败。
        提交后丢失回执、连接失效或无法确认回滚均为 UNKNOWN，不自动重试。
        """
        self._check_active()
        raw: SQLiteConnection | None = None
        flushed = False
        try:
            connection = self._session.connection()
            driver = connection.connection.driver_connection
            if isinstance(driver, SQLiteConnection):
                raw = driver
            self._session.flush()
            flushed = True
            self._session.commit()
            return CommitOutcome.COMMITTED
        except SQLAlchemyError:
            uncommitted = not flushed
            try:
                if raw is not None and raw.in_transaction:
                    raw.rollback()
                    uncommitted = True
                self._session.rollback()
            except (SQLAlchemyError, SQLiteError):
                self._session.invalidate()
                return CommitOutcome.UNKNOWN
            return CommitOutcome.FAILED if uncommitted else CommitOutcome.UNKNOWN
        finally:
            self._finished = True

    def rollback(self) -> None:
        """
        丢弃未提交变更，可重复调用，不能撤销已提交但回执未知的事务。
        """
        if not self._finished:
            self._session.rollback()
            self._finished = True
