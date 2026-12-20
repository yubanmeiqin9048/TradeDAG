"""
显式存储结构登记与统一初始化、格式校验入口；先按序建表和索引，全部表就绪后再统一安装资源版本与变更通知触发器。
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from functools import lru_cache
from sqlite3 import Connection

from contracts.runtime import ReadTx, WriteTx

from .account import ACCOUNT_SCHEMA
from .account_state import install_resource_revision_table, install_resource_triggers
from .change_tracking import TOPICS, install_change_table, install_change_triggers, trigger_names_for
from .execution import EXECUTION_SCHEMA
from .formulas import FORMULAS_SCHEMA
from .market import MARKET_SCHEMA
from .portfolio import PORTFOLIO_SCHEMA
from .schema import SchemaComponent
from .sources import SOURCES_SCHEMA
from .tx import _read_conn, _write_conn
from .watchlists import WATCHLISTS_SCHEMA
from .workflows import WORKFLOWS_SCHEMA


def get_workbench_setting(tx: ReadTx, key: str) -> str | None:
    """
    在调用方活动只读或可写短事务内，按配置键读取 `wb_settings` 中持久化的 JSON 文本值。

    :param tx: 调用方提供的活动只读或可写短事务句柄。
    :param key: 工作台设置键名。
    :return: 找到时返回原始 JSON 文本，不存在时返回 None。
    """
    row = _read_conn(tx).execute("SELECT value FROM wb_settings WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row is not None else None


def set_workbench_setting(tx: WriteTx, key: str, value: str) -> None:
    """
    在调用方活动可写短事务内，写入或更新 `wb_settings` 中持久化的 JSON 文本值。

    :param tx: 调用方提供的活动可写短事务句柄。
    :param key: 工作台设置键名。
    :param value: 序列化后的 JSON 文本值。
    """
    _write_conn(tx).execute(
        "INSERT INTO wb_settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def _install_core_tables(conn: Connection) -> None:
    conn.execute("CREATE TABLE workbench_identity (store_id TEXT PRIMARY KEY NOT NULL)")
    conn.execute("CREATE TABLE wb_settings (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)")
    install_resource_revision_table(conn)
    install_change_table(conn)


CORE_SCHEMA = SchemaComponent(
    name="core",
    tables=("workbench_identity", "wb_settings", "wb_account_revision", "wb_change_revision"),
    indexes=(),
    install=_install_core_tables,
)

SCHEMA_COMPONENTS: tuple[SchemaComponent, ...] = (
    CORE_SCHEMA,
    FORMULAS_SCHEMA,
    SOURCES_SCHEMA,
    MARKET_SCHEMA,
    WORKFLOWS_SCHEMA,
    WATCHLISTS_SCHEMA,
    ACCOUNT_SCHEMA,
    PORTFOLIO_SCHEMA,
    EXECUTION_SCHEMA,
)


def expected_tables() -> frozenset[str]:
    """
    返回显式登记中的全部用户表名集合。
    """
    return frozenset(table for component in SCHEMA_COMPONENTS for table in component.tables)


def expected_indexes() -> frozenset[str]:
    """
    返回显式登记中的全部显式索引名集合（不含 SQLite 自动索引）。
    """
    return frozenset(index for component in SCHEMA_COMPONENTS for index in component.indexes)


def expected_triggers() -> frozenset[str]:
    """
    返回显式登记中的全部资源版本与变更通知触发器名集合。
    """
    resource = (trigger.name for component in SCHEMA_COMPONENTS for trigger in component.resource_triggers)
    change = (
        name
        for component in SCHEMA_COMPONENTS
        if component.change_rules
        for name in trigger_names_for(component.change_rules)
    )
    return frozenset((*resource, *change))


def install_all(conn: Connection) -> None:
    """
    在初始化事务内按显式登记安装全部表与索引，待所有表就绪后统一安装资源版本触发器和变更通知触发器。

    :param conn: 已处于写事务内的底层 SQLite 连接；本函数不提交事务。
    """
    for component in SCHEMA_COMPONENTS:
        component.install(conn)
    for component in SCHEMA_COMPONENTS:
        if component.resource_triggers:
            install_resource_triggers(conn, component.resource_triggers)
    for component in SCHEMA_COMPONENTS:
        if component.change_rules:
            install_change_triggers(conn, component.change_rules)


def _schema_definitions(conn: Connection) -> frozenset[tuple[str, str, str, str]]:
    return frozenset(
        (str(row[0]), str(row[1]), str(row[2]), str(row[3]))
        for row in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE type IN ('table', 'index', 'trigger') AND name NOT LIKE 'sqlite_%' AND sql IS NOT NULL"
        )
    )


@lru_cache(maxsize=1)
def _expected_schema_definitions() -> frozenset[tuple[str, str, str, str]]:
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        install_all(conn)
        conn.execute("COMMIT")
        return _schema_definitions(conn)


def verify_schema(conn: Connection) -> None:
    """
    对照显式存储登记校验目标数据库的表、显式索引、触发器定义及核心种子行完整性；缺失或被篡改时抛出 ValueError。

    :param conn: 待校验的 SQLite 连接。
    :raises ValueError: 实际结构、定义或核心版本种子行与显式登记不一致时抛出。
    """
    actual_tables = frozenset(
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    )
    actual_indexes = frozenset(
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_autoindex_%'"
        )
    )
    actual_triggers = frozenset(row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'"))
    if (
        actual_tables != expected_tables()
        or actual_indexes != expected_indexes()
        or actual_triggers != expected_triggers()
        or _schema_definitions(conn) != _expected_schema_definitions()
    ):
        raise ValueError("数据库结构与显式存储登记不符")
    if conn.execute("SELECT COUNT(*) FROM wb_account_revision WHERE id=1").fetchone() != (1,) or frozenset(
        row[0] for row in conn.execute("SELECT topic FROM wb_change_revision")
    ) != frozenset(TOPICS):
        raise ValueError("数据库核心版本种子行缺失或损坏")
