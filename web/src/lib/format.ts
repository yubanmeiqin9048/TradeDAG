import type {
  Condition,
  FormulaUse,
  InputSpec,
  OrderEvidence,
  Plan,
  Run,
  ServiceStatus,
  Subject,
} from "../api/types";
import { ProblemError, type ProblemLike } from "../api/client";

const BEIJING = "Asia/Shanghai";

const dateTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: BEIJING,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const timeOnly = new Intl.DateTimeFormat("zh-CN", {
  timeZone: BEIJING,
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const shortDateTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: BEIJING,
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const clockFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: BEIJING,
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const weekdayFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: BEIJING,
  weekday: "short",
});

const integer = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 0 });
const decimal2 = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const decimal3 = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 3, maximumFractionDigits: 3 });
const currency = new Intl.NumberFormat("zh-CN", {
  style: "currency",
  currency: "CNY",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

function parts(value: string | Date): Date | null {
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = parts(value);
  return parsed ? dateTime.format(parsed).replace(/\//g, "-") : value;
}

export function formatShortDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = parts(value);
  return parsed ? shortDateTime.format(parsed).replace(/\//g, "-") : value;
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = parts(value);
  return parsed ? timeOnly.format(parsed) : value;
}

export function formatClock(value: Date): string {
  return clockFormat.format(value);
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const parsed = parts(value);
  return parsed ? dateTime.format(parsed).slice(0, 10).replace(/\//g, "-") : value;
}

export function formatWeekday(value: Date): string {
  return weekdayFormat.format(value).replace("周", "周");
}

export function beijingParts(value: Date): { year: number; month: number; day: number; hour: number; minute: number; weekday: number } {
  const formatter = new Intl.DateTimeFormat("en-CA", {
    timeZone: BEIJING,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    weekday: "short",
  });
  const map: Record<string, string> = {};
  for (const part of formatter.formatToParts(value)) map[part.type] = part.value;
  const weekdays: Record<string, number> = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };
  return {
    year: Number(map.year),
    month: Number(map.month),
    day: Number(map.day),
    hour: Number(map.hour),
    minute: Number(map.minute),
    weekday: weekdays[map.weekday ?? "Sun"] ?? 0,
  };
}

export type Session = "盘前" | "集合竞价" | "盘中" | "午间" | "盘后" | "休市";

export function sessionLabel(value: Date, calendar: ServiceStatus["state"] | undefined): Session {
  const { hour, minute, weekday } = beijingParts(value);
  if (calendar === "closed" || weekday === 0 || weekday === 6) return "休市";
  const minutes = hour * 60 + minute;
  if (minutes < 9 * 60 + 15) return "盘前";
  if (minutes < 9 * 60 + 30) return "集合竞价";
  if (minutes < 11 * 60 + 30) return "盘中";
  if (minutes < 13 * 60) return "午间";
  if (minutes < 15 * 60) return "盘中";
  return "盘后";
}

export function formatNumber(value: string | number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return String(value);
  if (digits === 0) return integer.format(parsed);
  if (digits === 3) return decimal3.format(parsed);
  return decimal2.format(parsed);
}

export function formatMoney(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = Number(value);
  return Number.isFinite(parsed) ? currency.format(parsed) : String(value);
}

export function formatPrice(value: string | number | null | undefined): string {
  return formatNumber(value, 2);
}

export function formatShares(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${integer.format(value)} 股`;
}

export function formatPercent(value: string | number | null | undefined, digits = 2, signed = false): string {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return String(value);
  const text = `${formatNumber(parsed, digits)}%`;
  if (signed && parsed > 0) return `+${text}`;
  return text;
}

export function formatRate(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return String(value);
  const percent = parsed * 100;
  return `${percent === 0 ? "0.000" : decimal3.format(percent)}%`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total} 秒`;
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  if (minutes < 60) return rest ? `${minutes} 分 ${rest} 秒` : `${minutes} 分`;
  const hours = Math.floor(minutes / 60);
  return `${hours} 时 ${minutes % 60} 分`;
}

export function secondsUntil(value: string | null | undefined, now: Date = new Date()): number | null {
  if (!value) return null;
  const parsed = parts(value);
  if (!parsed) return null;
  return (parsed.getTime() - now.getTime()) / 1000;
}

export function formatRemaining(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds <= 0) return `已过期 ${formatDuration(Math.abs(seconds))}`;
  return `剩 ${formatDuration(seconds)}`;
}

export function shortId(value: string | null | undefined, length = 8): string {
  if (!value) return "—";
  return value.length > length + 1 ? `${value.slice(0, length)}…` : value;
}

export function fullId(value: string | null | undefined): string {
  return value ?? "—";
}

export function subjectText(subject: Subject): string {
  if ("code" in subject) return `${subject.code} · ${subject.market === "SH" ? "沪" : "深"}`;
  return `${subject.security.code} · ${subject.unit_id}`;
}

export function subjectSearch(subject: Subject): string {
  return "code" in subject ? `${subject.code} ${subject.market}` : `${subject.security.code} ${subject.unit_id}`;
}

export function sideText(side: "buy" | "sell"): string {
  return side === "buy" ? "买入" : "卖出";
}

export function problemContext(problem: ProblemLike): string[] {
  const context: string[] = [];
  if (problem.node_id) context.push(`节点 ${problem.node_id}`);
  if (problem.edge_id) context.push(`连线 ${problem.edge_id}`);
  if (problem.field) context.push(`字段 ${problem.field}`);
  if (problem.formula_id) context.push(`公式 ${problem.formula_id}`);
  if (problem.output) context.push(`输出 ${problem.output}`);
  if (problem.subject) context.push(`主体 ${subjectText(problem.subject)}`);
  if (problem.line !== null && problem.line !== undefined) {
    context.push(problem.column ? `第 ${problem.line} 行第 ${problem.column} 列` : `第 ${problem.line} 行`);
  }
  if (problem.expected_revision_id || problem.current_revision_id) {
    context.push(`预期修订 ${shortId(problem.expected_revision_id)} / 当前 ${shortId(problem.current_revision_id)}`);
  }
  if (problem.function) context.push(`函数 ${problem.function}`);
  if (problem.parameter) context.push(`参数 ${problem.parameter}`);
  return context;
}

export function errorMessage(error: unknown): string {
  if (error instanceof ProblemError) return error.problem.message;
  if (error instanceof Error) return error.message;
  return "操作未完成，请查看本机工作台状态。";
}

export function errorContext(error: unknown): string[] {
  return error instanceof ProblemError ? problemContext(error.problem) : [];
}

export function errorCode(error: unknown): string | undefined {
  return error instanceof ProblemError ? error.problem.code : undefined;
}

export function isUnknownCommit(error: unknown): boolean {
  const code = errorCode(error);
  return code === "commit_unknown" || code === "timeout";
}

export function isRevisionConflict(error: unknown): boolean {
  return errorCode(error) === "revision_conflict";
}

export function runDuration(run: Run | null | undefined): string {
  if (!run) return "—";
  const end = run.ended_at ? new Date(run.ended_at).getTime() : Date.now();
  const start = new Date(run.started_at).getTime();
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "—";
  return formatDuration((end - start) / 1000);
}

export function planDeadlineRemaining(plan: Plan, now: Date): string {
  return formatRemaining(secondsUntil(plan.deadline, now));
}

export function evidenceFactText(fact: OrderEvidence["fact"]): string {
  const labels: Record<OrderEvidence["fact"], string> = {
    not_sent: "未发送",
    terminal_received: "终端已接收",
    accepted: "已受理",
    rejected: "已拒绝",
    filled: "已成交",
    remainder_cancelled: "余量已撤",
    unknown: "结果未知",
  };
  return labels[fact];
}

export function formulaUseText(use: FormulaUse): string {
  return `${use.formula_id} · ${use.output} · ${use.inputs.period} · ${use.inputs.window} 根`;
}

export function inputSpecText(inputs: InputSpec): string {
  return `${inputs.period} · ${inputs.adjustment} · ${inputs.window} 根${inputs.include_in_progress ? " · 含进行中" : ""}`;
}

export function conditionValueText(value: Condition["value"]): string {
  if (value === "score") return "评分";
  if (value === "rank") return "名次";
  return formulaUseText(value);
}
