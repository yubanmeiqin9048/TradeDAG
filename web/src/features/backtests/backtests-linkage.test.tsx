import { scopeAnalysis, dailyAnalysis } from "./analysis-fixture";
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/shared/api/client";
import {
  api,
  type BacktestComparisonResponse,
  type BacktestReportDetail,
  type BacktestReportSummary,
  type BacktestRoundSummary,
  type BacktestRunDetail,
  type CanvasReplayRunDetail,
  type CanvasReplaySessionSummary,
  type FeeRule,
  type Member,
  type MemberTrace,
  type PendingOverview,
  type Revision,
  type RunStockTrace,
  type ServiceStatus,
  type Workflow,
} from "@/shared/api/resources";
import { selectOption } from "@/test/ui";
import { toast } from "@/shared/ui/toast";
import { constantOperand, formulaOperand } from "@/features/workflow-editor/lib/graph";
import "./backtests-page";
import "@/features/workflow-list/workflows-page";
import { FakeEventSource } from "@/test/event-source";
import { renderApp } from "@/test/router";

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

const DEFAULT_FEE: FeeRule = {
  commission_rate: "0.00025",
  minimum_commission: "5",
  transfer_fee_rate: "0.00001",
  stamp_tax_rate: "0.0005",
  etf_commission_rate: "0.00025",
  etf_minimum_commission: "5",
};

const LOCKED_REVISION: Revision = {
  workflow_id: "wf-alpha",
  revision_id: "rev-locked-1",
  graph: {
    nodes: [
      {
        node_id: "t-daily",
        x: 60,
        y: 80,
        enabled: true,
        name: "早盘定时入口",
        config: {
          kind: "trigger",
          name: "早盘定时入口",
          schedule: { mode: "daily", times: ["09:30:00"] },
          run_seconds: 300,
          result_seconds: 60,
          plan_seconds: 60,
        },
      },
      {
        node_id: "n-sec",
        x: 300,
        y: 80,
        enabled: true,
        name: "历史锁定候选池",
        config: {
          kind: "securities",
          securities: [
            { market: "SH", code: "510300", name: "沪深300ETF" },
            { market: "SZ", code: "000001", name: "平安银行" },
          ],
        },
      },
      {
        node_id: "n-route",
        x: 560,
        y: 80,
        enabled: true,
        name: "涨幅分流",
        config: {
          kind: "route",
          match_mode: "exclusive",
          unit_ids: [],
          show_other: true,
          show_incomputable: true,
          rules: [
            {
              port_id: "r1",
              name: "强势突破",
              custom_name: true,
              pass_mode: "every_match",
              confirmation: { mode: "immediate", count: 1, seconds: 60 },
              condition: {
                kind: "group",
                combine: "all",
                items: [
                  {
                    kind: "compare",
                    left: formulaOperand(
                      {
                        formula_id: "f-mom",
                        outputs: ["动量分"],
                        parameters: { N: constantOperand(5) },
                        inputs: {
                          period: "day",
                          adjustment: "forward",
                          include_in_progress: true,
                          window: 20,
                        },
                      },
                      "动量分",
                    ),
                    comparison: {
                      operator: "gt",
                      threshold: { kind: "constant", value: 1, unit: "number" },
                      upper: null,
                    },
                  },
                ],
              },
            },
          ],
        },
      },
      {
        node_id: "n-trade",
        x: 860,
        y: 80,
        enabled: true,
        name: "建仓买入",
        config: {
          kind: "trade",
          action: "buy",
          unit_scope: "fixed",
          unit_ids: ["u-1"],
          sizing: {
            mode: "fixed_shares",
            value: { kind: "constant", value: 1000, unit: "shares" },
            direction: "both",
            min_delta_unit: "amount",
            scale_with_position_limit: true,
            reserve_for_remaining_quota: false,
          },
          rule: {
            priority: 0,
            pricing: { mode: "counterparty", rank: 1, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
            confirmation: "auto",
            shortage_policy: "best_effort",
          },
        },
      },
    ],
    edges: [
      {
        edge_id: "e1",
        kind: "start",
        source_node_id: "t-daily",
        source_port_id: "start",
        target_node_id: "n-sec",
        target_port_id: "start",
      },
      {
        edge_id: "e2",
        kind: "data",
        source_node_id: "n-sec",
        source_port_id: "out",
        target_node_id: "n-route",
        target_port_id: "in",
      },
      {
        edge_id: "e3",
        kind: "data",
        source_node_id: "n-route",
        source_port_id: "r1",
        target_node_id: "n-trade",
        target_port_id: "in",
      },
    ],
  },
};

function mockShellAndCatalog() {
  vi.spyOn(api, "status").mockResolvedValue(HEALTHY_STATUS);
  vi.spyOn(api, "pending").mockResolvedValue(EMPTY_PENDING);
}

function makePromotedSummary(overrides?: Partial<BacktestReportSummary>): BacktestReportSummary {
  return {
    report_id: "bt-promoted-1",
    name: "画布回放转存 · 早盘竞价主图 (2026-11-18 ~ 2026-11-19)",
    notes: "",
    origin: "canvas_replay",
    status: "completed",
    created_at: NOW,
    started_at: NOW,
    ended_at: NOW,
    status_reason: null,
    error: null,
    workflows: [
      {
        workflow_id: "wf-alpha",
        workflow_name: "早盘竞价主图",
        revision_id: "rev-locked-1",
        source_kind: "draft",
      },
    ],
    units: [
      {
        unit_id: "u-1",
        name: "主攻模拟单元",
        source_environment: "simulated",
        max_holdings: 5,
        max_single_position_pct: "0.5",
        initial_capital: "200000.00",
        fee_rule: DEFAULT_FEE,
        base_position_limit_pct: "1",
      },
    ],
    start_date: "2026-11-18",
    end_date: "2026-11-19",
    trading_days_count: 2,
    benchmark_security: { market: "SH", code: "000300", name: "沪深300" },
    matching: {
      matching_mode: "standard",
      fine_fallback: "downgrade",
      slippage_mode: "ticks",
      slippage_value: "1",
      volume_participation_cap: "0.25",
    },
    approximations: {
      book_pricing: true,
      static_facts: false,
      non_pit_sources: false,
    },
    retain_all_node_traces: true,
    progress: {
      current_trading_date: "2026-11-19",
      completed_days: 2,
      total_days: 2,
      progress: "1.0000",
      run_count: 2,
      trade_action_run_count: 1,
      order_count: 1,
      fill_count: 1,
    },
    initial_capital: "200000.00",
    ending_equity: "217000.00",
    ending_nav: "1.085000",
    total_return: "0.0850",
    cagr: "0.2200",
    max_drawdown: "0.0120",
    sharpe_ratio: "2.05",
    excess_return: "0.0530",
    planning_skip_count: 0,
    incomputable_node_count: 0,
    ...overrides,
  };
}

function makePromotedDetail(summary = makePromotedSummary()): BacktestReportDetail {
  return {
    summary,
    locked_config: {
      workflows: summary.workflows,
      formula_snapshots: [
        {
          snapshot_id: "snap-mom-1",
          run_id: "run-action-1",
          definition: {
            formula_id: "f-mom",
            name: "历史锁定动量公式",
            text: "动量分:(C/REF(C,N)-1)*100;",
            parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 60 }],
            outputs: [{ name: "动量分", kind: "number" }],
            archived: false,
            builtin: false,
          },
          use: {
            formula_id: "f-mom",
            outputs: ["动量分"],
            parameters: { N: constantOperand(5) },
            inputs: {
              period: "day",
              adjustment: "forward",
              include_in_progress: true,
              window: 20,
            },
          },
        },
      ],
      units: summary.units,
      manual_schedules: {},
      matching: summary.matching,
      approximations: summary.approximations,
      benchmark_security: summary.benchmark_security,
      retain_all_node_traces: summary.retain_all_node_traces,
    },
    benchmark_security: summary.benchmark_security,
    benchmark_available: true,
    benchmark_carried_days: [],
    intraday_cutoff: null,
    ledger_totals: {
      orders: 1,
      fills: 1,
      cancels: 0,
      dividends: 0,
      daily_positions: 1,
      runs: 2,
      trade_action_runs: 1,
    },
    assumptions: {
      approximations: summary.approximations,
      used_approximations: ["book_pricing"],
      book_pricing_count: 1,
      static_facts_count: 0,
      unknown_listing_count: 0,
      non_pit_sources_count: 0,
      coalesced_triggers: [],
      entry_activity: [],
      source_coverage: [],
      strict_rejections: 0,
      tick_series_days: [],
      minute_precision_trade_days: [],
      fine_degraded_order_count: 0,
      fine_degradations: [],
      unsettled_holdings: [],
      dividend_tax_note: "现金分红按税前全额计入回测单元可用现金，不模拟持股期限差异化红利税",
      planning_skip_count: 0,
      planning_skip_reasons: [],
      incomputable_node_count: 0,
      data_issue_reasons: [],
    },
    portfolio: {
      ...scopeAnalysis,
      scope_id: "portfolio",
      name: "组合汇总",
      initial_capital: "200000.00",
      ending_cash: "180000.00",
      ending_market_value: "37000.00",
      ending_equity: "217000.00",
      ending_nav: "1.085000",
      order_count: 1,
      fill_count: 1,
      cancelled_order_count: 0,
      dividend_count: 0,
      metrics: {
        total_return: "0.0850",
        cagr: "0.2200",
        benchmark_total_return: "0.0320",
        excess_return: "0.0530",
        max_drawdown: "0.0120",
        max_drawdown_peak_date: "2026-11-18",
        max_drawdown_trough_date: "2026-11-18",
        max_drawdown_recovery_date: "2026-11-19",
        sharpe_ratio: "2.05",
        calmar_ratio: "4.10",
        daily_win_rate: "0.5000",
        active_trading_days: 2,
        positive_trading_days: 1,
        trade_win_rate: "1.0000",
        profit_loss_ratio: null,
        closed_trade_count: 1,
        win_trade_count: 1,
        loss_trade_count: 0,
        annualized_turnover: "1.85",
        total_fees: "5.00",
        commission_fees: "5.00",
        stamp_tax_fees: "0.00",
        transfer_fees: "0.00",
        total_cash_dividend: "0.00",
      },
      equity_curve: [
        {
          trading_date: "2026-11-18",
          cash: "180000.00",
          market_value: "20000.00",
          total_equity: "200000.00",
          nav: "1.000000",
          benchmark_nav: "1.000000",
          drawdown: "0.000000",
          daily_pnl: "0.00",
          daily_return: "0.0000",
          holding_count: 1,
          order_count: 1,
          fill_count: 1,
          turnover_amount: "20000.00",
          ...dailyAnalysis,
          fee_amount: "5.00",
        },
        {
          trading_date: "2026-11-19",
          cash: "180000.00",
          market_value: "37000.00",
          total_equity: "217000.00",
          nav: "1.085000",
          benchmark_nav: "1.032000",
          drawdown: "0.000000",
          daily_pnl: "17000.00",
          daily_return: "0.0850",
          holding_count: 1,
          order_count: 0,
          fill_count: 0,
          turnover_amount: "0.00",
          ...dailyAnalysis,
          fee_amount: "0.00",
        },
      ],
      unit_config: null,
      holdings: [],
      unsettled_holdings: [],
    },
    units: [],
  };
}

afterEach(() => {
  cleanup();
  toast.clear();
  localStorage.clear();
  FakeEventSource.instances.length = 0;
  window.history.replaceState(null, "", "#/");
  vi.restoreAllMocks();
});

describe("画布回放与历史回测中心双向联动及多报告对比", () => {
  it("工作流画布回放摘要条支持一键「保存为正式报告」（含幂等重试）并无阻断跳转至对应历史回测报告详情页", async () => {
    const user = userEvent.setup();
    mockShellAndCatalog();

    const wf: Workflow = {
      workflow_id: "wf-alpha",
      name: "早盘竞价主图",
      revision_id: "rev-locked-1",
      paused: true,
      archived: false,
      live_authorized: false,
      simulated_authorized: true,
      entry_count: 1,
      live_authorized_entries: 0,
      simulated_authorized_entries: 1,
      running_entries: 0,
      run_state: "paused",
      has_draft: false,
    };

    vi.spyOn(api, "workflows").mockResolvedValue({ items: [wf], total: 1, refreshed_at: NOW });
    vi.spyOn(api, "entries").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
    vi.spyOn(api, "workflowRuns").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
    vi.spyOn(api, "revision").mockResolvedValue(LOCKED_REVISION);
    vi.spyOn(api, "strategies").mockResolvedValue([]);
    vi.spyOn(api, "units").mockResolvedValue({
      items: [
        {
          unit_id: "u-1",
          config: { name: "主攻模拟单元", max_holdings: 5, max_single_position_pct: "0.5", base_position_limit_pct: "1" },
          environment: "simulated",
          archived: false,
          cash: "200000.00",
          reserved_cash: "0.00",
          occupied_holding_quota: 0,
          cycle_id: "c-1",
          fee_rule: DEFAULT_FEE,
          blockers: [],
          submission_paused: false,
        },
      ],
      total: 1,
      refreshed_at: NOW,
    });
    vi.spyOn(api, "formulas").mockResolvedValue({
      items: [
        {
          formula_id: "f-mom",
          name: "历史锁定动量公式",
          text: "动量分:(C/REF(C,N)-1)*100;",
          parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 60 }],
          outputs: [{ name: "动量分", kind: "number" }],
          archived: false,
          builtin: false,
        },
      ],
      total: 1,
      refreshed_at: NOW,
    });
    vi.spyOn(api, "watchlists").mockResolvedValue([]);
    vi.spyOn(api, "inspectGraph").mockResolvedValue({ valid: true, issues: [], warnings: [] });
    vi.spyOn(api, "workflowDraft").mockResolvedValue({
      workflow_id: "wf-alpha",
      draft: null,
      draft_version: 0,
    });
    vi.spyOn(api, "saveWorkflowDraft").mockResolvedValue({
      workflow_id: "wf-alpha",
      base_revision_id: "rev-locked-1",
      draft_version: 1,
      updated_at: NOW,
      graph: LOCKED_REVISION.graph,
    });

    const replaySummary: CanvasReplaySessionSummary = {
      session_id: "rep-session-1",
      workflow_id: "wf-alpha",
      source_kind: "draft",
      revision_id: "rev-locked-1",
      start_date: "2026-11-18",
      end_date: "2026-11-19",
      trading_days: ["2026-11-18", "2026-11-19"],
      created_at: NOW,
      initial_capital: "200000.00",
      ending_equity: "217000.00",
      starting_nav: "1.000000",
      ending_nav: "1.085000",
      total_return: "0.0850",
      total_rounds: 1,
      trade_action_rounds: 1,
      order_count: 1,
      fill_count: 1,
      cancelled_order_count: 0,
      matching: {
        matching_mode: "standard",
        fine_fallback: "downgrade",
        slippage_mode: "ticks",
        slippage_value: "1",
        volume_participation_cap: "0.25",
      },
      assumptions: {
        approximations: { book_pricing: true, static_facts: false, non_pit_sources: false },
        used_approximations: ["book_pricing"],
        book_pricing_count: 1,
        static_facts_count: 0,
        unknown_listing_count: 0,
        non_pit_sources_count: 0,
        coalesced_triggers: [],
        entry_activity: [],
        source_coverage: [],
        strict_rejections: 0,
        tick_series_days: [],
        minute_precision_trade_days: [],
        fine_degraded_order_count: 0,
        fine_degradations: [],
        unsettled_holdings: [],
        dividend_tax_note: "现金分红按税前全额计入回测单元可用现金，不模拟持股期限差异化红利税",
        planning_skip_count: 0,
        planning_skip_reasons: [],
        incomputable_node_count: 0,
        data_issue_reasons: [],
      },
      units: [],
      portfolio_daily_snapshots: [],
      days: [
        {
          trading_date: "2026-11-18",
          ending_equity: "200000.00",
          ending_nav: "1.000000",
          round_count: 1,
          trade_action_round_count: 1,
          order_count: 1,
          fill_count: 1,
          rounds: [
            {
              run_id: "run-1",
              sequence: 1,
              workflow_id: "wf-alpha",
              revision_id: "rev-locked-1",
              trading_date: "2026-11-18",
              virtual_time: "2026-11-18T09:30:00+08:00",
              entry_id: "t-daily",
              entry_name: "早盘定时入口",
              trigger_kind: "daily",
              status: "succeeded",
              plan_count: 1,
              submitted_order_count: 1,
              skip_count: 0,
              cancel_request_count: 0,
              watchlist_change_count: 0,
              has_trade_action: true,
              problem: null,
            },
          ],
        },
      ],
      orders: [],
      plans: [],
      fills: [],
      cancels: [],
      dividends: [],
    };

    const replayRunDetail: CanvasReplayRunDetail = {
      session_id: "rep-session-1",
      workflow_id: "wf-alpha",
      revision_id: "rev-locked-1",
      run: {
        run_id: "run-1",
        workflow_id: "wf-alpha",
        entry_id: "t-daily",
        revision_id: "rev-locked-1",
        node_ids: ["n-sec", "n-route", "n-trade"],
        trigger_id: "trg-1",
        chain_path: [],
        status: "succeeded",
        started_at: "2026-11-18T09:30:00+08:00",
        ended_at: "2026-11-18T09:30:00+08:00",
        deadline: "2026-11-18T09:35:00+08:00",
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
        details_pruned: false,
      },
      trigger_kind: "daily",
      graph: LOCKED_REVISION.graph,
      formula_snapshots: [],
      node_results: [],
      plans: [],
      skips: [],
      orders: [],
      fills: [],
      cancels: [],
      watchlist_diffs: [],
    };

    vi.spyOn(api, "recentBacktestTradingDays").mockResolvedValue([
      "2024-06-03", "2024-06-04", "2024-06-05", "2024-06-06", "2024-06-07",
    ]);
    vi.spyOn(api, "startCanvasReplay").mockResolvedValue(replaySummary);
    vi.spyOn(api, "getCanvasReplayRun").mockResolvedValue(replayRunDetail);
    vi.spyOn(api, "deleteCanvasReplay").mockResolvedValue({
      workflow_id: "wf-alpha",
      session_id: "rep-session-1",
      cleared: true,
    });

    const promotedSummary = makePromotedSummary();
    const saveReportSpy = vi
      .spyOn(api, "saveCanvasReplayReport")
      .mockRejectedValueOnce(
        new ApiError(503, { code: "commit_unknown", message: "回测库写入确认超时，请重试" }),
      )
      .mockResolvedValueOnce(promotedSummary);

    const getReportSpy = vi
      .spyOn(api, "getBacktestReport")
      .mockResolvedValue(makePromotedDetail(promotedSummary));
    vi.spyOn(api, "listBacktestOrders").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

    window.history.replaceState(null, "", "#/workflows/wf-alpha");
    const { container } = renderApp();

    const secNode = await waitFor(() => {
      const el = container.querySelector("[data-canvas-node='n-sec']") as HTMLElement | null;
      expect(el).toBeTruthy();
      return el!;
    });
    fireEvent.click(secNode);
    const nodeNameInput = await screen.findByLabelText("节点名称");
    fireEvent.change(nodeNameInput, { target: { value: "草稿微调候选池" } });
    fireEvent.click(screen.getByRole("button", { name: "关闭检查器" }));

    await user.click(screen.getByRole("button", { name: "画布回放" }));
    await user.click(await screen.findByRole("button", { name: "开始回放" }));

    const strip = await screen.findByRole("region", { name: "画布回放摘要条" });
    const promoteBtn = within(strip).getByRole("button", { name: /保存为正式报告/ });
    await user.click(promoteBtn);

    expect(
      await within(strip).findByText("未收到回应，结果未知。请先核对结果，再决定是否重试。"),
    ).toBeInTheDocument();
    expect(saveReportSpy).toHaveBeenCalledTimes(1);
    const firstKey = saveReportSpy.mock.calls[0]![0];
    expect(firstKey).toBeTruthy();

    await user.click(within(strip).getByRole("button", { name: /保存为正式报告/ }));
    await waitFor(() => expect(saveReportSpy).toHaveBeenCalledTimes(2));
    expect(saveReportSpy.mock.calls[1]![0]).toBe(firstKey);
    expect(saveReportSpy.mock.calls[1]![1]).toBe("wf-alpha");
    expect(saveReportSpy.mock.calls[1]![2]).toBe("rep-session-1");

    expect(
      await screen.findByRole("heading", {
        name: "画布回放转存 · 早盘竞价主图 (2026-11-18 ~ 2026-11-19)",
      }),
    ).toBeInTheDocument();
    expect(getReportSpy).toHaveBeenCalledWith("bt-promoted-1", null, expect.anything());
    expect(screen.getByText("画布回放转存")).toBeInTheDocument();
    expect(window.location.hash).toContain("#/backtests/bt-promoted-1");
    expect(screen.getByRole("navigation", { name: "返回来源" })).toHaveTextContent(/返回 工作流/);
  }, 15_000);

  it("报告详情「运行轮次追溯」支持按交易日/工作流/触发入口/动作筛选，在锁定的原工作流修订只读画布上还原节点计数、路径检索、计算字段、排序名次与裁决依据，且不受原工作流与公式后续修改影响", async () => {
    const user = userEvent.setup();
    mockShellAndCatalog();

    const revisionSpy = vi.spyOn(api, "revision").mockResolvedValue({
      workflow_id: "wf-alpha",
      revision_id: "rev-mutated-99",
      graph: {
        nodes: [
          {
            node_id: "n-sec",
            x: 300,
            y: 80,
            enabled: true,
            name: "新版已篡改选股节点",
            config: { kind: "securities", securities: [] },
          },
        ],
        edges: [],
      },
    });
    const draftSpy = vi.spyOn(api, "workflowDraft").mockResolvedValue({
      workflow_id: "wf-alpha",
      draft: null,
      draft_version: 99,
    });
    vi.spyOn(api, "formulas").mockResolvedValue({
      items: [
        {
          formula_id: "f-mom",
          name: "新版已篡改动量公式",
          text: "动量分:0;",
          parameters: [],
          outputs: [{ name: "动量分", kind: "number" }],
          archived: false,
          builtin: false,
        },
      ],
      total: 1,
      refreshed_at: NOW,
    });

    const multiWfSummary = makePromotedSummary({
      report_id: "bt-trace-1",
      name: "双图历史锁定复盘报告",
      origin: "formal",
      workflows: [
        {
          workflow_id: "wf-alpha",
          workflow_name: "早盘竞价主图",
          revision_id: "rev-locked-1",
          source_kind: "revision",
        },
        {
          workflow_id: "wf-beta",
          workflow_name: "午盘风控副图",
          revision_id: "rev-locked-2",
          source_kind: "revision",
        },
      ],
      retain_all_node_traces: false,
    });
    const detail = makePromotedDetail(multiWfSummary);
    vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
    vi.spyOn(api, "listBacktestOrders").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

    const allRounds: BacktestRoundSummary[] = [
      {
        run_id: "run-action-1",
        sequence: 1,
        workflow_id: "wf-alpha",
        workflow_name: "早盘竞价主图",
        revision_id: "rev-locked-1",
        trading_date: "2026-11-18",
        virtual_time: "2026-11-18T09:30:00+08:00",
        entry_id: "t-daily",
        entry_name: "早盘定时入口",
        trigger_kind: "daily",
        status: "succeeded",
        plan_count: 1,
        submitted_order_count: 1,
        skip_count: 1,
        cancel_request_count: 1,
        watchlist_change_count: 0,
        has_trade_action: true,
        trace_detail_state: "available",
        problem: null,
        issue_node_count: 1,
      },
      {
        run_id: "run-skip-only",
        sequence: 2,
        workflow_id: "wf-alpha",
        workflow_name: "早盘竞价主图",
        revision_id: "rev-locked-1",
        trading_date: "2026-11-18",
        virtual_time: "2026-11-18T09:35:00+08:00",
        entry_id: "t-daily",
        entry_name: "早盘定时入口",
        trigger_kind: "daily",
        status: "succeeded",
        plan_count: 0,
        submitted_order_count: 0,
        skip_count: 2,
        cancel_request_count: 0,
        watchlist_change_count: 0,
        has_trade_action: false,
        trace_detail_state: "available",
        problem: null,
        issue_node_count: 0,
      },
      {
        run_id: "run-idle-2",
        sequence: 3,
        workflow_id: "wf-beta",
        workflow_name: "午盘风控副图",
        revision_id: "rev-locked-2",
        trading_date: "2026-11-19",
        virtual_time: "2026-11-19T13:30:00+08:00",
        entry_id: "t-noon",
        entry_name: "午盘巡检入口",
        trigger_kind: "interval",
        status: "succeeded",
        plan_count: 0,
        submitted_order_count: 0,
        skip_count: 0,
        cancel_request_count: 0,
        watchlist_change_count: 0,
        has_trade_action: false,
        trace_detail_state: "summary_only",
        problem: null,
        issue_node_count: 0,
      },
    ];

    const listRunsSpy = vi.spyOn(api, "listBacktestRuns").mockImplementation(async (_rid, q) => {
      let filtered = [...allRounds];
      if (q?.trading_date) filtered = filtered.filter((r) => r.trading_date === q.trading_date);
      if (q?.workflow_id) filtered = filtered.filter((r) => r.workflow_id === q.workflow_id);
      if (q?.has_issue) {
        filtered = filtered.filter(
          (r) => r.status !== "succeeded" || r.problem !== null || r.skip_count > 0 || r.issue_node_count > 0,
        );
      }
      if (q?.entry_id) filtered = filtered.filter((r) => r.entry_id === q.entry_id);
      if (q?.has_trade_action !== undefined && q.has_trade_action !== null) {
        filtered = filtered.filter((r) => r.has_trade_action === q.has_trade_action);
      }
      return { items: filtered, total: filtered.length, refreshed_at: NOW };
    });

    const etfSec = { market: "SH" as const, code: "510300", name: "沪深300ETF" };
    const stockSec = { market: "SZ" as const, code: "000001", name: "平安银行" };

    const actionRunDetail: BacktestRunDetail = {
      report_id: "bt-trace-1",
      workflow_id: "wf-alpha",
      workflow_name: "早盘竞价主图",
      revision_id: "rev-locked-1",
      source_kind: "revision",
      trace_detail_state: "available",
      trace_detail_notice: null,
      run: {
        run_id: "run-action-1",
        workflow_id: "wf-alpha",
        entry_id: "t-daily",
        revision_id: "rev-locked-1",
        node_ids: ["n-sec", "n-route", "n-trade"],
        trigger_id: "trg-1",
        chain_path: [],
        status: "succeeded",
        started_at: "2026-11-18T09:30:00+08:00",
        ended_at: "2026-11-18T09:30:00+08:00",
        deadline: "2026-11-18T09:35:00+08:00",
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
        details_pruned: false,
      },
      trigger_kind: "daily",
      graph: LOCKED_REVISION.graph,
      formula_snapshots: detail.locked_config.formula_snapshots,
      node_results: [
        {
          result_id: "res-sec",
          run_id: "run-action-1",
          node_id: "n-sec",
          status: "succeeded",
          input_total: 0,
          total: 2,
          skipped_total: 0,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          submission_problem: null,
          ports: [
            {
              result_id: "res-sec",
              run_id: "run-action-1",
              node_id: "n-sec",
              port_id: "out",
              status: "succeeded",
              input_total: 0,
              total: 2,
              skipped_total: 0,
              hit_ratio: null,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
        {
          result_id: "res-route",
          run_id: "run-action-1",
          node_id: "n-route",
          status: "succeeded",
          input_total: 2,
          total: 1,
          skipped_total: 1,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: ["snap-mom-1"],
          problem: null,
          submission_problem: null,
          ports: [
            {
              result_id: "res-route",
              run_id: "run-action-1",
              node_id: "n-route",
              port_id: "r1",
              status: "succeeded",
              input_total: 2,
              total: 1,
              skipped_total: 0,
              hit_ratio: 0.5,
            },
            {
              result_id: "res-route",
              run_id: "run-action-1",
              node_id: "n-route",
              port_id: "__other__",
              status: "succeeded",
              input_total: 2,
              total: 1,
              skipped_total: 0,
              hit_ratio: 0.5,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
        {
          result_id: "res-trade",
          run_id: "run-action-1",
          node_id: "n-trade",
          status: "succeeded",
          input_total: 1,
          total: 1,
          skipped_total: 0,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          submission_problem: null,
          ports: [],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
      ],
      plans: [
        {
          plan_id: "plan-etf-1",
          batch_id: "batch-1",
          position: { unit_id: "u-1", security: etfSec },
          side: "buy",
          limit_price: "3.845",
          shares: 1000,
          estimated_fee: "5.00",
          deadline: "2026-11-18T09:35:00+08:00",
          deadline_reason: null,
          status: "submitted",
          reason: null,
          environment: "simulated",
          rule: {
            priority: 0,
            pricing: { mode: "counterparty", rank: 1, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
            confirmation: "auto",
            shortage_policy: "best_effort",
          },
          fee_rule: DEFAULT_FEE,
          generated_at: "2026-11-18T09:30:00+08:00",
          main_node_id: "n-trade",
          intent_ids: ["intent-1"],
          input_ids: ["res-route"],
          source_node_ids: ["n-trade"],
          source_actions: ["buy"],
          action: "buy",
          current_shares: 0,
          target_shares: 1000,
          delta_shares: 1000,
          cycle_id: null,
          pricing_source_kind: "realtime",
          replaced_by_plan_id: null,
          same_day_sellable: true,
        },
      ],
      skips: [
        {
          intent_id: "skip-1",
          node_id: "n-trade",
          node_name: "建仓买入",
          action: "buy",
          reason: "普通股可用资金不足跳过",
          blocking_plan_id: null,
          blocking_order_id: null,
          conflicting_intent_ids: [],
          conflicting_node_ids: [],
        },
      ],
      orders: [],
      fills: [],
      cancels: [
        {
          cancel_id: "can-1",
          run_id: "run-action-1",
          workflow_id: "wf-alpha",
          node_id: "n-cancel",
          order_id: "ord-prev-1",
          unit_id: "u-1",
          security: stockSec,
          side: "buy",
          requested_at: "2026-11-18T09:22:00+08:00",
          outcome: "deferred_after_auction",
          cancelled_shares: 0,
          reason: "09:20-09:25 集合竞价禁撤窗口顺延",
        },
      ],
      watchlist_diffs: [],
    };

    vi.spyOn(api, "getBacktestRun").mockResolvedValue(actionRunDetail);

    const routeMembers: Member[] = [
      {
        subject: etfSec,
        source_ids: [],
        rank: 1,
        score: 92.4,
        sort_node_id: null,
        shares: null,
        trade_restricted: false,
        unit_ids: ["u-1"],
        holdings: [],
        computed_fields: [
          {
            source_node_id: "n-route",
            source_node_name: "涨幅分流",
            name: "动量分",
            value: 0.0325,
            unit: "percent",
            computed_at: "2026-11-18T09:30:00+08:00",
            problem: null,
          },
        ],
        evaluations: [
          {
            port_id: "r1",
            status: "matched",
            passed: true,
            streak_count: 1,
            elapsed_seconds: 0,
            hold_reason: null,
            condition: {
              kind: "compare",
              status: "matched",
              items: [],
              measurement: {
                left_value: 3.25,
                right_value: 1,
                upper_value: null,
              },
            },
          },
        ],
        stop_reason: "matched_rule",
        problem: null,
        watchlist_snapshot: null,
        order_event: null,
        open_orders: [],
        cancel_actions: [],
      },
    ];
    const portMembersSpy = vi
      .spyOn(api, "backtestRunPortMembers")
      .mockImplementation(async (_rid, _runId, nodeId, portId, kind, params) => {
        if (nodeId === "n-route" && portId === "r1" && kind === "members") {
          if (params?.offset === 100) throw new ApiError(503, { code: "read_failed", message: "成员分页读取失败" });
          return { items: routeMembers, total: 101, refreshed_at: NOW };
        }
        return { items: [], total: 0, refreshed_at: NOW };
      });

    const stockTrace: RunStockTrace = {
      run_id: "run-action-1",
      workflow_id: "wf-alpha",
      revision_id: "rev-locked-1",
      entry_id: "t-daily",
      entry_name: "早盘定时入口",
      run_status: "succeeded",
      started_at: "2026-11-18T09:30:00+08:00",
      ended_at: "2026-11-18T09:30:00+08:00",
      query: "510300",
      detail_state: "available",
      details_pruned: false,
      details_pruned_at: null,
      node_counts: [],
      formula_snapshots: detail.locked_config.formula_snapshots,
      matches: [
        {
          security: etfSec,
          visited_node_ids: ["n-sec", "n-route", "n-trade"],
          traversed_edge_ids: ["e2", "e3"],
          hops: [
            {
              result_id: "res-route",
              result_status: "succeeded",
              node_id: "n-route",
              node_name: "涨幅分流",
              node_kind: "route",
              port_id: "r1",
              member_kind: "delivered",
              trade_restricted: false,
              rank: 1,
              score: 92.4,
              computed_fields: [
                {
                  source_node_id: "n-route",
                  source_node_name: "涨幅分流",
                  name: "动量分",
                  value: 0.0325,
                  unit: "percent",
                },
              ],
              evaluations: [],
              snapshot_ids: ["snap-mom-1"],
              source_ids: [],
              holdings: [],
              unit_ids: ["u-1"],
              open_orders: [],
              cancel_actions: [],
              stop_reason: null,
              problem: null,
              watchlist_snapshot: null,
            },
          ],
          units: [
            {
              unit_id: "u-1",
              environment: "simulated",
              plans: actionRunDetail.plans,
              skips: [],
              orders: [],
              fills: [],
            },
          ],
          protected: true,
          has_member_details: true,
        },
      ],
    };
    const traceStockSpy = vi.spyOn(api, "traceBacktestRunStock").mockResolvedValue(stockTrace);

    const memberTrace: MemberTrace = {
      run_id: "run-action-1",
      revision_id: "rev-locked-1",
      subject: etfSec,
      node_ids: ["n-sec", "n-route", "n-trade"],
      edge_ids: ["e2", "e3"],
      hops: [
        {
          result_id: "res-route",
          result_status: "succeeded",
          node_id: "n-route",
          node_name: "涨幅分流",
          node_kind: "route",
          port_id: "r1",
          member_kind: "delivered",
          trade_restricted: false,
          evaluations: [],
          snapshot_ids: [],
          source_ids: [],
          holdings: [],
          computed_fields: [],
          unit_ids: [],
          open_orders: [],
          cancel_actions: [],
        },
      ],
    };
    const memberTraceSpy = vi.spyOn(api, "backtestRunMemberTrace").mockResolvedValue(memberTrace);

    window.history.replaceState(null, "", "#/backtests/bt-trace-1");
    const { container } = renderApp();

    const reportNav = await screen.findByRole("navigation", { name: "回测报告导航" });
    await user.click(within(reportNav).getByRole("button", { name: /运行排查/ }));

    const traceRegion = await screen.findByRole("region", { name: "运行轮次追溯视图" });
    const roundListRegion = within(traceRegion).getByRole("region", { name: "运行轮次列表" });
    expect(roundListRegion.parentElement).toHaveClass("min-h-0", "flex-1", "lg:overflow-hidden");
    expect(within(roundListRegion).getByText("计划 1")).toBeInTheDocument();
    expect(within(roundListRegion).getByText("委托 1")).toBeInTheDocument();
    expect(within(roundListRegion).getByText("跳过 1")).toBeInTheDocument();
    expect(within(roundListRegion).getByText("跳过 2")).toBeInTheDocument();
    expect(within(roundListRegion).getByText("撤单 1")).toBeInTheDocument();
    expect(roundListRegion).toHaveTextContent(/共\s*3\s*轮/);

    const lockedCanvas = await within(traceRegion).findByLabelText("报告锁定只读画布");
    expect(await within(lockedCanvas).findByText("历史锁定候选池")).toBeInTheDocument();
    expect(within(lockedCanvas).getByText(/历史锁定动量公式/)).toBeInTheDocument();
    expect(within(lockedCanvas).getByText("跳过 1")).toBeInTheDocument();
    expect(screen.queryByText("新版已篡改选股节点")).not.toBeInTheDocument();
    expect(screen.queryByText(/新版已篡改动量公式/)).not.toBeInTheDocument();
    expect(revisionSpy).not.toHaveBeenCalled();
    expect(draftSpy).not.toHaveBeenCalled();

    await selectOption(within(traceRegion).getByRole("combobox", { name: "按交易日筛选" }), /2026-11-18/);
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-1",
        expect.objectContaining({ trading_date: "2026-11-18" }),
        expect.anything(),
      );
    });

    await selectOption(within(traceRegion).getByRole("combobox", { name: "按工作流筛选" }), /早盘竞价主图/);
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-1",
        expect.objectContaining({ workflow_id: "wf-alpha" }),
        expect.anything(),
      );
    });

    await selectOption(within(traceRegion).getByRole("combobox", { name: "按触发入口筛选" }), /早盘定时入口/);
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-1",
        expect.objectContaining({ entry_id: "t-daily" }),
        expect.anything(),
      );
    });

    await user.click(within(traceRegion).getByRole("switch", { name: "仅看异常轮次" }));
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-1",
        expect.objectContaining({ has_issue: true }),
        expect.anything(),
      );
    });
    await user.click(within(traceRegion).getByRole("switch", { name: "仅看异常轮次" }));

    await user.click(within(traceRegion).getByRole("switch", { name: "仅看交易/撤单动作轮次" }));
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-1",
        expect.objectContaining({ has_trade_action: true }),
        expect.anything(),
      );
    });
    await waitFor(() => {
      expect(roundListRegion).toHaveTextContent(/共\s*1\s*轮/);
    });
    expect(within(roundListRegion).queryByText("跳过 2")).not.toBeInTheDocument();

    const routeCanvasNode = container.querySelector("[data-canvas-node='n-route']") as HTMLElement | null;
    expect(routeCanvasNode).toBeTruthy();
    fireEvent.click(routeCanvasNode!);

    await waitFor(() => {
      expect(portMembersSpy).toHaveBeenCalledWith(
        "bt-trace-1",
        "run-action-1",
        "n-route",
        "r1",
        "members",
        expect.anything(),
        expect.anything(),
      );
    });

    expect(await within(traceRegion).findByText("第 1 名")).toBeInTheDocument();
    expect(within(traceRegion).getByText("3.25%")).toBeInTheDocument();
    expect(within(traceRegion).getByText(/强势突破 · 满足/)).toBeInTheDocument();
    expect(within(traceRegion).getByText(/实测 3\.25 vs 1/)).toBeInTheDocument();

    await user.click(within(traceRegion).getByRole("button", { name: /路径高亮/ }));
    await waitFor(() => {
      expect(memberTraceSpy).toHaveBeenCalledWith(
        "bt-trace-1",
        "run-action-1",
        etfSec,
        expect.anything(),
      );
    });
    expect(await screen.findByTestId("replay-member-trace-pill")).toBeInTheDocument();

    const memberRegion = within(traceRegion).getByRole("region", { name: "节点出口成员明细" });
    await user.click(within(memberRegion).getByRole("button", { name: "下一页" }));
    await waitFor(() => expect(portMembersSpy).toHaveBeenCalledWith(
      "bt-trace-1", "run-action-1", "n-route", "r1", "members", { offset: 100, limit: 100, order: "asc" }, expect.anything(),
    ));
    expect(await within(traceRegion).findByText(/成员分页读取失败/)).toBeInTheDocument();
    expect(within(traceRegion).queryByText(/当前节点出口无交付成员记录/)).not.toBeInTheDocument();

    const searchInput = within(traceRegion).getByLabelText("按代码或简称追踪股票");
    await user.clear(searchInput);
    await user.type(searchInput, "510300");
    await user.click(within(traceRegion).getByRole("button", { name: "追踪" }));

    await waitFor(() => {
      expect(traceStockSpy).toHaveBeenCalledWith(
        "bt-trace-1",
        "run-action-1",
        "510300",
        expect.anything(),
      );
    });
    const floatingPanel = await screen.findByTestId("replay-stock-trace-panel");
    expect(floatingPanel).toHaveTextContent(/3\.845/);
    await user.click(within(floatingPanel).getByRole("button", { name: /关闭/ }));

    await user.click(within(traceRegion).getByRole("tab", { name: /本轮动作与跳过/ }));
    expect(await within(traceRegion).findByText(/3\.845/)).toBeInTheDocument();
    expect(within(traceRegion).getByText(/普通股可用资金不足跳过/)).toBeInTheDocument();
    expect(within(traceRegion).getByText(/禁撤窗顺延/)).toBeInTheDocument();
    expect(within(traceRegion).getByText(/09:20-09:25 集合竞价禁撤窗口顺延/)).toBeInTheDocument();
  }, 15_000);

  it("诊断样本跨页定位未保存明细的轮次与源节点，保留根因、覆盖失败说明和各节点出口计数摘要", async () => {
    const user = userEvent.setup();
    mockShellAndCatalog();

    const summary = makePromotedSummary({
      report_id: "bt-summary-only-1",
      name: "默认分级保留回测报告",
      origin: "formal",
      retain_all_node_traces: false,
    });
    const detail = makePromotedDetail(summary);
    detail.ledger_totals.runs = 52;
    detail.assumptions!.data_issues = {
      root_count: 7,
      propagation_count: 14,
      affected_day_count: 2,
      affected_security_count: 3,
      blocked_node_count: 1,
      replace_failure_count: 2,
      groups: [{
        workflow_id: "wf-alpha",
        source_node_id: "n-route",
        source_node_name: "涨幅分流",
        code: "missing_input",
        field: "sealed",
        formula_id: "builtin-limit-status",
        output: "收盘涨停",
        function: "收盘封板",
        reason: "行情字段缺失",
        root_count: 7,
        propagation_count: 14,
        affected_day_count: 2,
        affected_security_count: 3,
        blocked_node_count: 1,
        replace_failure_count: 2,
        samples: [...Array.from({ length: 6 }, (_, i) => ({
          run_id: "run-" + i,
          sequence: i + 1,
          trading_date: "2026-11-18",
          security: { market: "SH" as const, code: i % 2 ? "600519" : "600000" },
          affected_node_count: 2,
          impacts: [
            { node_id: "take", node_name: "截取", status: "partial", reason: "跳过该证券" },
            { node_id: "sort", node_name: "排序", status: "partial", reason: "跳过该证券" },
          ],
        })), {
          run_id: "run-idle-only",
          sequence: 52,
          trading_date: "2026-11-19",
          security: { market: "SZ", code: "000001", name: "平安银行" },
          affected_node_count: 3,
          impacts: [
            { node_id: "take", node_name: "截取", status: "not_computable", reason: "跳过该证券" },
            { node_id: "buy", node_name: "买入", status: "blocked", reason: "上游未完整成功" },
            { node_id: "write", node_name: "更新观察池", status: "failed", reason: "存在 1 只归属未知股票，本次覆盖失败并保留原股票池" },
          ],
        }],
      }],
    };
    vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
    vi.spyOn(api, "listBacktestOrders").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

    const idleRound: BacktestRoundSummary = {
      run_id: "run-idle-only",
      sequence: 52,
      workflow_id: "wf-alpha",
      workflow_name: "早盘竞价主图",
      revision_id: "rev-locked-1",
      trading_date: "2026-11-19",
      virtual_time: "2026-11-19T10:00:00+08:00",
      entry_id: "t-daily",
      entry_name: "早盘定时入口",
      trigger_kind: "daily",
      status: "succeeded",
      plan_count: 0,
      submitted_order_count: 0,
      skip_count: 0,
      cancel_request_count: 0,
      watchlist_change_count: 0,
      has_trade_action: false,
      trace_detail_state: "summary_only",
      problem: null,
      issue_node_count: 0,
    };
    const listRuns = vi.spyOn(api, "listBacktestRuns").mockResolvedValue({
      items: [{ ...idleRound, sequence: 51, run_id: "other", entry_name: "其他入口" }, idleRound],
      total: 52,
      refreshed_at: NOW,
    });

    const summaryOnlyRunDetail: BacktestRunDetail = {
      report_id: "bt-summary-only-1",
      workflow_id: "wf-alpha",
      workflow_name: "早盘竞价主图",
      revision_id: "rev-locked-1",
      source_kind: "revision",
      trace_detail_state: "summary_only",
      trace_detail_notice: "仅保留摘要与交易轮次依据",
      run: {
        run_id: "run-idle-only",
        workflow_id: "wf-alpha",
        entry_id: "t-daily",
        revision_id: "rev-locked-1",
        node_ids: ["n-sec", "n-route"],
        trigger_id: "trg-2",
        chain_path: [],
        status: "succeeded",
        started_at: "2026-11-19T10:00:00+08:00",
        ended_at: "2026-11-19T10:00:00+08:00",
        deadline: "2026-11-19T10:05:00+08:00",
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
        details_pruned: true,
      },
      trigger_kind: "daily",
      graph: LOCKED_REVISION.graph,
      formula_snapshots: detail.locked_config.formula_snapshots,
      node_results: [
        {
          result_id: "res-idle-sec",
          run_id: "run-idle-only",
          node_id: "n-sec",
          status: "succeeded",
          input_total: 0,
          total: 2,
          skipped_total: 0,
          deadline: "2026-11-19T10:05:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          submission_problem: null,
          ports: [
            {
              result_id: "res-idle-sec",
              run_id: "run-idle-only",
              node_id: "n-sec",
              port_id: "out",
              status: "succeeded",
              input_total: 0,
              total: 2,
              skipped_total: 0,
              hit_ratio: null,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
        {
          result_id: "res-idle-route",
          run_id: "run-idle-only",
          node_id: "n-route",
          status: "succeeded",
          input_total: 2,
          total: 2,
          skipped_total: 0,
          deadline: "2026-11-19T10:05:00+08:00",
          inputs: [],
          snapshot_ids: ["snap-mom-1"],
          problem: null,
          submission_problem: null,
          ports: [
            {
              result_id: "res-idle-route",
              run_id: "run-idle-only",
              node_id: "n-route",
              port_id: "r1",
              status: "succeeded",
              input_total: 2,
              total: 0,
              skipped_total: 0,
              hit_ratio: 0,
            },
            {
              result_id: "res-idle-route",
              run_id: "run-idle-only",
              node_id: "n-route",
              port_id: "__other__",
              status: "succeeded",
              input_total: 2,
              total: 2,
              skipped_total: 0,
              hit_ratio: 1,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
      ],
      plans: [],
      skips: [],
      orders: [],
      fills: [],
      cancels: [],
      watchlist_diffs: [],
    };
    const getRun = vi.spyOn(api, "getBacktestRun").mockResolvedValue(summaryOnlyRunDetail);
    const portMembersSpy = vi.spyOn(api, "backtestRunPortMembers");
    const stockSpy = vi.spyOn(api, "traceBacktestRunStock");

    window.history.replaceState(null, "", "#/backtests/bt-summary-only-1?tab=diagnostics");
    renderApp();

    const diagnostics = await screen.findByRole("region", { name: "假设与数据质量警示" });
    expect(diagnostics).toHaveTextContent("根因 7 次");
    expect(diagnostics).toHaveTextContent("下游传播 14 次");
    expect(within(diagnostics).getAllByRole("button", { name: /查看第 .+ 轮/ })).toHaveLength(7);
    expect(diagnostics).toHaveTextContent("节点阻断 1 次");
    expect(diagnostics).toHaveTextContent("覆盖失败 2 次");
    expect(diagnostics).toHaveTextContent("涉及 2 个交易日、3 只证券");
    expect(diagnostics).toHaveTextContent("买入 · 已阻断 · 上游未完整成功");
    expect(diagnostics).toHaveTextContent("涨幅分流");
    expect(diagnostics).toHaveTextContent("公式输出 收盘涨停");
    expect(diagnostics).toHaveTextContent("函数 收盘封板");
    expect(diagnostics).toHaveTextContent("字段 sealed");
    expect(diagnostics).toHaveTextContent("平安银行 SZ000001");
    expect(diagnostics).toHaveTextContent("2026-11-19");
    expect(diagnostics).toHaveTextContent("更新观察池 · 存在 1 只归属未知股票，本次覆盖失败并保留原股票池");
    await user.click(within(diagnostics).getByRole("button", { name: "查看第 52 轮" }));

    const traceRegion = await screen.findByRole("region", { name: "运行轮次追溯视图" });
    const noticeBanner = await within(traceRegion).findByRole("status");
    expect(listRuns).toHaveBeenCalledWith(summary.report_id, { order: "asc", offset: 50, limit: 50 }, expect.anything());
    expect(getRun).toHaveBeenCalledWith(summary.report_id, idleRound.run_id, expect.anything());
    expect(traceRegion).toHaveTextContent("平安银行 SZ000001");
    expect(traceRegion).toHaveTextContent("本次覆盖失败并保留原股票池");
    expect(noticeBanner).toHaveTextContent("仅保留摘要与交易轮次依据");
    expect(within(traceRegion).queryByLabelText("按代码或简称追踪股票")).not.toBeInTheDocument();

    expect(within(traceRegion).getByText(/入 0 · 出 2 · 跳 0/)).toBeInTheDocument();
    expect(within(traceRegion).getByText(/入 2 · 出 2 · 跳 0/)).toBeInTheDocument();

    expect(await within(traceRegion).findByText("涨幅分流 · 出口计数摘要")).toBeInTheDocument();
    expect(within(traceRegion).getByText("交付 0")).toBeInTheDocument();
    expect(within(traceRegion).getByText("交付 2")).toBeInTheDocument();
    expect(within(traceRegion).getByText("命中 100%")).toBeInTheDocument();
    expect(portMembersSpy).not.toHaveBeenCalled();
    expect(stockSpy).not.toHaveBeenCalled();
    await user.click(within(traceRegion).getByRole("switch", { name: "仅看异常节点" }));
    expect(within(traceRegion).getByText("本轮无异常或跳过节点")).toBeInTheDocument();
    await user.click(within(traceRegion).getByRole("button", { name: "显示全部节点" }));

    await user.click(within(traceRegion).getByRole("button", { name: /历史锁定候选池.*入 0 · 出 2 · 跳 0/ }));
    expect(await within(traceRegion).findByText("历史锁定候选池 · 出口计数摘要")).toBeInTheDocument();
    const reportNav = screen.getByRole("navigation", { name: "回测报告导航" });
    await user.click(within(reportNav).getByRole("button", { name: /异常与执行/ }));
    const diagnosticsAgain = await screen.findByRole("region", { name: "假设与数据质量警示" });
    await user.click(within(diagnosticsAgain).getByRole("button", { name: "查看第 52 轮" }));
    expect(await screen.findByText("涨幅分流 · 出口计数摘要")).toBeInTheDocument();
  }, 15_000);

  it("历史回测列表支持勾选 2–5 份已完成报告进入并排对比视图：高亮配置差异、绘制对齐日期轴多报告净值与基准叠加 SVG 曲线并展示核心绩效指标对比表", async () => {
    const user = userEvent.setup();
    mockShellAndCatalog();

    const r1 = makePromotedSummary({
      report_id: "bt-c1",
      name: "标准撮合基线报告",
      origin: "formal",
      status: "completed",
      start_date: "2026-09-01",
      end_date: "2026-10-30",
      trading_days_count: 38,
      total_return: "0.1845",
      cagr: "0.2620",
      max_drawdown: "0.0640",
      sharpe_ratio: "1.92",
      initial_capital: "1000000.00",
      ending_equity: "1184500.00",
    });
    const r2 = makePromotedSummary({
      report_id: "bt-c2",
      name: "精细分笔严苛费率报告",
      origin: "formal",
      status: "completed",
      start_date: "2026-09-01",
      end_date: "2026-10-30",
      trading_days_count: 38,
      matching: {
        matching_mode: "fine",
        fine_fallback: "downgrade",
        slippage_mode: "bps",
        slippage_value: "2",
        volume_participation_cap: "0.15",
      },
      approximations: {
        book_pricing: true,
        static_facts: true,
        non_pit_sources: false,
      },
      total_return: "-0.0420",
      cagr: "-0.0580",
      max_drawdown: "0.1150",
      sharpe_ratio: "-0.45",
      initial_capital: "500000.00",
      ending_equity: "479000.00",
    });
    const r3 = makePromotedSummary({
      report_id: "bt-c3",
      name: "画布转存草稿扩区报告",
      origin: "canvas_replay",
      status: "completed",
      start_date: "2026-10-15",
      end_date: "2026-11-15",
      trading_days_count: 22,
      total_return: "0.0910",
      cagr: "0.1980",
      max_drawdown: "0.0310",
      sharpe_ratio: "1.48",
      initial_capital: "1000000.00",
      ending_equity: "1091000.00",
    });
    const r4 = makePromotedSummary({ report_id: "bt-c4", name: "第四份候选报告", origin: "formal" });
    const r5 = makePromotedSummary({ report_id: "bt-c5", name: "第五份候选报告", origin: "formal" });
    const r6 = makePromotedSummary({ report_id: "bt-c6", name: "第六份候选报告", origin: "formal" });
    const rRunning = makePromotedSummary({
      report_id: "bt-running",
      name: "运行中早盘回测",
      origin: "formal",
      status: "running",
      ended_at: null,
      ending_equity: null,
      total_return: null,
    });

    vi.spyOn(api, "listBacktests").mockResolvedValue({
      items: [rRunning, r1, r2, r3, r4, r5, r6],
      total: 7,
      refreshed_at: NOW,
    });

    const buildComparisonFixture = (bench?: string | null): BacktestComparisonResponse => {
      const isChinext = bench === "SZ399006";
      const benchSec = isChinext
        ? { market: "SZ" as const, code: "399006", name: "创业板指" }
        : { market: "SH" as const, code: "000300", name: "沪深300" };
      const benchReturn = isChinext ? "0.1100" : "0.0620";
      const filled = {
        ...scopeAnalysis.analysis.execution,
        submitted_order_count: 1,
        any_filled_order_count: 1,
        fully_filled_count: 1,
        order_fill_rate: "1.0000",
        mean_completion_rate: "1.0000",
        fill_rate: "1.0000",
      };
      const fill = {
        shares: 300,
        amount: "3125.00",
        weighted_price: "10.416667",
        fees: "5.03",
        order_count: 1,
        fill_count: 1,
      };

      const m1 = {
        total_return: "0.1845",
        cagr: "0.2620",
        benchmark_total_return: benchReturn,
        excess_return: isChinext ? "0.0745" : "0.1225",
        max_drawdown: "0.0640",
        max_drawdown_peak_date: "2026-09-15",
        max_drawdown_trough_date: "2026-09-28",
        max_drawdown_recovery_date: "2026-10-16",
        sharpe_ratio: "1.92",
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
        total_cash_dividend: "800.00",
      };
      const m2 = {
        ...m1,
        total_return: "-0.0420",
        cagr: "-0.0580",
        excess_return: isChinext ? "-0.1520" : "-0.1040",
        max_drawdown: "0.1150",
        sharpe_ratio: "-0.45",
        calmar_ratio: "-0.50",
        daily_win_rate: "0.4210",
        trade_win_rate: "0.3750",
        profit_loss_ratio: "0.82",
        annualized_turnover: "5.10",
        total_fees: "2380.00",
        commission_fees: "1300.00",
        stamp_tax_fees: "990.00",
        transfer_fees: "90.00",
      };
      const m3 = {
        ...m1,
        total_return: "0.0910",
        cagr: "0.1980",
        excess_return: isChinext ? "-0.0190" : "0.0290",
        max_drawdown: "0.0310",
        sharpe_ratio: "1.48",
        calmar_ratio: "6.39",
        daily_win_rate: "0.5455",
        trade_win_rate: "0.7000",
        profit_loss_ratio: "2.60",
        annualized_turnover: "2.20",
        total_fees: "615.00",
        commission_fees: "340.00",
        stamp_tax_fees: "250.00",
        transfer_fees: "25.00",
      };

      const metricDefs: readonly [string, string][] = [
        ["total_return", "累计收益率"],
        ["cagr", "年化收益率（CAGR）"],
        ["benchmark_total_return", "基准累计收益率"],
        ["excess_return", "累计超额收益率"],
        ["max_drawdown", "最大回撤"],
        ["sharpe_ratio", "夏普比率"],
        ["calmar_ratio", "卡玛比率"],
        ["daily_win_rate", "日胜率"],
        ["trade_win_rate", "卖出原单胜率"],
        ["profit_loss_ratio", "卖出原单盈亏比"],
        ["annualized_turnover", "年化换手率"],
        ["total_fees", "累计总费用"],
        ["commission_fees", "累计佣金"],
        ["stamp_tax_fees", "累计印花税"],
        ["transfer_fees", "累计过户费"],
      ];

      return {
        benchmark_security: benchSec,
        benchmark_available: true,
        reports: [
          {
            comparison_id: r1.report_id,
            scope_id: "portfolio",
            scope_name: "组合汇总",
            summary: r1,
            locked_config: {
              workflows: r1.workflows,
              formula_snapshots: [],
              units: r1.units,
              manual_schedules: {},
              matching: r1.matching,
              approximations: r1.approximations,
              benchmark_security: r1.benchmark_security,
              retain_all_node_traces: true,
            },
            assumptions: null,
            metrics: m1,
          },
          {
            comparison_id: r2.report_id,
            scope_id: "portfolio",
            scope_name: "组合汇总",
            summary: r2,
            locked_config: {
              workflows: r2.workflows,
              formula_snapshots: [],
              units: r2.units,
              manual_schedules: {},
              matching: r2.matching,
              approximations: r2.approximations,
              benchmark_security: r2.benchmark_security,
              retain_all_node_traces: true,
            },
            assumptions: { ...makePromotedDetail(r2).assumptions!, fine_degraded_order_count: 1 },
            metrics: m2,
          },
          {
            comparison_id: r3.report_id,
            scope_id: "portfolio",
            scope_name: "组合汇总",
            summary: r3,
            locked_config: {
              workflows: r3.workflows,
              formula_snapshots: [],
              units: r3.units,
              manual_schedules: {},
              matching: r3.matching,
              approximations: r3.approximations,
              benchmark_security: r3.benchmark_security,
              retain_all_node_traces: true,
            },
            assumptions: null,
            metrics: m3,
          },
        ],
        config_diffs: [
          {
            key: "workflows",
            label: "工作流与修订版本",
            has_diff: true,
            values: {
              "bt-c1": "早盘竞价主图@rev-v100(revision)",
              "bt-c2": "早盘竞价主图@rev-v200(revision)",
              "bt-c3": "早盘竞价主图@rev-v200(draft)",
            },
          },
          {
            key: "date_range",
            label: "回测起止区间",
            has_diff: true,
            values: {
              "bt-c1": "2026-09-01 ~ 2026-10-30 (38日)",
              "bt-c2": "2026-09-01 ~ 2026-10-30 (38日)",
              "bt-c3": "2026-10-15 ~ 2026-11-15 (22日)",
            },
          },
          {
            key: "unit_capital",
            label: "回测单元与初始资金",
            has_diff: true,
            values: {
              "bt-c1": "主攻模拟单元:1000000.00",
              "bt-c2": "主攻模拟单元:500000.00",
              "bt-c3": "主攻模拟单元:1000000.00",
            },
          },
          {
            key: "fee_rules",
            label: "交易费用规则",
            has_diff: true,
            values: {
              "bt-c1": "主攻模拟单元[股佣0.00025(低5)/印0.0005/过0.00001 | ETF佣0.00025(低5)]",
              "bt-c2": "主攻模拟单元[股佣0.0005(低5)/印0.001/过0.00002 | ETF佣0.0003(低5)]",
              "bt-c3": "主攻模拟单元[股佣0.00025(低5)/印0.0005/过0.00001 | ETF佣0.00025(低5)]",
            },
          },
          {
            key: "matching_mode",
            label: "回测撮合模式",
            has_diff: true,
            values: {
              "bt-c1": "标准模式",
              "bt-c2": "精细模式(downgrade)",
              "bt-c3": "标准模式",
            },
          },
          {
            key: "slippage",
            label: "滑点配置",
            has_diff: true,
            values: {
              "bt-c1": "1 跳",
              "bt-c2": "2 bps",
              "bt-c3": "1 跳",
            },
          },
          {
            key: "volume_participation_cap",
            label: "成交量参与比例上限",
            has_diff: true,
            values: {
              "bt-c1": "25%",
              "bt-c2": "15%",
              "bt-c3": "25%",
            },
          },
          {
            key: "approximations",
            label: "历史近似开关",
            has_diff: false,
            values: {
              "bt-c1": "盘口定价=开, 静态属性=关, 非时点选股=关",
              "bt-c2": "盘口定价=开, 静态属性=关, 非时点选股=关",
              "bt-c3": "盘口定价=开, 静态属性=关, 非时点选股=关",
            },
          },
        ],
        aligned_dates: ["2026-09-01", "2026-10-15", "2026-10-30", "2026-11-15"],
        aligned_series: [
          {
            trading_date: "2026-09-01",
            benchmark_nav: "1.000000",
            nav_by_report: { "bt-c1": "1.000000", "bt-c2": "1.000000", "bt-c3": null },
            drawdown_by_report: { "bt-c1": "0.0000", "bt-c2": "0.0000", "bt-c3": null },
          },
          {
            trading_date: "2026-10-15",
            benchmark_nav: isChinext ? "1.052000" : "1.031000",
            nav_by_report: { "bt-c1": "1.112000", "bt-c2": "0.978000", "bt-c3": "1.000000" },
            drawdown_by_report: { "bt-c1": "-0.0120", "bt-c2": "-0.0850", "bt-c3": "0.0000" },
          },
          {
            trading_date: "2026-10-30",
            benchmark_nav: isChinext ? "1.089000" : "1.054000",
            nav_by_report: { "bt-c1": "1.184500", "bt-c2": "0.958000", "bt-c3": "1.046000" },
            drawdown_by_report: { "bt-c1": "0.0000", "bt-c2": "-0.1150", "bt-c3": "-0.0100" },
          },
          {
            trading_date: "2026-11-15",
            benchmark_nav: isChinext ? "1.110000" : "1.062000",
            nav_by_report: { "bt-c1": null, "bt-c2": null, "bt-c3": "1.091000" },
            drawdown_by_report: { "bt-c1": null, "bt-c2": null, "bt-c3": "0.0000" },
          },
        ],
        metric_rows: metricDefs.map(([key, label]) => ({
          key,
          label,
          values: {
            "bt-c1": m1[key as keyof typeof m1] as string | null,
            "bt-c2": m2[key as keyof typeof m2] as string | null,
            "bt-c3": m3[key as keyof typeof m3] as string | null,
          },
        })),
        execution_by_target: {
          "bt-c1": {
            ...filled,
            submitted_order_count: 2,
            unfilled_count: 1,
            order_fill_rate: "0.5",
            mean_completion_rate: "0.5",
            fill_rate: "0.4",
          },
          "bt-c2": filled,
          "bt-c3": filled,
        },
        report_quality: {
          "bt-c2": {
            planning_skip_runs: 1,
            planning_skip_rate: "0.5",
            fine_degradation_rate: "1",
            strict_rejection_rate: "0",
          },
        },
        common_period: {
          benchmark_available: true,
          execution_by_target: { "bt-c1": filled, "bt-c2": filled, "bt-c3": filled },
          outside_periods: {
            "bt-c1": [{ trading_dates: ["2026-09-01"], order_count: 1, fill_count: 0 }],
            "bt-c2": [{ trading_dates: ["2026-09-01"], order_count: 0, fill_count: 0 }],
            "bt-c3": [{ trading_dates: ["2026-11-15"], order_count: 2, fill_count: 3 }],
          },
          aligned_series: [
            {
              trading_date: "2026-10-15",
              benchmark_nav: "1.0050",
              nav_by_report: { "bt-c1": "1.0010", "bt-c2": "0.9980", "bt-c3": "1.0000" },
              drawdown_by_report: { "bt-c1": "0", "bt-c2": "-0.0020", "bt-c3": "0" },
            },
            {
              trading_date: "2026-10-30",
              benchmark_nav: isChinext ? "1.0300" : "1.0200",
              nav_by_report: { "bt-c1": "1.0660", "bt-c2": "0.9776", "bt-c3": "1.0460" },
              drawdown_by_report: { "bt-c1": "0", "bt-c2": "-0.0224", "bt-c3": "0" },
            },
          ],
          metric_rows: [
            {
              key: "initial_capital",
              label: "期初总资产",
              values: { "bt-c1": "1111163.23", "bt-c2": "489995.91", "bt-c3": "1000000" },
            },
            {
              key: "total_return",
              label: "累计收益率",
              values: { "bt-c1": "0.0660", "bt-c2": "-0.0224", "bt-c3": "0.0460" },
            },
            {
              key: "excess_return",
              label: "累计超额收益率",
              values: {
                "bt-c1": isChinext ? "0.0360" : "0.0460",
                "bt-c2": isChinext ? "-0.0524" : "-0.0424",
                "bt-c3": isChinext ? "0.0160" : "0.0260",
              },
            },
          ],
          comparable_unit_ids: ["u-1"],
          fill_comparisons: [
            {
              trading_date: "2026-10-15",
              unit_id: "u-1",
              security: { market: "SH", code: "600000", name: "浦发银行" },
              side: "buy",
              values: { "bt-c1": fill, "bt-c2": { ...fill, fill_count: 2 }, "bt-c3": fill },
              differences: ["fill_count"],
              split_only: true,
            },
            {
              trading_date: "2026-10-15",
              unit_id: "u-1",
              security: { market: "SZ", code: "000001", name: "平安银行" },
              side: "buy",
              values: { "bt-c1": fill, "bt-c2": fill, "bt-c3": fill },
              differences: [],
              split_only: false,
            },
            {
              trading_date: "2026-10-16",
              unit_id: "u-1",
              security: { market: "SH", code: "601872", name: "招商轮船" },
              side: "buy",
              values: { "bt-c1": null, "bt-c2": fill, "bt-c3": null },
              differences: ["presence"],
              split_only: false,
            },
            {
              trading_date: "2026-10-30",
              unit_id: "u-1",
              security: { market: "SH", code: "600000", name: "浦发银行" },
              side: "sell",
              values: { "bt-c1": null, "bt-c2": fill, "bt-c3": fill },
              differences: ["presence"],
              split_only: false,
            },
          ],
        },
      };
    };

    const compareSpy = vi
      .spyOn(api, "compareBacktests")
      .mockImplementation(async (body) => buildComparisonFixture(body.benchmark));

    window.history.replaceState(null, "", "#/backtests");
    renderApp();

    expect(await screen.findByText("标准撮合基线报告")).toBeInTheDocument();

    const runningCheckbox = screen.getByRole("checkbox", { name: "勾选报告 运行中早盘回测" });
    expect(runningCheckbox).toHaveAttribute("aria-disabled", "true");

    expect(screen.getByRole("button", { name: /并排对比/ })).toBeDisabled();

    await user.click(screen.getByRole("checkbox", { name: "勾选报告 标准撮合基线报告" }));
    expect(screen.getByRole("button", { name: /并排对比/ })).toBeDisabled();

    await user.click(screen.getByRole("checkbox", { name: "勾选报告 精细分笔严苛费率报告" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选报告 画布转存草稿扩区报告" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选报告 第四份候选报告" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选报告 第五份候选报告" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选报告 第六份候选报告" }));

    expect(screen.getByRole("button", { name: "并排对比 6" })).toBeDisabled();

    await user.click(screen.getByRole("checkbox", { name: "勾选报告 第四份候选报告" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选报告 第五份候选报告" }));
    await user.click(screen.getByRole("checkbox", { name: "勾选报告 第六份候选报告" }));

    const compareBtn = screen.getByRole("button", { name: /并排对比 3/ });
    expect(compareBtn).toBeEnabled();
    await user.click(compareBtn);

    await waitFor(() => {
      expect(compareSpy).toHaveBeenCalledWith(
        { report_ids: ["bt-c1", "bt-c2", "bt-c3"] },
        expect.anything(),
      );
    });

    expect(await screen.findByRole("heading", { name: /份回测报告对比/ })).toBeInTheDocument();

    const compareNav = screen.getByRole("navigation", { name: "对比视图导航" });

    const chartSvg = screen.getByRole("img", { name: "净值与基准叠加对比曲线" });
    expect(chartSvg).toBeInTheDocument();
    const hitOct15 = chartSvg.querySelector("[data-hit-date='2026-10-15']") as SVGRectElement | null;
    expect(hitOct15).toBeTruthy();
    fireEvent.mouseEnter(hitOct15!);
    expect(screen.getByText("1.1120")).toBeInTheDocument();
    expect(screen.getByText("0.9780")).toBeInTheDocument();

    const kpiSection = screen.getByRole("region", { name: "核心绩效指标并排对比" });
    expect(within(kpiSection).getByText("+18.45%")).toBeInTheDocument();
    expect(within(kpiSection).getByText("-4.20%")).toBeInTheDocument();
    expect(within(kpiSection).getByText("+9.10%")).toBeInTheDocument();
    expect(within(kpiSection).getByText("-6.40%")).toBeInTheDocument();
    expect(within(kpiSection).getByText("-11.50%")).toBeInTheDocument();
    expect(within(kpiSection).getByText("1.92")).toBeInTheDocument();
    expect(within(kpiSection).getByText("62.50%")).toBeInTheDocument();
    expect(within(kpiSection).getByText("2.15")).toBeInTheDocument();
    expect(within(kpiSection).getByText("3.40 倍")).toBeInTheDocument();
    expect(within(kpiSection).getByText("1,245.60 元")).toBeInTheDocument();

    const commonSwitch = screen.getByRole("switch", { name: "按共同完整区间比较净值和绩效" });
    await user.click(commonSwitch);
    expect(chartSvg.querySelector("[data-hit-date='2026-09-01']")).toBeNull();
    expect(chartSvg.querySelector("[data-hit-date='2026-11-15']")).toBeNull();
    expect(within(kpiSection).getByText("1,111,163.23 元")).toBeInTheDocument();
    expect(within(kpiSection).getByText("+6.60%")).toBeInTheDocument();
    expect(within(kpiSection).queryByText("+18.45%")).not.toBeInTheDocument();

    await selectOption(screen.getByRole("combobox", { name: "对比视图切换基准" }), /创业板指/);
    await waitFor(() => {
      expect(compareSpy).toHaveBeenCalledWith(
        { report_ids: ["bt-c1", "bt-c2", "bt-c3"], benchmark: "SZ399006" },
        expect.anything(),
      );
    });
    expect(await within(kpiSection).findByText("+3.60%")).toBeInTheDocument();
    await user.click(commonSwitch);
    expect(within(kpiSection).getByText("+7.45%")).toBeInTheDocument();

    await user.click(within(compareNav).getByRole("button", { name: "执行质量" }));
    const execution = await screen.findByRole("region", { name: "原单执行" });
    const quality = screen.getByRole("region", { name: "全报告执行质量" });
    expect(within(execution).getByText("40.00%")).toBeInTheDocument();
    expect(within(quality).getByText("1 / 2")).toBeInTheDocument();
    const executionSwitch = screen.getByRole("switch", { name: "按共同完整区间比较原单执行" });
    await user.click(executionSwitch);
    expect(within(execution).queryByText("40.00%")).not.toBeInTheDocument();
    expect(within(execution).getAllByText("1 / 1")).toHaveLength(3);
    expect(within(quality).getByText("50.00%")).toBeInTheDocument();
    expect(within(quality).getByText("100.00%")).toBeInTheDocument();
    await user.click(executionSwitch);

    await user.click(within(compareNav).getByRole("button", { name: /配置差异/ }));
    const diffSection = await screen.findByRole("region", { name: "配置差异对比" });
    expect(within(diffSection).getByText("早盘竞价主图@rev-v100(revision)")).toBeInTheDocument();
    expect(within(diffSection).getByText("早盘竞价主图@rev-v200(draft)")).toBeInTheDocument();
    expect(within(diffSection).getByText("精细模式(downgrade)")).toBeInTheDocument();
    expect(within(diffSection).getByText("2 bps")).toBeInTheDocument();
    expect(within(diffSection).getByText("15%")).toBeInTheDocument();
    expect(within(diffSection).getAllByText("不同").length).toBe(7);
    expect(within(diffSection).getByText("一致")).toBeInTheDocument();

    await user.click(within(diffSection).getByRole("switch", { name: "仅看配置差异项" }));
    expect(within(diffSection).queryByText("历史近似开关")).not.toBeInTheDocument();
    await user.click(within(diffSection).getByRole("switch", { name: "仅看配置差异项" }));
    expect(within(diffSection).getByText("历史近似开关")).toBeInTheDocument();

    await user.click(within(compareNav).getByRole("button", { name: /成交差异/ }));
    const fillSection = await screen.findByRole("region", { name: "成交差异对比" });
    expect(within(fillSection).getByText("共同区间外")).toBeInTheDocument();
    expect(within(fillSection).getByText(/2 单 · 成交 3 笔/)).toHaveTextContent("2026-11-15");
    expect(within(fillSection).getByText(/1 单 · 成交 0 笔/)).toHaveTextContent("2026-09-01");
    expect(within(fillSection).getByText("2026-10-15")).toBeInTheDocument();
    expect(within(fillSection).getByText("2026-10-16")).toBeInTheDocument();
    expect(within(fillSection).queryByText("2026-10-30")).not.toBeInTheDocument();
    expect(within(fillSection).getAllByText("平安银行").length).toBeGreaterThan(0);
    expect(within(fillSection).getByText("招商轮船")).toBeInTheDocument();
    expect(within(fillSection).getByText("独有")).toBeInTheDocument();

    await user.click(within(fillSection).getByRole("switch", { name: "仅看成交差异" }));
    expect(within(fillSection).queryByText("2026-10-15")).not.toBeInTheDocument();
    expect(within(fillSection).getByText("2026-10-16")).toBeInTheDocument();

    await user.click(within(fillSection).getByRole("button", { name: "含同股量价" }));
    expect(within(fillSection).getByText("2026-10-15")).toBeInTheDocument();
    expect(within(fillSection).getByText(/另有 1 项一致/)).toBeInTheDocument();

    await user.click(within(fillSection).getByRole("button", { name: /展开 2026-10-15/ }));
    expect(within(fillSection).getByText("仅拆分不同 · 成交笔数")).toBeInTheDocument();
    expect(within(fillSection).getAllByText("10.416667")).toHaveLength(3);
    expect(within(fillSection).getAllByText("3,125.00")).toHaveLength(3);

    await user.click(within(fillSection).getByRole("button", { name: "卖出" }));
    expect(within(fillSection).getByText("2026-10-30")).toBeInTheDocument();
    expect(within(fillSection).queryByText("2026-10-16")).not.toBeInTheDocument();
    await user.click(within(fillSection).getByRole("button", { name: /展开 2026-10-30/ }));
    expect(within(fillSection).getByText("部分对象无成交")).toBeInTheDocument();

    const refresh = screen.getByRole("button", { name: "刷新回测对比数据" });
    const unavailable = buildComparisonFixture("SZ399006");
    compareSpy.mockResolvedValueOnce({
      ...unavailable,
      common_period: { ...unavailable.common_period!, comparable_unit_ids: [], fill_comparisons: [] },
    });
    await user.click(refresh);
    expect(await screen.findByText(/没有标识相同的回测单元/)).toBeInTheDocument();
    expect(screen.getByText(/成交不可比/)).toHaveTextContent("主攻模拟单元");
    compareSpy.mockResolvedValueOnce({ ...unavailable, common_period: null });
    await waitFor(() => expect(refresh).toBeEnabled());
    await user.click(refresh);
    expect(await screen.findByText(/没有共同完整交易区间/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "成交差异对比" })).not.toBeInTheDocument();
    const kpiSectionAfter = await screen.findByRole("region", { name: "核心绩效指标并排对比" });
    expect(within(kpiSectionAfter).getByText("+7.45%")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /返回报告列表/ }));
    expect(await screen.findByText("标准撮合基线报告")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "并排对比" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "勾选报告 标准撮合基线报告" })).not.toBeChecked();
  }, 15_000);

  it("运行轮次追溯左栏轮次列表与右栏节点成员明细支持独立紧凑分页、每页条数切换与页码直跳", async () => {
    const user = userEvent.setup();
    mockShellAndCatalog();

    const summary = makePromotedSummary({
      report_id: "bt-trace-page-1",
      name: "追溯分页测试报告",
      origin: "formal",
    });
    const detail = makePromotedDetail(summary);
    vi.spyOn(api, "getBacktestReport").mockResolvedValue(detail);
    vi.spyOn(api, "listBacktestOrders").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

    const allRounds: BacktestRoundSummary[] = Array.from({ length: 60 }, (_, idx) => ({
      run_id: `run-p-${idx + 1}`,
      sequence: idx + 1,
      workflow_id: "wf-alpha",
      workflow_name: "早盘竞价主图",
      revision_id: "rev-locked-1",
      trading_date: "2026-11-18",
      virtual_time: "2026-11-18T09:30:00+08:00",
      entry_id: `entry-${idx + 1}`,
      entry_name: `入口轮次-${String(idx + 1).padStart(2, "0")}`,
      trigger_kind: "daily",
      status: "succeeded",
      plan_count: 0,
      submitted_order_count: 0,
      skip_count: 0,
      cancel_request_count: 0,
      watchlist_change_count: 0,
      has_trade_action: false,
      trace_detail_state: "available",
      problem: null,
      issue_node_count: 0,
    }));

    const listRunsSpy = vi.spyOn(api, "listBacktestRuns").mockImplementation(async (_rid, q) => {
      const ordered = q?.order === "desc" ? [...allRounds].reverse() : allRounds;
      const offset = q?.offset ?? 0;
      const limit = q?.limit ?? 50;
      return {
        items: ordered.slice(offset, offset + limit),
        total: ordered.length,
        refreshed_at: NOW,
      };
    });

    const allMembers: Member[] = Array.from({ length: 220 }, (_, idx) => ({
      subject: {
        market: "SZ" as const,
        code: String(idx + 1).padStart(6, "0"),
        name: `测试标的-${String(idx + 1).padStart(3, "0")}`,
      },
      source_ids: [],
      rank: idx + 1,
      score: 100 - idx * 0.1,
      sort_node_id: null,
      shares: null,
      trade_restricted: false,
      unit_ids: ["u-1"],
      holdings: [],
      computed_fields: [],
      outputs: {},
      evaluations: [],
      stop_reason: null,
      problem: null,
      watchlist_snapshot: null,
      order_event: null,
      open_orders: [],
      cancel_actions: [],
    }));

    vi.spyOn(api, "getBacktestRun").mockImplementation(async (_rid, runId) => ({
      report_id: "bt-trace-page-1",
      workflow_id: "wf-alpha",
      workflow_name: "早盘竞价主图",
      revision_id: "rev-locked-1",
      source_kind: "revision",
      trace_detail_state: "available",
      trace_detail_notice: null,
      run: {
        run_id: runId,
        workflow_id: "wf-alpha",
        entry_id: "t-daily",
        revision_id: "rev-locked-1",
        node_ids: ["n-route"],
        trigger_id: "trg-p",
        chain_path: [],
        status: "succeeded",
        started_at: "2026-11-18T09:30:00+08:00",
        ended_at: "2026-11-18T09:30:00+08:00",
        deadline: "2026-11-18T09:35:00+08:00",
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
        details_pruned: false,
      },
      trigger_kind: "daily",
      graph: LOCKED_REVISION.graph,
      formula_snapshots: [],
      node_results: [
        {
          result_id: `res-${runId}`,
          run_id: runId,
          node_id: "n-route",
          status: "succeeded",
          input_total: 220,
          total: 220,
          skipped_total: 0,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          submission_problem: null,
          ports: [
            {
              result_id: `res-${runId}`,
              run_id: runId,
              node_id: "n-route",
              port_id: "r1",
              status: "succeeded",
              input_total: 220,
              total: 220,
              skipped_total: 0,
              hit_ratio: 1,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
      ],
      plans: [],
      skips: [],
      orders: [],
      fills: [],
      cancels: [],
      watchlist_diffs: [],
    }));

    const portMembersSpy = vi
      .spyOn(api, "backtestRunPortMembers")
      .mockImplementation(async (_rid, _runId, _nodeId, _portId, _kind, params) => {
        const ordered = params?.order === "desc" ? [...allMembers].reverse() : allMembers;
        const offset = params?.offset ?? 0;
        const limit = params?.limit ?? 100;
        return {
          items: ordered.slice(offset, offset + limit),
          total: ordered.length,
          refreshed_at: NOW,
        };
      });

    window.history.replaceState(null, "", "#/backtests/bt-trace-page-1");
    renderApp();

    const reportNav = await screen.findByRole("navigation", { name: "回测报告导航" });
    await user.click(within(reportNav).getByRole("button", { name: /运行排查/ }));

    const traceRegion = await screen.findByRole("region", { name: "运行轮次追溯视图" });
    const roundListRegion = within(traceRegion).getByRole("region", { name: "运行轮次列表" });
    expect(await within(roundListRegion).findByText("入口轮次-01")).toBeInTheDocument();
    expect(listRunsSpy).toHaveBeenCalledWith(
      "bt-trace-page-1",
      expect.objectContaining({ order: "asc", offset: 0, limit: 50 }),
      expect.anything(),
    );

    const roundJump = within(roundListRegion).getByLabelText("跳转页码");
    await user.clear(roundJump);
    await user.type(roundJump, "2{Enter}");
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-page-1",
        expect.objectContaining({ order: "asc", offset: 50, limit: 50 }),
        expect.anything(),
      );
    });
    expect(await within(roundListRegion).findByText("入口轮次-51")).toBeInTheDocument();

    await user.click(
      within(roundListRegion).getByRole("button", { name: "当前顺序，点击切换为倒序" }),
    );
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-page-1",
        expect.objectContaining({ order: "desc", offset: 0, limit: 50 }),
        expect.anything(),
      );
    });
    expect(await within(roundListRegion).findByText("入口轮次-60")).toBeInTheDocument();

    await user.click(
      within(roundListRegion).getByRole("button", { name: "当前倒序，点击切换为顺序" }),
    );
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-page-1",
        expect.objectContaining({ order: "asc", offset: 0, limit: 50 }),
        expect.anything(),
      );
    });

    await selectOption(within(roundListRegion).getByRole("combobox", { name: "每页条数" }), /20 轮\/页/);
    await waitFor(() => {
      expect(listRunsSpy).toHaveBeenCalledWith(
        "bt-trace-page-1",
        expect.objectContaining({ order: "asc", offset: 0, limit: 20 }),
        expect.anything(),
      );
    });
    expect(await within(roundListRegion).findByText("入口轮次-01")).toBeInTheDocument();

    const memberRegion = await within(traceRegion).findByRole("region", { name: "节点出口成员明细" });
    expect(await within(memberRegion).findByText("测试标的-001")).toBeInTheDocument();
    expect(portMembersSpy).toHaveBeenCalledWith(
      "bt-trace-page-1",
      "run-p-1",
      "n-route",
      "r1",
      "members",
      { offset: 0, limit: 100, order: "asc" },
      expect.anything(),
    );

    const memberJump = within(memberRegion).getByLabelText("跳转页码");
    await user.clear(memberJump);
    await user.type(memberJump, "2{Enter}");
    await waitFor(() => {
      expect(portMembersSpy).toHaveBeenCalledWith(
        "bt-trace-page-1",
        "run-p-1",
        "n-route",
        "r1",
        "members",
        { offset: 100, limit: 100, order: "asc" },
        expect.anything(),
      );
    });
    expect(await within(memberRegion).findByText("测试标的-101")).toBeInTheDocument();

    await user.click(
      within(memberRegion).getByRole("button", { name: "当前顺序，点击切换为倒序" }),
    );
    await waitFor(() => {
      expect(portMembersSpy).toHaveBeenCalledWith(
        "bt-trace-page-1",
        "run-p-1",
        "n-route",
        "r1",
        "members",
        { offset: 0, limit: 100, order: "desc" },
        expect.anything(),
      );
    });
    expect(await within(memberRegion).findByText("测试标的-220")).toBeInTheDocument();

    await user.click(
      within(memberRegion).getByRole("button", { name: "当前倒序，点击切换为顺序" }),
    );
    await waitFor(() => {
      expect(portMembersSpy).toHaveBeenCalledWith(
        "bt-trace-page-1",
        "run-p-1",
        "n-route",
        "r1",
        "members",
        { offset: 0, limit: 100, order: "asc" },
        expect.anything(),
      );
    });

    await selectOption(within(memberRegion).getByRole("combobox", { name: "每页条数" }), /200 项\/页/);
    await waitFor(() => {
      expect(portMembersSpy).toHaveBeenCalledWith(
        "bt-trace-page-1",
        "run-p-1",
        "n-route",
        "r1",
        "members",
        { offset: 0, limit: 200, order: "asc" },
        expect.anything(),
      );
    });
    expect(await within(memberRegion).findByText("测试标的-001")).toBeInTheDocument();
    expect(within(memberRegion).getByText("测试标的-200")).toBeInTheDocument();
  }, 15_000);

  it("多报告对比绩效表支持索提诺比率、对照基线切换与相对差值着色、按本金一致与否区分绝对金额最优值高亮", async () => {
    const user = userEvent.setup();
    mockShellAndCatalog();

    const makeCompareReport = (id: string, name: string, initialCapital: string, endingEquity: string) => {
      const summary = makePromotedSummary({
        report_id: id,
        name,
        origin: "formal",
        status: "completed",
        start_date: "2026-09-01",
        end_date: "2026-10-30",
        initial_capital: initialCapital,
        ending_equity: endingEquity,
      });
      return {
        comparison_id: id,
        scope_id: "portfolio",
        scope_name: "组合汇总",
        summary,
        locked_config: {
          workflows: summary.workflows,
          formula_snapshots: [],
          units: summary.units,
          manual_schedules: {},
          matching: summary.matching,
          approximations: summary.approximations,
          benchmark_security: summary.benchmark_security,
          retain_all_node_traces: true,
        },
        assumptions: null,
        metrics: {
          total_return: "0.1000",
          cagr: "0.1500",
          benchmark_total_return: "0.0500",
          excess_return: "0.0500",
          max_drawdown: "0.0500",
          max_drawdown_peak_date: "2026-09-15",
          max_drawdown_trough_date: "2026-09-20",
          max_drawdown_recovery_date: "2026-09-30",
          sharpe_ratio: "1.50",
          sortino_ratio: "2.10",
          calmar_ratio: "3.00",
          daily_win_rate: "0.5500",
          active_trading_days: 38,
          positive_trading_days: 21,
          trade_win_rate: "0.6000",
          profit_loss_ratio: "1.80",
          closed_trade_count: 10,
          win_trade_count: 6,
          loss_trade_count: 4,
          annualized_turnover: "2.50",
          total_fees: "1000.00",
          commission_fees: "600.00",
          stamp_tax_fees: "350.00",
          transfer_fees: "50.00",
          total_cash_dividend: "0.00",
        },
      };
    };

    const makeResponse = (sameCapital: boolean, reportIds: [string, string, string] = ["bt-m1", "bt-m2", "bt-m3"]): BacktestComparisonResponse => {
      const [id1, id2, id3] = reportIds;
      const cap1 = "1000000.00";
      const cap2 = sameCapital ? "1000000.00" : "500000.00";
      const cap3 = "1000000.00";
      const end1 = "1184500.00";
      const end2 = sameCapital ? "958000.00" : "479000.00";
      const end3 = "1210000.00";
      const r1 = makeCompareReport(id1, "策略基线甲", cap1, end1);
      const r2 = makeCompareReport(id2, "策略对照乙", cap2, end2);
      const r3 = makeCompareReport(id3, "策略稳健丙", cap3, end3);
      return {
        benchmark_security: { market: "SH", code: "000300", name: "沪深300" },
        benchmark_available: true,
        reports: [r1, r2, r3],
        config_diffs: [],
        aligned_dates: ["2026-09-01", "2026-10-30"],
        aligned_series: [
          {
            trading_date: "2026-09-01",
            benchmark_nav: "1.000000",
            nav_by_report: { [id1]: "1.000000", [id2]: "1.000000", [id3]: "1.000000" },
            drawdown_by_report: { [id1]: "0.0000", [id2]: "0.0000", [id3]: "0.0000" },
          },
          {
            trading_date: "2026-10-30",
            benchmark_nav: "1.050000",
            nav_by_report: { [id1]: "1.184500", [id2]: "0.958000", [id3]: "1.210000" },
            drawdown_by_report: { [id1]: "-0.0640", [id2]: "-0.1150", [id3]: "-0.0310" },
          },
        ],
        metric_rows: [
          { key: "initial_capital", label: "起始本金", values: { [id1]: cap1, [id2]: cap2, [id3]: cap3 } },
          { key: "ending_equity", label: "期末总资产", values: { [id1]: end1, [id2]: end2, [id3]: end3 } },
          { key: "total_return", label: "累计收益率", values: { [id1]: "0.1845", [id2]: "-0.0420", [id3]: "0.2100" } },
          { key: "benchmark_total_return", label: "基准累计收益率", values: { [id1]: "0.0500", [id2]: "0.0500", [id3]: "0.0500" } },
          { key: "max_drawdown", label: "最大回撤", values: { [id1]: "0.0640", [id2]: "0.1150", [id3]: "0.0310" } },
          { key: "sharpe_ratio", label: "夏普比率", values: { [id1]: "1.92", [id2]: "-0.45", [id3]: "2.40" } },
          { key: "sortino_ratio", label: "索提诺比率", values: { [id1]: "2.854", [id2]: "1.200", [id3]: "3.104" } },
          { key: "annualized_turnover", label: "年化换手率", values: { [id1]: "3.40", [id2]: "5.10", [id3]: "2.20" } },
          { key: "total_fees", label: "累计总费用", values: { [id1]: "1245.60", [id2]: "2380.00", [id3]: "615.00" } },
        ],
        execution_by_target: {
          [id1]: scopeAnalysis.analysis.execution,
          [id2]: scopeAnalysis.analysis.execution,
          [id3]: scopeAnalysis.analysis.execution,
        },
        report_quality: {},
        common_period: null,
      };
    };

    const compareSpy = vi
      .spyOn(api, "compareBacktests")
      .mockResolvedValueOnce(makeResponse(false))
      .mockResolvedValueOnce(makeResponse(true))
      .mockResolvedValueOnce(makeResponse(true, ["bt-m1", "bt-m4", "bt-m3"]));

    window.history.replaceState(null, "", "#/backtests/compare?ids=bt-m1,bt-m2,bt-m3");
    renderApp();

    const kpiSection = await screen.findByRole("region", { name: "核心绩效指标并排对比" });
    const rowByLabel = (label: string) => {
      const cell = within(kpiSection).getByText(label);
      return cell.closest("tr")!;
    };

    const headers = within(kpiSection).getAllByRole("columnheader");
    expect(within(headers[1]!).getByText("基线")).toBeInTheDocument();
    expect(within(headers[2]!).queryByText("基线")).not.toBeInTheDocument();
    expect(within(headers[3]!).queryByText("基线")).not.toBeInTheDocument();

    const sortinoCells = within(rowByLabel("索提诺比率")).getAllByRole("cell");
    expect(within(sortinoCells[1]!).getByText("2.85")).toBeInTheDocument();
    expect(sortinoCells[1]!.querySelector("[data-delta]")).toBeNull();
    expect(within(sortinoCells[2]!).getByText("1.20")).toBeInTheDocument();
    const sortinoDelta2 = sortinoCells[2]!.querySelector("[data-delta]")!;
    expect(sortinoDelta2).toHaveTextContent("Δ -1.65");
    expect(sortinoDelta2).toHaveClass("text-loss-fg");
    expect(within(sortinoCells[3]!).getByText("3.10")).toBeInTheDocument();
    expect(sortinoCells[3]!).toHaveAttribute("data-best", "true");
    expect(sortinoCells[3]!).toHaveClass("bg-gain/[.06]");
    const sortinoDelta3 = sortinoCells[3]!.querySelector("[data-delta]")!;
    expect(sortinoDelta3).toHaveTextContent("Δ +0.25");
    expect(sortinoDelta3).toHaveClass("text-gain-fg");

    const ddCells = within(rowByLabel("最大回撤")).getAllByRole("cell");
    expect(ddCells[3]!).toHaveAttribute("data-best", "true");
    const ddDelta2 = ddCells[2]!.querySelector("[data-delta]")!;
    expect(ddDelta2).toHaveTextContent("Δ +5.10%");
    expect(ddDelta2).toHaveClass("text-loss-fg");
    const ddDelta3 = ddCells[3]!.querySelector("[data-delta]")!;
    expect(ddDelta3).toHaveTextContent("Δ -3.30%");
    expect(ddDelta3).toHaveClass("text-gain-fg");

    const benchCells = within(rowByLabel("基准累计收益率")).getAllByRole("cell");
    expect(benchCells[2]!.querySelector("[data-delta]")).toBeNull();
    expect(benchCells[3]!.querySelector("[data-delta]")).toBeNull();
    expect(rowByLabel("基准累计收益率").querySelector("[data-best='true']")).toBeNull();

    const turnoverRow = rowByLabel("年化换手率");
    expect(turnoverRow.querySelector("[data-best='true']")).toBeNull();
    const turnoverDelta2 = within(turnoverRow).getAllByRole("cell")[2]!.querySelector("[data-delta]")!;
    expect(turnoverDelta2).toHaveTextContent("Δ +1.70 倍");
    expect(turnoverDelta2).toHaveClass("text-faint");

    const endingRowDiff = rowByLabel("期末总资产");
    expect(endingRowDiff.querySelector("[data-best='true']")).toBeNull();
    const endingDelta3Diff = within(endingRowDiff).getAllByRole("cell")[3]!.querySelector("[data-delta]")!;
    expect(endingDelta3Diff).toHaveTextContent("Δ +25,500.00");
    expect(endingDelta3Diff).toHaveClass("text-faint");

    const feesRowDiff = rowByLabel("累计总费用");
    expect(feesRowDiff.querySelector("[data-best='true']")).toBeNull();
    const feesDelta3Diff = within(feesRowDiff).getAllByRole("cell")[3]!.querySelector("[data-delta]")!;
    expect(feesDelta3Diff).toHaveTextContent("Δ -630.60");
    expect(feesDelta3Diff).toHaveClass("text-faint");

    const baselineTrigger = within(kpiSection).getByRole("combobox", { name: "绩效对照基线" });
    await selectOption(baselineTrigger, "策略对照乙");
    const headersAfterSwitch = within(kpiSection).getAllByRole("columnheader");
    expect(within(headersAfterSwitch[1]!).queryByText("基线")).not.toBeInTheDocument();
    expect(within(headersAfterSwitch[2]!).getByText("基线")).toBeInTheDocument();
    const ddCellsBase2 = within(rowByLabel("最大回撤")).getAllByRole("cell");
    expect(ddCellsBase2[2]!.querySelector("[data-delta]")).toBeNull();
    expect(ddCellsBase2[1]!.querySelector("[data-delta]")).toHaveTextContent("Δ -5.10%");
    expect(ddCellsBase2[1]!.querySelector("[data-delta]")).toHaveClass("text-gain-fg");

    await selectOption(baselineTrigger, "不显示差值");
    expect(within(kpiSection).queryByText("基线")).not.toBeInTheDocument();
    expect(kpiSection.querySelectorAll("[data-delta]")).toHaveLength(0);

    await selectOption(baselineTrigger, "策略基线甲");
    const refreshBtn = screen.getByRole("button", { name: "刷新回测对比数据" });
    await user.click(refreshBtn);
    await waitFor(() => expect(compareSpy).toHaveBeenCalledTimes(2));

    const endingRowSame = rowByLabel("期末总资产");
    const endingCellsSame = within(endingRowSame).getAllByRole("cell");
    expect(endingCellsSame[3]!).toHaveAttribute("data-best", "true");
    expect(endingCellsSame[3]!.querySelector("[data-delta]")).toHaveClass("text-gain-fg");
    expect(endingCellsSame[2]!.querySelector("[data-delta]")).toHaveClass("text-loss-fg");

    const feesRowSame = rowByLabel("累计总费用");
    const feesCellsSame = within(feesRowSame).getAllByRole("cell");
    expect(feesCellsSame[3]!).toHaveAttribute("data-best", "true");
    expect(feesCellsSame[3]!.querySelector("[data-delta]")).toHaveClass("text-gain-fg");
    expect(feesCellsSame[2]!.querySelector("[data-delta]")).toHaveClass("text-loss-fg");
    expect(rowByLabel("起始本金").querySelector("[data-best='true']")).toBeNull();

    await selectOption(baselineTrigger, "策略对照乙");
    expect(within(within(kpiSection).getAllByRole("columnheader")[2]!).getByText("基线")).toBeInTheDocument();
    await waitFor(() => expect(refreshBtn).toBeEnabled());
    await user.click(refreshBtn);
    await waitFor(() => expect(compareSpy).toHaveBeenCalledTimes(3));
    expect(within(within(kpiSection).getAllByRole("columnheader")[1]!).getByText("基线")).toBeInTheDocument();
  }, 15_000);

  it("多报告对比净值图支持对数坐标切换：仅左侧净值图按 Math.log 映射并保留真实净值刻度，右侧回撤图保持线性", async () => {
    const user = userEvent.setup();
    mockShellAndCatalog();

    const r1 = makePromotedSummary({
      report_id: "bt-log-1",
      name: "复利高弹性策略",
      origin: "formal",
      status: "completed",
      start_date: "2026-09-01",
      end_date: "2026-10-30",
    });
    const r2 = makePromotedSummary({
      report_id: "bt-log-2",
      name: "稳健低波策略",
      origin: "formal",
      status: "completed",
      start_date: "2026-09-01",
      end_date: "2026-10-30",
    });

    const baseMetrics = makePromotedDetail(r1).portfolio!.metrics;
    vi.spyOn(api, "compareBacktests").mockResolvedValue({
      benchmark_security: { market: "SH", code: "000300", name: "沪深300" },
      benchmark_available: true,
      reports: [
        {
          comparison_id: r1.report_id,
          scope_id: "portfolio",
          scope_name: "组合汇总",
          summary: r1,
          locked_config: makePromotedDetail(r1).locked_config,
          assumptions: null,
          metrics: baseMetrics,
        },
        {
          comparison_id: r2.report_id,
          scope_id: "portfolio",
          scope_name: "组合汇总",
          summary: r2,
          locked_config: makePromotedDetail(r2).locked_config,
          assumptions: null,
          metrics: baseMetrics,
        },
      ],
      config_diffs: [],
      aligned_dates: ["2026-09-01", "2026-09-30", "2026-10-30"],
      aligned_series: [
        {
          trading_date: "2026-09-01",
          benchmark_nav: "1.000000",
          nav_by_report: { "bt-log-1": "1.000000", "bt-log-2": "1.000000" },
          drawdown_by_report: { "bt-log-1": "0.0000", "bt-log-2": "0.0000" },
        },
        {
          trading_date: "2026-09-30",
          benchmark_nav: "1.100000",
          nav_by_report: { "bt-log-1": "2.000000", "bt-log-2": "1.200000" },
          drawdown_by_report: { "bt-log-1": "-0.0500", "bt-log-2": "-0.0200" },
        },
        {
          trading_date: "2026-10-30",
          benchmark_nav: "1.200000",
          nav_by_report: { "bt-log-1": "4.000000", "bt-log-2": "1.440000" },
          drawdown_by_report: { "bt-log-1": "-0.1000", "bt-log-2": "-0.0400" },
        },
      ],
      metric_rows: [
        { key: "total_return", label: "累计收益率", values: { "bt-log-1": "3.0000", "bt-log-2": "0.4400" } },
      ],
      execution_by_target: {
        "bt-log-1": scopeAnalysis.analysis.execution,
        "bt-log-2": scopeAnalysis.analysis.execution,
      },
      report_quality: {},
      common_period: null,
    });

    window.history.replaceState(null, "", "#/backtests/compare?ids=bt-log-1,bt-log-2");
    renderApp();

    const navSvg = await screen.findByRole("img", { name: "净值与基准叠加对比曲线" });
    const ddSvg = screen.getByRole("img", { name: "回撤叠加对比曲线" });
    expect(navSvg).toHaveAttribute("data-scale", "linear");
    expect(ddSvg).toHaveAttribute("data-scale", "linear");

    const parsePathYs = (d: string) =>
      [...d.matchAll(/[ML]\s+[\d.-]+\s+([\d.-]+)/g)].map((m) => Number(m[1]));

    const navPathsLinear = navSvg.querySelectorAll("path");
    const linearYs = parsePathYs(navPathsLinear[1]!.getAttribute("d")!);
    expect(linearYs).toHaveLength(3);
    const linearRatio = (linearYs[0]! - linearYs[1]!) / (linearYs[0]! - linearYs[2]!);
    expect(linearRatio).toBeCloseTo(1 / 3, 2);

    const ddPathsBefore = [...ddSvg.querySelectorAll("path")].map((p) => p.getAttribute("d"));

    const logSwitch = screen.getByRole("switch", { name: "净值曲线对数坐标" });
    expect(logSwitch).not.toBeChecked();
    await user.click(logSwitch);
    expect(logSwitch).toBeChecked();

    expect(navSvg).toHaveAttribute("data-scale", "log");
    expect(ddSvg).toHaveAttribute("data-scale", "linear");

    const navPathsLog = navSvg.querySelectorAll("path");
    const logYs = parsePathYs(navPathsLog[1]!.getAttribute("d")!);
    expect(logYs).toHaveLength(3);
    const logRatio = (logYs[0]! - logYs[1]!) / (logYs[0]! - logYs[2]!);
    expect(logRatio).toBeCloseTo(0.5, 2);

    const tickLabels = [...navSvg.querySelectorAll("text")].map((el) => el.textContent);
    expect(tickLabels).toContain("1.00");
    expect(tickLabels).toContain("2.00");

    const ddPathsAfter = [...ddSvg.querySelectorAll("path")].map((p) => p.getAttribute("d"));
    expect(ddPathsAfter).toEqual(ddPathsBefore);
  }, 15_000);
});
