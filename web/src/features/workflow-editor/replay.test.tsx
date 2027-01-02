import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  api,
  type CanvasReplayRunDetail,
  type CanvasReplaySessionSummary,
  type Member,
  type MemberTrace,
  type NodeType,
  type Page,
  type Revision,
  type RunStockTrace,
  type Workflow,
} from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { getNodeTypes } from "@/shared/lib/field-catalog";
import { renderWithRouter as render } from "@/test/router";
import { selectOption } from "@/test/ui";

import { GraphEditor } from ".";

const NODE_TYPES: NodeType[] = [...getNodeTypes()];

const WF: Workflow = {
  workflow_id: "wf-replay",
  name: "回放测试工作流",
  revision_id: "rev-1",
  paused: true,
  archived: false,
  live_authorized: false,
  simulated_authorized: true,
  entry_count: 2,
  live_authorized_entries: 0,
  simulated_authorized_entries: 1,
  running_entries: 0,
  run_state: "paused",
  has_draft: false,
};

const REV: Revision = {
  workflow_id: "wf-replay",
  revision_id: "rev-1",
  graph: {
    nodes: [
      {
        node_id: "t-manual",
        x: 60,
        y: 80,
        enabled: true,
        name: "早盘手动入口",
        config: {
          kind: "trigger",
          name: "早盘手动入口",
          schedule: { mode: "manual" },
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
        name: "候选标的",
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
        x: 540,
        y: 80,
        enabled: true,
        name: "涨幅筛选",
        config: {
          kind: "route",
          match_mode: "exclusive",
          unit_ids: [],
          show_other: true,
          show_incomputable: true,
          rules: [
            {
              port_id: "r1",
              name: "强势放行",
              custom_name: true,
              pass_mode: "every_match",
              confirmation: { mode: "immediate", count: 1, seconds: 60 },
              condition: {
                kind: "group",
                combine: "all",
                items: [
                  {
                    kind: "compare",
                    left: { kind: "field", namespace: "market", field: "change_rate", unit_scope: "current" },
                    comparison: {
                      operator: "gt",
                      threshold: { kind: "constant", value: 0, unit: "percent" },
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
        x: 820,
        y: 80,
        enabled: true,
        name: "模拟买入",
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
            confirmation: "manual",
            shortage_policy: "best_effort",
          },
        },
      },
      {
        node_id: "t-unused",
        x: 60,
        y: 300,
        enabled: true,
        name: "尾盘备用入口",
        config: {
          kind: "trigger",
          name: "尾盘备用入口",
          schedule: { mode: "daily", times: ["14:50:00"] },
          run_seconds: 300,
          result_seconds: 60,
          plan_seconds: 60,
        },
      },
    ],
    edges: [
      {
        edge_id: "e1",
        kind: "start",
        source_node_id: "t-manual",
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

function stubEditorApi() {
  vi.spyOn(api, "recentBacktestTradingDays").mockResolvedValue([
    "2026-09-24", "2026-09-28", "2026-09-29", "2026-09-30", "2026-10-08",
    "2026-10-09", "2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15",
  ]);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u-1",
        config: { name: "模拟一", max_holdings: 5, max_single_position_pct: "0.5", base_position_limit_pct: "1" },
        environment: "simulated",
        archived: false,
        cash: "100000.00",
        reserved_cash: "0.00",
        occupied_holding_quota: 0,
        cycle_id: "c-1",
        fee_rule: {
          commission_rate: "0.00025",
          minimum_commission: "5",
          transfer_fee_rate: "0.00001",
          stamp_tax_rate: "0.0005",
          etf_commission_rate: "0.00025",
          etf_minimum_commission: "5",
        },
        blockers: [],
        submission_paused: false,
      },
    ],
    total: 1,
    refreshed_at: "2026-11-20T09:35:00+08:00",
  });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: "2026-11-20T09:35:00+08:00" });
  vi.spyOn(api, "watchlists").mockResolvedValue([]);
  vi.spyOn(api, "inspectGraph").mockResolvedValue({ valid: true, issues: [], warnings: [] });
  vi.spyOn(api, "workflowDraft").mockResolvedValue({ workflow_id: "wf-replay", draft: null, draft_version: 0 });
  vi.spyOn(api, "saveWorkflowDraft").mockResolvedValue({
    workflow_id: "wf-replay",
    base_revision_id: "rev-1",
    draft_version: 1,
    updated_at: "2026-11-20T09:35:00+08:00",
    graph: REV.graph,
  });
}

function makeMinimalSummary(overrides: Partial<CanvasReplaySessionSummary> = {}): CanvasReplaySessionSummary {
  return {
    session_id: "rep-1",
    workflow_id: "wf-replay",
    source_kind: "draft",
    revision_id: "rev-1",
    start_date: "2026-11-16",
    end_date: "2026-11-20",
    trading_days: ["2026-11-18", "2026-11-19"],
    created_at: "2026-11-20T10:00:00+08:00",
    initial_capital: "250000.00",
    ending_equity: "271250.00",
    starting_nav: "1.000000",
    ending_nav: "1.085000",
    total_return: "0.0850",
    total_rounds: 1,
    trade_action_rounds: 1,
    order_count: 1,
    fill_count: 1,
    cancelled_order_count: 0,
    matching: {
      matching_mode: "fine",
      fine_fallback: "strict",
      slippage_mode: "bps",
      slippage_value: "0",
      volume_participation_cap: "0.2",
    },
    assumptions: {
      approximations: {
        book_pricing: true,
        static_facts: true,
        non_pit_sources: false,
      },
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
        ending_equity: "271250.00",
        ending_nav: "1.085000",
        round_count: 1,
        trade_action_round_count: 1,
        order_count: 1,
        fill_count: 1,
        rounds: [
          {
            run_id: "run-d1-1",
            sequence: 1,
            workflow_id: "wf-replay",
            revision_id: "rev-1",
            trading_date: "2026-11-18",
            virtual_time: "2026-11-18T09:30:00+08:00",
            entry_id: "t-manual",
            entry_name: "早盘手动入口",
            trigger_kind: "manual",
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
    ...overrides,
  };
}

function makeMinimalRunDetail(runId = "run-d1-1"): CanvasReplayRunDetail {
  return {
    session_id: "rep-1",
    workflow_id: "wf-replay",
    revision_id: "rev-1",
    run: {
      run_id: runId,
      workflow_id: "wf-replay",
      entry_id: "t-manual",
      revision_id: "rev-1",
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
    trigger_kind: "manual",
    graph: REV.graph as unknown as CanvasReplayRunDetail["graph"],
    formula_snapshots: [],
    node_results: [],
    plans: [],
    skips: [],
    orders: [],
    fills: [],
    cancels: [],
    watchlist_diffs: [],
  };
}

afterEach(() => {
  cleanup();
  toast.clear();
  vi.restoreAllMocks();
});

describe("GraphEditor 画布回放交互", () => {
  it("支持配置日期区间、单元本金/股基费率覆写、手动入口模拟时刻、标准/精细撮合与 3 项历史近似，对当前草稿启动回放并清除会话", async () => {
    stubEditorApi();
    const startSpy = vi.spyOn(api, "startCanvasReplay").mockResolvedValue(makeMinimalSummary());
    vi.spyOn(api, "getCanvasReplayRun").mockResolvedValue(makeMinimalRunDetail());
    const deleteSpy = vi.spyOn(api, "deleteCanvasReplay").mockResolvedValue({
      workflow_id: "wf-replay",
      session_id: "rep-1",
      cleared: true,
    });

    const { container } = render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    const secNode = container.querySelector("[data-canvas-node='n-sec']") as HTMLElement;
    fireEvent.click(secNode);
    const nodeNameInput = await screen.findByLabelText("节点名称");
    fireEvent.change(nodeNameInput, { target: { value: "核心候选池草稿" } });
    fireEvent.click(screen.getByRole("button", { name: "关闭检查器" }));

    fireEvent.click(screen.getByRole("button", { name: "画布回放" }));

    const draftRadio = await screen.findByRole("radio", { name: "当前工作流草稿" });
    expect(draftRadio).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("radio", { name: "已保存修订" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "近 10 个交易日" }));
    const startInput = screen.getByLabelText("回放开始日期") as HTMLInputElement;
    const endInput = screen.getByLabelText("回放结束日期") as HTMLInputElement;
    await waitFor(() => expect(startInput.value).toBe("2026-09-24"));
    expect(startInput.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    fireEvent.change(startInput, { target: { value: "2026-11-16" } });
    fireEvent.change(endInput, { target: { value: "2026-11-20" } });

    const capInput = screen.getByLabelText("初始资金 模拟一");
    fireEvent.change(capInput, { target: { value: "250000" } });
    fireEvent.click(screen.getByRole("switch", { name: "自定义费率 模拟一" }));
    const stockCommInput = await screen.findByLabelText("普通股佣金费率 模拟一");
    const etfCommInput = screen.getByLabelText("ETF 佣金费率 模拟一");
    fireEvent.change(stockCommInput, { target: { value: "0.0002" } });
    fireEvent.change(etfCommInput, { target: { value: "0.00015" } });

    const manualTimeInput = screen.getByLabelText("模拟触发时刻 早盘手动入口");
    fireEvent.change(manualTimeInput, { target: { value: "09:30, 14:30:00" } });

    const slippageInput = screen.getByLabelText("单边滑点数值") as HTMLInputElement;
    expect(slippageInput.value).toBe("1");
    fireEvent.click(screen.getByRole("radio", { name: "精细模式" }));
    expect(slippageInput.value).toBe("0");

    fireEvent.click(screen.getByRole("radio", { name: "基点 (bps)" }));
    fireEvent.click(screen.getByRole("radio", { name: "严格报错" }));
    const volCapInput = screen.getByLabelText("成交量参与比例上限 (%)");
    fireEvent.change(volCapInput, { target: { value: "20" } });

    const bookPricingSwitch = screen.getByRole("switch", { name: "盘口档位定价近似" });
    const staticFactsSwitch = screen.getByRole("switch", { name: "静态板块/行业、ST 与 ETF 属性近似" });
    const nonPitSwitch = screen.getByRole("switch", { name: "非时点选股目录近似" });
    expect(bookPricingSwitch).toHaveAttribute("aria-checked", "true");
    expect(staticFactsSwitch).toHaveAttribute("aria-checked", "false");
    expect(nonPitSwitch).toHaveAttribute("aria-checked", "false");
    fireEvent.click(staticFactsSwitch);
    expect(staticFactsSwitch).toHaveAttribute("aria-checked", "true");

    fireEvent.click(screen.getByRole("button", { name: "开始回放" }));

    await waitFor(() => expect(startSpy).toHaveBeenCalledTimes(1));
    const [calledWfId, payload] = startSpy.mock.calls[0]!;
    expect(calledWfId).toBe("wf-replay");
    expect(payload.source_kind).toBe("draft");
    expect(payload.revision_id).toBe("rev-1");
    expect(payload.start_date).toBe("2026-11-16");
    expect(payload.end_date).toBe("2026-11-20");
    expect(payload.graph?.nodes.find((n) => n.node_id === "n-sec")?.name).toBe("核心候选池草稿");
    expect(payload.unit_overrides).toEqual({
      "u-1": {
        initial_capital: "250000",
        fee_rule: {
          commission_rate: "0.0002",
          minimum_commission: "5",
          transfer_fee_rate: "0.00001",
          stamp_tax_rate: "0.0005",
          etf_commission_rate: "0.00015",
          etf_minimum_commission: "5",
        },
      },
    });
    expect(payload.manual_schedules).toEqual({
      "t-manual": ["09:30:00", "14:30:00"],
    });
    expect(payload.matching).toEqual({
      matching_mode: "fine",
      fine_fallback: "strict",
      slippage_mode: "bps",
      slippage_value: "0",
      volume_participation_cap: "0.2",
    });
    expect(payload.approximations).toEqual({
      book_pricing: true,
      static_facts: true,
      non_pit_sources: false,
    });

    expect(await screen.findByRole("region", { name: "画布回放摘要条" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "清除回放会话" }));
    await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith("wf-replay", "rep-1"));
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "画布回放摘要条" })).not.toBeInTheDocument(),
    );
  }, 15_000);

  it("醒目披露近似开关、亚分钟合并、精细降级、240 点分时与停牌退市尾部警示，并严格按 ETF 3 位 / 普通股 2 位小数渲染账本", async () => {
    stubEditorApi();
    const etfPlan = {
      plan_id: "p-etf",
      batch_id: "b-1",
      position: { unit_id: "u-1", security: { market: "SH" as const, code: "510300", name: "沪深300ETF" } },
      side: "buy" as const,
      limit_price: "1.23",
      shares: 1000,
      estimated_fee: "5",
      deadline: "2026-11-18T09:35:00+08:00",
      deadline_reason: null,
      status: "submitted" as const,
      reason: null,
      environment: "simulated" as const,
      rule: {
        priority: 0,
        pricing: { mode: "counterparty" as const, rank: 1, offset_mode: "none" as const, offset_value: "0", clamp_to_limits: false },
        confirmation: "auto" as const,
        shortage_policy: "best_effort" as const,
      },
      fee_rule: {
        commission_rate: "0.00025",
        minimum_commission: "5",
        transfer_fee_rate: "0.00001",
        stamp_tax_rate: "0.0005",
        etf_commission_rate: "0.00025",
        etf_minimum_commission: "5",
      },
      generated_at: "2026-11-18T09:30:00+08:00",
      main_node_id: "n-trade",
      intent_ids: ["int-1"],
      input_ids: ["in-1"],
      source_node_ids: ["n-trade"],
      source_actions: ["buy" as const],
      action: "buy" as const,
      current_shares: 0,
      target_shares: 1000,
      delta_shares: 1000,
      cycle_id: null,
      pricing_source_kind: "realtime" as const,
      replaced_by_plan_id: null,
      same_day_sellable: true,
    };
    const stockPlan = {
      ...etfPlan,
      plan_id: "p-stk",
      position: { unit_id: "u-1", security: { market: "SZ" as const, code: "000001", name: "平安银行" } },
      limit_price: "12.300",
      shares: 200,
      reason: "收盘未成交自动撤除",
    };

    const summaryWithWarnings = makeMinimalSummary({
      order_count: 2,
      fill_count: 1,
      cancelled_order_count: 1,
      assumptions: {
        approximations: {
          book_pricing: true,
          static_facts: true,
          non_pit_sources: true,
        },
        used_approximations: ["book_pricing", "static_facts"],
        book_pricing_count: 2,
        static_facts_count: 1,
        unknown_listing_count: 0,
        non_pit_sources_count: 0,
        coalesced_triggers: [
          {
            workflow_id: "wf-replay",
            node_id: "t-fast",
            entry_name: "极速轮询",
            original_seconds: 15,
            coalesced_seconds: 60,
          },
        ],
        entry_activity: [],
        source_coverage: [],
        strict_rejections: 0,
        tick_series_days: ["2024-03-04", "2024-03-05"],
        minute_precision_trade_days: ["2026-11-18", "2026-11-19"],
        fine_degraded_order_count: 2,
        fine_degradations: [
          {
            security: { market: "SH", code: "600519", name: "贵州茅台" },
            trading_date: "2026-11-18",
            order_count: 2,
            reason: "缺少历史分笔成交明细",
          },
        ],
        unsettled_holdings: [
          {
            unit_id: "u-1",
            security: { market: "SH", code: "510300", name: "沪深300ETF" },
            shares: 1000,
            status: "suspended",
            last_valuation_price: "1.23",
            market_value: "1230.00",
            last_price_date: "2026-11-18",
            reason: "期末停牌沿用最近有效收盘价估值",
          },
          {
            unit_id: "u-1",
            security: { market: "SZ", code: "000005", name: "星源退" },
            shares: 500,
            status: "delisted",
            last_valuation_price: "0.850",
            market_value: "425.00",
            last_price_date: "2026-11-17",
            reason: "已退市按最后有效收盘价冻结估值",
          },
        ],
        dividend_tax_note: "现金分红按税前全额计入回测单元可用现金，不模拟持股期限差异化红利税",
        planning_skip_count: 0,
        planning_skip_reasons: [],
        incomputable_node_count: 0,
        data_issue_reasons: [],
      },
      plans: [etfPlan, stockPlan],
      orders: [
        {
          order_id: "ord-etf-1",
          plan_id: "p-etf",
          external_order_id: null,
          send_state: "terminal_received",
          acceptance: "accepted",
          termination: "filled",
          cancel_state: "none",
          filled_shares: 1000,
          filled_amount: "1235.00",
          calculated_fee: "5",
          reconciliation: "reconciled",
          environment: "simulated",
          effective_at: "2026-11-18T09:30:00+08:00",
          remaining_shares: 0,
          waiting_reason: null,
        },
        {
          order_id: "ord-stk-2",
          plan_id: "p-stk",
          external_order_id: null,
          send_state: "terminal_received",
          acceptance: "accepted",
          termination: "remainder_cancelled",
          cancel_state: "confirmed",
          filled_shares: 0,
          filled_amount: "0.00",
          calculated_fee: "0",
          reconciliation: "reconciled",
          environment: "simulated",
          effective_at: "2026-11-18T09:30:00+08:00",
          remaining_shares: 0,
          waiting_reason: "一字涨停封死未成交",
        },
      ],
      fills: [
        {
          fill_id: "fill-etf-1",
          matches: [],
          cost_removed: "0.00",
          realized_pnl: null,
          broker_fill_id: "",
          order_id: "ord-etf-1",
          plan_id: "p-etf",
          batch_id: "b-1",
          workflow_id: "wf-replay",
          run_id: "run-d1-1",
          main_node_id: "n-trade",
          cycle_id: null,
          environment: "simulated",
          position: { unit_id: "u-1", security: { market: "SH", code: "510300", name: "沪深300ETF" } },
          side: "buy",
          trading_date: "2026-11-18",
          filled_at: "2026-11-18T09:31:00+08:00",
          shares: 1000,
          price: "1.235",
          amount: "1235",
          fee: "5",
        },
      ],
      dividends: [
        {
          dividend_id: "div-1",
          unit_id: "u-1",
          security: { market: "SZ", code: "000001", name: "平安银行" },
          ex_date: "2026-11-19",
          base_shares: 1000,
          cash_dividend_per_10: "1.255",
          bonus_shares_per_10: "2",
          cash_payout: "125.5",
          added_shares: 200,
        },
      ],
    });

    vi.spyOn(api, "startCanvasReplay").mockResolvedValue(summaryWithWarnings);
    vi.spyOn(api, "getCanvasReplayRun").mockResolvedValue(makeMinimalRunDetail());

    render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "画布回放" }));
    fireEvent.click(await screen.findByRole("button", { name: "开始回放" }));

    const summaryRegion = await screen.findByRole("region", { name: "画布回放摘要条" });
    expect(summaryRegion).toHaveTextContent("+8.50%");
    expect(summaryRegion).toHaveTextContent("近似：盘口档位定价 ×2");
    expect(summaryRegion).toHaveTextContent("近似：静态板块/行业、ST 与 ETF 属性 ×1");
    expect(summaryRegion).toHaveTextContent("近似：非时点选股目录");
    expect(summaryRegion).toHaveTextContent("亚分钟合并：极速轮询 (15s→60s)");
    expect(summaryRegion).toHaveTextContent("分笔降级 2 笔（SH.600519）");
    expect(summaryRegion).toHaveTextContent("240 点分时包络 2 日");
    expect(summaryRegion).toHaveTextContent("分钟分笔插值 2 日");
    expect(summaryRegion).toHaveTextContent(/尾部未了结持仓 2 只.*SH\.510300\(停牌 @ 1\.230\).*SZ\.000005\(已退市 @ 0\.85\)/);

    fireEvent.click(await screen.findByRole("tab", { name: /区间委托与成交/ }));
    expect(await screen.findByText(/限价 1\.230/)).toBeInTheDocument();
    expect(screen.getByText(/成交价 1\.235/)).toBeInTheDocument();
    expect(screen.getByText(/限价 12\.30/)).toBeInTheDocument();
    expect(screen.queryByText(/12\.300/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/费用 5\.00 元/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/一字涨停封死未成交/)).toBeInTheDocument();
    expect(screen.getByText(/派现 125\.50 元/)).toBeInTheDocument();
    expect(screen.getByText(/送转 \+200 股/)).toBeInTheDocument();
  }, 15_000);

  it("支持交易日选择、动作轮次筛选、跨日跨轮次切换刷新画布节点与连线计数，并逐节点查看条件判定、计算字段、排序名次与跳过/撤单原因", async () => {
    stubEditorApi();

    const multiDaySummary = makeMinimalSummary({
      total_rounds: 3,
      trade_action_rounds: 2,
      days: [
        {
          trading_date: "2026-11-18",
          ending_equity: "250000.00",
          ending_nav: "1.000000",
          round_count: 2,
          trade_action_round_count: 1,
          order_count: 1,
          fill_count: 0,
          rounds: [
            {
              run_id: "run-d1-1",
              sequence: 1,
              workflow_id: "wf-replay",
              revision_id: "rev-1",
              trading_date: "2026-11-18",
              virtual_time: "2026-11-18T09:30:00+08:00",
              entry_id: "t-manual",
              entry_name: "早盘手动入口",
              trigger_kind: "manual",
              status: "succeeded",
              plan_count: 0,
              submitted_order_count: 0,
              skip_count: 0,
              cancel_request_count: 0,
              watchlist_change_count: 0,
              has_trade_action: false,
              problem: null,
            },
            {
              run_id: "run-d1-2",
              sequence: 2,
              workflow_id: "wf-replay",
              revision_id: "rev-1",
              trading_date: "2026-11-18",
              virtual_time: "2026-11-18T09:35:00+08:00",
              entry_id: "t-manual",
              entry_name: "早盘手动入口",
              trigger_kind: "manual",
              status: "succeeded",
              plan_count: 1,
              submitted_order_count: 1,
              skip_count: 1,
              cancel_request_count: 1,
              watchlist_change_count: 0,
              has_trade_action: true,
              problem: null,
            },
          ],
        },
        {
          trading_date: "2026-11-19",
          ending_equity: "271250.00",
          ending_nav: "1.085000",
          round_count: 1,
          trade_action_round_count: 1,
          order_count: 1,
          fill_count: 1,
          rounds: [
            {
              run_id: "run-d2-1",
              sequence: 3,
              workflow_id: "wf-replay",
              revision_id: "rev-1",
              trading_date: "2026-11-19",
              virtual_time: "2026-11-19T09:30:00+08:00",
              entry_id: "t-manual",
              entry_name: "早盘手动入口",
              trigger_kind: "manual",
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
    });

    const buildRunDetail = (runId: string, secTotal: number, routeOut: number, routeSkip: number): CanvasReplayRunDetail => ({
      ...makeMinimalRunDetail(runId),
      node_results: [
        {
          result_id: `${runId}-sec`,
          run_id: runId,
          node_id: "n-sec",
          status: "succeeded",
          total: secTotal,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          skipped_total: 0,
          input_total: 0,
          submission_problem: null,
          ports: [
            {
              result_id: `${runId}-sec`,
              run_id: runId,
              node_id: "n-sec",
              port_id: "out",
              status: "succeeded",
              total: secTotal,
              skipped_total: 0,
              input_total: 0,
              hit_ratio: null,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
        {
          result_id: `${runId}-route`,
          run_id: runId,
          node_id: "n-route",
          status: "succeeded",
          total: routeOut,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          skipped_total: routeSkip,
          input_total: secTotal,
          submission_problem: null,
          ports: [
            {
              result_id: `${runId}-route`,
              run_id: runId,
              node_id: "n-route",
              port_id: "r1",
              status: "succeeded",
              total: routeOut,
              skipped_total: routeSkip,
              input_total: secTotal,
              hit_ratio: secTotal > 0 ? routeOut / secTotal : null,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
        {
          result_id: `${runId}-trade`,
          run_id: runId,
          node_id: "n-trade",
          status: "succeeded",
          total: routeOut,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          skipped_total: 0,
          input_total: routeOut,
          submission_problem: null,
          ports: [],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
      ],
      skips:
        runId === "run-d2-1"
          ? [
              {
                intent_id: "int-skip-1",
                node_id: "n-trade",
                node_name: "模拟买入",
                action: "buy",
                reason: "可用资金不足以买满最小手数",
                blocking_plan_id: null,
                blocking_order_id: null,
                conflicting_intent_ids: [],
                conflicting_node_ids: [],
              },
            ]
          : [],
      cancels:
        runId === "run-d2-1"
          ? [
              {
                cancel_id: "cxl-1",
                run_id: runId,
                workflow_id: "wf-replay",
                node_id: "n-cancel",
                order_id: "ord-prev-1",
                unit_id: "u-1",
                security: { market: "SZ", code: "000001", name: "平安银行" },
                side: "buy",
                requested_at: "2026-11-19T09:22:00+08:00",
                outcome: "deferred_after_auction",
                cancelled_shares: 0,
                reason: "开盘集合竞价禁撤窗顺延至 09:25 后撤除",
              },
            ]
          : [],
    });

    vi.spyOn(api, "startCanvasReplay").mockResolvedValue(multiDaySummary);
    vi.spyOn(api, "getCanvasReplayRun").mockImplementation(async (_wid, _sid, runId) => {
      if (runId === "run-d1-1") return buildRunDetail("run-d1-1", 2, 1, 1);
      if (runId === "run-d1-2") return buildRunDetail("run-d1-2", 3, 2, 0);
      return buildRunDetail("run-d2-1", 5, 4, 0);
    });
    vi.spyOn(api, "canvasReplayPortMembers").mockImplementation(
      async (_wid, _sid, _rid, nodeId): Promise<Page<Member>> => {
        if (nodeId !== "n-route") {
          return { items: [], total: 0, refreshed_at: "2026-11-19T09:30:00+08:00" };
        }
        return {
          total: 1,
          refreshed_at: "2026-11-19T09:30:00+08:00",
          items: [
            {
              subject: { market: "SH", code: "510300", name: "沪深300ETF" },
              source_ids: [],
              evaluations: [
                {
                  port_id: "r1",
                  status: "matched",
                  passed: true,
                  streak_count: 1,
                  elapsed_seconds: 0,
                  hold_reason: null,
                  condition: {
                    kind: "group",
                    status: "matched",
                    combine: "all",
                    items: [
                      {
                        kind: "compare",
                        status: "matched",
                        items: [],
                        measurement: {
                          left_value: 2.15,
                          right_value: 0,
                          upper_value: null,
                        },
                      },
                    ],
                  },
                },
              ],
              score: 91.5,
              rank: 1,
              sort_node_id: "n-sort",
              shares: null,
              problem: null,
              trade_restricted: false,
              unit_ids: ["u-1"],
              holdings: [],
              computed_fields: [
                {
                  source_node_id: "n-comp",
                  source_node_name: "指标计算",
                  name: "量比因子",
                  value: 2.35,
                  unit: "number",
                  computed_at: "2026-11-19T09:30:00+08:00",
                  problem: null,
                  stat_summary: null,
                },
              ],
              watchlist_snapshot: null,
              order_event: null,
              open_orders: [],
              cancel_actions: [],
            },
          ],
        };
      },
    );

    const { container } = render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "画布回放" }));
    fireEvent.click(await screen.findByRole("button", { name: "开始回放" }));

    await waitFor(() => {
      const secCanvasNode = container.querySelector("[data-canvas-node='n-sec']");
      expect(secCanvasNode).toHaveTextContent("2 只");
    });
    expect(container.querySelector("[data-canvas-node='n-route']")).toHaveTextContent("跳过 1");
    expect(container.querySelector("[data-canvas-node='t-unused']")).toHaveTextContent("未参与本轮");
    expect(container.querySelector("[data-edge-funnel='e2']")).toHaveTextContent("2只");

    const timelineList = screen.getByRole("region", { name: "当日触发轮次时间轴" });
    expect(within(timelineList).getByText("09:30:00")).toBeInTheDocument();
    expect(within(timelineList).getByText("09:35:00")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("switch", { name: "仅看有交易动作轮次" }));
    await waitFor(() => {
      expect(within(timelineList).queryByText("09:30:00")).not.toBeInTheDocument();
    });
    expect(within(timelineList).getByText("计划 1")).toBeInTheDocument();
    expect(within(timelineList).getByText("撤单 1")).toBeInTheDocument();
    await waitFor(() => {
      expect(container.querySelector("[data-canvas-node='n-sec']")).toHaveTextContent("3 只");
    });

    const daySelect = screen.getByRole("combobox", { name: "选择回放交易日" });
    await selectOption(daySelect, /2026-11-19/);
    await waitFor(() => {
      expect(container.querySelector("[data-canvas-node='n-sec']")).toHaveTextContent("5 只");
      expect(container.querySelector("[data-edge-funnel='e2']")).toHaveTextContent("5只");
    });

    const replayPanel = screen.getByRole("region", { name: "画布回放追溯面板" });
    fireEvent.click(within(replayPanel).getByRole("button", { name: /涨幅筛选/ }));
    expect(await within(replayPanel).findByText("量比因子")).toBeInTheDocument();
    expect(within(replayPanel).getByText("2.35")).toBeInTheDocument();
    expect(within(replayPanel).getByText("第 1 名")).toBeInTheDocument();
    expect(within(replayPanel).getByText(/强势放行 · 满足/)).toBeInTheDocument();
    expect(within(replayPanel).getByText(/实测 2\.15 vs 0/)).toBeInTheDocument();

    fireEvent.click(within(replayPanel).getByRole("tab", { name: /本轮动作与跳过/ }));
    expect(await within(replayPanel).findByText(/可用资金不足以买满最小手数/)).toBeInTheDocument();
    expect(within(replayPanel).getByText(/开盘集合竞价禁撤窗顺延至 09:25 后撤除/)).toBeInTheDocument();
  }, 15_000);

  it("支持按证券代码或简称检索路径及单成员路径高亮，在画布节点、端口与连线上联动叠加流向高亮并可清除", async () => {
    stubEditorApi();
    vi.spyOn(api, "startCanvasReplay").mockResolvedValue(makeMinimalSummary());
    vi.spyOn(api, "getCanvasReplayRun").mockResolvedValue({
      ...makeMinimalRunDetail("run-d1-1"),
      node_results: [
        {
          result_id: "r-sec",
          run_id: "run-d1-1",
          node_id: "n-sec",
          status: "succeeded",
          total: 2,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          skipped_total: 0,
          input_total: 0,
          submission_problem: null,
          ports: [
            {
              result_id: "r-sec",
              run_id: "run-d1-1",
              node_id: "n-sec",
              port_id: "out",
              status: "succeeded",
              total: 2,
              skipped_total: 0,
              input_total: 0,
              hit_ratio: null,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
        {
          result_id: "r-route",
          run_id: "run-d1-1",
          node_id: "n-route",
          status: "succeeded",
          total: 1,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          skipped_total: 0,
          input_total: 2,
          submission_problem: null,
          ports: [
            {
              result_id: "r-route",
              run_id: "run-d1-1",
              node_id: "n-route",
              port_id: "r1",
              status: "succeeded",
              total: 1,
              skipped_total: 0,
              input_total: 2,
              hit_ratio: 0.5,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
      ],
    });
    vi.spyOn(api, "canvasReplayPortMembers").mockResolvedValue({
      total: 1,
      refreshed_at: "2026-11-18T09:30:00+08:00",
      items: [
        {
          subject: { market: "SZ", code: "000001", name: "平安银行" },
          source_ids: [],
          evaluations: [],
          score: null,
          rank: 2,
          sort_node_id: null,
          shares: null,
          problem: null,
          trade_restricted: false,
          unit_ids: [],
          holdings: [],
          computed_fields: [],
          watchlist_snapshot: null,
          order_event: null,
          open_orders: [],
          cancel_actions: [],
        },
      ],
    });

    const traceSpy = vi.spyOn(api, "traceCanvasReplayRunStock").mockResolvedValue({
      run_id: "run-d1-1",
      workflow_id: "wf-replay",
      revision_id: "rev-1",
      entry_id: "t-manual",
      entry_name: "早盘手动入口",
      run_status: "succeeded",
      started_at: "2026-11-18T09:30:00+08:00",
      ended_at: "2026-11-18T09:30:00+08:00",
      query: "510300",
      detail_state: "available",
      details_pruned: false,
      node_counts: [],
      formula_snapshots: [],
      matches: [
        {
          security: { market: "SH", code: "510300", name: "沪深300ETF" },
          visited_node_ids: ["n-sec", "n-route", "n-trade"],
          traversed_edge_ids: ["e2", "e3"],
          protected: true,
          has_member_details: true,
          hops: [
            {
              node_id: "n-sec",
              node_kind: "securities",
              result_id: "r-sec",
              result_status: "succeeded",
              node_name: "候选标的",
              port_id: "out",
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
            {
              node_id: "n-route",
              node_kind: "route",
              result_id: "r-route",
              result_status: "succeeded",
              node_name: "涨幅筛选",
              port_id: "r1",
              member_kind: "delivered",
              trade_restricted: false,
              rank: 1,
              evaluations: [],
              snapshot_ids: [],
              source_ids: [],
              holdings: [],
              computed_fields: [
                {
                  source_node_id: "n-comp",
                  source_node_name: "指标计算",
                  name: "量比因子",
                  value: 2.35,
                  unit: "number",
                },
              ],
              unit_ids: [],
              open_orders: [],
              cancel_actions: [],
            },
          ],
          units: [
            {
              unit_id: "u-1",
              environment: "simulated",
              plans: [
                {
                  plan_id: "p-etf-trace",
                  batch_id: "b-1",
                  position: { unit_id: "u-1", security: { market: "SH", code: "510300", name: "沪深300ETF" } },
                  side: "buy",
                  limit_price: "1.23",
                  shares: 1000,
                  estimated_fee: "5",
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
                  fee_rule: {
                    commission_rate: "0.00025",
                    minimum_commission: "5",
                    transfer_fee_rate: "0.00001",
                    stamp_tax_rate: "0.0005",
                    etf_commission_rate: "0.00025",
                    etf_minimum_commission: "5",
                  },
                  generated_at: "2026-11-18T09:30:00+08:00",
                  main_node_id: "n-trade",
                  intent_ids: ["int-1"],
                  input_ids: ["in-1"],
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
              skips: [],
              orders: [],
              fills: [],
            },
          ],
        },
      ],
    } satisfies RunStockTrace);

    const memberTraceSpy = vi.spyOn(api, "canvasReplayMemberTrace").mockResolvedValue({
      run_id: "run-d1-1",
      revision_id: "rev-1",
      subject: { market: "SZ", code: "000001", name: "平安银行" },
      node_ids: ["n-sec", "n-route"],
      edge_ids: ["e2"],
      hops: [
        {
          node_id: "n-sec",
          node_kind: "securities",
          result_id: "r-sec",
          result_status: "succeeded",
          node_name: "候选标的",
          port_id: "out",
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
    } satisfies MemberTrace);

    const { container } = render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "画布回放" }));
    fireEvent.click(await screen.findByRole("button", { name: "开始回放" }));

    const searchInput = await screen.findByLabelText("按代码或简称追踪股票");
    fireEvent.change(searchInput, { target: { value: "510300" } });
    fireEvent.click(screen.getByRole("button", { name: "追踪" }));

    await waitFor(() =>
      expect(traceSpy).toHaveBeenCalledWith(
        "wf-replay",
        "rep-1",
        "run-d1-1",
        "510300",
        expect.any(AbortSignal),
      ),
    );

    const tracePanel = await screen.findByTestId("replay-stock-trace-panel");
    expect(tracePanel).toHaveTextContent("沪深300ETF");
    expect(tracePanel).toHaveTextContent("1.230");
    expect(tracePanel).toHaveTextContent("量比因子");

    await waitFor(() => {
      expect(container.querySelector("[data-canvas-node='n-sec']")).toHaveAttribute(
        "data-path-active",
        "true",
      );
    });
    expect(container.querySelector("[data-canvas-node='n-route']")).toHaveAttribute(
      "data-path-active",
      "true",
    );
    expect(container.querySelector("[data-canvas-node='n-trade']")).toHaveAttribute(
      "data-path-active",
      "true",
    );
    expect(container.querySelector("[data-route-row='r1']")).toHaveAttribute(
      "data-port-path-active",
      "true",
    );
    expect(container.querySelector("[data-edge-id='e2']")).toHaveAttribute(
      "data-edge-path-active",
      "true",
    );
    expect(container.querySelector("[data-edge-id='e3']")).toHaveAttribute(
      "data-edge-path-active",
      "true",
    );
    expect(container.querySelector("[data-canvas-node='t-unused']")).toHaveAttribute(
      "data-path-dimmed",
      "true",
    );

    fireEvent.click(screen.getByRole("button", { name: "清除股票追踪" }));
    await waitFor(() => {
      expect(container.querySelector("[data-canvas-node='n-sec']")).not.toHaveAttribute(
        "data-path-active",
      );
    });

    const replayPanel = screen.getByRole("region", { name: "画布回放追溯面板" });
    fireEvent.click(await within(replayPanel).findByRole("button", { name: "路径高亮" }));
    await waitFor(() =>
      expect(memberTraceSpy).toHaveBeenCalledWith(
        "wf-replay",
        "rep-1",
        "run-d1-1",
        expect.objectContaining({ market: "SZ", code: "000001" }),
        expect.any(AbortSignal),
      ),
    );
    await waitFor(() => {
      expect(container.querySelector("[data-canvas-node='n-route']")).toHaveAttribute(
        "data-path-active",
        "true",
      );
    });
    expect(container.querySelector("[data-canvas-node='n-trade']")).toHaveAttribute(
      "data-path-dimmed",
      "true",
    );
  }, 15_000);

  it("支持在画布回放运行中点击取消，触发 AbortSignal 中止请求并调用协作取消接口", async () => {
    stubEditorApi();
    let capturedSignal: AbortSignal | undefined;
    let capturedSessionId: string | null | undefined;

    const startSpy = vi.spyOn(api, "startCanvasReplay").mockImplementation(
      (_wid, body, signal) =>
        new Promise<CanvasReplaySessionSummary>((_resolve, reject) => {
          capturedSessionId = body.session_id;
          capturedSignal = signal;
          signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        }),
    );
    const cancelSpy = vi.spyOn(api, "cancelCanvasReplay").mockResolvedValue({
      workflow_id: "wf-replay",
      session_id: "rep-inflight",
      cancelled: true,
    });

    render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "画布回放" }));
    fireEvent.click(await screen.findByRole("button", { name: "开始回放" }));

    await waitFor(() => expect(startSpy).toHaveBeenCalledTimes(1));
    expect(capturedSignal).toBeInstanceOf(AbortSignal);
    expect(capturedSignal?.aborted).toBe(false);
    expect(capturedSessionId).toBeTruthy();

    const cancelBtn = await screen.findByRole("button", { name: "取消" });
    fireEvent.click(cancelBtn);

    await waitFor(() =>
      expect(cancelSpy).toHaveBeenCalledWith("wf-replay", {
        session_id: capturedSessionId,
      }),
    );
    expect(capturedSignal?.aborted).toBe(true);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "开始回放" })).not.toBeDisabled();
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("支持回放节点端口成员统一分页、切换每页条数与页码直跳", async () => {
    stubEditorApi();
    vi.spyOn(api, "startCanvasReplay").mockResolvedValue(makeMinimalSummary());
    vi.spyOn(api, "getCanvasReplayRun").mockResolvedValue({
      ...makeMinimalRunDetail("run-d1-1"),
      node_results: [
        {
          result_id: "r-sec",
          run_id: "run-d1-1",
          node_id: "n-sec",
          status: "succeeded",
          total: 125,
          deadline: "2026-11-18T09:35:00+08:00",
          inputs: [],
          snapshot_ids: [],
          problem: null,
          skipped_total: 0,
          input_total: 0,
          submission_problem: null,
          ports: [
            {
              result_id: "r-sec",
              run_id: "run-d1-1",
              node_id: "n-sec",
              port_id: "out",
              status: "succeeded",
              total: 125,
              skipped_total: 0,
              input_total: 0,
              hit_ratio: null,
            },
          ],
          deadline_reason: null,
          watchlist_diff: null,
          set_stats: [],
          position_limit_actions: [],
        },
      ],
    });
    const allMembers: Member[] = Array.from({ length: 125 }, (_, i) => ({
      subject: {
        market: "SZ",
        code: String(i + 1).padStart(6, "0"),
        name: `回放成员${i + 1}`,
      },
      source_ids: [],
      outputs: {},
      evaluations: [],
      score: null,
      rank: i + 1,
      sort_node_id: null,
      shares: null,
      problem: null,
      trade_restricted: false,
      unit_ids: [],
      holdings: [],
      computed_fields: [],
      watchlist_snapshot: null,
      order_event: null,
      open_orders: [],
      cancel_actions: [],
    }));
    const portMembersSpy = vi
      .spyOn(api, "canvasReplayPortMembers")
      .mockImplementation(
        async (_wid, _sid, _rid, _nid, _pid, _kind, { offset = 0, limit = 100, order = "asc" } = {}) => {
          const ordered = order === "desc" ? [...allMembers].reverse() : allMembers;
          return {
            items: ordered.slice(offset, offset + limit),
            total: ordered.length,
            refreshed_at: "2026-11-18T09:30:00+08:00",
          };
        },
      );

    render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "画布回放" }));
    fireEvent.click(await screen.findByRole("button", { name: "开始回放" }));

    const replayPanelEl = await screen.findByRole("region", { name: "画布回放追溯面板" });
    expect(replayPanelEl.className).toContain("h-[340px]");
    expect(replayPanelEl.className).toContain("max-h-[48vh]");
    expect(replayPanelEl.className).toContain("md:h-[268px]");
    expect(replayPanelEl.className).toContain("md:max-h-[38vh]");
    expect(replayPanelEl.className).toContain("xl:h-[296px]");
    const timelineWrap = within(replayPanelEl)
      .getByRole("region", { name: "当日触发轮次时间轴" })
      .parentElement;
    expect(timelineWrap?.className).toContain("max-h-[124px]");
    expect(timelineWrap?.className).toContain("overflow-hidden");

    const replayPanel = within(replayPanelEl);
    expect(await replayPanel.findByText("回放成员1")).toBeInTheDocument();
    expect(portMembersSpy).toHaveBeenCalledWith(
      "wf-replay",
      "rep-1",
      "run-d1-1",
      "n-sec",
      "out",
      "members",
      { offset: 0, limit: 100, order: "asc" },
      expect.any(AbortSignal),
    );

    await selectOption(replayPanel.getByRole("combobox", { name: "每页条数" }), "20 项/页");
    await waitFor(() =>
      expect(portMembersSpy).toHaveBeenLastCalledWith(
        "wf-replay",
        "rep-1",
        "run-d1-1",
        "n-sec",
        "out",
        "members",
        { offset: 0, limit: 20, order: "asc" },
        expect.any(AbortSignal),
      ),
    );

    fireEvent.click(replayPanel.getByRole("button", { name: "下一页" }));
    expect(await replayPanel.findByText("回放成员21")).toBeInTheDocument();
    expect(portMembersSpy).toHaveBeenLastCalledWith(
      "wf-replay",
      "rep-1",
      "run-d1-1",
      "n-sec",
      "out",
      "members",
      { offset: 20, limit: 20, order: "asc" },
      expect.any(AbortSignal),
    );

    const jumpInput = replayPanel.getByRole("textbox", { name: "跳转页码" });
    fireEvent.change(jumpInput, { target: { value: "3" } });
    fireEvent.keyDown(jumpInput, { key: "Enter" });
    expect(await replayPanel.findByText("回放成员41")).toBeInTheDocument();
    expect(portMembersSpy).toHaveBeenLastCalledWith(
      "wf-replay",
      "rep-1",
      "run-d1-1",
      "n-sec",
      "out",
      "members",
      { offset: 40, limit: 20, order: "asc" },
      expect.any(AbortSignal),
    );

    fireEvent.click(replayPanel.getByRole("button", { name: "当前顺序，点击切换为倒序" }));
    await waitFor(() =>
      expect(portMembersSpy).toHaveBeenLastCalledWith(
        "wf-replay",
        "rep-1",
        "run-d1-1",
        "n-sec",
        "out",
        "members",
        { offset: 0, limit: 20, order: "desc" },
        expect.any(AbortSignal),
      ),
    );
    expect(await replayPanel.findByText("回放成员125")).toBeInTheDocument();
  }, 15_000);
});
