import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";

import { FakeEventSource, fakeEventSource } from "@/test/event-source";

import { LiveProvider } from "./use-live";
import { usePoll } from "./use-poll";

function wrapper({ children }: { children: ReactNode }) {
  return <LiveProvider source={fakeEventSource}>{children}</LiveProvider>;
}

beforeEach(() => {
  FakeEventSource.instances.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
});

it("连接可用时停止轮询，只按订阅主题变化和重连补读", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-24T02:30:00Z"));
  const load = vi.fn(async () => 1);
  const { result } = renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  const source = FakeEventSource.instances[0];
  act(() => source.emit("open"));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);

  act(() => vi.advanceTimersByTime(20000));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);

  act(() => source.emit("change", '["orders"]'));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);

  act(() => source.emit("change", '["plans"]'));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(3);
  expect(result.current.data).toBe(1);
});

it("连接不可用时保持原有 5 秒轮询", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-24T02:30:00Z"));
  const load = vi.fn(async () => 1);
  renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => vi.advanceTimersByTime(4999));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(1);

  act(() => vi.advanceTimersByTime(1));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);
});

it("断线时立即补读并继续轮询，恢复连接后再次补读", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-11-24T02:30:00Z"));
  const load = vi.fn(async () => 1);
  renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  await act(async () => {});
  const source = FakeEventSource.instances[0];

  act(() => source.emit("open"));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(2);

  act(() => source.emit("error"));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(3);

  act(() => vi.advanceTimersByTime(5000));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(4);

  act(() => source.emit("open"));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(5);

  act(() => vi.advanceTimersByTime(20000));
  await act(async () => {});
  expect(load).toHaveBeenCalledTimes(5);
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
  vi.setSystemTime(new Date("2026-11-24T02:30:00Z"));
  const load = vi.fn(async () => 1);
  const { result } = renderHook(() => usePoll(load, [], { topics: ["plans"] }), { wrapper });
  const source = FakeEventSource.instances[0];
  await act(async () => source.emit("open"));
  load.mockRejectedValueOnce(new Error("暂时读取失败"));
  await act(async () => source.emit("change", '["plans"]'));
  expect(result.current.error?.problem.code).toBe("read_failed");
  expect(load).toHaveBeenCalledTimes(3);

  await act(async () => vi.advanceTimersByTime(5000));
  expect(load).toHaveBeenCalledTimes(4);
  expect(result.current.error).toBeUndefined();
  await act(async () => vi.advanceTimersByTime(20000));
  expect(load).toHaveBeenCalledTimes(4);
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
