"""
精简历史回测执行器：直接驱动统一 WorkflowEngine、BacktestRoundEnv、纯内存 LedgerState、WatchlistState
与历史撮合器 sim_historical，零重复节点求值与零影子账本，产出不可变 BacktestRunArtifact。
"""

from __future__ import annotations

import copy
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, cast
from uuid import uuid4

from tradedag_sdk.types import (
    BEIJING,
    Clock,
    PositionKey,
    Problem,
    Rejected,
    Security,
    Side,
    Subject,
    is_etf_security,
    price_tick,
)

from tradedag.advice import AdviceResult, AdviceRouter, AdviceService, EphemeralAdviceProgress
from tradedag.backtest._diagnostics import DataIssueCollector, skip_reason, top_skip_reasons
from tradedag.backtest.clock import (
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
from tradedag.backtest.metrics import (
    BacktestValuationTracker,
    resolve_buy_fill_same_day_sellable,
    settle_pre_open_corporate_actions,
)
from tradedag.backtest.models import (
    ApproximationKey,
    BacktestAssumptionsSummary,
    BacktestDailyPosition,
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestExposure,
    BacktestFillRecord,
    BacktestHoldingSummary,
    BacktestLotMatch,
    BacktestMatchImpediment,
    BacktestMatchingConfig,
    BacktestOrderImpediments,
    BacktestOrderRecord,
    BacktestUnitConfig,
    BacktestUnitOverride,
    BacktestUnitSummary,
    FineDegradationRecord,
    ReplayCancelOutcome,
    ReplayCancelRecord,
    ReplayDayTimeline,
    ReplayRoundSummary,
    ReplayRunStatus,
    ReplayTriggerKind,
    UnsettledHoldingWarning,
)
from tradedag.formula.models import (
    Definition,
    Dependencies,
    FormulaInputs,
    Formulas,
    FormulaSnapshot,
    FormulaUse,
)
from tradedag.kernel.calendar import XshgCalendar
from tradedag.kernel.rules import fill_amount_in_yuan, initial_waiting_reason
from tradedag.kernel.tx import ReadTx, UnitOfWork, WriteTx
from tradedag.kernel.types import HistoricalApproximations, Page, SortOrder, deadline_after
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.market.models import (
    ApproximationUsageTracker,
    CloseAuctionMatchingSnapshot,
    FineMatchingDayContext,
    MinuteMatchingSnapshot,
    OpenAuctionMatchingSnapshot,
)
from tradedag.market.point_in_time import PointInTimeMarketData, PointInTimeSourceBackend, PointInTimeSources
from tradedag.sources.models import EphemeralPublications, SourceResult, Sources, Strategy, StrategyGroup
from tradedag.trading.analytics.positions import ranked_values
from tradedag.trading.ledger.state import LedgerState
from tradedag.trading.models import (
    DEFAULT_SIMULATION_FEE,
    Batch,
    BookedFill,
    FeeRule,
    Fill,
    Intent,
    Ledger,
    OpenOrderSnapshot,
    Order,
    OrderActions,
    OrderEventFacts,
    OrderEventKind,
    OrderFillNotification,
    OrderLifecycleNotification,
    OrderTerminalNotification,
    Plan,
    PlanningDecision,
    PlanningSkip,
    PlanStatus,
    Position,
    SubmissionPermissions,
    TradingEnvironment,
    Unit,
    UnitConfig,
)
from tradedag.trading.planning.planner import PLANNED_REASON, Planner
from tradedag.trading.venues.sim_historical import (
    HistoricalMarketView,
    HistoricalMatchHost,
    HistoricalTickMatcher,
    build_backtest_matcher,
)
from tradedag.watchlist.models import WatchlistDiff, WatchlistMember, WatchlistMeta, WatchlistWriteOrigin
from tradedag.watchlist.service import WatchlistService
from tradedag.watchlist.state import WatchlistState
from tradedag.workflow.engine import RoundOutcome, WorkflowEngine, build_initial_states, sync_ports
from tradedag.workflow.environments.backtest import BacktestConditionHistory, BacktestRoundEnv
from tradedag.workflow.graph import Step, analyze, dump, entry_scopes, unit_ids, uses, watchlist_ids
from tradedag.workflow.models import (
    CancelActionOutcome,
    CancelNode,
    EntryEvent,
    Graph,
    Member,
    MemberTrace,
    MemberTraceHop,
    Node,
    NodeResult,
    OpenOrdersNode,
    OrderEventSchedule,
    OrderScope,
    PortResult,
    PositionLimitNode,
    PositionsNode,
    Run,
    RunStockTrace,
    SecuritiesNode,
    SortNode,
    SourceNode,
    StockTraceMatch,
    TraceNodeSummary,
    TracePlanningSkip,
    TradeNode,
    TriggerNode,
    UnitTradeTrace,
    WatchlistEventChange,
    WatchlistEventFacts,
    WatchlistEventSchedule,
    WatchlistNode,
)
from tradedag.workflow.nodes import PortDelivery, identity
from tradedag.workflow.schedules import in_schedule_windows

CENT = Decimal("0.01")
DEFAULT_LIVE_UNIT_INITIAL_CAPITAL = Decimal("100000.00")
DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL = Decimal("1000000.00")
_NAV_QUANT = Decimal("0.000001")
_RATE_QUANT = Decimal("0.0001")
_DEFAULT_MAX_CHAIN_DEPTH = 12


def _exposure(
    positions: Sequence[BacktestDailyPosition],
    equity: Decimal,
    limit: Decimal | None,
    base_limit: Decimal | None,
) -> BacktestExposure:
    values = ranked_values((position.security, position.market_value) for position in positions)
    restricted = Decimal(0)
    stocks = etfs = 0
    for position in positions:
        quantity = position.shares - position.sellable_shares
        restricted += fill_amount_in_yuan(position.valuation_price, quantity)
        if is_etf_security(position.security):
            etfs += quantity
        else:
            stocks += quantity

    def weight(value: Decimal) -> Decimal | None:
        return (value / equity).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP) if equity > 0 else None

    return BacktestExposure(
        position_ratio=weight(sum(values, Decimal(0))),
        largest_ratio=weight(max(values, default=Decimal(0))),
        top_three_ratio=weight(sum(values[:3], Decimal(0))),
        restricted_value=restricted,
        position_limit=limit,
        base_position_limit=base_limit,
        restricted_stocks=stocks,
        restricted_etfs=etfs,
    )


class BacktestStoppedError(Exception):
    """
    回测任务收到用户协作取消或宿主退出信号时抛出的内部停止异常。
    """


class SourcesBackendAdapter:
    """
    将宿主 `Sources` 服务适配为回测时点选股读取接口 `PointInTimeSourceBackend`。
    """

    def __init__(self, sources: Sources) -> None:
        self._sources = sources

    def strategies(self) -> tuple[Strategy, ...]:
        """
        返回全部可用外部选股策略目录。
        """
        return self._sources.strategies()

    def strategy_groups(self) -> tuple[StrategyGroup, ...]:
        """
        按插件分组返回外部选股策略目录。
        """
        groups_fn = getattr(self._sources, "strategy_groups", None)
        if callable(groups_fn):
            return cast(tuple[StrategyGroup, ...], groups_fn())
        return ()

    def candidates_at(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        """
        按历史虚拟时刻读取选股候选快照，不污染正式来源发布表。
        """
        at_fn = getattr(self._sources, "candidates_at", None)
        if callable(at_fn):
            return cast(SourceResult, at_fn(plugin_id, strategy_id, trading_date, as_of, deadline, ephemeral))
        eph_fn = getattr(self._sources, "candidates_ephemeral", None)
        if callable(eph_fn):
            return cast(SourceResult, eph_fn(plugin_id, strategy_id, trading_date, deadline, ephemeral))
        return self._sources.candidates(plugin_id, strategy_id, trading_date, deadline)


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
    approximations: HistoricalApproximations
    virtual_ceiling: datetime | None = None


@dataclass(frozen=True)
class RecordedRoundTrace:
    """
    回测或画布回放单个轮次的不可变内存追溯快照。
    """

    summary: ReplayRoundSummary
    run: Run
    workflow_id: str
    revision_id: str
    graph: Graph
    formula_snapshots: tuple[FormulaSnapshot, ...]
    node_results: tuple[NodeResult, ...]
    port_deliveries: Mapping[tuple[str, str], PortDelivery]
    plans: tuple[Plan, ...]
    skips: tuple[tuple[Intent, PlanningSkip], ...]
    trace_skips: tuple[TracePlanningSkip, ...]
    order_ids: tuple[str, ...]
    cancels: tuple[ReplayCancelRecord, ...]
    watchlist_diffs: tuple[WatchlistDiff, ...]


@dataclass(frozen=True)
class BacktestRunArtifact:
    """
    单次历史回测或画布回放完成后的统一不可变产出物，供画布回放会话查询及零重算转存正式报告共用。
    """

    prepared: PreparedBacktestConfig
    assumptions: BacktestAssumptionsSummary
    unit_summaries: tuple[BacktestUnitSummary, ...]
    portfolio_daily_snapshots: tuple[BacktestDailySnapshot, ...]
    daily_positions: tuple[BacktestDailyPosition, ...]
    days: tuple[ReplayDayTimeline, ...]
    rounds: tuple[RecordedRoundTrace, ...]
    orders: tuple[Order, ...]
    order_records: tuple[BacktestOrderRecord, ...]
    plans: tuple[Plan, ...]
    fills: tuple[BacktestFillRecord, ...]
    booked_fills_by_order: Mapping[str, tuple[BookedFill, ...]]
    cancels: tuple[ReplayCancelRecord, ...]
    dividends: tuple[BacktestDividendRecord, ...]
    terminal_holdings_by_unit: Mapping[str, tuple[BacktestHoldingSummary, ...]]
    unsettled_holdings_by_unit: Mapping[str, tuple[UnsettledHoldingWarning, ...]]
    loop_blocked_events: tuple[EntryEvent, ...] = ()

    def get_round(self, run_id: str) -> RecordedRoundTrace:
        """
        按轮次标识查找单轮追溯快照；不存在时抛出 not_found。
        """
        for trace in self.rounds:
            if trace.run.run_id == run_id:
                return trace
        raise Rejected(Problem("not_found", f"未找到回放轮次 {run_id}"))

    def round_orders(self, trace: RecordedRoundTrace) -> tuple[Order, ...]:
        """
        返回指定轮次自动提交产生的全部原单最新状态。
        """
        by_id = {o.order_id: o for o in self.orders}
        return tuple(by_id[oid] for oid in trace.order_ids if oid in by_id)

    def round_fills(self, trace: RecordedRoundTrace) -> tuple[BookedFill, ...]:
        """
        返回指定轮次关联原单已入账的全部成交明细。
        """
        out: list[BookedFill] = []
        for oid in trace.order_ids:
            out.extend(self.booked_fills_by_order.get(oid, ()))
        return tuple(out)

    def port_result(self, run_id: str, node_id: str, port_id: str) -> PortResult:
        """
        查询单轮指定节点输出端口的执行结果摘要。
        """
        return port_result_from_round(self.get_round(run_id), node_id, port_id)

    def port_members(
        self,
        run_id: str,
        node_id: str,
        port_id: str,
        *,
        order: SortOrder = "asc",
        offset: int = 0,
        limit: int = 50,
        skipped: bool = False,
        fetched_at: datetime,
    ) -> Page[Member]:
        """
        分页查询单轮指定节点输出端口的有效或跳过成员列表。
        """
        return port_members_from_round(
            self.get_round(run_id),
            node_id,
            port_id,
            order=order,
            offset=offset,
            limit=limit,
            skipped=skipped,
            fetched_at=fetched_at,
        )

    def trace_run_stock(self, run_id: str, query: str) -> RunStockTrace:
        """
        按证券代码或简称在单轮内检索匹配证券的流向轨迹与各回测单元交易证据。
        """
        trace = self.get_round(run_id)
        orders_by_plan = {o.plan_id: o for o in self.orders}
        return trace_run_stock_from_round(
            trace,
            query,
            find_order_for_plan=orders_by_plan.get,
            fills_for_order=lambda order_id: self.booked_fills_by_order.get(order_id, ()),
        )

    def member_trace(self, run_id: str, subject: Subject) -> MemberTrace:
        """
        反查单轮内单个证券或持仓主体的逐节点求值轨迹。
        """
        return member_trace_from_round(self.get_round(run_id), run_id, subject)


def node_display_name(node: Node) -> str:
    """
    返回画布节点的展示名称，缺省时退回触发器名称或节点标识。
    """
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
    uow: UnitOfWork,
    workflows: Sequence[LockedWorkflowSpec],
    formulas: Formulas,
    ledger: Ledger,
    watchlists: WatchlistService | None,
    sources: PointInTimeSourceBackend,
    calendar: XshgCalendar,
    real_clock: Clock,
    start_date: date,
    end_date: date,
    unit_overrides: Mapping[str, BacktestUnitOverride] | None = None,
    manual_schedules: Mapping[tuple[str, str], Sequence[str]] | None = None,
    matching: BacktestMatchingConfig | None = None,
    approximations: HistoricalApproximations | None = None,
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

    resolved_approx = approximations if approximations is not None else HistoricalApproximations()
    live_now_bj = real_clock.now().astimezone(BEIJING)
    live_today = live_now_bj.date()
    open_days = resolve_open_trading_days(
        calendar,
        start_date,
        end_date,
        live_today=live_today,
        live_now=live_now_bj,
    )
    virtual_ceiling = live_now_bj if open_days[-1] == live_today and live_now_bj.time() < CLOSE_AUCTION_TIME else None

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
            not ov.initial_capital.is_finite() or ov.initial_capital <= Decimal(0) or ov.initial_capital % CENT != 0
        ):
            raise Rejected(
                Problem(
                    "invalid",
                    f"回测单元 {uid} 初始资金须大于 0 且精确到分",
                    field="unit_overrides",
                )
            )
        if ov.base_position_limit_pct is not None and (
            not ov.base_position_limit_pct.is_finite()
            or ov.base_position_limit_pct < Decimal(0)
            or ov.base_position_limit_pct > Decimal(1)
        ):
            raise Rejected(
                Problem(
                    "invalid",
                    f"回测单元 {uid} 基准总仓位上限须在 0% 到 100% 之间",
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
                if n.enabled and isinstance(n.config, (TradeNode, CancelNode, PositionLimitNode)):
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

        cycles_fn = getattr(ledger, "cycles", None)
        unit_configs: list[BacktestUnitConfig] = []
        for uid in referenced_uids:
            u = formal_units[uid]
            if u.environment == "simulated":
                cycles = cycles_fn(tx, uid) if callable(cycles_fn) else ()
                active_cycle = next((c for c in cycles if c.cycle_id == u.cycle_id), cycles[-1] if cycles else None)
                default_cap = (
                    active_cycle.initial_cash
                    if active_cycle is not None and active_cycle.initial_cash > 0
                    else DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL
                )
                default_fee = u.fee_rule if u.fee_rule is not None else (account_fee or DEFAULT_SIMULATION_FEE)
            else:
                default_cap = DEFAULT_LIVE_UNIT_INITIAL_CAPITAL
                default_fee = account_fee if account_fee is not None else DEFAULT_SIMULATION_FEE

            ov = overrides_map.get(uid)
            final_cap = (
                ov.initial_capital.quantize(CENT)
                if ov is not None and ov.initial_capital is not None
                else default_cap.quantize(CENT)
            )
            final_fee = ov.fee_rule if ov is not None and ov.fee_rule is not None else default_fee
            final_limit = (
                ov.base_position_limit_pct
                if ov is not None and ov.base_position_limit_pct is not None
                else u.config.base_position_limit_pct
            )
            unit_configs.append(
                BacktestUnitConfig(
                    unit_id=uid,
                    name=u.config.name,
                    source_environment=u.environment,
                    max_holdings=u.config.max_holdings,
                    max_single_position_pct=u.config.max_single_position_pct,
                    initial_capital=final_cap,
                    fee_rule=final_fee,
                    base_position_limit_pct=final_limit,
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
        virtual_ceiling=virtual_ceiling,
    )


class _NoopTx:
    pass


class _NoopUnitOfWork:
    def __init__(self) -> None:
        self._tx = _NoopTx()

    @contextmanager
    def read(self) -> Generator[ReadTx]:
        yield cast(ReadTx, self._tx)

    @contextmanager
    def write(self) -> Generator[WriteTx]:
        yield cast(WriteTx, self._tx)


class _BacktestSubmissionGate:
    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions:
        del tx, workflow_id, run_id, now
        return SubmissionPermissions(live=True, simulated=True)

    def require_submission(
        self,
        tx: ReadTx,
        workflow_id: str,
        run_id: str,
        now: datetime,
        environment: TradingEnvironment = "simulated",
    ) -> None:
        del tx, workflow_id, run_id, now, environment


class _InMemoryPlanningStore:
    def __init__(self) -> None:
        self.batches: dict[str, Batch] = {}
        self.plans: dict[str, Plan] = {}
        self.plan_order: list[str] = []
        self.orders: dict[str, Order] = {}
        self.order_order: list[str] = []
        self.order_by_plan: dict[str, str] = {}
        self.decisions_by_batch: dict[str, tuple[PlanningDecision, ...]] = {}

    def save_batch(self, tx: WriteTx, batch: Batch) -> None:
        del tx
        self.batches[batch.batch_id] = batch

    def get_batch(self, tx: ReadTx, batch_id: str) -> Batch:
        del tx
        batch = self.batches.get(batch_id)
        if batch is None:
            raise Rejected(Problem("not_found", f"未找到回测批次 {batch_id}"))
        return batch

    def save_plan(self, tx: WriteTx, plan: Plan) -> None:
        del tx
        if plan.plan_id not in self.plans:
            self.plan_order.append(plan.plan_id)
        self.plans[plan.plan_id] = plan

    def get_plan(self, tx: ReadTx, plan_id: str) -> Plan:
        del tx
        plan = self.plans.get(plan_id)
        if plan is None:
            raise Rejected(Problem("not_found", f"未找到回测计划 {plan_id}"))
        return plan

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
            plan = self.plans[pid]
            if batch_id is not None and plan.batch_id != batch_id:
                continue
            if status is not None and plan.status != status:
                continue
            if unit_id is not None and plan.position.unit_id != unit_id:
                continue
            if environment is not None and plan.environment != environment:
                continue
            out.append(plan)
        return tuple(out)

    def list_unsent_plans(self, tx: ReadTx) -> tuple[Plan, ...]:
        del tx
        return tuple(
            self.plans[pid] for pid in self.plan_order if self.plans[pid].status in ("preview", "pending", "authorized")
        )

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
        self.decisions_by_batch[batch_id] = (*self.decisions_by_batch.get(batch_id, ()), *decisions)


class _LockedFormulasView:
    def __init__(self, base: Formulas, locked_snapshots: Mapping[str, FormulaSnapshot]) -> None:
        self._base = base
        self._by_use_key: dict[str, FormulaSnapshot] = dict(locked_snapshots)
        self._by_id: dict[str, FormulaSnapshot] = {snap.snapshot_id: snap for snap in locked_snapshots.values()}

    def snapshot_for_use(self, use: FormulaUse) -> FormulaSnapshot:
        key = dump(use)
        snap = self._by_use_key.get(key)
        if snap is None:
            raise Rejected(Problem("not_found", f"回测缺少锁定的公式快照 {use.formula_id}", formula_id=use.formula_id))
        return snap

    def validate_use(
        self, tx: ReadTx, use: FormulaUse, context: Literal["candidate", "position"]
    ) -> Dependencies | None:
        return self._base.validate_use(tx, use, context)

    def dependencies(self, definition: Definition, use: FormulaUse) -> Dependencies:
        return self._base.dependencies(definition, use)

    def freeze(self, tx: WriteTx, run_id: str, use: FormulaUse) -> FormulaSnapshot:
        del tx, run_id
        return self.snapshot_for_use(use)

    def get_snapshot(self, snapshot_id: str) -> FormulaSnapshot:
        snap = self._by_id.get(snapshot_id)
        if snap is None:
            raise Rejected(Problem("not_found", f"回测缺少公式快照 {snapshot_id}"))
        return snap

    def evaluate(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float]:
        return self._base.evaluate(snapshot, inputs)

    def matches(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> bool:
        return self._base.matches(snapshot, inputs)


@dataclass
class _FineDowngradeState:
    security: Security
    reason: str
    order_ids: set[str] = field(default_factory=set)


class _HistoricalMarketAdapter:
    def __init__(self, pit_market: PointInTimeMarketData) -> None:
        self._pit_market = pit_market

    def open_auction_matching_snapshot(
        self, security: Security, at: datetime, deadline: datetime
    ) -> OpenAuctionMatchingSnapshot:
        return self._pit_market.open_auction_matching_snapshot(security, at, deadline)

    def minute_matching_snapshot(self, security: Security, at: datetime, deadline: datetime) -> MinuteMatchingSnapshot:
        return self._pit_market.minute_matching_snapshot(security, at, deadline)

    def close_auction_matching_snapshot(
        self, security: Security, at: datetime, deadline: datetime
    ) -> CloseAuctionMatchingSnapshot:
        return self._pit_market.close_auction_matching_snapshot(security, at, deadline)

    def fine_matching_day_context(
        self, security: Security, trading_date: date, deadline: datetime
    ) -> FineMatchingDayContext:
        return self._pit_market.fine_matching_day_context(security, trading_date, deadline)


class _HistoricalMatchHostAdapter:
    def __init__(self, runner: BacktestRunner) -> None:
        self._runner = runner
        self._market_view: HistoricalMarketView = _HistoricalMarketAdapter(runner.pit_market)

    @property
    def pit_market(self) -> HistoricalMarketView:
        return self._market_view

    def active_orders_before(self, at: datetime) -> tuple[tuple[Plan, Order], ...]:
        return self._runner.active_orders_before(at)

    def update_order_waiting_reason(self, order_id: str, reason: str) -> None:
        self._runner.update_order_waiting_reason(order_id, reason)

    def record_order_impediment(self, order_id: str, reason: str, *, at: datetime, detail: str) -> None:
        self._runner.record_order_impediment(order_id, reason, at=at, detail=detail)

    def record_order_fill(self, order_id: str, *, shares: int, price: Decimal, filled_at: datetime) -> None:
        self._runner.record_order_fill(order_id, shares=shares, price=price, filled_at=filled_at)

    def fail_order_missing_trades(self, order_id: str, reason: str, *, at: datetime) -> None:
        self._runner.fail_order_missing_trades(order_id, reason, at=at)

    def record_fine_downgrade(self, security: Security, trading_date: date, order_id: str, reason: str) -> None:
        self._runner.record_fine_downgrade(security, trading_date, order_id, reason)

    def record_minute_precision_trade_day(self, trading_date: date) -> None:
        self._runner.record_minute_precision_trade_day(trading_date)


@dataclass
class _ActiveBacktestRound:
    run_id: str
    workflow_id: str
    revision_id: str
    entry_id: str
    entry_name: str
    entry_cfg: TriggerNode
    steps: tuple[Step, ...]
    trigger_kind: ReplayTriggerKind
    trading_date: date
    started_at: datetime
    deadline: datetime
    next_wakeup: datetime
    resolved_chain_id: str
    chain_path: tuple[str, ...]
    event_id: str | None
    used_snapshots: dict[str, FormulaSnapshot]
    engine: WorkflowEngine
    env: BacktestRoundEnv
    round_cancels: list[ReplayCancelRecord]
    round_plans: list[Plan]
    round_skips: list[tuple[Intent, PlanningSkip]]
    round_trace_skips: list[TracePlanningSkip]
    round_orders: list[Order]
    watchlist_diffs_sink: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]]


class BacktestRunner:
    """
    隔离历史回测运行器：组合纯内存 LedgerState、WatchlistState、WorkflowEngine、BacktestRoundEnv
    与历史撮合器 sim_historical，按离散 1 分钟事件时钟推进并输出不可变 BacktestRunArtifact。
    """

    def __init__(
        self,
        prepared: PreparedBacktestConfig,
        *,
        market_cache: HistoricalMarketCache,
        sources_backend: PointInTimeSourceBackend,
        formulas: Formulas,
        calendar: XshgCalendar | None = None,
        matcher: HistoricalTickMatcher | None = None,
        max_chain_depth: int = _DEFAULT_MAX_CHAIN_DEPTH,
        pre_open_hook: Callable[[BacktestRunner, date], None] | None = None,
        retain_all_node_traces: bool = True,
        should_stop: Callable[[], bool] | None = None,
        on_day_completed: Callable[[date, int, int, int, int, int], None] | None = None,
        advice: AdviceService | AdviceRouter | None = None,
    ) -> None:
        self.prepared = prepared
        self._calendar = calendar if calendar is not None else XshgCalendar()
        self._matcher: HistoricalTickMatcher | None = (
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
        pit_approx = prepared.approximations
        self.pit_market = PointInTimeMarketData(
            market_cache,
            as_of=initial_time,
            approximations=pit_approx,
            usage=self.usage,
            calendar=self._calendar,
        )
        self._source_publications = EphemeralPublications()
        self._advice = advice
        self._advice_progress = EphemeralAdviceProgress()
        self.pit_sources = PointInTimeSources(
            sources_backend,
            self.pit_market,
            approximations=pit_approx,
            usage=self.usage,
            ephemeral=self._source_publications,
        )

        self.ledger = LedgerState(self.clock, held_days_fn=self.pit_market.held_days)
        for cfg in prepared.units:
            self.ledger.add_unit(
                UnitConfig(
                    name=cfg.name,
                    max_holdings=cfg.max_holdings,
                    max_single_position_pct=cfg.max_single_position_pct,
                    base_position_limit_pct=cfg.base_position_limit_pct,
                ),
                unit_id=cfg.unit_id,
                environment="simulated",
                initial_cash=cfg.initial_capital,
                fee_rule=cfg.fee_rule,
                cycle_id=f"btcycle-{cfg.unit_id}",
                started_at=initial_time,
            )

        self.watchlists = WatchlistState()
        for meta in prepared.watchlists:
            self.watchlists.register(meta)

        self._match_host: HistoricalMatchHost = _HistoricalMatchHostAdapter(self)
        self._uow = _NoopUnitOfWork()
        self._gate = _BacktestSubmissionGate()
        self._planning_store = _InMemoryPlanningStore()
        self._planner = Planner(
            self._uow,
            self._gate,
            self.ledger,
            self.pit_market,
            self.clock,
            planning_store=self._planning_store,
            allow_book_approximation=prepared.approximations.book_pricing,
            on_book_approximation=self.usage.record_book_pricing,
            allow_optional_limits=True,
            discrete_backtest=True,
        )
        self._formulas_view = _LockedFormulasView(formulas, prepared.formula_snapshots)
        self._workflows_by_id: dict[str, LockedWorkflowSpec] = {w.workflow_id: w for w in prepared.workflows}
        self._condition_history: BacktestConditionHistory = {}
        self._pending_cancel_after_auction: set[str] = set()
        self._order_impediments: dict[str, BacktestOrderImpediments] = {}
        self._booked_fills_by_order: dict[str, list[BookedFill]] = defaultdict(list)
        self._fills_by_id: dict[str, BacktestFillRecord] = {}
        self._fill_records: list[BacktestFillRecord] = []
        self._cancels: list[ReplayCancelRecord] = []
        self._dividends: list[BacktestDividendRecord] = []
        self._valuation = BacktestValuationTracker()
        self._rounds: list[RecordedRoundTrace] = []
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
        self._strict_rejections = 0
        self._fine_downgrades: dict[tuple[tuple[str, str], date], _FineDowngradeState] = {}
        self._minute_precision_trade_days: set[date] = set()
        self._active_rounds: list[_ActiveBacktestRound] = []
        self._data_issues = DataIssueCollector(
            prepared.workflow_steps,
            {(wf.workflow_id, n.node_id): node_display_name(n) for wf in prepared.workflows for n in wf.graph.nodes},
        )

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

    def update_order_waiting_reason(self, order_id: str, reason: str) -> None:
        """
        更新未终结且未处于顺延待撤状态的在途原单等待原因。
        """
        order = self._planning_store.orders.get(order_id)
        if order is None or order.termination != "open" or order.cancel_state == "requested":
            return
        if order.waiting_reason == reason:
            return
        with self._uow.write() as tx:
            self._planning_store.save_order(tx, replace(order, waiting_reason=reason))

    def record_order_impediment(self, order_id: str, reason: str, *, at: datetime, detail: str) -> None:
        """
        每次实际撮合受阻均计次，顺延待撤或等待文案未变化时也保留证据。
        """
        previous = self._order_impediments.get(order_id)
        event = BacktestMatchImpediment(at, reason, detail)
        self._order_impediments[order_id] = BacktestOrderImpediments(
            first=previous.first if previous else event,
            last=event,
            count=previous.count + 1 if previous else 1,
        )

    def record_order_fill(self, order_id: str, *, shares: int, price: Decimal, filled_at: datetime) -> None:
        """
        对指定在途原单记入一笔回测成交，委托 LedgerState 按累计成交额计费并入队生命周期事件。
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
        fill_id = f"btfill-{uuid4().hex}"
        raw_fill = Fill(
            fill_id=fill_id,
            order_id=order_id,
            external_order_id=order.external_order_id or order_id,
            trading_date=trading_date,
            shares=shares,
            amount=amount,
            occurred_at=filled_at,
        )
        buy_same_day = (
            resolve_buy_fill_same_day_sellable(plan, self.pit_market, filled_at) if plan.side == "buy" else False
        )
        settlement = self.ledger.apply_fill(
            plan,
            raw_fill,
            order.filled_shares,
            order.filled_amount,
            allow_same_day_etf=False,
            buy_same_day_sellable=buy_same_day,
        )
        fee_delta = settlement.fee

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
        matches: list[BacktestLotMatch] = []
        for item in settlement.lot_consumptions:
            buy = self._fills_by_id.get(item.source_fill_id) if item.source_fill_id else None
            matches.append(
                BacktestLotMatch(
                    buy_fill_id=item.source_fill_id,
                    buy_workflow_id=buy.workflow_id if buy else None,
                    buy_run_id=buy.run_id if buy else None,
                    buy_node_id=buy.main_node_id if buy else None,
                    buy_date=item.buy_date,
                    buy_at=buy.filled_at if buy else None,
                    held_days=self.pit_market.held_days(item.buy_date, trading_date),
                    shares=item.shares_removed,
                    cost=item.cost_removed,
                )
            )
        record = BacktestFillRecord(
            fill_id=fill_id,
            broker_fill_id="",
            realized_pnl=amount - fee_delta - settlement.cost_removed if plan.side == "sell" else None,
            cost_removed=settlement.cost_removed,
            matches=tuple(matches),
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
        self._fill_records.append(record)
        self._fills_by_id[fill_id] = record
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
        if is_done:
            term_note = OrderTerminalNotification(
                order=updated_order,
                plan=plan,
                workflow_id=batch.workflow_id,
                node_ids=source_nodes,
                event_time=filled_at,
            )
            self._pending_order_notifications.append((term_note, (f"order:{order_id}",)))

    def fail_order_missing_trades(self, order_id: str, reason: str, *, at: datetime) -> None:
        """
        在精细模式 `strict` 策略下将缺少历史分笔数据的在途原单终结为拒绝失败并释放预占。
        """
        order = self._planning_store.orders.get(order_id)
        if order is None:
            raise Rejected(Problem("not_found", "未找到目标在途原单"))
        if order.termination != "open":
            return

        self._pending_cancel_after_auction.discard(order_id)
        self._strict_rejections += 1
        self.record_order_impediment(order_id, "拒单", at=at, detail=reason)
        next_cancel_state = "rejected" if order.cancel_state == "requested" else order.cancel_state
        self.ledger.release_remainder(order_id)
        with self._uow.write() as tx:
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
            event_time=at,
        )
        self._pending_order_notifications.append((note, (f"order:{order_id}",)))

    def record_fine_downgrade(
        self,
        security: Security,
        trading_date: date,
        order_id: str,
        reason: str,
    ) -> None:
        """
        记录精细模式因缺失历史分笔自动降级为标准模式撮合的标的与委托计数。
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

    def record_minute_precision_trade_day(self, trading_date: date) -> None:
        """
        记录精细模式中将分钟级历史分笔按桶内成交序号插值秒级时点的交易日。
        """
        self._minute_precision_trade_days.add(trading_date)

    def run(self) -> BacktestRunArtifact:
        """
        按离散虚拟事件时钟推进全部交易日与同刻度因果事件链，最终合成不可变 BacktestRunArtifact。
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
                    extra_checkpoints=self._active_extra_checkpoints(trading_date),
                )
                if next_t is None:
                    break
                virtual_now = datetime.combine(trading_date, next_t, BEIJING)
                if self.prepared.virtual_ceiling is not None and virtual_now > self.prepared.virtual_ceiling:
                    break
                current_t = next_t
                self._step_at(virtual_now, triggers_by_time.get(current_t, ()))
            if self._active_rounds:
                self._force_timeout_active_rounds(self.clock.now())
            self._record_day_eod_snapshots(trading_date)
            if self._on_day_completed is not None:
                self._on_day_completed(
                    trading_date,
                    day_idx,
                    total_days,
                    len(self._rounds),
                    len(self._planning_store.order_order),
                    len(self._fill_records),
                )

        return self._build_artifact()

    def _on_day_pre_open(self, trading_date: date) -> None:
        pre_open_at = datetime.combine(trading_date, PRE_OPEN_SETTLEMENT_TIME, BEIJING)
        self.clock.set(pre_open_at)
        self.pit_market.set_as_of(pre_open_at)
        dividends = settle_pre_open_corporate_actions(self.ledger, self.pit_market, trading_date)
        self._dividends.extend(dividends)
        if self._pre_open_hook is not None:
            self._pre_open_hook(self, trading_date)
        self.watchlists.reset_daily_pools()
        self._condition_history = {k: v for k, v in self._condition_history.items() if k[4] == trading_date}
        self.ledger.freeze_day_start_positions(trading_date)

    def _has_active_round(self, workflow_id: str, entry_id: str) -> bool:
        return any(r.workflow_id == workflow_id and r.entry_id == entry_id for r in self._active_rounds)

    def _active_extra_checkpoints(self, trading_date: date) -> tuple[time, ...]:
        extras: list[time] = []
        for active in self._active_rounds:
            wake_bj = min(active.next_wakeup, active.deadline).astimezone(BEIJING)
            if wake_bj.date() > trading_date or wake_bj.time() >= CLOSE_AUCTION_TIME:
                extras.append(CLOSE_AUCTION_TIME)
            else:
                extras.append(wake_bj.time())
        return tuple(extras)

    def _force_timeout_active_rounds(self, ended_at: datetime) -> None:
        pending = list(self._active_rounds)
        self._active_rounds.clear()
        for active in pending:
            outcome = active.engine.force_timeout()
            self._finalize_round(active, outcome, ended_at=ended_at)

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

        due_rounds = [
            active
            for active in self._active_rounds
            if active.next_wakeup <= virtual_now or active.deadline <= virtual_now
        ]
        for active in due_rounds:
            if self._should_stop is not None and self._should_stop():
                raise BacktestStoppedError
            active.watchlist_diffs_sink = derived_watchlist_diffs
            step_res = active.engine.step_until_wait()
            if isinstance(step_res, datetime):
                active.next_wakeup = step_res
            else:
                self._active_rounds.remove(active)
                self._finalize_round(active, step_res, ended_at=virtual_now)
                self._drain_order_events(virtual_now, derived_watchlist_diffs)

        for dispatch in scheduled_dispatches:
            if self._should_stop is not None and self._should_stop():
                raise BacktestStoppedError
            if self._has_active_round(dispatch.workflow_id, dispatch.entry_id):
                continue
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
                self._matcher.on_open_auction(self._match_host, virtual_now)
            self._flush_deferred_auction_cancels(virtual_now)
        elif (time(9, 30) < t <= time(11, 30)) or (time(13, 0) < t <= time(14, 57)):
            if self._matcher is not None and self.active_orders_before(virtual_now):
                self._matcher.on_continuous_tick(self._match_host, virtual_now)
        elif t == CLOSE_AUCTION_TIME:
            if self._matcher is not None:
                self._matcher.on_close_auction(self._match_host, virtual_now)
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

    def _list_open_order_snapshots(
        self,
        unit_ids: tuple[str, ...] = (),
        workflow_id: str | None = None,
        side: Side | None = None,
    ) -> tuple[OpenOrderSnapshot, ...]:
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

    def _fills_for_unit(self, unit: Unit) -> tuple[BacktestFillRecord, ...]:
        return tuple(rec for rec in reversed(self._fill_records) if rec.position.unit_id == unit.unit_id)

    def _request_order_cancel(
        self,
        order_id: str,
        *,
        incoming_path: tuple[str, ...] = (),
    ) -> tuple[Order, CancelActionOutcome, str | None, int]:
        order = self._planning_store.orders.get(order_id)
        if order is None:
            raise Rejected(Problem("not_found", "未找到目标在途原单"))
        if order.termination != "open":
            return order, "rejected", "原单已终结，无法撤单", 0
        if order_id in self._pending_cancel_after_auction:
            return order, "already_requested", "原单已在禁撤时段登记顺延撤单", 0

        at = self.clock.now()
        if _is_no_cancel_window(at):
            self._pending_cancel_after_auction.add(order_id)
            deferred = replace(
                order,
                cancel_state="requested",
                waiting_reason="集合竞价禁撤时段已登记撤单，待竞价结束后撤除剩余未成部分",
                actions=OrderActions(can_cancel=False, cancel_blocked_reason="已登记竞价后顺延撤单"),
            )
            with self._uow.write() as tx:
                self._planning_store.save_order(tx, deferred)
            return deferred, "requested", "集合竞价禁撤时段，已顺延至竞价结束后撤单", 0

        rem_before = order.remaining_shares or 0
        cancelled = self._confirm_order_cancellation(order, at, incoming_path=incoming_path)
        return cancelled, "confirmed", None, rem_before

    def _confirm_order_cancellation(
        self,
        order: Order,
        at: datetime,
        *,
        incoming_path: tuple[str, ...] = (),
        cancel_state: Literal["none", "confirmed"] = "confirmed",
    ) -> Order:
        self._pending_cancel_after_auction.discard(order.order_id)
        self.ledger.release_remainder(order.order_id)
        cancelled = replace(
            order,
            termination="remainder_cancelled",
            cancel_state=cancel_state,
            reconciliation="reconciled",
            remaining_shares=0,
            waiting_reason=None,
            actions=OrderActions(can_cancel=False, cancel_blocked_reason="原单已撤除终结"),
        )
        with self._uow.write() as tx:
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
                fill_px = self._fills_by_id[note.fill.fill_id].price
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

        if isinstance(entry_node.config, TriggerNode):
            sched = entry_node.config.schedule
            if isinstance(sched, (WatchlistEventSchedule, OrderEventSchedule)) and not in_schedule_windows(
                sched.windows, virtual_now
            ):
                return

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
    ) -> RecordedRoundTrace | None:
        wf_spec = self._workflows_by_id[workflow_id]
        entry_cfg, steps = self.prepared.entry_steps[(workflow_id, entry_id)]
        entry_node = next(n for n in wf_spec.graph.nodes if n.node_id == entry_id)
        entry_name = node_display_name(entry_node)

        run_id = f"btrun-{identity()}"
        resolved_chain_id = chain_id if chain_id is not None else f"run:{run_id}"
        deadline = deadline_after(virtual_now, entry_cfg.run_seconds)
        trading_date = virtual_now.astimezone(BEIJING).date()

        used_snapshots: dict[str, FormulaSnapshot] = {}
        for step in steps:
            for u in uses(step.node.config):
                used_snapshots[dump(u)] = self._formulas_view.snapshot_for_use(u)

        initial_states = build_initial_states(
            steps,
            run_id=run_id,
            deadline=deadline,
            snapshots=used_snapshots,
        )
        round_cancels: list[ReplayCancelRecord] = []
        round_plans: list[Plan] = []
        round_skips: list[tuple[Intent, PlanningSkip]] = []
        round_trace_skips: list[TracePlanningSkip] = []
        round_orders: list[Order] = []
        nodes_by_id = {n.node_id: n for n in wf_spec.graph.nodes}
        active_ref: list[_ActiveBacktestRound] = []

        def on_watchlist_diff(node_id: str, diff: WatchlistDiff) -> None:
            if diff.joined or diff.removed:
                origin = WatchlistWriteOrigin(
                    workflow_id=workflow_id,
                    entry_id=entry_id,
                    node_id=node_id,
                    run_id=run_id,
                    chain_id=resolved_chain_id,
                    chain_path=chain_path,
                )
                active_ref[0].watchlist_diffs_sink.append((diff, origin))

        def on_cancel_order(
            node_id: str,
            scope: OrderScope,
            order_snap: OpenOrderSnapshot,
            now: datetime,
            wait_seconds: float,
        ) -> tuple[CancelActionOutcome, str | None]:
            del scope, wait_seconds
            _order, outcome, reason, cancelled_shares = self._request_order_cancel(
                order_snap.order_id,
                incoming_path=chain_path,
            )
            replay_outcome: ReplayCancelOutcome = (
                "deferred_after_auction"
                if outcome == "requested"
                else "confirmed"
                if outcome == "confirmed"
                else "already_requested"
                if outcome == "already_requested"
                else "rejected"
            )
            rec = ReplayCancelRecord(
                cancel_id=f"btcancel-{identity()}",
                run_id=run_id,
                workflow_id=workflow_id,
                node_id=node_id,
                order_id=order_snap.order_id,
                unit_id=order_snap.unit_id,
                security=order_snap.security,
                side=order_snap.side,
                requested_at=now,
                outcome=replay_outcome,
                cancelled_shares=cancelled_shares,
                reason=reason,
            )
            round_cancels.append(rec)
            self._cancels.append(rec)
            return outcome, reason

        def on_trade_batch(intents: tuple[Intent, ...], plan_seconds: int) -> Problem | None:
            if not intents:
                return None
            trade_at = self.clock.now()
            trade_day = trade_at.astimezone(BEIJING).date()
            batch_id = f"btbatch-{identity()}"
            batch = Batch(
                batch_id=batch_id,
                workflow_id=workflow_id,
                run_id=run_id,
                intents=intents,
                plan_seconds=plan_seconds,
            )
            raw_plans = self._planner.plan(batch)
            saved_batch = self._planning_store.batches.get(batch_id, batch)
            intents_by_id = {i.intent_id: i for i in saved_batch.intents}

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
                round_skips.append((intent, pskip))
                node_obj = nodes_by_id.get(intent.node_id)
                round_trace_skips.append(
                    TracePlanningSkip(
                        intent_id=dec.intent_id,
                        node_id=intent.node_id,
                        node_name=node_display_name(node_obj) if node_obj is not None else intent.node_id,
                        action=intent.action,
                        reason=dec.reason,
                        blocking_plan_id=dec.blocking_plan_id,
                        blocking_order_id=dec.blocking_order_id,
                        conflicting_intent_ids=dec.conflicting_intent_ids,
                        conflicting_node_ids=dec.conflicting_node_ids,
                    )
                )

            for plan in raw_plans:
                if plan.status not in ("pending", "authorized"):
                    round_plans.append(plan)
                    continue
                order_id = f"btord-{identity()}"
                try:
                    self.ledger.reserve(order_id, plan, account=None, as_of=trade_day)
                except Rejected as exc:
                    invalid_plan = replace(plan, status="invalid", reason=exc.problem.message)
                    with self._uow.write() as tx:
                        self._planning_store.save_plan(tx, invalid_plan)
                    round_plans.append(invalid_plan)
                    continue
                sub_plan = replace(plan, status="submitted", reason=None)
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
                    effective_at=trade_at,
                    remaining_shares=sub_plan.shares,
                    waiting_reason=initial_waiting_reason(trade_at),
                    actions=OrderActions(can_cancel=True),
                )
                with self._uow.write() as tx:
                    self._planning_store.save_plan(tx, sub_plan)
                    self._planning_store.save_order(tx, order)
                round_plans.append(sub_plan)
                round_orders.append(order)
                self._day_orders_submitted[(trade_day, sub_plan.position.unit_id)] += 1
            return None

        def read_position_advice(day: date, dl: datetime) -> AdviceResult:
            if self._advice is None:
                raise Rejected(Problem("missing_input", "未选用仓位建议插件"))
            as_of = self.pit_market.as_of
            result = self._advice.read_at(
                day,
                as_of,
                self.pit_market.real_deadline(dl),
                self._advice_progress,
            )
            virtual_received = (
                result.available_at if result.status == "complete" and result.available_at is not None else as_of
            )
            return replace(result, received_at=virtual_received)

        env = BacktestRoundEnv(
            workflow_id=workflow_id,
            run_id=run_id,
            entry_id=entry_id,
            result_seconds=entry_cfg.result_seconds,
            plan_seconds=entry_cfg.plan_seconds,
            deadline=deadline,
            trading_day_date=trading_date,
            clock=self.clock,
            market=self.pit_market,
            sources=self.pit_sources,
            formulas=cast(Formulas, self._formulas_view),
            ledger_state=self.ledger,
            watchlist_state=self.watchlists,
            condition_history=self._condition_history,
            source_publications=self._source_publications,
            event_id=event_id,
            watchlist_event=watchlist_event,
            order_event=order_event,
            open_orders_provider=self._list_open_order_snapshots,
            fills_provider=self._fills_for_unit,
            on_cancel_order=on_cancel_order,
            on_trade_batch=on_trade_batch,
            on_watchlist_diff=on_watchlist_diff,
            held_days_fn=self.pit_market.held_days,
            advice_reader=read_position_advice,
        )
        engine = WorkflowEngine(env, steps, used_snapshots, initial_states)
        active = _ActiveBacktestRound(
            run_id=run_id,
            workflow_id=workflow_id,
            revision_id=wf_spec.revision_id,
            entry_id=entry_id,
            entry_name=entry_name,
            entry_cfg=entry_cfg,
            steps=steps,
            trigger_kind=trigger_kind,
            trading_date=trading_date,
            started_at=virtual_now,
            deadline=deadline,
            next_wakeup=deadline,
            resolved_chain_id=resolved_chain_id,
            chain_path=chain_path,
            event_id=event_id,
            used_snapshots=used_snapshots,
            engine=engine,
            env=env,
            round_cancels=round_cancels,
            round_plans=round_plans,
            round_skips=round_skips,
            round_trace_skips=round_trace_skips,
            round_orders=round_orders,
            watchlist_diffs_sink=derived_watchlist_diffs,
        )
        active_ref.append(active)
        step_res = engine.step_until_wait()
        if isinstance(step_res, datetime):
            active.next_wakeup = step_res
            self._active_rounds.append(active)
            return None
        return self._finalize_round(active, step_res, ended_at=virtual_now)

    def _finalize_round(
        self,
        active: _ActiveBacktestRound,
        outcome: RoundOutcome,
        *,
        ended_at: datetime,
    ) -> RecordedRoundTrace:
        wf_spec = self._workflows_by_id[active.workflow_id]
        raw_results = tuple(outcome.states[s.node.node_id] for s in active.steps)
        if outcome.status == "timed_out":
            ordered_results = tuple(
                replace(
                    nr,
                    status="timed_out",
                    problem=Problem("timeout", "已到本轮最长运行期限", active.workflow_id, node_id=nr.node_id),
                    ports=sync_ports(nr, "timed_out"),
                    deadline_reason="本轮最长运行期限",
                )
                if nr.status in ("waiting", "running")
                else nr
                for nr in raw_results
            )
        else:
            ordered_results = raw_results

        port_deliveries: dict[tuple[str, str], PortDelivery] = {}
        for nid, deliveries in outcome.deliveries_by_node.items():
            for delivery in deliveries:
                port_deliveries[(nid, delivery.port_id)] = delivery

        if outcome.status == "timed_out":
            run_status: ReplayRunStatus = "timed_out"
        elif outcome.status == "interrupted":
            run_status = "interrupted"
        else:
            any_failed = any(nr.status in ("failed", "read_failed", "timed_out", "expired") for nr in ordered_results)
            any_partial = any(
                nr.status in ("partial", "blocked", "not_computable", "waiting") for nr in ordered_results
            )
            all_failed = bool(ordered_results) and all(
                nr.status in ("failed", "read_failed", "timed_out", "expired", "blocked", "not_computable", "waiting")
                for nr in ordered_results
            )
            run_status = "failed" if all_failed else ("partial" if (any_failed or any_partial) else "succeeded")

        first_problem = next((nr.problem for nr in ordered_results if nr.problem is not None), None)
        if first_problem is None and run_status == "timed_out":
            first_problem = Problem("timeout", "已到本轮最长运行期限", active.workflow_id)

        run_obj = Run(
            run_id=active.run_id,
            workflow_id=active.workflow_id,
            revision_id=wf_spec.revision_id,
            entry_id=active.entry_id,
            node_ids=tuple(s.node.node_id for s in active.steps),
            run_seconds=active.entry_cfg.run_seconds,
            result_seconds=active.entry_cfg.result_seconds,
            plan_seconds=active.entry_cfg.plan_seconds,
            trigger_id=f"{active.trigger_kind}:{active.started_at.isoformat()}",
            started_at=active.started_at,
            deadline=active.deadline,
            ended_at=ended_at,
            status=run_status,
            scheduled_at=active.started_at if active.trigger_kind in ("daily", "interval", "manual") else None,
            event_id=active.event_id,
            event_time=active.started_at if active.event_id is not None else None,
            chain_id=active.resolved_chain_id,
            chain_path=active.chain_path,
        )

        round_diffs = tuple(active.env.watchlist_diffs)
        wl_change_count = sum(1 for d in round_diffs if d.joined or d.removed)
        has_trade_action = bool(active.round_plans or active.round_orders or active.round_cancels)
        seq = len(self._rounds) + 1
        round_summary = ReplayRoundSummary(
            run_id=active.run_id,
            sequence=seq,
            workflow_id=active.workflow_id,
            revision_id=wf_spec.revision_id,
            trading_date=active.trading_date,
            virtual_time=ended_at,
            entry_id=active.entry_id,
            entry_name=active.entry_name,
            trigger_kind=active.trigger_kind,
            status=run_status,
            plan_count=len(active.round_plans),
            submitted_order_count=len(active.round_orders),
            skip_count=len(active.round_trace_skips),
            cancel_request_count=len(active.round_cancels),
            watchlist_change_count=wl_change_count,
            has_trade_action=has_trade_action,
            problem=first_problem,
        )
        unique_snaps = tuple({snap.snapshot_id: snap for snap in active.used_snapshots.values()}.values())
        trace_record = RecordedRoundTrace(
            summary=round_summary,
            run=run_obj,
            workflow_id=active.workflow_id,
            revision_id=wf_spec.revision_id,
            graph=wf_spec.graph,
            formula_snapshots=unique_snaps,
            node_results=ordered_results,
            port_deliveries=port_deliveries,
            plans=tuple(active.round_plans),
            skips=tuple(active.round_skips),
            trace_skips=tuple(active.round_trace_skips),
            order_ids=tuple(o.order_id for o in active.round_orders),
            cancels=tuple(active.round_cancels),
            watchlist_diffs=round_diffs,
        )
        return self._record_round(trace_record)

    def _record_round(self, trace: RecordedRoundTrace) -> RecordedRoundTrace:
        summary = trace.summary
        self._data_issues.collect(summary, trace.node_results, trace.port_deliveries)
        if not (summary.has_trade_action or trace.trace_skips or self._retain_all_node_traces):
            trace = replace(trace, port_deliveries={})
        self._rounds.append(trace)
        self._rounds_by_day.setdefault(summary.trading_date, []).append(summary)
        return trace

    def _record_day_eod_snapshots(self, trading_date: date) -> None:
        unit_views = {u.unit_id: u for u in self.ledger.units()}
        all_positions = self.ledger.positions((), as_of=trading_date)
        positions_by_unit: dict[str, list[Position]] = defaultdict(list)
        for pos in all_positions:
            positions_by_unit[pos.position.unit_id].append(pos)

        total_init = sum((cfg.initial_capital for cfg in self.prepared.units), Decimal(0))
        port_cash = Decimal(0)
        port_reserved = Decimal(0)
        port_mv = Decimal(0)
        day_start = len(self._daily_positions)
        port_orders = 0
        port_fills = 0
        port_turnover = Decimal(0)
        port_fees = Decimal(0)

        for cfg in self.prepared.units:
            uid = cfg.unit_id
            u_view = unit_views[uid]
            u_positions = positions_by_unit.get(uid, ())
            unit_lots = self.ledger.lots((uid,))
            mv = Decimal(0)
            pending_pos_entries: list[tuple[Position, Security, Decimal, Decimal, Decimal, Decimal, date, int]] = []
            for pos in u_positions:
                sec = pos.position.security
                px = self._valuation.resolve_eod_valuation_price(
                    ledger=self.ledger,
                    pit_market=self.pit_market,
                    unit_id=uid,
                    security=sec,
                    trading_date=trading_date,
                    virtual_ceiling=self.prepared.virtual_ceiling,
                )
                pos_mv = (px * Decimal(pos.shares)).quantize(CENT, rounding=ROUND_HALF_UP)
                mv += pos_mv
                sec_lots = [
                    lot
                    for lot in unit_lots
                    if lot.remaining_shares > 0
                    and lot.position.security.market == sec.market
                    and lot.position.security.code == sec.code
                ]
                earliest_buy = sec_lots[0].trading_date if sec_lots else trading_date
                named = next(
                    (lot.position.security.name for lot in reversed(sec_lots) if lot.position.security.name), None
                )
                display_sec = Security(sec.market, sec.code, named or sec.name or self.pit_market.cached_name(sec))
                total_cost = sum((lot.remaining_amount + lot.remaining_fee for lot in sec_lots), Decimal(0))
                unrealized = (pos_mv - total_cost.quantize(CENT, rounding=ROUND_HALF_UP)).quantize(
                    CENT, rounding=ROUND_HALF_UP
                )
                ret_rate = (
                    (px / pos.cost_price - Decimal(1)).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
                    if pos.cost_price > Decimal(0)
                    else Decimal(0)
                )
                held_cnt = self.pit_market.held_days(earliest_buy, trading_date)
                pending_pos_entries.append((pos, display_sec, px, pos_mv, unrealized, ret_rate, earliest_buy, held_cnt))

            equity = (u_view.cash + mv).quantize(CENT, rounding=ROUND_HALF_UP)
            unit_start = len(self._daily_positions)
            for pos, display_sec, px, pos_mv, unrealized, ret_rate, earliest_buy, held_cnt in pending_pos_entries:
                weight = (
                    (pos_mv / equity).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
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
                        return_rate=ret_rate,
                        weight=weight,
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
            daily_pnl = (equity - prev_equity).quantize(CENT, rounding=ROUND_HALF_UP)
            daily_ret = (
                (equity / prev_equity - Decimal(1)).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
                if prev_equity > 0
                else Decimal(0)
            )
            day_ord = self._day_orders_submitted[(trading_date, uid)]
            day_fill = self._day_fills_count[(trading_date, uid)]
            day_turn = self._day_turnover[(trading_date, uid)].quantize(CENT, rounding=ROUND_HALF_UP)
            day_fee = self._day_fees[(trading_date, uid)].quantize(CENT, rounding=ROUND_HALF_UP)

            self._unit_daily_snapshots[uid].append(
                BacktestDailySnapshot(
                    trading_date=trading_date,
                    cash=u_view.cash.quantize(CENT, rounding=ROUND_HALF_UP),
                    reserved_cash=u_view.reserved_cash.quantize(CENT, rounding=ROUND_HALF_UP),
                    market_value=mv,
                    total_equity=equity,
                    nav=nav,
                    daily_pnl=daily_pnl,
                    daily_return=daily_ret,
                    holding_count=len(u_positions),
                    exposure=_exposure(
                        self._daily_positions[unit_start:],
                        equity,
                        u_view.effective_position_limit_pct(trading_date),
                        u_view.config.base_position_limit_pct,
                    ),
                    order_count=day_ord,
                    fill_count=day_fill,
                    turnover_amount=day_turn,
                    fee_amount=day_fee,
                )
            )
            port_cash += u_view.cash
            port_reserved += u_view.reserved_cash
            port_mv += mv
            port_orders += day_ord
            port_fills += day_fill
            port_turnover += day_turn
            port_fees += day_fee

        port_equity = (port_cash + port_mv).quantize(CENT, rounding=ROUND_HALF_UP)
        port_nav = (
            (port_equity / total_init).quantize(_NAV_QUANT, rounding=ROUND_HALF_UP)
            if total_init > 0
            else Decimal("1.000000")
        )
        prev_port_eq = (
            self._portfolio_daily_snapshots[-1].total_equity if self._portfolio_daily_snapshots else total_init
        )
        port_pnl = (port_equity - prev_port_eq).quantize(CENT, rounding=ROUND_HALF_UP)
        port_ret = (
            (port_equity / prev_port_eq - Decimal(1)).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
            if prev_port_eq > 0
            else Decimal(0)
        )
        self._portfolio_daily_snapshots.append(
            BacktestDailySnapshot(
                trading_date=trading_date,
                cash=port_cash.quantize(CENT, rounding=ROUND_HALF_UP),
                reserved_cash=port_reserved.quantize(CENT, rounding=ROUND_HALF_UP),
                market_value=port_mv.quantize(CENT, rounding=ROUND_HALF_UP),
                total_equity=port_equity,
                nav=port_nav,
                daily_pnl=port_pnl,
                daily_return=port_ret,
                holding_count=len({pos.position.security for pos in all_positions}),
                exposure=_exposure(self._daily_positions[day_start:], port_equity, None, None),
                order_count=port_orders,
                fill_count=port_fills,
                turnover_amount=port_turnover.quantize(CENT, rounding=ROUND_HALF_UP),
                fee_amount=port_fees.quantize(CENT, rounding=ROUND_HALF_UP),
            )
        )

    def _build_order_records(self) -> tuple[BacktestOrderRecord, ...]:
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
                    impediments=self._order_impediments.get(oid),
                )
            )
        return tuple(records)

    def _build_artifact(self) -> BacktestRunArtifact:
        holdings_by_unit, warnings_by_unit, all_warnings = self._valuation.inspect_terminal_holdings(
            ledger=self.ledger,
            pit_market=self.pit_market,
            units=self.prepared.units,
            trading_days=self.prepared.trading_days,
            virtual_ceiling=self.prepared.virtual_ceiling,
        )

        snap = self.usage.snapshot()
        used: list[ApproximationKey] = []
        if snap.book_pricing:
            used.append("book_pricing")
        if snap.static_facts:
            used.append("static_facts")
        if snap.non_pit_sources:
            used.append("non_pit_sources")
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
        planning_skip_counter = Counter(
            skip_reason(skip.reason) for trace in self._rounds for skip in trace.trace_skips
        )
        report_days = set(self.prepared.trading_days)
        assumptions = BacktestAssumptionsSummary(
            approximations=self.prepared.approximations,
            used_approximations=tuple(used),
            book_pricing_count=snap.book_pricing_count,
            static_facts_count=snap.static_facts_count,
            non_pit_sources_count=snap.non_pit_sources_count,
            source_coverage=self.pit_sources.coverage(),
            unknown_listing_count=snap.unknown_listing_count,
            coalesced_triggers=self.prepared.schedule_plan.coalesced_triggers,
            tick_series_days=tuple(day for day in snap.tick_series_days if day in report_days),
            minute_precision_trade_days=tuple(sorted(self._minute_precision_trade_days)),
            strict_rejections=self._strict_rejections,
            fine_degraded_order_count=sum(item.order_count for item in degradations),
            fine_degradations=degradations,
            unsettled_holdings=all_warnings,
            planning_skip_count=planning_skip_counter.total(),
            planning_skip_reasons=top_skip_reasons(planning_skip_counter),
            incomputable_node_count=self._data_issues.node_count,
            data_issue_reasons=self._data_issues.reasons(),
            data_issues=self._data_issues.snapshot(),
        )

        last_day = self.prepared.trading_days[-1]
        positions = self.ledger.positions((), as_of=last_day)
        by_unit_pos: dict[str, list[Position]] = defaultdict(list)
        for p in positions:
            by_unit_pos[p.position.unit_id].append(p)

        all_orders = tuple(self._planning_store.orders[oid] for oid in self._planning_store.order_order)
        all_plans = tuple(self._planning_store.plans[pid] for pid in self._planning_store.plan_order)
        orders_by_unit: Counter[str] = Counter()
        cancelled_by_unit: Counter[str] = Counter()
        for o in all_orders:
            uid = self._planning_store.plans[o.plan_id].position.unit_id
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

        unit_summaries: list[BacktestUnitSummary] = []
        for cfg in self.prepared.units:
            uid = cfg.unit_id
            daily = tuple(self._unit_daily_snapshots[uid])
            if daily:
                last_snap = daily[-1]
                end_cash, end_res, end_mv, end_eq, end_nav = (
                    last_snap.cash,
                    last_snap.reserved_cash,
                    last_snap.market_value,
                    last_snap.total_equity,
                    last_snap.nav,
                )
            else:
                end_cash, end_res, end_mv, end_eq, end_nav = (
                    cfg.initial_capital,
                    Decimal(0),
                    Decimal(0),
                    cfg.initial_capital,
                    Decimal("1.000000"),
                )
            ret_rate = (
                (end_eq / cfg.initial_capital - Decimal(1)).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
                if cfg.initial_capital > 0
                else Decimal(0)
            )
            unit_summaries.append(
                BacktestUnitSummary(
                    config=cfg,
                    ending_cash=end_cash,
                    reserved_cash=end_res,
                    ending_market_value=end_mv,
                    ending_equity=end_eq,
                    ending_nav=end_nav,
                    total_return=ret_rate,
                    order_count=orders_by_unit[uid],
                    fill_count=fills_by_unit[uid],
                    cancelled_order_count=cancelled_by_unit[uid],
                    total_fee=fees_by_unit[uid].quantize(CENT, rounding=ROUND_HALF_UP),
                    dividend_count=dividends_count_by_unit[uid],
                    total_cash_dividend=cash_div_by_unit[uid].quantize(CENT, rounding=ROUND_HALF_UP),
                    positions=tuple(by_unit_pos.get(uid, ())),
                    holdings=holdings_by_unit.get(uid, ()),
                    unsettled_holdings=warnings_by_unit.get(uid, ()),
                    daily_snapshots=daily,
                )
            )

        port_by_day = {s.trading_date: s for s in self._portfolio_daily_snapshots}
        total_init = sum((cfg.initial_capital for cfg in self.prepared.units), Decimal(0))
        days = tuple(
            ReplayDayTimeline(
                trading_date=day,
                ending_equity=port_by_day[day].total_equity if day in port_by_day else total_init,
                ending_nav=port_by_day[day].nav if day in port_by_day else Decimal("1.000000"),
                round_count=len(self._rounds_by_day.get(day, ())),
                trade_action_round_count=sum(1 for r in self._rounds_by_day.get(day, ()) if r.has_trade_action),
                order_count=port_by_day[day].order_count if day in port_by_day else 0,
                fill_count=port_by_day[day].fill_count if day in port_by_day else 0,
                rounds=tuple(self._rounds_by_day.get(day, ())),
            )
            for day in self.prepared.trading_days
        )

        return BacktestRunArtifact(
            prepared=self.prepared,
            assumptions=assumptions,
            unit_summaries=tuple(unit_summaries),
            portfolio_daily_snapshots=tuple(self._portfolio_daily_snapshots),
            daily_positions=tuple(self._daily_positions),
            days=days,
            rounds=tuple(self._rounds),
            orders=all_orders,
            order_records=self._build_order_records(),
            plans=all_plans,
            fills=tuple(self._fill_records),
            booked_fills_by_order={oid: tuple(bfs) for oid, bfs in self._booked_fills_by_order.items()},
            cancels=tuple(self._cancels),
            dividends=tuple(self._dividends),
            terminal_holdings_by_unit=holdings_by_unit,
            unsettled_holdings_by_unit=warnings_by_unit,
            loop_blocked_events=tuple(self._loop_blocked_events),
        )


@dataclass(frozen=True)
class _MemberRowEntry:
    node_id: str
    result_id: str
    port_id: str
    kind: Literal["delivered", "skipped"]
    member: Member


def port_result_from_round(trace: RecordedRoundTrace, node_id: str, port_id: str) -> PortResult:
    """
    在给定单轮追溯快照中查询单个输出端口的执行结果摘要。
    """
    for nr in trace.node_results:
        if nr.node_id == node_id:
            for pr in nr.ports:
                if pr.port_id == port_id:
                    return pr
    raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))


def port_members_from_round(
    trace: RecordedRoundTrace,
    node_id: str,
    port_id: str,
    *,
    order: SortOrder = "asc",
    offset: int = 0,
    limit: int = 50,
    skipped: bool = False,
    fetched_at: datetime,
) -> Page[Member]:
    """
    在给定单轮追溯快照中分页查询单个输出端口交付或跳过的成员列表。
    """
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
    ordered = items[::-1] if order == "desc" else items
    return Page(ordered[offset : offset + limit], len(items), fetched_at)


def build_member_path(
    trace: RecordedRoundTrace,
    results_by_node: Mapping[str, NodeResult],
    entries: Sequence[_MemberRowEntry],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[MemberTraceHop, ...], Subject | None]:
    """
    按工作流拓扑序还原单个主体在轮次内实际流转的节点集合、数据连线集合与逐节点求值跳点。
    """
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
            isinstance(node.config, origin_configs) or any(src in delivered_ports for src in incoming_data.get(nid, ()))
        ):
            chosen_rows = [skipped_rows[0]]
        else:
            continue

        visited_nodes.append(nid)
        visited_set.add(nid)
        node_name = node_display_name(node)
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


def trace_run_stock_from_round(
    trace: RecordedRoundTrace,
    query: str,
    *,
    find_order_for_plan: Callable[[str], Order | None],
    fills_for_order: Callable[[str], Sequence[BookedFill]],
    skip_targets: Sequence[tuple[tuple[str, Security], TracePlanningSkip]] | None = None,
    entry_name_override: str | None = None,
) -> RunStockTrace:
    """
    在给定单轮追溯快照中按证券代码或简称检索匹配证券的流向轨迹与各回测单元交易证据。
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
        ord_obj = find_order_for_plan(plan.plan_id)
        if ord_obj is not None:
            orders_by_key[k].append((plan.position.unit_id, ord_obj))
            for bf in fills_for_order(ord_obj.order_id):
                fills_by_key[k].append((plan.position.unit_id, bf))

    if skip_targets is not None:
        for (uid, sec), tskip in skip_targets:
            k = register_sec(sec)
            skips_by_key[k].append((uid, tskip))
    else:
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
                node_name=node_display_name(node),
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
        visited_nodes, edge_ids, hops, _ = build_member_path(trace, results_by_node, sec_entries)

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
    entry_name = (
        entry_name_override
        if entry_name_override is not None
        else (node_display_name(entry_node) if entry_node is not None else trace.run.entry_id)
    )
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


def member_trace_from_round(trace: RecordedRoundTrace, run_id: str, subject: Subject) -> MemberTrace:
    """
    在给定单轮追溯快照中反查单个证券或持仓主体的逐节点求值轨迹。
    """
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
            kind_groups: tuple[tuple[Literal["delivered", "skipped"], tuple[Member, ...]], ...] = (
                ("delivered", delivery.delivered),
                ("skipped", delivery.skipped),
            )
            for kind_name, group in kind_groups:
                for m in group:
                    if m.security.market != target_sec.market or m.security.code != target_sec.code:
                        continue
                    if (
                        target_uid is not None
                        and isinstance(m.subject, PositionKey)
                        and m.subject.unit_id != target_uid
                    ):
                        continue
                    entries.append(_MemberRowEntry(nr.node_id, nr.result_id, pid, kind_name, m))

    visited_nodes, edge_ids, hops, persisted_subject = build_member_path(trace, results_by_node, entries)
    return MemberTrace(
        run_id=run_id,
        revision_id=trace.revision_id,
        subject=persisted_subject or subject,
        node_ids=visited_nodes,
        edge_ids=edge_ids,
        hops=hops,
    )


__all__ = [
    "CENT",
    "DEFAULT_LIVE_UNIT_INITIAL_CAPITAL",
    "DEFAULT_VIRTUAL_UNIT_INITIAL_CAPITAL",
    "BacktestRunArtifact",
    "BacktestRunner",
    "BacktestStoppedError",
    "LockedWorkflowSpec",
    "PreparedBacktestConfig",
    "RecordedRoundTrace",
    "SourcesBackendAdapter",
    "build_member_path",
    "member_trace_from_round",
    "node_display_name",
    "port_members_from_round",
    "port_result_from_round",
    "prepare_backtest_config",
    "trace_run_stock_from_round",
]
