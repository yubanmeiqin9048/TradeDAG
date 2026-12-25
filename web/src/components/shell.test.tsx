import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { api, type ServiceStatus } from "@/api/resources";
import { NAV, NAV_GROUPS, Shell } from "@/components/shell";
import { toast } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LiveProvider } from "@/hooks/use-live";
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

const emptyPage = (total = 0) => ({ items: [], total, refreshed_at: CHECKED_AT });

function mockShellApis(options?: { status?: ServiceStatus[]; pendingTotal?: number }) {
  vi.spyOn(api, "status").mockResolvedValue(options?.status ?? HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue(emptyPage(options?.pendingTotal ?? 0));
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

it("导航包含分组扁平 6 个一级入口及底部设置，顶栏以单一聚合胶囊呈现 SSE 实时连接态与受限服务诊断", async () => {
  mockShellApis({ status: DEGRADED_STATUS, pendingTotal: 3 });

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
  expect(NAV_GROUPS[1]?.items.map((i) => i.id)).toEqual(["desk", "orders"]);
  const overviewLink = screen.getByRole("link", { name: "总览" });
  expect(overviewLink).toHaveAttribute("href", "/#/");
  expect(within(overviewLink.parentElement!).queryByText("执行")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "委托与成交" })).toHaveAttribute("href", "/#/execution");
  expect(screen.getByRole("link", { name: "工作流" })).toHaveAttribute("href", "/#/workflows");
  expect(screen.getByRole("link", { name: "股票池" })).toHaveAttribute("href", "/#/watchlists");
  expect(screen.getByRole("link", { name: "公式库" })).toHaveAttribute("href", "/#/formulas");
  expect(screen.getByRole("link", { name: "账户账本" })).toHaveAttribute("href", "/#/units");
  expect(screen.getByRole("link", { name: "设置" })).toHaveAttribute("href", "/#/plugins");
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
  FakeEventSource.instances[0]?.emit("open");
  fireEvent.click(diag.getByRole("button", { name: "重读" }));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "系统运行状态：实时 · 运行正常" })).toBeInTheDocument(),
  );
});

it("侧栏支持手动折叠为纯图标轨并持久化到 localStorage，适配半屏盯盘", async () => {
  mockShellApis({ pendingTotal: 2 });

  const { unmount } = render(
    <TooltipProvider>
      <Shell route="pending">
        <div>待处理正文</div>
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
  const collapsedDeskLink = within(sidebar).getByRole("link", { name: "盘中执行（2）" });
  const collapsedBadge = within(collapsedDeskLink).getByText("2");
  expect(collapsedBadge.className).toContain("bg-warn");
  expect(collapsedBadge.className).toContain("text-primary-foreground");
  expect(collapsedBadge.className).not.toContain("bg-destructive");
  expect(localStorage.getItem("workbench.sidebar.collapsed")).toBe("1");
  unmount();

  render(
    <TooltipProvider>
      <Shell route="pending">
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
  vi.spyOn(api, "plans").mockResolvedValue(emptyPage());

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
      <Shell route="execution" from="/pending/plans/plan-abcdef123456">
        <div>原单正文</div>
      </Shell>
    </TooltipProvider>,
  );
  const back = await screen.findByRole("link", { name: /返回 盘中执行 · P-/ });
  expect(back).toHaveAttribute("href", "/#/pending/plans/plan-abcdef123456");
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
  expect(nav.closest("header")?.className).toContain("flex-wrap");
  expect(within(nav).getByRole("link", { name: "交易单元" })).toHaveAttribute("href", "/#/units");
  expect(within(nav).getByRole("link", { name: "未分配资产" })).toHaveAttribute("aria-current", "page");
  expect(within(nav).getByRole("link", { name: "交易费率" })).toHaveAttribute("href", "/#/units/fee-rule");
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
