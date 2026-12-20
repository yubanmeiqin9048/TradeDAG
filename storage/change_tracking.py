"""
记录并追踪工作台查询的变化主题；全部 8 类主题均通过 SQLite 触发器写入持久化版本表，仅在事务提交后发布，回滚及局部 SAVEPOINT 回滚均自动撤销。
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from sqlite3 import Connection
from typing import Literal

type ChangeTopic = Literal["plans", "orders", "runs", "account", "workflows", "formulas", "watchlists", "status"]

TOPICS: tuple[ChangeTopic, ...] = (
    "plans",
    "orders",
    "runs",
    "account",
    "workflows",
    "formulas",
    "watchlists",
    "status",
)


@dataclass(frozen=True)
class ChangeRule:
    """
    单张持久化表对应的变更主题触发规则。
    """

    table: str
    columns: tuple[str, ...]
    topics: tuple[ChangeTopic, ...]


def trigger_names_for(rules: tuple[ChangeRule, ...]) -> tuple[str, ...]:
    """
    返回给定规则集应安装的全部变更跟踪触发器名称。

    :param rules: 业务存储登记的变更规则。
    :return: 按 INSERT、UPDATE、DELETE 顺序排列的触发器名称元组。
    """
    return tuple(f"{rule.table}_change_{event}" for rule in rules for event in ("insert", "update", "delete"))


def install_change_table(conn: Connection) -> None:
    """
    在新库初始化事务内创建主题版本表并写入全部 7 类主题的初始版本 0。

    :param conn: 初始化事务内的底层 SQLite 连接。
    """
    conn.execute("CREATE TABLE wb_change_revision(topic TEXT PRIMARY KEY, value INTEGER NOT NULL)")
    conn.executemany("INSERT INTO wb_change_revision VALUES (?,0)", ((topic,) for topic in TOPICS))


def install_change_triggers(conn: Connection, rules: tuple[ChangeRule, ...]) -> None:
    """
    在全部业务表建好后，按规则集安装变更主题触发器；原值覆盖不推进版本。

    :param conn: 初始化事务内的底层 SQLite 连接。
    :param rules: 业务存储登记的变更规则集合。
    """
    for rule in rules:
        if len(rule.topics) == 1:
            where = f"topic='{rule.topics[0]}'"
        else:
            joined = ",".join(f"'{topic}'" for topic in rule.topics)
            where = f"topic IN ({joined})"
        update_condition = " OR ".join(f"NEW.{column} IS NOT OLD.{column}" for column in rule.columns)
        for event, condition in (("INSERT", "1"), ("UPDATE", update_condition), ("DELETE", "1")):
            conn.execute(
                f"CREATE TRIGGER {rule.table}_change_{event.lower()} AFTER {event} ON {rule.table} WHEN {condition} "
                f"BEGIN UPDATE wb_change_revision SET value=value+1 WHERE {where}; END"
            )


def change_revisions(conn: Connection) -> dict[ChangeTopic, int]:
    """
    返回当前事务可见的各查询主题版本。

    :param conn: 当前事务内的底层 SQLite 连接。
    :return: 主题到整数版本号的映射。
    """
    return dict(conn.execute("SELECT topic, value FROM wb_change_revision"))


@contextmanager
def track_changes(conn: Connection) -> Generator[list[ChangeTopic]]:
    """
    在单次写事务内对比事务前后的主题版本；回滚与 SAVEPOINT 局部回滚由 SQLite 原生撤销版本变化。

    :param conn: 已开启写事务的底层 SQLite 连接。
    :return: 正常退出时填充好的有序变化主题列表，供调用方在事务提交后发布。
    """
    before = change_revisions(conn)
    changed: list[ChangeTopic] = []
    yield changed
    after = change_revisions(conn)
    changed.extend(topic for topic in TOPICS if after[topic] != before[topic])
