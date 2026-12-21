import { notifyManager } from "@tanstack/react-query";
import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";

import { resetEnvironmentFilter } from "@/hooks/use-environment-filter";

notifyManager.setScheduler((cb) => cb());

afterEach(() => {
  resetEnvironmentFilter();
});

/**
 * Node 25+ 自带全局 localStorage，未指定 --localstorage-file 时为 undefined，并遮蔽 jsdom 的实现。
 * 缺失时补一个内存版 Storage，仅用于测试。
 */
class MemoryStorage implements Storage {
  #items = new Map<string, string>();

  get length(): number {
    return this.#items.size;
  }

  clear(): void {
    this.#items.clear();
  }

  getItem(key: string): string | null {
    return this.#items.get(key) ?? null;
  }

  key(index: number): string | null {
    return [...this.#items.keys()][index] ?? null;
  }

  removeItem(key: string): void {
    this.#items.delete(key);
  }

  setItem(key: string, value: string): void {
    this.#items.set(key, String(value));
  }
}

for (const name of ["localStorage", "sessionStorage"] as const) {
  if (!globalThis[name]) {
    const storage = new MemoryStorage();
    const targets: object[] = typeof window === "undefined" ? [globalThis] : [globalThis, window];
    for (const target of new Set<object>(targets)) {
      Object.defineProperty(target, name, { configurable: true, value: storage });
    }
  }
}

/** jsdom 缺少 Base UI 浮层与控件依赖的几何与指针捕获接口，测试环境补齐空实现。 */
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}
if (typeof window !== "undefined" && typeof window.PointerEvent === "undefined") {
  window.PointerEvent = MouseEvent as unknown as typeof PointerEvent;
}
if (typeof window !== "undefined") window.scrollTo = () => {};
if (typeof HTMLElement !== "undefined") {
  if (!HTMLElement.prototype.hasPointerCapture) {
    HTMLElement.prototype.hasPointerCapture = () => false;
  }
  if (!HTMLElement.prototype.setPointerCapture) {
    HTMLElement.prototype.setPointerCapture = () => {};
  }
  if (!HTMLElement.prototype.releasePointerCapture) {
    HTMLElement.prototype.releasePointerCapture = () => {};
  }
  if (!HTMLElement.prototype.scrollIntoView) {
    HTMLElement.prototype.scrollIntoView = () => {};
  }
}
