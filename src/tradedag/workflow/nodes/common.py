from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol, cast
from uuid import uuid4

from tradedag_sdk.data import DragonBoard, History, InputSpec, LimitEvents, Quote, SecurityFacts, Stamp
from tradedag_sdk.types import BEIJING, Clock, PositionKey, Problem, Rejected, Security, Subject

from tradedag.advice.models import AdviceResult
from tradedag.formula.engine import evaluate_expression
from tradedag.formula.holding import holding_peak
from tradedag.formula.models import (
    ConstantValue,
    Dependencies,
    ExpressionValue,
    FieldRefValue,
    FormulaInputs,
    FormulaOutputValue,
    Formulas,
    FormulaSnapshot,
    FormulaUse,
    KlineInput,
    PositionContext,
    SetStatSummary,
    SetStatValue,
    ValueSpec,
)
from tradedag.formula.validation import compile_expression
from tradedag.kernel.calendar import closed_session_cutoff
from tradedag.kernel.types import deadline_after
from tradedag.market.models import MarketData
from tradedag.trading.models import FillRecord, OpenOrderSnapshot, Position, Unit
from tradedag.watchlist.models import WatchlistDiff

from ..collections import compare_value, not_evaluated_tree
from ..condition_history import RouteGatingInput
from ..fields import (
    BUILTIN_EXPRESSION_FIELD_MAP,
    DEFAULT_KLINE_INPUT,
    LIVE_QUOTE_FIELDS,
    MEMBER_EVAL_ERROR_CODES,
    UNIT_SCOPED_NAMESPACES,
    evaluate_field_ref,
    position_subject,
)
from ..graph import dump
from ..models import (
    CompareCondition,
    Comparison,
    ComparisonMeasurement,
    ComputedValue,
    ConditionEvaluation,
    ConditionGroup,
    ConditionNode,
    ConditionStatus,
    Member,
    MemberHolding,
    MemberOpenOrder,
    PositionLimitActionRecord,
    iter_conditions,
)


class AdvicePending(Exception):
    """
    节点读取外部仓位建议尚处于 pending 状态时向 WorkflowEngine 上抛的内部等待控制异常。
    """

    def __init__(self, result: AdviceResult, wait_deadline: datetime, wait_reason: str) -> None:
        super().__init__("advice pending")
        self.result = result
        self.wait_deadline = wait_deadline
        self.wait_reason = wait_reason


def identity() -> str:
    """
    创建不携带业务含义的新标识。

    :return: 32 位十六进制随机标识字符串。
    """
    return uuid4().hex


class NodeEvalEnv(Protocol):
    """
    节点批处理求值器依赖的只读运行环境协议，统一屏蔽实盘事务存储、试运行与纯内存回测状态机差异。
    """

    @property
    def clock(self) -> Clock: ...

    @property
    def market(self) -> MarketData: ...

    @property
    def formulas(self) -> Formulas: ...

    def read_position_context(
        self, pos_key: PositionKey, day: date, last: Decimal | None, *, need_held_days: bool
    ) -> PositionContext: ...

    def read_unit_positions(self, unit_id: str, *, as_of: date | None = None) -> tuple[Position, ...]: ...

    def read_unit(self, unit_id: str) -> Unit | None: ...

    def read_unit_day_start(self, unit_id: str, *, as_of: date) -> dict[PositionKey, int]: ...

    def read_unit_trade_fills(self, unit: Unit) -> tuple[FillRecord, ...]: ...

    def read_unit_open_orders(self, unit: Unit) -> tuple[OpenOrderSnapshot, ...]: ...

    def read_position_advice(self, day: date, deadline: datetime) -> AdviceResult: ...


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


def _params_key(use: FormulaUse) -> tuple[tuple[str, float | str], ...]:
    items: list[tuple[str, float | str]] = []
    for k, v in sorted(use.parameters.items()):
        if isinstance(v, ConstantValue):
            items.append((k, 0.0 if float(v.value) == 0.0 else float(v.value)))
        else:
            items.append((k, dump(v)))
    return tuple(items)


class RoundCache:
    """
    单轮独占的因子计算与采集输入复用缓存；封装单轮内跨规则、跨分流与排序节点的历史窗口切片、
    字段子集复用、持仓上下文、持仓高点、事件榜单与公式求值缓存。
    """

    def __init__(self) -> None:
        self._values: dict[tuple[object, ...], float | bool] = {}
        self._history_exact: dict[tuple[Security, InputSpec], History] = {}
        self._history_by_scope: dict[tuple[Security, InputSpec], History] = {}
        self._history_errors: dict[tuple[Security, InputSpec], Problem] = {}
        self._facts: _FieldSubsetStore[SecurityFacts] = _FieldSubsetStore()
        self._quotes: _FieldSubsetStore[Quote] = _FieldSubsetStore()
        self._contexts: dict[tuple[PositionKey, date, Decimal | None, bool], tuple[PositionContext, Stamp]] = {}
        self._holding_peaks: dict[tuple[PositionKey, date], tuple[Decimal, Stamp]] = {}
        self._dependencies: dict[
            tuple[str, tuple[tuple[str, float | str], ...], KlineInput | None, tuple[str, ...]], Dependencies
        ] = {}
        self._formula_keys: dict[str, tuple[str, tuple[tuple[str, float | str], ...]]] = {}
        self._limit_events: dict[tuple[date, ...], LimitEvents] = {}
        self._closing_events: dict[tuple[Security, tuple[date, ...]], LimitEvents] = {}
        self._boards: dict[date, DragonBoard] = {}
        self._unit_positions: dict[str, tuple[dict[Security, Position], Stamp]] = {}
        self._units: dict[str, tuple[Unit | None, Stamp]] = {}
        self._unit_day_start: dict[tuple[str, date], tuple[dict[Security, int], Stamp]] = {}
        self._unit_trade_fills: dict[str, tuple[tuple[FillRecord, ...], Stamp]] = {}
        self._unit_open_orders: dict[str, tuple[tuple[OpenOrderSnapshot, ...], Stamp]] = {}
        self._position_advice: dict[date, tuple[Decimal, Stamp]] = {}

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

    def lookup_history(self, sec: Security, spec: InputSpec) -> History | Problem | None:
        """
        查找覆盖目标窗口的本轮历史 K 线或已缓存的成员级失败记录。
        """
        err_key = (sec, spec)
        prior_err = self._history_errors.get(err_key)
        if prior_err is not None:
            return prior_err
        exact = self._history_exact.get(err_key)
        if exact is not None:
            return exact
        scope_key = (sec, replace(spec, window=0))
        cached = self._history_by_scope.get(scope_key)
        if cached is not None and len(cached.bars) >= spec.window:
            sliced = cached if cached.spec == spec else replace(cached, spec=spec, bars=cached.bars[-spec.window :])
            self._history_exact[err_key] = sliced
            return sliced
        return None

    def store_history(self, sec: Security, spec: InputSpec, value: History | Problem) -> None:
        """
        记录指定证券与窗口规格在本轮取得的升序历史 K 线或可缓存的成员级失败。
        """
        err_key = (sec, spec)
        if isinstance(value, Problem):
            if value.code in {"history_short", "warmup_short"} or (
                value.code in {"missing_input", "expired"} and value.subject == sec
            ):
                self._history_errors[err_key] = value
            return
        self._history_exact[err_key] = value
        scope_key = (sec, replace(spec, window=0))
        cached = self._history_by_scope.get(scope_key)
        if cached is None or len(value.bars) >= len(cached.bars):
            self._history_by_scope[scope_key] = value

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

    def has_closing_events(self, sec: Security, days: tuple[date, ...]) -> bool:
        """
        判断本轮缓存是否已存有指定证券与交易日序列的补充收盘封板事件。
        """
        return (sec, days) in self._closing_events

    def store_closing_events(self, sec: Security, days: tuple[date, ...], events: LimitEvents) -> None:
        """
        将批量补算得到的收盘封板事件写入本轮缓存。
        """
        self._closing_events[(sec, days)] = events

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

    def invalidate_units(self, unit_ids: Iterable[str] | None = None) -> None:
        """
        清除本轮缓存的交易单元快照，使设置单元仓位节点生效后的下游节点读取最新上限。
        """
        if unit_ids is None:
            self._units.clear()
            return
        for uid in unit_ids:
            self._units.pop(uid, None)

    def lookup_position_advice(self, trading_date: date) -> tuple[Decimal, Stamp] | None:
        """
        查找本轮已确认缓存的当日外部建议仓位比例及采集依据。
        """
        return self._position_advice.get(trading_date)

    def store_position_advice(self, trading_date: date, position_pct: Decimal, stamp: Stamp) -> None:
        """
        缓存本轮已确认的当日外部建议仓位比例及采集依据。
        """
        self._position_advice[trading_date] = (position_pct, stamp)

    def get_or_compute_signal(self, key: tuple[object, ...], compute: Callable[[], bool]) -> bool:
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
        out_keys: Sequence[tuple[str, tuple[object, ...]]],
        compute: Callable[[], dict[str, float]],
        key_for_output: Callable[[str], tuple[object, ...]],
    ) -> dict[str, float]:
        """
        复用本轮公式命名输出数值；任一选定输出未命中时一次求值并写入全部输出。
        """
        if any(key not in self._values for _, key in out_keys):
            computed = compute()
            for out_name, out_val in computed.items():
                self._values[key_for_output(out_name)] = float(out_val)
        return {out_name: float(self._values[key]) for out_name, key in out_keys}


@dataclass
class Evidence:
    """
    原绝对期限只可缩短；以输入标识去重保留沿途采集依据及生效截止原因。
    """

    deadline: datetime
    stamps: dict[str, Stamp] = field(default_factory=dict)
    deadline_reason: str = "本轮最长运行期限"

    def tighten(self, deadline: datetime, reason: str) -> None:
        """
        仅在给定截止时刻更早时收紧当前证据期限并更新来源说明。
        """
        if deadline < self.deadline:
            self.deadline = deadline
            self.deadline_reason = reason

    def merge(self, other: Evidence) -> None:
        """
        合并另一份证据的输入时间戳并取更早截止时刻。
        """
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
class PortDelivery:
    """
    单个输出端口（或终端节点自身）在节点一次计算后产出的成员集合。
    """

    port_id: str
    delivered: tuple[Member, ...] = ()
    skipped: tuple[Member, ...] = ()


@dataclass(frozen=True)
class NodeExecution:
    """
    单个节点一次计算完成的全部出口交付与节点状态；提交前不向任何出口或存储写入部分结果。
    """

    status: Literal["succeeded", "partial", "not_computable", "failed"]
    deliveries: tuple[PortDelivery, ...]
    problem: Problem | None = None
    total: int | None = None
    skipped_total: int | None = None
    gating: RouteGatingInput | None = None
    watchlist_diff: WatchlistDiff | None = None
    set_stats: tuple[SetStatSummary, ...] = ()
    position_limit_actions: tuple[PositionLimitActionRecord, ...] = ()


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


@dataclass(frozen=True)
class LeafResult:
    """
    公式叶子求值的单主体结果。
    """

    member: Member
    value: float | bool | None = None
    problem: Problem | None = None


@dataclass(frozen=True)
class OperandResult:
    """
    单个操作数求值的单主体结果与可选集合统计快照。
    """

    member: Member
    value: float | None = None
    problem: Problem | None = None
    data_backed: bool = False
    stat_summary: SetStatSummary | None = None


@dataclass(frozen=True)
class ComparisonOutcome:
    """
    单条数值比较求值的单主体三值判定及两侧实测值快照。
    """

    member: Member
    status: ConditionStatus
    measurement: ComparisonMeasurement
    problem: Problem | None = None
    data_backed: bool = False


@dataclass(frozen=True)
class EvalOutcome:
    """
    条件节点（条件组或叶子比较）的单主体求值输出。
    """

    member: Member
    evaluation: ConditionEvaluation
    data_backed: bool = False


def collapse_by_security(members: Iterable[Member]) -> tuple[Member, ...]:
    """
    将分单元展开评估后的成员按证券身份收拢合并，去重保留通过的单元归属、持仓、在途委托与计算字段。
    """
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
                trade_restricted=all(item.trade_restricted for item in items),
                problem=replace(first.problem, subject=sec) if first.problem is not None else None,
            )
        )
    return tuple(collapsed)


def value_spec_uses_position(spec: ValueSpec) -> bool:
    """
    判断数值规格是否引用了依赖当前单元口径的持仓、单元、交易事实或在途委托字段。
    """
    if isinstance(spec, FieldRefValue):
        if spec.namespace in UNIT_SCOPED_NAMESPACES and spec.unit_scope == "current":
            return True
        if spec.fallback is not None:
            return value_spec_uses_position(spec.fallback)
        return False
    if isinstance(spec, ExpressionValue):
        try:
            sel = compile_expression(
                spec.text,
                spec.input_spec,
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
            return value_spec_uses_position(spec.fallback)
        return False
    if isinstance(spec, FormulaOutputValue):
        for p in spec.use.parameters.values():
            if value_spec_uses_position(p):
                return True
        if spec.fallback is not None:
            return value_spec_uses_position(spec.fallback)
    if isinstance(spec, SetStatValue):
        if spec.target is not None and value_spec_uses_position(spec.target):
            return True
        if spec.condition is not None:
            for cond in iter_conditions(spec.condition):
                if value_spec_uses_position(cond.left) or value_spec_uses_position(cond.comparison.threshold):
                    return True
                if cond.comparison.upper is not None and value_spec_uses_position(cond.comparison.upper):
                    return True
        if spec.fallback is not None:
            return value_spec_uses_position(spec.fallback)
    return False


def value_spec_is_realtime(
    spec: ValueSpec,
    snapshots: Mapping[str, FormulaSnapshot],
    formulas: Formulas,
    computed_names: frozenset[str],
) -> bool:
    """
    判断数值规格在求值时是否依赖实时行情（实时报价或盘中未完成 K 线）。
    """
    if isinstance(spec, ConstantValue):
        return False
    if isinstance(spec, FieldRefValue):
        if spec.namespace == "market" and spec.field in LIVE_QUOTE_FIELDS:
            return True
        if spec.fallback is not None:
            return value_spec_is_realtime(spec.fallback, snapshots, formulas, computed_names)
        return False
    if isinstance(spec, ExpressionValue):
        try:
            sel = compile_expression(
                spec.text,
                spec.input_spec,
                external_variables=set(BUILTIN_EXPRESSION_FIELD_MAP) | set(computed_names),
            )
            if set(sel.deps.current_fields) & LIVE_QUOTE_FIELDS:
                return True
        except Rejected:
            pass
        if spec.fallback is not None:
            return value_spec_is_realtime(spec.fallback, snapshots, formulas, computed_names)
        return False
    if isinstance(spec, SetStatValue):
        if spec.target is not None and value_spec_is_realtime(spec.target, snapshots, formulas, computed_names):
            return True
        if spec.fallback is not None:
            return value_spec_is_realtime(spec.fallback, snapshots, formulas, computed_names)
        return False
    snap = snapshots[dump(spec.use)]
    deps = formulas.dependencies(snap.definition, snap.use)
    if isinstance(deps, Dependencies) and (set(deps.current_fields) & LIVE_QUOTE_FIELDS):
        return True
    for param in spec.use.parameters.values():
        if value_spec_is_realtime(param, snapshots, formulas, computed_names):
            return True
    if spec.fallback is not None:
        return value_spec_is_realtime(spec.fallback, snapshots, formulas, computed_names)
    return False


class BatchEvaluator:
    """
    单节点单轮批处理求值器：通过单轮共享的 RoundCache 跨规则、跨分流节点与排序节点复用历史、事实、
    实时报价、持仓上下文与因子输出，隔离成员级不可计算错误并立即上抛公共失败。
    """

    def __init__(
        self,
        env: NodeEvalEnv,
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
        self.env = env
        self.market = env.market
        self.node_id = node_id
        self.all_rows = rows
        self.raw_input_rows = rows if raw_input_rows is None else raw_input_rows
        self.per_unit = per_unit
        self.round_cache = cache
        self.evidence = evidence
        self.ttl = ttl
        self.check = check
        self.now = env.clock.now()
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

    @property
    def deadline(self) -> datetime:
        """
        返回当前节点的有效截止时刻。
        """
        return self.evidence.deadline

    def record_set_stat(self, key: str, summary: SetStatSummary) -> None:
        """
        记录本节点求值产生的单条集合统计汇总。
        """
        self._set_stats[key] = summary

    def set_stat_summaries(self) -> tuple[SetStatSummary, ...]:
        """
        返回本节点求值产生的全部集合统计汇总。
        """
        return tuple(self._set_stats.values())

    def add_member_evidence(self, subject: Subject, stamp: Stamp, ttl: int | None = None) -> None:
        """
        向指定成员的输入依据集合追加时间戳并按可选 TTL 缩短该成员证据期限。
        """
        self.member_evidence[subject].add(stamp, ttl)

    def _formula_key(self, snap: FormulaSnapshot) -> tuple[str, tuple[tuple[str, float | str], ...]]:
        return self.round_cache.formula_key(snap)

    def _get_dependencies(self, eval_snap: FormulaSnapshot) -> Dependencies:
        return self.round_cache.get_dependencies(
            eval_snap,
            lambda: self.env.formulas.dependencies(eval_snap.definition, eval_snap.use),
        )

    def _value_cache_key(
        self, eval_snap: FormulaSnapshot, output: str | None, subject: Subject, inputs: FormulaInputs
    ) -> tuple[object, ...]:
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
        )

    def lookup_facts(self, security: Security, fields: frozenset[str]) -> SecurityFacts | Problem | None:
        """
        从本轮缓存查找覆盖目标字段集合的证券辅助事实。
        """
        return self.round_cache.lookup_facts(security, fields)

    def lookup_quote(self, security: Security, fields: frozenset[str]) -> Quote | Problem | None:
        """
        从本轮缓存查找覆盖目标字段集合的实时报价。
        """
        return self.round_cache.lookup_quote(security, fields)

    def get_history(self, security: Security, spec: InputSpec, member: Member) -> History:
        """
        获取并按本轮缓存复用指定证券的历史 K 线窗口。
        """
        sub = member.subject
        return self.round_cache.get_history(
            security,
            spec,
            lambda: self.env.market.history(security, spec, self.now, self.evidence.deadline),
            cacheable_error=lambda exc: (
                exc.problem.code in {"history_short", "warmup_short"}
                or (exc.problem.code in {"missing_input", "expired"} and exc.problem.subject in (sub, security))
            ),
        )

    def get_position_context(
        self, pos_key: PositionKey, last_price: Decimal | None, need_held_days: bool, subject: Subject
    ) -> PositionContext:
        """
        按本轮缓存复用指定持仓键的持仓上下文并登记依据时间戳。
        """
        proof = self.member_evidence[subject]

        def load() -> tuple[PositionContext, Stamp]:
            ctx = self.env.read_position_context(pos_key, self.day, last_price, need_held_days=need_held_days)
            ctx_stamp = Stamp(identity(), self.env.clock.now(), None, self.day, "ledger.context")
            return ctx, ctx_stamp

        ctx, ctx_stamp = self.round_cache.get_context((pos_key, self.day, last_price, need_held_days), load)
        proof.add(ctx_stamp)
        return ctx

    def get_unit_positions(self, unit_id: str, subject: Subject) -> dict[Security, Position]:
        """
        按本轮缓存读取指定交易单元的持仓映射并登记依据时间戳。
        """
        proof = self.member_evidence[subject]

        def load() -> tuple[dict[Security, Position], Stamp]:
            self.check()
            try:
                positions = self.env.read_unit_positions(unit_id, as_of=self.day)
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.env.clock.now(), None, self.day, "ledger.positions")
            return {p.position.security: p for p in positions}, stamp

        by_sec, stamp = self.round_cache.get_unit_positions(unit_id, load)
        proof.add(stamp, self.ttl)
        return by_sec

    def get_unit(self, unit_id: str, subject: Subject) -> Unit | None:
        """
        按本轮缓存读取指定交易单元快照并登记依据时间戳。
        """
        proof = self.member_evidence[subject]

        def load() -> tuple[Unit | None, Stamp]:
            self.check()
            try:
                found = self.env.read_unit(unit_id)
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.env.clock.now(), None, self.day, "ledger.units")
            return found, stamp

        unit, stamp = self.round_cache.get_unit(unit_id, load)
        proof.add(stamp, self.ttl)
        return unit

    def get_unit_day_start(self, unit_id: str, subject: Subject) -> dict[Security, int]:
        """
        按本轮缓存读取指定交易单元的日初持仓股数基线并登记依据时间戳。
        """
        proof = self.member_evidence[subject]

        def load() -> tuple[dict[Security, int], Stamp]:
            self.check()
            try:
                baseline = self.env.read_unit_day_start(unit_id, as_of=self.day)
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.env.clock.now(), None, self.day, "ledger.day_start")
            return {pk.security: shares for pk, shares in baseline.items()}, stamp

        by_sec, stamp = self.round_cache.get_unit_day_start((unit_id, self.day), load)
        proof.add(stamp, self.ttl)
        return by_sec

    def get_unit_trade_fills(self, unit_id: str, subject: Subject) -> tuple[FillRecord, ...]:
        """
        按本轮缓存读取指定交易单元的成交记录并登记依据时间戳。
        """
        proof = self.member_evidence[subject]

        def load() -> tuple[tuple[FillRecord, ...], Stamp]:
            self.check()
            unit = self.get_unit(unit_id, subject)
            if unit is None:
                fills: tuple[FillRecord, ...] = ()
            else:
                try:
                    fills = self.env.read_unit_trade_fills(unit)
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.env.clock.now(), None, self.day, "execution.fills")
            return fills, stamp

        fills, stamp = self.round_cache.get_unit_trade_fills(unit_id, load)
        proof.add(stamp, self.ttl)
        return fills

    def get_unit_open_orders(self, unit_id: str, subject: Subject) -> tuple[OpenOrderSnapshot, ...]:
        """
        按本轮缓存读取指定交易单元的在途委托快照并登记依据时间戳。
        """
        proof = self.member_evidence[subject]

        def load() -> tuple[tuple[OpenOrderSnapshot, ...], Stamp]:
            self.check()
            unit = self.get_unit(unit_id, subject)
            if unit is None:
                orders: tuple[OpenOrderSnapshot, ...] = ()
            else:
                try:
                    orders = self.env.read_unit_open_orders(unit)
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            stamp = Stamp(identity(), self.env.clock.now(), None, self.day, "execution.open_orders")
            return orders, stamp

        orders, stamp = self.round_cache.get_unit_open_orders(unit_id, load)
        proof.add(stamp, self.ttl)
        return orders

    def get_position_advice(self) -> tuple[Decimal, Stamp]:
        """
        读取并按本轮缓存复用当日外部仓位建议；尚未发布完成时抛出 AdvicePending 触发挂起重试。
        """
        cached = self.round_cache.lookup_position_advice(self.day)
        if cached is not None:
            return cached
        self.check()
        try:
            result = self.env.read_position_advice(self.day, self.evidence.deadline)
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
        wait_deadline = self.evidence.deadline
        wait_reason = self.evidence.deadline_reason
        if result.cutoff is not None and result.cutoff < wait_deadline:
            wait_deadline = result.cutoff
            wait_reason = "仓位建议发布截止"
        if self.env.clock.now() >= wait_deadline or result.received_at >= wait_deadline:
            raise Rejected(Problem("timeout", f"仓位建议响应晚于{wait_reason}", node_id=self.node_id))
        if result.status == "pending":
            raise AdvicePending(result, wait_deadline, wait_reason)
        if result.position_pct is None:
            raise Rejected(Problem("missing_input", "仓位建议缺少有效目标比例", node_id=self.node_id))
        stamp = Stamp(
            result.snapshot_id or identity(),
            result.received_at,
            result.available_at,
            self.day,
            f"advice:{result.plugin_id}",
        )
        self.round_cache.store_position_advice(self.day, result.position_pct, stamp)
        return result.position_pct, stamp

    def compute_unit_valuation(
        self, unit_id: str, subject: Subject
    ) -> tuple[Decimal | None, Decimal | None, Problem | None]:
        """
        计算指定交易单元当前全部持仓市值与总资产（现金加持仓市值）。
        """
        proof = self.member_evidence[subject]
        unit = self.get_unit(unit_id, subject)
        if unit is None:
            return None, None, Problem("missing_input", f"交易单元 {unit_id} 不存在", node_id=self.node_id)
        positions = self.get_unit_positions(unit_id, subject)
        if not positions:
            return Decimal(0), unit.cash, None
        need_set = frozenset(("last",))
        missing_secs = tuple(sec for sec in positions if self.lookup_quote(sec, need_set) is None)
        if missing_secs:
            self.check()
            try:
                collected = self.env.market.quote_many(missing_secs, self.evidence.deadline, fields=("last",))
            except Rejected as exc:
                raise Rejected(replace(exc.problem, node_id=self.node_id)) from exc
            for sec, q_val in collected.items():
                self.round_cache.store_quote(sec, need_set, q_val)
        total_mv = Decimal(0)
        for sec, pos in positions.items():
            q = self.lookup_quote(sec, need_set)
            if isinstance(q, Problem):
                if q.code not in MEMBER_EVAL_ERROR_CODES:
                    raise Rejected(replace(q, node_id=self.node_id, field="last"))
                return None, None, replace(q, node_id=self.node_id)
            if q is None or q.last is None or not q.last.is_finite() or q.last <= 0:
                return (
                    None,
                    None,
                    Problem(
                        "missing_input",
                        f"单元持仓 {sec.market}.{sec.code} 缺少有效最新价，无法计算单元市值与总资产",
                        node_id=self.node_id,
                        field="last",
                    ),
                )
            proof.add(q.stamp, self.ttl)
            total_mv += q.last * pos.shares
        return total_mv, unit.cash + total_mv, None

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
        if problem.code not in MEMBER_EVAL_ERROR_CODES:
            raise Rejected(problem) from exc
        return problem

    def fetch_facts_batch(
        self,
        members: Sequence[Member],
        fields: Sequence[str],
        *,
        security_override: Security | None = None,
        formula_id: str | None = None,
    ) -> None:
        """
        批量拉取缺失证券的辅助事实字段并写入本轮缓存。
        """
        fact_fields = tuple(fields)
        if not fact_fields:
            return
        if security_override is not None:
            securities: tuple[Security, ...] = (security_override,) if members else ()
        else:
            securities = tuple(
                dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in members)
            )
        if not securities:
            return
        fact_field_set = frozenset(fact_fields)
        needed = tuple(sec for sec in securities if self.lookup_facts(sec, fact_field_set) is None)
        if not needed:
            return
        self.check()
        try:
            collected = self.env.market.facts_many(needed, self.evidence.deadline, fields=fact_fields)
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id, formula_id=formula_id)) from exc
        for sec, value in collected.items():
            self.round_cache.store_facts(sec, fact_field_set, value)

    def fetch_history_batch(
        self,
        members: Sequence[Member],
        spec: InputSpec,
        *,
        security_override: Security | None = None,
        formula_id: str | None = None,
    ) -> dict[Security, Problem]:
        """
        批量拉取缺失证券的历史 K 线窗口并写入本轮缓存；不可缓存的成员级错误原样返回供后续统一归类。
        """
        if security_override is not None:
            securities: tuple[Security, ...] = (security_override,) if members else ()
        else:
            securities = tuple(
                dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in members)
            )
        if not securities:
            return {}
        needed = tuple(sec for sec in securities if self.round_cache.lookup_history(sec, spec) is None)
        if not needed:
            return {}
        self.check()
        try:
            collected = self.env.market.history_many(needed, spec, self.now, self.evidence.deadline)
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id, formula_id=formula_id)) from exc
        transient_errors: dict[Security, Problem] = {}
        for sec, value in collected.items():
            if isinstance(value, Problem):
                if value.code in {"history_short", "warmup_short"} or (
                    value.code in {"missing_input", "expired"} and value.subject == sec
                ):
                    self.round_cache.store_history(sec, spec, value)
                else:
                    transient_errors[sec] = value
            else:
                self.round_cache.store_history(sec, spec, value)
        return transient_errors

    def fetch_quotes_batch(
        self,
        members: Sequence[Member],
        fields: Sequence[str],
        *,
        security_override: Security | None = None,
        formula_id: str | None = None,
    ) -> None:
        """
        批量拉取缺失证券的实时报价字段并写入本轮缓存。
        """
        current_fields = tuple(fields)
        if not current_fields:
            return
        if security_override is not None:
            securities: tuple[Security, ...] = (security_override,) if members else ()
        else:
            securities = tuple(
                dict.fromkeys(m.subject.security if isinstance(m.subject, PositionKey) else m.subject for m in members)
            )
        if not securities:
            return
        need_field_set = frozenset(current_fields)
        missing = tuple(sec for sec in securities if self.lookup_quote(sec, need_field_set) is None)
        if not missing:
            return
        self.check()
        try:
            collected = self.env.market.quote_many(missing, self.evidence.deadline, fields=current_fields)
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id, formula_id=formula_id)) from exc
        for sec, q_val in collected.items():
            self.round_cache.store_quote(sec, need_field_set, q_val)

    def fetch_closing_events_batch(
        self,
        rows: Sequence[Member],
        dep: Dependencies,
        *,
        formula_id: str | None = None,
        security_override: Security | None = None,
    ) -> None:
        """
        当底层行情实现支持批量收盘封板补算时，在逐成员求值前一次性预取并写入本轮缓存。
        """
        if not (dep.event_days and dep.needs_sealed and rows):
            return
        batch_fn = getattr(self.env.market, "supplement_limit_events_many", None)
        if not callable(batch_fn):
            return
        cutoff = closed_session_cutoff(self.now.astimezone(BEIJING))
        days = self.env.market.previous_trading_days(cutoff, dep.event_days)
        missing_secs: list[Security] = []
        seen: set[Security] = set()
        for m in rows:
            sub = m.subject
            sec = security_override or (sub.security if isinstance(sub, PositionKey) else sub)
            if sec not in seen and not self.round_cache.has_closing_events(sec, days):
                seen.add(sec)
                missing_secs.append(sec)
        if not missing_secs:
            return
        self.check()
        try:
            base_events = self.round_cache.get_limit_events(
                days, lambda: self.env.market.limit_events(days, self.now, self.evidence.deadline)
            )
            supplemented = cast(
                Mapping[Security, LimitEvents],
                batch_fn(tuple(missing_secs), base_events, self.now, self.evidence.deadline),
            )
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=self.node_id, formula_id=formula_id)) from exc
        for sec, ev in supplemented.items():
            self.round_cache.store_closing_events(sec, days, ev)

    def acquire_static_inputs(
        self,
        m: Member,
        dep: Dependencies,
        spec: InputSpec | None,
        *,
        security_override: Security | None = None,
        history_errors: Mapping[Security, Problem] | None = None,
    ) -> FormulaInputs:
        """
        为单个成员固定公式或表达式所需的静态输入（辅助事实、历史 K 线、涨停事件与龙虎榜）。
        """
        self.check()
        sub = m.subject
        sec = security_override or (sub.security if isinstance(sub, PositionKey) else sub)
        proof = self.member_evidence[sub]
        h = f = None
        if dep.fact_fields:
            value = self.lookup_facts(sec, frozenset(dep.fact_fields))
            assert value is not None
            if isinstance(value, Problem):
                raise Rejected(value)
            f = value
            proof.add(f.stamp)
            if f.finance_stamp:
                proof.add(f.finance_stamp)
        if dep.history_fields or dep.minimum_bars:
            if history_errors and sec in history_errors:
                raise Rejected(history_errors[sec])
            assert spec is not None
            h = self.get_history(sec, spec, m)
            proof.add(h.stamp, self.ttl if any(not b.complete for b in h.bars) else None)
        events = None
        if dep.event_days:
            cutoff = closed_session_cutoff(self.now.astimezone(BEIJING))
            days = self.env.market.previous_trading_days(cutoff, dep.event_days)
            events = self.round_cache.get_limit_events(
                days, lambda: self.env.market.limit_events(days, self.now, self.evidence.deadline)
            )
            proof.add(events.stamp)
            if dep.needs_sealed:
                base_events = events
                events = self.round_cache.get_closing_events(
                    sec,
                    days,
                    lambda: self.env.market.supplement_limit_events(sec, base_events, self.now, self.evidence.deadline),
                )
                proof.add(events.stamp)
        boards: tuple[DragonBoard, ...] = ()
        if dep.board_days:
            cutoff = closed_session_cutoff(self.now.astimezone(BEIJING))
            days = self.env.market.previous_trading_days(cutoff, dep.board_days)
            boards = self.round_cache.get_boards(
                days, lambda needed: self.env.market.dragon_boards(needed, self.now, self.evidence.deadline)
            )
            for board in boards:
                proof.add(board.stamp)
        return FormulaInputs(sub, h, None, None, f, events, boards)

    def attach_live_inputs(
        self,
        m: Member,
        base: FormulaInputs,
        dep: Dependencies,
        quote_fields: frozenset[str],
        *,
        security_override: Security | None = None,
    ) -> FormulaInputs:
        """
        为单个成员挂载实时行情报价、持仓上下文与持仓期间最高价。
        """
        self.check()
        sub = m.subject
        sec = security_override or (sub.security if isinstance(sub, PositionKey) else sub)
        proof = self.member_evidence[sub]
        q = p = None
        needs_return = "return_pct" in dep.position_fields
        if dep.current_fields or needs_return:
            value = self.lookup_quote(sec, quote_fields)
            assert value is not None
            if isinstance(value, Problem):
                raise Rejected(value)
            q = value
            live = needs_return or bool(set(dep.current_fields) & LIVE_QUOTE_FIELDS)
            proof.add(q.stamp, self.ttl if live else None)
            if "main_net_inflow" in dep.current_fields and q.flow_stamp is not None:
                proof.add(q.flow_stamp, self.ttl)
        if dep.position_fields:
            pos_key = position_subject(m)
            if pos_key is None:
                raise Rejected(
                    Problem(
                        "missing_input",
                        "当前证券缺少明确持仓归属，无法计算持仓字段",
                        node_id=self.node_id,
                        subject=sub,
                    )
                )
            p = self.get_position_context(
                pos_key,
                q.last if q and needs_return else None,
                "held_days" in dep.position_fields,
                sub,
            )
            if "holding_high" in dep.position_fields:
                pos_ctx = p
                p, peak_stamp = self.round_cache.get_holding_peak(
                    pos_ctx,
                    lambda: holding_peak(
                        self.env.market,
                        pos_ctx,
                        self.now,
                        self.evidence.deadline,
                        history_loader=lambda s, sp, at, dl: self.round_cache.get_history(
                            s, sp, lambda: self.env.market.history(s, sp, at, dl)
                        ),
                    ),
                )
                proof.add(peak_stamp, self.ttl)
        return replace(base, current=q, position=p)

    def resolved_member(self, member: Member) -> Member:
        """
        成员优先保留来源证券，仅在缺名时使用本轮已有的行情事实。
        """
        if member.security.name:
            return member
        name = self.round_cache.resolved_name(member.security)
        return member.with_name(name) if name else member

    def check_deadline(self, deadline: datetime) -> None:
        """
        检查中断标志及指定截止时刻，超时时抛出 expired 拒绝。
        """
        self.check()
        if self.env.clock.now() >= deadline:
            raise Rejected(Problem("expired", "固定输入在计算前已过期"))

    def evaluate_leaf(
        self,
        rows: list[Member],
        snap: FormulaSnapshot,
        output: str | None = None,
        *,
        security_override: Security | None = None,
        parameter_values: Mapping[Subject, dict[str, float | Problem]] | None = None,
    ) -> dict[Subject, LeafResult]:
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

        self.fetch_facts_batch(
            rows, dep.fact_fields, formula_id=snap.use.formula_id, security_override=effective_security
        )
        history_errors: dict[Security, Problem] = {}
        market_spec: InputSpec | None = None
        if dep.history_fields or dep.minimum_bars:
            assert eval_snap.use.inputs is not None
            market_spec = eval_snap.use.inputs.to_market_spec(dep.minimum_bars)
            history_errors = self.fetch_history_batch(
                rows, market_spec, formula_id=snap.use.formula_id, security_override=effective_security
            )
        self.fetch_closing_events_batch(rows, dep, formula_id=snap.use.formula_id, security_override=effective_security)
        for m in rows:
            try:
                fixed[m.subject] = self.acquire_static_inputs(
                    m,
                    dep,
                    market_spec,
                    security_override=effective_security,
                    history_errors=history_errors,
                )
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc, output)

        current_fields = tuple(
            sorted(set(dep.current_fields) | ({"last"} if "return_pct" in dep.position_fields else set()))
        )
        need_field_set = frozenset(current_fields)
        self.fetch_quotes_batch(
            [m for m in rows if m.subject not in member_problems],
            current_fields,
            formula_id=snap.use.formula_id,
            security_override=effective_security,
        )
        for m in rows:
            if m.subject in member_problems:
                continue
            try:
                attached = self.attach_live_inputs(
                    m, fixed[m.subject], dep, need_field_set, security_override=effective_security
                )
                if parameter_values and m.subject in parameter_values:
                    attached = replace(attached, parameter_values=parameter_values[m.subject])
                fixed[m.subject] = attached
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc, output)

        has_dynamic = bool(dep.dynamic_parameters or parameter_values)
        outcomes: dict[Subject, LeafResult] = {}
        for m in rows:
            sub = m.subject
            resolved = self.resolved_member(m)
            if sub in member_problems:
                outcomes[sub] = LeafResult(resolved, problem=member_problems[sub])
                continue
            proof = self.member_evidence[sub]
            self.check_deadline(min(self.evidence.deadline, proof.deadline))
            i = fixed[sub]
            if has_dynamic:
                try:
                    if output is None:
                        val: bool | float = self.env.formulas.matches(eval_snap, i)
                    else:
                        val = float(self.env.formulas.evaluate(eval_snap, i)[output])
                except Rejected as exc:
                    outcomes[sub] = LeafResult(resolved, problem=self._classify_eval_error(snap, sub, exc, output))
                    continue
                if output is None:
                    assert isinstance(val, bool)
                    outcomes[sub] = LeafResult(resolved, value=val)
                else:
                    outcomes[sub] = LeafResult(resolved, value=float(val))
                continue
            key = self._value_cache_key(eval_snap, output, sub, i)
            try:
                if output is None:
                    cached_sig = self._cached_signal(eval_snap, i, key)
                    outcomes[sub] = LeafResult(resolved, value=cached_sig)
                else:
                    out_map = self._cached_outputs(eval_snap, sub, i, ((output, key),))
                    outcomes[sub] = LeafResult(resolved, value=float(out_map[output]))
            except Rejected as exc:
                outcomes[sub] = LeafResult(resolved, problem=self._classify_eval_error(snap, sub, exc, output))
        return outcomes

    def _cached_signal(self, eval_snap: FormulaSnapshot, inputs: FormulaInputs, key: tuple[object, ...]) -> bool:
        return self.round_cache.get_or_compute_signal(key, lambda: self.env.formulas.matches(eval_snap, inputs))

    def _cached_outputs(
        self,
        eval_snap: FormulaSnapshot,
        subject: Subject,
        inputs: FormulaInputs,
        out_keys: Sequence[tuple[str, tuple[object, ...]]],
    ) -> dict[str, float]:
        return self.round_cache.get_or_compute_outputs(
            out_keys,
            lambda: self.env.formulas.evaluate(eval_snap, inputs),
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
        self.fetch_facts_batch(
            rows, dep.fact_fields, formula_id=snap.use.formula_id, security_override=effective_security
        )
        history_errors: dict[Security, Problem] = {}
        market_spec: InputSpec | None = None
        if dep.history_fields or dep.minimum_bars:
            assert eval_snap.use.inputs is not None
            market_spec = eval_snap.use.inputs.to_market_spec(dep.minimum_bars)
            history_errors = self.fetch_history_batch(
                rows, market_spec, formula_id=snap.use.formula_id, security_override=effective_security
            )
        self.fetch_closing_events_batch(rows, dep, formula_id=snap.use.formula_id, security_override=effective_security)
        for m in rows:
            try:
                fixed[m.subject] = self.acquire_static_inputs(
                    m,
                    dep,
                    market_spec,
                    security_override=effective_security,
                    history_errors=history_errors,
                )
            except Rejected as exc:
                member_problems[m.subject] = self._classify_input_error(snap, m, exc)
        current_fields = tuple(
            sorted(set(dep.current_fields) | ({"last"} if "return_pct" in dep.position_fields else set()))
        )
        need_field_set = frozenset(current_fields)
        self.fetch_quotes_batch(
            [m for m in rows if m.subject not in member_problems],
            current_fields,
            formula_id=snap.use.formula_id,
            security_override=effective_security,
        )
        for m in rows:
            if m.subject in member_problems:
                continue
            try:
                attached = self.attach_live_inputs(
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
            self.check_deadline(min(self.evidence.deadline, proof.deadline))
            inputs_sub = fixed[sub]
            try:
                if has_dynamic:
                    computed_map = {k: float(v) for k, v in self.env.formulas.evaluate(eval_snap, inputs_sub).items()}
                else:
                    out_keys = [
                        (out_name, self._value_cache_key(eval_snap, out_name, sub, inputs_sub))
                        for out_name in eval_snap.use.outputs
                    ]
                    computed_map = self._cached_outputs(eval_snap, sub, inputs_sub, out_keys)
            except Rejected as exc:
                outcomes[sub] = (resolved, None, self._classify_eval_error(snap, sub, exc))
                continue
            outcomes[sub] = (resolved, computed_map, None)
        return outcomes

    def finalize_evidence(self, valid_subjects: Iterable[Subject]) -> None:
        """
        仅将最终有效计算成员的输入依据并入节点证据，避免不可计算成员的旧报价误缩短有效成员期限。
        """
        for sub in valid_subjects:
            proof = self.member_evidence[sub]
            self.evidence.merge(proof)
        self.check_deadline(self.evidence.deadline)


def member_expression_variables(
    member: Member,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
    now: datetime,
) -> dict[str, float | Problem]:
    """
    收集成员上下文中供内联表达式直接引用的命名计算字段、来源命中数、股票池快照、事件与排序变量。
    """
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


def resolve_dynamic_params(
    use: FormulaUse,
    members: list[Member],
    evaluator: BatchEvaluator,
    snapshots: Mapping[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> tuple[dict[Subject, dict[str, float | Problem]], dict[Subject, Member]]:
    """
    为公式引用的动态参数绑定逐成员求值，返回每成员参数映射及更新后的成员字典。
    """
    current_members = {m.subject: m for m in members}
    param_values: dict[Subject, dict[str, float | Problem]] = {m.subject: {} for m in members}
    for param_name, raw in use.parameters.items():
        if isinstance(raw, ConstantValue):
            continue
        evaluated = evaluate_operand(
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


def apply_missing_fallback(
    fallback: ValueSpec | None,
    out: dict[Subject, OperandResult],
    members: list[Member],
    evaluator: BatchEvaluator,
    snapshots: Mapping[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
    fallback_codes: frozenset[str] = frozenset({"missing_input"}),
) -> dict[Subject, OperandResult]:
    """
    对成员级缺失结果应用显式替代值；不得掩盖公共行情故障或其他非缺失错误。
    """
    if fallback is None:
        return out
    missing_members = [
        res.member
        for m in members
        if (res := out[m.subject]).problem is not None and res.problem.code in fallback_codes
    ]
    if not missing_members:
        return out
    fb_map = evaluate_operand(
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


def evaluate_expression_value(
    op: ExpressionValue,
    members: list[Member],
    evaluator: BatchEvaluator,
    *,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, OperandResult]:
    """
    按批求值内联表达式操作数，自动解析内置业务字段变量并复用本轮行情与事实缓存。
    """
    ext_vars: set[str] = set(BUILTIN_EXPRESSION_FIELD_MAP)
    for m in members:
        ext_vars.update(cv.name for cv in m.computed_fields)
        ext_vars.update(local_computed.get(m.subject, ()))
        if m.watchlist_snapshot is not None:
            ext_vars.update(sf.name for sf in m.watchlist_snapshot.snapshot_fields)
    selection = compile_expression(op.text, op.input_spec, external_variables=ext_vars)
    dep = selection.deps
    effective_kline = op.input_spec or (DEFAULT_KLINE_INPUT if (dep.history_fields or dep.minimum_bars) else None)
    market_spec = (
        effective_kline.to_market_spec(dep.minimum_bars)
        if effective_kline is not None and (dep.history_fields or dep.minimum_bars)
        else None
    )
    member_problems: dict[Subject, Problem] = {}
    fixed: dict[Subject, FormulaInputs] = {}

    evaluator.fetch_facts_batch(members, dep.fact_fields, security_override=op.security)
    history_errors: dict[Security, Problem] = {}
    if market_spec is not None:
        history_errors = evaluator.fetch_history_batch(members, market_spec, security_override=op.security)
    evaluator.fetch_closing_events_batch(members, dep, security_override=op.security)
    for m in members:
        try:
            fixed[m.subject] = evaluator.acquire_static_inputs(
                m,
                dep,
                market_spec,
                security_override=op.security,
                history_errors=history_errors,
            )
        except Rejected as exc:
            if exc.problem.code not in MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(exc.problem, node_id=evaluator.node_id)) from exc
            member_problems[m.subject] = replace(exc.problem, node_id=evaluator.node_id, subject=m.subject)

    current_fields = tuple(
        sorted(set(dep.current_fields) | ({"last"} if "return_pct" in dep.position_fields else set()))
    )
    need_field_set = frozenset(current_fields)
    evaluator.fetch_quotes_batch(
        [m for m in members if m.subject not in member_problems],
        current_fields,
        security_override=op.security,
    )
    builtin_var_values: dict[str, dict[Subject, OperandResult]] = {}
    for var_name in dep.variable_fields:
        mapped = BUILTIN_EXPRESSION_FIELD_MAP.get(var_name)
        if mapped is not None:
            ns, fld = mapped
            field_res = evaluate_field_ref(
                evaluator,
                FieldRefValue(ns, fld),
                [m for m in members if m.subject not in member_problems],
                rank_data_backed=True,
                local_computed=local_computed,
            )
            builtin_var_values[var_name] = {
                sub: OperandResult(res.member, value=res.value, problem=res.problem, data_backed=res.data_backed)
                for sub, res in field_res.items()
            }
    for m in members:
        if m.subject in member_problems:
            continue
        try:
            attached = evaluator.attach_live_inputs(
                m, fixed[m.subject], dep, need_field_set, security_override=op.security
            )
            now = evaluator.env.clock.now()
            vars_map = member_expression_variables(m, local_computed, now)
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
            if exc.problem.code not in MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(exc.problem, node_id=evaluator.node_id)) from exc
            member_problems[m.subject] = replace(exc.problem, node_id=evaluator.node_id, subject=m.subject)

    out: dict[Subject, OperandResult] = {}
    for m in members:
        sub = m.subject
        resolved = evaluator.resolved_member(m)
        if sub in member_problems:
            out[sub] = OperandResult(resolved, problem=member_problems[sub], data_backed=False)
            continue
        proof = evaluator.member_evidence[sub]
        evaluator.check_deadline(min(evaluator.evidence.deadline, proof.deadline))
        try:
            val = evaluate_expression(selection, effective_kline, fixed[sub], security=op.security)
        except Rejected as exc:
            if exc.problem.code not in MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(exc.problem, node_id=evaluator.node_id, subject=sub)) from exc
            out[sub] = OperandResult(
                resolved, problem=replace(exc.problem, node_id=evaluator.node_id, subject=sub), data_backed=False
            )
            continue
        out[sub] = OperandResult(resolved, value=float(val), data_backed=not dep.constant_only)
    return out


def _compute_set_stat_slice(
    op: SetStatValue,
    base_rows: tuple[Member, ...],
    latest_by_subject: Mapping[Subject, Member],
    evaluator: BatchEvaluator,
    snapshots: Mapping[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
    label: str,
) -> tuple[SetStatSummary, dict[Subject, OperandResult], bool]:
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
            outcomes = eval_condition_node(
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
    target_map: dict[Subject, OperandResult] = {}
    valid_vals: list[float] = []
    any_real = False
    if base_active:
        target_map = evaluate_operand(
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


def evaluate_set_stat(
    op: SetStatValue,
    members: list[Member],
    evaluator: BatchEvaluator,
    snapshots: Mapping[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]] = {},
    stat_label: str = "",
) -> dict[Subject, OperandResult]:
    """
    对当前集合执行聚合统计或占比计算，按需区分全集合与分单元口径并记录集合统计汇总。
    """
    stat_key = stat_label or dump(op)
    latest_by_sub = {m.subject: m for m in members}

    if evaluator.per_unit and value_spec_uses_position(op):
        by_unit: dict[str, list[Member]] = {}
        for m in evaluator.all_rows:
            uid = m.subject.unit_id if isinstance(m.subject, PositionKey) else (m.unit_ids[0] if m.unit_ids else "")
            by_unit.setdefault(uid, []).append(m)
        out: dict[Subject, OperandResult] = {}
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
                    out[m.subject] = OperandResult(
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
                        out[m.subject] = OperandResult(resolved, problem=prob, data_backed=False, stat_summary=summary)
                    else:
                        out[m.subject] = OperandResult(
                            resolved,
                            value=t_res.value / summary.denominator,
                            data_backed=t_res.data_backed,
                            stat_summary=summary,
                        )
                else:
                    out[m.subject] = OperandResult(
                        resolved, value=summary.value, data_backed=any_real, stat_summary=summary
                    )
        return apply_missing_fallback(
            op.fallback,
            out,
            members,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
            fallback_codes=frozenset({"missing_input", "division_by_zero"}),
        )

    base_rows = evaluator.raw_input_rows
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
            out[m.subject] = OperandResult(resolved, problem=summary.problem, data_backed=False, stat_summary=summary)
        elif op.stat == "share_of_sum":
            t_res = target_map.get(m.subject) or target_by_sec.get(m.security)
            if t_res is None or t_res.problem is not None or t_res.value is None or not summary.denominator:
                prob = (
                    t_res.problem
                    if t_res is not None and t_res.problem is not None
                    else Problem("missing_input", "个体目标值缺失", node_id=evaluator.node_id, subject=m.subject)
                )
                out[m.subject] = OperandResult(resolved, problem=prob, data_backed=False, stat_summary=summary)
            else:
                out[m.subject] = OperandResult(
                    resolved,
                    value=t_res.value / summary.denominator,
                    data_backed=t_res.data_backed,
                    stat_summary=summary,
                )
        else:
            out[m.subject] = OperandResult(resolved, value=summary.value, data_backed=any_real, stat_summary=summary)
    return apply_missing_fallback(
        op.fallback,
        out,
        members,
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
        local_computed=local_computed,
        fallback_codes=frozenset({"missing_input", "division_by_zero"}),
    )


def evaluate_operand(
    op: ValueSpec,
    members: list[Member],
    evaluator: BatchEvaluator,
    snapshots: Mapping[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]] = {},
    stat_label: str = "",
) -> dict[Subject, OperandResult]:
    """
    按操作数类型分派求值（常量、字段注册表、内联表达式、集合统计与公式输出）并应用缺失回退。
    """
    if isinstance(op, SetStatValue):
        return evaluate_set_stat(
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
            m.subject: OperandResult(
                evaluator.resolved_member(m),
                value=float(op.value),
                data_backed=False,
            )
            for m in members
        }
    if isinstance(op, FieldRefValue):
        field_out = evaluate_field_ref(
            evaluator, op, members, rank_data_backed=rank_data_backed, local_computed=local_computed
        )
        out = {
            sub: OperandResult(res.member, value=res.value, problem=res.problem, data_backed=res.data_backed)
            for sub, res in field_out.items()
        }
        return apply_missing_fallback(
            op.fallback,
            out,
            members,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
    if isinstance(op, ExpressionValue):
        out = evaluate_expression_value(op, members, evaluator, local_computed=local_computed)
        return apply_missing_fallback(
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
    param_values, updated_members = resolve_dynamic_params(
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
            out[m.subject] = OperandResult(res.member, problem=res.problem, data_backed=False)
        else:
            val = float(1.0 if res.value else 0.0) if isinstance(res.value, bool) else float(cast(float, res.value))
            out[m.subject] = OperandResult(res.member, value=val, data_backed=real)
    return apply_missing_fallback(
        op.fallback,
        out,
        members,
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
        local_computed=local_computed,
    )


def evaluate_comparison(
    subjects: list[Subject],
    left_map: dict[Subject, OperandResult],
    comparison: Comparison,
    evaluator: BatchEvaluator,
    snapshots: Mapping[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]] = {},
) -> dict[Subject, ComparisonOutcome]:
    """
    在左侧操作数求值结果基础上按需短路求值右侧及区间上限，产出三值比较判定与实测快照。
    """
    current_member = {sub: left_map[sub].member for sub in subjects}
    const_right = float(comparison.threshold.value) if isinstance(comparison.threshold, ConstantValue) else None
    const_upper = (
        float(comparison.upper.value)
        if comparison.operator == "between" and isinstance(comparison.upper, ConstantValue)
        else None
    )

    ok_left = [sub for sub in subjects if left_map[sub].problem is None and left_map[sub].value is not None]
    right_map = evaluate_operand(
        comparison.threshold,
        [current_member[sub] for sub in ok_left],
        evaluator,
        snapshots,
        rank_data_backed=rank_data_backed,
        local_computed=local_computed,
    )
    for sub, res in right_map.items():
        current_member[sub] = res.member

    upper_map: dict[Subject, OperandResult] = {}
    if comparison.operator == "between" and comparison.upper is not None:
        ok_right = [sub for sub in ok_left if right_map[sub].problem is None and right_map[sub].value is not None]
        upper_map = evaluate_operand(
            comparison.upper,
            [current_member[sub] for sub in ok_right],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        for sub, res in upper_map.items():
            current_member[sub] = res.member

    outcomes: dict[Subject, ComparisonOutcome] = {}
    for sub in subjects:
        left_res = left_map[sub]
        if left_res.problem is not None or left_res.value is None:
            prob = left_res.problem or Problem(
                "missing_input", "缺少左侧比较值", node_id=evaluator.node_id, subject=sub
            )
            outcomes[sub] = ComparisonOutcome(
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
            outcomes[sub] = ComparisonOutcome(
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
                outcomes[sub] = ComparisonOutcome(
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
                outcomes[sub] = ComparisonOutcome(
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
        outcomes[sub] = ComparisonOutcome(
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


def eval_condition_node(
    node: ConditionNode,
    members: list[Member],
    evaluator: BatchEvaluator,
    snapshots: Mapping[str, FormulaSnapshot],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]] = {},
) -> dict[Subject, EvalOutcome]:
    """
    对嵌套条件组或比较条件执行 Kleene 三值短路求值，返回每个成员的完整求值树快照。
    """
    if not members:
        return {}
    if isinstance(node, CompareCondition):
        subjects = [m.subject for m in members]
        left_map = evaluate_operand(
            node.left,
            members,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        cmp_map = evaluate_comparison(
            subjects,
            left_map,
            node.comparison,
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        return {
            sub: EvalOutcome(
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
    unknown_problem: dict[Subject, Problem] = {}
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
        child_outcomes = eval_condition_node(
            child,
            [current_member[s] for s in active_subjects],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
            local_computed=local_computed,
        )
        next_active: list[Subject] = []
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

    outcomes: dict[Subject, EvalOutcome] = {}
    for m in members:
        sub = m.subject
        status: ConditionStatus
        if sub in group_decided:
            status = group_decided[sub]
            prob: Problem | None = None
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
        outcomes[sub] = EvalOutcome(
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


__all__ = [
    "BatchEvaluator",
    "ComparisonOutcome",
    "EvalOutcome",
    "Evidence",
    "LeafResult",
    "NodeEvalEnv",
    "NodeExecution",
    "OperandResult",
    "PortDelivery",
    "RoundCache",
    "TradePriceEvaluation",
    "apply_missing_fallback",
    "collapse_by_security",
    "eval_condition_node",
    "evaluate_comparison",
    "evaluate_expression_value",
    "evaluate_operand",
    "evaluate_set_stat",
    "identity",
    "member_expression_variables",
    "resolve_dynamic_params",
    "value_spec_is_realtime",
    "value_spec_uses_position",
]
