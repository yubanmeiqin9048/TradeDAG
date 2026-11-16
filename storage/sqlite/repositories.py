"""
无 ORM 的 SQLite 存储入口；每个操作结束释放连接，不启动线程或业务动作。
"""

import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from threading import RLock

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from contracts.acceptance import AcceptanceRecord
from contracts.configuration import ConfigurationSnapshot
from contracts.core import TaskProgress
from contracts.errors import StorageUnavailable
from contracts.market import CalendarDayStatus, CalendarRequest, CalendarResult, HistoryResult, MarketCacheRecords
from contracts.portfolio import Ledger
from contracts.recovery import RecoveryState
from contracts.storage import AcceptanceTransaction, Transaction
from storage.sqlite.acceptance_records import load_acceptance
from storage.sqlite.database import initialize_database, open_database
from storage.sqlite.market_records import (
    calendar_key,
    dump_calendar,
    dump_history,
    history_conflict_key,
    history_key,
    load_calendar,
    load_history,
)
from storage.sqlite.models import (
    AcceptanceEvidenceRecord,
    BaoStockQuotaRecord,
    LedgerRecord,
    MarketCacheRecord,
    RecoveryRecord,
    TaskRecord,
)
from storage.sqlite.records import _daily_bar, _read_daily_bar, load_ledger, load_task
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
    def initialize(
        cls, path: Path, configuration: ConfigurationSnapshot, ledger: Ledger, *, local_configuration: str = ""
    ) -> "SQLiteStorage":
        """
        在已独占的空目录显式初始化新格式；已有现场拒绝覆盖。
        """
        return cls._from_engine(
            initialize_database(path, configuration, ledger, local_configuration=local_configuration)
        )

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

    def read_market_cache(self) -> MarketCacheRecords:
        """
        读取独立提交的原行情证据，不通过任务记录恢复缓存。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine) as session:
                records = tuple(session.scalars(select(MarketCacheRecord)))
                return MarketCacheRecords(
                    tuple(load_calendar(record.payload) for record in records if record.kind == "calendar"),
                    tuple(load_calendar(record.payload).days[0] for record in records if record.kind == "calendar_day"),
                    tuple(load_history(record.payload) for record in records if record.kind == "history"),
                    tuple(
                        _read_daily_bar(json.loads(record.payload))
                        for record in records
                        if record.kind == "history_conflict"
                    ),
                )

    def put_calendar_cache(self, result: CalendarResult) -> None:
        """
        独立提交请求结果与日期事实；不覆盖已知冲突，不参与交易账本事务。
        """
        with self._lock:
            self._check_open()
            try:
                with Session(self._engine) as session:
                    session.merge(
                        MarketCacheRecord(
                            kind="calendar", cache_key=calendar_key(result.request), payload=dump_calendar(result)
                        )
                    )
                    for day in result.days:
                        if day.is_trading_day is None and day.status != CalendarDayStatus.CONFLICT:
                            continue
                        key = day.trading_date.isoformat()
                        old = session.get(MarketCacheRecord, ("calendar_day", key))
                        if old is not None and load_calendar(old.payload).days[0].status == CalendarDayStatus.CONFLICT:
                            continue
                        single = CalendarResult(
                            CalendarRequest(result.request.exchange, day.trading_date, day.trading_date),
                            (day,),
                            result.status,
                        )
                        session.merge(
                            MarketCacheRecord(kind="calendar_day", cache_key=key, payload=dump_calendar(single))
                        )
                    session.commit()
            except SQLAlchemyError:
                raise StorageUnavailable("行情缓存提交失败或无法确认，请检查存储后重试。") from None

    def reconcile_calendar_cache(self, results: tuple[CalendarResult, ...]) -> None:
        """
        显式完整日历核对一次提交全部日期；普通刷新仍保留冲突。
        """
        with self._lock:
            self._check_open()
            try:
                with Session(self._engine) as session:
                    for result in results:
                        if any(day.is_trading_day is None or not day.evidence for day in result.days):
                            raise StorageUnavailable("显式日历核对结果不完整。")
                        session.merge(
                            MarketCacheRecord(
                                kind="calendar", cache_key=calendar_key(result.request), payload=dump_calendar(result)
                            )
                        )
                        for day in result.days:
                            single = replace(
                                result,
                                request=CalendarRequest(result.request.exchange, day.trading_date, day.trading_date),
                                days=(day,),
                            )
                            session.merge(
                                MarketCacheRecord(
                                    kind="calendar_day",
                                    cache_key=day.trading_date.isoformat(),
                                    payload=dump_calendar(single),
                                )
                            )
                    session.commit()
            except SQLAlchemyError:
                raise StorageUnavailable("显式完整日历核对未可靠保存。") from None

    def put_history_cache(self, result: HistoryResult) -> None:
        """
        历史结果和已知字段冲突独立原子提交，覆盖不同请求时不丢弃冲突。
        """
        with self._lock:
            self._check_open()
            try:
                with Session(self._engine) as session:
                    session.merge(
                        MarketCacheRecord(
                            kind="history",
                            cache_key=history_key(result.request, result.cutoff),
                            payload=dump_history(result),
                        )
                    )
                    for bar in result.bars:
                        conflicts = tuple(
                            item
                            for item in bar.fields
                            if item.value is None and item.observations and item.reason == "字段来源冲突"
                        )
                        if not conflicts:
                            continue
                        key = history_conflict_key(bar)
                        old = session.get(MarketCacheRecord, ("history_conflict", key))
                        fields = (
                            {item.field: item for item in _read_daily_bar(json.loads(old.payload)).fields}
                            if old
                            else {}
                        )
                        fields.update((item.field, item) for item in conflicts)
                        session.merge(
                            MarketCacheRecord(
                                kind="history_conflict",
                                cache_key=key,
                                payload=json.dumps(
                                    _daily_bar(replace(bar, fields=tuple(fields.values()))), ensure_ascii=False
                                ),
                            )
                        )
                    session.commit()
            except SQLAlchemyError:
                raise StorageUnavailable("历史缓存提交失败或无法确认，请检查存储后重试。") from None

    def consume_baostock_quota(self, day: date, *, requests: int = 1) -> bool:
        """
        发起请求前可靠占用，每日五万次含失败；跨实例也以 SQL 原子限制。
        """
        if not 1 <= requests <= 50000:
            raise ValueError("BaoStock 请求占用数量须在一至五万闭区间内。")
        with self._lock:
            self._check_open()
            statement = insert(BaoStockQuotaRecord).values(day=day.isoformat(), requests=requests)
            statement = statement.on_conflict_do_update(
                index_elements=[BaoStockQuotaRecord.day],
                set_={"requests": BaoStockQuotaRecord.requests + requests},
                where=BaoStockQuotaRecord.requests + requests <= 50000,
            ).returning(BaoStockQuotaRecord.requests)
            try:
                with self._engine.begin() as connection:
                    return connection.execute(statement).scalar_one_or_none() is not None
            except SQLAlchemyError:
                raise StorageUnavailable("BaoStock 额度提交失败或无法确认，未放行来源请求。") from None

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
