"""
具名股票池及跨轮次入池快照的集中存储定义与类型化读写接口。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from sqlite3 import Connection

from pydantic import TypeAdapter

from contracts.common import Security
from contracts.runtime import ReadTx, WriteTx
from contracts.watchlists import WatchlistLifetime, WatchlistMember

from .change_tracking import ChangeRule
from .schema import SchemaComponent
from .tx import _read_conn, _write_conn

_MEMBER = TypeAdapter(WatchlistMember)


@dataclass(frozen=True)
class WatchlistRecord:
    """
    存储在 wf_watchlists 表中的具名股票池元数据记录。
    """

    watchlist_id: str
    name: str
    lifetime: WatchlistLifetime
    created_at: datetime
    updated_at: datetime


_RECORD = TypeAdapter(WatchlistRecord)


def install_watchlists_tables(conn: Connection) -> None:
    """
    在新工作台初始化事务内创建具名股票池与成员快照表。

    :param conn: 初始化事务内的底层 SQLite 连接；本函数不提交事务。
    """
    for sql in (
        "CREATE TABLE wf_watchlists (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, lifetime TEXT NOT NULL CHECK(lifetime IN ('permanent','trading_day')), data TEXT NOT NULL)",
        "CREATE TABLE wf_watchlist_members (watchlist_id TEXT NOT NULL REFERENCES wf_watchlists(id) ON DELETE CASCADE, trading_date TEXT NOT NULL, market TEXT NOT NULL, code TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(watchlist_id, trading_date, market, code))",
    ):
        conn.execute(sql)


WATCHLISTS_SCHEMA = SchemaComponent(
    name="watchlists",
    tables=("wf_watchlists", "wf_watchlist_members"),
    indexes=(),
    install=install_watchlists_tables,
    change_rules=(
        ChangeRule("wf_watchlists", ("name", "lifetime", "data"), ("watchlists",)),
        ChangeRule("wf_watchlist_members", ("data",), ("watchlists",)),
    ),
)


class WatchlistStore:
    """
    具名股票池的类型化存储访问接口；仅接收受限事务句柄，不暴露底层连接或 SQL。
    """

    def list_watchlists(self, tx: ReadTx) -> tuple[WatchlistRecord, ...]:
        """
        按创建时刻升序返回全部具名股票池元数据记录。
        """
        conn = _read_conn(tx)
        rows = conn.execute("SELECT data FROM wf_watchlists ORDER BY rowid ASC").fetchall()
        return tuple(_RECORD.validate_json(row[0]) for row in rows)

    def get_watchlist(self, tx: ReadTx, watchlist_id: str) -> WatchlistRecord | None:
        """
        按稳定标识读取单个股票池元数据记录。
        """
        conn = _read_conn(tx)
        row = conn.execute("SELECT data FROM wf_watchlists WHERE id=?", (watchlist_id,)).fetchone()
        return None if row is None else _RECORD.validate_json(row[0])

    def get_watchlist_by_name(self, tx: ReadTx, name: str) -> WatchlistRecord | None:
        """
        按唯一名称读取单个股票池元数据记录。
        """
        conn = _read_conn(tx)
        row = conn.execute("SELECT data FROM wf_watchlists WHERE name=?", (name,)).fetchone()
        return None if row is None else _RECORD.validate_json(row[0])

    def insert_watchlist(self, tx: WriteTx, record: WatchlistRecord) -> None:
        """
        写入新建的股票池元数据记录。
        """
        conn = _write_conn(tx)
        conn.execute(
            "INSERT INTO wf_watchlists VALUES(?,?,?,?)",
            (record.watchlist_id, record.name, record.lifetime, _RECORD.dump_json(record).decode("utf-8")),
        )

    def update_watchlist(self, tx: WriteTx, record: WatchlistRecord) -> None:
        """
        更新既有股票池的名称及更新时刻。
        """
        conn = _write_conn(tx)
        conn.execute(
            "UPDATE wf_watchlists SET name=?, data=? WHERE id=?",
            (record.name, _RECORD.dump_json(record).decode("utf-8"), record.watchlist_id),
        )

    def delete_watchlist(self, tx: WriteTx, watchlist_id: str) -> None:
        """
        删除指定股票池及其全部成员快照。
        """
        conn = _write_conn(tx)
        conn.execute("DELETE FROM wf_watchlists WHERE id=?", (watchlist_id,))

    def list_members(self, tx: ReadTx, watchlist_id: str, trading_date_key: str) -> tuple[WatchlistMember, ...]:
        """
        读取指定股票池在给定日期键下的全部成员快照，按市场与证券代码升序返回。
        """
        conn = _read_conn(tx)
        rows = conn.execute(
            "SELECT data FROM wf_watchlist_members WHERE watchlist_id=? AND trading_date=? ORDER BY market ASC, code ASC",
            (watchlist_id, trading_date_key),
        ).fetchall()
        return tuple(_MEMBER.validate_json(row[0]) for row in rows)

    def count_members(self, tx: ReadTx, watchlist_id: str, trading_date_key: str) -> int:
        """
        统计指定股票池在给定日期键下的成员数量。
        """
        conn = _read_conn(tx)
        row = conn.execute(
            "SELECT COUNT(*) FROM wf_watchlist_members WHERE watchlist_id=? AND trading_date=?",
            (watchlist_id, trading_date_key),
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def upsert_members(
        self,
        tx: WriteTx,
        watchlist_id: str,
        trading_date_key: str,
        members: Sequence[WatchlistMember],
    ) -> None:
        """
        批量写入或更新指定股票池与日期键下的成员快照。
        """
        if not members:
            return
        conn = _write_conn(tx)
        conn.executemany(
            "INSERT INTO wf_watchlist_members VALUES(?,?,?,?,?) "
            "ON CONFLICT(watchlist_id, trading_date, market, code) DO UPDATE SET data=excluded.data",
            (
                (
                    watchlist_id,
                    trading_date_key,
                    member.security.market,
                    member.security.code,
                    _MEMBER.dump_json(member).decode("utf-8"),
                )
                for member in members
            ),
        )

    def delete_members(
        self,
        tx: WriteTx,
        watchlist_id: str,
        trading_date_key: str,
        securities: Sequence[Security],
    ) -> None:
        """
        按市场与证券代码批量移除指定股票池与日期键下的成员快照。
        """
        if not securities:
            return
        conn = _write_conn(tx)
        conn.executemany(
            "DELETE FROM wf_watchlist_members WHERE watchlist_id=? AND trading_date=? AND market=? AND code=?",
            ((watchlist_id, trading_date_key, sec.market, sec.code) for sec in securities),
        )

    def replace_members(
        self,
        tx: WriteTx,
        watchlist_id: str,
        trading_date_key: str,
        members: Sequence[WatchlistMember],
    ) -> None:
        """
        在当前写事务内原子替换指定股票池与日期键下的全部成员快照。
        """
        conn = _write_conn(tx)
        conn.execute(
            "DELETE FROM wf_watchlist_members WHERE watchlist_id=? AND trading_date=?",
            (watchlist_id, trading_date_key),
        )
        self.upsert_members(tx, watchlist_id, trading_date_key, members)
