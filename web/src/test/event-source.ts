/**
 * 测试用 EventSource：记录每个连接实例，由测试手动触发 open、change、error。
 * jsdom 不提供 EventSource，LiveProvider 通过 source 注入本实现。
 */
import type { EventSourceFactory } from "@/hooks/use-live";

export class FakeEventSource {
  static instances: FakeEventSource[] = [];

  readonly url: string;
  /** 真实 EventSource 的状态在本实现中可写，用于模拟浏览器判定关闭。 */
  readyState = 0;
  closed = false;
  private listeners = new Map<string, Set<EventListener>>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: EventListener): void {
    const set = this.listeners.get(type) ?? new Set<EventListener>();
    set.add(listener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: string, listener: EventListener): void {
    this.listeners.get(type)?.delete(listener);
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  /** 触发一次事件；change 事件可携带服务端正文。 */
  emit(type: "open" | "error" | "change", data = ""): void {
    if (type === "open") this.readyState = 1;
    for (const listener of [...(this.listeners.get(type) ?? [])]) {
      listener(type === "change" ? ({ data } as MessageEvent) : new Event(type));
    }
  }
}

export const fakeEventSource: EventSourceFactory = (url) => new FakeEventSource(url) as unknown as EventSource;
