/**
 * 工作流图草稿与本地校验。规则与 scheduler/graph.py 的 analyze 一致，用于保存前在画布上就地提示；
 * 后端仍是最终裁决，校验或保存返回的 Problem 按 node_id / edge_id 定位回画布。
 * 与后端不同：收集全部问题而不是在第一处停止；另加“须选择公式与输出”的前端检查。
 */
import type { components } from "@/api/schema";

type S = components["schemas"];

export type Graph = S["Graph-Input"];
export type DraftNode = S["Node-Input"];
export type NodeConfig = DraftNode["config"];
export type NodeKind = NodeConfig["kind"];
export type Edge = S["Edge"];
export type FormulaUse = S["FormulaUse"];
export type Comparison = S["Comparison"];
export type FormulaCondition = S["FormulaCondition"];
export type InputSpec = S["InputSpec"];
export type TradeRule = S["TradeRule-Input"];

export interface Issue {
  message: string;
  field: string;
  node_id?: string;
  edge_id?: string;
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

/** 空图，调度与期限取后端默认值。 */
export function blankGraph(): Graph {
  return {
    nodes: [],
    edges: [],
    windows: [],
    interval_seconds: null,
    daily_times: [],
    run_seconds: 300,
    result_seconds: 60,
    plan_seconds: 60,
  };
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

export function defaultConfig(kind: NodeKind): NodeConfig {
  switch (kind) {
    case "source":
      return { kind, strategy_id: "" };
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

/** 删除节点及其连线，并清掉差集对它的主输入引用。 */
export function removeNode(g: Graph, id: string): Graph {
  return {
    ...g,
    nodes: g.nodes
      .filter((n) => n.node_id !== id)
      .map((n) =>
        n.config.kind === "set" && n.config.primary_node_id === id
          ? { ...n, config: { ...n.config, primary_node_id: null } }
          : n,
      ),
    edges: g.edges.filter(
      (e) => e.source_node_id !== id && e.target_node_id !== id,
    ),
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

const TIME = /^(\d{2}):(\d{2})(?::(\d{2}))?$/;

/** 北京时间整秒，规整为 HH:MM:SS；不合法返回 null。 */
export function normTime(t: string): string | null {
  const m = TIME.exec(t);
  if (!m) return null;
  const [h, mi, s] = [Number(m[1]), Number(m[2]), Number(m[3] ?? 0)];
  if (h > 23 || mi > 59 || s > 59) return null;
  return `${m[1]}:${m[2]}:${m[3] ?? "00"}`;
}

const finite = (v: unknown) => typeof v === "number" && Number.isFinite(v);
const decimal = (v: unknown): number | null => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : NaN;
};
const useMissing = (u: FormulaUse) => {
  const outputs = u.outputs;
  return (
    !u.formula_id.trim() ||
    !outputs.length ||
    outputs.some((o) => !o.trim()) ||
    new Set(outputs).size !== outputs.length
  );
};

function scheduleIssues(g: Graph, out: Issue[]) {
  const run = g.run_seconds ?? 300;
  const result = g.result_seconds ?? 60;
  const plan = g.plan_seconds ?? 60;
  if (Math.min(run, result, plan) <= 0)
    out.push({ message: "期限须为正秒数", field: "deadline" });
  const raw = g.windows ?? [];
  const windows = raw.map((w) => ({
    start: normTime(w.start),
    end: normTime(w.end),
  }));
  if (windows.some((w) => !w.start || !w.end)) {
    out.push({ message: "窗口须为北京时间的整秒", field: "windows" });
    return;
  }
  const sorted = (windows as { start: string; end: string }[])
    .slice()
    .sort((a, b) => a.start.localeCompare(b.start));
  if (
    sorted.some((w) => w.start >= w.end) ||
    sorted.some((w, i) => i > 0 && sorted[i - 1].end > w.start)
  ) {
    out.push({ message: "北京时间窗口须递增且不重叠", field: "windows" });
  }
  const interval = g.interval_seconds ?? null;
  const daily = g.daily_times ?? [];
  if (interval !== null && (interval <= 0 || daily.length)) {
    out.push({
      message: "固定间隔须为正，且不能与每日时刻并用",
      field: "interval_seconds",
    });
  }
  if ((interval || daily.length) && !sorted.length)
    out.push({ message: "自动触发须配置窗口", field: "windows" });
  const times = daily.map(normTime);
  if (
    new Set(times).size !== times.length ||
    times.some((t) => !t || !sorted.some((w) => w.start <= t && t < w.end))
  ) {
    out.push({ message: "每日时刻须唯一且在窗口内", field: "daily_times" });
  }
}

function configIssues(n: DraftNode, prev: Step, out: Issue[]) {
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
        if (useMissing(cond.use)) at("须选择公式与输出", "use");
        const names = Object.keys(cond.comparisons);
        if (names.length !== cond.use.outputs.length || names.some((name) => !cond.use.outputs.includes(name))) {
          at("每个选定输出必须且只能配置一条比较规则", "comparisons");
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
    if (c.terms.some((t) => useMissing(t.use))) at("须选择公式与输出", "terms");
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

/** 返回全部问题；空数组表示本地校验通过。 */
export function validate(g: Graph): Issue[] {
  const out: Issue[] = [];
  scheduleIssues(g, out);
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
    parents.get(b)!.push(a);
    children.get(a)!.push(b);
    seen.add(e.edge_id);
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
    if (c.kind === "source" || c.kind === "positions") {
      if (ins.length) at("起点不能有输入", "edges");
      if (c.kind === "source") {
        if (!c.strategy_id.trim()) at("须选择来源策略", "source");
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
      configIssues(n, prev, out);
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
