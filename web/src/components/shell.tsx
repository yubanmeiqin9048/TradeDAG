/**
 * 应用外壳：左侧导航、顶栏（页名、交易时段、服务状态浮层、北京时间）。
 */
import {
  AlertTriangle,
  ArrowUpRight,
  Inbox,
  Layers,
  ListChecks,
  Puzzle,
  RefreshCw,
  ShieldCheck,
  Sigma,
  SlidersHorizontal,
  TrendingUp,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import { useState, type ReactNode } from "react";

import { api, type ServiceStatus } from "@/api/workbench";
import { ThemeSwitch } from "@/components/theme-switch";
import { Badge } from "@/components/ui/badge";
import { ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Separator } from "@/components/ui/separator";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction, type Action } from "@/hooks/use-command";
import { useNow } from "@/hooks/use-now";
import { usePoll, type Poll } from "@/hooks/use-poll";
import type { Route } from "@/hooks/use-route";
import { useWorkbenchStatus } from "@/hooks/use-status";
import { useTheme } from "@/hooks/use-theme";
import { beijingDateTime, beijingSeconds, beijingTime } from "@/lib/format";
import { SERVICE, session, type Tone } from "@/lib/labels";
import { describeCapabilityService } from "@/lib/plugins";
import { cn } from "@/lib/utils";

export const NAV: { id: Route; label: string; icon: LucideIcon }[] = [
  { id: "pending", label: "待处理", icon: Inbox },
  { id: "workflows", label: "工作流", icon: Workflow },
  { id: "formulas", label: "公式库", icon: Sigma },
  { id: "units", label: "交易单元", icon: Layers },
  { id: "execution", label: "执行与核对", icon: ListChecks },
  { id: "plugins", label: "插件", icon: Puzzle },
  { id: "system", label: "系统", icon: SlidersHorizontal },
];

const DATE = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "long",
  day: "numeric",
  weekday: "short",
});

const TONE_DOT: Record<Tone, string> = {
  live: "bg-info ring-3 ring-info/15",
  ok: "bg-ok ring-3 ring-ok/15",
  warn: "bg-warn ring-3 ring-warn/15",
  fail: "bg-destructive ring-3 ring-destructive/20",
  mute: "bg-faint",
};

const isAttentionService = (s: ServiceStatus) => s.state === "limited" || s.state === "failed";

function serviceFallbackReason(service: ServiceStatus): string {
  if (service.state === "available" || service.state === "open") return "运行正常，无异常说明。";
  if (service.state === "idle") return "当前处于空闲状态，等待下一次调度或任务。";
  if (service.state === "closed") return "当前为非交易日，不触发交易时段调度。";
  if (service.state === "unknown") return "尚未获取到明确状态，可点击下方立即检查。";
  return "服务状态受限或异常，建议立即检查或前往系统设置排查。";
}

export function Shell({ route, children }: { route: Route; children: ReactNode }) {
  const now = useNow();
  const theme = useTheme();
  const status = useWorkbenchStatus();
  const pending = usePoll((signal) => api.plans({ status: "pending", limit: 1 }, signal), [], {
    topics: ["plans"],
  });
  const refreshStatus = useAction(api.refreshStatus);

  const handleRefreshStatus = async () => {
    const next = await refreshStatus.run();
    if (!next) return;
    const issues = next.filter(isAttentionService).length;
    if (issues > 0) {
      toast.warn("服务状态已更新", `发现 ${issues} 项服务受限或异常`);
    } else {
      toast.success("服务状态检查完成", `已核验 ${next.length} 项服务`);
    }
    status.refresh();
  };

  const calendar = status.data?.find((s) => s.service === "calendar");
  const tradeDay = calendar?.state === "open" ? true : calendar?.state === "closed" ? false : undefined;
  const [sessionLabel, sessionTone] = session(beijingSeconds(new Date(now)), tradeDay);
  const title = NAV.find((n) => n.id === route)?.label;

  return (
    <div className="flex h-full min-w-[1180px]">
      <aside className="flex w-[216px] flex-none flex-col border-r bg-sidebar px-3 pt-[18px] pb-3.5">
        <div className="flex items-center gap-2.5 px-1.5">
          <div className="grid size-[30px] place-items-center rounded-lg border border-primary/30 bg-primary/15 text-info">
            <TrendingUp className="size-4" />
          </div>
          <div>
            <b className="block text-[12.5px] leading-tight font-semibold">本机交易工作台</b>
            <span className="block text-2xs text-faint">A 股 · 盘中操作</span>
          </div>
        </div>
        <div className="mx-2 mt-6 mb-2 text-2xs font-semibold tracking-[.12em] text-faint">工作台</div>
        <nav className="flex flex-col gap-0.5">
          {NAV.map(({ id, label, icon: Icon }) => {
            const on = id === route;
            const count = id === "pending" ? pending.data?.total : undefined;
            return (
              <a
                key={id}
                href={`#/${id}`}
                aria-current={on ? "page" : undefined}
                className={cn(
                  "flex h-[34px] items-center gap-2.5 rounded-md px-2.5 text-xs text-sidebar-foreground transition-colors hover:bg-overlay/[.03] hover:text-foreground",
                  on && "bg-primary/12 font-medium text-foreground ring-1 ring-primary/20 ring-inset",
                )}
              >
                <Icon className={cn("size-[15px] text-muted-foreground", on && "text-info")} strokeWidth={1.7} />
                <span>{label}</span>
                {!!count && (
                  <span className="ml-auto grid h-[17px] min-w-[18px] place-items-center rounded-[5px] bg-warn/15 px-1.5 text-2xs font-semibold text-warn-fg">
                    {count}
                  </span>
                )}
              </a>
            );
          })}
        </nav>
        <div className="mx-2 mt-auto mb-1.5 text-2xs font-semibold tracking-[.12em] text-faint">外观</div>
        <ThemeSwitch value={theme.preference} onChange={theme.setPreference} className="mb-3" />
        <div className="rounded-lg border bg-sidebar-inset px-3 py-2.5">
          <div className="flex items-center gap-1.5 text-2xs font-medium text-body">
            <ShieldCheck className="size-3" />
            本机模式 · 数据不出本机
          </div>
          <p className="mt-1 text-xs leading-relaxed text-faint">计划只读，提交需人工确认。</p>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-[60px] flex-none items-center gap-4 border-b px-6">
          <div className="flex min-w-0 items-center gap-2.5">
            <h1 className="text-[17px] font-semibold">{title}</h1>
            <Badge tone={sessionTone} dot>
              {sessionLabel}
            </Badge>
            <Separator orientation="vertical" className="h-3.5" />
            <span className="text-2xs text-muted-foreground">{DATE.format(now)}</span>
          </div>
          <div className="ml-auto flex items-center whitespace-nowrap">
            <ServiceStatusStrip
              status={status}
              refreshStatus={refreshStatus}
              onRefreshStatus={handleRefreshStatus}
              route={route}
            />
            <Separator orientation="vertical" className="mx-3 h-4" />
            <span className="flex items-baseline gap-1.5">
              <span className="text-2xs text-faint">北京时间</span>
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

/** 顶栏服务状态栏：保持紧凑横向展示，点击任意项打开 Radix Popover 查看原因、检查时刻并支持立即检查。 */
function ServiceStatusStrip({
  status,
  refreshStatus,
  onRefreshStatus,
  route,
}: {
  status: Poll<ServiceStatus[]>;
  refreshStatus: Action<[], ServiceStatus[]>;
  onRefreshStatus: () => Promise<void>;
  route: Route;
}) {
  const [errorOpen, setErrorOpen] = useState(false);

  if (status.error && !status.data) {
    return (
      <Popover open={errorOpen} onOpenChange={setErrorOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            className="inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-2xs font-medium text-warn-fg transition-colors hover:bg-warn/10 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          >
            <AlertTriangle aria-hidden className="size-3.5" />
            <span>服务状态读取失败</span>
          </button>
        </PopoverTrigger>
        <PopoverContent align="end" className="w-80 p-0">
          <section aria-label="服务状态读取失败">
            <header className="flex items-center justify-between gap-2 border-b border-warn/25 bg-warn/8 px-3.5 py-2.5">
              <span className="flex items-center gap-1.5 text-xs font-semibold text-warn-fg">
                <AlertTriangle aria-hidden className="size-3.5" />
                服务状态读取失败
              </span>
              <Badge tone="warn">未知</Badge>
            </header>
            <div className="px-3.5 py-3 text-2xs leading-relaxed text-body">{status.error.problem.message}</div>
            <footer className="flex items-center justify-between gap-2 border-t border-border-soft bg-inset/50 px-3.5 py-2">
              <Button size="sm" variant="secondary" onClick={status.refresh}>
                <RefreshCw />
                重试读取
              </Button>
              {route !== "system" && (
                <a
                  href="#/system"
                  onClick={() => setErrorOpen(false)}
                  className="inline-flex items-center gap-1 text-2xs font-medium text-info hover:underline"
                >
                  前往系统设置
                  <ArrowUpRight className="size-3" />
                </a>
              )}
            </footer>
          </section>
        </PopoverContent>
      </Popover>
    );
  }

  return (
    <>
      {status.data?.map((service, i) => (
        <span key={service.service} className="flex items-center">
          {i > 0 && <Separator orientation="vertical" className="mx-1.5 h-3.5" />}
          <ServiceStatusPopoverItem
            service={service}
            pollError={status.error?.problem.message}
            refreshStatus={refreshStatus}
            onRefreshStatus={onRefreshStatus}
            route={route}
          />
        </span>
      ))}
      {status.error && status.data && (
        <Tip side="bottom" align="end" content={`自动轮询失败：${status.error.problem.message}（点击重试）`}>
          <button
            type="button"
            aria-label="服务状态轮询失败，点击重试"
            onClick={status.refresh}
            className="ml-1.5 grid size-6 place-items-center rounded-md text-warn-fg transition-colors hover:bg-warn/15"
          >
            <AlertTriangle className="size-3.5" />
          </button>
        </Tip>
      )}
    </>
  );
}

/** 单个顶栏服务状态项 + 交互详情浮层（替代原生 title 提示）。 */
function ServiceStatusPopoverItem({
  service: s,
  pollError,
  refreshStatus,
  onRefreshStatus,
  route,
}: {
  service: ServiceStatus;
  pollError: string | undefined;
  refreshStatus: Action<[], ServiceStatus[]>;
  onRefreshStatus: () => Promise<void>;
  route: Route;
}) {
  const [open, setOpen] = useState(false);
  const { isPluginCapability, pluginBadge, externalBadge } = describeCapabilityService(s);
  const [label, tone] = externalBadge;
  const displayName = SERVICE[s.service];
  const targetRoute: Route = isPluginCapability ? "plugins" : "system";
  const targetLabel = isPluginCapability ? "前往插件管理" : "前往系统设置";
  const currentRouteLabel = isPluginCapability ? "当前位于插件页" : "当前位于系统页";

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={`${displayName}：${label}`}
          className={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-2xs transition-colors hover:bg-overlay/[.04] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring data-[state=open]:bg-overlay/[.05]",
          )}
        >
          <i aria-hidden className={cn("size-1.5 flex-none rounded-full", TONE_DOT[tone])} />
          <span className="text-faint">{displayName}</span>
          <span
            className={cn(
              "font-medium text-body",
              tone === "warn" && "text-warn-fg",
              tone === "fail" && "text-fail-fg",
            )}
          >
            {label}
          </span>
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[336px] p-0">
        <section aria-label={`${displayName}服务状态详情`}>
          <header
            className={cn(
              "flex items-center justify-between gap-2 border-b px-3.5 py-2.5",
              tone === "fail"
                ? "border-destructive/25 bg-destructive/[.07]"
                : tone === "warn"
                  ? "border-warn/25 bg-warn/[.07]"
                  : "border-border-soft bg-inset/50",
            )}
          >
            <div className="flex min-w-0 items-baseline gap-2">
              <span className="text-xs font-semibold text-foreground">{displayName}</span>
              {displayName !== s.service && <span className="font-mono text-2xs text-faint">{s.service}</span>}
            </div>
            <Badge tone={tone} dot>
              {label}
            </Badge>
          </header>

          <div className="flex flex-col gap-2.5 px-3.5 py-3">
            {pluginBadge && (
              <div className="flex items-center justify-between gap-2 rounded-md border border-border-soft bg-inset/50 px-2.5 py-1.5 text-2xs">
                <span className="text-faint">插件状态</span>
                <Badge tone={pluginBadge[1]} dot>
                  {pluginBadge[0]}
                </Badge>
              </div>
            )}

            <div className="flex flex-col gap-1">
              <span className="text-2xs font-medium text-faint">
                {pluginBadge ? "外部可达与状态说明" : "状态说明"}
              </span>
              <p
                className={cn(
                  "text-xs leading-relaxed break-words",
                  tone === "fail" ? "text-fail-fg" : tone === "warn" ? "text-warn-fg" : "text-body",
                )}
              >
                {s.reason ?? serviceFallbackReason(s)}
              </p>
            </div>

            <div className="flex items-center justify-between gap-2 border-t border-border-soft pt-2 text-2xs">
              <span className="text-faint">最近检查</span>
              <span className="font-mono text-body">{s.checked_at ? beijingDateTime(s.checked_at) : "尚未检查"}</span>
            </div>

            {pollError && (
              <p className="rounded-md border border-warn/25 bg-warn/8 px-2.5 py-1.5 text-2xs text-warn-fg">
                轮询刷新失败（{pollError}），当前展示上次成功结果。
              </p>
            )}

            <ErrorBanner error={refreshStatus.error} />
          </div>

          <footer className="flex items-center justify-between gap-2 border-t border-border-soft bg-inset/50 px-3.5 py-2">
            <Button size="sm" variant="secondary" disabled={refreshStatus.pending} onClick={onRefreshStatus}>
              <RefreshCw className={refreshStatus.pending ? "animate-spin" : undefined} />
              {refreshStatus.pending ? "检查中…" : refreshStatus.error ? "重试" : "立即检查"}
            </Button>
            {route !== targetRoute ? (
              <a
                href={`#/${targetRoute}`}
                onClick={() => setOpen(false)}
                className="inline-flex items-center gap-1 text-2xs font-medium text-info hover:underline"
              >
                {targetLabel}
                <ArrowUpRight className="size-3" />
              </a>
            ) : (
              <span className="text-2xs text-faint">{currentRouteLabel}</span>
            )}
          </footer>
        </section>
      </PopoverContent>
    </Popover>
  );
}
