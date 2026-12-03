/**
 * 周期读取。竞价与开盘前后（北京时间 09:15–09:35、14:57–15:00）每秒刷新，其余时段 5 秒。
 * 订阅变更主题后，事件连接可用时停止轮询，由连接建立/恢复或对应主题的 change 事件触发重读；
 * 连接不可用时保持原有节奏。读取失败保留上次数据并给出错误，不把失败显示为空集。
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "@/api/client";
import type { ChangeTopic } from "@/api/events";
import { beijingSeconds } from "@/lib/format";

import { useLive } from "./use-live";

const AUCTION = [
  [9 * 3600 + 15 * 60, 9 * 3600 + 35 * 60],
  [14 * 3600 + 57 * 60, 15 * 3600],
] as const;

export function pollInterval(now: Date): number {
  const s = beijingSeconds(now);
  return AUCTION.some(([start, end]) => s >= start && s < end) ? 1000 : 5000;
}

export interface PollOptions {
  /** 设为 false 时不安排定时请求；首次读取、显式刷新和已订阅的实时事件仍会触发读取。 */
  polling?: boolean;
  /**
   * 订阅的变更主题。SSE 连接可用时本查询停止周期轮询，只在这些主题变更或连接恢复时重读；
   * 连接不可用时按原有节奏轮询。未列出的主题不会触发刷新。
   */
  topics?: readonly ChangeTopic[];
}

export interface Poll<T> {
  data: T | undefined;
  error: ApiError | undefined;
  loading: boolean;
  refresh: () => void;
}

interface PollControl {
  /** 立即重读；请求在途时合并为一次补读，不中断当前请求。 */
  wake: () => void;
  /** 暂停已排期的轮询，用于事件连接变为可用。 */
  pause: () => void;
}

export function usePoll<T>(
  load: (signal: AbortSignal) => Promise<T>,
  deps: readonly unknown[],
  options?: PollOptions,
): Poll<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiError>();
  const [loading, setLoading] = useState(true);
  const loader = useRef(load);
  loader.current = load;
  const polling = useRef(options?.polling !== false);
  polling.current = options?.polling !== false;

  const live = useLive();
  const subscribe = live.subscribe;
  const topics = options?.topics;
  const topicsKey = topics?.join(",") ?? "";
  const subscribed = topicsKey !== "";
  const topicsRef = useRef(topics);
  topicsRef.current = topics;
  const subscribedRef = useRef(subscribed);
  subscribedRef.current = subscribed;

  const control = useRef<PollControl | undefined>(undefined);

  const refresh = useCallback(() => control.current?.wake(), []);

  useEffect(() => {
    const controller = new AbortController();
    let stopped = false;
    let running = false;
    let queued = false;
    let failed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    function clearTimer() {
      clearTimeout(timer);
      timer = undefined;
    }

    function schedule() {
      clearTimer();
      if (stopped || !polling.current) return;
      // SSE 只通知变化，不重发上次通知；重读失败时仍需重试，避免旧数据一直留在页面。
      if (!failed && subscribedRef.current && live.isConnected()) return;
      timer = setTimeout(request, pollInterval(new Date()));
    }

    async function request() {
      if (stopped) return;
      clearTimer();
      if (running) {
        queued = true;
        return;
      }
      running = true;
      try {
        const value = await loader.current(controller.signal);
        failed = false;
        if (!stopped) {
          setData(value);
          setError(undefined);
        }
      } catch (e) {
        failed = true;
        if (!stopped && !controller.signal.aborted) {
          setError(e instanceof ApiError ? e : new ApiError(0, { code: "read_failed", message: "读取失败" }));
        }
      } finally {
        running = false;
        if (!stopped) {
          setLoading(false);
          if (queued) {
            queued = false;
            void request();
          } else {
            schedule();
          }
        }
      }
    }

    control.current = {
      wake: () => void request(),
      pause: () => {
        if (!failed) clearTimer();
      },
    };

    void request();
    return () => {
      stopped = true;
      controller.abort();
      clearTimer();
      control.current = undefined;
    };
    // 只在业务依赖变化时重建请求；变更与连接状态通过订阅/ref 驱动，避免中断在途请求。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  // 主题变更只通知相关查询；连接建立/恢复由 Provider 统一补读，不在此重复注册。
  useEffect(() => {
    if (!subscribed) return;
    const requested = topicsRef.current;
    if (!requested?.length) return;
    return subscribe(requested, () => control.current?.wake());
  }, [subscribe, subscribed, topicsKey]);

  // 连接状态只影响轮询调度：可用时停表，断开时补读一次并恢复原有节奏。
  const wasConnected = useRef(live.connected);
  useEffect(() => {
    if (!subscribed) {
      wasConnected.current = live.connected;
      return;
    }
    if (live.connected) {
      // 连接可用时不轮询；订阅关系后建立时也清掉已排期的定时器。
      control.current?.pause();
    } else if (wasConnected.current !== live.connected) {
      // 断线时立即补读一次，随后由请求结束时按原节奏继续轮询。
      control.current?.wake();
    }
    wasConnected.current = live.connected;
  }, [live.connected, subscribed]);

  return { data, error, loading, refresh };
}
