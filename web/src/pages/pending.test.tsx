import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { renderApp, renderPage as render, startAt } from "@/test/router";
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
    pricing: { mode: "fixed", price: "10", rank: null, offset_mode: "none", offset_value: "0" },
    confirmation: "manual",
    shortage_policy: "best_effort",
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
  action: "buy",
  current_shares: 0,
  target_shares: 100,
  delta_shares: 100,
  source_node_ids: ["buy"],
  source_actions: ["buy"],
  pricing_source_kind: "frozen",
};

const EXPIRED: Plan = {
  ...WAITING,
  position: { unit_id: "u1", security: { market: "SH", code: "600000", name: "浦发银行" } },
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
  remaining_shares: 100,
  actions: {
    can_cancel: false,
    cancel_blocked_reason: "撤单请求在途中，暂不可重复发起",
    can_query: true,
    can_add_evidence: true,
    is_unknown: false,
  },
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
  remaining_shares: 100,
  actions: {
    can_cancel: false,
    cancel_blocked_reason: "尚未确认终端已受理，请先查询或补录证据",
    can_query: true,
    can_add_evidence: true,
    is_unknown: true,
  },
};

startAt("/pending");

function renderPending() {
  return render(
    <TooltipProvider>
      <PendingPage />
    </TooltipProvider>,
  );
}

function mockQueue(
  plans: Plan[],
  options?: {
    orders?: Order[];
    runs?: Run[];
    status?: ServiceStatus[];
    units?: Unit[];
    countsOverride?: Partial<{
      pending_plans: number;
      authorized_plans: number;
      invalid_plans: number;
      unknown_orders: number;
      evidence_orders: number;
      failed_runs: number;
      timed_out_runs: number;
      units: number;
      active_units: number;
      active_unit_cash: string;
      active_cash_units: number;
      active_workflows: number;
      running_workflows: number;
    }>;
  },
) {
  vi.spyOn(api, "pending").mockImplementation(async (q) => {
    const env = q?.environment;
    const matchEnv = <T extends { environment: "live" | "simulated" }>(arr: T[]) =>
      env ? arr.filter((x) => x.environment === env) : arr;
    const scopedPlans = matchEnv(plans);
    const allOrders = matchEnv(options?.orders ?? []);
    const allRuns = options?.runs ?? [];
    const scopedUnits = matchEnv(options?.units ?? []);
    const activeScopedUnits = scopedUnits.filter((u) => !u.archived);
    const cashUnits = env === "simulated" ? activeScopedUnits : activeScopedUnits.filter((u) => u.environment === "live");
    const cashSum = cashUnits.reduce((n, u) => n + Number(u.cash), 0).toFixed(2);
    const pendingPlans = scopedPlans.filter((plan) => plan.status === "pending");
    const authorizedPlans = scopedPlans.filter((plan) => plan.status === "authorized");
    const invalidPlans = scopedPlans.filter((plan) => plan.status === "invalid");
    const unknownOrders = allOrders.filter(
      (order) => order.reconciliation === "tracking" && order.send_state === "possibly_sent",
    );
    const evidenceOrders = allOrders.filter((order) => order.reconciliation === "needs_evidence");
    const failedRuns = allRuns.filter((run) => run.status === "failed");
    const timedOutRuns = allRuns.filter((run) => run.status === "timed_out");
    return {
      pending_plans: pendingPlans,
      authorized_plans: authorizedPlans,
      invalid_plans: invalidPlans,
      unknown_orders: unknownOrders,
      evidence_orders: evidenceOrders,
      failed_runs: failedRuns,
      timed_out_runs: timedOutRuns,
      units: scopedUnits,
      workflows: [],
      environment: env ?? null,
      counts: {
        pending_plans: pendingPlans.length,
        authorized_plans: authorizedPlans.length,
        invalid_plans: invalidPlans.length,
        unknown_orders: unknownOrders.length,
        evidence_orders: evidenceOrders.length,
        failed_runs: failedRuns.length,
        timed_out_runs: timedOutRuns.length,
        units: scopedUnits.length,
        active_units: activeScopedUnits.length,
        active_unit_cash: cashSum,
        active_cash_units: cashUnits.length,
        active_workflows: 0,
        running_workflows: 0,
        ...options?.countsOverride,
      },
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
  renderApp();
  expect(await screen.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  for (const [label, value] of [
    ["计划金额", "1,000.00"],
    ["账户推算可用现金", "100,000.00"],
    ["单元可用现金", "60,060.00"],
  ]) {
    await waitFor(() => expect(screen.getByText(label).parentElement).toHaveTextContent(value));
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

  fireEvent.click(screen.getByRole("button", { name: /最近失效/ }));
  const toolbar = screen.getByRole("toolbar", { name: "队列分类筛选" });
  expect(toolbar.className).toContain("flex-wrap");
  expect(toolbar.parentElement?.className).toContain("flex-wrap");
  expect(toolbar.parentElement?.className).not.toContain("overflow-x-auto");
  expect(await screen.findByRole("button", { name: "显示全部" })).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("搜索待处理事项"), { target: { value: "浦发" } });
  fireEvent.click(await screen.findByRole("row", { name: /浦发银行.*SH600000.*固定计划已过期/ }));
  expect(await detail.findByRole("heading", { name: /浦发银行.*SH600000/ })).toBeInTheDocument();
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

    expect(window.location.hash).toContain("filter=invalid");
    renderPending();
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
  expect(link).toHaveAttribute("href", expect.stringContaining("#/execution/orders/original-order?from="));
  queue.unmount();

  vi.spyOn(api, "order").mockResolvedValue(ORIGINAL);
  vi.spyOn(api, "fills").mockResolvedValue(page([]));
  vi.spyOn(api, "evidence").mockResolvedValue(page([]));
  window.history.replaceState(null, "", link.getAttribute("href")!);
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
  expect(screen.getByRole("link", { name: /插件管理/ })).toHaveAttribute("href", "/#/plugins");

  const toolbar = within(screen.getByRole("toolbar", { name: "队列分类筛选" }));
  const firstRow = screen.getByRole("row", { name: /600000/ });
  fireEvent.keyDown(toolbar.getByRole("button", { name: /全部待办/ }), { key: "ArrowDown" });
  fireEvent.keyDown(window, { key: "ArrowDown", ctrlKey: true });
  expect(firstRow).toHaveAttribute("aria-current", "true");

  fireEvent.keyDown(window, { key: "ArrowDown" });
  const detail = within(await screen.findByRole("complementary"));
  expect(await detail.findByText(/原单可能已发送/)).toBeInTheDocument();

  const currentOrder = screen.getByRole("row", { name: /结果未知/ });
  const orderButton = within(currentOrder).getByRole("button", { name: /查看原单/ });
  act(() => orderButton.focus());
  fireEvent.keyDown(orderButton, { key: "ArrowUp" });
  const planButton = within(firstRow).getByRole("button", { name: /查看计划/ });
  expect(planButton).toHaveFocus();
  await waitFor(() => expect(firstRow).toHaveAttribute("aria-current", "true"));
  fireEvent.keyDown(planButton, { key: "ArrowDown" });
  expect(orderButton).toHaveFocus();
  await waitFor(() => expect(currentOrder).toHaveAttribute("aria-current", "true"));
  fireEvent.click(detail.getByRole("button", { name: "按原身份查询" }));
  await waitFor(() => expect(queryOrder).toHaveBeenCalledWith(expect.any(String), UNKNOWN_ORDER.order_id));
  expect(await detail.findByText(/最新查询结果：已收到终端回报 · 券商编号 9901/)).toBeInTheDocument();

  fireEvent.click(toolbar.getByRole("button", { name: /结果未知/ }));
  fireEvent.keyDown(toolbar.getByRole("button", { name: /结果未知/ }), { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("row", { name: /600000/ })).not.toBeInTheDocument());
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
      config: { name: "实盘一号", max_holdings: 2, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
      archived: false,
      cash: "10000",
      reserved_cash: "0",
      environment: "live",
      effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
      occupied_holding_quota: 0,
      blockers: [],
    },
    {
      unit_id: "u-sim",
      config: { name: "模拟一号", max_holdings: 2, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
      archived: false,
      cash: "20000",
      reserved_cash: "0",
      environment: "simulated",
      effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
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
  expect(detail.getAllByText(/10\.25/).length).toBeGreaterThanOrEqual(1);
  expect(detail.getAllByText(/5\.12/).length).toBeGreaterThanOrEqual(1);
  expect(await detail.findByText("账户推算可用现金")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("row", { name: /000001/ }));
  expect((await detail.findAllByText("模拟交易")).length).toBeGreaterThanOrEqual(1);
  expect(detail.getByRole("button", { name: "确认模拟卖出" })).toBeEnabled();
  expect(detail.getAllByText(/模拟一号/).length).toBeGreaterThanOrEqual(1);
  expect(detail.getAllByText(/12\.50/).length).toBeGreaterThanOrEqual(1);
  expect(detail.getAllByText(/6\.88/).length).toBeGreaterThanOrEqual(1);
  expect(detail.queryByText("账户推算可用现金")).not.toBeInTheDocument();
  expect(await detail.findByText(/虚拟单元可卖数量/)).toBeInTheDocument();
  expect(detail.getByText(/不调用真实终端或占用实盘账户/)).toBeInTheDocument();
});

it("盘中执行页支持全部/实盘/模拟筛选、使用后端全范围统计计数，并在无终端时正常查看与操作模拟计划", async () => {
  const liveBuy: Plan = {
    ...WAITING,
    plan_id: "plan-live-mix",
    position: { unit_id: "u-live", security: { market: "SH", code: "600519" } },
    side: "buy",
    limit_price: "100.00",
    shares: 100,
    estimated_fee: "5.10",
    status: "pending",
    reason: null,
    environment: "live",
  };
  const simBuy: Plan = {
    ...WAITING,
    plan_id: "plan-sim-mix",
    position: { unit_id: "u-sim", security: { market: "SZ", code: "000001" } },
    side: "buy",
    limit_price: "10.03",
    shares: 500,
    estimated_fee: "5.05",
    status: "pending",
    reason: null,
    cycle_id: "cycle-mix-01",
    environment: "simulated",
  };
  const units: Unit[] = [
    {
      unit_id: "u-live",
      config: { name: "实盘主仓", max_holdings: 2, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
      archived: false,
      cash: "50000.00",
      reserved_cash: "0.00",
      environment: "live",
      effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
      occupied_holding_quota: 0,
      blockers: [],
    },
    {
      unit_id: "u-sim",
      config: { name: "模拟策略仓", max_holdings: 2, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
      archived: false,
      cash: "120000.00",
      reserved_cash: "0.00",
      environment: "simulated",
      cycle_id: "cycle-mix-01",
      effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
      occupied_holding_quota: 0,
      blockers: [],
    },
  ];
  mockQueue([liveBuy, simBuy, EXPIRED], {
    units,
    status: [{ service: "terminal", state: "limited", reason: "未安装终端插件", checked_at: EXPIRED.deadline }],
    countsOverride: { invalid_plans: 18 },
  });
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "simulated",
    plan_amount: "5015.00",
    unit_available_cash: "120000.00",
    unit_sellable_shares: 0,
    remaining_holding_quota: 2,
    account_available_cash: null,
    account_sellable_shares: null,
    account_baseline: null,
    account_resource_issues: [],
  });

  renderPending();

  expect(await screen.findByRole("button", { name: /最近失效\s*18/ })).toBeInTheDocument();
  expect(screen.getByText("¥ 50,000.00")).toBeInTheDocument();

  const filterGroup = screen.getByRole("group", { name: "交易类型筛选" });
  fireEvent.click(within(filterGroup).getByRole("button", { name: "模拟" }));

  await waitFor(() =>
    expect(api.pending).toHaveBeenLastCalledWith({ environment: "simulated" }, expect.any(AbortSignal)),
  );
  await waitFor(() => expect(screen.queryByText("SH600519")).not.toBeInTheDocument());
  expect(screen.getAllByText(/SZ000001/).length).toBeGreaterThanOrEqual(1);
  expect(screen.getByText("¥ 120,000.00")).toBeInTheDocument();
  expect(screen.queryByText(/运行条件受限/)).not.toBeInTheDocument();

  const detail = within(await screen.findByRole("complementary"));
  const summary = detail.getByTestId("confirm-summary");
  expect(summary).toHaveTextContent("模拟买入");
  expect(summary).toHaveTextContent("模拟策略仓");
  expect(summary).toHaveTextContent("SZ000001");
  expect(summary).toHaveTextContent("10.03");
  expect(summary).toHaveTextContent("500");
  expect(summary).toHaveTextContent("5.05");
  expect(detail.getByRole("link", { name: /C-CYCL/i })).toHaveAttribute("href", expect.stringContaining("#/units/u-sim?from="));
});

it("选中计划后用 replace 写入 URL，不新增历史条目", async () => {
  const NEAR: Plan = { ...WAITING, plan_id: "near-plan", status: "pending", deadline: "2098-01-01T00:00:00+00:00" };
  mockQueue([NEAR]);
  window.location.hash = "#/pending";
  const before = window.history.length;
  renderPending();
  const detail = within(await screen.findByRole("complementary"));
  await detail.findByRole("button", { name: /确认(实盘|模拟)(买入|卖出)/ });
  fireEvent.click(screen.getByRole("button", { name: /查看计划/ }));
  await waitFor(() => expect(window.location.hash).toContain("#/pending/plans/near-plan"));
  expect(window.history.length).toBe(before);
});

it("确认后自动选中截止最早的下一个待确认计划", async () => {
  const FIRST: Plan = { ...WAITING, plan_id: "first-plan", status: "pending", deadline: "2098-01-01T00:00:00+00:00" };
  const SECOND: Plan = { ...WAITING, plan_id: "second-plan", status: "pending", deadline: "2098-06-01T00:00:00+00:00" };
  const THIRD: Plan = { ...WAITING, plan_id: "third-plan", status: "pending", deadline: "2098-03-01T00:00:00+00:00" };
  mockQueue([FIRST, SECOND, THIRD]);
  vi.spyOn(api, "confirmPlan").mockResolvedValue({ ...ORIGINAL, plan_id: FIRST.plan_id });
  renderPending();
  const detail = within(await screen.findByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: /确认(实盘|模拟)(买入|卖出)/ }));
  await waitFor(() => expect(window.location.hash).toContain("third-plan"));
});

it("需补证据原单在盘中执行页可直接滑出补录抽屉原地完成，无需跳去原单页", async () => {
  const needsEvidence: Order = {
    ...ORIGINAL,
    order_id: "ord-ev-1",
    plan_id: WAITING.plan_id,
    reconciliation: "needs_evidence",
    send_state: "terminal_received",
  };
  mockQueue([], { orders: [needsEvidence] });
  vi.spyOn(api, "plan").mockResolvedValue(WAITING);
  renderPending();

  const detail = within(await screen.findByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "补录券商证据" }));
  expect(await screen.findByRole("heading", { name: "补录券商证据" })).toBeInTheDocument();
});

it("计划详情展示原意图、目标与差额及多来源合并归属", async () => {
  const MERGED: Plan = {
    ...WAITING,
    plan_id: "merged-plan",
    status: "pending",
    action: "rebalance",
    side: "buy",
    shares: 200,
    current_shares: 1000,
    target_shares: 1200,
    delta_shares: 200,
    source_node_ids: ["n_buy", "n_rebal"],
    source_actions: ["buy", "rebalance"],
  };
  mockQueue([MERGED]);
  renderPending();

  const detail = within(await screen.findByRole("complementary"));
  expect(await detail.findByText("原意图")).toBeInTheDocument();
  expect(detail.getByText("调仓")).toBeInTheDocument();
  expect(detail.getByText("目标与差额")).toBeInTheDocument();
  expect(detail.getByText("1,000 → 1,200 股（+200）")).toBeInTheDocument();
  expect(detail.getByText("合并来源")).toBeInTheDocument();
  expect(detail.getByText("n_buy（买入）、n_rebal（调仓）")).toBeInTheDocument();
});

it("被替换失效的计划保留原价量、显示定价依据与失效原因并提供替代计划入口", async () => {
  const REPLACED: Plan = {
    ...WAITING,
    plan_id: "old-plan-1",
    status: "invalid",
    limit_price: "10.05",
    shares: 200,
    reason: "已被同来源新计划替换（买入 200 股 → 买入 400 股）",
    pricing_source_kind: "realtime",
    replaced_by_plan_id: "new-plan-2",
  };
  window.location.hash = "#/pending/plans/old-plan-1";
  mockQueue([REPLACED]);
  vi.mocked(api.plan).mockResolvedValue(REPLACED);
  renderApp();

  expect(await screen.findByText(/已被同来源新计划替换/)).toBeInTheDocument();
  expect(screen.getByText("10.05")).toBeInTheDocument();
  expect(screen.getByText("200")).toBeInTheDocument();
  expect(screen.getByText("实时盘口/行情")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /查看替代计划/ })).toBeInTheDocument();
});

it("单元切入只减不增后未发送买入计划展示风控失效原因且不可确认，卖出计划仍可确认", async () => {
  const INVALIDATED_BUY: Plan = {
    ...WAITING,
    plan_id: "risk-invalid-buy",
    side: "buy",
    status: "invalid",
    reason: "交易单元已切入只减不增模式，未发送买入计划已失效",
  };
  const PENDING_SELL: Plan = {
    ...WAITING,
    plan_id: "keep-pending-sell",
    side: "sell",
    action: "sell",
    status: "pending",
    reason: null,
  };
  mockQueue([INVALIDATED_BUY, PENDING_SELL]);
  renderPending();

  const detail = within(await screen.findByRole("complementary"));
  expect(await detail.findByRole("button", { name: "确认实盘卖出" })).toBeEnabled();

  fireEvent.click(screen.getByRole("button", { name: /最近失效/ }));
  fireEvent.click(await screen.findByRole("row", { name: /交易单元已切入只减不增模式/ }));
  expect(await detail.findByText("失效原因：交易单元已切入只减不增模式，未发送买入计划已失效")).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: /确认(实盘|模拟)买入/ })).not.toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
});

it("确认待处理买入计划遇到生效总仓位上限超限复核拦截时展示明确错误", async () => {
  const PENDING_BUY: Plan = {
    ...WAITING,
    plan_id: "cap-blocked-buy",
    side: "buy",
    status: "pending",
    reason: null,
  };
  mockQueue([PENDING_BUY]);
  vi.spyOn(api, "confirmPlan").mockRejectedValue(
    new ApiError(409, {
      code: "blocked",
      message: "超过单元生效总仓位上限（可增持预算 28000.00 元，本次需 40000.00 元）",
    }),
  );
  renderPending();

  const detail = within(await screen.findByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "确认实盘买入" }));
  expect(await detail.findByText(/超过单元生效总仓位上限（可增持预算 28000\.00 元，本次需 40000\.00 元）/)).toBeInTheDocument();
});
