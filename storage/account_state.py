"""
账户采集的持久化资源版本；与成交、预占终结在同一事务推进。
"""

from __future__ import annotations

from sqlite3 import Connection

from contracts.runtime import ReadTx, WriteTx

from .tx import _read_conn, _write_conn

# 各业务表上使资源版本递增的触发条件；新增预占继续由最新账本扣减，无需使快照失效。
RESOURCE_TRIGGERS: dict[str, tuple[str, str]] = {
    "wb_posting": ("INSERT", "1"),
    # 部分成交由 wb_posting 插入推进版本，预占只在状态变化（消耗或释放）时推进。
    "wb_reservation": ("UPDATE", "NEW.status != OLD.status"),
    "wb_allocation": ("UPDATE", "NEW.status != OLD.status"),
    "ex_order": (
        "UPDATE",
        "json_extract(NEW.body,'$.termination') IN ('rejected','not_sent','filled','remainder_cancelled') AND NEW.body != OLD.body",
    ),
}


def install_resource_revision_table(conn: Connection) -> None:
    """
    在初始化事务内创建全局账户资源版本表并写入初始值 0。

    :param conn: 初始化事务内的底层 SQLite 连接。
    """
    conn.execute("CREATE TABLE wb_account_revision(id INTEGER PRIMARY KEY CHECK(id=1), value INTEGER NOT NULL)")
    conn.execute("INSERT INTO wb_account_revision VALUES(1,0)")


def initialize_legacy_account_tables(conn: Connection) -> None:
    """
    在初始化事务内创建尚未迁入各自业务存储的账户与外部资产表；由后续票据拆分迁移。

    :param conn: 初始化事务内的底层 SQLite 连接。
    """
    for ddl in (
        "CREATE TABLE wb_external_cash(id INTEGER PRIMARY KEY CHECK(id=1), cash TEXT NOT NULL)",
        "CREATE TABLE wb_external_lot(id TEXT PRIMARY KEY, market TEXT, code TEXT, bought TEXT, shares INTEGER NOT NULL)",
        "CREATE TABLE wb_external_fill(id TEXT PRIMARY KEY, evidence TEXT NOT NULL, allocation TEXT NOT NULL)",
        "CREATE TABLE wb_external_order(id TEXT PRIMARY KEY, amount TEXT NOT NULL, rule TEXT NOT NULL)",
        "CREATE TABLE wb_collection(id INTEGER PRIMARY KEY CHECK(id=1), baseline TEXT, covered TEXT, checked TEXT, reason TEXT)",
        "CREATE TABLE wb_reconciliation(id INTEGER PRIMARY KEY CHECK(id=1), result TEXT NOT NULL)",
        "CREATE TABLE wb_cash_sync(id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)",
        "CREATE TABLE wb_activity_seen(id TEXT PRIMARY KEY, evidence TEXT NOT NULL)",
        "CREATE TABLE wb_collection_blocker(scope TEXT, market TEXT, code TEXT, reason TEXT, PRIMARY KEY(scope,market,code))",
    ):
        conn.execute(ddl)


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


def resource_trigger_names(*tables: str) -> tuple[str, ...]:
    """
    返回给定业务表对应的资源版本触发器名称。

    :param tables: 需要安装资源版本触发器的表名。
    :return: 触发器名称元组。
    """
    return tuple(f"{table}_account_revision" for table in tables)


def install_resource_triggers(conn: Connection, *tables: str) -> None:
    """
    在全部业务表就绪后，按登记顺序为指定业务表安装资源版本触发器。

    :param conn: 初始化事务内的底层 SQLite 连接。
    :param tables: 需要安装触发器的表名，须为 wb_posting、wb_reservation、wb_allocation 或 ex_order。
    """
    for table in tables:
        event, condition = RESOURCE_TRIGGERS[table]
        conn.execute(
            f"CREATE TRIGGER {table}_account_revision AFTER {event} ON {table} "
            f"WHEN {condition} BEGIN UPDATE wb_account_revision SET value=value+1 WHERE id=1; END"
        )
