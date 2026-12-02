/**
 * 工作流图草稿与本地校验。规则与 scheduler/graph.py 一致，用于保存前在画布上就地提示；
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
  trigger_id?: string;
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

/** 空图；运行来源是显式入口节点。 */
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

export function defaultConfig(kind: NodeKind): NodeConfig {
  switch (kind) {
    case "trigger":
      return { kind, trigger_id: newId("trigger"), name: "新入口" };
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
  return kind === "trigger" || kind === "source" || kind === "positions";
}

/** 画布只允许入口启动起点，其余非终点节点使用数据连线。 */
export function canConnectKind(source: NodeKind, target: NodeKind): boolean {
  if (source === "trigger") return target === "source" || target === "positions";
  return !isStart(target) && !isTerminal(source);
}

/** 触发入口的连接表达启动关系；其他允许的连接表达数据依赖。 */
export function edgeKind(source: NodeKind): Edge["kind"] {
  return source === "trigger" ? "launch" : "data";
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
  const nodes = new Map<string, DraftNode>();
  const triggerIds = new Set<string>();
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
    if (n.config.kind === "trigger") {
      if (
        !n.config.trigger_id.trim() ||
        triggerIds.has(n.config.trigger_id) ||
        !n.config.name.trim()
      ) {
        out.push({
          message: "入口身份须非空且唯一，名称不能为空",
          field: "trigger_id",
          node_id: n.node_id,
          trigger_id: n.config.trigger_id,
        });
      }
      triggerIds.add(n.config.trigger_id);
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
  const pairs = new Set<string>();
  const launches = new Map<string, string[]>();
  for (const e of g.edges) {
    const a = e.source_node_id;
    const b = e.target_node_id;
    const src = nodes.get(a);
    const target = nodes.get(b);
    const pair = `${a}\0${b}`;
    if (
      !e.edge_id.trim() ||
      seen.has(e.edge_id) ||
      !src ||
      !target ||
      pairs.has(pair)
    ) {
      out.push({
        message: "无效、重复连线或交易节点非终点",
        field: "edges",
        edge_id: e.edge_id,
      });
      continue;
    }
    pairs.add(pair);
    if (e.kind === "launch") {
      if (
        src.config.kind !== "trigger" ||
        (target.config.kind !== "source" && target.config.kind !== "positions")
      ) {
        out.push({
          message: "启动连线只能从触发入口指向一个或多个来源/持仓起点",
          field: "edges",
          edge_id: e.edge_id,
          trigger_id: src.config.kind === "trigger" ? src.config.trigger_id : undefined,
        });
      } else {
        const list = launches.get(a) ?? [];
        if (list.includes(b)) {
          out.push({ message: "同一起点不能被同一入口重复启动", field: "edges", edge_id: e.edge_id });
        } else {
          list.push(b);
          launches.set(a, list);
        }
      }
      seen.add(e.edge_id);
      continue;
    }
    if (src.config.kind === "trigger" || target.config.kind === "trigger") {
      out.push({
        message: "触发入口只使用启动连线",
        field: "edges",
        edge_id: e.edge_id,
      });
      seen.add(e.edge_id);
      continue;
    }
    if (isTerminal(src.config.kind)) {
      out.push({
        message: "无效、重复连线或交易节点非终点",
        field: "edges",
        edge_id: e.edge_id,
      });
      seen.add(e.edge_id);
      continue;
    }
    parents.get(b)!.push(a);
    children.get(a)!.push(b);
    seen.add(e.edge_id);
  }
  for (const n of g.nodes) {
    if (n.config.kind === "trigger" && !launches.get(n.node_id)?.length) {
      out.push({
        message: "触发入口须连接至少一个来源或持仓起点",
        field: "edges",
        node_id: n.node_id,
        trigger_id: n.config.trigger_id,
      });
    }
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
      if (ins.length) at("触发入口不能接收数据输入", "edges");
    } else if (c.kind === "source" || c.kind === "positions") {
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
  const dataEdge = new Map(g.edges.filter((e) => e.kind === "data").map((e) => [`${e.source_node_id}\0${e.target_node_id}`, e.edge_id]));
  for (const trigger of g.nodes.filter((n) => n.config.kind === "trigger")) {
    const reached = new Set<string>([trigger.node_id]);
    const queue = [...(launches.get(trigger.node_id) ?? [])];
    while (queue.length) {
      const id = queue.shift()!;
      if (reached.has(id)) continue;
      reached.add(id);
      queue.push(...(children.get(id) ?? []));
    }
    for (const id of steps.keys()) {
      const n = nodes.get(id)!;
      if (!reached.has(id) || n.config.kind === "source" || n.config.kind === "positions") continue;
      const missing = parents.get(id)?.find((parent) => !reached.has(parent));
      if (missing) {
        out.push({
          message: "汇合节点缺少本入口覆盖的必需输入",
          field: "edges",
          node_id: id,
          edge_id: dataEdge.get(`${missing}\0${id}`),
          trigger_id: trigger.config.kind === "trigger" ? trigger.config.trigger_id : undefined,
        });
      }
    }
  }
  return out;
}
