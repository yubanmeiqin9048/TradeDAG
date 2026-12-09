"""
账户采集的持久化资源版本；与成交、预占终结在同一事务推进。
"""

from __future__ import annotations

from sqlite3 import Connection

from contracts.runtime import ReadTx, WriteTx

from .schema import ResourceTrigger
from .tx import _read_conn, _write_conn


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
    return _read_conn(tx).execute("SELECT value FROM wb_account_revision WHERE id=1").fetchone()[0]


def bump_resource_revision(tx: WriteTx) -> None:
    """
    在当前写事务内显式推进一次账户资源版本；随外层事务或 SAVEPOINT 同步回滚。

    :param tx: 调用方传入的活动写事务句柄。
    """
    _write_conn(tx).execute("UPDATE wb_account_revision SET value=value+1 WHERE id=1")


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
