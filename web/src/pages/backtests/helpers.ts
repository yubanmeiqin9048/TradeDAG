import type { BacktestTaskStatus, Security } from "@/api/resources";
import { DEC, isNonZeroDecimal, isPositiveDecimal } from "@/lib/decimal";
import { getSecurityRules } from "@/lib/field-catalog";
import { UNKNOWN, roundDecimal, signedPercent } from "@/lib/format";
import { etfMarketForCode } from "@/lib/graph";
import type { Tone } from "@/lib/labels";

export type DatePresetKey = "5d" | "10d" | "1m" | "3m" | "1y" | "ytd";

export const DATE_PRESETS: readonly { key: DatePresetKey; label: string }[] = [
  { key: "5d", label: "近 5 交易日" },
  { key: "10d", label: "近 10 交易日" },
  { key: "1m", label: "近 1 个月" },
  { key: "3m", label: "近 3 个月" },
  { key: "1y", label: "近 1 年" },
  { key: "ytd", label: "今年以来" },
];

export const CUSTOM_ETF_OPTION = "custom_etf";

const FALLBACK_BENCHMARKS: readonly { value: string; label: string; market: "SH" | "SZ"; code: string }[] = [
  { value: "SH000300", label: "沪深300（SH.000300）", market: "SH", code: "000300" },
  { value: "SH000001", label: "上证指数（SH.000001）", market: "SH", code: "000001" },
  { value: "SZ399001", label: "深证成指（SZ.399001）", market: "SZ", code: "399001" },
  { value: "SZ399006", label: "创业板指（SZ.399006）", market: "SZ", code: "399006" },
  { value: "SH000905", label: "中证500（SH.000905）", market: "SH", code: "000905" },
  { value: "SH000688", label: "科创50（SH.000688）", market: "SH", code: "000688" },
  { value: "SH000852", label: "中证1000（SH.000852）", market: "SH", code: "000852" },
];

export const TASK_STATUS_META: Record<BacktestTaskStatus, { label: string; tone: Tone }> = {
  queued: { label: "排队中", tone: "live" },
  running: { label: "运行中", tone: "live" },
  completed: { label: "已完成", tone: "ok" },
  cancelled: { label: "已取消", tone: "mute" },
  interrupted: { label: "异常中断", tone: "warn" },
  failed: { label: "运行失败", tone: "fail" },
};

export const UNSETTLED_STATUS_LABEL: Record<"suspended" | "delisted" | "no_subsequent_data", string> = {
  suspended: "停牌",
  delisted: "已退市",
  no_subsequent_data: "无后续行情",
};

export function getBenchmarkIndexOptions(): { value: string; label: string }[] {
  const fromCatalog = getSecurityRules().reference_indices;
  if (fromCatalog.length > 0) {
    return fromCatalog.map((item) => ({
      value: `${item.market}${item.code}`,
      label: item.label,
    }));
  }
  return FALLBACK_BENCHMARKS.map((item) => ({ value: item.value, label: item.label }));
}

export function formatBenchmarkSecurity(sec: Security): string {
  const base = `${sec.market}.${sec.code}`;
  return sec.name?.trim() ? `${sec.name.trim()}（${base}）` : base;
}

export function securityBenchmarkToken(sec: Security): string {
  return `${sec.market}${sec.code}`;
}

export function resolveCustomEtfBenchmark(raw: string):
  | { valid: true; benchmark: string; display: string }
  | { valid: false; error: string } {
  const cleaned = raw.trim().toUpperCase().replace(/\./g, "");
  if (!cleaned) {
    return { valid: false, error: "请输入标的范围内的 6 位沪深场内 ETF 代码（如 510300、159915）" };
  }
  let explicitMarket: "SH" | "SZ" | undefined;
  let code = cleaned;
  if ((cleaned.startsWith("SH") || cleaned.startsWith("SZ")) && cleaned.length === 8) {
    explicitMarket = cleaned.slice(0, 2) as "SH" | "SZ";
    code = cleaned.slice(2);
  }
  if (!/^\d{6}$/.test(code)) {
    return { valid: false, error: "对比基准 ETF 代码须为 6 位数字（如 510300、SH510300、159915）" };
  }
  const inferred = etfMarketForCode(code);
  if (!inferred || (explicitMarket && explicitMarket !== inferred)) {
    return { valid: false, error: `代码 ${raw.trim()} 不属于标的范围内的沪深二级市场竞价场内 ETF` };
  }
  return {
    valid: true,
    benchmark: `${inferred}${code}`,
    display: `${inferred}.${code}`,
  };
}

/**
 * 将 1.0 基准的比例十进制字符串精确乘以 100（如 "0.125" -> "12.5"），不经过二进制浮点乘法。
 */
export function ratioToPercentString(ratio: string | null | undefined): string | null {
  if (ratio == null || ratio.trim() === "") return null;
  const match = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(ratio.trim());
  if (!match) return ratio;
  const [, sign, intRaw, fracRaw = ""] = match;
  const paddedFrac = fracRaw.padEnd(2, "0");
  const shiftedInt = (intRaw + paddedFrac.slice(0, 2)).replace(/^0+(?=\d)/, "");
  const remFrac = paddedFrac.slice(2);
  const signPrefix = sign === "-" && (shiftedInt !== "0" || /[1-9]/.test(remFrac)) ? "-" : "";
  return remFrac ? `${signPrefix}${shiftedInt}.${remFrac}` : `${signPrefix}${shiftedInt}`;
}

export function signedRatioPercent(ratio: string | null | undefined, places = 2): string {
  const pct = ratioToPercentString(ratio);
  if (pct == null) return UNKNOWN;
  return signedPercent(pct, places);
}

export function unsignedRatioPercent(ratio: string | null | undefined, places = 2): string {
  const pct = ratioToPercentString(ratio);
  if (pct == null) return UNKNOWN;
  return `${roundDecimal(pct, places)}%`;
}

export function maxDrawdownPercent(ratio: string | null | undefined, places = 2): string {
  const pct = ratioToPercentString(ratio);
  if (pct == null) return UNKNOWN;
  const rounded = roundDecimal(pct, places);
  if (/^0+(?:\.0+)?$/.test(rounded.replace(/,/g, ""))) return `${rounded}%`;
  return rounded.startsWith("-") ? `${rounded}%` : `-${rounded}%`;
}

export function metricToneClass(value: string | null | undefined): string {
  if (!value || !isNonZeroDecimal(value)) return "text-foreground";
  return isPositiveDecimal(value) ? "text-gain-fg" : "text-loss-fg";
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

function rollBackToWeekday(dateUtc: Date): Date {
  const cur = new Date(dateUtc.getTime());
  while (cur.getUTCDay() === 0 || cur.getUTCDay() === 6) {
    cur.setUTCDate(cur.getUTCDate() - 1);
  }
  return cur;
}

export function computeBacktestDateRange(
  preset: DatePresetKey,
  refUtc?: Date,
): { startDate: string; endDate: string } {
  const base = refUtc ? new Date(refUtc.getTime()) : currentBeijingUtcDate();
  base.setUTCDate(base.getUTCDate() - 1);
  const end = rollBackToWeekday(base);
  const start = new Date(end.getTime());

  if (preset === "ytd") {
    return { startDate: `${end.getUTCFullYear()}-01-01`, endDate: formatYmd(end) };
  }
  if (preset === "1m" || preset === "3m" || preset === "1y") {
    const months = preset === "1m" ? 1 : preset === "3m" ? 3 : 12;
    start.setUTCMonth(start.getUTCMonth() - months);
    return { startDate: formatYmd(rollBackToWeekday(start)), endDate: formatYmd(end) };
  }

  let remainingWeekdays = preset === "5d" ? 4 : 9;
  while (remainingWeekdays > 0) {
    start.setUTCDate(start.getUTCDate() - 1);
    const dow = start.getUTCDay();
    if (dow !== 0 && dow !== 6) remainingWeekdays -= 1;
  }
  return { startDate: formatYmd(start), endDate: formatYmd(end) };
}

export function normalizeManualTimes(raw: string): { times: string[]; invalidToken?: string } {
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
  if (!DEC.test(trimmed)) return trimmed;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return trimmed;
  return String(Number((parsed / 100).toFixed(6)));
}

export function isValidPositiveAmount(raw: string): boolean {
  const trimmed = raw.trim();
  if (!DEC.test(trimmed)) return false;
  return Number(trimmed) > 0;
}
