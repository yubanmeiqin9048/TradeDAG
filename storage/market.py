"""
每个证券仅保留最近的行情判断和去重依据，交由消费方在同一短事务提交。
"""

from dataclasses import dataclass, field
from datetime import datetime
from sqlite3 import Connection

from pydantic import TypeAdapter

from contracts.common import Security
from contracts.data import AuctionSession, MarketUpdate
from contracts.runtime import ReadTx, WriteTx

from .schema import SchemaComponent
from .tx import _read_conn, _write_conn


@dataclass(frozen=True)
class MarketCursor:
    """
    最近采集结果与有效盘口分开保存，中断及缺失不覆盖原先的市场时间和序号。
    """

    latest: MarketUpdate
    book: MarketUpdate | None
    sequence: int | None
    source_time: datetime | None
    auctions: dict[AuctionSession, MarketUpdate] = field(default_factory=dict)


_CURSOR = TypeAdapter(MarketCursor)


def _install(conn: Connection) -> None:
    conn.execute("CREATE TABLE market_cursors (market TEXT, code TEXT, data TEXT NOT NULL, PRIMARY KEY(market,code))")


MARKET_SCHEMA = SchemaComponent(name="market", tables=("market_cursors",), indexes=(), install=_install)


def cursor(tx: ReadTx, security: Security) -> MarketCursor | None:
    """
    在当前事务内读取最近一次判断。
    """
    row = (
        _read_conn(tx)
        .execute("SELECT data FROM market_cursors WHERE market=? AND code=?", (security.market, security.code))
        .fetchone()
    )
    return _CURSOR.validate_json(row[0]) if row else None


def save_cursor(tx: WriteTx, value: MarketCursor) -> None:
    """
    在消费方事务内固定本次判断和后续去重所需事实。
    """
    security = value.latest.security
    _write_conn(tx).execute(
        "INSERT INTO market_cursors VALUES (?,?,?) ON CONFLICT(market,code) DO UPDATE SET data=excluded.data",
        (security.market, security.code, _CURSOR.dump_json(value).decode("utf-8")),
    )
