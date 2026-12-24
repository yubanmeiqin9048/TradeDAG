import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";
import { defaultConfig, type Graph } from "@/lib/graph";

import { Canvas, nodeHeight, nodeWidth, type Overlay } from "./canvas";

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
      x: 344,
      y: 80,
      enabled: true,
      name: "龙头池",
      config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" },
    },
    {
      node_id: "r1",
      x: 648,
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
      x: 648,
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

it("宽节点卡片渲染两行结构化摘要、条件分流规则与分组/便签注释", () => {
  renderCanvas({ editable: true, onAddRouteRule: vi.fn() });

  expect(screen.getByText("早盘定时")).toBeInTheDocument();
  expect(screen.getByText("主摘要-s1")).toBeInTheDocument();
  expect(screen.getByText("副摘要-s1")).toBeInTheDocument();
  expect(screen.getByText("强势筛选")).toBeInTheDocument();
  expect(screen.getByDisplayValue("早盘竞价区")).toBeInTheDocument();
  expect(screen.getByDisplayValue("风控备忘")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "添加分流规则" })).toBeInTheDocument();
});

it("只读模式下渲染缩放条、小地图开关且隐藏编辑态添加规则按钮", () => {
  renderCanvas({ editable: false });

  expect(screen.getByRole("button", { name: "恢复 100%" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "显示小地图" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "添加分流规则" })).not.toBeInTheDocument();
  expect(screen.getByText("早盘竞价区")).toBeInTheDocument();
  expect(screen.getByText("单票仓位上限 20%")).toBeInTheDocument();
});

it("运行态在节点顶部与数据连线中点叠加计数，并支持双击与单步试运行回调", () => {
  const onDoubleClickNode = vi.fn();
  const onRunToNode = vi.fn();
  const overlay = new Map<string, Overlay>([
    ["s1", { count: "18 只", outputTotal: 18, known: true, tone: "ok" }],
    ["r1", { count: "5 只", outputTotal: 5, known: true, tone: "ok" }],
  ]);

  renderCanvas({
    editable: true,
    overlay,
    onDoubleClickNode,
    onRunToNode,
  });

  expect(screen.getByText("18 只")).toBeInTheDocument();
  expect(screen.getByText("5 只")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "试运行到 龙头池" }));
  expect(onRunToNode).toHaveBeenCalledWith("s1");

  const nodeCard = document.querySelector('[data-canvas-node="s1"]') as HTMLElement;
  expect(nodeCard).toBeTruthy();
  fireEvent.doubleClick(nodeCard);
  expect(onDoubleClickNode).toHaveBeenCalledWith("s1");
});

it("空白编辑画布展示快捷键引导文案", () => {
  renderCanvas({
    graph: { nodes: [], edges: [], annotations: [] },
    editable: true,
  });

  expect(screen.getByText("空白画布")).toBeInTheDocument();
});

it("节点宽高计算对条件分流运行态自动加宽并按可见出口展开高度", () => {
  const routeNode = SAMPLE_GRAPH.nodes[2]!;
  expect(nodeWidth(routeNode, false)).toBeGreaterThan(nodeWidth(SAMPLE_GRAPH.nodes[1]!, false));
  expect(nodeWidth(routeNode, true)).toBeGreaterThan(nodeWidth(routeNode, false));
  expect(nodeHeight(routeNode, SAMPLE_GRAPH.edges, true)).toBeGreaterThan(
    nodeHeight(routeNode, SAMPLE_GRAPH.edges, false),
  );
});
