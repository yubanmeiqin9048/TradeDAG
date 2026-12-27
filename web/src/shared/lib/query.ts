/**
 * 工作台 TanStack Query 基础设施：
 * - 统一创建 QueryClient，默认错误类型为 ApiError，并通过 query meta 声明 SSE 变更主题与断线兜底策略；
 * - 由挂载在 QueryClient 上的协调器集中处理 SSE 变更失效、在途变更合并补读、断线/失败 5 秒兜底及页面隐藏暂停，
 *   避免各组件重复管理定时器、事件监听与跨组件状态同步。
 */
import {
  isCancelledError,
  QueryClient,
  type Query,
  type QueryFunction,
  type QueryKey,
  type UseQueryOptions,
} from "@tanstack/react-query";

import { ApiError } from "@/shared/api/client";
import type { ChangeTopic } from "@/shared/api/events";

/** SSE 不可用或请求失败时的统一兜底重试间隔（毫秒）。 */
export const FALLBACK_POLL_MS = 5000;

export interface WorkbenchQueryMeta extends Record<string, unknown> {
  /** 订阅的服务端 SSE 变更主题。声明了 topics 时，SSE 正常连接不轮询，断线/失败时按 FALLBACK_POLL_MS 兜底。 */
  topics?: readonly ChangeTopic[];
  /** 是否允许断线/失败时按 FALLBACK_POLL_MS 兜底轮询；未显式设置时与是否声明 topics 一致。 */
  fallbackPoll?: boolean;
}

declare module "@tanstack/react-query" {
  interface Register {
    defaultError: ApiError;
    queryMeta: WorkbenchQueryMeta;
  }
}

export function normalizeApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  return new ApiError(0, { code: "read_failed", message: "读取失败" });
}

function isAbortLike(error: unknown): boolean {
  if (isCancelledError(error)) return true;
  return error instanceof DOMException && error.name === "AbortError";
}

/** 包装读取函数：透传取消异常，将非 ApiError 的读取异常统一归口为 ApiError(read_failed)。 */
export function apiQueryFn<TData, TQueryKey extends QueryKey = QueryKey>(
  load: (signal: AbortSignal) => Promise<TData>,
): QueryFunction<TData, TQueryKey> {
  return async ({ signal }) => {
    try {
      return await load(signal);
    } catch (error) {
      if (isAbortLike(error)) throw error;
      throw normalizeApiError(error);
    }
  };
}

function isHidden(): boolean {
  return typeof document !== "undefined" && document.visibilityState === "hidden";
}

type AnyWorkbenchQuery = Query<unknown, ApiError, unknown, QueryKey>;

function queryTopics(query: AnyWorkbenchQuery): readonly ChangeTopic[] {
  const meta = query.meta as WorkbenchQueryMeta | undefined;
  return meta?.topics ?? [];
}

function allowsFallbackPoll(query: AnyWorkbenchQuery): boolean {
  const meta = query.meta as WorkbenchQueryMeta | undefined;
  if (meta?.fallbackPoll !== undefined) return meta.fallbackPoll;
  return (meta?.topics?.length ?? 0) > 0;
}

function matchesTopics(
  subscribed: readonly ChangeTopic[],
  incoming: readonly ChangeTopic[] | "all",
): boolean {
  if (!subscribed.length) return false;
  if (incoming === "all") return true;
  return subscribed.some((topic) => incoming.includes(topic));
}

export interface LiveQueryCoordinator {
  /** SSE 首次连接或断线重连后调用。 */
  onConnected: (reconnected: boolean) => void;
  /** SSE 断开时调用。 */
  onDisconnected: () => void;
  /** SSE 收到主题变更或用户主动要求全量重连补读时调用。 */
  onChange: (topics: readonly ChangeTopic[] | "all") => void;
  /** LiveProvider 卸载时复位连接状态（恢复离线兜底模式）。 */
  detach: () => void;
}

const coordinators = new WeakMap<QueryClient, LiveQueryCoordinator>();

function attachLiveCoordinator(queryClient: QueryClient): LiveQueryCoordinator {
  let liveConnected = false;
  let visibilityAttached = false;
  const timers = new Map<string, ReturnType<typeof setTimeout>>();
  const dirtyHashes = new Set<string>();

  function clearTimer(hash: string) {
    const timer = timers.get(hash);
    if (timer !== undefined) {
      clearTimeout(timer);
      timers.delete(hash);
    }
  }

  function clearAllTimers() {
    for (const timer of timers.values()) clearTimeout(timer);
    timers.clear();
  }

  function shouldWatchVisibility(): boolean {
    return queryClient
      .getQueryCache()
      .getAll()
      .some((q) => q.isActive() && allowsFallbackPoll(q));
  }

  function syncVisibilityListener() {
    if (typeof document === "undefined") return;
    const needed = shouldWatchVisibility();
    if (needed && !visibilityAttached) {
      document.addEventListener("visibilitychange", onVisibilityChange);
      visibilityAttached = true;
    } else if (!needed && visibilityAttached) {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      visibilityAttached = false;
    }
  }

  function refetchQuery(query: AnyWorkbenchQuery) {
    clearTimer(query.queryHash);
    if (!query.isActive()) return;
    void queryClient.refetchQueries({ queryKey: query.queryKey, exact: true, type: "active" });
  }

  function needsFallback(query: AnyWorkbenchQuery): boolean {
    if (!query.isActive() || !allowsFallbackPoll(query)) return false;
    const hasTopics = queryTopics(query).length > 0;
    if (query.state.status === "error") return true;
    return !hasTopics || !liveConnected;
  }

  function syncTimer(query: AnyWorkbenchQuery) {
    if (
      !needsFallback(query) ||
      isHidden() ||
      query.state.fetchStatus !== "idle" ||
      dirtyHashes.has(query.queryHash)
    ) {
      clearTimer(query.queryHash);
      return;
    }
    if (timers.has(query.queryHash)) return;
    const hash = query.queryHash;
    const timer = setTimeout(() => {
      timers.delete(hash);
      const latest = queryClient.getQueryCache().get(hash);
      if (!latest || !needsFallback(latest) || isHidden()) return;
      if (latest.state.fetchStatus === "fetching") {
        dirtyHashes.add(hash);
        return;
      }
      refetchQuery(latest);
    }, FALLBACK_POLL_MS);
    timers.set(hash, timer);
  }

  function invalidateAndRefresh(query: AnyWorkbenchQuery) {
    query.invalidate();
    if (!query.isActive()) {
      clearTimer(query.queryHash);
      return;
    }
    if (query.state.fetchStatus === "fetching") {
      dirtyHashes.add(query.queryHash);
      return;
    }
    refetchQuery(query);
  }

  function onVisibilityChange() {
    if (isHidden()) {
      clearAllTimers();
      return;
    }
    for (const query of queryClient.getQueryCache().getAll()) {
      if (!needsFallback(query)) continue;
      if (query.state.fetchStatus === "fetching") {
        dirtyHashes.add(query.queryHash);
      } else {
        refetchQuery(query);
      }
    }
  }

  queryClient.getQueryCache().subscribe((event) => {
    const { query } = event;
    if (event.type === "removed") {
      clearTimer(query.queryHash);
      dirtyHashes.delete(query.queryHash);
      syncVisibilityListener();
      return;
    }
    if (event.type === "observerAdded" || event.type === "observerRemoved" || event.type === "observerOptionsUpdated") {
      if (!query.isActive()) {
        clearTimer(query.queryHash);
        dirtyHashes.delete(query.queryHash);
      } else {
        syncTimer(query);
      }
      syncVisibilityListener();
      return;
    }
    if (event.type === "updated") {
      if (query.state.fetchStatus === "idle") {
        if (dirtyHashes.delete(query.queryHash)) {
          if (query.isActive()) {
            refetchQuery(query);
          }
        } else {
          syncTimer(query);
        }
      } else {
        clearTimer(query.queryHash);
      }
    }
  });

  const coordinator: LiveQueryCoordinator = {
    onConnected(reconnected: boolean) {
      liveConnected = true;
      for (const query of queryClient.getQueryCache().getAll()) {
        const topics = queryTopics(query);
        if (!topics.length) continue;
        if (reconnected) {
          invalidateAndRefresh(query);
        } else if (query.isActive() && query.state.status === "error") {
          if (query.state.fetchStatus === "fetching") {
            dirtyHashes.add(query.queryHash);
          } else {
            refetchQuery(query);
          }
        } else {
          syncTimer(query);
        }
      }
    },
    onDisconnected() {
      const wasConnected = liveConnected;
      liveConnected = false;
      for (const query of queryClient.getQueryCache().getAll()) {
        const topics = queryTopics(query);
        if (!topics.length) continue;
        if (wasConnected && query.isActive()) {
          if (query.state.fetchStatus === "fetching") {
            dirtyHashes.add(query.queryHash);
          } else {
            refetchQuery(query);
          }
        } else {
          syncTimer(query);
        }
      }
    },
    onChange(topics: readonly ChangeTopic[] | "all") {
      for (const query of queryClient.getQueryCache().getAll()) {
        if (!matchesTopics(queryTopics(query), topics)) continue;
        invalidateAndRefresh(query);
      }
    },
    detach() {
      liveConnected = false;
      for (const query of queryClient.getQueryCache().getAll()) {
        syncTimer(query);
      }
    },
  };

  coordinators.set(queryClient, coordinator);
  return coordinator;
}

/** 读取挂在 QueryClient 上的 SSE 协调器（若外部直接 new QueryClient 则按需补挂）。 */
export function getLiveQueryCoordinator(queryClient: QueryClient): LiveQueryCoordinator {
  return coordinators.get(queryClient) ?? attachLiveCoordinator(queryClient);
}

/** 创建带工作台默认策略的 QueryClient 实例（每个测试可独立创建，彻底隔离缓存与定时器）。 */
export function createWorkbenchQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
        staleTime: 0,
      },
    },
  });
  attachLiveCoordinator(client);
  return client;
}

/**
 * 废弃指定查询的在途 GET 并立即写入最新响应，防止迟到的旧 GET 覆盖刚提交的写操作结果。
 * `cancelQueries` 在 `onCancel` 内同步中止旧请求并将 fetchStatus 置回 idle，随后立即写入新数据。
 */
export function commitQueryData<T>(
  queryClient: QueryClient,
  queryKey: QueryKey,
  updater: T | ((prev: T | undefined) => T | undefined),
): void {
  void queryClient.cancelQueries({ queryKey, exact: true });
  queryClient.setQueryData<T>(queryKey, updater);
}

/** 废弃指定查询的在途 GET，并由协调器按当前离线/在线状态重新安排兜底。 */
export function cancelInFlightQuery(queryClient: QueryClient, queryKey: QueryKey): void {
  void queryClient.cancelQueries({ queryKey, exact: true });
}

type Refetchable = { refetch: () => Promise<{ isError: boolean }> } | false | null | undefined;

/** 并行重读一组查询并返回是否全部成功（供 RefreshButton 手感反馈使用）；falsy 项自动跳过。 */
export async function refetchAll(...queries: Refetchable[]): Promise<boolean> {
  const active = queries.filter((q): q is { refetch: () => Promise<{ isError: boolean }> } => Boolean(q));
  if (active.length === 0) return false;
  const results = await Promise.all(active.map((q) => q.refetch()));
  return results.every((r) => !r.isError);
}

/** 辅助构造带标准 ApiError 归一化与 SSE meta 的 Query 选项。 */
export function workbenchQueryOptions<
  TData,
  TQueryKey extends QueryKey = QueryKey,
>(
  options: Omit<UseQueryOptions<TData, ApiError, TData, TQueryKey>, "queryFn"> & {
    queryFn: (signal: AbortSignal) => Promise<TData>;
    topics?: readonly ChangeTopic[];
    fallbackPoll?: boolean;
  },
): UseQueryOptions<TData, ApiError, TData, TQueryKey> {
  const { queryFn, topics, fallbackPoll, meta, ...rest } = options;
  const mergedMeta: WorkbenchQueryMeta | undefined =
    topics !== undefined || fallbackPoll !== undefined || meta !== undefined
      ? { ...meta, ...(topics !== undefined ? { topics } : {}), ...(fallbackPoll !== undefined ? { fallbackPoll } : {}) }
      : undefined;
  return {
    ...rest,
    queryFn: apiQueryFn<TData, TQueryKey>(queryFn),
    ...(mergedMeta ? { meta: mergedMeta } : {}),
  };
}
