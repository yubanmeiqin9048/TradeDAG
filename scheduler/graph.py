"""
校验整图并确定拓扑顺序、对象类型、可用排序依据及配置引用。
"""

from collections import deque
from dataclasses import dataclass
from math import isfinite
from typing import Literal, NoReturn

from contracts.common import Problem, Rejected
from contracts.formulas import FormulaUse
from contracts.workflows import (
    BuyNode,
    FilterNode,
    FormulaCondition,
    Graph,
    GraphSummary,
    Node,
    NodeConfig,
    PositionsNode,
    SellNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TriggerNode,
    TriggerScope,
)

type Context = Literal["candidate", "position"]


def invalid(
    message: str,
    field: str,
    node: str | None = None,
    edge: str | None = None,
    trigger: str | None = None,
) -> NoReturn:
    """
    拒绝草稿并保留画布定位信息。
    """
    raise Rejected(Problem("invalid", message, trigger_id=trigger, node_id=node, edge_id=edge, field=field))


@dataclass(frozen=True)
class Step:
    """
    已验证的节点，依赖只来自同一图的其他节点。
    """

    node: Node
    parents: tuple[str, ...]
    context: Context
    ranked: bool
    scored: bool


def uses(config: NodeConfig) -> tuple[FormulaUse, ...]:
    """
    返回全部配置引用（含零权重），供保存校验与轮次快照使用。
    """
    if isinstance(config, FilterNode):
        return tuple(c.use for c in config.conditions if isinstance(c, FormulaCondition))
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


def _entry_summary(graph: Graph, steps: tuple[Step, ...]) -> GraphSummary:
    """
    从每个启动连线求数据可达范围，并拒绝依赖其他入口输入的汇合节点。
    """
    nodes = {node.node_id: node for node in graph.nodes}
    children: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    edge_by_pair: dict[tuple[str, str], str] = {}
    launches: dict[str, list[str]] = {}
    trigger_of_node: dict[str, str] = {}
    for node in graph.nodes:
        if isinstance(node.config, TriggerNode):
            launches[node.config.trigger_id] = []
            trigger_of_node[node.node_id] = node.config.trigger_id
    for edge in graph.edges:
        if edge.kind == "launch":
            launches[trigger_of_node[edge.source_node_id]].append(edge.target_node_id)
        else:
            children[edge.source_node_id].append(edge.target_node_id)
            edge_by_pair[(edge.source_node_id, edge.target_node_id)] = edge.edge_id

    scopes: list[TriggerScope] = []
    covered: set[str] = set()
    for trigger_node_id, trigger_id in trigger_of_node.items():
        reached = {trigger_node_id}
        queue = deque(launches[trigger_id])
        while queue:
            node_id = queue.popleft()
            if node_id in reached:
                continue
            reached.add(node_id)
            queue.extend(children[node_id])
        covered.update(reached)
        for step in steps:
            if step.node.node_id not in reached or isinstance(step.node.config, (SourceNode, PositionsNode)):
                continue
            missing = next((parent for parent in step.parents if parent not in reached), None)
            if missing is not None:
                invalid(
                    "汇合节点缺少本入口覆盖的必需输入",
                    "edges",
                    node=step.node.node_id,
                    edge=edge_by_pair[(missing, step.node.node_id)],
                    trigger=trigger_id,
                )
        scopes.append(TriggerScope(trigger_id, tuple(node_id for node_id in nodes if node_id in reached)))
    return GraphSummary(tuple(scopes), tuple(node_id for node_id in nodes if node_id not in covered))


def analyze(graph: Graph) -> tuple[Step, ...]:
    """
    按拓扑次序返回可独立执行的节点；无效图抛出带位置的拒绝。
    """
    nodes: dict[str, Node] = {}
    trigger_ids: set[str] = set()
    for n in graph.nodes:
        if not n.node_id.strip() or n.node_id in nodes:
            invalid("节点标识为空或重复", "node_id", n.node_id)
        if not isfinite(n.x) or not isfinite(n.y):
            invalid("画布坐标必须是有限数值", "x" if not isfinite(n.x) else "y", n.node_id)
        if isinstance(n.config, TriggerNode):
            if not n.config.trigger_id.strip() or n.config.trigger_id in trigger_ids or not n.config.name.strip():
                invalid("入口身份须非空且唯一，名称不能为空", "trigger_id", n.node_id)
            trigger_ids.add(n.config.trigger_id)
        nodes[n.node_id] = n
    parents: dict[str, list[str]] = {k: [] for k in nodes}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    edges = set()
    launches: dict[str, list[str]] = {}
    for e in graph.edges:
        a, b = e.source_node_id, e.target_node_id
        if not e.edge_id.strip() or e.edge_id in edges or a not in nodes or b not in nodes:
            invalid("无效或重复连线", "edges", edge=e.edge_id)
        source = nodes[a].config
        target = nodes[b].config
        if e.kind == "launch":
            if not isinstance(source, TriggerNode) or not isinstance(target, (SourceNode, PositionsNode)):
                invalid("启动连线只能从触发入口指向来源或持仓起点", "edges", edge=e.edge_id)
            if b in launches.setdefault(a, []):
                invalid("同一起点不能被同一入口重复启动", "edges", edge=e.edge_id)
            launches[a].append(b)
        else:
            if isinstance(source, TriggerNode) or isinstance(target, TriggerNode):
                invalid("触发入口只使用启动连线", "edges", edge=e.edge_id)
            if a in parents[b] or isinstance(source, (BuyNode, SellNode)):
                invalid("无效、重复连线或交易节点非终点", "edges", edge=e.edge_id)
            parents[b].append(a)
            children[a].append(b)
        edges.add(e.edge_id)
    for node in graph.nodes:
        if isinstance(node.config, TriggerNode) and not launches.get(node.node_id):
            invalid("触发入口须连接至少一个来源或持仓起点", "edges", node=node.node_id, trigger=node.config.trigger_id)
    degree = {k: len(v) for k, v in parents.items()}
    queue = deque(k for k in nodes if not degree[k])
    steps: dict[str, Step] = {}
    while queue:
        k = queue.popleft()
        n = nodes[k]
        c = n.config
        ins = parents[k]
        context: Context = "candidate"
        ranked = scored = False
        if isinstance(c, TriggerNode):
            if ins:
                invalid("触发入口不能接收数据输入", "edges", k)
        elif isinstance(c, (SourceNode, PositionsNode)):
            if ins:
                invalid("起点不能有输入", "edges", k)
            if isinstance(c, SourceNode):
                if not c.strategy_id.strip():
                    invalid("须选择来源策略", "source", k)
            else:
                context = "position"
                if not c.unit_ids or len(c.unit_ids) != len(set(c.unit_ids)) or any(not u.strip() for u in c.unit_ids):
                    invalid("须明确选择不同的交易单元", "unit_ids", k)
        elif isinstance(c, SetNode):
            if len(ins) < 2 or len({steps[i].context for i in ins}) != 1:
                invalid("集合运算须有多个同类型输入", "edges", k)
            if (c.operation == "difference" and c.primary_node_id not in ins) or (
                c.operation != "difference" and c.primary_node_id is not None
            ):
                invalid("差集须指定主输入，其他运算无需指定", "primary_node_id", k)
            context = steps[ins[0]].context
        else:
            if len(ins) != 1:
                invalid("节点须有且仅有一个输入", "edges", k)
            prev = steps[ins[0]]
            context, ranked, scored = prev.context, prev.ranked, prev.scored
            if isinstance(c, FilterNode):
                if not c.conditions:
                    invalid("至少需要一个条件", "conditions", k)
                for cond in c.conditions:
                    if isinstance(cond, FormulaCondition):
                        if cond.combine not in {"all", "any"}:
                            invalid("输出组合须为全部或任一满足", "combine", k)
                        if not cond.use.outputs or len(set(cond.use.outputs)) != len(cond.use.outputs):
                            invalid("须选择至少一个且不重复的输出", "outputs", k)
                        if set(cond.comparisons) != set(cond.use.outputs):
                            invalid("每个选定输出必须且只能配置一条比较规则", "comparisons", k)
                        comparisons = cond.comparisons.values()
                    else:
                        if (cond.value == "score" and not scored) or (cond.value == "rank" and not ranked):
                            invalid("须有本路径可用的排序依据", "value", k)
                        comparisons = (cond.comparison,)
                    for comparison in comparisons:
                        if (
                            comparison.operator not in {"eq", "ne", "gt", "ge", "lt", "le", "between"}
                            or not isfinite(comparison.threshold)
                            or (
                                comparison.operator == "between"
                                and (
                                    comparison.upper is None
                                    or not isfinite(comparison.upper)
                                    or comparison.upper < comparison.threshold
                                )
                            )
                            or (comparison.operator != "between" and comparison.upper is not None)
                        ):
                            invalid("阈值或闭区间无效", "comparisons", k)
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
            elif isinstance(c, TakeNode):
                # 0 表示成功的空集；负数会让切片静默丢弃末尾成员，必须拒绝。
                if c.count < 0:
                    invalid("截取数量不能为负", "count", k)
            elif isinstance(c, (BuyNode, SellNode)):
                if (
                    isinstance(c, BuyNode)
                    and (context != "candidate" or not c.unit_id.strip())
                    or isinstance(c, SellNode)
                    and context != "position"
                ):
                    invalid("买入须选单元并输入候选，卖出须输入持仓", "edges", k)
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
        steps[k] = Step(n, tuple(ins), context, ranked, scored)
        for child in children[k]:
            degree[child] -= 1
            if not degree[child]:
                queue.append(child)
    if len(steps) != len(nodes):
        invalid("图中不能有循环", "edges", next(k for k in nodes if k not in steps))
    ordered = tuple(steps.values())
    _entry_summary(graph, ordered)
    return ordered


def summary(graph: Graph) -> GraphSummary:
    """
    完整校验图并返回各入口范围及未参与运行的节点。
    """
    return _entry_summary(graph, analyze(graph))
