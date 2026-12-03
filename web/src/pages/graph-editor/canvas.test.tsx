import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { Graph } from "@/lib/graph";

import { Canvas } from "./canvas";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const GRAPH = {
  nodes: [
    { node_id: "a", x: 0, y: 0, enabled: true, config: { kind: "source", strategy_id: "s" } },
    { node_id: "b", x: 1200, y: 0, enabled: true, config: { kind: "take", count: 2 } },
  ],
  edges: [],
} as unknown as Graph;

it("只读画布按外层容器尺寸适应，滚动区因滚动条变化不会反复重新适应", () => {
  const callbacks: ResizeObserverCallback[] = [];
  vi.stubGlobal("ResizeObserver", class {
    constructor(cb: ResizeObserverCallback) { callbacks.push(cb); }
    observe() {}
    disconnect() {}
  });
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => (cb(0), 0));
  HTMLElement.prototype.scrollTo = vi.fn();
  // 外层容器固定 800×400；滚动区模拟滚动条时有时无，可用宽高来回变化。
  let scrollbar = false;
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (this: HTMLElement) {
    if (this.classList.contains("overflow-auto")) return scrollbar ? 785 : 800;
    return this.classList.contains("overflow-hidden") ? 800 : 0;
  });
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(function (this: HTMLElement) {
    if (this.classList.contains("overflow-auto")) return scrollbar ? 385 : 400;
    return this.classList.contains("overflow-hidden") ? 400 : 0;
  });

  render(<Canvas graph={GRAPH} kindName={(k) => k} summary={() => ""} selection={undefined} />);
  const zoom = screen.getByTitle("恢复 100%").textContent;
  expect(zoom).not.toBe("100%");

  for (let i = 0; i < 6; i++) {
    scrollbar = !scrollbar;
    act(() => callbacks.forEach((cb) => cb([], {} as ResizeObserver)));
    expect(screen.getByTitle("恢复 100%").textContent).toBe(zoom);
  }
});
