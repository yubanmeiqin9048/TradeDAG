/**
 * 条件分流（RouteNode）多路规则的纯逻辑辅助：
 * 条件摘要格式化、默认自动命名与同节点唯一性校验、安全复制/重排/删除规则、
 * 以及特殊出口（兜底「其他」等）在画布上的显隐判定。
 * 画布卡片、属性面板与图编辑器共用此模块，避免逻辑漂移。
 */
import type { Definition } from "@/api/resources";
import {
  defaultConfirmation,
  emptyConditionGroup,
  FIELD_LABEL_BY_KEY,
  isScalarFieldRef,
  isSignalOperand,
  isSignalOutput,
  newId,
  outputPorts,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  ROUTE_RESERVED_PORT_IDS,
  SET_STAT_LABELS,
  signalComparisonValue,
  type Comparison,
  type ConditionGroup,
  type ConditionNode,
  type Edge,
  type FormulaUse,
  type Graph,
  type GraphWarning,
  type NodeConfig,
  type NumericOperand,
  type PortDescriptor,
  type RouteDiagnosticKind,
  type RouteRule,
} from "./graph";
import { formatValueWithUnit } from "./labels";

export type RouteConfig = Extract<NodeConfig, { kind: "route" }>;
export type RouteCondition = ConditionNode;

export const ROUTE_MODES = [
  { value: "exclusive", label: "互斥匹配", description: "从上到下逐路判断，首个满足或不可计算即停止，即使该出口未连接。" },
  { value: "independent", label: "独立匹配", description: "逐路判断，同一成员可以命中多路。顺序只影响展示，某路不可计算不影响其他路。" },
] as const;

export function routeSummary(config: RouteConfig): string {
  const mode = ROUTE_MODES.find((option) => option.value === config.match_mode)!;
  return `${mode.label} · ${config.rules.length} 路`;
}

/** 同一条件分流节点内禁止普通规则使用的固定特殊出口名称。 */
export const ROUTE_RESERVED_RULE_NAMES: ReadonlySet<string> = new Set(["其他", "不可计算"]);

const OP_SIGN: Record<Comparison["operator"], string> = {
  gt: ">",
  ge: "≥",
  lt: "<",
  le: "≤",
  eq: "=",
  ne: "≠",
  between: "∈",
};

/** 公式引用的一行摘要，如「N 周期涨幅(10)」；多输出时附 `.输出名`，指定参考证券时附 `@SH.000300`。 */
export function formulaText(use: FormulaUse, formulas: readonly Definition[]): string {
  const def = formulas.find((f) => f.formula_id === use.formula_id);
  if (!def) return use.formula_id || "未选公式";
  const name = def.name.split(" · ").pop() || def.name;
  const args = def.parameters.map((p) => {
    const val = use.parameters[p.name] ?? p.default;
    return typeof val === "number" ? String(val) : operandText(val, formulas);
  });
  const output = use.outputs.join("、");
  const out = def.outputs.length > 1 && output ? `.${output}` : "";
  const sec = use.security ? `@${use.security.market}.${use.security.code}` : "";
  return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}${sec}`;
}

export const FIELD_LABELS: Record<string, string> = {
  "market.bar_close": "收盘价(C)",
  "market.bar_open": "开盘价(O)",
  "market.bar_high": "最高价(H)",
  "market.bar_low": "最低价(L)",
  "market.bar_volume": "成交量(V)",
  "market.bar_amount": "成交额(AMOUNT)",
  "market.last": "最新价",
  "market.open": "今开价",
  "market.high": "当日最高价",
  "market.low": "当日最低价",
  "market.previous_close": "昨收价",
  "market.change_pct": "涨跌幅",
  "market.volume_shares": "当日成交量",
  "market.amount": "当日成交额",
  "market.upper_limit": "涨停价",
  "market.lower_limit": "跌停价",
  "market.auction_price": "竞价最终价",
  "market.auction_amount": "竞价成交额",
  "market.main_net_inflow": "当日主力净流入",
  "market.circulating_shares": "流通股本",
  "market.total_shares": "总股本",
  "market.listing_days": "上市自然日数",
  "position.shares": "持仓股数",
  "position.sellable_shares": "可卖股数",
  "position.cost_price": "持仓成本",
  "position.return_pct": "持仓收益率",
  "position.held_days": "持有交易日数",
  "position.holding_high": "买入以来最高价",
  "source.strategy_hit_count": "来源策略命中数",
  "sort.rank": "排序名次",
  "sort.score": "排序得分",
};

export function fieldOperandText(op: Extract<NumericOperand, { kind: "field" }>): string {
  const base =
    op.namespace === "computed"
      ? op.field || "未选计算字段"
      : FIELD_LABELS[`${op.namespace}.${op.field}`] ??
        FIELD_LABEL_BY_KEY[`${op.namespace}:${op.field}`] ??
        (op.field || "未选字段");
  const sec = op.security ? `${op.security.market}.${op.security.code}.` : "";
  if (op.namespace === "position" && op.unit_scope === "fixed" && op.unit_id) {
    return `${sec}${base}(固定单元)`;
  }
  return `${sec}${base}`;
}

export function confirmationSummary(rule: RouteRule): string {
  const parts: string[] = [];
  const conf = rule.confirmation;
  if (conf?.mode === "consecutive_count") {
    parts.push(`连续 ${conf.count} 次`);
  } else if (conf?.mode === "duration_seconds") {
    parts.push(`持续 ${conf.seconds} 秒`);
  }
  if (rule.pass_mode === "first_match") {
    parts.push("当日仅首次");
  } else if (rule.pass_mode === "rising_edge") {
    parts.push("转满足时");
  }
  return parts.join(" · ");
}

/** 单个统一值来源的可读摘要（常量、字段引用、内联表达式或公式输出）。 */
export function operandText(op: NumericOperand, formulas: readonly Definition[] = []): string {
  if (op.kind === "constant") {
    return formatValueWithUnit(op.value, op.unit);
  }
  if (op.kind === "field") {
    return fieldOperandText(op);
  }
  if (op.kind === "expression") {
    const body = op.text.trim() || "未填表达式";
    const sec = op.security ? `@${op.security.market}.${op.security.code}` : "";
    return `${body}${sec}`;
  }
  if (op.kind === "set_stat") {
    const statLabel = SET_STAT_LABELS[op.stat] ?? op.stat;
    if (op.stat === "count") return statLabel;
    if (op.stat === "match_count" || op.stat === "match_ratio") {
      return op.condition ? `${statLabel}(${conditionSummary(op.condition, formulas)})` : statLabel;
    }
    return op.target ? `${statLabel}(${operandText(op.target, formulas)})` : statLabel;
  }
  if (!op.use.formula_id) return "未选公式";
  const base = formulaText(op.use, formulas);
  const sec = op.security && !op.use.security ? `@${op.security.market}.${op.security.code}` : "";
  return `${base}${sec}`;
}

/** 比较运算符与右操作数（或闭区间）摘要；信号输出优先以 `= 是` / `= 否` 表达。 */
export function comparisonText(
  comparison: Comparison,
  formulas: readonly Definition[] = [],
  isSignal = false,
): string {
  if (isSignal) {
    const expected = signalComparisonValue(comparison);
    if (expected !== null) return `= ${expected ? "是" : "否"}`;
  }
  const rhs =
    comparison.operator === "between"
      ? `[${operandText(comparison.threshold, formulas)}, ${operandText(comparison.upper ?? comparison.threshold, formulas)}]`
      : operandText(comparison.threshold, formulas);
  return `${OP_SIGN[comparison.operator]} ${rhs}`;
}

/** 单条条件或嵌套条件组的一行可读摘要。 */
export function conditionSummary(cond: RouteCondition, formulas: readonly Definition[]): string {
  if (cond.kind === "group") {
    if (!cond.items.length) return "空条件组";
    const parts = cond.items.map((item) =>
      item.kind === "group" ? `(${conditionSummary(item, formulas)})` : conditionSummary(item, formulas),
    );
    return parts.join(cond.combine === "all" ? " 且 " : " 或 ");
  }
  if (cond.kind === "compare") {
    return `${operandText(cond.left, formulas)} ${comparisonText(cond.comparison, formulas, isSignalOperand(cond.left, formulas))}`;
  }
  const formula = formulaText(cond.use, formulas);
  if (!cond.use.formula_id) return formula;
  const def = formulas.find((f) => f.formula_id === cond.use.formula_id);
  if (cond.use.outputs.length === 0) {
    return `${formula} · ${def?.outputs.length ? "未选输出" : "条件为真时通过"}`;
  }
  const rules = cond.use.outputs.map((name) => {
    const cmp = cond.comparisons[name];
    return cmp ? `${name} ${comparisonText(cmp, formulas, isSignalOutput(def, name))}` : name;
  });
  return `${formula} · ${rules.join(cond.combine === "all" ? " 且 " : " 或 ")}`;
}

/** 整条规则的实时条件摘要。 */
export function ruleSummary(
  rule: Pick<RouteRule, "condition">,
  formulas: readonly Definition[],
): string {
  if (!rule.condition.items.length) return "未配置条件";
  return conditionSummary(rule.condition, formulas);
}

function isOperandConfigured(op: NumericOperand): boolean {
  if (op.kind === "formula") return Boolean(op.use.formula_id.trim());
  if (op.kind === "expression") return Boolean(op.text.trim());
  if (op.kind === "field") return Boolean(op.field.trim());
  return true;
}

function isGroupConfigured(group: ConditionGroup): boolean {
  return group.items.some((c) => {
    if (c.kind === "group") return isGroupConfigured(c);
    if (c.kind === "compare") {
      return (
        isOperandConfigured(c.left) &&
        isOperandConfigured(c.comparison.threshold) &&
        (c.comparison.operator !== "between" || (c.comparison.upper != null && isOperandConfigured(c.comparison.upper)))
      );
    }
    return Boolean(c.use.formula_id.trim());
  });
}

/** 判断规则是否已配置实质条件（已选公式或排序名次/得分）。 */
export function isRuleConditionConfigured(rule: Pick<RouteRule, "condition">): boolean {
  return isGroupConfigured(rule.condition);
}

/** 在给定已占用名称集合下生成同节点内唯一且不与固定出口重名的规则名称。 */
export function uniqueRuleName(base: string, existingNames: ReadonlySet<string>): string {
  const trimmed = base.trim();
  const root = !trimmed || ROUTE_RESERVED_RULE_NAMES.has(trimmed) ? "规则" : trimmed;
  if (!existingNames.has(root) && !ROUTE_RESERVED_RULE_NAMES.has(root)) {
    return root;
  }
  for (let n = 2; ; n += 1) {
    const candidate = `${root} (${n})`;
    if (!existingNames.has(candidate) && !ROUTE_RESERVED_RULE_NAMES.has(candidate)) {
      return candidate;
    }
  }
}

/** 校验同节点内的规则名称合法性；合法返回 null，非法返回中文错误说明。 */
export function validateRuleName(
  name: string,
  rules: readonly RouteRule[],
  selfPortId: string,
): string | null {
  const clean = name.trim();
  if (!clean) return "规则名称不能为空";
  if (ROUTE_RESERVED_RULE_NAMES.has(clean)) {
    return `规则名称不能与固定出口「${clean}」重名`;
  }
  const conflict = rules.some((r) => r.port_id !== selfPortId && r.name.trim() === clean);
  if (conflict) return `同一节点内已存在名为「${clean}」的规则`;
  return null;
}

/**
 * 若指定下标的规则未开启 custom_name，则根据其最新条件摘要自动刷新名称并保证同节点唯一。
 * 已自定义名称的规则（custom_name=true）保持原名不变。
 */
export function syncRuleAutoName(
  rules: readonly RouteRule[],
  index: number,
  formulas: readonly Definition[],
): RouteRule[] {
  const target = rules[index];
  if (!target || target.custom_name) return [...rules];
  if (!isRuleConditionConfigured(target)) return [...rules];
  const others = new Set(rules.filter((_, i) => i !== index).map((r) => r.name.trim()));
  const nextName = uniqueRuleName(ruleSummary(target, formulas), others);
  if (nextName === target.name) return [...rules];
  return rules.map((r, i) => (i === index ? { ...r, name: nextName } : r));
}

/** 分配同节点内唯一且不与保留端口冲突的新规则端口身份。 */
export function allocateRulePortId(rules: readonly RouteRule[]): string {
  const used = new Set(rules.map((r) => r.port_id));
  for (;;) {
    const candidate = newId("rule");
    if (!used.has(candidate) && !ROUTE_RESERVED_PORT_IDS.has(candidate)) {
      return candidate;
    }
  }
}

/** 追加一条默认普通规则，分配新端口身份与唯一默认名称。 */
export function addRouteRule(
  config: RouteConfig,
  _formulas: readonly Definition[] = [],
): { config: RouteConfig; portId: string } {
  const portId = allocateRulePortId(config.rules);
  const existingNames = new Set(config.rules.map((r) => r.name.trim()));
  const name = uniqueRuleName(`规则 ${config.rules.length + 1}`, existingNames);
  const nextRule: RouteRule = {
    port_id: portId,
    name,
    condition: emptyConditionGroup("all"),
    custom_name: false,
    confirmation: defaultConfirmation(),
    pass_mode: "every_match",
  };
  return {
    config: {
      ...config,
      rules: [...config.rules, nextRule],
    },
    portId,
  };
}

/** 深拷贝单条规则的全部条件与参数并紧随原项插入，分配全新端口身份与唯一名称（不复制连线）。 */
export function duplicateRouteRule(
  config: RouteConfig,
  index: number,
): { config: RouteConfig; portId: string } {
  const orig = config.rules[index];
  if (!orig) {
    throw new RangeError(`Rule index ${index} out of bounds`);
  }
  const portId = allocateRulePortId(config.rules);
  const existingNames = new Set(config.rules.map((r) => r.name.trim()));
  const baseName = `${orig.name.trim() || `规则 ${index + 1}`} 副本`;
  const name = uniqueRuleName(baseName, existingNames);
  const cloned: RouteRule = {
    port_id: portId,
    name,
    custom_name: orig.custom_name,
    condition: structuredClone(orig.condition),
    confirmation: orig.confirmation ? { ...orig.confirmation } : defaultConfirmation(),
    pass_mode: orig.pass_mode ?? "every_match",
  };
  const nextRules = [...config.rules];
  nextRules.splice(index + 1, 0, cloned);
  return {
    config: { ...config, rules: nextRules },
    portId,
  };
}

/** 调整规则优先级顺序，保持每条规则原有的稳定 port_id 不变。 */
export function reorderRouteRules(
  config: RouteConfig,
  fromIndex: number,
  toIndex: number,
): RouteConfig {
  if (
    fromIndex === toIndex ||
    fromIndex < 0 ||
    toIndex < 0 ||
    fromIndex >= config.rules.length ||
    toIndex >= config.rules.length
  ) {
    return config;
  }
  const nextRules = [...config.rules];
  const [moved] = nextRules.splice(fromIndex, 1);
  nextRules.splice(toIndex, 0, moved!);
  return { ...config, rules: nextRules };
}

/** 自定义重命名规则；校验唯一性并将 custom_name 置为 true。 */
export function renameRouteRule(
  config: RouteConfig,
  portId: string,
  name: string,
): { ok: true; config: RouteConfig } | { ok: false; error: string } {
  const error = validateRuleName(name, config.rules, portId);
  if (error) return { ok: false, error };
  const clean = name.trim();
  return {
    ok: true,
    config: {
      ...config,
      rules: config.rules.map((r) =>
        r.port_id === portId ? { ...r, name: clean, custom_name: true } : r,
      ),
    },
  };
}

export interface ConnectedRuleImpact {
  edges: Edge[];
  downstreamNodeIds: string[];
}

/** 统计指定分流出口当前连接的全部连线及受影响的下游节点。 */
export function connectedRuleImpact(
  graph: Pick<Graph, "edges">,
  nodeId: string,
  portId: string,
): ConnectedRuleImpact {
  const edges = graph.edges.filter(
    (e) => e.source_node_id === nodeId && e.source_port_id === portId,
  );
  const downstreamNodeIds = [...new Set(edges.map((e) => e.target_node_id))];
  return { edges, downstreamNodeIds };
}

/**
 * 安全删除分流规则：
 * 禁止删除兜底出口「其他」及最后一条普通规则；
 * 仅删除该规则及其出边，完整保留所有下游节点。
 */
export function removeRouteRule(
  graph: Graph,
  nodeId: string,
  portId: string,
): Graph | null {
  if (portId === ROUTE_OTHER_PORT_ID || ROUTE_RESERVED_PORT_IDS.has(portId)) {
    return null;
  }
  const node = graph.nodes.find((n) => n.node_id === nodeId);
  if (!node || node.config.kind !== "route") return null;
  if (node.config.rules.length <= 1) return null;
  if (!node.config.rules.some((r) => r.port_id === portId)) return null;

  const nextRules = node.config.rules.filter((r) => r.port_id !== portId);
  return {
    ...graph,
    nodes: graph.nodes.map((n) =>
      n.node_id === nodeId && n.config.kind === "route"
        ? { ...n, config: { ...n.config, rules: nextRules } }
        : n,
    ),
    edges: graph.edges.filter(
      (e) => !(e.source_node_id === nodeId && e.source_port_id === portId),
    ),
  };
}

/** 判断条件分流的「其他」出口当前在画布上是否处于隐藏状态（已连接时强制可见）。 */
export function isRouteOtherHidden(
  config: RouteConfig,
  nodeId: string,
  edges: readonly Edge[],
): boolean {
  if (config.show_other) return false;
  return !edges.some(
    (e) => e.source_node_id === nodeId && e.source_port_id === ROUTE_OTHER_PORT_ID,
  );
}

/** 判断条件分流的「不可计算」出口当前在画布上是否处于隐藏状态（已连接时强制可见）。 */
export function isRouteIncomputableHidden(
  config: RouteConfig,
  nodeId: string,
  edges: readonly Edge[],
): boolean {
  if (config.show_incomputable) return false;
  return !edges.some(
    (e) => e.source_node_id === nodeId && e.source_port_id === ROUTE_INCOMPUTABLE_PORT_ID,
  );
}

/** 返回节点在画布上应显示的输出端口列表（过滤已隐藏且未连接的特殊出口）。 */
export function visibleOutputPorts(
  config: NodeConfig,
  nodeId = "",
  edges: readonly Edge[] = [],
): PortDescriptor[] {
  const outs = outputPorts(config);
  if (config.kind !== "route") return outs;
  const hideOther = isRouteOtherHidden(config, nodeId, edges);
  const hideInc = isRouteIncomputableHidden(config, nodeId, edges);
  return outs.filter(
    (p) =>
      !(hideOther && p.port_id === ROUTE_OTHER_PORT_ID) &&
      !(hideInc && p.port_id === ROUTE_INCOMPUTABLE_PORT_ID),
  );
}

/** 单个条件分流规则的非阻断静态诊断项。 */
export interface RouteRuleDiagnostic {
  kind: RouteDiagnosticKind;
  port_id: string;
  related_port_id?: string | null;
  message: string;
}

const FLIP_OP: Record<string, string> = {
  eq: "eq",
  ne: "ne",
  gt: "lt",
  ge: "le",
  lt: "gt",
  le: "ge",
};

interface Interval {
  lo: number;
  loInc: boolean;
  hi: number;
  hiInc: boolean;
}

type NormNode =
  | { kind: "interval"; operandKey: string; intervals: Interval[] }
  | { kind: "opaque"; canonicalKey: string }
  | { kind: "group"; combine: "all" | "any"; items: NormNode[] };

function normNum(v: number): number {
  return v === 0 ? 0 : v;
}

function intervalNonEmpty(iv: Interval): boolean {
  return iv.lo < iv.hi || (iv.lo === iv.hi && iv.loInc && iv.hiInc);
}

function normalizeIntervals(items: Interval[]): Interval[] {
  const valid = items.filter(intervalNonEmpty);
  if (valid.length === 0) return [];
  valid.sort((a, b) => {
    if (a.lo !== b.lo) return a.lo - b.lo;
    if (a.loInc !== b.loInc) return a.loInc ? -1 : 1;
    if (a.hi !== b.hi) return a.hi - b.hi;
    if (a.hiInc !== b.hiInc) return a.hiInc ? -1 : 1;
    return 0;
  });
  const merged: Interval[] = [valid[0]!];
  for (let i = 1; i < valid.length; i++) {
    const nxt = valid[i]!;
    const cur = merged[merged.length - 1]!;
    if (cur.hi > nxt.lo || (cur.hi === nxt.lo && (cur.hiInc || nxt.loInc))) {
      let hi = cur.hi;
      let hiInc = cur.hiInc;
      if (nxt.hi > cur.hi) {
        hi = nxt.hi;
        hiInc = nxt.hiInc;
      } else if (nxt.hi === cur.hi) {
        hiInc = cur.hiInc || nxt.hiInc;
      }
      merged[merged.length - 1] = { lo: cur.lo, loInc: cur.loInc, hi, hiInc };
    } else {
      merged.push(nxt);
    }
  }
  return merged;
}

function intersectIntervals(a: Interval[], b: Interval[]): Interval[] {
  const out: Interval[] = [];
  for (const ia of a) {
    for (const ib of b) {
      let lo: number;
      let loInc: boolean;
      if (ia.lo > ib.lo) {
        lo = ia.lo;
        loInc = ia.loInc;
      } else if (ib.lo > ia.lo) {
        lo = ib.lo;
        loInc = ib.loInc;
      } else {
        lo = ia.lo;
        loInc = ia.loInc && ib.loInc;
      }
      let hi: number;
      let hiInc: boolean;
      if (ia.hi < ib.hi) {
        hi = ia.hi;
        hiInc = ia.hiInc;
      } else if (ib.hi < ia.hi) {
        hi = ib.hi;
        hiInc = ib.hiInc;
      } else {
        hi = ia.hi;
        hiInc = ia.hiInc && ib.hiInc;
      }
      const iv: Interval = { lo, loInc, hi, hiInc };
      if (intervalNonEmpty(iv)) out.push(iv);
    }
  }
  return normalizeIntervals(out);
}

function unionIntervals(a: Interval[], b: Interval[]): Interval[] {
  return normalizeIntervals([...a, ...b]);
}

function intervalContains(sup: Interval, sub: Interval): boolean {
  const loOk = sup.lo < sub.lo || (sup.lo === sub.lo && (sup.loInc || !sub.loInc));
  const hiOk = sub.hi < sup.hi || (sub.hi === sup.hi && (sup.hiInc || !sub.hiInc));
  return loOk && hiOk;
}

function isSubsetIntervals(sub: Interval[], sup: Interval[]): boolean {
  return sub.every((a) => sup.some((b) => intervalContains(b, a)));
}

function intervalsFromConstantComparison(
  operator: string,
  threshold: number,
  upper: number | null | undefined,
): Interval[] | null {
  if (!Number.isFinite(threshold)) return null;
  const t = normNum(threshold);
  switch (operator) {
    case "eq":
      return [{ lo: t, loInc: true, hi: t, hiInc: true }];
    case "ne":
      return [
        { lo: -Infinity, loInc: false, hi: t, hiInc: false },
        { lo: t, loInc: false, hi: Infinity, hiInc: false },
      ];
    case "gt":
      return [{ lo: t, loInc: false, hi: Infinity, hiInc: false }];
    case "ge":
      return [{ lo: t, loInc: true, hi: Infinity, hiInc: false }];
    case "lt":
      return [{ lo: -Infinity, loInc: false, hi: t, hiInc: false }];
    case "le":
      return [{ lo: -Infinity, loInc: false, hi: t, hiInc: true }];
    case "between": {
      if (upper == null || !Number.isFinite(upper)) return null;
      const u = normNum(upper);
      if (u < t) return null;
      return [{ lo: t, loInc: true, hi: u, hiInc: true }];
    }
    default:
      return null;
  }
}

function canonicalFormulaOperandKey(use: FormulaUse, output: string): string {
  const params = Object.entries(use.parameters ?? {})
    .map(([k, v]) => [k, typeof v === "number" ? normNum(v) : v] as const)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  const inputs = [
    use.inputs.period,
    use.inputs.adjustment,
    Boolean(use.inputs.include_in_progress),
    Math.trunc(Number(use.inputs.window)),
  ];
  const sec = use.security ? `${use.security.market}.${use.security.code}` : null;
  return JSON.stringify(["formula", use.formula_id, output, params, inputs, sec]);
}

function canonicalOperandKey(op: NumericOperand): string | null {
  if (op.kind === "constant") {
    if (!Number.isFinite(op.value)) return null;
    return JSON.stringify(["const", normNum(op.value)]);
  }
  if (op.kind === "field") {
    if (!op.field.trim()) return null;
    const sec = op.security ? `${op.security.market}.${op.security.code}` : null;
    return JSON.stringify(["field", op.namespace, op.field, op.source_node_id ?? null, op.unit_scope, op.unit_id ?? null, sec]);
  }
  if (op.kind === "expression") {
    if (!op.text.trim()) return null;
    const sec = op.security ? `${op.security.market}.${op.security.code}` : null;
    return JSON.stringify(["expression", op.text.trim(), sec, op.input_spec ?? null]);
  }
  if (op.kind === "set_stat") {
    return JSON.stringify(["set_stat", op]);
  }
  if (!op.use.formula_id.trim()) return null;
  return canonicalFormulaOperandKey(op.use, op.output ?? "");
}

type FormulaOutputsRef = Pick<Definition, "formula_id" | "outputs">;

const SIGNAL_DOMAIN: Interval[] = [
  { lo: 0, loInc: true, hi: 0, hiInc: true },
  { lo: 1, loInc: true, hi: 1, hiInc: true },
];

function buildFormulaOutputsMap(
  formulas: readonly FormulaOutputsRef[],
): ReadonlyMap<string, FormulaOutputsRef> {
  return new Map(formulas.map((f) => [f.formula_id, f]));
}

function normalizeSingleComparison(
  left: NumericOperand,
  comparison: Comparison,
  formulaMap: ReadonlyMap<string, FormulaOutputsRef>,
): NormNode | null {
  if (left.kind !== "constant" && comparison.threshold.kind === "constant") {
    if (comparison.operator !== "between" || comparison.upper?.kind === "constant") {
      const opKey = canonicalOperandKey(left);
      if (!opKey) return null;
      const upperVal = comparison.upper?.kind === "constant" ? comparison.upper.value : null;
      let intervals = intervalsFromConstantComparison(
        comparison.operator,
        comparison.threshold.value,
        upperVal,
      );
      if (!intervals) return null;
      if (isSignalOperand(left, formulaMap)) {
        intervals = intersectIntervals(intervals, SIGNAL_DOMAIN);
      }
      return { kind: "interval", operandKey: opKey, intervals };
    }
  }
  if (
    left.kind === "constant" &&
    comparison.operator !== "between" &&
    comparison.threshold.kind !== "constant"
  ) {
    const opKey = canonicalOperandKey(comparison.threshold);
    if (!opKey) return null;
    const flipped = FLIP_OP[comparison.operator];
    if (!flipped) return null;
    let intervals = intervalsFromConstantComparison(flipped, left.value, null);
    if (!intervals) return null;
    if (isSignalOperand(comparison.threshold, formulaMap)) {
      intervals = intersectIntervals(intervals, SIGNAL_DOMAIN);
    }
    return { kind: "interval", operandKey: opKey, intervals };
  }

  let lk = canonicalOperandKey(left);
  let rk = canonicalOperandKey(comparison.threshold);
  if (!lk || !rk) return null;
  if (comparison.operator === "between") {
    if (!comparison.upper) return null;
    const uk = canonicalOperandKey(comparison.upper);
    if (!uk) return null;
    return { kind: "opaque", canonicalKey: JSON.stringify(["between", lk, rk, uk]) };
  }
  let op: string = comparison.operator;
  if ((op === "eq" || op === "ne") && rk < lk) {
    [lk, rk] = [rk, lk];
  } else if (op === "lt" || op === "le") {
    [lk, rk] = [rk, lk];
    op = FLIP_OP[op]!;
  }
  return { kind: "opaque", canonicalKey: JSON.stringify([op, lk, rk]) };
}

function boundJson(v: number): number | string {
  if (v === -Infinity) return "-inf";
  if (v === Infinity) return "inf";
  return normNum(v);
}

function normCanonicalKey(node: NormNode): string {
  if (node.kind === "interval") {
    const ivs = node.intervals.map((iv) => [boundJson(iv.lo), iv.loInc, boundJson(iv.hi), iv.hiInc]);
    return JSON.stringify(["interval", node.operandKey, ivs]);
  }
  if (node.kind === "opaque") {
    return JSON.stringify(["opaque", node.canonicalKey]);
  }
  const childKeys = Array.from(new Set(node.items.map(normCanonicalKey))).sort();
  return JSON.stringify([node.combine, childKeys]);
}

function combineNodes(
  combine: "all" | "any",
  children: NormNode[],
  contradictions: string[],
): NormNode {
  const flat: NormNode[] = [];
  for (const child of children) {
    if (child.kind === "group" && child.combine === combine) {
      flat.push(...child.items);
    } else {
      flat.push(child);
    }
  }

  const intervalByKey = new Map<string, Interval[]>();
  const intervalOrder: string[] = [];
  const others: NormNode[] = [];
  for (const item of flat) {
    if (item.kind === "interval") {
      const prev = intervalByKey.get(item.operandKey);
      if (!prev) {
        intervalByKey.set(item.operandKey, item.intervals);
        intervalOrder.push(item.operandKey);
      } else {
        const merged =
          combine === "all"
            ? intersectIntervals(prev, item.intervals)
            : unionIntervals(prev, item.intervals);
        intervalByKey.set(item.operandKey, merged);
        if (combine === "all" && merged.length === 0) {
          contradictions.push(item.operandKey);
        }
      }
    } else {
      others.push(item);
    }
  }

  const dedupOthers: NormNode[] = [];
  const seenKeys = new Set<string>();
  for (const item of others) {
    const k = normCanonicalKey(item);
    if (!seenKeys.has(k)) {
      seenKeys.add(k);
      dedupOthers.push(item);
    }
  }

  const mergedItems: NormNode[] = intervalOrder.map((k) => ({
    kind: "interval" as const,
    operandKey: k,
    intervals: intervalByKey.get(k)!,
  }));
  mergedItems.push(...dedupOthers);
  if (mergedItems.length === 1) return mergedItems[0]!;
  return { kind: "group", combine, items: mergedItems };
}

function normalizeConditionNode(
  node: ConditionNode,
  contradictions: string[],
  formulaMap: ReadonlyMap<string, FormulaOutputsRef>,
): NormNode | null {
  if (node.kind === "compare") {
    return normalizeSingleComparison(node.left, node.comparison, formulaMap);
  }
  if (node.kind === "formula") {
    if (!node.use.formula_id.trim()) return null;
    if (node.use.outputs.length === 0) {
      const params = Object.entries(node.use.parameters ?? {})
        .map(([k, v]) => [k, normNum(Number(v))] as const)
        .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
      const inputs = [
        node.use.inputs.period,
        node.use.inputs.adjustment,
        Boolean(node.use.inputs.include_in_progress),
        Math.trunc(Number(node.use.inputs.window)),
      ];
      return {
        kind: "opaque",
        canonicalKey: JSON.stringify(["filter", node.use.formula_id, params, inputs]),
      };
    }
    const parts: NormNode[] = [];
    for (const outName of node.use.outputs) {
      const comparison = node.comparisons[outName];
      if (!comparison) return null;
      const singleUse: FormulaUse = { ...node.use, outputs: [outName] };
      const part = normalizeSingleComparison(
        { kind: "formula", use: singleUse, output: outName },
        comparison,
        formulaMap,
      );
      if (!part) return null;
      parts.push(part);
    }
    if (parts.length === 0) return null;
    if (parts.length === 1) return parts[0]!;
    return combineNodes(node.combine, parts, contradictions);
  }
  if (node.items.length === 0) return null;
  const children: NormNode[] = [];
  for (const item of node.items) {
    const norm = normalizeConditionNode(item, contradictions, formulaMap);
    if (!norm) return null;
    children.push(norm);
  }
  return combineNodes(node.combine, children, contradictions);
}

function isUnsatisfiable(node: NormNode): boolean {
  if (node.kind === "interval") return node.intervals.length === 0;
  if (node.kind === "opaque") return false;
  if (node.combine === "all") return node.items.some(isUnsatisfiable);
  return node.items.length > 0 && node.items.every(isUnsatisfiable);
}

function implies(sub: NormNode, sup: NormNode): boolean {
  if (sub.kind === "group" && sub.combine === "any") {
    return sub.items.every((item) => implies(item, sup));
  }
  if (sup.kind === "group" && sup.combine === "all") {
    return sup.items.every((item) => implies(sub, item));
  }
  if (sub.kind === "group" && sub.combine === "all") {
    if (sup.kind === "group" && sup.combine === "any") {
      return sup.items.some((item) => implies(sub, item));
    }
    return sub.items.some((item) => implies(item, sup));
  }
  if (sup.kind === "group" && sup.combine === "any") {
    return sup.items.some((item) => implies(sub, item));
  }
  if (sub.kind === "interval" && sup.kind === "interval" && sub.operandKey === sup.operandKey) {
    return isSubsetIntervals(sub.intervals, sup.intervals);
  }
  return normCanonicalKey(sub) === normCanonicalKey(sup);
}

/**
 * 对条件分流节点的规则列表执行确定性静态诊断（非阻断，不自动重排，不猜测复杂公式）：
 * 识别简单区间矛盾、重复规则以及同参数同因子的确定遮蔽。
 */
export function diagnoseRouteRules(
  rules: readonly RouteRule[],
  mode: RouteConfig["match_mode"],
  formulas: readonly FormulaOutputsRef[] = [],
): RouteRuleDiagnostic[] {
  const formulaMap = buildFormulaOutputsMap(formulas);
  const warnings: RouteRuleDiagnostic[] = [];
  const analyzed: Array<{ rule: RouteRule; norm: NormNode; key: string }> = [];
  for (const rule of rules) {
    const contradictions: string[] = [];
    const norm = normalizeConditionNode(rule.condition, contradictions, formulaMap);
    if (!norm) continue;
    const unsat = isUnsatisfiable(norm);
    if (unsat) {
      warnings.push({
        kind: "contradiction",
        port_id: rule.port_id,
        related_port_id: null,
        message: `规则「${rule.name}」存在简单区间矛盾，该规则无法命中`,
      });
    } else if (contradictions.length > 0) {
      warnings.push({
        kind: "contradiction",
        port_id: rule.port_id,
        related_port_id: null,
        message: `规则「${rule.name}」包含不可同时满足的简单区间条件`,
      });
    }
    const key = normCanonicalKey(norm);
    const dupOf = analyzed.find((prev) => prev.key === key)?.rule;
    if (dupOf) {
      warnings.push({
        kind: "duplicate",
        port_id: rule.port_id,
        related_port_id: dupOf.port_id,
        message: `规则「${rule.name}」与先前规则「${dupOf.name}」条件重复${mode === "exclusive" ? "，将永远不会命中" : ""}`,
      });
    } else if (!unsat && mode === "exclusive") {
      const shadowedBy = analyzed.find((prev) => implies(norm, prev.norm))?.rule;
      if (shadowedBy) {
        warnings.push({
          kind: "shadowed",
          port_id: rule.port_id,
          related_port_id: shadowedBy.port_id,
          message: `规则「${rule.name}」被先前规则「${shadowedBy.name}」确定遮蔽，将永远不会命中`,
        });
      }
    }
    analyzed.push({ rule, norm, key });
  }
  return warnings;
}

/** 收集整张工作流草稿所有条件分流节点的非阻断规则诊断警告。 */
export function diagnoseGraph(
  g: Graph,
  formulas: readonly FormulaOutputsRef[] = [],
): GraphWarning[] {
  const warnings: GraphWarning[] = [];
  for (const node of g.nodes) {
    if (node.config.kind !== "route") continue;
    for (const d of diagnoseRouteRules(node.config.rules, node.config.match_mode, formulas)) {
      warnings.push({
        kind: d.kind,
        message: d.message,
        node_id: node.node_id,
        port_id: d.port_id,
        related_port_id: d.related_port_id ?? null,
      });
    }
  }
  return warnings;
}

/** 递归收集条件树中当前上游路径不支持的标量字段类型（名次/得分/来源策略命中数），按固定顺序去重返回。 */
export function unavailableScalarsInCondition(
  node: ConditionNode,
  ranked: boolean,
  scored: boolean,
  hasStrategyHitCount = true,
): ("rank" | "score" | "strategy_hit_count")[] {
  const missing = new Set<"rank" | "score" | "strategy_hit_count">();
  const checkOp = (op: NumericOperand | null | undefined) => {
    const scalar = isScalarFieldRef(op);
    if (!scalar) return;
    if (scalar === "rank" && !ranked) missing.add("rank");
    if (scalar === "score" && !scored) missing.add("score");
    if (scalar === "strategy_hit_count" && !hasStrategyHitCount) missing.add("strategy_hit_count");
  };
  const checkComparison = (cmp: Comparison) => {
    checkOp(cmp.threshold);
    if (cmp.operator === "between") checkOp(cmp.upper);
  };
  const walk = (cur: ConditionNode) => {
    if (cur.kind === "group") {
      for (const item of cur.items) walk(item);
      return;
    }
    if (cur.kind === "compare") {
      checkOp(cur.left);
      checkComparison(cur.comparison);
      return;
    }
    if (cur.kind === "formula") {
      for (const cmp of Object.values(cur.comparisons)) checkComparison(cmp);
    }
  };
  walk(node);
  const ordered: ("rank" | "score" | "strategy_hit_count")[] = [];
  if (missing.has("rank")) ordered.push("rank");
  if (missing.has("score")) ordered.push("score");
  if (missing.has("strategy_hit_count")) ordered.push("strategy_hit_count");
  return ordered;
}

/** 将缺失的标量字段能力列表格式化为面向用户的中文标签。 */
export function unavailableScalarsLabel(missing: readonly ("rank" | "score" | "strategy_hit_count")[]): string {
  return missing
    .map((kind) =>
      kind === "rank" ? "排序名次" : kind === "score" ? "排序得分" : "来源策略命中数",
    )
    .join("、");
}
