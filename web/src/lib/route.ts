import { useMemo, useSyncExternalStore } from "react";

export const AREAS = [
  { id: "workflows", label: "运行台" },
  { id: "formulas", label: "公式" },
  { id: "units", label: "单元" },
  { id: "execution", label: "执行" },
  { id: "settings", label: "设置" },
  { id: "status", label: "状态" },
] as const;

export type Area = (typeof AREAS)[number]["id"];

export type Route = {
  area: Area;
  workflow?: string;
  run?: string;
  node?: string;
  dock?: string;
  formula?: string;
  unit?: string;
  batch?: string;
  plan?: string;
  order?: string;
  tab?: string;
  offset: number;
};

const DETAIL_KEYS = [
  "workflow",
  "run",
  "node",
  "dock",
  "formula",
  "unit",
  "batch",
  "plan",
  "order",
  "tab",
] as const;

const AREA_IDS = new Set<string>(AREAS.map((area) => area.id));
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener("popstate", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("popstate", listener);
  };
}

function emit(): void {
  for (const listener of listeners) listener();
}

function snapshot(): string {
  return window.location.search;
}

export function parseRoute(search: string): Route {
  const params = new URLSearchParams(search);
  const rawArea = params.get("area") ?? "workflows";
  const area = (AREA_IDS.has(rawArea) ? rawArea : "workflows") as Area;
  const offsetValue = Number(params.get("offset") ?? "0");
  return {
    area,
    workflow: params.get("workflow") ?? undefined,
    run: params.get("run") ?? undefined,
    node: params.get("node") ?? undefined,
    dock: params.get("dock") ?? undefined,
    formula: params.get("formula") ?? undefined,
    unit: params.get("unit") ?? undefined,
    batch: params.get("batch") ?? undefined,
    plan: params.get("plan") ?? undefined,
    order: params.get("order") ?? undefined,
    tab: params.get("tab") ?? undefined,
    offset: Number.isInteger(offsetValue) && offsetValue >= 0 ? offsetValue : 0,
  };
}

export function useRoute(): Route {
  const search = useSyncExternalStore(subscribe, snapshot, () => "");
  return useMemo(() => parseRoute(search), [search]);
}

type Patch = Partial<Omit<Route, "offset">> & { offset?: number };

function buildSearch(patch: Patch, current: Route, replaceArea: boolean): string {
  const params = new URLSearchParams(window.location.search);
  if (patch.area && patch.area !== current.area && replaceArea) {
    for (const key of DETAIL_KEYS) params.delete(key);
  }
  for (const [key, value] of Object.entries(patch)) {
    if (value === undefined || value === null || value === "") params.delete(key);
    else params.set(key, String(value));
  }
  if (!params.has("area")) params.set("area", current.area);
  return params.toString();
}

export function go(patch: Patch, options: { replace?: boolean } = {}): void {
  const current = parseRoute(window.location.search);
  const next = buildSearch(patch, current, true);
  const url = `${window.location.pathname}?${next}${window.location.hash}`;
  if (url === `${window.location.pathname}${window.location.search}${window.location.hash}`) return;
  if (options.replace) window.history.replaceState(null, "", url);
  else window.history.pushState(null, "", url);
  emit();
}

export function href(patch: Patch): string {
  const current = parseRoute(window.location.search);
  return `${window.location.pathname}?${buildSearch(patch, current, true)}`;
}

export function areaLabel(area: Area): string {
  return AREAS.find((entry) => entry.id === area)?.label ?? area;
}
