/**
 * 枚举到界面文案与状态色的映射。状态色：live 进行中、warn 需关注、fail 失败、ok 完成、mute 中性。
 */
import type { NodeResult, Order, Plan, Pricing, Run, ServiceStatus } from "@/api/resources";
import type { NodeKind, TradeRule } from "@/lib/graph";

export type Tone = "live" | "warn" | "fail" | "ok" | "mute";

export const TONE_DOT: Record<Tone, string> = {
  live: "bg-info",
  ok: "bg-ok",
  warn: "bg-warn",
  fail: "bg-destructive",
  mute: "bg-faint",
};

export const TONE_RING_DOT: Record<Tone, string> = {
  live: "bg-info ring-3 ring-info/15",
  ok: "bg-ok ring-3 ring-ok/15",
  warn: "bg-warn ring-3 ring-warn/15",
  fail: "bg-destructive ring-3 ring-destructive/20",
  mute: "bg-faint",
};

export const SIDE: Record<Plan["side"], string> = { buy: "买入", sell: "卖出" };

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

const PRICING_MODE: Record<Pricing["mode"], string> = {
  bid: "买价",
  ask: "卖价",
  fixed: "固定价",
  previous_close: "有效昨收",
  open: "当日开盘",
  upper_limit: "涨停价",
  lower_limit: "跌停价",
};

/** 定价规则的一句话描述，例如“买 1 价 · 偏移 +2%”。偏移为 0 时不显示。 */
export function pricingText(p: Pricing): string {
  let base = PRICING_MODE[p.mode];
  if ((p.mode === "bid" || p.mode === "ask") && p.rank) base = `${base.slice(0, 1)} ${p.rank} 价`;
  if (p.mode === "fixed" && p.price) base = `固定价 ${p.price}`;
  const offset = p.offset_pct.trim();
  if (!offset || /^-?0+(\.0+)?$/.test(offset)) return base;
  return `${base} · 偏移 ${offset.startsWith("-") ? offset : `+${offset}`}%`;
}

/** 各节点类型 total 计数的名词，用于结果面板替代裸数字。 */
const RESULT_NOUN: Record<NodeKind, string> = {
  trigger: "入口",
  source: "候选",
  positions: "持仓",
  filter: "通过",
  set: "结果",
  sort: "已排序",
  take: "保留",
  buy: "买入意图",
  sell: "卖出意图",
};

/**
 * 节点结果数量的一句话摘要，如「通过 12 −3 跳过 1」；按节点类型换用对应名词，
 * 剔除、跳过数非零才附加。仅 succeeded/partial 调用，未知总数由调用方另行处理。
 */
export function resultCountText(
  kind: NodeKind,
  r: { total: number; rejected_total: number; skipped_total: number },
): string {
  const noun = RESULT_NOUN[kind];
  const rejected = r.rejected_total ? ` −${r.rejected_total}` : "";
  const skipped = r.skipped_total ? ` 跳过${r.skipped_total}` : "";
  return `${noun} ${r.total}${rejected}${skipped}`;
}

/**
 * 管线步骤胶囊的计数口径：单标签独立展示时同时交代环节与计数含义，
 * 避免仅显示节点名加裸数字（如「买入 2」「筛选 8」）引起误读。
 */
const PIPELINE_STEP_NOUN: Record<NodeKind, string> = {
  trigger: "入口",
  source: "候选",
  positions: "持仓",
  filter: "筛选通过",
  set: "集合结果",
  sort: "已排序",
  take: "保留",
  buy: "买入意图",
  sell: "卖出意图",
};

/**
 * 管线步骤胶囊文案：已知总数时使用计数口径（如「筛选通过」「买入意图」），
 * 尚未得出总数时回退为节点类型名。
 */
export function pipelineStepLabel(
  kind: NodeKind | undefined,
  known: boolean,
  fallback: string,
): string {
  return known && kind ? PIPELINE_STEP_NOUN[kind] : fallback;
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
