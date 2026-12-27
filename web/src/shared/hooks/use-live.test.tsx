import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import { workbenchQueryOptions } from "@/shared/lib/query";
import { FakeEventSource, fakeEventSource } from "@/test/event-source";

import { LiveProvider, useLive, type LiveChannel, type LiveLockManager } from "./use-live";

function createTestClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
    },
  });
}

function makeWrapper(client: QueryClient, props?: { channel?: () => LiveChannel; locks?: LiveLockManager }) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <LiveProvider source={fakeEventSource} channel={props?.channel} locks={props?.locks}>
          {children}
        </LiveProvider>
      </QueryClientProvider>
    );
  };
}

class FakeBus {
  readonly peers = new Set<FakeChannel>();

  create = (): LiveChannel => {
    const peer = new FakeChannel(this);
    this.peers.add(peer);
    return peer;
  };

  send(sender: FakeChannel, data: unknown) {
    for (const peer of [...this.peers]) {
      if (peer === sender || peer.closed) continue;
      peer.onmessage?.({ data } as MessageEvent<unknown>);
    }
  }
}

class FakeChannel implements LiveChannel {
  onmessage: ((event: MessageEvent<unknown>) => void) | null = null;
  closed = false;

  constructor(private readonly bus: FakeBus) {}

  postMessage(message: unknown) {
    if (!this.closed) this.bus.send(this, message);
  }

  close() {
    this.closed = true;
    this.bus.peers.delete(this);
  }
}

class FakeLocks implements LiveLockManager {
  private held = false;
  private queue: Array<{
    callback: () => Promise<void>;
    resolve: () => void;
    reject: (reason?: unknown) => void;
    signal?: AbortSignal;
  }> = [];

  request(_name: string, options: { signal?: AbortSignal }, callback: () => Promise<void>): Promise<void> {
    return new Promise<void>((resolve, reject) => {
      if (options.signal?.aborted) {
        reject(new DOMException("Aborted", "AbortError"));
        return;
      }
      const entry = { callback, resolve, reject, signal: options.signal };
      options.signal?.addEventListener("abort", () => {
        const idx = this.queue.indexOf(entry);
        if (idx >= 0) {
          this.queue.splice(idx, 1);
          reject(new DOMException("Aborted", "AbortError"));
        }
      });
      this.queue.push(entry);
      this.pump();
    });
  }

  private pump() {
    if (this.held) return;
    const next = this.queue.shift();
    if (!next) return;
    this.held = true;
    void next
      .callback()
      .then(next.resolve, next.reject)
      .finally(() => {
        this.held = false;
        this.pump();
      });
  }
}

function useLiveQueries(counters: { plans: number; orders: number }) {
  const live = useLive();
  useQuery(
    workbenchQueryOptions({
      queryKey: ["test", "plans"],
      queryFn: async () => {
        counters.plans += 1;
        return counters.plans;
      },
      topics: ["plans"],
    }),
  );
  useQuery(
    workbenchQueryOptions({
      queryKey: ["test", "orders"],
      queryFn: async () => {
        counters.orders += 1;
        return counters.orders;
      },
      topics: ["orders"],
    }),
  );
  return { connected: live.connected, reconnect: live.reconnect };
}

beforeEach(() => {
  FakeEventSource.instances.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
});

it("首次连接不重复触发全量重读，change 只失效相关主题，断线重连后全量补读", async () => {
  const client = createTestClient();
  const counters = { plans: 0, orders: 0 };
  const { result } = renderHook(() => useLiveQueries(counters), { wrapper: makeWrapper(client) });

  await waitFor(() => expect(counters).toEqual({ plans: 1, orders: 1 }));
  expect(FakeEventSource.instances).toHaveLength(1);
  const source = FakeEventSource.instances[0]!;
  expect(source.url).toBe("/api/workbench/events");
  expect(result.current.connected).toBe(false);

  act(() => source.emit("open"));
  expect(result.current.connected).toBe(true);
  await new Promise((r) => setTimeout(r, 20));
  expect(counters).toEqual({ plans: 1, orders: 1 });

  act(() => source.emit("change", '["orders"]'));
  await waitFor(() => expect(counters).toEqual({ plans: 1, orders: 2 }));

  act(() => source.emit("change", '["plans","unknown",3]'));
  await waitFor(() => expect(counters).toEqual({ plans: 2, orders: 2 }));

  act(() => source.emit("change", "not json"));
  await new Promise((r) => setTimeout(r, 20));
  expect(counters).toEqual({ plans: 2, orders: 2 });

  act(() => source.emit("error"));
  expect(result.current.connected).toBe(false);

  act(() => source.emit("open"));
  expect(result.current.connected).toBe(true);
  await waitFor(() => expect(counters).toEqual({ plans: 3, orders: 3 }));
});

it("多标签页共享唯一 EventSource，主标签关闭后备标签自动接管并补读", async () => {
  const bus = new FakeBus();
  const locks = new FakeLocks();
  const client1 = createTestClient();
  const client2 = createTestClient();
  const c1 = { plans: 0, orders: 0 };
  const c2 = { plans: 0, orders: 0 };

  const tab1 = renderHook(() => useLiveQueries(c1), { wrapper: makeWrapper(client1, { channel: bus.create, locks }) });
  const tab2 = renderHook(() => useLiveQueries(c2), { wrapper: makeWrapper(client2, { channel: bus.create, locks }) });
  await waitFor(() => {
    expect(c1).toEqual({ plans: 1, orders: 1 });
    expect(c2).toEqual({ plans: 1, orders: 1 });
  });
  expect(FakeEventSource.instances).toHaveLength(1);

  const first = FakeEventSource.instances[0]!;
  act(() => first.emit("open"));
  expect(tab1.result.current.connected).toBe(true);
  expect(tab2.result.current.connected).toBe(true);

  act(() => first.emit("change", '["plans"]'));
  await waitFor(() => {
    expect(c1).toEqual({ plans: 2, orders: 1 });
    expect(c2).toEqual({ plans: 2, orders: 1 });
  });

  tab1.unmount();
  await act(async () => {});
  expect(first.closed).toBe(true);
  expect(FakeEventSource.instances).toHaveLength(2);

  const second = FakeEventSource.instances[1]!;
  act(() => second.emit("open"));
  expect(tab2.result.current.connected).toBe(true);
  await waitFor(() => expect(c2).toEqual({ plans: 3, orders: 2 }));
});

it("连接被判定关闭后按 5 秒间隔重建", () => {
  vi.useFakeTimers();
  const client = createTestClient();
  const { result } = renderHook(() => useLive(), { wrapper: makeWrapper(client) });
  expect(FakeEventSource.instances).toHaveLength(1);
  const first = FakeEventSource.instances[0]!;
  first.readyState = 2;

  act(() => first.emit("error"));
  expect(first.closed).toBe(true);
  expect(result.current.connected).toBe(false);
  expect(FakeEventSource.instances).toHaveLength(1);

  act(() => vi.advanceTimersByTime(5000));
  expect(FakeEventSource.instances).toHaveLength(2);
  expect(FakeEventSource.instances[1]!.url).toBe("/api/workbench/events");
});

it("卸载时关闭事件连接", () => {
  const client = createTestClient();
  const { unmount } = renderHook(() => useLive(), { wrapper: makeWrapper(client) });
  const source = FakeEventSource.instances[0]!;
  unmount();
  expect(source.closed).toBe(true);
});
