"""
整图结构与配置校验；只分析数据依赖，不运行节点或查询外部资源。
"""

from collections import deque
from uuid import UUID

from contracts.workflow_graph import GraphInvalid, GraphIssue, WorkflowGraph


def validate_graph(graph: WorkflowGraph) -> dict[UUID, str]:
    """
    校验全部节点并返回集合类型；非法图抛出带稳定位置的 GraphInvalid。
    公式和单元存在性由对应资源接入后在同一服务事务中继续校验。
    """
    issues: list[GraphIssue] = []
    nodes = {node.node_id: node for node in graph.nodes}
    incoming: dict[UUID, list[UUID]] = {key: [] for key in nodes}
    outgoing: dict[UUID, list[UUID]] = {key: [] for key in nodes}
    seen_nodes: set[UUID] = set()
    seen_edges: set[UUID] = set()
    connections: set[tuple[UUID, UUID]] = set()

    def reject_node(node_id: UUID, field: str, message: str) -> None:
        issues.append(GraphIssue(field=f"graph.nodes.{node_id}.{field}", message=message, node_id=node_id))

    for node in graph.nodes:
        if node.node_id in seen_nodes:
            reject_node(node.node_id, "node_id", "节点身份重复。")
        seen_nodes.add(node.node_id)
    for edge in graph.edges:
        reason = ""
        if edge.edge_id in seen_edges or (edge.source, edge.target) in connections:
            reason = "连线身份或同一数据依赖重复。"
        elif edge.source not in nodes or edge.target not in nodes:
            reason = "连线引用的节点不存在。"
        if reason:
            issues.append(GraphIssue(field=f"graph.edges.{edge.edge_id}", message=reason, edge_id=edge.edge_id))
        else:
            incoming[edge.target].append(edge.source)
            outgoing[edge.source].append(edge.target)
        seen_edges.add(edge.edge_id)
        connections.add((edge.source, edge.target))
    if issues:
        raise GraphInvalid(issues)

    for node in graph.nodes:
        parents = incoming[node.node_id]
        if node.kind in {"source", "holdings"}:
            if parents:
                reject_node(node.node_id, "inputs", "来源与持仓读取不能有上游输入。")
        elif node.kind == "set":
            if len(parents) < 2:
                reject_node(node.node_id, "inputs", "集合运算至少需要两个显式输入。")
            if node.config.operation == "difference" and node.config.primary_input not in parents:
                reject_node(node.node_id, "config.primary_input", "差集必须从直接上游中指定主输入，其余为排除输入。")
            elif node.config.operation != "difference" and node.config.primary_input is not None:
                reject_node(node.node_id, "config.primary_input", "只有差集可以指定主输入。")
        elif len(parents) != 1:
            reject_node(node.node_id, "inputs", "此节点恰好需要一个输入；多个输入须经显式集合节点。")
        if node.kind == "buy" or node.kind == "sell":
            if outgoing[node.node_id]:
                reject_node(node.node_id, "outputs", "买卖节点必须终止，交易单元关联不能画作成交回边。")
            if node.config.price.mode == "book" and (
                node.config.opening_auction or node.config.closing_auction or node.config.presubmit
            ):
                reject_node(node.node_id, "config.price", "盘口模式仅允许连续竞价；其他时段须用明确数值或参考量。")
        if node.kind == "sort":
            if node.config.mode == "single" and len(node.config.terms) != 1:
                reject_node(node.node_id, "config.terms", "单因子排序必须只有一个排序项。")
            if node.config.mode == "weighted" and not any(term.weight > 0 for term in node.config.terms):
                reject_node(node.node_id, "config.terms", "加权排序至少需要一个正权重。")
        if node.kind == "holdings" and len(set(node.config.unit_ids)) != len(node.config.unit_ids):
            reject_node(node.node_id, "config.unit_ids", "持仓读取的交易单元不能重复。")

    remaining = {key: len(value) for key, value in incoming.items()}
    queue = deque(key for key, count in remaining.items() if count == 0)
    types: dict[UUID, str] = {}
    rankings: dict[UUID, UUID | None] = {}
    visited: set[UUID] = set()
    while queue:
        key = queue.popleft()
        node = nodes[key]
        visited.add(key)
        parents = incoming[key]
        input_types = {types[parent] for parent in parents if parent in types}
        ranking = rankings.get(parents[0]) if len(parents) == 1 else None
        if node.kind == "source":
            types[key] = "candidate"
        elif node.kind == "holdings":
            types[key] = "holding"
        elif len(input_types) > 1:
            reject_node(key, "inputs", "候选集合与持仓集合不能混合。")
        elif input_types:
            input_type = next(iter(input_types))
            if node.kind == "buy" and input_type != "candidate":
                reject_node(key, "inputs", "买入只接受候选集合。")
            elif node.kind == "sell" and input_type != "holding":
                reject_node(key, "inputs", "卖出只接受持仓集合并保留原归属。")
            elif node.kind not in {"buy", "sell"}:
                types[key] = input_type
        if node.kind == "filter":
            for index, condition in enumerate(node.config.conditions):
                if condition.kind != "formula" and condition.sort_node_id != ranking:
                    reject_node(
                        key,
                        f"config.conditions.{index}.sort_node_id",
                        "须引用当前路径的上游排序；集合汇合后须重新评分。",
                    )
        rankings[key] = key if node.kind == "sort" else None if node.kind == "set" else ranking
        for child in outgoing[key]:
            remaining[child] -= 1
            if remaining[child] == 0:
                queue.append(child)
    for key in nodes.keys() - visited:
        reject_node(key, "inputs", "存在循环依赖或依赖于循环，工作流必须无环。")
    if issues:
        raise GraphInvalid(issues)
    return types
