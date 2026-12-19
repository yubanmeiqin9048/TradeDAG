import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { api, type NodeType, type Revision, type Workflow } from "@/api/resources";
import { toast } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";

import { GraphEditor } from "./index";

const NOW = "2026-12-05T01:00:00Z";

const NODE_TYPES: NodeType[] = [
  { kind: "trigger", name: "触发入口", input_types: [], ports: [] },
  { kind: "source", name: "选股来源", input_types: ["start"], ports: [] },
  { kind: "buy", name: "买入", input_types: ["candidate"], ports: [] },
];

const WF: Workflow = {
  workflow_id: "wf-1",
  name: "早盘策略",
  revision_id: "rev-1",
  paused: true,
  archived: false,
  live_authorized: false,
  simulated_authorized: false,
  entry_count: 1,
  live_authorized_entries: 0,
  simulated_authorized_entries: 0,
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
    edges: [
      {
        kind: "start",
        edge_id: "e-1",
        source_node_id: "n-trg",
        source_port_id: "start",
        target_node_id: "n-src",
        target_port_id: "start",
      },
    ],
  },
};

afterEach(() => {
  cleanup();
  toast.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("节点菜单支持方向键和 Escape，画布快捷菜单可在原位置切换至快捷添加", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  const user = userEvent.setup();
  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );
  const trigger = screen.getByRole("button", { name: "添加节点" });
  trigger.focus();
  await user.keyboard("{ArrowDown}");
  const menu = await screen.findByRole("menu", { name: "添加节点" });
  const items = within(menu).getAllByRole("menuitem");
  await waitFor(() => expect(items[0]).toHaveFocus());
  await user.keyboard("{ArrowDown}");
  expect(items[1]).toHaveFocus();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
  fireEvent.contextMenu(container.querySelector("[data-canvas-viewport]")!, { clientX: 200, clientY: 130 });
  await user.click(await screen.findByRole("menuitem", { name: /在此添加节点/ }));
  expect(await screen.findByRole("menu", { name: "快捷添加节点" })).toBeInTheDocument();
  expect(screen.queryByRole("menu", { name: "画布快捷菜单" })).not.toBeInTheDocument();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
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
    { kind: "route", name: "条件分流", input_types: ["candidate", "position"], ports: [] },
    { kind: "take", name: "截取", input_types: ["candidate"], ports: [] },
  ];

  const branchRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        { node_id: "n-src", x: 100, y: 100, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-flt",
          x: 320,
          y: 100,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [{ port_id: "rule-1", name: "满足", condition: { kind: "group", combine: "all", items: [] }, custom_name: false }],
          },
        },
        { node_id: "n-take", x: 540, y: 100, enabled: true, config: { kind: "take", count: 2 } },
      ],
      edges: [
        { kind: "data", edge_id: "e-1", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-flt", target_port_id: "in" },
        { kind: "data", edge_id: "e-2", source_node_id: "n-flt", source_port_id: "rule-1", target_node_id: "n-take", target_port_id: "in" },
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

it("自动排版保留重复分支及其连线", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "route", name: "条件分流", input_types: ["candidate", "position"], ports: [] },
    { kind: "take", name: "截取", input_types: ["candidate"], ports: [] },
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
    comparisons: { 涨幅: { operator: "ge" as const, threshold: { kind: "constant" as const, value: threshold }, upper: null } },
  });

  // 两条平行分支：重复的 涨幅>=-10% 条件分流节点（仅连接满足出口）
  const dupRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        { node_id: "n-src", x: 100, y: 100, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-f1",
          x: 320,
          y: 100,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [{ port_id: "rule-1", name: "满足", condition: { kind: "group", combine: "all", items: [cond(-10)] }, custom_name: false }],
          },
        },
        {
          node_id: "n-f2",
          x: 320,
          y: 200,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [{ port_id: "rule-1", name: "满足", condition: { kind: "group", combine: "all", items: [cond(-10)] }, custom_name: false }],
          },
        },
        { node_id: "n-t1", x: 540, y: 100, enabled: true, config: { kind: "take", count: 2 } },
        { node_id: "n-t2", x: 540, y: 200, enabled: true, config: { kind: "take", count: 3 } },
      ],
      edges: [
        { kind: "data", edge_id: "e-1", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-f1", target_port_id: "in" },
        { kind: "data", edge_id: "e-2", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-f2", target_port_id: "in" },
        { kind: "data", edge_id: "e-3", source_node_id: "n-f1", source_port_id: "rule-1", target_node_id: "n-t1", target_port_id: "in" },
        { kind: "data", edge_id: "e-4", source_node_id: "n-f2", source_port_id: "rule-1", target_node_id: "n-t2", target_port_id: "in" },
      ],
    },
  };

  render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={dupRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "自动排版" }));
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
  expect(screen.getByText("未保存")).toBeInTheDocument();

  // Ctrl+Z 撤销恢复原 5 节点 4 连线
  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
  expect(screen.queryByText("未保存")).not.toBeInTheDocument();
});

it("编辑器按端口接线、即时拒绝非法方向/类型/循环，并支持点击校验错误定位到节点与端口", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "set", name: "集合运算", input_types: ["candidate", "position"], ports: [] },
    { kind: "sell", name: "卖出", input_types: ["position"], ports: [] },
  ];
  const rev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        {
          node_id: "n-trg",
          x: 0,
          y: 0,
          enabled: true,
          config: {
            kind: "trigger",
            name: "早盘",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src1", x: 200, y: 0, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        { node_id: "n-src2", x: 200, y: 120, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s2" } },
        { node_id: "n-diff", x: 440, y: 40, enabled: true, config: { kind: "set", operation: "difference" } },
        {
          node_id: "n-sell",
          x: 680,
          y: 40,
          enabled: true,
          config: {
            kind: "sell",
            rule: {
              priority: 1,
              pricing: { mode: "previous_close", rank: null, price: null, offset_pct: "0" },
              confirmation: "manual",
              opening_auction: false,
              closing_auction: false,
              pre_submit: false,
            },
          },
        },
      ],
      edges: [
        { kind: "start", edge_id: "e-s1", source_node_id: "n-trg", source_port_id: "start", target_node_id: "n-src1", target_port_id: "start" },
        { kind: "start", edge_id: "e-s2", source_node_id: "n-trg", source_port_id: "start", target_node_id: "n-src2", target_port_id: "start" },
      ],
    },
  };

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={rev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 1. 尝试非法连线（候选输出 → 卖出持仓输入）：画布即时拒绝且不增加连线
  const src1Out = container.querySelector("[data-port-node='n-src1'][data-port-id='out']") as HTMLElement;
  const sellIn = container.querySelector("[data-port-node='n-sell'][data-port-id='in']") as HTMLElement;
  fireEvent.pointerDown(src1Out, { button: 0, clientX: 370, clientY: 28 });
  fireEvent.pointerUp(sellIn, { button: 0, clientX: 680, clientY: 68 });
  expect(screen.getByText(/5 节点 · 2 连线/)).toBeInTheDocument();

  // 2. 尝试反向连线（输入端口 → 输出端口）：画布即时拒绝
  const minuendIn = container.querySelector("[data-port-node='n-diff'][data-port-id='minuend']") as HTMLElement;
  const subtrahendIn = container.querySelector("[data-port-node='n-diff'][data-port-id='subtrahend']") as HTMLElement;
  fireEvent.pointerDown(minuendIn, { button: 0, clientX: 440, clientY: 64 });
  fireEvent.pointerUp(src1Out, { button: 0, clientX: 370, clientY: 28 });
  expect(screen.getByText(/5 节点 · 2 连线/)).toBeInTheDocument();

  // 3. 合法接入差集的「被减数」端口：建立连线且不弹出连线检查器侧栏，画布保留中点快捷删除按钮
  fireEvent.pointerDown(src1Out, { button: 0, clientX: 370, clientY: 28 });
  fireEvent.pointerUp(minuendIn, { button: 0, clientX: 440, clientY: 64 });
  expect(screen.getByText(/5 节点 · 3 连线/)).toBeInTheDocument();
  expect(screen.queryByLabelText("检查器")).not.toBeInTheDocument();
  const newEdgeGroup = container.querySelector(
    "[data-source-node='n-src1'][data-source-port='out'][data-target-node='n-diff'][data-target-port='minuend']",
  );
  expect(newEdgeGroup).not.toBeNull();
  expect(screen.getByRole("button", { name: "删除连线" })).toBeInTheDocument();

  // 4. 点击校验问题定位到缺少「减数」端口连线的集合运算节点
  const issueBtn = screen.getByRole("button", { name: /减数.*至少需要 1 条连线/ });
  fireEvent.click(issueBtn);
  const inspector = screen.getByLabelText("检查器");
  expect(inspector).toHaveTextContent("集合运算");
  expect(inspector).toHaveTextContent("被减数");
  expect(inspector).toHaveTextContent("减数");

  // 5. 接通减数端口后，差集端口校验问题消失
  const src2Out = container.querySelector("[data-port-node='n-src2'][data-port-id='out']") as HTMLElement;
  fireEvent.pointerDown(src2Out, { button: 0, clientX: 370, clientY: 148 });
  fireEvent.pointerUp(subtrahendIn, { button: 0, clientX: 440, clientY: 88 });
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /减数.*至少需要 1 条连线/ })).not.toBeInTheDocument();
});

it("节点库仅提供条件分流而不提供独立筛选，并支持创建、接线双出口、保存后重开", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({
    items: [
      {
        formula_id: "f-ret",
        name: "涨幅指标",
        text: "涨幅:1;",
        parameters: [],
        outputs: [{ name: "涨幅", kind: "number" }],
        archived: false,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  let savedRevision: Revision | undefined;
  const saveSpy = vi.spyOn(api, "saveRevision").mockImplementation(async (wid, body) => {
    savedRevision = {
      workflow_id: wid,
      revision_id: "rev-2",
      graph: body.graph as unknown as Revision["graph"],
    };
    return { ...savedRevision, affected_entries: [] };
  });

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "route", name: "条件分流", input_types: ["candidate", "position"], ports: [] },
    { kind: "take", name: "截取", input_types: ["candidate"], ports: [] },
  ];

  const baseRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        REV.graph.nodes[0]!,
        REV.graph.nodes[1]!,
        { node_id: "n-take-hit", x: 560, y: 60, enabled: true, config: { kind: "take", count: 2 } },
        { node_id: "n-take-other", x: 560, y: 180, enabled: true, config: { kind: "take", count: 5 } },
      ],
      edges: [...REV.graph.edges],
    },
  };

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={baseRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 编辑器不再渲染左侧常驻节点面板，改由左上角胶囊按钮下拉添加节点
  expect(screen.queryByRole("navigation", { name: "节点面板" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "添加节点" }));
  const addMenu = screen.getByRole("menu", { name: "添加节点" });

  // 节点库仅有「条件分流」，没有独立的「筛选」节点
  expect(within(addMenu).getByRole("menuitem", { name: "条件分流" })).toBeInTheDocument();
  expect(within(addMenu).queryByRole("menuitem", { name: "筛选" })).not.toBeInTheDocument();

  fireEvent.click(within(addMenu).getByRole("menuitem", { name: "条件分流" }));
  expect(screen.queryByRole("menu", { name: "添加节点" })).not.toBeInTheDocument();
  const dialog = screen.getByRole("dialog", { name: "选择匹配模式" });
  expect(within(dialog).getByRole("button", { name: "互斥匹配" })).toBeInTheDocument();
  expect(container.querySelectorAll("[data-canvas-node]")).toHaveLength(4);
  fireEvent.click(within(dialog).getByRole("button", { name: "关闭弹窗" }));
  expect(container.querySelectorAll("[data-canvas-node]")).toHaveLength(4);
  fireEvent.click(screen.getByRole("button", { name: "添加节点" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "条件分流" }));
  fireEvent.click(screen.getByRole("button", { name: "独立匹配" }));
  const routeNodeEl = [...container.querySelectorAll("[data-canvas-node]")].find(
    (el) => !["n-trg", "n-src", "n-take-hit", "n-take-other"].includes(el.getAttribute("data-canvas-node") ?? ""),
  ) as HTMLElement;
  const routeId = routeNodeEl.getAttribute("data-canvas-node")!;
  const routeModeBadge = routeNodeEl.querySelector("[data-route-mode]") as HTMLElement;
  expect(routeModeBadge).toHaveTextContent("独立");
  expect(routeModeBadge).toHaveAttribute("data-route-summary", "独立匹配 · 1 路");
  const routeIn = container.querySelector(`[data-port-node='${routeId}'][data-port-id='in']`) as HTMLElement;
  const routeRule = container.querySelector(`[data-port-node='${routeId}'][data-port-id='rule-1']`) as HTMLElement;
  const routeOther = container.querySelector(`[data-port-node='${routeId}'][data-port-id='other']`) as HTMLElement;
  expect(routeRule).toHaveAttribute("aria-label", "输出端口 满足");
  expect(routeOther).toHaveAttribute("aria-label", "输出端口 其他");

  // 连接 source -> route.in、route.rule-1 -> take-hit.in、route.other -> take-other.in
  const srcOut = container.querySelector("[data-port-node='n-src'][data-port-id='out']") as HTMLElement;
  const hitIn = container.querySelector("[data-port-node='n-take-hit'][data-port-id='in']") as HTMLElement;
  const otherIn = container.querySelector("[data-port-node='n-take-other'][data-port-id='in']") as HTMLElement;
  fireEvent.pointerDown(srcOut, { button: 0, clientX: 250, clientY: 108 });
  fireEvent.pointerUp(routeIn, { button: 0, clientX: 320, clientY: 108 });
  fireEvent.pointerDown(routeRule, { button: 0, clientX: 492, clientY: 100 });
  fireEvent.pointerUp(hitIn, { button: 0, clientX: 560, clientY: 88 });
  fireEvent.pointerDown(routeOther, { button: 0, clientX: 492, clientY: 130 });
  fireEvent.pointerUp(otherIn, { button: 0, clientX: 560, clientY: 208 });

  // 在属性面板中选择公式并保存修订
  fireEvent.pointerDown(routeNodeEl, { button: 0, clientX: 380, clientY: 110 });
  fireEvent.pointerUp(routeNodeEl, { button: 0, clientX: 380, clientY: 110 });
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  const combo = screen.getByRole("combobox", { name: "公式" });
  fireEvent.mouseDown(combo);
  fireEvent.click(combo);
  const opt = await screen.findByRole("option", { name: "涨幅指标" });
  fireEvent.pointerDown(opt);
  fireEvent.click(opt);

  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  expect(savedRevision).toBeDefined();
  expect(savedRevision!.graph.edges).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ source_node_id: routeId, source_port_id: "rule-1", target_node_id: "n-take-hit" }),
      expect.objectContaining({ source_node_id: routeId, source_port_id: "other", target_node_id: "n-take-other" }),
    ]),
  );

  // 关闭后重新打开已保存修订，双出口节点与连线完整恢复
  cleanup();
  const reopened = render(
    <TooltipProvider>
      <GraphEditor wf={{ ...WF, revision_id: "rev-2" }} revision={savedRevision!} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );
  expect(reopened.container.querySelector(`[data-port-node='${routeId}'][data-port-id='rule-1']`)).toBeInTheDocument();
  expect(reopened.container.querySelector(`[data-canvas-node='${routeId}'] [data-route-mode]`)).toHaveTextContent("独立");
  expect(reopened.container.querySelector(`[data-canvas-node='${routeId}'] [data-route-mode]`)).toHaveAttribute("data-route-summary", "独立匹配 · 1 路");
  expect(reopened.container.querySelector(`[data-port-node='${routeId}'][data-port-id='other']`)).toBeInTheDocument();
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
});

it("多路互斥规则：画布点击定位、双击改名、拖动调序保接线、复制无连线、删已接弹确认保下游、删未接可撤销、隐藏兜底并保存重开", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({
    items: [
      {
        formula_id: "f-ret",
        name: "持仓收益率",
        text: "收益率:1;",
        parameters: [{ name: "N", kind: "integer", default: 10, minimum: 1, maximum: 100 }],
        outputs: [{ name: "收益率", kind: "number" }],
        archived: false,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  let savedRevision: Revision | undefined;
  const saveSpy = vi.spyOn(api, "saveRevision").mockImplementation(async (wid, body) => {
    savedRevision = {
      workflow_id: wid,
      revision_id: "rev-2",
      graph: body.graph as unknown as Revision["graph"],
    };
    return { ...savedRevision, affected_entries: [] };
  });

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "route", name: "条件分流", input_types: ["candidate", "position"], ports: [] },
    { kind: "take", name: "截取", input_types: ["candidate"], ports: [] },
  ];

  const multiRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        REV.graph.nodes[0]!,
        REV.graph.nodes[1]!,
        {
          node_id: "n-route",
          x: 320,
          y: 80,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [
              {
                port_id: "tier-20",
                name: "收益率 ≥ 20%",
                custom_name: false,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "formula",
                      use: {
                        formula_id: "f-ret",
                        outputs: ["收益率"],
                        parameters: { N: 10 },
                        inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 30 },
                      },
                      comparisons: { 收益率: { operator: "ge", threshold: { kind: "constant", value: 20 }, upper: null } },
                      combine: "all",
                    },
                  ],
                },
              },
              {
                port_id: "tier-10",
                name: "收益率 ≥ 10%",
                custom_name: false,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "formula",
                      use: {
                        formula_id: "f-ret",
                        outputs: ["收益率"],
                        parameters: { N: 10 },
                        inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 30 },
                      },
                      comparisons: { 收益率: { operator: "ge", threshold: { kind: "constant", value: 10 }, upper: null } },
                      combine: "all",
                    },
                  ],
                },
              },
            ],
          },
        },
        { node_id: "n-take-20", x: 600, y: 40, enabled: true, config: { kind: "take", count: 2 } },
        { node_id: "n-take-10", x: 600, y: 160, enabled: true, config: { kind: "take", count: 5 } },
      ],
      edges: [
        ...REV.graph.edges,
        { kind: "data", edge_id: "e-in", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-route", target_port_id: "in" },
        { kind: "data", edge_id: "e-20", source_node_id: "n-route", source_port_id: "tier-20", target_node_id: "n-take-20", target_port_id: "in" },
        { kind: "data", edge_id: "e-10", source_node_id: "n-route", source_port_id: "tier-10", target_node_id: "n-take-10", target_port_id: "in" },
      ],
    },
  };

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={multiRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 1. 点击画布第二路，检查器自动打开并定位到 tier-10
  const row2 = container.querySelector("[data-canvas-node='n-route'] [data-route-row='tier-10']") as HTMLElement;
  fireEvent.pointerDown(row2, { button: 0, clientX: 400, clientY: 160 });
  fireEvent.pointerUp(row2, { button: 0, clientX: 400, clientY: 160 });
  const inspector = screen.getByLabelText("检查器");
  expect(inspector.querySelector("[data-panel-rule='tier-10'][data-rule-focused='true']")).toBeTruthy();
  const routeCard = container.querySelector("[data-canvas-node='n-route']")!;
  expect(routeCard.querySelector("[data-route-mode]")).toHaveTextContent("互斥");
  expect(routeCard.querySelector("[data-route-mode]")).toHaveAttribute("data-route-summary", "互斥匹配 · 2 路");
  fireEvent.click(within(inspector).getByRole("radio", { name: "独立匹配" }));
  expect(routeCard.querySelector("[data-route-mode]")).toHaveTextContent("独立");
  expect(routeCard.querySelector("[data-route-mode]")).toHaveAttribute("data-route-summary", "独立匹配 · 2 路");
  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(routeCard.querySelector("[data-route-mode]")).toHaveTextContent("互斥");
  fireEvent.keyDown(window, { key: "y", ctrlKey: true });
  expect(routeCard.querySelector("[data-route-mode]")).toHaveTextContent("独立");
  expect(container.querySelector("[data-edge-id='e-20']")).toBeTruthy();
  expect(container.querySelector("[data-edge-id='e-10']")).toBeTruthy();

  // 2. 在画布双击第一路自定义改名，随后尝试重名被拒绝
  const row1Name = container.querySelector("[data-canvas-node='n-route'] [data-route-row='tier-20']") as HTMLElement;
  fireEvent.doubleClick(within(row1Name).getByText("收益率 ≥ 20%"));
  const inlineInput = screen.getByRole("textbox", { name: "重命名规则" });
  fireEvent.change(inlineInput, { target: { value: "高收益止盈" } });
  fireEvent.keyDown(inlineInput, { key: "Enter" });
  expect(within(container.querySelector("[data-canvas-node='n-route']") as HTMLElement).getByText("高收益止盈")).toBeInTheDocument();

  // 3. 在画布拖动 tier-10 到第一路，原连线仍按 port_id 保持（连线数不变）
  const handle2 = container.querySelector("[data-rule-drag-handle='tier-10']") as HTMLElement;
  const row1 = container.querySelector("[data-canvas-node='n-route'] [data-route-row='tier-20']") as HTMLElement;
  fireEvent.dragStart(handle2);
  fireEvent.dragOver(row1);
  fireEvent.drop(row1);
  const reorderedRows = [...container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")].map(
    (el) => el.getAttribute("data-route-row"),
  );
  expect(reorderedRows).toEqual(["tier-10", "tier-20", "other"]);
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();

  // 4. 在检查器复制第一路（tier-10），副本紧随其后且不复制连线（仍为 4 条连线）
  fireEvent.click(within(inspector).getByRole("button", { name: /复制规则 收益率 ≥ 10%/ }));
  expect(container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")).toHaveLength(4);
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();

  // 5. 删除未连接的副本规则：直接删除且 Ctrl+Z 可撤销恢复
  fireEvent.click(within(inspector).getByRole("button", { name: /删除规则 .*副本/ }));
  expect(container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")).toHaveLength(3);
  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")).toHaveLength(4);
  // 再次删掉副本保持干净
  fireEvent.click(within(inspector).getByRole("button", { name: /删除规则 .*副本/ }));
  expect(container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")).toHaveLength(3);

  // 6. 删除已连接的「高收益止盈」规则：弹出确认框列出受影响连线与下游，确认后只删规则与连线、完整保留下游节点 n-take-20
  fireEvent.click(within(inspector).getByRole("button", { name: "删除规则 高收益止盈" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog).toHaveTextContent("高收益止盈");
  expect(dialog).toHaveTextContent("取前 2 只");
  fireEvent.click(within(dialog).getByRole("button", { name: "确认删除规则" }));
  // 规则从 2 条变 1 条，连线从 4 条变 3 条，节点仍为 5 个（下游 n-take-20 被保留！）
  expect(screen.getByText(/5 节点 · 3 连线/)).toBeInTheDocument();
  expect(container.querySelector("[data-canvas-node='n-take-20']")).toBeTruthy();

  // 7. 隐藏未连接的「其他」出口后保存并重开，状态与连线完整恢复
  fireEvent.click(within(inspector).getByRole("switch", { name: "在画布显示「其他」出口" }));
  expect(container.querySelector("[data-port-node='n-route'][data-port-id='other']")).toBeNull();

  // 先删除孤立的 n-take-20 使整图合法可保存（因 n-take-20 已保留且此时无输入）
  const take20El = container.querySelector("[data-canvas-node='n-take-20']") as HTMLElement;
  fireEvent.pointerDown(take20El, { button: 0, clientX: 640, clientY: 60 });
  fireEvent.pointerUp(take20El, { button: 0, clientX: 640, clientY: 60 });
  fireEvent.keyDown(window, { key: "Delete" });

  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  expect(savedRevision).toBeDefined();

  cleanup();
  const reopened = render(
    <TooltipProvider>
      <GraphEditor wf={{ ...WF, revision_id: "rev-2" }} revision={savedRevision!} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );
  expect(reopened.container.querySelector("[data-port-node='n-route'][data-port-id='tier-10']")).toBeTruthy();
  expect(reopened.container.querySelector("[data-canvas-node='n-route'] [data-route-mode]")).toHaveTextContent("独立");
  expect(reopened.container.querySelector("[data-canvas-node='n-route'] [data-route-mode]")).toHaveAttribute("data-route-summary", "独立匹配 · 1 路");
  expect(reopened.container.querySelector("[data-port-node='n-route'][data-port-id='other']")).toBeNull();
});

it("展开不可计算出口、阻止直连或经排序绕行交易，接入持有天数替代判断后保存并重开", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u1",
        config: { name: "主单元", max_holdings: 10, allocation: "equal_batch" },
        archived: false,
        cash: "50000",
        reserved_cash: "0",
        environment: "live",
        submission_paused: false,
        occupied_holding_quota: 0,
        blockers: [],
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "formulas").mockResolvedValue({
    items: [
      {
        formula_id: "f-ma60",
        name: "MA60",
        text: "均线:MA(C,60);",
        parameters: [],
        outputs: [{ name: "均线", kind: "number" }],
        archived: false,
      },
      {
        formula_id: "f-held",
        name: "持有交易日数",
        text: "天数:持有交易日数;",
        parameters: [],
        outputs: [{ name: "天数", kind: "number" }],
        archived: false,
      },
    ],
    total: 2,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  let savedRevision: Revision | undefined;
  const saveSpy = vi.spyOn(api, "saveRevision").mockImplementation(async (wid, body) => {
    savedRevision = {
      workflow_id: wid,
      revision_id: "rev-2",
      graph: body.graph as unknown as Revision["graph"],
    };
    return { ...savedRevision, affected_entries: [] };
  });

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "positions", name: "读取持仓", input_types: ["start"], ports: [] },
    { kind: "route", name: "条件分流", input_types: ["candidate", "position"], ports: [] },
    { kind: "sort", name: "排序", input_types: ["candidate", "position"], ports: [] },
    { kind: "sell", name: "卖出", input_types: ["position"], ports: [] },
  ];

  const baseRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        REV.graph.nodes[0]!,
        { node_id: "n-pos", x: 220, y: 80, enabled: true, config: { kind: "positions", unit_ids: ["u1"] } },
        {
          node_id: "n-r1",
          x: 420,
          y: 80,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [
              {
                port_id: "rule-1",
                name: "均线",
                custom_name: false,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "formula",
                      combine: "all",
                      use: {
                        formula_id: "f-ma60",
                        outputs: ["均线"],
                        parameters: {},
                        inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 60 },
                      },
                      comparisons: { 均线: { operator: "gt", threshold: { kind: "constant", value: 0 }, upper: null } },
                    },
                  ],
                },
              },
            ],
          },
        },
        {
          node_id: "n-sort",
          x: 640,
          y: 40,
          enabled: true,
          config: {
            kind: "sort",
            method: "single",
            terms: [
              {
                direction: "descending",
                weight: 1,
                use: {
                  formula_id: "f-held",
                  outputs: ["天数"],
                  parameters: {},
                  inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 1 },
                },
              },
            ],
          },
        },
        {
          node_id: "n-alt",
          x: 640,
          y: 180,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [
              {
                port_id: "rule-1",
                name: "持有满5日",
                custom_name: false,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "formula",
                      combine: "all",
                      use: {
                        formula_id: "f-held",
                        outputs: ["天数"],
                        parameters: {},
                        inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 1 },
                      },
                      comparisons: { 天数: { operator: "ge", threshold: { kind: "constant", value: 5 }, upper: null } },
                    },
                  ],
                },
              },
            ],
          },
        },
        {
          node_id: "n-sell",
          x: 860,
          y: 120,
          enabled: true,
          config: {
            kind: "sell",
            rule: {
              priority: 1,
              pricing: { mode: "previous_close", rank: null, price: null, offset_pct: "0" },
              confirmation: "manual",
              opening_auction: false,
              closing_auction: false,
              pre_submit: false,
            },
          },
        },
      ],
      edges: [
        { kind: "start", edge_id: "e-0", source_node_id: "n-trg", source_port_id: "start", target_node_id: "n-pos", target_port_id: "start" },
        { kind: "data", edge_id: "e-1", source_node_id: "n-pos", source_port_id: "out", target_node_id: "n-r1", target_port_id: "in" },
      ],
    },
  };

  const { container, unmount } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={baseRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 1. 默认未展开「不可计算」出口，画布上不展示该端口接线点
  expect(container.querySelector("[data-port-node='n-r1'][data-port-id='incomputable']")).toBeNull();

  // 2. 选中 n-r1 并在检查器展开「不可计算」出口
  const r1Node = container.querySelector("[data-canvas-node='n-r1']") as HTMLElement;
  fireEvent.pointerDown(r1Node, { button: 0, clientX: 460, clientY: 110 });
  fireEvent.pointerUp(r1Node, { button: 0, clientX: 460, clientY: 110 });
  const incSwitch = await screen.findByRole("switch", { name: "展开不可计算出口" });
  expect(incSwitch).not.toBeChecked();
  fireEvent.click(incSwitch);
  expect(incSwitch).toBeChecked();
  const incPort = container.querySelector("[data-port-node='n-r1'][data-port-id='incomputable']") as HTMLElement;
  expect(incPort).not.toBeNull();

  const viewport = container.querySelector("[data-canvas-viewport]") as HTMLElement;
  fireEvent.pointerDown(incPort, { button: 0, clientX: 590, clientY: 140 });
  fireEvent.pointerMove(viewport, { clientX: 700, clientY: 380 });
  fireEvent.pointerUp(viewport, { button: 0, clientX: 700, clientY: 380 });
  const quickMenu = screen.getByRole("menu", { name: "快捷添加节点" });
  fireEvent.click(within(quickMenu).getByRole("menuitem", { name: "卖出" }));
  expect(screen.getByText(/6 节点 · 2 连线/)).toBeInTheDocument();

  // 3. 尝试将不可计算出口直连卖出：即时拒绝，连线数不变
  const sellIn = container.querySelector("[data-port-node='n-sell'][data-port-id='in']") as HTMLElement;
  fireEvent.pointerDown(incPort, { button: 0, clientX: 590, clientY: 140 });
  fireEvent.pointerUp(sellIn, { button: 0, clientX: 860, clientY: 148 });
  expect(screen.getByText(/6 节点 · 2 连线/)).toBeInTheDocument();

  // 4. 连接到排序节点成功，且此时「不可计算」出口已连接、开关被锁定禁止隐藏；再尝试从排序连到卖出同样被即时拒绝
  const sortIn = container.querySelector("[data-port-node='n-sort'][data-port-id='in']") as HTMLElement;
  fireEvent.pointerDown(incPort, { button: 0, clientX: 590, clientY: 140 });
  fireEvent.pointerUp(sortIn, { button: 0, clientX: 640, clientY: 68 });
  expect(screen.getByText(/6 节点 · 3 连线/)).toBeInTheDocument();

  fireEvent.pointerDown(r1Node, { button: 0, clientX: 460, clientY: 110 });
  fireEvent.pointerUp(r1Node, { button: 0, clientX: 460, clientY: 110 });
  expect(screen.getByRole("switch", { name: "展开不可计算出口" })).toHaveAttribute("aria-disabled", "true");

  const sortOut = container.querySelector("[data-port-node='n-sort'][data-port-id='out']") as HTMLElement;
  fireEvent.pointerDown(sortOut, { button: 0, clientX: 812, clientY: 68 });
  fireEvent.pointerUp(sellIn, { button: 0, clientX: 860, clientY: 148 });
  expect(screen.getByText(/6 节点 · 3 连线/)).toBeInTheDocument();

  // 5. 接入独立的持有天数替代判断节点并连到卖出，保存并重开核对
  const altIn = container.querySelector("[data-port-node='n-alt'][data-port-id='in']") as HTMLElement;
  fireEvent.pointerDown(incPort, { button: 0, clientX: 590, clientY: 140 });
  fireEvent.pointerUp(altIn, { button: 0, clientX: 640, clientY: 208 });
  const altRuleOut = container.querySelector("[data-port-node='n-alt'][data-port-id='rule-1']") as HTMLElement;
  fireEvent.pointerDown(altRuleOut, { button: 0, clientX: 812, clientY: 196 });
  fireEvent.pointerUp(sellIn, { button: 0, clientX: 860, clientY: 148 });
  expect(screen.getByText(/6 节点 · 5 连线/)).toBeInTheDocument();

  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  expect(savedRevision?.graph.nodes.find((n) => n.node_id === "n-r1")?.config).toMatchObject({
    kind: "route",
    match_mode: "exclusive",
    show_incomputable: true,
  });
  expect(savedRevision?.graph.edges).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ source_node_id: "n-r1", source_port_id: "incomputable", target_node_id: "n-alt" }),
      expect.objectContaining({ source_node_id: "n-alt", source_port_id: "rule-1", target_node_id: "n-sell" }),
    ]),
  );

  // 重开保存后的修订，确认不可计算出口仍保持展开与接线
  unmount();
  const reopened = render(
    <TooltipProvider>
      <GraphEditor wf={{ ...WF, revision_id: "rev-2" }} revision={savedRevision!} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );
  expect(reopened.container.querySelector("[data-port-node='n-r1'][data-port-id='incomputable']")).not.toBeNull();
});

it("页面可将同一条件分流的两个出口连到同一并集与差集并支持嵌套分流，保存重开后连线完整保留", async () => {
  vi.spyOn(api, "formulas").mockResolvedValue({
    items: [
      {
        formula_id: "f-ma",
        name: "均线",
        text: "值:MA(C,5);",
        parameters: [],
        outputs: [{ name: "值", kind: "number" }],
        archived: false,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "strategies").mockResolvedValue([
    {
      plugin_id: "niulai",
      plugin_name: "Niulai",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "策略一" }],
    },
  ]);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u1",
        config: { name: "主单元", max_holdings: 10, allocation: "equal_batch" },
        archived: false,
        cash: "100000",
        reserved_cash: "0",
        environment: "live",
        submission_paused: false,
        occupied_holding_quota: 0,
        blockers: [],
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  let savedRevision: Revision | undefined;
  const saveSpy = vi.spyOn(api, "saveRevision").mockImplementation(async (wid, body) => {
    savedRevision = {
      workflow_id: wid,
      revision_id: "rev-nested-2",
      graph: structuredClone(body.graph) as unknown as Revision["graph"],
    };
    return { ...savedRevision, affected_entries: [] };
  });

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "route", name: "条件分流", input_types: ["candidate", "position"], ports: [] },
    { kind: "set", name: "集合运算", input_types: ["candidate", "position"], ports: [] },
  ];

  const makeRule = (port_id: string, name: string, threshold: number) => ({
    port_id,
    name,
    custom_name: false,
    condition: {
      kind: "group" as const,
      combine: "all" as const,
      items: [
        {
          kind: "formula" as const,
          use: {
            formula_id: "f-ma",
            outputs: ["值"],
            parameters: {},
            inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 5 },
          },
          comparisons: { 值: { operator: "ge" as const, threshold: { kind: "constant" as const, value: threshold }, upper: null } },
          combine: "all" as const,
        },
      ],
    },
  });

  const baseRev: Revision = {
    workflow_id: WF.workflow_id,
    revision_id: "rev-nested-1",
    graph: {
      nodes: [
        {
          node_id: "n-trg",
          x: 40,
          y: 120,
          enabled: true,
          config: {
            kind: "trigger",
            name: "盘中",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src", x: 240, y: 120, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-r1",
          x: 460,
          y: 100,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [makeRule("tier-20", "高档", 20), makeRule("tier-10", "中档", 10)],
          },
        },
        {
          node_id: "n-r2",
          x: 740,
          y: 20,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [makeRule("sub-hit", "细分", 30)],
          },
        },
        { node_id: "n-union", x: 740, y: 140, enabled: true, config: { kind: "set", operation: "union" } },
        { node_id: "n-diff", x: 740, y: 260, enabled: true, config: { kind: "set", operation: "difference" } },
      ],
      edges: [
        { kind: "start", edge_id: "e-0", source_node_id: "n-trg", source_port_id: "start", target_node_id: "n-src", target_port_id: "start" },
        { kind: "data", edge_id: "e-1", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-r1", target_port_id: "in" },
      ],
    },
  };

  const { container, unmount } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={baseRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  const wire = (srcNode: string, srcPort: string, tgtNode: string, tgtPort: string) => {
    const outDot = container.querySelector(`[data-port-node='${srcNode}'][data-port-id='${srcPort}']`) as HTMLElement;
    const inDot = container.querySelector(`[data-port-node='${tgtNode}'][data-port-id='${tgtPort}']`) as HTMLElement;
    expect(outDot).not.toBeNull();
    expect(inDot).not.toBeNull();
    fireEvent.pointerDown(outDot, { button: 0, clientX: 660, clientY: 160 });
    fireEvent.pointerUp(inDot, { button: 0, clientX: 740, clientY: 160 });
  };

  // 1. 同一 n-r1 的 tier-20 与 tier-10 分别接入同一并集 n-union
  wire("n-r1", "tier-20", "n-union", "in");
  wire("n-r1", "tier-10", "n-union", "in");
  // 2. 同一 n-r1 的 tier-20 与 tier-10 分别接入同一差集 n-diff 的 minuend 与 subtrahend
  wire("n-r1", "tier-20", "n-diff", "minuend");
  wire("n-r1", "tier-10", "n-diff", "subtrahend");
  // 3. 出口扇出：n-r1.tier-20 再接入嵌套分流 n-r2
  wire("n-r1", "tier-20", "n-r2", "in");
  expect(screen.getByText(/6 节点 · 7 连线/)).toBeInTheDocument();

  // 4. 保存修订
  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  expect(savedRevision?.graph.edges).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ source_node_id: "n-r1", source_port_id: "tier-20", target_node_id: "n-union", target_port_id: "in" }),
      expect.objectContaining({ source_node_id: "n-r1", source_port_id: "tier-10", target_node_id: "n-union", target_port_id: "in" }),
      expect.objectContaining({ source_node_id: "n-r1", source_port_id: "tier-20", target_node_id: "n-diff", target_port_id: "minuend" }),
      expect.objectContaining({ source_node_id: "n-r1", source_port_id: "tier-10", target_node_id: "n-diff", target_port_id: "subtrahend" }),
      expect.objectContaining({ source_node_id: "n-r1", source_port_id: "tier-20", target_node_id: "n-r2", target_port_id: "in" }),
    ]),
  );

  // 5. 重开编辑器，核对所有多端口连线与独立曲线完整保留
  unmount();
  const reopened = render(
    <TooltipProvider>
      <GraphEditor
        wf={{ ...WF, revision_id: "rev-nested-2" }}
        revision={savedRevision!}
        nodeTypes={types}
        onSaved={() => {}}
        onClose={() => {}}
      />
    </TooltipProvider>,
  );
  expect(reopened.getByText(/6 节点 · 7 连线/)).toBeInTheDocument();
  const renderedEdges = [...reopened.container.querySelectorAll("[data-edge-id]")];
  expect(renderedEdges).toHaveLength(7);
  const diffPaths = renderedEdges
    .filter((el) => el.getAttribute("data-target-node") === "n-diff")
    .map((el) => el.querySelector("path")?.getAttribute("d"));
  expect(diffPaths).toHaveLength(2);
  expect(new Set(diffPaths).size).toBe(2);
});

it("页面配置排序名次与得分分流及截取，保存重开后保留；切逐条件或改线丢失能力时即时告警并阻止保存", async () => {
  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "sort", name: "排序", input_types: ["candidate", "position"], ports: [] },
    { kind: "route", name: "条件分流", input_types: ["candidate", "position"], ports: [] },
    { kind: "take", name: "截取", input_types: ["candidate", "position"], ports: [] },
  ];
  vi.spyOn(api, "strategies").mockResolvedValue([
    {
      plugin_id: "niulai",
      plugin_name: "Niulai",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "策略一" }],
    },
  ]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: "2026-12-05T01:00:00Z" });
  vi.spyOn(api, "formulas").mockResolvedValue({
    items: [
      {
        formula_id: "f-score",
        name: "技术 · 强度分",
        text: "分:C;",
        parameters: [],
        outputs: [{ name: "分", kind: "number" }],
        archived: false,
      },
    ],
    total: 1,
    refreshed_at: "2026-12-05T01:00:00Z",
  });
  vi.spyOn(api, "presets").mockResolvedValue({ items: [], total: 0, refreshed_at: "2026-12-05T01:00:00Z" });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);

  let savedRevision: Revision | undefined;
  const saveSpy = vi.spyOn(api, "saveRevision").mockImplementation(async (_wid, body) => {
    savedRevision = { workflow_id: "wf-1", revision_id: "rev-rank-2", graph: structuredClone(body.graph) as unknown as Revision["graph"] };
    return { ...savedRevision, affected_entries: [] };
  });

  const baseRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-rank-1",
    graph: {
      nodes: [
        {
          node_id: "n-trg",
          x: 40,
          y: 120,
          enabled: true,
          config: {
            kind: "trigger",
            name: "盘中",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src", x: 220, y: 120, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-sort",
          x: 420,
          y: 120,
          enabled: true,
          config: {
            kind: "sort",
            method: "weighted",
            terms: [
              {
                direction: "descending",
                weight: 1,
                use: {
                  formula_id: "f-score",
                  outputs: ["分"],
                  parameters: {},
                  inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 1 },
                },
              },
            ],
          },
        },
        {
          node_id: "n-route",
          x: 640,
          y: 100,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [
              {
                port_id: "rule-rank",
                name: "原名次前二",
                custom_name: true,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: { kind: "scalar", value: "rank" },
                      comparison: { operator: "le", threshold: { kind: "constant", value: 2 }, upper: null },
                    },
                  ],
                },
              },
              {
                port_id: "rule-score",
                name: "高评分档",
                custom_name: true,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: { kind: "scalar", value: "score" },
                      comparison: { operator: "ge", threshold: { kind: "constant", value: 60 }, upper: null },
                    },
                  ],
                },
              },
            ],
          },
        },
        { node_id: "n-take", x: 900, y: 120, enabled: true, config: { kind: "take", count: 2 } },
      ],
      edges: [
        { kind: "start", edge_id: "e-0", source_node_id: "n-trg", source_port_id: "start", target_node_id: "n-src", target_port_id: "start" },
        { kind: "data", edge_id: "e-1", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-sort", target_port_id: "in" },
        { kind: "data", edge_id: "e-2", source_node_id: "n-sort", source_port_id: "out", target_node_id: "n-route", target_port_id: "in" },
        { kind: "data", edge_id: "e-3", source_node_id: "n-route", source_port_id: "rule-rank", target_node_id: "n-take", target_port_id: "in" },
      ],
    },
  };

  const { container, unmount } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={baseRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 1. 初始在加权排序下，名次与得分分流 + 截取前 2 校验通过；微调截取数量后保存并重开
  expect(screen.queryByRole("region", { name: "校验问题" })).not.toBeInTheDocument();
  const takeNode = container.querySelector("[data-canvas-node='n-take']") as HTMLElement;
  fireEvent.pointerDown(takeNode, { button: 0, clientX: 940, clientY: 140 });
  fireEvent.pointerUp(takeNode, { button: 0, clientX: 940, clientY: 140 });
  const countInput = await screen.findByLabelText("保留数量");
  fireEvent.change(countInput, { target: { value: "3" } });
  fireEvent.change(countInput, { target: { value: "2" } });

  // 修改截取数量并保存后重开验证持久化
  fireEvent.change(countInput, { target: { value: "3" } });
  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  expect(savedRevision?.graph.nodes.find((n) => n.node_id === "n-take")?.config).toEqual({ kind: "take", count: 3 });

  unmount();
  const reopened = render(
    <TooltipProvider>
      <GraphEditor
        wf={{ ...WF, revision_id: "rev-rank-2" }}
        revision={savedRevision!}
        nodeTypes={types}
        onSaved={() => {}}
        onClose={() => {}}
      />
    </TooltipProvider>,
  );
  expect(reopened.queryByRole("region", { name: "校验问题" })).not.toBeInTheDocument();

  // 2. 将上游排序从加权切换为逐条件 -> 保留名次但丢失得分能力，立即出现校验问题且保存按钮禁用
  const sortNode = reopened.container.querySelector("[data-canvas-node='n-sort']") as HTMLElement;
  fireEvent.pointerDown(sortNode, { button: 0, clientX: 460, clientY: 140 });
  fireEvent.pointerUp(sortNode, { button: 0, clientX: 460, clientY: 140 });
  fireEvent.click(within(await reopened.findByRole("radiogroup", { name: "排序方式" })).getByRole("radio", { name: "逐条件" }));

  const issueRegion = await reopened.findByRole("region", { name: "校验问题" });
  expect(issueRegion).toHaveTextContent(/高评分档.*须有本路径可用的排序依据/);
  expect(reopened.getByRole("button", { name: "保存为新修订" })).toBeDisabled();

  // 点击校验问题跳转到条件分流对应规则，面板内即时告警提示缺少排序得分
  fireEvent.click(within(issueRegion).getByRole("button", { name: /须有本路径可用的排序依据/ }));
  expect(await reopened.findByText(/上游路径未提供所需排序依据/)).toHaveTextContent(/高评分档.*排序得分/);

  // 3. 删掉 排序 -> 分流 连线并改接 来源 -> 分流 -> 同时丢失名次与得分能力，两条规则均即时报错
  const e2 = reopened.container.querySelector("[data-edge-id='e-2']") as HTMLElement;
  fireEvent.pointerDown(e2, { button: 0, clientX: 560, clientY: 140 });
  fireEvent.pointerUp(e2, { button: 0, clientX: 560, clientY: 140 });
  fireEvent.keyDown(window, { key: "Delete" });
  const srcOut = reopened.container.querySelector("[data-port-node='n-src'][data-port-id='out']") as HTMLElement;
  const routeIn = reopened.container.querySelector("[data-port-node='n-route'][data-port-id='in']") as HTMLElement;
  fireEvent.pointerDown(srcOut, { button: 0, clientX: 360, clientY: 140 });
  fireEvent.pointerUp(routeIn, { button: 0, clientX: 640, clientY: 140 });

  const afterRewire = reopened.getByRole("region", { name: "校验问题" });
  expect(afterRewire).toHaveTextContent(/原名次前二.*须有本路径可用的排序依据/);
  expect(afterRewire).toHaveTextContent(/高评分档.*须有本路径可用的排序依据/);
  expect(reopened.getByRole("button", { name: "保存为新修订" })).toBeDisabled();

  // 选中条件分流节点，面板告警同时覆盖原名次前二与高评分档
  const routeNode = reopened.container.querySelector("[data-canvas-node='n-route']") as HTMLElement;
  fireEvent.pointerDown(routeNode, { button: 0, clientX: 680, clientY: 130 });
  fireEvent.pointerUp(routeNode, { button: 0, clientX: 680, clientY: 130 });
  const routeAlert = await reopened.findByText(/上游路径未提供所需排序依据/);
  expect(routeAlert).toHaveTextContent(/原名次前二.*排序名次/);
  expect(routeAlert).toHaveTextContent(/高评分档.*排序得分/);

  // 4. 改回 排序(加权) -> 分流 后告警清除，保存恢复可用
  const directEdge = [...reopened.container.querySelectorAll("[data-edge-id]")].find(
    (el) => el.getAttribute("data-source-node") === "n-src" && el.getAttribute("data-target-node") === "n-route",
  ) as HTMLElement;
  fireEvent.pointerDown(directEdge, { button: 0, clientX: 500, clientY: 140 });
  fireEvent.pointerUp(directEdge, { button: 0, clientX: 500, clientY: 140 });
  fireEvent.keyDown(window, { key: "Delete" });
  const sortOut = reopened.container.querySelector("[data-port-node='n-sort'][data-port-id='out']") as HTMLElement;
  fireEvent.pointerDown(sortOut, { button: 0, clientX: 560, clientY: 140 });
  fireEvent.pointerUp(routeIn, { button: 0, clientX: 640, clientY: 140 });
  fireEvent.pointerDown(sortNode, { button: 0, clientX: 460, clientY: 140 });
  fireEvent.pointerUp(sortNode, { button: 0, clientX: 460, clientY: 140 });
  fireEvent.click(within(await reopened.findByRole("radiogroup", { name: "排序方式" })).getByRole("radio", { name: "加权" }));

  await waitFor(() => expect(reopened.queryByRole("region", { name: "校验问题" })).not.toBeInTheDocument());
  expect(reopened.getByRole("button", { name: "保存为新修订" })).toBeEnabled();
});

test("编辑器展示规则遮蔽非阻断警告且允许保存，调序后警告消失", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([
    {
      plugin_id: "niulai",
      plugin_name: "牛来",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "策略1" }],
    },
  ]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  vi.spyOn(api, "formulas").mockResolvedValue({
    items: [
      {
        formula_id: "f",
        name: "收益率",
        text: "out:1;",
        parameters: [],
        outputs: [{ name: "out", kind: "number" }],
        archived: false,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  const saveSpy = vi.spyOn(api, "saveRevision").mockImplementation(async (wid, body) => ({
    workflow_id: wid,
    revision_id: "rev-warn-saved",
    graph: structuredClone(body.graph) as unknown as Revision["graph"],
    affected_entries: [],
  }));
  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "route", name: "条件分流", input_types: ["candidate", "position"], ports: [] },
  ];
  const makeRule = (port_id: string, name: string, threshold: number) => ({
    port_id,
    name,
    custom_name: true,
    condition: {
      kind: "group" as const,
      combine: "all" as const,
      items: [
        {
          kind: "formula" as const,
          use: {
            formula_id: "f",
            outputs: ["out"],
            parameters: {},
            inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 10 },
          },
          comparisons: { out: { operator: "ge" as const, threshold: { kind: "constant" as const, value: threshold }, upper: null } },
          combine: "all" as const,
        },
      ],
    },
  });

  const rev: Revision = {
    workflow_id: WF.workflow_id,
    revision_id: WF.revision_id,
    graph: {
      nodes: [
        {
          node_id: "n-trg",
          x: 40,
          y: 120,
          enabled: true,
          config: {
            kind: "trigger",
            name: "手动",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src", x: 240, y: 120, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-rt",
          x: 460,
          y: 120,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            rules: [makeRule("r10", "至少10%", 10), makeRule("r20", "至少20%", 20)],
          },
        },
      ],
      edges: [
        { kind: "start", edge_id: "e-0", source_node_id: "n-trg", source_port_id: "start", target_node_id: "n-src", target_port_id: "start" },
        { kind: "data", edge_id: "e-1", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-rt", target_port_id: "in" },
      ],
    },
  };

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={rev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 顶部显示非阻断警告徽标，且无阻塞错误
  expect(screen.getByText("1 项警告")).toBeInTheDocument();
  expect(screen.queryByText(/个问题/)).toBeNull();

  // 选中条件分流节点，验证面板定位被遮蔽规则 r20 且仍允许保存（警告不阻断保存）
  const r20Row = container.querySelector("[data-canvas-node='n-rt'] [data-route-row='r20']") as HTMLElement;
  fireEvent.pointerDown(r20Row, { button: 0, clientX: 480, clientY: 160 });
  fireEvent.pointerUp(r20Row, { button: 0, clientX: 480, clientY: 160 });
  expect(container.querySelector("[data-panel-rule='r20'] [data-rule-warning='shadowed']")).not.toBeNull();

  // 通过复制一条规则制造脏状态且仍有警告，验证保存按钮可用并成功保存
  fireEvent.click(screen.getByRole("button", { name: "复制规则 至少20%" }));
  const saveBtn = screen.getByRole("button", { name: "保存为新修订" });
  expect(saveBtn).not.toBeDisabled();
  fireEvent.click(saveBtn);
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));

  // 删除复制出的规则并把 至少20% 上移到 至少10% 之前 -> 所有警告清空
  const dupDeleteBtn = screen
    .getAllByRole("button", { name: /^删除规则 至少20%/ })
    .find((btn) => btn.getAttribute("aria-label") !== "删除规则 至少20%")!;
  fireEvent.click(dupDeleteBtn);
  fireEvent.click(screen.getByRole("button", { name: "上移规则 至少20%" }));
  expect(screen.queryByText(/项警告/)).toBeNull();
  expect(container.querySelector("[data-rule-warning]")).toBeNull();
});

it("点击连线不再打开侧栏，并支持画布快捷删除、右键删除与撤销恢复", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);

  const types: NodeType[] = [
    ...NODE_TYPES,
    { kind: "take", name: "截取", input_types: ["candidate"], ports: [] },
  ];

  const rev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-edge-del",
    graph: {
      nodes: [
        {
          node_id: "n-trg",
          x: 0,
          y: 80,
          enabled: true,
          config: {
            kind: "trigger",
            name: "开盘",
            schedule: { mode: "manual" },
            run_seconds: 60,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src", x: 240, y: 80, enabled: true, config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        { node_id: "n-tk", x: 480, y: 80, enabled: true, config: { kind: "take", count: 3 } },
      ],
      edges: [
        { kind: "start", edge_id: "e-start", source_node_id: "n-trg", source_port_id: "start", target_node_id: "n-src", target_port_id: "start" },
        { kind: "data", edge_id: "e-data", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-tk", target_port_id: "in" },
      ],
    },
  };

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={rev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 先点击节点打开右侧检查器，再点击连线应关闭检查器且不再出现连线侧栏
  const srcCard = container.querySelector("[data-canvas-node='n-src']") as HTMLElement;
  fireEvent.pointerDown(srcCard, { button: 0, clientX: 280, clientY: 100 });
  fireEvent.pointerUp(srcCard, { button: 0, clientX: 280, clientY: 100 });
  expect(screen.getByLabelText("检查器")).toBeInTheDocument();

  const dataEdge = container.querySelector("[data-edge-id='e-data']") as SVGGElement;
  fireEvent.pointerDown(dataEdge, { button: 0, clientX: 430, clientY: 110 });
  fireEvent.pointerUp(dataEdge, { button: 0, clientX: 430, clientY: 110 });
  expect(screen.queryByLabelText("检查器")).not.toBeInTheDocument();

  // 点击连线中点快捷删除按钮删除该连线，并可 Ctrl+Z 撤销恢复
  const quickDelBtn = container.querySelector("[data-edge-delete='e-data']") as HTMLButtonElement;
  expect(quickDelBtn).not.toBeNull();
  fireEvent.click(quickDelBtn);
  expect(screen.getByText(/3 节点 · 1 连线/)).toBeInTheDocument();
  expect(container.querySelector("[data-edge-id='e-data']")).toBeNull();

  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(screen.getByText(/3 节点 · 2 连线/)).toBeInTheDocument();
  expect(container.querySelector("[data-edge-id='e-data']")).not.toBeNull();

  // 悬停启动连线直接点击中点删除按钮（无需先选中）
  const startEdge = container.querySelector("[data-edge-id='e-start']") as SVGGElement;
  fireEvent.mouseEnter(startEdge);
  const startDelBtn = container.querySelector("[data-edge-delete='e-start']") as HTMLButtonElement;
  expect(startDelBtn).not.toBeNull();
  fireEvent.click(startDelBtn);
  expect(screen.getByText(/3 节点 · 1 连线/)).toBeInTheDocument();

  // 右键数据连线可通过快捷菜单删除，且不弹出检查器侧栏
  const dataEdgeAgain = container.querySelector("[data-edge-id='e-data']") as SVGGElement;
  fireEvent.contextMenu(dataEdgeAgain, { clientX: 430, clientY: 110 });
  expect(screen.queryByLabelText("检查器")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("menuitem", { name: /删除连线/ }));
  expect(screen.getByText(/3 节点 · 0 连线/)).toBeInTheDocument();
});
