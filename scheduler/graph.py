"""
校验整图并确定拓扑顺序、对象类型、可用排序依据及配置引用。
"""

from collections import deque
from dataclasses import dataclass
from math import isfinite
from typing import Literal, NoReturn

from contracts.common import EntryImpact, Problem, Rejected
from contracts.formulas import FormulaUse
from contracts.workflows import (
    BuyNode,
    FilterNode,
    FormulaCondition,
    Graph,
    Node,
    NodeConfig,
    PositionsNode,
    SellNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TriggerNode,
    Workflow,
)
from scheduler.schedules import schedule_error

type Context = Literal["candidate", "position"]


def invalid(message: str, field: str, node: str | None = None, edge: str | None = None) -> NoReturn:
    """
    拒绝草稿并保留画布定位信息。
    """
    raise Rejected(Problem("invalid", message, node_id=node, edge_id=edge, field=field))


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


def analyze(graph: Graph) -> tuple[Step, ...]:
    """
    按拓扑次序返回可独立执行的节点；无效图抛出带位置的拒绝。
    """
    nodes: dict[str, Node] = {}
    for n in graph.nodes:
        if not n.node_id.strip() or n.node_id in nodes:
            invalid("节点标识为空或重复", "node_id", n.node_id)
        if not isfinite(n.x) or not isfinite(n.y):
            invalid("画布坐标必须是有限数值", "x" if not isfinite(n.x) else "y", n.node_id)
        nodes[n.node_id] = n
    parents: dict[str, list[str]] = {k: [] for k in nodes}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    starts: dict[str, set[str]] = {k: set() for k, n in nodes.items() if isinstance(n.config, TriggerNode)}
    edges = set()
    for e in graph.edges:
        a, b = e.source_node_id, e.target_node_id
        if (
            not e.edge_id.strip()
            or e.edge_id in edges
            or a not in nodes
            or b not in nodes
            or a in parents[b]
            or isinstance(nodes[a].config, (BuyNode, SellNode))
        ):
            invalid("无效、重复连线或交易节点非终点", "edges", edge=e.edge_id)
        edges.add(e.edge_id)
        if e.kind == "start":
            if a not in starts or not isinstance(nodes[b].config, (SourceNode, PositionsNode)) or b in starts[a]:
                invalid("启动连线必须由入口指向一个不同的来源或持仓起点", "edges", b, e.edge_id)
            starts[a].add(b)
            continue
        if e.kind != "data" or a in starts or b in starts or isinstance(nodes[b].config, (SourceNode, PositionsNode)):
            invalid("数据连线须连接起点下游的数据节点", "edges", b, e.edge_id)
        parents[b].append(a)
        children[a].append(b)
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
            if not c.name.strip():
                invalid("须填写入口名称", "name", k)
            if error := schedule_error(c.schedule):
                invalid(error, "schedule", k)
            if not starts[k]:
                invalid("入口须连接来源或持仓起点", "edges", k)
            if not n.enabled:
                invalid("请通过暂停控制停用入口", "enabled", k)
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
    ordered = tuple(s for s in steps.values() if not isinstance(s.node.config, TriggerNode))
    incoming = {(e.source_node_id, e.target_node_id): e.edge_id for e in graph.edges}
    for entry_id, roots in starts.items():
        scope = entry_steps(ordered, roots)
        covered_ids = {step.node.node_id for step in scope}
        for step in scope:
            for parent in step.parents:
                if parent not in covered_ids:
                    nid = step.node.node_id
                    raise Rejected(
                        Problem(
                            "invalid",
                            f"入口 {entry_id} 缺少来自 {parent} 的输入",
                            entry_id=entry_id,
                            node_id=nid,
                            edge_id=incoming[parent, nid],
                            field="edges",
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
    # 画布坐标和连线标识不参与计算。保留节点的执行顺序及汇合输入顺序。
    return tuple((s.node.node_id, s.node.enabled, s.node.config, s.parents) for s in steps)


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
