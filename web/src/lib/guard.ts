import { useEffect, useId, useSyncExternalStore } from "react";

type GuardSnapshot = {
  dirty: boolean;
  message: string;
};

const entries = new Map<string, string>();
let snapshot: GuardSnapshot = { dirty: false, message: "" };
const listeners = new Set<() => void>();

function emit() {
  const messages = [...entries.values()];
  snapshot = { dirty: messages.length > 0, message: messages[0] ?? "" };
  for (const listener of listeners) listener();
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

/**
 * 把当前页面的未保存修改登记到全局导航守卫；卸载或保存后自动注销。
 */
export function useUnsavedGuard(dirty: boolean, message: string): void {
  const id = useId();
  useEffect(() => {
    if (!dirty) {
      if (entries.delete(id)) emit();
      return;
    }
    entries.set(id, message);
    emit();
    return () => {
      if (entries.delete(id)) emit();
    };
  }, [id, dirty, message]);
}

export function useUnsavedState(): GuardSnapshot {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
