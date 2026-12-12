import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, type NodeType, type Revision, type Workflow } from "@/api/resources";
import { toast } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";

import { GraphEditor } from "./index";

const NOW = "2026-12-05T01:00:00Z";

const NODE_TYPES: NodeType[] = [
  { kind: "trigger", name: "触发入口", input_types: [] },
  { kind: "source", name: "选股来源", input_types: ["start"] },
  { kind: "buy", name: "买入", input_types: ["candidate"] },
];

const WF: Workflow = {
  workflow_id: "wf-1",
  name: "早盘策略",
  revision_id: "rev-1",
  paused: true,
  archived: false,
  authorized: false,
};

const REV: Revision = {
  workflow_id: "wf-1",
  revision_id: "rev-1",
  graph: {
    nodes: [
      {
        node_id: "n-trg",
        x: 600,
        y: 300,
        enabled: true,
        config: {
          kind: "trigger",
          name: "手动入口",
          schedule: { mode: "manual" },
          run_seconds: 300,
          result_seconds: 60,
          plan_seconds: 60,
        },
      },
      {
        node_id: "n-src",
        x: 80,
        y: 80,
        enabled: true,
        config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" },
      },
    ],
    edges: [{ kind: "start", edge_id: "e-1", source_node_id: "n-trg", target_node_id: "n-src" }],
  },
};

afterEach(() => {
  cleanup();
  toast.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("支持自动排版、撤销/重做（Ctrl+Z/Ctrl+Y）与 Ctrl+S 快捷保存修订", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  const saveSpy = vi.spyOn(api, "saveRevision").mockImplementation(async (wid, body) => ({
    workflow_id: wid,
    revision_id: "rev-2",
    graph: body.graph as unknown as Revision["graph"],
    affected_entries: [],
  }));

  render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  expect(screen.getByRole("button", { name: "撤销" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "重做" })).toBeDisabled();

  // 一键自动排版后进入未保存态且可撤销
  fireEvent.click(screen.getByRole("button", { name: "自动排版" }));
  expect(screen.getByText("未保存")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "撤销" })).toBeEnabled();

  // Ctrl+Z 撤销自动排版，恢复为未修改底稿
  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(screen.queryByText("未保存")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重做" })).toBeEnabled();

  // Ctrl+Y 重做自动排版
  fireEvent.keyDown(window, { key: "y", ctrlKey: true });
  expect(screen.getByText("未保存")).toBeInTheDocument();

  // Ctrl+S 保存为新修订：提交排版后的合法图并清空撤销栈
  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  const savedNodes = saveSpy.mock.calls[0][1].graph.nodes;
  const trg = savedNodes.find((n) => n.node_id === "n-trg")!;
  const src = savedNodes.find((n) => n.node_id === "n-src")!;
  expect(trg.x).toBeLessThan(src.x);
  expect(screen.getByRole("button", { name: "撤销" })).toBeDisabled();
});

it("支持智能落位连线、右键一键克隆下游分支及 Ctrl+D 批量克隆", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "filter", name: "筛选", input_types: ["candidate"] },
    { kind: "take", name: "截取", input_types: ["candidate"] },
  ];

  const branchRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        { node_id: "n-src", x: 100, y: 100, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        { node_id: "n-flt", x: 320, y: 100, enabled: true, config: { kind: "filter", combine: "all", conditions: [] } },
        { node_id: "n-take", x: 540, y: 100, enabled: true, config: { kind: "take", count: 2 } },
      ],
      edges: [
        { kind: "data", edge_id: "e-1", source_node_id: "n-src", target_node_id: "n-flt" },
        { kind: "data", edge_id: "e-2", source_node_id: "n-flt", target_node_id: "n-take" },
      ],
    },
  };

  render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={branchRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 右键「筛选」节点 → 克隆为新分支：复制 筛选→截取 整条子链，并自动接到 选股来源 上
  const filterNode = document.querySelector("[data-canvas-node='n-flt']") as HTMLElement;
  fireEvent.contextMenu(filterNode, { clientX: 300, clientY: 120 });
  fireEvent.click(screen.getByRole("menuitem", { name: "克隆为新分支" }));

  // 原本 3 节点 2 连线 -> 克隆 2 节点 + 1 条内部连线 + 1 条接回原上游的连线 = 5 节点 4 连线
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
  // 克隆后自动选中新分支的 2 个节点，顶部出现多选浮动条
  expect(screen.getByText("已选 2 个节点")).toBeInTheDocument();

  // Ctrl+D 再次克隆当前多选的 2 个节点（保留内部连线）-> 7 节点 5 连线
  fireEvent.keyDown(window, { key: "d", ctrlKey: true });
  expect(screen.getByText(/7 节点 · 5 连线/)).toBeInTheDocument();

  // Ctrl+C 复制单节点后，移动光标到指定位置按 Ctrl+V，新节点应跟随光标落位
  const viewport = document.querySelector("[data-canvas-viewport]") as HTMLElement;
  vi.spyOn(viewport, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, right: 1000, bottom: 700, width: 1000, height: 700, x: 0, y: 0, toJSON: () => {},
  });
  fireEvent.pointerDown(filterNode, { button: 0, clientX: 300, clientY: 120 });
  fireEvent.pointerUp(filterNode, { button: 0, clientX: 300, clientY: 120 });
  fireEvent.keyDown(window, { key: "c", ctrlKey: true });

  fireEvent.pointerMove(viewport, { clientX: 700, clientY: 500 });
  fireEvent.keyDown(window, { key: "v", ctrlKey: true });
  expect(screen.getByText(/8 节点 · 5 连线/)).toBeInTheDocument();
  const pastedNodes = [...document.querySelectorAll("[data-canvas-node]")];
  const lastNode = pastedNodes[pastedNodes.length - 1] as HTMLElement;
  const pastedLeft = parseFloat(lastNode.style.left);
  const pastedTop = parseFloat(lastNode.style.top);
  expect(pastedLeft).toBeGreaterThan(450);
  expect(pastedTop).toBeGreaterThan(300);
});

it("支持一键优化连线并可通过 Ctrl+Z 撤销恢复原拓扑", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "filter", name: "筛选", input_types: ["candidate"] },
    { kind: "take", name: "截取", input_types: ["candidate"] },
  ];

  const cond = (threshold: number) => ({
    kind: "formula" as const,
    combine: "all" as const,
    use: {
      formula_id: "builtin-n-day-change",
      outputs: ["涨幅"],
      parameters: { N: 10 },
      inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 60 },
    },
    comparisons: { 涨幅: { operator: "ge" as const, threshold, upper: null } },
  });

  // 两条平行分支：重复的 涨幅>=-10% 节点
  const dupRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        { node_id: "n-src", x: 100, y: 100, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        { node_id: "n-f1", x: 320, y: 100, enabled: true, config: { kind: "filter", combine: "all", conditions: [cond(-10)] } },
        { node_id: "n-f2", x: 320, y: 200, enabled: true, config: { kind: "filter", combine: "all", conditions: [cond(-10)] } },
        { node_id: "n-t1", x: 540, y: 100, enabled: true, config: { kind: "take", count: 2 } },
        { node_id: "n-t2", x: 540, y: 200, enabled: true, config: { kind: "take", count: 3 } },
      ],
      edges: [
        { kind: "data", edge_id: "e-1", source_node_id: "n-src", target_node_id: "n-f1" },
        { kind: "data", edge_id: "e-2", source_node_id: "n-src", target_node_id: "n-f2" },
        { kind: "data", edge_id: "e-3", source_node_id: "n-f1", target_node_id: "n-t1" },
        { kind: "data", edge_id: "e-4", source_node_id: "n-f2", target_node_id: "n-t2" },
      ],
    },
  };

  render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={dupRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "优化连线" }));
  expect(screen.getByText(/4 节点 · 3 连线/)).toBeInTheDocument();
  expect(screen.getByText("未保存")).toBeInTheDocument();

  // Ctrl+Z 撤销恢复原 5 节点 4 连线
  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
  expect(screen.queryByText("未保存")).not.toBeInTheDocument();
});
