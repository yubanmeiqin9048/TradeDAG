/**
 * 今日盯盘工作区（首屏主战场）：
 * - 顶部常驻「盘前与运行就绪护栏条」（终端接入会话 / 账户核对基准 / 触发入口与提交授权）；
 * - 同屏三视图无缝切换：「待我处理」（秒级确认队列）、「在途委托」（当日跟踪中与结果未知委托原位查单/撤单）、「今日轮次」（触发与节点计算漏斗），
 *   让操作者在盘前自检与竞价/盘中盯盘时段无需离开此工作区。
 */
import { Activity, ArrowUpRight, ClipboardList, Inbox } from "lucide-react";
import { useEffect, useState } from "react";

import { api } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { useNow } from "@/hooks/use-now";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, routeHref, type DeskTab } from "@/hooks/use-route";
import { useWorkbenchStatus } from "@/hooks/use-status";
import { secondsLeft } from "@/lib/format";
import { cn } from "@/lib/utils";

import { ReadinessBar } from "./desk/readiness-bar";
import { DeskRunsPanel } from "./desk/runs-panel";
import { ExecutionPage } from "./execution";
import { PendingPage } from "./pending";
import { beijingDay, planMode } from "./pending/helpers";

const DESK_OVERVIEW_TOPICS = { topics: ["plans", "orders", "runs", "account", "workflows"] } as const;
const ORDER_SUMMARY_TOPICS = { topics: ["orders"] } as const;

export function DeskPage({
  tab = "queue",
  planId,
  orderId,
  runId,
}: {
  tab?: DeskTab;
  planId?: string;
  orderId?: string;
  runId?: string;
}) {
  const now = useNow();
  const [activeTab, setActiveTab] = useState<DeskTab>(tab);
  useEffect(() => {
    setActiveTab(tab);
  }, [tab]);

  const overview = usePoll((s) => api.pending(s), [], DESK_OVERVIEW_TOPICS);
  const orderSummary = usePoll((s) => api.orderSummary(s), [], ORDER_SUMMARY_TOPICS);
  const status = useWorkbenchStatus();

  const data = overview.data;
  const todayKey = beijingDay(new Date(now).toISOString());

  const activePlansCount =
    (data?.pending_plans ?? []).filter((p) => planMode(p, now) !== "invalid").length +
    (data?.authorized_plans ?? []).filter((p) => planMode(p, now) !== "invalid").length;
  const failedTodayRunsCount = [...(data?.failed_runs ?? []), ...(data?.timed_out_runs ?? [])].filter(
    (r) => beijingDay(r.started_at) === todayKey,
  ).length;
  const actionCount =
    activePlansCount +
    (data?.unknown_orders.length ?? 0) +
    (data?.evidence_orders.length ?? 0) +
    failedTodayRunsCount;

  const nearestSeconds = data?.pending_plans[0] ? secondsLeft(data.pending_plans[0].deadline, now) : undefined;
  const hasUrgentPlan = nearestSeconds !== undefined && nearestSeconds > 0;

  const trackingCount = orderSummary.data?.tracking;
  const possiblySentCount = orderSummary.data?.possibly_sent ?? 0;

  const recentTodayRunsCount = (data?.recent_runs ?? []).filter((r) => beijingDay(r.started_at) === todayKey).length;

  const switchTab = (next: DeskTab) => {
    navigateHash(routeHref.desk(next), () => setActiveTab(next));
  };

  const refreshDeskContext = () => {
    void overview.refresh();
    void status.refresh();
    void orderSummary.refresh();
  };

  return (
    <div className="flex h-full min-h-[560px] flex-col gap-3 overflow-hidden px-5 py-3.5">
      <ReadinessBar overview={overview} status={status} onChanged={refreshDeskContext} />

      <div
        role="toolbar"
        aria-label="盯盘台视图切换"
        className="flex flex-none flex-wrap items-center justify-between gap-2"
      >
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            aria-pressed={activeTab === "queue"}
            onClick={() => switchTab("queue")}
            className={cn(
              "inline-flex h-8 items-center gap-1.5 rounded-md border px-3 text-xs font-medium transition-[color,background-color,border-color,transform] duration-100 active:scale-[0.98]",
              activeTab === "queue"
                ? "border-primary/45 bg-primary/10 text-foreground ring-1 ring-primary/20"
                : "border-border bg-card text-muted-foreground hover:text-foreground",
            )}
          >
            <Inbox className={cn("size-3.5", activeTab === "queue" ? "text-info" : "text-faint")} />
            <span>待我处理</span>
            <span
              className={cn(
                "rounded px-1.5 py-px font-mono text-2xs font-semibold",
                hasUrgentPlan
                  ? "bg-warn/15 text-warn-fg"
                  : actionCount > 0
                    ? "bg-primary/12 text-info"
                    : "bg-overlay/[.06] text-muted-foreground",
              )}
            >
              {data ? actionCount : "—"}
            </span>
          </button>

          <button
            type="button"
            aria-pressed={activeTab === "orders"}
            onClick={() => switchTab("orders")}
            className={cn(
              "inline-flex h-8 items-center gap-1.5 rounded-md border px-3 text-xs font-medium transition-[color,background-color,border-color,transform] duration-100 active:scale-[0.98]",
              activeTab === "orders"
                ? "border-primary/45 bg-primary/10 text-foreground ring-1 ring-primary/20"
                : "border-border bg-card text-muted-foreground hover:text-foreground",
            )}
          >
            <ClipboardList className={cn("size-3.5", activeTab === "orders" ? "text-info" : "text-faint")} />
            <span>在途与委托跟踪</span>
            <span className="rounded bg-overlay/[.06] px-1.5 py-px font-mono text-2xs text-muted-foreground">
              {trackingCount ?? "—"}
            </span>
            {possiblySentCount > 0 && <Badge tone="warn">{possiblySentCount} 未知</Badge>}
          </button>

          <button
            type="button"
            aria-pressed={activeTab === "runs"}
            onClick={() => switchTab("runs")}
            className={cn(
              "inline-flex h-8 items-center gap-1.5 rounded-md border px-3 text-xs font-medium transition-[color,background-color,border-color,transform] duration-100 active:scale-[0.98]",
              activeTab === "runs"
                ? "border-primary/45 bg-primary/10 text-foreground ring-1 ring-primary/20"
                : "border-border bg-card text-muted-foreground hover:text-foreground",
            )}
          >
            <Activity className={cn("size-3.5", activeTab === "runs" ? "text-info" : "text-faint")} />
            <span>今日轮次动态</span>
            {data && (
              <span className="rounded bg-overlay/[.06] px-1.5 py-px font-mono text-2xs text-muted-foreground">
                {recentTodayRunsCount}
              </span>
            )}
            {failedTodayRunsCount > 0 && <Badge tone="fail">{failedTodayRunsCount} 异常</Badge>}
          </button>
        </div>

        {activeTab === "orders" && (
          <a
            href={routeHref.ledger("orders")}
            className="inline-flex h-7 items-center gap-1 rounded-md border border-border-soft bg-card px-2.5 text-2xs font-medium text-muted-foreground transition-colors hover:border-border hover:text-foreground"
          >
            前往资产与账本查看全量历史对账
            <ArrowUpRight className="size-3" />
          </a>
        )}
      </div>

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        {activeTab === "orders" ? (
          <ExecutionPage
            orderId={orderId}
            embedded
            defaultFilter={orderId ? "all" : "tracking"}
            baseHref={routeHref.desk("orders")}
          />
        ) : activeTab === "runs" ? (
          <DeskRunsPanel
            runId={runId}
            workflows={data?.workflows ?? []}
            seedRuns={data?.recent_runs ?? []}
          />
        ) : (
          <PendingPage key={planId} planId={planId} embedded externalOverview={overview} />
        )}
      </div>
    </div>
  );
}
