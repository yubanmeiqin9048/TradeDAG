"""
SQLite 存储入口；业务读写结束释放连接，仅保留无写事务的版本观察连接，不启动线程或业务动作。
"""

import json
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from hashlib import sha256
from pathlib import Path
from threading import RLock

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from contracts.configuration import ConfigurationSnapshot
from contracts.core import TaskProgress
from contracts.errors import StorageUnavailable
from contracts.market import (
    CalendarDayStatus,
    CalendarRequest,
    CalendarResult,
    DailyBar,
    HistoryResult,
    MarketCacheRecords,
)
from contracts.portfolio import Ledger
from contracts.recovery import RecoveryState
from contracts.storage import CommitOutcome, Transaction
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
        self._task_cache: dict[str, tuple[bytes, TaskProgress]] = {}
        self._market_cache: dict[tuple[str, str], tuple[str, CalendarResult | HistoryResult | DailyBar]] = {}
        self._read_connection: Connection | None = None
        self._read_version: int | None = None
        self._tasks_snapshot: tuple[TaskProgress, ...] | None = None
        self._market_snapshot: MarketCacheRecords | None = None

    @classmethod
    def _from_engine(cls, engine: Engine) -> "SQLiteStorage":
        storage = cls.__new__(cls)
        storage._engine = engine
        storage._lock = RLock()
        storage._closed = False
        storage._task_cache = {}
        storage._market_cache = {}
        storage._read_connection = None
        storage._read_version = None
        storage._tasks_snapshot = None
        storage._market_snapshot = None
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

    def _refresh_read_version(self) -> None:
        # 固定只读连接的 data_version 能识别其他连接提交，含提交回执丢失后的真实结果。
        if self._read_connection is None:
            self._read_connection = self._engine.connect()
        version = self._read_connection.exec_driver_sql("PRAGMA data_version").scalar_one()
        if version != self._read_version:
            self._tasks_snapshot = None
            self._market_snapshot = None
            self._read_version = version

    def _record_commit(self, *, market_changed: bool = False) -> None:
        # 同一目录只有一个业务写入者；本次已知提交只失效它实际修改的缓存。
        assert self._read_connection is not None
        self._read_version = self._read_connection.exec_driver_sql("PRAGMA data_version").scalar_one()
        if market_changed:
            self._market_snapshot = None

    @contextmanager
    def transaction(self) -> Generator[Transaction]:
        """
        串行创建工作单元；上下文退出回滚未提交值并释放连接。
        """
        with self._lock:
            self._check_open()
            self._refresh_read_version()
            with Session(self._engine, autoflush=False, expire_on_commit=False) as session:
                transaction = SQLiteTransaction(session)
                try:
                    yield transaction
                finally:
                    transaction.rollback()
                    if transaction.outcome == CommitOutcome.COMMITTED:
                        self._record_commit()
                        for request_id, (payload, task) in transaction.written_tasks.items():
                            self._task_cache[request_id] = (sha256(payload.encode("utf-8")).digest(), task)
                        if self._tasks_snapshot is not None and transaction.written_tasks:
                            tasks = {task.request.request_id: task for task in self._tasks_snapshot}
                            tasks.update({key: value[1] for key, value in transaction.written_tasks.items()})
                            self._tasks_snapshot = tuple(tasks.values())

    def get_task(self, request_id: str) -> TaskProgress | None:
        """
        从独立读连接返回已提交任务。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine) as session:
                record = session.scalar(select(TaskRecord).where(TaskRecord.request_id == request_id))
                return self._read_task(record) if record is not None else None

    def _read_task(self, record: TaskRecord) -> TaskProgress:
        digest = sha256(record.payload.encode("utf-8")).digest()
        cached = self._task_cache.get(record.request_id)
        if cached is None or cached[0] != digest:
            cached = (digest, load_task(record.payload))
            self._task_cache[record.request_id] = cached
        return cached[1]

    def get_operation(self, operation_id: str) -> TaskProgress | None:
        """
        通过唯一操作身份索引读取原任务，轮询不扫描其他任务的大型审计。
        """
        with self._lock:
            self._check_open()
            with Session(self._engine) as session:
                record = session.scalar(select(TaskRecord).where(TaskRecord.operation_id == operation_id))
                return self._read_task(record) if record is not None else None

    def _read_market_record(self, record: MarketCacheRecord) -> CalendarResult | HistoryResult | DailyBar:
        key = (record.kind, record.cache_key)
        cached = self._market_cache.get(key)
        if cached is None or cached[0] != record.payload:
            if record.kind in ("calendar", "calendar_day"):
                value = load_calendar(record.payload)
            elif record.kind == "history":
                value = load_history(record.payload)
            else:
                value = _read_daily_bar(json.loads(record.payload))
            cached = (record.payload, value)
            self._market_cache[key] = cached
        return cached[1]

    def read_market_cache(self) -> MarketCacheRecords:
        """
        读取独立提交的原行情证据；相同记录复用冻结合同，变化后重新解析。
        """
        with self._lock:
            self._check_open()
            self._refresh_read_version()
            if self._market_snapshot is not None:
                return self._market_snapshot
            with Session(self._engine) as session:
                records = tuple(
                    (record.kind, self._read_market_record(record))
                    for record in session.scalars(select(MarketCacheRecord))
                )
                calendars = tuple(
                    value for kind, value in records if kind == "calendar" and isinstance(value, CalendarResult)
                )
                days = tuple(
                    value.days[0]
                    for kind, value in records
                    if kind == "calendar_day" and isinstance(value, CalendarResult)
                )
                self._market_snapshot = MarketCacheRecords(
                    calendars,
                    days,
                    tuple(value for kind, value in records if kind == "history" and isinstance(value, HistoryResult)),
                    tuple(
                        value for kind, value in records if kind == "history_conflict" and isinstance(value, DailyBar)
                    ),
                )
                return self._market_snapshot

    def put_calendar_cache(self, result: CalendarResult) -> None:
        """
        独立提交请求结果与日期事实；不覆盖已知冲突，不参与交易账本事务。
        """
        with self._lock:
            self._check_open()
            self._refresh_read_version()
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
                    self._record_commit(market_changed=True)
            except SQLAlchemyError:
                raise StorageUnavailable("行情缓存提交失败或无法确认，请检查存储后重试。") from None

    def reconcile_calendar_cache(self, results: tuple[CalendarResult, ...]) -> None:
        """
        显式完整日历核对一次提交全部日期；普通刷新仍保留冲突。
        """
        with self._lock:
            self._check_open()
            self._refresh_read_version()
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
                    self._record_commit(market_changed=True)
            except SQLAlchemyError:
                raise StorageUnavailable("显式完整日历核对未可靠保存。") from None

    def put_history_cache(self, result: HistoryResult) -> None:
        """
        历史结果和已知字段冲突独立原子提交，覆盖不同请求时不丢弃冲突。
        """
        with self._lock:
            self._check_open()
            self._refresh_read_version()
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
                    self._record_commit(market_changed=True)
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
            self._refresh_read_version()
            statement = insert(BaoStockQuotaRecord).values(day=day.isoformat(), requests=requests)
            statement = statement.on_conflict_do_update(
                index_elements=[BaoStockQuotaRecord.day],
                set_={"requests": BaoStockQuotaRecord.requests + requests},
                where=BaoStockQuotaRecord.requests + requests <= 50000,
            ).returning(BaoStockQuotaRecord.requests)
            try:
                with self._engine.begin() as connection:
                    consumed = connection.execute(statement).scalar_one_or_none() is not None
                self._record_commit()
                return consumed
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

    def tasks(self) -> tuple[TaskProgress, ...]:
        """
        按首次可靠接收顺序返回任务，后续状态更新不改变队列顺序。
        """
        with self._lock:
            self._check_open()
            self._refresh_read_version()
            if self._tasks_snapshot is not None:
                return self._tasks_snapshot
            with Session(self._engine) as session:
                self._tasks_snapshot = tuple(
                    self._read_task(record)
                    for record in session.scalars(select(TaskRecord).order_by(TaskRecord.sequence))
                )
                return self._tasks_snapshot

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
                if self._read_connection is not None:
                    self._read_connection.close()
                self._engine.dispose()
                self._task_cache.clear()
                self._market_cache.clear()
                self._tasks_snapshot = None
                self._market_snapshot = None
                self._closed = True
