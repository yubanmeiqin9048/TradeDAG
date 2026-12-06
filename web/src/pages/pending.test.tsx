import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { App } from "@/App";
import { ApiError } from "@/api/client";
import { api, type Order, type Plan, type Run, type ServiceStatus } from "@/api/workbench";
import { toast } from "@/components/ui/toast";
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
  fee_rule: { commission_rate: "0", minimum_commission: "5", transfer_fee_rate: "0", stamp_tax_rate: "0" },
  rule: {
    priority: 0,
    pricing: { mode: "fixed", price: "10", rank: null, offset_pct: "0" },
    confirmation: "manual",
    opening_auction: false,
    closing_auction: false,
    pre_submit: false,
  },
  input_ids: [],
  generated_at: "2026-11-20T02:00:00Z",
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

const BASIS = {
  account_snapshot_id: "snapshot", snapshot_received_at: EXPIRED.deadline, checked_at: "2020-11-30T02:00:02+00:00",
  activity_observed_at: EXPIRED.deadline, covered_from: "2020-11-29", covered_through: "2020-11-30", resource_revision: 1,
};

const ORIGINAL: Order = {
  order_id: "original-order", plan_id: WAITING.plan_id, external_order_id: "0082",
  send_state: "terminal_received", acceptance: "accepted", termination: "open", cancel_state: "requested",
  filled_shares: 0, filled_amount: "0", calculated_fee: "0", reconciliation: "tracking",
};

const UNKNOWN_ORDER: Order = {
  order_id: "unknown-order", plan_id: "plan-unknown", external_order_id: null,
  send_state: "possibly_sent", acceptance: "unknown", termination: "open", cancel_state: "none",
  filled_shares: 0, filled_amount: "0", calculated_fee: "0", reconciliation: "tracking",
};

afterEach(() => {
  cleanup();
  toast.clear();
  vi.restoreAllMocks();
});

it("从阻挡链接直接查看已离开队列的固定计划与可用资金", async () => {
  window.location.hash = "#/pending/plans/expired-plan";
  mockQueue([]);
  vi.mocked(api.plan).mockResolvedValue(EXPIRED);
  vi.spyOn(api, "planResources").mockResolvedValue({
    plan_amount: "1000", account_available_cash: "100000", unit_available_cash: "60060", remaining_holding_quota: 2,
    unit_sellable_shares: 0, account_sellable_shares: 0, account_baseline: BASIS, account_resource_issues: [],
  });
  render(<App />);
  expect(await screen.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  for (const [label, value] of [["计划金额", "1,000.00"], ["账户推算可用现金", "100,000.00"], ["单元可用现金", "60,060.00"]]) {
    expect((await screen.findByText(label)).parentElement).toHaveTextContent(value);
  }
});

it("计划显示推算基准时间与现金证据的影响范围", async () => {
  mockQueue([WAITING]);
  vi.spyOn(api, "planResources").mockResolvedValue({
    plan_amount: "1000", unit_available_cash: "60060", remaining_holding_quota: 2, unit_sellable_shares: 0,
    account_available_cash: null, account_sellable_shares: 0, account_baseline: BASIS,
    account_resource_issues: [{ scope: "cash", security: null, reason: "现金证据不可用" }],
  });
  render(<PendingPage />);
  expect(await screen.findByText(/现金证据不可用/)).toBeInTheDocument();
  expect(screen.getByText(/基准实测/)).toBeInTheDocument();
  expect(screen.getByText(/活动覆盖.*2020-11-29.*2020-11-30/)).toBeInTheDocument();
});

function mockQueue(
  plans: Plan[],
  options?: { orders?: Order[]; runs?: Run[]; status?: ServiceStatus[] },
) {
  vi.spyOn(api, "pending").mockImplementation(async () => {
    const allOrders = options?.orders ?? [];
    const allRuns = options?.runs ?? [];
    return {
      pending_plans: plans.filter((plan) => plan.status === "pending"),
      authorized_plans: plans.filter((plan) => plan.status === "authorized"),
      invalid_plans: plans.filter((plan) => plan.status === "invalid"),
      unknown_orders: allOrders.filter(
        (order) => order.reconciliation === "tracking" && order.send_state === "possibly_sent",
      ),
      evidence_orders: allOrders.filter((order) => order.reconciliation === "needs_evidence"),
      failed_runs: allRuns.filter((run) => run.status === "failed"),
      timed_out_runs: allRuns.filter((run) => run.status === "timed_out"),
      recent_runs: allRuns.slice(0, 6),
      units: [],
      workflows: [],
      refreshed_at: EXPIRED.deadline,
    };
  });
  vi.spyOn(api, "plans").mockImplementation(async (q) =>
    page(plans.filter((plan) => plan.status === q.status)),
  );
  vi.spyOn(api, "orders").mockImplementation(async (q) => {
    const all = options?.orders ?? [];
    if (q.reconciliation) return page(all.filter((o) => o.reconciliation === q.reconciliation));
    if (q.plan_id) return page(all.filter((o) => o.plan_id === q.plan_id));
    return page(all);
  });
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  vi.spyOn(api, "status").mockResolvedValue(options?.status ?? []);
  vi.spyOn(api, "batch").mockResolvedValue({ batch_id: "batch", workflow_id: "wf", run_id: "run", intents: [], plan_seconds: 60 });
  vi.spyOn(api, "plan").mockImplementation(async (id) => plans.find((plan) => plan.plan_id === id)!);
}

it("等待账户证据和最近过期的计划均可查阅，但不能确认", async () => {
  mockQueue([WAITING, EXPIRED]);

  render(<PendingPage />);

  const detail = within(screen.getByRole("complementary"));
  expect(await detail.findByText(/等待有效账户证据，不能重复确认/)).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
  expect(closedList().queryByRole("row")).not.toBeInTheDocument();
  fireEvent.click(closedList().getByRole("button", { name: "展开失效计划" }));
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

  expect(closedList().queryByRole("row")).not.toBeInTheDocument();
  fireEvent.click(closedList().getByRole("button", { name: "展开失效计划" }));
  expect(await closedList().findByRole("row", { name: /固定计划已过期/ })).toBeInTheDocument();
  expect(screen.getByText("现在没有需要处理的事项")).toBeInTheDocument();
  expect(within(screen.getByRole("complementary")).getByText("运行条件")).toBeInTheDocument();
});

function closedList() {
  return within(screen.getByRole("region", { name: "最近失效计划" }));
}

it.each(["pending", "authorized"] as const)("取消 %s 计划经非阻塞确认弹窗后列表和详情保留原因", async (status) => {
  const plans: Plan[] = [{ ...WAITING, status }];
  mockQueue(plans);
  const cancel = vi.spyOn(api, "cancelPlan").mockImplementation(async () => {
    plans[0] = { ...plans[0], status: "invalid", reason: "用户已取消计划" };
    return plans[0];
  });
  const queue = render(<PendingPage />);
  const detail = within(screen.getByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "取消计划" }));

  const dialog = within(await screen.findByRole("alertdialog"));
  expect(dialog.getByText(WAITING.plan_id)).toBeInTheDocument();
  fireEvent.click(dialog.getByRole("button", { name: "保留计划" }));
  expect(cancel).not.toHaveBeenCalled();

  fireEvent.click(detail.getByRole("button", { name: "取消计划" }));
  const secondDialog = within(await screen.findByRole("alertdialog"));
  fireEvent.click(secondDialog.getByRole("button", { name: "确认取消计划" }));
  await waitFor(() => expect(cancel).toHaveBeenCalledWith(expect.any(String), WAITING.plan_id));
  expect(await detail.findByText("失效原因：用户已取消计划")).toBeInTheDocument();
  fireEvent.click(closedList().getByRole("button", { name: "展开失效计划" }));
  expect(await closedList().findByRole("row", { name: /用户已取消计划/ })).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "确认此计划" })).not.toBeInTheDocument();
  queue.unmount();
  render(<PendingPage />);
  fireEvent.click(closedList().getByRole("button", { name: "展开失效计划" }));
  expect(await closedList().findByRole("row", { name: /用户已取消计划/ })).toBeInTheDocument();
});

it("发送胜出时显示原单状态并定位到对应委托，即使它不在列表当前页", async () => {
  mockQueue([WAITING]);
  vi.spyOn(api, "cancelPlan").mockRejectedValue(
    new ApiError(409, { code: "blocked", message: "已生成原单，请继续核对或申请撤单", order: ORIGINAL }),
  );
  const queue = render(<PendingPage />);
  const detail = within(screen.getByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "取消计划" }));
  const dialog = within(await screen.findByRole("alertdialog"));
  fireEvent.click(dialog.getByRole("button", { name: "确认取消计划" }));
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

it("KPI 卡联动队列筛选，并支持按原身份查询结果未知原单", async () => {
  const pendingPlan: Plan = { ...WAITING, plan_id: "pending-plan", status: "pending", reason: null };
  mockQueue([pendingPlan], {
    orders: [UNKNOWN_ORDER],
    status: [{ service: "terminal", state: "limited", reason: "终端未连接", checked_at: EXPIRED.deadline }],
  });
  const queryOrder = vi.spyOn(api, "queryOrder").mockResolvedValue({
    ...UNKNOWN_ORDER,
    send_state: "terminal_received",
    external_order_id: "9901",
  });

  render(<PendingPage />);

  // 有待办且终端受限时顶部提示受限服务横幅
  expect(await screen.findByText(/1 项运行条件受限/)).toBeInTheDocument();

  // 点击“结果未知”KPI 卡片筛选队列，右栏自动切换至结果未知原单
  fireEvent.click(screen.getByRole("button", { name: /结果未知/ }));
  const detail = within(screen.getByRole("complementary"));
  expect(await detail.findByText(/原单可能已发送/)).toBeInTheDocument();

  fireEvent.click(detail.getByRole("button", { name: "按原身份查询" }));
  await waitFor(() => expect(queryOrder).toHaveBeenCalledWith(expect.any(String), UNKNOWN_ORDER.order_id));
  expect(await detail.findByText(/最新查询结果：已收到终端回报 · 券商编号 9901/)).toBeInTheDocument();

  // 再次点击同一 KPI 取消筛选，恢复完整队列
  fireEvent.click(screen.getByRole("button", { name: /结果未知/ }));
  expect(await screen.findByRole("row", { name: /600000/ })).toBeInTheDocument();
});

it("空队列右栏支持就地重新检测运行条件", async () => {
  const status: ServiceStatus[] = [
    { service: "terminal", state: "available", reason: null, checked_at: EXPIRED.deadline },
  ];
  mockQueue([], { status });
  const refresh = vi.spyOn(api, "refreshStatus").mockResolvedValue(status);

  render(<PendingPage />);
  const detail = within(screen.getByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "重新检测" }));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
});

it("空队列点击 KPI 筛选前后待处理队列卡片布局类保持不变", async () => {
  mockQueue([]);
  render(<PendingPage />);

  const queue = await screen.findByRole("region", { name: "待处理队列" });
  const beforeClass = queue.className;
  expect(beforeClass).toContain("flex-1");
  expect(beforeClass).toContain("min-h-[280px]");

  fireEvent.click(screen.getByRole("button", { name: /待确认/ }));
  expect(screen.getByRole("button", { name: "显示全部" })).toBeInTheDocument();
  expect(queue.className).toBe(beforeClass);

  fireEvent.click(screen.getByRole("button", { name: "显示全部" }));
  expect(queue.className).toBe(beforeClass);
});
