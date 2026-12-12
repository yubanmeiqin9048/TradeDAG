/**
 * 工作流图草稿与本地校验。规则与 scheduler/graph.py 的 analyze 一致，用于保存前在画布上就地提示；
 * 后端仍是最终裁决，校验或保存返回的 Problem 按 node_id / edge_id 定位回画布。
 * 与后端不同：收集全部问题而不是在第一处停止；目录可用时校验公式的适用范围与输出选择。
 */
import type { Definition } from "@/api/resources";
import type { components } from "@/api/schema";

type S = components["schemas"];

export type Graph = S["Graph-Input"];
export type DraftNode = S["Node-Input"];
export type NodeConfig = DraftNode["config"];
export type NodeKind = NodeConfig["kind"];
export type Edge = S["Edge"];
export type FormulaUse = S["FormulaUse-Input"];
export type Comparison = S["Comparison"];
export type FormulaCondition = S["FormulaCondition-Input"];
export type InputSpec = S["InputSpec-Input"];
export type TradeRule = S["TradeRule-Input"];

export interface Issue {
  message: string;
  field: string;
  node_id?: string;
  edge_id?: string;
  entry_id?: string;
}

type Context = "candidate" | "position";

interface Step {
  context: Context;
  ranked: boolean;
  scored: boolean;
}

export function newId(prefix: string): string {
  return `${prefix}-${crypto.randomUUID().replace(/-/g, "").slice(0, 10)}`;
}

/** 创建空画布。 */
export function blankGraph(): Graph {
  return { nodes: [], edges: [] };
}

export function defaultInputs(): InputSpec {
  return {
    period: "day",
    adjustment: "none",
    include_in_progress: false,
    window: 120,
  };
}

export function emptyUse(): FormulaUse {
  return {
    formula_id: "",
    outputs: [],
    parameters: {},
    inputs: defaultInputs(),
  };
}

export function defaultComparison(): Comparison {
  return { operator: "gt", threshold: 0, upper: null };
}

export function emptyCondition(): FormulaCondition {
  return { kind: "formula", use: emptyUse(), comparisons: {}, combine: "all" };
}

export function defaultRule(): TradeRule {
  return {
    priority: 1,
    pricing: {
      mode: "previous_close",
      rank: null,
      price: null,
      offset_pct: "0",
    },
    confirmation: "manual",
    opening_auction: false,
    closing_auction: false,
    pre_submit: false,
  };
}

export const ENTRY_DURATIONS = [
  { key: "run_seconds", label: "最长轮次", hint: "从实际接纳本轮起算" },
  { key: "result_seconds", label: "实时结果有效期", hint: "从实时输入的原始采集时点起算" },
  { key: "plan_seconds", label: "计划有效期", hint: "从计划生成起算，输入或轮次较早到期时提前截止" },
] as const;

export function defaultConfig(kind: NodeKind): NodeConfig {
  switch (kind) {
    case "trigger":
      return { kind, name: "手动入口", schedule: {mode:"manual"}, run_seconds: 300, result_seconds: 60, plan_seconds: 60 };
    case "source":
      return { kind, plugin_id: "", strategy_id: "" };
    case "positions":
      return { kind, unit_ids: [] };
    case "filter":
      return {
        kind,
        combine: "all",
        conditions: [emptyCondition()],
      };
    case "set":
      return { kind, operation: "union", primary_node_id: null };
    case "sort":
      return {
        kind,
        method: "single",
        terms: [{ use: emptyUse(), direction: "descending", weight: 1 }],
      };
    case "take":
      return { kind, count: 5 };
    case "buy":
      return { kind, unit_id: "", rule: defaultRule() };
    case "sell":
      return { kind, rule: defaultRule() };
  }
}

export function isTerminal(kind: NodeKind): boolean {
  return kind === "buy" || kind === "sell";
}

export function isStart(kind: NodeKind): boolean {
  return kind === "source" || kind === "positions";
}

/** 批量删除节点及其关联连线，并清掉差集对它们的引用。 */
export function removeNodes(g: Graph, ids: Iterable<string>): Graph {
  const drop = new Set(ids);
  if (drop.size === 0) return g;
  return {
    ...g,
    nodes: g.nodes
      .filter((n) => !drop.has(n.node_id))
      .map((n) =>
        n.config.kind === "set" && n.config.primary_node_id && drop.has(n.config.primary_node_id)
          ? { ...n, config: { ...n.config, primary_node_id: null } }
          : n,
      ),
    edges: g.edges.filter(
      (e) => !drop.has(e.source_node_id) && !drop.has(e.target_node_id),
    ),
  };
}

/** 删除节点及其连线，并清掉差集对它的主输入引用。 */
export function removeNode(g: Graph, id: string): Graph {
  return removeNodes(g, [id]);
}

/** 沿出边收集从指定节点出发的整条下游分支（包含起点自身）。 */
export function downstreamNodes(g: Pick<Graph, "nodes" | "edges">, startId: string): string[] {
  const exists = new Set(g.nodes.map((n) => n.node_id));
  if (!exists.has(startId)) return [];
  const out = new Map<string, string[]>();
  for (const e of g.edges) {
    if (!exists.has(e.source_node_id) || !exists.has(e.target_node_id)) continue;
    const list = out.get(e.source_node_id) ?? [];
    list.push(e.target_node_id);
    out.set(e.source_node_id, list);
  }
  const visited = new Set<string>([startId]);
  const queue = [startId];
  while (queue.length > 0) {
    const cur = queue.shift()!;
    for (const next of out.get(cur) ?? []) {
      if (!visited.has(next)) {
        visited.add(next);
        queue.push(next);
      }
    }
  }
  return [...visited];
}

const SNAP_GRID = 8;
const PLACE_NODE_W = 172;
const PLACE_NODE_H = 56;
const snapCoord = (v: number) => Math.round(v / SNAP_GRID) * SNAP_GRID;

/** 为新节点找一个不与现有节点重叠的落位坐标（按 8px 网格对齐）。 */
export function placeNewNode(
  nodes: ReadonlyArray<Pick<DraftNode, "x" | "y">>,
  preferred: { x: number; y: number },
  stepX = 32,
  stepY = 88,
): { x: number; y: number } {
  let x = snapCoord(preferred.x);
  let y = snapCoord(preferred.y);
  const collides = (cx: number, cy: number) =>
    nodes.some((n) => Math.abs(n.x - cx) < PLACE_NODE_W - 12 && Math.abs(n.y - cy) < PLACE_NODE_H - 8);
  let guard = 0;
  while (collides(x, y) && guard < 40) {
    x = snapCoord(x + stepX);
    y = snapCoord(y + stepY);
    guard++;
  }
  return { x, y };
}

/** 为某上游节点的新下游分支计算落位：默认在其右侧，若已有下游则向下顺延一行。 */
export function placeBranchChild(g: Pick<Graph, "nodes" | "edges">, sourceId: string): { x: number; y: number } {
  const source = g.nodes.find((n) => n.node_id === sourceId);
  if (!source) return placeNewNode(g.nodes, { x: 248, y: 48 });
  const children = g.edges
    .filter((e) => e.source_node_id === sourceId)
    .map((e) => g.nodes.find((n) => n.node_id === e.target_node_id))
    .filter((n): n is DraftNode => !!n);
  const preferred =
    children.length > 0
      ? { x: Math.max(source.x + 224, ...children.map((c) => c.x)), y: Math.max(...children.map((c) => c.y)) + 88 }
      : { x: source.x + 224, y: source.y };
  return placeNewNode(g.nodes, preferred, 0, 88);
}

/**
 * 克隆一组节点及其之间的全部内部连线，生成新 ID 并按偏移量错位落位。
 * 若指定 connectParentsOf，则同时把该起点节点来自未选中上游的入边复制到新副本上，便于一键克隆分支。
 */
export function cloneSubgraph(
  g: Graph,
  nodeIds: Iterable<string>,
  offset: { dx: number; dy: number },
  opts?: { connectParentsOf?: string },
): { graph: Graph; newIds: string[] } {
  const picked = new Set(nodeIds);
  const sourceNodes = g.nodes.filter((n) => picked.has(n.node_id));
  if (sourceNodes.length === 0) return { graph: g, newIds: [] };

  const idMap = new Map<string, string>();
  for (const n of sourceNodes) idMap.set(n.node_id, newId("n"));

  const clonedNodes: DraftNode[] = sourceNodes.map((n) => {
    const config = structuredClone(n.config);
    if (config.kind === "trigger") {
      config.name = `${config.name} 副本`;
    } else if (config.kind === "set" && config.primary_node_id) {
      config.primary_node_id = idMap.get(config.primary_node_id) ?? null;
    }
    return {
      ...n,
      node_id: idMap.get(n.node_id)!,
      x: snapCoord(n.x + offset.dx),
      y: snapCoord(n.y + offset.dy),
      config,
    };
  });

  const clonedEdges: Edge[] = g.edges
    .filter((e) => idMap.has(e.source_node_id) && idMap.has(e.target_node_id))
    .map((e) => ({
      ...e,
      edge_id: newId("e"),
      source_node_id: idMap.get(e.source_node_id)!,
      target_node_id: idMap.get(e.target_node_id)!,
    }));

  if (opts?.connectParentsOf && idMap.has(opts.connectParentsOf)) {
    const newRootId = idMap.get(opts.connectParentsOf)!;
    for (const e of g.edges) {
      if (e.target_node_id === opts.connectParentsOf && !idMap.has(e.source_node_id)) {
        clonedEdges.push({
          ...e,
          edge_id: newId("e"),
          target_node_id: newRootId,
        });
      }
    }
  }

  return {
    graph: {
      ...g,
      nodes: [...g.nodes, ...clonedNodes],
      edges: [...g.edges, ...clonedEdges],
    },
    newIds: clonedNodes.map((n) => n.node_id),
  };
}

/** 删除连线；若目标是差集且主输入正是这条线的起点，一并清空。 */
export function removeEdge(g: Graph, edgeId: string): Graph {
  const e = g.edges.find((x) => x.edge_id === edgeId);
  if (!e) return g;
  return {
    ...g,
    nodes: g.nodes.map((n) =>
      n.node_id === e.target_node_id &&
      n.config.kind === "set" &&
      n.config.primary_node_id === e.source_node_id
        ? { ...n, config: { ...n.config, primary_node_id: null } }
        : n,
    ),
    edges: g.edges.filter((x) => x.edge_id !== edgeId),
  };
}

export function connectionKind(source: NodeKind, target: NodeKind): Edge["kind"] | undefined {
  if (source === "trigger") return isStart(target) ? "start" : undefined;
  if (!isTerminal(source) && target !== "trigger" && !isStart(target)) return "data";
}

/** 选中入口的启动连线确定起点，后续只沿有效数据连线计算覆盖范围。 */
export function reachableNodes(g: Pick<Graph, "edges" | "nodes">, entries: string[]): Set<string> {
  const kinds = new Map(g.nodes.map(n => [n.node_id, n.config.kind]));
  const triggers = new Set(entries.filter(id => kinds.get(id) === "trigger"));
  const reachable = new Set(triggers);
  const children = new Map<string, string[]>();
  for (const edge of g.edges) {
    const source = kinds.get(edge.source_node_id);
    const target = kinds.get(edge.target_node_id);
    if (!source || !target || connectionKind(source, target) !== edge.kind) continue;
    if (edge.kind === "start") {
      if (triggers.has(edge.source_node_id)) reachable.add(edge.target_node_id);
      continue;
    }
    const next = children.get(edge.source_node_id) ?? [];
    next.push(edge.target_node_id);
    children.set(edge.source_node_id, next);
  }
  for (const id of reachable) {
    for (const child of children.get(id) ?? []) reachable.add(child);
  }
  return reachable;
}

const finite = (v: unknown) => typeof v === "number" && Number.isFinite(v);
const decimal = (v: unknown): number | null => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : NaN;
};
type FormulaCatalogEntry = Pick<Definition, "formula_id" | "outputs">;

function formulaUseIssue(
  use: FormulaUse,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
  kind: "filter" | "sort",
): string | null {
  if (!use.formula_id.trim()) return kind === "filter" ? "须选择公式" : "须选择公式与输出";
  const outputCount = formulas.get(use.formula_id)?.outputs.length;
  if (outputCount === 0) {
    if (kind === "sort") return "仅筛选公式不能用于排序";
    if (use.outputs.length > 0) return "仅筛选公式不选择命名输出";
  }
  // 未加载到定义时，仅判断引用结构；由后端确认空输出是否适用于所选公式。
  const outputsRequired = kind === "sort" || (outputCount ?? 0) > 0;
  if (
    (outputsRequired && use.outputs.length === 0) ||
    use.outputs.some((name) => !name.trim()) ||
    new Set(use.outputs).size !== use.outputs.length
  ) {
    return "须选择公式与输出";
  }
  return null;
}

function configIssues(n: DraftNode, prev: Step, out: Issue[], formulas: ReadonlyMap<string, FormulaCatalogEntry>) {
  const c = n.config;
  const at = (message: string, field: string) =>
    out.push({ message, field, node_id: n.node_id });
  if (c.kind === "filter") {
    if (!c.conditions.length) at("至少需要一个条件", "conditions");
    for (const cond of c.conditions) {
      if (cond.kind === "scalar") {
        if ((cond.value === "score" && !prev.scored) || (cond.value === "rank" && !prev.ranked)) {
          at("须有本路径可用的排序依据", "value");
        }
      } else {
        const useIssue = formulaUseIssue(cond.use, formulas, "filter");
        if (useIssue) at(useIssue, "use");
        const names = Object.keys(cond.comparisons);
        if (names.length !== cond.use.outputs.length || names.some((name) => !cond.use.outputs.includes(name))) {
          at("每个选定输出必须且只能配置一条比较规则", "comparisons");
        }
        if (!useIssue && cond.use.outputs.length === 0 && cond.combine !== "all") {
          at("仅筛选公式无需组合输出", "combine");
        }
      }
      const comparisons = cond.kind === "formula" ? Object.values(cond.comparisons) : [cond.comparison];
      for (const comparison of comparisons) {
        const upper = comparison.upper ?? null;
        if (
          !finite(comparison.threshold) ||
          (comparison.operator === "between" &&
            (upper === null || !finite(upper) || upper < comparison.threshold)) ||
          (comparison.operator !== "between" && upper !== null)
        ) {
          at("阈值或闭区间无效", "comparisons");
        }
      }
    }
  } else if (c.kind === "sort") {
    if (
      !c.terms.length ||
      (c.method === "single" && c.terms.length !== 1) ||
      c.terms.some((t) => !finite(t.weight) || t.weight < 0) ||
      !c.terms.some((t) => t.weight > 0)
    ) {
      at("排序项、方向或权重无效", "terms");
    }
    for (const useIssue of new Set(c.terms.map((t) => formulaUseIssue(t.use, formulas, "sort")))) {
      if (useIssue) at(useIssue, "terms");
    }
    if (c.terms.some((t) => t.use.outputs.length > 1)) at("每个排序项须选择一个输出", "terms");
  } else if (c.kind === "take") {
    if (!Number.isInteger(c.count) || c.count < 0)
      at("截取数量不能为负", "count");
  } else if (c.kind === "buy" || c.kind === "sell") {
    if (
      (c.kind === "buy" &&
        (prev.context !== "candidate" || !c.unit_id.trim())) ||
      (c.kind === "sell" && prev.context !== "position")
    ) {
      at("买入须选单元并输入候选，卖出须输入持仓", "edges");
    }
    const r = c.rule;
    const p = r.pricing;
    const rank = p.rank ?? null;
    const price = decimal(p.price);
    const offset = decimal(p.offset_pct) ?? 0;
    if (p.mode === "bid" || p.mode === "ask") {
      if (
        rank === null ||
        ![1, 2, 3, 4, 5].includes(rank) ||
        price !== null ||
        offset !== 0 ||
        r.pre_submit ||
        r.opening_auction ||
        r.closing_auction
      ) {
        at("盘口定价仅限连续竞价有效档位", "pricing");
      }
    } else if (p.mode === "fixed") {
      if (
        rank !== null ||
        price === null ||
        !Number.isFinite(price) ||
        price <= 0 ||
        offset !== 0
      ) {
        at("固定价格须为正且无档位或偏移", "pricing");
      }
    } else if (
      rank !== null ||
      price !== null ||
      !Number.isFinite(offset) ||
      offset <= -100
    ) {
      at("参考量偏移无效", "pricing");
    }
  }
}

const LUNCH_START = 11 * 3600 + 30 * 60;
const LUNCH_END = 13 * 3600;

function clockSeconds(clock: string) {
  const [hour, minute, second] = clock.split(":").map(Number);
  return hour * 3600 + minute * 60 + second;
}

function hasTradingSlot(start: string, end: string, interval: number) {
  const first = clockSeconds(start);
  if (first < LUNCH_START || first >= LUNCH_END) return first < clockSeconds(end);
  const afterLunch = first + Math.ceil((LUNCH_END - first) / interval) * interval;
  return afterLunch < clockSeconds(end);
}

/** 返回全部问题；空数组表示本地校验通过。 */
export function validate(g: Graph, formulas: readonly FormulaCatalogEntry[] = []): Issue[] {
  const out: Issue[] = [];
  const byFormula = new Map(formulas.map((formula) => [formula.formula_id, formula]));

  const nodes = new Map<string, DraftNode>();
  for (const n of g.nodes) {
    if (!n.node_id.trim() || nodes.has(n.node_id)) {
      out.push({
        message: "节点标识为空或重复",
        field: "node_id",
        node_id: n.node_id,
      });
      continue;
    }
    if (!finite(n.x) || !finite(n.y)) {
      out.push({
        message: "画布坐标必须是有限数值",
        field: finite(n.x) ? "y" : "x",
        node_id: n.node_id,
      });
    }
    nodes.set(n.node_id, n);
  }
  const parents = new Map<string, string[]>(
    [...nodes.keys()].map((k) => [k, []]),
  );
  const children = new Map<string, string[]>(
    [...nodes.keys()].map((k) => [k, []]),
  );
  const seen = new Set<string>();
  for (const e of g.edges) {
    const a = e.source_node_id;
    const b = e.target_node_id;
    const src = nodes.get(a);
    if (
      !e.edge_id.trim() ||
      seen.has(e.edge_id) ||
      !src ||
      !nodes.has(b) ||
      parents.get(b)!.includes(a) ||
      isTerminal(src.config.kind)
    ) {
      out.push({
        message: "无效、重复连线或交易节点非终点",
        field: "edges",
        edge_id: e.edge_id,
      });
      continue;
    }
    seen.add(e.edge_id);
    if (connectionKind(src.config.kind, nodes.get(b)!.config.kind) !== e.kind) {
      out.push({ message: "启动连线须由入口指向来源或持仓，后续路径使用数据连线", field: "edges", edge_id: e.edge_id });
      continue;
    }
    if (e.kind === "start") {
      if (g.edges.some(other => other !== e && other.source_node_id === a && other.target_node_id === b)) {
        out.push({ message: "重复的启动连线", field: "edges", edge_id: e.edge_id });
      }
      continue;
    }
    parents.get(b)!.push(a);
    children.get(a)!.push(b);
  }
  const degree = new Map([...parents].map(([k, v]) => [k, v.length]));
  const queue = [...nodes.keys()].filter((k) => !degree.get(k));
  const steps = new Map<string, Step>();
  while (queue.length) {
    const k = queue.shift()!;
    const n = nodes.get(k)!;
    const c = n.config;
    const ins = parents.get(k)!;
    const at = (message: string, field: string) =>
      out.push({ message, field, node_id: k });
    let step: Step = { context: "candidate", ranked: false, scored: false };
    if (c.kind === "trigger") {
      if (!c.name.trim()) at("须填写入口名称", "name");
      for (const { key, label } of ENTRY_DURATIONS) {
        if (!Number.isSafeInteger(c[key]) || c[key] <= 0) at(`${label}须为正整数秒`, key);
      }
      if (!n.enabled) at("请通过暂停控制停用入口", "enabled");
      const schedule = c.schedule;
      if (schedule.mode === "daily") {
        const second = clockSeconds(schedule.at);
        if (!schedule.at) at("请填写每日指定时刻", "schedule");
        else if (second >= LUNCH_START && second < LUNCH_END) at("每日指定时刻不能在午休内", "schedule");
      }
      if (schedule.mode === "interval") {
        if (!Number.isSafeInteger(schedule.seconds) || schedule.seconds < 1) at("间隔须为正整数秒", "schedule");
        const windows = [...schedule.windows].sort((a,b) => a.start.localeCompare(b.start));
        if (!windows.length) at("至少填写一个窗口", "schedule");
        else if (schedule.seconds > 0 && windows.every(w => w.start && w.end > w.start) &&
          !windows.some(w => hasTradingSlot(w.start, w.end, schedule.seconds))) {
          at("调度规则须有午休以外的预定时刻", "schedule");
        }
        windows.forEach((w,i) => {
          if (!w.start || !w.end || w.end <= w.start) at("窗口结束时间须晚于开始时间", "schedule");
          if (i > 0 && w.start < windows[i-1].end) at("同一入口的窗口不能重叠", "schedule");
        });
      }
      if (!g.edges.some(e => e.kind === "start" && e.source_node_id === k)) at("入口须连接来源或持仓起点", "edges");
      const covered = reachableNodes(g, [k]);
      for (const edge of g.edges) {
        if (edge.kind === "data" && covered.has(edge.target_node_id) && !covered.has(edge.source_node_id)) {
          out.push({
            message: `入口 ${c.name} 缺少来自 ${edge.source_node_id} 的输入`,
            field: "edges",
            entry_id: k,
            node_id: edge.target_node_id,
            edge_id: edge.edge_id,
          });
        }
      }
    } else if (c.kind === "source" || c.kind === "positions") {
      if (ins.length) at("起点不能有输入", "edges");
      if (c.kind === "source") {
        if (!c.plugin_id.trim() || !c.strategy_id.trim()) at("须选择来源策略", "source");
      } else {
        step = { ...step, context: "position" };
        const ids = c.unit_ids;
        if (
          !ids.length ||
          new Set(ids).size !== ids.length ||
          ids.some((u) => !u.trim())
        ) {
          at("须明确选择不同的交易单元", "unit_ids");
        }
      }
    } else if (c.kind === "set") {
      const ctx = new Set(ins.map((i) => steps.get(i)!.context));
      if (ins.length < 2 || ctx.size !== 1)
        at("集合运算须有多个同类型输入", "edges");
      const primary = c.primary_node_id ?? null;
      if (
        (c.operation === "difference" &&
          (primary === null || !ins.includes(primary))) ||
        (c.operation !== "difference" && primary !== null)
      ) {
        at("差集须指定主输入，其他运算无需指定", "primary_node_id");
      }
      if (ins.length) step = { ...step, context: steps.get(ins[0])!.context };
    } else {
      if (ins.length !== 1) at("节点须有且仅有一个输入", "edges");
      const prev = ins.length ? steps.get(ins[0])! : step;
      step = { ...prev };
      configIssues(n, prev, out, byFormula);
      if (c.kind === "sort")
        step = { ...step, ranked: true, scored: c.method !== "lexicographic" };
    }
    steps.set(k, step);
    for (const child of children.get(k)!) {
      degree.set(child, degree.get(child)! - 1);
      if (!degree.get(child)) queue.push(child);
    }
  }
  for (const k of nodes.keys()) {
    if (!steps.has(k))
      out.push({ message: "图中不能有循环", field: "edges", node_id: k });
  }
  return out;
}

const LAYOUT_X0 = 248;
const LAYOUT_Y0 = 48;
const LAYOUT_COL_GAP = 224;
const LAYOUT_ROW_GAP = 88;
const LAYOUT_GRID = 8;

function snapGrid(value: number): number {
  return Math.round(value / LAYOUT_GRID) * LAYOUT_GRID;
}

function baseStageColumn(kind: NodeKind): number {
  if (kind === "trigger") return 0;
  if (isStart(kind)) return 1;
  if (isTerminal(kind)) return 3;
  return 2;
}

/**
 * DAG 拓扑分层一键自动排版：
 * - 按 `trigger (0)` → `source / positions (1)` → 中间处理链路 `(2..k)` → `buy / sell (末列)` 从左到右分层；
 * - 同列节点按上游父节点纵向重心排序，减少连线交叉，并统一对齐 8px 画布网格。
 */
export function autoLayoutGraph(g: Graph): Graph {
  if (g.nodes.length === 0) return g;

  const byId = new Map(g.nodes.map((n) => [n.node_id, n]));
  const incoming = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));
  const outgoing = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));

  for (const e of g.edges) {
    if (!byId.has(e.source_node_id) || !byId.has(e.target_node_id) || e.source_node_id === e.target_node_id) {
      continue;
    }
    incoming.get(e.target_node_id)!.push(e.source_node_id);
    outgoing.get(e.source_node_id)!.push(e.target_node_id);
  }

  const indeg = new Map([...incoming].map(([id, parents]) => [id, parents.length]));
  const queue = g.nodes.filter((n) => (indeg.get(n.node_id) ?? 0) === 0).map((n) => n.node_id);
  const depth = new Map<string, number>();

  for (const n of g.nodes) {
    depth.set(n.node_id, baseStageColumn(n.config.kind));
  }

  const visited = new Set<string>();
  while (queue.length > 0) {
    const id = queue.shift()!;
    visited.add(id);
    const d = depth.get(id) ?? 0;
    for (const childId of outgoing.get(id) ?? []) {
      const child = byId.get(childId)!;
      const nextDepth = Math.max(depth.get(childId) ?? 0, d + 1, baseStageColumn(child.config.kind));
      depth.set(childId, nextDepth);
      const nextIndeg = (indeg.get(childId) ?? 1) - 1;
      indeg.set(childId, nextIndeg);
      if (nextIndeg === 0) queue.push(childId);
    }
  }

  // 若草稿中暂时存在环，未入队节点按语义基础列兜底
  for (const n of g.nodes) {
    if (!visited.has(n.node_id) && !depth.has(n.node_id)) {
      depth.set(n.node_id, baseStageColumn(n.config.kind));
    }
  }

  // 将所有终点（buy/sell）统一对齐到最右侧或各自上游 + 1 的整洁收尾列
  const maxNonTerminal = Math.max(
    1,
    ...g.nodes.filter((n) => !isTerminal(n.config.kind)).map((n) => depth.get(n.node_id) ?? 0),
  );
  for (const n of g.nodes) {
    if (isTerminal(n.config.kind)) {
      const parents = incoming.get(n.node_id) ?? [];
      const parentMax = parents.length > 0 ? Math.max(...parents.map((p) => depth.get(p) ?? 1)) : maxNonTerminal;
      depth.set(n.node_id, Math.max(parentMax + 1, maxNonTerminal + 1));
    }
  }

  // 压缩空列编号为连续 0..C-1
  const uniqueCols = [...new Set(depth.values())].sort((a, b) => a - b);
  const colIndex = new Map(uniqueCols.map((c, idx) => [c, idx]));

  const columns = new Map<number, DraftNode[]>();
  for (const n of g.nodes) {
    const col = colIndex.get(depth.get(n.node_id) ?? 0) ?? 0;
    const list = columns.get(col) ?? [];
    list.push(n);
    columns.set(col, list);
  }

  const assignedY = new Map<string, number>();
  const assignedX = new Map<string, number>();

  for (const col of [...columns.keys()].sort((a, b) => a - b)) {
    const bucket = columns.get(col)!;
    bucket.sort((a, b) => {
      const pa = (incoming.get(a.node_id) ?? []).map((id) => assignedY.get(id)).filter((v): v is number => v !== undefined);
      const pb = (incoming.get(b.node_id) ?? []).map((id) => assignedY.get(id)).filter((v): v is number => v !== undefined);
      const baryA = pa.length > 0 ? pa.reduce((s, v) => s + v, 0) / pa.length : a.y;
      const baryB = pb.length > 0 ? pb.reduce((s, v) => s + v, 0) / pb.length : b.y;
      if (baryA !== baryB) return baryA - baryB;
      return a.y - b.y || a.x - b.x;
    });

    bucket.forEach((n, row) => {
      assignedX.set(n.node_id, snapGrid(LAYOUT_X0 + col * LAYOUT_COL_GAP));
      assignedY.set(n.node_id, snapGrid(LAYOUT_Y0 + row * LAYOUT_ROW_GAP));
    });
  }

  return {
    ...g,
    nodes: g.nodes.map((n) => ({
      ...n,
      x: assignedX.get(n.node_id) ?? n.x,
      y: assignedY.get(n.node_id) ?? n.y,
    })),
  };
}
