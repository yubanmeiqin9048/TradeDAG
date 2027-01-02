import type { Definition } from "@/shared/api/resources";
import { fieldLabel, getTradeRules } from "@/shared/lib/field-catalog";
import {
  defaultConfirmation,
  emptyConditionGroup,
  getRouteReservedPortIds,
  isSignalOperand,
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
  type PortDescriptor,
  type RouteDiagnosticKind,
  type RouteRule,
  type ValueSpec,
} from "./graph";
import { COMPARISON_OP_SIGN, formatValueWithUnit } from "@/shared/lib/labels";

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

export function getRouteReservedRuleNames(): ReadonlySet<string> {
  return new Set(getTradeRules().route_reserved_rule_names);
}

export function formulaText(use: FormulaUse, formulas: readonly Definition[]): string {
  const def = formulas.find((f) => f.formula_id === use.formula_id);
  if (!def) return use.formula_id || "未选公式";
  const name = def.name.split(" · ").pop() || def.name;
  const args = def.parameters.map((p) => {
    const val = use.parameters[p.name];
    return val != null ? operandText(val, formulas) : String(p.default);
  });
  const output = use.outputs.join("、");
  const out = def.outputs.length > 1 && output ? `.${output}` : "";
  const sec = use.security ? `@${use.security.market}.${use.security.code}` : "";
  return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}${sec}`;
}

export function fieldOperandText(op: Extract<ValueSpec, { kind: "field" }>): string {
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

export function operandText(op: ValueSpec, formulas: readonly Definition[] = []): string {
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
  return formulaText(op.use, formulas);
}

export function comparisonText(
  comparison: Comparison,
  formulas: readonly Definition[] = [],
  isSignal = false,
): string {
  if (isSignal) {
    const expected = signalComparisonValue(comparison);
    if (expected !== null) return `= ${expected ? "是" : "否"}`;
  }
  if (comparison.operator === "between") {
    return `∈ [${operandText(comparison.threshold, formulas)}, ${operandText(comparison.upper ?? comparison.threshold, formulas)}]`;
  }
  return `${COMPARISON_OP_SIGN[comparison.operator]} ${operandText(comparison.threshold, formulas)}`;
}

export function conditionSummary(cond: RouteCondition, formulas: readonly Definition[]): string {
  if (cond.kind === "group") {
    if (!cond.items.length) return "空条件组";
    const parts = cond.items.map((item) =>
      item.kind === "group" ? `(${conditionSummary(item, formulas)})` : conditionSummary(item, formulas),
    );
    return parts.join(cond.combine === "all" ? " 且 " : " 或 ");
  }
  return `${operandText(cond.left, formulas)} ${comparisonText(cond.comparison, formulas, isSignalOperand(cond.left, formulas))}`;
}

export function ruleSummary(
  rule: Pick<RouteRule, "condition">,
  formulas: readonly Definition[],
): string {
  if (!rule.condition.items.length) return "未配置条件";
  return conditionSummary(rule.condition, formulas);
}

function isOperandConfigured(op: ValueSpec): boolean {
  if (op.kind === "formula") return Boolean(op.use.formula_id.trim());
  if (op.kind === "expression") return Boolean(op.text.trim());
  if (op.kind === "field") return Boolean(op.field.trim());
  return true;
}

function isGroupConfigured(group: ConditionGroup): boolean {
  return group.items.some((c) => {
    if (c.kind === "group") return isGroupConfigured(c);
    return (
      isOperandConfigured(c.left) &&
      isOperandConfigured(c.comparison.threshold) &&
      (c.comparison.operator !== "between" || (c.comparison.upper != null && isOperandConfigured(c.comparison.upper)))
    );
  });
}

export function isRuleConditionConfigured(rule: Pick<RouteRule, "condition">): boolean {
  return isGroupConfigured(rule.condition);
}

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

export interface RouteRuleDiagnostic {
  kind: RouteDiagnosticKind;
  port_id: string;
  related_port_id?: string | null;
  message: string;
}
