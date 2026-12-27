from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal, cast
from uuid import uuid4

from contracts.backtest import BacktestUnitConfig
from contracts.common import (
    BEIJING,
    PositionKey,
    Problem,
    Rejected,
    Security,
    Side,
    is_etf_security,
    market_for,
)
from contracts.data import Quote
from contracts.execution import (
    Batch,
    Fill,
    FillRecord,
    OpenOrderSnapshot,
    Order,
    OrderEvidence,
    Plan,
    PlanningDecision,
    PlanStatus,
)
from contracts.formulas import (
    Definition,
    Dependencies,
    FormulaInputs,
    Formulas,
    FormulaSnapshot,
    FormulaUse,
    PositionContext,
)
from contracts.ledger import (
    AccountResources,
    FeeRule,
    Ledger,
    Lot,
    Position,
    Reservation,
    TradingEnvironment,
    Unit,
    UnitConfig,
)
from contracts.runtime import ReadTx, WriteTx
from contracts.watchlists import (
    WatchlistDiff,
    WatchlistMember,
    WatchlistSkippedMember,
    WatchlistWriteOperation,
)
from contracts.workflows import SubmissionPermissions
from market.point_in_time import PointInTimeMarketData, PointInTimeSources
from portfolio.ledger import DEFAULT_SIMULATION_FEE
from scheduler.store import dump
from scheduler.watchlists import WatchlistWriteEntry

from .clock import VirtualClock
from .config import _CENT, WatchlistMeta
from .corporate_and_valuation import consume_sellable_lots_fifo, resolve_buy_fill_same_day_sellable

if TYPE_CHECKING:
    from .sandbox import BacktestSandbox


class _SandboxTx:
    @contextmanager
    def savepoint(self, name: str) -> Generator[None]:
        del name
        yield


class _SandboxUnitOfWork:
    def __init__(self) -> None:
        self._tx = _SandboxTx()

    @contextmanager
    def read(self) -> Generator[ReadTx]:
        yield cast(ReadTx, self._tx)

    @contextmanager
    def write(self) -> Generator[WriteTx]:
        yield cast(WriteTx, self._tx)


class _SandboxWorkflowGate:
    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions:
        del tx, workflow_id, run_id, now
        return SubmissionPermissions(live=True, simulated=True)

    def require_submission(
        self,
        tx: ReadTx,
        workflow_id: str,
        run_id: str,
        now: datetime,
        *,
        environment: TradingEnvironment = "live",
    ) -> None:
        del tx, workflow_id, run_id, now, environment


class _NoopBacktestTerminal:
    def send(self, order_id: str, plan: Plan, deadline: datetime) -> OrderEvidence:
        del order_id, plan, deadline
        raise Rejected(Problem("blocked", "历史回测沙箱禁止调用实盘交易终端"))

    def query(self, order: Order, deadline: datetime) -> OrderEvidence:
        del order, deadline
        raise Rejected(Problem("blocked", "历史回测沙箱禁止调用实盘交易终端"))

    def cancel(self, order: Order, deadline: datetime) -> OrderEvidence:
        del order, deadline
        raise Rejected(Problem("blocked", "历史回测沙箱禁止调用实盘交易终端"))


class _LockedFormulasView:
    def __init__(
        self,
        delegate: Formulas,
        snapshots_by_key: Mapping[str, FormulaSnapshot],
    ) -> None:
        self._delegate = delegate
        self._by_key = dict(snapshots_by_key)
        self._by_id = {snap.snapshot_id: snap for snap in snapshots_by_key.values()}

    def dependencies(self, definition: Definition, use: FormulaUse) -> Dependencies:
        return self._delegate.dependencies(definition, use)

    def evaluate(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float]:
        return self._delegate.evaluate(snapshot, inputs)

    def matches(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> bool:
        return self._delegate.matches(snapshot, inputs)

    def snapshot_for_use(self, use: FormulaUse) -> FormulaSnapshot:
        return self._by_key[dump(use)]

    def snapshot_by_id(self, snapshot_id: str) -> FormulaSnapshot | None:
        return self._by_id.get(snapshot_id)


@dataclass
class _FineDowngradeState:
    security: Security
    order_ids: set[str] = field(default_factory=set)
    reason: str = ""


@dataclass
class _UnitMutableState:
    config: BacktestUnitConfig
    cash: Decimal
    lots: list[Lot] = field(default_factory=list)
    reservations: dict[str, Reservation] = field(default_factory=dict)
    day_start_shares: dict[tuple[date, Security], int] = field(default_factory=dict)
    last_close_prices: dict[Security, tuple[Decimal, date]] = field(default_factory=dict)

    @property
    def cycle_id(self) -> str:
        return f"backtest:{self.config.unit_id}"


def _proportional_cost(total: Decimal, take: int, shares: int, remaining: int) -> Decimal:
    if remaining == 0:
        return total
    return (total * Decimal(take) / Decimal(shares)).quantize(_CENT, rounding=ROUND_HALF_UP)


def _compute_cumulative_fee(rule: FeeRule, side: Side, amount: Decimal, security: Security) -> Decimal:
    if not amount:
        return Decimal(0)
    if is_etf_security(security):
        commission = max(rule.etf_minimum_commission, amount * rule.etf_commission_rate)
        return commission.quantize(_CENT, rounding=ROUND_HALF_UP)
    commission = max(rule.minimum_commission, amount * rule.commission_rate)
    transfer_fee = amount * rule.transfer_fee_rate
    stamp_tax = amount * rule.stamp_tax_rate if side == "sell" else Decimal(0)
    return (
        commission.quantize(_CENT, rounding=ROUND_HALF_UP)
        + transfer_fee.quantize(_CENT, rounding=ROUND_HALF_UP)
        + stamp_tax.quantize(_CENT, rounding=ROUND_HALF_UP)
    )


class _SandboxLedger:
    def __init__(
        self,
        unit_configs: Sequence[BacktestUnitConfig],
        market: PointInTimeMarketData,
        clock: VirtualClock,
    ) -> None:
        self._market = market
        self._clock = clock
        self._states: dict[str, _UnitMutableState] = {
            cfg.unit_id: _UnitMutableState(config=cfg, cash=cfg.initial_capital) for cfg in unit_configs
        }
        self._unit_order: tuple[str, ...] = tuple(cfg.unit_id for cfg in unit_configs)

    @property
    def unit_order(self) -> tuple[str, ...]:
        return self._unit_order

    def state(self, unit_id: str) -> _UnitMutableState:
        return self._states[unit_id]

    def freeze_day_start_positions(self, trading_date: date) -> None:
        for uid in self._unit_order:
            st = self._states[uid]
            by_sec: Counter[Security] = Counter()
            for lot in st.lots:
                if lot.remaining_shares > 0:
                    by_sec[Security(lot.position.security.market, lot.position.security.code)] += lot.remaining_shares
            for sec, shares in by_sec.items():
                st.day_start_shares[(trading_date, sec)] = shares

    def units(self, tx: ReadTx, unit_ids_filter: tuple[str, ...]) -> tuple[Unit, ...]:
        del tx
        target_ids = unit_ids_filter if unit_ids_filter else self._unit_order
        result: list[Unit] = []
        for uid in target_ids:
            st = self._states.get(uid)
            if st is None:
                continue
            occupied_secs: set[tuple[str, str]] = {
                (lot.position.security.market, lot.position.security.code)
                for lot in st.lots
                if lot.remaining_shares > 0
            }
            reserved_cash = Decimal(0)
            for res in st.reservations.values():
                if res.status == "active" and res.cash > 0:
                    occupied_secs.add((res.position.security.market, res.position.security.code))
                    reserved_cash += res.cash
            result.append(
                Unit(
                    unit_id=uid,
                    config=UnitConfig(
                        name=st.config.name,
                        max_holdings=st.config.max_holdings,
                        max_single_position_pct=st.config.max_single_position_pct,
                    ),
                    archived=False,
                    cash=st.cash,
                    reserved_cash=reserved_cash,
                    occupied_holding_quota=len(occupied_secs),
                    blockers=(),
                    environment="simulated",
                    fee_rule=st.config.fee_rule,
                    cycle_id=st.cycle_id,
                    submission_paused=False,
                )
            )
        return tuple(result)

    def positions(
        self, tx: ReadTx, unit_ids_filter: tuple[str, ...], *, as_of: date | None = None
    ) -> tuple[Position, ...]:
        del tx
        today = as_of or self._clock.now().astimezone(BEIJING).date()
        target_ids = unit_ids_filter if unit_ids_filter else self._unit_order
        output: list[Position] = []
        for uid in target_ids:
            st = self._states.get(uid)
            if st is None:
                continue
            by_sec: dict[tuple[str, str], list[Lot]] = defaultdict(list)
            for lot in st.lots:
                if lot.remaining_shares > 0:
                    by_sec[(lot.position.security.market, lot.position.security.code)].append(lot)
            reserved_by_sec: Counter[tuple[str, str]] = Counter()
            for res in st.reservations.values():
                if res.status == "active" and res.shares > 0:
                    reserved_by_sec[(res.position.security.market, res.position.security.code)] += res.shares
            for sec_key in sorted(by_sec):
                lots = by_sec[sec_key]
                total_shares = sum(item.remaining_shares for item in lots)
                sellable_gross = sum(item.remaining_shares for item in lots if item.is_sellable_on(today))
                reserved_shares = reserved_by_sec[sec_key]
                sellable = max(0, sellable_gross - reserved_shares)
                total_cost = sum((item.remaining_amount + item.remaining_fee for item in lots), Decimal(0))
                named_sec = next(
                    (item.position.security for item in reversed(lots) if item.position.security.name), None
                )
                display_sec = named_sec if named_sec is not None else lots[-1].position.security
                output.append(
                    Position(
                        position=PositionKey(uid, display_sec),
                        shares=total_shares,
                        sellable_shares=sellable,
                        reserved_shares=reserved_shares,
                        cost_price=total_cost / Decimal(total_shares),
                    )
                )
        return tuple(output)

    def day_start_positions(
        self, tx: ReadTx, unit_ids_filter: tuple[str, ...], *, as_of: date | None = None
    ) -> dict[PositionKey, int]:
        today = as_of or self._clock.now().astimezone(BEIJING).date()
        target_ids = unit_ids_filter if unit_ids_filter else self._unit_order
        snapshots: dict[PositionKey, int] = {}
        for uid in target_ids:
            st = self._states.get(uid)
            if st is None:
                continue
            for (d_key, sec), shares in st.day_start_shares.items():
                if d_key == today:
                    snapshots[PositionKey(uid, sec)] = shares
        for pos in self.positions(tx, target_ids, as_of=today):
            ident_key = PositionKey(
                pos.position.unit_id,
                Security(pos.position.security.market, pos.position.security.code),
            )
            if ident_key in snapshots:
                snapshots[pos.position] = snapshots[ident_key]
            else:
                snapshots.setdefault(pos.position, pos.shares)
        return snapshots

    def reservations(self, tx: ReadTx, unit_ids_filter: tuple[str, ...]) -> tuple[Reservation, ...]:
        del tx
        target_ids = unit_ids_filter if unit_ids_filter else self._unit_order
        items: list[Reservation] = []
        for uid in target_ids:
            st = self._states.get(uid)
            if st is not None:
                items.extend(st.reservations.values())
        return tuple(items)

    def context(
        self, tx: ReadTx, position: PositionKey, as_of: date, last: Decimal | None, *, need_held_days: bool = True
    ) -> PositionContext:
        del tx
        st = self._states.get(position.unit_id)
        if st is None:
            raise Rejected(Problem("not_found", "找不到回测交易单元", subject=position))
        lots = [
            lot
            for _, lot in sorted(
                (
                    (idx, item)
                    for idx, item in enumerate(st.lots)
                    if item.remaining_shares > 0
                    and item.position.security.market == position.security.market
                    and item.position.security.code == position.security.code
                ),
                key=lambda pair: (pair[1].trading_date, pair[0]),
            )
        ]
        if not lots:
            raise Rejected(Problem("missing_input", "单元没有此证券的剩余批次", subject=position))
        if any(lot.trading_date > as_of for lot in lots) or (last is not None and (not last.is_finite() or last <= 0)):
            raise Rejected(Problem("invalid", "持仓判定日或当前价格无效", subject=position))
        total_shares = sum(lot.remaining_shares for lot in lots)
        cost = sum((lot.remaining_amount + lot.remaining_fee for lot in lots), Decimal(0)) / Decimal(total_shares)
        bought = lots[0].trading_date
        return PositionContext(
            position,
            cost,
            bought,
            self._market.held_days(bought, as_of) if need_held_days else None,
            (last / cost - Decimal(1)) if last is not None else None,
        )

    def fee_rule(self, tx: ReadTx) -> FeeRule:
        del tx
        if self._unit_order:
            return self._states[self._unit_order[0]].config.fee_rule
        return DEFAULT_SIMULATION_FEE

    def cumulative_fee(
        self, rule: FeeRule, side: Literal["buy", "sell"], amount: Decimal, security: Security
    ) -> Decimal:
        return _compute_cumulative_fee(rule, side, amount, security)

    def reserve(self, tx: WriteTx, order_id: str, plan: Plan, account: AccountResources | None) -> Reservation:
        del account
        st = self._states.get(plan.position.unit_id)
        if st is None:
            raise Rejected(Problem("not_found", "找不到回测交易单元"))
        pos = plan.position
        active_for_sec = [
            r
            for r in st.reservations.values()
            if r.status == "active"
            and r.position.security.market == pos.security.market
            and r.position.security.code == pos.security.code
        ]
        if active_for_sec:
            raise Rejected(Problem("blocked", "本回测单元同股已有在途委托占用"))
        unit_snapshot = self.units(tx, (pos.unit_id,))[0]
        holding = next(
            (
                p
                for p in self.positions(tx, (pos.unit_id,))
                if p.position.security.market == pos.security.market and p.position.security.code == pos.security.code
            ),
            None,
        )
        if plan.side == "buy":
            if holding is None and unit_snapshot.occupied_holding_quota >= unit_snapshot.config.max_holdings:
                raise Rejected(Problem("blocked", "超过回测单元持股名额上限"))
            cash_needed = plan.limit_price * Decimal(plan.shares) + plan.estimated_fee
            available = unit_snapshot.cash - unit_snapshot.reserved_cash
            if available < cash_needed:
                raise Rejected(Problem("insufficient_assets", "回测单元可用现金不足"))
            reservation = Reservation(uuid4().hex, order_id, pos, cash_needed, 0, "active")
        else:
            if holding is None or holding.sellable_shares < plan.shares:
                raise Rejected(Problem("insufficient_assets", "回测单元可卖数量不足"))
            reservation = Reservation(uuid4().hex, order_id, pos, Decimal(0), plan.shares, "active")
        st.reservations[order_id] = reservation
        return reservation

    def check_reserved_submission(
        self, tx: ReadTx, order_id: str, plan: Plan, account: AccountResources
    ) -> AccountResources:
        del tx, order_id, plan
        return account

    def apply_fill(
        self, tx: WriteTx, plan: Plan, fill: Fill, previous_shares: int, previous_amount: Decimal
    ) -> Decimal:
        del tx
        st = self._states[plan.position.unit_id]
        ident_sec = Security(plan.position.security.market, plan.position.security.code)
        if (fill.trading_date, ident_sec) not in st.day_start_shares:
            pre_shares = sum(
                lot.remaining_shares
                for lot in st.lots
                if lot.remaining_shares > 0
                and lot.position.security.market == ident_sec.market
                and lot.position.security.code == ident_sec.code
            )
            st.day_start_shares[(fill.trading_date, ident_sec)] = pre_shares

        remaining = plan.shares - previous_shares - fill.shares
        total_amount = previous_amount + fill.amount
        total_fee = self.cumulative_fee(plan.fee_rule, plan.side, total_amount, plan.position.security)
        fee_delta = total_fee - self.cumulative_fee(plan.fee_rule, plan.side, previous_amount, plan.position.security)
        res = st.reservations[fill.order_id]

        if plan.side == "buy":
            st.cash -= fill.amount + fee_delta
            st.lots.append(
                Lot(
                    lot_id=uuid4().hex,
                    position=plan.position,
                    trading_date=fill.trading_date,
                    remaining_shares=fill.shares,
                    remaining_amount=fill.amount,
                    remaining_fee=fee_delta,
                    fill_id=fill.fill_id,
                    same_day_sellable=resolve_buy_fill_same_day_sellable(
                        plan,
                        self._market,
                        fill.occurred_at or self._clock.now(),
                    ),
                )
            )
            rest_amount = plan.limit_price * Decimal(remaining)
            next_reserved_cash = (
                (
                    rest_amount
                    + self.cumulative_fee(plan.fee_rule, "buy", total_amount + rest_amount, plan.position.security)
                    - total_fee
                )
                if remaining > 0
                else Decimal(0)
            )
            st.reservations[fill.order_id] = replace(
                res,
                cash=next_reserved_cash,
                shares=0,
                status="active" if remaining > 0 else "consumed",
            )
        else:
            st.lots = consume_sellable_lots_fifo(st.lots, ident_sec, fill.trading_date, fill.shares)
            st.cash += fill.amount - fee_delta
            st.reservations[fill.order_id] = replace(
                res,
                cash=Decimal(0),
                shares=remaining,
                status="active" if remaining > 0 else "consumed",
            )
        return fee_delta

    def release_remainder(self, tx: WriteTx, order_id: str) -> None:
        del tx
        for st in self._states.values():
            res = st.reservations.get(order_id)
            if res is not None:
                if res.status == "active":
                    st.reservations[order_id] = replace(res, status="released")
                return


class _SandboxPlanningStore:
    def __init__(self) -> None:
        self.batches: dict[str, Batch] = {}
        self.plans: dict[str, Plan] = {}
        self.plan_order: list[str] = []
        self.orders: dict[str, Order] = {}
        self.order_order: list[str] = []
        self.order_by_plan: dict[str, str] = {}
        self.decisions_by_batch: dict[str, list[PlanningDecision]] = defaultdict(list)

    def save_batch(self, tx: WriteTx, batch: Batch) -> None:
        del tx
        self.batches[batch.batch_id] = batch

    def get_batch(self, tx: ReadTx, batch_id: str) -> Batch:
        del tx
        return self.batches[batch_id]

    def save_plan(self, tx: WriteTx, plan: Plan) -> None:
        del tx
        if plan.plan_id not in self.plans:
            self.plan_order.append(plan.plan_id)
        self.plans[plan.plan_id] = plan

    def get_plan(self, tx: ReadTx, plan_id: str) -> Plan:
        del tx
        return self.plans[plan_id]

    def list_plans(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        status: PlanStatus | None = None,
        unit_id: str | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]:
        del tx
        out: list[Plan] = []
        for pid in self.plan_order:
            p = self.plans[pid]
            if batch_id is not None and p.batch_id != batch_id:
                continue
            if status is not None and p.status != status:
                continue
            if unit_id is not None and p.position.unit_id != unit_id:
                continue
            if environment is not None and p.environment != environment:
                continue
            out.append(p)
        return tuple(out)

    def list_unsent_plans(self, tx: ReadTx) -> tuple[Plan, ...]:
        del tx
        return tuple(self.plans[pid] for pid in self.plan_order if self.plans[pid].status in ("pending", "authorized"))

    def list_unreconciled_orders(self, tx: ReadTx) -> tuple[Order, ...]:
        del tx
        return tuple(self.orders[oid] for oid in self.order_order if self.orders[oid].reconciliation != "reconciled")

    def find_order_by_plan(self, tx: ReadTx, plan_id: str) -> Order | None:
        del tx
        oid = self.order_by_plan.get(plan_id)
        return self.orders.get(oid) if oid is not None else None

    def save_order(self, tx: WriteTx, order: Order) -> None:
        del tx
        if order.order_id not in self.orders:
            self.order_order.append(order.order_id)
        self.orders[order.order_id] = order
        self.order_by_plan[order.plan_id] = order.order_id

    def insert_decisions(self, tx: WriteTx, batch_id: str, decisions: Sequence[PlanningDecision]) -> None:
        del tx
        self.decisions_by_batch[batch_id].extend(decisions)


class _SandboxWatchlistBook:
    def __init__(self, metas: Sequence[WatchlistMeta], market: PointInTimeMarketData) -> None:
        self._metas: dict[str, WatchlistMeta] = {m.watchlist_id: m for m in metas}
        self._market = market
        self._permanent: dict[str, dict[tuple[str, str], WatchlistMember]] = {
            m.watchlist_id: {} for m in metas if m.lifetime == "permanent"
        }
        self._daily: dict[str, dict[tuple[str, str], WatchlistMember]] = {
            m.watchlist_id: {} for m in metas if m.lifetime == "trading_day"
        }

    def reset_daily_pools(self) -> None:
        for members in self._daily.values():
            members.clear()

    def _require_meta(self, watchlist_id: str) -> WatchlistMeta:
        meta = self._metas.get(watchlist_id)
        if meta is None:
            raise Rejected(Problem("not_found", f"股票池 {watchlist_id} 不存在"))
        return meta

    def read_members(self, watchlist_id: str) -> tuple[WatchlistMeta, tuple[WatchlistMember, ...]]:
        meta = self._require_meta(watchlist_id)
        bucket = self._permanent[watchlist_id] if meta.lifetime == "permanent" else self._daily[watchlist_id]
        return meta, tuple(bucket[key] for key in sorted(bucket))

    def write(
        self,
        watchlist_id: str,
        operation: WatchlistWriteOperation,
        entries: Sequence[WatchlistWriteEntry],
        *,
        update_existing: bool,
        skipped: Sequence[WatchlistSkippedMember],
        at: datetime,
        deadline: datetime,
    ) -> WatchlistDiff:
        meta = self._require_meta(watchlist_id)
        bucket = self._permanent[watchlist_id] if meta.lifetime == "permanent" else self._daily[watchlist_id]
        current_map = dict(bucket)

        by_sec: dict[tuple[str, str], WatchlistWriteEntry] = {}
        for entry in entries:
            expected_mkt = market_for(entry.security.code)
            if expected_mkt is None or expected_mkt != entry.security.market:
                raise Rejected(
                    Problem(
                        "invalid",
                        f"证券 {entry.security.market}.{entry.security.code} 不在支持的标的范围",
                        subject=entry.security,
                    )
                )
            by_sec[(entry.security.market, entry.security.code)] = entry
        ordered_entries = tuple(by_sec[k] for k in sorted(by_sec))

        if operation == "replace":
            need_quotes = ordered_entries
        elif operation == "add":
            need_quotes = tuple(
                e for e in ordered_entries if update_existing or (e.security.market, e.security.code) not in current_map
            )
        else:
            need_quotes = ()

        quotes_by_sec: dict[Security, Quote | Problem] = {}
        if need_quotes:
            target_secs = tuple(e.security for e in need_quotes)
            try:
                quotes_by_sec = self._market.quote_many(target_secs, deadline, fields=("last",))
            except Rejected as exc:
                quotes_by_sec = {sec: replace(exc.problem, subject=sec) for sec in target_secs}

        joined: list[WatchlistMember] = []
        removed: list[WatchlistMember] = []
        updated: list[WatchlistMember] = []
        unchanged: list[WatchlistMember] = []

        if operation == "add":
            for entry in ordered_entries:
                key = (entry.security.market, entry.security.code)
                prev = current_map.get(key)
                q_res = quotes_by_sec.get(entry.security) or quotes_by_sec.get(
                    Security(entry.security.market, entry.security.code)
                )
                if prev is None:
                    built = self._build_member(entry, q_res, at)
                    bucket[key] = built
                    joined.append(built)
                elif update_existing:
                    built = self._build_member(entry, q_res, at)
                    bucket[key] = built
                    updated.append(built)
                else:
                    unchanged.append(prev)
        elif operation == "remove":
            for entry in ordered_entries:
                key = (entry.security.market, entry.security.code)
                prev = current_map.get(key)
                if prev is not None:
                    bucket.pop(key, None)
                    removed.append(prev)
        else:
            bucket.clear()
            next_keys: set[tuple[str, str]] = set()
            for entry in ordered_entries:
                key = (entry.security.market, entry.security.code)
                next_keys.add(key)
                q_res = quotes_by_sec.get(entry.security) or quotes_by_sec.get(
                    Security(entry.security.market, entry.security.code)
                )
                built = self._build_member(entry, q_res, at)
                bucket[key] = built
                if key in current_map:
                    updated.append(built)
                else:
                    joined.append(built)
            for key, prev in sorted(current_map.items()):
                if key not in next_keys:
                    removed.append(prev)

        day = at.astimezone(BEIJING).date() if meta.lifetime == "trading_day" else None
        return WatchlistDiff(
            watchlist_id=meta.watchlist_id,
            watchlist_name=meta.name,
            lifetime=meta.lifetime,
            trading_date=day,
            operation=operation,
            occurred_at=at,
            joined=tuple(joined),
            removed=tuple(removed),
            updated=tuple(updated),
            unchanged=tuple(unchanged),
            skipped=tuple(skipped),
        )

    def _build_member(
        self,
        entry: WatchlistWriteEntry,
        quote_result: Quote | Problem | None,
        at: datetime,
    ) -> WatchlistMember:
        sec = entry.security
        entry_price: Decimal | None = None
        entry_quote_at: datetime | None = None
        entry_price_problem: Problem | None = None

        if isinstance(quote_result, Quote):
            if not sec.name and quote_result.security.name:
                sec = replace(sec, name=quote_result.security.name)
            last_prob = next((p for p in quote_result.problems if p.field == "last"), None)
            if last_prob is not None:
                entry_price_problem = Problem("missing_input", last_prob.message, subject=sec, field="entry_price")
            elif quote_result.last is None:
                entry_price_problem = Problem("missing_input", "入池时缺少有效最新价", subject=sec, field="entry_price")
            else:
                entry_price = quote_result.last
                entry_quote_at = quote_result.stamp.source_time or quote_result.stamp.received_at
        elif isinstance(quote_result, Problem):
            entry_price_problem = Problem("missing_input", quote_result.message, subject=sec, field="entry_price")
        else:
            entry_price_problem = Problem("missing_input", "入池时未能取得有效报价", subject=sec, field="entry_price")

        if not sec.name:
            cached = self._market.cached_name(sec)
            if cached:
                sec = replace(sec, name=cached)

        return WatchlistMember(
            security=sec,
            entered_at=at,
            entry_price=entry_price,
            entry_price_problem=entry_price_problem,
            entry_quote_at=entry_quote_at,
            source_ids=entry.source_ids,
            entry_rank=entry.entry_rank,
            entry_score=entry.entry_score,
            snapshot_fields=entry.snapshot_fields,
            updated_at=at,
        )


class _SandboxExecutionView:
    def __init__(self, sandbox: BacktestSandbox) -> None:
        self._sandbox = sandbox

    def plan_batch(self, batch: Batch) -> tuple[Plan, ...]:
        return self._sandbox._plan_and_submit_batch(batch)

    def invalidate_unsent(
        self,
        tx: WriteTx,
        workflow_id: str,
        reason: str,
        *,
        run_ids: frozenset[str] | None = None,
        environment: TradingEnvironment | None = None,
    ) -> None:
        del tx, workflow_id, reason, run_ids, environment

    def open_orders_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...] = (),
        workflow_id: str | None = None,
        side: Side | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
    ) -> tuple[OpenOrderSnapshot, ...]:
        del tx, active_cycles
        return self._sandbox.list_open_order_snapshots(unit_ids=unit_ids, workflow_id=workflow_id, side=side)

    def trade_fills_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_id: str,
        environment: TradingEnvironment | None = None,
        cycle_id: str | None = None,
    ) -> tuple[FillRecord, ...]:
        del tx, environment, cycle_id
        return tuple(reversed(self._sandbox.list_fill_records(unit_id=unit_id)))

    def cancel_order(self, order_id: str, key: str) -> Order:
        del key
        order, _, _ = self._sandbox.request_order_cancel(order_id)
        return order


class _SandboxServiceView:
    def __init__(
        self,
        *,
        uow: _SandboxUnitOfWork,
        clock: VirtualClock,
        market: PointInTimeMarketData,
        sources: PointInTimeSources,
        formulas: _LockedFormulasView,
        ledger: _SandboxLedger,
        execution: _SandboxExecutionView,
    ) -> None:
        self.uow = uow
        self.clock = clock
        self.market = market
        self.sources = sources
        self.formulas = formulas
        self.ledger = cast(Ledger, ledger)
        self.execution = execution
