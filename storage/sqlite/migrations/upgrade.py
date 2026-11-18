"""
仅支持新框架 DB8→DB9→DB10→两类 DB11→DB12 的显式转换，不引用旧 Alembic 链。
"""

import json
import sqlite3
import tomllib
from contextlib import closing
from datetime import date
from decimal import InvalidOperation
from pathlib import Path
from typing import Any

from contracts.errors import StorageUnavailable
from contracts.scheduler import SchedulerState
from storage.config import CONFIGURATION_VERSION, DATABASE_FILE, DATABASE_VERSION, FORMAT_ID, REINITIALIZE
from storage.sqlite.acceptance_records import dump_acceptance, load_acceptance
from storage.sqlite.market_records import validate_market_cache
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

SUPPORTED_VERSIONS = (8, 9, 10, 11, 12)
COMMON_TABLES = {
    "database_identity": {"id", "format_id", "database_version", "configuration_version", "instance_id"},
    "configurations": {"pool_id", "payload"},
    "tasks": {"sequence", "request_id", "operation_id", "plan_id", "order_id", "payload"},
    "ledger": {"id", "payload"},
    "recovery": {"id", "payload"},
    "pool_days": {"pool_id", "trading_date", "payload"},
    "acceptance_evidence": {"evidence_id", "payload"},
}
CACHE_TABLES = {
    "market_cache": {"kind", "cache_key", "payload"},
    "baostock_quota": {"day", "requests"},
}
SCHEDULER_TABLES = {"scheduler": {"id", "payload"}}
VERSION_TABLES = {
    8: COMMON_TABLES,
    9: COMMON_TABLES | CACHE_TABLES,
    10: COMMON_TABLES | CACHE_TABLES,
    11: COMMON_TABLES | CACHE_TABLES,
    12: COMMON_TABLES | CACHE_TABLES | SCHEDULER_TABLES,
}
PRIMARY_KEYS = {
    "database_identity": ("id",),
    "configurations": ("pool_id",),
    "tasks": ("sequence",),
    "ledger": ("id",),
    "recovery": ("id",),
    "pool_days": ("pool_id", "trading_date"),
    "acceptance_evidence": ("evidence_id",),
    "market_cache": ("kind", "cache_key"),
    "baostock_quota": ("day",),
    "scheduler": ("id",),
}
RECOVERY_KEYS = {
    "account_id",
    "authorization",
    "boundary",
    "quantities",
    "system_fills",
    "external_fills",
    "unresolved_stocks",
    "observations",
    "audits",
    "sources",
    "query_scopes",
}


def _configuration_payload(value: Any, version: int) -> list[Any]:
    length = 9 if version in (8, 9) else 11
    if not isinstance(value, list) or len(value) not in ({length, 12, 13} if version == 12 else {length}):
        raise ValueError("配置记录与声明版本不匹配。")
    converted = value + [None, []] if length == 9 else value
    if json.loads(dump_configuration(load_configuration(json.dumps(converted)))) != converted:
        raise ValueError("配置嵌套字段或历史记录不匹配。")
    return converted


def _task_payload(value: Any, version: int) -> list[Any]:
    old = version in (8, 9)
    if (
        not isinstance(value, list)
        or len(value) != (15 if old else 20)
        or not isinstance(value[0], list)
        or len(value[0]) not in ({6} if old else {7, 8} if version == 12 else {7})
    ):
        raise ValueError("任务或请求记录与声明版本不匹配。")
    value[2] = _configuration_payload(value[2], version)
    if old:
        value[0].append(None)
        value += [None, None, None, False, None]
    if json.loads(dump_task(load_task(json.dumps(value)))) != value:
        raise ValueError("任务计划、查询、撤单或成交嵌套字段不匹配。")
    return value


def _recovery_payload(value: Any, version: int) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != RECOVERY_KEYS | ({"recovery_version"} if version >= 11 else set()):
        raise ValueError("恢复字段集合与声明版本不匹配。")
    sides = value["authorization"]
    if not isinstance(sides, list) or len(sides) != 2:
        raise ValueError("双侧授权字段不完整。")
    for side in sides:
        if (
            not isinstance(side, list)
            or len(side) != 3
            or type(side[0]) is not bool
            or type(side[1]) is not int
            or side[1] < 0
            or not isinstance(side[2], list)
            or any(
                not isinstance(pair, list)
                or len(pair) != 2
                or not isinstance(pair[0], str)
                or type(pair[1]) is not int
                or pair[1] < 0
                for pair in side[2]
            )
        ):
            raise ValueError("授权开关、代次或确认范围无效。")
    if version < 11:
        for source in value["sources"]:
            if not isinstance(source, list) or len(source) != 8:
                raise ValueError("旧新格式恢复来源字段不完整。")
            for difference in source[5]:
                if not isinstance(difference, list) or len(difference) != 4:
                    raise ValueError("旧新格式恢复差异字段不完整。")
                difference += [None, None, None]
            source += [value["account_id"], ""]
        value["recovery_version"] = 2
    elif type(value["recovery_version"]) is not int or value["recovery_version"] != 2:
        raise ValueError("恢复版本与声明格式不匹配。")
    if json.loads(dump_recovery(load_recovery(json.dumps(value)))) != value:
        raise ValueError("恢复边界、观察、坏证据或来源嵌套字段不匹配。")
    return value


def _validate_records(connection: sqlite3.Connection, version: int, *, scheduler: bool) -> None:
    configurations = connection.execute("SELECT pool_id,payload FROM configurations").fetchall()
    if not configurations:
        raise ValueError
    for pool_id, payload in configurations:
        value = _configuration_payload(json.loads(payload), version)
        if load_configuration(json.dumps(value)).pool_id != pool_id:
            raise ValueError
    for request_id, operation_id, plan_id, order_id, payload in connection.execute(
        "SELECT request_id,operation_id,plan_id,order_id,payload FROM tasks"
    ):
        task = load_task(json.dumps(_task_payload(json.loads(payload), version)))
        if (
            task.request.request_id != request_id
            or task.context.operation_id != operation_id
            or task.order_id != order_id
            or (task.plan.plan_id if task.plan else None) != plan_id
        ):
            raise ValueError
    ledgers = connection.execute("SELECT id,payload FROM ledger").fetchall()
    recoveries = connection.execute("SELECT id,payload FROM recovery").fetchall()
    if len(ledgers) != 1 or ledgers[0][0] != 1 or len(recoveries) != 1 or recoveries[0][0] != 1:
        raise ValueError
    ledger = json.loads(ledgers[0][1])
    if json.loads(dump_ledger(load_ledger(json.dumps(ledger)))) != ledger:
        raise ValueError
    # 两种并行 DB11 只能各含一项新增合同；同时含有两项必须声明 DB12。
    recovery_version = 10 if version == 11 and scheduler else version
    _recovery_payload(json.loads(recoveries[0][1]), recovery_version)
    if scheduler:
        schedulers = connection.execute("SELECT id,payload FROM scheduler").fetchall()
        if len(schedulers) != 1 or schedulers[0][0] != 1:
            raise ValueError
        payload = json.loads(schedulers[0][1])
        if json.loads(dump_scheduler(load_scheduler(json.dumps(payload)))) != payload:
            raise ValueError("调度暂停、轮次或审计嵌套字段不匹配。")
    for pool_id, trading_date, payload in connection.execute("SELECT pool_id,trading_date,payload FROM pool_days"):
        day = load_pool_day(payload)
        if (
            pool_day_key(day.pool_id, day.source_id) != pool_id
            or day.trading_date.isoformat() != trading_date
            or day.source_id is not None
            and any(
                batch is not None
                and (batch.pool_id, batch.source_id, batch.trading_date)
                != (day.pool_id, day.source_id, day.trading_date)
                for batch in (day.batch, day.latest)
            )
            or json.loads(dump_pool_day(day)) != json.loads(payload)
        ):
            raise ValueError
    for evidence_id, payload in connection.execute("SELECT evidence_id,payload FROM acceptance_evidence"):
        evidence = load_acceptance(payload)
        if evidence.evidence_id != evidence_id or json.loads(dump_acceptance(evidence)) != json.loads(payload):
            raise ValueError
    if version >= 9:
        for kind, key, payload in connection.execute("SELECT kind,cache_key,payload FROM market_cache"):
            validate_market_cache(kind, key, payload)
        for day, requests in connection.execute("SELECT day,requests FROM baostock_quota"):
            if date.fromisoformat(day).isoformat() != day or type(requests) is not int or not 0 <= requests <= 50000:
                raise ValueError


def read_identity(directory: Path) -> tuple[int, str]:
    """
    验证新格式精确版本、配置实例配对、表列及 SQLite 完整性；不修改现场。
    """
    try:
        config = tomllib.loads((directory / "config.toml").read_text(encoding="utf-8"))
        version = config["database_version"]
        if (
            config["format"] != FORMAT_ID
            or type(version) is not int
            or version not in SUPPORTED_VERSIONS
            or type(config["configuration_version"]) is not int
            or config["configuration_version"] != CONFIGURATION_VERSION
            or not isinstance(config["instance_id"], str)
            or not config["instance_id"]
            or not (directory / DATABASE_FILE).is_file()
        ):
            raise ValueError
        with closing(sqlite3.connect((directory / DATABASE_FILE).as_uri() + "?mode=ro", uri=True)) as connection:
            if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError
            identity = connection.execute(
                "SELECT id,format_id,database_version,configuration_version,instance_id FROM database_identity"
            ).fetchall()
            if identity != [(1, FORMAT_ID, version, CONFIGURATION_VERSION, config["instance_id"])]:
                raise ValueError
            actual = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            scheduler = "scheduler" in actual
            expected = VERSION_TABLES[version]
            if version == 11 and scheduler:
                expected = expected | SCHEDULER_TABLES
            if actual != set(expected):
                raise ValueError
            for name in expected:
                columns = connection.execute(f'PRAGMA table_info("{name}")').fetchall()
                if {row[1] for row in columns} != expected[name]:
                    raise ValueError
                for _, column, column_type, required, default, primary in columns:
                    expected_type = (
                        "TEXT"
                        if column == "payload"
                        else "INTEGER"
                        if column in ("id", "sequence", "database_version", "configuration_version", "requests")
                        else "VARCHAR"
                    )
                    expected_primary = PRIMARY_KEYS[name].index(column) + 1 if column in PRIMARY_KEYS[name] else 0
                    if (column_type, required, default, primary) != (
                        expected_type,
                        int(name != "tasks" or column not in ("plan_id", "order_id")),
                        None,
                        expected_primary,
                    ):
                        raise ValueError("列类型、空值或主键合同不匹配。")
                if name == "tasks":
                    unique = {
                        tuple(item[2] for item in connection.execute(f'PRAGMA index_info("{index[1]}")'))
                        for index in connection.execute('PRAGMA index_list("tasks")')
                        if index[2] and not index[4]
                    }
                    if unique != {("request_id",), ("operation_id",), ("plan_id",), ("order_id",)}:
                        raise ValueError("任务防重唯一键合同不匹配。")
            _validate_records(connection, version, scheduler=scheduler)
        return version, config["instance_id"]
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, InvalidOperation, sqlite3.Error):
        raise StorageUnavailable(
            f"新格式版本、表结构、完整性或配置实例不匹配；仅支持 DB8→9→10→两类11→12。{REINITIALIZE}"
        ) from None


def upgrade_database(directory: Path) -> None:
    """
    调用方须已停机独占、保护并备份；逐版本转换记录，缺失历史时间保留为空。
    """
    version, _ = read_identity(directory)
    with closing(sqlite3.connect(directory / DATABASE_FILE)) as connection, connection:
        scheduler = (
            connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='scheduler'").fetchone()
            is not None
        )
        if version == 8:
            connection.execute(
                "CREATE TABLE market_cache (kind VARCHAR NOT NULL, cache_key VARCHAR NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (kind, cache_key))"
            )
            connection.execute(
                "CREATE TABLE baostock_quota (day VARCHAR NOT NULL PRIMARY KEY, requests INTEGER NOT NULL)"
            )
            version = 9
        if version == 9:
            for pool_id, payload in connection.execute("SELECT pool_id,payload FROM configurations").fetchall():
                config = _configuration_payload(json.loads(payload), version)
                connection.execute(
                    "UPDATE configurations SET payload=? WHERE pool_id=?",
                    (json.dumps(config, ensure_ascii=False), pool_id),
                )
            for sequence, payload in connection.execute("SELECT sequence,payload FROM tasks").fetchall():
                task = _task_payload(json.loads(payload), version)
                connection.execute(
                    "UPDATE tasks SET payload=? WHERE sequence=?", (json.dumps(task, ensure_ascii=False), sequence)
                )
            version = 10
        if version == 10 or version == 11 and scheduler:
            payload = connection.execute("SELECT payload FROM recovery WHERE id=1").fetchone()[0]
            recovery = _recovery_payload(json.loads(payload), 10)
            connection.execute("UPDATE recovery SET payload=? WHERE id=1", (json.dumps(recovery, ensure_ascii=False),))
        if not scheduler:
            connection.execute("CREATE TABLE scheduler (id INTEGER NOT NULL PRIMARY KEY, payload TEXT NOT NULL)")
            connection.execute("INSERT INTO scheduler (id,payload) VALUES (1,?)", (dump_scheduler(SchedulerState()),))
        connection.execute("UPDATE database_identity SET database_version=? WHERE id=1", (DATABASE_VERSION,))
    config_path = directory / "config.toml"
    text = config_path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == "database_version":
            lines[index] = f"database_version = {DATABASE_VERSION}\n"
            break
    config_path.write_text("".join(lines), encoding="utf-8")
