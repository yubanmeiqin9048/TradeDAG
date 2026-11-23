import type {
  Condition,
  FormulaDefinition,
  FormulaUse,
  Graph,
  GraphNode,
  NodeConfig,
  NodeResult,
  NodeType,
  Order,
  Plan,
  Run,
  Strategy,
  Unit,
} from "../../api/types";
import { NODE_KIND_LABELS, OPERATOR_LABELS, PLAN_STATUS_LABELS, PRICING_LABELS, RESULT_STATUS_LABELS } from "../../api/types";
import type { Tone } from "../../components/ui";
import { formatMoney, formatNumber, formatShares, shortId } from "../../lib/format";

export function nodeKindLabel(kind: NodeConfig["kind"]): string {
  return NODE_KIND_LABELS[kind];
}

export type ScheduleMode = "manual" | "interval" | "daily";

// 有间隔即为固定间隔（含编辑中的非法值，交由服务端校验）；否则有每日时刻即为每日时刻。
export function scheduleMode(graph: Pick<Graph, "interval_seconds" | "daily_times">): ScheduleMode {
  if (graph.interval_seconds !== null) return "interval";
  return graph.daily_times.length ? "daily" : "manual";
}

// time 输入在秒为 0 时可能省略秒；统一为服务端的 HH:MM:SS，空值或格式不符返回 null。
export function normalizeTime(value: string): string | null {
  const match = /^(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(value);
  return match ? `${match[1]}:${match[2]}:${match[3] ?? "00"}` : null;
}

export function topoOrder(graph: Graph): GraphNode[] {
  const byId = new Map(graph.nodes.map((node) => [node.node_id, node]));
  const indegree = new Map(graph.nodes.map((node) => [node.node_id, 0]));
  const adjacency = new Map<string, string[]>();
  for (const edge of graph.edges) {
    if (!byId.has(edge.source_node_id) || !byId.has(edge.target_node_id)) continue;
    if (edge.source_node_id === edge.target_node_id) continue;
    adjacency.set(edge.source_node_id, [...(adjacency.get(edge.source_node_id) ?? []), edge.target_node_id]);
    indegree.set(edge.target_node_id, (indegree.get(edge.target_node_id) ?? 0) + 1);
  }
  const queue = graph.nodes.filter((node) => indegree.get(node.node_id) === 0).map((node) => node.node_id);
  const order: string[] = [];
  while (queue.length > 0) {
    const current = queue.shift();
    if (!current) break;
    order.push(current);
    for (const target of adjacency.get(current) ?? []) {
      const next = (indegree.get(target) ?? 1) - 1;
      indegree.set(target, next);
      if (next === 0) queue.push(target);
    }
  }
  for (const node of graph.nodes) if (!order.includes(node.node_id)) order.push(node.node_id);
  return order.map((id) => byId.get(id)).filter((node): node is GraphNode => Boolean(node));
}

export function edgePath(source: { x: number; y: number }, target: { x: number; y: number }): string {
  const sx = source.x + 120;
  const sy = source.y + 36;
  const tx = target.x;
  const ty = target.y + 36;
  if (tx >= sx + 24) {
    const middle = Math.round((sx + tx) / 2);
    return `M ${sx} ${sy} H ${middle} V ${ty} H ${tx}`;
  }
  const detour = Math.max(sy, ty) + 60;
  return `M ${sx} ${sy} H ${sx + 28} V ${detour} H ${tx - 28} V ${ty} H ${tx}`;
}

export function graphBounds(graph: Graph): { width: number; height: number } {
  let width = 0;
  let height = 0;
  for (const node of graph.nodes) {
    width = Math.max(width, node.x + 120 + 48);
    height = Math.max(height, node.y + 72 + 48);
  }
  return { width: Math.max(900, width), height: Math.max(520, height) };
}

export function nodeOutputType(graph: Graph, nodeId: string, visited = new Set<string>()): "candidate" | "position" | null {
  if (visited.has(nodeId)) return null;
  visited.add(nodeId);
  const node = graph.nodes.find((entry) => entry.node_id === nodeId);
  if (!node) return null;
  const config = node.config;
  if (config.kind === "source") return "candidate";
  if (config.kind === "positions") return "position";
  if (config.kind === "buy" || config.kind === "sell") return null;
  const incoming = graph.edges.filter((edge) => edge.target_node_id === nodeId);
  if (config.kind === "set") {
    const types = new Set(incoming.map((edge) => nodeOutputType(graph, edge.source_node_id, new Set(visited))));
    if (types.size === 1) return [...types][0] ?? null;
    return null;
  }
  if (incoming.length === 0) return null;
  return nodeOutputType(graph, incoming[0].source_node_id, visited);
}

function hasPath(graph: Graph, from: string, to: string): boolean {
  if (from === to) return true;
  const stack = [from];
  const seen = new Set<string>();
  while (stack.length > 0) {
    const current = stack.pop();
    if (!current || seen.has(current)) continue;
    seen.add(current);
    for (const edge of graph.edges) {
      if (edge.source_node_id === current) {
        if (edge.target_node_id === to) return true;
        stack.push(edge.target_node_id);
      }
    }
  }
  return false;
}

export function connectIssue(
  graph: Graph,
  sourceId: string,
  targetId: string,
  nodeTypes: NodeType[],
): string | null {
  if (sourceId === targetId) return "不能连接到自身。";
  const source = graph.nodes.find((node) => node.node_id === sourceId);
  const target = graph.nodes.find((node) => node.node_id === targetId);
  if (!source || !target) return "节点不存在。";
  if (source.config.kind === "buy" || source.config.kind === "sell") return "买入/卖出节点没有输出集合。";
  if (graph.edges.some((edge) => edge.source_node_id === sourceId && edge.target_node_id === targetId)) {
    return "这条连线已经存在。";
  }
  if (hasPath(graph, targetId, sourceId)) return "连接会形成环；工作流必须是有向无环图。";
  const inputTypes = nodeTypes.find((entry) => entry.kind === target.config.kind)?.input_types ?? [];
  const output = nodeOutputType(graph, sourceId);
  if (output && inputTypes.length > 0 && !inputTypes.includes(output)) {
    return `输入类型不匹配：该节点只接收${inputTypes.map((type) => (type === "candidate" ? "候选" : "持仓")).join(" / ")}。`;
  }
  return null;
}

export function defaultRule() {
  return {
    priority: 1,
    pricing: { mode: "previous_close" as const, rank: null, price: null, offset_pct: "0" },
    confirmation: "manual" as const,
    opening_auction: false,
    closing_auction: false,
    pre_submit: false,
  };
}

export function newNodeConfig(kind: NodeConfig["kind"], units: Unit[]): NodeConfig {
  switch (kind) {
    case "source":
      return { kind: "source", strategy_id: "", wait_until: null, poll_seconds: 10 };
    case "positions":
      return { kind: "positions", unit_ids: [] };
    case "filter":
      return { kind: "filter", conditions: [], combine: "all" };
    case "set":
      return { kind: "set", operation: "union", primary_node_id: null };
    case "sort":
      return { kind: "sort", method: "single", terms: [] };
    case "take":
      return { kind: "take", count: 3 };
    case "buy":
      return { kind: "buy", unit_id: units[0]?.unit_id ?? "", rule: defaultRule() };
    case "sell":
      return { kind: "sell", rule: defaultRule() };
  }
}

export function defaultFormulaUse(definition: FormulaDefinition): FormulaUse {
  return {
    formula_id: definition.formula_id,
    output: definition.outputs[0]?.name ?? "",
    parameters: Object.fromEntries(definition.parameters.map((parameter) => [parameter.name, parameter.default])),
    inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 60 },
  };
}

export function strategyName(strategies: Strategy[], id: string): string | null {
  return strategies.find((strategy) => strategy.strategy_id === id)?.name ?? null;
}

export function unitName(units: Unit[], id: string): string | null {
  return units.find((unit) => unit.unit_id === id)?.config.name ?? null;
}

export function nodeTitle(node: GraphNode, strategies: Strategy[], units: Unit[]): string {
  const config = node.config;
  switch (config.kind) {
    case "source":
      return strategyName(strategies, config.strategy_id) ?? "选股来源";
    case "positions":
      return config.unit_ids.length === 0
        ? "读取持仓"
        : config.unit_ids.map((id) => unitName(units, id) ?? shortId(id, 6)).join(" · ");
    case "filter":
      return config.conditions.length > 0
        ? `筛选 · ${config.conditions.length} 条件`
        : "筛选";
    case "set":
      return `集合 · ${config.operation === "union" ? "并集" : config.operation === "intersection" ? "交集" : "差集"}`;
    case "sort":
      return config.terms.length > 0 ? `排序 · ${config.terms.length} 项` : "排序";
    case "take":
      return `截取 · 前 ${config.count}`;
    case "buy":
      return unitName(units, config.unit_id) ?? "买入";
    case "sell":
      return "卖出";
  }
}

export function nodeMetricLabel(kind: NodeConfig["kind"]): string {
  switch (kind) {
    case "source":
      return "候选";
    case "positions":
      return "持仓数";
    case "buy":
    case "sell":
      return "计划";
    default:
      return "成员";
  }
}

export function resultTone(status: NodeResult["status"]): Tone {
  switch (status) {
    case "succeeded":
      return "success";
    case "running":
      return "info";
    case "waiting":
      return "neutral";
    case "not_computable":
      return "warning";
    case "disabled":
    case "expired":
    case "interrupted":
      return "muted";
    case "read_failed":
    case "blocked":
    case "timed_out":
    case "failed":
      return "danger";
  }
}

export function resultText(status: NodeResult["status"]): string {
  return RESULT_STATUS_LABELS[status];
}

export function runTone(status: Run["status"]): Tone {
  switch (status) {
    case "succeeded":
      return "success";
    case "running":
      return "info";
    case "partial":
      return "warning";
    case "failed":
    case "timed_out":
    case "interrupted":
      return "danger";
  }
}

export function planTone(status: Plan["status"]): Tone {
  switch (status) {
    case "pending":
      return "warning";
    case "authorized":
      return "info";
    case "submitted":
      return "success";
    case "invalid":
      return "muted";
  }
}

export function planText(status: Plan["status"]): string {
  return PLAN_STATUS_LABELS[status];
}

export function orderTone(order: Order): Tone {
  if (order.termination === "rejected" || order.acceptance === "rejected") return "danger";
  if (order.termination === "filled") return "success";
  if (order.termination === "remainder_cancelled") return "muted";
  if (order.acceptance === "unknown" && order.send_state !== "not_sent") return "unknown";
  if (order.termination === "unknown") return "unknown";
  if (order.cancel_state === "requested" || order.cancel_state === "unknown") return "warning";
  if (order.acceptance === "accepted") return "info";
  return "neutral";
}

/**
 * 原单是否还可以申请撤单：未申请过、已发出且尚未终结。执行页与运行台坞共用。
 */
export function canCancelOrder(order: Order): boolean {
  return (
    order.cancel_state === "none" &&
    order.send_state !== "not_sent" &&
    order.acceptance !== "rejected" &&
    order.termination !== "filled" &&
    order.termination !== "rejected" &&
    order.termination !== "remainder_cancelled" &&
    order.termination !== "not_sent"
  );
}

/**
 * 原单单项状态（发送、受理、终结、撤单）的标签色调；未知与可能已发送统一按未知处理。
 */
export function orderStateTone(value: string): Tone {
  if (value === "rejected") return "danger";
  if (value === "unknown" || value === "possibly_sent") return "unknown";
  if (value === "filled" || value === "accepted" || value === "terminal_received" || value === "cancelled") return "success";
  if (value === "requested") return "warning";
  return "neutral";
}

export function reconciliationTone(value: Order["reconciliation"]): Tone {
  return value === "reconciled" ? "success" : value === "needs_evidence" ? "warning" : "info";
}

export function conditionText(operator: Condition["operator"]): string {
  return OPERATOR_LABELS[operator];
}

export function pricingText(pricing: Plan["rule"]["pricing"]): string {
  const base = PRICING_LABELS[pricing.mode];
  if (pricing.mode === "fixed" && pricing.price) return `${base} ${pricing.price}`;
  if (pricing.mode === "bid" || pricing.mode === "ask") return pricing.rank ? `${base} ${pricing.rank}` : base;
  if (pricing.offset_pct && pricing.offset_pct !== "0") return `${base} ${formatNumber(pricing.offset_pct, 2)}%`;
  return base;
}

export function ruleText(plan: Plan): string {
  return `${pricingText(plan.rule.pricing)} · 优先级 ${plan.rule.priority}${plan.rule.confirmation === "auto" ? " · 自动" : " · 人工"}`;
}

export function orderSummary(order: Order): string {
  if (order.termination === "filled") return "已成交";
  if (order.termination === "rejected") return "已拒绝";
  if (order.termination === "remainder_cancelled") return "余量已撤";
  if (order.cancel_state === "requested") return "撤单申请";
  if (order.acceptance === "accepted") return "已受理";
  if (order.send_state === "not_sent") return "未发送";
  if (order.acceptance === "unknown") return "受理未知";
  return "挂单中";
}

export function filledText(order: Order): string {
  return `${formatShares(order.filled_shares)} · ${formatMoney(order.filled_amount)}`;
}

export function nodeResultMap(results: NodeResult[]): Map<string, NodeResult> {
  const map = new Map<string, NodeResult>();
  for (const result of results) if (!map.has(result.node_id)) map.set(result.node_id, result);
  return map;
}
