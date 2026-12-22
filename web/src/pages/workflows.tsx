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
  formulasListQueryOptions,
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
import { SecurityLabel, securityText } from "@/components/security-label";
import { StatusDot } from "@/components/ui/status-dot";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { EnvironmentPill } from "@/components/environment-pill";
import { WorkflowDock } from "@/components/workflow-dock";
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
import { Progress } from "@/components/ui/progress";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetBody, SheetClose, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { Toggle } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { isUncertain, useAction, useCommand } from "@/hooks/use-command";
import { Link, linkOptions, useMatch, useNavigate, useSearch } from "@tanstack/react-router";
import { fieldLabel } from "@/lib/field-catalog";
import { beijingDateTime, beijingTime, decimal, shares, shortId, yuan } from "@/lib/format";
import { refetchAll, workbenchQueryOptions } from "@/lib/query";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  SET_STAT_LABELS,
  extractRunBranches,
  isScalarFieldRef,
  isSignalOutput as isSignalDefOutput,
  nodePorts,
  reachableNodes,
  signalComparisonValue,
  type Comparison,
  type ComparisonMeasurement,
  type ConditionEvaluation,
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
import { computeNodeLineage } from "@/lib/node-preview";
import { nodeSummary, SET_LABEL, SORT_LABEL, strategyLabel, unitLabel, unitLabelWithType, watchlistLabel, type SummaryCatalog } from "@/lib/node-summary";
import { routeSummary } from "@/lib/route-rules";
import {
  CANCEL_OUTCOME_LABEL,
  calcPortRatioPercent,
  ENVIRONMENT_LABEL,
  formatPortRatio,
  formatValueWithUnit,
  isNodeFailureStatus,
  ORDER_SCOPE_LABEL,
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

import { GraphEditor, type LeaveGuard } from "./graph-editor";
import {
  Canvas,
  KindIcon,
  type Overlay,
  type PathHighlight,
  type PortStatOverlay,
  type TriggerNodeOverlay,
} from "./graph-editor/canvas";
import { NodePreviewInspector } from "./workflows/node-preview-inspector";

const scheduleText = formatScheduleFull;
const skipReason = formatSkipReason;

function TriggerHoverPreview({ summary }: { summary: WorkflowTriggerSummary }) {
  const visibleItems = summary.items.slice(0, 6);
  const hiddenCount = Math.max(0, summary.items.length - visibleItems.length);
  return (
    <div className="w-[308px] overflow-hidden rounded-md text-left">
      <div className="flex items-start gap-2 border-b border-border-soft bg-inset/60 px-2.5 py-2">
        {summary.showPlayIcon ? (
          <Play aria-hidden className="mt-0.5 size-3 flex-none text-muted-foreground" />
        ) : (
          <StatusDot tone={summary.tone} pulse={summary.pulse} className={summary.tone === "ok" ? "mt-0.5" : "mt-1"} />
        )}
        <div className="min-w-0 flex-1">
          <div className="text-2xs leading-snug font-medium text-popover-foreground">
            {summary.headline}
          </div>
          {summary.cautionNote && (
            <div className="mt-0.5 text-[10.5px] leading-snug text-warn-fg">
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
                      entry.live_authorized ? "font-medium text-popover-foreground" : "text-faint",
                    )}
                  >
                    <StatusDot tone={entry.live_authorized ? "live" : "mute"} />
                    <span>{entry.live_authorized ? "实允" : "实禁"}</span>
                  </span>
                  <span
                    className={cn(
                      "inline-flex items-center gap-1",
                      entry.simulated_authorized ? "font-medium text-popover-foreground" : "text-faint",
                    )}
                  >
                    <StatusDot tone={entry.simulated_authorized ? "warn" : "mute"} />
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
  return (workflowId: string, runId?: string, edit = false, nodeId?: string) => {
    const search = (prev: Record<string, unknown>) => ({ ...prev, node: nodeId });
    if (edit) void navigate({ to: "/workflows/$workflowId/edit", params: { workflowId }, search });
    else if (runId) void navigate({ to: "/workflows/$workflowId/runs/$runId", params: { workflowId, runId }, search });
    else void navigate({ to: "/workflows/$workflowId", params: { workflowId }, search });
  };
}

function blockingTarget(id: string, plan: boolean) {
  return plan ? linkOptions({ to: "/pending/plans/$planId", params: { planId: id } })
    : linkOptions({ to: "/execution/orders/$orderId", params: { orderId: id } });
}

function submissionState(entries: EntryOverview[], environment: TradingEnvironment): [string, Tone] {
  const allowed = entries.filter((entry) =>
    environment === "live" ? entry.live_authorized : entry.simulated_authorized,
  ).length;
  if (!allowed) return ["全禁止", "mute"];
  return allowed === entries.length ? ["全允许", "ok"] : ["部分允许", "warn"];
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
  const { recentIds, recordVisit } = useWorkflowPrefs();
  const workflows = useQuery(allWorkflowsQueryOptions());
  const workflow = useMatch({ from: "/workflows/$workflowId", shouldThrow: false });
  const run = useMatch({ from: "/workflows/$workflowId/runs/$runId", shouldThrow: false });
  const editor = useMatch({ from: "/workflows/$workflowId/edit", shouldThrow: false });
  const link = { workflow: workflow?.params.workflowId, run: run?.params.runId, edit: !!editor };
  const { status: statusFilter, node: initialNodeId } = useSearch({ from: "/workflows" });
  const [showArchived, setShowArchived] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const editorLeaveGuard = useRef<LeaveGuard | null>(null);
  const all = workflows.data?.items ?? [];
  const runningOnly = statusFilter === "running";
  const list = all.filter((w) => {
    if (w.workflow_id === link.workflow) return true;
    if (runningOnly) return !w.archived && !w.paused;
    return showArchived || !w.archived;
  });
  const archivedCount = all.filter((w) => w.archived).length;
  const remembered = !link.workflow && !runningOnly
    ? recentIds.map((id) => list.find((w) => w.workflow_id === id)).find(Boolean)
    : undefined;
  const current = all.find((w) => w.workflow_id === link.workflow) ?? remembered ?? list[0];

  useEffect(() => {
    if (current?.workflow_id) recordVisit(current.workflow_id);
  }, [current?.workflow_id, recordVisit]);

  const leaveEditorThen = (proceed: () => void) => {
    const guard = editorLeaveGuard.current;
    if (guard) guard(proceed);
    else proceed();
  };

  const handleSelectWorkflow = (w: Workflow) => leaveEditorThen(() => go(w.workflow_id));

  const switcher = (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <WorkflowDock
        variant="header"
        list={list}
        current={current}
        archivedCount={runningOnly ? 0 : archivedCount}
        showArchived={showArchived}
        onShowArchived={setShowArchived}
        poll={{ error: workflows.error, loading: workflows.isPending }}
        onSelect={handleSelectWorkflow}
        onCreate={() => setCreateOpen(true)}
        onChanged={() => void workflows.refetch()}
      />
      {runningOnly && (
        <span className="inline-flex h-6 items-center gap-1.5 rounded-md border border-border-soft bg-inset px-2 text-2xs font-medium text-body">
          <StatusDot tone="ok" />
          <span>仅看运行中（{list.length}）</span>
          <button
            type="button"
            onClick={() => void navigate({ to: "/workflows" })}
            className="ml-0.5 cursor-pointer rounded px-1 text-faint hover:bg-overlay/10 hover:text-foreground"
            aria-label="清除运行中筛选"
          >
            查看全部
          </button>
        </span>
      )}
    </div>
  );

  const createDialog = (
    <WorkflowFormDialog
      open={createOpen}
      onOpenChange={setCreateOpen}
      title="新建工作流"
      description="创建后会打开空白工作室，可在编辑模式添加触发入口与处理节点。"
      submitLabel="创建工作流"
      action={api.createWorkflow}
      onDone={(w) => {
        void workflows.refetch();
        toast.success("已创建工作流", w.name);
        go(w.workflow_id);
      }}
    />
  );

  if (current) {
    return (
      <>
        <WorkflowStudio
          key={current.workflow_id}
          wf={current}
          runId={link.run}
          editing={link.edit}
          initialNodeId={initialNodeId}
          onChanged={() => void workflows.refetch()}
          switcher={switcher}
          leaveGuard={editorLeaveGuard}
        />
        {createDialog}
      </>
    );
  }
  return (
    <>
      <Studio>
        <header className="flex h-14 flex-none items-center gap-3 border-b px-4">{switcher}</header>
        {workflows.isPending ? (
          <StudioBodySkeleton />
        ) : workflows.error ? (
          <div className="grid flex-1 place-items-center p-6">
            <EmptyState
              tone="warn"
              title="工作流列表读取失败"
              description={workflows.error.problem.message}
              action={
                <Button size="sm" onClick={() => void workflows.refetch()}>
                  <RotateCcw />
                  重试读取
                </Button>
              }
            />
          </div>
        ) : (
          <div className="grid flex-1 place-items-center p-6">
            <EmptyState
              icon={WorkflowIcon}
              tone="primary"
              title="尚无工作流"
              description="新建后在这里编辑节点图、管理触发入口，并查看每一轮的计算与执行结果。"
              action={
                <Button variant="primary" onClick={() => setCreateOpen(true)}>
                  <Plus />
                  新建工作流
                </Button>
              }
            />
          </div>
        )}
      </Studio>
      {createDialog}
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

/** 工作流运行态的单层顶栏：左侧身份与独立状态摘要，右侧运行控制、编辑图入口与侧栏开关。 */
function WorkflowStudio({
  wf,
  runId,
  editing,
  initialNodeId,
  onChanged,
  switcher,
  leaveGuard,
}: {
  wf: Workflow;
  runId?: string;
  /** 由深链 #/workflows/{id}/edit 决定，刷新或收藏后仍回到编辑状态。 */
  editing: boolean;
  /** 由 ?node= 传入的目标节点，供进入编辑图或轮次视图时自动定位。 */
  initialNodeId?: string;
  onChanged: () => void;
  /** 顶栏左侧内嵌的工作流快切条。 */
  switcher: ReactNode;
  /** 编辑器登记的离开守卫，切换模式或工作流前调用。 */
  leaveGuard: RefObject<LeaveGuard | null>;
}) {
  const go = useWorkflowNavigation();
  const id = wf.workflow_id;
  const isEditing = editing && !wf.archived;
  const runViewPollsEnabled = !isEditing;
  const nodeTypes = useQuery(nodeTypesQueryOptions());
  const strategies = useQuery(strategiesQueryOptions({ enabled: runViewPollsEnabled }));
  const units = useQuery(unitsPageQueryOptions({ limit: 200 }, { enabled: runViewPollsEnabled }));
  const watchlists = useQuery(watchlistsQueryOptions({ enabled: runViewPollsEnabled }));
  const formulas = useQuery(formulasListQueryOptions(500, { enabled: runViewPollsEnabled }));
  const runs = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.workflows.runs(id, 50),
      queryFn: (s) => api.workflowRuns(id, { limit: 50 }, s),
      enabled: runViewPollsEnabled,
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
      enabled: runViewPollsEnabled,
      topics: ["workflows", "runs"],
    }),
  );
  const [form, setForm] = useState<"rename" | "copy">();
  const [confirmState, setConfirmState] = useState<
    "archive" | { kind: "authorize"; environment: TradingEnvironment; entry?: EntryOverview }
  >();
  const [entryFilter, setEntryFilter] = useState<string>();
  const [inspectorTab, setInspectorTab] = useState<"entries" | "runs" | null>(null);
  const [focusedEntryId, setFocusedEntryId] = useState<string>();
  const [inspectedNode, setInspectedNode] = useState<{ nodeId: string; portId?: string } | null>(null);
  const [skipInspectorEntryId, setSkipInspectorEntryId] = useState<string>();
  const inspectorRef = useRef<HTMLElement>(null);
  const inspectorTriggersRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (isEditing || runId) {
      setInspectedNode(null);
    }
  }, [isEditing, runId]);

  useEffect(() => {
    if (!inspectorTab && !inspectedNode) return;
    const isPortaledPopup = (target: Element | null) =>
      Boolean(
        target?.closest(
          '[data-base-ui-portal], [role="listbox"], [role="dialog"], [role="alertdialog"], [role="menu"]',
        ),
      );
    const hasOpenPopup = () =>
      Boolean(
        inspectorRef.current?.querySelector('[aria-expanded="true"]') ||
          document.querySelector(
            '[role="dialog"][data-open], [role="alertdialog"][data-open], [role="listbox"][data-open], [role="menu"][data-open]',
          ),
      );

    const onPointerDown = (e: PointerEvent) => {
      if (confirmState || form) return;
      const target = e.target as Element | null;
      if (!target) return;
      if (inspectorRef.current?.contains(target)) return;
      if (target.closest('[data-studio-inspector="true"]')) return;
      if (inspectorTriggersRef.current?.contains(target)) return;
      if (target.closest("[data-canvas-node]")) return;
      if (isPortaledPopup(target)) return;
      setSkipInspectorEntryId(undefined);
      setFocusedEntryId(undefined);
      setInspectorTab(null);
      setInspectedNode(null);
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (confirmState || form || hasOpenPopup()) return;
      setSkipInspectorEntryId(undefined);
      setFocusedEntryId(undefined);
      setInspectorTab(null);
      setInspectedNode(null);
    };

    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown, true);
    };
  }, [inspectorTab, inspectedNode, confirmState, form]);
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
      enabled: runViewPollsEnabled && Boolean(runId && !listedRun),
      topics: ["runs"],
    }),
  );
  const fetchedRun = selectedRun.data;
  const latest = runList[0];
  const [followLatestRun, setFollowLatestRun] = useState(false);
  useEffect(() => {
    if (!followLatestRun || !latest || latest.run_id === runId) return;
    go(id, latest.run_id);
  }, [followLatestRun, latest?.run_id, runId, id, go]);
  const currentRun = resolveDeepLinkedRun(runId, listedRun, fetchedRun, id);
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
  const toggleInspector = (tab: "entries" | "runs") => {
    setSkipInspectorEntryId(undefined);
    setFocusedEntryId(undefined);
    setInspectedNode(null);
    setInspectorTab((prev) => (prev === tab ? null : tab));
  };
  const openEntryInspector = (entryId: string) => {
    setSkipInspectorEntryId(undefined);
    setInspectedNode(null);
    setFocusedEntryId(entryId);
    setInspectorTab("entries");
  };
  const openNodeInspector = (nodeId: string, portId?: string) => {
    setSkipInspectorEntryId(undefined);
    setFocusedEntryId(undefined);
    setInspectorTab(null);
    setInspectedNode({ nodeId, portId });
  };
  const hasLiveAllowed = entryList.some((entry) => entry.live_authorized);
  const hasLiveBlocked = entryList.some((entry) => !entry.live_authorized);
  const hasSimAllowed = entryList.some((entry) => entry.simulated_authorized);
  const hasSimBlocked = entryList.some((entry) => !entry.simulated_authorized);
  const permissionKnown = !!entries.data && !entries.error;
  const [liveSubmission, liveSubmissionTone] = permissionKnown
    ? submissionState(entryList, "live")
    : ([entries.error ? "读取失败" : "读取中…", "mute"] as const);
  const [simSubmission, simSubmissionTone] = permissionKnown
    ? submissionState(entryList, "simulated")
    : ([entries.error ? "读取失败" : "读取中…", "mute"] as const);
  const canChangeSubmission = permissionKnown && !authorization.pending;
  const confirmAuth = typeof confirmState === "object" ? confirmState : undefined;
  const entryNamesById = new Map(entries.data?.items.map((e) => [e.entry_id, e.name]));
  const shownRuns = entryFilter ? runList.filter((r) => r.entry_id === entryFilter) : runList;
  const hasEntryFilter = (entries.data?.total ?? 0) > 1 || Boolean(entryFilter);
  const orphanFilter = entryFilter && !entryList.some((e) => e.entry_id === entryFilter) ? entryFilter : undefined;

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

  const permissionSummary = (
    <>
      <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
        <StatusDot tone={liveSubmissionTone} />
        <span>实盘：{liveSubmission}</span>
      </span>
      <span aria-hidden className="h-3 w-px flex-none bg-border-soft" />
      <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
        <StatusDot tone={simSubmissionTone} />
        <span>模拟：{simSubmission}</span>
      </span>
    </>
  );

  const topBar = (
    <header className="flex min-h-[48px] flex-none flex-wrap items-center gap-x-2 gap-y-1.5 border-b border-border bg-card px-3 py-1.5 sm:px-4 @[760px]:h-[48px] @[760px]:flex-nowrap @[760px]:gap-x-3 @[760px]:py-0">
      <div className="order-1 flex min-w-0 flex-1 items-center gap-2 @[760px]:flex-initial">
        {switcher}
        {wf.archived && <Badge tone="mute">已归档</Badge>}
      </div>

      {!wf.archived && (
        <div className="order-3 flex basis-full items-center gap-2 border-t border-border-soft/75 pt-1.5 @[760px]:order-2 @[760px]:basis-auto @[760px]:border-t-0 @[760px]:pt-0">
          {entryList.length > 0 ? (
            <DropdownMenu>
              <Tip content="点击按环境批量调整全部入口提交许可">
                <DropdownMenuTrigger
                  render={
                    <button
                      type="button"
                      aria-label="提交许可"
                      disabled={!canChangeSubmission}
                      className="inline-flex h-7 max-w-full shrink-0 cursor-pointer items-center gap-2 overflow-hidden rounded-md border border-border-soft bg-inset/60 px-2.5 text-2xs text-body transition-colors hover:border-border hover:bg-accent/70 hover:text-foreground disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    >
                      {permissionSummary}
                      <ChevronDown aria-hidden className="size-3 flex-none text-faint" />
                    </button>
                  }
                />
              </Tip>
              <DropdownMenuContent align="start">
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
          ) : (
            <div className="inline-flex h-7 max-w-full shrink-0 items-center gap-2 overflow-hidden rounded-md border border-border-soft bg-inset/45 px-2.5 text-2xs text-muted-foreground">
              {permissionSummary}
            </div>
          )}
        </div>
      )}

      <div className="order-2 ml-auto flex flex-none items-center gap-1.5 sm:gap-2 @[760px]:order-3">
        <div
          ref={inspectorTriggersRef}
          className="inline-flex items-center gap-0.5 rounded-lg border border-border-soft/75 bg-inset p-0.5"
        >
          <Tip
            side="bottom"
            align="end"
            className={inspectorTab === "entries" ? undefined : "max-w-none p-0"}
            content={
              inspectorTab === "entries" ? (
                "收起触发入口面板"
              ) : (
                <TriggerHoverPreview summary={triggerSummary} />
              )
            }
          >
            <button
              type="button"
              aria-label="触发入口"
              aria-pressed={inspectorTab === "entries"}
              onClick={() => toggleInspector("entries")}
              className={cn(
                "inline-flex h-6 flex-none cursor-pointer items-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                inspectorTab === "entries"
                  ? "bg-card text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {triggerSummary.showPlayIcon ? (
                <Play aria-hidden className="size-3.5 flex-none text-muted-foreground" />
              ) : (
                <StatusDot tone={triggerSummary.tone} pulse={triggerSummary.pulse} />
              )}
              <span
                className={cn(
                  "hidden whitespace-nowrap @[920px]:inline",
                  triggerSummary.tabular && "font-mono text-[11.5px] tabular-nums",
                  triggerSummary.tone === "ok" || triggerSummary.tone === "live"
                    ? "text-foreground"
                    : undefined,
                )}
              >
                {triggerSummary.capsuleLabel}
              </span>
              {entries.data && <CountBadge value={entries.data.total} />}
            </button>
          </Tip>
          <Tip content="轮次记录">
            <button
              type="button"
              aria-label="轮次记录"
              aria-pressed={inspectorTab === "runs"}
              onClick={() => toggleInspector("runs")}
              className={cn(
                "inline-flex h-6 flex-none cursor-pointer items-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                inspectorTab === "runs"
                  ? "bg-card text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {currentRun ? (
                <StatusDot tone={RUN_STATUS[currentRun.status][1]} pulse={currentRun.status === "running"} />
              ) : (
                <History aria-hidden className="size-3.5 flex-none text-muted-foreground" />
              )}
              <span className="hidden whitespace-nowrap @[1020px]:inline">轮次记录</span>
              {currentRun ? (
                <span className="rounded bg-inset px-1 py-0.5 font-mono text-[10.5px] leading-none text-foreground tabular-nums">
                  {shortId(currentRun.run_id, "#")}
                </span>
              ) : (
                runs.data && runs.data.total > 0 && <CountBadge value={runs.data.total} />
              )}
            </button>
          </Tip>
        </div>

        {wf.archived ? (
          <Tip content="恢复工作流">
            <Button
              size="sm"
              variant="secondary"
              aria-label="恢复工作流"
              disabled={action.pending}
              onClick={() => runAction("restore")}
              className="w-7 px-0 @[560px]:w-auto @[560px]:px-2.5"
            >
              <RotateCcw />
              <span className="hidden @[560px]:inline">恢复工作流</span>
            </Button>
          </Tip>
        ) : (
          <Tip content="编辑图">
            <Button
              size="sm"
              variant="secondary"
              aria-label="编辑图"
              onClick={() => go(id, undefined, true)}
              className="w-7 px-0 @[560px]:w-auto @[560px]:px-2.5"
            >
              <Pencil />
              <span className="hidden @[560px]:inline">编辑图</span>
            </Button>
          </Tip>
        )}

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
              ? []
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
      </div>
    </header>
  );

  const banners = (
    <>
      {wf.paused && !wf.archived && (
        <Banner
          tone="warn"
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
        tone={confirmAuth?.environment === "live" ? "warn" : "default"}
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

  const inspectorBody = inspectorTab ? (
    <StudioInspectorContent
      tab={inspectorTab}
      onTabChange={(next) => {
        setSkipInspectorEntryId(undefined);
        if (next !== "entries") setFocusedEntryId(undefined);
        setInspectorTab(next);
      }}
      onClose={() => {
        setSkipInspectorEntryId(undefined);
        setFocusedEntryId(undefined);
        setInspectorTab(null);
      }}
      wf={wf}
      entries={entries}
      entryList={entryList}
      focusedEntryId={focusedEntryId}
      skipEntry={skipInspectorEntry}
      onOpenSkip={(entry) => setSkipInspectorEntryId(entry.entry_id)}
      onCloseSkip={() => setSkipInspectorEntryId(undefined)}
      canChangeSubmission={canChangeSubmission}
      onSubmissionChange={(entry, environment, next) => {
        if (next) setConfirmState({ kind: "authorize", environment, entry });
        else void runAuthorize(environment, false, entry);
      }}
      onOpenEdit={() => {
        setInspectorTab(null);
        go(id, undefined, true);
      }}
      onNavigateRun={(targetRunId) => {
        setInspectorTab(null);
        go(id, targetRunId);
      }}
      onRun={(run) => {
        void runs.refetch();
        setInspectorTab(null);
        go(id, run.run_id);
      }}
      runs={runs}
      runList={runList}
      shownRuns={shownRuns}
      currentRun={currentRun}
      runId={runId}
      entryNames={entryNamesById}
      entryFilter={entryFilter}
      hasEntryFilter={hasEntryFilter}
      orphanFilter={orphanFilter}
      onEntryFilterChange={setEntryFilter}
      onSelectRun={(targetRunId) => {
        setFollowLatestRun(false);
        go(id, targetRunId);
      }}
    />
  ) : null;

  if (isEditing) {
    return (
      <>
        <Studio>
          <CurrentGraph wf={wf} editing initialNodeId={initialNodeId} nodeTypes={nodeTypes.data} kindName={kindName}
            catalog={catalog} onSaved={onChanged} leaveGuard={leaveGuard} />
        </Studio>
        {dialogs}
      </>
    );
  }

  return (
    <>
      <Studio>
        {topBar}
        {banners}

        <div className="relative flex min-h-0 min-w-0 flex-1 overflow-hidden">
          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            {currentRun ? (
              <RunHistory
                key={currentRun.run_id}
                run={currentRun}
                initialNodeId={initialNodeId}
                kindName={kindName}
                catalog={catalog}
                currentRevisionId={wf.revision_id}
                followLatest={followLatestRun}
                latestRunId={latest?.run_id}
                onToggleFollowLatest={(next) => {
                  setFollowLatestRun(next);
                  if (next && latest && latest.run_id !== currentRun.run_id) {
                    go(id, latest.run_id);
                  }
                }}
                onClearRun={() => {
                  setFollowLatestRun(false);
                  go(id);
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
                      <Button size="sm" onClick={() => go(id)}>
                        回到当前修订
                      </Button>
                    }
                  />
                )}
              </div>
            ) : (
              <CurrentGraph
                wf={wf}
                editing={false}
                nodeTypes={nodeTypes.data}
                kindName={kindName}
                catalog={catalog}
                formulas={formulas.data?.items ?? []}
                runs={runList}
                onSaved={onChanged}
                leaveGuard={leaveGuard}
                latestRun={latest}
                runsLoading={runs.isPending}
                entries={entryList}
                focusedEntryId={inspectorTab === "entries" ? focusedEntryId : undefined}
                inspectedNode={inspectedNode}
                onSelectEntry={openEntryInspector}
                onSelectNode={openNodeInspector}
                onFocusNodePort={(portId) => setInspectedNode((prev) => (prev ? { ...prev, portId } : null))}
                onClearFocusedEntry={() => setFocusedEntryId(undefined)}
                onClearNodeInspection={() => setInspectedNode(null)}
                onEditNode={(nodeId) => go(id, undefined, true, nodeId)}
                onOpenRun={(targetRunId, nodeId) => {
                  setInspectorTab(null);
                  setInspectedNode(null);
                  go(id, targetRunId, false, nodeId);
                }}
              />
            )}
          </div>

          {inspectorTab && (
            <aside
              ref={inspectorRef}
              data-studio-inspector="true"
              aria-label={inspectorTab === "entries" ? "触发入口检视栏" : "轮次记录检视栏"}
              className="absolute top-2.5 right-2.5 bottom-2.5 z-30 flex min-h-0 w-[min(392px,calc(100%-20px))] flex-col overflow-hidden rounded-xl border border-border bg-card shadow-popover"
            >
              {inspectorBody}
            </aside>
          )}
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
    <div className="rounded-md border bg-inset/70 text-2xs" data-testid="entry-event-history">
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
    <div className="rounded-md border bg-inset/70 text-2xs">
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

function StudioInspectorContent({
  tab,
  onTabChange,
  onClose,
  wf,
  entries,
  entryList,
  focusedEntryId,
  skipEntry,
  onOpenSkip,
  onCloseSkip,
  canChangeSubmission,
  onSubmissionChange,
  onOpenEdit,
  onNavigateRun,
  onRun,
  runs,
  runList,
  shownRuns,
  currentRun,
  runId,
  entryNames,
  entryFilter,
  hasEntryFilter,
  orphanFilter,
  onEntryFilterChange,
  onSelectRun,
}: {
  tab: "entries" | "runs";
  onTabChange: (tab: "entries" | "runs") => void;
  onClose: () => void;
  wf: Workflow;
  entries: UseQueryResult<Page<EntryOverview>, ApiError>;
  entryList: EntryOverview[];
  focusedEntryId?: string;
  skipEntry?: EntryOverview;
  onOpenSkip: (entry: EntryOverview) => void;
  onCloseSkip: () => void;
  canChangeSubmission: boolean;
  onSubmissionChange: (entry: EntryOverview, environment: TradingEnvironment, next: boolean) => void;
  onOpenEdit: () => void;
  onNavigateRun: (runId: string) => void;
  onRun: (run: Run) => void;
  runs: UseQueryResult<Page<Run>, ApiError>;
  runList: Run[];
  shownRuns: Run[];
  currentRun?: Run;
  runId?: string;
  entryNames: Map<string, string>;
  entryFilter?: string;
  hasEntryFilter: boolean;
  orphanFilter?: string;
  onEntryFilterChange: (next: string | undefined) => void;
  onSelectRun: (runId: string | undefined) => void;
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

  const unselected = !currentRun && !runId;

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-card">
      <div className="flex h-10 flex-none items-center justify-between gap-2 border-b border-border-soft bg-inset/50 px-3">
        <div
          role="tablist"
          aria-label="工作室检视视图"
          className="inline-flex items-center gap-0.5 rounded-lg border border-border-soft/75 bg-inset p-0.5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={tab === "entries"}
            onClick={() => onTabChange("entries")}
            className={cn(
              "inline-flex h-6 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-2xs transition-colors",
              tab === "entries"
                ? "bg-card font-medium text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <span>触发入口</span>
            {entries.data && <CountBadge value={entries.data.total} />}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "runs"}
            onClick={() => onTabChange("runs")}
            className={cn(
              "inline-flex h-6 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-2xs transition-colors",
              tab === "runs"
                ? "bg-card font-medium text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <span>轮次记录</span>
            {runs.data && <CountBadge value={runs.data.total} />}
          </button>
        </div>
        <Button
          size="icon"
          variant="ghost"
          aria-label="关闭检视栏"
          onClick={onClose}
          className="size-7 text-faint hover:text-foreground"
        >
          <X className="size-3.5" />
        </Button>
      </div>

      {tab === "entries" ? (
        skipEntry ? (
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
            <PanelHeader
              title="触发入口"
              count={entries.data?.total}
              aside={
                summaryParts.length > 0 ? (
                  <span
                    className={cn(
                      "truncate text-2xs font-normal",
                      runningCount > 0 ? "text-foreground" : "text-faint",
                    )}
                  >
                    {summaryParts.join(" · ")}
                  </span>
                ) : undefined
              }
            />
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
                        focused={focusedEntryId === entry.entry_id}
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
                  {entries.error ? entries.error.problem.message : "尚无触发入口 · 进入「编辑图」添加触发入口并连线"}
                </span>
                {!wf.archived && !entries.error && (
                  <Button size="sm" variant="secondary" className="self-start" onClick={onOpenEdit}>
                    <Pencil />
                    去编辑图添加
                  </Button>
                )}
              </div>
            )}
          </section>
        )
      ) : (
        <section aria-label="轮次时间轴" className="flex min-h-0 flex-1 flex-col bg-background">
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
                    onValueChange={(next) => onEntryFilterChange(next ?? undefined)}
                  >
                    <SelectTrigger
                      size="sm"
                      aria-label="按入口筛选轮次"
                      className={cn(
                        "h-6 w-auto max-w-[136px] gap-1 px-2 text-2xs shadow-none",
                        entryFilter
                          ? "border-border-soft bg-inset font-medium text-foreground"
                          : "border-border-soft bg-card text-body",
                      )}
                    >
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent align="end" className="min-w-[180px] max-w-[260px]">
                      <SelectItem value={null}>全部入口</SelectItem>
                      {entryList.map((e) => (
                        <SelectItem key={e.entry_id} value={e.entry_id}>
                          <span className="flex min-w-0 items-center gap-1.5">
                            <StatusDot tone={e.paused ? "warn" : "ok"} />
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
          <button
            type="button"
            aria-current={unselected || undefined}
            onClick={() => onSelectRun(undefined)}
            className={cn(
              "flex flex-none items-center gap-2 border-b border-border-soft px-3 py-2 text-left transition-colors hover:bg-accent/60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-inset",
              unselected && "bg-muted/75",
            )}
          >
            <GitBranch aria-hidden className="size-3.5 flex-none text-muted-foreground" />
            <span className="min-w-0 flex-1">
              <span className="block text-xs font-medium text-foreground">当前修订（不选轮次）</span>
              <span className="block font-mono text-2xs text-faint">
                {shortId(wf.revision_id, "r-")} · 仅预览当前图
              </span>
            </span>
            {unselected && <Check aria-hidden className="size-3.5 flex-none text-foreground" />}
          </button>
          {runs.isPending && !runs.data ? (
            <div className="space-y-2 px-3.5 py-3">
              <Skeleton className="h-5 w-16" />
              <Skeleton className="h-11 w-full rounded-lg" />
              <Skeleton className="h-11 w-full rounded-lg" />
              <Skeleton className="h-11 w-full rounded-lg" />
            </div>
          ) : (
            <>
              <RunList
                runs={shownRuns}
                currentId={currentRun?.run_id}
                revisionId={wf.revision_id}
                entryNames={entryNames}
                onSelect={(r) => onSelectRun(r === currentRun?.run_id ? undefined : r)}
              />
              <PollStatus
                poll={{ error: runs.error, loading: runs.isPending }}
                compact
                empty={entryFilter && runList.length ? "该入口暂无记录" : "尚无轮次"}
                emptyHint={
                  entryFilter && runList.length
                    ? "当前筛选入口在最近轮次中没有执行记录"
                    : wf.paused || wf.archived
                      ? undefined
                      : "切到「触发入口」点「立即运行」发起第一轮"
                }
                count={shownRuns.length}
              />
            </>
          )}
        </section>
      )}
    </div>
  );
}

function EntryRow({
  wf,
  entry,
  focused = false,
  refresh,
  canChangeSubmission,
  onSubmissionChange,
  onOpenSkipDrawer,
  onNavigateRun,
  onRun,
}: {
  wf: Workflow;
  entry: EntryOverview;
  focused?: boolean;
  refresh: () => void;
  canChangeSubmission: boolean;
  onSubmissionChange: (environment: TradingEnvironment, next: boolean) => void;
  onOpenSkipDrawer: () => void;
  onNavigateRun: (runId: string) => void;
  onRun: (run: Run) => void;
}) {
  const sectionRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!focused) return;
    const el = sectionRef.current;
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }, [focused]);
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

  return (
    <section
      ref={sectionRef}
      aria-label={entry.name}
      data-focused={focused ? "true" : undefined}
      className={cn(
        "px-3 py-2 transition-colors hover:bg-inset/45",
        focused && "bg-inset/80 ring-1 ring-inset ring-ring/35",
      )}
    >
      <Collapsible>
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5">
            <StatusDot tone={entry.paused ? "warn" : "ok"} />
            <Tip content={entry.name}>
              <strong className="min-w-0 truncate text-xs font-semibold text-foreground">{entry.name}</strong>
            </Tip>
            {entry.paused && <span className="flex-none text-2xs text-body">已暂停</span>}
          </div>
          <Button
            size="sm"
            variant="secondary"
            className="h-6 flex-none px-2 text-2xs"
            disabled={!canRun}
            onClick={async () => {
              const run = await trigger.run();
              if (run) {
                toast.success("已发起手动运行", `${entry.name} · 轮次 ${shortId(run.run_id, "#")}`);
                onRun(run);
              }
            }}
          >
            <Play className={cn(canRun && "text-foreground")} />
            {trigger.pending ? "请求中…" : original ? "按原身份重试" : "立即运行"}
          </Button>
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

        <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 pl-3">
          <div className="flex flex-wrap items-center gap-3">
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
                  "text-2xs font-medium",
                  entry.live_authorized ? "text-foreground" : "text-faint",
                )}
              >
                {entry.live_authorized ? "实盘允许" : "实盘禁止"}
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
                  "text-2xs font-medium",
                  entry.simulated_authorized ? "text-foreground" : "text-faint",
                )}
              >
                {entry.simulated_authorized ? "模拟允许" : "模拟禁止"}
              </span>
            </div>
          </div>
          <Button
            size="sm"
            variant="ghost"
            className="h-6 px-1.5 text-2xs text-muted-foreground hover:text-foreground"
            disabled={wf.archived || action.pending}
            onClick={async () => {
              const next = entry.paused ? "resume" : "pause";
              if (await action.run(id, entry.entry_id, next)) {
                refresh();
                toast.success(next === "resume" ? "已恢复触发入口" : "已暂停触发入口", entry.name);
              }
            }}
          >
            {entry.paused ? <Play /> : <Pause />}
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

/** 当前修订：编辑模式下进入图编辑器；运行模式下只读展示当前修订画布与未接入口的节点。 */
function CurrentGraph({
  wf,
  editing,
  initialNodeId,
  nodeTypes,
  kindName,
  catalog,
  formulas = [],
  runs = [],
  onSaved,
  leaveGuard,
  latestRun,
  runsLoading,
  entries: entryOverviews = [],
  focusedEntryId,
  inspectedNode,
  onSelectEntry,
  onSelectNode,
  onFocusNodePort,
  onClearFocusedEntry,
  onClearNodeInspection,
  onEditNode,
  onOpenRun,
}: {
  wf: Workflow;
  editing: boolean;
  initialNodeId?: string;
  nodeTypes?: NodeType[];
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  formulas?: Definition[];
  runs?: Run[];
  onSaved: () => void;
  leaveGuard: RefObject<LeaveGuard | null>;
  /** 最近一轮（无论当前修订或旧修订），用于在上下文条提供快捷跳转。 */
  latestRun?: Run;
  runsLoading?: boolean;
  entries?: EntryOverview[];
  focusedEntryId?: string;
  inspectedNode?: { nodeId: string; portId?: string } | null;
  onSelectEntry?: (entryId: string) => void;
  onSelectNode?: (nodeId: string, portId?: string) => void;
  onFocusNodePort?: (portId: string | undefined) => void;
  onClearFocusedEntry?: () => void;
  onClearNodeInspection?: () => void;
  onEditNode?: (nodeId: string) => void;
  onOpenRun?: (runId: string, nodeId?: string) => void;
}) {
  const go = useWorkflowNavigation();
  const revision = useQuery({
    ...revisionQueryOptions(wf.workflow_id, wf.revision_id),
    placeholderData: keepPreviousData,
  });
  if (editing && revision.data && nodeTypes) {
    return (
      <GraphEditor
        wf={wf}
        revision={revision.data}
        nodeTypes={nodeTypes}
        initialNodeId={initialNodeId}
        onSaved={onSaved}
        onClose={() => go(wf.workflow_id)}
        leaveGuard={leaveGuard}
      />
    );
  }
  const graph = revision.data?.graph;
  if (editing || !graph) {
    const fallbackBar = editing ? (
      <header className="flex h-[48px] flex-none items-center gap-2 border-b border-border-soft bg-background px-4">
        <Button size="sm" variant="ghost" className="-ml-1.5 text-foreground" onClick={() => go(wf.workflow_id)}>
          <ArrowLeft />
          返回运行
        </Button>
        <span className="h-4 w-px bg-border-soft" aria-hidden />
        <span className="truncate text-[13px] font-semibold text-foreground">{wf.name}</span>
      </header>
    ) : null;
    if (revision.error) {
      return (
        <div className="flex min-h-0 flex-1 flex-col">
          {fallbackBar}
          <div className="grid flex-1 place-items-center p-6">
            <EmptyState
              tone="warn"
              title="当前修订读取失败"
              description={revision.error.problem.message}
              action={
                <Button size="sm" onClick={() => void revision.refetch()}>
                  <RotateCcw />
                  重试读取
                </Button>
              }
            />
          </div>
        </div>
      );
    }
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {fallbackBar}
        <RunSkeleton />
      </div>
    );
  }
  const entries = graph.nodes.filter((n) => n.config.kind === "trigger").map((n) => n.node_id);
  const entryById = new Map(entryOverviews.map((item) => [item.entry_id, item]));
  const reachable = reachableNodes(graph, entries);
  const overlay = new Map<string, Overlay>();
  for (const n of graph.nodes) {
    if (n.config.kind === "trigger") {
      const overview = entryById.get(n.node_id);
      if (overview) {
        const state = describeEntryState(overview, {
          workflowPaused: wf.paused,
          workflowArchived: wf.archived,
        });
        const trigger: TriggerNodeOverlay = {
          statusLabel: state.statusLabel,
          tone: state.tone,
          pulse: state.pulse,
          title: `${state.scheduleCompact} · ${state.triggerLine}`,
        };
        overlay.set(n.node_id, { tone: state.tone, trigger });
      }
      continue;
    }
    if (!reachable.has(n.node_id)) overlay.set(n.node_id, { label: "未参与运行", tone: "mute", quiet: true });
  }
  const inspectedGraphNode =
    inspectedNode ? graph.nodes.find((n) => n.node_id === inspectedNode.nodeId) : undefined;
  const lineageHighlight = inspectedGraphNode
    ? computeNodeLineage(graph, inspectedGraphNode.node_id, inspectedNode?.portId).highlight
    : focusedEntryId && graph.nodes.some((n) => n.node_id === focusedEntryId)
      ? computeNodeLineage(graph, focusedEntryId).highlight
      : undefined;
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ContextStrip>
        <span className="flex flex-none items-center gap-1.5 text-2xs font-semibold text-body">
          <GitBranch aria-hidden className="size-3.5 text-muted-foreground" />
          <span>当前修订</span>
          <span className="rounded border border-border-soft bg-card px-1.5 py-0.5 font-mono font-medium text-foreground">
            {shortId(wf.revision_id, "r-")}
          </span>
        </span>
        <span className="h-3 w-px flex-none bg-border" aria-hidden />
        <span className="flex-none text-2xs text-muted-foreground">{graph.nodes.length} 个节点 · {graph.edges.length} 条连线</span>
        {wf.has_draft && (
          <Tip content="立即运行采用已保存正式修订；点击编辑图可恢复或放弃未保存草稿">
            <Badge tone="warn" dot>
              有未保存草稿
            </Badge>
          </Tip>
        )}
        {latestRun ? (
          latestRun.revision_id !== wf.revision_id ? (
            <span className="ml-auto flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs text-faint">
              <span>当前修订尚无轮次 · 最近一轮使用旧修订 {shortId(latestRun.revision_id, "r-")}</span>
              <button type="button" className="shrink-0 font-medium text-foreground hover:underline" onClick={() => go(wf.workflow_id, latestRun.run_id)}>
                查看轮次 {shortId(latestRun.run_id, "#")}
              </button>
            </span>
          ) : (
            <span className="ml-auto flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs text-faint">
              <span>最近一轮 {beijingTime(latestRun.started_at)}（{RUN_STATUS[latestRun.status][0]}）</span>
              <button type="button" className="shrink-0 font-medium text-foreground hover:underline" onClick={() => go(wf.workflow_id, latestRun.run_id)}>
                查看轮次 {shortId(latestRun.run_id, "#")}
              </button>
            </span>
          )
        ) : !runsLoading ? (
          <span className="ml-auto min-w-0 text-2xs text-faint">尚无轮次 · 点击任意节点可检视配置，运行后查看结果</span>
        ) : null}
      </ContextStrip>
      {graph.nodes.length ? (
        <section aria-label="当前修订画布" className="relative min-h-0 flex-1">
          <Canvas
            graph={graph}
            kindName={kindName}
            formulas={formulas}
            selection={
              inspectedGraphNode
                ? { node: inspectedGraphNode.node_id, portId: inspectedNode?.portId }
                : focusedEntryId
                  ? { node: focusedEntryId }
                  : undefined
            }
            summary={(id) => nodeSummary(graph.nodes.find((n) => n.node_id === id)!.config, catalog)}
            overlay={overlay}
            highlight={lineageHighlight}
            onSelect={(sel) => {
              if (sel && "node" in sel) {
                const target = graph.nodes.find((n) => n.node_id === sel.node);
                if (target?.config.kind === "trigger") {
                  onSelectEntry?.(target.node_id);
                  return;
                }
                if (target) {
                  onSelectNode?.(target.node_id, sel.portId);
                  return;
                }
              }
              onClearFocusedEntry?.();
              onClearNodeInspection?.();
            }}
          />
          {inspectedGraphNode && (
            <aside
              data-studio-inspector="true"
              aria-label="节点检视栏"
              className="absolute top-2.5 right-2.5 bottom-2.5 z-30 flex min-h-0 w-[min(392px,calc(100%-20px))] flex-col overflow-hidden rounded-xl border border-border bg-card shadow-popover"
            >
              <NodePreviewInspector
                wf={wf}
                graph={graph}
                node={inspectedGraphNode}
                focusedPortId={inspectedNode?.portId}
                kindName={kindName}
                catalog={{
                  strategies: catalog.strategies,
                  units: catalog.units,
                  watchlists: catalog.watchlists ?? [],
                  formulas,
                }}
                entries={entryOverviews}
                runs={runs}
                latestRun={latestRun}
                onClose={() => onClearNodeInspection?.()}
                onEditNode={(nodeId) => onEditNode?.(nodeId)}
                onSelectNode={(nodeId, portId) => onSelectNode?.(nodeId, portId)}
                onSelectEntry={(entryId) => onSelectEntry?.(entryId)}
                onFocusPort={(portId) => onFocusNodePort?.(portId)}
                onOpenRun={(targetRunId, nodeId) =>
                  onOpenRun ? onOpenRun(targetRunId, nodeId) : go(wf.workflow_id, targetRunId, false, nodeId)
                }
              />
            </aside>
          )}
        </section>
      ) : (
        <div className="relative grid flex-1 place-items-center p-6">
          <EmptyState
            icon={Layers}
            tone="primary"
            title="该修订还没有节点"
            description="进入编辑图模式添加触发入口、选股来源与筛选排序节点，保存后即可运行。"
            action={
              !wf.archived && (
                <Button variant="primary" size="sm" onClick={() => go(wf.workflow_id, undefined, true)}>
                  <Pencil />
                  进入编辑图
                </Button>
              )
            }
          />
        </div>
      )}
    </div>
  );
}

/** 节点摘要所需目录；与图编辑器共用同一摘要函数，两种模式显示一致。 */
export type NodeCatalog = SummaryCatalog;

const OP_SIGN: Record<Comparison["operator"], string> = {
  gt: ">",
  ge: "≥",
  lt: "<",
  le: "≤",
  eq: "=",
  ne: "≠",
  between: "∈",
};

type OutputValueSpec = Extract<
  Extract<GraphNode["config"], { kind: "compute" }>["fields"][number],
  { kind: "field" }
>["value"];
type AnyFormulaUse = FormulaUse | FormulaSnapshot["use"];
type AnyValueSpec = NumericOperand | OutputValueSpec;
type AnyComparison = Comparison | Extract<RouteLeafCondition, { kind: "compare" }>["comparison"];

function formulaLabel(use: AnyFormulaUse, snaps?: FormulaSnapshot[]): string {
  const def = snaps?.find(sn => sn.use.formula_id === use.formula_id)?.definition;
  if (!def) return shortId(use.formula_id, "F-");
  const name = def.name.split(" · ").pop() || def.name;
  const args = def.parameters.map((p) => {
    const val = use.parameters[p.name] ?? p.default;
    return typeof val === "number" ? String(val) : operandLabel(val as AnyValueSpec, snaps);
  });
  const output = use.outputs.join("、");
  const out = def.outputs.length > 1 && output ? `.${output}` : "";
  const sec = use.security ? `@${use.security.market}.${use.security.code}` : "";
  return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}${sec}`;
}

function operandLabel(op: AnyValueSpec, snaps?: FormulaSnapshot[]): string {
  if (op.kind === "constant") return formatValueWithUnit(op.value, op.unit);
  if (op.kind === "field") {
    const base =
      op.namespace === "computed"
        ? op.field || "计算字段"
        : fieldLabel(op.namespace, op.field) ?? op.field;
    const sec = op.security ? `${op.security.market}.${op.security.code}.` : "";
    return `${sec}${base}`;
  }
  if (op.kind === "expression") {
    const sec = op.security ? `@${op.security.market}.${op.security.code}` : "";
    return `${op.text}${sec}`;
  }
  if (op.kind === "set_stat") {
    const statName = SET_STAT_LABELS[op.stat] ?? op.stat;
    if (op.stat === "count") return statName;
    if (op.stat === "match_count" || op.stat === "match_ratio") return `${statName}(条件)`;
    return op.target ? `${statName}(${operandLabel(op.target, snaps)})` : statName;
  }
  return formulaLabel(op.use, snaps);
}

function isSignalSnapOperand(op: AnyValueSpec, snaps?: FormulaSnapshot[]): boolean {
  if (op.kind !== "formula" || !op.use.formula_id || !op.output) return false;
  const def = snaps?.find((sn) => sn.use.formula_id === op.use.formula_id)?.definition;
  return isSignalDefOutput(def, op.output);
}

function comparisonLabel(c: AnyComparison, snaps?: FormulaSnapshot[], isSignal = false): string {
  if (isSignal) {
    const expected = signalComparisonValue(c as Comparison);
    if (expected !== null) return `= ${expected ? "是" : "否"}`;
  }
  const rhs = c.operator === "between"
    ? `[${operandLabel(c.threshold, snaps)}, ${operandLabel(c.upper ?? c.threshold, snaps)}]`
    : operandLabel(c.threshold, snaps);
  return `${OP_SIGN[c.operator]} ${rhs}`;
}

type RouteConditionGroup = Extract<GraphNode["config"], { kind: "route" }>["rules"][number]["condition"];
type RouteConditionNode = RouteConditionGroup["items"][number];
type RouteLeafCondition = Exclude<RouteConditionNode, { kind: "group" }>;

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

function conditionLabel(
  cond: RouteConditionNode,
  snaps?: FormulaSnapshot[],
): string {
  if (cond.kind === "group") {
    const parts = cond.items.map((item) =>
      item.kind === "group" ? `(${conditionLabel(item, snaps)})` : conditionLabel(item, snaps),
    );
    return parts.join(cond.combine === "all" ? " 且 " : " 或 ");
  }
  if (cond.kind === "compare") {
    return `${operandLabel(cond.left, snaps)} ${comparisonLabel(cond.comparison, snaps, isSignalSnapOperand(cond.left, snaps))}`;
  }
  const def = snaps?.find(sn => sn.use.formula_id === cond.use.formula_id)?.definition;
  const baseName = def ? (def.name.split(" · ").pop() || def.name) : shortId(cond.use.formula_id, "F-");
  const args = def ? def.parameters.map((p) => cond.use.parameters[p.name] ?? p.default) : [];
  const head = `${baseName}${args.length ? `(${args.join(", ")})` : ""}`;
  if (cond.use.outputs.length === 0) return `${head} · 条件为真时通过`;
  const multi = (def ? def.outputs.length > 1 : cond.use.outputs.length > 1) || cond.use.outputs.length > 1;
  const rules = cond.use.outputs.map((out) =>
    `${multi ? `${out} ` : ""}${comparisonLabel(cond.comparisons[out]!, snaps, isSignalDefOutput(def, out))}`,
  );
  return `${head} ${rules.join(cond.combine === "all" ? " 且 " : " 或 ")}`;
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
  snaps?: FormulaSnapshot[],
): string | null {
  if (ev.measurement) {
    const isSignal = node?.kind === "compare" && isSignalSnapOperand(node.left, snaps);
    return formatMeasurement(ev.measurement, isSignal);
  }
  const outEntries = Object.entries(ev.output_measurements ?? {});
  if (outEntries.length > 0) {
    const def =
      node?.kind === "formula"
        ? snaps?.find((sn) => sn.use.formula_id === node.use.formula_id)?.definition
        : undefined;
    const parts = outEntries
      .map(([name, m]) => {
        const text = formatMeasurement(m, isSignalDefOutput(def, name));
        return text ? (outEntries.length > 1 ? `${name}: ${text}` : text) : null;
      })
      .filter((x): x is string => x !== null);
    return parts.length ? parts.join("；") : null;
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

  if (node.kind === "formula") {
    const label = conditionLabel(node, snaps);
    const def = snaps?.find((sn) => sn.use.formula_id === node.use.formula_id)?.definition;
    const outNames = node.use.outputs;
    return (
      <div
        className={cn(
          "flex flex-col gap-1 rounded-md bg-inset/60 px-2.5 py-1.5 text-[11px]",
          depth > 0 && "ml-3",
        )}
      >
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="font-medium text-foreground">{label}</span>
          <Badge tone={statusTone} className="h-4 px-1.5 text-[10px]">
            {statusLabel}
          </Badge>
          {status === "not_computable" && evalNode?.problem?.message && (
            <span className="text-[10.5px] text-body">{evalNode.problem.message}</span>
          )}
        </div>
        {status !== "not_evaluated" && outNames.length > 0 && (
          <div className="flex flex-col gap-0.5 border-l border-border-soft pl-2.5 text-[10.5px]">
            {outNames.map((out) => {
              const outStatus = evalNode?.outputs?.[out] ?? "not_evaluated";
              const meas = measurementForEvaluatedCondition(
                outStatus,
                evalNode?.output_measurements?.[out],
                isSignalDefOutput(def, out),
              );
              return (
                <div key={out} className="flex flex-wrap items-center gap-1.5 text-muted-foreground">
                  <span className="font-mono text-body">{out}</span>
                  <Badge tone={EVAL_STATUS_TONE[outStatus]} className="h-4 px-1 text-[9.5px]">
                    {EVAL_STATUS_LABEL[outStatus]}
                  </Badge>
                  {outStatus === "not_computable" && evalNode?.output_problems?.[out]?.message && (
                    <span className="text-body">{evalNode.output_problems[out].message}</span>
                  )}
                  {meas && (
                    <span className="rounded bg-card px-1.5 py-0.5 font-mono text-foreground tabular-nums">
                      实测 {meas}
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  const label = conditionLabel(node, snaps);
  const meas = measurementForEvaluatedCondition(
    status,
    evalNode?.measurement,
    isSignalSnapOperand(node.left, snaps),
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
            ? `${idx + 1}. ${item.name} = ${operandLabel(item.value, snaps)}`
            : `${idx + 1}. ${formulaLabel(item.use, snaps)}`,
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
          items: [...prefix, `${ruleIdx + 1}. ${rule.name}：${conditionLabel(rule.condition, snaps)}`],
        };
      }
      return {
        heading: "条件分流规则",
        items: [
          ...prefix,
          ...c.rules.map((rule, idx) => `${idx + 1}. ${rule.name}：${conditionLabel(rule.condition, snaps)}`),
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
          const label = t.value
            ? operandLabel(t.value, snaps)
            : t.use
              ? formulaLabel(t.use, snaps)
              : "未配置";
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
      const sizingDesc =
        c.action === "buy"
          ? `固定买入 ${c.sizing.shares ?? 0} 股`
          : c.action === "sell"
            ? c.sizing.mode === "all"
              ? "全部卖出"
              : `固定卖出 ${c.sizing.shares ?? 0} 股`
            : `目标持仓 ${c.sizing.shares ?? 0} 股`;
      return {
        heading: `${actionLabel}规则`,
        items: [
          `单元：${unitDesc}`,
          `数量：${sizingDesc}`,
          `时段：${sessionsText(c.rule)}`,
          `定价：${pricingText(c.rule.pricing)}`,
          c.rule.confirmation === "auto" ? "自动确认" : "人工确认",
          `优先级 ${c.rule.priority}`,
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
  const groups: { day: string; runs: Run[] }[] = [];
  for (const r of runs) {
    const day = dayLabel(r.started_at);
    const last = groups.at(-1);
    if (last?.day === day) last.runs.push(r);
    else groups.push({ day, runs: [r] });
  }
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      {groups.map((g) => (
        <section key={g.day}>
          <h3 className="sticky top-0 z-10 flex items-center justify-between border-b border-border-soft bg-background/95 px-3.5 py-1 text-2xs font-medium text-faint backdrop-blur-[2px]">
            {g.day}
            <span className="font-mono font-normal">{g.runs.length}</span>
          </h3>
          <ul className="relative p-1.5">
            <span aria-hidden className="pointer-events-none absolute top-4 bottom-4 left-[17px] w-px bg-border-soft" />
            {g.runs.map((r) => {
              const [label, tone] = RUN_STATUS[r.status];
              const on = r.run_id === currentId;
              const current = r.revision_id === revisionId;
              const entryLabel = resolveEntryLabel(entryNames, r.entry_id);
              const calmStatus = r.status === "succeeded";
              return (
                <li key={r.run_id} className="relative">
                  <Tip side="left" content={`入口 ${r.entry_id} · ${current ? "当前修订" : "旧修订"} ${r.revision_id}${on ? " · 再次点击取消选择" : ""}`}>
                    <button
                      type="button"
                      onClick={() => onSelect(r.run_id)}
                      aria-current={on || undefined}
                      className={cn(
                        "relative flex w-full items-center gap-2 rounded-lg py-2 pr-2.5 pl-6 text-left transition-colors hover:bg-accent/60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        on && "bg-card shadow-control ring-1 ring-border/80 ring-inset",
                      )}
                    >
                      <StatusDot
                        tone={tone}
                        pulse={tone === "live"}
                        className={cn(
                          "absolute top-1/2 left-[8px] -translate-y-1/2 ring-2",
                          on ? "ring-card" : "ring-background",
                        )}
                      />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-baseline gap-1.5">
                          <span className="font-mono text-xs font-medium text-foreground tabular-nums">
                            {beijingTime(r.started_at)}
                          </span>
                          <span className="font-mono text-2xs text-faint tabular-nums">{duration(r)}</span>
                        </span>
                        <span className="mt-0.5 flex items-center gap-1.5 text-2xs">
                          <span className={cn("truncate", entryLabel.resolved ? "text-muted-foreground" : "font-mono text-faint")}>
                            {entryLabel.label}
                          </span>
                          {!current && (
                            <span className="flex-none font-mono text-2xs text-faint">
                              {shortId(r.revision_id, "r-")}
                            </span>
                          )}
                        </span>
                      </span>
                      {calmStatus ? (
                        <span className="flex-none text-2xs text-faint">{label}</span>
                      ) : (
                        <Badge tone={tone} dot={tone === "live"} className="flex-none">
                          {label}
                        </Badge>
                      )}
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
        if (!batch) return { plansByNode, skipsByNode };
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
        for (const skip of skips.items) {
          const intent = intents.get(skip.intent_id);
          if (!intent) continue;
          const group = skipsByNode.get(intent.node_id) ?? [];
          group.push({ ...skip, position: intent.position, environment: intent.environment });
          skipsByNode.set(intent.node_id, group);
        }
        return { plansByNode, skipsByNode };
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
  const drawerMeta = drawerResult ? describeResult(drawerResult) : undefined;
  const overviewFilter = drawerState.mode === "overview" ? drawerState.filter : "all";
  const overviewList =
    overviewFilter === "attention" && attentionResults.length > 0 ? attentionResults : list;
  const runStatusLabel =
    hasTrades && (run.status === "succeeded" || run.status === "partial") ? `计算${label}` : label;
  const entryDisplayName = entry?.kind === "trigger" ? entry.name : run.entry_id;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ContextStrip>
        <h2 className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs font-semibold">
          <span className="max-w-full truncate">
            入口 {entryDisplayName} · 轮次 <span className="font-mono">{shortId(run.run_id, "#")}</span>
          </span>
          <Badge tone={tone} dot={tone === "live" || tone === "ok"}>
            {runStatusLabel}
          </Badge>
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
        <p className="flex basis-full flex-wrap items-center gap-x-2.5 gap-y-0.5 text-2xs text-muted-foreground @6xl:order-2 @6xl:basis-auto [&>span]:whitespace-nowrap sm:[&>span+span]:border-l sm:[&>span+span]:border-border-soft sm:[&>span+span]:pl-2.5">
          <span className="font-mono tabular-nums">{beijingTime(run.started_at)} 开始</span>
          {run.ended_at && <span className="font-mono tabular-nums">{beijingTime(run.ended_at)} 结束 · 用时 {duration(run)}</span>}
          <span className="font-mono tabular-nums">截止 {beijingTime(run.deadline)}</span>
          <span className="hidden sm:inline">最长轮次 {run.run_seconds} 秒 · 实时结果 {run.result_seconds} 秒 · 计划 {run.plan_seconds} 秒</span>
        </p>
      </ContextStrip>
      <section aria-label="轮次原修订画布" className="relative min-h-0 flex-1">
        <Canvas
          graph={graph}
          kindName={kindName}
          formulas={runFormulas}
          selection={drawerResult ? { node: drawerResult.node_id, portId: drawerPortId } : undefined}
          summary={(id) => nodeSummary(nodes.find((n) => n.node_id === id)!.config, catalog)}
          overlay={overlay}
          highlight={pathHighlight}
          onSelect={(s) => {
            const rid = s && "node" in s ? byNode.get(s.node)?.result_id : undefined;
            if (rid) openDrawerFor(rid, s && "node" in s ? s.portId : undefined);
            else setDrawerState({ mode: "closed" });
          }}
        />
        {stockSearchQuery && (
          <div
            data-testid="stock-trace-panel"
            className="pointer-events-auto absolute top-3 left-3 z-20 flex max-h-[calc(100%-24px)] w-[min(420px,calc(100%-24px))] flex-col overflow-hidden rounded-lg border border-border bg-card/95 text-2xs shadow-popover backdrop-blur-xs"
          >
            <div className="flex flex-none items-center gap-2 border-b border-border-soft bg-inset/50 px-3 py-2">
              <Search aria-hidden className="size-3 text-muted-foreground" />
              <span className="font-semibold text-foreground">按股追溯：{stockSearchQuery}</span>
              {stockTraceQuery.error ? (
                <Badge tone="warn">读取失败</Badge>
              ) : activeStockTrace?.detail_state === "pruned" ? (
                <Badge tone="mute">已清理</Badge>
              ) : activeStockTrace?.detail_state === "empty" ? (
                <Badge tone="mute">当轮为空</Badge>
              ) : activeStockTrace ? (
                <Badge tone="live">{activeStockTrace.matches.length} 只命中</Badge>
              ) : null}
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="ml-auto h-5 px-1.5 text-2xs"
                onClick={() => {
                  setStockSearchInput("");
                  setStockSearchQuery("");
                }}
              >
                <X className="size-3" />
                关闭
              </Button>
            </div>
            <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto p-3">
              {stockTraceQuery.isLoading && !activeStockTrace && !stockTraceQuery.error && (
                <p className="text-muted-foreground">正在按冻结原修订读取轨迹…</p>
              )}
              {stockTraceQuery.error && (
                <Banner tone="fail" variant="inline" role="alert">
                  读取失败：{stockTraceQuery.error.problem.message}
                </Banner>
              )}
              {activeStockTrace?.detail_state === "pruned" && (
                <Banner tone="mute" variant="inline">
                  已清理：该轮次超过保留期限的非交易逐股中间明细已清理；各节点出口计数、集合统计分母及受保护交易依据仍完整保留。
                </Banner>
              )}
              {activeStockTrace?.detail_state === "empty" && (
                <Banner tone="mute" variant="inline">
                  当轮为空：本轮次未命中与「{activeStockTrace.query}」匹配的证券记录。
                </Banner>
              )}
              {activeStockTrace?.matches.map((match: StockTraceMatch) => (
                <div
                  key={`${match.security.market}.${match.security.code}`}
                  className="space-y-2 rounded-md border border-border-soft bg-inset/35 p-2.5"
                >
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-mono font-semibold text-foreground">
                      <SecurityLabel security={match.security} />
                    </span>
                    <span className="font-mono text-faint tabular-nums">
                      经过 {match.visited_node_ids.length} 节点 · {match.hops.length} 条记录
                    </span>
                    {match.protected && <Badge tone="ok">受保护交易依据</Badge>}
                  </div>
                  {match.hops.length > 0 && (
                    <ul className="space-y-1">
                      {match.hops.map((hop, idx) => (
                        <li
                          key={`${hop.result_id}-${hop.port_id ?? "end"}-${idx}`}
                          className="rounded border border-border-soft/70 bg-card px-2 py-1"
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-medium text-foreground">
                              {hop.node_name || kindName(hop.node_kind)}
                            </span>
                            {hop.port_id && (
                              <Badge tone="mute">{outputPortLabel(nodes.find((n) => n.node_id === hop.node_id), hop.port_id)}</Badge>
                            )}
                            {hop.rank != null && <span className="font-mono text-muted-foreground">第 {hop.rank} 名</span>}
                            {hop.score != null && <span className="font-mono text-muted-foreground">分 {hop.score}</span>}
                            {hop.watchlist_snapshot && (
                              <span className="font-mono text-muted-foreground">
                                入池价 {hop.watchlist_snapshot.entry_price ?? "不可算"}
                                {hop.watchlist_snapshot.entry_rank != null ? ` · 入池第 ${hop.watchlist_snapshot.entry_rank} 名` : ""}
                              </span>
                            )}
                          </div>
                          {hop.order_event && (
                            <p className="mt-0.5 font-mono text-muted-foreground">
                              委托事件：累计成交 {hop.order_event.cumulative_filled_shares} 股
                            </p>
                          )}
                          {hop.problem && <p className="mt-0.5 text-warn-text">{hop.problem.message}</p>}
                        </li>
                      ))}
                    </ul>
                  )}
                  {match.units.length > 0 && (
                    <div className="space-y-1.5 border-t border-border-soft pt-1.5">
                      {match.units.map((unit: UnitTradeTrace) => (
                        <div key={unit.unit_id} className="space-y-1 rounded border border-border-soft bg-card px-2 py-1.5">
                          <div className="flex items-center gap-1.5">
                            <span className="font-medium text-foreground">{unitLabel(unit.unit_id, catalog)}</span>
                            <EnvironmentPill environment={unit.environment} />
                            <span className="font-mono text-faint">
                              计划 {unit.plans.length} · 原单 {unit.orders.length} · 成交 {unit.fills.length}
                            </span>
                          </div>
                          {unit.plans.map((plan) => (
                            <p key={plan.plan_id} className="font-mono text-body">
                              {plan.action} · {plan.side === "buy" ? "买" : "卖"} {plan.shares} 股 @ {plan.limit_price}
                              （{plan.current_shares} → {plan.target_shares}）· {PLAN_OUTCOME[plan.status]}
                            </p>
                          ))}
                          {unit.skips.map((skip) => (
                            <p key={skip.intent_id} className="text-muted-foreground">
                              跳过（{skip.node_name}）：{skip.reason}
                            </p>
                          ))}
                          {unit.orders.map((ord) => (
                            <p key={ord.order_id} className="font-mono text-muted-foreground">
                              原单 {shortId(ord.order_id)} · 已成 {ord.filled_shares} 股 · {ord.termination}
                            </p>
                          ))}
                          {unit.fills.map((fill) => (
                            <p key={fill.fill_id} className="font-mono text-muted-foreground">
                              成交 {fill.shares} 股 · 金额 {fill.amount}
                            </p>
                          ))}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ))}
              {activeStockTrace && activeStockTrace.formula_snapshots.length > 0 && (
                <div className="border-t border-border-soft pt-2 text-2xs text-muted-foreground">
                  <span className="font-medium text-foreground">冻结公式快照：</span>
                  {activeStockTrace.formula_snapshots.map((snap) => snap.definition.name).join("、")}
                </div>
              )}
            </div>
          </div>
        )}
        {!stockSearchQuery && tracedSubject && (
          <div className="pointer-events-auto absolute top-3 left-3 z-20 flex items-center gap-2 rounded-lg border border-border-soft bg-card/95 px-2.5 py-1.5 text-2xs shadow-control backdrop-blur-xs">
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
        )}
      </section>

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
                className="inline-flex h-7 items-center gap-1.5 rounded-md border border-border-soft bg-inset px-2 text-2xs font-medium text-body transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:px-2.5"
              >
                <AlertTriangle aria-hidden className="size-3.5" />
                <span className="hidden sm:inline">需关注</span>
                <span className="font-mono font-semibold tabular-nums">{attentionResults.length}</span>
              </button>
            </Tip>
          </div>
        )}
      </div>

      <Sheet open={drawerOpen} onOpenChange={(open) => !open && setDrawerState({ mode: "closed" })}>
        <SheetContent
          className={cn(
            "transition-[width] duration-200",
            drawerWide ? "w-[min(1260px,96vw)]" : "w-[min(920px,92vw)]",
          )}
        >
          {drawerState.mode === "overview" ? (
            <>
              <SheetHeader showClose={false} className="bg-card px-5 py-3">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <SheetTitle>本轮节点总览</SheetTitle>
                      <Badge tone={tone} dot={tone === "live" || tone === "ok"}>
                        {runStatusLabel}
                      </Badge>
                    </div>
                    <SheetDescription className="mt-0.5 font-mono tabular-nums">
                      入口 {entryDisplayName} · 轮次 {shortId(run.run_id, "#")} · 截止 {beijingTime(run.deadline)} · {ok}/{list.length}
                    </SheetDescription>
                  </div>
                  <div className="flex flex-none items-center gap-2">
                    {attentionResults.length > 0 && (
                      <Tabs
                        value={overviewFilter}
                        onValueChange={(next) =>
                          setDrawerState({ mode: "overview", filter: next as "all" | "attention" })
                        }
                      >
                        <TabsList aria-label="总览筛选">
                          <TabsTrigger value="all" className="h-6 py-0">
                            全部 {list.length}
                          </TabsTrigger>
                          <TabsTrigger value="attention" className="h-6 py-0">
                            需关注 {attentionResults.length}
                          </TabsTrigger>
                        </TabsList>
                      </Tabs>
                    )}
                    {drawerWidthToggle}
                    <SheetClose
                      aria-label="关闭抽屉"
                      className="grid size-7 flex-none place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    >
                      <X className="size-4" />
                    </SheetClose>
                  </div>
                </div>
              </SheetHeader>
              <SheetBody className="flex flex-col bg-background">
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
                              <Badge tone={meta.badgeTone} dot={meta.badgeTone === "live" || meta.badgeTone === "ok"}>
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
                                        ? "border-border-soft bg-inset text-body"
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
                                    meta.outcomeTone === "warn" && "text-body",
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
              </SheetBody>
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
                <SheetClose
                  aria-label="关闭抽屉"
                  className="grid size-7 flex-none place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <X className="size-4" />
                </SheetClose>
              </div>

              <SheetHeader showClose={false} className="bg-card px-3 py-2 sm:px-5 sm:py-2.5">
                <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 sm:gap-x-5 sm:gap-y-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      {drawerMeta.kind && (
                        <KindIcon kind={drawerMeta.kind} action={drawerMeta.tradeAction} className="size-6 flex-none" />
                      )}
                      <SheetTitle>{kindOf(drawerResult.node_id)} · 成员明细</SheetTitle>
                      <Badge tone={drawerMeta.badgeTone} dot={drawerMeta.badgeTone === "live" || drawerMeta.badgeTone === "ok"}>
                        {drawerMeta.badgeLabel}
                      </Badge>
                    </div>
                    <SheetDescription className="mt-0.5 truncate">
                      {branches.length > 1 && activeBranchName ? `${activeBranchName} · ` : ""}
                      步骤 {String(Math.max(drawerIndex, 0) + 1).padStart(2, "0")}/{String(branchList.length).padStart(2, "0")} · 轮次 {shortId(run.run_id, "#")} · 截止 {beijingTime(drawerResult.deadline)}
                      {drawerResult.deadline_reason ? `（${drawerResult.deadline_reason}）` : ""}
                      {drawerMeta.summary ? ` · ${drawerMeta.summary}` : ""}
                    </SheetDescription>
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
                          <b className="font-sans text-xs font-semibold text-foreground tabular-nums">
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
                      <div className="flex flex-col gap-1.5">
                        {drawerMeta.plans.map((plan) => (
                          <div
                            key={plan.plan_id}
                            className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md border border-border-soft bg-inset px-2.5 py-1.5 text-2xs"
                          >
                            <EnvironmentPill environment={plan.environment} />
                            <span className="font-medium text-foreground">
                              {unitLabel(plan.position.unit_id, catalog)}
                            </span>
                            <span className="text-body">
                              {TRADE_ACTION_LABEL[plan.action ?? plan.side]}→{SIDE[plan.side]}{" "}
                              <SecurityLabel security={plan.position.security} />
                            </span>
                            <span className="font-mono text-muted-foreground">
                              {shares(plan.current_shares ?? 0)}→{shares(plan.target_shares ?? plan.shares)} 股（差额{" "}
                              {(plan.delta_shares ?? 0) >= 0 ? "+" : ""}
                              {shares(plan.delta_shares ?? plan.shares)}） · {decimal(plan.limit_price)} 元 ×{" "}
                              {shares(plan.shares)} 股 · 费 {yuan(plan.estimated_fee)} 元
                            </span>
                            {(plan.source_node_ids?.length ?? 0) > 1 && (
                              <span className="text-2xs text-muted-foreground">
                                合并来源：{plan.source_node_ids.join("、")}
                              </span>
                            )}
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
              </SheetHeader>
              <SheetBody className="flex flex-col overflow-hidden">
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
              </SheetBody>
            </>
          ) : null}
        </SheetContent>
      </Sheet>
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
  const members = useQuery({
    ...workbenchQueryOptions({
      queryKey: [
        ...queryKeys.runs.members(
          result.run_id,
          result.node_id,
          result.result_id,
          multiPort ? resolvedPortId : undefined,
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
        const page =
          multiPort && resolvedPortId
            ? await api.portMembers(result.run_id, result.node_id, resolvedPortId, kind, { offset, limit }, s)
            : await api.members(result.result_id, kind, { offset, limit }, s);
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
    const args = d.parameters.map((p) => sn.use.parameters[p.name] ?? p.default);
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
      if (cond.kind === "formula" && sameUse(cond.use, sn.use) && cond.comparisons[output]) {
        return { comparison: cond.comparisons[output], index };
      }
      if (cond.kind === "compare" && cond.left.kind === "formula" && cond.left.output === output && sameUse(cond.left.use, sn.use)) {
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
      const use = t.use ?? (t.value?.kind === "formula" ? t.value.use : null);
      return Boolean(use && use.outputs.includes(output) && sameUse(use, sn.use));
    });
    if (!term) return undefined;
    const dir = term.direction === "descending" ? "↓" : "↑";
    return sortConfig.method === "weighted" ? `${dir} 权${term.weight}` : dir;
  };
  const scalarHint = (field: "rank" | "score"): string | undefined => {
    if (!activeRouteRule) return undefined;
    const rules = activeLeafConditions
      .filter(
        (c): c is Extract<RouteLeafCondition, { kind: "compare" }> =>
          c.kind === "compare" && isScalarFieldRef(c.left as NumericOperand) === field,
      )
      .map((c) => comparisonLabel(c.comparison, resolvedSnaps));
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
    ? activeRouteRule.condition.items.map((cond, idx) => `条件${idx + 1}：${conditionLabel(cond, snaps.data)}`)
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
              <span className="inline-flex h-6 items-center gap-1.5 rounded-md border border-border-soft bg-inset/70 px-2 text-2xs font-medium text-foreground">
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
                <TabsList aria-label="输出端口">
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
                          "h-6 gap-1 py-0",
                          portKnown && p.total === 0 && "opacity-65",
                          p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && p.total > 0 && "text-body",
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
              <TabsList aria-label="成员分类">
                {tabs.map((r) => (
                  <TabsTrigger key={r} value={r} className="h-6 py-0">
                    {memberTabLabel(nodeKind, r, activePort ?? result)}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          ) : (
            <span className="text-2xs font-medium text-muted-foreground tabular-nums">
              {memberTabLabel(nodeKind, kind, activePort ?? result)}
            </span>
          )}
          <div className="ml-auto flex items-center gap-2">
            {isSwimlaneScoped && (
              <DropdownMenu>
                <DropdownMenuTrigger
                  aria-label="切换其他出口"
                  className="inline-flex h-6 cursor-pointer items-center gap-1 rounded-md px-2 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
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
                          className="flex cursor-pointer items-center justify-between gap-3 rounded-md px-2.5 py-1.5 text-xs text-body outline-none select-none transition-colors data-highlighted:bg-overlay/[.06]"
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
                  className="h-6.5 pr-6 pl-7 text-2xs"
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
                  const hint = cmp ? comparisonLabel(cmp, resolvedSnaps, signal) : sortMeta;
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
                    "cursor-pointer tabular-nums transition-colors even:bg-overlay/[.012] hover:bg-inset/70 [&>td]:h-9 [&>td]:whitespace-nowrap [&>td]:border-b [&>td]:border-border-soft [&>td]:px-3 [&>td]:text-right sm:[&>td]:px-4 [&:last-child>td]:border-b-0",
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
                          .map((item, idx) => evaluationMeasurementText(item, condNodes[idx], resolvedSnaps))
                          .filter((x): x is string => x !== null);
                        return (
                          <Tip
                            content={
                              <div className="space-y-0.5 whitespace-pre-line">
                                {items
                                  .map((item, idx) => {
                                    const meas = evaluationMeasurementText(item, condNodes[idx], resolvedSnaps);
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
                                            ? "border-border-soft bg-muted text-body"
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
                    const status = leaf?.kind === "formula" ? leaf.outputs?.[o.name] : leaf?.status;
                    const matched = status === "matched" ? true : status === "not_matched" ? false : undefined;
                    const isBoolSignal = signal && typeof v === "number";
                    const text = isBoolSignal ? (v !== 0 ? "是" : "否") : num(v);
                    const tipValue = isBoolSignal ? text : String(v);
                    const tip =
                      v == null
                        ? undefined
                        : reference && status
                          ? `${tipValue}（${comparisonLabel(reference.comparison, resolvedSnaps, signal)}：${EVAL_STATUS_LABEL[status]}）`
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
                              {unitLabelWithType(o.unit_id, catalog)} · {SIDE[o.side]} {o.order_price}元 · 成{shares(o.filled_shares)}/报{shares(o.order_shares)}/余{shares(o.remaining_shares)} · 等待{Math.round(o.wait_seconds)}s · {shortId(o.order_id, "O-")}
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
