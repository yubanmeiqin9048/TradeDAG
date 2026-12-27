"""
回测隔离沙箱执行引擎：回测单元映射、自动许可与计划提交、股票池与条件历史隔离、同刻度因果调度及逐轮节点追溯。
"""

from __future__ import annotations

import copy
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal, Protocol, cast
from uuid import uuid4

from contracts.backtest import (
    ApproximationKey,
    BacktestApproximations,
    BacktestAssumptionsSummary,
    BacktestDailyPosition,
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestHoldingSummary,
    BacktestMatchingConfig,
    BacktestOrderRecord,
    BacktestUnitConfig,
    BacktestUnitOverride,
    BacktestUnitSummary,
    FineDegradationRecord,
    ReplayCancelRecord,
    ReplayDayTimeline,
    ReplayRoundSummary,
    ReplayRunStatus,
    ReplayTriggerKind,
    UnsettledHoldingWarning,
)
from contracts.common import (
    BEIJING,
    Clock,
    Page,
    PositionKey,
    Problem,
    Rejected,
    Security,
    Side,
    Subject,
    deadline_after,
    is_etf_security,
    market_for,
    price_tick,
)
from contracts.data import Quote, Stamp
from contracts.execution import (
    Batch,
    BookedFill,
    Fill,
    FillRecord,
    Intent,
    OpenOrderSnapshot,
    Order,
    OrderActions,
    OrderEvidence,
    OrderFillNotification,
    OrderLifecycleNotification,
    OrderTerminalNotification,
    Plan,
    PlanningDecision,
    PlanningSkip,
    PlanStatus,
)
from contracts.formulas import (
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
from contracts.sources import EphemeralPublications, SourceResult
from contracts.trace import RunStockTrace, StockTraceMatch, TraceNodeSummary, TracePlanningSkip, UnitTradeTrace
from contracts.watchlists import (
    WatchlistDiff,
    WatchlistLifetime,
    WatchlistMember,
    WatchlistSkippedMember,
    WatchlistSnapshotField,
    WatchlistWriteOperation,
)
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    CancelActionOutcome,
    CancelNode,
    ComputedValue,
    ComputeNode,
    ConditionHistoryRecord,
    EntryEvent,
    Graph,
    Member,
    MemberCancelAction,
    MemberHolding,
    MemberOpenOrder,
    MemberTrace,
    MemberTraceHop,
    Node,
    NodeResult,
    OpenOrdersNode,
    OrderEventFacts,
    OrderEventKind,
    OrderEventSchedule,
    PortResult,
    PositionsNode,
    ResultStatus,
    RouteNode,
    Run,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    SubmissionPermissions,
    TakeNode,
    TradeNode,
    TriggerNode,
    WatchlistEventChange,
    WatchlistEventFacts,
    WatchlistEventSchedule,
    WatchlistNode,
    WatchlistWriteNode,
)
from execution_rules.planning import PLANNED_REASON, Planner
from execution_rules.rules import fill_amount_in_yuan, initial_waiting_reason
from market.calendar import XshgCalendar
from market.historical_cache import HistoricalMarketCache
from market.point_in_time import (
    ApproximationUsageTracker,
    HistoricalApproximations,
    PointInTimeMarketData,
    PointInTimeSourceBackend,
    PointInTimeSources,
)
from portfolio.ledger import DEFAULT_SIMULATION_FEE, WorkbenchLedger
from scheduler.calculation import (
    Evidence,
    RoundCache,
    TradePriceEvaluation,
    _collapse_by_security,
    calculate_compute_detailed,
    calculate_route,
    calculate_sort,
    calculate_trade_pricing,
    evaluate_trade_sizing,
    trade_member_units,
)
from scheduler.collections import combine, order_key
from scheduler.condition_history import (
    apply_route_gating,
    condition_fingerprint,
    has_stateful_rules,
    rule_is_stateful,
)
from scheduler.graph import Step, analyze, entry_scopes, unit_ids, uses, watchlist_ids
from scheduler.runner import PortDelivery, _input_total, _trade_intents
from scheduler.store import dump, identity
from scheduler.watchlists import WatchlistService, WatchlistWriteEntry, WatchlistWriteOrigin

from .clock import (
    CLOSE_AUCTION_TIME,
    OPEN_AUCTION_TIME,
    PRE_OPEN_SETTLEMENT_TIME,
    CompiledSchedulePlan,
    ScheduledTriggerDispatch,
    VirtualClock,
    compile_workflow_schedules,
    next_intraday_checkpoint,
    resolve_open_trading_days,
)
from .corporate_and_valuation import (
    BacktestValuationTracker,
    consume_sellable_lots_fifo,
    resolve_buy_fill_same_day_sellable,
    settle_pre_open_corporate_actions,
)
from .matching_standard import build_backtest_matcher

if TYPE_CHECKING:
    from scheduler.commands import WorkflowCommands

_CENT = Decimal("0.01")
_NAV_QUANT = Decimal("0.000001")
_PCT_QUANT = Decimal("0.0001")
_DEFAULT_LIVE_UNIT_INITIAL_CAPITAL = Decimal("100000.00")
_DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL = Decimal("1000000.00")
_DEFAULT_MAX_CHAIN_DEPTH = 12


class BacktestStoppedError(Exception):
    """
    回测任务收到用户协作取消或宿主退出信号时抛出的内部停止异常。
    """


@dataclass(frozen=True)
class LockedWorkflowSpec:
    """
    回测启动瞬间深拷贝锁定的单张工作流修订或草稿图规格。
    """

    workflow_id: str
    revision_id: str
    graph: Graph
    workflow_name: str = ""
    source_kind: Literal["revision", "draft"] = "revision"


@dataclass(frozen=True)
class WatchlistMeta:
    """
    回测启动瞬间捕获的股票池基础定义（不含正式池现有成员，回测沙箱从空池起步）。
    """

    watchlist_id: str
    name: str
    lifetime: WatchlistLifetime


class BacktestTickMatcher(Protocol):
    """
    在每个市场检查点对 `effective_at < virtual_now` 的在途委托执行回测撮合的可插拔策略协议。
    """

    def on_open_auction(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在 `09:25:00` 开盘集合竞价检查点撮合符合条件的在途委托。
        """
        ...

    def on_continuous_tick(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在连续竞价整分钟检查点撮合 `effective_at < at` 的在途委托。
        """
        ...

    def on_close_auction(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在 `15:00:00` 收盘集合竞价检查点撮合符合条件的在途委托。
        """
        ...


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

    def dependencies(self, definition, use: FormulaUse) -> Dependencies:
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
                if total_shares <= 0:
                    continue
                sellable = sum(item.remaining_shares for item in lots if item.is_sellable_on(today))
                total_cost = sum((item.remaining_amount + item.remaining_fee for item in lots), Decimal(0))
                latest_pos = next(
                    (item.position for item in reversed(lots) if item.position.security.name), lots[-1].position
                )
                res_shares = reserved_by_sec[sec_key]
                output.append(
                    Position(
                        position=latest_pos,
                        shares=total_shares,
                        sellable_shares=max(0, sellable - res_shares),
                        reserved_shares=res_shares,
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


@dataclass(frozen=True)
class _MemberRowEntry:
    node_id: str
    result_id: str
    port_id: str
    kind: Literal["delivered", "skipped"]
    member: Member


@dataclass
class RecordedRoundTrace:
    """
    回测或画布回放单个轮次的内存冻结追溯快照，支持按端口读取成员及按证券反查路径与交易证据。
    """

    summary: ReplayRoundSummary
    run: Run
    workflow_id: str
    revision_id: str
    graph: Graph
    formula_snapshots: tuple[FormulaSnapshot, ...]
    node_results: tuple[NodeResult, ...]
    port_deliveries: dict[tuple[str, str], PortDelivery]
    plans: tuple[Plan, ...]
    skips: tuple[tuple[Intent, PlanningSkip], ...]
    trace_skips: tuple[TracePlanningSkip, ...]
    order_ids: tuple[str, ...]
    cancels: tuple[ReplayCancelRecord, ...]
    watchlist_diffs: tuple[WatchlistDiff, ...]


@dataclass(frozen=True)
class PreparedBacktestConfig:
    """
    启动前单事务校验并深拷贝锁定的回测执行配置。
    """

    workflows: tuple[LockedWorkflowSpec, ...]
    workflow_steps: dict[str, tuple[Step, ...]]
    entry_steps: dict[tuple[str, str], tuple[TriggerNode, tuple[Step, ...]]]
    formula_snapshots: dict[str, FormulaSnapshot]
    units: tuple[BacktestUnitConfig, ...]
    watchlists: tuple[WatchlistMeta, ...]
    trading_days: tuple[date, ...]
    schedule_plan: CompiledSchedulePlan
    matching: BacktestMatchingConfig
    approximations: BacktestApproximations


def _node_display_name(node: Node) -> str:
    if node.name.strip():
        return node.name.strip()
    if isinstance(node.config, TriggerNode) and node.config.name.strip():
        return node.config.name.strip()
    return node.node_id


def _is_no_cancel_window(at: datetime) -> bool:
    t = at.astimezone(BEIJING).time()
    return time(9, 20) <= t < OPEN_AUCTION_TIME or time(14, 57) <= t < CLOSE_AUCTION_TIME


def _order_status_label(order: Order) -> str:
    if order.termination == "filled":
        return "全部成交"
    if order.termination == "remainder_cancelled":
        return "已撤余量" if order.filled_shares > 0 else "已撤单"
    if order.termination in ("rejected", "not_sent"):
        return "已拒绝"
    if order.cancel_state == "requested":
        return "待撤单"
    if order.filled_shares > 0:
        return "部分成交"
    return "在途挂单"


def prepare_backtest_config(
    *,
    uow,
    workflows: Sequence[LockedWorkflowSpec],
    formulas: Formulas,
    ledger: WorkbenchLedger,
    watchlists: WatchlistService | None,
    sources: PointInTimeSourceBackend,
    calendar: XshgCalendar,
    real_clock: Clock,
    start_date: date,
    end_date: date,
    unit_overrides: Mapping[str, BacktestUnitOverride] | None = None,
    manual_schedules: Mapping[tuple[str, str], Sequence[str]] | None = None,
    matching: BacktestMatchingConfig | None = None,
    approximations: BacktestApproximations | None = None,
) -> PreparedBacktestConfig:
    """
    在回测启动前执行完整静态图校验、公式快照锁定、回测单元映射与触发时刻对齐；
    全部在单个只读短事务内完成，后续回测执行零主库访问。
    """
    if not workflows:
        raise Rejected(Problem("invalid", "至少需要选择一张交易工作流", field="workflows"))

    resolved_matching = matching if matching is not None else BacktestMatchingConfig()
    if not resolved_matching.slippage_value.is_finite() or resolved_matching.slippage_value < 0:
        raise Rejected(Problem("invalid", "滑点数值须为非负有限数", field="slippage_value"))
    cap = resolved_matching.volume_participation_cap
    if cap is not None and (not cap.is_finite() or cap <= 0 or cap > Decimal(1)):
        raise Rejected(Problem("invalid", "成交量参与比例上限须在 (0, 1] 范围内", field="volume_participation_cap"))

    resolved_approx = approximations if approximations is not None else BacktestApproximations()
    live_today = real_clock.now().astimezone(BEIJING).date()
    open_days = resolve_open_trading_days(calendar, start_date, end_date, live_today=live_today)

    locked_workflows = tuple(
        LockedWorkflowSpec(
            spec.workflow_id,
            spec.revision_id,
            copy.deepcopy(spec.graph),
            workflow_name=spec.workflow_name or spec.workflow_id,
            source_kind=spec.source_kind,
        )
        for spec in workflows
    )
    schedule_plan = compile_workflow_schedules(
        tuple((spec.workflow_id, spec.graph) for spec in locked_workflows),
        manual_schedules=manual_schedules,
    )

    catalog = {(s.plugin_id, s.strategy_id) for s in sources.strategies()}
    for spec in locked_workflows:
        for node in spec.graph.nodes:
            if isinstance(node.config, SourceNode) and (node.config.plugin_id, node.config.strategy_id) not in catalog:
                raise Rejected(
                    Problem(
                        "invalid",
                        "来源策略不在目录中",
                        workflow_id=spec.workflow_id,
                        node_id=node.node_id,
                        field="strategy_id",
                    )
                )

    overrides_map = dict(unit_overrides) if unit_overrides is not None else {}
    for uid, ov in overrides_map.items():
        if ov.initial_capital is not None and (
            not ov.initial_capital.is_finite() or ov.initial_capital <= Decimal(0) or ov.initial_capital % _CENT != 0
        ):
            raise Rejected(
                Problem(
                    "invalid",
                    f"回测单元 {uid} 初始资金须大于 0 且精确到分",
                    field="unit_overrides",
                )
            )

    referenced_uids: list[str] = []
    referenced_wls: list[str] = []
    workflow_steps_map: dict[str, tuple[Step, ...]] = {}
    entry_steps_map: dict[tuple[str, str], tuple[TriggerNode, tuple[Step, ...]]] = {}
    locked_snapshots: dict[str, FormulaSnapshot] = {}
    preview_snap_fn = getattr(formulas, "preview_snapshot", None)

    with uow.read() as tx:
        for spec in locked_workflows:
            wid = spec.workflow_id
            g = spec.graph
            try:
                steps = analyze(g)
            except Rejected as exc:
                raise Rejected(replace(exc.problem, workflow_id=wid)) from exc

            constant_uses: set[str] = set()
            constant_outputs: dict[str, frozenset[str]] = {}
            signal_outputs: dict[str, set[str]] = {}
            wf_uids: list[str] = []
            has_trade_or_cancel = False

            for step in steps:
                n = step.node
                if n.enabled and isinstance(n.config, (TradeNode, CancelNode)):
                    has_trade_or_cancel = True
                ids = tuple(u for u in unit_ids(n.config) if u.strip())
                if ids:
                    found_units = {u.unit_id for u in ledger.units(tx, ids) if not u.archived}
                    if found_units != set(ids):
                        raise Rejected(
                            Problem("invalid", "交易单元不存在或已归档", wid, node_id=n.node_id, field="unit_ids")
                        )
                    for uid in ids:
                        if uid not in wf_uids:
                            wf_uids.append(uid)
                        if uid not in referenced_uids:
                            referenced_uids.append(uid)

                for wl_id in watchlist_ids(n.config):
                    if watchlists is None or not watchlists.exists(tx, wl_id):
                        raise Rejected(
                            Problem("invalid", "目标股票池不存在", wid, node_id=n.node_id, field="watchlist_id")
                        )
                    if wl_id not in referenced_wls:
                        referenced_wls.append(wl_id)

                for u in uses(n.config):
                    try:
                        deps = formulas.validate_use(tx, u, step.context)
                    except Rejected as exc:
                        raise Rejected(replace(exc.problem, workflow_id=wid, node_id=n.node_id)) from exc
                    if isinstance(deps, Dependencies):
                        if isinstance(n.config, SortNode) and deps.position_fields and len(step.holding_unit_ids) > 1:
                            raise Rejected(
                                Problem(
                                    "invalid",
                                    "多单元持仓排序不能直接引用未指定单元的持仓字段",
                                    wid,
                                    node_id=n.node_id,
                                    field="terms",
                                )
                            )
                        key = dump(u)
                        if deps.constant_only:
                            constant_uses.add(key)
                        if deps.constant_outputs:
                            constant_outputs[key] = frozenset(deps.constant_outputs)
                        if deps.signal_outputs:
                            signal_outputs.setdefault(u.formula_id, set()).update(deps.signal_outputs)
                        if key not in locked_snapshots and callable(preview_snap_fn):
                            locked_snapshots[key] = preview_snap_fn(tx, f"btlock-{identity()}", u)

            if has_trade_or_cancel and not wf_uids:
                raise Rejected(
                    Problem("invalid", "工作流中的交易或撤单节点缺少明确的交易单元归属", wid, field="unit_ids")
                )

            if constant_uses or constant_outputs or signal_outputs:
                try:
                    steps = analyze(
                        g,
                        constant_uses=constant_uses,
                        constant_outputs=constant_outputs,
                        signal_outputs=signal_outputs,
                    )
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, workflow_id=wid)) from exc

            workflow_steps_map[wid] = steps
            scopes = entry_scopes(g, steps)
            for eid, scope_pair in scopes.items():
                entry_steps_map[(wid, eid)] = scope_pair

        unknown_overrides = set(overrides_map) - set(referenced_uids)
        if unknown_overrides:
            bad_uid = min(unknown_overrides)
            raise Rejected(Problem("invalid", f"覆写的交易单元 {bad_uid} 未被所选工作流引用", field="unit_overrides"))

        formal_units = {u.unit_id: u for u in ledger.units(tx, tuple(referenced_uids))} if referenced_uids else {}
        try:
            account_fee: FeeRule | None = ledger.fee_rule(tx)
        except Rejected:
            account_fee = None

        unit_configs: list[BacktestUnitConfig] = []
        for uid in referenced_uids:
            u = formal_units[uid]
            if u.environment == "simulated":
                cycles = ledger.cycles(tx, uid)
                active_cycle = next((c for c in cycles if c.cycle_id == u.cycle_id), cycles[-1] if cycles else None)
                default_cap = (
                    active_cycle.initial_cash
                    if active_cycle is not None and active_cycle.initial_cash > 0
                    else _DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL
                )
                default_fee = u.fee_rule if u.fee_rule is not None else (account_fee or DEFAULT_SIMULATION_FEE)
            else:
                default_cap = _DEFAULT_LIVE_UNIT_INITIAL_CAPITAL
                default_fee = account_fee if account_fee is not None else DEFAULT_SIMULATION_FEE

            ov = overrides_map.get(uid)
            final_cap = (
                ov.initial_capital.quantize(_CENT)
                if ov is not None and ov.initial_capital is not None
                else default_cap.quantize(_CENT)
            )
            final_fee = ov.fee_rule if ov is not None and ov.fee_rule is not None else default_fee
            unit_configs.append(
                BacktestUnitConfig(
                    unit_id=uid,
                    name=u.config.name,
                    source_environment=u.environment,
                    max_holdings=u.config.max_holdings,
                    max_single_position_pct=u.config.max_single_position_pct,
                    initial_capital=final_cap,
                    fee_rule=final_fee,
                )
            )

    watchlist_metas: list[WatchlistMeta] = []
    if watchlists is not None:
        for wl_id in referenced_wls:
            wl_summary, _, _ = watchlists.read_scope_snapshot(wl_id)
            watchlist_metas.append(
                WatchlistMeta(
                    watchlist_id=wl_summary.watchlist_id,
                    name=wl_summary.name,
                    lifetime=wl_summary.lifetime,
                )
            )

    return PreparedBacktestConfig(
        workflows=locked_workflows,
        workflow_steps=workflow_steps_map,
        entry_steps=entry_steps_map,
        formula_snapshots=locked_snapshots,
        units=tuple(unit_configs),
        watchlists=tuple(watchlist_metas),
        trading_days=open_days,
        schedule_plan=schedule_plan,
        matching=resolved_matching,
        approximations=resolved_approx,
    )


class BacktestSandbox:
    """
    完全隔离于正式业务数据库与插件共享时钟的历史回测沙箱会话引擎。
    支持 1 张或多张协同交易工作流共享沙箱内的回测单元账本、股票池、来源进度与条件历史。
    """

    def __init__(
        self,
        prepared: PreparedBacktestConfig,
        *,
        market_cache: HistoricalMarketCache,
        sources_backend: PointInTimeSourceBackend,
        formulas: Formulas,
        calendar: XshgCalendar | None = None,
        matcher: BacktestTickMatcher | None = None,
        max_chain_depth: int = _DEFAULT_MAX_CHAIN_DEPTH,
        pre_open_hook: Callable[[BacktestSandbox, date], None] | None = None,
        retain_all_node_traces: bool = True,
        should_stop: Callable[[], bool] | None = None,
        on_day_completed: Callable[[date, int, int, int, int], None] | None = None,
    ) -> None:
        self.prepared = prepared
        self._calendar = calendar if calendar is not None else XshgCalendar()
        self._matcher: BacktestTickMatcher | None = (
            matcher if matcher is not None else build_backtest_matcher(prepared.matching)
        )
        self._max_chain_depth = max_chain_depth
        self._pre_open_hook = pre_open_hook
        self._retain_all_node_traces = retain_all_node_traces
        self._should_stop = should_stop
        self._on_day_completed = on_day_completed

        first_day = prepared.trading_days[0]
        initial_time = datetime.combine(first_day, PRE_OPEN_SETTLEMENT_TIME, BEIJING)
        self.clock = VirtualClock(initial_time)
        self.usage = ApproximationUsageTracker()
        pit_approx = HistoricalApproximations(
            book_pricing=prepared.approximations.book_pricing,
            static_facts=prepared.approximations.static_facts,
            non_pit_sources=prepared.approximations.non_pit_sources,
        )
        self.pit_market = PointInTimeMarketData(
            market_cache,
            as_of=initial_time,
            approximations=pit_approx,
            usage=self.usage,
            calendar=self._calendar,
        )
        self._source_publications = EphemeralPublications()
        self.pit_sources = PointInTimeSources(
            sources_backend,
            self.pit_market,
            approximations=pit_approx,
            usage=self.usage,
            ephemeral=self._source_publications,
        )

        self._uow = _SandboxUnitOfWork()
        self._gate = _SandboxWorkflowGate()
        self._terminal = _NoopBacktestTerminal()
        self._ledger = _SandboxLedger(prepared.units, self.pit_market, self.clock)
        self._planning_store = _SandboxPlanningStore()
        self._planner = Planner(
            self._uow,
            self._gate,
            cast(Ledger, self._ledger),
            self.pit_market,
            self._terminal,
            self.clock,
            planning_store=self._planning_store,
            allow_book_approximation=prepared.approximations.book_pricing,
            on_book_approximation=self.usage.record_book_pricing,
            allow_optional_limits=True,
        )
        self._watchlists = _SandboxWatchlistBook(prepared.watchlists, self.pit_market)
        self._formulas_view = _LockedFormulasView(formulas, prepared.formula_snapshots)
        self._execution_view = _SandboxExecutionView(self)
        self._service_view = _SandboxServiceView(
            uow=self._uow,
            clock=self.clock,
            market=self.pit_market,
            sources=self.pit_sources,
            formulas=self._formulas_view,
            ledger=self._ledger,
            execution=self._execution_view,
        )

        self._workflows_by_id: dict[str, LockedWorkflowSpec] = {w.workflow_id: w for w in prepared.workflows}
        self._workflow_index: dict[str, int] = {w.workflow_id: idx for idx, w in enumerate(prepared.workflows)}
        self._condition_history: dict[
            tuple[str, str, str, str, date], dict[tuple[str, Security], ConditionHistoryRecord]
        ] = {}
        self._pending_cancel_after_auction: set[str] = set()
        self._booked_fills_by_order: dict[str, list[BookedFill]] = defaultdict(list)
        self._fill_prices_by_id: dict[str, Decimal] = {}
        self._fill_records: list[FillRecord] = []
        self._cancels: list[ReplayCancelRecord] = []
        self._dividends: list[BacktestDividendRecord] = []
        self._valuation = BacktestValuationTracker()
        self._rounds: list[RecordedRoundTrace] = []
        self._rounds_by_id: dict[str, RecordedRoundTrace] = {}
        self._rounds_by_day: dict[date, list[ReplayRoundSummary]] = {d: [] for d in prepared.trading_days}
        self._unit_daily_snapshots: dict[str, list[BacktestDailySnapshot]] = {u.unit_id: [] for u in prepared.units}
        self._portfolio_daily_snapshots: list[BacktestDailySnapshot] = []
        self._daily_positions: list[BacktestDailyPosition] = []
        self._pending_order_notifications: deque[tuple[OrderLifecycleNotification, tuple[str, ...]]] = deque()
        self._seen_entry_events: set[tuple[str, str, str]] = set()
        self._loop_blocked_events: list[EntryEvent] = []
        self._day_orders_submitted: dict[tuple[date, str], int] = Counter()
        self._day_fills_count: dict[tuple[date, str], int] = Counter()
        self._day_turnover: defaultdict[tuple[date, str], Decimal] = defaultdict(lambda: Decimal(0))
        self._day_fees: defaultdict[tuple[date, str], Decimal] = defaultdict(lambda: Decimal(0))
        self._fine_downgrades: dict[tuple[tuple[str, str], date], _FineDowngradeState] = {}

    @property
    def rounds(self) -> tuple[RecordedRoundTrace, ...]:
        """
        返回按虚拟执行因果顺序记录的全部轮次追溯快照。
        """
        return tuple(self._rounds)

    @property
    def loop_blocked_events(self) -> tuple[EntryEvent, ...]:
        """
        返回沙箱内被防环或最大派生深度熔断阻断的事件记录列表。
        """
        return tuple(self._loop_blocked_events)

    def get_round(self, run_id: str) -> RecordedRoundTrace | None:
        """
        按轮次标识读取单轮追溯快照。
        """
        return self._rounds_by_id.get(run_id)

    def has_active_orders(self) -> bool:
        """
        返回沙箱内当前是否存在未终结的在途委托。
        """
        return any(self._planning_store.orders[oid].termination == "open" for oid in self._planning_store.order_order)

    def active_orders_before(self, at: datetime) -> tuple[tuple[Plan, Order], ...]:
        """
        按提交先后顺序返回生效时刻严格早于 `at` 的未终结在途委托与对应计划。
        """
        pairs: list[tuple[Plan, Order]] = []
        for oid in self._planning_store.order_order:
            order = self._planning_store.orders[oid]
            if order.termination != "open":
                continue
            if order.effective_at is not None and order.effective_at < at:
                pairs.append((self._planning_store.plans[order.plan_id], order))
        return tuple(pairs)

    def list_all_orders(self) -> tuple[Order, ...]:
        """
        按提交顺序返回沙箱内全部原单的最新状态。
        """
        return tuple(self._planning_store.orders[oid] for oid in self._planning_store.order_order)

    def list_all_plans(self) -> tuple[Plan, ...]:
        """
        按生成顺序返回沙箱内全部交易计划。
        """
        return tuple(self._planning_store.plans[pid] for pid in self._planning_store.plan_order)

    def list_fill_records(self, *, unit_id: str | None = None) -> tuple[FillRecord, ...]:
        """
        按成交入账顺序返回沙箱内已入账成交视图，可按回测单元过滤。
        """
        if unit_id is None:
            return tuple(self._fill_records)
        return tuple(rec for rec in self._fill_records if rec.position.unit_id == unit_id)

    def list_cancel_records(self) -> tuple[ReplayCancelRecord, ...]:
        """
        按撤单发起顺序返回沙箱内撤单节点产生的全部撤单执行记录。
        """
        return tuple(self._cancels)

    def record_dividend(self, record: BacktestDividendRecord) -> None:
        """
        登记一条盘前除权派息或送转股账本流水记录。
        """
        self._dividends.append(record)

    def list_dividend_records(self, *, unit_id: str | None = None) -> tuple[BacktestDividendRecord, ...]:
        """
        按除权除息结算顺序返回沙箱内全部除权派息与送转股流水，可按回测单元过滤。
        """
        if unit_id is None:
            return tuple(self._dividends)
        return tuple(rec for rec in self._dividends if rec.unit_id == unit_id)

    def list_daily_positions(
        self,
        *,
        unit_id: str | None = None,
        trading_date: date | None = None,
    ) -> tuple[BacktestDailyPosition, ...]:
        """
        按交易日与回测单元顺序返回逐日收盘持仓快照，可按回测单元与交易日过滤。
        """
        items = self._daily_positions
        if unit_id is not None:
            items = [p for p in items if p.unit_id == unit_id]
        if trading_date is not None:
            items = [p for p in items if p.trading_date == trading_date]
        return tuple(items)

    def list_order_records(self) -> tuple[BacktestOrderRecord, ...]:
        """
        按委托提交顺序返回包含计划归属、限价数量与原单状态的完整委托账本记录。
        """
        unit_names = {u.unit_id: u.name for u in self.prepared.units}
        wf_names = {w.workflow_id: (w.workflow_name or w.workflow_id) for w in self.prepared.workflows}
        records: list[BacktestOrderRecord] = []
        for oid in self._planning_store.order_order:
            order = self._planning_store.orders[oid]
            plan = self._planning_store.plans[order.plan_id]
            batch = self._planning_store.batches[plan.batch_id]
            submitted_at = order.effective_at or plan.generated_at
            uid = plan.position.unit_id
            wid = batch.workflow_id
            records.append(
                BacktestOrderRecord(
                    order_id=order.order_id,
                    plan_id=plan.plan_id,
                    batch_id=batch.batch_id,
                    workflow_id=wid,
                    workflow_name=wf_names.get(wid, wid),
                    run_id=batch.run_id,
                    node_id=plan.main_node_id,
                    unit_id=uid,
                    unit_name=unit_names.get(uid, uid),
                    security=plan.position.security,
                    side=plan.side,
                    trading_date=submitted_at.astimezone(BEIJING).date(),
                    submitted_at=submitted_at,
                    limit_price=plan.limit_price,
                    shares=plan.shares,
                    estimated_fee=plan.estimated_fee,
                    order=order,
                )
            )
        return tuple(records)

    def unit_daily_snapshots(self, unit_id: str) -> tuple[BacktestDailySnapshot, ...]:
        """
        返回指定回测单元的逐交易日收盘资产快照列表。
        """
        return tuple(self._unit_daily_snapshots.get(unit_id, ()))

    def list_unsettled_holding_warnings(self, *, unit_id: str | None = None) -> tuple[UnsettledHoldingWarning, ...]:
        """
        返回回测或回放结束时未了结的停牌、退市或无后续历史行情持仓警示列表，可按回测单元过滤。
        """
        _, warnings_by_unit, all_warnings = self._valuation.inspect_terminal_holdings(self)
        if unit_id is None:
            return all_warnings
        return warnings_by_unit.get(unit_id, ())

    def build_holding_summaries(self, *, unit_id: str | None = None) -> tuple[BacktestHoldingSummary, ...]:
        """
        返回回测或回放结束时剩余持仓的成本、估值、持有交易日数与停牌退市状态摘要列表，可按回测单元过滤。
        """
        holdings_by_unit, _, _ = self._valuation.inspect_terminal_holdings(self)
        if unit_id is not None:
            return holdings_by_unit.get(unit_id, ())
        merged: list[BacktestHoldingSummary] = []
        for cfg in self.prepared.units:
            merged.extend(holdings_by_unit.get(cfg.unit_id, ()))
        return tuple(merged)

    def update_order_waiting_reason(self, order_id: str, reason: str) -> None:
        """
        更新未终结且未处于顺延待撤状态的在途原单的未成交或等待原因说明。
        """
        order = self._planning_store.orders.get(order_id)
        if order is None or order.termination != "open" or order.cancel_state == "requested":
            return
        if order.waiting_reason == reason:
            return
        with self._uow.write() as tx:
            self._planning_store.save_order(tx, replace(order, waiting_reason=reason))

    def list_open_order_snapshots(
        self,
        *,
        unit_ids: tuple[str, ...] = (),
        workflow_id: str | None = None,
        side: Side | None = None,
    ) -> tuple[OpenOrderSnapshot, ...]:
        """
        返回沙箱内当前未终结的在途委托结构化快照。
        """
        unit_filter = set(unit_ids) if unit_ids else None
        out: list[OpenOrderSnapshot] = []
        for oid in self._planning_store.order_order:
            order = self._planning_store.orders[oid]
            if order.termination != "open":
                continue
            plan = self._planning_store.plans[order.plan_id]
            batch = self._planning_store.batches[plan.batch_id]
            if unit_filter is not None and plan.position.unit_id not in unit_filter:
                continue
            if workflow_id is not None and batch.workflow_id != workflow_id:
                continue
            if side is not None and plan.side != side:
                continue
            out.append(
                OpenOrderSnapshot(
                    order_id=order.order_id,
                    plan_id=plan.plan_id,
                    workflow_id=batch.workflow_id,
                    source_node_id=plan.main_node_id,
                    unit_id=plan.position.unit_id,
                    environment="simulated",
                    cycle_id=plan.cycle_id,
                    security=plan.position.security,
                    side=plan.side,
                    order_price=plan.limit_price,
                    order_shares=plan.shares,
                    filled_shares=order.filled_shares,
                    remaining_shares=order.remaining_shares or 0,
                    submitted_at=order.effective_at or plan.generated_at,
                    status=_order_status_label(order),
                    reconciliation=order.reconciliation,
                    termination=order.termination,
                    cancel_state=order.cancel_state,
                )
            )
        return tuple(out)

    def record_order_fill(
        self,
        order_id: str,
        *,
        shares: int,
        price: Decimal,
        filled_at: datetime,
    ) -> tuple[OrderFillNotification, OrderTerminalNotification | None]:
        """
        对指定在途原单记入一笔回测成交，按原单累计成交额精确计费并入队委托生命周期事件。
        """
        order = self._planning_store.orders[order_id]
        if order.termination != "open" or shares <= 0:
            raise Rejected(Problem("blocked", "原单已终结或成交数量无效"))
        plan = self._planning_store.plans[order.plan_id]
        batch = self._planning_store.batches[plan.batch_id]
        rem_before = (
            order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
        )
        if shares > rem_before:
            raise Rejected(Problem("invalid", "成交股数超过原单剩余未成交数量"))

        tick = price_tick(plan.position.security)
        execution_price = price.quantize(tick, rounding=ROUND_HALF_UP)
        amount = fill_amount_in_yuan(execution_price, shares)
        trading_date = filled_at.astimezone(BEIJING).date()
        fill_id = f"btfill-{identity()}"
        raw_fill = Fill(
            fill_id=fill_id,
            order_id=order_id,
            external_order_id=order.external_order_id or order_id,
            trading_date=trading_date,
            shares=shares,
            amount=amount,
            occurred_at=filled_at,
        )
        with self._uow.write() as tx:
            fee_delta = self._ledger.apply_fill(
                tx,
                plan,
                raw_fill,
                order.filled_shares,
                order.filled_amount,
            )

        is_first_fill = order.filled_shares == 0
        cum_shares = order.filled_shares + shares
        cum_amount = order.filled_amount + amount
        cum_fee = order.calculated_fee + fee_delta
        rem_after = plan.shares - cum_shares
        is_done = rem_after == 0
        has_pending_cancel = order_id in self._pending_cancel_after_auction or order.cancel_state == "requested"
        next_cancel_state = "rejected" if (is_done and order.cancel_state == "requested") else order.cancel_state
        if is_done:
            next_waiting = None
            next_actions = OrderActions(can_cancel=False)
        elif has_pending_cancel:
            next_waiting = order.waiting_reason
            next_actions = OrderActions(can_cancel=False, cancel_blocked_reason="已登记竞价后顺延撤单")
        else:
            next_waiting = "部分成交，等待后续行情继续撮合"
            next_actions = OrderActions(can_cancel=True)
        updated_order = replace(
            order,
            termination="filled" if is_done else "open",
            cancel_state=next_cancel_state,
            reconciliation="reconciled" if is_done else "tracking",
            filled_shares=cum_shares,
            filled_amount=cum_amount,
            calculated_fee=cum_fee,
            remaining_shares=rem_after,
            waiting_reason=next_waiting,
            actions=next_actions,
        )
        with self._uow.write() as tx:
            self._planning_store.save_order(tx, updated_order)
        if is_done:
            self._pending_cancel_after_auction.discard(order_id)

        booked = BookedFill(
            fill_id=fill_id,
            broker_fill_id=fill_id,
            order_id=order_id,
            external_order_id=updated_order.external_order_id or order_id,
            trading_date=trading_date,
            shares=shares,
            amount=amount,
            occurred_at=filled_at,
        )
        self._booked_fills_by_order[order_id].append(booked)
        self._fill_prices_by_id[fill_id] = execution_price
        self._fill_records.append(
            FillRecord(
                fill_id=fill_id,
                broker_fill_id="",
                order_id=order_id,
                plan_id=plan.plan_id,
                batch_id=batch.batch_id,
                workflow_id=batch.workflow_id,
                run_id=batch.run_id,
                main_node_id=plan.main_node_id,
                cycle_id=plan.cycle_id,
                environment="simulated",
                position=plan.position,
                side=plan.side,
                trading_date=trading_date,
                filled_at=filled_at,
                shares=shares,
                price=execution_price,
                amount=amount,
                fee=fee_delta,
            )
        )
        uid = plan.position.unit_id
        self._day_fills_count[(trading_date, uid)] += 1
        self._day_turnover[(trading_date, uid)] += amount
        self._day_fees[(trading_date, uid)] += fee_delta

        source_nodes = plan.source_node_ids or (plan.main_node_id,)
        fill_note = OrderFillNotification(
            order_id=order_id,
            plan=plan,
            workflow_id=batch.workflow_id,
            node_ids=source_nodes,
            fill=booked,
            is_first_fill=is_first_fill,
            cumulative_filled_shares=cum_shares,
            cumulative_filled_amount=cum_amount,
            event_time=filled_at,
        )
        self._pending_order_notifications.append((fill_note, (f"order:{order_id}",)))
        term_note: OrderTerminalNotification | None = None
        if is_done:
            term_note = OrderTerminalNotification(
                order=updated_order,
                plan=plan,
                workflow_id=batch.workflow_id,
                node_ids=source_nodes,
                event_time=filled_at,
            )
            self._pending_order_notifications.append((term_note, (f"order:{order_id}",)))
        return fill_note, term_note

    def request_order_cancel(
        self,
        order_id: str,
        *,
        incoming_path: tuple[str, ...] = (),
        defer_in_no_cancel_window: bool = True,
    ) -> tuple[Order, CancelActionOutcome, str | None]:
        """
        对指定在途原单执行回测撤单；处于 `09:20–09:25` 或 `14:57–15:00` 禁撤时段时顺延至当场竞价结束后生效。
        """
        order = self._planning_store.orders.get(order_id)
        if order is None:
            raise Rejected(Problem("not_found", "未找到目标在途原单"))
        if order.termination != "open":
            return order, "rejected", "原单已终结，无法撤单"
        if order_id in self._pending_cancel_after_auction:
            return order, "already_requested", "原单已在禁撤时段登记顺延撤单"

        at = self.clock.now()
        if defer_in_no_cancel_window and _is_no_cancel_window(at):
            self._pending_cancel_after_auction.add(order_id)
            deferred = replace(
                order,
                cancel_state="requested",
                waiting_reason="集合竞价禁撤时段已登记撤单，待竞价结束后撤除剩余未成部分",
                actions=OrderActions(can_cancel=False, cancel_blocked_reason="已登记竞价后顺延撤单"),
            )
            with self._uow.write() as tx:
                self._planning_store.save_order(tx, deferred)
            return deferred, "requested", "集合竞价禁撤时段，已顺延至竞价结束后撤单"

        return self._confirm_order_cancellation(order, at, incoming_path=incoming_path), "confirmed", None

    def _confirm_order_cancellation(
        self,
        order: Order,
        at: datetime,
        *,
        incoming_path: tuple[str, ...] = (),
        cancel_state: Literal["none", "confirmed"] = "confirmed",
    ) -> Order:
        self._pending_cancel_after_auction.discard(order.order_id)
        with self._uow.write() as tx:
            self._ledger.release_remainder(tx, order.order_id)
            cancelled = replace(
                order,
                termination="remainder_cancelled",
                cancel_state=cancel_state,
                reconciliation="reconciled",
                remaining_shares=0,
                waiting_reason=None,
                actions=OrderActions(can_cancel=False, cancel_blocked_reason="原单已撤除终结"),
            )
            self._planning_store.save_order(tx, cancelled)

        plan = self._planning_store.plans[order.plan_id]
        batch = self._planning_store.batches[plan.batch_id]
        note = OrderTerminalNotification(
            order=cancelled,
            plan=plan,
            workflow_id=batch.workflow_id,
            node_ids=plan.source_node_ids or (plan.main_node_id,),
            event_time=at,
        )
        path = (*incoming_path, f"order:{order.order_id}") if incoming_path else (f"order:{order.order_id}",)
        self._pending_order_notifications.append((note, path))
        return cancelled

    def record_fine_downgrade(
        self,
        security: Security,
        trading_date: date,
        order_id: str,
        reason: str,
    ) -> None:
        """
        记录精细模式在指定 `(证券, 交易日)` 因缺少历史分笔成交自动降级为标准模式撮合的委托笔数与原因。
        同一原单跨多个分钟检查点继续撮合时仅记为 1 笔降级委托。
        """
        sec_key = (security.market, security.code)
        key = (sec_key, trading_date)
        resolved_name = security.name or self.pit_market.cached_name(security)
        resolved_sec = Security(security.market, security.code, resolved_name)
        existing = self._fine_downgrades.get(key)
        if existing is None:
            state = _FineDowngradeState(security=resolved_sec, reason=reason)
            state.order_ids.add(order_id)
            self._fine_downgrades[key] = state
            return
        if not existing.security.name and resolved_sec.name:
            existing.security = resolved_sec
        if not existing.reason and reason:
            existing.reason = reason
        existing.order_ids.add(order_id)

    def fail_order_missing_trades(
        self,
        order_id: str,
        reason: str,
        *,
        at: datetime | None = None,
    ) -> Order:
        """
        在精细模式 `strict` 策略下将缺少历史分笔数据的在途原单终结为拒绝失败，立即释放资金或持仓预占并入队终结委托事件。
        """
        order = self._planning_store.orders.get(order_id)
        if order is None:
            raise Rejected(Problem("not_found", "未找到目标在途原单"))
        if order.termination != "open":
            return order

        event_at = at if at is not None else self.clock.now()
        self._pending_cancel_after_auction.discard(order_id)
        next_cancel_state = "rejected" if order.cancel_state == "requested" else order.cancel_state
        with self._uow.write() as tx:
            self._ledger.release_remainder(tx, order_id)
            plan = replace(self._planning_store.plans[order.plan_id], reason=reason)
            self._planning_store.save_plan(tx, plan)
            failed = replace(
                order,
                acceptance="rejected",
                termination="rejected",
                cancel_state=next_cancel_state,
                reconciliation="reconciled",
                remaining_shares=0,
                waiting_reason=reason,
                actions=OrderActions(can_cancel=False, cancel_blocked_reason=reason),
            )
            self._planning_store.save_order(tx, failed)

        batch = self._planning_store.batches[plan.batch_id]
        note = OrderTerminalNotification(
            order=failed,
            plan=plan,
            workflow_id=batch.workflow_id,
            node_ids=plan.source_node_ids or (plan.main_node_id,),
            event_time=event_at,
        )
        self._pending_order_notifications.append((note, (f"order:{order_id}",)))
        return failed

    def run(self) -> None:
        """
        按离散虚拟事件时钟完整推进 `[start_date, end_date]` 内全部交易日与同刻度因果事件链。
        """
        sched_times = self.prepared.schedule_plan.scheduled_times
        triggers_by_time = self.prepared.schedule_plan.triggers_by_time
        total_days = len(self.prepared.trading_days)

        for day_idx, trading_date in enumerate(self.prepared.trading_days, start=1):
            if self._should_stop is not None and self._should_stop():
                raise BacktestStoppedError
            self._on_day_pre_open(trading_date)
            current_t: time | None = None
            while True:
                if self._should_stop is not None and self._should_stop():
                    raise BacktestStoppedError
                next_t = next_intraday_checkpoint(
                    current_t,
                    sched_times,
                    has_active_orders=self.has_active_orders(),
                )
                if next_t is None:
                    break
                current_t = next_t
                virtual_now = datetime.combine(trading_date, current_t, BEIJING)
                self._step_at(virtual_now, triggers_by_time.get(current_t, ()))
            self._record_day_eod_snapshots(trading_date)
            if self._on_day_completed is not None:
                self._on_day_completed(
                    trading_date,
                    day_idx,
                    total_days,
                    len(self._rounds),
                    len(self._fill_records),
                )

    def _on_day_pre_open(self, trading_date: date) -> None:
        pre_open_at = datetime.combine(trading_date, PRE_OPEN_SETTLEMENT_TIME, BEIJING)
        self.clock.set(pre_open_at)
        self.pit_market.set_as_of(pre_open_at)
        settle_pre_open_corporate_actions(self, trading_date)
        if self._pre_open_hook is not None:
            self._pre_open_hook(self, trading_date)
        self._watchlists.reset_daily_pools()
        self._condition_history = {k: v for k, v in self._condition_history.items() if k[4] == trading_date}
        self._ledger.freeze_day_start_positions(trading_date)

    def _step_at(
        self,
        virtual_now: datetime,
        scheduled_dispatches: tuple[ScheduledTriggerDispatch, ...],
    ) -> None:
        self.clock.set(virtual_now)
        self.pit_market.set_as_of(virtual_now)

        self._process_market_and_inflight_orders(virtual_now)

        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]] = deque()
        self._drain_order_events(virtual_now, derived_watchlist_diffs)

        for dispatch in scheduled_dispatches:
            self._execute_trigger_round(
                workflow_id=dispatch.workflow_id,
                entry_id=dispatch.entry_id,
                trigger_kind=dispatch.trigger_kind,
                virtual_now=virtual_now,
                derived_watchlist_diffs=derived_watchlist_diffs,
                chain_id=None,
                chain_path=(f"{dispatch.workflow_id}:{dispatch.entry_id}",),
            )
            self._drain_order_events(virtual_now, derived_watchlist_diffs)

        self._drain_watchlist_events(virtual_now, derived_watchlist_diffs)

    def _process_market_and_inflight_orders(self, virtual_now: datetime) -> None:
        t = virtual_now.time()
        if t == OPEN_AUCTION_TIME:
            if self._matcher is not None:
                self._matcher.on_open_auction(self, virtual_now)
            self._flush_deferred_auction_cancels(virtual_now)
        elif (time(9, 31) <= t <= time(11, 30)) or (time(13, 1) <= t <= time(14, 57)):
            if self._matcher is not None and self.active_orders_before(virtual_now):
                self._matcher.on_continuous_tick(self, virtual_now)
        elif t == CLOSE_AUCTION_TIME:
            if self._matcher is not None:
                self._matcher.on_close_auction(self, virtual_now)
            self._flush_deferred_auction_cancels(virtual_now)
            self._terminate_eod_unfilled_orders(virtual_now)

    def _flush_deferred_auction_cancels(self, virtual_now: datetime) -> None:
        if not self._pending_cancel_after_auction:
            return
        for oid in list(self._planning_store.order_order):
            if oid in self._pending_cancel_after_auction:
                order = self._planning_store.orders[oid]
                if order.termination == "open":
                    self._confirm_order_cancellation(order, virtual_now)
                else:
                    self._pending_cancel_after_auction.discard(oid)

    def _terminate_eod_unfilled_orders(self, virtual_now: datetime) -> None:
        for oid in list(self._planning_store.order_order):
            order = self._planning_store.orders[oid]
            if order.termination == "open":
                self._confirm_order_cancellation(order, virtual_now, cancel_state="none")

    def _iter_enabled_event_entries(
        self, mode: Literal["order_event", "watchlist_event"]
    ) -> list[tuple[int, str, Node, TriggerNode]]:
        found: list[tuple[int, str, Node, TriggerNode]] = []
        for wf_idx, spec in enumerate(self.prepared.workflows):
            nodes = sorted(
                (n for n in spec.graph.nodes if n.enabled and isinstance(n.config, TriggerNode)),
                key=lambda n: n.node_id,
            )
            for node in nodes:
                cfg = node.config
                assert isinstance(cfg, TriggerNode)
                if (
                    mode == "order_event"
                    and isinstance(cfg.schedule, OrderEventSchedule)
                    or mode == "watchlist_event"
                    and isinstance(cfg.schedule, WatchlistEventSchedule)
                ):
                    found.append((wf_idx, spec.workflow_id, node, cfg))
        return found

    def _drain_order_events(
        self,
        virtual_now: datetime,
        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]],
    ) -> None:
        if not self._pending_order_notifications:
            return
        order_entries = self._iter_enabled_event_entries("order_event")
        if not order_entries:
            self._pending_order_notifications.clear()
            return

        def matches_scope(
            target_wf_id: str,
            schedule: OrderEventSchedule,
            source_wf_id: str,
            node_ids: tuple[str, ...],
            unit_id: str,
            side: Side,
        ) -> bool:
            if schedule.scope == "current_workflow":
                if source_wf_id != target_wf_id:
                    return False
                if schedule.node_ids and not any(nid in schedule.node_ids for nid in node_ids):
                    return False
                if schedule.unit_ids and unit_id not in schedule.unit_ids:
                    return False
            elif unit_id not in schedule.unit_ids:
                return False
            return schedule.side is None or side == schedule.side

        while self._pending_order_notifications:
            note, incoming_path = self._pending_order_notifications.popleft()
            plan = note.plan
            uid = plan.position.unit_id
            sec = plan.position.security
            side = plan.side

            if isinstance(note, OrderFillNotification):
                fill_px = self._fill_prices_by_id.get(note.fill.fill_id, note.fill.amount / Decimal(note.fill.shares))
                avg_px = (
                    note.cumulative_filled_amount / Decimal(note.cumulative_filled_shares)
                    if note.cumulative_filled_shares > 0
                    else None
                )
                candidates: list[tuple[OrderEventKind, str, str]] = [
                    (
                        "each_fill",
                        f"order:each_fill:{note.order_id}:{note.fill.fill_id}",
                        f"order:{note.order_id}:fill:{note.fill.fill_id}",
                    )
                ]
                if note.is_first_fill:
                    candidates.append(
                        ("first_fill", f"order:first_fill:{note.order_id}", f"order:{note.order_id}:first_fill")
                    )
                for _wf_idx, target_wf_id, entry_node, entry_cfg in order_entries:
                    sched = entry_cfg.schedule
                    assert isinstance(sched, OrderEventSchedule)
                    if not matches_scope(target_wf_id, sched, note.workflow_id, note.node_ids, uid, side):
                        continue
                    for kind, evt_id, chain_id in candidates:
                        if sched.event_kind != kind:
                            continue
                        facts = OrderEventFacts(
                            event_kind=kind,
                            order_id=note.order_id,
                            plan_id=plan.plan_id,
                            source_workflow_id=note.workflow_id,
                            source_node_id=plan.main_node_id,
                            source_node_ids=note.node_ids,
                            unit_id=uid,
                            environment="simulated",
                            side=side,
                            security=sec,
                            event_time=note.event_time,
                            fill_id=note.fill.fill_id,
                            fill_price=fill_px,
                            fill_shares=note.fill.shares,
                            fill_amount=note.fill.amount,
                            cumulative_filled_shares=note.cumulative_filled_shares,
                            cumulative_filled_amount=note.cumulative_filled_amount,
                            average_fill_price=avg_px,
                        )
                        self._dispatch_event_entry_if_allowed(
                            event_id=evt_id,
                            event_type="order_event",
                            target_wf_id=target_wf_id,
                            entry_node=entry_node,
                            chain_id=chain_id,
                            incoming_path=incoming_path,
                            virtual_now=virtual_now,
                            securities=(sec,),
                            order_event=facts,
                            watchlist_event=None,
                            derived_watchlist_diffs=derived_watchlist_diffs,
                        )
            elif isinstance(note, OrderTerminalNotification):
                order = note.order
                term = order.termination
                if order.reconciliation != "reconciled" or term not in (
                    "filled",
                    "remainder_cancelled",
                    "rejected",
                    "not_sent",
                ):
                    continue
                term_kinds: list[OrderEventKind] = ["any_terminal"]
                if term == "filled":
                    term_kinds.append("all_filled")
                elif term == "remainder_cancelled":
                    term_kinds.append("cancelled_remainder")
                elif term in ("rejected", "not_sent"):
                    term_kinds.append("rejected_or_unsent")
                avg_px = order.filled_amount / Decimal(order.filled_shares) if order.filled_shares > 0 else None
                for _wf_idx, target_wf_id, entry_node, entry_cfg in order_entries:
                    sched = entry_cfg.schedule
                    assert isinstance(sched, OrderEventSchedule)
                    if sched.event_kind not in term_kinds:
                        continue
                    if not matches_scope(target_wf_id, sched, note.workflow_id, note.node_ids, uid, side):
                        continue
                    evt_id = f"order:{sched.event_kind}:{order.order_id}"
                    chain_id = f"order:{order.order_id}:terminal:{sched.event_kind}"
                    facts = OrderEventFacts(
                        event_kind=sched.event_kind,
                        order_id=order.order_id,
                        plan_id=plan.plan_id,
                        source_workflow_id=note.workflow_id,
                        source_node_id=plan.main_node_id,
                        source_node_ids=note.node_ids,
                        unit_id=uid,
                        environment="simulated",
                        side=side,
                        security=sec,
                        event_time=note.event_time,
                        termination=term,
                        cumulative_filled_shares=order.filled_shares,
                        cumulative_filled_amount=order.filled_amount,
                        average_fill_price=avg_px,
                    )
                    self._dispatch_event_entry_if_allowed(
                        event_id=evt_id,
                        event_type="order_event",
                        target_wf_id=target_wf_id,
                        entry_node=entry_node,
                        chain_id=chain_id,
                        incoming_path=incoming_path,
                        virtual_now=virtual_now,
                        securities=(sec,),
                        order_event=facts,
                        watchlist_event=None,
                        derived_watchlist_diffs=derived_watchlist_diffs,
                    )

    def _drain_watchlist_events(
        self,
        virtual_now: datetime,
        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]],
    ) -> None:
        if not derived_watchlist_diffs:
            return
        wl_entries = self._iter_enabled_event_entries("watchlist_event")
        if not wl_entries:
            derived_watchlist_diffs.clear()
            return

        while derived_watchlist_diffs:
            diff, origin = derived_watchlist_diffs.popleft()
            if not diff.joined and not diff.removed:
                continue
            op_id = identity()
            chain_id = origin.chain_id or f"wl:{op_id}"
            incoming_path = origin.chain_path or (f"watchlist:{diff.watchlist_id}",)
            batches: list[tuple[WatchlistEventChange, tuple[WatchlistMember, ...]]] = []
            if diff.joined:
                batches.append(("joined", diff.joined))
            if diff.removed:
                batches.append(("removed", diff.removed))

            for _wf_idx, target_wf_id, entry_node, entry_cfg in wl_entries:
                sched = entry_cfg.schedule
                assert isinstance(sched, WatchlistEventSchedule)
                if sched.watchlist_id != diff.watchlist_id:
                    continue
                for change, members in batches:
                    if sched.change != change:
                        continue
                    facts = WatchlistEventFacts(
                        watchlist_id=diff.watchlist_id,
                        watchlist_name=diff.watchlist_name,
                        change=change,
                        operation=diff.operation,
                        event_time=diff.occurred_at,
                        members=members,
                        source_workflow_id=origin.workflow_id,
                        source_entry_id=origin.entry_id,
                        source_node_id=origin.node_id,
                        source_run_id=origin.run_id,
                    )
                    self._dispatch_event_entry_if_allowed(
                        event_id=f"wl:{diff.watchlist_id}:{change}:{op_id}",
                        event_type="watchlist_event",
                        target_wf_id=target_wf_id,
                        entry_node=entry_node,
                        chain_id=chain_id,
                        incoming_path=incoming_path,
                        virtual_now=virtual_now,
                        securities=tuple(m.security for m in members),
                        order_event=None,
                        watchlist_event=facts,
                        derived_watchlist_diffs=derived_watchlist_diffs,
                    )
                    self._drain_order_events(virtual_now, derived_watchlist_diffs)

    def _dispatch_event_entry_if_allowed(
        self,
        *,
        event_id: str,
        event_type: Literal["order_event", "watchlist_event"],
        target_wf_id: str,
        entry_node: Node,
        chain_id: str,
        incoming_path: tuple[str, ...],
        virtual_now: datetime,
        securities: tuple[Security, ...],
        order_event: OrderEventFacts | None,
        watchlist_event: WatchlistEventFacts | None,
        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]],
    ) -> None:
        dedup_key = (target_wf_id, entry_node.node_id, event_id)
        if dedup_key in self._seen_entry_events:
            return
        self._seen_entry_events.add(dedup_key)

        hop = f"{target_wf_id}:{entry_node.node_id}"
        full_path = (*incoming_path, hop)
        if hop in incoming_path:
            self._loop_blocked_events.append(
                EntryEvent(
                    event_id=event_id,
                    workflow_id=target_wf_id,
                    entry_id=entry_node.node_id,
                    event_type=event_type,
                    status="loop_blocked",
                    chain_id=chain_id,
                    event_time=virtual_now,
                    created_at=virtual_now,
                    chain_path=full_path,
                    updated_at=virtual_now,
                    reason=f"派生链防循环阻断：禁止重复进入入口 {hop}（路径：{' -> '.join(full_path)}）",
                    securities=securities,
                    watchlist_event=watchlist_event,
                    order_event=order_event,
                )
            )
            return
        if len(full_path) > self._max_chain_depth:
            self._loop_blocked_events.append(
                EntryEvent(
                    event_id=event_id,
                    workflow_id=target_wf_id,
                    entry_id=entry_node.node_id,
                    event_type=event_type,
                    status="loop_blocked",
                    chain_id=chain_id,
                    event_time=virtual_now,
                    created_at=virtual_now,
                    chain_path=full_path,
                    updated_at=virtual_now,
                    reason=f"派生链深度达到上限 {self._max_chain_depth}（路径：{' -> '.join(full_path)}）",
                    securities=securities,
                    watchlist_event=watchlist_event,
                    order_event=order_event,
                )
            )
            return

        self._execute_trigger_round(
            workflow_id=target_wf_id,
            entry_id=entry_node.node_id,
            trigger_kind=event_type,
            virtual_now=virtual_now,
            derived_watchlist_diffs=derived_watchlist_diffs,
            chain_id=chain_id,
            chain_path=full_path,
            event_id=event_id,
            order_event=order_event,
            watchlist_event=watchlist_event,
        )

    def _plan_and_submit_batch(self, batch: Batch) -> tuple[Plan, ...]:
        plans = self._planner._plan(batch)
        return plans

    def _execute_trigger_round(
        self,
        *,
        workflow_id: str,
        entry_id: str,
        trigger_kind: ReplayTriggerKind,
        virtual_now: datetime,
        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]],
        chain_id: str | None,
        chain_path: tuple[str, ...],
        event_id: str | None = None,
        order_event: OrderEventFacts | None = None,
        watchlist_event: WatchlistEventFacts | None = None,
    ) -> RecordedRoundTrace:
        wf_spec = self._workflows_by_id[workflow_id]
        entry_cfg, steps = self.prepared.entry_steps[(workflow_id, entry_id)]
        entry_node = next(n for n in wf_spec.graph.nodes if n.node_id == entry_id)
        entry_name = _node_display_name(entry_node)

        run_id = f"btrun-{identity()}"
        resolved_chain_id = chain_id if chain_id is not None else f"run:{run_id}"
        deadline = deadline_after(virtual_now, entry_cfg.run_seconds)
        trading_date = virtual_now.astimezone(BEIJING).date()

        cache = RoundCache()
        rows: dict[tuple[str, str], tuple[Member, ...]] = {}
        states: dict[str, NodeResult] = {}
        port_deliveries: dict[tuple[str, str], PortDelivery] = {}
        rank_backed: dict[tuple[str, str], bool] = {}
        source_snapshots: dict[str, frozenset[Security]] = {}
        trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation] = {}
        trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]] = {}
        round_watchlist_diffs: list[WatchlistDiff] = []
        round_cancels: list[ReplayCancelRecord] = []
        used_snapshots: dict[str, FormulaSnapshot] = {}

        for step in steps:
            result_id = f"btres-{identity()}"
            snap_ids: list[str] = []
            for u in uses(step.node.config):
                snap = self._formulas_view.snapshot_for_use(u)
                used_snapshots[dump(u)] = snap
                snap_ids.append(snap.snapshot_id)
            ports = tuple(
                PortResult(result_id, run_id, step.node.node_id, ps.port.port_id, "waiting", 0, 0, 0, None)
                for ps in step.output_ports
            )
            states[step.node.node_id] = NodeResult(
                result_id=result_id,
                run_id=run_id,
                node_id=step.node.node_id,
                status="waiting",
                total=0,
                deadline=deadline,
                inputs=(),
                snapshot_ids=tuple(dict.fromkeys(snap_ids)),
                problem=None,
                ports=ports,
                deadline_reason="本轮最长运行期限",
            )

        svc = cast("WorkflowCommands", self._service_view)

        for step in steps:
            nid = step.node.node_id
            state = states[nid]
            blocked_prob = self._upstream_blocked_reason(step, states)
            if blocked_prob is not None:
                ports = tuple(
                    replace(p, status="blocked", total=0, skipped_total=0, input_total=0, hit_ratio=None)
                    for p in state.ports
                )
                states[nid] = replace(state, status="blocked", problem=blocked_prob, ports=ports)
                if isinstance(step.node.config, RouteNode) and has_stateful_rules(step.node.config):
                    self._interrupt_sandbox_route(
                        workflow_id, nid, step.node.config, steps, used_snapshots, virtual_now
                    )
                continue

            in_total = _input_total(step, rows)
            if not step.node.enabled:
                ports = tuple(
                    replace(p, status="disabled", total=0, skipped_total=0, input_total=in_total, hit_ratio=None)
                    for p in state.ports
                )
                states[nid] = replace(state, status="disabled", input_total=in_total, ports=ports)
                continue

            evidence = Evidence(deadline=deadline, deadline_reason="本轮最长运行期限")
            for inp in step.inputs:
                up = states[inp.source_node_id]
                evidence.tighten(up.deadline, up.deadline_reason or "上游截止")

            try:
                node_res, deliveries = self._execute_step(
                    svc=svc,
                    workflow_id=workflow_id,
                    entry_id=entry_id,
                    run_id=run_id,
                    chain_id=resolved_chain_id,
                    chain_path=chain_path,
                    entry_cfg=entry_cfg,
                    all_steps=steps,
                    step=step,
                    state=state,
                    rows=rows,
                    cache=cache,
                    evidence=evidence,
                    input_total=in_total,
                    virtual_now=virtual_now,
                    trading_date=trading_date,
                    snapshots=used_snapshots,
                    rank_backed=rank_backed,
                    source_snapshots=source_snapshots,
                    trade_pricing=trade_pricing,
                    trade_sizing=trade_sizing,
                    round_watchlist_diffs=round_watchlist_diffs,
                    derived_watchlist_diffs=derived_watchlist_diffs,
                    round_cancels=round_cancels,
                    order_event=order_event,
                    watchlist_event=watchlist_event,
                )
            except Rejected as exc:
                err_status: ResultStatus = (
                    "timed_out"
                    if exc.problem.code == "timeout"
                    else "expired"
                    if exc.problem.code == "expired"
                    else "read_failed"
                    if exc.problem.code == "read_failed"
                    else "not_computable"
                    if exc.problem.code in ("missing_input", "history_short", "warmup_short")
                    else "failed"
                )
                prob = replace(exc.problem, node_id=nid)
                ports = tuple(
                    replace(p, status=err_status, total=0, skipped_total=0, input_total=in_total, hit_ratio=None)
                    for p in state.ports
                )
                states[nid] = replace(
                    state,
                    status=err_status,
                    total=0,
                    skipped_total=0,
                    input_total=in_total,
                    deadline=evidence.deadline,
                    deadline_reason=evidence.deadline_reason,
                    inputs=tuple(evidence.stamps.values()),
                    problem=prob,
                    ports=ports,
                )
                if isinstance(step.node.config, RouteNode) and has_stateful_rules(step.node.config):
                    self._interrupt_sandbox_route(
                        workflow_id, nid, step.node.config, steps, used_snapshots, virtual_now
                    )
                continue

            states[nid] = node_res
            if deliveries is not None:
                for delivery in deliveries:
                    rows[nid, delivery.port_id] = delivery.delivered + delivery.skipped
                    port_deliveries[nid, delivery.port_id] = delivery
                    rank_backed[nid, delivery.port_id] = isinstance(step.node.config, SortNode) or (
                        isinstance(step.node.config, (RouteNode, ComputeNode, TakeNode))
                        and bool(step.inputs)
                        and rank_backed.get((step.inputs[0].source_node_id, step.inputs[0].source_port_id), True)
                    )
            elif (
                isinstance(step.node.config, RouteNode)
                and has_stateful_rules(step.node.config)
                and node_res.status not in ("succeeded", "partial")
            ):
                self._interrupt_sandbox_route(workflow_id, nid, step.node.config, steps, used_snapshots, virtual_now)

        plans, skips, trace_skips, submitted_orders = self._handoff_round_trades(
            workflow_id=workflow_id,
            run_id=run_id,
            graph=wf_spec.graph,
            entry_cfg=entry_cfg,
            steps=steps,
            states=states,
            rows=rows,
            trade_pricing=trade_pricing,
            trade_sizing=trade_sizing,
            virtual_now=virtual_now,
        )

        ordered_results = tuple(states[s.node.node_id] for s in steps)
        any_failed = any(nr.status in ("failed", "read_failed", "timed_out", "expired") for nr in ordered_results)
        any_partial = any(nr.status in ("partial", "blocked", "not_computable", "waiting") for nr in ordered_results)
        all_failed = bool(ordered_results) and all(
            nr.status in ("failed", "read_failed", "timed_out", "expired", "blocked", "not_computable", "waiting")
            for nr in ordered_results
        )
        run_status: ReplayRunStatus = (
            "failed" if all_failed else ("partial" if (any_failed or any_partial) else "succeeded")
        )
        first_problem = next((nr.problem for nr in ordered_results if nr.problem is not None), None)

        run_obj = Run(
            run_id=run_id,
            workflow_id=workflow_id,
            revision_id=wf_spec.revision_id,
            entry_id=entry_id,
            node_ids=tuple(s.node.node_id for s in steps),
            run_seconds=entry_cfg.run_seconds,
            result_seconds=entry_cfg.result_seconds,
            plan_seconds=entry_cfg.plan_seconds,
            trigger_id=f"{trigger_kind}:{virtual_now.isoformat()}",
            started_at=virtual_now,
            deadline=deadline,
            ended_at=virtual_now,
            status=run_status,
            scheduled_at=virtual_now if trigger_kind in ("daily", "interval", "manual") else None,
            event_id=event_id,
            event_time=virtual_now if event_id is not None else None,
            chain_id=resolved_chain_id,
            chain_path=chain_path,
        )

        wl_change_count = sum(1 for d in round_watchlist_diffs if d.joined or d.removed)
        has_trade_action = bool(plans or trace_skips or submitted_orders or round_cancels)
        seq = len(self._rounds) + 1
        round_summary = ReplayRoundSummary(
            run_id=run_id,
            sequence=seq,
            workflow_id=workflow_id,
            revision_id=wf_spec.revision_id,
            trading_date=trading_date,
            virtual_time=virtual_now,
            entry_id=entry_id,
            entry_name=entry_name,
            trigger_kind=trigger_kind,
            status=run_status,
            plan_count=len(plans),
            submitted_order_count=len(submitted_orders),
            skip_count=len(trace_skips),
            cancel_request_count=len(round_cancels),
            watchlist_change_count=wl_change_count,
            has_trade_action=has_trade_action,
            problem=first_problem,
        )
        unique_snaps = tuple({snap.snapshot_id: snap for snap in used_snapshots.values()}.values())
        retained_deliveries = port_deliveries if (has_trade_action or self._retain_all_node_traces) else {}
        trace_record = RecordedRoundTrace(
            summary=round_summary,
            run=run_obj,
            workflow_id=workflow_id,
            revision_id=wf_spec.revision_id,
            graph=wf_spec.graph,
            formula_snapshots=unique_snaps,
            node_results=ordered_results,
            port_deliveries=retained_deliveries,
            plans=plans,
            skips=skips,
            trace_skips=trace_skips,
            order_ids=tuple(o.order_id for o in submitted_orders),
            cancels=tuple(round_cancels),
            watchlist_diffs=tuple(round_watchlist_diffs),
        )
        self._rounds.append(trace_record)
        self._rounds_by_id[run_id] = trace_record
        self._rounds_by_day.setdefault(trading_date, []).append(round_summary)
        return trace_record

    @staticmethod
    def _upstream_blocked_reason(step: Step, states: Mapping[str, NodeResult]) -> Problem | None:
        for inp in step.inputs:
            up = states[inp.source_node_id]
            port_status = next((p.status for p in up.ports if p.port_id == inp.source_port_id), up.status)
            if port_status not in ("succeeded", "partial"):
                return Problem(
                    "blocked",
                    f"上游节点 {inp.source_node_id} 未产出有效结果（{port_status}）",
                    node_id=step.node.node_id,
                )
        return None

    def _get_route_history(
        self,
        workflow_id: str,
        node_id: str,
        port_id: str,
        fingerprint: str,
        trading_day: date,
    ) -> dict[tuple[str, Security], ConditionHistoryRecord]:
        key = (workflow_id, node_id, port_id, fingerprint, trading_day)
        return self._condition_history.setdefault(key, {})

    def _interrupt_sandbox_route(
        self,
        workflow_id: str,
        node_id: str,
        config: RouteNode,
        steps: tuple[Step, ...],
        snapshots: Mapping[str, FormulaSnapshot],
        observed_at: datetime,
    ) -> None:
        trading_day = observed_at.astimezone(BEIJING).date()
        for rule in config.rules:
            if not rule_is_stateful(rule):
                continue
            fp = condition_fingerprint(config, rule, snapshots, steps=steps, node_id=node_id)
            hist_map = self._get_route_history(workflow_id, node_id, rule.port_id, fp, trading_day)
            for k, prev in list(hist_map.items()):
                hist_map[k] = replace(
                    prev,
                    streak_count=0,
                    streak_started_at=None,
                    last_status="interrupted",
                    last_observed_at=observed_at,
                )

    def _execute_step(
        self,
        *,
        svc: WorkflowCommands,
        workflow_id: str,
        entry_id: str,
        run_id: str,
        chain_id: str,
        chain_path: tuple[str, ...],
        entry_cfg: TriggerNode,
        all_steps: tuple[Step, ...],
        step: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        evidence: Evidence,
        input_total: int,
        virtual_now: datetime,
        trading_date: date,
        snapshots: dict[str, FormulaSnapshot],
        rank_backed: Mapping[tuple[str, str], bool],
        source_snapshots: dict[str, frozenset[Security]],
        trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation],
        trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]],
        round_watchlist_diffs: list[WatchlistDiff],
        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]],
        round_cancels: list[ReplayCancelRecord],
        order_event: OrderEventFacts | None,
        watchlist_event: WatchlistEventFacts | None,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...] | None]:
        c = step.node.config

        def check_deadline() -> None:
            if self.clock.now() >= evidence.deadline:
                raise Rejected(Problem("expired", f"已超过{evidence.deadline_reason}"))

        if isinstance(c, TriggerNode):
            return self._run_event_trigger_step(
                step=step,
                state=state,
                evidence=evidence,
                virtual_now=virtual_now,
                trading_date=trading_date,
                result_seconds=entry_cfg.result_seconds,
                order_event=order_event,
                watchlist_event=watchlist_event,
            )

        if isinstance(c, RouteNode):
            return self._run_route_step(
                svc=svc,
                workflow_id=workflow_id,
                entry_cfg=entry_cfg,
                all_steps=all_steps,
                step=step,
                state=state,
                rows=rows,
                cache=cache,
                evidence=evidence,
                input_total=input_total,
                virtual_now=virtual_now,
                snapshots=snapshots,
                rank_backed=rank_backed,
                check_deadline=check_deadline,
            )

        if isinstance(c, ComputeNode):
            inp = step.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            comp = calculate_compute_detailed(
                svc,
                step.node.node_id,
                step.node.name,
                c,
                members,
                snapshots,
                cache,
                evidence,
                entry_cfg.result_seconds,
                check_deadline,
                rank_data_backed=rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            skipped = tuple(m for m in comp.members if m.problem is not None)
            result = tuple(m for m in comp.members if m.problem is None)
            status: ResultStatus = (
                "not_computable" if (skipped and not result) else ("partial" if skipped else "succeeded")
            )
            prob = skipped[0].problem if status == "not_computable" else None
            port_id = step.output_ports[0].port.port_id if step.output_ports else ""
            deliveries = (PortDelivery(port_id, result, skipped),)
            return (
                self._build_node_result(
                    state, status, deliveries, evidence, input_total, problem=prob, set_stats=comp.set_stats
                ),
                deliveries if status in ("succeeded", "partial") else None,
            )

        if isinstance(c, SortNode):
            inp = step.inputs[0]
            members = rows[inp.source_node_id, inp.source_port_id]
            sorted_res = calculate_sort(
                svc,
                step.node.node_id,
                c,
                members,
                snapshots,
                cache,
                evidence,
                entry_cfg.result_seconds,
                check_deadline,
                rank_data_backed=rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            skipped = tuple(m for m in sorted_res.members if m.problem is not None)
            result = tuple(m for m in sorted_res.members if m.problem is None)
            if sorted_res.all_incomputable:
                status = "not_computable"
                prob = (
                    skipped[0].problem
                    if skipped
                    else Problem("missing_input", "排序全员不可计算", node_id=step.node.node_id)
                )
            else:
                status = "partial" if skipped else "succeeded"
                prob = None
            port_id = step.output_ports[0].port.port_id if step.output_ports else ""
            deliveries = (PortDelivery(port_id, result, skipped),)
            return (
                self._build_node_result(
                    state, status, deliveries, evidence, input_total, problem=prob, set_stats=sorted_res.set_stats
                ),
                deliveries if status in ("succeeded", "partial") else None,
            )

        if isinstance(c, WatchlistWriteNode):
            return self._run_watchlist_write_step(
                workflow_id=workflow_id,
                entry_id=entry_id,
                run_id=run_id,
                chain_id=chain_id,
                chain_path=chain_path,
                step=step,
                state=state,
                rows=rows,
                evidence=evidence,
                input_total=input_total,
                virtual_now=virtual_now,
                trading_date=trading_date,
                round_watchlist_diffs=round_watchlist_diffs,
                derived_watchlist_diffs=derived_watchlist_diffs,
            )

        if isinstance(c, CancelNode):
            return self._run_cancel_step(
                workflow_id=workflow_id,
                run_id=run_id,
                chain_path=chain_path,
                step=step,
                state=state,
                rows=rows,
                evidence=evidence,
                input_total=input_total,
                virtual_now=virtual_now,
                trading_date=trading_date,
                round_cancels=round_cancels,
            )

        fetched = self._run_basic_step(
            svc=svc,
            workflow_id=workflow_id,
            entry_cfg=entry_cfg,
            step=step,
            rows=rows,
            cache=cache,
            evidence=evidence,
            virtual_now=virtual_now,
            trading_date=trading_date,
            snapshots=snapshots,
            rank_backed=rank_backed,
            source_snapshots=source_snapshots,
            trade_sizing=trade_sizing,
            check_deadline=check_deadline,
        )
        if isinstance(fetched, SourceResult):
            prob = fetched.problem or Problem(
                "timeout",
                f"来源 {fetched.plugin_id}/{fetched.strategy_id} 在当前虚拟时刻尚未发布就绪",
                node_id=step.node.node_id,
            )
            ports = tuple(
                replace(p, status="waiting", total=0, skipped_total=0, input_total=input_total, hit_ratio=None)
                for p in state.ports
            )
            return (
                replace(
                    state,
                    status="waiting",
                    total=0,
                    skipped_total=0,
                    input_total=input_total,
                    deadline=evidence.deadline,
                    deadline_reason=evidence.deadline_reason,
                    inputs=tuple(evidence.stamps.values()),
                    problem=prob,
                    ports=ports,
                ),
                None,
            )

        if isinstance(c, TradeNode):
            inherit_units = c.unit_scope == "inherit"
            missing_units = (
                tuple(
                    replace(
                        m,
                        problem=Problem(
                            "missing_input",
                            "该证券无交易单元归属，无法沿用输入归属生成交易意图",
                            node_id=step.node.node_id,
                            subject=m.subject,
                        ),
                    )
                    for m in fetched
                    if m.problem is None
                    and not m.trade_restricted
                    and not m.unit_ids
                    and not m.holdings
                    and not isinstance(m.subject, PositionKey)
                )
                if inherit_units
                else ()
            )
            result = tuple(
                m
                for m in fetched
                if m.problem is None
                and not m.trade_restricted
                and (not inherit_units or bool(m.unit_ids) or bool(m.holdings) or isinstance(m.subject, PositionKey))
            )
            restricted = tuple(
                replace(
                    m,
                    problem=Problem(
                        "blocked",
                        "成员来自不可计算出口且未经有效替代判断，不得生成交易意图",
                        node_id=step.node.node_id,
                        subject=m.subject,
                    ),
                )
                for m in fetched
                if m.problem is None and m.trade_restricted
            )
            skipped = tuple(m for m in fetched if m.problem is not None) + restricted + missing_units
            if result and c.rule.pricing.mode in ("field", "formula"):
                evaluated = calculate_trade_pricing(
                    svc,
                    step.node.node_id,
                    c,
                    result,
                    snapshots,
                    cache,
                    evidence,
                    entry_cfg.result_seconds,
                    check_deadline,
                    rank_data_backed=(
                        rank_backed.get((step.inputs[0].source_node_id, step.inputs[0].source_port_id), False)
                        if step.inputs
                        else False
                    ),
                )
                for pos, ev in evaluated.items():
                    trade_pricing[step.node.node_id, pos] = ev
        else:
            skipped = tuple(m for m in fetched if m.problem is not None)
            result = tuple(m for m in fetched if m.problem is None)

        if skipped and not result and not isinstance(c, (SetNode, TakeNode)):
            status = "not_computable"
            prob = skipped[0].problem
        else:
            status = "partial" if skipped else "succeeded"
            prob = None
        port_id = step.output_ports[0].port.port_id if step.output_ports else ""
        deliveries = (PortDelivery(port_id, result, skipped),)
        return (
            self._build_node_result(state, status, deliveries, evidence, input_total, problem=prob),
            deliveries if status in ("succeeded", "partial") else None,
        )

    def _run_event_trigger_step(
        self,
        *,
        step: Step,
        state: NodeResult,
        evidence: Evidence,
        virtual_now: datetime,
        trading_date: date,
        result_seconds: int,
        order_event: OrderEventFacts | None,
        watchlist_event: WatchlistEventFacts | None,
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        members: list[Member] = []
        if watchlist_event is not None:
            evidence.add(
                Stamp(
                    identity(),
                    watchlist_event.event_time,
                    None,
                    trading_date,
                    f"watchlist_event:{watchlist_event.watchlist_id}",
                )
            )
            for wm in watchlist_event.members:
                computed = tuple(
                    ComputedValue(
                        source_node_id=sf.source_node_id or "",
                        source_node_name=sf.source_node_name or watchlist_event.watchlist_name,
                        name=sf.name,
                        value=sf.value,
                        unit=sf.unit,
                        computed_at=sf.computed_at or wm.entered_at,
                        problem=sf.problem,
                    )
                    for sf in wm.snapshot_fields
                )
                members.append(
                    Member(
                        wm.security,
                        wm.source_ids,
                        {},
                        (),
                        wm.entry_score,
                        wm.entry_rank,
                        None,
                        None,
                        computed_fields=computed,
                        watchlist_snapshot=wm,
                    ).with_name(wm.security.name or self.pit_market.cached_name(wm.security))
                )
        elif order_event is not None:
            evidence.add(
                Stamp(identity(), order_event.event_time, None, trading_date, f"order_event:{order_event.order_id}")
            )
            with self._uow.read() as tx:
                positions = self._ledger.positions(tx, (order_event.unit_id,), as_of=trading_date)
            evidence.add(Stamp(identity(), virtual_now, None, trading_date, "ledger.positions"), result_seconds)
            held = next(
                (
                    p
                    for p in positions
                    if p.position.security.market == order_event.security.market
                    and p.position.security.code == order_event.security.code
                ),
                None,
            )
            holdings: tuple[MemberHolding, ...] = ()
            shares = 0
            if held is not None and held.shares > 0:
                holdings = (MemberHolding(order_event.unit_id, held.shares, held.sellable_shares, held.cost_price),)
                shares = held.shares
            members.append(
                Member(
                    order_event.security,
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    shares,
                    holdings=holdings,
                    unit_ids=(order_event.unit_id,),
                    order_event=order_event,
                ).with_name(order_event.security.name or self.pit_market.cached_name(order_event.security))
            )
        else:
            raise Rejected(Problem("invalid", "事件入口缺少事件载荷", node_id=step.node.node_id))

        ordered = tuple(members)
        deliveries = (PortDelivery("out", ordered), PortDelivery("start", ()))
        return (
            self._build_node_result(state, "succeeded", deliveries, evidence, 0, total_override=len(ordered)),
            deliveries,
        )

    def _run_route_step(
        self,
        *,
        svc: WorkflowCommands,
        workflow_id: str,
        entry_cfg: TriggerNode,
        all_steps: tuple[Step, ...],
        step: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        evidence: Evidence,
        input_total: int,
        virtual_now: datetime,
        snapshots: dict[str, FormulaSnapshot],
        rank_backed: Mapping[tuple[str, str], bool],
        check_deadline: Callable[[], None],
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        cfg = step.node.config
        assert isinstance(cfg, RouteNode)
        inp = step.inputs[0]
        members = rows[inp.source_node_id, inp.source_port_id]
        routed = calculate_route(
            svc,
            step.node.node_id,
            cfg,
            members,
            snapshots,
            cache,
            evidence,
            entry_cfg.result_seconds,
            check_deadline,
            rank_data_backed=rank_backed.get((inp.source_node_id, inp.source_port_id), True),
        )
        if routed.gating is not None and has_stateful_rules(cfg):
            trading_day = virtual_now.astimezone(BEIJING).date()
            fingerprints = {
                rule.port_id: condition_fingerprint(cfg, rule, snapshots, steps=all_steps, node_id=step.node.node_id)
                for rule in cfg.rules
                if rule_is_stateful(rule)
            }
            existing_by_port = {
                port_id: self._get_route_history(workflow_id, step.node.node_id, port_id, fp, trading_day)
                for port_id, fp in fingerprints.items()
            }
            gated = apply_route_gating(
                workflow_id=workflow_id,
                node_id=step.node.node_id,
                config=cfg,
                gating=routed.gating,
                fingerprints=fingerprints,
                existing_by_port=existing_by_port,
                observed_at=virtual_now,
                trading_date=trading_day,
                collapse=_collapse_by_security,
            )
            for h in gated.history_updates:
                hist_map = self._get_route_history(workflow_id, h.node_id, h.port_id, h.fingerprint, h.trading_date)
                hist_map[(h.unit_id, h.security)] = h
            incomputable_delivered = tuple(replace(m, trade_restricted=True) for m in gated.incomputable)
            deliveries = tuple(
                PortDelivery(
                    ROUTE_INCOMPUTABLE_PORT_ID,
                    delivered=incomputable_delivered,
                    skipped=gated.upstream_skipped,
                )
                if ps.port.port_id == ROUTE_INCOMPUTABLE_PORT_ID
                else PortDelivery(
                    ps.port.port_id,
                    delivered=gated.by_port.get(ps.port.port_id, ()),
                    skipped=gated.skipped_by_port.get(ps.port.port_id, ()),
                )
                for ps in step.output_ports
            )
            routed_total = len({member.subject for items in gated.by_port.values() for member in items})
            status: ResultStatus = "partial" if gated.skipped else "succeeded"
            return (
                self._build_node_result(
                    state,
                    status,
                    deliveries,
                    evidence,
                    input_total,
                    total_override=routed_total,
                    skipped_override=len(gated.skipped),
                    set_stats=routed.set_stats,
                ),
                deliveries,
            )

        incomputable_delivered = tuple(replace(m, trade_restricted=True) for m in routed.incomputable)
        deliveries = tuple(
            PortDelivery(
                ROUTE_INCOMPUTABLE_PORT_ID,
                delivered=incomputable_delivered,
                skipped=routed.upstream_skipped,
            )
            if ps.port.port_id == ROUTE_INCOMPUTABLE_PORT_ID
            else PortDelivery(
                ps.port.port_id,
                delivered=routed.by_port.get(ps.port.port_id, ()),
                skipped=routed.skipped_by_port[ps.port.port_id],
            )
            for ps in step.output_ports
        )
        status = "partial" if routed.skipped else "succeeded"
        routed_total = len({member.subject for items in routed.by_port.values() for member in items})
        return (
            self._build_node_result(
                state,
                status,
                deliveries,
                evidence,
                input_total,
                total_override=routed_total,
                skipped_override=len(routed.skipped),
                set_stats=routed.set_stats,
            ),
            deliveries,
        )

    def _run_watchlist_write_step(
        self,
        *,
        workflow_id: str,
        entry_id: str,
        run_id: str,
        chain_id: str,
        chain_path: tuple[str, ...],
        step: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        evidence: Evidence,
        input_total: int,
        virtual_now: datetime,
        trading_date: date,
        round_watchlist_diffs: list[WatchlistDiff],
        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]],
    ) -> tuple[NodeResult, tuple[PortDelivery, ...] | None]:
        cfg = step.node.config
        assert isinstance(cfg, WatchlistWriteNode)
        inp = step.inputs[0]
        upstream = rows[inp.source_node_id, inp.source_port_id]
        definite = tuple(m for m in upstream if m.problem is None)
        unknown = tuple(m for m in upstream if m.problem is not None)

        if cfg.operation == "replace" and unknown:
            prob = Problem(
                "insufficient_evidence",
                f"存在 {len(unknown)} 只归属未知股票，本次覆盖失败并保留原股票池",
                node_id=step.node.node_id,
            )
            deliveries = (PortDelivery("", (), unknown),)
            return (
                self._build_node_result(
                    state, "failed", deliveries, evidence, input_total, problem=prob, skipped_override=len(unknown)
                ),
                None,
            )

        capture_set = frozenset(name.strip() for name in cfg.capture_fields if name.strip())
        entries: list[WatchlistWriteEntry] = []
        for m in definite:
            by_name: dict[str, WatchlistSnapshotField] = {}
            for cv in m.computed_fields:
                if capture_set and cv.name not in capture_set:
                    continue
                by_name[cv.name] = WatchlistSnapshotField(
                    name=cv.name,
                    value=cv.value,
                    unit=cv.unit,
                    computed_at=cv.computed_at,
                    problem=cv.problem,
                    source_node_id=cv.source_node_id,
                    source_node_name=cv.source_node_name,
                )
            snap_fields = (
                tuple(by_name[name] for name in cfg.capture_fields if name in by_name)
                if capture_set
                else tuple(by_name.values())
            )
            entries.append(
                WatchlistWriteEntry(
                    security=m.security,
                    source_ids=m.source_ids,
                    entry_rank=m.rank,
                    entry_score=m.score,
                    snapshot_fields=snap_fields,
                )
            )
        skipped_members = tuple(
            WatchlistSkippedMember(
                security=m.security,
                problem=m.problem or Problem("missing_input", "归属未知", node_id=step.node.node_id, subject=m.subject),
            )
            for m in unknown
        )

        diff = self._watchlists.write(
            cfg.watchlist_id,
            cfg.operation,
            entries,
            update_existing=cfg.update_existing,
            skipped=skipped_members,
            at=virtual_now,
            deadline=evidence.deadline,
        )
        round_watchlist_diffs.append(diff)
        if diff.joined or diff.removed:
            derived_watchlist_diffs.append(
                (
                    diff,
                    WatchlistWriteOrigin(
                        workflow_id=workflow_id,
                        entry_id=entry_id,
                        node_id=step.node.node_id,
                        run_id=run_id,
                        chain_id=chain_id,
                        chain_path=chain_path,
                    ),
                )
            )

        evidence.add(Stamp(identity(), virtual_now, None, trading_date, f"bt_watchlist_write:{cfg.watchlist_id}"))
        status: ResultStatus = "partial" if unknown else "succeeded"
        deliveries = (PortDelivery("", definite, unknown),)
        built = self._build_node_result(
            state,
            status,
            deliveries,
            evidence,
            input_total,
            total_override=len(definite),
            skipped_override=len(unknown),
        )
        return replace(built, watchlist_diff=diff), deliveries

    def _run_cancel_step(
        self,
        *,
        workflow_id: str,
        run_id: str,
        chain_path: tuple[str, ...],
        step: Step,
        state: NodeResult,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        evidence: Evidence,
        input_total: int,
        virtual_now: datetime,
        trading_date: date,
        round_cancels: list[ReplayCancelRecord],
    ) -> tuple[NodeResult, tuple[PortDelivery, ...]]:
        cfg = step.node.config
        assert isinstance(cfg, CancelNode)
        inp = step.inputs[0]
        incoming = rows[inp.source_node_id, inp.source_port_id]
        inherit_units = cfg.unit_scope == "inherit"

        valid_members: list[Member] = []
        skipped: list[Member] = []
        for m in incoming:
            if m.problem is not None:
                skipped.append(m)
            elif m.trade_restricted:
                skipped.append(
                    replace(
                        m,
                        problem=Problem(
                            "blocked",
                            "成员来自不可计算出口且未经有效替代判断，不得执行撤单",
                            node_id=step.node.node_id,
                            subject=m.subject,
                        ),
                    )
                )
            elif inherit_units and not (
                m.unit_ids or m.holdings or m.open_orders or isinstance(m.subject, PositionKey)
            ):
                skipped.append(
                    replace(
                        m,
                        problem=Problem(
                            "missing_input",
                            "该证券无交易单元归属，无法沿用输入归属执行撤单",
                            node_id=step.node.node_id,
                            subject=m.subject,
                        ),
                    )
                )
            else:
                valid_members.append(m)

        if not valid_members:
            status: ResultStatus = "not_computable" if skipped else "succeeded"
            deliveries = (PortDelivery("", (), tuple(skipped)),)
            return (
                self._build_node_result(
                    state,
                    status,
                    deliveries,
                    evidence,
                    input_total,
                    problem=skipped[0].problem if skipped else None,
                    skipped_override=len(skipped),
                ),
                deliveries,
            )

        member_target_units: dict[tuple[str, str], tuple[str, ...]] = {}
        all_unit_ids: list[str] = []
        for m in valid_members:
            if inherit_units:
                uids = (
                    m.unit_ids
                    or tuple(dict.fromkeys([*(o.unit_id for o in m.open_orders), *(h.unit_id for h in m.holdings)]))
                    or ((m.subject.unit_id,) if isinstance(m.subject, PositionKey) else ())
                )
            else:
                uids = cfg.unit_ids
            member_target_units[(m.security.market, m.security.code)] = uids
            for uid in uids:
                if uid not in all_unit_ids:
                    all_unit_ids.append(uid)

        open_orders = self.list_open_order_snapshots(
            unit_ids=tuple(all_unit_ids),
            workflow_id=workflow_id if cfg.scope == "current_workflow" else None,
            side=cfg.side,
        )
        actions_by_sec: dict[tuple[str, str], list[MemberCancelAction]] = defaultdict(list)
        for snap in open_orders:
            sec_key = (snap.security.market, snap.security.code)
            target_uids = member_target_units.get(sec_key)
            if not target_uids or snap.unit_id not in target_uids:
                continue
            rem_before = snap.remaining_shares
            wait_s = max(0.0, (virtual_now - snap.submitted_at).total_seconds())
            _, outcome, reason = self.request_order_cancel(
                snap.order_id,
                incoming_path=chain_path,
                defer_in_no_cancel_window=True,
            )
            actions_by_sec[sec_key].append(
                MemberCancelAction(
                    order_id=snap.order_id,
                    plan_id=snap.plan_id,
                    workflow_id=snap.workflow_id,
                    source_node_id=snap.source_node_id,
                    unit_id=snap.unit_id,
                    environment="simulated",
                    side=snap.side,
                    order_price=snap.order_price,
                    order_shares=snap.order_shares,
                    filled_shares=snap.filled_shares,
                    remaining_shares=rem_before,
                    wait_seconds=wait_s,
                    outcome=outcome,
                    reason=reason,
                )
            )
            replay_outcome = (
                "deferred_after_auction"
                if outcome == "requested"
                else (
                    "confirmed"
                    if outcome == "confirmed"
                    else ("already_requested" if outcome == "already_requested" else "rejected")
                )
            )
            cancel_rec = ReplayCancelRecord(
                cancel_id=f"btcancel-{identity()}",
                run_id=run_id,
                workflow_id=workflow_id,
                node_id=step.node.node_id,
                order_id=snap.order_id,
                unit_id=snap.unit_id,
                security=snap.security,
                side=snap.side,
                requested_at=virtual_now,
                outcome=replay_outcome,
                cancelled_shares=rem_before if outcome == "confirmed" else 0,
                reason=reason,
            )
            round_cancels.append(cancel_rec)
            self._cancels.append(cancel_rec)

        delivered = tuple(
            replace(m, cancel_actions=tuple(actions_by_sec.get((m.security.market, m.security.code), ())))
            for m in valid_members
        )
        evidence.add(Stamp(identity(), virtual_now, None, trading_date, f"bt_cancel:{cfg.scope}"))
        status = "partial" if skipped else "succeeded"
        deliveries = (PortDelivery("", delivered, tuple(skipped)),)
        return (
            self._build_node_result(
                state,
                status,
                deliveries,
                evidence,
                input_total,
                total_override=len(delivered),
                skipped_override=len(skipped),
            ),
            deliveries,
        )

    def _run_basic_step(
        self,
        *,
        svc: WorkflowCommands,
        workflow_id: str,
        entry_cfg: TriggerNode,
        step: Step,
        rows: dict[tuple[str, str], tuple[Member, ...]],
        cache: RoundCache,
        evidence: Evidence,
        virtual_now: datetime,
        trading_date: date,
        snapshots: dict[str, FormulaSnapshot],
        rank_backed: Mapping[tuple[str, str], bool],
        source_snapshots: dict[str, frozenset[Security]],
        trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]],
        check_deadline: Callable[[], None],
    ) -> tuple[Member, ...] | SourceResult:
        c = step.node.config
        if isinstance(c, SecuritiesNode):
            evidence.add(Stamp(identity(), virtual_now, None, trading_date, "workflow.securities"))
            return tuple(
                Member(sec, (), {}, (), None, None, None, None).with_name(sec.name or self.pit_market.cached_name(sec))
                for sec in sorted(c.securities, key=order_key)
            )
        if isinstance(c, WatchlistNode):
            _, members = self._watchlists.read_members(c.watchlist_id)
            evidence.add(Stamp(identity(), virtual_now, None, trading_date, f"watchlist:{c.watchlist_id}"))
            return tuple(
                Member(
                    wm.security,
                    wm.source_ids,
                    {},
                    (),
                    None,
                    None,
                    None,
                    None,
                    watchlist_snapshot=wm,
                ).with_name(wm.security.name or self.pit_market.cached_name(wm.security))
                for wm in members
            )
        if isinstance(c, SourceNode):
            data = self.pit_sources.candidates(c.plugin_id, c.strategy_id, trading_date, evidence.deadline)
            if data.status == "pending":
                return data
            assert data.snapshot_id is not None
            evidence.add(Stamp(data.snapshot_id, data.received_at, None, trading_date, data.plugin_id))
            source_ref = f"{data.plugin_id}/{c.strategy_id}"
            unique_members = tuple(sorted(set(data.members), key=order_key))
            source_snapshots[source_ref] = frozenset(unique_members)
            return tuple(
                Member(sec, (source_ref,), {}, (), None, None, None, None, strategy_hit_count=1).with_name(
                    sec.name or self.pit_market.cached_name(sec)
                )
                for sec in unique_members
            )
        if isinstance(c, OpenOrdersNode):
            orders = self.list_open_order_snapshots(
                unit_ids=c.unit_ids,
                workflow_id=workflow_id if c.scope == "current_workflow" else None,
                side=c.side,
            )
            evidence.add(
                Stamp(identity(), virtual_now, None, trading_date, "execution.open_orders"), entry_cfg.result_seconds
            )
            by_sec_orders: dict[Security, list[MemberOpenOrder]] = {}
            order_names: dict[Security, str | None] = {}
            for o in orders:
                sec = Security(o.security.market, o.security.code)
                by_sec_orders.setdefault(sec, []).append(
                    MemberOpenOrder(
                        order_id=o.order_id,
                        plan_id=o.plan_id,
                        workflow_id=o.workflow_id,
                        source_node_id=o.source_node_id,
                        unit_id=o.unit_id,
                        environment=o.environment,
                        side=o.side,
                        order_price=o.order_price,
                        order_shares=o.order_shares,
                        filled_shares=o.filled_shares,
                        remaining_shares=o.remaining_shares,
                        status=o.status,
                        submitted_at=o.submitted_at,
                        wait_seconds=max(0.0, (virtual_now - o.submitted_at).total_seconds()),
                    )
                )
                if sec not in order_names or (not order_names[sec] and o.security.name):
                    order_names[sec] = o.security.name
            return tuple(
                Member(
                    replace(sec, name=order_names.get(sec)),
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    None,
                    unit_ids=tuple(sorted({item.unit_id for item in sec_orders})),
                    open_orders=tuple(sec_orders),
                ).with_name(order_names.get(sec) or self.pit_market.cached_name(sec))
                for sec, sec_orders in sorted(by_sec_orders.items(), key=lambda pair: order_key(pair[0]))
            )
        if isinstance(c, PositionsNode):
            with self._uow.read() as tx:
                positions = self._ledger.positions(tx, c.unit_ids, as_of=trading_date)
            evidence.add(
                Stamp(identity(), virtual_now, None, trading_date, "ledger.positions"), entry_cfg.result_seconds
            )
            by_sec: dict[Security, list[MemberHolding]] = {}
            names: dict[Security, str | None] = {}
            for p in sorted(positions, key=lambda item: order_key(item.position)):
                sec = Security(p.position.security.market, p.position.security.code)
                by_sec.setdefault(sec, []).append(
                    MemberHolding(p.position.unit_id, p.shares, p.sellable_shares, p.cost_price)
                )
                if sec not in names or (not names[sec] and p.position.security.name):
                    names[sec] = p.position.security.name
            return tuple(
                Member(
                    replace(sec, name=names.get(sec)),
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    sum(h.shares for h in holdings),
                    holdings=tuple(holdings),
                    unit_ids=tuple(h.unit_id for h in holdings),
                ).with_name(names.get(sec) or self.pit_market.cached_name(sec))
                for sec, holdings in sorted(by_sec.items(), key=lambda pair: order_key(pair[0]))
            )
        if isinstance(c, SetNode):
            return combine(
                c,
                tuple((inp.target_port_id, rows[inp.source_node_id, inp.source_port_id]) for inp in step.inputs),
                source_snapshots=source_snapshots,
                required_sources=step.source_strategies,
            )
        inp = step.inputs[0]
        members = rows[inp.source_node_id, inp.source_port_id]
        if isinstance(c, TakeNode):
            valid = tuple(m for m in members if m.problem is None)
            return valid[: c.count] + tuple(m for m in members if m.problem is not None)
        if isinstance(c, TradeNode):
            trade_sizing[step.node.node_id] = evaluate_trade_sizing(
                svc,
                step.node.node_id,
                c,
                members,
                snapshots,
                cache,
                evidence,
                entry_cfg.result_seconds,
                check_deadline,
                rank_data_backed=rank_backed.get((inp.source_node_id, inp.source_port_id), True),
            )
            return members
        return members

    @staticmethod
    def _build_node_result(
        state: NodeResult,
        status: ResultStatus,
        deliveries: tuple[PortDelivery, ...],
        evidence: Evidence,
        input_total: int,
        *,
        problem: Problem | None = None,
        total_override: int | None = None,
        skipped_override: int | None = None,
        set_stats: tuple = (),
    ) -> NodeResult:
        by_port = {d.port_id: d for d in deliveries}
        ports = tuple(
            PortResult(
                result_id=p.result_id,
                run_id=p.run_id,
                node_id=p.node_id,
                port_id=p.port_id,
                status=status,
                total=len(by_port[p.port_id].delivered) if p.port_id in by_port else 0,
                skipped_total=len(by_port[p.port_id].skipped) if p.port_id in by_port else 0,
                input_total=input_total,
                hit_ratio=(
                    len(by_port[p.port_id].delivered) / input_total
                    if input_total > 0 and p.port_id in by_port and status in ("succeeded", "partial")
                    else None
                ),
            )
            for p in state.ports
        )
        total = total_override if total_override is not None else sum(len(d.delivered) for d in deliveries)
        skipped_total = skipped_override if skipped_override is not None else sum(len(d.skipped) for d in deliveries)
        return replace(
            state,
            status=status,
            total=total,
            skipped_total=skipped_total,
            input_total=input_total,
            deadline=evidence.deadline,
            deadline_reason=evidence.deadline_reason,
            inputs=tuple(evidence.stamps.values()),
            problem=problem,
            ports=ports,
            set_stats=set_stats,
        )

    def _handoff_round_trades(
        self,
        *,
        workflow_id: str,
        run_id: str,
        graph: Graph,
        entry_cfg: TriggerNode,
        steps: tuple[Step, ...],
        states: dict[str, NodeResult],
        rows: Mapping[tuple[str, str], tuple[Member, ...]],
        trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation],
        trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]],
        virtual_now: datetime,
    ) -> tuple[
        tuple[Plan, ...],
        tuple[tuple[Intent, PlanningSkip], ...],
        tuple[TracePlanningSkip, ...],
        tuple[Order, ...],
    ]:
        intents: list[Intent] = []
        for step in steps:
            n = step.node
            cfg = n.config
            st = states[n.node_id]
            if not isinstance(cfg, TradeNode) or st.status not in ("succeeded", "partial"):
                continue
            valid_members = tuple(
                m for m in rows.get((n.node_id, ""), ()) if m.problem is None and not m.trade_restricted
            )
            unit_secs: dict[str, set[Security]] = {}
            for m in valid_members:
                for uid in trade_member_units(cfg, m):
                    unit_secs.setdefault(uid, set()).add(m.security)
            batch_sizes = Counter({uid: len(secs) for uid, secs in unit_secs.items()})
            evaluated = trade_sizing.get(n.node_id, {})
            for seq, m in enumerate(valid_members, 1):
                intents.extend(
                    replace(intent, environment="simulated")
                    for intent in _trade_intents(
                        n,
                        st,
                        seq,
                        m,
                        pricing_by_pos=trade_pricing,
                        evaluated=evaluated,
                        batch_sizes=batch_sizes,
                    )
                )

        if not intents:
            return (), (), (), ()

        batch_id = f"btbatch-{identity()}"
        batch = Batch(
            batch_id=batch_id,
            workflow_id=workflow_id,
            run_id=run_id,
            intents=tuple(intents),
            plan_seconds=entry_cfg.plan_seconds,
        )
        raw_plans = self._plan_and_submit_batch(batch)
        saved_batch = self._planning_store.batches.get(batch_id, batch)
        intents_by_id = {i.intent_id: i for i in saved_batch.intents}
        nodes_by_id = {n.node_id: n for n in graph.nodes}

        skips: list[tuple[Intent, PlanningSkip]] = []
        trace_skips: list[TracePlanningSkip] = []
        for dec in self._planning_store.decisions_by_batch.get(batch_id, ()):
            if dec.reason == PLANNED_REASON:
                continue
            intent = intents_by_id.get(dec.intent_id)
            if intent is None:
                continue
            pskip = PlanningSkip(
                intent_id=dec.intent_id,
                reason=dec.reason,
                blocking_plan_id=dec.blocking_plan_id,
                blocking_order_id=dec.blocking_order_id,
                conflicting_intent_ids=dec.conflicting_intent_ids,
                conflicting_node_ids=dec.conflicting_node_ids,
            )
            skips.append((intent, pskip))
            node_obj = nodes_by_id.get(intent.node_id)
            trace_skips.append(
                TracePlanningSkip(
                    intent_id=dec.intent_id,
                    node_id=intent.node_id,
                    node_name=_node_display_name(node_obj) if node_obj is not None else intent.node_id,
                    action=intent.action,
                    reason=dec.reason,
                    blocking_plan_id=dec.blocking_plan_id,
                    blocking_order_id=dec.blocking_order_id,
                    conflicting_intent_ids=dec.conflicting_intent_ids,
                    conflicting_node_ids=dec.conflicting_node_ids,
                )
            )

        submitted_plans: list[Plan] = []
        submitted_orders: list[Order] = []
        trading_date = virtual_now.astimezone(BEIJING).date()

        for plan in raw_plans:
            if plan.status not in ("pending", "authorized"):
                submitted_plans.append(plan)
                continue
            order_id = f"btord-{identity()}"
            try:
                with self._uow.write() as tx:
                    self._ledger.reserve(tx, order_id, plan, account=None)
                    sub_plan = replace(plan, status="submitted", reason=None)
                    self._planning_store.save_plan(tx, sub_plan)
                    order = Order(
                        order_id=order_id,
                        plan_id=sub_plan.plan_id,
                        external_order_id=order_id,
                        send_state="terminal_received",
                        acceptance="accepted",
                        termination="open",
                        cancel_state="none",
                        filled_shares=0,
                        filled_amount=Decimal(0),
                        calculated_fee=Decimal(0),
                        reconciliation="tracking",
                        environment="simulated",
                        effective_at=virtual_now,
                        remaining_shares=sub_plan.shares,
                        waiting_reason=initial_waiting_reason(virtual_now),
                        actions=OrderActions(can_cancel=True),
                    )
                    self._planning_store.save_order(tx, order)
            except Rejected as exc:
                invalid_plan = replace(plan, status="invalid", reason=exc.problem.message)
                with self._uow.write() as tx:
                    self._planning_store.save_plan(tx, invalid_plan)
                submitted_plans.append(invalid_plan)
                continue

            submitted_plans.append(sub_plan)
            submitted_orders.append(order)
            self._day_orders_submitted[(trading_date, sub_plan.position.unit_id)] += 1

        return tuple(submitted_plans), tuple(skips), tuple(trace_skips), tuple(submitted_orders)

    def _resolve_close_valuation_price(self, unit_id: str, security: Security, trading_date: date) -> Decimal:
        return self._valuation.resolve_eod_valuation_price(self, unit_id, security, trading_date)

    def _record_day_eod_snapshots(self, trading_date: date) -> None:
        with self._uow.read() as tx:
            unit_views = {u.unit_id: u for u in self._ledger.units(tx, ())}
            all_positions = self._ledger.positions(tx, (), as_of=trading_date)

        positions_by_unit: dict[str, list[Position]] = defaultdict(list)
        for pos in all_positions:
            positions_by_unit[pos.position.unit_id].append(pos)

        total_init = sum((cfg.initial_capital for cfg in self.prepared.units), Decimal(0))
        port_cash = Decimal(0)
        port_reserved = Decimal(0)
        port_mv = Decimal(0)
        port_holdings = 0
        port_orders = 0
        port_fills = 0
        port_turnover = Decimal(0)
        port_fees = Decimal(0)

        for cfg in self.prepared.units:
            uid = cfg.unit_id
            u_view = unit_views[uid]
            u_positions = positions_by_unit.get(uid, ())
            u_state = self._ledger.state(uid)
            mv = Decimal(0)
            pending_pos_entries: list[tuple[Position, Security, Decimal, Decimal, Decimal, Decimal, date, int]] = []
            for pos in u_positions:
                sec = pos.position.security
                px = self._resolve_close_valuation_price(uid, sec, trading_date)
                pos_mv = (px * Decimal(pos.shares)).quantize(_CENT, rounding=ROUND_HALF_UP)
                mv += pos_mv
                sec_lots = sorted(
                    (
                        (idx, lot)
                        for idx, lot in enumerate(u_state.lots)
                        if lot.remaining_shares > 0
                        and lot.position.security.market == sec.market
                        and lot.position.security.code == sec.code
                    ),
                    key=lambda pair: (pair[1].trading_date, pair[0]),
                )
                earliest_buy = sec_lots[0][1].trading_date if sec_lots else trading_date
                named = next(
                    (lot.position.security.name for _, lot in reversed(sec_lots) if lot.position.security.name), None
                )
                display_sec = Security(sec.market, sec.code, named or sec.name or self.pit_market.cached_name(sec))
                total_cost = sum((lot.remaining_amount + lot.remaining_fee for _, lot in sec_lots), Decimal(0))
                unrealized = (pos_mv - total_cost.quantize(_CENT, rounding=ROUND_HALF_UP)).quantize(
                    _CENT, rounding=ROUND_HALF_UP
                )
                ret_pct = (
                    ((px / pos.cost_price - Decimal(1)) * Decimal(100)).quantize(_PCT_QUANT, rounding=ROUND_HALF_UP)
                    if pos.cost_price > Decimal(0)
                    else Decimal(0)
                )
                held_cnt = self.pit_market.held_days(earliest_buy, trading_date)
                pending_pos_entries.append((pos, display_sec, px, pos_mv, unrealized, ret_pct, earliest_buy, held_cnt))

            equity = (u_view.cash + mv).quantize(_CENT, rounding=ROUND_HALF_UP)
            for pos, display_sec, px, pos_mv, unrealized, ret_pct, earliest_buy, held_cnt in pending_pos_entries:
                weight_pct = (
                    ((pos_mv / equity) * Decimal(100)).quantize(_PCT_QUANT, rounding=ROUND_HALF_UP)
                    if equity > Decimal(0)
                    else Decimal(0)
                )
                self._daily_positions.append(
                    BacktestDailyPosition(
                        trading_date=trading_date,
                        unit_id=uid,
                        unit_name=cfg.name,
                        security=display_sec,
                        shares=pos.shares,
                        sellable_shares=pos.sellable_shares,
                        cost_price=pos.cost_price.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
                        valuation_price=px,
                        market_value=pos_mv,
                        unrealized_pnl=unrealized,
                        return_pct=ret_pct,
                        weight_pct=weight_pct,
                        earliest_buy_date=earliest_buy,
                        held_days=held_cnt,
                    )
                )
            nav = (
                (equity / cfg.initial_capital).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP)
                if cfg.initial_capital > 0
                else Decimal("1.000000")
            )
            prev_snaps = self._unit_daily_snapshots[uid]
            prev_equity = prev_snaps[-1].total_equity if prev_snaps else cfg.initial_capital
            daily_pnl = (equity - prev_equity).quantize(_CENT, rounding=ROUND_HALF_UP)
            daily_ret = (
                ((equity / prev_equity - Decimal(1)) * Decimal(100)).quantize(_PCT_QUANT, rounding=ROUND_HALF_UP)
                if prev_equity > 0
                else Decimal(0)
            )
            day_ord = self._day_orders_submitted[(trading_date, uid)]
            day_fill = self._day_fills_count[(trading_date, uid)]
            day_turn = self._day_turnover[(trading_date, uid)].quantize(_CENT, rounding=ROUND_HALF_UP)
            day_fee = self._day_fees[(trading_date, uid)].quantize(_CENT, rounding=ROUND_HALF_UP)

            self._unit_daily_snapshots[uid].append(
                BacktestDailySnapshot(
                    trading_date=trading_date,
                    cash=u_view.cash.quantize(_CENT, rounding=ROUND_HALF_UP),
                    reserved_cash=u_view.reserved_cash.quantize(_CENT, rounding=ROUND_HALF_UP),
                    market_value=mv,
                    total_equity=equity,
                    nav=nav,
                    daily_pnl=daily_pnl,
                    daily_return_pct=daily_ret,
                    holding_count=len(u_positions),
                    order_count=day_ord,
                    fill_count=day_fill,
                    turnover_amount=day_turn,
                    fee_amount=day_fee,
                )
            )
            port_cash += u_view.cash
            port_reserved += u_view.reserved_cash
            port_mv += mv
            port_holdings += len(u_positions)
            port_orders += day_ord
            port_fills += day_fill
            port_turnover += day_turn
            port_fees += day_fee

        port_equity = (port_cash + port_mv).quantize(_CENT, rounding=ROUND_HALF_UP)
        port_nav = (
            (port_equity / total_init).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP)
            if total_init > 0
            else Decimal("1.000000")
        )
        prev_port_eq = (
            self._portfolio_daily_snapshots[-1].total_equity if self._portfolio_daily_snapshots else total_init
        )
        port_pnl = (port_equity - prev_port_eq).quantize(_CENT, rounding=ROUND_HALF_UP)
        port_ret = (
            ((port_equity / prev_port_eq - Decimal(1)) * Decimal(100)).quantize(_PCT_QUANT, rounding=ROUND_HALF_UP)
            if prev_port_eq > 0
            else Decimal(0)
        )
        self._portfolio_daily_snapshots.append(
            BacktestDailySnapshot(
                trading_date=trading_date,
                cash=port_cash.quantize(_CENT, rounding=ROUND_HALF_UP),
                reserved_cash=port_reserved.quantize(_CENT, rounding=ROUND_HALF_UP),
                market_value=port_mv.quantize(_CENT, rounding=ROUND_HALF_UP),
                total_equity=port_equity,
                nav=port_nav,
                daily_pnl=port_pnl,
                daily_return_pct=port_ret,
                holding_count=port_holdings,
                order_count=port_orders,
                fill_count=port_fills,
                turnover_amount=port_turnover.quantize(_CENT, rounding=ROUND_HALF_UP),
                fee_amount=port_fees.quantize(_CENT, rounding=ROUND_HALF_UP),
            )
        )

    def build_assumptions_summary(self) -> BacktestAssumptionsSummary:
        """
        构造本次回测运行完成后的假设开关触发计数、亚分钟触发合并与远期分时包络披露汇总。
        """
        snap = self.usage.snapshot()
        used: list[ApproximationKey] = []
        if snap.book_pricing:
            used.append("book_pricing")
        if snap.static_facts:
            used.append("static_facts")
        if snap.non_pit_sources:
            used.append("non_pit_sources")
        _, _, unsettled_warnings = self._valuation.inspect_terminal_holdings(self)
        degradations = tuple(
            FineDegradationRecord(
                security=entry.security,
                trading_date=day,
                order_count=len(entry.order_ids),
                reason=entry.reason or "历史分笔成交明细缺失",
            )
            for (_sec_key, day), entry in sorted(
                self._fine_downgrades.items(),
                key=lambda item: (item[0][1], item[0][0][0], item[0][0][1]),
            )
            if entry.order_ids
        )
        degraded_order_total = sum(item.order_count for item in degradations)
        return BacktestAssumptionsSummary(
            approximations=self.prepared.approximations,
            used_approximations=tuple(used),
            book_pricing_count=snap.book_pricing_count,
            static_facts_count=snap.static_facts_count,
            non_pit_sources_count=snap.non_pit_sources_count,
            coalesced_triggers=self.prepared.schedule_plan.coalesced_triggers,
            tick_series_days=snap.tick_series_days,
            fine_degraded_order_count=degraded_order_total,
            fine_degradations=degradations,
            unsettled_holdings=unsettled_warnings,
        )

    def build_unit_summaries(self) -> tuple[BacktestUnitSummary, ...]:
        """
        构造全部回测单元的期末资产、净值、收益率、交易计数、剩余持仓与逐日资产序列汇总。
        """
        last_day = self.prepared.trading_days[-1]
        with self._uow.read() as tx:
            positions = self._ledger.positions(tx, (), as_of=last_day)
        by_unit_pos: dict[str, list[Position]] = defaultdict(list)
        for p in positions:
            by_unit_pos[p.position.unit_id].append(p)

        all_orders = self.list_all_orders()
        orders_by_unit: Counter[str] = Counter()
        cancelled_by_unit: Counter[str] = Counter()
        for o in all_orders:
            plan = self._planning_store.plans[o.plan_id]
            uid = plan.position.unit_id
            orders_by_unit[uid] += 1
            if o.termination == "remainder_cancelled":
                cancelled_by_unit[uid] += 1

        fills_by_unit: Counter[str] = Counter()
        fees_by_unit: defaultdict[str, Decimal] = defaultdict(lambda: Decimal(0))
        for rec in self._fill_records:
            uid = rec.position.unit_id
            fills_by_unit[uid] += 1
            fees_by_unit[uid] += rec.fee

        dividends_count_by_unit: Counter[str] = Counter()
        cash_div_by_unit: defaultdict[str, Decimal] = defaultdict(lambda: Decimal(0))
        for div in self._dividends:
            dividends_count_by_unit[div.unit_id] += 1
            cash_div_by_unit[div.unit_id] += div.cash_payout

        holdings_by_unit, warnings_by_unit, _ = self._valuation.inspect_terminal_holdings(self)

        summaries: list[BacktestUnitSummary] = []
        for cfg in self.prepared.units:
            uid = cfg.unit_id
            daily = tuple(self._unit_daily_snapshots[uid])
            if daily:
                last_snap = daily[-1]
                end_cash = last_snap.cash
                end_res = last_snap.reserved_cash
                end_mv = last_snap.market_value
                end_eq = last_snap.total_equity
                end_nav = last_snap.nav
            else:
                end_cash = cfg.initial_capital
                end_res = Decimal(0)
                end_mv = Decimal(0)
                end_eq = cfg.initial_capital
                end_nav = Decimal("1.000000")
            ret_pct = (
                ((end_eq / cfg.initial_capital - Decimal(1)) * Decimal(100)).quantize(
                    _PCT_QUANT, rounding=ROUND_HALF_UP
                )
                if cfg.initial_capital > 0
                else Decimal(0)
            )
            summaries.append(
                BacktestUnitSummary(
                    config=cfg,
                    ending_cash=end_cash,
                    reserved_cash=end_res,
                    ending_market_value=end_mv,
                    ending_equity=end_eq,
                    ending_nav=end_nav,
                    total_return_pct=ret_pct,
                    order_count=orders_by_unit[uid],
                    fill_count=fills_by_unit[uid],
                    cancelled_order_count=cancelled_by_unit[uid],
                    total_fee=fees_by_unit[uid].quantize(_CENT, rounding=ROUND_HALF_UP),
                    dividend_count=dividends_count_by_unit[uid],
                    total_cash_dividend=cash_div_by_unit[uid].quantize(_CENT, rounding=ROUND_HALF_UP),
                    positions=tuple(by_unit_pos.get(uid, ())),
                    holdings=holdings_by_unit.get(uid, ()),
                    unsettled_holdings=warnings_by_unit.get(uid, ()),
                    daily_snapshots=daily,
                )
            )
        return tuple(summaries)

    def build_day_timelines(self) -> tuple[ReplayDayTimeline, ...]:
        """
        构造按历史交易日分组的组合净值与当日触发轮次时间轴。
        """
        port_by_day = {s.trading_date: s for s in self._portfolio_daily_snapshots}
        total_init = sum((cfg.initial_capital for cfg in self.prepared.units), Decimal(0))
        timelines: list[ReplayDayTimeline] = []
        for day in self.prepared.trading_days:
            day_rounds = tuple(self._rounds_by_day.get(day, ()))
            snap = port_by_day.get(day)
            end_eq = snap.total_equity if snap is not None else total_init
            end_nav = snap.nav if snap is not None else Decimal("1.000000")
            ord_cnt = snap.order_count if snap is not None else 0
            fill_cnt = snap.fill_count if snap is not None else 0
            timelines.append(
                ReplayDayTimeline(
                    trading_date=day,
                    ending_equity=end_eq,
                    ending_nav=end_nav,
                    round_count=len(day_rounds),
                    trade_action_round_count=sum(1 for r in day_rounds if r.has_trade_action),
                    order_count=ord_cnt,
                    fill_count=fill_cnt,
                    rounds=day_rounds,
                )
            )
        return tuple(timelines)

    @property
    def portfolio_daily_snapshots(self) -> tuple[BacktestDailySnapshot, ...]:
        """
        返回组合汇总逐交易日收盘资产与净值快照序列。
        """
        return tuple(self._portfolio_daily_snapshots)

    def round_orders(self, trace: RecordedRoundTrace) -> tuple[Order, ...]:
        """
        返回指定轮次自动提交产生的全部原单的最新状态列表。
        """
        return tuple(self._planning_store.orders[oid] for oid in trace.order_ids if oid in self._planning_store.orders)

    def round_fills(self, trace: RecordedRoundTrace) -> tuple[BookedFill, ...]:
        """
        返回指定轮次关联原单已入账的全部成交明细。
        """
        fills: list[BookedFill] = []
        for oid in trace.order_ids:
            fills.extend(self._booked_fills_by_order.get(oid, ()))
        return tuple(fills)

    def port_result(self, run_id: str, node_id: str, port_id: str) -> PortResult:
        """
        查询指定回测轮次单个输出端口的执行结果摘要。
        """
        trace = self._require_round(run_id)
        for nr in trace.node_results:
            if nr.node_id == node_id:
                for pr in nr.ports:
                    if pr.port_id == port_id:
                        return pr
        raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))

    def port_members(
        self,
        run_id: str,
        node_id: str,
        port_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
        skipped: bool = False,
        fetched_at: datetime,
    ) -> Page[Member]:
        """
        分页查询指定回测轮次单个输出端口交付或跳过的成员列表。
        """
        trace = self._require_round(run_id)
        node_res = next((nr for nr in trace.node_results if nr.node_id == node_id), None)
        if node_res is None:
            raise Rejected(Problem("not_found", "未找到指定节点结果", node_id=node_id, port_id=port_id))

        port_exists = any(p.port_id == port_id for p in node_res.ports)
        if port_exists:
            target_port = port_id
        elif not node_res.ports and port_id in ("", "out"):
            target_port = ""
        else:
            raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))

        delivery = trace.port_deliveries.get((node_id, target_port))
        items = (delivery.skipped if skipped else delivery.delivered) if delivery is not None else ()
        return Page(items[offset : offset + limit], len(items), fetched_at)

    def trace_run_stock(self, run_id: str, query: str) -> RunStockTrace:
        """
        按证券代码或简称在指定回测轮次中检索匹配证券的完整跨分支流向轨迹与各回测单元交易证据。
        """
        normalized = query.strip()
        if not normalized:
            raise Rejected(Problem("invalid", "请输入证券代码或简称进行追溯", field="query"))
        needle = normalized.lower()

        def matches_security(sec: Security) -> bool:
            if needle in sec.code.lower():
                return True
            if needle in f"{sec.market}.{sec.code}".lower() or needle in f"{sec.market}{sec.code}".lower():
                return True
            return bool(sec.name and needle in sec.name.lower())

        trace = self._require_round(run_id)
        nodes_by_id = {n.node_id: n for n in trace.graph.nodes}
        results_by_node = {r.node_id: r for r in trace.node_results}

        securities_by_key: dict[tuple[str, str], Security] = {}

        def register_sec(sec: Security) -> tuple[str, str]:
            key = (sec.market, sec.code)
            existing = securities_by_key.get(key)
            if existing is None or (not existing.name and sec.name):
                securities_by_key[key] = sec
            return key

        entries_by_key: dict[tuple[str, str], list[_MemberRowEntry]] = defaultdict(list)
        for nr in trace.node_results:
            port_ids = tuple(p.port_id for p in nr.ports) if nr.ports else ("",)
            for pid in port_ids:
                delivery = trace.port_deliveries.get((nr.node_id, pid))
                if delivery is None:
                    continue
                for m in delivery.delivered:
                    k = register_sec(m.security)
                    entries_by_key[k].append(_MemberRowEntry(nr.node_id, nr.result_id, pid, "delivered", m))
                for m in delivery.skipped:
                    k = register_sec(m.security)
                    entries_by_key[k].append(_MemberRowEntry(nr.node_id, nr.result_id, pid, "skipped", m))

        plans_by_key: dict[tuple[str, str], list[Plan]] = defaultdict(list)
        orders_by_key: dict[tuple[str, str], list[tuple[str, Order]]] = defaultdict(list)
        fills_by_key: dict[tuple[str, str], list[tuple[str, BookedFill]]] = defaultdict(list)
        skips_by_key: dict[tuple[str, str], list[tuple[str, TracePlanningSkip]]] = defaultdict(list)

        for plan in trace.plans:
            k = register_sec(plan.position.security)
            plans_by_key[k].append(plan)
            ord_obj = self._planning_store.find_order_by_plan(cast(ReadTx, self._uow._tx), plan.plan_id)
            if ord_obj is not None:
                orders_by_key[k].append((plan.position.unit_id, ord_obj))
                for bf in self._booked_fills_by_order.get(ord_obj.order_id, ()):
                    fills_by_key[k].append((plan.position.unit_id, bf))

        for (intent, _), tskip in zip(trace.skips, trace.trace_skips, strict=True):
            k = register_sec(intent.position.security)
            skips_by_key[k].append((intent.position.unit_id, tskip))

        node_counts: list[TraceNodeSummary] = []
        for nid in trace.run.node_ids:
            res = results_by_node.get(nid)
            node = nodes_by_id.get(nid)
            if res is None or node is None:
                continue
            node_counts.append(
                TraceNodeSummary(
                    node_id=nid,
                    node_name=_node_display_name(node),
                    node_kind=node.config.kind,
                    result_id=res.result_id,
                    status=res.status,
                    input_total=res.input_total,
                    total=res.total,
                    skipped_total=res.skipped_total,
                    ports=res.ports,
                    set_stats=res.set_stats,
                    inputs=res.inputs,
                    snapshot_ids=res.snapshot_ids,
                    problem=res.problem,
                    submission_problem=res.submission_problem,
                )
            )

        matched_keys = [k for k, sec in sorted(securities_by_key.items()) if matches_security(sec)]
        matches: list[StockTraceMatch] = []
        for key in matched_keys:
            sec = securities_by_key[key]
            sec_entries = entries_by_key.get(key, ())
            visited_nodes, edge_ids, hops, _ = self._build_member_path(trace, results_by_node, sec_entries)

            u_plans: dict[str, list[Plan]] = defaultdict(list)
            u_skips: dict[str, list[TracePlanningSkip]] = defaultdict(list)
            u_orders: dict[str, list[Order]] = defaultdict(list)
            u_fills: dict[str, list[BookedFill]] = defaultdict(list)
            seen_uids: list[str] = []

            for p in plans_by_key.get(key, ()):
                if p.position.unit_id not in seen_uids:
                    seen_uids.append(p.position.unit_id)
                u_plans[p.position.unit_id].append(p)
            for uid, tskip in skips_by_key.get(key, ()):
                if uid not in seen_uids:
                    seen_uids.append(uid)
                u_skips[uid].append(tskip)
            for uid, ord_obj in orders_by_key.get(key, ()):
                if uid not in seen_uids:
                    seen_uids.append(uid)
                u_orders[uid].append(ord_obj)
            for uid, bf in fills_by_key.get(key, ()):
                if uid not in seen_uids:
                    seen_uids.append(uid)
                u_fills[uid].append(bf)

            unit_traces = tuple(
                UnitTradeTrace(
                    unit_id=uid,
                    environment="simulated",
                    plans=tuple(u_plans[uid]),
                    skips=tuple(u_skips[uid]),
                    orders=tuple(u_orders[uid]),
                    fills=tuple(u_fills[uid]),
                )
                for uid in seen_uids
            )
            matches.append(
                StockTraceMatch(
                    security=sec,
                    visited_node_ids=visited_nodes,
                    traversed_edge_ids=edge_ids,
                    hops=hops,
                    units=unit_traces,
                    protected=bool(unit_traces),
                    has_member_details=bool(sec_entries),
                )
            )

        entry_node = nodes_by_id.get(trace.run.entry_id)
        entry_name = _node_display_name(entry_node) if entry_node is not None else trace.run.entry_id
        return RunStockTrace(
            run_id=trace.run.run_id,
            workflow_id=trace.workflow_id,
            revision_id=trace.revision_id,
            entry_id=trace.run.entry_id,
            entry_name=entry_name,
            run_status=trace.run.status,
            started_at=trace.run.started_at,
            ended_at=trace.run.ended_at,
            query=normalized,
            detail_state="available" if matches else "empty",
            details_pruned=False,
            details_pruned_at=None,
            node_counts=tuple(node_counts),
            formula_snapshots=trace.formula_snapshots,
            matches=tuple(matches),
        )

    def member_trace(self, run_id: str, subject: Subject) -> MemberTrace:
        """
        反查指定证券或持仓主体在回测单轮中的实际流转节点、连线及逐节点判断快照。
        """
        trace = self._require_round(run_id)
        results_by_node = {r.node_id: r for r in trace.node_results}
        target_sec = subject.security if isinstance(subject, PositionKey) else subject
        target_uid = subject.unit_id if isinstance(subject, PositionKey) else None

        entries: list[_MemberRowEntry] = []
        for nr in trace.node_results:
            port_ids = tuple(p.port_id for p in nr.ports) if nr.ports else ("",)
            for pid in port_ids:
                delivery = trace.port_deliveries.get((nr.node_id, pid))
                if delivery is None:
                    continue
                for kind_name, group in (("delivered", delivery.delivered), ("skipped", delivery.skipped)):
                    for m in group:
                        if m.security.market != target_sec.market or m.security.code != target_sec.code:
                            continue
                        if (
                            target_uid is not None
                            and isinstance(m.subject, PositionKey)
                            and m.subject.unit_id != target_uid
                        ):
                            continue
                        entries.append(
                            _MemberRowEntry(
                                nr.node_id,
                                nr.result_id,
                                pid,
                                kind_name,
                                m,
                            )
                        )

        visited_nodes, edge_ids, hops, persisted_subject = self._build_member_path(trace, results_by_node, entries)
        return MemberTrace(
            run_id=run_id,
            revision_id=trace.revision_id,
            subject=persisted_subject or subject,
            node_ids=visited_nodes,
            edge_ids=edge_ids,
            hops=hops,
        )

    @staticmethod
    def _build_member_path(
        trace: RecordedRoundTrace,
        results_by_node: Mapping[str, NodeResult],
        entries: Sequence[_MemberRowEntry],
    ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[MemberTraceHop, ...], Subject | None]:
        nodes_by_id = {n.node_id: n for n in trace.graph.nodes}
        incoming_data: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for edge in trace.graph.edges:
            if edge.kind == "data":
                incoming_data[edge.target_node_id].append((edge.source_node_id, edge.source_port_id))

        entries_by_node: dict[str, list[_MemberRowEntry]] = defaultdict(list)
        for entry in entries:
            entries_by_node[entry.node_id].append(entry)

        delivered_ports: set[tuple[str, str]] = set()
        visited_nodes: list[str] = []
        visited_set: set[str] = set()
        hops: list[MemberTraceHop] = []
        persisted_subject: Subject | None = None
        origin_configs = (
            SourceNode,
            PositionsNode,
            OpenOrdersNode,
            SecuritiesNode,
            WatchlistNode,
            TriggerNode,
        )

        for nid in trace.run.node_ids:
            node = nodes_by_id.get(nid)
            res = results_by_node.get(nid)
            node_entries = entries_by_node.get(nid)
            if node is None or res is None or not node_entries:
                continue
            delivered_rows = [item for item in node_entries if item.kind == "delivered"]
            skipped_rows = [item for item in node_entries if item.kind == "skipped"]
            if delivered_rows:
                chosen_rows = delivered_rows
            elif skipped_rows and (
                isinstance(node.config, origin_configs)
                or any(src in delivered_ports for src in incoming_data.get(nid, ()))
            ):
                chosen_rows = [skipped_rows[0]]
            else:
                continue

            visited_nodes.append(nid)
            visited_set.add(nid)
            node_name = _node_display_name(node)
            for item in chosen_rows:
                member = item.member
                if persisted_subject is None and member.security.name:
                    persisted_subject = member.subject
                if item.kind == "delivered" and item.port_id:
                    delivered_ports.add((nid, item.port_id))
                hops.append(
                    MemberTraceHop(
                        node_id=nid,
                        node_kind=node.config.kind,
                        node_name=node_name,
                        result_id=item.result_id,
                        result_status=res.status,
                        port_id=item.port_id or None,
                        member_kind=item.kind,
                        matched_port_id=member.matched_port_id,
                        stop_reason=member.stop_reason,
                        evaluations=member.evaluations,
                        outputs=member.outputs,
                        snapshot_ids=res.snapshot_ids,
                        rank=member.rank,
                        score=member.score,
                        shares=member.shares,
                        strategy_hit_count=member.strategy_hit_count,
                        source_ids=member.source_ids,
                        holdings=member.holdings,
                        computed_fields=member.computed_fields,
                        unit_ids=member.unit_ids,
                        watchlist_snapshot=member.watchlist_snapshot,
                        order_event=member.order_event,
                        open_orders=member.open_orders,
                        cancel_actions=member.cancel_actions,
                        trade_restricted=member.trade_restricted,
                        problem=member.problem,
                    )
                )

        edge_ids = tuple(
            edge.edge_id
            for edge in trace.graph.edges
            if edge.kind == "data"
            and (edge.source_node_id, edge.source_port_id) in delivered_ports
            and edge.target_node_id in visited_set
        )
        return tuple(visited_nodes), edge_ids, tuple(hops), persisted_subject

    def _require_round(self, run_id: str) -> RecordedRoundTrace:
        trace = self._rounds_by_id.get(run_id)
        if trace is None:
            raise Rejected(Problem("not_found", f"未找到回放轮次 {run_id}"))
        return trace
