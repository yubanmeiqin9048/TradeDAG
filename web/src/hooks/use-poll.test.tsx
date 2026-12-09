import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";

import { FakeEventSource, fakeEventSource } from "@/test/event-source";

import { LiveProvider } from "./use-live";
import { FALLBACK_POLL_MS, usePoll } from "./use-poll";

function wrapper({ children }: { children: ReactNode }) {
  return <LiveProvider source={fakeEventSource}>{children}</LiveProvider>;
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
  const { result } = renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  const source = FakeEventSource.instances[0];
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
  const { result, rerender } = renderHook(
    ({ enabled }) => usePoll(load, [], { enabled, topics: ["orders"] }),
    { wrapper, initialProps: { enabled: false } },
  );
  const source = FakeEventSource.instances[0];
  await act(async () => source.emit("open"));
  await act(async () => source.emit("change", '["orders"]'));
  expect(await result.current.reload()).toBe(false);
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
  const { result } = renderHook(() => usePoll(load, []), { wrapper });
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);
  expect(result.current.data).toBe("static");

  act(() => vi.advanceTimersByTime(30000));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => result.current.refresh());
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);
});

it("连接不可用时以统一 5 秒间隔兜底，页面隐藏时暂停且回到可见后补读", async () => {
  vi.useFakeTimers();
  let visibility: DocumentVisibilityState = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);

  const load = vi.fn(async () => 1);
  renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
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

it("废弃在途请求后重新安排断线兜底，旧请求迟到时不会覆盖补读结果", async () => {
  vi.useFakeTimers();
  const pending: Array<(value: number) => void> = [];
  const load = vi.fn()
    .mockReturnValueOnce(new Promise<number>((resolve) => pending.push(resolve)))
    .mockResolvedValue(2);
  const { result } = renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });

  act(() => result.current.invalidate());
  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS - 1));
  expect(load).toHaveBeenCalledTimes(1);

  await act(async () => vi.advanceTimersByTime(1));
  expect(load).toHaveBeenCalledTimes(2);
  expect(result.current.data).toBe(2);

  await act(async () => pending[0](1));
  expect(result.current.data).toBe(2);
  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS));
  expect(load).toHaveBeenCalledTimes(3);
});

it("首查失败后 SSE 首次连上时立即补读恢复", async () => {
  vi.useFakeTimers();
  const load = vi.fn().mockRejectedValueOnce(new Error("启动中")).mockResolvedValue(42);
  const { result } = renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);
  expect(result.current.error?.problem.code).toBe("read_failed");

  const source = FakeEventSource.instances[0];
  await act(async () => source.emit("open"));
  expect(load).toHaveBeenCalledTimes(2);
  expect(result.current.data).toBe(42);
  expect(result.current.error).toBeUndefined();
});

it("断线时立即补读并继续 5 秒兜底，恢复连接后再次补读并停表", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => 1);
  renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  await act(async () => {});
  const source = FakeEventSource.instances[0];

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
  renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  const source = FakeEventSource.instances[0];
  expect(load).toHaveBeenCalledTimes(1);

  act(() => source.emit("open"));
  act(() => source.emit("change", '["plans"]'));
  act(() => source.emit("change", '["plans"]'));
  expect(load).toHaveBeenCalledTimes(1);

  await act(async () => {
    pending[0](1);
    await Promise.resolve();
  });
  expect(load).toHaveBeenCalledTimes(2);

  await act(async () => {
    pending[1](2);
    await Promise.resolve();
  });
  expect(load).toHaveBeenCalledTimes(2);
});

it("连接可用时手动刷新仍然立即重读", async () => {
  const load = vi.fn(async () => 1);
  const { result } = renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  await act(async () => {});
  const source = FakeEventSource.instances[0];
  act(() => source.emit("open"));
  await act(async () => {});
  const before = load.mock.calls.length;

  act(() => result.current.refresh());
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(before + 1);
});

it("事件触发的查询失败后自动补读，成功后恢复仅按事件刷新", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => 1);
  const { result } = renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  await act(async () => {});
  const source = FakeEventSource.instances[0];
  await act(async () => source.emit("open"));
  load.mockRejectedValueOnce(new Error("暂时读取失败"));
  await act(async () => source.emit("change", '["plans"]'));
  expect(result.current.error?.problem.code).toBe("read_failed");
  expect(load).toHaveBeenCalledTimes(2);

  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS));
  expect(load).toHaveBeenCalledTimes(3);
  expect(result.current.error).toBeUndefined();
  await act(async () => vi.advanceTimersByTime(20000));
  expect(load).toHaveBeenCalledTimes(3);
});

it("依赖变化中止在途请求并立即重读", () => {
  const signals: AbortSignal[] = [];
  const load = (signal: AbortSignal) => {
    signals.push(signal);
    return new Promise<number>(() => {});
  };
  const { rerender } = renderHook(
    ({ id }: { id: number }) => usePoll((signal) => load(signal), [id], { topics: ["plans"] }),
    { wrapper, initialProps: { id: 1 } },
  );
  expect(signals).toHaveLength(1);

  rerender({ id: 2 });
  expect(signals[0].aborted).toBe(true);
  expect(signals).toHaveLength(2);
  expect(signals[1].aborted).toBe(false);
});

it("区分首次 loading 与后续 refreshing，且 reload 返回布尔结果", async () => {
  const resolvers: Array<(v: number) => void> = [];
  const load = vi.fn(() => new Promise<number>((resolve) => resolvers.push(resolve)));
  const { result } = renderHook(() => usePoll(load, []), { wrapper });

  expect(result.current.loading).toBe(true);
  expect(result.current.refreshing).toBe(false);

  await act(async () => {
    resolvers[0](10);
    await Promise.resolve();
  });
  expect(result.current.loading).toBe(false);
  expect(result.current.refreshing).toBe(false);
  expect(result.current.data).toBe(10);

  let outcome: Promise<boolean> | undefined;
  act(() => {
    outcome = result.current.reload();
  });
  expect(result.current.loading).toBe(false);
  expect(result.current.refreshing).toBe(true);

  await act(async () => {
    resolvers[1](20);
    await Promise.resolve();
  });
  expect(await outcome).toBe(true);
  expect(result.current.refreshing).toBe(false);
  expect(result.current.data).toBe(20);
});

