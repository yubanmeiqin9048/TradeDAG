import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderPage as render, renderWithRouter, startAt } from "@/test/router";
import { afterEach, expect, it, vi } from "vitest";

import { api, type AccountSnapshot, type AllocationView, type FeeRule, type Unassigned, type Unit, type UnitConfig } from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { mockIntersectionObserver } from "@/test/intersection";

import { UnitsPage } from "./units-page";
import { ExternalTrades } from "./account-panels";
import { SimulationPanel } from "./simulation-panel";
import { UnitDetail } from "./unit-detail";

const NOW = "2026-12-04T02:30:00+00:00";

const FEE: FeeRule = {
  commission_rate: "0.00025",
  minimum_commission: "5",
  transfer_fee_rate: "0.00001",
  stamp_tax_rate: "0.0005",
  etf_commission_rate: "0.00025",
  etf_minimum_commission: "5",
};

const SNAPSHOT: AccountSnapshot = {
  account_snapshot_id: "snap-889900",
  received_at: NOW,
  available_cash: "100000.00",
  frozen_cash: "2000.00",
  holdings: [{ security: { market: "SH", code: "600519" }, shares: 200, sellable_shares: 200, frozen_sell_shares: 0 }],
  resource_revision: 12,
  order_freezes: [],
};

const UNASSIGNED_DATA: Unassigned = {
  account_snapshot_id: "snap-889900",
  snapshot_received_at: NOW,
  cash: "30000.00",
  holdings: [{ security: { market: "SH", code: "600519", name: "贵州茅台" }, shares: 100, sellable_shares: 100, frozen_sell_shares: 0 }],
  differences: [],
};

const UNIT_A: Unit = {
  unit_id: "unit-alpha-01",
  config: { name: "动量主仓", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
  archived: false,
  cash: "50000.00",
  reserved_cash: "1000.00",
  environment: "live",
  submission_paused: false,
  occupied_holding_quota: 2,
  blockers: [],
};

const VIRTUAL: Unit = {
  ...UNIT_A, unit_id: "sim", environment: "simulated", cycle_id: "first", fee_rule: FEE,
  config: { ...UNIT_A.config, name: "模拟策略" }, occupied_holding_quota: 0, reserved_cash: "0", cash: "1000000",
};

it("无终端可复制实盘配置到虚拟单元，按类型筛选并隔离账户操作", async () => {
  const units = [UNIT_A];
  const writes: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const path = new URL(input, "http://localhost").pathname;
    if (path.endsWith("/units")) return Response.json({ items: units, total: units.length, refreshed_at: NOW });
    if (path.endsWith("/unit-alpha-01/copy")) {
      writes.push(JSON.parse(init?.body as string));
      units.push(VIRTUAL);
      return Response.json(VIRTUAL);
    }
    if (path.includes("/account")) return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
    return Response.json({ items: [], total: 0, refreshed_at: NOW });
  }));
  render(<UnitsPage embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "复制单元" }));
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.click(dialog.getByRole("radio", { name: /虚拟/ }));
  expect(dialog.getByLabelText("初始资金（元）")).toHaveValue("1000000");
  fireEvent.change(dialog.getByLabelText("单元名称"), { target: { value: "模拟策略" } });
  fireEvent.click(dialog.getByRole("button", { name: "确认复制" }));
  expect(await screen.findByRole("heading", { name: "模拟策略" })).toBeInTheDocument();
  expect(writes).toEqual([{ name: "模拟策略", environment: "simulated", initial_cash: "1000000" }]);
  expect(screen.queryByRole("button", { name: /归属未分配资产|转回未分配/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "模拟" }));
  await waitFor(() => expect(screen.queryByText("动量主仓")).toBeNull());
});

it("虚拟单元独立设置费用、限制冻结资金并按周期查询流水和重置恢复", async () => {
  let unit = { ...VIRTUAL, cash: "500", reserved_cash: "200" };
  const writes: unknown[] = [];
  const adjustments: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const path = new URL(input, "http://localhost").pathname;
    if (path.endsWith("/units")) return Response.json({ items: [unit], total: 1, refreshed_at: NOW });
    if (path.endsWith("/cycles")) {
      const cycle = { cycle_id: "first", started_at: NOW, ended_at: null, initial_cash: "500", cash: unit.cash,
        net_adjustment: adjustments.length ? "-300" : "0", realized_pnl: "0", adjustments, trades: [] };
      return Response.json({ items: [cycle], total: 1, refreshed_at: NOW });
    }
    if (init?.body) {
      const body = JSON.parse(init.body as string);
      writes.push([path.split("/units/")[1], body]);
      if (path.endsWith("/fee-rule")) unit = { ...unit, fee_rule: body };
      if (path.endsWith("/adjustments")) {
        unit = { ...unit, cash: "200" };
        adjustments.push({ adjusted_at: NOW, amount: "-300", balance: "200" });
      }
      if (path.endsWith("/reset")) unit = { ...unit, cash: "700", reserved_cash: "0", cycle_id: "second", submission_paused: true };
      if (path.endsWith("/resume")) unit = { ...unit, submission_paused: false };
      return Response.json(unit);
    }
    if (path.includes("/account")) return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
    return Response.json({ items: [], total: 0, refreshed_at: NOW });
  }));
  render(<UnitsPage embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "周期与费率" }));
  const simDrawer = within(await screen.findByRole("dialog"));
  expect(await simDrawer.findByText(/佣金 0\.025%（最低 5\.00 元）/)).toBeInTheDocument();
  expect(screen.queryByLabelText("调整金额（元）")).toBeNull();
  expect(screen.queryByRole("link", { name: "查看本周期委托" })).toBeNull();

  fireEvent.click(simDrawer.getByRole("button", { name: "调整资金" }));
  fireEvent.click(await screen.findByRole("button", { name: "减少资金" }));
  const amount = screen.getByLabelText("调整金额（元）");
  fireEvent.change(amount, { target: { value: "300.01" } });
  expect(screen.getByRole("button", { name: "确认减少" })).toBeDisabled();
  expect(screen.getByText(/减少金额不能超过当前未预占现金（300\.00 元）/)).toBeInTheDocument();
  fireEvent.change(amount, { target: { value: "300" } });
  fireEvent.click(screen.getByRole("button", { name: "确认减少" }));

  await waitFor(() => expect(screen.queryByLabelText("调整金额（元）")).toBeNull());
  const currentCycleTrigger = await simDrawer.findByRole("button", { name: /当前.*已实现盈亏/ });
  fireEvent.click(currentCycleTrigger);
  expect(await simDrawer.findByText(/减少 300\.00 元/)).toBeInTheDocument();

  fireEvent.click(simDrawer.getByRole("button", { name: "修改费率" }));
  fireEvent.change(await screen.findByLabelText(/^最低佣金（元）/), { target: { value: "8" } });
  fireEvent.change(screen.getByLabelText(/^ETF 佣金费率/), { target: { value: "0.0001" } });
  fireEvent.change(screen.getByLabelText(/^ETF 最低佣金（元）/), { target: { value: "0.5" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 A 股交易费用" }));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(await simDrawer.findByText(/最低 8\.00 元/)).toBeInTheDocument();
  expect(await simDrawer.findByText(/ETF 佣金 0\.01%（最低 0\.50 元/)).toBeInTheDocument();

  fireEvent.click(simDrawer.getByRole("button", { name: "重置周期" }));
  fireEvent.change(await screen.findByLabelText("新周期初始资金（元）"), { target: { value: "700" } });
  fireEvent.click(screen.getByRole("button", { name: "确认重置" }));
  fireEvent.click(await screen.findByRole("button", { name: "恢复模拟提交" }));
  await waitFor(() => expect(writes).toEqual([
    ["sim/adjustments", { cycle_id: "first", amount: "-300" }],
    ["sim/fee-rule", { ...FEE, minimum_commission: "8", etf_commission_rate: "0.0001", etf_minimum_commission: "0.5" }],
    ["sim/reset", { cycle_id: "first", initial_cash: "700" }],
    ["sim/resume", { cycle_id: "second" }],
  ]));
});

it("单元列表跨页筛选，超过一页仍可选择虚拟单元", async () => {
  const first = Array.from({ length: 200 }, (_, index) => ({ ...UNIT_A, unit_id: String(index) }));
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const url = new URL(input, "http://localhost");
    if (url.pathname.endsWith("/units")) {
      const items = url.searchParams.get("offset") === "200" ? [VIRTUAL] : first;
      return Response.json({ items, total: 201, refreshed_at: NOW });
    }
    return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
  }));
  render(<UnitsPage embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "模拟" }));
  expect(await screen.findByRole("heading", { name: "模拟策略" })).toBeInTheDocument();
});

it("分开展示账户实测与本地推算，普通读取只发出 GET", async () => {
  let releaseResources!: () => void;
  const resourcesReady = new Promise<void>((resolve) => { releaseResources = resolve; });
  const fetch = vi.fn(async (input: string, options?: RequestInit) => {
    const path = new URL(input, "http://localhost").pathname;
    expect(options?.method ?? "GET").toBe("GET");
    if (path.endsWith("/account")) return Response.json(SNAPSHOT);
    if (path.endsWith("/account/unassigned")) return Response.json(UNASSIGNED_DATA);
    if (path.endsWith("/account/fee-rule")) return Response.json(FEE);
    if (path.endsWith("/account/reconciliation")) return Response.json(null);
    if (path.endsWith("/account/resources")) {
      await resourcesReady;
      return Response.json({
        baseline: {
          account_snapshot_id: SNAPSHOT.account_snapshot_id, snapshot_received_at: NOW,
          checked_at: "2026-12-04T02:30:02+00:00", activity_observed_at: NOW,
          covered_from: "2026-12-03", covered_through: "2026-12-04", resource_revision: 12,
        },
        available_cash: null,
        holdings: [{ security: { market: "SH", code: "600519" }, shares: 200, sellable_shares: 100 }],
        issues: [{ scope: "cash", security: null, reason: "现金证据不可用" }],
      });
    }
    return Response.json({ items: [], total: 0, refreshed_at: NOW });
  });
  vi.stubGlobal("fetch", fetch);

  render(<UnitsPage />);
  expect(await screen.findByText("实测可用现金")).toBeInTheDocument();
  expect(await screen.findByText("推算可用现金")).toBeInTheDocument();
  releaseResources();
  expect(await screen.findByText(/本地推算受限/)).toBeInTheDocument();
  expect(screen.getByText("推算可用现金").closest("div.min-w-0")).toHaveTextContent("—");
  expect(screen.queryByText(/2026-12-03 至 2026-12-04/)).not.toBeInTheDocument();
  expect(screen.getByText(/现金 · 现金证据不可用/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "查看推算基准详情" }));
  expect(await screen.findByText("2026-12-03 至 2026-12-04")).toBeInTheDocument();
  expect(screen.getByText("本地费用规则")).toBeInTheDocument();

  const projectedHoldingsBtn = screen.getByRole("button", { name: "查看账户推算持仓" });
  expect(projectedHoldingsBtn).toHaveTextContent("1只");
  fireEvent.click(projectedHoldingsBtn);
  expect(await screen.findByRole("cell", { name: "SH600519" })).toBeInTheDocument();
});

startAt("/units");
afterEach(() => {
  cleanup();
  toast.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("单元明细可见后独立读取，刷新不触发未查看明细，切换单元重新按需读取", async () => {
  const reveal = mockIntersectionObserver();
  const empty = { items: [], total: 0, refreshed_at: NOW };
  const positions = vi.spyOn(api, "positions").mockResolvedValue(empty);
  const lots = vi.spyOn(api, "lots").mockResolvedValue(empty);
  const reservations = vi.spyOn(api, "reservations").mockResolvedValue(empty);
  const detail = (unit: Unit) => (
    <UnitDetail key={unit.unit_id} unit={unit}
      unassigned={{ data: UNASSIGNED_DATA, isPending: false, error: null, refetch: vi.fn() }}
      onChanged={vi.fn()} onOpenAllocate={vi.fn()} />
  );
  const view = renderWithRouter(detail(UNIT_A));

  expect(screen.getByRole("heading", { name: UNIT_A.config.name })).toBeInTheDocument();
  expect(positions).not.toHaveBeenCalled();
  expect(lots).not.toHaveBeenCalled();
  expect(reservations).not.toHaveBeenCalled();
  expect(screen.queryByText("该单元暂无持仓")).not.toBeInTheDocument();
  expect(screen.queryByText("当前无在途资金或股份预占")).not.toBeInTheDocument();

  reveal(screen.getByRole("heading", { name: "持仓" }));
  expect(await screen.findByText("该单元暂无持仓")).toBeInTheDocument();
  expect(positions).toHaveBeenCalledWith(
    { unit_id: UNIT_A.unit_id, offset: 0, limit: 50, sort: "default", order: "asc" },
    expect.any(AbortSignal),
  );
  fireEvent.click(screen.getByRole("button", { name: "刷新单元持仓" }));
  await waitFor(() => expect(positions).toHaveBeenCalledTimes(2));
  expect(lots).not.toHaveBeenCalled();
  expect(reservations).not.toHaveBeenCalled();

  reveal(screen.getByRole("heading", { name: "在途预占" }));
  expect(await screen.findByText("当前无在途资金或股份预占")).toBeInTheDocument();
  expect(reservations).toHaveBeenCalledTimes(1);
  expect(reservations).toHaveBeenLastCalledWith(
    { unit_id: UNIT_A.unit_id, offset: 0, limit: 50, status: "active", sort: "default", order: "desc" },
    expect.any(AbortSignal),
  );
  expect(lots).not.toHaveBeenCalled();

  const next = { ...UNIT_A, unit_id: "unit-beta" };
  view.rerender(detail(next));
  expect(positions).toHaveBeenCalledTimes(2);
  expect(lots).not.toHaveBeenCalled();
  expect(reservations).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("当前无在途资金或股份预占")).not.toBeInTheDocument();
  reveal(screen.getByRole("heading", { name: "在途预占" }));
  expect(await screen.findByText("当前无在途资金或股份预占")).toBeInTheDocument();
  expect(reservations).toHaveBeenLastCalledWith(
    { unit_id: next.unit_id, offset: 0, limit: 50, status: "active", sort: "default", order: "desc" },
    expect.any(AbortSignal),
  );
});

it("在途预占默认仅看占用中，可按需切换查看历史预占", async () => {
  const reveal = mockIntersectionObserver();
  const reservation = {
    position: { unit_id: UNIT_A.unit_id, security: { market: "SH" as const, code: "600519" } },
    cash: "1000", shares: 0,
  };
  const allRows = [
    { ...reservation, reservation_id: "res1", order_id: "order1", status: "active" as const },
    { ...reservation, reservation_id: "res2", order_id: "order2", status: "released" as const },
  ];
  const reservations = vi.spyOn(api, "reservations").mockImplementation(async ({ status }) => {
    const items = status ? allRows.filter((r) => r.status === status) : allRows;
    return { items, total: items.length, refreshed_at: NOW };
  });
  renderWithRouter(<UnitDetail unit={UNIT_A}
    unassigned={{ data: UNASSIGNED_DATA, isPending: false, error: null, refetch: vi.fn() }}
    onChanged={vi.fn()} onOpenAllocate={vi.fn()} />);
  reveal(screen.getByRole("heading", { name: "在途预占" }));
  expect(await screen.findByText("占用中")).toBeInTheDocument();
  expect(screen.queryByText("已释放")).not.toBeInTheDocument();
  expect(reservations).toHaveBeenLastCalledWith(
    { unit_id: UNIT_A.unit_id, offset: 0, limit: 50, status: "active", sort: "default", order: "desc" },
    expect.any(AbortSignal),
  );

  const toggle = screen.getByRole("button", { name: "含历史预占", pressed: false });
  fireEvent.click(toggle);
  expect(await screen.findByText("已释放")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "仅看占用中", pressed: true })).toBeInTheDocument();
  expect(reservations).toHaveBeenLastCalledWith(
    { unit_id: UNIT_A.unit_id, offset: 0, limit: 50, status: undefined, sort: "default", order: "desc" },
    expect.any(AbortSignal),
  );

  fireEvent.click(screen.getByRole("button", { name: "仅看占用中", pressed: true }));
  await waitFor(() => expect(screen.queryByText("已释放")).not.toBeInTheDocument());
  expect(screen.getByText("占用中")).toBeInTheDocument();
});

it("人工成交归属进入视口后才读取，之后仍能刷新", async () => {
  const reveal = mockIntersectionObserver();
  const trades = vi.spyOn(api, "externalTrades").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  renderWithRouter(<ExternalTrades units={[UNIT_A]} />);
  expect(trades).not.toHaveBeenCalled();
  expect(screen.queryByText("尚无已核对入账的人工成交")).not.toBeInTheDocument();
  reveal(screen.getByRole("heading", { name: "人工成交归属" }));
  expect(await screen.findByText("尚无已核对入账的人工成交")).toBeInTheDocument();
  expect(trades).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "刷新人工成交归属" }));
  await waitFor(() => expect(trades).toHaveBeenCalledTimes(2));
});

it("工作台中只有打开交易费率页才读取费率，再次打开时补读", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const path = new URL(input, "http://localhost").pathname;
    if (path.endsWith("/units")) return Response.json({ items: [], total: 0, refreshed_at: NOW });
    if (path.endsWith("/account")) return Response.json(SNAPSHOT);
    if (path.endsWith("/unassigned")) return Response.json(UNASSIGNED_DATA);
    return Response.json(null);
  }));
  const fee = vi.spyOn(api, "feeRule").mockResolvedValue(FEE);
  const view = render(<UnitsPage embedded />);
  await screen.findByText("实测可用现金");
  expect(fee).not.toHaveBeenCalled();
  view.rerender(<UnitsPage embedded tab="fee-rule" />);
  expect(await screen.findByLabelText(/^佣金费率/)).toHaveValue(FEE.commission_rate);
  expect(fee).toHaveBeenCalledTimes(1);
  view.rerender(<UnitsPage embedded />);
  fee.mockResolvedValue({ ...FEE, minimum_commission: "6" });
  view.rerender(<UnitsPage embedded tab="fee-rule" />);
  await waitFor(() => expect(screen.getByLabelText(/^最低佣金（元）/)).toHaveValue("6"));
  expect(fee).toHaveBeenCalledTimes(2);
});

it("A 股交易费用说明六项口径、提示场内 ETF 免收印花税与过户费、展示精确试算并按新字段保存", async () => {
  let current = FEE;
  const sent: FeeRule[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/units")) {
        return new Response(JSON.stringify({ items: [], total: 0, refreshed_at: NOW }), { status: 200 });
      }
      if (path.endsWith("/account/fee-rule")) {
        if (options?.method === "PUT") {
          current = JSON.parse(options.body as string) as FeeRule;
          sent.push(current);
        }
        return new Response(JSON.stringify(current), { status: 200 });
      }
      return new Response(JSON.stringify({ code: "not_found", message: "尚无账户快照" }), { status: 404 });
    }),
  );

  render(<UnitsPage embedded tab="fee-rule" />);

  await screen.findByLabelText(/^佣金费率/);
  expect(screen.getByRole("heading", { name: "A 股交易费用" })).toBeInTheDocument();
  expect(screen.getByText(/对本账户所有实盘交易单元生效/)).toBeInTheDocument();
  expect(screen.getByText(/场内 ETF.*免收印花税与过户费/)).toBeInTheDocument();

  expect(screen.getByText("13.00 元")).toBeInTheDocument();
  expect(screen.getByText("38.00 元")).toBeInTheDocument();
  expect(screen.getAllByText("12.50 元").length).toBeGreaterThanOrEqual(1);
  fireEvent.click(screen.getByRole("button", { name: "1 万元" }));
  expect(screen.getByText("5.10 元")).toBeInTheDocument();
  expect(screen.getByText("10.10 元")).toBeInTheDocument();

  const commission = screen.getByLabelText(/^佣金费率/);
  expect(commission).toHaveAttribute("placeholder", "如 0.00025");
  expect(screen.getByLabelText(/^最低佣金（元）/)).toHaveAttribute("placeholder", "如 5");
  expect(screen.getByLabelText(/^过户费率/)).toHaveAttribute("placeholder", "如 0.00001");
  expect(screen.getByLabelText(/^印花税率/)).toHaveAttribute("placeholder", "如 0.0005");
  expect(screen.getByLabelText(/^ETF 佣金费率/)).toHaveValue("0.00025");
  expect(screen.getByLabelText(/^ETF 最低佣金（元）/)).toHaveValue("5");

  fireEvent.change(commission, { target: { value: "0.0003" } });
  fireEvent.change(screen.getByLabelText(/^最低佣金（元）/), { target: { value: "6" } });
  fireEvent.change(screen.getByLabelText(/^过户费率/), { target: { value: "0.00002" } });
  fireEvent.change(screen.getByLabelText(/^印花税率/), { target: { value: "0.0006" } });
  fireEvent.change(screen.getByLabelText(/^ETF 佣金费率/), { target: { value: "0.0001" } });
  fireEvent.change(screen.getByLabelText(/^ETF 最低佣金（元）/), { target: { value: "0.5" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 A 股交易费用" }));

  await waitFor(() =>
    expect(sent).toEqual([
      {
        commission_rate: "0.0003",
        minimum_commission: "6",
        transfer_fee_rate: "0.00002",
        stamp_tax_rate: "0.0006",
        etf_commission_rate: "0.0001",
        etf_minimum_commission: "0.5",
      },
    ]),
  );
});

it("新建虚拟交易单元弹窗预填默认费用并支持独立提交 ETF 佣金费率与最低佣金", async () => {
  const units: Unit[] = [];
  const createdPayloads: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/units") && (options?.method ?? "GET") === "GET") {
        return Response.json({ items: units, total: units.length, refreshed_at: NOW });
      }
      if (path.endsWith("/units") && options?.method === "POST") {
        const body = JSON.parse(options.body as string);
        createdPayloads.push(body);
        const created: Unit = {
          ...VIRTUAL,
          unit_id: "sim-created-1",
          config: {
            name: body.name,
            max_holdings: body.max_holdings,
            max_single_position_pct: body.max_single_position_pct ?? null,
            base_position_limit_pct: String(body.base_position_limit_pct ?? "1"),
          },
          cash: body.initial_cash ?? "1000000",
          fee_rule: body.fee_rule,
        };
        units.push(created);
        return Response.json(created);
      }
      if (path.includes("/account")) return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
      return Response.json({ items: [], total: 0, refreshed_at: NOW });
    }),
  );

  render(<UnitsPage embedded />);
  fireEvent.click(await screen.findByRole("button", { name: "新建" }));
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.click(dialog.getByRole("radio", { name: /虚拟/ }));
  expect(dialog.getByText(/场内 ETF.*免收印花税与过户费/)).toBeInTheDocument();
  expect(dialog.getByLabelText(/^ETF 佣金费率/)).toHaveValue("0.00025");
  expect(dialog.getByLabelText(/^ETF 最低佣金（元）/)).toHaveValue("5");

  fireEvent.change(dialog.getByLabelText("单元名称"), { target: { value: "ETF 轮动模拟" } });
  fireEvent.change(dialog.getByLabelText(/^ETF 佣金费率/), { target: { value: "0.0001" } });
  fireEvent.change(dialog.getByLabelText(/^ETF 最低佣金（元）/), { target: { value: "0.2" } });
  fireEvent.click(dialog.getByRole("button", { name: "创建单元" }));

  await waitFor(() =>
    expect(createdPayloads).toEqual([
      {
        name: "ETF 轮动模拟",
        environment: "simulated",
        initial_cash: "1000000",
        max_holdings: 5,
        max_single_position_pct: null,
        base_position_limit_pct: "1",
        fee_rule: {
          commission_rate: "0.00025",
          minimum_commission: "5",
          transfer_fee_rate: "0.00001",
          stamp_tax_rate: "0.0005",
          etf_commission_rate: "0.0001",
          etf_minimum_commission: "0.2",
        },
      },
    ]),
  );
  expect(await screen.findByRole("heading", { name: "ETF 轮动模拟" })).toBeInTheDocument();
});

it("通过 Dialog 新建与修改交易单元，并通过 ConfirmDialog 归档且支持显示已归档单元", async () => {
  const units: Unit[] = [];
  const createdPayloads: UnitConfig[] = [];
  const updatedPayloads: UnitConfig[] = [];
  const archivedIds: string[] = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const url = new URL(input, "http://localhost");
      const path = url.pathname;
      const method = options?.method ?? "GET";

      if (path.endsWith("/units") && method === "GET") {
        return new Response(JSON.stringify({ items: units, total: units.length, refreshed_at: NOW }), { status: 200 });
      }
      if (path.endsWith("/units") && method === "POST") {
        const body = JSON.parse(options?.body as string) as UnitConfig;
        createdPayloads.push(body);
        const created: Unit = {
          unit_id: "unit-new-01",
          config: body,
          archived: false,
          cash: "0.00",
          reserved_cash: "0.00",
          environment: "live",
          submission_paused: false,
          occupied_holding_quota: 0,
          blockers: [],
        };
        units.push(created);
        return new Response(JSON.stringify(created), { status: 200 });
      }
      if (path.endsWith("/units/unit-new-01") && method === "PUT") {
        const body = JSON.parse(options?.body as string) as UnitConfig;
        updatedPayloads.push(body);
        units[0] = { ...units[0], config: body };
        return new Response(JSON.stringify(units[0]), { status: 200 });
      }
      if (path.endsWith("/units/unit-new-01/archive") && method === "POST") {
        archivedIds.push("unit-new-01");
        units[0] = { ...units[0], archived: true };
        return new Response(JSON.stringify(units[0]), { status: 200 });
      }
      if (path.endsWith("/positions") || path.endsWith("/lots") || path.endsWith("/reservations")) {
        return new Response(JSON.stringify({ items: [], total: 0, refreshed_at: NOW }), { status: 200 });
      }
      if (path.endsWith("/account")) {
        return new Response(JSON.stringify(SNAPSHOT), { status: 200 });
      }
      if (path.endsWith("/account/unassigned")) {
        return new Response(JSON.stringify(UNASSIGNED_DATA), { status: 200 });
      }
      if (path.endsWith("/account/fee-rule")) {
        return new Response(JSON.stringify(FEE), { status: 200 });
      }
      return new Response(JSON.stringify({ code: "not_found", message: "not found" }), { status: 404 });
    }),
  );

  render(<UnitsPage />);

  fireEvent.click(await screen.findByRole("button", { name: "新建" }));
  const createDialog = within(await screen.findByRole("dialog"));
  fireEvent.click(createDialog.getByRole("radio", { name: /实盘/ }));
  fireEvent.change(createDialog.getByLabelText("单元名称"), { target: { value: "趋势轮动" } });
  fireEvent.change(createDialog.getByLabelText("持股名额上限"), { target: { value: "8" } });
  fireEvent.change(createDialog.getByLabelText("单股最大仓位上限"), { target: { value: "30" } });
  fireEvent.click(createDialog.getByRole("button", { name: "创建单元" }));

  await waitFor(() =>
    expect(createdPayloads).toEqual([
      {
        name: "趋势轮动",
        environment: "live",
        max_holdings: 8,
        max_single_position_pct: "0.3",
        base_position_limit_pct: "1",
      },
    ]),
  );
  expect(await screen.findByRole("heading", { name: "趋势轮动" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "修改配置" }));
  const editDialog = within(await screen.findByRole("dialog"));
  fireEvent.change(editDialog.getByLabelText("单元名称"), { target: { value: "趋势轮动二期" } });
  fireEvent.click(editDialog.getByRole("button", { name: "保存配置" }));

  await waitFor(() =>
    expect(updatedPayloads).toEqual([
      {
        name: "趋势轮动二期",
        max_holdings: 8,
        max_single_position_pct: "0.3",
        base_position_limit_pct: "1",
      },
    ]),
  );
  expect(await screen.findByRole("heading", { name: "趋势轮动二期" })).toBeInTheDocument();

  const moreBtn = screen.getByRole("button", { name: "更多单元操作" });
  fireEvent.click(moreBtn);
  fireEvent.click(await screen.findByRole("menuitem", { name: /归档交易单元/ }));

  const alertDialog = within(await screen.findByRole("alertdialog"));
  expect(alertDialog.getByText("unit-new-01")).toBeInTheDocument();
  fireEvent.click(alertDialog.getByRole("button", { name: "取消" }));
  expect(archivedIds).toHaveLength(0);

  fireEvent.click(moreBtn);
  fireEvent.click(await screen.findByRole("menuitem", { name: /归档交易单元/ }));
  const confirmDialog = within(await screen.findByRole("alertdialog"));
  fireEvent.click(confirmDialog.getByRole("button", { name: "确认归档" }));

  await waitFor(() => expect(archivedIds).toEqual(["unit-new-01"]));
  const showArchived = await screen.findByRole("checkbox", { name: /显示已归档单元/ });
  fireEvent.click(showArchived);
  expect(await screen.findByRole("heading", { name: "趋势轮动二期" })).toBeInTheDocument();
});

it("在右侧归属抽屉中一键带入未分配现金与持仓，完成预览并确认归属", async () => {
  const previewCalls: unknown[] = [];
  const confirmCalls: string[] = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      const method = options?.method ?? "GET";

      if (path.endsWith("/units")) {
        return new Response(JSON.stringify({ items: [UNIT_A], total: 1, refreshed_at: NOW }), { status: 200 });
      }
      if (path.endsWith("/account")) {
        return new Response(JSON.stringify(SNAPSHOT), { status: 200 });
      }
      if (path.endsWith("/account/unassigned")) {
        return new Response(JSON.stringify(UNASSIGNED_DATA), { status: 200 });
      }
      if (path.endsWith("/account/fee-rule")) {
        return new Response(JSON.stringify(FEE), { status: 200 });
      }
      if (path.endsWith("/positions") || path.endsWith("/lots") || path.endsWith("/reservations")) {
        return new Response(JSON.stringify({ items: [], total: 0, refreshed_at: NOW }), { status: 200 });
      }
      if (path.endsWith("/allocations") && method === "POST") {
        const body = JSON.parse(options?.body as string);
        previewCalls.push(body);
        const view: AllocationView = {
          allocation_id: "alloc-preview-01",
          allocation: body,
          snapshot_received_at: NOW,
          status: "preview",
        };
        return new Response(JSON.stringify(view), { status: 200 });
      }
      if (path.endsWith("/allocations/alloc-preview-01/confirm") && method === "POST") {
        confirmCalls.push("alloc-preview-01");
        const last = previewCalls[previewCalls.length - 1] as AllocationView["allocation"];
        const view: AllocationView = {
          allocation_id: "alloc-preview-01",
          allocation: last,
          snapshot_received_at: NOW,
          status: "confirmed",
        };
        return new Response(JSON.stringify(view), { status: 200 });
      }
      return new Response(JSON.stringify({ code: "not_found", message: "not found" }), { status: 404 });
    }),
  );

  render(<UnitsPage />);

  expect(await screen.findByRole("heading", { name: "动量主仓" })).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole("button", { name: /归属未分配资产/ })[0]);

  const sheet = within(await screen.findByRole("dialog"));
  fireEvent.click(sheet.getByRole("button", { name: /填入全部未分配现金/ }));
  fireEvent.click(sheet.getByRole("button", { name: /贵州茅台 SH600519/ }));

  fireEvent.change(sheet.getByLabelText("买入日"), { target: { value: "2026-12-01" } });
  fireEvent.change(sheet.getByLabelText("买入金额"), { target: { value: "150000.00" } });
  fireEvent.change(sheet.getByLabelText("费用"), { target: { value: "39.00" } });
  fireEvent.click(sheet.getByRole("button", { name: "生成预览" }));

  await waitFor(() => expect(previewCalls).toHaveLength(1));
  expect(previewCalls[0]).toHaveProperty("lots.0.security", { market: "SH", code: "600519" });
  expect(await sheet.findByText("预览 · 待确认")).toBeInTheDocument();
  expect(sheet.getByText(/预览依据为.+已保存记录/)).toBeInTheDocument();
  expect(sheet.getByText("AL-ALLO")).toBeInTheDocument();

  fireEvent.click(sheet.getByRole("button", { name: "确认归属" }));
  await waitFor(() => expect(confirmCalls).toEqual(["alloc-preview-01"]));
  expect(await sheet.findByText("已确认")).toBeInTheDocument();
});

it("顶部账户概览展示待核对差异、快照详情浮层并支持刷新账户与跳转未分配资产", async () => {
  let refreshedCount = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      const method = options?.method ?? "GET";

      if (path.endsWith("/units")) {
        return new Response(JSON.stringify({ items: [UNIT_A], total: 1, refreshed_at: NOW }), { status: 200 });
      }
      if (path.endsWith("/account") && method === "GET") {
        return new Response(JSON.stringify(SNAPSHOT), { status: 200 });
      }
      if (path.endsWith("/account/refresh") && method === "POST") {
        refreshedCount += 1;
        return Response.json({ complete: true, snapshot: SNAPSHOT });
      }
      if (path.endsWith("/account/unassigned")) {
        return new Response(
          JSON.stringify({
            ...UNASSIGNED_DATA,
            differences: ["SH600519 账面持仓少于终端快照 100 股"],
          }),
          { status: 200 },
        );
      }
      if (path.endsWith("/account/fee-rule")) {
        return new Response(JSON.stringify(FEE), { status: 200 });
      }
      if (
        path.endsWith("/positions") ||
        path.endsWith("/lots") ||
        path.endsWith("/reservations") ||
        path.endsWith("/account/external-trades")
      ) {
        return new Response(JSON.stringify({ items: [], total: 0, refreshed_at: NOW }), { status: 200 });
      }
      return new Response(JSON.stringify({ code: "not_found", message: "not found" }), { status: 404 });
    }),
  );

  render(<UnitsPage />);

  expect(await screen.findByText(/SH600519 账面持仓少于终端快照 100 股/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "查看账户快照详情" }));
  expect(await screen.findByText("#12")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /刷新账户/ }));
  await waitFor(() => expect(refreshedCount).toBe(1));

  fireEvent.click(screen.getByRole("button", { name: "查看未分配资产" }));
  const extHeading = await screen.findByRole("heading", { name: /人工成交归属/ });
  expect(extHeading.closest("section")).toHaveClass("flex-none", "overflow-hidden");
});

it("部分账户核对显示失败范围和实测时间，不提示完整成功", async () => {
  const verified = { state: "verified", reason: null };
  const partial = {
    complete: false,
    checked_at: NOW,
    covered_through: "2026-12-03",
    snapshot: { ...SNAPSHOT, available_cash: null, frozen_cash: null },
    checks: {
      identity: verified,
      activity: verified,
      cash: { state: "failed", reason: "现金证据不可用" },
      holdings: verified,
      freezes: verified,
    },
  };
  let result: typeof partial | null = null;
  const success = vi.spyOn(toast, "success");
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const path = new URL(input, "http://localhost").pathname;
    if (path.endsWith("/account/refresh")) {
      result = partial;
      return Response.json(result);
    }
    if (path.endsWith("/account/reconciliation")) return Response.json(result);
    if (path.endsWith("/account/resources")) return Response.json({ baseline: null, available_cash: null, holdings: [], issues: [] });
    if (path.endsWith("/account")) return Response.json(SNAPSHOT);
    if (path.endsWith("/account/unassigned")) return Response.json(UNASSIGNED_DATA);
    if (path.endsWith("/account/fee-rule")) return Response.json(FEE);
    return Response.json({ items: [], total: 0, refreshed_at: NOW });
  }));

  render(<UnitsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "刷新账户" }));
  expect(await screen.findByText(/现金.*现金证据不可用/)).toBeInTheDocument();
  expect(screen.getByText(/本轮实测于/)).toBeInTheDocument();
  expect(success).not.toHaveBeenCalled();
});

it("展示大额现金同步差额醒目提示，并在亏空受阻时允许将单元未预占现金转回未分配", async () => {
  const unit: Unit = {
    unit_id: "u-blocked-01",
    config: { name: "零缓冲单元", max_holdings: 3, max_single_position_pct: null, base_position_limit_pct: "1" },
    archived: false,
    cash: "60000.00",
    reserved_cash: "10000.00",
    environment: "live",
    submission_paused: false,
    occupied_holding_quota: 1,
    blockers: [{ code: "cash_deficit", security: null, message: "账户资金少于已归属现金" }],
  };
  let currentUnit = unit;
  const returnedRequests: { path: string; body: unknown }[] = [];
  const cashSync = {
    previous_unassigned_cash: "1000.00",
    measured_total_cash: "61250.00",
    unassigned_cash: "1250.00",
    delta: "250.00",
    account_snapshot_id: "snap-sync-01",
    synced_at: NOW,
  };
  vi.stubGlobal("fetch", vi.fn(async (input: string, init?: RequestInit) => {
    const path = new URL(input, "http://localhost").pathname;
    if (path.endsWith("/units/u-blocked-01/return-cash") && init?.method === "POST") {
      const body = JSON.parse(init.body as string) as { amount: string };
      returnedRequests.push({ path, body });
      currentUnit = { ...currentUnit, cash: "59999.98" };
      return Response.json(currentUnit);
    }
    if (path.endsWith("/units")) return Response.json({ items: [currentUnit], total: 1, refreshed_at: NOW });
    if (path.endsWith("/account/resources")) {
      return Response.json({
        baseline: null,
        available_cash: "61250.00",
        holdings: [],
        issues: [],
        cash_sync: cashSync,
      });
    }
    if (path.endsWith("/account/reconciliation")) return Response.json(null);
    if (path.endsWith("/account")) return Response.json(SNAPSHOT);
    if (path.endsWith("/account/unassigned")) return Response.json(UNASSIGNED_DATA);
    if (path.endsWith("/account/fee-rule")) return Response.json(FEE);
    return Response.json({ items: [], total: 0, refreshed_at: NOW });
  }));

  render(<UnitsPage />);
  expect(await screen.findByText(/大额现金同步差额提示/)).toBeInTheDocument();
  expect(screen.getByText(/\+250\.00 元/)).toBeInTheDocument();

  fireEvent.click(await screen.findByRole("button", { name: /转回未分配/ }));
  const input = await screen.findByLabelText("转回金额（元）");
  fireEvent.change(input, { target: { value: "0.02" } });
  fireEvent.click(screen.getByRole("button", { name: "确认转回" }));

  await waitFor(() => expect(returnedRequests).toEqual([{ path: "/api/workbench/units/u-blocked-01/return-cash", body: { amount: "0.02" } }]));
});

it("单元页筛选条件经后端接口过滤并持久化，模拟周期支持跳转历史周期委托、成交与原单详情", async () => {
  const seenEnvParams: (string | null)[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string) => {
    const url = new URL(input, "http://localhost");
    if (url.pathname.endsWith("/units")) {
      const env = url.searchParams.get("environment");
      seenEnvParams.push(env);
      const all = [UNIT_A, VIRTUAL];
      const items = env ? all.filter((u) => u.environment === env) : all;
      return Response.json({ items, total: items.length, refreshed_at: NOW });
    }
    if (url.pathname.endsWith("/cycles")) {
      return Response.json({
        items: [
          {
            cycle_id: "second",
            started_at: NOW,
            ended_at: null,
            initial_cash: "1000000",
            cash: "1000000",
            net_adjustment: "0",
            realized_pnl: "0",
            adjustments: [],
            trades: [],
          },
          {
            cycle_id: "first",
            started_at: NOW,
            ended_at: NOW,
            initial_cash: "50000",
            cash: "51000",
            net_adjustment: "0",
            realized_pnl: "1000",
            adjustments: [],
            trades: [
              {
                order_id: "ord-hist-01",
                fill_id: "fill-hist-01",
                trading_date: "2026-11-20",
                security: { market: "SZ", code: "000001" },
                side: "buy",
                shares: 500,
                amount: "5000.00",
                fee: "5.05",
              },
            ],
          },
        ],
        total: 2,
        refreshed_at: NOW,
      });
    }
    if (url.pathname.includes("/account")) return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
    return Response.json({ items: [], total: 0, refreshed_at: NOW });
  }));

  const firstView = render(<UnitsPage embedded />);
  expect(await screen.findByRole("heading", { name: "动量主仓" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "模拟" }));

  await waitFor(() => expect(seenEnvParams).toContain("simulated"));
  expect(await screen.findByRole("heading", { name: "模拟策略" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "周期与费率" }));
  const historyToggle = await screen.findByRole("button", { name: /历史周期/ });
  expect(screen.queryByRole("link", { name: "查看本周期委托" })).toBeNull();
  fireEvent.click(historyToggle);
  fireEvent.click(await screen.findByRole("button", { name: /\+1,000\.00 元/ }));

  const orderCycleLinks = await screen.findAllByRole("link", { name: "查看本周期委托" });
  expect(orderCycleLinks.some((el) => el.getAttribute("href")?.startsWith("/#/execution?unit_id=sim&cycle_id=first"))).toBe(true);
  const fillCycleLinks = screen.getAllByRole("link", { name: "查看本周期成交" });
  expect(fillCycleLinks.some((el) => el.getAttribute("href")?.startsWith("/#/fills?unit_id=sim&cycle_id=first"))).toBe(true);
  expect(screen.getByRole("link", { name: "原单详情" }).getAttribute("href")).toMatch(/^\/#\/execution\/orders\/ord-hist-01/);

  firstView.unmount();
  render(<UnitsPage embedded />);
  expect(await screen.findByRole("button", { name: "模拟" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByText("动量主仓")).not.toBeInTheDocument();
});

it("人工成交归属支持切换每页条数与页码直跳", async () => {
  const user = userEvent.setup();
  const reveal = mockIntersectionObserver();
  const trades = vi.spyOn(api, "externalTrades").mockImplementation(async ({ offset = 0, limit = 50 }) => {
    const total = 65;
    const count = Math.max(0, Math.min(limit, total - offset));
    return {
      items: Array.from({ length: count }, (_, idx) => ({
        identity: `ext-${offset + idx + 1}`,
        order_date: "2026-12-04",
        contract_number: String(offset + idx + 1).padStart(6, "0"),
        fill_date: "2026-12-04",
        fill_id: `fill-${offset + idx + 1}`,
        occurred_at: NOW,
        security: { market: "SH" as const, code: "600519", name: "贵州茅台" },
        side: "buy" as const,
        allocations: [
          {
            unit_id: UNIT_A.unit_id,
            shares: 100,
            amount: "10000.00",
            calculated_fee: "5.10",
            cash_delta: "-10005.10",
          },
        ],
      })),
      total,
      refreshed_at: NOW,
    };
  });

  renderWithRouter(<ExternalTrades units={[UNIT_A]} />);
  reveal(screen.getByRole("heading", { name: "人工成交归属" }));
  expect(await screen.findByText("fill-1")).toBeInTheDocument();
  expect(trades).toHaveBeenLastCalledWith({ offset: 0, limit: 50, order: "desc" }, expect.any(AbortSignal));

  await user.click(screen.getByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "20 条/页" }));
  await waitFor(() =>
    expect(trades).toHaveBeenLastCalledWith({ offset: 0, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );

  const jump = screen.getByLabelText("跳转页码");
  fireEvent.change(jump, { target: { value: "3" } });
  fireEvent.keyDown(jump, { key: "Enter" });
  await waitFor(() =>
    expect(trades).toHaveBeenLastCalledWith({ offset: 40, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );
  expect(await screen.findByText("fill-41")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "当前最新在前，点击切换为最早在前" }));
  await waitFor(() =>
    expect(trades).toHaveBeenLastCalledWith({ offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal)),
  );
});

it("模拟周期分页支持每页期数切换、页码直跳并在收起历史后回到第 1 页", async () => {
  const user = userEvent.setup();
  const cycles = vi.spyOn(api, "cycles").mockImplementation(async (_id, { offset = 0, limit = 20 }) => {
    const total = 35;
    const count = Math.max(0, Math.min(limit, total - offset));
    return {
      items: Array.from({ length: count }, (_, idx) => {
        const n = offset + idx;
        return {
          cycle_id: n === 0 ? "first" : `cycle-${n}`,
          started_at: NOW,
          ended_at: n === 0 ? null : NOW,
          initial_cash: "100000",
          cash: "100000",
          net_adjustment: "0",
          realized_pnl: String(n * 10),
          adjustments: [],
          trades: [],
        };
      }),
      total,
      refreshed_at: NOW,
    };
  });

  renderWithRouter(
    <SimulationPanel unit={VIRTUAL} cycleId="first" available="1000000" onChanged={vi.fn()} />,
  );
  const historyToggle = await screen.findByRole("button", { name: /历史周期/ });
  expect(cycles).toHaveBeenLastCalledWith(
    VIRTUAL.unit_id,
    { offset: 0, limit: 20, order: "desc" },
    expect.any(AbortSignal),
  );
  fireEvent.click(historyToggle);

  await user.click(await screen.findByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "10 期/页" }));
  await waitFor(() =>
    expect(cycles).toHaveBeenLastCalledWith(
      VIRTUAL.unit_id,
      { offset: 0, limit: 10, order: "desc" },
      expect.any(AbortSignal),
    ),
  );

  const jump = screen.getByLabelText("跳转页码");
  fireEvent.change(jump, { target: { value: "3" } });
  fireEvent.keyDown(jump, { key: "Enter" });
  await waitFor(() =>
    expect(cycles).toHaveBeenLastCalledWith(
      VIRTUAL.unit_id,
      { offset: 20, limit: 10, order: "desc" },
      expect.any(AbortSignal),
    ),
  );
  expect(await screen.findByRole("button", { name: /\+200\.00 元/ })).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "当前最新在前，点击切换为最早在前" }));
  await waitFor(() =>
    expect(cycles).toHaveBeenLastCalledWith(
      VIRTUAL.unit_id,
      { offset: 0, limit: 10, order: "asc" },
      expect.any(AbortSignal),
    ),
  );
  expect(historyToggle).toHaveTextContent("收起");

  fireEvent.click(historyToggle);
  await waitFor(() =>
    expect(cycles).toHaveBeenLastCalledWith(
      VIRTUAL.unit_id,
      { offset: 0, limit: 10, order: "asc" },
      expect.any(AbortSignal),
    ),
  );
});

it("单元明细持仓支持行内展开买入明细、舍入成本价展示，持仓与预占独立分页排序", async () => {
  const user = userEvent.setup();
  const reveal = mockIntersectionObserver();
  const positions = vi.spyOn(api, "positions").mockImplementation(async ({ offset = 0, limit = 50 }) => ({
    items: Array.from({ length: Math.min(limit, Math.max(0, 62 - offset)) }, (_, idx) => ({
      position: { unit_id: UNIT_A.unit_id, security: { market: "SH" as const, code: String(600000 + offset + idx) } },
      shares: 100,
      sellable_shares: 100,
      reserved_shares: 0,
      cost_price: idx === 0 && offset === 0 ? "27.39712179487179487179487179" : "10.00",
    })),
    total: 62,
    refreshed_at: NOW,
  }));
  const lots = vi.spyOn(api, "lots").mockResolvedValue({
    items: [
      {
        lot_id: "lot-1",
        position: { unit_id: UNIT_A.unit_id, security: { market: "SH", code: "600000" } },
        trading_date: "2026-12-01",
        remaining_shares: 100,
        remaining_amount: "10000.00",
        remaining_fee: "5.10",
        fill_id: "fill-lot-1",
        same_day_sellable: false,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  const reservations = vi.spyOn(api, "reservations").mockResolvedValue({
    items: [
      {
        reservation_id: "res-1",
        order_id: "ord-1",
        position: { unit_id: UNIT_A.unit_id, security: { market: "SH", code: "600519" } },
        cash: "1000.00",
        shares: 0,
        status: "active",
      },
    ],
    total: 25,
    refreshed_at: NOW,
  });

  renderWithRouter(
    <UnitDetail
      unit={UNIT_A}
      unassigned={{ data: UNASSIGNED_DATA, isPending: false, error: null, refetch: vi.fn() }}
      onChanged={vi.fn()}
      onOpenAllocate={vi.fn()}
    />,
  );
  const posCard = screen.getByRole("heading", { name: "持仓" }).closest("section")!;
  const resCard = screen.getByRole("heading", { name: "在途预占" }).closest("section")!;
  expect(screen.queryByRole("heading", { name: "持仓批次" })).not.toBeInTheDocument();

  reveal(screen.getByRole("heading", { name: "持仓" }));
  reveal(screen.getByRole("heading", { name: "在途预占" }));

  expect(await within(posCard).findByRole("heading", { name: /持仓\s*62/ })).toBeInTheDocument();
  expect(within(posCard).getByText("27.397")).toBeInTheDocument();
  expect(within(posCard).getByText("2,739.71")).toBeInTheDocument();
  expect(within(posCard).queryByText("27.39712179487179487179487179")).not.toBeInTheDocument();
  expect(within(posCard).queryByRole("columnheader", { name: "预占（股）" })).not.toBeInTheDocument();
  expect(within(posCard).getByRole("columnheader", { name: "成本金额（元）" })).toBeInTheDocument();
  expect(await within(resCard).findByRole("heading", { name: /在途预占\s*25/ })).toBeInTheDocument();
  expect(lots).not.toHaveBeenCalled();

  await user.click(within(posCard).getByRole("button", { name: "展开 SH600000 买入明细" }));
  expect(await within(posCard).findByText("2026-12-01")).toBeInTheDocument();
  expect(within(posCard).getByRole("cell", { name: "10,000.00" })).toBeInTheDocument();
  expect(lots).toHaveBeenCalledWith(
    {
      unit_id: UNIT_A.unit_id,
      market: "SH",
      code: "600000",
      offset: 0,
      limit: 100,
      sort: "trading_date",
      order: "asc",
    },
    expect.any(AbortSignal),
  );

  await user.click(within(posCard).getByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "20 条/页" }));
  await waitFor(() =>
    expect(positions).toHaveBeenLastCalledWith(
      { unit_id: UNIT_A.unit_id, offset: 0, limit: 20, sort: "default", order: "asc" },
      expect.any(AbortSignal),
    ),
  );
  const jump = within(posCard).getByLabelText("跳转页码");
  fireEvent.change(jump, { target: { value: "2" } });
  fireEvent.keyDown(jump, { key: "Enter" });
  await waitFor(() =>
    expect(positions).toHaveBeenLastCalledWith(
      { unit_id: UNIT_A.unit_id, offset: 20, limit: 20, sort: "default", order: "asc" },
      expect.any(AbortSignal),
    ),
  );
  expect(reservations).toHaveBeenCalledTimes(1);
  expect(reservations).toHaveBeenCalledWith(
    { unit_id: UNIT_A.unit_id, offset: 0, limit: 50, status: "active", sort: "default", order: "desc" },
    expect.any(AbortSignal),
  );

  const posSharesHeader = within(posCard).getByRole("columnheader", { name: "持仓（股）" });
  await user.click(within(posSharesHeader).getByRole("button", { name: "持仓（股）" }));
  await waitFor(() =>
    expect(positions).toHaveBeenLastCalledWith(
      { unit_id: UNIT_A.unit_id, offset: 0, limit: 20, sort: "shares", order: "desc" },
      expect.any(AbortSignal),
    ),
  );
  expect(posSharesHeader).toHaveAttribute("aria-sort", "descending");
  await user.click(within(posSharesHeader).getByRole("button", { name: "持仓（股）" }));
  await waitFor(() =>
    expect(positions).toHaveBeenLastCalledWith(
      { unit_id: UNIT_A.unit_id, offset: 0, limit: 20, sort: "shares", order: "asc" },
      expect.any(AbortSignal),
    ),
  );
  expect(posSharesHeader).toHaveAttribute("aria-sort", "ascending");

  const resCashHeader = within(resCard).getByRole("columnheader", { name: "现金" });
  await user.click(within(resCashHeader).getByRole("button", { name: "现金" }));
  await waitFor(() =>
    expect(reservations).toHaveBeenLastCalledWith(
      { unit_id: UNIT_A.unit_id, offset: 0, limit: 50, status: "active", sort: "cash", order: "desc" },
      expect.any(AbortSignal),
    ),
  );
  expect(resCashHeader).toHaveAttribute("aria-sort", "descending");
});

it("交易单元支持配置基准总仓位上限、快捷/自定义单日临时覆盖、恢复基准及一键套用外部仓位建议", async () => {
  let unit: Unit = {
    ...UNIT_A,
    config: { ...UNIT_A.config, base_position_limit_pct: "0.8" },
    daily_position_limit_pct: null,
    daily_limit_date: null,
  };
  const limitRequests: { method: string; body?: unknown }[] = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, init?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      const method = init?.method ?? "GET";
      if (path.endsWith("/units") && method === "GET") {
        return Response.json({ items: [unit], total: 1, refreshed_at: NOW });
      }
      if (path.endsWith("/advice/today") && method === "GET") {
        return Response.json({
          status: {
            selected: true,
            available: true,
            plugin_id: "demo-advice",
            plugin_name: "宏观仓位建议",
            reason: null,
          },
          trading_date: "2026-12-04",
          read_status: "complete",
          position_pct: "0.6",
          snapshot_id: "adv-1",
          available_at: NOW,
          received_at: NOW,
          next_check_at: null,
          deadline: null,
          problem: null,
        });
      }
      if (path.endsWith(`/units/${unit.unit_id}/daily-position-limit`) && method === "PUT") {
        const body = JSON.parse(init?.body as string);
        limitRequests.push({ method, body });
        unit = {
          ...unit,
          daily_position_limit_pct: String(body.position_limit_pct),
          daily_limit_date: "2026-12-04",
        };
        return Response.json(unit);
      }
      if (path.endsWith(`/units/${unit.unit_id}/daily-position-limit`) && method === "DELETE") {
        limitRequests.push({ method });
        unit = { ...unit, daily_position_limit_pct: null, daily_limit_date: null };
        return Response.json(unit);
      }
      if (path.endsWith(`/units/${unit.unit_id}`) && method === "PUT") {
        const body = JSON.parse(init?.body as string);
        unit = { ...unit, config: { ...body, base_position_limit_pct: String(body.base_position_limit_pct) } };
        return Response.json(unit);
      }
      if (path.includes("/account")) return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
      return Response.json({ items: [], total: 0, refreshed_at: NOW });
    }),
  );

  render(<UnitsPage embedded />);
  fireEvent.click(await screen.findByRole("button", { name: /总仓位上限：80%（持久基准）/ }));
  expect(await screen.findByText("持久基准 80%")).toBeInTheDocument();
  expect(await screen.findByText("外部仓位建议：60%")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "套用为单日临时仓位" }));
  expect(await screen.findByText("单日临时 60% · 目标交易日 2026-12-04")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "0% 仅卖" }));
  expect(await screen.findByText("单日临时 0% · 目标交易日 2026-12-04")).toBeInTheDocument();
  expect(screen.getAllByText("仅允许卖出").length).toBeGreaterThan(0);

  fireEvent.change(screen.getByLabelText("自定义单日总仓位上限（%）"), { target: { value: "45" } });
  fireEvent.click(screen.getByRole("button", { name: "设为单日临时" }));
  expect(await screen.findByText("单日临时 45% · 目标交易日 2026-12-04")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "恢复基准" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "恢复基准" })).not.toBeInTheDocument());
  expect(screen.getByText("持久基准 80%")).toBeInTheDocument();

  expect(limitRequests).toEqual([
    { method: "PUT", body: { position_limit_pct: "0.6" } },
    { method: "PUT", body: { position_limit_pct: "0" } },
    { method: "PUT", body: { position_limit_pct: "0.45" } },
    { method: "DELETE" },
  ]);

  fireEvent.click(screen.getByRole("button", { name: "修改配置" }));
  const editDialog = within(await screen.findByRole("dialog"));
  const baseLimitInput = editDialog.getByLabelText("基准总仓位上限");
  expect(baseLimitInput).toHaveValue("80");
  fireEvent.change(baseLimitInput, { target: { value: "70" } });
  fireEvent.click(editDialog.getByRole("button", { name: "保存配置" }));
  expect(await screen.findByRole("button", { name: /总仓位上限：70%（持久基准）/ })).toBeInTheDocument();
});

it("窄窗 <900px 下点击交易单元打开右侧详情抽屉", async () => {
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

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/units")) return Response.json({ items: [UNIT_A], total: 1, refreshed_at: NOW });
      if (path.endsWith("/account")) return Response.json(SNAPSHOT);
      if (path.endsWith("/account/unassigned")) return Response.json(UNASSIGNED_DATA);
      if (path.endsWith("/account/fee-rule")) return Response.json(FEE);
      if (path.endsWith("/account/reconciliation")) return Response.json(null);
      if (path.endsWith("/account/resources")) {
        return Response.json({ baseline: null, available_cash: "100000.00", holdings: [], issues: [] });
      }
      return Response.json({ items: [], total: 0, refreshed_at: NOW });
    }),
  );

  window.location.hash = "#/units";
  render(<UnitsPage />);

  const unitBtn = await screen.findByRole("button", { name: /动量主仓/ });
  expect(matchMediaSpy).toHaveBeenCalledWith("(max-width: 899px)");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "动量主仓" })).not.toBeInTheDocument();

  fireEvent.click(unitBtn);
  const drawer = within(await screen.findByRole("dialog"));
  expect(drawer.getByRole("heading", { name: "交易单元详情" })).toBeInTheDocument();
  expect(await drawer.findByRole("heading", { name: "动量主仓" })).toBeInTheDocument();
});

it("尚无账户快照且未配置交易费率时，接口返回 null 展示正常空态且不出现读取失败报错", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/units")) return Response.json({ items: [], total: 0, refreshed_at: NOW });
      if (path.endsWith("/account")) return Response.json(null);
      if (path.endsWith("/account/unassigned")) return Response.json(null);
      if (path.endsWith("/account/reconciliation")) return Response.json(null);
      if (path.endsWith("/account/fee-rule")) return Response.json(null);
      if (path.endsWith("/account/resources")) {
        return Response.json({
          baseline: null,
          available_cash: null,
          holdings: [],
          issues: [{ scope: "all", security: null, reason: "尚无账户核对基准" }],
          cash_sync: null,
        });
      }
      return Response.json({ items: [], total: 0, refreshed_at: NOW });
    }),
  );

  const view = render(<UnitsPage embedded tab="unassigned" />);
  expect((await screen.findAllByText("尚无账户快照")).length).toBeGreaterThanOrEqual(3);
  expect(screen.queryByText("未分配资产读取失败")).not.toBeInTheDocument();
  expect(screen.queryByText("账户快照读取失败")).not.toBeInTheDocument();
  expect(screen.queryByText("没有未分配持仓")).not.toBeInTheDocument();

  view.rerender(<UnitsPage embedded tab="fee-rule" />);
  expect(await screen.findByText("未配置")).toBeInTheDocument();
  expect(screen.getByLabelText(/^佣金费率/)).toHaveValue("");
  expect(screen.queryByText("A 股交易费用读取失败")).not.toBeInTheDocument();
});
