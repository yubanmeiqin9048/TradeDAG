import { notifyManager } from "@tanstack/react-query";
import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";

import { resetEnvironmentFilterForTest } from "@/shared/hooks/use-environment-filter";

notifyManager.setScheduler((cb) => cb());

afterEach(() => {
  resetEnvironmentFilterForTest();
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

/** jsdom 缺少 Base UI 与 React Flow 依赖的几何、矩阵与指针捕获接口，测试环境补齐。 */
function mockReactFlowMeasure(el: HTMLElement, axis: "width" | "height"): number {
  const inline = Number.parseFloat(axis === "width" ? el.style.width : el.style.height);
  if (Number.isFinite(inline) && inline > 0) return inline;
  if (el.classList.contains("react-flow__handle")) return 10;
  if (el.classList.contains("react-flow__node")) return axis === "width" ? 240 : 80;
  if (el.classList.contains("react-flow") || el.hasAttribute("data-canvas-viewport")) {
    return axis === "width" ? 1200 : 800;
  }
  return 0;
}

if (typeof HTMLElement !== "undefined") {
  Object.defineProperties(HTMLElement.prototype, {
    offsetWidth: {
      configurable: true,
      get(this: HTMLElement) {
        return mockReactFlowMeasure(this, "width");
      },
    },
    offsetHeight: {
      configurable: true,
      get(this: HTMLElement) {
        return mockReactFlowMeasure(this, "height");
      },
    },
  });
}

if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class ResizeObserver {
    #callback: ResizeObserverCallback;
    constructor(callback: ResizeObserverCallback) {
      this.#callback = callback;
    }
    observe(target: Element) {
      const el = target as HTMLElement;
      const width = el.offsetWidth || 0;
      const height = el.offsetHeight || 0;
      if (width > 0 || height > 0) {
        this.#callback(
          [
            {
              target,
              contentRect: {
                width,
                height,
                x: 0,
                y: 0,
                top: 0,
                left: 0,
                right: width,
                bottom: height,
                toJSON: () => ({}),
              },
            } as ResizeObserverEntry,
          ],
          this,
        );
      }
    }
    unobserve() {}
    disconnect() {}
  };
}
if (typeof document !== "undefined" && !document.elementFromPoint) {
  document.elementFromPoint = () => null;
}
if (typeof globalThis.DOMMatrixReadOnly === "undefined") {
  globalThis.DOMMatrixReadOnly = class DOMMatrixReadOnly {
    m22 = 1;
    constructor(transform?: string | number[]) {
      if (typeof transform === "string") {
        const match = transform.match(/scale\(([^)]+)\)/);
        if (match?.[1]) {
          const parsed = Number.parseFloat(match[1]);
          if (Number.isFinite(parsed)) this.m22 = parsed;
        }
      }
    }
  } as unknown as typeof DOMMatrixReadOnly;
}
if (typeof globalThis.DOMMatrix === "undefined") {
  globalThis.DOMMatrix = globalThis.DOMMatrixReadOnly as unknown as typeof DOMMatrix;
}
if (typeof SVGElement !== "undefined") {
  const proto = SVGElement.prototype as unknown as { getBBox?: () => DOMRect };
  if (!proto.getBBox) {
    proto.getBBox = () => ({ x: 0, y: 0, width: 100, height: 100 }) as DOMRect;
  }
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
