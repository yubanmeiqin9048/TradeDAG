from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from sqlite3 import Connection
from typing import Literal

from tradedag.kernel.tx import ReadTx, WriteTx

from .tx_runtime import (
    TOPICS,
    ChangeRule,
    install_change_table,
    install_change_triggers,
    read_conn,
    trigger_names_for,
    write_conn,
)


@dataclass(frozen=True)
class ResourceTrigger:
    """
    业务存储声明的账户资源版本推进条件。
    """

    table: str
    event: Literal["INSERT", "UPDATE", "DELETE"]
    condition: str

    @property
    def name(self) -> str:
        """
        返回初始化与格式校验共用的触发器名称。
        """
        return f"{self.table}_account_revision"


@dataclass(frozen=True)
class SchemaComponent:
    """
    单个存储域的显式结构登记项；初始化与格式校验共用同一登记声明。
    """

    name: str
    tables: tuple[str, ...]
    indexes: tuple[str, ...]
    install: Callable[[Connection], None]
    resource_triggers: tuple[ResourceTrigger, ...] = ()
    change_rules: tuple[ChangeRule, ...] = ()


def install_resource_revision_table(conn: Connection) -> None:
    """
    在初始化事务内创建全局账户资源版本表并写入初始值 0。

    :param conn: 初始化事务内的底层 SQLite 连接。
    """
    conn.execute("CREATE TABLE wb_account_revision(id INTEGER PRIMARY KEY CHECK(id=1), value INTEGER NOT NULL)")
    conn.execute("INSERT INTO wb_account_revision VALUES(1,0)")


def resource_revision(tx: ReadTx) -> int:
    """
    返回当前事务内可见的账户资源版本。

    :param tx: 调用方传入的活动只读或写事务句柄。
    :return: 当前持久化资源版本整数值。
    """
    return int(read_conn(tx).execute("SELECT value FROM wb_account_revision WHERE id=1").fetchone()[0])


def bump_resource_revision(tx: WriteTx) -> None:
    """
    在当前写事务内显式推进一次账户资源版本；随外层事务或 SAVEPOINT 同步回滚。

    :param tx: 调用方传入的活动写事务句柄。
    """
    write_conn(tx).execute("UPDATE wb_account_revision SET value=value+1 WHERE id=1")


def install_resource_triggers(conn: Connection, triggers: tuple[ResourceTrigger, ...]) -> None:
    """
    在全部业务表就绪后，按登记顺序为指定业务表安装资源版本触发器。

    :param conn: 初始化事务内的底层 SQLite 连接。
    :param triggers: 业务存储登记的资源版本推进条件。
    """
    for trigger in triggers:
        conn.execute(
            f"CREATE TRIGGER {trigger.name} AFTER {trigger.event} ON {trigger.table} "
            f"WHEN {trigger.condition} BEGIN UPDATE wb_account_revision SET value=value+1 WHERE id=1; END"
        )


def get_workbench_setting(tx: ReadTx, key: str) -> str | None:
    """
    在调用方活动只读或可写短事务内，按配置键读取 `wb_settings` 中持久化的 JSON 文本值。

    :param tx: 调用方提供的活动只读或可写短事务句柄。
    :param key: 工作台设置键名。
    :return: 找到时返回原始 JSON 文本，不存在时返回 None。
    """
    row = read_conn(tx).execute("SELECT value FROM wb_settings WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row is not None else None


def set_workbench_setting(tx: WriteTx, key: str, value: str) -> None:
    """
    在调用方活动可写短事务内，写入或更新 `wb_settings` 中持久化的 JSON 文本值。

    :param tx: 调用方提供的活动可写短事务句柄。
    :param key: 工作台设置键名。
    :param value: 序列化后的 JSON 文本值。
    """
    write_conn(tx).execute(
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


def _normalize_components(components: tuple[SchemaComponent, ...]) -> tuple[SchemaComponent, ...]:
    if any(component.name == CORE_SCHEMA.name for component in components):
        return components
    return (CORE_SCHEMA, *components)


def expected_tables(components: tuple[SchemaComponent, ...]) -> frozenset[str]:
    """
    返回显式登记中的全部用户表名集合。
    """
    ordered = _normalize_components(components)
    return frozenset(table for component in ordered for table in component.tables)


def expected_indexes(components: tuple[SchemaComponent, ...]) -> frozenset[str]:
    """
    返回显式登记中的全部显式索引名集合（不含 SQLite 自动索引）。
    """
    ordered = _normalize_components(components)
    return frozenset(index for component in ordered for index in component.indexes)


def expected_triggers(components: tuple[SchemaComponent, ...]) -> frozenset[str]:
    """
    返回显式登记中的全部资源版本与变更通知触发器名集合。
    """
    ordered = _normalize_components(components)
    resource = (trigger.name for component in ordered for trigger in component.resource_triggers)
    change = (
        name for component in ordered if component.change_rules for name in trigger_names_for(component.change_rules)
    )
    return frozenset((*resource, *change))


def install_components(conn: Connection, components: tuple[SchemaComponent, ...]) -> None:
    """
    在初始化事务内按显式登记安装全部表与索引，待所有表就绪后统一安装资源版本触发器和变更通知触发器。

    :param conn: 已处于写事务内的底层 SQLite 连接；本函数不提交事务。
    :param components: 由运行时或测试显式注入的存储域结构声明集合。
    """
    ordered = _normalize_components(components)
    for component in ordered:
        component.install(conn)
    for component in ordered:
        if component.resource_triggers:
            install_resource_triggers(conn, component.resource_triggers)
    for component in ordered:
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


@lru_cache(maxsize=16)
def _expected_schema_definitions(
    components: tuple[SchemaComponent, ...],
) -> frozenset[tuple[str, str, str, str]]:
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        install_components(conn, components)
        conn.execute("COMMIT")
        return _schema_definitions(conn)


def verify_schema(conn: Connection, components: tuple[SchemaComponent, ...]) -> None:
    """
    对照显式存储登记校验目标数据库的表、显式索引、触发器定义及核心种子行完整性；缺失或被篡改时抛出 ValueError。

    :param conn: 待校验的 SQLite 连接。
    :param components: 与初始化一致的存储域结构声明集合。
    :raises ValueError: 实际结构、定义或核心版本种子行与显式登记不一致时抛出。
    """
    ordered = _normalize_components(components)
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
        actual_tables != expected_tables(ordered)
        or actual_indexes != expected_indexes(ordered)
        or actual_triggers != expected_triggers(ordered)
        or _schema_definitions(conn) != _expected_schema_definitions(ordered)
    ):
        raise ValueError("数据库结构与显式存储登记不符")
    if conn.execute("SELECT COUNT(*) FROM wb_account_revision WHERE id=1").fetchone() != (1,) or frozenset(
        row[0] for row in conn.execute("SELECT topic FROM wb_change_revision")
    ) != frozenset(TOPICS):
        raise ValueError("数据库核心版本种子行缺失或损坏")


__all__ = [
    "CORE_SCHEMA",
    "ResourceTrigger",
    "SchemaComponent",
    "bump_resource_revision",
    "expected_indexes",
    "expected_tables",
    "expected_triggers",
    "get_workbench_setting",
    "install_components",
    "install_resource_revision_table",
    "install_resource_triggers",
    "resource_revision",
    "set_workbench_setting",
    "verify_schema",
]
