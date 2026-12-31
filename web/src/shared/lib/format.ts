/**
 * 展示格式。Decimal 字段是后端十进制字符串：按显示用途分组、补位或舍入，不转浮点；缺值显示“未知”而不是 0。
 * 时间统一按北京时间展示。
 */

import { isEtfSecurity } from "@/features/workflow-editor/lib/graph";

export const UNKNOWN = "未知";

export type PriceSecurity = { market: string; code: string } | null | undefined;

const TIME = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

const DATE_TIME = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

export function beijingTime(iso: string | null | undefined): string {
  return iso ? TIME.format(new Date(iso)) : UNKNOWN;
}

export function beijingDateTime(iso: string | null | undefined): string {
  return iso ? DATE_TIME.format(new Date(iso)) : UNKNOWN;
}

/** 北京时间当日秒数，用于判断竞价等时段。 */
export function beijingSeconds(now: Date): number {
  const [h, m, s] = TIME.format(now).split(":").map(Number);
  return h * 3600 + m * 60 + s;
}

/**
 * 十进制字符串按位分组并固定小数位（截断补零规则：只补零，不四舍五入，超出位数原样保留）。
 */
export function decimal(value: string | null | undefined, places = 2): string {
  if (value === null || value === undefined || value === "") return UNKNOWN;
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!match) return value;
  const [, sign, int, frac = ""] = match;
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const padded = frac.length >= places ? frac : frac.padEnd(places, "0");
  return `${sign}${grouped}${padded ? `.${padded}` : ""}`;
}

export function yuan(value: string | null | undefined): string {
  return roundDecimal(value, 2);
}

export function pricePlaces(security?: PriceSecurity): 2 | 3 {
  return isEtfSecurity(security) ? 3 : 2;
}

/**
 * 按证券品种固定格式化价格：场内 ETF 固定 3 位小数（保留末尾 0，如 1.230），
 * 普通 A 股及未指定证券固定 2 位小数（如 12.30），采用精确十进制 ROUND_HALF_UP。
 */
export function formatPrice(value: string | null | undefined, security?: PriceSecurity): string {
  return roundDecimal(value, pricePlaces(security));
}

/**
 * 十进制字符串精确四舍五入（ROUND_HALF_UP，基于 BigInt，无浮点误差）并按千分位分组。
 * 四舍五入归零后不保留负号（如 -0.004 保留 2 位 -> 0.00）。
 */
export function roundDecimal(value: string | null | undefined, places = 2): string {
  if (value === null || value === undefined || value === "") return UNKNOWN;
  const match = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!match) return value;
  const [, rawSign, intRaw, fracRaw = ""] = match;
  const safePlaces = Math.max(0, Math.floor(places));

  let magnitude: bigint;
  if (fracRaw.length <= safePlaces) {
    magnitude = BigInt(intRaw + fracRaw.padEnd(safePlaces, "0"));
  } else {
    const keep = fracRaw.slice(0, safePlaces);
    const nextDigit = Number(fracRaw[safePlaces]);
    magnitude = BigInt(intRaw + keep) + (nextDigit >= 5 ? 1n : 0n);
  }

  const sign = rawSign === "-" && magnitude > 0n ? "-" : "";
  const digits = magnitude.toString().padStart(safePlaces + 1, "0");
  const intPart = safePlaces > 0 ? digits.slice(0, -safePlaces) : digits;
  const fracPart = safePlaces > 0 ? digits.slice(-safePlaces) : "";
  const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign}${grouped}${fracPart ? `.${fracPart}` : ""}`;
}

/**
 * 券商风格涨跌幅 / 收益率百分比：精确四舍五入保留固定小数位（默认 2 位），
 * 正数带 `+`，负数带 `-`，归零后显示无符号 `0.00%`。
 */
export function signedPercent(value: string | null | undefined, places = 2): string {
  if (value === null || value === undefined || value === "") return UNKNOWN;
  const rounded = roundDecimal(value, places);
  if (!/^-?[\d,]+(?:\.\d+)?$/.test(rounded)) return `${rounded}%`;
  const isZero = /^0+(?:\.0+)?$/.test(rounded.replace(/,/g, ""));
  if (isZero || rounded.startsWith("-")) return `${rounded}%`;
  return `+${rounded}%`;
}

/**
 * 将 0..1 比例口径十进制字符串精确乘以 100（如 "0.125" -> "12.5"），不经过二进制浮点乘法。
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

/** 将 0..1 比例格式化为带正负号百分数（如 "0.0525" -> "+5.25%"）。 */
export function signedRatioPercent(ratio: string | null | undefined, places = 2): string {
  const pct = ratioToPercentString(ratio);
  if (pct == null) return UNKNOWN;
  return signedPercent(pct, places);
}

/** 将 0..1 比例格式化为无符号百分数（如 "0.625" -> "62.50%"）。 */
export function unsignedRatioPercent(ratio: string | null | undefined, places = 2): string {
  const pct = ratioToPercentString(ratio);
  if (pct == null) return UNKNOWN;
  return `${roundDecimal(pct, places)}%`;
}

/** 将 0..1 回撤比例格式化为带负号百分数（非零加 "-"，零显示 "0.00%"）。 */
export function maxDrawdownPercent(ratio: string | null | undefined, places = 2): string {
  const pct = ratioToPercentString(ratio);
  if (pct == null) return UNKNOWN;
  const rounded = roundDecimal(pct, places);
  if (/^0+(?:\.0+)?$/.test(rounded.replace(/,/g, ""))) return `${rounded}%`;
  return rounded.startsWith("-") ? `${rounded}%` : `-${rounded}%`;
}

export function shares(value: number | null | undefined): string {
  return value === null || value === undefined ? UNKNOWN : value.toLocaleString("zh-CN");
}

/** 格式化磁盘字节占用，缺失时返回“未知”。 */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return UNKNOWN;
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

/** 剩余秒数；已过期返回 0。 */
export function secondsLeft(deadline: string, now: number): number {
  return Math.max(0, Math.floor((new Date(deadline).getTime() - now) / 1000));
}

/** 稳定身份的短码展示；完整身份仍用于请求和复制。 */
export function shortId(id: string, prefix = ""): string {
  return `${prefix}${id.slice(0, 4).toUpperCase()}`;
}
