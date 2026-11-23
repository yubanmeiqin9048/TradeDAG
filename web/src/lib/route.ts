import { useMemo, useSyncExternalStore } from "react";
import { blockingMessage, requestNavigation } from "./guard";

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
// 最近一次已生效的查询串；浏览器前进后退被拦截时据此恢复地址。
let committed = window.location.search;

function emit(): void {
  committed = window.location.search;
  for (const listener of listeners) listener();
}

function discardMessage(before: string, after: string): string | null {
  const left = new URLSearchParams(before);
  const right = new URLSearchParams(after);
  return blockingMessage(parseRoute(before).area !== parseRoute(after).area, (key) => left.get(key) !== right.get(key));
}

function urlFor(search: string): string {
  return `${window.location.pathname}${search}${window.location.hash}`;
}

/**
 * 浏览器前进后退会丢弃草稿时，先把地址恢复为当前页面再请求确认。
 * 恢复使用 replaceState，取消后历史栈中相邻两项可能指向同一地址；确认后落到目标地址。
 */
function onPopState(): void {
  const target = window.location.search;
  const message = discardMessage(committed, target);
  if (!message) {
    emit();
    return;
  }
  window.history.replaceState(null, "", urlFor(committed));
  requestNavigation(message, () => {
    window.history.replaceState(null, "", urlFor(target));
    emit();
  });
}

window.addEventListener("popstate", onPopState);

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) committed = window.location.search;
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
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

/**
 * 更新地址并通知订阅者。会丢弃已登记未保存修改的导航先请求确认。
 *
 * :param patch: 要修改的路由参数；切换区域时清空明细参数
 * :param options: replace 替换当前历史项；force 跳过未保存确认，仅用于页面已自行确认的导航
 */
export function go(patch: Patch, options: { replace?: boolean; force?: boolean } = {}): void {
  const current = parseRoute(window.location.search);
  const next = `?${buildSearch(patch, current, true)}`;
  const url = urlFor(next);
  if (url === urlFor(window.location.search)) return;
  const commit = () => {
    if (options.replace) window.history.replaceState(null, "", url);
    else window.history.pushState(null, "", url);
    emit();
  };
  const message = options.force ? null : discardMessage(window.location.search, next);
  if (message) {
    requestNavigation(message, commit);
    return;
  }
  commit();
}

export function href(patch: Patch): string {
  const current = parseRoute(window.location.search);
  return `${window.location.pathname}?${buildSearch(patch, current, true)}`;
}

export function areaLabel(area: Area): string {
  return AREAS.find((entry) => entry.id === area)?.label ?? area;
}
