import { useState } from "react";
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  api,
  type DryRunEventSample,
  type EntryEvent,
  type EntryOverview,
  type Revision,
  type Unit,
  type Workflow,
} from "@/api/resources";
import { TooltipProvider } from "@/components/ui/tooltip";
import { describeEntryState, formatScheduleCompact, formatScheduleFull } from "@/lib/entry-summary";
import { defaultConfig, isEventSchedule, nodePorts, type DraftNode, type NodeConfig } from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";
import { renderPage, renderWithRouter } from "@/test/router";
import { selectOption } from "@/test/ui";

import { Canvas } from "./canvas";
import { buildEventSampleInput, DryRunToolbar, isEventTrigger, type ManualSampleDraft } from "./dry-run-panel";
import { NodeForm, type Catalog } from "./node-form";
import { WorkflowsPage } from "../workflows";

const UNITS: Unit[] = [
  {
    unit_id: "u-live",
    config: {
      name: "实盘主单元",
      max_holdings: 5,
      max_single_position_pct: null,
      max_total_position_pct: "1",
      default_trading_mode: "allow_all",
      default_total_position_pct: null,
    },
    environment: "live",
    archived: false,
    cash: "100000",
    reserved_cash: "0",
    occupied_holding_quota: 0,
    cycle_id: null,
    fee_rule: null,
    blockers: [],
    effective_trading_mode: "allow_all",
    effective_total_position_pct: "1",
    risk_constraints: [],
  },
];

const CATALOG: Catalog = {
  strategies: [],
  units: UNITS,
  formulas: [],
  watchlists: [],
};

function makeNode(node_id: string, config: NodeConfig, x = 0, y = 0): DraftNode {
  return { node_id, x, y, enabled: true, config, name: "" };
}

describe("UnitRiskEventSchedule (#293)", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("exposes both out (data) and start ports and renders summaries for unit_risk_event", () => {
    const triggerNode = makeNode("t_ur", {
      kind: "trigger",
      name: "风控收紧响应",
      schedule: {
        mode: "unit_risk_event",
        unit_ids: ["u-live"],
        change_kind: "cap_lowered",
        only_when_overweight: true,
      },
      run_seconds: 300,
      result_seconds: 60,
      plan_seconds: 60,
    });
    expect(triggerNode.config.kind === "trigger" && isEventSchedule(triggerNode.config.schedule)).toBe(true);
    expect(isEventTrigger(triggerNode)).toBe(true);
    expect(nodePorts(triggerNode.config).map((p) => `${p.port_id}:${p.edge_kind}`)).toEqual([
      "out:data",
      "start:start",
    ]);
    if (triggerNode.config.kind === "trigger") {
      expect(formatScheduleCompact(triggerNode.config.schedule)).toBe("单元风控上限下调·超仓");
      expect(formatScheduleFull(triggerNode.config.schedule)).toContain("仅当前超仓时触发");
    }
    expect(nodeSummary(triggerNode.config, CATALOG)).toContain("实盘主单元");
    expect(nodeSummary(triggerNode.config, CATALOG)).toContain("上限下调");

    const { container } = renderWithRouter(
      <TooltipProvider>
        <Canvas
          graph={{ nodes: [triggerNode], edges: [] }}
          selection={{ node: "t_ur" }}
          kindName={(k) => (k === "trigger" ? "触发入口" : k)}
          summary={() => nodeSummary(triggerNode.config, CATALOG)}
        />
      </TooltipProvider>,
    );
    expect(container.querySelector('[data-port-node="t_ur"][data-port-id="out"]')).toBeTruthy();
    expect(container.querySelector('[data-port-node="t_ur"][data-port-id="start"]')).toBeTruthy();
  });

  it("configures unit_risk_event unit picker, change_kind, and only_when_overweight in NodeForm", async () => {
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
    await selectOption(screen.getByRole("combobox", { name: "调度模式" }), "单元风控变化事件");
    fireEvent.click(screen.getByRole("button", { name: "实盘主单元" }));
    fireEvent.click(screen.getByText("上限下调"));
    fireEvent.click(screen.getByRole("checkbox", { name: "仅在当前已超仓时触发" }));

    expect(latest).toEqual(
      expect.objectContaining({
        kind: "trigger",
        schedule: {
          mode: "unit_risk_event",
          unit_ids: ["u-live"],
          change_kind: "cap_lowered",
          only_when_overweight: true,
        },
      }),
    );
  });

  it("supports real and manual unit_risk_event samples in DryRunToolbar and buildEventSampleInput", async () => {
    const triggerNode = makeNode("t_ur", {
      kind: "trigger",
      name: "风控事件入口",
      schedule: {
        mode: "unit_risk_event",
        unit_ids: ["u-live"],
        change_kind: "any_tightening",
        only_when_overweight: true,
      },
      run_seconds: 300,
      result_seconds: 60,
      plan_seconds: 60,
    });
    const realSample: DryRunEventSample = {
      sample_id: "unit_risk:u-live:real-1",
      event_type: "unit_risk_event",
      event_time: "2026-12-24T10:00:00+08:00",
      manual: false,
      label: "u-live · 允许买卖→只减不增 · 上限 100%→50%",
      watchlist_event: null,
      order_event: null,
      unit_risk_event: {
        unit_id: "u-live",
        change_kind: "any_tightening",
        previous_trading_mode: "allow_all",
        new_trading_mode: "reduce_only",
        previous_total_position_pct: "1",
        new_total_position_pct: "0.5",
        current_total_position_pct: "0.7",
        overweight_pct: "0.2",
        overweight_amount: "20000",
        event_time: "2026-12-24T10:00:00+08:00",
        source_workflow_id: "wf-timing",
        source_entry_id: "e-tm",
        source_run_id: "run-tm",
      },
    };
    const manualDraft: ManualSampleDraft = {
      market: "SH",
      code: "600519",
      eventTime: "2026-12-24T10:05:00+08:00",
      side: "buy",
      fillPrice: "10.00",
      fillShares: "100",
      unitId: "u-live",
      prevTradingMode: "allow_all",
      newTradingMode: "paused",
      prevCapPct: "1",
      newCapPct: "0.3",
      currentPosPct: "0.6",
      overweightAmount: "30000",
    };

    const realPayload = buildEventSampleInput(
      triggerNode,
      realSample.sample_id,
      [realSample],
      manualDraft,
      [],
      UNITS,
    );
    expect(realPayload?.manual).toBe(false);
    expect(realPayload?.unit_risk_event?.new_total_position_pct).toBe("0.5");

    const manualPayload = buildEventSampleInput(triggerNode, "manual", [realSample], manualDraft, [], UNITS);
    expect(manualPayload?.manual).toBe(true);
    expect(manualPayload?.unit_risk_event?.new_trading_mode).toBe("paused");
    expect(manualPayload?.unit_risk_event?.overweight_pct).toBe("0.3");
    expect(manualPayload?.unit_risk_event?.overweight_amount).toBe("30000");

    const listSpy = vi.spyOn(api, "listEventSamples").mockResolvedValue({
      workflow_id: "wf-1",
      entry_id: "t_ur",
      event_type: "unit_risk_event",
      samples: [],
    });
    renderWithRouter(
      <TooltipProvider>
        <DryRunToolbar
          workflowId="wf-1"
          graph={{ nodes: [triggerNode], edges: [] }}
          hasUnsavedChanges={true}
          selectedEntryId="t_ur"
          onSelectEntryId={vi.fn()}
          selectedSampleId="manual"
          onSelectSampleId={vi.fn()}
          realSamples={[]}
          onSamplesLoaded={vi.fn()}
          manualDraft={manualDraft}
          onChangeManualDraft={vi.fn()}
          units={UNITS}
          pending={false}
          resetting={false}
          onRun={vi.fn()}
          onReset={vi.fn()}
        />
      </TooltipProvider>,
    );
    expect(listSpy).toHaveBeenCalledWith(
      "wf-1",
      "t_ur",
      expect.objectContaining({ event_type: "unit_risk_event", unit_ids: ["u-live"] }),
      expect.anything(),
    );
    expect(screen.getByLabelText("样本原交易模式")).toBeInTheDocument();
    expect(screen.getByLabelText("样本原上限")).toBeInTheDocument();
    expect(screen.getByLabelText("样本新上限")).toBeInTheDocument();
    expect(screen.getByLabelText("样本当前总仓位")).toBeInTheDocument();
    expect(screen.getByLabelText("样本超仓比例")).toBeInTheDocument();
    expect(screen.getByLabelText("样本超仓金额")).toBeInTheDocument();
  });

  it("displays unit_risk_event facts and causal chain_path in WorkflowsPage", async () => {
    const wf: Workflow = {
      workflow_id: "wf-ur",
      name: "风控响应流",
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
            node_id: "e_ur",
            x: 40,
            y: 40,
            enabled: true,
            name: "",
            config: {
              kind: "trigger",
              name: "单元收紧监听",
              schedule: {
                mode: "unit_risk_event",
                unit_ids: ["u-live"],
                change_kind: "any_tightening",
                only_when_overweight: true,
              },
              run_seconds: 300,
              result_seconds: 60,
              plan_seconds: 60,
            },
          },
          { node_id: "tk", x: 300, y: 40, enabled: true, name: "", config: { kind: "take", count: 5 } },
        ],
        edges: [
          {
            edge_id: "e1",
            kind: "data",
            source_node_id: "e_ur",
            source_port_id: "out",
            target_node_id: "tk",
            target_port_id: "in",
          },
        ],
      },
    };
    const evt: EntryEvent = {
      event_id: "unit_risk:u-live:1",
      workflow_id: wf.workflow_id,
      entry_id: "e_ur",
      event_type: "unit_risk_event",
      status: "dispatched",
      chain_id: "chain-1",
      chain_path: ["wf-timing:t_tm", "wf-ur:e_ur"],
      event_time: "2026-12-24T10:00:00+08:00",
      created_at: "2026-12-24T10:00:00+08:00",
      expires_at: "2026-12-24T10:05:00+08:00",
      updated_at: "2026-12-24T10:00:00+08:00",
      run_id: "run-1",
      reason: null,
      dedup_count: 0,
      securities: [{ market: "SZ", code: "000001", name: "平安银行" }],
      watchlist_event: null,
      order_event: null,
      unit_risk_event: {
        unit_id: "u-live",
        change_kind: "any_tightening",
        previous_trading_mode: "allow_all",
        new_trading_mode: "reduce_only",
        previous_total_position_pct: "1",
        new_total_position_pct: "0.3",
        current_total_position_pct: "0.6",
        overweight_pct: "0.3",
        overweight_amount: "30000",
        event_time: "2026-12-24T10:00:00+08:00",
        source_workflow_id: "wf-timing",
        source_entry_id: "t_tm",
        source_run_id: "run-tm",
      },
    };
    const entryOverview: EntryOverview = {
      entry_id: "e_ur",
      name: "单元收紧监听",
      paused: false,
      live_authorized: false,
      simulated_authorized: false,
      schedule: rev.graph.nodes[0]!.config.kind === "trigger" ? rev.graph.nodes[0]!.config.schedule : { mode: "manual" },
      next_scheduled_at: null,
      schedule_problem: null,
      current_run_id: null,
      latest_skip: null,
      skip_count: 0,
      queued_event_count: 0,
      loop_blocked_event_count: 0,
      latest_event: evt,
    };

    expect(describeEntryState(entryOverview, { workflowArchived: false }).statusLabel).toBe("事件监听");
    const now = "2026-12-24T10:00:05+08:00";
    vi.spyOn(api, "workflows").mockResolvedValue({ items: [wf], total: 1, refreshed_at: now });
    vi.spyOn(api, "revision").mockResolvedValue(rev);
    vi.spyOn(api, "entries").mockResolvedValue({ items: [entryOverview], total: 1, refreshed_at: now });
    vi.spyOn(api, "workflowRuns").mockResolvedValue({ items: [], total: 0, refreshed_at: now });
    vi.spyOn(api, "entryEvents").mockResolvedValue({ items: [evt], total: 1, refreshed_at: now });
    vi.spyOn(api, "nodeTypes").mockResolvedValue([]);
    vi.spyOn(api, "strategies").mockResolvedValue([]);
    vi.spyOn(api, "units").mockResolvedValue({ items: UNITS, total: 1, refreshed_at: now });
    vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: now });
    vi.spyOn(api, "watchlists").mockResolvedValue([]);
    vi.spyOn(api, "workflowDraft").mockResolvedValue({
      workflow_id: wf.workflow_id,
      draft_version: 0,
      draft: null,
    });
    HTMLElement.prototype.scrollTo = vi.fn();
    window.location.hash = `#/workflows/${wf.workflow_id}`;

    renderPage(<WorkflowsPage />);
    fireEvent.click(await screen.findByRole("button", { name: /事件监听|触发入口/ }));
    fireEvent.click(await screen.findByText(/最近事件/));
    expect(await screen.findByText(/允许买卖→只减不增/)).toBeInTheDocument();
    expect(await screen.findByText(/wf-timing:t_tm → wf-ur:e_ur/)).toBeInTheDocument();
  });
});
