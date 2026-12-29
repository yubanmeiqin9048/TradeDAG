from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from sqlite3 import Connection
from threading import RLock
from typing import Literal

from pydantic import TypeAdapter
from tradedag_sdk.data import (
    AuctionSession,
    CapitalChanges,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDayFacts,
    HistoricalIntraday,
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
_BUSY_TIMEOUT_MS = 5000
_SECURITY_BATCH_SIZE = 400

_CACHE_TABLES = (
    "intraday_bars",
    "daily_bars",
    "daily_bars_ranges",
    "capital_changes",
    "historical_trades",
    "historical_day_facts",
    "limit_events",
    "closing_limits",
    "dragon_boards",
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
    CREATE TABLE IF NOT EXISTS historical_day_facts (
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
        data TEXT NOT NULL,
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


def _query_by_securities[T](
    conn: sqlite3.Connection,
    table: Literal["intraday_bars", "historical_day_facts"],
    plugin_id: str,
    api_version: int,
    securities: tuple[Security, ...],
    trading_date: date,
    model: type[T],
) -> dict[Security, T]:
    day_iso = trading_date.isoformat()
    result: dict[Security, T] = {}
    for start in range(0, len(securities), _SECURITY_BATCH_SIZE):
        chunk = securities[start : start + _SECURITY_BATCH_SIZE]
        values_sql = ",".join("(?,?)" for _ in chunk)
        params: list[object] = [plugin_id, api_version]
        for sec in chunk:
            params.append(sec.market)
            params.append(sec.code)
        params.append(day_iso)
        rows = conn.execute(
            f"""
            SELECT market, code, data FROM {table}
            WHERE plugin_id=? AND api_version=?
              AND (market, code) IN (VALUES {values_sql})
              AND trading_date=?
            """,
            params,
        ).fetchall()
        for market, code, payload in rows:
            result[Security(market, code)] = load_json(model, payload)
    return result


@dataclass(frozen=True)
class StoredLimitDay:
    trading_date: date
    stamp: Stamp
    complete: bool
    events: tuple[LimitEvent, ...]


@dataclass(frozen=True)
class StoredClosingLimit:
    event: LimitEvent
    basis: LimitBasis
    stamp: Stamp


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
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get_daily_bars_range(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        start_date: date,
        end_date: date,
    ) -> HistoricalDailyBars | None:
        if start_date > end_date:
            return None
        with self._lock:
            conn = self._require_conn()
            range_rows = conn.execute(
                """
                SELECT start_date, end_date, security_name, delisted, stamp_json, stored_at
                FROM daily_bars_ranges
                WHERE plugin_id=? AND api_version=? AND market=? AND code=?
                  AND start_date <= ? AND end_date >= ?
                ORDER BY start_date ASC, end_date DESC
                """,
                (
                    plugin_id,
                    api_version,
                    security.market,
                    security.code,
                    end_date.isoformat(),
                    start_date.isoformat(),
                ),
            ).fetchall()
            if not range_rows:
                return None

            covered_end: date | None = None
            covering_meta: list[tuple[str | None, int, str, str]] = []
            for row_start_s, row_end_s, sec_name, delisted, stamp_json, stored_at in range_rows:
                row_start = date.fromisoformat(row_start_s)
                row_end = date.fromisoformat(row_end_s)
                if covered_end is None:
                    if row_start > start_date:
                        return None
                    covered_end = row_end
                    covering_meta.append((sec_name, delisted, stamp_json, stored_at))
                elif row_start <= covered_end + timedelta(days=1):
                    covered_end = max(covered_end, row_end)
                    covering_meta.append((sec_name, delisted, stamp_json, stored_at))
                else:
                    break
                if covered_end >= end_date:
                    break
            if covered_end is None or covered_end < end_date:
                return None

            latest_name, _, latest_stamp_json, _ = max(covering_meta, key=lambda item: item[3])
            delisted_flag = any(bool(item[1]) for item in covering_meta)
            bar_rows = conn.execute(
                """
                SELECT data FROM daily_bars
                WHERE plugin_id=? AND api_version=? AND market=? AND code=?
                  AND trading_date >= ? AND trading_date <= ?
                ORDER BY trading_date ASC
                """,
                (
                    plugin_id,
                    api_version,
                    security.market,
                    security.code,
                    start_date.isoformat(),
                    end_date.isoformat(),
                ),
            ).fetchall()

        bars = tuple(load_json(HistoricalDailyBar, row[0]) for row in bar_rows)
        stamp = load_json(Stamp, latest_stamp_json)
        resolved_security = Security(security.market, security.code, security.name or latest_name)
        return HistoricalDailyBars(
            security=resolved_security,
            start_date=start_date,
            end_date=end_date,
            stamp=stamp,
            bars=bars,
            delisted=delisted_flag,
        )

    def put_daily_bars_range(self, plugin_id: str, api_version: int, value: HistoricalDailyBars) -> None:
        stored_at = _now_iso()
        stamp_json = canonical_json(value.stamp)
        bar_params = [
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
        ]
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
                conn.execute(
                    """
                    INSERT INTO daily_bars_ranges (
                        plugin_id, api_version, market, code, start_date, end_date,
                        security_name, delisted, stamp_json, stored_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(plugin_id, api_version, market, code, start_date, end_date)
                    DO UPDATE SET
                        security_name=excluded.security_name,
                        delisted=excluded.delisted,
                        stamp_json=excluded.stamp_json,
                        stored_at=excluded.stored_at
                    """,
                    (
                        plugin_id,
                        api_version,
                        value.security.market,
                        value.security.code,
                        value.start_date.isoformat(),
                        value.end_date.isoformat(),
                        value.security.name,
                        int(value.delisted),
                        stamp_json,
                        stored_at,
                    ),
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
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT covered_through, data FROM capital_changes
                WHERE plugin_id=? AND api_version=? AND market=? AND code=?
                """,
                (plugin_id, api_version, security.market, security.code),
            ).fetchone()
        if row is None:
            return None
        return StoredCapitalChanges(
            value=load_json(CapitalChanges, row[1]),
            covered_through=date.fromisoformat(row[0]),
        )

    def put_capital_changes(
        self,
        plugin_id: str,
        api_version: int,
        value: CapitalChanges,
        *,
        covered_through: date,
    ) -> None:
        payload = canonical_json(value)
        stored_at = _now_iso()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO capital_changes (plugin_id, api_version, market, code, covered_through, data, stored_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id, api_version, market, code)
                DO UPDATE SET
                    covered_through=excluded.covered_through,
                    data=excluded.data,
                    stored_at=excluded.stored_at
                """,
                (
                    plugin_id,
                    api_version,
                    value.security.market,
                    value.security.code,
                    covered_through.isoformat(),
                    payload,
                    stored_at,
                ),
            )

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

    def get_historical_day_facts(
        self,
        plugin_id: str,
        api_version: int,
        securities: tuple[Security, ...],
        trading_date: date,
    ) -> dict[Security, HistoricalDayFacts]:
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        with self._lock:
            return _query_by_securities(
                self._require_conn(),
                "historical_day_facts",
                plugin_id,
                api_version,
                unique,
                trading_date,
                HistoricalDayFacts,
            )

    def put_historical_day_facts(
        self,
        plugin_id: str,
        api_version: int,
        values: Iterable[HistoricalDayFacts],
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
                    INSERT INTO historical_day_facts (
                        plugin_id, api_version, market, code, trading_date, data, stored_at
                    )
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
        unique_days = tuple(dict.fromkeys(days))
        if not unique_days:
            return {}
        placeholders = ",".join("?" for _ in unique_days)
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                f"""
                SELECT trading_date, data FROM closing_limits
                WHERE plugin_id=? AND api_version=? AND market=? AND code=?
                  AND trading_date IN ({placeholders})
                """,
                (
                    plugin_id,
                    api_version,
                    security.market,
                    security.code,
                    *(day.isoformat() for day in unique_days),
                ),
            ).fetchall()
        return {date.fromisoformat(day_s): load_json(StoredClosingLimit, payload) for day_s, payload in rows}

    def put_closing_limit(
        self,
        plugin_id: str,
        api_version: int,
        security: Security,
        value: StoredClosingLimit,
    ) -> None:
        payload = canonical_json(value)
        stored_at = _now_iso()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO closing_limits (plugin_id, api_version, market, code, trading_date, data, stored_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id, api_version, market, code, trading_date)
                DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                """,
                (
                    plugin_id,
                    api_version,
                    security.market,
                    security.code,
                    value.event.trading_date.isoformat(),
                    payload,
                    stored_at,
                ),
            )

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
                    UNION SELECT market, code FROM historical_day_facts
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
                    UNION SELECT trading_date FROM historical_day_facts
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
