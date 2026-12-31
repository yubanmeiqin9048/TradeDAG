from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection, DatabaseError, IntegrityError
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import TypeAdapter
from tradedag_sdk.types import BEIJING, Problem, Rejected, Security, Side

from tradedag.kernel.errors import StorageUnavailable
from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.kernel.types import SortOrder
from tradedag.platform.db.schema import ResourceTrigger, SchemaComponent, resource_revision
from tradedag.platform.db.tx_runtime import ChangeRule, read_conn, write_conn
from tradedag.trading.models import (
    Batch,
    BookedFill,
    BoundOrigin,
    ExecutionFunnelRaw,
    FunnelPlanRow,
    OpenOrderSnapshot,
    Order,
    OrderOrigin,
    OrderSummary,
    PendingResourceRejection,
    Plan,
    PlanningDecision,
    PlanningSkip,
    SimulatedMatch,
    TerminalOrderEvidence,
    TradingEnvironment,
)
from tradedag.trading.venues.sim_realtime import SimBookSide, SimulatedBaseline

type PlanStatus = Literal["preview", "pending", "authorized", "invalid", "submitted"]
type ReconciliationStatus = Literal["tracking", "needs_evidence", "reconciled"]
type SendState = Literal["not_sent", "possibly_sent", "terminal_received"]
type ResourceRejectionState = Literal["pending", "checking", "checked"]
type FillSortKey = Literal["time", "price", "shares", "amount"]

_SQL_SORT_DIR: dict[SortOrder, Literal["ASC", "DESC"]] = {"asc": "ASC", "desc": "DESC"}

DATABASE_ERRORS: tuple[type[Exception], ...] = (DatabaseError, StorageUnavailable)

_BATCH = TypeAdapter(Batch)
_PLAN = TypeAdapter(Plan)
_ORDER = TypeAdapter(Order)
_FILL = TypeAdapter(BookedFill)
_EVIDENCE = TypeAdapter(TerminalOrderEvidence)
_SIM_MATCH = TypeAdapter(SimulatedMatch)
_SIM_BASELINE = TypeAdapter(SimulatedBaseline)

_NOT_FOUND_MESSAGE = "指定的交易记录不存在"
_BOUND_ACCOUNT_ROW_ID = 1


def _bound_account_id(conn: Connection) -> str | None:
    row = conn.execute("SELECT account_id FROM ex_account WHERE id=?", (_BOUND_ACCOUNT_ROW_ID,)).fetchone()
    return None if row is None else str(row[0])


@dataclass(frozen=True)
class FillRecordRow:
    fill: BookedFill
    order: Order
    plan: Plan
    batch: Batch
    filled_at: datetime | None


def install_execution_tables(conn: Connection) -> None:
    for sql in (
        "CREATE TABLE ex_batch(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_plan(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_order(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_fill(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_evidence(id TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)",
        "CREATE TABLE ex_account(id INTEGER PRIMARY KEY CHECK(id=1), account_id TEXT NOT NULL)",
        "CREATE UNIQUE INDEX ex_one_batch ON ex_batch(json_extract(body,'$.run_id'))",
        "CREATE UNIQUE INDEX ex_one_order ON ex_order(json_extract(body,'$.plan_id'))",
        "CREATE TABLE ex_origin(id TEXT PRIMARY KEY REFERENCES ex_order(id), day TEXT NOT NULL, external_id TEXT, UNIQUE(day,external_id))",
        "CREATE TABLE ex_command(action TEXT, target TEXT, key TEXT, body TEXT NOT NULL, PRIMARY KEY(action,target,key))",
        "CREATE TABLE ex_manual_evidence(evidence_id TEXT PRIMARY KEY REFERENCES ex_evidence(id))",
        "CREATE TABLE ex_resource_rejection(order_id TEXT PRIMARY KEY REFERENCES ex_order(id), state TEXT NOT NULL)",
        "CREATE TABLE ex_decision(batch_id TEXT REFERENCES ex_batch(id), intent_id TEXT, reason TEXT NOT NULL, basis TEXT NOT NULL, PRIMARY KEY(batch_id,intent_id))",
        "CREATE TABLE ex_sim_consumption(unit_id TEXT NOT NULL, cycle_id TEXT NOT NULL, update_id TEXT NOT NULL, side TEXT NOT NULL, rank INTEGER NOT NULL, consumed_shares INTEGER NOT NULL, PRIMARY KEY(unit_id,cycle_id,update_id,side,rank))",
        "CREATE TABLE ex_sim_match(id TEXT PRIMARY KEY NOT NULL, order_id TEXT NOT NULL REFERENCES ex_order(id), body TEXT NOT NULL)",
        "CREATE INDEX ex_sim_match_order ON ex_sim_match(order_id)",
        "CREATE TABLE ex_sim_baseline(order_id TEXT PRIMARY KEY REFERENCES ex_order(id), body TEXT NOT NULL)",
    ):
        conn.execute(sql)


EXECUTION_SCHEMA = SchemaComponent(
    name="execution",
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
        "ex_sim_consumption",
        "ex_sim_match",
        "ex_sim_baseline",
    ),
    indexes=("ex_one_batch", "ex_one_order", "ex_sim_match_order"),
    install=install_execution_tables,
    resource_triggers=(
        ResourceTrigger(
            "ex_order",
            "UPDATE",
            "COALESCE(json_extract(NEW.body,'$.environment'),'live')='live' "
            "AND json_extract(NEW.body,'$.termination') IN ('rejected','not_sent','filled','remainder_cancelled') "
            "AND NEW.body != OLD.body",
        ),
    ),
    change_rules=(
        ChangeRule("ex_batch", ("body",), ("runs",)),
        ChangeRule("ex_plan", ("body",), ("plans",)),
        ChangeRule("ex_order", ("body",), ("orders",)),
        ChangeRule("ex_fill", ("body",), ("orders",)),
        ChangeRule("ex_evidence", ("body",), ("orders",)),
        ChangeRule("ex_sim_match", ("body",), ("orders",)),
        ChangeRule("ex_account", ("account_id",), ("account",)),
    ),
)


def _decision_basis(decision: PlanningDecision) -> str:
    payload: dict[str, object] = {}
    if decision.blocking_plan_id is not None:
        payload["blocking_plan_id"] = decision.blocking_plan_id
    if decision.blocking_order_id is not None:
        payload["blocking_order_id"] = decision.blocking_order_id
    if decision.conflicting_intent_ids:
        payload["conflicting_intent_ids"] = list(decision.conflicting_intent_ids)
    if decision.conflicting_node_ids:
        payload["conflicting_node_ids"] = list(decision.conflicting_node_ids)
    if not payload:
        return "{}"
    return json.dumps(payload, ensure_ascii=False)


class ExecutionStore:
    def resource_revision(self, tx: ReadTx) -> int:
        return resource_revision(tx)

    def save_batch(self, tx: WriteTx, batch: Batch) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_batch(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (batch.batch_id, _BATCH.dump_json(batch).decode()),
        )

    def find_batch(self, tx: ReadTx, batch_id: str) -> Batch | None:
        row = read_conn(tx).execute("SELECT body FROM ex_batch WHERE id=?", (batch_id,)).fetchone()
        return None if row is None else _BATCH.validate_json(row[0])

    def get_batch(self, tx: ReadTx, batch_id: str) -> Batch:
        batch = self.find_batch(tx, batch_id)
        if batch is None:
            raise Rejected(Problem("not_found", _NOT_FOUND_MESSAGE))
        return batch

    def list_batches(self, tx: ReadTx, *, run_id: str | None = None) -> tuple[Batch, ...]:
        if run_id is None:
            rows = read_conn(tx).execute("SELECT body FROM ex_batch ORDER BY rowid")
        else:
            rows = read_conn(tx).execute(
                "SELECT body FROM ex_batch WHERE json_extract(body,'$.run_id')=? ORDER BY rowid",
                (run_id,),
            )
        return tuple(_BATCH.validate_json(row[0]) for row in rows)

    def insert_decisions(self, tx: WriteTx, batch_id: str, decisions: Sequence[PlanningDecision]) -> None:
        if not decisions:
            return
        write_conn(tx).executemany(
            "INSERT INTO ex_decision(batch_id,intent_id,reason,basis) VALUES (?,?,?,?)",
            ((batch_id, item.intent_id, item.reason, _decision_basis(item)) for item in decisions),
        )

    def list_batch_skips(self, tx: ReadTx, batch_id: str, *, exclude_reason: str) -> tuple[PlanningSkip, ...]:
        rows = read_conn(tx).execute(
            "SELECT intent_id, reason, basis FROM ex_decision WHERE batch_id=? AND reason<>? ORDER BY rowid",
            (batch_id, exclude_reason),
        )
        result: list[PlanningSkip] = []
        for intent_id, reason, raw_basis in rows:
            basis = json.loads(raw_basis) if raw_basis else {}
            result.append(
                PlanningSkip(
                    intent_id=intent_id,
                    reason=reason,
                    blocking_plan_id=basis.get("blocking_plan_id"),
                    blocking_order_id=basis.get("blocking_order_id"),
                    conflicting_intent_ids=tuple(basis.get("conflicting_intent_ids") or ()),
                    conflicting_node_ids=tuple(basis.get("conflicting_node_ids") or ()),
                )
            )
        return tuple(result)

    def save_plan(self, tx: WriteTx, plan: Plan) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_plan(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (plan.plan_id, _PLAN.dump_json(plan).decode()),
        )

    def find_plan(self, tx: ReadTx, plan_id: str) -> Plan | None:
        row = read_conn(tx).execute("SELECT body FROM ex_plan WHERE id=?", (plan_id,)).fetchone()
        return None if row is None else _PLAN.validate_json(row[0])

    def get_plan(self, tx: ReadTx, plan_id: str) -> Plan:
        plan = self.find_plan(tx, plan_id)
        if plan is None:
            raise Rejected(Problem("not_found", _NOT_FOUND_MESSAGE))
        return plan

    def list_plans(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        status: PlanStatus | None = None,
        reason: str | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]:
        clauses: list[str] = []
        args: list[str] = []
        if batch_id is not None:
            clauses.append("json_extract(body,'$.batch_id')=?")
            args.append(batch_id)
        if unit_id is not None:
            clauses.append("json_extract(body,'$.position.unit_id')=?")
            args.append(unit_id)
        if cycle_id is not None:
            clauses.append("json_extract(body,'$.cycle_id')=?")
            args.append(cycle_id)
        if status is not None:
            clauses.append("json_extract(body,'$.status')=?")
            args.append(status)
        if reason is not None:
            clauses.append("json_extract(body,'$.reason')=?")
            args.append(reason)
        if environment is not None:
            clauses.append("COALESCE(json_extract(body,'$.environment'),'live')=?")
            args.append(environment)
        where = " AND ".join(clauses) if clauses else "1"
        rows = read_conn(tx).execute(f"SELECT body FROM ex_plan WHERE {where} ORDER BY rowid", args)
        return tuple(_PLAN.validate_json(row[0]) for row in rows)

    def list_plans_page(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        status: PlanStatus | None = None,
        reason: str | None = None,
        environment: TradingEnvironment | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Plan, ...], int]:
        clauses: list[str] = []
        args: list[str | int] = []
        if batch_id is not None:
            clauses.append("json_extract(body,'$.batch_id')=?")
            args.append(batch_id)
        if unit_id is not None:
            clauses.append("json_extract(body,'$.position.unit_id')=?")
            args.append(unit_id)
        if cycle_id is not None:
            clauses.append("json_extract(body,'$.cycle_id')=?")
            args.append(cycle_id)
        if status is not None:
            clauses.append("json_extract(body,'$.status')=?")
            args.append(status)
        if reason is not None:
            clauses.append("json_extract(body,'$.reason')=?")
            args.append(reason)
        if environment is not None:
            clauses.append("COALESCE(json_extract(body,'$.environment'),'live')=?")
            args.append(environment)
        where = " AND ".join(clauses) if clauses else "1"
        conn = read_conn(tx)
        total = int(conn.execute(f"SELECT COUNT(*) FROM ex_plan WHERE {where}", args).fetchone()[0])
        if total == 0 or offset >= total:
            return (), total
        if status == "invalid":
            rows = conn.execute(
                f"SELECT id, json_extract(body,'$.deadline') FROM ex_plan WHERE {where} ORDER BY rowid DESC",
                args,
            ).fetchall()
            rows.sort(key=lambda item: datetime.fromisoformat(str(item[1])), reverse=True)
            page_ids = tuple(str(pid) for pid, _ in rows[offset : offset + limit])
            if not page_ids:
                return (), total
            placeholders = ",".join("?" for _ in page_ids)
            body_by_id = {
                str(pid): _PLAN.validate_json(body)
                for pid, body in conn.execute(f"SELECT id, body FROM ex_plan WHERE id IN ({placeholders})", page_ids)
            }
            return tuple(body_by_id[pid] for pid in page_ids if pid in body_by_id), total
        rows = conn.execute(
            f"SELECT body FROM ex_plan WHERE {where} ORDER BY rowid LIMIT ? OFFSET ?",
            [*args, limit, offset],
        )
        return tuple(_PLAN.validate_json(row[0]) for row in rows), total

    def list_unsent_plans(self, tx: ReadTx) -> tuple[Plan, ...]:
        rows = read_conn(tx).execute(
            "SELECT body FROM ex_plan "
            "WHERE json_extract(body,'$.status') IN ('pending','authorized') "
            "ORDER BY CASE json_extract(body,'$.status') WHEN 'pending' THEN 0 ELSE 1 END, rowid"
        )
        return tuple(_PLAN.validate_json(row[0]) for row in rows)

    def save_order(self, tx: WriteTx, order: Order) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_order(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (order.order_id, _ORDER.dump_json(order).decode()),
        )

    def find_order(self, tx: ReadTx, order_id: str) -> Order | None:
        row = read_conn(tx).execute("SELECT body FROM ex_order WHERE id=?", (order_id,)).fetchone()
        return None if row is None else _ORDER.validate_json(row[0])

    def get_order(self, tx: ReadTx, order_id: str) -> Order:
        order = self.find_order(tx, order_id)
        if order is None:
            raise Rejected(Problem("not_found", _NOT_FOUND_MESSAGE))
        return order

    def find_order_by_plan(self, tx: ReadTx, plan_id: str) -> Order | None:
        row = (
            read_conn(tx)
            .execute("SELECT body FROM ex_order WHERE json_extract(body,'$.plan_id')=?", (plan_id,))
            .fetchone()
        )
        return None if row is None else _ORDER.validate_json(row[0])

    def list_orders(
        self,
        tx: ReadTx,
        *,
        plan_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        reconciliation: ReconciliationStatus | None = None,
        send_state: SendState | None = None,
        environment: TradingEnvironment | None = None,
        open_only: bool = False,
        limit: int | None = None,
    ) -> tuple[Order, ...]:
        clauses: list[str] = []
        args: list[str | int] = []
        if plan_id is not None:
            clauses.append("json_extract(o.body,'$.plan_id')=?")
            args.append(plan_id)
        if reconciliation is not None:
            clauses.append("json_extract(o.body,'$.reconciliation')=?")
            args.append(reconciliation)
        if open_only:
            clauses.append("json_extract(o.body,'$.reconciliation')<>'reconciled'")
        if send_state is not None:
            clauses.append("json_extract(o.body,'$.send_state')=?")
            args.append(send_state)
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        join = ""
        if unit_id is not None or cycle_id is not None:
            join = " JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id')"
            if unit_id is not None:
                clauses.append("json_extract(p.body,'$.position.unit_id')=?")
                args.append(unit_id)
            if cycle_id is not None:
                clauses.append("json_extract(p.body,'$.cycle_id')=?")
                args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        limit_sql = ""
        if limit is not None:
            limit_sql = " LIMIT ?"
            args.append(limit)
        rows = read_conn(tx).execute(
            f"SELECT o.body FROM ex_order o{join} WHERE {where} ORDER BY o.rowid{limit_sql}", args
        )
        return tuple(_ORDER.validate_json(row[0]) for row in rows)

    def list_orders_page(
        self,
        tx: ReadTx,
        *,
        plan_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        reconciliation: ReconciliationStatus | None = None,
        send_state: SendState | None = None,
        environment: TradingEnvironment | None = None,
        open_only: bool = False,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Order, ...], int]:
        clauses: list[str] = []
        args: list[str | int] = []
        if plan_id is not None:
            clauses.append("json_extract(o.body,'$.plan_id')=?")
            args.append(plan_id)
        if reconciliation is not None:
            clauses.append("json_extract(o.body,'$.reconciliation')=?")
            args.append(reconciliation)
        if open_only:
            clauses.append("json_extract(o.body,'$.reconciliation')<>'reconciled'")
        if send_state is not None:
            clauses.append("json_extract(o.body,'$.send_state')=?")
            args.append(send_state)
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        join = ""
        if unit_id is not None or cycle_id is not None:
            join = " JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id')"
            if unit_id is not None:
                clauses.append("json_extract(p.body,'$.position.unit_id')=?")
                args.append(unit_id)
            if cycle_id is not None:
                clauses.append("json_extract(p.body,'$.cycle_id')=?")
                args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        conn = read_conn(tx)
        total = int(conn.execute(f"SELECT COUNT(*) FROM ex_order o{join} WHERE {where}", args).fetchone()[0])
        if total == 0 or offset >= total:
            return (), total
        direction = _SQL_SORT_DIR[order]
        rows = conn.execute(
            f"SELECT o.body FROM ex_order o{join} WHERE {where} ORDER BY o.rowid {direction} LIMIT ? OFFSET ?",
            [*args, limit, offset],
        )
        return tuple(_ORDER.validate_json(row[0]) for row in rows), total

    def list_open_orders(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...] = (),
        workflow_id: str | None = None,
        side: Side | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
    ) -> tuple[OpenOrderSnapshot, ...]:
        conn = read_conn(tx)
        raw_rows = conn.execute(
            "SELECT o.body, p.body, b.body "
            "FROM ex_order o "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "JOIN ex_batch b ON b.id=json_extract(p.body,'$.batch_id') "
            "WHERE json_extract(o.body,'$.reconciliation')<>'reconciled' "
            "ORDER BY o.rowid"
        ).fetchall()
        if not raw_rows:
            return ()
        scoped_units = set(unit_ids) if unit_ids else None
        matched: list[tuple[Order, Plan, Batch]] = []
        for ob, pb, bb in raw_rows:
            order = _ORDER.validate_json(ob)
            plan = _PLAN.validate_json(pb)
            batch = _BATCH.validate_json(bb)
            uid = plan.position.unit_id
            if scoped_units is not None and uid not in scoped_units:
                continue
            if workflow_id is not None and batch.workflow_id != workflow_id:
                continue
            if side is not None and plan.side != side:
                continue
            if (
                active_cycles is not None
                and order.environment == "simulated"
                and uid in active_cycles
                and plan.cycle_id != active_cycles[uid]
            ):
                continue
            matched.append((order, plan, batch))
        if not matched:
            return ()
        live_ids = tuple(dict.fromkeys(o.order_id for o, _, _ in matched if o.environment == "live"))
        live_submitted: dict[str, datetime] = {}
        if live_ids:
            placeholders = ",".join("?" for _ in live_ids)
            for (raw_ev,) in conn.execute(
                f"SELECT body FROM ex_evidence WHERE json_extract(body,'$.order_id') IN ({placeholders}) ORDER BY rowid",
                live_ids,
            ):
                ev = _EVIDENCE.validate_json(raw_ev)
                live_submitted.setdefault(ev.order_id, ev.observed_at)
        snapshots: list[OpenOrderSnapshot] = []
        for order, plan, batch in matched:
            if order.environment == "simulated":
                submitted_at = order.effective_at or plan.generated_at
            else:
                submitted_at = live_submitted.get(order.order_id, plan.generated_at)
            remaining = max(0, plan.shares - order.filled_shares)
            if order.cancel_state == "requested":
                status: Literal["open", "partial_filled", "cancel_requested", "cancel_unknown", "unknown"] = (
                    "cancel_requested"
                )
            elif order.cancel_state == "unknown":
                status = "cancel_unknown"
            elif (
                order.send_state == "possibly_sent"
                or order.termination == "unknown"
                or order.reconciliation == "needs_evidence"
            ):
                status = "unknown"
            elif order.filled_shares > 0:
                status = "partial_filled"
            else:
                status = "open"
            snapshots.append(
                OpenOrderSnapshot(
                    order_id=order.order_id,
                    plan_id=plan.plan_id,
                    workflow_id=batch.workflow_id,
                    source_node_id=plan.main_node_id,
                    unit_id=plan.position.unit_id,
                    environment=order.environment,
                    cycle_id=plan.cycle_id,
                    security=plan.position.security,
                    side=plan.side,
                    order_price=plan.limit_price,
                    order_shares=plan.shares,
                    filled_shares=order.filled_shares,
                    remaining_shares=remaining,
                    submitted_at=submitted_at,
                    status=status,
                    reconciliation=order.reconciliation,
                    termination=order.termination,
                    cancel_state=order.cancel_state,
                )
            )
        return tuple(snapshots)

    def list_unreconciled_orders(
        self, tx: ReadTx, *, environment: TradingEnvironment | None = None
    ) -> tuple[Order, ...]:
        if environment is None:
            rows = read_conn(tx).execute(
                "SELECT body FROM ex_order WHERE json_extract(body,'$.reconciliation')<>'reconciled' ORDER BY rowid"
            )
        else:
            rows = read_conn(tx).execute(
                "SELECT body FROM ex_order WHERE json_extract(body,'$.reconciliation')<>'reconciled' "
                "AND COALESCE(json_extract(body,'$.environment'),'live')=? ORDER BY rowid",
                (environment,),
            )
        return tuple(_ORDER.validate_json(row[0]) for row in rows)

    def order_summary(
        self,
        tx: ReadTx,
        *,
        refreshed_at: datetime,
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
    ) -> OrderSummary:
        clauses: list[str] = []
        args: list[str] = []
        join = ""
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        if unit_id is not None or cycle_id is not None:
            join = " JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id')"
            if unit_id is not None:
                clauses.append("json_extract(p.body,'$.position.unit_id')=?")
                args.append(unit_id)
            if cycle_id is not None:
                clauses.append("json_extract(p.body,'$.cycle_id')=?")
                args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        row = (
            read_conn(tx)
            .execute(
                "SELECT "
                "COUNT(*), "
                "COALESCE(SUM(CASE WHEN json_extract(o.body,'$.reconciliation')='tracking' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN json_extract(o.body,'$.reconciliation')='needs_evidence' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN json_extract(o.body,'$.reconciliation')='reconciled' THEN 1 ELSE 0 END), 0), "
                "COALESCE(SUM(CASE WHEN json_extract(o.body,'$.reconciliation')='tracking' "
                "AND json_extract(o.body,'$.send_state')='possibly_sent' THEN 1 ELSE 0 END), 0) "
                f"FROM ex_order o{join} WHERE {where}",
                args,
            )
            .fetchone()
        )
        total, tracking, needs_evidence, reconciled, possibly_sent = row if row is not None else (0, 0, 0, 0, 0)
        return OrderSummary(
            total=int(total),
            tracking=int(tracking),
            needs_evidence=int(needs_evidence),
            reconciled=int(reconciled),
            possibly_sent=int(possibly_sent),
            refreshed_at=refreshed_at,
        )

    def insert_origin(self, tx: WriteTx, order_id: str, trading_date: date) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_origin(id,day) VALUES (?,?)",
            (order_id, trading_date.isoformat()),
        )

    def bind_origin_external_id(self, tx: WriteTx, order_id: str, external_order_id: str) -> None:
        try:
            write_conn(tx).execute(
                "UPDATE ex_origin SET external_id=? WHERE id=?",
                (external_order_id, order_id),
            )
        except IntegrityError as exc:
            raise Rejected(Problem("invalid", "外部原单已绑定到另一张本地原单")) from exc

    def get_order_origin(self, tx: ReadTx, order_id: str) -> OrderOrigin:
        row = (
            read_conn(tx)
            .execute(
                "SELECT o.body, p.body, g.day, g.external_id "
                "FROM ex_order o "
                "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
                "JOIN ex_origin g ON g.id=o.id "
                "WHERE o.id=?",
                (order_id,),
            )
            .fetchone()
        )
        if row is None:
            raise Rejected(Problem("not_found", _NOT_FOUND_MESSAGE))
        return OrderOrigin(
            order=_ORDER.validate_json(row[0]),
            plan=_PLAN.validate_json(row[1]),
            trading_date=date.fromisoformat(row[2]),
            external_order_id=row[3],
        )

    def list_bound_origins(self, tx: ReadTx) -> tuple[BoundOrigin, ...]:
        rows = read_conn(tx).execute(
            "SELECT g.day, g.external_id, g.id, p.body "
            "FROM ex_origin g "
            "JOIN ex_order o ON o.id=g.id "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "WHERE g.external_id IS NOT NULL "
            "AND COALESCE(json_extract(o.body,'$.environment'),'live')='live' "
            "ORDER BY g.rowid"
        )
        return tuple(
            BoundOrigin(
                trading_date=date.fromisoformat(day),
                external_order_id=external_id,
                order_id=order_id,
                plan=_PLAN.validate_json(plan_body),
            )
            for day, external_id, order_id, plan_body in rows
        )

    def list_order_origins(
        self, tx: ReadTx, *, environment: TradingEnvironment | None = None
    ) -> tuple[OrderOrigin, ...]:
        if environment is None:
            rows = read_conn(tx).execute(
                "SELECT o.body, p.body, g.day, g.external_id "
                "FROM ex_order o "
                "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
                "JOIN ex_origin g ON g.id=o.id "
                "ORDER BY o.rowid"
            )
        else:
            rows = read_conn(tx).execute(
                "SELECT o.body, p.body, g.day, g.external_id "
                "FROM ex_order o "
                "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
                "JOIN ex_origin g ON g.id=o.id "
                "WHERE COALESCE(json_extract(o.body,'$.environment'),'live')=? "
                "ORDER BY o.rowid",
                (environment,),
            )
        return tuple(
            OrderOrigin(
                order=_ORDER.validate_json(order_body),
                plan=_PLAN.validate_json(plan_body),
                trading_date=date.fromisoformat(day),
                external_order_id=external_id,
            )
            for order_body, plan_body, day, external_id in rows
        )

    def get_bound_account_id(self, tx: ReadTx) -> str | None:
        return _bound_account_id(read_conn(tx))

    def bind_account_id(self, tx: WriteTx, account_id: str) -> str:
        conn = write_conn(tx)
        conn.execute(
            "INSERT OR IGNORE INTO ex_account(id,account_id) VALUES (?,?)",
            (_BOUND_ACCOUNT_ROW_ID, account_id),
        )
        bound = _bound_account_id(conn)
        assert bound is not None
        return bound

    def save_fill(self, tx: WriteTx, fill: BookedFill) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_fill(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (fill.fill_id, _FILL.dump_json(fill).decode()),
        )

    def find_fill(self, tx: ReadTx, fill_id: str) -> BookedFill | None:
        row = read_conn(tx).execute("SELECT body FROM ex_fill WHERE id=?", (fill_id,)).fetchone()
        return None if row is None else _FILL.validate_json(row[0])

    def list_fills(self, tx: ReadTx, *, order_id: str | None = None) -> tuple[BookedFill, ...]:
        if order_id is None:
            rows = read_conn(tx).execute("SELECT body FROM ex_fill ORDER BY rowid")
        else:
            rows = read_conn(tx).execute(
                "SELECT body FROM ex_fill WHERE json_extract(body,'$.order_id')=? ORDER BY rowid",
                (order_id,),
            )
        return tuple(_FILL.validate_json(row[0]) for row in rows)

    def list_fill_records(
        self,
        tx: ReadTx,
        *,
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        order_id: str | None = None,
        cycle_id: str | None = None,
    ) -> tuple[FillRecordRow, ...]:
        clauses: list[str] = []
        args: list[str] = []
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        if unit_id is not None:
            clauses.append("json_extract(p.body,'$.position.unit_id')=?")
            args.append(unit_id)
        if order_id is not None:
            clauses.append("o.id=?")
            args.append(order_id)
        if cycle_id is not None:
            clauses.append("json_extract(p.body,'$.cycle_id')=?")
            args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        conn = read_conn(tx)
        raw_rows = conn.execute(
            "SELECT f.body, o.body, p.body, b.body "
            "FROM ex_fill f "
            "JOIN ex_order o ON o.id=json_extract(f.body,'$.order_id') "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "JOIN ex_batch b ON b.id=json_extract(p.body,'$.batch_id') "
            f"WHERE {where} "
            "ORDER BY f.rowid DESC",
            args,
        ).fetchall()
        if not raw_rows:
            return ()
        decoded = [
            (_FILL.validate_json(fb), _ORDER.validate_json(ob), _PLAN.validate_json(pb), _BATCH.validate_json(bb))
            for fb, ob, pb, bb in raw_rows
        ]
        sim_order_ids = tuple(dict.fromkeys(o.order_id for _, o, _, _ in decoded if o.environment == "simulated"))
        live_order_ids = tuple(dict.fromkeys(o.order_id for _, o, _, _ in decoded if o.environment == "live"))
        sim_times, live_times = self.list_fill_timestamps(
            tx, sim_order_ids=sim_order_ids, live_order_ids=live_order_ids
        )
        results: list[FillRecordRow] = []
        for fill, ord_rec, plan, batch in decoded:
            if ord_rec.environment == "simulated":
                filled_at = sim_times.get(fill.fill_id)
            else:
                filled_at = fill.occurred_at or live_times.get(
                    (ord_rec.order_id, fill.trading_date.isoformat(), fill.broker_fill_id)
                )
            results.append(FillRecordRow(fill=fill, order=ord_rec, plan=plan, batch=batch, filled_at=filled_at))
        return tuple(results)

    def list_fill_records_page(
        self,
        tx: ReadTx,
        *,
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        order_id: str | None = None,
        cycle_id: str | None = None,
        sort: FillSortKey = "time",
        order: SortOrder = "desc",
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[FillRecordRow, ...], int]:
        clauses: list[str] = []
        args: list[str | int] = []
        if environment is not None:
            clauses.append("COALESCE(json_extract(o.body,'$.environment'),'live')=?")
            args.append(environment)
        if unit_id is not None:
            clauses.append("json_extract(p.body,'$.position.unit_id')=?")
            args.append(unit_id)
        if order_id is not None:
            clauses.append("o.id=?")
            args.append(order_id)
        if cycle_id is not None:
            clauses.append("json_extract(p.body,'$.cycle_id')=?")
            args.append(cycle_id)
        where = " AND ".join(clauses) if clauses else "1"
        conn = read_conn(tx)
        join_sql = (
            "FROM ex_fill f "
            "JOIN ex_order o ON o.id=json_extract(f.body,'$.order_id') "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "JOIN ex_batch b ON b.id=json_extract(p.body,'$.batch_id') "
        )
        total = int(conn.execute(f"SELECT COUNT(*) {join_sql}WHERE {where}", args).fetchone()[0])
        if total == 0 or offset >= total:
            return (), total
        direction = _SQL_SORT_DIR[order]
        if sort == "time":
            order_sql = f"f.rowid {direction}"
        elif sort == "price":
            # ex_fill.body 存储 BookedFill（含 amount 与 shares，不含 price），按 FillRecord.price 语义派生均价，shares<=0 置后。
            order_sql = (
                "CASE WHEN CAST(json_extract(f.body,'$.shares') AS INTEGER) > 0 THEN 0 ELSE 1 END ASC, "
                "CASE WHEN CAST(json_extract(f.body,'$.shares') AS INTEGER) > 0 "
                "THEN CAST(json_extract(f.body,'$.amount') AS REAL) / CAST(json_extract(f.body,'$.shares') AS REAL) "
                f"ELSE NULL END {direction}, f.rowid {direction}"
            )
        elif sort == "shares":
            order_sql = f"CAST(json_extract(f.body,'$.shares') AS INTEGER) {direction}, f.rowid {direction}"
        else:
            order_sql = f"CAST(json_extract(f.body,'$.amount') AS REAL) {direction}, f.rowid {direction}"
        raw_rows = conn.execute(
            f"SELECT f.body, o.body, p.body, b.body {join_sql}WHERE {where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            [*args, limit, offset],
        ).fetchall()
        decoded = [
            (_FILL.validate_json(fb), _ORDER.validate_json(ob), _PLAN.validate_json(pb), _BATCH.validate_json(bb))
            for fb, ob, pb, bb in raw_rows
        ]
        sim_order_ids = tuple(dict.fromkeys(o.order_id for _, o, _, _ in decoded if o.environment == "simulated"))
        live_order_ids = tuple(dict.fromkeys(o.order_id for _, o, _, _ in decoded if o.environment == "live"))
        sim_times, live_times = self.list_fill_timestamps(
            tx, sim_order_ids=sim_order_ids, live_order_ids=live_order_ids
        )
        results: list[FillRecordRow] = []
        for fill, ord_rec, plan, batch in decoded:
            if ord_rec.environment == "simulated":
                filled_at = sim_times.get(fill.fill_id)
            else:
                filled_at = fill.occurred_at or live_times.get(
                    (ord_rec.order_id, fill.trading_date.isoformat(), fill.broker_fill_id)
                )
            results.append(FillRecordRow(fill=fill, order=ord_rec, plan=plan, batch=batch, filled_at=filled_at))
        return tuple(results), total

    def list_batch_workflows(self, tx: ReadTx, batch_ids: Sequence[str] = ()) -> dict[str, str]:
        conn = read_conn(tx)
        if not batch_ids:
            rows = conn.execute("SELECT id, json_extract(body,'$.workflow_id') FROM ex_batch")
        else:
            unique = tuple(dict.fromkeys(batch_ids))
            placeholders = ",".join("?" for _ in unique)
            rows = conn.execute(
                f"SELECT id, json_extract(body,'$.workflow_id') FROM ex_batch WHERE id IN ({placeholders})",
                unique,
            )
        return {str(bid): str(wid) for bid, wid in rows if wid}

    def list_fill_timestamps(
        self,
        tx: ReadTx,
        *,
        sim_order_ids: Sequence[str] = (),
        live_order_ids: Sequence[str] = (),
    ) -> tuple[dict[str, datetime], dict[tuple[str, str, str], datetime]]:
        conn = read_conn(tx)
        sim_times: dict[str, datetime] = {}
        if sim_order_ids:
            unique_sim = tuple(dict.fromkeys(sim_order_ids))
            placeholders = ",".join("?" for _ in unique_sim)
            for (raw_match,) in conn.execute(
                f"SELECT body FROM ex_sim_match WHERE order_id IN ({placeholders}) ORDER BY rowid",
                unique_sim,
            ):
                match = json.loads(raw_match)
                observed = datetime.fromisoformat(str(match["observed_at"]))
                for level in match.get("levels") or ():
                    fid = level.get("fill_id")
                    if fid:
                        sim_times.setdefault(str(fid), observed)
                if (
                    match.get("mode") in ("open_auction", "close_auction")
                    and int(match.get("filled_shares") or 0) > 0
                    and match.get("update_id")
                ):
                    auction_fid = uuid5(
                        NAMESPACE_URL,
                        json.dumps(["sim_fill", str(match["order_id"]), str(match["update_id"]), "auction"]),
                    ).hex
                    sim_times.setdefault(auction_fid, observed)

        live_times: dict[tuple[str, str, str], datetime] = {}
        if live_order_ids:
            unique_live = tuple(dict.fromkeys(live_order_ids))
            placeholders = ",".join("?" for _ in unique_live)
            for (raw_ev,) in conn.execute(
                f"SELECT body FROM ex_evidence WHERE json_extract(body,'$.order_id') IN ({placeholders}) ORDER BY rowid",
                unique_live,
            ):
                ev = json.loads(raw_ev)
                oid = str(ev["order_id"])
                observed = datetime.fromisoformat(str(ev["observed_at"]))
                for item in ev.get("fills") or ():
                    occurred_raw = item.get("occurred_at")
                    ts = datetime.fromisoformat(str(occurred_raw)) if occurred_raw else observed
                    live_times.setdefault((oid, str(item["trading_date"]), str(item["fill_id"])), ts)
        return sim_times, live_times

    def list_execution_funnel_raw(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...],
        workflow_id: str | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
        cycle_started_by_unit: Mapping[str, datetime] | None = None,
        cutoff_date: date | None = None,
        target_date: date | None = None,
        planned_reason: str = "已规划",
    ) -> ExecutionFunnelRaw:
        if not unit_ids:
            return ExecutionFunnelRaw(0, 0, (), ())
        conn = read_conn(tx)
        unit_set = set(unit_ids)
        cycles = active_cycles or {}
        cycle_starts = cycle_started_by_unit or {}

        plan_args: list[str] = list(unit_ids)
        unit_placeholders = ",".join("?" for _ in unit_ids)
        wf_clause = ""
        if workflow_id is not None:
            wf_clause = " AND json_extract(b.body,'$.workflow_id')=?"
            plan_args.append(workflow_id)
        raw_plan_rows = conn.execute(
            "SELECT p.id, p.body, b.id, json_extract(b.body,'$.workflow_id'), o.id, o.body "
            "FROM ex_plan p "
            "JOIN ex_batch b ON b.id=json_extract(p.body,'$.batch_id') "
            "LEFT JOIN ex_order o ON json_extract(o.body,'$.plan_id')=p.id "
            f"WHERE json_extract(p.body,'$.position.unit_id') IN ({unit_placeholders}){wf_clause} "
            "ORDER BY p.rowid",
            plan_args,
        ).fetchall()

        plan_rows: list[FunnelPlanRow] = []
        plan_batch_dates: dict[str, date] = {}
        for pid, raw_plan, bid, wid, oid, raw_order in raw_plan_rows:
            plan_data = json.loads(raw_plan)
            uid = str(plan_data["position"]["unit_id"])
            cid_raw = plan_data.get("cycle_id")
            cid = str(cid_raw) if cid_raw is not None else None
            if uid in cycles and cycles[uid] is not None and cid != cycles[uid]:
                continue
            gen_at = datetime.fromisoformat(str(plan_data["generated_at"]))
            gen_day = gen_at.astimezone(BEIJING).date()
            plan_batch_dates.setdefault(str(bid), gen_day)
            if cutoff_date is not None and gen_day < cutoff_date:
                continue
            if target_date is not None and gen_day != target_date:
                continue
            rule_data = plan_data.get("rule") or {}
            conf_raw = rule_data.get("confirmation", "manual")
            confirmation: Literal["manual", "auto"] = "auto" if conf_raw == "auto" else "manual"
            order_data = json.loads(raw_order) if raw_order else None
            plan_rows.append(
                FunnelPlanRow(
                    plan_id=str(pid),
                    batch_id=str(bid),
                    workflow_id=str(wid or ""),
                    unit_id=uid,
                    cycle_id=cid,
                    side=plan_data["side"],
                    status=plan_data["status"],
                    reason=plan_data.get("reason"),
                    replaced_by_plan_id=plan_data.get("replaced_by_plan_id"),
                    confirmation=confirmation,
                    limit_price=Decimal(str(plan_data["limit_price"])),
                    shares=int(plan_data["shares"]),
                    generated_at=gen_at,
                    order_id=str(oid) if oid is not None else None,
                    order_termination=str(order_data["termination"]) if order_data else None,
                    order_reconciliation=str(order_data["reconciliation"]) if order_data else None,
                    order_filled_shares=int(order_data.get("filled_shares") or 0) if order_data else 0,
                    order_filled_amount=Decimal(str(order_data.get("filled_amount") or "0"))
                    if order_data
                    else Decimal(0),
                )
            )

        batch_args: list[str] = []
        batch_where = ""
        if workflow_id is not None:
            batch_where = " WHERE json_extract(body,'$.workflow_id')=?"
            batch_args.append(workflow_id)
        decision_by_key: dict[tuple[str, str], str] = {
            (str(bid), str(iid)): str(reason)
            for bid, iid, reason in conn.execute("SELECT batch_id, intent_id, reason FROM ex_decision")
        }
        intent_count = 0
        skipped_count = 0
        skip_reasons: Counter[str] = Counter()
        for bid, raw_batch in conn.execute(f"SELECT id, body FROM ex_batch{batch_where} ORDER BY rowid", batch_args):
            batch_data = json.loads(raw_batch)
            intents = batch_data.get("intents") or ()
            if not intents:
                continue
            bid_str = str(bid)
            for intent in intents:
                uid = str(intent["position"]["unit_id"])
                if uid not in unit_set:
                    continue
                deadline_at = datetime.fromisoformat(str(intent["deadline"]))
                cycle_start = cycle_starts.get(uid)
                if cycle_start is not None and deadline_at < cycle_start:
                    continue
                intent_day = plan_batch_dates.get(bid_str) or deadline_at.astimezone(BEIJING).date()
                if cutoff_date is not None and intent_day < cutoff_date:
                    continue
                if target_date is not None and intent_day != target_date:
                    continue
                intent_count += 1
                reason = decision_by_key.get((bid_str, str(intent["intent_id"])))
                if reason is not None and reason != planned_reason:
                    skipped_count += 1
                    skip_reasons[reason] += 1

        return ExecutionFunnelRaw(
            intent_count=intent_count,
            skipped_intent_count=skipped_count,
            skip_reason_counts=tuple(skip_reasons.most_common(8)),
            plans=tuple(plan_rows),
        )

    def save_evidence(self, tx: WriteTx, evidence: TerminalOrderEvidence) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_evidence(id,body) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (evidence.evidence_id, _EVIDENCE.dump_json(evidence).decode()),
        )

    def find_evidence(self, tx: ReadTx, evidence_id: str) -> TerminalOrderEvidence | None:
        row = read_conn(tx).execute("SELECT body FROM ex_evidence WHERE id=?", (evidence_id,)).fetchone()
        return None if row is None else _EVIDENCE.validate_json(row[0])

    def list_evidence(self, tx: ReadTx, *, order_id: str | None = None) -> tuple[TerminalOrderEvidence, ...]:
        if order_id is None:
            rows = read_conn(tx).execute("SELECT body FROM ex_evidence ORDER BY rowid")
        else:
            rows = read_conn(tx).execute(
                "SELECT body FROM ex_evidence WHERE json_extract(body,'$.order_id')=? ORDER BY rowid",
                (order_id,),
            )
        return tuple(_EVIDENCE.validate_json(row[0]) for row in rows)

    def mark_manual_evidence(self, tx: WriteTx, evidence_id: str) -> None:
        write_conn(tx).execute("INSERT OR IGNORE INTO ex_manual_evidence(evidence_id) VALUES (?)", (evidence_id,))

    def is_manual_evidence(self, tx: ReadTx, evidence_id: str) -> bool:
        row = read_conn(tx).execute("SELECT 1 FROM ex_manual_evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
        return row is not None

    def find_evidence_command(self, tx: ReadTx, order_id: str, key: str) -> TerminalOrderEvidence | None:
        row = (
            read_conn(tx)
            .execute(
                "SELECT body FROM ex_command WHERE action='evidence' AND target=? AND key=?",
                (order_id, key),
            )
            .fetchone()
        )
        return None if row is None else _EVIDENCE.validate_json(row[0])

    def record_evidence_command(self, tx: WriteTx, order_id: str, key: str, evidence: TerminalOrderEvidence) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_command(action,target,key,body) VALUES ('evidence',?,?,?)",
            (order_id, key, _EVIDENCE.dump_json(evidence).decode()),
        )

    def try_record_query_command(self, tx: WriteTx, order_id: str, key: str) -> bool:
        cursor = write_conn(tx).execute(
            "INSERT OR IGNORE INTO ex_command(action,target,key,body) VALUES ('query',?,?, '')",
            (order_id, key),
        )
        return cursor.rowcount > 0

    def delete_query_command(self, tx: WriteTx, order_id: str, key: str) -> None:
        write_conn(tx).execute(
            "DELETE FROM ex_command WHERE action='query' AND target=? AND key=?",
            (order_id, key),
        )

    def complete_query_command(self, tx: WriteTx, order_id: str, key: str, evidence_id: str) -> None:
        write_conn(tx).execute(
            "UPDATE ex_command SET body=? WHERE action='query' AND target=? AND key=?",
            (evidence_id, order_id, key),
        )

    def query_result_identity(self, tx: ReadTx, order_id: str, key: str) -> str | None:
        row = (
            read_conn(tx)
            .execute("SELECT body FROM ex_command WHERE action='query' AND target=? AND key=?", (order_id, key))
            .fetchone()
        )
        return row[0] or None if row is not None else None

    def has_cancel_command(self, tx: ReadTx, order_id: str, key: str) -> bool:
        row = (
            read_conn(tx)
            .execute(
                "SELECT 1 FROM ex_command WHERE action='cancel' AND target=? AND key=?",
                (order_id, key),
            )
            .fetchone()
        )
        return row is not None

    def record_cancel_command(self, tx: WriteTx, order_id: str, key: str) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_command(action,target,key,body) VALUES ('cancel',?,?, '')",
            (order_id, key),
        )

    def prune_commands(self, tx: WriteTx, today: date, *, exclude_order_id: str | None = None) -> None:
        conn = write_conn(tx)
        if exclude_order_id is None:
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
            (exclude_order_id, today.isoformat()),
        )

    def record_resource_rejection(self, tx: WriteTx, order_id: str) -> bool:
        cursor = write_conn(tx).execute(
            "INSERT OR IGNORE INTO ex_resource_rejection(order_id,state) VALUES (?, 'pending')",
            (order_id,),
        )
        return cursor.rowcount > 0

    def claim_resource_rejection(self, tx: WriteTx, order_id: str) -> bool:
        cursor = write_conn(tx).execute(
            "UPDATE ex_resource_rejection SET state='checking' WHERE order_id=? AND state='pending'",
            (order_id,),
        )
        return cursor.rowcount > 0

    def update_resource_rejection_state(self, tx: WriteTx, order_id: str, state: ResourceRejectionState) -> None:
        write_conn(tx).execute(
            "UPDATE ex_resource_rejection SET state=? WHERE order_id=?",
            (state, order_id),
        )

    def reset_checking_resource_rejections(self, tx: WriteTx) -> None:
        write_conn(tx).execute("UPDATE ex_resource_rejection SET state='pending' WHERE state='checking'")

    def list_pending_resource_rejections(self, tx: ReadTx) -> tuple[PendingResourceRejection, ...]:
        rows = read_conn(tx).execute(
            "SELECT r.order_id, p.body "
            "FROM ex_resource_rejection r "
            "JOIN ex_order o ON o.id=r.order_id "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "WHERE r.state='pending' "
            "ORDER BY r.rowid"
        )
        return tuple(PendingResourceRejection(order_id, _PLAN.validate_json(plan_body)) for order_id, plan_body in rows)

    def has_pending_resource_rejection(self, tx: ReadTx) -> bool:
        row = read_conn(tx).execute("SELECT 1 FROM ex_resource_rejection WHERE state='pending' LIMIT 1").fetchone()
        return row is not None

    def list_open_simulated_origins(
        self,
        tx: ReadTx,
        *,
        security: Security | None = None,
        trading_date: date | None = None,
    ) -> tuple[OrderOrigin, ...]:
        clauses = [
            "COALESCE(json_extract(o.body,'$.environment'),'live')='simulated'",
            "json_extract(o.body,'$.reconciliation')<>'reconciled'",
            "json_extract(o.body,'$.termination')='open'",
        ]
        args: list[str] = []
        if security is not None:
            clauses.append("json_extract(p.body,'$.position.security.market')=?")
            clauses.append("json_extract(p.body,'$.position.security.code')=?")
            args.extend((security.market, security.code))
        if trading_date is not None:
            clauses.append("g.day=?")
            args.append(trading_date.isoformat())
        rows = read_conn(tx).execute(
            "SELECT o.body, p.body, g.day, g.external_id "
            "FROM ex_order o "
            "JOIN ex_plan p ON p.id=json_extract(o.body,'$.plan_id') "
            "JOIN ex_origin g ON g.id=o.id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY o.rowid",
            args,
        )
        return tuple(
            OrderOrigin(
                order=_ORDER.validate_json(order_body),
                plan=_PLAN.validate_json(plan_body),
                trading_date=date.fromisoformat(day),
                external_order_id=external_id,
            )
            for order_body, plan_body, day, external_id in rows
        )

    def save_sim_baseline(self, tx: WriteTx, order_id: str, baseline: SimulatedBaseline) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_sim_baseline(order_id,body) VALUES (?,?) "
            "ON CONFLICT(order_id) DO UPDATE SET body=excluded.body",
            (order_id, _SIM_BASELINE.dump_json(baseline).decode()),
        )

    def clear_sim_baseline(self, tx: WriteTx, order_id: str) -> None:
        write_conn(tx).execute("DELETE FROM ex_sim_baseline WHERE order_id=?", (order_id,))

    def find_sim_baseline(self, tx: ReadTx, order_id: str) -> SimulatedBaseline | None:
        row = read_conn(tx).execute("SELECT body FROM ex_sim_baseline WHERE order_id=?", (order_id,)).fetchone()
        return None if row is None else _SIM_BASELINE.validate_json(row[0])

    def get_sim_consumption(
        self,
        tx: ReadTx,
        unit_id: str,
        cycle_id: str,
        update_id: str,
        side: SimBookSide,
        rank: int,
    ) -> int:
        row = (
            read_conn(tx)
            .execute(
                "SELECT consumed_shares FROM ex_sim_consumption "
                "WHERE unit_id=? AND cycle_id=? AND update_id=? AND side=? AND rank=?",
                (unit_id, cycle_id, update_id, side, rank),
            )
            .fetchone()
        )
        return int(row[0]) if row is not None else 0

    def add_sim_consumption(
        self,
        tx: WriteTx,
        unit_id: str,
        cycle_id: str,
        update_id: str,
        side: SimBookSide,
        rank: int,
        shares: int,
    ) -> int:
        conn = write_conn(tx)
        conn.execute(
            "INSERT INTO ex_sim_consumption(unit_id,cycle_id,update_id,side,rank,consumed_shares) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(unit_id,cycle_id,update_id,side,rank) "
            "DO UPDATE SET consumed_shares=consumed_shares+excluded.consumed_shares",
            (unit_id, cycle_id, update_id, side, rank, shares),
        )
        row = conn.execute(
            "SELECT consumed_shares FROM ex_sim_consumption "
            "WHERE unit_id=? AND cycle_id=? AND update_id=? AND side=? AND rank=?",
            (unit_id, cycle_id, update_id, side, rank),
        ).fetchone()
        return int(row[0])

    def save_sim_match(self, tx: WriteTx, match: SimulatedMatch) -> None:
        write_conn(tx).execute(
            "INSERT INTO ex_sim_match(id,order_id,body) VALUES (?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (match.match_id, match.order_id, _SIM_MATCH.dump_json(match).decode()),
        )

    def find_sim_match(self, tx: ReadTx, match_id: str) -> SimulatedMatch | None:
        row = read_conn(tx).execute("SELECT body FROM ex_sim_match WHERE id=?", (match_id,)).fetchone()
        return None if row is None else _SIM_MATCH.validate_json(row[0])

    def list_sim_matches(self, tx: ReadTx, *, order_id: str) -> tuple[SimulatedMatch, ...]:
        rows = read_conn(tx).execute(
            "SELECT body FROM ex_sim_match WHERE order_id=? ORDER BY rowid",
            (order_id,),
        )
        return tuple(_SIM_MATCH.validate_json(row[0]) for row in rows)


__all__ = [
    "DATABASE_ERRORS",
    "EXECUTION_SCHEMA",
    "ExecutionStore",
    "FillRecordRow",
    "PlanStatus",
    "ReconciliationStatus",
    "ResourceRejectionState",
    "SendState",
    "install_execution_tables",
]
