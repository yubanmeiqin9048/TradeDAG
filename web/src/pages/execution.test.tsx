import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, type Order, type Plan } from "@/api/workbench";
import { ExecutionPage, executionOrderId } from "./execution";

const PLAN: Plan = {
  plan_id: "plan",
  batch_id: "batch",
  intent_ids: ["intent"],
  main_node_id: "buy",
  position: { unit_id: "u1", security: { market: "SH", code: "600000" } },
  side: "buy",
  limit_price: "10",
  shares: 100,
  estimated_fee: "5",
  fee_rule: { commission_rate: "0", minimum_commission: "5", buy_tax_rate: "0", sell_tax_rate: "0" },
  rule: {
    priority: 0,
    pricing: { mode: "fixed", price: "10", rank: null, offset_pct: "0" },
    confirmation: "manual",
    opening_auction: false,
    closing_auction: false,
    pre_submit: false,
  },
  input_ids: [],
  deadline: "2099-11-30T02:00:00+00:00",
  status: "submitted",
  reason: null,
};

function order(id: string): Order {
  return {
    order_id: id,
    plan_id: PLAN.plan_id,
    external_order_id: null,
    send_state: "possibly_sent",
    acceptance: "unknown",
    termination: "unknown",
    cancel_state: "none",
    filled_shares: 0,
    filled_amount: "0",
    calculated_fee: "0",
    reconciliation: "needs_evidence",
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
});

it("只解析完整执行深链并拒绝非法编码", () => {
  expect(executionOrderId("#/execution/order-1")).toBe("order-1");
  expect(executionOrderId("#/execution")).toBeUndefined();
  expect(executionOrderId("#/pending/order-1")).toBeUndefined();
  expect(executionOrderId("#/execution/%E0%A4%A")).toBeUndefined();
});

it("执行页按深链选择指定原单而不是列表首项", async () => {
  window.location.hash = "#/execution/bbbb-order";
  vi.spyOn(api, "orders").mockResolvedValue({
    items: [order("aaaa-order"), order("bbbb-order")],
    total: 2,
    refreshed_at: PLAN.deadline,
  });
  vi.spyOn(api, "plan").mockResolvedValue(PLAN);
  vi.spyOn(api, "fills").mockResolvedValue({ items: [], total: 0, refreshed_at: PLAN.deadline });
  vi.spyOn(api, "evidence").mockResolvedValue({ items: [], total: 0, refreshed_at: PLAN.deadline });

  render(<ExecutionPage />);

  expect(await screen.findByTitle("bbbb-order")).toHaveTextContent("O-BBBB");
  const selected = (await screen.findAllByRole("button")).find(
    (element) => element.getAttribute("aria-current") === "true",
  );
  expect(selected).toBeDefined();
  expect(selected?.textContent).toContain("O-BBBB");
});
