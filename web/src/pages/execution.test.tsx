import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { App } from "@/App";
import { api, type Order } from "@/api/workbench";

afterEach(() => vi.restoreAllMocks());

it("阻挡链接能打开已核对且已离开队列的原单", async () => {
  window.location.hash = "#/execution/orders/original-order";
  const order: Order = {
    order_id: "original-order", plan_id: "fixed-plan", send_state: "terminal_received", acceptance: "accepted",
    termination: "filled", cancel_state: "none", reconciliation: "reconciled", external_order_id: "00572",
    filled_shares: 100, filled_amount: "1000", calculated_fee: "5",
  };
  const empty = { items: [], total: 0, refreshed_at: "2026-11-20T02:00:00Z" };
  vi.spyOn(api, "orders").mockResolvedValue(empty);
  vi.spyOn(api, "order").mockResolvedValue(order);
  vi.spyOn(api, "evidence").mockResolvedValue(empty);
  vi.spyOn(api, "fills").mockResolvedValue(empty);
  render(<App />);
  expect(await screen.findByText(/券商编号 00572/)).toBeInTheDocument();
});
