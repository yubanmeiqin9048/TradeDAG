import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { Graph } from "@/lib/graph";

import { Canvas } from "./canvas";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const GRAPH = {
  nodes: [
    { node_id: "a", x: 0, y: 0, enabled: true, config: { kind: "source", plugin_id: "gushi", strategy_id: "s" } },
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
  const zoom = screen.getByRole("button", { name: "恢复 100%" }).textContent;
  expect(zoom).not.toBe("100%");

  for (let i = 0; i < 6; i++) {
    scrollbar = !scrollbar;
    act(() => callbacks.forEach((cb) => cb([], {} as ResizeObserver)));
    expect(screen.getByRole("button", { name: "恢复 100%" }).textContent).toBe(zoom);
  }
});

it("编辑画布允许将节点拖入居中偏移后的上半区，且仅在松手时提交一次坐标", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => (cb(0), 0));
  HTMLElement.prototype.scrollTo = vi.fn();
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(600);
  const onMove = vi.fn();
  const single = {
    nodes: [{ node_id: "a", x: 0, y: 0, enabled: true, config: { kind: "source", plugin_id: "gushi", strategy_id: "s" } }],
    edges: [],
  } as unknown as Graph;

  const { container } = render(
    <Canvas graph={single} kindName={(k) => k} summary={() => "策略A"} selection={undefined} onMove={onMove} />,
  );
  const scroller = container.querySelector(".overflow-auto") as HTMLElement;
  vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600, x: 0, y: 0, toJSON: () => {},
  });

  // 初始 600px 高视口将节点居中在约 y=272px，向上拖 200px 应能移到画布上半区（负图坐标）且拖动中不触发 onMove。
  const node = screen.getByText("策略A");
  fireEvent.pointerDown(node, { button: 0, clientX: 350, clientY: 280 });
  fireEvent.pointerMove(scroller, { clientX: 350, clientY: 180 });
  fireEvent.pointerMove(scroller, { clientX: 350, clientY: 80 });
  expect(onMove).not.toHaveBeenCalled();

  fireEvent.pointerUp(scroller, { clientX: 350, clientY: 80 });
  expect(onMove).toHaveBeenCalledTimes(1);
  const [movedId, , movedY] = onMove.mock.calls[0];
  expect(movedId).toBe("a");
  expect(movedY).toBeLessThan(0);
});

it("运行与编辑画布点选节点仅在松手后触发选中，按下或拖动节点时不会提前弹开抽屉或检查器", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => (cb(0), 0));
  HTMLElement.prototype.scrollTo = vi.fn();
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(600);
  const single = {
    nodes: [{ node_id: "a", x: 0, y: 0, enabled: true, config: { kind: "source", plugin_id: "gushi", strategy_id: "s" } }],
    edges: [],
  } as unknown as Graph;

  // 只读运行画布：pointerDown 不选中，pointerUp 才触发 onSelect
  const onSelectReadOnly = vi.fn();
  const runView = render(
    <Canvas
      graph={single}
      kindName={(k) => k}
      summary={() => "只读节点"}
      selection={undefined}
      onSelect={onSelectReadOnly}
    />,
  );
  const readNode = screen.getByText("只读节点");
  fireEvent.pointerDown(readNode, { button: 0, clientX: 100, clientY: 100 });
  expect(onSelectReadOnly).not.toHaveBeenCalled();
  fireEvent.pointerUp(readNode, { button: 0, clientX: 100, clientY: 100 });
  expect(onSelectReadOnly).toHaveBeenCalledWith({ node: "a" });
  runView.unmount();

  // 编辑画布：拖动节点只提交 onMove，不触发 onSelect；原地点击则在 pointerUp 才触发 onSelect
  const onSelectEdit = vi.fn();
  const onMove = vi.fn();
  const { container } = render(
    <Canvas
      graph={single}
      kindName={(k) => k}
      summary={() => "可拖节点"}
      selection={undefined}
      onSelect={onSelectEdit}
      onMove={onMove}
    />,
  );
  const scroller = container.querySelector(".overflow-auto") as HTMLElement;
  vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600, x: 0, y: 0, toJSON: () => {},
  });
  const editNode = screen.getByText("可拖节点");

  // 拖动超过阈值 -> 只触发 onMove，不弹检查器
  fireEvent.pointerDown(editNode, { button: 0, clientX: 350, clientY: 280 });
  expect(onSelectEdit).not.toHaveBeenCalled();
  fireEvent.pointerMove(scroller, { clientX: 350, clientY: 220 });
  fireEvent.pointerUp(scroller, { clientX: 350, clientY: 220 });
  expect(onMove).toHaveBeenCalledTimes(1);
  expect(onSelectEdit).not.toHaveBeenCalled();

  // 原地点击 -> pointerDown 不触发，pointerUp 才触发 onSelect
  fireEvent.pointerDown(editNode, { button: 0, clientX: 350, clientY: 220 });
  expect(onSelectEdit).not.toHaveBeenCalled();
  fireEvent.pointerUp(editNode, { button: 0, clientX: 350, clientY: 220 });
  expect(onSelectEdit).toHaveBeenCalledWith({ node: "a" });
});
