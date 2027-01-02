import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { renderApp, renderPage as render, startAt } from "@/test/router";
import { api, type FillRecord, type Unit, type Workflow } from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { TooltipProvider } from "@/shared/ui/tooltip";

import { FillsPage } from "./fills-page";

const NOW = "2026-11-20T02:05:00+00:00";

const LIVE_UNIT: Unit = {
  unit_id: "u-live",
  config: { name: "实盘主仓", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
  archived: false,
  cash: "50000.00",
  reserved_cash: "0.00",
  occupied_holding_quota: 1,
  blockers: [],
  environment: "live",
  submission_paused: false,
};

const SIM_UNIT: Unit = {
  unit_id: "u-sim",
  config: { name: "模拟策略A", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
  archived: false,
  cash: "100000.00",
  reserved_cash: "0.00",
  occupied_holding_quota: 1,
  blockers: [],
  environment: "simulated",
  cycle_id: "cycle-old-01",
  submission_paused: false,
};

const WF: Workflow = {
  workflow_id: "wf-mix",
  name: "混合买入策略",
  revision_id: "rev-1",
  paused: false,
  archived: false,
  live_authorized: true,
  simulated_authorized: true,
  entry_count: 1,
  live_authorized_entries: 1,
  simulated_authorized_entries: 1,
  running_entries: 1,
  run_state: "running",
  has_draft: false,
};

const LIVE_FILL: FillRecord = {
  fill_id: "fill-live-01",
  broker_fill_id: "000881",
  order_id: "ord-live-01",
  plan_id: "plan-live-01",
  batch_id: "batch-01",
  workflow_id: WF.workflow_id,
  run_id: "run-01",
  main_node_id: "buy",
  cycle_id: null,
  environment: "live",
  position: { unit_id: LIVE_UNIT.unit_id, security: { market: "SZ", code: "000001", name: "平安银行" } },
  side: "buy",
  trading_date: "2026-11-20",
  filled_at: "2026-11-20T02:01:00+00:00",
  shares: 1000,
  price: "10.03",
  amount: "10030.00",
  fee: "5.10",
};

const SIM_FILL: FillRecord = {
  fill_id: "fill-sim-01",
  broker_fill_id: "",
  order_id: "ord-sim-01",
  plan_id: "plan-sim-01",
  batch_id: "batch-01",
  workflow_id: WF.workflow_id,
  run_id: "run-01",
  main_node_id: "buy",
  cycle_id: "cycle-old-01",
  environment: "simulated",
  position: { unit_id: SIM_UNIT.unit_id, security: { market: "SZ", code: "000001" } },
  side: "buy",
  trading_date: "2026-11-20",
  filled_at: "2026-11-20T02:02:00+00:00",
  shares: 800,
  price: "10.00",
  amount: "8000.00",
  fee: "5.08",
};

startAt("/fills");
afterEach(() => {
  cleanup();
  toast.clear();
  vi.restoreAllMocks();
});

it("同股不同单元可清晰区分实盘与模拟成交，筛选与分页按后端完整范围返回", async () => {
  const fillsSpy = vi.spyOn(api, "fillsList").mockImplementation(async (q) => {
    const all = [SIM_FILL, LIVE_FILL];
    const filtered = all.filter((f) => {
      if (q.environment && f.environment !== q.environment) return false;
      if (q.unit_id && f.position.unit_id !== q.unit_id) return false;
      if (q.cycle_id && f.cycle_id !== q.cycle_id) return false;
      return true;
    });
    const total = q.environment ? filtered.length : 60;
    return { items: filtered, total, refreshed_at: NOW };
  });
  vi.spyOn(api, "units").mockResolvedValue({ items: [LIVE_UNIT, SIM_UNIT], total: 2, refreshed_at: NOW });
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [WF], total: 1, refreshed_at: NOW });

  render(
    <TooltipProvider>
      <FillsPage />
    </TooltipProvider>,
  );

  expect(await screen.findByText("实盘主仓")).toBeInTheDocument();
  expect(screen.getByText("模拟策略A")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: /成交记录/ })).toHaveTextContent("60");

  expect(screen.getAllByText("SZ000001")).toHaveLength(2);
  const orderLinks = screen.getAllByRole("link", { name: /O-/ });
  expect(orderLinks.map((el) => el.getAttribute("href"))).toEqual([
    "/#/execution/orders/ord-sim-01?from=%2Ffills",
    "/#/execution/orders/ord-live-01?from=%2Ffills",
  ]);

  const search = screen.getByLabelText("搜索成交记录");
  fireEvent.change(search, { target: { value: "平安银行 sz000001" } });
  expect(screen.getByRole("cell", { name: "平安银行 SZ000001 买入" })).toBeInTheDocument();
  expect(screen.queryByText("模拟策略A")).not.toBeInTheDocument();
  fireEvent.change(search, { target: { value: "SZ000001" } });
  expect(screen.getByRole("cell", { name: "SZ000001 买入" })).toBeInTheDocument();
  expect(screen.getAllByText("SZ000001")).toHaveLength(2);

  const filterGroup = screen.getByRole("group", { name: "交易类型筛选" });
  fireEvent.click(within(filterGroup).getByRole("button", { name: "模拟" }));

  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ environment: "simulated", offset: 0 }),
      expect.any(AbortSignal),
    ),
  );
  await waitFor(() => expect(screen.queryByText("实盘主仓")).not.toBeInTheDocument());
  expect(screen.getByText("模拟策略A")).toBeInTheDocument();
});

it("历史模拟周期深链按 cycle_id 过滤，并支持跨页保留所选环境筛选条件", async () => {
  window.location.hash = "#/fills?unit_id=u-sim&cycle_id=cycle-old-01";
  const fillsSpy = vi.spyOn(api, "fillsList").mockResolvedValue({ items: [SIM_FILL], total: 1, refreshed_at: NOW });
  const ordersSpy = vi.spyOn(api, "orders").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  const summarySpy = vi.spyOn(api, "orderSummary").mockResolvedValue({
    total: 0,
    tracking: 0,
    needs_evidence: 0,
    reconciled: 0,
    possibly_sent: 0,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue({ items: [LIVE_UNIT, SIM_UNIT], total: 2, refreshed_at: NOW });
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [WF], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "status").mockResolvedValue([
    { service: "terminal", state: "limited", reason: "未安装终端插件", checked_at: NOW },
  ]);

  renderApp();

  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ unit_id: "u-sim", cycle_id: "cycle-old-01" }),
      expect.any(AbortSignal),
    ),
  );
  expect(await screen.findByText(/周期：C-CYCL/i)).toBeInTheDocument();

  const filterGroup = screen.getByRole("group", { name: "交易类型筛选" });
  fireEvent.click(within(filterGroup).getByRole("button", { name: "模拟" }));

  fireEvent.click(screen.getByRole("link", { name: "原单与核对" }));
  await waitFor(() =>
    expect(ordersSpy).toHaveBeenCalledWith(
      expect.objectContaining({ environment: "simulated" }),
      expect.any(AbortSignal),
    ),
  );
  expect(summarySpy).toHaveBeenCalledWith(
    expect.objectContaining({ environment: "simulated" }),
    expect.any(AbortSignal),
  );
});

it("成交明细页对场内 ETF 成交价固定展示三位小数，普通股价格与金额费用保持两位小数", async () => {
  window.location.hash = "#/fills";
  vi.spyOn(api, "fillsList").mockResolvedValue({
    items: [
      {
        ...LIVE_FILL,
        fill_id: "fill-etf-01",
        position: { unit_id: LIVE_UNIT.unit_id, security: { market: "SH", code: "510300", name: "沪深300ETF" } },
        price: "1.23",
        shares: 1000,
        amount: "1230.00",
        fee: "5",
      },
      {
        ...LIVE_FILL,
        fill_id: "fill-stock-01",
        position: { unit_id: LIVE_UNIT.unit_id, security: { market: "SZ", code: "000001", name: "平安银行" } },
        price: "12.300",
        shares: 100,
        amount: "1230.00",
        fee: "5.00",
      },
    ],
    total: 2,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue({ items: [LIVE_UNIT], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [WF], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "status").mockResolvedValue([
    { service: "terminal", state: "available", reason: null, checked_at: NOW },
  ]);

  renderApp();

  const etfRow = await screen.findByRole("row", { name: /沪深300ETF/ });
  expect(etfRow).toHaveTextContent("1.230");
  expect(etfRow).toHaveTextContent("1,230.00");
  expect(etfRow).toHaveTextContent("5.00");

  const stockRow = screen.getByRole("row", { name: /平安银行/ });
  expect(stockRow).toHaveTextContent("12.30");
  expect(stockRow).not.toHaveTextContent("12.300");
});

it("成交明细页支持页码直跳与每页条数切换并透传 offset 与 limit", async () => {
  const user = userEvent.setup();
  window.location.hash = "#/fills";
  const fillsSpy = vi.spyOn(api, "fillsList").mockImplementation(async (q) => ({
    items: (q.offset ?? 0) > 0 ? [SIM_FILL] : [LIVE_FILL],
    total: 120,
    refreshed_at: NOW,
  }));
  vi.spyOn(api, "units").mockResolvedValue({ items: [LIVE_UNIT, SIM_UNIT], total: 2, refreshed_at: NOW });
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [WF], total: 1, refreshed_at: NOW });

  render(
    <TooltipProvider>
      <FillsPage />
    </TooltipProvider>,
  );

  expect(await screen.findByText("实盘主仓")).toBeInTheDocument();
  expect(fillsSpy).toHaveBeenCalledWith(
    expect.objectContaining({ offset: 0, limit: 50 }),
    expect.any(AbortSignal),
  );

  const jumpInput = screen.getByRole("textbox", { name: "跳转页码" });
  fireEvent.change(jumpInput, { target: { value: "2" } });
  fireEvent.keyDown(jumpInput, { key: "Enter" });
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 50, limit: 50 }),
      expect.any(AbortSignal),
    ),
  );
  expect(await screen.findByText("模拟策略A")).toBeInTheDocument();

  await user.click(screen.getByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "20 条/页" }));
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 20, sort: "time", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
});

it("成交明细页支持列头升/降序切换并重置回第 1 页", async () => {
  window.location.hash = "#/fills";
  const fillsSpy = vi.spyOn(api, "fillsList").mockResolvedValue({
    items: [LIVE_FILL],
    total: 120,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue({ items: [LIVE_UNIT], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [WF], total: 1, refreshed_at: NOW });

  render(
    <TooltipProvider>
      <FillsPage />
    </TooltipProvider>,
  );

  expect(await screen.findByText("实盘主仓")).toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "成交时间 / 交易日" })).toHaveAttribute(
    "aria-sort",
    "descending",
  );
  expect(fillsSpy).toHaveBeenCalledWith(
    expect.objectContaining({ offset: 0, limit: 50, sort: "time", order: "desc" }),
    expect.any(AbortSignal),
  );

  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 50, limit: 50, sort: "time", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );

  fireEvent.click(screen.getByRole("button", { name: "成交价（元）" }));
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 50, sort: "price", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );
  expect(screen.getByRole("columnheader", { name: "成交价（元）" })).toHaveAttribute("aria-sort", "descending");

  fireEvent.click(screen.getByRole("button", { name: "成交价（元）" }));
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 50, sort: "price", order: "asc" }),
      expect.any(AbortSignal),
    ),
  );
  expect(screen.getByRole("columnheader", { name: "成交价（元）" })).toHaveAttribute("aria-sort", "ascending");

  fireEvent.click(screen.getByRole("button", { name: "股数" }));
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 50, sort: "shares", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );

  fireEvent.click(screen.getByRole("button", { name: "成交金额（元）" }));
  await waitFor(() =>
    expect(fillsSpy).toHaveBeenCalledWith(
      expect.objectContaining({ offset: 0, limit: 50, sort: "amount", order: "desc" }),
      expect.any(AbortSignal),
    ),
  );

  const timeHeader = screen.getByRole("columnheader", { name: "成交时间 / 交易日" });
  expect(timeHeader).toHaveClass("sticky", "left-0", "z-20", "bg-table-head");
  const firstRowCell = screen.getByRole("row", { name: /实盘主仓/ }).querySelector("td")!;
  expect(firstRowCell).toHaveClass("sticky", "left-0", "z-10", "bg-card");
});
