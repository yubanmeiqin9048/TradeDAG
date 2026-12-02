import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, type Plan } from "@/api/workbench";
import { App } from "@/App";
import { PendingPage } from "./pending";

const WAITING: Plan = {
  plan_id: "waiting-plan",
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
  status: "authorized",
  reason: "等待有效账户证据",
};

const EXPIRED: Plan = {
  ...WAITING,
  plan_id: "expired-plan",
  deadline: "2020-11-30T02:00:00+00:00",
  status: "invalid",
  reason: "固定计划已过期",
};

const page = <T,>(items: T[]) => ({ items, total: items.length, refreshed_at: EXPIRED.deadline });

afterEach(() => vi.restoreAllMocks());

it("从阻挡链接直接查看已离开队列的固定计划与可用资金", async () => {
  window.location.hash = "#/pending/plans/expired-plan";
  vi.spyOn(api, "plans").mockResolvedValue(page([]));
  vi.spyOn(api, "orders").mockResolvedValue(page([]));
  vi.spyOn(api, "runs").mockResolvedValue(page([]));
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "status").mockResolvedValue([]);
  vi.spyOn(api, "batch").mockResolvedValue({ batch_id: "batch", workflow_id: "wf", run_id: "run", intents: [], plan_seconds: 60 });
  vi.spyOn(api, "plan").mockResolvedValue(EXPIRED);
  vi.spyOn(api, "planResources").mockResolvedValue({
    plan_amount: "1000", account_available_cash: "100000", unit_available_cash: "60060", available_slots: 2,
    unit_sellable_shares: 0, account_sellable_shares: 0, account_observed_at: EXPIRED.deadline,
  });
  render(<App />);
  expect(await screen.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  for (const [label, value] of [["计划金额", "1,000.00"], ["账户可用现金", "100,000.00"], ["单元可用现金", "60,060.00"]]) {
    expect((await screen.findByText(label)).parentElement).toHaveTextContent(value);
  }
});

it("等待账户证据和最近过期的计划均可查阅，但不能确认", async () => {
  vi.spyOn(api, "plans").mockImplementation(async (q) => page(q.expired ? [EXPIRED] : q.status === "authorized" ? [WAITING] : []));
  vi.spyOn(api, "orders").mockResolvedValue(page([]));
  vi.spyOn(api, "runs").mockResolvedValue(page([]));
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "status").mockResolvedValue([]);
  vi.spyOn(api, "batch").mockResolvedValue({ batch_id: "batch", workflow_id: "wf", run_id: "run", intents: [], plan_seconds: 60 });
  vi.spyOn(api, "plan").mockResolvedValue(EXPIRED);

  render(<PendingPage />);

  const detail = within(screen.getByRole("complementary"));
  expect(await detail.findByText(/等待有效账户证据，不能重复确认/)).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
  fireEvent.click(await screen.findByRole("row", { name: /已失效.*固定计划已过期/ }));
  expect(await detail.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
});
