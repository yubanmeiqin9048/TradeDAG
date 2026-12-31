import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  api,
  type DryRunResponse,
  type EventSamplesResponse,
  type NodeType,
  type Revision,
  type Workflow,
} from "@/shared/api/resources";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { toast } from "@/shared/ui/toast";
import { getNodeTypes } from "@/shared/lib/field-catalog";
import { renderWithRouter as render } from "@/test/router";
import { selectOption } from "@/test/ui";

import { GraphEditor } from ".";

const NODE_TYPES: NodeType[] = [...getNodeTypes()];

const WF: Workflow = {
  workflow_id: "wf-dry",
  name: "试运行工作流",
  revision_id: "rev-1",
  paused: true,
  archived: false,
  live_authorized: false,
  simulated_authorized: false,
  entry_count: 2,
  live_authorized_entries: 0,
  simulated_authorized_entries: 0,
  running_entries: 0,
  run_state: "paused",
  has_draft: false,
};

const REV: Revision = {
  workflow_id: "wf-dry",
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
        x: 280,
        y: 80,
        enabled: true,
        name: "候选名单",
        config: {
          kind: "securities",
          securities: [{ market: "SH", code: "600519", name: "贵州茅台" }],
        },
      },
      {
        node_id: "n-wlw",
        x: 520,
        y: 80,
        enabled: true,
        name: "写入观察池",
        config: {
          kind: "watchlist_write",
          watchlist_id: "wl-1",
          operation: "replace",
          update_existing: false,
          capture_fields: [],
        },
      },
      {
        node_id: "t-event",
        x: 60,
        y: 260,
        enabled: true,
        name: "入池触发入口",
        config: {
          kind: "trigger",
          name: "入池触发入口",
          schedule: { mode: "watchlist_event", watchlist_id: "wl-1", change: "joined" },
          run_seconds: 300,
          result_seconds: 60,
          plan_seconds: 60,
        },
      },
      {
        node_id: "n-trade",
        x: 320,
        y: 260,
        enabled: true,
        name: "买入预览",
        config: {
          kind: "trade",
          action: "buy",
          unit_scope: "fixed",
          unit_ids: ["u-1"],
          sizing: {
            mode: "fixed_shares",
            value: { kind: "constant", value: 100, unit: "shares" },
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
            opening_auction: false,
            closing_auction: false,
            pre_submit: false,
          },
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
        target_node_id: "n-wlw",
        target_port_id: "in",
      },
      {
        edge_id: "e3",
        kind: "data",
        source_node_id: "t-event",
        source_port_id: "out",
        target_node_id: "n-trade",
        target_port_id: "in",
      },
    ],
  },
};

function stubCatalog() {
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue({
    items: [
      {
        unit_id: "u-1",
        config: { name: "模拟一", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
        environment: "simulated",
        archived: false,
        cash: "100000",
        reserved_cash: "0",
        occupied_holding_quota: 0,
        cycle_id: "c-1",
        fee_rule: null,
        blockers: [],
        submission_paused: false,
      },
    ],
    total: 1,
    refreshed_at: "2026-11-20T09:35:00+08:00",
  });
  vi.spyOn(api, "formulas").mockResolvedValue({ items: [], total: 0, refreshed_at: "2026-11-20T09:35:00+08:00" });
  vi.spyOn(api, "watchlists").mockResolvedValue([
    {
      watchlist_id: "wl-1",
      name: "早盘观察池",
      lifetime: "trading_day",
      created_at: "2026-11-20T09:30:00+08:00",
      updated_at: "2026-11-20T09:35:00+08:00",
      member_count: 0,
      trading_date: "2026-11-20",
    },
  ]);
  vi.spyOn(api, "workflowDraft").mockResolvedValue({ workflow_id: "wf-dry", draft: null, draft_version: 0 });
  vi.spyOn(api, "saveWorkflowDraft").mockResolvedValue({
    workflow_id: "wf-dry",
    base_revision_id: "rev-1",
    draft_version: 1,
    updated_at: "2026-11-20T09:35:00+08:00",
    graph: REV.graph,
  });
}

afterEach(() => {
  cleanup();
  toast.clear();
  vi.restoreAllMocks();
});

describe("GraphEditor 试运行交互", () => {
  it("支持切换入口/全部入口预览、运行到此节点、查看池差异与预览交易/撤单并重置", async () => {
    stubCatalog();
    const dryRunSpy = vi.spyOn(api, "dryRunWorkflow").mockImplementation(async (_wid, body): Promise<DryRunResponse> => {
      if (body.target_node_id === "n-sec") {
        return {
          workflow_id: "wf-dry",
          source_kind: body.source_kind,
          session_id: body.session_id,
          mode: "single",
          fetched_at: "2026-11-20T09:36:00+08:00",
          reports: [
            {
              workflow_id: "wf-dry",
              source_kind: body.source_kind,
              session_id: body.session_id,
              entry_id: "t-manual",
              entry_name: "早盘手动入口",
              target_node_id: "n-sec",
              covered_node_ids: ["n-sec"],
              status: "succeeded",
              fetched_at: "2026-11-20T09:36:00+08:00",
              event_time: null,
              event_sample_manual: false,
              event_sample_id: null,
              event_sample_label: null,
              problem: null,
              node_results: [
                {
                  result_id: "dr-1",
                  run_id: "dry-1",
                  node_id: "n-sec",
                  status: "succeeded",
                  total: 1,
                  deadline: "2026-11-20T09:40:00+08:00",
                  inputs: [],
                  snapshot_ids: [],
                  problem: null,
                  skipped_total: 0,
                  input_total: 0,
                  submission_problem: null,
                  ports: [
                    {
                      result_id: "dr-1",
                      run_id: "dry-1",
                      node_id: "n-sec",
                      port_id: "out",
                      status: "succeeded",
                      total: 1,
                      skipped_total: 0,
                      input_total: 0,
                      hit_ratio: null,
                    },
                  ],
                  deadline_reason: "本轮最长时长",
                  watchlist_diff: null,
                  set_stats: [],
                  position_limit_actions: [],
                },
              ],
              port_members: {
                "n-sec": [
                  {
                    port_id: "out",
                    members: [
                      {
                        subject: { market: "SH", code: "600519", name: "贵州茅台" },
                        source_ids: [],
                        evaluations: [],
                        score: null,
                        rank: null,
                        sort_node_id: null,
                        shares: null,
                        problem: null,
                        unit_ids: [],
                        holdings: [],
                        computed_fields: [],
                        trade_restricted: false,
                        strategy_hit_count: null,
                        watchlist_snapshot: null,
                        order_event: null,
                        open_orders: [],
                        cancel_actions: [],
                      },
                    ],
                    skipped: [],
                  },
                ],
              },
              watchlist_diffs: [],
              preview_plans: [],
              preview_skips: [],
              preview_cancels: [],
              ephemeral_state_updated: true,
            },
          ],
        };
      }
      return {
        workflow_id: "wf-dry",
        source_kind: body.source_kind,
        session_id: body.session_id,
        mode: body.entry_id === "all" ? "all" : "single",
        fetched_at: "2026-11-20T09:36:10+08:00",
        reports: [
          {
            workflow_id: "wf-dry",
            source_kind: body.source_kind,
            session_id: body.session_id,
            entry_id: "t-manual",
            entry_name: "早盘手动入口",
            target_node_id: null,
            covered_node_ids: ["n-sec", "n-wlw"],
            status: "succeeded",
            fetched_at: "2026-11-20T09:36:10+08:00",
            event_time: null,
            event_sample_manual: false,
            event_sample_id: null,
            event_sample_label: null,
            problem: null,
            node_results: [],
            port_members: {},
            watchlist_diffs: [
              {
                watchlist_id: "wl-1",
                watchlist_name: "早盘观察池",
                lifetime: "trading_day",
                trading_date: "2026-11-20",
                operation: "replace",
                occurred_at: "2026-11-20T09:36:10+08:00",
                joined: [
                  {
                    security: { market: "SH", code: "600519", name: "贵州茅台" },
                    entered_at: "2026-11-20T09:36:10+08:00",
                    entry_price: "100.00",
                    entry_price_problem: null,
                    entry_quote_at: "2026-11-20T09:36:10+08:00",
                    source_ids: [],
                    entry_rank: null,
                    entry_score: null,
                    snapshot_fields: [],
                    updated_at: null,
                  },
                ],
                removed: [],
                updated: [],
                unchanged: [],
                skipped: [],
              },
            ],
            preview_plans: [],
            preview_skips: [],
            preview_cancels: [
              {
                node_id: "n-cxl",
                scope: "current_workflow",
                order_id: "ord-open-1",
                unit_id: "u-1",
                security: { market: "SZ", code: "000001", name: "平安银行" },
                side: "buy",
                limit_price: "9.50",
                shares: 100,
                filled_shares: 0,
                remaining_shares: 100,
                order_status: "挂单中",
                message: "试运行预览撤单（不会发送正式撤单）",
              },
            ],
            ephemeral_state_updated: body.entry_id !== "all",
          },
        ],
      };
    });
    const resetSpy = vi.spyOn(api, "resetDryRunSession").mockResolvedValue({
      workflow_id: "wf-dry",
      session_id: "s-1",
      cleared: true,
    });

    const { container } = render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    // 1. Open "试运行设置" popover, select "全部入口预览" and run dry run
    fireEvent.click(screen.getByRole("button", { name: "试运行设置" }));
    const entrySelect = await screen.findByRole("combobox", { name: "试运行入口" });
    await selectOption(entrySelect, "全部入口预览");
    fireEvent.click(screen.getByRole("button", { name: /^立即试运行$/ }));

    await waitFor(() => expect(dryRunSpy).toHaveBeenCalledTimes(1));
    expect(dryRunSpy.mock.calls[0]?.[1].entry_id).toBe("all");
    // Shows watchlist diff and preview cancel
    expect(await screen.findByText(/股票池差异：早盘观察池/)).toBeInTheDocument();
    expect(await screen.findByText(/加入：贵州茅台 SH\.600519/)).toBeInTheDocument();
    expect(await screen.findByText(/ord-open-1/)).toBeInTheDocument();

    // 2. Select node "候选名单" on canvas, open 3-column debug modal, and run to this node
    const secNode = container.querySelector("[data-canvas-node='n-sec']") as HTMLElement;
    fireEvent.click(secNode);
    const runToNodeBtn = await screen.findByRole("button", { name: /运行到此节点/ });
    fireEvent.click(runToNodeBtn);

    await waitFor(() => expect(dryRunSpy).toHaveBeenCalledTimes(2));
    expect(dryRunSpy.mock.calls[1]?.[1].target_node_id).toBe("n-sec");

    // 2b. Expand 3-column debug modal ("输入 | 参数配置 | 本节点输出") and switch to downstream neighbor without closing
    fireEvent.click(screen.getByRole("button", { name: "展开三栏调试" }));
    expect(await screen.findByRole("region", { name: "上游输入" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "节点配置" })).toBeInTheDocument();
    const outputRegion = screen.getByRole("region", { name: "试算输出" });
    expect(within(outputRegion).getByText("贵州茅台")).toBeInTheDocument();
    const neighborNav = screen.getByRole("navigation", { name: "相邻节点切换" });
    fireEvent.click(within(neighborNav).getByRole("button", { name: "写入观察池" }));
    expect(await screen.findByRole("button", { name: "立即试算到此节点" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "关闭三栏调试" }));

    // 3. Open "试运行设置" popover and click "重置试运行状态" -> calls reset endpoint and clears panel
    fireEvent.click(screen.getByRole("button", { name: "试运行设置" }));
    fireEvent.click(await screen.findByRole("button", { name: /重置试运行状态/ }));
    await waitFor(() => expect(resetSpy).toHaveBeenCalledTimes(1));
  }, 15_000);

  it("事件入口无真实记录时回退手动样本并显示手动标识与双时间戳，有真实记录时默认最近匹配", async () => {
    stubCatalog();
    const listSamplesSpy = vi.spyOn(api, "listEventSamples").mockResolvedValue({
      workflow_id: "wf-dry",
      entry_id: "t-event",
      event_type: "watchlist_event",
      samples: [],
    } satisfies EventSamplesResponse);
    const dryRunSpy = vi.spyOn(api, "dryRunWorkflow").mockResolvedValue({
      workflow_id: "wf-dry",
      source_kind: "revision",
      session_id: "sess-ev",
      mode: "single",
      fetched_at: "2026-11-20T09:40:00+08:00",
      reports: [
        {
          workflow_id: "wf-dry",
          source_kind: "revision",
          session_id: "sess-ev",
          entry_id: "t-event",
          entry_name: "入池触发入口",
          target_node_id: null,
          covered_node_ids: ["t-event", "n-trade"],
          status: "succeeded",
          fetched_at: "2026-11-20T09:40:00+08:00",
          event_time: "2026-11-20T09:31:00+08:00",
          event_sample_manual: true,
          event_sample_id: "manual",
          event_sample_label: "[手动样本] 早盘观察池 · 加入 1 只",
          problem: null,
          node_results: [],
          port_members: {},
          watchlist_diffs: [],
          preview_plans: [],
          preview_skips: [],
          preview_cancels: [],
          ephemeral_state_updated: true,
        },
      ],
    });

    render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    // Select event entry t-event -> fetches real samples, falls back to manual sample form with "手动样本" badge
    fireEvent.click(screen.getByRole("button", { name: "试运行设置" }));
    const entrySelect = await screen.findByRole("combobox", { name: "试运行入口" });
    await selectOption(entrySelect, "入口：入池触发入口");

    await waitFor(() => expect(listSamplesSpy).toHaveBeenCalledWith("wf-dry", "t-event", expect.any(Object), expect.any(AbortSignal)));
    expect(await screen.findByText("手动样本")).toBeInTheDocument();

    // Fill manual security code and run dry run
    const codeInput = await screen.findByLabelText("样本证券代码");
    fireEvent.change(codeInput, { target: { value: "600519" } });
    fireEvent.click(screen.getByRole("button", { name: /^立即试运行$/ }));

    await waitFor(() => expect(dryRunSpy).toHaveBeenCalledTimes(1));
    expect(dryRunSpy.mock.calls[0]?.[1].event_sample?.manual).toBe(true);
    // Both event_time and fetched_at are rendered in the result panel
    expect(await screen.findByText(/事件时间/)).toBeInTheDocument();
    expect(await screen.findByText(/取数时间/)).toBeInTheDocument();
  });

  it("事件入口有真实记录时默认最近匹配记录并可切换其他真实记录", async () => {
    stubCatalog();
    vi.spyOn(api, "listEventSamples").mockResolvedValue({
      workflow_id: "wf-dry",
      entry_id: "t-event",
      event_type: "watchlist_event",
      samples: [
        {
          sample_id: "ev-latest",
          event_type: "watchlist_event",
          event_time: "2026-11-20T09:35:00+08:00",
          manual: false,
          label: "早盘观察池 · 加入 1 只（SZ.000001）",
          watchlist_event: {
            watchlist_id: "wl-1",
            watchlist_name: "早盘观察池",
            change: "joined",
            operation: "add",
            event_time: "2026-11-20T09:35:00+08:00",
            members: [
              {
                security: { market: "SZ", code: "000001", name: "平安银行" },
                entered_at: "2026-11-20T09:35:00+08:00",
                entry_price: "10.00",
                entry_price_problem: null,
                entry_quote_at: "2026-11-20T09:35:00+08:00",
                source_ids: [],
                entry_rank: null,
                entry_score: null,
                snapshot_fields: [],
                updated_at: null,
              },
            ],
            source_workflow_id: null,
            source_entry_id: null,
            source_node_id: null,
            source_run_id: null,
          },
          order_event: null,
        },
        {
          sample_id: "ev-older",
          event_type: "watchlist_event",
          event_time: "2026-11-20T09:31:00+08:00",
          manual: false,
          label: "早盘观察池 · 加入 1 只（SH.600519）",
          watchlist_event: {
            watchlist_id: "wl-1",
            watchlist_name: "早盘观察池",
            change: "joined",
            operation: "add",
            event_time: "2026-11-20T09:31:00+08:00",
            members: [
              {
                security: { market: "SH", code: "600519", name: "贵州茅台" },
                entered_at: "2026-11-20T09:31:00+08:00",
                entry_price: "100.00",
                entry_price_problem: null,
                entry_quote_at: "2026-11-20T09:31:00+08:00",
                source_ids: [],
                entry_rank: null,
                entry_score: null,
                snapshot_fields: [],
                updated_at: null,
              },
            ],
            source_workflow_id: null,
            source_entry_id: null,
            source_node_id: null,
            source_run_id: null,
          },
          order_event: null,
        },
      ],
    } satisfies EventSamplesResponse);
    const dryRunSpy = vi.spyOn(api, "dryRunWorkflow").mockResolvedValue({
      workflow_id: "wf-dry",
      source_kind: "revision",
      session_id: "sess-real",
      mode: "single",
      fetched_at: "2026-11-20T09:42:00+08:00",
      reports: [
        {
          workflow_id: "wf-dry",
          source_kind: "revision",
          session_id: "sess-real",
          entry_id: "t-event",
          entry_name: "入池触发入口",
          target_node_id: null,
          covered_node_ids: ["t-event", "n-trade"],
          status: "succeeded",
          fetched_at: "2026-11-20T09:42:00+08:00",
          event_time: "2026-11-20T09:31:00+08:00",
          event_sample_manual: false,
          event_sample_id: "ev-older",
          event_sample_label: "早盘观察池 · 加入 1 只（SH.600519）",
          problem: null,
          node_results: [],
          port_members: {},
          watchlist_diffs: [],
          preview_plans: [],
          preview_skips: [],
          preview_cancels: [],
          ephemeral_state_updated: true,
        },
      ],
    });

    render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "试运行设置" }));
    const entrySelect = await screen.findByRole("combobox", { name: "试运行入口" });
    await selectOption(entrySelect, "入口：入池触发入口");

    const sampleSelect = await screen.findByRole("combobox", { name: "事件样本" });
    await waitFor(() =>
      expect(sampleSelect).toHaveTextContent("早盘观察池 · 加入 1 只（SZ.000001）"),
    );

    await selectOption(sampleSelect, "早盘观察池 · 加入 1 只（SH.600519）");
    fireEvent.click(screen.getByRole("button", { name: /^立即试运行$/ }));

    await waitFor(() => expect(dryRunSpy).toHaveBeenCalledTimes(1));
    expect(dryRunSpy.mock.calls[0]?.[1].event_sample?.manual).toBe(false);
    expect(dryRunSpy.mock.calls[0]?.[1].event_sample?.sample_id).toBe("ev-older");
  });

  it("formats ETF preview plan prices with 3 decimals and stock prices / fees with 2 decimals in dry-run preview", async () => {
    stubCatalog();
    const etfPreviewPlan = {
      plan_id: "dry-etf-plan",
      batch_id: "dry-batch",
      position: { unit_id: "u-sim", security: { market: "SH" as const, code: "510300", name: "沪深300ETF" } },
      side: "buy" as const,
      limit_price: "1.23",
      shares: 1000,
      estimated_fee: "5",
      deadline: "2026-11-20T09:40:00+08:00",
      deadline_reason: null,
      status: "pending" as const,
      reason: null,
      environment: "simulated" as const,
      rule: {
        priority: 1,
        pricing: { mode: "value" as const, value: { kind: "constant" as const, value: 1.23, unit: "yuan" as const }, offset_mode: "none" as const, offset_value: "0", clamp_to_limits: false },
        confirmation: "manual" as const,
        shortage_policy: "best_effort" as const,
        opening_auction: false,
        closing_auction: false,
        pre_submit: false,
      },
      fee_rule: {
        commission_rate: "0.00025",
        minimum_commission: "5",
        transfer_fee_rate: "0.00001",
        stamp_tax_rate: "0.0005",
        etf_commission_rate: "0.00025",
        etf_minimum_commission: "5",
      },
      generated_at: "2026-11-20T09:36:00+08:00",
      main_node_id: "n-sec",
      intent_ids: ["dry-int-1"],
      input_ids: ["dry-in-1"],
      source_node_ids: ["n-sec"],
      source_actions: ["buy" as const],
      action: "buy" as const,
      current_shares: 0,
      target_shares: 1000,
      delta_shares: 1000,
      cycle_id: null,
      pricing_source_kind: "realtime" as const,
      replaced_by_plan_id: null,
      same_day_sellable: false,
    };
    const stockPreviewPlan = {
      ...etfPreviewPlan,
      plan_id: "dry-stock-plan",
      position: { unit_id: "u-sim", security: { market: "SZ" as const, code: "000001", name: "平安银行" } },
      limit_price: "12.300",
      shares: 100,
      estimated_fee: "5.00",
    };
    vi.spyOn(api, "dryRunWorkflow").mockResolvedValue({
      workflow_id: "wf-dry",
      source_kind: "revision",
      session_id: "sess-etf-preview",
      mode: "single",
      fetched_at: "2026-11-20T09:36:00+08:00",
      reports: [
        {
          workflow_id: "wf-dry",
          source_kind: "revision",
          session_id: "sess-etf-preview",
          entry_id: "t-manual",
          entry_name: "早盘手动入口",
          target_node_id: null,
          covered_node_ids: ["n-sec"],
          status: "succeeded",
          fetched_at: "2026-11-20T09:36:00+08:00",
          event_time: null,
          event_sample_manual: false,
          event_sample_id: null,
          event_sample_label: null,
          problem: null,
          node_results: [],
          port_members: {},
          watchlist_diffs: [],
          preview_plans: [etfPreviewPlan, stockPreviewPlan],
          preview_skips: [],
          preview_cancels: [],
          ephemeral_state_updated: true,
        },
      ],
    });

    render(
      <TooltipProvider>
        <GraphEditor wf={WF} revision={REV} nodeTypes={NODE_TYPES} onSaved={vi.fn()} onClose={vi.fn()} />
      </TooltipProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /^试运行$/ }));
    expect(await screen.findByText(/买入 1000 股 @ 1\.230/)).toBeInTheDocument();
    expect(screen.getByText(/买入 100 股 @ 12\.30/)).toBeInTheDocument();
    expect(screen.queryByText(/12\.300/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/预估费 5\.00 元/)).toHaveLength(2);
  });
});
