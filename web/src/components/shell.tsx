/**
 * 应用外壳：左侧导航、顶栏（页名、交易时段、服务状态、北京时间）。
 */
import {
  Inbox,
  Layers,
  ListChecks,
  ShieldCheck,
  Sigma,
  SlidersHorizontal,
  TrendingUp,
  Workflow,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";

import { api } from "@/api/workbench";
import { ThemeSwitch } from "@/components/theme-switch";
import { Badge } from "@/components/ui/badge";
import { useNow } from "@/hooks/use-now";
import { usePoll } from "@/hooks/use-poll";
import type { Route } from "@/hooks/use-route";
import { useTheme } from "@/hooks/use-theme";
import { beijingSeconds, beijingTime } from "@/lib/format";
import { SERVICE, SERVICE_STATE, session } from "@/lib/labels";
import { cn } from "@/lib/utils";

export const NAV: { id: Route; label: string; icon: LucideIcon }[] = [
  { id: "pending", label: "待处理", icon: Inbox },
  { id: "workflows", label: "工作流", icon: Workflow },
  { id: "formulas", label: "公式库", icon: Sigma },
  { id: "units", label: "交易单元", icon: Layers },
  { id: "execution", label: "执行与核对", icon: ListChecks },
  { id: "system", label: "系统", icon: SlidersHorizontal },
];

const DATE = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "long",
  day: "numeric",
  weekday: "short",
});

export function Shell({ route, children }: { route: Route; children: ReactNode }) {
  const now = useNow();
  const theme = useTheme();
  const status = usePoll((signal) => api.status(signal), []);
  const pending = usePoll((signal) => api.plans({ status: "pending", limit: 1 }, signal), [], {
    topics: ["plans"],
  });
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
          <p className="mt-1 text-2xs leading-relaxed text-faint">计划只读，提交需人工确认。</p>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-[60px] flex-none items-center gap-4 border-b px-6">
          <div className="flex min-w-0 items-center gap-2.5">
            <h1 className="text-[17px] font-semibold">{title}</h1>
            <Badge tone={sessionTone} dot>
              {sessionLabel}
            </Badge>
            <span className="border-l pl-2.5 text-2xs text-muted-foreground">{DATE.format(now)}</span>
          </div>
          <div className="ml-auto flex items-center whitespace-nowrap">
            {status.error && !status.data && <span className="pr-3 text-2xs text-warn-fg">服务状态读取失败</span>}
            {status.data?.map((s, i) => {
              const [label, tone] = SERVICE_STATE[s.state];
              return (
                <span
                  key={s.service}
                  title={s.reason ?? (s.checked_at ? `检查于 ${beijingTime(s.checked_at)}` : "尚未检查")}
                  className={cn("flex items-center gap-1.5 px-3", i > 0 && "border-l", i === 0 && "pl-0")}
                >
                  <i
                    aria-hidden
                    className={cn(
                      "size-1.5 rounded-full",
                      tone === "ok" && "bg-ok shadow-[0_0_0_3px_rgb(34_197_94/.09)]",
                      tone === "warn" && "bg-warn shadow-[0_0_0_3px_rgb(245_158_11/.11)]",
                      tone === "fail" && "bg-destructive shadow-[0_0_0_3px_rgb(220_38_38/.14)]",
                      tone === "mute" && "bg-faint",
                    )}
                  />
                  <span className="text-2xs text-faint">{SERVICE[s.service]}</span>
                  <span
                    className={cn(
                      "text-2xs font-medium text-body",
                      tone === "warn" && "text-warn",
                      tone === "fail" && "text-fail-fg",
                    )}
                  >
                    {label}
                  </span>
                </span>
              );
            })}
            <span className="ml-3 flex items-baseline gap-1.5 border-l pl-3.5">
              <span className="text-2xs text-faint">北京时间</span>
              <b className="text-[13.5px] font-semibold tracking-wide">{beijingTime(new Date(now).toISOString())}</b>
            </span>
          </div>
        </header>
        <main className="min-h-0 flex-1 overflow-auto">{children}</main>
      </div>
    </div>
  );
}
