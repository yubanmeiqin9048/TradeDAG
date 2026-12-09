"""
内部过渡桥接模块：在票据 #222–#230 逐域迁移期间，为尚未迁入 storage 的模块与建表函数提供同库、同事务的临时接入点。

所有过渡依赖集中在此模块以便枚举与追踪；最终收尾（#231）必须删除整个模块并确认零残留引用。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

from pydantic import TypeAdapter

from contracts.common import Security
from contracts.ledger import (
    AccountBaseline,
    AccountHolding,
    AccountReconciliation,
    AccountResourceIssue,
    AccountSnapshot,
    Reservation,
)
from contracts.runtime import ReadTx, WriteTx

from .account_state import initialize_legacy_account_tables
from .change_tracking import ChangeRule
from .schema import SchemaComponent
from .tx import _read_conn, _write_conn

_ACCOUNT_SNAPSHOT = TypeAdapter(AccountSnapshot)
_ACCOUNT_RECONCILIATION = TypeAdapter(AccountReconciliation)
_ACCOUNT_BASELINE = TypeAdapter(AccountBaseline)
_ACCOUNT_HOLDINGS = TypeAdapter(tuple[AccountHolding, ...])
_RESERVATIONS = TypeAdapter(tuple[Reservation, ...])


def _canonical_json[T](adapter: TypeAdapter[T], value: T) -> str:
    return json.dumps(adapter.dump_python(value, mode="json"), sort_keys=True, ensure_ascii=False)


def legacy_read_conn(tx: ReadTx) -> sqlite3.Connection:
    """
    从当前活动只读或可写短事务中提取同一底层连接，供尚未迁移的只读 SQL 过渡复用。

    :param tx: 外层工作单元提供的活动事务句柄。
    :return: 与外层事务共享的底层 SQLite 连接；不另开连接、不形成独立事务。
    :raises TransactionError: 事务句柄无效或已结束时抛出。
    """
    return _read_conn(tx)


def legacy_write_conn(tx: WriteTx) -> sqlite3.Connection:
    """
    从当前活动写事务中提取同一底层连接，供尚未迁移的写入 SQL 过渡复用；只读事务会被运行时拒绝。

    :param tx: 外层工作单元提供的活动写事务句柄。
    :return: 与外层事务共享的底层 SQLite 连接；不另开连接、不双写、不形成独立提交。
    :raises TransactionError: 传入只读事务、无效句柄或已结束事务时抛出。
    """
    return _write_conn(tx)


@dataclass(frozen=True)
class LegacyAccountBaselineRecord:
    """
    过渡桥接（#228）：账户推算基准与对应实测快照的组合记录。
    """

    baseline: AccountBaseline
    snapshot: AccountSnapshot
    cash_at_read: Decimal
    holdings_at_read: tuple[AccountHolding, ...]
    reservations_at_read: tuple[Reservation, ...]


class LegacyAccountBridge:
    """
    过渡桥接（#228）：在账户核对模块抽取前，为 portfolio/ledger.py 保留对
    wb_account、wb_account_baseline、wb_reconciliation、wb_collection_blocker
    的同事务访问；这些表归属账户核对域，不迁入 PortfolioStore，#228 完成后整体移除。
    """

    def latest_account(self, tx: ReadTx) -> AccountSnapshot | None:
        """
        过渡桥接（#228）：读取最近保存的账户快照。
        """
        row = _read_conn(tx).execute("SELECT snapshot FROM wb_account ORDER BY rowid DESC LIMIT 1").fetchone()
        return _ACCOUNT_SNAPSHOT.validate_json(row[0]) if row is not None else None

    def get_account(self, tx: ReadTx, snapshot_id: str) -> AccountSnapshot | None:
        """
        过渡桥接（#228）：按快照身份读取已保存账户快照。
        """
        row = _read_conn(tx).execute("SELECT snapshot FROM wb_account WHERE id=?", (snapshot_id,)).fetchone()
        return _ACCOUNT_SNAPSHOT.validate_json(row[0]) if row is not None else None

    def insert_account(self, tx: WriteTx, snapshot: AccountSnapshot) -> None:
        """
        过渡桥接（#228）：保存一条新账户快照记录。
        """
        _write_conn(tx).execute(
            "INSERT INTO wb_account VALUES(?,?)",
            (snapshot.account_snapshot_id, _canonical_json(_ACCOUNT_SNAPSHOT, snapshot)),
        )

    def latest_reconciliation(self, tx: ReadTx) -> AccountReconciliation | None:
        """
        过渡桥接（#228）：读取最近一次完整核对结果。
        """
        row = _read_conn(tx).execute("SELECT result FROM wb_reconciliation WHERE id=1").fetchone()
        return _ACCOUNT_RECONCILIATION.validate_json(row[0]) if row is not None else None

    def get_account_baseline(self, tx: ReadTx) -> LegacyAccountBaselineRecord | None:
        """
        过渡桥接（#228）：读取当前推算基准及其关联的实测账户快照。
        """
        row = (
            _read_conn(tx)
            .execute(
                """SELECT body,snapshot,cash,holdings,reservations
                   FROM wb_account_baseline JOIN wb_account ON wb_account.id=snapshot_id"""
            )
            .fetchone()
        )
        if row is None:
            return None
        return LegacyAccountBaselineRecord(
            baseline=_ACCOUNT_BASELINE.validate_json(row[0]),
            snapshot=_ACCOUNT_SNAPSHOT.validate_json(row[1]),
            cash_at_read=Decimal(row[2]),
            holdings_at_read=_ACCOUNT_HOLDINGS.validate_json(row[3]),
            reservations_at_read=_RESERVATIONS.validate_json(row[4]),
        )

    def save_account_baseline(
        self,
        tx: WriteTx,
        baseline: AccountBaseline,
        cash: Decimal,
        holdings: tuple[AccountHolding, ...],
        reservations: tuple[Reservation, ...],
    ) -> None:
        """
        过渡桥接（#228）：保存或更新账户推算基准快照及对应账本余额与在途预占。
        """
        _write_conn(tx).execute(
            """INSERT INTO wb_account_baseline VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               body=excluded.body,snapshot_id=excluded.snapshot_id,cash=excluded.cash,
               holdings=excluded.holdings,reservations=excluded.reservations""",
            (
                _canonical_json(_ACCOUNT_BASELINE, baseline),
                baseline.account_snapshot_id,
                str(cash),
                _canonical_json(_ACCOUNT_HOLDINGS, holdings),
                _canonical_json(_RESERVATIONS, reservations),
            ),
        )

    def baseline_snapshot_id(self, tx: ReadTx) -> str | None:
        """
        过渡桥接（#228）：读取当前账户推算基准绑定的快照身份。
        """
        row = _read_conn(tx).execute("SELECT snapshot_id FROM wb_account_baseline WHERE id=1").fetchone()
        return row[0] if row is not None else None

    def list_collection_blockers(self, tx: ReadTx) -> tuple[AccountResourceIssue, ...]:
        """
        过渡桥接（#228）：按稳定顺序读取当前采集阻断范围列表。
        """
        return tuple(
            AccountResourceIssue(
                cast(Literal["all", "cash", "holdings", "security"], scope),
                Security(market, code) if scope == "security" else None,
                reason,
            )
            for scope, market, code, reason in _read_conn(tx).execute(
                "SELECT scope,market,code,reason FROM wb_collection_blocker ORDER BY scope,market,code"
            )
        )


def _install_legacy_sources(conn: sqlite3.Connection) -> None:
    from market.source_store import create_tables

    create_tables(conn)


def _install_legacy_workflows(conn: sqlite3.Connection) -> None:
    from scheduler.store import create_tables

    create_tables(conn)


def _install_legacy_execution(conn: sqlite3.Connection) -> None:
    from execution_rules.store import initialize_schema

    initialize_schema(conn)


LEGACY_SCHEMA_COMPONENTS: tuple[SchemaComponent, ...] = (
    SchemaComponent(
        name="legacy_sources",
        tables=("source_publications",),
        indexes=(),
        install=_install_legacy_sources,
    ),
    SchemaComponent(
        name="legacy_workflows",
        tables=(
            "wf_workflows",
            "wf_revisions",
            "wf_entries",
            "wf_schedule_checks",
            "wf_runs",
            "wf_results",
            "wf_members",
        ),
        indexes=("wf_skips", "wf_trigger_once", "wf_one_active"),
        install=_install_legacy_workflows,
        change_rules=(
            ChangeRule("wf_workflows", ("revision", "data"), ("workflows",)),
            ChangeRule("wf_revisions", ("workflow", "data"), ("workflows",)),
            ChangeRule("wf_entries", ("name", "paused", "authorized", "config"), ("workflows",)),
            ChangeRule("wf_runs", ("data",), ("runs",)),
            ChangeRule("wf_results", ("data",), ("runs",)),
            ChangeRule("wf_schedule_checks", ("data",), ("runs",)),
        ),
    ),
    SchemaComponent(
        name="legacy_account_state",
        tables=(
            "wb_account",
            "wb_account_baseline",
            "wb_collection",
            "wb_reconciliation",
            "wb_activity_seen",
            "wb_collection_blocker",
        ),
        indexes=(),
        install=initialize_legacy_account_tables,
        change_rules=(
            ChangeRule("wb_account", ("snapshot",), ("account",)),
            ChangeRule(
                "wb_account_baseline", ("body", "snapshot_id", "cash", "holdings", "reservations"), ("account",)
            ),
            ChangeRule("wb_collection", ("baseline", "covered", "checked", "reason"), ("account", "status")),
            ChangeRule("wb_reconciliation", ("result",), ("account", "status")),
            ChangeRule("wb_collection_blocker", ("scope", "market", "code", "reason"), ("account", "status")),
        ),
    ),
    SchemaComponent(
        name="legacy_execution",
        tables=(
            "ex_batch",
            "ex_plan",
            "ex_order",
            "ex_fill",
            "ex_evidence",
            "ex_account",
            "ex_origin",
            "ex_command",
            "ex_manual_evidence",
            "ex_resource_rejection",
            "ex_decision",
        ),
        indexes=("ex_one_batch", "ex_one_order"),
        install=_install_legacy_execution,
        resource_triggers=("ex_order",),
        change_rules=(
            ChangeRule("ex_batch", ("body",), ("runs",)),
            ChangeRule("ex_plan", ("body",), ("plans",)),
            ChangeRule("ex_order", ("body",), ("orders",)),
            ChangeRule("ex_fill", ("body",), ("orders",)),
            ChangeRule("ex_evidence", ("body",), ("orders",)),
            ChangeRule("ex_account", ("account_id",), ("account",)),
        ),
    ),
)
