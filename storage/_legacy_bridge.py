"""
内部过渡桥接模块：在票据 #222–#230 逐域迁移期间，为尚未迁入 storage 的模块与建表函数提供同库、同事务的临时接入点。

所有过渡依赖集中在此模块以便枚举与追踪；最终收尾（#231）必须删除整个模块并确认零残留引用。
"""

from __future__ import annotations

import sqlite3

from contracts.runtime import ReadTx, WriteTx

from .change_tracking import ChangeRule
from .schema import SchemaComponent
from .tx import _read_conn, _write_conn


def legacy_read_conn(tx: ReadTx) -> sqlite3.Connection:
    """
    从当前活动只读或可写短事务中提取同一底层连接，供尚未迁移的只读 SQL 过渡复用。

    :param tx: 外层工作单元提供的活动事务句柄。
    :return: 与外层事务共享的底层 SQLite 连接；不另开连接、不形成独立事务。
    :raises TransactionError: 事务句柄无效或已结束时抛出。
    """
    return _read_conn(tx)


def legacy_write_conn(tx: WriteTx) -> sqlite3.Connection:
    """
    从当前活动写事务中提取同一底层连接，供尚未迁移的写入 SQL 过渡复用；只读事务会被运行时拒绝。

    :param tx: 外层工作单元提供的活动写事务句柄。
    :return: 与外层事务共享的底层 SQLite 连接；不另开连接、不双写、不形成独立提交。
    :raises TransactionError: 传入只读事务、无效句柄或已结束事务时抛出。
    """
    return _write_conn(tx)


def _install_legacy_workflows(conn: sqlite3.Connection) -> None:
    from scheduler.store import create_tables

    create_tables(conn)


def _install_legacy_execution(conn: sqlite3.Connection) -> None:
    from execution_rules.store import initialize_schema

    initialize_schema(conn)


LEGACY_SCHEMA_COMPONENTS: tuple[SchemaComponent, ...] = (
    SchemaComponent(
        name="legacy_workflows",
        tables=(
            "wf_workflows",
            "wf_revisions",
            "wf_entries",
            "wf_schedule_checks",
            "wf_runs",
            "wf_results",
            "wf_members",
        ),
        indexes=("wf_skips", "wf_trigger_once", "wf_one_active"),
        install=_install_legacy_workflows,
        change_rules=(
            ChangeRule("wf_workflows", ("revision", "data"), ("workflows",)),
            ChangeRule("wf_revisions", ("workflow", "data"), ("workflows",)),
            ChangeRule("wf_entries", ("name", "paused", "authorized", "config"), ("workflows",)),
            ChangeRule("wf_runs", ("data",), ("runs",)),
            ChangeRule("wf_results", ("data",), ("runs",)),
            ChangeRule("wf_schedule_checks", ("data",), ("runs",)),
        ),
    ),
    SchemaComponent(
        name="legacy_execution",
        tables=(
            "ex_batch",
            "ex_plan",
            "ex_order",
            "ex_fill",
            "ex_evidence",
            "ex_account",
            "ex_origin",
            "ex_command",
            "ex_manual_evidence",
            "ex_resource_rejection",
            "ex_decision",
        ),
        indexes=("ex_one_batch", "ex_one_order"),
        install=_install_legacy_execution,
        resource_triggers=("ex_order",),
        change_rules=(
            ChangeRule("ex_batch", ("body",), ("runs",)),
            ChangeRule("ex_plan", ("body",), ("plans",)),
            ChangeRule("ex_order", ("body",), ("orders",)),
            ChangeRule("ex_fill", ("body",), ("orders",)),
            ChangeRule("ex_evidence", ("body",), ("orders",)),
            ChangeRule("ex_account", ("account_id",), ("account",)),
        ),
    ),
)
