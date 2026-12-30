from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection
from typing import Literal, cast

from pydantic import TypeAdapter
from tradedag_sdk import Security, is_etf_security
from tradedag_sdk.terminal import ExternalOrderRef
from tradedag_sdk.types import PositionKey, Side

from tradedag.kernel.rules import ZERO, lot_is_sellable
from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.platform.db.codec import canonical_json
from tradedag.platform.db.schema import ResourceTrigger, SchemaComponent, bump_resource_revision
from tradedag.platform.db.tx_runtime import ChangeRule, change_revisions, read_conn, write_conn
from tradedag.trading.models import (
    AccountHolding,
    ActiveCycleBaseline,
    Allocation,
    AllocationView,
    CashAdjustment,
    CashSync,
    DifferenceCode,
    ExternalAllocation,
    ExternalFill,
    ExternalTrade,
    FeeRule,
    Fill,
    LedgerPosting,
    Lot,
    LotConsumption,
    Plan,
    Reservation,
    SimulationCycle,
    SimulationTrade,
    TradingEnvironment,
    UnitBlocker,
    UnitConfig,
    difference_blocker,
)

_DIFFERENCE_EMPTY_MARKET = ""
_DIFFERENCE_EMPTY_CODE = ""
_RESOURCE_TRIGGER_LIVE_POSTING = "(SELECT cycle_id FROM wb_reservation WHERE order_id=NEW.order_id) IS NULL"
_RESOURCE_TRIGGER_LIVE_RESERVATION_STATUS = "NEW.cycle_id IS NULL AND NEW.status != OLD.status"
_RESOURCE_TRIGGER_ALLOCATION_STATUS = "NEW.status != OLD.status"
_UNIT_CONFIG = TypeAdapter(UnitConfig)
_FEE_RULE = TypeAdapter(FeeRule)
_FILL = TypeAdapter(Fill)
_PLAN = TypeAdapter(Plan)
_CASH_SYNC = TypeAdapter(CashSync)
_EXTERNAL_FILL = TypeAdapter(ExternalFill)
_EXTERNAL_ORDER_REF = TypeAdapter(ExternalOrderRef)
_EXTERNAL_ALLOCATIONS = TypeAdapter(tuple[ExternalAllocation, ...])


def _external_order_key(reference: ExternalOrderRef) -> str:
    return _EXTERNAL_ORDER_REF.dump_json(reference).decode()


def _difference_security(market: str, code: str, name: str | None) -> Security | None:
    return Security(cast(Literal["SH", "SZ"], market), code, name) if market else None


def _difference_row(unit_id: str, blocker: UnitBlocker) -> tuple[str, str, str, str, str | None]:
    security = blocker.security
    return (
        unit_id,
        blocker.code,
        security.market if security else _DIFFERENCE_EMPTY_MARKET,
        security.code if security else _DIFFERENCE_EMPTY_CODE,
        security.name if security else None,
    )


def _allocation_values(view: AllocationView) -> tuple[str, str, str, str]:
    return (
        view.allocation_id,
        view.allocation.model_dump_json(),
        view.snapshot_received_at.isoformat(),
        view.status,
    )


def _allocation_view(allocation_id: str, body: str, snapshot_received_at: str, status: str) -> AllocationView:
    return AllocationView(
        allocation_id=allocation_id,
        allocation=Allocation.model_validate_json(body),
        snapshot_received_at=datetime.fromisoformat(snapshot_received_at),
        status=cast(Literal["preview", "confirmed"], status),
    )


@dataclass(frozen=True)
class UnitRecord:
    unit_id: str
    config: UnitConfig
    archived: bool
    cash: Decimal
    environment: TradingEnvironment = "live"
    fee_rule: FeeRule | None = None
    cycle_id: str | None = None
    submission_paused: bool = False
    daily_position_limit_pct: Decimal | None = None
    daily_limit_date: date | None = None


@dataclass(frozen=True)
class ExternalLotRecord:
    lot_id: str
    security: Security
    bought: date
    shares: int


@dataclass(frozen=True)
class ExternalLotDeduction:
    lot_id: str
    deduct_shares: int


@dataclass(frozen=True)
class ExternalOrderFeeState:
    cumulative_amount: Decimal
    fee_rule: FeeRule


def install_portfolio_tables(conn: Connection) -> None:
    for ddl in (
        """CREATE TABLE wb_unit (
            id TEXT PRIMARY KEY, config TEXT NOT NULL, archived INTEGER NOT NULL, cash TEXT NOT NULL,
            environment TEXT NOT NULL CHECK(environment IN ('live','simulated')), fee_rule TEXT,
            daily_position_limit_pct TEXT, daily_limit_date TEXT,
            CHECK((environment='simulated') = (fee_rule IS NOT NULL)),
            CHECK((daily_position_limit_pct IS NULL) = (daily_limit_date IS NULL)))""",
        """CREATE TABLE wb_cycle (
            id TEXT PRIMARY KEY, unit_id TEXT NOT NULL REFERENCES wb_unit(id), started TEXT NOT NULL,
            initial_cash TEXT NOT NULL, paused INTEGER NOT NULL, ended TEXT, closing_cash TEXT)""",
        "CREATE UNIQUE INDEX wb_current_cycle ON wb_cycle(unit_id) WHERE ended IS NULL",
        """CREATE TABLE wb_adjustment (
            cycle_id TEXT NOT NULL REFERENCES wb_cycle(id), adjusted TEXT NOT NULL, amount TEXT NOT NULL,
            balance TEXT NOT NULL)""",
        """CREATE TABLE wb_lot (
            id TEXT PRIMARY KEY, unit_id TEXT NOT NULL REFERENCES wb_unit(id), market TEXT, code TEXT, name TEXT,
            bought TEXT, shares INTEGER, amount TEXT, fee TEXT, fill_id TEXT UNIQUE,
            same_day_sellable INTEGER NOT NULL DEFAULT 0)""",
        """CREATE TABLE wb_reservation (
            id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE, plan_id TEXT NOT NULL UNIQUE, plan TEXT NOT NULL,
            unit_id TEXT NOT NULL REFERENCES wb_unit(id), market TEXT, code TEXT, name TEXT, cash TEXT, shares INTEGER,
            status TEXT NOT NULL, cycle_id TEXT REFERENCES wb_cycle(id))""",
        """CREATE TABLE wb_posting (
            fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES wb_reservation(order_id),
            evidence TEXT NOT NULL, fee TEXT NOT NULL, cost_removed TEXT NOT NULL)""",
        "CREATE TABLE wb_fee_rule (id INTEGER PRIMARY KEY CHECK(id=1), rule TEXT NOT NULL)",
        """CREATE TABLE wb_difference (
            unit_id TEXT NOT NULL REFERENCES wb_unit(id), reason_code TEXT NOT NULL, market TEXT NOT NULL,
            security_code TEXT NOT NULL, name TEXT, PRIMARY KEY(unit_id,reason_code,market,security_code))""",
        """CREATE TABLE wb_allocation (
            id TEXT PRIMARY KEY, body TEXT NOT NULL, snapshot_received_at TEXT NOT NULL,
            status TEXT NOT NULL, confirmed_snapshot TEXT)""",
        "CREATE TABLE wb_external_cash(id INTEGER PRIMARY KEY CHECK(id=1), cash TEXT NOT NULL)",
        "CREATE TABLE wb_external_lot(id TEXT PRIMARY KEY, market TEXT, code TEXT, name TEXT, bought TEXT, shares INTEGER NOT NULL)",
        "CREATE TABLE wb_external_fill(id TEXT PRIMARY KEY, evidence TEXT NOT NULL, allocation TEXT NOT NULL)",
        "CREATE TABLE wb_external_order(id TEXT PRIMARY KEY, amount TEXT NOT NULL, rule TEXT NOT NULL)",
        "CREATE TABLE wb_cash_sync(id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)",
        """CREATE TABLE wb_day_start_position (
            unit_id TEXT NOT NULL REFERENCES wb_unit(id),
            cycle_id TEXT NOT NULL,
            trading_date TEXT NOT NULL,
            market TEXT NOT NULL,
            code TEXT NOT NULL,
            shares INTEGER NOT NULL,
            PRIMARY KEY(unit_id, cycle_id, trading_date, market, code)
        )""",
    ):
        conn.execute(ddl)


PORTFOLIO_SCHEMA = SchemaComponent(
    name="portfolio",
    tables=(
        "wb_unit",
        "wb_cycle",
        "wb_adjustment",
        "wb_lot",
        "wb_reservation",
        "wb_posting",
        "wb_fee_rule",
        "wb_difference",
        "wb_allocation",
        "wb_external_cash",
        "wb_external_lot",
        "wb_external_fill",
        "wb_external_order",
        "wb_cash_sync",
        "wb_day_start_position",
    ),
    indexes=("wb_current_cycle",),
    install=install_portfolio_tables,
    resource_triggers=(
        ResourceTrigger("wb_posting", "INSERT", _RESOURCE_TRIGGER_LIVE_POSTING),
        ResourceTrigger("wb_reservation", "UPDATE", _RESOURCE_TRIGGER_LIVE_RESERVATION_STATUS),
        ResourceTrigger("wb_allocation", "UPDATE", _RESOURCE_TRIGGER_ALLOCATION_STATUS),
    ),
    change_rules=(
        ChangeRule("wb_cycle", ("unit_id", "started", "initial_cash", "paused", "ended", "closing_cash"), ("account",)),
        ChangeRule("wb_adjustment", ("cycle_id", "adjusted", "amount", "balance"), ("account",)),
        ChangeRule(
            "wb_unit",
            ("config", "archived", "cash", "environment", "fee_rule", "daily_position_limit_pct", "daily_limit_date"),
            ("account",),
        ),
        ChangeRule(
            "wb_lot",
            (
                "unit_id",
                "market",
                "code",
                "name",
                "bought",
                "shares",
                "amount",
                "fee",
                "fill_id",
                "same_day_sellable",
            ),
            ("account",),
        ),
        ChangeRule(
            "wb_reservation",
            (
                "order_id",
                "plan_id",
                "plan",
                "unit_id",
                "market",
                "code",
                "name",
                "cash",
                "shares",
                "status",
                "cycle_id",
            ),
            ("account",),
        ),
        ChangeRule("wb_posting", ("order_id", "evidence", "fee", "cost_removed"), ("account",)),
        ChangeRule("wb_fee_rule", ("rule",), ("account",)),
        ChangeRule("wb_difference", ("unit_id", "reason_code", "market", "security_code", "name"), ("account",)),
        ChangeRule("wb_allocation", ("body", "snapshot_received_at", "status", "confirmed_snapshot"), ("account",)),
        ChangeRule("wb_external_cash", ("cash",), ("account",)),
        ChangeRule("wb_external_lot", ("market", "code", "name", "bought", "shares"), ("account",)),
        ChangeRule("wb_external_fill", ("evidence", "allocation"), ("account",)),
        ChangeRule("wb_external_order", ("amount", "rule"), ("account",)),
        ChangeRule("wb_cash_sync", ("body",), ("account",)),
        ChangeRule(
            "wb_day_start_position", ("unit_id", "cycle_id", "trading_date", "market", "code", "shares"), ("account",)
        ),
    ),
)


def _save_lot_consumptions(conn: Connection, consumptions: tuple[LotConsumption, ...]) -> None:
    if consumptions:
        conn.executemany(
            "UPDATE wb_lot SET shares=?,amount=?,fee=? WHERE id=?",
            (
                (item.remaining_shares, str(item.remaining_amount), str(item.remaining_fee), item.lot_id)
                for item in consumptions
            ),
        )


class PortfolioStore:
    def bump_resource_revision(self, tx: WriteTx) -> None:
        bump_resource_revision(tx)

    def list_units(
        self,
        tx: ReadTx,
        unit_ids: tuple[str, ...] = (),
        *,
        environment: TradingEnvironment | None = None,
    ) -> tuple[UnitRecord, ...]:
        conn = read_conn(tx)
        return tuple(
            UnitRecord(
                uid,
                _UNIT_CONFIG.validate_json(config),
                bool(archived),
                Decimal(cash),
                unit_env,
                _FEE_RULE.validate_json(fee) if fee else None,
                cycle_id,
                bool(paused),
                Decimal(daily_pct) if daily_pct is not None else None,
                date.fromisoformat(daily_date) if daily_date is not None else None,
            )
            for uid, config, archived, cash, unit_env, fee, cycle_id, paused, daily_pct, daily_date in conn.execute(
                "SELECT u.id,u.config,u.archived,u.cash,u.environment,u.fee_rule,c.id,c.paused,"
                "u.daily_position_limit_pct,u.daily_limit_date FROM wb_unit u "
                "LEFT JOIN wb_cycle c ON c.unit_id=u.id AND c.ended IS NULL ORDER BY u.rowid"
            )
            if (not unit_ids or uid in unit_ids) and (environment is None or unit_env == environment)
        )

    def get_unit_cash(self, tx: ReadTx, unit_id: str) -> Decimal:
        row = read_conn(tx).execute("SELECT cash FROM wb_unit WHERE id=?", (unit_id,)).fetchone()
        return Decimal(row[0])

    def list_unit_cashes(self, tx: ReadTx) -> dict[str, Decimal]:
        return {
            uid: Decimal(cash)
            for uid, cash in read_conn(tx).execute(
                "SELECT id,cash FROM wb_unit WHERE environment='live' ORDER BY rowid"
            )
        }

    def total_unit_cash(self, tx: ReadTx) -> Decimal:
        return sum(self.list_unit_cashes(tx).values(), ZERO)

    def create_unit(
        self,
        tx: WriteTx,
        unit_id: str,
        config: UnitConfig,
        *,
        environment: TradingEnvironment = "live",
        cash: Decimal = ZERO,
        fee_rule: FeeRule | None = None,
    ) -> None:
        write_conn(tx).execute(
            "INSERT INTO wb_unit VALUES(?,?,0,?,?,?,NULL,NULL)",
            (
                unit_id,
                canonical_json(config, adapter=_UNIT_CONFIG),
                str(cash),
                environment,
                canonical_json(fee_rule, adapter=_FEE_RULE) if fee_rule else None,
            ),
        )

    def start_cycle(
        self, tx: WriteTx, unit_id: str, cycle_id: str, at: datetime, cash: Decimal, *, paused: bool = False
    ) -> None:
        conn = write_conn(tx)
        conn.execute(
            "INSERT INTO wb_cycle VALUES(?,?,?,?,?,NULL,NULL)", (cycle_id, unit_id, at.isoformat(), str(cash), paused)
        )
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(cash), unit_id))

    def end_cycle(self, tx: WriteTx, cycle_id: str, at: datetime, cash: Decimal) -> None:
        write_conn(tx).execute(
            "UPDATE wb_cycle SET ended=?,closing_cash=? WHERE id=?", (at.isoformat(), str(cash), cycle_id)
        )

    def resume_cycle(self, tx: WriteTx, cycle_id: str) -> None:
        write_conn(tx).execute("UPDATE wb_cycle SET paused=0 WHERE id=?", (cycle_id,))

    def current_simulation_order(self, tx: ReadTx, order_id: str, plan: Plan) -> bool:
        return (
            read_conn(tx)
            .execute(
                "SELECT 1 FROM wb_reservation r JOIN wb_cycle c ON r.cycle_id=c.id "
                "WHERE r.order_id=? AND r.plan_id=? AND c.unit_id=? AND c.id=? AND c.ended IS NULL AND r.status='active'",
                (order_id, plan.plan_id, plan.position.unit_id, plan.cycle_id),
            )
            .fetchone()
            is not None
        )

    def adjust_cash(self, tx: WriteTx, unit_id: str, cycle_id: str, adjustment: CashAdjustment) -> None:
        conn = write_conn(tx)
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(adjustment.balance), unit_id))
        conn.execute(
            "INSERT INTO wb_adjustment VALUES(?,?,?,?)",
            (cycle_id, adjustment.adjusted_at.isoformat(), str(adjustment.amount), str(adjustment.balance)),
        )

    def list_cycles(self, tx: ReadTx, unit_id: str) -> tuple[SimulationCycle, ...]:
        conn = read_conn(tx)
        adjustments: defaultdict[str, list[CashAdjustment]] = defaultdict(list)
        for cid, at, amount, balance in conn.execute(
            "SELECT cycle_id,adjusted,amount,balance FROM wb_adjustment "
            "WHERE cycle_id IN (SELECT id FROM wb_cycle WHERE unit_id=?) ORDER BY rowid",
            (unit_id,),
        ):
            adjustments[cid].append(CashAdjustment(datetime.fromisoformat(at), Decimal(amount), Decimal(balance)))
        trades: defaultdict[str, list[SimulationTrade]] = defaultdict(list)
        realized: defaultdict[str, Decimal] = defaultdict(Decimal)
        for cid, raw_plan, evidence, fee, removed in conn.execute(
            "SELECT r.cycle_id,r.plan,p.evidence,p.fee,p.cost_removed FROM wb_posting p "
            "JOIN wb_reservation r ON r.order_id=p.order_id WHERE r.unit_id=? AND r.cycle_id IS NOT NULL "
            "ORDER BY p.rowid",
            (unit_id,),
        ):
            plan = _PLAN.validate_json(raw_plan)
            fill = _FILL.validate_json(evidence)
            trades[cid].append(
                SimulationTrade(
                    fill.order_id,
                    fill.fill_id,
                    fill.trading_date,
                    plan.position.security,
                    plan.side,
                    fill.shares,
                    fill.amount,
                    Decimal(fee),
                )
            )
            if plan.side == "sell":
                realized[cid] += fill.amount - Decimal(fee) - Decimal(removed)
        return tuple(
            SimulationCycle(
                cid,
                datetime.fromisoformat(started),
                datetime.fromisoformat(ended) if ended else None,
                Decimal(initial),
                Decimal(cash),
                sum((a.amount for a in adjustments[cid]), ZERO),
                realized[cid],
                tuple(adjustments[cid]),
                tuple(trades[cid]),
            )
            for cid, started, ended, initial, cash in conn.execute(
                "SELECT c.id,c.started,c.ended,c.initial_cash,coalesce(c.closing_cash,u.cash) "
                "FROM wb_cycle c JOIN wb_unit u ON c.unit_id=u.id WHERE c.unit_id=? ORDER BY c.rowid DESC",
                (unit_id,),
            )
        )

    def update_unit_fee(self, tx: WriteTx, unit_id: str, rule: FeeRule) -> None:
        write_conn(tx).execute(
            "UPDATE wb_unit SET fee_rule=? WHERE id=?", (canonical_json(rule, adapter=_FEE_RULE), unit_id)
        )

    def update_unit_config(self, tx: WriteTx, unit_id: str, config: UnitConfig) -> None:
        write_conn(tx).execute(
            "UPDATE wb_unit SET config=? WHERE id=?", (canonical_json(config, adapter=_UNIT_CONFIG), unit_id)
        )

    def update_daily_position_limit(
        self,
        tx: WriteTx,
        unit_id: str,
        position_limit_pct: Decimal | None,
        effective_date: date | None,
    ) -> None:
        write_conn(tx).execute(
            "UPDATE wb_unit SET daily_position_limit_pct=?,daily_limit_date=? WHERE id=?",
            (
                str(position_limit_pct) if position_limit_pct is not None else None,
                effective_date.isoformat() if effective_date is not None else None,
                unit_id,
            ),
        )

    def archive_unit(self, tx: WriteTx, unit_id: str) -> None:
        write_conn(tx).execute("UPDATE wb_unit SET archived=1 WHERE id=?", (unit_id,))

    def return_unit_cash(self, tx: WriteTx, unit_id: str, new_unit_cash: Decimal, returned_amount: Decimal) -> None:
        conn = write_conn(tx)
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(new_unit_cash), unit_id))
        external = conn.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        if external is not None:
            conn.execute(
                "UPDATE wb_external_cash SET cash=? WHERE id=1", (str(Decimal(external[0]) + returned_amount),)
            )

    def list_fill_fees(self, tx: ReadTx, fill_ids: Sequence[str] = ()) -> dict[str, Decimal]:
        conn = read_conn(tx)
        if not fill_ids:
            rows = conn.execute("SELECT fill_id, fee FROM wb_posting")
        else:
            unique = tuple(dict.fromkeys(fill_ids))
            placeholders = ",".join("?" for _ in unique)
            rows = conn.execute(f"SELECT fill_id, fee FROM wb_posting WHERE fill_id IN ({placeholders})", unique)
        return {str(fid): Decimal(fee) for fid, fee in rows}

    def list_ledger_postings(self, tx: ReadTx, unit_ids: Sequence[str] = ()) -> tuple[LedgerPosting, ...]:
        conn = read_conn(tx)
        args: list[str] = []
        unit_clause = ""
        if unit_ids:
            unique_units = tuple(dict.fromkeys(unit_ids))
            placeholders = ",".join("?" for _ in unique_units)
            unit_clause = f" AND r.unit_id IN ({placeholders})"
            args.extend(unique_units)
        rows = conn.execute(
            "SELECT p.fill_id, p.order_id, r.plan_id, r.unit_id, r.cycle_id, r.plan, p.evidence, p.fee, p.cost_removed "
            "FROM wb_posting p "
            "JOIN wb_reservation r ON r.order_id=p.order_id "
            "LEFT JOIN wb_cycle c ON c.id=r.cycle_id "
            f"WHERE (r.cycle_id IS NULL OR c.ended IS NULL){unit_clause} "
            "ORDER BY p.rowid",
            args,
        )
        postings: list[LedgerPosting] = []
        for fill_id, order_id, plan_id, uid, cycle_id, raw_plan, raw_evidence, fee, removed in rows:
            plan_data = json.loads(raw_plan)
            fill_data = json.loads(raw_evidence)
            sec_data = plan_data["position"]["security"]
            rule_data = plan_data.get("rule") or {}
            fee_rule_data = plan_data.get("fee_rule") or {}
            occurred_raw = fill_data.get("occurred_at")
            confirmation_raw = rule_data.get("confirmation", "manual")
            confirmation: Literal["manual", "auto"] = "auto" if confirmation_raw == "auto" else "manual"
            security = Security(
                cast(Literal["SH", "SZ"], sec_data["market"]),
                str(sec_data["code"]),
                sec_data.get("name"),
            )
            etf = is_etf_security(security)
            rate_key = "etf_commission_rate" if etf else "commission_rate"
            min_key = "etf_minimum_commission" if etf else "minimum_commission"
            postings.append(
                LedgerPosting(
                    fill_id=str(fill_id),
                    order_id=str(order_id),
                    plan_id=str(plan_id),
                    unit_id=str(uid),
                    cycle_id=str(cycle_id) if cycle_id is not None else None,
                    environment=cast(TradingEnvironment, plan_data.get("environment", "live")),
                    security=security,
                    side=cast(Side, plan_data["side"]),
                    trading_date=date.fromisoformat(str(fill_data["trading_date"])),
                    shares=int(fill_data["shares"]),
                    amount=Decimal(str(fill_data["amount"])),
                    fee=Decimal(str(fee)),
                    cost_removed=Decimal(str(removed)),
                    batch_id=str(plan_data.get("batch_id", "")),
                    main_node_id=str(plan_data.get("main_node_id", "")),
                    limit_price=Decimal(str(plan_data.get("limit_price", "0"))),
                    confirmation=confirmation,
                    commission_rate=Decimal(str(fee_rule_data.get(rate_key, "0"))),
                    minimum_commission=Decimal(str(fee_rule_data.get(min_key, "0"))),
                    occurred_at=datetime.fromisoformat(str(occurred_raw)) if occurred_raw else None,
                    broker_fill_id=str(fill_data.get("broker_fill_id") or fill_data.get("fill_id") or ""),
                    same_day_sellable=bool(plan_data.get("same_day_sellable", False)),
                )
            )
        return tuple(postings)

    def list_active_cycle_baselines(self, tx: ReadTx, unit_ids: Sequence[str] = ()) -> dict[str, ActiveCycleBaseline]:
        conn = read_conn(tx)
        args: list[str] = []
        unit_clause = ""
        if unit_ids:
            unique_units = tuple(dict.fromkeys(unit_ids))
            placeholders = ",".join("?" for _ in unique_units)
            unit_clause = f" AND c.unit_id IN ({placeholders})"
            args.extend(unique_units)
        cycles = conn.execute(
            f"SELECT c.unit_id, c.id, c.started, c.initial_cash FROM wb_cycle c WHERE c.ended IS NULL{unit_clause}",
            args,
        ).fetchall()
        if not cycles:
            return {}
        cycle_ids = tuple(str(cid) for _, cid, _, _ in cycles)
        placeholders = ",".join("?" for _ in cycle_ids)
        adj_totals: defaultdict[str, Decimal] = defaultdict(lambda: ZERO)
        for cid, amount in conn.execute(
            f"SELECT cycle_id, amount FROM wb_adjustment WHERE cycle_id IN ({placeholders})",
            cycle_ids,
        ):
            adj_totals[str(cid)] += Decimal(str(amount))
        return {
            str(uid): ActiveCycleBaseline(
                unit_id=str(uid),
                cycle_id=str(cid),
                started_at=datetime.fromisoformat(str(started)),
                initial_cash=Decimal(str(initial)),
                net_adjustment=adj_totals[str(cid)],
            )
            for uid, cid, started, initial in cycles
        }

    def read_change_revisions(self, tx: ReadTx) -> dict[ChangeTopic, int]:
        return change_revisions(read_conn(tx))

    def list_active_lots(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> tuple[Lot, ...]:
        return tuple(
            Lot(
                lid,
                PositionKey(uid, Security(market, code, name)),
                date.fromisoformat(day),
                qty,
                Decimal(amount),
                Decimal(fee),
                fill,
                same_day_sellable=bool(same_day_sellable),
            )
            for lid, uid, market, code, name, day, qty, amount, fee, fill, same_day_sellable in read_conn(tx).execute(
                "SELECT l.id,l.unit_id,l.market,l.code,l.name,l.bought,l.shares,l.amount,l.fee,l.fill_id,"
                "l.same_day_sellable FROM wb_lot l "
                "LEFT JOIN wb_posting p ON p.fill_id=l.fill_id LEFT JOIN wb_reservation r ON r.order_id=p.order_id "
                "LEFT JOIN wb_cycle c ON c.id=r.cycle_id WHERE l.shares>0 AND c.ended IS NULL ORDER BY l.bought,l.rowid"
            )
            if not unit_ids or uid in unit_ids
        )

    def list_active_unit_reservations(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> tuple[Reservation, ...]:
        conn = read_conn(tx)
        args: list[str] = []
        unit_clause = ""
        if unit_ids:
            unique_units = tuple(dict.fromkeys(unit_ids))
            placeholders = ",".join("?" for _ in unique_units)
            unit_clause = f" AND unit_id IN ({placeholders})"
            args.extend(unique_units)
        return tuple(
            Reservation(rid, order, PositionKey(uid, Security(market, code, name)), Decimal(cash), shares, status)
            for rid, order, uid, market, code, name, cash, shares, status in conn.execute(
                "SELECT id,order_id,unit_id,market,code,name,cash,shares,status "
                f"FROM wb_reservation WHERE status='active'{unit_clause} ORDER BY rowid",
                args,
            )
        )

    def list_reservations(self, tx: ReadTx, unit_ids: tuple[str, ...] = ()) -> tuple[Reservation, ...]:
        return tuple(
            Reservation(rid, order, PositionKey(uid, Security(market, code, name)), Decimal(cash), shares, status)
            for rid, order, uid, market, code, name, cash, shares, status in read_conn(tx).execute(
                "SELECT id,order_id,unit_id,market,code,name,cash,shares,status FROM wb_reservation ORDER BY rowid"
            )
            if not unit_ids or uid in unit_ids
        )

    def list_active_reservations(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> tuple[Reservation, ...]:
        return tuple(
            Reservation(rid, order, PositionKey(uid, Security(market, code, name)), Decimal(cash), shares, status)
            for rid, order, uid, market, code, name, cash, shares, status in read_conn(tx).execute(
                "SELECT id,order_id,unit_id,market,code,name,cash,shares,status "
                "FROM wb_reservation WHERE status='active' AND cycle_id IS NULL ORDER BY rowid"
            )
            if exclude_order_id is None or order != exclude_order_id
        )

    def get_active_reservation_for_plan(self, tx: ReadTx, order_id: str, plan_id: str) -> tuple[Decimal, int] | None:
        row = (
            read_conn(tx)
            .execute(
                "SELECT cash,shares FROM wb_reservation WHERE order_id=? AND plan_id=? AND status='active'",
                (order_id, plan_id),
            )
            .fetchone()
        )
        return (Decimal(row[0]), row[1]) if row is not None else None

    def create_reservation(self, tx: WriteTx, reservation: Reservation, plan: Plan) -> None:
        pos = reservation.position
        write_conn(tx).execute(
            "INSERT INTO wb_reservation VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                reservation.reservation_id,
                reservation.order_id,
                plan.plan_id,
                canonical_json(plan, adapter=_PLAN),
                pos.unit_id,
                pos.security.market,
                pos.security.code,
                pos.security.name,
                str(reservation.cash),
                reservation.shares,
                reservation.status,
                plan.cycle_id,
            ),
        )

    def record_fill_settlement(
        self,
        tx: WriteTx,
        *,
        unit_id: str,
        unit_cash: Decimal,
        fill: Fill,
        fee: Decimal,
        cost_removed: Decimal,
        new_lot: Lot | None,
        lot_consumptions: tuple[LotConsumption, ...],
        reserved_cash: Decimal,
        reserved_shares: int,
        reservation_status: Literal["active", "consumed"],
    ) -> None:
        conn = write_conn(tx)
        if new_lot is not None:
            conn.execute(
                "INSERT INTO wb_lot VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    new_lot.lot_id,
                    new_lot.position.unit_id,
                    new_lot.position.security.market,
                    new_lot.position.security.code,
                    new_lot.position.security.name,
                    new_lot.trading_date.isoformat(),
                    new_lot.remaining_shares,
                    str(new_lot.remaining_amount),
                    str(new_lot.remaining_fee),
                    new_lot.fill_id,
                    int(new_lot.same_day_sellable),
                ),
            )
        _save_lot_consumptions(conn, lot_consumptions)
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(unit_cash), unit_id))
        conn.execute(
            "INSERT INTO wb_posting VALUES(?,?,?,?,?)",
            (fill.fill_id, fill.order_id, _FILL.dump_json(fill).decode(), str(fee), str(cost_removed)),
        )
        conn.execute(
            "UPDATE wb_reservation SET cash=?,shares=?,status=? WHERE order_id=?",
            (str(reserved_cash), reserved_shares, reservation_status, fill.order_id),
        )

    def release_reservation(self, tx: WriteTx, order_id: str) -> bool:
        conn = write_conn(tx)
        row = conn.execute("SELECT status FROM wb_reservation WHERE order_id=?", (order_id,)).fetchone()
        if row is None:
            return False
        if row[0] == "active":
            conn.execute("UPDATE wb_reservation SET cash='0',shares=0,status='released' WHERE order_id=?", (order_id,))
        return True

    def get_fee_rule(self, tx: ReadTx) -> FeeRule | None:
        row = read_conn(tx).execute("SELECT rule FROM wb_fee_rule WHERE id=1").fetchone()
        return _FEE_RULE.validate_json(row[0]) if row is not None else None

    def save_fee_rule(self, tx: WriteTx, rule: FeeRule) -> None:
        write_conn(tx).execute(
            "INSERT INTO wb_fee_rule VALUES(1,?) ON CONFLICT(id) DO UPDATE SET rule=excluded.rule",
            (canonical_json(rule, adapter=_FEE_RULE),),
        )

    def list_unit_differences(self, tx: ReadTx) -> dict[str, tuple[UnitBlocker, ...]]:
        grouped: defaultdict[str, list[UnitBlocker]] = defaultdict(list)
        for uid, code, market, security_code, name in read_conn(tx).execute(
            "SELECT unit_id,reason_code,market,security_code,name FROM wb_difference ORDER BY reason_code,market,security_code"
        ):
            grouped[uid].append(
                difference_blocker(cast(DifferenceCode, code), _difference_security(market, security_code, name))
            )
        return {uid: tuple(items) for uid, items in grouped.items()}

    def replace_unit_differences(self, tx: WriteTx, differences: Mapping[str, Sequence[UnitBlocker]]) -> None:
        conn = write_conn(tx)
        incoming = {_difference_row(uid, b) for uid, blockers in differences.items() for b in blockers}
        existing = set(conn.execute("SELECT unit_id,reason_code,market,security_code,name FROM wb_difference"))
        if incoming == existing:
            return
        to_delete = existing - incoming
        to_insert = incoming - existing
        if to_delete:
            conn.executemany(
                "DELETE FROM wb_difference WHERE unit_id=? AND reason_code=? AND market=? AND security_code=?",
                (row[:4] for row in to_delete),
            )
        if to_insert:
            conn.executemany("INSERT INTO wb_difference VALUES(?,?,?,?,?)", to_insert)

    def create_allocation_preview(self, tx: WriteTx, view: AllocationView) -> None:
        write_conn(tx).execute(
            "INSERT INTO wb_allocation(id,body,snapshot_received_at,status,confirmed_snapshot) VALUES(?,?,?,?,NULL)",
            _allocation_values(view),
        )

    def get_allocation(self, tx: ReadTx, allocation_id: str) -> AllocationView | None:
        row = (
            read_conn(tx)
            .execute(
                "SELECT body,snapshot_received_at,status FROM wb_allocation WHERE id=?",
                (allocation_id,),
            )
            .fetchone()
        )
        if row is None:
            return None
        return _allocation_view(allocation_id, row[0], row[1], row[2])

    def apply_allocation_confirmation(
        self,
        tx: WriteTx,
        *,
        allocation_id: str,
        confirmed_snapshot_id: str,
        unit_id: str,
        new_unit_cash: Decimal,
        new_lots: tuple[Lot, ...],
        new_external_cash: Decimal,
        external_lot_deductions: tuple[ExternalLotDeduction, ...],
    ) -> None:
        conn = write_conn(tx)
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(new_unit_cash), unit_id))
        if new_lots:
            conn.executemany(
                "INSERT INTO wb_lot VALUES(?,?,?,?,?,?,?,?,?,NULL,?)",
                (
                    (
                        lot.lot_id,
                        lot.position.unit_id,
                        lot.position.security.market,
                        lot.position.security.code,
                        lot.position.security.name,
                        lot.trading_date.isoformat(),
                        lot.remaining_shares,
                        str(lot.remaining_amount),
                        str(lot.remaining_fee),
                        int(lot.same_day_sellable),
                    )
                    for lot in new_lots
                ),
            )
        conn.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(new_external_cash),))
        if external_lot_deductions:
            conn.executemany(
                "UPDATE wb_external_lot SET shares=shares-? WHERE id=?",
                ((item.deduct_shares, item.lot_id) for item in external_lot_deductions),
            )
        conn.execute(
            "UPDATE wb_allocation SET status='confirmed',confirmed_snapshot=? WHERE id=?",
            (confirmed_snapshot_id, allocation_id),
        )

    def get_external_cash(self, tx: ReadTx) -> Decimal | None:
        row = read_conn(tx).execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        return Decimal(row[0]) if row is not None else None

    def set_external_cash(self, tx: WriteTx, cash: Decimal) -> None:
        write_conn(tx).execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(cash),))

    def save_external_baseline(self, tx: WriteTx, cash: Decimal, lots: tuple[ExternalLotRecord, ...]) -> None:
        conn = write_conn(tx)
        conn.execute("INSERT INTO wb_external_cash VALUES(1,?)", (str(cash),))
        if lots:
            conn.executemany(
                "INSERT INTO wb_external_lot VALUES(?,?,?,?,?,?)",
                (
                    (
                        lot.lot_id,
                        lot.security.market,
                        lot.security.code,
                        lot.security.name,
                        lot.bought.isoformat(),
                        lot.shares,
                    )
                    for lot in lots
                ),
            )

    def list_external_lots_for_consumption(
        self, tx: ReadTx, security: Security, day: date, *, mature: bool
    ) -> tuple[ExternalLotRecord, ...]:
        rows = read_conn(tx).execute(
            "SELECT id,market,code,name,bought,shares FROM wb_external_lot "
            "WHERE market=? AND code=? AND (bought<?)=? AND shares>0 ORDER BY bought,rowid",
            (security.market, security.code, day.isoformat(), int(mature)),
        )
        return tuple(
            ExternalLotRecord(lid, Security(market, code, name), date.fromisoformat(bought), shares)
            for lid, market, code, name, bought, shares in rows
        )

    def get_external_order_fee_state(self, tx: ReadTx, reference: ExternalOrderRef) -> ExternalOrderFeeState | None:
        row = (
            read_conn(tx)
            .execute("SELECT amount,rule FROM wb_external_order WHERE id=?", (_external_order_key(reference),))
            .fetchone()
        )
        if row is None:
            return None
        return ExternalOrderFeeState(Decimal(row[0]), _FEE_RULE.validate_json(row[1]))

    def record_external_order_fees(
        self, tx: WriteTx, entries: Sequence[tuple[ExternalOrderRef, Decimal, FeeRule]]
    ) -> None:
        if not entries:
            return
        write_conn(tx).executemany(
            "INSERT INTO wb_external_order VALUES(?,?,?)",
            (
                (_external_order_key(ref), str(amount), canonical_json(rule, adapter=_FEE_RULE))
                for ref, amount, rule in entries
            ),
        )

    def list_external_trades(self, tx: ReadTx) -> tuple[ExternalTrade, ...]:
        result: list[ExternalTrade] = []
        for identity, evidence, allocation in read_conn(tx).execute(
            "SELECT id,evidence,allocation FROM wb_external_fill ORDER BY rowid DESC"
        ):
            fill = _EXTERNAL_FILL.validate_json(evidence)
            result.append(
                ExternalTrade(
                    identity,
                    fill.reference.order_date,
                    fill.reference.contract_number,
                    fill.fill_date,
                    fill.fill_id,
                    fill.security,
                    fill.side,
                    fill.occurred_at,
                    _EXTERNAL_ALLOCATIONS.validate_json(allocation),
                )
            )
        return tuple(result)

    def record_external_fill(
        self,
        tx: WriteTx,
        *,
        identity: str,
        fill: ExternalFill,
        allocations: tuple[ExternalAllocation, ...],
        cumulative_order_amount: Decimal,
        fee_rule: FeeRule,
        unit_cash_updates: tuple[tuple[str, Decimal], ...],
        new_external_cash: Decimal | None,
        new_external_lot: ExternalLotRecord | None,
        external_lot_deductions: tuple[ExternalLotDeduction, ...],
        unit_lot_consumptions: tuple[LotConsumption, ...],
    ) -> None:
        conn = write_conn(tx)
        if new_external_lot is not None:
            conn.execute(
                "INSERT INTO wb_external_lot VALUES(?,?,?,?,?,?)",
                (
                    new_external_lot.lot_id,
                    new_external_lot.security.market,
                    new_external_lot.security.code,
                    new_external_lot.security.name,
                    new_external_lot.bought.isoformat(),
                    new_external_lot.shares,
                ),
            )
        if external_lot_deductions:
            conn.executemany(
                "UPDATE wb_external_lot SET shares=shares-? WHERE id=?",
                ((item.deduct_shares, item.lot_id) for item in external_lot_deductions),
            )
        _save_lot_consumptions(conn, unit_lot_consumptions)
        if unit_cash_updates:
            conn.executemany(
                "UPDATE wb_unit SET cash=? WHERE id=?",
                ((str(cash), uid) for uid, cash in unit_cash_updates),
            )
        if new_external_cash is not None:
            conn.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(new_external_cash),))
        conn.execute(
            "INSERT INTO wb_external_order VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET amount=excluded.amount",
            (
                _external_order_key(fill.reference),
                str(cumulative_order_amount),
                canonical_json(fee_rule, adapter=_FEE_RULE),
            ),
        )
        conn.execute(
            "INSERT INTO wb_external_fill VALUES(?,?,?)",
            (
                identity,
                _EXTERNAL_FILL.dump_json(fill).decode(),
                _EXTERNAL_ALLOCATIONS.dump_json(allocations).decode(),
            ),
        )

    def account_book(self, tx: ReadTx, as_of: date) -> tuple[Decimal, dict[Security, AccountHolding]]:
        conn = read_conn(tx)
        cash = self.total_unit_cash(tx) + (self.get_external_cash(tx) or ZERO)
        shares: Counter[Security] = Counter()
        sellable: Counter[Security] = Counter()
        for market, code, name, bought, quantity, same_day_sellable in conn.execute(
            "SELECT * FROM (SELECT market,code,name,bought,shares,same_day_sellable FROM wb_lot WHERE shares>0 "
            "AND unit_id IN (SELECT id FROM wb_unit WHERE environment='live') UNION ALL "
            "SELECT market,code,name,bought,shares,0 FROM wb_external_lot WHERE shares>0) "
            "ORDER BY name IS NULL, bought DESC"
        ):
            security = Security(market, code, name)
            shares[security] += quantity
            bought_day = date.fromisoformat(bought)
            if lot_is_sellable(security, bought_day, as_of, bool(same_day_sellable)):
                sellable[security] += quantity
        return cash, {
            security: AccountHolding(security, total, sellable[security]) for security, total in shares.items()
        }

    def latest_cash_sync(self, tx: ReadTx) -> CashSync | None:
        row = read_conn(tx).execute("SELECT body FROM wb_cash_sync ORDER BY id DESC LIMIT 1").fetchone()
        return _CASH_SYNC.validate_json(row[0]) if row is not None else None

    def record_cash_sync(self, tx: WriteTx, sync: CashSync) -> None:
        write_conn(tx).execute("INSERT INTO wb_cash_sync(body) VALUES(?)", (canonical_json(sync, adapter=_CASH_SYNC),))

    def ensure_day_start_position(
        self,
        tx: WriteTx,
        *,
        unit_id: str,
        cycle_id: str | None,
        trading_date: date,
        security: Security,
        shares: int,
    ) -> None:
        write_conn(tx).execute(
            "INSERT OR IGNORE INTO wb_day_start_position(unit_id, cycle_id, trading_date, market, code, shares) "
            "VALUES(?,?,?,?,?,?)",
            (unit_id, cycle_id or "", trading_date.isoformat(), security.market, security.code, shares),
        )

    def list_day_start_positions(
        self,
        tx: ReadTx,
        unit_ids: tuple[str, ...],
        *,
        trading_date: date,
        active_cycles: Mapping[str, str | None],
    ) -> dict[PositionKey, int]:
        rows = read_conn(tx).execute(
            "SELECT unit_id, cycle_id, market, code, shares FROM wb_day_start_position WHERE trading_date=?",
            (trading_date.isoformat(),),
        )
        result: dict[PositionKey, int] = {}
        scoped = set(unit_ids) if unit_ids else None
        for uid, cid, market, code, shares in rows:
            if scoped is not None and uid not in scoped:
                continue
            expected_cycle = active_cycles.get(uid) or ""
            if cid != expected_cycle:
                continue
            result[PositionKey(uid, Security(market, code))] = int(shares)
        return result

    def delete_unit(self, tx: WriteTx, unit_id: str) -> None:
        conn = write_conn(tx)
        conn.execute("DELETE FROM wb_unit_difference WHERE unit_id=?", (unit_id,))
        conn.execute("DELETE FROM wb_day_start_position WHERE unit_id=?", (unit_id,))
        conn.execute("DELETE FROM wb_cash_adjustment WHERE unit_id=?", (unit_id,))
        conn.execute("DELETE FROM wb_cycle WHERE unit_id=?", (unit_id,))
        conn.execute("DELETE FROM wb_unit WHERE id=?", (unit_id,))


__all__ = [
    "PORTFOLIO_SCHEMA",
    "ExternalLotDeduction",
    "ExternalLotRecord",
    "ExternalOrderFeeState",
    "PortfolioStore",
    "UnitRecord",
    "install_portfolio_tables",
]
