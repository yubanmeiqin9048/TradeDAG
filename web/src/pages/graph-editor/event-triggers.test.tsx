import { useState } from "react";
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type EntryEvent, type EntryOverview, type Revision, type Unit, type Watchlist, type Workflow } from "@/api/resources";
import { TooltipProvider } from "@/components/ui/tooltip";
import {
  collectAvailableFieldsLocal,
  defaultConfig,
  nodePorts,
  validate,
  type DraftNode,
  type Graph,
  type NodeConfig,
} from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";
import { describeEntryState, formatScheduleFull } from "@/lib/entry-summary";
import { renderPage, renderWithRouter } from "@/test/router";
import { selectOption } from "@/test/ui";

import { Canvas } from "./canvas";
import { NodeForm, type Catalog } from "./node-form";
import { WorkflowsPage } from "../workflows";

const WATCHLISTS: Watchlist[] = [
  {
    watchlist_id: "wl-1",
    name: "早盘观察池",
    lifetime: "trading_day",
    created_at: "2026-11-20T09:30:00+08:00",
    updated_at: "2026-11-20T09:35:00+08:00",
    member_count: 3,
    trading_date: "2026-11-20",
  },
];

const UNITS: Unit[] = [
  {
    unit_id: "u-live",
    config: { name: "实盘主单元", max_holdings: 5, max_single_position_pct: null },
    environment: "live",
    archived: false,
    cash: "100000",
    reserved_cash: "0",
    occupied_holding_quota: 0,
    cycle_id: null,
    fee_rule: null,
    blockers: [],
    submission_paused: false,
  },
];

const CATALOG: Catalog = {
  strategies: [],
  units: UNITS,
  formulas: [],
  watchlists: WATCHLISTS,
};

function makeNode(node_id: string, config: NodeConfig, x = 0, y = 0): DraftNode {
  return { node_id, x, y, enabled: true, config, name: "" };
}

describe("Event-driven TriggerNode (watchlist_event & order_event)", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("exposes both out (data) and start ports on event triggers and renders both ports on Canvas", () => {
    const wlTrigger = makeNode(
      "t_wl",
      {
        kind: "trigger",
        name: "入池触发",
        schedule: { mode: "watchlist_event", watchlist_id: "wl-1", change: "joined" },
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
      },
      40,
      40,
    );
    const ports = nodePorts(wlTrigger.config);
    expect(ports.map((p) => `${p.port_id}:${p.edge_kind}`)).toEqual(["out:data", "start:start"]);

    const ordTrigger = makeNode(
      "t_ord",
      {
        kind: "trigger",
        name: "成交触发",
        schedule: {
          mode: "order_event",
          event_kind: "each_fill",
          scope: "current_workflow",
          node_ids: [],
          unit_ids: [],
          side: "buy",
        },
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
      },
      40,
      200,
    );
    const route = makeNode("r1", defaultConfig("route"), 320, 200);
    const graph: Graph = {
      nodes: [wlTrigger, ordTrigger, route],
      edges: [
        {
          edge_id: "e1",
          kind: "data",
          source_node_id: "t_ord",
          source_port_id: "out",
          target_node_id: "r1",
          target_port_id: "in",
        },
      ],
    };

    const available = collectAvailableFieldsLocal(graph, "r1");
    expect(available.filter((f) => f.namespace === "event").map((f) => f.field)).toEqual([
      "fill_price",
      "fill_shares",
      "fill_amount",
      "cumulative_filled_shares",
      "cumulative_filled_amount",
      "average_fill_price",
    ]);

    // wlTrigger has no outgoing edge yet -> local validation reports missing outgoing edge
    expect(validate(graph)).toContainEqual(
      expect.objectContaining({ node_id: "t_wl", field: "edges" }),
    );

    const { container } = renderWithRouter(
      <TooltipProvider>
        <Canvas
          graph={{ nodes: [wlTrigger], edges: [] }}
          selection={{ node: "t_wl" }}
          kindName={(k) => (k === "trigger" ? "触发入口" : k)}
          summary={() => nodeSummary(wlTrigger.config, CATALOG)}
        />
      </TooltipProvider>,
    );

    expect(container.querySelector('[data-port-node="t_wl"][data-port-id="out"]')).toBeTruthy();
    expect(container.querySelector('[data-port-node="t_wl"][data-port-id="start"]')).toBeTruthy();
    expect(screen.getByText("事件股票")).toBeInTheDocument();
    expect(screen.getByText("启动")).toBeInTheDocument();
  });

  it("switches trigger mode in NodeForm to watchlist_event and order_event while preserving node identity", async () => {
    let latest: NodeConfig = defaultConfig("trigger");
    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(latest);
      return (
        <TooltipProvider>
          <NodeForm
            config={cfg}
            catalog={CATALOG}
            inputs={[]}
            onChange={(next) => {
              latest = next;
              setCfg(next);
            }}
          />
        </TooltipProvider>
      );
    }

    renderWithRouter(<Harness />);

    // Switch to watchlist_event
    await selectOption(screen.getByRole("combobox", { name: "调度模式" }), "股票池变化事件");
    expect(latest).toEqual(
      expect.objectContaining({
        kind: "trigger",
        schedule: { mode: "watchlist_event", watchlist_id: "wl-1", change: "joined" },
      }),
    );
    expect(nodeSummary(latest, CATALOG)).toBe("早盘观察池 加入");
    fireEvent.click(screen.getByText("成员移出"));
    expect(latest).toEqual(
      expect.objectContaining({
        schedule: { mode: "watchlist_event", watchlist_id: "wl-1", change: "removed" },
      }),
    );

    // Switch to order_event
    await selectOption(screen.getByRole("combobox", { name: "调度模式" }), "委托事件");
    expect(latest).toEqual(
      expect.objectContaining({
        kind: "trigger",
        schedule: expect.objectContaining({
          mode: "order_event",
          event_kind: "each_fill",
          scope: "current_workflow",
        }),
      }),
    );

    fireEvent.click(screen.getByText("指定交易单元"));
    fireEvent.click(screen.getByText("实盘主单元"));
    fireEvent.click(screen.getByText("仅买入"));
    expect(latest).toEqual(
      expect.objectContaining({
        schedule: expect.objectContaining({
          mode: "order_event",
          scope: "units",
          unit_ids: ["u-live"],
          side: "buy",
        }),
      }),
    );
  });

  it("displays event queue, dedup count, and loop-blocked chain path & reason in WorkflowsPage", async () => {
    const wf: Workflow = {
      workflow_id: "wf-evt",
      name: "事件联动工作流",
      revision_id: "rev-1",
      paused: false,
      live_authorized: false,
      simulated_authorized: false,
      archived: false,
      run_state: "running",
      entry_count: 1,
      running_entries: 1,
      live_authorized_entries: 0,
      simulated_authorized_entries: 0,
      has_draft: false,
    };
    const rev: Revision = {
      workflow_id: wf.workflow_id,
      revision_id: "rev-1",
      graph: {
        nodes: [
          {
            node_id: "e_wl",
            x: 40,
            y: 40,
            enabled: true,
            name: "",
            config: {
              kind: "trigger",
              name: "甲池入池监听",
              schedule: { mode: "watchlist_event", watchlist_id: "wl-1", change: "joined" },
              run_seconds: 300,
              result_seconds: 60,
              plan_seconds: 60,
            },
          },
          {
            node_id: "tk",
            x: 320,
            y: 40,
            enabled: true,
            name: "",
            config: { kind: "take", count: 5 },
          },
        ],
        edges: [
          {
            edge_id: "e1",
            kind: "data",
            source_node_id: "e_wl",
            source_port_id: "out",
            target_node_id: "tk",
            target_port_id: "in",
          },
        ],
      },
    };
    const blockedEvent: EntryEvent = {
      event_id: "wl:wl-1:joined:evt-2",
      workflow_id: wf.workflow_id,
      entry_id: "e_wl",
      event_type: "watchlist_event",
      status: "loop_blocked",
      chain_id: "wl:chain-1",
      chain_path: ["manual:watchlist:wl-1", "wf-evt:e_wl", "wf-evt:e_b", "wf-evt:e_wl"],
      event_time: "2026-11-20T09:35:10+08:00",
      created_at: "2026-11-20T09:35:10+08:00",
      expires_at: "2026-11-20T09:40:10+08:00",
      updated_at: "2026-11-20T09:35:10+08:00",
      run_id: null,
      reason: "派生链防循环阻断：禁止重复进入入口 wf-evt:e_wl",
      dedup_count: 1,
      securities: [{ market: "SH", code: "600519", name: "贵州茅台" }],
      watchlist_event: null,
      order_event: null,
    };
    const entryOverview: EntryOverview = {
      entry_id: "e_wl",
      name: "甲池入池监听",
      paused: false,
      live_authorized: false,
      simulated_authorized: false,
      schedule: { mode: "watchlist_event", watchlist_id: "wl-1", change: "joined" },
      next_scheduled_at: null,
      schedule_problem: null,
      current_run_id: null,
      latest_skip: null,
      skip_count: 0,
      queued_event_count: 1,
      loop_blocked_event_count: 1,
      latest_event: blockedEvent,
    };

    expect(formatScheduleFull(entryOverview.schedule)).toContain("股票池事件");
    expect(describeEntryState(entryOverview, { workflowArchived: false }).statusLabel).toBe("防循环阻断");

    const now = "2026-11-20T09:35:12+08:00";
    vi.spyOn(api, "workflows").mockResolvedValue({ items: [wf], total: 1, refreshed_at: now });
    vi.spyOn(api, "revision").mockResolvedValue(rev);
    vi.spyOn(api, "entries").mockResolvedValue({ items: [entryOverview], total: 1, refreshed_at: now });
    vi.spyOn(api, "workflowRuns").mockResolvedValue({ items: [], total: 0, refreshed_at: now });
    vi.spyOn(api, "entryEvents").mockResolvedValue({ items: [blockedEvent], total: 1, refreshed_at: now });
    vi.spyOn(api, "nodeTypes").mockResolvedValue([]);
    vi.spyOn(api, "strategies").mockResolvedValue([]);
    vi.spyOn(api, "units").mockResolvedValue({ items: UNITS, total: 1, refreshed_at: now });
    vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: now });
    vi.spyOn(api, "watchlists").mockResolvedValue(WATCHLISTS);
    vi.spyOn(api, "workflowDraft").mockResolvedValue({
      workflow_id: wf.workflow_id,
      draft_version: 0,
      draft: null,
    });
    HTMLElement.prototype.scrollTo = vi.fn();
    window.location.hash = `#/workflows/${wf.workflow_id}`;

    renderPage(<WorkflowsPage />);

    // Open entries inspector
    const triggerBtn = await screen.findByRole("button", { name: /防循环阻断|事件监听|触发入口/ });
    fireEvent.click(triggerBtn);

    expect(await screen.findByText("排队 1")).toBeInTheDocument();
    expect(screen.getByText("防循环阻断 1")).toBeInTheDocument();

    fireEvent.click(screen.getByText(/最近事件 · 防循环阻断/));

    expect(await screen.findByText(/派生链防循环阻断/)).toBeInTheDocument();
    expect(screen.getByText(/wf-evt:e_wl → wf-evt:e_b → wf-evt:e_wl/)).toBeInTheDocument();
    expect(screen.getByText(/去重忽略 1 次/)).toBeInTheDocument();
  });
});
