import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import Holdings from "./Holdings";

test("持仓区分股池归属与原有份额，卖出检查确认且超时查询原请求", async () => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
  const requests: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/operations") { const request = JSON.parse(init!.body as string); requests.push(request.request_id); expect(request).toMatchObject({ action: "sell_check", target_id: "a" }); throw new Error("超时"); }
    if (url === "/api/pools") return { ok: true, json: async () => ({ pools: [{ pool_id: "a", configuration: { name: "甲池" } }] }) };
    if (url === "/api/orders") return { ok: true, json: async () => ({ orders: [], pauses: [], terminal: { accepted: false, message: "待验收" } }) };
    return { ok: true, json: async () => ({ positions: [{ pool_id: "a", stock_code: "000001", quantity: 900, principal_yuan: "8910.00", average_buy_price_yuan: "9.90", sellable_quantity: 0, reserved_quantity: 0, lots: [{ filled_on: "2026-11-13", quantity: 900, holding_days: 0 }] }], account_positions: [{ stock_code: "000001", quantity: 1400, sellable_quantity: 500, external_quantity: 500, fetched_at: "2026-11-13T02:00:00Z" }], checks: [{ operation_id: "c1", pool_id: "a", items: [{ stock_code: "000001", triggers: ["timed"], reason: "T+1 等待可卖", order_id: null }] }] }) };
  }));
  render(<Holdings />);
  expect(await screen.findByText("T+1 等待可卖")).toBeVisible();
  expect(screen.getByRole("heading", { name: "账户总持仓" })).toBeVisible();
  expect(screen.getByText("900 股")).toBeVisible();
  expect(screen.getByText("1400 股")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "检查卖出条件" }));
  expect(requests).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: "确认卖出检查" }));
  expect(await screen.findByText(/保留原请求/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "查询原操作" }));
  await waitFor(() => expect(requests).toHaveLength(2));
  expect(requests[0]).toBe(requests[1]);
});
