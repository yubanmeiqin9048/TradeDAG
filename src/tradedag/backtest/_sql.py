from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from threading import RLock
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, with_config
from tradedag_sdk.types import BEIJING, Problem, Security, Side

from tradedag.backtest.models import (
    BacktestAssumptionsSummary,
    BacktestDailyPosition,
    BacktestDailySnapshot,
    BacktestDecision,
    BacktestDecisionCategory,
    BacktestDividendRecord,
    BacktestFillRecord,
    BacktestHoldingSummary,
    BacktestLedgerTotals,
    BacktestOrderRecord,
    BacktestReportOrigin,
    BacktestReportSortKey,
    BacktestReportSummary,
    BacktestRoundSummary,
    BacktestTaskProgress,
    BacktestTaskStatus,
    LockedBacktestConfig,
    LockedBacktestWorkflowSnapshot,
    ReplayCancelRecord,
    ReplayTriggerKind,
    UnsettledHoldingWarning,
)
from tradedag.kernel.types import Page, SortOrder
from tradedag.platform.db import BACKTEST_DATABASE_NAME, canonical_json, load_json
from tradedag.trading.models import BookedFill, OrderTermination, Plan
from tradedag.watchlist.models import WatchlistDiff
from tradedag.workflow.models import Member, NodeResult, Run, TracePlanningSkip

_BACKTEST_SCHEMA_VERSION = 6
_BUSY_TIMEOUT_MS = 5000
_RATE_QUANT = Decimal("0.0001")

_SQL_SORT_DIR: dict[SortOrder, Literal["ASC", "DESC"]] = {"asc": "ASC", "desc": "DESC"}
_ROUND_ISSUE_SQL = (
    "json_extract(summary_json, '$.status') != 'succeeded'"
    " OR json_extract(summary_json, '$.problem') IS NOT NULL"
    " OR json_extract(summary_json, '$.skip_count') > 0"
    " OR json_extract(summary_json, '$.issue_node_count') > 0"
)
_BACKTEST_NUMERIC_SORT_COLS: dict[str, str] = {
    "total_return": "total_return",
    "cagr": "cagr",
    "max_drawdown": "max_drawdown",
    "sharpe_ratio": "sharpe_ratio",
    "ending_equity": "ending_equity",
}

_SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS backtest_reports (
        report_id TEXT PRIMARY KEY NOT NULL,
        name TEXT NOT NULL,
        notes TEXT NOT NULL,
        origin TEXT NOT NULL,
        status TEXT NOT NULL,
        status_reason TEXT,
        error_json TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        ended_at TEXT,
        workflow_ids_json TEXT NOT NULL,
        search_text TEXT NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        trading_days_count INTEGER NOT NULL,
        current_trading_date TEXT,
        completed_days INTEGER NOT NULL,
        total_days INTEGER NOT NULL,
        run_count INTEGER NOT NULL,
        trade_action_run_count INTEGER NOT NULL,
        order_count INTEGER NOT NULL,
        fill_count INTEGER NOT NULL,
        retain_all_node_traces INTEGER NOT NULL,
        initial_capital TEXT NOT NULL,
        ending_equity TEXT,
        ending_nav TEXT,
        total_return TEXT,
        cagr TEXT,
        max_drawdown TEXT,
        sharpe_ratio TEXT,
        excess_return TEXT,
        locked_config_json TEXT NOT NULL,
        locked_workflows_json TEXT NOT NULL,
        assumptions_json TEXT,
        terminal_holdings_json TEXT,
        unsettled_holdings_json TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_reports_created
    ON backtest_reports (created_at DESC, report_id DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_reports_status
    ON backtest_reports (status, created_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_benchmarks (
        report_id TEXT PRIMARY KEY REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        data_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_daily_snapshots (
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        scope_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data_json TEXT NOT NULL,
        PRIMARY KEY (report_id, scope_id, trading_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_daily_positions (
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        trading_date TEXT NOT NULL,
        unit_id TEXT NOT NULL,
        data_json TEXT NOT NULL,
        PRIMARY KEY (report_id, seq)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_positions_filter
    ON backtest_daily_positions (report_id, unit_id, trading_date, seq)
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_orders (
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        order_id TEXT NOT NULL,
        unit_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        side TEXT NOT NULL,
        data_json TEXT NOT NULL,
        booked_fills_json TEXT NOT NULL,
        PRIMARY KEY (report_id, seq),
        UNIQUE (report_id, order_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_orders_filter
    ON backtest_orders (report_id, unit_id, trading_date, seq)
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_fills (
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        fill_id TEXT NOT NULL,
        order_id TEXT NOT NULL,
        unit_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        side TEXT NOT NULL,
        data_json TEXT NOT NULL,
        PRIMARY KEY (report_id, seq)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_fills_filter
    ON backtest_fills (report_id, unit_id, trading_date, seq)
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_cancels (
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        unit_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data_json TEXT NOT NULL,
        PRIMARY KEY (report_id, seq)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_cancels_filter
    ON backtest_cancels (report_id, unit_id, trading_date, seq)
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_dividends (
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        unit_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        data_json TEXT NOT NULL,
        PRIMARY KEY (report_id, seq)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_dividends_filter
    ON backtest_dividends (report_id, unit_id, trading_date, seq)
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_rounds (
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        sequence INTEGER NOT NULL,
        run_id TEXT NOT NULL,
        workflow_id TEXT NOT NULL,
        entry_id TEXT NOT NULL,
        trading_date TEXT NOT NULL,
        has_trade_action INTEGER NOT NULL,
        trace_detail_state TEXT NOT NULL,
        summary_json TEXT NOT NULL,
        detail_payload_json TEXT NOT NULL,
        PRIMARY KEY (report_id, sequence),
        UNIQUE (report_id, run_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_rounds_filter
    ON backtest_rounds (report_id, trading_date, has_trade_action, sequence)
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_decisions (
        report_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        source_sequence INTEGER NOT NULL,
        trading_date TEXT NOT NULL,
        unit_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        reason TEXT NOT NULL,
        node_id TEXT NOT NULL,
        security_json TEXT,
        previous_limit TEXT,
        applied_limit TEXT,
        PRIMARY KEY (report_id, seq),
        FOREIGN KEY (report_id, source_sequence) REFERENCES backtest_rounds(report_id, sequence) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_decisions_round ON backtest_decisions (report_id, source_sequence)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_backtest_decisions_kind ON backtest_decisions (report_id, kind, unit_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_round_port_members (
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        run_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        port_id TEXT NOT NULL,
        delivered_json TEXT NOT NULL,
        skipped_json TEXT NOT NULL,
        PRIMARY KEY (report_id, run_id, node_id, port_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_promotion_receipts (
        receipt_key TEXT PRIMARY KEY NOT NULL,
        report_id TEXT NOT NULL REFERENCES backtest_reports(report_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL
    )
    """,
)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class StoredRoundPayload:
    run: Annotated[Run, Field(description="轮次基础运行对象")]
    trigger_kind: Annotated[ReplayTriggerKind, Field(description="触发类型")]
    snapshot_ids: Annotated[tuple[str, ...], Field(description="本轮引用的锁定公式快照标识列表")]
    node_results: Annotated[tuple[NodeResult, ...], Field(description="本轮各节点结果与出口计数")]
    plans: Annotated[tuple[Plan, ...], Field(description="本轮生成的交易计划")] = ()
    skips: Annotated[tuple[TracePlanningSkip, ...], Field(description="本轮规划跳过的裁决明细")] = ()
    skip_targets: Annotated[
        tuple[tuple[str, Security], ...],
        Field(description="与 skips 一一对应的单元与证券归属"),
    ] = ()
    order_ids: Annotated[tuple[str, ...], Field(description="本轮自动提交产生的原单标识列表")] = ()
    cancels: Annotated[tuple[ReplayCancelRecord, ...], Field(description="本轮撤单执行记录")] = ()
    watchlist_diffs: Annotated[tuple[WatchlistDiff, ...], Field(description="本轮股票池结构化变更")] = ()


class StagedRounds:
    def __init__(self) -> None:
        self.count = 0
        self.trade_action_count = 0
        self._db = sqlite3.connect("")
        try:
            self._db.executescript(
                """
                BEGIN;
                CREATE TABLE rounds (
                    sequence INTEGER PRIMARY KEY, run_id, workflow_id, entry_id, trading_date,
                    has_trade_action, trace_detail_state, summary_json, detail_payload_json
                );
                CREATE TABLE decisions (
                    seq INTEGER PRIMARY KEY, source_sequence, trading_date, unit_id, kind, reason,
                    node_id, security_json, previous_limit, applied_limit
                );
                CREATE INDEX today_limits ON decisions (unit_id, trading_date) WHERE kind = 'today';
                CREATE TABLE members (run_id, node_id, port_id, delivered_json, skipped_json);
                """
            )
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    def add_round(
        self,
        summary: BacktestRoundSummary,
        payload: StoredRoundPayload,
        members: Iterable[tuple[str, str, tuple[Member, ...], tuple[Member, ...]]],
    ) -> None:
        self._db.execute(
            "INSERT INTO rounds VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                summary.sequence,
                summary.run_id,
                summary.workflow_id,
                summary.entry_id,
                summary.trading_date.isoformat(),
                summary.has_trade_action,
                summary.trace_detail_state,
                canonical_json(summary),
                canonical_json(payload),
            ),
        )
        self._db.executemany(
            "INSERT INTO members VALUES (?, ?, ?, ?, ?)",
            (
                (summary.run_id, node_id, port_id, canonical_json(delivered), canonical_json(skipped))
                for node_id, port_id, delivered, skipped in members
                if delivered or skipped
            ),
        )
        self.count += 1
        self.trade_action_count += summary.has_trade_action

    def add_decision(self, item: BacktestDecision) -> None:
        self._db.execute(
            "INSERT INTO decisions VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item.source.sequence,
                item.trading_date.isoformat(),
                item.unit_id,
                item.kind,
                item.reason,
                item.node_id,
                canonical_json(item.security) if item.security else None,
                str(item.previous_limit) if item.previous_limit is not None else None,
                str(item.applied_limit) if item.applied_limit is not None else None,
            ),
        )

    def add_limit_reset(self, unit_id: str, previous: BacktestDailySnapshot, trading_date: date) -> None:
        self._db.execute(
            """
            INSERT INTO decisions
            SELECT NULL, source_sequence, ?, unit_id, 'reset', '当日上限到期，盘前恢复基准', node_id, NULL, ?, ?
            FROM decisions WHERE kind = 'today' AND unit_id = ? AND trading_date = ?
            ORDER BY seq DESC LIMIT 1
            """,
            (
                trading_date.isoformat(),
                str(previous.exposure.position_limit),
                str(previous.exposure.base_position_limit),
                unit_id,
                previous.trading_date.isoformat(),
            ),
        )

    def publish(self, conn: sqlite3.Connection, report_id: str, check_stop: Callable[[], None] | None) -> None:
        def records(query: str) -> Iterator[tuple[object, ...]]:
            for row in self._db.execute(query, (report_id,)):
                if check_stop is not None:
                    check_stop()
                yield row

        conn.executemany(
            "INSERT INTO backtest_rounds VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            records("SELECT ?, * FROM rounds"),
        )
        conn.executemany(
            "INSERT INTO backtest_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            records("SELECT ?, * FROM decisions"),
        )
        conn.executemany(
            "INSERT INTO backtest_round_port_members VALUES (?, ?, ?, ?, ?, ?)",
            records("SELECT ?, * FROM members"),
        )


@dataclass(frozen=True)
class StoredBenchmark:
    valuation_at: datetime
    nav_by_day: dict[date, Decimal]
    available: bool
    carried_days: tuple[date, ...]


@dataclass(frozen=True)
class StoredInterval:
    first: BacktestDailySnapshot
    last: BacktestDailySnapshot
    unit_ids: tuple[str, ...]
    positions: tuple[BacktestDailyPosition, ...]
    fills: tuple[BacktestFillRecord, ...]
    dividends: tuple[BacktestDividendRecord, ...]
    locked_workflows: tuple[LockedBacktestWorkflowSnapshot, ...] = ()


@dataclass(frozen=True)
class StoredReportCore:
    summary: BacktestReportSummary
    locked_config: LockedBacktestConfig
    locked_workflows: tuple[LockedBacktestWorkflowSnapshot, ...]
    assumptions: BacktestAssumptionsSummary | None
    benchmark: StoredBenchmark | None
    daily_snapshots_by_scope: dict[str, tuple[BacktestDailySnapshot, ...]]
    orders: tuple[BacktestOrderRecord, ...]
    fills: tuple[BacktestFillRecord, ...]
    dividends: tuple[BacktestDividendRecord, ...]
    terminal_holdings_by_unit: dict[str, tuple[BacktestHoldingSummary, ...]]
    unsettled_holdings_by_unit: dict[str, tuple[UnsettledHoldingWarning, ...]]
    ledger_totals: BacktestLedgerTotals


def _progress(completed: int, total: int) -> Decimal:
    if total <= 0:
        return Decimal("0.0000")
    if completed >= total:
        return Decimal("1.0000")
    return (Decimal(completed) / Decimal(total)).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)


def _opt_dec(raw: str | None) -> Decimal | None:
    return Decimal(raw) if raw is not None else None


def _opt_dt(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw is not None else None


def _opt_date(raw: str | None) -> date | None:
    return date.fromisoformat(raw) if raw is not None else None


def _build_search_text(name: str, notes: str, config: LockedBacktestConfig) -> str:
    wf_parts = " ".join(f"{w.workflow_id} {w.workflow_name}" for w in config.workflows)
    unit_parts = " ".join(f"{u.unit_id} {u.name}" for u in config.units)
    return f"{name} {notes} {wf_parts} {unit_parts}".lower()


class BacktestStore:
    def __init__(
        self,
        directory: Path | None = None,
        *,
        busy_timeout_ms: int = _BUSY_TIMEOUT_MS,
        synchronous: Literal["NORMAL", "OFF"] = "NORMAL",
    ) -> None:
        self.directory = directory.resolve() if directory is not None else None
        if self.directory is not None:
            self.directory.mkdir(parents=True, exist_ok=True)
            self.path: Path | None = self.directory / BACKTEST_DATABASE_NAME
            target: str | Path = self.path
        else:
            self.path = None
            target = ":memory:"
        self._lock = RLock()
        self._closed = False
        sync_mode = "OFF" if synchronous == "OFF" else "NORMAL"
        conn = sqlite3.connect(target, isolation_level=None, check_same_thread=False)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            if self.path is not None:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(f"PRAGMA synchronous={sync_mode}")
            conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
            (current_ver,) = conn.execute("PRAGMA user_version").fetchone()
            if current_ver not in (0, _BACKTEST_SCHEMA_VERSION):
                raise ValueError(f"回测库版本 {current_ver} 与当前版本 {_BACKTEST_SCHEMA_VERSION} 不符")
            if current_ver == 0:
                conn.execute("BEGIN IMMEDIATE")
                for statement in _SCHEMA_DDL:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version={_BACKTEST_SCHEMA_VERSION}")
                conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            conn.close()
            raise
        self._conn: sqlite3.Connection | None = conn

    def _require_conn(self) -> sqlite3.Connection:
        if self._closed or self._conn is None:
            raise RuntimeError("独立历史回测存储库已关闭")
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def sweep_unfinished_to_interrupted(
        self,
        *,
        ended_at: datetime,
        reason: str = "工作台上次异常终止，回测任务在未完成状态下中断",
    ) -> int:
        with self._lock:
            conn = self._require_conn()
            has_unfinished = conn.execute(
                "SELECT 1 FROM backtest_reports WHERE status IN ('queued', 'running') LIMIT 1"
            ).fetchone()
            if has_unfinished is None:
                return 0
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    """
                    UPDATE backtest_reports
                    SET status = 'interrupted',
                        status_reason = COALESCE(status_reason, ?),
                        ended_at = COALESCE(ended_at, ?)
                    WHERE status IN ('queued', 'running')
                    """,
                    (reason, ended_at.isoformat()),
                )
                conn.execute("COMMIT")
                return cur.rowcount
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def create_task(
        self,
        *,
        report_id: str,
        name: str,
        notes: str,
        origin: BacktestReportOrigin,
        status: BacktestTaskStatus,
        created_at: datetime,
        start_date: date,
        end_date: date,
        total_days: int,
        initial_capital: Decimal,
        locked_config: LockedBacktestConfig,
        locked_workflows: Sequence[LockedBacktestWorkflowSnapshot],
    ) -> BacktestReportSummary:
        wf_ids = tuple(w.workflow_id for w in locked_config.workflows)
        search_text = _build_search_text(name, notes, locked_config)
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO backtest_reports (
                        report_id, name, notes, origin, status, status_reason, error_json,
                        created_at, started_at, ended_at, workflow_ids_json, search_text,
                        start_date, end_date, trading_days_count,
                        current_trading_date, completed_days, total_days,
                        run_count, trade_action_run_count, order_count, fill_count,
                        retain_all_node_traces, initial_capital,
                        ending_equity, ending_nav, total_return, cagr, max_drawdown, sharpe_ratio, excess_return,
                        locked_config_json, locked_workflows_json, assumptions_json,
                        terminal_holdings_json, unsettled_holdings_json
                    ) VALUES (
                        ?, ?, ?, ?, ?, NULL, NULL,
                        ?, NULL, NULL, ?, ?,
                        ?, ?, ?,
                        NULL, 0, ?,
                        0, 0, 0, 0,
                        ?, ?,
                        NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                        ?, ?, NULL,
                        NULL, NULL
                    )
                    """,
                    (
                        report_id,
                        name,
                        notes,
                        origin,
                        status,
                        created_at.isoformat(),
                        canonical_json(wf_ids),
                        search_text,
                        start_date.isoformat(),
                        end_date.isoformat(),
                        total_days,
                        total_days,
                        1 if locked_config.retain_all_node_traces else 0,
                        str(initial_capital),
                        canonical_json(locked_config),
                        canonical_json(tuple(locked_workflows)),
                    ),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            summary = self.get_summary(report_id)
            assert summary is not None
            return summary

    def mark_running(self, report_id: str, *, started_at: datetime) -> bool:
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    """
                    UPDATE backtest_reports
                    SET status = 'running', started_at = COALESCE(started_at, ?)
                    WHERE report_id = ? AND status = 'queued'
                    """,
                    (started_at.isoformat(), report_id),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def update_progress(
        self,
        report_id: str,
        *,
        current_trading_date: date,
        completed_days: int,
        total_days: int,
        run_count: int,
        order_count: int = 0,
        fill_count: int,
    ) -> bool:
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    """
                    UPDATE backtest_reports
                    SET current_trading_date = ?,
                        completed_days = ?,
                        total_days = ?,
                        run_count = ?,
                        order_count = ?,
                        fill_count = ?
                    WHERE report_id = ? AND status = 'running'
                    """,
                    (
                        current_trading_date.isoformat(),
                        completed_days,
                        total_days,
                        run_count,
                        order_count,
                        fill_count,
                        report_id,
                    ),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def mark_cancelled(
        self,
        report_id: str,
        *,
        ended_at: datetime,
        reason: str = "用户取消了正在运行的历史回测任务",
    ) -> BacktestReportSummary | None:
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    UPDATE backtest_reports
                    SET status = 'cancelled',
                        status_reason = ?,
                        ended_at = COALESCE(ended_at, ?)
                    WHERE report_id = ? AND status IN ('queued', 'running')
                    """,
                    (reason, ended_at.isoformat(), report_id),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return self.get_summary(report_id)

    def mark_failed(
        self,
        report_id: str,
        *,
        ended_at: datetime,
        problem: Problem,
    ) -> BacktestReportSummary | None:
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    UPDATE backtest_reports
                    SET status = 'failed',
                        status_reason = ?,
                        error_json = ?,
                        ended_at = COALESCE(ended_at, ?)
                    WHERE report_id = ? AND status IN ('queued', 'running')
                    """,
                    (problem.message, canonical_json(problem), ended_at.isoformat(), report_id),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return self.get_summary(report_id)

    def complete_report(
        self,
        report_id: str,
        *,
        started_at: datetime,
        ended_at: datetime,
        assumptions: BacktestAssumptionsSummary,
        benchmark: StoredBenchmark,
        ending_equity: Decimal,
        ending_nav: Decimal,
        total_return: Decimal,
        cagr: Decimal | None,
        max_drawdown: Decimal,
        sharpe_ratio: Decimal | None,
        excess_return: Decimal | None,
        daily_snapshots_by_scope: Mapping[str, Sequence[BacktestDailySnapshot]],
        daily_positions: Sequence[BacktestDailyPosition],
        orders: Sequence[BacktestOrderRecord],
        booked_fills_by_order: Mapping[str, Sequence[BookedFill]],
        fills: Sequence[BacktestFillRecord],
        cancels: Sequence[ReplayCancelRecord],
        dividends: Sequence[BacktestDividendRecord],
        terminal_holdings_by_unit: Mapping[str, Sequence[BacktestHoldingSummary]],
        unsettled_holdings_by_unit: Mapping[str, Sequence[UnsettledHoldingWarning]],
        rounds: StagedRounds | None = None,
        check_stop: Callable[[], None] | None = None,
        promotion_receipt_key: str | None = None,
        allow_overwrite_cancelled: bool = False,
    ) -> BacktestReportSummary | None:
        total_days = len(daily_snapshots_by_scope.get("portfolio", ()))
        last_day = (
            daily_snapshots_by_scope["portfolio"][-1].trading_date.isoformat()
            if daily_snapshots_by_scope.get("portfolio")
            else None
        )
        allowed_statuses = ("queued", "running", "cancelled") if allow_overwrite_cancelled else ("queued", "running")

        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if check_stop is not None:
                    check_stop()
                placeholders = ",".join("?" for _ in allowed_statuses)
                cur = conn.execute(
                    f"""
                    UPDATE backtest_reports
                    SET status = 'completed',
                        status_reason = NULL,
                        error_json = NULL,
                        started_at = COALESCE(started_at, ?),
                        ended_at = ?,
                        current_trading_date = ?,
                        completed_days = ?,
                        total_days = ?,
                        run_count = ?,
                        trade_action_run_count = ?,
                        order_count = ?,
                        fill_count = ?,
                        ending_equity = ?,
                        ending_nav = ?,
                        total_return = ?,
                        cagr = ?,
                        max_drawdown = ?,
                        sharpe_ratio = ?,
                        excess_return = ?,
                        assumptions_json = ?,
                        terminal_holdings_json = ?,
                        unsettled_holdings_json = ?
                    WHERE report_id = ? AND status IN ({placeholders})
                    """,
                    (
                        started_at.isoformat(),
                        ended_at.isoformat(),
                        last_day,
                        total_days,
                        total_days,
                        rounds.count if rounds else 0,
                        rounds.trade_action_count if rounds else 0,
                        len(orders),
                        len(fills),
                        str(ending_equity),
                        str(ending_nav),
                        str(total_return),
                        str(cagr) if cagr is not None else None,
                        str(max_drawdown),
                        str(sharpe_ratio) if sharpe_ratio is not None else None,
                        str(excess_return) if excess_return is not None else None,
                        canonical_json(assumptions),
                        canonical_json({k: tuple(v) for k, v in terminal_holdings_by_unit.items()}),
                        canonical_json({k: tuple(v) for k, v in unsettled_holdings_by_unit.items()}),
                        report_id,
                        *allowed_statuses,
                    ),
                )
                if cur.rowcount == 0:
                    conn.execute("ROLLBACK")
                    return self.get_summary(report_id)

                conn.execute("INSERT INTO backtest_benchmarks VALUES (?, ?)", (report_id, canonical_json(benchmark)))
                conn.executemany(
                    "INSERT INTO backtest_daily_snapshots VALUES (?, ?, ?, ?)",
                    (
                        (report_id, scope_id, snap.trading_date.isoformat(), canonical_json(snap))
                        for scope_id, snaps in daily_snapshots_by_scope.items()
                        for snap in snaps
                    ),
                )

                if daily_positions:
                    conn.executemany(
                        "INSERT INTO backtest_daily_positions VALUES (?, ?, ?, ?, ?)",
                        (
                            (report_id, idx, pos.trading_date.isoformat(), pos.unit_id, canonical_json(pos))
                            for idx, pos in enumerate(daily_positions, start=1)
                        ),
                    )

                if orders:
                    conn.executemany(
                        "INSERT INTO backtest_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            (
                                report_id,
                                idx,
                                rec.order_id,
                                rec.unit_id,
                                rec.trading_date.isoformat(),
                                rec.side,
                                canonical_json(rec),
                                canonical_json(tuple(booked_fills_by_order.get(rec.order_id, ()))),
                            )
                            for idx, rec in enumerate(orders, start=1)
                        ),
                    )

                if fills:
                    conn.executemany(
                        "INSERT INTO backtest_fills VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            (
                                report_id,
                                idx,
                                f.fill_id,
                                f.order_id,
                                f.position.unit_id,
                                f.trading_date.isoformat(),
                                f.side,
                                canonical_json(f),
                            )
                            for idx, f in enumerate(fills, start=1)
                        ),
                    )

                if cancels:
                    conn.executemany(
                        "INSERT INTO backtest_cancels VALUES (?, ?, ?, ?, ?)",
                        (
                            (
                                report_id,
                                idx,
                                c.unit_id,
                                c.requested_at.astimezone(BEIJING).date().isoformat(),
                                canonical_json(c),
                            )
                            for idx, c in enumerate(cancels, start=1)
                        ),
                    )

                if dividends:
                    conn.executemany(
                        "INSERT INTO backtest_dividends VALUES (?, ?, ?, ?, ?)",
                        (
                            (
                                report_id,
                                idx,
                                d.unit_id,
                                d.ex_date.isoformat(),
                                canonical_json(d),
                            )
                            for idx, d in enumerate(dividends, start=1)
                        ),
                    )

                if rounds:
                    rounds.publish(conn, report_id, check_stop)

                if promotion_receipt_key is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO backtest_promotion_receipts VALUES (?, ?, ?)",
                        (promotion_receipt_key, report_id, ended_at.isoformat()),
                    )

                if check_stop is not None:
                    check_stop()
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return self.get_summary(report_id)

    def find_promoted_report_id(self, receipt_key: str) -> str | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                "SELECT report_id FROM backtest_promotion_receipts WHERE receipt_key = ?",
                (receipt_key,),
            ).fetchone()
            return str(row[0]) if row is not None else None

    def _row_to_summary(self, row: sqlite3.Row | tuple[object, ...]) -> BacktestReportSummary:
        (
            report_id,
            name,
            notes,
            origin,
            status,
            status_reason,
            error_json,
            created_at,
            started_at,
            ended_at,
            start_date,
            end_date,
            trading_days_count,
            current_trading_date,
            completed_days,
            total_days,
            run_count,
            trade_action_run_count,
            order_count,
            fill_count,
            retain_all_node_traces,
            initial_capital,
            ending_equity,
            ending_nav,
            total_return,
            cagr,
            max_drawdown,
            sharpe_ratio,
            excess_return,
            locked_config_json,
            assumptions_json,
        ) = row
        cfg = load_json(LockedBacktestConfig, str(locked_config_json))
        assumptions = (
            load_json(BacktestAssumptionsSummary, str(assumptions_json)) if assumptions_json is not None else None
        )
        comp_days = int(str(completed_days))
        tot_days = int(str(total_days))
        progress = BacktestTaskProgress(
            current_trading_date=_opt_date(str(current_trading_date) if current_trading_date is not None else None),
            completed_days=comp_days,
            total_days=tot_days,
            progress=_progress(comp_days, tot_days),
            run_count=int(str(run_count)),
            trade_action_run_count=int(str(trade_action_run_count)),
            order_count=int(str(order_count)),
            fill_count=int(str(fill_count)),
        )
        origin_val: BacktestReportOrigin = "canvas_replay" if str(origin) == "canvas_replay" else "formal"
        status_str = str(status)
        status_val: BacktestTaskStatus = (
            status_str
            if status_str in ("queued", "running", "completed", "cancelled", "failed", "interrupted")
            else "failed"
        )
        return BacktestReportSummary(
            report_id=str(report_id),
            name=str(name),
            notes=str(notes),
            origin=origin_val,
            status=status_val,
            status_reason=str(status_reason) if status_reason is not None else None,
            error=load_json(Problem, str(error_json)) if error_json is not None else None,
            created_at=datetime.fromisoformat(str(created_at)),
            started_at=_opt_dt(str(started_at) if started_at is not None else None),
            ended_at=_opt_dt(str(ended_at) if ended_at is not None else None),
            workflows=cfg.workflows,
            units=cfg.units,
            start_date=date.fromisoformat(str(start_date)),
            end_date=date.fromisoformat(str(end_date)),
            trading_days_count=int(str(trading_days_count)),
            benchmark_security=cfg.benchmark_security,
            matching=cfg.matching,
            approximations=cfg.approximations,
            retain_all_node_traces=bool(int(str(retain_all_node_traces))),
            progress=progress,
            initial_capital=Decimal(str(initial_capital)),
            ending_equity=_opt_dec(str(ending_equity) if ending_equity is not None else None),
            ending_nav=_opt_dec(str(ending_nav) if ending_nav is not None else None),
            total_return=_opt_dec(str(total_return) if total_return is not None else None),
            cagr=_opt_dec(str(cagr) if cagr is not None else None),
            max_drawdown=_opt_dec(str(max_drawdown) if max_drawdown is not None else None),
            sharpe_ratio=_opt_dec(str(sharpe_ratio) if sharpe_ratio is not None else None),
            excess_return=_opt_dec(str(excess_return) if excess_return is not None else None),
            planning_skip_count=assumptions.planning_skip_count if assumptions is not None else 0,
            incomputable_node_count=assumptions.incomputable_node_count if assumptions is not None else 0,
        )

    _SUMMARY_COLS = """
        report_id, name, notes, origin, status, status_reason, error_json,
        created_at, started_at, ended_at, start_date, end_date, trading_days_count,
        current_trading_date, completed_days, total_days,
        run_count, trade_action_run_count, order_count, fill_count,
        retain_all_node_traces, initial_capital,
        ending_equity, ending_nav, total_return, cagr, max_drawdown, sharpe_ratio, excess_return,
        locked_config_json, assumptions_json
    """

    def get_summary(self, report_id: str) -> BacktestReportSummary | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                f"SELECT {self._SUMMARY_COLS} FROM backtest_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            return self._row_to_summary(row) if row is not None else None

    def list_summaries(
        self,
        *,
        statuses: Sequence[BacktestTaskStatus] | None = None,
        workflow_id: str | None = None,
        query: str | None = None,
        sort: BacktestReportSortKey = "created_at",
        order: SortOrder = "desc",
        offset: int = 0,
        limit: int = 50,
        refreshed_at: datetime,
    ) -> Page[BacktestReportSummary]:
        clauses: list[str] = []
        params: list[object] = []
        if statuses:
            unique_statuses = tuple(dict.fromkeys(statuses))
            placeholders = ",".join("?" for _ in unique_statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(unique_statuses)
        if workflow_id is not None and workflow_id.strip():
            clauses.append("workflow_ids_json LIKE ?")
            params.append(f'%"{workflow_id.strip()}"%')
        if query is not None and query.strip():
            clauses.append("search_text LIKE ?")
            params.append(f"%{query.strip().lower()}%")

        direction = _SQL_SORT_DIR[order]
        if sort == "created_at":
            order_sql = f"created_at {direction}, report_id {direction}"
        elif sort == "start_date":
            order_sql = f"start_date {direction}, created_at {direction}, report_id {direction}"
        else:
            col = _BACKTEST_NUMERIC_SORT_COLS[sort]
            order_sql = (
                f"CASE WHEN {col} IS NULL THEN 1 ELSE 0 END ASC, "
                f"CAST({col} AS REAL) {direction}, created_at DESC, report_id DESC"
            )

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            conn = self._require_conn()
            (total,) = conn.execute(
                f"SELECT COUNT(*) FROM backtest_reports {where_sql}",
                params,
            ).fetchone()
            rows = conn.execute(
                f"""
                SELECT {self._SUMMARY_COLS}
                FROM backtest_reports
                {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
            items = tuple(self._row_to_summary(r) for r in rows)
            return Page(items=items, total=int(total), refreshed_at=refreshed_at)

    def update_metadata(
        self,
        report_id: str,
        *,
        name: str | None = None,
        notes: str | None = None,
    ) -> BacktestReportSummary | None:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                "SELECT name, notes, locked_config_json FROM backtest_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if row is None:
                return None
            cur_name, cur_notes, cfg_json = str(row[0]), str(row[1]), str(row[2])
            next_name = name.strip() if name is not None else cur_name
            next_notes = notes if notes is not None else cur_notes
            cfg = load_json(LockedBacktestConfig, cfg_json)
            search_text = _build_search_text(next_name, next_notes, cfg)
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE backtest_reports SET name = ?, notes = ?, search_text = ? WHERE report_id = ?",
                    (next_name, next_notes, search_text, report_id),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return self.get_summary(report_id)

    def delete_report(self, report_id: str) -> bool:
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute("DELETE FROM backtest_reports WHERE report_id = ?", (report_id,))
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def delete_reports(self, report_ids: Sequence[str]) -> tuple[str, ...]:
        unique_ids = tuple(dict.fromkeys(report_ids))
        if not unique_ids:
            return ()
        chunk_size = 500
        with self._lock:
            conn = self._require_conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing: set[str] = set()
                for offset in range(0, len(unique_ids), chunk_size):
                    chunk = unique_ids[offset : offset + chunk_size]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT report_id FROM backtest_reports WHERE report_id IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    existing.update(str(row[0]) for row in rows)
                if existing:
                    existing_list = [rid for rid in unique_ids if rid in existing]
                    for offset in range(0, len(existing_list), chunk_size):
                        chunk = existing_list[offset : offset + chunk_size]
                        placeholders = ",".join("?" for _ in chunk)
                        conn.execute(
                            f"DELETE FROM backtest_reports WHERE report_id IN ({placeholders})",
                            chunk,
                        )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        return tuple(rid for rid in unique_ids if rid in existing)

    def load_report_core(self, report_id: str) -> StoredReportCore | None:
        with self._lock:
            conn = self._require_conn()
            summary = self.get_summary(report_id)
            if summary is None:
                return None
            meta_row = conn.execute(
                """
                SELECT locked_config_json, locked_workflows_json, assumptions_json,
                       terminal_holdings_json, unsettled_holdings_json
                FROM backtest_reports
                WHERE report_id = ?
                """,
                (report_id,),
            ).fetchone()
            if meta_row is None:
                return None
            bench_row = conn.execute(
                "SELECT data_json FROM backtest_benchmarks WHERE report_id = ?", (report_id,)
            ).fetchone()
            cfg_json, wf_snaps_json, assump_json, holdings_json, warnings_json = meta_row
            locked_config = load_json(LockedBacktestConfig, str(cfg_json))
            locked_workflows = load_json(tuple[LockedBacktestWorkflowSnapshot, ...], str(wf_snaps_json))
            assumptions = load_json(BacktestAssumptionsSummary, str(assump_json)) if assump_json is not None else None
            terminal_holdings = (
                load_json(dict[str, tuple[BacktestHoldingSummary, ...]], str(holdings_json))
                if holdings_json is not None
                else {}
            )
            unsettled_holdings = (
                load_json(dict[str, tuple[UnsettledHoldingWarning, ...]], str(warnings_json))
                if warnings_json is not None
                else {}
            )

            snap_rows = conn.execute(
                """
                SELECT scope_id, data_json
                FROM backtest_daily_snapshots
                WHERE report_id = ?
                ORDER BY scope_id ASC, trading_date ASC
                """,
                (report_id,),
            ).fetchall()
            snaps_by_scope: dict[str, list[BacktestDailySnapshot]] = {}
            for scope_id, data_json in snap_rows:
                snaps_by_scope.setdefault(str(scope_id), []).append(load_json(BacktestDailySnapshot, str(data_json)))

            order_rows = conn.execute(
                "SELECT data_json FROM backtest_orders WHERE report_id = ? ORDER BY seq ASC",
                (report_id,),
            ).fetchall()
            orders = tuple(load_json(BacktestOrderRecord, str(r[0])) for r in order_rows)

            fill_rows = conn.execute(
                "SELECT data_json FROM backtest_fills WHERE report_id = ? ORDER BY seq ASC",
                (report_id,),
            ).fetchall()
            fills = tuple(load_json(BacktestFillRecord, str(r[0])) for r in fill_rows)

            div_rows = conn.execute(
                "SELECT data_json FROM backtest_dividends WHERE report_id = ? ORDER BY seq ASC",
                (report_id,),
            ).fetchall()
            dividends = tuple(load_json(BacktestDividendRecord, str(r[0])) for r in div_rows)

            (cancels_cnt,) = conn.execute(
                "SELECT COUNT(*) FROM backtest_cancels WHERE report_id = ?", (report_id,)
            ).fetchone()
            (positions_cnt,) = conn.execute(
                "SELECT COUNT(*) FROM backtest_daily_positions WHERE report_id = ?", (report_id,)
            ).fetchone()
            (runs_cnt,) = conn.execute(
                "SELECT COUNT(*) FROM backtest_rounds WHERE report_id = ?", (report_id,)
            ).fetchone()
            (trade_runs_cnt,) = conn.execute(
                "SELECT COUNT(*) FROM backtest_rounds WHERE report_id = ? AND has_trade_action = 1",
                (report_id,),
            ).fetchone()

            totals = BacktestLedgerTotals(
                orders=len(orders),
                fills=len(fills),
                cancels=int(cancels_cnt),
                dividends=len(dividends),
                daily_positions=int(positions_cnt),
                runs=int(runs_cnt),
                trade_action_runs=int(trade_runs_cnt),
            )
            return StoredReportCore(
                summary=summary,
                locked_config=locked_config,
                locked_workflows=locked_workflows,
                assumptions=assumptions,
                benchmark=load_json(StoredBenchmark, bench_row[0]) if bench_row else None,
                daily_snapshots_by_scope={k: tuple(v) for k, v in snaps_by_scope.items()},
                orders=orders,
                fills=fills,
                dividends=dividends,
                terminal_holdings_by_unit=terminal_holdings,
                unsettled_holdings_by_unit=unsettled_holdings,
                ledger_totals=totals,
            )

    def load_interval(self, report_id: str, unit_id: str | None, start: date, end: date) -> StoredInterval | None:
        with self._lock:
            conn = self._require_conn()
            scope = unit_id if unit_id is not None else "portfolio"
            bounds = conn.execute(
                """
                SELECT MIN(trading_date), MAX(trading_date) FROM backtest_daily_snapshots
                WHERE report_id = ? AND scope_id = ? AND trading_date BETWEEN ? AND ?
                """,
                (report_id, scope, start.isoformat(), end.isoformat()),
            ).fetchone()
            if bounds is None or bounds[0] is None:
                return None
            first, last = bounds
            rows = conn.execute(
                """
                SELECT data_json FROM backtest_daily_snapshots
                WHERE report_id = ? AND scope_id = ? AND trading_date IN (?, ?) ORDER BY trading_date
                """,
                (report_id, scope, first, last),
            ).fetchall()
            units = conn.execute(
                """
                SELECT DISTINCT scope_id FROM backtest_daily_snapshots
                WHERE report_id = ? AND scope_id != 'portfolio' AND (? IS NULL OR scope_id = ?)
                """,
                (report_id, unit_id, unit_id),
            )
            positions = conn.execute(
                """
                SELECT data_json FROM backtest_daily_positions
                WHERE report_id = ? AND (? IS NULL OR unit_id = ?) AND trading_date IN (?, (
                    SELECT MAX(trading_date) FROM backtest_daily_snapshots
                    WHERE report_id = ? AND scope_id = ? AND trading_date < ?
                )) ORDER BY seq
                """,
                (report_id, unit_id, unit_id, last, report_id, scope, first),
            )
            fills = conn.execute(
                """
                SELECT data_json FROM backtest_fills WHERE report_id = ? AND (? IS NULL OR unit_id = ?)
                AND trading_date BETWEEN ? AND ? ORDER BY seq
                """,
                (report_id, unit_id, unit_id, first, last),
            )
            dividends = conn.execute(
                """
                SELECT data_json FROM backtest_dividends WHERE report_id = ? AND (? IS NULL OR unit_id = ?)
                AND trading_date BETWEEN ? AND ? ORDER BY seq
                """,
                (report_id, unit_id, unit_id, first, last),
            )
            wf_row = conn.execute(
                "SELECT locked_workflows_json FROM backtest_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            locked_workflows = (
                load_json(tuple[LockedBacktestWorkflowSnapshot, ...], str(wf_row[0]))
                if wf_row is not None and wf_row[0] is not None
                else ()
            )
            return StoredInterval(
                first=load_json(BacktestDailySnapshot, str(rows[0][0])),
                last=load_json(BacktestDailySnapshot, str(rows[-1][0])),
                unit_ids=tuple(str(row[0]) for row in units),
                positions=tuple(load_json(BacktestDailyPosition, str(row[0])) for row in positions),
                fills=tuple(load_json(BacktestFillRecord, str(row[0])) for row in fills),
                dividends=tuple(load_json(BacktestDividendRecord, str(row[0])) for row in dividends),
                locked_workflows=locked_workflows,
            )

    def query_orders(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        side: Side | None = None,
        termination: OrderTermination | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
        refreshed_at: datetime,
    ) -> Page[BacktestOrderRecord]:
        return self._query_ledger_table(
            table="backtest_orders",
            model=BacktestOrderRecord,
            report_id=report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            side=side,
            termination=termination,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=refreshed_at,
        )

    def query_fills(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        side: Side | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
        refreshed_at: datetime,
    ) -> Page[BacktestFillRecord]:
        return self._query_ledger_table(
            table="backtest_fills",
            model=BacktestFillRecord,
            report_id=report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            side=side,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=refreshed_at,
        )

    def query_cancels(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
        refreshed_at: datetime,
    ) -> Page[ReplayCancelRecord]:
        return self._query_ledger_table(
            table="backtest_cancels",
            model=ReplayCancelRecord,
            report_id=report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            side=None,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=refreshed_at,
        )

    def query_dividends(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
        refreshed_at: datetime,
    ) -> Page[BacktestDividendRecord]:
        return self._query_ledger_table(
            table="backtest_dividends",
            model=BacktestDividendRecord,
            report_id=report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            side=None,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=refreshed_at,
        )

    def query_daily_positions(
        self,
        report_id: str,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        symbol: str | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
        refreshed_at: datetime,
    ) -> Page[BacktestDailyPosition]:
        return self._query_ledger_table(
            table="backtest_daily_positions",
            model=BacktestDailyPosition,
            report_id=report_id,
            unit_id=unit_id,
            trading_date=trading_date,
            start_date=start_date,
            end_date=end_date,
            symbol=symbol,
            side=None,
            order=order,
            offset=offset,
            limit=limit,
            refreshed_at=refreshed_at,
        )

    def _query_ledger_table[T](
        self,
        *,
        table: Literal[
            "backtest_orders",
            "backtest_fills",
            "backtest_cancels",
            "backtest_dividends",
            "backtest_daily_positions",
        ],
        model: type[T],
        report_id: str,
        unit_id: str | None,
        trading_date: date | None,
        start_date: date | None,
        end_date: date | None,
        symbol: str | None,
        side: Side | None,
        termination: OrderTermination | None = None,
        order: SortOrder,
        offset: int,
        limit: int,
        refreshed_at: datetime,
    ) -> Page[T]:
        clauses = ["report_id = ?"]
        params: list[object] = [report_id]
        if unit_id is not None and unit_id.strip():
            clauses.append("unit_id = ?")
            params.append(unit_id.strip())
        if trading_date is not None:
            clauses.append("trading_date = ?")
            params.append(trading_date.isoformat())
        if start_date is not None:
            clauses.append("trading_date >= ?")
            params.append(start_date.isoformat())
        if end_date is not None:
            clauses.append("trading_date <= ?")
            params.append(end_date.isoformat())
        if symbol is not None and symbol.strip():
            needle = symbol.strip().upper()
            path = "$.position.security" if table == "backtest_fills" else "$.security"
            if "." in needle:
                clauses.append("UPPER(json_extract(data_json, ?) || '.' || json_extract(data_json, ?)) = ?")
                params.extend((path + ".market", path + ".code", needle))
            else:
                escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                like = f"%{escaped}%"
                clauses.append(
                    "("
                    "UPPER(json_extract(data_json, ?) || '.' || json_extract(data_json, ?)) LIKE ? ESCAPE '\\' "
                    "OR UPPER(json_extract(data_json, ?) || json_extract(data_json, ?)) LIKE ? ESCAPE '\\' "
                    "OR UPPER(COALESCE(json_extract(data_json, ?), '')) LIKE ? ESCAPE '\\'"
                    ")"
                )
                params.extend(
                    (
                        path + ".market",
                        path + ".code",
                        like,
                        path + ".market",
                        path + ".code",
                        like,
                        path + ".name",
                        like,
                    )
                )
        if side is not None:
            clauses.append("side = ?")
            params.append(side)
        if termination is not None and table == "backtest_orders":
            clauses.append("json_extract(data_json, '$.order.termination') = ?")
            params.append(termination)
        where_sql = " AND ".join(clauses)
        direction = _SQL_SORT_DIR[order]
        with self._lock:
            conn = self._require_conn()
            (total,) = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {where_sql}",
                params,
            ).fetchone()
            rows = conn.execute(
                f"SELECT data_json FROM {table} WHERE {where_sql} ORDER BY seq {direction} LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            items = tuple(load_json(model, str(r[0])) for r in rows)
            return Page(items=items, total=int(total), refreshed_at=refreshed_at)

    def query_decisions(
        self,
        report_id: str,
        *,
        category: BacktestDecisionCategory,
        workflow_id: str | None,
        entry_id: str | None,
        reason: str | None,
        unit_id: str | None,
        offset: int,
        limit: int,
        refreshed_at: datetime,
    ) -> Page[BacktestDecision]:
        kinds = {
            "planning": "d.kind IN ('skip', 'blocked')",
            "limits": "d.kind != 'skip'",
            "changes": "d.kind IN ('today', 'persistent', 'reset')",
            "blocked": "d.kind = 'blocked'",
        }
        clauses = ["d.report_id = ?", kinds[category]]
        params: list[object] = [report_id]
        for column, value in (
            ("r.workflow_id", workflow_id),
            ("r.entry_id", entry_id),
            ("d.reason", reason),
            ("d.unit_id", unit_id),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        query = (
            "FROM backtest_decisions d JOIN backtest_rounds r ON r.report_id = d.report_id "
            "AND r.sequence = d.source_sequence WHERE " + " AND ".join(clauses)
        )
        with self._lock:
            conn = self._require_conn()
            (total,) = conn.execute(f"SELECT COUNT(*) {query}", params).fetchone()
            rows = conn.execute(
                "SELECT d.trading_date, d.kind, d.unit_id, r.summary_json, d.node_id, d.reason, d.security_json, "
                f"d.previous_limit, d.applied_limit {query} "
                "ORDER BY d.trading_date DESC, d.kind = 'reset' ASC, d.seq DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        items = tuple(
            BacktestDecision(
                trading_date=date.fromisoformat(day),
                kind=kind,
                unit_id=uid,
                source=load_json(BacktestRoundSummary, summary),
                node_id=node,
                reason=label,
                security=load_json(Security, security) if security else None,
                previous_limit=Decimal(before) if before is not None else None,
                applied_limit=Decimal(after) if after is not None else None,
            )
            for day, kind, uid, summary, node, label, security, before, after in rows
        )
        return Page(items=items, total=int(total), refreshed_at=refreshed_at)

    def query_rounds(
        self,
        report_id: str,
        *,
        trading_date: date | None = None,
        run_id: str | None = None,
        workflow_id: str | None = None,
        entry_id: str | None = None,
        has_trade_action: bool | None = None,
        has_issue: bool | None = None,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
        refreshed_at: datetime,
    ) -> Page[BacktestRoundSummary]:
        clauses = ["report_id = ?"]
        params: list[object] = [report_id]
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if trading_date is not None:
            clauses.append("trading_date = ?")
            params.append(trading_date.isoformat())
        if workflow_id is not None and workflow_id.strip():
            clauses.append("workflow_id = ?")
            params.append(workflow_id.strip())
        if entry_id is not None and entry_id.strip():
            clauses.append("entry_id = ?")
            params.append(entry_id.strip())
        if has_trade_action is not None:
            clauses.append("has_trade_action = ?")
            params.append(1 if has_trade_action else 0)
        if has_issue is not None:
            clauses.append(f"({_ROUND_ISSUE_SQL})" if has_issue else f"NOT ({_ROUND_ISSUE_SQL})")
        where_sql = " AND ".join(clauses)
        direction = _SQL_SORT_DIR[order]
        with self._lock:
            conn = self._require_conn()
            (total,) = conn.execute(
                f"SELECT COUNT(*) FROM backtest_rounds WHERE {where_sql}",
                params,
            ).fetchone()
            rows = conn.execute(
                f"SELECT summary_json FROM backtest_rounds WHERE {where_sql} ORDER BY sequence {direction} LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            items = tuple(load_json(BacktestRoundSummary, str(r[0])) for r in rows)
            return Page(items=items, total=int(total), refreshed_at=refreshed_at)

    def load_round_detail(
        self,
        report_id: str,
        run_id: str,
    ) -> (
        tuple[
            LockedBacktestConfig,
            tuple[LockedBacktestWorkflowSnapshot, ...],
            BacktestRoundSummary,
            StoredRoundPayload,
            tuple[BacktestOrderRecord, ...],
            tuple[BookedFill, ...],
        ]
        | None
    ):
        with self._lock:
            conn = self._require_conn()
            rep_row = conn.execute(
                "SELECT locked_config_json, locked_workflows_json FROM backtest_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if rep_row is None:
                return None
            rnd_row = conn.execute(
                "SELECT summary_json, detail_payload_json FROM backtest_rounds WHERE report_id = ? AND run_id = ?",
                (report_id, run_id),
            ).fetchone()
            if rnd_row is None:
                return None

            locked_cfg = load_json(LockedBacktestConfig, str(rep_row[0]))
            locked_wfs = load_json(tuple[LockedBacktestWorkflowSnapshot, ...], str(rep_row[1]))
            summary = load_json(BacktestRoundSummary, str(rnd_row[0]))
            payload = load_json(StoredRoundPayload, str(rnd_row[1]))

            round_orders: list[BacktestOrderRecord] = []
            round_fills: list[BookedFill] = []
            if payload.order_ids:
                placeholders = ",".join("?" for _ in payload.order_ids)
                ord_rows = conn.execute(
                    f"""
                    SELECT data_json, booked_fills_json
                    FROM backtest_orders
                    WHERE report_id = ? AND order_id IN ({placeholders})
                    ORDER BY seq ASC
                    """,
                    (report_id, *payload.order_ids),
                ).fetchall()
                for data_json, bf_json in ord_rows:
                    round_orders.append(load_json(BacktestOrderRecord, str(data_json)))
                    round_fills.extend(load_json(tuple[BookedFill, ...], str(bf_json)))

            return locked_cfg, locked_wfs, summary, payload, tuple(round_orders), tuple(round_fills)

    def load_round_port_members(
        self,
        report_id: str,
        run_id: str,
        node_id: str,
        port_id: str,
    ) -> tuple[tuple[Member, ...], tuple[Member, ...]]:
        with self._lock:
            conn = self._require_conn()
            row = conn.execute(
                """
                SELECT delivered_json, skipped_json
                FROM backtest_round_port_members
                WHERE report_id = ? AND run_id = ? AND node_id = ? AND port_id = ?
                """,
                (report_id, run_id, node_id, port_id),
            ).fetchone()
            if row is None:
                return (), ()
            return (
                load_json(tuple[Member, ...], str(row[0])),
                load_json(tuple[Member, ...], str(row[1])),
            )

    def load_all_round_port_members(
        self,
        report_id: str,
        run_id: str,
    ) -> dict[tuple[str, str], tuple[tuple[Member, ...], tuple[Member, ...]]]:
        with self._lock:
            conn = self._require_conn()
            rows = conn.execute(
                """
                SELECT node_id, port_id, delivered_json, skipped_json
                FROM backtest_round_port_members
                WHERE report_id = ? AND run_id = ?
                """,
                (report_id, run_id),
            ).fetchall()
            return {
                (str(nid), str(pid)): (
                    load_json(tuple[Member, ...], str(d_json)),
                    load_json(tuple[Member, ...], str(s_json)),
                )
                for nid, pid, d_json, s_json in rows
            }
