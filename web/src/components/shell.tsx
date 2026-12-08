/**
 * 应用外壳：
 * - 左侧可折叠导航栏（支持展开态与 56px 纯图标轨，适配「左工作台 + 右券商终端」半屏并排盯盘）；
 * - 6 项一级导航（插件接入、终端会话与数据备份统一收归「插件与系统」）；
 * - 顶栏收口全站唯一的「运行与实时连接诊断」胶囊（融合 SSE 实时连接态与被动观测服务状态，移除重复的日历项与伪探测按钮）。
 */
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  Inbox,
  Layers,
  ListChecks,
  Monitor,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Puzzle,
  Radio,
  Sigma,
  Sun,
  TrendingUp,
  WifiOff,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import { useState, type ReactNode } from "react";

import { api, type ServiceStatus } from "@/api/resources";
import { ThemeSwitch } from "@/components/theme-switch";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Separator } from "@/components/ui/separator";
import { Tip } from "@/components/ui/tooltip";
import { useLive } from "@/hooks/use-live";
import { useMediaQuery } from "@/hooks/use-media-query";
import { useNow } from "@/hooks/use-now";
import { usePoll, type Poll } from "@/hooks/use-poll";
import type { Route } from "@/hooks/use-route";
import { useWorkbenchStatus } from "@/hooks/use-status";
import { useTheme } from "@/hooks/use-theme";
import { beijingDateTime, beijingSeconds, beijingTime } from "@/lib/format";
import { SERVICE, TONE_RING_DOT, session, type Tone } from "@/lib/labels";
import { describeCapabilityService } from "@/lib/plugins";
import type { ThemePreference } from "@/lib/theme";
import { cn } from "@/lib/utils";

export const NAV: { id: Route; label: string; icon: LucideIcon }[] = [
  { id: "pending", label: "待处理", icon: Inbox },
  { id: "workflows", label: "工作流", icon: Workflow },
  { id: "formulas", label: "公式库", icon: Sigma },
  { id: "units", label: "交易单元", icon: Layers },
  { id: "execution", label: "执行与核对", icon: ListChecks },
  { id: "plugins", label: "插件与系统", icon: Puzzle },
];

const SIDEBAR_STORAGE_KEY = "workbench.sidebar.collapsed";

const DATE = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "long",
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

function serviceTargetLink(service: ServiceStatus["service"]): { route: Route; href: string; label: string } {
  if (service === "sources" || service === "market" || service === "terminal") {
    return { route: "plugins", href: "#/plugins", label: "前往插件与接入" };
  }
  if (service === "reconciliation") {
    return { route: "units", href: "#/units", label: "前往账户核对" };
  }
  return { route: "workflows", href: "#/workflows", label: "前往工作流" };
}

function readStoredCollapsed(): boolean | null {
  try {
    const raw = localStorage.getItem(SIDEBAR_STORAGE_KEY);
    if (raw === "1") return true;
    if (raw === "0") return false;
  } catch {
    // 忽略存储受限环境
  }
  return null;
}

export function Shell({ route, children }: { route: Route; children: ReactNode }) {
  const now = useNow();
  const theme = useTheme();
  const status = useWorkbenchStatus();
  const narrow = useMediaQuery("(max-width: 1080px)");
  const [manualCollapsed, setManualCollapsed] = useState<boolean | null>(readStoredCollapsed);
  const collapsed = manualCollapsed ?? narrow;

  const toggleSidebar = () => {
    const next = !collapsed;
    setManualCollapsed(next);
    try {
      localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? "1" : "0");
    } catch {
      // 忽略存储受限环境
    }
  };

  const pending = usePoll((signal) => api.plans({ status: "pending", limit: 1 }, signal), [], {
    topics: ["plans"],
  });

  const calendar = status.data?.find((s) => s.service === "calendar");
  const tradeDay = calendar?.state === "open" ? true : calendar?.state === "closed" ? false : undefined;
  const [sessionLabel, sessionTone] = session(beijingSeconds(new Date(now)), tradeDay);
  const title = NAV.find((n) => n.id === route)?.label;
  const ThemeIcon = THEME_ICON[theme.preference];

  return (
    <div className="flex h-full min-w-0">
      <aside
        aria-label="主导航侧栏"
        data-collapsed={collapsed ? "true" : undefined}
        className={cn(
          "flex flex-none flex-col border-r bg-sidebar py-3.5 transition-[width,padding] duration-150",
          collapsed ? "w-[56px] items-center px-2" : "w-[204px] px-3",
        )}
      >
        <div
          className={cn(
            "flex w-full items-center",
            collapsed ? "flex-col gap-2" : "justify-between gap-2 px-1",
          )}
        >
          <div className="flex min-w-0 items-center gap-2">
            <div className="grid size-[30px] flex-none place-items-center rounded-lg border border-primary/30 bg-primary/15 text-info">
              <TrendingUp className="size-4" />
            </div>
            {!collapsed && (
              <div className="min-w-0">
                <b className="block truncate text-[12.5px] leading-tight font-semibold">本机交易工作台</b>
                <span className="block truncate text-2xs text-faint">A 股 · 单账户</span>
              </div>
            )}
          </div>
          <Tip side="right" content={collapsed ? "展开导航侧栏" : "收起侧栏（适配半屏并排）"}>
            <Button
              size="icon"
              variant="ghost"
              aria-label={collapsed ? "展开导航侧栏" : "收起导航侧栏"}
              onClick={toggleSidebar}
              className="size-7 flex-none border-transparent text-faint hover:border-border hover:text-foreground"
            >
              {collapsed ? <PanelLeftOpen className="size-3.5" /> : <PanelLeftClose className="size-3.5" />}
            </Button>
          </Tip>
        </div>

        <nav
          aria-label="工作台导航"
          className={cn("mt-5 flex w-full flex-col gap-1", collapsed && "items-center")}
        >
          {NAV.map(({ id, label, icon: Icon }) => {
            const on = id === route;
            const count = id === "pending" ? pending.data?.total : undefined;
            const link = (
              <a
                key={id}
                href={`#/${id}`}
                aria-current={on ? "page" : undefined}
                aria-label={collapsed ? (count ? `${label}（${count}）` : label) : undefined}
                className={cn(
                  "relative flex h-[34px] items-center rounded-md text-xs text-sidebar-foreground transition-[color,background-color,transform] duration-100 hover:bg-overlay/[.04] hover:text-foreground active:scale-[0.98]",
                  collapsed ? "size-9 justify-center px-0" : "gap-2.5 px-2.5",
                  on && "bg-primary/12 font-medium text-foreground ring-1 ring-primary/20 ring-inset",
                )}
              >
                <Icon className={cn("size-[15px] flex-none text-muted-foreground", on && "text-info")} strokeWidth={1.75} />
                {!collapsed && <span className="truncate">{label}</span>}
                {!!count && !collapsed && (
                  <span className="ml-auto grid h-[17px] min-w-[18px] place-items-center rounded-[5px] bg-warn/15 px-1.5 font-mono text-2xs font-semibold text-warn-fg">
                    {count}
                  </span>
                )}
                {!!count && collapsed && (
                  <span
                    aria-hidden
                    className="absolute top-1 right-1 grid h-3.5 min-w-3.5 place-items-center rounded-full bg-warn px-0.5 font-mono text-[10px] leading-none font-bold text-primary-foreground"
                  >
                    {count > 9 ? "9+" : count}
                  </span>
                )}
              </a>
            );
            return collapsed ? (
              <Tip key={id} side="right" content={count ? `${label}（${count} 项待确认）` : label}>
                {link}
              </Tip>
            ) : (
              link
            );
          })}
        </nav>

        <div className={cn("mt-auto w-full pt-3", collapsed && "flex flex-col items-center")}>
          {collapsed ? (
            <Tip
              side="right"
              content={`主题：${THEME_LABEL[theme.preference]}（点击切换）`}
            >
              <Button
                size="icon"
                variant="ghost"
                aria-label={`切换主题（当前${THEME_LABEL[theme.preference]}）`}
                onClick={() => {
                  const idx = THEME_CYCLE.indexOf(theme.preference);
                  theme.setPreference(THEME_CYCLE[(idx + 1) % THEME_CYCLE.length]);
                }}
                className="size-8 border-transparent"
              >
                <ThemeIcon className="size-3.5" />
              </Button>
            </Tip>
          ) : (
            <ThemeSwitch value={theme.preference} onChange={theme.setPreference} />
          )}
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-[54px] flex-none items-center gap-3 border-b bg-card/50 px-5">
          <div className="flex min-w-0 items-center gap-2.5">
            <h1 className="truncate text-[16px] font-semibold">{title}</h1>
            <Badge tone={sessionTone} dot>
              {sessionLabel}
            </Badge>
            <Separator orientation="vertical" className="hidden h-3.5 sm:block" />
            <span className="hidden truncate text-2xs text-muted-foreground md:inline">{DATE.format(now)}</span>
          </div>

          <div className="ml-auto flex flex-none items-center whitespace-nowrap">
            <SystemPulse status={status} route={route} />
            <Separator orientation="vertical" className="mx-3 h-4" />
            <span className="flex items-baseline gap-1.5">
              <span className="hidden text-2xs text-faint sm:inline">北京时间</span>
              <b className="font-mono text-[13.5px] font-semibold tracking-wide">
                {beijingTime(new Date(now).toISOString())}
              </b>
            </span>
          </div>
        </header>
        <main className="min-h-0 flex-1 overflow-auto">{children}</main>
      </div>
    </div>
  );
}

/**
 * 全站唯一的运行状态与实时连接胶囊：
 * - 正常时仅展示一颗安静的「实时 · 运行正常」胶囊，不在顶栏平铺 6 个服务标签；
 * - 剔除与左侧交易时段徽标重复的 `calendar` 项；
 * - 显性展示 SSE 实时事件流状态，支持断线一键重连，不再提供虚假的“主动探测 6 项服务”按钮。
 */
function SystemPulse({ status, route }: { status: Poll<ServiceStatus[]>; route: Route }) {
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

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={`系统运行状态：${pillLabel}`}
          className={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-2xs font-medium transition-[color,background-color,border-color,transform] duration-100 active:scale-[0.98]",
            pillTone === "fail" && "border-destructive/35 bg-destructive/10 text-fail-fg hover:bg-destructive/15",
            pillTone === "warn" && "border-warn/35 bg-warn/10 text-warn-fg hover:bg-warn/15",
            pillTone === "ok" && "border-border-soft bg-inset/70 text-body hover:border-border hover:bg-overlay/[.04]",
            pillTone === "mute" && "border-border bg-inset/60 text-muted-foreground hover:bg-overlay/[.04]",
          )}
        >
          <i aria-hidden className={cn("size-1.5 flex-none rounded-full", TONE_RING_DOT[pillTone])} />
          <span>{pillLabel}</span>
          {status.error && status.data && <AlertTriangle aria-hidden className="size-3 text-warn-fg" />}
        </button>
      </PopoverTrigger>

      <PopoverContent align="end" className="w-[368px] p-0">
        <section aria-label="运行状态与实时连接诊断">
          <header className="flex items-center justify-between gap-2 border-b border-border-soft bg-inset/50 px-3.5 py-2.5">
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
              refreshing={status.refreshing}
              onRefresh={() => status.reload()}
            />
          </header>

          {/* SSE 实时推送通道状态 */}
          <div className="flex items-center justify-between gap-2 border-b border-border-soft bg-card px-3.5 py-2 text-2xs">
            <div className="flex min-w-0 items-center gap-1.5">
              {live.connected ? (
                <Radio aria-hidden className="size-3.5 flex-none text-ok-fg" />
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
                  void status.refresh();
                }}
              >
                立即重连
              </Button>
            )}
          </div>

          {readFailed ? (
            <div className="flex flex-col gap-2.5 px-3.5 py-3.5">
              <p className="text-xs leading-relaxed text-warn-fg">{status.error?.problem.message}</p>
              <div className="flex items-center justify-between">
                <Button size="sm" variant="secondary" onClick={() => void status.refresh()}>
                  重试读取
                </Button>
              </div>
            </div>
          ) : (
            <ul className="max-h-[340px] divide-y divide-border-soft overflow-y-auto px-3.5 py-1">
              {runtimeServices.map((s) => {
                const { pluginBadge, externalBadge } = describeCapabilityService(s);
                const [label, tone] = externalBadge;
                const target = serviceTargetLink(s.service);
                const onTarget = route === target.route;
                return (
                  <li key={s.service} className="flex flex-col gap-1 py-2.5">
                    <div className="flex items-center gap-2">
                      <i aria-hidden className={cn("size-1.5 flex-none rounded-full", TONE_RING_DOT[tone])} />
                      <span className="text-xs font-medium text-foreground">{SERVICE[s.service]}</span>
                      <div className="ml-auto flex items-center gap-1">
                        {pluginBadge && <Badge tone={pluginBadge[1]}>{pluginBadge[0]}</Badge>}
                        <Badge tone={tone} dot>
                          {label}
                        </Badge>
                      </div>
                    </div>
                    <p
                      className={cn(
                        "pl-3.5 text-2xs leading-relaxed break-words",
                        tone === "fail" ? "text-fail-fg" : tone === "warn" ? "text-warn-fg" : "text-faint",
                      )}
                    >
                      {s.reason ?? serviceFallbackReason(s)}
                    </p>
                    <div className="flex items-center justify-between gap-2 pl-3.5 text-2xs text-faint">
                      <span className="font-mono">
                        {s.checked_at ? `最近观测 ${beijingDateTime(s.checked_at)}` : "尚未产生外部读取"}
                      </span>
                      {!onTarget && (
                        <a
                          href={target.href}
                          onClick={() => setOpen(false)}
                          className="inline-flex items-center gap-0.5 font-medium text-info hover:underline"
                        >
                          {target.label}
                          <ArrowUpRight className="size-3" />
                        </a>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}

          {status.error && status.data && (
            <div className="border-t border-warn/25 bg-warn/8 px-3.5 py-2 text-2xs text-warn-fg">
              状态同步失败（{status.error.problem.message}），当前展示上次结果。
            </div>
          )}

          <footer className="flex items-center justify-between border-t border-border-soft bg-inset/45 px-3.5 py-2 text-2xs text-faint">
            <span>能力状态依据最近一次实际读取或核验更新</span>
            {route !== "plugins" && (
              <a
                href="#/plugins"
                onClick={() => setOpen(false)}
                className="inline-flex items-center gap-0.5 font-medium text-info hover:underline"
              >
                插件与系统
                <ArrowUpRight className="size-3" />
              </a>
            )}
          </footer>
        </section>
      </PopoverContent>
    </Popover>
  );
}
