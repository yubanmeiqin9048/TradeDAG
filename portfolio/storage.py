"""
交易单元账本的独占表；金额用十进制文本保存，不在 SQLite 中做浮点聚合。
"""

from sqlite3 import Connection

from storage.account_state import install_resource_triggers


def initialize_schema(tx: Connection) -> None:
    """
    在集成方的新库初始化事务内建表，不提交或打开其他连接。
    """
    for ddl in (
        """CREATE TABLE wb_unit (
            id TEXT PRIMARY KEY, config TEXT NOT NULL, archived INTEGER NOT NULL, cash TEXT NOT NULL)""",
        """CREATE TABLE wb_lot (
            id TEXT PRIMARY KEY, unit_id TEXT NOT NULL REFERENCES wb_unit(id), market TEXT, code TEXT,
            bought TEXT, shares INTEGER, amount TEXT, fee TEXT, fill_id TEXT UNIQUE)""",
        """CREATE TABLE wb_reservation (
            id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE, plan_id TEXT NOT NULL UNIQUE, plan TEXT NOT NULL,
            unit_id TEXT NOT NULL REFERENCES wb_unit(id), market TEXT, code TEXT, cash TEXT, shares INTEGER,
            status TEXT NOT NULL)""",
        """CREATE TABLE wb_posting (
            fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES wb_reservation(order_id),
            evidence TEXT NOT NULL, fee TEXT NOT NULL, cost_removed TEXT NOT NULL)""",
        "CREATE TABLE wb_fee_rule (id INTEGER PRIMARY KEY CHECK(id=1), rule TEXT NOT NULL)",
        "CREATE TABLE wb_account (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)",
        """CREATE TABLE wb_account_baseline (id INTEGER PRIMARY KEY CHECK(id=1),
            body TEXT NOT NULL, snapshot_id TEXT NOT NULL REFERENCES wb_account(id),
            cash TEXT NOT NULL, holdings TEXT NOT NULL, reservations TEXT NOT NULL)""",
        """CREATE TABLE wb_account_resource_basis (market TEXT, code TEXT,
            snapshot TEXT NOT NULL, cash TEXT NOT NULL, holdings TEXT NOT NULL, reservations TEXT NOT NULL,
            PRIMARY KEY(market,code))""",
        # 现金差异的 market/security_code 为空串，便于与持仓差异共用主键。
        """CREATE TABLE wb_difference (
            unit_id TEXT NOT NULL REFERENCES wb_unit(id), reason_code TEXT NOT NULL, market TEXT NOT NULL,
            security_code TEXT NOT NULL, PRIMARY KEY(unit_id,reason_code,market,security_code))""",
        """CREATE TABLE wb_allocation (
            id TEXT PRIMARY KEY, body TEXT NOT NULL, status TEXT NOT NULL, confirmed_snapshot TEXT REFERENCES wb_account(id))""",
    ):
        tx.execute(ddl)
    install_resource_triggers(tx, "wb_posting", "wb_reservation", "wb_allocation")
