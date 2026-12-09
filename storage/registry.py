"""
显式存储结构登记与统一初始化、格式校验入口；先按序建表和索引，全部表就绪后再统一安装资源版本与变更通知触发器。
"""

from __future__ import annotations

from sqlite3 import Connection

from ._legacy_bridge import LEGACY_SCHEMA_COMPONENTS
from .account import ACCOUNT_SCHEMA
from .account_state import install_resource_revision_table, install_resource_triggers, resource_trigger_names
from .change_tracking import install_change_table, install_change_triggers, trigger_names_for
from .execution import EXECUTION_SCHEMA
from .formulas import FORMULAS_SCHEMA
from .portfolio import PORTFOLIO_SCHEMA
from .schema import SchemaComponent
from .sources import SOURCES_SCHEMA
from .workflows import WORKFLOWS_SCHEMA


def _install_core_tables(conn: Connection) -> None:
    conn.execute("CREATE TABLE workbench_identity (store_id TEXT PRIMARY KEY NOT NULL)")
    install_resource_revision_table(conn)
    install_change_table(conn)


CORE_SCHEMA = SchemaComponent(
    name="core",
    tables=("workbench_identity", "wb_account_revision", "wb_change_revision"),
    indexes=(),
    install=_install_core_tables,
)

SCHEMA_COMPONENTS: tuple[SchemaComponent, ...] = (
    CORE_SCHEMA,
    FORMULAS_SCHEMA,
    SOURCES_SCHEMA,
    WORKFLOWS_SCHEMA,
    ACCOUNT_SCHEMA,
    PORTFOLIO_SCHEMA,
    EXECUTION_SCHEMA,
    *LEGACY_SCHEMA_COMPONENTS,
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
    resource = (
        name
        for component in SCHEMA_COMPONENTS
        if component.resource_triggers
        for name in resource_trigger_names(*component.resource_triggers)
    )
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
            install_resource_triggers(conn, *component.resource_triggers)
    for component in SCHEMA_COMPONENTS:
        if component.change_rules:
            install_change_triggers(conn, component.change_rules)


def verify_schema(conn: Connection) -> None:
    """
    对照显式存储登记校验目标数据库的表、显式索引与触发器完整性；缺失或存在未知结构时抛出 ValueError。

    :param conn: 待校验的 SQLite 连接。
    :raises ValueError: 实际结构与显式登记不一致时抛出。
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
    ):
        raise ValueError("数据库结构与显式存储登记不符")
