import { useEffect, useId, useSyncExternalStore } from "react";

type GuardEntry = {
  message: string;
  /** 同一区域内会丢弃草稿的路由参数；跨区域导航总是视为离开 */
  keys: readonly string[];
};

type GuardSnapshot = {
  dirty: boolean;
  message: string;
};

/** 等待用户确认的导航；确认后执行原导航，取消则保持当前地址。 */
export type PendingNavigation = {
  message: string;
  confirm: () => void;
  cancel: () => void;
};

const NO_KEYS: readonly string[] = [];
const entries = new Map<string, GuardEntry>();
let snapshot: GuardSnapshot = { dirty: false, message: "" };
let pending: PendingNavigation | null = null;
const listeners = new Set<() => void>();

function notify() {
  for (const listener of listeners) listener();
}

function emit() {
  const messages = [...entries.values()].map((entry) => entry.message);
  snapshot = { dirty: messages.length > 0, message: messages[0] ?? "" };
  notify();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): GuardSnapshot {
  return snapshot;
}

function getPending(): PendingNavigation | null {
  return pending;
}

/**
 * 把当前页面的未保存修改登记到全局导航守卫；卸载或保存后自动注销。
 *
 * :param dirty: 是否有未保存修改
 * :param message: 确认框中的提示
 * :param keys: 同区域内会让页面丢弃草稿的路由参数；缺省时只拦截跨区域导航
 */
export function useUnsavedGuard(dirty: boolean, message: string, keys: readonly string[] = NO_KEYS): void {
  const id = useId();
  // 以拼接文本作依赖，调用方可直接传字面量数组。
  const keyText = keys.join("\n");
  useEffect(() => {
    if (!dirty) {
      if (entries.delete(id)) emit();
      return;
    }
    entries.set(id, { message, keys: keyText ? keyText.split("\n") : NO_KEYS });
    emit();
    return () => {
      if (entries.delete(id)) emit();
    };
  }, [id, dirty, message, keyText]);
}

export function useUnsavedState(): GuardSnapshot {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/**
 * 判断一次地址变化是否会丢弃已登记的未保存修改。
 *
 * :param leavingArea: 是否切换到另一个区域
 * :param changed: 给定路由参数是否发生变化
 * :return: 需要确认时返回提示文案，否则返回 null
 */
export function blockingMessage(leavingArea: boolean, changed: (key: string) => boolean): string | null {
  for (const entry of entries.values()) {
    if (leavingArea || entry.keys.some(changed)) return entry.message;
  }
  return null;
}

/**
 * 挂起一次导航等待确认；同一时间只保留最新一次请求。
 */
export function requestNavigation(message: string, proceed: () => void): void {
  const request: PendingNavigation = {
    message,
    confirm: () => {
      if (pending !== request) return;
      pending = null;
      notify();
      proceed();
    },
    cancel: () => {
      if (pending !== request) return;
      pending = null;
      notify();
    },
  };
  pending = request;
  notify();
}

export function usePendingNavigation(): PendingNavigation | null {
  return useSyncExternalStore(subscribe, getPending, getPending);
}
