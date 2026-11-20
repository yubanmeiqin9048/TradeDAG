export type NodeKind = "source" | "holdings" | "filter" | "set" | "sort" | "take" | "buy" | "sell";
export const nodeLabels: Record<NodeKind, string> = { source: "来源", holdings: "持仓读取", filter: "筛选", set: "集合运算", sort: "排序", take: "截取", buy: "买入", sell: "卖出" };
export type FormulaUse = { formula_id: string; output: string; parameters: Record<string, number> | string; period?: string; adjustment?: string; include_current?: boolean; window?: number };
export type Condition = { kind: "formula" | "score" | "rank"; formula?: FormulaUse; sort_node_id?: string; operator: string; value: number };
export type SortTerm = { formula: FormulaUse; direction: string; weight: number };
export type Price = { mode: "book" | "fixed" | "reference"; level?: string; value?: number; reference?: string; offset_percent?: number };
export type NodeConfig = {
  strategy_id?: string; unit_ids?: string[]; count?: number; operation?: string; primary_input?: string | null;
  conditions?: Condition[]; mode?: string; terms?: SortTerm[]; unit_id?: string; price?: Price;
  priority?: number; confirmation?: string; opening_auction?: boolean; closing_auction?: boolean; presubmit?: boolean;
};
export type GraphNode = { node_id: string; kind: NodeKind; position: { x: number; y: number }; enabled?: boolean; config: NodeConfig };
export type GraphEdge = { edge_id: string; source: string; target: string };
export type WorkflowGraph = { nodes: GraphNode[]; edges: GraphEdge[] };
export type Workflow = { workflow_id: string; name: string; revision: number; paused: boolean; submission_enabled: boolean; archived?: boolean; graph?: WorkflowGraph };
export type GraphIssue = { field: string; message: string; node_id?: string; edge_id?: string };

export class WorkflowRequestError extends Error {
  constructor(message: string, public issues: GraphIssue[] = []) { super(message); }
}

export async function workflowRequest(path: string, method = "GET", body?: unknown): Promise<Workflow> {
  const response = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : undefined, body: body ? JSON.stringify(body) : undefined });
  const value = await response.json();
  if (!response.ok) {
    const message = value.current_revision ? `${value.detail} 预期修订 ${value.expected_revision}，当前修订 ${value.current_revision}。` : value.detail || "请求失败，请重试。";
    throw new WorkflowRequestError(message, value.issues?.length ? value.issues : (value.fields || []).map((field: string) => ({ field, message: "请检查此字段或重新载入。", node_id: field.startsWith("graph.nodes.") ? field.split(".")[2] : undefined, edge_id: field.startsWith("graph.edges.") ? field.split(".")[2] : undefined })));
  }
  return value;
}
