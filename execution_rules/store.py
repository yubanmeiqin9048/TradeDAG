"""
批次、固定计划、原单和证据的 SQLite 仓储。只加入调用方事务，不提交。
"""

from datetime import date
from sqlite3 import Connection

from pydantic import TypeAdapter

from contracts.common import Problem, Rejected
from contracts.execution import Batch, BookedFill, Order, OrderEvidence, Plan
from contracts.runtime import ReadTx, WriteTx
from storage._legacy_bridge import legacy_read_conn, legacy_write_conn


class Records[T]:
    """
    每类记录使用固定的内部表名，正文按共享合同编码；身份与正文一起提交。
    """

    def __init__(self, table: str, model: type[T]) -> None:
        self.table = table
        self.adapter = TypeAdapter(model)

    def put(self, tx: WriteTx, key: str, item: T) -> None:
        """
        按稳定身份保存当前资源。
        """
        legacy_write_conn(tx).execute(
            f"INSERT INTO {self.table}(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (key, self.adapter.dump_json(item).decode()),
        )

    def find(self, tx: ReadTx, key: str) -> T | None:
        """
        查找可缺省的资源。
        """
        row = legacy_read_conn(tx).execute(f"SELECT body FROM {self.table} WHERE id=?", (key,)).fetchone()
        return None if row is None else self.adapter.validate_json(row[0])

    def get(self, tx: ReadTx, key: str) -> T:
        """
        取得指定资源，不存在时报结构化错误。
        """
        item = self.find(tx, key)
        if item is None:
            raise Rejected(Problem("not_found", "指定的交易记录不存在"))
        return item

    def select(self, tx: ReadTx, **fields: str) -> tuple[T, ...]:
        """
        以内部调用指定的 JSON 路径过滤，保持原始插入次序。
        """
        where = " AND ".join("json_extract(body,?)=?" for _ in fields) or "1"
        args = [arg for key, value in fields.items() for arg in ("$." + key, value)]
        rows = legacy_read_conn(tx).execute(f"SELECT body FROM {self.table} WHERE {where} ORDER BY rowid", args)
        return tuple(self.adapter.validate_json(row[0]) for row in rows)


BATCHES = Records("ex_batch", Batch)
PLANS = Records("ex_plan", Plan)
ORDERS = Records("ex_order", Order)
FILLS = Records("ex_fill", BookedFill)
EVIDENCE = Records("ex_evidence", OrderEvidence)


def initialize_schema(tx: Connection) -> None:
    """
    在隔离新库的初始化事务内创建执行表和身份约束，不操作其他线的表。
    """
    for table in (BATCHES, PLANS, ORDERS, FILLS, EVIDENCE):
        tx.execute(f"CREATE TABLE IF NOT EXISTS {table.table}(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)")
    # 本库首次核验的终端账户身份；之后不同账户的会话不能读写本库原单。
    tx.execute("CREATE TABLE IF NOT EXISTS ex_account(id INTEGER PRIMARY KEY CHECK(id=1),account_id TEXT NOT NULL)")
    tx.execute("CREATE UNIQUE INDEX IF NOT EXISTS ex_one_batch ON ex_batch(json_extract(body,'$.run_id'))")
    tx.execute("CREATE UNIQUE INDEX IF NOT EXISTS ex_one_order ON ex_order(json_extract(body,'$.plan_id'))")
    tx.execute(
        "CREATE TABLE IF NOT EXISTS ex_origin(id TEXT PRIMARY KEY REFERENCES ex_order(id),day TEXT NOT NULL, external_id TEXT, UNIQUE(day,external_id))"
    )
    tx.execute(
        "CREATE TABLE IF NOT EXISTS ex_command(action TEXT,target TEXT,key TEXT,body TEXT NOT NULL,PRIMARY KEY(action,target,key))"
    )
    tx.execute("CREATE TABLE IF NOT EXISTS ex_manual_evidence(evidence_id TEXT PRIMARY KEY REFERENCES ex_evidence(id))")
    tx.execute(
        "CREATE TABLE ex_resource_rejection(order_id TEXT PRIMARY KEY REFERENCES ex_order(id),state TEXT NOT NULL)"
    )
    tx.execute(
        "CREATE TABLE IF NOT EXISTS ex_decision(batch_id TEXT REFERENCES ex_batch(id),intent_id TEXT,reason TEXT NOT NULL,basis TEXT NOT NULL,PRIMARY KEY(batch_id,intent_id))"
    )


def prune_commands(tx: WriteTx, today: date, *, exclude: str | None = None) -> None:
    """
    清理早于当日且已核清原单的历史命令收据，保留当日及未核清原单记录以支持原身份重试。

    :param tx: 调用方写事务句柄。
    :param today: 当前北京交易日，早于该日期且已核清的原单收据会被清理。
    :param exclude: 可选排除的当前原单身份，避免清理本次事务刚写入的收据。
    """
    conn = legacy_write_conn(tx)
    if exclude is None:
        conn.execute(
            "DELETE FROM ex_command WHERE target IN ("
            "SELECT o.id FROM ex_order o JOIN ex_origin g ON g.id=o.id "
            "WHERE json_extract(o.body,'$.reconciliation')='reconciled' AND g.day<?)",
            (today.isoformat(),),
        )
        return
    conn.execute(
        "DELETE FROM ex_command WHERE target<>? AND target IN ("
        "SELECT o.id FROM ex_order o JOIN ex_origin g ON g.id=o.id "
        "WHERE json_extract(o.body,'$.reconciliation')='reconciled' AND g.day<?)",
        (exclude, today.isoformat()),
    )
