import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { App } from "@/App";
import { ApiError } from "@/api/client";
import { api, type Order, type Plan, type Run, type ServiceStatus, type Unit } from "@/api/resources";
import { toast } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";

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
  environment: "live",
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
  account_snapshot_id: "snapshot",
  snapshot_received_at: EXPIRED.deadline,
  checked_at: "2020-11-30T02:00:02+00:00",
  activity_observed_at: EXPIRED.deadline,
  covered_from: "2020-11-29",
  covered_through: "2020-11-30",
  resource_revision: 1,
};

const ORIGINAL: Order = {
  order_id: "original-order",
  plan_id: WAITING.plan_id,
  external_order_id: "0082",
  send_state: "terminal_received",
  acceptance: "accepted",
  termination: "open",
  cancel_state: "requested",
  filled_shares: 0,
  filled_amount: "0",
  calculated_fee: "0",
  reconciliation: "tracking",
  environment: "live",
};

const UNKNOWN_ORDER: Order = {
  order_id: "unknown-order",
  plan_id: "plan-unknown",
  external_order_id: null,
  send_state: "possibly_sent",
  acceptance: "unknown",
  termination: "open",
  cancel_state: "none",
  filled_shares: 0,
  filled_amount: "0",
  calculated_fee: "0",
  reconciliation: "tracking",
  environment: "live",
};

function renderPending(planId?: string) {
  return render(
    <TooltipProvider>
      <PendingPage planId={planId} />
    </TooltipProvider>,
  );
}

function mockQueue(
  plans: Plan[],
  options?: { orders?: Order[]; runs?: Run[]; status?: ServiceStatus[]; units?: Unit[] },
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
      units: options?.units ?? [],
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
  vi.spyOn(api, "orderSummary").mockImplementation(async () => {
    const all = options?.orders ?? [];
    return {
      total: all.length,
      tracking: all.filter((o) => o.reconciliation === "tracking").length,
      needs_evidence: all.filter((o) => o.reconciliation === "needs_evidence").length,
      reconciled: all.filter((o) => o.reconciliation === "reconciled").length,
      possibly_sent: all.filter((o) => o.reconciliation === "tracking" && o.send_state === "possibly_sent").length,
      refreshed_at: EXPIRED.deadline,
    };
  });
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  vi.spyOn(api, "status").mockResolvedValue(options?.status ?? []);
  vi.spyOn(api, "batch").mockResolvedValue({
    batch_id: "batch",
    workflow_id: "wf",
    run_id: "run",
    intents: [],
    plan_seconds: 60,
  });
  vi.spyOn(api, "plan").mockImplementation(async (id) => plans.find((plan) => plan.plan_id === id)!);
}

afterEach(() => {
  cleanup();
  toast.clear();
  window.location.hash = "";
  vi.restoreAllMocks();
});

it("从阻挡链接直接查看已离开队列的固定计划与可用资金", async () => {
  window.location.hash = "#/pending/plans/expired-plan";
  mockQueue([]);
  vi.mocked(api.plan).mockResolvedValue(EXPIRED);
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "live",
    plan_amount: "1000",
    account_available_cash: "100000",
    unit_available_cash: "60060",
    remaining_holding_quota: 2,
    unit_sellable_shares: 0,
    account_sellable_shares: 0,
    account_baseline: BASIS,
    account_resource_issues: [],
  });
  render(<App />);
  expect(await screen.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  for (const [label, value] of [
    ["计划金额", "1,000.00"],
    ["账户推算可用现金", "100,000.00"],
    ["单元可用现金", "60,060.00"],
  ]) {
    expect((await screen.findByText(label)).parentElement).toHaveTextContent(value);
  }
});

it("计划显示推算基准时间与现金证据的影响范围", async () => {
  mockQueue([WAITING]);
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "live",
    plan_amount: "1000",
    unit_available_cash: "60060",
    remaining_holding_quota: 2,
    unit_sellable_shares: 0,
    account_available_cash: null,
    account_sellable_shares: 0,
    account_baseline: BASIS,
    account_resource_issues: [{ scope: "cash", security: null, reason: "现金证据不可用" }],
  });
  renderPending();
  expect(await screen.findByText(/现金证据不可用/)).toBeInTheDocument();
  expect(screen.getByText(/基准实测/)).toBeInTheDocument();
  expect(screen.getByText(/活动覆盖.*2020-11-29.*2020-11-30/)).toBeInTheDocument();
});

it("等待账户证据和最近失效计划均可从紧凑筛选条切换查阅，但不能确认", async () => {
  mockQueue([WAITING, EXPIRED]);

  renderPending();

  const detail = within(await screen.findByRole("complementary"));
  expect(await detail.findByText(/等待有效账户证据，不能重复确认/)).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: /确认(实盘|模拟)(买入|卖出)/ })).not.toBeInTheDocument();

  // 切换到「最近失效」筛选胶囊查阅失效计划
  fireEvent.click(screen.getByRole("button", { name: /最近失效/ }));
  const toolbar = screen.getByRole("toolbar", { name: "队列分类筛选" });
  expect(toolbar.className).toContain("flex-wrap");
  expect(toolbar.parentElement?.className).toContain("flex-wrap");
  expect(toolbar.parentElement?.className).not.toContain("overflow-x-auto");
  expect(screen.getByRole("button", { name: "显示全部" })).toBeInTheDocument();
  fireEvent.click(await screen.findByRole("row", { name: /固定计划已过期/ }));
  expect(await detail.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: /确认(实盘|模拟)(买入|卖出)/ })).not.toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
});

it("失效计划不计入待处理队列，空队列不再用重复运行条件表占用右侧栏位", async () => {
  mockQueue([EXPIRED]);

  renderPending();

  expect(await screen.findByText("现在没有需要处理的事项")).toBeInTheDocument();
  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  expect(screen.queryByText("运行条件")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /最近失效/ }));
  expect(await screen.findByRole("row", { name: /固定计划已过期/ })).toBeInTheDocument();
});

it.each(["pending", "authorized"] as const)(
  "取消 %s 计划经非阻塞确认弹窗后在最近失效视图与详情中保留原因",
  async (status) => {
    const plans: Plan[] = [{ ...WAITING, status }];
    mockQueue(plans);
    const cancel = vi.spyOn(api, "cancelPlan").mockImplementation(async () => {
      plans[0] = { ...plans[0], status: "invalid", reason: "用户已取消计划" };
      return plans[0];
    });
    const queue = renderPending();
    const detail = within(await screen.findByRole("complementary"));
    fireEvent.click(await detail.findByRole("button", { name: "取消计划" }));

    const dialog = within(await screen.findByRole("alertdialog"));
    expect(dialog.getByText(WAITING.plan_id)).toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "保留计划" }));
    expect(cancel).not.toHaveBeenCalled();

    fireEvent.click(detail.getByRole("button", { name: "取消计划" }));
    const secondDialog = within(await screen.findByRole("alertdialog"));
    fireEvent.click(secondDialog.getByRole("button", { name: "确认取消计划" }));
    await waitFor(() => expect(cancel).toHaveBeenCalledWith(WAITING.plan_id));
    expect(await detail.findByText("失效原因：用户已取消计划")).toBeInTheDocument();
    expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
    expect(detail.queryByRole("button", { name: /确认(实盘|模拟)(买入|卖出)/ })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /最近失效/ }));
    expect(await screen.findByRole("row", { name: /用户已取消计划/ })).toBeInTheDocument();
    queue.unmount();

    renderPending();
    fireEvent.click(await screen.findByRole("button", { name: /最近失效/ }));
    expect(await screen.findByRole("row", { name: /用户已取消计划/ })).toBeInTheDocument();
  },
);

it("发送胜出时显示原单状态并定位到对应委托，即使它不在列表当前页", async () => {
  mockQueue([WAITING]);
  vi.spyOn(api, "cancelPlan").mockRejectedValue(
    new ApiError(409, { code: "blocked", message: "已生成原单，请继续核对或申请撤单", order: ORIGINAL }),
  );
  const queue = renderPending();
  const detail = within(await screen.findByRole("complementary"));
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
  render(
    <TooltipProvider>
      <ExecutionPage />
    </TooltipProvider>,
  );
  expect(await screen.findByText(/券商编号 0082/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "按原身份查询" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "撤单" })).toBeDisabled();
  expect(screen.getByText("已请求")).toBeInTheDocument();
});

it("筛选胶囊联动队列、支持键盘上下键切换选中项，并支持按原身份查询结果未知原单", async () => {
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

  renderPending();

  expect(await screen.findByText(/1 项运行条件受限/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /插件与接入/ })).toHaveAttribute("href", "#/plugins");

  const toolbar = within(screen.getByRole("toolbar", { name: "队列分类筛选" }));
  const firstRow = screen.getByRole("row", { name: /600000/ });
  fireEvent.keyDown(toolbar.getByRole("button", { name: /全部待办/ }), { key: "ArrowDown" });
  fireEvent.keyDown(window, { key: "ArrowDown", ctrlKey: true });
  expect(firstRow).toHaveAttribute("aria-current", "true");

  // 键盘 ArrowDown 切换到第二行（结果未知原单）
  fireEvent.keyDown(window, { key: "ArrowDown" });
  const detail = within(await screen.findByRole("complementary"));
  expect(await detail.findByText(/原单可能已发送/)).toBeInTheDocument();

  const currentOrder = screen.getByRole("row", { name: /结果未知/ });
  const orderButton = within(currentOrder).getByRole("button", { name: /查看原单/ });
  act(() => orderButton.focus());
  fireEvent.keyDown(orderButton, { key: "ArrowUp" });
  const planButton = within(firstRow).getByRole("button", { name: /查看计划/ });
  expect(planButton).toHaveFocus();
  expect(firstRow).toHaveAttribute("aria-current", "true");
  fireEvent.keyDown(planButton, { key: "ArrowDown" });
  expect(orderButton).toHaveFocus();
  expect(currentOrder).toHaveAttribute("aria-current", "true");
  fireEvent.click(detail.getByRole("button", { name: "按原身份查询" }));
  await waitFor(() => expect(queryOrder).toHaveBeenCalledWith(expect.any(String), UNKNOWN_ORDER.order_id));
  expect(await detail.findByText(/最新查询结果：已收到终端回报 · 券商编号 9901/)).toBeInTheDocument();

  // 点击筛选胶囊再点击可取消筛选
  fireEvent.click(toolbar.getByRole("button", { name: /结果未知/ }));
  fireEvent.keyDown(toolbar.getByRole("button", { name: /结果未知/ }), { key: "Escape" });
  expect(screen.queryByRole("row", { name: /600000/ })).not.toBeInTheDocument();
  fireEvent.click(toolbar.getByRole("button", { name: /结果未知/ }));
  expect(await screen.findByRole("row", { name: /600000/ })).toBeInTheDocument();
});

it("待确认预览区分实盘交易与模拟交易，展示方向、单元、证券、价格、数量与费用估算及显式确认按钮", async () => {
  const liveBuy: Plan = {
    ...WAITING,
    plan_id: "plan-live-buy",
    position: { unit_id: "u-live", security: { market: "SH", code: "600000" } },
    side: "buy",
    limit_price: "10.25",
    shares: 200,
    estimated_fee: "5.12",
    status: "pending",
    reason: null,
    environment: "live",
  };
  const simSell: Plan = {
    ...WAITING,
    plan_id: "plan-sim-sell",
    position: { unit_id: "u-sim", security: { market: "SZ", code: "000001" } },
    side: "sell",
    limit_price: "12.50",
    shares: 300,
    estimated_fee: "6.88",
    status: "pending",
    reason: null,
    environment: "simulated",
  };
  const units: Unit[] = [
    {
      unit_id: "u-live",
      config: { name: "实盘一号", max_holdings: 2, allocation: "remaining_holding_quota" },
      archived: false,
      cash: "10000",
      reserved_cash: "0",
      environment: "live",
      submission_paused: false,
      occupied_holding_quota: 0,
      blockers: [],
    },
    {
      unit_id: "u-sim",
      config: { name: "模拟一号", max_holdings: 2, allocation: "remaining_holding_quota" },
      archived: false,
      cash: "20000",
      reserved_cash: "0",
      environment: "simulated",
      submission_paused: false,
      occupied_holding_quota: 1,
      blockers: [],
    },
  ];
  mockQueue([liveBuy, simSell], { units });
  vi.mocked(api.units).mockResolvedValue(page(units));
  vi.spyOn(api, "planResources").mockImplementation(async (planId) =>
    planId === "plan-sim-sell"
      ? {
          environment: "simulated",
          plan_amount: "3750",
          unit_available_cash: "20000",
          unit_sellable_shares: 300,
          remaining_holding_quota: 1,
          account_available_cash: null,
          account_sellable_shares: null,
          account_baseline: null,
          account_resource_issues: [],
        }
      : {
          environment: "live",
          plan_amount: "2050",
          unit_available_cash: "10000",
          unit_sellable_shares: 0,
          remaining_holding_quota: 2,
          account_available_cash: "80000",
          account_sellable_shares: 0,
          account_baseline: BASIS,
          account_resource_issues: [],
        },
  );

  renderPending();

  const detail = within(await screen.findByRole("complementary"));
  expect((await detail.findAllByText("实盘交易")).length).toBeGreaterThanOrEqual(1);
  expect(detail.getByRole("button", { name: "确认实盘买入" })).toBeEnabled();
  expect(detail.getAllByText(/实盘一号/).length).toBeGreaterThanOrEqual(1);
  expect(detail.getByText(/10\.25/)).toBeInTheDocument();
  expect(detail.getByText(/5\.12/)).toBeInTheDocument();
  expect(await detail.findByText("账户推算可用现金")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("row", { name: /000001/ }));
  expect((await detail.findAllByText("模拟交易")).length).toBeGreaterThanOrEqual(1);
  expect(detail.getByRole("button", { name: "确认模拟卖出" })).toBeEnabled();
  expect(detail.getAllByText(/模拟一号/).length).toBeGreaterThanOrEqual(1);
  expect(detail.getByText(/12\.50/)).toBeInTheDocument();
  expect(detail.getByText(/6\.88/)).toBeInTheDocument();
  expect(detail.queryByText("账户推算可用现金")).not.toBeInTheDocument();
  expect(await detail.findByText(/虚拟单元可卖数量/)).toBeInTheDocument();
  expect(detail.getByText(/不调用真实终端或占用实盘账户/)).toBeInTheDocument();
});
