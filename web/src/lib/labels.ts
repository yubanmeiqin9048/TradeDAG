/**
 * 枚举到界面文案与状态色的映射。状态色：live 进行中、warn 需关注、fail 失败、ok 完成、mute 中性。
 */
import type {
  NodeResult,
  Order,
  Plan,
  Pricing,
  ResultStatus,
  RouteStopReason,
  Run,
  ServiceStatus,
  TradeAction,
  TradingEnvironment,
} from "@/api/resources";
import type { NodeKind, TradeRule } from "@/lib/graph";

export type Tone = "live" | "warn" | "fail" | "ok" | "mute";

export const SIDE: Record<Plan["side"], string> = { buy: "买入", sell: "卖出" };
export const TRADE_ACTION_LABEL: Record<TradeAction, string> = {
  buy: "买入",
  sell: "卖出",
  rebalance: "调仓",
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

export const PRICING_SOURCE_KIND: Record<"realtime" | "frozen", string> = {
  realtime: "实时盘口/行情",
  frozen: "已固定依据",
};

const PRICING_MODE: Record<Pricing["mode"], string> = {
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
};

export const ORDER_SCOPE_LABEL: Record<"current_workflow" | "unit_managed", string> = {
  current_workflow: "仅本工作流",
  unit_managed: "单元内受管委托",
};

export const CANCEL_OUTCOME_LABEL: Record<
  "preview" | "requested" | "confirmed" | "already_requested" | "rejected" | "unknown",
  [string, Tone]
> = {
  preview: ["仅预览", "mute"],
  requested: ["已申请撤单", "live"],
  confirmed: ["已确认撤单", "ok"],
  already_requested: ["撤单待确认", "warn"],
  rejected: ["撤单被拒", "fail"],
  unknown: ["结果未知", "warn"],
};

export const WATCHLIST_LIFETIME_LABEL: Record<"permanent" | "trading_day", string> = {
  permanent: "长期有效",
  trading_day: "当日有效",
};

export const WATCHLIST_OPERATION_LABEL: Record<"add" | "replace" | "remove", string> = {
  add: "添加",
  replace: "覆盖",
  remove: "移除",
};

export const VALUE_UNIT_LABEL: Record<"number" | "percent" | "yuan" | "shares" | "days" | "seconds", string> = {
  number: "数值",
  percent: "百分比（%）",
  yuan: "金额（元）",
  shares: "股数（股）",
  days: "天数（日）",
  seconds: "秒数（秒）",
};

export const VALUE_UNIT_SUFFIX: Record<"number" | "percent" | "yuan" | "shares" | "days" | "seconds", string> = {
  number: "",
  percent: "%",
  yuan: "元",
  shares: "股",
  days: "日",
  seconds: "秒",
};

/** 将底层数值（百分比按比例存储，0.2 表示 20%）转为界面输入框展示数值。 */
export function toUnitDisplayValue(
  value: number,
  unit: "number" | "percent" | "yuan" | "shares" | "days" | "seconds" = "number",
): number {
  if (!Number.isFinite(value)) return value;
  if (unit === "percent") return Number((value * 100).toPrecision(12));
  return value;
}

/** 将界面输入框展示数值（百分比按百分数输入，20 表示 0.2）转为底层存储数值。 */
export function fromUnitDisplayValue(
  display: number,
  unit: "number" | "percent" | "yuan" | "shares" | "days" | "seconds" = "number",
): number {
  if (!Number.isFinite(display)) return display;
  if (unit === "percent") return Number((display / 100).toPrecision(12));
  return display;
}

/** 按单位口径格式化数值，百分比以 % 展示（0.2 -> 20%）。 */
export function formatValueWithUnit(
  value: number,
  unit: "number" | "percent" | "yuan" | "shares" | "days" | "seconds" = "number",
): string {
  if (!Number.isFinite(value)) return "—";
  if (unit === "percent") {
    const pct = Number((value * 100).toFixed(2));
    return `${pct}%`;
  }
  const rounded = Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
  const suffix = VALUE_UNIT_SUFFIX[unit];
  return suffix ? `${rounded} ${suffix}` : rounded;
}

export const TRIAL_STATUS_LABEL: Record<
  "ok" | "matched" | "not_matched" | "not_computable",
  [string, Tone]
> = {
  ok: ["数值有效", "ok"],
  matched: ["满足", "ok"],
  not_matched: ["明确不满足", "mute"],
  not_computable: ["不可计算", "warn"],
};

export const PROBLEM_CODE_LABEL: Record<string, string> = {
  warmup_short: "预热不足",
  history_short: "历史不足",
  missing_input: "输入缺失",
  read_failed: "行情读取失败",
  invalid_formula: "公式或表达式错误",
  invalid_input: "输入参数无效",
  not_computable: "不可计算",
  not_supported: "当前口径不支持",
};

export const REFERENCE_INDICES = [
  { market: "SH" as const, code: "000300", label: "沪深300（SH.000300）" },
  { market: "SH" as const, code: "000001", label: "上证指数（SH.000001）" },
  { market: "SZ" as const, code: "399001", label: "深证成指（SZ.399001）" },
  { market: "SZ" as const, code: "399006", label: "创业板指（SZ.399006）" },
  { market: "SH" as const, code: "000688", label: "科创50（SH.000688）" },
  { market: "SH" as const, code: "000016", label: "上证50（SH.000016）" },
  { market: "SH" as const, code: "000510", label: "中证A500（SH.000510）" },
  { market: "SH" as const, code: "000905", label: "中证500（SH.000905）" },
  { market: "SH" as const, code: "000852", label: "中证1000（SH.000852）" },
  { market: "SZ" as const, code: "399303", label: "国证2000（SZ.399303）" },
  { market: "SH" as const, code: "000985", label: "中证全指（SH.000985）" },
  { market: "SH" as const, code: "000922", label: "中证红利（SH.000922）" },
] as const;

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
