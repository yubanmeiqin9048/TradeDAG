import { keepPreviousData, useQuery, type UseQueryResult } from "@tanstack/react-query";
import {
  AlertTriangle,
  Archive,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Ellipsis,
  GitBranch,
  GitFork,
  History,
  Layers,
  Maximize2,
  Minimize2,
  PanelRightOpen,
  Pause,
  Pencil,
  PenLine,
  Play,
  Plus,
  RotateCcw,
  Search,
  ShieldCheck,
  ShieldOff,
  SlidersHorizontal,
  Workflow as WorkflowIcon,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";

import { ApiError } from "@/api/client";
import {
  allWorkflowsQueryOptions,
  nodeTypesQueryOptions,
  queryKeys,
  revisionQueryOptions,
  snapshotBatchQueryOptions,
  strategiesQueryOptions,
  unitsPageQueryOptions,
  watchlistsQueryOptions,
} from "@/api/queries";
import {
  api,
  type Batch,
  type Definition,
  type EntryEvent,
  type EntryEventStatus,
  type EntryOverview,
  type FormulaSnapshot,
  type GraphNode,
  type MemberTrace,
  type MemberTraceHop,
  type NodeResult,
  type NodeType,
  type Page,
  type Plan,
  type PlanningSkip,
  type Revision,
  type Run,
  type RunStockTrace,
  type StockTraceMatch,
  type Subject,
  type TradingEnvironment,
  type UnitTradeTrace,
  type Workflow,
} from "@/api/resources";
import { EnvironmentDot, EnvironmentPill } from "@/components/environment-pill";
import { PeekLink } from "@/components/quick-peek";
import { SecurityLabel, securityText } from "@/components/security-label";
import { StatusDot } from "@/components/ui/status-dot";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { CopyableId } from "@/components/ui/copy-button";
import { CountBadge } from "@/components/ui/count-badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuRadioItemIndicator,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Progress } from "@/components/ui/progress";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { Toggle, ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { isUncertain, useAction, useCommand } from "@/hooks/use-command";
import { Link, linkOptions, useMatch, useNavigate, useSearch } from "@tanstack/react-router";
import { beijingDateTime, beijingTime, formatPrice, shares, shortId, yuan } from "@/lib/format";
import { refetchAll, workbenchQueryOptions } from "@/lib/query";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  SET_STAT_LABELS,
  extractRunBranches,
  isScalarFieldRef,
  isSignalOperand,
  nodePorts,
  type Comparison,
  type ComparisonMeasurement,
  type ConditionEvaluation,
  type ConditionNode,
  type FormulaUse,
  type NumericOperand,
  type RunBranch,
} from "@/lib/graph";
import {
  describeEntryState,
  formatScheduleFull,
  formatSkipReason,
  summarizeWorkflowEntries,
  type WorkflowTriggerSummary,
} from "@/lib/entry-summary";
import { formatTradeSizingDetail } from "@/lib/node-preview";
import {
  nodeSummary,
  nodeSummaryLines,
  SET_LABEL,
  SORT_LABEL,
  strategyLabel,
  unitLabel,
  unitLabelWithType,
  watchlistLabel,
  type SummaryCatalog,
} from "@/lib/node-summary";
import {
  comparisonText,
  conditionSummary,
  formulaText,
  operandText,
  routeSummary,
} from "@/lib/route-rules";
import {
  CANCEL_OUTCOME_LABEL,
  calcPortRatioPercent,
  ENVIRONMENT_LABEL,
  formatPortRatio,
  formatValueWithUnit,
  isNodeFailureStatus,
  ORDER_SCOPE_LABEL,
  orderTerminationLabel,
  pipelineStepLabel,
  pricingText,
  RESULT_STATUS,
  ROUTE_STOP_REASON,
  RUN_STATUS,
  resultCountText,
  sessionsText,
  SIDE,
  TRADE_ACTION_LABEL,
  type Tone,
} from "@/lib/labels";
import { cn } from "@/lib/utils";
import { useWorkflowPrefs } from "@/lib/workflow-prefs";
import { workflowScheduleState } from "@/lib/workflow-summary";

import { GraphEditor, type LeaveGuard, type StudioEditorNav } from "./graph-editor";
import {
  Canvas,
  KindIcon,
  type Overlay,
  type PathHighlight,
  type PortStatOverlay,
  type TriggerNodeOverlay,
} from "./graph-editor/canvas";
import { WorkflowListPage } from "./workflows/workflow-list-page";

const scheduleText = formatScheduleFull;
const skipReason = formatSkipReason;

function TriggerHoverPreview({ summary }: { summary: WorkflowTriggerSummary }) {
  const visibleItems = summary.items.slice(0, 6);
  const hiddenCount = Math.max(0, summary.items.length - visibleItems.length);
  const hasBlocked = summary.items.some(({ state }) => state.kind === "blocked");
  return (
    <div className="w-[308px] overflow-hidden rounded-md text-left">
      <div className="flex items-start gap-2 border-b border-border-soft bg-inset/60 px-2.5 py-2">
        {summary.showPlayIcon ? (
          <Play aria-hidden className="mt-0.5 size-3 flex-none text-muted-foreground" />
        ) : (
          <StatusDot tone={summary.tone} pulse={summary.pulse} className="mt-1" />
        )}
        <div className="min-w-0 flex-1">
          <div className="text-2xs leading-snug font-medium text-popover-foreground">
            {summary.headline}
          </div>
          {summary.cautionNote && (
            <div
              className={cn(
                "mt-0.5 text-[10.5px] leading-snug",
                hasBlocked ? "text-warn-fg" : "text-muted-foreground",
              )}
            >
              另有 {summary.cautionNote}
            </div>
          )}
        </div>
      </div>

      {visibleItems.length > 0 && (
        <div className="divide-y divide-border-soft/80">
          {visibleItems.map(({ entry, state, isNextBatch }) => (
            <div
              key={entry.entry_id}
              className={cn(
                "px-2.5 py-1.5",
                isNextBatch && "bg-inset/45",
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5">
                  <StatusDot tone={state.tone} pulse={state.pulse} />
                  <span
                    className={cn(
                      "truncate text-2xs",
                      state.kind === "paused" || state.kind === "archived"
                        ? "text-muted-foreground"
                        : "font-medium text-popover-foreground",
                    )}
                  >
                    {entry.name}
                  </span>
                </span>
                <span
                  className={cn(
                    "flex-none font-mono text-[10.5px] tabular-nums",
                    isNextBatch || state.kind === "running"
                      ? "font-semibold text-popover-foreground"
                      : state.kind === "blocked"
                        ? "font-medium text-warn-fg"
                        : "text-muted-foreground",
                  )}
                >
                  {state.hoverRightText}
                </span>
              </div>
              <div className="mt-0.5 flex items-center justify-between gap-2 pl-3 text-[10px] leading-snug">
                <span className="min-w-0 truncate text-muted-foreground">
                  {state.kind === "blocked" ? state.triggerLine : state.scheduleCompact}
                </span>
                <span className="flex flex-none items-center gap-2 whitespace-nowrap">
                  <span
                    className={cn(
                      "inline-flex items-center gap-1",
                      entry.live_authorized ? "font-medium text-info-fg" : "text-faint",
                    )}
                  >
                    <EnvironmentDot environment="live" authorized={entry.live_authorized} />
                    <span>{entry.live_authorized ? "实允" : "实禁"}</span>
                  </span>
                  <span
                    className={cn(
                      "inline-flex items-center gap-1",
                      entry.simulated_authorized ? "font-medium text-sim-fg" : "text-faint",
                    )}
                  >
                    <EnvironmentDot environment="simulated" authorized={entry.simulated_authorized} />
                    <span>{entry.simulated_authorized ? "模允" : "模禁"}</span>
                  </span>
                  {entry.skip_count > 0 && (
                    <span className="font-mono text-warn-fg tabular-nums">跳过{entry.skip_count}</span>
                  )}
                </span>
              </div>
            </div>
          ))}
        </div>
      )}

      {hiddenCount > 0 && (
        <div className="border-t border-border-soft px-2.5 py-1 text-[10.5px] text-muted-foreground">
          还有 {hiddenCount} 个入口，点击查看全部
        </div>
      )}

      <div className="border-t border-border-soft bg-inset/40 px-2.5 py-1 text-[10px] text-faint">
        点击展开管理面板（立即运行 · 暂停 · 许可）
      </div>
    </div>
  );
}

function useWorkflowNavigation() {
  const navigate = useNavigate();
  return (workflowId: string, runId?: string, runsTab = false, nodeId?: string) => {
    const search = (prev: Record<string, unknown>) => ({ ...prev, node: nodeId });
    if (runId) {
      void navigate({ to: "/workflows/$workflowId/runs/$runId", params: { workflowId, runId }, search });
    } else if (runsTab) {
      void navigate({ to: "/workflows/$workflowId/runs", params: { workflowId }, search });
    } else {
      void navigate({ to: "/workflows/$workflowId", params: { workflowId }, search });
    }
  };
}

function blockingTarget(id: string, plan: boolean) {
  return plan ? linkOptions({ to: "/plans/$planId", params: { planId: id } })
    : linkOptions({ to: "/execution/orders/$orderId", params: { orderId: id } });
}

type SubmissionScopeLevel = "none" | "partial" | "all";

function submissionState(
  entries: EntryOverview[],
  environment: TradingEnvironment,
): { label: string; level: SubmissionScopeLevel; authorized: boolean } {
  const allowed = entries.filter((entry) =>
    environment === "live" ? entry.live_authorized : entry.simulated_authorized,
  ).length;
  if (!allowed) return { label: "全禁止", level: "none", authorized: false };
  return allowed === entries.length
    ? { label: "全允许", level: "all", authorized: true }
    : { label: "部分允许", level: "partial", authorized: true };
}

function resolveEntryLabel(
  entryNamesById: ReadonlyMap<string, string>,
  entryId: string,
): { label: string; resolved: boolean } {
  const name = entryNamesById.get(entryId);
  return name ? { label: name, resolved: true } : { label: entryId, resolved: false };
}

export function WorkflowsPage() {
  const go = useWorkflowNavigation();
  const navigate = useNavigate();
  const { recordVisit } = useWorkflowPrefs();
  const workflows = useQuery(allWorkflowsQueryOptions());
  const workflowMatch = useMatch({ from: "/workflows/$workflowId", shouldThrow: false });
  const runsMatch = useMatch({ from: "/workflows/$workflowId/runs", shouldThrow: false });
  const runMatch = useMatch({ from: "/workflows/$workflowId/runs/$runId", shouldThrow: false });
  const workflowId = workflowMatch?.params.workflowId;
  const runId = runMatch?.params.runId;
  const studioTab: "orchestrate" | "runs" = runsMatch || runMatch ? "runs" : "orchestrate";
  const { status: statusFilter, node: initialNodeId } = useSearch({ from: "/workflows" });

  const [createOpen, setCreateOpen] = useState(false);
  const [listRenameTarget, setListRenameTarget] = useState<Workflow | null>(null);
  const [listCopyTarget, setListCopyTarget] = useState<Workflow | null>(null);
  const editorLeaveGuard = useRef<LeaveGuard | null>(null);

  const all = workflows.data?.items ?? [];
  const current = workflowId ? all.find((w) => w.workflow_id === workflowId) : undefined;

  useEffect(() => {
    if (current?.workflow_id) recordVisit(current.workflow_id);
  }, [current?.workflow_id, recordVisit]);

  const leaveEditorThen = (proceed: () => void) => {
    const guard = editorLeaveGuard.current;
    if (guard) guard(proceed);
    else proceed();
  };

  const listDialogs = (
    <>
      <WorkflowFormDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        title="新建工作流"
        description="创建后直接进入全屏编排工作室，可添加触发入口、条件分流与交易节点。"
        submitLabel="创建工作流"
        action={api.createWorkflow}
        onDone={(w) => {
          void workflows.refetch();
          toast.success("已创建工作流", w.name);
          go(w.workflow_id);
        }}
      />
      <WorkflowFormDialog
        open={Boolean(listRenameTarget)}
        onOpenChange={(open) => !open && setListRenameTarget(null)}
        title="重命名工作流"
        description="仅修改显示名称，不会产生新修订，也不影响现有调度或提交许可。"
        submitLabel="保存名称"
        initial={listRenameTarget?.name ?? ""}
        action={(name) => api.renameWorkflow(listRenameTarget!.workflow_id, name)}
        onDone={(w) => {
          void workflows.refetch();
          toast.success("已更新工作流名称", w.name);
        }}
      />
      <WorkflowFormDialog
        open={Boolean(listCopyTarget)}
        onOpenChange={(open) => !open && setListCopyTarget(null)}
        title="复制为新工作流"
        description="副本会复制当前修订的节点图与触发设置；所有入口默认暂停且禁止提交，不继承轮次历史。"
        submitLabel="创建副本"
        initial={listCopyTarget ? `${listCopyTarget.name} 副本` : ""}
        action={(name) => api.copyWorkflow(listCopyTarget!.workflow_id, name)}
        onDone={(w) => {
          void workflows.refetch();
          toast.success("已创建工作流副本", w.name);
          go(w.workflow_id);
        }}
      />
    </>
  );

  if (!workflowId) {
    return (
      <>
        <WorkflowListPage
          workflows={all}
          loading={workflows.isPending}
          error={workflows.error}
          initialFilter={statusFilter}
          onRefresh={() => workflows.refetch()}
          onChanged={() => void workflows.refetch()}
          onCreate={() => setCreateOpen(true)}
          onRename={setListRenameTarget}
          onCopy={setListCopyTarget}
        />
        {listDialogs}
      </>
    );
  }

  if (current) {
    return (
      <>
        <WorkflowStudio
          key={current.workflow_id}
          wf={current}
          allWorkflows={all}
          tab={studioTab}
          runId={runId}
          initialNodeId={initialNodeId}
          onChanged={() => void workflows.refetch()}
          onBackToList={() => leaveEditorThen(() => void navigate({ to: "/workflows" }))}
          onSelectWorkflow={(w) => leaveEditorThen(() => go(w.workflow_id))}
          onCreateWorkflow={() => setCreateOpen(true)}
          leaveGuard={editorLeaveGuard}
        />
        {listDialogs}
      </>
    );
  }

  return (
    <>
      <Studio>
        <header className="flex h-12 flex-none items-center gap-2 border-b border-border bg-card px-4">
          <Button size="sm" variant="ghost" onClick={() => void navigate({ to: "/workflows" })}>
            <ArrowLeft />
            工作流列表
          </Button>
        </header>
        {workflows.isPending ? (
          <StudioBodySkeleton />
        ) : (
          <div className="grid flex-1 place-items-center p-6">
            <EmptyState
              icon={WorkflowIcon}
              tone={workflows.error ? "warn" : "mute"}
              title={workflows.error ? "工作流列表读取失败" : "未找到该工作流"}
              description={workflows.error?.problem.message ?? `工作流 ${workflowId} 不存在或已被移除。`}
              action={
                <Button size="sm" variant="secondary" onClick={() => void navigate({ to: "/workflows" })}>
                  返回工作流列表
                </Button>
              }
            />
          </div>
        )}
      </Studio>
      {listDialogs}
    </>
  );
}

function Studio({ children }: { children: ReactNode }) {
  return (
    <div className="@container flex h-full min-h-0 flex-col bg-inset">
      {children}
    </div>
  );
}

/** 工作流首屏加载骨架：模拟全宽上下文条与中央画布。 */
function StudioBodySkeleton() {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-9 flex-none items-center gap-3 border-b border-border-soft bg-background px-4">
        <Skeleton className="h-3.5 w-32" />
        <Skeleton className="h-3.5 w-24" />
      </div>
      <div className="flex flex-1 items-center justify-center gap-6 p-8">
        <Skeleton className="h-14 w-44 rounded-xl" />
        <Skeleton className="h-0.5 w-10" />
        <Skeleton className="h-14 w-44 rounded-xl" />
        <Skeleton className="h-0.5 w-10" />
        <Skeleton className="h-14 w-44 rounded-xl" />
      </div>
    </div>
  );
}

/** 模态弹窗表单：用于新建、改名和复制工作流，避免内联表单顶跳工作室布局。 */
function WorkflowFormDialog({
  open,
  onOpenChange,
  title,
  description,
  submitLabel,
  initial = "",
  action,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  submitLabel: string;
  initial?: string;
  action: (name: string) => Promise<Workflow>;
  onDone: (w: Workflow) => void;
}) {
  const [name, setName] = useState(initial);
  const save = useAction(action);
  const resetSave = save.reset;
  useEffect(() => {
    if (open) {
      setName(initial);
      resetSave();
    }
  }, [open, initial, resetSave]);
  const valid = name.trim() !== "" && name.trim() !== initial;
  return (
    <Dialog open={open} onOpenChange={(next) => !save.pending && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-3"
          onSubmit={async (e) => {
            e.preventDefault();
            const w = await save.run(name.trim());
            if (w) {
              onOpenChange(false);
              onDone(w);
            }
          }}
        >
          <Label className="flex flex-col gap-1.5 font-normal">
            <span className="text-2xs font-medium text-muted-foreground">工作流名称</span>
            <Input
              autoFocus
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="如 竞价龙头"
            />
          </Label>
          <ErrorBanner error={save.error} />
          <DialogFooter>
            <Button variant="ghost" disabled={save.pending} onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button type="submit" variant="primary" disabled={!valid || save.pending}>
              {save.pending ? "保存中…" : submitLabel}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** 「更多」操作菜单（Base UI Menu）：低频与危险操作分层收纳。 */
function MoreMenu({
  items,
}: {
  items: {
    label: string;
    icon: ReactNode;
    onSelect: () => void;
    danger?: boolean;
    disabled?: boolean;
  }[];
}) {
  const normal = items.filter((it) => !it.danger);
  const dangerous = items.filter((it) => it.danger);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button size="sm" variant="ghost" className="w-7 px-0" aria-label="更多操作">
            <Ellipsis />
          </Button>
        }
      />
      <DropdownMenuContent align="end">
        {normal.map((it) => (
          <DropdownMenuItem key={it.label} disabled={it.disabled} onClick={it.onSelect}>
            {it.icon}
            {it.label}
          </DropdownMenuItem>
        ))}
        {normal.length > 0 && dangerous.length > 0 && <DropdownMenuSeparator />}
        {dangerous.map((it) => (
          <DropdownMenuItem key={it.label} danger disabled={it.disabled} onClick={it.onSelect}>
            {it.icon}
            {it.label}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function resolveDeepLinkedRun(
  runId: string | undefined,
  listedRun: Run | undefined,
  fetchedRun: Run | undefined,
  workflowId: string,
): Run | undefined {
  if (!runId) return undefined;
  if (listedRun) return listedRun;
  return fetchedRun?.run_id === runId && fetchedRun.workflow_id === workflowId ? fetchedRun : undefined;
}

/** 工作室左上角轻量快切器：无需退出全屏即可在工作流间跳转。 */
function StudioWorkflowSwitcher({
  current,
  workflows,
  onSelect,
  onCreate,
}: {
  current: Workflow;
  workflows: Workflow[];
  onSelect: (w: Workflow) => void;
  onCreate: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [schedLabel, schedTone] = workflowScheduleState(current);
  const needle = query.trim().toLowerCase();
  const visible = useMemo(() => {
    const base = workflows.filter((w) => !w.archived || w.workflow_id === current.workflow_id);
    if (!needle) return base;
    return base.filter((w) => w.name.toLowerCase().includes(needle));
  }, [workflows, current.workflow_id, needle]);

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setQuery("");
      }}
    >
      <PopoverTrigger
        aria-label={`切换工作流，当前：${current.name}`}
        className="inline-flex h-8 max-w-[168px] cursor-pointer items-center gap-2 rounded-lg border border-transparent px-2 text-left transition-colors hover:border-border-soft hover:bg-inset/70 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:max-w-[220px] xl:max-w-[264px]"
      >
        <StatusDot tone={schedTone} pulse={schedTone === "live"} />
        <span className="truncate text-[13px] font-semibold text-foreground">{current.name}</span>
        <span className="hidden flex-none text-2xs text-faint sm:inline">{schedLabel}</span>
        <ChevronDown aria-hidden className="size-3.5 flex-none text-faint" />
      </PopoverTrigger>
      <PopoverContent align="start" sideOffset={6} className="w-[304px] overflow-hidden p-0">
        <div className="flex items-center gap-2 border-b border-border-soft bg-inset/50 px-3 py-2">
          <Search aria-hidden className="size-3.5 flex-none text-faint" />
          <input
            type="text"
            autoFocus
            aria-label="搜索工作流"
            placeholder="快速切换工作流…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="min-w-0 flex-1 bg-transparent text-xs text-foreground placeholder:text-faint focus:outline-none"
          />
          <Button
            size="sm"
            variant="secondary"
            className="h-6 px-2 text-2xs"
            onClick={() => {
              setOpen(false);
              onCreate();
            }}
          >
            <Plus className="size-3" />
            新建
          </Button>
        </div>
        <ul className="max-h-72 overflow-y-auto p-1">
          {visible.map((w) => {
            const on = w.workflow_id === current.workflow_id;
            const [sLabel, sTone] = workflowScheduleState(w);
            return (
              <li key={w.workflow_id}>
                <button
                  type="button"
                  onClick={() => {
                    setOpen(false);
                    if (!on) onSelect(w);
                  }}
                  className={cn(
                    "flex w-full cursor-pointer items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition-colors",
                    on ? "bg-inset font-medium text-foreground" : "text-body hover:bg-accent/60",
                  )}
                >
                  <StatusDot tone={sTone} />
                  <span className="min-w-0 flex-1 truncate">{w.name}</span>
                  {w.has_draft && !w.archived && (
                    <Badge tone="draft" className="h-4 flex-none px-1 text-[10px]">
                      草稿
                    </Badge>
                  )}
                  <span className="flex-none text-2xs text-faint">{sLabel}</span>
                  {on && <Check aria-hidden className="size-3.5 flex-none text-primary" />}
                </button>
              </li>
            );
          })}
          {visible.length === 0 && (
            <li className="px-3 py-4 text-center text-2xs text-faint">没有匹配的工作流</li>
          )}
        </ul>
      </PopoverContent>
    </Popover>
  );
}

/** 统一沉浸式全屏工作流工作室：单层 48px 顶栏 + 双切页（编排 | 运行记录）。 */
function WorkflowStudio({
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
  const nodeTypes = useQuery(nodeTypesQueryOptions());
  const strategies = useQuery({ ...strategiesQueryOptions(), enabled: tab === "runs" });
  const units = useQuery({ ...unitsPageQueryOptions({ limit: 200 }), enabled: tab === "runs" });
  const watchlists = useQuery({ ...watchlistsQueryOptions(), enabled: tab === "runs" });
  const runs = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.workflows.runs(id, 50),
      queryFn: (s) => api.workflowRuns(id, { limit: 50 }, s),
      topics: ["runs"],
    }),
  );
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
  const [entriesSheetOpen, setEntriesSheetOpen] = useState(false);
  const [skipInspectorEntryId, setSkipInspectorEntryId] = useState<string>();

  const kindName = (kind: string) =>
    nodeTypes.data?.find((t) => t.kind === kind)?.name ??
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
  const latest = runList[0];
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
          className="-ml-1.5 h-8 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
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
            "hidden whitespace-nowrap @[960px]:inline",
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
            nodeTypes={nodeTypes.data}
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

        {/* 常驻双栏回放布局：左侧固定轮次列表，右侧同构 React Flow 画布 + 详情检视 */}
        <div className="flex min-h-0 flex-1 overflow-hidden">
          <aside
            aria-label="轮次记录列表"
            className="flex w-[276px] flex-none flex-col border-r border-border-soft bg-card lg:w-[296px]"
          >
            <PanelHeader
              title="轮次记录"
              count={runs.data && (runs.data.total > runList.length ? `${runList.length}/${runs.data.total}` : runList.length)}
              aside={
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
              }
            />
            {runs.isPending && !runs.data ? (
              <div className="space-y-2 p-3">
                <Skeleton className="h-5 w-16" />
                <Skeleton className="h-12 w-full rounded-lg" />
                <Skeleton className="h-12 w-full rounded-lg" />
                <Skeleton className="h-12 w-full rounded-lg" />
              </div>
            ) : (
              <>
                {baseRuns.length > 0 && (
                  <div className="flex flex-none flex-col gap-1.5 border-b border-border-soft bg-inset/35 px-2.5 py-1.5">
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
                    {(entryFilteredRuns.length >= 6 || Boolean(runQuery)) && (
                      <div className="relative">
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
                    )}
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
              </>
            )}
          </aside>

          <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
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
      {dialogs}
    </>
  );
}

function PanelHeader({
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
  const [offset, setOffset] = useState(0);
  const go = useWorkflowNavigation();
  const history = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.workflows.entrySkips(id, entry.entry_id, {
        offset,
        limit: pageSize,
        skipCount: entry.skip_count,
      }),
      queryFn: (s) => api.entrySkips(id, entry.entry_id, { offset, limit: pageSize }, s),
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
      {(offset > 0 || offset + pageSize < entry.skip_count || onOpenDrawer) && (
        <div className="flex items-center justify-between gap-1.5 border-t px-2.5 py-1.5">
          {onOpenDrawer ? (
            <button
              type="button"
              onClick={onOpenDrawer}
              className="inline-flex items-center gap-1 text-2xs font-medium text-foreground hover:underline"
            >
              <PanelRightOpen className="size-3" />
              抽屉查看全部（{entry.skip_count}）
            </button>
          ) : (
            <span className="text-faint">共 {entry.skip_count} 条跳过记录</span>
          )}
          <div className="ml-auto flex gap-1.5">
            {offset > 0 && (
              <Button size="sm" className="h-6" onClick={() => setOffset(Math.max(0, offset - pageSize))}>
                上一页
              </Button>
            )}
            {offset + pageSize < entry.skip_count && (
              <Button size="sm" className="h-6" onClick={() => setOffset(offset + pageSize)}>
                下一页
              </Button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function EntriesSheetPanel({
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

function ContextStrip({ children }: { children: ReactNode }) {
  return (
    <div className="@container flex min-h-9 flex-none flex-wrap items-center gap-x-3 gap-y-1 border-b border-border-soft bg-inset px-3 py-1.5 sm:px-4">
      {children}
    </div>
  );
}

/** 轮次/画布主区骨架占位。 */
function RunSkeleton() {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-11 flex-none items-center gap-3 border-b bg-inset/60 px-4">
        <Skeleton className="h-4 w-36" />
        <Skeleton className="h-4 w-48" />
        <Skeleton className="ml-auto h-4 w-24" />
      </div>
      <div className="flex flex-1 items-center justify-center gap-6 p-8">
        <Skeleton className="h-16 w-40 rounded-lg" />
        <Skeleton className="h-0.5 w-8" />
        <Skeleton className="h-16 w-40 rounded-lg" />
      </div>
      <div className="flex h-11 flex-none items-center gap-3 border-t border-border-soft bg-card px-4">
        <Skeleton className="h-6 w-24 rounded-md" />
        <Skeleton className="h-6 w-20 rounded-md" />
        <Skeleton className="h-6 w-20 rounded-md" />
      </div>
    </div>
  );
}

/** 编排视图加载器：取得当前修订与节点类型后直接渲染统一编排画布。 */
function OrchestrateView({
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
export type NodeCatalog = SummaryCatalog;

type AnyFormulaUse = FormulaUse | FormulaSnapshot["use"];
type RouteConditionGroup = Extract<GraphNode["config"], { kind: "route" }>["rules"][number]["condition"];
type RouteConditionNode = RouteConditionGroup["items"][number];
type RouteLeafCondition = Exclude<RouteConditionNode, { kind: "group" }>;

function snapshotDefinitions(snaps?: readonly FormulaSnapshot[]): Definition[] {
  if (!snaps?.length) return [];
  const byId = new Map<string, Definition>();
  for (const sn of snaps) {
    if (!byId.has(sn.definition.formula_id)) byId.set(sn.definition.formula_id, sn.definition);
  }
  return [...byId.values()];
}

function collectLeafConditions(group: RouteConditionGroup): RouteLeafCondition[] {
  const leaves: RouteLeafCondition[] = [];
  for (const item of group.items) {
    if (item.kind === "group") {
      leaves.push(...collectLeafConditions(item));
    } else {
      leaves.push(item);
    }
  }
  return leaves;
}

function formatMeasurement(m?: ComparisonMeasurement | null, isSignal = false): string | null {
  if (!m) return null;
  if (m.left_value == null && m.right_value == null && m.upper_value == null) return null;
  if (isSignal) {
    return m.left_value == null ? "缺失" : m.left_value !== 0 ? "是" : "否";
  }
  const fmt = (v: number | null | undefined) => (v == null ? "缺失" : num(v));
  if (m.upper_value != null) {
    return `${fmt(m.left_value)} vs [${fmt(m.right_value)}, ${fmt(m.upper_value)}]`;
  }
  return `${fmt(m.left_value)} vs ${fmt(m.right_value)}`;
}

function evaluationMeasurementText(
  ev: ConditionEvaluation,
  node?: RouteConditionNode,
  defs: readonly Definition[] = [],
): string | null {
  if (ev.measurement) {
    const isSignal = node?.kind === "compare" && isSignalOperand(node.left as NumericOperand, defs);
    return formatMeasurement(ev.measurement, isSignal);
  }
  return null;
}

function measurementForEvaluatedCondition(
  status: ConditionEvaluation["status"] | "not_evaluated",
  measurement: ComparisonMeasurement | null | undefined,
  isSignal: boolean,
): string | null {
  return status === "not_evaluated" ? null : formatMeasurement(measurement, isSignal);
}

const EVAL_STATUS_LABEL = {
  matched: "满足",
  not_matched: "不满足",
  not_computable: "不可计算",
  not_evaluated: "未求值",
} as const;

const EVAL_STATUS_TONE: Record<ConditionEvaluation["status"], Tone> = {
  matched: "ok",
  not_matched: "fail",
  not_computable: "warn",
  not_evaluated: "mute",
};

function subjectKey(subject: Subject): string {
  return "security" in subject
    ? `${subject.security.market}:${subject.security.code}:${subject.unit_id}`
    : `${subject.market}:${subject.code}`;
}

function ConditionEvalTree({
  node,
  evalNode,
  snaps,
  depth = 0,
}: {
  node: RouteConditionNode | RouteConditionGroup;
  evalNode: ConditionEvaluation | undefined;
  snaps?: FormulaSnapshot[];
  depth?: number;
}) {
  const status = evalNode?.status ?? "not_evaluated";
  const statusLabel = EVAL_STATUS_LABEL[status];
  const statusTone = EVAL_STATUS_TONE[status];

  if (node.kind === "group") {
    const combineText = node.combine === "all" ? "全部满足" : "任一满足";
    return (
      <div className={cn("flex flex-col gap-1.5", depth > 0 && "ml-3 border-l border-border-soft pl-3")}>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="font-medium text-muted-foreground">{combineText}</span>
          <Badge tone={statusTone} className="h-4 px-1.5 text-[10px]">
            {statusLabel}
          </Badge>
          {status === "not_computable" && evalNode?.problem?.message && (
            <span className="text-[10.5px] text-body">{evalNode.problem.message}</span>
          )}
        </div>
        <div className="flex flex-col gap-1">
          {node.items.map((child, idx) => (
            <ConditionEvalTree
              key={idx}
              node={child}
              evalNode={evalNode?.items[idx]}
              snaps={snaps}
              depth={depth + 1}
            />
          ))}
        </div>
      </div>
    );
  }

  const defs = snapshotDefinitions(snaps);
  const label = conditionSummary(node as ConditionNode, defs);
  const meas = measurementForEvaluatedCondition(
    status,
    evalNode?.measurement,
    isSignalOperand(node.left as NumericOperand, defs),
  );
  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-1.5 rounded-md bg-inset/60 px-2.5 py-1.5 text-[11px]",
        depth > 0 && "ml-3",
      )}
    >
      <span className="font-medium text-foreground">{label}</span>
      <Badge tone={statusTone} className="h-4 px-1.5 text-[10px]">
        {statusLabel}
      </Badge>
      {meas && (
        <span className="rounded bg-card px-1.5 py-0.5 font-mono text-[10.5px] text-foreground tabular-nums">
          实测 {meas}
        </span>
      )}
      {status === "not_computable" && evalNode?.problem?.message && (
        <span className="text-[10.5px] text-body">{evalNode.problem.message}</span>
      )}
    </div>
  );
}

function MemberTracePanel({
  trace,
  loading,
  error,
  nodes,
  currentNodeId,
  kindName,
  catalog,
  snaps,
  expanded,
  onExpandedChange,
  onClear,
  onJumpNode,
}: {
  trace: MemberTrace | undefined;
  loading: boolean;
  error: ApiError | null | undefined;
  nodes: GraphNode[];
  currentNodeId: string;
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  snaps?: FormulaSnapshot[];
  expanded: boolean;
  onExpandedChange: (expanded: boolean) => void;
  onClear: () => void;
  onJumpNode: (resultId: string, portId?: string) => void;
}) {
  const nodeById = new Map(nodes.map((n) => [n.node_id, n]));
  const hopsByNode = new Map<string, MemberTraceHop[]>();
  for (const hop of trace?.hops ?? []) {
    const group = hopsByNode.get(hop.node_id);
    if (group) group.push(hop);
    else hopsByNode.set(hop.node_id, [hop]);
  }
  const hopGroups = Array.from(hopsByNode.values());
  const hopLabel = (hop: MemberTraceHop) => {
    const node = nodeById.get(hop.node_id);
    const title = kindName(hop.node_kind);
    const portText = hop.port_id ? outputPortLabel(node, hop.port_id) : undefined;
    return portText ? `${title}（${portText}）` : title;
  };
  const stopReasonText = (hop: MemberTraceHop, node: GraphNode | undefined) => {
    if (!hop.stop_reason) return null;
    if (hop.stop_reason === "matched_rule" && hop.matched_port_id) {
      return `命中规则「${outputPortLabel(node, hop.matched_port_id)}」：${ROUTE_STOP_REASON.matched_rule}`;
    }
    return ROUTE_STOP_REASON[hop.stop_reason];
  };

  return (
    <div
      data-testid="member-trace-panel"
      className={cn(
        "flex min-h-0 flex-col border-t border-border bg-card",
        expanded ? "flex-1" : "max-h-[max(180px,46%)] flex-none",
      )}
    >
      <div className="flex flex-none flex-wrap items-center gap-1.5 border-b border-border-soft bg-inset/45 px-3 py-1.5 sm:gap-2 sm:px-5 sm:py-2">
        <StatusDot tone="live" />
        <span className="text-xs font-semibold text-foreground">实际判断路径追溯</span>
        {trace && (
          <span className="font-mono text-2xs font-medium text-body">
            <SecurityLabel security={trace.subject} />
            {"unit_id" in trace.subject ? ` · ${unitLabel(trace.subject.unit_id, catalog)}` : ""}
          </span>
        )}
        {trace && (
          <span className="font-mono text-2xs text-faint tabular-nums">
            {hopGroups.length} 节点
          </span>
        )}
        <div className="ml-auto flex items-center gap-1">
          <Tip content={expanded ? "还原分栏视图" : "展开追溯占满抽屉"}>
            <Toggle
              render={<Button size="sm" variant="ghost" className="h-6 px-1.5 text-2xs sm:px-2" />}
              aria-label={expanded ? "还原分栏视图" : "展开追溯面板"}
              pressed={expanded}
              onPressedChange={onExpandedChange}
            >
              {expanded ? <Minimize2 className="size-3" /> : <Maximize2 className="size-3" />}
              <span className="hidden sm:inline">{expanded ? "还原分栏" : "全览追溯"}</span>
            </Toggle>
          </Tip>
          <Tip content="清除高亮">
            <Button size="sm" variant="ghost" aria-label="清除高亮" className="h-6 px-1.5 text-2xs sm:px-2" onClick={onClear}>
              <X className="size-3" />
              <span className="hidden sm:inline">清除高亮</span>
            </Button>
          </Tip>
        </div>
      </div>

      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
        {error && (
          <div className="px-3 pt-3 sm:px-5">
            <ErrorBanner error={error} />
          </div>
        )}
        {loading && !trace && (
          <div className="flex flex-col gap-2 px-3 py-3 sm:px-5">
            <Skeleton className="h-7 w-2/3" />
            <Skeleton className="h-20 w-full rounded-lg" />
          </div>
        )}
        {trace && (
          <>
            <div className="flex flex-none flex-wrap items-center gap-1 border-b border-border-soft bg-inset/25 px-3 py-2 text-2xs sm:px-5">
              {trace.hops.length === 0 ? (
                <span className="text-muted-foreground">该成员在本轮未留下节点轨迹</span>
              ) : (
                trace.hops.map((hop, idx) => (
                  <span key={`${hop.node_id}:${hop.port_id ?? ""}:${idx}`} className="inline-flex items-center gap-1">
                    {idx > 0 && (trace.hops[idx - 1]?.node_id === hop.node_id
                      ? <span className="text-faint">、</span>
                      : <ChevronRight aria-hidden className="size-3 text-faint" />)}
                    <button
                      type="button"
                      onClick={() => onJumpNode(hop.result_id, hop.port_id ?? undefined)}
                      className={cn(
                        "rounded-md px-2 py-0.5 font-medium transition-colors",
                        hop.node_id === currentNodeId
                          ? "bg-muted text-foreground"
                          : "text-muted-foreground hover:bg-inset hover:text-foreground",
                      )}
                    >
                      {hopLabel(hop)}
                    </button>
                  </span>
                ))
              )}
            </div>
            <div className="flex-none divide-y divide-border-soft">
              {hopGroups.map((group) => {
                const hop = group[0]!;
                const node = nodeById.get(hop.node_id);
                const routeCfg = node?.config.kind === "route" ? node.config : undefined;
                const reasonText = routeCfg && stopReasonText(hop, node);
                const matchedPortText = group.map((item) => item.port_id)
                  .filter((portId): portId is string => Boolean(portId))
                  .map((portId) => outputPortLabel(node, portId)).join("、");
                const problem = group.find((item) => item.problem)?.problem;
                const isCurrent = hop.node_id === currentNodeId;
                return (
                  <div
                    key={hop.node_id}
                    data-trace-hop={hop.node_id}
                    className={cn(
                      "flex flex-col gap-2 px-5 py-3",
                      isCurrent && "bg-inset",
                    )}
                  >
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <KindIcon kind={hop.node_kind} className="size-5 rounded-sm" />
                      <span className="font-semibold text-foreground">{kindName(hop.node_kind)}</span>
                      {matchedPortText && (
                        <Badge
                          tone={
                            group.some((item) => item.port_id === ROUTE_INCOMPUTABLE_PORT_ID || item.member_kind === "skipped")
                              ? "warn"
                              : "ok"
                          }
                        >
                          {hop.node_kind === "route" ? `命中出口：${matchedPortText}` : `出口：${matchedPortText}`}
                        </Badge>
                      )}
                      {hop.member_kind === "skipped" && (
                        <Badge tone="warn">不可计算 / 拦截</Badge>
                      )}
                      {reasonText && (
                        <span className="text-2xs text-muted-foreground">停止原因：{reasonText}</span>
                      )}
                    </div>
                    {problem && (
                      <Banner tone="warn" variant="inline" className="text-2xs">
                        {problem.message}
                      </Banner>
                    )}
                    {routeCfg && hop.evaluations.length > 0 && (
                      <div className="flex flex-col gap-2 pl-7">
                        {routeCfg.rules.map((rule, rIdx) => {
                          const ruleEval = hop.evaluations.find((ev) => ev.port_id === rule.port_id);
                          const rStatus = ruleEval?.status ?? "not_evaluated";
                          return (
                            <div
                              key={rule.port_id}
                              data-testid={`trace-rule-${rule.port_id}`}
                              className={cn(
                                "flex flex-col gap-1.5",
                                rStatus === "not_evaluated" && "opacity-70",
                              )}
                            >
                              <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                                <span className="inline-flex size-4 items-center justify-center rounded bg-inset font-mono text-[10px] font-semibold text-muted-foreground">
                                  {rIdx + 1}
                                </span>
                                <span className="font-semibold text-foreground">{rule.name}</span>
                                <Badge tone={EVAL_STATUS_TONE[rStatus]} className="h-4 px-1.5 text-[10px]">
                                  {EVAL_STATUS_LABEL[rStatus]}
                                </Badge>
                              </div>
                              <ConditionEvalTree
                                node={rule.condition}
                                evalNode={ruleEval?.condition}
                                snaps={snaps}
                              />
                            </div>
                          );
                        })}
                      </div>
                    )}
                    {!routeCfg &&
                      (hop.rank != null ||
                        hop.score != null ||
                        hop.shares != null ||
                        hop.strategy_hit_count != null ||
                        (hop.source_ids?.length ?? 0) > 0 ||
                        (hop.holdings?.length ?? 0) > 0) && (
                        <div className="flex flex-wrap gap-3 pl-7 font-mono text-2xs text-muted-foreground tabular-nums">
                          {hop.rank != null && <span>名次 #{hop.rank}</span>}
                          {hop.score != null && <span>评分 {num(hop.score)}</span>}
                          {hop.strategy_hit_count != null && <span>命中 {hop.strategy_hit_count} 个策略</span>}
                          {(hop.source_ids?.length ?? 0) > 0 && (
                            <span>来源 {(hop.source_ids ?? []).map((sid) => strategyLabel(sid, catalog)).join("、")}</span>
                          )}
                          {(hop.holdings?.length ?? 0) > 0 ? (
                            (hop.holdings ?? []).map((h) => (
                              <span key={h.unit_id}>
                                {unitLabelWithType(h.unit_id, catalog)} 持仓 {shares(h.shares)} / 可卖{" "}
                                {shares(h.sellable_shares)} / 成本 {h.cost_price}
                              </span>
                            ))
                          ) : (
                            hop.shares != null && <span>股数 {shares(hop.shares)}</span>
                          )}
                        </div>
                      )}
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function sameUse(a: AnyFormulaUse, b: AnyFormulaUse): boolean {
  if (a.formula_id !== b.formula_id) return false;
  if (a.outputs.length !== b.outputs.length || a.outputs.some((o, i) => o !== b.outputs[i])) {
    return false;
  }
  const ak = Object.keys(a.parameters);
  const bk = Object.keys(b.parameters);
  if (
    ak.length !== bk.length ||
    ak.some((k) => JSON.stringify(a.parameters[k]) !== JSON.stringify(b.parameters[k]))
  ) {
    return false;
  }
  const aSec = a.security ? `${a.security.market}.${a.security.code}` : null;
  const bSec = b.security ? `${b.security.market}.${b.security.code}` : null;
  return (
    aSec === bSec &&
    a.inputs.period === b.inputs.period &&
    a.inputs.adjustment === b.inputs.adjustment &&
    a.inputs.include_in_progress === b.inputs.include_in_progress &&
    a.inputs.window === b.inputs.window
  );
}

function evaluationLeaves(item: ConditionEvaluation): ConditionEvaluation[] {
  return item.kind === "group" ? item.items.flatMap(evaluationLeaves) : [item];
}

/** 成员展开区顶部的节点配置/选择条件说明条目。 */
function nodeConfigDetails(
  node: GraphNode | undefined,
  nodes: GraphNode[],
  edges: readonly { source_node_id: string; target_node_id: string; target_port_id: string; kind: string }[],
  kindName: (k: string) => string,
  catalog: NodeCatalog,
  snaps?: FormulaSnapshot[],
  activePortId?: string,
  scopedToSwimlane = false,
): { heading: string; items: string[] } | null {
  if (!node) return null;
  const c = node.config;
  const defs = snapshotDefinitions(snaps);
  switch (c.kind) {
    case "trigger": return {heading:"触发入口",items:[c.name]};
    case "source":
      return {
        heading: "选股来源",
        items: [`策略：${strategyLabel({ plugin_id: c.plugin_id, strategy_id: c.strategy_id }, catalog)}`],
      };
    case "watchlist":
      return {
        heading: "读取股票池",
        items: [`目标：${c.watchlist_id.trim() ? watchlistLabel(c.watchlist_id, catalog) : "未选股票池"}`],
      };
    case "positions":
      return {
        heading: "持仓范围",
        items: c.unit_ids.map((id) => unitLabelWithType(id, catalog)),
      };
    case "open_orders":
      return {
        heading: "在途委托范围",
        items: [
          `单元：${(c.unit_ids ?? []).length ? (c.unit_ids ?? []).map((id) => unitLabelWithType(id, catalog)).join("、") : "未选单元"}`,
          `方向：${c.side ? SIDE[c.side] : "全部"}`,
          `归属：${ORDER_SCOPE_LABEL[c.scope ?? "current_workflow"]}`,
        ],
      };
    case "securities":
      return {
        heading: "指定股票",
        items: c.securities.map((sec) => (sec.name ? `${sec.market}.${sec.code} ${sec.name}` : `${sec.market}.${sec.code}`)),
      };
    case "compute":
      return {
        heading: "顺序计算项",
        items: c.fields.map((item, idx) =>
          item.kind === "field"
            ? `${idx + 1}. ${item.name} = ${operandText(item.value as NumericOperand, defs)}`
            : `${idx + 1}. ${formulaText(item.use as FormulaUse, defs)}`,
        ),
      };
    case "route": {
      const prefix = scopedToSwimlane ? [] : [routeSummary(c)];
      if (activePortId === ROUTE_OTHER_PORT_ID) {
        return {
          heading: "条件分流规则",
          items: [...prefix, "兜底：全部普通规则明确不满足"],
        };
      }
      if (activePortId === ROUTE_INCOMPUTABLE_PORT_ID) {
        return {
          heading: "条件分流规则",
          items: [...prefix, "不可计算：任一前提缺值或公式无法判定"],
        };
      }
      const ruleIdx = activePortId ? c.rules.findIndex((r) => r.port_id === activePortId) : -1;
      if (ruleIdx >= 0) {
        const rule = c.rules[ruleIdx]!;
        return {
          heading: "条件分流规则",
          items: [...prefix, `${ruleIdx + 1}. ${rule.name}：${conditionSummary(rule.condition as ConditionNode, defs)}`],
        };
      }
      return {
        heading: "条件分流规则",
        items: [
          ...prefix,
          ...c.rules.map((rule, idx) => `${idx + 1}. ${rule.name}：${conditionSummary(rule.condition as ConditionNode, defs)}`),
          "兜底：其他（全部规则明确不满足）",
        ],
      };
    }
    case "set": {
      const items: string[] = [`运算：${SET_LABEL[c.operation]}`];
      if (c.operation === "difference") {
        const formatUpstream = (nodeId: string) => {
          const found = nodes.find((x) => x.node_id === nodeId);
          return found ? `${kindName(found.config.kind)}（${nodeSummary(found.config, catalog)}）` : shortId(nodeId, "N-");
        };
        const minuends = edges
          .filter((e) => e.kind === "data" && e.target_node_id === node.node_id && e.target_port_id === "minuend")
          .map((e) => formatUpstream(e.source_node_id));
        const subtrahends = edges
          .filter((e) => e.kind === "data" && e.target_node_id === node.node_id && e.target_port_id === "subtrahend")
          .map((e) => formatUpstream(e.source_node_id));
        if (minuends.length) items.push(`保留名单：${minuends.join("、")}`);
        if (subtrahends.length) items.push(`排除名单：${subtrahends.join("、")}`);
      }
      return { heading: "集合规则", items };
    }
    case "sort":
      return {
        heading: `排序规则（${SORT_LABEL[c.method]}）`,
        items: c.terms.map((t, idx) => {
          const dir = t.direction === "descending" ? "↓降序" : "↑升序";
          const weight = c.method === "weighted" ? ` · 权重 ${t.weight}` : t.weight === 0 ? " · 权重 0（未启用）" : "";
          const label = operandText(t.value as NumericOperand, defs);
          return `${idx + 1}. ${label} ${dir}${weight}`;
        }),
      };
    case "take":
      return { heading: "截取规则", items: [`保留前 ${c.count} 只`] };
    case "watchlist_write":
      return {
        heading: "写入股票池",
        items: [
          `目标：${c.watchlist_id.trim() ? watchlistLabel(c.watchlist_id, catalog) : "未选股票池"}`,
          `方式：${c.operation === "add" ? (c.update_existing ? "添加（更新已有快照）" : "添加（保留已有快照）") : c.operation === "replace" ? "覆盖" : "移除"}`,
        ],
      };
    case "trade": {
      const actionLabel = TRADE_ACTION_LABEL[c.action];
      const unitDesc =
        c.unit_scope === "inherit"
          ? "沿用输入归属"
          : c.unit_ids.length
            ? c.unit_ids.map((id) => unitLabelWithType(id, catalog)).join("、")
            : "未选单元";
      const sizingDesc = formatTradeSizingDetail(c.action, c.sizing, c.max_buy_count, defs).join(" · ");
      return {
        heading: `${actionLabel}规则`,
        items: [
          `单元：${unitDesc}`,
          `数量：${sizingDesc}`,
          `时段：${sessionsText(c.rule)}`,
          `定价：${pricingText(c.rule.pricing)}`,
          c.rule.confirmation === "auto" ? "自动确认" : "人工确认",
          ...((c.rule.priority ?? 0) !== 0 ? [`优先级 ${c.rule.priority}`] : []),
        ],
      };
    }
    case "cancel": {
      const unitDesc =
        (c.unit_scope ?? "inherit") === "inherit"
          ? "沿用输入归属"
          : (c.unit_ids ?? []).length
            ? (c.unit_ids ?? []).map((id) => unitLabelWithType(id, catalog)).join("、")
            : "未选单元";
      return {
        heading: "撤单规则",
        items: [
          `单元：${unitDesc}`,
          `方向：${c.side ? SIDE[c.side] : "全部"}`,
          `归属：${ORDER_SCOPE_LABEL[c.scope ?? "current_workflow"]}`,
        ],
      };
    }
  }
}

const DAY = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/** 北京日期分组标题：今天、昨天，其余为 MM-DD。 */
function dayLabel(iso: string, now = Date.now()): string {
  const key = DAY.format(new Date(iso));
  if (key === DAY.format(new Date(now))) return "今天";
  if (key === DAY.format(new Date(now - 86_400_000))) return "昨天";
  return key.slice(5).replace("/", "-");
}

function duration(run: Run): string {
  if (!run.ended_at) return run.status === "running" ? "进行中" : "—";
  const s = Math.round(
    (new Date(run.ended_at).getTime() - new Date(run.started_at).getTime()) /
      1000,
  );
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
}

function runTriggerModeLabel(run: Run): string {
  if (run.event_id) return "事件";
  if (run.scheduled_at) return "定时";
  return "手动";
}

function RunList({
  runs,
  currentId,
  revisionId,
  entryNames,
  onSelect,
}: {
  runs: Run[];
  currentId?: string;
  revisionId: string;
  /** 当前修订的入口名称；找不到时显示入口原身份。 */
  entryNames: Map<string, string>;
  onSelect: (runId: string) => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const groups: { day: string; runs: Run[] }[] = [];
  for (const r of runs) {
    const day = dayLabel(r.started_at);
    const last = groups.at(-1);
    if (last?.day === day) last.runs.push(r);
    else groups.push({ day, runs: [r] });
  }

  const moveByKey = (runId: string, key: string): boolean => {
    const idx = runs.findIndex((item) => item.run_id === runId);
    if (idx < 0) return false;
    let nextIdx = -1;
    if (key === "ArrowDown") nextIdx = Math.min(runs.length - 1, idx + 1);
    else if (key === "ArrowUp") nextIdx = Math.max(0, idx - 1);
    else if (key === "Home") nextIdx = 0;
    else if (key === "End") nextIdx = runs.length - 1;
    if (nextIdx < 0 || nextIdx === idx) return nextIdx === idx;
    const target = runs[nextIdx];
    if (!target) return false;
    onSelect(target.run_id);
    const buttons = listRef.current?.querySelectorAll<HTMLButtonElement>("[data-run-item-id]");
    buttons?.[nextIdx]?.focus();
    return true;
  };

  return (
    <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto">
      {groups.map((g) => (
        <section key={g.day}>
          <h3 className="sticky top-0 z-10 flex items-center justify-between border-b border-border-soft bg-background/95 px-3.5 py-1 text-2xs font-medium text-faint backdrop-blur-[2px]">
            {g.day}
            <span className="font-mono font-normal tabular-nums">{g.runs.length}</span>
          </h3>
          <ul className="relative p-1.5">
            <span aria-hidden className="pointer-events-none absolute top-4 bottom-4 left-[17px] w-px bg-border-soft" />
            {g.runs.map((r) => {
              const [label, tone] = RUN_STATUS[r.status];
              const on = r.run_id === currentId;
              const current = r.revision_id === revisionId;
              const entryLabel = resolveEntryLabel(entryNames, r.entry_id);
              const calmStatus = r.status === "succeeded";
              const triggerMode = runTriggerModeLabel(r);
              return (
                <li key={r.run_id} className="relative">
                  <Tip
                    side="left"
                    content={`入口 ${entryLabel.label}（${triggerMode}触发）· 轮次 ${r.run_id} · ${current ? "当前修订" : "历史修订"} ${r.revision_id} · ↑/↓ 切换轮次`}
                  >
                    <button
                      type="button"
                      data-run-item-id={r.run_id}
                      onClick={() => onSelect(r.run_id)}
                      onKeyDown={(e) => {
                        if (moveByKey(r.run_id, e.key)) {
                          e.preventDefault();
                        }
                      }}
                      aria-current={on || undefined}
                      className={cn(
                        "relative flex w-full items-center gap-2 rounded-lg py-2 pr-2.5 pl-6 text-left transition-colors hover:bg-accent/60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        on && "bg-inset font-medium shadow-control ring-1 ring-border/85 ring-inset dark:bg-accent/80",
                      )}
                    >
                      <StatusDot
                        tone={tone}
                        pulse={tone === "live"}
                        className={cn(
                          "absolute top-1/2 left-[8px] -translate-y-1/2 ring-2",
                          on ? "ring-inset dark:ring-accent" : "ring-card",
                        )}
                      />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center justify-between gap-1.5">
                          <span className="flex min-w-0 items-baseline gap-1.5">
                            <span className="font-mono text-xs font-semibold text-foreground tabular-nums">
                              {beijingTime(r.started_at)}
                            </span>
                            <span className="flex-none text-[10.5px] text-muted-foreground">
                              {triggerMode}
                            </span>
                            <span className="font-mono text-2xs text-faint tabular-nums">
                              {duration(r)}
                            </span>
                          </span>
                          {calmStatus ? (
                            <span className="flex-none text-2xs text-faint">{label}</span>
                          ) : (
                            <Badge tone={tone} className="h-4.5 flex-none px-1.5 text-[10px]">
                              {label}
                            </Badge>
                          )}
                        </span>
                        <span className="mt-0.5 flex items-center gap-1.5 text-2xs">
                          <span
                            className={cn(
                              "min-w-0 flex-1 truncate",
                              entryLabel.resolved ? "text-body" : "font-mono text-muted-foreground",
                            )}
                          >
                            {entryLabel.label}
                          </span>
                          <span className="flex-none font-mono text-[10px] text-faint tabular-nums">
                            {shortId(r.run_id, "#")}
                          </span>
                          {!current && (
                            <span className="flex-none rounded border border-border-soft bg-card px-1 py-px font-mono text-[10px] text-muted-foreground tabular-nums">
                              旧 {shortId(r.revision_id, "r-")}
                            </span>
                          )}
                        </span>
                      </span>
                    </button>
                  </Tip>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}

const PLAN_OUTCOME: Record<Plan["status"], string> = {
  preview: "仅预览（未授权）",
  pending: "待人工确认",
  authorized: "已授权待发送",
  invalid: "未提交 · 计划已失效",
  submitted: "已生成原单",
};

function tradeOutcome(run: Run, result: NodeResult, plans: Plan[]): string {
  if (result.submission_problem) return `未提交 · ${result.submission_problem.message}`;
  if (!result.total) return "无交易意图";
  if (!plans.length) return run.status === "running" ? "尚未生成计划" : "未生成计划";

  const counts = new Map<string, number>();
  for (const plan of plans) {
    const env = ENVIRONMENT_LABEL[plan.environment];
    const base = plan.reason ? `${PLAN_OUTCOME[plan.status]}：${plan.reason}` : PLAN_OUTCOME[plan.status];
    const label = `${env} · ${base}`;
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return [...counts].map(([label, count]) => `${label}（${count}）`).join("；");
}

async function allPages<T>(load: (offset: number) => Promise<Page<T>>): Promise<Page<T>> {
  const items: T[] = [];
  while (true) {
    const page = await load(items.length);
    items.push(...page.items);
    if (!page.items.length || items.length >= page.total) return { ...page, items };
  }
}

interface RunViewProps {
  run: Run;
  /** 从当前修订节点检视跳转进入轮次时，自动展开对应节点的明细抽屉。 */
  initialNodeId?: string;
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  /** 工作流当前修订；与轮次原修订不同时在上下文条标出，并提供回到当前修订的入口。 */
  currentRevisionId?: string;
  /** 是否自动跟随最新正式轮次；关闭时固定在当前查看轮次。 */
  followLatest?: boolean;
  /** 当前工作流最新轮次标识，供切换跟随模式时定位。 */
  latestRunId?: string;
  /** 切换跟随最新轮次或固定本轮。 */
  onToggleFollowLatest?: (next: boolean) => void;
  /** 退出轮次视图、回到未选轮次的当前修订画布。 */
  onClearRun?: () => void;
}

function RunHistory(props: RunViewProps) {
  const { workflow_id, revision_id } = props.run;
  const basis = useQuery(revisionQueryOptions(workflow_id, revision_id));
  if (basis.isPending) return <RunSkeleton />;
  if (basis.error || basis.data?.revision_id !== revision_id || basis.data.workflow_id !== workflow_id) {
    return (
      <div className="grid flex-1 place-items-center p-6">
        <Banner tone="fail" variant="inline" role="alert" className="max-w-lg px-4 py-3 text-xs">
          轮次 {props.run.run_id} 的原修订 {revision_id} 无法读取 · {basis.error?.problem.message ?? "修订身份不一致"}
        </Banner>
      </div>
    );
  }
  return <RunDetail key={props.run.run_id} {...props} graph={basis.data.graph} />;
}

function BranchSelect({
  ariaLabel,
  value,
  branches,
  labelOf,
  onValueChange,
}: {
  ariaLabel: string;
  value: string;
  branches: RunBranch[];
  labelOf: (branch: RunBranch, idx: number) => string;
  onValueChange: (branchId: string) => void;
}) {
  return (
    <Select
      value={value}
      items={branches.map((b, idx) => ({ value: b.id, label: `${labelOf(b, idx)} (${b.nodeIds.length})` }))}
      onValueChange={(next) => {
        if (next) onValueChange(next);
      }}
    >
      <SelectTrigger
        size="sm"
        aria-label={ariaLabel}
        className="h-6.5 w-auto max-w-[148px] gap-1 border-border-soft bg-card px-2 text-2xs text-foreground shadow-none sm:max-w-[224px]"
      >
        <span className="flex min-w-0 items-center gap-1">
          <GitBranch aria-hidden className="size-3 shrink-0 text-faint" />
          <span className="min-w-0 truncate">
            <SelectValue />
          </span>
        </span>
      </SelectTrigger>
      <SelectContent align="start" className="min-w-[196px] max-w-[320px]">
        {branches.map((b, idx) => (
          <SelectItem key={b.id} value={b.id}>
            {labelOf(b, idx)} ({b.nodeIds.length})
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

type NodeSkip = PlanningSkip & Pick<Batch["intents"][number], "position" | "environment">;

function skipLabel(skip: NodeSkip, catalog: NodeCatalog) {
  return `${unitLabel(skip.position.unit_id, catalog)}（${ENVIRONMENT_LABEL[skip.environment]}）· ${securityText(skip.position)} · 跳过 · ${skip.reason}`;
}

type RunDrawerState =
  | { mode: "closed" }
  | { mode: "overview"; filter: "all" | "attention" }
  | { mode: "node"; resultId: string; portId?: string };

function nodeResultsForRun(results: readonly NodeResult[], runId: string): Map<string, NodeResult> {
  return new Map(
    results.filter((r) => r.run_id === runId).map((r) => [r.node_id, r]),
  );
}

function frozenSnapshotIdsForResults(results: readonly NodeResult[]): string[] {
  return Array.from(new Set(results.flatMap((r) => r.snapshot_ids ?? [])));
}

function overlayLabelForResult(
  result: NodeResult,
  tradeResultCompleted: boolean,
  count: string | undefined,
  defaultLabel: string,
): string | undefined {
  if (tradeResultCompleted) return "意图已计算";
  return result.status === "succeeded" && count ? undefined : defaultLabel;
}

export function RunDetail({
  run,
  initialNodeId,
  graph,
  kindName,
  catalog,
  currentRevisionId,
  followLatest = false,
  latestRunId,
  onToggleFollowLatest,
  onClearRun,
}: RunViewProps & { graph: Revision["graph"] }) {
  const go = useWorkflowNavigation();
  const stale = !!currentRevisionId && currentRevisionId !== run.revision_id;
  const nodes = graph.nodes;
  const results = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.runs.results(run.run_id, run.status),
      queryFn: (s) => allPages(offset => api.runResults(run.run_id, { offset, limit: 200 }, s)),
      topics: ["runs"],
    }),
  );
  const entry = nodes.find(n=>n.node_id===run.entry_id)?.config;
  const hasTrades = nodes.some((n) => run.node_ids.includes(n.node_id) && n.config.kind === "trade");
  const execution = useQuery(
    workbenchQueryOptions({
      queryKey: [...queryKeys.runs.execution(run.run_id), run.status],
      queryFn: async (signal) => {
        const { items: [batch] } = await api.batches({ run_id: run.run_id, limit: 1 }, signal);
        const plansByNode = new Map<string, Plan[]>();
        const skipsByNode = new Map<string, NodeSkip[]>();
        if (!batch) {
          return {
            batch: null as Batch | null,
            allPlans: [] as Plan[],
            allSkips: [] as NodeSkip[],
            plansByNode,
            skipsByNode,
          };
        }
        const intents = new Map(batch.intents.map((intent) => [intent.intent_id, intent]));
        const [plans, skips] = await Promise.all([
          allPages((offset) => api.plans({ batch_id: batch.batch_id, offset, limit: 200 }, signal)),
          allPages((offset) => api.batchSkips(batch.batch_id, { offset, limit: 200 }, signal)),
        ]);
        for (const plan of plans.items) {
          const nodeIds = new Set(plan.intent_ids.map((id) => intents.get(id)?.node_id ?? plan.main_node_id));
          for (const nodeId of nodeIds) {
            const group = plansByNode.get(nodeId) ?? [];
            group.push(plan);
            plansByNode.set(nodeId, group);
          }
        }
        const allSkips: NodeSkip[] = [];
        for (const skip of skips.items) {
          const intent = intents.get(skip.intent_id);
          if (!intent) continue;
          const enriched: NodeSkip = { ...skip, position: intent.position, environment: intent.environment };
          allSkips.push(enriched);
          const group = skipsByNode.get(intent.node_id) ?? [];
          group.push(enriched);
          skipsByNode.set(intent.node_id, group);
        }
        return {
          batch,
          allPlans: plans.items,
          allSkips,
          plansByNode,
          skipsByNode,
        };
      },
      enabled: hasTrades,
      topics: ["plans", "runs"],
    }),
  );
  const byNode = nodeResultsForRun(results.data?.items ?? [], run.run_id);
  const list = run.node_ids.flatMap(id => byNode.get(id) ?? []);
  const frozenSnapshotIds = useMemo(
    () => frozenSnapshotIdsForResults(list),
    [list.map((r) => `${r.result_id}:${(r.snapshot_ids ?? []).join(",")}`).join("|")],
  );
  const runSnapshotsQuery = useQuery(
    snapshotBatchQueryOptions(frozenSnapshotIds, { enabled: frozenSnapshotIds.length > 0 }),
  );
  const runSnapshots = runSnapshotsQuery.data ?? [];
  const runFormulas = useMemo<Definition[]>(() => {
    const byFormulaId = new Map<string, Definition>();
    for (const snap of runSnapshots) {
      if (!byFormulaId.has(snap.definition.formula_id)) {
        byFormulaId.set(snap.definition.formula_id, snap.definition);
      }
    }
    return [...byFormulaId.values()];
  }, [runSnapshots]);
  const [tracedSubject, setTracedSubject] = useState<Subject>();
  const tracedKey = tracedSubject ? subjectKey(tracedSubject) : "";
  const [stockSearchInput, setStockSearchInput] = useState("");
  const [stockSearchQuery, setStockSearchQuery] = useState("");
  const stockTraceQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.runs.stockTrace(run.run_id, stockSearchQuery),
      queryFn: (s) => api.traceRunStock(run.run_id, stockSearchQuery, s),
      enabled: Boolean(stockSearchQuery),
    }),
  );
  const activeStockTrace: RunStockTrace | undefined =
    stockSearchQuery && stockTraceQuery.data?.run_id === run.run_id ? stockTraceQuery.data : undefined;
  const memberTraceQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.runs.memberTrace(run.run_id, tracedKey),
      queryFn: (s) => api.memberTrace(run.run_id, tracedSubject!, s),
      enabled: Boolean(tracedSubject),
    }),
  );
  const activeTrace = tracedSubject && memberTraceQuery.data?.run_id === run.run_id ? memberTraceQuery.data : undefined;
  const pathHighlight = useMemo<PathHighlight | undefined>(() => {
    if (activeStockTrace && activeStockTrace.matches.length > 0) {
      const nodeIds = new Set<string>();
      const portKeys = new Set<string>();
      const edgeIds = new Set<string>();
      for (const match of activeStockTrace.matches) {
        for (const nid of match.visited_node_ids) nodeIds.add(nid);
        for (const eid of match.traversed_edge_ids) edgeIds.add(eid);
        for (const hop of match.hops) {
          if (hop.port_id) portKeys.add(`${hop.node_id}:${hop.port_id}`);
        }
      }
      return { nodeIds, portKeys, edgeIds };
    }
    if (!activeTrace) return undefined;
    return {
      nodeIds: new Set(activeTrace.node_ids),
      portKeys: new Set(
        activeTrace.hops
          .filter((h) => Boolean(h.port_id))
          .map((h) => `${h.node_id}:${h.port_id}`),
      ),
      edgeIds: new Set(activeTrace.edge_ids),
    };
  }, [activeStockTrace, activeTrace]);
  const branches = useMemo(
    () => extractRunBranches(run.node_ids, nodes, graph.edges),
    [run.node_ids, nodes, graph.edges],
  );
  const [activeBranchId, setActiveBranchId] = useState<string>();
  const activeBranch = branches.find((b) => b.id === activeBranchId) ?? branches[0];
  const branchList = activeBranch
    ? activeBranch.nodeIds.flatMap((id) => byNode.get(id) ?? [])
    : list;
  const covered = new Set(run.node_ids);
  const overlay = new Map<string, Overlay>();
  for (const n of nodes) {
    const id = n.node_id;
    const r = byNode.get(id);
    if (id === run.entry_id) {
      overlay.set(id, { label: "发起入口", tone: run.status === "running" ? "live" : "mute" });
    } else if (!covered.has(id)) {
      overlay.set(id, { label: "未参与本轮", tone: "mute", quiet: true });
    } else if (r) {
      const [label, tone] = RESULT_STATUS[r.status];
      const known = r.status === "succeeded" || r.status === "partial";
      const nodeFailed = isNodeFailureStatus(r.status);
      const trade = n.config.kind === "trade";
      const independent = n.config.kind === "route" && n.config.match_mode === "independent";
      const tradeAction = n.config.kind === "trade" ? n.config.action : undefined;
      const count = known
        ? resultCountText(n.config.kind, r, independent ? "不可计算" : undefined, tradeAction)
        : undefined;
      const tradeResultCompleted = trade && r.status === "succeeded";
      const showLabel = overlayLabelForResult(r, tradeResultCompleted, count, label);
      const incompPort = r.ports.find((p) => p.port_id === ROUTE_INCOMPUTABLE_PORT_ID);
      const abnormal = nodeFailed || (incompPort ? incompPort.total > 0 : r.skipped_total > 0);
      let portsOverlay: Record<string, PortStatOverlay> | undefined;
      if (n.config.kind === "route" && r.ports.length > 0) {
        portsOverlay = {};
        for (const p of r.ports) {
          const portKnown = p.status === "succeeded" || p.status === "partial";
          const connected = graph.edges.some(
            (e) => e.kind === "data" && e.source_node_id === id && e.source_port_id === p.port_id,
          );
          portsOverlay[p.port_id] = {
            portId: p.port_id,
            total: p.total,
            skippedTotal: p.skipped_total,
            status: p.status,
            ratioPercent:
              p.hit_ratio != null
                ? Math.round(p.hit_ratio * 1000) / 10
                : calcPortRatioPercent(p.total, r.input_total, portKnown),
            connected,
            abnormal: p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && p.total > 0,
          };
        }
      }
      overlay.set(id, {
        label: showLabel,
        tone: tradeResultCompleted ? "mute" : tone,
        count,
        outputTotal: known ? r.total : undefined,
        title: r.problem?.message ?? r.submission_problem?.message,
        inputTotal: r.input_total,
        known,
        abnormal,
        ports: portsOverlay,
      });
    }
  }
  const nodeOf = (nodeId: string) => nodes.find((x) => x.node_id === nodeId);
  const kindOf = (nodeId: string) => {
    const n = nodeOf(nodeId);
    if (!n) return "节点";
    if (n.config.kind === "trade") return TRADE_ACTION_LABEL[n.config.action];
    return kindName(n.config.kind);
  };
  const [label, tone] = RUN_STATUS[run.status];
  const [drawerState, setDrawerState] = useState<RunDrawerState>({ mode: "closed" });
  const initialNodeOpenedRef = useRef(false);
  const [drawerWide, setDrawerWide] = useState(false);
  const [traceExpanded, setTraceExpanded] = useState(false);
  const drawerResultId = drawerState.mode === "node" ? drawerState.resultId : undefined;
  const drawerPortId = drawerState.mode === "node" ? drawerState.portId : undefined;
  const branchRouteOutlet = (branch: RunBranch): { nodeId: string; portId: string; label: string } | undefined => {
    if (!branch.routePorts) return undefined;
    for (let i = branch.nodeIds.length - 1; i >= 0; i -= 1) {
      const nid = branch.nodeIds[i]!;
      const pid = branch.routePorts[nid];
      if (pid) return { nodeId: nid, portId: pid, label: outputPortLabel(nodeOf(nid), pid) };
    }
    return undefined;
  };
  const branchLabel = (branch: RunBranch, idx: number) => {
    const leaf = nodeOf(branch.leafNodeId);
    const outlet = branchRouteOutlet(branch);
    if (leaf?.config.kind === "trade") {
      const action = leaf.config.action;
      const sameActionCount = branches.filter((b) => {
        const cfg = nodeOf(b.leafNodeId)?.config;
        return cfg?.kind === "trade" && cfg.action === action;
      }).length;
      const label = TRADE_ACTION_LABEL[action];
      const base = `${label}链路`;
      if (sameActionCount <= 1) return base;
      return outlet ? `${label} · ${outlet.label}` : `${base} ${idx + 1}`;
    }
    if (outlet) {
      return `${outlet.label} → ${kindOf(branch.leafNodeId)}`;
    }
    return `分支 ${idx + 1} · ${kindOf(branch.leafNodeId)}`;
  };
  const selectBranch = (branchId: string) => {
    setActiveBranchId(branchId);
    const nextBranch = branches.find((b) => b.id === branchId);
    if (!nextBranch || !drawerResultId) return;
    const cur = list.find((r) => r.result_id === drawerResultId);
    if (cur && nextBranch.nodeIds.includes(cur.node_id)) {
      const matchedPort = nextBranch.routePorts?.[cur.node_id];
      if (matchedPort) {
        setDrawerState({ mode: "node", resultId: cur.result_id, portId: matchedPort });
      }
      return;
    }
    const nextResults = nextBranch.nodeIds.flatMap((id) => byNode.get(id) ?? []);
    const target = nextResults[nextResults.length - 1] ?? nextResults[0];
    if (target) {
      setDrawerState({
        mode: "node",
        resultId: target.result_id,
        portId: nextBranch.routePorts?.[target.node_id],
      });
    }
  };
  const openDrawerFor = (rid: string, portId?: string) => {
    const target = list.find((r) => r.result_id === rid);
    let nextBranch = activeBranch;
    if (target && branches.length > 1) {
      if (portId) {
        const portMatched = branches.find((b) => b.routePorts?.[target.node_id] === portId);
        if (portMatched && portMatched.id !== activeBranch?.id) {
          setActiveBranchId(portMatched.id);
          nextBranch = portMatched;
        } else if (!activeBranch?.nodeIds.includes(target.node_id)) {
          const nodeMatched = branches.find((b) => b.nodeIds.includes(target.node_id));
          if (nodeMatched) {
            setActiveBranchId(nodeMatched.id);
            nextBranch = nodeMatched;
          }
        }
      } else if (!activeBranch?.nodeIds.includes(target.node_id)) {
        const matched = branches.find((b) => b.nodeIds.includes(target.node_id));
        if (matched) {
          setActiveBranchId(matched.id);
          nextBranch = matched;
        }
      }
    }
    const resolvedPort = portId ?? (target ? nextBranch?.routePorts?.[target.node_id] : undefined);
    setDrawerState({ mode: "node", resultId: rid, portId: resolvedPort });
  };
  useEffect(() => {
    if (!initialNodeId || initialNodeOpenedRef.current) return;
    const target = byNode.get(initialNodeId);
    if (!target) return;
    initialNodeOpenedRef.current = true;
    openDrawerFor(target.result_id);
  }, [initialNodeId, results.data]);
  const handleDrawerPortChange = (nextPortId: string) => {
    if (drawerState.mode !== "node") return;
    setDrawerState({ mode: "node", resultId: drawerState.resultId, portId: nextPortId });
    if (!drawerResult || branches.length <= 1) return;
    if (activeBranch?.routePorts?.[drawerResult.node_id] === nextPortId) return;
    const matched = branches.find((b) => b.routePorts?.[drawerResult.node_id] === nextPortId);
    if (matched) setActiveBranchId(matched.id);
  };
  const drawerIndex = branchList.findIndex((r) => r.result_id === drawerResultId);
  const drawerResult = drawerIndex >= 0 ? branchList[drawerIndex] : list.find((r) => r.result_id === drawerResultId);
  const activeBranchIndex = activeBranch ? branches.findIndex((b) => b.id === activeBranch.id) : -1;
  const activeBranchName = activeBranch && activeBranchIndex >= 0 ? branchLabel(activeBranch, activeBranchIndex) : undefined;
  const ok = list.filter((r) => r.status === "succeeded" || r.status === "partial").length;
  const pct = list.length > 0 ? Math.round((ok / list.length) * 100) : 0;

  const describeSwimlaneStep = (r: NodeResult, meta: ReturnType<typeof describeResult>) => {
    const branchPortId = activeBranch?.routePorts?.[r.node_id];
    const portResult = branchPortId ? r.ports.find((p) => p.port_id === branchPortId) : undefined;
    const portLabel = branchPortId ? outputPortLabel(meta.node, branchPortId) : undefined;
    const isRouteOutlet =
      meta.node?.config.kind === "route" &&
      Boolean(branchPortId) &&
      Boolean(portLabel) &&
      (meta.node.config.rules.length > 1 ||
        branchPortId === ROUTE_OTHER_PORT_ID ||
        branchPortId === ROUTE_INCOMPUTABLE_PORT_ID ||
        (portLabel !== "满足" && portLabel !== "筛选通过"));
    const portKnown = portResult
      ? portResult.status === "succeeded" || portResult.status === "partial"
      : meta.known;
    const countText = portResult ? (portKnown ? portResult.total : "—") : meta.known ? r.total : "—";
    const ratio =
      portResult && portKnown
        ? formatPortRatio(calcPortRatioPercent(portResult.total, r.input_total, portKnown))
        : undefined;
    const dotTone: Tone = portResult
      ? portResult.status === "failed" || portResult.status === "read_failed" || portResult.status === "blocked"
        ? "fail"
        : branchPortId === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && portResult.total > 0
          ? "warn"
          : RESULT_STATUS[portResult.status][1]
      : meta.outcomeTone === "fail"
        ? "fail"
        : meta.attention
          ? "warn"
          : meta.statusTone;
    return {
      branchPortId,
      portResult,
      portLabel,
      isRouteOutlet,
      portKnown,
      countText,
      ratio,
      dotTone,
    };
  };

  /** 计算单个节点的执行进度文案、语气与阻挡项，供底部汇总表与右侧抽屉复用。 */
  const describeResult = (r: NodeResult) => {
    const [statusLabel, statusTone] = RESULT_STATUS[r.status];
    const known = r.status === "succeeded" || r.status === "partial";
    const node = nodeOf(r.node_id);
    const kind = node?.config.kind;
    const tradeAction = node?.config.kind === "trade" ? node.config.action : undefined;
    const independent = node?.config.kind === "route" && node.config.match_mode === "independent";
    const trade = kind === "trade";
    let outcome = r.problem?.message;
    let outcomeTone: "mute" | "ok" | "warn" | "info" | "fail" = r.problem ? "fail" : "mute";
    if (trade && known) {
      if (r.submission_problem || !r.total || execution.data) {
        outcome = tradeOutcome(run, r, execution.data?.plansByNode.get(r.node_id) ?? []);
        if (execution.error && !r.submission_problem && r.total) outcome += " · 刷新失败，显示上次记录";
        if (r.submission_problem || outcome.startsWith("未提交")) outcomeTone = "warn";
        else if (outcome.includes("已生成原单")) outcomeTone = "ok";
        else if (outcome.includes("待人工确认") || outcome.includes("已授权待发送")) outcomeTone = "info";
      } else {
        outcome = execution.error ? "执行进度读取失败" : "读取执行进度…";
        if (execution.error) outcomeTone = "warn";
      }
    }
    const summary = node ? nodeSummary(node.config, catalog) : undefined;
    const plans = execution.data?.plansByNode.get(r.node_id) ?? [];
    const skips = execution.data?.skipsByNode.get(r.node_id) ?? [];
    const badgeLabel = trade && r.status === "succeeded" ? "意图已计算" : statusLabel;
    const badgeTone: Tone = trade && r.status === "succeeded" ? "mute" : statusTone;
    const attention = outcomeTone === "fail" || outcomeTone === "warn" || skips.length > 0;
    return {
      statusLabel,
      statusTone,
      badgeLabel,
      badgeTone,
      known,
      node,
      tradeAction,
      kind,
      independent,
      trade,
      outcome,
      outcomeTone,
      summary,
      plans,
      skips,
      attention,
    };
  };

  const attentionResults = list.filter((r) => describeResult(r).attention);
  const drawerWidthToggle = (
    <Tip content={drawerWide ? "恢复标准抽屉宽度" : "加宽抽屉以容纳更多因子列"}>
      <Toggle
        render={<Button size="icon" variant="ghost" />}
        aria-label={drawerWide ? "恢复标准抽屉宽度" : "加宽抽屉"}
        pressed={drawerWide}
        onPressedChange={setDrawerWide}
      >
        {drawerWide ? <Minimize2 className="size-3.5" /> : <Maximize2 className="size-3.5" />}
      </Toggle>
    </Tip>
  );
  const drawerOpen = drawerState.mode !== "closed";
  const drawerPanelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!drawerOpen) return;
    drawerPanelRef.current?.focus();
  }, [drawerOpen]);
  const drawerMeta = drawerResult ? describeResult(drawerResult) : undefined;
  const overviewFilter = drawerState.mode === "overview" ? drawerState.filter : "all";
  const overviewList =
    overviewFilter === "attention" && attentionResults.length > 0 ? attentionResults : list;
  const runStatusLabel =
    hasTrades && (run.status === "succeeded" || run.status === "partial") ? `计算${label}` : label;
  const entryDisplayName = entry?.kind === "trigger" ? entry.name : run.entry_id;

  const failedNodesCount = list.filter((r) => isNodeFailureStatus(r.status)).length;
  const incomputableNodesCount = list.filter((r) => (r.skipped_total ?? 0) > 0).length;
  const allPlans = execution.data?.allPlans ?? [];
  const allSkips = execution.data?.allSkips ?? [];
  const batchIntents = execution.data?.batch?.intents ?? [];
  const computedIntentCount =
    batchIntents.length > 0
      ? batchIntents.length
      : list
          .filter((r) => nodeOf(r.node_id)?.config.kind === "trade" && (r.status === "succeeded" || r.status === "partial"))
          .reduce((sum, r) => sum + r.total, 0);
  const submittedPlansCount = allPlans.filter((p) => p.status === "submitted").length;
  const pendingPlansCount = allPlans.filter((p) => p.status === "pending" || p.status === "authorized").length;
  const previewPlansCount = allPlans.filter((p) => p.status === "preview").length;
  const involvedEnvs = useMemo<TradingEnvironment[]>(() => {
    const envSet = new Set<TradingEnvironment>();
    for (const intent of batchIntents) envSet.add(intent.environment);
    for (const plan of allPlans) envSet.add(plan.environment);
    if (envSet.size === 0 && hasTrades) {
      const unitById = new Map(catalog.units.map((u) => [u.unit_id, u]));
      for (const nid of run.node_ids) {
        const n = nodes.find((x) => x.node_id === nid);
        if (n?.config.kind === "trade") {
          for (const uid of n.config.unit_ids) {
            const unit = unitById.get(uid);
            if (unit) envSet.add(unit.environment);
          }
        }
      }
    }
    const ordered: TradingEnvironment[] = [];
    if (envSet.has("live")) ordered.push("live");
    if (envSet.has("simulated")) ordered.push("simulated");
    return ordered;
  }, [batchIntents, allPlans, hasTrades, catalog.units, run.node_ids, nodes]);
  const hasRunDigest =
    involvedEnvs.length > 0 ||
    failedNodesCount > 0 ||
    incomputableNodesCount > 0 ||
    (hasTrades && Boolean(execution.data));

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ContextStrip>
        <h2 className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs font-semibold">
          <span className="max-w-full truncate">
            入口 {entryDisplayName} · 轮次 <span className="font-mono">{shortId(run.run_id, "#")}</span>
          </span>
          <Badge tone={tone}>
            {runStatusLabel}
          </Badge>
          {involvedEnvs.map((env) => (
            <EnvironmentPill key={env} environment={env} className="h-[18px] px-1.5 font-normal" />
          ))}
          {run.details_pruned && (
            <Badge tone="mute" title="非交易受保护的普通逐股中间明细已按保留天数清理，摘要与交易依据仍保留">
              已清理
            </Badge>
          )}
          {onToggleFollowLatest && (
            <Button
              size="sm"
              variant={followLatest ? "secondary" : "ghost"}
              className="h-6 px-2 text-2xs"
              aria-pressed={followLatest}
              onClick={() => onToggleFollowLatest(!followLatest)}
            >
              {followLatest ? "跟随最新轮次" : latestRunId && latestRunId !== run.run_id ? "已固定本轮 · 切至最新" : "已固定本轮"}
            </Button>
          )}
        </h2>
        <form
          className="flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault();
            const q = stockSearchInput.trim();
            setTracedSubject(undefined);
            setStockSearchQuery(q);
          }}
        >
          <div className="relative flex items-center">
            <Search aria-hidden className="pointer-events-none absolute left-2 size-3 text-faint" />
            <Input
              aria-label="按代码或简称追踪股票"
              placeholder="代码或简称追踪…"
              value={stockSearchInput}
              onChange={(e) => setStockSearchInput(e.target.value)}
              className="h-6.5 w-36 pl-6.5 pr-2 text-2xs sm:w-44"
            />
          </div>
          <Button type="submit" size="sm" variant="secondary" className="h-6.5 px-2 text-2xs">
            追踪
          </Button>
          {stockSearchQuery && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6.5 px-1.5 text-2xs"
              aria-label="清除股票追踪"
              onClick={() => {
                setStockSearchInput("");
                setStockSearchQuery("");
              }}
            >
              <X className="size-3" />
            </Button>
          )}
        </form>
        {stale ? (
          <span className="ml-auto flex flex-none items-center gap-2 text-2xs whitespace-nowrap @6xl:order-3 @6xl:pl-2">
            <Tip content={`本轮执行时的修订 ${run.revision_id}；编辑图使用当前修订 ${currentRevisionId}`}>
              <span className="cursor-help rounded-[5px] border border-border-soft bg-card px-1.5 py-0.5 font-mono text-muted-foreground">
                旧修订 {shortId(run.revision_id, "r-")}
              </span>
            </Tip>
            <button
              type="button"
              className="font-medium text-foreground hover:underline"
              onClick={() => (onClearRun ? onClearRun() : go(run.workflow_id))}
            >
              回到当前修订
            </button>
          </span>
        ) : (
          <span className="ml-auto flex flex-none items-center gap-2 text-2xs whitespace-nowrap @6xl:order-3 @6xl:pl-2">
            <CopyableId
              value={run.revision_id}
              label="原修订编号"
              display={`原修订 ${shortId(run.revision_id, "r-")}`}
            />
            {onClearRun && (
              <Tip content="取消选择轮次，返回当前修订纯净画布">
                <button
                  type="button"
                  className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
                  onClick={onClearRun}
                >
                  <X aria-hidden className="size-3" />
                  退出轮次
                </button>
              </Tip>
            )}
          </span>
        )}
        <p className="flex basis-full flex-wrap items-center gap-x-2.5 gap-y-1 text-2xs text-muted-foreground @6xl:order-2 @6xl:basis-auto">
          <span className="font-mono whitespace-nowrap tabular-nums">{beijingTime(run.started_at)} 开始</span>
          {run.ended_at && (
            <span className="font-mono whitespace-nowrap tabular-nums sm:border-l sm:border-border-soft sm:pl-2.5">
              {beijingTime(run.ended_at)} 结束 · 用时 {duration(run)}
            </span>
          )}
          <span className="font-mono whitespace-nowrap tabular-nums sm:border-l sm:border-border-soft sm:pl-2.5">
            截止 {beijingTime(run.deadline)}
          </span>
          <span className="hidden whitespace-nowrap sm:inline sm:border-l sm:border-border-soft sm:pl-2.5">
            最长轮次 {run.run_seconds} 秒 · 实时结果 {run.result_seconds} 秒 · 计划 {run.plan_seconds} 秒
          </span>
          {hasRunDigest && (
            <span
              data-testid="run-summary-strip"
              className="ml-auto inline-flex flex-wrap items-center gap-1.5 font-mono text-[11px] tabular-nums"
            >
              {hasTrades && execution.data && (
                <button
                  type="button"
                  onClick={() => setDrawerState({ mode: "overview", filter: "all" })}
                  className="inline-flex items-center gap-1.5 rounded-md border border-border-soft bg-card/85 px-2 py-0.5 text-2xs text-body transition-colors hover:border-border hover:bg-card hover:text-foreground"
                >
                  <span>意图 {computedIntentCount}</span>
                  <span className="text-faint">·</span>
                  <span>计划 {allPlans.length}</span>
                  {submittedPlansCount > 0 && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="font-medium text-foreground">原单 {submittedPlansCount}</span>
                    </>
                  )}
                  {pendingPlansCount > 0 && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="font-medium text-warn-fg">待确认 {pendingPlansCount}</span>
                    </>
                  )}
                  {previewPlansCount > 0 && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="text-faint">预览 {previewPlansCount}</span>
                    </>
                  )}
                  {allSkips.length > 0 && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="font-medium text-warn-fg">规划跳过 {allSkips.length}</span>
                    </>
                  )}
                </button>
              )}
              {failedNodesCount > 0 && (
                <Badge tone="fail" className="h-4.5 px-1.5 text-[10px]">
                  失败节点 {failedNodesCount}
                </Badge>
              )}
              {incomputableNodesCount > 0 && (
                <Badge tone="warn" className="h-4.5 px-1.5 text-[10px]">
                  含跳过节点 {incomputableNodesCount}
                </Badge>
              )}
            </span>
          )}
        </p>
      </ContextStrip>
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
      <section aria-label="轮次原修订画布" className="relative min-h-0 min-w-0 flex-1">
        <Canvas
          graph={graph}
          kindName={kindName}
          formulas={runFormulas}
          editable={false}
          fitKey={`${run.run_id}:${run.revision_id}`}
          autoResolveCollisions
          selection={drawerResult ? { node: drawerResult.node_id, portId: drawerPortId } : undefined}
          summary={(id) => nodeSummary(nodes.find((n) => n.node_id === id)!.config, catalog)}
          summaryLines={(id) => nodeSummaryLines(nodes.find((n) => n.node_id === id)!.config, catalog)}
          overlay={overlay}
          highlight={pathHighlight}
          onSelect={(s) => {
            const rid = s && "node" in s ? byNode.get(s.node)?.result_id : undefined;
            if (rid) openDrawerFor(rid, s && "node" in s ? s.portId : undefined);
            else setDrawerState({ mode: "closed" });
          }}
          topLeftPanel={
            stockSearchQuery ? (
              <div
                data-testid="stock-trace-panel"
                className="flex max-h-[min(520px,calc(100dvh-176px))] w-[min(436px,calc(100vw-340px))] flex-col overflow-hidden rounded-xl border border-border bg-card/96 text-2xs shadow-popover backdrop-blur-xs"
              >
                <div className="flex flex-none items-center gap-2 border-b border-border-soft bg-inset/50 px-3.5 py-2">
                  <Search aria-hidden className="size-3 text-muted-foreground" />
                  <span className="truncate font-semibold text-foreground">按股追溯：{stockSearchQuery}</span>
                  {stockTraceQuery.error ? (
                    <Badge tone="warn">读取失败</Badge>
                  ) : activeStockTrace?.detail_state === "pruned" ? (
                    <Badge tone="mute">已清理</Badge>
                  ) : activeStockTrace?.detail_state === "empty" ? (
                    <Badge tone="mute">当轮为空</Badge>
                  ) : activeStockTrace ? (
                    <Badge tone="ok" className="font-mono tabular-nums">
                      {activeStockTrace.matches.length} 只命中
                    </Badge>
                  ) : null}
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="ml-auto h-5 flex-none px-1.5 text-2xs"
                    onClick={() => {
                      setStockSearchInput("");
                      setStockSearchQuery("");
                    }}
                  >
                    <X className="size-3" />
                    关闭
                  </Button>
                </div>
                <div className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
                  {(stockTraceQuery.isLoading && !activeStockTrace && !stockTraceQuery.error) && (
                    <div className="space-y-1.5 p-3.5">
                      <Skeleton className="h-5 w-2/3" />
                      <Skeleton className="h-14 w-full rounded-lg" />
                    </div>
                  )}
                  {stockTraceQuery.error && (
                    <div className="p-3.5">
                      <Banner tone="fail" variant="inline" role="alert">
                        读取失败：{stockTraceQuery.error.problem.message}
                      </Banner>
                    </div>
                  )}
                  {activeStockTrace?.detail_state === "pruned" && (
                    <div className="p-3.5">
                      <Banner tone="mute" variant="inline">
                        已清理：该轮次超过保留期限的非交易逐股中间明细已清理；各节点出口计数、集合统计分母及受保护交易依据仍完整保留。
                      </Banner>
                    </div>
                  )}
                  {activeStockTrace?.detail_state === "empty" && (
                    <div className="p-3.5">
                      <Banner tone="mute" variant="inline">
                        当轮为空：本轮次未命中与「{activeStockTrace.query}」匹配的证券记录。
                      </Banner>
                    </div>
                  )}
                  {activeStockTrace?.matches.map((match: StockTraceMatch) => (
                    <div
                      key={`${match.security.market}.${match.security.code}`}
                      className="space-y-2.5 px-3.5 py-3"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs font-semibold text-foreground">
                          <SecurityLabel security={match.security} />
                        </span>
                        <span className="font-mono text-faint tabular-nums">
                          经过 {match.visited_node_ids.length} 节点 · {match.hops.length} 条记录
                        </span>
                        {match.protected && <Badge tone="ok">受保护交易依据</Badge>}
                      </div>
                      {match.hops.length > 0 && (
                        <ul className="divide-y divide-border-soft/70 overflow-hidden rounded-lg bg-inset/55">
                          {match.hops.map((hop, idx) => {
                            const canJump = list.some((r) => r.result_id === hop.result_id);
                            return (
                              <li
                                key={`${hop.result_id}-${hop.port_id ?? "end"}-${idx}`}
                                className="px-2.5 py-1.5"
                              >
                                <div className="flex flex-wrap items-center gap-1.5">
                                  {canJump ? (
                                    <button
                                      type="button"
                                      onClick={() => openDrawerFor(hop.result_id, hop.port_id ?? undefined)}
                                      className="font-medium text-foreground transition-colors hover:text-primary hover:underline"
                                    >
                                      {hop.node_name || kindName(hop.node_kind)}
                                    </button>
                                  ) : (
                                    <span className="font-medium text-foreground">
                                      {hop.node_name || kindName(hop.node_kind)}
                                    </span>
                                  )}
                                  {hop.port_id && (
                                    <Badge
                                      tone={hop.port_id === ROUTE_INCOMPUTABLE_PORT_ID || hop.member_kind === "skipped" ? "warn" : "mute"}
                                    >
                                      {outputPortLabel(nodes.find((n) => n.node_id === hop.node_id), hop.port_id)}
                                    </Badge>
                                  )}
                                  {hop.rank != null && <span className="font-mono text-muted-foreground tabular-nums">第 {hop.rank} 名</span>}
                                  {hop.score != null && <span className="font-mono text-muted-foreground tabular-nums">分 {num(hop.score)}</span>}
                                  {hop.watchlist_snapshot && (
                                    <span className="font-mono text-muted-foreground tabular-nums">
                                      入池价 {hop.watchlist_snapshot.entry_price != null ? formatPrice(hop.watchlist_snapshot.entry_price, match.security) : "不可算"}
                                      {hop.watchlist_snapshot.entry_rank != null ? ` · 入池第 ${hop.watchlist_snapshot.entry_rank} 名` : ""}
                                    </span>
                                  )}
                                </div>
                                {hop.order_event && (
                                  <p className="mt-0.5 font-mono text-muted-foreground tabular-nums">
                                    委托事件：累计成交 {hop.order_event.cumulative_filled_shares} 股
                                  </p>
                                )}
                                {hop.problem && <p className="mt-0.5 text-warn-fg">{hop.problem.message}</p>}
                              </li>
                            );
                          })}
                        </ul>
                      )}
                      {match.units.length > 0 && (
                        <div className="divide-y divide-border-soft/70 border-t border-border-soft pt-2">
                          {match.units.map((unit: UnitTradeTrace) => (
                            <div key={unit.unit_id} className="space-y-1 py-1.5 first:pt-0 last:pb-0">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <PeekLink
                                  target={{ kind: "unit", id: unit.unit_id }}
                                  className="font-medium text-foreground transition-colors hover:text-primary hover:underline"
                                >
                                  {unitLabel(unit.unit_id, catalog)}
                                </PeekLink>
                                <EnvironmentPill environment={unit.environment} />
                                <span className="font-mono text-faint tabular-nums">
                                  计划 {unit.plans.length} · 原单 {unit.orders.length} · 成交 {unit.fills.length}
                                </span>
                              </div>
                              {unit.plans.map((plan) => (
                                <div key={plan.plan_id} className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 font-mono text-body tabular-nums">
                                  <span>
                                    {TRADE_ACTION_LABEL[plan.action]} ·{" "}
                                    <span className={plan.side === "buy" ? "font-semibold text-buy-fg" : "font-semibold text-sell-fg"}>
                                      {plan.side === "buy" ? "买" : "卖"}
                                    </span>{" "}
                                    {plan.shares} 股 @ {formatPrice(plan.limit_price, match.security)}（{plan.current_shares} → {plan.target_shares}）· {PLAN_OUTCOME[plan.status]}
                                  </span>
                                  <PeekLink
                                    target={{ kind: "plan", id: plan.plan_id }}
                                    className="inline-flex items-center gap-0.5 text-info-fg hover:underline"
                                  >
                                    {shortId(plan.plan_id, "P-")}
                                    <ArrowUpRight aria-hidden className="size-2.5" />
                                  </PeekLink>
                                </div>
                              ))}
                              {unit.skips.map((skip) => (
                                <p key={skip.intent_id} className="text-warn-fg">
                                  跳过（{skip.node_name}）：{skip.reason}
                                </p>
                              ))}
                              {unit.orders.map((ord) => (
                                <div key={ord.order_id} className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 font-mono text-muted-foreground tabular-nums">
                                  <PeekLink
                                    target={{ kind: "order", id: ord.order_id }}
                                    className="inline-flex items-center gap-0.5 text-info-fg hover:underline"
                                  >
                                    原单 {shortId(ord.order_id, "O-")}
                                    <ArrowUpRight aria-hidden className="size-2.5" />
                                  </PeekLink>
                                  <span>
                                    · 已成 {ord.filled_shares} 股 · {orderTerminationLabel(ord.termination, ord.filled_shares)}
                                  </span>
                                </div>
                              ))}
                              {unit.fills.map((fill) => (
                                <p key={fill.fill_id} className="font-mono text-muted-foreground tabular-nums">
                                  成交 {fill.shares} 股 · 金额 {yuan(fill.amount)}
                                </p>
                              ))}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                  {activeStockTrace && activeStockTrace.formula_snapshots.length > 0 && (
                    <div className="bg-inset/35 px-3.5 py-2 text-2xs text-muted-foreground">
                      <span className="font-medium text-foreground">冻结公式快照：</span>
                      {activeStockTrace.formula_snapshots.map((snap) => snap.definition.name).join("、")}
                    </div>
                  )}
                </div>
              </div>
            ) : tracedSubject ? (
              <div className="flex items-center gap-2 rounded-lg border border-border-soft bg-card/95 px-2.5 py-1.5 text-2xs shadow-control backdrop-blur-xs">
                <StatusDot tone="live" />
                <span className="font-medium text-foreground">
                  实际路径高亮：{securityText(activeTrace?.subject ?? tracedSubject)}
                </span>
                {activeTrace && (
                  <span className="font-mono text-muted-foreground tabular-nums">
                    {activeTrace.node_ids.length} 步
                  </span>
                )}
                {!drawerResult && activeTrace?.hops[0] && (
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-5 px-1.5 text-2xs text-foreground"
                    onClick={() => openDrawerFor(activeTrace.hops[0]!.result_id, activeTrace.hops[0]!.port_id ?? undefined)}
                  >
                    查看依据
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-5 px-1.5 text-2xs"
                  onClick={() => {
                    setTracedSubject(undefined);
                    setTraceExpanded(false);
                  }}
                >
                  <X className="size-3" />
                  清除
                </Button>
              </div>
            ) : undefined
          }
        />
      </section>

      {drawerOpen && (
        <div
          ref={drawerPanelRef}
          role="dialog"
          aria-modal="false"
          aria-label={
            drawerState.mode === "overview"
              ? "本轮节点总览"
              : `${kindOf(drawerResult?.node_id ?? "")} · 成员明细`
          }
          tabIndex={-1}
          onKeyDown={(e) => {
            if (e.key === "Escape" && !e.defaultPrevented) {
              e.stopPropagation();
              setDrawerState({ mode: "closed" });
            }
          }}
          className={cn(
            "flex h-full flex-none flex-col overflow-hidden bg-card text-card-foreground transition-[width] duration-200 focus:outline-none motion-reduce:transition-none",
            drawerWide
              ? "absolute inset-y-0 right-0 z-30 w-[min(1040px,calc(100%-12px))] border-l border-border shadow-popover 2xl:w-[min(1160px,calc(100%-16px))]"
              : "absolute inset-y-0 right-0 z-30 w-[min(580px,calc(100%-12px))] border-l border-border shadow-popover xl:static xl:inset-auto xl:z-auto xl:w-[480px] xl:border-border-soft xl:shadow-none 2xl:w-[620px]",
          )}
        >
          {drawerState.mode === "overview" ? (
            <>
              <div className="flex flex-none items-start gap-3 border-b border-border-soft bg-card px-5 py-3">
                <div className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-[15px] leading-snug font-semibold text-foreground">本轮节点总览</h3>
                      <Badge tone={tone}>
                        {runStatusLabel}
                      </Badge>
                    </div>
                    <p className="mt-0.5 font-mono text-2xs text-muted-foreground tabular-nums">
                      入口 {entryDisplayName} · 轮次 {shortId(run.run_id, "#")} · 截止 {beijingTime(run.deadline)} · {ok}/{list.length}
                    </p>
                  </div>
                  <div className="flex flex-none items-center gap-1.5">
                    {attentionResults.length > 0 && (
                      <Tabs
                        value={overviewFilter}
                        onValueChange={(next) =>
                          setDrawerState({ mode: "overview", filter: next as "all" | "attention" })
                        }
                      >
                        <TabsList aria-label="总览筛选" className="h-7 p-0.5">
                          <TabsTrigger value="all" className="h-6 px-2.5 py-0 text-2xs">
                            全部 {list.length}
                          </TabsTrigger>
                          <TabsTrigger value="attention" className="h-6 px-2.5 py-0 text-2xs">
                            需关注 {attentionResults.length}
                          </TabsTrigger>
                        </TabsList>
                      </Tabs>
                    )}
                    {drawerWidthToggle}
                    <button
                      type="button"
                      aria-label="关闭抽屉"
                      onClick={() => setDrawerState({ mode: "closed" })}
                      className="grid size-7 flex-none place-items-center rounded-md text-faint transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    >
                      <X className="size-4" />
                    </button>
                  </div>
                </div>
              </div>
              <div className="flex min-h-0 flex-1 flex-col overflow-auto bg-background">
                {results.isPending && !results.data ? (
                  <div className="flex flex-col gap-2.5 p-5">
                    <Skeleton className="h-14 w-full rounded-lg" />
                    <Skeleton className="h-14 w-full rounded-lg" />
                    <Skeleton className="h-14 w-full rounded-lg" />
                  </div>
                ) : overviewList.length > 0 ? (
                  <ul aria-label="本轮节点总览" className="divide-y divide-border-soft bg-card">
                    {overviewList.map((r) => {
                      const meta = describeResult(r);
                      const customDeadline = r.deadline !== run.deadline;
                      return (
                        <li
                          key={r.result_id}
                          data-overview-result={r.result_id}
                          className={cn(
                            "group flex flex-col gap-2 px-5 py-3 transition-colors hover:bg-inset/45",
                            meta.attention && "bg-inset",
                          )}
                        >
                          <button
                            type="button"
                            aria-label={`查看${kindOf(r.node_id)}成员`}
                            onClick={() => openDrawerFor(r.result_id)}
                            className="flex w-full flex-wrap items-center gap-x-2.5 gap-y-1.5 rounded-md text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                          >
                            {meta.kind && <KindIcon kind={meta.kind} action={meta.tradeAction} className="size-6 flex-none" />}
                            <span className="flex-none text-xs font-semibold text-foreground">
                              {kindOf(r.node_id)}
                            </span>
                            {meta.summary && (
                              <span className="min-w-0 flex-1 truncate text-2xs text-muted-foreground">
                                {meta.summary}
                              </span>
                            )}
                            <div className="ml-auto flex flex-none items-center gap-2 font-mono tabular-nums">
                              <Badge tone={meta.badgeTone}>
                                {meta.badgeLabel}
                              </Badge>
                              {(customDeadline || r.deadline_reason) && (
                                <span className="text-2xs whitespace-nowrap text-faint">
                                  截止 {beijingTime(r.deadline)}
                                  {r.deadline_reason ? `（${r.deadline_reason}）` : ""}
                                </span>
                              )}
                              {meta.known ? (
                                <>
                                  <span className="text-2xs font-semibold text-foreground">
                                    {meta.kind
                                      ? resultCountText(
                                          meta.kind,
                                          {
                                            total: r.total,
                                            skipped_total: 0,
                                          },
                                          undefined,
                                          meta.tradeAction,
                                        )
                                      : r.total}
                                  </span>
                                  {!!r.skipped_total && (
                                    <span className="rounded-md bg-muted px-1.5 py-0.5 text-2xs text-body">
                                      {meta.independent ? "不可计算" : "跳过"} {r.skipped_total}
                                    </span>
                                  )}
                                </>
                              ) : (
                                <>
                                  <span className="text-2xs text-faint">—</span>
                                  {!!r.skipped_total && (
                                    <span className="rounded-md bg-muted px-1.5 py-0.5 text-2xs text-body">
                                      跳过 {r.skipped_total}
                                    </span>
                                  )}
                                </>
                              )}
                              <ChevronRight aria-hidden className="size-3.5 text-faint transition-transform group-hover:translate-x-0.5 group-hover:text-foreground" />
                            </div>
                          </button>

                          {r.ports.length > 1 && (
                            <div className="flex flex-wrap items-center gap-1.5 pl-8.5">
                              {r.ports.map((p) => {
                                const connected = graph.edges.some(
                                  (e) => e.kind === "data" && e.source_node_id === r.node_id && e.source_port_id === p.port_id,
                                );
                                const portKnown = p.status === "succeeded" || p.status === "partial";
                                const ratio = formatPortRatio(
                                  calcPortRatioPercent(p.total, r.input_total, portKnown),
                                );
                                const isIncompWarn =
                                  p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && p.total > 0;
                                return (
                                  <button
                                    key={p.port_id}
                                    type="button"
                                    onClick={() => openDrawerFor(r.result_id, p.port_id)}
                                    className={cn(
                                      "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 text-2xs transition-colors hover:border-border hover:bg-accent/55 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                                      isIncompWarn
                                        ? "border-warn-border bg-warn-surface text-warn-fg hover:bg-warn-surface/80"
                                        : portKnown && p.total === 0
                                          ? "border-border-soft bg-inset/50 text-faint opacity-75"
                                          : "border-border-soft bg-inset/70 text-body",
                                    )}
                                  >
                                    <span>
                                      {outputPortLabel(meta.node, p.port_id)}
                                      {!connected ? "（未连接）" : ""}
                                    </span>
                                    <span className="font-mono font-semibold tabular-nums">
                                      {portKnown ? p.total : "—"}
                                    </span>
                                    {portKnown && r.input_total > 0 && ratio !== "—" && (
                                      <span className="font-mono text-[10px] text-faint tabular-nums">{ratio}</span>
                                    )}
                                  </button>
                                );
                              })}
                            </div>
                          )}

                          {(meta.outcome || meta.skips.length > 0) && (
                            <div className="flex flex-col gap-1.5 pl-8.5 text-2xs">
                              {meta.outcome && (
                                <span
                                  className={cn(
                                    "inline-flex items-center gap-1.5 leading-relaxed",
                                    meta.outcomeTone === "fail" && "font-medium text-fail-fg",
                                    meta.outcomeTone === "warn" && "font-medium text-warn-fg",
                                    meta.outcomeTone === "ok" && "font-medium text-body",
                                    meta.outcomeTone === "info" && "font-medium text-foreground",
                                    meta.outcomeTone === "mute" && "text-muted-foreground",
                                  )}
                                >
                                  {meta.outcomeTone === "ok" && <StatusDot tone="ok" className="flex-none" />}
                                  <span>{meta.outcome}</span>
                                </span>
                              )}
                              {meta.skips.length > 0 && (
                                <div className="flex flex-wrap gap-1.5">
                                  {meta.skips.map((skip) => {
                                    const id = skip.blocking_plan_id ?? skip.blocking_order_id;
                                    const label = skipLabel(skip, catalog);
                                    return id ? (
                                      <Tip key={skip.intent_id} content={`跳转到阻挡项 ${id}`}>
                                        <Link
                                          {...blockingTarget(id, !!skip.blocking_plan_id)}
                                          className="inline-flex items-center gap-1 rounded-md border border-border-soft bg-inset px-2 py-0.5 text-2xs font-medium text-foreground transition-colors hover:bg-accent"
                                        >
                                          <span>{label} {shortId(id, skip.blocking_plan_id ? "P-" : "O-")}</span>
                                          <ArrowUpRight aria-hidden className="size-3 shrink-0" />
                                        </Link>
                                      </Tip>
                                    ) : (
                                      <span
                                        key={skip.intent_id}
                                        className="inline-flex items-center rounded-md border border-border-soft bg-inset px-2 py-0.5 text-2xs text-body"
                                      >
                                        {label}
                                      </span>
                                    );
                                  })}
                                </div>
                              )}
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <div className="p-6">
                    <PollStatus poll={{ error: results.error, loading: results.isPending }} compact empty="该轮次尚无节点结果" count={overviewList.length} />
                  </div>
                )}
              </div>
            </>
          ) : drawerResult && drawerMeta ? (
            <>
              <div className="flex h-10 flex-none items-center gap-1.5 border-b border-border-soft bg-inset/50 px-3 sm:gap-2 sm:px-4">
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="返回节点总览"
                  className="-ml-1.5 h-7 flex-none px-1.5 text-2xs text-muted-foreground hover:text-foreground sm:px-2"
                  onClick={() => {
                    setTraceExpanded(false);
                    setDrawerState({ mode: "overview", filter: "all" });
                  }}
                >
                  <ArrowLeft className="size-3.5" />
                  <span className="hidden sm:inline">总览</span>
                </Button>
                {(branchList.length > 1 || branches.length > 1) ? (
                  <>
                    <span className="h-3.5 w-px flex-none bg-border-soft" aria-hidden />
                    {branches.length > 1 && activeBranch && (
                      <div className="flex flex-none items-center">
                        <BranchSelect
                          ariaLabel="切换抽屉分支"
                          value={activeBranch.id}
                          branches={branches}
                          labelOf={branchLabel}
                          onValueChange={selectBranch}
                        />
                      </div>
                    )}
                    <nav
                      aria-label="抽屉步骤切换"
                      onWheel={(e) => {
                        if (e.deltaY !== 0 && !e.ctrlKey && !e.metaKey) {
                          e.currentTarget.scrollLeft += e.deltaY;
                        }
                      }}
                      className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
                    >
                      {branchList.map((r, idx) => {
                        const active = r.result_id === drawerResultId;
                        const itemMeta = describeResult(r);
                        const step = describeSwimlaneStep(r, itemMeta);
                        return (
                          <div key={r.result_id} className="flex flex-none items-center gap-0.5">
                            {idx > 0 && <ChevronRight aria-hidden className="size-3 text-faint/60" />}
                            <Tip
                              content={
                                <div className="flex flex-col gap-0.5">
                                  <div className="font-semibold">
                                    {kindOf(r.node_id)}
                                    {step.portLabel ? ` · ${step.portLabel}` : itemMeta.summary ? ` · ${itemMeta.summary}` : ""}
                                  </div>
                                  <div className="text-muted-foreground">
                                    {itemMeta.badgeLabel}
                                    {step.portResult && step.portKnown
                                      ? ` · 本出口 ${step.portResult.total}${step.ratio && step.ratio !== "—" ? `（${step.ratio}）` : ""}`
                                      : itemMeta.known && itemMeta.kind
                                        ? ` · ${resultCountText(itemMeta.kind, r, itemMeta.independent ? "不可计算" : undefined)}`
                                        : ""}
                                  </div>
                                  {itemMeta.outcome && <div className="text-body">{itemMeta.outcome}</div>}
                                </div>
                              }
                            >
                              <button
                                type="button"
                                aria-current={active ? "step" : undefined}
                                onClick={() => openDrawerFor(r.result_id, step.branchPortId)}
                                className={cn(
                                  "inline-flex h-6.5 items-center gap-1.5 rounded-md px-2 text-2xs whitespace-nowrap transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                                  active
                                    ? "bg-card font-medium text-foreground shadow-control ring-1 ring-border"
                                    : "text-muted-foreground hover:bg-card/70 hover:text-foreground",
                                )}
                              >
                                <StatusDot tone={step.dotTone} />
                                {step.isRouteOutlet ? (
                                  <>
                                    <GitFork aria-hidden className="size-3 shrink-0 text-faint" />
                                    <span className="max-w-[136px] truncate">{step.portLabel}</span>
                                  </>
                                ) : (
                                  <span>{pipelineStepLabel(itemMeta.kind, itemMeta.known, kindOf(r.node_id), itemMeta.tradeAction)}</span>
                                )}
                                <span className="font-mono text-2xs font-semibold tabular-nums">
                                  {step.countText}
                                </span>
                              </button>
                            </Tip>
                          </div>
                        );
                      })}
                    </nav>
                    <div className="flex flex-none items-center gap-0.5">
                      <Tip content="上一节点">
                        <Button
                          size="sm"
                          variant="ghost"
                          className="size-6.5 p-0"
                          aria-label="上一节点"
                          disabled={drawerIndex <= 0}
                          onClick={() => {
                            if (drawerIndex <= 0) return;
                            const prev = branchList[drawerIndex - 1]!;
                            openDrawerFor(prev.result_id, activeBranch?.routePorts?.[prev.node_id]);
                          }}
                        >
                          <ArrowLeft />
                        </Button>
                      </Tip>
                      <Tip content="下一节点">
                        <Button
                          size="sm"
                          variant="ghost"
                          className="size-6.5 p-0"
                          aria-label="下一节点"
                          disabled={drawerIndex < 0 || drawerIndex >= branchList.length - 1}
                          onClick={() => {
                            if (drawerIndex < 0 || drawerIndex >= branchList.length - 1) return;
                            const next = branchList[drawerIndex + 1]!;
                            openDrawerFor(next.result_id, activeBranch?.routePorts?.[next.node_id]);
                          }}
                        >
                          <ArrowRight />
                        </Button>
                      </Tip>
                    </div>
                  </>
                ) : (
                  <div className="flex-1" />
                )}

                <span className="h-3.5 w-px flex-none bg-border-soft" aria-hidden />
                {drawerWidthToggle}
                <button
                  type="button"
                  aria-label="关闭抽屉"
                  onClick={() => setDrawerState({ mode: "closed" })}
                  className="grid size-7 flex-none place-items-center rounded-md text-faint transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <X className="size-4" />
                </button>
              </div>

              <div className="flex-none border-b border-border-soft bg-card px-3 py-2 sm:px-5 sm:py-2.5">
                <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 sm:gap-x-5 sm:gap-y-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      {drawerMeta.kind && (
                        <KindIcon kind={drawerMeta.kind} action={drawerMeta.tradeAction} className="size-6 flex-none" />
                      )}
                      <h3 className="text-[15px] leading-snug font-semibold text-foreground">
                        {kindOf(drawerResult.node_id)} · 成员明细
                      </h3>
                      <Badge tone={drawerMeta.badgeTone}>
                        {drawerMeta.badgeLabel}
                      </Badge>
                    </div>
                    <p className="mt-0.5 truncate text-2xs text-muted-foreground">
                      {branches.length > 1 && activeBranchName ? `${activeBranchName} · ` : ""}
                      步骤 {String(Math.max(drawerIndex, 0) + 1).padStart(2, "0")}/{String(branchList.length).padStart(2, "0")} · 轮次 {shortId(run.run_id, "#")} · 截止 {beijingTime(drawerResult.deadline)}
                      {drawerResult.deadline_reason ? `（${drawerResult.deadline_reason}）` : ""}
                      {drawerMeta.summary ? ` · ${drawerMeta.summary}` : ""}
                    </p>
                  </div>

                  <div className="flex flex-none flex-wrap items-center divide-x divide-border-soft text-right">
                    {drawerMeta.known && (
                      <div className="pr-3">
                        <span className="block text-[10.5px] text-faint">输入成员</span>
                        <b className="font-mono text-xs font-semibold text-foreground tabular-nums">
                          {drawerResult.input_total}
                        </b>
                      </div>
                    )}
                    {(() => {
                      const scopedPortId =
                        branches.length > 1 ? activeBranch?.routePorts?.[drawerResult.node_id] : undefined;
                      const scopedActive = Boolean(scopedPortId && (!drawerPortId || drawerPortId === scopedPortId));
                      const scopedPort = scopedActive
                        ? drawerResult.ports.find((p) => p.port_id === scopedPortId)
                        : undefined;
                      const scopedKnown = scopedPort
                        ? scopedPort.status === "succeeded" || scopedPort.status === "partial"
                        : false;
                      const scopedRatio =
                        scopedPort && scopedKnown
                          ? formatPortRatio(calcPortRatioPercent(scopedPort.total, drawerResult.input_total, scopedKnown))
                          : undefined;
                      return (
                        <div className={cn(drawerMeta.known && "pl-3", (drawerMeta.kind === "route" || drawerMeta.kind === "sort" || (drawerResult.skipped_total ?? 0) > 0 || drawerMeta.trade) && "pr-3")}>
                          <span className="block text-[10.5px] text-faint">
                            {scopedPort ? "本出口输出" : "输出成员"}
                          </span>
                          <b className="font-mono text-xs font-semibold text-foreground tabular-nums">
                            {scopedPort
                              ? scopedKnown
                                ? `${scopedPort.total}${scopedRatio && scopedRatio !== "—" ? `（${scopedRatio}）` : ""}`
                                : "—"
                              : drawerMeta.known
                                ? drawerMeta.kind
                                  ? resultCountText(drawerMeta.kind, {
                                      total: drawerResult.total,
                                      skipped_total: 0,
                                    })
                                  : drawerResult.total
                                : "—"}
                          </b>
                        </div>
                      );
                    })()}
                    {(drawerMeta.kind === "route" || drawerMeta.kind === "sort" || (drawerResult.skipped_total ?? 0) > 0) && (
                      <div className={cn("pl-3", drawerMeta.trade && "pr-3")}>
                        <span className="block text-[10.5px] text-faint">不可计算</span>
                        <b className={cn("font-mono text-xs font-semibold tabular-nums", (drawerResult.skipped_total ?? 0) > 0 ? "text-body" : "text-muted-foreground")}>
                          {drawerResult.skipped_total ?? 0}
                        </b>
                      </div>
                    )}
                    {drawerMeta.trade && (
                      <div className="pl-3">
                        <span className="block text-[10.5px] text-faint">执行跳过</span>
                        <b className={cn("font-mono text-xs font-semibold tabular-nums", drawerMeta.skips.length > 0 ? "text-body" : "text-muted-foreground")}>
                          {drawerMeta.skips.length}
                        </b>
                      </div>
                    )}
                  </div>
                </div>

                {(drawerResult.set_stats?.length ?? 0) > 0 && (
                  <div className="mt-2.5 flex flex-wrap gap-1.5" aria-label="集合统计汇总">
                    {drawerResult.set_stats.map((st, idx) => (
                      <div
                        key={`${st.label || st.stat}-${idx}`}
                        className="inline-flex items-center gap-1.5 rounded border border-border bg-muted/30 px-2 py-1 text-2xs"
                      >
                        <span className="font-medium text-foreground">
                          {st.label || SET_STAT_LABELS[st.stat] || st.stat}
                        </span>
                        <span className="font-mono tabular-nums text-body">
                          {st.value != null
                            ? st.stat === "match_ratio"
                              ? `${(st.value * 100).toFixed(1)}%`
                              : st.value.toFixed(4).replace(/\.?0+$/, "")
                            : st.stat === "share_of_sum" && !st.problem
                              ? "按股占比"
                              : "不可计算"}
                        </span>
                        <span className="text-faint tabular-nums">
                          有效 {st.valid_count} / 缺失 {st.missing_count}
                          {st.denominator != null ? ` · 分母 ${st.denominator}` : ""}
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {(drawerMeta.outcome || drawerMeta.skips.length > 0) && (
                  <div className="mt-2.5 flex flex-col gap-1.5">
                    {drawerMeta.outcome && (
                      drawerMeta.outcomeTone === "ok" ? (
                        <Banner tone="mute" variant="inline" icon={false}>
                          <span className="inline-flex items-center gap-1.5 font-medium text-body">
                            <StatusDot tone="ok" />
                            {drawerMeta.outcome}
                          </span>
                        </Banner>
                      ) : (
                        <Banner
                          tone={
                            drawerMeta.outcomeTone === "fail"
                              ? "fail"
                              : drawerMeta.outcomeTone === "warn"
                                ? "warn"
                                : drawerMeta.outcomeTone === "info"
                                  ? "info"
                                  : "mute"
                          }
                          variant="inline"
                        >
                          {drawerMeta.outcome}
                        </Banner>
                      )
                    )}
                    {drawerMeta.plans.length > 0 && (
                      <div className="divide-y divide-border-soft overflow-hidden rounded-lg border border-border-soft bg-inset/55">
                        {drawerMeta.plans.map((plan) => (
                          <div
                            key={plan.plan_id}
                            className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2.5 py-1.5 text-2xs"
                          >
                            <EnvironmentPill environment={plan.environment} />
                            <PeekLink
                              target={{ kind: "unit", id: plan.position.unit_id }}
                              className="font-medium text-foreground transition-colors hover:text-primary hover:underline"
                            >
                              {unitLabel(plan.position.unit_id, catalog)}
                            </PeekLink>
                            <span className="text-body">
                              {TRADE_ACTION_LABEL[plan.action ?? plan.side]}→
                              <span className={plan.side === "buy" ? "font-semibold text-buy-fg" : "font-semibold text-sell-fg"}>
                                {SIDE[plan.side]}
                              </span>{" "}
                              <SecurityLabel security={plan.position.security} />
                            </span>
                            <span className="font-mono text-muted-foreground tabular-nums">
                              {shares(plan.current_shares ?? 0)}→{shares(plan.target_shares ?? plan.shares)} 股（差额{" "}
                              {(plan.delta_shares ?? 0) >= 0 ? "+" : ""}
                              {shares(plan.delta_shares ?? plan.shares)}） · {formatPrice(plan.limit_price, plan.position.security)} 元 ×{" "}
                              {shares(plan.shares)} 股 · 费 {yuan(plan.estimated_fee)} 元
                            </span>
                            {(plan.source_node_ids?.length ?? 0) > 1 && (
                              <span className="text-2xs text-muted-foreground">
                                合并来源：{plan.source_node_ids.join("、")}
                              </span>
                            )}
                            <div className="ml-auto flex items-center gap-1.5">
                              <Badge
                                tone={
                                  plan.status === "submitted"
                                    ? "ok"
                                    : plan.status === "pending"
                                      ? "warn"
                                      : plan.status === "authorized"
                                        ? "live"
                                        : "mute"
                                }
                              >
                                {PLAN_OUTCOME[plan.status]}
                              </Badge>
                              <PeekLink
                                target={{ kind: "plan", id: plan.plan_id }}
                                className="inline-flex items-center gap-0.5 font-mono text-2xs text-info-fg hover:underline"
                              >
                                {shortId(plan.plan_id, "P-")}
                                <ArrowUpRight aria-hidden className="size-3" />
                              </PeekLink>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                    {drawerMeta.skips.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {drawerMeta.skips.map((skip) => {
                          const id = skip.blocking_plan_id ?? skip.blocking_order_id;
                          const label = skipLabel(skip, catalog);
                          return id ? (
                            <Link
                              key={skip.intent_id}
                              {...blockingTarget(id, !!skip.blocking_plan_id)}
                              className="inline-flex items-center gap-1 rounded-md border border-border-soft bg-inset px-2 py-1 text-2xs font-medium text-foreground transition-colors hover:bg-accent"
                            >
                              <span>{label} {shortId(id, skip.blocking_plan_id ? "P-" : "O-")}</span>
                              <ArrowUpRight aria-hidden className="size-3 shrink-0" />
                            </Link>
                          ) : (
                            <span
                              key={skip.intent_id}
                              className="inline-flex items-center rounded-md border border-border-soft bg-inset px-2 py-1 text-2xs text-body"
                            >
                              {label}
                            </span>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}
              </div>
              <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
                <Members
                  key={drawerResult.result_id}
                  result={drawerResult}
                  node={drawerMeta.node}
                  nodes={nodes}
                  edges={graph.edges}
                  kindName={kindName}
                  catalog={catalog}
                  initialPortId={drawerPortId}
                  swimlanePortId={branches.length > 1 ? activeBranch?.routePorts?.[drawerResult.node_id] : undefined}
                  onActivePortChange={handleDrawerPortChange}
                  runSnapshots={runSnapshots}
                  selectedSubjectKey={tracedKey || undefined}
                  onSelectSubject={setTracedSubject}
                  traceExpanded={Boolean(tracedSubject && traceExpanded)}
                  tracePanel={
                    tracedSubject ? (
                      <MemberTracePanel
                        trace={activeTrace}
                        loading={memberTraceQuery.isLoading}
                        error={memberTraceQuery.error}
                        nodes={nodes}
                        currentNodeId={drawerResult.node_id}
                        kindName={kindName}
                        catalog={catalog}
                        snaps={runSnapshots}
                        expanded={traceExpanded}
                        onExpandedChange={setTraceExpanded}
                        onClear={() => {
                          setTracedSubject(undefined);
                          setTraceExpanded(false);
                        }}
                        onJumpNode={(rid, pid) => openDrawerFor(rid, pid)}
                      />
                    ) : undefined
                  }
                />
              </div>
            </>
          ) : null}
        </div>
      )}
      </div>

      <div className="flex h-11 min-w-0 flex-none items-center gap-1.5 overflow-hidden border-t border-border-soft bg-card/95 px-3 sm:gap-2.5 sm:px-4">
        <Tip content="在右侧抽屉查看本轮全部节点状态、执行进度与阻挡项">
          <button
            type="button"
            aria-label="节点总览"
            aria-haspopup="dialog"
            onClick={() => setDrawerState({ mode: "overview", filter: "all" })}
            className={cn(
              "inline-flex h-7 flex-none items-center gap-1.5 rounded-md border px-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:gap-2 sm:px-2.5",
              drawerState.mode === "overview"
                ? "border-foreground/45 bg-inset text-foreground shadow-control"
                : "border-border-soft bg-inset/65 text-body hover:border-border hover:bg-accent/70 hover:text-foreground",
            )}
          >
            <Layers aria-hidden className="size-3.5 text-muted-foreground" />
            <span>节点总览</span>
            {list.length > 0 && (
              <span className="flex items-center gap-1.5">
                <Progress
                  value={pct}
                  aria-label="管线节点完成进度"
                  className="hidden h-1 w-8 bg-slot sm:block"
                  indicatorClassName="bg-foreground/75"
                />
                <span className="font-mono text-2xs text-faint tabular-nums">{ok}/{list.length}</span>
              </span>
            )}
          </button>
        </Tip>

        {(branches.length > 1 || branchList.length > 0) && (
          <span className="h-4 w-px flex-none bg-border-soft" aria-hidden />
        )}

        {branches.length > 1 && activeBranch && (
          <div className="flex min-w-0 flex-none items-center">
            <BranchSelect
              ariaLabel="切换管线分支"
              value={activeBranch.id}
              branches={branches}
              labelOf={branchLabel}
              onValueChange={selectBranch}
            />
          </div>
        )}

        {branchList.length > 0 ? (
          <nav
            aria-label="管线节点结果"
            onWheel={(e) => {
              if (e.deltaY !== 0 && !e.ctrlKey && !e.metaKey) {
                e.currentTarget.scrollLeft += e.deltaY;
              }
            }}
            className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
          >
            {branchList.map((r, idx) => {
              const meta = describeResult(r);
              const step = describeSwimlaneStep(r, meta);
              const active = r.result_id === drawerResultId;
              return (
                <div key={r.result_id} className="flex flex-none items-center gap-0.5">
                  {idx > 0 && <ChevronRight aria-hidden className="size-3 text-faint/55" />}
                  <Tip
                    content={
                      <div className="flex flex-col gap-0.5">
                        <div className="font-semibold">
                          {kindOf(r.node_id)}
                          {step.portLabel ? ` · ${step.portLabel}` : meta.summary ? ` · ${meta.summary}` : ""}
                        </div>
                        <div className="text-muted-foreground">
                          {meta.badgeLabel}
                          {step.portResult && step.portKnown
                            ? ` · 本出口 ${step.portResult.total}${step.ratio && step.ratio !== "—" ? `（${step.ratio}）` : ""}`
                            : meta.known && meta.kind
                              ? ` · ${resultCountText(meta.kind, r, meta.independent ? "不可计算" : undefined, meta.tradeAction)}`
                              : ""}
                          {" · "}截止 {beijingTime(r.deadline)}
                          {r.deadline_reason ? `（${r.deadline_reason}）` : ""}
                        </div>
                        {meta.outcome && <div className="text-body">{meta.outcome}</div>}
                        <div className="text-2xs text-faint">点击在右侧抽屉查看详情</div>
                      </div>
                    }
                  >
                    <button
                      type="button"
                      onClick={() => openDrawerFor(r.result_id, step.branchPortId)}
                      className={cn(
                        "inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-2xs whitespace-nowrap transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        active
                          ? "border-foreground/45 bg-inset font-medium text-foreground shadow-control"
                          : meta.attention
                            ? "border-border-soft bg-inset text-foreground hover:border-input"
                            : "border-border-soft bg-card text-muted-foreground hover:border-input hover:bg-inset/50 hover:text-foreground",
                      )}
                    >
                      <StatusDot tone={step.dotTone} />
                      {step.isRouteOutlet ? (
                        <>
                          <GitFork aria-hidden className="size-3 shrink-0 text-faint" />
                          <span className="max-w-[136px] truncate">{step.portLabel}</span>
                        </>
                      ) : (
                        <span>{pipelineStepLabel(meta.kind, meta.known, kindOf(r.node_id), meta.tradeAction)}</span>
                      )}
                      <span className="font-mono text-[11px] font-semibold text-foreground tabular-nums">
                        {step.countText}
                      </span>
                    </button>
                  </Tip>
                </div>
              );
            })}
          </nav>
        ) : results.isPending && !results.data ? (
          <div className="flex flex-1 items-center gap-2">
            <Skeleton className="h-6 w-20 rounded-md" />
            <Skeleton className="h-6 w-24 rounded-md" />
            <Skeleton className="h-6 w-20 rounded-md" />
          </div>
        ) : results.error ? (
          <div className="flex min-w-0 flex-1 items-center gap-2 text-2xs text-body">
            <AlertTriangle aria-hidden className="size-3.5 shrink-0" />
            <span className="truncate">{results.error.problem.message}</span>
            <Button size="sm" variant="ghost" className="h-6 shrink-0 px-2 text-2xs" onClick={() => void results.refetch()}>
              <RotateCcw className="size-3" />
              重试
            </Button>
          </div>
        ) : (
          <span className="flex-1 text-2xs text-faint">该轮次尚无节点结果</span>
        )}

        {attentionResults.length > 0 && (
          <div className="ml-auto flex flex-none items-center">
            <Tip
              content={
                attentionResults.length === 1
                  ? "直接定位到异常或未提交节点"
                  : `查看全部 ${attentionResults.length} 个需关注节点`
              }
            >
              <button
                type="button"
                aria-label="查看异常 / 未提交"
                onClick={() => {
                  if (attentionResults.length === 1) {
                    openDrawerFor(attentionResults[0]!.result_id);
                  } else {
                    setDrawerState({ mode: "overview", filter: "attention" });
                  }
                }}
                className="inline-flex h-7 items-center gap-1.5 rounded-md border border-warn-border bg-warn-surface px-2 text-2xs font-medium text-warn-fg transition-colors hover:bg-warn-surface/80 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:px-2.5"
              >
                <AlertTriangle aria-hidden className="size-3.5" />
                <span className="hidden sm:inline">需关注</span>
                <span className="font-mono font-semibold tabular-nums">{attentionResults.length}</span>
              </button>
            </Tip>
          </div>
        )}
      </div>
    </div>
  );
}

/** 按历史原修订节点的端口声明解析出口显示名称，找不到声明时回退为稳定 port_id。 */
function outputPortLabel(node: GraphNode | undefined, portId: string): string {
  if (node) {
    const found = nodePorts(node.config).find((p) => p.direction === "out" && p.port_id === portId);
    if (found) return found.label;
  }
  return portId;
}

/** 根据成员视图与节点类型，返回切页标签。 */
function memberTabLabel(
  nodeKind: GraphNode["config"]["kind"] | undefined,
  tab: "members" | "skipped-members",
  result: Pick<NodeResult, "total" | "skipped_total">,
): string {
  if (tab === "skipped-members") return `不可计算 ${result.skipped_total ?? 0}`;
  const noun: Record<GraphNode["config"]["kind"], string> = {
    trigger: "入口",
    source: "候选",
    watchlist: "入池成员",
    positions: "持仓",
    open_orders: "在途委托",
    securities: "指定股票",
    compute: "计算结果",
    route: "已分流",
    set: "结果",
    sort: "已排序",
    take: "保留",
    watchlist_write: "写入股票池",
    trade: "交易意图",
    cancel: "撤单",
  };
  return `${nodeKind ? noun[nodeKind] : "保留"} ${result.total}`;
}

function mergeSnapshotIds(
  nodeSnapshotIds: readonly string[] | undefined,
  memberSnapshotIds: readonly string[],
): string[] {
  return Array.from(new Set([...(nodeSnapshotIds ?? []), ...memberSnapshotIds]));
}

function orderSnapshotIdsNodeFirst(
  nodeSnapshotIds: readonly string[] | undefined,
  memberSnapshotIds: readonly string[],
): string[] {
  const nodeIds = nodeSnapshotIds ?? [];
  return [
    ...nodeIds.filter((id) => memberSnapshotIds.includes(id)),
    ...memberSnapshotIds.filter((id) => !nodeIds.includes(id)),
  ];
}

const MEMBER_TABLE_SCROLL_CLASS = "min-h-[180px] flex-1 overflow-auto";
const MEMBER_TABLE_HEAD_ROW_CLASS =
  "text-2xs text-faint [&>th]:sticky [&>th]:top-0 [&>th]:z-10 [&>th]:h-8 [&>th]:whitespace-nowrap [&>th]:border-b [&>th]:border-border-soft [&>th]:bg-inset [&>th]:px-3 [&>th]:text-right [&>th]:font-medium sm:[&>th]:px-4";

function Members({
  result,
  node,
  nodes,
  edges,
  kindName,
  catalog,
  initialPortId,
  swimlanePortId,
  onActivePortChange,
  runSnapshots,
  selectedSubjectKey,
  onSelectSubject,
  traceExpanded = false,
  tracePanel,
}: {
  result: NodeResult;
  node: GraphNode | undefined;
  nodes: GraphNode[];
  edges: readonly { source_node_id: string; source_port_id: string; target_node_id: string; target_port_id: string; kind: string }[];
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  initialPortId?: string;
  swimlanePortId?: string;
  onActivePortChange?: (portId: string) => void;
  runSnapshots?: FormulaSnapshot[];
  selectedSubjectKey?: string;
  onSelectSubject: (subject: Subject) => void;
  traceExpanded?: boolean;
  tracePanel?: ReactNode;
}) {
  const [kind, setKind] = useState<"members" | "skipped-members">("members");
  const [activePortId, setActivePortId] = useState<string>(
    () => initialPortId ?? result.ports[0]?.port_id ?? "",
  );
  useEffect(() => {
    if (initialPortId && result.ports.some((p) => p.port_id === initialPortId)) {
      setActivePortId(initialPortId);
      if (initialPortId === ROUTE_INCOMPUTABLE_PORT_ID) setKind("members");
      setOffset(0);
      setSearch("");
    }
  }, [initialPortId, result.result_id]);
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const limit = 100;
  const multiPort = result.ports.length > 1;
  const resolvedPortId =
    result.ports.find((p) => p.port_id === activePortId)?.port_id ?? result.ports[0]?.port_id ?? "";
  const activePort = result.ports.find((p) => p.port_id === resolvedPortId);
  const queryPortId = resolvedPortId || "out";
  const members = useQuery({
    ...workbenchQueryOptions({
      queryKey: [
        ...queryKeys.runs.members(
          result.run_id,
          result.node_id,
          result.result_id,
          queryPortId,
          kind,
          offset,
          limit,
        ),
        result.status,
        result.total,
        result.skipped_total,
        activePort?.status,
        activePort?.total,
        activePort?.skipped_total,
      ],
      queryFn: async (s) => {
        const page = await api.portMembers(
          result.run_id,
          result.node_id,
          queryPortId,
          kind,
          { offset, limit },
          s,
        );
        return { kind, portId: resolvedPortId, offset, page };
      },
      topics: ["runs"],
    }),
    placeholderData: keepPreviousData,
  });
  const page =
    members.data?.kind === kind && members.data.portId === resolvedPortId && members.data.offset === offset
      ? members.data.page
      : undefined;
  const rawList = page?.items ?? [];
  const needle = search.trim().toLowerCase();
  const list = needle
    ? rawList.filter((m) => securityText(m.subject).toLowerCase().includes(needle))
    : rawList;
  const nodeKind = node?.config.kind;
  const isRoute = nodeKind === "route";
  const isSort = nodeKind === "sort";
  const isTrade = nodeKind === "trade";
  const routeConfig = node?.config.kind === "route" ? node.config : undefined;
  const activeRouteRule =
    routeConfig?.rules.find((r) => r.port_id === resolvedPortId) ??
    (routeConfig?.rules.length === 1 ? routeConfig.rules[0] : undefined);
  const sortConfig = node?.config.kind === "sort" ? node.config : undefined;
  const memberSnapshotIds = Array.from(
    new Set(list.flatMap((m) => Object.keys(m.outputs ?? {}))),
  );
  const snapshotIds = mergeSnapshotIds(result.snapshot_ids, memberSnapshotIds);
  const snaps = useQuery(
    workbenchQueryOptions({
      queryKey: ["snapshots", "node", snapshotIds],
      queryFn: (s) => Promise.all(snapshotIds.map((id) => api.snapshot(id, s))),
      enabled: snapshotIds.length > 0,
      staleTime: Infinity,
    }),
  );
  const resolvedSnaps = useMemo(() => {
    const byId = new Map<string, FormulaSnapshot>();
    for (const sn of runSnapshots ?? []) byId.set(sn.snapshot_id, sn);
    for (const sn of snaps.data ?? []) byId.set(sn.snapshot_id, sn);
    return [...byId.values()];
  }, [runSnapshots, snaps.data]);
  const resolvedDefs = useMemo(() => snapshotDefinitions(resolvedSnaps), [resolvedSnaps]);
  const orderedSnapshotIds = orderSnapshotIdsNodeFirst(result.snapshot_ids, memberSnapshotIds);
  const outputs = orderedSnapshotIds.flatMap((id) => {
    const names = Array.from(new Set(list.flatMap((m) => Object.keys(m.outputs[id] ?? {}))));
    return names.map((name) => ({ id, name }));
  });
  const colName = (id: string, output: string) => {
    const sn = resolvedSnaps.find((x) => x?.snapshot_id === id);
    if (!sn) return shortId(id, "#");
    const d = sn.definition;
    const name = d.name.split(" · ").pop() || d.name;
    const args = d.parameters.map((p) => {
      const val = sn.use.parameters[p.name];
      return val != null ? operandText(val as NumericOperand, resolvedDefs) : String(p.default);
    });
    const out = d.outputs.length > 1 ? `.${output}` : "";
    return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}`;
  };
  const isSignalOutput = (id: string, output: string) => {
    const sn = resolvedSnaps.find((x) => x?.snapshot_id === id);
    return sn?.definition.outputs.find((o) => o.name === output)?.kind === "signal";
  };
  const activeLeafConditions = activeRouteRule ? collectLeafConditions(activeRouteRule.condition) : [];
  const outputComparison = (id: string, output: string) => {
    if (!activeRouteRule) return undefined;
    const sn = resolvedSnaps.find((x) => x?.snapshot_id === id);
    if (!sn) return undefined;
    for (const [index, cond] of activeLeafConditions.entries()) {
      if (cond.left.kind === "formula" && cond.left.output === output && sameUse(cond.left.use, sn.use)) {
        return { comparison: cond.comparison, index };
      }
    }
    return undefined;
  };
  const outputSortMeta = (id: string, output: string): string | undefined => {
    if (!sortConfig) return undefined;
    const sn = resolvedSnaps.find((x) => x?.snapshot_id === id);
    if (!sn) return undefined;
    const term = sortConfig.terms.find((t) => {
      const use = t.value.kind === "formula" ? t.value.use : null;
      return Boolean(use && use.outputs.includes(output) && sameUse(use, sn.use));
    });
    if (!term) return undefined;
    const dir = term.direction === "descending" ? "↓" : "↑";
    return sortConfig.method === "weighted" ? `${dir} 权${term.weight}` : dir;
  };
  const scalarHint = (field: "rank" | "score"): string | undefined => {
    if (!activeRouteRule) return undefined;
    const rules = activeLeafConditions
      .filter((c) => isScalarFieldRef(c.left as NumericOperand) === field)
      .map((c) => comparisonText(c.comparison as Comparison, resolvedDefs));
    return rules.length ? rules.join(" · ") : undefined;
  };
  const computedCols = useMemo(() => {
    const seen = new Map<string, { source_node_id: string; source_node_name: string; name: string }>();
    for (const m of list) {
      for (const cf of m.computed_fields ?? []) {
        const key = `${cf.source_node_id}\0${cf.name}`;
        if (!seen.has(key)) {
          seen.set(key, {
            source_node_id: cf.source_node_id,
            source_node_name: cf.source_node_name,
            name: cf.name,
          });
        }
      }
    }
    const items = [...seen.values()];
    const nameCounts = new Map<string, number>();
    for (const item of items) nameCounts.set(item.name, (nameCounts.get(item.name) ?? 0) + 1);
    return items.map((item) => ({
      ...item,
      key: `${item.source_node_id}\0${item.name}`,
      label: (nameCounts.get(item.name) ?? 0) > 1 ? `${item.name}（${item.source_node_name}）` : item.name,
    }));
  }, [list]);
  const rankHint = scalarHint("rank");
  const scoreHint = scalarHint("score");

  const memberColumns = {
    conditions: isRoute && list.some((m) => m.evaluations.length > 0),
    rank: list.some((m) => m.rank !== null),
    score: sortConfig?.method !== "lexicographic" && list.some((m) => m.score !== null),
    hitCount: list.some((m) => m.strategy_hit_count != null),
    holdings: list.some((m) => (m.holdings?.length ?? 0) > 0),
    openOrders: list.some((m) => (m.open_orders?.length ?? 0) > 0),
    cancelActions: list.some((m) => (m.cancel_actions?.length ?? 0) > 0),
    shares: list.some((m) => m.shares !== null && (m.holdings?.length ?? 0) === 0),
    sources: list.some((m) => (m.source_ids?.length ?? 0) > 0),
    sequence: isTrade || nodeKind === "take",
  };

  const conditionTitles = activeRouteRule
    ? activeRouteRule.condition.items.map((cond, idx) => `条件${idx + 1}：${conditionSummary(cond as ConditionNode, resolvedDefs)}`)
    : [];
  const isSwimlaneScoped = Boolean(multiPort && swimlanePortId && resolvedPortId === swimlanePortId);
  const activePortKnown = activePort
    ? activePort.status === "succeeded" || activePort.status === "partial"
    : false;
  const activePortRatio =
    activePort && activePortKnown
      ? formatPortRatio(calcPortRatioPercent(activePort.total, result.input_total, activePortKnown))
      : undefined;
  const configDetails = nodeConfigDetails(
    node,
    nodes,
    edges,
    kindName,
    catalog,
    snaps.data,
    multiPort ? resolvedPortId : undefined,
    isSwimlaneScoped,
  );

  const isIncomputablePort = resolvedPortId === ROUTE_INCOMPUTABLE_PORT_ID;
  const hasProblem =
    kind === "skipped-members" || isIncomputablePort || list.some((m) => m.problem != null);
  const tabs: ("members" | "skipped-members")[] = [
    "members",
    ...(!isIncomputablePort && (isRoute || isSort || (result.skipped_total ?? 0) > 0 || kind === "skipped-members")
      ? (["skipped-members"] as const)
      : []),
  ];

  const scoreHeading =
    sortConfig?.method === "weighted"
      ? "综合分"
      : sortConfig?.method === "single"
        ? "排序值"
        : "得分";

  const selectPort = (portId: string) => {
    setActivePortId(portId);
    onActivePortChange?.(portId);
    if (portId === ROUTE_INCOMPUTABLE_PORT_ID) setKind("members");
    setOffset(0);
    setSearch("");
  };
  const showTabs = tabs.length > 1;
  const showSearch = rawList.length > 5;
  const showToolbar = multiPort || showTabs || showSearch;

  return (
    <div className={cn("flex min-h-0 flex-1 flex-col bg-card", !traceExpanded && "overflow-y-auto")}>
      <ErrorBanner error={snaps.error} className="m-2.5" />
      {!traceExpanded && showToolbar && (
        <div className="flex flex-none flex-wrap items-center gap-1.5 border-b border-border-soft bg-card px-3 py-1.5 sm:gap-2 sm:px-5 sm:py-2">
          {multiPort &&
            (isSwimlaneScoped ? (
              <span className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-border-soft bg-inset/70 px-2.5 text-2xs font-medium text-foreground">
                <GitFork aria-hidden className="size-3 shrink-0 text-faint" />
                <span className="max-w-[140px] truncate sm:max-w-[200px]">{outputPortLabel(node, resolvedPortId)}</span>
                <span className="font-mono font-semibold tabular-nums">
                  {activePortKnown && activePort ? activePort.total : "—"}
                </span>
                {activePortKnown && result.input_total > 0 && activePortRatio && activePortRatio !== "—" && (
                  <span className="font-mono text-[10px] text-faint tabular-nums">{activePortRatio}</span>
                )}
              </span>
            ) : (
              <Tabs value={resolvedPortId} onValueChange={selectPort}>
                <TabsList aria-label="输出端口" className="h-7 p-0.5">
                  {result.ports.map((p) => {
                    const connected = edges.some(
                      (e) => e.kind === "data" && e.source_node_id === result.node_id && e.source_port_id === p.port_id,
                    );
                    const portKnown = p.status === "succeeded" || p.status === "partial";
                    const ratio = formatPortRatio(calcPortRatioPercent(p.total, result.input_total, portKnown));
                    return (
                      <TabsTrigger
                        key={p.port_id}
                        value={p.port_id}
                        className={cn(
                          "h-6 gap-1 px-2 py-0 text-2xs",
                          portKnown && p.total === 0 && "opacity-65",
                          p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && p.total > 0 && "text-warn-fg",
                        )}
                      >
                        <span>
                          {outputPortLabel(node, p.port_id)}
                          {!connected ? "（未连接）" : ""}
                        </span>{" "}
                        <span className="font-mono tabular-nums">
                          {portKnown ? p.total : "—"}
                        </span>
                        {portKnown && result.input_total > 0 && (
                          <>
                            {" "}
                            <span className="font-mono text-[10px] text-faint tabular-nums">{ratio}</span>
                          </>
                        )}
                      </TabsTrigger>
                    );
                  })}
                </TabsList>
              </Tabs>
            ))}
          {showTabs ? (
            <Tabs
              value={kind}
              onValueChange={(next) => {
                setKind(next as "members" | "skipped-members");
                setOffset(0);
                setSearch("");
              }}
            >
              <TabsList aria-label="成员分类" className="h-7 p-0.5">
                {tabs.map((r) => (
                  <TabsTrigger key={r} value={r} className="h-6 px-2.5 py-0 text-2xs">
                    {memberTabLabel(nodeKind, r, activePort ?? result)}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          ) : (
            <span className="inline-flex h-7 items-center text-2xs font-medium text-muted-foreground tabular-nums">
              {memberTabLabel(nodeKind, kind, activePort ?? result)}
            </span>
          )}
          <div className="ml-auto flex items-center gap-2">
            {isSwimlaneScoped && (
              <DropdownMenu>
                <DropdownMenuTrigger
                  aria-label="切换其他出口"
                  className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-md px-2 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                >
                  <span>其他出口</span>
                  <ChevronDown aria-hidden className="size-3 text-faint" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="min-w-[200px]">
                  <DropdownMenuRadioGroup aria-label="输出端口" value={resolvedPortId} onValueChange={selectPort}>
                    {result.ports.map((p) => {
                      const connected = edges.some(
                        (e) => e.kind === "data" && e.source_node_id === result.node_id && e.source_port_id === p.port_id,
                      );
                      const portKnown = p.status === "succeeded" || p.status === "partial";
                      const ratio = formatPortRatio(calcPortRatioPercent(p.total, result.input_total, portKnown));
                      return (
                        <DropdownMenuRadioItem
                          key={p.port_id}
                          value={p.port_id}
                          closeOnClick
                          className="flex cursor-pointer items-center justify-between gap-3 rounded-md px-2.5 py-1.5 text-xs text-body outline-none select-none transition-colors data-highlighted:bg-accent"
                        >
                          <span className="flex min-w-0 items-center gap-1.5">
                            <DropdownMenuRadioItemIndicator keepMounted className="shrink-0 text-foreground data-unchecked:invisible">
                              <Check aria-hidden className="size-3.5" />
                            </DropdownMenuRadioItemIndicator>
                            <span className="truncate">
                              {outputPortLabel(node, p.port_id)}
                              {!connected ? "（未连接）" : ""}
                            </span>
                          </span>
                          <span className="shrink-0 font-mono text-2xs text-muted-foreground tabular-nums">
                            {portKnown ? p.total : "—"}
                            {portKnown && result.input_total > 0 && ratio !== "—" ? ` · ${ratio}` : ""}
                          </span>
                        </DropdownMenuRadioItem>
                      );
                    })}
                  </DropdownMenuRadioGroup>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
            {showSearch && (
              <div className="relative w-36 sm:w-44">
                <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-3 -translate-y-1/2 text-faint" />
                <Input
                  aria-label="筛选证券名称或代码"
                  placeholder="搜名称或代码…"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  className="h-7 pr-6 pl-7 text-2xs"
                />
                {search && (
                  <button
                    type="button"
                    aria-label="清除搜索"
                    onClick={() => setSearch("")}
                    className="absolute top-1/2 right-1.5 grid size-4 -translate-y-1/2 place-items-center rounded text-faint hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      )}
      {!traceExpanded && configDetails && (
        <div className="flex max-h-16 flex-none flex-wrap items-center gap-x-2 gap-y-1 overflow-y-auto border-b border-border-soft bg-inset/30 px-3 py-1.5 text-2xs sm:max-h-24 sm:px-5">
          <span className="inline-flex shrink-0 items-center gap-1 font-medium text-muted-foreground">
            <SlidersHorizontal aria-hidden className="size-3 text-faint" />
            {configDetails.heading}
          </span>
          {configDetails.items.map((item, idx) => (
            <span key={idx} className="inline-flex items-center gap-2 font-sans text-body tabular-nums">
              {idx > 0 && <span aria-hidden className="text-faint">·</span>}
              <span>{item}</span>
            </span>
          ))}
          {!isSwimlaneScoped && routeConfig?.match_mode === "independent" && (
            <span className="text-2xs text-faint">· 独立匹配允许多路命中</span>
          )}
        </div>
      )}
      {!traceExpanded && result.watchlist_diff && (
        <div
          data-testid="watchlist-diff-summary"
          className="flex flex-none flex-wrap items-center gap-2 border-b border-border-soft bg-inset/40 px-3 py-1.5 text-2xs sm:px-5"
        >
          <span className="font-medium text-foreground">
            股票池变更（{result.watchlist_diff.watchlist_name}）
          </span>
          <Badge tone="ok">加入 {result.watchlist_diff.joined.length}</Badge>
          <Badge tone="mute">移出 {result.watchlist_diff.removed.length}</Badge>
          <Badge tone="mute">更新 {result.watchlist_diff.updated.length}</Badge>
          <Badge tone="mute">保留 {result.watchlist_diff.unchanged.length}</Badge>
          {result.watchlist_diff.skipped.length > 0 && (
            <Badge tone="warn">跳过未知 {result.watchlist_diff.skipped.length}</Badge>
          )}
        </div>
      )}
      {!traceExpanded && result.problem && node?.config.kind === "watchlist_write" && (
        <div data-testid="watchlist-write-failure" className="flex-none border-b border-border-soft px-3 py-2 sm:px-5">
          <Banner tone="warn" variant="inline">
            <span className="font-medium">股票池写入未生效：</span>
            {result.problem.message}
          </Banner>
        </div>
      )}
      {!traceExpanded && (
      <div className={MEMBER_TABLE_SCROLL_CLASS}>
        {!!list.length && (
          <table className="w-full border-separate border-spacing-0 text-xs">
            <thead>
              <tr className={MEMBER_TABLE_HEAD_ROW_CLASS}>
                {memberColumns.sequence && <th className="w-14 !text-left">顺位</th>}
                <th className="!text-left">证券</th>
                {memberColumns.sources && <th className="!text-left">来源策略</th>}
                {memberColumns.hitCount && <th>策略命中数</th>}
                {memberColumns.conditions && (
                  <th className="!text-center">
                    条件（{activeRouteRule?.condition.combine === "any" ? "任一" : "全部"}）
                  </th>
                )}
                {memberColumns.rank && (
                  <th>
                    <Tip content={rankHint ? `条件：${rankHint}` : undefined}>
                      <span>
                        {isSort ? "名次" : "原名次"}
                        {rankHint && (
                          <span className="ml-1 rounded border border-border-soft bg-card/80 px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                            {rankHint}
                          </span>
                        )}
                      </span>
                    </Tip>
                  </th>
                )}
                {memberColumns.score && (
                  <th>
                    <Tip content={scoreHint ? `条件：${scoreHint}` : undefined}>
                      <span>
                        {scoreHeading}
                        {scoreHint && (
                          <span className="ml-1 rounded border border-border-soft bg-card/80 px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                            {scoreHint}
                          </span>
                        )}
                      </span>
                    </Tip>
                  </th>
                )}
                {outputs.map((o) => {
                  const cmp = outputComparison(o.id, o.name)?.comparison;
                  const signal = isSignalOutput(o.id, o.name);
                  const sortMeta = outputSortMeta(o.id, o.name);
                  const hint = cmp ? comparisonText(cmp as Comparison, resolvedDefs, signal) : sortMeta;
                  const label = colName(o.id, o.name);
                  return (
                    <th key={`${o.id}:${o.name}`} className="max-w-56 truncate">
                      <Tip content={hint ? `${label} (${hint})` : label}>
                        <span>
                          {label}
                          {hint && (
                            <span className="ml-1 rounded border border-border-soft bg-card/80 px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                              {hint}
                            </span>
                          )}
                        </span>
                      </Tip>
                    </th>
                  );
                })}
                {computedCols.map((col) => (
                  <th key={col.key} className="max-w-44 truncate">
                    <Tip content={col.label}>
                      <span>{col.label}</span>
                    </Tip>
                  </th>
                ))}
                {memberColumns.holdings && <th className="!text-left">各单元持仓</th>}
                {memberColumns.openOrders && <th className="!text-left">在途委托明细</th>}
                {memberColumns.cancelActions && <th className="!text-left">撤单处理</th>}
                {memberColumns.shares && <th>股数</th>}
                {hasProblem && <th className="!text-left">原因</th>}
              </tr>
            </thead>
            <tbody>
              {list.map((m, i) => {
                const mKey = subjectKey(m.subject);
                const isTraced = selectedSubjectKey === mKey;
                const ruleEval = m.evaluations.find((evaluation) => evaluation.port_id === activeRouteRule?.port_id);
                const leaves = ruleEval ? evaluationLeaves(ruleEval.condition) : [];
                return (
                <tr
                  key={i}
                  data-member-row={mKey}
                  aria-selected={isTraced || undefined}
                  onClick={() => onSelectSubject(m.subject)}
                  className={cn(
                    "cursor-pointer tabular-nums transition-colors even:bg-inset/35 hover:bg-inset/70 [&>td]:h-9 [&>td]:whitespace-nowrap [&>td]:border-b [&>td]:border-border-soft [&>td]:px-3 [&>td]:text-right sm:[&>td]:px-4 [&:last-child>td]:border-b-0",
                    isTraced && "bg-inset hover:bg-accent",
                  )}
                >
                  {memberColumns.sequence && (
                    <td className="!text-left font-mono">
                      <RankNumber value={offset + i + 1} />
                    </td>
                  )}
                  <td className="!text-left text-body">
                    <button
                      type="button"
                      className="inline-flex cursor-pointer items-center gap-1.5 rounded-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    >
                      <span className="sr-only">追溯成员 </span>
                      {isTraced && <StatusDot tone="live" />}
                      <SecurityLabel security={m.subject} />
                      {"unit_id" in m.subject && (
                        <span className="text-2xs text-faint">· {unitLabelWithType(m.subject.unit_id, catalog)}</span>
                      )}
                    </button>
                  </td>
                  {memberColumns.sources && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {m.source_ids.length
                        ? m.source_ids.map((sid) => strategyLabel(sid, catalog)).join("、")
                        : "—"}
                    </td>
                  )}
                  {memberColumns.hitCount && (
                    <td className="font-mono font-medium text-foreground">
                      {m.strategy_hit_count == null ? "—" : m.strategy_hit_count}
                    </td>
                  )}
                  {memberColumns.conditions && (
                    <td className="!text-center">
                      {m.evaluations.length ? (() => {
                        const activeEval =
                          (activeRouteRule
                            ? m.evaluations.find((ev) => ev.port_id === activeRouteRule.port_id)
                            : undefined) ?? m.evaluations[0]!;
                        const items = activeEval.condition.items;
                        const condNodes = activeRouteRule?.condition.items ?? [];
                        const inlineMeasurements = items
                          .map((item, idx) => evaluationMeasurementText(item, condNodes[idx], resolvedDefs))
                          .filter((x): x is string => x !== null);
                        return (
                          <Tip
                            content={
                              <div className="space-y-0.5 whitespace-pre-line">
                                {items
                                  .map((item, idx) => {
                                    const meas = evaluationMeasurementText(item, condNodes[idx], resolvedDefs);
                                    return `${conditionTitles[idx] ?? `条件${idx + 1}`} → ${EVAL_STATUS_LABEL[item.status]}${meas ? `（实测 ${meas}）` : ""}`;
                                  })
                                  .join("\n")}
                              </div>
                            }
                          >
                            <span className="inline-flex flex-col items-center justify-center gap-0.5">
                              <span className="inline-flex items-center justify-center gap-1">
                                {items.map((item, idx) => (
                                  <span
                                    key={idx}
                                    aria-label={EVAL_STATUS_LABEL[item.status]}
                                    className={cn(
                                      "inline-grid size-5 place-items-center rounded-md border text-[10px] font-medium",
                                      item.status === "matched"
                                        ? "border-border-soft bg-inset text-body"
                                        : item.status === "not_matched"
                                          ? "border-destructive/25 bg-inset text-fail-fg"
                                          : item.status === "not_computable"
                                            ? "border-warn-border bg-warn-surface text-warn-fg"
                                            : "border-border-soft bg-inset/40 text-faint",
                                    )}
                                  >
                                    {item.status === "matched" ? (
                                      <Check aria-hidden className="size-3" strokeWidth={2.25} />
                                    ) : item.status === "not_matched" ? (
                                      <X aria-hidden className="size-3" strokeWidth={2.25} />
                                    ) : item.status === "not_computable" ? (
                                      <AlertTriangle aria-hidden className="size-3" strokeWidth={2.25} />
                                    ) : (
                                      <span aria-hidden>—</span>
                                    )}
                                  </span>
                                ))}
                              </span>
                              {inlineMeasurements.length > 0 && (
                                <span className="font-mono text-2xs text-muted-foreground">
                                  {inlineMeasurements.join(" · ")}
                                </span>
                              )}
                            </span>
                          </Tip>
                        );
                      })() : (
                        <span className="text-faint">—</span>
                      )}
                    </td>
                  )}
                  {memberColumns.rank && (
                    <td className="font-mono">
                      {m.rank === null ? "—" : <RankNumber value={m.rank} muted={!isSort} />}
                    </td>
                  )}
                  {memberColumns.score && (
                    <td className="font-mono font-medium text-foreground">
                      <Tip content={m.score == null ? undefined : String(m.score)}>
                        <span>{num(m.score)}</span>
                      </Tip>
                    </td>
                  )}
                  {outputs.map((o) => {
                    const v = m.outputs[o.id]?.[o.name];
                    const signal = isSignalOutput(o.id, o.name);
                    const reference = outputComparison(o.id, o.name);
                    const leaf = reference && leaves[reference.index];
                    const status = leaf?.status;
                    const matched = status === "matched" ? true : status === "not_matched" ? false : undefined;
                    const isBoolSignal = signal && typeof v === "number";
                    const text = isBoolSignal ? (v !== 0 ? "是" : "否") : num(v);
                    const tipValue = isBoolSignal ? text : String(v);
                    const tip =
                      v == null
                        ? undefined
                        : reference && status
                          ? `${tipValue}（${comparisonText(reference.comparison as Comparison, resolvedDefs, signal)}：${EVAL_STATUS_LABEL[status]}）`
                          : tipValue;
                    return (
                      <td
                        key={`${o.id}:${o.name}`}
                        className={cn(
                          "font-mono text-foreground",
                          matched === true && "font-medium",
                          matched === false && "font-medium text-fail-fg",
                        )}
                      >
                        <Tip content={tip}>
                          {isBoolSignal ? (
                            <Badge
                              tone={matched === false ? "fail" : reference && !matched ? "mute" : v !== 0 ? "ok" : "mute"}
                              className={cn(
                                "font-sans",
                                matched !== false && v === 0 && "border-border-soft/60 bg-transparent font-normal text-faint",
                              )}
                            >
                              {text}
                            </Badge>
                          ) : (
                            <span>{text}</span>
                          )}
                        </Tip>
                      </td>
                    );
                  })}
                  {computedCols.map((col) => {
                    const cf = (m.computed_fields ?? []).find(
                      (item) => item.source_node_id === col.source_node_id && item.name === col.name,
                    );
                    const formatted =
                      cf?.value == null ? "—" : formatValueWithUnit(cf.value, cf.unit);
                    return (
                      <td key={col.key} className="font-mono text-foreground">
                        <span>{formatted}</span>
                      </td>
                    );
                  })}
                  {memberColumns.holdings && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {(m.holdings?.length ?? 0) > 0 ? (
                        <div className="flex flex-wrap gap-1.5 font-mono tabular-nums">
                          {(m.holdings ?? []).map((h) => (
                            <span key={h.unit_id} className="rounded bg-inset px-1.5 py-0.5">
                              {unitLabelWithType(h.unit_id, catalog)} · {shares(h.shares)}股(可卖{shares(h.sellable_shares)}) · 成本{h.cost_price}
                            </span>
                          ))}
                        </div>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {memberColumns.openOrders && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {(m.open_orders?.length ?? 0) > 0 ? (
                        <div className="flex flex-wrap gap-1.5 font-mono tabular-nums">
                          {(m.open_orders ?? []).map((o) => (
                            <span key={o.order_id} className="rounded bg-inset px-1.5 py-0.5">
                              {unitLabelWithType(o.unit_id, catalog)} · {SIDE[o.side]} {formatPrice(o.order_price, "security" in m.subject ? m.subject.security : m.subject)}元 · 成{shares(o.filled_shares)}/报{shares(o.order_shares)}/余{shares(o.remaining_shares)} · 等待{Math.round(o.wait_seconds)}s · {shortId(o.order_id, "O-")}
                            </span>
                          ))}
                        </div>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {memberColumns.cancelActions && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {(m.cancel_actions?.length ?? 0) > 0 ? (
                        <div className="flex flex-wrap gap-1.5 font-mono tabular-nums">
                          {(m.cancel_actions ?? []).map((act) => {
                            const [label, tone] = CANCEL_OUTCOME_LABEL[act.outcome];
                            return (
                              <span key={act.order_id} className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5">
                                <Badge tone={tone}>{label}</Badge>
                                <span>
                                  {unitLabelWithType(act.unit_id, catalog)} · {SIDE[act.side]} 余{shares(act.remaining_shares)}股 · {shortId(act.order_id, "O-")}
                                </span>
                                {act.reason && <span className="text-faint">({act.reason})</span>}
                              </span>
                            );
                          })}
                        </div>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {memberColumns.shares && (
                    <td className="font-mono font-medium text-foreground">
                      {m.shares === null ? "—" : shares(m.shares)}
                    </td>
                  )}
                  {hasProblem && (
                    <td className="max-w-72 truncate !text-left text-2xs text-body">
                      <Tip content={m.problem?.message}>
                        <span>{m.problem?.message ?? "—"}</span>
                      </Tip>
                    </td>
                  )}
                </tr>
                );
              })}
            </tbody>
          </table>
        )}
        {!page && !members.error ? (
          <div className="space-y-1.5 px-4 py-3">
            <Skeleton className="h-7 w-full" />
            <Skeleton className="h-7 w-full" />
            <Skeleton className="h-7 w-2/3" />
          </div>
        ) : list.length === 0 && !members.error && !needle && isNodeFailureStatus(result.status) ? (
          <div data-state-kind="node_failed" className="p-4">
            <EmptyState
              tone="warn"
              title="节点失败"
              description={result.problem?.message ?? `节点执行未成功（${RESULT_STATUS[result.status][0]}），未产出可消费成员`}
            />
          </div>
        ) : list.length === 0 && !members.error && !needle && kind === "members" && (result.status === "succeeded" || result.status === "partial") ? (
          <div data-state-kind="empty_set" className="p-4">
            <EmptyState
              tone="mute"
              title="成功空集"
              description={
                result.input_total === 0
                  ? "本节点输入为空，已成功产出空集合（0 项）"
                  : `本出口已成功完成，零命中产出空集合（0 / ${result.input_total} · 0%）`
              }
            />
          </div>
        ) : (
          <PollStatus
            poll={{ loading: false, error: members.error }}
            compact
            empty={
              needle
                ? `本页没有匹配「${search.trim()}」的证券`
                : kind === "skipped-members"
                  ? "没有不可计算成员"
                  : "没有成员"
            }
            count={list.length}
          />
        )}
      </div>
      )}
      {tracePanel}
      {!traceExpanded && page && page.total > limit && (
        <div className="flex flex-none items-center justify-end gap-2 border-t border-border-soft bg-inset/30 px-3 py-2 text-xs sm:px-5">
          <span className="text-2xs text-muted-foreground tabular-nums">第 {offset + 1}–{offset + rawList.length} 项，共 {page.total} 项</span>
          <Button size="sm" disabled={!offset} onClick={() => setOffset(offset - limit)}>上一页</Button>
          <Button size="sm" disabled={offset + limit >= page.total} onClick={() => setOffset(offset + limit)}>下一页</Button>
        </div>
      )}
    </div>
  );
}

function RankNumber({ value, muted = false }: { value: number; muted?: boolean }) {
  if (muted) {
    return <span className="text-muted-foreground">{value}</span>;
  }
  if (value <= 3) {
    return (
      <span
        className={cn(
          "inline-grid h-5 min-w-5 place-items-center rounded-md px-1 font-mono text-2xs font-semibold",
          value === 1
            ? "bg-primary text-primary-foreground"
            : "border border-border-soft bg-inset text-foreground",
        )}
      >
        {value}
      </span>
    );
  }
  return <span className="text-muted-foreground">{value}</span>;
}

/** 公式值截短显示：≥100 保留 2 位，≥1 保留 3 位，其余 4 位；完整值放在悬停提示里。 */
function num(v: unknown): string {
  if (typeof v !== "number") return v == null ? "—" : String(v);
  const a = Math.abs(v);
  return v.toLocaleString("en-US", {
    maximumFractionDigits: a >= 100 ? 2 : a >= 1 ? 3 : 4,
    useGrouping: false,
  });
}

/** 统一异步列表状态：将加载、错误与空状态在视觉上彻底区分。 */
function PollStatus({
  poll,
  empty,
  emptyHint,
  emptyAction,
  count,
  compact = false,
}: {
  poll: { error: ApiError | null | undefined; loading: boolean };
  empty: string;
  emptyHint?: string;
  emptyAction?: ReactNode;
  count: number | undefined;
  compact?: boolean;
}) {
  if (count) return null;
  if (poll.loading) {
    return (
      <div className="space-y-1.5 px-4 py-3">
        <Skeleton className="h-6 w-full" />
        <Skeleton className="h-6 w-3/4" />
      </div>
    );
  }
  if (poll.error) {
    return (
      <div className="px-3 py-2">
        <Banner tone="warn" variant="inline">
          {poll.error.problem.message}
        </Banner>
      </div>
    );
  }
  return <EmptyState compact={compact} title={empty} description={emptyHint} action={emptyAction} />;
}
