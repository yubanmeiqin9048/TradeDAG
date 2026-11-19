import { useCallback, useEffect, useRef, useState } from "react";

import { api, jsonHeaders, type TaskProgress } from "./api";

export interface Resource<T> {
  data: T | null;
  error: string;
  loading: boolean;
  lastSuccess: Date | null;
  refresh: () => Promise<T | null>;
}

export function useResource<T>(path: string | null, options: { intervalMs?: number } = {}): Resource<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(path !== null);
  const [lastSuccess, setLastSuccess] = useState<Date | null>(null);
  const mounted = useRef(true);
  const generation = useRef(0);
  const currentPath = useRef(path);
  if (currentPath.current !== path) {
    currentPath.current = path;
    generation.current += 1;
  }

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const load = useCallback(
    async (current: number): Promise<T | null> => {
      if (!path) return null;
      try {
        const next = await api<T>(path);
        if (!mounted.current || current !== generation.current) return null;
        setData(next);
        setError("");
        setLastSuccess(new Date());
        return next;
      } catch (reason) {
        if (mounted.current && current === generation.current) {
          setError(reason instanceof Error ? reason.message : "读取失败，请重试。");
        }
        return null;
      }
    },
    [path],
  );

  /**
   * 同一资源每次请求都有代次；切换路径后旧响应不得覆盖新数据、错误或加载状态。
   */
  const refresh = useCallback(async (): Promise<T | null> => {
    if (!path) return null;
    const current = ++generation.current;
    try {
      return await load(current);
    } finally {
      if (mounted.current && current === generation.current) setLoading(false);
    }
  }, [load, path]);

  useEffect(() => {
    if (!path) {
      generation.current += 1;
      setData(null);
      setError("");
      setLoading(false);
      return;
    }
    setData(null);
    setError("");
    setLoading(true);
    void refresh();
  }, [path, refresh]);

  useEffect(() => {
    if (!options.intervalMs || !path) return;
    const timer = window.setInterval(() => void refresh(), options.intervalMs);
    return () => window.clearInterval(timer);
  }, [options.intervalMs, path, refresh]);

  return { data, error, loading, lastSuccess, refresh };
}

export interface OperationRequest {
  action: string;
  target_id?: string | null;
  combination_id?: string | null;
}

export interface OperationController {
  task: TaskProgress | null;
  error: string;
  busy: boolean;
  start: (key: string, request: OperationRequest) => Promise<TaskProgress | null>;
  reset: () => void;
}

export function pendingKey(key: string): string {
  return `trading-pending-${key}`;
}

export function useOperation(onSettled?: (task: TaskProgress) => void): OperationController {
  const [task, setTask] = useState<TaskProgress | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const timer = useRef<number | null>(null);
  const mounted = useRef(true);
  const settled = useRef(onSettled);
  settled.current = onSettled;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (timer.current !== null) window.clearTimeout(timer.current);
    };
  }, []);

  const poll = useCallback(async (operationId: string, key: string) => {
    try {
      const next = await api<TaskProgress>(`/api/operations/${operationId}`);
      if (!mounted.current) return;
      setTask(next);
      if (next.status === "queued" || next.status === "running") {
        timer.current = window.setTimeout(() => void poll(operationId, key), 1200);
        return;
      }
      window.localStorage.removeItem(pendingKey(key));
      setBusy(false);
      settled.current?.(next);
    } catch (reason) {
      if (!mounted.current) return;
      setError(reason instanceof Error ? reason.message : "查询任务失败，请按操作标识核对。");
      setBusy(false);
    }
  }, []);

  const start = useCallback(
    async (key: string, request: OperationRequest): Promise<TaskProgress | null> => {
      setBusy(true);
      setError("");
      const storageKey = pendingKey(key);
      const requestId = window.localStorage.getItem(storageKey) ?? crypto.randomUUID();
      window.localStorage.setItem(storageKey, requestId);
      try {
        const next = await api<TaskProgress>("/api/operations", {
          method: "POST",
          headers: jsonHeaders,
          body: JSON.stringify({ ...request, request_id: requestId }),
        });
        if (!mounted.current) return null;
        setTask(next);
        if (next.status === "queued" || next.status === "running") {
          timer.current = window.setTimeout(() => void poll(next.operation_id, key), 800);
        } else {
          window.localStorage.removeItem(storageKey);
          setBusy(false);
          settled.current?.(next);
        }
        return next;
      } catch (reason) {
        if (mounted.current) {
          setError(reason instanceof Error ? reason.message : "操作未完成，请重试查询原任务。");
          setBusy(false);
        }
        return null;
      }
    },
    [poll],
  );

  return {
    task,
    error,
    busy,
    start,
    reset: () => {
      setTask(null);
      setError("");
      setBusy(false);
    },
  };
}
