from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from sqlite3 import Connection

from pydantic import TypeAdapter
from tradedag_sdk.types import Security

from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.platform.db.schema import SchemaComponent
from tradedag.platform.db.tx_runtime import ChangeRule, read_conn, write_conn

from .models import WatchlistLifetime, WatchlistMember

_MEMBER = TypeAdapter(WatchlistMember)


@dataclass(frozen=True)
class WatchlistRecord:
    watchlist_id: str
    name: str
    lifetime: WatchlistLifetime
    created_at: datetime
    updated_at: datetime


_RECORD = TypeAdapter(WatchlistRecord)


def _install_watchlists_tables(conn: Connection) -> None:
    for sql in (
        "CREATE TABLE wf_watchlists (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, lifetime TEXT NOT NULL CHECK(lifetime IN ('permanent','trading_day')), data TEXT NOT NULL)",
        "CREATE TABLE wf_watchlist_members (watchlist_id TEXT NOT NULL REFERENCES wf_watchlists(id) ON DELETE CASCADE, trading_date TEXT NOT NULL, market TEXT NOT NULL, code TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(watchlist_id, trading_date, market, code))",
    ):
        conn.execute(sql)


WATCHLISTS_SCHEMA = SchemaComponent(
    name="watchlists",
    tables=("wf_watchlists", "wf_watchlist_members"),
    indexes=(),
    install=_install_watchlists_tables,
    change_rules=(
        ChangeRule("wf_watchlists", ("name", "lifetime", "data"), ("watchlists",)),
        ChangeRule("wf_watchlist_members", ("data",), ("watchlists",)),
    ),
)


class WatchlistStore:
    def list_watchlists(self, tx: ReadTx) -> tuple[WatchlistRecord, ...]:
        conn = read_conn(tx)
        rows = conn.execute("SELECT data FROM wf_watchlists ORDER BY rowid ASC").fetchall()
        return tuple(_RECORD.validate_json(row[0]) for row in rows)

    def get_watchlist(self, tx: ReadTx, watchlist_id: str) -> WatchlistRecord | None:
        conn = read_conn(tx)
        row = conn.execute("SELECT data FROM wf_watchlists WHERE id=?", (watchlist_id,)).fetchone()
        return None if row is None else _RECORD.validate_json(row[0])

    def get_watchlist_by_name(self, tx: ReadTx, name: str) -> WatchlistRecord | None:
        conn = read_conn(tx)
        row = conn.execute("SELECT data FROM wf_watchlists WHERE name=?", (name,)).fetchone()
        return None if row is None else _RECORD.validate_json(row[0])

    def insert_watchlist(self, tx: WriteTx, record: WatchlistRecord) -> None:
        conn = write_conn(tx)
        conn.execute(
            "INSERT INTO wf_watchlists VALUES(?,?,?,?)",
            (record.watchlist_id, record.name, record.lifetime, _RECORD.dump_json(record).decode("utf-8")),
        )

    def update_watchlist(self, tx: WriteTx, record: WatchlistRecord) -> None:
        conn = write_conn(tx)
        conn.execute(
            "UPDATE wf_watchlists SET name=?, data=? WHERE id=?",
            (record.name, _RECORD.dump_json(record).decode("utf-8"), record.watchlist_id),
        )

    def delete_watchlist(self, tx: WriteTx, watchlist_id: str) -> None:
        conn = write_conn(tx)
        conn.execute("DELETE FROM wf_watchlists WHERE id=?", (watchlist_id,))

    def list_members(self, tx: ReadTx, watchlist_id: str, trading_date_key: str) -> tuple[WatchlistMember, ...]:
        conn = read_conn(tx)
        rows = conn.execute(
            "SELECT data FROM wf_watchlist_members WHERE watchlist_id=? AND trading_date=? ORDER BY market ASC, code ASC",
            (watchlist_id, trading_date_key),
        ).fetchall()
        return tuple(_MEMBER.validate_json(row[0]) for row in rows)

    def count_members(self, tx: ReadTx, watchlist_id: str, trading_date_key: str) -> int:
        conn = read_conn(tx)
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
        if not members:
            return
        conn = write_conn(tx)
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
        if not securities:
            return
        conn = write_conn(tx)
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
        conn = write_conn(tx)
        conn.execute(
            "DELETE FROM wf_watchlist_members WHERE watchlist_id=? AND trading_date=?",
            (watchlist_id, trading_date_key),
        )
        self.upsert_members(tx, watchlist_id, trading_date_key, members)
