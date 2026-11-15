"""
无 ORM 的 SQLite 存储入口；每个操作结束释放连接，不启动线程或业务动作。
"""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from contracts.acceptance import AcceptanceRecord
from contracts.configuration import ConfigurationSnapshot
from contracts.core import TaskProgress
from contracts.errors import StorageUnavailable
from contracts.portfolio import Ledger
from contracts.recovery import RecoveryState
from contracts.storage import AcceptanceTransaction, Transaction
from storage.sqlite.acceptance_records import load_acceptance
from storage.sqlite.database import initialize_database, open_database
from storage.sqlite.models import AcceptanceEvidenceRecord, LedgerRecord, RecoveryRecord, TaskRecord
from storage.sqlite.records import load_ledger, load_task
from storage.sqlite.recovery_records import load_recovery
from storage.sqlite.transaction import SQLiteTransaction


class SQLiteStorage:
    """
    初始化和打开须由装配先取得目录锁，close 后再由装配释放锁。
    对外只接受合同值；数据库连接、Session 和实体仅存储内部持有。
    """

    def __init__(self, path: Path) -> None:
        self._engine = open_database(path)
        self._lock = RLock()
        self._closed = False

    @classmethod
    def _from_engine(cls, engine: Engine) -> "SQLiteStorage":
        storage = cls.__new__(cls)
        storage._engine = engine
        storage._lock = RLock()
        storage._closed = False
        return storage

    @classmethod
    def initialize(cls, path: Path, configuration: ConfigurationSnapshot, ledger: Ledger) -> "SQLiteStorage":
        """
        在已独占的空目录显式初始化新格式；已有现场拒绝覆盖。
        """
        return cls._from_engine(initialize_database(path, configuration, ledger))

    @classmethod
    def open(cls, path: Path) -> "SQLiteStorage":
        """
        在已独占目录检查版本及配置/数据库组合，未知格式拒绝启动。
        """
        return cls(path)

    def _check_open(self) -> None:
        if self._closed:
            raise StorageUnavailable("存储已关闭，请先重新打开数据库。")

    @contextmanager
    def transaction(self) -> Generator[Transaction]:
        """
        串行创建工作单元；上下文退出回滚未提交值并释放连接。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine, autoflush=False, expire_on_commit=False) as session:
                transaction = SQLiteTransaction(session)
                try:
                    yield transaction
                finally:
                    transaction.rollback()

    def get_task(self, request_id: str) -> TaskProgress | None:
        """
        从独立读连接返回已提交任务。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine) as session:
                record = session.scalar(select(TaskRecord).where(TaskRecord.request_id == request_id))
                return load_task(record.payload) if record is not None else None

    def get_recovery(self) -> RecoveryState:
        """
        返回已提交的独立恢复事实。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine) as session:
                record = session.get(RecoveryRecord, 1)
                assert record is not None
                return load_recovery(record.payload)

    @contextmanager
    def acceptance_transaction(self) -> Generator[AcceptanceTransaction]:
        """
        使用相同短工作单元可靠性保存验收，不扩大交易核心所需接口。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine, autoflush=False, expire_on_commit=False) as session:
                transaction = SQLiteTransaction(session)
                try:
                    yield transaction
                finally:
                    transaction.rollback()

    def acceptance_records(self) -> tuple[AcceptanceRecord, ...]:
        """
        返回所有已提交的类型化证据；不以插入顺序推定验收时间。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine) as session:
                return tuple(
                    load_acceptance(record.payload)
                    for record in session.scalars(
                        select(AcceptanceEvidenceRecord).order_by(AcceptanceEvidenceRecord.evidence_id)
                    )
                )

    def tasks(self) -> tuple[TaskProgress, ...]:
        """
        按首次可靠接收顺序返回任务，后续状态更新不改变队列顺序。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine) as session:
                return tuple(
                    load_task(record.payload)
                    for record in session.scalars(select(TaskRecord).order_by(TaskRecord.sequence))
                )

    def get_ledger(self) -> Ledger:
        """
        返回已提交账本及完整去重证据。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine) as session:
                record = session.get(LedgerRecord, 1)
                assert record is not None
                return load_ledger(record.payload)

    def close(self) -> None:
        """
        所有使用者结束后释放存储，可重复调用，不代替装配关闭在途工作。
        """
        with self._lock:
            if not self._closed:
                self._engine.dispose()
                self._closed = True
