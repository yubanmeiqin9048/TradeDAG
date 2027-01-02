import { scopeAnalysis, dailyAnalysis } from "./analysis-fixture";
import { ExecutionBreakdown } from "./execution-breakdown";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { computeBacktestDateRange } from "@/shared/lib/backtest-trace";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import {
  api,
  type BacktestConfigPreview,
  type BacktestDailyPosition,
  type BacktestDividendRecord,
  type BacktestOrderRecord,
  type BacktestReportDetail,
  type BacktestReportSummary,
  type BacktestScopePerformance,
  type FeeRule,
  type BacktestFillRecord,
  type Order,
  type PendingOverview,
  type ServiceStatus,
  type Workflow,
} from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { FakeEventSource } from "@/test/event-source";
import { renderApp } from "@/test/router";
import { selectOption } from "@/test/ui";

const NOW = "2026-12-24T07:05:00+00:00";

const HEALTHY_STATUS: ServiceStatus[] = [
  { service: "sources", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "market", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "terminal", state: "available", reason: null, checked_at: NOW, plugin_state: "available" },
  { service: "calendar", state: "open", reason: null, checked_at: NOW, plugin_state: null },
  { service: "scheduler", state: "idle", reason: null, checked_at: NOW, plugin_state: null },
  { service: "reconciliation", state: "available", reason: null, checked_at: NOW, plugin_state: null },
];

const EMPTY_PENDING: PendingOverview = {
  pending_plans: [],
  authorized_plans: [],
  invalid_plans: [],
  unknown_orders: [],
  evidence_orders: [],
  failed_runs: [],
  timed_out_runs: [],
  units: [],
  workflows: [],
  environment: null,
  counts: {
    pending_plans: 0,
    authorized_plans: 0,
    invalid_plans: 0,
    unknown_orders: 0,
    evidence_orders: 0,
    failed_runs: 0,
    timed_out_runs: 0,
    units: 0,
    active_units: 0,
    active_unit_cash: "0.00",
    active_cash_units: 0,
    active_workflows: 0,
    running_workflows: 0,
  },
  refreshed_at: NOW,
};

function mockBaseShell() {
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "pending").mockResolvedValue(EMPTY_PENDING);
}

afterEach(() => {
  cleanup();
  toast.clear();
  localStorage.clear();
  FakeEventSource.instances.length = 0;
  window.history.replaceState(null, "", "#/");
  vi.restoreAllMocks();
});

it("主导航提供独立的「历史回测」路由入口，支持深链直达列表页并展示空状态", async () => {
  mockBaseShell();
  const listSpy = vi.spyOn(api, "listBacktests").mockResolvedValue({
    items: [],
    total: 0,
    refreshed_at: NOW,
  });

  window.history.replaceState(null, "", "#/backtests");
  renderApp();

  const sidebar = await screen.findByRole("complementary", { name: "主导航侧栏" });
  const navLink = within(sidebar).getByRole("link", { name: "历史回测" });
  expect(navLink).toHaveAttribute("href", "/#/backtests");
  expect(navLink).toHaveAttribute("aria-current", "page");

  expect(await screen.findByRole("heading", { level: 1, name: "历史回测" }, { timeout: 5000 })).toBeInTheDocument();
  expect(await screen.findByText("尚无历史回测报告", {}, { timeout: 5000 })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /新建回测/ })).toBeInTheDocument();
  expect(listSpy).toHaveBeenCalled();

  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  const quickInput = await screen.findByLabelText("搜索工作流或页面");
  fireEvent.change(quickInput, { target: { value: "历史回测" } });
  expect(await screen.findByText(/多工作流回测与绩效报告/)).toBeInTheDocument();
  fireEvent.keyDown(quickInput, { key: "Escape" });
});

const DEFAULT_FEE: FeeRule = {
  commission_rate: "0.00025",
  minimum_commission: "5",
  transfer_fee_rate: "0.00001",
  stamp_tax_rate: "0.0005",
  etf_commission_rate: "0.00025",
  etf_minimum_commission: "5",
};

function makeWorkflow(id: string, name: string, revisionId = `rev-${id}`): Workflow {
  return {
    workflow_id: id,
    name,
    revision_id: revisionId,
    paused: false,
    live_authorized: false,
    simulated_authorized: false,
    archived: false,
    entry_count: 1,
    live_authorized_entries: 0,
    simulated_authorized_entries: 0,
    running_entries: 1,
    run_state: "running",
    has_draft: false,
  };
}

function makeReportSummary(overrides?: Partial<BacktestReportSummary>): BacktestReportSummary {
  return {
    report_id: "bt-1001",
    name: "双图协同回测 (2026-09-01 ~ 2026-10-30)",
    notes: "验证股基双单元",
    origin: "formal",
    status: "running",
    created_at: NOW,
    started_at: NOW,
    ended_at: null,
    status_reason: null,
    error: null,
    workflows: [
      { workflow_id: "wf-alpha", workflow_name: "早盘竞价主图", revision_id: "a1b2c3d4e5f6", source_kind: "revision" },
      { workflow_id: "wf-beta", workflow_name: "午盘止损副图", revision_id: "f6e5d4c3b2a1", source_kind: "revision" },
    ],
    units: [
      {
        unit_id: "u-live",
        name: "主攻实盘单元",
        source_environment: "live",
        max_holdings: 5,
        max_single_position_pct: "0.3",
        initial_capital: "500000.00",
        fee_rule: DEFAULT_FEE,
        base_position_limit_pct: "1",
      },
      {
        unit_id: "u-sim",
        name: "对冲虚拟单元",
        source_environment: "simulated",
        max_holdings: 10,
        max_single_position_pct: null,
        initial_capital: "1000000.00",
        fee_rule: DEFAULT_FEE,
        base_position_limit_pct: "1",
      },
    ],
    start_date: "2026-09-01",
    end_date: "2026-10-30",
    trading_days_count: 38,
    benchmark_security: { market: "SH", code: "510300", name: "沪深300ETF" },
    matching: {
      matching_mode: "fine",
      fine_fallback: "strict",
      slippage_mode: "ticks",
      slippage_value: "0",
      volume_participation_cap: "0.3",
    },
    approximations: {
      book_pricing: true,
      static_facts: true,
      non_pit_sources: true,
    },
    retain_all_node_traces: true,
    progress: {
      current_trading_date: "2026-09-18",
      completed_days: 12,
      total_days: 38,
      progress: "0.3158",
      run_count: 46,
      trade_action_run_count: 9,
      order_count: 11,
      fill_count: 8,
    },
    initial_capital: "1500000.00",
    ending_equity: null,
    ending_nav: null,
    total_return: null,
    cagr: null,
    max_drawdown: null,
    sharpe_ratio: null,
    excess_return: null,
    planning_skip_count: 0,
    incomputable_node_count: 0,
    ...overrides,
  };
}

it("跨休市日按交易日选区间，月末回退到目标月最后一天", () => {
  const days = ["2024-09-26", "2024-09-27", "2024-09-30", "2024-10-08", "2024-10-09"];
  expect(computeBacktestDateRange("5d", days)).toEqual({ startDate: days[0], endDate: days[4] });
  expect(computeBacktestDateRange("1m", ["2025-03-31"]).startDate).toBe("2025-02-28");
});

it("新建多工作流多回测单元表单支持前置触发校验、逐单元资金与股/ETF费率覆写、基准与精细模式配置", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  vi.spyOn(api, "listBacktests").mockResolvedValue({
    items: [],
    total: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "workflows").mockResolvedValue({
    items: [
      makeWorkflow("wf-alpha", "早盘竞价主图", "rev-alpha-1"),
      makeWorkflow("wf-beta", "午盘止损副图", "rev-beta-2"),
    ],
    total: 2,
    refreshed_at: NOW,
  });

  const multiPreview: BacktestConfigPreview = {
    workflows: [
      {
        workflow_id: "wf-alpha",
        workflow_name: "早盘竞价主图",
        revision_id: "rev-alpha-1",
        trigger_count: 1,
        auto_trigger_count: 0,
        coalesced_triggers: [],
        non_pit_strategies: ["catalog_demo:all_a_shares"],
      },
      {
        workflow_id: "wf-beta",
        workflow_name: "午盘止损副图",
        revision_id: "rev-beta-2",
        trigger_count: 1,
        auto_trigger_count: 0,
        coalesced_triggers: [],
        non_pit_strategies: [],
      },
    ],
    units: [
      {
        unit_id: "u-live",
        name: "主攻实盘单元",
        source_environment: "live",
        max_holdings: 5,
        max_single_position_pct: "0.3",
        initial_capital: "200000.00",
        fee_rule: DEFAULT_FEE,
        base_position_limit_pct: "1",
      },
      {
        unit_id: "u-sim",
        name: "对冲虚拟单元",
        source_environment: "simulated",
        max_holdings: 10,
        max_single_position_pct: null,
        initial_capital: "1000000.00",
        fee_rule: DEFAULT_FEE,
        base_position_limit_pct: "1",
      },
    ],
    manual_entries: [
      {
        workflow_id: "wf-beta",
        workflow_name: "午盘止损副图",
        entry_id: "node-manual",
        entry_name: "盘中手动清仓",
      },
    ],
    has_auto_triggers: false,
    issues: [],
  };

  const previewSpy = vi.spyOn(api, "previewBacktestConfig").mockResolvedValue(multiPreview);
  vi.spyOn(api, "recentBacktestTradingDays").mockResolvedValue([
    "2026-09-24", "2026-09-28", "2026-09-29", "2026-09-30", "2026-10-08",
    "2026-10-09", "2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15",
  ]);
  const createSpy = vi.spyOn(api, "createBacktest").mockResolvedValue(makeReportSummary());

  window.history.replaceState(null, "", "#/backtests");
  renderApp();

  await user.click(await screen.findByRole("button", { name: /新建回测/ }));
  expect(await screen.findByText("新建历史回测")).toBeInTheDocument();

  await user.click(await screen.findByRole("checkbox", { name: /早盘竞价主图/ }));
  await user.click(screen.getByRole("checkbox", { name: /午盘止损副图/ }));

  await waitFor(() => {
    expect(previewSpy).toHaveBeenLastCalledWith(
      { workflows: [{ workflow_id: "wf-alpha" }, { workflow_id: "wf-beta" }] },
      expect.anything(),
    );
  });

  expect(await screen.findByText("主攻实盘单元")).toBeInTheDocument();
  expect(screen.getByText("对冲虚拟单元")).toBeInTheDocument();

  expect(
    await screen.findByText(/仅包含手动触发入口，请至少为一个手动入口填写每日模拟触发时刻/),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "启动回测" })).toBeDisabled();

  const startInput = screen.getByLabelText("回测起始日期");
  const endInput = screen.getByLabelText("回测结束日期");
  fireEvent.change(startInput, { target: { value: "2026-11-10" } });
  fireEvent.change(endInput, { target: { value: "2026-10-30" } });
  expect(await screen.findByText(/起始日期不能晚于结束日期/)).toBeInTheDocument();

  fireEvent.change(startInput, { target: { value: "2026-09-01" } });
  fireEvent.change(endInput, { target: { value: "2026-10-30" } });

  const manualInput = screen.getByLabelText("模拟触发时刻 盘中手动清仓");
  await user.clear(manualInput);
  await user.type(manualInput, "14:25");

  const liveCapInput = screen.getByLabelText("初始资金 主攻实盘单元");
  fireEvent.change(liveCapInput, { target: { value: "500000" } });
  const livePosLimitInput = screen.getByLabelText("起始总仓位上限 主攻实盘单元");
  expect(livePosLimitInput).toHaveValue("100");
  fireEvent.change(livePosLimitInput, { target: { value: "75" } });

  await user.click(screen.getByRole("switch", { name: "覆写费率 主攻实盘单元" }));
  const stockCommInput = screen.getByLabelText("普通股佣金费率 主攻实盘单元");
  fireEvent.change(stockCommInput, { target: { value: "0.00015" } });
  const stockMinInput = screen.getByLabelText("普通股最低佣金（元） 主攻实盘单元");
  fireEvent.change(stockMinInput, { target: { value: "3" } });
  const stampInput = screen.getByLabelText("普通股印花税率（仅卖出） 主攻实盘单元");
  fireEvent.change(stampInput, { target: { value: "0.0004" } });
  const transferInput = screen.getByLabelText("普通股过户费率 主攻实盘单元");
  fireEvent.change(transferInput, { target: { value: "0.00002" } });
  const etfCommInput = screen.getByLabelText("ETF 佣金费率 主攻实盘单元");
  fireEvent.change(etfCommInput, { target: { value: "0.0001" } });
  const etfMinInput = screen.getByLabelText("ETF 最低佣金（元） 主攻实盘单元");
  fireEvent.change(etfMinInput, { target: { value: "1" } });

  await selectOption(screen.getByRole("combobox", { name: "对比基准选择" }), /自定义场内 ETF/);
  const customEtfInput = await screen.findByLabelText("自定义对比基准 ETF 代码");
  await user.type(customEtfInput, "510300");

  expect(screen.getByLabelText("单边滑点数值")).toHaveValue("1");
  await user.click(screen.getByRole("button", { name: "精细模式" }));
  expect(screen.getByLabelText("单边滑点数值")).toHaveValue("0");
  await user.click(screen.getByRole("button", { name: "严格报错" }));

  const volCapInput = screen.getByLabelText("成交量参与比例上限 (%)");
  fireEvent.change(volCapInput, { target: { value: "30" } });

  await user.click(screen.getByRole("switch", { name: "静态板块/行业、ST 与 ETF 属性近似" }));
  await user.click(screen.getByRole("switch", { name: "非时点选股目录近似" }));
  await user.click(screen.getByRole("switch", { name: "保留全量轮次节点追踪明细" }));

  const submitBtn = screen.getByRole("button", { name: "启动回测" });
  expect(submitBtn).toBeEnabled();
  await user.click(submitBtn);

  await waitFor(() => {
    expect(createSpy).toHaveBeenCalledTimes(1);
  });
  expect(createSpy).toHaveBeenCalledWith(
    expect.objectContaining({
      workflows: [{ workflow_id: "wf-alpha" }, { workflow_id: "wf-beta" }],
      start_date: "2026-09-01",
      end_date: "2026-10-30",
      benchmark: "SH510300",
      manual_schedules: {
        "wf-beta:node-manual": ["14:25:00"],
      },
      unit_overrides: {
        "u-live": {
          initial_capital: "500000",
          base_position_limit_pct: "0.75",
          fee_rule: {
            commission_rate: "0.00015",
            minimum_commission: "3",
            transfer_fee_rate: "0.00002",
            stamp_tax_rate: "0.0004",
            etf_commission_rate: "0.0001",
            etf_minimum_commission: "1",
          },
        },
      },
      matching: {
        matching_mode: "fine",
        fine_fallback: "strict",
        slippage_mode: "ticks",
        slippage_value: "0",
        volume_participation_cap: "0.3",
      },
      approximations: {
        book_pricing: true,
        static_facts: true,
        non_pit_sources: true,
      },
      retain_all_node_traces: true,
    }),
  );
});

it("任务列表实时呈现 SSE 推进进度条与一键取消，并支持状态搜索筛选、重命名备注与二次确认删除", async () => {
  const user = userEvent.setup();
  vi.stubGlobal("EventSource", FakeEventSource);
  mockBaseShell();

  const runningTask = makeReportSummary({
    report_id: "bt-run-1",
    name: "早盘竞价动态回测",
    status: "running",
    progress: {
      current_trading_date: "2026-09-18",
      completed_days: 12,
      total_days: 38,
      progress: "0.3158",
      run_count: 46,
      trade_action_run_count: 9,
      order_count: 11,
      fill_count: 8,
    },
  });
  const completedReport = makeReportSummary({
    report_id: "bt-done-1",
    name: "年度双因子报告",
    notes: "基准沪深300",
    status: "completed",
    ended_at: NOW,
    progress: {
      current_trading_date: "2026-10-30",
      completed_days: 38,
      total_days: 38,
      progress: "1.0000",
      run_count: 152,
      trade_action_run_count: 28,
      order_count: 34,
      fill_count: 31,
    },
    initial_capital: "1000000.00",
    ending_equity: "1184500.00",
    ending_nav: "1.184500",
    total_return: "0.1845",
    cagr: "0.2620",
    max_drawdown: "0.0640",
    sharpe_ratio: "1.92",
    excess_return: "0.1025",
  });
  const interruptedReport = makeReportSummary({
    report_id: "bt-int-1",
    name: "重启中断记录",
    status: "interrupted",
    status_reason: "工作台上次退出时任务未完成，已自动收敛为中断",
    ended_at: NOW,
  });

  let currentItems: BacktestReportSummary[] = [runningTask, completedReport, interruptedReport];
  const listSpy = vi.spyOn(api, "listBacktests").mockImplementation(async (q) => {
    let filtered = [...currentItems];
    if (q?.status?.length) {
      const allowed = new Set(q.status);
      filtered = filtered.filter((item) => allowed.has(item.status));
    }
    if (q?.query) {
      const needle = q.query.toLowerCase();
      filtered = filtered.filter(
        (item) => item.name.toLowerCase().includes(needle) || item.notes.toLowerCase().includes(needle),
      );
    }
    return {
      items: filtered,
      total: filtered.length,
      refreshed_at: NOW,
    };
  });

  const cancelSpy = vi.spyOn(api, "cancelBacktest").mockImplementation(async () => {
    const cancelled = { ...currentItems[0]!, status: "cancelled" as const, status_reason: "用户手动取消" };
    currentItems = [cancelled, completedReport, interruptedReport];
    return cancelled;
  });
  const updateSpy = vi.spyOn(api, "updateBacktestReport").mockImplementation(async (_id, body) => {
    const updated = {
      ...completedReport,
      name: body.name ?? completedReport.name,
      notes: body.notes ?? completedReport.notes,
    };
    currentItems = currentItems.map((item) => (item.report_id === "bt-done-1" ? updated : item));
    return updated;
  });
  const deleteSpy = vi.spyOn(api, "deleteBacktestReport").mockImplementation(async (id) => {
    currentItems = currentItems.filter((item) => item.report_id !== id);
    return { report_id: id, deleted: true };
  });

  try {
    window.history.replaceState(null, "", "#/backtests");
    renderApp();

    const runningSection = await screen.findByRole("region", { name: "运行中回测任务" });
    expect(within(runningSection).getByText("早盘竞价动态回测")).toBeInTheDocument();
    expect(within(runningSection).getByRole("progressbar")).toBeInTheDocument();
    expect(within(runningSection).getByText(/2026-09-18/)).toBeInTheDocument();
    expect(within(runningSection).getByText(/12 \/ 38/)).toBeInTheDocument();
    expect(within(runningSection).getByText(/31\.58%/)).toBeInTheDocument();
    expect(within(runningSection).getByText(/成交 8/)).toBeInTheDocument();

    act(() => {
      FakeEventSource.instances[0]?.emit("open");
    });
    currentItems = [
      {
        ...runningTask,
        progress: {
          ...runningTask.progress,
          current_trading_date: "2026-10-12",
          completed_days: 25,
          progress: "0.6579",
          run_count: 94,
          fill_count: 19,
        },
      },
      completedReport,
      interruptedReport,
    ];
    act(() => {
      FakeEventSource.instances[0]?.emit("change", JSON.stringify(["backtests"]));
    });

    expect(await within(runningSection).findByText(/2026-10-12/)).toBeInTheDocument();
    expect(within(runningSection).getByText(/25 \/ 38/)).toBeInTheDocument();
    expect(within(runningSection).getByText(/65\.79%/)).toBeInTheDocument();
    expect(within(runningSection).getByText(/成交 19/)).toBeInTheDocument();

    await user.click(within(runningSection).getByRole("button", { name: "取消回测 早盘竞价动态回测" }));
    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith("bt-run-1");
    });

    expect(await screen.findByText("+18.45%")).toBeInTheDocument();
    expect(screen.getByText("-6.40%")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "已完成" }));
    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledWith(
        expect.objectContaining({ status: ["completed"], offset: 0, limit: 20 }),
        expect.anything(),
      );
      expect(screen.getByText("年度双因子报告")).toBeInTheDocument();
      expect(screen.queryByText("重启中断记录")).not.toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "全部状态" }));

    const searchBox = screen.getByLabelText("搜索回测报告");
    await user.type(searchBox, "双因子");
    await waitFor(() => {
      expect(listSpy).toHaveBeenCalledWith(expect.objectContaining({ query: "双因子" }), expect.anything());
    });
    expect(screen.getByText("年度双因子报告")).toBeInTheDocument();
    await user.clear(searchBox);
    await screen.findByText("重启中断记录");

    const doneReportLink = screen.getByRole("link", { name: "年度双因子报告" });
    expect(doneReportLink).toHaveAttribute("href", "/#/backtests/bt-done-1");
    expect(within(doneReportLink.closest("tr")!).queryByRole("link", { name: /^查看/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "编辑报告 年度双因子报告" }));
    const renameInput = await screen.findByLabelText("报告名称");
    await user.clear(renameInput);
    await user.type(renameInput, "年度双因子精调报告");
    const notesInput = screen.getByLabelText("报告备注");
    await user.clear(notesInput);
    await user.type(notesInput, "已确认无未来函数");
    await user.click(screen.getByRole("button", { name: "保存修改" }));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith("bt-done-1", {
        name: "年度双因子精调报告",
        notes: "已确认无未来函数",
      });
    });

    await user.click(screen.getByRole("button", { name: "删除报告 重启中断记录" }));
    expect(await screen.findByText(/确认删除回测报告/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "确认删除" }));
    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith("bt-int-1");
    });
    await waitFor(() => {
      expect(screen.queryByRole("link", { name: "重启中断记录" })).not.toBeInTheDocument();
    });
  } finally {
    vi.unstubAllGlobals();
  }
}, 15_000);

function makeReportDetailFixture(benchmarkOverride?: "SZ399006"): BacktestReportDetail {
  const isChinext = benchmarkOverride === "SZ399006";
  const benchSec = isChinext
    ? { market: "SZ" as const, code: "399006", name: "创业板指" }
    : { market: "SH" as const, code: "000300", name: "沪深300" };
  const portfolioScope: BacktestScopePerformance = {
    ...scopeAnalysis,
    scope_id: "portfolio",
    name: "组合汇总",
    initial_capital: "1500000.00",
    ending_cash: "984500.00",
    ending_market_value: "792250.00",
    ending_equity: "1776750.00",
    ending_nav: "1.184500",
    order_count: 34,
    fill_count: 31,
    cancelled_order_count: 3,
    dividend_count: 2,
    metrics: {
      total_return: "0.1845",
      cagr: "0.2620",
      benchmark_total_return: isChinext ? "0.1200" : "0.0820",
      excess_return: isChinext ? "0.0645" : "0.1025",
      max_drawdown: "0.0640",
      max_drawdown_peak_date: "2026-09-15",
      max_drawdown_trough_date: "2026-09-28",
      max_drawdown_recovery_date: "2026-10-16",
      sharpe_ratio: "1.92",
      sortino_ratio: "2.85",
      calmar_ratio: "4.09",
      daily_win_rate: "0.5789",
      active_trading_days: 38,
      positive_trading_days: 22,
      trade_win_rate: "0.6250",
      profit_loss_ratio: "2.15",
      closed_trade_count: 16,
      win_trade_count: 10,
      loss_trade_count: 6,
      annualized_turnover: "3.40",
      total_fees: "1245.60",
      commission_fees: "680.20",
      stamp_tax_fees: "520.00",
      transfer_fees: "45.40",
      total_cash_dividend: "1800.00",
    },
    equity_curve: [
      {
        trading_date: "2026-09-01",
        cash: "1500000.00",
        market_value: "0.00",
        total_equity: "1500000.00",
        nav: "1.000000",
        benchmark_nav: "1.000000",
        drawdown: "0.000000",
        daily_pnl: "0.00",
        daily_return: "0.0000",
        holding_count: 0,
        order_count: 1,
        fill_count: 1,
        turnover_amount: "100000.00",
        ...dailyAnalysis,
        fee_amount: "26.00",
      },
      {
        trading_date: "2026-09-28",
        cash: "900000.00",
        market_value: "650000.00",
        total_equity: "1550000.00",
        nav: "1.033333",
        benchmark_nav: isChinext ? "1.045000" : "1.021000",
        drawdown: "-0.064000",
        daily_pnl: "-32000.00",
        daily_return: "-0.0202",
        holding_count: 2,
        order_count: 2,
        fill_count: 2,
        turnover_amount: "210000.00",
        ...dailyAnalysis,
        fee_amount: "125.00",
      },
      {
        trading_date: "2026-10-30",
        cash: "984500.00",
        market_value: "792250.00",
        total_equity: "1776750.00",
        nav: "1.184500",
        benchmark_nav: isChinext ? "1.120000" : "1.082000",
        drawdown: "0.000000",
        daily_pnl: "28500.00",
        daily_return: "0.0163",
        holding_count: 2,
        order_count: 1,
        fill_count: 1,
        turnover_amount: "150000.00",
        ...dailyAnalysis,
        fee_amount: "88.00",
      },
    ],
    unit_config: null,
    holdings: [],
    unsettled_holdings: [],
  };

  const liveUnitScope: BacktestScopePerformance = {
    ...scopeAnalysis,
    scope_id: "u-live",
    name: "主攻实盘单元",
    initial_capital: "500000.00",
    ending_cash: "320500.00",
    ending_market_value: "300000.00",
    ending_equity: "620500.00",
    ending_nav: "1.241000",
    order_count: 14,
    fill_count: 13,
    cancelled_order_count: 1,
    dividend_count: 1,
    metrics: {
      total_return: "0.2410",
      cagr: "0.3512",
      benchmark_total_return: isChinext ? "0.1200" : "0.0820",
      excess_return: isChinext ? "0.1210" : "0.1590",
      max_drawdown: "0.0415",
      max_drawdown_peak_date: "2026-09-16",
      max_drawdown_trough_date: "2026-09-25",
      max_drawdown_recovery_date: null,
      sharpe_ratio: "2.38",
      sortino_ratio: null,
      calmar_ratio: "8.46",
      daily_win_rate: "0.6316",
      active_trading_days: 38,
      positive_trading_days: 24,
      trade_win_rate: "0.7500",
      profit_loss_ratio: "2.80",
      closed_trade_count: 8,
      win_trade_count: 6,
      loss_trade_count: 2,
      annualized_turnover: "4.12",
      total_fees: "410.50",
      commission_fees: "220.50",
      stamp_tax_fees: "175.00",
      transfer_fees: "15.00",
      total_cash_dividend: "800.00",
    },
    equity_curve: [
      {
        trading_date: "2026-09-01",
        cash: "500000.00",
        market_value: "0.00",
        total_equity: "500000.00",
        nav: "1.000000",
        benchmark_nav: "1.000000",
        drawdown: "0.000000",
        daily_pnl: "0.00",
        daily_return: "0.0000",
        holding_count: 0,
        order_count: 1,
        fill_count: 1,
        turnover_amount: "80000.00",
        ...dailyAnalysis,
        fee_amount: "20.00",
      },
      {
        trading_date: "2026-10-30",
        cash: "320500.00",
        market_value: "300000.00",
        total_equity: "620500.00",
        nav: "1.241000",
        benchmark_nav: isChinext ? "1.120000" : "1.082000",
        drawdown: "-0.015000",
        daily_pnl: "12000.00",
        daily_return: "0.0197",
        holding_count: 1,
        order_count: 1,
        fill_count: 1,
        turnover_amount: "90000.00",
        ...dailyAnalysis,
        fee_amount: "32.00",
      },
    ],
    unit_config: {
      unit_id: "u-live",
      name: "主攻实盘单元",
      source_environment: "live",
      max_holdings: 5,
      max_single_position_pct: "0.3",
      initial_capital: "500000.00",
      fee_rule: DEFAULT_FEE,
      base_position_limit_pct: "1",
    },
    holdings: [],
    unsettled_holdings: [],
  };

  const summary = makeReportSummary({
    report_id: "bt-detail-1",
    name: "双图精调正式报告",
    notes: "包含近似降级与停牌警示样本",
    status: "completed",
    ended_at: NOW,
    benchmark_security: { market: "SH", code: "000300", name: "沪深300" },
    matching: {
      matching_mode: "fine",
      fine_fallback: "downgrade",
      slippage_mode: "ticks",
      slippage_value: "0",
      volume_participation_cap: "0.25",
    },
    ending_equity: "1776750.00",
    ending_nav: "1.184500",
    total_return: "0.1845",
    cagr: "0.2620",
    max_drawdown: "0.0640",
    sharpe_ratio: "1.92",
    excess_return: "0.1025",
  });

  return {
    summary,
    locked_config: {
      workflows: summary.workflows,
      formula_snapshots: [],
      units: summary.units,
      manual_schedules: {},
      matching: summary.matching,
      approximations: summary.approximations,
      benchmark_security: { market: "SH", code: "000300", name: "沪深300" },
      retain_all_node_traces: true,
    },
    benchmark_security: benchSec,
    benchmark_available: true,
    benchmark_carried_days: [],
    intraday_cutoff: null,
    ledger_totals: {
      orders: 2,
      fills: 2,
      cancels: 0,
      dividends: 1,
      daily_positions: 2,
      runs: 38,
      trade_action_runs: 6,
    },
    assumptions: {
      approximations: {
        book_pricing: true,
        static_facts: true,
        non_pit_sources: true,
      },
      used_approximations: ["book_pricing", "static_facts", "non_pit_sources"],
      book_pricing_count: 14,
      static_facts_count: 5,
      unknown_listing_count: 0,
      non_pit_sources_count: 2,
      coalesced_triggers: [
        {
          workflow_id: "wf-alpha",
          node_id: "trig-fast",
          entry_name: "高频轮询入口",
          original_seconds: 15,
          coalesced_seconds: 60,
        },
      ],
      entry_activity: [],
      source_coverage: [],
      strict_rejections: 0,
      tick_series_days: ["2026-09-01", "2026-09-02"],
      minute_precision_trade_days: ["2026-09-03", "2026-09-04"],
      fine_degraded_order_count: 3,
      fine_degradations: [
        {
          security: { market: "SZ", code: "000001", name: "平安银行" },
          trading_date: "2026-09-12",
          order_count: 3,
          reason: "远期缺少历史分笔成交明细",
        },
      ],
      unsettled_holdings: [
        {
          unit_id: "u-live",
          security: { market: "SZ", code: "000506", name: "中润资源" },
          shares: 2000,
          status: "suspended",
          last_valuation_price: "4.5",
          market_value: "9000.00",
          last_price_date: "2026-10-20",
          reason: "期末处于停牌状态无法卖出",
        },
        {
          unit_id: "u-sim",
          security: { market: "SH", code: "510300", name: "沪深300ETF" },
          shares: 5000,
          status: "no_subsequent_data",
          last_valuation_price: "3.845",
          market_value: "19225.00",
          last_price_date: "2026-10-25",
          reason: "后续交易日缺少历史行情",
        },
      ],
      dividend_tax_note: "现金分红按税前全额计入回测单元可用现金，不模拟持股期限差异化红利税",
      planning_skip_count: 0,
      planning_skip_reasons: [],
      incomputable_node_count: 0,
      data_issue_reasons: [],
    },
    portfolio: portfolioScope,
    units: [liveUnitScope],
  };
}

it("从详情比较同报告单元，联动净值与回撤，返回直达原报告且回到列表不带回勾选", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  const detail = makeReportDetailFixture();
  const first = detail.summary;
  const other = { ...first, report_id: "bt-other", name: "另一份报告" };
  const live = detail.units[0]!;
  const sim = {
    ...live,
    scope_id: "u-sim",
    name: "对冲虚拟单元",
    unit_config: first.units[1]!,
    metrics: { ...live.metrics, total_return: "-0.03" },
  };
  const liveExecution = {
    submitted_order_count: 11,
    any_filled_order_count: 8,
    fully_filled_count: 7,
    partial_count: 1,
    unfilled_count: 3,
    order_fill_rate: "0.7273",
    fill_rate: "0.6150",
    mean_completion_rate: "0.6818",
  };
  detail.units = [live, sim];
  vi.spyOn(api, "getBacktestReport").mockImplementation(async (id) => ({
    ...detail, summary: id === first.report_id ? first : other,
  }));
  vi.spyOn(api, "listBacktests").mockResolvedValue({ items: [first, other], total: 2, refreshed_at: NOW });
  const compare = vi.spyOn(api, "compareBacktests").mockImplementation(async ({ targets }) => {
    const reports = targets!.map(({ report_id, scope_id }) => {
      const scope = scope_id === live.scope_id ? live : sim;
      return {
        summary: report_id === first.report_id ? first : other,
        scope_id,
        scope_name: scope.name,
        comparison_id: `${report_id}:${scope_id}`,
        locked_config: detail.locked_config,
        assumptions: detail.assumptions ?? null,
        metrics: scope.metrics,
      };
    });
    return {
      benchmark_security: detail.benchmark_security,
      benchmark_available: true,
      reports,
      config_diffs: [],
      aligned_dates: live.equity_curve.map((point) => point.trading_date),
      aligned_series: live.equity_curve.map((point) => ({
        trading_date: point.trading_date,
        benchmark_nav: point.benchmark_nav,
        nav_by_report: { "bt-detail-1:u-live": point.nav, "bt-detail-1:u-sim": "0.9700" },
        drawdown_by_report: { "bt-detail-1:u-live": point.drawdown, "bt-detail-1:u-sim": "-0.03" },
      })),
      metric_rows: [{
        key: "total_return", label: "累计收益率",
        values: Object.fromEntries(reports.map((r) => [r.comparison_id, r.metrics.total_return])),
      }],
      execution_by_target: Object.fromEntries(reports.map((r) => [
        r.comparison_id, r.scope_id === live.scope_id ? liveExecution : sim.analysis.execution,
      ])),
      report_quality: {
        [first.report_id]: {
          planning_skip_runs: 0,
          planning_skip_rate: "0.0000",
          fine_degradation_rate: "0.2727",
          strict_rejection_rate: "0.0000",
        },
      },
      common_period: null,
    };
  });

  window.history.replaceState(null, "", "#/backtests/bt-detail-1?benchmark=SZ399006");
  renderApp();
  await user.click(await screen.findByRole("button", { name: "对比单元" }, { timeout: 10_000 }));
  const picker = await screen.findByRole("dialog", { name: "选择对比对象" });
  const compareButton = within(picker).getByRole("button", { name: /开始对比/ });
  expect(compareButton).toHaveClass("bg-primary");
  const simCheckbox = within(picker).getByRole("checkbox", { name: sim.name });
  await user.click(simCheckbox);
  expect(compareButton).toBeDisabled();
  await user.click(simCheckbox);
  await user.click(compareButton);
  const metrics = await screen.findByRole("region", { name: "核心绩效指标并排对比" });
  const targets = detail.units.map((unit) => ({ report_id: first.report_id, scope_id: unit.scope_id }));
  expect(compare).toHaveBeenCalledWith({ targets, benchmark: "SZ399006" }, expect.anything());
  expect(within(metrics).getByText("+24.10%")).toBeInTheDocument();
  expect(within(metrics).getByText("-3.00%")).toBeInTheDocument();
  const nav = screen.getByRole("img", { name: "净值与基准叠加对比曲线" });
  const drawdown = screen.getByRole("img", { name: "回撤叠加对比曲线" });
  expect(drawdown.querySelectorAll("path")).toHaveLength(2);
  expect(screen.getByText("1.2410")).toBeInTheDocument();
  fireEvent.mouseEnter(drawdown.querySelector("[data-hit-date='2026-09-01']")!);
  expect(screen.queryByText("1.2410")).not.toBeInTheDocument();
  expect(screen.queryByText("-1.50%", { selector: "b" })).not.toBeInTheDocument();
  fireEvent.mouseEnter(nav.querySelector("[data-hit-date='2026-10-30']")!);
  expect(screen.getByText("-1.50%", { selector: "b" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /对冲虚拟单元/ }).getAttribute("href")).toContain("unit=u-sim");

  await user.click(screen.getByRole("button", { name: "执行质量" }));
  const execution = await screen.findByRole("region", { name: "原单执行" });
  expect(within(execution).getAllByRole("columnheader")).toHaveLength(3);
  expect(within(execution).getByText("8 / 11")).toBeInTheDocument();
  expect(within(execution).getByText("72.73%")).toBeInTheDocument();
  expect(within(execution).getByText("61.50%")).toBeInTheDocument();
  expect(within(execution).getByText("68.18%")).toBeInTheDocument();
  expect(within(execution).getAllByText("—")).toHaveLength(3);
  const quality = screen.getByRole("region", { name: "全报告执行质量" });
  expect(within(quality).getAllByRole("columnheader")).toHaveLength(2);
  expect(within(quality).getByText("3 / 11")).toBeInTheDocument();
  expect(within(quality).getByText("27.27%")).toBeInTheDocument();
  expect(within(quality).getByText("14")).toBeInTheDocument();

  expect(screen.queryByRole("navigation", { name: "返回来源" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "返回报告" }));
  expect(await screen.findByRole("heading", { name: first.name })).toBeInTheDocument();
  expect(window.location.hash).toBe("#/backtests/bt-detail-1?benchmark=SZ399006");

  await user.click(screen.getByRole("link", { name: /列表/ }));
  expect(await screen.findByText(other.name)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "并排对比" })).toBeDisabled();
  expect(screen.queryByRole("checkbox", { name: /勾选对比单元/ })).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: `展开单元绩效 ${first.name}` }));
  expect(await screen.findByText("+24.10%")).toBeInTheDocument();
  await user.click(screen.getByRole("checkbox", { name: `勾选对比单元 ${first.name} · ${live.name}` }));
  await user.click(screen.getByRole("checkbox", { name: `勾选对比单元 ${first.name} · ${sim.name}` }));
  await user.click(screen.getByRole("button", { name: "展开单元绩效 另一份报告" }));
  await user.click(screen.getByRole("checkbox", { name: "勾选对比单元 另一份报告 · 主攻实盘单元" }));
  await user.click(screen.getByRole("button", { name: "收起单元绩效 另一份报告" }));
  await user.click(screen.getByRole("button", { name: "并排对比 3" }));
  await waitFor(() => expect(compare).toHaveBeenCalledWith({
    targets: [...targets, { report_id: other.report_id, scope_id: live.scope_id }],
  }, expect.anything()));
}, 15_000);

it("报告详情页醒目展示锁定修订、假设与降级/停牌警示横幅，并支持组合汇总/单回测单元及对比基准实时联动", async () => {
  const user = userEvent.setup();
  mockBaseShell();

  const reportSpy = vi
    .spyOn(api, "getBacktestReport")
    .mockImplementation(async (_id, benchmark) =>
      makeReportDetailFixture(benchmark === "SZ399006" ? "SZ399006" : undefined),
    );
  vi.spyOn(api, "listBacktestOrders").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestFills").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestDividends").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestPositions").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  window.history.replaceState(null, "", "#/backtests/bt-detail-1");
  renderApp();

  expect(await screen.findByRole("heading", { name: "双图精调正式报告" }, { timeout: 5000 })).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: /回测配置/ }));
  const configDialog = await screen.findByRole("dialog", { name: /回测配置/ });
  expect(within(configDialog).getByText("已锁定快照")).toBeInTheDocument();
  expect(within(configDialog).getByText("早盘竞价主图")).toBeInTheDocument();
  expect(within(configDialog).getByText("午盘止损副图")).toBeInTheDocument();
  expect(within(configDialog).getByText(/r-A1B2/)).toBeInTheDocument();
  expect(within(configDialog).getByText(/精细模式（缺分笔自动降级）/)).toBeInTheDocument();
  expect(within(configDialog).getByText("历史数据近似")).toBeInTheDocument();
  expect(within(configDialog).getByText("已开启 3 项")).toBeInTheDocument();

  const feeTriggers = within(configDialog).getAllByRole("button", { name: /费用规则/ });
  expect(feeTriggers.length).toBeGreaterThanOrEqual(2);
  await user.click(feeTriggers[0]!);
  expect(await within(configDialog).findByText("场内 ETF 佣金 / 最低")).toBeInTheDocument();

  fireEvent.keyDown(configDialog, { key: "Escape" });

  const healthStrip = screen.getByRole("region", { name: "数据质量与回测假设摘要" });
  expect(within(healthStrip).getByText(/盘口定价近似/)).toBeInTheDocument();
  expect(within(healthStrip).getByText(/分笔降级 3 笔/)).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "策略净值与对比基准曲线" })).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "水下回撤曲线" })).toBeInTheDocument();

  const auxSwitcher = screen.getByRole("group", { name: "图表切换" });
  await user.click(within(auxSwitcher).getByRole("button", { name: "每日仓位" }));
  expect(await screen.findByRole("img", { name: "每日仓位与集中度曲线" })).toBeInTheDocument();
  await user.click(within(auxSwitcher).getByRole("button", { name: "每日盈亏" }));
  expect(await screen.findByRole("img", { name: "每日盈亏柱状图" })).toBeInTheDocument();
  await user.click(within(auxSwitcher).getByRole("button", { name: "水下回撤" }));

  const kpiSection = screen.getByRole("region", { name: "核心回测绩效指标" });
  expect(within(kpiSection).getByText("+18.45%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("+26.20%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("+10.25%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("-6.40%")).toBeInTheDocument();
  expect(within(kpiSection).getByText(/2026-09-15/)).toBeInTheDocument();
  expect(within(kpiSection).getByText(/2026-09-28/)).toBeInTheDocument();
  expect(within(kpiSection).getByText(/2026-10-16/)).toBeInTheDocument();
  expect(within(kpiSection).getByText("1.92")).toBeInTheDocument();
  expect(within(kpiSection).getByText("4.09")).toBeInTheDocument();
  expect(within(kpiSection).getByText("57.89%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("62.50%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("2.15")).toBeInTheDocument();
  expect(within(kpiSection).getByText(/3\.40/)).toBeInTheDocument();
  expect(within(kpiSection).getByText("1,245.60")).toBeInTheDocument();
  expect(within(kpiSection).getByText(/680\.20/)).toBeInTheDocument();
  expect(within(kpiSection).getByText(/520\.00/)).toBeInTheDocument();
  expect(within(kpiSection).getByText(/45\.40/)).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "统计范围" }), /主攻实盘单元/);
  expect(await within(kpiSection).findByText("+24.10%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("+35.12%")).toBeInTheDocument();
  expect(within(kpiSection).getByText("-4.15%")).toBeInTheDocument();
  expect(within(kpiSection).getByText(/尚未修复/)).toBeInTheDocument();
  expect(within(kpiSection).getByText("410.50")).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "统计范围" }), /组合汇总/);
  expect(await within(kpiSection).findByText("+18.45%")).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "对比基准" }), /创业板指/);
  await waitFor(() => {
    expect(reportSpy).toHaveBeenCalledWith("bt-detail-1", "SZ399006", expect.anything());
  });
  expect(await within(kpiSection).findByText("+6.45%")).toBeInTheDocument();
  expect(within(kpiSection).getByText(/\+12\.00%/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "月度超额" })).toHaveAttribute("title", "基准 创业板指（SZ.399006）");

  await user.click(within(healthStrip).getByRole("button", { name: /查看异常与执行/ }));
  const warnBanner = await screen.findByRole("region", { name: "假设与数据质量警示" });
  expect(within(warnBanner).getByText(/盘口档位定价近似/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/静态板块\/行业、ST 与 ETF 属性近似/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/非时点选股目录近似/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/高频轮询入口.*15s → 60s/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/分笔降级 3 笔/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/SZ\.000001/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/2026-09-12/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/240 点历史分时.*2/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/分钟级分笔序号插值（2 个交易日）：/)).toBeInTheDocument();
  expect(within(warnBanner).getByText("2026-09-03、2026-09-04")).toBeInTheDocument();
  expect(within(warnBanner).getByText(/不模拟持股期限差异化红利税/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/SZ\.000506.*4\.50.*最近有效收盘日 2026-10-20/)).toBeInTheDocument();
  expect(within(warnBanner).getByText(/SH\.510300.*3\.845/)).toBeInTheDocument();
});

it("概览按当前基准切换月度和全年超额，保留缺数、部分覆盖与实际归因区间", async () => {
  mockBaseShell();
  const detail = makeReportDetailFixture("SZ399006");
  const range = { start_date: "2026-09-01", end_date: "2026-09-28" };
  const september = {
    ...range,
    trading_days: 20,
    partial: true,
    pnl: "50000.00",
    return_rate: "0.033333",
    benchmark_return: "0.0450",
    excess_return: "-0.011667",
    fees: "151.00",
  };
  const october = {
    ...september,
    start_date: "2026-10-09",
    end_date: "2026-10-30",
    return_rate: "0.14629",
    benchmark_return: null,
    excess_return: null,
  };
  detail.portfolio!.risk = {
    ...detail.portfolio!.risk,
    monthly_returns: [september, october],
    yearly_returns: [
      { ...september, end_date: october.end_date, return_rate: "0.1845", benchmark_return: "0.12", excess_return: "0.0645" },
    ],
  };
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
  const attribution = vi.spyOn(api, "getBacktestAttribution").mockResolvedValue({
    ...range,
    opening_equity: "1500000",
    total_pnl: september.pnl,
    by_unit: [],
    by_asset: {},
    by_security: [],
    positive_security_count: 0,
    negative_security_count: 0,
    ex_top_one_pnl: september.pnl,
    ex_top_one_return: "0.0333",
    ex_top_three_pnl: september.pnl,
    ex_top_three_return: "0.0333",
    by_node: [],
  });
  window.history.replaceState(null, "", "#/backtests/bt-detail-1?benchmark=SZ399006");
  renderApp();

  const returns = await screen.findByRole("table", { name: "月度收益矩阵" }, { timeout: 5000 });
  expect(within(returns).getByRole("button", { name: /9月收益/ })).toHaveTextContent("+3.33%");
  fireEvent.click(screen.getByRole("button", { name: "月度超额" }));
  const excess = within(screen.getByRole("table", { name: "月度超额矩阵" }));
  const septemberCell = excess.getByRole("button", { name: /9月超额 -1.17%（部分覆盖）/ });
  expect(septemberCell).toHaveTextContent("-1.17%");
  expect(septemberCell).toHaveClass("bg-loss/30", "italic");
  expect(septemberCell.title).toContain("基准 创业板指（SZ.399006） +4.50%");
  const missing = excess.getByRole("button", { name: /10月超额 未知/ });
  expect(missing).toHaveTextContent("—");
  expect(missing).toHaveClass("text-faint");
  expect(excess.getByRole("button", { name: /全年超额/ })).toHaveTextContent("+6.45%");
  fireEvent.click(septemberCell);
  await waitFor(() => expect(attribution).toHaveBeenCalledWith("bt-detail-1", expect.objectContaining(range), expect.anything()));
});

it("从月度收益下钻至证券账本，并能切换到仓位、平仓和执行分析", async () => {
  mockBaseShell();
  const detail = makeReportDetailFixture();
  const period = { start_date: "2026-09-01", end_date: "2026-09-03" };
  detail.intraday_cutoff = "2026-09-03T14:59:00+08:00";
  detail.portfolio!.risk = {
    ...detail.portfolio!.risk,
    monthly_returns: [
      {
        ...period,
        trading_days: 3,
        partial: true,
        pnl: "276750",
        return_rate: "0.1845",
        benchmark_return: "0.12",
        excess_return: "0.0645",
        fees: "239.00",
      },
    ],
  };
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
  const orders = vi
    .spyOn(api, "listBacktestOrders")
    .mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  const attribution = vi.spyOn(api, "getBacktestAttribution").mockResolvedValue({
    ...period,
    opening_equity: "1500000",
    total_pnl: "276750",
    by_unit: [],
    by_asset: {},
    by_security: [
      {
        unit_id: null,
        security: { market: "SH", code: "600000", name: "浦发银行" },
        realized_pnl: "276750",
        unrealized_change: "0",
        dividends: "0",
        fees: "239",
        turnover: "2000000",
        total_pnl: "276750",
        contribution: "0.1845",
        ending_value: "0",
      },
    ],
    positive_security_count: 1,
    negative_security_count: 0,
    ex_top_one_pnl: "0.00",
    ex_top_one_return: "0.0000",
    ex_top_three_pnl: "0.00",
    ex_top_three_return: "0.0000",
    by_node: [],
  });
  window.history.replaceState(null, "", "#/backtests/bt-detail-1?tab=risk");
  renderApp();
  await waitFor(() => expect(api.getBacktestReport).toHaveBeenCalled(), { timeout: 3000 });
  expect(await screen.findByText("暂无完整月份")).toBeInTheDocument();
  expect(screen.getByText(/末日估值截至北京时间.*14:59:00/)).toBeInTheDocument();
  const riskNav = screen.getByRole("navigation", { name: "回测报告导航" });
  fireEvent.click(await within(riskNav).findByRole("button", { name: "日历与分期" }));
  const monthly = await screen.findByRole("table", { name: "月度收益" });
  expect(screen.getByText(/末日估值截至北京时间.*14:59:00/)).toBeInTheDocument();
  const calendar = screen.getByRole("heading", { name: "交易日历 · 组合汇总" }).closest("section")!;
  expect(within(calendar).getByText("+18.45%")).toBeInTheDocument();
  const day = within(calendar).getByRole("button", { name: "2026-09-01 · 每日总盈亏 0.00 元" });
  expect(day).toHaveStyle({ gridColumnStart: "2", gridRowStart: "1" });
  expect(day.title).toContain("收益 0.00%");
  fireEvent.click(day);
  expect(await screen.findByText("已选中")).toBeInTheDocument();
  expect(day).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(day);
  expect(await screen.findByText("默认显示最后一个交易日")).toBeInTheDocument();
  expect(day).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(within(monthly).getByRole("button"));
  const securities = await screen.findByRole("table", { name: "证券贡献" });
  expect(attribution).toHaveBeenCalledWith("bt-detail-1", expect.objectContaining(period), expect.anything());
  fireEvent.click(within(securities).getByRole("button"));
  await waitFor(() =>
    expect(orders).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ ...period, symbol: "SH.600000", offset: 0 }),
      expect.anything(),
    ),
  );
  fireEvent.click(screen.getByRole("button", { name: "清除区间和证券筛选" }));
  const reportNav = screen.getByRole("navigation", { name: "回测报告导航" });
  fireEvent.click(within(reportNav).getByRole("button", { name: "交易记录" }));
  fireEvent.click(await within(reportNav).findByRole("button", { name: "每日资金" }));
  fireEvent.click(await screen.findByRole("button", { name: "每日现金核对" }));
  expect(await screen.findByText("实际减复算")).toBeInTheDocument();
  fireEvent.click(within(reportNav).getByRole("button", { name: "交易统计" }));
  expect(await screen.findByText(/FIFO 匹配批次 ·/)).toBeInTheDocument();
  fireEvent.click(within(reportNav).getByRole("button", { name: /运行排查/ }));
  fireEvent.click(await within(reportNav).findByRole("button", { name: "异常与执行" }));
  expect(await screen.findByText("降级原单 / 委托")).toBeInTheDocument();
});

it("成交质量切换分证券、分品种和有余量原单的末次阻因，切换后从首页查看", async () => {
  const user = userEvent.setup();
  const scope = makeReportDetailFixture().portfolio!;
  const execution = {
    submitted_order_count: 3,
    fully_filled_count: 1,
    partial_count: 1,
    unfilled_count: 1,
    any_filled_order_count: 2,
    fill_rate: "0.25",
    order_fill_rate: "0.6667",
    mean_completion_rate: "0.5",
  };
  const analysis = {
    ...scope.analysis,
    execution_by_security: Array.from({ length: 16 }, (_, index) => ({
      security: { market: "SH" as const, code: String(600000 + index) },
      execution,
    })),
    execution_by_asset: { stock: execution, etf: execution },
    impediments: [
      { reason: "未触价", order_count: 2, partial_count: 1, unfilled_shares: 1200 },
      { reason: null, order_count: 1, partial_count: 0, unfilled_shares: 100 },
    ],
  };
  render(<ExecutionBreakdown scope={{ ...scope, analysis }} />);
  const row = within(screen.getByRole("row", { name: /SH600000/ }));
  expect(row.getByText("25.00%")).toBeInTheDocument();
  expect(row.getByText("66.67%")).toBeInTheDocument();
  expect(row.getByText("50.00%")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "下一页" }));
  expect(screen.getByText("SH600015")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "分品种" }));
  expect(screen.getByText("普通股票")).toBeInTheDocument();
  expect(screen.getByText("场内 ETF")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "阻因排名" }));
  expect(screen.getByText("缺乏证据")).toBeInTheDocument();
  expect(within(screen.getByRole("row", { name: /未触价/ })).getByText("1,200")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "分证券" }));
  expect(screen.getByText("SH600000")).toBeInTheDocument();
});

function makeStubOrder(overrides: Partial<Order> & Pick<Order, "order_id">): Order {
  return {
    plan_id: "plan-1",
    external_order_id: null,
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "filled",
    cancel_state: "none",
    filled_shares: 1000,
    filled_amount: "10000.00",
    calculated_fee: "5.00",
    reconciliation: "reconciled",
    environment: "simulated",
    effective_at: NOW,
    remaining_shares: 0,
    waiting_reason: null,
    actions: {
      can_query: false,
      can_cancel: false,
      can_add_evidence: false,
      is_unknown: false,
    },
    ...overrides,
  };
}

it("报告分栏账本支持委托、成交、除权派息与每日持仓切换，严格保证场内 ETF 3 位小数、普通股与金额费用 2 位小数及按单元筛选", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(makeReportDetailFixture());

  const etfSec = { market: "SH" as const, code: "510300", name: "沪深300ETF" };
  const stockSec = { market: "SZ" as const, code: "000001", name: "平安银行" };

  const allOrders: BacktestOrderRecord[] = [
    {
      order_id: "ord-etf-1",
      plan_id: "plan-etf-1",
      batch_id: "batch-1",
      workflow_id: "wf-alpha",
      workflow_name: "早盘竞价主图",
      run_id: "run-1",
      node_id: "node-buy-etf",
      unit_id: "u-sim",
      unit_name: "对冲虚拟单元",
      security: etfSec,
      side: "buy",
      trading_date: "2026-09-03",
      submitted_at: "2026-09-03T01:31:00+00:00",
      limit_price: "3.85",
      shares: 10000,
      estimated_fee: "3.85",
      impediments: null,
      order: makeStubOrder({
        order_id: "ord-etf-1",
        filled_shares: 10000,
        filled_amount: "38450.00",
        calculated_fee: "3.85",
      }),
    },
    {
      order_id: "ord-stk-1",
      plan_id: "plan-stk-1",
      batch_id: "batch-2",
      workflow_id: "wf-alpha",
      workflow_name: "早盘竞价主图",
      run_id: "run-2",
      node_id: "node-buy-stk",
      unit_id: "u-live",
      unit_name: "主攻实盘单元",
      security: stockSec,
      side: "buy",
      trading_date: "2026-09-03",
      submitted_at: "2026-09-03T01:32:00+00:00",
      limit_price: "12.4",
      shares: 1000,
      estimated_fee: "5.12",
      impediments: {
        count: 3,
        first: { at: "2026-09-03T01:33:00+00:00", reason: "未触价", detail: "分钟最低价 12.50 元" },
        last: { at: "2026-09-03T01:35:00+00:00", reason: "无成交量", detail: "当前分钟成交量为零" },
      },
      order: makeStubOrder({
        order_id: "ord-stk-1",
        environment: "live",
        filled_shares: 1000,
        filled_amount: "12380.00",
        calculated_fee: "5.12",
      }),
    },
  ];

  const allFills: BacktestFillRecord[] = [
    {
      fill_id: "fill-etf-1",
      matches: [],
      cost_removed: "0.00",
      realized_pnl: null,
      broker_fill_id: "",
      order_id: "ord-etf-1",
      plan_id: "plan-etf-1",
      batch_id: "batch-1",
      workflow_id: "wf-alpha",
      run_id: "run-1",
      main_node_id: "node-buy-etf",
      cycle_id: null,
      environment: "simulated",
      position: { unit_id: "u-sim", security: etfSec },
      side: "buy",
      trading_date: "2026-09-03",
      filled_at: "2026-09-03T01:32:00+00:00",
      shares: 10000,
      price: "3.845",
      amount: "38450.00",
      fee: "3.85",
    },
    {
      fill_id: "fill-stk-1",
      matches: [],
      cost_removed: "0.00",
      realized_pnl: null,
      broker_fill_id: "",
      order_id: "ord-stk-1",
      plan_id: "plan-stk-1",
      batch_id: "batch-2",
      workflow_id: "wf-alpha",
      run_id: "run-2",
      main_node_id: "node-buy-stk",
      cycle_id: null,
      environment: "live",
      position: { unit_id: "u-live", security: stockSec },
      side: "buy",
      trading_date: "2026-09-03",
      filled_at: "2026-09-03T01:33:00+00:00",
      shares: 1000,
      price: "12.380",
      amount: "12380.00",
      fee: "5.12",
    },
  ];

  const allDividends: BacktestDividendRecord[] = [
    {
      dividend_id: "div-1",
      unit_id: "u-live",
      security: stockSec,
      ex_date: "2026-09-21",
      base_shares: 1000,
      cash_dividend_per_10: "3.5",
      bonus_shares_per_10: "2",
      cash_payout: "350.00",
      added_shares: 200,
    },
  ];

  const allPositions: BacktestDailyPosition[] = [
    {
      trading_date: "2026-10-30",
      unit_id: "u-sim",
      unit_name: "对冲虚拟单元",
      security: etfSec,
      shares: 10000,
      sellable_shares: 10000,
      cost_price: "3.8001",
      valuation_price: "3.92",
      market_value: "39200.00",
      unrealized_pnl: "1199.00",
      return_rate: "0.0316",
      weight: "0.0392",
      earliest_buy_date: "2026-09-03",
      held_days: 36,
    },
    {
      trading_date: "2026-10-30",
      unit_id: "u-live",
      unit_name: "主攻实盘单元",
      security: stockSec,
      shares: 1200,
      sellable_shares: 1200,
      cost_price: "10.3209",
      valuation_price: "11.5",
      market_value: "13800.00",
      unrealized_pnl: "1414.88",
      return_rate: "0.1142",
      weight: "0.0222",
      earliest_buy_date: "2026-09-03",
      held_days: 36,
    },
  ];

  const ordersSpy = vi.spyOn(api, "listBacktestOrders").mockImplementation(async (_id, q) => {
    const items = q?.unit_id ? allOrders.filter((o) => o.unit_id === q.unit_id) : allOrders;
    return { items, total: items.length, refreshed_at: NOW };
  });
  vi.spyOn(api, "listBacktestFills").mockImplementation(async (_id, q) => {
    const items = q?.unit_id ? allFills.filter((f) => f.position.unit_id === q.unit_id) : allFills;
    return { items, total: items.length, refreshed_at: NOW };
  });
  vi.spyOn(api, "listBacktestDividends").mockImplementation(async (_id, q) => {
    const items = q?.unit_id ? allDividends.filter((d) => d.unit_id === q.unit_id) : allDividends;
    return { items, total: items.length, refreshed_at: NOW };
  });
  const positionsSpy = vi.spyOn(api, "listBacktestPositions").mockImplementation(async (_id, q) => {
    const items = q?.unit_id ? allPositions.filter((p) => p.unit_id === q.unit_id) : allPositions;
    return { items, total: items.length, refreshed_at: NOW };
  });

  window.history.replaceState(null, "", "#/backtests/bt-detail-1?tab=orders");
  renderApp();

  const reportNav = await screen.findByRole("navigation", { name: "回测报告导航" }, { timeout: 5000 });
  const ledgersRegion = await screen.findByRole("region", { name: "回测交易账本明细" });

  expect(await within(ledgersRegion).findByText("3.850")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("12.40")).toBeInTheDocument();
  expect(within(ledgersRegion).queryByText("12.400")).not.toBeInTheDocument();
  expect(within(ledgersRegion).getByText("38,450.00")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("5.12")).toBeInTheDocument();
  await user.click(within(ledgersRegion).getByRole("button", { name: "无成交量 ×3" }));
  const evidence = within(await screen.findByRole("dialog"));
  expect(evidence.getByText("09:33:00")).toBeInTheDocument();
  expect(evidence.getByText("分钟最低价 12.50 元")).toBeInTheDocument();
  expect(evidence.getByText("09:35:00")).toBeInTheDocument();
  expect(evidence.getByText("当前分钟成交量为零")).toBeInTheDocument();
  await user.keyboard("{Escape}");

  const sideGroup = within(ledgersRegion).getByRole("group", { name: "按买卖方向筛选" });
  await user.click(within(sideGroup).getByRole("button", { name: "卖出" }));
  await waitFor(() => {
    expect(ordersSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ side: "sell" }),
      expect.anything(),
    );
  });
  await user.click(within(sideGroup).getByRole("button", { name: "全部方向" }));

  const symInput = within(ledgersRegion).getByLabelText("按证券代码或名称筛选账本");
  await user.type(symInput, "510300");
  await waitFor(() => {
    expect(ordersSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ symbol: "510300" }),
      expect.anything(),
    );
  });
  await user.click(within(ledgersRegion).getByRole("button", { name: "清空证券筛选" }));

  await user.click(within(reportNav).getByRole("button", { name: /成交明细/ }));
  expect(await within(ledgersRegion).findByText("3.845")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("12.38")).toBeInTheDocument();
  expect(within(ledgersRegion).queryByText("12.380")).not.toBeInTheDocument();
  expect(within(ledgersRegion).getByText("12,380.00")).toBeInTheDocument();

  await user.click(within(reportNav).getByRole("button", { name: /除权派息/ }));
  expect(await within(ledgersRegion).findByText("2026-09-21")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("3.50")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("350.00")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("+200")).toBeInTheDocument();

  await user.click(within(reportNav).getByRole("button", { name: /每日持仓/ }));
  expect(await within(ledgersRegion).findByText("3.800")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("3.920")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("10.32")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("11.50")).toBeInTheDocument();
  expect(within(ledgersRegion).getByText("39,200.00")).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "统计范围" }), /主攻实盘单元/);
  await waitFor(() => {
    expect(positionsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ unit_id: "u-live" }),
      expect.anything(),
    );
  });
  await waitFor(() => {
    expect(within(ledgersRegion).queryByText("3.920")).not.toBeInTheDocument();
  });
  expect(within(ledgersRegion).getByText("11.50")).toBeInTheDocument();

  await user.click(within(reportNav).getByRole("button", { name: /委托明细/ }));
  await waitFor(() => {
    expect(ordersSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ unit_id: "u-live" }),
      expect.anything(),
    );
  });
  expect(await within(ledgersRegion).findByText("12.40")).toBeInTheDocument();
  expect(within(ledgersRegion).queryByText("3.850")).not.toBeInTheDocument();
});

it("报告详情页在存在规划跳过或不可计算节点时醒目展示汇总计数与原因列表", async () => {
  mockBaseShell();
  const base = makeReportDetailFixture();
  const detail: BacktestReportDetail = {
    ...base,
    assumptions: {
      ...base.assumptions!,
      entry_activity: [{
        workflow_id: "wf-source", workflow_name: "选股", entry_id: "entry-open", entry_name: "开盘调仓",
        runs: 2, timeouts: 0, plans: 1, skips: 2, skip_runs: 1, submitted: 1, detail_runs: 2,
        skip_reasons: [{ reason: "无可卖持仓", count: 2 }],
      }],
      planning_skip_count: 17,
      planning_skip_reasons: [
        { reason: "无可卖持仓", count: 12 },
        { reason: "涨跌停价格缺失", count: 5 },
      ],
      incomputable_node_count: 9,
      data_issue_reasons: [
        { reason: "missing_input: 成交额缺失", count: 6 },
        { reason: "timeout: 来源等待超时", count: 3 },
      ],
    },
  };
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
  vi.spyOn(api, "listBacktestOrders").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestFills").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestDividends").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestPositions").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  window.history.replaceState(null, "", "#/backtests/bt-detail-diag?tab=diagnostics");
  renderApp();

  const warnBanner = await screen.findByRole("region", { name: "假设与数据质量警示" });
  expect(within(warnBanner).getByText("规划跳过 17 次")).toBeInTheDocument();
  expect(within(warnBanner).getByText("不可计算/异常节点 9 次")).toBeInTheDocument();

  const alert = within(warnBanner).getByRole("alert");
  expect(within(alert).getByText(/规划跳过原因（共 17 次）/)).toBeInTheDocument();
  const decisions = vi.spyOn(api, "listBacktestDecisions").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  const skipList = within(alert).getByRole("list", { name: "规划跳过原因列表" });
  expect(within(skipList).getByText("无可卖持仓")).toBeInTheDocument();
  expect(within(skipList).getByText("×12")).toBeInTheDocument();
  expect(within(skipList).getByText("涨跌停价格缺失")).toBeInTheDocument();
  expect(within(skipList).getByText("×5")).toBeInTheDocument();
  await selectOption(within(alert).getByRole("combobox", { name: "按入口查看跳过原因" }), /开盘调仓/);
  expect(await within(skipList).findByText("×2")).toBeInTheDocument();
  expect(decisions).not.toHaveBeenCalled();
  fireEvent.click(within(skipList).getByRole("button", { name: /无可卖持仓/ }));
  await waitFor(() => expect(decisions).toHaveBeenCalledWith(
    detail.summary.report_id,
    expect.objectContaining({ category: "planning", workflow_id: "wf-source", entry_id: "entry-open", reason: "无可卖持仓" }),
    expect.anything(),
  ));

  expect(within(alert).getByText(/不可计算\/异常节点原因（共 9 次）/)).toBeInTheDocument();
  const issueList = within(alert).getByRole("list", { name: "数据异常原因列表" });
  expect(within(issueList).getByText("missing_input: 成交额缺失")).toBeInTheDocument();
  expect(within(issueList).getByText("×6")).toBeInTheDocument();
  expect(within(issueList).getByText("timeout: 来源等待超时")).toBeInTheDocument();
  expect(within(issueList).getByText("×3")).toBeInTheDocument();
});

it("报告详情页在诊断计数为 0 时不误报", async () => {
  mockBaseShell();
  const base = makeReportDetailFixture();
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(base);
  vi.spyOn(api, "listBacktestOrders").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestFills").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestDividends").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestPositions").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  window.history.replaceState(null, "", "#/backtests/bt-detail-zero?tab=diagnostics");
  renderApp();

  const zeroBanner = await screen.findByRole("region", { name: "假设与数据质量警示" });
  expect(within(zeroBanner).queryByText(/规划跳过/)).not.toBeInTheDocument();
  expect(within(zeroBanner).queryByText(/不可计算\/异常节点/)).not.toBeInTheDocument();
  expect(within(zeroBanner).queryByRole("alert")).not.toBeInTheDocument();

});

it("报告列表页仅对存在跳过或不可计算节点的报告展示轻量警示徽标，为 0 时不误报", async () => {
  mockBaseShell();
  const flaggedReport = makeReportSummary({
    report_id: "bt-flag-1",
    name: "存在异常的回测",
    status: "completed",
    ended_at: NOW,
    planning_skip_count: 8,
    incomputable_node_count: 4,
  });
  const cleanReport = makeReportSummary({
    report_id: "bt-clean-1",
    name: "零异常回测",
    status: "completed",
    ended_at: NOW,
    planning_skip_count: 0,
    incomputable_node_count: 0,
  });
  vi.spyOn(api, "listBacktests").mockResolvedValue({
    items: [flaggedReport, cleanReport],
    total: 2,
    refreshed_at: NOW,
  });

  window.history.replaceState(null, "", "#/backtests");
  renderApp();

  const flaggedLink = await screen.findByRole("link", { name: "存在异常的回测" });
  const flaggedRow = flaggedLink.closest("tr")!;
  expect(within(flaggedRow).getByText("规划跳过 8")).toBeInTheDocument();
  expect(within(flaggedRow).getByText("异常节点 4")).toBeInTheDocument();

  const cleanRow = screen.getByRole("link", { name: "零异常回测" }).closest("tr")!;
  expect(within(cleanRow).queryByText(/规划跳过/)).not.toBeInTheDocument();
  expect(within(cleanRow).queryByText(/异常节点/)).not.toBeInTheDocument();

});

it("报告列表服务端多状态筛选与分页支持运行中/异常多状态参数、每页条数切换、页码直跳及翻页保持运行中横幅", async () => {
  const user = userEvent.setup();
  mockBaseShell();

  const statuses: BacktestReportSummary["status"][] = [
    ...Array.from({ length: 18 }, () => "completed" as const),
    "cancelled",
    "failed",
    "interrupted",
    "running",
    "queued",
    "completed",
    "completed",
  ];
  const allReports = statuses.map((status, idx) =>
    makeReportSummary({
      report_id: `bt-p-${String(idx + 1).padStart(2, "0")}`,
      name: `分页回测报告-${String(idx + 1).padStart(2, "0")}`,
      status,
      ended_at: status === "running" || status === "queued" ? null : NOW,
      total_return: status === "completed" ? "0.0500" : null,
      ending_equity: status === "completed" ? "1050000.00" : null,
    }),
  );

  const listSpy = vi.spyOn(api, "listBacktests").mockImplementation(async (q) => {
    let filtered = [...allReports];
    if (q?.status?.length) {
      const allowed = new Set(q.status);
      filtered = filtered.filter((item) => allowed.has(item.status));
    }
    if (q?.query) {
      const needle = q.query.toLowerCase();
      filtered = filtered.filter((item) => item.name.toLowerCase().includes(needle));
    }
    const offset = q?.offset ?? 0;
    const limit = q?.limit ?? 20;
    return {
      items: filtered.slice(offset, offset + limit),
      total: filtered.length,
      refreshed_at: NOW,
    };
  });

  window.history.replaceState(null, "", "#/backtests");
  renderApp();

  expect(await screen.findByRole("link", { name: "分页回测报告-01" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "分页回测报告-25" })).not.toBeInTheDocument();
  expect(listSpy).toHaveBeenCalledWith(
    expect.objectContaining({ sort: "created_at", order: "desc", offset: 0, limit: 20 }),
    expect.anything(),
  );
  const createdHead = screen.getByRole("columnheader", { name: "报告 / 工作流" });
  expect(createdHead).toHaveAttribute("aria-sort", "descending");

  const runningBanner = await screen.findByRole("region", { name: "运行中回测任务" });
  expect(within(runningBanner).getByText("分页回测报告-22")).toBeInTheDocument();
  expect(within(runningBanner).getByText("分页回测报告-23")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "运行中" }));
  await waitFor(() => {
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ status: ["running", "queued"], offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(screen.queryByRole("link", { name: "分页回测报告-01" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "异常/失败" }));
  await waitFor(() => {
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ status: ["failed", "interrupted"], offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(await screen.findByRole("link", { name: "分页回测报告-20" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "分页回测报告-21" })).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "全部状态" }));
  expect(await screen.findByRole("link", { name: "分页回测报告-01" })).toBeInTheDocument();

  const jumpInput = screen.getByLabelText("跳转页码");
  await user.clear(jumpInput);
  await user.type(jumpInput, "2{Enter}");
  await waitFor(() => {
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 20, limit: 20 }),
      expect.anything(),
    );
  });
  expect(await screen.findByRole("link", { name: "分页回测报告-25" })).toBeInTheDocument();
  expect(within(screen.getByRole("region", { name: "运行中回测任务" })).getByText("分页回测报告-22")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "总收益率" }));
  await waitFor(() => {
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ sort: "total_return", order: "desc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(screen.getByRole("columnheader", { name: "总收益率" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );
  expect(screen.getByRole("columnheader", { name: "报告 / 工作流" })).toHaveAttribute(
    "aria-sort",
    "none",
  );

  await user.click(screen.getByRole("button", { name: "总收益率" }));
  await waitFor(() => {
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ sort: "total_return", order: "asc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(screen.getByRole("columnheader", { name: "总收益率" })).toHaveAttribute(
    "aria-sort",
    "ascending",
  );

  await user.click(screen.getByRole("button", { name: "最大回撤" }));
  await waitFor(() => {
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ sort: "max_drawdown", order: "desc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(screen.getByRole("columnheader", { name: "最大回撤" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );

  await selectOption(screen.getByRole("combobox", { name: "每页条数" }), /50 份\/页/);
  await waitFor(() => {
    expect(listSpy).toHaveBeenCalledWith(
      expect.objectContaining({ sort: "max_drawdown", order: "desc", offset: 0, limit: 50 }),
      expect.anything(),
    );
  });
  expect(await screen.findByRole("link", { name: "分页回测报告-01" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "分页回测报告-25" })).toBeInTheDocument();
}, 15_000);

it("报告分栏账本四标签页支持统一分页、每页条数切换、页码直跳及切换标签重置页码", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  const detail = makeReportDetailFixture();
  vi.spyOn(api, "getBacktestReport").mockResolvedValue({
    ...detail,
    ledger_totals: {
      ...detail.ledger_totals,
      orders: 65,
      fills: 60,
      dividends: 55,
      daily_positions: 55,
    },
  });

  const stockSec = { market: "SZ" as const, code: "000001", name: "平安银行" };
  const orders: BacktestOrderRecord[] = Array.from({ length: 65 }, (_, i) => ({
    order_id: `ord-${i + 1}`,
    plan_id: `plan-${i + 1}`,
    batch_id: `batch-${i + 1}`,
    workflow_id: "wf-alpha",
    workflow_name: `工作流委托-${String(i + 1).padStart(2, "0")}`,
    run_id: `run-${i + 1}`,
    node_id: "node-buy",
    unit_id: "u-live",
    unit_name: "主攻实盘单元",
    security: stockSec,
    side: "buy",
    trading_date: "2026-09-03",
    submitted_at: "2026-09-03T01:31:00+00:00",
    limit_price: "12.00",
    shares: 100,
    estimated_fee: "5.00",
    impediments: null,
    order: makeStubOrder({ order_id: `ord-${i + 1}` }),
  }));
  const fills: BacktestFillRecord[] = Array.from({ length: 60 }, (_, i) => ({
    fill_id: `fill-${i + 1}`,
    matches: [],
    cost_removed: "0.00",
    realized_pnl: null,
    broker_fill_id: "",
    order_id: `ord-${i + 1}`,
    plan_id: `plan-${i + 1}`,
    batch_id: `batch-${i + 1}`,
    workflow_id: "wf-alpha",
    run_id: `run-${i + 1}`,
    main_node_id: "node-buy",
    cycle_id: null,
    environment: "live",
    position: { unit_id: "u-live", security: stockSec },
    side: "buy",
    trading_date: "2026-09-03",
    filled_at: "2026-09-03T01:32:00+00:00",
    shares: 100 + i,
    price: "12.00",
    amount: "1200.00",
    fee: "5.00",
  }));
  const dividends: BacktestDividendRecord[] = Array.from({ length: 55 }, (_, i) => ({
    dividend_id: `div-${i + 1}`,
    unit_id: "u-live",
    security: stockSec,
    ex_date: `2026-09-${String((i % 28) + 1).padStart(2, "0")}`,
    base_shares: 1000 + i,
    cash_dividend_per_10: "1.00",
    bonus_shares_per_10: "0",
    cash_payout: "100.00",
    added_shares: 0,
  }));
  const positions: BacktestDailyPosition[] = Array.from({ length: 55 }, (_, i) => ({
    trading_date: `2026-09-${String((i % 28) + 1).padStart(2, "0")}`,
    unit_id: "u-live",
    unit_name: `快照单元-${String(i + 1).padStart(2, "0")}`,
    security: stockSec,
    shares: 1000,
    sellable_shares: 1000,
    cost_price: "10.00",
    valuation_price: "11.00",
    market_value: "11000.00",
    unrealized_pnl: "1000.00",
    return_rate: "0.1000",
    weight: "0.0500",
    earliest_buy_date: "2026-09-01",
    held_days: i + 1,
  }));

  const ordersSpy = vi.spyOn(api, "listBacktestOrders").mockImplementation(async (_id, q) => {
    const offset = q?.offset ?? 0;
    const limit = q?.limit ?? 50;
    return { items: orders.slice(offset, offset + limit), total: orders.length, refreshed_at: NOW };
  });
  const fillsSpy = vi.spyOn(api, "listBacktestFills").mockImplementation(async (_id, q) => {
    const offset = q?.offset ?? 0;
    const limit = q?.limit ?? 50;
    return { items: fills.slice(offset, offset + limit), total: fills.length, refreshed_at: NOW };
  });
  const dividendsSpy = vi.spyOn(api, "listBacktestDividends").mockImplementation(async (_id, q) => {
    const offset = q?.offset ?? 0;
    const limit = q?.limit ?? 50;
    return { items: dividends.slice(offset, offset + limit), total: dividends.length, refreshed_at: NOW };
  });
  const positionsSpy = vi.spyOn(api, "listBacktestPositions").mockImplementation(async (_id, q) => {
    const offset = q?.offset ?? 0;
    const limit = q?.limit ?? 50;
    return { items: positions.slice(offset, offset + limit), total: positions.length, refreshed_at: NOW };
  });

  window.history.replaceState(null, "", "#/backtests/bt-detail-1?tab=orders");
  renderApp();

  const reportNav = await screen.findByRole("navigation", { name: "回测报告导航" });
  const ledgersRegion = await screen.findByRole("region", { name: "回测交易账本明细" });
  expect(await within(ledgersRegion).findByText("工作流委托-01")).toBeInTheDocument();
  expect(ordersSpy).toHaveBeenCalledWith(
    "bt-detail-1",
    expect.objectContaining({ order: "asc", offset: 0, limit: 50 }),
    expect.anything(),
  );
  expect(within(ledgersRegion).getByRole("columnheader", { name: "提交时间" })).toHaveAttribute(
    "aria-sort",
    "ascending",
  );

  await selectOption(within(ledgersRegion).getByRole("combobox", { name: "每页条数" }), /20 条\/页/);
  await waitFor(() => {
    expect(ordersSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "asc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });

  const orderJump = within(ledgersRegion).getByLabelText("跳转页码");
  await user.clear(orderJump);
  await user.type(orderJump, "3{Enter}");
  await waitFor(() => {
    expect(ordersSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "asc", offset: 40, limit: 20 }),
      expect.anything(),
    );
  });
  expect(await within(ledgersRegion).findByText("工作流委托-41")).toBeInTheDocument();

  await user.click(within(ledgersRegion).getByRole("button", { name: "提交时间" }));
  await waitFor(() => {
    expect(ordersSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "desc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(within(ledgersRegion).getByRole("columnheader", { name: "提交时间" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );

  await user.click(within(reportNav).getByRole("button", { name: /成交明细/ }));
  await waitFor(() => {
    expect(fillsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "desc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(await within(ledgersRegion).findByRole("columnheader", { name: "成交时间" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );
  await user.click(within(ledgersRegion).getByRole("button", { name: "成交时间" }));
  await waitFor(() => {
    expect(fillsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "asc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  await user.click(within(ledgersRegion).getByRole("button", { name: "下一页" }));
  await waitFor(() => {
    expect(fillsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "asc", offset: 20, limit: 20 }),
      expect.anything(),
    );
  });

  await user.click(within(reportNav).getByRole("button", { name: /除权派息/ }));
  await waitFor(() => {
    expect(dividendsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "asc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(await within(ledgersRegion).findByRole("columnheader", { name: "除权除息日" })).toHaveAttribute(
    "aria-sort",
    "ascending",
  );
  await user.click(within(ledgersRegion).getByRole("button", { name: "除权除息日" }));
  await waitFor(() => {
    expect(dividendsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "desc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  const divJump = within(ledgersRegion).getByLabelText("跳转页码");
  await user.clear(divJump);
  await user.type(divJump, "2{Enter}");
  await waitFor(() => {
    expect(dividendsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "desc", offset: 20, limit: 20 }),
      expect.anything(),
    );
  });

  await user.click(within(reportNav).getByRole("button", { name: /每日持仓/ }));
  await waitFor(() => {
    expect(positionsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "desc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  expect(await within(ledgersRegion).findByRole("columnheader", { name: "交易日" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );
  await user.click(within(ledgersRegion).getByRole("button", { name: "交易日" }));
  await waitFor(() => {
    expect(positionsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "asc", offset: 0, limit: 20 }),
      expect.anything(),
    );
  });
  await user.click(within(ledgersRegion).getByRole("button", { name: "下一页" }));
  await waitFor(() => {
    expect(positionsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({ order: "asc", offset: 20, limit: 20 }),
      expect.anything(),
    );
  });
  expect(await within(ledgersRegion).findByText("快照单元-21")).toBeInTheDocument();
}, 15_000);

it("历史回测列表页锁定外层一屏高度并在表内采用统一滚动容器，展开单元行保持列跨度一致", async () => {
  const user = userEvent.setup();
  mockBaseShell();

  const detail = makeReportDetailFixture();
  const running = makeReportSummary({
    report_id: "bt-layout-run",
    name: "运行中回测任务",
    status: "running",
  });
  const completed = { ...detail.summary, report_id: "bt-layout-done", name: "已完成多单元报告" };

  let resolveDetail!: (value: BacktestReportDetail) => void;
  vi.spyOn(api, "listBacktests").mockResolvedValue({
    items: [running, completed],
    total: 2,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "getBacktestReport").mockImplementation(
    () =>
      new Promise<BacktestReportDetail>((resolve) => {
        resolveDetail = resolve;
      }),
  );

  window.history.replaceState(null, "", "#/backtests");
  renderApp();

  const reportLink = await screen.findByRole("link", { name: "已完成多单元报告" });
  const table = reportLink.closest("table")!;
  const tableScroll = table.parentElement!;
  const pageRoot = screen.getByRole("region", { name: "运行中回测任务" }).parentElement!;

  expect(pageRoot).toHaveClass("h-full", "min-h-0", "overflow-hidden");
  expect(screen.getByRole("region", { name: "运行中回测任务" })).toHaveClass(
    "max-h-[28vh]",
    "overflow-y-auto",
  );
  expect(table).toHaveClass("table-fixed", "min-w-[1008px]");
  expect(tableScroll).toHaveClass("w-full", "min-h-0", "flex-1", "overflow-auto");
  expect(table.querySelector("thead")).toHaveClass(
    "[&>tr:last-child>th]:shadow-[inset_0_-1px_0_var(--border-soft)]",
  );
  expect(screen.getByRole("columnheader", { name: "报告 / 工作流" })).toHaveClass(
    "sticky",
    "left-0",
    "z-20",
    "bg-table-head",
  );
  const reportRow = reportLink.closest("tr")!;
  expect(reportRow).toHaveClass("group/row");
  expect(reportLink.closest("td")).toHaveClass(
    "sticky",
    "left-0",
    "z-10",
    "bg-card",
    "group-hover/row:bg-table-row-hover",
  );
  const rangeCell = within(reportRow).getByTitle(/沪深300（SH\.000300）/);
  expect(rangeCell).toHaveTextContent("沪深300");

  const headerCount = table.querySelectorAll("thead th").length;
  expect(table.querySelectorAll("colgroup col")).toHaveLength(headerCount);

  await user.click(screen.getByRole("button", { name: "展开单元绩效 已完成多单元报告" }));
  const unitLink = await screen.findByRole("link", { name: completed.units[0]!.name });
  const unitRow = unitLink.closest("tr")!;
  const pendingSpan = Array.from(unitRow.children).reduce(
    (sum, cell) => sum + ((cell as HTMLTableCellElement).colSpan || 1),
    0,
  );
  expect(pendingSpan).toBe(headerCount);

  act(() => {
    resolveDetail({ ...detail, summary: completed });
  });
  expect(await within(unitRow).findByText("+24.10%")).toBeInTheDocument();
  const loadedSpan = Array.from(unitRow.children).reduce(
    (sum, cell) => sum + ((cell as HTMLTableCellElement).colSpan || 1),
    0,
  );
  expect(loadedSpan).toBe(headerCount);
});

it("概览展示索提诺比率与净值对数坐标切换，并按对数比例重算曲线路径", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  const detail = makeReportDetailFixture();
  detail.portfolio!.equity_curve = [
    { ...detail.portfolio!.equity_curve[0]!, trading_date: "2026-09-01", nav: "1.000000", benchmark_nav: "1.000000" },
    { ...detail.portfolio!.equity_curve[1]!, trading_date: "2026-09-28", nav: "1.500000", benchmark_nav: "1.100000" },
    { ...detail.portfolio!.equity_curve[2]!, trading_date: "2026-10-30", nav: "2.250000", benchmark_nav: "1.200000" },
  ];
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);

  window.history.replaceState(null, "", "#/backtests/bt-detail-1");
  renderApp();

  const kpiSection = await screen.findByRole("region", { name: "核心回测绩效指标" });
  expect(within(kpiSection).getByText("索提诺比率")).toBeInTheDocument();
  expect(within(kpiSection).getByText("2.85")).toBeInTheDocument();

  const navSvg = screen.getByRole("img", { name: "策略净值与对比基准曲线" });
  expect(navSvg).toHaveAttribute("data-scale", "linear");
  const linearPath = navSvg.querySelector("path[stroke='var(--sim)']")!.getAttribute("d");

  const logBtn = screen.getByRole("button", { name: "对数" });
  expect(logBtn).toHaveAttribute("aria-pressed", "false");
  await user.click(logBtn);
  expect(logBtn).toHaveAttribute("aria-pressed", "true");
  expect(navSvg).toHaveAttribute("data-scale", "log");
  const logPath = navSvg.querySelector("path[stroke='var(--sim)']")!.getAttribute("d");
  expect(logPath).not.toBe(linearPath);
  expect(within(navSvg as unknown as HTMLElement).getByText("1.00")).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "统计范围" }), /主攻实盘单元/);
  expect(within(kpiSection).getByText("索提诺比率").closest("div")!).toHaveTextContent("—");
});

it("收益与风险页展示下行波动率、20/60日自适应滚动窗口及滚动夏普曲线", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  const detail = makeReportDetailFixture();
  detail.portfolio!.risk = {
    ...detail.portfolio!.risk,
    annualized_volatility: "0.1820",
    downside_volatility: "0.1145",
    rolling: [],
    rolling_short: [
      { trading_date: "2026-10-15", return_rate: "0.0420", annualized_volatility: "0.1500", sharpe_ratio: "1.2000" },
      { trading_date: "2026-10-30", return_rate: "0.0680", annualized_volatility: "0.1650", sharpe_ratio: "1.8500" },
    ],
  };
  detail.units[0]!.risk = {
    ...detail.units[0]!.risk,
    annualized_volatility: null,
    downside_volatility: null,
    rolling: [],
    rolling_short: [],
  };
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);

  window.history.replaceState(null, "", "#/backtests/bt-detail-1?tab=risk");
  renderApp();

  expect(await screen.findByText("下行波动 11.45%")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "滚动 20 个交易日" })).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "滚动 20 日累计收益率曲线" })).toBeInTheDocument();
  expect(screen.getByText(/20 日夏普/)).toBeInTheDocument();
  expect(screen.getByText("1.85")).toBeInTheDocument();

  const metricGroup = screen.getByRole("group", { name: "滚动 20 日指标切换" });
  await user.click(within(metricGroup).getByRole("button", { name: "夏普" }));
  const sharpeSvg = await screen.findByRole("img", { name: "滚动 20 日夏普比率曲线" });
  expect(sharpeSvg.textContent).toContain("0.00");

  const windowGroup = screen.getByRole("group", { name: "滚动窗口切换" });
  await user.click(within(windowGroup).getByRole("button", { name: "60 日" }));
  expect(await screen.findByText("已收盘交易日不足 60 天，暂无完整窗口")).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "统计范围" }), /主攻实盘单元/);
  expect(await screen.findByText("下行波动 —")).toBeInTheDocument();
  expect(screen.getByText("已收盘交易日不足 20 天，暂无完整窗口")).toBeInTheDocument();
});

it("收益归因页展示收益集中度读数并支持切换节点归因，异常与执行页展示主交易节点名称与已实现盈亏", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  const detail = makeReportDetailFixture();
  detail.portfolio!.analysis = {
    ...detail.portfolio!.analysis,
    nodes: [
      {
        workflow_id: "wf-alpha",
        workflow_name: "早盘竞价主图",
        node_id: "node-buy-alpha",
        node_name: "竞价低吸买入",
        side: "buy",
        rejected: 0,
        execution: {
          submitted_order_count: 4,
          any_filled_order_count: 4,
          fully_filled_count: 4,
          partial_count: 0,
          unfilled_count: 0,
          fill_rate: "1.0",
          order_fill_rate: "1.0",
          mean_completion_rate: "1.0",
        },
        realized: {
          ...scopeAnalysis.analysis.orders,
          count: 4,
          win_count: 3,
          loss_count: 1,
          win_rate: "0.75",
          realized_pnl: "12500.00",
          avg_holding_days: "3.25",
        },
      },
      {
        workflow_id: "wf-beta",
        workflow_name: "午盘止损副图",
        node_id: "node-sell-beta",
        node_name: "",
        side: "sell",
        rejected: 1,
        execution: {
          submitted_order_count: 2,
          any_filled_order_count: 0,
          fully_filled_count: 0,
          partial_count: 0,
          unfilled_count: 2,
          fill_rate: "0",
          order_fill_rate: "0",
          mean_completion_rate: "0",
        },
        realized: null,
      },
    ],
  };
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
  vi.spyOn(api, "getBacktestAttribution").mockResolvedValue({
    start_date: "2026-09-01",
    end_date: "2026-10-30",
    opening_equity: "1500000.00",
    total_pnl: "120000.00",
    by_asset: {},
    by_unit: [],
    by_security: [],
    positive_security_count: 5,
    negative_security_count: 2,
    ex_top_one_pnl: "45000.00",
    ex_top_one_return: "0.0300",
    ex_top_three_pnl: "-15000.00",
    ex_top_three_return: "-0.0100",
    by_node: [
      {
        workflow_id: "wf-alpha",
        workflow_name: "早盘竞价主图",
        node_id: "node-buy-alpha",
        node_name: "竞价低吸买入",
        side: "buy",
        cost_removed: "200000.00",
        contribution: "0.0083",
        stats: {
          ...scopeAnalysis.analysis.orders,
          count: 4,
          win_count: 3,
          loss_count: 1,
          win_rate: "0.75",
          realized_pnl: "12500.00",
          avg_holding_days: "3.25",
        },
      },
      {
        workflow_id: "wf-beta",
        workflow_name: "午盘止损副图",
        node_id: "node-sell-beta",
        node_name: "跌破均线卖出",
        side: "sell",
        cost_removed: "100000.00",
        contribution: "-0.0020",
        stats: {
          ...scopeAnalysis.analysis.orders,
          count: 2,
          win_count: 0,
          loss_count: 2,
          win_rate: "0",
          realized_pnl: "-3000.00",
          avg_holding_days: "1.50",
        },
      },
    ],
  });

  window.history.replaceState(null, "", "#/backtests/bt-detail-1?tab=attribution");
  renderApp();

  expect(await screen.findByText("5 / 2 只")).toBeInTheDocument();
  expect(screen.getByText("+45,000.00")).toBeInTheDocument();
  expect(screen.getByText("+3.00%")).toBeInTheDocument();
  expect(screen.getByText("-15,000.00")).toBeInTheDocument();
  expect(screen.getByText("-1.00%")).toBeInTheDocument();

  const dimGroup = screen.getByRole("group", { name: "归因维度切换" });
  await user.click(within(dimGroup).getByRole("button", { name: "节点归因" }));
  const nodeList = await screen.findByRole("list", { name: "节点归因" });
  expect(within(nodeList).getByText("早盘竞价主图 / 竞价低吸买入")).toBeInTheDocument();
  expect(within(nodeList).getByText("买入")).toBeInTheDocument();
  expect(within(nodeList).getByText("+12,500.00")).toBeInTheDocument();
  expect(within(nodeList).getByText("+0.83%")).toBeInTheDocument();
  expect(within(nodeList).getByText("样本 4 笔")).toBeInTheDocument();
  expect(within(nodeList).getByText("胜率 75.00%")).toBeInTheDocument();
  expect(within(nodeList).getByText("均持有 3.25 日")).toBeInTheDocument();
  expect(within(nodeList).getByText("午盘止损副图 / 跌破均线卖出")).toBeInTheDocument();
  expect(within(nodeList).getByText("卖出")).toBeInTheDocument();

  const reportNav = screen.getByRole("navigation", { name: "回测报告导航" });
  await user.click(within(reportNav).getByRole("button", { name: /运行排查/ }));
  await user.click(await within(reportNav).findByRole("button", { name: "异常与执行" }));
  const nodesTable = await screen.findByRole("table", { name: "主交易节点执行" });
  expect(within(nodesTable).getByRole("columnheader", { name: "已实现盈亏" })).toBeInTheDocument();
  expect(within(nodesTable).getByRole("columnheader", { name: "平仓胜率" })).toBeInTheDocument();

  const buyRow = within(nodesTable).getByRole("row", { name: /早盘竞价主图 \/ 竞价低吸买入/ });
  expect(within(buyRow).getByTitle("node-buy-alpha")).toBeInTheDocument();
  expect(buyRow).toHaveTextContent("+12,500.00");
  expect(buyRow).toHaveTextContent("75.00%");

  const sellRow = within(nodesTable).getByRole("row", { name: /午盘止损副图 \/ node-sell-beta/ });
  expect(within(sellRow).getByTitle("node-sell-beta")).toBeInTheDocument();
  expect(within(sellRow).getAllByText("—")).toHaveLength(2);
});

it("交易统计持仓周期支持在报告详情中下钻成交明细与直达开平仓轮次追溯", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  const detail = makeReportDetailFixture();
  const cycleAnalysis = {
    stats: { ...scopeAnalysis.analysis.orders, count: 1, win_count: 1, win_rate: "1", realized_pnl: "1200" },
    closed: [
      {
        position: { unit_id: "u-live", security: { market: "SZ" as const, code: "000001", name: "平安银行" } },
        unit_name: "主攻实盘单元",
        opened_at: "2026-09-05T10:00:00+08:00",
        closed_at: "2026-09-12T14:30:00+08:00",
        held_days: 5,
        bought_shares: 1000,
        added_shares: 0,
        sold_shares: 1000,
        remaining_shares: 0,
        buy_fees: "5.00",
        sell_fees: "10.00",
        dividends: "0.00",
        net_pnl: "1200.00",
        return_rate: "0.1000",
        open_run_id: "run-open-99",
        open_node_id: "node-open-99",
        close_run_id: "run-close-99",
        close_node_id: "node-close-99",
      },
    ],
    holding: [],
  };
  detail.portfolio!.analysis = {
    ...detail.portfolio!.analysis,
    position_cycles: cycleAnalysis,
  };
  detail.units[0]!.analysis = {
    ...detail.units[0]!.analysis,
    position_cycles: cycleAnalysis,
  };
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
  const fillsSpy = vi.spyOn(api, "listBacktestFills").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "listBacktestRuns").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  const runDetailSpy = vi.spyOn(api, "getBacktestRun").mockResolvedValue({
    report_id: "bt-detail-1",
    workflow_id: "wf-alpha",
    workflow_name: "早盘竞价主图",
    revision_id: "a1b2c3d4e5f6",
    source_kind: "revision",
    trace_detail_state: "available",
    trigger_kind: "daily",
    run: {
      run_id: "run-open-99",
      workflow_id: "wf-alpha",
      revision_id: "a1b2c3d4e5f6",
      entry_id: "entry-1",
      node_ids: [],
      run_seconds: 1,
      result_seconds: 60,
      plan_seconds: 60,
      trigger_id: "entry-1",
      started_at: "2026-09-05T02:00:00+00:00",
      deadline: "2026-09-05T02:01:00+00:00",
      ended_at: "2026-09-05T02:00:01+00:00",
      status: "succeeded",
      chain_path: [],
      details_pruned: false,
    },
    graph: { nodes: [], edges: [], annotations: [] },
    formula_snapshots: [],
    node_results: [],
    plans: [],
    skips: [],
    orders: [],
    fills: [],
    cancels: [],
    watchlist_diffs: [],
  });

  window.history.replaceState(null, "", "#/backtests/bt-detail-1?tab=trades");
  renderApp();

  await user.click(await screen.findByRole("button", { name: "持仓周期" }));
  const cyclesTable = await screen.findByRole("table", { name: "持仓周期" });
  await user.click(within(cyclesTable).getByRole("button", { name: "SZ000001" }));
  await waitFor(() => {
    expect(fillsSpy).toHaveBeenCalledWith(
      "bt-detail-1",
      expect.objectContaining({
        unit_id: "u-live",
        symbol: "SZ.000001",
        start_date: "2026-09-05",
        end_date: "2026-09-12",
      }),
      expect.anything(),
    );
  });

  const reportNav = screen.getByRole("navigation", { name: "回测报告导航" });
  await user.click(within(reportNav).getByRole("button", { name: "交易统计" }));
  await user.click(await screen.findByRole("button", { name: "持仓周期" }));
  const cyclesTableAgain = await screen.findByRole("table", { name: "持仓周期" });
  await user.click(within(cyclesTableAgain).getByRole("button", { name: /追溯开仓轮次/ }));
  await waitFor(() => {
    expect(runDetailSpy).toHaveBeenCalledWith("bt-detail-1", "run-open-99", expect.anything());
  });
  expect(window.location.hash).toContain("tab=trace");
  expect(window.location.hash).toContain("run=run-open-99");
  expect(window.location.hash).toContain("node=node-open-99");
  expect(window.location.hash).toContain("symbol=SZ000001");
});

it("回测报告概览与四项分析视图在宽屏直接锁定一屏高度而非依赖视口高度媒体查询", async () => {
  const user = userEvent.setup();
  mockBaseShell();
  const detail = makeReportDetailFixture();
  vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
  vi.spyOn(api, "getBacktestAttribution").mockResolvedValue({
    start_date: detail.summary.start_date,
    end_date: detail.summary.end_date,
    opening_equity: "1500000.00",
    total_pnl: "276750.00",
    positive_security_count: 1,
    negative_security_count: 0,
    ex_top_one_pnl: "0.00",
    ex_top_one_return: "0.0000",
    ex_top_three_pnl: "0.00",
    ex_top_three_return: "0.0000",
    by_asset: {},
    by_unit: [],
    by_node: [],
    by_security: [],
  });

  window.history.replaceState(null, "", "#/backtests/bt-detail-1");
  const { container } = renderApp();

  const assertOneScreenContainer = () => {
    const scrollWrap = container.querySelector("div.min-h-0.flex-1.overflow-y-auto");
    expect(scrollWrap).not.toBeNull();
    const inner = scrollWrap!.firstElementChild as HTMLElement | null;
    expect(inner).not.toBeNull();
    expect(inner!.className.split(/\s+/)).toContain("xl:h-full");
    expect(inner!.className).not.toContain("min-height:");
  };

  await screen.findByRole("region", { name: "核心回测绩效指标" });
  assertOneScreenContainer();

  const reportNav = screen.getByRole("navigation", { name: "回测报告导航" });
  await user.click(within(reportNav).getByRole("button", { name: "收益与风险" }));
  await screen.findByText("回撤区间");
  assertOneScreenContainer();

  await user.click(within(reportNav).getByRole("button", { name: "日历与分期" }));
  await screen.findByText(/交易日历/);
  assertOneScreenContainer();

  await user.click(within(reportNav).getByRole("button", { name: "收益归因" }));
  await screen.findByText("证券贡献");
  assertOneScreenContainer();

  await user.click(within(reportNav).getByRole("button", { name: "交易统计" }));
  await screen.findByRole("region", { name: "卖出原单统计" });
  assertOneScreenContainer();
});

it("历史回测列表支持多选后全选当前页与批量删除，同时自动跳过运行中任务并保持单元勾选语义", async () => {
  const user = userEvent.setup();
  mockBaseShell();

  const running = makeReportSummary({
    report_id: "bt-bulk-run",
    name: "运行中策略回测",
    status: "running",
  });
  const done1 = makeReportSummary({
    report_id: "bt-bulk-done-1",
    name: "已完成双因子甲",
    status: "completed",
  });
  const done2 = makeReportSummary({
    report_id: "bt-bulk-done-2",
    name: "已完成双因子乙",
    status: "completed",
  });
  const failed = makeReportSummary({
    report_id: "bt-bulk-fail",
    name: "失败回测记录",
    status: "failed",
    status_reason: "历史行情缺失",
  });
  const cancelled = makeReportSummary({
    report_id: "bt-bulk-cancel",
    name: "已取消回测记录",
    status: "cancelled",
  });

  let currentItems = [running, done1, done2, failed, cancelled];
  vi.spyOn(api, "listBacktests").mockImplementation(async (query) => {
    let items = currentItems;
    if (query?.status?.length) {
      items = items.filter((item) => query.status!.includes(item.status));
    }
    return { items, total: items.length, refreshed_at: NOW };
  });
  const batchDeleteSpy = vi
    .spyOn(api, "batchDeleteBacktestReports")
    .mockImplementation(async ({ report_ids }) => {
      const idSet = new Set(report_ids);
      currentItems = currentItems.filter((item) => !idSet.has(item.report_id));
      return { deleted_ids: report_ids, missing_ids: [] };
    });

  window.history.replaceState(null, "", "#/backtests");
  renderApp();

  expect(await screen.findByText("已完成双因子甲")).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "勾选报告 运行中策略回测" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  expect(screen.getByRole("button", { name: "删除所选" })).toBeDisabled();
  expect(screen.queryByRole("status", { name: "已选回测报告状态" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "已选回测报告批量操作" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("checkbox", { name: "勾选报告 已完成双因子甲" }));

  const selectionStatus = screen.getByRole("status", { name: "已选回测报告状态" });
  expect(within(selectionStatus).getByText("已选 1 份报告")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "删除所选 1" })).toBeEnabled();

  const selectAllHead = screen.getByRole("checkbox", { name: "全选当前页回测报告" });
  expect(selectAllHead).toHaveAttribute("aria-checked", "mixed");

  await user.click(selectAllHead);
  expect(selectAllHead).toBeChecked();
  expect(within(selectionStatus).getByText("已选 4 份报告")).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "勾选报告 失败回测记录" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "勾选报告 已取消回测记录" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "勾选报告 运行中策略回测" })).not.toBeChecked();
  expect(screen.getByRole("button", { name: "并排对比 4" })).toBeDisabled();

  await user.click(within(selectionStatus).getByRole("button", { name: "清空勾选" }));
  expect(screen.queryByRole("status", { name: "已选回测报告状态" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "删除所选" })).toBeDisabled();

  await user.click(selectAllHead);
  await user.click(screen.getByRole("button", { name: "删除所选 4" }));

  const dialog = await screen.findByRole("alertdialog", { name: "确认删除 4 份回测报告" });
  expect(within(dialog).getByText(/已完成双因子甲/)).toBeInTheDocument();
  expect(within(dialog).getByText(/失败回测记录/)).toBeInTheDocument();
  await user.click(within(dialog).getByRole("button", { name: "确认删除" }));

  await waitFor(() => {
    expect(batchDeleteSpy).toHaveBeenCalledWith({
      report_ids: ["bt-bulk-done-1", "bt-bulk-done-2", "bt-bulk-fail", "bt-bulk-cancel"],
    });
  });
  await waitFor(() => {
    expect(screen.queryByText("已完成双因子甲")).not.toBeInTheDocument();
  });
  expect(screen.queryByRole("status", { name: "已选回测报告状态" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "删除所选" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "全选当前页回测报告" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
}, 15_000);

it("历史回测列表分页场景支持全选本页后继续全选全部匹配报告并一次批量删除", async () => {
  const user = userEvent.setup();
  mockBaseShell();

  const allReports = Array.from({ length: 23 }, (_, idx) =>
    makeReportSummary({
      report_id: `bt-page-${idx + 1}`,
      name: `分页回测报告-${idx + 1}`,
      status: idx === 22 ? "failed" : "completed",
    }),
  );
  let remaining = [...allReports];

  vi.spyOn(api, "listBacktests").mockImplementation(async (query) => {
    if (query?.status?.includes("running")) {
      return { items: [], total: 0, refreshed_at: NOW };
    }
    const offset = query?.offset ?? 0;
    const limit = query?.limit ?? 20;
    return {
      items: remaining.slice(offset, offset + limit),
      total: remaining.length,
      refreshed_at: NOW,
    };
  });
  const batchDeleteSpy = vi
    .spyOn(api, "batchDeleteBacktestReports")
    .mockImplementation(async ({ report_ids }) => {
      const idSet = new Set(report_ids);
      remaining = remaining.filter((item) => !idSet.has(item.report_id));
      return { deleted_ids: report_ids, missing_ids: [] };
    });

  window.history.replaceState(null, "", "#/backtests");
  renderApp();

  expect(await screen.findByText("分页回测报告-1")).toBeInTheDocument();

  await user.click(screen.getByRole("checkbox", { name: "全选当前页回测报告" }));
  const selectionStatus = screen.getByRole("status", { name: "已选回测报告状态" });
  expect(within(selectionStatus).getByText("已选 20 份报告")).toBeInTheDocument();

  const selectAllBtn = within(selectionStatus).getByRole("button", { name: "全选全部 23 份" });
  await user.click(selectAllBtn);

  await waitFor(() => {
    expect(within(selectionStatus).getByText("已选 23 份报告")).toBeInTheDocument();
  });
  expect(screen.getByRole("button", { name: "删除所选 23" })).toBeEnabled();

  await user.click(screen.getByRole("button", { name: "删除所选 23" }));
  const dialog = await screen.findByRole("alertdialog", { name: "确认删除 23 份回测报告" });
  expect(within(dialog).getByText(/及其他 18 份报告/)).toBeInTheDocument();
  await user.click(within(dialog).getByRole("button", { name: "确认删除" }));

  await waitFor(() => {
    expect(batchDeleteSpy).toHaveBeenCalledWith({
      report_ids: allReports.map((item) => item.report_id),
    });
  });
  expect(await screen.findByText("尚无历史回测报告")).toBeInTheDocument();
}, 15_000);
