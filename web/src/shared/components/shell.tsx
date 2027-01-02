import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  Bookmark,
  Clock,
  FileCode2,
  History,
  LayoutDashboard,
  Menu,
  Monitor,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Radio,
  Receipt,
  Settings2,
  Sun,
  TrendingUp,
  Wallet,
  WifiOff,
  Workflow,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import type { ApiError } from "@/shared/api/client";
import { PENDING_TOPICS, queryKeys, statusQueryOptions } from "@/shared/api/queries";
import { api, type PendingOverview, type ServiceStatus, type Unit, type Workflow as WorkflowModel } from "@/shared/api/resources";
import { EnvironmentPill } from "./environment-pill";
import { useQuickPeek } from "./quick-peek";
import { QuickSwitcher } from "./quick-switcher";
import { ReturnBar } from "./return-bar";
import { SecurityLabel } from "./security-label";
import { ThemeSwitch } from "./theme-switch";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/popover";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Separator } from "@/shared/ui/separator";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/shared/ui/sheet";
import { StatusDot } from "@/shared/ui/status-dot";
import { Tip } from "@/shared/ui/tooltip";
import { useLive } from "@/shared/hooks/use-live";
import { useMediaQuery } from "@/shared/hooks/use-media-query";
import { useNow } from "@/shared/hooks/use-now";
import { useTheme } from "@/shared/hooks/use-theme";
import { beijingDateTime, beijingSeconds, beijingTime, formatPrice, secondsLeft, shares, shortId } from "@/shared/lib/format";
import { RUN_STATUS, SERVICE, session, type Tone } from "@/shared/lib/labels";
import { describeCapabilityService } from "@/shared/lib/plugins";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import type { ThemePreference } from "@/shared/lib/theme";
import { cn } from "@/shared/lib/utils";
import { workspaces, type PagePath, type Route, type WorkspaceId } from "@/shared/lib/workspaces";
import { countdown, SidePill, URGENT_SECONDS } from "@/features/trading-desk/plans/helpers";

export interface NavItem {
  id: WorkspaceId;
  route: Route;
  to: PagePath;
  label: string;
  icon: LucideIcon;
}

export interface NavGroup {
  id: string;
  label?: string;
  items: NavItem[];
}

export const NAV_GROUPS: NavGroup[] = [
  {
    id: "home",
    items: [{ id: "overview", route: "overview", to: "/", label: "总览", icon: LayoutDashboard }],
  },
  {
    id: "execution",
    label: "执行",
    items: [
      { id: "orders", route: "execution", to: "/execution", label: "委托与成交", icon: Receipt },
    ],
  },
  {
    id: "strategy",
    label: "策略",
    items: [
      { id: "workflows", route: "workflows", to: "/workflows", label: "工作流", icon: Workflow },
      { id: "watchlists", route: "watchlists", to: "/watchlists", label: "股票池", icon: Bookmark },
      { id: "formulas", route: "formulas", to: "/formulas", label: "公式库", icon: FileCode2 },
      { id: "backtests", route: "backtests", to: "/backtests", label: "历史回测", icon: History },
    ],
  },
  {
    id: "assets",
    label: "资产",
    items: [{ id: "ledger", route: "units", to: "/units", label: "账户账本", icon: Wallet }],
  },
];

export const NAV: NavItem[] = NAV_GROUPS.flatMap((group) => group.items);

export const SETTINGS_NAV: NavItem = {
  id: "settings",
  route: "plugins",
  to: "/plugins",
  label: "设置",
  icon: Settings2,
};

const WORKSPACE_TITLE: Record<WorkspaceId, string> = {
  overview: "总览",
  orders: "委托与成交",
  workflows: "工作流",
  watchlists: "股票池",
  formulas: "公式库",
  backtests: "历史回测",
  ledger: "账户账本",
  settings: "设置",
};

const SIDEBAR_STORAGE_KEY = "workbench.sidebar.collapsed";

const DATE = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  month: "numeric",
  day: "numeric",
  weekday: "short",
});

const THEME_CYCLE: ThemePreference[] = ["light", "dark", "system"];
const THEME_ICON: Record<ThemePreference, LucideIcon> = {
  light: Sun,
  dark: Moon,
  system: Monitor,
};
const THEME_LABEL: Record<ThemePreference, string> = {
  light: "浅色模式",
  dark: "深色模式",
  system: "跟随系统",
};

const isAttentionService = (s: ServiceStatus) => s.state === "limited" || s.state === "failed";

function serviceFallbackReason(service: ServiceStatus): string {
  if (service.state === "available" || service.state === "open") return "最近被动观测正常。";
  if (service.state === "idle") return "当前空闲，等待下一次调度或任务。";
  if (service.state === "unknown") return "插件已启动，尚未产生外部读取或核验记录。";
  return "运行受限或最近外部读取失败。";
}

function serviceTargetLink(service: ServiceStatus["service"]): { route: Route; to: PagePath; label: string } {
  if (service === "sources" || service === "market" || service === "terminal") {
    return { route: "plugins", to: "/plugins", label: "前往插件管理" };
  }
  if (service === "reconciliation") {
    return { route: "units", to: "/units", label: "前往账户核对" };
  }
  return { route: "workflows", to: "/workflows", label: "前往工作流" };
}

function readStoredCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

export interface WorkspaceTab {
  id: string;
  /** 同一分组的切页相邻显示，分组之间用细分隔线隔开。 */
  group?: string;
  label: string;
  to: PagePath;
  active: boolean;
}

export function Shell({
  route,
  tabs,
  from,
  immersive = false,
  children,
}: {
  route: Route;
  tabs?: WorkspaceTab[];
  /** 跨页跳转的来源深链，存在时在顶栏下方显示返回条。 */
  from?: string;
  /** 沉浸式全屏工作区模式（如工作流工作室）：自动隐藏外层导航侧栏与全局顶栏。 */
  immersive?: boolean;
  children: ReactNode;
}) {
  const now = useNow();
  const theme = useTheme();
  const status = useQuery(statusQueryOptions());
  const mobile = useMediaQuery("(max-width: 639px)");
  const narrow = useMediaQuery("(max-width: 1080px)");
  const [wideCollapsed, setWideCollapsed] = useState<boolean>(readStoredCollapsed);
  const [narrowOverride, setNarrowOverride] = useState<boolean | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  useEffect(() => {
    setNarrowOverride(null);
  }, [narrow]);

  const collapsed = narrow ? (narrowOverride ?? true) : wideCollapsed;

  const toggleSidebar = () => {
    const next = !collapsed;
    if (narrow) {
      setNarrowOverride(next);
      return;
    }
    setWideCollapsed(next);
    try {
      localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? "1" : "0");
    } catch {}
  };

  const pending = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.pending.overview(undefined),
      queryFn: (signal) => api.pending(undefined, signal),
      topics: PENDING_TOPICS,
      enabled: !immersive,
    }),
  );

  const rawPendingPlans = Array.isArray(pending.data?.pending_plans) ? pending.data.pending_plans : [];
  const activePendingPlans = useMemo(
    () => rawPendingPlans.filter((p) => secondsLeft(p.deadline, now) > 0),
    [rawPendingPlans, now],
  );
  const expiredInSlice = rawPendingPlans.length - activePendingPlans.length;
  const pendingPlansCount = Math.max(0, (pending.data?.counts?.pending_plans ?? 0) - expiredInSlice);

  const workspace = workspaces[route];
  const calendar = status.data?.find((s) => s.service === "calendar");
  const tradeDay = calendar?.state === "open" ? true : calendar?.state === "closed" ? false : undefined;
  const [sessionLabel, sessionTone] = session(beijingSeconds(new Date(now)), tradeDay);
  const title = WORKSPACE_TITLE[workspace];
  const ThemeIcon = THEME_ICON[theme.preference];

  const renderNavItem = (item: NavItem, count?: number, forceExpanded = false) => {
    const Icon = item.icon;
    const on = workspace === item.id;
    const isCollapsed = collapsed && !forceExpanded;
    const link = (
      <Link
        key={item.id}
        to={item.to}
        activeOptions={{ exact: true }}
        onClick={() => {
          if (forceExpanded) setMobileNavOpen(false);
        }}
        aria-current={on ? "page" : undefined}
        aria-label={isCollapsed ? (count ? `${item.label}（${count}）` : item.label) : undefined}
        className={cn(
          "relative flex h-9 items-center rounded-lg text-[13px] transition-[color,background-color,box-shadow,transform] duration-150 active:scale-[0.985]",
          isCollapsed ? "size-9 justify-center px-0" : "gap-2.5 px-2.5",
          on
            ? "bg-accent font-medium text-foreground"
            : "text-sidebar-foreground hover:bg-overlay/[.045] hover:text-foreground",
        )}
      >
        <Icon
          className={cn("size-[15px] flex-none", on ? "text-foreground" : "text-muted-foreground")}
          strokeWidth={on ? 2 : 1.75}
        />
        {!isCollapsed && <span className="truncate">{item.label}</span>}
        {!!count && !isCollapsed && (
          <span className="ml-auto inline-grid h-[18px] min-w-[20px] place-items-center rounded-full border border-warn-border bg-warn-surface px-1.5 font-mono text-2xs font-semibold text-warn-fg">
            {count}
          </span>
        )}
        {!!count && isCollapsed && (
          <span
            aria-hidden
            className="absolute top-1 right-1 grid h-3.5 min-w-3.5 place-items-center rounded-full bg-warn px-0.5 font-mono text-[10px] leading-none font-semibold text-primary-foreground"
          >
            {count > 9 ? "9+" : count}
          </span>
        )}
      </Link>
    );
    return isCollapsed ? (
      <Tip key={item.id} side="right" content={count ? `${item.label}（${count} 项待确认）` : item.label}>
        {link}
      </Tip>
    ) : (
      link
    );
  };

  if (immersive) {
    return (
      <div className="flex h-full min-w-0 flex-col bg-background">
        <QuickSwitcher headless />
        {from && <ReturnBar from={from} />}
        <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
          {children}
        </main>
      </div>
    );
  }

  return (
    <div className="flex h-full min-w-0 bg-sidebar">
      {!mobile && (
        <aside
          id="workbench-sidebar"
          aria-label="主导航侧栏"
          data-collapsed={collapsed ? "true" : undefined}
          className={cn(
            "flex h-full min-h-0 flex-none flex-col overflow-hidden py-3 transition-[width,padding] duration-150",
            collapsed ? "w-[56px] items-center px-2" : "w-[220px] px-3",
          )}
        >
          <div
            className={cn(
              "flex w-full flex-none items-center",
              collapsed ? "flex-col gap-2" : "justify-between gap-2 px-1.5 py-0.5",
            )}
          >
            <div className="flex min-w-0 items-center gap-2.5">
              <div className="grid size-7 flex-none place-items-center rounded-lg bg-primary text-primary-foreground shadow-control">
                <TrendingUp className="size-3.5" strokeWidth={2.2} />
              </div>
              {!collapsed && (
                <div className="min-w-0">
                  <b className="block truncate text-[13px] leading-tight font-semibold tracking-[-0.01em] text-foreground">
                    TradeDAG
                  </b>
                  <span className="block truncate text-2xs text-faint">A 股 · 单账户</span>
                </div>
              )}
            </div>
            <Tip side="right" content={collapsed ? "展开导航侧栏" : "收起侧栏（适配半屏并排）"}>
              <Button
                size="icon"
                variant="ghost"
                aria-controls="workbench-sidebar"
                aria-expanded={!collapsed}
                aria-label={collapsed ? "展开导航侧栏" : "收起导航侧栏"}
                onClick={toggleSidebar}
                className="size-7 flex-none text-faint hover:bg-overlay/[.06] hover:text-foreground"
              >
                {collapsed ? <PanelLeftOpen className="size-3.5" /> : <PanelLeftClose className="size-3.5" />}
              </Button>
            </Tip>
          </div>

          <nav
            aria-label="工作台导航"
            className={cn(
              "mt-3 flex min-h-0 w-full flex-1 flex-col overflow-x-hidden overflow-y-auto py-1",
              collapsed ? "items-center gap-2" : "gap-3.5",
            )}
          >
            {NAV_GROUPS.map((group, index) => (
              <div
                key={group.id}
                className={cn("flex w-full flex-none flex-col gap-1", collapsed && "items-center")}
              >
                {collapsed ? (
                  index > 0 && <span aria-hidden className="mb-1 h-px w-5 bg-border/70" />
                ) : (
                  group.label && (
                    <span className="px-2.5 pb-0.5 text-[11px] font-medium tracking-[0.02em] text-faint">
                      {group.label}
                    </span>
                  )
                )}
                {group.items.map((item) =>
                  renderNavItem(item, item.id === "orders" ? pendingPlansCount : undefined),
                )}
              </div>
            ))}
          </nav>

          <div
            className={cn(
              "flex w-full flex-none flex-col gap-2 border-t border-border/70 pt-2.5",
              collapsed && "items-center",
            )}
          >
            {renderNavItem(SETTINGS_NAV)}
            {collapsed ? (
              <Tip side="right" content={`主题：${THEME_LABEL[theme.preference]}（点击切换）`}>
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={`切换主题（当前${THEME_LABEL[theme.preference]}）`}
                  onClick={() => {
                    const idx = THEME_CYCLE.indexOf(theme.preference);
                    theme.setPreference(THEME_CYCLE[(idx + 1) % THEME_CYCLE.length]);
                  }}
                  className="size-8"
                >
                  <ThemeIcon className="size-3.5" />
                </Button>
              </Tip>
            ) : (
              <ThemeSwitch value={theme.preference} onChange={theme.setPreference} />
            )}
          </div>
        </aside>
      )}

      {mobile && (
        <Sheet side="left" open={mobileNavOpen} onOpenChange={setMobileNavOpen}>
          <SheetContent className="w-[min(252px,86vw)] overflow-hidden bg-sidebar p-3">
            <SheetHeader className="flex-none border-b border-border/70 px-1.5 pt-1 pb-2.5">
              <div className="flex items-center gap-2.5">
                <div className="grid size-7 flex-none place-items-center rounded-lg bg-primary text-primary-foreground shadow-control">
                  <TrendingUp className="size-3.5" strokeWidth={2.2} />
                </div>
                <div className="min-w-0">
                  <SheetTitle className="truncate text-[13px] leading-tight">TradeDAG</SheetTitle>
                  <SheetDescription className="mt-0 truncate">A 股 · 单账户</SheetDescription>
                </div>
              </div>
            </SheetHeader>
            <nav aria-label="工作台导航" className="min-h-0 flex-1 overflow-y-auto py-3">
              <div className="flex flex-col gap-3.5">
                {NAV_GROUPS.map((group) => (
                  <div key={group.id} className="flex flex-col gap-1">
                    {group.label && (
                      <span className="px-2.5 pb-0.5 text-[11px] font-medium tracking-[0.02em] text-faint">
                        {group.label}
                      </span>
                    )}
                    {group.items.map((item) =>
                      renderNavItem(item, item.id === "orders" ? pendingPlansCount : undefined, true),
                    )}
                  </div>
                ))}
              </div>
            </nav>
            <div className="flex flex-none flex-col gap-2 border-t border-border/70 pt-2.5">
              {renderNavItem(SETTINGS_NAV, undefined, true)}
              <ThemeSwitch value={theme.preference} onChange={theme.setPreference} />
            </div>
          </SheetContent>
        </Sheet>
      )}

      <div className={cn("flex min-w-0 flex-1 flex-col", narrow ? "p-0" : "py-2 pr-2 pl-0")}>
        <div
          className={cn(
            "@container flex min-h-0 flex-1 flex-col overflow-hidden bg-background",
            mobile
              ? "border-0"
              : narrow
                ? "border-l border-border-soft"
                : "rounded-xl border border-border-soft shadow-surface",
          )}
        >
          <header className="flex min-h-12 flex-none flex-wrap items-center gap-x-2 border-b border-border-soft bg-background px-3 sm:gap-x-3 sm:px-5 @[740px]:flex-nowrap">
            <div className="order-1 flex h-12 shrink-0 items-center gap-2 sm:gap-3">
              {mobile && (
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label="打开导航菜单"
                  onClick={() => setMobileNavOpen(true)}
                  className="-ml-1 size-8 flex-none text-foreground"
                >
                  <Menu className="size-4" />
                </Button>
              )}
              <h1 className="shrink-0 text-[15px] font-semibold tracking-[-0.015em] text-foreground">
                {title}
              </h1>
            </div>

            {tabs && tabs.length > 0 && (
              <div className="order-3 -mx-3 flex w-[calc(100%+1.5rem)] shrink-0 items-center border-t border-border-soft/80 bg-inset/35 px-3 py-1.5 sm:-mx-5 sm:w-[calc(100%+2.5rem)] sm:px-5 @[740px]:order-2 @[740px]:mx-0 @[740px]:w-auto @[740px]:shrink @[740px]:border-t-0 @[740px]:bg-transparent @[740px]:p-0">
                <nav
                  aria-label={`${title}子视图`}
                  className="inline-flex max-w-full flex-wrap items-center gap-0.5 rounded-lg border border-border-soft/75 bg-inset p-0.5"
                >
                  {tabs.flatMap((tab, i) => {
                    const tabBadge = tab.id === "plans" && pendingPlansCount > 0 ? pendingPlansCount : undefined;
                    return [
                      ...(i > 0 && tab.group !== tabs[i - 1]?.group
                        ? [<span key={`${tab.id}-sep`} aria-hidden className="mx-1 h-3.5 w-px flex-none bg-border" />]
                        : []),
                      <Link
                        key={tab.id}
                        to={tab.to}
                        activeOptions={{ exact: true }}
                        aria-current={tab.active ? "page" : undefined}
                        className={cn(
                          "inline-flex h-6 items-center gap-1.5 rounded-md px-2.5 text-xs whitespace-nowrap transition-[color,background-color,box-shadow] duration-150",
                          tab.active
                            ? "bg-card font-medium text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
                            : "text-muted-foreground hover:text-foreground",
                        )}
                      >
                        <span>{tab.label}</span>
                        {tabBadge !== undefined && (
                          <span className="inline-grid h-4 min-w-4 place-items-center rounded-full border border-warn-border bg-warn-surface px-1 font-mono text-[10px] leading-none font-semibold text-warn-fg">
                            {tabBadge}
                          </span>
                        )}
                      </Link>,
                    ];
                  })}
                </nav>
              </div>
            )}

            <div className="order-2 ml-auto flex h-12 flex-none items-center gap-1.5 whitespace-nowrap sm:gap-2.5 @[740px]:order-3">
              <span
                title={sessionLabel}
                className="inline-flex h-7 items-center gap-1.5 px-1 text-2xs font-medium text-muted-foreground sm:px-1.5"
              >
                <StatusDot tone={sessionTone} />
                <span className="hidden @[480px]:inline">{sessionLabel}</span>
              </span>
              <QuickSwitcher compact={narrow} />
              <ActionPulse pending={pending} pendingPlansCount={pendingPlansCount} now={now} compact={narrow} />
              <SystemPulse status={status} route={route} compact={narrow} />
              <Separator orientation="vertical" className="hidden h-3.5 @[740px]:block" />
              <span className="hidden text-2xs text-faint @[940px]:inline">{DATE.format(now)}</span>
              <span className="hidden items-baseline gap-1.5 @[520px]:flex">
                <b className="font-mono text-[13px] font-semibold tracking-tight text-foreground sm:text-[13.5px]">
                  {beijingTime(new Date(now).toISOString())}
                </b>
              </span>
            </div>
          </header>
          {from && <ReturnBar from={from} />}
          <main className="min-h-0 flex-1 overflow-auto">{children}</main>
        </div>
      </div>
    </div>
  );
}

function ActionPulse({
  pending,
  pendingPlansCount,
  now,
  compact = false,
}: {
  pending: UseQueryResult<PendingOverview, ApiError>;
  pendingPlansCount: number;
  now: number;
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const peek = useQuickPeek();
  const data = pending.data;

  const activePlans = useMemo(
    () => (Array.isArray(data?.pending_plans) ? data.pending_plans : []).filter((p) => secondsLeft(p.deadline, now) > 0),
    [data?.pending_plans, now],
  );
  const unknownOrders = Array.isArray(data?.unknown_orders) ? data.unknown_orders : [];
  const evidenceOrders = Array.isArray(data?.evidence_orders) ? data.evidence_orders : [];
  const failedRuns = useMemo(
    () => [
      ...(Array.isArray(data?.failed_runs) ? data.failed_runs : []),
      ...(Array.isArray(data?.timed_out_runs) ? data.timed_out_runs : []),
    ],
    [data?.failed_runs, data?.timed_out_runs],
  );

  const unitMap = useMemo(
    () => new Map<string, Unit>((Array.isArray(data?.units) ? data.units : []).map((u) => [u.unit_id, u])),
    [data?.units],
  );
  const wfMap = useMemo(
    () => new Map<string, WorkflowModel>((Array.isArray(data?.workflows) ? data.workflows : []).map((w) => [w.workflow_id, w])),
    [data?.workflows],
  );

  const counts = data?.counts;
  const unknownCount = counts?.unknown_orders ?? 0;
  const evidenceCount = counts?.evidence_orders ?? 0;
  const failedRunCount = (counts?.failed_runs ?? 0) + (counts?.timed_out_runs ?? 0);
  const anomalyCount = unknownCount + evidenceCount + failedRunCount;
  const total = pendingPlansCount + anomalyCount;

  if (!data || !counts || total === 0) return null;

  const nearestSeconds = activePlans[0] ? secondsLeft(activePlans[0].deadline, now) : undefined;
  const urgent = nearestSeconds !== undefined && nearestSeconds > 0 && nearestSeconds <= URGENT_SECONDS;
  const onlyRunFailures = pendingPlansCount === 0 && unknownCount === 0 && evidenceCount === 0 && failedRunCount > 0;
  const tone: "fail" | "warn" = urgent || onlyRunFailures ? "fail" : "warn";

  const fullLabel =
    pendingPlansCount > 0 && anomalyCount > 0
      ? `${pendingPlansCount} 待确认${nearestSeconds ? ` · ${countdown(nearestSeconds)}` : ""} · ${anomalyCount} 异常`
      : pendingPlansCount > 0
        ? `${pendingPlansCount} 项待确认${nearestSeconds ? ` · ${countdown(nearestSeconds)}` : ""}`
        : `${anomalyCount} 项异常待核`;

  const shortLabel = pendingPlansCount > 0 ? `待确认 ${pendingPlansCount}` : `异常 ${anomalyCount}`;

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        aria-label={`顶栏待处理提醒：${total} 项需关注`}
        className={cn(
          "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-[color,background-color,border-color,transform] duration-150 active:scale-[0.98]",
          tone === "fail"
            ? "border-fail-border bg-fail-surface text-fail-fg hover:bg-fail-surface/80"
            : "border-warn-border bg-warn-surface text-warn-fg hover:bg-warn-surface/80",
        )}
      >
        {pendingPlansCount > 0 ? (
          <Clock aria-hidden className="size-3.5 flex-none" />
        ) : onlyRunFailures ? (
          <XCircle aria-hidden className="size-3.5 flex-none" />
        ) : (
          <AlertTriangle aria-hidden className="size-3.5 flex-none" />
        )}
        <span className="font-mono tabular-nums">{compact ? shortLabel : fullLabel}</span>
      </PopoverTrigger>

      <PopoverContent
        align="end"
        className="flex max-h-[min(520px,var(--available-height))] w-[min(392px,calc(100vw-1rem))] flex-col p-0"
      >
        <section aria-label="待处理与异常速查" className="flex min-h-0 flex-1 flex-col">
          <header className="flex flex-none items-center justify-between gap-2 border-b border-border-soft bg-inset px-3.5 py-2.5">
            <div className="flex items-center gap-1.5">
              <span className="text-xs font-semibold text-foreground">待处理与异常</span>
              <Badge tone={tone}>{total} 项需关注</Badge>
            </div>
            <RefreshButton
              label="重读"
              tip="刷新待确认计划与异常快照"
              refreshing={pending.isRefetching}
              onRefresh={() => refetchAll(pending)}
            />
          </header>

          <div className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
            {pendingPlansCount > 0 && (
              <div className="px-3.5 py-2.5">
                <div className="mb-1.5 flex items-center justify-between text-2xs text-faint">
                  <span>待确认计划（{pendingPlansCount}）</span>
                  <Link
                    to="/plans"
                    search={{ filter: "pending" }}
                    onClick={() => setOpen(false)}
                    className="font-medium text-foreground hover:underline"
                  >
                    全部计划
                  </Link>
                </div>
                {activePlans.length > 0 ? (
                  <ul className="space-y-1.5">
                    {activePlans.slice(0, 6).map((plan) => {
                      const left = secondsLeft(plan.deadline, now);
                      const planUrgent = left > 0 && left <= URGENT_SECONDS;
                      const unitLabel = unitMap.get(plan.position.unit_id)?.config.name ?? shortId(plan.position.unit_id, "U-");
                      if (peek.available) {
                        return (
                          <li key={plan.plan_id}>
                            <button
                              type="button"
                              onClick={() => {
                                setOpen(false);
                                peek.openPeek({ kind: "plan", id: plan.plan_id });
                              }}
                              className="flex w-full cursor-pointer flex-col gap-1 rounded-lg border border-border-soft bg-card px-2.5 py-2 text-left transition-colors hover:bg-accent/55"
                            >
                              <div className="flex items-center gap-1.5 text-xs">
                                <SidePill side={plan.side} />
                                <span className="font-medium text-foreground">
                                  <SecurityLabel security={plan.position.security} />
                                </span>
                                <span
                                  className={cn(
                                    "ml-auto font-mono text-2xs font-semibold tabular-nums",
                                    planUrgent ? "text-fail-fg" : "text-warn-fg",
                                  )}
                                >
                                  剩余 {countdown(left)}
                                </span>
                              </div>
                              <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                                <span className="inline-flex min-w-0 items-center gap-1.5 truncate">
                                  <EnvironmentPill environment={plan.environment} />
                                  <span className="truncate">{unitLabel}</span>
                                </span>
                                <span className="flex-none font-mono tabular-nums">
                                  {formatPrice(plan.limit_price, plan.position.security)} × {shares(plan.shares)} 股
                                </span>
                              </div>
                            </button>
                          </li>
                        );
                      }
                      return (
                        <li key={plan.plan_id}>
                          <Link
                            to="/plans/$planId"
                            params={{ planId: plan.plan_id }}
                            onClick={() => setOpen(false)}
                            className="flex flex-col gap-1 rounded-lg border border-border-soft bg-card px-2.5 py-2 transition-colors hover:bg-accent/55"
                          >
                            <div className="flex items-center gap-1.5 text-xs">
                              <SidePill side={plan.side} />
                              <span className="font-medium text-foreground">
                                <SecurityLabel security={plan.position.security} />
                              </span>
                              <span
                                className={cn(
                                  "ml-auto font-mono text-2xs font-semibold tabular-nums",
                                  planUrgent ? "text-fail-fg" : "text-warn-fg",
                                )}
                              >
                                剩余 {countdown(left)}
                              </span>
                            </div>
                          </Link>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <Link
                    to="/plans"
                    search={{ filter: "pending" }}
                    onClick={() => setOpen(false)}
                    className="inline-flex items-center gap-1 text-xs font-medium text-foreground hover:underline"
                  >
                    前往核对 {pendingPlansCount} 项待确认计划
                    <ArrowUpRight className="size-3" />
                  </Link>
                )}
              </div>
            )}

            {unknownCount + evidenceCount > 0 && (
              <div className="px-3.5 py-2.5">
                <div className="mb-1.5 flex items-center justify-between text-2xs text-faint">
                  <span>待核对原单（{unknownCount + evidenceCount}）</span>
                  <Link
                    to="/execution"
                    search={{ filter: unknownCount > 0 ? "open" : "needs_evidence" }}
                    onClick={() => setOpen(false)}
                    className="font-medium text-foreground hover:underline"
                  >
                    原单与核对
                  </Link>
                </div>
                {unknownOrders.length + evidenceOrders.length > 0 ? (
                  <ul className="space-y-1.5">
                    {[...unknownOrders, ...evidenceOrders].slice(0, 6).map((order) => {
                      const isUnknown = Boolean(order.actions?.is_unknown ?? order.send_state === "possibly_sent");
                      if (peek.available) {
                        return (
                          <li key={order.order_id}>
                            <button
                              type="button"
                              onClick={() => {
                                setOpen(false);
                                peek.openPeek({ kind: "order", id: order.order_id });
                              }}
                              className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg border border-border-soft bg-card px-2.5 py-2 text-left text-xs transition-colors hover:bg-accent/55"
                            >
                              <span className="inline-flex min-w-0 items-center gap-1.5">
                                <EnvironmentPill environment={order.environment} />
                                <span className="font-mono font-semibold text-foreground">
                                  {shortId(order.order_id, "O-")}
                                </span>
                              </span>
                              <Badge tone="warn">{isUnknown ? "结果未知" : "需补证据"}</Badge>
                            </button>
                          </li>
                        );
                      }
                      return (
                        <li key={order.order_id}>
                          <Link
                            to="/execution/orders/$orderId"
                            params={{ orderId: order.order_id }}
                            onClick={() => setOpen(false)}
                            className="flex items-center justify-between gap-2 rounded-lg border border-border-soft bg-card px-2.5 py-2 text-xs transition-colors hover:bg-accent/55"
                          >
                            <span className="font-mono font-semibold text-foreground">
                              {shortId(order.order_id, "O-")}
                            </span>
                            <Badge tone="warn">{isUnknown ? "结果未知" : "需补证据"}</Badge>
                          </Link>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <Link
                    to="/execution"
                    search={{ filter: unknownCount > 0 ? "open" : "needs_evidence" }}
                    onClick={() => setOpen(false)}
                    className="inline-flex items-center gap-1 text-xs font-medium text-foreground hover:underline"
                  >
                    前往核对 {unknownCount + evidenceCount} 笔异常原单
                    <ArrowUpRight className="size-3" />
                  </Link>
                )}
              </div>
            )}

            {failedRunCount > 0 && (
              <div className="px-3.5 py-2.5">
                <div className="mb-1.5 flex items-center justify-between text-2xs text-faint">
                  <span>今日异常轮次（{failedRunCount}）</span>
                  <Link
                    to="/workflows"
                    onClick={() => setOpen(false)}
                    className="font-medium text-foreground hover:underline"
                  >
                    工作流列表
                  </Link>
                </div>
                {failedRuns.length > 0 ? (
                  <ul className="space-y-1.5">
                    {failedRuns.slice(0, 6).map((run) => {
                      const wfLabel = wfMap.get(run.workflow_id)?.name ?? shortId(run.workflow_id, "W-");
                      return (
                        <li key={run.run_id}>
                          <Link
                            to="/workflows/$workflowId/runs/$runId"
                            params={{ workflowId: run.workflow_id, runId: run.run_id }}
                            onClick={() => setOpen(false)}
                            className="flex items-center justify-between gap-2 rounded-lg border border-border-soft bg-card px-2.5 py-2 text-xs transition-colors hover:bg-accent/55"
                          >
                            <span className="min-w-0 truncate">
                              <span className="font-medium text-foreground">{wfLabel}</span>
                              <span className="ml-1.5 font-mono text-2xs text-faint">
                                {shortId(run.run_id, "#")} · {beijingTime(run.started_at)}
                              </span>
                            </span>
                            <Badge tone="fail">轮次{RUN_STATUS[run.status][0]}</Badge>
                          </Link>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <Link
                    to="/workflows"
                    onClick={() => setOpen(false)}
                    className="inline-flex items-center gap-1 text-xs font-medium text-foreground hover:underline"
                  >
                    前往工作流查看 {failedRunCount} 次异常轮次
                    <ArrowUpRight className="size-3" />
                  </Link>
                )}
              </div>
            )}
          </div>

          <footer className="flex flex-none flex-wrap items-center justify-between gap-2 border-t border-border-soft bg-inset px-3.5 py-2 text-2xs text-faint">
            <span>点击计划或原单可在速览抽屉原位处理</span>
            <div className="flex items-center gap-2.5">
              <Link
                to="/plans"
                onClick={() => setOpen(false)}
                className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
              >
                交易计划
                <ArrowUpRight className="size-3" />
              </Link>
              <Link
                to="/execution"
                search={{ filter: "open" }}
                onClick={() => setOpen(false)}
                className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
              >
                在途原单
                <ArrowUpRight className="size-3" />
              </Link>
            </div>
          </footer>
        </section>
      </PopoverContent>
    </Popover>
  );
}

function SystemPulse({
  status,
  route,
  compact = false,
}: {
  status: UseQueryResult<ServiceStatus[], ApiError>;
  route: Route;
  compact?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const live = useLive();

  const runtimeServices = (status.data ?? []).filter((s) => s.service !== "calendar");
  const attention = runtimeServices.filter(isAttentionService);
  const failedCount = attention.filter((s) => s.state === "failed").length;
  const readFailed = Boolean(status.error && !status.data);

  const pillTone: Tone = readFailed
    ? "warn"
    : failedCount > 0
      ? "fail"
      : attention.length > 0
        ? "warn"
        : !live.connected && status.data
          ? "mute"
          : "ok";

  const pillLabel = readFailed
    ? "状态读取失败"
    : failedCount > 0
      ? `${attention.length} 项运行异常`
      : attention.length > 0
        ? `${attention.length} 项运行受限`
        : live.connected
          ? "实时 · 运行正常"
          : "运行正常 · 轮询同步";

  const shortLabel = readFailed
    ? "读取失败"
    : attention.length > 0
      ? `${attention.length} 项受限`
      : live.connected
        ? "正常"
        : "轮询";

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        aria-label={`系统运行状态：${pillLabel}`}
        className={cn(
          "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2 text-2xs font-medium transition-[color,background-color,border-color,transform] duration-150 active:scale-[0.98]",
          pillTone === "fail"
            ? "border border-fail-border bg-fail-surface text-fail-fg hover:bg-fail-surface/80"
            : pillTone === "warn"
              ? "border border-warn-border bg-warn-surface text-warn-fg hover:bg-warn-surface/80"
              : pillTone === "mute"
                ? "text-muted-foreground hover:bg-accent/70 hover:text-foreground"
                : "text-muted-foreground hover:bg-accent/70 hover:text-foreground",
        )}
      >
        {pillTone === "ok" ? (
          <Activity aria-hidden className="size-3.5 flex-none text-muted-foreground" />
        ) : pillTone === "mute" ? (
          <WifiOff aria-hidden className="size-3.5 flex-none text-faint" />
        ) : (
          <StatusDot tone={pillTone} />
        )}
        <span>{compact ? shortLabel : pillLabel}</span>
        {status.error && status.data && <AlertTriangle aria-hidden className="size-3 text-warn-fg" />}
      </PopoverTrigger>

      <PopoverContent align="end" className="flex max-h-[min(520px,var(--available-height))] w-[min(368px,calc(100vw-1rem))] flex-col p-0">
        <section aria-label="运行状态与实时连接诊断" className="flex min-h-0 flex-1 flex-col">
          <header className="flex flex-none items-center justify-between gap-2 border-b border-border-soft bg-inset px-3.5 py-2.5">
            <div className="flex items-center gap-1.5">
              <Activity aria-hidden className="size-3.5 text-muted-foreground" />
              <span className="text-xs font-semibold text-foreground">运行诊断</span>
              {runtimeServices.length > 0 && (
                <Badge tone={failedCount > 0 ? "fail" : attention.length > 0 ? "warn" : "ok"}>
                  {attention.length > 0 ? `${attention.length} 项需关注` : "全部就绪"}
                </Badge>
              )}
            </div>
            <RefreshButton
              label="重读"
              tip="重新读取本机状态快照"
              refreshing={status.isRefetching}
              onRefresh={() => refetchAll(status)}
            />
          </header>

          <div className="flex flex-none items-center justify-between gap-2 border-b border-border-soft bg-card px-3.5 py-2 text-2xs">
            <div className="flex min-w-0 items-center gap-1.5">
              {live.connected ? (
                <Radio aria-hidden className="size-3.5 flex-none text-info-fg" />
              ) : (
                <WifiOff aria-hidden className="size-3.5 flex-none text-muted-foreground" />
              )}
              <span className="truncate text-body">
                {live.connected ? "实时事件流已连接（变更即时推送）" : "事件流未建连（5 秒兜底轮询同步中）"}
              </span>
            </div>
            {!live.connected && (
              <Button
                size="sm"
                variant="secondary"
                className="h-6 px-2"
                onClick={() => {
                  live.reconnect();
                  void status.refetch();
                }}
              >
                立即重连
              </Button>
            )}
          </div>

          {readFailed ? (
            <div className="flex flex-col gap-2.5 px-3.5 py-3.5">
              <p className="text-xs leading-relaxed text-body">{status.error?.problem.message}</p>
              <div className="flex items-center justify-between">
                <Button size="sm" variant="secondary" onClick={() => void status.refetch()}>
                  重试读取
                </Button>
              </div>
            </div>
          ) : (
            <ul className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto px-3.5 py-1">
              {runtimeServices.map((s) => {
                const { pluginBadge, externalBadge } = describeCapabilityService(s);
                const [label, tone] = externalBadge;
                const target = serviceTargetLink(s.service);
                const onTarget = route === target.route;
                return (
                  <li key={s.service} className="flex flex-col gap-1 py-2.5">
                    <div className="flex items-center gap-2">
                      <StatusDot tone={tone} ring={tone === "fail" || tone === "warn"} />
                      <span className="text-xs font-medium text-foreground">{SERVICE[s.service]}</span>
                      <div className="ml-auto flex items-center gap-1">
                        {pluginBadge && <Badge tone={pluginBadge[1]}>{pluginBadge[0]}</Badge>}
                        <Badge tone={tone}>
                          {label}
                        </Badge>
                      </div>
                    </div>
                    <p
                      className={cn(
                        "pl-3.5 text-2xs leading-relaxed break-words",
                        tone === "fail" ? "text-fail-fg" : tone === "warn" ? "text-body" : "text-faint",
                      )}
                    >
                      {s.reason ?? serviceFallbackReason(s)}
                    </p>
                    <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 pl-3.5 text-2xs text-faint">
                      <span className="font-mono">
                        {s.checked_at ? `最近观测 ${beijingDateTime(s.checked_at)}` : "尚未产生外部读取"}
                      </span>
                      {!onTarget && (
                        <Link
                          to={target.to}
                          onClick={() => setOpen(false)}
                          className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
                        >
                          {target.label}
                          <ArrowUpRight className="size-3" />
                        </Link>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}

          {status.error && status.data && (
            <Banner tone="warn" variant="strip" icon={false} className="border-t border-b-0 px-3.5 py-2">
              状态同步失败（{status.error.problem.message}），当前展示上次结果。
            </Banner>
          )}

          <footer className="flex flex-none flex-wrap items-center justify-between gap-2 border-t border-border-soft bg-inset px-3.5 py-2 text-2xs text-faint">
            <span>能力状态依据最近一次实际读取或核验更新</span>
            {route !== "plugins" && (
              <Link
                to="/plugins"
                onClick={() => setOpen(false)}
                className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
              >
                前往设置
                <ArrowUpRight className="size-3" />
              </Link>
            )}
          </footer>
        </section>
      </PopoverContent>
    </Popover>
  );
}
