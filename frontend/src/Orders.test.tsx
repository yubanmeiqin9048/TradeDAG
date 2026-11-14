import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import Orders from "./Orders";

test("委托页面区分累计成交和预占，撤单确认后保留稳定请求用于超时重查", async () => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
  const view = { terminal: { accepted: false, message: "Windows 查询待验收" }, pauses: [{ scope: "stock:000001", message: "未知委托暂停该股票所有股池" }], fills: [], orders: [{ order_id: "o1", operation_id: "buy-1", pool_id: "a", stock_code: "000001", trading_date: "2026-11-13", configuration_version: 2, status: "partially_filled", quantity: 900, price_yuan: "10.00", contract_no: "000123", filled_quantity: 200, filled_amount_yuan: "1980.00", filled_fee_yuan: "2.00", cancel_status: "none", message: "可靠成交已记账", reservation: { quantity: 700, principal_yuan: "7000.00", fee_yuan: "5.09" } }] };
  const requests: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/operations") {
      const request = JSON.parse(init!.body as string); requests.push(request.request_id);
      expect(request).toMatchObject({ action: "order_cancel", target_id: "o1" });
      throw new Error("连接中断");
    }
    return { ok: true, json: async () => view };
  }));
  render(<Orders />);
  expect(await screen.findByText("000123")).toBeVisible();
  expect(screen.getByText("200 股 / 1980.00 元")).toBeVisible();
  expect(screen.getByText("700 股 / 7000.00 元")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "撤销余量" }));
  expect(requests).toHaveLength(0);
  expect(screen.getByRole("dialog", { name: "确认撤销余量" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "确认撤单" }));
  expect(await screen.findByText(/保留原请求标识/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "查询原操作" }));
  await waitFor(() => expect(requests).toHaveLength(2));
  expect(requests[0]).toBe(requests[1]);
});

test("从具体未知委托填写人工证据，失败保留输入且恢复为独立动作", async () => {
  window.localStorage.clear();
  const view = { terminal: { accepted: true, message: "测试终端" }, pauses: [{ scope: "stock:000001", message: "结果未知" }], reconciliations: [], recoveries: [], fills: [], orders: [{ order_id: "unknown1", pool_id: "a", stock_code: "000001", trading_date: "2026-11-13", configuration_version: 1, status: "unknown", quantity: 900, price_yuan: "10.00", contract_no: null, filled_quantity: 0, filled_amount_yuan: "0.00", filled_fee_yuan: "0.00", cancel_status: "none", message: "可能已发送", reservation: { quantity: 900, principal_yuan: "9000.00", fee_yuan: "5.00" } }] };
  const requests: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/orders/reconcile") { requests.push(JSON.parse(init!.body as string)); return { ok: true, json: async () => ({ status: "failed", message: "核对未通过，归属证据不足" }) }; }
    return { ok: true, json: async () => view };
  }));
  render(<Orders />);
  fireEvent.click(await screen.findByRole("button", { name: "人工核对" }));
  fireEvent.change(screen.getByLabelText("核实合同号"), { target: { value: "000123" } });
  fireEvent.change(screen.getByLabelText("核对来源与说明"), { target: { value: "券商历史委托核实" } });
  fireEvent.click(screen.getByRole("button", { name: "提交具体委托核对" }));
  expect(await screen.findByText("核对未通过，归属证据不足")).toBeVisible();
  expect(screen.getByLabelText("核实合同号")).toHaveValue("000123");
  expect(requests[0]).toMatchObject({ order_id: "unknown1", pool_id: "a", contract_no: "000123", final_status: "cancelled" });
  expect(screen.getByRole("button", { name: "明确恢复此范围" })).toBeVisible();
});
