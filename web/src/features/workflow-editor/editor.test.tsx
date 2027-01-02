import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { api, type NodeType, type Revision, type Workflow } from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { getNodeTypes } from "@/shared/lib/field-catalog";
import { constantOperand, fieldRefOperand, formulaOperand, type NodeKind } from "@/features/workflow-editor/lib/graph";

import { GraphEditor } from ".";

const NOW = "2026-12-05T01:00:00Z";

const nt = (
  kind: NodeKind,
  name: string,
  category: NodeType["category"],
  input_types: string[] = [],
): NodeType => {
  const base = getNodeTypes().find((t) => t.kind === kind)!;
  return { ...base, kind, name, category, input_types, ports: [] };
};

const NODE_TYPES: NodeType[] = [
  nt("trigger", "触发入口", "trigger", []),
  nt("source", "选股来源", "fetch", ["start"]),
  nt("trade", "交易", "action", ["stocks"]),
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
  running_entries: 0,
  run_state: "paused",
  has_draft: false,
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
        name: "",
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
        name: "",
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

function selectNode(el: Element | null, opts?: { shiftKey?: boolean }) {
  expect(el).not.toBeNull();
  fireEvent.click(el!, opts);
}

function connectPorts(
  container: HTMLElement,
  srcNode: string,
  srcPort: string,
  tgtNode: string,
  tgtPort: string,
) {
  const outHandle = container.querySelector(
    `[data-port-node='${srcNode}'][data-port-id='${srcPort}']`,
  ) as HTMLElement;
  const inHandle = container.querySelector(
    `[data-port-node='${tgtNode}'][data-port-id='${tgtPort}']`,
  ) as HTMLElement;
  expect(outHandle).not.toBeNull();
  expect(inHandle).not.toBeNull();
  const prev = document.elementFromPoint;
  document.elementFromPoint = () => inHandle;
  try {
    fireEvent.click(outHandle);
    fireEvent.click(inHandle);
  } finally {
    document.elementFromPoint = prev;
  }
}

async function openNodePalette(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "添加节点" }));
  return screen.findByRole("dialog", { name: "节点面板" });
}

it("事件入口的事件股票和启动加号分别接通处理与获取节点", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "watchlists").mockResolvedValue([]);
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  const user = userEvent.setup();
  const revision: Revision = {
    ...REV,
    graph: {
      nodes: [{
        ...REV.graph.nodes[0],
        config: {
          kind: "trigger", name: "入池", schedule: { mode: "watchlist_event", watchlist_id: "pool", change: "joined", windows: [] },
          run_seconds: 300, result_seconds: 60, plan_seconds: 60,
        },
      }],
      edges: [],
    },
  };
  const types: NodeType[] = [
    ...NODE_TYPES,
    nt("take", "截取", "process", ["stocks"]),
    nt("set", "集合运算", "process", ["stocks"]),
  ];
  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={revision} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );
  await user.click(screen.getByRole("button", { name: "在「事件股票」出口右侧追加下游节点" }));
  const dataMenu = within(await screen.findByRole("menu", { name: "快捷添加节点" }));
  expect(dataMenu.queryByRole("menuitem", { name: "选股来源" })).not.toBeInTheDocument();
  expect(dataMenu.getByRole("menuitem", { name: "交易" })).toBeInTheDocument();
  expect(dataMenu.getByRole("menuitem", { name: "集合运算" })).toBeInTheDocument();
  await user.click(dataMenu.getByRole("menuitem", { name: "截取" }));
  expect(container.querySelector('[data-source-node="n-trg"][data-source-port="out"][data-target-port="in"]')).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "在「启动」出口右侧追加下游节点" }));
  const startMenu = within(await screen.findByRole("menu", { name: "快捷添加节点" }));
  expect(startMenu.queryByRole("menuitem", { name: "截取" })).not.toBeInTheDocument();
  await user.click(startMenu.getByRole("menuitem", { name: "选股来源" }));
  expect(container.querySelector('[data-source-node="n-trg"][data-source-port="start"][data-target-port="start"]')).not.toBeNull();
});

it("节点面板支持搜索、键盘导航、/ 快捷键与分组/便签注释持久化，画布右键菜单可切换至快捷添加", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);
  let savedAnnotations: Revision["graph"]["annotations"] | undefined;
  const saveSpy = vi.spyOn(api, "saveRevision").mockImplementation(async (wid, body) => {
    savedAnnotations = body.graph.annotations;
    return {
      workflow_id: wid,
      revision_id: "rev-2",
      graph: body.graph as unknown as Revision["graph"],
      affected_entries: [],
    };
  });
  const user = userEvent.setup();
  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 按 / 快捷键唤出可搜索节点面板
  fireEvent.keyDown(window, { key: "/" });
  const palette = await screen.findByRole("dialog", { name: "节点面板" });
  const searchInput = within(palette).getByRole("textbox", { name: "搜索节点类型" });
  fireEvent.change(searchInput, { target: { value: "便签" } });
  fireEvent.keyDown(searchInput, { key: "Enter" });
  expect(screen.queryByRole("dialog", { name: "节点面板" })).not.toBeInTheDocument();
  expect(screen.getByText("便签")).toBeInTheDocument();

  // 再通过按钮添加分组框并保存，验证 annotations 写入修订
  const palette2 = await openNodePalette(user);
  await user.click(within(palette2).getByRole("button", { name: /^分组框/ }));
  expect(screen.getByText("新建分组")).toBeInTheDocument();

  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  expect(savedAnnotations).toHaveLength(2);
  expect(savedAnnotations?.map((a) => a.kind).sort()).toEqual(["group", "note"]);

  // 画布右键菜单切换至快捷添加
  const pane = container.querySelector(".react-flow__pane") as HTMLElement;
  expect(pane).not.toBeNull();
  fireEvent.contextMenu(pane, { clientX: 200, clientY: 130 });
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

  fireEvent.click(screen.getByRole("button", { name: "自动排版" }));
  expect(screen.getByText("未保存")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "撤销" })).toBeEnabled();

  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(screen.queryByText("未保存")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "重做" })).toBeEnabled();

  fireEvent.keyDown(window, { key: "y", ctrlKey: true });
  expect(screen.getByText("未保存")).toBeInTheDocument();

  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  const savedNodes = saveSpy.mock.calls[0][1].graph.nodes;
  const trg = savedNodes.find((n) => n.node_id === "n-trg")!;
  const src = savedNodes.find((n) => n.node_id === "n-src")!;
  expect(trg.x).toBeLessThan(src.x);
  expect(screen.getByRole("button", { name: "撤销" })).toBeDisabled();
});

it("Ctrl+C/V 保存的草稿使用副本内部连线和计算字段来源", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "watchlists").mockResolvedValue([]);
  vi.spyOn(api, "workflowDraft").mockResolvedValue({ workflow_id: "wf-1", draft_version: 0, draft: null });
  const revision: Revision = {
    ...REV,
    graph: {
      nodes: [
        {
          node_id: "producer", x: 0, y: 0, enabled: true, name: "原值",
          config: { kind: "compute", fields: [{ kind: "field", name: "分数", unit: "number", value: constantOperand(3) }] },
        },
        {
          node_id: "consumer", x: 300, y: 0, enabled: true, name: "复用",
          config: { kind: "compute", fields: [{
            kind: "field", name: "引用", unit: "number",
            value: fieldRefOperand("computed", "分数", { source_node_id: "producer" }),
          }] },
        },
      ],
      edges: [{
        kind: "data", edge_id: "original", source_node_id: "producer", source_port_id: "out",
        target_node_id: "consumer", target_port_id: "in",
      }],
    },
  };
  const saveDraft = vi.spyOn(api, "saveWorkflowDraft").mockResolvedValue({
    workflow_id: "wf-1", base_revision_id: "rev-1", draft_version: 1, updated_at: NOW, graph: revision.graph,
  });
  const types: NodeType[] = [nt("compute", "计算", "process", ["stocks"])];
  render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={revision} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );
  for (const key of ["a", "c", "v"]) fireEvent.keyDown(window, { key, ctrlKey: true });
  await waitFor(() => expect(saveDraft).toHaveBeenCalled());
  const graph = saveDraft.mock.calls[0][1].graph;
  expect(graph.nodes).toHaveLength(4);
  expect(graph.edges).toHaveLength(2);
  const edge = graph.edges.find((item) => item.edge_id !== "original")!;
  expect(edge.source_node_id).not.toBe("producer");
  expect(edge.target_node_id).not.toBe("consumer");
  expect(graph.nodes.find((item) => item.node_id === edge.target_node_id)?.config).toMatchObject({
    fields: [{ value: { source_node_id: edge.source_node_id } }],
  });
});

it("支持智能落位连线、右键一键克隆下游分支及 Ctrl+D 批量克隆", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);

  const types: NodeType[] = [
    ...NODE_TYPES,
    nt("route", "条件分流", "process", ["candidate", "position"]),
    nt("take", "截取", "process", ["candidate"]),
  ];

  const branchRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        { node_id: "n-src", x: 100, y: 100, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-flt",
          x: 320,
          y: 100,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [{ port_id: "rule-1", name: "满足", condition: { kind: "group", combine: "all", items: [] }, custom_name: false, pass_mode: "every_match" as const }],
          },
        },
        { node_id: "n-take", x: 540, y: 100, enabled: true, name: "", config: { kind: "take", count: 2 } },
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

  const filterNode = document.querySelector("[data-canvas-node='n-flt']") as HTMLElement;
  fireEvent.contextMenu(filterNode, { clientX: 300, clientY: 120 });
  fireEvent.click(screen.getByRole("menuitem", { name: "克隆为新分支" }));

  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
  expect(screen.getByText("已选 2 个节点")).toBeInTheDocument();

  fireEvent.keyDown(window, { key: "d", ctrlKey: true });
  expect(screen.getByText(/7 节点 · 5 连线/)).toBeInTheDocument();

  const viewport = document.querySelector("[data-canvas-viewport]") as HTMLElement;
  vi.spyOn(viewport, "getBoundingClientRect").mockReturnValue({
    left: 0, top: 0, right: 1000, bottom: 700, width: 1000, height: 700, x: 0, y: 0, toJSON: () => {},
  });
  selectNode(filterNode);
  fireEvent.keyDown(window, { key: "c", ctrlKey: true });

  fireEvent.pointerMove(viewport, { clientX: 700, clientY: 500 });
  fireEvent.keyDown(window, { key: "v", ctrlKey: true });
  expect(screen.getByText(/8 节点 · 5 连线/)).toBeInTheDocument();
  const pastedRfNodes = [...document.querySelectorAll(".react-flow__node-workflowNode")];
  const lastRfNode = pastedRfNodes[pastedRfNodes.length - 1] as HTMLElement;
  const match = lastRfNode.style.transform.match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/);
  expect(match).not.toBeNull();
  expect(parseFloat(match![1]!)).toBeGreaterThan(450);
  expect(parseFloat(match![2]!)).toBeGreaterThan(300);
});

it("自动排版保留重复分支及其连线", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revisionImpact").mockResolvedValue([]);

  const types: NodeType[] = [
    ...NODE_TYPES,
    nt("route", "条件分流", "process", ["candidate", "position"]),
    nt("take", "截取", "process", ["candidate"]),
  ];

  const cond = (threshold: number) => ({
    kind: "compare" as const,
    left: formulaOperand(
      {
        formula_id: "builtin-n-day-change",
        outputs: ["涨幅"],
        parameters: { N: constantOperand(10) },
        inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 60 },
      },
      "涨幅",
    ),
    comparison: { operator: "ge" as const, threshold: constantOperand(threshold), upper: null },
  });

  const dupRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        { node_id: "n-src", x: 100, y: 100, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-f1",
          x: 320,
          y: 100,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [{ port_id: "rule-1", name: "满足", condition: { kind: "group", combine: "all", items: [cond(-10)] }, custom_name: false, pass_mode: "every_match" as const }],
          },
        },
        {
          node_id: "n-f2",
          x: 320,
          y: 200,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [{ port_id: "rule-1", name: "满足", condition: { kind: "group", combine: "all", items: [cond(-10)] }, custom_name: false, pass_mode: "every_match" as const }],
          },
        },
        { node_id: "n-t1", x: 540, y: 100, enabled: true, name: "", config: { kind: "take", count: 2 } },
        { node_id: "n-t2", x: 540, y: 200, enabled: true, name: "", config: { kind: "take", count: 3 } },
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
    nt("set", "集合运算", "process", ["stocks"]),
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
          name: "",
          config: {
            kind: "trigger",
            name: "早盘",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src1", x: 200, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        { node_id: "n-src2", x: 200, y: 120, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s2" } },
        { node_id: "n-diff", x: 440, y: 40, enabled: true, name: "", config: { kind: "set", operation: "difference" } },
        {
          node_id: "n-sell",
          x: 680,
          y: 40,
          enabled: true,
          name: "",
          config: {
            kind: "trade",
            action: "sell",
            unit_scope: "inherit",
            unit_ids: [],
            sizing: { mode: "all", value: null, direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false },
            rule: {
              priority: 0,
              pricing: { mode: "value", rank: null, value: { kind: "field", namespace: "market", field: "previous_close", unit_scope: "current" }, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
              confirmation: "manual",
              shortage_policy: "best_effort",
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

  vi.spyOn(api, "inspectGraph").mockImplementation(async (_wid, g) => {
    const hasSubtrahend = g.edges.some((e) => e.target_node_id === "n-diff" && e.target_port_id === "subtrahend");
    const issues = hasSubtrahend
      ? []
      : [
          {
            code: "invalid" as const,
            message: "至少需要 1 条连线",
            field: "edges",
            node_id: "n-diff",
            port_id: "subtrahend",
          },
        ];
    return { valid: issues.length === 0, issues, warnings: [] };
  });

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={rev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 启动端口不能直接连数据输入端口（结构连线类型不匹配）
  connectPorts(container, "n-trg", "start", "n-sell", "in");
  expect(screen.getByText(/5 节点 · 2 连线/)).toBeInTheDocument();

  // 自环连线被即时拒绝
  connectPorts(container, "n-diff", "out", "n-diff", "minuend");
  expect(screen.getByText(/5 节点 · 2 连线/)).toBeInTheDocument();

  connectPorts(container, "n-src1", "out", "n-diff", "minuend");
  expect(await screen.findByText(/5 节点 · 3 连线/)).toBeInTheDocument();
  expect(screen.queryByLabelText("检查器")).not.toBeInTheDocument();
  const newEdgeGroup = container.querySelector(
    "[data-source-node='n-src1'][data-source-port='out'][data-target-node='n-diff'][data-target-port='minuend']",
  );
  expect(newEdgeGroup).not.toBeNull();
  expect(screen.getByRole("button", { name: "删除连线" })).toBeInTheDocument();

  const issueBtn = await screen.findByRole("button", { name: /排除名单.*至少需要 1 条连线/ });
  fireEvent.click(issueBtn);
  const inspector = screen.getByLabelText("检查器");
  expect(inspector).toHaveTextContent("集合运算");
  expect(inspector).toHaveTextContent("保留名单");
  expect(inspector).toHaveTextContent("排除名单");

  connectPorts(container, "n-src2", "out", "n-diff", "subtrahend");
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: /排除名单.*至少需要 1 条连线/ })).not.toBeInTheDocument(),
  );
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
        builtin: false,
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
    nt("route", "条件分流", "process", ["candidate", "position"]),
    nt("take", "截取", "process", ["candidate"]),
  ];

  const baseRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        REV.graph.nodes[0]!,
        REV.graph.nodes[1]!,
        { node_id: "n-take-hit", x: 560, y: 60, enabled: true, name: "", config: { kind: "take", count: 2 } },
        { node_id: "n-take-other", x: 560, y: 180, enabled: true, name: "", config: { kind: "take", count: 5 } },
      ],
      edges: [...REV.graph.edges],
    },
  };

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={baseRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  expect(screen.queryByRole("dialog", { name: "节点面板" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "添加节点" }));
  const addMenu = await screen.findByRole("dialog", { name: "节点面板" });

  expect(within(addMenu).getByRole("button", { name: /^条件分流/ })).toBeInTheDocument();
  expect(within(addMenu).queryByRole("button", { name: /^筛选/ })).not.toBeInTheDocument();

  fireEvent.click(within(addMenu).getByRole("button", { name: /^条件分流/ }));
  expect(screen.queryByRole("dialog", { name: "节点面板" })).not.toBeInTheDocument();
  // Single-rule creation does NOT prompt for match mode, and hides "other" & "incomputable" exits by default
  expect(screen.queryByRole("dialog", { name: "选择匹配模式" })).not.toBeInTheDocument();
  expect(container.querySelectorAll("[data-canvas-node]")).toHaveLength(5);
  const routeNodeEl = [...container.querySelectorAll("[data-canvas-node]")].find(
    (el) => !["n-trg", "n-src", "n-take-hit", "n-take-other"].includes(el.getAttribute("data-canvas-node") ?? ""),
  ) as HTMLElement;
  const routeId = routeNodeEl.getAttribute("data-canvas-node")!;
  expect(routeNodeEl.querySelector("[data-route-mode]")).toBeNull();
  const routeRule = container.querySelector(`[data-port-node='${routeId}'][data-port-id='rule-1']`) as HTMLElement;
  expect(routeRule).toHaveAttribute("aria-label", "输出端口 满足");
  expect(container.querySelector(`[data-port-node='${routeId}'][data-port-id='other']`)).toBeNull();
  expect(container.querySelector(`[data-port-node='${routeId}'][data-port-id='incomputable']`)).toBeNull();

  // Expand "other" exit inside folded "更多设置" in inspector so it becomes visible on canvas
  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  fireEvent.click(screen.getByRole("switch", { name: "在画布显示「其他」出口" }));
  const routeOther = container.querySelector(`[data-port-node='${routeId}'][data-port-id='other']`) as HTMLElement;
  expect(routeOther).toHaveAttribute("aria-label", "输出端口 其他");

  connectPorts(container, "n-src", "out", routeId, "in");
  connectPorts(container, routeId, "rule-1", "n-take-hit", "in");
  connectPorts(container, routeId, "other", "n-take-other", "in");

  // Configure rule 1 condition & verify connected "other" exit switch is locked on
  selectNode(routeNodeEl);
  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  expect(screen.getByRole("switch", { name: "在画布显示「其他」出口" })).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  const combo = screen.getByRole("combobox", { name: "左侧 选择公式" });
  fireEvent.mouseDown(combo);
  fireEvent.click(combo);
  const opt = await screen.findByRole("option", { name: "涨幅指标" });
  fireEvent.pointerDown(opt);
  fireEvent.click(opt);

  // Adding a 2nd ordinary rule prompts for match mode!
  const inspector = screen.getByRole("complementary");
  fireEvent.click(within(inspector).getByRole("button", { name: "添加分流规则" }));
  const dialog = screen.getByRole("dialog", { name: "选择匹配模式" });
  expect(within(dialog).getByRole("button", { name: "互斥匹配" })).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole("button", { name: "独立匹配" }));
  const routeModeBadge = routeNodeEl.querySelector("[data-route-mode]") as HTMLElement;
  expect(routeModeBadge).toHaveTextContent("独立");
  expect(routeModeBadge).toHaveAttribute("data-route-summary", "独立匹配 · 2 路");

  // Configure rule 2 condition so graph validates cleanly, then test switching mode preserves edges & port_ids
  fireEvent.click(within(inspector).getByRole("button", { name: /条件 1/ }));
  const combo2 = within(inspector).getByRole("combobox", { name: "左侧 选择公式" });
  fireEvent.mouseDown(combo2);
  fireEvent.click(combo2);
  const opt2 = await screen.findByRole("option", { name: "涨幅指标" });
  fireEvent.pointerDown(opt2);
  fireEvent.click(opt2);

  fireEvent.click(within(inspector).getByRole("radio", { name: "互斥匹配" }));
  expect(routeNodeEl.querySelector("[data-route-mode]")).toHaveAttribute("data-route-summary", "互斥匹配 · 2 路");
  fireEvent.click(within(inspector).getByRole("radio", { name: "独立匹配" }));
  expect(routeNodeEl.querySelector("[data-route-mode]")).toHaveAttribute("data-route-summary", "独立匹配 · 2 路");

  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  expect(savedRevision).toBeDefined();
  expect(savedRevision!.graph.edges).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ source_node_id: routeId, source_port_id: "rule-1", target_node_id: "n-take-hit" }),
      expect.objectContaining({ source_node_id: routeId, source_port_id: "other", target_node_id: "n-take-other" }),
    ]),
  );

  cleanup();
  const reopened = render(
    <TooltipProvider>
      <GraphEditor wf={{ ...WF, revision_id: "rev-2" }} revision={savedRevision!} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );
  expect(reopened.container.querySelector(`[data-port-node='${routeId}'][data-port-id='rule-1']`)).toBeInTheDocument();
  expect(reopened.container.querySelector(`[data-canvas-node='${routeId}'] [data-route-mode]`)).toHaveTextContent("独立");
  expect(reopened.container.querySelector(`[data-canvas-node='${routeId}'] [data-route-mode]`)).toHaveAttribute("data-route-summary", "独立匹配 · 2 路");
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
        builtin: false,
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
    nt("route", "条件分流", "process", ["candidate", "position"]),
    nt("take", "截取", "process", ["candidate"]),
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
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [
              {
                port_id: "tier-20",
                name: "收益率 ≥ 20%",
                custom_name: false, pass_mode: "every_match" as const,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: formulaOperand(
                        {
                          formula_id: "f-ret",
                          outputs: ["收益率"],
                          parameters: { N: constantOperand(10) },
                          inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 30 },
                        },
                        "收益率",
                      ),
                      comparison: { operator: "ge", threshold: constantOperand(20), upper: null },
                    },
                  ],
                },
              },
              {
                port_id: "tier-10",
                name: "收益率 ≥ 10%",
                custom_name: false, pass_mode: "every_match" as const,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: formulaOperand(
                        {
                          formula_id: "f-ret",
                          outputs: ["收益率"],
                          parameters: { N: constantOperand(10) },
                          inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 30 },
                        },
                        "收益率",
                      ),
                      comparison: { operator: "ge", threshold: constantOperand(10), upper: null },
                    },
                  ],
                },
              },
            ],
          },
        },
        { node_id: "n-take-20", x: 600, y: 40, enabled: true, name: "", config: { kind: "take", count: 2 } },
        { node_id: "n-take-10", x: 600, y: 160, enabled: true, name: "", config: { kind: "take", count: 5 } },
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

  const row2 = container.querySelector("[data-canvas-node='n-route'] [data-route-row='tier-10']") as HTMLElement;
  fireEvent.click(row2);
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

  const row1Name = container.querySelector("[data-canvas-node='n-route'] [data-route-row='tier-20']") as HTMLElement;
  fireEvent.doubleClick(within(row1Name).getByText("收益率 ≥ 20%"));
  const inlineInput = screen.getByRole("textbox", { name: "重命名规则" });
  fireEvent.change(inlineInput, { target: { value: "高收益止盈" } });
  fireEvent.keyDown(inlineInput, { key: "Enter" });
  expect(within(container.querySelector("[data-canvas-node='n-route']") as HTMLElement).getByText("高收益止盈")).toBeInTheDocument();

  fireEvent.click(within(inspector).getByRole("button", { name: "上移规则 收益率 ≥ 10%" }));
  const reorderedRows = [...container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")].map(
    (el) => el.getAttribute("data-route-row"),
  );
  expect(reorderedRows).toEqual(["tier-10", "tier-20", "other"]);
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();

  fireEvent.click(within(inspector).getByRole("button", { name: /复制规则 收益率 ≥ 10%/ }));
  expect(container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")).toHaveLength(4);
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();

  fireEvent.click(within(inspector).getByRole("button", { name: /删除规则 .*副本/ }));
  expect(container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")).toHaveLength(3);
  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")).toHaveLength(4);
  fireEvent.click(within(inspector).getByRole("button", { name: /删除规则 .*副本/ }));
  expect(container.querySelectorAll("[data-canvas-node='n-route'] [data-route-row]")).toHaveLength(3);

  fireEvent.click(within(inspector).getByRole("button", { name: "删除规则 高收益止盈" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog).toHaveTextContent("高收益止盈");
  expect(dialog).toHaveTextContent("取前 2 只");
  fireEvent.click(within(dialog).getByRole("button", { name: "确认删除规则" }));
  expect(await screen.findByText(/5 节点 · 3 连线/)).toBeInTheDocument();
  expect(container.querySelector("[data-canvas-node='n-take-20']")).toBeTruthy();

  fireEvent.click(within(inspector).getByRole("button", { name: /更多设置/ }));
  fireEvent.click(within(inspector).getByRole("switch", { name: "在画布显示「其他」出口" }));
  expect(container.querySelector("[data-port-node='n-route'][data-port-id='other']")).toBeNull();

  const take20El = container.querySelector("[data-canvas-node='n-take-20']") as HTMLElement;
  selectNode(take20El);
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
  expect(reopened.container.querySelector("[data-canvas-node='n-route'] [data-route-mode]")).toBeNull();
  expect(reopened.container.querySelector("[data-port-node='n-route'][data-port-id='other']")).toBeNull();
});

it("展开不可计算出口、阻止直连或经排序绕行交易，接入持有天数替代判断后保存并重开", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u1",
        config: { name: "主单元", max_holdings: 10, max_single_position_pct: null, base_position_limit_pct: "1" },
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
        builtin: false,
      },
      {
        formula_id: "f-held",
        name: "持有交易日数",
        text: "天数:持有交易日数;",
        parameters: [],
        outputs: [{ name: "天数", kind: "number" }],
        archived: false,
        builtin: false,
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
    nt("positions", "读取持仓", "fetch", ["start"]),
    nt("route", "条件分流", "process", ["candidate", "position"]),
    nt("sort", "排序", "process", ["candidate", "position"]),
  ];

  const baseRev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        REV.graph.nodes[0]!,
        { node_id: "n-pos", x: 220, y: 80, enabled: true, name: "", config: { kind: "positions", unit_ids: ["u1"] } },
        {
          node_id: "n-r1",
          x: 420,
          y: 80,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [
              {
                port_id: "rule-1",
                name: "均线",
                custom_name: false, pass_mode: "every_match" as const,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: formulaOperand(
                        {
                          formula_id: "f-ma60",
                          outputs: ["均线"],
                          parameters: {},
                          inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 60 },
                        },
                        "均线",
                      ),
                      comparison: { operator: "gt", threshold: constantOperand(0), upper: null },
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
          name: "",
          config: {
            kind: "sort",
            method: "lexicographic",
            terms: [
              {
                direction: "descending",
                weight: 1,
                value: formulaOperand(
                  {
                    formula_id: "f-held",
                    outputs: ["天数"],
                    parameters: {},
                    inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 1 },
                  },
                  "天数",
                ),
              },
            ],
          },
        },
        {
          node_id: "n-alt",
          x: 640,
          y: 180,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [
              {
                port_id: "rule-1",
                name: "持有满5日",
                custom_name: false, pass_mode: "every_match" as const,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: formulaOperand(
                        {
                          formula_id: "f-held",
                          outputs: ["天数"],
                          parameters: {},
                          inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 1 },
                        },
                        "天数",
                      ),
                      comparison: { operator: "ge", threshold: constantOperand(5), upper: null },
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
          name: "",
          config: {
            kind: "trade",
            action: "sell",
            unit_scope: "inherit",
            unit_ids: [],
            sizing: { mode: "all", value: null, direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false },
            rule: {
              priority: 0,
              pricing: { mode: "value", rank: null, value: { kind: "field", namespace: "market", field: "previous_close", unit_scope: "current" }, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
              confirmation: "manual",
              shortage_policy: "best_effort",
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

  vi.spyOn(api, "inspectGraph").mockImplementation(async (_wid, g) => {
    const illegalDirect = g.edges.some(
      (e) => e.source_node_id === "n-r1" && e.source_port_id === "incomputable" && e.target_node_id === "n-sell",
    );
    const illegalViaSort =
      g.edges.some((e) => e.source_node_id === "n-r1" && e.source_port_id === "incomputable" && e.target_node_id === "n-sort") &&
      g.edges.some((e) => e.source_node_id === "n-sort" && e.target_node_id === "n-sell");
    const issues = illegalDirect || illegalViaSort
      ? [{ code: "invalid" as const, message: "不可计算出口须经替代判断后方可进入交易节点", field: "edges", node_id: "n-sell" }]
      : [];
    return { valid: issues.length === 0, issues, warnings: [] };
  });

  const { container, unmount } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={baseRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  expect(container.querySelector("[data-port-node='n-r1'][data-port-id='incomputable']")).toBeNull();

  const r1Node = container.querySelector("[data-canvas-node='n-r1']") as HTMLElement;
  selectNode(r1Node);
  fireEvent.click(await screen.findByRole("button", { name: /更多设置/ }));
  const incSwitch = await screen.findByRole("switch", { name: "展开不可计算出口" });
  expect(incSwitch).not.toBeChecked();
  fireEvent.click(incSwitch);
  expect(incSwitch).toBeChecked();
  const incPort = container.querySelector("[data-port-node='n-r1'][data-port-id='incomputable']") as HTMLElement;
  expect(incPort).not.toBeNull();

  // 经排序接入交易节点时，由后端 /inspect 报告阻断校验问题并禁止保存
  connectPorts(container, "n-r1", "incomputable", "n-sort", "in");
  expect(screen.getByText(/6 节点 · 3 连线/)).toBeInTheDocument();

  selectNode(r1Node);
  expect(screen.getByRole("button", { name: /更多设置/ })).toHaveTextContent("显示「不可计算」");
  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  expect(screen.getByRole("switch", { name: "展开不可计算出口" })).toHaveAttribute("aria-disabled", "true");

  connectPorts(container, "n-sort", "out", "n-sell", "in");
  expect(screen.getByText(/6 节点 · 4 连线/)).toBeInTheDocument();
  const issueRegion = await screen.findByRole("region", { name: "校验问题" });
  expect(within(issueRegion).getByText(/不可计算出口须经替代判断后方可进入交易节点/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "保存为新修订" })).toBeDisabled();

  // 撤销绕行连线并改接替代判断节点 n-alt -> n-sell，校验通过后可保存重开
  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(screen.getByText(/6 节点 · 3 连线/)).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText(/不可计算出口须经替代判断后方可进入交易节点/)).not.toBeInTheDocument());

  connectPorts(container, "n-r1", "incomputable", "n-alt", "in");
  connectPorts(container, "n-alt", "rule-1", "n-sell", "in");
  expect(screen.getByText(/6 节点 · 5 连线/)).toBeInTheDocument();

  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));
  expect(savedRevision?.graph.nodes.find((n) => n.node_id === "n-r1")?.config).toMatchObject({
    kind: "route",
    match_mode: "exclusive",
    show_incomputable: true, unit_ids: [],
  });
  expect(savedRevision?.graph.edges).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ source_node_id: "n-r1", source_port_id: "incomputable", target_node_id: "n-alt" }),
      expect.objectContaining({ source_node_id: "n-alt", source_port_id: "rule-1", target_node_id: "n-sell" }),
    ]),
  );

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
        builtin: false,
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
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "策略一", point_in_time: true }],
    },
  ]);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u1",
        config: { name: "主单元", max_holdings: 10, max_single_position_pct: null, base_position_limit_pct: "1" },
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
    nt("route", "条件分流", "process", ["candidate", "position"]),
    nt("set", "集合运算", "process", ["candidate", "position"]),
  ];

  const makeRule = (port_id: string, name: string, threshold: number) => ({
    port_id,
    name,
    custom_name: false, pass_mode: "every_match" as const,
    condition: {
      kind: "group" as const,
      combine: "all" as const,
      items: [
        {
          kind: "compare" as const,
          left: formulaOperand(
            {
              formula_id: "f-ma",
              outputs: ["值"],
              parameters: {},
              inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 5 },
            },
            "值",
          ),
          comparison: { operator: "ge" as const, threshold: constantOperand(threshold), upper: null },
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
          name: "",
          config: {
            kind: "trigger",
            name: "盘中",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src", x: 240, y: 120, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-r1",
          x: 460,
          y: 100,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [makeRule("tier-20", "高档", 20), makeRule("tier-10", "中档", 10)],
          },
        },
        {
          node_id: "n-r2",
          x: 740,
          y: 20,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [makeRule("sub-hit", "细分", 30)],
          },
        },
        { node_id: "n-union", x: 740, y: 140, enabled: true, name: "", config: { kind: "set", operation: "union" } },
        { node_id: "n-diff", x: 740, y: 260, enabled: true, name: "", config: { kind: "set", operation: "difference" } },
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
    connectPorts(container, srcNode, srcPort, tgtNode, tgtPort);
  };

  wire("n-r1", "tier-20", "n-union", "in");
  wire("n-r1", "tier-10", "n-union", "in");
  wire("n-r1", "tier-20", "n-diff", "minuend");
  wire("n-r1", "tier-10", "n-diff", "subtrahend");
  wire("n-r1", "tier-20", "n-r2", "in");
  expect(screen.getByText(/6 节点 · 7 连线/)).toBeInTheDocument();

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
  const diffEdges = renderedEdges.filter((el) => el.getAttribute("data-target-node") === "n-diff");
  expect(diffEdges).toHaveLength(2);
  expect(new Set(diffEdges.map((el) => el.getAttribute("data-target-port"))).size).toBe(2);
});

it("页面配置排序名次与得分分流及截取，保存重开后保留；切逐条件或改线丢失能力时即时告警并阻止保存", async () => {
  const types: NodeType[] = [
    ...NODE_TYPES,
    nt("sort", "排序", "process", ["candidate", "position"]),
    nt("route", "条件分流", "process", ["candidate", "position"]),
    nt("take", "截取", "process", ["candidate", "position"]),
  ];
  vi.spyOn(api, "strategies").mockResolvedValue([
    {
      plugin_id: "niulai",
      plugin_name: "Niulai",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "策略一", point_in_time: true }],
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
        builtin: false,
      },
    ],
    total: 1,
    refreshed_at: "2026-12-05T01:00:00Z",
  });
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
          name: "",
          config: {
            kind: "trigger",
            name: "盘中",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src", x: 220, y: 120, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-sort",
          x: 420,
          y: 120,
          enabled: true,
          name: "",
          config: {
            kind: "sort",
            method: "weighted",
            terms: [
              {
                direction: "descending",
                weight: 1,
                value: formulaOperand(
                  {
                    formula_id: "f-score",
                    outputs: ["分"],
                    parameters: {},
                    inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 1 },
                  },
                  "分",
                ),
              },
              {
                direction: "descending",
                weight: 1,
                value: { kind: "field", namespace: "market", field: "last", unit_scope: "current", unit_id: null },
              },
            ],
          },
        },
        {
          node_id: "n-route",
          x: 640,
          y: 100,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
            rules: [
              {
                port_id: "rule-rank",
                name: "原名次前二",
                custom_name: true, pass_mode: "every_match" as const,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: { kind: "field", namespace: "sort", field: "rank", unit_scope: "current" },
                      comparison: { operator: "le", threshold: { kind: "constant", value: 2 , unit: "number"}, upper: null },
                    },
                  ],
                },
              },
              {
                port_id: "rule-score",
                name: "高评分档",
                custom_name: true, pass_mode: "every_match" as const,
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" },
                      comparison: { operator: "ge", threshold: { kind: "constant", value: 60 , unit: "number"}, upper: null },
                    },
                  ],
                },
              },
            ],
          },
        },
        { node_id: "n-take", x: 900, y: 120, enabled: true, name: "", config: { kind: "take", count: 2 } },
      ],
      edges: [
        { kind: "start", edge_id: "e-0", source_node_id: "n-trg", source_port_id: "start", target_node_id: "n-src", target_port_id: "start" },
        { kind: "data", edge_id: "e-1", source_node_id: "n-src", source_port_id: "out", target_node_id: "n-sort", target_port_id: "in" },
        { kind: "data", edge_id: "e-2", source_node_id: "n-sort", source_port_id: "out", target_node_id: "n-route", target_port_id: "in" },
        { kind: "data", edge_id: "e-3", source_node_id: "n-route", source_port_id: "rule-rank", target_node_id: "n-take", target_port_id: "in" },
      ],
    },
  };

  vi.spyOn(api, "inspectGraph").mockImplementation(async (_wid, g) => {
    const sort = g.nodes.find((n) => n.node_id === "n-sort");
    const routeInFromSort = g.edges.some((e) => e.source_node_id === "n-sort" && e.target_node_id === "n-route");
    const issues = [];
    if (!routeInFromSort) {
      issues.push(
        { code: "invalid" as const, message: "须有本路径可用的排序依据", field: "value", node_id: "n-route", port_id: "rule-rank" },
        { code: "invalid" as const, message: "须有本路径可用的排序依据", field: "value", node_id: "n-route", port_id: "rule-score" },
      );
    } else if (sort?.config.kind === "sort" && sort.config.method === "lexicographic") {
      issues.push({
        code: "invalid" as const,
        message: "须有本路径可用的排序依据",
        field: "value",
        node_id: "n-route",
        port_id: "rule-score",
      });
    }
    return { valid: issues.length === 0, issues, warnings: [] };
  });

  const { container, unmount } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={baseRev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  expect(screen.queryByRole("region", { name: "校验问题" })).not.toBeInTheDocument();
  const takeNode = container.querySelector("[data-canvas-node='n-take']") as HTMLElement;
  selectNode(takeNode);
  const countInput = await screen.findByLabelText("保留数量");
  fireEvent.change(countInput, { target: { value: "3" } });
  fireEvent.change(countInput, { target: { value: "2" } });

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

  const sortNode = reopened.container.querySelector("[data-canvas-node='n-sort']") as HTMLElement;
  selectNode(sortNode);
  fireEvent.click(within(await reopened.findByRole("radiogroup", { name: "排序方式" })).getByRole("radio", { name: "逐项排序" }));

  const issueRegion = await reopened.findByRole("region", { name: "校验问题" });
  expect(issueRegion).toHaveTextContent(/高评分档.*须有本路径可用的排序依据/);
  expect(reopened.getByRole("button", { name: "保存为新修订" })).toBeDisabled();

  fireEvent.click(within(issueRegion).getByRole("button", { name: /须有本路径可用的排序依据/ }));
  expect(reopened.container.querySelector("[data-panel-rule='rule-score'][data-rule-focused='true']")).toBeTruthy();

  const e2 = reopened.container.querySelector("[data-edge-id='e-2']") as HTMLElement;
  fireEvent.click(e2);
  fireEvent.keyDown(window, { key: "Delete" });
  connectPorts(reopened.container, "n-src", "out", "n-route", "in");

  await waitFor(() => {
    const afterRewire = reopened.getByRole("region", { name: "校验问题" });
    expect(afterRewire).toHaveTextContent(/原名次前二.*须有本路径可用的排序依据/);
    expect(afterRewire).toHaveTextContent(/高评分档.*须有本路径可用的排序依据/);
  });
  expect(reopened.getByRole("button", { name: "保存为新修订" })).toBeDisabled();

  const directEdge = [...reopened.container.querySelectorAll("[data-edge-id]")].find(
    (el) => el.getAttribute("data-source-node") === "n-src" && el.getAttribute("data-target-node") === "n-route",
  ) as HTMLElement;
  fireEvent.click(directEdge);
  fireEvent.keyDown(window, { key: "Delete" });
  connectPorts(reopened.container, "n-sort", "out", "n-route", "in");
  selectNode(sortNode);
  fireEvent.click(within(await reopened.findByRole("radiogroup", { name: "排序方式" })).getByRole("radio", { name: "加权评分" }));

  await waitFor(() => expect(reopened.queryByRole("region", { name: "校验问题" })).not.toBeInTheDocument());
  expect(reopened.getByRole("button", { name: "保存为新修订" })).toBeEnabled();
});

test("编辑器展示规则遮蔽非阻断警告且允许保存，调序后警告消失", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([
    {
      plugin_id: "niulai",
      plugin_name: "牛来",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "策略1", point_in_time: true }],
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
        builtin: false,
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
    nt("route", "条件分流", "process", ["candidate", "position"]),
  ];
  const makeRule = (port_id: string, name: string, threshold: number) => ({
    port_id,
    name,
    custom_name: true, pass_mode: "every_match" as const,
    condition: {
      kind: "group" as const,
      combine: "all" as const,
      items: [
        {
          kind: "compare" as const,
          left: formulaOperand(
            {
              formula_id: "f",
              outputs: ["out"],
              parameters: {},
              inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 10 },
            },
            "out",
          ),
          comparison: { operator: "ge" as const, threshold: constantOperand(threshold), upper: null },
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
          name: "",
          config: {
            kind: "trigger",
            name: "手动",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src", x: 240, y: 120, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        {
          node_id: "n-rt",
          x: 460,
          y: 120,
          enabled: true,
          name: "",
          config: {
            kind: "route",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false, unit_ids: [],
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

  vi.spyOn(api, "inspectGraph").mockImplementation(async (_wid, g) => {
    const rt = g.nodes.find((n) => n.node_id === "n-rt");
    const rules = rt?.config.kind === "route" ? rt.config.rules : [];
    const idx10 = rules.findIndex((r) => r.port_id === "r10");
    const idx20 = rules.findIndex((r) => r.port_id === "r20");
    const warnings =
      idx10 >= 0 && idx20 > idx10
        ? [
            {
              kind: "shadowed" as const,
              node_id: "n-rt",
              port_id: "r20",
              related_port_id: "r10",
              message: "规则「至少20%」被先前规则「至少10%」确定遮蔽，将永远不会命中",
            },
          ]
        : [];
    return { valid: true, issues: [], warnings };
  });

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={rev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  expect(await screen.findByText("1 项警告")).toBeInTheDocument();
  expect(screen.queryByText(/个问题/)).toBeNull();

  const r20Row = container.querySelector("[data-canvas-node='n-rt'] [data-route-row='r20']") as HTMLElement;
  fireEvent.click(r20Row);
  expect(container.querySelector("[data-panel-rule='r20'] [data-rule-warning='shadowed']")).not.toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "复制规则 至少20%" }));
  const saveBtn = screen.getByRole("button", { name: "保存为新修订" });
  expect(saveBtn).not.toBeDisabled();
  fireEvent.click(saveBtn);
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));

  const dupDeleteBtn = screen
    .getAllByRole("button", { name: /^删除规则 至少20%/ })
    .find((btn) => btn.getAttribute("aria-label") !== "删除规则 至少20%")!;
  fireEvent.click(dupDeleteBtn);
  fireEvent.click(screen.getByRole("button", { name: "上移规则 至少20%" }));
  await waitFor(() => expect(screen.queryByText(/项警告/)).toBeNull());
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
    nt("take", "截取", "process", ["candidate"]),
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
          name: "",
          config: {
            kind: "trigger",
            name: "开盘",
            schedule: { mode: "manual" },
            run_seconds: 60,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        { node_id: "n-src", x: 240, y: 80, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" } },
        { node_id: "n-tk", x: 480, y: 80, enabled: true, name: "", config: { kind: "take", count: 3 } },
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

  const srcCard = container.querySelector("[data-canvas-node='n-src']") as HTMLElement;
  selectNode(srcCard);
  expect(screen.getByLabelText("检查器")).toBeInTheDocument();

  const dataEdge = container.querySelector("[data-edge-id='e-data']") as SVGGElement;
  fireEvent.click(dataEdge);
  expect(screen.queryByLabelText("检查器")).not.toBeInTheDocument();

  const quickDelBtn = container.querySelector("[data-edge-delete='e-data']") as HTMLButtonElement;
  expect(quickDelBtn).not.toBeNull();
  fireEvent.click(quickDelBtn);
  expect(screen.getByText(/3 节点 · 1 连线/)).toBeInTheDocument();
  expect(container.querySelector("[data-edge-id='e-data']")).toBeNull();

  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(screen.getByText(/3 节点 · 2 连线/)).toBeInTheDocument();
  expect(container.querySelector("[data-edge-id='e-data']")).not.toBeNull();

  const startEdge = container.querySelector("[data-edge-id='e-start']") as SVGGElement;
  fireEvent.mouseEnter(startEdge);
  const startDelBtn = container.querySelector("[data-edge-delete='e-start']") as HTMLButtonElement;
  expect(startDelBtn).not.toBeNull();
  fireEvent.click(startDelBtn);
  expect(screen.getByText(/3 节点 · 1 连线/)).toBeInTheDocument();

  const dataEdgeAgain = container.querySelector("[data-edge-id='e-data']") as SVGGElement;
  fireEvent.contextMenu(dataEdgeAgain, { clientX: 430, clientY: 110 });
  expect(screen.queryByLabelText("检查器")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("menuitem", { name: /删除连线/ }));
  expect(screen.getByText(/3 节点 · 0 连线/)).toBeInTheDocument();
});

it("按触发、获取、处理、执行组织四类菜单，支持出口加号建节点、线上插入、歧义输入角色询问、节点组复制与自定义名称/非默认折叠摘要", async () => {
  const user = userEvent.setup();
  vi.spyOn(api, "strategies").mockResolvedValue([
    {
      plugin_id: "niulai",
      plugin_name: "Niulai",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "竞价长龙", point_in_time: true }],
    },
  ]);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u-live",
        environment: "live",
        config: { name: "主仓", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
        archived: false,
        cash: "100000",
        reserved_cash: "0",
        occupied_holding_quota: 0,
        blockers: [],
        submission_paused: false,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "workflowDraft").mockResolvedValue({ workflow_id: "wf-1", draft_version: 0, draft: null });
  vi.spyOn(api, "saveWorkflowDraft").mockResolvedValue({
    workflow_id: "wf-1",
    base_revision_id: "rev-1",
    draft_version: 1,
    updated_at: NOW,
    graph: REV.graph,
  });

  const types: NodeType[] = [
    nt("trigger", "触发入口", "trigger", []),
    nt("source", "选股来源", "fetch", []),
    nt("positions", "读取持仓", "fetch", []),
    nt("route", "条件分流", "process", ["candidate", "position"]),
    nt("set", "集合运算", "process", ["candidate", "position"]),
    nt("sort", "排序", "process", ["candidate", "position"]),
    nt("take", "截取", "process", ["candidate", "position"]),
    nt("trade", "交易", "action", ["stocks"]),
  ];

  const rev: Revision = {
    workflow_id: "wf-1",
    revision_id: "rev-1",
    graph: {
      nodes: [
        {
          node_id: "n-trg",
          x: 40,
          y: 80,
          enabled: true,
          name: "",
          config: {
            kind: "trigger",
            name: "开盘入口",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        {
          node_id: "n-src",
          x: 280,
          y: 80,
          enabled: true,
          name: "",
          config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" },
        },
        {
          node_id: "n-diff",
          x: 280,
          y: 260,
          enabled: true,
          name: "",
          config: { kind: "set", operation: "difference" },
        },
      ],
      edges: [
        {
          kind: "start",
          edge_id: "e-start",
          source_node_id: "n-trg",
          source_port_id: "start",
          target_node_id: "n-src",
          target_port_id: "start",
        },
      ],
    },
  };

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={{ ...WF, has_draft: false }} revision={rev} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // 1. 四类节点面板：仅提供原生节点（触发入口、获取、处理、执行含统一交易节点）+ 画布标注
  const addMenu = await openNodePalette(user);
  expect(within(addMenu).getByText("触发")).toBeInTheDocument();
  expect(within(addMenu).getByText("获取")).toBeInTheDocument();
  expect(within(addMenu).getByText("处理")).toBeInTheDocument();
  expect(within(addMenu).getByText("执行")).toBeInTheDocument();
  expect(within(addMenu).getByRole("button", { name: /^触发入口/ })).toBeInTheDocument();
  expect(within(addMenu).getByRole("button", { name: /^交易/ })).toBeInTheDocument();
  expect(within(addMenu).queryByRole("button", { name: /^定时/ })).not.toBeInTheDocument();
  expect(within(addMenu).queryByRole("button", { name: /^买入/ })).not.toBeInTheDocument();
  await user.keyboard("{Escape}");

  // 2. 从来源出口点击「＋」添加交易节点：自动连接并打开配置面板，原地切换调仓/买入保留节点身份与连线
  const srcCard = container.querySelector("[data-canvas-node='n-src']") as HTMLElement;
  const srcPlus = within(srcCard).getByRole("button", { name: "在「选股来源」右侧追加节点" });
  await user.click(srcPlus);
  const quickMenu = await screen.findByRole("menu", { name: "快捷添加节点" });
  await user.click(within(quickMenu).getByRole("menuitem", { name: "交易" }));
  expect(screen.getByLabelText("检查器")).toBeInTheDocument();
  expect(screen.getByText(/4 节点 · 2 连线/)).toBeInTheDocument();
  const initialEdge = [...container.querySelectorAll("[data-edge-id]")].find(
    (el) => el.getAttribute("data-source-node") === "n-src",
  ) as SVGGElement;
  const tradeNodeId = initialEdge.getAttribute("data-target-node")!;
  await user.click(within(screen.getByLabelText("检查器")).getByRole("radio", { name: "调仓" }));
  expect(screen.getByText(/4 节点 · 2 连线/)).toBeInTheDocument();
  expect(
    container.querySelector(`[data-edge-id='${initialEdge.getAttribute("data-edge-id")}'][data-target-node='${tradeNodeId}']`),
  ).not.toBeNull();
  await user.click(within(screen.getByLabelText("检查器")).getByRole("radio", { name: "买入" }));

  // 3. 编辑自定义名称 + 展开更多设置修改数量不足处理与优先级，验证画布展示自定义名称与非默认摘要
  const nameInput = screen.getByRole("textbox", { name: "节点名称" });
  fireEvent.change(nameInput, { target: { value: "早盘主仓买入" } });
  const moreBtn = screen.getByRole("button", { name: /更多设置/ });
  expect(moreBtn.parentElement).toHaveClass("shrink-0");
  expect(screen.queryByRole("button", { name: /高级设置/ })).not.toBeInTheDocument();
  const inspectorScroll = screen.getByLabelText("检查器").querySelector(".overflow-y-auto");
  expect(inspectorScroll).not.toBeNull();
  expect(inspectorScroll).not.toHaveClass("flex-col");
  await user.click(moreBtn);
  expect(screen.queryByRole("checkbox", { name: "开盘集合竞价" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("radio", { name: "整笔跳过" }));
  expect(screen.getByRole("button", { name: "优先级说明" })).toBeInTheDocument();
  fireEvent.change(screen.getByRole("textbox", { name: "优先级" }), { target: { value: "3" } });
  await user.click(screen.getByRole("button", { name: /更多设置/ }));
  const inspector = within(screen.getByLabelText("检查器"));
  expect(inspector.getByRole("button", { name: /更多设置/ })).toHaveTextContent("不足跳过 · 优先级 3");
  const buyCard = [...container.querySelectorAll("[data-canvas-node]")].find((el) =>
    el.textContent?.includes("早盘主仓买入"),
  ) as HTMLElement;
  expect(buyCard).toBeTruthy();
  expect(buyCard.textContent).toContain("优先级 3");
  expect(buyCard.textContent).toContain("不足跳过");

  // 4. 在数据连线上插入截取节点，再验证撤销/重做
  const dataEdge = [...container.querySelectorAll("[data-edge-id]")].find(
    (el) => el.getAttribute("data-source-node") === "n-src",
  ) as SVGGElement;
  expect(dataEdge).toBeTruthy();
  const dataEdgeId = dataEdge.getAttribute("data-edge-id")!;
  fireEvent.mouseEnter(dataEdge);
  const insertBtn = container.querySelector(`[data-edge-insert='${dataEdgeId}']`) as HTMLButtonElement;
  expect(insertBtn).not.toBeNull();
  await user.click(insertBtn);
  const insertMenu = await screen.findByRole("menu", { name: "在线上插入节点" });
  await user.click(within(insertMenu).getByRole("menuitem", { name: "截取" }));
  expect(await screen.findByText(/5 节点 · 3 连线/)).toBeInTheDocument();
  expect(screen.getByLabelText("检查器")).toHaveTextContent("截取");

  fireEvent.keyDown(window, { key: "z", ctrlKey: true });
  expect(screen.getByText(/4 节点 · 2 连线/)).toBeInTheDocument();
  fireEvent.keyDown(window, { key: "y", ctrlKey: true });
  expect(await screen.findByText(/5 节点 · 3 连线/)).toBeInTheDocument();

  // 5. 连接来源输出到差集节点排除名单端口
  connectPorts(container, "n-src", "out", "n-diff", "subtrahend");
  expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument();
  expect(
    container.querySelector("[data-edge-id][data-target-node='n-diff'][data-target-port='subtrahend']"),
  ).not.toBeNull();

  // 6. 多选一组节点并复制粘贴，保留内部连线
  selectNode(srcCard);
  const takeCard = [...container.querySelectorAll("[data-canvas-node]")].find((el) =>
    el.textContent?.includes("截取"),
  ) as HTMLElement;
  selectNode(takeCard, { shiftKey: true });
  expect(screen.getByText("已选 2 个节点")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "复制" }));
  fireEvent.keyDown(window, { key: "v", ctrlKey: true });
  expect(screen.getByText(/7 节点 · 5 连线/)).toBeInTheDocument();
});

it("未完成草稿自动暂存不产生正式修订，重开恢复未保存草稿并支持放弃与正式保存传递序号", async () => {
  const user = userEvent.setup();
  vi.spyOn(api, "strategies").mockResolvedValue([
    {
      plugin_id: "niulai",
      plugin_name: "Niulai",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "竞价长龙", point_in_time: true }],
    },
  ]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  let serverVersion = 0;
  let storedDraft: {
    workflow_id: string;
    base_revision_id: string;
    draft_version: number;
    updated_at: string;
    graph: Revision["graph"];
  } | null = null;

  const getDraft = vi.spyOn(api, "workflowDraft").mockImplementation(async () => ({
    workflow_id: "wf-1",
    draft_version: serverVersion,
    draft: storedDraft,
  }));
  const saveDraft = vi.spyOn(api, "saveWorkflowDraft").mockImplementation(async (_wid, body) => {
    serverVersion = body.draft_version;
    storedDraft = {
      workflow_id: "wf-1",
      base_revision_id: body.base_revision_id,
      draft_version: body.draft_version,
      updated_at: NOW,
      graph: structuredClone(body.graph) as Revision["graph"],
    };
    return storedDraft;
  });
  const discardDraft = vi.spyOn(api, "discardWorkflowDraft").mockImplementation(async (_wid, ver) => {
    serverVersion = Math.max(serverVersion + 1, ver ?? 0);
    storedDraft = null;
    return { workflow_id: "wf-1", draft_version: serverVersion, draft: null };
  });
  const saveRev = vi.spyOn(api, "saveRevision").mockImplementation(async (_wid, body) => ({
    workflow_id: "wf-1",
    revision_id: "rev-2",
    graph: structuredClone(body.graph) as Revision["graph"],
    affected_entries: [],
  }));

  const types: NodeType[] = [
    nt("trigger", "触发入口", "trigger", []),
    nt("source", "选股来源", "fetch", []),
    nt("trade", "交易", "action", ["stocks"]),
  ];

  const { container, unmount } = render(
    <TooltipProvider>
      <GraphEditor wf={{ ...WF, has_draft: false }} revision={REV} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  await waitFor(() => expect(getDraft).toHaveBeenCalledTimes(1));

  // 添加一个未配置单元的交易节点（未完成草稿），自动暂存不产生正式修订
  const srcCard = container.querySelector("[data-canvas-node='n-src']") as HTMLElement;
  await user.click(within(srcCard).getByRole("button", { name: "在「选股来源」右侧追加节点" }));
  await user.click(within(await screen.findByRole("menu", { name: "快捷添加节点" })).getByRole("menuitem", { name: "交易" }));
  fireEvent.change(screen.getByRole("textbox", { name: "节点名称" }), { target: { value: "未完成买入草稿" } });

  await waitFor(() => expect(saveDraft).toHaveBeenCalled(), { timeout: 2000 });
  expect(saveRev).not.toHaveBeenCalled();
  expect(storedDraft).not.toBeNull();

  // 模拟关闭页面并重开编辑器：恢复未完成草稿并显示「未保存」和「放弃草稿」
  unmount();
  const reopened = render(
    <TooltipProvider>
      <GraphEditor wf={{ ...WF, has_draft: true }} revision={REV} nodeTypes={types} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  expect(await screen.findByText("未完成买入草稿")).toBeInTheDocument();
  expect(screen.getByText("未保存")).toBeInTheDocument();
  expect(screen.getByText("草稿已暂存")).toBeInTheDocument();

  // 点击「放弃草稿」恢复到正式修订，并调用服务端放弃接口
  await user.click(screen.getByRole("button", { name: "放弃草稿" }));
  await waitFor(() => expect(discardDraft).toHaveBeenCalledTimes(1));
  expect(screen.queryByText("未完成买入草稿")).not.toBeInTheDocument();
  expect(screen.getByText(/2 节点 · 1 连线/)).toBeInTheDocument();

  // 改名合法节点并正式保存，提交最新 draft_version
  const srcCard2 = reopened.container.querySelector("[data-canvas-node='n-src']") as HTMLElement;
  selectNode(srcCard2);
  fireEvent.change(screen.getByRole("textbox", { name: "节点名称" }), { target: { value: "正式来源名" } });
  await waitFor(() => expect(saveDraft.mock.calls.length).toBeGreaterThanOrEqual(2), { timeout: 2000 });
  await user.click(screen.getByRole("button", { name: "保存为新修订" }));
  await waitFor(() => expect(saveRev).toHaveBeenCalledTimes(1));
  expect(saveRev.mock.calls[0]![1].draft_version).toBeGreaterThan(1);
});

it("添加节点菜单提供原生触发入口与交易节点，并可在检查器中直接切换调度模式与操作类型", async () => {
  const user = userEvent.setup();
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "watchlists").mockResolvedValue([]);
  vi.spyOn(api, "workflowDraft").mockResolvedValue({ workflow_id: "wf-1", draft_version: 0, draft: null });
  vi.spyOn(api, "saveWorkflowDraft").mockImplementation(async (_wid, body) => ({
    workflow_id: "wf-1",
    base_revision_id: body.base_revision_id,
    draft_version: body.draft_version,
    updated_at: NOW,
    graph: structuredClone(body.graph) as Revision["graph"],
  }));

  render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  const menu1 = await openNodePalette(user);
  await user.click(within(menu1).getByRole("button", { name: /^触发入口/ }));
  expect(screen.getByDisplayValue("触发入口")).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "调度模式" })).toHaveTextContent("仅手动");

  const menu2 = await openNodePalette(user);
  await user.click(within(menu2).getByRole("button", { name: /^交易/ }));
  expect(within(screen.getByLabelText("检查器")).getByRole("radio", { name: "买入" })).toHaveAttribute(
    "aria-checked",
    "true",
  );
  await user.click(within(screen.getByLabelText("检查器")).getByRole("radio", { name: "卖出" }));
  expect(within(screen.getByLabelText("检查器")).getByRole("radio", { name: "卖出" })).toHaveAttribute(
    "aria-checked",
    "true",
  );
});

it("小于 1024px 时三栏调试弹窗展示三段切换条，保持三栏挂载并仅全高显示当前选中栏", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "watchlists").mockResolvedValue([]);
  vi.spyOn(api, "workflowDraft").mockResolvedValue({ workflow_id: "wf-1", draft_version: 0, draft: null });
  vi.spyOn(api, "inspectGraph").mockResolvedValue({ valid: true, issues: [], warnings: [] });

  const originalMatchMedia = window.matchMedia;
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes("1023px"),
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));

  try {
    const { container } = render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={() => {}} onClose={() => {}} />
      </TooltipProvider>,
    );

    const srcCard = container.querySelector("[data-canvas-node='n-src']") as HTMLElement;
    expect(srcCard).not.toBeNull();
    fireEvent.doubleClick(srcCard);

    const dialogEl = await screen.findByRole("dialog");
    const dialog = within(dialogEl);

    const tablist = dialog.getByRole("tablist", { name: "调试分栏切换" });
    const inputTab = within(tablist).getByRole("tab", { name: "输入" });
    const configTab = within(tablist).getByRole("tab", { name: /参数配置/ });
    const outputTab = within(tablist).getByRole("tab", { name: /本节点输出/ });

    const inputSection = dialogEl.querySelector('section[aria-label="上游输入"]') as HTMLElement;
    const configSection = dialogEl.querySelector('section[aria-label="节点配置"]') as HTMLElement;
    const outputSection = dialogEl.querySelector('section[aria-label="试算输出"]') as HTMLElement;
    expect(inputSection).not.toBeNull();
    expect(configSection).not.toBeNull();
    expect(outputSection).not.toBeNull();

    expect(configTab).toHaveAttribute("aria-selected", "true");
    expect(configSection.className).not.toContain("hidden");
    expect(inputSection.className).toContain("hidden");
    expect(outputSection.className).toContain("hidden");

    fireEvent.click(inputTab);
    expect(inputTab).toHaveAttribute("aria-selected", "true");
    expect(inputSection.className).not.toContain("hidden");
    expect(configSection.className).toContain("hidden");
    expect(outputSection.className).toContain("hidden");

    fireEvent.click(outputTab);
    expect(outputTab).toHaveAttribute("aria-selected", "true");
    expect(outputSection.className).not.toContain("hidden");
    expect(inputSection.className).toContain("hidden");
    expect(configSection.className).toContain("hidden");

    fireEvent.keyDown(tablist, { key: "ArrowLeft" });
    expect(configTab).toHaveAttribute("aria-selected", "true");
    expect(configSection.className).not.toContain("hidden");
  } finally {
    window.matchMedia = originalMatchMedia;
  }
});
