import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { Unit } from "@/api/resources";
import { collectAvailableFieldsLocal, defaultConfig, validate, type Graph } from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";

import { NodeForm, type Catalog } from "./node-form";

const UNIT_LIVE: Unit = {
  unit_id: "u-live",
  config: { name: "实盘主单元", max_holdings: 5, max_single_position_pct: null },
  archived: false,
  cash: "50000",
  reserved_cash: "0",
  occupied_holding_quota: 1,
  blockers: [],
  environment: "live",
  fee_rule: null,
  cycle_id: null,
  submission_paused: false,
};

const UNIT_SIM: Unit = {
  unit_id: "u-sim",
  config: { name: "模拟对照单元", max_holdings: 3, max_single_position_pct: null },
  archived: false,
  cash: "100000",
  reserved_cash: "0",
  occupied_holding_quota: 0,
  blockers: [],
  environment: "simulated",
  fee_rule: {
    commission_rate: "0.00025",
    minimum_commission: "5",
    transfer_fee_rate: "0.00001",
    stamp_tax_rate: "0.0005",
  },
  cycle_id: "c1",
  submission_paused: false,
};

const CATALOG: Catalog = {
  strategies: [],
  units: [UNIT_LIVE, UNIT_SIM],
  formulas: [],
};

describe("Ticket #276: open_orders, cancel forms & trading-fact namespaces", () => {
  it("configures OpenOrdersNode units, side, and workflow vs unit_managed scope", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const initial = defaultConfig("open_orders");

    const { rerender } = render(
      <NodeForm config={initial} catalog={CATALOG} inputs={[]} onChange={onChange} />,
    );

    expect(screen.getByText("在途委托单元")).toBeInTheDocument();
    expect(screen.getByText("仅本工作流")).toBeInTheDocument();
    expect(screen.getByText("单元内受管委托")).toBeInTheDocument();

    await user.click(screen.getByText("实盘主单元"));
    expect(onChange).toHaveBeenLastCalledWith({
      kind: "open_orders",
      unit_ids: ["u-live"],
      side: null,
      scope: "current_workflow",
    });

    const withUnit = { kind: "open_orders" as const, unit_ids: ["u-live"], side: null, scope: "current_workflow" as const };
    rerender(<NodeForm config={withUnit} catalog={CATALOG} inputs={[]} onChange={onChange} />);

    await user.click(screen.getByRole("radio", { name: "仅买单" }));
    expect(onChange).toHaveBeenLastCalledWith({
      kind: "open_orders",
      unit_ids: ["u-live"],
      side: "buy",
      scope: "current_workflow",
    });

    await user.click(screen.getByRole("radio", { name: "单元内受管委托" }));
    expect(onChange).toHaveBeenLastCalledWith({
      kind: "open_orders",
      unit_ids: ["u-live"],
      side: null,
      scope: "unit_managed",
    });

    expect(
      nodeSummary(
        { kind: "open_orders", unit_ids: ["u-live"], side: "buy", scope: "unit_managed" },
        { units: [UNIT_LIVE], strategies: [] },
      ),
    ).toBe("实盘主单元 · 仅买单 · 单元内受管委托");
  });

  it("configures CancelNode scope, unit mode, side, and shows permission-off preview notice", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const initial = defaultConfig("cancel");

    const { rerender } = render(
      <NodeForm config={initial} catalog={CATALOG} inputs={[]} onChange={onChange} />,
    );

    expect(screen.getByText(/目标环境交易许可关闭时，撤单节点仅记录预览结果/)).toBeInTheDocument();
    expect(screen.getByText(/订单管理页的人工主动撤单独立于工作流许可/)).toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "指定单元" }));
    expect(onChange).toHaveBeenLastCalledWith({
      kind: "cancel",
      unit_scope: "fixed",
      unit_ids: [],
      side: null,
      scope: "current_workflow",
    });

    rerender(
      <NodeForm
        config={{ kind: "cancel", unit_scope: "fixed", unit_ids: ["u-live"], side: null, scope: "current_workflow" }}
        catalog={CATALOG}
        inputs={[]}
        onChange={onChange}
      />,
    );

    await user.click(screen.getByRole("radio", { name: "单元内受管委托" }));
    expect(onChange).toHaveBeenLastCalledWith({
      kind: "cancel",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      side: null,
      scope: "unit_managed",
    });

    expect(
      nodeSummary(
        { kind: "cancel", unit_scope: "inherit", unit_ids: [], side: "sell", scope: "unit_managed" },
        { units: [UNIT_LIVE], strategies: [] },
      ),
    ).toBe("撤单 · 沿用输入归属 · 仅卖单 · 单元内受管委托");
  });

  it("exposes unit/position/trade/open_order fields by upstream capabilities and validates open_orders -> route -> cancel", () => {
    const graph: Graph = {
      nodes: [
        { node_id: "t1", name: "", x: 0, y: 0, enabled: true, config: defaultConfig("trigger") },
        {
          node_id: "oo1",
          name: "",
          x: 120,
          y: 0,
          enabled: true,
          config: { kind: "open_orders", unit_ids: ["u-live"], side: "buy", scope: "current_workflow" },
        },
        {
          node_id: "rt1",
          name: "",
          x: 240,
          y: 0,
          enabled: true,
          config: {
            kind: "route",
            match_mode: "exclusive",
            rules: [
              {
                port_id: "r1",
                name: "超时买单",
                custom_name: false,
                pass_mode: "every_match",
                condition: {
                  kind: "group",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      left: { kind: "field", namespace: "open_order", field: "wait_seconds", unit_scope: "current" },
                      comparison: { operator: "ge", threshold: { kind: "constant", value: 60, unit: "seconds" } },
                    },
                  ],
                },
              },
            ],
            show_other: false,
            show_incomputable: false,
            unit_ids: [],
          },
        },
        {
          node_id: "cnl1",
          name: "",
          x: 360,
          y: 0,
          enabled: true,
          config: { kind: "cancel", unit_scope: "inherit", unit_ids: [], side: "buy", scope: "current_workflow" },
        },
      ],
      edges: [
        { edge_id: "e1", source_node_id: "t1", source_port_id: "start", target_node_id: "oo1", target_port_id: "start", kind: "start" },
        { edge_id: "e2", source_node_id: "oo1", source_port_id: "out", target_node_id: "rt1", target_port_id: "in", kind: "data" },
        { edge_id: "e3", source_node_id: "rt1", source_port_id: "r1", target_node_id: "cnl1", target_port_id: "in", kind: "data" },
      ],
    };

    expect(validate(graph)).toEqual([]);

    const fields = collectAvailableFieldsLocal(graph, "rt1");
    const keys = new Set(fields.map((f) => `${f.namespace}:${f.field}`));
    expect(keys.has("unit:total_assets")).toBe(true);
    expect(keys.has("unit:remaining_holding_quota")).toBe(true);
    expect(keys.has("position:day_start_shares")).toBe(true);
    expect(keys.has("position:market_value")).toBe(false);
    expect(keys.has("position:position_pct")).toBe(true);
    expect(keys.has("trade:today_buy_count")).toBe(true);
    expect(keys.has("trade:last_fill_price")).toBe(true);
    expect(keys.has("open_order:inflight_buy_shares")).toBe(true);
    expect(keys.has("open_order:has_inflight_buy")).toBe(false);
    expect(keys.has("open_order:wait_seconds")).toBe(true);
    expect(keys.has("open_order:remaining_shares")).toBe(false);
  });
});
