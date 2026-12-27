"""
回测隔离沙箱执行引擎：回测单元映射、自动许可与计划提交、股票池与条件历史隔离、同刻度因果调度及逐轮节点追溯。
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal, cast

from contracts.backtest import (
    ApproximationKey,
    BacktestAssumptionsSummary,
    BacktestDailyPosition,
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestHoldingSummary,
    BacktestOrderRecord,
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
    Page,
    PositionKey,
    Problem,
    Rejected,
    Security,
    Side,
    Subject,
    deadline_after,
    price_tick,
)
from contracts.execution import (
    Batch,
    BookedFill,
    Fill,
    FillRecord,
    OpenOrderSnapshot,
    Order,
    OrderActions,
    OrderFillNotification,
    OrderLifecycleNotification,
    OrderTerminalNotification,
    Plan,
)
from contracts.formulas import Formulas, FormulaSnapshot
from contracts.ledger import Ledger, Position
from contracts.runtime import ReadTx
from contracts.sources import EphemeralPublications
from contracts.trace import RunStockTrace
from contracts.watchlists import WatchlistDiff, WatchlistMember
from contracts.workflows import (
    CancelActionOutcome,
    ComputeNode,
    ConditionHistoryRecord,
    EntryEvent,
    Member,
    MemberTrace,
    MemberTraceHop,
    Node,
    NodeResult,
    OrderEventFacts,
    OrderEventKind,
    OrderEventSchedule,
    PortResult,
    ResultStatus,
    RouteNode,
    Run,
    SortNode,
    TakeNode,
    TriggerNode,
    WatchlistEventChange,
    WatchlistEventFacts,
    WatchlistEventSchedule,
)
from execution_rules.planning import Planner
from execution_rules.rules import fill_amount_in_yuan
from market.calendar import XshgCalendar
from market.historical_cache import HistoricalMarketCache
from market.point_in_time import (
    ApproximationUsageTracker,
    HistoricalApproximations,
    PointInTimeMarketData,
    PointInTimeSourceBackend,
    PointInTimeSources,
)
from scheduler.calculation import Evidence, RoundCache, TradePriceEvaluation
from scheduler.condition_history import has_stateful_rules
from scheduler.graph import uses
from scheduler.runner import PortDelivery, _input_total
from scheduler.store import dump, identity
from scheduler.watchlists import WatchlistWriteOrigin

from .clock import (
    CLOSE_AUCTION_TIME,
    OPEN_AUCTION_TIME,
    PRE_OPEN_SETTLEMENT_TIME,
    ScheduledTriggerDispatch,
    VirtualClock,
    next_intraday_checkpoint,
)
from .config import (
    _CENT,
    _DEFAULT_LIVE_UNIT_INITIAL_CAPITAL,
    _DEFAULT_MAX_CHAIN_DEPTH,
    _DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL,
    _NAV_QUANT,
    _PCT_QUANT,
    BacktestStoppedError,
    BacktestTickMatcher,
    LockedWorkflowSpec,
    PreparedBacktestConfig,
    WatchlistMeta,
    _is_no_cancel_window,
    _node_display_name,
    _order_status_label,
    prepare_backtest_config,
)
from .corporate_and_valuation import (
    BacktestValuationTracker,
    settle_pre_open_corporate_actions,
)
from .matching_standard import build_backtest_matcher
from .sandbox_state import (
    _FineDowngradeState,
    _LockedFormulasView,
    _NoopBacktestTerminal,
    _SandboxExecutionView,
    _SandboxLedger,
    _SandboxPlanningStore,
    _SandboxServiceView,
    _SandboxUnitOfWork,
    _SandboxWatchlistBook,
    _SandboxWorkflowGate,
)
from .step_executor import _SandboxStepExecutorMixin
from .trace import (
    RecordedRoundTrace,
    _MemberRowEntry,
    build_member_path,
    member_trace_from_round,
    port_members_from_round,
    port_result_from_round,
    trace_run_stock_from_round,
)

if TYPE_CHECKING:
    from scheduler.commands import WorkflowCommands

__all__ = [
    "_CENT",
    "_DEFAULT_LIVE_UNIT_INITIAL_CAPITAL",
    "_DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL",
    "BacktestSandbox",
    "BacktestStoppedError",
    "BacktestTickMatcher",
    "LockedWorkflowSpec",
    "PreparedBacktestConfig",
    "RecordedRoundTrace",
    "WatchlistMeta",
    "_MemberRowEntry",
    "_node_display_name",
    "prepare_backtest_config",
]


class BacktestSandbox(_SandboxStepExecutorMixin):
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
            discrete_backtest=True,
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

    def list_orders(self) -> tuple[Order, ...]:
        """
        按提交顺序返回沙箱内全部原单的最新状态。
        """
        return self.list_all_orders()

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
                virtual_now = datetime.combine(trading_date, next_t, BEIJING)
                if self.prepared.virtual_ceiling is not None and virtual_now > self.prepared.virtual_ceiling:
                    break
                current_t = next_t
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
        if self._should_stop is not None and self._should_stop():
            raise BacktestStoppedError
        self.clock.set(virtual_now)
        self.pit_market.set_as_of(virtual_now)

        self._process_market_and_inflight_orders(virtual_now)

        derived_watchlist_diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]] = deque()
        self._drain_order_events(virtual_now, derived_watchlist_diffs)

        for dispatch in scheduled_dispatches:
            if self._should_stop is not None and self._should_stop():
                raise BacktestStoppedError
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
        return self._planner._plan(batch)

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
            unknown_listing_count=snap.unknown_listing_count,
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
        return port_result_from_round(self._require_round(run_id), node_id, port_id)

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
        return port_members_from_round(
            self._require_round(run_id),
            node_id,
            port_id,
            offset=offset,
            limit=limit,
            skipped=skipped,
            fetched_at=fetched_at,
        )

    def trace_run_stock(self, run_id: str, query: str) -> RunStockTrace:
        """
        按证券代码或简称在指定回测轮次中检索匹配证券的完整跨分支流向轨迹与各回测单元交易证据。
        """
        trace = self._require_round(run_id)
        return trace_run_stock_from_round(
            trace,
            query,
            find_order_for_plan=lambda plan_id: self._planning_store.find_order_by_plan(
                cast(ReadTx, self._uow._tx), plan_id
            ),
            fills_for_order=lambda order_id: self._booked_fills_by_order.get(order_id, ()),
        )

    def member_trace(self, run_id: str, subject: Subject) -> MemberTrace:
        """
        反查指定证券或持仓主体在回测单轮中的实际流转节点、连线及逐节点判断快照。
        """
        return member_trace_from_round(self._require_round(run_id), run_id, subject)

    @staticmethod
    def _build_member_path(
        trace: RecordedRoundTrace,
        results_by_node: Mapping[str, NodeResult],
        entries: Sequence[_MemberRowEntry],
    ) -> tuple[tuple[str, ...], tuple[str, ...], tuple[MemberTraceHop, ...], Subject | None]:
        return build_member_path(trace, results_by_node, entries)

    def _require_round(self, run_id: str) -> RecordedRoundTrace:
        trace = self._rounds_by_id.get(run_id)
        if trace is None:
            raise Rejected(Problem("not_found", f"未找到回放轮次 {run_id}"))
        return trace
