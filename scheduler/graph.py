"""
校验整图并确定拓扑顺序、端口能力、对象类型、可用排序依据及配置引用。
"""

import json
import re
from collections import Counter, deque
from collections.abc import Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from math import isfinite
from types import MappingProxyType
from typing import Literal, NoReturn

from pydantic_core import to_jsonable_python

from contracts.common import EntryImpact, Problem, Rejected, is_market_reference, market_for
from contracts.data import InputSpec
from contracts.formulas import (
    ConstantValue,
    ExpressionValue,
    FieldRefValue,
    FormulaOutputValue,
    FormulaUse,
    SetStatValue,
    ValueSpec,
    iter_value_spec_uses,
)
from contracts.ledger import TRADING_MODE_STRICTNESS
from contracts.workflows import (
    BUY_SIZING_MODES,
    REBALANCE_SIZING_MODES,
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    ROUTE_RESERVED_PORT_IDS,
    ROUTE_RESERVED_RULE_NAMES,
    SELL_SIZING_MODES,
    CancelNode,
    CompareCondition,
    Comparison,
    ComputedField,
    ComputedFormulaOutputs,
    ComputeNode,
    Condition,
    ConditionGroup,
    ConditionNode,
    Edge,
    Graph,
    Node,
    NodeConfig,
    OpenOrdersNode,
    OrderEventSchedule,
    PortDescriptor,
    PositionsNode,
    RouteNode,
    RouteRule,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TradeNode,
    TriggerNode,
    UnitRiskEventSchedule,
    UnitRiskNode,
    WatchlistEventSchedule,
    WatchlistNode,
    WatchlistWriteNode,
    Workflow,
    is_event_schedule,
    iter_conditions,
    node_ports,
)
from factors.language import IDENT, RESERVED
from factors.validation import Selection, compile_expression
from scheduler.diagnostics import diagnose_graph, diagnose_route_rules
from scheduler.fields import (
    BUILTIN_EXPRESSION_FIELD_MAP,
    EVENT_FIELDS_BY_NAME,
    MARKET_BREADTH_FIELDS_BY_NAME,
    MARKET_FIELDS_BY_NAME,
    OPEN_ORDER_FIELDS_BY_NAME,
    ORDER_EVENT_FIELDS_BY_NAME,
    POSITION_EXPRESSION_TOKENS,
    POSITION_FIELDS_BY_NAME,
    SORT_FIELDS_BY_NAME,
    SOURCE_FIELDS_BY_NAME,
    TRADE_FIELDS_BY_NAME,
    UNIT_FIELDS_BY_NAME,
    UNIT_RISK_EVENT_FIELDS_BY_NAME,
    UNIT_SCOPED_NAMESPACES,
    WATCHLIST_FIELDS_BY_NAME,
    ComputedFieldMeta,
    GraphCapabilities,
    builtin_expression_tokens,
    deduplicate_computed_meta,
    is_scalar_value_spec,
    merge_upstream_capabilities,
    node_output_capabilities,
)
from scheduler.schedules import schedule_error

DEFAULT_EXPRESSION_INPUT_SPEC = InputSpec("day", "none", False, 120)

__all__ = [
    "Context",
    "InputBinding",
    "PortState",
    "Step",
    "TradeEligibility",
    "analyze",
    "diagnose_graph",
    "diagnose_route_rules",
    "dump",
    "entry_scopes",
    "entry_steps",
    "inspect_graph",
    "invalid",
    "revision_impact",
    "unit_ids",
    "uses",
]

type Context = Literal["candidate", "position"]
type TradeEligibility = Literal["eligible", "restricted", "mixed"]


_EMPTY_CONST_OUTPUTS: Mapping[str, AbstractSet[str]] = MappingProxyType({})


def dump(value: object) -> str:
    """
    为公式引用等结构生成确定性 JSON 规范键，用于单轮内去重查找快照与静态校验对齐。

    :param value: 待规范化的合同数据对象。
    :return: 按键排序且不含 NaN 的紧凑 JSON 字符串。
    """
    return json.dumps(
        to_jsonable_python(value), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def _comparison_operands(comparison: Comparison) -> Iterator[ValueSpec]:
    yield comparison.threshold
    if comparison.upper is not None:
        yield comparison.upper


def _expression_has_non_variable_data(sel: Selection) -> bool:
    deps = sel.deps
    if (
        deps.history_fields
        or deps.current_fields
        or deps.position_fields
        or deps.fact_fields
        or deps.event_days
        or deps.board_days
        or deps.needs_sealed
        or deps.dynamic_parameters
    ):
        return True
    seen: set[int] = set()
    todo = [sel.root]
    while todo:
        node = todo.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if node.op in ("BARSCOUNT", "BARSLASTCOUNT") or node.op.startswith("CODELIKE:"):
            return True
        todo.extend(node.args)
    return False


def _operand_is_real(
    op: ValueSpec,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
) -> bool:
    if isinstance(op, ConstantValue):
        return False
    if isinstance(op, FormulaOutputValue):
        if dump(op.use) not in constant_uses:
            return True
        return any(
            _operand_is_real(param, rank_data_backed, constant_uses, computed_fields)
            for param in op.use.parameters.values()
        )
    if isinstance(op, ExpressionValue):
        try:
            ext = {meta.name for meta in computed_fields} | set(BUILTIN_EXPRESSION_FIELD_MAP)
            sel = compile_expression(op.text, op.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC, external_variables=ext)
            if sel.deps.constant_only:
                return False
            if _expression_has_non_variable_data(sel):
                return True
            for var in sel.deps.variable_fields:
                if var in BUILTIN_EXPRESSION_FIELD_MAP:
                    ns, _ = BUILTIN_EXPRESSION_FIELD_MAP[var]
                    if ns != "sort" or rank_data_backed:
                        return True
                    continue
                if any(meta.data_backed for meta in computed_fields if meta.name == var):
                    return True
            return False
        except Rejected:
            return False
    if isinstance(op, SetStatValue):
        if op.stat == "count":
            return False
        if op.stat in ("match_count", "match_ratio"):
            return op.condition is not None and any(
                _condition_lifts(
                    cond, rank_data_backed, constant_uses, _EMPTY_CONST_OUTPUTS, computed_fields, for_other=False
                )
                for cond in iter_conditions(op.condition)
            )
        return op.target is not None and _operand_is_real(op.target, rank_data_backed, constant_uses, computed_fields)
    if op.namespace == "sort":
        return rank_data_backed
    if op.namespace == "computed":
        matches = [
            meta
            for meta in computed_fields
            if meta.name == op.field and (op.source_node_id is None or meta.source_node_id == op.source_node_id)
        ]
        return any(meta.data_backed for meta in matches)
    return True


def _comparison_has_real_operand(
    comparison: Comparison,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
) -> bool:
    return any(
        _operand_is_real(op, rank_data_backed, constant_uses, computed_fields)
        for op in _comparison_operands(comparison)
    )


def _condition_lifts(
    cond: Condition,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
    *,
    for_other: bool,
) -> bool:
    del constant_outputs, for_other
    return _operand_is_real(
        cond.left, rank_data_backed, constant_uses, computed_fields
    ) or _comparison_has_real_operand(cond.comparison, rank_data_backed, constant_uses, computed_fields)


def _node_lifts_match(
    node: ConditionNode,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
) -> bool:
    if isinstance(node, ConditionGroup):
        flags = tuple(
            _node_lifts_match(item, rank_data_backed, constant_uses, constant_outputs, computed_fields)
            for item in node.items
        )
        return any(flags) if node.combine == "all" else all(flags)
    return _condition_lifts(node, rank_data_backed, constant_uses, constant_outputs, computed_fields, for_other=False)


def _node_lifts_other(
    node: ConditionNode,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
) -> bool:
    if isinstance(node, ConditionGroup):
        flags = tuple(
            _node_lifts_other(item, rank_data_backed, constant_uses, constant_outputs, computed_fields)
            for item in node.items
        )
        return all(flags) if node.combine == "all" else any(flags)
    return _condition_lifts(node, rank_data_backed, constant_uses, constant_outputs, computed_fields, for_other=True)


def _rule_lifts_match(
    rule: RouteRule,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
) -> bool:
    return _node_lifts_match(rule.condition, rank_data_backed, constant_uses, constant_outputs, computed_fields)


def _rule_lifts_other(
    rule: RouteRule,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
) -> bool:
    return _node_lifts_other(rule.condition, rank_data_backed, constant_uses, constant_outputs, computed_fields)


def invalid(
    message: str,
    field: str,
    node: str | None = None,
    edge: str | None = None,
    port: str | None = None,
) -> NoReturn:
    """
    拒绝草稿并保留画布节点、连线与端口定位信息。
    """
    raise Rejected(Problem("invalid", message, node_id=node, edge_id=edge, field=field, port_id=port))


@dataclass(frozen=True)
class InputBinding:
    """
    已校验的一条数据输入连线，保留两端节点与稳定端口身份。
    """

    edge_id: str
    source_node_id: str
    source_port_id: str
    target_port_id: str


@dataclass(frozen=True)
class PortState:
    """
    端口在整图静态推导后携带的可用字段能力、排序能力与交易资格状态，供下游按字段校验接线。
    """

    port: PortDescriptor
    context: Context | None
    ranked: bool
    scored: bool
    trade_eligibility: TradeEligibility = "eligible"
    rank_data_backed: bool = False
    has_holdings: bool = False
    holding_unit_ids: frozenset[str] = frozenset()
    source_strategies: frozenset[str] = frozenset()
    has_strategy_hit_count: bool = False
    has_watchlist: bool = False
    has_order_event: bool = False
    has_unit_risk_event: bool = False
    computed_fields: tuple[ComputedFieldMeta, ...] = ()
    start_inputs: tuple[InputBinding, ...] = ()
    start_computed_fields: tuple[ComputedFieldMeta, ...] = ()


@dataclass(frozen=True)
class Step:
    """
    已验证的节点，依赖与端口能力均只来自同一图的其他节点与端口。
    """

    node: Node
    parents: tuple[str, ...]
    context: Context
    ranked: bool
    scored: bool
    inputs: tuple[InputBinding, ...] = ()
    output_ports: tuple[PortState, ...] = ()
    has_holdings: bool = False
    holding_unit_ids: frozenset[str] = frozenset()
    source_strategies: frozenset[str] = frozenset()
    has_strategy_hit_count: bool = False
    has_watchlist: bool = False
    has_order_event: bool = False
    has_unit_risk_event: bool = False
    computed_fields: tuple[ComputedFieldMeta, ...] = ()
    start_inputs: tuple[InputBinding, ...] = ()
    start_computed_fields: tuple[ComputedFieldMeta, ...] = ()

    def output_port(self, port_id: str) -> PortState:
        """
        按稳定端口身份读取本节点的输出端口推导状态。

        :param port_id: 输出端口稳定身份。
        :return: 对应输出端口的状态。
        :raises KeyError: 端口不存在时抛出。
        """
        for state in self.output_ports:
            if state.port.port_id == port_id:
                return state
        raise KeyError(port_id)


def _iter_condition_uses(cond: Condition) -> Iterator[FormulaUse]:
    yield from iter_value_spec_uses(cond.left)
    for op in _comparison_operands(cond.comparison):
        yield from iter_value_spec_uses(op)


def uses(config: NodeConfig) -> tuple[FormulaUse, ...]:
    """
    返回全部配置引用（含零权重、计算节点、动态参数及回退值引用的公式），供保存校验与轮次快照使用。
    """
    if isinstance(config, RouteNode):
        return tuple(
            use
            for rule in config.rules
            for cond in iter_conditions(rule.condition)
            for use in _iter_condition_uses(cond)
        )
    if isinstance(config, ComputeNode):
        found: list[FormulaUse] = []
        for item in config.fields:
            if isinstance(item, ComputedField):
                found.extend(iter_value_spec_uses(item.value))
            elif isinstance(item, ComputedFormulaOutputs):
                found.append(item.use)
                for param in item.use.parameters.values():
                    found.extend(iter_value_spec_uses(param))
                if item.fallback is not None:
                    found.extend(iter_value_spec_uses(item.fallback))
        return tuple(found)
    if isinstance(config, SortNode):
        found = []
        for term in config.terms:
            found.extend(iter_value_spec_uses(term.value))
        return tuple(found)
    if isinstance(config, TradeNode):
        found = []
        if config.sizing.value is not None:
            found.extend(iter_value_spec_uses(config.sizing.value))
        if config.sizing.min_delta is not None:
            found.extend(iter_value_spec_uses(config.sizing.min_delta))
        if config.rule.pricing.value is not None:
            found.extend(iter_value_spec_uses(config.rule.pricing.value))
        return tuple(found)
    if isinstance(config, UnitRiskNode) and config.total_position_pct is not None:
        return tuple(iter_value_spec_uses(config.total_position_pct))
    return ()


def _iter_condition_operands(cond: Condition) -> Iterator[ValueSpec]:
    yield cond.left
    yield from _comparison_operands(cond.comparison)


def _iter_value_spec_unit_ids(spec: ValueSpec) -> Iterator[str]:
    if isinstance(spec, FieldRefValue):
        if spec.unit_scope == "fixed" and spec.unit_id:
            yield spec.unit_id
        if spec.fallback is not None:
            yield from _iter_value_spec_unit_ids(spec.fallback)
        return
    if isinstance(spec, ExpressionValue):
        if spec.fallback is not None:
            yield from _iter_value_spec_unit_ids(spec.fallback)
        return
    if isinstance(spec, FormulaOutputValue):
        for param in spec.use.parameters.values():
            yield from _iter_value_spec_unit_ids(param)
        if spec.fallback is not None:
            yield from _iter_value_spec_unit_ids(spec.fallback)
        return
    if isinstance(spec, SetStatValue):
        if spec.target is not None:
            yield from _iter_value_spec_unit_ids(spec.target)
        if spec.condition is not None:
            for cond in iter_conditions(spec.condition):
                for op in _iter_condition_operands(cond):
                    yield from _iter_value_spec_unit_ids(op)
        if spec.fallback is not None:
            yield from _iter_value_spec_unit_ids(spec.fallback)


def unit_ids(config: NodeConfig) -> tuple[str, ...]:
    """
    返回持仓、在途委托、固定单元交易/撤单或计算/排序/筛选节点显式选择及固定引用的交易单元。
    """
    if isinstance(config, TriggerNode):
        if isinstance(config.schedule, (OrderEventSchedule, UnitRiskEventSchedule)):
            return tuple(dict.fromkeys(u for u in config.schedule.unit_ids if u.strip()))
        return ()
    if isinstance(config, (PositionsNode, OpenOrdersNode)):
        return config.unit_ids
    if isinstance(config, CancelNode):
        return config.unit_ids if config.unit_scope == "fixed" else ()
    if isinstance(config, UnitRiskNode):
        found = list(config.unit_ids)
        if config.total_position_pct is not None:
            found.extend(_iter_value_spec_unit_ids(config.total_position_pct))
        return tuple(dict.fromkeys(found))
    if isinstance(config, TradeNode):
        found: list[str] = list(config.unit_ids) if config.unit_scope == "fixed" else []
        if config.rule.pricing.value is not None:
            found.extend(_iter_value_spec_unit_ids(config.rule.pricing.value))
        for spec in (config.sizing.value, config.sizing.min_delta):
            if spec is not None:
                found.extend(_iter_value_spec_unit_ids(spec))
        return tuple(dict.fromkeys(found))
    if isinstance(config, RouteNode):
        found = list(config.unit_ids)
        for rule in config.rules:
            for cond in iter_conditions(rule.condition):
                for op in _iter_condition_operands(cond):
                    found.extend(_iter_value_spec_unit_ids(op))
        return tuple(dict.fromkeys(found))
    if isinstance(config, ComputeNode):
        found = []
        for item in config.fields:
            if isinstance(item, ComputedField):
                found.extend(_iter_value_spec_unit_ids(item.value))
            else:
                for param in item.use.parameters.values():
                    found.extend(_iter_value_spec_unit_ids(param))
                if item.fallback is not None:
                    found.extend(_iter_value_spec_unit_ids(item.fallback))
        return tuple(dict.fromkeys(found))
    if isinstance(config, SortNode):
        found = []
        for term in config.terms:
            found.extend(_iter_value_spec_unit_ids(term.value))
        return tuple(dict.fromkeys(found))
    return ()


def watchlist_ids(config: NodeConfig) -> tuple[str, ...]:
    """
    返回读取、写入或事件监听股票池节点引用的具名股票池标识。
    """
    if isinstance(config, (WatchlistNode, WatchlistWriteNode)) and config.watchlist_id.strip():
        return (config.watchlist_id,)
    if (
        isinstance(config, TriggerNode)
        and isinstance(config.schedule, WatchlistEventSchedule)
        and config.schedule.watchlist_id.strip()
    ):
        return (config.schedule.watchlist_id,)
    return ()


def _is_signal_output(
    formula_id: str,
    output: str,
    signal_outputs: Mapping[str, AbstractSet[str]],
) -> bool:
    return output in signal_outputs.get(formula_id, ())


def _validate_signal_comparison(comparison: Comparison, node_id: str, port_id: str) -> None:
    if (
        comparison.operator != "eq"
        or comparison.upper is not None
        or not isinstance(comparison.threshold, ConstantValue)
        or isinstance(comparison.threshold.value, bool)
        or not isfinite(comparison.threshold.value)
        or comparison.threshold.value not in (0, 1)
    ):
        invalid("信号输出仅支持判断是或否", "comparisons", node_id, port=port_id)


_CONTROL_FORBIDDEN_NAMESPACES: frozenset[str] = frozenset(
    {"source", "watchlist", "watchlist_field", "position", "trade", "open_order", "sort"}
)


def _expression_uses_stock_data(sel: Selection) -> bool:
    deps = sel.deps
    if (
        deps.history_fields
        or deps.current_fields
        or deps.fact_fields
        or deps.position_fields
        or deps.event_days
        or deps.board_days
        or deps.needs_sealed
    ):
        return True
    seen: set[int] = set()
    todo = [sel.root]
    while todo:
        node = todo.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if node.op in ("BARSCOUNT", "BARSLASTCOUNT") or node.op.startswith("CODELIKE:"):
            return True
        todo.extend(node.args)
    return False


def _validate_fallback(
    fallback: ValueSpec | None,
    node_id: str,
    port_id: str | None,
    *,
    ranked: bool,
    scored: bool,
    has_holdings: bool,
    has_strategy_hit_count: bool,
    has_watchlist: bool,
    has_order_event: bool = False,
    has_unit_risk_event: bool = False,
    computed_fields: tuple[ComputedFieldMeta, ...],
    local_node_id: str | None,
    signal_outputs: Mapping[str, AbstractSet[str]],
    has_unit_scope: bool = False,
    reject_unscoped_position: bool = False,
    control_flow: bool = False,
    known_global_uses: AbstractSet[str] | None = None,
) -> None:
    if fallback is None:
        return
    _validate_operand(
        fallback,
        node_id,
        port_id,
        ranked=ranked,
        scored=scored,
        has_holdings=has_holdings,
        has_strategy_hit_count=has_strategy_hit_count,
        has_watchlist=has_watchlist,
        has_order_event=has_order_event,
        has_unit_risk_event=has_unit_risk_event,
        computed_fields=computed_fields,
        local_node_id=local_node_id,
        has_unit_scope=has_unit_scope,
        signal_outputs=signal_outputs,
        allow_signal=False,
        reject_unscoped_position=reject_unscoped_position,
        control_flow=control_flow,
        known_global_uses=known_global_uses,
    )


def _validate_operand(
    op: ValueSpec,
    node_id: str,
    port_id: str | None,
    *,
    ranked: bool,
    scored: bool,
    has_holdings: bool = False,
    has_strategy_hit_count: bool = False,
    has_watchlist: bool = False,
    has_order_event: bool = False,
    has_unit_risk_event: bool = False,
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
    local_node_id: str | None = None,
    has_unit_scope: bool = False,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    allow_signal: bool = True,
    reject_unscoped_position: bool = False,
    control_flow: bool = False,
    known_global_uses: AbstractSet[str] | None = None,
) -> None:
    if isinstance(op, ConstantValue):
        if isinstance(op.value, bool) or not isfinite(op.value):
            invalid("常量数值无效", "comparisons", node_id, port=port_id)
        return
    if isinstance(op, SetStatValue):
        if control_flow:
            invalid(
                "纯控制流节点没有输入股票集合，请在上游股票集合计算节点使用集合统计后经启动连线传递",
                "stat",
                node_id,
                port=port_id,
            )
        if op.stat == "count":
            if op.target is not None or op.condition is not None:
                invalid("成员数统计不需要目标值或条件", "stat", node_id, port=port_id)
        elif op.stat in ("match_count", "match_ratio"):
            if op.target is not None:
                invalid("条件计数与占比统计不能指定数值目标", "target", node_id, port=port_id)
            if op.condition is None:
                invalid("条件计数与占比统计必须配置条件组", "condition", node_id, port=port_id)
            _validate_condition_group(
                op.condition,
                node_id,
                port_id or "out",
                ranked=ranked,
                scored=scored,
                has_holdings=has_holdings,
                has_strategy_hit_count=has_strategy_hit_count,
                has_watchlist=has_watchlist,
                has_order_event=has_order_event,
                has_unit_risk_event=has_unit_risk_event,
                computed_fields=computed_fields,
                local_node_id=local_node_id,
                has_unit_scope=has_unit_scope,
                signal_outputs=signal_outputs,
                reject_unscoped_position=reject_unscoped_position,
            )
        else:
            if op.condition is not None:
                invalid("数值集合统计不能指定条件组", "condition", node_id, port=port_id)
            if op.target is None:
                invalid("数值集合统计必须指定目标值来源", "target", node_id, port=port_id)
            _validate_operand(
                op.target,
                node_id,
                port_id,
                ranked=ranked,
                scored=scored,
                has_holdings=has_holdings,
                has_strategy_hit_count=has_strategy_hit_count,
                has_watchlist=has_watchlist,
                has_order_event=has_order_event,
                has_unit_risk_event=has_unit_risk_event,
                computed_fields=computed_fields,
                local_node_id=local_node_id,
                has_unit_scope=has_unit_scope,
                signal_outputs=signal_outputs,
                allow_signal=True,
                reject_unscoped_position=reject_unscoped_position,
            )
        _validate_fallback(
            op.fallback,
            node_id,
            port_id,
            ranked=ranked,
            scored=scored,
            has_holdings=has_holdings,
            has_strategy_hit_count=has_strategy_hit_count,
            has_watchlist=has_watchlist,
            has_order_event=has_order_event,
            has_unit_risk_event=has_unit_risk_event,
            computed_fields=computed_fields,
            local_node_id=local_node_id,
            signal_outputs=signal_outputs,
            has_unit_scope=has_unit_scope,
            reject_unscoped_position=reject_unscoped_position,
        )
        return
    if isinstance(op, FieldRefValue):
        if op.security is not None and not is_market_reference(op.security):
            invalid(
                f"参考证券 {op.security.market}.{op.security.code} 不在受支持的行情或指数范围内",
                "security",
                node_id,
                port=port_id,
            )
        if control_flow and op.namespace in _CONTROL_FORBIDDEN_NAMESPACES:
            invalid(
                "纯控制流节点不能引用个股专属字段，仅允许参考证券行情、市场广度、固定单元风控字段、上游标量与事件字段",
                "namespace",
                node_id,
                port=port_id,
            )
        if op.namespace == "market":
            if op.field not in MARKET_FIELDS_BY_NAME:
                invalid(f"不支持的行情字段 {op.field}", "field", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("行情字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            if control_flow and op.security is None:
                invalid("纯控制流节点引用行情字段时必须指定参考证券或指数", "security", node_id, port=port_id)
            if op.input_spec is not None and op.input_spec.window < 1:
                invalid("历史行情字段 K 线窗口至少为 1 根", "inputs", node_id, port=port_id)
        elif op.namespace == "market_breadth":
            if op.field not in MARKET_BREADTH_FIELDS_BY_NAME:
                invalid(f"不支持的市场广度字段 {op.field}", "field", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("市场广度字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            if op.security is not None:
                invalid("市场广度字段不支持指定参考证券", "security", node_id, port=port_id)
            if op.input_spec is not None and op.input_spec.window < 1:
                invalid("市场广度历史窗口至少为 1 根", "inputs", node_id, port=port_id)
        elif op.namespace == "source":
            if op.field not in SOURCE_FIELDS_BY_NAME:
                invalid(f"不支持的来源字段 {op.field}", "field", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("来源字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            if not has_strategy_hit_count:
                invalid("当前输入缺少来源策略命中数字段，须先接入选股来源", "value", node_id, port=port_id)
        elif op.namespace == "watchlist":
            if op.field not in WATCHLIST_FIELDS_BY_NAME:
                invalid(f"不支持的股票池字段 {op.field}", "field", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("股票池字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            if not has_watchlist:
                invalid("当前输入缺少股票池入池快照，须先接入股票池节点", "value", node_id, port=port_id)
        elif op.namespace == "watchlist_field":
            if not op.field.strip():
                invalid("入池快照字段名不能为空", "field", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("入池快照字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            if not has_watchlist:
                invalid("当前输入缺少股票池入池快照，须先接入股票池节点", "value", node_id, port=port_id)
        elif op.namespace in UNIT_SCOPED_NAMESPACES:
            allowed_map = {
                "unit": (UNIT_FIELDS_BY_NAME, "不支持的单元字段"),
                "position": (POSITION_FIELDS_BY_NAME, "不支持的持仓字段"),
                "trade": (TRADE_FIELDS_BY_NAME, "不支持的交易事实字段"),
                "open_order": (OPEN_ORDER_FIELDS_BY_NAME, "不支持的在途委托字段"),
            }[op.namespace]
            if op.field not in allowed_map[0]:
                invalid(f"{allowed_map[1]} {op.field}", "field", node_id, port=port_id)
            if op.unit_scope == "fixed":
                if not op.unit_id or not op.unit_id.strip():
                    invalid("固定引用单元时必须指定交易单元", "comparisons", node_id, port=port_id)
            elif op.unit_id is not None:
                invalid("当前单元口径不能同时指定固定单元", "comparisons", node_id, port=port_id)
            elif control_flow:
                invalid("纯控制流节点引用单元字段时必须指定固定交易单元", "unit_id", node_id, port=port_id)
            elif reject_unscoped_position:
                invalid(
                    "多单元持仓排序不能直接引用未指定单元的持仓字段，请指定固定单元或先用计算节点生成综合值",
                    "terms",
                    node_id,
                    port=port_id,
                )
            elif not (has_holdings or has_unit_scope):
                invalid(
                    "当前输入缺少明确交易单元归属，请先接入持仓、在途委托或在筛选中指定交易单元",
                    "comparisons",
                    node_id,
                    port=port_id,
                )
        elif op.namespace == "event":
            if op.field not in EVENT_FIELDS_BY_NAME:
                invalid(f"不支持的事件字段 {op.field}", "field", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("事件字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            if op.field in ORDER_EVENT_FIELDS_BY_NAME and not has_order_event:
                invalid("委托事件字段仅在委托事件入口下游可用", "value", node_id, port=port_id)
            if op.field in UNIT_RISK_EVENT_FIELDS_BY_NAME and not has_unit_risk_event:
                invalid("单元风控变化事件字段仅在单元风控变化事件入口下游可用", "value", node_id, port=port_id)
        elif op.namespace == "sort":
            if op.field not in SORT_FIELDS_BY_NAME:
                invalid(f"不支持的排序字段 {op.field}", "field", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("排序字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            if (op.field == "score" and not scored) or (op.field == "rank" and not ranked):
                invalid("须有本路径可用的排序依据", "value", node_id, port=port_id)
        elif op.namespace == "computed":
            if not op.field.strip():
                invalid("计算字段名不能为空", "field", node_id, port=port_id)
            if op.source_node_id is not None:
                matched = [m for m in computed_fields if m.source_node_id == op.source_node_id and m.name == op.field]
                if not matched:
                    invalid(
                        f"未找到来自节点 {op.source_node_id} 的计算字段「{op.field}」", "field", node_id, port=port_id
                    )
            else:
                local_matches = [
                    m
                    for m in computed_fields
                    if local_node_id is not None and m.source_node_id == local_node_id and m.name == op.field
                ]
                if not local_matches:
                    matched = [m for m in computed_fields if m.name == op.field]
                    if not matched:
                        invalid(f"上游未定义计算字段「{op.field}」", "field", node_id, port=port_id)
                    if len({m.source_node_id for m in matched}) > 1:
                        invalid(
                            f"计算字段「{op.field}」存在多个不同来源节点，请显式指定来源节点",
                            "source_node_id",
                            node_id,
                            port=port_id,
                        )
        else:
            invalid(f"暂不支持字段命名空间 {op.namespace}", "namespace", node_id, port=port_id)
        _validate_fallback(
            op.fallback,
            node_id,
            port_id,
            ranked=ranked,
            scored=scored,
            has_holdings=has_holdings,
            has_strategy_hit_count=has_strategy_hit_count,
            has_watchlist=has_watchlist,
            has_order_event=has_order_event,
            has_unit_risk_event=has_unit_risk_event,
            computed_fields=computed_fields,
            local_node_id=local_node_id,
            signal_outputs=signal_outputs,
            control_flow=control_flow,
            known_global_uses=known_global_uses,
        )
        return
    if isinstance(op, ExpressionValue):
        if op.security is not None and not is_market_reference(op.security):
            invalid(
                f"参考证券 {op.security.market}.{op.security.code} 不在受支持的行情或指数范围内",
                "security",
                node_id,
                port=port_id,
            )
        name_counts = Counter(m.name for m in computed_fields)
        local_names = {
            m.name for m in computed_fields if local_node_id is not None and m.source_node_id == local_node_id
        }
        unambiguous_computed = {name for name, count in name_counts.items() if count == 1} | local_names
        if control_flow:
            available_builtin_vars = (
                builtin_expression_tokens(
                    has_order_event=has_order_event,
                    has_unit_risk_event=has_unit_risk_event,
                )
                if (has_order_event or has_unit_risk_event)
                else set()
            )
        else:
            available_builtin_vars = builtin_expression_tokens(
                has_strategy_hit_count=has_strategy_hit_count,
                has_watchlist=has_watchlist,
                has_order_event=has_order_event,
                has_unit_risk_event=has_unit_risk_event,
                ranked=ranked,
                scored=scored,
                has_unit_scope=has_holdings or has_unit_scope,
            )
        try:
            sel = compile_expression(
                op.text,
                op.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC,
                external_variables=unambiguous_computed | available_builtin_vars,
            )
        except Rejected as exc:
            raise Rejected(replace(exc.problem, node_id=node_id, port_id=port_id)) from exc
        if control_flow and op.security is None and _expression_uses_stock_data(sel):
            invalid(
                "纯控制流表达式引用行情或个股字段时必须指定参考证券或指数",
                "security",
                node_id,
                port=port_id,
            )
        if sel.deps.position_fields and not (has_holdings or has_unit_scope):
            invalid("当前路径缺少持仓归属，表达式不能引用持仓字段", "text", node_id, port=port_id)
        if reject_unscoped_position and (
            sel.deps.position_fields or any(v in POSITION_EXPRESSION_TOKENS for v in sel.deps.variable_fields)
        ):
            invalid(
                "多单元持仓排序不能直接引用未指定单元的持仓字段，请指定固定单元或先用计算节点生成综合值",
                "terms",
                node_id,
                port=port_id,
            )
        _validate_fallback(
            op.fallback,
            node_id,
            port_id,
            ranked=ranked,
            scored=scored,
            has_holdings=has_holdings,
            has_strategy_hit_count=has_strategy_hit_count,
            has_watchlist=has_watchlist,
            has_order_event=has_order_event,
            has_unit_risk_event=has_unit_risk_event,
            computed_fields=computed_fields,
            local_node_id=local_node_id,
            signal_outputs=signal_outputs,
            control_flow=control_flow,
            known_global_uses=known_global_uses,
        )
        return
    if op.use.security is not None and not is_market_reference(op.use.security):
        invalid(
            f"参考证券 {op.use.security.market}.{op.use.security.code} 不在受支持的行情或指数范围内",
            "security",
            node_id,
            port=port_id,
        )
    if not op.use.formula_id.strip():
        invalid("公式操作数须选择公式", "comparisons", node_id, port=port_id)
    if (
        control_flow
        and op.use.security is None
        and known_global_uses is not None
        and dump(op.use) not in known_global_uses
    ):
        invalid(
            "纯控制流节点引用依赖证券行情的公式时必须指定参考证券或指数",
            "security",
            node_id,
            port=port_id,
        )
    if op.output is None:
        if op.use.outputs:
            invalid("末尾未命名信号引用不能同时选择命名输出", "comparisons", node_id, port=port_id)
        if not allow_signal:
            invalid("信号输出不能作为数值比较的右操作数或区间端点", "comparisons", node_id, port=port_id)
    else:
        if not op.output.strip() or op.use.outputs != (op.output,):
            invalid("公式操作数须选择单个命名输出且与引用一致", "comparisons", node_id, port=port_id)
        if not allow_signal and _is_signal_output(op.use.formula_id, op.output, signal_outputs):
            invalid("信号输出不能作为数值比较的右操作数或区间端点", "comparisons", node_id, port=port_id)
    for param_val in op.use.parameters.values():
        _validate_operand(
            param_val,
            node_id,
            port_id,
            ranked=ranked,
            scored=scored,
            has_holdings=has_holdings,
            has_strategy_hit_count=has_strategy_hit_count,
            has_watchlist=has_watchlist,
            has_order_event=has_order_event,
            has_unit_risk_event=has_unit_risk_event,
            computed_fields=computed_fields,
            local_node_id=local_node_id,
            signal_outputs=signal_outputs,
            allow_signal=False,
            control_flow=control_flow,
            known_global_uses=known_global_uses,
        )
    _validate_fallback(
        op.fallback,
        node_id,
        port_id,
        ranked=ranked,
        scored=scored,
        has_holdings=has_holdings,
        has_strategy_hit_count=has_strategy_hit_count,
        has_watchlist=has_watchlist,
        has_order_event=has_order_event,
        has_unit_risk_event=has_unit_risk_event,
        computed_fields=computed_fields,
        local_node_id=local_node_id,
        signal_outputs=signal_outputs,
        control_flow=control_flow,
        known_global_uses=known_global_uses,
    )


def _validate_comparison(
    comparison: Comparison,
    node_id: str,
    port_id: str,
    *,
    ranked: bool,
    scored: bool,
    has_holdings: bool = False,
    has_strategy_hit_count: bool = False,
    has_watchlist: bool = False,
    has_order_event: bool = False,
    has_unit_risk_event: bool = False,
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
    local_node_id: str | None = None,
    has_unit_scope: bool = False,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    reject_unscoped_position: bool = False,
    control_flow: bool = False,
    known_global_uses: AbstractSet[str] | None = None,
) -> None:
    _validate_operand(
        comparison.threshold,
        node_id,
        port_id,
        ranked=ranked,
        scored=scored,
        has_holdings=has_holdings,
        has_strategy_hit_count=has_strategy_hit_count,
        has_watchlist=has_watchlist,
        has_order_event=has_order_event,
        has_unit_risk_event=has_unit_risk_event,
        computed_fields=computed_fields,
        local_node_id=local_node_id,
        has_unit_scope=has_unit_scope,
        signal_outputs=signal_outputs,
        allow_signal=False,
        reject_unscoped_position=reject_unscoped_position,
        control_flow=control_flow,
        known_global_uses=known_global_uses,
    )
    if comparison.operator == "between":
        if comparison.upper is None:
            invalid("闭区间须配置上限操作数", "comparisons", node_id, port=port_id)
        _validate_operand(
            comparison.upper,
            node_id,
            port_id,
            ranked=ranked,
            scored=scored,
            has_holdings=has_holdings,
            has_strategy_hit_count=has_strategy_hit_count,
            has_watchlist=has_watchlist,
            has_order_event=has_order_event,
            has_unit_risk_event=has_unit_risk_event,
            computed_fields=computed_fields,
            local_node_id=local_node_id,
            has_unit_scope=has_unit_scope,
            signal_outputs=signal_outputs,
            allow_signal=False,
            reject_unscoped_position=reject_unscoped_position,
            control_flow=control_flow,
            known_global_uses=known_global_uses,
        )
        if (
            isinstance(comparison.threshold, ConstantValue)
            and isinstance(comparison.upper, ConstantValue)
            and comparison.upper.value < comparison.threshold.value
        ):
            invalid("闭区间上限不能小于下限", "comparisons", node_id, port=port_id)
    elif comparison.upper is not None:
        invalid("仅闭区间运算符支持上限", "comparisons", node_id, port=port_id)


def _validate_condition_group(
    group: ConditionGroup,
    node_id: str,
    port_id: str,
    *,
    ranked: bool,
    scored: bool,
    has_holdings: bool = False,
    has_strategy_hit_count: bool = False,
    has_watchlist: bool = False,
    has_order_event: bool = False,
    has_unit_risk_event: bool = False,
    computed_fields: tuple[ComputedFieldMeta, ...] = (),
    local_node_id: str | None = None,
    has_unit_scope: bool = False,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    reject_unscoped_position: bool = False,
    control_flow: bool = False,
    known_global_uses: AbstractSet[str] | None = None,
) -> None:
    if not group.items:
        invalid("条件组至少需要一个条件或子条件组", "conditions", node_id, port=port_id)
    for cond in group.items:
        if isinstance(cond, ConditionGroup):
            _validate_condition_group(
                cond,
                node_id,
                port_id,
                ranked=ranked,
                scored=scored,
                has_holdings=has_holdings,
                has_strategy_hit_count=has_strategy_hit_count,
                has_watchlist=has_watchlist,
                has_order_event=has_order_event,
                has_unit_risk_event=has_unit_risk_event,
                computed_fields=computed_fields,
                local_node_id=local_node_id,
                has_unit_scope=has_unit_scope,
                signal_outputs=signal_outputs,
                reject_unscoped_position=reject_unscoped_position,
                control_flow=control_flow,
                known_global_uses=known_global_uses,
            )
            continue
        assert isinstance(cond, CompareCondition)
        _validate_operand(
            cond.left,
            node_id,
            port_id,
            ranked=ranked,
            scored=scored,
            has_holdings=has_holdings,
            has_strategy_hit_count=has_strategy_hit_count,
            has_watchlist=has_watchlist,
            has_order_event=has_order_event,
            has_unit_risk_event=has_unit_risk_event,
            computed_fields=computed_fields,
            local_node_id=local_node_id,
            has_unit_scope=has_unit_scope,
            signal_outputs=signal_outputs,
            allow_signal=True,
            reject_unscoped_position=reject_unscoped_position,
            control_flow=control_flow,
            known_global_uses=known_global_uses,
        )
        if isinstance(cond.left, FormulaOutputValue) and (
            cond.left.output is None or _is_signal_output(cond.left.use.formula_id, cond.left.output, signal_outputs)
        ):
            _validate_signal_comparison(cond.comparison, node_id, port_id)
        else:
            _validate_comparison(
                cond.comparison,
                node_id,
                port_id,
                ranked=ranked,
                scored=scored,
                has_holdings=has_holdings,
                has_strategy_hit_count=has_strategy_hit_count,
                has_watchlist=has_watchlist,
                has_order_event=has_order_event,
                has_unit_risk_event=has_unit_risk_event,
                computed_fields=computed_fields,
                local_node_id=local_node_id,
                has_unit_scope=has_unit_scope,
                signal_outputs=signal_outputs,
                reject_unscoped_position=reject_unscoped_position,
                control_flow=control_flow,
                known_global_uses=known_global_uses,
            )


def _ports_by_id(node: Node) -> tuple[dict[str, PortDescriptor], dict[str, PortDescriptor]]:
    if isinstance(node.config, RouteNode):
        for rule in node.config.rules:
            if not rule.port_id.strip() or rule.port_id in ROUTE_RESERVED_PORT_IDS:
                invalid("规则端口身份为空或与保留端口冲突", "ports", node.node_id, port=rule.port_id)
    in_ports: dict[str, PortDescriptor] = {}
    out_ports: dict[str, PortDescriptor] = {}
    for port in node_ports(node.config):
        target = in_ports if port.direction == "in" else out_ports
        if not port.port_id.strip() or port.port_id in target:
            invalid("节点声明了空或重复端口身份", "ports", node.node_id, port=port.port_id)
        target[port.port_id] = port
    return in_ports, out_ports


def analyze(
    graph: Graph,
    *,
    constant_uses: AbstractSet[str] = frozenset(),
    constant_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    known_global_uses: AbstractSet[str] | None = None,
) -> tuple[Step, ...]:
    """
    按拓扑次序返回可独立执行的节点；校验端口身份、方向、类型、容量、交易资格限制、无环与入口覆盖，
    无效图抛出带位置的拒绝。

    :param graph: 待校验的工作流图。
    :param constant_uses: 已知仅依赖常量或参数的公式引用规范键集合，用于阻止纯常量条件解除不可计算交易限制。
    :param constant_outputs: 公式引用规范键到纯常量命名输出集合的映射，用于多输出条件按输出粒度校验交易资格解除。
    :param signal_outputs: 公式标识到信号类命名输出集合的映射，用于约束信号输出仅允许按是/否判断且不得作数值右操作数。
    :param known_global_uses: 已知无需个股行情即可求值的公式引用规范键集合（纯常量或纯市场广度）；为空时跳过纯控制流公式延迟校验。
    :return: 按拓扑次序排列的已验证数据节点步骤元组。
    """
    ordered, _ = _analyze_impl(
        graph,
        constant_uses=constant_uses,
        constant_outputs=constant_outputs,
        signal_outputs=signal_outputs,
        known_global_uses=known_global_uses,
        collect=None,
    )
    return ordered


def inspect_graph(
    graph: Graph,
    *,
    constant_uses: AbstractSet[str] = frozenset(),
    constant_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    known_global_uses: AbstractSet[str] | None = None,
) -> tuple[tuple[Step, ...], tuple[Problem, ...]]:
    """
    对草稿图执行与 analyze 同源的静态校验并尽可能收集全部节点与连线问题，供编辑器就地提示而不重复实现规则。

    :param graph: 待检查的工作流草稿图。
    :param constant_uses: 已知仅依赖常量或参数的公式引用规范键集合。
    :param constant_outputs: 公式引用规范键到纯常量命名输出集合的映射。
    :param signal_outputs: 公式标识到信号类命名输出集合的映射。
    :param known_global_uses: 已知无需个股行情即可求值的公式引用规范键集合。
    :return: 已解析步骤元组与收集到的全部问题元组。
    """
    issues: list[Problem] = []
    ordered, _ = _analyze_impl(
        graph,
        constant_uses=constant_uses,
        constant_outputs=constant_outputs,
        signal_outputs=signal_outputs,
        known_global_uses=known_global_uses,
        collect=issues,
    )
    return ordered, tuple(issues)


def _port_capabilities(state: PortState) -> GraphCapabilities:
    return GraphCapabilities(
        has_source=state.has_strategy_hit_count,
        has_units=state.has_holdings,
        has_watchlist=state.has_watchlist,
        ranked=state.ranked,
        scored=state.scored,
        has_order_event=state.has_order_event,
        has_unit_risk_event=state.has_unit_risk_event,
        computed_fields=state.computed_fields,
        holding_unit_ids=state.holding_unit_ids,
        source_strategies=state.source_strategies,
    )


def _analyze_impl(
    graph: Graph,
    *,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
    signal_outputs: Mapping[str, AbstractSet[str]],
    known_global_uses: AbstractSet[str] | None,
    collect: list[Problem] | None,
) -> tuple[tuple[Step, ...], tuple[Problem, ...]]:
    def _record(problem: Problem) -> None:
        if collect is None:
            raise Rejected(problem)
        collect.append(problem)

    nodes: dict[str, Node] = {}
    in_ports: dict[str, dict[str, PortDescriptor]] = {}
    out_ports: dict[str, dict[str, PortDescriptor]] = {}
    for n in graph.nodes:
        if not n.node_id.strip() or n.node_id in nodes:
            _record(Problem("invalid", "节点标识为空或重复", node_id=n.node_id, field="node_id"))
            continue
        if not isfinite(n.x) or not isfinite(n.y):
            _record(
                Problem(
                    "invalid",
                    "画布坐标必须是有限数值",
                    node_id=n.node_id,
                    field="x" if not isfinite(n.x) else "y",
                )
            )
        nodes[n.node_id] = n
        try:
            n_in, n_out = _ports_by_id(n)
            in_ports[n.node_id] = n_in
            out_ports[n.node_id] = n_out
        except Rejected as exc:
            _record(exc.problem)
            fb_in: dict[str, PortDescriptor] = {}
            fb_out: dict[str, PortDescriptor] = {}
            for port in node_ports(n.config):
                target_map = fb_in if port.direction == "in" else fb_out
                if port.port_id.strip() and port.port_id not in target_map:
                    target_map[port.port_id] = port
            in_ports[n.node_id] = fb_in
            out_ports[n.node_id] = fb_out

    incoming_by_port: dict[tuple[str, str], list[Edge]] = {}
    outgoing_by_port: dict[tuple[str, str], list[Edge]] = {}
    data_inputs: dict[str, list[InputBinding]] = {k: [] for k in nodes}
    start_inputs: dict[str, list[InputBinding]] = {k: [] for k in nodes}
    parents: dict[str, list[str]] = {k: [] for k in nodes}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    seen_edge_ids: set[str] = set()
    seen_port_pairs: set[tuple[str, str, str, str]] = set()

    for e in graph.edges:
        a, sp, b, tp = e.source_node_id, e.source_port_id, e.target_node_id, e.target_port_id
        if not e.edge_id.strip() or e.edge_id in seen_edge_ids or a not in nodes or b not in nodes:
            _record(Problem("invalid", "连线标识为空、重复或节点不存在", edge_id=e.edge_id, field="edges"))
            continue
        seen_edge_ids.add(e.edge_id)

        source_port = out_ports[a].get(sp)
        if source_port is None:
            if sp in in_ports[a]:
                _record(
                    Problem(
                        "invalid",
                        "连线起点必须是输出端口",
                        node_id=a,
                        edge_id=e.edge_id,
                        field="source_port_id",
                        port_id=sp,
                    )
                )
            else:
                _record(
                    Problem(
                        "invalid",
                        "起点输出端口不存在",
                        node_id=a,
                        edge_id=e.edge_id,
                        field="source_port_id",
                        port_id=sp,
                    )
                )
            continue

        target_port = in_ports[b].get(tp)
        if target_port is None:
            if tp in out_ports[b]:
                _record(
                    Problem(
                        "invalid",
                        "连线终点必须是输入端口",
                        node_id=b,
                        edge_id=e.edge_id,
                        field="target_port_id",
                        port_id=tp,
                    )
                )
            else:
                _record(
                    Problem(
                        "invalid",
                        "终点输入端口不存在",
                        node_id=b,
                        edge_id=e.edge_id,
                        field="target_port_id",
                        port_id=tp,
                    )
                )
            continue

        if source_port.edge_kind != e.kind or target_port.edge_kind != e.kind:
            _record(Problem("invalid", "连线类型与端口不匹配", node_id=b, edge_id=e.edge_id, field="edges", port_id=tp))
            continue

        pair = (a, sp, b, tp)
        if pair in seen_port_pairs:
            _record(Problem("invalid", "同一对端口不能重复连线", edge_id=e.edge_id, field="edges"))
            continue
        seen_port_pairs.add(pair)

        if e.kind == "data" and not (set(source_port.data_types) & set(target_port.data_types)):
            _record(Problem("invalid", "端口数据类型不匹配", node_id=b, edge_id=e.edge_id, field="edges", port_id=tp))

        outgoing_by_port.setdefault((a, sp), []).append(e)
        incoming_by_port.setdefault((b, tp), []).append(e)

        if e.kind == "data":
            data_inputs[b].append(InputBinding(e.edge_id, a, sp, tp))
            if a not in parents[b]:
                parents[b].append(a)
                children[a].append(b)
        else:
            start_inputs[b].append(InputBinding(e.edge_id, a, sp, tp))
            src_cfg = nodes[a].config
            if (not isinstance(src_cfg, TriggerNode) or is_event_schedule(src_cfg.schedule)) and a not in parents[b]:
                parents[b].append(a)
                children[a].append(b)

    degree = {k: len(v) for k, v in parents.items()}
    queue = deque(k for k in nodes if not degree[k])
    steps: dict[str, Step] = {}
    while queue:
        k = queue.popleft()
        n = nodes[k]
        c = n.config
        declared_in = in_ports[k]
        declared_out = out_ports[k]
        ins = data_inputs[k]
        s_ins = start_inputs[k]

        for port in (*declared_in.values(), *declared_out.values()):
            connected = (
                incoming_by_port.get((k, port.port_id), [])
                if port.direction == "in"
                else outgoing_by_port.get((k, port.port_id), [])
            )
            if len(connected) < port.min_edges:
                _record(
                    Problem(
                        "invalid",
                        f"端口「{port.label}」至少需要 {port.min_edges} 条连线",
                        node_id=k,
                        field="edges",
                        port_id=port.port_id,
                    )
                )
            if port.max_edges is not None and len(connected) > port.max_edges:
                _record(
                    Problem(
                        "invalid",
                        f"端口「{port.label}」最多允许 {port.max_edges} 条连线",
                        node_id=k,
                        field="edges",
                        port_id=port.port_id,
                    )
                )

        start_scalars_list: list[ComputedFieldMeta] = []
        start_has_order_event = False
        start_has_unit_risk_event = False
        for s_inp in s_ins:
            src_node = nodes[s_inp.source_node_id]
            if isinstance(src_node.config, TriggerNode):
                if isinstance(src_node.config.schedule, OrderEventSchedule):
                    start_has_order_event = True
                if isinstance(src_node.config.schedule, UnitRiskEventSchedule):
                    start_has_unit_risk_event = True
            elif s_inp.source_node_id in steps:
                src_port = steps[s_inp.source_node_id].output_port(s_inp.source_port_id)
                start_scalars_list.extend(src_port.computed_fields)
                if src_port.has_order_event:
                    start_has_order_event = True
                if src_port.has_unit_risk_event:
                    start_has_unit_risk_event = True
        start_scalars = deduplicate_computed_meta(tuple(start_scalars_list))
        is_control_node = (isinstance(c, (ComputeNode, RouteNode)) and c.flow_mode == "control") or isinstance(
            c, UnitRiskNode
        )

        prev_binding: InputBinding | None = None
        prev_port: PortState | None = None
        if is_control_node:
            upstream = GraphCapabilities(
                has_order_event=start_has_order_event,
                has_unit_risk_event=start_has_unit_risk_event,
                computed_fields=start_scalars,
            )
            out_caps = upstream
        elif isinstance(c, SetNode):
            in_states = [steps[inp.source_node_id].output_port(inp.source_port_id) for inp in ins]
            if c.operation == "difference":
                minuend_binding = next((inp for inp in ins if inp.target_port_id == "minuend"), None)
                active_states = (
                    [steps[minuend_binding.source_node_id].output_port(minuend_binding.source_port_id)]
                    if minuend_binding is not None
                    else []
                )
            else:
                active_states = in_states
            upstream = merge_upstream_capabilities(
                tuple(_port_capabilities(st) for st in active_states),
                preserve_order_stats=False,
            )
            out_caps = node_output_capabilities(n, upstream)
        else:
            prev_binding = ins[0] if ins else None
            if prev_binding is not None:
                prev_port = steps[prev_binding.source_node_id].output_port(prev_binding.source_port_id)
                upstream = _port_capabilities(prev_port)
            else:
                prev_port = None
                upstream = GraphCapabilities(
                    has_order_event=start_has_order_event,
                    has_unit_risk_event=start_has_unit_risk_event,
                    computed_fields=start_scalars,
                )
            out_caps = node_output_capabilities(n, upstream)
            if prev_binding is None and (start_scalars or start_has_order_event or start_has_unit_risk_event):
                out_caps = replace(
                    out_caps,
                    computed_fields=deduplicate_computed_meta((*start_scalars, *out_caps.computed_fields)),
                    has_order_event=out_caps.has_order_event or start_has_order_event,
                    has_unit_risk_event=out_caps.has_unit_risk_event or start_has_unit_risk_event,
                )

        has_holdings = out_caps.has_units
        holding_unit_ids = out_caps.holding_unit_ids
        source_strategies = out_caps.source_strategies
        has_strategy_hit_count = out_caps.has_source
        has_watchlist = out_caps.has_watchlist
        has_order_event = out_caps.has_order_event
        has_unit_risk_event = out_caps.has_unit_risk_event
        computed_fields = out_caps.computed_fields
        ranked, scored = out_caps.ranked, out_caps.scored
        trade_eligibility: TradeEligibility = "eligible"
        rank_data_backed = False
        port_eligibilities: dict[str, TradeEligibility] = {}
        try:
            if isinstance(c, TriggerNode):
                if not c.name.strip():
                    invalid("须填写入口名称", "name", k)
                if error := schedule_error(c.schedule):
                    invalid(error, "schedule", k)
                if not n.enabled:
                    invalid("请通过暂停控制停用入口", "enabled", k)
                if is_event_schedule(c.schedule):
                    out_count = len(outgoing_by_port.get((k, "out"), [])) + len(outgoing_by_port.get((k, "start"), []))
                    if out_count < 1:
                        invalid("事件入口至少需要连接一条事件股票或启动连线", "edges", k, port="out")
                if isinstance(c.schedule, OrderEventSchedule) and c.schedule.scope == "current_workflow":
                    for target_nid in c.schedule.node_ids:
                        target_node = nodes.get(target_nid)
                        if target_node is None or not isinstance(target_node.config, TradeNode):
                            invalid(f"监听的交易节点 {target_nid} 不存在或不是交易节点", "schedule", k)
            elif isinstance(c, SourceNode):
                if not c.plugin_id.strip() or not c.strategy_id.strip():
                    invalid("须选择来源策略", "source", k)
            elif isinstance(c, WatchlistNode):
                if not c.watchlist_id.strip():
                    invalid("须选择目标股票池", "watchlist_id", k)
            elif isinstance(c, (PositionsNode, OpenOrdersNode)):
                if not c.unit_ids or len(c.unit_ids) != len(set(c.unit_ids)) or any(not u.strip() for u in c.unit_ids):
                    invalid("须明确选择不同的交易单元", "unit_ids", k)
            elif isinstance(c, SecuritiesNode):
                if not c.securities:
                    invalid("须至少指定一只普通 A 股", "securities", k)
                seen_securities: set[tuple[str, str]] = set()
                for sec in c.securities:
                    if market_for(sec.code) != sec.market:
                        invalid(f"证券 {sec.market}.{sec.code} 不是受支持的普通 A 股", "securities", k)
                    sec_key = (sec.market, sec.code)
                    if sec_key in seen_securities:
                        invalid(f"指定股票包含重复证券 {sec.market}.{sec.code}", "securities", k)
                    seen_securities.add(sec_key)
            elif isinstance(c, SetNode):
                in_elig = [st.trade_eligibility for st in in_states]
                if c.operation == "union" and in_states:
                    if all(e == "eligible" for e in in_elig):
                        trade_eligibility = "eligible"
                    elif all(e == "restricted" for e in in_elig):
                        trade_eligibility = "restricted"
                    else:
                        trade_eligibility = "mixed"
                elif c.operation == "intersection" and in_states:
                    if any(e == "restricted" for e in in_elig):
                        trade_eligibility = "restricted"
                    elif any(e == "mixed" for e in in_elig):
                        trade_eligibility = "mixed"
                    else:
                        trade_eligibility = "eligible"
                elif c.operation == "difference" and active_states:
                    trade_eligibility = active_states[0].trade_eligibility
            else:
                if prev_binding is not None and prev_port is not None:
                    trade_eligibility = prev_port.trade_eligibility
                    rank_data_backed = prev_port.rank_data_backed
                    target_port = declared_in[prev_binding.target_port_id]
                else:
                    target_port = next(iter(declared_in.values()), None) or next(iter(declared_out.values()))
                if isinstance(c, ComputeNode):
                    if not c.fields:
                        invalid("计算节点至少需要定义一个命名字段或公式输出", "fields", k)
                    node_display = n.name.strip() or f"计算 {k[:6]}"
                    emitted_names: set[str] = set()
                    progressive_fields: list[ComputedFieldMeta] = list(upstream.computed_fields)
                    scalar_names_so_far: set[str] = {m.name for m in progressive_fields if m.is_scalar}
                    for item in c.fields:
                        if isinstance(item, ComputedField):
                            field_name = item.name.strip()
                            if not field_name or not re.fullmatch(IDENT, field_name) or field_name.upper() in RESERVED:
                                invalid(f"命名字段「{item.name}」不合法或与保留词冲突", "fields", k)
                            if field_name in emitted_names:
                                invalid(f"同一计算节点内字段名「{field_name}」不能重复", "fields", k)
                            _validate_operand(
                                item.value,
                                k,
                                None,
                                ranked=ranked,
                                scored=scored,
                                has_holdings=has_holdings,
                                has_strategy_hit_count=has_strategy_hit_count,
                                has_watchlist=has_watchlist,
                                has_order_event=has_order_event,
                                has_unit_risk_event=has_unit_risk_event,
                                computed_fields=tuple(progressive_fields),
                                local_node_id=k,
                                signal_outputs=signal_outputs,
                                allow_signal=True,
                                control_flow=is_control_node,
                                known_global_uses=known_global_uses,
                            )
                            emitted_names.add(field_name)
                            is_real = _operand_is_real(
                                item.value, rank_data_backed, constant_uses, tuple(progressive_fields)
                            )
                            is_scalar = is_control_node or is_scalar_value_spec(item.value, scalar_names_so_far)
                            if is_scalar:
                                scalar_names_so_far.add(field_name)
                            progressive_fields.append(
                                ComputedFieldMeta(
                                    k, node_display, field_name, item.unit, data_backed=is_real, is_scalar=is_scalar
                                )
                            )
                        else:
                            if item.use.security is not None and not is_market_reference(item.use.security):
                                invalid(
                                    f"参考证券 {item.use.security.market}.{item.use.security.code} 不在受支持的行情或指数范围内",
                                    "security",
                                    k,
                                )
                            if not item.use.formula_id.strip():
                                invalid("多输出公式绑定须选择公式", "fields", k)
                            if (
                                is_control_node
                                and item.use.security is None
                                and known_global_uses is not None
                                and dump(item.use) not in known_global_uses
                            ):
                                invalid(
                                    "纯控制流节点引用依赖证券行情的公式时必须指定参考证券或指数",
                                    "security",
                                    k,
                                )
                            if not item.use.outputs or len(set(item.use.outputs)) != len(item.use.outputs):
                                invalid("多输出公式绑定须选择至少一个且不重复的命名输出", "fields", k)
                            for param_val in item.use.parameters.values():
                                _validate_operand(
                                    param_val,
                                    k,
                                    None,
                                    ranked=ranked,
                                    scored=scored,
                                    has_holdings=has_holdings,
                                    has_strategy_hit_count=has_strategy_hit_count,
                                    has_watchlist=has_watchlist,
                                    has_order_event=has_order_event,
                                    has_unit_risk_event=has_unit_risk_event,
                                    computed_fields=tuple(progressive_fields),
                                    local_node_id=k,
                                    signal_outputs=signal_outputs,
                                    allow_signal=False,
                                    control_flow=is_control_node,
                                    known_global_uses=known_global_uses,
                                )
                            _validate_fallback(
                                item.fallback,
                                k,
                                None,
                                ranked=ranked,
                                scored=scored,
                                has_holdings=has_holdings,
                                has_strategy_hit_count=has_strategy_hit_count,
                                has_watchlist=has_watchlist,
                                has_order_event=has_order_event,
                                has_unit_risk_event=has_unit_risk_event,
                                computed_fields=tuple(progressive_fields),
                                local_node_id=k,
                                signal_outputs=signal_outputs,
                                control_flow=is_control_node,
                                known_global_uses=known_global_uses,
                            )
                            use_key = dump(item.use)
                            const_outs = constant_outputs.get(use_key, ())
                            all_const = use_key in constant_uses
                            is_scalar = (
                                is_control_node
                                or item.use.security is not None
                                or all_const
                                or (known_global_uses is not None and use_key in known_global_uses)
                            )
                            for out_name in item.use.outputs:
                                field_name = item.aliases.get(out_name, out_name).strip()
                                if (
                                    not field_name
                                    or not re.fullmatch(IDENT, field_name)
                                    or field_name.upper() in RESERVED
                                ):
                                    invalid(f"命名字段「{field_name}」不合法或与保留词冲突", "fields", k)
                                if field_name in emitted_names:
                                    invalid(f"同一计算节点内字段名「{field_name}」不能重复", "fields", k)
                                emitted_names.add(field_name)
                                is_real = not (all_const or out_name in const_outs)
                                if is_scalar:
                                    scalar_names_so_far.add(field_name)
                                progressive_fields.append(
                                    ComputedFieldMeta(
                                        k, node_display, field_name, "number", data_backed=is_real, is_scalar=is_scalar
                                    )
                                )
                    computed_fields = deduplicate_computed_meta(tuple(progressive_fields))
                elif isinstance(c, RouteNode):
                    if c.unit_ids and (
                        is_control_node
                        or len(c.unit_ids) != len(set(c.unit_ids))
                        or any(not u.strip() for u in c.unit_ids)
                    ):
                        invalid(
                            "纯控制流条件分流不支持按单元拆分成员"
                            if is_control_node
                            else "筛选指定的交易单元不能重复或为空",
                            "unit_ids",
                            k,
                        )
                    if c.unit_ids:
                        holding_unit_ids = frozenset(c.unit_ids)
                    route_has_unit_scope = has_holdings or bool(holding_unit_ids)
                    if not c.show_incomputable and outgoing_by_port.get((k, ROUTE_INCOMPUTABLE_PORT_ID)):
                        invalid(
                            "已连接的「不可计算」出口不可隐藏", "show_incomputable", k, port=ROUTE_INCOMPUTABLE_PORT_ID
                        )
                    if not c.rules:
                        invalid("条件分流至少需要一条普通规则", "rules", k)
                    if not c.show_other and outgoing_by_port.get((k, ROUTE_OTHER_PORT_ID)):
                        invalid("已连接的「其他」出口不可隐藏", "show_other", k, port=ROUTE_OTHER_PORT_ID)
                    seen_names: set[str] = set(ROUTE_RESERVED_RULE_NAMES)
                    for rule in c.rules:
                        clean_name = rule.name.strip()
                        if not clean_name:
                            invalid("规则名称不能为空", "rules", k, port=rule.port_id)
                        if clean_name in seen_names:
                            invalid("同一节点内的规则名称不能重复或与固定出口重名", "rules", k, port=rule.port_id)
                        seen_names.add(clean_name)
                        if rule.confirmation.mode == "consecutive_count" and rule.confirmation.count < 1:
                            invalid("连续满足次数须为正整数", "rules", k, port=rule.port_id)
                        if rule.confirmation.mode == "duration_seconds" and rule.confirmation.seconds <= 0:
                            invalid("持续满足秒数须大于 0", "rules", k, port=rule.port_id)
                        _validate_condition_group(
                            rule.condition,
                            k,
                            rule.port_id,
                            ranked=ranked,
                            scored=scored,
                            has_holdings=has_holdings,
                            has_strategy_hit_count=has_strategy_hit_count,
                            has_watchlist=has_watchlist,
                            has_order_event=has_order_event,
                            has_unit_risk_event=has_unit_risk_event,
                            computed_fields=computed_fields,
                            has_unit_scope=route_has_unit_scope,
                            signal_outputs=signal_outputs,
                            control_flow=is_control_node,
                            known_global_uses=known_global_uses,
                        )
                        lifts_match = _rule_lifts_match(
                            rule, rank_data_backed, constant_uses, constant_outputs, computed_fields
                        )
                        port_eligibilities[rule.port_id] = (
                            "eligible" if (trade_eligibility == "eligible" or lifts_match) else trade_eligibility
                        )
                    lifts_other = any(
                        _rule_lifts_other(r, rank_data_backed, constant_uses, constant_outputs, computed_fields)
                        for r in c.rules
                    )
                    port_eligibilities[ROUTE_OTHER_PORT_ID] = (
                        "eligible" if (trade_eligibility == "eligible" or lifts_other) else trade_eligibility
                    )
                    port_eligibilities[ROUTE_INCOMPUTABLE_PORT_ID] = "restricted"
                elif isinstance(c, SortNode):
                    prev_ranked, prev_scored = upstream.ranked, upstream.scored
                    if c.top_n is not None and (isinstance(c.top_n, bool) or c.top_n < 0):
                        invalid("截取数量不能为负", "top_n", k)
                    if not c.terms or (c.method == "single" and len(c.terms) != 1):
                        invalid("排序项、方向或权重无效", "terms", k)
                    reject_unscoped = len(holding_unit_ids) > 1
                    for t in c.terms:
                        if not isfinite(t.weight) or t.weight < 0:
                            invalid("排序项、方向或权重无效", "terms", k)
                        _validate_operand(
                            t.value,
                            k,
                            None,
                            ranked=prev_ranked,
                            scored=prev_scored,
                            has_holdings=has_holdings,
                            has_strategy_hit_count=has_strategy_hit_count,
                            has_watchlist=has_watchlist,
                            has_order_event=has_order_event,
                            has_unit_risk_event=has_unit_risk_event,
                            computed_fields=computed_fields,
                            signal_outputs=signal_outputs,
                            allow_signal=True,
                            reject_unscoped_position=reject_unscoped,
                        )
                    if not any(t.weight > 0 for t in c.terms):
                        invalid("排序项、方向或权重无效", "terms", k)
                    rank_data_backed = any(
                        t.weight > 0 and _operand_is_real(t.value, rank_data_backed, constant_uses, computed_fields)
                        for t in c.terms
                    )
                elif isinstance(c, TakeNode):
                    # 0 表示成功的空集；负数会让切片静默丢弃末尾成员，必须拒绝。
                    if c.count < 0:
                        invalid("截取数量不能为负", "count", k)
                elif isinstance(c, WatchlistWriteNode):
                    if not c.watchlist_id.strip():
                        invalid("须选择目标股票池", "watchlist_id", k)
                    if c.capture_fields:
                        cleaned = [name.strip() for name in c.capture_fields]
                        if any(not name for name in cleaned) or len(cleaned) != len(set(cleaned)):
                            invalid("显式捕获字段名不能为空或重复", "capture_fields", k)
                        elif c.operation != "remove":
                            available_names = {meta.name for meta in computed_fields}
                            missing = [name for name in cleaned if name not in available_names]
                            if missing:
                                invalid(f"上游不存在捕获字段「{'、'.join(missing)}」", "capture_fields", k)
                elif isinstance(c, TradeNode):
                    if prev_binding is not None and trade_eligibility == "restricted":
                        invalid(
                            "不可计算出口成员未经有效替代判断，不能直接连接交易节点",
                            "edges",
                            k,
                            prev_binding.edge_id,
                            target_port.port_id,
                        )
                    if c.unit_scope == "inherit":
                        if not has_holdings and not holding_unit_ids:
                            invalid(
                                "当前输入缺少交易单元归属，请改为指定交易单元或从持仓路径接入",
                                "edges",
                                k,
                                prev_binding.edge_id if prev_binding is not None else None,
                                target_port.port_id,
                            )
                        if c.unit_ids:
                            invalid("沿用输入归属时不能同时指定交易单元列表", "unit_ids", k)
                    elif (
                        not c.unit_ids
                        or len(c.unit_ids) != len(set(c.unit_ids))
                        or any(not u.strip() for u in c.unit_ids)
                    ):
                        invalid("须明确选择不同的交易单元", "unit_ids", k)
                    s = c.sizing
                    trade_has_unit_scope = (
                        has_holdings or bool(holding_unit_ids) or (c.unit_scope == "fixed" and bool(c.unit_ids))
                    )
                    if c.action == "buy" and s.mode not in BUY_SIZING_MODES:
                        invalid("买入节点不支持当前数量方式", "sizing", k)
                    elif c.action == "sell" and s.mode not in SELL_SIZING_MODES:
                        invalid("卖出节点不支持当前数量方式", "sizing", k)
                    elif c.action == "rebalance" and s.mode not in REBALANCE_SIZING_MODES:
                        invalid("调仓节点不支持当前数量方式", "sizing", k)

                    val_spec = s.value
                    if s.mode == "all":
                        if val_spec is not None:
                            invalid("全部卖出无需填写数值", "sizing", k)
                    else:
                        if val_spec is None:
                            invalid("请填写交易数量、金额或比例", "sizing", k)
                        _validate_operand(
                            val_spec,
                            k,
                            None,
                            ranked=ranked,
                            scored=scored,
                            has_holdings=has_holdings,
                            has_strategy_hit_count=has_strategy_hit_count,
                            has_watchlist=has_watchlist,
                            has_order_event=has_order_event,
                            has_unit_risk_event=has_unit_risk_event,
                            computed_fields=computed_fields,
                            has_unit_scope=trade_has_unit_scope,
                            signal_outputs=signal_outputs,
                            allow_signal=False,
                        )
                        if isinstance(val_spec, ConstantValue):
                            v = val_spec.value
                            if isinstance(v, bool) or not isfinite(v):
                                invalid("交易数量或比例须为有限数值", "sizing", k)
                            if s.mode == "fixed_shares" and (v <= 0 or not float(v).is_integer()):
                                invalid("固定股数须为正整数", "sizing", k)
                            elif s.mode == "fixed_amount" and v <= 0:
                                invalid("固定金额须大于 0", "sizing", k)
                            elif s.mode in (
                                "total_assets_pct",
                                "equal_batch",
                                "position_pct",
                                "sellable_pct",
                                "equal_weight_batch",
                            ) and (v <= 0 or v > 1):
                                invalid("比例须在 0% 到 100% 之间（不含 0%）", "sizing", k)
                            elif s.mode == "target_shares" and (v < 0 or not float(v).is_integer()):
                                invalid("调仓目标股数须为非负整数", "sizing", k)
                            elif s.mode == "target_value" and v < 0:
                                invalid("调仓目标市值不能为负", "sizing", k)
                            elif s.mode == "target_weight_pct" and (v < 0 or v > 1):
                                invalid("目标仓位比例须在 0% 到 100% 之间", "sizing", k)

                    if c.action != "rebalance":
                        if s.direction != "both":
                            invalid("仅调仓节点可限制调仓方向", "sizing", k)
                        if s.min_delta is not None:
                            invalid("仅调仓节点可设置最小调整差额", "sizing", k)
                    elif s.min_delta is not None:
                        _validate_operand(
                            s.min_delta,
                            k,
                            None,
                            ranked=ranked,
                            scored=scored,
                            has_holdings=has_holdings,
                            has_strategy_hit_count=has_strategy_hit_count,
                            has_watchlist=has_watchlist,
                            has_order_event=has_order_event,
                            has_unit_risk_event=has_unit_risk_event,
                            computed_fields=computed_fields,
                            has_unit_scope=trade_has_unit_scope,
                            signal_outputs=signal_outputs,
                            allow_signal=False,
                        )
                        if isinstance(s.min_delta, ConstantValue):
                            mv = s.min_delta.value
                            if isinstance(mv, bool) or not isfinite(mv) or mv <= 0:
                                invalid("最小调整差额阈值须大于 0", "sizing", k)
                            if s.min_delta_unit == "weight_pct" and mv > 1:
                                invalid("最小调整仓位比例须在 0% 到 100% 之间", "sizing", k)

                    if c.max_buy_count is not None:
                        if c.action != "buy":
                            invalid("仅买入节点可设置本次最多买入证券数", "max_buy_count", k)
                        if isinstance(c.max_buy_count, bool) or c.max_buy_count <= 0:
                            invalid("本次最多买入证券数须为正整数", "max_buy_count", k)
                    p = c.rule.pricing
                    if p.offset_mode == "none":
                        if not p.offset_value.is_finite() or p.offset_value != 0:
                            invalid("未启用价格偏移时偏移量须为 0", "pricing", k)
                    elif p.offset_mode == "amount":
                        if not p.offset_value.is_finite():
                            invalid("金额偏移量无效", "pricing", k)
                    elif not p.offset_value.is_finite() or p.offset_value <= -1:
                        invalid("比例偏移量须大于 -100%", "pricing", k)
                    if p.mode in ("bid", "ask"):
                        if (
                            p.rank not in (1, 2, 3, 4, 5)
                            or p.price is not None
                            or p.value is not None
                            or c.rule.pre_submit
                            or c.rule.opening_auction
                            or c.rule.closing_auction
                        ):
                            invalid("盘口定价仅限连续竞价有效档位", "pricing", k)
                    elif p.mode in ("counterparty", "same_side"):
                        if (
                            (p.rank is not None and p.rank not in (1, 2, 3, 4, 5))
                            or p.price is not None
                            or p.value is not None
                            or c.rule.pre_submit
                            or c.rule.opening_auction
                            or c.rule.closing_auction
                        ):
                            invalid("对手方或同侧盘口定价仅限连续竞价 1 至 5 档", "pricing", k)
                    elif p.mode == "fixed":
                        if (
                            p.rank is not None
                            or p.value is not None
                            or p.price is None
                            or not p.price.is_finite()
                            or p.price <= 0
                        ):
                            invalid("固定价格须为正数", "pricing", k)
                    elif p.mode == "field":
                        if p.rank is not None or p.price is not None or not isinstance(p.value, FieldRefValue):
                            invalid("字段定价须选择有效字段引用", "pricing", k)
                        _validate_operand(
                            p.value,
                            k,
                            None,
                            ranked=ranked,
                            scored=scored,
                            has_holdings=has_holdings,
                            has_strategy_hit_count=has_strategy_hit_count,
                            has_watchlist=has_watchlist,
                            computed_fields=computed_fields,
                            has_unit_scope=trade_has_unit_scope,
                            signal_outputs=signal_outputs,
                            allow_signal=False,
                        )
                    elif p.mode == "formula":
                        if (
                            p.rank is not None
                            or p.price is not None
                            or not isinstance(p.value, (FormulaOutputValue, ExpressionValue))
                        ):
                            invalid("公式定价须选择有效公式输出或表达式", "pricing", k)
                        _validate_operand(
                            p.value,
                            k,
                            None,
                            ranked=ranked,
                            scored=scored,
                            has_holdings=has_holdings,
                            has_strategy_hit_count=has_strategy_hit_count,
                            has_watchlist=has_watchlist,
                            computed_fields=computed_fields,
                            has_unit_scope=trade_has_unit_scope,
                            signal_outputs=signal_outputs,
                            allow_signal=False,
                        )
                    elif p.rank is not None or p.price is not None or p.value is not None:
                        invalid("参考价定价不能同时填写档位、固定价或动态来源", "pricing", k)
                elif isinstance(c, CancelNode):
                    if prev_binding is not None and trade_eligibility == "restricted":
                        invalid(
                            "不可计算出口成员未经有效替代判断，不能直接连接撤单节点",
                            "edges",
                            k,
                            prev_binding.edge_id,
                            target_port.port_id,
                        )
                    if c.unit_scope == "inherit":
                        if not has_holdings and not holding_unit_ids:
                            invalid(
                                "当前输入缺少交易单元归属，请改为指定交易单元或从持仓、在途委托路径接入",
                                "edges",
                                k,
                                prev_binding.edge_id if prev_binding is not None else None,
                                target_port.port_id,
                            )
                        if c.unit_ids:
                            invalid("沿用输入归属时不能同时指定交易单元列表", "unit_ids", k)
                    elif (
                        not c.unit_ids
                        or len(c.unit_ids) != len(set(c.unit_ids))
                        or any(not u.strip() for u in c.unit_ids)
                    ):
                        invalid("须明确选择不同的交易单元", "unit_ids", k)
                elif isinstance(c, UnitRiskNode):
                    if (
                        not c.unit_ids
                        or len(c.unit_ids) != len(set(c.unit_ids))
                        or any(not u.strip() for u in c.unit_ids)
                    ):
                        invalid("须明确选择不同的交易单元", "unit_ids", k)
                    if c.trading_mode not in TRADING_MODE_STRICTNESS:
                        invalid("目标交易模式无效", "trading_mode", k)
                    if c.validity not in ("trading_day", "permanent"):
                        invalid("约束有效期无效", "validity", k)
                    if c.total_position_pct is not None:
                        _validate_operand(
                            c.total_position_pct,
                            k,
                            None,
                            ranked=False,
                            scored=False,
                            has_holdings=False,
                            has_strategy_hit_count=False,
                            has_watchlist=False,
                            has_order_event=has_order_event,
                            has_unit_risk_event=has_unit_risk_event,
                            computed_fields=computed_fields,
                            signal_outputs=signal_outputs,
                            allow_signal=False,
                            control_flow=True,
                            known_global_uses=known_global_uses,
                        )
                        if isinstance(c.total_position_pct, ConstantValue):
                            v = c.total_position_pct.value
                            if isinstance(v, bool) or not isfinite(v) or v <= 0 or v > 1:
                                invalid("总仓位上限须在 0% 到 100% 之间（不含 0%）", "total_position_pct", k)
        except Rejected as exc:
            _record(exc.problem)

        scalar_computed = tuple(m for m in computed_fields if m.is_scalar)
        context: Context = "position" if (has_holdings or bool(holding_unit_ids)) else "candidate"
        output_ports = tuple(
            PortState(
                port=port,
                context=None if port.edge_kind == "start" else context,
                ranked=ranked if port.edge_kind == "data" else False,
                scored=scored if port.edge_kind == "data" else False,
                trade_eligibility=port_eligibilities.get(port.port_id, trade_eligibility)
                if port.edge_kind == "data"
                else "eligible",
                rank_data_backed=rank_data_backed if port.edge_kind == "data" else False,
                has_holdings=has_holdings if port.edge_kind == "data" else False,
                holding_unit_ids=holding_unit_ids if port.edge_kind == "data" else frozenset(),
                source_strategies=source_strategies if port.edge_kind == "data" else frozenset(),
                has_strategy_hit_count=has_strategy_hit_count if port.edge_kind == "data" else False,
                has_watchlist=has_watchlist if port.edge_kind == "data" else False,
                has_order_event=has_order_event if port.edge_kind == "data" else start_has_order_event,
                has_unit_risk_event=(has_unit_risk_event if port.edge_kind == "data" else start_has_unit_risk_event),
                computed_fields=computed_fields if port.edge_kind == "data" else scalar_computed,
            )
            for port in declared_out.values()
        )
        steps[k] = Step(
            n,
            tuple(parents[k]),
            context,
            ranked,
            scored,
            tuple(ins),
            output_ports,
            has_holdings=has_holdings,
            holding_unit_ids=holding_unit_ids,
            source_strategies=source_strategies,
            has_strategy_hit_count=has_strategy_hit_count,
            has_watchlist=has_watchlist,
            has_order_event=has_order_event,
            has_unit_risk_event=has_unit_risk_event,
            computed_fields=computed_fields,
            start_inputs=tuple(s_ins),
            start_computed_fields=scalar_computed,
        )
        for child in children[k]:
            degree[child] -= 1
            if not degree[child]:
                queue.append(child)

    if len(steps) != len(nodes):
        for k in nodes:
            if k not in steps:
                _record(Problem("invalid", "图中不能有循环", node_id=k, field="edges"))
    ordered = tuple(
        s
        for s in steps.values()
        if not isinstance(s.node.config, TriggerNode) or is_event_schedule(s.node.config.schedule)
    )
    for entry_id, (_, scope) in entry_scopes(graph, ordered).items():
        covered_ids = {step.node.node_id for step in scope}
        for step in scope:
            for inp in step.inputs:
                if inp.source_node_id not in covered_ids:
                    _record(
                        Problem(
                            "invalid",
                            f"入口 {entry_id} 缺少来自 {inp.source_node_id} 的输入",
                            entry_id=entry_id,
                            node_id=step.node.node_id,
                            edge_id=inp.edge_id,
                            field="edges",
                            port_id=inp.target_port_id,
                        )
                    )
    return ordered, tuple(collect or ())


def entry_steps(ordered: tuple[Step, ...], roots: set[str]) -> tuple[Step, ...]:
    """
    从启动连线或事件入口沿数据依赖取得入口覆盖的拓扑序列。
    """
    reachable = roots.copy()
    selected = []
    for step in ordered:
        if step.node.node_id in reachable or any(parent in reachable for parent in step.parents):
            reachable.add(step.node.node_id)
            selected.append(step)
    return tuple(selected)


def entry_scopes(graph: Graph, ordered: tuple[Step, ...]) -> dict[str, tuple[TriggerNode, tuple[Step, ...]]]:
    """
    按稳定入口身份返回该入口的设置及实际覆盖的节点。
    """
    starts: dict[str, set[str]] = {}
    for edge in graph.edges:
        if edge.kind == "start":
            starts.setdefault(edge.source_node_id, set()).add(edge.target_node_id)
    scopes: dict[str, tuple[TriggerNode, tuple[Step, ...]]] = {}
    for node in graph.nodes:
        if isinstance(node.config, TriggerNode):
            roots = set(starts.get(node.node_id, ()))
            if is_event_schedule(node.config.schedule):
                roots.add(node.node_id)
            scopes[node.node_id] = (node.config, entry_steps(ordered, roots))
    return scopes


def _route_execution_basis(config: RouteNode) -> RouteNode:
    rules = (
        tuple(sorted(config.rules, key=lambda rule: rule.port_id))
        if config.match_mode == "independent"
        else config.rules
    )
    return replace(config, rules=rules, show_other=True, show_incomputable=False)


def _node_execution_config(config: NodeConfig) -> NodeConfig:
    return _route_execution_basis(config) if isinstance(config, RouteNode) else config


def _input_execution_basis(inputs: tuple[InputBinding, ...]) -> tuple[tuple[str, str, str], ...]:
    return tuple(sorted((inp.target_port_id, inp.source_node_id, inp.source_port_id) for inp in inputs))


def _execution_basis(steps: tuple[Step, ...]) -> tuple:
    return tuple(
        (
            s.node.node_id,
            s.node.enabled,
            _node_execution_config(s.node.config),
            _input_execution_basis(s.inputs),
        )
        for s in steps
    )


def revision_impact(w: Workflow, previous: Graph, graph: Graph, ordered: tuple[Step, ...]) -> tuple[EntryImpact, ...]:
    """
    比较保存前后每个入口的设置与所覆盖的计算路径，删除入口以原名称定位。
    """
    before = entry_scopes(previous, analyze(previous))
    after = entry_scopes(graph, ordered)
    changes = []
    for eid, (config, steps) in after.items():
        if eid in before:
            old, old_steps = before[eid]
            if old == config and _execution_basis(old_steps) == _execution_basis(steps):
                continue
        changes.append(EntryImpact(w.workflow_id, w.name, eid, config.name, "updated" if eid in before else "created"))
    changes.extend(
        EntryImpact(w.workflow_id, w.name, eid, config.name, "deleted")
        for eid, (config, _) in before.items()
        if eid not in after
    )
    return tuple(changes)
