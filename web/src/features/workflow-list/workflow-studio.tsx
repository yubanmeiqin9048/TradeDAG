import { useQuery } from "@tanstack/react-query";
import {
  Archive,
  ArrowLeft,
  ChevronDown,
  Copy,
  History,
  Pause,
  Pencil,
  PenLine,
  Play,
  RotateCcw,
  Search,
  ShieldCheck,
  ShieldOff,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState, type RefObject } from "react";

import {
  queryKeys,
  strategiesQueryOptions,
  unitsPageQueryOptions,
  watchlistsQueryOptions,
} from "@/shared/api/queries";
import {
  api,
  type EntryOverview,
  type Run,
  type TradingEnvironment,
  type Workflow,
} from "@/shared/api/resources";
import { EnvironmentDot } from "@/shared/components/environment-pill";
import { useAction } from "@/shared/hooks/use-command";
import { useMediaQuery } from "@/shared/hooks/use-media-query";
import {
  describeEntryState,
  summarizeWorkflowEntries,
} from "@/shared/lib/entry-summary";
import { useFieldCatalog } from "@/shared/lib/field-catalog";
import { beijingTime, shortId } from "@/shared/lib/format";
import { ENVIRONMENT_LABEL, RUN_STATUS } from "@/shared/lib/labels";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { CountBadge } from "@/shared/ui/count-badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/dropdown-menu";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/shared/ui/sheet";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { toast } from "@/shared/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { Tip } from "@/shared/ui/tooltip";

import { type LeaveGuard } from "@/features/workflow-editor";
import { type TriggerNodeOverlay } from "@/features/workflow-editor/canvas";
import { EntriesSheetPanel, OrchestrateView, PanelHeader } from "./entry-controls";
import { allPages, RunHistory, RunList } from "./run-history";
import { PollStatus } from "./run-members";
import type { NodeCatalog } from "./run-stock-trace";
import { MoreMenu, StudioWorkflowSwitcher, TriggerHoverPreview, WorkflowFormDialog } from "./workflow-dialogs";
import {
  resolveDeepLinkedRun,
  resolveEntryLabel,
  RunSkeleton,
  Studio,
  submissionState,
  useWorkflowNavigation,
} from "./workflow-navigation";

export function WorkflowStudio({
  wf,
  allWorkflows,
  tab,
  runId,
  initialNodeId,
  onChanged,
  onBackToList,
  onSelectWorkflow,
  onCreateWorkflow,
  leaveGuard,
}: {
  wf: Workflow;
  allWorkflows: Workflow[];
  tab: "orchestrate" | "runs";
  runId?: string;
  initialNodeId?: string;
  onChanged: () => void;
  onBackToList: () => void;
  onSelectWorkflow: (w: Workflow) => void;
  onCreateWorkflow: () => void;
  leaveGuard: RefObject<LeaveGuard | null>;
}) {
  const go = useWorkflowNavigation();
  const id = wf.workflow_id;
  const { node_types: nodeTypes } = useFieldCatalog();
  const strategies = useQuery({ ...strategiesQueryOptions(), enabled: tab === "runs" });
  const units = useQuery({ ...unitsPageQueryOptions({ limit: 200 }), enabled: tab === "runs" });
  const watchlists = useQuery({ ...watchlistsQueryOptions(), enabled: tab === "runs" });
  const [runsOrder, setRunsOrder] = useState<SortOrder>("desc");
  const runsPage = usePagination({
    initialPageSize: 50,
    scopeKey: JSON.stringify([id, runsOrder]),
  });
  const runs = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.workflows.runs(id, {
        offset: runsPage.offset,
        limit: runsPage.pageSize,
        order: runsOrder,
      }),
      queryFn: (s) =>
        api.workflowRuns(
          id,
          { offset: runsPage.offset, limit: runsPage.pageSize, order: runsOrder },
          s,
        ),
      topics: ["runs"],
    }),
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === id ? prev : undefined),
  });
  const action = useAction(api.workflowAction);
  const authorization = useAction(
    async (environment: TradingEnvironment, next: boolean, entry?: EntryOverview) =>
      entry ? api.authorizeEntry(id, entry.entry_id, environment, next) : api.authorizeWorkflow(id, environment, next),
  );
  const entries = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.workflows.entries(id, wf.revision_id),
      queryFn: (s) => allPages((offset) => api.entries(id, { offset, limit: 100 }, s)),
      topics: ["workflows", "runs"],
    }),
  );

  const [form, setForm] = useState<"rename" | "copy">();
  const [confirmState, setConfirmState] = useState<
    "archive" | { kind: "authorize"; environment: TradingEnvironment; entry?: EntryOverview }
  >();
  const [entryFilter, setEntryFilter] = useState<string>();
  const [runStatusFilter, setRunStatusFilter] = useState<"all" | "running" | "attention">("all");
  const [runQuery, setRunQuery] = useState("");
  const compactRuns = useMediaQuery("(max-width: 959px)");
  const [runsSheetOpen, setRunsSheetOpen] = useState(false);
  const [entriesSheetOpen, setEntriesSheetOpen] = useState(false);
  const [skipInspectorEntryId, setSkipInspectorEntryId] = useState<string>();

  useEffect(() => {
    if (!compactRuns || tab !== "runs") {
      setRunsSheetOpen(false);
    }
  }, [compactRuns, tab]);

  const kindName = (kind: string) =>
    nodeTypes.find((t) => t.kind === kind)?.name ??
    (kind === "trigger" ? "触发入口" : kind === "trade" ? "交易" : kind);
  const catalog: NodeCatalog = {
    strategies: strategies.data ?? [],
    units: units.data?.items ?? [],
    watchlists: watchlists.data ?? [],
  };
  const runList = runs.data?.items ?? [];
  const listedRun = runList.find((r) => r.run_id === runId);
  const selectedRun = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.runs.detail(runId ?? ""),
      queryFn: (s) => api.run(runId!, s),
      enabled: tab === "runs" && Boolean(runId && !listedRun),
      topics: ["runs"],
    }),
  );
  const fetchedRun = selectedRun.data;
  const latest =
    runsPage.page === 1 && runsOrder === "desc" && !runs.isPlaceholderData ? runList[0] : undefined;
  const [followLatestRun, setFollowLatestRun] = useState(false);
  useEffect(() => {
    if (tab !== "runs" || !followLatestRun || !latest || latest.run_id === runId) return;
    go(id, latest.run_id);
  }, [tab, followLatestRun, latest?.run_id, runId, id, go]);

  const entryList = entries.data?.items ?? [];
  const skipInspectorEntry = skipInspectorEntryId
    ? entryList.find((e) => e.entry_id === skipInspectorEntryId)
    : undefined;
  const triggerSummary = summarizeWorkflowEntries(entryList, {
    workflowPaused: wf.paused,
    workflowArchived: wf.archived,
    loading: entries.isPending,
    error: Boolean(entries.error),
  });

  const triggerOverlay = useMemo(() => {
    const map = new Map<string, TriggerNodeOverlay>();
    for (const entry of entryList) {
      const state = describeEntryState(entry, {
        workflowPaused: wf.paused,
        workflowArchived: wf.archived,
      });
      map.set(entry.entry_id, {
        statusLabel: state.statusLabel,
        tone: state.tone,
        pulse: state.pulse,
        title: `${state.scheduleCompact} · ${state.triggerLine}`,
      });
    }
    return map;
  }, [entryList, wf.paused, wf.archived]);

  const hasLiveAllowed = entryList.some((entry) => entry.live_authorized);
  const hasLiveBlocked = entryList.some((entry) => !entry.live_authorized);
  const hasSimAllowed = entryList.some((entry) => entry.simulated_authorized);
  const hasSimBlocked = entryList.some((entry) => !entry.simulated_authorized);
  const permissionKnown = !!entries.data && !entries.error;
  const liveSubmission = permissionKnown
    ? submissionState(entryList, "live")
    : { label: entries.error ? "读取失败" : "读取中…", level: "none" as const, authorized: false };
  const simSubmission = permissionKnown
    ? submissionState(entryList, "simulated")
    : { label: entries.error ? "读取失败" : "读取中…", level: "none" as const, authorized: false };
  const canChangeSubmission = permissionKnown && !authorization.pending;
  const confirmAuth = typeof confirmState === "object" ? confirmState : undefined;
  const entryNamesById = new Map(entries.data?.items.map((e) => [e.entry_id, e.name]));
  const resolvedDeepRun = resolveDeepLinkedRun(runId, listedRun, fetchedRun, id);
  const baseRuns =
    resolvedDeepRun && !runList.some((r) => r.run_id === resolvedDeepRun.run_id)
      ? [resolvedDeepRun, ...runList]
      : runList;
  const entryFilteredRuns = entryFilter ? baseRuns.filter((r) => r.entry_id === entryFilter) : baseRuns;
  const runningRunsCount = entryFilteredRuns.filter((r) => r.status === "running").length;
  const isAttentionRun = (r: Run) =>
    r.status === "failed" || r.status === "timed_out" || r.status === "partial" || r.status === "interrupted";
  const attentionRunsCount = entryFilteredRuns.filter(isAttentionRun).length;
  const runNeedle = runQuery.trim().toLowerCase();
  const shownRuns = entryFilteredRuns.filter((r) => {
    if (runStatusFilter === "running" && r.status !== "running") return false;
    if (runStatusFilter === "attention" && !isAttentionRun(r)) return false;
    if (!runNeedle) return true;
    const entryName = entryNamesById.get(r.entry_id) ?? r.entry_id;
    return (
      r.run_id.toLowerCase().includes(runNeedle) ||
      shortId(r.run_id, "#").toLowerCase().includes(runNeedle) ||
      entryName.toLowerCase().includes(runNeedle) ||
      r.entry_id.toLowerCase().includes(runNeedle)
    );
  });
  const hasEntryFilter = (entries.data?.total ?? 0) > 1 || Boolean(entryFilter);
  const orphanFilter = entryFilter && !entryList.some((e) => e.entry_id === entryFilter) ? entryFilter : undefined;
  const hasActiveRunFilters = Boolean(entryFilter || runStatusFilter !== "all" || runNeedle);

  const activeRun = runId ? resolvedDeepRun : shownRuns[0];

  const runAction = async (a: "archive" | "restore" | "pause" | "resume") => {
    if (await action.run(id, a)) {
      onChanged();
      const message = {
        pause: "已暂停调度",
        resume: "已恢复调度",
        archive: "工作流已归档",
        restore: "工作流已恢复",
      }[a];
      toast.success(message, wf.name);
    }
  };

  const runAuthorize = async (
    environment: TradingEnvironment,
    next: boolean,
    entry?: EntryOverview,
  ): Promise<void> => {
    if (await authorization.run(environment, next, entry)) {
      void entries.refetch();
      onChanged();
      const envName = ENVIRONMENT_LABEL[environment];
      toast.success(
        entry
          ? next
            ? `已允许入口${envName}提交`
            : `已禁止入口${envName}提交`
          : next
            ? `已允许全部入口${envName}提交`
            : `已禁止全部入口${envName}提交`,
        entry?.name ?? wf.name,
      );
    }
  };

  const switchTab = (next: "orchestrate" | "runs") => {
    if (next === tab) return;
    if (next === "runs") {
      go(id, undefined, true);
    } else {
      go(id);
    }
  };

  const permissionSummary = (
    <>
      <span
        className={cn(
          "inline-flex items-center gap-1.5 whitespace-nowrap",
          liveSubmission.authorized ? "font-medium text-info-fg" : "text-muted-foreground",
        )}
      >
        <EnvironmentDot environment="live" authorized={liveSubmission.authorized} />
        <span>实盘：{liveSubmission.label}</span>
      </span>
      <span aria-hidden className="h-3 w-px flex-none bg-border-soft" />
      <span
        className={cn(
          "inline-flex items-center gap-1.5 whitespace-nowrap",
          simSubmission.authorized ? "font-medium text-sim-fg" : "text-muted-foreground",
        )}
      >
        <EnvironmentDot environment="simulated" authorized={simSubmission.authorized} />
        <span>模拟：{simSubmission.label}</span>
      </span>
    </>
  );

  const studioLeft = (
    <div className="flex min-w-0 items-center gap-1.5">
      <Tip content="返回工作流列表">
        <Button
          size="sm"
          variant="ghost"
          onClick={onBackToList}
          className="h-8 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="size-3.5" />
          <span className="hidden sm:inline">列表</span>
        </Button>
      </Tip>
      <span aria-hidden className="h-4 w-px flex-none bg-border-soft" />
      <StudioWorkflowSwitcher
        current={wf}
        workflows={allWorkflows}
        onSelect={onSelectWorkflow}
        onCreate={onCreateWorkflow}
      />
      <Tip content={`当前已发布修订：${wf.revision_id}`}>
        <span className="hidden flex-none rounded border border-border-soft bg-inset/65 px-1.5 py-0.5 font-mono text-2xs text-muted-foreground tabular-nums xl:inline-flex">
          {shortId(wf.revision_id, "r-")}
        </span>
      </Tip>
      {tab === "runs" && wf.has_draft && !wf.archived && (
        <Tip content="编排画布中有尚未发布的草稿；正式运行仍使用已发布修订">
          <Badge tone="draft" className="hidden flex-none lg:inline-flex">
            草稿未发布
          </Badge>
        </Tip>
      )}
      {wf.archived && <Badge tone="mute">已归档</Badge>}
    </div>
  );

  const hasRunning = runList.some((r) => r.status === "running");

  const studioCenter = (
    <div
      role="tablist"
      aria-label="工作室视图"
      onKeyDown={(e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        const nextTab = tab === "orchestrate" ? "runs" : "orchestrate";
        switchTab(nextTab);
        const tabs = e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]');
        tabs[nextTab === "orchestrate" ? 0 : 1]?.focus();
      }}
      className="inline-flex items-center gap-0.5 rounded-lg border border-border-soft/80 bg-inset p-0.5"
    >
      <button
        type="button"
        role="tab"
        aria-selected={tab === "orchestrate"}
        onClick={() => switchTab("orchestrate")}
        className={cn(
          "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-3 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
          tab === "orchestrate"
            ? "bg-card text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
            : "text-muted-foreground hover:text-foreground",
        )}
      >
        <Pencil aria-hidden className="size-3.5" />
        <span>编排</span>
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={tab === "runs"}
        onClick={() => switchTab("runs")}
        className={cn(
          "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-3 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
          tab === "runs"
            ? "bg-card text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
            : "text-muted-foreground hover:text-foreground",
        )}
      >
        {hasRunning ? (
          <StatusDot tone="live" pulse />
        ) : (
          <History aria-hidden className="size-3.5" />
        )}
        <span>运行记录</span>
        {runs.data && runs.data.total > 0 && <CountBadge value={runs.data.total} />}
      </button>
    </div>
  );

  const entriesTrigger = (
    <Tip
      side="bottom"
      align="end"
      className="max-w-none p-0"
      content={<TriggerHoverPreview summary={triggerSummary} />}
    >
      <Button
        size="sm"
        variant="secondary"
        aria-label="触发入口"
        onClick={() => {
          setSkipInspectorEntryId(undefined);
          setEntriesSheetOpen(true);
        }}
        className="h-8 gap-1.5 px-2.5 text-xs"
      >
        {triggerSummary.showPlayIcon ? (
          <Play aria-hidden className="size-3.5 flex-none text-muted-foreground" />
        ) : (
          <StatusDot tone={triggerSummary.tone} pulse={triggerSummary.pulse} />
        )}
        <span
          className={cn(
            tab === "runs"
              ? "hidden whitespace-nowrap xl:inline"
              : "hidden whitespace-nowrap 2xl:inline",
            triggerSummary.tabular && "font-mono tabular-nums",
          )}
        >
          {triggerSummary.capsuleLabel}
        </span>
        {entries.data && <CountBadge value={entries.data.total} />}
      </Button>
    </Tip>
  );

  const moreMenu = (
    <MoreMenu
      items={[
        ...(!wf.archived
          ? wf.run_state === "partial"
            ? [
                {
                  label: "全部恢复",
                  icon: <Play />,
                  disabled: action.pending,
                  onSelect: () => runAction("resume"),
                },
                {
                  label: "全部暂停",
                  icon: <Pause />,
                  disabled: action.pending,
                  onSelect: () => runAction("pause"),
                },
              ]
            : [
                {
                  label: wf.paused ? "恢复调度" : "暂停调度",
                  icon: wf.paused ? <Play /> : <Pause />,
                  disabled: action.pending,
                  onSelect: () => runAction(wf.paused ? "resume" : "pause"),
                },
              ]
          : []),
        { label: "改名…", icon: <PenLine />, onSelect: () => setForm("rename") },
        { label: "复制为新工作流…", icon: <Copy />, onSelect: () => setForm("copy") },
        ...(wf.archived
          ? [
              {
                label: "恢复工作流",
                icon: <RotateCcw />,
                disabled: action.pending,
                onSelect: () => runAction("restore"),
              },
            ]
          : [
              {
                label: "归档工作流…",
                icon: <Archive />,
                danger: true,
                disabled: action.pending,
                onSelect: () => setConfirmState("archive"),
              },
            ]),
      ]}
    />
  );

  const banners = (
    <>
      {wf.paused && !wf.archived && (
        <Banner
          tone="mute"
          action={
            <Button size="sm" variant="secondary" className="h-6 border-border-soft text-body hover:bg-accent" disabled={action.pending} onClick={() => runAction("resume")}>
              <Play />
              恢复调度
            </Button>
          }
        >
          全部入口已暂停：不按计划触发，也不能立即运行。恢复全部入口或单独恢复任一入口即可运行。
        </Banner>
      )}
      {wf.archived && (
        <Banner
          tone="mute"
          action={
            <Button size="sm" variant="ghost" className="h-6" disabled={action.pending} onClick={() => runAction("restore")}>
              <RotateCcw />
              恢复工作流
            </Button>
          }
        >
          已归档：不按计划触发且不能编辑图。恢复工作流后可继续使用。
        </Banner>
      )}
      <ErrorBanner error={action.error ?? authorization.error} className="mx-4 my-2" />
    </>
  );

  const dialogs = (
    <>
      <Sheet open={entriesSheetOpen} onOpenChange={setEntriesSheetOpen} side="right">
        <SheetContent className="flex w-[min(448px,94vw)] flex-col overflow-hidden p-0">
          <SheetHeader className="flex-none border-b border-border-soft bg-card px-4 py-3">
            <div className="flex items-center gap-2 pr-7">
              <SheetTitle className="text-sm font-semibold">触发入口与执行许可</SheetTitle>
              <span className="rounded border border-border-soft bg-inset/65 px-1.5 py-0.5 font-mono text-2xs text-muted-foreground tabular-nums">
                {shortId(wf.revision_id, "r-")}
              </span>
            </div>
            <SheetDescription className="text-2xs">
              按入口独立控制调度启停、手动运行与实盘/模拟交易许可；正式运行使用已发布修订。
            </SheetDescription>
          </SheetHeader>
          <SheetBody className="flex min-h-0 flex-1 flex-col overflow-hidden p-0">
            <EntriesSheetPanel
              wf={wf}
              entries={entries}
              entryList={entryList}
              skipEntry={skipInspectorEntry}
              onOpenSkip={(entry) => setSkipInspectorEntryId(entry.entry_id)}
              onCloseSkip={() => setSkipInspectorEntryId(undefined)}
              canChangeSubmission={canChangeSubmission}
              permissionSummary={permissionSummary}
              hasLiveBlocked={hasLiveBlocked}
              hasLiveAllowed={hasLiveAllowed}
              hasSimBlocked={hasSimBlocked}
              hasSimAllowed={hasSimAllowed}
              onBatchAuthorize={(environment, next) => {
                if (next) setConfirmState({ kind: "authorize", environment });
                else void runAuthorize(environment, false);
              }}
              onSubmissionChange={(entry, environment, next) => {
                if (next) setConfirmState({ kind: "authorize", environment, entry });
                else void runAuthorize(environment, false, entry);
              }}
              onOpenEdit={() => {
                setEntriesSheetOpen(false);
                go(id);
              }}
              onNavigateRun={(targetRunId) => {
                setEntriesSheetOpen(false);
                setRunStatusFilter("all");
                setRunQuery("");
                go(id, targetRunId);
              }}
              onRun={(run) => {
                if (entryFilter && entryFilter !== run.entry_id) setEntryFilter(undefined);
                setRunStatusFilter("all");
                setRunQuery("");
                runsPage.resetPage();
                void runs.refetch();
                setEntriesSheetOpen(false);
                go(id, run.run_id);
              }}
            />
          </SheetBody>
        </SheetContent>
      </Sheet>

      <WorkflowFormDialog
        open={form === "rename"}
        onOpenChange={(open) => !open && setForm(undefined)}
        title="重命名工作流"
        description="仅修改显示名称，不会产生新修订，也不影响现有调度或入口的提交许可。"
        submitLabel="保存名称"
        initial={wf.name}
        action={(name) => api.renameWorkflow(id, name)}
        onDone={(w) => {
          onChanged();
          toast.success("已更新工作流名称", w.name);
        }}
      />
      <WorkflowFormDialog
        open={form === "copy"}
        onOpenChange={(open) => !open && setForm(undefined)}
        title="复制为新工作流"
        description="副本会复制当前修订的节点图与触发设置；所有入口默认暂停且禁止提交，不继承轮次历史。"
        submitLabel="创建副本"
        initial={`${wf.name} 副本`}
        action={(name) => api.copyWorkflow(id, name)}
        onDone={(w) => {
          onChanged();
          toast.success("已创建工作流副本", w.name);
          go(w.workflow_id);
        }}
      />
      <ConfirmDialog
        open={confirmState === "archive"}
        onOpenChange={(open) => !open && setConfirmState(undefined)}
        tone="danger"
        title={`归档「${wf.name}」？`}
        description="归档后工作流不再按计划触发，也不能再编辑图；历史轮次与原单仍可查阅，随时可恢复。"
        confirmLabel="确认归档"
        pending={action.pending}
        onConfirm={() => runAction("archive")}
      />
      <ConfirmDialog
        open={!!confirmAuth}
        onOpenChange={(open) => !open && setConfirmState(undefined)}
        tone={confirmAuth?.environment === "live" ? "danger" : "default"}
        title={
          confirmAuth
            ? confirmAuth.entry
              ? `允许入口「${confirmAuth.entry.name}」${ENVIRONMENT_LABEL[confirmAuth.environment]}提交？`
              : `允许「${wf.name}」的全部入口${ENVIRONMENT_LABEL[confirmAuth.environment]}提交？`
            : ""
        }
        description={
          confirmAuth
            ? `${confirmAuth.entry ? "此入口" : "此工作流的所有入口"}后续触发的轮次可提交${ENVIRONMENT_LABEL[confirmAuth.environment]}委托；自动提交节点将直接执行，人工确认节点仍需确认。此操作不影响另一交易环境，也不会恢复已暂停的调度或入口。`
            : ""
        }
        confirmLabel={
          confirmAuth ? `确认允许${ENVIRONMENT_LABEL[confirmAuth.environment]}提交` : "确认允许提交"
        }
        pending={authorization.pending}
        onConfirm={() => {
          if (confirmAuth) return runAuthorize(confirmAuth.environment, true, confirmAuth.entry);
        }}
      />
    </>
  );

  if (tab === "orchestrate") {
    return (
      <>
        <Studio>
          <OrchestrateView
            wf={wf}
            initialNodeId={initialNodeId}
            nodeTypes={nodeTypes}
            onSaved={() => {
              onChanged();
              void entries.refetch();
            }}
            onClose={onBackToList}
            leaveGuard={leaveGuard}
            studioNav={{
              left: studioLeft,
              center: studioCenter,
              rightBefore: entriesTrigger,
              rightAfter: moreMenu,
            }}
            triggerOverlay={triggerOverlay}
            banners={banners}
          />
        </Studio>
        {dialogs}
      </>
    );
  }

  const runsCountLabel =
    runs.data && (runs.data.total > runList.length ? `${runList.length}/${runs.data.total}` : runs.data.total);

  const runsPanelAside = (
    <>
      {hasEntryFilter && (
        <Select
          value={entryFilter ?? null}
          items={[
            { value: null, label: "全部入口" },
            ...entryList.map((e) => ({ value: e.entry_id, label: e.name })),
            ...(orphanFilter ? [{ value: orphanFilter, label: orphanFilter }] : []),
          ]}
          onValueChange={(next) => setEntryFilter(next ?? undefined)}
        >
          <SelectTrigger
            size="sm"
            aria-label="按入口筛选轮次"
            className="h-6 w-auto max-w-[120px] gap-1 border-border-soft bg-card px-2 text-2xs shadow-none"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent align="end" className="min-w-[180px] max-w-[260px]">
            <SelectItem value={null}>全部入口</SelectItem>
            {entryList.map((e) => (
              <SelectItem key={e.entry_id} value={e.entry_id}>
                <span className="flex min-w-0 items-center gap-1.5">
                  <StatusDot tone={e.paused ? "mute" : "ok"} />
                  <span className="truncate">{e.name}</span>
                </span>
              </SelectItem>
            ))}
            {orphanFilter && (
              <SelectItem value={orphanFilter}>
                <span className="font-mono">{orphanFilter}</span>
              </SelectItem>
            )}
          </SelectContent>
        </Select>
      )}
      <RefreshButton
        tip="刷新轮次记录"
        aria-label="刷新轮次时间轴"
        refreshing={runs.isRefetching}
        onRefresh={() => refetchAll(runs)}
      />
    </>
  );

  const runsPanelBody =
    runs.isPending && !runs.data ? (
      <div className="space-y-2 p-3">
        <Skeleton className="h-5 w-16" />
        <Skeleton className="h-12 w-full rounded-lg" />
        <Skeleton className="h-12 w-full rounded-lg" />
        <Skeleton className="h-12 w-full rounded-lg" />
      </div>
    ) : (
      <>
        {(baseRuns.length > 0 || runsOrder !== "desc") && (
          <div className="flex flex-none flex-col gap-1.5 border-b border-border-soft bg-inset/35 px-2.5 py-1.5">
            {baseRuns.length > 0 && (
              <div className="flex items-center justify-between gap-1.5">
                <ToggleGroup
                  value={[runStatusFilter]}
                  onValueChange={(next) => {
                    const v = next[0] as "all" | "running" | "attention" | undefined;
                    if (v) setRunStatusFilter(v);
                  }}
                  aria-label="按状态筛选轮次"
                  className="w-full"
                >
                  <ToggleGroupItem value="all" className="h-6 flex-1 px-2 text-[11px]">
                    <span>全部</span>
                    <span className="font-mono text-[10px] text-faint tabular-nums">
                      {entryFilteredRuns.length}
                    </span>
                  </ToggleGroupItem>
                  {(runningRunsCount > 0 || runStatusFilter === "running") && (
                    <ToggleGroupItem value="running" className="h-6 flex-1 px-2 text-[11px]">
                      <StatusDot tone="live" pulse={runningRunsCount > 0} />
                      <span>运行中</span>
                      <span className="font-mono text-[10px] text-faint tabular-nums">
                        {runningRunsCount}
                      </span>
                    </ToggleGroupItem>
                  )}
                  <ToggleGroupItem value="attention" className="h-6 flex-1 px-2 text-[11px]">
                    <span>异常</span>
                    <span
                      className={cn(
                        "font-mono text-[10px] tabular-nums",
                        attentionRunsCount > 0 ? "font-semibold text-warn-fg" : "text-faint",
                      )}
                    >
                      {attentionRunsCount}
                    </span>
                  </ToggleGroupItem>
                </ToggleGroup>
              </div>
            )}
            <div className="flex items-center gap-1.5">
              {entryFilteredRuns.length >= 6 || Boolean(runQuery) ? (
                <div className="relative min-w-0 flex-1">
                  <Search
                    aria-hidden
                    className="pointer-events-none absolute top-1/2 left-2 size-3 -translate-y-1/2 text-faint"
                  />
                  <Input
                    aria-label="搜索轮次记录"
                    placeholder="搜轮次号或入口…"
                    value={runQuery}
                    onChange={(e) => setRunQuery(e.target.value)}
                    className="h-6.5 bg-card pr-6 pl-6.5 text-2xs shadow-none"
                  />
                  {runQuery && (
                    <button
                      type="button"
                      aria-label="清空轮次搜索"
                      onClick={() => setRunQuery("")}
                      className="absolute top-1/2 right-1.5 grid size-4 -translate-y-1/2 place-items-center rounded text-faint hover:text-foreground"
                    >
                      <X className="size-3" />
                    </button>
                  )}
                </div>
              ) : (
                <span className="flex-1 text-2xs text-faint">排序</span>
              )}
              <SortOrderToggle
                size="xs"
                className="shrink-0"
                ascLabel="最早在前"
                descLabel="最新在前"
                order={runsOrder}
                onChange={setRunsOrder}
              />
            </div>
          </div>
        )}
        <RunList
          runs={shownRuns}
          currentId={activeRun?.run_id}
          revisionId={wf.revision_id}
          entryNames={entryNamesById}
          onSelect={(targetRunId) => {
            setFollowLatestRun(false);
            go(id, targetRunId);
            if (compactRuns) setRunsSheetOpen(false);
          }}
        />
        <PollStatus
          poll={{ error: runs.error, loading: runs.isPending }}
          compact
          empty={hasActiveRunFilters && baseRuns.length ? "无匹配轮次" : "尚无运行轮次"}
          emptyHint={
            hasActiveRunFilters && baseRuns.length
              ? "当前筛选条件下暂无执行记录"
              : "点击右上角「触发入口」立即运行第一轮"
          }
          emptyAction={
            hasActiveRunFilters && baseRuns.length ? (
              <Button
                size="sm"
                variant="secondary"
                className="h-6 px-2 text-2xs"
                onClick={() => {
                  setEntryFilter(undefined);
                  setRunStatusFilter("all");
                  setRunQuery("");
                }}
              >
                重置筛选
              </Button>
            ) : undefined
          }
          count={shownRuns.length}
        />
        {runs.data && (
          <PaginationBar
            density="compact"
            className="flex-none"
            page={runsPage.page}
            pageSize={runsPage.pageSize}
            total={runs.data.total}
            itemCount={runList.length}
            pageSizeOptions={[20, 50, 100]}
            unitLabel="轮"
            disabled={runs.isPlaceholderData}
            onPageChange={runsPage.setPage}
            onPageSizeChange={runsPage.setPageSize}
          />
        )}
      </>
    );

  return (
    <>
      <Studio>
        <header className="flex min-h-[48px] flex-none flex-wrap items-center gap-x-2 gap-y-1.5 border-b border-border bg-card px-3 py-1.5 sm:px-4">
          {studioLeft}
          <div className="mx-auto flex flex-none items-center">{studioCenter}</div>
          <div className="flex flex-none items-center gap-1.5 sm:gap-2">
            {!wf.archived && entryList.length > 0 ? (
              <DropdownMenu>
                <Tip content="点击按环境批量调整全部入口提交许可">
                  <DropdownMenuTrigger
                    render={
                      <button
                        type="button"
                        aria-label="提交许可"
                        disabled={!canChangeSubmission}
                        className="hidden h-8 shrink-0 cursor-pointer items-center gap-2 overflow-hidden rounded-md border border-border-soft bg-inset/60 px-2.5 text-2xs text-body transition-colors hover:border-border hover:bg-accent/70 hover:text-foreground disabled:pointer-events-none disabled:opacity-50 xl:inline-flex"
                      >
                        {permissionSummary}
                        <ChevronDown aria-hidden className="size-3 flex-none text-faint" />
                      </button>
                    }
                  />
                </Tip>
                <DropdownMenuContent align="end">
                  {hasLiveBlocked && (
                    <DropdownMenuItem
                      onClick={() => setConfirmState({ kind: "authorize", environment: "live" })}
                    >
                      <ShieldCheck />
                      全部允许实盘提交
                    </DropdownMenuItem>
                  )}
                  {hasLiveAllowed && (
                    <DropdownMenuItem onClick={() => void runAuthorize("live", false)}>
                      <ShieldOff />
                      全部禁止实盘提交
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuSeparator />
                  {hasSimBlocked && (
                    <DropdownMenuItem
                      onClick={() => setConfirmState({ kind: "authorize", environment: "simulated" })}
                    >
                      <ShieldCheck />
                      全部允许模拟提交
                    </DropdownMenuItem>
                  )}
                  {hasSimAllowed && (
                    <DropdownMenuItem onClick={() => void runAuthorize("simulated", false)}>
                      <ShieldOff />
                      全部禁止模拟提交
                    </DropdownMenuItem>
                  )}
                </DropdownMenuContent>
              </DropdownMenu>
            ) : !wf.archived ? (
              <div className="hidden h-8 shrink-0 items-center gap-2 overflow-hidden rounded-md border border-border-soft bg-inset/45 px-2.5 text-2xs text-muted-foreground xl:inline-flex">
                {permissionSummary}
              </div>
            ) : null}
            {entriesTrigger}
            {moreMenu}
          </div>
        </header>

        {banners}

        <div className="flex min-h-0 flex-1 overflow-hidden">
          {!compactRuns && (
            <aside
              aria-label="轮次记录列表"
              className="flex w-[276px] flex-none flex-col border-r border-border-soft bg-card lg:w-[296px]"
            >
              <PanelHeader title="轮次记录" count={runsCountLabel} aside={runsPanelAside} />
              {runsPanelBody}
            </aside>
          )}

          <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
            {compactRuns && (
              <div
                role="region"
                aria-label="轮次切换栏"
                className="flex h-9 flex-none items-center justify-between gap-2 border-b border-border-soft bg-inset/50 px-3"
              >
                <Button
                  size="sm"
                  variant="secondary"
                  aria-label="轮次记录"
                  onClick={() => setRunsSheetOpen(true)}
                  className="h-7 shrink-0 gap-1.5 px-2 text-xs"
                >
                  <History aria-hidden className="size-3.5 text-muted-foreground" />
                  <span>轮次记录</span>
                  {runsCountLabel !== undefined && <CountBadge value={runsCountLabel} />}
                </Button>
                {activeRun ? (
                  (() => {
                    const [, runTone] = RUN_STATUS[activeRun.status];
                    const entryLabel = resolveEntryLabel(entryNamesById, activeRun.entry_id);
                    return (
                      <div className="flex min-w-0 items-center gap-1.5 text-2xs text-muted-foreground">
                        <StatusDot tone={runTone} pulse={runTone === "live"} className="flex-none" />
                        <span
                          className={cn(
                            "truncate font-medium text-foreground",
                            !entryLabel.resolved && "font-mono",
                          )}
                        >
                          {entryLabel.label}
                        </span>
                        <span className="flex-none font-mono tabular-nums">
                          {beijingTime(activeRun.started_at)}
                        </span>
                        <span className="hidden flex-none font-mono text-faint tabular-nums sm:inline">
                          {shortId(activeRun.run_id, "#")}
                        </span>
                      </div>
                    );
                  })()
                ) : (
                  <span className="truncate text-2xs text-faint">未选择轮次</span>
                )}
              </div>
            )}
            {activeRun ? (
              <RunHistory
                key={activeRun.run_id}
                run={activeRun}
                initialNodeId={initialNodeId}
                kindName={kindName}
                catalog={catalog}
                currentRevisionId={wf.revision_id}
                followLatest={followLatestRun}
                latestRunId={latest?.run_id}
                onToggleFollowLatest={(next) => {
                  setFollowLatestRun(next);
                  if (next && latest && latest.run_id !== activeRun.run_id) {
                    go(id, latest.run_id);
                  }
                }}
              />
            ) : runId ? (
              <div className="relative grid flex-1 place-items-center p-6">
                {selectedRun.isPending && !listedRun ? (
                  <RunSkeleton />
                ) : (
                  <EmptyState
                    icon={History}
                    tone={selectedRun.error ? "warn" : "mute"}
                    title={selectedRun.error ? "轮次读取失败" : "未找到此工作流的轮次"}
                    description={selectedRun.error?.problem.message ?? `轮次 ${runId} 不存在或不属于当前工作流。`}
                    action={
                      <Button size="sm" variant="secondary" onClick={() => go(id, undefined, true)}>
                        返回轮次记录
                      </Button>
                    }
                  />
                )}
              </div>
            ) : (
              <div className="grid flex-1 place-items-center p-6">
                <EmptyState
                  icon={History}
                  tone="mute"
                  title="尚无正式运行轮次"
                  description="在「编排」中搭建并发布节点图后，可在触发入口中手动触发或等待定时/事件调度执行。"
                  action={
                    <div className="flex items-center gap-2">
                      <Button size="sm" variant="secondary" onClick={() => go(id)}>
                        <Pencil />
                        回到编排
                      </Button>
                      {!wf.archived && (
                        <Button size="sm" variant="primary" onClick={() => setEntriesSheetOpen(true)}>
                          <Play />
                          打开触发入口
                        </Button>
                      )}
                    </div>
                  }
                />
              </div>
            )}
          </main>
        </div>
      </Studio>
      {compactRuns && (
        <Sheet open={runsSheetOpen} onOpenChange={setRunsSheetOpen} side="left">
          <SheetContent className="flex w-[min(320px,90vw)] flex-col overflow-hidden p-0">
            <SheetHeader className="flex-none border-b border-border-soft bg-card px-4 py-3">
              <div className="flex items-center gap-2 pr-7">
                <SheetTitle className="text-sm font-semibold">轮次记录</SheetTitle>
                {runsCountLabel !== undefined && <CountBadge value={runsCountLabel} />}
              </div>
              <SheetDescription className="sr-only">
                按入口、状态筛选或搜索运行轮次并切换回放画布
              </SheetDescription>
              <div className="mt-2 flex items-center justify-end gap-1.5">
                {runsPanelAside}
              </div>
            </SheetHeader>
            <SheetBody className="flex min-h-0 flex-1 flex-col overflow-hidden p-0">
              {runsPanelBody}
            </SheetBody>
          </SheetContent>
        </Sheet>
      )}
      {dialogs}
    </>
  );
}

