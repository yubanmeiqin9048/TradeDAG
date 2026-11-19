const BEIJING = "Asia/Shanghai";

const factorLabels: Record<string, string> = {
  volume_ratio: "量比",
  cumulative_change: "累计涨幅",
  yesterday_change: "昨日涨幅",
  opening_change: "开盘涨幅",
  ma_deviation: "均线偏离",
  average_amount: "日均成交额",
  range_amplitude: "区间振幅",
};

export function factorLabel(factorId: string, name = ""): string {
  return factorLabels[factorId] ?? name ?? factorId;
}

export function time(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "—";
  return parsed.toLocaleString("zh-CN", {
    timeZone: BEIJING,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function dateOnly(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "—";
  return parsed.toLocaleDateString("zh-CN", { timeZone: BEIJING, year: "numeric", month: "2-digit", day: "2-digit" });
}

export function money(value: string | number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(parsed)) return "—";
  return `¥${parsed.toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

export function number(value: string | number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(parsed)) return "—";
  return parsed.toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function percent(value: string | number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(parsed)) return "—";
  const sign = parsed > 0 ? "+" : "";
  return `${sign}${parsed.toFixed(digits)}%`;
}

export function parameterText(parameters: Record<string, unknown> | null | undefined): string {
  if (!parameters) return "无参数";
  const entries = Object.entries(parameters);
  if (entries.length === 0) return "无参数";
  return entries.map(([key, value]) => `${key} ${String(value)}`).join(" · ");
}

export function candidateName(code: string, batch: { candidates: { stock_code: string; stock_name: string }[] } | null): string {
  return batch?.candidates.find((item) => item.stock_code === code)?.stock_name ?? "";
}

export type ConditionKind = "min" | "max" | "range";

export interface Condition {
  kind: ConditionKind;
  lower: number;
  upper: number;
  unit: string;
}

const minPattern = /指标\s*[≥>]=?\s*(-?[\d.]+)\s*(\S*)$/;
const maxPattern = /指标\s*[≤<]=?\s*(-?[\d.]+)\s*(\S*)$/;
const rangePattern = /^(-?[\d.]+)\s*[≤<]=?\s*指标\s*[≤<]=?\s*(-?[\d.]+)\s*(\S*)$/;

export function parseCondition(condition: string | null | undefined): Condition | null {
  if (!condition) return null;
  const text = condition.trim();
  const range = rangePattern.exec(text);
  if (range) {
    const lower = Number(range[1]);
    const upper = Number(range[2]);
    if (Number.isFinite(lower) && Number.isFinite(upper)) {
      return { kind: "range", lower, upper, unit: range[3] ?? "" };
    }
  }
  const min = minPattern.exec(text);
  if (min) {
    const threshold = Number(min[1]);
    if (Number.isFinite(threshold)) return { kind: "min", lower: threshold, upper: threshold, unit: min[2] ?? "" };
  }
  const max = maxPattern.exec(text);
  if (max) {
    const threshold = Number(max[1]);
    if (Number.isFinite(threshold)) return { kind: "max", lower: threshold, upper: threshold, unit: max[2] ?? "" };
  }
  return null;
}

export interface TrackModel {
  lower: number;
  upper: number;
  zoneStart: number;
  zoneEnd: number;
  ticks: number[];
  value: number | null;
  unit: string;
  missing: boolean;
}

export function trackModel(valueText: string | null | undefined, condition: string | null | undefined): TrackModel | null {
  const parsed = parseCondition(condition);
  if (!parsed) return null;
  const raw = valueText === null || valueText === undefined || valueText === "" ? null : Number(valueText);
  const scale = parsed.unit === "万元" ? 10000 : 1;
  const value = raw !== null && Number.isFinite(raw) ? raw / scale : null;
  if (parsed.kind === "min") {
    const lower = Math.min(0, parsed.lower * 2, (value ?? parsed.lower) * 1.2);
    const upper = Math.max(parsed.lower * 1.6, (value ?? parsed.lower) * 1.2, parsed.lower + 1);
    return {
      lower,
      upper,
      zoneStart: parsed.lower,
      zoneEnd: upper,
      ticks: [parsed.lower],
      value,
      unit: parsed.unit,
      missing: value === null,
    };
  }
  if (parsed.kind === "max") {
    const lower = Math.min(0, parsed.lower * 1.2, (value ?? parsed.lower) * 1.2);
    const upper = Math.max(parsed.lower * 1.6, (value ?? parsed.lower) * 1.2, parsed.lower + 1);
    return {
      lower,
      upper,
      zoneStart: lower,
      zoneEnd: parsed.lower,
      ticks: [parsed.lower],
      value,
      unit: parsed.unit,
      missing: value === null,
    };
  }
  const span = Math.max(parsed.upper - parsed.lower, 1);
  const lower = Math.min(parsed.lower, value ?? parsed.lower, 0) - span * 0.15;
  const upper = Math.max(parsed.upper, value ?? parsed.upper, 0) + span * 0.15;
  return {
    lower,
    upper,
    zoneStart: parsed.lower,
    zoneEnd: parsed.upper,
    ticks: [parsed.lower, parsed.upper],
    value,
    unit: parsed.unit,
    missing: value === null,
  };
}

export function trackValueText(model: TrackModel, rawValue: string | null): string {
  if (model.missing || rawValue === null) return "缺测";
  const parsed = Number(rawValue);
  if (!Number.isFinite(parsed)) return rawValue;
  if (model.unit === "万元") {
    return `${(parsed / 10000).toLocaleString("zh-CN", { maximumFractionDigits: 2 })} 万元`;
  }
  return `${rawValue}${model.unit}`;
}

export function factorDisplayName(factorId: string, name: string, step?: string): string {
  const label = factorLabel(factorId, name);
  return step === "开盘涨幅排序" ? `${label}（排序）` : label;
}

export function trackPosition(value: number, model: TrackModel): number {
  const span = model.upper - model.lower;
  if (span <= 0) return 50;
  return Math.min(98, Math.max(2, ((value - model.lower) / span) * 100));
}

export function statusText(status: string): string {
  return (
    {
      passed: "通过",
      rejected: "淘汰",
      uncomputable: "不可计算",
      not_run: "未运行",
      valid: "有效",
      pending: "待发布",
      failed: "失败",
      conflict: "冲突",
      queued: "等待执行",
      running: "执行中",
      completed: "已完成",
      blocked: "已阻止",
      interrupted: "中断，待核对",
      waiting: "等待发布",
      pending_submit: "待提交",
      partially_filled: "部分成交",
      filled: "已成交",
      cancelled: "已撤余量",
      partial: "部分成交",
    } as Record<string, string>
  )[status] ?? status;
}

export function orderStatusText(status: string): string {
  return (
    {
      pending_submit: "待提交",
      partially_filled: "部分成交",
      filled: "已成交",
      cancelled: "已撤余量",
      rejected: "已拒绝",
      blocked: "已阻止",
      pending: "待提交",
    } as Record<string, string>
  )[status] ?? statusText(status);
}

export function markClass(status: string): string {
  if (["passed", "valid", "completed", "filled"].includes(status)) return "mark mark--pass";
  if (["rejected", "failed", "blocked", "conflict"].includes(status)) return "mark mark--fail";
  if (["uncomputable", "interrupted", "waiting", "partially_filled", "partial", "pending_submit"].includes(status)) return "mark mark--miss";
  return "mark mark--idle";
}

export function sortName(sort: string): string {
  return (
    {
      source: "来源顺序",
      open_rise_asc: "开盘涨幅升序",
      open_rise_desc: "开盘涨幅降序",
    } as Record<string, string>
  )[sort] ?? sort;
}

export function actionName(action: string): string {
  return (
    {
      status_check: "检查系统状态",
      pull_and_screen: "拉取并筛选",
      buy_check: "买入检查",
      sell_check: "卖出检查",
      order_query: "查询委托证据",
      order_cancel: "撤销余量",
      order_retry: "买入重新尝试",
      sell_resume: "恢复卖出检查",
      pool_poll: "股池轮询",
    } as Record<string, string>
  )[action] ?? action;
}
