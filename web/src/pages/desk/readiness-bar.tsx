/**
 * 今日盯盘 · 盘前就绪与运行护栏条 + 触发入口与提交授权快控抽屉：
 * - 将早盘开机必检三步（① 终端接入会话 → ② 账户核对基准 → ③ 触发入口与提交授权）浓缩在首屏顶栏；
 * - 支持原位一键「连接终端」、「刷新账户」以及在侧滑抽屉内逐入口/整图管理「提交授权」、启停与手动触发，
 *   彻底终结重启工作台后跨 3 个模块页折返开授权、查连接的操作断层。
 */
import {
  ArrowUpRight,
  CheckCircle2,
  Pause,
  Play,
  Plug,
  RefreshCw,
  ShieldCheck,
  ShieldOff,
  Workflow as WorkflowIcon,
  Zap,
} from "lucide-react";
import { useState } from "react";

import {
  api,
  type EntryOverview,
  type PendingOverview,
  type ServiceStatus,
  type Workflow,
} from "@/api/resources";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { RefreshButton } from "@/components/ui/refresh-button";
import {
  Sheet,
  SheetBody,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusDot } from "@/components/ui/status-dot";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction, useCommand } from "@/hooks/use-command";
import { usePoll, type Poll } from "@/hooks/use-poll";
import { routeHref } from "@/hooks/use-route";
import { beijingDateTime, beijingTime } from "@/lib/format";
import { SERVICE_STATE, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

function formatEntrySchedule(schedule: EntryOverview["schedule"]): string {
  switch (schedule.mode) {
    case "manual":
      return "仅手动";
    case "daily":
      return `交易日 ${schedule.at}`;
    case "interval":
      return `每 ${schedule.seconds} 秒 · ${schedule.windows.map((w) => `${w.start}–${w.end}`).join("、")}`;
  }
}

export function ReadinessBar({
  overview,
  status,
  onChanged,
}: {
  overview: Poll<PendingOverview>;
  status: Poll<ServiceStatus[]>;
  onChanged: () => void;
}) {
  const [authSheetOpen, setAuthSheetOpen] = useState(false);
  const connectTerminal = useAction(api.connectTerminal);
  const refreshAccount = useAction(api.refreshAccount);

  const services = status.data ?? [];
  const terminal = services.find((s) => s.service === "terminal");
  const reconciliation = services.find((s) => s.service === "reconciliation");

  const activeWorkflows = (overview.data?.workflows ?? []).filter((w) => !w.archived);
  const runningWorkflows = activeWorkflows.filter((w) => !w.paused);
  const authorizedRunningCount = runningWorkflows.filter((w) => w.authorized).length;
  const blockedUnitsCount = (overview.data?.units ?? []).filter((u) => !u.archived && u.blockers.length > 0).length;

  const terminalReady = terminal?.state === "available";
  const terminalPluginMissing = Boolean(terminal && terminal.plugin_state !== "available");
  const terminalTone: Tone = !terminal
    ? "mute"
    : terminalReady
      ? "ok"
      : terminal.state === "failed"
        ? "fail"
        : "warn";
  const terminalLabel = !terminal
    ? "读取中…"
    : terminalReady
      ? "已就绪"
      : SERVICE_STATE[terminal.state]?.[0] ?? "未连接";

  const reconReady = reconciliation?.state === "available" && blockedUnitsCount === 0;
  const reconTone: Tone = !reconciliation
    ? "mute"
    : reconciliation.state === "failed"
      ? "fail"
      : reconReady
        ? "ok"
        : "warn";
  const reconLabel = !reconciliation
    ? "读取中…"
    : blockedUnitsCount > 0
      ? `${blockedUnitsCount} 单元受阻`
      : reconciliation.state === "available"
        ? "基准有效"
        : reconciliation.state === "unknown"
          ? "待建基准"
          : SERVICE_STATE[reconciliation.state]?.[0] ?? "需核对";

  const wfKnown = Boolean(overview.data);
  const wfAllAuthorized =
    runningWorkflows.length > 0 && authorizedRunningCount === runningWorkflows.length;
  const wfTone: Tone = !wfKnown
    ? "mute"
    : activeWorkflows.length === 0 || runningWorkflows.length === 0
      ? "mute"
      : wfAllAuthorized
        ? "ok"
        : "warn";
  const wfSummary = !wfKnown
    ? "读取中…"
    : activeWorkflows.length === 0
      ? "尚无工作流"
      : runningWorkflows.length === 0
        ? `${activeWorkflows.length} 个均已暂停`
        : wfAllAuthorized
          ? `${runningWorkflows.length} 个调度中 · 已开授权`
          : `${runningWorkflows.length} 个调度中 · ${authorizedRunningCount}/${runningWorkflows.length} 全开提交授权`;

  const allGreen = terminalReady && reconReady && wfAllAuthorized;

  return (
    <>
      <section
        aria-label="盘前与运行就绪护栏"
        className={cn(
          "flex flex-none flex-col gap-2 rounded-lg border px-3.5 py-2 transition-colors",
          allGreen ? "border-border-soft bg-card/75" : "border-border bg-card",
        )}
      >
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
          <div className="flex items-center gap-1.5 text-2xs font-semibold text-muted-foreground">
            {allGreen ? (
              <CheckCircle2 aria-hidden className="size-3.5 text-ok-fg" />
            ) : (
              <Zap aria-hidden className="size-3.5 text-warn-fg" />
            )}
            <span>运行护栏</span>
          </div>

          {/* 1. 终端接入 */}
          <div className="flex items-center gap-2">
            <StatusDot tone={terminalTone} ring />
            <span className="text-2xs text-muted-foreground">终端会话</span>
            <Tip content={terminal?.reason ?? (terminalReady ? "交易终端连接与身份核验正常" : "需连接交易终端后方可报单")}>
              <span>
                <Badge tone={terminalTone}>{terminalLabel}</Badge>
              </span>
            </Tip>
            {!terminalReady && terminal && (
              terminalPluginMissing ? (
                <a
                  href={routeHref.system("plugins")}
                  className="inline-flex h-6 items-center gap-0.5 rounded-[5px] border border-border bg-secondary px-2 text-2xs font-medium text-body hover:bg-accent"
                >
                  配置插件
                  <ArrowUpRight className="size-3" />
                </a>
              ) : (
                <Button
                  size="sm"
                  variant="secondary"
                  className="h-6 px-2 text-2xs"
                  pending={connectTerminal.pending}
                  pendingText="连接中…"
                  onClick={async () => {
                    const res = await connectTerminal.run();
                    if (res) {
                      if (res.state === "available") {
                        toast.success("交易终端已连接", res.reason ?? "连接与账户身份核验通过");
                      } else {
                        const [stLabel] = SERVICE_STATE[res.state];
                        toast.warn(`终端状态：${stLabel}`, res.reason ?? undefined);
                      }
                      onChanged();
                    }
                  }}
                >
                  {!connectTerminal.pending && <Plug className="size-3" />}
                  连接终端
                </Button>
              )
            )}
          </div>

          <span aria-hidden className="hidden h-3.5 w-px bg-border-soft sm:inline-block" />

          {/* 2. 账户核对基准 */}
          <div className="flex items-center gap-2">
            <StatusDot tone={reconTone} ring />
            <span className="text-2xs text-muted-foreground">账户基准</span>
            <Tip
              content={
                reconciliation?.reason ??
                (reconciliation?.checked_at
                  ? `最近观测 ${beijingTime(reconciliation.checked_at)}`
                  : "从交易终端采集委托、成交与快照建立核对基准")
              }
            >
              <span>
                <Badge tone={reconTone}>{reconLabel}</Badge>
              </span>
            </Tip>
            <Button
              size="sm"
              variant="ghost"
              className="h-6 px-2 text-2xs"
              pending={refreshAccount.pending}
              pendingText="核对中…"
              onClick={async () => {
                const res = await refreshAccount.run();
                if (res) {
                  toast.success("已完成账户核对刷新", `核对时点 ${beijingTime(res.checked_at)}`);
                  onChanged();
                }
              }}
            >
              {!refreshAccount.pending && <RefreshCw className="size-3" />}
              刷新账户
            </Button>
          </div>

          <span aria-hidden className="hidden h-3.5 w-px bg-border-soft sm:inline-block" />

          {/* 3. 触发入口与提交授权 */}
          <div className="flex items-center gap-2">
            <StatusDot tone={wfTone} ring />
            <span className="text-2xs text-muted-foreground">入口授权</span>
            <Badge tone={wfTone}>{wfSummary}</Badge>
            {activeWorkflows.length > 0 ? (
              <Button
                size="sm"
                variant={!wfAllAuthorized && runningWorkflows.length > 0 ? "primary" : "secondary"}
                className="h-6 px-2.5 text-2xs"
                onClick={() => setAuthSheetOpen(true)}
              >
                <ShieldCheck className="size-3" />
                入口与授权
              </Button>
            ) : wfKnown ? (
              <a
                href={routeHref.studio("workflows")}
                className="inline-flex h-6 items-center gap-0.5 rounded-[5px] border border-border bg-secondary px-2 text-2xs font-medium text-body hover:bg-accent"
              >
                新建工作流
                <ArrowUpRight className="size-3" />
              </a>
            ) : null}
          </div>
        </div>

        <ErrorBanner error={connectTerminal.error} />
        <ErrorBanner error={refreshAccount.error} />
      </section>

      <EntriesAuthSheet
        open={authSheetOpen}
        onOpenChange={setAuthSheetOpen}
        workflows={activeWorkflows}
        onChanged={onChanged}
      />
    </>
  );
}

function EntriesAuthSheet({
  open,
  onOpenChange,
  workflows,
  onChanged,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workflows: Workflow[];
  onChanged: () => void;
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="flex w-[min(640px,92vw)] flex-col p-0">
        <SheetHeader className="border-b border-border-soft bg-inset/45 px-5 py-4">
          <SheetTitle className="flex items-center gap-2 text-[15px]">
            <ShieldCheck className="size-4 text-info" />
            触发入口与提交授权
          </SheetTitle>
          <SheetDescription className="text-2xs text-muted-foreground">
            重启工作台后各触发入口默认禁止提交；在此统一检查排期、开启今日提交授权或手动触发轮次，无需逐个切换工作流画布。
          </SheetDescription>
        </SheetHeader>
        <SheetBody className="flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto p-5">
          {workflows.length === 0 ? (
            <EmptyState
              compact
              icon={WorkflowIcon}
              title="尚无活动工作流"
              description="前往策略工作室创建工作流并配置触发节点后，即可在此统一管控提交授权"
              action={
                <a
                  href={routeHref.studio("workflows")}
                  onClick={() => onOpenChange(false)}
                  className="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-secondary px-3 text-xs font-medium text-body hover:bg-accent"
                >
                  前往策略工作室
                  <ArrowUpRight className="size-3.5" />
                </a>
              }
            />
          ) : (
            workflows.map((wf) => (
              <WorkflowEntriesCard
                key={wf.workflow_id}
                wf={wf}
                active={open}
                onCloseSheet={() => onOpenChange(false)}
                onChanged={onChanged}
              />
            ))
          )}
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function WorkflowEntriesCard({
  wf,
  active,
  onCloseSheet,
  onChanged,
}: {
  wf: Workflow;
  active: boolean;
  onCloseSheet: () => void;
  onChanged: () => void;
}) {
  const entries = usePoll(
    (signal) => (active ? api.entries(wf.workflow_id, { limit: 100 }, signal) : Promise.resolve(undefined)),
    [wf.workflow_id, wf.revision_id, active],
    { topics: ["workflows", "runs"] },
  );
  const wfAction = useAction(api.workflowAction);
  const authorize = useAction(async (next: boolean, entry?: EntryOverview) =>
    entry
      ? api.authorizeEntry(wf.workflow_id, entry.entry_id, next)
      : api.authorizeWorkflow(wf.workflow_id, next),
  );
  const entryToggle = useAction(api.entryAction);
  const trigger = useCommand(api.triggerRun);

  const [confirmTarget, setConfirmTarget] = useState<"all" | EntryOverview | null>(null);

  const list = entries.data?.items ?? [];
  const allowedCount = list.filter((e) => e.authorized).length;
  const hasBlocked = list.some((e) => !e.authorized);
  const hasAllowed = allowedCount > 0;

  const notifyAll = () => {
    void entries.refresh();
    onChanged();
  };

  const applyAuthorize = async (next: boolean, entry?: EntryOverview) => {
    const res = await authorize.run(next, entry);
    if (res) {
      setConfirmTarget(null);
      toast.success(
        next ? "已开启提交授权" : "已关闭提交授权",
        entry ? `${wf.name} · ${entry.name}` : `${wf.name}（全部入口）`,
      );
      notifyAll();
    }
  };

  return (
    <section className="overflow-hidden rounded-lg border border-border bg-card">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/40 px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <a
            href={routeHref.workflow(wf.workflow_id)}
            onClick={onCloseSheet}
            className="truncate text-xs font-semibold text-foreground hover:text-info hover:underline"
          >
            {wf.name}
          </a>
          <Badge tone={wf.paused ? "warn" : "ok"}>{wf.paused ? "整图已暂停" : "调度中"}</Badge>
          {entries.data && (
            <Badge tone={allowedCount === 0 ? "mute" : allowedCount === list.length ? "ok" : "warn"}>
              授权 {allowedCount}/{list.length}
            </Badge>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <RefreshButton
            tip="刷新该工作流入口状态"
            refreshing={entries.refreshing}
            onRefresh={() => entries.reload()}
          />
          <Button
            size="sm"
            variant="ghost"
            className="h-7 px-2 text-2xs"
            disabled={wfAction.pending}
            onClick={async () => {
              const act = wf.paused ? "resume" : "pause";
              if (await wfAction.run(wf.workflow_id, act)) {
                toast.success(wf.paused ? "已恢复工作流调度" : "已暂停工作流调度", wf.name);
                notifyAll();
              }
            }}
          >
            {wf.paused ? <Play className="size-3" /> : <Pause className="size-3" />}
            {wf.paused ? "恢复整图" : "暂停整图"}
          </Button>
          {list.length > 0 && hasBlocked && (
            <Button
              size="sm"
              variant="secondary"
              className="h-7 px-2.5 text-2xs"
              disabled={authorize.pending}
              onClick={() => setConfirmTarget("all")}
            >
              <ShieldCheck className="size-3" />
              全开授权
            </Button>
          )}
          {list.length > 0 && !hasBlocked && hasAllowed && (
            <Button
              size="sm"
              variant="ghost"
              className="h-7 px-2.5 text-2xs"
              disabled={authorize.pending}
              onClick={() => void applyAuthorize(false)}
            >
              <ShieldOff className="size-3" />
              全关授权
            </Button>
          )}
        </div>
      </header>

      <div className="flex flex-col divide-y divide-border-soft">
        {(wfAction.error || authorize.error || entryToggle.error || trigger.error) && (
          <div className="p-3">
            <ErrorBanner error={wfAction.error ?? authorize.error ?? entryToggle.error ?? trigger.error} />
          </div>
        )}

        {entries.loading && !entries.data ? (
          <div className="space-y-2 p-3.5">
            <Skeleton className="h-11 w-full rounded-md" />
            <Skeleton className="h-11 w-full rounded-md" />
          </div>
        ) : entries.error && !entries.data ? (
          <div className="flex items-center justify-between gap-2 px-4 py-3 text-xs text-warn-fg">
            <span>入口列表读取失败：{entries.error.problem.message}</span>
            <Button size="sm" variant="secondary" onClick={() => void entries.refresh()}>
              重试
            </Button>
          </div>
        ) : list.length === 0 ? (
          <div className="flex items-center justify-between px-4 py-3 text-2xs text-faint">
            <span>当前修订尚未配置触发节点</span>
            <a
              href={routeHref.workflow(wf.workflow_id, { edit: true })}
              onClick={onCloseSheet}
              className="inline-flex items-center gap-0.5 font-medium text-info hover:underline"
            >
              编辑节点图
              <ArrowUpRight className="size-3" />
            </a>
          </div>
        ) : (
          list.map((entry) => {
            const canTrigger = !wf.paused && !entry.paused && !entry.current_run_id && !trigger.pending;
            return (
              <div
                key={entry.entry_id}
                className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-medium text-foreground">{entry.name}</span>
                    <Badge tone={entry.paused || wf.paused ? "warn" : "ok"}>
                      {entry.paused ? "入口已暂停" : wf.paused ? "随整图暂停" : "调度中"}
                    </Badge>
                    <Badge tone={entry.authorized ? "ok" : "mute"} dot={entry.authorized}>
                      {entry.authorized ? "允许提交" : "禁止提交"}
                    </Badge>
                    {entry.current_run_id && (
                      <Badge tone="live" dot>
                        运行中
                      </Badge>
                    )}
                  </div>
                  <p className="mt-0.5 font-mono text-2xs text-faint">
                    {formatEntrySchedule(entry.schedule)}
                    {entry.next_scheduled_at && ` · 下次触发 ${beijingDateTime(entry.next_scheduled_at)}`}
                  </p>
                </div>

                <div className="flex flex-none items-center gap-1.5">
                  <Button
                    size="sm"
                    variant={entry.authorized ? "ghost" : "primary"}
                    className="h-7 px-2.5 text-2xs"
                    disabled={authorize.pending}
                    onClick={() => {
                      if (entry.authorized) {
                        void applyAuthorize(false, entry);
                      } else {
                        setConfirmTarget(entry);
                      }
                    }}
                  >
                    {entry.authorized ? "禁止提交" : "允许提交"}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-7 px-2 text-2xs"
                    disabled={entryToggle.pending}
                    onClick={async () => {
                      const act = entry.paused ? "resume" : "pause";
                      if (await entryToggle.run(wf.workflow_id, entry.entry_id, act)) {
                        toast.success(entry.paused ? "已恢复触发入口" : "已暂停触发入口", entry.name);
                        notifyAll();
                      }
                    }}
                  >
                    {entry.paused ? "恢复" : "暂停"}
                  </Button>
                  <Tip
                    content={
                      wf.paused || entry.paused
                        ? "请先恢复调度后再手动触发"
                        : entry.current_run_id
                          ? "该入口当前已有运行中的轮次"
                          : "按当前修订立即触发一轮"
                    }
                  >
                    <span>
                      <Button
                        size="sm"
                        variant="secondary"
                        className="h-7 px-2 text-2xs"
                        disabled={!canTrigger}
                        onClick={async () => {
                          const run = await trigger.run(wf.workflow_id, entry.entry_id, wf.revision_id);
                          if (run) {
                            toast.success("已触发工作流轮次", `${wf.name} · ${entry.name}`);
                            notifyAll();
                          }
                        }}
                      >
                        <Play className="size-3" />
                        运行
                      </Button>
                    </span>
                  </Tip>
                </div>
              </div>
            );
          })
        )}
      </div>

      <ConfirmDialog
        open={confirmTarget !== null}
        onOpenChange={(next) => !next && setConfirmTarget(null)}
        tone="warn"
        title={
          confirmTarget === "all"
            ? `允许「${wf.name}」全部入口向交易终端提交委托？`
            : `允许入口「${typeof confirmTarget === "object" && confirmTarget ? confirmTarget.name : ""}」向交易终端提交委托？`
        }
        description="开启提交授权后，由对应触发入口启动的新轮次可生成具备提交资格的固定交易计划（人工确认节点仍需在今日盯盘中逐笔确认，自动提交节点将在满足资源检查时直接报单）。已有旧轮次和已失效计划不会自动恢复。"
        confirmLabel="确认开启提交授权"
        cancelLabel="取消"
        onConfirm={() => {
          if (confirmTarget === "all") {
            void applyAuthorize(true);
          } else if (confirmTarget) {
            void applyAuthorize(true, confirmTarget);
          }
        }}
      />
    </section>
  );
}
