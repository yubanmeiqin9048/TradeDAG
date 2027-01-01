import type {
  ApproximationKey,
  BacktestUnitOverride,
  FeeRule,
  Order,
  ReplayTriggerKind,
  Subject,
  UnsettledHoldingWarning,
} from "@/shared/api/resources";
import { DEC, isNonZeroDecimal, isPositiveDecimal } from "./decimal";
import { findPort, type ConditionEvaluation, type DraftNode } from "@/features/workflow-editor/lib/graph";
import { TRADE_ACTION_LABEL } from "./labels";
import { parseFeeRule } from "@/features/units-account/shared";

export type DatePresetKey = "5d" | "10d" | "1m" | "3m" | "1y" | "ytd";

export interface UnitOverrideDraftState {
  initialCapital: string;
  basePositionLimitPct?: string;
  customFeeEnabled: boolean;
  feeRule: FeeRule;
}

export const STATIC_FACTS_LABEL = "静态板块/行业、ST 与 ETF 属性";

export const APPROXIMATION_SWITCH_ITEMS: readonly {
  readonly key: ApproximationKey;
  readonly title: string;
  readonly description: string;
}[] = [
  {
    key: "book_pricing",
    title: "盘口档位定价近似",
    description: "无历史五档盘口时，按触发时最新价与最小报价单位估算档位限价。",
  },
  {
    key: "static_facts",
    title: `${STATIC_FACTS_LABEL}近似`,
    description: "缺少历史记录时，借用当前的板块、行业、ST 状态以及场内 ETF 的 T+0 属性和涨跌幅限制。",
  },
  {
    key: "non_pit_sources",
    title: "非时点选股目录近似",
    description: "允许使用非历史时点选股目录，按上市日期不晚于回测当日过滤。",
  },
];

export const UNSETTLED_STATUS_LABEL: Record<UnsettledHoldingWarning["status"], string> = {
  suspended: "停牌",
  delisted: "已退市",
  no_subsequent_data: "无后续行情",
};

export const CANCEL_OUTCOME_LABEL: Record<string, string> = {
  confirmed: "立即撤除",
  requested: "禁撤窗顺延",
  deferred_after_auction: "禁撤窗顺延",
  already_requested: "已申请撤单",
  rejected: "撤单拒绝",
};

export const TRIGGER_KIND_LABEL: Record<ReplayTriggerKind, string> = {
  daily: "定时",
  interval: "间隔",
  manual: "手动模拟",
  order_event: "委托事件",
  watchlist_event: "入池事件",
};

export const RULE_EVAL_STATUS_LABEL: Record<string, string> = {
  matched: "满足",
  not_matched: "未满足",
  not_computable: "不可计算",
  not_evaluated: "未求值",
};

export const WATCHLIST_OP_LABEL: Record<string, string> = {
  add: "添加",
  replace: "覆盖",
  remove: "移除",
};

export function pnlToneClass(
  value: string | null | undefined,
  zeroClass = "text-foreground",
): string {
  if (!value || !isNonZeroDecimal(value)) return zeroClass;
  return isPositiveDecimal(value) ? "text-gain-fg" : "text-loss-fg";
}

export function shortMonthDay(iso: string): string {
  return iso.length >= 10 ? iso.slice(5) : iso;
}

export function displayNodeName(node: DraftNode | undefined, fallbackId: string): string {
  if (!node) return fallbackId;
  if (node.name && node.name.trim()) return node.name.trim();
  if (node.config.kind === "trigger" && node.config.name.trim()) return node.config.name.trim();
  if (node.config.kind === "trade") return TRADE_ACTION_LABEL[node.config.action];
  return node.node_id;
}

export function portDisplayLabel(node: DraftNode | undefined, portId: string): string {
  if (!portId) return "输出";
  if (node) {
    const found = findPort(node.config, portId);
    if (found) return found.label;
  }
  return portId;
}

export function subjectParts(subject: Subject): {
  name: string;
  code: string;
  market: "SH" | "SZ";
  rawCode: string;
} {
  if ("security" in subject) {
    return {
      name: subject.security.name?.trim() ?? "",
      code: `${subject.security.market}.${subject.security.code}`,
      market: subject.security.market,
      rawCode: subject.security.code,
    };
  }
  return {
    name: subject.name?.trim() ?? "",
    code: `${subject.market}.${subject.code}`,
    market: subject.market,
    rawCode: subject.code,
  };
}

export function subjectKey(subject: Subject): string {
  if ("security" in subject) {
    return `${subject.unit_id}:${subject.security.market}.${subject.security.code}`;
  }
  return `${subject.market}.${subject.code}`;
}

export function collectLeafMeasurements(cond: ConditionEvaluation | undefined): string[] {
  if (!cond) return [];
  if (cond.kind === "compare") {
    const m = cond.measurement;
    if (!m || m.left_value == null) return [];
    const left = Number(m.left_value.toFixed(4));
    if (m.upper_value != null && m.right_value != null) {
      return [
        `实测 ${left} vs [${Number(m.right_value.toFixed(4))}, ${Number(m.upper_value.toFixed(4))}]`,
      ];
    }
    if (m.right_value != null) {
      return [`实测 ${left} vs ${Number(m.right_value.toFixed(4))}`];
    }
    return [`实测 ${left}`];
  }
  return (cond.items ?? []).flatMap((child) => collectLeafMeasurements(child));
}

export function replayOrderStatusLabel(order: Order): string {
  if (order.termination === "filled") return "全部成交";
  if (order.termination === "remainder_cancelled") {
    return order.filled_shares > 0 ? "已撤余量" : "已撤单";
  }
  if (order.termination === "rejected" || order.termination === "not_sent") return "已拒绝";
  if (order.cancel_state === "requested") return "待撤单";
  if (order.filled_shares > 0) return "部分成交";
  return "在途挂单";
}

function formatYmd(d: Date): string {
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function currentBeijingUtcDate(): Date {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const y = Number(parts.find((p) => p.type === "year")?.value ?? "2026");
  const m = Number(parts.find((p) => p.type === "month")?.value ?? "1");
  const d = Number(parts.find((p) => p.type === "day")?.value ?? "1");
  return new Date(Date.UTC(y, m - 1, d));
}

export function currentBeijingYmd(): string {
  return formatYmd(currentBeijingUtcDate());
}

export function computeBacktestDateRange(preset: DatePresetKey, tradingDays: readonly string[]) {
  const endDate = tradingDays.at(-1) ?? "";
  if (!endDate) return { startDate: "", endDate };
  if (preset === "5d" || preset === "10d") {
    return { startDate: tradingDays.at(preset === "5d" ? -5 : -10) ?? "", endDate };
  }
  const start = new Date(endDate);
  if (preset === "ytd") {
    return { startDate: String(start.getUTCFullYear()) + "-01-01", endDate };
  }
  const months = preset === "1m" ? 1 : preset === "3m" ? 3 : 12;
  const day = start.getUTCDate();
  start.setUTCMonth(start.getUTCMonth() - months + 1, 0);
  start.setUTCDate(Math.min(day, start.getUTCDate()));
  return { startDate: formatYmd(start), endDate };
}

export function normalizeManualTimeTokens(raw: string): string[] {
  const tokens = raw
    .split(/[,，;\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  const normalized: string[] = [];
  for (const tok of tokens) {
    const clean = /^\d{2}:\d{2}$/.test(tok) ? `${tok}:00` : tok;
    if (!normalized.includes(clean)) {
      normalized.push(clean);
    }
  }
  return normalized;
}

export function validateManualTimes(raw: string): { times: string[]; invalidToken?: string } {
  const tokens = raw
    .split(/[,，;\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  const normalized: string[] = [];
  for (const tok of tokens) {
    const clean = /^\d{2}:\d{2}$/.test(tok) ? `${tok}:00` : tok;
    if (!/^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(clean)) {
      return { times: normalized, invalidToken: tok };
    }
    if (!normalized.includes(clean)) {
      normalized.push(clean);
    }
  }
  return { times: normalized };
}

export function percentToRatioString(rawPct: string): string | null {
  const trimmed = rawPct.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return trimmed;
  return String(Number((parsed / 100).toFixed(6)));
}

export function isValidPositiveAmount(raw: string): boolean {
  const trimmed = raw.trim();
  if (!DEC.test(trimmed)) return false;
  return Number(trimmed) > 0;
}

export function buildUnitOverrideEntry(
  draft: UnitOverrideDraftState | undefined,
  options?: {
    defaultInitialCapital?: string;
    defaultBasePositionLimitPct?: string;
    validateFee?: boolean;
  },
): BacktestUnitOverride | null {
  if (!draft) return null;
  const capTrimmed = draft.initialCapital.trim();
  const capChanged =
    capTrimmed !== "" &&
    (options?.defaultInitialCapital === undefined || capTrimmed !== options.defaultInitialCapital);
  const limitRaw = draft.basePositionLimitPct?.trim() ?? "";
  const limitRatio = limitRaw !== "" ? percentToRatioString(limitRaw) : null;
  const defaultLimitNum =
    options?.defaultBasePositionLimitPct !== undefined
      ? Number(options.defaultBasePositionLimitPct)
      : undefined;
  const limitChanged =
    limitRatio !== null &&
    (defaultLimitNum === undefined ||
      !Number.isFinite(defaultLimitNum) ||
      Number(limitRatio) !== defaultLimitNum);
  const fee = draft.customFeeEnabled
    ? options?.validateFee
      ? (parseFeeRule(draft.feeRule) ?? null)
      : draft.feeRule
    : null;
  if (!capChanged && !limitChanged && !fee) return null;
  return {
    ...(capChanged ? { initial_capital: capTrimmed } : {}),
    ...(limitChanged ? { base_position_limit_pct: limitRatio } : {}),
    ...(fee ? { fee_rule: fee } : {}),
  };
}
