/**
 * 工作流图草稿、端口描述、连线结构检查、子图操作与自动排版。
 * 完整语义校验、规则诊断与可用字段目录统一由后端 /inspect 与 /fields 裁决。
 */
import type { Definition } from "@/api/resources";
import type { components } from "@/api/schema";
import { getNodeTemplates, getNodeTypes, getSecurityRules, getTradeRules } from "@/lib/field-catalog";

type S = components["schemas"];

export type CanvasAnnotation = S["CanvasAnnotation"];
export type AnnotationKind = S["AnnotationKind"];
export type AnnotationColor = S["AnnotationColor"];
export type Graph = Omit<S["Graph-Input"], "annotations"> & { annotations?: CanvasAnnotation[] };
export type GraphWarning = S["GraphWarning"];
export type RouteDiagnosticKind = S["RouteDiagnosticKind"];
export type DraftNode = S["Node-Input"];
export type NodeConfig = DraftNode["config"];
export type NodeKind = NodeConfig["kind"];
export type Edge = S["Edge"];
export type PortDescriptor = S["PortDescriptor"];
export type FormulaUse = S["FormulaUse-Input"];
export type ValueUnit = S["ValueUnit"];
export type FieldNamespace = S["FieldNamespace"];
export type ValueSpec = S["ValueSpec-Input"];
export type ConstantValue = S["ConstantValue"];
export type FieldRefValue = S["FieldRefValue-Input"];
export type ExpressionValue = S["ExpressionValue-Input"];
export type FormulaOutputValue = S["FormulaOutputValue-Input"];
export type SetStatKind = S["SetStatKind"];
export type SetStatValue = S["SetStatValue-Input"];
export type SetStatSummary = S["SetStatSummary"];
export type SortNode = Extract<NodeConfig, { kind: "sort" }>;
export type TakeNode = Extract<NodeConfig, { kind: "take" }>;
export type ComputeFieldSpec = S["ComputeFieldSpec-Input"];
export type ComputedField = S["ComputedField-Input"];
export type ComputedFormulaOutputs = S["ComputedFormulaOutputs-Input"];
export type ComputeNode = S["ComputeNode-Input"];
export type ConstantOperand = ConstantValue;
export type FormulaOperand = FormulaOutputValue;
export type FieldOperand = FieldRefValue;
export type NumericOperand = ValueSpec;
export type ConfirmationRule = S["ConfirmationRule"];
export type PassMode = S["PassMode"];
export type Comparison = S["Comparison-Input"];
export type ComparisonMeasurement = S["ComparisonMeasurement"];
export type CompareCondition = S["CompareCondition-Input"];
export type ConditionGroup = S["ConditionGroup-Input"];
export type ConditionNode = S["ConditionNode-Input"];
export type ConditionStatus = S["ConditionStatus"];
export type ConditionEvaluation = S["ConditionEvaluation"];
export type RuleEvaluation = S["RuleEvaluation"];
export type RouteRule = S["RouteRule-Input"];
export type InputSpec = S["InputSpec"];
export type TradeRule = S["TradeRule-Input"];
export type TradeAction = S["TradeAction"];
export type TradeUnitScope = S["TradeUnitScope"];
export type TradeSizing = S["TradeSizing-Input"];
export type ShortagePolicy = S["ShortagePolicy"];
export type TradeNodeConfig = Extract<NodeConfig, { kind: "trade" }>;

export const ROUTE_OTHER_PORT_ID = "other";
export const ROUTE_INCOMPUTABLE_PORT_ID = "incomputable";

/** 同一条件分流节点保留的固定端口 ID 集合（由后端 field-catalog 统一下发）。 */
export function getRouteReservedPortIds(): ReadonlySet<string> {
  return new Set(getTradeRules().route_reserved_port_ids);
}

export function newId(prefix: string): string {
  return `${prefix}-${crypto.randomUUID().replace(/-/g, "").slice(0, 10)}`;
}

/** 创建空画布。 */
export function blankGraph(): Graph {
  return { nodes: [], edges: [], annotations: [] };
}

/** 创建分组框或便签注释。 */
export function createAnnotation(
  kind: AnnotationKind,
  pos: { x: number; y: number },
  opts?: Partial<Pick<CanvasAnnotation, "width" | "height" | "title" | "body" | "color">>,
): CanvasAnnotation {
  return {
    annotation_id: newId(kind === "group" ? "grp" : "note"),
    kind,
    x: snapCoord(pos.x),
    y: snapCoord(pos.y),
    width: opts?.width ?? (kind === "group" ? 560 : 240),
    height: opts?.height ?? (kind === "group" ? 280 : 128),
    title: opts?.title ?? (kind === "group" ? "新建分组" : "便签"),
    body: opts?.body ?? "",
    color: opts?.color ?? (kind === "group" ? "indigo" : "amber"),
  };
}

/** 更新画布注释属性。 */
export function updateAnnotation(
  g: Graph,
  annotationId: string,
  patch: Partial<CanvasAnnotation>,
): Graph {
  const list = g.annotations ?? [];
  if (!list.some((a) => a.annotation_id === annotationId)) return g;
  return {
    ...g,
    annotations: list.map((a) => (a.annotation_id === annotationId ? { ...a, ...patch } : a)),
  };
}

/** 删除画布注释。 */
export function removeAnnotation(g: Graph, annotationId: string): Graph {
  const list = g.annotations ?? [];
  if (!list.some((a) => a.annotation_id === annotationId)) return g;
  return {
    ...g,
    annotations: list.filter((a) => a.annotation_id !== annotationId),
  };
}

export function defaultInputs(): InputSpec {
  return structuredClone(getNodeTemplates().default_inputs);
}

export function emptyUse(): FormulaUse {
  return {
    formula_id: "",
    outputs: [],
    parameters: {},
    inputs: defaultInputs(),
  };
}

export function constantOperand(value = 0, unit: ValueUnit = "number"): ConstantValue {
  return { kind: "constant", value, unit };
}

export function fieldRefOperand(
  namespace: FieldNamespace,
  field: string,
  opts: Partial<Omit<FieldRefValue, "kind" | "namespace" | "field">> = {},
): FieldRefValue {
  return {
    kind: "field",
    namespace,
    field,
    unit_scope: "current",
    ...opts,
  };
}

export function expressionOperand(
  text = "",
  opts: Partial<Omit<ExpressionValue, "kind" | "text">> = {},
): ExpressionValue {
  return { kind: "expression", text, ...opts };
}

export function formulaOperand(
  use: FormulaUse = emptyUse(),
  output: string | null = "",
): FormulaOutputValue {
  return { kind: "formula", use, output };
}

export function scalarOperand(value: "score" | "rank" | "strategy_hit_count"): FieldRefValue {
  return fieldRefOperand(value === "strategy_hit_count" ? "source" : "sort", value);
}

export const SET_STAT_LABELS: Record<SetStatKind, string> = {
  count: "成员数",
  match_count: "满足条件数",
  match_ratio: "满足条件占比",
  sum: "合计",
  avg: "平均值",
  max: "最大值",
  min: "最小值",
  share_of_sum: "个体占总和比例",
};

export function setStatOperand(
  stat: SetStatKind = "count",
  opts: {
    target?: ValueSpec | null;
    condition?: ConditionGroup | null;
    fallback?: ValueSpec | null;
  } = {},
): SetStatValue {
  if (stat === "count") {
    return { kind: "set_stat", stat, target: null, condition: null, fallback: opts.fallback ?? null };
  }
  if (stat === "match_count" || stat === "match_ratio") {
    const defaultCond: ConditionGroup = opts.condition ?? {
      kind: "group",
      combine: "all",
      items: [
        {
          kind: "compare",
          left: fieldRefOperand("market", "change_pct"),
          comparison: { operator: "gt", threshold: constantOperand(0, "percent"), upper: null },
        },
      ],
    };
    return { kind: "set_stat", stat, target: null, condition: defaultCond, fallback: opts.fallback ?? null };
  }
  return {
    kind: "set_stat",
    stat,
    target: opts.target ?? fieldRefOperand("market", "last"),
    condition: null,
    fallback: opts.fallback ?? null,
  };
}

export function defaultComputedField(name = "指标1"): ComputedField {
  return {
    kind: "field",
    name,
    value: expressionOperand(""),
    unit: "number",
  };
}

export function defaultComputedFormulaOutputs(): ComputedFormulaOutputs {
  return {
    kind: "formula_outputs",
    use: emptyUse(),
    aliases: {},
  };
}

export function isScalarFieldRef(
  op: ValueSpec | null | undefined,
): "rank" | "score" | "strategy_hit_count" | null {
  if (!op || op.kind !== "field") return null;
  if (op.namespace === "source" && op.field === "strategy_hit_count") return "strategy_hit_count";
  if (op.namespace === "sort" && (op.field === "rank" || op.field === "score")) return op.field;
  return null;
}

export function fieldOperand(
  namespace: FieldOperand["namespace"],
  field: string,
  unitScope: FieldOperand["unit_scope"] = "current",
  unitId: string | null = null,
): FieldOperand {
  return { kind: "field", namespace, field, unit_scope: unitScope, unit_id: unitId };
}

export function defaultConfirmation(): ConfirmationRule {
  return structuredClone(getNodeTemplates().default_confirmation);
}

export function defaultComparison(): Comparison {
  return { operator: "gt", threshold: constantOperand(0), upper: null };
}

export function signalComparison(expected = true): Comparison {
  return { operator: "eq", threshold: constantOperand(expected ? 1 : 0), upper: null };
}

/** 若比较规则符合信号输出的是/否判断（= 1 或 = 0），返回对应布尔值，否则返回 null。 */
export function signalComparisonValue(comparison: Comparison): boolean | null {
  if (comparison.operator !== "eq" || comparison.upper != null || comparison.threshold.kind !== "constant") {
    return null;
  }
  if (comparison.threshold.value === 1) return true;
  if (comparison.threshold.value === 0) return false;
  return null;
}

export function isSignalOutput(
  def: Pick<Definition, "outputs"> | undefined,
  output: string,
): boolean {
  return def?.outputs.some((o) => o.name === output && o.kind === "signal") ?? false;
}

/** 按选定输出合并后端下发的公式输入需求；未指定输出或无独立输出需求时使用公式整体需求。 */
export function resolveDefinitionInputRequirement(
  def: Pick<Definition, "outputs" | "input_requirement"> | undefined,
  selectedOutputs?: readonly string[],
): S["FormulaInputRequirement"] {
  const fallback: S["FormulaInputRequirement"] = def?.input_requirement ?? {
    mode: "kline",
    uses_history: true,
    uses_event_fields: false,
    uses_dragon_board: false,
    uses_position_fields: false,
    minimum_bars: 1,
  };
  if (!def || !selectedOutputs || selectedOutputs.length === 0 || def.outputs.length === 0) {
    return fallback;
  }
  const byName = new Map(def.outputs.map((o) => [o.name.toUpperCase(), o.input_requirement]));
  const reqs: S["FormulaInputRequirement"][] = [];
  for (const name of selectedOutputs) {
    const req = byName.get(name.toUpperCase());
    if (!req) return fallback;
    reqs.push(req);
  }
  const usesEventFields = reqs.some((r) => r.uses_event_fields);
  const usesPositionFields = reqs.some((r) => r.uses_position_fields);
  const minimumBars = reqs.reduce((acc, r) => Math.max(acc, r.minimum_bars), 0);
  if (reqs.some((r) => r.mode === "closed_day")) {
    return {
      mode: "closed_day",
      uses_history: reqs.some((r) => r.uses_history),
      uses_event_fields: usesEventFields,
      uses_dragon_board: reqs.some((r) => r.uses_dragon_board),
      uses_position_fields: usesPositionFields,
      minimum_bars: minimumBars,
    };
  }
  if (reqs.some((r) => r.mode === "kline")) {
    return {
      mode: "kline",
      uses_history: reqs.some((r) => r.uses_history),
      uses_event_fields: usesEventFields,
      uses_dragon_board: false,
      uses_position_fields: usesPositionFields,
      minimum_bars: minimumBars,
    };
  }
  return {
    mode: "none",
    uses_history: false,
    uses_event_fields: false,
    uses_dragon_board: false,
    uses_position_fields: usesPositionFields,
    minimum_bars: 0,
  };
}

export function isSignalFormulaOutput(
  formulaId: string,
  output: string,
  formulas:
    | readonly Pick<Definition, "formula_id" | "outputs">[]
    | ReadonlyMap<string, Pick<Definition, "outputs">>,
): boolean {
  if (!formulaId || !output) return false;
  const def = Array.isArray(formulas)
    ? formulas.find((f) => f.formula_id === formulaId)
    : (formulas as ReadonlyMap<string, Pick<Definition, "outputs">>).get(formulaId);
  return isSignalOutput(def, output);
}

export function isSignalOperand(
  op: NumericOperand,
  formulas:
    | readonly Pick<Definition, "formula_id" | "outputs">[]
    | ReadonlyMap<string, Pick<Definition, "outputs">>,
): boolean {
  if (op.kind !== "formula" || !op.use.formula_id) return false;
  const outName = (op.output ?? "").trim();
  if (outName) return isSignalFormulaOutput(op.use.formula_id, outName, formulas);
  const def = Array.isArray(formulas)
    ? formulas.find((f) => f.formula_id === op.use.formula_id)
    : (formulas as ReadonlyMap<string, Pick<Definition, "outputs">>).get(op.use.formula_id);
  return def !== undefined && def.outputs.length === 0;
}

export function emptyCompareCondition(left: NumericOperand = formulaOperand()): CompareCondition {
  return { kind: "compare", left, comparison: defaultComparison() };
}

export function emptyConditionGroup(
  combine: "all" | "any" = "all",
  withItem = true,
): ConditionGroup {
  return {
    kind: "group",
    combine,
    items: withItem ? [emptyCompareCondition()] : [],
  };
}

export function defaultRouteRule(portId = "rule-1", name = "满足"): RouteRule {
  return {
    port_id: portId,
    name,
    condition: emptyConditionGroup("all"),
    custom_name: false,
    confirmation: defaultConfirmation(),
    pass_mode: "every_match",
  };
}

export type ScheduleConfig = Extract<NodeConfig, { kind: "trigger" }>["schedule"];
export type ScheduleMode = ScheduleConfig["mode"];

export function defaultSchedule(mode: ScheduleMode): ScheduleConfig {
  return structuredClone(getNodeTemplates().schedules[mode]) as ScheduleConfig;
}

export function defaultPricingForMode(mode: TradeRule["pricing"]["mode"]): TradeRule["pricing"] {
  return structuredClone(getNodeTemplates().pricings[mode]) as TradeRule["pricing"];
}

export function defaultPricing(action?: TradeAction): TradeRule["pricing"] {
  return structuredClone(getNodeTemplates().action_default_pricings[action ?? "buy"]) as TradeRule["pricing"];
}

export function defaultRule(action?: TradeAction): TradeRule {
  const baseTrade = getNodeTypes().find((t) => t.kind === "trade")?.default_config;
  const baseRule =
    baseTrade && baseTrade.kind === "trade"
      ? (structuredClone(baseTrade.rule) as TradeRule)
      : {
          priority: 0,
          pricing: defaultPricing(action),
          confirmation: "manual" as const,
          shortage_policy: "best_effort" as const,
          opening_auction: false,
          closing_auction: false,
          pre_submit: false,
        };
  return { ...baseRule, pricing: defaultPricing(action) };
}

const REBALANCE_MODES: ReadonlySet<TradeSizing["mode"]> = new Set([
  "target_shares",
  "target_value",
  "target_weight_pct",
  "equal_weight_batch",
]);

export function defaultSizingForMode(mode: TradeSizing["mode"], previous?: TradeSizing): TradeSizing {
  const tmpl = structuredClone(getNodeTemplates().trade_sizings[mode]) as TradeSizing;
  const prevShares =
    previous?.value?.kind === "constant" && previous.value.unit === "shares" ? previous.value.value : undefined;
  if (mode === "fixed_shares" && typeof prevShares === "number" && Number.isInteger(prevShares) && prevShares > 0) {
    tmpl.value = constantOperand(prevShares, "shares");
  } else if (
    mode === "target_shares" &&
    typeof prevShares === "number" &&
    Number.isInteger(prevShares) &&
    prevShares >= 0
  ) {
    tmpl.value = constantOperand(prevShares, "shares");
  }
  if (REBALANCE_MODES.has(mode) && previous) {
    tmpl.direction = previous.direction ?? tmpl.direction;
    tmpl.min_delta = previous.min_delta ?? tmpl.min_delta;
    tmpl.min_delta_unit = previous.min_delta_unit ?? tmpl.min_delta_unit;
  }
  return tmpl;
}

export function defaultTradeSizing(action: TradeAction, previous?: TradeSizing): TradeSizing {
  const base = getNodeTemplates().action_default_sizings[action];
  return defaultSizingForMode(base.mode, previous);
}

export const ENTRY_DURATIONS = [
  { key: "run_seconds", label: "最长轮次", hint: "从实际接纳本轮起算" },
  { key: "result_seconds", label: "实时结果有效期", hint: "从实时输入的原始采集时点起算" },
  { key: "plan_seconds", label: "计划有效期", hint: "从计划生成起算，输入或轮次较早到期时提前截止" },
] as const;

export function defaultConfig(
  ...[kind, mode]:
    | [NodeKind]
    | ["route", S["RouteNode-Input"]["match_mode"]?]
    | ["trade", TradeAction?]
): NodeConfig {
  const entry = getNodeTypes().find((t) => t.kind === kind);
  if (!entry) {
    throw new Error(`Unknown node kind in catalog: ${kind}`);
  }
  const cloned = structuredClone(entry.default_config) as NodeConfig;
  if (cloned.kind === "route") {
    const matchMode = (mode as S["RouteNode-Input"]["match_mode"] | undefined) ?? cloned.match_mode;
    return {
      ...cloned,
      match_mode: matchMode,
      rules: [defaultRouteRule()],
    };
  }
  if (cloned.kind === "compute" && cloned.fields.length === 0) {
    return { ...cloned, fields: [defaultComputedField()] };
  }
  if (cloned.kind === "sort" && cloned.terms.length === 0) {
    return { ...cloned, terms: [{ value: formulaOperand(), direction: "descending", weight: 1 }] };
  }
  if (cloned.kind === "trade" && mode && mode !== cloned.action) {
    const action = mode as TradeAction;
    return {
      ...cloned,
      action,
      unit_scope: action === "sell" ? "inherit" : "fixed",
      sizing: defaultTradeSizing(action),
      rule: { ...cloned.rule, pricing: defaultPricing(action) },
    };
  }
  return cloned;
}

export function isTerminal(kind: NodeKind): boolean {
  return kind === "trade" || kind === "cancel" || kind === "watchlist_write";
}

export function isStart(kind: NodeKind): boolean {
  return kind === "source" || kind === "watchlist" || kind === "positions" || kind === "open_orders" || kind === "securities";
}

const STOCKS_DATA_TYPES: Array<"stocks"> = ["stocks"];

/**
 * 识别普通 A 股代码对应的沪深市场；非受支持普通股代码返回 undefined（前缀由后端 field-catalog 下发）。
 */
export function stockMarketForCode(code: string): "SH" | "SZ" | undefined {
  if (!/^\d{6}$/.test(code)) return undefined;
  const rules = getSecurityRules();
  if (rules.sh_stock_prefixes.some((p) => code.startsWith(p))) return "SH";
  if (rules.sz_stock_prefixes.some((p) => code.startsWith(p))) return "SZ";
  return undefined;
}

/**
 * 识别沪深二级市场竞价场内 ETF 代码对应的市场（沪市强制校验末位字符，前缀与末位约束由后端 field-catalog 下发）。
 */
export function etfMarketForCode(code: string): "SH" | "SZ" | undefined {
  if (!/^\d{6}$/.test(code)) return undefined;
  const rules = getSecurityRules();
  if (
    rules.sh_etf_prefixes.some((p) => code.startsWith(p)) &&
    code.endsWith(rules.sh_etf_suffix)
  ) {
    return "SH";
  }
  if (rules.sz_etf_prefixes.some((p) => code.startsWith(p))) return "SZ";
  return undefined;
}

/**
 * 识别标的范围内的沪深普通 A 股或场内 ETF 代码对应的交易所；范围外代码返回 undefined。
 */
export function marketForCode(code: string): "SH" | "SZ" | undefined {
  return stockMarketForCode(code) ?? etfMarketForCode(code);
}

/** 判断 6 位代码是否属于标的范围内的沪深场内 ETF。 */
export function isEtfCode(code: string): boolean {
  return etfMarketForCode(code) !== undefined;
}

/** 判断证券（市场 + 6 位代码）是否属于标的范围内的沪深场内 ETF。 */
export function isEtfSecurity(
  security: { market: string; code: string } | null | undefined,
): boolean {
  if (!security) return false;
  return etfMarketForCode(security.code) === security.market;
}

/** 识别行情参考证券（沪深普通 A 股、场内 ETF 或参考指数，前缀由后端 field-catalog 下发）。 */
export function isMarketReferenceCode(market: "SH" | "SZ", code: string): boolean {
  if (!/^\d{6}$/.test(code)) return false;
  if (marketForCode(code) === market) return true;
  const rules = getSecurityRules();
  if (market === "SH" && rules.sh_index_prefixes.some((p) => code.startsWith(p))) return true;
  if (market === "SZ" && rules.sz_index_prefixes.some((p) => code.startsWith(p))) return true;
  return false;
}

/** 按可交易证券前缀优先、参考指数次之推断 6 位参考证券代码对应的交易所；均不匹配时返回 undefined。 */
export function inferReferenceMarket(code: string): "SH" | "SZ" | undefined {
  return (
    marketForCode(code) ??
    (isMarketReferenceCode("SZ", code)
      ? "SZ"
      : isMarketReferenceCode("SH", code)
        ? "SH"
        : undefined)
  );
}

export function isEventSchedule(
  schedule: Extract<NodeConfig, { kind: "trigger" }>["schedule"],
): boolean {
  return schedule.mode === "watchlist_event" || schedule.mode === "order_event";
}

/**
 * 返回指定节点配置声明的全部输入与输出端口。
 * 固定端口直接读取后端 field-catalog 下发的 node_types / node_templates，仅按 route.rules 展开动态规则出口。
 */
export function nodePorts(config: NodeConfig): PortDescriptor[] {
  const templates = getNodeTemplates();
  if (config.kind === "trigger") {
    return structuredClone(
      templates.trigger_ports[isEventSchedule(config.schedule) ? "event" : "timed"] ?? [],
    );
  }
  if (config.kind === "set") {
    return structuredClone(templates.set_ports[config.operation] ?? []);
  }
  if (config.kind === "route") {
    const fixed = templates.route_fixed_ports;
    const ins = fixed.filter((p) => p.direction === "in");
    const outs = fixed.filter((p) => p.direction === "out");
    const dynamicRules: PortDescriptor[] = config.rules.map((rule, idx) => ({
      port_id: rule.port_id,
      direction: "out",
      edge_kind: "data",
      label: rule.name.trim() || `规则 ${idx + 1}`,
      data_types: [...STOCKS_DATA_TYPES],
      min_edges: 0,
      max_edges: null,
      dynamic: true,
    }));
    return [...structuredClone(ins), ...dynamicRules, ...structuredClone(outs)];
  }
  const nodeType = getNodeTypes().find((t) => t.kind === config.kind);
  return structuredClone(nodeType?.ports ?? []);
}

export function inputPorts(config: NodeConfig): PortDescriptor[] {
  return nodePorts(config).filter((p) => p.direction === "in");
}

export function outputPorts(config: NodeConfig): PortDescriptor[] {
  return nodePorts(config).filter((p) => p.direction === "out");
}

export function findPort(config: NodeConfig, portId: string): PortDescriptor | undefined {
  return nodePorts(config).find((p) => p.port_id === portId);
}

export function defaultOutputPort(config: NodeConfig): PortDescriptor | undefined {
  return outputPorts(config)[0];
}

/** 返回目标节点上与指定输出端口兼容且仍有容量的全部输入端口；多于一个时代表输入角色有歧义。 */
export function compatibleInputPorts(
  g: Pick<Graph, "edges">,
  targetNode: Pick<DraftNode, "node_id" | "config">,
  sourcePort: PortDescriptor,
): PortDescriptor[] {
  const candidates = inputPorts(targetNode.config).filter((p) => {
    if (p.edge_kind !== sourcePort.edge_kind) return false;
    if (p.edge_kind === "data" && !p.data_types.some((t) => sourcePort.data_types.includes(t))) return false;
    return true;
  });
  return candidates.filter((p) => {
    const count = g.edges.filter(
      (e) => e.target_node_id === targetNode.node_id && e.target_port_id === p.port_id,
    ).length;
    return p.max_edges == null || count < p.max_edges;
  });
}

/** 为快捷追加或拖到节点主体时选取首个兼容且仍有容量的输入端口。 */
export function defaultInputPort(
  g: Pick<Graph, "edges">,
  targetNode: Pick<DraftNode, "node_id" | "config">,
  sourcePort: PortDescriptor,
): PortDescriptor | undefined {
  const available = compatibleInputPorts(g, targetNode, sourcePort);
  if (available.length > 0) return available[0];
  return inputPorts(targetNode.config).find((p) => {
    if (p.edge_kind !== sourcePort.edge_kind) return false;
    if (p.edge_kind === "data" && !p.data_types.some((t) => sourcePort.data_types.includes(t))) return false;
    return true;
  });
}

function createsDataCycle(
  g: Pick<Graph, "edges">,
  sourceNodeId: string,
  targetNodeId: string,
  ignoreEdgeId?: string,
): boolean {
  if (sourceNodeId === targetNodeId) return true;
  const out = new Map<string, string[]>();
  for (const e of g.edges) {
    if (e.kind !== "data" || e.edge_id === ignoreEdgeId) continue;
    const list = out.get(e.source_node_id) ?? [];
    list.push(e.target_node_id);
    out.set(e.source_node_id, list);
  }
  const visited = new Set<string>([targetNodeId]);
  const queue = [targetNodeId];
  while (queue.length > 0) {
    const cur = queue.shift()!;
    for (const next of out.get(cur) ?? []) {
      if (next === sourceNodeId) return true;
      if (!visited.has(next)) {
        visited.add(next);
        queue.push(next);
      }
    }
  }
  return false;
}

export type ConnectCheck = { ok: true; kind: Edge["kind"] } | { ok: false; reason: string };

/** 画布即时结构连线校验：检查端口存在性、方向、连线类型、数据类型、端口容量、重复端口对与循环；语义规则统一由后端 /inspect 裁决。 */
export function canConnectPorts(
  g: Pick<Graph, "nodes" | "edges">,
  sourceNodeId: string,
  sourcePortId: string,
  targetNodeId: string,
  targetPortId: string,
  opts?: { ignoreEdgeId?: string },
): ConnectCheck {
  const ignoreEdgeId = opts?.ignoreEdgeId;
  const activeEdges = ignoreEdgeId ? g.edges.filter((e) => e.edge_id !== ignoreEdgeId) : g.edges;

  const sourceNode = g.nodes.find((n) => n.node_id === sourceNodeId);
  const targetNode = g.nodes.find((n) => n.node_id === targetNodeId);
  if (!sourceNode || !targetNode) return { ok: false, reason: "连线两端节点不存在" };
  if (sourceNodeId === targetNodeId) return { ok: false, reason: "图中不能有循环" };

  const sourcePort = findPort(sourceNode.config, sourcePortId);
  if (!sourcePort) return { ok: false, reason: "起点输出端口不存在" };
  if (sourcePort.direction !== "out") return { ok: false, reason: "连线起点必须是输出端口" };

  const targetPort = findPort(targetNode.config, targetPortId);
  if (!targetPort) return { ok: false, reason: "终点输入端口不存在" };
  if (targetPort.direction !== "in") return { ok: false, reason: "连线终点必须是输入端口" };

  if (sourcePort.edge_kind !== targetPort.edge_kind) {
    return { ok: false, reason: "连线类型与端口不匹配" };
  }

  if (
    activeEdges.some(
      (e) =>
        e.source_node_id === sourceNodeId &&
        e.source_port_id === sourcePortId &&
        e.target_node_id === targetNodeId &&
        e.target_port_id === targetPortId,
    )
  ) {
    return { ok: false, reason: "同一对端口不能重复连线" };
  }

  const incomingCount = activeEdges.filter(
    (e) => e.target_node_id === targetNodeId && e.target_port_id === targetPortId,
  ).length;
  if (targetPort.max_edges != null && incomingCount >= targetPort.max_edges) {
    return { ok: false, reason: `端口「${targetPort.label}」最多允许 ${targetPort.max_edges} 条连线` };
  }

  if (sourcePort.edge_kind === "data") {
    if (!sourcePort.data_types.some((t) => targetPort.data_types.includes(t))) {
      return { ok: false, reason: "端口数据类型不匹配" };
    }
    if (createsDataCycle(g, sourceNodeId, targetNodeId, ignoreEdgeId)) {
      return { ok: false, reason: "图中不能有循环" };
    }
  }

  return { ok: true, kind: sourcePort.edge_kind };
}

/** 换绑既有连线的起点或终点端口，返回通过结构校验后的更新图与连线。 */
export function reconnectEdge(
  g: Graph,
  oldEdgeId: string,
  next: { from: string; fromPort: string; to: string; toPort: string },
): { ok: true; graph: Graph; edge: Edge } | { ok: false; reason: string } {
  const existing = g.edges.find((e) => e.edge_id === oldEdgeId);
  if (!existing) return { ok: false, reason: "原连线不存在" };
  const verdict = canConnectPorts(g, next.from, next.fromPort, next.to, next.toPort, {
    ignoreEdgeId: oldEdgeId,
  });
  if (!verdict.ok) return verdict;
  const updatedEdge: Edge = {
    edge_id: existing.edge_id,
    kind: verdict.kind,
    source_node_id: next.from,
    source_port_id: next.fromPort,
    target_node_id: next.to,
    target_port_id: next.toPort,
  };
  return {
    ok: true,
    edge: updatedEdge,
    graph: {
      ...g,
      edges: g.edges.map((e) => (e.edge_id === oldEdgeId ? updatedEdge : e)),
    },
  };
}

/** 批量删除节点及其关联连线。 */
export function removeNodes(g: Graph, ids: Iterable<string>): Graph {
  const drop = new Set(ids);
  if (drop.size === 0) return g;
  return {
    ...g,
    nodes: g.nodes.filter((n) => !drop.has(n.node_id)),
    edges: g.edges.filter(
      (e) => !drop.has(e.source_node_id) && !drop.has(e.target_node_id),
    ),
  };
}

/** 删除节点及其关联连线。 */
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
export const NODE_W = 240;
export const ROUTE_NODE_W = 280;
export const NODE_HEADER_H = 40;
export const NODE_H = 96;
export const ROUTE_ROW_H = 52;
export const ROUTE_FOOTER_ROW_H = 30;

export interface NodeDimensions {
  width: number;
  height: number;
}

export interface RouteExitActivity {
  otherActive?: boolean;
  incomputableActive?: boolean;
}

const snapCoord = (v: number) => Math.round(v / SNAP_GRID) * SNAP_GRID;
const snapUpGrid = (v: number) => Math.ceil(v / SNAP_GRID) * SNAP_GRID;

/** 判断条件分流的特殊出口（其他 / 不可计算）是否应在画布卡片上展开渲染。 */
export function isRouteSpecialExitVisible(
  config: Extract<NodeConfig, { kind: "route" }>,
  nodeId: string,
  edges: readonly Edge[],
  portId: typeof ROUTE_OTHER_PORT_ID | typeof ROUTE_INCOMPUTABLE_PORT_ID,
  activity?: RouteExitActivity,
): boolean {
  const connected = edges.some(
    (e) => e.source_node_id === nodeId && e.source_port_id === portId,
  );
  if (connected) return true;
  if (portId === ROUTE_OTHER_PORT_ID) {
    return Boolean(config.show_other) || Boolean(activity?.otherActive);
  }
  return Boolean(config.show_incomputable) || Boolean(activity?.incomputableActive);
}

/** 节点在画布上的统一标准宽度（编排与轮次回放保持一致，零宽度跳变）。 */
export function nodeWidth(n: Pick<DraftNode, "config">): number {
  return n.config.kind === "route" ? ROUTE_NODE_W : NODE_W;
}

/** 节点在 DOM 真实测量前的几何预估高度。 */
export function nodeHeight(
  n: Pick<DraftNode, "config"> & { node_id?: string },
  edges: readonly Edge[] = [],
  opts?: { editable?: boolean; routeActivity?: RouteExitActivity },
): number {
  const editable = opts?.editable ?? true;
  if (n.config.kind === "route") {
    const nodeId = n.node_id ?? "";
    const showOther = isRouteSpecialExitVisible(
      n.config,
      nodeId,
      edges,
      ROUTE_OTHER_PORT_ID,
      opts?.routeActivity,
    );
    const showInc = isRouteSpecialExitVisible(
      n.config,
      nodeId,
      edges,
      ROUTE_INCOMPUTABLE_PORT_ID,
      opts?.routeActivity,
    );
    const headerH = n.config.rules.length > 1 ? 46 : NODE_HEADER_H;
    return (
      headerH +
      n.config.rules.length * ROUTE_ROW_H +
      (showOther ? ROUTE_FOOTER_ROW_H : 0) +
      (showInc ? ROUTE_FOOTER_ROW_H : 0) +
      (editable ? ROUTE_FOOTER_ROW_H : 0) +
      10
    );
  }
  const inCount = inputPorts(n.config).length;
  const outCount = outputPorts(n.config).length;
  if (outCount > 1) {
    return NODE_HEADER_H + 48 + outCount * ROUTE_FOOTER_ROW_H + 10;
  }
  if (inCount > 1) {
    return NODE_HEADER_H + inCount * 32 + 10;
  }
  return NODE_H;
}

/** 为新节点找一个不与现有节点重叠的落位坐标（按 8px 网格对齐）。 */
export function placeNewNode(
  nodes: ReadonlyArray<Pick<DraftNode, "x" | "y">>,
  preferred: { x: number; y: number },
  stepX = 32,
  stepY = 128,
): { x: number; y: number } {
  let x = snapCoord(preferred.x);
  let y = snapCoord(preferred.y);
  const collides = (cx: number, cy: number) =>
    nodes.some((n) => Math.abs(n.x - cx) < NODE_W - 12 && Math.abs(n.y - cy) < NODE_H - 8);
  let guard = 0;
  while (collides(x, y) && guard < 40) {
    x = snapCoord(x + stepX);
    y = snapCoord(y + stepY);
    guard++;
  }
  return { x, y };
}

/** 为某上游节点的新下游分支计算落位：默认在其右侧留足连线与漏斗胶囊间距，若已有下游则向下顺延一行。 */
export function placeBranchChild(
  g: Pick<Graph, "nodes" | "edges">,
  sourceId: string,
): { x: number; y: number } {
  const source = g.nodes.find((n) => n.node_id === sourceId);
  if (!source) return placeNewNode(g.nodes, { x: 248, y: 48 });
  const stepX = nodeWidth(source) + 88;
  const children = g.edges
    .filter((e) => e.source_node_id === sourceId)
    .map((e) => g.nodes.find((n) => n.node_id === e.target_node_id))
    .filter((n): n is DraftNode => !!n);
  const preferred =
    children.length > 0
      ? {
          x: Math.max(source.x + stepX, ...children.map((c) => c.x)),
          y: Math.max(...children.map((c) => c.y)) + 136,
        }
      : { x: source.x + stepX, y: source.y };
  return placeNewNode(g.nodes, preferred, 0, 136);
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

  const remapInternalReferences = (value: unknown): void => {
    if (!value || typeof value !== "object") return;
    if ("namespace" in value && value.namespace === "computed" &&
        "source_node_id" in value && typeof value.source_node_id === "string") {
      value.source_node_id = idMap.get(value.source_node_id) ?? value.source_node_id;
    }
    Object.values(value).forEach(remapInternalReferences);
  };
  const clonedNodes: DraftNode[] = sourceNodes.map((n) => {
    const config = structuredClone(n.config);
    remapInternalReferences(config);
    if (config.kind === "trigger") {
      config.name = `${config.name} 副本`;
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

/** 删除指定连线。 */
export function removeEdge(g: Graph, edgeId: string): Graph {
  if (!g.edges.some((x) => x.edge_id === edgeId)) return g;
  return {
    ...g,
    edges: g.edges.filter((x) => x.edge_id !== edgeId),
  };
}

/** 计算可插入指定连线中间的节点类型列表（要求同时可接入上游起点与下游终点）。 */
export function insertableKindsForEdge(
  g: Graph,
  edge: Edge,
  candidateKinds: readonly NodeKind[],
): NodeKind[] {
  if (edge.kind !== "data") return [];
  const src = g.nodes.find((n) => n.node_id === edge.source_node_id);
  const tgt = g.nodes.find((n) => n.node_id === edge.target_node_id);
  if (!src || !tgt) return [];
  const srcPort = findPort(src.config, edge.source_port_id);
  const tgtPort = findPort(tgt.config, edge.target_port_id);
  if (!srcPort || !tgtPort) return [];
  const withoutEdge: Graph = { ...g, edges: g.edges.filter((e) => e.edge_id !== edge.edge_id) };

  const result: NodeKind[] = [];
  for (const kind of candidateKinds) {
    if (kind === "trigger" || isStart(kind) || isTerminal(kind)) continue;
    const probeConfig = kind === "route" ? defaultConfig("route", "exclusive") : defaultConfig(kind);
    const probeNode: DraftNode = {
      node_id: "__probe_insert__",
      x: (src.x + tgt.x) / 2,
      y: (src.y + tgt.y) / 2,
      enabled: true,
      name: "",
      config: probeConfig,
    };
    const inPorts = compatibleInputPorts(withoutEdge, probeNode, srcPort);
    const outPort = defaultOutputPort(probeConfig);
    if (!inPorts.length || !outPort) continue;
    const withProbe: Graph = { ...withoutEdge, nodes: [...withoutEdge.nodes, probeNode] };
    const firstLeg = canConnectPorts(
      withProbe,
      src.node_id,
      srcPort.port_id,
      probeNode.node_id,
      inPorts[0]!.port_id,
    );
    if (!firstLeg.ok) continue;
    const withFirstEdge: Graph = {
      ...withProbe,
      edges: [
        ...withProbe.edges,
        {
          kind: firstLeg.kind,
          edge_id: "__probe_e1__",
          source_node_id: src.node_id,
          source_port_id: srcPort.port_id,
          target_node_id: probeNode.node_id,
          target_port_id: inPorts[0]!.port_id,
        },
      ],
    };
    const secondLeg = canConnectPorts(
      withFirstEdge,
      probeNode.node_id,
      outPort.port_id,
      tgt.node_id,
      tgtPort.port_id,
    );
    if (secondLeg.ok) result.push(kind);
  }
  return result;
}

/** 在既有连线上插入一个新节点，把原连线拆分为 上游→新节点 与 新节点→下游 两段。 */
export function insertNodeOnEdge(
  g: Graph,
  edgeId: string,
  config: NodeConfig,
  opts?: { inputPortId?: string; outputPortId?: string; name?: string },
): { graph: Graph; nodeId: string } | null {
  const edge = g.edges.find((e) => e.edge_id === edgeId);
  if (!edge) return null;
  const src = g.nodes.find((n) => n.node_id === edge.source_node_id);
  const tgt = g.nodes.find((n) => n.node_id === edge.target_node_id);
  if (!src || !tgt) return null;
  const srcPort = findPort(src.config, edge.source_port_id);
  if (!srcPort) return null;

  const remainingEdges = g.edges.filter((e) => e.edge_id !== edgeId);
  const mid = placeNewNode(g.nodes, {
    x: snapCoord((src.x + tgt.x) / 2),
    y: snapCoord((src.y + tgt.y) / 2),
  });
  const nodeId = newId("n");
  const created: DraftNode = {
    node_id: nodeId,
    x: mid.x,
    y: mid.y,
    enabled: true,
    name: opts?.name ?? "",
    config,
  };
  const inPort = opts?.inputPortId
    ? findPort(config, opts.inputPortId)
    : defaultInputPort({ edges: remainingEdges }, created, srcPort);
  const outPort = opts?.outputPortId
    ? findPort(config, opts.outputPortId)
    : defaultOutputPort(config);
  if (!inPort || !outPort) return null;

  return {
    nodeId,
    graph: {
      ...g,
      nodes: [...g.nodes, created],
      edges: [
        ...remainingEdges,
        {
          kind: edge.kind,
          edge_id: newId("e"),
          source_node_id: edge.source_node_id,
          source_port_id: edge.source_port_id,
          target_node_id: nodeId,
          target_port_id: inPort.port_id,
        },
        {
          kind: edge.kind,
          edge_id: newId("e"),
          source_node_id: nodeId,
          source_port_id: outPort.port_id,
          target_node_id: edge.target_node_id,
          target_port_id: edge.target_port_id,
        },
      ],
    },
  };
}

/** 选中入口的启动连线确定起点，后续只沿有效数据连线计算覆盖范围。 */
export function reachableNodes(g: Pick<Graph, "edges" | "nodes">, entries: string[]): Set<string> {
  const byId = new Map(g.nodes.map((n) => [n.node_id, n]));
  const triggers = new Set(entries.filter((id) => byId.get(id)?.config.kind === "trigger"));
  const reachable = new Set(triggers);
  const children = new Map<string, string[]>();
  for (const edge of g.edges) {
    const source = byId.get(edge.source_node_id);
    const target = byId.get(edge.target_node_id);
    if (!source || !target) continue;
    const sp = findPort(source.config, edge.source_port_id);
    const tp = findPort(target.config, edge.target_port_id);
    if (!sp || !tp || sp.direction !== "out" || tp.direction !== "in") continue;
    if (sp.edge_kind !== edge.kind || tp.edge_kind !== edge.kind) continue;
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

/** 判断指定入口覆盖的路径是否包含交易执行节点；纯选股路径返回 false，以便隐藏计划期限。 */
export function entryHasTradePath(g: Graph, entryId: string): boolean {
  const covered = reachableNodes(g, [entryId]);
  return g.nodes.some((n) => covered.has(n.node_id) && n.config.kind === "trade");
}

const LAYOUT_X0 = 80;
const LAYOUT_Y0 = 64;
const LAYOUT_COL_CLEARANCE = 88;
const LAYOUT_ROW_MIN_STEP = 136;
const LAYOUT_ROW_CLEARANCE = 36;
const LAYOUT_COMPONENT_GAP = 64;
const LAYOUT_GRID = 8;

function resolveNodeBoxSize(
  n: Pick<DraftNode, "node_id" | "config">,
  edges: readonly Edge[],
  measuredSizes?: ReadonlyMap<string, NodeDimensions>,
  opts?: { editable?: boolean; routeActivityByNode?: ReadonlyMap<string, RouteExitActivity> },
): NodeDimensions {
  const measured = measuredSizes?.get(n.node_id);
  if (measured && measured.width > 0 && measured.height > 0) {
    return measured;
  }
  return {
    width: nodeWidth(n),
    height: nodeHeight(n, edges, {
      editable: opts?.editable ?? true,
      routeActivity: opts?.routeActivityByNode?.get(n.node_id),
    }),
  };
}

function snapGrid(value: number): number {
  return Math.round(value / LAYOUT_GRID) * LAYOUT_GRID;
}

/** 检测当前节点集合是否存在包围盒重叠或间距小于安全阈值的情况。 */
export function hasNodeCollisions(
  nodes: ReadonlyArray<Pick<DraftNode, "node_id" | "x" | "y" | "config">>,
  measuredSizes?: ReadonlyMap<string, NodeDimensions>,
  opts?: {
    edges?: readonly Edge[];
    editable?: boolean;
    routeActivityByNode?: ReadonlyMap<string, RouteExitActivity>;
    minClearX?: number;
    minClearY?: number;
  },
): boolean {
  if (nodes.length <= 1) return false;
  const edges = opts?.edges ?? [];
  const minClearX = opts?.minClearX ?? 24;
  const minClearY = opts?.minClearY ?? 26;
  const boxes = nodes.map((n) => {
    const sz = resolveNodeBoxSize(n, edges, measuredSizes, {
      editable: opts?.editable ?? false,
      routeActivityByNode: opts?.routeActivityByNode,
    });
    return { x: n.x, y: n.y, w: sz.width, h: sz.height };
  });
  for (let i = 0; i < boxes.length; i += 1) {
    const a = boxes[i]!;
    for (let j = i + 1; j < boxes.length; j += 1) {
      const b = boxes[j]!;
      const overlapX = a.x < b.x + b.w + minClearX && b.x < a.x + a.w + minClearX;
      const overlapY = a.y < b.y + b.h + minClearY && b.y < a.y + a.h + minClearY;
      if (overlapX && overlapY) return true;
    }
  }
  return false;
}

/**
 * 保序防碰撞消解：
 * 保持节点从左到右、同列从上到下的原始空间与拓扑相对顺序，
 * 自动顺推横向过挤的列与纵向碰撞的卡片（兼顾顶栏运行计数浮标与列间漏斗胶囊安全间距），对齐 8px 网格。
 */
export function resolveNodeCollisions(
  nodes: ReadonlyArray<Pick<DraftNode, "node_id" | "x" | "y" | "config">>,
  measuredSizes?: ReadonlyMap<string, NodeDimensions>,
  opts?: {
    edges?: readonly Edge[];
    editable?: boolean;
    routeActivityByNode?: ReadonlyMap<string, RouteExitActivity>;
    gapX?: number;
    gapY?: number;
  },
): Map<string, { x: number; y: number }> {
  const result = new Map<string, { x: number; y: number }>();
  if (nodes.length === 0) return result;
  const edges = opts?.edges ?? [];
  const editable = opts?.editable ?? false;
  if (
    !hasNodeCollisions(nodes, measuredSizes, {
      edges,
      editable,
      routeActivityByNode: opts?.routeActivityByNode,
    })
  ) {
    for (const n of nodes) result.set(n.node_id, { x: n.x, y: n.y });
    return result;
  }

  const gapX = opts?.gapX ?? 56;
  const gapY = opts?.gapY ?? 26;
  const sizeById = new Map<string, NodeDimensions>();
  for (const n of nodes) {
    sizeById.set(
      n.node_id,
      resolveNodeBoxSize(n, edges, measuredSizes, {
        editable,
        routeActivityByNode: opts?.routeActivityByNode,
      }),
    );
  }

  const connectedPairs = new Set<string>();
  for (const e of edges) {
    if (e.source_node_id !== e.target_node_id) {
      connectedPairs.add(`${e.source_node_id}->${e.target_node_id}`);
      connectedPairs.add(`${e.target_node_id}->${e.source_node_id}`);
    }
  }

  const sortedByX = [...nodes].sort(
    (a, b) => a.x - b.x || a.y - b.y || a.node_id.localeCompare(b.node_id),
  );
  const columns: Array<Array<Pick<DraftNode, "node_id" | "x" | "y" | "config">>> = [];
  for (const n of sortedByX) {
    const lastCol = columns[columns.length - 1];
    if (
      lastCol &&
      n.x - lastCol[0]!.x <= 48 &&
      !lastCol.some((member) => connectedPairs.has(`${member.node_id}->${n.node_id}`))
    ) {
      lastCol.push(n);
    } else {
      columns.push([n]);
    }
  }

  const colOf = new Map<string, number>();
  const resolvedX = new Map<string, number>();
  let prevColRight = -Infinity;

  columns.forEach((col, colIdx) => {
    const colMinX = Math.min(...col.map((n) => n.x));
    const shiftX =
      prevColRight === -Infinity ? 0 : Math.max(0, prevColRight + gapX - colMinX);
    let colRight = -Infinity;
    for (const n of col) {
      colOf.set(n.node_id, colIdx);
      const nx = shiftX > 0 ? snapUpGrid(n.x + shiftX) : snapCoord(n.x);
      resolvedX.set(n.node_id, nx);
      colRight = Math.max(colRight, nx + sizeById.get(n.node_id)!.width);
    }
    prevColRight = Math.max(prevColRight, colRight);
  });

  const origById = new Map(nodes.map((n) => [n.node_id, n]));
  const upstreamByNode = new Map<string, string[]>();
  for (const e of edges) {
    const sc = colOf.get(e.source_node_id);
    const tc = colOf.get(e.target_node_id);
    if (sc !== undefined && tc !== undefined && sc < tc) {
      const list = upstreamByNode.get(e.target_node_id) ?? [];
      list.push(e.source_node_id);
      upstreamByNode.set(e.target_node_id, list);
    }
  }

  const placed: Array<{ x: number; y: number; w: number; h: number }> = [];
  const deltaYById = new Map<string, number>();

  for (const col of columns) {
    const orderedCol = [...col].sort(
      (a, b) => a.y - b.y || a.x - b.x || a.node_id.localeCompare(b.node_id),
    );
    for (const n of orderedCol) {
      const alignedShifts = (upstreamByNode.get(n.node_id) ?? [])
        .filter((pid) => Math.abs(n.y - (origById.get(pid)?.y ?? 0)) <= 20)
        .map((pid) => deltaYById.get(pid) ?? 0);
      const swimlaneShift = alignedShifts.length > 0 ? Math.max(0, ...alignedShifts) : 0;

      const ux = resolvedX.get(n.node_id)!;
      const sz = sizeById.get(n.node_id)!;
      let uy = snapCoord(n.y + swimlaneShift);

      let bumped = true;
      while (bumped) {
        bumped = false;
        for (const box of placed) {
          const overlapX = ux < box.x + box.w + 12 && box.x < ux + sz.width + 12;
          const overlapY = uy < box.y + box.h + gapY && box.y < uy + sz.height + gapY;
          if (overlapX && overlapY) {
            uy = snapUpGrid(box.y + box.h + gapY);
            bumped = true;
          }
        }
      }

      placed.push({ x: ux, y: uy, w: sz.width, h: sz.height });
      deltaYById.set(n.node_id, uy - n.y);
      result.set(n.node_id, { x: ux, y: uy });
    }
  }

  return result;
}

function baseStageColumn(kind: NodeKind): number {
  if (kind === "trigger") return 0;
  if (isStart(kind)) return 1;
  return 2;
}

export interface RunBranch {
  /** 稳定分支标识（末端节点 ID；无数据边退化时为 "__all__"）。 */
  id: string;
  /** 该分支的末端节点 ID。 */
  leafNodeId: string;
  /** 该分支包含的节点 ID，按 runNodeIds 拓扑序排列。 */
  nodeIds: string[];
  /** 若该分支从条件分流节点经单一确定出口流出，记录 route_node_id -> source_port_id。 */
  routePorts?: Record<string, string>;
}

/**
 * 将一次运行覆盖的拓扑节点序列按数据边拆分为多条可独立阅读的分支链路。
 * 每条链路以一个出度为 0 的末端节点为终点，包含其全部上游祖先节点（保序）；
 * 买卖终点链路优先排在前面。若图上不存在有效数据边，则退化为单条完整序列。
 */
export function extractRunBranches(
  runNodeIds: readonly string[],
  nodes: readonly Pick<DraftNode, "node_id" | "config">[],
  edges: readonly Edge[],
): RunBranch[] {
  if (runNodeIds.length === 0) return [];
  const covered = new Set(runNodeIds);
  const parents = new Map<string, string[]>(runNodeIds.map((id) => [id, []]));
  const children = new Map<string, string[]>(runNodeIds.map((id) => [id, []]));
  const dataEdges: Edge[] = [];

  for (const e of edges) {
    if (e.kind === "start") continue;
    if (!covered.has(e.source_node_id) || !covered.has(e.target_node_id) || e.source_node_id === e.target_node_id) {
      continue;
    }
    parents.get(e.target_node_id)!.push(e.source_node_id);
    children.get(e.source_node_id)!.push(e.target_node_id);
    dataEdges.push(e);
  }

  if (dataEdges.length === 0) {
    return [{ id: "__all__", leafNodeId: runNodeIds[runNodeIds.length - 1], nodeIds: [...runNodeIds] }];
  }

  const leaves = runNodeIds.filter((id) => (children.get(id)?.length ?? 0) === 0);
  if (leaves.length === 0) {
    return [{ id: "__all__", leafNodeId: runNodeIds[runNodeIds.length - 1], nodeIds: [...runNodeIds] }];
  }

  const kindById = new Map(nodes.map((n) => [n.node_id, n.config.kind]));
  const orderedLeaves = [...leaves].sort((a, b) => {
    const ta = kindById.get(a);
    const tb = kindById.get(b);
    const aTerm = ta ? (isTerminal(ta) ? 0 : 1) : 1;
    const bTerm = tb ? (isTerminal(tb) ? 0 : 1) : 1;
    return aTerm - bTerm;
  });

  return orderedLeaves.map((leaf) => {
    const ancestors = new Set<string>([leaf]);
    const stack = [leaf];
    while (stack.length > 0) {
      const cur = stack.pop()!;
      for (const p of parents.get(cur) ?? []) {
        if (!ancestors.has(p)) {
          ancestors.add(p);
          stack.push(p);
        }
      }
    }
    const routePorts: Record<string, string> = {};
    for (const id of ancestors) {
      if (kindById.get(id) !== "route") continue;
      const ports = new Set(
        dataEdges
          .filter((e) => e.source_node_id === id && ancestors.has(e.target_node_id))
          .map((e) => e.source_port_id),
      );
      if (ports.size === 1) {
        routePorts[id] = [...ports][0]!;
      }
    }
    return {
      id: leaf,
      leafNodeId: leaf,
      nodeIds: runNodeIds.filter((id) => ancestors.has(id)),
      ...(Object.keys(routePorts).length > 0 ? { routePorts } : {}),
    };
  });
}

/**
 * DAG 拓扑分层一键自动排版：
 * - 先按弱连通分量分离独立流程（如买入入口链与卖出入口链），各自成块纵向排布，互不穿插；
 * - 组内按 `trigger (0)` → `source / positions (1)` → 下游处理与终端节点按最长路径从左到右分层；
 * - 为跨列长边补虚拟占位节点，先按 DFS 分支聚合初排、再经双向重心扫描减少连线交叉；
 * - 纵坐标左右双遍对齐，让每条分支尽量保持平直水平泳道，并统一对齐 8px 画布网格。
 */
export function autoLayoutGraph(
  g: Graph,
  measuredSizes?: ReadonlyMap<string, NodeDimensions>,
): Graph {
  if (g.nodes.length === 0) return g;

  const byId = new Map(g.nodes.map((n) => [n.node_id, n]));
  const incoming = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));
  const outgoing = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));

  for (const e of g.edges) {
    if (!byId.has(e.source_node_id) || !byId.has(e.target_node_id) || e.source_node_id === e.target_node_id) {
      continue;
    }
    const inc = incoming.get(e.target_node_id)!;
    if (!inc.includes(e.source_node_id)) {
      inc.push(e.source_node_id);
      outgoing.get(e.source_node_id)!.push(e.target_node_id);
    }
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

  for (const n of g.nodes) {
    if (!visited.has(n.node_id) && !depth.has(n.node_id)) {
      depth.set(n.node_id, baseStageColumn(n.config.kind));
    }
  }

  const uniqueCols = [...new Set(depth.values())].sort((a, b) => a - b);
  const colIndex = new Map(uniqueCols.map((c, idx) => [c, idx]));
  const nodeCol = new Map<string, number>();
  const colMaxWidth = new Map<number, number>();
  for (const n of g.nodes) {
    const c = colIndex.get(depth.get(n.node_id) ?? 0) ?? 0;
    nodeCol.set(n.node_id, c);
    const w = resolveNodeBoxSize(n, g.edges, measuredSizes, { editable: true }).width;
    colMaxWidth.set(c, Math.max(colMaxWidth.get(c) ?? NODE_W, w));
  }
  const colX = new Map<number, number>();
  let curColX = LAYOUT_X0;
  for (let c = 0; c < uniqueCols.length; c += 1) {
    colX.set(c, snapGrid(curColX));
    curColX += snapGrid((colMaxWidth.get(c) ?? NODE_W) + LAYOUT_COL_CLEARANCE);
  }

  // 2. 拆分弱连通分量，按原画布自上而下顺序排列各独立流程
  const seenComp = new Set<string>();
  const components: DraftNode[][] = [];
  for (const n of g.nodes) {
    if (seenComp.has(n.node_id)) continue;
    const comp: DraftNode[] = [];
    const bfs = [n.node_id];
    seenComp.add(n.node_id);
    while (bfs.length > 0) {
      const cur = bfs.shift()!;
      comp.push(byId.get(cur)!);
      for (const nb of [...(incoming.get(cur) ?? []), ...(outgoing.get(cur) ?? [])]) {
        if (!seenComp.has(nb)) {
          seenComp.add(nb);
          bfs.push(nb);
        }
      }
    }
    components.push(comp);
  }

  components.sort((a, b) => {
    const minYA = Math.min(...a.map((n) => n.y));
    const minYB = Math.min(...b.map((n) => n.y));
    if (minYA !== minYB) return minYA - minYB;
    return Math.min(...a.map((n) => n.x)) - Math.min(...b.map((n) => n.x));
  });

  const assignedX = new Map<string, number>();
  const assignedY = new Map<string, number>();
  let yOffset = LAYOUT_Y0;

  for (const comp of components) {
    const compIds = new Set(comp.map((n) => n.node_id));
    const vLayer = new Map<string, number>();
    const vIncoming = new Map<string, string[]>();
    const vOutgoing = new Map<string, string[]>();
    const origPos = new Map<string, { x: number; y: number }>();

    for (const n of comp) {
      vLayer.set(n.node_id, nodeCol.get(n.node_id) ?? 0);
      vIncoming.set(n.node_id, []);
      vOutgoing.set(n.node_id, []);
      origPos.set(n.node_id, { x: n.x, y: n.y });
    }

    // 为跨列边插入虚拟占位节点，防止其他分支穿越长边
    let dummySeq = 0;
    for (const n of comp) {
      const u = n.node_id;
      const cu = nodeCol.get(u) ?? 0;
      for (const v of outgoing.get(u) ?? []) {
        if (!compIds.has(v)) continue;
        const cv = nodeCol.get(v) ?? 0;
        if (cv <= cu) continue;
        if (cv === cu + 1) {
          vOutgoing.get(u)!.push(v);
          vIncoming.get(v)!.push(u);
        } else {
          let prev = u;
          const targetOrig = origPos.get(v)!;
          for (let c = cu + 1; c < cv; c++) {
            const dummyId = `__dummy_${dummySeq++}`;
            vLayer.set(dummyId, c);
            vIncoming.set(dummyId, [prev]);
            vOutgoing.set(dummyId, []);
            origPos.set(dummyId, { x: targetOrig.x, y: targetOrig.y });
            vOutgoing.get(prev)!.push(dummyId);
            prev = dummyId;
          }
          vOutgoing.get(prev)!.push(v);
          vIncoming.get(v)!.push(prev);
        }
      }
    }

    const cmpOrig = (a: string, b: string) => {
      const pa = origPos.get(a)!;
      const pb = origPos.get(b)!;
      return pa.y - pb.y || pa.x - pb.x || a.localeCompare(b);
    };

    // 按 DFS 分支聚合初始化同列顺序，使同一条变体分支天然相邻
    const layerBuckets = new Map<number, string[]>();
    const dfsVisited = new Set<string>();
    const pushToLayer = (id: string) => {
      const c = vLayer.get(id) ?? 0;
      const arr = layerBuckets.get(c) ?? [];
      arr.push(id);
      layerBuckets.set(c, arr);
    };
    const dfs = (id: string) => {
      if (dfsVisited.has(id)) return;
      dfsVisited.add(id);
      pushToLayer(id);
      const children = [...(vOutgoing.get(id) ?? [])].sort(cmpOrig);
      for (const ch of children) dfs(ch);
    };

    const roots = [...vLayer.keys()].filter((id) => (vIncoming.get(id)?.length ?? 0) === 0).sort(cmpOrig);
    for (const r of roots) dfs(r);
    for (const id of [...vLayer.keys()].sort(cmpOrig)) {
      if (!dfsVisited.has(id)) dfs(id);
    }

    const layers = [...layerBuckets.keys()].sort((a, b) => a - b);

    // 双向重心扫描消除合流/分叉处的连线交叉
    const sortLayerByNeighbors = (layer: number, neighborsOf: (id: string) => string[], refLayer: number) => {
      const ref = layerBuckets.get(refLayer);
      const cur = layerBuckets.get(layer);
      if (!ref || !cur || cur.length <= 1) return;
      const refPos = new Map(ref.map((id, idx) => [id, idx]));
      const curPos = new Map(cur.map((id, idx) => [id, idx]));
      cur.sort((a, b) => {
        const na = neighborsOf(a).map((id) => refPos.get(id)).filter((v): v is number => v !== undefined);
        const nb = neighborsOf(b).map((id) => refPos.get(id)).filter((v): v is number => v !== undefined);
        const ba = na.length > 0 ? na.reduce((s, v) => s + v, 0) / na.length : curPos.get(a)!;
        const bb = nb.length > 0 ? nb.reduce((s, v) => s + v, 0) / nb.length : curPos.get(b)!;
        if (ba !== bb) return ba - bb;
        return curPos.get(a)! - curPos.get(b)!;
      });
    };

    for (let pass = 0; pass < 4; pass++) {
      for (let i = 1; i < layers.length; i++) {
        sortLayerByNeighbors(layers[i], (id) => vIncoming.get(id) ?? [], layers[i - 1]);
      }
      for (let i = layers.length - 2; i >= 0; i--) {
        sortLayerByNeighbors(layers[i], (id) => vOutgoing.get(id) ?? [], layers[i + 1]);
      }
    }

    // 纵坐标双遍分配：左→右承接父节点泳道，右→左回拉对齐分叉后的直链
    const rowOf = new Map<string, number>();
    for (const layer of layers) {
      const bucket = layerBuckets.get(layer)!;
      let prevRow = -1;
      for (const id of bucket) {
        const pRows = (vIncoming.get(id) ?? []).map((p) => rowOf.get(p)).filter((v): v is number => v !== undefined);
        const ideal = pRows.length > 0 ? Math.round(pRows.reduce((s, v) => s + v, 0) / pRows.length) : prevRow + 1;
        const row = Math.max(ideal, prevRow + 1);
        rowOf.set(id, row);
        prevRow = row;
      }
    }

    for (let i = layers.length - 2; i >= 0; i--) {
      const bucket = layerBuckets.get(layers[i])!;
      for (let j = bucket.length - 1; j >= 0; j--) {
        const id = bucket[j];
        const cRows = (vOutgoing.get(id) ?? []).map((c) => rowOf.get(c)).filter((v): v is number => v !== undefined);
        if (cRows.length === 0) continue;
        const target = Math.min(...cRows);
        const cur = rowOf.get(id) ?? 0;
        if (target > cur) {
          const maxAllowed = j < bucket.length - 1 ? (rowOf.get(bucket[j + 1]) ?? Infinity) - 1 : Infinity;
          rowOf.set(id, Math.min(target, maxAllowed));
        }
      }
    }

    const realRows = comp.map((n) => rowOf.get(n.node_id) ?? 0);
    const minRow = Math.min(...realRows);
    const maxRow = Math.max(...realRows);

    const rowHeight = new Map<number, number>();
    for (const n of comp) {
      const row = (rowOf.get(n.node_id) ?? 0) - minRow;
      const cardH = resolveNodeBoxSize(n, g.edges, measuredSizes, { editable: true }).height;
      const span = Math.max(LAYOUT_ROW_MIN_STEP, snapGrid(cardH + LAYOUT_ROW_CLEARANCE));
      rowHeight.set(row, Math.max(rowHeight.get(row) ?? LAYOUT_ROW_MIN_STEP, span));
    }

    const rowY = new Map<number, number>();
    let curY = yOffset;
    for (let r = 0; r <= maxRow - minRow; r += 1) {
      rowY.set(r, snapGrid(curY));
      curY += rowHeight.get(r) ?? LAYOUT_ROW_MIN_STEP;
    }

    const defaultColStep = NODE_W + LAYOUT_COL_CLEARANCE;
    for (const n of comp) {
      const col = nodeCol.get(n.node_id) ?? 0;
      const row = (rowOf.get(n.node_id) ?? 0) - minRow;
      assignedX.set(n.node_id, colX.get(col) ?? snapGrid(LAYOUT_X0 + col * defaultColStep));
      assignedY.set(n.node_id, rowY.get(row) ?? snapGrid(yOffset + row * LAYOUT_ROW_MIN_STEP));
    }

    yOffset = snapGrid(curY + LAYOUT_COMPONENT_GAP);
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

