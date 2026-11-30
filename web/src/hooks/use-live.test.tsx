import { act, renderHook } from "@testing-library/react";
import { useEffect, useState, type ReactNode } from "react";

import { FakeEventSource, fakeEventSource } from "@/test/event-source";

import { LiveProvider, useLive } from "./use-live";

function wrapper({ children }: { children: ReactNode }) {
  return <LiveProvider source={fakeEventSource}>{children}</LiveProvider>;
}

/** 订阅两个主题并记录回调次数，用于验证按主题过滤和连接恢复补读。 */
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

it("整个应用只建立一条连接，open 补读全部主题，change 只通知相关主题", () => {
  const { result } = renderHook(useSubscribed, { wrapper });
  expect(FakeEventSource.instances).toHaveLength(1);
  const source = FakeEventSource.instances[0];
  expect(source.url).toBe("/api/workbench/events");
  expect(result.current.connected).toBe(false);

  act(() => source.emit("open"));
  expect(result.current.connected).toBe(true);
  expect(result.current.hits).toEqual({ plans: 1, orders: 1 });

  act(() => source.emit("change", '["orders"]'));
  expect(result.current.hits).toEqual({ plans: 1, orders: 2 });

  act(() => source.emit("change", '["plans","unknown",3]'));
  expect(result.current.hits).toEqual({ plans: 2, orders: 2 });

  act(() => source.emit("change", "not json"));
  expect(result.current.hits).toEqual({ plans: 2, orders: 2 });

  act(() => source.emit("error"));
  expect(result.current.connected).toBe(false);
  expect(result.current.hits).toEqual({ plans: 2, orders: 2 });

  act(() => source.emit("open"));
  expect(result.current.connected).toBe(true);
  expect(result.current.hits).toEqual({ plans: 3, orders: 3 });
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
