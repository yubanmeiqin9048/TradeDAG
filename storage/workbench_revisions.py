"""
记录并追踪工作台查询的变化主题；仅在事务提交后发布，回滚不通知。
"""

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from sqlite3 import Connection
from typing import Literal

type ChangeTopic = Literal["plans", "orders", "runs", "account", "workflows", "formulas", "status"]

TOPICS: tuple[ChangeTopic, ...] = ("plans", "orders", "runs", "account", "workflows", "formulas", "status")
REVISION_TOPICS: tuple[ChangeTopic, ...] = ("plans", "orders", "runs")

_WRITE_ACTIONS = (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE)

TABLE_TOPICS: dict[str, tuple[ChangeTopic, ...]] = {
    "wb_unit": ("account",),
    "wb_lot": ("account",),
    "wb_reservation": ("account",),
    "wb_posting": ("account",),
    "wb_fee_rule": ("account",),
    "wb_account": ("account",),
    "wb_account_baseline": ("account",),
    "wb_account_resource_basis": ("account",),
    "wb_difference": ("account",),
    "wb_allocation": ("account",),
    "wb_external_cash": ("account",),
    "wb_external_lot": ("account",),
    "wb_external_fill": ("account",),
    "wb_external_order": ("account",),
    "wb_collection": ("account", "status"),
    "wb_reconciliation": ("account", "status"),
    "wb_cash_transfer": ("account",),
    "wb_collection_blocker": ("account", "status"),
    "ex_account": ("account",),
    "wf_workflows": ("workflows",),
    "wf_revisions": ("workflows",),
    "wf_entries": ("workflows",),
    "formula_definition": ("formulas",),
    "formula_preset": ("formulas",),
}


def install_change_tracking(tx: Connection) -> None:
    """
    在全部业务表建好后的初始化事务内，按固定顺序安装查询版本表与触发器。
    """
    tx.execute("CREATE TABLE wb_change_revision(topic TEXT PRIMARY KEY, value INTEGER NOT NULL)")
    tx.executemany("INSERT INTO wb_change_revision VALUES (?,0)", ((topic,) for topic in REVISION_TOPICS))
    for table, column, topic in (
        ("ex_plan", "body", "plans"),
        ("ex_order", "body", "orders"),
        ("ex_fill", "body", "orders"),
        ("ex_evidence", "body", "orders"),
        ("ex_batch", "body", "runs"),
        ("wf_runs", "data", "runs"),
        ("wf_results", "data", "runs"),
        ("wf_schedule_checks", "data", "runs"),
    ):
        for event, condition in (("INSERT", "1"), ("UPDATE", f"NEW.{column} IS NOT OLD.{column}"), ("DELETE", "1")):
            tx.execute(
                f"CREATE TRIGGER {table}_change_{event.lower()} AFTER {event} ON {table} WHEN {condition} "
                f"BEGIN UPDATE wb_change_revision SET value=value+1 WHERE topic='{topic}'; END"
            )


def change_revisions(tx: Connection) -> dict[ChangeTopic, int]:
    """
    返回当前事务可见的各查询版本。
    """
    return dict(tx.execute("SELECT topic,value FROM wb_change_revision"))


@contextmanager
def track_changes(tx: Connection) -> Generator[list[ChangeTopic]]:
    """
    在单次写事务内收集受影响的查询主题；核心交易表依赖持久化版本触发器，其余业务表通过 SQLite 授权器捕获且要求实际改动行数大于零。

    :param tx: 已开启写事务的 SQLite 连接。
    :return: 正常退出时填充好的有序主题列表，供调用方在事务提交后发布。
    """
    before = change_revisions(tx)
    before_changes = tx.total_changes
    touched: set[ChangeTopic] = set()

    def authorizer(action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None) -> int:
        if action in _WRITE_ACTIONS and arg1 in TABLE_TOPICS:
            touched.update(TABLE_TOPICS[arg1])
        return sqlite3.SQLITE_OK

    changed: list[ChangeTopic] = []
    tx.set_authorizer(authorizer)
    try:
        yield changed
        after = change_revisions(tx)
        topics: set[ChangeTopic] = {topic for topic, revision in after.items() if revision != before[topic]}
        if tx.total_changes > before_changes:
            topics.update(touched)
        changed.extend(topic for topic in TOPICS if topic in topics)
    finally:
        tx.set_authorizer(None)
