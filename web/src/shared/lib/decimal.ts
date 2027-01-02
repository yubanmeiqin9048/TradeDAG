import type { FeeRule } from "@/shared/api/resources";
import { pricePlaces, yuan, type PriceSecurity } from "./format";

export const DEC = /^\d+(\.\d+)?$/;
export const CENT_DEC = /^\d+(?:\.\d{1,2})?$/;
export const INT = /^\d+$/;
export const LARGE_CASH_SYNC_THRESHOLD = "100.00";

export interface SignedDecimalParts {
  sign: bigint;
  int: string;
  frac: string;
}

export function parseSignedDecimal(value: string | null | undefined): SignedDecimalParts | null {
  if (!value) return null;
  const m = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!m) return null;
  return { sign: m[1] === "-" ? -1n : 1n, int: m[2], frac: m[3] ?? "" };
}

export function sumDecimal(values: readonly (string | null | undefined)[], minPlaces = 2): string {
  const parsed: SignedDecimalParts[] = [];
  let maxFrac = minPlaces;
  for (const raw of values) {
    const p = parseSignedDecimal(raw);
    if (!p) continue;
    if (p.frac.length > maxFrac) maxFrac = p.frac.length;
    parsed.push(p);
  }
  let total = 0n;
  for (const p of parsed) {
    const digits = p.int + p.frac.padEnd(maxFrac, "0");
    total += p.sign * BigInt(digits);
  }
  const neg = total < 0n;
  const abs = (neg ? -total : total).toString().padStart(maxFrac + 1, "0");
  const intPart = abs.slice(0, abs.length - maxFrac);
  const fracPart = maxFrac > 0 ? abs.slice(abs.length - maxFrac) : "";
  return `${neg ? "-" : ""}${intPart}${fracPart ? `.${fracPart}` : ""}`;
}

export function compareDecimal(a: string, b: string): number {
  const pa = parseSignedDecimal(a);
  const pb = parseSignedDecimal(b);
  if (!pa || !pb) return 0;
  const scale = Math.max(pa.frac.length, pb.frac.length);
  const va = pa.sign * BigInt(pa.int + pa.frac.padEnd(scale, "0"));
  const vb = pb.sign * BigInt(pb.int + pb.frac.padEnd(scale, "0"));
  return va < vb ? -1 : va > vb ? 1 : 0;
}

export function subtractDecimal(a: string, b: string): string {
  const pb = parseSignedDecimal(b);
  if (!pb) return a;
  const negated = `${pb.sign < 0n ? "" : "-"}${pb.int}${pb.frac ? `.${pb.frac}` : ""}`;
  return sumDecimal([a, negated]);
}

export function multiplyDecimalByInt(value: string | null | undefined, factor: number): string | null {
  const p = parseSignedDecimal(value);
  if (!p || !Number.isInteger(factor)) return null;
  const scale = p.frac.length;
  const product = p.sign * BigInt(p.int + p.frac) * BigInt(factor);
  const neg = product < 0n;
  const abs = (neg ? -product : product).toString().padStart(scale + 1, "0");
  const intPart = abs.slice(0, abs.length - scale);
  const fracPart = scale > 0 ? abs.slice(abs.length - scale) : "";
  return `${neg ? "-" : ""}${intPart}${fracPart ? `.${fracPart}` : ""}`;
}

export function isPositiveDecimal(value: string | null | undefined): boolean {
  const p = parseSignedDecimal(value);
  if (!p || p.sign < 0n) return false;
  return BigInt(p.int + p.frac) > 0n;
}

export function isNonZeroDecimal(value: string | null | undefined): boolean {
  const p = parseSignedDecimal(value);
  if (!p) return false;
  return BigInt(p.int + p.frac) !== 0n;
}

export function isLargeCashSyncDelta(value: string | null | undefined): boolean {
  const p = parseSignedDecimal(value);
  if (!p) return false;
  const abs = `${p.int}${p.frac ? `.${p.frac}` : ""}`;
  return compareDecimal(abs, LARGE_CASH_SYNC_THRESHOLD) >= 0;
}

export function signedYuan(value: string): string {
  const formatted = yuan(value);
  return isPositiveDecimal(value) ? `+${formatted}` : formatted;
}

export function avgFillPrice(
  amount: string | null | undefined,
  filledShares: number,
  security?: PriceSecurity,
): string | null {
  if (!amount || filledShares <= 0) return null;
  const m = /^(\d+)(?:\.(\d+))?$/.exec(amount.trim());
  if (!m) return null;
  const scale = (m[2] ?? "").length;
  const scaled = BigInt(m[1] + (m[2] ?? ""));
  const hasSecurity = security !== undefined && security !== null;
  const targetScale = hasSecurity ? pricePlaces(security) : 3;
  const numerator = scaled * 10n ** BigInt(targetScale);
  const denom = BigInt(filledShares) * 10n ** BigInt(scale);
  const rounded = (numerator + denom / 2n) / denom;
  const s = rounded.toString().padStart(targetScale + 1, "0");
  const intPart = s.slice(0, -targetScale);
  let fracPart = s.slice(-targetScale);
  if (!hasSecurity && fracPart.endsWith("0")) fracPart = fracPart.slice(0, 2);
  return `${intPart}.${fracPart}`;
}

export function formatRateHint(raw: string): string | null {
  const trimmed = raw.trim();
  if (!DEC.test(trimmed)) return null;
  const [intRaw, fracRaw = ""] = trimmed.split(".");
  if (BigInt(intRaw + fracRaw) === 0n) return "免收（0%）";

  const shift = (places: number): string => {
    const paddedFrac = fracRaw.padEnd(places, "0");
    const head = (intRaw + paddedFrac.slice(0, places)).replace(/^0+(?=\d)/, "");
    const tail = paddedFrac.slice(places).replace(/0+$/, "");
    return tail ? `${head}.${tail}` : head;
  };

  const pct = shift(2);
  const wan = shift(4);
  const qian = shift(3);
  if (Number(wan) < 10) return `约 万分之 ${wan}（${pct}%）`;
  if (Number(qian) < 10) return `约 千分之 ${qian}（${pct}%）`;
  return `约 ${pct}%`;
}

export const DEFAULT_SIMULATION_FEE: FeeRule = {
  commission_rate: "0.00025",
  minimum_commission: "5",
  transfer_fee_rate: "0.00001",
  stamp_tax_rate: "0.0005",
  etf_commission_rate: "0.00025",
  etf_minimum_commission: "5",
};

export interface FeeEstimate {
  buyCommission: string;
  buyMinApplied: boolean;
  transferFee: string;
  stampTax: string;
  buyTotal: string;
  sellTotal: string;
}

export interface EtfFeeEstimate {
  commission: string;
  minApplied: boolean;
  transferFee: string;
  stampTax: string;
  buyTotal: string;
  sellTotal: string;
}

function toScaled(raw: string): { num: bigint; scale: number } {
  const [i, f = ""] = raw.trim().split(".");
  return { num: BigInt(i + f), scale: f.length };
}

function mulToCents(yuanVal: number, rateRaw: string): bigint {
  const { num, scale } = toScaled(rateRaw);
  const amountCents = BigInt(yuanVal) * 100n;
  const denom = 10n ** BigInt(scale);
  const prod = amountCents * num;
  return (prod + denom / 2n) / denom;
}

function minToCents(minRaw: string): bigint {
  const { num, scale } = toScaled(minRaw);
  if (scale <= 2) return num * 10n ** BigInt(2 - scale);
  const denom = 10n ** BigInt(scale - 2);
  return (num + denom / 2n) / denom;
}

function centsToStr(c: bigint): string {
  const s = c.toString().padStart(3, "0");
  return `${s.slice(0, -2)}.${s.slice(-2)}`;
}

function commissionCents(amountYuan: number, rate: string, minimum: string) {
  const raw = mulToCents(amountYuan, rate);
  const min = minToCents(minimum);
  return { comm: min > raw ? min : raw, minApplied: min > raw };
}

export function estimateFee(amountYuan: number, rule: FeeRule): FeeEstimate | null {
  const keys: (keyof FeeRule)[] = ["commission_rate", "minimum_commission", "transfer_fee_rate", "stamp_tax_rate"];
  if (!keys.every((k) => DEC.test(rule[k].trim()))) return null;

  const { comm, minApplied: buyMinApplied } = commissionCents(amountYuan, rule.commission_rate, rule.minimum_commission);
  const transfer = mulToCents(amountYuan, rule.transfer_fee_rate);
  const stamp = mulToCents(amountYuan, rule.stamp_tax_rate);

  return {
    buyCommission: centsToStr(comm),
    buyMinApplied,
    transferFee: centsToStr(transfer),
    stampTax: centsToStr(stamp),
    buyTotal: centsToStr(comm + transfer),
    sellTotal: centsToStr(comm + transfer + stamp),
  };
}

export function estimateEtfFee(amountYuan: number, rule: FeeRule): EtfFeeEstimate | null {
  const keys: (keyof FeeRule)[] = ["etf_commission_rate", "etf_minimum_commission"];
  if (!keys.every((k) => DEC.test(rule[k].trim()))) return null;

  const { comm, minApplied } = commissionCents(amountYuan, rule.etf_commission_rate, rule.etf_minimum_commission);
  const formatted = centsToStr(comm);

  return {
    commission: formatted,
    minApplied,
    transferFee: "0.00",
    stampTax: "0.00",
    buyTotal: formatted,
    sellTotal: formatted,
  };
}
