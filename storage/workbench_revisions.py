"""
记录工作台查询的变化版本；版本和业务数据一同提交或回滚。
"""

from sqlite3 import Connection
from typing import Literal

type ChangeTopic = Literal["plans", "orders", "runs"]

TOPICS: tuple[ChangeTopic, ...] = ("plans", "orders", "runs")


def install_change_tracking(tx: Connection) -> None:
    """
    为已安装的业务表添加版本触发器；不改写现有计划、原单及轮次。
    """
    tx.execute("CREATE TABLE IF NOT EXISTS wb_change_revision(topic TEXT PRIMARY KEY, value INTEGER NOT NULL)")
    tx.executemany("INSERT OR IGNORE INTO wb_change_revision VALUES (?,0)", ((topic,) for topic in TOPICS))
    tables = {row[0] for row in tx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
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
        if table not in tables:
            continue
        for event, condition in (("INSERT", "1"), ("UPDATE", f"NEW.{column} IS NOT OLD.{column}"), ("DELETE", "1")):
            tx.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_change_{event.lower()} AFTER {event} ON {table} WHEN {condition} "
                f"BEGIN UPDATE wb_change_revision SET value=value+1 WHERE topic='{topic}'; END"
            )


def change_revisions(tx: Connection) -> dict[ChangeTopic, int]:
    """
    返回当前事务可见的各查询版本。
    """
    return dict(tx.execute("SELECT topic,value FROM wb_change_revision"))
