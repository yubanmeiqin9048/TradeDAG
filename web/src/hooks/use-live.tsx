/**
 * 变更事件单例连接：整个应用只建立一个 EventSource，页面通过 subscribe 注册所需主题。
 * 连接建立或恢复时通知全部订阅者补读，覆盖断线期间遗漏的变更；普通 change 事件只通知相关主题。
 * 事件流不可用时不做任何补偿，订阅查询自动退回原有轮询节奏。
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { EVENTS_PATH, parseChangeTopics, type ChangeTopic } from "@/api/events";

/** 变更通知：调用方应发起一次重读，重复通知由调用方自行合并。 */
export type LiveListener = () => void;

export interface LiveContextValue {
  /** 事件流当前是否可用；连接变化会触发消费者重新渲染。 */
  connected: boolean;
  /** 同步读取连接状态，供异步刷新调度判断是否还需要轮询。 */
  isConnected: () => boolean;
  /** 注册主题变更回调，返回取消函数；连接恢复时的补读不走此回调。 */
  subscribe: (topics: readonly ChangeTopic[], listener: LiveListener) => () => void;
}

const OFFLINE: LiveContextValue = {
  connected: false,
  isConnected: () => false,
  subscribe: () => () => {},
};

const LiveContext = createContext<LiveContextValue>(OFFLINE);

/** 读取当前事件连接；未挂载 LiveProvider 时按断开处理，保持原有轮询。 */
export function useLive(): LiveContextValue {
  return useContext(LiveContext);
}

export type EventSourceFactory = (url: string) => EventSource;

const defaultSource: EventSourceFactory = (url) => new EventSource(url);

interface Registration {
  topics: readonly ChangeTopic[];
  listener: LiveListener;
}

/** EventSource 判定连接失败并关闭时的 readyState。 */
const CLOSED = 2;

/** 连接被浏览器判定关闭后主动重建的间隔，与不可用时的兜底轮询节奏一致。 */
const RETRY_MS = 5000;

export function LiveProvider({ children, source }: { children: ReactNode; source?: EventSourceFactory }) {
  const [connected, setConnected] = useState(false);
  const connectedRef = useRef(false);
  const registrations = useRef(new Set<Registration>());
  const create = source ?? defaultSource;

  const updateConnected = useCallback((next: boolean) => {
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

  useEffect(() => {
    let disposed = false;
    let events: EventSource | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;

    function scheduleRetry() {
      if (disposed) return;
      clearTimeout(retry);
      retry = setTimeout(connect, RETRY_MS);
    }

    function onOpen() {
      if (disposed) return;
      updateConnected(true);
      // 首次连接和每次重连都可能错过事件，全部订阅查询补读一次。
      notify("all");
    }

    function onChange(event: Event) {
      if (disposed) return;
      const topics = parseChangeTopics((event as MessageEvent<string>).data);
      if (topics.length) notify(topics);
    }

    function onError() {
      if (disposed) return;
      updateConnected(false);
      // 浏览器通常自行重连；仅对已判定关闭的连接主动重建，避免永久停在轮询。
      if (events?.readyState === CLOSED) {
        events.close();
        events = undefined;
        scheduleRetry();
      }
    }

    function connect() {
      if (disposed) return;
      try {
        events = create(EVENTS_PATH);
      } catch {
        // 缺少 EventSource 或构造失败：保持轮询，稍后重试连接。
        scheduleRetry();
        return;
      }
      events.addEventListener("open", onOpen);
      events.addEventListener("change", onChange);
      events.addEventListener("error", onError);
    }

    connect();
    return () => {
      disposed = true;
      clearTimeout(retry);
      events?.close();
    };
  }, [create, notify, updateConnected]);

  const value = useMemo<LiveContextValue>(
    () => ({ connected, isConnected, subscribe }),
    [connected, isConnected, subscribe],
  );

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}
