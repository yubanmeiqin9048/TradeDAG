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

export function beijingSeconds(now: Date): number {
  const [h, m, s] = TIME.format(now).split(":").map(Number);
  return h * 3600 + m * 60 + s;
}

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

export function formatPrice(value: string | null | undefined, security?: PriceSecurity): string {
  return roundDecimal(value, pricePlaces(security));
}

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

export function signedPercent(value: string | null | undefined, places = 2): string {
  if (value === null || value === undefined || value === "") return UNKNOWN;
  const rounded = roundDecimal(value, places);
  if (!/^-?[\d,]+(?:\.\d+)?$/.test(rounded)) return `${rounded}%`;
  const isZero = /^0+(?:\.0+)?$/.test(rounded.replace(/,/g, ""));
  if (isZero || rounded.startsWith("-")) return `${rounded}%`;
  return `+${rounded}%`;
}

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

export function shares(value: number | null | undefined): string {
  return value === null || value === undefined ? UNKNOWN : value.toLocaleString("zh-CN");
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return UNKNOWN;
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function secondsLeft(deadline: string, now: number): number {
  return Math.max(0, Math.floor((new Date(deadline).getTime() - now) / 1000));
}

export function shortId(id: string, prefix = ""): string {
  return `${prefix}${id.slice(0, 4).toUpperCase()}`;
}
