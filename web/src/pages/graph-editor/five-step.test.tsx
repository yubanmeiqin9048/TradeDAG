import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, type NodeType, type Revision, type Workflow } from "@/api/resources";
import { TooltipProvider } from "@/components/ui/tooltip";
import { getNodeTypes } from "@/lib/field-catalog";
import type { NodeKind } from "@/lib/graph";
import { renderWithRouter as render } from "@/test/router";

import { GraphEditor } from "./index";

const NOW = "2026-12-05T01:00:00Z";

const nt = (kind: NodeKind, name: string): NodeType => ({
  ...getNodeTypes().find((t) => t.kind === kind)!,
  name,
});

const ALL_TYPES: NodeType[] = [
  nt("trigger", "触发入口"),
  nt("source", "选股来源"),
  nt("route", "筛选"),
  nt("sort", "排序"),
  nt("trade", "交易"),
];

const WF: Workflow = {
  workflow_id: "wf-five",
  name: "五步选股",
  revision_id: "rev-0",
  paused: true,
  archived: false,
  live_authorized: false,
  simulated_authorized: false,
  entry_count: 0,
  live_authorized_entries: 0,
  simulated_authorized_entries: 0,
  running_entries: 0,
  run_state: "paused",
  has_draft: false,
};

const EMPTY_REV: Revision = {
  workflow_id: "wf-five",
  revision_id: "rev-0",
  graph: { nodes: [], edges: [] },
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("五步最短选股流程可在画布中按出口加号依次搭建，单路筛选不暴露分流方式且无需公式", async () => {
  vi.spyOn(api, "strategies").mockResolvedValue([
    {
      plugin_id: "niulai",
      plugin_name: "选股插件",
      available: true,
      reason: null,
      strategies: [{ plugin_id: "niulai", strategy_id: "morning_star", name: "早盘动量" }],
    },
  ]);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u1",
        config: { name: "模拟主仓", max_holdings: 10, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
        environment: "simulated",
        archived: false,
        cash: "100000",
        reserved_cash: "0",
        occupied_holding_quota: 0,
        blockers: [],
        effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "watchlists").mockResolvedValue([]);
  vi.spyOn(api, "workflowDraft").mockResolvedValue({
    workflow_id: WF.workflow_id,
    draft_version: 0,
    draft: null,
  });
  vi.spyOn(api, "saveWorkflowDraft").mockResolvedValue({
    workflow_id: WF.workflow_id,
    base_revision_id: "rev-0",
    draft_version: 1,
    updated_at: NOW,
    graph: { nodes: [], edges: [] },
  });
  vi.spyOn(api, "listAvailableFields").mockResolvedValue({
    node_id: "n-filter",
    fields: [
      {
        namespace: "market",
        field: "change_pct",
        label: "涨跌幅",
        display_label: "涨跌幅",
        category: "market",
        unit: "percent",
        expression_token: "涨跌幅",
        source_node_id: null,
        source_label: null,
        disambiguate_source: false,
        supports_security_override: true,
        description: "当日涨跌幅",
      },
      {
        namespace: "market",
        field: "amount",
        label: "成交额",
        display_label: "成交额",
        category: "market",
        unit: "yuan",
        expression_token: "成交额",
        source_node_id: null,
        source_label: null,
        disambiguate_source: false,
        supports_security_override: true,
        description: "当日成交额",
      },
    ],
  });

  const { container } = render(
    <TooltipProvider>
      <GraphEditor wf={WF} revision={EMPTY_REV} nodeTypes={ALL_TYPES} onSaved={() => {}} onClose={() => {}} />
    </TooltipProvider>,
  );

  // Step 1: Add 触发入口 from toolbar menu
  fireEvent.click(screen.getByRole("button", { name: "添加节点" }));
  fireEvent.click(await screen.findByText("触发入口"));
  await waitFor(() => expect(screen.getByText(/1 节点 · 0 连线/)).toBeInTheDocument());

  // Step 2: Click + on trigger start port -> 选股来源
  const clickAddOnLatest = async (portId: string, label: string) => {
    const buttons = Array.from(container.querySelectorAll(`[data-port-add="${portId}"]`));
    const btn = buttons[buttons.length - 1] as HTMLElement;
    expect(btn).toBeTruthy();
    fireEvent.click(btn);
    const items = await screen.findAllByText(label);
    fireEvent.click(items[items.length - 1]!);
  };

  await clickAddOnLatest("start", "选股来源");
  await waitFor(() => expect(screen.getByText(/2 节点 · 1 连线/)).toBeInTheDocument());

  // Step 3: Click + on source out port -> 筛选 (single rule, no match-mode selector exposed!)
  await clickAddOnLatest("out", "筛选");
  await waitFor(() => expect(screen.getByText(/3 节点 · 2 连线/)).toBeInTheDocument());
  expect(screen.queryByText("按顺序匹配")).not.toBeInTheDocument();
  expect(screen.queryByText("分别匹配")).not.toBeInTheDocument();

  // Step 4: Click + on single route rule port -> 排序
  const routeRuleAdd = Array.from(container.querySelectorAll("[data-port-add]")).find(
    (el) => el.getAttribute("data-port-add")?.startsWith("rule") || el.getAttribute("data-port-add") === "match",
  ) as HTMLElement | undefined;
  const fallbackPort = routeRuleAdd ?? (Array.from(container.querySelectorAll("[data-port-add]")).at(-1) as HTMLElement);
  fireEvent.click(fallbackPort);
  const sortItems = await screen.findAllByText("排序");
  fireEvent.click(sortItems[sortItems.length - 1]!);
  await waitFor(() => expect(screen.getByText(/4 节点 · 3 连线/)).toBeInTheDocument());

  // Step 5: Click + on sort out port -> 交易
  await clickAddOnLatest("out", "交易");
  await waitFor(() => expect(screen.getByText(/5 节点 · 4 连线/)).toBeInTheDocument());
});
