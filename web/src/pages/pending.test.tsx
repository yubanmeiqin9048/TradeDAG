import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, type Plan } from "@/api/workbench";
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

const PENDING: Plan = { ...WAITING, plan_id: "pending-plan", status: "pending", reason: "已规划" };

const EXPIRED: Plan = {
  ...WAITING,
  plan_id: "expired-plan",
  deadline: "2020-11-30T02:00:00+00:00",
  status: "invalid",
  reason: "固定计划已过期",
};

const page = <T,>(items: T[]) => ({ items, total: items.length, refreshed_at: EXPIRED.deadline });

function mockReads(pending: Plan[] = [], waiting: Plan[] = [], expired: Plan[] = [EXPIRED]) {
  vi.spyOn(api, "plans").mockImplementation(async (q) =>
    page(q.expired ? expired : q.status === "authorized" ? waiting : pending),
  );
  vi.spyOn(api, "orders").mockResolvedValue(page([]));
  vi.spyOn(api, "runs").mockResolvedValue(page([]));
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "status").mockResolvedValue([]);
  vi.spyOn(api, "batch").mockResolvedValue({
    batch_id: "batch",
    workflow_id: "wf",
    run_id: "run",
    intents: [],
    plan_seconds: 60,
  });
}

afterEach(() => {
  vi.restoreAllMocks();
  window.location.hash = "";
});

it("待确认计划同时提供确认与取消操作", async () => {
  mockReads([PENDING]);
  vi.spyOn(api, "plan").mockResolvedValue(PENDING);

  render(<PendingPage />);

  const detail = within(screen.getByRole("complementary"));
  expect(await detail.findByRole("button", { name: "确认此计划" })).toBeInTheDocument();
  expect(detail.getByRole("button", { name: "取消计划" })).toBeInTheDocument();
});

it("待发送计划可取消并展示计划失效原因", async () => {
  mockReads([], [WAITING], []);
  vi.spyOn(api, "plan").mockResolvedValue(WAITING);
  const cancel = vi.spyOn(api, "cancelPlan").mockResolvedValue({
    plan_id: WAITING.plan_id,
    outcome: "cancelled",
    order_id: null,
    reason: "用户已取消计划",
  });

  render(<PendingPage />);

  const detail = within(screen.getByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "取消计划" }));
  expect(await detail.findByText("计划已取消")).toBeInTheDocument();
  expect(detail.getByText("用户已取消计划")).toBeInTheDocument();
  expect(cancel).toHaveBeenCalledWith(expect.any(String), WAITING.plan_id);
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
});

it("可能已发送的计划显示警告并链接到精确原单", async () => {
  mockReads([], [WAITING], []);
  vi.spyOn(api, "plan").mockResolvedValue(WAITING);
  vi.spyOn(api, "cancelPlan").mockResolvedValue({
    plan_id: WAITING.plan_id,
    outcome: "possibly_sent",
    order_id: "order-1",
    reason: "原计划已生成原单，请按原单核对",
  });

  render(<PendingPage />);

  const detail = within(screen.getByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "取消计划" }));
  expect(await detail.findByText("计划可能已发送，未取消成功")).toBeInTheDocument();
  expect(detail.queryByText("计划已取消")).not.toBeInTheDocument();
  expect(detail.getByRole("link", { name: /定位原单/ })).toHaveAttribute("href", "#/execution/order-1");
});

it("最近过期的计划只读展示且不再提供取消或确认", async () => {
  mockReads([], [], [EXPIRED]);
  vi.spyOn(api, "plan").mockResolvedValue(EXPIRED);

  render(<PendingPage />);

  const detail = within(screen.getByRole("complementary"));
  expect(await detail.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
});

it("计划深链同时展示计划金额和单元实际可用资金", async () => {
  const linked = { ...WAITING, plan_id: "linked-plan", shares: 6000 };
  window.location.hash = "#/pending?plan=linked-plan";
  vi.spyOn(api, "plans").mockImplementation(async (q) =>
    page(q.status === "authorized" ? [linked] : []),
  );
  vi.spyOn(api, "orders").mockResolvedValue(page([]));
  vi.spyOn(api, "runs").mockResolvedValue(page([]));
  vi.spyOn(api, "units").mockResolvedValue(
    page([{
      unit_id: "u1",
      config: { name: "甲单元", max_holdings: 3, allocation: "equal_batch" },
      archived: false,
      cash: "100000",
      reserved_cash: "40000",
      occupied_slots: 0,
      blockers: [],
    }]),
  );
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "status").mockResolvedValue([]);
  vi.spyOn(api, "batch").mockResolvedValue({
    batch_id: "batch", workflow_id: "wf", run_id: "run", intents: [], plan_seconds: 60,
  });
  vi.spyOn(api, "plan").mockResolvedValue(linked);

  render(<PendingPage />);

  const detail = within(await screen.findByRole("complementary"));
  const amount = await detail.findByText("计划金额");
  expect(within(amount.parentElement!).getByText("60,000.00")).toBeInTheDocument();
  const available = detail.getByText("可用");
  expect(within(available.parentElement!).getByText("60,000.00")).toBeInTheDocument();
});
