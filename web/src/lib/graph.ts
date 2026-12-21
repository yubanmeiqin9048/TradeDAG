/**
 * 工作流图草稿、端口描述、连线结构检查、子图操作与自动排版。
 * 完整语义校验、规则诊断与可用字段目录统一由后端 /inspect 与 /fields 裁决。
 */
import type { Definition } from "@/api/resources";
import type { components } from "@/api/schema";
import { getSecurityRules, getTradeRules } from "@/lib/field-catalog";

type S = components["schemas"];

export type Graph = S["Graph-Input"];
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
export type FormulaCondition = S["FormulaCondition-Input"];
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

export type TradeEligibility = "eligible" | "restricted" | "mixed";

interface InputBinding {
  edge_id: string;
  source_node_id: string;
  source_port_id: string;
  target_port_id: string;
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
    fallback?: ValueSpec | number | null;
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

export function sortTermValue(
  term: { value?: ValueSpec | null; use?: FormulaUse | null },
): ValueSpec | null {
  if (term.value) return term.value;
  if (term.use) return formulaOperand(term.use, term.use.outputs[0] ?? "");
  return null;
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
  return { mode: "immediate", count: 1, seconds: 0 };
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

export function emptyCondition(): FormulaCondition {
  return { kind: "formula", use: emptyUse(), comparisons: {}, combine: "all" };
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
    items: withItem ? [emptyCondition()] : [],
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

export function defaultPricing(action?: TradeAction): TradeRule["pricing"] {
  if (action === "rebalance") {
    return {
      mode: "counterparty",
      rank: 1,
      price: null,
      value: null,
      offset_mode: "none",
      offset_value: "0",
    };
  }
  return {
    mode: "previous_close",
    rank: null,
    price: null,
    value: null,
    offset_mode: "none",
    offset_value: "0",
  };
}

export function defaultRule(action?: TradeAction): TradeRule {
  return {
    priority: 0,
    pricing: defaultPricing(action),
    confirmation: "manual",
    shortage_policy: "best_effort",
    opening_auction: false,
    closing_auction: false,
    pre_submit: false,
  };
}

export function tradeSizingValue(sizing: TradeSizing | undefined): ValueSpec | null {
  if (!sizing) return null;
  if (sizing.value != null) return sizing.value;
  if (sizing.shares != null) return constantOperand(sizing.shares, "shares");
  return null;
}

export function defaultSizingForMode(mode: TradeSizing["mode"], previous?: TradeSizing): TradeSizing {
  const prevDir = previous?.direction ?? "both";
  const prevMinDelta = previous?.min_delta ?? null;
  const prevMinUnit = previous?.min_delta_unit ?? "amount";
  const prevShares =
    previous?.value?.kind === "constant" && previous.value.unit === "shares"
      ? previous.value.value
      : previous?.shares;

  if (mode === "all" || mode === "remaining_quota") {
    return {
      mode,
      shares: null,
      value: null,
      direction: "both",
      min_delta: null,
      min_delta_unit: "amount",
    };
  }
  if (mode === "fixed_shares") {
    const qty = typeof prevShares === "number" && Number.isInteger(prevShares) && prevShares > 0 ? prevShares : 100;
    return {
      mode,
      shares: qty,
      value: constantOperand(qty, "shares"),
      direction: "both",
      min_delta: null,
      min_delta_unit: "amount",
    };
  }
  if (mode === "fixed_amount") {
    return {
      mode,
      shares: null,
      value: constantOperand(10000, "yuan"),
      direction: "both",
      min_delta: null,
      min_delta_unit: "amount",
    };
  }
  if (mode === "available_cash_pct" || mode === "total_assets_pct") {
    return {
      mode,
      shares: null,
      value: constantOperand(0.2, "percent"),
      direction: "both",
      min_delta: null,
      min_delta_unit: "amount",
    };
  }
  if (mode === "equal_batch") {
    return {
      mode,
      shares: null,
      value: constantOperand(0.8, "percent"),
      direction: "both",
      min_delta: null,
      min_delta_unit: "amount",
    };
  }
  if (mode === "position_pct" || mode === "sellable_pct") {
    return {
      mode,
      shares: null,
      value: constantOperand(0.5, "percent"),
      direction: "both",
      min_delta: null,
      min_delta_unit: "amount",
    };
  }
  if (mode === "target_shares") {
    const qty = typeof prevShares === "number" && Number.isInteger(prevShares) && prevShares >= 0 ? prevShares : 100;
    return {
      mode,
      shares: qty,
      value: constantOperand(qty, "shares"),
      direction: prevDir,
      min_delta: prevMinDelta,
      min_delta_unit: prevMinUnit,
    };
  }
  if (mode === "target_value") {
    return {
      mode,
      shares: null,
      value: constantOperand(10000, "yuan"),
      direction: prevDir,
      min_delta: prevMinDelta,
      min_delta_unit: prevMinUnit,
    };
  }
  if (mode === "target_weight_pct") {
    return {
      mode,
      shares: null,
      value: constantOperand(0.2, "percent"),
      direction: prevDir,
      min_delta: prevMinDelta,
      min_delta_unit: prevMinUnit,
    };
  }
  return {
    mode: "equal_weight_batch",
    shares: null,
    value: constantOperand(0.6, "percent"),
    direction: prevDir,
    min_delta: prevMinDelta,
    min_delta_unit: prevMinUnit,
  };
}

export function defaultTradeSizing(action: TradeAction, previous?: TradeSizing): TradeSizing {
  if (action === "buy") {
    return defaultSizingForMode("fixed_shares", previous);
  }
  if (action === "sell") {
    return defaultSizingForMode("all", previous);
  }
  return defaultSizingForMode("target_shares", previous);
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
  switch (kind) {
    case "trigger":
      return {
        kind,
        name: "触发入口",
        schedule: { mode: "manual" },
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
      };
    case "source":
      return { kind, plugin_id: "", strategy_id: "" };
    case "watchlist":
      return { kind, watchlist_id: "" };
    case "positions":
      return { kind, unit_ids: [] };
    case "open_orders":
      return { kind, unit_ids: [], side: null, scope: "current_workflow" };
    case "securities":
      return { kind, securities: [] };
    case "compute":
      return { kind, fields: [defaultComputedField()] };
    case "route":
      return {
        kind,
        match_mode: mode ?? "exclusive",
        rules: [defaultRouteRule()],
        show_other: false,
        show_incomputable: false,
        unit_ids: [],
      };
    case "set":
      return { kind, operation: "union" };
    case "sort":
      return {
        kind,
        method: "single",
        terms: [{ use: emptyUse(), direction: "descending", weight: 1 }],
        top_n: null,
      };
    case "take":
      return { kind, count: 5 };
    case "watchlist_write":
      return { kind, watchlist_id: "", operation: "add", update_existing: false, capture_fields: [] };
    case "trade": {
      const action: TradeAction = mode ?? "buy";
      return {
        kind,
        action,
        unit_scope: action === "sell" ? "inherit" : "fixed",
        unit_ids: [],
        sizing: defaultTradeSizing(action),
        max_buy_count: null,
        rule: defaultRule(action),
      };
    }
    case "cancel":
      return { kind, unit_scope: "inherit", unit_ids: [], side: null, scope: "current_workflow" };
  }
}

export function isTerminal(kind: NodeKind): boolean {
  return kind === "trade" || kind === "cancel" || kind === "watchlist_write";
}

export function isStart(kind: NodeKind): boolean {
  return kind === "source" || kind === "watchlist" || kind === "positions" || kind === "open_orders" || kind === "securities";
}

const STOCKS_DATA_TYPES: Array<"stocks"> = ["stocks"];

/**
 * 识别普通 A 股代码对应的沪深市场；非受支持代码返回 undefined（前缀由后端 field-catalog 下发）。
 */
export function marketForCode(code: string): "SH" | "SZ" | undefined {
  if (!/^\d{6}$/.test(code)) return undefined;
  const rules = getSecurityRules();
  if (rules.sh_stock_prefixes.some((p) => code.startsWith(p))) return "SH";
  if (rules.sz_stock_prefixes.some((p) => code.startsWith(p))) return "SZ";
  return undefined;
}

/** 识别行情参考证券（普通 A 股或沪深常见指数，前缀由后端 field-catalog 下发）。 */
export function isMarketReferenceCode(market: "SH" | "SZ", code: string): boolean {
  if (!/^\d{6}$/.test(code)) return false;
  if (marketForCode(code) === market) return true;
  const rules = getSecurityRules();
  if (market === "SH" && rules.sh_index_prefixes.some((p) => code.startsWith(p))) return true;
  if (market === "SZ" && rules.sz_index_prefixes.some((p) => code.startsWith(p))) return true;
  return false;
}

export function isEventSchedule(
  schedule: Extract<NodeConfig, { kind: "trigger" }>["schedule"],
): boolean {
  return schedule.mode === "watchlist_event" || schedule.mode === "order_event";
}

/**
 * 返回指定节点配置声明的全部输入与输出端口。
 * 固定端口与后续动态端口共用同一 PortDescriptor 契约，端口在节点内以 port_id 唯一标识。
 */
export function nodePorts(config: NodeConfig): PortDescriptor[] {
  switch (config.kind) {
    case "trigger":
      if (isEventSchedule(config.schedule)) {
        return [
          {
            port_id: "out",
            direction: "out",
            edge_kind: "data",
            label: "事件股票",
            data_types: STOCKS_DATA_TYPES,
            min_edges: 0,
            max_edges: null,
            dynamic: false,
          },
          {
            port_id: "start",
            direction: "out",
            edge_kind: "start",
            label: "启动",
            data_types: [],
            min_edges: 0,
            max_edges: null,
            dynamic: false,
          },
        ];
      }
      return [
        {
          port_id: "start",
          direction: "out",
          edge_kind: "start",
          label: "启动",
          data_types: [],
          min_edges: 1,
          max_edges: null,
          dynamic: false,
        },
      ];
    case "source":
    case "watchlist":
    case "positions":
    case "open_orders":
    case "securities":
      return [
        {
          port_id: "start",
          direction: "in",
          edge_kind: "start",
          label: "启动",
          data_types: [],
          min_edges: 0,
          max_edges: null,
          dynamic: false,
        },
        {
          port_id: "out",
          direction: "out",
          edge_kind: "data",
          label: "股票集合",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 0,
          max_edges: null,
          dynamic: false,
        },
      ];
    case "set":
      if (config.operation === "difference") {
        return [
          {
            port_id: "minuend",
            direction: "in",
            edge_kind: "data",
            label: "保留名单",
            data_types: [...STOCKS_DATA_TYPES],
            min_edges: 1,
            max_edges: 1,
            dynamic: false,
          },
          {
            port_id: "subtrahend",
            direction: "in",
            edge_kind: "data",
            label: "排除名单",
            data_types: [...STOCKS_DATA_TYPES],
            min_edges: 1,
            max_edges: null,
            dynamic: false,
          },
          {
            port_id: "out",
            direction: "out",
            edge_kind: "data",
            label: "输出",
            data_types: [...STOCKS_DATA_TYPES],
            min_edges: 0,
            max_edges: null,
            dynamic: false,
          },
        ];
      }
      return [
        {
          port_id: "in",
          direction: "in",
          edge_kind: "data",
          label: "输入",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 2,
          max_edges: null,
          dynamic: false,
        },
        {
          port_id: "out",
          direction: "out",
          edge_kind: "data",
          label: "输出",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 0,
          max_edges: null,
          dynamic: false,
        },
      ];
    case "route":
      return [
        {
          port_id: "in",
          direction: "in",
          edge_kind: "data",
          label: "输入",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 1,
          max_edges: 1,
          dynamic: false,
        },
        ...config.rules.map((rule, idx) => ({
          port_id: rule.port_id,
          direction: "out" as const,
          edge_kind: "data" as const,
          label: rule.name.trim() || `规则 ${idx + 1}`,
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 0,
          max_edges: null,
          dynamic: true,
        })),
        {
          port_id: ROUTE_OTHER_PORT_ID,
          direction: "out",
          edge_kind: "data",
          label: "其他",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 0,
          max_edges: null,
          dynamic: false,
        },
        {
          port_id: ROUTE_INCOMPUTABLE_PORT_ID,
          direction: "out",
          edge_kind: "data",
          label: "不可计算",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 0,
          max_edges: null,
          dynamic: false,
        },
      ];
    case "compute":
    case "sort":
    case "take":
      return [
        {
          port_id: "in",
          direction: "in",
          edge_kind: "data",
          label: "输入",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 1,
          max_edges: 1,
          dynamic: false,
        },
        {
          port_id: "out",
          direction: "out",
          edge_kind: "data",
          label: "输出",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 0,
          max_edges: null,
          dynamic: false,
        },
      ];
    case "watchlist_write":
    case "trade":
    case "cancel":
      return [
        {
          port_id: "in",
          direction: "in",
          edge_kind: "data",
          label: "股票输入",
          data_types: [...STOCKS_DATA_TYPES],
          min_edges: 1,
          max_edges: 1,
          dynamic: false,
        },
      ];
  }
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

function inferNodeHoldings(g: Pick<Graph, "nodes" | "edges">): Map<string, boolean> {
  const byId = new Map(g.nodes.map((n) => [n.node_id, n]));
  const incoming = new Map<string, Edge[]>();
  for (const e of g.edges) {
    if (e.kind !== "data") continue;
    const list = incoming.get(e.target_node_id) ?? [];
    list.push(e);
    incoming.set(e.target_node_id, list);
  }
  const memo = new Map<string, boolean>();
  const visiting = new Set<string>();
  const hasHoldings = (id: string): boolean => {
    if (memo.has(id)) return memo.get(id)!;
    if (visiting.has(id)) return false;
    const node = byId.get(id);
    if (!node) return false;
    visiting.add(id);
    let result = false;
    const c = node.config;
    if (
      c.kind === "positions" ||
      c.kind === "open_orders" ||
      (c.kind === "route" && (c.unit_ids?.length ?? 0) > 0) ||
      (c.kind === "trigger" && c.schedule.mode === "order_event")
    ) {
      result = true;
    } else if (c.kind === "source" || c.kind === "watchlist" || c.kind === "securities" || c.kind === "trigger") {
      result = false;
    } else if (c.kind === "set") {
      const ins = incoming.get(id) ?? [];
      if (c.operation === "difference") {
        const min = ins.find((e) => e.target_port_id === "minuend");
        result = min ? hasHoldings(min.source_node_id) : false;
      } else {
        result = ins.some((e) => hasHoldings(e.source_node_id));
      }
    } else {
      const first = incoming.get(id)?.[0];
      result = first ? hasHoldings(first.source_node_id) : false;
    }
    visiting.delete(id);
    memo.set(id, result);
    return result;
  };
  for (const n of g.nodes) hasHoldings(n.node_id);
  return memo;
}

function createsDataCycle(g: Pick<Graph, "edges">, sourceNodeId: string, targetNodeId: string): boolean {
  if (sourceNodeId === targetNodeId) return true;
  const out = new Map<string, string[]>();
  for (const e of g.edges) {
    if (e.kind !== "data") continue;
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

/** 画布即时连线校验：检查端口存在性、方向、连线类型、数据类型、端口容量、重复端口对、交易资格限制与循环。 */
export function canConnectPorts(
  g: Pick<Graph, "nodes" | "edges">,
  sourceNodeId: string,
  sourcePortId: string,
  targetNodeId: string,
  targetPortId: string,
): ConnectCheck {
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
    g.edges.some(
      (e) =>
        e.source_node_id === sourceNodeId &&
        e.source_port_id === sourcePortId &&
        e.target_node_id === targetNodeId &&
        e.target_port_id === targetPortId,
    )
  ) {
    return { ok: false, reason: "同一对端口不能重复连线" };
  }

  const incomingCount = g.edges.filter(
    (e) => e.target_node_id === targetNodeId && e.target_port_id === targetPortId,
  ).length;
  if (targetPort.max_edges != null && incomingCount >= targetPort.max_edges) {
    return { ok: false, reason: `端口「${targetPort.label}」最多允许 ${targetPort.max_edges} 条连线` };
  }

  if (sourcePort.edge_kind === "data") {
    if (!sourcePort.data_types.some((t) => targetPort.data_types.includes(t))) {
      return { ok: false, reason: "端口数据类型不匹配" };
    }
    if (targetNode.config.kind === "trade" && targetNode.config.unit_scope === "inherit") {
      const holdingsMap = inferNodeHoldings(g);
      if (!holdingsMap.get(sourceNodeId)) {
        return { ok: false, reason: "当前输入缺少交易单元归属，请改为指定交易单元或从持仓路径接入" };
      }
    }
    if (createsDataCycle(g, sourceNodeId, targetNodeId)) {
      return { ok: false, reason: "图中不能有循环" };
    }
    const candidateEdge: Edge = {
      edge_id: "__candidate__",
      kind: "data",
      source_node_id: sourceNodeId,
      source_port_id: sourcePortId,
      target_node_id: targetNodeId,
      target_port_id: targetPortId,
    };
    if (createsIllegalRestrictedTrade({ nodes: g.nodes, edges: [...g.edges, candidateEdge] })) {
      return { ok: false, reason: "不可计算出口成员未经有效替代判断，不能直接连接交易节点" };
    }
  }

  return { ok: true, kind: sourcePort.edge_kind };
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
const PLACE_NODE_W = 176;
const PLACE_ROUTE_W = 192;
const PLACE_NODE_H = 68;
const snapCoord = (v: number) => Math.round(v / SNAP_GRID) * SNAP_GRID;

/** 为新节点找一个不与现有节点重叠的落位坐标（按 8px 网格对齐）。 */
export function placeNewNode(
  nodes: ReadonlyArray<Pick<DraftNode, "x" | "y">>,
  preferred: { x: number; y: number },
  stepX = 32,
  stepY = 96,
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

/** 为某上游节点的新下游分支计算落位：默认在其右侧（按源节点宽度留足连线间距），若已有下游则向下顺延一行。 */
export function placeBranchChild(g: Pick<Graph, "nodes" | "edges">, sourceId: string): { x: number; y: number } {
  const source = g.nodes.find((n) => n.node_id === sourceId);
  if (!source) return placeNewNode(g.nodes, { x: 248, y: 48 });
  const stepX = source.config.kind === "route" ? PLACE_ROUTE_W + 52 : PLACE_NODE_W + 48;
  const children = g.edges
    .filter((e) => e.source_node_id === sourceId)
    .map((e) => g.nodes.find((n) => n.node_id === e.target_node_id))
    .filter((n): n is DraftNode => !!n);
  const preferred =
    children.length > 0
      ? { x: Math.max(source.x + stepX, ...children.map((c) => c.x)), y: Math.max(...children.map((c) => c.y)) + 96 }
      : { x: source.x + stepX, y: source.y };
  return placeNewNode(g.nodes, preferred, 0, 96);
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

export function connectionKind(source: NodeKind, target: NodeKind): Edge["kind"] | undefined {
  if (source === "trigger") return isStart(target) ? "start" : undefined;
  if (!isTerminal(source) && target !== "trigger" && !isStart(target)) return "data";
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

function createsIllegalRestrictedTrade(g: Pick<Graph, "nodes" | "edges">): boolean {
  const nodes = new Map(g.nodes.map((n) => [n.node_id, n]));
  const dataInputs = new Map<string, InputBinding[]>([...nodes.keys()].map((k) => [k, []]));
  const parents = new Map<string, string[]>([...nodes.keys()].map((k) => [k, []]));
  const children = new Map<string, string[]>([...nodes.keys()].map((k) => [k, []]));

  for (const e of g.edges) {
    if (e.kind !== "data") continue;
    if (!nodes.has(e.source_node_id) || !nodes.has(e.target_node_id)) continue;
    dataInputs.get(e.target_node_id)!.push({
      edge_id: e.edge_id,
      source_node_id: e.source_node_id,
      source_port_id: e.source_port_id,
      target_port_id: e.target_port_id,
    });
    if (!parents.get(e.target_node_id)!.includes(e.source_node_id)) {
      parents.get(e.target_node_id)!.push(e.source_node_id);
      children.get(e.source_node_id)!.push(e.target_node_id);
    }
  }

  const degree = new Map([...parents].map(([k, v]) => [k, v.length]));
  const queue = [...nodes.keys()].filter((k) => !degree.get(k));
  const defaultElig = new Map<string, TradeEligibility>();
  const portElig = new Map<string, Map<string, TradeEligibility>>();
  const eligOf = (nodeId: string, portId: string): TradeEligibility =>
    portElig.get(nodeId)?.get(portId) ?? defaultElig.get(nodeId) ?? "eligible";

  while (queue.length) {
    const k = queue.shift()!;
    const n = nodes.get(k)!;
    const c = n.config;
    const ins = dataInputs.get(k)!;
    let nextDefault: TradeEligibility = "eligible";
    const nextPorts = new Map<string, TradeEligibility>();

    if (c.kind === "set" && ins.length > 0) {
      const inElig = ins.map((inp) => eligOf(inp.source_node_id, inp.source_port_id));
      if (c.operation === "union") {
        nextDefault = inElig.every((e) => e === "eligible")
          ? "eligible"
          : inElig.every((e) => e === "restricted")
            ? "restricted"
            : "mixed";
      } else if (c.operation === "intersection") {
        nextDefault = inElig.some((e) => e === "restricted")
          ? "restricted"
          : inElig.some((e) => e === "mixed")
            ? "mixed"
            : "eligible";
      } else {
        const minInp = ins.find((inp) => inp.target_port_id === "minuend");
        nextDefault = minInp ? eligOf(minInp.source_node_id, minInp.source_port_id) : "eligible";
      }
    } else if (c.kind === "route") {
      const prevInp = ins[0];
      const prevElig = prevInp ? eligOf(prevInp.source_node_id, prevInp.source_port_id) : "eligible";
      for (const rule of c.rules) {
        nextPorts.set(rule.port_id, "eligible");
      }
      nextPorts.set(ROUTE_OTHER_PORT_ID, "eligible");
      nextPorts.set(ROUTE_INCOMPUTABLE_PORT_ID, "restricted");
      nextDefault = prevElig;
    } else if (c.kind === "compute" || c.kind === "sort" || c.kind === "take") {
      const prevInp = ins[0];
      nextDefault = prevInp ? eligOf(prevInp.source_node_id, prevInp.source_port_id) : "eligible";
    } else if (c.kind === "trade" || c.kind === "cancel") {
      const prevInp = ins[0];
      const prevElig = prevInp ? eligOf(prevInp.source_node_id, prevInp.source_port_id) : "eligible";
      if (prevElig === "restricted") return true;
    }

    defaultElig.set(k, nextDefault);
    portElig.set(k, nextPorts);
    for (const child of children.get(k)!) {
      degree.set(child, degree.get(child)! - 1);
      if (!degree.get(child)) queue.push(child);
    }
  }
  return false;
}

/** 推导指定节点上游输入所具备的排序名次与排序得分能力，供条件编辑器按能力门控操作数选项。 */
export function routeInputCapabilities(
  g: Pick<Graph, "nodes" | "edges">,
  nodeId: string,
): { ranked: boolean; scored: boolean; hasStrategyHitCount: boolean } {
  const nodes = new Map(g.nodes.map((n) => [n.node_id, n]));
  const incoming = new Map<string, Edge[]>();
  for (const e of g.edges) {
    if (e.kind !== "data") continue;
    const list = incoming.get(e.target_node_id) ?? [];
    list.push(e);
    incoming.set(e.target_node_id, list);
  }
  type Caps = { ranked: boolean; scored: boolean; hasStrategyHitCount: boolean };
  const memo = new Map<string, Caps>();
  const visiting = new Set<string>();
  const outputOf = (id: string): Caps => {
    if (memo.has(id)) return memo.get(id)!;
    if (visiting.has(id)) return { ranked: false, scored: false, hasStrategyHitCount: false };
    const n = nodes.get(id);
    if (!n) return { ranked: false, scored: false, hasStrategyHitCount: false };
    visiting.add(id);
    let res: Caps;
    if (n.config.kind === "source") {
      res = { ranked: false, scored: false, hasStrategyHitCount: true };
    } else if (n.config.kind === "set") {
      const ins = incoming.get(id) ?? [];
      if (n.config.operation === "difference") {
        const min = ins.find((e) => e.target_port_id === "minuend");
        const minCaps = min ? outputOf(min.source_node_id) : undefined;
        res = { ranked: false, scored: false, hasStrategyHitCount: Boolean(minCaps?.hasStrategyHitCount) };
      } else {
        res = {
          ranked: false,
          scored: false,
          hasStrategyHitCount: ins.some((e) => outputOf(e.source_node_id).hasStrategyHitCount),
        };
      }
    } else if (n.config.kind === "sort") {
      const parent = incoming.get(id)?.[0];
      const parentCaps = parent ? outputOf(parent.source_node_id) : undefined;
      res = {
        ranked: true,
        scored: n.config.method !== "lexicographic",
        hasStrategyHitCount: Boolean(parentCaps?.hasStrategyHitCount),
      };
    } else if (n.config.kind === "compute" || n.config.kind === "route" || n.config.kind === "take") {
      const parent = incoming.get(id)?.[0];
      res = parent ? outputOf(parent.source_node_id) : { ranked: false, scored: false, hasStrategyHitCount: false };
    } else {
      res = { ranked: false, scored: false, hasStrategyHitCount: false };
    }
    visiting.delete(id);
    memo.set(id, res);
    return res;
  };
  const parent = incoming.get(nodeId)?.[0];
  return parent ? outputOf(parent.source_node_id) : { ranked: false, scored: false, hasStrategyHitCount: false };
}

/** 判断指定入口覆盖的路径是否包含交易执行节点；纯选股路径返回 false，以便隐藏计划期限。 */
export function entryHasTradePath(g: Graph, entryId: string): boolean {
  const covered = reachableNodes(g, [entryId]);
  return g.nodes.some((n) => covered.has(n.node_id) && n.config.kind === "trade");
}

const LAYOUT_X0 = 248;
const LAYOUT_Y0 = 48;
const LAYOUT_COL_GAP = 224;
const LAYOUT_ROUTE_COL_GAP = 248;
const LAYOUT_ROW_GAP = 96;
const LAYOUT_COMPONENT_GAP = 32;
const LAYOUT_GRID = 8;

function estimatedNodeRowSpan(n: DraftNode, edges: readonly Edge[]): number {
  if (n.config.kind === "set" && n.config.operation === "difference") {
    return Math.max(LAYOUT_ROW_GAP, snapGrid(32 + 28 * 2 + 4 + 6 + 28));
  }
  if (n.config.kind !== "route") return LAYOUT_ROW_GAP;
  const otherConnected = edges.some(
    (e) => e.source_node_id === n.node_id && e.source_port_id === ROUTE_OTHER_PORT_ID,
  );
  const incConnected = edges.some(
    (e) => e.source_node_id === n.node_id && e.source_port_id === ROUTE_INCOMPUTABLE_PORT_ID,
  );
  const showOther = Boolean(n.config.show_other) || otherConnected;
  const showInc = Boolean(n.config.show_incomputable) || incConnected;
  const count = n.config.rules.length + (showOther ? 1 : 0) + (showInc ? 1 : 0);
  const cardH =
    32 +
    n.config.rules.length * 30 +
    (showOther ? 24 : 0) +
    (showInc ? 24 : 0) +
    Math.max(0, count - 1) * 4 +
    6;
  return Math.max(LAYOUT_ROW_GAP, snapGrid(cardH + 28));
}

function snapGrid(value: number): number {
  return Math.round(value / LAYOUT_GRID) * LAYOUT_GRID;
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
export function autoLayoutGraph(g: Graph): Graph {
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

  // 1. 按最长路径计算全局列号（保留 trigger=0 / source&positions=1 的左对齐语义，不再强行把短链路终点拉到最右）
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

  // 压缩空列编号为连续 0..C-1，并按各列是否包含较宽的条件分流节点计算横向 X 坐标
  const uniqueCols = [...new Set(depth.values())].sort((a, b) => a - b);
  const colIndex = new Map(uniqueCols.map((c, idx) => [c, idx]));
  const nodeCol = new Map<string, number>();
  const colHasRoute = new Set<number>();
  for (const n of g.nodes) {
    const c = colIndex.get(depth.get(n.node_id) ?? 0) ?? 0;
    nodeCol.set(n.node_id, c);
    if (n.config.kind === "route") colHasRoute.add(c);
  }
  const colX = new Map<number, number>();
  let curColX = LAYOUT_X0;
  for (let c = 0; c < uniqueCols.length; c += 1) {
    colX.set(c, snapGrid(curColX));
    curColX += colHasRoute.has(c) ? LAYOUT_ROUTE_COL_GAP : LAYOUT_COL_GAP;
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
      rowHeight.set(row, Math.max(rowHeight.get(row) ?? LAYOUT_ROW_GAP, estimatedNodeRowSpan(n, g.edges)));
    }

    const rowY = new Map<number, number>();
    let curY = yOffset;
    for (let r = 0; r <= maxRow - minRow; r += 1) {
      rowY.set(r, snapGrid(curY));
      curY += rowHeight.get(r) ?? LAYOUT_ROW_GAP;
    }

    for (const n of comp) {
      const col = nodeCol.get(n.node_id) ?? 0;
      const row = (rowOf.get(n.node_id) ?? 0) - minRow;
      assignedX.set(n.node_id, colX.get(col) ?? snapGrid(LAYOUT_X0 + col * LAYOUT_COL_GAP));
      assignedY.set(n.node_id, rowY.get(row) ?? snapGrid(yOffset + row * LAYOUT_ROW_GAP));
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

