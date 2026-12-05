"""
记录工作台查询的变化版本；版本和业务数据一同提交或回滚。
"""

from sqlite3 import Connection
from typing import Literal

type ChangeTopic = Literal["plans", "orders", "runs"]

TOPICS: tuple[ChangeTopic, ...] = ("plans", "orders", "runs")


def install_change_tracking(tx: Connection) -> None:
    """
    在全部业务表建好后的初始化事务内，按固定顺序安装查询版本表与触发器。
    """
    tx.execute("CREATE TABLE wb_change_revision(topic TEXT PRIMARY KEY, value INTEGER NOT NULL)")
    tx.executemany("INSERT INTO wb_change_revision VALUES (?,0)", ((topic,) for topic in TOPICS))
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
