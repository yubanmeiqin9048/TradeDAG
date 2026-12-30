import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { NodeType } from "@/shared/api/resources";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { getNodeTypes } from "@/shared/lib/field-catalog";
import { ROUTE_NODE_W, defaultConfig, hasNodeCollisions, type Graph } from "@/features/workflow-editor/lib/graph";

import { Canvas, nodeHeight, nodeWidth, type Overlay } from "./canvas";
import { QuickNodePalette } from "./quick-node-palette";

afterEach(() => {
  vi.restoreAllMocks();
});

const SAMPLE_GRAPH: Graph = {
  nodes: [
    {
      node_id: "t1",
      x: 40,
      y: 80,
      enabled: true,
      name: "早盘定时",
      config: {
        kind: "trigger",
        name: "早盘定时",
        schedule: { mode: "daily", times: ["09:26:00"] },
        run_seconds: 120,
        result_seconds: 600,
        plan_seconds: 60,
      },
    },
    {
      node_id: "s1",
      x: 368,
      y: 80,
      enabled: true,
      name: "龙头池",
      config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" },
    },
    {
      node_id: "r1",
      x: 696,
      y: 80,
      enabled: true,
      name: "强势筛选",
      config: defaultConfig("route"),
    },
  ],
  edges: [
    {
      edge_id: "e-start",
      kind: "start",
      source_node_id: "t1",
      source_port_id: "start",
      target_node_id: "s1",
      target_port_id: "start",
    },
    {
      edge_id: "e-data",
      kind: "data",
      source_node_id: "s1",
      source_port_id: "out",
      target_node_id: "r1",
      target_port_id: "in",
    },
  ],
  annotations: [
    {
      annotation_id: "grp-1",
      kind: "group",
      x: 16,
      y: 24,
      width: 600,
      height: 240,
      title: "早盘竞价区",
      body: "09:26 自动筛选",
      color: "indigo",
    },
    {
      annotation_id: "note-1",
      kind: "note",
      x: 696,
      y: 280,
      width: 240,
      height: 120,
      title: "风控备忘",
      body: "单票仓位上限 20%",
      color: "amber",
    },
  ],
};

function renderCanvas(props: Partial<Parameters<typeof Canvas>[0]> = {}) {
  return render(
    <TooltipProvider>
      <div style={{ width: 1200, height: 800 }}>
        <Canvas
          graph={SAMPLE_GRAPH}
          kindName={(k) => k}
          summary={(id) => `摘要-${id}`}
          summaryLines={(id) => ({ primary: `主摘要-${id}`, secondary: `副摘要-${id}` })}
          selection={undefined}
          {...props}
        />
      </div>
    </TooltipProvider>,
  );
}

it("宽节点卡片渲染微凹数据井、低眩光类目语义图标、外框中线端口与分组/便签注释", () => {
  const { container } = renderCanvas({
    editable: true,
    onAddRouteRule: vi.fn(),
    onQuickAddFrom: vi.fn(),
    topLeftPanel: <div data-testid="custom-top-left">工具坞插槽</div>,
  });

  expect(screen.getByText("早盘定时")).toBeInTheDocument();
  expect(screen.getByText("主摘要-s1")).toBeInTheDocument();
  expect(screen.getByText("副摘要-s1")).toBeInTheDocument();
  expect(screen.getByText("强势筛选")).toBeInTheDocument();
  expect(screen.getByTestId("custom-top-left")).toBeInTheDocument();
  expect(screen.getByText("早盘竞价区")).toBeInTheDocument();
  expect(screen.getByText("风控备忘")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "添加分流规则" })).toBeInTheDocument();

  expect(container.querySelector('[data-canvas-node="t1"] .bg-node-trigger-bg')).not.toBeNull();
  expect(container.querySelector('[data-canvas-node="s1"] .bg-node-fetch-bg')).not.toBeNull();
  expect(container.querySelector('[data-canvas-node="r1"] .bg-node-route-bg')).not.toBeNull();

  const groupRfNode = container.querySelector(".react-flow__node.tradedag-group-node") as HTMLElement;
  expect(groupRfNode).not.toBeNull();
  expect(groupRfNode.style.pointerEvents).toBe("none");
  const groupBody = container.querySelector('[data-canvas-annotation="grp-1"]');
  expect(groupBody).toHaveClass("pointer-events-none");
  const groupHeader = container.querySelector('[data-group-header="grp-1"]') as HTMLElement;
  expect(groupHeader).toHaveClass("tradedag-group-drag-handle");
  expect(groupHeader).toHaveClass("pointer-events-auto");

  fireEvent.doubleClick(groupHeader);
  expect(screen.getByDisplayValue("早盘竞价区")).toBeInTheDocument();

  const noteCard = container.querySelector('[data-canvas-annotation="note-1"]') as HTMLElement;
  expect(noteCard).toHaveClass("cursor-grab");
  fireEvent.doubleClick(noteCard);
  expect(screen.getByDisplayValue("风控备忘")).toBeInTheDocument();
  expect(screen.getByDisplayValue("单票仓位上限 20%")).toBeInTheDocument();

  const routePortHandle = container.querySelector(
    '[data-port-node="r1"][data-port-id="rule-1"]',
  ) as HTMLElement;
  expect(routePortHandle).not.toBeNull();
  expect(routePortHandle.style.right).toBe("");
});

it("交易节点在抬头右侧直接区分人工确认与自动确认，且不遮挡悬停试运行按钮", () => {
  const tradeGraph: Graph = {
    nodes: [
      {
        node_id: "trade-manual",
        x: 40,
        y: 80,
        enabled: true,
        name: "主仓开仓",
        config: {
          kind: "trade",
          action: "buy",
          unit_scope: "fixed",
          unit_ids: ["u-1"],
          sizing: { mode: "fixed_shares", value: { kind: "constant", value: 200, unit: "shares" }, direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false },
          rule: {
            priority: 0,
            pricing: { mode: "counterparty", rank: 1, price: null, value: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
            confirmation: "manual",
            shortage_policy: "best_effort",
            opening_auction: false,
            closing_auction: false,
            pre_submit: false,
          },
        },
      },
      {
        node_id: "trade-auto",
        x: 340,
        y: 80,
        enabled: true,
        name: "止损卖出",
        config: {
          kind: "trade",
          action: "sell",
          unit_scope: "inherit",
          unit_ids: [],
          sizing: { mode: "all", value: null, direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false },
          rule: {
            priority: 0,
            pricing: { mode: "counterparty", rank: 1, price: null, value: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
            confirmation: "auto",
            shortage_policy: "best_effort",
            opening_auction: false,
            closing_auction: false,
            pre_submit: false,
          },
        },
      },
    ],
    edges: [],
    annotations: [],
  };

  const onRunToNode = vi.fn();
  const { container } = renderCanvas({
    graph: tradeGraph,
    editable: true,
    onRunToNode,
  });

  const manualBadge = container.querySelector(
    '[data-canvas-node="trade-manual"] [data-trade-confirmation="manual"]',
  ) as HTMLElement;
  expect(manualBadge).not.toBeNull();
  expect(manualBadge).toHaveTextContent("人工确认");
  expect(manualBadge.className).toContain("bg-inset/85");

  const autoBadge = container.querySelector(
    '[data-canvas-node="trade-auto"] [data-trade-confirmation="auto"]',
  ) as HTMLElement;
  expect(autoBadge).not.toBeNull();
  expect(autoBadge).toHaveTextContent("自动确认");
  expect(autoBadge.className).toContain("bg-info/10");
  expect(autoBadge.className).toContain("text-info-fg");

  fireEvent.click(screen.getByRole("button", { name: "试运行到 止损卖出" }));
  expect(onRunToNode).toHaveBeenCalledWith("trade-auto");
});

it("只读回放模式下自动消解密集节点碰撞，且零命中的未连线兜底与不可计算出口不虚撑卡高", () => {
  const stackedGraph: Graph = {
    nodes: [
      { ...SAMPLE_GRAPH.nodes[1]!, node_id: "s1", x: 100, y: 80 },
      { ...SAMPLE_GRAPH.nodes[2]!, node_id: "r-top", name: "主板筛选A", x: 360, y: 80 },
      { ...SAMPLE_GRAPH.nodes[2]!, node_id: "r-bot", name: "主板筛选B", x: 360, y: 120 },
    ],
    edges: [
      {
        edge_id: "e1",
        kind: "data",
        source_node_id: "s1",
        source_port_id: "out",
        target_node_id: "r-top",
        target_port_id: "in",
      },
      {
        edge_id: "e2",
        kind: "data",
        source_node_id: "s1",
        source_port_id: "out",
        target_node_id: "r-bot",
        target_port_id: "in",
      },
    ],
    annotations: [],
  };

  const overlay = new Map<string, Overlay>([
    [
      "r-top",
      {
        count: "2 只",
        outputTotal: 2,
        known: true,
        tone: "ok",
        ports: {
          "rule-1": { portId: "rule-1", total: 2, skippedTotal: 1, status: "succeeded", connected: false },
          other: { portId: "other", total: 0, skippedTotal: 1, status: "succeeded", connected: false },
          incomputable: { portId: "incomputable", total: 0, skippedTotal: 1, status: "succeeded", connected: false },
        },
      },
    ],
    [
      "r-bot",
      {
        count: "1 只",
        outputTotal: 1,
        known: true,
        tone: "warn",
        ports: {
          "rule-1": { portId: "rule-1", total: 1, skippedTotal: 0, status: "partial", connected: false },
          other: { portId: "other", total: 0, skippedTotal: 0, status: "partial", connected: false },
          incomputable: { portId: "incomputable", total: 1, skippedTotal: 1, status: "partial", connected: false, abnormal: true },
        },
      },
    ],
  ]);

  const { container } = renderCanvas({
    graph: stackedGraph,
    editable: false,
    overlay,
    fitKey: "run-1",
  });

  expect(screen.getByRole("button", { name: "恢复 100%" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "显示小地图" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "添加分流规则" })).not.toBeInTheDocument();

  const topCard = container.querySelector('[data-canvas-node="r-top"]') as HTMLElement;
  const botCard = container.querySelector('[data-canvas-node="r-bot"]') as HTMLElement;
  expect(topCard.querySelector('[data-route-row="other"]')).toBeNull();
  expect(topCard.querySelector('[data-route-row="incomputable"]')).toBeNull();
  expect(botCard.querySelector('[data-route-row="other"]')).toBeNull();
  expect(botCard.querySelector('[data-route-row="incomputable"]')).not.toBeNull();

  const rfNodes = [...container.querySelectorAll<HTMLElement>(".react-flow__node-workflowNode")];
  const ys = rfNodes.map((el) => {
    const m = el.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/);
    return m ? Number.parseFloat(m[2]!) : 0;
  });
  expect(ys[2]! - ys[1]!).toBeGreaterThanOrEqual(112);
});

it("运行态在节点顶部与数据连线中点叠加计数，悬停连线时保留漏斗胶囊并浮叠紧凑编辑操作与原生箭头", () => {
  const onDoubleClickNode = vi.fn();
  const onRunToNode = vi.fn();
  const onDeleteEdge = vi.fn();
  const onInsertOnEdge = vi.fn();
  const overlay = new Map<string, Overlay>([
    ["s1", { count: "18 只", outputTotal: 18, known: true, tone: "ok" }],
    ["r1", { count: "5 只", outputTotal: 5, known: true, tone: "ok" }],
  ]);

  const { container } = renderCanvas({
    editable: true,
    overlay,
    onDoubleClickNode,
    onRunToNode,
    onDeleteEdge,
    onInsertOnEdge,
  });

  expect(screen.getByText("18 只")).toBeInTheDocument();
  expect(screen.getByText("5 只")).toBeInTheDocument();
  expect(container.querySelector('[data-edge-funnel="e-data"]')).toHaveTextContent("18只");
  expect(container.querySelector("marker.react-flow__arrowhead")).not.toBeNull();

  const dataEdge = container.querySelector('[data-edge-id="e-data"]') as SVGGElement;
  fireEvent.mouseEnter(dataEdge);
  expect(container.querySelector('[data-edge-funnel="e-data"]')).toHaveTextContent("18只");
  expect(container.querySelector('[data-edge-insert="e-data"]')).not.toBeNull();
  expect(container.querySelector('[data-edge-delete="e-data"]')).not.toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "试运行到 龙头池" }));
  expect(onRunToNode).toHaveBeenCalledWith("s1");

  const nodeCard = document.querySelector('[data-canvas-node="s1"]') as HTMLElement;
  expect(nodeCard).toBeTruthy();
  fireEvent.doubleClick(nodeCard);
  expect(onDoubleClickNode).toHaveBeenCalledWith("s1");
});

it("从输出端口拖拽连线松手在空白画布或目标节点卡片上分别触发快捷建节点与自动连线", () => {
  const onDropLink = vi.fn();
  const onConnect = vi.fn();
  const { container } = renderCanvas({
    editable: true,
    onDropLink,
    onConnect,
  });

  const viewport = container.querySelector("[data-canvas-viewport]") as HTMLElement;
  vi.spyOn(viewport, "getBoundingClientRect").mockReturnValue({
    left: 0,
    top: 0,
    right: 1200,
    bottom: 800,
    width: 1200,
    height: 800,
    x: 0,
    y: 0,
    toJSON: () => {},
  });

  const sourceHandle = container.querySelector(
    '[data-port-node="s1"][data-port-id="out"]',
  ) as HTMLElement;
  const pane = container.querySelector(".react-flow__pane") as HTMLElement;
  const targetCard = container.querySelector('[data-canvas-node="r1"]') as HTMLElement;

  const origElementFromPoint = document.elementFromPoint;
  try {
    document.elementFromPoint = () => pane;
    fireEvent.mouseDown(sourceHandle, { button: 0, clientX: 608, clientY: 128 });
    fireEvent.mouseMove(document, { clientX: 880, clientY: 128 });
    fireEvent.mouseUp(document, { clientX: 880, clientY: 128 });

    expect(onDropLink).toHaveBeenCalledTimes(1);
    const [dropSourceId, dropWorldPos, dropScreenPos, dropPortId] = onDropLink.mock.calls[0]!;
    expect(dropSourceId).toBe("s1");
    expect(dropPortId).toBe("out");
    expect(dropScreenPos).toEqual({ x: 880, y: 128 });
    expect(Math.abs(dropWorldPos.x % 8)).toBe(0);
    expect(Math.abs(dropWorldPos.y % 8)).toBe(0);

    document.elementFromPoint = () => targetCard;
    fireEvent.mouseDown(sourceHandle, { button: 0, clientX: 608, clientY: 128 });
    fireEvent.mouseMove(document, { clientX: 740, clientY: 120 });
    fireEvent.mouseUp(document, { clientX: 740, clientY: 120 });

    expect(onConnect).toHaveBeenCalledWith("s1", "out", "r1", "");
  } finally {
    document.elementFromPoint = origElementFromPoint;
  }
});

it("左上角节点浮层工具条提供一键添加分组框与便签入口", () => {
  const onAddNode = vi.fn();
  const onAddAnnotation = vi.fn();
  const baseSource = getNodeTypes().find((t) => t.kind === "source")!;
  const nodeTypes: NodeType[] = [
    {
      ...baseSource,
      kind: "source",
      name: "选股来源",
      category: "fetch",
      input_types: [],
      ports: [],
    },
  ];

  render(
    <TooltipProvider>
      <QuickNodePalette
        open={false}
        onOpenChange={() => {}}
        nodeTypes={nodeTypes}
        onAddNode={onAddNode}
        onAddAnnotation={onAddAnnotation}
      />
    </TooltipProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "添加分组框" }));
  expect(onAddAnnotation).toHaveBeenCalledWith("group");

  fireEvent.click(screen.getByRole("button", { name: "添加便签注释" }));
  expect(onAddAnnotation).toHaveBeenCalledWith("note");
});

it("选中便签工具条不暴露绿色亏损色标，且历史 emerald 注释静默回退中性色面", () => {
  renderCanvas({
    editable: true,
    selection: { annotation: "note-1" },
    graph: {
      ...SAMPLE_GRAPH,
      annotations: [
        {
          annotation_id: "note-1",
          kind: "note",
          x: 696,
          y: 280,
          width: 240,
          height: 120,
          title: "风控备忘",
          body: "单票仓位上限 20%",
          color: "emerald",
        },
      ],
    },
  });

  expect(screen.queryByRole("button", { name: "切换颜色为松绿" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "切换颜色为石墨灰" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "切换颜色为天青" })).toBeInTheDocument();
});

it("选中节点时已连线出口与试运行叠加态不常驻亮出加号微钮", () => {
  const overlay = new Map<string, Overlay>([
    ["s1", { count: "18 只", outputTotal: 18, known: true, tone: "ok" }],
    ["r1", { count: "5 只", outputTotal: 5, known: true, tone: "ok" }],
  ]);

  const { container } = renderCanvas({
    editable: true,
    selection: { node: "s1" },
    overlay,
    onQuickAddFrom: vi.fn(),
  });

  const s1AddBtn = container.querySelector(
    '[data-canvas-node="s1"] [data-port-add="out"]',
  ) as HTMLElement;
  expect(s1AddBtn).not.toBeNull();
  expect(s1AddBtn.className).toContain("opacity-0");

  const r1AddBtn = container.querySelector(
    '[data-canvas-node="r1"] [data-port-add="rule-1"]',
  ) as HTMLElement;
  expect(r1AddBtn).not.toBeNull();
  expect(r1AddBtn.className).toContain("group-hover/port:opacity-100");
});

it("空白编辑画布展示快捷键引导文案", () => {
  renderCanvas({
    graph: { nodes: [], edges: [], annotations: [] },
    editable: true,
  });

  expect(screen.getByText("空白画布")).toBeInTheDocument();
});

it("条件分流节点保持编排与回放统一宽度，且仅在实际命中特殊出口时展开高度", () => {
  const routeNode = SAMPLE_GRAPH.nodes[2]!;
  expect(nodeWidth(routeNode)).toBe(ROUTE_NODE_W);
  expect(nodeWidth(routeNode)).toBeGreaterThan(nodeWidth(SAMPLE_GRAPH.nodes[1]!));
  expect(
    nodeHeight(routeNode, SAMPLE_GRAPH.edges, {
      editable: false,
      routeActivity: { otherActive: true, incomputableActive: false },
    }),
  ).toBeGreaterThan(
    nodeHeight(routeNode, SAMPLE_GRAPH.edges, {
      editable: false,
      routeActivity: { otherActive: false, incomputableActive: false },
    }),
  );
  expect(hasNodeCollisions(SAMPLE_GRAPH.nodes)).toBe(false);
});

it("在异步 ResizeObserver 下多次重渲染不会清空节点测量与句柄边界导致连线闪烁或消失", () => {
  const originalRO = globalThis.ResizeObserver;
  const pending = new Set<{ target: Element; callback: ResizeObserverCallback; observer: ResizeObserver }>();

  class DeferredResizeObserver implements ResizeObserver {
    #callback: ResizeObserverCallback;
    constructor(callback: ResizeObserverCallback) {
      this.#callback = callback;
    }
    observe(target: Element) {
      pending.add({ target, callback: this.#callback, observer: this });
    }
    unobserve(target: Element) {
      for (const item of pending) {
        if (item.target === target && item.observer === this) {
          pending.delete(item);
        }
      }
    }
    disconnect() {
      for (const item of pending) {
        if (item.observer === this) {
          pending.delete(item);
        }
      }
    }
  }

  const flushResizeObserver = () => {
    const batch = [...pending];
    pending.clear();
    const byObserver = new Map<ResizeObserver, { callback: ResizeObserverCallback; entries: ResizeObserverEntry[] }>();
    for (const item of batch) {
      const el = item.target as HTMLElement;
      const width = el.offsetWidth || 0;
      const height = el.offsetHeight || 0;
      if (width <= 0 && height <= 0) continue;
      const group = byObserver.get(item.observer) ?? { callback: item.callback, entries: [] };
      group.entries.push({
        target: item.target,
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
      } as ResizeObserverEntry);
      byObserver.set(item.observer, group);
    }
    act(() => {
      for (const [observer, { callback, entries }] of byObserver.entries()) {
        if (entries.length > 0) callback(entries, observer);
      }
    });
  };

  globalThis.ResizeObserver = DeferredResizeObserver;
  try {
    const buildTree = (overrides: Partial<Parameters<typeof Canvas>[0]> = {}) => (
      <TooltipProvider>
        <div style={{ width: 1200, height: 800 }}>
          <Canvas
            graph={SAMPLE_GRAPH}
            kindName={(k) => k}
            summary={(id) => `摘要-${id}`}
            summaryLines={(id) => ({ primary: `主摘要-${id}`, secondary: `副摘要-${id}` })}
            selection={undefined}
            editable
            onSelect={() => {}}
            onUpdateAnnotation={() => {}}
            {...overrides}
          />
        </div>
      </TooltipProvider>
    );

    const { container, rerender } = render(buildTree());

    // 模拟刚进入编辑器时异步接口回包触发多次重渲染，发生在首次 ResizeObserver 回调之前
    rerender(buildTree({ selection: { node: "s1" } }));
    rerender(buildTree({ selection: undefined, flagged: new Set(["r1"]) }));

    // 浏览器完成首次布局测量后，连线应当稳定渲染
    flushResizeObserver();
    expect(container.querySelector('[data-edge-id="e-start"]')).not.toBeNull();
    expect(container.querySelector('[data-edge-id="e-data"]')).not.toBeNull();

    // 后续重渲染（即使不再触发 ResizeObserver）连线不得消失或闪烁，且不应触发二次重新观测
    expect(pending.size).toBe(0);
    rerender(buildTree({ selection: { node: "r1" }, flagged: new Set() }));
    expect(container.querySelector('[data-edge-id="e-start"]')).not.toBeNull();
    expect(container.querySelector('[data-edge-id="e-data"]')).not.toBeNull();
    expect(pending.size).toBe(0);

    // 切换到只读态重渲染同样保留测量与连线
    rerender(buildTree({ editable: false, selection: { node: "t1" } }));
    expect(container.querySelector('[data-edge-id="e-start"]')).not.toBeNull();
    expect(container.querySelector('[data-edge-id="e-data"]')).not.toBeNull();
  } finally {
    globalThis.ResizeObserver = originalRO;
  }
});

it("拖拽便签右下角与分组左上角缩放手柄时框尺寸和位置随鼠标实时更新，松手后提交对齐结果", () => {
  const onUpdateAnnotation = vi.fn();
  const { container, rerender } = render(
    <TooltipProvider>
      <div style={{ width: 1200, height: 800 }}>
        <Canvas
          graph={SAMPLE_GRAPH}
          kindName={(k) => k}
          summary={(id) => `摘要-${id}`}
          selection={{ annotation: "note-1" }}
          editable
          onUpdateAnnotation={onUpdateAnnotation}
        />
      </div>
    </TooltipProvider>,
  );

  const rfContainer = container.querySelector(".react-flow") as HTMLElement;
  vi.spyOn(rfContainer, "getBoundingClientRect").mockReturnValue({
    left: 0,
    top: 0,
    right: 1200,
    bottom: 800,
    width: 1200,
    height: 800,
    x: 0,
    y: 0,
    toJSON: () => {},
  });

  // 1. 便签右下角缩放：拖拽过程中松手前即应实时变化
  const noteNode = container.querySelector('[data-id="ann::note-1"]') as HTMLElement;
  const noteHandle = noteNode.querySelector(
    ".react-flow__resize-control.handle.bottom.right",
  ) as HTMLElement;
  expect(noteHandle).not.toBeNull();
  expect(noteNode.style.width).toBe("240px");
  expect(noteNode.style.height).toBe("120px");

  const dispatchMouse = (
    target: EventTarget,
    type: "mousedown" | "mousemove" | "mouseup",
    init: MouseEventInit,
  ) => {
    const ev = new MouseEvent(type, { bubbles: true, cancelable: true, ...init });
    Object.defineProperty(ev, "view", { value: window });
    act(() => {
      target.dispatchEvent(ev);
    });
  };

  dispatchMouse(noteHandle, "mousedown", { button: 0, clientX: 936, clientY: 400 });
  dispatchMouse(window, "mousemove", { clientX: 976, clientY: 424 });
  expect(noteNode.style.width).toBe("280px");
  expect(noteNode.style.height).toBe("144px");

  // 连续拖动验证：重渲染不会在缩放过程中重置或中断拖拽手柄
  dispatchMouse(window, "mousemove", { clientX: 1016, clientY: 448 });

  // 松手前：尺寸已随鼠标实时变化（+80, +48），且尚未触发最终提交
  expect(noteNode.style.width).toBe("320px");
  expect(noteNode.style.height).toBe("168px");
  expect(onUpdateAnnotation).not.toHaveBeenCalled();

  dispatchMouse(window, "mouseup", { clientX: 1016, clientY: 448 });
  expect(onUpdateAnnotation).toHaveBeenCalledWith("note-1", {
    x: 696,
    y: 280,
    width: 320,
    height: 168,
  });

  // 2. 分组左上角缩放：同时实时更新位置与尺寸，松手后清理临时位姿
  onUpdateAnnotation.mockClear();
  rerender(
    <TooltipProvider>
      <div style={{ width: 1200, height: 800 }}>
        <Canvas
          graph={SAMPLE_GRAPH}
          kindName={(k) => k}
          summary={(id) => `摘要-${id}`}
          selection={{ annotation: "grp-1" }}
          editable
          onUpdateAnnotation={onUpdateAnnotation}
        />
      </div>
    </TooltipProvider>,
  );

  const groupNode = container.querySelector('[data-id="ann::grp-1"]') as HTMLElement;
  const groupTopLeftHandle = groupNode.querySelector(
    ".react-flow__resize-control.handle.top.left",
  ) as HTMLElement;
  expect(groupTopLeftHandle).not.toBeNull();
  expect(groupNode.style.width).toBe("600px");
  expect(groupNode.style.height).toBe("240px");

  dispatchMouse(groupTopLeftHandle, "mousedown", { button: 0, clientX: 16, clientY: 24 });
  dispatchMouse(window, "mousemove", { clientX: 32, clientY: 40 });
  expect(groupNode.style.width).toBe("584px");
  expect(groupNode.style.height).toBe("224px");
  expect(groupNode.style.transform).toContain("translate(32px,40px)");

  dispatchMouse(window, "mousemove", { clientX: 56, clientY: 56 });

  // 松手前：分组位置向右向下移动，尺寸同步缩小（600-40=560, 240-32=208）
  expect(groupNode.style.width).toBe("560px");
  expect(groupNode.style.height).toBe("208px");
  expect(groupNode.style.transform).toContain("translate(56px,56px)");
  expect(onUpdateAnnotation).not.toHaveBeenCalled();

  dispatchMouse(window, "mouseup", { clientX: 56, clientY: 56 });
  expect(onUpdateAnnotation).toHaveBeenCalledWith("grp-1", {
    x: 56,
    y: 56,
    width: 560,
    height: 208,
  });
  // 松手后临时拖拽偏移已清理，回退到受控 props 坐标（测试未回写 graph）
  expect(groupNode.style.transform).toContain("translate(16px,24px)");
});
