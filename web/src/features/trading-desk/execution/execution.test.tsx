import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { renderApp, renderPage as render, startAt } from "@/test/router";
import { ApiError } from "@/shared/api/client";
import {
  api,
  type BookedFill,
  type Evidence,
  type EvidenceInput,
  type Order,
  type Plan,
  type SimulatedMatch,
  type Unit,
} from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { mockIntersectionObserver } from "@/test/intersection";

import { ExecutionPage } from "./execution-page";

const NOW = "2026-11-20T02:00:00Z";
const EMPTY_PAGE = { items: [], total: 0, refreshed_at: NOW };

const SAMPLE_PLAN: Plan = {
  plan_id: "plan-alpha-01",
  batch_id: "batch-01",
  intent_ids: ["intent-01"],
  main_node_id: "node-buy",
  position: { unit_id: "unit-alpha-01", security: { market: "SH", code: "600519" } },
  side: "buy",
  limit_price: "100.00",
  shares: 300,
  estimated_fee: "12.50",
  fee_rule: {
    commission_rate: "0.00025",
    minimum_commission: "5",
    transfer_fee_rate: "0.00001",
    stamp_tax_rate: "0.0005",
    etf_commission_rate: "0.00025",
    etf_minimum_commission: "5",
  },
  rule: {
    priority: 1,
    pricing: { mode: "counterparty", rank: 1, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
    confirmation: "manual",
    shortage_policy: "best_effort",
  },
  input_ids: [],
  generated_at: NOW,
  deadline: "2026-11-20T02:10:00Z",
  status: "submitted",
  reason: null,
  environment: "live",
  pricing_source_kind: "realtime",
  action: "buy",
  current_shares: 0,
  target_shares: 300,
  delta_shares: 300,
  source_node_ids: ["node-buy"],
  source_actions: ["buy"],
  same_day_sellable: false,
};

const SAMPLE_UNIT: Unit = {
  unit_id: "unit-alpha-01",
  config: { name: "动量主仓", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
  archived: false,
  cash: "50000.00",
  reserved_cash: "0.00",
  environment: "live",
  submission_paused: false,
  occupied_holding_quota: 1,
  blockers: [],
};

startAt("/execution");
afterEach(() => {
  cleanup();
  toast.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("先显示原单要点，各明细进入视口后才读取", async () => {
  const reveal = mockIntersectionObserver();
  const order: Order = {
    order_id: "ord-visible-01",
    plan_id: SAMPLE_PLAN.plan_id,
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "open",
    cancel_state: "none",
    reconciliation: "tracking",
    external_order_id: "00777",
    filled_shares: 100,
    filled_amount: "10000.00",
    calculated_fee: "5.00",
    environment: "live",
    remaining_shares: 200,
    actions: {
      can_cancel: true,
      cancel_blocked_reason: null,
      can_query: true,
      can_add_evidence: true,
      is_unknown: false,
    },
  };
  vi.spyOn(api, "orders").mockResolvedValue({ ...EMPTY_PAGE, items: [order], total: 1 });
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 1, needs_evidence: 0, tracking: 1, reconciled: 0, possibly_sent: 0, refreshed_at: NOW,
  });
  vi.spyOn(api, "plan").mockResolvedValue(SAMPLE_PLAN);
  vi.spyOn(api, "units").mockResolvedValue(EMPTY_PAGE);
  const fills = vi.spyOn(api, "fills").mockResolvedValue(EMPTY_PAGE);
  const evidence = vi.spyOn(api, "evidence").mockResolvedValue(EMPTY_PAGE);

  render(<ExecutionPage />);

  expect(await screen.findByText("SH600519")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "查询终端" })).toBeEnabled();
  expect(fills).not.toHaveBeenCalled();
  expect(evidence).not.toHaveBeenCalled();
  expect(screen.queryByText("尚无入账成交")).not.toBeInTheDocument();
  expect(screen.queryByText("尚无券商证据")).not.toBeInTheDocument();

  reveal(screen.getByRole("heading", { name: "成交明细" }));
  expect(await screen.findByText("尚无入账成交")).toBeInTheDocument();
  expect(fills).toHaveBeenCalledWith(order.order_id, { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal));
  expect(evidence).not.toHaveBeenCalled();

  reveal(screen.getByRole("heading", { name: "券商证据" }));
  expect(await screen.findByText("尚无券商证据")).toBeInTheDocument();
  expect(evidence).toHaveBeenCalledWith(order.order_id, { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal));
});

it("阻挡链接能打开已核对且已离开队列的原单", async () => {
  window.location.hash = "#/execution/orders/original-order";
  const order: Order = {
    order_id: "original-order",
    plan_id: "fixed-plan",
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "filled",
    cancel_state: "none",
    reconciliation: "reconciled",
    external_order_id: "00572",
    filled_shares: 100,
    filled_amount: "1000",
    calculated_fee: "5",
    environment: "live",
    remaining_shares: 0,
    actions: {
      can_cancel: false,
      cancel_blocked_reason: "当前终态为「已全部成交」，无需撤单",
      can_query: false,
      can_add_evidence: false,
      is_unknown: false,
    },
  };
  vi.spyOn(api, "orders").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "order").mockResolvedValue(order);
  vi.spyOn(api, "evidence").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "fills").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "units").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "plan").mockRejectedValue(new ApiError(404, { code: "not_found", message: "计划不存在" }));

  renderApp();

  expect(await screen.findByText(/券商编号 00572/)).toBeInTheDocument();
  expect(screen.getByText(/当前不在左侧筛选队列中/)).toBeInTheDocument();
  expect(screen.getAllByText("已全部成交").length).toBeGreaterThanOrEqual(1);
  expect(screen.queryByRole("button", { name: /撤单/ })).not.toBeInTheDocument();
});

it("支持左栏状态导航与搜索筛选、展示执行进度与成交汇总及证据时间线", async () => {
  const needsOrder: Order = {
    order_id: "ord-needs-01",
    plan_id: "plan-alpha-01",
    send_state: "possibly_sent",
    acceptance: "unknown",
    termination: "unknown",
    cancel_state: "none",
    reconciliation: "needs_evidence",
    external_order_id: "00991",
    filled_shares: 0,
    filled_amount: "0",
    calculated_fee: "0",
    environment: "live",
    remaining_shares: 300,
    actions: {
      can_cancel: false,
      cancel_blocked_reason: "尚未确认终端已受理，请先查询或补录证据",
      can_query: true,
      can_add_evidence: true,
      is_unknown: true,
    },
  };
  const reconciledOrder: Order = {
    order_id: "ord-done-02",
    plan_id: "plan-alpha-01",
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "filled",
    cancel_state: "none",
    reconciliation: "reconciled",
    external_order_id: "00882",
    filled_shares: 300,
    filled_amount: "30015.00",
    calculated_fee: "12.80",
    environment: "live",
    remaining_shares: 0,
    actions: {
      can_cancel: false,
      cancel_blocked_reason: "当前终态为「已全部成交」，无需撤单",
      can_query: false,
      can_add_evidence: false,
      is_unknown: false,
    },
  };
  const fills: BookedFill[] = [
    {
      fill_id: "fill-1",
      order_id: "ord-done-02",
      external_order_id: "00882",
      trading_date: "2026-11-20",
      shares: 100,
      amount: "10005.00",
      broker_fill_id: "000101",
    },
    {
      fill_id: "fill-2",
      order_id: "ord-done-02",
      external_order_id: "00882",
      trading_date: "2026-11-20",
      shares: 200,
      amount: "20010.00",
      broker_fill_id: "000102",
    },
  ];
  const evidences: Evidence[] = [
    {
      evidence_id: "ev-0001",
      order_id: "ord-done-02",
      external_order_id: "00882",
      observed_at: NOW,
      trading_date: "2026-11-20",
      source_reference: "交割单 2026-11-20 第 5 行",
      fact: "filled",
      cumulative_shares: 300,
      cancelled_shares: 0,
      cumulative_amount: "30015.00",
      resource_rejected: false,
      fills: [
        {
          fill_id: "000101",
          order_id: "ord-done-02",
          external_order_id: "00882",
          trading_date: "2026-11-20",
          shares: 100,
          amount: "10005.00",
        },
      ],
    },
  ];

  vi.spyOn(api, "orders").mockImplementation(async (q) => {
    if (q.reconciliation === "needs_evidence") return { items: [needsOrder], total: 1, refreshed_at: NOW };
    if (q.reconciliation === "tracking") return { items: [], total: 0, refreshed_at: NOW };
    if (q.reconciliation === "reconciled") return { items: [reconciledOrder], total: 1, refreshed_at: NOW };
    return { items: [needsOrder, reconciledOrder], total: 2, refreshed_at: NOW };
  });
  vi.spyOn(api, "order").mockImplementation(async (id) => (id === "ord-done-02" ? reconciledOrder : needsOrder));
  vi.spyOn(api, "plan").mockResolvedValue(SAMPLE_PLAN);
  vi.spyOn(api, "units").mockResolvedValue({ items: [SAMPLE_UNIT], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "fills").mockImplementation(async (id) =>
    id === "ord-done-02" ? { items: fills, total: 2, refreshed_at: NOW } : EMPTY_PAGE,
  );
  vi.spyOn(api, "evidence").mockImplementation(async (id) =>
    id === "ord-done-02" ? { items: evidences, total: 1, refreshed_at: NOW } : EMPTY_PAGE,
  );

  render(<ExecutionPage />);

  expect(await screen.findByRole("tab", { name: /全部/ })).toHaveAttribute("aria-selected", "true");
  expect(await screen.findByText("#00991")).toBeInTheDocument();
  expect(screen.getByText("#00882")).toBeInTheDocument();
  expect(await screen.findByText(/委托可能已发送，结果未知。系统不会重发/)).toBeInTheDocument();
  expect(await screen.findByText("动量主仓")).toBeInTheDocument();
  expect(screen.getByText("SH600519")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("tab", { name: /已完结/ }));

  expect(await screen.findByText("成交均价 100.05 元")).toBeInTheDocument();
  expect(await screen.findByText("合计（2 笔）")).toBeInTheDocument();
  expect(await screen.findByText("交割单 2026-11-20 第 5 行")).toBeInTheDocument();

  const searchInput = screen.getByLabelText("搜索委托");
  fireEvent.change(searchInput, { target: { value: "not-found-xyz" } });
  expect(screen.getByText("没有匹配的委托")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "清空搜索" }));
  expect(await screen.findByText("#00882")).toBeInTheDocument();
  expect((await screen.findAllByText("000101")).length).toBeGreaterThanOrEqual(1);
});

it("按原身份查询与通过 ConfirmDialog 确认撤单（不使用 window.confirm）", async () => {
  const openOrder: Order = {
    order_id: "ord-open-01",
    plan_id: "plan-alpha-01",
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "open",
    cancel_state: "none",
    reconciliation: "tracking",
    external_order_id: "00777",
    filled_shares: 100,
    filled_amount: "10000.00",
    calculated_fee: "5.00",
    environment: "live",
    remaining_shares: 200,
    actions: {
      can_cancel: true,
      cancel_blocked_reason: null,
      can_query: true,
      can_add_evidence: true,
      is_unknown: false,
    },
  };
  let currentOrder = openOrder;

  const confirmSpy = vi.spyOn(window, "confirm");
  vi.spyOn(api, "orders").mockImplementation(async (q) => {
    if (q.reconciliation === "tracking" || !q.reconciliation) {
      return { items: [currentOrder], total: 1, refreshed_at: NOW };
    }
    return EMPTY_PAGE;
  });
  vi.spyOn(api, "order").mockImplementation(async () => currentOrder);
  vi.spyOn(api, "plan").mockResolvedValue(SAMPLE_PLAN);
  vi.spyOn(api, "units").mockResolvedValue({ items: [SAMPLE_UNIT], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "fills").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "evidence").mockResolvedValue(EMPTY_PAGE);

  const querySpy = vi.spyOn(api, "queryOrder").mockImplementation(async () => currentOrder);
  const cancelSpy = vi.spyOn(api, "cancelOrder").mockImplementation(async () => {
    currentOrder = {
      ...currentOrder,
      cancel_state: "requested",
      actions: {
        ...currentOrder.actions!,
        can_cancel: false,
        cancel_blocked_reason: "撤单请求在途中，暂不可重复发起",
      },
    };
    return currentOrder;
  });

  window.location.hash = "#/execution/orders/ord-open-01";
  render(<ExecutionPage />);

  expect(await screen.findByText(/券商编号 00777/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "查询终端" }));
  await waitFor(() => expect(querySpy).toHaveBeenCalledTimes(1));

  fireEvent.click(screen.getByRole("button", { name: "撤单" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(within(dialog).getByText("确认请求撤单")).toBeInTheDocument();
  expect(within(dialog).getByText(/00777/)).toBeInTheDocument();
  expect(confirmSpy).not.toHaveBeenCalled();

  fireEvent.click(within(dialog).getByRole("button", { name: "确认撤单" }));
  await waitFor(() => expect(cancelSpy).toHaveBeenCalledTimes(1));
  expect(await screen.findByText(/撤单不可用：撤单请求在途中/)).toBeInTheDocument();
});

it("在右侧 Sheet 抽屉中补录券商证据，并在 commit_unknown 后沿用同一身份重试成功", async () => {
  const needsOrder: Order = {
    order_id: "ord-ev-01",
    plan_id: "plan-alpha-01",
    send_state: "possibly_sent",
    acceptance: "unknown",
    termination: "unknown",
    cancel_state: "none",
    reconciliation: "needs_evidence",
    external_order_id: null,
    filled_shares: 0,
    filled_amount: "0",
    calculated_fee: "0",
    environment: "live",
    remaining_shares: 300,
    actions: {
      can_cancel: false,
      cancel_blocked_reason: "尚未确认终端已受理，请先查询或补录证据",
      can_query: true,
      can_add_evidence: true,
      is_unknown: true,
    },
  };
  let currentOrder = needsOrder;
  const submitted: { key: string; body: EvidenceInput }[] = [];

  vi.spyOn(api, "orders").mockImplementation(async (q) => {
    if (q.reconciliation === "needs_evidence" || !q.reconciliation) {
      return currentOrder.reconciliation === "needs_evidence"
        ? { items: [currentOrder], total: 1, refreshed_at: NOW }
        : EMPTY_PAGE;
    }
    return EMPTY_PAGE;
  });
  vi.spyOn(api, "order").mockImplementation(async () => currentOrder);
  vi.spyOn(api, "plan").mockResolvedValue(SAMPLE_PLAN);
  vi.spyOn(api, "units").mockResolvedValue({ items: [SAMPLE_UNIT], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "fills").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "evidence").mockResolvedValue(EMPTY_PAGE);

  vi.spyOn(api, "addEvidence").mockImplementation(async (key, _id, body) => {
    submitted.push({ key, body });
    if (submitted.length === 1) {
      throw new ApiError(500, { code: "commit_unknown", message: "未收到回应" });
    }
    currentOrder = {
      ...currentOrder,
      send_state: "terminal_received",
      acceptance: "accepted",
      termination: "filled",
      reconciliation: "reconciled",
      external_order_id: body.external_order_id,
      filled_shares: body.cumulative_shares ?? 0,
      filled_amount: String(body.cumulative_amount ?? "0"),
    };
    return currentOrder;
  });

  render(<ExecutionPage />);

  expect(await screen.findByText(/委托可能已发送，结果未知/)).toBeInTheDocument();

  expect(screen.getAllByRole("button", { name: "补录证据" })).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "补录证据" }));
  const sheet = await screen.findByRole("dialog");
  expect(within(sheet).getByText("补录券商证据")).toBeInTheDocument();

  expect(within(sheet).getByText(/请填写凭证来源/)).toBeInTheDocument();
  fireEvent.change(within(sheet).getByLabelText("凭证来源"), { target: { value: "交割单 2026-11-20 第 1 行" } });

  fireEvent.click(within(sheet).getByRole("button", { name: "添加成交" }));
  fireEvent.click(within(sheet).getByRole("button", { name: "添加成交" }));

  const fillIds = within(sheet).getAllByLabelText("成交编号");
  const fillShares = within(sheet).getAllByLabelText("股数");
  const fillAmounts = within(sheet).getAllByLabelText("金额");

  fireEvent.change(fillIds[0], { target: { value: "000101" } });
  fireEvent.change(fillShares[0], { target: { value: "100" } });
  fireEvent.change(fillAmounts[0], { target: { value: "10000.10" } });

  fireEvent.change(fillIds[1], { target: { value: "000102" } });
  fireEvent.change(fillShares[1], { target: { value: "200" } });
  fireEvent.change(fillAmounts[1], { target: { value: "20000.25" } });

  expect(within(sheet).getByText(/合计 300 股 · 30,000\.35 元/)).toBeInTheDocument();
  fireEvent.click(within(sheet).getByRole("button", { name: "按逐笔汇总填入" }));
  expect(within(sheet).getByLabelText("累计成交（股）")).toHaveValue("300");
  expect(within(sheet).getByLabelText("累计成交金额（元）")).toHaveValue("30000.35");

  expect(within(sheet).getByText("填写逐笔成交时需要券商委托编号")).toBeInTheDocument();
  fireEvent.change(within(sheet).getByLabelText("券商委托编号"), { target: { value: "00588" } });

  fireEvent.click(within(sheet).getByRole("button", { name: "提交证据" }));
  expect(await within(sheet).findByRole("alert")).toHaveTextContent(/结果未知/);
  const retryBtn = within(sheet).getByRole("button", { name: "按原身份重试" });

  fireEvent.click(retryBtn);
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

  expect(submitted).toHaveLength(2);
  expect(submitted[1].key).toBe(submitted[0].key);
  expect(submitted[1].body.evidence_id).toBe(submitted[0].body.evidence_id);
  expect(submitted[1].body.external_order_id).toBe("00588");
  expect(submitted[1].body.fills[0].fill_id).toBe("000101");
  expect(submitted[1].body.cumulative_amount).toBe("30000.35");
});

it("首屏挂载仅发起 1 次 /orders 分页查询与 1 次 /orders/summary 计数查询", async () => {
  const ordersSpy = vi.spyOn(api, "orders").mockResolvedValue(EMPTY_PAGE);
  const summarySpy = vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 5,
    tracking: 2,
    needs_evidence: 1,
    reconciled: 2,
    possibly_sent: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue(EMPTY_PAGE);

  render(<ExecutionPage />);

  expect(await screen.findByRole("tab", { name: /5\s*全部/ })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: /1\s*需补证据/ })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: /2\s*进行中/ })).toBeInTheDocument();
  expect(ordersSpy).toHaveBeenCalledTimes(1);
  expect(summarySpy).toHaveBeenCalledTimes(1);
});

it("汇总失败不会把分页结果推算成分类总数，刷新失败也不提示成功", async () => {
  vi.spyOn(api, "orders").mockResolvedValue({ ...EMPTY_PAGE, total: 350 });
  const summary = vi.spyOn(api, "orderSummary").mockRejectedValue(new ApiError(503, {
    code: "read_failed", message: "统计暂不可用",
  }));
  vi.spyOn(api, "units").mockResolvedValue(EMPTY_PAGE);
  render(<ExecutionPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("分类数量暂不可用");
  expect(screen.getByRole("tab", { name: /—\s*需补证据/ })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: /—\s*进行中/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "刷新委托列表" }));
  await waitFor(() => expect(summary).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "刷新委托列表" })).not.toBeDisabled());
  expect(screen.getByRole("button", { name: "刷新委托列表" })).not.toHaveAttribute("data-feedback", "done");
  summary.mockResolvedValue({ total: 350, tracking: 250, needs_evidence: 50, reconciled: 50,
    possibly_sent: 25, refreshed_at: NOW });
  fireEvent.click(screen.getByRole("button", { name: "重试统计" }));
  expect(await screen.findByRole("tab", { name: /250\s*进行中/ })).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  summary.mockRejectedValue(new ApiError(503, { code: "read_failed", message: "统计再次失败" }));
  fireEvent.click(screen.getByRole("button", { name: "刷新委托列表" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("分类数量保留上次成功结果，可能已过时");
  expect(screen.getByRole("tab", { name: /250\s*进行中/ })).toBeInTheDocument();
});

it("模拟原单详情展示撮合依据、竞价跳过与不可用行情时间、完整溯源链，并隔离实盘核对与补证", async () => {
  const reveal = mockIntersectionObserver();
  const simUnit: Unit = {
    unit_id: "unit-sim-01",
    config: { name: "五档模拟仓", max_holdings: 3, max_single_position_pct: null, base_position_limit_pct: "1" },
    archived: false,
    cash: "80000.00",
    reserved_cash: "12000.00",
    environment: "simulated",
    cycle_id: "cycle-sim-01",
    submission_paused: false,
    occupied_holding_quota: 1,
    blockers: [],
  };
  const simPlan: Plan = {
    ...SAMPLE_PLAN,
    plan_id: "plan-sim-01",
    batch_id: "batch-sim-01",
    main_node_id: "buy-sim",
    position: { unit_id: simUnit.unit_id, security: { market: "SZ", code: "000001" } },
    limit_price: "10.03",
    shares: 3000,
    estimated_fee: "10.20",
    cycle_id: "cycle-sim-01",
    environment: "simulated",
  };
  const simOrder: Order = {
    order_id: "ord-sim-01",
    plan_id: simPlan.plan_id,
    external_order_id: null,
    send_state: "not_sent",
    acceptance: "accepted",
    termination: "open",
    cancel_state: "none",
    filled_shares: 1800,
    filled_amount: "18016.00",
    calculated_fee: "5.18",
    reconciliation: "tracking",
    environment: "simulated",
    effective_at: "2026-11-20T01:18:00+00:00",
    remaining_shares: 1200,
    waiting_reason: "对手盘不足，余量 1,200 股继续挂单等待",
    actions: {
      can_cancel: true,
      cancel_blocked_reason: null,
      can_query: false,
      can_add_evidence: false,
      is_unknown: false,
    },
  };
  const matches: SimulatedMatch[] = [
    {
      match_id: "m-open-skip",
      order_id: simOrder.order_id,
      mode: "open_auction",
      outcome: "skipped",
      update_id: null,
      effective_at: "2026-11-20T01:18:00+00:00",
      observed_at: "2026-11-20T01:25:05+00:00",
      quote_received_at: "2026-11-20T01:25:05+00:00",
      quote_source_time: null,
      quote_sequence: null,
      levels: [],
      auction_price: null,
      auction_shares: null,
      filled_shares: 0,
      filled_amount: "0",
      fee_delta: "0",
      cumulative_filled_shares: 0,
      remaining_shares: 3000,
      waiting_reason: "开盘集合竞价跳过：缺少可靠的最终竞价价格或成交股数；未成交余量等待连续竞价",
    },
    {
      match_id: "m-cont-partial",
      order_id: simOrder.order_id,
      mode: "continuous",
      outcome: "partial",
      update_id: "upd-50",
      effective_at: "2026-11-20T01:18:00+00:00",
      observed_at: "2026-11-20T01:31:01+00:00",
      quote_received_at: "2026-11-20T01:31:01+00:00",
      quote_source_time: "2026-11-20T01:31:01+00:00",
      quote_sequence: 50,
      levels: [
        {
          rank: 1,
          price: "10.00",
          visible_shares: 1000,
          available_shares: 1000,
          filled_shares: 1000,
          amount: "10000.00",
          fill_id: "sim-fill-1",
        },
        {
          rank: 2,
          price: "10.02",
          visible_shares: 800,
          available_shares: 800,
          filled_shares: 800,
          amount: "8016.00",
          fill_id: "sim-fill-2",
        },
      ],
      auction_price: null,
      auction_shares: null,
      filled_shares: 1800,
      filled_amount: "18016.00",
      fee_delta: "5.18",
      cumulative_filled_shares: 1800,
      remaining_shares: 1200,
      waiting_reason: "对手盘不足，余量 1,200 股继续挂单等待",
    },
  ];
  const simFills: BookedFill[] = [
    {
      fill_id: "sim-fill-1",
      broker_fill_id: "",
      order_id: simOrder.order_id,
      external_order_id: "",
      trading_date: "2026-11-20",
      shares: 1000,
      amount: "10000.00",
    },
  ];

  vi.spyOn(api, "orders").mockResolvedValue({ ...EMPTY_PAGE, items: [simOrder], total: 1 });
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 1,
    tracking: 1,
    needs_evidence: 0,
    reconciled: 0,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plan").mockResolvedValue(simPlan);
  vi.spyOn(api, "batch").mockResolvedValue({
    batch_id: simPlan.batch_id,
    workflow_id: "wf-sim-01",
    run_id: "run-sim-01",
    intents: [],
    plan_seconds: 60,
  });
  vi.spyOn(api, "workflows").mockResolvedValue({
    items: [
      {
        workflow_id: "wf-sim-01",
        name: "五档实时模拟策略",
        revision_id: "rev-1",
        paused: false,
        archived: false,
        live_authorized: false,
        simulated_authorized: true,
        entry_count: 1,
        live_authorized_entries: 0,
        simulated_authorized_entries: 1,
        running_entries: 1,
        run_state: "running",
        has_draft: false,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue({ ...EMPTY_PAGE, items: [simUnit], total: 1 });
  vi.spyOn(api, "fills").mockResolvedValue({ ...EMPTY_PAGE, items: simFills, total: 1 });
  const evidenceSpy = vi.spyOn(api, "evidence").mockResolvedValue(EMPTY_PAGE);
  const matchesSpy = vi.spyOn(api, "orderMatches").mockResolvedValue({
    ...EMPTY_PAGE,
    items: matches,
    total: matches.length,
  });
  const cancelSpy = vi.spyOn(api, "cancelOrder").mockResolvedValue({
    ...simOrder,
    termination: "remainder_cancelled",
    cancel_state: "confirmed",
    reconciliation: "reconciled",
    remaining_shares: 0,
    waiting_reason: null,
    actions: {
      can_cancel: false,
      cancel_blocked_reason: "当前终态为「已撤余量」，无需撤单",
      can_query: false,
      can_add_evidence: false,
      is_unknown: false,
    },
  });

  render(<ExecutionPage />);

  expect(await screen.findByText("SZ000001")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /查询终端/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /补录证据/ })).not.toBeInTheDocument();
  expect(screen.queryByText(/券商编号/)).not.toBeInTheDocument();
  expect(evidenceSpy).not.toHaveBeenCalled();

  expect(screen.getByText(/对手盘不足，余量 1,200 股继续挂单等待/)).toBeInTheDocument();
  expect(await screen.findByRole("link", { name: "五档实时模拟策略" })).toHaveAttribute("href", expect.stringContaining("#/workflows/wf-sim-01?from="));
  expect(screen.getByText(/buy-sim/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /模拟周期 C-CYCL/i })).toBeInTheDocument();

  reveal(screen.getByRole("heading", { name: "模拟撮合记录" }));
  expect(await screen.findByText(/开盘集合竞价跳过：缺少可靠的最终竞价价格或成交股数/)).toBeInTheDocument();
  expect(screen.getByText("行情时间不可用")).toBeInTheDocument();
  expect(screen.getByText("10.02")).toBeInTheDocument();
  expect(screen.getByText(/行情序号 50/)).toBeInTheDocument();
  expect(matchesSpy).toHaveBeenCalledWith(simOrder.order_id, { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal));
  const matchesCard = screen.getByRole("heading", { name: /模拟撮合记录/ }).closest("section")!;
  fireEvent.click(within(matchesCard).getByRole("button", { name: "当前最早在前，点击切换为最新在前" }));
  await waitFor(() =>
    expect(matchesSpy).toHaveBeenCalledWith(simOrder.order_id, { offset: 0, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );

  fireEvent.click(screen.getByRole("button", { name: "撤销余单" }));
  const dialog = within(await screen.findByRole("alertdialog"));
  expect(dialog.getByText(/不会访问交易终端/)).toBeInTheDocument();
  expect(dialog.queryByText(/券商编号/)).not.toBeInTheDocument();
  fireEvent.click(dialog.getByRole("button", { name: "确认撤销模拟余单" }));
  await waitFor(() => expect(cancelSpy).toHaveBeenCalledWith(expect.any(String), simOrder.order_id));
});

it("原单页支持全部/实盘/模拟筛选并同步请求列表与统计摘要", async () => {
  const ordersSpy = vi.spyOn(api, "orders").mockResolvedValue(EMPTY_PAGE);
  const summarySpy = vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 0,
    tracking: 0,
    needs_evidence: 0,
    reconciled: 0,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue(EMPTY_PAGE);

  render(<ExecutionPage />);
  await waitFor(() => expect(ordersSpy).toHaveBeenCalledTimes(1));

  const filterGroup = screen.getByRole("group", { name: "交易类型筛选" });
  fireEvent.click(within(filterGroup).getByRole("button", { name: "模拟" }));

  await waitFor(() =>
    expect(ordersSpy).toHaveBeenLastCalledWith(
      expect.objectContaining({ environment: "simulated" }),
      expect.any(AbortSignal),
    ),
  );
  expect(summarySpy).toHaveBeenLastCalledWith(
    expect.objectContaining({ environment: "simulated" }),
    expect.any(AbortSignal),
  );
});


it("切换筛选后 URL 保留 filter，Esc 取消选中", async () => {
  const order: Order = {
    order_id: "ord-url-01",
    plan_id: SAMPLE_PLAN.plan_id,
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "open",
    cancel_state: "none",
    reconciliation: "needs_evidence",
    external_order_id: "00888",
    filled_shares: 0,
    filled_amount: "0",
    calculated_fee: "0",
    environment: "live",
  };
  vi.spyOn(api, "orders").mockResolvedValue({ ...EMPTY_PAGE, items: [order], total: 1 });
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 1, needs_evidence: 1, tracking: 0, reconciled: 0, possibly_sent: 0, refreshed_at: NOW,
  });
  vi.spyOn(api, "plan").mockResolvedValue(SAMPLE_PLAN);
  vi.spyOn(api, "units").mockResolvedValue(EMPTY_PAGE);
  window.location.hash = "#/execution";
  render(<ExecutionPage />);
  fireEvent.click(await screen.findByRole("button", { name: /O-/ }));
  await waitFor(() => expect(window.location.hash).toBe("#/execution/orders/ord-url-01"));
  fireEvent.keyDown(document.body, { key: "Escape" });
  await waitFor(() => expect(window.location.hash).toBe("#/execution"));
});

it("全部成交时原单进度条仍跟随买卖方向色而不使用绿色", async () => {
  const buyPlan: Plan = { ...SAMPLE_PLAN, plan_id: "plan-full-buy", side: "buy", shares: 300 };
  const sellPlan: Plan = { ...SAMPLE_PLAN, plan_id: "plan-full-sell", side: "sell", action: "sell", shares: 300 };
  const buyOrder: Order = {
    order_id: "ord-full-buy",
    plan_id: buyPlan.plan_id,
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "filled",
    cancel_state: "none",
    reconciliation: "reconciled",
    external_order_id: "00901",
    filled_shares: 300,
    filled_amount: "30000.00",
    calculated_fee: "12.50",
    environment: "live",
  };
  const sellOrder: Order = {
    ...buyOrder,
    order_id: "ord-full-sell",
    plan_id: sellPlan.plan_id,
    external_order_id: "00902",
  };
  vi.spyOn(api, "orders").mockResolvedValue({ ...EMPTY_PAGE, items: [buyOrder, sellOrder], total: 2 });
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 2, needs_evidence: 0, tracking: 0, reconciled: 2, possibly_sent: 0, refreshed_at: NOW,
  });
  vi.spyOn(api, "plan").mockImplementation(async (planId) => (planId === sellPlan.plan_id ? sellPlan : buyPlan));
  vi.spyOn(api, "units").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "fills").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "evidence").mockResolvedValue(EMPTY_PAGE);

  render(<ExecutionPage />);

  const getIndicatorClass = () => {
    const bar = screen.getByRole("progressbar", { name: "成交进度" });
    return bar.firstElementChild?.firstElementChild?.className ?? "";
  };

  await waitFor(() => {
    const cls = getIndicatorClass();
    expect(cls).toContain("bg-buy");
    expect(cls).not.toContain("bg-ok");
  });

  fireEvent.click(screen.getByRole("button", { name: /00902/ }));
  await waitFor(() => {
    const cls = getIndicatorClass();
    expect(cls).toContain("bg-sell");
    expect(cls).not.toContain("bg-ok");
  });
});

it("按交易单元或模拟周期范围筛选时顶部范围胶囊使用静默中性样式", async () => {
  window.location.hash = "#/execution?unit_id=unit-alpha-01&cycle_id=cycle-sim-01";
  vi.spyOn(api, "orders").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 0,
    tracking: 0,
    needs_evidence: 0,
    reconciled: 0,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue({ items: [SAMPLE_UNIT], total: 1, refreshed_at: NOW });

  renderApp();

  const unitScopeBadge = await screen.findByText("单元：动量主仓");
  const cycleScopeBadge = screen.getByText(/周期：C-CYCL/i);
  expect(unitScopeBadge.className).toContain("bg-inset");
  expect(unitScopeBadge.querySelector(".bg-info")).toBeNull();
  expect(cycleScopeBadge.className).toContain("bg-inset");
  expect(cycleScopeBadge.className).not.toContain("bg-warn-surface");
});

it("原单详情、撮合依据与补证抽屉对场内 ETF 限价、成交均价与档位价固定展示三位小数，金额与费用保持两位", async () => {
  const reveal = mockIntersectionObserver();
  const etfSimPlan: Plan = {
    ...SAMPLE_PLAN,
    plan_id: "plan-etf-sim",
    position: { unit_id: SAMPLE_UNIT.unit_id, security: { market: "SH", code: "510300", name: "沪深300ETF" } },
    limit_price: "1.23",
    shares: 1000,
    estimated_fee: "5",
    cycle_id: "cycle-sim-etf",
    environment: "simulated",
  };
  const etfSimOrder: Order = {
    order_id: "ord-etf-sim",
    plan_id: etfSimPlan.plan_id,
    external_order_id: null,
    send_state: "not_sent",
    acceptance: "accepted",
    termination: "filled",
    cancel_state: "none",
    filled_shares: 1000,
    filled_amount: "1230.00",
    calculated_fee: "5.00",
    reconciliation: "reconciled",
    environment: "simulated",
    effective_at: "2026-11-20T01:18:00+00:00",
    remaining_shares: 0,
    waiting_reason: null,
    actions: {
      can_cancel: false,
      cancel_blocked_reason: null,
      can_query: false,
      can_add_evidence: false,
      is_unknown: false,
    },
  };
  const etfLivePlan: Plan = {
    ...SAMPLE_PLAN,
    plan_id: "plan-etf-live",
    position: { unit_id: SAMPLE_UNIT.unit_id, security: { market: "SZ", code: "159915", name: "创业板ETF" } },
    limit_price: "2.34",
    shares: 500,
    estimated_fee: "5.00",
    environment: "live",
  };
  const etfLiveOrder: Order = {
    order_id: "ord-etf-live",
    plan_id: etfLivePlan.plan_id,
    external_order_id: "8899",
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "open",
    cancel_state: "none",
    filled_shares: 0,
    filled_amount: "0.00",
    calculated_fee: "0.00",
    reconciliation: "needs_evidence",
    environment: "live",
    effective_at: null,
    remaining_shares: 500,
    waiting_reason: null,
    actions: {
      can_cancel: false,
      cancel_blocked_reason: null,
      can_query: false,
      can_add_evidence: true,
      is_unknown: false,
    },
  };
  const etfMatches: SimulatedMatch[] = [
    {
      match_id: "m-etf-auc",
      order_id: etfSimOrder.order_id,
      mode: "open_auction",
      outcome: "waiting",
      update_id: "upd-auc",
      effective_at: "2026-11-20T01:18:00+00:00",
      observed_at: "2026-11-20T01:25:05+00:00",
      quote_received_at: "2026-11-20T01:25:05+00:00",
      quote_source_time: "2026-11-20T01:25:05+00:00",
      quote_sequence: 1,
      levels: [],
      auction_price: "1.22",
      auction_shares: 50000,
      filled_shares: 0,
      filled_amount: "0",
      fee_delta: "0",
      cumulative_filled_shares: 0,
      remaining_shares: 1000,
      waiting_reason: null,
    },
    {
      match_id: "m-etf-cont",
      order_id: etfSimOrder.order_id,
      mode: "continuous",
      outcome: "filled",
      update_id: "upd-cont",
      effective_at: "2026-11-20T01:18:00+00:00",
      observed_at: "2026-11-20T01:31:01+00:00",
      quote_received_at: "2026-11-20T01:31:01+00:00",
      quote_source_time: "2026-11-20T01:31:01+00:00",
      quote_sequence: 2,
      levels: [
        {
          rank: 1,
          price: "1.23",
          visible_shares: 2000,
          available_shares: 2000,
          filled_shares: 1000,
          amount: "1230.00",
          fill_id: "sim-fill-etf-1",
        },
      ],
      auction_price: null,
      auction_shares: null,
      filled_shares: 1000,
      filled_amount: "1230.00",
      fee_delta: "5.00",
      cumulative_filled_shares: 1000,
      remaining_shares: 0,
      waiting_reason: null,
    },
  ];

  vi.spyOn(api, "orders").mockResolvedValue({ items: [etfSimOrder, etfLiveOrder], total: 2, refreshed_at: NOW });
  vi.spyOn(api, "order").mockImplementation(async (id) => (id === etfLiveOrder.order_id ? etfLiveOrder : etfSimOrder));
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 2,
    tracking: 0,
    needs_evidence: 1,
    reconciled: 1,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plan").mockImplementation(async (id) => (id === etfLivePlan.plan_id ? etfLivePlan : etfSimPlan));
  vi.spyOn(api, "units").mockResolvedValue({ items: [SAMPLE_UNIT], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "fills").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "evidence").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "orderMatches").mockResolvedValue({ items: etfMatches, total: 2, refreshed_at: NOW });
  vi.spyOn(api, "batch").mockResolvedValue({ batch_id: "b1", workflow_id: "wf-1", run_id: "r1", intents: [], plan_seconds: 60 });
  vi.spyOn(api, "workflows").mockResolvedValue(EMPTY_PAGE);

  render(<ExecutionPage />);

  expect(await screen.findByText("成交均价 1.230 元")).toBeInTheDocument();
  expect(screen.getByText(/委托 1,000 股 · 限价/)).toHaveTextContent("1.230 元");
  expect(screen.getAllByText("1,230.00").length).toBeGreaterThanOrEqual(1);
  expect(screen.getByText("计划预估 5.00 元")).toBeInTheDocument();

  reveal(screen.getByRole("heading", { name: "模拟撮合记录" }));
  expect(await screen.findByText("1.220 元")).toBeInTheDocument();
  const matchRow = await screen.findByRole("row", { name: /卖1/ });
  expect(matchRow).toHaveTextContent("1.230");
  expect(matchRow).toHaveTextContent("1,230.00");

  fireEvent.click(screen.getByRole("button", { name: /8899/ }));
  expect(await screen.findByText("委托限价 2.340 元")).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole("button", { name: /补录证据/ })[0]);
  const sheet = within(await screen.findByRole("dialog"));
  expect(await sheet.findByText(/计划 500 股 · 限价 2\.340/)).toBeInTheDocument();
});

it("左侧原单列表与详情子表支持独立分页、页码直跳与每页条数切换", async () => {
  const user = userEvent.setup();
  const order: Order = {
    order_id: "ord-page-01",
    plan_id: SAMPLE_PLAN.plan_id,
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "filled",
    cancel_state: "none",
    reconciliation: "reconciled",
    external_order_id: "00999",
    filled_shares: 300,
    filled_amount: "30000.00",
    calculated_fee: "12.50",
    environment: "live",
  };
  const sampleFill: BookedFill = {
    fill_id: "fill-p1",
    order_id: order.order_id,
    external_order_id: "00999",
    trading_date: "2026-11-20",
    shares: 100,
    amount: "10000.00",
    broker_fill_id: "BF-01",
  };
  const sampleEvidence: Evidence = {
    evidence_id: "ev-p1",
    order_id: order.order_id,
    external_order_id: "00999",
    observed_at: NOW,
    trading_date: "2026-11-20",
    source_reference: "交割单第 1 页",
    fact: "filled",
    cumulative_shares: 300,
    cancelled_shares: 0,
    cumulative_amount: "30000.00",
    resource_rejected: false,
    fills: [],
  };

  const ordersSpy = vi.spyOn(api, "orders").mockResolvedValue({ items: [order], total: 150, refreshed_at: NOW });
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 150,
    needs_evidence: 0,
    tracking: 0,
    reconciled: 150,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plan").mockResolvedValue(SAMPLE_PLAN);
  vi.spyOn(api, "units").mockResolvedValue({ items: [SAMPLE_UNIT], total: 1, refreshed_at: NOW });
  const fillsSpy = vi.spyOn(api, "fills").mockResolvedValue({ items: [sampleFill], total: 45, refreshed_at: NOW });
  const evidenceSpy = vi
    .spyOn(api, "evidence")
    .mockResolvedValue({ items: [sampleEvidence], total: 30, refreshed_at: NOW });

  render(<ExecutionPage />);

  expect(await screen.findByText("SH600519")).toBeInTheDocument();
  expect(await screen.findByText("BF-01")).toBeInTheDocument();
  expect(await screen.findByText("交割单第 1 页")).toBeInTheDocument();

  expect(ordersSpy).toHaveBeenCalledWith(
    expect.objectContaining({ offset: 0, limit: 50, order: "desc" }),
    expect.any(AbortSignal),
  );
  expect(fillsSpy).toHaveBeenCalledWith(order.order_id, { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal));
  expect(evidenceSpy).toHaveBeenCalledWith(order.order_id, { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal));

  const listSection = screen.getByRole("tab", { name: /全部/ }).closest("section")!;
  const listJump = within(listSection).getByRole("textbox", { name: "跳转页码" });
  fireEvent.change(listJump, { target: { value: "3" } });
  fireEvent.keyDown(listJump, { key: "Enter" });
  await waitFor(() =>
    expect(ordersSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 100, limit: 50, order: "desc" }),
      expect.any(AbortSignal),
    ),
  );

  fireEvent.click(within(listSection).getByRole("button", { name: "当前最新在前，点击切换为最早在前" }));
  await waitFor(() =>
    expect(ordersSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 50, order: "asc" }),
      expect.any(AbortSignal),
    ),
  );

  await user.click(within(listSection).getByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "20 条/页" }));
  await waitFor(() =>
    expect(ordersSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 20, order: "asc" }),
      expect.any(AbortSignal),
    ),
  );

  const fillsCard = screen.getByRole("heading", { name: /成交明细/ }).closest("section")!;
  const fillsJump = within(fillsCard).getByRole("textbox", { name: "跳转页码" });
  fireEvent.change(fillsJump, { target: { value: "2" } });
  fireEvent.keyDown(fillsJump, { key: "Enter" });
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(order.order_id, { offset: 20, limit: 20, order: "asc" }, expect.any(AbortSignal)),
  );
  expect(evidenceSpy).toHaveBeenLastCalledWith(order.order_id, { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal));

  fireEvent.click(within(fillsCard).getByRole("button", { name: "当前最早在前，点击切换为最新在前" }));
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(order.order_id, { offset: 0, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );
  expect(evidenceSpy).toHaveBeenLastCalledWith(order.order_id, { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal));

  await user.click(within(fillsCard).getByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "50 条/页" }));
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(order.order_id, { offset: 0, limit: 50, order: "desc" }, expect.any(AbortSignal)),
  );
  expect(evidenceSpy).toHaveBeenLastCalledWith(order.order_id, { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal));

  const evidenceCard = screen.getByRole("heading", { name: /券商证据/ }).closest("section")!;
  fireEvent.click(within(evidenceCard).getByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(evidenceSpy).toHaveBeenCalledWith(order.order_id, { offset: 20, limit: 20, order: "asc" }, expect.any(AbortSignal)),
  );
  fireEvent.click(within(evidenceCard).getByRole("button", { name: "当前最早在前，点击切换为最新在前" }));
  await waitFor(() =>
    expect(evidenceSpy).toHaveBeenCalledWith(order.order_id, { offset: 0, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );
  expect(fillsSpy).toHaveBeenLastCalledWith(order.order_id, { offset: 0, limit: 50, order: "desc" }, expect.any(AbortSignal));
});

it("窄窗 <900px 下点击原单通过右侧抽屉展示执行与核对详情", async () => {
  const matchMediaSpy = vi.fn((query: string) => ({
    matches: query === "(max-width: 899px)",
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
  vi.stubGlobal("matchMedia", matchMediaSpy);

  const order: Order = {
    order_id: "ord-compact-01",
    plan_id: SAMPLE_PLAN.plan_id,
    send_state: "terminal_received",
    acceptance: "accepted",
    termination: "open",
    cancel_state: "none",
    reconciliation: "tracking",
    external_order_id: "00612",
    filled_shares: 100,
    filled_amount: "10000.00",
    calculated_fee: "5.00",
    environment: "live",
    remaining_shares: 200,
  };
  vi.spyOn(api, "orders").mockResolvedValue({ items: [order], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 1,
    needs_evidence: 0,
    tracking: 1,
    reconciled: 0,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "order").mockResolvedValue(order);
  vi.spyOn(api, "plan").mockResolvedValue(SAMPLE_PLAN);
  vi.spyOn(api, "units").mockResolvedValue({ items: [SAMPLE_UNIT], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "fills").mockResolvedValue(EMPTY_PAGE);
  vi.spyOn(api, "evidence").mockResolvedValue(EMPTY_PAGE);

  window.location.hash = "#/execution";
  render(<ExecutionPage />);

  const orderBtn = await screen.findByRole("button", { name: /#00612/ });
  expect(matchMediaSpy).toHaveBeenCalledWith("(max-width: 899px)");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.queryByText("SH600519")).not.toBeInTheDocument();

  fireEvent.click(orderBtn);
  const drawer = within(await screen.findByRole("dialog"));
  expect(drawer.getByRole("heading", { name: "委托详情" })).toBeInTheDocument();
  expect(await drawer.findByText("SH600519")).toBeInTheDocument();
  expect(drawer.getByText(/券商编号 00612/)).toBeInTheDocument();
});

it("左侧委托列表直接展示标的、买卖方向、交易单元、均价金额，支持按股票与单元搜索，并正确缩短带前缀轮次号", async () => {
  const simUnit: Unit = {
    unit_id: "unit-sim-alpha",
    config: { name: "双因子模拟", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
    archived: false,
    cash: "100000.00",
    reserved_cash: "0.00",
    environment: "simulated",
    cycle_id: "cycle-2ba1",
    submission_paused: false,
    occupied_holding_quota: 1,
    blockers: [],
  };
  const simPlan: Plan = {
    ...SAMPLE_PLAN,
    plan_id: "plan-82d4",
    batch_id: "batch-5edf",
    main_node_id: "n-c996e8f4fb",
    position: { unit_id: simUnit.unit_id, security: { market: "SH", code: "601208", name: "东材科技" } },
    side: "buy",
    limit_price: "19.75",
    shares: 1000,
    estimated_fee: "5.20",
    cycle_id: "cycle-2ba1",
    environment: "simulated",
  };
  const simOrder: Order = {
    order_id: "afcb-0001",
    plan_id: simPlan.plan_id,
    external_order_id: null,
    send_state: "not_sent",
    acceptance: "accepted",
    termination: "filled",
    cancel_state: "none",
    filled_shares: 1000,
    filled_amount: "19370.00",
    calculated_fee: "5.19",
    reconciliation: "reconciled",
    environment: "simulated",
    effective_at: "2025-08-29T01:27:05+00:00",
    remaining_shares: 0,
    waiting_reason: null,
    security: simPlan.position.security,
    side: "buy",
    unit_id: simUnit.unit_id,
    planned_shares: 1000,
    limit_price: "19.75",
    trading_date: "2025-08-29",
    actions: {
      can_cancel: false,
      cancel_blocked_reason: "模拟原单已终结，不支持撤单",
      can_query: false,
      can_add_evidence: false,
      is_unknown: false,
    },
  };
  const simFill: BookedFill = {
    fill_id: "499f-fill-1",
    broker_fill_id: "",
    order_id: simOrder.order_id,
    external_order_id: "",
    trading_date: "2025-08-29",
    shares: 1000,
    amount: "19370.00",
  };

  vi.spyOn(api, "orders").mockResolvedValue({ items: [simOrder], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 1,
    tracking: 0,
    needs_evidence: 0,
    reconciled: 1,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plan").mockResolvedValue(simPlan);
  vi.spyOn(api, "batch").mockResolvedValue({
    batch_id: simPlan.batch_id,
    workflow_id: "wf-alpha",
    run_id: "sim-9a2f1c3d",
    intents: [],
    plan_seconds: 60,
  });
  vi.spyOn(api, "workflows").mockResolvedValue({
    items: [
      {
        workflow_id: "wf-alpha",
        name: "阿尔法双因子",
        revision_id: "rev-1",
        paused: false,
        archived: false,
        live_authorized: false,
        simulated_authorized: true,
        entry_count: 1,
        live_authorized_entries: 0,
        simulated_authorized_entries: 1,
        running_entries: 1,
        run_state: "running",
        has_draft: false,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue({ items: [simUnit], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "fills").mockResolvedValue({ items: [simFill], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "orderMatches").mockResolvedValue(EMPTY_PAGE);

  render(<ExecutionPage />);

  const listSection = (await screen.findByRole("tab", { name: /全部/ })).closest("section")!;
  expect(await within(listSection).findByText("东材科技")).toBeInTheDocument();
  expect(within(listSection).getByText("SH601208")).toBeInTheDocument();
  expect(within(listSection).getByText("双因子模拟")).toBeInTheDocument();
  expect(within(listSection).getByText("已成交")).toBeInTheDocument();
  expect(within(listSection).getByText(/均 19\.37/)).toBeInTheDocument();

  expect(await screen.findByRole("link", { name: "轮次 #9A2F" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /撤销余单/ })).not.toBeInTheDocument();
  expect(screen.queryByText(/撤单不可用/)).not.toBeInTheDocument();
  expect(screen.getByText("交易费用")).toBeInTheDocument();

  const fillsCard = screen.getByRole("heading", { name: /成交明细/ }).closest("section")!;
  expect(await within(fillsCard).findByText("19.37")).toBeInTheDocument();

  const searchInput = screen.getByLabelText("搜索委托");
  fireEvent.change(searchInput, { target: { value: "东材科技" } });
  expect(within(listSection).getByText("东材科技")).toBeInTheDocument();
  fireEvent.change(searchInput, { target: { value: "双因子模拟" } });
  expect(within(listSection).getByText("东材科技")).toBeInTheDocument();
});
