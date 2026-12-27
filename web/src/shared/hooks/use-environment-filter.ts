/**
 * 跨页面共享的交易环境筛选状态（全部 / 实盘 / 模拟），持久化到 localStorage 并支持 URL query 覆写。
 */
import { useEffect, useSyncExternalStore } from "react";
import { useNavigate } from "@tanstack/react-router";

import type { TradingEnvironment } from "@/shared/api/resources";

export type EnvironmentFilter = "all" | TradingEnvironment;

const STORAGE_KEY = "tradedag.environment_filter";
const listeners = new Set<() => void>();

function readStored(): EnvironmentFilter {
  try {
    const raw = window.localStorage?.getItem(STORAGE_KEY);
    if (raw === "live" || raw === "simulated" || raw === "all") return raw;
  } catch {
    // 忽略存储不可用环境
  }
  return "all";
}

let currentFilter: EnvironmentFilter = typeof window !== "undefined" ? readStored() : "all";

function emit() {
  for (const listener of listeners) listener();
}

export function getEnvironmentFilter(): EnvironmentFilter {
  return currentFilter;
}

export function setEnvironmentFilter(next: EnvironmentFilter): void {
  if (currentFilter === next) return;
  currentFilter = next;
  try {
    window.localStorage?.setItem(STORAGE_KEY, next);
  } catch {
    // 忽略存储不可用环境
  }
  emit();
}

/** 仅供测试清理，将共享环境筛选重置为「全部」。 */
export function resetEnvironmentFilter(): void {
  currentFilter = "all";
  try {
    window.localStorage?.removeItem(STORAGE_KEY);
  } catch {
    // 忽略存储不可用环境
  }
  emit();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (event.key === STORAGE_KEY) {
      const next = readStored();
      if (next !== currentFilter) {
        currentFilter = next;
        emit();
      }
    }
  };
  if (typeof window !== "undefined") {
    window.addEventListener("storage", onStorage);
  }
  return () => {
    listeners.delete(listener);
    if (typeof window !== "undefined") {
      window.removeEventListener("storage", onStorage);
    }
  };
}

/**
 * 读取并修改全站共享的交易环境筛选；当传入路由 query 覆写值（如 `?env=simulated`）时自动同步。
 */
export function useEnvironmentFilter(routeOverride?: EnvironmentFilter, resetTo?: "/execution" | "/plans" | "/units"): {
  filter: EnvironmentFilter;
  environment: TradingEnvironment | undefined;
  setFilter: (next: EnvironmentFilter) => void;
} {
  const filter = useSyncExternalStore<EnvironmentFilter>(subscribe, getEnvironmentFilter, () => "all");
  const navigate = useNavigate();

  useEffect(() => {
    if (routeOverride && routeOverride !== currentFilter) {
      setEnvironmentFilter(routeOverride);
    }
  }, [routeOverride]);

  const effective = routeOverride ?? filter;
  return {
    filter: effective,
    environment: effective === "all" ? undefined : effective,
    setFilter: env => {
      setEnvironmentFilter(env);
      void navigate({ to: resetTo ?? ".", search: previous => ({ ...previous, env }), replace: true });
    },
  };
}
