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
import {
  maxDrawdownPercent,
  ratioToPercentString,
  signedRatioPercent,
  unsignedRatioPercent,
} from "@/shared/lib/format";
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

export const MAX_COMPARE = 5;

export function isBacktestReportSelectable(status: BacktestTaskStatus) {
  return status !== "running" && status !== "queued";
}

export function isUnitSelectionId(id: string) {
  return id.includes(":");
}

export function comparisonId(reportId: string, scopeId = "portfolio") {
  return scopeId === "portfolio" ? reportId : `${reportId}:${scopeId}`;
}

export function comparisonTarget(id: string) {
  const [report_id, scope_id = "portfolio"] = id.split(":");
  return { report_id: report_id!, scope_id };
}

export function toggleComparison(ids: string[], id: string, checked: boolean) {
  if (!checked) return ids.filter((item) => item !== id);
  if (ids.includes(id) || ids.length >= MAX_COMPARE) return ids;
  return [...ids, id];
}

export function toggleSelection(ids: readonly string[], id: string, checked: boolean) {
  if (!checked) return ids.filter((item) => item !== id);
  if (ids.includes(id)) return [...ids];
  return [...ids, id];
}

export function mergeSelection(ids: readonly string[], addIds: readonly string[]) {
  const existing = new Set(ids);
  const appended: string[] = [];
  for (const id of addIds) {
    if (!existing.has(id)) {
      existing.add(id);
      appended.push(id);
    }
  }
  return appended.length > 0 ? [...ids, ...appended] : [...ids];
}

export function removeReportsFromSelection(ids: readonly string[], reportIds: ReadonlySet<string>) {
  return ids.filter((id) => !reportIds.has(comparisonTarget(id).report_id));
}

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

export {
  maxDrawdownPercent,
  ratioToPercentString,
  signedRatioPercent,
  unsignedRatioPercent,
};
