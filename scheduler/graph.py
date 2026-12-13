"""
校验整图并确定拓扑顺序、端口能力、对象类型、可用排序依据及配置引用。
"""

import json
from collections import deque
from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from math import inf, isfinite
from typing import Literal, NoReturn

from pydantic_core import to_jsonable_python

from contracts.common import EntryImpact, Problem, Rejected
from contracts.formulas import FormulaUse
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    ROUTE_RESERVED_PORT_IDS,
    BuyNode,
    CompareCondition,
    Comparison,
    Condition,
    ConditionGroup,
    ConditionNode,
    ConstantOperand,
    Edge,
    FormulaCondition,
    FormulaOperand,
    Graph,
    GraphWarning,
    Node,
    NodeConfig,
    NumericOperand,
    PortDescriptor,
    PositionsNode,
    RouteNode,
    RouteRule,
    ScalarOperand,
    SellNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TriggerNode,
    Workflow,
    iter_conditions,
    node_ports,
)
from scheduler.schedules import schedule_error

type Context = Literal["candidate", "position"]
type TradeEligibility = Literal["eligible", "restricted", "mixed"]


def _use_key(use: FormulaUse) -> str:
    return json.dumps(
        to_jsonable_python(use), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def _comparison_operands(comparison: Comparison) -> Iterator[NumericOperand]:
    yield comparison.threshold
    if comparison.upper is not None:
        yield comparison.upper


def _operand_is_real(op: NumericOperand, rank_data_backed: bool, constant_uses: AbstractSet[str]) -> bool:
    if isinstance(op, ConstantOperand):
        return False
    if isinstance(op, FormulaOperand):
        return _use_key(op.use) not in constant_uses
    return rank_data_backed


def _comparison_has_real_operand(
    comparison: Comparison, rank_data_backed: bool, constant_uses: AbstractSet[str]
) -> bool:
    return any(_operand_is_real(op, rank_data_backed, constant_uses) for op in _comparison_operands(comparison))


def _condition_lifts(
    cond: Condition, rank_data_backed: bool, constant_uses: AbstractSet[str], *, for_other: bool
) -> bool:
    if isinstance(cond, CompareCondition):
        return _operand_is_real(cond.left, rank_data_backed, constant_uses) or _comparison_has_real_operand(
            cond.comparison, rank_data_backed, constant_uses
        )
    left_real = _use_key(cond.use) not in constant_uses
    if not cond.use.outputs:
        return left_real
    flags = tuple(
        left_real or _comparison_has_real_operand(cond.comparisons[name], rank_data_backed, constant_uses)
        for name in cond.use.outputs
        if name in cond.comparisons
    )
    if not flags:
        return left_real
    if for_other:
        return all(flags) if cond.combine == "all" else any(flags)
    return any(flags) if cond.combine == "all" else all(flags)


def _node_lifts_match(node: ConditionNode, rank_data_backed: bool, constant_uses: AbstractSet[str]) -> bool:
    if isinstance(node, ConditionGroup):
        flags = tuple(_node_lifts_match(item, rank_data_backed, constant_uses) for item in node.items)
        return any(flags) if node.combine == "all" else all(flags)
    return _condition_lifts(node, rank_data_backed, constant_uses, for_other=False)


def _node_lifts_other(node: ConditionNode, rank_data_backed: bool, constant_uses: AbstractSet[str]) -> bool:
    if isinstance(node, ConditionGroup):
        flags = tuple(_node_lifts_other(item, rank_data_backed, constant_uses) for item in node.items)
        return all(flags) if node.combine == "all" else any(flags)
    return _condition_lifts(node, rank_data_backed, constant_uses, for_other=True)


def _rule_lifts_match(rule: RouteRule, rank_data_backed: bool, constant_uses: AbstractSet[str]) -> bool:
    return _node_lifts_match(rule.condition, rank_data_backed, constant_uses)


def _rule_lifts_other(rule: RouteRule, rank_data_backed: bool, constant_uses: AbstractSet[str]) -> bool:
    return _node_lifts_other(rule.condition, rank_data_backed, constant_uses)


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
    端口在整图静态推导后携带的集合类型、排序能力与交易资格状态，供下游校验与多出口节点复用。
    """

    port: PortDescriptor
    context: Context | None
    ranked: bool
    scored: bool
    trade_eligibility: TradeEligibility = "eligible"
    rank_data_backed: bool = False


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


def unit_ids(config: NodeConfig) -> tuple[str, ...]:
    """
    返回持仓或买入节点显式选择的单元。
    """
    if isinstance(config, PositionsNode):
        return config.unit_ids
    return (config.unit_id,) if isinstance(config, BuyNode) else ()


def _validate_operand(op: NumericOperand, node_id: str, port_id: str, *, ranked: bool, scored: bool) -> None:
    if isinstance(op, ConstantOperand):
        if not isfinite(op.value):
            invalid("常量数值无效", "comparisons", node_id, port=port_id)
        return
    if isinstance(op, ScalarOperand):
        if (op.value == "score" and not scored) or (op.value == "rank" and not ranked):
            invalid("须有本路径可用的排序依据", "value", node_id, port=port_id)
        return
    if not op.use.formula_id.strip():
        invalid("公式操作数须选择公式", "comparisons", node_id, port=port_id)
    if not op.output.strip() or op.use.outputs != (op.output,):
        invalid("公式操作数须选择单个命名输出且与引用一致", "comparisons", node_id, port=port_id)


def _validate_comparison(comparison: Comparison, node_id: str, port_id: str, *, ranked: bool, scored: bool) -> None:
    _validate_operand(comparison.threshold, node_id, port_id, ranked=ranked, scored=scored)
    if comparison.operator == "between":
        if comparison.upper is None:
            invalid("闭区间须配置上限操作数", "comparisons", node_id, port=port_id)
        _validate_operand(comparison.upper, node_id, port_id, ranked=ranked, scored=scored)
        if (
            isinstance(comparison.threshold, ConstantOperand)
            and isinstance(comparison.upper, ConstantOperand)
            and comparison.upper.value < comparison.threshold.value
        ):
            invalid("闭区间上限不能小于下限", "comparisons", node_id, port=port_id)
    elif comparison.upper is not None:
        invalid("仅闭区间运算符支持上限", "comparisons", node_id, port=port_id)


def _validate_condition_group(group: ConditionGroup, node_id: str, port_id: str, *, ranked: bool, scored: bool) -> None:
    if not group.items:
        invalid("条件组至少需要一个条件或子条件组", "conditions", node_id, port=port_id)
    for cond in group.items:
        if isinstance(cond, ConditionGroup):
            _validate_condition_group(cond, node_id, port_id, ranked=ranked, scored=scored)
            continue
        if isinstance(cond, FormulaCondition):
            if len(set(cond.use.outputs)) != len(cond.use.outputs):
                invalid("所选输出不能重复", "outputs", node_id, port=port_id)
            if set(cond.comparisons) != set(cond.use.outputs):
                invalid("每个选定输出必须且只能配置一条比较规则", "comparisons", node_id, port=port_id)
            if not cond.use.outputs and cond.combine != "all":
                invalid("仅筛选公式无需组合输出", "combine", node_id, port=port_id)
            for comparison in cond.comparisons.values():
                _validate_comparison(comparison, node_id, port_id, ranked=ranked, scored=scored)
        else:
            _validate_operand(cond.left, node_id, port_id, ranked=ranked, scored=scored)
            _validate_comparison(cond.comparison, node_id, port_id, ranked=ranked, scored=scored)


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


def analyze(graph: Graph, *, constant_uses: AbstractSet[str] = frozenset()) -> tuple[Step, ...]:
    """
    按拓扑次序返回可独立执行的节点；校验端口身份、方向、类型、容量、交易资格限制、无环与入口覆盖，
    无效图抛出带位置的拒绝。

    :param graph: 待校验的工作流图。
    :param constant_uses: 已知仅依赖常量或参数的公式引用规范键集合，用于阻止纯常量条件解除不可计算交易限制。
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

        context: Context = "candidate"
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
        elif isinstance(c, PositionsNode):
            context = "position"
            if not c.unit_ids or len(c.unit_ids) != len(set(c.unit_ids)) or any(not u.strip() for u in c.unit_ids):
                invalid("须明确选择不同的交易单元", "unit_ids", k)
        elif isinstance(c, SetNode):
            in_states = [steps[inp.source_node_id].output_port(inp.source_port_id) for inp in ins]
            contexts = {st.context for st in in_states}
            if len(contexts) != 1 or None in contexts:
                invalid("集合运算须有多个同类型输入", "edges", k)
            first_context = in_states[0].context
            assert first_context is not None
            context = first_context
            in_elig = [st.trade_eligibility for st in in_states]
            if c.operation == "union":
                if all(e == "eligible" for e in in_elig):
                    trade_eligibility = "eligible"
                elif all(e == "restricted" for e in in_elig):
                    trade_eligibility = "restricted"
                else:
                    trade_eligibility = "mixed"
            elif c.operation == "intersection":
                if any(e == "restricted" for e in in_elig):
                    trade_eligibility = "restricted"
                elif any(e == "mixed" for e in in_elig):
                    trade_eligibility = "mixed"
                else:
                    trade_eligibility = "eligible"
            else:
                minuend_binding = next(inp for inp in ins if inp.target_port_id == "minuend")
                trade_eligibility = (
                    steps[minuend_binding.source_node_id].output_port(minuend_binding.source_port_id).trade_eligibility
                )
        else:
            prev_binding = ins[0]
            prev_port = steps[prev_binding.source_node_id].output_port(prev_binding.source_port_id)
            assert prev_port.context is not None
            context, ranked, scored = prev_port.context, prev_port.ranked, prev_port.scored
            trade_eligibility = prev_port.trade_eligibility
            rank_data_backed = prev_port.rank_data_backed
            target_port = declared[prev_binding.target_port_id]
            if context not in target_port.data_types:
                invalid(
                    "买入须选单元并输入候选，卖出须输入持仓",
                    "edges",
                    k,
                    prev_binding.edge_id,
                    target_port.port_id,
                )
            if isinstance(c, RouteNode):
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
                    _validate_condition_group(rule.condition, k, rule.port_id, ranked=ranked, scored=scored)
                    lifts_match = _rule_lifts_match(rule, rank_data_backed, constant_uses)
                    port_eligibilities[rule.port_id] = (
                        "eligible" if (trade_eligibility == "eligible" or lifts_match) else trade_eligibility
                    )
                lifts_other = any(_rule_lifts_other(r, rank_data_backed, constant_uses) for r in c.rules)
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
                rank_data_backed = any(t.weight > 0 and _use_key(t.use) not in constant_uses for t in c.terms)
            elif isinstance(c, TakeNode):
                # 0 表示成功的空集；负数会让切片静默丢弃末尾成员，必须拒绝。
                if c.count < 0:
                    invalid("截取数量不能为负", "count", k)
            elif isinstance(c, (BuyNode, SellNode)):
                if trade_eligibility == "restricted":
                    invalid(
                        "不可计算出口成员未经有效替代判断，不能直接连接交易节点",
                        "edges",
                        k,
                        prev_binding.edge_id,
                        target_port.port_id,
                    )
                if isinstance(c, BuyNode) and not c.unit_id.strip():
                    invalid("买入须选单元并输入候选，卖出须输入持仓", "unit_id", k)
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
            )
            for port in declared.values()
            if port.direction == "out"
        )
        steps[k] = Step(n, tuple(parents[k]), context, ranked, scored, tuple(ins), output_ports)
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


def _execution_basis(steps: tuple[Step, ...]) -> tuple:
    # 画布坐标、连线标识、未连接特殊出口显隐和同端口连线次序不参与计算；端口角色与来源端口变化会影响执行。
    return tuple(
        (
            s.node.node_id,
            s.node.enabled,
            replace(s.node.config, show_other=True, show_incomputable=False)
            if isinstance(s.node.config, RouteNode)
            else s.node.config,
            tuple(sorted((inp.target_port_id, inp.source_node_id, inp.source_port_id) for inp in s.inputs)),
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


_FLIP_OPERATOR: dict[str, str] = {
    "eq": "eq",
    "ne": "ne",
    "gt": "lt",
    "ge": "le",
    "lt": "gt",
    "le": "ge",
}


@dataclass(frozen=True)
class _Interval:
    lo: float
    lo_inc: bool
    hi: float
    hi_inc: bool


@dataclass(frozen=True)
class _IntervalAtom:
    operand_key: str
    intervals: tuple[_Interval, ...]


@dataclass(frozen=True)
class _OpaqueAtom:
    canonical_key: str


@dataclass(frozen=True)
class _GroupNode:
    combine: Literal["all", "any"]
    items: tuple["_NormNode", ...]


type _NormNode = _IntervalAtom | _OpaqueAtom | _GroupNode


def _norm_float(value: float) -> float:
    v = float(value)
    return 0.0 if v == 0.0 else v


def _interval_non_empty(iv: _Interval) -> bool:
    return iv.lo < iv.hi or (iv.lo == iv.hi and iv.lo_inc and iv.hi_inc)


def _normalize_intervals(items: list[_Interval] | tuple[_Interval, ...]) -> tuple[_Interval, ...]:
    valid = [iv for iv in items if _interval_non_empty(iv)]
    if not valid:
        return ()
    valid.sort(key=lambda iv: (iv.lo, not iv.lo_inc, iv.hi, not iv.hi_inc))
    merged: list[_Interval] = [valid[0]]
    for nxt in valid[1:]:
        cur = merged[-1]
        if cur.hi > nxt.lo or (cur.hi == nxt.lo and (cur.hi_inc or nxt.lo_inc)):
            if nxt.hi > cur.hi:
                hi, hi_inc = nxt.hi, nxt.hi_inc
            elif nxt.hi == cur.hi:
                hi, hi_inc = cur.hi, cur.hi_inc or nxt.hi_inc
            else:
                hi, hi_inc = cur.hi, cur.hi_inc
            merged[-1] = _Interval(cur.lo, cur.lo_inc, hi, hi_inc)
        else:
            merged.append(nxt)
    return tuple(merged)


def _intersect_intervals(a: tuple[_Interval, ...], b: tuple[_Interval, ...]) -> tuple[_Interval, ...]:
    result: list[_Interval] = []
    for ia in a:
        for ib in b:
            if ia.lo > ib.lo:
                lo, lo_inc = ia.lo, ia.lo_inc
            elif ib.lo > ia.lo:
                lo, lo_inc = ib.lo, ib.lo_inc
            else:
                lo, lo_inc = ia.lo, ia.lo_inc and ib.lo_inc
            if ia.hi < ib.hi:
                hi, hi_inc = ia.hi, ia.hi_inc
            elif ib.hi < ia.hi:
                hi, hi_inc = ib.hi, ib.hi_inc
            else:
                hi, hi_inc = ia.hi, ia.hi_inc and ib.hi_inc
            iv = _Interval(lo, lo_inc, hi, hi_inc)
            if _interval_non_empty(iv):
                result.append(iv)
    return _normalize_intervals(result)


def _union_intervals(a: tuple[_Interval, ...], b: tuple[_Interval, ...]) -> tuple[_Interval, ...]:
    return _normalize_intervals((*a, *b))


def _interval_contains(sup: _Interval, sub: _Interval) -> bool:
    lo_ok = sup.lo < sub.lo or (sup.lo == sub.lo and (sup.lo_inc or not sub.lo_inc))
    hi_ok = sub.hi < sup.hi or (sub.hi == sup.hi and (sup.hi_inc or not sub.hi_inc))
    return lo_ok and hi_ok


def _is_subset_intervals(sub: tuple[_Interval, ...], sup: tuple[_Interval, ...]) -> bool:
    return all(any(_interval_contains(b, a) for b in sup) for a in sub)


def _intervals_from_constant_comparison(
    operator: str, threshold: float, upper: float | None
) -> tuple[_Interval, ...] | None:
    if not isfinite(threshold):
        return None
    t = _norm_float(threshold)
    if operator == "eq":
        return (_Interval(t, True, t, True),)
    if operator == "ne":
        return (_Interval(-inf, False, t, False), _Interval(t, False, inf, False))
    if operator == "gt":
        return (_Interval(t, False, inf, False),)
    if operator == "ge":
        return (_Interval(t, True, inf, False),)
    if operator == "lt":
        return (_Interval(-inf, False, t, False),)
    if operator == "le":
        return (_Interval(-inf, False, t, True),)
    if operator == "between":
        if upper is None or not isfinite(upper):
            return None
        u = _norm_float(upper)
        if u < t:
            return None
        return (_Interval(t, True, u, True),)
    return None


def _canonical_formula_operand_key(use: FormulaUse, output: str) -> str:
    params = sorted((k, _norm_float(v)) for k, v in use.parameters.items())
    inputs = [
        use.inputs.period,
        use.inputs.adjustment,
        bool(use.inputs.include_in_progress),
        int(use.inputs.window),
    ]
    return json.dumps(["formula", use.formula_id, output, params, inputs], ensure_ascii=False, separators=(",", ":"))


def _canonical_operand_key(op: NumericOperand) -> str | None:
    if isinstance(op, ConstantOperand):
        if not isfinite(op.value):
            return None
        return json.dumps(["const", _norm_float(op.value)], ensure_ascii=False, separators=(",", ":"))
    if isinstance(op, ScalarOperand):
        return json.dumps(["scalar", op.value], ensure_ascii=False, separators=(",", ":"))
    if not op.use.formula_id.strip() or not op.output.strip():
        return None
    return _canonical_formula_operand_key(op.use, op.output)


def _normalize_single_comparison(left: NumericOperand, comparison: Comparison) -> _NormNode | None:
    if (
        not isinstance(left, ConstantOperand)
        and isinstance(comparison.threshold, ConstantOperand)
        and (comparison.operator != "between" or isinstance(comparison.upper, ConstantOperand))
    ):
        op_key = _canonical_operand_key(left)
        if op_key is None:
            return None
        upper_val = comparison.upper.value if isinstance(comparison.upper, ConstantOperand) else None
        intervals = _intervals_from_constant_comparison(comparison.operator, comparison.threshold.value, upper_val)
        if intervals is None:
            return None
        return _IntervalAtom(op_key, intervals)
    if (
        isinstance(left, ConstantOperand)
        and comparison.operator != "between"
        and not isinstance(comparison.threshold, ConstantOperand)
    ):
        op_key = _canonical_operand_key(comparison.threshold)
        if op_key is None:
            return None
        flipped = _FLIP_OPERATOR[comparison.operator]
        intervals = _intervals_from_constant_comparison(flipped, left.value, None)
        if intervals is None:
            return None
        return _IntervalAtom(op_key, intervals)

    lk = _canonical_operand_key(left)
    rk = _canonical_operand_key(comparison.threshold)
    if lk is None or rk is None:
        return None
    if comparison.operator == "between":
        if comparison.upper is None:
            return None
        uk = _canonical_operand_key(comparison.upper)
        if uk is None:
            return None
        return _OpaqueAtom(json.dumps(["between", lk, rk, uk], ensure_ascii=False, separators=(",", ":")))
    op = comparison.operator
    if op in ("eq", "ne") and rk < lk:
        lk, rk = rk, lk
    elif op in ("lt", "le"):
        lk, rk, op = rk, lk, _FLIP_OPERATOR[op]
    return _OpaqueAtom(json.dumps([op, lk, rk], ensure_ascii=False, separators=(",", ":")))


def _combine_nodes(
    combine: Literal["all", "any"],
    children: list[_NormNode],
    contradictions: list[str],
) -> _NormNode:
    flat: list[_NormNode] = []
    for child in children:
        if isinstance(child, _GroupNode) and child.combine == combine:
            flat.extend(child.items)
        else:
            flat.append(child)

    interval_by_key: dict[str, tuple[_Interval, ...]] = {}
    interval_order: list[str] = []
    others: list[_NormNode] = []
    for item in flat:
        if isinstance(item, _IntervalAtom):
            if item.operand_key not in interval_by_key:
                interval_by_key[item.operand_key] = item.intervals
                interval_order.append(item.operand_key)
            else:
                prev = interval_by_key[item.operand_key]
                merged = (
                    _intersect_intervals(prev, item.intervals)
                    if combine == "all"
                    else _union_intervals(prev, item.intervals)
                )
                interval_by_key[item.operand_key] = merged
                if combine == "all" and not merged:
                    contradictions.append(item.operand_key)
        else:
            others.append(item)

    dedup_others: list[_NormNode] = []
    seen_keys: set[str] = set()
    for item in others:
        k = _norm_canonical_key(item)
        if k not in seen_keys:
            seen_keys.add(k)
            dedup_others.append(item)

    merged_items: list[_NormNode] = [_IntervalAtom(k, interval_by_key[k]) for k in interval_order]
    merged_items.extend(dedup_others)
    if len(merged_items) == 1:
        return merged_items[0]
    return _GroupNode(combine, tuple(merged_items))


def _normalize_condition_node(node: ConditionNode, contradictions: list[str]) -> _NormNode | None:
    if isinstance(node, CompareCondition):
        return _normalize_single_comparison(node.left, node.comparison)
    if isinstance(node, FormulaCondition):
        if not node.use.formula_id.strip():
            return None
        if not node.use.outputs:
            params = sorted((k, _norm_float(v)) for k, v in node.use.parameters.items())
            inputs = [
                node.use.inputs.period,
                node.use.inputs.adjustment,
                bool(node.use.inputs.include_in_progress),
                int(node.use.inputs.window),
            ]
            key = json.dumps(["filter", node.use.formula_id, params, inputs], ensure_ascii=False, separators=(",", ":"))
            return _OpaqueAtom(key)
        parts: list[_NormNode] = []
        for out_name in node.use.outputs:
            comparison = node.comparisons.get(out_name)
            if comparison is None:
                return None
            single_use = replace(node.use, outputs=(out_name,))
            part = _normalize_single_comparison(FormulaOperand(single_use, out_name), comparison)
            if part is None:
                return None
            parts.append(part)
        if not parts:
            return None
        if len(parts) == 1:
            return parts[0]
        return _combine_nodes(node.combine, parts, contradictions)
    if not node.items:
        return None
    children: list[_NormNode] = []
    for item in node.items:
        norm = _normalize_condition_node(item, contradictions)
        if norm is None:
            return None
        children.append(norm)
    return _combine_nodes(node.combine, children, contradictions)


def _bound_json(value: float) -> float | str:
    if value == -inf:
        return "-inf"
    if value == inf:
        return "inf"
    return _norm_float(value)


def _norm_canonical_key(node: _NormNode) -> str:
    if isinstance(node, _IntervalAtom):
        ivs = [[_bound_json(iv.lo), iv.lo_inc, _bound_json(iv.hi), iv.hi_inc] for iv in node.intervals]
        return json.dumps(["interval", node.operand_key, ivs], ensure_ascii=False, separators=(",", ":"))
    if isinstance(node, _OpaqueAtom):
        return json.dumps(["opaque", node.canonical_key], ensure_ascii=False, separators=(",", ":"))
    child_keys = sorted({_norm_canonical_key(item) for item in node.items})
    return json.dumps([node.combine, child_keys], ensure_ascii=False, separators=(",", ":"))


def _is_unsatisfiable(node: _NormNode) -> bool:
    if isinstance(node, _IntervalAtom):
        return len(node.intervals) == 0
    if isinstance(node, _OpaqueAtom):
        return False
    if node.combine == "all":
        return any(_is_unsatisfiable(item) for item in node.items)
    return bool(node.items) and all(_is_unsatisfiable(item) for item in node.items)


def _implies(sub: _NormNode, sup: _NormNode) -> bool:
    if isinstance(sub, _GroupNode) and sub.combine == "any":
        return all(_implies(item, sup) for item in sub.items)
    if isinstance(sup, _GroupNode) and sup.combine == "all":
        return all(_implies(sub, item) for item in sup.items)
    if isinstance(sub, _GroupNode) and sub.combine == "all":
        if isinstance(sup, _GroupNode) and sup.combine == "any":
            return any(_implies(sub, item) for item in sup.items)
        return any(_implies(item, sup) for item in sub.items)
    if isinstance(sup, _GroupNode) and sup.combine == "any":
        return any(_implies(sub, item) for item in sup.items)
    if isinstance(sub, _IntervalAtom) and isinstance(sup, _IntervalAtom) and sub.operand_key == sup.operand_key:
        return _is_subset_intervals(sub.intervals, sup.intervals)
    return _norm_canonical_key(sub) == _norm_canonical_key(sup)


def diagnose_route_rules(node_id: str, config: RouteNode) -> tuple[GraphWarning, ...]:
    """
    对单个条件分流节点的规则列表执行确定性静态诊断，仅返回非阻断警告：
    1. 简单区间矛盾（同一规范操作数在且组内区间交集为空）；
    2. 重复规则（与先前规则规范条件完全相同）；
    3. 同因子同参数确定遮蔽（先前规则在语义上确定包含后续规则）。
    不同参数、不同输入规范、不同输出以及因子间复杂比较均不做推测。

    :param node_id: 条件分流节点标识。
    :param config: 条件分流节点配置。
    :return: 按规则先后顺序排列的非阻断警告元组。
    """
    warnings: list[GraphWarning] = []
    analyzed: list[tuple[RouteRule, _NormNode, str]] = []
    for rule in config.rules:
        contradictions: list[str] = []
        norm = _normalize_condition_node(rule.condition, contradictions)
        if norm is None:
            continue
        unsat = _is_unsatisfiable(norm)
        if unsat:
            warnings.append(
                GraphWarning(
                    kind="contradiction",
                    message=f"规则「{rule.name}」存在简单区间矛盾，该规则无法命中",
                    node_id=node_id,
                    port_id=rule.port_id,
                )
            )
        elif contradictions:
            warnings.append(
                GraphWarning(
                    kind="contradiction",
                    message=f"规则「{rule.name}」包含不可同时满足的简单区间条件",
                    node_id=node_id,
                    port_id=rule.port_id,
                )
            )
        key = _norm_canonical_key(norm)
        duplicate_of = next((prev_rule for prev_rule, _, prev_key in analyzed if prev_key == key), None)
        if duplicate_of is not None:
            warnings.append(
                GraphWarning(
                    kind="duplicate",
                    message=f"规则「{rule.name}」与先前规则「{duplicate_of.name}」条件重复，将永远不会命中",
                    node_id=node_id,
                    port_id=rule.port_id,
                    related_port_id=duplicate_of.port_id,
                )
            )
        elif not unsat:
            shadowed_by = next(
                (prev_rule for prev_rule, prev_norm, _ in analyzed if _implies(norm, prev_norm)),
                None,
            )
            if shadowed_by is not None:
                warnings.append(
                    GraphWarning(
                        kind="shadowed",
                        message=f"规则「{rule.name}」被先前规则「{shadowed_by.name}」确定遮蔽，将永远不会命中",
                        node_id=node_id,
                        port_id=rule.port_id,
                        related_port_id=shadowed_by.port_id,
                    )
                )
        analyzed.append((rule, norm, key))
    return tuple(warnings)


def diagnose_graph(graph: Graph) -> tuple[GraphWarning, ...]:
    """
    收集整张工作流图中所有条件分流节点的非阻断规则诊断警告；不影响图校验与保存。

    :param graph: 工作流图配置。
    :return: 非阻断诊断警告元组。
    """
    result: list[GraphWarning] = []
    for node in graph.nodes:
        if isinstance(node.config, RouteNode):
            result.extend(diagnose_route_rules(node.node_id, node.config))
    return tuple(result)
