import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { renderApp } from "@/test/router";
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

const NOW = "2026-11-24T02:05:00+00:00";

const HEALTHY_STATUS: ServiceStatus[] = [
  { service: "sources", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "market", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "terminal", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "calendar", state: "open", reason: null, checked_at: NOW, plugin_state: null },
  { service: "scheduler", state: "idle", reason: null, checked_at: NOW, plugin_state: null },
  { service: "reconciliation", state: "available", reason: null, checked_at: NOW, plugin_state: null },
];

const ANALYTICS_OVERVIEW: WorkbenchOverview = {
  counts: {
    running_workflows: 2,
    active_workflows: 3,
    pending_plans: 1,
    open_orders: 4,
    anomalies: 2,
    unknown_orders: 1,
    evidence_orders: 0,
    failed_runs: 1,
    timed_out_runs: 0,
  },
  summary: {
    realized_pnl: "640.50",
    unrealized_pnl: "245.00",
    unrealized_pnl_pct: "4.90",
    total_pnl: "885.50",
    total_fees: "36.80",
    buy_count: 3,
    sell_count: 2,
    trade_count: 5,
    win_count: 1,
    loss_count: 1,
    flat_count: 0,
    win_rate_pct: "50.00",
    avg_trade_pnl: "320.25",
    avg_trade_return_pct: "3.15",
    profit_factor: "3.56",
    avg_win: "890.50",
    avg_loss: "-250.00",
    best_trade_pnl: "890.50",
    worst_trade_pnl: "-250.00",
    max_drawdown: "250.00",
    avg_holding_days: "2.5",
    open_holding_count: 1,
    open_cost: "5005.00",
    open_market_value: "5250.00",
    valuation_reason: null,
  },
  equity_curve: [
    {
      trading_date: "2026-11-20",
      realized_pnl: "0.00",
      cumulative_pnl: "0.00",
      drawdown: "0.00",
      buy_count: 1,
      sell_count: 0,
      fees: "5.05",
    },
    {
      trading_date: "2026-11-23",
      realized_pnl: "890.50",
      cumulative_pnl: "890.50",
      drawdown: "0.00",
      buy_count: 1,
      sell_count: 1,
      fees: "16.25",
    },
    {
      trading_date: "2026-11-24",
      realized_pnl: "-250.00",
      cumulative_pnl: "640.50",
      drawdown: "250.00",
      buy_count: 1,
      sell_count: 1,
      fees: "15.50",
    },
  ],
  closed_trades: [
    {
      fill_id: "fill-sell-2",
      order_id: "ord-sell-2",
      plan_id: "plan-sell-2",
      unit_id: "u-sim-1",
      unit_name: "模拟策略A",
      environment: "simulated",
      security: { market: "SH", code: "600001", name: "浦发银行" },
      trading_date: "2026-11-24",
      buy_date: "2026-11-23",
      holding_days: 1,
      shares: 500,
      cost: "5005.00",
      proceeds: "4755.00",
      fee: "7.50",
      realized_pnl: "-250.00",
      return_pct: "-5.00",
    },
    {
      fill_id: "fill-sell-1",
      order_id: "ord-sell-1",
      plan_id: "plan-sell-1",
      unit_id: "u-live-1",
      unit_name: "实盘主仓",
      environment: "live",
      security: { market: "SZ", code: "000001", name: "平安银行" },
      trading_date: "2026-11-23",
      buy_date: "2026-11-20",
      holding_days: 3,
      shares: 1000,
      cost: "10010.00",
      proceeds: "10900.50",
      fee: "11.20",
      realized_pnl: "890.50",
      return_pct: "8.90",
    },
  ],
  buy_records: [
    {
      fill_id: "fill-buy-3",
      order_id: "ord-buy-3",
      plan_id: "plan-buy-3",
      unit_id: "u-live-1",
      unit_name: "实盘主仓",
      environment: "live",
      security: { market: "SZ", code: "000002", name: "万科A" },
      bought_date: "2026-11-24",
      bought_shares: 500,
      avg_buy_price: "10.010",
      bought_cost: "5005.00",
      status: "open",
      sold_shares: 0,
      remaining_shares: 500,
      last_price: "10.50",
      holding_days: 0,
      realized_pnl: "0.00",
      unrealized_pnl: "245.00",
      total_pnl: "245.00",
      return_pct: "4.90",
      valuation_reason: null,
    },
    {
      fill_id: "fill-buy-1",
      order_id: "ord-buy-1",
      plan_id: "plan-buy-1",
      unit_id: "u-live-1",
      unit_name: "实盘主仓",
      environment: "live",
      security: { market: "SZ", code: "000001", name: "平安银行" },
      bought_date: "2026-11-20",
      bought_shares: 1000,
      avg_buy_price: "10.010",
      bought_cost: "10010.00",
      status: "closed",
      sold_shares: 1000,
      remaining_shares: 0,
      last_price: null,
      holding_days: 3,
      realized_pnl: "890.50",
      unrealized_pnl: "0.00",
      total_pnl: "890.50",
      return_pct: "8.90",
      valuation_reason: null,
    },
  ],
  unit_stats: [
    {
      unit_id: "u-live-1",
      name: "实盘主仓",
      environment: "live",
      buy_count: 2,
      sell_count: 1,
      win_rate_pct: "100.00",
      realized_pnl: "890.50",
      unrealized_pnl: "245.00",
      total_pnl: "1135.50",
      total_fees: "21.30",
      open_positions: 1,
      valuation_reason: null,
    },
    {
      unit_id: "u-sim-1",
      name: "模拟策略A",
      environment: "simulated",
      buy_count: 1,
      sell_count: 1,
      win_rate_pct: "0.00",
      realized_pnl: "-250.00",
      unrealized_pnl: "0.00",
      total_pnl: "-250.00",
      total_fees: "15.50",
      open_positions: 0,
      valuation_reason: null,
    },
  ],
  security_stats: [
    {
      security: { market: "SZ", code: "000001", name: "平安银行" },
      buy_count: 1,
      sell_count: 1,
      win_rate_pct: "100.00",
      realized_pnl: "890.50",
      unrealized_pnl: "0.00",
      total_pnl: "890.50",
      valuation_reason: null,
    },
    {
      security: { market: "SH", code: "600001", name: "浦发银行" },
      buy_count: 1,
      sell_count: 1,
      win_rate_pct: "0.00",
      realized_pnl: "-250.00",
      unrealized_pnl: "0.00",
      total_pnl: "-250.00",
      valuation_reason: null,
    },
  ],
  environment: null,
  range: "all",
  refreshed_at: NOW,
};

const MISSING_QUOTE_OVERVIEW: WorkbenchOverview = {
  ...ANALYTICS_OVERVIEW,
  summary: {
    ...ANALYTICS_OVERVIEW.summary,
    unrealized_pnl: null,
    unrealized_pnl_pct: null,
    total_pnl: null,
    open_market_value: null,
    valuation_reason: "部分持仓缺少有效现价",
  },
  buy_records: [
    {
      ...ANALYTICS_OVERVIEW.buy_records[0],
      last_price: null,
      unrealized_pnl: null,
      total_pnl: null,
      return_pct: null,
      valuation_reason: "缺少有效现价",
    },
  ],
};

const EMPTY_OVERVIEW: WorkbenchOverview = {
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
  summary: {
    realized_pnl: "0.00",
    unrealized_pnl: "0.00",
    unrealized_pnl_pct: null,
    total_pnl: "0.00",
    total_fees: "0.00",
    buy_count: 0,
    sell_count: 0,
    trade_count: 0,
    win_count: 0,
    loss_count: 0,
    flat_count: 0,
    win_rate_pct: null,
    avg_trade_pnl: null,
    avg_trade_return_pct: null,
    profit_factor: null,
    avg_win: null,
    avg_loss: null,
    best_trade_pnl: null,
    worst_trade_pnl: null,
    max_drawdown: "0.00",
    avg_holding_days: null,
    open_holding_count: 0,
    open_cost: "0.00",
    open_market_value: "0.00",
    valuation_reason: null,
  },
  equity_curve: [],
  closed_trades: [],
  buy_records: [],
  unit_stats: [],
  security_stats: [],
  environment: null,
  range: "all",
  refreshed_at: NOW,
};

afterEach(() => {
  cleanup();
  toast.clear();
  window.location.hash = "";
  resetEnvironmentFilter();
  vi.restoreAllMocks();
});

it("默认入口落入交易数据分析看板，展示核心绩效 KPI、收益曲线与历史买入/每笔平仓/归因三视图", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 1, refreshed_at: NOW });
  const overviewSpy = vi.spyOn(api, "overview").mockImplementation(async (q) => ({
    ...ANALYTICS_OVERVIEW,
    environment: q?.environment ?? null,
    range: q?.range ?? "all",
  }));

  renderApp();

  expect(await screen.findByRole("heading", { name: "总览" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "总览" })).toHaveAttribute("aria-current", "page");

  const kpiSection = await screen.findByRole("region", { name: "核心交易绩效" });
  expect(await within(kpiSection).findByText("+885.50")).toBeInTheDocument();
  expect(within(kpiSection).getByText("50.00%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("+320.25")).toBeInTheDocument();
  expect(within(kpiSection).getByText("3.56")).toBeInTheDocument();
  expect(within(kpiSection).getByText("5")).toBeInTheDocument();

  const chartSection = screen.getByRole("region", { name: "收益曲线与风险剖析" });
  expect(within(chartSection).getByRole("img", { name: "累计已实现收益曲线" })).toBeInTheDocument();
  fireEvent.click(within(chartSection).getByRole("button", { name: "每日盈亏" }));
  expect(within(chartSection).getByRole("img", { name: "每日已实现盈亏柱状图" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "近 30 天" }));
  await waitFor(() =>
    expect(overviewSpy).toHaveBeenCalledWith({ range: "30d" }, expect.any(AbortSignal)),
  );

  const detailSection = screen.getByRole("region", { name: "交易收益明细分析" });
  expect(within(detailSection).getByText("SZ000002")).toBeInTheDocument();
  expect(within(detailSection).getByText("SZ000001")).toBeInTheDocument();
  fireEvent.click(within(detailSection).getByRole("button", { name: "已清仓" }));
  expect(within(detailSection).queryByText("SZ000002")).not.toBeInTheDocument();
  expect(within(detailSection).getByText("SZ000001")).toBeInTheDocument();

  fireEvent.click(within(detailSection).getByRole("tab", { name: /每笔平仓收益/ }));
  expect(await within(detailSection).findByText("SH600001")).toBeInTheDocument();
  expect(within(detailSection).getByText("-250.00")).toBeInTheDocument();

  fireEvent.click(within(detailSection).getByRole("tab", { name: /单元与标的归因/ }));
  expect(await within(detailSection).findByText("按交易单元归因")).toBeInTheDocument();
  expect(within(detailSection).getByText("按证券标的归因")).toBeInTheDocument();
  expect(within(detailSection).getByText("+1,135.50")).toBeInTheDocument();
});

it("持仓缺少有效现价时诚实标示浮盈未知而非 0，已实现收益照常可见", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(MISSING_QUOTE_OVERVIEW);

  renderApp();

  const kpiSection = await screen.findByRole("region", { name: "核心交易绩效" });
  expect(within(kpiSection).getByText("浮盈未知")).toBeInTheDocument();
  expect(within(kpiSection).getByText("+640.50")).toBeInTheDocument();

  const detailSection = screen.getByRole("region", { name: "交易收益明细分析" });
  expect(within(detailSection).getAllByText("未知").length).toBeGreaterThanOrEqual(1);
});

it("空数据初始态呈现清晰的收益曲线与历史买入空态引导", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(EMPTY_OVERVIEW);

  renderApp();

  expect(await screen.findByText("选定范围内尚无成交记录")).toBeInTheDocument();
  expect(screen.getByText("当前条件下暂无历史买入记录")).toBeInTheDocument();
});

it("点击顶部脉搏胶囊可直达对应业务页并显示返回总览条，点击单元名称在右侧速览抽屉打开", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(ANALYTICS_OVERVIEW);

  const pendingPlan: Plan = {
    plan_id: "plan-p1",
    batch_id: "batch-1",
    intent_ids: ["intent-1"],
    main_node_id: "buy-1",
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
      pricing: { mode: "fixed", price: "10.00", offset_mode: "none", offset_value: "0" },
      confirmation: "manual",
      shortage_policy: "best_effort",
      opening_auction: false,
      pre_submit: false,
      closing_auction: false,
    },
    status: "pending",
    reason: null,
    environment: "live",
    pricing_source_kind: "frozen",
    cycle_id: null,
    action: "buy",
    current_shares: 0,
    target_shares: 100,
    delta_shares: 100,
    source_node_ids: ["buy-1"],
    source_actions: ["buy"],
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
    chain_path: [],
    details_pruned: false,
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
      units: 1,
      active_units: 1,
      active_unit_cash: "54995.00",
      active_cash_units: 1,
      active_workflows: 1,
      running_workflows: 1,
    },
    environment: null,
    refreshed_at: NOW,
  };

  vi.spyOn(api, "pending").mockResolvedValue(pendingPayload);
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
  vi.spyOn(api, "positions").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u-live-1",
        environment: "live",
        config: {
          name: "实盘主仓",
          max_holdings: 3,
          max_single_position_pct: null,
        },
        cash: "54995.00",
        reserved_cash: "0.00",
        occupied_holding_quota: 1,
        archived: false,
        blockers: [],
        submission_paused: false,
        cycle_id: null,
        fee_rule: null,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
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
      running_entries: 2,
      run_state: "running",
      has_draft: false,
    },
  ];
  vi.spyOn(api, "workflows").mockResolvedValue({ items: workflows, total: 1, refreshed_at: NOW });
  vi.spyOn(api, "nodeTypes").mockResolvedValue([]);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "workflowRuns").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "entries").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "revision").mockResolvedValue({
    revision_id: "rev-1",
    workflow_id: "wf-run",
    graph: { nodes: [], edges: [] },
  });

  renderApp();
  const detailSection = await screen.findByRole("region", { name: "交易收益明细分析" });

  fireEvent.click(within(detailSection).getAllByRole("button", { name: "实盘主仓" })[0]);
  const peekDialog = await screen.findByRole("dialog");
  expect(within(peekDialog).getByText("实盘主仓")).toBeInTheDocument();
  fireEvent.keyDown(document, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

  fireEvent.click(screen.getByRole("link", { name: /待确认/ }));
  expect(await screen.findByRole("button", { name: /待确认.*1/ })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("link", { name: /返回 总览/ })).toBeInTheDocument();
});
