/**
 * 条件分流（RouteNode）多路规则的纯逻辑辅助：
 * 条件摘要格式化、默认自动命名与同节点唯一性校验、安全复制/重排/删除规则、
 * 以及特殊出口（兜底「其他」等）在画布上的显隐判定。
 * 画布卡片、属性面板与图编辑器共用此模块，避免逻辑漂移。
 */
import type { Definition } from "@/api/resources";
import { fieldLabel, getTradeRules } from "@/lib/field-catalog";
import {
  defaultConfirmation,
  emptyConditionGroup,
  getRouteReservedPortIds,
  isScalarFieldRef,
  isSignalOperand,
  isSignalOutput,
  newId,
  outputPorts,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  SET_STAT_LABELS,
  signalComparisonValue,
  type Comparison,
  type ConditionGroup,
  type ConditionNode,
  type Edge,
  type FormulaUse,
  type Graph,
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

/** 同一条件分流节点内禁止普通规则使用的固定特殊出口名称（由后端 field-catalog 统一下发）。 */
export function getRouteReservedRuleNames(): ReadonlySet<string> {
  return new Set(getTradeRules().route_reserved_rule_names);
}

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

export function fieldOperandText(op: Extract<NumericOperand, { kind: "field" }>): string {
  const base =
    op.namespace === "computed"
      ? op.field || "未选计算字段"
      : fieldLabel(op.namespace, op.field) ?? (op.field || "未选字段");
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
  const reserved = getRouteReservedRuleNames();
  const trimmed = base.trim();
  const root = !trimmed || reserved.has(trimmed) ? "规则" : trimmed;
  if (!existingNames.has(root) && !reserved.has(root)) {
    return root;
  }
  for (let n = 2; ; n += 1) {
    const candidate = `${root} (${n})`;
    if (!existingNames.has(candidate) && !reserved.has(candidate)) {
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
  if (getRouteReservedRuleNames().has(clean)) {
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
  const reserved = getRouteReservedPortIds();
  for (;;) {
    const candidate = newId("rule");
    if (!used.has(candidate) && !reserved.has(candidate)) {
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
  if (portId === ROUTE_OTHER_PORT_ID || getRouteReservedPortIds().has(portId)) {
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
