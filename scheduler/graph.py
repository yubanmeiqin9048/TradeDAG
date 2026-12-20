"""
校验整图并确定拓扑顺序、端口能力、对象类型、可用排序依据及配置引用。
"""

import json
from collections import deque
from collections.abc import Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from math import isfinite
from types import MappingProxyType
from typing import Literal, NoReturn

from pydantic_core import to_jsonable_python

from contracts.common import EntryImpact, Problem, Rejected, market_for
from contracts.formulas import FormulaUse
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    ROUTE_RESERVED_PORT_IDS,
    CompareCondition,
    Comparison,
    Condition,
    ConditionGroup,
    ConditionNode,
    ConstantOperand,
    Edge,
    FieldOperand,
    FormulaCondition,
    FormulaOperand,
    Graph,
    Node,
    NodeConfig,
    NumericOperand,
    PortDescriptor,
    PositionsNode,
    RouteNode,
    RouteRule,
    ScalarOperand,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TradeNode,
    TriggerNode,
    Workflow,
    iter_conditions,
    node_ports,
)
from scheduler.diagnostics import diagnose_graph, diagnose_route_rules
from scheduler.schedules import schedule_error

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
    "invalid",
    "revision_impact",
    "unit_ids",
    "uses",
]

type Context = Literal["candidate", "position"]
type TradeEligibility = Literal["eligible", "restricted", "mixed"]


_EMPTY_CONST_OUTPUTS: Mapping[str, AbstractSet[str]] = MappingProxyType({})
MARKET_FIELDS: frozenset[str] = frozenset(
    {
        "last",
        "open",
        "high",
        "low",
        "previous_close",
        "change_pct",
        "volume_shares",
        "amount",
        "upper_limit",
        "lower_limit",
        "main_net_inflow",
    }
)
POSITION_FIELDS: frozenset[str] = frozenset(
    {"shares", "sellable_shares", "cost_price", "return_pct", "held_days", "holding_high"}
)
SOURCE_FIELDS: frozenset[str] = frozenset({"strategy_hit_count"})
SORT_FIELDS: frozenset[str] = frozenset({"rank", "score"})


def dump(value: object) -> str:
    """
    为公式引用等结构生成确定性 JSON 规范键，用于单轮内去重查找快照与静态校验对齐。

    :param value: 待规范化的合同数据对象。
    :return: 按键排序且不含 NaN 的紧凑 JSON 字符串。
    """
    return json.dumps(
        to_jsonable_python(value), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def _comparison_operands(comparison: Comparison) -> Iterator[NumericOperand]:
    yield comparison.threshold
    if comparison.upper is not None:
        yield comparison.upper


def _operand_is_real(op: NumericOperand, rank_data_backed: bool, constant_uses: AbstractSet[str]) -> bool:
    if isinstance(op, ConstantOperand):
        return False
    if isinstance(op, FormulaOperand):
        return dump(op.use) not in constant_uses
    if isinstance(op, FieldOperand):
        if op.namespace == "sort":
            return rank_data_backed
        return True
    if op.value == "strategy_hit_count":
        return True
    return rank_data_backed


def _comparison_has_real_operand(
    comparison: Comparison, rank_data_backed: bool, constant_uses: AbstractSet[str]
) -> bool:
    return any(_operand_is_real(op, rank_data_backed, constant_uses) for op in _comparison_operands(comparison))


def _condition_lifts(
    cond: Condition,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
    *,
    for_other: bool,
) -> bool:
    if isinstance(cond, CompareCondition):
        return _operand_is_real(cond.left, rank_data_backed, constant_uses) or _comparison_has_real_operand(
            cond.comparison, rank_data_backed, constant_uses
        )
    use_key = dump(cond.use)
    all_constant = use_key in constant_uses
    if not cond.use.outputs:
        return not all_constant
    const_outs = constant_outputs.get(use_key, ())
    flags = tuple(
        (not all_constant and name not in const_outs)
        or _comparison_has_real_operand(cond.comparisons[name], rank_data_backed, constant_uses)
        for name in cond.use.outputs
        if name in cond.comparisons
    )
    if not flags:
        return not all_constant
    if for_other:
        return all(flags) if cond.combine == "all" else any(flags)
    return any(flags) if cond.combine == "all" else all(flags)


def _node_lifts_match(
    node: ConditionNode,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
) -> bool:
    if isinstance(node, ConditionGroup):
        flags = tuple(_node_lifts_match(item, rank_data_backed, constant_uses, constant_outputs) for item in node.items)
        return any(flags) if node.combine == "all" else all(flags)
    return _condition_lifts(node, rank_data_backed, constant_uses, constant_outputs, for_other=False)


def _node_lifts_other(
    node: ConditionNode,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
) -> bool:
    if isinstance(node, ConditionGroup):
        flags = tuple(_node_lifts_other(item, rank_data_backed, constant_uses, constant_outputs) for item in node.items)
        return all(flags) if node.combine == "all" else any(flags)
    return _condition_lifts(node, rank_data_backed, constant_uses, constant_outputs, for_other=True)


def _rule_lifts_match(
    rule: RouteRule,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
) -> bool:
    return _node_lifts_match(rule.condition, rank_data_backed, constant_uses, constant_outputs)


def _rule_lifts_other(
    rule: RouteRule,
    rank_data_backed: bool,
    constant_uses: AbstractSet[str],
    constant_outputs: Mapping[str, AbstractSet[str]],
) -> bool:
    return _node_lifts_other(rule.condition, rank_data_backed, constant_uses, constant_outputs)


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
    if isinstance(cond, FormulaCondition):
        yield cond.use
        for name in cond.use.outputs:
            comparison = cond.comparisons.get(name)
            if comparison is not None:
                for op in _comparison_operands(comparison):
                    if isinstance(op, FormulaOperand):
                        yield op.use
        return
    if isinstance(cond.left, FormulaOperand):
        yield cond.left.use
    for op in _comparison_operands(cond.comparison):
        if isinstance(op, FormulaOperand):
            yield op.use


def uses(config: NodeConfig) -> tuple[FormulaUse, ...]:
    """
    返回全部配置引用（含零权重及比较两侧、区间上限引用的公式），供保存校验与轮次快照使用。
    """
    if isinstance(config, RouteNode):
        return tuple(
            use
            for rule in config.rules
            for cond in iter_conditions(rule.condition)
            for use in _iter_condition_uses(cond)
        )
    if isinstance(config, SortNode):
        return tuple(t.use for t in config.terms)
    return ()


def _iter_condition_operands(cond: Condition) -> Iterator[NumericOperand]:
    if isinstance(cond, CompareCondition):
        yield cond.left
        yield from _comparison_operands(cond.comparison)
        return
    for comparison in cond.comparisons.values():
        yield from _comparison_operands(comparison)


def unit_ids(config: NodeConfig) -> tuple[str, ...]:
    """
    返回持仓、固定单元交易或筛选节点显式选择及固定引用的交易单元。
    """
    if isinstance(config, PositionsNode):
        return config.unit_ids
    if isinstance(config, TradeNode) and config.unit_scope == "fixed":
        return config.unit_ids
    if isinstance(config, RouteNode):
        found: list[str] = list(config.unit_ids)
        for rule in config.rules:
            for cond in iter_conditions(rule.condition):
                found.extend(
                    op.unit_id
                    for op in _iter_condition_operands(cond)
                    if isinstance(op, FieldOperand) and op.unit_scope == "fixed" and op.unit_id
                )
        return tuple(dict.fromkeys(found))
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
        or not isinstance(comparison.threshold, ConstantOperand)
        or isinstance(comparison.threshold.value, bool)
        or not isfinite(comparison.threshold.value)
        or comparison.threshold.value not in (0, 1)
    ):
        invalid("信号输出仅支持判断是或否", "comparisons", node_id, port=port_id)


def _validate_operand(
    op: NumericOperand,
    node_id: str,
    port_id: str,
    *,
    ranked: bool,
    scored: bool,
    has_strategy_hit_count: bool = False,
    has_unit_scope: bool = False,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    allow_signal: bool = True,
) -> None:
    if isinstance(op, ConstantOperand):
        if not isfinite(op.value):
            invalid("常量数值无效", "comparisons", node_id, port=port_id)
        return
    if isinstance(op, FieldOperand):
        if op.namespace == "market":
            if op.field not in MARKET_FIELDS:
                invalid(f"不支持的行情字段 {op.field}", "comparisons", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("行情字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            return
        if op.namespace == "position":
            if op.field not in POSITION_FIELDS:
                invalid(f"不支持的持仓字段 {op.field}", "comparisons", node_id, port=port_id)
            if op.unit_scope == "fixed":
                if not op.unit_id or not op.unit_id.strip():
                    invalid("固定引用单元时必须指定交易单元", "comparisons", node_id, port=port_id)
                return
            if op.unit_id is not None:
                invalid("当前单元口径不能同时指定固定单元", "comparisons", node_id, port=port_id)
            if not has_unit_scope:
                invalid(
                    "当前输入缺少明确交易单元归属，请先接入持仓或在筛选中指定交易单元",
                    "comparisons",
                    node_id,
                    port=port_id,
                )
            return
        if op.namespace == "source":
            if op.field not in SOURCE_FIELDS:
                invalid(f"不支持的来源字段 {op.field}", "comparisons", node_id, port=port_id)
            if op.unit_scope != "current" or op.unit_id is not None:
                invalid("来源字段不支持指定固定单元", "comparisons", node_id, port=port_id)
            if not has_strategy_hit_count:
                invalid("当前输入缺少来源策略命中数字段，须先接入选股来源", "comparisons", node_id, port=port_id)
            return
        if op.field not in SORT_FIELDS:
            invalid(f"不支持的排序字段 {op.field}", "comparisons", node_id, port=port_id)
        if op.unit_scope != "current" or op.unit_id is not None:
            invalid("排序字段不支持指定固定单元", "comparisons", node_id, port=port_id)
        if (op.field == "score" and not scored) or (op.field == "rank" and not ranked):
            invalid("须有本路径可用的排序依据", "comparisons", node_id, port=port_id)
        return
    if isinstance(op, ScalarOperand):
        if op.value == "strategy_hit_count":
            if not has_strategy_hit_count:
                invalid("当前输入缺少来源策略命中数字段，须先接入选股来源", "value", node_id, port=port_id)
            return
        if (op.value == "score" and not scored) or (op.value == "rank" and not ranked):
            invalid("须有本路径可用的排序依据", "value", node_id, port=port_id)
        return
    if not op.use.formula_id.strip():
        invalid("公式操作数须选择公式", "comparisons", node_id, port=port_id)
    if not op.output.strip() or op.use.outputs != (op.output,):
        invalid("公式操作数须选择单个命名输出且与引用一致", "comparisons", node_id, port=port_id)
    if not allow_signal and _is_signal_output(op.use.formula_id, op.output, signal_outputs):
        invalid("信号输出不能作为数值比较的右操作数或区间端点", "comparisons", node_id, port=port_id)


def _validate_comparison(
    comparison: Comparison,
    node_id: str,
    port_id: str,
    *,
    ranked: bool,
    scored: bool,
    has_strategy_hit_count: bool = False,
    has_unit_scope: bool = False,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
) -> None:
    _validate_operand(
        comparison.threshold,
        node_id,
        port_id,
        ranked=ranked,
        scored=scored,
        has_strategy_hit_count=has_strategy_hit_count,
        has_unit_scope=has_unit_scope,
        signal_outputs=signal_outputs,
        allow_signal=False,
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
            has_strategy_hit_count=has_strategy_hit_count,
            has_unit_scope=has_unit_scope,
            signal_outputs=signal_outputs,
            allow_signal=False,
        )
        if (
            isinstance(comparison.threshold, ConstantOperand)
            and isinstance(comparison.upper, ConstantOperand)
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
    has_strategy_hit_count: bool = False,
    has_unit_scope: bool = False,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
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
                has_strategy_hit_count=has_strategy_hit_count,
                has_unit_scope=has_unit_scope,
                signal_outputs=signal_outputs,
            )
            continue
        if isinstance(cond, FormulaCondition):
            if len(set(cond.use.outputs)) != len(cond.use.outputs):
                invalid("所选输出不能重复", "outputs", node_id, port=port_id)
            if set(cond.comparisons) != set(cond.use.outputs):
                invalid("每个选定输出必须且只能配置一条比较规则", "comparisons", node_id, port=port_id)
            if not cond.use.outputs and cond.combine != "all":
                invalid("仅筛选公式无需组合输出", "combine", node_id, port=port_id)
            for out_name, comparison in cond.comparisons.items():
                if _is_signal_output(cond.use.formula_id, out_name, signal_outputs):
                    _validate_signal_comparison(comparison, node_id, port_id)
                else:
                    _validate_comparison(
                        comparison,
                        node_id,
                        port_id,
                        ranked=ranked,
                        scored=scored,
                        has_strategy_hit_count=has_strategy_hit_count,
                        has_unit_scope=has_unit_scope,
                        signal_outputs=signal_outputs,
                    )
        elif isinstance(cond, CompareCondition):
            _validate_operand(
                cond.left,
                node_id,
                port_id,
                ranked=ranked,
                scored=scored,
                has_strategy_hit_count=has_strategy_hit_count,
                has_unit_scope=has_unit_scope,
                signal_outputs=signal_outputs,
                allow_signal=True,
            )
            if isinstance(cond.left, FormulaOperand) and _is_signal_output(
                cond.left.use.formula_id, cond.left.output, signal_outputs
            ):
                _validate_signal_comparison(cond.comparison, node_id, port_id)
            else:
                _validate_comparison(
                    cond.comparison,
                    node_id,
                    port_id,
                    ranked=ranked,
                    scored=scored,
                    has_strategy_hit_count=has_strategy_hit_count,
                    has_unit_scope=has_unit_scope,
                    signal_outputs=signal_outputs,
                )


def _ports_by_id(node: Node) -> dict[str, PortDescriptor]:
    if isinstance(node.config, RouteNode):
        for rule in node.config.rules:
            if not rule.port_id.strip() or rule.port_id in ROUTE_RESERVED_PORT_IDS:
                invalid("规则端口身份为空或与保留端口冲突", "ports", node.node_id, port=rule.port_id)
    declared: dict[str, PortDescriptor] = {}
    for port in node_ports(node.config):
        if not port.port_id.strip() or port.port_id in declared:
            invalid("节点声明了空或重复端口身份", "ports", node.node_id, port=port.port_id)
        declared[port.port_id] = port
    return declared


def analyze(
    graph: Graph,
    *,
    constant_uses: AbstractSet[str] = frozenset(),
    constant_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_CONST_OUTPUTS,
) -> tuple[Step, ...]:
    """
    按拓扑次序返回可独立执行的节点；校验端口身份、方向、类型、容量、交易资格限制、无环与入口覆盖，
    无效图抛出带位置的拒绝。

    :param graph: 待校验的工作流图。
    :param constant_uses: 已知仅依赖常量或参数的公式引用规范键集合，用于阻止纯常量条件解除不可计算交易限制。
    :param constant_outputs: 公式引用规范键到纯常量命名输出集合的映射，用于多输出条件按输出粒度校验交易资格解除。
    :param signal_outputs: 公式标识到信号类命名输出集合的映射，用于约束信号输出仅允许按是/否判断且不得作数值右操作数。
    :return: 按拓扑次序排列的已验证数据节点步骤元组。
    """
    nodes: dict[str, Node] = {}
    ports: dict[str, dict[str, PortDescriptor]] = {}
    for n in graph.nodes:
        if not n.node_id.strip() or n.node_id in nodes:
            invalid("节点标识为空或重复", "node_id", n.node_id)
        if not isfinite(n.x) or not isfinite(n.y):
            invalid("画布坐标必须是有限数值", "x" if not isfinite(n.x) else "y", n.node_id)
        nodes[n.node_id] = n
        ports[n.node_id] = _ports_by_id(n)

    incoming_by_port: dict[tuple[str, str], list[Edge]] = {}
    outgoing_by_port: dict[tuple[str, str], list[Edge]] = {}
    data_inputs: dict[str, list[InputBinding]] = {k: [] for k in nodes}
    parents: dict[str, list[str]] = {k: [] for k in nodes}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    seen_edge_ids: set[str] = set()
    seen_port_pairs: set[tuple[str, str, str, str]] = set()

    for e in graph.edges:
        a, sp, b, tp = e.source_node_id, e.source_port_id, e.target_node_id, e.target_port_id
        if not e.edge_id.strip() or e.edge_id in seen_edge_ids or a not in nodes or b not in nodes:
            invalid("连线标识为空、重复或节点不存在", "edges", edge=e.edge_id)
        seen_edge_ids.add(e.edge_id)

        source_port = ports[a].get(sp)
        if source_port is None:
            invalid("起点输出端口不存在", "source_port_id", a, e.edge_id, sp)
        if source_port.direction != "out":
            invalid("连线起点必须是输出端口", "source_port_id", a, e.edge_id, sp)

        target_port = ports[b].get(tp)
        if target_port is None:
            invalid("终点输入端口不存在", "target_port_id", b, e.edge_id, tp)
        if target_port.direction != "in":
            invalid("连线终点必须是输入端口", "target_port_id", b, e.edge_id, tp)

        if source_port.edge_kind != e.kind or target_port.edge_kind != e.kind:
            invalid("连线类型与端口不匹配", "edges", b, e.edge_id, tp)

        pair = (a, sp, b, tp)
        if pair in seen_port_pairs:
            invalid("同一对端口不能重复连线", "edges", edge=e.edge_id)
        seen_port_pairs.add(pair)

        if e.kind == "data" and not (set(source_port.data_types) & set(target_port.data_types)):
            invalid("端口数据类型不匹配", "edges", b, e.edge_id, tp)

        outgoing_by_port.setdefault((a, sp), []).append(e)
        incoming_by_port.setdefault((b, tp), []).append(e)

        if e.kind == "data":
            data_inputs[b].append(InputBinding(e.edge_id, a, sp, tp))
            if a not in parents[b]:
                parents[b].append(a)
                children[a].append(b)

    degree = {k: len(v) for k, v in parents.items()}
    queue = deque(k for k in nodes if not degree[k])
    steps: dict[str, Step] = {}
    while queue:
        k = queue.popleft()
        n = nodes[k]
        c = n.config
        declared = ports[k]
        ins = data_inputs[k]

        for port in declared.values():
            connected = (
                incoming_by_port.get((k, port.port_id), [])
                if port.direction == "in"
                else outgoing_by_port.get((k, port.port_id), [])
            )
            if len(connected) < port.min_edges:
                invalid(f"端口「{port.label}」至少需要 {port.min_edges} 条连线", "edges", k, port=port.port_id)
            if port.max_edges is not None and len(connected) > port.max_edges:
                invalid(f"端口「{port.label}」最多允许 {port.max_edges} 条连线", "edges", k, port=port.port_id)

        has_holdings = False
        holding_unit_ids: frozenset[str] = frozenset()
        source_strategies: frozenset[str] = frozenset()
        has_strategy_hit_count = False
        ranked = scored = False
        trade_eligibility: TradeEligibility = "eligible"
        rank_data_backed = False
        port_eligibilities: dict[str, TradeEligibility] = {}
        if isinstance(c, TriggerNode):
            if not c.name.strip():
                invalid("须填写入口名称", "name", k)
            if error := schedule_error(c.schedule):
                invalid(error, "schedule", k)
            if not n.enabled:
                invalid("请通过暂停控制停用入口", "enabled", k)
        elif isinstance(c, SourceNode):
            if not c.plugin_id.strip() or not c.strategy_id.strip():
                invalid("须选择来源策略", "source", k)
            source_strategies = frozenset({f"{c.plugin_id}/{c.strategy_id}"})
            has_strategy_hit_count = True
        elif isinstance(c, PositionsNode):
            if not c.unit_ids or len(c.unit_ids) != len(set(c.unit_ids)) or any(not u.strip() for u in c.unit_ids):
                invalid("须明确选择不同的交易单元", "unit_ids", k)
            has_holdings = True
            holding_unit_ids = frozenset(c.unit_ids)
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
            in_states = [steps[inp.source_node_id].output_port(inp.source_port_id) for inp in ins]
            in_elig = [st.trade_eligibility for st in in_states]
            if c.operation == "union":
                has_holdings = any(st.has_holdings for st in in_states)
                holding_unit_ids = frozenset().union(*(st.holding_unit_ids for st in in_states))
                source_strategies = frozenset().union(*(st.source_strategies for st in in_states))
                has_strategy_hit_count = bool(source_strategies)
                if all(e == "eligible" for e in in_elig):
                    trade_eligibility = "eligible"
                elif all(e == "restricted" for e in in_elig):
                    trade_eligibility = "restricted"
                else:
                    trade_eligibility = "mixed"
            elif c.operation == "intersection":
                has_holdings = any(st.has_holdings for st in in_states)
                holding_unit_ids = frozenset().union(*(st.holding_unit_ids for st in in_states))
                source_strategies = frozenset().union(*(st.source_strategies for st in in_states))
                has_strategy_hit_count = bool(source_strategies)
                if any(e == "restricted" for e in in_elig):
                    trade_eligibility = "restricted"
                elif any(e == "mixed" for e in in_elig):
                    trade_eligibility = "mixed"
                else:
                    trade_eligibility = "eligible"
            else:
                minuend_binding = next(inp for inp in ins if inp.target_port_id == "minuend")
                minuend_state = steps[minuend_binding.source_node_id].output_port(minuend_binding.source_port_id)
                has_holdings = minuend_state.has_holdings
                holding_unit_ids = minuend_state.holding_unit_ids
                source_strategies = minuend_state.source_strategies
                has_strategy_hit_count = minuend_state.has_strategy_hit_count
                trade_eligibility = minuend_state.trade_eligibility
        else:
            prev_binding = ins[0]
            prev_port = steps[prev_binding.source_node_id].output_port(prev_binding.source_port_id)
            has_holdings = prev_port.has_holdings
            holding_unit_ids = prev_port.holding_unit_ids
            source_strategies = prev_port.source_strategies
            has_strategy_hit_count = prev_port.has_strategy_hit_count
            ranked, scored = prev_port.ranked, prev_port.scored
            trade_eligibility = prev_port.trade_eligibility
            rank_data_backed = prev_port.rank_data_backed
            target_port = declared[prev_binding.target_port_id]
            if isinstance(c, RouteNode):
                if c.unit_ids and (len(c.unit_ids) != len(set(c.unit_ids)) or any(not u.strip() for u in c.unit_ids)):
                    invalid("筛选指定的交易单元不能重复或为空", "unit_ids", k)
                if c.unit_ids:
                    holding_unit_ids = frozenset(c.unit_ids)
                route_has_unit_scope = has_holdings or bool(holding_unit_ids)
                if not c.show_incomputable and outgoing_by_port.get((k, ROUTE_INCOMPUTABLE_PORT_ID)):
                    invalid("已连接的「不可计算」出口不可隐藏", "show_incomputable", k, port=ROUTE_INCOMPUTABLE_PORT_ID)
                if not c.rules:
                    invalid("条件分流至少需要一条普通规则", "rules", k)
                if not c.show_other and outgoing_by_port.get((k, ROUTE_OTHER_PORT_ID)):
                    invalid("已连接的「其他」出口不可隐藏", "show_other", k, port=ROUTE_OTHER_PORT_ID)
                seen_names: set[str] = {"其他", "不可计算"}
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
                        has_strategy_hit_count=has_strategy_hit_count,
                        has_unit_scope=route_has_unit_scope,
                        signal_outputs=signal_outputs,
                    )
                    lifts_match = _rule_lifts_match(rule, rank_data_backed, constant_uses, constant_outputs)
                    port_eligibilities[rule.port_id] = (
                        "eligible" if (trade_eligibility == "eligible" or lifts_match) else trade_eligibility
                    )
                lifts_other = any(
                    _rule_lifts_other(r, rank_data_backed, constant_uses, constant_outputs) for r in c.rules
                )
                port_eligibilities[ROUTE_OTHER_PORT_ID] = (
                    "eligible" if (trade_eligibility == "eligible" or lifts_other) else trade_eligibility
                )
                port_eligibilities[ROUTE_INCOMPUTABLE_PORT_ID] = "restricted"
            elif isinstance(c, SortNode):
                if (
                    not c.terms
                    or (c.method == "single" and len(c.terms) != 1)
                    or any(len(t.use.outputs) != 1 or not isfinite(t.weight) or t.weight < 0 for t in c.terms)
                    or not any(t.weight > 0 for t in c.terms)
                ):
                    invalid("排序项、方向或权重无效", "terms", k)
                ranked = True
                scored = c.method != "lexicographic"
                rank_data_backed = any(t.weight > 0 and dump(t.use) not in constant_uses for t in c.terms)
            elif isinstance(c, TakeNode):
                # 0 表示成功的空集；负数会让切片静默丢弃末尾成员，必须拒绝。
                if c.count < 0:
                    invalid("截取数量不能为负", "count", k)
            elif isinstance(c, TradeNode):
                if trade_eligibility == "restricted":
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
                            prev_binding.edge_id,
                            target_port.port_id,
                        )
                    if c.unit_ids:
                        invalid("沿用输入归属时不能同时指定交易单元列表", "unit_ids", k)
                elif (
                    not c.unit_ids or len(c.unit_ids) != len(set(c.unit_ids)) or any(not u.strip() for u in c.unit_ids)
                ):
                    invalid("须明确选择不同的交易单元", "unit_ids", k)
                s = c.sizing
                if c.action == "buy":
                    if s.mode != "fixed_shares" or s.shares is None or isinstance(s.shares, bool) or s.shares <= 0:
                        invalid("买入数量须为正整数股数", "sizing", k)
                elif c.action == "sell":
                    if s.mode == "all":
                        if s.shares is not None:
                            invalid("全部卖出不能同时填写固定股数", "sizing", k)
                    elif s.mode != "fixed_shares" or s.shares is None or isinstance(s.shares, bool) or s.shares <= 0:
                        invalid("卖出数量须为全部卖出或正整数股数", "sizing", k)
                elif s.mode != "target_shares" or s.shares is None or isinstance(s.shares, bool) or s.shares < 0:
                    invalid("调仓目标股数须为非负整数", "sizing", k)
                p = c.rule.pricing
                if p.mode in ("bid", "ask"):
                    if (
                        p.rank not in (1, 2, 3, 4, 5)
                        or p.price is not None
                        or p.offset_pct
                        or c.rule.pre_submit
                        or c.rule.opening_auction
                        or c.rule.closing_auction
                    ):
                        invalid("盘口定价仅限连续竞价有效档位", "pricing", k)
                elif p.mode == "fixed":
                    if p.rank is not None or p.price is None or not p.price.is_finite() or p.price <= 0 or p.offset_pct:
                        invalid("固定价格须为正且无档位或偏移", "pricing", k)
                elif p.rank is not None or p.price is not None or not p.offset_pct.is_finite() or p.offset_pct <= -100:
                    invalid("参考量偏移无效", "pricing", k)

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
            )
            for port in declared.values()
            if port.direction == "out"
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
        )
        for child in children[k]:
            degree[child] -= 1
            if not degree[child]:
                queue.append(child)

    if len(steps) != len(nodes):
        invalid("图中不能有循环", "edges", next(k for k in nodes if k not in steps))
    ordered = tuple(s for s in steps.values() if not isinstance(s.node.config, TriggerNode))
    for entry_id, (_, scope) in entry_scopes(graph, ordered).items():
        covered_ids = {step.node.node_id for step in scope}
        for step in scope:
            for inp in step.inputs:
                if inp.source_node_id not in covered_ids:
                    raise Rejected(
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
    return ordered


def entry_steps(ordered: tuple[Step, ...], roots: set[str]) -> tuple[Step, ...]:
    """
    从启动连线目标沿数据依赖取得入口覆盖的拓扑序列。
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
    return {
        node.node_id: (node.config, entry_steps(ordered, starts[node.node_id]))
        for node in graph.nodes
        if isinstance(node.config, TriggerNode)
    }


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
