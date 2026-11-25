/**
 * 周期读取。竞价与开盘前后（北京时间 09:15–09:35、14:57–15:00）每秒刷新，其余时段 5 秒。
 * 读取失败保留上次数据并给出错误，不把失败显示为空集。
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "@/api/client";
import { beijingSeconds } from "@/lib/format";

const AUCTION = [
  [9 * 3600 + 15 * 60, 9 * 3600 + 35 * 60],
  [14 * 3600 + 57 * 60, 15 * 3600],
] as const;

export function pollInterval(now: Date): number {
  const s = beijingSeconds(now);
  return AUCTION.some(([start, end]) => s >= start && s < end) ? 1000 : 5000;
}

export interface Poll<T> {
  data: T | undefined;
  error: ApiError | undefined;
  loading: boolean;
  refresh: () => void;
}

export function usePoll<T>(load: (signal: AbortSignal) => Promise<T>, deps: readonly unknown[]): Poll<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiError>();
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const loader = useRef(load);
  loader.current = load;

  const refresh = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const run = async () => {
      try {
        const value = await loader.current(controller.signal);
        setData(value);
        setError(undefined);
      } catch (e) {
        if (controller.signal.aborted) return;
        setError(e instanceof ApiError ? e : new ApiError(0, { code: "read_failed", message: "读取失败" }));
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          timer = setTimeout(run, pollInterval(new Date()));
        }
      }
    };
    run();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  return { data, error, loading, refresh };
}
