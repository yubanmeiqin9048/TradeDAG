import { keepPreviousData, useQuery, type UseQueryResult } from "@tanstack/react-query";
import {
  ArrowLeft,
  ChevronDown,
  ChevronRight,
  Clock,
  PanelRightOpen,
  Pause,
  Pencil,
  Play,
  RotateCcw,
  Search,
  ShieldCheck,
  ShieldOff,
  X,
} from "lucide-react";
import { useState, type ReactNode, type RefObject } from "react";

import { ApiError } from "@/shared/api/client";
import { queryKeys, revisionQueryOptions } from "@/shared/api/queries";
import {
  api,
  type EntryEvent,
  type EntryEventStatus,
  type EntryOverview,
  type NodeType,
  type Page,
  type Run,
  type TradingEnvironment,
  type Workflow,
} from "@/shared/api/resources";
import { EnvironmentDot } from "@/shared/components/environment-pill";
import { isUncertain, useAction, useCommand } from "@/shared/hooks/use-command";
import {
  describeEntryState,
  formatScheduleFull,
  formatSkipReason,
} from "@/shared/lib/entry-summary";
import { beijingDateTime, beijingTime, shortId } from "@/shared/lib/format";
import { type Tone } from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/shared/ui/collapsible";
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
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { Switch } from "@/shared/ui/switch";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { toast } from "@/shared/ui/toast";
import { Tip } from "@/shared/ui/tooltip";

import { GraphEditor, type LeaveGuard, type StudioEditorNav } from "@/features/workflow-editor";
import { type TriggerNodeOverlay } from "@/features/workflow-editor/canvas";
import { PollStatus } from "./run-members";
import { RunSkeleton, useWorkflowNavigation } from "./workflow-navigation";

const scheduleText = formatScheduleFull;
const skipReason = formatSkipReason;

export function PanelHeader({
  title,
  count,
  aside,
}: {
  title: string;
  count?: ReactNode;
  aside?: ReactNode;
}) {
  return (
    <header className="flex h-10 flex-none items-center gap-2 border-b border-border-soft bg-inset px-3">
      <div className="flex min-w-0 items-center gap-2">
        <h2 className="flex-none text-xs font-semibold text-body">{title}</h2>
        {count !== undefined && count !== 0 && (
          typeof count === "number" || typeof count === "string"
            ? <CountBadge value={count} />
            : <span className="font-mono text-2xs text-faint">{count}</span>
        )}
      </div>
      {aside && <div className="ml-auto flex flex-none items-center gap-1 text-2xs text-faint">{aside}</div>}
    </header>
  );
}

const EVENT_STATUS_META: Record<EntryEventStatus, { label: string; tone: Tone }> = {
  queued: { label: "排队中", tone: "live" },
  dispatched: { label: "已派发", tone: "ok" },
  deduped: { label: "已去重", tone: "mute" },
  expired: { label: "已过期", tone: "warn" },
  loop_blocked: { label: "防循环阻断", tone: "fail" },
};

function EntryEventHistory({
  id,
  entry,
  onNavigateRun,
}: {
  id: string;
  entry: EntryOverview;
  onNavigateRun?: (runId: string) => void;
}) {
  const go = useWorkflowNavigation();
  const events = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.workflows.entryEvents(id, entry.entry_id, {
        queued: entry.queued_event_count,
        loopBlocked: entry.loop_blocked_event_count,
        latestEventId: entry.latest_event?.event_id,
      }),
      queryFn: (s) => api.entryEvents(id, entry.entry_id, { offset: 0, limit: 20 }, s),
      topics: ["runs"],
    }),
  );
  const openRun = (targetRunId: string) => {
    if (onNavigateRun) onNavigateRun(targetRunId);
    else go(id, targetRunId);
  };
  return (
    <div className="rounded-lg border border-border-soft/80 bg-inset/55 text-2xs" data-testid="entry-event-history">
      {events.isPending && !events.data ? (
        <div className="space-y-1.5 p-2.5">
          <Skeleton className="h-5 w-full" />
        </div>
      ) : (
        <PollStatus poll={{ error: events.error, loading: events.isPending }} compact empty="暂无事件记录" count={events.data?.items.length} />
      )}
      <ul className="divide-y divide-border-soft">
        {events.data?.items.map((item: EntryEvent) => {
          const meta = EVENT_STATUS_META[item.status];
          return (
            <li key={item.event_id} className="flex flex-col gap-1 px-2.5 py-1.5">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                <Badge tone={meta.tone}>{meta.label}</Badge>
                <span className="font-mono text-body tabular-nums">{beijingDateTime(item.event_time)}</span>
                {item.securities.length > 0 && (
                  <span className="font-mono text-muted-foreground">
                    {item.securities.map((s) => s.code).join("、")}
                  </span>
                )}
                {item.dedup_count > 0 && (
                  <span className="text-faint">去重忽略 {item.dedup_count} 次</span>
                )}
                {item.run_id && (
                  <Button
                    size="sm"
                    variant="ghost"
                    className="ml-auto h-6"
                    onClick={() => openRun(item.run_id!)}
                  >
                    查看轮次 {shortId(item.run_id)}
                  </Button>
                )}
              </div>
              {item.reason && <p className="text-muted-foreground">{item.reason}</p>}
              {item.status === "loop_blocked" && item.chain_path.length > 0 && (
                <p className="font-mono text-[10px] text-faint">路径：{item.chain_path.join(" → ")}</p>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function SkipHistory({
  id,
  entry,
  pageSize = 10,
  onOpenDrawer,
  onNavigateRun,
}: {
  id: string;
  entry: EntryOverview;
  pageSize?: number;
  onOpenDrawer?: () => void;
  onNavigateRun?: (runId: string) => void;
}) {
  const [order, setOrder] = useState<SortOrder>("desc");
  const {
    page,
    pageSize: currentPageSize,
    offset,
    setPage,
    setPageSize,
  } = usePagination({
    initialPageSize: pageSize,
    scopeKey: JSON.stringify([id, entry.entry_id, order]),
  });
  const go = useWorkflowNavigation();
  const history = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.workflows.entrySkips(id, entry.entry_id, {
        offset,
        limit: currentPageSize,
        order,
        skipCount: entry.skip_count,
      }),
      queryFn: (s) => api.entrySkips(id, entry.entry_id, { offset, limit: currentPageSize, order }, s),
      topics: ["runs"],
    }),
    placeholderData: keepPreviousData,
  });
  const openRun = (targetRunId: string) => {
    if (onNavigateRun) onNavigateRun(targetRunId);
    else go(id, targetRunId);
  };
  return (
    <div className="rounded-lg border border-border-soft/80 bg-inset/55 text-2xs">
      {(entry.skip_count > 0 || (history.data?.items.length ?? 0) > 0) && (
        <div className="flex items-center justify-between gap-2 border-b border-border-soft px-2.5 py-1">
          <span className="text-faint">跳过记录</span>
          <SortOrderToggle
            size="xs"
            ascLabel="最早在前"
            descLabel="最新在前"
            order={order}
            onChange={setOrder}
          />
        </div>
      )}
      {history.isPending && !history.data ? (
        <div className="space-y-1.5 p-2.5">
          <Skeleton className="h-5 w-full" />
          <Skeleton className="h-5 w-4/5" />
        </div>
      ) : (
        <PollStatus poll={{ error: history.error, loading: history.isPending }} compact empty="暂无跳过记录" count={history.data?.items.length} />
      )}
      <ul className="divide-y divide-border-soft">
        {history.data?.items.map((item) => (
          <li key={item.scheduled_at} className="flex min-h-8 flex-wrap items-center gap-x-2 px-2.5 py-1">
            <span className="font-mono text-body tabular-nums">{beijingDateTime(item.scheduled_at)}</span>
            <span className="text-muted-foreground">{skipReason(item)}</span>
            {item.current_run_id && (
              <Button size="sm" variant="ghost" className="ml-auto h-6" onClick={() => openRun(item.current_run_id!)}>
                查看当时轮次 {shortId(item.current_run_id)}
              </Button>
            )}
          </li>
        ))}
      </ul>
      <PaginationBar
        density="compact"
        page={page}
        pageSize={currentPageSize}
        total={entry.skip_count}
        itemCount={history.data?.items.length}
        pageSizeOptions={[10, 20, 30, 50]}
        onPageChange={setPage}
        onPageSizeChange={setPageSize}
        leadingExtra={
          onOpenDrawer ? (
            <button
              type="button"
              onClick={onOpenDrawer}
              className="inline-flex cursor-pointer items-center gap-1 text-2xs font-medium text-foreground hover:underline"
            >
              <PanelRightOpen className="size-3" />
              抽屉查看全部（{entry.skip_count}）
            </button>
          ) : undefined
        }
      />
    </div>
  );
}

export function EntriesSheetPanel({
  wf,
  entries,
  entryList,
  skipEntry,
  onOpenSkip,
  onCloseSkip,
  canChangeSubmission,
  permissionSummary,
  hasLiveBlocked,
  hasLiveAllowed,
  hasSimBlocked,
  hasSimAllowed,
  onBatchAuthorize,
  onSubmissionChange,
  onOpenEdit,
  onNavigateRun,
  onRun,
}: {
  wf: Workflow;
  entries: UseQueryResult<Page<EntryOverview>, ApiError>;
  entryList: EntryOverview[];
  skipEntry?: EntryOverview;
  onOpenSkip: (entry: EntryOverview) => void;
  onCloseSkip: () => void;
  canChangeSubmission: boolean;
  permissionSummary: ReactNode;
  hasLiveBlocked: boolean;
  hasLiveAllowed: boolean;
  hasSimBlocked: boolean;
  hasSimAllowed: boolean;
  onBatchAuthorize: (environment: TradingEnvironment, next: boolean) => void;
  onSubmissionChange: (entry: EntryOverview, environment: TradingEnvironment, next: boolean) => void;
  onOpenEdit: () => void;
  onNavigateRun: (runId: string) => void;
  onRun: (run: Run) => void;
}) {
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const showSearch = entryList.length >= 6;
  const shownEntries = showSearch && needle
    ? entryList.filter((e) => e.name.toLowerCase().includes(needle))
    : entryList;

  const runningCount = entryList.filter((e) => e.current_run_id).length;
  const liveAllowedCount = entryList.filter((e) => e.live_authorized).length;
  const simAllowedCount = entryList.filter((e) => e.simulated_authorized).length;
  const pausedCount = entryList.filter((e) => e.paused).length;
  const summaryParts: string[] = [];
  if (runningCount > 0) summaryParts.push(`${runningCount} 运行中`);
  else {
    if (liveAllowedCount > 0) summaryParts.push(`${liveAllowedCount} 实盘允许`);
    if (simAllowedCount > 0) summaryParts.push(`${simAllowedCount} 模拟允许`);
    if (pausedCount > 0) summaryParts.push(`${pausedCount} 暂停`);
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-card">
      {skipEntry ? (
        <section aria-label={`跳过记录 · ${skipEntry.name}`} className="flex min-h-0 flex-1 flex-col bg-card">
          <div className="flex flex-none items-center gap-2 border-b border-border-soft px-3 py-2">
            <Button size="sm" variant="ghost" onClick={onCloseSkip} className="h-6 gap-1 px-1.5 text-2xs">
              <ArrowLeft className="size-3" />
              返回触发入口
            </Button>
            <span className="min-w-0 truncate text-xs font-medium text-foreground">
              跳过记录 · {skipEntry.name}
            </span>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-3">
            <SkipHistory
              id={wf.workflow_id}
              entry={skipEntry}
              pageSize={30}
              onNavigateRun={(targetRunId) => {
                onCloseSkip();
                onNavigateRun(targetRunId);
              }}
            />
          </div>
        </section>
      ) : (
        <section aria-label="触发入口" className="flex min-h-0 flex-1 flex-col bg-card">
          <header className="flex flex-none flex-col gap-2 border-b border-border-soft bg-inset/45 px-3.5 py-2.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2">
                <h2 className="flex-none text-xs font-semibold text-body">触发入口</h2>
                {entries.data?.total !== undefined && entries.data.total !== 0 && (
                  <CountBadge value={entries.data.total} />
                )}
                {summaryParts.length > 0 && (
                  <span
                    className={cn(
                      "truncate text-2xs font-normal",
                      runningCount > 0 ? "text-foreground" : "text-faint",
                    )}
                  >
                    {summaryParts.join(" · ")}
                  </span>
                )}
              </div>
              {!wf.archived && entryList.length > 0 && (
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={
                      <Button
                        size="sm"
                        variant="secondary"
                        aria-label="批量提交许可"
                        disabled={!canChangeSubmission}
                        className="h-6 flex-none gap-1 px-2 text-2xs"
                      >
                        <span>批量许可</span>
                        <ChevronDown aria-hidden className="size-3 text-faint" />
                      </Button>
                    }
                  />
                  <DropdownMenuContent align="end">
                    {hasLiveBlocked && (
                      <DropdownMenuItem onClick={() => onBatchAuthorize("live", true)}>
                        <ShieldCheck />
                        全部允许实盘提交
                      </DropdownMenuItem>
                    )}
                    {hasLiveAllowed && (
                      <DropdownMenuItem onClick={() => onBatchAuthorize("live", false)}>
                        <ShieldOff />
                        全部禁止实盘提交
                      </DropdownMenuItem>
                    )}
                    <DropdownMenuSeparator />
                    {hasSimBlocked && (
                      <DropdownMenuItem onClick={() => onBatchAuthorize("simulated", true)}>
                        <ShieldCheck />
                        全部允许模拟提交
                      </DropdownMenuItem>
                    )}
                    {hasSimAllowed && (
                      <DropdownMenuItem onClick={() => onBatchAuthorize("simulated", false)}>
                        <ShieldOff />
                        全部禁止模拟提交
                      </DropdownMenuItem>
                    )}
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </div>
            {!wf.archived && entryList.length > 0 && (
              <div className="flex min-w-0 flex-wrap items-center gap-2 rounded-md border border-border-soft bg-card/85 px-2.5 py-1.5 text-2xs">
                {permissionSummary}
              </div>
            )}
          </header>
          {entries.isPending && !entries.data ? (
            <div className="space-y-2 p-3">
              <Skeleton className="h-16 w-full rounded-md" />
              <Skeleton className="h-16 w-full rounded-md" />
            </div>
          ) : entryList.length > 0 ? (
            <>
              {showSearch && (
                <div className="relative flex-none border-b border-border-soft bg-background px-2.5 py-1.5">
                  <Search
                    aria-hidden
                    className="pointer-events-none absolute top-1/2 left-4.5 size-3 -translate-y-1/2 text-faint"
                  />
                  <Input
                    aria-label="筛选触发入口"
                    placeholder="按名称筛选入口…"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    className="h-6.5 pr-6 pl-6.5 text-2xs shadow-none"
                  />
                  {query && (
                    <button
                      type="button"
                      aria-label="清空入口筛选"
                      onClick={() => setQuery("")}
                      className="absolute top-1/2 right-4 grid size-4 -translate-y-1/2 place-items-center rounded text-faint hover:text-foreground"
                    >
                      <X className="size-3" />
                    </button>
                  )}
                </div>
              )}
              {shownEntries.length > 0 ? (
                <div className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
                  {shownEntries.map((entry) => (
                    <EntryRow
                      key={entry.entry_id}
                      wf={wf}
                      entry={entry}
                      refresh={() => void entries.refetch()}
                      canChangeSubmission={canChangeSubmission}
                      onSubmissionChange={(environment, next) => onSubmissionChange(entry, environment, next)}
                      onOpenSkipDrawer={() => onOpenSkip(entry)}
                      onNavigateRun={onNavigateRun}
                      onRun={onRun}
                    />
                  ))}
                </div>
              ) : (
                <p className="px-3 py-4 text-center text-2xs text-faint">没有匹配的触发入口</p>
              )}
            </>
          ) : (
            <div className="flex flex-col gap-2 px-3 py-3">
              <span className="text-2xs leading-relaxed text-muted-foreground">
                {entries.error ? entries.error.problem.message : "尚无触发入口 · 在编排画布中添加触发入口并发布修订"}
              </span>
              {!wf.archived && !entries.error && (
                <Button size="sm" variant="secondary" className="self-start" onClick={onOpenEdit}>
                  <Pencil />
                  回到编排添加
                </Button>
              )}
            </div>
          )}
        </section>
      )}
    </div>
  );
}

function EntryRow({
  wf,
  entry,
  refresh,
  canChangeSubmission,
  onSubmissionChange,
  onOpenSkipDrawer,
  onNavigateRun,
  onRun,
}: {
  wf: Workflow;
  entry: EntryOverview;
  refresh: () => void;
  canChangeSubmission: boolean;
  onSubmissionChange: (environment: TradingEnvironment, next: boolean) => void;
  onOpenSkipDrawer: () => void;
  onNavigateRun: (runId: string) => void;
  onRun: (run: Run) => void;
}) {
  const id = wf.workflow_id;
  const action = useAction(api.entryAction);
  const storageKey = `workbench.trigger.${JSON.stringify([id, entry.entry_id])}`;
  const [original, setOriginal] = useState<{ key: string; revision: string } | null>(() => {
    const saved = sessionStorage.getItem(storageKey);
    return saved ? JSON.parse(saved) : null;
  });
  const trigger = useCommand(async (newKey: string) => {
    const command = original ?? { key: newKey, revision: wf.revision_id };
    const receipt = JSON.stringify(command);
    sessionStorage.setItem(storageKey, receipt);
    setOriginal(command);
    const clear = () => {
      if (sessionStorage.getItem(storageKey) === receipt) sessionStorage.removeItem(storageKey);
      setOriginal(null);
    };
    try {
      const run = await api.triggerRun(command.key, id, entry.entry_id, command.revision);
      clear();
      return run;
    } catch (error) {
      if (error instanceof ApiError && !isUncertain(error)) clear();
      throw error;
    }
  });
  const busyRunId = trigger.error?.problem.current_run_id;

  const isEventEntry = entry.schedule.mode === "watchlist_event" || entry.schedule.mode === "order_event";
  const canRun = !isEventEntry && !trigger.pending && (!!original || (!wf.archived && !entry.paused));
  const scheduleLabel = scheduleText(entry.schedule);
  const entryState = describeEntryState(entry, {
    workflowPaused: wf.paused,
    workflowArchived: wf.archived,
  });
  const runDisabledReason = isEventEntry
    ? "事件触发入口由股票池变化或委托事件驱动，请在编排页使用事件样本试运行"
    : wf.archived
      ? "工作流已归档，恢复后方可运行"
      : entry.paused && !original
        ? "该入口已暂停，请先点击右下角「恢复入口」"
        : undefined;

  return (
    <section
      aria-label={entry.name}
      className="px-3.5 py-2.5 transition-colors hover:bg-inset/45"
    >
      <Collapsible>
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5">
            <StatusDot tone={entryState.tone} pulse={entryState.pulse} />
            <Tip content={entry.name}>
              <strong className="min-w-0 truncate text-xs font-semibold text-foreground">{entry.name}</strong>
            </Tip>
            {entryState.kind === "running" ? (
              <Badge tone="live" className="h-4 flex-none px-1.5 text-[10px]">
                运行中
              </Badge>
            ) : entryState.kind === "paused" ? (
              <Badge tone="mute" className="h-4 flex-none px-1.5 text-[10px]">
                已暂停
              </Badge>
            ) : entryState.kind === "blocked" ? (
              <Badge tone="warn" className="h-4 flex-none px-1.5 text-[10px]">
                受阻
              </Badge>
            ) : (
              <span className="flex-none text-2xs text-faint">{entryState.statusLabel}</span>
            )}
          </div>
          <Tip content={runDisabledReason}>
            <span className="inline-flex flex-none">
              <Button
                size="sm"
                variant="secondary"
                className="h-6 flex-none px-2 text-2xs"
                disabled={!canRun}
                pending={trigger.pending}
                onClick={async () => {
                  const run = await trigger.run();
                  if (run) {
                    toast.success("已发起手动运行", `${entry.name} · 轮次 ${shortId(run.run_id, "#")}`);
                    onRun(run);
                  }
                }}
              >
                {!trigger.pending && <Play className={cn(canRun && "text-foreground")} />}
                {trigger.pending ? "请求中…" : original ? "按原身份重试" : "立即运行"}
              </Button>
            </span>
          </Tip>
        </div>

        <div className="mt-1 space-y-0.5 pl-3 text-2xs leading-snug text-muted-foreground">
          <Tip content={scheduleLabel}>
            <div className="truncate">{scheduleLabel}</div>
          </Tip>
          {!isEventEntry && entry.schedule.mode !== "manual" && (
            <div className="flex items-center gap-1 font-mono text-faint tabular-nums">
              <Clock aria-hidden className="size-3 flex-none" />
              <span className={cn("truncate", entry.next_scheduled_at && "font-medium text-body")}>
                下次预定（北京）{" "}
                {entry.next_scheduled_at
                  ? beijingDateTime(entry.next_scheduled_at)
                  : entry.schedule_problem ?? "暂无"}
              </span>
            </div>
          )}
          {isEventEntry && (
            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 pt-0.5">
              {(entry.queued_event_count ?? 0) > 0 && (
                <Badge tone="live">排队 {entry.queued_event_count}</Badge>
              )}
              {(entry.loop_blocked_event_count ?? 0) > 0 && (
                <Badge tone="fail">防循环阻断 {entry.loop_blocked_event_count}</Badge>
              )}
              <CollapsibleTrigger className="group inline-flex min-w-0 cursor-pointer items-center gap-0.5 text-body hover:underline">
                <span className="truncate">
                  {entry.latest_event
                    ? `最近事件 · ${EVENT_STATUS_META[entry.latest_event.status].label}`
                    : "查看事件队列与历史"}
                </span>
                <ChevronRight
                  aria-hidden
                  className="size-3 flex-none transition-transform group-data-panel-open:rotate-90"
                />
              </CollapsibleTrigger>
            </div>
          )}
          {(entry.current_run_id || entry.latest_skip) && (
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 pt-0.5">
              {entry.current_run_id && (
                <button
                  type="button"
                  onClick={() => onNavigateRun(entry.current_run_id!)}
                  className="inline-flex shrink-0 items-center gap-1.5 font-medium whitespace-nowrap text-foreground hover:underline"
                >
                  <StatusDot tone="live" pulse />
                  当前轮次 {shortId(entry.current_run_id)}
                </button>
              )}
              {entry.latest_skip && (
                <CollapsibleTrigger className="group inline-flex min-w-0 cursor-pointer items-center gap-0.5 text-body hover:underline">
                  <span className="truncate">
                    跳过 {entry.skip_count} 次 · 最近 {beijingTime(entry.latest_skip.scheduled_at)}{" "}
                    {skipReason(entry.latest_skip)}
                  </span>
                  <ChevronRight
                    aria-hidden
                    className="size-3 flex-none transition-transform group-data-panel-open:rotate-90"
                  />
                </CollapsibleTrigger>
              )}
            </div>
          )}
        </div>

        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 pl-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex items-center gap-1.5">
              <Switch
                size="sm"
                aria-label="允许实盘提交"
                checked={entry.live_authorized}
                disabled={wf.archived || !canChangeSubmission}
                onCheckedChange={(next) => onSubmissionChange("live", next)}
              />
              <span
                className={cn(
                  "inline-flex h-5 shrink-0 items-center gap-1 rounded-md border px-1.5 text-2xs font-medium whitespace-nowrap transition-colors",
                  entry.live_authorized
                    ? "border-primary/35 bg-primary/[0.08] text-info-fg"
                    : "border-border-soft bg-inset/60 text-muted-foreground",
                )}
              >
                <EnvironmentDot environment="live" authorized={entry.live_authorized} />
                <span>实盘：{entry.live_authorized ? "允许" : "禁止"}</span>
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <Switch
                size="sm"
                aria-label="允许模拟提交"
                checked={entry.simulated_authorized}
                disabled={wf.archived || !canChangeSubmission}
                onCheckedChange={(next) => onSubmissionChange("simulated", next)}
              />
              <span
                className={cn(
                  "inline-flex h-5 shrink-0 items-center gap-1 rounded-md border px-1.5 text-2xs font-medium whitespace-nowrap transition-colors",
                  entry.simulated_authorized
                    ? "border-sim-border bg-sim-surface text-sim-fg"
                    : "border-border-soft bg-inset/60 text-muted-foreground",
                )}
              >
                <EnvironmentDot environment="simulated" authorized={entry.simulated_authorized} />
                <span>模拟：{entry.simulated_authorized ? "允许" : "禁止"}</span>
              </span>
            </div>
          </div>
          <Button
            size="sm"
            variant="ghost"
            className="h-6 px-1.5 text-2xs text-muted-foreground hover:text-foreground"
            disabled={wf.archived || action.pending}
            pending={action.pending}
            onClick={async () => {
              const next = entry.paused ? "resume" : "pause";
              if (await action.run(id, entry.entry_id, next)) {
                refresh();
                toast.success(next === "resume" ? "已恢复触发入口" : "已暂停触发入口", entry.name);
              }
            }}
          >
            {!action.pending && (entry.paused ? <Play /> : <Pause />)}
            {entry.paused ? "恢复入口" : "暂停入口"}
          </Button>
        </div>

        <CollapsibleContent className="mt-2">
          {isEventEntry ? (
            <EntryEventHistory id={id} entry={entry} onNavigateRun={onNavigateRun} />
          ) : (
            <SkipHistory
              id={id}
              entry={entry}
              onOpenDrawer={onOpenSkipDrawer}
              onNavigateRun={onNavigateRun}
            />
          )}
        </CollapsibleContent>
      </Collapsible>
      {original && !trigger.pending && <p className="mt-1.5 pl-3 text-2xs text-faint">原修订 {original.revision}</p>}
      {busyRunId && (
        <Button size="sm" className="mt-1.5 ml-3" onClick={() => onNavigateRun(busyRunId)}>
          查看活动轮次
        </Button>
      )}
      <ErrorBanner error={action.error ?? trigger.error} className="mt-2" />
    </section>
  );
}


export function OrchestrateView({
  wf,
  initialNodeId,
  nodeTypes,
  onSaved,
  onClose,
  leaveGuard,
  studioNav,
  triggerOverlay,
  banners,
}: {
  wf: Workflow;
  initialNodeId?: string;
  nodeTypes?: NodeType[];
  onSaved: () => void;
  onClose: () => void;
  leaveGuard: RefObject<LeaveGuard | null>;
  studioNav: StudioEditorNav;
  triggerOverlay?: Map<string, TriggerNodeOverlay>;
  banners?: ReactNode;
}) {
  const revision = useQuery({
    ...revisionQueryOptions(wf.workflow_id, wf.revision_id),
    placeholderData: keepPreviousData,
  });

  if (revision.data && nodeTypes) {
    return (
      <GraphEditor
        wf={wf}
        revision={revision.data}
        nodeTypes={nodeTypes}
        initialNodeId={initialNodeId}
        onSaved={onSaved}
        onClose={onClose}
        leaveGuard={leaveGuard}
        studioNav={studioNav}
        readOnly={wf.archived}
        triggerOverlay={triggerOverlay}
        banners={banners}
      />
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex h-[48px] flex-none items-center justify-between gap-2 border-b border-border bg-card px-4">
        {studioNav.left}
        <div className="mx-auto flex items-center">{studioNav.center}</div>
        <div className="flex items-center gap-1.5">
          {revision.error ? (
            <>
              {studioNav.rightBefore}
              {studioNav.rightAfter}
            </>
          ) : (
            <>
              <Skeleton className="h-8 w-20 rounded-md" />
              <Skeleton className="h-8 w-16 rounded-md" />
            </>
          )}
        </div>
      </header>
      {banners}
      {revision.error ? (
        <div className="grid flex-1 place-items-center p-6">
          <EmptyState
            tone="warn"
            title="当前修订读取失败"
            description={revision.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={() => void revision.refetch()}>
                <RotateCcw />
                重试读取
              </Button>
            }
          />
        </div>
      ) : (
        <RunSkeleton />
      )}
    </div>
  );
}

/** 节点摘要所需目录；与图编辑器共用同一摘要函数，两种模式显示一致。 */
