/**
 * 展示格式。Decimal 字段是后端十进制字符串：只做分组与补位，不转浮点；缺值显示“未知”而不是 0。
 * 时间统一按北京时间展示。
 */

export const UNKNOWN = "未知";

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
  return decimal(value, 2);
}

function scaledDecimal(value: string | null | undefined): [bigint, number] | undefined {
  if (value === null || value === undefined || value === "") return;
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!match) return;
  const [, sign, integer, fraction = ""] = match;
  return [BigInt(`${sign}${integer}${fraction}`), fraction.length];
}

function scaledText(value: bigint, places: number): string {
  const negative = value < 0n;
  const digits = (negative ? -value : value).toString().padStart(places + 1, "0");
  const integer = places ? digits.slice(0, -places) : digits;
  const fraction = places ? digits.slice(-places).replace(/0+$/, "") : "";
  return `${negative ? "-" : ""}${integer}${fraction ? `.${fraction}` : ""}`;
}

/** 十进制字符串乘非负整数：保持精确金额，避免展示计划金额时先转浮点。 */
export function decimalMultiply(value: string | null | undefined, multiplier: number): string {
  const parsed = scaledDecimal(value);
  if (!parsed || !Number.isSafeInteger(multiplier) || multiplier < 0) return UNKNOWN;
  return scaledText(parsed[0] * BigInt(multiplier), parsed[1]);
}

/** 两个十进制字符串相减；用于分别展示账面现金和扣除预占后的可用金额。 */
export function decimalSubtract(left: string, right: string): string {
  const a = scaledDecimal(left);
  const b = scaledDecimal(right);
  if (!a || !b) return UNKNOWN;
  const places = Math.max(a[1], b[1]);
  const align = (value: bigint, scale: number) => value * 10n ** BigInt(places - scale);
  return scaledText(align(a[0], a[1]) - align(b[0], b[1]), places);
}

export function shares(value: number | null | undefined): string {
  return value === null || value === undefined ? UNKNOWN : value.toLocaleString("zh-CN");
}

/** 剩余秒数；已过期返回 0。 */
export function secondsLeft(deadline: string, now: number): number {
  return Math.max(0, Math.floor((new Date(deadline).getTime() - now) / 1000));
}

/** 稳定身份的短码展示；完整身份仍用于请求和复制。 */
export function shortId(id: string, prefix = ""): string {
  return `${prefix}${id.slice(0, 4).toUpperCase()}`;
}
