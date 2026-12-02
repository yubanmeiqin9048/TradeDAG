/**
 * 枚举到界面文案与状态色的映射。状态色：live 进行中、warn 需关注、fail 失败、ok 完成、mute 中性。
 */
import type { NodeResult, Order, Plan, Pricing, Run, ServiceStatus } from "@/api/workbench";
import type { NodeKind } from "@/lib/graph";

export type Tone = "live" | "warn" | "fail" | "ok" | "mute";

export const SIDE: Record<Plan["side"], string> = { buy: "买入", sell: "卖出" };

export const SERVICE: Record<ServiceStatus["service"], string> = {
  gushi: "gushi",
  eltdx: "eltdx",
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
  not_participating: ["未参与运行", "mute"],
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
  source: "候选",
  positions: "持仓",
  filter: "通过",
  set: "结果",
  sort: "已排序",
  take: "保留",
  buy: "买入意图",
  sell: "卖出意图",
  trigger: "入口",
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

/** 交易时段（北京时间当日秒数）。只用于提示与刷新频率，下单约束以后端为准。 */
export function session(seconds: number, tradeDay: boolean | undefined): [string, Tone] {
  if (tradeDay === false) return ["非交易日", "mute"];
  const t = (h: number, m: number) => h * 3600 + m * 60;
  if (seconds >= t(9, 15) && seconds < t(9, 25)) return ["集合竞价中", "live"];
  if (seconds >= t(9, 25) && seconds < t(9, 30)) return ["开盘前撮合", "live"];
  if ((seconds >= t(9, 30) && seconds < t(11, 30)) || (seconds >= t(13, 0) && seconds < t(14, 57)))
    return ["连续竞价", "ok"];
  if (seconds >= t(11, 30) && seconds < t(13, 0)) return ["午间休市", "mute"];
  if (seconds >= t(14, 57) && seconds < t(15, 0)) return ["收盘集合竞价", "live"];
  if (seconds >= t(15, 0)) return ["已收盘", "mute"];
  return ["盘前", "mute"];
}
