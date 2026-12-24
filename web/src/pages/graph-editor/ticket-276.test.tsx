import { screen } from "@testing-library/react";
import { renderWithQuery as render } from "@/test/router";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { Unit } from "@/api/resources";
import { getFieldCatalog } from "@/lib/field-catalog";
import { defaultConfig } from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";

import { NodeForm, type Catalog } from "./node-form";

const UNIT_LIVE: Unit = {
  unit_id: "u-live",
  config: { name: "实盘主单元", max_holdings: 5, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
  archived: false,
  cash: "50000",
  reserved_cash: "0",
  occupied_holding_quota: 1,
  blockers: [],
  environment: "live",
  fee_rule: null,
  cycle_id: null,
  effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
};

const UNIT_SIM: Unit = {
  unit_id: "u-sim",
  config: { name: "模拟对照单元", max_holdings: 3, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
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
  effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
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

  it("exposes unit/position/trade/open_order static fields from backend field-catalog", () => {
    const { fields } = getFieldCatalog();
    const keys = new Set(
      [
        ...fields.unit,
        ...fields.position,
        ...fields.trade,
        ...fields.open_order_summary,
        ...fields.open_order_detail,
      ].map((f) => `${f.namespace}:${f.field}`),
    );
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
