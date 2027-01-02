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

export const FALLBACK_POLL_MS = 5000;

export interface WorkbenchQueryMeta extends Record<string, unknown> {
  topics?: readonly ChangeTopic[];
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

function isRecoverableQueryError(error: ApiError | null): boolean {
  if (!error) return false;
  return error.status === 0 || error.status >= 500;
}

export interface LiveQueryCoordinator {
  onConnected: (reconnected: boolean) => void;
  onDisconnected: () => void;
  onChange: (topics: readonly ChangeTopic[] | "all") => void;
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
    if (query.state.status === "error" && isRecoverableQueryError(query.state.error)) return true;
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
        } else if (
          query.isActive() &&
          query.state.status === "error" &&
          isRecoverableQueryError(query.state.error)
        ) {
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

export function getLiveQueryCoordinator(queryClient: QueryClient): LiveQueryCoordinator {
  return coordinators.get(queryClient) ?? attachLiveCoordinator(queryClient);
}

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

export function cancelInFlightQuery(queryClient: QueryClient, queryKey: QueryKey): void {
  void queryClient.cancelQueries({ queryKey, exact: true });
}

type Refetchable = { refetch: () => Promise<{ isError: boolean }> } | false | null | undefined;

export async function refetchAll(...queries: Refetchable[]): Promise<boolean> {
  const active = queries.filter((q): q is { refetch: () => Promise<{ isError: boolean }> } => Boolean(q));
  if (active.length === 0) return false;
  const results = await Promise.all(active.map((q) => q.refetch()));
  return results.every((r) => !r.isError);
}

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
