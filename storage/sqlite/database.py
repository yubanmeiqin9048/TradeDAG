"""
新 SQLite 基线的显式初始化与配置/数据库身份检查，不迁入已有现场。
"""

import hashlib
import os
import tomllib
from datetime import date
from decimal import InvalidOperation
from pathlib import Path
from uuid import uuid4

from sqlalchemy import URL, create_engine, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from contracts.configuration import ConfigurationSnapshot
from contracts.errors import StorageUnavailable
from contracts.portfolio import Ledger
from contracts.recovery import RecoveryState
from contracts.scheduler import SchedulerState
from storage.config import (
    CONFIGURATION_FILE,
    CONFIGURATION_VERSION,
    DATABASE_FILE,
    DATABASE_VERSION,
    FORMAT_ID,
    REINITIALIZE,
)
from storage.sqlite.acceptance_records import load_acceptance
from storage.sqlite.maintenance_guard import check_guard, clear_guard, write_guard
from storage.sqlite.market_records import validate_market_cache
from storage.sqlite.migrations.upgrade import read_identity
from storage.sqlite.migrations.v0001 import initialize
from storage.sqlite.models import (
    AcceptanceEvidenceRecord,
    BaoStockQuotaRecord,
    Base,
    ConfigurationRecord,
    DatabaseIdentity,
    LedgerRecord,
    MarketCacheRecord,
    PoolDayRecord,
    RecoveryRecord,
    SchedulerRecord,
    TaskRecord,
)
from storage.sqlite.records import (
    dump_configuration,
    dump_ledger,
    load_configuration,
    load_ledger,
    load_pool_day,
    load_task,
    pool_day_key,
)
from storage.sqlite.recovery_records import dump_recovery, load_recovery
from storage.sqlite.scheduler_records import dump_scheduler, load_scheduler


def _engine(path: Path) -> Engine:
    engine = create_engine(
        URL.create("sqlite", database=str(path)),
        connect_args={"timeout": 0, "check_same_thread": False},
        poolclass=NullPool,
    )
    return engine


def initialize_database(
    path: Path, configuration: ConfigurationSnapshot, ledger: Ledger, *, local_configuration: str = ""
) -> Engine:
    """
    调用方须已独占目录；仅空目录可初始化，已有文件一律保留并拒绝。
    """
    check_guard(path)
    path.mkdir(parents=True, exist_ok=True)
    if any(item.name != ".trading.lock" for item in path.iterdir()):
        raise StorageUnavailable(f"数据目录非空，不能覆盖已有文件；只有新的空目录才能初始化。{REINITIALIZE}")
    instance_id = str(uuid4())
    write_guard(path, "initialize", database_version=DATABASE_VERSION, instance_id=instance_id)
    database = path / DATABASE_FILE
    with database.open("xb"):
        pass
    engine = _engine(database)
    try:
        with engine.begin() as connection:
            initialize(connection)
            with Session(connection) as session:
                session.add(
                    DatabaseIdentity(
                        id=1,
                        format_id=FORMAT_ID,
                        database_version=DATABASE_VERSION,
                        configuration_version=CONFIGURATION_VERSION,
                        instance_id=instance_id,
                    )
                )
                session.add(
                    ConfigurationRecord(pool_id=configuration.pool_id, payload=dump_configuration(configuration))
                )
                session.add(LedgerRecord(id=1, payload=dump_ledger(ledger)))
                session.add(RecoveryRecord(id=1, payload=dump_recovery(RecoveryState())))
                session.add(SchedulerRecord(id=1, payload=dump_scheduler(SchedulerState())))
                session.flush()
        configuration_text = (
            f'format = "{FORMAT_ID}"\nconfiguration_version = {CONFIGURATION_VERSION}\n'
            f'database_version = {DATABASE_VERSION}\ninstance_id = "{instance_id}"\n'
            f"{local_configuration}"
        )
        configuration_bytes = configuration_text.replace("\n", os.linesep).encode("utf-8")
        database_bytes = database.read_bytes()
        write_guard(
            path,
            "initialize",
            database_version=DATABASE_VERSION,
            instance_id=instance_id,
            pair={
                DATABASE_FILE: {"size": len(database_bytes), "sha256": hashlib.sha256(database_bytes).hexdigest()},
                CONFIGURATION_FILE: {
                    "size": len(configuration_bytes),
                    "sha256": hashlib.sha256(configuration_bytes).hexdigest(),
                },
            },
        )
        with (path / CONFIGURATION_FILE).open("x", encoding="utf-8") as file:
            file.write(configuration_text)
            file.flush()
            os.fsync(file.fileno())
        with database.open("r+b") as file:
            os.fsync(file.fileno())
        if (path / CONFIGURATION_FILE).read_bytes() != configuration_bytes:
            raise StorageUnavailable("初始化配置文件清单不匹配，保留维护标记阻断交易。")
        read_identity(path)
        clear_guard(path)
    except (OSError, SQLAlchemyError):
        engine.dispose()
        raise StorageUnavailable(f"新库初始化未完成，已生成文件保留供核查。{REINITIALIZE}") from None
    return engine


def open_database(path: Path, *, maintenance: bool = False) -> Engine:
    """
    配置身份、数据库身份和精确新表结构均匹配才打开，不自动建库或迁移。
    """
    if not maintenance:
        check_guard(path)
    read_identity(path)
    try:
        with (path / CONFIGURATION_FILE).open("rb") as file:
            configuration = tomllib.load(file)
        if (
            configuration.get("format") != FORMAT_ID
            or type(configuration.get("configuration_version")) is not int
            or configuration["configuration_version"] != CONFIGURATION_VERSION
            or type(configuration.get("database_version")) is not int
            or configuration["database_version"] != DATABASE_VERSION
            or not isinstance(configuration.get("instance_id"), str)
            or not configuration["instance_id"]
            or not (path / DATABASE_FILE).is_file()
        ):
            raise ValueError
    except (OSError, ValueError):
        raise StorageUnavailable(f"配置或数据库缺失、格式未知或版本不匹配。{REINITIALIZE}") from None
    engine = _engine(path / DATABASE_FILE)
    try:
        with engine.connect() as connection, Session(connection) as session:
            inspector = inspect(connection)
            if set(inspector.get_table_names()) != set(Base.metadata.tables):
                raise ValueError
            for name, table in Base.metadata.tables.items():
                if {column["name"] for column in inspector.get_columns(name)} != set(table.columns.keys()):
                    raise ValueError
            identity = session.get(DatabaseIdentity, 1)
            ledger = session.get(LedgerRecord, 1)
            recovery = session.get(RecoveryRecord, 1)
            scheduler = session.get(SchedulerRecord, 1)
            if (
                connection.exec_driver_sql("PRAGMA quick_check").scalar_one() != "ok"
                or identity is None
                or identity.format_id != FORMAT_ID
                or identity.database_version != DATABASE_VERSION
                or identity.configuration_version != CONFIGURATION_VERSION
                or identity.instance_id != configuration["instance_id"]
                or ledger is None
                or recovery is None
                or scheduler is None
                or session.scalar(select(ConfigurationRecord.pool_id).limit(1)) is None
            ):
                raise ValueError
            load_ledger(ledger.payload)
            load_recovery(recovery.payload)
            load_scheduler(scheduler.payload)
            for record in session.scalars(select(ConfigurationRecord)):
                if load_configuration(record.payload).pool_id != record.pool_id:
                    raise ValueError
            for record in session.scalars(select(TaskRecord)):
                task = load_task(record.payload)
                if (
                    task.request.request_id != record.request_id
                    or task.context.operation_id != record.operation_id
                    or task.order_id != record.order_id
                    or (task.plan.plan_id if task.plan is not None else None) != record.plan_id
                ):
                    raise ValueError
            for record in session.scalars(select(PoolDayRecord)):
                day = load_pool_day(record.payload)
                if (
                    pool_day_key(day.pool_id, day.source_id) != record.pool_id
                    or day.trading_date.isoformat() != record.trading_date
                ):
                    raise ValueError
            for record in session.scalars(select(AcceptanceEvidenceRecord)):
                if load_acceptance(record.payload).evidence_id != record.evidence_id:
                    raise ValueError
            for record in session.scalars(select(MarketCacheRecord)):
                validate_market_cache(record.kind, record.cache_key, record.payload)
            for record in session.scalars(select(BaoStockQuotaRecord)):
                if (
                    date.fromisoformat(record.day).isoformat() != record.day
                    or type(record.requests) is not int
                    or not 0 <= record.requests <= 50000
                ):
                    raise ValueError
    except (ValueError, TypeError, KeyError, IndexError, InvalidOperation, SQLAlchemyError):
        engine.dispose()
        raise StorageUnavailable(f"数据库为旧格式、未知版本、已损坏或与配置身份不匹配。{REINITIALIZE}") from None
    return engine
