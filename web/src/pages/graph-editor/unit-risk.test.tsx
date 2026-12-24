import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { DryRunResponse, Unit } from "@/api/resources";
import { constantOperand, nodePorts, type Graph, type NodeConfig } from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";
import { renderWithRouter as render } from "@/test/router";
import { UnitDetail } from "@/pages/units/unit-detail";

import { DryRunResultDrawer } from "./dry-run-panel";
import { NodeForm, type Catalog } from "./node-form";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SAMPLE_UNIT: Unit = {
  unit_id: "u-sim-1",
  config: {
    name: "择时风控单元",
    max_holdings: 5,
    max_single_position_pct: null,
    max_total_position_pct: "0.9",
    default_trading_mode: "allow_all",
    default_total_position_pct: null,
  },
  archived: false,
  cash: "100000",
  reserved_cash: "0",
  occupied_holding_quota: 0,
  blockers: [],
  environment: "simulated",
  fee_rule: null,
  cycle_id: "c1",
  effective_trading_mode: "reduce_only",
  effective_total_position_pct: "0.5",
  manual_override: null,
  risk_constraints: [
    {
      unit_id: "u-sim-1",
      workflow_id: "wf-timing",
      entry_id: "entry-1",
      trading_mode: "reduce_only",
      total_position_pct: "0.5",
      validity: "trading_day",
      trading_date: "2026-12-24",
      run_id: "run-abc",
      updated_at: "2026-12-24T10:00:00+08:00",
      label: "广度冰点控仓",
    },
  ],
  risk_metrics: {
    market_value: "0",
    total_assets: "100000",
    current_position_pct: "0",
    position_with_open_orders_pct: "0",
    incrementable_budget: "50000",
    overweight_pct: "0",
    valuation_reason: null,
  },
};

const CATALOG: Catalog = {
  strategies: [],
  units: [SAMPLE_UNIT],
  formulas: [],
};

describe("Ticket #292 单元控仓节点、试运行预览与约束追溯 UI", () => {
  it("nodePorts 与 nodeSummary 正确表达 unit_risk 端口与配置摘要", () => {
    const cfg: Extract<NodeConfig, { kind: "unit_risk" }> = {
      kind: "unit_risk",
      unit_ids: ["u-sim-1"],
      trading_mode: "reduce_only",
      total_position_pct: constantOperand(0.4, "percent"),
      validity: "permanent",
      label: "回撤防守",
    };
    const ports = nodePorts(cfg);
    expect(ports.map((p) => [p.port_id, p.direction, p.edge_kind, p.min_edges])).toEqual([
      ["start", "in", "start", 1],
    ]);
    const summary = nodeSummary(cfg, { strategies: [], units: [SAMPLE_UNIT] });
    expect(summary).toContain("择时风控单元");
    expect(summary).toContain("只减不增");
    expect(summary).toContain("40%");
    expect(summary).toContain("持续有效");
    expect(summary).toContain("回撤防守");
  });

  it("UnitRiskForm 支持勾选目标单元、切换模式、启用可选上限、切换有效期与编辑备注", () => {
    const initial: Extract<NodeConfig, { kind: "unit_risk" }> = {
      kind: "unit_risk",
      unit_ids: [],
      trading_mode: "allow_all",
      total_position_pct: null,
      validity: "trading_day",
      label: "",
    };
    let latest: Extract<NodeConfig, { kind: "unit_risk" }> = initial;

    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(initial);
      latest = cfg as Extract<NodeConfig, { kind: "unit_risk" }>;
      return <NodeForm config={cfg} catalog={CATALOG} inputs={[]} onChange={setCfg} />;
    }

    render(<Harness />);
    fireEvent.click(screen.getByText("择时风控单元"));
    fireEvent.click(screen.getByRole("radio", { name: "只减不增" }));
    fireEvent.click(screen.getByRole("switch", { name: "启用总仓位上限" }));
    fireEvent.click(screen.getByRole("radio", { name: "持续有效" }));
    fireEvent.change(screen.getByLabelText("控仓备注标签"), { target: { value: "趋势破位" } });

    expect(latest.unit_ids).toEqual(["u-sim-1"]);
    expect(latest.trading_mode).toBe("reduce_only");
    expect(latest.total_position_pct).toEqual(constantOperand(0.5, "percent"));
    expect(latest.validity).toBe("permanent");
    expect(latest.label).toBe("趋势破位");
  });

  it("UnitRiskForm 在 total_position_pct 选用 unit 字段时传递 controlFlow 与 units 以允许选择固定 unit_id", () => {
    const initial: Extract<NodeConfig, { kind: "unit_risk" }> = {
      kind: "unit_risk",
      unit_ids: ["u-sim-1"],
      trading_mode: "allow_all",
      total_position_pct: {
        kind: "field",
        namespace: "unit",
        field: "effective_total_position_pct",
        unit_scope: "current",
        unit_id: null,
      },
      validity: "trading_day",
      label: "",
    };

    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(initial);
      return (
        <NodeForm
          config={cfg}
          catalog={CATALOG}
          inputs={[]}
          editorContext={{ units: [SAMPLE_UNIT] }}
          onChange={setCfg}
        />
      );
    }

    render(<Harness />);
    expect(screen.getByRole("combobox", { name: "总仓位上限 目标交易单元" })).toBeInTheDocument();
    expect(screen.queryByRole("radiogroup", { name: "总仓位上限 单元作用域" })).not.toBeInTheDocument();
  });

  it("DryRunResultDrawer 展示预览控仓页签及拟写入与预计合成状态", () => {
    const graph: Graph = {
      nodes: [
        {
          node_id: "e1",
          name: "",
          x: 0,
          y: 0,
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
          node_id: "ur1",
          name: "控仓节点",
          x: 180,
          y: 0,
          enabled: true,
          config: {
            kind: "unit_risk",
            unit_ids: ["u-sim-1"],
            trading_mode: "paused",
            total_position_pct: constantOperand(0.3, "percent"),
            validity: "trading_day",
            label: "冰点",
          },
        },
      ],
      edges: [
        { edge_id: "edge1", source_node_id: "e1", source_port_id: "start", target_node_id: "ur1", target_port_id: "start", kind: "start" },
      ],
    };
    const response: DryRunResponse = {
      workflow_id: "wf-1",
      source_kind: "draft",
      session_id: "s-1",
      mode: "single",
      fetched_at: "2026-12-24T10:00:00+08:00",
      reports: [
        {
          workflow_id: "wf-1",
          source_kind: "draft",
          session_id: "s-1",
          entry_id: "e1",
          entry_name: "手动入口",
          target_node_id: null,
          covered_node_ids: ["ur1"],
          status: "succeeded",
          fetched_at: "2026-12-24T10:00:00+08:00",
          event_time: null,
          event_sample_manual: false,
          event_sample_id: null,
          event_sample_label: null,
          problem: null,
          node_results: [
            {
              result_id: "dr1",
              run_id: "dry-1",
              node_id: "ur1",
              status: "succeeded",
              total: 1,
              skipped_total: 0,
              input_total: 0,
              deadline: "2026-12-24T10:05:00+08:00",
              inputs: [],
              snapshot_ids: [],
              problem: null,
              submission_problem: null,
              ports: [],
              set_stats: [],
              unit_risk_actions: [],
            },
          ],
          port_members: {},
          watchlist_diffs: [],
          preview_plans: [],
          preview_skips: [],
          preview_cancels: [],
          preview_unit_risks: [
            {
              node_id: "ur1",
              unit_id: "u-sim-1",
              environment: "simulated",
              outcome: "preview",
              trading_mode: "paused",
              total_position_pct: "0.3",
              validity: "trading_day",
              previous_effective_mode: "allow_all",
              previous_effective_cap: "0.9",
              effective_trading_mode: "paused",
              effective_total_position_pct: "0.3",
              authorized: true,
              reason: "试运行仅预览，未写入真实单元",
              label: "冰点",
            },
          ],
          ephemeral_state_updated: true,
        },
      ],
    };

    render(
      <DryRunResultDrawer
        graph={graph}
        response={response}
        activeReportIndex={0}
        onSelectReportIndex={() => {}}
        focusedNodeId={null}
        onFocusNodeId={() => {}}
        onClose={() => {}}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "预览控仓 (1)" }));
    expect(screen.getByText(/拟写入：暂停委托 \/ 上限 30% \/ 仅当日/)).toBeInTheDocument();
    expect(screen.getByText(/预计生效：暂停委托 \/ 30%/)).toBeInTheDocument();
    expect(screen.getByText("试运行仅预览，未写入真实单元")).toBeInTheDocument();
  });

  it("UnitDetail 展示生效风控约束的轮次追溯链接并支持单条移除", async () => {
    const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/units/u-sim-1/risk/constraints/wf-timing/entry-1") && init?.method === "DELETE") {
        return Response.json({ ...SAMPLE_UNIT, risk_constraints: [] });
      }
      return Response.json({ items: [], total: 0, refreshed_at: "2026-12-24T10:00:00+08:00" });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onChanged = vi.fn();

    render(
      <UnitDetail
        unit={SAMPLE_UNIT}
        unassigned={{ data: undefined, error: null, isPending: false, refetch: vi.fn() } as never}
        onChanged={onChanged}
        onOpenAllocate={() => {}}
      />,
    );

    const traceLink = await screen.findByRole("link", { name: "追溯轮次" });
    expect(traceLink).toHaveAttribute("href", "/#/workflows/wf-timing/runs/run-abc");

    fireEvent.click(screen.getByRole("button", { name: "移除" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  });
});
