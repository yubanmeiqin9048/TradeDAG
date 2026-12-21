/**
 * 变更事件跨标签页共享连接：同源浏览器通过 Web Locks 选出唯一主标签页持有 EventSource，
 * 再经 BroadcastChannel 广播给其余标签页，避免 HTTP/1.1 6 并发连接上限被多标签页耗尽。
 * 首次建连不强制全量重读，避免与组件挂载首查叠成双重请求浪涌；断线重连或主标签页切换后全量补读。
 */
import { QueryClientContext } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { EVENTS_PATH, parseChangeTopics, type ChangeTopic } from "@/api/events";
import { getLiveQueryCoordinator } from "@/lib/query";

/** 变更通知：调用方应发起一次重读，重复通知由调用方自行合并。 */
export type LiveListener = () => void;

export interface LiveContextValue {
  /** 事件流当前是否可用；连接变化会触发消费者重新渲染。 */
  connected: boolean;
  /** 同步读取连接状态，供异步刷新调度判断是否还需要兜底轮询。 */
  isConnected: () => boolean;
  /** 注册主题变更回调，返回取消函数。 */
  subscribe: (topics: readonly ChangeTopic[], listener: LiveListener) => () => void;
  /** 用户主动请求立即重连事件流并触发订阅重读。 */
  reconnect: () => void;
}

const OFFLINE: LiveContextValue = {
  connected: false,
  isConnected: () => false,
  subscribe: () => () => {},
  reconnect: () => {},
};

const LiveContext = createContext<LiveContextValue>(OFFLINE);

/** 读取当前事件连接；未挂载 LiveProvider 时按断开处理，使用低频兜底轮询。 */
export function useLive(): LiveContextValue {
  return useContext(LiveContext);
}

export type EventSourceFactory = (url: string) => EventSource;

export interface LiveChannel {
  onmessage: ((event: MessageEvent<unknown>) => void) | null;
  postMessage: (message: unknown) => void;
  close: () => void;
}

export type LiveChannelFactory = (name: string) => LiveChannel;

export interface LiveLockManager {
  request: (
    name: string,
    options: { signal?: AbortSignal },
    callback: () => Promise<void>,
  ) => Promise<void>;
}

const defaultSource: EventSourceFactory = (url) => new EventSource(url);

const CHANNEL_NAME = "tradedag-live";
const LEADER_LOCK_NAME = "tradedag-sse-leader";

interface Registration {
  topics: readonly ChangeTopic[];
  listener: LiveListener;
}

type LiveMessage =
  | { type: "hello" }
  | { type: "retry" }
  | { type: "state"; connected: boolean }
  | { type: "reconnect" }
  | { type: "change"; topics: ChangeTopic[] };

/** EventSource 判定连接失败并关闭时的 readyState。 */
const CLOSED = 2;

/** 连接被浏览器判定关闭后主动重建的间隔，与不可用时的兜底轮询节奏一致。 */
const RETRY_MS = 5000;

function isLiveMessage(data: unknown): data is LiveMessage {
  if (!data || typeof data !== "object") return false;
  const type = (data as { type?: unknown }).type;
  return type === "hello" || type === "retry" || type === "state" || type === "reconnect" || type === "change";
}

function defaultChannelFactory(): LiveChannelFactory | undefined {
  if (typeof BroadcastChannel === "undefined") return undefined;
  return (name) => new BroadcastChannel(name);
}

function defaultLocks(): LiveLockManager | undefined {
  if (typeof navigator === "undefined" || !navigator.locks) return undefined;
  return navigator.locks as unknown as LiveLockManager;
}

function postLiveMessageIgnoringClosedChannel(
  bus: LiveChannel | undefined,
  message: LiveMessage,
): void {
  if (!bus) return;
  try {
    bus.postMessage(message);
  } catch {
  }
}

function ignoreAbortedLockRequest(): void {}

export function LiveProvider({
  children,
  source,
  channel,
  locks,
}: {
  children: ReactNode;
  source?: EventSourceFactory;
  channel?: LiveChannelFactory;
  locks?: LiveLockManager;
}) {
  const queryClient = useContext(QueryClientContext);
  const [connected, setConnected] = useState(false);
  const connectedRef = useRef(false);
  const registrations = useRef(new Set<Registration>());
  const reconnectRef = useRef<() => void>(() => {});
  const create = source ?? defaultSource;

  const updateConnected = useCallback((next: boolean) => {
    if (connectedRef.current === next) return;
    connectedRef.current = next;
    setConnected(next);
  }, []);

  const isConnected = useCallback(() => connectedRef.current, []);

  const subscribe = useCallback((topics: readonly ChangeTopic[], listener: LiveListener) => {
    const registration = { topics, listener };
    registrations.current.add(registration);
    return () => {
      registrations.current.delete(registration);
    };
  }, []);

  const notify = useCallback((topics: readonly ChangeTopic[] | "all") => {
    for (const registration of [...registrations.current]) {
      if (topics === "all" || registration.topics.some((topic) => topics.includes(topic))) {
        registration.listener();
      }
    }
  }, []);

  const reconnect = useCallback(() => reconnectRef.current(), []);

  useEffect(() => {
    const coordinator = queryClient ? getLiveQueryCoordinator(queryClient) : undefined;
    let disposed = false;
    let isLeader = false;
    let hasConnectedOnce = false;
    let events: EventSource | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let releaseLeader: (() => void) | undefined;

    const customSourceOnly = source !== undefined && channel === undefined && locks === undefined;
    const shareAcrossTabs = !customSourceOnly;
    const createChannel = shareAcrossTabs ? (channel ?? defaultChannelFactory()) : undefined;
    const lockManager = shareAcrossTabs ? (locks ?? defaultLocks()) : undefined;
    const bus = createChannel && lockManager ? createChannel(CHANNEL_NAME) : undefined;
    const lockAbort = new AbortController();

    function broadcast(message: LiveMessage) {
      postLiveMessageIgnoringClosedChannel(bus, message);
    }

    function scheduleRetry() {
      if (disposed || !isLeader) return;
      clearTimeout(retry);
      retry = setTimeout(connect, RETRY_MS);
    }

    function onOpen() {
      if (disposed) return;
      const reconnected = hasConnectedOnce;
      hasConnectedOnce = true;
      updateConnected(true);
      coordinator?.onConnected(reconnected);
      if (reconnected) {
        notify("all");
        broadcast({ type: "reconnect" });
      } else {
        broadcast({ type: "state", connected: true });
      }
    }

    function onChange(event: Event) {
      if (disposed) return;
      const topics = parseChangeTopics((event as MessageEvent<string>).data);
      if (!topics.length) return;
      notify(topics);
      coordinator?.onChange(topics);
      broadcast({ type: "change", topics });
    }

    function onError() {
      if (disposed) return;
      updateConnected(false);
      coordinator?.onDisconnected();
      broadcast({ type: "state", connected: false });
      if (events?.readyState === CLOSED) {
        events.close();
        events = undefined;
        scheduleRetry();
      }
    }

    function connect() {
      if (disposed || !isLeader) return;
      clearTimeout(retry);
      retry = undefined;
      try {
        events = create(EVENTS_PATH);
      } catch {
        scheduleRetry();
        return;
      }
      events.addEventListener("open", onOpen);
      events.addEventListener("change", onChange);
      events.addEventListener("error", onError);
    }

    function retryNow() {
      if (disposed) return;
      notify("all");
      coordinator?.onChange("all");
      if (isLeader) {
        if (!connectedRef.current) {
          events?.close();
          events = undefined;
          connect();
        }
      } else {
        broadcast({ type: "retry" });
      }
    }

    reconnectRef.current = retryNow;

    if (bus && lockManager) {
      bus.onmessage = (event) => {
        if (disposed || !isLiveMessage(event.data)) return;
        const msg = event.data;
        if (msg.type === "hello") {
          if (isLeader) broadcast({ type: "state", connected: connectedRef.current });
          return;
        }
        if (msg.type === "retry") {
          if (isLeader && !connectedRef.current) {
            events?.close();
            events = undefined;
            connect();
          }
          return;
        }
        if (isLeader) return;
        if (msg.type === "state") {
          if (msg.connected) {
            hasConnectedOnce = true;
            updateConnected(true);
            coordinator?.onConnected(false);
          } else {
            updateConnected(false);
            coordinator?.onDisconnected();
          }
        } else if (msg.type === "reconnect") {
          hasConnectedOnce = true;
          updateConnected(true);
          notify("all");
          coordinator?.onConnected(true);
        } else if (msg.type === "change") {
          notify(msg.topics);
          coordinator?.onChange(msg.topics);
        }
      };

      broadcast({ type: "hello" });

      void lockManager
        .request(
          LEADER_LOCK_NAME,
          { signal: lockAbort.signal },
          () =>
            new Promise<void>((resolve) => {
              if (disposed) {
                resolve();
                return;
              }
              releaseLeader = resolve;
              isLeader = true;
              connect();
            }),
        )
        .catch(ignoreAbortedLockRequest);
    } else {
      isLeader = true;
      connect();
    }

    return () => {
      disposed = true;
      isLeader = false;
      reconnectRef.current = () => {};
      clearTimeout(retry);
      events?.close();
      events = undefined;
      lockAbort.abort();
      releaseLeader?.();
      bus?.close();
      coordinator?.detach();
    };
  }, [channel, create, locks, notify, queryClient, source, updateConnected]);

  const value = useMemo<LiveContextValue>(
    () => ({ connected, isConnected, subscribe, reconnect }),
    [connected, isConnected, subscribe, reconnect],
  );

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}
