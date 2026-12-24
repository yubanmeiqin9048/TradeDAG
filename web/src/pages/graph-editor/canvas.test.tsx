import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { defaultConfig, type Graph } from "@/lib/graph";

import { Canvas, nodeHeight, nodeWidth, resolveOverlayLayout, type Overlay } from "./canvas";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const GRAPH = {
  nodes: [
    { node_id: "a", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s" } },
    { node_id: "b", x: 1200, y: 0, enabled: true, name: "", config: { kind: "take", count: 2 } },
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
    nodes: [{ node_id: "a", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s" } }],
    edges: [],
  } as unknown as Graph;

  const { container } = render(
    <Canvas graph={single} kindName={(k) => k} summary={() => "策略A"} selection={undefined} onMove={onMove} />,
  );
  const scroller = container.querySelector("[data-canvas-viewport]") as HTMLElement;
  vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600, x: 0, y: 0, toJSON: () => {},
  });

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
    nodes: [{ node_id: "a", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s" } }],
    edges: [],
  } as unknown as Graph;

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
  const scroller = container.querySelector("[data-canvas-viewport]") as HTMLElement;
  vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600, x: 0, y: 0, toJSON: () => {},
  });
  const editNode = screen.getByText("可拖节点");

  fireEvent.pointerDown(editNode, { button: 0, clientX: 350, clientY: 280 });
  expect(onSelectEdit).not.toHaveBeenCalled();
  fireEvent.pointerMove(scroller, { clientX: 350, clientY: 220 });
  fireEvent.pointerUp(scroller, { clientX: 350, clientY: 220 });
  expect(onMove).toHaveBeenCalledTimes(1);
  expect(onSelectEdit).not.toHaveBeenCalled();

  fireEvent.pointerDown(editNode, { button: 0, clientX: 350, clientY: 220 });
  expect(onSelectEdit).not.toHaveBeenCalled();
  fireEvent.pointerUp(editNode, { button: 0, clientX: 350, clientY: 220 });
  expect(onSelectEdit).toHaveBeenCalledWith({ node: "a" });
});

it("无限画布支持滚轮缩放、Shift 框选、多选整体拖动、拖线建节点与小地图开关", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => (cb(0), 0));
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(600);

  const pair = {
    nodes: [
      { node_id: "a", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s" } },
      { node_id: "b", x: 240, y: 0, enabled: true, name: "", config: { kind: "take", count: 2 } },
    ],
    edges: [
      {
        kind: "data",
        edge_id: "e1",
        source_node_id: "a",
        source_port_id: "out",
        target_node_id: "b",
        target_port_id: "in",
      },
    ],
  } as unknown as Graph;

  const onSelect = vi.fn();
  const onMoveNodes = vi.fn();
  const onDropLink = vi.fn();
  const onQuickAddFrom = vi.fn();

  const { container } = render(
    <Canvas
      graph={pair}
      kindName={(k) => k}
      summary={(id) => (id === "a" ? "起点A" : "截取B")}
      selection={{ nodes: ["a", "b"] }}
      onSelect={onSelect}
      onMoveNodes={onMoveNodes}
      onConnect={vi.fn()}
      onDropLink={onDropLink}
      onQuickAddFrom={onQuickAddFrom}
    />,
  );

  const viewport = container.querySelector("[data-canvas-viewport]") as HTMLElement;
  vi.spyOn(viewport, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600, x: 0, y: 0, toJSON: () => {},
  });

  fireEvent.wheel(viewport, { deltaY: -100, clientX: 400, clientY: 300 });
  expect(screen.getByRole("button", { name: "恢复 100%" }).textContent).toBe("110%");

  const nodeA = screen.getByText("起点A");
  fireEvent.pointerDown(nodeA, { button: 0, clientX: 200, clientY: 200 });
  fireEvent.pointerMove(viewport, { clientX: 288, clientY: 244 });
  fireEvent.pointerUp(viewport, { clientX: 288, clientY: 244 });
  expect(onMoveNodes).toHaveBeenCalledTimes(1);
  expect(onMoveNodes.mock.calls[0][0]).toHaveLength(2);

  const port = screen.getAllByLabelText("拖到下游节点建立数据连线")[0]!;
  fireEvent.pointerDown(port, { button: 0, clientX: 200, clientY: 200 });
  fireEvent.pointerMove(viewport, { clientX: 380, clientY: 220 });
  fireEvent.pointerUp(viewport, { clientX: 380, clientY: 220 });
  expect(onDropLink).toHaveBeenCalledTimes(1);
  expect(onDropLink.mock.calls[0][0]).toBe("a");

  fireEvent.click(screen.getByRole("button", { name: "在「source」右侧追加下游节点" }));
  expect(onQuickAddFrom).toHaveBeenCalledTimes(1);
  expect(onQuickAddFrom.mock.calls[0][0]).toBe("a");

  expect(screen.queryByLabelText("画布小地图")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "显示小地图" }));
  expect(screen.getByLabelText("画布小地图")).toBeInTheDocument();
});

it("差集节点渲染保留名单与排除名单独立输入端口，并按具体端口提交连线", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => (cb(0), 0));
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(600);

  const g: Graph = {
    nodes: [
      { node_id: "src-a", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "a" } },
      { node_id: "src-b", x: 0, y: 120, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "b" } },
      { node_id: "diff", x: 260, y: 40, enabled: true, name: "", config: { kind: "set", operation: "difference" } },
    ],
    edges: [],
  };
  const onConnect = vi.fn();
  const { container } = render(
    <Canvas
      graph={g}
      kindName={(k) => (k === "set" ? "集合运算" : k)}
      summary={() => ""}
      selection={undefined}
      onConnect={onConnect}
    />,
  );

  const srcAOut = container.querySelector("[data-port-node='src-a'][data-port-id='out']") as HTMLElement;
  const srcBOut = container.querySelector("[data-port-node='src-b'][data-port-id='out']") as HTMLElement;
  const minuendPort = container.querySelector("[data-port-node='diff'][data-port-id='minuend']") as HTMLElement;
  const subtrahendPort = container.querySelector("[data-port-node='diff'][data-port-id='subtrahend']") as HTMLElement;
  expect(srcAOut).toBeTruthy();
  expect(minuendPort).toBeTruthy();
  expect(subtrahendPort).toBeTruthy();
  expect(screen.getByText("保留名单")).toBeInTheDocument();
  expect(screen.getByText("排除名单")).toBeInTheDocument();

  fireEvent.pointerDown(srcBOut, { button: 0, clientX: 170, clientY: 140 });
  fireEvent.pointerUp(subtrahendPort, { button: 0, clientX: 260, clientY: 88 });
  expect(onConnect).toHaveBeenLastCalledWith("src-b", "out", "diff", "subtrahend");

  fireEvent.pointerDown(srcAOut, { button: 0, clientX: 170, clientY: 28 });
  fireEvent.pointerUp(minuendPort, { button: 0, clientX: 260, clientY: 64 });
  expect(onConnect).toHaveBeenLastCalledWith("src-a", "out", "diff", "minuend");
});

it("拖线连接时在不可接端口展示重复连线与容量提示，且允许持仓接入差集排除名单", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => (cb(0), 0));
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(600);

  const g: Graph = {
    nodes: [
      { node_id: "src", name: "", x: 40, y: 40, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
      { node_id: "pos", name: "", x: 40, y: 160, enabled: true, config: { kind: "positions", unit_ids: ["u1"] } },
      { node_id: "diff", name: "", x: 260, y: 80, enabled: true, config: { kind: "set", operation: "difference" } },
      { node_id: "sell", name: "", x: 480, y: 80, enabled: true, config: defaultConfig("trade", "sell") },
    ],
    edges: [
      {
        edge_id: "e-min",
        source_node_id: "src",
        source_port_id: "out",
        target_node_id: "diff",
        target_port_id: "minuend",
        kind: "data",
      },
    ],
  };

  const onConnect = vi.fn();
  const { container } = render(
    <Canvas
      graph={g}
      kindName={(k) => ({ source: "选股来源", positions: "持仓", set: "集合运算", sell: "卖出" }[k] ?? k)}
      summary={() => ""}
      selection={undefined}
      onConnect={onConnect}
    />,
  );

  const srcOut = container.querySelector("[data-port-node='src'][data-port-id='out']") as HTMLElement;
  const posOut = container.querySelector("[data-port-node='pos'][data-port-id='out']") as HTMLElement;
  const minuendIn = container.querySelector("[data-port-node='diff'][data-port-id='minuend']") as HTMLElement;
  const subtrahendIn = container.querySelector("[data-port-node='diff'][data-port-id='subtrahend']") as HTMLElement;
  const sellIn = container.querySelector("[data-port-node='sell'][data-port-id='in']") as HTMLElement;

  fireEvent.pointerDown(srcOut, { button: 0, clientX: 160, clientY: 60 });
  // 前端连线校验只做结构检查，语义归属由后端 /inspect 裁决
  expect(sellIn.getAttribute("data-port-hint")).toBeNull();
  expect(minuendIn.getAttribute("data-port-hint")).toContain("同一对端口不能重复连线");
  expect(minuendIn.getAttribute("title")).toContain("同一对端口不能重复连线");
  expect(subtrahendIn.getAttribute("data-port-hint")).toBeNull();
  fireEvent.pointerUp(window, { button: 0, clientX: 480, clientY: 100 });
  expect(onConnect).not.toHaveBeenCalled();

  fireEvent.pointerDown(posOut, { button: 0, clientX: 160, clientY: 180 });
  expect(minuendIn.getAttribute("data-port-hint")).toContain("保留名单");
  expect(subtrahendIn.getAttribute("data-port-hint")).toBeNull();
  fireEvent.pointerUp(subtrahendIn, { button: 0, clientX: 260, clientY: 104 });
  expect(onConnect).toHaveBeenLastCalledWith("pos", "out", "diff", "subtrahend");
});

it("条件分流节点按规则数动态增高，展示序号/名称/摘要/接线点，支持点击定位、双击改名、拖动调序与特殊出口显隐", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => (cb(0), 0));
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(600);

  const twoRulesGraph: Graph = {
    nodes: [
      {
        node_id: "rt",
        x: 120,
        y: 80,
        enabled: true,
        name: "",
        config: {
          kind: "route", flow_mode: "stocks",
          match_mode: "exclusive",
          show_other: true,
          show_incomputable: false, unit_ids: [],
          rules: [
            {
              port_id: "tier-20",
              name: "高收益",
              custom_name: true, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [
                  { kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 20 , unit: "number"}, upper: null } },
                ],
              },
            },
            {
              port_id: "tier-10",
              name: "次级档",
              custom_name: false, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [
                  { kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 10 , unit: "number"}, upper: null } },
                ],
              },
            },
          ],
        },
      },
    ],
    edges: [],
  };

  const onSelect = vi.fn();
  const onAddRouteRule = vi.fn();
  const onReorderRouteRules = vi.fn();
  const onRenameRouteRule = vi.fn();

  const { container, rerender } = render(
    <Canvas
      graph={twoRulesGraph}
      kindName={(k) => (k === "route" ? "条件分流" : k)}
      summary={() => "2 条规则 + 其他"}
      selection={undefined}
      onSelect={onSelect}
      onConnect={vi.fn()}
      onAddRouteRule={onAddRouteRule}
      onReorderRouteRules={onReorderRouteRules}
      onRenameRouteRule={onRenameRouteRule}
    />,
  );

  const card = container.querySelector("[data-canvas-node='rt']") as HTMLElement;
  const height2 = Number.parseFloat(card.style.height);
  expect(height2).toBeGreaterThan(100);

  const rows = [...card.querySelectorAll("[data-route-row]")].map((el) => el.getAttribute("data-route-row"));
  expect(rows).toEqual(["tier-20", "tier-10", "other"]);
  expect(screen.getByText("1")).toBeInTheDocument();
  expect(screen.getByText("2")).toBeInTheDocument();
  expect(screen.getByText("高收益")).toBeInTheDocument();
  expect(screen.getByText("次级档")).toBeInTheDocument();
  expect(screen.queryByText("排序得分 ≥ 20")).not.toBeInTheDocument();
  expect(card.querySelector("[data-route-row='tier-20']")?.getAttribute("data-rule-summary")).toBe("排序得分 ≥ 20");
  expect(card.querySelector("[data-route-row='tier-10']")?.getAttribute("data-rule-summary")).toBe("排序得分 ≥ 10");
  expect(container.querySelector("[data-port-node='rt'][data-port-id='tier-20']")).toBeTruthy();
  expect(container.querySelector("[data-port-node='rt'][data-port-id='tier-10']")).toBeTruthy();
  expect(container.querySelector("[data-port-node='rt'][data-port-id='other']")).toBeTruthy();

  const row2 = card.querySelector("[data-route-row='tier-10']") as HTMLElement;
  fireEvent.pointerDown(row2, { button: 0, clientX: 200, clientY: 160 });
  fireEvent.pointerUp(row2, { button: 0, clientX: 200, clientY: 160 });
  expect(onSelect).toHaveBeenLastCalledWith({ node: "rt", portId: "tier-10" });

  fireEvent.doubleClick(screen.getByText("高收益"));
  const renameInput = screen.getByRole("textbox", { name: "重命名规则" });
  fireEvent.change(renameInput, { target: { value: "核心止盈" } });
  fireEvent.keyDown(renameInput, { key: "Enter" });
  expect(onRenameRouteRule).toHaveBeenCalledWith("rt", "tier-20", "核心止盈");

  const dragHandle2 = card.querySelector("[data-rule-drag-handle='tier-10']") as HTMLElement;
  const row1 = card.querySelector("[data-route-row='tier-20']") as HTMLElement;
  fireEvent.dragStart(dragHandle2);
  fireEvent.dragOver(row1);
  fireEvent.drop(row1);
  expect(onReorderRouteRules).toHaveBeenCalledWith("rt", 1, 0);

  fireEvent.click(screen.getByRole("button", { name: "添加分流规则" }));
  expect(onAddRouteRule).toHaveBeenCalledWith("rt");

  const threeRulesGraph: Graph = {
    ...twoRulesGraph,
    nodes: [
      {
        ...twoRulesGraph.nodes[0]!,
        config: {
          kind: "route", flow_mode: "stocks",
          match_mode: "exclusive",
          show_other: true,
          show_incomputable: false, unit_ids: [],
          rules: [
            ...(twoRulesGraph.nodes[0]!.config.kind === "route" ? twoRulesGraph.nodes[0]!.config.rules : []),
            {
              port_id: "tier-5",
              name: "兜底前",
              custom_name: false, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [
                  { kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 5 , unit: "number"}, upper: null } },
                ],
              },
            },
          ],
        },
      },
    ],
  };
  rerender(
    <Canvas
      graph={threeRulesGraph}
      kindName={(k) => (k === "route" ? "条件分流" : k)}
      summary={() => "3 条规则 + 其他"}
      selection={undefined}
      onSelect={onSelect}
      onConnect={vi.fn()}
    />,
  );
  const height3 = Number.parseFloat((container.querySelector("[data-canvas-node='rt']") as HTMLElement).style.height);
  expect(height3).toBeGreaterThan(height2);

  const hiddenUnconnected: Graph = {
    ...twoRulesGraph,
    nodes: [
      {
        ...twoRulesGraph.nodes[0]!,
        config: {
          ...(twoRulesGraph.nodes[0]!.config as Extract<Graph["nodes"][number]["config"], { kind: "route" }>),
          show_other: false,
        },
      },
    ],
    edges: [],
  };
  rerender(
    <Canvas
      graph={hiddenUnconnected}
      kindName={(k) => (k === "route" ? "条件分流" : k)}
      summary={() => "2 条规则"}
      selection={undefined}
      onSelect={onSelect}
      onConnect={vi.fn()}
    />,
  );
  expect(container.querySelector("[data-port-node='rt'][data-port-id='other']")).toBeNull();
  const heightHidden = Number.parseFloat(
    (container.querySelector("[data-canvas-node='rt']") as HTMLElement).style.height,
  );
  expect(heightHidden).toBeLessThan(height2);

  const hiddenConnected: Graph = {
    ...hiddenUnconnected,
    nodes: [
      ...hiddenUnconnected.nodes,
      { node_id: "tk", x: 420, y: 120, enabled: true, name: "", config: { kind: "take", count: 3 } },
    ],
    edges: [
      {
        kind: "data",
        edge_id: "e-other",
        source_node_id: "rt",
        source_port_id: "other",
        target_node_id: "tk",
        target_port_id: "in",
      },
    ],
  };
  rerender(
    <Canvas
      graph={hiddenConnected}
      kindName={(k) => (k === "route" ? "条件分流" : k)}
      summary={() => "2 条规则 + 其他"}
      selection={undefined}
      onSelect={onSelect}
      onConnect={vi.fn()}
    />,
  );
  expect(container.querySelector("[data-port-node='rt'][data-port-id='other']")).toBeTruthy();
});

it("同一分流多个出口接入同一集合运算渲染独立曲线、支持独立点选并可继续从其他出口接线", () => {
  const onSelect = vi.fn();
  const onConnect = vi.fn();
  const graph: Graph = {
    nodes: [
      {
        node_id: "rt",
        x: 120,
        y: 100,
        enabled: true,
        name: "",
        config: {
          kind: "route", flow_mode: "stocks",
          match_mode: "exclusive",
          show_other: true,
          show_incomputable: false, unit_ids: [],
          rules: [
            {
              port_id: "tier-20",
              name: "高档",
              custom_name: false, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 20 , unit: "number"}, upper: null } }],
              },
            },
            {
              port_id: "tier-10",
              name: "中档",
              custom_name: false, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 10 , unit: "number"}, upper: null } }],
              },
            },
          ],
        },
      },
      { node_id: "u", x: 420, y: 80, enabled: true, name: "", config: { kind: "set", operation: "union" } },
      { node_id: "diff", x: 420, y: 200, enabled: true, name: "", config: { kind: "set", operation: "difference" } },
    ],
    edges: [
      { kind: "data", edge_id: "e-u1", source_node_id: "rt", source_port_id: "tier-20", target_node_id: "u", target_port_id: "in" },
      { kind: "data", edge_id: "e-u2", source_node_id: "rt", source_port_id: "tier-10", target_node_id: "u", target_port_id: "in" },
      { kind: "data", edge_id: "e-d1", source_node_id: "rt", source_port_id: "tier-20", target_node_id: "diff", target_port_id: "minuend" },
      { kind: "data", edge_id: "e-d2", source_node_id: "rt", source_port_id: "tier-10", target_node_id: "diff", target_port_id: "subtrahend" },
    ],
  };

  const { container } = render(
    <Canvas
      graph={graph}
      kindName={(k) => k}
      summary={() => ""}
      selection={undefined}
      onSelect={onSelect}
      onConnect={onConnect}
    />,
  );

  const edgeIds = ["e-u1", "e-u2", "e-d1", "e-d2"];
  const paths = edgeIds.map((id) => {
    const group = container.querySelector(`[data-edge-id='${id}']`) as SVGGElement | null;
    expect(group).not.toBeNull();
    return group!.querySelector("path")?.getAttribute("d");
  });
  expect(new Set(paths).size).toBe(4);

  const gU2 = container.querySelector("[data-edge-id='e-u2']") as SVGGElement;
  fireEvent.pointerDown(gU2, { button: 0, clientX: 350, clientY: 160 });
  fireEvent.pointerUp(gU2, { button: 0, clientX: 350, clientY: 160 });
  expect(onSelect).toHaveBeenLastCalledWith({ edge: "e-u2" });

  const subPort = container.querySelector("[data-port-node='diff'][data-port-id='subtrahend']") as HTMLElement;
  const otherPort = container.querySelector("[data-port-node='rt'][data-port-id='other']") as HTMLElement;
  fireEvent.pointerDown(otherPort, { button: 0, clientX: 320, clientY: 230 });
  fireEvent.pointerUp(subPort, { button: 0, clientX: 418, clientY: 248 });
  expect(onConnect).toHaveBeenLastCalledWith("rt", "other", "diff", "subtrahend");
});

it("运行画布展示条件分流输入数、各出口数量与占比、异常标识、零命中弱化可查、未连接统计、空输入安全比例及成员路径高亮", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  const onSelect = vi.fn();
  const graph: Graph = {
    nodes: [
      { node_id: "src", x: 0, y: 120, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s" } },
      {
        node_id: "rt",
        x: 240,
        y: 60,
        enabled: true,
        name: "",
        config: {
          kind: "route", flow_mode: "stocks",
          match_mode: "exclusive",
          show_other: true,
          show_incomputable: false, unit_ids: [],
          rules: [
            {
              port_id: "r1",
              name: "高档",
              custom_name: true, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 20 , unit: "number"}, upper: null } }],
              },
            },
            {
              port_id: "r_zero",
              name: "零命中档",
              custom_name: true, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 99 , unit: "number"}, upper: null } }],
              },
            },
            {
              port_id: "r_unconn",
              name: "未连档",
              custom_name: true, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 10 , unit: "number"}, upper: null } }],
              },
            },
          ],
        },
      },
      {
        node_id: "rt_empty",
        x: 240,
        y: 340,
        enabled: true,
        name: "",
        config: {
          kind: "route", flow_mode: "stocks",
          match_mode: "exclusive",
          show_other: true,
          show_incomputable: false, unit_ids: [],
          rules: [
            {
              port_id: "e1",
              name: "空输入规则",
              custom_name: true, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 1 , unit: "number"}, upper: null } }],
              },
            },
          ],
        },
      },
      { node_id: "t1", x: 540, y: 80, enabled: true, name: "", config: { kind: "take", count: 5 } },
    ],
    edges: [
      { kind: "data", edge_id: "e-src-rt", source_node_id: "src", source_port_id: "out", target_node_id: "rt", target_port_id: "in" },
      { kind: "data", edge_id: "e-rt-t1", source_node_id: "rt", source_port_id: "r1", target_node_id: "t1", target_port_id: "in" },
      { kind: "data", edge_id: "e-zero-empty", source_node_id: "rt", source_port_id: "r_zero", target_node_id: "rt_empty", target_port_id: "in" },
    ],
  };

  const overlay = new Map<string, Overlay>([
    ["src", { tone: "ok" as const, count: "候选 4", inputTotal: 4, known: true }],
    [
      "rt",
      {
        tone: "warn" as const,
        count: "已分流 3",
        inputTotal: 4,
        known: true,
        abnormal: true,
        ports: {
          r1: { portId: "r1", total: 1, skippedTotal: 1, status: "partial" as const, ratioPercent: 25, connected: true },
          r_zero: { portId: "r_zero", total: 0, skippedTotal: 1, status: "partial" as const, ratioPercent: 0, connected: true },
          r_unconn: { portId: "r_unconn", total: 1, skippedTotal: 1, status: "partial" as const, ratioPercent: 25, connected: false },
          other: { portId: "other", total: 1, skippedTotal: 1, status: "partial" as const, ratioPercent: 25, connected: false },
          incomputable: { portId: "incomputable", total: 1, skippedTotal: 0, status: "succeeded" as const, ratioPercent: 25, connected: false, abnormal: true },
        },
      },
    ],
    [
      "rt_empty",
      {
        tone: "ok" as const,
        count: "已分流 0",
        inputTotal: 0,
        known: true,
        ports: {
          e1: { portId: "e1", total: 0, skippedTotal: 0, status: "succeeded" as const, connected: false },
          other: { portId: "other", total: 0, skippedTotal: 0, status: "succeeded" as const, connected: false },
          incomputable: { portId: "incomputable", total: 0, skippedTotal: 0, status: "succeeded" as const, connected: false },
        },
      },
    ],
    ["t1", { tone: "ok" as const, count: "保留 1", inputTotal: 1, known: true }],
  ]);

  const highlight = {
    nodeIds: new Set(["src", "rt", "t1"]),
    portKeys: new Set(["src:out", "rt:r1"]),
    edgeIds: new Set(["e-src-rt", "e-rt-t1"]),
    label: "SH600001",
  };

  const { container } = render(
    <Canvas
      graph={graph}
      kindName={(k) => (k === "route" ? "条件分流" : k)}
      summary={() => ""}
      selection={undefined}
      overlay={overlay}
      highlight={highlight}
      onSelect={onSelect}
    />,
  );

  const rtCard = container.querySelector("[data-canvas-node='rt']") as HTMLElement;
  expect(rtCard.textContent).toContain("输入 4");
  expect(rtCard.querySelector("[data-abnormal-badge='true']")).not.toBeNull();
  const r1Row = rtCard.querySelector("[data-route-row='r1']") as HTMLElement;
  expect(r1Row.textContent).toContain("1");
  expect(r1Row.textContent).toContain("25%");
  const zeroRow = rtCard.querySelector("[data-route-row='r_zero']") as HTMLElement;
  expect(zeroRow.getAttribute("data-zero-hit")).toBe("true");
  expect(zeroRow.textContent).toContain("0");
  expect(zeroRow.textContent).toContain("0%");
  const unconnRow = rtCard.querySelector("[data-route-row='r_unconn']") as HTMLElement;
  expect(unconnRow.textContent).toContain("未连");
  expect(unconnRow.textContent).toContain("1");
  expect(unconnRow.textContent).toContain("25%");
  const incRow = rtCard.querySelector("[data-route-row='incomputable']") as HTMLElement;
  expect(incRow).not.toBeNull();
  expect(incRow.textContent).toContain("1");
  expect(incRow.textContent).toContain("25%");

  fireEvent.pointerDown(zeroRow, { button: 0, clientX: 280, clientY: 160 });
  fireEvent.pointerUp(zeroRow, { button: 0, clientX: 280, clientY: 160 });
  expect(onSelect).toHaveBeenLastCalledWith({ node: "rt", portId: "r_zero" });

  fireEvent.pointerDown(unconnRow, { button: 0, clientX: 280, clientY: 200 });
  fireEvent.pointerUp(unconnRow, { button: 0, clientX: 280, clientY: 200 });
  expect(onSelect).toHaveBeenLastCalledWith({ node: "rt", portId: "r_unconn" });

  const emptyCard = container.querySelector("[data-canvas-node='rt_empty']") as HTMLElement;
  expect(emptyCard.textContent).toContain("输入 0");
  expect(emptyCard.textContent).not.toContain("NaN");
  expect(emptyCard.textContent).not.toContain("Infinity");

  expect(rtCard.getAttribute("data-path-active")).toBe("true");
  expect(r1Row.getAttribute("data-port-path-active")).toBe("true");
  expect(emptyCard.getAttribute("data-path-dimmed")).toBe("true");
  expect(container.querySelector("[data-edge-id='e-rt-t1']")?.getAttribute("data-edge-path-active")).toBe("true");
  expect(container.querySelector("[data-edge-id='e-zero-empty']")?.getAttribute("data-edge-path-dimmed")).toBe("true");
});

it("普通节点与单规则条件分流共享统一高度与主端口基线，同行主链路连线保持水平笔直且短间距不倒折", () => {
  const graph: Graph = {
    nodes: [
      { node_id: "src", x: 0, y: 100, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s" } },
      {
        node_id: "rt",
        x: 224,
        y: 100,
        enabled: true,
        name: "",
        config: {
          kind: "route", flow_mode: "stocks",
          match_mode: "exclusive",
          show_other: false,
          show_incomputable: false, unit_ids: [],
          rules: [
            {
              port_id: "r1",
              name: "筛选通过",
              custom_name: false, pass_mode: "every_match" as const,
              condition: {
                kind: "group",
                combine: "all",
                items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 0 , unit: "number"}, upper: null } }],
              },
            },
          ],
        },
      },
      { node_id: "tk", x: 448, y: 100, enabled: true, name: "", config: { kind: "take", count: 2 } },
    ],
    edges: [
      { kind: "data", edge_id: "e1", source_node_id: "src", source_port_id: "out", target_node_id: "rt", target_port_id: "in" },
      { kind: "data", edge_id: "e2", source_node_id: "rt", source_port_id: "r1", target_node_id: "tk", target_port_id: "in" },
    ],
  };

  const { container } = render(
    <Canvas
      graph={graph}
      kindName={(k) => k}
      summary={(id) => (id === "src" ? "选股来源" : "取前 2 只")}
      selection={undefined}
    />,
  );

  const srcCard = container.querySelector("[data-canvas-node='src']") as HTMLElement;
  const rtCard = container.querySelector("[data-canvas-node='rt']") as HTMLElement;
  const tkCard = container.querySelector("[data-canvas-node='tk']") as HTMLElement;
  expect(srcCard.style.height).toBe(rtCard.style.height);
  expect(rtCard.style.height).toBe(tkCard.style.height);

  for (const edgeId of ["e1", "e2"]) {
    const path = container.querySelector(`[data-edge-id='${edgeId}'] path:last-of-type`)?.getAttribute("d") ?? "";
    const match = path.match(/^M([\d.-]+),([\d.-]+) C([\d.-]+),([\d.-]+) ([\d.-]+),([\d.-]+) ([\d.-]+),([\d.-]+)$/);
    expect(match).not.toBeNull();
    const [, x1, y1, cx1, cy1, cx2, cy2, x2, y2] = match!.map(Number);
    expect(y1).toBe(y2);
    expect(cy1).toBe(y1);
    expect(cy2).toBe(y2);
    expect(cx1).toBeLessThanOrEqual(x2!);
    expect(cx2).toBeGreaterThanOrEqual(x1!);
  }
});

it("编辑画布悬停或选中连线在中点展示快捷删除按钮并支持右键连线菜单，只读画布不展示删除按钮", () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  const onSelect = vi.fn();
  const onDeleteEdge = vi.fn();
  const onContextMenu = vi.fn();
  const graph: Graph = {
    nodes: [
      { node_id: "a", x: 0, y: 100, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s" } },
      { node_id: "b", x: 320, y: 100, enabled: true, name: "", config: { kind: "take", count: 2 } },
    ],
    edges: [
      { kind: "data", edge_id: "e1", source_node_id: "a", source_port_id: "out", target_node_id: "b", target_port_id: "in" },
    ],
  };

  const ro = render(
    <Canvas
      graph={graph}
      kindName={(k) => k}
      summary={() => ""}
      selection={{ edge: "e1" }}
    />,
  );
  expect(ro.container.querySelector("[data-edge-delete='e1']")).toBeNull();
  ro.unmount();

  const { container, rerender } = render(
    <Canvas
      graph={graph}
      kindName={(k) => k}
      summary={() => ""}
      selection={undefined}
      onSelect={onSelect}
      onDeleteEdge={onDeleteEdge}
      onContextMenu={onContextMenu}
    />,
  );
  expect(container.querySelector("[data-edge-delete='e1']")).toBeNull();

  const edgeGroup = container.querySelector("[data-edge-id='e1']") as SVGGElement;
  fireEvent.mouseEnter(edgeGroup);
  const delBtn = container.querySelector("[data-edge-delete='e1']") as HTMLButtonElement;
  expect(delBtn).not.toBeNull();

  fireEvent.mouseLeave(edgeGroup, { relatedTarget: delBtn });
  fireEvent.mouseEnter(delBtn);
  expect(container.querySelector("[data-edge-delete='e1']")).not.toBeNull();
  expect(edgeGroup.querySelector("path:last-of-type")?.getAttribute("class")).toContain("stroke-destructive");

  fireEvent.pointerDown(delBtn, { button: 0 });
  fireEvent.click(delBtn);
  expect(onDeleteEdge).toHaveBeenCalledWith("e1");
  expect(onSelect).not.toHaveBeenCalled();

  fireEvent.contextMenu(edgeGroup, { clientX: 240, clientY: 130 });
  expect(onSelect).toHaveBeenLastCalledWith({ edge: "e1" });
  expect(onContextMenu).toHaveBeenLastCalledWith(
    expect.objectContaining({ kind: "edge", edgeId: "e1", clientX: 240, clientY: 130 }),
  );

  rerender(
    <Canvas
      graph={graph}
      kindName={(k) => k}
      summary={() => ""}
      selection={{ edge: "e1" }}
      onSelect={onSelect}
      onDeleteEdge={onDeleteEdge}
      onContextMenu={onContextMenu}
    />,
  );
  expect(container.querySelector("[data-edge-delete='e1']")).not.toBeNull();
});

it("运行画布展开条件分流全部出口时自动避让下方整排与右侧紧邻节点，保持水平对齐且不遮盖", () => {
  const mkRoute = (id: string, x: number, y: number): Graph["nodes"][number] => ({
    node_id: id,
    x,
    y,
    enabled: true,
    name: "",
    config: {
      kind: "route", flow_mode: "stocks",
      match_mode: "exclusive",
      show_other: false,
      show_incomputable: false, unit_ids: [],
      rules: [
        {
          port_id: "r1",
          name: "板块排除",
          custom_name: false, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 0 , unit: "number"}, upper: null } }],
          },
        },
      ],
    },
  });

  const graph: Graph = {
    nodes: [
      { node_id: "tk1", x: 200, y: 100, enabled: true, name: "", config: { kind: "take", count: 2 } },
      mkRoute("rt1", 420, 100),
      { node_id: "buy1", x: 650, y: 100, enabled: true, name: "", config: defaultConfig("trade", "buy") },
      { node_id: "tk2", x: 200, y: 200, enabled: true, name: "", config: { kind: "take", count: 2 } },
      mkRoute("rt2", 420, 200),
      { node_id: "tk3", x: 200, y: 300, enabled: true, name: "", config: { kind: "take", count: 2 } },
      mkRoute("rt3", 420, 300),
    ],
    edges: [
      { kind: "data", edge_id: "e1", source_node_id: "tk1", source_port_id: "out", target_node_id: "rt1", target_port_id: "in" },
      { kind: "data", edge_id: "e2", source_node_id: "rt1", source_port_id: "r1", target_node_id: "buy1", target_port_id: "in" },
      { kind: "data", edge_id: "e3", source_node_id: "tk2", source_port_id: "out", target_node_id: "rt2", target_port_id: "in" },
      { kind: "data", edge_id: "e4", source_node_id: "tk3", source_port_id: "out", target_node_id: "rt3", target_port_id: "in" },
    ],
  };

  const makePorts = (): Overlay["ports"] => ({
    r1: { portId: "r1", total: 1, skippedTotal: 0, status: "succeeded", ratioPercent: 50, connected: true },
    other: { portId: "other", total: 1, skippedTotal: 0, status: "succeeded", ratioPercent: 50, connected: false },
    incomputable: { portId: "incomputable", total: 0, skippedTotal: 0, status: "succeeded", ratioPercent: 0, connected: false },
  });

  const overlay = new Map<string, Overlay>([
    ["rt1", { tone: "ok", label: "已分流", count: "2", ports: makePorts() }],
    ["rt2", { tone: "ok", label: "已分流", count: "2", ports: makePorts() }],
    ["rt3", { tone: "ok", label: "已分流", count: "2", ports: makePorts() }],
  ]);

  expect(resolveOverlayLayout(graph.nodes, graph.edges)).toBe(graph.nodes);

  const resolved = resolveOverlayLayout(graph.nodes, graph.edges, overlay);
  const byId = new Map(resolved.map((n) => [n.node_id, n]));
  const rt1 = byId.get("rt1")!;
  const rt2 = byId.get("rt2")!;
  const rt3 = byId.get("rt3")!;
  const tk2 = byId.get("tk2")!;
  const tk3 = byId.get("tk3")!;
  const buy1 = byId.get("buy1")!;

  const rtRunH = nodeHeight(rt1, graph.edges, true);
  const rtRunW = nodeWidth(rt1, true);

  expect(rt2.y).toBeGreaterThanOrEqual(rt1.y + rtRunH + 36);
  expect(rt3.y).toBeGreaterThanOrEqual(rt2.y + rtRunH + 36);
  expect(tk2.y).toBe(rt2.y);
  expect(tk3.y).toBe(rt3.y);
  expect(buy1.x).toBeGreaterThanOrEqual(rt1.x + rtRunW + 36);
  expect(buy1.y).toBe(rt1.y);
});

it("多出口分流节点的每个可见出口均提供独立「＋」按钮并传回对应端口身份", () => {
  const onQuickAddFrom = vi.fn();
  const graph: Graph = {
    nodes: [
      {
        node_id: "rt",
        x: 120,
        y: 80,
        enabled: true,
        name: "涨幅分流",
        config: {
          kind: "route", flow_mode: "stocks",
          match_mode: "exclusive",
          show_other: true,
          show_incomputable: false, unit_ids: [],
          rules: [
            {
              port_id: "r1",
              name: "强势股",
              custom_name: true, pass_mode: "every_match" as const,
              condition: { kind: "group", combine: "all", items: [] },
            },
          ],
        },
      },
    ],
    edges: [],
  };
  const { container } = render(
    <Canvas
      graph={graph}
      kindName={(k) => k}
      summary={() => ""}
      selection={{ node: "rt" }}
      onSelect={() => {}}
      onConnect={() => {}}
      onQuickAddFrom={onQuickAddFrom}
    />,
  );

  expect(screen.getByText("涨幅分流")).toBeInTheDocument();
  const r1Add = container.querySelector("[data-port-add='r1']") as HTMLButtonElement;
  const otherAdd = container.querySelector("[data-port-add='other']") as HTMLButtonElement;
  expect(r1Add).not.toBeNull();
  expect(otherAdd).not.toBeNull();

  fireEvent.click(r1Add);
  fireEvent.click(otherAdd);
  expect(onQuickAddFrom).toHaveBeenCalledTimes(2);
  expect(onQuickAddFrom.mock.calls[0]![0]).toBe("rt");
  expect(onQuickAddFrom.mock.calls[0]![2]).toBe("r1");
  expect(onQuickAddFrom.mock.calls[1]![0]).toBe("rt");
  expect(onQuickAddFrom.mock.calls[1]![2]).toBe("other");
});

