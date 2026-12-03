import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { App } from "@/App";
import { ApiError } from "@/api/client";
import { api, type Order, type Plan } from "@/api/workbench";
import { ExecutionPage } from "./execution";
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

const ORIGINAL: Order = {
  order_id: "original-order", plan_id: WAITING.plan_id, external_order_id: "0082",
  send_state: "terminal_received", acceptance: "accepted", termination: "open", cancel_state: "requested",
  filled_shares: 0, filled_amount: "0", calculated_fee: "0", reconciliation: "tracking",
};

afterEach(() => vi.restoreAllMocks());

it("从阻挡链接直接查看已离开队列的固定计划与可用资金", async () => {
  window.location.hash = "#/pending/plans/expired-plan";
  mockQueue([]);
  vi.mocked(api.plan).mockResolvedValue(EXPIRED);
  vi.spyOn(api, "planResources").mockResolvedValue({
    plan_amount: "1000", account_available_cash: "100000", unit_available_cash: "60060", available_slots: 2,
    unit_sellable_shares: 0, account_sellable_shares: 0, account_observed_at: EXPIRED.deadline, account_evidence_expired: false,
  });
  render(<App />);
  expect(await screen.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  for (const [label, value] of [["计划金额", "1,000.00"], ["账户可用现金", "100,000.00"], ["单元可用现金", "60,060.00"]]) {
    expect((await screen.findByText(label)).parentElement).toHaveTextContent(value);
  }
});

it("过期账户快照显示采集时间及过期状态", async () => {
  mockQueue([WAITING]);
  vi.spyOn(api, "planResources").mockResolvedValue({
    plan_amount: "1000", unit_available_cash: "60060", available_slots: 2, unit_sellable_shares: 0,
    account_available_cash: null, account_sellable_shares: null, account_observed_at: EXPIRED.deadline,
    account_evidence_expired: true,
  });
  render(<PendingPage />);
  expect(await screen.findByText(/账户证据已过期/)).toBeInTheDocument();
});

function mockQueue(plans: Plan[]) {
  vi.spyOn(api, "plans").mockImplementation(async (q) =>
    page(plans.filter((plan) => plan.status === q.status)),
  );
  vi.spyOn(api, "orders").mockResolvedValue(page([]));
  vi.spyOn(api, "runs").mockResolvedValue(page([]));
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "status").mockResolvedValue([]);
  vi.spyOn(api, "batch").mockResolvedValue({ batch_id: "batch", workflow_id: "wf", run_id: "run", intents: [], plan_seconds: 60 });
  vi.spyOn(api, "plan").mockImplementation(async (id) => plans.find((plan) => plan.plan_id === id)!);
}

it("等待账户证据和最近过期的计划均可查阅，但不能确认", async () => {
  mockQueue([WAITING, EXPIRED]);

  render(<PendingPage />);

  const detail = within(screen.getByRole("complementary"));
  expect(await detail.findByText(/等待有效账户证据，不能重复确认/)).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
  fireEvent.click(await closedList().findByRole("row", { name: /固定计划已过期/ }));
  expect(await detail.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
  fireEvent.click(detail.getByRole("button", { name: "关闭详情" }));
  expect(await detail.findByText(/等待有效账户证据，不能重复确认/)).toBeInTheDocument();
});

it("失效计划不计入待处理队列，队列为空时右栏显示运行条件", async () => {
  mockQueue([EXPIRED]);

  render(<PendingPage />);

  expect(await closedList().findByRole("row", { name: /固定计划已过期/ })).toBeInTheDocument();
  expect(screen.getByText("现在没有需要处理的事项")).toBeInTheDocument();
  expect(within(screen.getByRole("complementary")).getByText("运行条件")).toBeInTheDocument();
});

function closedList() {
  return within(screen.getByRole("region", { name: "最近失效计划" }));
}

it.each(["pending", "authorized"] as const)("取消 %s 计划后列表和详情保留原因", async (status) => {
  const plans: Plan[] = [{ ...WAITING, status }];
  mockQueue(plans);
  const confirmation = vi.spyOn(window, "confirm").mockReturnValue(false);
  const cancel = vi.spyOn(api, "cancelPlan").mockImplementation(async () => {
    plans[0] = { ...plans[0], status: "invalid", reason: "用户已取消计划" };
    return plans[0];
  });
  const queue = render(<PendingPage />);
  const detail = within(screen.getByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "取消计划" }));
  expect(confirmation).toHaveBeenCalledWith(expect.stringContaining(WAITING.plan_id));
  expect(cancel).not.toHaveBeenCalled();
  confirmation.mockReturnValue(true);
  fireEvent.click(detail.getByRole("button", { name: "取消计划" }));
  expect(cancel).toHaveBeenCalledWith(expect.any(String), WAITING.plan_id);
  expect(await detail.findByText("失效原因：用户已取消计划")).toBeInTheDocument();
  expect(await closedList().findByRole("row", { name: /用户已取消计划/ })).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
  queue.unmount();
  render(<PendingPage />);
  expect(await closedList().findByRole("row", { name: /用户已取消计划/ })).toBeInTheDocument();
});

it("发送胜出时显示原单状态并定位到对应委托，即使它不在列表当前页", async () => {
  mockQueue([WAITING]);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.spyOn(api, "cancelPlan").mockRejectedValue(
    new ApiError(409, { code: "blocked", message: "已生成原单，请继续核对或申请撤单", order: ORIGINAL }),
  );
  const queue = render(<PendingPage />);
  const detail = within(screen.getByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "取消计划" }));
  expect(await detail.findByText(/已收到终端回报/)).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
  const link = detail.getByRole("link", { name: /查看原单/ });
  expect(link).toHaveAttribute("href", "#/execution/orders/original-order");
  queue.unmount();

  vi.spyOn(api, "order").mockResolvedValue(ORIGINAL);
  vi.spyOn(api, "fills").mockResolvedValue(page([]));
  vi.spyOn(api, "evidence").mockResolvedValue(page([]));
  window.location.hash = link.getAttribute("href")!;
  try {
    render(<ExecutionPage />);
    expect(await screen.findByText(/券商编号 0082/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "按原身份查询" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "撤单" })).toBeDisabled();
    expect(screen.getByText("已请求")).toBeInTheDocument();
  } finally {
    window.location.hash = "";
  }
});
