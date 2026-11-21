import { expect, it, vi } from "vitest";
import { request } from "./api";

it("仅对指定计划发起无正文的确认，并传递原命令身份", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValue(
      Response.json({
        order_id: "original",
        plan_id: "opaque /一",
        external_order_id: null,
        send_state: "possibly_sent",
        acceptance: "unknown",
        termination: "unknown",
        cancel_state: "none",
        filled_shares: 0,
        filled_amount: "0",
        calculated_fee: "0",
        reconciliation: "tracking",
      }),
    );
  vi.stubGlobal("fetch", fetcher);
  const order = await request("confirm_plan", { plan_id: "opaque /一" }, undefined, {}, "same-command");
  expect(order.order_id).toBe("original");
  const [url, init] = fetcher.mock.calls[0];
  expect(url).toBe("/api/workbench/plans/opaque%20%2F%E4%B8%80/confirm");
  expect(init.method).toBe("POST");
  expect(new Headers(init.headers).get("Idempotency-Key")).toBe("same-command");
  expect(init.body).toBeUndefined();
});
