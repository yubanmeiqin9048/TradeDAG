from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import TypeAdapter
from tradedag_sdk.types import Security

from tradedag.advice.models import AdviceProgress, CachedAdviceSnapshot
from tradedag.platform.db.cluster import SOURCE_HISTORY_DATABASE_NAME

from .models import CachedSourceSnapshot, Publication

_PUBLICATION = TypeAdapter(Publication)
_MEMBERS = TypeAdapter(tuple[Security, ...])
_ADVICE_PROGRESS = TypeAdapter(AdviceProgress)
_BUSY_TIMEOUT_MS = 5000
_CACHE_SCHEMA_VERSION = 2

_CACHE_DDL = (
    """
    CREATE TABLE IF NOT EXISTS source_snapshots (
        plugin_id TEXT NOT NULL,
        strategy_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        snapshot_id TEXT NOT NULL,
        available_at TEXT NOT NULL,
        members TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, strategy_id, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS source_progress (
        plugin_id TEXT NOT NULL,
        strategy_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, strategy_id, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS advice_snapshots (
        plugin_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        snapshot_id TEXT NOT NULL,
        available_at TEXT NOT NULL,
        position_pct TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS advice_progress (
        plugin_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data TEXT NOT NULL,
        stored_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, trading_date)
    )
    """,
)


class SourceHistoryCacheStore:
    """
    独立于正式业务库的本地选股响应存储库（`source_history_cache.sqlite3`）。

    统一保存已确认的时点终态响应（`source_snapshots`，供正式、试运行与回测共用）与当日运行态进度
    （`source_progress`）；不随工作台备份导出，删除后可自动重建。
    """

    def __init__(
        self,
        directory: Path,
        *,
        busy_timeout_ms: int = _BUSY_TIMEOUT_MS,
        synchronous: Literal["NORMAL", "OFF"] = "NORMAL",
    ) -> None:
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / SOURCE_HISTORY_DATABASE_NAME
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
                conn.execute("DROP TABLE IF EXISTS source_snapshots")
                conn.execute("DROP TABLE IF EXISTS source_progress")
                conn.execute("DROP TABLE IF EXISTS advice_snapshots")
                conn.execute("DROP TABLE IF EXISTS advice_progress")
                conn.execute(f"PRAGMA user_version={_CACHE_SCHEMA_VERSION}")
            for statement in _CACHE_DDL:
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
            raise RuntimeError("本地选股响应存储库已关闭")
        return self._conn

    def close(self) -> None:
        """
        关闭底层 SQLite 连接；重复调用安全幂等。
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def get_snapshot(self, plugin_id: str, strategy_id: str, trading_date: date) -> CachedSourceSnapshot | None:
        """
        查询指定插件、策略与交易日的已归档时点终态响应，未命中时返回 None。
        """
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT snapshot_id, available_at, members FROM source_snapshots
                WHERE plugin_id=? AND strategy_id=? AND trading_date=?
                """,
                (plugin_id, strategy_id, trading_date.isoformat()),
            ).fetchone()
        if row is None:
            return None
        return CachedSourceSnapshot(
            plugin_id=plugin_id,
            strategy_id=strategy_id,
            trading_date=trading_date,
            snapshot_id=row[0],
            available_at=datetime.fromisoformat(row[1]),
            members=_MEMBERS.validate_json(row[2]),
        )

    def put_snapshot(self, snapshot: CachedSourceSnapshot) -> None:
        """
        保存或覆盖单条已确认的时点终态响应。
        """
        payload = _MEMBERS.dump_json(snapshot.members).decode("utf-8")
        stored_at = datetime.now(UTC).isoformat()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO source_snapshots
                    (plugin_id, strategy_id, trading_date, snapshot_id, available_at, members, stored_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id, strategy_id, trading_date)
                DO UPDATE SET
                    snapshot_id=excluded.snapshot_id,
                    available_at=excluded.available_at,
                    members=excluded.members,
                    stored_at=excluded.stored_at
                """,
                (
                    snapshot.plugin_id,
                    snapshot.strategy_id,
                    snapshot.trading_date.isoformat(),
                    snapshot.snapshot_id,
                    snapshot.available_at.isoformat(),
                    payload,
                    stored_at,
                ),
            )

    def get_progress(self, plugin_id: str, strategy_id: str, trading_date: date) -> Publication | None:
        """
        查询当日运行态观测进度或非时点快照，不存在时返回 None。
        """
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT data FROM source_progress
                WHERE plugin_id=? AND strategy_id=? AND trading_date=?
                """,
                (plugin_id, strategy_id, trading_date.isoformat()),
            ).fetchone()
        return _PUBLICATION.validate_json(row[0]) if row is not None else None

    def save_progress(self, plugin_id: str, strategy_id: str, trading_date: date, value: Publication) -> None:
        """
        保存或更新当日运行态观测进度或非时点快照。
        """
        payload = _PUBLICATION.dump_json(value).decode("utf-8")
        stored_at = datetime.now(UTC).isoformat()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO source_progress (plugin_id, strategy_id, trading_date, data, stored_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id, strategy_id, trading_date)
                DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                """,
                (plugin_id, strategy_id, trading_date.isoformat(), payload, stored_at),
            )

    def get_advice_snapshot(self, plugin_id: str, trading_date: date) -> CachedAdviceSnapshot | None:
        """
        查询指定插件与交易日的已归档时点仓位建议快照，未命中时返回 None。
        """
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT snapshot_id, available_at, position_pct FROM advice_snapshots
                WHERE plugin_id=? AND trading_date=?
                """,
                (plugin_id, trading_date.isoformat()),
            ).fetchone()
        if row is None:
            return None
        return CachedAdviceSnapshot(
            plugin_id=plugin_id,
            trading_date=trading_date,
            snapshot_id=row[0],
            available_at=datetime.fromisoformat(row[1]),
            position_pct=Decimal(row[2]),
        )

    def put_advice_snapshot(self, snapshot: CachedAdviceSnapshot) -> None:
        """
        保存或覆盖单条已确认的时点仓位建议快照。
        """
        stored_at = datetime.now(UTC).isoformat()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO advice_snapshots
                    (plugin_id, trading_date, snapshot_id, available_at, position_pct, stored_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(plugin_id, trading_date)
                DO UPDATE SET
                    snapshot_id=excluded.snapshot_id,
                    available_at=excluded.available_at,
                    position_pct=excluded.position_pct,
                    stored_at=excluded.stored_at
                """,
                (
                    snapshot.plugin_id,
                    snapshot.trading_date.isoformat(),
                    snapshot.snapshot_id,
                    snapshot.available_at.isoformat(),
                    str(snapshot.position_pct),
                    stored_at,
                ),
            )

    def get_advice_progress(self, plugin_id: str, trading_date: date) -> AdviceProgress | None:
        """
        查询当日运行态仓位建议进度或非时点快照，不存在时返回 None。
        """
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT data FROM advice_progress
                WHERE plugin_id=? AND trading_date=?
                """,
                (plugin_id, trading_date.isoformat()),
            ).fetchone()
        return _ADVICE_PROGRESS.validate_json(row[0]) if row is not None else None

    def save_advice_progress(self, plugin_id: str, trading_date: date, value: AdviceProgress) -> None:
        """
        保存或更新当日运行态仓位建议进度或非时点快照。
        """
        payload = _ADVICE_PROGRESS.dump_json(value).decode("utf-8")
        stored_at = datetime.now(UTC).isoformat()
        with self._lock:
            conn = self._require_conn()
            conn.execute(
                """
                INSERT INTO advice_progress (plugin_id, trading_date, data, stored_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(plugin_id, trading_date)
                DO UPDATE SET data=excluded.data, stored_at=excluded.stored_at
                """,
                (plugin_id, trading_date.isoformat(), payload, stored_at),
            )

    def clear(self) -> None:
        """
        清空全部已保存的选股与仓位建议响应及运行态进度并回收磁盘空间。
        """
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM source_snapshots")
                conn.execute("DELETE FROM source_progress")
                conn.execute("DELETE FROM advice_snapshots")
                conn.execute("DELETE FROM advice_progress")
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
