import type { EnvironmentFilter } from "@/shared/hooks/use-environment-filter";
import type { FilterKey } from "@/features/trading-desk/execution/helpers";
import type { PlanFilter } from "@/features/trading-desk/plans/helpers";

type Query = Record<string, unknown>;

function choice<const Options extends readonly string[]>(value: unknown, options: Options): Options[number] | undefined {
  return typeof value === "string" && options.includes(value) ? value : undefined;
}

function text(value: unknown) {
  return typeof value === "string" && value.length ? value : undefined;
}

export function commonSearch(query: Query): { env?: EnvironmentFilter; from?: string } {
  return { env: choice(query.env, ["all", "live", "simulated"]), from: text(query.from) };
}

export function plansSearch(query: Query): { filter?: Exclude<PlanFilter, "active"> } {
  return { filter: choice(query.filter, ["pending", "authorized", "invalid"]) };
}

type Scope = { unit_id?: string; cycle_id?: string };

function scope(query: Query): Scope {
  return { unit_id: text(query.unit_id), cycle_id: text(query.cycle_id) };
}

export function executionSearch(query: Query): Scope & { filter?: FilterKey } {
  return { ...scope(query), filter: choice(query.filter, ["open", "needs_evidence", "tracking", "reconciled"]) };
}

export function fillsSearch(query: Query): Scope & { order_id?: string } {
  return { ...scope(query), order_id: text(query.order_id) };
}

export type BacktestReportTab =
  | "overview"
  | "risk"
  | "calendar"
  | "attribution"
  | "trades"
  | "orders"
  | "fills"
  | "positions"
  | "capital"
  | "dividends"
  | "trace"
  | "diagnostics";
export type BacktestCompareTab = "performance" | "execution" | "config" | "fills";
export type BacktestOrderStatusFilter = "filled" | "remainder_cancelled" | "rejected" | "open" | "not_sent" | "unknown";

export interface BacktestReportSearch {
  tab?: BacktestReportTab;
  unit?: string;
  benchmark?: string;
  date?: string;
  start?: string;
  end?: string;
  symbol?: string;
  side?: "buy" | "sell";
  status?: BacktestOrderStatusFilter;
  run?: string;
  node?: string;
}

export interface BacktestCompareSearch {
  ids?: string;
  benchmark?: string;
  tab?: BacktestCompareTab;
}

export function workflowSearch(query: Query): { status?: "running"; node?: string } {
  return { status: choice(query.status, ["running"]), node: text(query.node) };
}

const REPORT_TABS = [
  "overview",
  "risk",
  "calendar",
  "attribution",
  "trades",
  "orders",
  "fills",
  "positions",
  "capital",
  "dividends",
  "trace",
  "diagnostics",
] as const;

/** 旧链接中的回撤视图并入「回撤与波动」，分期视图并入「日历与分期」，执行统计并入「异常与执行」。 */
const LEGACY_REPORT_TABS: Record<string, BacktestReportTab> = {
  periods: "calendar",
  drawdown: "risk",
  execution: "diagnostics",
};

function reportTab(value: unknown): BacktestReportTab | undefined {
  return choice(value, REPORT_TABS) ?? (typeof value === "string" ? LEGACY_REPORT_TABS[value] : undefined);
}

export function backtestReportSearch(query: Query): BacktestReportSearch {
  return {
    tab: reportTab(query.tab),
    unit: text(query.unit),
    benchmark: text(query.benchmark),
    date: text(query.date),
    start: text(query.start),
    end: text(query.end),
    symbol: text(query.symbol),
    side: choice(query.side, ["buy", "sell"]),
    status: choice(query.status, ["filled", "remainder_cancelled", "rejected", "open", "not_sent", "unknown"]),
    run: text(query.run),
    node: text(query.node),
  };
}

export function backtestCompareSearch(query: Query): BacktestCompareSearch {
  return {
    ids: text(query.ids),
    benchmark: text(query.benchmark),
    tab: choice(query.tab, ["performance", "execution", "config", "fills"]),
  };
}

export function parseSearch(raw: string) {
  return Object.fromEntries(new URLSearchParams(raw));
}

export function stringifySearch(query: Query) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (typeof value === "string" && value) params.set(key, value);
  }
  return params.size ? `?${params}` : "";
}
