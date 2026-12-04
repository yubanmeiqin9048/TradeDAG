"""
账户采集的持久化资源版本；与成交、预占终结在同一事务推进。
"""

from sqlite3 import Connection


def initialize_account_state(tx: Connection) -> None:
    """
    添加账户版本与采集恢复表，保留已有业务记录。
    """
    tx.execute(
        "CREATE TABLE IF NOT EXISTS wb_account_revision(id INTEGER PRIMARY KEY CHECK(id=1), value INTEGER NOT NULL)"
    )
    tx.execute("INSERT OR IGNORE INTO wb_account_revision VALUES(1,0)")
    for ddl in (
        "CREATE TABLE IF NOT EXISTS wb_external_cash(id INTEGER PRIMARY KEY CHECK(id=1), cash TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS wb_external_lot(id TEXT PRIMARY KEY, market TEXT, code TEXT, bought TEXT, shares INTEGER NOT NULL)",
        "CREATE TABLE IF NOT EXISTS wb_external_fill(id TEXT PRIMARY KEY, evidence TEXT NOT NULL, allocation TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS wb_external_order(id TEXT PRIMARY KEY, amount TEXT NOT NULL, rule TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS wb_collection(id INTEGER PRIMARY KEY CHECK(id=1), baseline TEXT, covered TEXT, checked TEXT, reason TEXT)",
        "CREATE TABLE IF NOT EXISTS wb_activity_seen(id TEXT PRIMARY KEY, evidence TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS wb_collection_blocker(scope TEXT, market TEXT, code TEXT, reason TEXT, PRIMARY KEY(scope,market,code))",
    ):
        tx.execute(ddl)


def resource_revision(tx: Connection) -> int:
    """
    返回当前事务内已提交资源变化的版本。
    """
    return tx.execute("SELECT value FROM wb_account_revision WHERE id=1").fetchone()[0]


def install_resource_triggers(tx: Connection) -> None:
    """
    仅已创建的业务表安装触发器；新增预占继续由最新账本扣减，无需使快照失效。
    """
    tables = {r[0] for r in tx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table, event, condition in (
        ("wb_posting", "INSERT", "1"),
        # 部分成交由 wb_posting 插入推进版本，预占只在状态变化（消耗或释放）时推进。
        ("wb_reservation", "UPDATE", "NEW.status != OLD.status"),
        (
            "ex_order",
            "UPDATE",
            "json_extract(NEW.body,'$.termination') IN ('rejected','not_sent','filled','remainder_cancelled') AND NEW.body != OLD.body",
        ),
    ):
        if table in tables:
            tx.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_account_revision AFTER {event} ON {table} "
                f"WHEN {condition} BEGIN UPDATE wb_account_revision SET value=value+1 WHERE id=1; END"
            )
