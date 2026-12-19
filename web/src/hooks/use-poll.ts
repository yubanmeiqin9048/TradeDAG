/**
 * 数据读取与 SSE 实时刷新 Hook。
 * - 声明 topics 的查询由 SSE 变更事件驱动重读，连接可用时不轮询；连接不可用或上次读取失败时以统一 5 秒间隔低频兜底，且标签页隐藏时暂停计时。
 * - 未声明 topics 的静态/不可变查询默认不轮询（仅挂载、依赖变化或手动 refresh 时读取），除非显式传入 polling: true。
 * - 区分首次挂载 `loading` 与后续重读 `refreshing`，且 `refresh()` 返回布尔 Promise 以驱动按钮手感反馈。
 * 读取失败保留上次数据并给出错误，不把失败显示为空集。
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "@/api/client";
import type { ChangeTopic } from "@/api/events";

import { useLive } from "./use-live";

/** SSE 不可用或请求失败时的统一兜底重试间隔（毫秒）。 */
export const FALLBACK_POLL_MS = 5000;

export interface PollOptions {
  /** 关闭时不读取数据、不订阅变更；重新启用时立即读取。 */
  enabled?: boolean;
  /** 当前 GET 成功并被接受时调用。 */
  onRead?: () => void;
  /**
   * 是否允许定时兜底轮询。未显式设置时：声明了 topics 的查询在断线/失败时启用兜底，未声明 topics 的静态查询默认关闭。
   */
  polling?: boolean;
  /**
   * 订阅的变更主题。SSE 连接可用时本查询停止周期轮询，只在这些主题变更或断线重连时重读；
   * 连接不可用时按 FALLBACK_POLL_MS 低频兜底。
   */
  topics?: readonly ChangeTopic[];
}

export interface Poll<T> {
  data: T | undefined;
  error: ApiError | undefined;
  loading: boolean;
  /** 首次加载完成后，后台或手动重读在途时为 true。 */
  refreshing: boolean;
  /** 立即触发一次重读（同步无返回值，可直接用作事件回调）。 */
  refresh: () => void;
  /** 立即触发一次重读并返回本次（或合并后的补读）是否读取成功。 */
  reload: () => Promise<boolean>;
  /** 推进请求纪元，使此前尚未返回的旧 GET 在到达时被丢弃。 */
  invalidate: () => void;
  /** 推进请求纪元并立即写入最新响应，避免迟到的旧 GET 覆盖已提交变更。 */
  commit: (next: T | ((prev: T | undefined) => T | undefined)) => void;
}

interface PollControl<T> {
  /** 立即重读；请求在途时合并为一次补读，不中断当前请求。 */
  wake: () => Promise<boolean>;
  /** 推进请求纪元并解除旧在途请求的排队阻挡。 */
  invalidate: () => void;
  /** 更新请求代次并写入最新状态。 */
  commit: (next: T | ((prev: T | undefined) => T | undefined)) => void;
  /** SSE 变为可用：上次失败则立即补读，否则取消已排期的兜底定时器。 */
  onConnected: () => void;
  /** 页面可见性变化：隐藏时暂停兜底定时器，回到可见且离线/失败时立即补读。 */
  onVisibilityChange: () => void;
}

function isHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

function sameDependencies(previous: readonly unknown[], next: readonly unknown[]): boolean {
  return previous.length === next.length && next.every((value, index) => Object.is(value, previous[index]));
}

export function usePoll<T>(
  load: (signal: AbortSignal) => Promise<T>,
  deps: readonly unknown[],
  options?: PollOptions,
): Poll<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiError>();
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const loader = useRef(load);
  loader.current = load;
  const onRead = useRef(options?.onRead);
  onRead.current = options?.onRead;

  const live = useLive();
  const subscribe = live.subscribe;
  const isLiveConnected = useRef(live.isConnected);
  isLiveConnected.current = live.isConnected;
  const enabled = options?.enabled ?? true;
  const topics = options?.topics;
  const topicsKey = topics?.join(",") ?? "";
  const subscribed = enabled && topicsKey !== "";
  const topicsRef = useRef(topics);
  topicsRef.current = topics;
  const subscribedRef = useRef(subscribed);
  subscribedRef.current = subscribed;
  const dependencyState = useRef({ deps, version: 0 });
  if (!sameDependencies(dependencyState.current.deps, deps)) {
    dependencyState.current = { deps, version: dependencyState.current.version + 1 };
  }
  const dependenciesVersion = dependencyState.current.version;

  const polling = useRef(options?.polling ?? subscribed);
  polling.current = options?.polling ?? subscribed;

  const control = useRef<PollControl<T> | undefined>(undefined);

  const reload = useCallback(() => control.current?.wake() ?? Promise.resolve(false), []);
  const refresh = useCallback(() => {
    void control.current?.wake();
  }, []);
  const invalidate = useCallback(() => control.current?.invalidate(), []);
  const commit = useCallback(
    (next: T | ((prev: T | undefined) => T | undefined)) => control.current?.commit(next),
    [],
  );

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    let stopped = false;
    let initial = true;
    let running = false;
    let queued = false;
    let failed = false;
    let epoch = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let activeWaiters: ((ok: boolean) => void)[] = [];
    let queuedWaiters: ((ok: boolean) => void)[] = [];

    function flushWaiters(list: ((ok: boolean) => void)[], ok: boolean) {
      for (const resolve of list) resolve(ok);
    }

    function clearTimer() {
      clearTimeout(timer);
      timer = undefined;
    }

    function schedule() {
      clearTimer();
      if (stopped || !polling.current || isHidden()) return;
      if (!failed && subscribedRef.current && isLiveConnected.current()) return;
      timer = setTimeout(() => void request(), FALLBACK_POLL_MS);
    }

    async function request(): Promise<boolean> {
      if (stopped) return false;
      clearTimer();
      if (running) {
        queued = true;
        return new Promise<boolean>((resolve) => {
          queuedWaiters.push(resolve);
        });
      }
      const token = ++epoch;
      running = true;
      if (!initial) setRefreshing(true);
      const waiters = queuedWaiters;
      queuedWaiters = [];
      activeWaiters = waiters;

      let ok = false;
      try {
        const value = await loader.current(controller.signal);
        if (stopped || token !== epoch) {
          flushWaiters(waiters, false);
          return false;
        }
        failed = false;
        ok = true;
        setData(value);
        setError(undefined);
        onRead.current?.();
      } catch (e) {
        if (stopped || token !== epoch) {
          flushWaiters(waiters, false);
          return false;
        }
        failed = true;
        ok = false;
        if (!controller.signal.aborted) {
          setError(e instanceof ApiError ? e : new ApiError(0, { code: "read_failed", message: "读取失败" }));
        }
      } finally {
        if (token === epoch) {
          running = false;
          initial = false;
          flushWaiters(waiters, ok);
          activeWaiters = [];
          if (!stopped) {
            setLoading(false);
            if (queued) {
              queued = false;
              void request();
            } else {
              setRefreshing(false);
              schedule();
            }
          }
        }
      }
      return ok;
    }

    control.current = {
      wake: () => request(),
      invalidate: () => {
        epoch += 1;
        running = false;
        queued = false;
        flushWaiters(activeWaiters, false);
        flushWaiters(queuedWaiters, false);
        activeWaiters = [];
        queuedWaiters = [];
        if (!stopped) setRefreshing(false);
        schedule();
      },
      commit: (next) => {
        epoch += 1;
        running = false;
        queued = false;
        failed = false;
        initial = false;
        flushWaiters(activeWaiters, true);
        flushWaiters(queuedWaiters, true);
        activeWaiters = [];
        queuedWaiters = [];
        clearTimer();
        if (!stopped) {
          setData(next);
          setError(undefined);
          setLoading(false);
          setRefreshing(false);
        }
      },
      onConnected: () => {
        if (failed) {
          void request();
        } else {
          clearTimer();
        }
      },
      onVisibilityChange: () => {
        if (isHidden()) {
          clearTimer();
        } else if (polling.current && (failed || !subscribedRef.current || !isLiveConnected.current())) {
          void request();
        }
      },
    };

    const handleVisibility = () => control.current?.onVisibilityChange();
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", handleVisibility);
    }

    void request();
    return () => {
      stopped = true;
      controller.abort();
      clearTimer();
      flushWaiters(activeWaiters, false);
      flushWaiters(queuedWaiters, false);
      activeWaiters = [];
      queuedWaiters = [];
      control.current = undefined;
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", handleVisibility);
      }
    };
  }, [enabled, dependenciesVersion]);

  useEffect(() => {
    if (!subscribed) return;
    const requested = topicsRef.current;
    if (!requested?.length) return;
    return subscribe(requested, () => void control.current?.wake());
  }, [subscribe, subscribed, topicsKey]);

  const wasConnected = useRef(live.connected);
  useEffect(() => {
    if (!subscribed) {
      wasConnected.current = live.connected;
      return;
    }
    if (live.connected) {
      control.current?.onConnected();
    } else if (wasConnected.current !== live.connected) {
      void control.current?.wake();
    }
    wasConnected.current = live.connected;
  }, [live.connected, subscribed]);

  return { data, error, loading, refreshing, refresh, reload, invalidate, commit };
}
