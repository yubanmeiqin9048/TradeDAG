import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, expect, it, vi } from "vitest";

import { renderApp } from "@/test/router";
import {
  api,
  type Order,
  type OverviewAttributionRow,
  type OverviewBuyPerformance,
  type OverviewClosedTrade,
  type OverviewOpenPosition,
  type PendingOverview,
  type Plan,
  type Run,
  type ServiceStatus,
  type WorkbenchOverview,
  type Workflow,
} from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { resetEnvironmentFilterForTest } from "@/shared/hooks/use-environment-filter";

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
    unrealized_return: "0.0490",
    total_pnl: "885.50",
    today_realized_pnl: "-250.00",
    today_holding_pnl: "245.00",
    today_pnl: "-5.00",
    today_pnl_reason: null,
    total_cash: "54995.00",
    reserved_cash: "0.00",
    total_equity: "60245.00",
    position_ratio: "0.0871",
    occupied_holding_quota: 1,
    max_holding_quota: 5,
    quota_utilization: "0.2000",
    top3_concentration: "1.0000",
    mixed_environments: true,
    total_return: null,
    total_fees: "36.80",
    total_turnover: "35655.50",
    buy_count: 3,
    sell_count: 2,
    trade_count: 5,
    win_count: 1,
    loss_count: 1,
    flat_count: 0,
    trade_win_rate: "0.5000",
    order_stats: {
      count: 1,
      win_count: 1,
      loss_count: 0,
      flat_count: 0,
      win_rate: "1.0000",
      profit_loss_ratio: null,
      profit_factor: null,
      avg_pnl: "640.50",
      realized_pnl: "640.50",
      max_win_streak: 1,
      max_loss_streak: 0,
      current_streak: 1,
    },
    avg_trade_pnl: "320.25",
    avg_trade_return: "0.0315",
    profit_factor: "3.56",
    profit_loss_ratio: "3.56",
    avg_win: "890.50",
    avg_loss: "-250.00",
    avg_win_return: "0.0890",
    avg_loss_return: "-0.0500",
    expectancy_return: "0.0315",
    best_trade_pnl: "890.50",
    worst_trade_pnl: "-250.00",
    max_drawdown_amount: "250.00",
    max_drawdown: null,
    max_drawdown_days: 1,
    current_drawdown_amount: "250.00",
    max_win_streak: 1,
    max_loss_streak: 1,
    current_streak: -1,
    avg_holding_days: "2.0",
    avg_holding_trading_days: "1.5",
    fee_drag_ratio: "0.0413",
    fee_turnover_bps: "10.32",
    min_commission_ratio: "0.8000",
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
      drawdown_amount: "0.00",
      drawdown_ratio: null,
      cumulative_return: null,
      buy_count: 1,
      sell_count: 0,
      win_count: 0,
      loss_count: 0,
      turnover: "10000.00",
      fees: "5.05",
    },
    {
      trading_date: "2026-11-23",
      realized_pnl: "890.50",
      cumulative_pnl: "890.50",
      drawdown_amount: "0.00",
      drawdown_ratio: null,
      cumulative_return: null,
      buy_count: 1,
      sell_count: 1,
      win_count: 1,
      loss_count: 0,
      turnover: "15900.00",
      fees: "16.25",
    },
    {
      trading_date: "2026-11-24",
      realized_pnl: "-250.00",
      cumulative_pnl: "640.50",
      drawdown_amount: "250.00",
      drawdown_ratio: null,
      cumulative_return: null,
      buy_count: 1,
      sell_count: 1,
      win_count: 0,
      loss_count: 1,
      turnover: "9755.50",
      fees: "15.50",
    },
  ],
  distributions: {
    return_buckets: [
      { key: "-7_-3", label: "-7% ~ -3%", count: 1, win_count: 0, loss_count: 1, win_rate: "0.0000", total_pnl: "-250.00", avg_pnl: "-250.00", avg_return: "-0.0500" },
      { key: "gt_7", label: ">+7%", count: 1, win_count: 1, loss_count: 0, win_rate: "1.0000", total_pnl: "890.50", avg_pnl: "890.50", avg_return: "0.0890" },
    ],
    holding_days_buckets: [
      { key: "d1", label: "T+1（1 日）", count: 2, win_count: 1, loss_count: 1, win_rate: "0.5000", total_pnl: "640.50", avg_pnl: "320.25", avg_return: "0.0195" },
    ],
    session_buckets: [
      { key: "open_30m", label: "开盘半小时（09:30–10:00）", count: 2, win_count: 1, loss_count: 1, win_rate: "0.5000", total_pnl: "640.50", avg_pnl: "320.25", avg_return: "0.0195" },
    ],
    weekday_buckets: [
      { key: "fri", label: "周五", count: 1, win_count: 1, loss_count: 0, win_rate: "1.0000", total_pnl: "890.50", avg_pnl: "890.50", avg_return: "0.0890" },
    ],
    monthly_pnl: [
      { month: "2026-11", realized_pnl: "640.50", fees: "36.80", buy_count: 3, sell_count: 2, win_count: 1, loss_count: 1, win_rate: "0.5000", turnover: "35655.50" },
    ],
  },
  execution_funnel: {
    intent_count: 6,
    skipped_intent_count: 1,
    plan_count: 5,
    pending_plan_count: 0,
    expired_plan_count: 0,
    cancelled_plan_count: 0,
    replaced_plan_count: 0,
    other_invalid_plan_count: 0,
    submitted_order_count: 5,
    any_filled_order_count: 4,
    fully_filled_count: 3,
    partial_count: 1,
    unfilled_count: 1,
    filled_order_count: 3,
    partial_cancelled_order_count: 0,
    rejected_order_count: 1,
    open_order_count: 1,
    fill_rate: "0.6250",
    order_fill_rate: "0.8000",
    mean_completion_rate: "0.7000",
    avg_slippage_bps: "-2.50",
    buy_slippage_bps: "-4.00",
    sell_slippage_bps: "0.00",
    slippage_sample_count: 4,
    top_skip_reasons: [{ reason: "持股名额已满", count: 1, share_ratio: "1.0000" }],
    confirmation_stats: [
      { mode: "manual", plan_count: 5, submitted_count: 5, filled_order_count: 4, closed_trade_count: 2, win_rate: "0.5000", realized_pnl: "640.50" },
    ],
  },
  filters: {
    units: [
      { id: "u-live-1", name: "实盘主仓", environment: "live" },
      { id: "u-sim-1", name: "模拟策略A", environment: "simulated" },
    ],
    workflows: [{ id: "wf-1", name: "开盘选股", environment: null }],
  },
  detail_totals: {
    open_positions: 1,
    buy_records: 2,
    closed_trades: 2,
    units: 2,
    workflows: 1,
    nodes: 2,
    securities: 2,
    boards: 2,
  },
  environment: null,
  range: "all",
  unit_id: null,
  workflow_id: null,
  trading_date: null,
  refreshed_at: NOW,
};

const OPEN_POSITIONS: OverviewOpenPosition[] = [
  {
    unit_id: "u-live-1",
    unit_name: "实盘主仓",
    environment: "live",
    security: { market: "SZ", code: "000002", name: "万科A" },
    board: "深市主板",
    shares: 500,
    sellable_shares: 0,
    cost_price: "10.010",
    cost: "5005.00",
    last_price: "10.50",
    previous_close: "10.00",
    change_rate: "0.0500",
    market_value: "5250.00",
    position_weight: "1.0000",
    today_pnl: "245.00",
    unrealized_pnl: "245.00",
    unrealized_return: "0.0490",
    earliest_bought_date: "2026-11-24",
    holding_days: 0,
    holding_trading_days: 0,
    lot_count: 1,
    workflow_id: "wf-1",
    workflow_name: "开盘选股",
    valuation_reason: null,
  },
];

const BUY_RECORDS: OverviewBuyPerformance[] = [
  {
    fill_id: "fill-buy-3",
    order_id: "ord-buy-3",
    plan_id: "plan-buy-3",
    unit_id: "u-live-1",
    unit_name: "实盘主仓",
    environment: "live",
    security: { market: "SZ", code: "000002", name: "万科A" },
    board: "深市主板",
    workflow_id: "wf-1",
    workflow_name: "开盘选股",
    main_node_id: "buy-1",
    main_node_name: "早盘买入",
    bought_date: "2026-11-24",
    bought_shares: 500,
    avg_buy_price: "10.010",
    bought_cost: "5005.00",
    status: "open",
    sold_shares: 0,
    remaining_shares: 500,
    last_price: "10.50",
    holding_days: 0,
    holding_trading_days: 0,
    realized_pnl: "0.00",
    unrealized_pnl: "245.00",
    total_pnl: "245.00",
    return_rate: "0.0490",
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
    board: "深市主板",
    workflow_id: "wf-1",
    workflow_name: "开盘选股",
    main_node_id: "buy-1",
    main_node_name: "早盘买入",
    bought_date: "2026-11-20",
    bought_shares: 1000,
    avg_buy_price: "10.010",
    bought_cost: "10010.00",
    status: "closed",
    sold_shares: 1000,
    remaining_shares: 0,
    last_price: null,
    holding_days: 3,
    holding_trading_days: 1,
    realized_pnl: "890.50",
    unrealized_pnl: "0.00",
    total_pnl: "890.50",
    return_rate: "0.0890",
    valuation_reason: null,
  },
];

const CLOSED_TRADES: OverviewClosedTrade[] = [
  {
    fill_id: "fill-sell-2",
    order_id: "ord-sell-2",
    plan_id: "plan-sell-2",
    unit_id: "u-sim-1",
    unit_name: "模拟策略A",
    environment: "simulated",
    security: { market: "SH", code: "600001", name: "浦发银行" },
    board: "沪市主板",
    trading_date: "2026-11-24",
    buy_date: "2026-11-23",
    holding_days: 1,
    holding_trading_days: 1,
    buy_workflow_id: "wf-1",
    buy_workflow_name: "开盘选股",
    sell_workflow_id: "wf-2",
    sell_workflow_name: "止损卖出",
    sell_node_id: "sell-1",
    sell_node_name: "风控止损",
    shares: 500,
    cost: "5005.00",
    proceeds: "4755.00",
    fee: "7.50",
    realized_pnl: "-250.00",
    return_rate: "-0.0500",
  },
  {
    fill_id: "fill-sell-1",
    order_id: "ord-sell-1",
    plan_id: "plan-sell-1",
    unit_id: "u-live-1",
    unit_name: "实盘主仓",
    environment: "live",
    security: { market: "SZ", code: "000001", name: "平安银行" },
    board: "深市主板",
    trading_date: "2026-11-23",
    buy_date: "2026-11-20",
    holding_days: 3,
    holding_trading_days: 1,
    buy_workflow_id: "wf-1",
    buy_workflow_name: "开盘选股",
    sell_workflow_id: "wf-3",
    sell_workflow_name: "止盈卖出",
    sell_node_id: "sell-2",
    sell_node_name: "移动止盈",
    shares: 1000,
    cost: "10010.00",
    proceeds: "10900.50",
    fee: "11.20",
    realized_pnl: "890.50",
    return_rate: "0.0890",
  },
];

const UNIT_ATTRIBUTIONS: OverviewAttributionRow[] = [
  {
    dimension: "unit",
    key: "u-live-1",
    label: "实盘主仓",
    sublabel: "名额 1/3",
    unit_id: "u-live-1",
    workflow_id: null,
    node_id: null,
    environment: "live",
    security: null,
    buy_count: 2,
    sell_count: 1,
    win_count: 1,
    loss_count: 0,
    win_rate: "1.0000",
    profit_factor: null,
    avg_return: "0.0890",
    realized_pnl: "890.50",
    unrealized_pnl: "245.00",
    total_pnl: "1135.50",
    total_fees: "21.30",
    turnover: "25900.00",
    open_positions: 1,
    valuation_reason: null,
  },
];

const BOARD_ATTRIBUTIONS: OverviewAttributionRow[] = [
  {
    dimension: "board",
    key: "sz_main",
    label: "深市主板",
    sublabel: "±10% 涨跌幅",
    unit_id: null,
    workflow_id: null,
    node_id: null,
    environment: null,
    security: null,
    buy_count: 2,
    sell_count: 1,
    win_count: 1,
    loss_count: 0,
    win_rate: "1.0000",
    profit_factor: null,
    avg_return: "0.0890",
    realized_pnl: "890.50",
    unrealized_pnl: "245.00",
    total_pnl: "1135.50",
    total_fees: "21.30",
    turnover: "25900.00",
    open_positions: 1,
    valuation_reason: null,
  },
];

const EMPTY_OVERVIEW: WorkbenchOverview = {
  ...ANALYTICS_OVERVIEW,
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
    ...ANALYTICS_OVERVIEW.summary,
    realized_pnl: "0.00",
    unrealized_pnl: "0.00",
    unrealized_return: null,
    total_pnl: "0.00",
    today_realized_pnl: "0.00",
    today_holding_pnl: "0.00",
    today_pnl: "0.00",
    total_cash: "0.00",
    total_equity: "0.00",
    position_ratio: null,
    occupied_holding_quota: 0,
    max_holding_quota: 0,
    quota_utilization: null,
    top3_concentration: null,
    mixed_environments: false,
    total_fees: "0.00",
    total_turnover: "0.00",
    buy_count: 0,
    sell_count: 0,
    trade_count: 0,
    win_count: 0,
    loss_count: 0,
    flat_count: 0,
    trade_win_rate: null,
    order_stats: {
      count: 0,
      win_count: 0,
      loss_count: 0,
      flat_count: 0,
      win_rate: null,
      profit_loss_ratio: null,
      profit_factor: null,
      avg_pnl: null,
      realized_pnl: "0.00",
      max_win_streak: 0,
      max_loss_streak: 0,
      current_streak: 0,
    },
    avg_trade_pnl: null,
    avg_trade_return: null,
    profit_factor: null,
    profit_loss_ratio: null,
    avg_win: null,
    avg_loss: null,
    avg_win_return: null,
    avg_loss_return: null,
    expectancy_return: null,
    best_trade_pnl: null,
    worst_trade_pnl: null,
    max_drawdown_amount: "0.00",
    max_drawdown_days: 0,
    current_drawdown_amount: "0.00",
    max_win_streak: 0,
    max_loss_streak: 0,
    current_streak: 0,
    avg_holding_days: null,
    avg_holding_trading_days: null,
    fee_drag_ratio: null,
    fee_turnover_bps: null,
    min_commission_ratio: null,
    open_holding_count: 0,
    open_cost: "0.00",
    open_market_value: "0.00",
    valuation_reason: null,
  },
  equity_curve: [],
  distributions: {
    return_buckets: [],
    holding_days_buckets: [],
    session_buckets: [],
    weekday_buckets: [],
    monthly_pnl: [],
  },
  execution_funnel: {
    intent_count: 0,
    skipped_intent_count: 0,
    plan_count: 0,
    pending_plan_count: 0,
    expired_plan_count: 0,
    cancelled_plan_count: 0,
    replaced_plan_count: 0,
    other_invalid_plan_count: 0,
    submitted_order_count: 0,
    any_filled_order_count: 0,
    fully_filled_count: 0,
    partial_count: 0,
    unfilled_count: 0,
    order_fill_rate: null,
    mean_completion_rate: null,
    filled_order_count: 0,
    partial_cancelled_order_count: 0,
    rejected_order_count: 0,
    open_order_count: 0,
    fill_rate: null,
    avg_slippage_bps: null,
    buy_slippage_bps: null,
    sell_slippage_bps: null,
    slippage_sample_count: 0,
    top_skip_reasons: [],
    confirmation_stats: [],
  },
  filters: { units: [], workflows: [] },
  detail_totals: {
    open_positions: 0,
    buy_records: 0,
    closed_trades: 0,
    units: 0,
    workflows: 0,
    nodes: 0,
    securities: 0,
    boards: 0,
  },
};

beforeAll(async () => {
  await Promise.all([import("./overview-page"), import("@/features/trading-desk/plans/plans-page")]);
});

afterEach(() => {
  cleanup();
  toast.clear();
  window.location.hash = "";
  localStorage.removeItem("workbench.overview.analytics.collapsed");
  resetEnvironmentFilterForTest();
  vi.restoreAllMocks();
});

function renderAnalyticsOverview() {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 1, refreshed_at: NOW });
  const overviewSpy = vi.spyOn(api, "overview").mockImplementation(async (q) => ({
    ...ANALYTICS_OVERVIEW,
    environment: q?.environment ?? null,
    range: q?.range ?? "all",
    trading_date: q?.trading_date ?? null,
  }));
  const buysSpy = vi.spyOn(api, "overviewBuys").mockImplementation(async (q) => {
    const filtered =
      q.status === "closed"
        ? BUY_RECORDS.filter((b) => b.status === "closed")
        : q.status === "open"
          ? BUY_RECORDS.filter((b) => b.status !== "closed")
          : BUY_RECORDS;
    const start = q.offset ?? 0;
    const end = start + (q.limit ?? 20);
    return { items: filtered.slice(start, end), total: filtered.length, refreshed_at: NOW };
  });
  vi.spyOn(api, "overviewPositions").mockResolvedValue({ items: OPEN_POSITIONS, total: 1, refreshed_at: NOW });
  vi.spyOn(api, "overviewClosedTrades").mockResolvedValue({ items: CLOSED_TRADES, total: 2, refreshed_at: NOW });
  const attrSpy = vi.spyOn(api, "overviewAttributions").mockImplementation(async (q) => ({
    items: q.dimension === "board" ? BOARD_ATTRIBUTIONS : UNIT_ATTRIBUTIONS,
    total: 1,
    refreshed_at: NOW,
  }));

  renderApp();
  return { overviewSpy, buysSpy, attrSpy };
}

it("展示逐笔与原单绩效、五种图表并按交易日筛选", async () => {
  const { overviewSpy } = renderAnalyticsOverview();
  expect(await screen.findByRole("heading", { name: "总览" })).toBeInTheDocument();

  const kpiSection = await screen.findByRole("region", { name: "核心交易绩效" });
  expect(await within(kpiSection).findByText("+885.50")).toBeInTheDocument();
  expect(within(kpiSection).getByText("-5.00")).toBeInTheDocument();
  expect(within(kpiSection).getByText("8.71%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("逐笔平仓胜率")).toBeInTheDocument();
  expect(within(kpiSection).getByText("2 笔平仓")).toBeInTheDocument();
  expect(within(kpiSection).getByText("50.00%")).toBeInTheDocument();
  const orderStats = within(kpiSection).getByRole("region", { name: "卖出原单统计" });
  expect(orderStats).toHaveTextContent("原单胜率100.00%");
  expect(orderStats).toHaveTextContent("有成交的卖出原单 1 单");
  expect(orderStats).toHaveTextContent("盈 1 · 亏 0 · 平 0");
  expect(orderStats).toHaveTextContent("已实现净收益 +640.50 元");
  expect(orderStats).toHaveTextContent("单均已实现盈亏 +640.50 元");
  expect(orderStats).toHaveTextContent("最长连盈 / 连亏 1 / 0 单");
  expect(within(kpiSection).getByText("+320.25")).toBeInTheDocument();
  expect(within(kpiSection).getByText("3.56")).toBeInTheDocument();
  expect(within(kpiSection).getByText("已实现")).toBeInTheDocument();
  expect(within(kpiSection).getByText("+640.50")).toBeInTheDocument();
  expect(within(kpiSection).getByText("浮盈")).toBeInTheDocument();
  expect(within(kpiSection).getAllByText("+245.00")).toHaveLength(2);
  expect(within(kpiSection).getByText("资产")).toBeInTheDocument();
  expect(within(kpiSection).getByText("60,245.00")).toBeInTheDocument();
  expect(within(kpiSection).getByText("现金")).toBeInTheDocument();
  expect(within(kpiSection).getByText("54,995.00")).toBeInTheDocument();
  expect(within(kpiSection).getByText("1 / 1")).toBeInTheDocument();
  expect(within(kpiSection).getByText("1 连亏")).toBeInTheDocument();
  expect(within(kpiSection).getByText("3 / 2")).toBeInTheDocument();
  expect(within(kpiSection).getByText("均盈")).toBeInTheDocument();
  expect(within(kpiSection).getByText("+890.50")).toBeInTheDocument();
  expect(within(kpiSection).getByText("均亏")).toBeInTheDocument();
  expect(within(kpiSection).getAllByText("-250.00")).toHaveLength(2);
  expect(kpiSection.querySelectorAll("dl")).toHaveLength(6);
  for (const dl of kpiSection.querySelectorAll("dl")) {
    expect(dl.querySelectorAll("dt")).toHaveLength(2);
  }
  expect(kpiSection.querySelector(".truncate")).toBeNull();

  const chartSection = screen.getByRole("region", { name: "收益曲线与风险剖析" });
  expect(within(chartSection).getByRole("img", { name: "累计已实现收益曲线" })).toBeInTheDocument();
  fireEvent.click(within(chartSection).getByRole("button", { name: "每日盈亏" }));
  expect(within(chartSection).getByRole("img", { name: "每日已实现盈亏柱状图" })).toBeInTheDocument();
  fireEvent.click(within(chartSection).getByRole("button", { name: "水下回撤" }));
  expect(within(chartSection).getByRole("img", { name: "累计收益水下回撤曲线" })).toBeInTheDocument();
  fireEvent.click(within(chartSection).getByRole("button", { name: "行为分布" }));
  expect(await within(chartSection).findByText(">+7%")).toBeInTheDocument();
  expect(within(chartSection).getByText("逐笔平仓 · 已实现盈亏（元）")).toBeInTheDocument();
  expect(within(chartSection).getByText("逐笔胜率 100%")).toBeInTheDocument();
  fireEvent.click(within(chartSection).getByRole("button", { name: "月度汇总" }));
  expect(within(chartSection).getByRole("cell", { name: "2026-11" })).toBeInTheDocument();
  fireEvent.click(within(chartSection).getByRole("button", { name: "盈亏日历" }));
  expect(await within(chartSection).findByText("2026-11")).toBeInTheDocument();
  expect(within(chartSection).getByText("买 1 笔")).toBeInTheDocument();
  const day = within(chartSection).getByRole("button", { name: /2026-11-24 · 当日已实现盈亏 -250.00 元/ });
  fireEvent.click(day);
  await waitFor(() =>
    expect(overviewSpy).toHaveBeenCalledWith(
      { range: "7d", trading_date: "2026-11-24" },
      expect.any(AbortSignal),
    ),
  );
  expect(day).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(day);
  expect(day).toHaveAttribute("aria-pressed", "false");
});

it("按时间范围和页签展示服务端分页明细、多维归因与执行漏斗", async () => {
  const { overviewSpy, buysSpy, attrSpy } = renderAnalyticsOverview();
  const detailSection = await screen.findByRole("region", { name: "交易收益明细分析" });
  expect(await within(detailSection).findByText("SZ000002")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "近 7 天" })).toHaveAttribute("aria-pressed", "true");
  expect(overviewSpy).toHaveBeenCalledWith({ range: "7d" }, expect.any(AbortSignal));
  expect(buysSpy).toHaveBeenCalledWith(expect.objectContaining({ range: "7d" }), expect.any(AbortSignal));

  fireEvent.click(screen.getByRole("button", { name: "近 30 天" }));
  await waitFor(() =>
    expect(overviewSpy).toHaveBeenCalledWith({ range: "30d" }, expect.any(AbortSignal)),
  );

  expect(await within(detailSection).findByText("SZ000002")).toBeInTheDocument();
  const buyWorkflowLink = within(detailSection).getAllByRole("link", { name: "开盘选股" })[0]!;
  expect(buyWorkflowLink.getAttribute("href")).toContain("/workflows/wf-1");

  fireEvent.click(within(detailSection).getByRole("button", { name: "已清仓" }));
  await waitFor(() =>
    expect(buysSpy).toHaveBeenCalledWith(
      expect.objectContaining({ status: "closed", offset: 0, limit: 20 }),
      expect.any(AbortSignal),
    ),
  );

  fireEvent.click(within(detailSection).getByRole("tab", { name: /当前持仓/ }));
  expect(await within(detailSection).findByText("万科A")).toBeInTheDocument();
  expect(within(detailSection).getByRole("link", { name: "开盘选股" }).getAttribute("href")).toContain("/workflows/wf-1");

  fireEvent.click(within(detailSection).getByRole("tab", { name: /每笔平仓收益/ }));
  expect(await within(detailSection).findByText("SH600001")).toBeInTheDocument();
  expect(within(detailSection).getByText("-250.00")).toBeInTheDocument();
  expect(within(detailSection).getByRole("link", { name: "止损卖出" }).getAttribute("href")).toContain("/workflows/wf-2");

  fireEvent.click(within(detailSection).getByRole("tab", { name: /多维归因/ }));
  expect(await within(detailSection).findByText("+1,135.50")).toBeInTheDocument();
  fireEvent.click(within(detailSection).getByRole("button", { name: /市场板块/ }));
  await waitFor(() =>
    expect(attrSpy).toHaveBeenCalledWith(
      expect.objectContaining({ dimension: "board", offset: 0, limit: 20 }),
      expect.any(AbortSignal),
    ),
  );
  expect(await within(detailSection).findByText("深市主板")).toBeInTheDocument();

  fireEvent.click(within(detailSection).getByRole("tab", { name: /执行漏斗/ }));
  expect(await within(detailSection).findByText("持股名额已满")).toBeInTheDocument();
  expect(within(detailSection).getByText("人工确认")).toBeInTheDocument();
  const execution = within(detailSection).getByRole("region", { name: "原单执行统计" });
  expect(execution).toHaveTextContent("数量成交率62.50%");
  expect(execution).toHaveTextContent("原单有成交率80.00%");
  expect(execution).toHaveTextContent("有成交 4 单 / 已提交 5 单");
  expect(execution).toHaveTextContent("原单平均完成度70.00%");
  expect(execution).toHaveTextContent("全成 3 单");
  expect(execution).toHaveTextContent("部分成交 1 单");
  expect(execution).toHaveTextContent("零成交 1 单");
});

it("明细表格支持服务端分页翻页、页码直跳与每页条数切换并透传 offset 与 limit", async () => {
  const user = userEvent.setup();
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue({
    ...ANALYTICS_OVERVIEW,
    detail_totals: { ...ANALYTICS_OVERVIEW.detail_totals, buy_records: 120 },
  });
  const buysSpy = vi.spyOn(api, "overviewBuys").mockImplementation(async (q) => ({
    items: (q.offset ?? 0) >= 20 ? [BUY_RECORDS[1]] : [BUY_RECORDS[0]],
    total: 120,
    refreshed_at: NOW,
  }));

  renderApp();

  const detailSection = await screen.findByRole("region", { name: "交易收益明细分析" });
  expect(await within(detailSection).findByText("SZ000002")).toBeInTheDocument();
  fireEvent.click(within(detailSection).getByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(buysSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 20, limit: 20 }),
      expect.any(AbortSignal),
    ),
  );
  expect(await within(detailSection).findByText("SZ000001")).toBeInTheDocument();

  const jumpInput = within(detailSection).getByRole("textbox", { name: "跳转页码" });
  fireEvent.change(jumpInput, { target: { value: "3" } });
  fireEvent.keyDown(jumpInput, { key: "Enter" });
  await waitFor(() =>
    expect(buysSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 40, limit: 20 }),
      expect.any(AbortSignal),
    ),
  );

  await user.click(within(detailSection).getByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "50 条/页" }));
  await waitFor(() =>
    expect(buysSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 50 }),
      expect.any(AbortSignal),
    ),
  );
});

it("持仓缺少有效现价时诚实标示浮盈与今日盈亏未知，已实现收益照常可见", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue({
    ...ANALYTICS_OVERVIEW,
    summary: {
      ...ANALYTICS_OVERVIEW.summary,
      unrealized_pnl: null,
      unrealized_return: null,
      total_pnl: null,
      today_holding_pnl: null,
      today_pnl: null,
      today_pnl_reason: "部分持仓缺少有效现价或昨收",
      open_market_value: null,
      total_equity: null,
      position_ratio: null,
      valuation_reason: "部分持仓缺少有效现价",
    },
  });
  vi.spyOn(api, "overviewBuys").mockResolvedValue({
    items: [
      {
        ...BUY_RECORDS[0],
        last_price: null,
        unrealized_pnl: null,
        total_pnl: null,
        return_rate: null,
        valuation_reason: "缺少有效现价",
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });

  renderApp();

  const kpiSection = await screen.findByRole("region", { name: "核心交易绩效" });
  expect(within(kpiSection).getByText("浮盈未知")).toBeInTheDocument();
  expect(within(kpiSection).getAllByText("+640.50")).toHaveLength(2);

  const detailSection = screen.getByRole("region", { name: "交易收益明细分析" });
  expect(await within(detailSection).findAllByText("未知")).not.toHaveLength(0);
});

it("空数据初始态呈现清晰的收益曲线与历史买入空态引导", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(EMPTY_OVERVIEW);
  vi.spyOn(api, "overviewBuys").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  renderApp();

  expect(await screen.findByText("选定范围内尚无成交记录")).toBeInTheDocument();
  expect(await screen.findByText("当前条件下暂无历史买入记录")).toBeInTheDocument();
});

it("点击顶部脉搏胶囊可直达对应业务页并显示返回总览条，点击单元名称在右侧速览抽屉打开", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(ANALYTICS_OVERVIEW);
  vi.spyOn(api, "overviewBuys").mockResolvedValue({ items: BUY_RECORDS, total: 2, refreshed_at: NOW });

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
      etf_commission_rate: "0.00025",
      etf_minimum_commission: "5",
    },
    input_ids: ["input-1"],
    generated_at: NOW,
    deadline: "2099-01-01T00:00:00+00:00",
    rule: {
      priority: 1,
      pricing: { mode: "value", value: { kind: "constant", value: 10, unit: "yuan" }, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
      confirmation: "manual",
      shortage_policy: "best_effort",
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
    same_day_sellable: false,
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
  const liveUnit = {
    unit_id: "u-live-1",
    environment: "live" as const,
    config: {
      name: "实盘主仓",
      max_holdings: 3,
      max_single_position_pct: null,
      base_position_limit_pct: "1",
    },
    cash: "54995.00",
    reserved_cash: "0.00",
    occupied_holding_quota: 1,
    archived: false,
    blockers: [],
    submission_paused: false,
    cycle_id: null,
    fee_rule: null,
  };
  vi.spyOn(api, "unit").mockResolvedValue(liveUnit);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [liveUnit],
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

  fireEvent.click((await within(detailSection).findAllByRole("button", { name: "实盘主仓" }))[0]);
  const peekDialog = await screen.findByRole("dialog");
  expect(within(peekDialog).getByText("实盘主仓")).toBeInTheDocument();
  fireEvent.keyDown(document, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

  const pulse = screen.getByRole("navigation", { name: "运行脉搏快捷入口" });
  fireEvent.click(within(pulse).getByRole("link", { name: /待确认/ }));
  const queue = await screen.findByRole("region", { name: "交易计划队列" }, { timeout: 5000 });
  expect(await within(queue).findByRole("button", { name: /待确认.*1/, pressed: true })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /返回 总览/ })).toBeInTheDocument();
});

it("当前持仓表格按券商习惯将高精度涨跌幅四舍五入保留两位小数展示", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(ANALYTICS_OVERVIEW);
  vi.spyOn(api, "overviewBuys").mockResolvedValue({ items: BUY_RECORDS, total: BUY_RECORDS.length, refreshed_at: NOW });
  vi.spyOn(api, "overviewPositions").mockResolvedValue({
    items: [
      {
        ...OPEN_POSITIONS[0],
        change_rate: "0.02270829854733678410419101700",
        unrealized_return: "0.18302622938154285935",
      },
      {
        ...OPEN_POSITIONS[0],
        security: { market: "SH", code: "600519", name: "贵州茅台" },
        change_rate: "0.00755269980836433322060647100",
        unrealized_return: "-0.00004",
      },
    ],
    total: 2,
    refreshed_at: NOW,
  });

  renderApp();

  const detailSection = await screen.findByRole("region", { name: "交易收益明细分析" });
  fireEvent.click(within(detailSection).getByRole("tab", { name: /当前持仓/ }));

  expect(await within(detailSection).findByText("+2.27%")).toBeInTheDocument();
  expect(within(detailSection).getByRole("columnheader", { name: "成本价" })).toBeInTheDocument();
  expect(within(detailSection).getByRole("columnheader", { name: "现价 / 今日涨跌" })).toBeInTheDocument();
  expect(within(detailSection).queryByRole("columnheader", { name: /成本价 → 现价/ })).not.toBeInTheDocument();
  const rows = within(detailSection).getAllByRole("row");
  const firstDataCells = within(rows[1]).getAllByRole("cell");
  expect(firstDataCells[4]).toHaveTextContent("10.010");
  expect(firstDataCells[4]).not.toHaveTextContent("→");
  expect(firstDataCells[5]).toHaveTextContent("10.50");
  expect(firstDataCells[5]).toHaveTextContent("+2.27%");
  expect(within(detailSection).getByText("+18.30%")).toBeInTheDocument();
  expect(within(detailSection).getByText("+0.76%")).toBeInTheDocument();
  expect(within(detailSection).getByText("0.00%")).toBeInTheDocument();
  expect(within(detailSection).queryByText(/2\.2708/)).not.toBeInTheDocument();
});

it("交易单元下拉筛选使用环境专属标识点且部分卖出记录呈现静默中性徽标", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(ANALYTICS_OVERVIEW);
  vi.spyOn(api, "overviewBuys").mockResolvedValue({
    items: [
      {
        ...BUY_RECORDS[0],
        fill_id: "fill-buy-partial",
        status: "partial",
        sold_shares: 200,
        remaining_shares: 300,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });

  renderApp();

  const detailSection = await screen.findByRole("region", { name: "交易收益明细分析" });
  const partialBadge = await within(detailSection).findByText("部分卖出");
  expect(partialBadge.className).toContain("bg-inset");
  expect(partialBadge.className).not.toContain("bg-warn-surface");

  const unitTrigger = await screen.findByLabelText("按交易单元筛选");
  fireEvent.click(unitTrigger);
  const liveOption = await screen.findByRole("option", { name: "实盘主仓" });
  const simOption = screen.getByRole("option", { name: "模拟策略A" });
  expect(liveOption.querySelector('[data-env-dot="live"]')).not.toBeNull();
  const simDot = simOption.querySelector('[data-env-dot="simulated"]');
  expect(simDot).not.toBeNull();
  expect(simDot?.className).toContain("border-sim");
  expect(simDot?.className).not.toContain("bg-warn");
});

it("总览持仓与买入记录按品种展示场内 ETF 三位小数现价并独立呈现 ETF 市场板块归因", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue({
    ...ANALYTICS_OVERVIEW,
    detail_totals: {
      ...ANALYTICS_OVERVIEW.detail_totals,
      open_positions: 3,
      buy_records: 2,
      boards: 4,
    },
  });
  vi.spyOn(api, "overviewBuys").mockResolvedValue({
    items: [
      {
        ...BUY_RECORDS[0],
        fill_id: "fill-etf-buy",
        security: { market: "SZ", code: "159915", name: "创业板ETF" },
        board: "深市 ETF",
        last_price: "2.34",
        avg_buy_price: "2.310",
        status: "open",
      },
      {
        ...BUY_RECORDS[0],
        fill_id: "fill-stock-buy",
        security: { market: "SZ", code: "000001", name: "平安银行" },
        board: "深市主板",
        last_price: "10.500",
        status: "open",
      },
    ],
    total: 2,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "overviewPositions").mockResolvedValue({
    items: [
      {
        ...OPEN_POSITIONS[0],
        security: { market: "SH", code: "510300", name: "沪深300ETF" },
        board: "沪市 ETF",
        last_price: "1.23",
        previous_close: "1.21",
        market_value: "1230.00",
      },
      {
        ...OPEN_POSITIONS[0],
        security: { market: "SH", code: "588000", name: "科创50ETF" },
        board: "科创 ETF",
        last_price: "0.9500",
        previous_close: "0.9400",
        market_value: "950.00",
      },
      {
        ...OPEN_POSITIONS[0],
        security: { market: "SZ", code: "000001", name: "平安银行" },
        board: "深市主板",
        last_price: "10.500",
        previous_close: "10.200",
        market_value: "10500.00",
      },
    ],
    total: 3,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "overviewAttributions").mockImplementation(async (params) => {
    if (params?.dimension === "board") {
      return {
        items: [
          { ...BOARD_ATTRIBUTIONS[0], key: "sh_etf", label: "沪市 ETF", sublabel: "±10% 涨跌幅" },
          { ...BOARD_ATTRIBUTIONS[0], key: "star_etf", label: "科创 ETF", sublabel: "±20% 涨跌幅" },
          { ...BOARD_ATTRIBUTIONS[0], key: "sz_etf", label: "深市 ETF", sublabel: "±10%/±20% 涨跌幅" },
          { ...BOARD_ATTRIBUTIONS[0], key: "sz_main", label: "深市主板", sublabel: "±10% 涨跌幅" },
        ],
        total: 4,
        refreshed_at: NOW,
      };
    }
    return { items: [], total: 0, refreshed_at: NOW };
  });

  renderApp();

  const detailSection = await screen.findByRole("region", { name: "交易收益明细分析" });
  expect(await within(detailSection).findByText("2.340")).toBeInTheDocument();
  expect(within(detailSection).getByText("10.50")).toBeInTheDocument();
  expect(within(detailSection).queryByText("10.500")).not.toBeInTheDocument();

  fireEvent.click(within(detailSection).getByRole("tab", { name: /当前持仓/ }));
  expect(await within(detailSection).findByText("1.230")).toBeInTheDocument();
  expect(within(detailSection).getByText("0.950")).toBeInTheDocument();
  expect(within(detailSection).getByText("10.50")).toBeInTheDocument();
  expect(within(detailSection).getByText("1,230.00")).toBeInTheDocument();
  expect(within(detailSection).getByText("沪市 ETF")).toBeInTheDocument();
  expect(within(detailSection).getByText("科创 ETF")).toBeInTheDocument();

  fireEvent.click(within(detailSection).getByRole("tab", { name: /多维归因/ }));
  fireEvent.click(within(detailSection).getByRole("button", { name: /市场板块/ }));
  expect(await within(detailSection).findByText("沪市 ETF")).toBeInTheDocument();
  expect(within(detailSection).getByText("科创 ETF")).toBeInTheDocument();
  expect(within(detailSection).getByText("深市 ETF")).toBeInTheDocument();
  expect(within(detailSection).getByText("±10%/±20% 涨跌幅")).toBeInTheDocument();
  expect(within(detailSection).getByText("±20% 涨跌幅")).toBeInTheDocument();
});

it("明细四表支持统一列头与排序方向切换、移除旧 best/worst 并重置回第 1 页", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue({
    ...ANALYTICS_OVERVIEW,
    detail_totals: {
      ...ANALYTICS_OVERVIEW.detail_totals,
      open_positions: 30,
      buy_records: 30,
      closed_trades: 30,
      units: 30,
    },
  });
  const posSpy = vi.spyOn(api, "overviewPositions").mockResolvedValue({
    items: OPEN_POSITIONS,
    total: 30,
    refreshed_at: NOW,
  });
  const buysSpy = vi.spyOn(api, "overviewBuys").mockResolvedValue({
    items: BUY_RECORDS,
    total: 30,
    refreshed_at: NOW,
  });
  const closedSpy = vi.spyOn(api, "overviewClosedTrades").mockResolvedValue({
    items: CLOSED_TRADES,
    total: 30,
    refreshed_at: NOW,
  });
  const attrSpy = vi.spyOn(api, "overviewAttributions").mockResolvedValue({
    items: UNIT_ATTRIBUTIONS,
    total: 30,
    refreshed_at: NOW,
  });

  renderApp();

  const detailSection = await screen.findByRole("region", { name: "交易收益明细分析" });
  expect(await within(detailSection).findByText("SZ000002")).toBeInTheDocument();

  expect(within(detailSection).queryByRole("button", { name: /点击切换为/ })).not.toBeInTheDocument();
  expect(within(detailSection).getByRole("columnheader", { name: "买入日期" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );
  fireEvent.click(within(detailSection).getByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(buysSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 20, sort: "date", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  fireEvent.click(within(detailSection).getByRole("button", { name: "总收益" }));
  await waitFor(() =>
    expect(buysSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, sort: "pnl", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  expect(within(detailSection).getByRole("columnheader", { name: "总收益" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );

  fireEvent.click(within(detailSection).getByRole("tab", { name: /当前持仓/ }));
  expect(await within(detailSection).findByText("万科A")).toBeInTheDocument();
  expect(within(detailSection).queryByRole("button", { name: /点击切换为/ })).not.toBeInTheDocument();
  fireEvent.click(within(detailSection).getByRole("button", { name: "持有" }));
  await waitFor(() =>
    expect(posSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, sort: "holding_days", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  fireEvent.click(within(detailSection).getByRole("button", { name: "浮盈率" }));
  await waitFor(() =>
    expect(posSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, sort: "unrealized_return", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  expect(within(detailSection).getByRole("columnheader", { name: "浮盈率" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );

  fireEvent.click(within(detailSection).getByRole("tab", { name: /每笔平仓收益/ }));
  expect(await within(detailSection).findByText("SH600001")).toBeInTheDocument();
  expect(within(detailSection).queryByRole("button", { name: "盈利最高" })).not.toBeInTheDocument();
  expect(within(detailSection).queryByRole("button", { name: "亏损最大" })).not.toBeInTheDocument();
  expect(within(detailSection).queryByRole("button", { name: /点击切换为/ })).not.toBeInTheDocument();
  fireEvent.click(within(detailSection).getByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(closedSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 20, sort: "date", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  fireEvent.click(within(detailSection).getByRole("button", { name: "按盈亏额" }));
  await waitFor(() =>
    expect(closedSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, sort: "realized_pnl", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  fireEvent.click(within(detailSection).getByRole("button", { name: "净收益" }));
  await waitFor(() =>
    expect(closedSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, sort: "realized_pnl", order: "asc" }),
      expect.any(AbortSignal),
    ),
  );
  expect(within(detailSection).getByRole("columnheader", { name: "净收益" })).toHaveAttribute(
    "aria-sort",
    "ascending",
  );
  fireEvent.click(within(detailSection).getByRole("button", { name: "收益率" }));
  await waitFor(() =>
    expect(closedSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, sort: "return_rate", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  fireEvent.click(within(detailSection).getByRole("button", { name: "收益率" }));
  await waitFor(() =>
    expect(closedSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, sort: "return_rate", order: "asc" }),
      expect.any(AbortSignal),
    ),
  );
  expect(within(detailSection).getByRole("columnheader", { name: "收益率" })).toHaveAttribute(
    "aria-sort",
    "ascending",
  );

  fireEvent.click(within(detailSection).getByRole("tab", { name: /多维归因/ }));
  expect(await within(detailSection).findByText("+1,135.50")).toBeInTheDocument();
  expect(within(detailSection).queryByRole("button", { name: /点击切换为/ })).not.toBeInTheDocument();
  expect(within(detailSection).getByRole("columnheader", { name: "总收益" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );
  fireEvent.click(within(detailSection).getByRole("button", { name: "胜率" }));
  await waitFor(() =>
    expect(attrSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, sort: "win_rate", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  expect(within(detailSection).getByRole("columnheader", { name: "胜率" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );
});

it("支持折叠与展开收益曲线及风险剖析面板，并为明细表启用吸顶表头与内部滚动容器", async () => {
  window.location.hash = "";
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "overview").mockResolvedValue(ANALYTICS_OVERVIEW);
  vi.spyOn(api, "overviewBuys").mockResolvedValue({ items: BUY_RECORDS, total: BUY_RECORDS.length, refreshed_at: NOW });

  renderApp();

  const chartSection = await screen.findByRole("region", { name: "收益曲线与风险剖析" });
  expect(await within(chartSection).findByRole("img", { name: "累计已实现收益曲线" })).toBeInTheDocument();

  const detailSection = screen.getByRole("region", { name: "交易收益明细分析" });
  expect(await within(detailSection).findByText("SZ000002")).toBeInTheDocument();
  const tableHead = detailSection.querySelector("thead");
  expect(tableHead?.className).toContain("sticky");
  const tableScrollContainer = detailSection.querySelector("table")?.parentElement;
  expect(tableScrollContainer?.className).toContain("overflow-auto");
  expect(tableScrollContainer?.className).toContain("min-h-[280px]");
  expect(tableScrollContainer?.className).toContain("[@media(min-height:800px)]:@[1020px]:max-h-none");
  expect(detailSection.className).toContain("[@media(min-height:800px)]:@[1020px]:min-h-0");

  const firstBuyTh = detailSection.querySelector("thead th");
  const firstBuyTd = detailSection.querySelector("tbody td");
  expect(firstBuyTh?.className).toContain("sticky");
  expect(firstBuyTh?.className).toContain("left-0");
  expect(firstBuyTh?.className).toContain("z-20");
  expect(firstBuyTh?.className).toContain("bg-table-head");
  expect(firstBuyTd?.className).toContain("sticky");
  expect(firstBuyTd?.className).toContain("left-0");
  expect(firstBuyTd?.className).toContain("z-10");
  expect(firstBuyTd?.className).toContain("bg-card");

  fireEvent.click(within(chartSection).getByRole("button", { name: "收起收益曲线与风险剖析" }));
  await waitFor(() =>
    expect(within(chartSection).queryByRole("img", { name: "累计已实现收益曲线" })).not.toBeInTheDocument(),
  );
  expect(localStorage.getItem("workbench.overview.analytics.collapsed")).toBe("1");
  expect(detailSection.className).toContain("[@media(min-height:600px)]:@[820px]:min-h-0");
  expect(within(chartSection).getByText("-250.00 元")).toBeInTheDocument();
  expect(within(chartSection).getByText("36.80 元")).toBeInTheDocument();

  fireEvent.click(within(chartSection).getByRole("button", { name: "展开收益曲线与风险剖析" }));
  expect(await within(chartSection).findByRole("img", { name: "累计已实现收益曲线" })).toBeInTheDocument();
  expect(localStorage.getItem("workbench.overview.analytics.collapsed")).toBe("0");
});

it("总览四张明细宽表首列均启用不透明吸左表头与单元格", async () => {
  renderAnalyticsOverview();
  const detailSection = await screen.findByRole("region", { name: "交易收益明细分析" });

  const assertStickyFirstCol = () => {
    const th = detailSection.querySelector("thead th");
    const td = detailSection.querySelector("tbody td");
    expect(th?.className).toContain("sticky");
    expect(th?.className).toContain("left-0");
    expect(th?.className).toContain("z-20");
    expect(th?.className).toContain("bg-table-head");
    expect(td?.className).toContain("sticky");
    expect(td?.className).toContain("left-0");
    expect(td?.className).toContain("z-10");
    expect(td?.className).toContain("bg-card");
  };

  expect(await within(detailSection).findByText("SZ000002")).toBeInTheDocument();
  assertStickyFirstCol();

  fireEvent.click(within(detailSection).getByRole("tab", { name: /当前持仓/ }));
  expect(await within(detailSection).findByText("万科A")).toBeInTheDocument();
  assertStickyFirstCol();

  fireEvent.click(within(detailSection).getByRole("tab", { name: /每笔平仓收益/ }));
  expect(await within(detailSection).findByText("SH600001")).toBeInTheDocument();
  assertStickyFirstCol();

  fireEvent.click(within(detailSection).getByRole("tab", { name: /多维归因/ }));
  expect(await within(detailSection).findByText("+1,135.50")).toBeInTheDocument();
  assertStickyFirstCol();
});
