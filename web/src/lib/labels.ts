/**
 * 枚举到界面文案与状态色的映射。状态色：live 进行中、warn 需关注、fail 失败、ok 完成、mute 中性。
 */
import type { Problem } from "@/api/client";
import type {
  BatchTrialStatus,
  CancelActionOutcome,
  ComparisonOperator,
  InputAdjustment,
  InputPeriod,
  NodeResult,
  Order,
  OrderEventKind,
  OrderScope,
  Plan,
  Pricing,
  PricingSourceKind,
  ReferenceIndexItem,
  ResultStatus,
  RiskConstraintValidity,
  RouteStopReason,
  Run,
  ServiceStatus,
  TradeAction,
  TradingEnvironment,
  TradingMode,
  UnitRiskEventChangeKind,
  UnitRiskOutcome,
  ValueUnit,
  WatchlistLifetime,
  WatchlistWriteOperation,
} from "@/api/resources";
import { getSecurityRules } from "@/lib/field-catalog";
import type { NodeKind, TradeRule } from "@/lib/graph";

export type Tone = "live" | "warn" | "fail" | "ok" | "mute";

export const SIDE: Record<Plan["side"], string> = { buy: "买入", sell: "卖出" };
export const TRADE_ACTION_LABEL: Record<TradeAction, string> = {
  buy: "买入",
  sell: "卖出",
  rebalance: "调仓",
};
export const TRADING_MODE_LABEL: Record<TradingMode, string> = {
  allow_all: "允许买卖",
  reduce_only: "只减不增",
  paused: "暂停委托",
};
export const TRADING_MODE_TONE: Record<TradingMode, Tone> = {
  allow_all: "ok",
  reduce_only: "warn",
  paused: "fail",
};
export const RISK_VALIDITY_LABEL: Record<RiskConstraintValidity, string> = {
  trading_day: "仅当日",
  permanent: "持续有效",
};
export const UNIT_RISK_OUTCOME_LABEL: Record<UnitRiskOutcome, [string, Tone]> = {
  applied: ["已生效", "ok"],
  preview: ["仅预览", "mute"],
  locked: ["人工锁定未覆盖", "live"],
  skipped: ["已跳过", "mute"],
  error: ["求值失败保留原约束", "fail"],
};
export const FLOW_MODE_LABEL: Record<"stocks" | "control", string> = {
  stocks: "股票集合",
  control: "控制流",
};
export const ENVIRONMENT_LABEL: Record<TradingEnvironment, string> = { live: "实盘", simulated: "模拟" };
export const ENVIRONMENT_TRADE_LABEL: Record<TradingEnvironment, string> = {
  live: "实盘交易",
  simulated: "模拟交易",
};

export const SERVICE: Record<ServiceStatus["service"], string> = {
  sources: "选股来源",
  market: "行情",
  terminal: "终端",
  calendar: "日历",
  scheduler: "调度",
  reconciliation: "核对",
};

export const SERVICE_STATE: Record<ServiceStatus["state"], [string, Tone]> = {
  available: ["可用", "ok"],
  limited: ["受限", "warn"],
  failed: ["失败", "fail"],
  unknown: ["未知", "mute"],
  idle: ["空闲", "mute"],
  open: ["交易日", "ok"],
  closed: ["非交易日", "mute"],
};

export const RUN_STATUS: Record<Run["status"], [string, Tone]> = {
  running: ["运行中", "live"],
  succeeded: ["成功", "ok"],
  partial: ["部分完成", "warn"],
  failed: ["失败", "fail"],
  timed_out: ["超时", "fail"],
  interrupted: ["中断", "warn"],
};

export const RESULT_STATUS: Record<NodeResult["status"], [string, Tone]> = {
  waiting: ["等待输入", "mute"],
  running: ["计算中", "live"],
  succeeded: ["成功", "ok"],
  partial: ["完成（有跳过）", "warn"],
  skipped: ["未触发", "mute"],
  disabled: ["已停用", "mute"],
  read_failed: ["读取失败", "fail"],
  not_computable: ["不可计算", "warn"],
  blocked: ["受阻", "warn"],
  timed_out: ["超时", "fail"],
  expired: ["已过期", "mute"],
  interrupted: ["中断", "warn"],
  failed: ["失败", "fail"],
};

export const SEND_STATE: Record<Order["send_state"], string> = {
  not_sent: "未发送",
  possibly_sent: "可能已发送",
  terminal_received: "已收到终端回报",
};

export const ACCEPTANCE: Record<Order["acceptance"], string> = {
  unknown: "未知",
  accepted: "已受理",
  rejected: "已拒绝",
};

export const TERMINATION: Record<Order["termination"], string> = {
  unknown: "未知",
  open: "未终结",
  filled: "已全部成交",
  remainder_cancelled: "已撤余量",
  rejected: "已拒绝",
  not_sent: "确认未发送",
};

export function orderTerminationLabel(termination: Order["termination"], filledShares = 0): string {
  if (termination === "remainder_cancelled" && filledShares <= 0) return "已全部撤销";
  return TERMINATION[termination];
}

export const INPUT_PERIOD_OPTIONS: readonly { value: InputPeriod; label: string }[] = [
  { value: "day", label: "日线" },
  { value: "60m", label: "60 分钟" },
  { value: "30m", label: "30 分钟" },
  { value: "15m", label: "15 分钟" },
  { value: "5m", label: "5 分钟" },
  { value: "1m", label: "1 分钟" },
];

export const INPUT_PERIOD_LABEL: Record<InputPeriod, string> = {
  day: "日线",
  "60m": "60 分钟",
  "30m": "30 分钟",
  "15m": "15 分钟",
  "5m": "5 分钟",
  "1m": "1 分钟",
};

export const INPUT_ADJUSTMENT_OPTIONS: readonly { value: InputAdjustment; label: string }[] = [
  { value: "none", label: "不复权" },
  { value: "forward", label: "前复权" },
  { value: "backward", label: "后复权" },
];

export const INPUT_ADJUSTMENT_LABEL: Record<InputAdjustment, string> = {
  none: "不复权",
  forward: "前复权",
  backward: "后复权",
};

export const COMPARISON_OP_SIGN: Record<ComparisonOperator, string> = {
  eq: "=",
  ne: "≠",
  gt: ">",
  ge: "≥",
  lt: "<",
  le: "≤",
  between: "介于",
};

export const COMPARISON_OP_OPTIONS: readonly [ComparisonOperator, string][] = [
  ["gt", "大于 >"],
  ["ge", "大于等于 ≥"],
  ["lt", "小于 <"],
  ["le", "小于等于 ≤"],
  ["eq", "等于 ="],
  ["ne", "不等于 ≠"],
  ["between", "介于区间"],
];

export const ORDER_EVENT_KIND_LABEL: Record<OrderEventKind, string> = {
  each_fill: "每笔成交",
  first_fill: "首次成交",
  all_filled: "全部成交",
  cancelled_remainder: "已撤余量",
  rejected_or_unsent: "拒单或确认未发送",
  any_terminal: "任意终结",
};

export const ORDER_EVENT_KIND_SHORT: Record<OrderEventKind, string> = {
  each_fill: "每笔成交",
  first_fill: "首次成交",
  all_filled: "全部成交",
  cancelled_remainder: "已撤余量",
  rejected_or_unsent: "拒单/未发",
  any_terminal: "任意终结",
};

export const UNIT_RISK_EVENT_CHANGE_LABEL: Record<UnitRiskEventChangeKind, string> = {
  mode_tightened: "模式变严",
  cap_lowered: "总仓位上限下调",
  any_tightening: "任一收紧",
};

export const UNIT_RISK_EVENT_CHANGE_SHORT: Record<UnitRiskEventChangeKind, string> = {
  mode_tightened: "模式变严",
  cap_lowered: "上限下调",
  any_tightening: "任一收紧",
};

export const PRICING_SOURCE_KIND: Record<PricingSourceKind, string> = {
  realtime: "实时盘口/行情",
  frozen: "已固定依据",
};

export const PRICING_MODE_LABEL: Record<Pricing["mode"], string> = {
  counterparty: "对手盘口",
  same_side: "同侧盘口",
  bid: "买价",
  ask: "卖价",
  last: "最新价",
  fixed: "固定价",
  previous_close: "有效昨收",
  open: "当日开盘",
  upper_limit: "涨停价",
  lower_limit: "跌停价",
  field: "引用字段",
  formula: "公式定价",
};

const PRICING_MODE = PRICING_MODE_LABEL;

export function pricingOffsetLabel(p: {
  offset_mode?: Pricing["offset_mode"];
  offset_value?: string | number | null;
}): string | null {
  const mode = p.offset_mode ?? "none";
  if (mode === "none") return null;
  const raw = String(p.offset_value ?? "0").trim();
  const num = Number(raw);
  if (!raw || !Number.isFinite(num) || num === 0) return null;
  if (mode === "amount") {
    return `${num > 0 ? "+" : ""}${raw} 元`;
  }
  const pct = Number((num * 100).toPrecision(10));
  return `${pct > 0 ? "+" : ""}${pct}%`;
}

/** 定价规则的一句话描述，例如“对手 1 档 · 偏移 +2%”。未启用偏移时不显示。 */
export function pricingText(p: Pricing): string {
  let base = PRICING_MODE[p.mode];
  if (p.mode === "counterparty") base = `对手 ${p.rank ?? 1} 档`;
  else if (p.mode === "same_side") base = `同侧 ${p.rank ?? 1} 档`;
  else if ((p.mode === "bid" || p.mode === "ask") && p.rank) base = `${base.slice(0, 1)} ${p.rank} 价`;
  else if (p.mode === "fixed" && p.price) base = `固定价 ${p.price}`;
  else if (p.mode === "field") {
    base = p.value?.kind === "field" ? `字段 ${p.value.field}` : "引用字段";
  } else if (p.mode === "formula") {
    if (p.value?.kind === "formula") {
      base = `公式 ${p.value.output ?? p.value.use.formula_id}`;
    } else if (p.value?.kind === "expression") {
      base = `表达式 ${p.value.text || "未填"}`;
    } else {
      base = "公式定价";
    }
  }
  const offset = pricingOffsetLabel(p);
  return offset ? `${base} · 偏移 ${offset}` : base;
}

/** 各节点类型 total 计数的名词，用于结果面板替代裸数字。 */
const RESULT_NOUN: Record<NodeKind, string> = {
  trigger: "入口",
  source: "候选",
  watchlist: "入池成员",
  positions: "持仓",
  open_orders: "在途委托",
  securities: "指定股票",
  compute: "计算结果",
  route: "已分流",
  set: "结果",
  sort: "已排序",
  take: "保留",
  watchlist_write: "写入股票池",
  trade: "交易意图",
  cancel: "撤单",
  unit_risk: "控仓目标",
};

export const ORDER_SCOPE_LABEL: Record<OrderScope, string> = {
  current_workflow: "仅本工作流",
  unit_managed: "单元内受管委托",
};

export const CANCEL_OUTCOME_LABEL: Record<CancelActionOutcome, [string, Tone]> = {
  preview: ["仅预览", "mute"],
  requested: ["已申请撤单", "live"],
  confirmed: ["已确认撤单", "ok"],
  already_requested: ["撤单待确认", "warn"],
  rejected: ["撤单被拒", "fail"],
  unknown: ["结果未知", "warn"],
};

export const WATCHLIST_LIFETIME_LABEL: Record<WatchlistLifetime, string> = {
  permanent: "长期有效",
  trading_day: "当日有效",
};

export const WATCHLIST_OPERATION_LABEL: Record<WatchlistWriteOperation, string> = {
  add: "添加",
  replace: "覆盖",
  remove: "移除",
};

export const VALUE_UNIT_LABEL: Record<ValueUnit, string> = {
  number: "数值",
  percent: "百分比（%）",
  yuan: "金额（元）",
  shares: "股数（股）",
  days: "天数（日）",
  seconds: "秒数（秒）",
};

export const VALUE_UNIT_SUFFIX: Record<ValueUnit, string> = {
  number: "",
  percent: "%",
  yuan: "元",
  shares: "股",
  days: "日",
  seconds: "秒",
};

/** 将底层数值（百分比按比例存储，0.2 表示 20%）转为界面输入框展示数值。 */
export function toUnitDisplayValue(value: number, unit: ValueUnit = "number"): number {
  if (!Number.isFinite(value)) return value;
  if (unit === "percent") return Number((value * 100).toPrecision(12));
  return value;
}

/** 将界面输入框展示数值（百分比按百分数输入，20 表示 0.2）转为底层存储数值。 */
export function fromUnitDisplayValue(display: number, unit: ValueUnit = "number"): number {
  if (!Number.isFinite(display)) return display;
  if (unit === "percent") return Number((display / 100).toPrecision(12));
  return display;
}

/** 按单位口径格式化数值，百分比以 % 展示（0.2 -> 20%）。 */
export function formatValueWithUnit(value: number, unit: ValueUnit = "number"): string {
  if (!Number.isFinite(value)) return "—";
  if (unit === "percent") {
    const pct = Number((value * 100).toFixed(2));
    return `${pct}%`;
  }
  const rounded = Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
  const suffix = VALUE_UNIT_SUFFIX[unit];
  return suffix ? `${rounded} ${suffix}` : rounded;
}

export const TRIAL_STATUS_LABEL: Record<BatchTrialStatus, [string, Tone]> = {
  ok: ["数值有效", "ok"],
  matched: ["满足", "ok"],
  not_matched: ["明确不满足", "mute"],
  not_computable: ["不可计算", "warn"],
};

export const PROBLEM_CODE_LABEL: Record<Problem["code"], string> = {
  invalid: "配置或输入无效",
  not_found: "资源不存在",
  revision_conflict: "修订版本冲突",
  reference_conflict: "存在引用冲突",
  busy: "入口运行中",
  paused: "已暂停",
  unauthorized: "未开启交易许可",
  expired: "依据或计划已过期",
  timeout: "执行超时",
  read_failed: "行情或数据读取失败",
  unsupported: "当前口径不支持",
  missing_input: "输入缺失",
  history_short: "历史不足",
  warmup_short: "预热不足",
  division_by_zero: "除数为零",
  overflow: "数值溢出",
  insufficient_assets: "可用资金或持仓不足",
  insufficient_evidence: "账户或成交证据不足",
  commit_unknown: "提交结果未知",
  format_mismatch: "数据格式不兼容",
  blocked: "当前状态受阻",
};

export function getReferenceIndices(): readonly ReferenceIndexItem[] {
  return getSecurityRules().reference_indices;
}

/**
 * 节点结果数量的一句话摘要，如「已分流 12 跳过1」；按节点类型换用对应名词，
 * 跳过数非零才附加。仅 succeeded/partial 调用，未知总数由调用方另行处理。
 */
const TRADE_INTENT_NOUN: Record<TradeAction, string> = {
  buy: "买入意图",
  sell: "卖出意图",
  rebalance: "调仓意图",
};

export function resultCountText(
  kind: NodeKind,
  r: { total: number; skipped_total: number },
  skippedLabel = "跳过",
  action?: TradeAction,
): string {
  const noun = kind === "trade" && action ? TRADE_INTENT_NOUN[action] : RESULT_NOUN[kind];
  const skipped = r.skipped_total ? ` ${skippedLabel}${r.skipped_total}` : "";
  return `${noun} ${r.total}${skipped}`;
}

export const ROUTE_STOP_REASON: Record<RouteStopReason, string> = {
  matched_rule: "命中规则后停止后续匹配",
  fallback_other: "全部规则明确不满足，落入兜底「其他」",
  incomputable: "当前规则不可计算，立即停止后续匹配",
};

const NODE_FAILURE_STATUSES: ReadonlySet<ResultStatus> = new Set([
  "failed",
  "read_failed",
  "timed_out",
  "expired",
  "interrupted",
  "not_computable",
  "blocked",
]);

/** 判断节点结果是否属于节点失败/阻断类状态（区别于成功空集）。 */
export function isNodeFailureStatus(status: ResultStatus): boolean {
  return NODE_FAILURE_STATUSES.has(status);
}

/**
 * 计算出口成员占节点有效输入数的整数百分比；空输入或节点未完成时返回 undefined，
 * 避免出现 NaN% 或 Infinity%。
 */
export function calcPortRatioPercent(
  total: number,
  inputTotal: number | undefined,
  known: boolean,
): number | undefined {
  if (!known || inputTotal == null || inputTotal <= 0 || !Number.isFinite(inputTotal) || !Number.isFinite(total)) {
    return undefined;
  }
  return Math.round((total / inputTotal) * 100);
}

/** 格式化出口占比文本；空输入或未完成返回「—」。 */
export function formatPortRatio(ratioPercent: number | undefined): string {
  if (ratioPercent == null || !Number.isFinite(ratioPercent)) return "—";
  return `${ratioPercent}%`;
}

/**
 * 管线步骤胶囊的计数口径：单标签独立展示时同时交代环节与计数含义，
 * 避免仅显示节点名加裸数字（如「买入 2」「条件分流 8」）引起误读。
 */
const PIPELINE_STEP_NOUN: Record<NodeKind, string> = {
  trigger: "入口",
  source: "候选",
  watchlist: "入池成员",
  positions: "持仓",
  open_orders: "在途委托",
  securities: "指定股票",
  compute: "计算结果",
  route: "条件分流",
  set: "集合结果",
  sort: "已排序",
  take: "保留",
  watchlist_write: "写入股票池",
  trade: "交易意图",
  cancel: "撤单",
  unit_risk: "单元控仓",
};

/**
 * 管线步骤胶囊文案：已知总数时使用计数口径（如「筛选通过」「买入意图」），
 * 尚未得出总数时回退为节点类型名。
 */
export function pipelineStepLabel(
  kind: NodeKind | undefined,
  known: boolean,
  fallback: string,
  action?: TradeAction,
): string {
  if (!known || !kind) return fallback;
  return kind === "trade" && action ? TRADE_INTENT_NOUN[action] : PIPELINE_STEP_NOUN[kind];
}

/** 展示顺序按交易日排列；连续竞价始终允许，其他时段对应现有规则开关。 */
export const TRADING_SESSIONS = [
  { id: "opening_auction", label: "开盘集合竞价", window: "09:15–09:25", note: "09:20 后不可撤单" },
  { id: "pre_submit", label: "开盘前申报", window: "09:25–09:30", note: "暂存至 09:30 撮合，不可撤单" },
  { id: "continuous", label: "连续竞价", window: "09:30–11:30、13:00–14:57", note: "始终允许，盘中撮合，可撤单" },
  { id: "closing_auction", label: "收盘集合竞价", window: "14:57–15:00", note: "不可撤单" },
] as const;

/** 以现有时段开关生成展示摘要，不改变提交许可或持久化格式。 */
export function sessionsText(rule: Pick<TradeRule, "opening_auction" | "pre_submit" | "closing_auction">): string {
  return TRADING_SESSIONS.filter((item) => item.id === "continuous" || rule[item.id])
    .map((item) => item.label).join("、");
}

/** 交易时段（北京时间当日秒数）。只用于提示与刷新频率，下单约束以后端为准。 */
export function session(seconds: number, tradeDay: boolean | undefined): [string, Tone] {
  if (tradeDay === false) return ["非交易日", "mute"];
  const t = (h: number, m: number) => h * 3600 + m * 60;
  if (seconds >= t(9, 15) && seconds < t(9, 25)) return ["开盘集合竞价", "live"];
  if (seconds >= t(9, 25) && seconds < t(9, 30)) return ["开盘前申报", "live"];
  if ((seconds >= t(9, 30) && seconds < t(11, 30)) || (seconds >= t(13, 0) && seconds < t(14, 57)))
    return ["连续竞价", "ok"];
  if (seconds >= t(11, 30) && seconds < t(13, 0)) return ["午间休市", "mute"];
  if (seconds >= t(14, 57) && seconds < t(15, 0)) return ["收盘集合竞价", "live"];
  if (seconds >= t(15, 0)) return ["已收盘", "mute"];
  return ["盘前", "mute"];
}
