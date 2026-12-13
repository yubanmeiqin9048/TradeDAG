/**
 * 工作流图连线语义优化（纯前端草稿变换）：
 * 1. 全局前缀公共子表达式消除（CSE）：合并同源、同配置且不影响入口覆盖范围的重复前置节点；
 * 2. 筛选区域谓词蕴含与最小树重建：在连续的「全部满足」筛选子树内，用区间代数识别同公式条件的包含关系
 *    （如 `10日涨幅 >= -5%` 蕴含 `10日涨幅 >= -10%`），消除冗余条件、按包含偏序串联复用，
 *    并对多条分支共享的公共筛选条件自动抽取共享上游筛选节点；
 * 3. 保留交易终点（买入/卖出）、触发入口、禁用节点及不可交换的排序/截取语义边界，优化后接自动排版。
 */
import {
  autoLayoutGraph,
  constantOperand,
  newId,
  type Comparison,
  type DraftNode,
  type Edge,
  type FormulaCondition,
  type FormulaUse,
  type Graph,
  type NodeConfig,
  type ScalarOperand,
} from "./graph";

type RouteConfig = Extract<NodeConfig, { kind: "route" }>;
type RouteRule = RouteConfig["rules"][number];
type ConditionGroup = RouteRule["condition"];
type ConditionNode = ConditionGroup["items"][number];
type RouteCondition = Exclude<ConditionNode, { kind: "group" }>;

export interface OptimizeWiringResult {
  graph: Graph;
  changed: boolean;
  /** 合并或消除的节点数（净减少值，可能为 0 或负数如抽取了共享筛选节点）。 */
  nodesRemoved: number;
  /** 新抽取的共享中间筛选节点数。 */
  sharedFiltersCreated: number;
  /** 消除的重复或冗余筛选条件数。 */
  conditionsReduced: number;
  /** 重新连接或合并的连线数。 */
  edgesChanged: number;
}

/** 稳定 JSON 序列化：按对象键排序，规避字段顺序与 -0 差异。 */
function canonicalJson(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "number") return Object.is(value, -0) ? "0" : JSON.stringify(value);
  if (typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, v]) => v !== undefined)
    .sort(([a], [b]) => a.localeCompare(b));
  return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonicalJson(v)}`).join(",")}}`;
}

function canonicalUseBase(use: FormulaUse): string {
  return canonicalJson({
    formula_id: use.formula_id,
    inputs: use.inputs,
    parameters: use.parameters,
  });
}

function canonicalConditionNode(c: ConditionNode): string {
  if (c.kind === "group") {
    return canonicalJson({
      kind: "group",
      combine: c.combine,
      items: c.items.map(canonicalConditionNode),
    });
  }
  if (c.kind !== "formula") return canonicalJson(c);
  return canonicalJson({
    kind: "formula",
    combine: c.combine,
    use: {
      formula_id: c.use.formula_id,
      inputs: c.use.inputs,
      outputs: c.use.outputs,
      parameters: c.use.parameters,
    },
    comparisons: c.comparisons,
  });
}

function evaluationOrder(path: RouteConfig[]): string {
  const steps: Array<{ operand: string; domain: NumericDomain }> = [];
  for (const config of path) {
    for (const item of config.rules[0]!.condition.items) {
      if ((item.kind !== "formula" && item.kind !== "compare") || (item.kind === "formula" && item.use.outputs.length > 1)) {
        return canonicalJson(path);
      }
      const operand = canonicalJson(item.kind === "formula" ? item.use : item.left);
      const comparison = item.kind === "formula" ? item.comparisons[item.use.outputs[0]!] : item.comparison;
      const domain = comparison ? comparisonToDomain(comparison)! : fullDomain();
      const previous = steps.at(-1);
      if (previous?.operand === operand) previous.domain = intersectDomain(previous.domain, domain);
      else steps.push({ operand, domain });
    }
  }
  return canonicalJson(steps.map(({ operand, domain }) => [operand, domainKey(domain)]));
}

function canonicalConfig(config: NodeConfig): string {
  switch (config.kind) {
    case "source":
      return canonicalJson(config);
    case "positions":
      return canonicalJson({ kind: "positions", unit_ids: [...config.unit_ids].sort() });
    case "strategy_hits":
      return canonicalJson(config);
    case "take":
      return canonicalJson(config);
    case "sort":
      return canonicalJson({
        kind: "sort",
        method: config.method,
        terms: config.terms.map((t) => ({
          direction: t.direction,
          weight: t.weight,
          use: {
            formula_id: t.use.formula_id,
            inputs: t.use.inputs,
            outputs: [...t.use.outputs],
            parameters: t.use.parameters,
          },
        })),
      });
    case "set":
      return canonicalJson({
        kind: "set",
        operation: config.operation,
      });
    case "route": {
      const rules = config.rules.map((rule) => ({
        port_id: rule.port_id,
        condition: canonicalConditionNode(rule.condition),
      }));
      return canonicalJson({ kind: "route", match_mode: config.match_mode, rules });
    }
    default:
      return canonicalJson(config);
  }
}

/* -------------------------------------------------------------------------- */
/*  区间代数：同变量数值比较条件的标准化、求交、蕴含判定与最小增量构造           */
/* -------------------------------------------------------------------------- */

interface NumericDomain {
  lo: number;
  loInc: boolean;
  hi: number;
  hiInc: boolean;
  excluded: number[];
  empty: boolean;
}

function fullDomain(): NumericDomain {
  return { lo: -Infinity, loInc: false, hi: Infinity, hiInc: false, excluded: [], empty: false };
}

function normalizeExcluded(d: NumericDomain): NumericDomain {
  const clean = [...new Set(d.excluded.map((v) => (Object.is(v, -0) ? 0 : v)))]
    .filter((v) => {
      if (v < d.lo || v > d.hi) return false;
      if (v === d.lo && !d.loInc) return false;
      if (v === d.hi && !d.hiInc) return false;
      return true;
    })
    .sort((a, b) => a - b);
  let { loInc, hiInc } = d;
  const remaining: number[] = [];
  for (const v of clean) {
    if (v === d.lo && loInc) {
      loInc = false;
    } else if (v === d.hi && hiInc) {
      hiInc = false;
    } else {
      remaining.push(v);
    }
  }
  const empty = d.lo > d.hi || (d.lo === d.hi && (!loInc || !hiInc));
  return { lo: d.lo, loInc, hi: d.hi, hiInc, excluded: empty ? [] : remaining, empty };
}

function intersectDomain(a: NumericDomain, b: NumericDomain): NumericDomain {
  if (a.empty || b.empty) return { ...fullDomain(), empty: true };
  let lo = a.lo;
  let loInc = a.loInc;
  if (b.lo > lo) {
    lo = b.lo;
    loInc = b.loInc;
  } else if (b.lo === lo) {
    loInc = loInc && b.loInc;
  }

  let hi = a.hi;
  let hiInc = a.hiInc;
  if (b.hi < hi) {
    hi = b.hi;
    hiInc = b.hiInc;
  } else if (b.hi === hi) {
    hiInc = hiInc && b.hiInc;
  }

  return normalizeExcluded({
    lo,
    loInc,
    hi,
    hiInc,
    excluded: [...a.excluded, ...b.excluded],
    empty: false,
  });
}

function comparisonToDomain(c: Comparison): NumericDomain | null {
  if (c.threshold.kind !== "constant") return null;
  const t = c.threshold.value;
  if (!Number.isFinite(t)) return null;
  const normT = Object.is(t, -0) ? 0 : t;
  switch (c.operator) {
    case "eq":
      return normalizeExcluded({ lo: normT, loInc: true, hi: normT, hiInc: true, excluded: [], empty: false });
    case "ne":
      return normalizeExcluded({ lo: -Infinity, loInc: false, hi: Infinity, hiInc: false, excluded: [normT], empty: false });
    case "gt":
      return normalizeExcluded({ lo: normT, loInc: false, hi: Infinity, hiInc: false, excluded: [], empty: false });
    case "ge":
      return normalizeExcluded({ lo: normT, loInc: true, hi: Infinity, hiInc: false, excluded: [], empty: false });
    case "lt":
      return normalizeExcluded({ lo: -Infinity, loInc: false, hi: normT, hiInc: false, excluded: [], empty: false });
    case "le":
      return normalizeExcluded({ lo: -Infinity, loInc: false, hi: normT, hiInc: true, excluded: [], empty: false });
    case "between": {
      const upperOp = c.upper ?? null;
      if (upperOp === null || upperOp.kind !== "constant") return null;
      const u = upperOp.value;
      if (!Number.isFinite(u) || u < normT) return null;
      const normU = Object.is(u, -0) ? 0 : u;
      return normalizeExcluded({ lo: normT, loInc: true, hi: normU, hiInc: true, excluded: [], empty: false });
    }
    default:
      return null;
  }
}

function domainKey(d: NumericDomain): string {
  if (d.empty) return "EMPTY";
  return `${d.loInc ? "[" : "("}${d.lo},${d.hi}${d.hiInc ? "]" : ")"}!${d.excluded.join(",")}`;
}

function domainsEqual(a: NumericDomain, b: NumericDomain): boolean {
  return domainKey(a) === domainKey(b);
}

/** 判断 child ⊆ parent（即满足 child 必然满足 parent）。 */
function domainSubsumes(parent: NumericDomain, child: NumericDomain): boolean {
  if (child.empty) return true;
  if (parent.empty) return false;
  if (child.lo < parent.lo) return false;
  if (child.lo === parent.lo && child.loInc && !parent.loInc) return false;
  if (child.hi > parent.hi) return false;
  if (child.hi === parent.hi && child.hiInc && !parent.hiInc) return false;
  const childEx = new Set(child.excluded);
  for (const ex of parent.excluded) {
    const insideChild =
      (ex > child.lo || (ex === child.lo && child.loInc)) &&
      (ex < child.hi || (ex === child.hi && child.hiInc));
    if (insideChild && !childEx.has(ex)) return false;
  }
  return true;
}

/** 给定 child ⊆ parent，返回从 parent 精炼到 child 所需的最小比较规则列表。 */
function domainDelta(parent: NumericDomain, child: NumericDomain): Comparison[] {
  if (domainsEqual(parent, child)) return [];
  const out: Comparison[] = [];
  if (child.lo === child.hi && child.loInc && child.hiInc) {
    out.push({ operator: "eq", threshold: constantOperand(child.lo), upper: null });
    return out;
  }
  const needLo = child.lo > parent.lo || (child.lo === parent.lo && !child.loInc && parent.loInc);
  const needHi = child.hi < parent.hi || (child.hi === parent.hi && !child.hiInc && parent.hiInc);

  if (needLo && needHi && child.loInc && child.hiInc) {
    out.push({ operator: "between", threshold: constantOperand(child.lo), upper: constantOperand(child.hi) });
  } else {
    if (needLo) {
      out.push({ operator: child.loInc ? "ge" : "gt", threshold: constantOperand(child.lo), upper: null });
    }
    if (needHi) {
      out.push({ operator: child.hiInc ? "le" : "lt", threshold: constantOperand(child.hi), upper: null });
    }
  }
  const parentEx = new Set(parent.excluded);
  for (const ex of child.excluded) {
    if (!parentEx.has(ex)) {
      out.push({ operator: "ne", threshold: constantOperand(ex), upper: null });
    }
  }
  return out;
}

/* -------------------------------------------------------------------------- */
/*  筛选状态表示与原子条件拆解                                                 */
/* -------------------------------------------------------------------------- */

type NumericVarDescriptor =
  | { kind: "formula"; useBase: FormulaUse; output: string }
  | { kind: "scalar"; value: ScalarOperand["value"] };

interface FilterState {
  domains: Map<string, NumericDomain>;
  atoms: Set<string>;
}

interface RegionCatalog {
  vars: Map<string, NumericVarDescriptor>;
  atoms: Map<string, RouteCondition>;
}

function emptyState(): FilterState {
  return { domains: new Map(), atoms: new Set() };
}

function cloneState(s: FilterState): FilterState {
  return { domains: new Map(s.domains), atoms: new Set(s.atoms) };
}

function stateKey(s: FilterState): string {
  const doms = [...s.domains.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([k, d]) => `${k}=${domainKey(d)}`);
  const atoms = [...s.atoms].sort();
  return `${doms.join("&")}|${atoms.join("&")}`;
}

/** 仅对单规则、单输出合取条件尝试区间分析；改写后仍须逐路径核对短路顺序与阈值。 */
function isOptimizableFilter(node: DraftNode, inDegree: number, outEdges: readonly Edge[]): boolean {
  if (!node.enabled || node.config.kind !== "route" || inDegree !== 1) return false;
  if (node.config.match_mode !== "exclusive" || node.config.rules.length !== 1) return false;
  const rule = node.config.rules[0]!;
  if (outEdges.some((e) => e.source_port_id !== rule.port_id)) return false;
  if (rule.condition.combine !== "all" || rule.condition.items.length === 0) return false;
  for (const cond of rule.condition.items) {
    if (cond.kind !== "compare" && cond.kind !== "formula") return false;
    if (cond.kind === "compare") {
      if (cond.left.kind !== "scalar" || !comparisonToDomain(cond.comparison)) return false;
    } else {
      if (!cond.use.formula_id.trim() || cond.use.outputs.length > 1) return false;
      const names = Object.keys(cond.comparisons);
      if (names.length !== cond.use.outputs.length) return false;
      if (new Set(cond.use.outputs).size !== cond.use.outputs.length) return false;
      for (const out of cond.use.outputs) {
        if (!out.trim() || !cond.comparisons[out] || !comparisonToDomain(cond.comparisons[out]!)) return false;
      }
      if (cond.use.outputs.length === 0 && cond.combine !== "all") return false;
    }
  }
  return true;
}

/** 将单个规则的所有条件合取到给定状态中；若出现数值矛盾则返回 null。 */
function applyFilterToState(
  base: FilterState,
  config: RouteConfig,
  catalog: RegionCatalog,
): FilterState | null {
  const next = cloneState(base);
  for (const cond of config.rules[0]!.condition.items) {
    if (cond.kind !== "compare" && cond.kind !== "formula") return null;
    if (cond.kind === "compare") {
      if (cond.left.kind !== "scalar") return null;
      const varKey = `scalar:${cond.left.value}`;
      if (!catalog.vars.has(varKey)) {
        catalog.vars.set(varKey, { kind: "scalar", value: cond.left.value });
      }
      const dom = comparisonToDomain(cond.comparison);
      if (!dom) return null;
      const merged = intersectDomain(next.domains.get(varKey) ?? fullDomain(), dom);
      if (merged.empty) return null;
      next.domains.set(varKey, merged);
    } else if (cond.use.outputs.length === 0) {
      const atomKey = `atom:${canonicalConditionNode(cond)}`;
      if (!catalog.atoms.has(atomKey)) {
        catalog.atoms.set(atomKey, structuredClone(cond));
      }
      next.atoms.add(atomKey);
    } else {
      for (const out of cond.use.outputs) {
        const varKey = `formula:${canonicalUseBase(cond.use)}::${out}`;
        if (!catalog.vars.has(varKey)) {
          catalog.vars.set(varKey, {
            kind: "formula",
            useBase: {
              formula_id: cond.use.formula_id,
              inputs: structuredClone(cond.use.inputs),
              outputs: [],
              parameters: structuredClone(cond.use.parameters),
            },
            output: out,
          });
        }
        const dom = comparisonToDomain(cond.comparisons[out]!);
        if (!dom) return null;
        const merged = intersectDomain(next.domains.get(varKey) ?? fullDomain(), dom);
        if (merged.empty) return null;
        next.domains.set(varKey, merged);
      }
    }
  }
  return next;
}

/** 判断 child 状态是否蕴含 parent 状态（child ⊆ parent）。 */
function stateSubsumes(parent: FilterState, child: FilterState): boolean {
  for (const atom of parent.atoms) {
    if (!child.atoms.has(atom)) return false;
  }
  for (const [varKey, pDom] of parent.domains) {
    const cDom = child.domains.get(varKey);
    if (!cDom || !domainSubsumes(pDom, cDom)) return false;
  }
  return true;
}

/** 计算从 parent 状态增量过滤到 child 状态所需的比较/条件总数。 */
function stateDeltaCost(parent: FilterState, child: FilterState): number {
  let cost = 0;
  for (const atom of child.atoms) {
    if (!parent.atoms.has(atom)) cost += 1;
  }
  for (const [varKey, cDom] of child.domains) {
    const pDom = parent.domains.get(varKey) ?? fullDomain();
    cost += domainDelta(pDom, cDom).length;
  }
  return cost;
}

/** 将状态增量还原为规范的单规则 RouteNode 配置；同公式多输出尽量合并在同一 FormulaCondition 内。 */
function buildDeltaFilterConfig(
  parent: FilterState,
  child: FilterState,
  catalog: RegionCatalog,
  template?: RouteRule,
): RouteConfig {
  const conditions: RouteCondition[] = [];

  // 1. 聚合公式数值比较：同 (formula_id, inputs, parameters) 的首条比较并入同一 FormulaCondition
  const formulaGroups = new Map<
    string,
    { useBase: FormulaUse; outputs: string[]; comparisons: Record<string, Comparison> }
  >();
  const extraFormulaConds: FormulaCondition[] = [];

  for (const [varKey, cDom] of child.domains) {
    const pDom = parent.domains.get(varKey) ?? fullDomain();
    const cmps = domainDelta(pDom, cDom);
    if (cmps.length === 0) continue;
    const desc = catalog.vars.get(varKey)!;
    if (desc.kind === "scalar") {
      for (const cmp of cmps) {
        conditions.push({ kind: "compare", left: { kind: "scalar", value: desc.value }, comparison: cmp });
      }
    } else {
      const groupKey = canonicalUseBase(desc.useBase);
      let grp = formulaGroups.get(groupKey);
      if (!grp) {
        grp = { useBase: desc.useBase, outputs: [], comparisons: {} };
        formulaGroups.set(groupKey, grp);
      }
      grp.outputs.push(desc.output);
      grp.comparisons[desc.output] = cmps[0]!;
      for (let i = 1; i < cmps.length; i++) {
        extraFormulaConds.push({
          kind: "formula",
          combine: "all",
          use: {
            ...structuredClone(desc.useBase),
            outputs: [desc.output],
          },
          comparisons: { [desc.output]: cmps[i]! },
        });
      }
    }
  }

  for (const grp of formulaGroups.values()) {
    conditions.push({
      kind: "formula",
      combine: "all",
      use: {
        ...structuredClone(grp.useBase),
        outputs: [...grp.outputs],
      },
      comparisons: grp.comparisons,
    });
  }
  conditions.push(...extraFormulaConds);

  // 2. 不可拆分的仅筛选公式
  for (const atomKey of child.atoms) {
    if (!parent.atoms.has(atomKey)) {
      conditions.push(structuredClone(catalog.atoms.get(atomKey)!));
    }
  }

  return {
    kind: "route",
    match_mode: "exclusive",
    show_other: true,
    rules: [
      {
        port_id: template?.port_id ?? "rule-1",
        name: template?.name ?? "满足",
        condition: {
          kind: "group",
          combine: "all",
          items: conditions,
        },
        custom_name: template?.custom_name ?? false,
      },
    ],
    show_incomputable: false,
  };
}

function countRouteConditions(config: RouteConfig): number {
  let total = 0;
  for (const c of config.rules[0]!.condition.items) {
    if (c.kind !== "formula") total += 1;
    else if (c.use.outputs.length === 0 || (c.use.outputs.length > 1 && c.combine === "any")) total += 1;
    else total += c.use.outputs.length;
  }
  return total;
}

/* -------------------------------------------------------------------------- */
/*  步骤 A：全局拓扑前缀公共子表达式消除（Prefix CSE）                         */
/* -------------------------------------------------------------------------- */

function hasCycle(g: Graph): boolean {
  const ids = new Set(g.nodes.map((n) => n.node_id));
  const indeg = new Map<string, number>([...ids].map((id) => [id, 0]));
  const out = new Map<string, string[]>([...ids].map((id) => [id, []]));
  for (const e of g.edges) {
    if (e.kind !== "data") continue;
    if (!ids.has(e.source_node_id) || !ids.has(e.target_node_id)) continue;
    indeg.set(e.target_node_id, (indeg.get(e.target_node_id) ?? 0) + 1);
    out.get(e.source_node_id)!.push(e.target_node_id);
  }
  const queue = [...ids].filter((id) => (indeg.get(id) ?? 0) === 0);
  let visited = 0;
  while (queue.length > 0) {
    const u = queue.shift()!;
    visited += 1;
    for (const v of out.get(u) ?? []) {
      const d = (indeg.get(v) ?? 1) - 1;
      indeg.set(v, d);
      if (d === 0) queue.push(v);
    }
  }
  return visited !== ids.size;
}

/** 拓扑序合并同上游、同配置的冗余节点（绝不合并 trigger / buy / sell 或跨入口起点）。 */
function mergeDuplicatePrefixes(g: Graph): { graph: Graph; mergedCount: number } {
  const byId = new Map(g.nodes.map((n) => [n.node_id, n]));
  const dataInEdges = new Map<string, Edge[]>(g.nodes.map((n) => [n.node_id, []]));
  const dataParents = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));
  const startParents = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));
  const dataChildren = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));

  for (const e of g.edges) {
    if (!byId.has(e.source_node_id) || !byId.has(e.target_node_id)) continue;
    if (e.kind === "start") {
      startParents.get(e.target_node_id)!.push(e.source_node_id);
    } else {
      dataInEdges.get(e.target_node_id)!.push(e);
      if (!dataParents.get(e.target_node_id)!.includes(e.source_node_id)) {
        dataParents.get(e.target_node_id)!.push(e.source_node_id);
        dataChildren.get(e.source_node_id)!.push(e.target_node_id);
      }
    }
  }

  const indeg = new Map([...dataParents].map(([id, ps]) => [id, ps.length]));
  const queue = g.nodes.filter((n) => (indeg.get(n.node_id) ?? 0) === 0).map((n) => n.node_id);
  const topo: string[] = [];
  while (queue.length > 0) {
    const id = queue.shift()!;
    topo.push(id);
    for (const ch of dataChildren.get(id) ?? []) {
      const next = (indeg.get(ch) ?? 1) - 1;
      indeg.set(ch, next);
      if (next === 0) queue.push(ch);
    }
  }

  const rep = new Map<string, string>();
  const resolve = (id: string) => rep.get(id) ?? id;
  const seenSig = new Map<string, string>();
  let mergedCount = 0;

  for (const id of topo) {
    const node = byId.get(id)!;
    const kind = node.config.kind;
    if (kind === "trigger" || kind === "buy" || kind === "sell") {
      rep.set(id, id);
      continue;
    }

    let parentSig: string;
    if (kind === "source" || kind === "positions") {
      const triggers = [...new Set(startParents.get(id) ?? [])].sort();
      parentSig = `starts:${triggers.join(",")}`;
    } else {
      const bindings = (dataInEdges.get(id) ?? [])
        .map((e) => `${e.target_port_id}:${resolve(e.source_node_id)}:${e.source_port_id}`)
        .sort();
      parentSig = `in:${[...new Set(bindings)].join(",")}`;
    }

    const sig = `${node.enabled ? "1" : "0"}|${parentSig}|${canonicalConfig(node.config)}`;
    const existing = seenSig.get(sig);
    if (existing) {
      rep.set(id, existing);
      mergedCount += 1;
    } else {
      seenSig.set(sig, id);
      rep.set(id, id);
    }
  }

  if (mergedCount === 0) return { graph: g, mergedCount: 0 };

  const keptNodes: DraftNode[] = g.nodes.filter((n) => resolve(n.node_id) === n.node_id);

  const edgeKeys = new Set<string>();
  const keptEdges: Edge[] = [];
  for (const e of g.edges) {
    const src = resolve(e.source_node_id);
    const tgt = resolve(e.target_node_id);
    if (src === tgt) continue;
    const key = `${e.kind}|${src}|${e.source_port_id}|${tgt}|${e.target_port_id}`;
    if (edgeKeys.has(key)) continue;
    edgeKeys.add(key);
    keptEdges.push(
      src === e.source_node_id && tgt === e.target_node_id
        ? e
        : { ...e, source_node_id: src, target_node_id: tgt },
    );
  }

  return { graph: { ...g, nodes: keptNodes, edges: keptEdges }, mergedCount };
}

/* -------------------------------------------------------------------------- */
/*  步骤 B：筛选子树谓词偏序与共享前缀优化                                     */
/* -------------------------------------------------------------------------- */

interface TreeCandidate {
  key: string;
  state: FilterState;
  required: boolean;
  /** 原图中已经达到此状态的节点 ID 列表（用于尽量保留原 ID）。 */
  originalIds: string[];
}

/** 在给定状态集上求最小增量代价的偏序树（为每个非根状态选择最优父状态）。 */
function buildPosetTree(
  candidates: Map<string, TreeCandidate>,
  rootKey: string,
  originalParentStateKey: Map<string, string>,
): Map<string, string> {
  const parentOf = new Map<string, string>();
  const all = [...candidates.values()];
  const stateDepth = new Map<string, number>();

  for (const c of all) {
    stateDepth.set(c.key, stateDeltaCost(emptyState(), c.state));
  }

  for (const c of all) {
    if (c.key === rootKey) continue;
    let bestParent = rootKey;
    let bestCost = stateDeltaCost(emptyState(), c.state);
    let bestDepth = 0;
    let bestIsOrig = originalParentStateKey.get(c.key) === rootKey ? 1 : 0;
    const childKeys = [...c.state.domains.keys()];

    for (const p of all) {
      if (p.key === c.key) continue;
      if (!stateSubsumes(p.state, c.state)) continue;
      const prefix = [...p.state.domains];
      if (prefix.some(([key, domain], index) =>
        key !== childKeys[index] || (index < prefix.length - 1 && !domainsEqual(domain, c.state.domains.get(key)!)),
      )) continue;
      const cost = stateDeltaCost(p.state, c.state);
      const depth = stateDepth.get(p.key) ?? 0;
      const isOrig = originalParentStateKey.get(c.key) === p.key ? 1 : 0;

      // 优先增量条件最少；同成本优先更深的父状态（最大化区间串联复用）；再优先保留原父节点减少无谓改动
      if (
        cost < bestCost ||
        (cost === bestCost && depth > bestDepth) ||
        (cost === bestCost && depth === bestDepth && isOrig > bestIsOrig)
      ) {
        bestParent = p.key;
        bestCost = cost;
        bestDepth = depth;
        bestIsOrig = isOrig;
      }
    }
    parentOf.set(c.key, bestParent);
  }
  return parentOf;
}

/**
 * 贪心抽取共享筛选节点（Steiner 启发式）：
 * 当某父节点下有 ≥2 个子节点共享同一条或多条尚未满足的筛选条件时，
 * 将这些被同一批子节点共同包含的条件打包为一个共享中间筛选节点。
 */
function extractSharedSteinerStates(
  candidates: Map<string, TreeCandidate>,
  rootKey: string,
  originalParentStateKey: Map<string, string>,
): number {
  let created = 0;

  for (let round = 0; round < 32; round++) {
    const parentOf = buildPosetTree(candidates, rootKey, originalParentStateKey);
    const childrenOf = new Map<string, string[]>();
    for (const [child, parent] of parentOf) {
      const list = childrenOf.get(parent) ?? [];
      list.push(child);
      childrenOf.set(parent, list);
    }

    let bestSteiner: { state: FilterState; key: string; gain: number } | null = null;

    for (const [parentKey, childKeys] of childrenOf) {
      if (childKeys.length < 2) continue;
      const parentState = candidates.get(parentKey)!.state;

      // 收集所有子节点中出现的候选单项条件（原子条件或数值变量域）
      const singleSteps = new Map<string, { apply: (s: FilterState) => FilterState; covered: string[] }>();

      for (const ck of childKeys) {
        const cs = candidates.get(ck)!.state;
        for (const atom of cs.atoms) {
          if (parentState.atoms.has(atom)) continue;
          const stepKey = `A:${atom}`;
          if (!singleSteps.has(stepKey)) {
            singleSteps.set(stepKey, {
              apply: (s) => {
                const n = cloneState(s);
                n.atoms.add(atom);
                return n;
              },
              covered: [],
            });
          }
        }
        for (const [varKey, cDom] of cs.domains) {
          const pDom = parentState.domains.get(varKey) ?? fullDomain();
          if (domainsEqual(pDom, cDom)) continue;
          const stepKey = `D:${varKey}=${domainKey(cDom)}`;
          if (!singleSteps.has(stepKey)) {
            singleSteps.set(stepKey, {
              apply: (s) => {
                const n = cloneState(s);
                n.domains.set(varKey, cDom);
                return n;
              },
              covered: [],
            });
          }
        }
      }

      // 统计每个候选单项条件被多少个子节点蕴含
      for (const step of singleSteps.values()) {
        const testState = step.apply(parentState);
        for (const ck of childKeys) {
          if (stateSubsumes(testState, candidates.get(ck)!.state)) {
            step.covered.push(ck);
          }
        }
      }

      // 将覆盖完全相同子节点集合（且数量 ≥ 2）的条件合并为单个共享中间状态
      const byCoveredGroup = new Map<
        string,
        { coveredKeys: string[]; steps: Array<{ apply: (s: FilterState) => FilterState }> }
      >();
      for (const step of singleSteps.values()) {
        if (step.covered.length < 2) continue;
        const sortedCovered = [...step.covered].sort();
        const grpKey = sortedCovered.join("\0");
        const entry = byCoveredGroup.get(grpKey);
        if (entry) {
          entry.steps.push(step);
        } else {
          byCoveredGroup.set(grpKey, { coveredKeys: sortedCovered, steps: [step] });
        }
      }

      for (const { coveredKeys, steps } of byCoveredGroup.values()) {
        let combined = cloneState(parentState);
        for (const st of steps) {
          combined = st.apply(combined);
        }
        const key = stateKey(combined);
        if (candidates.has(key)) continue;
        const delta = stateDeltaCost(parentState, combined);
        if (delta <= 0) continue;
        // 仅当抽取共享节点能严格减少总条件数时才引入（避免仅因区间更宽而无实质节省却多加节点）
        let savedByChildren = 0;
        for (const ck of coveredKeys) {
          const cs = candidates.get(ck)!.state;
          savedByChildren += stateDeltaCost(parentState, cs) - stateDeltaCost(combined, cs);
        }
        const gain = savedByChildren - delta;
        if (gain <= 0) continue;
        if (!bestSteiner || gain > bestSteiner.gain) {
          bestSteiner = { state: combined, key, gain };
        }
      }
    }

    if (!bestSteiner) break;
    candidates.set(bestSteiner.key, {
      key: bestSteiner.key,
      state: bestSteiner.state,
      required: false,
      originalIds: [],
    });
    created += 1;
  }

  return created;
}

function optimizeFilterRegions(g: Graph): {
  graph: Graph;
  conditionsReduced: number;
  sharedFiltersCreated: number;
} {
  const byId = new Map(g.nodes.map((n) => [n.node_id, n]));
  const dataParents = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));
  const dataChildren = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));
  const dataOutEdges = new Map<string, Edge[]>(g.nodes.map((n) => [n.node_id, []]));

  for (const e of g.edges) {
    if (e.kind !== "data") continue;
    if (!byId.has(e.source_node_id) || !byId.has(e.target_node_id)) continue;
    dataParents.get(e.target_node_id)!.push(e.source_node_id);
    dataChildren.get(e.source_node_id)!.push(e.target_node_id);
    dataOutEdges.get(e.source_node_id)!.push(e);
  }

  const optimizable = new Set<string>();
  for (const n of g.nodes) {
    if (isOptimizableFilter(n, dataParents.get(n.node_id)!.length, dataOutEdges.get(n.node_id)!)) {
      optimizable.add(n.node_id);
    }
  }
  if (optimizable.size === 0) {
    return { graph: g, conditionsReduced: 0, sharedFiltersCreated: 0 };
  }

  // 每个非可优化节点的每个输出端口，若存在可优化条件分流子节点，即为一个独立优化区域的根
  let currentNodes = [...g.nodes];
  let currentEdges = [...g.edges];
  let totalConditionsReduced = 0;
  let totalSharedCreated = 0;

  const regionRoots: Array<{ root: DraftNode; rootPortId: string }> = [];
  for (const n of g.nodes) {
    if (optimizable.has(n.node_id)) continue;
    const ports = new Set(
      (dataOutEdges.get(n.node_id) ?? [])
        .filter((e) => optimizable.has(e.target_node_id))
        .map((e) => e.source_port_id),
    );
    for (const rootPortId of ports) {
      regionRoots.push({ root: n, rootPortId });
    }
  }

  for (const { root, rootPortId } of regionRoots) {
    const catalog: RegionCatalog = { vars: new Map(), atoms: new Map() };
    const regionIds = new Set<string>();
    const nodeState = new Map<string, FilterState>();
    const nodeParentInRegion = new Map<string, string>();
    const rootState = emptyState();
    const rootKey = stateKey(rootState);
    nodeState.set(root.node_id, rootState);

    let aborted = false;
    const bfs: string[] = [];
    for (const e of dataOutEdges.get(root.node_id) ?? []) {
      if (e.source_port_id === rootPortId && optimizable.has(e.target_node_id)) {
        regionIds.add(e.target_node_id);
        nodeParentInRegion.set(e.target_node_id, root.node_id);
        bfs.push(e.target_node_id);
      }
    }

    while (bfs.length > 0) {
      const id = bfs.shift()!;
      const node = byId.get(id)!;
      const parentId = nodeParentInRegion.get(id)!;
      const nextState = applyFilterToState(
        nodeState.get(parentId)!,
        node.config as RouteConfig,
        catalog,
      );
      if (!nextState) {
        aborted = true;
        break;
      }
      nodeState.set(id, nextState);
      for (const ch of dataChildren.get(id) ?? []) {
        if (optimizable.has(ch)) {
          regionIds.add(ch);
          nodeParentInRegion.set(ch, id);
          bfs.push(ch);
        }
      }
    }

    if (aborted || regionIds.size === 0) continue;

    // 统计原区域指标
    let beforeConditions = 0;
    let beforeReuse = 0;
    for (const id of regionIds) {
      beforeConditions += countRouteConditions(byId.get(id)!.config as RouteConfig);
      if (nodeParentInRegion.get(id) !== root.node_id) beforeReuse += 1;
    }
    const beforeNodes = regionIds.size;

    // 收集所有需要保留输出的目标状态：
    // 1. 有指向区域外节点的出边（如 sort/take/buy/sell/set/any-filter）；
    // 2. 出度为 0 的末端观测筛选节点。
    const candidates = new Map<string, TreeCandidate>();
    candidates.set(rootKey, { key: rootKey, state: rootState, required: true, originalIds: [root.node_id] });

    const externalConsumers: Array<{ stateKey: string; targetId: string; origSourceId: string; edge: Edge }> = [];
    const originalParentStateKey = new Map<string, string>();

    for (const id of regionIds) {
      const st = nodeState.get(id)!;
      const sk = stateKey(st);
      const pId = nodeParentInRegion.get(id)!;
      const pSk = stateKey(nodeState.get(pId)!);
      if (!originalParentStateKey.has(sk)) originalParentStateKey.set(sk, pSk);

      const children = dataChildren.get(id) ?? [];
      const extChildren = children.filter((ch) => !regionIds.has(ch));
      const isLeaf = children.length === 0;

      if (extChildren.length > 0 || isLeaf) {
        const existing = candidates.get(sk);
        if (existing) {
          existing.required = true;
          existing.originalIds.push(id);
        } else {
          candidates.set(sk, { key: sk, state: st, required: true, originalIds: [id] });
        }
      }

      for (const targetId of extChildren) {
        const edgesToTarget = currentEdges.filter(
          (e) => e.kind === "data" && e.source_node_id === id && e.target_node_id === targetId,
        );
        for (const edge of edgesToTarget) {
          externalConsumers.push({ stateKey: sk, targetId, origSourceId: id, edge });
        }
      }
    }

    // 抽取共享中间筛选节点并构建最优偏序树
    const sharedCreated = extractSharedSteinerStates(candidates, rootKey, originalParentStateKey);
    const parentOf = buildPosetTree(candidates, rootKey, originalParentStateKey);

    // 统计优化后指标（仅保留从 required 状态回溯到 root 可达的节点）
    const activeKeys = new Set<string>([rootKey]);
    for (const c of candidates.values()) {
      if (!c.required) continue;
      let cur: string | undefined = c.key;
      while (cur && !activeKeys.has(cur)) {
        activeKeys.add(cur);
        cur = parentOf.get(cur);
      }
    }

    let afterConditions = 0;
    let afterReuse = 0;
    const afterNodes = activeKeys.size - 1; // 排除 root
    for (const key of activeKeys) {
      if (key === rootKey) continue;
      const pKey = parentOf.get(key)!;
      afterConditions += stateDeltaCost(candidates.get(pKey)!.state, candidates.get(key)!.state);
      if (pKey !== rootKey) afterReuse += 1;
    }

    // 严格改善判定：条件数更少、或节点数更少、或同等规模下区间串联复用更多
    const improved =
      afterConditions < beforeConditions ||
      (afterConditions === beforeConditions && afterNodes < beforeNodes) ||
      (afterConditions === beforeConditions && afterNodes === beforeNodes && afterReuse > beforeReuse);

    if (!improved) continue;

    // 分配节点 ID（尽量复用原区域中同状态的 node_id，保持最小 diff）
    const stateToNodeId = new Map<string, string>();
    stateToNodeId.set(rootKey, root.node_id);
    const usedIds = new Set<string>([root.node_id]);

    for (const key of activeKeys) {
      if (key === rootKey) continue;
      const cand = candidates.get(key)!;
      const reusable = cand.originalIds.find((id) => !usedIds.has(id));
      const assigned = reusable ?? newId("n");
      usedIds.add(assigned);
      stateToNodeId.set(key, assigned);
    }

    // 构造新条件分流节点
    const newRegionNodes: DraftNode[] = [];
    const regionPortByNodeId = new Map<string, string>();
    for (const key of activeKeys) {
      if (key === rootKey) continue;
      const pKey = parentOf.get(key)!;
      const nodeId = stateToNodeId.get(key)!;
      const orig = byId.get(nodeId);
      const template = orig?.config.kind === "route" ? orig.config.rules[0] : undefined;
      const config = buildDeltaFilterConfig(
        candidates.get(pKey)!.state,
        candidates.get(key)!.state,
        catalog,
        template,
      );
      regionPortByNodeId.set(nodeId, config.rules[0]!.port_id);
      newRegionNodes.push({
        node_id: nodeId,
        x: orig?.x ?? root.x + 224,
        y: orig?.y ?? root.y,
        enabled: true,
        config,
      });
    }

    const rewritten = new Map(newRegionNodes.map((node) => [node.node_id, node.config as RouteConfig]));
    const changesOrder = [...candidates.values()].some((candidate) => {
      if (!candidate.required || candidate.key === rootKey) return false;
      const steps: RouteConfig[] = [];
      for (let key = candidate.key; key !== rootKey; key = parentOf.get(key)!) {
        const config = rewritten.get(stateToNodeId.get(key)!)!;
        steps.unshift(config);
      }
      const order = evaluationOrder(steps);
      return candidate.originalIds.some((id) => {
        const original: RouteConfig[] = [];
        for (let current = id; current !== root.node_id; current = nodeParentInRegion.get(current)!) {
          original.unshift(byId.get(current)!.config as RouteConfig);
        }
        return evaluationOrder(original) !== order;
      });
    });
    if (changesOrder) continue;

    // 构造区域内部新连线
    const newRegionEdges: Edge[] = [];
    for (const key of activeKeys) {
      if (key === rootKey) continue;
      const pKey = parentOf.get(key)!;
      const src = stateToNodeId.get(pKey)!;
      const tgt = stateToNodeId.get(key)!;
      const srcPort = pKey === rootKey ? rootPortId : (regionPortByNodeId.get(src) ?? "rule-1");
      const origEdge = currentEdges.find(
        (e) =>
          e.kind === "data" &&
          e.source_node_id === src &&
          e.source_port_id === srcPort &&
          e.target_node_id === tgt,
      );
      newRegionEdges.push(
        origEdge ?? {
          kind: "data",
          edge_id: newId("e"),
          source_node_id: src,
          source_port_id: srcPort,
          target_node_id: tgt,
          target_port_id: "in",
        },
      );
    }

    // 重接区域外消费者连线（保留目标端口角色，例如差集的 minuend / subtrahend）
    const removedEdgeIds = new Set<string>();
    for (const e of currentEdges) {
      if (e.kind !== "data") continue;
      if (regionIds.has(e.target_node_id) || regionIds.has(e.source_node_id)) {
        removedEdgeIds.add(e.edge_id);
      }
    }

    const extEdgeKeys = new Set<string>();
    const newExternalEdges: Edge[] = [];
    for (const consumer of externalConsumers) {
      const newSrc = stateToNodeId.get(consumer.stateKey)!;
      const newSrcPort = regionPortByNodeId.get(newSrc) ?? consumer.edge.source_port_id;
      const key = `${newSrc}|${newSrcPort}|${consumer.targetId}|${consumer.edge.target_port_id}`;
      if (extEdgeKeys.has(key)) continue;
      extEdgeKeys.add(key);
      newExternalEdges.push(
        newSrc === consumer.origSourceId && newSrcPort === consumer.edge.source_port_id
          ? consumer.edge
          : { ...consumer.edge, source_node_id: newSrc, source_port_id: newSrcPort },
      );
    }

    currentNodes = [
      ...currentNodes.filter((n) => !regionIds.has(n.node_id)),
      ...newRegionNodes,
    ];

    currentEdges = [
      ...currentEdges.filter((e) => !removedEdgeIds.has(e.edge_id)),
      ...newRegionEdges,
      ...newExternalEdges,
    ];

    totalConditionsReduced += Math.max(0, beforeConditions - afterConditions);
    totalSharedCreated += sharedCreated;
  }

  return {
    graph: { ...g, nodes: currentNodes, edges: currentEdges },
    conditionsReduced: totalConditionsReduced,
    sharedFiltersCreated: totalSharedCreated,
  };
}

function edgeSignatureSet(edges: readonly Edge[]): Set<string> {
  return new Set(edges.map((e) => `${e.kind}|${e.source_node_id}|${e.target_node_id}`));
}

/**
 * 一键优化工作流图连线：
 * 先合并重复前缀 → 再优化筛选子树的区间包含与共享条件 → 再合并暴露出的重复后缀 → 最后自动排版。
 * 幂等：对已是最优结构的图返回 `changed: false`，不产生无意义的草稿改动。
 */
export function optimizeGraphWiring(g: Graph): OptimizeWiringResult {
  if (g.nodes.length === 0 || hasCycle(g)) {
    return {
      graph: g,
      changed: false,
      nodesRemoved: 0,
      sharedFiltersCreated: 0,
      conditionsReduced: 0,
      edgesChanged: 0,
    };
  }

  const beforeNodes = g.nodes.length;
  const beforeEdgeSigs = edgeSignatureSet(g.edges);

  const pass1 = mergeDuplicatePrefixes(g);
  const pass2 = optimizeFilterRegions(pass1.graph);
  const pass3 = mergeDuplicatePrefixes(pass2.graph);

  const afterEdgeSigs = edgeSignatureSet(pass3.graph.edges);
  let edgesChanged = 0;
  for (const s of beforeEdgeSigs) {
    if (!afterEdgeSigs.has(s)) edgesChanged += 1;
  }
  for (const s of afterEdgeSigs) {
    if (!beforeEdgeSigs.has(s)) edgesChanged += 1;
  }

  const nodesRemoved = beforeNodes - pass3.graph.nodes.length;
  const changed =
    pass1.mergedCount > 0 ||
    pass3.mergedCount > 0 ||
    pass2.conditionsReduced > 0 ||
    pass2.sharedFiltersCreated > 0 ||
    edgesChanged > 0 ||
    nodesRemoved !== 0;

  if (!changed) {
    return {
      graph: g,
      changed: false,
      nodesRemoved: 0,
      sharedFiltersCreated: 0,
      conditionsReduced: 0,
      edgesChanged: 0,
    };
  }

  return {
    graph: autoLayoutGraph(pass3.graph),
    changed: true,
    nodesRemoved,
    sharedFiltersCreated: pass2.sharedFiltersCreated,
    conditionsReduced: pass2.conditionsReduced,
    edgesChanged,
  };
}
