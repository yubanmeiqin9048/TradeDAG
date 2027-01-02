/**
 * 变更事件跨标签页共享连接：同源浏览器通过 Web Locks 选出唯一主标签页持有 EventSource，
 * 再经 BroadcastChannel 广播给其余标签页，避免 HTTP/1.1 6 并发连接上限被多标签页耗尽。
 * 首次建连不强制全量重读，避免与组件挂载首查叠成双重请求浪涌；断线重连或主标签页切换后全量补读。
 */
import { QueryClientContext } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { EVENTS_PATH, parseChangeTopics, type ChangeTopic } from "@/shared/api/events";
import { FALLBACK_POLL_MS, getLiveQueryCoordinator } from "@/shared/lib/query";

export interface LiveContextValue {
  connected: boolean;
  reconnect: () => void;
}

const OFFLINE: LiveContextValue = {
  connected: false,
  reconnect: () => {},
};

const LiveContext = createContext<LiveContextValue>(OFFLINE);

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

type LiveMessage =
  | { type: "hello" }
  | { type: "retry" }
  | { type: "state"; connected: boolean }
  | { type: "reconnect" }
  | { type: "change"; topics: ChangeTopic[] };

const EVENT_SOURCE_CLOSED = 2;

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
  const reconnectRef = useRef<() => void>(() => {});
  const create = source ?? defaultSource;

  const updateConnected = useCallback((next: boolean) => {
    if (connectedRef.current === next) return;
    connectedRef.current = next;
    setConnected(next);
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
      retry = setTimeout(connect, FALLBACK_POLL_MS);
    }

    function onOpen() {
      if (disposed) return;
      const reconnected = hasConnectedOnce;
      hasConnectedOnce = true;
      updateConnected(true);
      coordinator?.onConnected(reconnected);
      if (reconnected) {
        broadcast({ type: "reconnect" });
      } else {
        broadcast({ type: "state", connected: true });
      }
    }

    function onChange(event: Event) {
      if (disposed) return;
      const topics = parseChangeTopics((event as MessageEvent<string>).data);
      if (!topics.length) return;
      coordinator?.onChange(topics);
      broadcast({ type: "change", topics });
    }

    function onError() {
      if (disposed) return;
      updateConnected(false);
      coordinator?.onDisconnected();
      broadcast({ type: "state", connected: false });
      if (events?.readyState === EVENT_SOURCE_CLOSED) {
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
          coordinator?.onConnected(true);
        } else if (msg.type === "change") {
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
  }, [channel, create, locks, queryClient, source, updateConnected]);

  const value = useMemo<LiveContextValue>(
    () => ({ connected, reconnect }),
    [connected, reconnect],
  );

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}
