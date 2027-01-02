import { QueryClientProvider, useQuery, type QueryClient } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ApiError } from "@/shared/api/client";
import { statusQueryOptions } from "@/shared/api/queries";
import { api, type ServiceStatus } from "@/shared/api/resources";
import { LiveProvider } from "@/shared/hooks/use-live";
import { FakeEventSource, fakeEventSource } from "@/test/event-source";

import {
  cancelInFlightQuery,
  commitQueryData,
  createWorkbenchQueryClient,
  FALLBACK_POLL_MS,
  refetchAll,
  workbenchQueryOptions,
} from "./query";

function createWrapper(queryClient: QueryClient = createWorkbenchQueryClient()) {
  return {
    queryClient,
    wrapper({ children }: { children: ReactNode }) {
      return (
        <QueryClientProvider client={queryClient}>
          <LiveProvider source={fakeEventSource}>{children}</LiveProvider>
        </QueryClientProvider>
      );
    },
  };
}

beforeEach(() => {
  FakeEventSource.instances.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("首次连接不触发重复首查，连接可用时停止轮询，只按订阅主题变化刷新", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => 1);
  const { wrapper } = createWrapper();
  const { result } = renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "plans"],
          queryFn: load,
          topics: ["plans"],
        }),
      ),
    { wrapper },
  );
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  const source = FakeEventSource.instances[0]!;
  act(() => source.emit("open"));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => vi.advanceTimersByTime(20000));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => source.emit("change", '["orders"]'));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => source.emit("change", '["plans"]'));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);
  expect(result.current.data).toBe(1);
});

it("暂停的查询不读取也不响应变更，启用后立即读取并跟随变更", async () => {
  const load = vi.fn(async () => 1);
  const { wrapper } = createWrapper();
  const { result, rerender } = renderHook(
    ({ enabled }) =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "paused-orders"],
          queryFn: load,
          enabled,
          topics: ["orders"],
        }),
      ),
    { wrapper, initialProps: { enabled: false } },
  );
  const source = FakeEventSource.instances[0]!;
  await act(async () => source.emit("open"));
  await act(async () => source.emit("change", '["orders"]'));
  expect(load).not.toHaveBeenCalled();

  rerender({ enabled: true });
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);
  expect(result.current.data).toBe(1);

  await act(async () => source.emit("change", '["orders"]'));
  expect(load).toHaveBeenCalledTimes(2);

  rerender({ enabled: false });
  await act(async () => source.emit("change", '["orders"]'));
  expect(load).toHaveBeenCalledTimes(2);
});

it("未声明 topics 的静态查询默认不轮询", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => "static");
  const { wrapper } = createWrapper();
  const { result } = renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "static"],
          queryFn: load,
        }),
      ),
    { wrapper },
  );
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);
  expect(result.current.data).toBe("static");

  act(() => vi.advanceTimersByTime(30000));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  await act(async () => {
    await result.current.refetch();
  });
  expect(load).toHaveBeenCalledTimes(2);
});

it("连接不可用时以统一 5 秒间隔兜底，页面隐藏时暂停且回到可见后补读", async () => {
  vi.useFakeTimers();
  let visibility: DocumentVisibilityState = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);

  const load = vi.fn(async () => 1);
  const { wrapper } = createWrapper();
  renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "offline-fallback"],
          queryFn: load,
          topics: ["plans"],
        }),
      ),
    { wrapper },
  );
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => vi.advanceTimersByTime(FALLBACK_POLL_MS - 1));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => vi.advanceTimersByTime(1));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);

  visibility = "hidden";
  act(() => document.dispatchEvent(new Event("visibilitychange")));
  act(() => vi.advanceTimersByTime(20000));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);

  visibility = "visible";
  act(() => document.dispatchEvent(new Event("visibilitychange")));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(3);
});

it("取消在途请求后重新安排断线兜底，迟到旧响应不会覆盖补读或 commitQueryData 结果", async () => {
  vi.useFakeTimers();
  const pending: Array<(value: number) => void> = [];
  const load = vi
    .fn()
    .mockReturnValueOnce(new Promise<number>((resolve) => pending.push(resolve)))
    .mockResolvedValue(2);
  const key = ["test", "cancel-race"] as const;
  const { queryClient, wrapper } = createWrapper();
  const { result } = renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: key,
          queryFn: load,
          topics: ["plans"],
        }),
      ),
    { wrapper },
  );

  act(() => cancelInFlightQuery(queryClient, key));
  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS - 1));
  expect(load).toHaveBeenCalledTimes(1);

  await act(async () => vi.advanceTimersByTime(1));
  expect(load).toHaveBeenCalledTimes(2);
  expect(result.current.data).toBe(2);

  await act(async () => pending[0]!(1));
  expect(result.current.data).toBe(2);

  act(() => commitQueryData<number>(queryClient, key, 99));
  expect(result.current.data).toBe(99);
});

it("首查失败后 SSE 首次连上时立即补读恢复", async () => {
  const load = vi.fn().mockRejectedValueOnce(new Error("启动中")).mockResolvedValue(42);
  const { wrapper } = createWrapper();
  const { result } = renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "recover-on-open"],
          queryFn: load,
          topics: ["plans"],
        }),
      ),
    { wrapper },
  );
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);
  expect(result.current.data).toBeUndefined();
  expect(result.current.error?.problem.code).toBe("read_failed");

  const source = FakeEventSource.instances[0]!;
  await act(async () => {
    source.emit("open");
  });
  expect(load).toHaveBeenCalledTimes(2);
  expect(result.current.data).toBe(42);
  expect(result.current.error).toBeNull();
});

it("断线时立即补读并继续 5 秒兜底，恢复连接后再次补读并停表", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => 1);
  const { wrapper } = createWrapper();
  renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "disconnect-reconnect"],
          queryFn: load,
          topics: ["plans"],
        }),
      ),
    { wrapper },
  );
  await act(async () => {});
  const source = FakeEventSource.instances[0]!;

  act(() => source.emit("open"));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => source.emit("error"));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);

  act(() => vi.advanceTimersByTime(FALLBACK_POLL_MS));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(3);

  act(() => source.emit("open"));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(4);

  act(() => vi.advanceTimersByTime(20000));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(4);
});

it("请求在途时合并多次变更，完成后只补读一次", async () => {
  const pending: Array<(value: number) => void> = [];
  const load = vi.fn(() => new Promise<number>((resolve) => pending.push(resolve)));
  const { wrapper } = createWrapper();
  renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "coalesce-inflight"],
          queryFn: load,
          topics: ["plans"],
        }),
      ),
    { wrapper },
  );
  const source = FakeEventSource.instances[0]!;
  expect(load).toHaveBeenCalledTimes(1);

  act(() => source.emit("open"));
  act(() => source.emit("change", '["plans"]'));
  act(() => source.emit("change", '["plans"]'));
  expect(load).toHaveBeenCalledTimes(1);

  await act(async () => {
    pending[0]!(1);
    await Promise.resolve();
  });
  expect(load).toHaveBeenCalledTimes(2);

  await act(async () => {
    pending[1]!(2);
    await Promise.resolve();
  });
  expect(load).toHaveBeenCalledTimes(2);
});

it("事件触发的查询失败后自动 5 秒补读，成功后恢复仅按事件刷新", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => 1);
  const { wrapper } = createWrapper();
  const { result } = renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "retry-after-event-error"],
          queryFn: load,
          topics: ["plans"],
        }),
      ),
    { wrapper },
  );
  await act(async () => {});
  const source = FakeEventSource.instances[0]!;
  await act(async () => source.emit("open"));
  load.mockRejectedValueOnce(new Error("暂时读取失败"));
  await act(async () => source.emit("change", '["plans"]'));
  expect(result.current.error?.problem.code).toBe("read_failed");
  expect(load).toHaveBeenCalledTimes(2);

  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS));
  expect(load).toHaveBeenCalledTimes(3);
  expect(result.current.error).toBeNull();
  await act(async () => vi.advanceTimersByTime(20000));
  expect(load).toHaveBeenCalledTimes(3);
});

it("queryKey 变化中止旧在途请求并立即读取新键", () => {
  const signals: AbortSignal[] = [];
  const load = (signal: AbortSignal) => {
    signals.push(signal);
    return new Promise<number>(() => {});
  };
  const { wrapper } = createWrapper();
  const { rerender } = renderHook(
    ({ id }: { id: number }) =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "abort-on-key", id],
          queryFn: load,
          topics: ["plans"],
        }),
      ),
    { wrapper, initialProps: { id: 1 } },
  );
  expect(signals).toHaveLength(1);

  rerender({ id: 2 });
  expect(signals[0]!.aborted).toBe(true);
  expect(signals).toHaveLength(2);
  expect(signals[1]!.aborted).toBe(false);
});

it("区分首次 isPending 与后续 isRefetching，且 refetchAll 返回布尔结果并跳过 falsy 项", async () => {
  const resolvers: Array<(v: number) => void> = [];
  const load = vi.fn(() => new Promise<number>((resolve) => resolvers.push(resolve)));
  const { wrapper } = createWrapper();
  const { result } = renderHook(
    () =>
      useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "refetch-all"],
          queryFn: load,
        }),
      ),
    { wrapper },
  );

  expect(result.current.isPending).toBe(true);
  expect(result.current.isRefetching).toBe(false);

  await act(async () => {
    resolvers[0]!(10);
    await Promise.resolve();
  });
  expect(result.current.isPending).toBe(false);
  expect(result.current.isRefetching).toBe(false);
  expect(result.current.data).toBe(10);

  let outcome: Promise<boolean> | undefined;
  act(() => {
    outcome = refetchAll(result.current, false, undefined);
  });
  expect(result.current.isPending).toBe(false);
  expect(result.current.isRefetching).toBe(true);

  await act(async () => {
    resolvers[1]!(20);
    await Promise.resolve();
  });
  expect(await outcome).toBe(true);
  expect(result.current.isRefetching).toBe(false);
  expect(result.current.data).toBe(20);
});

it("多组件订阅相同 statusQueryOptions 共享缓存并自动去重，无需额外 StatusProvider", async () => {
  const statuses: ServiceStatus[] = [
    { service: "scheduler", state: "idle", reason: null, checked_at: "2026-12-21T09:00:00Z", plugin_state: null },
  ];
  const spy = vi.spyOn(api, "status").mockResolvedValue(statuses);
  const { wrapper } = createWrapper();

  const { result } = renderHook(
    () => ({
      first: useQuery(statusQueryOptions()),
      second: useQuery(statusQueryOptions()),
    }),
    { wrapper },
  );
  await act(async () => {});

  expect(spy).toHaveBeenCalledTimes(1);
  expect(result.current.first.data).toEqual(statuses);
  expect(result.current.second.data).toEqual(statuses);
});

it("SSE 已连接时，4xx 确定性错误不触发 5 秒轮询重试，5xx 可恢复错误仍按 5 秒重试", async () => {
  vi.useFakeTimers();
  const loadNotFound = vi.fn(async () => {
    throw new ApiError(404, { code: "not_found", message: "记录不存在" });
  });
  const loadServerError = vi.fn(async () => {
    throw new ApiError(503, { code: "read_failed", message: "数据库读取失败" });
  });
  const { wrapper } = createWrapper();

  renderHook(
    () => ({
      notFound: useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "404-no-poll"],
          queryFn: loadNotFound,
          topics: ["account"],
        }),
      ),
      serverError: useQuery(
        workbenchQueryOptions({
          queryKey: ["test", "503-poll"],
          queryFn: loadServerError,
          topics: ["account"],
        }),
      ),
    }),
    { wrapper },
  );
  await act(async () => {});
  expect(loadNotFound).toHaveBeenCalledTimes(1);
  expect(loadServerError).toHaveBeenCalledTimes(1);

  const source = FakeEventSource.instances[0]!;
  await act(async () => source.emit("open"));
  expect(loadNotFound).toHaveBeenCalledTimes(1);
  expect(loadServerError).toHaveBeenCalledTimes(2);

  await act(async () => {
    await vi.advanceTimersByTimeAsync(FALLBACK_POLL_MS);
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(FALLBACK_POLL_MS);
  });
  expect(loadNotFound).toHaveBeenCalledTimes(1);
  expect(loadServerError).toHaveBeenCalledTimes(4);

  await act(async () => source.emit("change", '["account"]'));
  expect(loadNotFound).toHaveBeenCalledTimes(2);
});
