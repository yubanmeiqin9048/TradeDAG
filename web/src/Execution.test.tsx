import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { PlanDetail, OrderDetail } from "./Execution";
import type { Order, Plan } from "./contract.generated";
import { page, transport } from "./test-transport";
const order: Order = {
  order_id: "o",
  plan_id: "p",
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
const plan: Plan = {
  plan_id: "p",
  batch_id: "b",
  intent_ids: ["i"],
  main_node_id: "buy",
  position: { unit_id: "u", security: { market: "SZ", code: "000001" } },
  side: "buy",
  limit_price: "9.00",
  shares: 100,
  estimated_fee: "5",
  fee_rule: { commission_rate: "0.001", minimum_commission: "5", buy_tax_rate: "0", sell_tax_rate: "0.001" },
  rule: { priority: 1, pricing: { mode: "fixed", price: "9.00" }, confirmation: "manual" },
  input_ids: ["quote"],
  deadline: "2099-01-01T10:00:00+08:00",
  status: "pending",
  reason: null,
};
it("固定计划显示金额和依据，逐张确认；不附草稿价格数量", async () => {
  const calls = transport(() => order);
  vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(<PlanDetail plan={plan} changed={() => {}} />);
  expect(screen.getByText("quote")).toBeVisible();
  fireEvent.click(screen.getByText("确认此张计划"));
  expect(calls).toHaveLength(0);
  fireEvent.click(screen.getByText("确认此张计划"));
  await waitFor(() => expect(calls).toHaveLength(1));
  expect(calls[0]).toMatchObject({ path: "/plans/p/confirm", body: undefined, method: "POST" });
});
it("原单核对提交可追查证据；拒绝时保留待补证状态和预占", async () => {
  const calls = transport((m) =>
    m === "GET"
      ? page([])
      : Response.json({ code: "insufficient_evidence", message: "券商记录不足" }, { status: 422 }),
  );
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<OrderDetail initial={order} changed={() => {}} />);
  fireEvent.change(screen.getByLabelText("可核验来源"), { target: { value: "receipt-42" } });
  fireEvent.change(screen.getByLabelText("交易日"), { target: { value: "2026-11-20" } });
  fireEvent.change(screen.getByLabelText("观测时间（含时区）"), {
    target: { value: "2026-11-20T10:00:00+08:00" },
  });
  fireEvent.click(screen.getByText("提交原单证据"));
  expect(await screen.findByText("券商记录不足")).toBeVisible();
  expect(screen.getByText("待补证")).toBeVisible();
  expect(calls.find((r) => r.method === "POST")).toMatchObject({
    path: "/orders/o/evidence",
    body: {
      order_id: "o",
      fact: "unknown",
      source_reference: "receipt-42",
      cumulative_shares: null,
      cancelled_shares: null,
      fills: [],
    },
  });
});

it("人工逐笔使用券商成交编号原文，不使用本地成交身份", async () => {
  const calls = transport(m => m === "GET" ? page([]) : order);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<OrderDetail initial={{...order, external_order_id:"0007"}} changed={() => {}} />);
  fireEvent.change(screen.getByLabelText("可核验来源"), {target:{value:"柜台凭证"}});
  fireEvent.change(screen.getByLabelText("交易日"), {target:{value:"2026-11-20"}});
  fireEvent.change(screen.getByLabelText("观测时间（含时区）"), {target:{value:"2026-11-20T10:00:00+08:00"}});
  fireEvent.click(screen.getByText("添加逐笔成交"));
  fireEvent.change(screen.getByLabelText("券商成交编号"), {target:{value:"000F1"}});
  fireEvent.change(screen.getByLabelText("本地原单"), {target:{value:"o"}});
  fireEvent.change(screen.getAllByLabelText("券商原单").at(-1)!, {target:{value:"0007"}});
  fireEvent.change(screen.getAllByLabelText("交易日").at(-1)!, {target:{value:"2026-11-20"}});
  fireEvent.change(screen.getByLabelText("数量（股）"), {target:{value:"100"}});
  fireEvent.change(screen.getByLabelText("金额（元）"), {target:{value:"995"}});
  fireEvent.click(screen.getByText("提交原单证据"));
  await waitFor(() => expect(calls.find(c => c.method === "POST")?.body).toMatchObject({
    fills:[{fill_id:"000F1", order_id:"o", external_order_id:"0007", trading_date:"2026-11-20", shares:100, amount:"995"}]
  }));
});
