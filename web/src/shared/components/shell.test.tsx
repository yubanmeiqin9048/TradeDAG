import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/shared/api/client";
import { api, type PendingOverview, type ServiceStatus } from "@/shared/api/resources";
import { QuickPeekProvider } from "./quick-peek";
import { NAV, NAV_GROUPS, Shell } from "./shell";
import { toast } from "@/shared/ui/toast";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { LiveProvider } from "@/shared/hooks/use-live";
import { FakeEventSource, fakeEventSource } from "@/test/event-source";

const CHECKED_AT = "2026-12-05T01:30:05+00:00";

const HEALTHY_STATUS: ServiceStatus[] = [
  { service: "sources", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: "available" },
  { service: "market", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: "available" },
  { service: "terminal", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: "available" },
  { service: "calendar", state: "open", reason: null, checked_at: CHECKED_AT, plugin_state: null },
  { service: "scheduler", state: "idle", reason: null, checked_at: CHECKED_AT, plugin_state: null },
  { service: "reconciliation", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: null },
];

const DEGRADED_STATUS: ServiceStatus[] = [
  { service: "sources", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: "available" },
  {
    service: "market",
    state: "failed",
    reason: "插件已启动，但最近外部读取失败",
    checked_at: CHECKED_AT,
    plugin_state: "available",
  },
  {
    service: "terminal",
    state: "limited",
    reason: "终端未连接，无法提交新委托",
    checked_at: CHECKED_AT,
    plugin_state: "available",
  },
  { service: "calendar", state: "open", reason: null, checked_at: CHECKED_AT, plugin_state: null },
  {
    service: "reconciliation",
    state: "failed",
    reason: "最近核对读取失败",
    checked_at: CHECKED_AT,
    plugin_state: null,
  },
];

function makePendingOverview(options?: {
  pendingTotal?: number;
  unknownTotal?: number;
  failedRunsTotal?: number;
}): PendingOverview {
  return {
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
      pending_plans: options?.pendingTotal ?? 0,
      authorized_plans: 0,
      invalid_plans: 0,
      unknown_orders: options?.unknownTotal ?? 0,
      evidence_orders: 0,
      failed_runs: options?.failedRunsTotal ?? 0,
      timed_out_runs: 0,
      units: 0,
      active_units: 0,
      active_unit_cash: "0.00",
      active_cash_units: 0,
      active_workflows: 0,
      running_workflows: 0,
    },
    refreshed_at: CHECKED_AT,
  };
}

function mockShellApis(options?: {
  status?: ServiceStatus[];
  pendingTotal?: number;
  unknownTotal?: number;
  failedRunsTotal?: number;
}) {
  vi.spyOn(api, "status").mockResolvedValue(options?.status ?? HEALTHY_STATUS);
  vi.spyOn(api, "pending").mockResolvedValue(makePendingOverview(options));
}

afterEach(() => {
  cleanup();
  toast.clear();
  localStorage.clear();
  FakeEventSource.instances.length = 0;
  document.documentElement.className = "";
  document.documentElement.style.colorScheme = "";
  vi.restoreAllMocks();
});

it("导航收敛为 6+1 一级入口，顶栏在有待处理事项时按需浮现待办胶囊并与运行诊断并列", async () => {
  mockShellApis({ status: DEGRADED_STATUS, pendingTotal: 3, unknownTotal: 1 });

  render(
    <TooltipProvider>
      <LiveProvider source={fakeEventSource}>
        <Shell route="units">
          <div>页面正文</div>
        </Shell>
      </LiveProvider>
    </TooltipProvider>,
  );

  expect(NAV).toHaveLength(7);
  expect(NAV[0]).toMatchObject({ id: "overview", route: "overview", to: "/", label: "总览" });
  expect(NAV_GROUPS[0]?.id).toBe("home");
  expect(NAV_GROUPS[0]?.label).toBeUndefined();
  expect(NAV_GROUPS[0]?.items.map((i) => i.id)).toEqual(["overview"]);
  expect(NAV_GROUPS[1]).toMatchObject({ id: "execution", label: "执行" });
  expect(NAV_GROUPS[1]?.items.map((i) => i.id)).toEqual(["orders"]);
  expect(screen.queryByRole("link", { name: /盘中执行/ })).not.toBeInTheDocument();

  const overviewLink = screen.getByRole("link", { name: "总览" });
  expect(overviewLink).toHaveAttribute("href", "/#/");
  expect(within(overviewLink.parentElement!).queryByText("执行")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /委托与成交/ })).toHaveAttribute("href", "/#/execution");
  expect(screen.getByRole("link", { name: "工作流" })).toHaveAttribute("href", "/#/workflows");
  expect(screen.getByRole("link", { name: "股票池" })).toHaveAttribute("href", "/#/watchlists");
  expect(screen.getByRole("link", { name: "公式库" })).toHaveAttribute("href", "/#/formulas");
  expect(screen.getByRole("link", { name: "历史回测" })).toHaveAttribute("href", "/#/backtests");
  expect(screen.getByRole("link", { name: "账户账本" })).toHaveAttribute("href", "/#/units");
  expect(screen.getByRole("link", { name: "设置" })).toHaveAttribute("href", "/#/plugins");

  const actionBtn = await screen.findByRole("button", { name: "顶栏待处理提醒：4 项需关注" });
  expect(actionBtn).toHaveTextContent("3 待确认 · 1 异常");
  fireEvent.click(actionBtn);
  const actionRegion = within(await screen.findByRole("region", { name: "待处理与异常速查" }));
  expect(actionRegion.getByText("4 项需关注")).toBeInTheDocument();
  expect(actionRegion.getByRole("link", { name: /前往核对 3 项待确认计划/ })).toHaveAttribute(
    "href",
    "/#/plans?filter=pending",
  );

  const pulseBtn = await screen.findByRole("button", { name: "系统运行状态：3 项运行异常" });
  fireEvent.click(pulseBtn);

  const diag = within(await screen.findByRole("region", { name: "运行状态与实时连接诊断" }));
  expect(diag.getByRole("button", { name: "重读" })).not.toHaveFocus();
  expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  expect(diag.getByText(/事件流未建连/)).toBeInTheDocument();
  expect(diag.getByText("终端未连接，无法提交新委托")).toBeInTheDocument();
  expect(diag.getByText("插件已启动，但最近外部读取失败")).toBeInTheDocument();
  expect(diag.queryByText("日历")).not.toBeInTheDocument();
  expect(diag.getAllByRole("link", { name: /前往插件管理/ })[0]).toHaveAttribute("href", "/#/plugins");
  expect(diag.queryByRole("link", { name: /前往账户核对/ })).not.toBeInTheDocument();

  vi.mocked(api.status).mockResolvedValue(HEALTHY_STATUS);
  vi.mocked(api.pending).mockResolvedValue(makePendingOverview());
  FakeEventSource.instances[0]?.emit("open");
  fireEvent.click(diag.getByRole("button", { name: "重读" }));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "系统运行状态：实时 · 运行正常" })).toBeInTheDocument(),
  );
});

it("零待处理且零异常时顶栏自动隐藏待办胶囊，保持暗座舱静默基线", async () => {
  mockShellApis({ pendingTotal: 0, unknownTotal: 0, failedRunsTotal: 0 });

  render(
    <TooltipProvider>
      <LiveProvider source={fakeEventSource}>
        <Shell route="overview">
          <div>总览正文</div>
        </Shell>
      </LiveProvider>
    </TooltipProvider>,
  );

  await screen.findByRole("button", { name: /系统运行状态/ });
  expect(screen.queryByRole("button", { name: /顶栏待处理提醒/ })).not.toBeInTheDocument();
});

it("侧栏支持手动折叠为纯图标轨并持久化到 localStorage，委托与成交承接软琥珀待确认角标", async () => {
  mockShellApis({ pendingTotal: 2 });

  const { unmount } = render(
    <TooltipProvider>
      <Shell route="plans">
        <div>交易计划正文</div>
      </Shell>
    </TooltipProvider>,
  );

  const sidebar = await screen.findByRole("complementary", { name: "主导航侧栏" });
  expect(sidebar).not.toHaveAttribute("data-collapsed");
  const expandedBadge = await within(sidebar).findByText("2");
  expect(expandedBadge.className).toContain("border-warn-border");
  expect(expandedBadge.className).toContain("bg-warn-surface");
  expect(expandedBadge.className).toContain("text-warn-fg");
  expect(expandedBadge.className).not.toContain("text-fail-fg");

  fireEvent.click(screen.getByRole("button", { name: "收起导航侧栏" }));
  expect(sidebar).toHaveAttribute("data-collapsed", "true");
  const collapsedOrdersLink = within(sidebar).getByRole("link", { name: "委托与成交（2）" });
  const collapsedBadge = within(collapsedOrdersLink).getByText("2");
  expect(collapsedBadge.className).toContain("bg-warn");
  expect(collapsedBadge.className).toContain("text-primary-foreground");
  expect(collapsedBadge.className).not.toContain("bg-destructive");
  expect(localStorage.getItem("workbench.sidebar.collapsed")).toBe("1");
  unmount();

  render(
    <TooltipProvider>
      <Shell route="plans">
        <div>重新挂载</div>
      </Shell>
    </TooltipProvider>,
  );
  expect(screen.getByRole("complementary", { name: "主导航侧栏" })).toHaveAttribute("data-collapsed", "true");
  fireEvent.click(screen.getByRole("button", { name: "展开导航侧栏" }));
  expect(screen.getByRole("complementary", { name: "主导航侧栏" })).not.toHaveAttribute("data-collapsed");
});

it("服务状态初次读取失败时在统一诊断浮层内展示错误并支持重试恢复", async () => {
  const statusSpy = vi
    .spyOn(api, "status")
    .mockRejectedValueOnce(new ApiError(503, { code: "read_failed", message: "后端状态接口暂不可用" }))
    .mockResolvedValueOnce(HEALTHY_STATUS);
  vi.spyOn(api, "pending").mockResolvedValue(makePendingOverview());

  render(
    <TooltipProvider>
      <Shell route="formulas">
        <div>公式库</div>
      </Shell>
    </TooltipProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: "系统运行状态：状态读取失败" }));
  const panel = within(await screen.findByRole("region", { name: "运行状态与实时连接诊断" }));
  expect(panel.getByText("后端状态接口暂不可用")).toBeInTheDocument();

  fireEvent.click(panel.getByRole("button", { name: "重试读取" }));
  await waitFor(() => expect(statusSpy).toHaveBeenCalledTimes(2));
  expect(await screen.findByRole("button", { name: /系统运行状态：运行正常/ })).toBeInTheDocument();
});

it("带来源参数时显示返回条，链接指向来源页并带出来源条目", async () => {
  mockShellApis();
  render(
    <TooltipProvider>
      <Shell route="execution" from="/plans/plan-abcdef123456">
        <div>原单正文</div>
      </Shell>
    </TooltipProvider>,
  );
  const back = await screen.findByRole("link", { name: /返回 委托与成交 · P-/ });
  expect(back).toHaveAttribute("href", "/#/plans/plan-abcdef123456");
});

it("没有来源参数时不显示返回条", async () => {
  mockShellApis();
  render(
    <TooltipProvider>
      <LiveProvider source={fakeEventSource}>
        <Shell route="execution">
          <div>原单正文</div>
        </Shell>
      </LiveProvider>
    </TooltipProvider>,
  );
  await screen.findByText("原单正文");
  expect(screen.queryByRole("navigation", { name: "返回来源" })).not.toBeInTheDocument();
});

it("带多子视图切页时顶栏支持窄屏折行展示且不隐藏滚动裁切选项", async () => {
  mockShellApis();
  render(
    <TooltipProvider>
      <LiveProvider source={fakeEventSource}>
        <Shell
          route="units"
          tabs={[
            { id: "units", label: "交易单元", to: "/units", active: false },
            { id: "unassigned", label: "未分配资产", to: "/units/unassigned", active: true },
            { id: "fee-rule", label: "交易费率", to: "/units/fee-rule", active: false },
          ]}
        >
          <div>账本正文</div>
        </Shell>
      </LiveProvider>
    </TooltipProvider>,
  );

  const nav = await screen.findByRole("navigation", { name: "账户账本子视图" });
  expect(nav.className).toContain("flex-wrap");
  expect(nav.className).not.toContain("overflow-x-auto");
  expect(nav.parentElement?.className).toContain("w-[calc(100%+1.5rem)]");
  expect(nav.parentElement?.className).toContain("sm:w-[calc(100%+2.5rem)]");
  expect(nav.closest("header")?.className).toContain("flex-wrap");
  expect(within(nav).getByRole("link", { name: "交易单元" })).toHaveAttribute("href", "/#/units");
  expect(within(nav).getByRole("link", { name: "未分配资产" })).toHaveAttribute("aria-current", "page");
  expect(within(nav).getByRole("link", { name: "交易费率" })).toHaveAttribute("href", "/#/units/fee-rule");
});

it("localStorage 为 0 时在 max-width: 1080px 下侧栏仍自动收折，窄屏临时切换不覆写宽屏偏好并在离开重入后重置", async () => {
  mockShellApis();
  localStorage.setItem("workbench.sidebar.collapsed", "0");

  const listeners = new Map<string, Set<(event: MediaQueryListEvent) => void>>();
  let isNarrow = true;
  const originalMatchMedia = window.matchMedia;
  window.matchMedia = vi.fn().mockImplementation((query: string) => {
    const queryListeners = listeners.get(query) ?? new Set();
    listeners.set(query, queryListeners);
    return {
      get matches() {
        return query.includes("1080px") ? isNarrow : false;
      },
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: (_type: string, cb: (event: MediaQueryListEvent) => void) => {
        queryListeners.add(cb);
      },
      removeEventListener: (_type: string, cb: (event: MediaQueryListEvent) => void) => {
        queryListeners.delete(cb);
      },
      dispatchEvent: vi.fn(),
    };
  });

  const emitNarrow = (next: boolean) => {
    isNarrow = next;
    for (const [query, set] of listeners) {
      if (query.includes("1080px")) {
        for (const cb of set) {
          cb({ matches: next, media: query } as MediaQueryListEvent);
        }
      }
    }
  };

  try {
    render(
      <TooltipProvider>
        <LiveProvider source={fakeEventSource}>
          <Shell route="overview">
            <div>窄屏测试</div>
          </Shell>
        </LiveProvider>
      </TooltipProvider>,
    );

    const sidebar = await screen.findByRole("complementary", { name: "主导航侧栏" });
    expect(sidebar).toHaveAttribute("data-collapsed", "true");

    fireEvent.click(screen.getByRole("button", { name: "展开导航侧栏" }));
    expect(sidebar).not.toHaveAttribute("data-collapsed");
    expect(localStorage.getItem("workbench.sidebar.collapsed")).toBe("0");

    fireEvent.click(screen.getByRole("button", { name: "收起导航侧栏" }));
    expect(sidebar).toHaveAttribute("data-collapsed", "true");
    expect(localStorage.getItem("workbench.sidebar.collapsed")).toBe("0");

    fireEvent.click(screen.getByRole("button", { name: "展开导航侧栏" }));
    expect(sidebar).not.toHaveAttribute("data-collapsed");

    emitNarrow(false);
    await waitFor(() => expect(sidebar).not.toHaveAttribute("data-collapsed"));

    emitNarrow(true);
    await waitFor(() => expect(sidebar).toHaveAttribute("data-collapsed", "true"));
  } finally {
    window.matchMedia = originalMatchMedia;
  }
});

it("桌面与移动端侧栏主导航均可独立纵向滚动，矮窗口下底部设置与主题切换始终固定可见", async () => {
  mockShellApis();
  const { unmount } = render(
    <TooltipProvider>
      <LiveProvider source={fakeEventSource}>
        <Shell route="units">
          <div>正文</div>
        </Shell>
      </LiveProvider>
    </TooltipProvider>,
  );

  const sidebar = await screen.findByRole("complementary", { name: "主导航侧栏" });
  expect(sidebar.className).toContain("overflow-hidden");
  const desktopNav = within(sidebar).getByRole("navigation", { name: "工作台导航" });
  expect(desktopNav.className).toContain("min-h-0");
  expect(desktopNav.className).toContain("flex-1");
  expect(desktopNav.className).toContain("overflow-y-auto");
  expect(within(sidebar).getByRole("link", { name: "设置" }).parentElement?.className).toContain("flex-none");
  unmount();

  const originalMatchMedia = window.matchMedia;
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes("639px") || query.includes("1080px"),
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }));
  try {
    render(
      <TooltipProvider>
        <LiveProvider source={fakeEventSource}>
          <Shell route="units">
            <div>移动端正文</div>
          </Shell>
        </LiveProvider>
      </TooltipProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "打开导航菜单" }));
    const mobileNav = await screen.findByRole("navigation", { name: "工作台导航" });
    expect(mobileNav.className).toContain("min-h-0");
    expect(mobileNav.className).toContain("flex-1");
    expect(mobileNav.className).toContain("overflow-y-auto");
    expect(screen.getByRole("link", { name: "设置" }).parentElement?.className).toContain("flex-none");
  } finally {
    window.matchMedia = originalMatchMedia;
  }
});

it("顶栏待处理浮层中场内 ETF 计划限价展示三位小数，普通股保持两位小数", async () => {
  const etfPlan = {
    plan_id: "plan-etf-top",
    batch_id: "batch-1",
    position: { unit_id: "u1", security: { market: "SH" as const, code: "510300", name: "沪深300ETF" } },
    side: "buy" as const,
    limit_price: "1.23",
    shares: 1000,
    estimated_fee: "5.00",
    deadline: "2099-01-01T00:00:00+00:00",
    deadline_reason: null,
    status: "pending" as const,
    reason: null,
    environment: "live" as const,
    rule: {
      priority: 1,
      pricing: { mode: "value" as const, value: { kind: "constant" as const, value: 1.23, unit: "yuan" as const }, offset_mode: "none" as const, offset_value: "0", clamp_to_limits: false },
      confirmation: "manual" as const,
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
    generated_at: "2026-11-24T01:30:00+00:00",
    main_node_id: "n1",
    intent_ids: ["i1"],
    input_ids: ["in1"],
    source_node_ids: ["n1"],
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
  const stockPlan = {
    ...etfPlan,
    plan_id: "plan-stock-top",
    position: { unit_id: "u1", security: { market: "SZ" as const, code: "000001", name: "平安银行" } },
    limit_price: "12.300",
    shares: 100,
  };
  mockShellApis({ pendingTotal: 2 });
  vi.spyOn(api, "pending").mockResolvedValue({
    ...makePendingOverview({ pendingTotal: 2 }),
    pending_plans: [etfPlan, stockPlan],
  });

  render(
    <TooltipProvider>
      <QuickPeekProvider>
        <Shell route="overview">
          <div>正文</div>
        </Shell>
      </QuickPeekProvider>
    </TooltipProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: /顶栏待处理提醒/ }));
  const region = within(await screen.findByRole("region", { name: "待处理与异常速查" }));
  expect(await region.findByText(/1\.230 × 1,000 股/)).toBeInTheDocument();
  expect(region.getByText(/12\.30 × 100 股/)).toBeInTheDocument();
});
