import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import {
  Archive,
  ChevronDown,
  Clock,
  Copy,
  Ellipsis,
  Eye,
  History,
  Loader2,
  Pause,
  PenLine,
  Pencil,
  Pin,
  Play,
  Plus,
  RotateCcw,
  Search,
  Workflow as WorkflowIcon,
  X,
} from "lucide-react";
import { Fragment, useMemo, useState } from "react";

import type { ApiError } from "@/shared/api/client";
import { PENDING_TOPICS, queryKeys, workflowEntriesQueryOptions } from "@/shared/api/queries";
import { api, type EntryOverview, type TradingEnvironment, type Workflow } from "@/shared/api/resources";
import { EnvironmentDot } from "@/shared/components/environment-pill";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card } from "@/shared/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/dropdown-menu";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { toast } from "@/shared/ui/toast";
import { Tip } from "@/shared/ui/tooltip";
import { useAction } from "@/shared/hooks/use-command";
import { useWorkflowQuickControl } from "@/shared/hooks/use-workflow-quick-control";
import {
  formatScheduleCompact,
  summarizeWorkflowEntries,
  type WorkflowTriggerSummary,
} from "@/shared/lib/entry-summary";
import { beijingTime, shortId } from "@/shared/lib/format";
import { ENVIRONMENT_LABEL, RUN_STATUS, type Tone } from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";
import { rankWorkflows, useWorkflowPrefs } from "@/shared/lib/workflow-prefs";
import { workflowScheduleState, workflowSubmissionSummary } from "@/shared/lib/workflow-summary";

type ListFilter = "active" | "running" | "paused" | "archived";

function workflowPulseText(
  entries: readonly EntryOverview[],
  summary: WorkflowTriggerSummary,
): { text: string; tone: Tone; tabular: boolean } | null {
  if (entries.length === 0) return null;
  const activeEventEntries = entries.filter(
    (e) => !e.paused && (e.schedule.mode === "watchlist_event" || e.schedule.mode === "order_event"),
  );
  if (summary.capsuleLabel === "仅手动" && activeEventEntries.length > 0) {
    const blockedCount = activeEventEntries.reduce((sum, e) => sum + (e.loop_blocked_event_count ?? 0), 0);
    const queuedCount = activeEventEntries.reduce((sum, e) => sum + (e.queued_event_count ?? 0), 0);
    if (blockedCount > 0) return { text: `防循环阻断 ${blockedCount}`, tone: "warn", tabular: true };
    if (queuedCount > 0) return { text: `事件排队 ${queuedCount}`, tone: "live", tabular: true };
    return { text: "事件监听", tone: "ok", tabular: false };
  }
  if (summary.capsuleLabel === "已暂停" || summary.capsuleLabel === "已归档" || summary.capsuleLabel === "无入口") {
    return null;
  }
  return { text: summary.capsuleLabel, tone: summary.tone, tabular: summary.tabular };
}

export interface WorkflowListPageProps {
  workflows: Workflow[];
  loading: boolean;
  refreshing?: boolean;
  error: ApiError | null | undefined;
  initialFilter?: "running";
  onRefresh: () => Promise<unknown>;
  onChanged: () => void;
  onCreate: () => void;
  onRename: (wf: Workflow) => void;
  onCopy: (wf: Workflow) => void;
}

export function WorkflowListPage({
  workflows,
  loading,
  refreshing = false,
  error,
  initialFilter,
  onRefresh,
  onChanged,
  onCreate,
  onRename,
  onCopy,
}: WorkflowListPageProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { pinnedIds, recentIds, isPinned, togglePin } = useWorkflowPrefs();
  const [filter, setFilter] = useState<ListFilter>(initialFilter === "running" ? "running" : "active");
  const [query, setQuery] = useState("");
  const [archiveTarget, setArchiveTarget] = useState<Workflow | null>(null);
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [busyEntryAction, setBusyEntryAction] = useState<{
    key: string;
    kind: "schedule" | "live" | "simulated";
  } | null>(null);
  const busyEntryKey = busyEntryAction?.key ?? null;
  const [entryAuthTarget, setEntryAuthTarget] = useState<{
    workflow: Workflow;
    entry: EntryOverview;
    environment: TradingEnvironment;
  } | null>(null);

  const handleWorkflowMutated = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.workflows.root });
    onChanged();
  };

  const quick = useWorkflowQuickControl(handleWorkflowMutated);
  const wfAction = useAction(api.workflowAction);
  const pendingOverview = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.pending.overview(undefined),
      queryFn: (signal) => api.pending(undefined, signal),
      topics: PENDING_TOPICS,
      enabled: workflows.length > 0,
    }),
  );
  const todayFailedRuns = useMemo(
    () => [
      ...(Array.isArray(pendingOverview.data?.failed_runs) ? pendingOverview.data.failed_runs : []),
      ...(Array.isArray(pendingOverview.data?.timed_out_runs) ? pendingOverview.data.timed_out_runs : []),
    ],
    [pendingOverview.data?.failed_runs, pendingOverview.data?.timed_out_runs],
  );
  const wfNameById = useMemo(
    () => new Map(workflows.map((w) => [w.workflow_id, w.name])),
    [workflows],
  );

  const activeWorkflows = useMemo(() => workflows.filter((w) => !w.archived), [workflows]);
  const runningCount = useMemo(
    () => activeWorkflows.filter((w) => w.run_state === "running" || w.run_state === "partial").length,
    [activeWorkflows],
  );
  const pausedCount = useMemo(
    () => activeWorkflows.filter((w) => w.run_state === "paused").length,
    [activeWorkflows],
  );
  const archivedCount = workflows.length - activeWorkflows.length;
  const totalActiveEntries = useMemo(
    () => activeWorkflows.reduce((sum, w) => sum + w.entry_count, 0),
    [activeWorkflows],
  );
  const runningEntriesTotal = useMemo(
    () => activeWorkflows.reduce((sum, w) => sum + w.running_entries, 0),
    [activeWorkflows],
  );
  const pausedEntriesTotal = Math.max(0, totalActiveEntries - runningEntriesTotal);
  const liveAllowedEntriesTotal = useMemo(
    () => activeWorkflows.reduce((sum, w) => sum + w.live_authorized_entries, 0),
    [activeWorkflows],
  );
  const liveAllowedCount = useMemo(
    () => activeWorkflows.filter((w) => w.live_authorized_entries > 0).length,
    [activeWorkflows],
  );
  const draftCount = useMemo(
    () => activeWorkflows.filter((w) => w.has_draft).length,
    [activeWorkflows],
  );

  const ranked = useMemo(
    () => rankWorkflows(workflows, pinnedIds, recentIds),
    [workflows, pinnedIds, recentIds],
  );

  const needle = query.trim().toLowerCase();
  const filtered = useMemo(() => {
    return ranked.filter((w) => {
      if (filter === "active" && w.archived) return false;
      if (filter === "running" && (w.archived || w.run_state === "paused")) return false;
      if (filter === "paused" && (w.archived || w.run_state !== "paused")) return false;
      if (filter === "archived" && !w.archived) return false;
      if (!needle) return true;
      return (
        w.name.toLowerCase().includes(needle) ||
        w.workflow_id.toLowerCase().includes(needle) ||
        shortId(w.workflow_id, "W-").toLowerCase().includes(needle)
      );
    });
  }, [ranked, filter, needle]);

  const entryQueries = useQueries({
    queries: filtered.map((w) =>
      workflowEntriesQueryOptions(w.workflow_id, w.revision_id, { enabled: w.entry_count > 0 }),
    ),
  });

  const entryStateByWorkflow = useMemo(() => {
    const map = new Map<
      string,
      { entries: EntryOverview[]; loading: boolean; error: boolean }
    >();
    filtered.forEach((w, idx) => {
      const q = entryQueries[idx];
      map.set(w.workflow_id, {
        entries: q?.data?.items ?? [],
        loading: Boolean(w.entry_count > 0 && q?.isPending && !q.data),
        error: Boolean(q?.isError),
      });
    });
    return map;
  }, [filtered, entryQueries]);

  const openStudio = (workflowId: string, tab: "edit" | "runs" = "edit", nodeId?: string) => {
    if (tab === "runs") {
      void navigate({ to: "/workflows/$workflowId/runs", params: { workflowId } });
    } else {
      void navigate({
        to: "/workflows/$workflowId",
        params: { workflowId },
        search: nodeId ? { node: nodeId } : undefined,
      });
    }
  };

  const toggleExpand = (workflowId: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(workflowId)) next.delete(workflowId);
      else next.add(workflowId);
      return next;
    });
  };

  const handleRefreshAll = async () => {
    const [wfResult] = await Promise.all([
      onRefresh(),
      ...entryQueries.filter((q) => q.isFetched || q.isPending).map((q) => q.refetch()),
    ]);
    return wfResult;
  };

  const toggleEntrySchedule = async (wf: Workflow, entry: EntryOverview) => {
    const key = `${wf.workflow_id}:${entry.entry_id}`;
    if (busyEntryAction) return;
    const action = entry.paused ? "resume" : "pause";
    setBusyEntryAction({ key, kind: "schedule" });
    try {
      await api.entryAction(wf.workflow_id, entry.entry_id, action);
      void queryClient.invalidateQueries({
        queryKey: queryKeys.workflows.entries(wf.workflow_id, wf.revision_id),
      });
      onChanged();
      toast.success(
        action === "pause" ? "已暂停入口调度" : "已恢复入口调度",
        `${wf.name} · ${entry.name}`,
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : "操作失败，请重试";
      toast.error(action === "pause" ? "暂停入口失败" : "恢复入口失败", msg);
    } finally {
      setBusyEntryAction(null);
    }
  };

  const applyEntryAuthorize = async (
    wf: Workflow,
    entry: EntryOverview,
    environment: TradingEnvironment,
    next: boolean,
  ) => {
    const key = `${wf.workflow_id}:${entry.entry_id}`;
    if (busyEntryAction) return;
    setBusyEntryAction({ key, kind: environment });
    try {
      await api.authorizeEntry(wf.workflow_id, entry.entry_id, environment, next);
      void queryClient.invalidateQueries({
        queryKey: queryKeys.workflows.entries(wf.workflow_id, wf.revision_id),
      });
      onChanged();
      const envName = ENVIRONMENT_LABEL[environment];
      toast.success(
        next ? `已允许入口${envName}提交` : `已禁止入口${envName}提交`,
        `${wf.name} · ${entry.name}`,
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : "操作失败，请重试";
      toast.error(`修改入口${ENVIRONMENT_LABEL[environment]}提交许可失败`, msg);
    } finally {
      setBusyEntryAction(null);
    }
  };

  const requestEntryAuthorize = (
    wf: Workflow,
    entry: EntryOverview,
    environment: TradingEnvironment,
    next: boolean,
  ) => {
    if (busyEntryKey || wf.archived) return;
    if (next) {
      setEntryAuthTarget({ workflow: wf, entry, environment });
      return;
    }
    void applyEntryAuthorize(wf, entry, environment, false);
  };

  const handleArchiveConfirm = async () => {
    if (!archiveTarget) return;
    const target = archiveTarget;
    if (await wfAction.run(target.workflow_id, "archive")) {
      setArchiveTarget(null);
      handleWorkflowMutated();
      toast.success("工作流已归档", target.name);
    }
  };

  const handleRestore = async (wf: Workflow) => {
    if (await wfAction.run(wf.workflow_id, "restore")) {
      handleWorkflowMutated();
      toast.success("工作流已恢复", wf.name);
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-4 sm:px-6">
      <div className="mx-auto flex w-full max-w-[1360px] flex-col gap-4">
        {/* 顶部概览带：工作流与触发入口双维度汇总 */}
        <section
          aria-label="工作流态势概览"
          className="grid grid-cols-2 divide-x divide-y divide-border-soft overflow-hidden rounded-xl border border-border-soft bg-card shadow-surface sm:grid-cols-4 sm:divide-y-0"
        >
          <div className="px-4 py-3">
            <div className="text-2xs font-medium text-muted-foreground">活跃工作流</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="font-mono text-lg font-semibold text-foreground tabular-nums">
                {activeWorkflows.length}
              </span>
              <span className="text-2xs text-faint">
                共 {totalActiveEntries} 个入口
                {archivedCount > 0 ? ` · 另 ${archivedCount} 已归档` : ""}
              </span>
            </div>
          </div>
          <div className="px-4 py-3">
            <div className="text-2xs font-medium text-muted-foreground">触发入口运行</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="font-mono text-lg font-semibold text-foreground tabular-nums">
                {runningEntriesTotal}
                <span className="text-xs font-normal text-faint">/{totalActiveEntries}</span>
              </span>
              {totalActiveEntries === 0 ? (
                <span className="text-2xs text-faint">尚无触发入口</span>
              ) : pausedEntriesTotal === 0 ? (
                <span className="text-2xs text-faint">全部入口已启动</span>
              ) : (
                <span className="text-2xs text-muted-foreground">
                  {pausedEntriesTotal} 个入口已暂停
                </span>
              )}
            </div>
          </div>
          <div className="px-4 py-3">
            <div className="text-2xs font-medium text-muted-foreground">已开实盘许可</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="font-mono text-lg font-semibold text-foreground tabular-nums">
                {liveAllowedEntriesTotal}
                <span className="text-xs font-normal text-faint">/{totalActiveEntries}</span>
              </span>
              <span className="text-2xs text-faint">{liveAllowedCount} 组工作流已开启</span>
            </div>
          </div>
          <div className="px-4 py-3">
            <div className="text-2xs font-medium text-muted-foreground">含未发布草稿</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="font-mono text-lg font-semibold text-foreground tabular-nums">
                {draftCount}
              </span>
              <span className={cn("text-2xs", draftCount > 0 ? "text-muted-foreground" : "text-faint")}>
                发布后才作用于正式轮次
              </span>
            </div>
          </div>
        </section>

        {todayFailedRuns.length > 0 && (
          <Banner tone="fail" variant="inline">
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-xs">
              <span className="font-medium text-foreground">
                今日有 {todayFailedRuns.length} 次异常轮次：
              </span>
              {todayFailedRuns.slice(0, 6).map((run) => (
                <Link
                  key={run.run_id}
                  to="/workflows/$workflowId/runs/$runId"
                  params={{ workflowId: run.workflow_id, runId: run.run_id }}
                  className="inline-flex items-center gap-1 rounded-md border border-fail-border bg-card px-2 py-0.5 text-2xs font-medium text-foreground transition-colors hover:bg-accent"
                >
                  <span>{wfNameById.get(run.workflow_id) ?? shortId(run.workflow_id, "W-")}</span>
                  <span className="font-mono text-faint">
                    {shortId(run.run_id, "#")} · {beijingTime(run.started_at)}
                  </span>
                  <span className="text-fail-fg">{RUN_STATUS[run.status][0]}</span>
                </Link>
              ))}
            </div>
          </Banner>
        )}

        {/* 工具筛选条 */}
        <div className="flex flex-wrap items-center gap-2">
          <ToggleGroup
            value={[filter]}
            onValueChange={(next) => {
              const v = next[0] as ListFilter | undefined;
              if (v) setFilter(v);
            }}
            aria-label="筛选工作流状态"
            className="max-w-full flex-wrap"
          >
            {(
              [
                { value: "active", label: "全部活跃", count: activeWorkflows.length },
                { value: "running", label: "运行中", count: runningCount },
                { value: "paused", label: "已暂停", count: pausedCount },
                { value: "archived", label: "已归档", count: archivedCount },
              ] as const
            ).map((opt) => (
              <ToggleGroupItem
                key={opt.value}
                value={opt.value}
                className="h-7 shrink-0 gap-1.5 px-2.5 text-xs whitespace-nowrap"
              >
                <span>{opt.label}</span>
                <span
                  className={cn(
                    "font-mono text-2xs font-medium tabular-nums",
                    filter === opt.value ? "text-muted-foreground" : "text-faint",
                  )}
                >
                  {opt.count}
                </span>
              </ToggleGroupItem>
            ))}
          </ToggleGroup>

          <div className="relative min-w-[200px] flex-1 sm:max-w-xs">
            <Search
              aria-hidden
              className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
            />
            <Input
              aria-label="搜索工作流"
              placeholder="按名称或编号筛选…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className={cn("h-8 bg-card pl-8 text-xs", query && "pr-7")}
            />
            {query && (
              <button
                type="button"
                aria-label="清空工作流搜索"
                onClick={() => setQuery("")}
                className="absolute top-1/2 right-2 grid size-4 -translate-y-1/2 place-items-center rounded text-faint transition-colors hover:text-foreground"
              >
                <X className="size-3" />
              </button>
            )}
          </div>

          <div className="ml-auto flex items-center gap-2">
            <RefreshButton
              tip="刷新工作流列表"
              aria-label="刷新工作流列表"
              refreshing={refreshing || entryQueries.some((q) => q.isRefetching)}
              onRefresh={handleRefreshAll}
            />
            <Button size="sm" variant="secondary" onClick={onCreate}>
              <Plus />
              新建工作流
            </Button>
          </div>
        </div>

        {error && workflows.length > 0 && <ErrorBanner error={error} />}

        {/* 主表格列表 */}
        {loading && workflows.length === 0 ? (
          <div className="rounded-xl border border-border-soft bg-card p-4 shadow-surface">
            <div className="space-y-3">
              {Array.from({ length: 4 }).map((_, i) => (
                <Skeleton key={i} className="h-12 w-full rounded-lg" />
              ))}
            </div>
          </div>
        ) : error && workflows.length === 0 ? (
          <div className="rounded-xl border border-border-soft bg-card py-16 shadow-surface">
            <EmptyState
              tone="warn"
              title="工作流列表读取失败"
              description={error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={() => void handleRefreshAll()}>
                  <RotateCcw />
                  重试读取
                </Button>
              }
            />
          </div>
        ) : workflows.length === 0 ? (
          <div className="rounded-xl border border-border-soft bg-card py-16 shadow-surface">
            <EmptyState
              icon={WorkflowIcon}
              tone="primary"
              title="尚无工作流"
              description="创建第一个交易工作流，在全屏画布中编排选股来源、条件分流、计算字段与交易执行。"
              action={
                <Button size="sm" variant="primary" onClick={onCreate}>
                  <Plus />
                  新建工作流
                </Button>
              }
            />
          </div>
        ) : filtered.length === 0 ? (
          <div className="rounded-xl border border-border-soft bg-card py-14 shadow-surface">
            <EmptyState
              icon={Search}
              tone="mute"
              title="没有符合条件的工作流"
              description={needle ? `未找到包含「${query}」的工作流。` : "当前状态分组下暂无工作流。"}
              action={
                (needle || filter !== "active") && (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setQuery("");
                      setFilter("active");
                    }}
                  >
                    显示全部活跃工作流
                  </Button>
                )
              }
            />
          </div>
        ) : (
          <Card className="overflow-hidden">
            <DataTable>
              <DataTableHeader sticky={false}>
                <DataTableRow interactive={false} className="bg-inset/60">
                  <DataTableHead className="sticky left-0 z-20 w-[24%] bg-inset pl-4">工作流</DataTableHead>
                  <DataTableHead className="w-[40%]">触发入口与调度</DataTableHead>
                  <DataTableHead className="w-[24%]">提交许可（实盘 / 模拟）</DataTableHead>
                  <DataTableHead className="w-[12%] pr-4 text-right">操作</DataTableHead>
                </DataTableRow>
              </DataTableHeader>
              <DataTableBody>
                {filtered.map((w) => {
                  const pinned = isPinned(w.workflow_id);
                  const [schedLabel, schedTone] = workflowScheduleState(w);
                  const live = workflowSubmissionSummary(w, "live");
                  const sim = workflowSubmissionSummary(w, "simulated");
                  const busy = quick.busyId === w.workflow_id;
                  const canAuth = !w.archived && w.entry_count > 0;
                  const liveAllowNext = live.level !== "all";
                  const simAllowNext = sim.level !== "all";
                  const entryMeta = entryStateByWorkflow.get(w.workflow_id);
                  const entries = entryMeta?.entries ?? [];
                  const expanded = expandedIds.has(w.workflow_id);
                  const entrySummary =
                    entries.length > 0
                      ? summarizeWorkflowEntries(entries, {
                          workflowArchived: w.archived,
                          loading: false,
                          error: false,
                        })
                      : null;
                  const pulse = entrySummary ? workflowPulseText(entries, entrySummary) : null;
                  const sortedItems = entrySummary?.items ?? [];

                  return (
                    <Fragment key={w.workflow_id}>
                      <DataTableRow
                        className={cn(
                          "group/row cursor-pointer transition-colors hover:bg-inset/50",
                          w.archived && "opacity-70",
                        )}
                        onClick={() => openStudio(w.workflow_id, "edit")}
                      >
                        <DataTableCell className="sticky left-0 z-10 bg-card py-3 pl-4 transition-colors group-hover/row:bg-inset">
                          <div className="flex items-center gap-2">
                            <Tip content={pinned ? "取消置顶" : "置顶工作流"}>
                              <button
                                type="button"
                                aria-label={pinned ? `取消置顶 ${w.name}` : `置顶 ${w.name}`}
                                aria-pressed={pinned}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  togglePin(w.workflow_id);
                                }}
                                className={cn(
                                  "grid size-6 flex-none place-items-center rounded-md transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                                  pinned
                                    ? "text-primary opacity-100"
                                    : "text-faint opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100",
                                )}
                              >
                                <Pin className={cn("size-3.5", pinned && "fill-current")} />
                              </button>
                            </Tip>
                            <div className="min-w-0">
                              <div className="flex items-center gap-2">
                                <span className="truncate text-[13px] font-semibold text-foreground">
                                  {w.name}
                                </span>
                                {w.has_draft && !w.archived && (
                                  <Badge tone="draft" className="h-[18px] px-1.5 text-[10px]">
                                    草稿未发布
                                  </Badge>
                                )}
                              </div>
                              <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[11px] text-faint tabular-nums">
                                <span>{shortId(w.workflow_id, "W-")}</span>
                                <span>·</span>
                                <span>{shortId(w.revision_id, "r-")}</span>
                                {w.entry_count === 0 && (
                                  <>
                                    <span>·</span>
                                    <span className="font-sans">无触发入口</span>
                                  </>
                                )}
                              </div>
                            </div>
                          </div>
                        </DataTableCell>

                        <DataTableCell className="py-3" onClick={(e) => e.stopPropagation()}>
                          <div className="flex items-center gap-x-2">
                            <div className="flex items-center gap-1.5">
                              <StatusDot
                                tone={w.entry_count === 0 && !w.archived ? "mute" : schedTone}
                                pulse={!w.archived && schedTone === "live"}
                              />
                              <span className="text-xs font-medium text-foreground">
                                {w.entry_count === 0 && !w.archived ? "无入口" : schedLabel}
                              </span>
                              {w.entry_count > 0 && !w.archived && (
                                <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                                  {w.running_entries}/{w.entry_count} 入口
                                </span>
                              )}
                              {w.entry_count > 0 && w.archived && (
                                <span className="font-mono text-2xs text-faint tabular-nums">
                                  {w.entry_count} 入口
                                </span>
                              )}
                            </div>

                            {!w.archived && w.entry_count > 0 && (
                              <Tip
                                content={
                                  busy
                                    ? "正在提交变更，请稍候…"
                                    : w.paused
                                      ? "恢复全部入口调度"
                                      : w.run_state === "partial"
                                        ? "暂停其余运行中的入口（可展开按单入口恢复）"
                                        : "暂停全部入口调度"
                                }
                              >
                                <span className="inline-flex">
                                  <button
                                    type="button"
                                    disabled={busy}
                                    aria-busy={busy || undefined}
                                    aria-label={w.paused ? `恢复调度 ${w.name}` : `暂停调度 ${w.name}`}
                                    onClick={() => void quick.toggleSchedule(w)}
                                    className="grid size-6 place-items-center rounded-md border border-transparent text-muted-foreground transition-colors hover:border-border-soft hover:bg-card hover:text-foreground disabled:pointer-events-none disabled:opacity-45"
                                  >
                                    {busy ? (
                                      <Loader2 className="size-3 animate-spin" />
                                    ) : w.paused ? (
                                      <Play className="size-3" />
                                    ) : (
                                      <Pause className="size-3" />
                                    )}
                                  </button>
                                </span>
                              </Tip>
                            )}

                            {!w.archived && pulse && (
                              <span
                                className={cn(
                                  "inline-flex items-center gap-1 text-2xs",
                                  pulse.tabular && "font-mono tabular-nums",
                                  pulse.tone === "warn"
                                    ? "font-medium text-warn-fg"
                                    : pulse.tone === "live"
                                      ? "font-medium text-info-fg"
                                      : "text-faint",
                                )}
                              >
                                <Clock aria-hidden className="size-3 flex-none opacity-75" />
                                {pulse.text}
                              </span>
                            )}
                          </div>
                        </DataTableCell>

                        <DataTableCell className="py-3" onClick={(e) => e.stopPropagation()}>
                          {w.archived ? (
                            <span className="text-2xs text-faint">已归档不可提交</span>
                          ) : (
                            <div className="flex items-center gap-1.5">
                              <Tip
                                content={
                                  busy
                                    ? "正在提交变更，请稍候…"
                                    : canAuth
                                      ? liveAllowNext
                                        ? "点击允许全部入口实盘提交（需确认）"
                                        : "点击立即禁止全部入口实盘提交"
                                      : "请先在编排中添加触发入口"
                                }
                              >
                                <span className="inline-flex">
                                  <button
                                    type="button"
                                    disabled={!canAuth || busy}
                                    onClick={() => quick.requestAuthorize(w, "live", liveAllowNext)}
                                    className={cn(
                                      "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-colors disabled:pointer-events-none disabled:opacity-45",
                                      live.level === "all"
                                        ? "border-primary/35 bg-primary/[0.08] text-info-fg hover:bg-primary/15"
                                        : live.level === "partial"
                                          ? "border-primary/25 bg-card text-info-fg hover:bg-primary/[0.06]"
                                          : "border-border-soft bg-inset/60 text-muted-foreground hover:border-border hover:text-foreground",
                                    )}
                                  >
                                    <EnvironmentDot
                                      environment="live"
                                      authorized={live.level !== "none" && live.level !== "empty"}
                                    />
                                    <span>实盘：{live.label}</span>
                                    {live.total > 0 && live.level !== "partial" && (
                                      <span className="font-mono text-[10px] opacity-75 tabular-nums">
                                        {live.allowed}/{live.total}
                                      </span>
                                    )}
                                  </button>
                                </span>
                              </Tip>

                              <Tip
                                content={
                                  busy
                                    ? "正在提交变更，请稍候…"
                                    : canAuth
                                      ? simAllowNext
                                        ? "点击允许全部入口模拟提交（需确认）"
                                        : "点击立即禁止全部入口模拟提交"
                                      : "请先在编排中添加触发入口"
                                }
                              >
                                <span className="inline-flex">
                                  <button
                                    type="button"
                                    disabled={!canAuth || busy}
                                    onClick={() => quick.requestAuthorize(w, "simulated", simAllowNext)}
                                    className={cn(
                                      "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-colors disabled:pointer-events-none disabled:opacity-45",
                                      sim.level === "all"
                                        ? "border-sim-border bg-sim-surface text-sim-fg hover:bg-sim-surface/80"
                                        : sim.level === "partial"
                                          ? "border-sim-border/80 bg-card text-sim-fg hover:bg-sim-surface/50"
                                          : "border-border-soft bg-inset/60 text-muted-foreground hover:border-border hover:text-foreground",
                                    )}
                                  >
                                    <EnvironmentDot
                                      environment="simulated"
                                      authorized={sim.level !== "none" && sim.level !== "empty"}
                                    />
                                    <span>模拟：{sim.label}</span>
                                    {sim.total > 0 && sim.level !== "partial" && (
                                      <span className="font-mono text-[10px] opacity-75 tabular-nums">
                                        {sim.allowed}/{sim.total}
                                      </span>
                                    )}
                                  </button>
                                </span>
                              </Tip>
                            </div>
                          )}
                        </DataTableCell>

                        <DataTableCell
                          className="py-3 pr-4 text-right"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <div className="inline-flex items-center justify-end gap-1">
                            {w.entry_count > 0 && (
                              <Tip content={expanded ? "收起入口明细" : "展开各入口明细"}>
                                <Button
                                  size="icon"
                                  variant="ghost"
                                  className="size-7"
                                  aria-expanded={expanded}
                                  aria-label={
                                    expanded ? `收起 ${w.name} 的入口明细` : `展开 ${w.name} 的入口明细`
                                  }
                                  onClick={() => toggleExpand(w.workflow_id)}
                                >
                                  <ChevronDown
                                    className={cn(
                                      "size-3.5 transition-transform duration-150",
                                      expanded && "rotate-180",
                                    )}
                                  />
                                </Button>
                              </Tip>
                            )}
                            <Tip content={w.archived ? "查看工作流" : "编排工作流"}>
                              <Button
                                size="icon"
                                variant="ghost"
                                className="size-7"
                                aria-label={w.archived ? `查看 ${w.name}` : `编排 ${w.name}`}
                                onClick={() => openStudio(w.workflow_id, "edit")}
                              >
                                {w.archived ? (
                                  <Eye className="size-3.5" />
                                ) : (
                                  <Pencil className="size-3.5" />
                                )}
                              </Button>
                            </Tip>
                            <Tip content="查看运行记录">
                              <Button
                                size="icon"
                                variant="ghost"
                                className="size-7"
                                aria-label={`查看 ${w.name} 的运行记录`}
                                onClick={() => openStudio(w.workflow_id, "runs")}
                              >
                                <History className="size-3.5" />
                              </Button>
                            </Tip>
                            <DropdownMenu>
                              <DropdownMenuTrigger
                                render={
                                  <Button
                                    size="icon"
                                    variant="ghost"
                                    className="size-7"
                                    aria-label={`更多操作：${w.name}`}
                                  >
                                    <Ellipsis className="size-3.5" />
                                  </Button>
                                }
                              />
                              <DropdownMenuContent align="end">
                                <DropdownMenuItem onClick={() => onRename(w)}>
                                  <PenLine />
                                  改名…
                                </DropdownMenuItem>
                                <DropdownMenuItem onClick={() => onCopy(w)}>
                                  <Copy />
                                  复制为新工作流…
                                </DropdownMenuItem>
                                <DropdownMenuSeparator />
                                {w.archived ? (
                                  <DropdownMenuItem onClick={() => void handleRestore(w)}>
                                    <RotateCcw />
                                    恢复工作流
                                  </DropdownMenuItem>
                                ) : (
                                  <DropdownMenuItem danger onClick={() => setArchiveTarget(w)}>
                                    <Archive />
                                    归档工作流…
                                  </DropdownMenuItem>
                                )}
                              </DropdownMenuContent>
                            </DropdownMenu>
                          </div>
                        </DataTableCell>
                      </DataTableRow>

                      {expanded && w.entry_count > 0 && (
                        <DataTableRow interactive={false} className="bg-inset/35 hover:bg-inset/35">
                          <DataTableCell colSpan={4} className="px-4 py-2.5 whitespace-normal sm:pl-12">
                            {entryMeta?.loading && sortedItems.length === 0 ? (
                              <div className="space-y-1.5">
                                {Array.from({ length: Math.min(w.entry_count, 3) }).map((_, i) => (
                                  <Skeleton key={i} className="h-8 w-full rounded-lg" />
                                ))}
                              </div>
                            ) : sortedItems.length === 0 ? (
                              <div className="text-2xs text-faint">
                                {entryMeta?.error ? "触发入口明细读取失败，请点击右上角刷新重试。" : "当前暂无入口明细。"}
                              </div>
                            ) : (
                              <div className="divide-y divide-border-soft/70 overflow-hidden rounded-lg border border-border-soft/80 bg-card/85">
                                {sortedItems.map(({ entry, state }) => {
                                  const entryKey = `${w.workflow_id}:${entry.entry_id}`;
                                  const anyEntryBusy = Boolean(busyEntryAction);
                                  const scheduleBusy =
                                    busyEntryAction?.key === entryKey && busyEntryAction.kind === "schedule";
                                  const liveBusy =
                                    busyEntryAction?.key === entryKey && busyEntryAction.kind === "live";
                                  const simBusy =
                                    busyEntryAction?.key === entryKey && busyEntryAction.kind === "simulated";
                                  return (
                                    <div
                                      key={entry.entry_id}
                                      className={cn(
                                        "flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-2 text-xs",
                                        w.archived
                                          ? "md:grid md:grid-cols-[minmax(176px,1.1fr)_minmax(0,1fr)]"
                                          : "md:grid md:grid-cols-[minmax(176px,1.1fr)_minmax(0,1.9fr)_auto]",
                                      )}
                                    >
                                      <div className="flex min-w-[160px] items-center gap-2">
                                        <StatusDot tone={state.tone} pulse={state.pulse} />
                                        <button
                                          type="button"
                                          onClick={() => openStudio(w.workflow_id, "edit", entry.entry_id)}
                                          className="truncate font-medium text-foreground transition-colors hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                                        >
                                          {entry.name}
                                        </button>
                                        <span
                                          className={cn(
                                            "flex-none text-2xs",
                                            state.tone === "warn"
                                              ? "font-medium text-warn-fg"
                                              : state.tone === "live"
                                                ? "font-medium text-info-fg"
                                                : "text-muted-foreground",
                                          )}
                                        >
                                          {state.statusLabel}
                                        </span>
                                      </div>

                                      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs text-muted-foreground">
                                        <span className="truncate">{formatScheduleCompact(entry.schedule)}</span>
                                        <span className="text-faint">·</span>
                                        <span className="font-mono text-faint tabular-nums">
                                          {state.triggerLine}
                                        </span>
                                        {entry.skip_count > 0 && (
                                          <span className="font-medium text-warn-fg">
                                            · 跳过 {entry.skip_count} 次
                                          </span>
                                        )}
                                      </div>

                                      {!w.archived && (
                                        <div className="ml-auto flex items-center gap-1.5 md:ml-0 md:justify-self-end">
                                          <Tip
                                            content={
                                              anyEntryBusy
                                                ? "入口操作提交中，请稍候…"
                                                : entry.live_authorized
                                                  ? `点击立即禁止「${entry.name}」实盘提交`
                                                  : `点击允许「${entry.name}」实盘提交（需确认）`
                                            }
                                          >
                                            <span className="inline-flex">
                                              <button
                                                type="button"
                                                disabled={anyEntryBusy}
                                                aria-busy={liveBusy || undefined}
                                                aria-pressed={entry.live_authorized}
                                                aria-label={`入口 ${entry.name} 实盘：${entry.live_authorized ? "允许" : "禁止"}`}
                                                onClick={() =>
                                                  requestEntryAuthorize(w, entry, "live", !entry.live_authorized)
                                                }
                                                className={cn(
                                                  "inline-flex h-6 cursor-pointer items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-colors disabled:pointer-events-none disabled:opacity-45",
                                                  entry.live_authorized
                                                    ? "border-primary/35 bg-primary/[0.08] text-info-fg hover:bg-primary/15"
                                                    : "border-border-soft bg-inset/60 text-muted-foreground hover:border-border hover:text-foreground",
                                                )}
                                              >
                                                {liveBusy ? (
                                                  <Loader2 aria-hidden className="size-2.5 animate-spin" />
                                                ) : (
                                                  <EnvironmentDot
                                                    environment="live"
                                                    authorized={entry.live_authorized}
                                                  />
                                                )}
                                                实盘：{entry.live_authorized ? "允许" : "禁止"}
                                              </button>
                                            </span>
                                          </Tip>
                                          <Tip
                                            content={
                                              anyEntryBusy
                                                ? "入口操作提交中，请稍候…"
                                                : entry.simulated_authorized
                                                  ? `点击立即禁止「${entry.name}」模拟提交`
                                                  : `点击允许「${entry.name}」模拟提交（需确认）`
                                            }
                                          >
                                            <span className="inline-flex">
                                              <button
                                                type="button"
                                                disabled={anyEntryBusy}
                                                aria-busy={simBusy || undefined}
                                                aria-pressed={entry.simulated_authorized}
                                                aria-label={`入口 ${entry.name} 模拟：${entry.simulated_authorized ? "允许" : "禁止"}`}
                                                onClick={() =>
                                                  requestEntryAuthorize(
                                                    w,
                                                    entry,
                                                    "simulated",
                                                    !entry.simulated_authorized,
                                                  )
                                                }
                                                className={cn(
                                                  "inline-flex h-6 cursor-pointer items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-colors disabled:pointer-events-none disabled:opacity-45",
                                                  entry.simulated_authorized
                                                    ? "border-sim-border bg-sim-surface text-sim-fg hover:bg-sim-surface/80"
                                                    : "border-border-soft bg-inset/60 text-muted-foreground hover:border-border hover:text-foreground",
                                                )}
                                              >
                                                {simBusy ? (
                                                  <Loader2 aria-hidden className="size-2.5 animate-spin" />
                                                ) : (
                                                  <EnvironmentDot
                                                    environment="simulated"
                                                    authorized={entry.simulated_authorized}
                                                  />
                                                )}
                                                模拟：{entry.simulated_authorized ? "允许" : "禁止"}
                                              </button>
                                            </span>
                                          </Tip>
                                          <Tip
                                            content={
                                              anyEntryBusy
                                                ? "入口操作提交中，请稍候…"
                                                : entry.paused
                                                  ? "恢复该入口调度"
                                                  : "暂停该入口调度"
                                            }
                                          >
                                            <span className="inline-flex">
                                              <Button
                                                size="icon"
                                                variant="ghost"
                                                className="size-6"
                                                disabled={anyEntryBusy}
                                                pending={scheduleBusy}
                                                aria-label={
                                                  entry.paused
                                                    ? `恢复入口 ${entry.name}`
                                                    : `暂停入口 ${entry.name}`
                                                }
                                                onClick={() => void toggleEntrySchedule(w, entry)}
                                              >
                                                {!scheduleBusy &&
                                                  (entry.paused ? (
                                                    <Play className="size-3" />
                                                  ) : (
                                                    <Pause className="size-3" />
                                                  ))}
                                              </Button>
                                            </span>
                                          </Tip>
                                        </div>
                                      )}
                                    </div>
                                  );
                                })}
                              </div>
                            )}
                          </DataTableCell>
                        </DataTableRow>
                      )}
                    </Fragment>
                  );
                })}
              </DataTableBody>
            </DataTable>
          </Card>
        )}
      </div>

      {quick.confirmDialog}

      <ConfirmDialog
        open={Boolean(entryAuthTarget)}
        onOpenChange={(open) => {
          if (!open) setEntryAuthTarget(null);
        }}
        tone={entryAuthTarget?.environment === "live" ? "danger" : "default"}
        title={
          entryAuthTarget
            ? `允许入口「${entryAuthTarget.entry.name}」${ENVIRONMENT_LABEL[entryAuthTarget.environment]}提交？`
            : ""
        }
        description={
          entryAuthTarget
            ? entryAuthTarget.environment === "live"
              ? `将为「${entryAuthTarget.workflow.name}」的入口「${entryAuthTarget.entry.name}」开启实盘提交许可；之后该入口触发的新轮次将允许生成或提交真实证券委托，不影响其他入口或模拟提交许可。`
              : `将为「${entryAuthTarget.workflow.name}」的入口「${entryAuthTarget.entry.name}」开启模拟提交许可；仅影响虚拟交易单元，不影响其他入口或实盘提交许可。`
            : undefined
        }
        confirmLabel={
          entryAuthTarget
            ? `确认允许入口${ENVIRONMENT_LABEL[entryAuthTarget.environment]}提交`
            : "确认"
        }
        pending={Boolean(busyEntryKey)}
        onConfirm={async () => {
          if (!entryAuthTarget) return;
          const target = entryAuthTarget;
          setEntryAuthTarget(null);
          await applyEntryAuthorize(target.workflow, target.entry, target.environment, true);
        }}
      />

      <ConfirmDialog
        open={Boolean(archiveTarget)}
        onOpenChange={(open) => !open && setArchiveTarget(null)}
        tone="danger"
        title={archiveTarget ? `归档「${archiveTarget.name}」？` : ""}
        description="归档后工作流不再按计划触发，也不能再编辑图；历史轮次与原单仍可查阅，随时可恢复。"
        confirmLabel="确认归档"
        pending={wfAction.pending}
        onConfirm={handleArchiveConfirm}
      />
    </div>
  );
}
