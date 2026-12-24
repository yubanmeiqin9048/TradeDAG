import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type Unit } from "@/api/resources";
import {
  canConnectPorts,
  constantOperand,
  fieldRefOperand,
  nodePorts,
  type ComputeNode,
  type Graph,
  type NodeConfig,
} from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";
import { renderWithRouter as render } from "@/test/router";
import { selectOption } from "@/test/ui";

import { Canvas } from "./canvas";
import { NodeForm, type Catalog } from "./node-form";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const SAMPLE_UNIT: Unit = {
  unit_id: "u-sim-1",
  config: {
    name: "择时单元",
    max_holdings: 5,
    max_single_position_pct: null,
    max_total_position_pct: "0.8",
    default_trading_mode: "allow_all",
    default_total_position_pct: "0.5",
  },
  archived: false,
  cash: "100000",
  reserved_cash: "0",
  occupied_holding_quota: 0,
  blockers: [],
  environment: "simulated",
  fee_rule: null,
  cycle_id: "c1",
  effective_trading_mode: "allow_all",
  effective_total_position_pct: "0.5",
  manual_override: null,
  risk_constraints: [],
  risk_metrics: null,
};

const CATALOG: Catalog = {
  strategies: [],
  units: [SAMPLE_UNIT],
  formulas: [],
};

describe("Ticket #291 纯控制流节点与单元风控字段 UI", () => {
  it("nodePorts 与 canConnectPorts 支持控制流 in:start/out:start 共存与启动边防环", () => {
    const ctrlCompute: ComputeNode = {
      kind: "compute",
      flow_mode: "control",
      fields: [{ kind: "field", name: "强弱比", unit: "percent", value: constantOperand(0.7, "percent") }],
    };
    const stocksCompute: ComputeNode = {
      kind: "compute",
      flow_mode: "stocks",
      fields: [{ kind: "field", name: "样本数", unit: "number", value: constantOperand(2, "number") }],
    };
    const ctrlRoute: Extract<NodeConfig, { kind: "route" }> = {
      kind: "route",
      flow_mode: "control",
      match_mode: "exclusive",
      show_other: true,
      show_incomputable: true,
      unit_ids: [],
      rules: [
        {
          port_id: "bull",
          name: "强势",
          custom_name: true,
          pass_mode: "every_match",
          condition: { kind: "group", combine: "all", items: [] },
        },
      ],
    };

    expect(nodePorts(ctrlCompute).map((p) => [p.port_id, p.direction, p.edge_kind, p.min_edges])).toEqual([
      ["start", "in", "start", 1],
      ["start", "out", "start", 0],
    ]);
    expect(nodePorts(stocksCompute).map((p) => [p.port_id, p.direction, p.edge_kind])).toEqual([
      ["in", "in", "data"],
      ["out", "out", "data"],
      ["start", "out", "start"],
    ]);
    expect(nodePorts(ctrlRoute).map((p) => [p.port_id, p.direction, p.edge_kind])).toEqual([
      ["start", "in", "start"],
      ["bull", "out", "start"],
      ["other", "out", "start"],
      ["incomputable", "out", "start"],
    ]);

    const graph: Graph = {
      nodes: [
        { node_id: "c", name: "全局计算", x: 0, y: 0, enabled: true, config: ctrlCompute },
        { node_id: "r", name: "择时分流", x: 200, y: 0, enabled: true, config: ctrlRoute },
      ],
      edges: [
        { edge_id: "e1", source_node_id: "c", source_port_id: "start", target_node_id: "r", target_port_id: "start", kind: "start" },
      ],
    };

    expect(canConnectPorts(graph, "r", "bull", "c", "start")).toEqual({ ok: false, reason: "图中不能有循环" });
    expect(canConnectPorts(graph, "c", "start", "r", "start")).toEqual({ ok: false, reason: "同一对端口不能重复连线" });
    expect(nodeSummary(ctrlCompute, { strategies: [], units: [SAMPLE_UNIT] })).toContain("控制流");
    expect(nodeSummary(ctrlRoute, { strategies: [], units: [SAMPLE_UNIT] })).toContain("控制流");
  });

  it("ComputeForm 支持切换控制流模式、选择固定单元风控字段并试算", async () => {
    const spy = vi.spyOn(api, "trialFormulaBatch").mockResolvedValue({
      evaluated_at: "2026-11-20T10:00:00+08:00",
      total: 1,
      succeeded: 1,
      not_computable: 0,
      stamps: [],
      items: [
        {
          subject: { market: "SH", code: "__GLOBAL__", name: "全局控制流" },
          security_name: "全局控制流",
          status: "ok",
          inputs: {},
          outputs: { incrementable_budget: 50000 },
          matched: null,
          problem: null,
        },
      ],
    });

    const initial: ComputeNode = {
      kind: "compute",
      flow_mode: "stocks",
      fields: [
        {
          kind: "field",
          name: "预算",
          unit: "yuan",
          value: fieldRefOperand("unit", "incrementable_budget", { unit_scope: "current" }),
        },
      ],
    };
    let latest: ComputeNode = initial;
    const availableFields = [
      {
        namespace: "unit" as const,
        field: "incrementable_budget",
        label: "可增持预算",
        display_label: "可增持预算",
        category: "unit" as const,
        unit: "yuan" as const,
        expression_token: "可增持预算",
        source_node_id: null,
        source_label: null,
        disambiguate_source: false,
        supports_security_override: false,
        description: "可增持金额",
      },
    ];

    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(initial);
      latest = cfg as ComputeNode;
      return (
        <NodeForm
          config={cfg}
          catalog={CATALOG}
          inputs={[]}
          editorContext={{
            nodeId: "c1",
            availableFields,
            units: [SAMPLE_UNIT],
          }}
          onChange={setCfg}
        />
      );
    }

    render(<Harness />);
    fireEvent.click(screen.getByRole("radio", { name: "控制流" }));
    expect(latest.flow_mode).toBe("control");

    await selectOption(screen.getByRole("combobox", { name: "预算 目标交易单元" }), "择时单元");
    expect(
      latest.fields[0]?.kind === "field" &&
        latest.fields[0].value.kind === "field" &&
        latest.fields[0].value.unit_scope === "fixed" &&
        latest.fields[0].value.unit_id === "u-sim-1",
    ).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /节点试算/ }));
    fireEvent.click(screen.getByRole("radio", { name: "当前控制流" }));
    fireEvent.click(screen.getByRole("button", { name: "执行试算" }));

    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/incrementable_budget: 50000 元/)).toBeInTheDocument();
  });

  it("Canvas 在运行追溯态展示控制流徽标、已激活出口与未触发分支", () => {
    const graph: Graph = {
      nodes: [
        {
          node_id: "r1",
          name: "择时分流",
          x: 120,
          y: 80,
          enabled: true,
          config: {
            kind: "route",
            flow_mode: "control",
            match_mode: "exclusive",
            show_other: true,
            show_incomputable: false,
            unit_ids: [],
            rules: [
              {
                port_id: "bull",
                name: "强势",
                custom_name: true,
                pass_mode: "every_match",
                condition: { kind: "group", combine: "all", items: [] },
              },
            ],
          },
        },
        {
          node_id: "s1",
          name: "防守池",
          x: 400,
          y: 80,
          enabled: true,
          config: { kind: "securities", securities: [{ market: "SH", code: "600001" }] },
        },
      ],
      edges: [
        { edge_id: "e1", source_node_id: "r1", source_port_id: "other", target_node_id: "s1", target_port_id: "start", kind: "start" },
      ],
    };

    render(
      <Canvas
        graph={graph}
        kindName={(k) => (k === "route" ? "条件分流" : k === "securities" ? "指定股票" : k)}
        summary={() => ""}
        selection={undefined}
        overlay={
          new Map([
            [
              "r1",
              {
                label: "成功",
                tone: "ok",
                ports: {
                  bull: { portId: "bull", total: 1, skippedTotal: 0, status: "succeeded", connected: false },
                  other: { portId: "other", total: 0, skippedTotal: 0, status: "skipped", connected: true },
                },
              },
            ],
            ["s1", { label: "未触发", tone: "mute", quiet: true }],
          ])
        }
      />,
    );

    expect(screen.getByText("控制流")).toBeInTheDocument();
    expect(screen.getByText("已激活")).toBeInTheDocument();
    expect(screen.getAllByText("未触发").length).toBeGreaterThanOrEqual(2);
  });
});
