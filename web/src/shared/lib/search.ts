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

export function workflowSearch(query: Query): { status?: "running"; node?: string } {
  return { status: choice(query.status, ["running"]), node: text(query.node) };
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
