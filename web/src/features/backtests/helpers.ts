import type { BacktestTaskStatus, Security } from "@/shared/api/resources";
import {
  APPROXIMATION_SWITCH_ITEMS,
  UNSETTLED_STATUS_LABEL,
  buildUnitOverrideEntry,
  currentBeijingYmd,
  isValidPositiveAmount,
  percentToRatioString,
  pnlToneClass,
  shortMonthDay,
  validateManualTimes,
  type DatePresetKey,
  type UnitOverrideDraftState,
} from "@/shared/lib/backtest-trace";
import { getSecurityRules } from "@/shared/lib/field-catalog";
import { UNKNOWN, roundDecimal, signedPercent } from "@/shared/lib/format";
import { etfMarketForCode } from "@/features/workflow-editor/lib/graph";
import type { Tone } from "@/shared/lib/labels";

export {
  APPROXIMATION_SWITCH_ITEMS,
  UNSETTLED_STATUS_LABEL,
  buildUnitOverrideEntry,
  currentBeijingYmd,
  isValidPositiveAmount,
  percentToRatioString,
  pnlToneClass,
  shortMonthDay,
  validateManualTimes as normalizeManualTimes,
  type DatePresetKey,
  type UnitOverrideDraftState,
};
export const metricToneClass = pnlToneClass;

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
