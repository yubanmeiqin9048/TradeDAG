"""
按节点固定所需完整输入后求值；仅同轮复用完全相同计算。
"""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import Protocol, cast

from contracts.common import BEIJING, PositionKey, Problem, Rejected, Security, Subject, deadline_after
from contracts.data import (
    DragonBoard,
    History,
    InputSpec,
    LimitEvents,
    MarketBreadth,
    MarketBreadthHistory,
    Quote,
    SecurityFacts,
    Stamp,
)
from contracts.execution import FillRecord, OpenOrderSnapshot
from contracts.formulas import (
    ConstantValue,
    Dependencies,
    ExpressionValue,
    FieldRefValue,
    FormulaInputs,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    PositionContext,
    SetStatSummary,
    SetStatValue,
    ValueSpec,
    ValueUnit,
)
from contracts.ledger import TRADING_MODE_STRICTNESS, Position, Unit
from contracts.runtime import ReadTx
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    CompareCondition,
    Comparison,
    ComparisonMeasurement,
    ComputedField,
    ComputedValue,
    ComputeNode,
    ConditionEvaluation,
    ConditionGroup,
    ConditionNode,
    ConditionStatus,
    Member,
    MemberHolding,
    MemberOpenOrder,
    OrderEventFacts,
    RouteNode,
    RuleEvaluation,
    SortNode,
    TradeNode,
    UnitRiskEventFacts,
    UnitRiskNode,
    iter_conditions,
)
from factors.engine import evaluate_expression
from factors.holding import holding_peak
from factors.validation import compile_expression
from market.calendar import closed_session_cutoff
from portfolio.ledger import compute_unit_risk_metrics
from scheduler.collections import compare_value, not_evaluated_tree, rank
from scheduler.commands import WorkflowCommands
from scheduler.condition_history import GLOBAL_CONTROL_SECURITY, RawRouteDecision, RouteGatingInput
from scheduler.fields import (
    BUILTIN_EXPRESSION_FIELD_MAP,
    MARKET_BREADTH_FIELDS_BY_NAME,
    MARKET_FIELDS_BY_NAME,
    OPEN_ORDER_FIELDS_BY_NAME,
    ORDER_EVENT_FIELDS_BY_NAME,
    POSITION_FIELDS_BY_NAME,
    TRADE_FIELDS_BY_NAME,
    UNIT_FIELDS_BY_NAME,
    UNIT_RISK_EVENT_FIELDS_BY_NAME,
    UNIT_SCOPED_NAMESPACES,
    is_scalar_value_spec,
)
from scheduler.graph import DEFAULT_EXPRESSION_INPUT_SPEC, uses
from scheduler.store import dump, identity

_LIVE_QUOTE_FIELDS = frozenset({"last", "change_pct", "high", "low", "volume_shares", "amount"})
_MEMBER_EVAL_ERROR_CODES = frozenset({"missing_input", "history_short", "warmup_short", "division_by_zero", "overflow"})


class _UnitRiskLedger(Protocol):
    def unit_valuation_securities_in_tx(
        self, tx: ReadTx, unit: Unit, today: date, *, include_today_postings: bool
    ) -> tuple[Security, ...]: ...
    def unit_pnl_and_drawdown_in_tx(
        self,
        tx: ReadTx,
        unit: Unit,
        *,
        prices: Mapping[Security, Decimal],
        previous_closes: Mapping[Security, Decimal],
        today: date,
        need_today_pnl: bool,
        need_drawdown: bool,
    ) -> tuple[Decimal | None, Decimal | None, str | None]: ...


class _FieldSubsetStore[V]:
    def __init__(self) -> None:
        self._by_sec: dict[Security, list[tuple[frozenset[str], V | Problem]]] = {}

    def lookup(self, sec: Security, need: frozenset[str]) -> V | Problem | None:
        for fields, val in self._by_sec.get(sec, ()):
            if isinstance(val, Problem):
                if fields.issubset(need):
                    return val
            elif need.issubset(fields):
                return val
        return None

    def store(self, sec: Security, fields: frozenset[str], val: V | Problem) -> None:
        entries = self._by_sec.setdefault(sec, [])
        for idx, (existing_fields, _) in enumerate(entries):
            if existing_fields == fields:
                entries[idx] = (fields, val)
                return
        entries.append((fields, val))

    def values(self, sec: Security) -> tuple[V, ...]:
        return tuple(val for _, val in self._by_sec.get(sec, ()) if not isinstance(val, Problem))


class RoundCache:
    """
    单轮独占的因子计算与采集输入复用缓存；封装单轮内跨规则、跨分流与排序节点的历史窗口切片、
    字段子集复用、持仓上下文、持仓高点、事件榜单与公式求值缓存。
    """

    def __init__(self) -> None:
        self._values: dict[tuple, float | bool] = {}
        self._history_exact: dict[tuple[Security, InputSpec], History] = {}
        self._history_by_scope: dict[tuple[Security, InputSpec], History] = {}
        self._history_errors: dict[tuple[Security, InputSpec], Problem] = {}
        self._facts: _FieldSubsetStore[SecurityFacts] = _FieldSubsetStore()
        self._quotes: _FieldSubsetStore[Quote] = _FieldSubsetStore()
        self._contexts: dict[tuple[PositionKey, date, Decimal | None, bool], tuple[PositionContext, Stamp]] = {}
        self._holding_peaks: dict[tuple[PositionKey, date], tuple[Decimal, Stamp]] = {}
        self._dependencies: dict[
            tuple[str, tuple[tuple[str, float | str], ...], InputSpec, tuple[str, ...]], Dependencies
        ] = {}
        self._formula_keys: dict[str, tuple[str, tuple[tuple[str, float | str], ...]]] = {}
        self._limit_events: dict[tuple[date, ...], LimitEvents] = {}
        self._closing_events: dict[tuple[Security, tuple[date, ...]], LimitEvents] = {}
        self._boards: dict[date, DragonBoard] = {}
        self._market_breadth: MarketBreadth | None = None
        self._market_breadth_history: dict[tuple[date, ...], MarketBreadthHistory] = {}
        self._unit_positions: dict[str, tuple[dict[Security, Position], Stamp]] = {}
        self._units: dict[str, tuple[Unit | None, Stamp]] = {}
        self._unit_day_start: dict[tuple[str, date], tuple[dict[Security, int], Stamp]] = {}
        self._unit_trade_fills: dict[str, tuple[tuple[FillRecord, ...], Stamp]] = {}
        self._unit_open_orders: dict[str, tuple[tuple[OpenOrderSnapshot, ...], Stamp]] = {}
        self._unit_pnl_securities: dict[tuple[str, date, bool], tuple[tuple[Security, ...], Stamp]] = {}
        self._unit_pnl_metrics: dict[
            tuple[str, date, bool, bool], tuple[tuple[Decimal | None, Decimal | None, str | None], Stamp]
        ] = {}

    def formula_key(self, snap: FormulaSnapshot) -> tuple[str, tuple[tuple[str, float | str], ...]]:
        """
        返回公式快照在本轮内稳定的内容与参数缓存键。
        """
        cached = self._formula_keys.get(snap.snapshot_id)
        if cached is None:
            cached = dump(snap.definition), _params_key(snap.use)
            if snap.snapshot_id:
                self._formula_keys[snap.snapshot_id] = cached
        return cached

    def get_dependencies(self, snap: FormulaSnapshot, loader: Callable[[], Dependencies]) -> Dependencies:
        """
        按公式定义、参数、输入规格与选定输出复用依赖闭包。
        """
        dk = (*self.formula_key(snap), snap.use.inputs, snap.use.outputs)
        dep = self._dependencies.get(dk)
        if dep is None:
            dep = loader()
            self._dependencies[dk] = dep
        return dep

    def lookup_facts(self, sec: Security, need: frozenset[str]) -> SecurityFacts | Problem | None:
        """
        查找覆盖目标字段集合的本轮辅助事实或匹配失败记录。
        """
        return self._facts.lookup(sec, need)

    def store_facts(self, sec: Security, fields: frozenset[str], val: SecurityFacts | Problem) -> None:
        """
        记录指定证券与字段集合在本轮取得的辅助事实或成员级失败。
        """
        self._facts.store(sec, fields, val)

    def resolved_name(self, sec: Security) -> str | None:
        """
        从本轮已采集的辅助事实中提取证券名称，未采集或无名时返回 None。
        """
        for facts in self._facts.values(sec):
            if facts.security.name:
                return facts.security.name
        return None

    def lookup_quote(self, sec: Security, need: frozenset[str]) -> Quote | Problem | None:
        """
        查找覆盖目标字段集合的本轮报价或匹配失败记录。
        """
        return self._quotes.lookup(sec, need)

    def store_quote(self, sec: Security, fields: frozenset[str], val: Quote | Problem) -> None:
        """
        记录指定证券与字段集合在本轮取得的报价或成员级失败。
        """
        self._quotes.store(sec, fields, val)

    def cached_quotes(self, sec: Security) -> tuple[Quote, ...]:
        """
        只读返回本轮已采集并固定在缓存中的有效报价列表。
        """
        return self._quotes.values(sec)

    def get_history(
        self,
        sec: Security,
        spec: InputSpec,
        loader: Callable[[], History],
        *,
        cacheable_error: Callable[[Rejected], bool] | None = None,
    ) -> History:
        """
        获取并固定本轮历史窗口；同周期同复权已有不小于目标根数的窗口时直接切片复用。
        """
        err_key = (sec, spec)
        prior_err = self._history_errors.get(err_key)
        if prior_err is not None:
            raise Rejected(prior_err)
        exact = self._history_exact.get(err_key)
        if exact is not None:
            return exact
        scope_key = (sec, replace(spec, window=0))
        cached = self._history_by_scope.get(scope_key)
        if cached is not None and len(cached.bars) >= spec.window:
            sliced = cached if cached.spec == spec else replace(cached, spec=spec, bars=cached.bars[-spec.window :])
            self._history_exact[err_key] = sliced
            return sliced
        try:
            history = loader()
        except Rejected as exc:
            if cacheable_error is not None and cacheable_error(exc):
                self._history_errors[err_key] = exc.problem
            raise
        self._history_exact[err_key] = history
        if cached is None or len(history.bars) >= len(cached.bars):
            self._history_by_scope[scope_key] = history
        return history

    def get_holding_peak(
        self,
        position: PositionContext,
        loader: Callable[[], tuple[PositionContext, Stamp]],
    ) -> tuple[PositionContext, Stamp]:
        """
        复用本轮已核验的持仓期间最高价及依据。
        """
        key = (position.position, position.earliest_buy_date)
        cached = self._holding_peaks.get(key)
        if cached is not None:
            high, stamp = cached
            return replace(position, holding_high=high), stamp
        updated, stamp = loader()
        if updated.holding_high is not None:
            self._holding_peaks[key] = (updated.holding_high, stamp)
        return updated, stamp

    def get_limit_events(self, days: tuple[date, ...], loader: Callable[[], LimitEvents]) -> LimitEvents:
        """
        按交易日序列复用本轮全市场原生涨停事件。
        """
        events = self._limit_events.get(days)
        if events is None:
            events = loader()
            self._limit_events[days] = events
        return events

    def get_closing_events(
        self, sec: Security, days: tuple[date, ...], loader: Callable[[], LimitEvents]
    ) -> LimitEvents:
        """
        按证券与交易日序列复用本轮补充收盘封板事件。
        """
        key = (sec, days)
        events = self._closing_events.get(key)
        if events is None:
            events = loader()
            self._closing_events[key] = events
        return events

    def get_boards(
        self, days: tuple[date, ...], loader: Callable[[tuple[date, ...]], tuple[DragonBoard, ...]]
    ) -> tuple[DragonBoard, ...]:
        """
        按日复用本轮龙虎榜，仅向底层请求本轮缺失的交易日。
        """
        needed = tuple(day for day in days if day not in self._boards)
        if needed:
            batch = loader(needed)
            if tuple(board.trading_date for board in batch) != needed:
                raise Rejected(Problem("read_failed", "龙虎榜交易日不完整。"))
            self._boards.update(zip(needed, batch, strict=True))
        return tuple(self._boards[day] for day in days)

    def get_market_breadth(self, loader: Callable[[], MarketBreadth]) -> MarketBreadth:
        """
        复用本轮已采集的当日全市场广度实时截面。
        """
        if self._market_breadth is None:
            self._market_breadth = loader()
        return self._market_breadth

    def cached_market_breadth(self) -> MarketBreadth | None:
        """
        只读返回本轮已采集的全市场广度实时截面，未采集时返回 None。
        """
        return self._market_breadth

    def get_market_breadth_history(
        self, days: tuple[date, ...], loader: Callable[[], MarketBreadthHistory]
    ) -> MarketBreadthHistory:
        """
        按交易日序列复用本轮已采集的已收盘全市场广度日线历史窗口。
        """
        cached = self._market_breadth_history.get(days)
        if cached is None:
            cached = loader()
            self._market_breadth_history[days] = cached
        return cached

    def get_context(
        self,
        key: tuple[PositionKey, date, Decimal | None, bool],
        loader: Callable[[], tuple[PositionContext, Stamp]],
    ) -> tuple[PositionContext, Stamp]:
        """
        按持仓键、交易日、现价与持有日需求复用本轮持仓上下文。
        """
        cached = self._contexts.get(key)
        if cached is None:
            cached = loader()
            self._contexts[key] = cached
        return cached

    def get_unit_positions(
        self, unit_id: str, loader: Callable[[], tuple[dict[Security, Position], Stamp]]
    ) -> tuple[dict[Security, Position], Stamp]:
        """
        复用本轮指定交易单元的持仓映射与采集依据。
        """
        cached = self._unit_positions.get(unit_id)
        if cached is None:
            cached = loader()
            self._unit_positions[unit_id] = cached
        return cached

    def get_unit(self, unit_id: str, loader: Callable[[], tuple[Unit | None, Stamp]]) -> tuple[Unit | None, Stamp]:
        """
        复用本轮指定交易单元快照与采集依据。
        """
        cached = self._units.get(unit_id)
        if cached is None:
            cached = loader()
            self._units[unit_id] = cached
        return cached

    def get_unit_day_start(
        self, key: tuple[str, date], loader: Callable[[], tuple[dict[Security, int], Stamp]]
    ) -> tuple[dict[Security, int], Stamp]:
        """
        复用本轮指定交易单元的日初持仓基线与采集依据。
        """
        cached = self._unit_day_start.get(key)
        if cached is None:
            cached = loader()
            self._unit_day_start[key] = cached
        return cached

    def get_unit_trade_fills(
        self, unit_id: str, loader: Callable[[], tuple[tuple[FillRecord, ...], Stamp]]
    ) -> tuple[tuple[FillRecord, ...], Stamp]:
        """
        复用本轮指定交易单元的成交记录与采集依据。
        """
        cached = self._unit_trade_fills.get(unit_id)
        if cached is None:
            cached = loader()
            self._unit_trade_fills[unit_id] = cached
        return cached

    def get_unit_open_orders(
        self, unit_id: str, loader: Callable[[], tuple[tuple[OpenOrderSnapshot, ...], Stamp]]
    ) -> tuple[tuple[OpenOrderSnapshot, ...], Stamp]:
        """
        复用本轮指定交易单元的在途委托快照与采集依据。
        """
        cached = self._unit_open_orders.get(unit_id)
        if cached is None:
            cached = loader()
            self._unit_open_orders[unit_id] = cached
        return cached

    def get_unit_pnl_securities(
        self, key: tuple[str, date, bool], loader: Callable[[], tuple[tuple[Security, ...], Stamp]]
    ) -> tuple[tuple[Security, ...], Stamp]:
        """
        复用本轮指定交易单元盈亏与回撤估值所需的证券集合与采集依据。
        """
        cached = self._unit_pnl_securities.get(key)
        if cached is None:
            cached = loader()
            self._unit_pnl_securities[key] = cached
        return cached

    def get_unit_pnl_metrics(
        self,
        key: tuple[str, date, bool, bool],
        loader: Callable[[], tuple[tuple[Decimal | None, Decimal | None, str | None], Stamp]],
    ) -> tuple[tuple[Decimal | None, Decimal | None, str | None], Stamp]:
        """
        复用本轮指定交易单元当日盈亏比例、当前回撤及缺失原因与采集依据。
        """
        cached = self._unit_pnl_metrics.get(key)
        if cached is None:
            cached = loader()
            self._unit_pnl_metrics[key] = cached
        return cached

    def get_or_compute_signal(self, key: tuple, compute: Callable[[], bool]) -> bool:
        """
        复用本轮筛选信号公式的布尔判定结果。
        """
        if key not in self._values:
            self._values[key] = compute()
        cached = self._values[key]
        assert isinstance(cached, bool)
        return cached

    def get_or_compute_outputs(
        self,
        out_keys: Sequence[tuple[str, tuple]],
        compute: Callable[[], dict[str, float]],
        key_for_output: Callable[[str], tuple],
    ) -> dict[str, float]:
        """
        复用本轮公式命名输出数值；任一选定输出未命中时一次求值并写入全部输出。
        """
        if any(key not in self._values for _, key in out_keys):
            computed = compute()
            for out_name, out_val in computed.items():
                self._values[key_for_output(out_name)] = float(out_val)
        return {out_name: float(self._values[key]) for out_name, key in out_keys}


def _position_subject(member: Member) -> PositionKey | None:
    if isinstance(member.subject, PositionKey):
        return member.subject
    if len(member.unit_ids) == 1:
        return PositionKey(member.unit_ids[0], member.security)
    if len(member.holdings) == 1:
        return PositionKey(member.holdings[0].unit_id, member.security)
    if len(member.open_orders) == 1:
        return PositionKey(member.open_orders[0].unit_id, member.security)
    return None


def _value_spec_uses_position(spec: ValueSpec) -> bool:
    if isinstance(spec, FieldRefValue):
        if spec.namespace in UNIT_SCOPED_NAMESPACES and spec.unit_scope == "current":
            return True
        if spec.fallback is not None:
            return _value_spec_uses_position(spec.fallback)
        return False
    if isinstance(spec, ExpressionValue):
        try:
            sel = compile_expression(
                spec.text,
                spec.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC,
                external_variables=set(BUILTIN_EXPRESSION_FIELD_MAP),
            )
            if sel.deps.position_fields or any(
                v in BUILTIN_EXPRESSION_FIELD_MAP and BUILTIN_EXPRESSION_FIELD_MAP[v][0] in UNIT_SCOPED_NAMESPACES
                for v in sel.deps.variable_fields
            ):
                return True
        except Rejected:
            pass
        if spec.fallback is not None:
            return _value_spec_uses_position(spec.fallback)
        return False
    if isinstance(spec, FormulaOutputValue):
        for p in spec.use.parameters.values():
            if _value_spec_uses_position(p):
                return True
        if spec.fallback is not None:
            return _value_spec_uses_position(spec.fallback)
    if isinstance(spec, SetStatValue):
        if spec.target is not None and _value_spec_uses_position(spec.target):
            return True
        if spec.condition is not None:
            for cond in iter_conditions(spec.condition):
                if _value_spec_uses_position(cond.left) or _value_spec_uses_position(cond.comparison.threshold):
                    return True
                if cond.comparison.upper is not None and _value_spec_uses_position(cond.comparison.upper):
                    return True
        if spec.fallback is not None:
            return _value_spec_uses_position(spec.fallback)
    return False


def _route_uses_position_fields(
    service: WorkflowCommands, config: RouteNode, snapshots: dict[str, FormulaSnapshot]
) -> bool:
    for rule in config.rules:
        for cond in iter_conditions(rule.condition):
            if _value_spec_uses_position(cond.left) or _value_spec_uses_position(cond.comparison.threshold):
                return True
            if cond.comparison.upper is not None and _value_spec_uses_position(cond.comparison.upper):
                return True
    for use in uses(config):
        snap = snapshots.get(dump(use))
        if snap is None:
            continue
        dep = service.formulas.dependencies(snap.definition, snap.use)
        if isinstance(dep, Dependencies) and dep.position_fields:
            return True
    return False


def _collapse_by_security(members: Iterable[Member]) -> tuple[Member, ...]:
    grouped: dict[Security, list[Member]] = {}
    for member in members:
        grouped.setdefault(member.security, []).append(member)
    collapsed: list[Member] = []
    for sec, items in grouped.items():
        first = items[0]
        passing_units = tuple(sorted({uid for item in items for uid in item.unit_ids}))
        by_unit: dict[str, MemberHolding] = {}
        for item in items:
            for holding in item.holdings:
                by_unit.setdefault(holding.unit_id, holding)
        holdings = tuple(by_unit[uid] for uid in sorted(by_unit) if not passing_units or uid in passing_units)
        by_order: dict[str, MemberOpenOrder] = {}
        for item in items:
            for order in item.open_orders:
                by_order.setdefault(order.order_id, order)
        open_orders = tuple(
            by_order[oid] for oid in sorted(by_order) if not passing_units or by_order[oid].unit_id in passing_units
        )
        by_comp: dict[tuple[str, str], ComputedValue] = {}
        for item in items:
            for cv in item.computed_fields:
                by_comp.setdefault((cv.source_node_id, cv.name), cv)
        computed_fields = tuple(by_comp[key] for key in sorted(by_comp))
        collapsed.append(
            replace(
                first,
                subject=replace(sec, name=next((item.security.name for item in items if item.security.name), sec.name)),
                holdings=holdings,
                open_orders=open_orders,
                computed_fields=computed_fields,
                unit_ids=passing_units,
                shares=sum(h.shares for h in holdings) if holdings else None,
                source_ids=tuple(sorted({s for item in items for s in item.source_ids})),
                outputs={k: v for item in items for k, v in item.outputs.items()},
                trade_restricted=all(item.trade_restricted for item in items),
                problem=replace(first.problem, subject=sec) if first.problem is not None else None,
            )
        )
    return tuple(collapsed)


def _params_key(use: FormulaUse) -> tuple[tuple[str, float | str], ...]:
    items: list[tuple[str, float | str]] = []
    for k, v in sorted(use.parameters.items()):
        if isinstance(v, ConstantValue):
            items.append((k, 0.0 if float(v.value) == 0.0 else float(v.value)))
        else:
            items.append((k, dump(v)))
    return tuple(items)


@dataclass
class Evidence:
    """
    原绝对期限只可缩短；以输入标识去重保留沿途采集依据及生效截止原因。
    """

    deadline: datetime
    stamps: dict[str, Stamp] = field(default_factory=dict)
    deadline_reason: str = "本轮最长运行期限"

    def tighten(self, deadline: datetime, reason: str) -> None:
        if deadline < self.deadline:
            self.deadline = deadline
            self.deadline_reason = reason

    def merge(self, other: Evidence) -> None:
        self.tighten(other.deadline, other.deadline_reason)
        self.stamps.update(other.stamps)

    def add(self, stamp: Stamp, ttl: int | None = None) -> None:
        """
        仅实时输入按实际接收时点限制期限。
        """
        self.stamps[stamp.input_id] = stamp
        if ttl is not None:
            self.tighten(deadline_after(stamp.received_at, ttl), "实时结果有效期")


@dataclass(frozen=True)
class RouteCalculation:
    """
    条件分流单次计算的按出口归属结果与成员级不可计算清单。

    by_port 和 skipped_by_port 分别保存普通及兜底出口的确定成员和归属未知成员。
    incomputable 是本节点新产生的不可计算出口成员，upstream_skipped 只随带上游未知成员。
    skipped 按输入顺序汇总两类不可计算成员，每个成员只计一次，允许同时命中普通出口。
    """

    by_port: dict[str, tuple[Member, ...]]
    skipped: tuple[Member, ...]
    incomputable: tuple[Member, ...]
    upstream_skipped: tuple[Member, ...]
    skipped_by_port: dict[str, tuple[Member, ...]]
    gating: RouteGatingInput | None = None
    set_stats: tuple[SetStatSummary, ...] = ()


def global_control_member(
    computed_fields: tuple[ComputedValue, ...] = (),
    order_event: OrderEventFacts | None = None,
    unit_risk_event: UnitRiskEventFacts | None = None,
) -> Member:
    """
    构造纯控制流节点求值使用的单全局哨兵成员，携带上游传递的命名标量字段与可选事件事实。
    """
    return Member(
        GLOBAL_CONTROL_SECURITY,
        (),
        {},
        (),
        None,
        None,
        None,
        None,
        computed_fields=computed_fields,
        order_event=order_event,
        unit_risk_event=unit_risk_event,
    )


@dataclass(frozen=True)
class ComputeCalculation:
    """
    计算节点单次求值的成员结果、可选控制流标量出口字段与集合统计汇总。
    """

    members: tuple[Member, ...]
    set_stats: tuple[SetStatSummary, ...] = ()
    scalar_fields: tuple[ComputedValue, ...] = ()


@dataclass(frozen=True)
class SortCalculation:
    """
    排序节点单次求值的有序成员、集合统计汇总及全员不可计算阻断标识。
    """

    members: tuple[Member, ...]
    all_incomputable: bool = False
    set_stats: tuple[SetStatSummary, ...] = ()


@dataclass(frozen=True)
class _LeafResult:
    member: Member
    value: float | bool | None = None
    problem: Problem | None = None


@dataclass(frozen=True)
class _EvalOutcome:
    member: Member
    evaluation: ConditionEvaluation
    data_backed: bool = False


@dataclass
class _RouteDecision:
    """
    一个输入成员的累计判断。每个命中出口单独记录是否有真实数据支持解除交易限制。
    """

    member: Member
    evaluations: list[RuleEvaluation] = field(default_factory=list)
    matched_data_backed: dict[str, bool] = field(default_factory=dict)
    unknowns: dict[str, Problem] = field(default_factory=dict)
    fallback_data_backed: bool = False
    matched_evidence: Evidence | None = None
    fallback_evidence: Evidence | None = None


def _merge_route_evidence(current: Evidence | None, proof: Evidence) -> Evidence:
    if current is None:
        return proof
    current.merge(proof)
    return current


class _BatchEvaluator:
    """
    单节点单轮批处理求值器：通过单轮共享的 RoundCache 跨规则、跨分流节点与排序节点复用历史、事实、
    实时报价、持仓上下文与因子输出，隔离成员级不可计算错误并立即上抛公共失败。
    """

    def __init__(
        self,
        service: WorkflowCommands,
        node_id: str,
        rows: tuple[Member, ...],
        cache: RoundCache,
        evidence: Evidence,
        ttl: int,
        check: Callable[[], None],
        *,
        raw_input_rows: tuple[Member, ...] | None = None,
        per_unit: bool = False,
    ) -> None:
        self.service = service
        self.node_id = node_id
        self.all_rows = rows
        self.raw_input_rows = rows if raw_input_rows is None else raw_input_rows
        self.per_unit = per_unit
        self.round_cache = cache
        self.evidence = evidence
        self.ttl = ttl
        self.check = check
        self.now = service.clock.now()
        self.day = self.now.astimezone(BEIJING).date()
        self.dependencies: dict[str, Dependencies] = {}
        self.leaf_dependencies: dict[tuple[str, str | None], Dependencies] = {}
        self.skipped: dict[Subject, Member] = {m.subject: m for m in rows if m.problem is not None}
        self.member_evidence: dict[Subject, Evidence] = {
            m.subject: Evidence(evidence.deadline, deadline_reason=evidence.deadline_reason) for m in rows
        }
        for m in self.raw_input_rows:
            self.member_evidence.setdefault(
                m.subject, Evidence(evidence.deadline, deadline_reason=evidence.deadline_reason)
            )
        self._set_stats: dict[str, SetStatSummary] = {}

    def record_set_stat(self, key: str, summary: SetStatSummary) -> None:
        self._set_stats[key] = summary

    def set_stat_summaries(self) -> tuple[SetStatSummary, ...]:
        return tuple(self._set_stats.values())

    def _formula_key(self, snap: FormulaSnapshot) -> tuple[str, tuple[tuple[str, float | str], ...]]:
        return self.round_cache.formula_key(snap)

    def _get_dependencies(self, eval_snap: FormulaSnapshot) -> Dependencies:
        return self.round_cache.get_dependencies(
            eval_snap,
            lambda: self.service.formulas.dependencies(eval_snap.definition, eval_snap.use),
        )

    def _value_cache_key(
        self, eval_snap: FormulaSnapshot, output: str | None, subject: Subject, inputs: FormulaInputs
    ) -> tuple:
        cache_subject: Subject = (
            inputs.position.position
            if inputs.position is not None
            else (subject.security if isinstance(subject, PositionKey) else subject)
        )
        return (
            *self._formula_key(eval_snap),
            eval_snap.use.inputs,
            output,
            cache_subject,
            inputs.history.stamp.input_id if inputs.history else None,
            inputs.current.stamp.input_id if inputs.current else None,
            inputs.position,
            inputs.facts,
            inputs.limit_events.stamp.input_id if inputs.limit_events else None,
            tuple(board.stamp.input_id for board in inputs.dragon_boards),
            inputs.market_breadth.stamp.input_id if inputs.market_breadth else None,
            inputs.market_breadth_history.stamp.input_id if inputs.market_breadth_history else None,
            inputs.market_breadth_days,
        )

    def _lookup_facts(self, sec: Security, need: frozenset[str]) -> SecurityFacts | Problem | None:
        return self.round_cache.lookup_facts(sec, need)

    def _store_facts(self, sec: Security, fields: frozenset[str], val: SecurityFacts | Problem) -> None:
        self.round_cache.store_facts(sec, fields, val)

    def _lookup_quote(self, sec: Security, need: frozenset[str]) -> Quote | Problem | None:
        return self.round_cache.lookup_quote(sec, need)

    def _store_quote(self, sec: Security, fields: frozenset[str], val: Quote | Problem) -> None:
        self.round_cache.store_quote(sec, fields, val)

    def _get_history(self, sec: Security, spec: InputSpec, member: Member) -> History:
        sub = member.subject
        return self.round_cache.get_history(
            sec,
            spec,
            lambda: self.service.market.history(sec, spec, self.now, self.evidence.deadline),
            cacheable_error=lambda exc: (
                exc.problem.code in {"history_short", "warmup_short"}
                or (exc.problem.code in {"missing_input", "expired"} and exc.problem.subject in (sub, sec))
            ),
        )

    def _get_context(
        self, sub: PositionKey, last: Decimal | None, need_held_days: bool, proof: Evidence
    ) -> PositionContext:
        def load() -> tuple[PositionContext, Stamp]:
            with self.service.uow.read() as tx:
                ctx = self.service.ledger.context(tx, sub, self.day, last, need_held_days=need_held_days)
            ctx_stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.context")
            return ctx, ctx_stamp

        ctx, ctx_stamp = self.round_cache.get_context((sub, self.day, last, need_held_days), load)
        proof.add(ctx_stamp)
        return ctx

    def _get_unit_positions(self, unit_id: str, proof: Evidence) -> dict[Security, Position]:
        def load() -> tuple[dict[Security, Position], Stamp]:
            self.check()
            try:
                with self.service.uow.read() as tx:
                    positions = self.service.ledger.positions(tx, (unit_id,))
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.positions")
            return {p.position.security: p for p in positions}, stamp

        by_sec, stamp = self.round_cache.get_unit_positions(unit_id, load)
        proof.add(stamp, self.ttl)
        return by_sec

    def _get_unit(self, unit_id: str, proof: Evidence) -> Unit | None:
        def load() -> tuple[Unit | None, Stamp]:
            self.check()
            try:
                with self.service.uow.read() as tx:
                    found = self.service.ledger.units(tx, (unit_id,))
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.units")
            return found[0] if found else None, stamp

        unit, stamp = self.round_cache.get_unit(unit_id, load)
        proof.add(stamp, self.ttl)
        return unit

    def _get_unit_day_start(self, unit_id: str, proof: Evidence) -> dict[Security, int]:
        def load() -> tuple[dict[Security, int], Stamp]:
            self.check()
            try:
                with self.service.uow.read() as tx:
                    baseline = self.service.ledger.day_start_positions(tx, (unit_id,), as_of=self.day)
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.day_start")
            return {pk.security: shares for pk, shares in baseline.items()}, stamp

        by_sec, stamp = self.round_cache.get_unit_day_start((unit_id, self.day), load)
        proof.add(stamp, self.ttl)
        return by_sec

    def _get_unit_trade_fills(self, unit_id: str, proof: Evidence) -> tuple[FillRecord, ...]:
        def load() -> tuple[tuple[FillRecord, ...], Stamp]:
            self.check()
            unit = self._get_unit(unit_id, proof)
            if unit is None:
                fills: tuple[FillRecord, ...] = ()
            else:
                try:
                    with self.service.uow.read() as tx:
                        fills = self.service.execution.trade_fills_in_tx(
                            tx,
                            unit_id=unit.unit_id,
                            environment=unit.environment,
                            cycle_id=unit.cycle_id,
                        )
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "execution.fills")
            return fills, stamp

        fills, stamp = self.round_cache.get_unit_trade_fills(unit_id, load)
        proof.add(stamp, self.ttl)
        return fills

    def _get_unit_open_orders(self, unit_id: str, proof: Evidence) -> tuple[OpenOrderSnapshot, ...]:
        def load() -> tuple[tuple[OpenOrderSnapshot, ...], Stamp]:
            self.check()
            unit = self._get_unit(unit_id, proof)
            if unit is None:
                orders: tuple[OpenOrderSnapshot, ...] = ()
            else:
                try:
                    with self.service.uow.read() as tx:
                        orders = self.service.execution.open_orders_in_tx(
                            tx,
                            unit_ids=(unit.unit_id,),
                            active_cycles={unit.unit_id: unit.cycle_id},
                        )
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "execution.open_orders")
            return orders, stamp

        orders, stamp = self.round_cache.get_unit_open_orders(unit_id, load)
        proof.add(stamp, self.ttl)
        return orders

    def _get_unit_pnl_securities(
        self, unit: Unit, proof: Evidence, *, include_today_postings: bool
    ) -> tuple[Security, ...]:
        def load() -> tuple[tuple[Security, ...], Stamp]:
            self.check()
            try:
                with self.service.uow.read() as tx:
                    secs = cast(_UnitRiskLedger, self.service.ledger).unit_valuation_securities_in_tx(
                        tx, unit, self.day, include_today_postings=include_today_postings
                    )
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.risk")
            return secs, stamp

        secs, stamp = self.round_cache.get_unit_pnl_securities((unit.unit_id, self.day, include_today_postings), load)
        proof.add(stamp, self.ttl)
        return secs

    def _get_unit_pnl_metrics(
        self,
        unit: Unit,
        proof: Evidence,
        *,
        prices: Mapping[Security, Decimal],
        previous_closes: Mapping[Security, Decimal],
        need_today_pnl: bool,
        need_drawdown: bool,
    ) -> tuple[Decimal | None, Decimal | None, str | None]:
        def load() -> tuple[tuple[Decimal | None, Decimal | None, str | None], Stamp]:
            self.check()
            try:
                with self.service.uow.read() as tx:
                    result = cast(_UnitRiskLedger, self.service.ledger).unit_pnl_and_drawdown_in_tx(
                        tx,
                        unit,
                        prices=prices,
                        previous_closes=previous_closes,
                        today=self.day,
                        need_today_pnl=need_today_pnl,
                        need_drawdown=need_drawdown,
                    )
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.service.clock.now(), None, self.day, "ledger.risk")
            return result, stamp

        result, stamp = self.round_cache.get_unit_pnl_metrics(
            (unit.unit_id, self.day, need_today_pnl, need_drawdown), load
        )
        proof.add(stamp, self.ttl)
        return result

    def _fetch_unit_quotes(
        self,
        securities: Sequence[Security],
        fields: tuple[str, ...],
        proof: Evidence,
    ) -> tuple[dict[Security, Decimal], dict[Security, Decimal], Problem | None]:
        need_set = frozenset(fields)
        unique_secs = tuple(dict.fromkeys(securities))
        missing_secs = tuple(sec for sec in unique_secs if self._lookup_quote(sec, need_set) is None)
        if missing_secs:
            self.check()
            try:
                collected = self.service.market.quote_many(missing_secs, self.evidence.deadline, fields=fields)
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            for sec, q_val in collected.items():
                self._store_quote(sec, need_set, q_val)
        prices: dict[Security, Decimal] = {}
        prev_closes: dict[Security, Decimal] = {}
        for sec in unique_secs:
            q = self._lookup_quote(sec, need_set)
            if isinstance(q, Problem):
                if q.code not in _MEMBER_EVAL_ERROR_CODES:
                    raise Rejected(replace(q, node_id=self.node_id, field="last"))
                return prices, prev_closes, replace(q, node_id=self.node_id)
            if q is None:
                continue
            proof.add(q.stamp, self.ttl)
            if q.last is not None and q.last.is_finite() and q.last > 0:
                prices[sec] = q.last
            if q.previous_close is not None and q.previous_close.is_finite() and q.previous_close > 0:
                prev_closes[sec] = q.previous_close
        return prices, prev_closes, None

    def _compute_unit_valuation(
        self, unit_id: str, proof: Evidence
    ) -> tuple[Decimal | None, Decimal | None, Problem | None]:
        unit = self._get_unit(unit_id, proof)
        if unit is None:
            return None, None, Problem("missing_input", f"交易单元 {unit_id} 不存在", node_id=self.node_id)
        positions = self._get_unit_positions(unit_id, proof)
        if not positions:
            return Decimal(0), unit.cash, None
        prices, _, err = self._fetch_unit_quotes(tuple(positions), ("last",), proof)
        if err is not None:
            return None, None, err
        metrics = compute_unit_risk_metrics(unit, tuple(positions.values()), prices)
        if metrics.market_value is None or metrics.total_assets is None:
            return (
                None,
                None,
                Problem(
                    "missing_input",
                    metrics.valuation_reason or "单元持仓缺少有效最新价，无法计算单元市值与总资产",
                    node_id=self.node_id,
                    field="last",
                ),
            )
        return metrics.market_value, metrics.total_assets, None

    def _compute_unit_risk_field(
        self, unit: Unit, field_name: str, proof: Evidence
    ) -> tuple[Decimal | None, Problem | None]:
        if field_name == "effective_total_position_pct":
            return unit.effective_total_position_pct, None
        if field_name == "incrementable_budget" and unit.effective_total_position_pct == Decimal(1):
            return max(Decimal(0), unit.cash - unit.reserved_cash), None
        if field_name in ("today_pnl_pct", "current_drawdown_pct"):
            need_today_pnl = field_name == "today_pnl_pct"
            secs = self._get_unit_pnl_securities(unit, proof, include_today_postings=need_today_pnl)
            quote_fields = ("last", "previous_close") if need_today_pnl else ("last",)
            prices, prev_closes, err = self._fetch_unit_quotes(secs, quote_fields, proof)
            if err is not None:
                return None, err
            today_pct, dd_pct, reason = self._get_unit_pnl_metrics(
                unit,
                proof,
                prices=prices,
                previous_closes=prev_closes,
                need_today_pnl=need_today_pnl,
                need_drawdown=not need_today_pnl,
            )
            val = today_pct if field_name == "today_pnl_pct" else dd_pct
            if val is None:
                return (
                    None,
                    Problem(
                        "missing_input",
                        reason or f"无法计算单元字段 {field_name}",
                        node_id=self.node_id,
                        field=field_name,
                    ),
                )
            return val, None

        positions = self._get_unit_positions(unit.unit_id, proof)
        prices, _, err = self._fetch_unit_quotes(tuple(positions), ("last",), proof) if positions else ({}, {}, None)
        if err is not None:
            return None, err
        metrics = compute_unit_risk_metrics(unit, tuple(positions.values()), prices)
        metric_map = {
            "market_value": metrics.market_value,
            "total_assets": metrics.total_assets,
            "total_position_pct": metrics.current_position_pct,
            "position_with_open_orders_pct": metrics.position_with_open_orders_pct,
            "incrementable_budget": metrics.incrementable_budget,
            "overweight_pct": metrics.overweight_pct,
        }
        val = metric_map[field_name]
        if val is None:
            return (
                None,
                Problem(
                    "missing_input",
                    metrics.valuation_reason or f"无法计算单元字段 {field_name}",
                    node_id=self.node_id,
                    field=field_name,
                ),
            )
        return val, None

    def _classify_input_error(
        self, snap: FormulaSnapshot, member: Member, exc: Rejected, output: str | None = None
    ) -> Problem:
        sub = member.subject
        sec = sub.security if isinstance(sub, PositionKey) else sub
        default_output = output if output is not None else (snap.use.outputs[0] if len(snap.use.outputs) == 1 else None)
        problem = replace(
            exc.problem,
            node_id=self.node_id,
            subject=sub,
            formula_id=snap.use.formula_id,
            output=exc.problem.output or default_output,
        )
        if exc.problem.code in {"history_short", "warmup_short"} or (
            exc.problem.code in {"missing_input", "expired"}
            and (
                exc.problem.subject in (sub, sec)
                or (isinstance(exc.problem.subject, PositionKey) and exc.problem.subject.security == sec)
            )
        ):
            return problem
        raise Rejected(problem) from exc

    def _classify_eval_error(
        self, snap: FormulaSnapshot, subject: Subject, exc: Rejected, output: str | None = None
    ) -> Problem:
        problem = replace(
            exc.problem,
            node_id=self.node_id,
            subject=subject,
            formula_id=snap.use.formula_id,
            output=exc.problem.output or output,
        )
        if problem.code not in _MEMBER_EVAL_ERROR_CODES:
            raise Rejected(problem) from exc
        return problem

    def _reject_member(self, snap: FormulaSnapshot, member: Member, exc: Rejected) -> None:
        problem = self._classify_input_error(snap, member, exc)
        self.skipped[member.subject] = replace(member, problem=problem)

    def _fetch_facts_batch(
        self,
        rows: Iterable[Member],
        fact_fields: tuple[str, ...],
        formula_id: str | None = None,
        *,
        security_override: Security | None = None,
    ) -> None:
        if not fact_fields:
            return
        if security_override is not None:
            securities = (security_override,) if any(True for _ in rows) else ()
        else:
            securities = tuple(
                dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in rows)
            )
        if not securities:
            return
        fact_field_set = frozenset(fact_fields)
        needed = tuple(sec for sec in securities if self._lookup_facts(sec, fact_field_set) is None)
        if not needed:
            return
        self.check()
        try:
            collected = self.service.market.facts_many(needed, self.evidence.deadline, fields=fact_fields)
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id, formula_id=formula_id)) from exc
        for sec, value in collected.items():
            self._store_facts(sec, fact_field_set, value)

    def _acquire_static_inputs(
        self,
        m: Member,
        dep: Dependencies,
        spec: InputSpec,
        *,
        security_override: Security | None = None,
    ) -> FormulaInputs:
        self.check()
        sub = m.subject
        sec = security_override or (sub.security if isinstance(sub, PositionKey) else sub)
        proof = self.member_evidence[sub]
        h = f = None
        if dep.fact_fields:
            value = self._lookup_facts(sec, frozenset(dep.fact_fields))
            assert value is not None
            if isinstance(value, Problem):
                raise Rejected(value)
            f = value
            proof.add(f.stamp)
            if f.finance_stamp:
                proof.add(f.finance_stamp)
        if dep.history_fields or dep.minimum_bars:
            h = self._get_history(sec, spec, m)
            proof.add(h.stamp, self.ttl if any(not b.complete for b in h.bars) else None)
        events = None
        if dep.event_days:
            cutoff = closed_session_cutoff(self.now.astimezone(BEIJING))
            days = self.service.market.previous_trading_days(cutoff, dep.event_days)
            events = self.round_cache.get_limit_events(
                days, lambda: self.service.market.limit_events(days, self.now, self.evidence.deadline)
            )
            proof.add(events.stamp)
            if dep.needs_sealed:
                base_events = events
                events = self.round_cache.get_closing_events(
                    sec,
                    days,
                    lambda: self.service.market.supplement_limit_events(
                        sec, base_events, self.now, self.evidence.deadline
                    ),
                )
                proof.add(events.stamp)
        boards = ()
        if dep.board_days:
            cutoff = closed_session_cutoff(self.now.astimezone(BEIJING))
            days = self.service.market.previous_trading_days(cutoff, dep.board_days)
            boards = self.round_cache.get_boards(
                days, lambda needed: self.service.market.dragon_boards(needed, self.now, self.evidence.deadline)
            )
            for board in boards:
                proof.add(board.stamp)
        breadth_history: MarketBreadthHistory | None = None
        breadth_days: tuple[date, ...] = ()
        if dep.breadth_days > 0:
            now_bj = self.now.astimezone(BEIJING)
            today = now_bj.date()
            in_progress_session = (
                spec.include_in_progress
                and self.service.market.trading_day(today) == "open"
                and now_bj.time() < time(15, 0)
            )
            closed_count = dep.breadth_days - 1 if in_progress_session else dep.breadth_days
            closed_days: tuple[date, ...] = ()
            if closed_count > 0:
                cutoff = closed_session_cutoff(now_bj)
                closed_days = self.service.market.previous_trading_days(cutoff, closed_count)
                breadth_history = self.round_cache.get_market_breadth_history(
                    closed_days,
                    lambda: self.service.market.market_breadth_history(closed_days, self.now, self.evidence.deadline),
                )
                proof.add(breadth_history.stamp)
            breadth_days = (*closed_days, today) if in_progress_session else closed_days
        return FormulaInputs(
            sub,
            h,
            None,
            None,
            f,
            events,
            boards,
            market_breadth_history=breadth_history,
            market_breadth_days=breadth_days,
        )

    def _fetch_quotes_batch(
        self,
        rows: Iterable[Member],
        current_fields: tuple[str, ...],
        formula_id: str | None = None,
        *,
        security_override: Security | None = None,
    ) -> None:
        if not current_fields:
            return
        if security_override is not None:
            securities = (security_override,) if any(True for _ in rows) else ()
        else:
            securities = tuple(
                dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in rows)
            )
        if not securities:
            return
        need_field_set = frozenset(current_fields)
        missing = tuple(sec for sec in securities if self._lookup_quote(sec, need_field_set) is None)
        if not missing:
            return
        self.check()
        try:
            collected = self.service.market.quote_many(missing, self.evidence.deadline, fields=current_fields)
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id, formula_id=formula_id)) from exc
        for sec, q_val in collected.items():
            self._store_quote(sec, need_field_set, q_val)

    def _attach_live_inputs(
        self,
        m: Member,
        base: FormulaInputs,
        dep: Dependencies,
        quote_fields: frozenset[str],
        *,
        security_override: Security | None = None,
    ) -> FormulaInputs:
        self.check()
        sub = m.subject
        sec = security_override or (sub.security if isinstance(sub, PositionKey) else sub)
        proof = self.member_evidence[sub]
        q = p = None
        needs_return = "return_pct" in dep.position_fields
        if dep.current_fields or needs_return:
            value = self._lookup_quote(sec, quote_fields)
            assert value is not None
            if isinstance(value, Problem):
                raise Rejected(value)
            q = value
            live = needs_return or bool(set(dep.current_fields) & _LIVE_QUOTE_FIELDS)
            proof.add(q.stamp, self.ttl if live else None)
            if "main_net_inflow" in dep.current_fields and q.flow_stamp is not None:
                proof.add(q.flow_stamp, self.ttl)
        if dep.position_fields:
            pos_key = _position_subject(m)
            if pos_key is None:
                raise Rejected(
                    Problem(
                        "missing_input",
                        "当前证券缺少明确持仓归属，无法计算持仓字段",
                        node_id=self.node_id,
                        subject=sub,
                    )
                )
            p = self._get_context(
                pos_key,
                q.last if q and needs_return else None,
                "held_days" in dep.position_fields,
                proof,
            )
            if "holding_high" in dep.position_fields:
                pos_ctx = p
                p, peak_stamp = self.round_cache.get_holding_peak(
                    pos_ctx,
                    lambda: holding_peak(
                        self.service.market,
                        pos_ctx,
                        self.now,
                        self.evidence.deadline,
                        history_loader=lambda s, sp, at, dl: self.round_cache.get_history(
                            s, sp, lambda: self.service.market.history(s, sp, at, dl)
                        ),
                    ),
                )
                proof.add(peak_stamp, self.ttl)
        breadth: MarketBreadth | None = None
        if dep.breadth_live:
            need_live = dep.breadth_days == 0 or (
                self.service.market.trading_day(self.day) == "open"
                and self.now.astimezone(BEIJING).time() < time(15, 0)
            )
            if need_live:
                breadth = self.round_cache.get_market_breadth(
                    lambda: self.service.market.market_breadth(self.evidence.deadline)
                )
                proof.add(breadth.stamp, self.ttl)
        return replace(base, current=q, position=p, market_breadth=breadth)

    def resolved_member(self, member: Member) -> Member:
        """
        成员优先保留来源证券，仅在缺名时使用本轮已有的行情事实。
        """
        if member.security.name:
            return member
        name = self.round_cache.resolved_name(member.security)
        return member.with_name(name) if name else member

    def evaluate_leaf(
        self,
        rows: list[Member],
        snap: FormulaSnapshot,
        output: str | None = None,
        *,
        security_override: Security | None = None,
        parameter_values: Mapping[Subject, dict[str, float | Problem]] | None = None,
    ) -> dict[Subject, _LeafResult]:
        """
        仅对当前仍需判定该公式叶子（或单个命名输出）的成员按批次采集所需输入并求值。
        成员级输入或计算错误仅作为本叶子不可计算结果返回，不立即淘汰后续可短路的成员；公共失败立即上抛。
        """
        if not rows:
            return {}
        effective_security = security_override or snap.use.security
        if output is None or (len(snap.use.outputs) == 1 and snap.use.outputs[0] == output):
            eval_snap = (
                replace(snap, use=replace(snap.use, security=effective_security))
                if effective_security != snap.use.security
                else snap
            )
        else:
            eval_snap = replace(snap, use=replace(snap.use, outputs=(output,), security=effective_security))

        dep_key = (snap.snapshot_id, output)
        if dep_key not in self.leaf_dependencies:
            self.leaf_dependencies[dep_key] = self._get_dependencies(eval_snap)
        dep = self.leaf_dependencies[dep_key]

        member_problems: dict[Subject, Problem] = {}
        fixed: dict[Subject, FormulaInputs] = {}

        self._fetch_facts_batch(rows, dep.fact_fields, snap.use.formula_id, security_override=effective_security)
        for m in rows:
            try:
                fixed[m.subject] = self._acquire_static_inputs(
                    m, dep, eval_snap.use.inputs, security_override=effective_security
                )
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc, output)

        current_fields = tuple(
            sorted(set(dep.current_fields) | ({"last"} if "return_pct" in dep.position_fields else set()))
        )
        need_field_set = frozenset(current_fields)
        self._fetch_quotes_batch(
            (m for m in rows if m.subject not in member_problems),
            current_fields,
            snap.use.formula_id,
            security_override=effective_security,
        )
        for m in rows:
            if m.subject in member_problems:
                continue
            try:
                attached = self._attach_live_inputs(
                    m, fixed[m.subject], dep, need_field_set, security_override=effective_security
                )
                if parameter_values and m.subject in parameter_values:
                    attached = replace(attached, parameter_values=parameter_values[m.subject])
                fixed[m.subject] = attached
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc, output)

        has_dynamic = bool(dep.dynamic_parameters or parameter_values)
        outcomes: dict[Subject, _LeafResult] = {}
        for m in rows:
            sub = m.subject
            resolved = self.resolved_member(m)
            if sub in member_problems:
                outcomes[sub] = _LeafResult(resolved, problem=member_problems[sub])
                continue
            proof = self.member_evidence[sub]
            self._check_deadline(min(self.evidence.deadline, proof.deadline))
            i = fixed[sub]
            if has_dynamic:
                try:
                    if output is None:
                        val: bool | float = self.service.formulas.matches(eval_snap, i)
                    else:
                        val = float(self.service.formulas.evaluate(eval_snap, i)[output])
                except Rejected as exc:
                    outcomes[sub] = _LeafResult(resolved, problem=self._classify_eval_error(snap, sub, exc, output))
                    continue
                if output is None:
                    assert isinstance(val, bool)
                    outcomes[sub] = _LeafResult(resolved, value=val)
                else:
                    next_outputs = m.outputs.copy()
                    snap_outputs = dict(next_outputs.get(snap.snapshot_id, {}))
                    snap_outputs[output] = float(val)
                    next_outputs[snap.snapshot_id] = snap_outputs
                    outcomes[sub] = _LeafResult(replace(resolved, outputs=next_outputs), value=float(val))
                continue
            key = self._value_cache_key(eval_snap, output, sub, i)
            try:
                if output is None:
                    cached_sig = self._cached_signal(eval_snap, sub, i, key)
                    outcomes[sub] = _LeafResult(resolved, value=cached_sig)
                else:
                    out_map = self._cached_outputs(eval_snap, sub, i, ((output, key),))
                    num = float(out_map[output])
                    next_outputs = m.outputs.copy()
                    snap_outputs = dict(next_outputs.get(snap.snapshot_id, {}))
                    snap_outputs[output] = num
                    next_outputs[snap.snapshot_id] = snap_outputs
                    outcomes[sub] = _LeafResult(replace(resolved, outputs=next_outputs), value=num)
            except Rejected as exc:
                outcomes[sub] = _LeafResult(resolved, problem=self._classify_eval_error(snap, sub, exc, output))
        return outcomes

    def _cached_signal(self, eval_snap: FormulaSnapshot, subject: Subject, inputs: FormulaInputs, key: tuple) -> bool:
        return self.round_cache.get_or_compute_signal(key, lambda: self.service.formulas.matches(eval_snap, inputs))

    def _cached_outputs(
        self,
        eval_snap: FormulaSnapshot,
        subject: Subject,
        inputs: FormulaInputs,
        out_keys: Sequence[tuple[str, tuple]],
    ) -> dict[str, float]:
        return self.round_cache.get_or_compute_outputs(
            out_keys,
            lambda: self.service.formulas.evaluate(eval_snap, inputs),
            lambda out_name: self._value_cache_key(eval_snap, out_name, subject, inputs),
        )

    def evaluate_formula_multi(
        self,
        rows: list[Member],
        snap: FormulaSnapshot,
        *,
        security_override: Security | None = None,
        parameter_values: Mapping[Subject, dict[str, float | Problem]] | None = None,
    ) -> dict[Subject, tuple[Member, dict[str, float] | None, Problem | None]]:
        """
        对多输出公式在共享参数、行情与输入规范下一次性求值全部选定输出。
        """
        if not rows:
            return {}
        effective_security = security_override or snap.use.security
        eval_snap = (
            replace(snap, use=replace(snap.use, security=effective_security))
            if effective_security != snap.use.security
            else snap
        )
        dep = self._get_dependencies(eval_snap)
        member_problems: dict[Subject, Problem] = {}
        fixed: dict[Subject, FormulaInputs] = {}
        self._fetch_facts_batch(rows, dep.fact_fields, snap.use.formula_id, security_override=effective_security)
        for m in rows:
            try:
                fixed[m.subject] = self._acquire_static_inputs(
                    m, dep, eval_snap.use.inputs, security_override=effective_security
                )
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc)
        current_fields = tuple(
            sorted(set(dep.current_fields) | ({"last"} if "return_pct" in dep.position_fields else set()))
        )
        need_field_set = frozenset(current_fields)
        self._fetch_quotes_batch(
            (m for m in rows if m.subject not in member_problems),
            current_fields,
            snap.use.formula_id,
            security_override=effective_security,
        )
        for m in rows:
            if m.subject in member_problems:
                continue
            try:
                attached = self._attach_live_inputs(
                    m, fixed[m.subject], dep, need_field_set, security_override=effective_security
                )
                if parameter_values and m.subject in parameter_values:
                    attached = replace(attached, parameter_values=parameter_values[m.subject])
                fixed[m.subject] = attached
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc)
        has_dynamic = bool(dep.dynamic_parameters or parameter_values)
        outcomes: dict[Subject, tuple[Member, dict[str, float] | None, Problem | None]] = {}
        for m in rows:
            sub = m.subject
            resolved = self.resolved_member(m)
            if sub in member_problems:
                outcomes[sub] = (resolved, None, member_problems[sub])
                continue
            proof = self.member_evidence[sub]
            self._check_deadline(min(self.evidence.deadline, proof.deadline))
            inputs_sub = fixed[sub]
            try:
                if has_dynamic:
                    computed_map = {
                        k: float(v) for k, v in self.service.formulas.evaluate(eval_snap, inputs_sub).items()
                    }
                else:
                    out_keys = [
                        (out_name, self._value_cache_key(eval_snap, out_name, sub, inputs_sub))
                        for out_name in eval_snap.use.outputs
                    ]
                    computed_map = self._cached_outputs(eval_snap, sub, inputs_sub, out_keys)
            except Rejected as exc:
                outcomes[sub] = (resolved, None, self._classify_eval_error(snap, sub, exc))
                continue
            next_outputs = m.outputs.copy()
            next_outputs[snap.snapshot_id] = computed_map
            outcomes[sub] = (replace(resolved, outputs=next_outputs), computed_map, None)
        return outcomes

    def _check_deadline(self, deadline: datetime) -> None:
        self.check()
        if self.service.clock.now() >= deadline:
            raise Rejected(Problem("expired", "固定输入在计算前已过期"))

    def _acquire_static_batch_inputs(
        self, rows: list[Member], active: list[FormulaSnapshot], fixed: dict[tuple[str, Subject], FormulaInputs]
    ) -> None:
        for snap in active:
            dep = self.dependencies[snap.snapshot_id]
            pending = [m for m in rows if m.subject not in self.skipped]
            self._fetch_facts_batch(pending, dep.fact_fields, snap.use.formula_id)
            for m in pending:
                try:
                    fixed[snap.snapshot_id, m.subject] = self._acquire_static_inputs(m, dep, snap.use.inputs)
                except Rejected as exc:
                    self._reject_member(snap, m, exc)

    def _acquire_live_batch_inputs(
        self, rows: list[Member], active: list[FormulaSnapshot], fixed: dict[tuple[str, Subject], FormulaInputs]
    ) -> frozenset[str]:
        active_deps = [self.dependencies[snap.snapshot_id] for snap in active]
        current_fields = tuple(
            sorted(
                {field for dep in active_deps for field in dep.current_fields}
                | ({"last"} if any("return_pct" in dep.position_fields for dep in active_deps) else set())
            )
        )
        need_field_set = frozenset(current_fields)
        if current_fields:
            quote_snapshot = next(
                snap
                for snap in active
                if self.dependencies[snap.snapshot_id].current_fields
                or "return_pct" in self.dependencies[snap.snapshot_id].position_fields
            )
            self._fetch_quotes_batch(
                (m for m in rows if m.subject not in self.skipped), current_fields, quote_snapshot.use.formula_id
            )
        for snap in active:
            dep = self.dependencies[snap.snapshot_id]
            for m in rows:
                if m.subject in self.skipped:
                    continue
                try:
                    fixed[snap.snapshot_id, m.subject] = self._attach_live_inputs(
                        m, fixed[snap.snapshot_id, m.subject], dep, need_field_set
                    )
                except Rejected as exc:
                    self._reject_member(snap, m, exc)
        return need_field_set

    def run_snapshots(self, rows: list[Member], active: list[FormulaSnapshot]) -> list[Member]:
        """
        对当前待判成员按批次拉取所需输入并计算指定公式快照，返回未发生不可计算错误的更新后成员列表。
        """
        if not rows:
            return []
        if not active:
            return [self.resolved_member(m) for m in rows if m.subject not in self.skipped]

        for snap in active:
            if snap.snapshot_id not in self.dependencies:
                self.dependencies[snap.snapshot_id] = self._get_dependencies(snap)

        fixed: dict[tuple[str, Subject], FormulaInputs] = {}
        self._acquire_static_batch_inputs(rows, active, fixed)
        self._acquire_live_batch_inputs(rows, active, fixed)

        result: list[Member] = []
        for m in rows:
            if m.subject in self.skipped:
                continue
            proof = self.member_evidence[m.subject]
            member_deadline = min(self.evidence.deadline, proof.deadline)
            outputs = m.outputs.copy()
            for snap in active:
                self._check_deadline(member_deadline)
                i = fixed[snap.snapshot_id, m.subject]
                if not snap.use.outputs:
                    key = self._value_cache_key(snap, None, m.subject, i)
                    try:
                        self._cached_signal(snap, m.subject, i, key)
                    except Rejected as exc:
                        problem = self._classify_eval_error(snap, m.subject, exc)
                        self.skipped[m.subject] = replace(m, outputs=outputs, problem=problem)
                        break
                else:
                    out_keys = [
                        (out_name, self._value_cache_key(snap, out_name, m.subject, i)) for out_name in snap.use.outputs
                    ]
                    try:
                        outputs[snap.snapshot_id] = self._cached_outputs(snap, m.subject, i, out_keys)
                    except Rejected as exc:
                        default_out = snap.use.outputs[0] if len(snap.use.outputs) == 1 else None
                        problem = self._classify_eval_error(snap, m.subject, exc, default_out)
                        self.skipped[m.subject] = replace(m, outputs=outputs, problem=problem)
                        break
            if m.subject not in self.skipped:
                result.append(replace(self.resolved_member(m), outputs=outputs))
        return result

    def finalize_evidence(self, valid_subjects: Iterable[Subject]) -> None:
        """
        仅将最终有效计算成员的输入依据并入节点证据，避免不可计算成员的旧报价误缩短有效成员期限。
        """
        for sub in valid_subjects:
            proof = self.member_evidence[sub]
            self.evidence.merge(proof)
        self._check_deadline(self.evidence.deadline)


@dataclass(frozen=True)
class _OperandResult:
    member: Member
    value: float | None = None
    problem: Problem | None = None
    data_backed: bool = False
    stat_summary: SetStatSummary | None = None


@dataclass(frozen=True)
class _ComparisonOutcome:
    member: Member
    status: ConditionStatus
    measurement: ComparisonMeasurement
    problem: Problem | None = None
    data_backed: bool = False


def _lookup_computed_value(
    member: Member,
    name: str,
    source_node_id: str | None,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> ComputedValue | None:
    if source_node_id is None:
        local = local_computed.get(member.subject, {}).get(name)
        if local is not None:
            return local
    matches = [
        cv
        for cv in member.computed_fields
        if cv.name == name and (source_node_id is None or cv.source_node_id == source_node_id)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        return ComputedValue(
            source_node_id="",
            source_node_name="",
            name=name,
            value=None,
            problem=Problem("invalid", f"计算字段「{name}」存在多个来源，请指定来源节点", field=name),
        )
    return None


def _member_expression_variables(
    member: Member,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
    now: datetime,
) -> dict[str, float | Problem]:
    variables: dict[str, float | Problem] = {}
    name_counts: dict[str, int] = {}
    for cv in member.computed_fields:
        name_counts[cv.name] = name_counts.get(cv.name, 0) + 1
    for cv in member.computed_fields:
        if name_counts[cv.name] == 1:
            if cv.problem is not None:
                variables[cv.name] = cv.problem
            elif cv.value is not None:
                variables[cv.name] = cv.value
    for name, cv in local_computed.get(member.subject, {}).items():
        if cv.problem is not None:
            variables[name] = cv.problem
        elif cv.value is not None:
            variables[name] = cv.value
    if member.strategy_hit_count is not None:
        variables["来源策略命中数"] = float(member.strategy_hit_count)
    if member.watchlist_snapshot is not None:
        wm = member.watchlist_snapshot
        if wm.entry_price is not None:
            variables["入池价格"] = float(wm.entry_price)
        else:
            variables["入池价格"] = wm.entry_price_problem or Problem(
                "missing_input", "入池时缺少有效报价", subject=member.subject, field="entry_price"
            )
        if wm.entry_rank is not None:
            variables["入池名次"] = float(wm.entry_rank)
        if wm.entry_score is not None:
            variables["入池评分"] = wm.entry_score
        variables["入池天数"] = float(
            max(0, (now.astimezone(BEIJING).date() - wm.entered_at.astimezone(BEIJING).date()).days)
        )
        variables["入池经过秒数"] = max(0.0, (now - wm.entered_at).total_seconds())
        for sf in wm.snapshot_fields:
            if sf.name not in variables:
                if sf.problem is not None:
                    variables[sf.name] = sf.problem
                elif sf.value is not None:
                    variables[sf.name] = sf.value
    if member.order_event is not None:
        oe = member.order_event
        if oe.fill_price is not None:
            variables["本笔成交价"] = float(oe.fill_price)
        if oe.fill_shares is not None:
            variables["本笔成交股数"] = float(oe.fill_shares)
        if oe.cumulative_filled_shares is not None:
            variables["累计成交股数"] = float(oe.cumulative_filled_shares)
        if oe.cumulative_filled_amount is not None:
            variables["累计成交金额"] = float(oe.cumulative_filled_amount)
    if member.unit_risk_event is not None:
        ur = member.unit_risk_event
        variables["原交易模式"] = float(TRADING_MODE_STRICTNESS[ur.previous_trading_mode])
        variables["新交易模式"] = float(TRADING_MODE_STRICTNESS[ur.new_trading_mode])
        variables["原总仓位上限"] = float(ur.previous_total_position_pct)
        variables["新总仓位上限"] = float(ur.new_total_position_pct)
        if ur.current_total_position_pct is not None:
            variables["事件当前总仓位"] = float(ur.current_total_position_pct)
        if ur.overweight_pct is not None:
            variables["事件超仓比例"] = float(ur.overweight_pct)
        if ur.overweight_amount is not None:
            variables["超仓金额"] = float(ur.overweight_amount)
    if member.rank is not None:
        variables["排序名次"] = float(member.rank)
    if member.score is not None:
        variables["排序得分"] = float(member.score)
    holding = member.holdings[0] if len(member.holdings) == 1 else None
    if holding is not None:
        variables["持仓股数"] = float(holding.shares)
        variables["可卖股数"] = float(holding.sellable_shares)
    elif member.shares is not None:
        variables["持仓股数"] = float(member.shares)
    return variables


def _resolve_dynamic_params(
    use: FormulaUse,
    members: list[Member],
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> tuple[dict[Subject, dict[str, float | Problem]], dict[Subject, Member]]:
    current_members = {m.subject: m for m in members}
    param_values: dict[Subject, dict[str, float | Problem]] = {m.subject: {} for m in members}
    for param_name, raw in use.parameters.items():
        if isinstance(raw, ConstantValue):
            continue
        evaluated = _evaluate_operand(
            raw,
            [current_members[m.subject] for m in members],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        for m in members:
            res = evaluated[m.subject]
            current_members[m.subject] = res.member
            if res.problem is not None:
                param_values[m.subject][param_name] = res.problem
            elif res.value is not None:
                param_values[m.subject][param_name] = res.value
    return param_values, current_members


def _apply_missing_fallback(
    fallback: ValueSpec | None,
    out: dict[Subject, _OperandResult],
    members: list[Member],
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
    fallback_codes: frozenset[str] = frozenset({"missing_input"}),
) -> dict[Subject, _OperandResult]:
    if fallback is None:
        return out
    missing_members = [
        res.member
        for m in members
        if (res := out[m.subject]).problem is not None and res.problem.code in fallback_codes
    ]
    if not missing_members:
        return out
    fb_map = _evaluate_operand(
        fallback,
        missing_members,
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
        local_computed=local_computed,
    )
    for m in missing_members:
        prev = out[m.subject]
        fb = fb_map[m.subject]
        out[m.subject] = replace(fb, stat_summary=prev.stat_summary) if prev.stat_summary is not None else fb
    return out


def _evaluate_field_ref(
    op: FieldRefValue,
    members: list[Member],
    evaluator: _BatchEvaluator,
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, _OperandResult]:
    out: dict[Subject, _OperandResult] = {}
    if op.namespace == "source":
        for m in members:
            updated = evaluator.resolved_member(m)
            val = m.strategy_hit_count
            if val is None:
                prob = Problem(
                    "missing_input",
                    "缺少完整来源策略快照，无法计算来源策略命中数",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            else:
                out[m.subject] = _OperandResult(updated, value=float(val), data_backed=True)
        return out

    if op.namespace == "watchlist":
        now = evaluator.service.clock.now()
        for m in members:
            updated = evaluator.resolved_member(m)
            wm = m.watchlist_snapshot
            if wm is None:
                prob = Problem(
                    "missing_input",
                    "当前股票缺少股票池入池快照",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                continue
            if op.field == "entry_price":
                if wm.entry_price is None:
                    prob = (
                        replace(wm.entry_price_problem, node_id=evaluator.node_id, subject=m.subject, field=op.field)
                        if wm.entry_price_problem is not None
                        else Problem(
                            "missing_input",
                            "入池时缺少有效报价",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=op.field,
                        )
                    )
                    out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                else:
                    out[m.subject] = _OperandResult(updated, value=float(wm.entry_price), data_backed=True)
            elif op.field == "entry_rank":
                if wm.entry_rank is None:
                    prob = Problem(
                        "missing_input",
                        "入池快照未记录名次",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    )
                    out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                else:
                    out[m.subject] = _OperandResult(updated, value=float(wm.entry_rank), data_backed=True)
            elif op.field == "entry_score":
                if wm.entry_score is None:
                    prob = Problem(
                        "missing_input",
                        "入池快照未记录评分",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    )
                    out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                else:
                    out[m.subject] = _OperandResult(updated, value=wm.entry_score, data_backed=True)
            elif op.field == "days_in_watchlist":
                days = max(0, (now.astimezone(BEIJING).date() - wm.entered_at.astimezone(BEIJING).date()).days)
                out[m.subject] = _OperandResult(updated, value=float(days), data_backed=True)
            elif op.field == "elapsed_seconds_in_watchlist":
                elapsed = max(0.0, (now - wm.entered_at).total_seconds())
                out[m.subject] = _OperandResult(updated, value=elapsed, data_backed=True)
            else:
                prob = Problem(
                    "invalid",
                    f"不支持的股票池字段 {op.field}",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
        return out

    if op.namespace == "event":
        for m in members:
            updated = evaluator.resolved_member(m)
            if op.field in ORDER_EVENT_FIELDS_BY_NAME:
                oe = m.order_event
                if oe is None:
                    prob = Problem(
                        "missing_input",
                        "当前股票缺少委托事件事实",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    )
                    out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                    continue
                val_map: dict[str, tuple[Decimal | int | None, str]] = {
                    "fill_price": (oe.fill_price, "当前委托事件缺少本笔成交价"),
                    "fill_shares": (oe.fill_shares, "当前委托事件缺少本笔成交股数"),
                    "cumulative_filled_shares": (oe.cumulative_filled_shares, "当前委托事件缺少累计成交股数"),
                    "cumulative_filled_amount": (oe.cumulative_filled_amount, "当前委托事件缺少累计成交金额"),
                }
                raw_val, missing_msg = val_map[op.field]
                if raw_val is None:
                    prob = Problem(
                        "missing_input",
                        missing_msg,
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    )
                    out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                else:
                    out[m.subject] = _OperandResult(updated, value=float(raw_val), data_backed=True)
                continue
            if op.field in UNIT_RISK_EVENT_FIELDS_BY_NAME:
                ur = m.unit_risk_event
                if ur is None:
                    prob = Problem(
                        "missing_input",
                        "当前成员缺少单元风控变化事件事实",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    )
                    out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                    continue
                ur_map: dict[str, tuple[Decimal | int | None, str]] = {
                    "previous_trading_mode": (
                        TRADING_MODE_STRICTNESS[ur.previous_trading_mode],
                        "当前风控事件缺少原交易模式",
                    ),
                    "new_trading_mode": (
                        TRADING_MODE_STRICTNESS[ur.new_trading_mode],
                        "当前风控事件缺少新交易模式",
                    ),
                    "previous_total_position_pct": (
                        ur.previous_total_position_pct,
                        "当前风控事件缺少原总仓位上限",
                    ),
                    "new_total_position_pct": (
                        ur.new_total_position_pct,
                        "当前风控事件缺少新总仓位上限",
                    ),
                    "current_total_position_pct": (
                        ur.current_total_position_pct,
                        "当前风控事件缺少单元当前总仓位（可能缺持仓估值）",
                    ),
                    "overweight_pct": (
                        ur.overweight_pct,
                        "当前风控事件缺少超仓比例（可能缺持仓估值）",
                    ),
                    "overweight_amount": (
                        ur.overweight_amount,
                        "当前风控事件缺少超仓金额（可能缺持仓估值）",
                    ),
                }
                raw_val, missing_msg = ur_map[op.field]
                if raw_val is None:
                    prob = Problem(
                        "missing_input",
                        missing_msg,
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    )
                    out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                else:
                    out[m.subject] = _OperandResult(updated, value=float(raw_val), data_backed=True)
                continue
            prob = Problem(
                "invalid",
                f"不支持的事件字段 {op.field}",
                node_id=evaluator.node_id,
                subject=m.subject,
                field=op.field,
            )
            out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
        return out

    if op.namespace == "watchlist_field":
        for m in members:
            updated = evaluator.resolved_member(m)
            wm = m.watchlist_snapshot
            if wm is None:
                prob = Problem(
                    "missing_input",
                    "当前股票缺少股票池入池快照",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
                continue
            sf = next((item for item in wm.snapshot_fields if item.name == op.field), None)
            if sf is None:
                prob = Problem(
                    "missing_input",
                    f"入池快照缺少字段「{op.field}」",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            elif sf.problem is not None:
                out[m.subject] = _OperandResult(
                    updated,
                    problem=replace(sf.problem, node_id=evaluator.node_id, subject=m.subject, field=op.field),
                    data_backed=False,
                )
            elif sf.value is None:
                prob = Problem(
                    "missing_input",
                    f"入池快照字段「{op.field}」不可计算",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            else:
                out[m.subject] = _OperandResult(updated, value=sf.value, data_backed=True)
        return out

    if op.namespace == "sort":
        for m in members:
            updated = evaluator.resolved_member(m)
            val = m.rank if op.field == "rank" else m.score
            if val is None:
                prob = Problem(
                    "missing_input", "缺少排序依据", node_id=evaluator.node_id, subject=m.subject, field=op.field
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            else:
                out[m.subject] = _OperandResult(updated, value=float(val), data_backed=rank_data_backed)
        return out

    if op.namespace == "computed":
        for m in members:
            updated = evaluator.resolved_member(m)
            cv = _lookup_computed_value(m, op.field, op.source_node_id, local_computed)
            if cv is None:
                prob = Problem(
                    "missing_input",
                    f"缺少计算字段「{op.field}」",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            elif cv.problem is not None:
                out[m.subject] = _OperandResult(updated, problem=cv.problem, data_backed=False)
            elif cv.value is None or not math.isfinite(cv.value):
                prob = Problem(
                    "missing_input",
                    f"计算字段「{op.field}」无效",
                    node_id=evaluator.node_id,
                    subject=m.subject,
                    field=op.field,
                )
                out[m.subject] = _OperandResult(updated, problem=prob, data_backed=False)
            else:
                out[m.subject] = _OperandResult(updated, value=float(cv.value), data_backed=True)
        return out

    if op.namespace == "market_breadth":
        spec = MARKET_BREADTH_FIELDS_BY_NAME.get(op.field)
        if spec is None:
            raise Rejected(
                Problem("invalid", f"不支持的市场广度字段 {op.field}", node_id=evaluator.node_id, field=op.field)
            )
        use_closed = op.input_spec is not None and not op.input_spec.include_in_progress
        breadth_record: MarketBreadth | None = None
        if use_closed:
            cutoff = closed_session_cutoff(evaluator.now.astimezone(BEIJING))
            closed_days = evaluator.service.market.previous_trading_days(cutoff, 1)
            hist = evaluator.round_cache.get_market_breadth_history(
                closed_days,
                lambda: evaluator.service.market.market_breadth_history(
                    closed_days, evaluator.now, evaluator.evidence.deadline
                ),
            )
            breadth_record = next((item for item in hist.records if item.trading_date == closed_days[0]), None)
            stamp_to_add = hist.stamp
            ttl_to_add: int | None = None
        else:
            breadth_record = evaluator.round_cache.get_market_breadth(
                lambda: evaluator.service.market.market_breadth(evaluator.evidence.deadline)
            )
            stamp_to_add = breadth_record.stamp
            ttl_to_add = evaluator.ttl
        for m in members:
            updated = evaluator.resolved_member(m)
            if breadth_record is None:
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"市场广度字段 {spec.label} 缺失",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    ),
                )
                continue
            field_problem = next((p for p in breadth_record.problems if p.field == op.field), None)
            if field_problem is not None:
                if field_problem.code not in _MEMBER_EVAL_ERROR_CODES:
                    raise Rejected(replace(field_problem, node_id=evaluator.node_id, subject=m.subject, field=op.field))
                out[m.subject] = _OperandResult(
                    updated,
                    problem=replace(field_problem, node_id=evaluator.node_id, subject=m.subject, field=op.field),
                )
                continue
            v = getattr(breadth_record, op.field)
            if v is None or not math.isfinite(v):
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"市场广度字段 {spec.label} 缺失",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    ),
                )
                continue
            proof = evaluator.member_evidence[m.subject]
            proof.add(stamp_to_add, ttl_to_add)
            out[m.subject] = _OperandResult(updated, value=float(v), data_backed=True)
        return out

    if op.namespace == "market":
        spec = MARKET_FIELDS_BY_NAME.get(op.field)
        if spec is None:
            raise Rejected(
                Problem("invalid", f"不支持的行情字段 {op.field}", node_id=evaluator.node_id, field=op.field)
            )
        if spec.history_field is not None:
            hf = spec.history_field
            input_spec = op.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC
            for m in members:
                updated = evaluator.resolved_member(m)
                sec = op.security or m.security
                try:
                    history = evaluator._get_history(sec, input_spec, m)
                except Rejected as exc:
                    if exc.problem.code in _MEMBER_EVAL_ERROR_CODES or (
                        exc.problem.code == "expired" and exc.problem.subject in (m.subject, sec)
                    ):
                        out[m.subject] = _OperandResult(
                            updated,
                            problem=replace(exc.problem, node_id=evaluator.node_id, subject=m.subject, field=hf),
                        )
                        continue
                    raise Rejected(
                        replace(exc.problem, node_id=evaluator.node_id, subject=m.subject, field=hf)
                    ) from exc
                if not history.bars:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "history_short",
                            "历史 K 线为空",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=hf,
                        ),
                    )
                    continue
                if not input_spec.include_in_progress and any(not b.complete for b in history.bars):
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input",
                            "窗口中存在未完成的 K 线",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=hf,
                        ),
                    )
                    continue
                v = getattr(history.bars[-1], hf)
                if v is None or not math.isfinite(v):
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input",
                            f"历史行情字段 {spec.label} 缺失",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=hf,
                        ),
                    )
                    continue
                proof = evaluator.member_evidence[m.subject]
                proof.add(history.stamp, evaluator.ttl if any(not b.complete for b in history.bars) else None)
                out[m.subject] = _OperandResult(updated, value=float(v), data_backed=True)
            return out
        if spec.quote_field is not None:
            qf = spec.quote_field
            evaluator._fetch_quotes_batch(members, (qf,), security_override=op.security)
            need_set = frozenset((qf,))
            for m in members:
                updated = evaluator.resolved_member(m)
                sec = op.security or m.security
                raw = evaluator._lookup_quote(sec, need_set)
                if raw is None:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input", "行情字段缺失", node_id=evaluator.node_id, subject=m.subject, field=qf
                        ),
                    )
                    continue
                if isinstance(raw, Problem):
                    if raw.code not in _MEMBER_EVAL_ERROR_CODES:
                        raise Rejected(replace(raw, node_id=evaluator.node_id, subject=m.subject, field=qf))
                    out[m.subject] = _OperandResult(
                        updated, problem=replace(raw, node_id=evaluator.node_id, subject=m.subject, field=qf)
                    )
                    continue
                field_problem = next((p for p in raw.problems if p.field == qf), None)
                if field_problem is not None:
                    if field_problem.code not in _MEMBER_EVAL_ERROR_CODES:
                        raise Rejected(replace(field_problem, node_id=evaluator.node_id, subject=m.subject, field=qf))
                    out[m.subject] = _OperandResult(
                        updated, problem=replace(field_problem, node_id=evaluator.node_id, subject=m.subject, field=qf)
                    )
                    continue
                proof = evaluator.member_evidence[m.subject]
                proof.add(raw.stamp, evaluator.ttl if qf in _LIVE_QUOTE_FIELDS else None)
                if qf == "main_net_inflow":
                    if raw.flow_stamp is None or raw.flow_stamp.trading_date != raw.stamp.trading_date:
                        out[m.subject] = _OperandResult(
                            updated,
                            problem=Problem(
                                "missing_input",
                                "主力净流入缺失",
                                node_id=evaluator.node_id,
                                subject=m.subject,
                                field=qf,
                            ),
                        )
                        continue
                    proof.add(raw.flow_stamp, evaluator.ttl)
                v = getattr(raw, qf)
                if v is None or not math.isfinite(v):
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input",
                            f"行情字段 {spec.label} 缺失",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=qf,
                        ),
                    )
                    continue
                val = float(v / 100) if qf == "change_pct" else float(v)
                out[m.subject] = _OperandResult(updated, value=val, data_backed=True)
            return out
        assert spec.fact_field is not None
        ff = spec.fact_field
        evaluator._fetch_facts_batch(members, (ff,), security_override=op.security)
        need_set = frozenset((ff,))
        for m in members:
            updated = evaluator.resolved_member(m)
            sec = op.security or m.security
            raw = evaluator._lookup_facts(sec, need_set)
            if raw is None or isinstance(raw, Problem):
                prob = raw if isinstance(raw, Problem) else Problem("missing_input", "行情事实缺失", field=ff)
                if prob.code not in _MEMBER_EVAL_ERROR_CODES:
                    raise Rejected(replace(prob, node_id=evaluator.node_id, subject=m.subject, field=ff))
                out[m.subject] = _OperandResult(
                    updated, problem=replace(prob, node_id=evaluator.node_id, subject=m.subject, field=ff)
                )
                continue
            proof = evaluator.member_evidence[m.subject]
            proof.add(raw.stamp)
            if raw.finance_stamp is not None:
                proof.add(raw.finance_stamp)
            if ff == "listing_date":
                if (
                    raw.listing_date is None
                    or raw.finance_stamp is None
                    or raw.listing_date > raw.finance_stamp.trading_date
                ):
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input", "上市日期缺失", node_id=evaluator.node_id, subject=m.subject, field=ff
                        ),
                    )
                    continue
                out[m.subject] = _OperandResult(
                    updated, value=float((raw.finance_stamp.trading_date - raw.listing_date).days), data_backed=True
                )
            else:
                shares = getattr(raw, ff)
                if shares is None or not math.isfinite(shares) or shares <= 0:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input", f"{spec.label}缺失", node_id=evaluator.node_id, subject=m.subject, field=ff
                        ),
                    )
                    continue
                out[m.subject] = _OperandResult(updated, value=float(shares), data_backed=True)
        return out

    if op.namespace == "unit":
        if op.field not in UNIT_FIELDS_BY_NAME:
            raise Rejected(
                Problem("invalid", f"不支持的单元字段 {op.field}", node_id=evaluator.node_id, field=op.field)
            )
        for m in members:
            updated = evaluator.resolved_member(m)
            pos_key = (
                PositionKey(op.unit_id, m.security) if op.unit_scope == "fixed" and op.unit_id else _position_subject(m)
            )
            if pos_key is None:
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        "缺少明确交易单元归属",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    ),
                )
                continue
            proof = evaluator.member_evidence[m.subject]
            unit = evaluator._get_unit(pos_key.unit_id, proof)
            if unit is None:
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"交易单元 {pos_key.unit_id} 不存在",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    ),
                )
                continue
            if op.field == "available_cash":
                out[m.subject] = _OperandResult(
                    updated, value=float(max(Decimal(0), unit.cash - unit.reserved_cash)), data_backed=True
                )
            elif op.field == "holding_count":
                positions = evaluator._get_unit_positions(unit.unit_id, proof)
                out[m.subject] = _OperandResult(updated, value=float(len(positions)), data_backed=True)
            elif op.field == "remaining_holding_quota":
                rem = max(0, unit.config.max_holdings - unit.occupied_holding_quota)
                out[m.subject] = _OperandResult(updated, value=float(rem), data_backed=True)
            else:
                val_dec, prob = evaluator._compute_unit_risk_field(unit, op.field, proof)
                if prob is not None or val_dec is None:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=replace(prob, subject=m.subject, field=op.field)
                        if prob is not None
                        else Problem(
                            "missing_input",
                            f"无法计算单元字段 {op.field}",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=op.field,
                        ),
                    )
                else:
                    out[m.subject] = _OperandResult(updated, value=float(val_dec), data_backed=True)
        return out

    if op.namespace == "position":
        if op.field not in POSITION_FIELDS_BY_NAME:
            raise Rejected(
                Problem("invalid", f"不支持的持仓字段 {op.field}", node_id=evaluator.node_id, field=op.field)
            )
        if op.field in ("return_pct", "position_pct"):
            evaluator._fetch_quotes_batch(members, ("last",))
        for m in members:
            updated = evaluator.resolved_member(m)
            pos_key = (
                PositionKey(op.unit_id, m.security) if op.unit_scope == "fixed" and op.unit_id else _position_subject(m)
            )
            if pos_key is None:
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        "缺少明确持仓归属",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    ),
                )
                continue
            proof = evaluator.member_evidence[m.subject]
            if op.field == "day_start_shares":
                baseline = evaluator._get_unit_day_start(pos_key.unit_id, proof)
                out[m.subject] = _OperandResult(updated, value=float(baseline.get(m.security, 0)), data_backed=True)
                continue
            unit_positions = evaluator._get_unit_positions(pos_key.unit_id, proof)
            pos = unit_positions.get(m.security)
            if op.field == "shares":
                out[m.subject] = _OperandResult(
                    updated, value=float(pos.shares if pos is not None else 0), data_backed=True
                )
                continue
            if op.field == "sellable_shares":
                out[m.subject] = _OperandResult(
                    updated, value=float(pos.sellable_shares if pos is not None else 0), data_backed=True
                )
                continue
            if op.field == "position_pct":
                _mv, total_assets, prob = evaluator._compute_unit_valuation(pos_key.unit_id, proof)
                if prob is not None or total_assets is None or total_assets <= 0:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=replace(prob, subject=m.subject, field=op.field)
                        if prob is not None
                        else Problem(
                            "division_by_zero" if total_assets is not None else "missing_input",
                            "单元总资产无效或为零，无法计算持仓占比",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=op.field,
                        ),
                    )
                    continue
                if pos is None:
                    out[m.subject] = _OperandResult(updated, value=0.0, data_backed=True)
                    continue
                q = evaluator._lookup_quote(m.security, frozenset(("last",)))
                if isinstance(q, Problem):
                    if q.code not in _MEMBER_EVAL_ERROR_CODES:
                        raise Rejected(replace(q, node_id=evaluator.node_id, subject=m.subject, field="last"))
                    out[m.subject] = _OperandResult(updated, problem=q)
                    continue
                if q is None or q.last is None or not q.last.is_finite() or q.last <= 0:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input",
                            "缺少有效最新价，无法计算持仓占比",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=op.field,
                        ),
                    )
                    continue
                proof.add(q.stamp, evaluator.ttl)
                out[m.subject] = _OperandResult(
                    updated, value=float((q.last * pos.shares) / total_assets), data_backed=True
                )
                continue
            if pos is None:
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"交易单元 {pos_key.unit_id} 当前空仓，{op.field} 不可计算",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    ),
                )
                continue
            if op.field == "cost_price":
                out[m.subject] = _OperandResult(updated, value=float(pos.cost_price), data_backed=True)
                continue
            last_price: Decimal | None = None
            if op.field == "return_pct":
                q = evaluator._lookup_quote(m.security, frozenset(("last",)))
                if isinstance(q, Problem):
                    if q.code not in _MEMBER_EVAL_ERROR_CODES:
                        raise Rejected(replace(q, node_id=evaluator.node_id, subject=m.subject, field="last"))
                    out[m.subject] = _OperandResult(updated, problem=q)
                    continue
                if q is None or q.last is None or not q.last.is_finite() or q.last <= 0 or pos.cost_price <= 0:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input", "最新价缺失", node_id=evaluator.node_id, subject=m.subject, field="last"
                        ),
                    )
                    continue
                proof.add(q.stamp, evaluator.ttl)
                out[m.subject] = _OperandResult(updated, value=float(q.last / pos.cost_price - 1), data_backed=True)
                continue
            try:
                ctx = evaluator._get_context(pos_key, last_price, op.field == "held_days", proof)
                if op.field == "holding_high":
                    ctx, peak_stamp = holding_peak(
                        evaluator.service.market, ctx, evaluator.now, evaluator.evidence.deadline
                    )
                    proof.add(peak_stamp, evaluator.ttl)
            except Rejected as exc:
                if exc.problem.code not in _MEMBER_EVAL_ERROR_CODES and exc.problem.code != "expired":
                    raise Rejected(replace(exc.problem, node_id=evaluator.node_id)) from exc
                out[m.subject] = _OperandResult(
                    updated, problem=replace(exc.problem, node_id=evaluator.node_id, subject=m.subject, field=op.field)
                )
                continue
            raw_val = getattr(ctx, op.field)
            if raw_val is None or not math.isfinite(raw_val):
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input", "持仓字段缺失", node_id=evaluator.node_id, subject=m.subject, field=op.field
                    ),
                )
            else:
                out[m.subject] = _OperandResult(updated, value=float(raw_val), data_backed=True)
        return out

    if op.namespace == "trade":
        if op.field not in TRADE_FIELDS_BY_NAME:
            raise Rejected(
                Problem("invalid", f"不支持的交易事实字段 {op.field}", node_id=evaluator.node_id, field=op.field)
            )
        for m in members:
            updated = evaluator.resolved_member(m)
            pos_key = (
                PositionKey(op.unit_id, m.security) if op.unit_scope == "fixed" and op.unit_id else _position_subject(m)
            )
            if pos_key is None:
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        "缺少明确交易单元归属",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    ),
                )
                continue
            proof = evaluator.member_evidence[m.subject]
            unit_fills = evaluator._get_unit_trade_fills(pos_key.unit_id, proof)
            sec_fills = [f for f in unit_fills if f.position.security == m.security and f.shares > 0]
            today_fills = [f for f in sec_fills if f.trading_date == evaluator.day]
            if op.field == "today_buy_shares":
                out[m.subject] = _OperandResult(
                    updated, value=float(sum(f.shares for f in today_fills if f.side == "buy")), data_backed=True
                )
            elif op.field == "today_buy_amount":
                out[m.subject] = _OperandResult(
                    updated,
                    value=float(sum((f.amount for f in today_fills if f.side == "buy"), Decimal(0))),
                    data_backed=True,
                )
            elif op.field == "today_buy_count":
                out[m.subject] = _OperandResult(
                    updated,
                    value=float(len({f.order_id for f in today_fills if f.side == "buy"})),
                    data_backed=True,
                )
            elif op.field == "today_sell_shares":
                out[m.subject] = _OperandResult(
                    updated, value=float(sum(f.shares for f in today_fills if f.side == "sell")), data_backed=True
                )
            elif op.field == "today_sell_amount":
                out[m.subject] = _OperandResult(
                    updated,
                    value=float(sum((f.amount for f in today_fills if f.side == "sell"), Decimal(0))),
                    data_backed=True,
                )
            elif op.field == "today_sell_count":
                out[m.subject] = _OperandResult(
                    updated,
                    value=float(len({f.order_id for f in today_fills if f.side == "sell"})),
                    data_backed=True,
                )
            else:
                target_side = (
                    "buy"
                    if op.field in ("last_buy_price", "last_buy_elapsed_seconds")
                    else "sell"
                    if op.field in ("last_sell_price", "last_sell_elapsed_seconds")
                    else None
                )
                latest = next((f for f in sec_fills if target_side is None or f.side == target_side), None)
                if latest is None:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input",
                            f"交易单元 {pos_key.unit_id} 无对应成交记录，{op.field} 不可计算",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=op.field,
                        ),
                    )
                elif op.field.endswith("_price"):
                    out[m.subject] = _OperandResult(updated, value=float(latest.price), data_backed=True)
                elif latest.filled_at is None:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input",
                            f"最近成交缺少成交时间记录，{op.field} 不可计算",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=op.field,
                        ),
                    )
                else:
                    elapsed = max(0.0, (evaluator.now - latest.filled_at).total_seconds())
                    out[m.subject] = _OperandResult(updated, value=elapsed, data_backed=True)
        return out

    if op.namespace == "open_order":
        if op.field not in OPEN_ORDER_FIELDS_BY_NAME:
            raise Rejected(
                Problem("invalid", f"不支持的在途委托字段 {op.field}", node_id=evaluator.node_id, field=op.field)
            )
        for m in members:
            updated = evaluator.resolved_member(m)
            pos_key = (
                PositionKey(op.unit_id, m.security) if op.unit_scope == "fixed" and op.unit_id else _position_subject(m)
            )
            if pos_key is None:
                out[m.subject] = _OperandResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        "缺少明确交易单元归属",
                        node_id=evaluator.node_id,
                        subject=m.subject,
                        field=op.field,
                    ),
                )
                continue
            proof = evaluator.member_evidence[m.subject]
            unit_orders = evaluator._get_unit_open_orders(pos_key.unit_id, proof)
            sec_orders = [o for o in unit_orders if o.security == m.security]
            if op.field == "inflight_buy_shares":
                out[m.subject] = _OperandResult(
                    updated,
                    value=float(sum(o.remaining_shares for o in sec_orders if o.side == "buy")),
                    data_backed=True,
                )
            elif op.field == "inflight_sell_shares":
                out[m.subject] = _OperandResult(
                    updated,
                    value=float(sum(o.remaining_shares for o in sec_orders if o.side == "sell")),
                    data_backed=True,
                )
            else:
                attached = (
                    next((o for o in m.open_orders if o.unit_id == pos_key.unit_id), None)
                    if op.unit_scope == "current"
                    else None
                )
                active_order = attached if attached is not None else (sec_orders[0] if sec_orders else None)
                if active_order is None:
                    out[m.subject] = _OperandResult(
                        updated,
                        problem=Problem(
                            "missing_input",
                            f"交易单元 {pos_key.unit_id} 当前无在途委托，{op.field} 不可计算",
                            node_id=evaluator.node_id,
                            subject=m.subject,
                            field=op.field,
                        ),
                    )
                elif op.field == "order_price":
                    out[m.subject] = _OperandResult(updated, value=float(active_order.order_price), data_backed=True)
                elif op.field == "order_shares":
                    out[m.subject] = _OperandResult(updated, value=float(active_order.order_shares), data_backed=True)
                elif op.field == "filled_shares":
                    out[m.subject] = _OperandResult(updated, value=float(active_order.filled_shares), data_backed=True)
                else:
                    wait_s = (
                        active_order.wait_seconds
                        if isinstance(active_order, MemberOpenOrder)
                        else max(0.0, (evaluator.now - active_order.submitted_at).total_seconds())
                    )
                    out[m.subject] = _OperandResult(updated, value=wait_s, data_backed=True)
        return out

    raise Rejected(Problem("invalid", f"不支持的字段命名空间 {op.namespace}", node_id=evaluator.node_id))


def _evaluate_expression_value(
    op: ExpressionValue,
    members: list[Member],
    evaluator: _BatchEvaluator,
    *,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, _OperandResult]:
    input_spec = op.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC
    ext_vars: set[str] = set(BUILTIN_EXPRESSION_FIELD_MAP)
    for m in members:
        ext_vars.update(cv.name for cv in m.computed_fields)
        ext_vars.update(local_computed.get(m.subject, ()))
        if m.watchlist_snapshot is not None:
            ext_vars.update(sf.name for sf in m.watchlist_snapshot.snapshot_fields)
    selection = compile_expression(op.text, input_spec, external_variables=ext_vars)
    dep = selection.deps
    member_problems: dict[Subject, Problem] = {}
    fixed: dict[Subject, FormulaInputs] = {}

    evaluator._fetch_facts_batch(members, dep.fact_fields, security_override=op.security)
    for m in members:
        try:
            fixed[m.subject] = evaluator._acquire_static_inputs(m, dep, input_spec, security_override=op.security)
        except Rejected as exc:
            if exc.problem.code not in _MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(exc.problem, node_id=evaluator.node_id)) from exc
            member_problems[m.subject] = replace(exc.problem, node_id=evaluator.node_id, subject=m.subject)

    current_fields = tuple(
        sorted(set(dep.current_fields) | ({"last"} if "return_pct" in dep.position_fields else set()))
    )
    need_field_set = frozenset(current_fields)
    evaluator._fetch_quotes_batch(
        (m for m in members if m.subject not in member_problems),
        current_fields,
        security_override=op.security,
    )
    builtin_var_values: dict[str, dict[Subject, _OperandResult]] = {}
    for var_name in dep.variable_fields:
        mapped = BUILTIN_EXPRESSION_FIELD_MAP.get(var_name)
        if mapped is not None:
            ns, fld = mapped
            builtin_var_values[var_name] = _evaluate_field_ref(
                FieldRefValue(ns, fld),
                [m for m in members if m.subject not in member_problems],
                evaluator,
                rank_data_backed=True,
                local_computed=local_computed,
            )
    for m in members:
        if m.subject in member_problems:
            continue
        try:
            attached = evaluator._attach_live_inputs(
                m, fixed[m.subject], dep, need_field_set, security_override=op.security
            )
            now = evaluator.service.clock.now()
            vars_map = _member_expression_variables(m, local_computed, now)
            for var_name, res_map in builtin_var_values.items():
                res = res_map.get(m.subject)
                if res is None:
                    continue
                if res.problem is not None:
                    vars_map[var_name] = res.problem
                elif res.value is not None:
                    vars_map[var_name] = res.value
            fixed[m.subject] = replace(attached, variables=vars_map)
        except Rejected as exc:
            if exc.problem.code not in _MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(exc.problem, node_id=evaluator.node_id)) from exc
            member_problems[m.subject] = replace(exc.problem, node_id=evaluator.node_id, subject=m.subject)

    out: dict[Subject, _OperandResult] = {}
    for m in members:
        sub = m.subject
        resolved = evaluator.resolved_member(m)
        if sub in member_problems:
            out[sub] = _OperandResult(resolved, problem=member_problems[sub], data_backed=False)
            continue
        proof = evaluator.member_evidence[sub]
        evaluator._check_deadline(min(evaluator.evidence.deadline, proof.deadline))
        try:
            val = evaluate_expression(selection, input_spec, fixed[sub])
        except Rejected as exc:
            if exc.problem.code not in _MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(exc.problem, node_id=evaluator.node_id, subject=sub)) from exc
            out[sub] = _OperandResult(
                resolved, problem=replace(exc.problem, node_id=evaluator.node_id, subject=sub), data_backed=False
            )
            continue
        out[sub] = _OperandResult(resolved, value=float(val), data_backed=not dep.constant_only)
    return out


def _compute_set_stat_slice(
    op: SetStatValue,
    base_rows: tuple[Member, ...],
    latest_by_subject: Mapping[Subject, Member],
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
    label: str,
) -> tuple[SetStatSummary, dict[Subject, _OperandResult], bool]:
    input_total = len(base_rows)
    base_active: list[Member] = []
    upstream_skipped_count = 0
    for m in base_rows:
        if m.problem is not None or m.subject in evaluator.skipped:
            upstream_skipped_count += 1
        else:
            base_active.append(latest_by_subject.get(m.subject, m))

    if op.stat == "count":
        valid_count = len(base_active)
        if input_total == 0:
            val: float | None = 0.0
            prob: Problem | None = None
        elif valid_count == 0:
            val = None
            prob = Problem("missing_input", "当前集合无确定归属成员，成员数不可计算", node_id=evaluator.node_id)
        else:
            val = float(valid_count)
            prob = None
        summary = SetStatSummary(
            stat="count",
            valid_count=valid_count,
            missing_count=upstream_skipped_count,
            input_total=input_total,
            label=label,
            value=val,
            problem=prob,
        )
        return summary, {}, False

    if op.stat in ("match_count", "match_ratio"):
        assert op.condition is not None
        if base_active:
            outcomes = _eval_condition_node(
                op.condition,
                base_active,
                evaluator,
                snapshots,
                rank_data_backed=rank_data_backed,
                local_computed=local_computed,
            )
            matched_count = sum(1 for o in outcomes.values() if o.evaluation.status == "matched")
            not_matched_count = sum(1 for o in outcomes.values() if o.evaluation.status == "not_matched")
            incomp_count = sum(1 for o in outcomes.values() if o.evaluation.status == "not_computable")
            valid_count = matched_count + not_matched_count
            missing_count = upstream_skipped_count + incomp_count
            any_real = any(o.data_backed for o in outcomes.values())
            for sub in outcomes:
                proof = evaluator.member_evidence.get(sub)
                if proof is not None:
                    evaluator.evidence.merge(proof)
        else:
            matched_count = 0
            valid_count = 0
            missing_count = upstream_skipped_count
            any_real = False

        if op.stat == "match_count":
            if input_total == 0:
                val = 0.0
                prob = None
            elif valid_count == 0:
                val = None
                prob = Problem("missing_input", "无有效条件判断样本，条件计数不可计算", node_id=evaluator.node_id)
            else:
                val = float(matched_count)
                prob = None
            summary = SetStatSummary(
                stat="match_count",
                valid_count=valid_count,
                missing_count=missing_count,
                input_total=input_total,
                label=label,
                matched_count=matched_count,
                denominator=None,
                value=val,
                problem=prob,
            )
        else:
            denom = float(valid_count)
            if valid_count == 0:
                val = None
                prob = Problem("division_by_zero", "条件占比分母为 0（无有效判断样本）", node_id=evaluator.node_id)
            else:
                val = matched_count / valid_count
                prob = None
            summary = SetStatSummary(
                stat="match_ratio",
                valid_count=valid_count,
                missing_count=missing_count,
                input_total=input_total,
                label=label,
                matched_count=matched_count,
                denominator=denom,
                value=val,
                problem=prob,
            )
        return summary, {}, any_real

    assert op.target is not None
    target_map: dict[Subject, _OperandResult] = {}
    valid_vals: list[float] = []
    any_real = False
    if base_active:
        target_map = _evaluate_operand(
            op.target,
            base_active,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        for sub, res in target_map.items():
            proof = evaluator.member_evidence.get(sub)
            if proof is not None:
                evaluator.evidence.merge(proof)
            if res.problem is None and res.value is not None and math.isfinite(res.value):
                valid_vals.append(res.value)
                any_real = any_real or res.data_backed
    valid_count = len(valid_vals)
    missing_count = upstream_skipped_count + (len(base_active) - valid_count)

    if valid_count == 0:
        prob = Problem("missing_input", "当前集合无有效数值样本，统计不可计算", node_id=evaluator.node_id)
        summary = SetStatSummary(
            stat=op.stat,
            valid_count=0,
            missing_count=missing_count,
            input_total=input_total,
            label=label,
            denominator=0.0 if op.stat in ("avg", "share_of_sum") else None,
            value=None,
            problem=prob,
        )
        return summary, target_map, False

    total_sum = math.fsum(valid_vals)
    if op.stat == "share_of_sum":
        if not math.isfinite(total_sum) or total_sum == 0.0:
            prob = Problem("division_by_zero", "有效样本总和为 0，个体占比不可计算", node_id=evaluator.node_id)
            summary = SetStatSummary(
                stat="share_of_sum",
                valid_count=valid_count,
                missing_count=missing_count,
                input_total=input_total,
                label=label,
                denominator=0.0,
                value=None,
                problem=prob,
            )
            return summary, target_map, False
        summary = SetStatSummary(
            stat="share_of_sum",
            valid_count=valid_count,
            missing_count=missing_count,
            input_total=input_total,
            label=label,
            denominator=total_sum,
            value=None,
            problem=None,
        )
        return summary, target_map, any_real

    if op.stat == "sum":
        val = total_sum
        denom = None
    elif op.stat == "avg":
        val = total_sum / valid_count
        denom = float(valid_count)
    elif op.stat == "max":
        val = max(valid_vals)
        denom = None
    else:
        val = min(valid_vals)
        denom = None
    summary = SetStatSummary(
        stat=op.stat,
        valid_count=valid_count,
        missing_count=missing_count,
        input_total=input_total,
        label=label,
        denominator=denom,
        value=val,
        problem=None,
    )
    return summary, target_map, any_real


def _evaluate_set_stat(
    op: SetStatValue,
    members: list[Member],
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]] = {},
    stat_label: str = "",
) -> dict[Subject, _OperandResult]:
    stat_key = stat_label or dump(op)
    latest_by_sub = {m.subject: m for m in members}

    if evaluator.per_unit and _value_spec_uses_position(op):
        by_unit: dict[str, list[Member]] = {}
        for m in evaluator.all_rows:
            uid = m.subject.unit_id if isinstance(m.subject, PositionKey) else (m.unit_ids[0] if m.unit_ids else "")
            by_unit.setdefault(uid, []).append(m)
        out: dict[Subject, _OperandResult] = {}
        for uid, unit_rows in by_unit.items():
            unit_label = f"{stat_label}({uid})" if stat_label and uid else (stat_label or uid)
            summary, target_map, any_real = _compute_set_stat_slice(
                op,
                tuple(unit_rows),
                latest_by_sub,
                evaluator,
                snapshots,
                rank_data_backed=rank_data_backed,
                local_computed=local_computed,
                label=unit_label,
            )
            evaluator.record_set_stat(f"{stat_key}:{uid}", summary)
            for m in members:
                m_uid = (
                    m.subject.unit_id if isinstance(m.subject, PositionKey) else (m.unit_ids[0] if m.unit_ids else "")
                )
                if m_uid != uid:
                    continue
                resolved = evaluator.resolved_member(m)
                if summary.problem is not None:
                    out[m.subject] = _OperandResult(
                        resolved, problem=summary.problem, data_backed=False, stat_summary=summary
                    )
                elif op.stat == "share_of_sum":
                    t_res = target_map.get(m.subject)
                    if t_res is None or t_res.problem is not None or t_res.value is None or not summary.denominator:
                        prob = (
                            t_res.problem
                            if t_res is not None and t_res.problem is not None
                            else Problem(
                                "missing_input", "个体目标值缺失", node_id=evaluator.node_id, subject=m.subject
                            )
                        )
                        out[m.subject] = _OperandResult(resolved, problem=prob, data_backed=False, stat_summary=summary)
                    else:
                        out[m.subject] = _OperandResult(
                            resolved,
                            value=t_res.value / summary.denominator,
                            data_backed=t_res.data_backed,
                            stat_summary=summary,
                        )
                else:
                    out[m.subject] = _OperandResult(
                        resolved, value=summary.value, data_backed=any_real, stat_summary=summary
                    )
        return _apply_missing_fallback(
            op.fallback,
            out,
            members,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
            fallback_codes=frozenset({"missing_input", "division_by_zero"}),
        )

    base_rows = evaluator.raw_input_rows if evaluator.per_unit else evaluator.all_rows
    summary, target_map, any_real = _compute_set_stat_slice(
        op,
        base_rows,
        latest_by_sub,
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
        local_computed=local_computed,
        label=stat_label,
    )
    evaluator.record_set_stat(stat_key, summary)
    target_by_sec = {sub.security if isinstance(sub, PositionKey) else sub: res for sub, res in target_map.items()}
    out = {}
    for m in members:
        resolved = evaluator.resolved_member(m)
        if summary.problem is not None:
            out[m.subject] = _OperandResult(resolved, problem=summary.problem, data_backed=False, stat_summary=summary)
        elif op.stat == "share_of_sum":
            t_res = target_map.get(m.subject) or target_by_sec.get(m.security)
            if t_res is None or t_res.problem is not None or t_res.value is None or not summary.denominator:
                prob = (
                    t_res.problem
                    if t_res is not None and t_res.problem is not None
                    else Problem("missing_input", "个体目标值缺失", node_id=evaluator.node_id, subject=m.subject)
                )
                out[m.subject] = _OperandResult(resolved, problem=prob, data_backed=False, stat_summary=summary)
            else:
                out[m.subject] = _OperandResult(
                    resolved,
                    value=t_res.value / summary.denominator,
                    data_backed=t_res.data_backed,
                    stat_summary=summary,
                )
        else:
            out[m.subject] = _OperandResult(resolved, value=summary.value, data_backed=any_real, stat_summary=summary)
    return _apply_missing_fallback(
        op.fallback,
        out,
        members,
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
        local_computed=local_computed,
        fallback_codes=frozenset({"missing_input", "division_by_zero"}),
    )


def _evaluate_operand(
    op: ValueSpec,
    members: list[Member],
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]] = {},
    stat_label: str = "",
) -> dict[Subject, _OperandResult]:
    if isinstance(op, SetStatValue):
        return _evaluate_set_stat(
            op,
            members,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
            stat_label=stat_label,
        )
    if not members:
        return {}
    if isinstance(op, ConstantValue):
        return {
            m.subject: _OperandResult(
                evaluator.resolved_member(m),
                value=float(op.value),
                data_backed=False,
            )
            for m in members
        }
    if isinstance(op, FieldRefValue):
        out = _evaluate_field_ref(
            op, members, evaluator, rank_data_backed=rank_data_backed, local_computed=local_computed
        )
        return _apply_missing_fallback(
            op.fallback,
            out,
            members,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
    if isinstance(op, ExpressionValue):
        out = _evaluate_expression_value(op, members, evaluator, local_computed=local_computed)
        return _apply_missing_fallback(
            op.fallback,
            out,
            members,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
    assert isinstance(op, FormulaOutputValue)
    snap = snapshots[dump(op.use)]
    param_values, updated_members = _resolve_dynamic_params(
        op.use, members, evaluator, snapshots, rank_data_backed=rank_data_backed, local_computed=local_computed
    )
    has_dyn = any(bool(pv) for pv in param_values.values())
    leaf_map = evaluator.evaluate_leaf(
        [updated_members[m.subject] for m in members],
        snap,
        op.output,
        security_override=op.use.security,
        parameter_values=param_values if has_dyn else None,
    )
    dep = evaluator.leaf_dependencies.get((snap.snapshot_id, op.output))
    real = not (isinstance(dep, Dependencies) and dep.constant_only)
    out = {}
    for m in members:
        res = leaf_map[m.subject]
        if res.problem is not None:
            out[m.subject] = _OperandResult(res.member, problem=res.problem, data_backed=False)
        else:
            val = float(1.0 if res.value else 0.0) if isinstance(res.value, bool) else float(cast(float, res.value))
            out[m.subject] = _OperandResult(res.member, value=val, data_backed=real)
    return _apply_missing_fallback(
        op.fallback,
        out,
        members,
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
        local_computed=local_computed,
    )


def _evaluate_comparison(
    subjects: list[Subject],
    left_map: dict[Subject, _OperandResult],
    comparison: Comparison,
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]] = {},
) -> dict[Subject, _ComparisonOutcome]:
    current_member = {sub: left_map[sub].member for sub in subjects}
    const_right = float(comparison.threshold.value) if isinstance(comparison.threshold, ConstantValue) else None
    const_upper = (
        float(comparison.upper.value)
        if comparison.operator == "between" and isinstance(comparison.upper, ConstantValue)
        else None
    )

    ok_left = [sub for sub in subjects if left_map[sub].problem is None and left_map[sub].value is not None]
    right_map = _evaluate_operand(
        comparison.threshold,
        [current_member[sub] for sub in ok_left],
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
        local_computed=local_computed,
    )
    for sub, res in right_map.items():
        current_member[sub] = res.member

    upper_map: dict[Subject, _OperandResult] = {}
    if comparison.operator == "between" and comparison.upper is not None:
        ok_right = [sub for sub in ok_left if right_map[sub].problem is None and right_map[sub].value is not None]
        upper_map = _evaluate_operand(
            comparison.upper,
            [current_member[sub] for sub in ok_right],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        for sub, res in upper_map.items():
            current_member[sub] = res.member

    outcomes: dict[Subject, _ComparisonOutcome] = {}
    for sub in subjects:
        left_res = left_map[sub]
        if left_res.problem is not None or left_res.value is None:
            prob = left_res.problem or Problem(
                "missing_input", "缺少左侧比较值", node_id=evaluator.node_id, subject=sub
            )
            outcomes[sub] = _ComparisonOutcome(
                current_member[sub],
                "not_computable",
                ComparisonMeasurement(
                    left_value=None,
                    right_value=const_right,
                    upper_value=const_upper,
                    left_stat=left_res.stat_summary,
                ),
                problem=prob,
                data_backed=False,
            )
            continue
        right_res = right_map[sub]
        if right_res.problem is not None or right_res.value is None:
            prob = right_res.problem or Problem(
                "missing_input", "缺少右侧比较值", node_id=evaluator.node_id, subject=sub
            )
            outcomes[sub] = _ComparisonOutcome(
                current_member[sub],
                "not_computable",
                ComparisonMeasurement(
                    left_value=left_res.value,
                    right_value=None,
                    upper_value=const_upper,
                    left_stat=left_res.stat_summary,
                    right_stat=right_res.stat_summary,
                ),
                problem=prob,
                data_backed=False,
            )
            continue
        upper_val: float | None = None
        upper_real = False
        if comparison.operator == "between":
            if comparison.upper is None:
                prob = Problem("invalid", "闭区间缺少上限操作数", node_id=evaluator.node_id, subject=sub)
                outcomes[sub] = _ComparisonOutcome(
                    current_member[sub],
                    "not_computable",
                    ComparisonMeasurement(
                        left_value=left_res.value,
                        right_value=right_res.value,
                        upper_value=None,
                        left_stat=left_res.stat_summary,
                        right_stat=right_res.stat_summary,
                    ),
                    problem=prob,
                    data_backed=False,
                )
                continue
            upper_res = upper_map[sub]
            if upper_res.problem is not None or upper_res.value is None:
                prob = upper_res.problem or Problem(
                    "missing_input", "缺少闭区间上限值", node_id=evaluator.node_id, subject=sub
                )
                outcomes[sub] = _ComparisonOutcome(
                    current_member[sub],
                    "not_computable",
                    ComparisonMeasurement(
                        left_value=left_res.value,
                        right_value=right_res.value,
                        upper_value=None,
                        left_stat=left_res.stat_summary,
                        right_stat=right_res.stat_summary,
                    ),
                    problem=prob,
                    data_backed=False,
                )
                continue
            upper_val = upper_res.value
            upper_real = upper_res.data_backed

        matched = compare_value(comparison.operator, left_res.value, right_res.value, upper_val)
        outcomes[sub] = _ComparisonOutcome(
            current_member[sub],
            "matched" if matched else "not_matched",
            ComparisonMeasurement(
                left_value=left_res.value,
                right_value=right_res.value,
                upper_value=upper_val,
                left_stat=left_res.stat_summary,
                right_stat=right_res.stat_summary,
            ),
            problem=None,
            data_backed=left_res.data_backed or right_res.data_backed or upper_real,
        )
    return outcomes


def _eval_condition_node(
    node: ConditionNode,
    members: list[Member],
    evaluator: _BatchEvaluator,
    snapshots: dict[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]] = {},
) -> dict[Subject, _EvalOutcome]:
    if not members:
        return {}
    if isinstance(node, CompareCondition):
        subjects = [m.subject for m in members]
        left_map = _evaluate_operand(
            node.left,
            members,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        cmp_map = _evaluate_comparison(
            subjects,
            left_map,
            node.comparison,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        return {
            sub: _EvalOutcome(
                cmp_map[sub].member,
                ConditionEvaluation(
                    kind="compare",
                    status=cmp_map[sub].status,
                    problem=cmp_map[sub].problem,
                    measurement=cmp_map[sub].measurement,
                ),
                data_backed=cmp_map[sub].data_backed,
            )
            for sub in subjects
        }

    assert isinstance(node, ConditionGroup)
    active_subjects = [m.subject for m in members]
    current_member = {m.subject: m for m in members}
    child_evals: dict[Subject, list[ConditionEvaluation]] = {m.subject: [] for m in members}
    unknown_problem = {}
    group_decided: dict[Subject, ConditionStatus] = {}
    group_matched_real: set[Subject] = set()
    group_not_matched_real: set[Subject] = set()

    for child in node.items:
        active_set = set(active_subjects)
        for m in members:
            if m.subject not in active_set:
                child_evals[m.subject].append(not_evaluated_tree(child))
        if not active_subjects:
            continue
        child_outcomes = _eval_condition_node(
            child,
            [current_member[s] for s in active_subjects],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        next_active = []
        for sub in active_subjects:
            out = child_outcomes[sub]
            current_member[sub] = out.member
            child_evals[sub].append(out.evaluation)
            if out.evaluation.status == "not_computable":
                if out.evaluation.problem is not None:
                    unknown_problem.setdefault(sub, out.evaluation.problem)
                next_active.append(sub)
            elif out.evaluation.status == "matched":
                if out.data_backed:
                    group_matched_real.add(sub)
                if node.combine == "any":
                    group_decided[sub] = "matched"
                else:
                    next_active.append(sub)
            else:
                if out.data_backed:
                    group_not_matched_real.add(sub)
                if node.combine == "all":
                    group_decided[sub] = "not_matched"
                else:
                    next_active.append(sub)
        active_subjects = next_active

    outcomes = {}
    for m in members:
        sub = m.subject
        status: ConditionStatus
        if sub in group_decided:
            status = group_decided[sub]
            prob = None
        elif sub in unknown_problem:
            status = "not_computable"
            prob = unknown_problem[sub]
        else:
            status = "matched" if node.combine == "all" else "not_matched"
            prob = None
        is_backed = (
            sub in group_matched_real
            if status == "matched"
            else sub in group_not_matched_real
            if status == "not_matched"
            else False
        )
        outcomes[sub] = _EvalOutcome(
            current_member[sub],
            ConditionEvaluation(
                kind="group",
                status=status,
                combine=node.combine,
                items=tuple(child_evals[sub]),
                problem=prob,
            ),
            data_backed=is_backed,
        )
    return outcomes


def calculate_route(
    service: WorkflowCommands,
    node_id: str,
    config: RouteNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> RouteCalculation:
    """
    按所选匹配模式对每个成员执行嵌套条件组的 Kleene 三值判断与短路求值：
    互斥匹配在命中或不可计算时停止，独立匹配保留每路的归属、不可计算原因和替代判断资格。
    全部规则明确为否才进入「其他」。仅独立非纯常量条件得出明确结果时才解除受限成员的交易资格限制；
    缓存由单轮独占，公共失败立即抛出。

    :param service: 工作流命令服务（提供时钟、行情、公式与账本只读访问）。
    :param node_id: 当前条件分流节点标识。
    :param config: 条件分流节点配置。
    :param rows: 上游输入的成员元组（含可能已不可计算的成员）。
    :param snapshots: 本轮公式引用规范键到公式快照的映射。
    :param cache: 单轮独占的计算缓存。
    :param evidence: 节点输入证据累加器。
    :param ttl: 实时输入的有效秒数。
    :param check: 中断与截止时间检查回调。
    :param rank_data_backed: 上游携带的排序名次或评分是否基于非纯常量数据因子。
    :return: 各出口的确定和未知归属，以及本节点与上游的不可计算清单。
    """
    if config.flow_mode == "control":
        uses_current_pos = False
        per_unit = False
        eval_rows = rows if rows else (global_control_member(),)
    else:
        uses_current_pos = _route_uses_position_fields(service, config, snapshots)
        per_unit = bool(config.unit_ids) or (
            uses_current_pos
            and any(
                m.problem is None
                and (
                    len(m.unit_ids) > 1
                    or len(m.holdings) > 1
                    or (len(m.unit_ids) == 1 and not isinstance(m.subject, PositionKey))
                )
                for m in rows
            )
        )
        eval_rows: tuple[Member, ...]
        if per_unit:
            expanded: list[Member] = []
            for m in rows:
                if m.problem is not None:
                    expanded.append(m)
                    continue
                if config.unit_ids:
                    target_units = config.unit_ids
                else:
                    target_units = (
                        m.unit_ids
                        or tuple(h.unit_id for h in m.holdings)
                        or ((m.subject.unit_id,) if isinstance(m.subject, PositionKey) else ())
                    )
                if target_units:
                    by_uid = {h.unit_id: h for h in m.holdings}
                    for uid in target_units:
                        holding = by_uid.get(uid)
                        uid_orders = tuple(o for o in m.open_orders if o.unit_id == uid)
                        expanded.append(
                            replace(
                                m,
                                subject=PositionKey(uid, m.security),
                                unit_ids=(uid,),
                                holdings=(holding,) if holding is not None else (),
                                open_orders=uid_orders,
                                shares=holding.shares if holding is not None else None,
                            )
                        )
                else:
                    expanded.append(m)
            eval_rows = tuple(expanded)
        else:
            eval_rows = rows

    evaluator = _BatchEvaluator(
        service, node_id, eval_rows, cache, evidence, ttl, check, raw_input_rows=rows, per_unit=per_unit
    )
    upstream_skipped = dict(evaluator.skipped)
    undecided = [m for m in eval_rows if m.subject not in upstream_skipped]
    decisions = {member.subject: _RouteDecision(member) for member in undecided}
    independent = config.match_mode == "independent"
    evaluation_order = {rule.port_id: index for index, rule in enumerate(config.rules)}
    rules = sorted(config.rules, key=lambda rule: rule.port_id) if independent else config.rules

    for rule in rules:
        if independent:
            evaluator.member_evidence = {
                member.subject: Evidence(evidence.deadline, deadline_reason=evidence.deadline_reason)
                for member in undecided
            }
        if not independent:
            for decision in decisions.values():
                if decision.matched_data_backed or decision.unknowns:
                    decision.evaluations.append(
                        RuleEvaluation(rule.port_id, "not_evaluated", not_evaluated_tree(rule.condition))
                    )
        if not undecided:
            continue
        outcomes = _eval_condition_node(
            rule.condition, undecided, evaluator, snapshots, rank_data_backed=rank_data_backed
        )
        next_undecided: list[Member] = []
        for m in undecided:
            sub = m.subject
            out = outcomes[sub]
            decision = decisions[sub]
            decision.member = out.member
            decision.evaluations.append(RuleEvaluation(rule.port_id, out.evaluation.status, out.evaluation))
            if out.evaluation.status == "matched":
                decision.matched_data_backed[rule.port_id] = out.data_backed
            elif out.evaluation.status == "not_computable":
                decision.unknowns[rule.port_id] = out.evaluation.problem or Problem(
                    "missing_input", "条件不可计算", node_id=node_id, subject=sub
                )
            elif out.data_backed:
                decision.fallback_data_backed = True
            if independent and out.evaluation.status in ("matched", "not_matched"):
                proof = evaluator.member_evidence[sub]
                if out.evaluation.status == "matched":
                    decision.matched_evidence = _merge_route_evidence(decision.matched_evidence, proof)
                else:
                    decision.fallback_evidence = _merge_route_evidence(decision.fallback_evidence, proof)
            if independent or out.evaluation.status == "not_matched":
                next_undecided.append(out.member)
        undecided = next_undecided

    raw_decisions: dict[Subject, RawRouteDecision] = {}
    routed: dict[str, list[Member]] = {rule.port_id: [] for rule in config.rules}
    routed[ROUTE_OTHER_PORT_ID] = []
    skipped_list: list[Member] = []
    incomputable_list: list[Member] = []
    skipped_by_port: dict[str, list[Member]] = {port_id: [] if independent else skipped_list for port_id in routed}
    for m in eval_rows:
        sub = m.subject
        if sub in upstream_skipped:
            skipped_list.append(upstream_skipped[sub])
            if independent:
                for skipped in skipped_by_port.values():
                    skipped.append(m)
            continue
        decision = decisions[sub]
        if independent:
            decision.evaluations.sort(key=lambda evaluation: evaluation_order[evaluation.port_id])
        resolved = evaluator.resolved_member(decision.member)
        raw_decisions[sub] = RawRouteDecision(
            member=resolved,
            evaluations=tuple(decision.evaluations),
            matched_data_backed=dict(decision.matched_data_backed),
            unknowns=dict(decision.unknowns),
            fallback_data_backed=decision.fallback_data_backed,
        )
        cur = replace(resolved, evaluations=tuple(decision.evaluations))
        if decision.unknowns:
            final_m = replace(
                cur,
                problem=next(iter(decision.unknowns.values())),
                matched_port_id=ROUTE_INCOMPUTABLE_PORT_ID,
                stop_reason=None if independent else "incomputable",
            )
            skipped_list.append(final_m)
            incomputable_list.append(final_m)
            if independent:
                for port_id, problem in decision.unknowns.items():
                    skipped_by_port[port_id].append(replace(final_m, problem=problem))
                if not decision.matched_data_backed:
                    skipped_by_port[ROUTE_OTHER_PORT_ID].append(final_m)
        elif not decision.matched_data_backed:
            decision.matched_data_backed[ROUTE_OTHER_PORT_ID] = decision.fallback_data_backed
        for port_id, data_backed in decision.matched_data_backed.items():
            routed[port_id].append(
                replace(
                    cur,
                    trade_restricted=cur.trade_restricted and not data_backed,
                    matched_port_id=port_id,
                    stop_reason=None
                    if independent
                    else "fallback_other"
                    if port_id == ROUTE_OTHER_PORT_ID
                    else "matched_rule",
                )
            )

    if independent:
        evaluator.member_evidence = {
            sub: proof
            for sub, decision in decisions.items()
            if decision.matched_data_backed
            and (proof := decision.matched_evidence or decision.fallback_evidence) is not None
        }
    evaluator.finalize_evidence(sub for sub, decision in decisions.items() if decision.matched_data_backed)
    gating_input = RouteGatingInput(
        eval_rows=eval_rows,
        decisions=raw_decisions,
        upstream_skipped=upstream_skipped,
        per_unit=per_unit,
    )
    if per_unit:
        return RouteCalculation(
            by_port={port_id: _collapse_by_security(members) for port_id, members in routed.items()},
            skipped=_collapse_by_security(skipped_list),
            incomputable=_collapse_by_security(incomputable_list),
            upstream_skipped=_collapse_by_security(upstream_skipped.values()),
            skipped_by_port={port_id: _collapse_by_security(items) for port_id, items in skipped_by_port.items()},
            gating=gating_input,
            set_stats=evaluator.set_stat_summaries(),
        )
    return RouteCalculation(
        by_port={port_id: tuple(members) for port_id, members in routed.items()},
        skipped=tuple(skipped_list),
        incomputable=tuple(incomputable_list),
        upstream_skipped=tuple(upstream_skipped.values()),
        skipped_by_port={port_id: tuple(items) for port_id, items in skipped_by_port.items()},
        gating=gating_input,
        set_stats=evaluator.set_stat_summaries(),
    )


def calculate_compute_detailed(
    service: WorkflowCommands,
    node_id: str,
    node_name: str,
    config: ComputeNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> ComputeCalculation:
    """
    顺序求值计算节点的命名字段与多输出公式，固定计算时点与结果到成员上，并返回集合统计汇总。
    """
    is_control = config.flow_mode == "control"
    eval_rows = (rows if rows else (global_control_member(),)) if is_control else rows
    evaluator = _BatchEvaluator(service, node_id, eval_rows, cache, evidence, ttl, check)
    computed_at = service.clock.now()
    display_name = node_name.strip() or f"计算 {node_id[:6]}"
    active = [m for m in eval_rows if m.subject not in evaluator.skipped]
    current_member = {m.subject: m for m in active}
    local_computed: dict[Subject, dict[str, ComputedValue]] = {m.subject: {} for m in active}
    scalar_names: set[str] = {
        cv.name for m in active for cv in m.computed_fields if is_control or cv.stat_summary is not None
    }
    scalar_values: dict[str, ComputedValue] = {}

    def _eval_empty_scalar(spec: ValueSpec, field_name: str, unit: ValueUnit) -> ComputedValue | None:
        if isinstance(spec, SetStatValue):
            summary, _, _ = _compute_set_stat_slice(
                spec,
                (),
                {},
                evaluator,
                snapshots,
                rank_data_backed=rank_data_backed,
                local_computed={},
                label=field_name,
            )
            evaluator.record_set_stat(field_name, summary)
            if (
                summary.problem is not None
                and spec.fallback is not None
                and summary.problem.code in {"missing_input", "division_by_zero"}
            ):
                fb = _eval_empty_scalar(spec.fallback, field_name, unit)
                if fb is not None:
                    return replace(fb, stat_summary=summary)
            return ComputedValue(
                source_node_id=node_id,
                source_node_name=display_name,
                name=field_name,
                value=summary.value if summary.problem is None else None,
                unit=unit,
                computed_at=computed_at,
                problem=summary.problem,
                stat_summary=summary,
            )
        sentinel = global_control_member()
        empty_eval = _BatchEvaluator(service, node_id, (sentinel,), cache, evidence, ttl, check)
        empty_res = _evaluate_operand(
            spec,
            [sentinel],
            empty_eval,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed={sentinel.subject: dict(scalar_values)},
            stat_label=field_name,
        )
        res = empty_res[sentinel.subject]
        if res.stat_summary is not None:
            evaluator.record_set_stat(field_name, res.stat_summary)
        return ComputedValue(
            source_node_id=node_id,
            source_node_name=display_name,
            name=field_name,
            value=res.value if res.problem is None else None,
            unit=unit,
            computed_at=computed_at,
            problem=res.problem,
            stat_summary=res.stat_summary,
        )

    for item in config.fields:
        if isinstance(item, ComputedField):
            field_name = item.name.strip()
            is_scalar = is_control or is_scalar_value_spec(item.value, scalar_names)
            if not active and is_scalar:
                cv_empty = _eval_empty_scalar(item.value, field_name, item.unit)
                if cv_empty is not None:
                    scalar_names.add(field_name)
                    scalar_values[field_name] = cv_empty
                continue
            evaluated = _evaluate_operand(
                item.value,
                [current_member[m.subject] for m in active],
                evaluator,
                snapshots,
                rank_data_backed=rank_data_backed,
                local_computed=local_computed,
                stat_label=field_name,
            )
            for m in active:
                res = evaluated[m.subject]
                current_member[m.subject] = res.member
                cv = ComputedValue(
                    source_node_id=node_id,
                    source_node_name=display_name,
                    name=field_name,
                    value=res.value if res.problem is None else None,
                    unit=item.unit,
                    computed_at=computed_at,
                    problem=res.problem,
                    stat_summary=res.stat_summary,
                )
                local_computed[m.subject][field_name] = cv
                if is_scalar and field_name not in scalar_values:
                    scalar_names.add(field_name)
                    scalar_values[field_name] = cv
        else:
            snap = snapshots[dump(item.use)]
            param_values, updated_members = _resolve_dynamic_params(
                item.use,
                [current_member[m.subject] for m in active],
                evaluator,
                snapshots,
                rank_data_backed=rank_data_backed,
                local_computed=local_computed,
            )
            has_dyn = any(bool(pv) for pv in param_values.values())
            multi = evaluator.evaluate_formula_multi(
                [updated_members[m.subject] for m in active],
                snap,
                security_override=item.use.security,
                parameter_values=param_values if has_dyn else None,
            )
            is_scalar = is_control or item.use.security is not None
            for out_name in item.use.outputs:
                field_name = item.aliases.get(out_name, out_name).strip()
                per_out: dict[Subject, _OperandResult] = {}
                for m in active:
                    updated, values_map, prob = multi[m.subject]
                    current_member[m.subject] = updated
                    if prob is not None or values_map is None or out_name not in values_map:
                        per_out[m.subject] = _OperandResult(
                            updated,
                            problem=prob
                            or Problem(
                                "missing_input",
                                f"公式输出「{out_name}」缺失",
                                node_id=node_id,
                                subject=m.subject,
                                output=out_name,
                            ),
                        )
                    else:
                        per_out[m.subject] = _OperandResult(updated, value=values_map[out_name], data_backed=True)
                per_out = _apply_missing_fallback(
                    item.fallback,
                    per_out,
                    active,
                    evaluator,
                    snapshots,
                    rank_data_backed=rank_data_backed,
                    local_computed=local_computed,
                )
                for m in active:
                    res = per_out[m.subject]
                    current_member[m.subject] = res.member
                    cv = ComputedValue(
                        source_node_id=node_id,
                        source_node_name=display_name,
                        name=field_name,
                        value=res.value if res.problem is None else None,
                        unit="number",
                        computed_at=computed_at,
                        problem=res.problem,
                    )
                    local_computed[m.subject][field_name] = cv
                    if is_scalar and field_name not in scalar_values:
                        scalar_names.add(field_name)
                        scalar_values[field_name] = cv

    evaluator.finalize_evidence(m.subject for m in active)
    result: list[Member] = []
    for m in eval_rows:
        if m.subject in evaluator.skipped:
            result.append(evaluator.skipped[m.subject])
            continue
        cur = current_member[m.subject]
        merged: dict[tuple[str, str], ComputedValue] = {(cv.source_node_id, cv.name): cv for cv in cur.computed_fields}
        for cv in local_computed[m.subject].values():
            merged[(cv.source_node_id, cv.name)] = cv
        ordered_fields = tuple(merged[key] for key in sorted(merged))
        result.append(replace(cur, computed_fields=ordered_fields))
    merged_scalars: dict[tuple[str, str], ComputedValue] = {
        (cv.source_node_id, cv.name): cv
        for m in active
        for cv in current_member[m.subject].computed_fields
        if is_control
    }
    for cv in scalar_values.values():
        merged_scalars[(cv.source_node_id, cv.name)] = cv
    return ComputeCalculation(
        tuple(result),
        evaluator.set_stat_summaries(),
        tuple(merged_scalars[key] for key in sorted(merged_scalars)),
    )


def calculate_compute(
    service: WorkflowCommands,
    node_id: str,
    node_name: str,
    config: ComputeNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> tuple[Member, ...]:
    """
    顺序求值计算节点的命名字段与多输出公式，固定计算时点与结果到成员上；单股字段缺失保留原因，公共失败阻断节点。
    """
    return calculate_compute_detailed(
        service,
        node_id,
        node_name,
        config,
        rows,
        snapshots,
        cache,
        evidence,
        ttl,
        check,
        rank_data_backed=rank_data_backed,
    ).members


def calculate_sort(
    service: WorkflowCommands,
    node_id: str,
    config: SortNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> SortCalculation:
    """
    为排序节点固定输入、完成整批排序并应用可选内联前 N 截取；未知成员不占前 N 名额，非空全不可计算标记阻断。
    """
    active_terms = [t for t in config.terms if t.weight]
    evaluator = _BatchEvaluator(service, node_id, rows, cache, evidence, ttl, check)
    undecided = [m for m in rows if m.subject not in evaluator.skipped]
    current_member = {m.subject: m for m in undecided}
    term_values: dict[Subject, list[float]] = {m.subject: [] for m in undecided}
    for term in active_terms:
        live = [current_member[m.subject] for m in undecided if m.subject not in evaluator.skipped]
        evaluated = _evaluate_operand(term.value, live, evaluator, snapshots, rank_data_backed=rank_data_backed)
        for m in live:
            res = evaluated[m.subject]
            current_member[m.subject] = res.member
            if res.problem is not None or res.value is None:
                evaluator.skipped[m.subject] = replace(
                    res.member,
                    problem=res.problem or Problem("missing_input", "排序依据缺失", node_id=node_id, subject=m.subject),
                )
            else:
                term_values[m.subject].append(res.value)
    valid = [current_member[m.subject] for m in undecided if m.subject not in evaluator.skipped]
    evaluator.finalize_evidence(m.subject for m in valid)
    computed = rank(node_id, config, tuple(valid), term_values=term_values)
    if config.top_n is not None:
        computed = computed[: config.top_n]
    skipped_rows = tuple(evaluator.skipped[m.subject] for m in rows if m.subject in evaluator.skipped)
    return SortCalculation(
        members=computed + skipped_rows,
        all_incomputable=bool(rows) and not valid and bool(skipped_rows),
        set_stats=evaluator.set_stat_summaries(),
    )


def calculate(
    service: WorkflowCommands,
    node_id: str,
    config: SortNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> tuple[Member, ...]:
    """
    为排序节点固定输入并完成整批计算后交付；单成员不可计算单独留据，公共失败仍抛出。缓存由单轮独占。
    """
    return calculate_sort(
        service,
        node_id,
        config,
        rows,
        snapshots,
        cache,
        evidence,
        ttl,
        check,
        rank_data_backed=rank_data_backed,
    ).members


@dataclass(frozen=True)
class TradePriceEvaluation:
    """
    交易节点字段或公式定价的逐位置求值结果。
    """

    base_price: Decimal | None
    input_ids: tuple[str, ...]
    realtime: bool
    observed_at: datetime | None
    error: str | None = None


def _value_spec_is_realtime(
    spec: ValueSpec,
    snapshots: dict[str, FormulaSnapshot],
    service: WorkflowCommands,
    computed_names: frozenset[str],
) -> bool:
    if isinstance(spec, ConstantValue):
        return False
    if isinstance(spec, FieldRefValue):
        if spec.namespace == "market":
            if spec.field in _LIVE_QUOTE_FIELDS:
                return True
            market_spec = MARKET_FIELDS_BY_NAME.get(spec.field)
            if (
                market_spec is not None
                and market_spec.history_field is not None
                and (spec.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC).include_in_progress
            ):
                return True
        if spec.fallback is not None:
            return _value_spec_is_realtime(spec.fallback, snapshots, service, computed_names)
        return False
    if isinstance(spec, ExpressionValue):
        try:
            sel = compile_expression(
                spec.text,
                spec.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC,
                external_variables=set(BUILTIN_EXPRESSION_FIELD_MAP) | set(computed_names),
            )
            if set(sel.deps.current_fields) & _LIVE_QUOTE_FIELDS:
                return True
        except Rejected:
            pass
        if spec.fallback is not None:
            return _value_spec_is_realtime(spec.fallback, snapshots, service, computed_names)
        return False
    if isinstance(spec, SetStatValue):
        if spec.target is not None and _value_spec_is_realtime(spec.target, snapshots, service, computed_names):
            return True
        if spec.fallback is not None:
            return _value_spec_is_realtime(spec.fallback, snapshots, service, computed_names)
        return False
    snap = snapshots[dump(spec.use)]
    deps = service.formulas.dependencies(snap.definition, snap.use)
    if isinstance(deps, Dependencies) and (set(deps.current_fields) & _LIVE_QUOTE_FIELDS):
        return True
    for param in spec.use.parameters.values():
        if _value_spec_is_realtime(param, snapshots, service, computed_names):
            return True
    if spec.fallback is not None:
        return _value_spec_is_realtime(spec.fallback, snapshots, service, computed_names)
    return False


def trade_member_units(config: TradeNode, member: Member) -> tuple[str, ...]:
    """
    确定交易节点针对单个输入成员的目标交易单元列表，供节点求值与意图展开共用。
    """
    if config.unit_scope == "fixed":
        return config.unit_ids
    if member.unit_ids:
        return member.unit_ids
    if member.holdings:
        return tuple(dict.fromkeys(holding.unit_id for holding in member.holdings))
    if isinstance(member.subject, PositionKey):
        return (member.subject.unit_id,)
    return ()


def calculate_trade_pricing(
    service: WorkflowCommands,
    node_id: str,
    config: TradeNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> dict[PositionKey, TradePriceEvaluation]:
    """
    为采用字段或公式定价的交易节点求值基础价格，并区分实时行情定价与已固定的上游字段。
    """
    spec = config.rule.pricing.value
    if config.rule.pricing.mode not in ("field", "formula") or spec is None or not rows:
        return {}
    computed_names = frozenset(cv.name for m in rows for cv in m.computed_fields)
    is_realtime = _value_spec_is_realtime(spec, snapshots, service, computed_names)
    per_unit = _value_spec_uses_position(spec)
    eval_rows: list[Member] = []
    pos_to_subject: list[tuple[PositionKey, Subject]] = []
    seen_subjects: set[Subject] = set()
    for m in rows:
        target_units = trade_member_units(config, m)
        if not target_units:
            continue
        if per_unit:
            by_uid = {h.unit_id: h for h in m.holdings}
            for uid in target_units:
                pos = PositionKey(uid, m.security)
                pos_to_subject.append((pos, pos))
                if pos not in seen_subjects:
                    seen_subjects.add(pos)
                    holding = by_uid.get(uid)
                    uid_orders = tuple(o for o in m.open_orders if o.unit_id == uid)
                    eval_rows.append(
                        replace(
                            m,
                            subject=pos,
                            unit_ids=(uid,),
                            holdings=(holding,) if holding is not None else (),
                            open_orders=uid_orders,
                            shares=holding.shares if holding is not None else None,
                        )
                    )
        else:
            if m.subject not in seen_subjects:
                seen_subjects.add(m.subject)
                eval_rows.append(m)
            pos_to_subject.extend((PositionKey(uid, m.security), m.subject) for uid in target_units)

    if not eval_rows:
        return {}
    evaluator = _BatchEvaluator(service, node_id, tuple(eval_rows), cache, evidence, ttl, check)
    active = [m for m in eval_rows if m.subject not in evaluator.skipped]
    evaluated = _evaluate_operand(spec, active, evaluator, snapshots, rank_data_backed=rank_data_backed)
    evaluator.finalize_evidence(sub for sub, res in evaluated.items() if res.problem is None)

    by_subject: dict[Subject, TradePriceEvaluation] = {}
    now = service.clock.now()
    for m in eval_rows:
        sub = m.subject
        if sub in evaluator.skipped:
            prob = evaluator.skipped[sub].problem
            by_subject[sub] = TradePriceEvaluation(
                None, (), is_realtime, None, prob.message if prob else "定价依据缺失"
            )
            continue
        res = evaluated[sub]
        if res.problem is not None or res.value is None:
            by_subject[sub] = TradePriceEvaluation(
                None,
                (),
                is_realtime,
                None,
                res.problem.message if res.problem else "字段或公式定价结果缺失",
            )
            continue
        if not math.isfinite(res.value) or res.value <= 0:
            by_subject[sub] = TradePriceEvaluation(None, (), is_realtime, None, "字段或公式定价结果非正数或无效")
            continue
        proof = evaluator.member_evidence[sub]
        input_ids = tuple(proof.stamps.keys())
        observed_at = min((stamp.received_at for stamp in proof.stamps.values()), default=now) if is_realtime else None
        by_subject[sub] = TradePriceEvaluation(
            Decimal(str(res.value)),
            input_ids,
            is_realtime,
            observed_at,
        )
    return {pos: by_subject[sub] for pos, sub in pos_to_subject if sub in by_subject}


def evaluate_trade_sizing(
    service: WorkflowCommands,
    node_id: str,
    config: TradeNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]:
    """
    在交易节点阶段求值数量、金额、比例及最小调整差额等 ValueSpec；单股失败留给规划层记录跳过原因，公共失败上抛。
    """
    val_spec = config.sizing.value
    min_spec = config.sizing.min_delta
    if val_spec is None and min_spec is None:
        return {}

    valid_rows = [m for m in rows if m.problem is None and not m.trade_restricted]
    if not valid_rows:
        return {}

    expanded: list[Member] = []
    seen_pairs: set[tuple[Security, str]] = set()
    for m in valid_rows:
        target_units = trade_member_units(config, m)
        by_uid = {h.unit_id: h for h in m.holdings}
        for uid in target_units:
            pair = (m.security, uid)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            holding = by_uid.get(uid)
            expanded.append(
                replace(
                    m,
                    subject=PositionKey(uid, m.security),
                    unit_ids=(uid,),
                    holdings=(holding,) if holding is not None else (),
                    shares=holding.shares if holding is not None else None,
                )
            )
    if not expanded:
        return {}

    evaluator = _BatchEvaluator(service, node_id, tuple(expanded), cache, evidence, ttl, check)
    active = [m for m in expanded if m.subject not in evaluator.skipped]
    current_member = {m.subject: m for m in active}
    sizing_vals: dict[Subject, Decimal | None] = {m.subject: None for m in active}
    min_vals: dict[Subject, Decimal | None] = {m.subject: None for m in active}
    problems: dict[Subject, str | None] = {m.subject: None for m in active}

    if val_spec is not None and active:
        evaluated = _evaluate_operand(
            val_spec,
            [current_member[m.subject] for m in active],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
        )
        for m in active:
            res = evaluated[m.subject]
            current_member[m.subject] = res.member
            if res.problem is not None or res.value is None or not math.isfinite(res.value):
                problems[m.subject] = (
                    res.problem.message if res.problem is not None else "交易数量或金额依据缺失或不可计算"
                )
            else:
                sizing_vals[m.subject] = Decimal(str(res.value))

    if min_spec is not None and active:
        evaluated_min = _evaluate_operand(
            min_spec,
            [current_member[m.subject] for m in active],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
        )
        for m in active:
            res = evaluated_min[m.subject]
            current_member[m.subject] = res.member
            if problems[m.subject] is not None:
                continue
            if res.problem is not None or res.value is None or not math.isfinite(res.value):
                problems[m.subject] = (
                    res.problem.message if res.problem is not None else "调仓最小调整差额阈值依据缺失或不可计算"
                )
            else:
                min_vals[m.subject] = Decimal(str(res.value))

    evaluator.finalize_evidence(m.subject for m in active if problems[m.subject] is None)
    results: dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]] = {}
    for m in active:
        assert isinstance(m.subject, PositionKey)
        results[(m.subject.security, m.subject.unit_id)] = (
            sizing_vals[m.subject],
            min_vals[m.subject],
            problems[m.subject],
        )
    return results


def evaluate_unit_risk_cap(
    service: WorkflowCommands,
    node_id: str,
    config: UnitRiskNode,
    scalars: tuple[ComputedValue, ...],
    snapshots: dict[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    order_event: OrderEventFacts | None = None,
    unit_risk_event: UnitRiskEventFacts | None = None,
) -> tuple[Decimal | None, Problem | None]:
    """
    在全局控制流上下文中求值单元控仓节点的可选 total_position_pct。
    公共读取失败直接抛出 Rejected；缺值、非有限或超出 (0, 1] 时返回字段级错误原因而不覆写原约束。
    """
    spec = config.total_position_pct
    if spec is None:
        return None, None
    member = global_control_member(scalars, order_event=order_event, unit_risk_event=unit_risk_event)
    evaluator = _BatchEvaluator(service, node_id, (member,), cache, evidence, ttl, check)
    evaluated = _evaluate_operand(spec, [member], evaluator, snapshots, rank_data_backed=False)
    res = evaluated[member.subject]
    if res.problem is not None:
        return None, replace(res.problem, node_id=node_id, field="total_position_pct")
    if res.value is None or not math.isfinite(res.value):
        return None, Problem(
            "missing_input",
            "总仓位上限求值结果缺失或非有限数值",
            node_id=node_id,
            field="total_position_pct",
        )
    cap = Decimal(str(res.value))
    if not cap.is_finite() or cap <= 0 or cap > 1:
        return None, Problem(
            "invalid",
            f"总仓位上限 {cap} 超出 (0, 1] 范围",
            node_id=node_id,
            field="total_position_pct",
        )
    evaluator.finalize_evidence((member.subject,))
    return cap, None
