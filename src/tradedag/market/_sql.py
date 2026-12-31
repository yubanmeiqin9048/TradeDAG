from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from sqlite3 import Connection
from threading import RLock
from typing import Any, Literal

from pydantic import TypeAdapter
from tradedag_sdk.data import (
    AuctionSession,
    CapitalChanges,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDailyMoneyFlow,
    HistoricalDailyMoneyFlows,
    HistoricalIntraday,
    HistoricalOpeningAuction,
    HistoricalTrades,
    LimitBasis,
    LimitEvent,
    Stamp,
)
from tradedag_sdk.types import Security

from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.platform.db.codec import canonical_json, load_json
from tradedag.platform.db.schema import SchemaComponent
from tradedag.platform.db.tx_runtime import read_conn, write_conn

from .models import MarketHistoryCacheStatus, MarketUpdate

HISTORY_CACHE_DATABASE_NAME = "market_history_cache.sqlite3"
_CACHE_SCHEMA_VERSION = 2
_BUSY_TIMEOUT_MS = 5000
_SECURITY_BATCH_SIZE = 400
_MIN_HISTORY_DATE = date(1990, 12, 19)

_CACHE_TABLES = (
    "intraday_bars",
    "daily_bars",
    "daily_bars_ranges",
    "capital_changes",
    "historical_trades",
    "daily_money_flows",
    "daily_money_flows_ranges",
    "opening_auctions",
    "limit_events",
    "closing_limits",
    "dragon_boards",
)

_DROP_TABLES_ON_REBUILD = (
    *_CACHE_TABLES,
    "historical_day_facts",
)

_SCHEMA_DDL = (
    """
    CREATE TABLE IF NOT EXISTS intraday_bars (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS daily_bars (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS daily_bars_ranges (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        security_name TEXT,
        delisted INTEGER NOT NULL,
        stamp_json TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code, start_date, end_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS capital_changes (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        covered_through TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS historical_trades (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS daily_money_flows (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS daily_money_flows_ranges (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        stamp_json TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code, start_date, end_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS opening_auctions (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS limit_events (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        trading_date TEXT NOT NULL,
        complete INTEGER NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS closing_limits (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        market TEXT NOT NULL,
        code TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        resolvable INTEGER NOT NULL,
        data TEXT,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, market, code, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS dragon_boards (
        plugin_id TEXT NOT NULL,
        api_version INTEGER NOT NULL,
        trading_date TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, api_version, trading_date)
    )
    """,
)


@dataclass(frozen=True)
class MarketCursor:
    latest: MarketUpdate
    book: MarketUpdate | None
    sequence: int | None
    source_time: datetime | None
    auctions: dict[AuctionSession, MarketUpdate] = field(default_factory=dict)


_CURSOR = TypeAdapter(MarketCursor)


def _install_market_tables(conn: Connection) -> None:
    conn.execute("CREATE TABLE market_cursors (market TEXT, code TEXT, data TEXT NOT NULL, PRIMARY KEY(market,code))")


MARKET_SCHEMA = SchemaComponent(name="market", tables=("market_cursors",), indexes=(), install=_install_market_tables)


def cursor(tx: ReadTx, security: Security) -> MarketCursor | None:
    row = (
        read_conn(tx)
        .execute("SELECT data FROM market_cursors WHERE market=? AND code=?", (security.market, security.code))
        .fetchone()
    )
    return _CURSOR.validate_json(row[0]) if row else None


def save_cursor(tx: WriteTx, value: MarketCursor) -> None:
    security = value.latest.security
    write_conn(tx).execute(
        "INSERT INTO market_cursors VALUES (?,?,?) ON CONFLICT(market,code) DO UPDATE SET data=excluded.data",
        (security.market, security.code, _CURSOR.dump_json(value).decode("utf-8")),
    )


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _identity(security: Security) -> Security:
    return Security(security.market, security.code)


def _query_rows_by_securities(
    conn: sqlite3.Connection,
    table: Literal[
        "intraday_bars",
        "opening_auctions",
        "capital_changes",
        "daily_bars_ranges",
        "daily_bars",
        "daily_money_flows_ranges",
        "daily_money_flows",
        "closing_limits",
    ],
    columns: str,
    plugin_id: str,
    api_version: int,
    securities: tuple[Security, ...],
    *,
    trading_date: date | None = None,
    extra_where: str = "",
    extra_params: tuple[object, ...] = (),
    order_by: str = "",
) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for start in range(0, len(securities), _SECURITY_BATCH_SIZE):
        chunk = securities[start : start + _SECURITY_BATCH_SIZE]
        values_sql = ",".join("(?,?)" for _ in chunk)
        params: list[object] = [plugin_id, api_version]
        for sec in chunk:
            params.append(sec.market)
            params.append(sec.code)
        sql = (
            f"SELECT {columns} FROM {table} "
            f"WHERE plugin_id=? AND api_version=? AND (market, code) IN (VALUES {values_sql})"
        )
        if trading_date is not None:
            sql += " AND trading_date=?"
            params.append(trading_date.isoformat())
        if extra_where:
            sql += f" AND {extra_where}"
            params.extend(extra_params)
        if order_by:
            sql += f" ORDER BY {order_by}"
        rows.extend(conn.execute(sql, params).fetchall())
    return rows


def _query_by_securities[T](
    conn: sqlite3.Connection,
    table: Literal["intraday_bars", "opening_auctions"],
    plugin_id: str,
    api_version: int,
    securities: tuple[Security, ...],
    trading_date: date,
    model: type[T],
) -> dict[Security, T]:
    rows = _query_rows_by_securities(
        conn,
        table,
        "market, code, data",
        plugin_id,
        api_version,
        securities,
        trading_date=trading_date,
    )
    return {Security(market, code): load_json(model, payload) for market, code, payload in rows}


def _securities_with_earlier_rows(
    conn: sqlite3.Connection,
    table: Literal["daily_bars", "daily_money_flows"],
    plugin_id: str,
    api_version: int,
    securities: tuple[Security, ...],
    before_iso: str,
) -> set[Security]:
    found: set[Security] = set()
    for start in range(0, len(securities), _SECURITY_BATCH_SIZE):
        chunk = securities[start : start + _SECURITY_BATCH_SIZE]
        values_sql = ",".join("(?,?)" for _ in chunk)
        params: list[object] = []
        for sec in chunk:
            params.append(sec.market)
            params.append(sec.code)
        params.extend((plugin_id, api_version, before_iso))
        sql = (
            f"WITH candidates(market, code) AS (VALUES {values_sql}) "
            f"SELECT c.market, c.code FROM candidates c "
            f"WHERE EXISTS ("
            f"SELECT 1 FROM {table} b "
            f"WHERE b.plugin_id=? AND b.api_version=? "
            f"AND b.market=c.market AND b.code=c.code AND b.trading_date < ?"
            f")"
        )
        for market, code in conn.execute(sql, params).fetchall():
            found.add(Security(market, code))
    return found


def _covering_daily_range_meta(
    range_rows: list[tuple[str, str, str | None, int, str, str]],
    start_date: date,
    end_date: date,
) -> tuple[str | None, str, bool, bool] | None:
    covered_end: date | None = None
    first_start: date | None = None
    covering_meta: list[tuple[str | None, int, str, str]] = []
    for row_start_s, row_end_s, sec_name, delisted, stamp_json, stored_at in range_rows:
        row_start = date.fromisoformat(row_start_s)
        row_end = date.fromisoformat(row_end_s)
        if covered_end is None:
            if row_start > start_date:
                return None
            first_start = row_start
            covered_end = row_end
            covering_meta.append((sec_name, delisted, stamp_json, stored_at))
        elif row_start <= covered_end + timedelta(days=1):
            covered_end = max(covered_end, row_end)
            covering_meta.append((sec_name, delisted, stamp_json, stored_at))
        else:
            break
        if covered_end >= end_date:
            break
    if covered_end is None or covered_end < end_date or first_start is None:
        return None
    latest_name, _, latest_stamp_json, _ = max(covering_meta, key=lambda item: item[3])
    if latest_name is None:
        named = [item for item in covering_meta if item[0] is not None]
        if named:
            latest_name = max(named, key=lambda item: item[3])[0]
    return (
        latest_name,
        latest_stamp_json,
        any(bool(item[1]) for item in covering_meta),
        first_start <= _MIN_HISTORY_DATE,
    )


def _covering_flow_range_meta(
    range_rows: list[tuple[str, str, str, str]],
    start_date: date,
    end_date: date,
) -> tuple[str, bool] | None:
    covered_end: date | None = None
    first_start: date | None = None
    covering_meta: list[tuple[str, str]] = []
    for row_start_s, row_end_s, stamp_json, stored_at in range_rows:
        row_start = date.fromisoformat(row_start_s)
        row_end = date.fromisoformat(row_end_s)
        if covered_end is None:
            if row_start > start_date:
                return None
            first_start = row_start
            covered_end = row_end
            covering_meta.append((stamp_json, stored_at))
        elif row_start <= covered_end + timedelta(days=1):
            covered_end = max(covered_end, row_end)
            covering_meta.append((stamp_json, stored_at))
        else:
            break
        if covered_end >= end_date:
            break
    if covered_end is None or covered_end < end_date or first_start is None:
        return None
    latest_stamp_json, _ = max(covering_meta, key=lambda item: item[1])
    return latest_stamp_json, first_start <= _MIN_HISTORY_DATE


@dataclass(frozen=True)
class StoredLimitDay:
    trading_date: date
    stamp: Stamp
    complete: bool
    events: tuple[LimitEvent, ...]


@dataclass(frozen=True)
class StoredClosingLimit:
    trading_date: date
    event: LimitEvent | None = None
    basis: LimitBasis | None = None
    stamp: Stamp | None = None

    @property
    def resolvable(self) -> bool:
        return self.event is not None and self.basis is not None and self.stamp is not None


@dataclass(frozen=True)
class StoredCapitalChanges:
    value: CapitalChanges
    covered_through: date


class MarketHistoryCacheStore:
    def __init__(
        self,
        directory: Path,
        *,
        busy_timeout_ms: int = _BUSY_TIMEOUT_MS,
        synchronous: Literal["NORMAL", "OFF"] = "NORMAL",
    ) -> None:
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / HISTORY_CACHE_DATABASE_NAME
        self._lock = RLock()
        self._closed = False
        sync_mode = "OFF" if synchronous == "OFF" else "NORMAL"
        conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"PRAGMA synchronous={sync_mode}")
            conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            conn.execute("BEGIN IMMEDIATE")
            (version,) = conn.execute("PRAGMA user_version").fetchone()
            if version != _CACHE_SCHEMA_VERSION:
                for table in _DROP_TABLES_ON_REBUILD:
                    conn.execute(f"DROP TABLE IF EXISTS {table}")
                conn.execute(f"PRAGMA user_version={_CACHE_SCHEMA_VERSION}")
            for statement in _SCHEMA_DDL:
                conn.execute(statement)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()
            raise
        self._conn: sqlite3.Connection | None = conn

    def _require_conn(self) -> sqlite3.Connection:
        if self._closed or self._conn is None:
            raise RuntimeError("本地历史行情缓存库已关闭")
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def get_intraday_bars(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        trading_date: date,
    ) -> HistoricalIntraday | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT data FROM intraday_bars
                WHERE plugin_id=? AND api_version=? AND market=? AND code=? AND trading_date=?
                """,
                (plugin_id, api_version, security.market, security.code, trading_date.isoformat()),
            ).fetchone()
        return load_json(HistoricalIntraday, row[0]) if row is not None else None

    def put_intraday_bars(self, plugin_id: str, api_version: int, value: HistoricalIntraday) -> None:
        self.put_intraday_bars_many(plugin_id, api_version, (value,))

    def get_intraday_bars_many(
        self,
        plugin_id: str,
        api_version: int,
        securities: tuple[Security, ...],
        trading_date: date,
    ) -> dict[Security, HistoricalIntraday]:
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        with self._lock:
            return _query_by_securities(
                self._require_conn(),
                "intraday_bars",
                plugin_id,
                api_version,
                unique,
                trading_date,
                HistoricalIntraday,
            )

    def put_intraday_bars_many(
        self,
        plugin_id: str,
        api_version: int,
        values: Iterable[HistoricalIntraday],
    ) -> None:
        stored_at = _now_iso()
        params = [
            (
                plugin_id,
                api_version,
                item.security.market,
                item.security.code,
                item.trading_date.isoformat(),
                canonical_json(item),
                stored_at,
            )
            for item in values
        ]
        if not params:
            return
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    """
                    INSERT INTO intraday_bars (plugin_id, api_version, market, code, trading_date, data, stored_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(plugin_id, api_version, market, code, trading_date)
                    DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                    """,
                    params,
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_daily_bars_range(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        start_date: date,
        end_date: date,
    ) -> HistoricalDailyBars | None:
        ident = _identity(security)
        found = self.get_daily_bars_range_many(plugin_id, api_version, (ident,), start_date, end_date).get(ident)
        if found is None:
            return None
        if security.name and found.security.name != security.name:
            return HistoricalDailyBars(
                security=Security(security.market, security.code, security.name),
                start_date=found.start_date,
                end_date=found.end_date,
                stamp=found.stamp,
                bars=found.bars,
                delisted=found.delisted,
                exhausted_start=found.exhausted_start,
            )
        return found

    def get_daily_bars_range_many(
        self,
        plugin_id: str,
        api_version: int,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
    ) -> dict[Security, HistoricalDailyBars]:
        if start_date > end_date:
            return {}
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        start_iso = start_date.isoformat()
        end_iso = end_date.isoformat()
        with self._lock:
            conn = self._require_conn()
            range_rows = _query_rows_by_securities(
                conn,
                "daily_bars_ranges",
                "market, code, start_date, end_date, security_name, delisted, stamp_json, stored_at",
                plugin_id,
                api_version,
                unique,
                extra_where="start_date <= ? AND end_date >= ?",
                extra_params=(end_iso, start_iso),
                order_by="market ASC, code ASC, start_date ASC, end_date DESC",
            )
            if not range_rows:
                return {}
            grouped_ranges: dict[Security, list[tuple[str, str, str | None, int, str, str]]] = {}
            for market, code, r_start, r_end, sec_name, delisted, stamp_json, stored_at in range_rows:
                grouped_ranges.setdefault(Security(market, code), []).append(
                    (r_start, r_end, sec_name, delisted, stamp_json, stored_at)
                )
            covered: dict[Security, tuple[str | None, str, bool, bool]] = {}
            for sec in unique:
                sec_rows = grouped_ranges.get(sec)
                if not sec_rows:
                    continue
                meta = _covering_daily_range_meta(sec_rows, start_date, end_date)
                if meta is not None:
                    covered[sec] = meta
            if not covered:
                return {}
            bar_rows = _query_rows_by_securities(
                conn,
                "daily_bars",
                "market, code, data",
                plugin_id,
                api_version,
                tuple(covered),
                extra_where="trading_date >= ? AND trading_date <= ?",
                extra_params=(start_iso, end_iso),
                order_by="market ASC, code ASC, trading_date ASC",
            )
            has_earlier: set[Security] = set()
            if start_date > _MIN_HISTORY_DATE:
                exhausted_candidates = tuple(sec for sec, meta in covered.items() if meta[3])
                if exhausted_candidates:
                    has_earlier = _securities_with_earlier_rows(
                        conn,
                        "daily_bars",
                        plugin_id,
                        api_version,
                        exhausted_candidates,
                        start_iso,
                    )
        grouped_bars: dict[Security, list[HistoricalDailyBar]] = {sec: [] for sec in covered}
        for market, code, payload in bar_rows:
            grouped_bars[Security(market, code)].append(load_json(HistoricalDailyBar, payload))
        result: dict[Security, HistoricalDailyBars] = {}
        for sec, (latest_name, latest_stamp_json, delisted_flag, exhausted_flag) in covered.items():
            result[sec] = HistoricalDailyBars(
                security=Security(sec.market, sec.code, latest_name),
                start_date=start_date,
                end_date=end_date,
                stamp=load_json(Stamp, latest_stamp_json),
                bars=tuple(grouped_bars[sec]),
                delisted=delisted_flag,
                exhausted_start=exhausted_flag and sec not in has_earlier,
            )
        return result

    def put_daily_bars_range(self, plugin_id: str, api_version: int, value: HistoricalDailyBars) -> None:
        self.put_daily_bars_range_many(plugin_id, api_version, (value,))

    def put_daily_bars_range_many(
        self,
        plugin_id: str,
        api_version: int,
        values: Iterable[HistoricalDailyBars],
    ) -> None:
        items = tuple(values)
        if not items:
            return
        stored_at = _now_iso()
        bar_params: list[tuple[object, ...]] = []
        valid_items: list[tuple[HistoricalDailyBars, date, date, str]] = []
        for value in items:
            eff_start = min(value.start_date, _MIN_HISTORY_DATE) if value.exhausted_start else value.start_date
            eff_end = value.end_date
            if eff_start > eff_end:
                continue
            stamp_json = canonical_json(value.stamp)
            valid_items.append((value, eff_start, eff_end, stamp_json))
            bar_params.extend(
                (
                    plugin_id,
                    api_version,
                    value.security.market,
                    value.security.code,
                    bar.trading_date.isoformat(),
                    canonical_json(bar),
                    stored_at,
                )
                for bar in value.bars
            )
        if not valid_items:
            return
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if bar_params:
                    conn.executemany(
                        """
                        INSERT INTO daily_bars (plugin_id, api_version, market, code, trading_date, data, stored_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(plugin_id, api_version, market, code, trading_date)
                        DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                        """,
                        bar_params,
                    )
                for value, eff_start, eff_end, stamp_json in valid_items:
                    lower_bound = (eff_start - timedelta(days=1)).isoformat()
                    upper_bound = (eff_end + timedelta(days=1)).isoformat()
                    existing = conn.execute(
                        """
                        SELECT start_date, end_date, security_name, delisted, stored_at
                        FROM daily_bars_ranges
                        WHERE plugin_id=? AND api_version=? AND market=? AND code=?
                          AND start_date <= ? AND end_date >= ?
                        """,
                        (
                            plugin_id,
                            api_version,
                            value.security.market,
                            value.security.code,
                            upper_bound,
                            lower_bound,
                        ),
                    ).fetchall()
                    merged_start = eff_start
                    merged_end = eff_end
                    merged_delisted = bool(value.delisted)
                    merged_name = value.security.name
                    if existing:
                        merged_start = min(eff_start, *(date.fromisoformat(row[0]) for row in existing))
                        merged_end = max(eff_end, *(date.fromisoformat(row[1]) for row in existing))
                        merged_delisted = merged_delisted or any(bool(row[3]) for row in existing)
                        if merged_name is None:
                            named = [row for row in existing if row[2] is not None]
                            if named:
                                merged_name = max(named, key=lambda row: row[4])[2]
                        conn.execute(
                            """
                            DELETE FROM daily_bars_ranges
                            WHERE plugin_id=? AND api_version=? AND market=? AND code=?
                              AND start_date <= ? AND end_date >= ?
                            """,
                            (
                                plugin_id,
                                api_version,
                                value.security.market,
                                value.security.code,
                                upper_bound,
                                lower_bound,
                            ),
                        )
                    conn.execute(
                        """
                        INSERT INTO daily_bars_ranges (
                            plugin_id, api_version, market, code, start_date, end_date,
                            security_name, delisted, stamp_json, stored_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            plugin_id,
                            api_version,
                            value.security.market,
                            value.security.code,
                            merged_start.isoformat(),
                            merged_end.isoformat(),
                            merged_name,
                            int(merged_delisted),
                            stamp_json,
                            stored_at,
                        ),
                    )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_daily_money_flows_range(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        start_date: date,
        end_date: date,
    ) -> HistoricalDailyMoneyFlows | None:
        ident = _identity(security)
        return self.get_daily_money_flows_range_many(plugin_id, api_version, (ident,), start_date, end_date).get(ident)

    def get_daily_money_flows_range_many(
        self,
        plugin_id: str,
        api_version: int,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
    ) -> dict[Security, HistoricalDailyMoneyFlows]:
        if start_date > end_date:
            return {}
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        start_iso = start_date.isoformat()
        end_iso = end_date.isoformat()
        with self._lock:
            conn = self._require_conn()
            range_rows = _query_rows_by_securities(
                conn,
                "daily_money_flows_ranges",
                "market, code, start_date, end_date, stamp_json, stored_at",
                plugin_id,
                api_version,
                unique,
                extra_where="start_date <= ? AND end_date >= ?",
                extra_params=(end_iso, start_iso),
                order_by="market ASC, code ASC, start_date ASC, end_date DESC",
            )
            if not range_rows:
                return {}
            grouped_ranges: dict[Security, list[tuple[str, str, str, str]]] = {}
            for market, code, r_start, r_end, stamp_json, stored_at in range_rows:
                grouped_ranges.setdefault(Security(market, code), []).append((r_start, r_end, stamp_json, stored_at))
            covered: dict[Security, tuple[str, bool]] = {}
            for sec in unique:
                sec_rows = grouped_ranges.get(sec)
                if not sec_rows:
                    continue
                meta = _covering_flow_range_meta(sec_rows, start_date, end_date)
                if meta is not None:
                    covered[sec] = meta
            if not covered:
                return {}
            flow_rows = _query_rows_by_securities(
                conn,
                "daily_money_flows",
                "market, code, data",
                plugin_id,
                api_version,
                tuple(covered),
                extra_where="trading_date >= ? AND trading_date <= ?",
                extra_params=(start_iso, end_iso),
                order_by="market ASC, code ASC, trading_date ASC",
            )
            has_earlier: set[Security] = set()
            if start_date > _MIN_HISTORY_DATE:
                exhausted_candidates = tuple(sec for sec, meta in covered.items() if meta[1])
                if exhausted_candidates:
                    has_earlier = _securities_with_earlier_rows(
                        conn,
                        "daily_money_flows",
                        plugin_id,
                        api_version,
                        exhausted_candidates,
                        start_iso,
                    )
        grouped_flows: dict[Security, list[HistoricalDailyMoneyFlow]] = {sec: [] for sec in covered}
        for market, code, payload in flow_rows:
            grouped_flows[Security(market, code)].append(load_json(HistoricalDailyMoneyFlow, payload))
        result: dict[Security, HistoricalDailyMoneyFlows] = {}
        for sec, (latest_stamp_json, exhausted_flag) in covered.items():
            result[sec] = HistoricalDailyMoneyFlows(
                security=sec,
                start_date=start_date,
                end_date=end_date,
                stamp=load_json(Stamp, latest_stamp_json),
                flows=tuple(grouped_flows[sec]),
                exhausted_start=exhausted_flag and sec not in has_earlier,
            )
        return result

    def put_daily_money_flows_range(self, plugin_id: str, api_version: int, value: HistoricalDailyMoneyFlows) -> None:
        self.put_daily_money_flows_range_many(plugin_id, api_version, (value,))

    def put_daily_money_flows_range_many(
        self,
        plugin_id: str,
        api_version: int,
        values: Iterable[HistoricalDailyMoneyFlows],
    ) -> None:
        items = tuple(values)
        if not items:
            return
        stored_at = _now_iso()
        flow_params: list[tuple[object, ...]] = []
        valid_items: list[tuple[HistoricalDailyMoneyFlows, date, date, str]] = []
        for value in items:
            eff_start = min(value.start_date, _MIN_HISTORY_DATE) if value.exhausted_start else value.start_date
            eff_end = value.end_date
            if eff_start > eff_end:
                continue
            stamp_json = canonical_json(value.stamp)
            valid_items.append((value, eff_start, eff_end, stamp_json))
            flow_params.extend(
                (
                    plugin_id,
                    api_version,
                    value.security.market,
                    value.security.code,
                    flow.trading_date.isoformat(),
                    canonical_json(flow),
                    stored_at,
                )
                for flow in value.flows
            )
        if not valid_items:
            return
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if flow_params:
                    conn.executemany(
                        """
                        INSERT INTO daily_money_flows (
                            plugin_id, api_version, market, code, trading_date, data, stored_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(plugin_id, api_version, market, code, trading_date)
                        DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                        """,
                        flow_params,
                    )
                for value, eff_start, eff_end, stamp_json in valid_items:
                    lower_bound = (eff_start - timedelta(days=1)).isoformat()
                    upper_bound = (eff_end + timedelta(days=1)).isoformat()
                    existing = conn.execute(
                        """
                        SELECT start_date, end_date
                        FROM daily_money_flows_ranges
                        WHERE plugin_id=? AND api_version=? AND market=? AND code=?
                          AND start_date <= ? AND end_date >= ?
                        """,
                        (
                            plugin_id,
                            api_version,
                            value.security.market,
                            value.security.code,
                            upper_bound,
                            lower_bound,
                        ),
                    ).fetchall()
                    merged_start = eff_start
                    merged_end = eff_end
                    if existing:
                        merged_start = min(eff_start, *(date.fromisoformat(row[0]) for row in existing))
                        merged_end = max(eff_end, *(date.fromisoformat(row[1]) for row in existing))
                        conn.execute(
                            """
                            DELETE FROM daily_money_flows_ranges
                            WHERE plugin_id=? AND api_version=? AND market=? AND code=?
                              AND start_date <= ? AND end_date >= ?
                            """,
                            (
                                plugin_id,
                                api_version,
                                value.security.market,
                                value.security.code,
                                upper_bound,
                                lower_bound,
                            ),
                        )
                    conn.execute(
                        """
                        INSERT INTO daily_money_flows_ranges (
                            plugin_id, api_version, market, code, start_date, end_date, stamp_json, stored_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            plugin_id,
                            api_version,
                            value.security.market,
                            value.security.code,
                            merged_start.isoformat(),
                            merged_end.isoformat(),
                            stamp_json,
                            stored_at,
                        ),
                    )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_opening_auction(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        trading_date: date,
    ) -> HistoricalOpeningAuction | None:
        ident = _identity(security)
        return self.get_opening_auctions_many(plugin_id, api_version, (ident,), trading_date).get(ident)

    def get_opening_auctions_many(
        self,
        plugin_id: str,
        api_version: int,
        securities: tuple[Security, ...],
        trading_date: date,
    ) -> dict[Security, HistoricalOpeningAuction]:
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        with self._lock:
            return _query_by_securities(
                self._require_conn(),
                "opening_auctions",
                plugin_id,
                api_version,
                unique,
                trading_date,
                HistoricalOpeningAuction,
            )

    def put_opening_auctions_many(
        self,
        plugin_id: str,
        api_version: int,
        values: Iterable[HistoricalOpeningAuction],
    ) -> None:
        stored_at = _now_iso()
        params = [
            (
                plugin_id,
                api_version,
                item.security.market,
                item.security.code,
                item.trading_date.isoformat(),
                canonical_json(item),
                stored_at,
            )
            for item in values
        ]
        if not params:
            return
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    """
                    INSERT INTO opening_auctions (plugin_id, api_version, market, code, trading_date, data, stored_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(plugin_id, api_version, market, code, trading_date)
                    DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                    """,
                    params,
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_capital_changes(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
    ) -> StoredCapitalChanges | None:
        return self.get_capital_changes_many(plugin_id, api_version, (security,)).get(_identity(security))

    def get_capital_changes_many(
        self,
        plugin_id: str,
        api_version: int,
        securities: tuple[Security, ...],
    ) -> dict[Security, StoredCapitalChanges]:
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        with self._lock:
            rows = _query_rows_by_securities(
                self._require_conn(),
                "capital_changes",
                "market, code, covered_through, data",
                plugin_id,
                api_version,
                unique,
            )
        return {
            Security(market, code): StoredCapitalChanges(
                value=load_json(CapitalChanges, payload),
                covered_through=date.fromisoformat(covered_through),
            )
            for market, code, covered_through, payload in rows
        }

    def put_capital_changes(
        self,
        plugin_id: str,
        api_version: int,
        value: CapitalChanges,
        *,
        covered_through: date,
    ) -> None:
        self.put_capital_changes_many(plugin_id, api_version, (value,), covered_through=covered_through)

    def put_capital_changes_many(
        self,
        plugin_id: str,
        api_version: int,
        values: Iterable[CapitalChanges],
        *,
        covered_through: date,
    ) -> None:
        stored_at = _now_iso()
        covered_iso = covered_through.isoformat()
        params = [
            (
                plugin_id,
                api_version,
                value.security.market,
                value.security.code,
                covered_iso,
                canonical_json(value),
                stored_at,
            )
            for value in values
        ]
        if not params:
            return
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    """
                    INSERT INTO capital_changes (plugin_id, api_version, market, code, covered_through, data, stored_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(plugin_id, api_version, market, code)
                    DO UPDATE SET
                        covered_through=excluded.covered_through,
                        data=excluded.data,
                        stored_at=excluded.stored_at
                    """,
                    params,
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_historical_trades(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        trading_date: date,
    ) -> HistoricalTrades | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT data FROM historical_trades
                WHERE plugin_id=? AND api_version=? AND market=? AND code=? AND trading_date=?
                """,
                (plugin_id, api_version, security.market, security.code, trading_date.isoformat()),
            ).fetchone()
        return load_json(HistoricalTrades, row[0]) if row is not None else None

    def put_historical_trades(self, plugin_id: str, api_version: int, value: HistoricalTrades) -> None:
        payload = canonical_json(value)
        stored_at = _now_iso()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO historical_trades (plugin_id, api_version, market, code, trading_date, data, stored_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id, api_version, market, code, trading_date)
                DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                """,
                (
                    plugin_id,
                    api_version,
                    value.security.market,
                    value.security.code,
                    value.trading_date.isoformat(),
                    payload,
                    stored_at,
                ),
            )

    def get_limit_days(
        self,
        plugin_id: str,
        api_version: int,
        days: tuple[date, ...],
    ) -> dict[date, StoredLimitDay]:
        unique_days = tuple(dict.fromkeys(days))
        if not unique_days:
            return {}
        placeholders = ",".join("?" for _ in unique_days)
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                f"""
                SELECT trading_date, data FROM limit_events
                WHERE plugin_id=? AND api_version=? AND trading_date IN ({placeholders})
                """,
                (plugin_id, api_version, *(day.isoformat() for day in unique_days)),
            ).fetchall()
        return {date.fromisoformat(day_s): load_json(StoredLimitDay, payload) for day_s, payload in rows}

    def put_limit_day(self, plugin_id: str, api_version: int, value: StoredLimitDay) -> None:
        payload = canonical_json(value)
        stored_at = _now_iso()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO limit_events (plugin_id, api_version, trading_date, complete, data, stored_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id, api_version, trading_date)
                DO UPDATE SET
                    complete=excluded.complete,
                    data=excluded.data,
                    stored_at=excluded.stored_at
                """,
                (
                    plugin_id,
                    api_version,
                    value.trading_date.isoformat(),
                    int(value.complete),
                    payload,
                    stored_at,
                ),
            )

    def get_closing_limits(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        days: tuple[date, ...],
    ) -> dict[date, StoredClosingLimit]:
        ident = _identity(security)
        batch = self.get_closing_limits_many(plugin_id, api_version, (ident,), days)
        return {day: value for (sec, day), value in batch.items() if sec == ident}

    def get_closing_limits_many(
        self,
        plugin_id: str,
        api_version: int,
        securities: tuple[Security, ...],
        days: tuple[date, ...],
    ) -> dict[tuple[Security, date], StoredClosingLimit]:
        unique_secs = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        unique_days = tuple(dict.fromkeys(days))
        if not unique_secs or not unique_days:
            return {}
        placeholders = ",".join("?" for _ in unique_days)
        day_params = tuple(day.isoformat() for day in unique_days)
        with self._lock:
            rows = _query_rows_by_securities(
                self._require_conn(),
                "closing_limits",
                "market, code, trading_date, resolvable, data",
                plugin_id,
                api_version,
                unique_secs,
                extra_where=f"trading_date IN ({placeholders})",
                extra_params=day_params,
            )
        result: dict[tuple[Security, date], StoredClosingLimit] = {}
        for market, code, day_s, resolvable, payload in rows:
            sec = Security(market, code)
            day = date.fromisoformat(day_s)
            if resolvable and payload is not None:
                result[(sec, day)] = load_json(StoredClosingLimit, payload)
            else:
                result[(sec, day)] = StoredClosingLimit(trading_date=day)
        return result

    def put_closing_limit(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        value: StoredClosingLimit,
    ) -> None:
        self.put_closing_limits_many(plugin_id, api_version, ((security, value),))

    def put_closing_limits_many(
        self,
        plugin_id: str,
        api_version: int,
        items: Iterable[tuple[Security, StoredClosingLimit]],
    ) -> None:
        stored_at = _now_iso()
        params = [
            (
                plugin_id,
                api_version,
                sec.market,
                sec.code,
                value.trading_date.isoformat(),
                int(value.resolvable),
                canonical_json(value) if value.resolvable else None,
                stored_at,
            )
            for sec, value in items
        ]
        if not params:
            return
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    """
                    INSERT INTO closing_limits (
                        plugin_id, api_version, market, code, trading_date, resolvable, data, stored_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(plugin_id, api_version, market, code, trading_date)
                    DO UPDATE SET
                        resolvable=CASE
                            WHEN closing_limits.resolvable = 1 AND excluded.resolvable = 0 THEN 1
                            ELSE excluded.resolvable
                        END,
                        data=CASE
                            WHEN closing_limits.resolvable = 1 AND excluded.resolvable = 0 THEN closing_limits.data
                            ELSE excluded.data
                        END,
                        stored_at=CASE
                            WHEN closing_limits.resolvable = 1 AND excluded.resolvable = 0 THEN closing_limits.stored_at
                            ELSE excluded.stored_at
                        END
                    """,
                    params,
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_dragon_boards(
        self,
        plugin_id: str,
        api_version: int,
        days: tuple[date, ...],
    ) -> dict[date, DragonBoard]:
        unique_days = tuple(dict.fromkeys(days))
        if not unique_days:
            return {}
        placeholders = ",".join("?" for _ in unique_days)
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                f"""
                SELECT trading_date, data FROM dragon_boards
                WHERE plugin_id=? AND api_version=? AND trading_date IN ({placeholders})
                """,
                (plugin_id, api_version, *(day.isoformat() for day in unique_days)),
            ).fetchall()
        return {date.fromisoformat(day_s): load_json(DragonBoard, payload) for day_s, payload in rows}

    def put_dragon_board(self, plugin_id: str, api_version: int, value: DragonBoard) -> None:
        payload = canonical_json(value)
        stored_at = _now_iso()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO dragon_boards (plugin_id, api_version, trading_date, data, stored_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id, api_version, trading_date)
                DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                """,
                (plugin_id, api_version, value.trading_date.isoformat(), payload, stored_at),
            )

    def _disk_bytes(self) -> int:
        total = 0
        for candidate in (self.path, self.path.with_name(f"{self.path.name}-wal")):
            try:
                total += candidate.stat().st_size
            except FileNotFoundError:
                continue
        return total

    def status(self) -> MarketHistoryCacheStatus:
        with self._lock:
            conn = self._require_conn()
            (security_count,) = conn.execute(
                """
                SELECT COUNT(*) FROM (
                    SELECT market, code FROM intraday_bars
                    UNION SELECT market, code FROM daily_bars
                    UNION SELECT market, code FROM daily_bars_ranges
                    UNION SELECT market, code FROM capital_changes
                    UNION SELECT market, code FROM historical_trades
                    UNION SELECT market, code FROM daily_money_flows
                    UNION SELECT market, code FROM daily_money_flows_ranges
                    UNION SELECT market, code FROM opening_auctions
                    UNION SELECT market, code FROM closing_limits
                )
                """
            ).fetchone()
            day_count, min_day, max_day = conn.execute(
                """
                SELECT COUNT(*), MIN(trading_date), MAX(trading_date) FROM (
                    SELECT trading_date FROM intraday_bars
                    UNION SELECT trading_date FROM daily_bars
                    UNION SELECT trading_date FROM historical_trades
                    UNION SELECT trading_date FROM daily_money_flows
                    UNION SELECT trading_date FROM opening_auctions
                    UNION SELECT trading_date FROM limit_events
                    UNION SELECT trading_date FROM closing_limits
                    UNION SELECT trading_date FROM dragon_boards
                )
                """
            ).fetchone()
            size_bytes = self._disk_bytes()
        return MarketHistoryCacheStatus(
            size_bytes=size_bytes,
            security_count=int(security_count),
            day_count=int(day_count),
            min_trading_date=date.fromisoformat(min_day) if min_day is not None else None,
            max_trading_date=date.fromisoformat(max_day) if max_day is not None else None,
        )

    def clear(self) -> MarketHistoryCacheStatus:
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                for table in _CACHE_TABLES:
                    conn.execute(f"DELETE FROM {table}")
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return self.status()
