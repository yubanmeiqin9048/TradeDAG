from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection, DatabaseError
from typing import Literal, cast

from pydantic import TypeAdapter
from tradedag_sdk.types import Security

from tradedag.kernel.errors import StorageUnavailable
from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.platform.db.codec import canonical_json
from tradedag.platform.db.schema import SchemaComponent, resource_revision
from tradedag.platform.db.tx_runtime import ChangeRule, read_conn, write_conn
from tradedag.trading.models import (
    AccountBaseline,
    AccountHolding,
    AccountReconciliation,
    AccountResourceIssue,
    AccountSnapshot,
    ExternalFill,
    Reservation,
)

type BlockerScopeKind = Literal["all", "cash", "holdings", "security"]

DATABASE_ERRORS: tuple[type[Exception], ...] = (DatabaseError, StorageUnavailable)

_ACCOUNT_SNAPSHOT = TypeAdapter(AccountSnapshot)
_ACCOUNT_RECONCILIATION = TypeAdapter(AccountReconciliation)
_ACCOUNT_BASELINE = TypeAdapter(AccountBaseline)
_ACCOUNT_HOLDINGS = TypeAdapter(tuple[AccountHolding, ...])
_RESERVATIONS = TypeAdapter(tuple[Reservation, ...])
_EXTERNAL_FILL = TypeAdapter(ExternalFill)


def _issue_row(issue: AccountResourceIssue) -> tuple[str, str, str, str | None, str]:
    market = issue.security.market if issue.security is not None else ""
    code = issue.security.code if issue.security is not None else ""
    return issue.scope, market, code, issue.security.name if issue.security else None, issue.reason


@dataclass(frozen=True)
class AccountBaselineRecord:
    baseline: AccountBaseline
    snapshot: AccountSnapshot
    cash_at_read: Decimal
    holdings_at_read: tuple[AccountHolding, ...]
    reservations_at_read: tuple[Reservation, ...]


@dataclass(frozen=True)
class CollectionCoverage:
    baseline_at: datetime | None
    covered_through: date | None
    checked_at: datetime | None
    reason: str | None


def install_account_tables(conn: Connection) -> None:
    for ddl in (
        "CREATE TABLE wb_account (id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)",
        """CREATE TABLE wb_account_baseline (id INTEGER PRIMARY KEY CHECK(id=1),
            body TEXT NOT NULL, snapshot_id TEXT NOT NULL REFERENCES wb_account(id),
            cash TEXT NOT NULL, holdings TEXT NOT NULL, reservations TEXT NOT NULL)""",
        "CREATE TABLE wb_collection(id INTEGER PRIMARY KEY CHECK(id=1), baseline TEXT, covered TEXT, checked TEXT, reason TEXT)",
        "CREATE TABLE wb_reconciliation(id INTEGER PRIMARY KEY CHECK(id=1), result TEXT NOT NULL)",
        "CREATE TABLE wb_activity_seen(id TEXT PRIMARY KEY, evidence TEXT NOT NULL)",
        "CREATE TABLE wb_collection_blocker(scope TEXT, market TEXT, code TEXT, name TEXT, reason TEXT, PRIMARY KEY(scope,market,code))",
    ):
        conn.execute(ddl)


ACCOUNT_SCHEMA = SchemaComponent(
    name="account",
    tables=(
        "wb_account",
        "wb_account_baseline",
        "wb_collection",
        "wb_reconciliation",
        "wb_activity_seen",
        "wb_collection_blocker",
    ),
    indexes=(),
    install=install_account_tables,
    change_rules=(
        ChangeRule("wb_account", ("snapshot",), ("account",)),
        ChangeRule(
            "wb_account_baseline",
            ("body", "snapshot_id", "cash", "holdings", "reservations"),
            ("account",),
        ),
        ChangeRule("wb_collection", ("baseline", "covered", "checked", "reason"), ("account", "status")),
        ChangeRule("wb_reconciliation", ("result",), ("account", "status")),
        ChangeRule("wb_collection_blocker", ("scope", "market", "code", "name", "reason"), ("account", "status")),
    ),
)


class AccountStore:
    def resource_revision(self, tx: ReadTx) -> int:
        return resource_revision(tx)

    def latest_account(self, tx: ReadTx) -> AccountSnapshot | None:
        row = read_conn(tx).execute("SELECT snapshot FROM wb_account ORDER BY rowid DESC LIMIT 1").fetchone()
        return _ACCOUNT_SNAPSHOT.validate_json(row[0]) if row is not None else None

    def get_account(self, tx: ReadTx, snapshot_id: str) -> AccountSnapshot | None:
        row = read_conn(tx).execute("SELECT snapshot FROM wb_account WHERE id=?", (snapshot_id,)).fetchone()
        return _ACCOUNT_SNAPSHOT.validate_json(row[0]) if row is not None else None

    def insert_account(self, tx: WriteTx, snapshot: AccountSnapshot) -> None:
        write_conn(tx).execute(
            "INSERT INTO wb_account VALUES(?,?)",
            (snapshot.account_snapshot_id, canonical_json(snapshot, adapter=_ACCOUNT_SNAPSHOT)),
        )

    def get_baseline(self, tx: ReadTx) -> AccountBaselineRecord | None:
        row = (
            read_conn(tx)
            .execute(
                """SELECT body,snapshot,cash,holdings,reservations
                   FROM wb_account_baseline JOIN wb_account ON wb_account.id=snapshot_id"""
            )
            .fetchone()
        )
        if row is None:
            return None
        return AccountBaselineRecord(
            baseline=_ACCOUNT_BASELINE.validate_json(row[0]),
            snapshot=_ACCOUNT_SNAPSHOT.validate_json(row[1]),
            cash_at_read=Decimal(row[2]),
            holdings_at_read=_ACCOUNT_HOLDINGS.validate_json(row[3]),
            reservations_at_read=_RESERVATIONS.validate_json(row[4]),
        )

    def baseline_snapshot_id(self, tx: ReadTx) -> str | None:
        row = read_conn(tx).execute("SELECT snapshot_id FROM wb_account_baseline WHERE id=1").fetchone()
        return row[0] if row is not None else None

    def save_baseline(
        self,
        tx: WriteTx,
        baseline: AccountBaseline,
        cash: Decimal,
        holdings: tuple[AccountHolding, ...],
        reservations: tuple[Reservation, ...],
    ) -> None:
        write_conn(tx).execute(
            """INSERT INTO wb_account_baseline VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               body=excluded.body,snapshot_id=excluded.snapshot_id,cash=excluded.cash,
               holdings=excluded.holdings,reservations=excluded.reservations""",
            (
                canonical_json(baseline, adapter=_ACCOUNT_BASELINE),
                baseline.account_snapshot_id,
                str(cash),
                canonical_json(holdings, adapter=_ACCOUNT_HOLDINGS),
                canonical_json(reservations, adapter=_RESERVATIONS),
            ),
        )

    def latest_reconciliation(self, tx: ReadTx) -> AccountReconciliation | None:
        row = read_conn(tx).execute("SELECT result FROM wb_reconciliation WHERE id=1").fetchone()
        return _ACCOUNT_RECONCILIATION.validate_json(row[0]) if row is not None else None

    def save_reconciliation(self, tx: WriteTx, result: AccountReconciliation) -> None:
        write_conn(tx).execute(
            "INSERT INTO wb_reconciliation VALUES(1,?) ON CONFLICT(id) DO UPDATE SET result=excluded.result",
            (canonical_json(result, adapter=_ACCOUNT_RECONCILIATION),),
        )

    def list_blockers(self, tx: ReadTx) -> tuple[AccountResourceIssue, ...]:
        return tuple(
            AccountResourceIssue(
                cast(BlockerScopeKind, scope),
                Security(market, code, name) if scope == "security" else None,
                reason,
            )
            for scope, market, code, name, reason in read_conn(tx).execute(
                "SELECT scope,market,code,name,reason FROM wb_collection_blocker ORDER BY scope,market,code"
            )
        )

    def list_blocker_reasons(self, tx: ReadTx) -> tuple[str, ...]:
        return tuple(
            row[0] for row in read_conn(tx).execute("SELECT DISTINCT reason FROM wb_collection_blocker ORDER BY reason")
        )

    def upsert_blocker(self, tx: WriteTx, issue: AccountResourceIssue) -> None:
        write_conn(tx).execute(
            "INSERT INTO wb_collection_blocker VALUES(?,?,?,?,?) "
            "ON CONFLICT(scope,market,code) DO UPDATE SET name=excluded.name,reason=excluded.reason",
            _issue_row(issue),
        )

    def insert_blocker_if_absent(self, tx: WriteTx, issue: AccountResourceIssue) -> bool:
        cursor = write_conn(tx).execute(
            "INSERT OR IGNORE INTO wb_collection_blocker VALUES(?,?,?,?,?)",
            _issue_row(issue),
        )
        return cursor.rowcount > 0

    def upsert_blockers(self, tx: WriteTx, issues: Sequence[AccountResourceIssue]) -> None:
        if not issues:
            return
        write_conn(tx).executemany(
            "INSERT INTO wb_collection_blocker VALUES(?,?,?,?,?) "
            "ON CONFLICT(scope,market,code) DO UPDATE SET name=excluded.name,reason=excluded.reason",
            (_issue_row(issue) for issue in issues),
        )

    def replace_blockers(self, tx: WriteTx, issues: Sequence[AccountResourceIssue]) -> None:
        conn = write_conn(tx)
        incoming = [_issue_row(issue) for issue in issues]
        existing = set(conn.execute("SELECT scope,market,code,name,reason FROM wb_collection_blocker"))
        if len(incoming) == len(existing) and set(incoming) == existing:
            return
        conn.execute("DELETE FROM wb_collection_blocker")
        if incoming:
            conn.executemany("INSERT INTO wb_collection_blocker VALUES(?,?,?,?,?)", incoming)

    def delete_blockers_by_scope(self, tx: WriteTx, scope: BlockerScopeKind) -> None:
        write_conn(tx).execute("DELETE FROM wb_collection_blocker WHERE scope=?", (scope,))

    def delete_all_blockers_with_reason_prefix(self, tx: WriteTx, prefix: str) -> None:
        write_conn(tx).execute(
            "DELETE FROM wb_collection_blocker WHERE scope='all' AND reason LIKE ?",
            (f"{prefix}%",),
        )

    def get_coverage(self, tx: ReadTx) -> CollectionCoverage:
        row = read_conn(tx).execute("SELECT baseline,covered,checked,reason FROM wb_collection WHERE id=1").fetchone()
        if row is None:
            return CollectionCoverage(None, None, None, None)
        return CollectionCoverage(
            baseline_at=datetime.fromisoformat(row[0]) if row[0] else None,
            covered_through=date.fromisoformat(row[1]) if row[1] else None,
            checked_at=datetime.fromisoformat(row[2]) if row[2] else None,
            reason=row[3],
        )

    def mark_restart_pending(self, tx: WriteTx, reason: str) -> None:
        write_conn(tx).execute("UPDATE wb_collection SET checked=NULL,reason=? WHERE id=1", (reason,))

    def save_coverage(
        self,
        tx: WriteTx,
        *,
        baseline_at: datetime,
        covered_through: date,
        checked_at: datetime,
    ) -> None:
        write_conn(tx).execute(
            "INSERT INTO wb_collection VALUES(1,?,?,?,NULL) "
            "ON CONFLICT(id) DO UPDATE SET baseline=excluded.baseline,"
            "covered=excluded.covered,checked=excluded.checked,reason=NULL",
            (baseline_at.isoformat(), covered_through.isoformat(), checked_at.isoformat()),
        )

    def record_collection_reason(self, tx: WriteTx, reason: str) -> None:
        write_conn(tx).execute(
            "INSERT INTO wb_collection(id,reason) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET reason=excluded.reason",
            (reason,),
        )

    def update_checked_at(self, tx: WriteTx, checked_at: datetime) -> None:
        write_conn(tx).execute("UPDATE wb_collection SET checked=? WHERE id=1", (checked_at.isoformat(),))

    def update_reason(self, tx: WriteTx, reason: str) -> None:
        write_conn(tx).execute("UPDATE wb_collection SET reason=? WHERE id=1", (reason,))

    def has_seen_activity(self, tx: ReadTx, identity: str) -> bool:
        return read_conn(tx).execute("SELECT 1 FROM wb_activity_seen WHERE id=?", (identity,)).fetchone() is not None

    def get_seen_activity(self, tx: ReadTx, identity: str) -> ExternalFill | None:
        row = read_conn(tx).execute("SELECT evidence FROM wb_activity_seen WHERE id=?", (identity,)).fetchone()
        return _EXTERNAL_FILL.validate_json(row[0]) if row is not None else None

    def record_seen_activities(self, tx: WriteTx, items: Sequence[tuple[str, ExternalFill]]) -> None:
        if not items:
            return
        write_conn(tx).executemany(
            "INSERT OR IGNORE INTO wb_activity_seen VALUES(?,?)",
            ((identity, _EXTERNAL_FILL.dump_json(fill).decode()) for identity, fill in items),
        )


__all__ = [
    "ACCOUNT_SCHEMA",
    "DATABASE_ERRORS",
    "AccountBaselineRecord",
    "AccountStore",
    "BlockerScopeKind",
    "CollectionCoverage",
    "install_account_tables",
]
