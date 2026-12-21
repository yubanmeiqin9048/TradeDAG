/**
 * 工作流图草稿与本地校验。规则与 scheduler/graph.py 的 analyze 一致，用于保存前在画布上就地提示；
 * 后端仍是最终裁决，校验或保存返回的 Problem 按 node_id / edge_id 定位回画布。
 * 与后端不同：收集全部问题而不是在第一处停止；目录可用时校验公式的适用范围与输出选择。
 */
import type { AvailableField, Definition } from "@/api/resources";
import type { components } from "@/api/schema";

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
export const ROUTE_RESERVED_PORT_IDS = new Set(["in", ROUTE_OTHER_PORT_ID, ROUTE_INCOMPUTABLE_PORT_ID]);

export type TradeEligibility = "eligible" | "restricted" | "mixed";

export interface Issue {
  message: string;
  field: string;
  node_id?: string;
  edge_id?: string;
  entry_id?: string;
  port_id?: string;
}

type Context = "candidate" | "position";

interface InputBinding {
  edge_id: string;
  source_node_id: string;
  source_port_id: string;
  target_port_id: string;
}

export interface ComputedFieldMeta {
  source_node_id: string;
  source_node_name: string;
  name: string;
  unit: ValueUnit;
}

interface Step {
  context: Context;
  hasHoldings: boolean;
  holdingUnitIds: Set<string>;
  hasStrategyHitCount: boolean;
  hasWatchlist: boolean;
  ranked: boolean;
  scored: boolean;
  rankDataBacked: boolean;
  defaultEligibility: TradeEligibility;
  portEligibilities: Map<string, TradeEligibility>;
  computedFields: ComputedFieldMeta[];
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

export type TriggerPreset = Extract<NodeConfig, { kind: "trigger" }>["schedule"]["mode"];

export function defaultConfig(
  ...[kind, mode]:
    | [Exclude<NodeKind, "trigger" | "route" | "trade">]
    | ["trigger", TriggerPreset?]
    | ["route", S["RouteNode-Input"]["match_mode"]?]
    | ["trade", TradeAction?]
): NodeConfig {
  switch (kind) {
    case "trigger": {
      const preset: TriggerPreset = mode ?? "manual";
      switch (preset) {
        case "daily":
          return {
            kind,
            name: "定时入口",
            schedule: { mode: "daily", times: ["09:30:00"] },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          };
        case "interval":
          return {
            kind,
            name: "间隔入口",
            schedule: {
              mode: "interval",
              seconds: 30,
              windows: [
                { start: "09:30:00", end: "11:30:00" },
                { start: "13:00:00", end: "15:00:00" },
              ],
            },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          };
        case "watchlist_event":
          return {
            kind,
            name: "股票池变化入口",
            schedule: { mode: "watchlist_event", watchlist_id: "", change: "joined" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          };
        case "order_event":
          return {
            kind,
            name: "委托事件入口",
            schedule: {
              mode: "order_event",
              event_kind: "each_fill",
              scope: "current_workflow",
              node_ids: [],
              unit_ids: [],
              side: null,
            },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          };
        default:
          return {
            kind,
            name: "手动入口",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          };
      }
    }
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
 * 识别普通 A 股代码对应的沪深市场；非受支持代码返回 undefined。
 */
export function marketForCode(code: string): "SH" | "SZ" | undefined {
  if (!/^\d{6}$/.test(code)) return undefined;
  if (/^(?:600|601|603|605|688)/.test(code)) return "SH";
  if (/^(?:000|001|002|003|300|301)/.test(code)) return "SZ";
  return undefined;
}

/** 识别行情参考证券（普通 A 股或沪深常见指数，如 SH.000300、SH.000001、SZ.399001、SZ.399006）。 */
export function isMarketReferenceCode(market: "SH" | "SZ", code: string): boolean {
  if (!/^\d{6}$/.test(code)) return false;
  if (marketForCode(code) === market) return true;
  if (market === "SH" && /^(?:000|880)/.test(code)) return true;
  if (market === "SZ" && /^399/.test(code)) return true;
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
  formulas: readonly FormulaCatalogEntry[] = [],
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
    const byFormula = new Map(formulas.map((f) => [f.formula_id, f]));
    if (createsIllegalRestrictedTrade({ nodes: g.nodes, edges: [...g.edges, candidateEdge] }, byFormula)) {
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
  formulas?: readonly FormulaCatalogEntry[],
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
      formulas,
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
      formulas,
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

const finite = (v: unknown) => typeof v === "number" && Number.isFinite(v);
const decimal = (v: unknown): number | null => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : NaN;
};
type FormulaCatalogEntry = Pick<Definition, "formula_id" | "outputs"> & Partial<Pick<Definition, "text">>;

const DATA_SYMBOL_RE =
  /(?:^|[^\p{L}\p{N}_])(?:C|CLOSE|L|LOW|H|HIGH|O|OPEN|VOL|V|AMOUNT|DYNAINFO|FINANCE|CAPITAL|TOTALCAPITAL|CODELIKE|NAMELIKE|NAMEINCLUDE|INBLOCK|BARSCOUNT)(?![\p{L}\p{N}_])|(?:持仓成本价|持仓收益率|持有交易日数|买入以来最高价|竞价最终价|当日主力净流入|收盘封板|开板次数|收盘封单额|上榜)/iu;

function exprHasMemberData(expr: string): boolean {
  const cleaned = expr.replace(/\{[^}]*\}/g, " ").replace(/'[^'\r\n]*'|"[^"\r\n]*"/g, "''");
  return DATA_SYMBOL_RE.test(cleaned);
}

/**
 * 静态识别所选公式输出是否仅依赖字面量/参数常量（不引用行情、辅助事实、证券代码或持仓字段）。
 * 无法读取公式文本时按非纯常量处理，交由后端最终裁决。
 */
export function isConstantOnlyFormulaUse(
  use: FormulaUse,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
): boolean {
  const text = formulas.get(use.formula_id)?.text;
  if (!text) return false;
  const noComments = text.replace(/\{[^}]*\}/g, " ");
  if (!exprHasMemberData(noComments)) return true;

  const statements = noComments
    .split(";")
    .map((s) => s.trim())
    .filter(Boolean);
  const defs = new Map<string, string>();
  let trailing = "";
  for (const stmt of statements) {
    const match = stmt.match(/^([^\W\d]\w*)\s*:?=\s*([\s\S]+)$|^([^\W\d]\w*)\s*:\s*([\s\S]+)$/u);
    if (match) {
      const name = (match[1] ?? match[3] ?? "").toUpperCase();
      const body = match[2] ?? match[4] ?? "";
      defs.set(name, body);
    } else {
      trailing = stmt;
    }
  }

  const roots = use.outputs.length > 0 ? use.outputs.map((o) => o.toUpperCase()) : [null];
  const hasData = (body: string, visited: Set<string>): boolean => {
    if (exprHasMemberData(body)) return true;
    const cleaned = body.replace(/'[^'\r\n]*'|"[^"\r\n]*"/g, "''");
    const ids = cleaned.match(/[^\W\d]\w*/gu) ?? [];
    for (const raw of ids) {
      const key = raw.toUpperCase();
      if (!visited.has(key) && defs.has(key)) {
        visited.add(key);
        if (hasData(defs.get(key)!, visited)) return true;
      }
    }
    return false;
  };

  for (const root of roots) {
    const body = root === null ? trailing : defs.get(root);
    if (body === undefined) return false;
    if (hasData(body, new Set(root === null ? [] : [root]))) return false;
  }
  return true;
}

function operandIsReal(
  op: NumericOperand,
  rankDataBacked: boolean,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
): boolean {
  if (op.kind === "constant") return false;
  if (op.kind === "field") {
    if (op.namespace === "sort" && (op.field === "rank" || op.field === "score")) return rankDataBacked;
    return true;
  }
  if (op.kind === "expression") return Boolean(op.text.trim());
  if (op.kind === "set_stat") {
    if (op.stat === "count") return false;
    if (op.stat === "match_count" || op.stat === "match_ratio") {
      return Boolean(op.condition && op.condition.items.length > 0);
    }
    return Boolean(op.target && operandIsReal(op.target, rankDataBacked, formulas));
  }
  return !isConstantOnlyFormulaUse(op.use, formulas);
}

function comparisonHasRealOperand(
  comparison: Comparison,
  rankDataBacked: boolean,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
): boolean {
  if (operandIsReal(comparison.threshold, rankDataBacked, formulas)) return true;
  if (comparison.upper != null && operandIsReal(comparison.upper, rankDataBacked, formulas)) return true;
  return false;
}

function conditionLifts(
  cond: Exclude<ConditionNode, { kind: "group" }>,
  rankDataBacked: boolean,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
  forOther: boolean,
): boolean {
  if (cond.kind === "compare") {
    return (
      operandIsReal(cond.left, rankDataBacked, formulas) ||
      comparisonHasRealOperand(cond.comparison, rankDataBacked, formulas)
    );
  }
  if (cond.use.outputs.length === 0) return !isConstantOnlyFormulaUse(cond.use, formulas);
  const flags = cond.use.outputs
    .filter((name) => name in cond.comparisons)
    .map(
      (name) =>
        !isConstantOnlyFormulaUse({ ...cond.use, outputs: [name] }, formulas) ||
        comparisonHasRealOperand(cond.comparisons[name]!, rankDataBacked, formulas),
    );
  if (!flags.length) return !isConstantOnlyFormulaUse(cond.use, formulas);
  if (forOther) {
    return cond.combine === "all" ? flags.every(Boolean) : flags.some(Boolean);
  }
  return cond.combine === "all" ? flags.some(Boolean) : flags.every(Boolean);
}

function nodeLiftsMatch(
  cond: ConditionNode,
  rankDataBacked: boolean,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
): boolean {
  if (cond.kind === "group") {
    const flags = cond.items.map((item) => nodeLiftsMatch(item, rankDataBacked, formulas));
    return cond.combine === "all" ? flags.some(Boolean) : flags.length > 0 && flags.every(Boolean);
  }
  return conditionLifts(cond, rankDataBacked, formulas, false);
}

function nodeLiftsOther(
  cond: ConditionNode,
  rankDataBacked: boolean,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
): boolean {
  if (cond.kind === "group") {
    const flags = cond.items.map((item) => nodeLiftsOther(item, rankDataBacked, formulas));
    return cond.combine === "all" ? flags.length > 0 && flags.every(Boolean) : flags.some(Boolean);
  }
  return conditionLifts(cond, rankDataBacked, formulas, true);
}

function ruleLiftsMatch(
  rule: RouteRule,
  rankDataBacked: boolean,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
): boolean {
  return nodeLiftsMatch(rule.condition, rankDataBacked, formulas);
}

function ruleLiftsOther(
  rule: RouteRule,
  rankDataBacked: boolean,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
): boolean {
  return nodeLiftsOther(rule.condition, rankDataBacked, formulas);
}

function portEligibilityOf(step: Step | undefined, portId: string): TradeEligibility {
  if (!step) return "eligible";
  return step.portEligibilities.get(portId) ?? step.defaultEligibility;
}

function createsIllegalRestrictedTrade(
  g: Pick<Graph, "nodes" | "edges">,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
): boolean {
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
  const steps = new Map<string, Step>();

  while (queue.length) {
    const k = queue.shift()!;
    const n = nodes.get(k)!;
    const c = n.config;
    const ins = dataInputs.get(k)!;
    let defaultEligibility: TradeEligibility = "eligible";
    let rankDataBacked = false;
    const portEligibilities = new Map<string, TradeEligibility>();

    if (c.kind === "set" && ins.length > 0) {
      const inElig = ins.map((inp) => portEligibilityOf(steps.get(inp.source_node_id), inp.source_port_id));
      if (c.operation === "union") {
        defaultEligibility = inElig.every((e) => e === "eligible")
          ? "eligible"
          : inElig.every((e) => e === "restricted")
            ? "restricted"
            : "mixed";
      } else if (c.operation === "intersection") {
        defaultEligibility = inElig.some((e) => e === "restricted")
          ? "restricted"
          : inElig.some((e) => e === "mixed")
            ? "mixed"
            : "eligible";
      } else {
        const minInp = ins.find((inp) => inp.target_port_id === "minuend");
        defaultEligibility = minInp ? portEligibilityOf(steps.get(minInp.source_node_id), minInp.source_port_id) : "eligible";
      }
    } else if (c.kind === "route") {
      const prevInp = ins[0];
      const prevStep = prevInp ? steps.get(prevInp.source_node_id) : undefined;
      const prevElig = prevInp ? portEligibilityOf(prevStep, prevInp.source_port_id) : "eligible";
      rankDataBacked = prevStep?.rankDataBacked ?? false;
      for (const rule of c.rules) {
        const lifts = ruleLiftsMatch(rule, rankDataBacked, formulas);
        portEligibilities.set(rule.port_id, prevElig === "eligible" || lifts ? "eligible" : prevElig);
      }
      const liftsOther = c.rules.some((r) => ruleLiftsOther(r, rankDataBacked, formulas));
      portEligibilities.set(ROUTE_OTHER_PORT_ID, prevElig === "eligible" || liftsOther ? "eligible" : prevElig);
      portEligibilities.set(ROUTE_INCOMPUTABLE_PORT_ID, "restricted");
      defaultEligibility = prevElig;
    } else if (c.kind === "compute") {
      const prevInp = ins[0];
      const prevStep = prevInp ? steps.get(prevInp.source_node_id) : undefined;
      defaultEligibility = prevInp ? portEligibilityOf(prevStep, prevInp.source_port_id) : "eligible";
      rankDataBacked = prevStep?.rankDataBacked ?? false;
    } else if (c.kind === "sort") {
      const prevInp = ins[0];
      defaultEligibility = prevInp ? portEligibilityOf(steps.get(prevInp.source_node_id), prevInp.source_port_id) : "eligible";
      rankDataBacked = c.terms.some((t) => {
        if (t.weight <= 0) return false;
        const val = sortTermValue(t);
        return val ? operandIsReal(val, false, formulas) : false;
      });
    } else if (c.kind === "take") {
      const prevInp = ins[0];
      const prevStep = prevInp ? steps.get(prevInp.source_node_id) : undefined;
      defaultEligibility = prevInp ? portEligibilityOf(prevStep, prevInp.source_port_id) : "eligible";
      rankDataBacked = prevStep?.rankDataBacked ?? false;
    } else if (c.kind === "trade" || c.kind === "cancel") {
      const prevInp = ins[0];
      const prevElig = prevInp ? portEligibilityOf(steps.get(prevInp.source_node_id), prevInp.source_port_id) : "eligible";
      if (prevElig === "restricted") return true;
    }

    steps.set(k, {
      context: c.kind === "positions" || c.kind === "open_orders" ? "position" : "candidate",
      hasHoldings: c.kind === "positions" || c.kind === "open_orders",
      holdingUnitIds: new Set(),
      hasStrategyHitCount: c.kind === "source",
      hasWatchlist: c.kind === "watchlist",
      ranked: false,
      scored: false,
      rankDataBacked,
      defaultEligibility,
      portEligibilities,
      computedFields: [],
    });
    for (const child of children.get(k)!) {
      degree.set(child, degree.get(child)! - 1);
      if (!degree.get(child)) queue.push(child);
    }
  }
  return false;
}

function formulaUseIssue(
  use: FormulaUse,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
  kind: "route" | "sort",
): string | null {
  if (!use.formula_id.trim()) return kind === "route" ? "须选择公式" : "须选择公式与输出";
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

function validateSignalComparison(
  comparison: Comparison,
  portId: string,
  at: (message: string, field: string, port_id?: string) => void,
) {
  if (signalComparisonValue(comparison) === null) {
    at("信号输出仅支持判断是或否", "comparisons", portId);
  }
}

function validateOperand(
  op: NumericOperand,
  portId: string,
  prev: Step,
  at: (message: string, field: string, port_id?: string) => void,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
  allowSignal = true,
  rejectUnscopedPosition = false,
) {
  if (op.kind === "constant") {
    if (!finite(op.value)) at("常量数值无效", "comparisons", portId);
    return;
  }
  if (op.kind === "set_stat") {
    if (op.stat === "count") {
      if (op.target != null || op.condition != null) {
        at("成员数统计不需要目标值或条件", "stat", portId);
      }
    } else if (op.stat === "match_count" || op.stat === "match_ratio") {
      if (op.target != null) at("条件计数与占比统计不能指定数值目标", "target", portId);
      if (!op.condition) {
        at("条件计数与占比统计必须配置条件组", "condition", portId);
      } else {
        validateConditionGroup(op.condition, portId, prev, at, formulas);
      }
    } else {
      if (op.condition != null) at("数值集合统计不能指定条件组", "condition", portId);
      if (!op.target) {
        at("数值集合统计必须指定目标值来源", "target", portId);
      } else {
        validateOperand(op.target, portId, prev, at, formulas, true, rejectUnscopedPosition);
      }
    }
    if (op.fallback != null && typeof op.fallback !== "number") {
      validateOperand(op.fallback, portId, prev, at, formulas, false, rejectUnscopedPosition);
    }
    return;
  }
  if (op.kind === "field") {
    if (!op.field.trim()) {
      at("字段引用不能为空", "value", portId);
      return;
    }
    if (op.security && !isMarketReferenceCode(op.security.market, op.security.code)) {
      at(`参考证券 ${op.security.market}.${op.security.code} 不受支持`, "security", portId);
    }
    if (op.namespace === "source") {
      if (!prev.hasStrategyHitCount) {
        at("当前输入缺少来源策略命中数字段，须先接入选股来源", "value", portId);
      }
      return;
    }
    if (op.namespace === "watchlist" || op.namespace === "watchlist_field") {
      if (!prev.hasWatchlist) {
        at("当前输入缺少股票池入池快照，须先接入股票池节点", "value", portId);
      }
      return;
    }
    if (op.namespace === "sort") {
      if ((op.field === "score" && !prev.scored) || (op.field === "rank" && !prev.ranked)) {
        at("须有本路径可用的排序依据", "value", portId);
      }
      return;
    }
    if (
      op.namespace === "unit" ||
      op.namespace === "position" ||
      op.namespace === "trade" ||
      op.namespace === "open_order"
    ) {
      if (op.unit_scope === "fixed") {
        if (!op.unit_id?.trim()) at("固定引用单元时必须指定交易单元", "comparisons", portId);
      } else if (rejectUnscopedPosition) {
        at("多单元持仓排序不能直接引用未指定单元的持仓字段，请指定固定单元或先用计算节点生成综合值", "terms", portId);
      } else if (!prev.hasHoldings && prev.holdingUnitIds.size === 0) {
        at("当前输入缺少明确交易单元归属，请先接入持仓、在途委托或在筛选中指定交易单元", "comparisons", portId);
      }
      return;
    }
    if (op.namespace === "computed") {
      const matching = prev.computedFields.filter((f) => f.name === op.field);
      if (matching.length === 0) {
        at(`上游不存在计算字段「${op.field}」`, "value", portId);
      } else if (matching.length > 1 && !op.source_node_id) {
        at(`存在多个同名计算字段「${op.field}」，请指定来源节点`, "value", portId);
      } else if (op.source_node_id && !matching.some((f) => f.source_node_id === op.source_node_id)) {
        at(`指定来源节点不包含计算字段「${op.field}」`, "value", portId);
      }
    }
    if (op.fallback != null && typeof op.fallback !== "number") {
      validateOperand(op.fallback, portId, prev, at, formulas, false, rejectUnscopedPosition);
    }
    return;
  }
  if (op.kind === "expression") {
    if (!op.text.trim()) {
      at("表达式不能为空", "text", portId);
    }
    if (rejectUnscopedPosition && /(持仓股数|可卖股数|持仓成本|持仓收益率|持有交易日数|买入以来最高价|POSITION_)/i.test(op.text)) {
      at("多单元持仓排序不能直接引用未指定单元的持仓字段，请指定固定单元或先用计算节点生成综合值", "terms", portId);
    }
    if (op.security && !isMarketReferenceCode(op.security.market, op.security.code)) {
      at(`参考证券 ${op.security.market}.${op.security.code} 不受支持`, "security", portId);
    }
    if (op.fallback != null && typeof op.fallback !== "number") {
      validateOperand(op.fallback, portId, prev, at, formulas, false, rejectUnscopedPosition);
    }
    return;
  }
  if (!op.use.formula_id.trim()) {
    at("公式操作数须选择公式", "comparisons", portId);
    return;
  }
  const sec = op.security ?? op.use.security;
  if (sec && !isMarketReferenceCode(sec.market, sec.code)) {
    at(`参考证券 ${sec.market}.${sec.code} 不受支持`, "security", portId);
  }
  for (const paramVal of Object.values(op.use.parameters ?? {})) {
    if (typeof paramVal !== "number") {
      validateOperand(paramVal, portId, prev, at, formulas, false);
    }
  }
  if (op.fallback != null && typeof op.fallback !== "number") {
    validateOperand(op.fallback, portId, prev, at, formulas, false);
  }
  const def = formulas.get(op.use.formula_id);
  const outName = (op.output ?? "").trim();
  if (!outName) {
    if (def && def.outputs.length > 0 && op.use.outputs.length > 0) {
      at("公式操作数须选择单个命名输出且与引用一致", "comparisons", portId);
    }
    return;
  }
  if (op.use.outputs.length !== 1 || op.use.outputs[0] !== outName) {
    at("公式操作数须选择单个命名输出且与引用一致", "comparisons", portId);
    return;
  }
  if (def && def.outputs.length > 0 && !def.outputs.some((o) => o.name === outName)) {
    at("所选公式输出不存在", "comparisons", portId);
    return;
  }
  if (!allowSignal && isSignalOutput(def, outName)) {
    at("信号输出不能作为数值比较的右操作数或区间端点", "comparisons", portId);
  }
}

function validateComparison(
  comparison: Comparison,
  portId: string,
  prev: Step,
  at: (message: string, field: string, port_id?: string) => void,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
) {
  validateOperand(comparison.threshold, portId, prev, at, formulas, false);
  const upper = comparison.upper ?? null;
  if (comparison.operator === "between") {
    if (upper === null) {
      at("闭区间须配置上限操作数", "comparisons", portId);
      return;
    }
    validateOperand(upper, portId, prev, at, formulas, false);
    if (
      comparison.threshold.kind === "constant" &&
      upper.kind === "constant" &&
      finite(comparison.threshold.value) &&
      finite(upper.value) &&
      upper.value < comparison.threshold.value
    ) {
      at("闭区间上限不能小于下限", "comparisons", portId);
    }
  } else if (upper !== null) {
    at("仅闭区间运算符支持上限", "comparisons", portId);
  }
}

function validateConditionGroup(
  group: ConditionGroup,
  portId: string,
  prev: Step,
  at: (message: string, field: string, port_id?: string) => void,
  formulas: ReadonlyMap<string, FormulaCatalogEntry>,
) {
  if (!group.items.length) {
    at("条件组至少需要一个条件或子条件组", "conditions", portId);
    return;
  }
  for (const cond of group.items) {
    if (cond.kind === "group") {
      validateConditionGroup(cond, portId, prev, at, formulas);
      continue;
    }
    if (cond.kind === "compare") {
      validateOperand(cond.left, portId, prev, at, formulas, true);
      if (isSignalOperand(cond.left, formulas)) {
        validateSignalComparison(cond.comparison, portId, at);
        validateOperand(cond.comparison.threshold, portId, prev, at, formulas, false);
      } else {
        validateComparison(cond.comparison, portId, prev, at, formulas);
      }
      continue;
    }
    const useIssue = formulaUseIssue(cond.use, formulas, "route");
    if (useIssue) at(useIssue, "use", portId);
    const names = Object.keys(cond.comparisons);
    if (names.length !== cond.use.outputs.length || names.some((name) => !cond.use.outputs.includes(name))) {
      at("每个选定输出必须且只能配置一条比较规则", "comparisons", portId);
    }
    if (!useIssue && cond.use.outputs.length === 0 && cond.combine !== "all") {
      at("仅筛选公式无需组合输出", "combine", portId);
    }
    for (const [outName, comparison] of Object.entries(cond.comparisons)) {
      if (isSignalFormulaOutput(cond.use.formula_id, outName, formulas)) {
        validateSignalComparison(comparison, portId, at);
      } else {
        validateComparison(comparison, portId, prev, at, formulas);
      }
    }
  }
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

function configIssues(n: DraftNode, prev: Step, out: Issue[], formulas: ReadonlyMap<string, FormulaCatalogEntry>) {
  const c = n.config;
  const at = (message: string, field: string, port_id?: string) =>
    out.push(port_id ? { message, field, node_id: n.node_id, port_id } : { message, field, node_id: n.node_id });
  if (c.kind === "compute") {
    if (!c.fields.length) {
      at("计算节点至少需要一个计算项", "fields");
      return;
    }
    const localNames = new Set<string>();
    const progressive: Step = { ...prev, computedFields: [...prev.computedFields] };
    const nodeName = (n.name ?? "").trim() || "计算";
    for (const item of c.fields) {
      if (item.kind === "field") {
        const clean = item.name.trim();
        if (!clean) {
          at("计算字段名称不能为空", "fields");
        } else if (localNames.has(clean)) {
          at(`同一计算节点内字段名称「${clean}」重复`, "fields");
        } else {
          localNames.add(clean);
        }
        validateOperand(item.value, "out", progressive, at, formulas, true);
        if (clean) {
          progressive.computedFields = deduplicateComputedMeta([
            ...progressive.computedFields,
            { source_node_id: n.node_id, source_node_name: nodeName, name: clean, unit: item.unit },
          ]);
        }
      } else {
        if (!item.use.formula_id.trim()) {
          at("多输出公式项须选择公式", "fields");
        } else {
          const sec = item.use.security;
          if (sec && !isMarketReferenceCode(sec.market, sec.code)) {
            at(`参考证券 ${sec.market}.${sec.code} 不受支持`, "security");
          }
          for (const paramVal of Object.values(item.use.parameters ?? {})) {
            if (typeof paramVal !== "number") {
              validateOperand(paramVal, "out", progressive, at, formulas, false);
            }
          }
          const aliases = item.aliases ?? {};
          const emittedNames = item.use.outputs.length
            ? item.use.outputs.map((o) => (aliases[o] ?? o).trim())
            : [(aliases["信号"] ?? "信号").trim()];
          for (const nm of emittedNames) {
            if (!nm) {
              at("公式输出别名不能为空", "fields");
            } else if (localNames.has(nm)) {
              at(`同一计算节点内字段名称「${nm}」重复`, "fields");
            } else {
              localNames.add(nm);
              progressive.computedFields = deduplicateComputedMeta([
                ...progressive.computedFields,
                { source_node_id: n.node_id, source_node_name: nodeName, name: nm, unit: "number" },
              ]);
            }
          }
        }
        if (item.fallback != null && typeof item.fallback !== "number") {
          validateOperand(item.fallback, "out", progressive, at, formulas, false);
        }
      }
    }
  } else if (c.kind === "route") {
    if (!c.rules.length) at("条件分流至少需要一条普通规则", "rules");
    const routeUnits = c.unit_ids ?? [];
    if (routeUnits.length && (new Set(routeUnits).size !== routeUnits.length || routeUnits.some((u) => !u.trim()))) {
      at("筛选指定的交易单元不能重复或为空", "unit_ids");
    }
    const routeStep: Step = routeUnits.length
      ? { ...prev, context: "position", holdingUnitIds: new Set(routeUnits) }
      : prev;
    const seenPorts = new Set<string>();
    const seenNames = new Set<string>(["其他", "不可计算"]);
    for (const rule of c.rules) {
      if (!rule.port_id.trim() || ROUTE_RESERVED_PORT_IDS.has(rule.port_id) || seenPorts.has(rule.port_id)) {
        at("规则端口身份为空、重复或与保留端口冲突", "ports", rule.port_id);
      } else {
        seenPorts.add(rule.port_id);
      }
      const cleanName = rule.name.trim();
      if (!cleanName) {
        at("规则名称不能为空", "rules", rule.port_id);
      } else if (seenNames.has(cleanName)) {
        at("同一节点内的规则名称不能重复或与固定出口重名", "rules", rule.port_id);
      } else {
        seenNames.add(cleanName);
      }
      if (rule.confirmation?.mode === "consecutive_count" && rule.confirmation.count < 1) {
        at("连续满足次数须为正整数", "rules", rule.port_id);
      }
      if (rule.confirmation?.mode === "duration_seconds" && rule.confirmation.seconds <= 0) {
        at("持续满足秒数须大于 0", "rules", rule.port_id);
      }
      validateConditionGroup(rule.condition, rule.port_id, routeStep, at, formulas);
    }
  } else if (c.kind === "sort") {
    if (c.top_n != null && (!Number.isInteger(c.top_n) || c.top_n < 0)) {
      at("截取数量不能为负", "top_n");
    }
    if (
      !c.terms.length ||
      (c.method === "single" && c.terms.length !== 1) ||
      c.terms.some((t) => !finite(t.weight) || t.weight < 0) ||
      !c.terms.some((t) => t.weight > 0)
    ) {
      at("排序项、方向或权重无效", "terms");
    }
    const rejectUnscoped = prev.holdingUnitIds.size > 1;
    for (const t of c.terms) {
      const val = sortTermValue(t);
      if (!val) {
        at("每个排序项须配置排序值或公式输出", "terms");
      } else if (val.kind === "formula") {
        const useIssue = formulaUseIssue(val.use, formulas, "sort");
        if (useIssue) at(useIssue, "terms");
        if (val.use.outputs.length > 1) at("每个排序项须选择一个输出", "terms");
        const sec = val.security ?? val.use.security;
        if (sec && !isMarketReferenceCode(sec.market, sec.code)) {
          at(`参考证券 ${sec.market}.${sec.code} 不受支持`, "security");
        }
        for (const paramVal of Object.values(val.use.parameters ?? {})) {
          if (typeof paramVal !== "number") {
            validateOperand(paramVal, "out", prev, at, formulas, false, rejectUnscoped);
          }
        }
      } else {
        validateOperand(val, "out", prev, at, formulas, true, rejectUnscoped);
      }
    }
  } else if (c.kind === "take") {
    if (!Number.isInteger(c.count) || c.count < 0)
      at("截取数量不能为负", "count");
  } else if (c.kind === "watchlist_write") {
    if (!c.watchlist_id.trim()) at("须选择目标股票池", "watchlist_id");
    const cap = c.capture_fields ?? [];
    if (cap.length) {
      const cleaned = cap.map((name) => name.trim());
      if (cleaned.some((name) => !name) || new Set(cleaned).size !== cleaned.length) {
        at("显式捕获字段名不能为空或重复", "capture_fields");
      } else if (c.operation !== "remove") {
        const availableNames = new Set(prev.computedFields.map((item) => item.name));
        const missing = cleaned.filter((name) => !availableNames.has(name));
        if (missing.length) {
          at(`上游不存在捕获字段「${missing.join("、")}」`, "capture_fields");
        }
      }
    }
  } else if (c.kind === "trade") {
    const scope = c.unit_scope ?? "fixed";
    const ids = c.unit_ids ?? [];
    if (scope === "inherit") {
      if (!prev.hasHoldings && prev.holdingUnitIds.size === 0) {
        at("当前输入缺少交易单元归属，请改为指定交易单元或从持仓路径接入", "edges");
      }
      if (ids.length > 0) {
        at("沿用输入归属时不能同时指定交易单元列表", "unit_ids");
      }
    } else if (!ids.length || new Set(ids).size !== ids.length || ids.some((u) => !u.trim())) {
      at("须明确选择不同的交易单元", "unit_ids");
    }
    const s = c.sizing;
    const tradePrev =
      scope === "fixed" && ids.length > 0
        ? { ...prev, hasHoldings: true, hasUnitScope: true }
        : prev;
    const BUY_MODES = new Set([
      "fixed_shares",
      "fixed_amount",
      "available_cash_pct",
      "total_assets_pct",
      "equal_batch",
      "remaining_quota",
    ]);
    const SELL_MODES = new Set(["all", "fixed_shares", "fixed_amount", "position_pct", "sellable_pct"]);
    const REBALANCE_MODES = new Set(["target_shares", "target_value", "target_weight_pct", "equal_weight_batch"]);
    if (!s) {
      at("请设置交易数量方式", "sizing");
    } else {
      if (c.action === "buy" && !BUY_MODES.has(s.mode)) {
        at("买入节点不支持当前数量方式", "sizing");
      } else if (c.action === "sell" && !SELL_MODES.has(s.mode)) {
        at("卖出节点不支持当前数量方式", "sizing");
      } else if (c.action === "rebalance" && !REBALANCE_MODES.has(s.mode)) {
        at("调仓节点不支持当前数量方式", "sizing");
      }
      const valSpec = tradeSizingValue(s);
      if (s.mode === "all" || s.mode === "remaining_quota") {
        if (s.shares != null || s.value != null) {
          at("全部卖出与按剩余名额分配无需填写数值", "sizing");
        }
      } else if (!valSpec) {
        at("请填写交易数量、金额或比例", "sizing");
      } else {
        validateOperand(valSpec, "in", tradePrev, at, formulas, false);
        if (valSpec.kind === "constant") {
          const v = valSpec.value;
          if (!Number.isFinite(v)) {
            at("交易数量或比例须为有限数值", "sizing");
          } else if (s.mode === "fixed_shares" && (!Number.isInteger(v) || v <= 0)) {
            at("固定股数须为正整数", "sizing");
          } else if (s.mode === "fixed_amount" && v <= 0) {
            at("固定金额须大于 0", "sizing");
          } else if (
            (s.mode === "available_cash_pct" ||
              s.mode === "total_assets_pct" ||
              s.mode === "equal_batch" ||
              s.mode === "position_pct" ||
              s.mode === "sellable_pct" ||
              s.mode === "equal_weight_batch") &&
            (v <= 0 || v > 1)
          ) {
            at("比例须在 0% 到 100% 之间（不含 0%）", "sizing");
          } else if (s.mode === "target_shares" && (!Number.isInteger(v) || v < 0)) {
            at("调仓目标股数须为非负整数", "sizing");
          } else if (s.mode === "target_value" && v < 0) {
            at("调仓目标市值不能为负", "sizing");
          } else if (s.mode === "target_weight_pct" && (v < 0 || v > 1)) {
            at("目标仓位比例须在 0% 到 100% 之间", "sizing");
          }
        }
      }
      if (c.action !== "rebalance") {
        if (s.direction && s.direction !== "both") {
          at("仅调仓节点可限制调仓方向", "sizing");
        }
        if (s.min_delta != null) {
          at("仅调仓节点可设置最小调整差额", "sizing");
        }
      } else if (s.min_delta != null) {
        validateOperand(s.min_delta, "in", tradePrev, at, formulas, false);
        if (s.min_delta.kind === "constant") {
          const mv = s.min_delta.value;
          if (!Number.isFinite(mv) || mv <= 0) {
            at("最小调整差额阈值须大于 0", "sizing");
          } else if ((s.min_delta_unit ?? "amount") === "weight_pct" && mv > 1) {
            at("最小调整仓位比例须在 0% 到 100% 之间", "sizing");
          }
        }
      }
    }
    if (c.max_buy_count != null) {
      if (c.action !== "buy") {
        at("仅买入节点可设置本次最多买入证券数", "max_buy_count");
      } else if (!Number.isInteger(c.max_buy_count) || c.max_buy_count <= 0) {
        at("本次最多买入证券数须为正整数", "max_buy_count");
      }
    }
    const r = c.rule ?? defaultRule(c.action);
    const p = r.pricing ?? defaultPricing(c.action);
    const rank = p.rank ?? null;
    const price = decimal(p.price);
    const offsetMode = p.offset_mode ?? "none";
    const offsetVal = decimal(p.offset_value);
    if (offsetMode === "none") {
      if (offsetVal !== null && offsetVal !== 0) {
        at("未启用价格偏移时偏移量须为 0", "pricing");
      }
    } else if (offsetMode === "amount") {
      if (offsetVal === null || !Number.isFinite(offsetVal)) {
        at("金额偏移量无效", "pricing");
      }
    } else if (offsetVal === null || !Number.isFinite(offsetVal) || offsetVal <= -1) {
      at("比例偏移量须大于 -100%", "pricing");
    }
    if (p.mode === "bid" || p.mode === "ask") {
      if (
        rank === null ||
        ![1, 2, 3, 4, 5].includes(rank) ||
        price !== null ||
        p.value != null ||
        r.pre_submit ||
        r.opening_auction ||
        r.closing_auction
      ) {
        at("盘口定价仅限连续竞价有效档位", "pricing");
      }
    } else if (p.mode === "counterparty" || p.mode === "same_side") {
      if (
        (rank !== null && ![1, 2, 3, 4, 5].includes(rank)) ||
        price !== null ||
        p.value != null ||
        r.pre_submit ||
        r.opening_auction ||
        r.closing_auction
      ) {
        at("对手方或同侧盘口定价仅限连续竞价 1 至 5 档", "pricing");
      }
    } else if (p.mode === "fixed") {
      if (rank !== null || p.value != null || price === null || !Number.isFinite(price) || price <= 0) {
        at("固定价格须为正数", "pricing");
      }
    } else if (p.mode === "field") {
      if (rank !== null || price !== null || p.value?.kind !== "field") {
        at("字段定价须选择有效字段引用", "pricing");
      }
    } else if (p.mode === "formula") {
      if (rank !== null || price !== null || (p.value?.kind !== "formula" && p.value?.kind !== "expression")) {
        at("公式定价须选择有效公式输出或表达式", "pricing");
      }
    } else if (rank !== null || price !== null || p.value != null) {
      at("参考价定价不能同时填写档位、固定价或动态来源", "pricing");
    }
  } else if (c.kind === "cancel") {
    const scope = c.unit_scope ?? "inherit";
    const ids = c.unit_ids ?? [];
    if (scope === "inherit") {
      if (!prev.hasHoldings && prev.holdingUnitIds.size === 0) {
        at("当前输入缺少交易单元归属，请改为指定交易单元或从持仓、在途委托路径接入", "edges");
      }
      if (ids.length > 0) {
        at("沿用输入归属时不能同时指定交易单元列表", "unit_ids");
      }
    } else if (!ids.length || new Set(ids).size !== ids.length || ids.some((u) => !u.trim())) {
      at("须明确选择不同的交易单元", "unit_ids");
    }
  }
}

const BEIJING_CLOCK_PATTERN = /^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$/;

/** 判断指定入口覆盖的路径是否包含交易执行节点；纯选股路径返回 false，以便隐藏计划期限。 */
export function entryHasTradePath(g: Graph, entryId: string): boolean {
  const covered = reachableNodes(g, [entryId]);
  return g.nodes.some((n) => covered.has(n.node_id) && n.config.kind === "trade");
}

/** 返回全部问题；空数组表示本地校验通过。 */
export function validate(g: Graph, formulas: readonly FormulaCatalogEntry[] = []): Issue[] {
  const out: Issue[] = [];
  const byFormula = new Map(formulas.map((formula) => [formula.formula_id, formula]));

  const nodes = new Map<string, DraftNode>();
  const portsByNode = new Map<string, Map<string, PortDescriptor>>();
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
    const portMap = new Map<string, PortDescriptor>();
    for (const p of nodePorts(n.config)) {
      portMap.set(p.port_id, p);
    }
    portsByNode.set(n.node_id, portMap);
  }

  const incomingByPort = new Map<string, Edge[]>();
  const outgoingByPort = new Map<string, Edge[]>();
  const dataInputs = new Map<string, InputBinding[]>([...nodes.keys()].map((k) => [k, []]));
  const parents = new Map<string, string[]>([...nodes.keys()].map((k) => [k, []]));
  const children = new Map<string, string[]>([...nodes.keys()].map((k) => [k, []]));
  const seenEdgeIds = new Set<string>();
  const seenPortPairs = new Set<string>();
  const portKey = (nodeId: string, portId: string) => `${nodeId}\0${portId}`;

  for (const e of g.edges) {
    const a = e.source_node_id;
    const spId = e.source_port_id;
    const b = e.target_node_id;
    const tpId = e.target_port_id;
    if (!e.edge_id.trim() || seenEdgeIds.has(e.edge_id) || !nodes.has(a) || !nodes.has(b)) {
      out.push({
        message: "连线标识为空、重复或节点不存在",
        field: "edges",
        edge_id: e.edge_id,
      });
      continue;
    }
    seenEdgeIds.add(e.edge_id);

    const sourcePort = portsByNode.get(a)?.get(spId);
    if (!sourcePort) {
      out.push({
        message: "起点输出端口不存在",
        field: "source_port_id",
        node_id: a,
        edge_id: e.edge_id,
        port_id: spId,
      });
      continue;
    }
    if (sourcePort.direction !== "out") {
      out.push({
        message: "连线起点必须是输出端口",
        field: "source_port_id",
        node_id: a,
        edge_id: e.edge_id,
        port_id: spId,
      });
      continue;
    }

    const targetPort = portsByNode.get(b)?.get(tpId);
    if (!targetPort) {
      out.push({
        message: "终点输入端口不存在",
        field: "target_port_id",
        node_id: b,
        edge_id: e.edge_id,
        port_id: tpId,
      });
      continue;
    }
    if (targetPort.direction !== "in") {
      out.push({
        message: "连线终点必须是输入端口",
        field: "target_port_id",
        node_id: b,
        edge_id: e.edge_id,
        port_id: tpId,
      });
      continue;
    }

    if (sourcePort.edge_kind !== e.kind || targetPort.edge_kind !== e.kind) {
      out.push({
        message: "连线类型与端口不匹配",
        field: "edges",
        node_id: b,
        edge_id: e.edge_id,
        port_id: tpId,
      });
      continue;
    }

    const pairKey = `${a}\0${spId}\0${b}\0${tpId}`;
    if (seenPortPairs.has(pairKey)) {
      out.push({
        message: "同一对端口不能重复连线",
        field: "edges",
        edge_id: e.edge_id,
      });
      continue;
    }
    seenPortPairs.add(pairKey);

    if (e.kind === "data" && !sourcePort.data_types.some((t) => targetPort.data_types.includes(t))) {
      out.push({
        message: "端口数据类型不匹配",
        field: "edges",
        node_id: b,
        edge_id: e.edge_id,
        port_id: tpId,
      });
    }

    const outKey = portKey(a, spId);
    const outList = outgoingByPort.get(outKey) ?? [];
    outList.push(e);
    outgoingByPort.set(outKey, outList);

    const inKey = portKey(b, tpId);
    const inList = incomingByPort.get(inKey) ?? [];
    inList.push(e);
    incomingByPort.set(inKey, inList);

    if (e.kind === "data") {
      dataInputs.get(b)!.push({
        edge_id: e.edge_id,
        source_node_id: a,
        source_port_id: spId,
        target_port_id: tpId,
      });
      if (!parents.get(b)!.includes(a)) {
        parents.get(b)!.push(a);
        children.get(a)!.push(b);
      }
    }
  }

  const degree = new Map([...parents].map(([k, v]) => [k, v.length]));
  const queue = [...nodes.keys()].filter((k) => !degree.get(k));
  const steps = new Map<string, Step>();
  while (queue.length) {
    const k = queue.shift()!;
    const n = nodes.get(k)!;
    const c = n.config;
    const ins = dataInputs.get(k)!;
    const declared = portsByNode.get(k)!;
    const at = (message: string, field: string, port_id?: string) =>
      out.push(port_id ? { message, field, node_id: k, port_id } : { message, field, node_id: k });

    for (const port of declared.values()) {
      const connected =
        port.direction === "in"
          ? (incomingByPort.get(portKey(k, port.port_id)) ?? [])
          : (outgoingByPort.get(portKey(k, port.port_id)) ?? []);
      if (connected.length < port.min_edges) {
        at(`端口「${port.label}」至少需要 ${port.min_edges} 条连线`, "edges", port.port_id);
      }
      if (port.max_edges != null && connected.length > port.max_edges) {
        at(`端口「${port.label}」最多允许 ${port.max_edges} 条连线`, "edges", port.port_id);
      }
    }

    let step: Step = {
      context: "candidate",
      hasHoldings: false,
      holdingUnitIds: new Set(),
      hasStrategyHitCount: false,
      hasWatchlist: false,
      ranked: false,
      scored: false,
      rankDataBacked: false,
      defaultEligibility: "eligible",
      portEligibilities: new Map(),
      computedFields: [],
    };
    if (c.kind === "trigger") {
      if (!c.name.trim()) at("须填写入口名称", "name");
      for (const { key, label } of ENTRY_DURATIONS) {
        if (!Number.isSafeInteger(c[key]) || c[key] <= 0) at(`${label}须为正整数秒`, key);
      }
      if (!n.enabled) at("请通过暂停控制停用入口", "enabled");
      const schedule = c.schedule;
      if (schedule.mode === "daily") {
        if (!schedule.times.length) at("至少填写一个每日指定时刻", "schedule");
        else if (schedule.times.some((t) => !BEIJING_CLOCK_PATTERN.test(t))) {
          at("请填写有效的北京时间时刻", "schedule");
        }
      }
      if (schedule.mode === "interval") {
        if (!Number.isSafeInteger(schedule.seconds) || schedule.seconds < 1) at("间隔须为正整数秒", "schedule");
        const windows = [...schedule.windows].sort((a, b) => a.start.localeCompare(b.start));
        if (!windows.length) at("至少填写一个窗口", "schedule");
        windows.forEach((w, i) => {
          if (!w.start || !w.end || w.end <= w.start) at("窗口结束时间须晚于开始时间", "schedule");
          if (i > 0 && w.start < windows[i - 1].end) at("同一入口的窗口不能重叠", "schedule");
        });
      }
      if (schedule.mode === "watchlist_event") {
        if (!schedule.watchlist_id.trim()) at("须选择监听的目标股票池", "schedule");
        step.hasWatchlist = true;
      }
      if (schedule.mode === "order_event") {
        const unitIds = schedule.unit_ids ?? [];
        const nodeIds = schedule.node_ids ?? [];
        if ((schedule.scope ?? "current_workflow") === "units") {
          if (unitIds.length === 0) at("按交易单元监听委托事件时至少选择一个交易单元", "schedule");
          if (nodeIds.length > 0) at("按交易单元跨工作流监听时不能限定来源交易节点", "schedule");
        }
        step.hasHoldings = true;
        for (const uid of unitIds) step.holdingUnitIds.add(uid);
      }
      if (isEventSchedule(schedule)) {
        const outTotal =
          (outgoingByPort.get(portKey(k, "out"))?.length ?? 0) +
          (outgoingByPort.get(portKey(k, "start"))?.length ?? 0);
        if (outTotal < 1) at("事件入口至少需要连接一条事件股票或启动连线", "edges", "out");
      }
      const covered = reachableNodes(g, [k]);
      for (const edge of g.edges) {
        if (edge.kind === "data" && covered.has(edge.target_node_id) && !covered.has(edge.source_node_id)) {
          out.push({
            message: `入口 ${c.name} 缺少来自 ${edge.source_node_id} 的输入`,
            field: "edges",
            entry_id: k,
            node_id: edge.target_node_id,
            edge_id: edge.edge_id,
            port_id: edge.target_port_id,
          });
        }
      }
    } else if (
      c.kind === "source" ||
      c.kind === "watchlist" ||
      c.kind === "positions" ||
      c.kind === "open_orders" ||
      c.kind === "securities"
    ) {
      if (c.kind === "source") {
        if (!c.plugin_id.trim() || !c.strategy_id.trim()) at("须选择来源策略", "source");
        step = { ...step, hasStrategyHitCount: true };
      } else if (c.kind === "watchlist") {
        if (!c.watchlist_id.trim()) at("须选择目标股票池", "watchlist_id");
        step = { ...step, hasWatchlist: true };
      } else if (c.kind === "positions" || c.kind === "open_orders") {
        const ids = c.unit_ids ?? [];
        step = { ...step, context: "position", hasHoldings: true, holdingUnitIds: new Set(ids) };
        if (
          !ids.length ||
          new Set(ids).size !== ids.length ||
          ids.some((u) => !u.trim())
        ) {
          at("须明确选择不同的交易单元", "unit_ids");
        }
      } else {
        if (!c.securities.length) {
          at("须至少指定一只普通 A 股", "securities");
        }
        const seen = new Set<string>();
        for (const sec of c.securities) {
          if (marketForCode(sec.code) !== sec.market) {
            at(`证券 ${sec.market}.${sec.code} 不是受支持的普通 A 股`, "securities");
          }
          const key = `${sec.market}.${sec.code}`;
          if (seen.has(key)) {
            at(`指定股票包含重复证券 ${key}`, "securities");
          }
          seen.add(key);
        }
      }
    } else if (c.kind === "set") {
      if (ins.length) {
        const inSteps = ins.map((i) => steps.get(i.source_node_id)!);
        const inElig = ins.map((inp) => portEligibilityOf(steps.get(inp.source_node_id), inp.source_port_id));
        let defaultEligibility: TradeEligibility = "eligible";
        let hasHoldings = false;
        const holdingUnitIds = new Set<string>();
        let hasStrategyHitCount = false;
        let hasWatchlist = false;
        if (c.operation === "union") {
          hasHoldings = inSteps.some((s) => s.hasHoldings);
          for (const s of inSteps) for (const u of s.holdingUnitIds) holdingUnitIds.add(u);
          hasStrategyHitCount = inSteps.some((s) => s.hasStrategyHitCount);
          hasWatchlist = inSteps.some((s) => s.hasWatchlist);
          defaultEligibility = inElig.every((e) => e === "eligible")
            ? "eligible"
            : inElig.every((e) => e === "restricted")
              ? "restricted"
              : "mixed";
        } else if (c.operation === "intersection") {
          hasHoldings = inSteps.some((s) => s.hasHoldings);
          for (const s of inSteps) for (const u of s.holdingUnitIds) holdingUnitIds.add(u);
          hasStrategyHitCount = inSteps.some((s) => s.hasStrategyHitCount);
          hasWatchlist = inSteps.some((s) => s.hasWatchlist);
          defaultEligibility = inElig.some((e) => e === "restricted")
            ? "restricted"
            : inElig.some((e) => e === "mixed")
              ? "mixed"
              : "eligible";
        } else {
          const minInp = ins.find((inp) => inp.target_port_id === "minuend");
          const minStep = minInp ? steps.get(minInp.source_node_id) : undefined;
          hasHoldings = Boolean(minStep?.hasHoldings);
          if (minStep) for (const u of minStep.holdingUnitIds) holdingUnitIds.add(u);
          hasStrategyHitCount = Boolean(minStep?.hasStrategyHitCount);
          hasWatchlist = Boolean(minStep?.hasWatchlist);
          defaultEligibility = minInp
            ? portEligibilityOf(steps.get(minInp.source_node_id), minInp.source_port_id)
            : "eligible";
        }
        const mergedComputed =
          c.operation === "difference"
            ? (() => {
                const minInp = ins.find((inp) => inp.target_port_id === "minuend");
                return minInp ? [...(steps.get(minInp.source_node_id)?.computedFields ?? [])] : [];
              })()
            : deduplicateComputedMeta(inSteps.flatMap((s) => s.computedFields));
        step = {
          ...step,
          context: hasHoldings ? "position" : "candidate",
          hasHoldings,
          holdingUnitIds,
          hasStrategyHitCount,
          hasWatchlist,
          defaultEligibility,
          computedFields: mergedComputed,
        };
      }
    } else {
      const prevInp = ins[0];
      const prevStep = prevInp ? steps.get(prevInp.source_node_id)! : step;
      const prevElig = prevInp ? portEligibilityOf(prevStep, prevInp.source_port_id) : "eligible";
      const prev: Step = {
        ...prevStep,
        defaultEligibility: prevElig,
        portEligibilities: new Map(),
      };
      step = { ...prev, portEligibilities: new Map() };
      configIssues(n, prev, out, byFormula);
      if (c.kind === "compute") {
        step = {
          ...step,
          computedFields: deduplicateComputedMeta([
            ...prev.computedFields,
            ...computeNodeEmittedFields(n),
          ]),
        };
      } else if (c.kind === "route") {
        if ((c.unit_ids?.length ?? 0) > 0) {
          step.context = "position";
          step.holdingUnitIds = new Set(c.unit_ids);
        }
        if (c.show_other === false && (outgoingByPort.get(portKey(k, ROUTE_OTHER_PORT_ID))?.length ?? 0) > 0) {
          at("已连接的「其他」出口不可隐藏", "show_other", ROUTE_OTHER_PORT_ID);
        }
        if (!c.show_incomputable && (outgoingByPort.get(portKey(k, ROUTE_INCOMPUTABLE_PORT_ID))?.length ?? 0) > 0) {
          at("已连接的「不可计算」出口不可隐藏", "show_incomputable", ROUTE_INCOMPUTABLE_PORT_ID);
        }
        for (const rule of c.rules) {
          const lifts = ruleLiftsMatch(rule, prev.rankDataBacked, byFormula);
          step.portEligibilities.set(rule.port_id, prevElig === "eligible" || lifts ? "eligible" : prevElig);
        }
        const liftsOther = c.rules.some((r) => ruleLiftsOther(r, prev.rankDataBacked, byFormula));
        step.portEligibilities.set(
          ROUTE_OTHER_PORT_ID,
          prevElig === "eligible" || liftsOther ? "eligible" : prevElig,
        );
        step.portEligibilities.set(ROUTE_INCOMPUTABLE_PORT_ID, "restricted");
      } else if (c.kind === "sort") {
        step = {
          ...step,
          ranked: true,
          scored: c.method !== "lexicographic",
          rankDataBacked: c.terms.some((t) => {
            if (t.weight <= 0) return false;
            const val = sortTermValue(t);
            return val ? operandIsReal(val, prev.rankDataBacked, byFormula) : false;
          }),
        };
      } else if (c.kind === "trade" && prevInp && prevElig === "restricted") {
        out.push({
          message: "不可计算出口成员未经有效替代判断，不能直接连接交易节点",
          field: "edges",
          node_id: k,
          edge_id: prevInp.edge_id,
          port_id: prevInp.target_port_id,
        });
      }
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

/** 按 (source_node_id, name) 同源去重，保留异源同名字段供消歧。 */
export function deduplicateComputedMeta(items: readonly ComputedFieldMeta[]): ComputedFieldMeta[] {
  const seen = new Set<string>();
  const out: ComputedFieldMeta[] = [];
  for (const item of items) {
    const key = `${item.source_node_id}\0${item.name}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  return out;
}

/** 计算节点发出的命名字段元数据列表；fieldIndex 非空时仅返回其前序字段。 */
export function computeNodeEmittedFields(
  node: Pick<DraftNode, "node_id" | "name" | "config">,
  fieldIndex?: number | null,
): ComputedFieldMeta[] {
  if (node.config.kind !== "compute") return [];
  const sourceName = (node.name ?? "").trim() || "计算";
  const limit = fieldIndex != null ? Math.max(0, Math.min(fieldIndex, node.config.fields.length)) : node.config.fields.length;
  const out: ComputedFieldMeta[] = [];
  for (let i = 0; i < limit; i += 1) {
    const item = node.config.fields[i]!;
    if (item.kind === "field") {
      const name = item.name.trim();
      if (name) {
        out.push({ source_node_id: node.node_id, source_node_name: sourceName, name, unit: item.unit });
      }
    } else {
      const aliases = item.aliases ?? {};
      const outs = item.use.outputs.length ? item.use.outputs : ["信号"];
      for (const o of outs) {
        const name = (aliases[o] ?? o).trim();
        if (name) {
          out.push({ source_node_id: node.node_id, source_node_name: sourceName, name, unit: "number" });
        }
      }
    }
  }
  return deduplicateComputedMeta(out);
}

const LOCAL_MARKET_FIELDS: readonly Omit<AvailableField, "display_label" | "disambiguate_source">[] = [
  { namespace: "market", field: "bar_close", label: "收盘价(C)", category: "market", unit: "yuan", expression_token: "C", supports_security_override: true, description: "历史 K 线末根收盘价（元）" },
  { namespace: "market", field: "bar_open", label: "开盘价(O)", category: "market", unit: "yuan", expression_token: "O", supports_security_override: true, description: "历史 K 线末根开盘价（元）" },
  { namespace: "market", field: "bar_high", label: "最高价(H)", category: "market", unit: "yuan", expression_token: "H", supports_security_override: true, description: "历史 K 线末根最高价（元）" },
  { namespace: "market", field: "bar_low", label: "最低价(L)", category: "market", unit: "yuan", expression_token: "L", supports_security_override: true, description: "历史 K 线末根最低价（元）" },
  { namespace: "market", field: "bar_volume", label: "成交量(V)", category: "market", unit: "shares", expression_token: "V", supports_security_override: true, description: "历史 K 线末根成交量（股；表达式 V 单位手）" },
  { namespace: "market", field: "bar_amount", label: "成交额(AMOUNT)", category: "market", unit: "yuan", expression_token: "AMOUNT", supports_security_override: true, description: "历史 K 线末根成交额（元）" },
  { namespace: "market", field: "last", label: "最新价", category: "market", unit: "yuan", expression_token: "DYNAINFO(7)", supports_security_override: true, description: "当前最新成交价（元）" },
  { namespace: "market", field: "open", label: "今开价", category: "market", unit: "yuan", expression_token: "DYNAINFO(4)", supports_security_override: true, description: "当日开盘价（元）" },
  { namespace: "market", field: "high", label: "当日最高价", category: "market", unit: "yuan", expression_token: "DYNAINFO(5)", supports_security_override: true, description: "当日最高价（元）" },
  { namespace: "market", field: "low", label: "当日最低价", category: "market", unit: "yuan", expression_token: "DYNAINFO(6)", supports_security_override: true, description: "当日最低价（元）" },
  { namespace: "market", field: "previous_close", label: "昨收价", category: "market", unit: "yuan", expression_token: "DYNAINFO(3)", supports_security_override: true, description: "有效昨日收盘价（元）" },
  { namespace: "market", field: "change_pct", label: "涨跌幅", category: "market", unit: "percent", expression_token: "DYNAINFO(14)", supports_security_override: true, description: "相对昨收涨跌幅（比例口径，0.05 表示 5%）" },
  { namespace: "market", field: "volume_shares", label: "当日成交量", category: "market", unit: "shares", expression_token: "DYNAINFO(8)", supports_security_override: true, description: "当日累计成交股数（股；表达式 DYNAINFO(8) 单位手）" },
  { namespace: "market", field: "amount", label: "当日成交额", category: "market", unit: "yuan", expression_token: "DYNAINFO(10)", supports_security_override: true, description: "当日累计成交额（元）" },
  { namespace: "market", field: "upper_limit", label: "涨停价", category: "market", unit: "yuan", expression_token: "DYNAINFO(54)", supports_security_override: true, description: "当日涨停价（元，指数不适用）" },
  { namespace: "market", field: "lower_limit", label: "跌停价", category: "market", unit: "yuan", expression_token: "DYNAINFO(55)", supports_security_override: true, description: "当日跌停价（元，指数不适用）" },
  { namespace: "market", field: "auction_price", label: "竞价最终价", category: "market", unit: "yuan", expression_token: "竞价最终价", supports_security_override: true, description: "当日 09:25 最终集合竞价价格（元）" },
  { namespace: "market", field: "auction_amount", label: "竞价成交额", category: "market", unit: "yuan", expression_token: "DYNAINFO(15)", supports_security_override: true, description: "当日 09:25 集合竞价成交额（元）" },
  { namespace: "market", field: "main_net_inflow", label: "当日主力净流入", category: "market", unit: "yuan", expression_token: "当日主力净流入", supports_security_override: true, description: "当日主力资金净流入（元）" },
  { namespace: "market", field: "circulating_shares", label: "流通股本", category: "market", unit: "shares", expression_token: "CAPITAL", supports_security_override: true, description: "当前流通股本（股；表达式 CAPITAL 单位手）" },
  { namespace: "market", field: "total_shares", label: "总股本", category: "market", unit: "shares", expression_token: "TOTALCAPITAL", supports_security_override: true, description: "当前总股本（股；表达式 TOTALCAPITAL 单位手）" },
  { namespace: "market", field: "listing_days", label: "上市自然日数", category: "market", unit: "days", expression_token: "FINANCE(42)", supports_security_override: true, description: "按自然日计算的上市天数，上市当日为 0" },
];

const LOCAL_UNIT_FIELDS: readonly Omit<AvailableField, "display_label" | "disambiguate_source">[] = [
  { namespace: "unit", field: "total_assets", label: "单元总资产", category: "unit", unit: "yuan", expression_token: "单元总资产", supports_security_override: false, description: "交易单元现金与当前全部持仓市值之和（元）" },
  { namespace: "unit", field: "available_cash", label: "单元可用资金", category: "unit", unit: "yuan", expression_token: "单元可用资金", supports_security_override: false, description: "交易单元现金扣除在途买单预占后的可用资金（元）" },
  { namespace: "unit", field: "market_value", label: "单元持仓市值", category: "unit", unit: "yuan", expression_token: "单元持仓市值", supports_security_override: false, description: "交易单元当前全部持仓按最新价计算的市值（元）" },
  { namespace: "unit", field: "holding_count", label: "单元持股数", category: "unit", unit: "number", expression_token: "单元持股数", supports_security_override: false, description: "交易单元当前持有不同证券的只数" },
  { namespace: "unit", field: "remaining_holding_quota", label: "单元剩余持股名额", category: "unit", unit: "number", expression_token: "单元剩余持股名额", supports_security_override: false, description: "交易单元最大持股数扣除持仓及在途买单占名额后的剩余名额" },
];

const LOCAL_POSITION_FIELDS: readonly Omit<AvailableField, "display_label" | "disambiguate_source">[] = [
  { namespace: "position", field: "shares", label: "持仓股数", category: "position", unit: "shares", expression_token: "持仓股数", supports_security_override: false, description: "当前持仓总股数（股）" },
  { namespace: "position", field: "sellable_shares", label: "可卖股数", category: "position", unit: "shares", expression_token: "可卖股数", supports_security_override: false, description: "扣除预占后的当前可卖股数（股）" },
  { namespace: "position", field: "cost_price", label: "持仓成本价", category: "position", unit: "yuan", expression_token: "持仓成本价", supports_security_override: false, description: "含费持仓成本价（元/股）" },
  { namespace: "position", field: "position_pct", label: "持仓占比", category: "position", unit: "percent", expression_token: "持仓占比", supports_security_override: false, description: "该证券持仓市值占单元总资产比例（0.2 表示 20%）" },
  { namespace: "position", field: "return_pct", label: "持仓收益率", category: "position", unit: "percent", expression_token: "持仓收益率", supports_security_override: false, description: "持仓收益率比例（0.2 表示 20%）" },
  { namespace: "position", field: "held_days", label: "持有交易日数", category: "position", unit: "days", expression_token: "持有交易日数", supports_security_override: false, description: "按最早剩余批次计算的交易日数" },
  { namespace: "position", field: "day_start_shares", label: "日初持仓股数", category: "position", unit: "shares", expression_token: "日初持仓股数", supports_security_override: false, description: "该单元该证券当日交易开始前的持仓股数，盘中重开保持" },
  { namespace: "position", field: "holding_high", label: "买入以来最高价", category: "position", unit: "yuan", expression_token: "买入以来最高价", supports_security_override: false, description: "持仓期间不复权最高价（元）" },
];

const LOCAL_TRADE_FIELDS: readonly Omit<AvailableField, "display_label" | "disambiguate_source">[] = [
  { namespace: "trade", field: "today_buy_shares", label: "今日买入股数", category: "trade", unit: "shares", expression_token: "今日买入股数", supports_security_override: false, description: "该单元该证券今日已成交买入总股数" },
  { namespace: "trade", field: "today_buy_amount", label: "今日买入金额", category: "trade", unit: "yuan", expression_token: "今日买入金额", supports_security_override: false, description: "该单元该证券今日已成交买入总金额（元）" },
  { namespace: "trade", field: "today_buy_count", label: "今日买入次数", category: "trade", unit: "number", expression_token: "今日买入次数", supports_security_override: false, description: "该单元该证券今日有成交的独立买单张数" },
  { namespace: "trade", field: "today_sell_shares", label: "今日卖出股数", category: "trade", unit: "shares", expression_token: "今日卖出股数", supports_security_override: false, description: "该单元该证券今日已成交卖出总股数" },
  { namespace: "trade", field: "today_sell_amount", label: "今日卖出金额", category: "trade", unit: "yuan", expression_token: "今日卖出金额", supports_security_override: false, description: "该单元该证券今日已成交卖出总金额（元）" },
  { namespace: "trade", field: "today_sell_count", label: "今日卖出次数", category: "trade", unit: "number", expression_token: "今日卖出次数", supports_security_override: false, description: "该单元该证券今日有成交的独立卖单张数" },
  { namespace: "trade", field: "last_fill_price", label: "最近成交价", category: "trade", unit: "yuan", expression_token: "最近成交价", supports_security_override: false, description: "该单元该证券最近一笔成交均价（元/股）" },
  { namespace: "trade", field: "last_fill_elapsed_seconds", label: "距最近成交秒数", category: "trade", unit: "seconds", expression_token: "距最近成交秒数", supports_security_override: false, description: "当前时刻距最近一笔成交经过的秒数" },
  { namespace: "trade", field: "last_buy_price", label: "最近买入价", category: "trade", unit: "yuan", expression_token: "最近买入价", supports_security_override: false, description: "该单元该证券最近一笔买入成交均价（元/股）" },
  { namespace: "trade", field: "last_buy_elapsed_seconds", label: "距最近买入秒数", category: "trade", unit: "seconds", expression_token: "距最近买入秒数", supports_security_override: false, description: "当前时刻距最近一笔买入成交经过的秒数" },
  { namespace: "trade", field: "last_sell_price", label: "最近卖出价", category: "trade", unit: "yuan", expression_token: "最近卖出价", supports_security_override: false, description: "该单元该证券最近一笔卖出成交均价（元/股）" },
  { namespace: "trade", field: "last_sell_elapsed_seconds", label: "距最近卖出秒数", category: "trade", unit: "seconds", expression_token: "距最近卖出秒数", supports_security_override: false, description: "当前时刻距最近一笔卖出成交经过的秒数" },
];

const LOCAL_OPEN_ORDER_SUMMARY_FIELDS: readonly Omit<AvailableField, "display_label" | "disambiguate_source">[] = [
  { namespace: "open_order", field: "inflight_buy_shares", label: "在途买入股数", category: "open_order", unit: "shares", expression_token: "在途买入股数", supports_security_override: false, description: "当前未终结买单的未成交余量（股）" },
  { namespace: "open_order", field: "inflight_sell_shares", label: "在途卖出股数", category: "open_order", unit: "shares", expression_token: "在途卖出股数", supports_security_override: false, description: "当前未终结卖单的未成交余量（股）" },
];

const LOCAL_OPEN_ORDER_DETAIL_FIELDS: readonly Omit<AvailableField, "display_label" | "disambiguate_source">[] = [
  { namespace: "open_order", field: "order_price", label: "委托限价", category: "open_order", unit: "yuan", expression_token: "委托限价", supports_security_override: false, description: "当前未终结委托限价（元/股）" },
  { namespace: "open_order", field: "order_shares", label: "委托申报股数", category: "open_order", unit: "shares", expression_token: "委托申报股数", supports_security_override: false, description: "当前未终结委托申报股数" },
  { namespace: "open_order", field: "filled_shares", label: "委托已成交股数", category: "open_order", unit: "shares", expression_token: "委托已成交股数", supports_security_override: false, description: "当前未终结委托已成交股数" },
  { namespace: "open_order", field: "wait_seconds", label: "委托等待秒数", category: "open_order", unit: "seconds", expression_token: "委托等待秒数", supports_security_override: false, description: "当前未终结委托自提交以来的等待秒数" },
];

const LOCAL_WATCHLIST_FIELDS: readonly Omit<AvailableField, "display_label" | "disambiguate_source">[] = [
  { namespace: "watchlist", field: "entry_price", label: "入池价格", category: "watchlist", unit: "yuan", expression_token: "入池价格", supports_security_override: false, description: "入池时固定的最新成交价（元）" },
  { namespace: "watchlist", field: "entry_rank", label: "入池名次", category: "watchlist", unit: "number", expression_token: "入池名次", supports_security_override: false, description: "入池时记录的上游排序名次" },
  { namespace: "watchlist", field: "entry_score", label: "入池评分", category: "watchlist", unit: "number", expression_token: "入池评分", supports_security_override: false, description: "入池时记录的上游排序得分" },
  { namespace: "watchlist", field: "days_in_watchlist", label: "入池天数", category: "watchlist", unit: "days", expression_token: "入池天数", supports_security_override: false, description: "按北京时间自然日计算的入池天数" },
  { namespace: "watchlist", field: "elapsed_seconds_in_watchlist", label: "入池经过秒数", category: "watchlist", unit: "seconds", expression_token: "入池经过秒数", supports_security_override: false, description: "自入池时刻至今经过的秒数" },
];

export const FIELD_LABEL_BY_KEY: Record<string, string> = Object.fromEntries([
  ...LOCAL_MARKET_FIELDS.map((f) => [`${f.namespace}:${f.field}`, f.label]),
  ...LOCAL_WATCHLIST_FIELDS.map((f) => [`${f.namespace}:${f.field}`, f.label]),
  ...LOCAL_UNIT_FIELDS.map((f) => [`${f.namespace}:${f.field}`, f.label]),
  ...LOCAL_POSITION_FIELDS.map((f) => [`${f.namespace}:${f.field}`, f.label]),
  ...LOCAL_TRADE_FIELDS.map((f) => [`${f.namespace}:${f.field}`, f.label]),
  ...LOCAL_OPEN_ORDER_SUMMARY_FIELDS.map((f) => [`${f.namespace}:${f.field}`, f.label]),
  ...LOCAL_OPEN_ORDER_DETAIL_FIELDS.map((f) => [`${f.namespace}:${f.field}`, f.label]),
  ["source:strategy_hit_count", "来源策略命中数"],
  ["sort:rank", "排序名次"],
  ["sort:score", "排序得分"],
]);

const LOCAL_EVENT_FIELDS: Omit<AvailableField, "display_label" | "disambiguate_source">[] = [
  { namespace: "event", field: "fill_price", label: "本笔成交价", category: "event", unit: "yuan", expression_token: "本笔成交价", supports_security_override: false, description: "本笔成交价格（元/股）" },
  { namespace: "event", field: "fill_shares", label: "本笔成交股数", category: "event", unit: "shares", expression_token: "本笔成交股数", supports_security_override: false, description: "本笔成交股数（股）" },
  { namespace: "event", field: "cumulative_filled_shares", label: "累计成交股数", category: "event", unit: "shares", expression_token: "累计成交股数", supports_security_override: false, description: "原单累计成交股数（股）" },
  { namespace: "event", field: "cumulative_filled_amount", label: "累计成交金额", category: "event", unit: "yuan", expression_token: "累计成交金额", supports_security_override: false, description: "原单累计成交金额（元）" },
];

/**
 * 本地草稿可用字段收集器（与后端 scheduler/fields.py 口径一致），供编辑器即时展示或离线单元测试使用。
 * 同源计算字段自动去重，仅在异源同名冲突时附加来源节点标签。
 */
export function collectAvailableFieldsLocal(
  g: Pick<Graph, "nodes" | "edges">,
  nodeId: string,
  fieldIndex?: number | null,
  query = "",
): AvailableField[] {
  const nodes = new Map(g.nodes.map((n) => [n.node_id, n]));
  const incoming = new Map<string, Edge[]>();
  for (const e of g.edges) {
    if (e.kind !== "data") continue;
    const list = incoming.get(e.target_node_id) ?? [];
    list.push(e);
    incoming.set(e.target_node_id, list);
  }
  type LocalState = {
    hasHoldings: boolean;
    hasOpenOrders: boolean;
    hasStrategyHitCount: boolean;
    hasWatchlist: boolean;
    hasOrderEvent: boolean;
    ranked: boolean;
    scored: boolean;
    computed: ComputedFieldMeta[];
  };
  const empty: LocalState = {
    hasHoldings: false,
    hasOpenOrders: false,
    hasStrategyHitCount: false,
    hasWatchlist: false,
    hasOrderEvent: false,
    ranked: false,
    scored: false,
    computed: [],
  };
  const memo = new Map<string, LocalState>();
  const visiting = new Set<string>();

  const outOf = (id: string): LocalState => {
    if (memo.has(id)) return memo.get(id)!;
    if (visiting.has(id)) return empty;
    const node = nodes.get(id);
    if (!node) return empty;
    visiting.add(id);
    const ins = incoming.get(id) ?? [];
    let state: LocalState;
    if (node.config.kind === "trigger") {
      if (node.config.schedule.mode === "watchlist_event") {
        state = { ...empty, hasWatchlist: true };
      } else if (node.config.schedule.mode === "order_event") {
        state = { ...empty, hasHoldings: true, hasOrderEvent: true };
      } else {
        state = empty;
      }
    } else if (node.config.kind === "source") {
      state = { ...empty, hasStrategyHitCount: true };
    } else if (node.config.kind === "watchlist") {
      state = { ...empty, hasWatchlist: true };
    } else if (node.config.kind === "positions") {
      state = { ...empty, hasHoldings: true };
    } else if (node.config.kind === "open_orders") {
      state = { ...empty, hasHoldings: true, hasOpenOrders: true };
    } else if (node.config.kind === "securities") {
      state = empty;
    } else if (node.config.kind === "set") {
      if (node.config.operation === "difference") {
        const min = ins.find((e) => e.target_port_id === "minuend");
        const base = min ? outOf(min.source_node_id) : empty;
        state = { ...base, ranked: false, scored: false };
      } else {
        const states = ins.map((e) => outOf(e.source_node_id));
        state = {
          hasHoldings: states.some((s) => s.hasHoldings),
          hasOpenOrders: states.some((s) => s.hasOpenOrders),
          hasStrategyHitCount: states.some((s) => s.hasStrategyHitCount),
          hasWatchlist: states.some((s) => s.hasWatchlist),
          hasOrderEvent: states.some((s) => s.hasOrderEvent),
          ranked: false,
          scored: false,
          computed: deduplicateComputedMeta(states.flatMap((s) => s.computed)),
        };
      }
    } else {
      const parent = ins[0] ? outOf(ins[0].source_node_id) : empty;
      if (node.config.kind === "compute") {
        state = {
          ...parent,
          computed: deduplicateComputedMeta([...parent.computed, ...computeNodeEmittedFields(node)]),
        };
      } else if (node.config.kind === "route") {
        state = { ...parent, hasHoldings: parent.hasHoldings || (node.config.unit_ids?.length ?? 0) > 0 };
      } else if (node.config.kind === "sort") {
        state = { ...parent, ranked: true, scored: node.config.method !== "lexicographic" };
      } else {
        state = parent;
      }
    }
    visiting.delete(id);
    memo.set(id, state);
    return state;
  };

  const targetNode = nodes.get(nodeId);
  const ins = incoming.get(nodeId) ?? [];
  const inStates = ins.map((e) => outOf(e.source_node_id));
  let hasHoldings = inStates.some((s) => s.hasHoldings);
  const hasOpenOrders = inStates.some((s) => s.hasOpenOrders);
  if (targetNode?.config.kind === "route" && (targetNode.config.unit_ids?.length ?? 0) > 0) {
    hasHoldings = true;
  } else if (
    (targetNode?.config.kind === "trade" || targetNode?.config.kind === "cancel") &&
    (targetNode.config.unit_scope ?? (targetNode.config.kind === "trade" ? "fixed" : "inherit")) === "fixed" &&
    (targetNode.config.unit_ids?.length ?? 0) > 0
  ) {
    hasHoldings = true;
  }
  const hasStrategyHitCount = inStates.some((s) => s.hasStrategyHitCount);
  const hasWatchlist = inStates.some((s) => s.hasWatchlist);
  const hasOrderEvent = inStates.some((s) => s.hasOrderEvent);
  const ranked = inStates.some((s) => s.ranked);
  const scored = inStates.some((s) => s.scored);
  let computed = deduplicateComputedMeta(inStates.flatMap((s) => s.computed));
  if (targetNode && targetNode.config.kind === "compute" && fieldIndex != null) {
    computed = deduplicateComputedMeta([
      ...computed,
      ...computeNodeEmittedFields(targetNode, fieldIndex),
    ]);
  }

  const fields: AvailableField[] = [];
  const nameCounts = new Map<string, number>();
  for (const item of computed) {
    nameCounts.set(item.name, (nameCounts.get(item.name) ?? 0) + 1);
  }
  for (const item of computed) {
    const collide = (nameCounts.get(item.name) ?? 0) > 1;
    fields.push({
      namespace: "computed",
      field: item.name,
      label: item.name,
      display_label: collide ? `${item.name}（${item.source_node_name}）` : item.name,
      category: "computed",
      unit: item.unit,
      expression_token: item.name,
      source_node_id: item.source_node_id,
      source_label: collide ? item.source_node_name : null,
      disambiguate_source: collide,
      supports_security_override: false,
      description: collide ? `来自「${item.source_node_name}」的命名计算字段` : "命名计算字段",
    });
  }
  for (const m of LOCAL_MARKET_FIELDS) {
    fields.push({ ...m, display_label: m.label, disambiguate_source: false });
  }
  if (hasStrategyHitCount) {
    fields.push({
      namespace: "source",
      field: "strategy_hit_count",
      label: "来源策略命中数",
      display_label: "来源策略命中数",
      category: "source",
      unit: "number",
      expression_token: "来源策略命中数",
      disambiguate_source: false,
      supports_security_override: false,
      description: "当前成员命中的选股来源策略个数",
    });
  }
  if (hasWatchlist) {
    for (const w of LOCAL_WATCHLIST_FIELDS) {
      fields.push({ ...w, display_label: w.label, disambiguate_source: false });
    }
  }
  if (hasHoldings) {
    for (const u of LOCAL_UNIT_FIELDS) {
      fields.push({ ...u, display_label: u.label, disambiguate_source: false });
    }
    for (const p of LOCAL_POSITION_FIELDS) {
      fields.push({ ...p, display_label: p.label, disambiguate_source: false });
    }
    for (const t of LOCAL_TRADE_FIELDS) {
      fields.push({ ...t, display_label: t.label, disambiguate_source: false });
    }
    for (const o of LOCAL_OPEN_ORDER_SUMMARY_FIELDS) {
      fields.push({ ...o, display_label: o.label, disambiguate_source: false });
    }
  }
  if (hasOpenOrders) {
    for (const o of LOCAL_OPEN_ORDER_DETAIL_FIELDS) {
      fields.push({ ...o, display_label: o.label, disambiguate_source: false });
    }
  }
  if (ranked) {
    fields.push({
      namespace: "sort",
      field: "rank",
      label: "排序名次",
      display_label: "排序名次",
      category: "sort",
      unit: "number",
      expression_token: "排序名次",
      disambiguate_source: false,
      supports_security_override: false,
      description: "上游排序节点的名次（1 为首位）",
    });
  }
  if (scored) {
    fields.push({
      namespace: "sort",
      field: "score",
      label: "排序得分",
      display_label: "排序得分",
      category: "sort",
      unit: "number",
      expression_token: "排序得分",
      disambiguate_source: false,
      supports_security_override: false,
      description: "上游排序节点的综合得分",
    });
  }
  if (hasOrderEvent) {
    for (const ev of LOCAL_EVENT_FIELDS) {
      fields.push({ ...ev, display_label: ev.label, disambiguate_source: false });
    }
  }

  const q = query.trim().toLowerCase();
  if (!q) return fields;
  return fields.filter((f) =>
    [f.label, f.display_label, f.field, f.expression_token, f.source_label ?? "", f.description]
      .join(" ")
      .toLowerCase()
      .includes(q),
  );
}
