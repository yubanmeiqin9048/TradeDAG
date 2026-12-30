/**
 * 当前修订预览态的节点检视纯逻辑：
 * - 上下游链路遍历与画布高亮计算（含条件分流单路规则出口定向高亮）；
 * - 节点引用的公式 ID 提取；
 * - 交易节点数量/仓位规则的完整只读说明；
 * - 当前修订覆盖该节点的最近一轮匹配。
 */
import type {
  Definition,
  GraphNode,
  Run,
  TradeSizing as TradeSizingOutput,
  ValueSpecOutput,
} from "@/shared/api/resources";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  type ConditionGroup,
  type Edge,
  type Graph,
  type NodeConfig,
  type NumericOperand,
  type TradeSizing,
  type ValueSpec,
} from "./graph";
import { operandText } from "./route-rules";
import type { PathHighlight } from "@/features/workflow-editor/canvas";

export interface NodeConnection {
  edgeId: string;
  nodeId: string;
  sourcePortId: string;
  targetPortId: string;
  kind: Edge["kind"];
}

export interface NodeLineage {
  highlight: PathHighlight;
  directUpstream: NodeConnection[];
  directDownstream: NodeConnection[];
  coveringEntryIds: string[];
}

type PreviewGraph = Pick<Graph, "nodes" | "edges"> | {
  nodes: readonly GraphNode[];
  edges: readonly Edge[];
};

/**
 * 计算以指定节点为中心的上下游链路。
 * 当指定 `portId`（例如点击条件分流节点的某一路规则行）时，
 * 下游仅沿该输出端口继续遍历，上游仍完整追溯到覆盖它的触发入口。
 */
export function computeNodeLineage(
  graph: PreviewGraph,
  nodeId: string,
  portId?: string,
): NodeLineage {
  const byId = new Map(graph.nodes.map((n) => [n.node_id, n]));
  const nodeIds = new Set<string>([nodeId]);
  const edgeIds = new Set<string>();
  const portKeys = new Set<string>();

  if (portId) {
    portKeys.add(`${nodeId}:${portId}`);
  }

  // 向上游回溯：收集全部上游节点、边及所经条件分流端口
  const upQueue: string[] = [nodeId];
  const upVisited = new Set<string>([nodeId]);
  while (upQueue.length > 0) {
    const cur = upQueue.shift()!;
    for (const e of graph.edges) {
      if (e.target_node_id !== cur) continue;
      edgeIds.add(e.edge_id);
      nodeIds.add(e.source_node_id);
      const src = byId.get(e.source_node_id);
      if (src?.config.kind === "route") {
        portKeys.add(`${e.source_node_id}:${e.source_port_id}`);
      }
      if (!upVisited.has(e.source_node_id)) {
        upVisited.add(e.source_node_id);
        upQueue.push(e.source_node_id);
      }
    }
  }

  // 向下游遍历：若指定了输出端口，第一步仅从该端口出发
  const downQueue: string[] = [];
  const downVisited = new Set<string>([nodeId]);
  for (const e of graph.edges) {
    if (e.source_node_id !== nodeId) continue;
    if (portId && e.source_port_id !== portId) continue;
    edgeIds.add(e.edge_id);
    nodeIds.add(e.target_node_id);
    const src = byId.get(e.source_node_id);
    if (src?.config.kind === "route") {
      portKeys.add(`${e.source_node_id}:${e.source_port_id}`);
    }
    if (!downVisited.has(e.target_node_id)) {
      downVisited.add(e.target_node_id);
      downQueue.push(e.target_node_id);
    }
  }
  while (downQueue.length > 0) {
    const cur = downQueue.shift()!;
    for (const e of graph.edges) {
      if (e.source_node_id !== cur) continue;
      edgeIds.add(e.edge_id);
      nodeIds.add(e.target_node_id);
      const src = byId.get(e.source_node_id);
      if (src?.config.kind === "route") {
        portKeys.add(`${e.source_node_id}:${e.source_port_id}`);
      }
      if (!downVisited.has(e.target_node_id)) {
        downVisited.add(e.target_node_id);
        downQueue.push(e.target_node_id);
      }
    }
  }

  const directUpstream: NodeConnection[] = graph.edges
    .filter((e) => e.target_node_id === nodeId)
    .map((e) => ({
      edgeId: e.edge_id,
      nodeId: e.source_node_id,
      sourcePortId: e.source_port_id,
      targetPortId: e.target_port_id,
      kind: e.kind,
    }));

  const directDownstream: NodeConnection[] = graph.edges
    .filter((e) => e.source_node_id === nodeId && (!portId || e.source_port_id === portId))
    .map((e) => ({
      edgeId: e.edge_id,
      nodeId: e.target_node_id,
      sourcePortId: e.source_port_id,
      targetPortId: e.target_port_id,
      kind: e.kind,
    }));

  const coveringEntryIds = graph.nodes
    .filter((n) => n.config.kind === "trigger" && upVisited.has(n.node_id))
    .map((n) => n.node_id);

  return {
    highlight: { nodeIds, portKeys, edgeIds },
    directUpstream,
    directDownstream,
    coveringEntryIds,
  };
}

function collectFormulaIdsFromOperand(
  op: NumericOperand | ValueSpec | ValueSpecOutput | null | undefined,
  out: Set<string>,
): void {
  if (!op) return;
  if (op.kind === "formula") {
    if (op.use.formula_id.trim()) out.add(op.use.formula_id.trim());
    for (const paramVal of Object.values(op.use.parameters)) {
      collectFormulaIdsFromOperand(paramVal, out);
    }
    if (op.fallback) collectFormulaIdsFromOperand(op.fallback, out);
    return;
  }
  if (op.kind === "set_stat") {
    if (op.target) collectFormulaIdsFromOperand(op.target, out);
    if (op.condition) collectFormulaIdsFromGroup(op.condition as ConditionGroup, out);
    if (op.fallback) collectFormulaIdsFromOperand(op.fallback, out);
    return;
  }
  if ((op.kind === "field" || op.kind === "expression") && op.fallback) {
    collectFormulaIdsFromOperand(op.fallback, out);
  }
}

function collectFormulaIdsFromGroup(group: ConditionGroup, out: Set<string>): void {
  for (const item of group.items) {
    if (item.kind === "group") {
      collectFormulaIdsFromGroup(item, out);
    } else {
      collectFormulaIdsFromOperand(item.left, out);
      collectFormulaIdsFromOperand(item.comparison.threshold, out);
      collectFormulaIdsFromOperand(item.comparison.upper, out);
    }
  }
}

/** 提取节点配置中引用的全部去重公式 ID，保留首次出现顺序。 */
export function extractNodeFormulaIds(config: NodeConfig | GraphNode["config"]): string[] {
  const out = new Set<string>();
  switch (config.kind) {
    case "compute":
      for (const item of config.fields) {
        if (item.kind === "formula_outputs") {
          if (item.use.formula_id.trim()) out.add(item.use.formula_id.trim());
          for (const paramVal of Object.values(item.use.parameters)) {
            collectFormulaIdsFromOperand(paramVal, out);
          }
        } else {
          collectFormulaIdsFromOperand(item.value, out);
        }
      }
      break;
    case "route":
      for (const rule of config.rules) {
        collectFormulaIdsFromGroup(rule.condition as ConditionGroup, out);
      }
      break;
    case "sort":
      for (const term of config.terms) {
        collectFormulaIdsFromOperand(term.value, out);
      }
      break;
    case "position_limit":
      collectFormulaIdsFromOperand(config.value, out);
      break;
    case "trade": {
      const sizing = config.sizing;
      collectFormulaIdsFromOperand(sizing?.value, out);
      collectFormulaIdsFromOperand(sizing?.min_delta, out);
      if (config.rule?.pricing?.value) {
        collectFormulaIdsFromOperand(config.rule.pricing.value, out);
      }
      break;
    }
    default:
      break;
  }
  return [...out];
}

function formatSpecWithFallbackUnit(
  spec: ValueSpec | ValueSpecOutput | null | undefined,
  unit: "shares" | "yuan" | "percent",
  formulas: readonly Definition[],
): string {
  if (!spec) return "未填写";
  if (spec.kind === "constant") {
    return operandText({ ...spec, unit }, formulas);
  }
  return operandText(spec as NumericOperand, formulas);
}

/** 生成交易节点数量/仓位配置的完整可读明细（覆盖买入、卖出与调仓全部模式）。 */
export function formatTradeSizingDetail(
  action: "buy" | "sell" | "rebalance",
  sizing: TradeSizing | TradeSizingOutput | undefined,
  maxBuyCount: number | null | undefined,
  formulas: readonly Definition[],
): string[] {
  const lines: string[] = [];
  const mode = sizing?.mode;
  const val = sizing?.value;

  if (action === "buy") {
    if (mode === "fixed_amount") {
      lines.push(`固定金额买入：${formatSpecWithFallbackUnit(val, "yuan", formulas)}`);
    } else if (mode === "total_assets_pct") {
      lines.push(
        `按单元总资产比例：${formatSpecWithFallbackUnit(val, "percent", formulas)}${
          sizing?.scale_with_position_limit === false ? "（不随总仓位上限缩放）" : "（随总仓位上限缩放）"
        }`,
      );
    } else if (mode === "equal_budget") {
      lines.push(
        `平分剩余预算：${formatSpecWithFallbackUnit(val, "percent", formulas)}${
          sizing?.reserve_for_remaining_quota ? "（按剩余持股名额留余）" : ""
        }`,
      );
    } else {
      lines.push(`固定买入：${formatSpecWithFallbackUnit(val, "shares", formulas)}`);
    }
    if (maxBuyCount != null) {
      lines.push(`本次买入上限：最多 ${maxBuyCount} 只`);
    }
  } else if (action === "sell") {
    if (mode === "all") {
      lines.push("全部可卖持仓卖出");
    } else if (mode === "fixed_amount") {
      lines.push(`按金额卖出：${formatSpecWithFallbackUnit(val, "yuan", formulas)}`);
    } else if (mode === "position_pct") {
      lines.push(`按总持仓比例卖出：${formatSpecWithFallbackUnit(val, "percent", formulas)}`);
    } else if (mode === "sellable_pct") {
      lines.push(`按可卖持仓比例卖出：${formatSpecWithFallbackUnit(val, "percent", formulas)}`);
    } else {
      lines.push(`固定卖出：${formatSpecWithFallbackUnit(val, "shares", formulas)}`);
    }
  } else {
    if (mode === "target_value") {
      lines.push(`目标市值：${formatSpecWithFallbackUnit(val, "yuan", formulas)}`);
    } else if (mode === "target_weight_pct") {
      lines.push(
        `目标仓位比例：${formatSpecWithFallbackUnit(val, "percent", formulas)}${
          sizing?.scale_with_position_limit === false ? "（不随总仓位上限缩放）" : "（随总仓位上限缩放）"
        }`,
      );
    } else if (mode === "equal_weight_batch") {
      lines.push(
        `本批等权目标总仓位：${formatSpecWithFallbackUnit(val, "percent", formulas)}${
          sizing?.scale_with_position_limit === false ? "（不随总仓位上限缩放）" : "（随总仓位上限缩放）"
        }`,
      );
    } else {
      lines.push(`目标持仓股数：${formatSpecWithFallbackUnit(val, "shares", formulas)}`);
    }
    if (sizing?.direction === "buy_only") lines.push("调仓方向：仅允许买入增仓");
    else if (sizing?.direction === "sell_only") lines.push("调仓方向：仅允许卖出减仓");
    if (sizing?.min_delta) {
      const unitKind =
        sizing.min_delta_unit === "shares"
          ? "shares"
          : sizing.min_delta_unit === "weight_pct"
            ? "percent"
            : "yuan";
      lines.push(`最小调整差额：≥ ${formatSpecWithFallbackUnit(sizing.min_delta, unitKind, formulas)}`);
    }
  }

  return lines;
}

/** 格式化源节点端口的简短标签，供上下游链路列表展示（条件分流显示规则名，差集显示保留/排除）。 */
export function connectionPortNote(
  sourceNode: GraphNode | undefined,
  targetNode: GraphNode | undefined,
  conn: NodeConnection,
): string | null {
  const parts: string[] = [];
  if (sourceNode?.config.kind === "route") {
    if (conn.sourcePortId === ROUTE_OTHER_PORT_ID) parts.push("其他");
    else if (conn.sourcePortId === ROUTE_INCOMPUTABLE_PORT_ID) parts.push("不可计算");
    else {
      const rule = sourceNode.config.rules.find((r) => r.port_id === conn.sourcePortId);
      if (rule) parts.push(rule.name);
    }
  }
  if (targetNode?.config.kind === "set" && targetNode.config.operation === "difference") {
    if (conn.targetPortId === "minuend") parts.push("保留名单");
    else if (conn.targetPortId === "subtrahend") parts.push("排除名单");
  }
  return parts.length ? parts.join(" → ") : null;
}

/**
 * 在最近轮次列表中查找「当前修订」且覆盖目标节点的最新一轮。
 * 不借用旧修订轮次，确保当前修订预览语义诚实准确。
 */
export function findLatestMatchingRunForNode(
  runs: readonly Run[],
  revisionId: string,
  nodeId: string,
  coveringEntryIds: readonly string[],
): Run | undefined {
  const entrySet = new Set(coveringEntryIds);
  return runs.find(
    (run) =>
      run.revision_id === revisionId &&
      (run.node_ids.includes(nodeId) || entrySet.has(run.entry_id)),
  );
}
