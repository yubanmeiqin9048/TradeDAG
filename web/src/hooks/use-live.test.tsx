import { act, renderHook } from "@testing-library/react";
import { useEffect, useState, type ReactNode } from "react";

import { FakeEventSource, fakeEventSource } from "@/test/event-source";

import { LiveProvider, useLive, type LiveChannel, type LiveLockManager } from "./use-live";

function wrapper({ children }: { children: ReactNode }) {
  return <LiveProvider source={fakeEventSource}>{children}</LiveProvider>;
}

/** 模拟同源多标签页共享的 BroadcastChannel 与 Web Locks。 */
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

/** 订阅两个主题并记录回调次数，用于验证按主题过滤和断线重连补读。 */
function useSubscribed() {
  const live = useLive();
  const [hits, setHits] = useState({ plans: 0, orders: 0 });
  useEffect(() => {
    const offPlans = live.subscribe(["plans"], () => setHits((h) => ({ ...h, plans: h.plans + 1 })));
    const offOrders = live.subscribe(["orders"], () => setHits((h) => ({ ...h, orders: h.orders + 1 })));
    return () => {
      offPlans();
      offOrders();
    };
  }, [live.subscribe]);
  return { connected: live.connected, hits };
}

beforeEach(() => {
  FakeEventSource.instances.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
});

it("首次连接不重复触发全量重读，change 只通知相关主题，断线重连后全量补读", () => {
  const { result } = renderHook(useSubscribed, { wrapper });
  expect(FakeEventSource.instances).toHaveLength(1);
  const source = FakeEventSource.instances[0];
  expect(source.url).toBe("/api/workbench/events");
  expect(result.current.connected).toBe(false);

  act(() => source.emit("open"));
  expect(result.current.connected).toBe(true);
  expect(result.current.hits).toEqual({ plans: 0, orders: 0 });

  act(() => source.emit("change", '["orders"]'));
  expect(result.current.hits).toEqual({ plans: 0, orders: 1 });

  act(() => source.emit("change", '["plans","unknown",3]'));
  expect(result.current.hits).toEqual({ plans: 1, orders: 1 });

  act(() => source.emit("change", "not json"));
  expect(result.current.hits).toEqual({ plans: 1, orders: 1 });

  act(() => source.emit("error"));
  expect(result.current.connected).toBe(false);
  expect(result.current.hits).toEqual({ plans: 1, orders: 1 });

  act(() => source.emit("open"));
  expect(result.current.connected).toBe(true);
  expect(result.current.hits).toEqual({ plans: 2, orders: 2 });
});

it("多标签页共享唯一 EventSource，主标签关闭后备标签自动接管并补读", async () => {
  const bus = new FakeBus();
  const locks = new FakeLocks();
  const sharedWrapper = ({ children }: { children: ReactNode }) => (
    <LiveProvider source={fakeEventSource} channel={bus.create} locks={locks}>
      {children}
    </LiveProvider>
  );

  const tab1 = renderHook(useSubscribed, { wrapper: sharedWrapper });
  const tab2 = renderHook(useSubscribed, { wrapper: sharedWrapper });
  expect(FakeEventSource.instances).toHaveLength(1);

  const first = FakeEventSource.instances[0];
  act(() => first.emit("open"));
  expect(tab1.result.current.connected).toBe(true);
  expect(tab2.result.current.connected).toBe(true);
  expect(tab1.result.current.hits).toEqual({ plans: 0, orders: 0 });
  expect(tab2.result.current.hits).toEqual({ plans: 0, orders: 0 });

  act(() => first.emit("change", '["plans"]'));
  expect(tab1.result.current.hits).toEqual({ plans: 1, orders: 0 });
  expect(tab2.result.current.hits).toEqual({ plans: 1, orders: 0 });

  // 关闭主标签后释放锁，第二个标签页立即接管建立唯一新连接，并在连上后补读。
  tab1.unmount();
  await act(async () => {});
  expect(first.closed).toBe(true);
  expect(FakeEventSource.instances).toHaveLength(2);

  const second = FakeEventSource.instances[1];
  act(() => second.emit("open"));
  expect(tab2.result.current.connected).toBe(true);
  expect(tab2.result.current.hits).toEqual({ plans: 2, orders: 1 });
});

it("连接被判定关闭后按 5 秒间隔重建", () => {
  vi.useFakeTimers();
  const { result } = renderHook(useSubscribed, { wrapper });
  expect(FakeEventSource.instances).toHaveLength(1);
  const first = FakeEventSource.instances[0];
  first.readyState = 2;

  act(() => first.emit("error"));
  expect(first.closed).toBe(true);
  expect(result.current.connected).toBe(false);
  expect(FakeEventSource.instances).toHaveLength(1);

  act(() => vi.advanceTimersByTime(5000));
  expect(FakeEventSource.instances).toHaveLength(2);
  expect(FakeEventSource.instances[1].url).toBe("/api/workbench/events");
});

it("卸载时关闭事件连接", () => {
  const { unmount } = renderHook(useSubscribed, { wrapper });
  const source = FakeEventSource.instances[0];
  unmount();
  expect(source.closed).toBe(true);
});
