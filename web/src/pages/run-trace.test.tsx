import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { api, type Revision, type Run, type RunStockTrace } from "@/api/resources";
import { TooltipProvider } from "@/components/ui/tooltip";
import { renderWithRouter as render } from "@/test/router";

import { RunDetail } from "./workflows";

const NOW = "2026-12-05T02:00:00Z";

const BASE_RUN: Run = {
  run_id: "run-trace-1",
  workflow_id: "wf-1",
  revision_id: "rev-frozen-1",
  entry_id: "entry",
  node_ids: ["src", "route", "buy"],
  run_seconds: 300,
  result_seconds: 60,
  plan_seconds: 60,
  trigger_id: "trg-1",
  started_at: NOW,
  deadline: NOW,
  ended_at: NOW,
  status: "succeeded",
  scheduled_at: null,
  event_id: null,
  event_time: null,
  chain_id: null,
  chain_path: [],
  details_pruned: false,
  details_pruned_at: null,
};

const GRAPH: Revision["graph"] = {
  nodes: [
    {
      node_id: "entry",
      name: "手动入口V1",
      x: 0,
      y: 0,
      enabled: true,
      config: {
        kind: "trigger",
        name: "手动入口V1",
        schedule: { mode: "manual" },
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
      },
    },
    {
      node_id: "src",
      name: "早盘来源V1",
      x: 200,
      y: 0,
      enabled: true,
      config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" },
    },
    {
      node_id: "route",
      name: "双路分流V1",
      x: 420,
      y: 0,
      enabled: true,
      config: {
        kind: "route",
        match_mode: "independent",
        show_other: true,
        show_incomputable: false,
        unit_ids: [],
        rules: [
          {
            port_id: "branch_a",
            name: "分支甲",
            custom_name: true,
            pass_mode: "every_match",
            condition: { kind: "group", combine: "all", items: [] },
          },
          {
            port_id: "branch_b",
            name: "分支乙",
            custom_name: true,
            pass_mode: "every_match",
            condition: { kind: "group", combine: "all", items: [] },
          },
        ],
      },
    },
    {
      node_id: "buy",
      name: "分支甲买入V1",
      x: 680,
      y: 0,
      enabled: true,
      config: {
        kind: "trade",
        action: "buy",
        unit_scope: "fixed",
        unit_ids: ["u-sim"],
        sizing: {
          mode: "fixed_shares",
          value: { kind: "constant", value: 100, unit: "number" },
          direction: "both",
          min_delta_unit: "amount",
        },
        rule: {
          priority: 10,
          pricing: { mode: "fixed", price: "10.00", offset_mode: "none", offset_value: "0" },
          confirmation: "manual",
          shortage_policy: "best_effort",
          opening_auction: false,
          closing_auction: false,
          pre_submit: false,
        },
      },
    },
  ],
  edges: [
    { kind: "start", edge_id: "e0", source_node_id: "entry", source_port_id: "start", target_node_id: "src", target_port_id: "start" },
    { kind: "data", edge_id: "e1", source_node_id: "src", source_port_id: "out", target_node_id: "route", target_port_id: "in" },
    { kind: "data", edge_id: "e2", source_node_id: "route", source_port_id: "branch_a", target_node_id: "buy", target_port_id: "in" },
  ],
};

const FEE_RULE = {
  commission_rate: "0.0003",
  minimum_commission: "5",
  stamp_tax_rate: "0.0005",
  transfer_fee_rate: "0.00001",
  etf_commission_rate: "0.00025",
  etf_minimum_commission: "5",
};

const CATALOG = {
  strategies: [],
  units: [
    {
      unit_id: "u-sim",
      config: { name: "模拟单元甲", max_holdings: 10, max_single_position_pct: null },
      environment: "simulated" as const,
      archived: false,
      cash: "100000",
      reserved_cash: "0",
      occupied_holding_quota: 0,
      blockers: [],
      submission_paused: false,
    },
  ],
  watchlists: [],
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function stubBaseRunPolls() {
  vi.spyOn(api, "runResults").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "batches").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "batchSkips").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
}

it("按代码或简称追踪股票高亮全部多分支路径，并清晰区分已清理、当轮为空与读取失败及跟随/固定模式", async () => {
  stubBaseRunPolls();
  const onToggleFollowLatest = vi.fn();

  const availableTrace: RunStockTrace = {
    run_id: BASE_RUN.run_id,
    workflow_id: BASE_RUN.workflow_id,
    revision_id: BASE_RUN.revision_id,
    entry_id: "entry",
    entry_name: "手动入口V1",
    run_status: "succeeded",
    started_at: NOW,
    ended_at: NOW,
    query: "平安",
    detail_state: "available",
    details_pruned: false,
    details_pruned_at: null,
    node_counts: [],
    formula_snapshots: [
      {
        snapshot_id: "snap-1",
        run_id: BASE_RUN.run_id,
        definition: {
          formula_id: "f1",
          name: "原始冻结指标V1",
          text: "价:DYNAINFO(7);",
          parameters: [],
          outputs: [
            {
              name: "价",
              kind: "number",
              input_requirement: {
                mode: "none",
                uses_history: false,
                uses_event_fields: false,
                uses_dragon_board: false,
                uses_position_fields: false,
                minimum_bars: 0,
              },
            },
          ],
          archived: false,
          builtin: false,
          input_requirement: {
            mode: "none",
            uses_history: false,
            uses_event_fields: false,
            uses_dragon_board: false,
            uses_position_fields: false,
            minimum_bars: 0,
          },
        },
        use: {
          formula_id: "f1",
          outputs: ["价"],
          parameters: {},
          inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 1 },
        },
      },
    ],
    matches: [
      {
        security: { market: "SZ", code: "000001", name: "平安银行" },
        visited_node_ids: ["src", "route", "buy"],
        traversed_edge_ids: ["e1", "e2"],
        protected: true,
        has_member_details: true,
        hops: [
          {
            node_id: "route",
            node_kind: "route",
            node_name: "双路分流V1",
            result_id: "r-route",
            result_status: "succeeded",
            port_id: "branch_a",
            member_kind: "delivered",
            matched_port_id: "branch_a",
            stop_reason: null,
            evaluations: [],
            outputs: {},
            snapshot_ids: ["snap-1"],
            rank: 1,
            score: 95,
            shares: null,
            strategy_hit_count: null,
            source_ids: [],
            holdings: [],
            computed_fields: [],
            unit_ids: ["u-sim"],
            watchlist_snapshot: {
              security: { market: "SZ", code: "000001", name: "平安银行" },
              entered_at: NOW,
              entry_price: "10.00",
              entry_quote_at: NOW,
              entry_price_problem: null,
              source_ids: ["niulai/s1"],
              entry_rank: 1,
              entry_score: 95,
              snapshot_fields: [],
              updated_at: NOW,
            },
            order_event: null,
            open_orders: [],
            cancel_actions: [],
            trade_restricted: false,
            problem: null,
          },
        ],
        units: [
          {
            unit_id: "u-sim",
            environment: "simulated",
            plans: [
              {
                plan_id: "plan-1",
                batch_id: "batch-1",
                intent_ids: ["i-1"],
                main_node_id: "buy",
                position: { unit_id: "u-sim", security: { market: "SZ", code: "000001", name: "平安银行" } },
                side: "buy",
                limit_price: "9.70",
                shares: 100,
                estimated_fee: "5.00",
                fee_rule: FEE_RULE,
                rule: {
                  priority: 10,
                  pricing: { mode: "fixed", price: "9.70", offset_mode: "none", offset_value: "0" },
                  confirmation: "manual",
                  shortage_policy: "best_effort",
                  opening_auction: false,
                  closing_auction: false,
                  pre_submit: false,
                },
                input_ids: [],
                generated_at: NOW,
                deadline: NOW,
                status: "submitted",
                reason: null,
                cycle_id: "c1",
                environment: "simulated",
                deadline_reason: null,
                action: "rebalance",
                current_shares: 100,
                target_shares: 200,
                delta_shares: 100,
                source_node_ids: ["buy"],
                source_actions: ["rebalance"],
                pricing_source_kind: "frozen",
              },
            ],
            skips: [],
            orders: [
              {
                order_id: "ord-1",
                plan_id: "plan-1",
                external_order_id: null,
                send_state: "terminal_received",
                acceptance: "accepted",
                termination: "filled",
                cancel_state: "none",
                filled_shares: 100,
                filled_amount: "970.00",
                calculated_fee: "5.00",
                reconciliation: "reconciled",
                environment: "simulated",
                effective_at: NOW,
                remaining_shares: 0,
                waiting_reason: null,
                actions: {
                  can_cancel: false,
                  cancel_blocked_reason: "委托已终结，无法撤单",
                  can_query: false,
                  can_add_evidence: false,
                  is_unknown: false,
                },
              },
            ],
            fills: [
              {
                fill_id: "fill-1",
                broker_fill_id: "",
                order_id: "ord-1",
                external_order_id: "",
                trading_date: "2026-12-05",
                shares: 100,
                amount: "970.00",
              },
            ],
          },
        ],
      },
    ],
  };

  const traceSpy = vi.spyOn(api, "traceRunStock").mockImplementation(async (_runId, query) => {
    if (query === "平安") return availableTrace;
    if (query === "000002") {
      return { ...availableTrace, query, detail_state: "pruned", details_pruned: true, matches: [] };
    }
    if (query === "600999") {
      return { ...availableTrace, query, detail_state: "empty", details_pruned: false, matches: [] };
    }
    throw new ApiError(503, { code: "read_failed", message: "历史轮次应保留的原公式快照缺失" });
  });

  render(
    <TooltipProvider>
      <RunDetail
        run={{ ...BASE_RUN, details_pruned: true }}
        graph={GRAPH}
        kindName={(k) => k}
        catalog={CATALOG}
        followLatest={false}
        latestRunId="run-newer-2"
        onToggleFollowLatest={onToggleFollowLatest}
      />
    </TooltipProvider>,
  );

  // Follow-latest vs pin-run toggle
  const toggleBtn = screen.getByRole("button", { name: /已固定本轮/ });
  fireEvent.click(toggleBtn);
  expect(onToggleFollowLatest).toHaveBeenCalledWith(true);

  const searchInput = screen.getByLabelText("按代码或简称追踪股票");
  const submitBtn = screen.getByRole("button", { name: "追踪" });

  // 1. Available stock trace with frozen node name, morning watchlist snapshot, unit plan/order/fill & frozen formula snapshot
  fireEvent.change(searchInput, { target: { value: "平安" } });
  fireEvent.click(submitBtn);
  const panel = await screen.findByTestId("stock-trace-panel");
  await waitFor(() => expect(within(panel).getByText("1 只命中")).toBeInTheDocument());
  expect(within(panel).getByText("受保护交易依据")).toBeInTheDocument();
  expect(within(panel).getByText("双路分流V1")).toBeInTheDocument();
  expect(within(panel).getByText(/入池价 10\.00/)).toBeInTheDocument();
  expect(within(panel).getByText(/调仓 ·/)).toBeInTheDocument();
  expect(within(panel).getByText(/100 → 200/)).toBeInTheDocument();
  expect(within(panel).getByRole("link", { name: /P-PLAN/i })).toHaveAttribute(
    "href",
    expect.stringContaining("/plans/plan-1"),
  );
  expect(within(panel).getByRole("link", { name: /原单 O-ORD-/i })).toHaveAttribute(
    "href",
    expect.stringContaining("/execution/orders/ord-1"),
  );
  expect(within(panel).getByText(/原始冻结指标V1/)).toBeInTheDocument();

  // 2. Pruned detail state
  fireEvent.change(searchInput, { target: { value: "000002" } });
  fireEvent.click(submitBtn);
  await waitFor(() => expect(within(panel).getByText(/超过保留期限的非交易逐股中间明细已清理/)).toBeInTheDocument());

  // 3. Empty detail state
  fireEvent.change(searchInput, { target: { value: "600999" } });
  fireEvent.click(submitBtn);
  await waitFor(() => expect(within(panel).getByText(/本轮次未命中/)).toBeInTheDocument());

  // 4. Read failure state
  fireEvent.change(searchInput, { target: { value: "corrupt" } });
  fireEvent.click(submitBtn);
  await waitFor(() => expect(within(panel).getByText(/历史轮次应保留的原公式快照缺失/)).toBeInTheDocument());
  expect(traceSpy).toHaveBeenCalledTimes(4);
});
