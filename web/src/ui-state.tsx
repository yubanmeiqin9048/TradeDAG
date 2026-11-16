import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { api } from "./api";

const ResourceCache = createContext<Map<string, { data: unknown; lastSuccess: string }> | null>(null);
export function ResourceProvider({ children }: { children: ReactNode }) {
  const [cache] = useState(() => new Map<string, { data: unknown; lastSuccess: string }>());
  return <ResourceCache.Provider value={cache}>{children}</ResourceCache.Provider>;
}
export const time = (value: string | null | undefined) => value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) : "—";
export const scopeName = (scope: string) => scope === "clock" ? "系统时钟，需明确恢复" : scope === "calendar" ? "交易日历，需明确恢复" : scope === "account" ? "全账户" : scope.startsWith("sell:") ? `股池 ${scope.split(":")[1]} · 股票 ${scope.split(":")[2]} 卖出` : scope.startsWith("stock:") ? `股票 ${scope.slice(6)} · 全部股池` : `股池 ${scope}`;
export function changed() { window.dispatchEvent(new Event("trading-updated")); }
export function useResource<T>(path: string) {
  const cache = useContext(ResourceCache);
  const [data, setData] = useState<T | null>(() => (cache?.get(path)?.data as T) ?? null);
  const [lastSuccess, setLastSuccess] = useState<string | null>(() => cache?.get(path)?.lastSuccess ?? null);
  const [error, setError] = useState("");
  const refresh = useCallback(async () => {
    try {
      const next = await api<T>(path);
      const success = new Date().toISOString();
      cache?.set(path, { data: next, lastSuccess: success });
      setData(next); setLastSuccess(success); setError("");
      return next;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "查询失败，请重新连接。");
      return null;
    }
  }, [path, cache]);
  return { data, lastSuccess, error, refresh };
}
export function Freshness({ lastSuccess, error }: { lastSuccess: string | null; error: string }) {
  return <p className={`freshness ${error ? "warning" : "neutral"}`} role="status">{error ? "数据过期 · " : ""}最后成功查询：{time(lastSuccess)}{error && "；保留最近成功数据，仅供查看。"}</p>;
}
