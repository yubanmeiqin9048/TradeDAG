import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { App } from "@/App";
import {
  api,
  type Order,
  type PendingOverview,
  type Plan,
  type Run,
  type ServiceStatus,
  type WorkbenchOverview,
  type Workflow,
} from "@/api/resources";
import { toast } from "@/components/ui/toast";
import { resetEnvironmentFilter } from "@/hooks/use-environment-filter";

const NOW = "2026-11-20T02:05:00+00:00";

const HEALTHY_STATUS: ServiceStatus[] = [
  { service: "sources", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "market", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "terminal", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "calendar", state: "open", reason: null, checked_at: NOW, plugin_state: null },
  { service: "scheduler", state: "idle", reason: null, checked_at: NOW, plugin_state: null },
  { service: "reconciliation", state: "available", reason: null, checked_at: NOW, plugin_state: null },
];

const MIXED_OVERVIEW: WorkbenchOverview = {
  live_account: {
    connected: true,
    terminal_state: "available",
    status_reason: null,
    total_asset: "110695.00",
    total_asset_reason: null,
    available_cash: "94995.00",
    available_cash_reason: null,
    market_value: "15700.00",
    market_value_reason: null,
    daily_pnl: "695.00",
    daily_pnl_reason: null,
    snapshot_received_at: NOW,
    covered_through: "2026-11-20",
  },
  counts: {
    running_workflows: 2,
    active_workflows: 3,
    pending_plans: 3,
    open_orders: 4,
    anomalies: 5,
    unknown_orders: 1,
    evidence_orders: 2,
    failed_runs: 1,
    timed_out_runs: 1,
  },
  units: [
    {
      unit_id: "u-live-1",
      name: "实盘主仓",
      environment: "live",
      archived: false,
      cash: "54995.00",
      reserved_cash: "0.00",
      available_cash: "54995.00",
      position_count: 2,
      market_value: "15700.00",
      total_asset: "70695.00",
      realized_pnl: "0.00",
      unrealized_pnl: "690.00",
      pnl: "690.00",
      valuation_reason: null,
      occupied_holding_quota: 2,
      max_holdings: 3,
      has_blockers: false,
      submission_paused: false,
    },
    {
      unit_id: "u-sim-1",
      name: "模拟策略A",
      environment: "simulated",
      archived: false,
      cash: "94994.90",
      reserved_cash: "10000.00",
      available_cash: "84994.90",
      position_count: 1,
      market_value: "5200.00",
      total_asset: "100194.90",
      realized_pnl: "0.00",
      unrealized_pnl: "194.90",
      pnl: "194.90",
      valuation_reason: null,
      occupied_holding_quota: 1,
      max_holdings: 2,
      has_blockers: false,
      submission_paused: false,
    },
  ],
  units_total: 2,
  recent_fills: [
    {
      fill_id: "fill-sim-1",
      order_id: "ord-sim-1",
      plan_id: "plan-sim-1",
      unit_id: "u-sim-1",
      unit_name: "模拟策略A",
      environment: "simulated",
      security: { market: "SZ", code: "000001" },
      side: "buy",
      price: "10.00",
      shares: 500,
      amount: "5000.00",
      fee: "5.10",
      trading_date: "2026-11-20",
      filled_at: NOW,
    },
    {
      fill_id: "fill-live-1",
      order_id: "ord-live-1",
      plan_id: "plan-live-1",
      unit_id: "u-live-1",
      unit_name: "实盘主仓",
      environment: "live",
      security: { market: "SH", code: "600519" },
      side: "sell",
      price: "1500.00",
      shares: 100,
      amount: "150000.00",
      fee: "114.00",
      trading_date: "2026-11-20",
      filled_at: null,
    },
  ],
  fills_total: 12,
  environment: null,
  refreshed_at: NOW,
};

const DISCONNECTED_SIM_ONLY: WorkbenchOverview = {
  live_account: {
    connected: false,
    terminal_state: "limited",
    status_reason: "未启用终端插件，实盘账户未连接",
    total_asset: null,
    total_asset_reason: "未启用终端插件，实盘账户未连接",
    available_cash: null,
    available_cash_reason: "未启用终端插件，实盘账户未连接",
    market_value: null,
    market_value_reason: "未启用终端插件，实盘账户未连接",
    daily_pnl: null,
    daily_pnl_reason: "未启用终端插件，实盘账户未连接",
    snapshot_received_at: null,
    covered_through: null,
  },
  counts: {
    running_workflows: 1,
    active_workflows: 1,
    pending_plans: 0,
    open_orders: 1,
    anomalies: 0,
    unknown_orders: 0,
    evidence_orders: 0,
    failed_runs: 0,
    timed_out_runs: 0,
  },
  units: [
    {
      unit_id: "u-sim-only",
      name: "纯模拟单元",
      environment: "simulated",
      archived: false,
      cash: "120000.00",
      reserved_cash: "0.00",
      available_cash: "120000.00",
      position_count: 1,
      market_value: null,
      total_asset: null,
      realized_pnl: "300.00",
      unrealized_pnl: null,
      pnl: null,
      valuation_reason: "部分持仓缺少有效现价",
      occupied_holding_quota: 1,
      max_holdings: 3,
      has_blockers: false,
      submission_paused: false,
    },
  ],
  units_total: 1,
  recent_fills: [MIXED_OVERVIEW.recent_fills[0]],
  fills_total: 1,
  environment: null,
  refreshed_at: NOW,
};

const EMPTY_OVERVIEW: WorkbenchOverview = {
  live_account: DISCONNECTED_SIM_ONLY.live_account,
  counts: {
    running_workflows: 0,
    active_workflows: 0,
    pending_plans: 0,
    open_orders: 0,
    anomalies: 0,
    unknown_orders: 0,
    evidence_orders: 0,
    failed_runs: 0,
    timed_out_runs: 0,
  },
  units: [],
  units_total: 0,
  recent_fills: [],
  fills_total: 0,
  environment: null,
  refreshed_at: NOW,
};

afterEach(() => {
  cleanup();
  toast.clear();
  window.location.hash = "";
  resetEnvironmentFilter();
  vi.restoreAllMocks();
});

it("默认入口落入总览首页，展示实盘四指标、全范围四统计、可筛选交易单元表与最近成交", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 3, refreshed_at: NOW });
  const overviewSpy = vi.spyOn(api, "overview").mockImplementation(async (q) => {
    const env = q?.environment ?? null;
    const units = env ? MIXED_OVERVIEW.units.filter((u) => u.environment === env) : MIXED_OVERVIEW.units;
    return { ...MIXED_OVERVIEW, units, units_total: units.length, environment: env };
  });

  render(<App />);

  // 顶栏标题为「总览」且导航高亮总览。
  expect(await screen.findByRole("heading", { name: "总览" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "总览" })).toHaveAttribute("aria-current", "page");

  // 1. 实盘四项指标只展示真实账户数值。
  const liveSection = await screen.findByRole("region", { name: "实盘账户资产" });
  expect(within(liveSection).getByText("110,695.00")).toBeInTheDocument();
  expect(within(liveSection).getByText("94,995.00")).toBeInTheDocument();
  expect(within(liveSection).getByText("15,700.00")).toBeInTheDocument();
  expect(within(liveSection).getByText("+695.00")).toBeInTheDocument();

  // 2. 四项全范围工作状态统计及链接。
  const workSection = screen.getByRole("region", { name: "工作状态统计" });
  expect(within(workSection).getByRole("link", { name: /运行中工作流.*2/ })).toHaveAttribute(
    "href",
    "#/workflows?status=running",
  );
  expect(within(workSection).getByRole("link", { name: /待确认计划.*3/ })).toHaveAttribute(
    "href",
    "#/pending?env=all&filter=pending",
  );
  expect(within(workSection).getByRole("link", { name: /未完成委托.*4/ })).toHaveAttribute(
    "href",
    "#/execution?env=all&open=true",
  );
  expect(within(workSection).getByRole("link", { name: /异常事项.*5/ })).toHaveAttribute(
    "href",
    "#/pending?env=all&filter=attention",
  );

  // 3. 交易单元表展示名称、类型、总资产、可用资金、持仓数和盈亏，并支持全部/实盘/模拟筛选。
  const unitsSection = screen.getByRole("region", { name: "交易单元表现" });
  expect(within(unitsSection).getByText("实盘主仓")).toBeInTheDocument();
  expect(within(unitsSection).getByText("模拟策略A")).toBeInTheDocument();
  expect(within(unitsSection).getByText("70,695.00")).toBeInTheDocument();
  expect(within(unitsSection).getByText("100,194.90")).toBeInTheDocument();
  expect(within(unitsSection).getByText("+690.00")).toBeInTheDocument();
  expect(within(unitsSection).getByText("+194.90")).toBeInTheDocument();

  const filterGroup = within(unitsSection).getByRole("group", { name: "交易类型筛选" });
  fireEvent.click(within(filterGroup).getByRole("button", { name: "模拟" }));
  await waitFor(() => expect(overviewSpy).toHaveBeenLastCalledWith({ environment: "simulated" }, expect.any(AbortSignal)));
  expect(within(unitsSection).queryByText("实盘主仓")).not.toBeInTheDocument();
  expect(within(unitsSection).getByText("模拟策略A")).toBeInTheDocument();

  fireEvent.click(within(filterGroup).getByRole("button", { name: "实盘" }));
  await waitFor(() => expect(overviewSpy).toHaveBeenLastCalledWith({ environment: "live" }, expect.any(AbortSignal)));
  expect(within(unitsSection).getByText("实盘主仓")).toBeInTheDocument();
  expect(within(unitsSection).queryByText("模拟策略A")).not.toBeInTheDocument();

  // 4. 最近成交展示时间、单元、证券、方向、价格、数量、类型标识与「查看全部」链接。
  const fillsSection = screen.getByRole("region", { name: "最近成交" });
  expect(within(fillsSection).getByRole("link", { name: /查看全部/ })).toHaveAttribute("href", "#/fills");
  expect(within(fillsSection).getByText("SZ000001")).toBeInTheDocument();
  expect(within(fillsSection).getByText("SH600519")).toBeInTheDocument();
  expect(within(fillsSection).getByText("1,500.00")).toBeInTheDocument();
  expect(within(fillsSection).getByText("500")).toBeInTheDocument();
});

it("未连接终端或行情缺失时明确提示未连接/未知而非 0，仍可查看虚拟单元与模拟成交", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue([
    { service: "terminal", state: "limited", reason: "未启用终端插件", checked_at: null, plugin_state: "unselected" },
  ]);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(DISCONNECTED_SIM_ONLY);

  render(<App />);

  const liveSection = await screen.findByRole("region", { name: "实盘账户资产" });
  expect(within(liveSection).getAllByText(/未连接/).length).toBeGreaterThan(0);
  // 绝不能把未知实盘指标渲染成 0 或 0.00。
  expect(within(liveSection).queryByText("0.00")).not.toBeInTheDocument();
  expect(within(liveSection).queryByText(/^0$/)).not.toBeInTheDocument();
  expect(within(liveSection).getAllByText("—")).toHaveLength(4);

  // 虚拟单元与模拟成交仍正常展示；缺少现价的虚拟单元总资产与盈亏明确提示未知而非 0.00。
  const unitsSection = screen.getByRole("region", { name: "交易单元表现" });
  expect(within(unitsSection).getByText("纯模拟单元")).toBeInTheDocument();
  expect(within(unitsSection).getByText("120,000.00")).toBeInTheDocument();
  expect(within(unitsSection).queryByText("0.00")).not.toBeInTheDocument();
  expect(within(unitsSection).getAllByText(/未知/).length).toBeGreaterThanOrEqual(2);

  const fillsSection = screen.getByRole("region", { name: "最近成交" });
  expect(within(fillsSection).getByText("SZ000001")).toBeInTheDocument();
});

it("空数据初始态给出清晰的单元与成交空态引导，计数全为 0 且实盘明确未连接", async () => {
  window.location.hash = "#/overview";
  vi.spyOn(api, "status").mockResolvedValue([]);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(EMPTY_OVERVIEW);

  render(<App />);

  expect(await screen.findByText("暂无活跃交易单元")).toBeInTheDocument();
  expect(screen.getByText("暂无成交记录")).toBeInTheDocument();
  const liveSection = screen.getByRole("region", { name: "实盘账户资产" });
  expect(within(liveSection).getAllByText("—")).toHaveLength(4);
});

it("点击总览统计卡与查看全部可直达对应业务页并自动选中核对范围", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(MIXED_OVERVIEW);

  const pendingPlan: Plan = {
    plan_id: "plan-p1",
    batch_id: "batch-1",
    intent_ids: ["intent-1"],
    main_node_id: "buy",
    position: { unit_id: "u-live-1", security: { market: "SZ", code: "000001" } },
    side: "buy",
    shares: 100,
    limit_price: "10.00",
    estimated_fee: "5.00",
    fee_rule: {
      commission_rate: "0.00025",
      minimum_commission: "5",
      transfer_fee_rate: "0.00001",
      stamp_tax_rate: "0.0005",
    },
    input_ids: ["input-1"],
    generated_at: NOW,
    deadline: "2099-01-01T00:00:00+00:00",
    rule: {
      priority: 1,
      pricing: { mode: "fixed", price: "10.00", offset_pct: "0" },
      confirmation: "manual",
      opening_auction: false,
      pre_submit: false,
      closing_auction: false,
    },
    status: "pending",
    reason: null,
    environment: "live",
    cycle_id: null,
  };
  const unknownOrder: Order = {
    order_id: "ord-u1",
    plan_id: "plan-u1",
    external_order_id: "EXT-1",
    send_state: "possibly_sent",
    acceptance: "unknown",
    termination: "unknown",
    cancel_state: "none",
    reconciliation: "tracking",
    filled_shares: 0,
    filled_amount: "0",
    calculated_fee: "0",
    environment: "live",
  };
  const failedRun: Run = {
    run_id: "run-f1",
    workflow_id: "wf-1",
    revision_id: "rev-1",
    entry_id: "entry",
    node_ids: ["src"],
    run_seconds: 60,
    result_seconds: 60,
    plan_seconds: 120,
    trigger_id: "trig-1",
    status: "failed",
    started_at: new Date().toISOString(),
    deadline: new Date().toISOString(),
    ended_at: new Date().toISOString(),
  };
  const pendingPayload: PendingOverview = {
    pending_plans: [pendingPlan],
    authorized_plans: [],
    invalid_plans: [],
    unknown_orders: [unknownOrder],
    evidence_orders: [],
    failed_runs: [failedRun],
    timed_out_runs: [],
    recent_runs: [failedRun],
    units: [],
    workflows: [],
    counts: {
      pending_plans: 1,
      authorized_plans: 0,
      invalid_plans: 0,
      unknown_orders: 1,
      evidence_orders: 0,
      failed_runs: 1,
      timed_out_runs: 0,
      units: 0,
      active_units: 0,
      active_unit_cash: "0",
      active_cash_units: 0,
      active_workflows: 3,
      running_workflows: 2,
    },
    environment: null,
    refreshed_at: NOW,
  };

  vi.spyOn(api, "pending").mockResolvedValue(pendingPayload);
  const ordersSpy = vi.spyOn(api, "orders").mockResolvedValue({ items: [unknownOrder], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "order").mockResolvedValue(unknownOrder);
  vi.spyOn(api, "plan").mockResolvedValue(pendingPlan);
  vi.spyOn(api, "planResources").mockResolvedValue({
    environment: "live",
    plan_amount: "1000.00",
    unit_available_cash: "54995.00",
    unit_sellable_shares: 0,
    remaining_holding_quota: 1,
    account_baseline: null,
    account_resource_issues: [],
    account_available_cash: "94995.00",
    account_sellable_shares: 0,
  });
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 4,
    tracking: 2,
    needs_evidence: 2,
    reconciled: 0,
    possibly_sent: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "fillsList").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "evidence").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "fills").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "units").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  const workflows: Workflow[] = [
    {
      workflow_id: "wf-run",
      name: "运行策略A",
      revision_id: "rev-1",
      paused: false,
      archived: false,
      live_authorized: false,
      simulated_authorized: true,
      entry_count: 2,
      live_authorized_entries: 1,
      simulated_authorized_entries: 2,
    },
    {
      workflow_id: "wf-pause",
      name: "已暂停策略B",
      revision_id: "rev-2",
      paused: true,
      archived: false,
      live_authorized: false,
      simulated_authorized: false,
      entry_count: 1,
      live_authorized_entries: 0,
      simulated_authorized_entries: 0,
    },
  ];
  vi.spyOn(api, "workflows").mockResolvedValue({ items: workflows, total: 2, refreshed_at: NOW });
  vi.spyOn(api, "nodeTypes").mockResolvedValue([]);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "workflowRuns").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "entries").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revision").mockResolvedValue({
    revision_id: "rev-1",
    workflow_id: "wf-run",
    graph: { nodes: [], edges: [] },
  });

  render(<App />);
  await screen.findByRole("region", { name: "工作状态统计" });

  // 1. 点击「待确认计划」-> 进入盘中执行页并自动选中「待确认」筛选。
  fireEvent.click(screen.getByRole("link", { name: /待确认计划/ }));
  expect(await screen.findByRole("button", { name: /待确认.*1/ })).toHaveAttribute("aria-pressed", "true");

  // 2. 返回总览，点击「未完成委托」-> 进入原单页并自动选中「未完成」筛选（open_only: true）。
  fireEvent.click(screen.getByRole("link", { name: "总览" }));
  fireEvent.click(await screen.findByRole("link", { name: /未完成委托/ }));
  await waitFor(() =>
    expect(ordersSpy).toHaveBeenCalledWith(expect.objectContaining({ open_only: true }), expect.any(AbortSignal)),
  );
  expect(await screen.findByRole("tab", { name: /4\s*未完成/ })).toHaveAttribute("aria-selected", "true");

  // 3. 返回总览，点击「异常事项」-> 进入盘中执行页并自动选中「异常事项」筛选（显示未知原单与失败轮次）。
  fireEvent.click(screen.getByRole("link", { name: "总览" }));
  fireEvent.click(await screen.findByRole("link", { name: /异常事项/ }));
  expect(await screen.findByRole("button", { name: /异常事项.*2/ })).toHaveAttribute("aria-pressed", "true");

  // 4. 返回总览，点击「运行中工作流」-> 进入工作流页且仅展示运行中工作流范围（过滤掉已暂停策略B）。
  fireEvent.click(screen.getByRole("link", { name: "总览" }));
  fireEvent.click(await screen.findByRole("link", { name: /运行中工作流/ }));
  expect(await screen.findByText("仅看运行中（1）")).toBeInTheDocument();
  expect(screen.getByText("运行策略A")).toBeInTheDocument();

  // 5. 返回总览，点击「查看全部」-> 进入成交记录页。
  fireEvent.click(screen.getByRole("link", { name: "总览" }));
  fireEvent.click(await screen.findByRole("link", { name: /查看全部/ }));
  expect(await screen.findByRole("heading", { name: /成交记录/ })).toBeInTheDocument();
});

it("总览首页展示工作流调度与实盘/模拟提交许可快览，支持就地暂停和一键禁止提交", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(MIXED_OVERVIEW);
  const workflows: Workflow[] = [
    {
      workflow_id: "wf-run",
      name: "运行策略A",
      revision_id: "rev-1",
      paused: false,
      archived: false,
      live_authorized: false,
      simulated_authorized: true,
      entry_count: 2,
      live_authorized_entries: 1,
      simulated_authorized_entries: 2,
    },
    {
      workflow_id: "wf-pause",
      name: "已暂停策略B",
      revision_id: "rev-2",
      paused: true,
      archived: false,
      live_authorized: false,
      simulated_authorized: false,
      entry_count: 1,
      live_authorized_entries: 0,
      simulated_authorized_entries: 0,
    },
  ];
  vi.spyOn(api, "workflows").mockResolvedValue({ items: workflows, total: 2, refreshed_at: NOW });
  const actionSpy = vi.spyOn(api, "workflowAction").mockResolvedValue({ ...workflows[0], paused: true });
  const authSpy = vi.spyOn(api, "authorizeWorkflow").mockResolvedValue({
    ...workflows[0],
    simulated_authorized: false,
    simulated_authorized_entries: 0,
  });

  render(<App />);
  const wfSection = await screen.findByRole("region", { name: "工作流调度与提交许可" });
  expect(await within(wfSection).findByRole("link", { name: "运行策略A" })).toHaveAttribute("href", "#/workflows/wf-run");
  expect(within(wfSection).getByRole("button", { name: "运行策略A 实盘许可：部分(1/2)" })).toBeInTheDocument();
  expect(within(wfSection).getByRole("button", { name: "运行策略A 模拟许可：全允许" })).toBeInTheDocument();

  // 全允许状态下点击模拟许可，直接禁止无需二次确认。
  fireEvent.click(within(wfSection).getByRole("button", { name: "运行策略A 模拟许可：全允许" }));
  await waitFor(() => expect(authSpy).toHaveBeenCalledWith("wf-run", "simulated", false));

  // 点击暂停调度直接生效。
  fireEvent.click(within(wfSection).getAllByRole("button", { name: "暂停调度" })[0]);
  await waitFor(() => expect(actionSpy).toHaveBeenCalledWith("wf-run", "pause"));
});
