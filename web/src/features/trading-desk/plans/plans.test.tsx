import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/shared/api/client";
import { api, type Order, type Plan, type ServiceStatus, type Unit } from "@/shared/api/resources";
import { PeekLink, QuickPeekProvider } from "@/shared/components/quick-peek";
import { toast } from "@/shared/ui/toast";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { renderApp, renderPage as render, startAt } from "@/test/router";

import { ExecutionPage } from "../execution/execution-page";
import { PlansPage } from "./plans-page";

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
  fee_rule: {
    commission_rate: "0",
    minimum_commission: "5",
    transfer_fee_rate: "0",
    stamp_tax_rate: "0",
    etf_commission_rate: "0",
    etf_minimum_commission: "5",
  },
  rule: {
    priority: 0,
    pricing: { mode: "value", value: { kind: "constant", value: 10, unit: "yuan" }, rank: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
    confirmation: "manual",
    shortage_policy: "best_effort",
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
  same_day_sellable: false,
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

startAt("/plans");

function renderPlans() {
  return render(
    <TooltipProvider>
      <PlansPage />
    </TooltipProvider>,
  );
}

function mockPlansQueue(
  plans: Plan[],
  options?: {
    orders?: Order[];
    status?: ServiceStatus[];
    units?: Unit[];
    countsOverride?: Partial<{
      pending_plans: number;
      authorized_plans: number;
      invalid_plans: number;
    }>;
  },
) {
  vi.spyOn(api, "pending").mockImplementation(async (q) => {
    const env = q?.environment;
    const matchEnv = <T extends { environment: "live" | "simulated" }>(arr: T[]) =>
      env ? arr.filter((x) => x.environment === env) : arr;
    const scopedPlans = matchEnv(plans);
    const scopedUnits = matchEnv(options?.units ?? []);
    const activeScopedUnits = scopedUnits.filter((u) => !u.archived);
    const pendingPlans = scopedPlans.filter((plan) => plan.status === "pending");
    const authorizedPlans = scopedPlans.filter((plan) => plan.status === "authorized");
    const invalidPlans = scopedPlans.filter((plan) => plan.status === "invalid");
    return {
      pending_plans: pendingPlans,
      authorized_plans: authorizedPlans,
      invalid_plans: invalidPlans,
      unknown_orders: [],
      evidence_orders: [],
      failed_runs: [],
      timed_out_runs: [],
      units: scopedUnits,
      workflows: [],
      environment: env ?? null,
      counts: {
        pending_plans: pendingPlans.length,
        authorized_plans: authorizedPlans.length,
        invalid_plans: invalidPlans.length,
        unknown_orders: 0,
        evidence_orders: 0,
        failed_runs: 0,
        timed_out_runs: 0,
        units: scopedUnits.length,
        active_units: activeScopedUnits.length,
        active_unit_cash: "0.00",
        active_cash_units: 0,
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
  vi.spyOn(api, "units").mockResolvedValue(page(options?.units ?? []));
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
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("从阻挡链接直接查看已离开队列的固定计划与可用资金", async () => {
  window.location.hash = "#/plans/expired-plan";
  mockPlansQueue([]);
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
  mockPlansQueue([WAITING]);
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
  renderPlans();
  expect(await screen.findByText(/现金证据不可用/)).toBeInTheDocument();
  expect(screen.getByText(/基准实测/)).toBeInTheDocument();
  expect(screen.getByText(/活动覆盖.*2020-11-29.*2020-11-30/)).toBeInTheDocument();
});

it("等待账户证据和最近失效计划均可从紧凑筛选条切换查阅，但不能确认", async () => {
  mockPlansQueue([WAITING, EXPIRED]);

  renderPlans();

  const detail = within(await screen.findByRole("complementary"));
  expect(await detail.findByText(/等待有效账户证据，不能重复确认/)).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: /确认(实盘|模拟)(买入|卖出)/ })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /最近失效/ }));
  const toolbar = screen.getByRole("toolbar", { name: "计划状态筛选" });
  expect(toolbar.className).toContain("flex-wrap");
  expect(toolbar.parentElement?.className).toContain("flex-wrap");
  expect(toolbar.parentElement?.className).not.toContain("overflow-x-auto");
  expect(await screen.findByRole("button", { name: "显示全部" })).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("搜索交易计划"), { target: { value: "浦发" } });
  fireEvent.click(await screen.findByRole("row", { name: /浦发银行.*SH600000.*固定计划已过期/ }));
  expect(await detail.findByRole("heading", { name: /浦发银行.*SH600000/ })).toBeInTheDocument();
  expect(await detail.findByText("失效原因：固定计划已过期")).toBeInTheDocument();
  expect(detail.queryByRole("button", { name: /确认(实盘|模拟)(买入|卖出)/ })).not.toBeInTheDocument();
  expect(detail.queryByRole("button", { name: "取消计划" })).not.toBeInTheDocument();
});

it("失效计划不计入待处理队列，空队列保持清爽无多余面板", async () => {
  mockPlansQueue([EXPIRED]);

  renderPlans();

  expect(await screen.findByText("当前没有待确认的交易计划")).toBeInTheDocument();
  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /最近失效/ }));
  expect(await screen.findByRole("row", { name: /固定计划已过期/ })).toBeInTheDocument();
});

it.each(["pending", "authorized"] as const)(
  "取消 %s 计划经非阻塞确认弹窗后在最近失效视图与详情中保留原因",
  async (status) => {
    const plans: Plan[] = [{ ...WAITING, status }];
    mockPlansQueue(plans);
    const cancel = vi.spyOn(api, "cancelPlan").mockImplementation(async () => {
      plans[0] = { ...plans[0], status: "invalid", reason: "用户已取消计划" };
      return plans[0];
    });
    const queue = renderPlans();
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
    renderPlans();
    expect(await screen.findByRole("row", { name: /用户已取消计划/ })).toBeInTheDocument();
  },
);

it("发送胜出时显示原单状态并定位到对应委托，即使它不在列表当前页", async () => {
  mockPlansQueue([WAITING]);
  vi.spyOn(api, "cancelPlan").mockRejectedValue(
    new ApiError(409, { code: "blocked", message: "已生成原单，请继续核对或申请撤单", order: ORIGINAL }),
  );
  const queue = renderPlans();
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
  expect(screen.getByRole("button", { name: "查询终端" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "撤单" })).toBeDisabled();
  expect(screen.getAllByText("撤单中").length).toBeGreaterThanOrEqual(1);
});

it("支持键盘上下键切换计划、全部/实盘/模拟环境筛选以及确认后自动递进下一笔最紧计划", async () => {
  const FIRST: Plan = {
    ...WAITING,
    plan_id: "first-plan",
    status: "pending",
    reason: null,
    environment: "live",
    deadline: "2098-01-01T00:00:00+00:00",
  };
  const SECOND: Plan = {
    ...WAITING,
    plan_id: "second-plan",
    position: { unit_id: "u-sim", security: { market: "SZ", code: "000001" } },
    side: "sell",
    limit_price: "12.50",
    shares: 300,
    estimated_fee: "6.88",
    status: "pending",
    reason: null,
    environment: "simulated",
    deadline: "2098-06-01T00:00:00+00:00",
  };
  const THIRD: Plan = {
    ...WAITING,
    plan_id: "third-plan",
    position: { unit_id: "u1", security: { market: "SH", code: "600519" } },
    status: "pending",
    reason: null,
    environment: "live",
    deadline: "2098-03-01T00:00:00+00:00",
  };
  const units: Unit[] = [
    {
      unit_id: "u1",
      config: { name: "实盘主仓", max_holdings: 2, max_single_position_pct: null, base_position_limit_pct: "1" },
      archived: false,
      cash: "50000.00",
      reserved_cash: "0.00",
      environment: "live",
      submission_paused: false,
      occupied_holding_quota: 0,
      blockers: [],
    },
    {
      unit_id: "u-sim",
      config: { name: "模拟策略仓", max_holdings: 2, max_single_position_pct: null, base_position_limit_pct: "1" },
      archived: false,
      cash: "120000.00",
      reserved_cash: "0.00",
      environment: "simulated",
      submission_paused: false,
      occupied_holding_quota: 1,
      blockers: [],
    },
  ];
  mockPlansQueue([FIRST, SECOND, THIRD], {
    units,
    status: [{ service: "terminal", state: "limited", reason: "终端未连接", checked_at: EXPIRED.deadline }],
  });
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "live",
    plan_amount: "1000",
    unit_available_cash: "50000",
    unit_sellable_shares: 300,
    remaining_holding_quota: 2,
    account_available_cash: "80000",
    account_sellable_shares: 0,
    account_baseline: BASIS,
    account_resource_issues: [],
  });
  vi.spyOn(api, "confirmPlan").mockResolvedValue({ ...ORIGINAL, plan_id: FIRST.plan_id });

  window.location.hash = "#/plans";
  renderPlans();

  expect(await screen.findByText(/1 项运行条件受限/)).toBeInTheDocument();
  const firstRow = screen.getByRole("row", { name: /600000/ });
  const thirdRow = screen.getByRole("row", { name: /600519/ });
  const firstBtn = within(firstRow).getByRole("button", { name: /查看计划/ });
  act(() => firstBtn.focus());
  fireEvent.keyDown(firstBtn, { key: "ArrowDown" });
  await waitFor(() => expect(thirdRow).toHaveAttribute("aria-current", "true"));
  fireEvent.keyDown(within(thirdRow).getByRole("button", { name: /查看计划/ }), { key: "ArrowUp" });
  await waitFor(() => expect(firstRow).toHaveAttribute("aria-current", "true"));

  const detail = within(await screen.findByRole("complementary"));
  fireEvent.click(await detail.findByRole("button", { name: "确认实盘买入" }));
  await waitFor(() => expect(window.location.hash).toContain("#/plans/third-plan"));

  const filterGroup = screen.getByRole("group", { name: "交易类型筛选" });
  fireEvent.click(within(filterGroup).getByRole("button", { name: "模拟" }));
  await waitFor(() =>
    expect(api.pending).toHaveBeenLastCalledWith({ environment: "simulated" }, expect.any(AbortSignal)),
  );
  expect(screen.queryByText(/运行条件受限/)).not.toBeInTheDocument();
  expect(await detail.findByRole("button", { name: "确认模拟卖出" })).toBeEnabled();
});

it("全局速览抽屉支持在任意页面原地确认或取消待确认计划，无需跳页", async () => {
  const pendingPlan: Plan = {
    ...WAITING,
    plan_id: "peek-plan-1",
    status: "pending",
    reason: null,
    environment: "simulated",
    side: "buy",
    limit_price: "15.80",
    shares: 200,
    estimated_fee: "5.00",
  };
  const simUnit: Unit = {
    unit_id: "u1",
    config: { name: "模拟快测仓", max_holdings: 3, max_single_position_pct: null, base_position_limit_pct: "1" },
    archived: false,
    cash: "100000.00",
    reserved_cash: "0.00",
    environment: "simulated",
    submission_paused: false,
    occupied_holding_quota: 0,
    blockers: [],
  };
  vi.spyOn(api, "plan").mockResolvedValue(pendingPlan);
  vi.spyOn(api, "unit").mockResolvedValue(simUnit);
  vi.spyOn(api, "batch").mockResolvedValue({
    batch_id: "batch",
    workflow_id: "wf",
    run_id: "run-1",
    intents: [],
    plan_seconds: 60,
  });
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "simulated",
    plan_amount: "3160.00",
    unit_available_cash: "100000.00",
    unit_sellable_shares: 0,
    remaining_holding_quota: 3,
    account_available_cash: null,
    account_sellable_shares: null,
    account_baseline: null,
    account_resource_issues: [],
  });
  const confirmSpy = vi.spyOn(api, "confirmPlan").mockResolvedValue({
    ...ORIGINAL,
    order_id: "ord-from-peek",
    plan_id: pendingPlan.plan_id,
    environment: "simulated",
  });

  render(
    <TooltipProvider>
      <QuickPeekProvider>
        <PeekLink target={{ kind: "plan", id: pendingPlan.plan_id }}>打开计划速览</PeekLink>
      </QuickPeekProvider>
    </TooltipProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: "打开计划速览" }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(await drawer.findByText("模拟快测仓")).toBeInTheDocument();
  expect(await drawer.findByText("3,160.00 元")).toBeInTheDocument();

  const confirmBtn = await drawer.findByRole("button", { name: "确认模拟买入" });
  fireEvent.click(confirmBtn);
  await waitFor(() => expect(confirmSpy).toHaveBeenCalledWith(pendingPlan.plan_id));
  expect((await drawer.findAllByText(/O-ORD-/)).length).toBeGreaterThanOrEqual(1);
});

it("计划详情展示非默认优先级、原意图、目标与差额及多来源合并归属，被替换失效计划提供替代计划入口", async () => {
  const MERGED: Plan = {
    ...WAITING,
    plan_id: "merged-plan",
    status: "pending",
    reason: null,
    action: "rebalance",
    side: "buy",
    shares: 200,
    current_shares: 1000,
    target_shares: 1200,
    delta_shares: 200,
    rule: { ...WAITING.rule, priority: 2 },
    source_node_ids: ["n_buy", "n_rebal"],
    source_actions: ["buy", "rebalance"],
  };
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
  mockPlansQueue([MERGED, REPLACED]);
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "live",
    plan_amount: "2000",
    unit_available_cash: "50000",
    unit_sellable_shares: 0,
    remaining_holding_quota: 2,
    account_available_cash: "80000",
    account_sellable_shares: 0,
    account_baseline: BASIS,
    account_resource_issues: [],
  });

  renderPlans();
  const detail = within(await screen.findByRole("complementary"));
  const priorityLabel = await detail.findByText("优先级");
  expect(priorityLabel.nextElementSibling).toHaveTextContent("2");
  expect(detail.getByText("调仓")).toBeInTheDocument();
  expect(detail.getByText("1,000 → 1,200 股（+200）")).toBeInTheDocument();
  expect(detail.getByText("n_buy（买入）、n_rebal（调仓）")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /最近失效/ }));
  fireEvent.click(await screen.findByRole("row", { name: /已被同来源新计划替换/ }));
  expect(await detail.findByRole("link", { name: /查看替代计划/ })).toHaveAttribute(
    "href",
    expect.stringContaining("#/plans/new-plan-2"),
  );
});

it("待确认交易计划与快速预览按品种将场内 ETF 限价固定展示为三位小数，普通股与费用保持两位小数", async () => {
  const ETF_PLAN: Plan = {
    ...WAITING,
    plan_id: "etf-plan-1",
    status: "pending",
    reason: null,
    position: { unit_id: "u1", security: { market: "SH", code: "510300", name: "沪深300ETF" } },
    limit_price: "1.23",
    shares: 1000,
    estimated_fee: "5",
    deadline: "2098-01-01T00:00:00+00:00",
  };
  const STOCK_PLAN: Plan = {
    ...WAITING,
    plan_id: "stock-plan-1",
    status: "pending",
    reason: null,
    position: { unit_id: "u1", security: { market: "SZ", code: "000001", name: "平安银行" } },
    limit_price: "12.300",
    shares: 100,
    estimated_fee: "5.00",
    deadline: "2099-01-01T00:00:00+00:00",
  };
  mockPlansQueue([ETF_PLAN, STOCK_PLAN]);
  vi.spyOn(api, "plan").mockResolvedValue(ETF_PLAN);
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "live",
    plan_amount: "1230.00",
    unit_available_cash: "50000.00",
    unit_sellable_shares: 0,
    remaining_holding_quota: 2,
    account_available_cash: "80000.00",
    account_sellable_shares: 0,
    account_baseline: BASIS,
    account_resource_issues: [],
  });

  const view = renderPlans();
  const etfRow = await screen.findByRole("row", { name: /沪深300ETF/ });
  expect(etfRow).toHaveTextContent("限价 1.230");
  expect(etfRow).toHaveTextContent("5.00 元");
  const stockRow = screen.getByRole("row", { name: /平安银行/ });
  expect(stockRow).toHaveTextContent("限价 12.30");
  expect(stockRow).not.toHaveTextContent("12.300");

  const detail = within(await screen.findByRole("complementary"));
  expect(await detail.findByText("1.230")).toBeInTheDocument();
  expect(detail.getByTestId("confirm-summary")).toHaveTextContent("限价 1.230 元");
  expect(detail.getByTestId("confirm-summary")).toHaveTextContent("预估费用 5.00 元");
  view.unmount();

  render(
    <TooltipProvider>
      <QuickPeekProvider>
        <PeekLink target={{ kind: "plan", id: ETF_PLAN.plan_id }}>速览 ETF 计划</PeekLink>
      </QuickPeekProvider>
    </TooltipProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "速览 ETF 计划" }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(await drawer.findByText("1.230 元/股")).toBeInTheDocument();
  expect(drawer.getByText(/限价 1\.230 元/)).toBeInTheDocument();
  expect(drawer.getByText("5.00 元")).toBeInTheDocument();
});

it("窄窗 1023px 下支持路由选中打开抽屉，宽转窄保持已选计划详情抽屉打开，首列吸左不透底", async () => {
  let isCompact = true;
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const matchMediaSpy = vi.fn((query: string) => ({
    get matches() {
      return query === "(max-width: 1023px)" ? isCompact : false;
    },
    media: query,
    onchange: null,
    addEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.add(listener);
    },
    removeEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.delete(listener);
    },
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
  vi.stubGlobal("matchMedia", matchMediaSpy);

  const pendingPlan: Plan = {
    ...WAITING,
    plan_id: "compact-plan-1",
    status: "pending",
    reason: null,
    position: { unit_id: "u1", security: { market: "SH", code: "600000", name: "浦发银行" } },
  };
  mockPlansQueue([pendingPlan]);
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "live",
    plan_amount: "1000.00",
    unit_available_cash: "50000.00",
    unit_sellable_shares: 0,
    remaining_holding_quota: 2,
    account_available_cash: "80000.00",
    account_sellable_shares: 0,
    account_baseline: BASIS,
    account_resource_issues: [],
  });

  window.location.hash = "#/plans/compact-plan-1";
  const narrowView = renderPlans();

  const narrowDrawer = within(await screen.findByRole("dialog"));
  expect(matchMediaSpy).toHaveBeenCalledWith("(max-width: 1023px)");
  expect(await narrowDrawer.findByRole("heading", { name: /浦发银行/ })).toBeInTheDocument();
  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  narrowView.unmount();

  isCompact = false;
  window.location.hash = "#/plans";
  renderPlans();

  const planIdHeader = await screen.findByRole("columnheader", { name: "计划号" });
  expect(planIdHeader).toHaveClass("sticky", "left-0", "z-20", "bg-inset");
  const rowFirstCell = screen.getByRole("row", { name: /浦发银行/ }).querySelector("td")!;
  expect(rowFirstCell).toHaveClass("sticky", "left-0", "z-10", "bg-muted");

  const docked = within(await screen.findByRole("complementary"));
  expect(await docked.findByRole("heading", { name: /浦发银行/ })).toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("row", { name: /浦发银行/ }));
  await waitFor(() => expect(window.location.hash).toContain("#/plans/compact-plan-1"));

  act(() => {
    isCompact = true;
    for (const listener of listeners) {
      listener({ matches: true, media: "(max-width: 1023px)" } as MediaQueryListEvent);
    }
  });

  const transitionedDrawer = within(await screen.findByRole("dialog"));
  expect(await transitionedDrawer.findByRole("heading", { name: /浦发银行/ })).toBeInTheDocument();
  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
});
