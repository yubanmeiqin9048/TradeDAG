import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderPage as render, renderWithRouter, startAt } from "@/test/router";
import { afterEach, expect, it, vi } from "vitest";

import { api, type AccountSnapshot, type AllocationView, type FeeRule, type Unassigned, type Unit, type UnitConfig } from "@/api/resources";
import { toast } from "@/components/ui/toast";
import { mockIntersectionObserver } from "@/test/intersection";

import { UnitsPage } from "./units";
import { ExternalTrades } from "./units/account-panels";
import { UnitDetail } from "./units/unit-detail";

const NOW = "2026-12-04T02:30:00+00:00";

const FEE: FeeRule = {
  commission_rate: "0.00025",
  minimum_commission: "5",
  transfer_fee_rate: "0.00001",
  stamp_tax_rate: "0.0005",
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
  config: {
    name: "动量主仓",
    max_holdings: 5,
    max_single_position_pct: null,
    max_total_position_pct: "1",
    default_trading_mode: "allow_all",
    default_total_position_pct: null,
  },
  archived: false,
  cash: "50000.00",
  reserved_cash: "1000.00",
  environment: "live",
  effective_trading_mode: "allow_all",
  effective_total_position_pct: "1",
  risk_constraints: [],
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
    if (init?.method === "DELETE" && path.endsWith("/risk/override")) {
      writes.push([path.split("/units/")[1], null]);
      unit = { ...unit, effective_trading_mode: "allow_all", manual_override: null };
      return Response.json(unit);
    }
    if (init?.body) {
      const body = JSON.parse(init.body as string);
      writes.push([path.split("/units/")[1], body]);
      if (path.endsWith("/fee-rule")) unit = { ...unit, fee_rule: body };
      if (path.endsWith("/adjustments")) {
        unit = { ...unit, cash: "200" };
        adjustments.push({ adjusted_at: NOW, amount: "-300", balance: "200" });
      }
      if (path.endsWith("/reset")) {
        unit = {
          ...unit,
          cash: "700",
          reserved_cash: "0",
          cycle_id: "second",
          effective_trading_mode: "paused",
          manual_override: {
            trading_mode: "paused",
            total_position_pct: null,
            trading_date: "2026-12-04",
            locked_today: true,
            updated_at: NOW,
            note: "模拟重置后暂停委托",
          },
        };
      }
      return Response.json(unit);
    }
    if (path.includes("/account")) return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
    return Response.json({ items: [], total: 0, refreshed_at: NOW });
  }));
  render(<UnitsPage embedded />);
  expect(await screen.findByText(/佣金 0\.025%（最低 5\.00 元）/)).toBeInTheDocument();
  // 资金调整表单不再常驻，当前周期默认折叠。
  expect(screen.queryByLabelText("调整金额（元）")).toBeNull();
  expect(screen.queryByRole("link", { name: "查看本周期委托" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "调整资金" }));
  fireEvent.click(await screen.findByRole("button", { name: "减少资金" }));
  const amount = screen.getByLabelText("调整金额（元）");
  fireEvent.change(amount, { target: { value: "300.01" } });
  expect(screen.getByRole("button", { name: "确认减少" })).toBeDisabled();
  expect(screen.getByText(/减少金额不能超过当前未预占现金（300\.00 元）/)).toBeInTheDocument();
  fireEvent.change(amount, { target: { value: "300" } });
  fireEvent.click(screen.getByRole("button", { name: "确认减少" }));

  await waitFor(() => expect(screen.queryByLabelText("调整金额（元）")).toBeNull());
  const currentCycleTrigger = await screen.findByRole("button", { name: /当前.*已实现盈亏/ });
  fireEvent.click(currentCycleTrigger);
  expect(await screen.findByText(/减少 300\.00 元/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "修改费率" }));
  fireEvent.change(await screen.findByLabelText(/最低佣金（元）/), { target: { value: "8" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 A 股交易费用" }));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(await screen.findByText(/最低 8\.00 元/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "重置周期" }));
  fireEvent.change(await screen.findByLabelText("新周期初始资金（元）"), { target: { value: "700" } });
  fireEvent.click(screen.getByRole("button", { name: "确认重置" }));
  fireEvent.click(await screen.findByRole("button", { name: "解除暂停覆写" }));
  await waitFor(() => expect(writes).toEqual([
    ["sim/adjustments", { cycle_id: "first", amount: "-300" }],
    ["sim/fee-rule", { ...FEE, minimum_commission: "8" }],
    ["sim/reset", { cycle_id: "first", initial_cash: "700" }],
    ["sim/risk/override", null],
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
  expect(screen.queryByText("暂无持仓批次")).not.toBeInTheDocument();
  expect(screen.queryByText("暂无预占记录")).not.toBeInTheDocument();

  reveal(screen.getByRole("heading", { name: "持仓" }));
  expect(await screen.findByText("该单元暂无持仓")).toBeInTheDocument();
  expect(positions).toHaveBeenCalledWith({ unit_id: UNIT_A.unit_id, limit: 200 }, expect.any(AbortSignal));
  fireEvent.click(screen.getByRole("button", { name: "刷新单元持仓" }));
  await waitFor(() => expect(positions).toHaveBeenCalledTimes(2));
  expect(lots).not.toHaveBeenCalled();
  expect(reservations).not.toHaveBeenCalled();

  reveal(screen.getByRole("heading", { name: "持仓批次" }));
  expect(await screen.findByText("暂无持仓批次")).toBeInTheDocument();
  expect(lots).toHaveBeenCalledTimes(1);
  expect(reservations).not.toHaveBeenCalled();
  reveal(screen.getByRole("heading", { name: "在途预占" }));
  expect(await screen.findByText("暂无预占记录")).toBeInTheDocument();
  expect(reservations).toHaveBeenCalledTimes(1);

  const next = { ...UNIT_A, unit_id: "unit-beta" };
  view.rerender(detail(next));
  expect(positions).toHaveBeenCalledTimes(2);
  expect(lots).toHaveBeenCalledTimes(1);
  expect(reservations).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("暂无预占记录")).not.toBeInTheDocument();
  reveal(screen.getByRole("heading", { name: "在途预占" }));
  expect(await screen.findByText("暂无预占记录")).toBeInTheDocument();
  expect(reservations).toHaveBeenLastCalledWith({ unit_id: next.unit_id, limit: 200 }, expect.any(AbortSignal));
});

it("在途预占筛选可切换仅看占用中与全部记录", async () => {
  const reveal = mockIntersectionObserver();
  const reservation = {
    position: { unit_id: UNIT_A.unit_id, security: { market: "SH" as const, code: "600519" } },
    cash: "1000", shares: 0,
  };
  vi.spyOn(api, "reservations").mockResolvedValue({
    items: [
      { ...reservation, reservation_id: "res1", order_id: "order1", status: "active" },
      { ...reservation, reservation_id: "res2", order_id: "order2", status: "released" },
    ],
    total: 2,
    refreshed_at: NOW,
  });
  renderWithRouter(<UnitDetail unit={UNIT_A}
    unassigned={{ data: UNASSIGNED_DATA, isPending: false, error: null, refetch: vi.fn() }}
    onChanged={vi.fn()} onOpenAllocate={vi.fn()} />);
  reveal(screen.getByRole("heading", { name: "在途预占" }));
  const filter = await screen.findByRole("button", { name: "全部（2）", pressed: false });
  expect(screen.getByText("已释放")).toBeInTheDocument();
  fireEvent.click(filter);
  expect(screen.getByRole("button", { name: "仅看占用中（1）", pressed: true })).toBeInTheDocument();
  expect(screen.queryByText("已释放")).not.toBeInTheDocument();
  expect(screen.getByText("占用中")).toBeInTheDocument();
  fireEvent.click(filter);
  expect(screen.getByText("已释放")).toBeInTheDocument();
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
  expect(await screen.findByLabelText(/佣金费率/)).toHaveValue(FEE.commission_rate);
  expect(fee).toHaveBeenCalledTimes(1);
  view.rerender(<UnitsPage embedded />);
  fee.mockResolvedValue({ ...FEE, minimum_commission: "6" });
  view.rerender(<UnitsPage embedded tab="fee-rule" />);
  await waitFor(() => expect(screen.getByLabelText(/最低佣金（元）/)).toHaveValue("6"));
  expect(fee).toHaveBeenCalledTimes(2);
});

it("A 股交易费用说明四项口径、展示精确试算并按新字段保存", async () => {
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

  await screen.findByLabelText(/佣金费率/);
  expect(screen.getByRole("heading", { name: "A 股交易费用" })).toBeInTheDocument();
  expect(screen.getByText(/对本账户所有实盘交易单元生效/)).toBeInTheDocument();
  expect(screen.getByText("每笔委托")).toBeInTheDocument();
  expect(screen.getByText(/仅卖出/)).toBeInTheDocument();
  expect(screen.getAllByText(/买卖双向/)).toHaveLength(2);

  expect(screen.getByText("13.00 元")).toBeInTheDocument();
  expect(screen.getByText("38.00 元")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "1 万元" }));
  expect(screen.getByText("5.10 元")).toBeInTheDocument();
  expect(screen.getByText("10.10 元")).toBeInTheDocument();

  const commission = screen.getByLabelText(/佣金费率/);
  expect(commission).toHaveAttribute("placeholder", "如 0.00025");
  expect(screen.getByLabelText(/最低佣金（元）/)).toHaveAttribute("placeholder", "如 5");
  expect(screen.getByLabelText(/过户费率/)).toHaveAttribute("placeholder", "如 0.00001");
  expect(screen.getByLabelText(/印花税率/)).toHaveAttribute("placeholder", "如 0.0005");

  fireEvent.change(commission, { target: { value: "0.0003" } });
  fireEvent.change(screen.getByLabelText(/最低佣金（元）/), { target: { value: "6" } });
  fireEvent.change(screen.getByLabelText(/过户费率/), { target: { value: "0.00002" } });
  fireEvent.change(screen.getByLabelText(/印花税率/), { target: { value: "0.0006" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 A 股交易费用" }));

  await waitFor(() =>
    expect(sent).toEqual([
      {
        commission_rate: "0.0003",
        minimum_commission: "6",
        transfer_fee_rate: "0.00002",
        stamp_tax_rate: "0.0006",
      },
    ]),
  );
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
          effective_trading_mode: "allow_all",
          effective_total_position_pct: "1",
          risk_constraints: [],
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
        max_total_position_pct: "1",
        default_trading_mode: "allow_all",
        default_total_position_pct: null,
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
        max_total_position_pct: "1",
        default_trading_mode: "allow_all",
        default_total_position_pct: null,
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
    config: {
      name: "零缓冲单元",
      max_holdings: 3,
      max_single_position_pct: null,
      max_total_position_pct: "1",
      default_trading_mode: "allow_all",
      default_total_position_pct: null,
    },
    archived: false,
    cash: "60000.00",
    reserved_cash: "10000.00",
    environment: "live",
    effective_trading_mode: "allow_all",
    effective_total_position_pct: "1",
    risk_constraints: [],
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

  // 当前周期与历史周期均默认折叠，按需展开查看历史周期及深链。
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


it("支持盘中人工风控覆写锁定、展示实时仓位与可增持预算，并支持解除锁定与移除约束", async () => {
  let unit: Unit = {
    ...UNIT_A,
    config: {
      ...UNIT_A.config,
      name: "择时风控单元",
      max_total_position_pct: "0.80",
      default_trading_mode: "reduce_only",
      default_total_position_pct: "0.50",
    },
    effective_trading_mode: "reduce_only",
    effective_total_position_pct: "0.50",
    risk_constraints: [
      {
        unit_id: UNIT_A.unit_id,
        workflow_id: "wf-1",
        entry_id: "entry-1",
        trading_mode: "reduce_only",
        total_position_pct: "0.50",
        validity: "trading_day",
        trading_date: "2026-12-04",
        run_id: "run-1",
        updated_at: NOW,
        label: "指数走弱控仓",
      },
    ],
    risk_metrics: {
      market_value: "30000.00",
      total_assets: "80000.00",
      current_position_pct: "0.375",
      position_with_open_orders_pct: "0.3875",
      incrementable_budget: "9000.00",
      overweight_pct: "0",
      valuation_reason: null,
    },
  };
  const actions: unknown[] = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, init?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      const method = init?.method ?? "GET";
      if (path.endsWith("/units") && method === "GET") {
        return Response.json({ items: [unit], total: 1, refreshed_at: NOW });
      }
      if (path.endsWith(`/units/${UNIT_A.unit_id}/risk`) && method === "PUT") {
        const body = JSON.parse(init?.body as string);
        actions.push(["PUT /risk", body]);
        unit = {
          ...unit,
          effective_trading_mode: body.trading_mode,
          effective_total_position_pct: "0.80",
          manual_override: {
            ...body,
            trading_date: "2026-12-04",
            updated_at: NOW,
          },
          risk_metrics: { ...unit.risk_metrics!, incrementable_budget: "33000.00" },
        };
        return Response.json(unit);
      }
      if (path.endsWith(`/units/${UNIT_A.unit_id}/risk/override`) && method === "DELETE") {
        actions.push(["DELETE /risk/override"]);
        unit = {
          ...unit,
          effective_trading_mode: "reduce_only",
          effective_total_position_pct: "0.50",
          manual_override: null,
        };
        return Response.json(unit);
      }
      if (path.endsWith(`/units/${UNIT_A.unit_id}/risk/constraints/wf-1/entry-1`) && method === "DELETE") {
        actions.push(["DELETE /risk/constraints/wf-1/entry-1"]);
        unit = { ...unit, risk_constraints: [] };
        return Response.json(unit);
      }
      if (path.includes("/account")) return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
      return Response.json({ items: [], total: 0, refreshed_at: NOW });
    }),
  );

  render(<UnitsPage embedded />);
  expect(await screen.findByRole("heading", { name: "择时风控单元" })).toBeInTheDocument();
  const listRow = within(screen.getByRole("button", { name: /择时风控单元/ }));
  expect(listRow.getByText("约束 1")).toBeInTheDocument();
  expect(listRow.getByText("50%")).toBeInTheDocument();
  expect(listRow.getByText("37.5%")).toBeInTheDocument();
  expect(listRow.getByText("38.75%")).toBeInTheDocument();
  expect(listRow.getByText("9,000.00")).toBeInTheDocument();
  expect(listRow.getByText("0%")).toBeInTheDocument();
  expect(screen.getAllByText("37.5%").length).toBeGreaterThanOrEqual(2);
  expect(screen.getAllByText("38.75%").length).toBeGreaterThanOrEqual(2);
  expect(screen.getAllByText("9,000.00").length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText("指数走弱控仓")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "调整风控" }));
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.click(dialog.getByRole("radio", { name: "允许买卖" }));
  fireEvent.change(dialog.getByLabelText("人工总仓位上限"), { target: { value: "90" } });
  fireEvent.change(dialog.getByLabelText("风控备注"), { target: { value: "人工解锁" } });
  fireEvent.click(dialog.getByRole("button", { name: "保存风控" }));

  await waitFor(() =>
    expect(actions).toContainEqual([
      "PUT /risk",
      { trading_mode: "allow_all", total_position_pct: "0.9", locked_today: true, note: "人工解锁" },
    ]),
  );
  expect(await screen.findByText(/当日人工锁定/)).toBeInTheDocument();
  await waitFor(() => expect(screen.getAllByText("33,000.00").length).toBeGreaterThanOrEqual(2));

  fireEvent.click(screen.getByRole("button", { name: "解除当日锁定" }));
  await waitFor(() => expect(actions).toContainEqual(["DELETE /risk/override"]));
  expect(await screen.findByText("指数走弱控仓")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "移除" }));
  await waitFor(() => expect(actions).toContainEqual(["DELETE /risk/constraints/wf-1/entry-1"]));
  await waitFor(() => expect(screen.queryByText("指数走弱控仓")).toBeNull());
});

it("单元列表在估值缺失时将仓位、含在途、可增持与超仓稳妥显示为 —", async () => {
  const unvalued: Unit = {
    ...UNIT_A,
    config: { ...UNIT_A.config, name: "缺估值单元", max_total_position_pct: "0.60" },
    effective_total_position_pct: "0.60",
    risk_metrics: {
      market_value: null,
      total_assets: null,
      current_position_pct: null,
      position_with_open_orders_pct: null,
      incrementable_budget: null,
      overweight_pct: null,
      valuation_reason: "行情暂不可用",
    },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/units")) return Response.json({ items: [unvalued], total: 1, refreshed_at: NOW });
      if (path.includes("/account")) return Response.json({ code: "not_found", message: "无账户" }, { status: 404 });
      return Response.json({ items: [], total: 0, refreshed_at: NOW });
    }),
  );
  render(<UnitsPage embedded />);
  const row = within(await screen.findByRole("button", { name: /缺估值单元/ }));
  expect(row.getByText("60%")).toBeInTheDocument();
  expect(row.getAllByText("—")).toHaveLength(4);
});
