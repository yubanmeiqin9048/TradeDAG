/**
 * 工作流工作室：以图为中心，查看运行与编辑图是同一个工作室的两种模式。
 * - 运行模式：左侧主区是轮次上下文条 → 画布 → 节点结果面板（支持行内展开与右侧宽屏抽屉）；右栏是触发入口控制与轮次历史。
 *   选中轮次时画布与结果取自该轮次的原修订；尚无轮次时画布展示当前修订。
 * - 编辑模式：主区换成图编辑器（节点面板 | 画布 | 检查器），以当前修订为底稿。
 * 轮次按北京日期分组、可按入口筛选，默认选中最新一轮，节点结果沿管线顺序展示并可展开成员。
 * 深链：#/workflows/{workflow_id}/runs/{run_id}、#/workflows/{workflow_id}/edit。
 */
import {
  Activity,
  AlertTriangle,
  Archive,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Clock,
  Copy,
  Ellipsis,
  GitBranch,
  History,
  Layers,
  LayoutGrid,
  Maximize2,
  Minimize2,
  PanelRightClose,
  PanelRightOpen,
  Pause,
  Pencil,
  PenLine,
  Play,
  Plus,
  RotateCcw,
  Search,
  Shield,
  ShieldCheck,
  ShieldOff,
  SlidersHorizontal,
  Table2,
  Workflow as WorkflowIcon,
  X,
  Zap,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";

import { ApiError } from "@/api/client";
import {
  api,
  type EntryOverview,
  type FormulaSnapshot,
  type GraphNode,
  type Member,
  type NodeResult,
  type NodeType,
  type Page,
  type Plan,
  type PlanningSkip,
  type Revision,
  type Run,
  type ScheduleSkip,
  type Workflow,
} from "@/api/resources";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { CopyableId } from "@/components/ui/copy-button";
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
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { isUncertain, useAction, useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, parseRoute } from "@/hooks/use-route";
import { beijingDateTime, beijingTime, shares, shortId } from "@/lib/format";
import { reachableNodes, type Comparison, type FormulaUse } from "@/lib/graph";
import { nodeSummary, SET_LABEL, SORT_LABEL, strategyLabel, unitLabel, type SummaryCatalog } from "@/lib/node-summary";
import {
  pipelineStepLabel,
  pricingText,
  RESULT_STATUS,
  RUN_STATUS,
  resultCountText,
  sessionsText,
  type Tone,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

import { GraphEditor, type LeaveGuard } from "./graph-editor";
import { Canvas, KindIcon, type Overlay } from "./graph-editor/canvas";

const TONE_DOT: Record<Tone, string> = {
  live: "bg-info",
  ok: "bg-ok",
  warn: "bg-warn",
  fail: "bg-destructive",
  mute: "bg-faint",
};

function scheduleText(schedule: EntryOverview["schedule"]) {
  switch (schedule.mode) {
    case "manual": return "仅手动";
    case "daily": return `交易日 ${schedule.at}`;
    case "interval": return `交易日每 ${schedule.seconds} 秒 · ${schedule.windows.map(w => w.start + "–" + w.end).join("、")}`;
  }
}

function skipReason(skip: ScheduleSkip) {
  switch (skip.reason) {
    case "busy": return "入口忙";
    case "calendar_unknown": return "无法确认交易日历";
    case "check_elapsed": return "检查已跨过预定整秒";
  }
}

function parseWorkflowHash() {
  const r = parseRoute(window.location.hash);
  return {
    workflow: r.route === "workflows" ? r.workflowId : undefined,
    run: r.route === "workflows" ? r.runId : undefined,
    edit: r.route === "workflows" ? r.workflowEdit : false,
  };
}

function useDeepLink(props?: { workflowId?: string; runId?: string; editing?: boolean }) {
  const [link, setLink] = useState(parseWorkflowHash);
  useEffect(() => {
    const on = () => setLink(parseWorkflowHash());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  if (props && (props.workflowId !== undefined || props.runId !== undefined || props.editing !== undefined)) {
    return {
      workflow: props.workflowId,
      run: props.runId,
      edit: Boolean(props.editing),
    };
  }
  return link;
}

function go(workflow?: string, run?: string, edit = false) {
  const tail = edit ? "/edit" : run ? `/runs/${run}` : "";
  navigateHash(`#/workflows${workflow ? `/${workflow}${tail}` : ""}`);
}

/** 调度状态与提交授权分开表达（PRODUCT 原则 4）。 */
function scheduleState(w: Workflow): [string, Tone] {
  if (w.archived) return ["已归档", "mute"];
  return w.paused ? ["已暂停", "warn"] : ["调度中", "ok"];
}

function submissionState(entries: EntryOverview[]): [string, Tone] {
  const allowed = entries.filter((entry) => entry.authorized).length;
  if (!allowed) return ["全禁止", "mute"];
  return allowed === entries.length ? ["全允许", "ok"] : ["部分允许", "warn"];
}

export function WorkflowsPage(props?: { workflowId?: string; runId?: string; editing?: boolean }) {
  const workflows = usePoll((s) => api.workflows({ limit: 200 }, s), [], { topics: ["workflows"] });
  const link = useDeepLink(props);
  const [showArchived, setShowArchived] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  // 编辑模式下由图编辑器登记，切换工作流前若有未保存修改则通过 AlertDialog 确认。
  const leaveGuard = useRef<LeaveGuard | null>(null);
  const all = workflows.data?.items ?? [];
  const list = all.filter(
    (w) => showArchived || !w.archived || w.workflow_id === link.workflow,
  );
  const archivedCount = all.filter((w) => w.archived).length;
  const current = all.find((w) => w.workflow_id === link.workflow) ?? list[0];

  const guarded = (proceed: () => void) => {
    if (leaveGuard.current) leaveGuard.current(proceed);
    else proceed();
  };

  const switcher = (
    <WorkflowSwitcher
      list={list}
      current={current}
      archivedCount={archivedCount}
      showArchived={showArchived}
      onShowArchived={setShowArchived}
      poll={workflows}
      onSelect={(w) => guarded(() => go(w.workflow_id))}
      onCreate={() => setCreateOpen(true)}
    />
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
        workflows.refresh();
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
          onChanged={workflows.refresh}
          switcher={switcher}
          leaveGuard={leaveGuard}
        />
        {createDialog}
      </>
    );
  }
  return (
    <>
      <Studio>
        <header className="flex h-14 flex-none items-center gap-3 border-b px-4">{switcher}</header>
        {workflows.loading ? (
          <StudioBodySkeleton />
        ) : workflows.error ? (
          <div className="grid flex-1 place-items-center p-6">
            <EmptyState
              tone="warn"
              title="工作流列表读取失败"
              description={workflows.error.problem.message}
              action={
                <Button size="sm" onClick={workflows.refresh}>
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

/** 工作室外框：全出血铺满工作区，告别卡片套卡片，给画布最大视野。 */
function Studio({ children }: { children: ReactNode }) {
  return (
    <div className="flex h-full min-h-[600px] flex-col bg-inset">
      {children}
    </div>
  );
}

/** 工作流首屏加载骨架：模拟顶部控制坞、中央画布与右侧轮次时间轴。 */
function StudioBodySkeleton() {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex flex-none gap-3 border-b bg-card/80 px-5 py-3">
        <Skeleton className="h-[74px] flex-1 rounded-xl" />
        <Skeleton className="hidden h-[74px] flex-1 rounded-xl xl:block" />
      </div>
      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)_276px]">
        <div className="flex flex-col">
          <div className="relative flex flex-1 items-center justify-center gap-6 p-8">
            <Skeleton className="absolute top-4 left-4 h-10 w-80 rounded-xl" />
            <Skeleton className="h-14 w-44 rounded-xl" />
            <Skeleton className="h-0.5 w-10" />
            <Skeleton className="h-14 w-44 rounded-xl" />
            <Skeleton className="h-0.5 w-10" />
            <Skeleton className="h-14 w-44 rounded-xl" />
          </div>
          <div className="border-t bg-card p-4">
            <Skeleton className="mb-3 h-4 w-28" />
            <div className="space-y-2.5">
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-full" />
            </div>
          </div>
        </div>
        <aside className="flex flex-col gap-3 border-l bg-card p-4">
          <Skeleton className="h-4 w-24" />
          <div className="space-y-2">
            <Skeleton className="h-11 w-full rounded-lg" />
            <Skeleton className="h-11 w-full rounded-lg" />
            <Skeleton className="h-11 w-full rounded-lg" />
            <Skeleton className="h-11 w-full rounded-lg" />
          </div>
        </aside>
      </div>
    </div>
  );
}

/** 顶栏左侧的工作流切换器（Radix Popover）：带搜索过滤、状态概览、新建弹窗入口与归档开关。 */
function WorkflowSwitcher({
  list,
  current,
  archivedCount,
  showArchived,
  onShowArchived,
  poll,
  onSelect,
  onCreate,
}: {
  list: Workflow[];
  current?: Workflow;
  archivedCount: number;
  showArchived: boolean;
  onShowArchived: (v: boolean) => void;
  poll: { error: ApiError | undefined; loading: boolean };
  onSelect: (w: Workflow) => void;
  onCreate: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const filtered = needle ? list.filter((w) => w.name.toLowerCase().includes(needle)) : list;

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setQuery("");
      }}
    >
      <PopoverTrigger asChild>
          <button
          type="button"
          aria-label="切换工作流"
          className="-ml-1.5 flex min-w-0 items-center gap-2 rounded-lg py-1 pr-2 pl-1.5 transition-colors hover:bg-overlay/[.04] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        >
          <span className="grid size-7 flex-none place-items-center rounded-lg border border-primary/25 bg-primary/10 text-info">
            <WorkflowIcon className="size-3.5" />
          </span>
          <span className="max-w-[190px] truncate text-sm font-semibold">{current?.name ?? "工作流"}</span>
          <ChevronDown aria-hidden className={cn("size-3.5 flex-none text-faint transition-transform", open && "rotate-180")} />
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-80 p-0">
        <div className="flex h-10 items-center gap-2 border-b px-3">
          <span className="text-xs font-semibold">工作流</span>
          <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 font-mono text-2xs text-muted-foreground">
            {list.length}
          </span>
          <Button
            size="sm"
            variant="ghost"
            className="ml-auto h-6 px-2"
            onClick={() => {
              setOpen(false);
              onCreate();
            }}
          >
            <Plus />
            新建
          </Button>
        </div>
        {list.length > 3 && (
          <div className="relative border-b p-2">
            <Search aria-hidden className="pointer-events-none absolute top-1/2 left-4 size-3.5 -translate-y-1/2 text-faint" />
            <Input
              aria-label="搜索工作流"
              placeholder="按名称筛选…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="h-7 pl-7 text-2xs"
            />
          </div>
        )}
        <ul className="max-h-80 overflow-y-auto py-1">
          {filtered.map((w) => {
            const on = current?.workflow_id === w.workflow_id;
            const [sched, schedTone] = scheduleState(w);
            return (
              <li key={w.workflow_id}>
                <button
                  type="button"
                  aria-current={on || undefined}
                  onClick={() => {
                    setOpen(false);
                    onSelect(w);
                  }}
                  className={cn(
                    "flex w-full items-center gap-2.5 px-3 py-2 text-left transition-colors hover:bg-overlay/[.04]",
                    on && "bg-primary/[.06]",
                    w.archived && "opacity-60",
                  )}
                >
                  <i aria-hidden className={cn("size-1.5 flex-none rounded-full", TONE_DOT[schedTone])} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-xs font-medium">{w.name}</span>
                    <span className="block text-2xs text-faint">{sched}</span>
                  </span>
                  {on && <Check aria-hidden className="size-3.5 flex-none text-info" />}
                </button>
              </li>
            );
          })}
        </ul>
        <PollStatus
          poll={poll}
          compact
          empty={needle ? "没有匹配的工作流" : "尚无工作流 · 点右上角「新建」创建"}
          count={filtered.length}
        />
        {archivedCount > 0 && (
          <Label className="flex cursor-pointer items-center gap-2 border-t px-3 py-2 text-2xs font-normal text-faint hover:text-muted-foreground">
            <Checkbox
              className="size-3.5"
              checked={showArchived}
              onCheckedChange={(v) => onShowArchived(v === true)}
            />
            显示已归档（{archivedCount}）
          </Label>
        )}
      </PopoverContent>
    </Popover>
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
  useEffect(() => {
    if (open) {
      setName(initial);
      save.reset();
    }
    // 仅在弹窗打开或初始名变更时重置草稿。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initial]);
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

/** 「更多」操作菜单（Radix DropdownMenu）：低频与危险操作分层收纳。 */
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
      <DropdownMenuTrigger asChild>
        <Button size="sm" variant="ghost" className="w-7 px-0" aria-label="更多操作">
          <Ellipsis />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {normal.map((it) => (
          <DropdownMenuItem key={it.label} disabled={it.disabled} onSelect={it.onSelect}>
            {it.icon}
            {it.label}
          </DropdownMenuItem>
        ))}
        {normal.length > 0 && dangerous.length > 0 && <DropdownMenuSeparator />}
        {dangerous.map((it) => (
          <DropdownMenuItem key={it.label} danger disabled={it.disabled} onSelect={it.onSelect}>
            {it.icon}
            {it.label}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** 顶栏中部的模式切换（基于 Radix ToggleGroup）：运行（画布 + 结果 + 入口与轮次）与编辑图。 */
function ModeSwitch({ editing, disabled, onRun, onEdit }: {
  editing: boolean;
  disabled: boolean;
  onRun: () => void;
  onEdit: () => void;
}) {
  const item =
    "flex h-6 items-center gap-1.5 rounded-[5px] px-2.5 text-2xs font-medium [&_svg]:size-3.5 data-[state=on]:shadow-xs data-[state=on]:ring-border";
  return (
    <ToggleGroup
      type="single"
      aria-label="工作室模式"
      value={editing ? "edit" : "run"}
      className="h-7 rounded-md"
      onValueChange={(next) => {
        if (next === "run" && editing) onRun();
        if (next === "edit" && !editing) onEdit();
      }}
    >
      <ToggleGroupItem value="run" className={item}>
        <Activity />运行
      </ToggleGroupItem>
      <ToggleGroupItem value="edit" disabled={disabled && !editing} className={item}>
        <Pencil />编辑图
      </ToggleGroupItem>
    </ToggleGroup>
  );
}

function WorkflowStudio({
  wf,
  runId,
  editing,
  onChanged,
  switcher,
  leaveGuard,
}: {
  wf: Workflow;
  runId?: string;
  /** 由深链 #/workflows/{id}/edit 决定，刷新或收藏后仍回到编辑状态。 */
  editing: boolean;
  onChanged: () => void;
  /** 顶栏左侧的工作流切换器。 */
  switcher: ReactNode;
  /** 编辑器登记的离开守卫，切换模式或工作流前调用。 */
  leaveGuard: RefObject<LeaveGuard | null>;
}) {
  const id = wf.workflow_id;
  const nodeTypes = usePoll((s) => api.nodeTypes(s), []);
  const strategies = usePoll((s) => api.strategies(s), []);
  const units = usePoll((s) => api.units({ limit: 200 }, s), [], { topics: ["account"] });
  const runs = usePoll((s) => api.workflowRuns(id, { limit: 50 }, s), [id], { topics: ["runs"] });
  const action = useAction(api.workflowAction);
  const authorization = useAction(async (next: boolean, entry?: EntryOverview) =>
    entry ? api.authorizeEntry(id, entry.entry_id, next) : api.authorizeWorkflow(id, next),
  );
  const entries = usePoll(
    (s) => allPages((offset) => api.entries(id, { offset, limit: 100 }, s)),
    [id, wf.revision_id],
    { topics: ["workflows", "runs"] },
  );
  const [form, setForm] = useState<"rename" | "copy">();
  const [confirmState, setConfirmState] = useState<"archive" | "authorize-all" | EntryOverview>();
  const [entryFilter, setEntryFilter] = useState<string>();
  const [entriesOpen, setEntriesOpen] = useState(true);
  const [runsOpen, setRunsOpen] = useState(true);
  const kindName = (kind: string) =>
    nodeTypes.data?.find((t) => t.kind === kind)?.name ?? kind;
  const catalog: NodeCatalog = {
    strategies: strategies.data ?? [],
    units: units.data?.items ?? [],
  };
  const runList = runs.data?.items ?? [];
  // 无深链时默认看最新一轮（列表按开始时间倒序）。
  const listedRun = runList.find((r) => r.run_id === runId);
  const selectedRun = usePoll(
    (s) => (runId && !listedRun ? api.run(runId, s) : Promise.resolve(undefined)),
    [runId, listedRun?.run_id],
    { topics: ["runs"] },
  );
  const fetchedRun = selectedRun.data;
  // 无深链时只在最近一轮使用当前修订时默认展示它；图已改过则展示当前修订画布，
  // 让「运行」与「编辑图」看到的是同一份图，旧修订轮次需从右侧列表明确选择。
  const latest = runList[0];
  const staleLatest = !runId && latest && latest.revision_id !== wf.revision_id ? latest : undefined;
  const currentRun = runId
    ? listedRun ?? (fetchedRun?.run_id === runId && fetchedRun.workflow_id === id ? fetchedRun : undefined)
    : staleLatest
      ? undefined
      : latest;
  const [sched, schedTone] = scheduleState(wf);
  const entryList = entries.data?.items ?? [];
  const hasAllowedEntry = entryList.some((entry) => entry.authorized);
  const hasBlockedEntry = entryList.some((entry) => !entry.authorized);
  const permissionKnown = !!entries.data && !entries.error;
  const [submission, submissionTone] = permissionKnown
    ? submissionState(entryList)
    : [entries.error ? "读取失败" : "读取中…", "mute"] as const;
  const canChangeSubmission = permissionKnown && !authorization.pending;
  const confirmEntry = typeof confirmState === "object" ? confirmState : undefined;
  // 轮次列表用入口名称代替内部身份；已从当前修订删除的入口回退显示原身份。
  const entryNames = new Map(entries.data?.items.map((e) => [e.entry_id, e.name]));
  const shownRuns = entryFilter ? runList.filter((r) => r.entry_id === entryFilter) : runList;
  const guarded = (proceed: () => void) => {
    if (leaveGuard.current) leaveGuard.current(proceed);
    else proceed();
  };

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

  const runAuthorize = async (next: boolean, entry?: EntryOverview): Promise<void> => {
    if (await authorization.run(next, entry)) {
      entries.refresh();
      onChanged();
      toast.success(
        entry ? (next ? "已允许入口提交" : "已禁止入口提交") : (next ? "已允许全部入口提交" : "已禁止全部入口提交"),
        entry?.name ?? wf.name,
      );
    }
  };

  const topBar = (
    <header className="flex h-[52px] flex-none items-center gap-2 border-b bg-card px-4">
      <div className="flex min-w-0 items-center gap-2">
        {switcher}
        <Badge tone={schedTone} dot>{sched}</Badge>
        {!wf.archived && <Badge tone={submissionTone}>{`提交：${submission}`}</Badge>}
        <CopyableId
          value={wf.revision_id}
          label="修订编号"
          display={
            <span className="inline-flex items-center gap-1">
              <GitBranch aria-hidden className="size-3" />
              {shortId(id, "W-")} · {shortId(wf.revision_id, "r-")}
            </span>
          }
          className="hidden 2xl:inline-flex"
        />
      </div>
      <div className="ml-auto flex flex-none items-center gap-1.5">
        <ModeSwitch
          editing={editing}
          disabled={wf.archived}
          onRun={() => editing && guarded(() => go(id))}
          onEdit={() => !editing && go(id, undefined, true)}
        />
        <span className="mx-0.5 h-4 w-px bg-border" aria-hidden />
        {wf.archived ? (
          <Button size="sm" variant="secondary" disabled={action.pending} onClick={() => runAction("restore")}>
            <RotateCcw />
            恢复工作流
          </Button>
        ) : (
          <>
            <Button
              size="sm"
              variant="ghost"
              disabled={action.pending}
              onClick={() => runAction(wf.paused ? "resume" : "pause")}
            >
              {wf.paused ? <Play /> : <Pause />}
              {wf.paused ? "恢复调度" : "暂停调度"}
            </Button>
            {hasAllowedEntry && hasBlockedEntry ? (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button size="sm" variant="ghost" disabled={!canChangeSubmission}>
                    <Shield />
                    提交许可
                    <ChevronDown className="size-3 text-faint" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => setConfirmState("authorize-all")}>
                    <ShieldCheck />
                    全部允许提交
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => runAuthorize(false)}>
                    <ShieldOff />
                    全部禁止提交
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            ) : hasBlockedEntry ? (
              <Button
                size="sm"
                variant="ghost"
                disabled={!canChangeSubmission}
                onClick={() => setConfirmState("authorize-all")}
              >
                <ShieldCheck />
                全部允许提交
              </Button>
            ) : hasAllowedEntry ? (
              <Button
                size="sm"
                variant="ghost"
                disabled={!canChangeSubmission}
                onClick={() => runAuthorize(false)}
              >
                <ShieldOff />
                全部禁止提交
              </Button>
            ) : null}
          </>
        )}
        {!editing && (
          <>
            <span className="mx-0.5 h-4 w-px bg-border" aria-hidden />
            <Tip content={entriesOpen ? "收起顶部触发入口栏，扩大画布视野" : "展开触发入口控制栏"}>
              <Button
                size="sm"
                variant="ghost"
                aria-pressed={entriesOpen}
                onClick={() => setEntriesOpen((v) => !v)}
                className={cn(entriesOpen && "bg-overlay/[.04] text-foreground")}
              >
                <Zap className="text-warn-fg" />
                入口
                {entries.data && (
                  <span className="font-mono text-2xs text-muted-foreground">{entries.data.total}</span>
                )}
              </Button>
            </Tip>
            <Tip content={runsOpen ? "收起右侧轮次时间轴" : "展开右侧轮次时间轴"}>
              <Button
                size="sm"
                variant="ghost"
                aria-label={runsOpen ? "收起轮次栏" : "展开轮次栏"}
                aria-pressed={runsOpen}
                onClick={() => setRunsOpen((v) => !v)}
                className={cn("w-7 px-0", runsOpen && "bg-overlay/[.04] text-foreground")}
              >
                {runsOpen ? <PanelRightClose /> : <PanelRightOpen />}
              </Button>
            </Tip>
          </>
        )}
        <MoreMenu
          items={[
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
            <Button size="sm" variant="ghost" className="h-6 border-warn/30 text-warn-fg hover:bg-warn/10" disabled={action.pending} onClick={() => runAction("resume")}>
              <Play />
              恢复调度
            </Button>
          }
        >
          已暂停：不按计划触发，也不能立即运行。恢复调度后即可运行。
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
        open={confirmState === "authorize-all" || !!confirmEntry}
        onOpenChange={(open) => !open && setConfirmState(undefined)}
        tone="warn"
        title={confirmEntry ? `允许入口「${confirmEntry.name}」提交？` : `允许「${wf.name}」的全部入口提交？`}
        description={`${confirmEntry ? "此入口" : "此工作流的所有入口"}后续触发的轮次可生成交易计划；自动提交节点可直接发送原单，人工确认节点仍需确认。此操作不会恢复已暂停的调度或入口。`}
        confirmLabel="确认允许提交"
        pending={authorization.pending}
        onConfirm={() => runAuthorize(true, confirmEntry)}
      />
    </>
  );

  if (editing) {
    return (
      <>
        <Studio>
          {topBar}
          {banners}
          <CurrentGraph wf={wf} editing={!wf.archived} nodeTypes={nodeTypes.data} kindName={kindName}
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
        {/* 顶部紧凑「触发入口控制坞」：1–2 个入口单行等分；>2 个入口默认单行横向滚动不挤压画布，支持一键展开网格。 */}
        {entriesOpen && (
          <EntryDock
            wf={wf}
            entries={entries}
            entryList={entryList}
            canChangeSubmission={canChangeSubmission}
            onSubmissionChange={(entry, next) => {
              if (next) setConfirmState(entry);
              else void runAuthorize(false, entry);
            }}
            onOpenEdit={() => go(id, undefined, true)}
            onRun={(run) => {
              runs.refresh();
              go(id, run.run_id);
            }}
          />
        )}

        <div className={cn("grid min-h-0 flex-1", runsOpen ? "grid-cols-[minmax(0,1fr)_276px]" : "grid-cols-1")}>
          <div className="flex min-h-0 min-w-0 flex-col">
            {currentRun ? (
              <RunHistory key={currentRun.run_id} run={currentRun} kindName={kindName} catalog={catalog}
                currentRevisionId={wf.revision_id} />
            ) : runId ? (
              <div className="grid flex-1 place-items-center p-6">
                {selectedRun.loading ? (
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
            ) : runs.loading ? (
              <RunSkeleton />
            ) : (
              <CurrentGraph wf={wf} editing={false} nodeTypes={nodeTypes.data} kindName={kindName}
                catalog={catalog} onSaved={onChanged} leaveGuard={leaveGuard} staleLatest={staleLatest} />
            )}
          </div>

          {runsOpen && (
            <aside aria-label="轮次时间轴" className="flex min-h-0 flex-col border-l bg-card">
              <PanelHeader
                title="轮次时间轴"
                count={runs.data && (runs.data.total > runList.length ? `${runList.length}/${runs.data.total}` : runList.length)}
                aside={
                  <RefreshButton
                    tip="刷新轮次时间轴"
                    aria-label="刷新轮次时间轴"
                    refreshing={runs.refreshing}
                    onRefresh={() => runs.reload()}
                  />
                }
              />
              {(entries.data?.total ?? 0) > 1 && (
                <ToggleGroup
                  type="single"
                  aria-label="按入口筛选轮次"
                  value={entryFilter ?? "__all__"}
                  onValueChange={(next) => {
                    if (next) setEntryFilter(next === "__all__" ? undefined : next);
                  }}
                  className="flex flex-none flex-wrap gap-1 rounded-none border-b border-border-soft bg-transparent px-3 pt-0 pb-2.5"
                >
                  {[{ entry_id: undefined, name: "全部" }, ...entryList].map((e) => (
                    <ToggleGroupItem
                      key={e.entry_id ?? "all"}
                      value={e.entry_id ?? "__all__"}
                      className="h-6 rounded-full border border-border px-2.5 text-2xs data-[state=on]:border-primary/40 data-[state=on]:bg-primary/10 data-[state=on]:text-info data-[state=on]:ring-0"
                    >
                      {e.name}
                    </ToggleGroupItem>
                  ))}
                </ToggleGroup>
              )}
              {runs.loading && !runs.data ? (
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
                    onSelect={(r) => go(id, r)}
                  />
                  <PollStatus
                    poll={runs}
                    compact
                    empty={entryFilter && runList.length ? "该入口暂无记录" : "尚无轮次"}
                    emptyHint={
                      entryFilter && runList.length
                        ? "当前筛选入口在最近轮次中没有执行记录"
                        : wf.paused || wf.archived
                          ? undefined
                          : "在顶部触发入口点「立即运行」发起第一轮"
                    }
                    count={shownRuns.length}
                  />
                </>
              )}
            </aside>
          )}
        </div>
      </Studio>
      {dialogs}
    </>
  );
}

function PanelHeader({ title, count, aside }: { title: string; count?: ReactNode; aside?: ReactNode }) {
  return (
    <header className="flex h-10 flex-none items-center gap-2 px-4">
      <h2 className="text-[12.5px] font-semibold">{title}</h2>
      {count !== undefined && count !== 0 && <span className="font-mono text-2xs text-faint">{count}</span>}
      {aside && <span className="ml-auto truncate text-2xs text-faint">{aside}</span>}
    </header>
  );
}

function SkipHistory({
  id,
  entry,
  pageSize = 10,
  onOpenDrawer,
}: {
  id: string;
  entry: EntryOverview;
  pageSize?: number;
  onOpenDrawer?: () => void;
}) {
  const [offset, setOffset] = useState(0);
  const history = usePoll(
    (s) => api.entrySkips(id, entry.entry_id, { offset, limit: pageSize }, s),
    [id, entry.entry_id, offset, pageSize, entry.skip_count],
    { topics: ["runs"] },
  );
  return (
    <div className="rounded-md border bg-inset/70 text-2xs">
      {history.loading && !history.data ? (
        <div className="space-y-1.5 p-2.5">
          <Skeleton className="h-5 w-full" />
          <Skeleton className="h-5 w-4/5" />
        </div>
      ) : (
        <PollStatus poll={history} compact empty="暂无跳过记录" count={history.data?.items.length} />
      )}
      <ul className="divide-y divide-border-soft">
        {history.data?.items.map((item) => (
          <li key={item.scheduled_at} className="flex min-h-8 flex-wrap items-center gap-x-2 px-2.5 py-1">
            <span className="font-mono text-body tabular-nums">{beijingDateTime(item.scheduled_at)}</span>
            <span className="text-muted-foreground">{skipReason(item)}</span>
            {item.current_run_id && (
              <Button size="sm" variant="ghost" className="ml-auto h-6" onClick={() => go(id, item.current_run_id!)}>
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
              className="inline-flex items-center gap-1 text-2xs font-medium text-info hover:underline"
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

/**
 * 触发入口紧凑卡片：左侧信息两行、右侧操作同行排布，视觉克制不抢画布重心；
 * 跳过历史支持卡内展开与侧滑抽屉浏览。
 */
/**
 * 顶部触发入口控制坞：
 * - 1 个入口：整行铺满；
 * - 2 个入口：单行两列并排；
 * - >2 个入口：默认单行横向滚动（带左右滚动按钮与滚轮横滚，不挤压画布高度），并支持一键展开 2 列网格总览。
 */
function EntryDock({
  wf,
  entries,
  entryList,
  canChangeSubmission,
  onSubmissionChange,
  onOpenEdit,
  onRun,
}: {
  wf: Workflow;
  entries: ReturnType<typeof usePoll<Page<EntryOverview>>>;
  entryList: EntryOverview[];
  canChangeSubmission: boolean;
  onSubmissionChange: (entry: EntryOverview, next: boolean) => void;
  onOpenEdit: () => void;
  onRun: (run: Run) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const stripRef = useRef<HTMLDivElement>(null);
  const multi = entryList.length > 2;
  const gridExpanded = multi && expanded;

  const scrollStrip = (delta: number) => {
    stripRef.current?.scrollBy?.({ left: delta, behavior: "smooth" });
  };

  return (
    <section
      aria-label="触发入口控制坞"
      className="flex-none border-b bg-card/80 px-4 py-2 backdrop-blur-xs"
    >
      {entries.loading && !entries.data ? (
        <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
          <Skeleton className="h-[68px] w-full rounded-lg" />
          <Skeleton className="hidden h-[68px] w-full rounded-lg lg:block" />
        </div>
      ) : entryList.length > 0 ? (
        multi && !gridExpanded ? (
          <div className="flex items-stretch gap-2">
            <div
              ref={stripRef}
              onWheel={(e) => {
                if (e.deltaY !== 0 && !e.ctrlKey && !e.metaKey) {
                  e.currentTarget.scrollLeft += e.deltaY;
                }
              }}
              className="flex min-w-0 flex-1 gap-2 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
            >
              {entryList.map((entry) => (
                <EntryCard
                  key={entry.entry_id}
                  wf={wf}
                  entry={entry}
                  refresh={entries.refresh}
                  canChangeSubmission={canChangeSubmission}
                  onSubmissionChange={(next) => onSubmissionChange(entry, next)}
                  onRun={onRun}
                  className="w-[min(460px,46vw)] min-w-[420px] flex-none"
                />
              ))}
            </div>
            <div className="flex flex-none flex-col items-center justify-center gap-1 border-l border-border-soft pl-2">
              <div className="flex items-center gap-0.5">
                <Tip content="向左滚动入口">
                  <button
                    type="button"
                    aria-label="向左滚动入口"
                    onClick={() => scrollStrip(-420)}
                    className="grid size-6 place-items-center rounded border border-border-soft bg-card text-muted-foreground transition-colors hover:border-input hover:bg-overlay/[.04] hover:text-foreground"
                  >
                    <ChevronLeft className="size-3.5" />
                  </button>
                </Tip>
                <Tip content="向右滚动入口">
                  <button
                    type="button"
                    aria-label="向右滚动入口"
                    onClick={() => scrollStrip(420)}
                    className="grid size-6 place-items-center rounded border border-border-soft bg-card text-muted-foreground transition-colors hover:border-input hover:bg-overlay/[.04] hover:text-foreground"
                  >
                    <ChevronRight className="size-3.5" />
                  </button>
                </Tip>
              </div>
              <Tip content={`展开网格查看全部 ${entryList.length} 个入口`}>
                <button
                  type="button"
                  aria-label="展开全部入口"
                  onClick={() => setExpanded(true)}
                  className="inline-flex h-6 items-center gap-1 rounded border border-border-soft bg-card px-1.5 text-2xs font-medium text-muted-foreground transition-colors hover:border-input hover:bg-overlay/[.04] hover:text-foreground"
                >
                  <LayoutGrid className="size-3" />
                  <span className="font-mono tabular-nums">{entryList.length}</span>
                </button>
              </Tip>
            </div>
          </div>
        ) : (
          <div>
            {gridExpanded && (
              <div className="mb-2 flex items-center justify-between text-2xs text-muted-foreground">
                <span>全部 {entryList.length} 个触发入口</span>
                <button
                  type="button"
                  onClick={() => setExpanded(false)}
                  className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-2xs text-muted-foreground transition-colors hover:bg-overlay/[.05] hover:text-foreground"
                >
                  <Minimize2 className="size-3" />
                  收起为单行
                </button>
              </div>
            )}
            <div
              className={cn(
                "grid gap-2",
                entryList.length === 1 ? "grid-cols-1" : "grid-cols-1 lg:grid-cols-2",
                gridExpanded && "max-h-[240px] overflow-y-auto pr-0.5",
              )}
            >
              {entryList.map((entry) => (
                <EntryCard
                  key={entry.entry_id}
                  wf={wf}
                  entry={entry}
                  refresh={entries.refresh}
                  canChangeSubmission={canChangeSubmission}
                  onSubmissionChange={(next) => onSubmissionChange(entry, next)}
                  onRun={onRun}
                />
              ))}
            </div>
          </div>
        )
      ) : (
        <div className="flex items-center justify-between rounded-lg border border-dashed bg-inset/60 px-3.5 py-2">
          <span className="text-xs text-muted-foreground">
            {entries.error ? entries.error.problem.message : "尚无触发入口 · 切到「编辑图」添加触发入口并连线"}
          </span>
          {!wf.archived && !entries.error && (
            <Button size="sm" onClick={onOpenEdit}>
              <Pencil />
              去编辑图添加
            </Button>
          )}
        </div>
      )}
    </section>
  );
}

function EntryCard({ wf, entry, refresh, canChangeSubmission, onSubmissionChange, onRun, className }: {
  wf: Workflow;
  entry: EntryOverview;
  refresh: () => void;
  canChangeSubmission: boolean;
  onSubmissionChange: (next: boolean) => void;
  onRun: (run: Run) => void;
  className?: string;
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
  const [expanded, setExpanded] = useState(false);
  const [skipDrawerOpen, setSkipDrawerOpen] = useState(false);

  const canRun = !trigger.pending && (!!original || (!wf.archived && !wf.paused && !entry.paused));

  return (
    <section
      aria-label={entry.name}
      className={cn(
        "rounded-lg border bg-card px-3 py-2 shadow-xs transition-colors hover:border-input",
        className,
      )}
    >
      <Collapsible open={expanded} onOpenChange={setExpanded}>
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5">
            <KindIcon kind="trigger" className="size-5 flex-none rounded" />
            <strong className="min-w-0 truncate text-xs font-semibold">{entry.name}</strong>
            <Badge tone={entry.paused ? "warn" : "ok"} dot>{entry.paused ? "已暂停" : "可运行"}</Badge>
          </div>

          <div className="flex flex-none items-center gap-1.5">
            <Button
              size="sm"
              variant="ghost"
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
            <Tip content={entry.authorized ? "点击禁止此入口提交原单" : "点击允许此入口提交原单"}>
              <Button
                size="sm"
                variant="ghost"
                role="switch"
                aria-checked={entry.authorized}
                aria-label="允许提交"
                disabled={wf.archived || !canChangeSubmission}
                onClick={() => onSubmissionChange(!entry.authorized)}
                className={cn(
                  entry.authorized && "border-ok/35 bg-ok/10 text-ok-fg hover:border-ok/50 hover:text-ok-fg",
                )}
              >
                {entry.authorized ? <ShieldCheck /> : <ShieldOff />}
                {entry.authorized ? "允许提交" : "禁止提交"}
              </Button>
            </Tip>
            <Button
              size="sm"
              variant="ghost"
              className={cn(
                canRun &&
                  "border-primary/35 bg-primary/10 font-medium text-info hover:border-primary hover:bg-primary hover:text-primary-foreground",
              )}
              disabled={!canRun}
              onClick={async () => {
                const run = await trigger.run();
                if (run) {
                  toast.success("已发起手动运行", `${entry.name} · 轮次 ${shortId(run.run_id, "#")}`);
                  onRun(run);
                }
              }}
            >
              <Play />
              {trigger.pending ? "请求中…" : original ? "按原身份重试" : "立即运行"}
            </Button>
          </div>
        </div>

        <div className="mt-1.5 flex min-h-5 items-center gap-x-2.5 overflow-hidden pl-[26px] text-2xs text-muted-foreground">
          <span className="shrink-0 whitespace-nowrap">{scheduleText(entry.schedule)}</span>
          {entry.schedule.mode !== "manual" && (
            <span className="inline-flex min-w-0 items-center gap-1 whitespace-nowrap">
              <Clock aria-hidden className="size-3 flex-none text-faint" />
              <span className="truncate">
                下次预定（北京）{" "}
                {entry.next_scheduled_at
                  ? beijingDateTime(entry.next_scheduled_at)
                  : entry.schedule_problem ?? "暂无"}
              </span>
            </span>
          )}
          {entry.current_run_id && (
            <button
              type="button"
              onClick={() => go(id, entry.current_run_id!)}
              className="inline-flex shrink-0 items-center gap-1.5 font-medium whitespace-nowrap text-info hover:underline"
            >
              <i aria-hidden className="size-[5px] animate-pulse rounded-full bg-current" />
              当前轮次 {shortId(entry.current_run_id)}
            </button>
          )}
          {entry.latest_skip && (
            <CollapsibleTrigger asChild>
              <button
                type="button"
                className="inline-flex min-w-0 items-center gap-0.5 text-warn-fg hover:underline"
              >
                <span className="truncate">
                  跳过 {entry.skip_count} 次 · 最近 {beijingTime(entry.latest_skip.scheduled_at)}{" "}
                  {skipReason(entry.latest_skip)}
                </span>
                <ChevronRight aria-hidden className={cn("size-3 flex-none transition-transform", expanded && "rotate-90")} />
              </button>
            </CollapsibleTrigger>
          )}
        </div>

        <CollapsibleContent className="mt-2">
          <SkipHistory id={id} entry={entry} onOpenDrawer={() => setSkipDrawerOpen(true)} />
        </CollapsibleContent>
      </Collapsible>
      {original && !trigger.pending && <p className="mt-1.5 text-2xs text-faint">原修订 {original.revision}</p>}
      {busyRunId && <Button size="sm" className="mt-1.5" onClick={() => go(id, busyRunId)}>查看活动轮次</Button>}
      <ErrorBanner error={action.error ?? trigger.error} className="mt-2" />

      <Sheet open={skipDrawerOpen} onOpenChange={setSkipDrawerOpen}>
        <SheetContent className="w-[min(560px,85vw)]">
          <SheetHeader>
            <SheetTitle>跳过记录 · {entry.name}</SheetTitle>
            <SheetDescription>
              按预定检查时刻倒序展示；因入口忙被跳过时可直接跳转查看当时正在执行的轮次。
            </SheetDescription>
          </SheetHeader>
          <SheetBody className="p-4">
            <SkipHistory id={id} entry={entry} pageSize={30} />
          </SheetBody>
        </SheetContent>
      </Sheet>
    </section>
  );
}

/** 画布上方的上下文条：贴合画布顶边，不压挡任何节点；空间不足时自动换行而非重叠或截断。 */
function ContextStrip({ children }: { children: ReactNode }) {
  return (
    <div className="@container flex min-h-9 flex-none flex-wrap items-center gap-x-3 gap-y-1 border-b bg-card/90 px-4 py-1.5">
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
      <div className="border-t p-4">
        <Skeleton className="mb-2.5 h-4 w-24" />
        <div className="space-y-2">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
        </div>
      </div>
    </div>
  );
}

/** 当前修订：编辑模式下进入图编辑器；运行模式下只读展示当前修订画布与未接入口的节点。 */
function CurrentGraph({ wf, editing, nodeTypes, kindName, catalog, onSaved, leaveGuard, staleLatest }: {
  wf: Workflow;
  editing: boolean;
  nodeTypes?: NodeType[];
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  onSaved: () => void;
  leaveGuard: RefObject<LeaveGuard | null>;
  /** 最近一轮使用的是旧修订时传入，用于说明当前修订尚无轮次并提供跳转。 */
  staleLatest?: Run;
}) {
  const revision = usePoll((s) => api.revision(wf.workflow_id, wf.revision_id, s), [wf.workflow_id, wf.revision_id]);
  if (editing && revision.data && nodeTypes) {
    return (
      <GraphEditor
        wf={wf}
        revision={revision.data}
        nodeTypes={nodeTypes}
        onSaved={onSaved}
        onClose={() => go(wf.workflow_id)}
        leaveGuard={leaveGuard}
      />
    );
  }
  const graph = revision.data?.graph;
  if (editing || !graph) {
    if (revision.error) {
      return (
        <div className="grid flex-1 place-items-center p-6">
          <EmptyState
            tone="warn"
            title="当前修订读取失败"
            description={revision.error.problem.message}
            action={
              <Button size="sm" onClick={revision.refresh}>
                <RotateCcw />
                重试读取
              </Button>
            }
          />
        </div>
      );
    }
    return <RunSkeleton />;
  }
  const entries = graph.nodes.filter((n) => n.config.kind === "trigger").map((n) => n.node_id);
  const reachable = reachableNodes(graph, entries);
  const overlay = new Map<string, Overlay>();
  for (const n of graph.nodes) {
    if (!reachable.has(n.node_id)) overlay.set(n.node_id, { label: "未参与运行", tone: "mute" });
  }
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ContextStrip>
        <h2 className="flex flex-none items-center gap-1.5 text-xs font-semibold">
          <GitBranch aria-hidden className="size-3.5 text-info" />
          当前修订 <span className="font-mono">{shortId(wf.revision_id, "r-")}</span>
        </h2>
        <span className="h-3.5 w-px flex-none bg-border" aria-hidden />
        <span className="flex-none text-2xs text-muted-foreground">{graph.nodes.length} 个节点 · {graph.edges.length} 条连线</span>
        {staleLatest ? (
          <span className="ml-auto flex flex-none items-center gap-2 text-2xs text-faint">
            当前修订尚无轮次 · 最近一轮使用旧修订 {shortId(staleLatest.revision_id, "r-")}
            <button type="button" className="font-medium text-info hover:underline" onClick={() => go(wf.workflow_id, staleLatest.run_id)}>
              查看轮次 {shortId(staleLatest.run_id, "#")}
            </button>
          </span>
        ) : (
          <span className="ml-auto flex-none text-2xs text-faint">尚无轮次 · 运行后在这里查看每个节点的结果</span>
        )}
      </ContextStrip>
      {graph.nodes.length ? (
        <section aria-label="当前修订画布" className="relative min-h-0 flex-1">
          <Canvas
            graph={graph}
            kindName={kindName}
            selection={undefined}
            summary={(id) => nodeSummary(graph.nodes.find((n) => n.node_id === id)!.config, catalog)}
            overlay={overlay}
          />
        </section>
      ) : (
        <div className="grid flex-1 place-items-center p-6">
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

function formulaLabel(use: FormulaUse, snaps?: FormulaSnapshot[]): string {
  const def = snaps?.find(sn => sn.use.formula_id === use.formula_id)?.definition;
  if (!def) return shortId(use.formula_id, "F-");
  const name = def.name.split(" · ").pop() || def.name;
  const args = def.parameters.map((p) => use.parameters[p.name] ?? p.default);
  const output = use.outputs.join("、");
  const out = def.outputs.length > 1 && output ? `.${output}` : "";
  return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}`;
}

function comparisonLabel(c: Comparison): string {
  const rhs = c.operator === "between"
    ? `[${c.threshold}, ${c.upper ?? c.threshold}]`
    : String(c.threshold);
  return `${OP_SIGN[c.operator]} ${rhs}`;
}

function conditionLabel(
  cond: Extract<GraphNode["config"], { kind: "filter" }>["conditions"][number],
  snaps?: FormulaSnapshot[],
): string {
  if (cond.kind === "scalar") {
    return `${cond.value === "score" ? "排序得分" : "排序名次"} ${comparisonLabel(cond.comparison)}`;
  }
  const def = snaps?.find(sn => sn.use.formula_id === cond.use.formula_id)?.definition;
  const baseName = def ? (def.name.split(" · ").pop() || def.name) : shortId(cond.use.formula_id, "F-");
  const args = def ? def.parameters.map((p) => cond.use.parameters[p.name] ?? p.default) : [];
  const head = `${baseName}${args.length ? `(${args.join(", ")})` : ""}`;
  const multi = (def ? def.outputs.length > 1 : cond.use.outputs.length > 1) || cond.use.outputs.length > 1;
  const rules = cond.use.outputs.map((out) =>
    `${multi ? `${out} ` : ""}${comparisonLabel(cond.comparisons[out])}`,
  );
  return `${head} ${rules.join(cond.combine === "all" ? " 且 " : " 或 ")}`;
}

function sameUse(a: FormulaUse, b: FormulaUse): boolean {
  if (a.formula_id !== b.formula_id) return false;
  if (a.outputs.length !== b.outputs.length || a.outputs.some((o, i) => o !== b.outputs[i])) {
    return false;
  }
  const ak = Object.keys(a.parameters);
  const bk = Object.keys(b.parameters);
  if (ak.length !== bk.length || ak.some((k) => a.parameters[k] !== b.parameters[k])) {
    return false;
  }
  return (
    a.inputs.period === b.inputs.period &&
    a.inputs.adjustment === b.inputs.adjustment &&
    a.inputs.include_in_progress === b.inputs.include_in_progress &&
    a.inputs.window === b.inputs.window
  );
}

function compareValue(c: Comparison, value: number): boolean {
  switch (c.operator) {
    case "eq":
      return value === c.threshold;
    case "ne":
      return value !== c.threshold;
    case "gt":
      return value > c.threshold;
    case "ge":
      return value >= c.threshold;
    case "lt":
      return value < c.threshold;
    case "le":
      return value <= c.threshold;
    case "between":
      return c.upper != null && value >= c.threshold && value <= c.upper;
  }
}

/** 成员展开区顶部的节点配置/选择条件说明条目。 */
function nodeConfigDetails(
  node: GraphNode | undefined,
  nodes: GraphNode[],
  kindName: (k: string) => string,
  catalog: NodeCatalog,
  snaps?: FormulaSnapshot[],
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
    case "positions":
      return {
        heading: "持仓范围",
        items: c.unit_ids.map((id) => unitLabel(id, catalog)),
      };
    case "filter":
      return {
        heading: `筛选条件（${c.combine === "all" ? "全部满足" : "任一满足"}）`,
        items: c.conditions.map(
          (cond, idx) => `${idx + 1}. ${conditionLabel(cond, snaps)}`,
        ),
      };
    case "set": {
      const items: string[] = [`运算：${SET_LABEL[c.operation]}`];
      if (c.operation === "difference" && c.primary_node_id) {
        const primary = nodes.find((x) => x.node_id === c.primary_node_id);
        items.push(
          `主输入：${primary ? `${kindName(primary.config.kind)}（${nodeSummary(primary.config, catalog)}）` : shortId(c.primary_node_id, "N-")}`,
        );
      }
      return { heading: "集合规则", items };
    }
    case "sort":
      return {
        heading: `排序规则（${SORT_LABEL[c.method]}）`,
        items: c.terms.map((t, idx) => {
          const dir = t.direction === "descending" ? "↓降序" : "↑升序";
          const weight = c.method === "weighted" ? ` · 权重 ${t.weight}` : t.weight === 0 ? " · 权重 0（未启用）" : "";
          return `${idx + 1}. ${formulaLabel(t.use, snaps)} ${dir}${weight}`;
        }),
      };
    case "take":
      return { heading: "截取规则", items: [`保留前 ${c.count} 只`] };
    case "buy":
      return {
        heading: "买入规则",
        items: [
          `单元：${unitLabel(c.unit_id, catalog)}`,
          `时段：${sessionsText(c.rule)}`,
          `定价：${pricingText(c.rule.pricing)}`,
          c.rule.confirmation === "auto" ? "自动确认" : "人工确认",
          `优先级 ${c.rule.priority}`,
        ],
      };
    case "sell":
      return {
        heading: "卖出规则",
        items: [
          "沿用原持仓单元",
          `时段：${sessionsText(c.rule)}`,
          `定价：${pricingText(c.rule.pricing)}`,
          c.rule.confirmation === "auto" ? "自动确认" : "人工确认",
          `优先级 ${c.rule.priority}`,
        ],
      };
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
          <h3 className="sticky top-0 z-10 flex items-center justify-between border-y border-border-soft bg-inset/95 px-3.5 py-1 text-2xs font-medium text-faint backdrop-blur-xs">
            {g.day}
            <span className="font-mono font-normal">{g.runs.length}</span>
          </h3>
          <ul className="relative p-2">
            {/* 竖向时间轴导轨 */}
            <span aria-hidden className="pointer-events-none absolute top-4 bottom-4 left-[19px] w-px bg-border-soft" />
            {g.runs.map((r) => {
              const [label, tone] = RUN_STATUS[r.status];
              const on = r.run_id === currentId;
              const current = r.revision_id === revisionId;
              const name = entryNames.get(r.entry_id);
              return (
                <li key={r.run_id} className="relative">
                  <Tip side="left" content={`入口 ${r.entry_id} · ${current ? "当前修订" : "旧修订"} ${r.revision_id}`}>
                    <button
                      onClick={() => onSelect(r.run_id)}
                      aria-current={on || undefined}
                      className={cn(
                        "relative flex w-full items-center gap-2.5 rounded-lg py-2 pr-2.5 pl-6 text-left transition-colors hover:bg-overlay/[.04] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        on && "bg-primary/10 ring-1 ring-primary/25 ring-inset",
                      )}
                    >
                      <i
                        aria-hidden
                        className={cn(
                          "absolute top-1/2 left-[8px] size-[7px] -translate-y-1/2 rounded-full ring-2 ring-card",
                          TONE_DOT[tone],
                          tone === "live" && "animate-pulse",
                        )}
                      />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-baseline gap-1.5">
                          <span className="font-mono text-xs font-medium text-foreground tabular-nums">
                            {beijingTime(r.started_at)}
                          </span>
                          <span className="font-mono text-2xs text-faint tabular-nums">{duration(r)}</span>
                        </span>
                        <span className="mt-0.5 flex items-center gap-1 text-2xs">
                          <span className={cn("truncate", name ? "text-muted-foreground" : "font-mono text-faint")}>
                            {name ?? r.entry_id}
                          </span>
                          {!current && (
                            <span className="flex-none rounded bg-warn/10 px-1 font-mono text-2xs text-warn-fg">
                              {shortId(r.revision_id, "r-")}
                            </span>
                          )}
                        </span>
                      </span>
                      <Badge tone={tone} dot={tone === "live"} className="flex-none">
                        {label}
                      </Badge>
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
    const label = plan.reason ? `${PLAN_OUTCOME[plan.status]}：${plan.reason}` : PLAN_OUTCOME[plan.status];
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
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  /** 工作流当前修订；与轮次原修订不同时在上下文条标出，并提供回到当前修订的入口。 */
  currentRevisionId?: string;
}

function RunHistory(props: RunViewProps) {
  const { workflow_id, revision_id } = props.run;
  const basis = usePoll((s) => api.revision(workflow_id, revision_id, s), [workflow_id, revision_id]);
  if (basis.loading) return <RunSkeleton />;
  if (basis.error || basis.data?.revision_id !== revision_id || basis.data.workflow_id !== workflow_id) {
    return (
      <div className="grid flex-1 place-items-center p-6">
        <Banner tone="fail" variant="inline" role="alert" className="max-w-lg px-4 py-3 text-xs">
          轮次 {props.run.run_id} 的原修订 {revision_id} 无法读取 · {basis.error?.problem.message ?? "修订身份不一致"}
        </Banner>
      </div>
    );
  }
  return <RunDetail {...props} graph={basis.data.graph} />;
}

export function RunDetail({ run, graph, kindName, catalog, currentRevisionId }: RunViewProps & { graph: Revision["graph"] }) {
  const stale = !!currentRevisionId && currentRevisionId !== run.revision_id;
  const nodes = graph.nodes;
  const results = usePoll(
    (s) => allPages(offset => api.runResults(run.run_id, { offset, limit: 200 }, s)),
    [run.run_id, run.status],
    { topics: ["runs"] },
  );
  const entry = nodes.find(n=>n.node_id===run.entry_id)?.config;
  const hasTrades = nodes.some((n) => run.node_ids.includes(n.node_id) && (n.config.kind === "buy" || n.config.kind === "sell"));
  const execution = usePoll(async (signal) => {
    if (!hasTrades) return undefined;
    const { items: [batch] } = await api.batches({ run_id: run.run_id, limit: 1 }, signal);
    const plansByNode = new Map<string, Plan[]>();
    const skipsByNode = new Map<string, (PlanningSkip & { code: string })[]>();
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
      group.push({ ...skip, code: intent.position.security.code });
      skipsByNode.set(intent.node_id, group);
    }
    return { plansByNode, skipsByNode };
  }, [run.run_id, hasTrades, run.status], { topics: ["plans", "runs"] });
  const [selected, setSelected] = useState<string>();
  const byNode = new Map(results.data?.items.map(r => [r.node_id, r]));
  const list = run.node_ids.flatMap(id => byNode.get(id) ?? []);
  const covered = new Set(run.node_ids);
  const overlay = new Map<string, Overlay>();
  for (const n of nodes) {
    const id = n.node_id;
    const r = byNode.get(id);
    if (id === run.entry_id) {
      overlay.set(id, { label: "发起入口", tone: "live" });
    } else if (!covered.has(id)) {
      overlay.set(id, { label: "未参与本轮", tone: "mute" });
    } else if (r) {
      const [label, tone] = RESULT_STATUS[r.status];
      const known = r.status === "succeeded" || r.status === "partial";
      const trade = n.config.kind === "buy" || n.config.kind === "sell";
      overlay.set(id, {
        label: trade && r.status === "succeeded" ? "意图已计算" : label,
        tone, count: known ? resultCountText(n.config.kind, r) : undefined,
        title: r.problem?.message ?? r.submission_problem?.message,
      });
    }
  }
  const current = list.find((r) => r.result_id === selected);
  const nodeOf = (nodeId: string) => nodes.find((x) => x.node_id === nodeId);
  const kindOf = (nodeId: string) => {
    const n = nodeOf(nodeId);
    return n ? kindName(n.config.kind) : "节点";
  };
  const [label, tone] = RUN_STATUS[run.status];
  // 底部汇总表默认折叠，让画布占满主视野；点击画布节点或底栏步骤胶囊直接打开右侧宽屏抽屉。
  const [consoleMode, setConsoleMode] = useState<"collapsed" | "compact" | "expanded">("collapsed");
  const resultsOpen = consoleMode !== "collapsed";
  const [drawerResultId, setDrawerResultId] = useState<string>();
  const resultsRef = useRef<HTMLDivElement>(null);
  const toggle = (rid: string) =>
    setSelected(rid === selected ? undefined : rid);
  const openDrawerFor = (rid: string) => {
    setSelected(rid);
    setDrawerResultId(rid);
  };
  const drawerIndex = list.findIndex((r) => r.result_id === drawerResultId);
  const drawerResult = drawerIndex >= 0 ? list[drawerIndex] : undefined;
  // 从画布或管线定位节点时，若底部汇总表已展开则同步滚动到可见区。
  useEffect(() => {
    if (!selected || !resultsOpen) return;
    const row = Array.from(resultsRef.current?.querySelectorAll<HTMLElement>("[data-result]") ?? [])
      .find((el) => el.dataset.result === selected);
    row?.scrollIntoView?.({ block: "nearest" });
  }, [selected, resultsOpen]);
  const ok = list.filter((r) => r.status === "succeeded" || r.status === "partial").length;
  const pct = list.length > 0 ? Math.round((ok / list.length) * 100) : 0;

  /** 计算单个节点的执行进度文案、语气与阻挡项，供底部汇总表与右侧抽屉复用。 */
  const describeResult = (r: NodeResult) => {
    const [statusLabel, statusTone] = RESULT_STATUS[r.status];
    const known = r.status === "succeeded" || r.status === "partial";
    const node = nodeOf(r.node_id);
    const kind = node?.config.kind;
    const trade = kind === "buy" || kind === "sell";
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
      kind,
      trade,
      outcome,
      outcomeTone,
      summary,
      skips,
      attention,
    };
  };

  const firstAttention = list.find((r) => describeResult(r).attention);
  const drawerMeta = drawerResult ? describeResult(drawerResult) : undefined;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ContextStrip>
        <h2 className="flex min-w-0 items-center gap-2 text-xs font-semibold whitespace-nowrap">
          <span className="truncate">
            入口 {entry?.kind === "trigger" ? entry.name : run.entry_id} · 轮次 <span className="font-mono">{shortId(run.run_id, "#")}</span>
          </span>
          <Badge tone={tone} dot={tone === "live"} className="flex-none">
            {hasTrades && (run.status === "succeeded" || run.status === "partial") ? `计算${label}` : label}
          </Badge>
        </h2>
        {stale ? (
          <span className="ml-auto flex flex-none items-center gap-2 text-2xs whitespace-nowrap @6xl:order-3 @6xl:pl-2">
            <Tip content={`本轮执行时的修订 ${run.revision_id}；编辑图使用当前修订 ${currentRevisionId}`}>
              <span className="cursor-help rounded-[5px] border border-warn/25 bg-warn/10 px-1.5 py-0.5 font-mono text-warn-fg">
                旧修订 {shortId(run.revision_id, "r-")}
              </span>
            </Tip>
            <button type="button" className="font-medium text-info hover:underline" onClick={() => go(run.workflow_id)}>
              回到当前修订
            </button>
          </span>
        ) : (
          <CopyableId
            value={run.revision_id}
            label="原修订编号"
            display={`原修订 ${shortId(run.revision_id, "r-")}`}
            className="ml-auto flex-none whitespace-nowrap @6xl:order-3"
          />
        )}
        <p className="flex basis-full flex-wrap items-center gap-x-2.5 gap-y-0.5 text-2xs text-muted-foreground @6xl:order-2 @6xl:basis-auto [&>span]:whitespace-nowrap [&>span+span]:border-l [&>span+span]:border-border [&>span+span]:pl-2.5">
          <span className="font-mono tabular-nums">{beijingTime(run.started_at)} 开始</span>
          {run.ended_at && <span className="font-mono tabular-nums">{beijingTime(run.ended_at)} 结束 · 用时 {duration(run)}</span>}
          <span className="font-mono tabular-nums">截止 {beijingTime(run.deadline)}</span>
          <span>最长轮次 {run.run_seconds} 秒 · 实时结果 {run.result_seconds} 秒 · 计划 {run.plan_seconds} 秒</span>
        </p>
      </ContextStrip>
      <section aria-label="轮次原修订画布" className="relative min-h-[240px] flex-1">
        <Canvas graph={graph} kindName={kindName} selection={current && { node: current.node_id }}
          summary={(id) => nodeSummary(nodes.find((n) => n.node_id === id)!.config, catalog)}
          overlay={overlay} onSelect={(s) => {
            const rid = s && "node" in s ? byNode.get(s.node)?.result_id : undefined;
            if (rid) openDrawerFor(rid);
            else setSelected(undefined);
          }} />
      </section>
      <div
        className={cn(
          "flex min-h-0 flex-none flex-col border-t bg-card shadow-panel-up",
          consoleMode === "compact" && "max-h-[40%]",
          consoleMode === "expanded" && "max-h-[65%]",
        )}
      >
        {/* 常驻底栏管线漏斗横条：点步骤胶囊直接滑出右侧结果抽屉；异常定位与汇总表以紧凑图标呈现，避免挤压管线胶囊。 */}
        <div className="flex h-11 flex-none items-center gap-2 bg-inset/40 px-3.5">
          <button
            type="button"
            aria-expanded={resultsOpen}
            onClick={() => setConsoleMode(resultsOpen ? "collapsed" : "compact")}
            className="-ml-1 flex flex-none items-center gap-1 rounded-md px-1.5 py-1 text-xs font-semibold transition-colors hover:bg-overlay/[.05]"
          >
            <ChevronRight aria-hidden className={cn("size-3.5 text-faint transition-transform", resultsOpen && "rotate-90")} />
            节点结果
          </button>
          {list.length > 0 && (
            <div className="flex flex-none items-center gap-1.5">
              <Progress
                value={pct}
                aria-label="管线节点完成进度"
                className="w-11 bg-slot"
                indicatorClassName={ok === list.length ? "bg-ok" : "bg-primary"}
              />
              <span className="font-mono text-2xs text-muted-foreground tabular-nums">{ok}/{list.length}</span>
            </div>
          )}
          {list.length > 0 && (
            <nav
              aria-label="管线节点结果"
              onWheel={(e) => {
                if (e.deltaY !== 0 && !e.ctrlKey && !e.metaKey) {
                  e.currentTarget.scrollLeft += e.deltaY;
                }
              }}
              className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto pl-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
            >
              {list.map((r, idx) => {
                const meta = describeResult(r);
                const active = r.result_id === drawerResultId || r.result_id === selected;
                const dotTone: Tone = meta.outcomeTone === "fail" ? "fail" : meta.attention ? "warn" : meta.statusTone;
                return (
                  <div key={r.result_id} className="flex flex-none items-center gap-0.5">
                    {idx > 0 && <ChevronRight aria-hidden className="size-2.5 text-faint/55" />}
                    <Tip
                      content={
                        <div className="space-y-0.5">
                          <div className="font-semibold">
                            {kindOf(r.node_id)}
                            {meta.summary ? ` · ${meta.summary}` : ""}
                          </div>
                          <div className="text-muted-foreground">
                            {meta.badgeLabel}
                            {meta.known && meta.kind ? ` · ${resultCountText(meta.kind, r)}` : ""}
                            {" · "}截止 {beijingTime(r.deadline)}
                          </div>
                          {meta.outcome && <div className="text-warn-fg">{meta.outcome}</div>}
                          <div className="text-2xs text-faint">点击在右侧抽屉查看详情</div>
                        </div>
                      }
                    >
                      <button
                        type="button"
                        onClick={() => openDrawerFor(r.result_id)}
                        className={cn(
                          "inline-flex h-6.5 items-center gap-1 rounded-md border px-2 text-2xs whitespace-nowrap transition-colors",
                          active
                            ? "border-primary/45 bg-primary/10 font-medium text-info shadow-xs"
                            : meta.attention
                              ? "border-warn/30 bg-warn/[.06] text-foreground hover:border-warn/50"
                              : "border-border-soft bg-card text-muted-foreground hover:border-input hover:text-foreground",
                        )}
                      >
                        <i aria-hidden className={cn("size-1.5 rounded-full", TONE_DOT[dotTone])} />
                        <span>{pipelineStepLabel(meta.kind, meta.known, kindOf(r.node_id))}</span>
                        <span className="font-mono text-[11px] font-semibold tabular-nums">
                          {meta.known ? r.total : "—"}
                        </span>
                      </button>
                    </Tip>
                  </div>
                );
              })}
            </nav>
          )}
          <div className="ml-auto flex flex-none items-center gap-1">
            {firstAttention && !resultsOpen && (
              <Tip content="查看异常或未提交节点">
                <button
                  type="button"
                  aria-label="查看异常 / 未提交"
                  onClick={() => openDrawerFor(firstAttention.result_id)}
                  className="grid size-7 place-items-center rounded-md border border-warn/35 bg-warn/10 text-warn-fg transition-colors hover:bg-warn/15"
                >
                  <AlertTriangle className="size-3.5" />
                </button>
              </Tip>
            )}
            <Tip content={resultsOpen ? "收起汇总表" : "展开全部节点汇总表"}>
              <button
                type="button"
                aria-label="汇总表"
                aria-pressed={resultsOpen}
                onClick={() => setConsoleMode(resultsOpen ? "collapsed" : "compact")}
                className={cn(
                  "grid size-7 place-items-center rounded-md border transition-colors",
                  resultsOpen
                    ? "border-primary/40 bg-primary/10 text-info"
                    : "border-border bg-transparent text-muted-foreground hover:border-input hover:bg-overlay/[.04] hover:text-foreground",
                )}
              >
                <Table2 className="size-3.5" />
              </button>
            </Tip>
            {resultsOpen && (
              <Tip content={consoleMode === "expanded" ? "恢复紧凑高度" : "展开汇总表高度"}>
                <button
                  type="button"
                  aria-label={consoleMode === "expanded" ? "恢复结果面板高度" : "展开结果面板"}
                  onClick={() => setConsoleMode(consoleMode === "expanded" ? "compact" : "expanded")}
                  className="grid size-7 place-items-center rounded-md border border-border-soft text-faint transition-colors hover:border-input hover:bg-overlay/[.05] hover:text-foreground"
                >
                  {consoleMode === "expanded" ? <Minimize2 className="size-3.5" /> : <Maximize2 className="size-3.5" />}
                </button>
              </Tip>
            )}
          </div>
        </div>
        {resultsOpen && <div ref={resultsRef} className="min-h-0 overflow-auto border-t border-border-soft">
      <table aria-label="本轮节点结果" className="w-full table-fixed text-xs">
        <thead>
          <tr className="text-left text-2xs text-faint [&>th]:sticky [&>th]:top-0 [&>th]:z-10 [&>th]:h-8 [&>th]:border-b [&>th]:bg-inset/95 [&>th]:px-4 [&>th]:font-medium [&>th]:backdrop-blur-xs">
            <th className="w-[33%]">节点与条件</th>
            <th className="w-48">计算状态</th>
            <th className="w-48 text-right">输出成员</th>
            <th>{hasTrades ? "执行进度 / 原因" : "原因"}</th>
            <th className="w-12" />
          </tr>
        </thead>
        <tbody>
          {list.map((r, stepIdx) => {
            const on = r.result_id === selected;
            const meta = describeResult(r);
            return [
              <tr
                key={r.result_id}
                data-result={r.result_id}
                tabIndex={0}
                aria-current={on ? "true" : undefined}
                data-selected={on ? "true" : undefined}
                onClick={() => toggle(r.result_id)}
                onKeyDown={(e) =>
                  (e.key === "Enter" || e.key === " ") &&
                  (e.preventDefault(), toggle(r.result_id))
                }
                className={cn(
                  "group cursor-pointer border-b border-border-soft transition-colors hover:bg-overlay/[.025] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset [&>td]:h-11 [&>td]:px-4",
                  on && "bg-primary/[.06] shadow-[inset_3px_0_0_var(--primary)]",
                )}
              >
                <td>
                  <Tip content={meta.summary ? `${kindOf(r.node_id)} · ${meta.summary}` : r.node_id}>
                    <span className="flex min-w-0 items-center gap-2">
                      <ChevronRight
                        aria-hidden
                        className={cn(
                          "size-3 flex-none text-faint transition-transform",
                          on && "rotate-90 text-foreground",
                        )}
                      />
                      <span className="w-4 flex-none font-mono text-2xs text-faint tabular-nums">
                        {String(stepIdx + 1).padStart(2, "0")}
                      </span>
                      {meta.kind && <KindIcon kind={meta.kind} className="size-6" />}
                      <span className="flex-none font-semibold text-foreground">{kindOf(r.node_id)}</span>
                      {meta.summary && (
                        <span className="truncate rounded bg-inset px-1.5 py-0.5 text-2xs text-muted-foreground">
                          {meta.summary}
                        </span>
                      )}
                    </span>
                  </Tip>
                </td>
                <td>
                  <span className="flex items-center gap-2">
                    <Badge tone={meta.badgeTone} dot={meta.statusTone === "live"}>
                      {meta.badgeLabel}
                    </Badge>
                    <span className="whitespace-nowrap font-mono text-2xs text-faint tabular-nums">截止 {beijingTime(r.deadline)}</span>
                  </span>
                </td>
                <td className="text-right font-mono tabular-nums">
                  <span className="inline-flex flex-wrap items-center justify-end gap-1">
                    {meta.known ? (
                      <>
                        <span className="rounded-md bg-overlay/[.055] px-1.5 py-0.5 text-2xs font-semibold text-foreground">
                          {meta.kind
                            ? resultCountText(meta.kind, {
                                total: r.total,
                                rejected_total: 0,
                                skipped_total: 0,
                              })
                            : r.total}
                        </span>
                        {!!r.rejected_total && (
                          <span className="rounded-md bg-overlay/[.03] px-1.5 py-0.5 text-2xs text-faint">
                            未通过 {r.rejected_total}
                          </span>
                        )}
                        {!!r.skipped_total && (
                          <span className="rounded-md bg-warn/12 px-1.5 py-0.5 text-2xs text-warn-fg">
                            跳过 {r.skipped_total}
                          </span>
                        )}
                      </>
                    ) : (
                      <>
                        <span className="text-faint">—</span>
                        {!!r.skipped_total && (
                          <span className="rounded-md bg-warn/12 px-1.5 py-0.5 text-2xs text-warn-fg">
                            跳过 {r.skipped_total}
                          </span>
                        )}
                      </>
                    )}
                  </span>
                </td>
                <td className="py-1.5 text-2xs">
                  <Tip content={meta.outcome}>
                    <span
                      className={cn(
                        "block truncate",
                        meta.outcomeTone === "fail" && "font-medium text-fail-fg",
                        meta.outcomeTone === "warn" && "text-warn-fg",
                        meta.outcomeTone === "ok" && "font-medium text-ok-fg",
                        meta.outcomeTone === "info" && "font-medium text-info",
                        meta.outcomeTone === "mute" && "text-muted-foreground",
                      )}
                    >
                      {meta.outcome ?? "—"}
                    </span>
                  </Tip>
                  {meta.skips.map((skip) => {
                    const id = skip.blocking_plan_id ?? skip.blocking_order_id;
                    const label = `${skip.code} · 跳过 · ${skip.reason}`;
                    return id ? (
                      <Tip key={skip.intent_id} content={`跳转到阻挡项 ${id}`}>
                        <a
                          href={`#/${skip.blocking_plan_id ? "pending/plans" : "execution/orders"}/${encodeURIComponent(id)}`}
                          className="mt-1 inline-flex items-center gap-1 rounded-md border border-info/25 bg-info/[.07] px-1.5 py-0.5 text-2xs text-info transition-colors hover:bg-info/15"
                          onClick={(e) => e.stopPropagation()}
                          onKeyDown={(e) => e.stopPropagation()}
                        >
                          <span>{label} {shortId(id, skip.blocking_plan_id ? "P-" : "O-")}</span>
                          <ArrowUpRight aria-hidden className="size-3 shrink-0" />
                        </a>
                      </Tip>
                    ) : (
                      <span key={skip.intent_id} className="mt-0.5 block text-warn-fg">{label}</span>
                    );
                  })}
                </td>
                <td className="!px-2 text-right">
                  <Tip content="在右侧抽屉中宽屏查看成员">
                    <button
                      type="button"
                      aria-label={`在抽屉中查看${kindOf(r.node_id)}成员`}
                      onClick={(e) => {
                        e.stopPropagation();
                        openDrawerFor(r.result_id);
                      }}
                      className="grid size-7 place-items-center rounded-md text-faint opacity-60 transition-[color,background-color,opacity] hover:bg-overlay/[.06] hover:text-foreground group-hover:opacity-100 focus-visible:opacity-100"
                    >
                      <PanelRightOpen className="size-3.5" />
                    </button>
                  </Tip>
                </td>
              </tr>,
              on && (
                <tr key={`${r.result_id}:members`} className="border-b border-border-soft bg-inset/55">
                  <td colSpan={5} className="p-3">
                    <div className="overflow-hidden rounded-xl border border-border bg-card shadow-xs">
                      <Members
                        result={r}
                        title={kindOf(r.node_id)}
                        node={meta.node}
                        nodes={nodes}
                        kindName={kindName}
                        catalog={catalog}
                        onOpenDrawer={() => openDrawerFor(r.result_id)}
                      />
                    </div>
                  </td>
                </tr>
              ),
            ];
          })}
        </tbody>
      </table>
      {results.loading && !results.data ? (
        <div className="space-y-2 px-4 py-3">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
        </div>
      ) : (
        <PollStatus poll={results} compact empty="该轮次尚无节点结果" count={list.length} />
      )}
        </div>}
      </div>

      {/* 主信息载体：右侧宽屏节点结果抽屉，内置管线步骤切换条、执行进度与阻挡链接、核心统计卡与成员明细表。 */}
      <Sheet open={!!drawerResult} onOpenChange={(open) => !open && setDrawerResultId(undefined)}>
        <SheetContent className="w-[min(880px,92vw)]">
          {drawerResult && drawerMeta && (
            <>
              <SheetHeader className="bg-inset/45 pb-3.5">
                {list.length > 1 && (
                  <div className="mb-3 flex items-center gap-1.5 border-b border-border-soft pb-2.5">
                    <nav aria-label="抽屉步骤切换" className="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto">
                      {list.map((r, idx) => {
                        const active = r.result_id === drawerResult.result_id;
                        const itemMeta = describeResult(r);
                        const dotTone: Tone = itemMeta.outcomeTone === "fail" ? "fail" : itemMeta.attention ? "warn" : itemMeta.statusTone;
                        return (
                          <div key={r.result_id} className="flex flex-none items-center gap-1">
                            {idx > 0 && <ChevronRight aria-hidden className="size-3 text-faint/60" />}
                            <Tip
                              content={
                                <div className="space-y-0.5">
                                  <div className="font-semibold">
                                    {kindOf(r.node_id)}
                                    {itemMeta.summary ? ` · ${itemMeta.summary}` : ""}
                                  </div>
                                  <div className="text-muted-foreground">
                                    {itemMeta.badgeLabel}
                                    {itemMeta.known && itemMeta.kind ? ` · ${resultCountText(itemMeta.kind, r)}` : ""}
                                  </div>
                                  {itemMeta.outcome && <div className="text-warn-fg">{itemMeta.outcome}</div>}
                                </div>
                              }
                            >
                              <button
                                type="button"
                                aria-current={active ? "step" : undefined}
                                onClick={() => openDrawerFor(r.result_id)}
                                className={cn(
                                  "inline-flex h-6.5 items-center gap-1.5 rounded-md border px-2 text-2xs transition-colors",
                                  active
                                    ? "border-primary/45 bg-primary/10 font-medium text-info"
                                    : "border-border-soft bg-card text-muted-foreground hover:border-input hover:text-foreground",
                                )}
                              >
                                <i aria-hidden className={cn("size-1.5 rounded-full", TONE_DOT[dotTone])} />
                                <span>{pipelineStepLabel(itemMeta.kind, itemMeta.known, kindOf(r.node_id))}</span>
                                <span className="font-mono text-2xs font-semibold tabular-nums">
                                  {itemMeta.known ? r.total : "—"}
                                </span>
                              </button>
                            </Tip>
                          </div>
                        );
                      })}
                    </nav>
                    <div className="flex flex-none items-center gap-1 pl-1">
                      <Tip content="上一节点">
                        <Button
                          size="sm"
                          variant="ghost"
                          className="h-6.5 w-6.5 bg-card p-0"
                          aria-label="上一节点"
                          disabled={drawerIndex <= 0}
                          onClick={() => drawerIndex > 0 && openDrawerFor(list[drawerIndex - 1].result_id)}
                        >
                          <ArrowLeft />
                        </Button>
                      </Tip>
                      <Tip content="下一节点">
                        <Button
                          size="sm"
                          variant="ghost"
                          className="h-6.5 w-6.5 bg-card p-0"
                          aria-label="下一节点"
                          disabled={drawerIndex < 0 || drawerIndex >= list.length - 1}
                          onClick={() =>
                            drawerIndex >= 0 &&
                            drawerIndex < list.length - 1 &&
                            openDrawerFor(list[drawerIndex + 1].result_id)
                          }
                        >
                          <ArrowRight />
                        </Button>
                      </Tip>
                    </div>
                  </div>
                )}

                <div className="flex items-center gap-2">
                  {drawerMeta.kind && (
                    <KindIcon kind={drawerMeta.kind} className="size-7 rounded-lg" />
                  )}
                  <SheetTitle>{kindOf(drawerResult.node_id)} · 成员明细</SheetTitle>
                  <Badge tone={drawerMeta.badgeTone} dot={drawerMeta.statusTone === "live"}>
                    {drawerMeta.badgeLabel}
                  </Badge>
                </div>
                <SheetDescription>
                  步骤 {String(drawerIndex + 1).padStart(2, "0")}/{String(list.length).padStart(2, "0")} · 轮次 {shortId(run.run_id, "#")} · 截止 {beijingTime(drawerResult.deadline)}
                  {drawerMeta.summary ? ` · ${drawerMeta.summary}` : ""}
                </SheetDescription>

                <div className="mt-3 grid grid-cols-3 gap-2">
                  <div className="rounded-lg border border-border-soft bg-card px-3 py-1.5">
                    <span className="block text-2xs text-faint">输出成员</span>
                    <b className="font-mono text-sm font-semibold tabular-nums">
                      {drawerMeta.known
                        ? drawerMeta.kind
                          ? resultCountText(drawerMeta.kind, {
                              total: drawerResult.total,
                              rejected_total: 0,
                              skipped_total: 0,
                            })
                          : drawerResult.total
                        : "—"}
                    </b>
                  </div>
                  <div className="rounded-lg border border-border-soft bg-card px-3 py-1.5">
                    <span className="block text-2xs text-faint">未通过</span>
                    <b className="font-mono text-sm font-semibold text-muted-foreground tabular-nums">
                      {drawerResult.rejected_total ?? 0}
                    </b>
                  </div>
                  <div className="rounded-lg border border-border-soft bg-card px-3 py-1.5">
                    <span className="block text-2xs text-faint">不可计算 / 跳过</span>
                    <b className={cn("font-mono text-sm font-semibold tabular-nums", (drawerResult.skipped_total ?? 0) > 0 ? "text-warn-fg" : "text-muted-foreground")}>
                      {drawerResult.skipped_total ?? 0}
                    </b>
                  </div>
                </div>

                {(drawerMeta.outcome || drawerMeta.skips.length > 0) && (
                  <div className="mt-2.5 space-y-1.5">
                    {drawerMeta.outcome && (
                      <Banner
                        tone={
                          drawerMeta.outcomeTone === "fail"
                            ? "fail"
                            : drawerMeta.outcomeTone === "warn"
                              ? "warn"
                              : drawerMeta.outcomeTone === "ok"
                                ? "ok"
                                : drawerMeta.outcomeTone === "info"
                                  ? "info"
                                  : "mute"
                        }
                        variant="inline"
                      >
                        {drawerMeta.outcome}
                      </Banner>
                    )}
                    {drawerMeta.skips.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {drawerMeta.skips.map((skip) => {
                          const id = skip.blocking_plan_id ?? skip.blocking_order_id;
                          const label = `${skip.code} · 跳过 · ${skip.reason}`;
                          return id ? (
                            <a
                              key={skip.intent_id}
                              href={`#/${skip.blocking_plan_id ? "pending/plans" : "execution/orders"}/${encodeURIComponent(id)}`}
                              className="inline-flex items-center gap-1 rounded-md border border-info/25 bg-info/[.07] px-2 py-1 text-2xs text-info transition-colors hover:bg-info/15"
                            >
                              <span>{label} {shortId(id, skip.blocking_plan_id ? "P-" : "O-")}</span>
                              <ArrowUpRight aria-hidden className="size-3 shrink-0" />
                            </a>
                          ) : (
                            <span
                              key={skip.intent_id}
                              className="inline-flex items-center rounded-md border border-warn/25 bg-warn/8 px-2 py-1 text-2xs text-warn-fg"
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
                  title={kindOf(drawerResult.node_id)}
                  node={drawerMeta.node}
                  nodes={nodes}
                  kindName={kindName}
                  catalog={catalog}
                  inDrawer
                />
              </SheetBody>
            </>
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}

/** 根据成员视图与节点类型，返回切页标签。 */
function memberTabLabel(
  nodeKind: GraphNode["config"]["kind"] | undefined,
  tab: "members" | "rejected-members" | "skipped-members",
  result: NodeResult,
): string {
  if (tab === "skipped-members") return `不可计算 ${result.skipped_total ?? 0}`;
  if (tab === "rejected-members") return `未通过 ${result.rejected_total ?? 0}`;
  const noun: Record<GraphNode["config"]["kind"], string> = {
    trigger: "入口",
    source: "候选",
    positions: "持仓",
    filter: "通过",
    set: "结果",
    sort: "已排序",
    take: "保留",
    buy: "买入意图",
    sell: "卖出意图",
  };
  return `${nodeKind ? noun[nodeKind] : "保留"} ${result.total}`;
}

function Members({
  result,
  title,
  node,
  nodes,
  kindName,
  catalog,
  onOpenDrawer,
  inDrawer = false,
}: {
  result: NodeResult;
  title: string;
  node: GraphNode | undefined;
  nodes: GraphNode[];
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  onOpenDrawer?: () => void;
  inDrawer?: boolean;
}) {
  const [kind, setKind] = useState<"members" | "rejected-members" | "skipped-members">("members");
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const limit = 100;
  const members = usePoll(
    async s => ({ kind, offset, page: await api.members(result.result_id, kind, { offset, limit }, s) }),
    [result.result_id, result.status, result.total, result.rejected_total, result.skipped_total, kind, offset],
    { topics: ["runs"] },
  );
  const page = members.data?.kind === kind && members.data.offset === offset ? members.data.page : undefined;
  const rawList = page?.items ?? [];
  const needle = search.trim().toLowerCase();
  const list = needle
    ? rawList.filter((m) => {
        const s = m.subject as { market?: string; code?: string; security?: { market: string; code: string } };
        const code = s.security ? `${s.security.market}${s.security.code}` : `${s.market ?? ""}${s.code ?? ""}`;
        return code.toLowerCase().includes(needle) || (m.name ?? "").toLowerCase().includes(needle);
      })
    : rawList;
  const nodeKind = node?.config.kind;
  const isFilter = nodeKind === "filter";
  const isSort = nodeKind === "sort";
  const isSet = nodeKind === "set";
  const isTrade = nodeKind === "buy" || nodeKind === "sell";
  const filterConfig = node?.config.kind === "filter" ? node.config : undefined;
  const sortConfig = node?.config.kind === "sort" ? node.config : undefined;
  // 合并节点自身快照与成员实际携带的快照，确保条件与输出列名都能解析到真实名称。
  const snapshotIds = Array.from(
    new Set([
      ...(result.snapshot_ids ?? []),
      ...list.flatMap((m) => Object.keys(m.outputs ?? {})),
    ]),
  );
  const snaps = usePoll(
    (s) =>
      Promise.all(snapshotIds.map(id => api.snapshot(id, s))),
    [snapshotIds.join()],
  );
  const memberSnapshotIds = Array.from(
    new Set(list.flatMap((m) => Object.keys(m.outputs ?? {}))),
  );
  // 排序/筛选节点优先按本节点快照顺序展示输出列，其余上游遗留输出附在后面。
  const orderedSnapshotIds = [
    ...(result.snapshot_ids ?? []).filter((id) => memberSnapshotIds.includes(id)),
    ...memberSnapshotIds.filter((id) => !(result.snapshot_ids ?? []).includes(id)),
  ];
  const outputs = orderedSnapshotIds.flatMap((id) => {
    const names = Array.from(new Set(list.flatMap((m) => Object.keys(m.outputs[id] ?? {}))));
    return names.map((name) => ({ id, name }));
  });
  const colName = (id: string, output: string) => {
    const sn = snaps.data?.find((x) => x?.snapshot_id === id);
    if (!sn) return shortId(id, "#");
    const d = sn.definition;
    const name = d.name.split(" · ").pop() || d.name;
    const args = d.parameters.map((p) => sn.use.parameters[p.name] ?? p.default);
    const out = d.outputs.length > 1 ? `.${output}` : "";
    return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}`;
  };
  const isSignalOutput = (id: string, output: string) => {
    const sn = snaps.data?.find((x) => x?.snapshot_id === id);
    return sn?.definition.outputs.find((o) => o.name === output)?.kind === "signal";
  };
  const outputComparison = (id: string, output: string): Comparison | undefined => {
    if (!filterConfig) return undefined;
    const sn = snaps.data?.find((x) => x?.snapshot_id === id);
    if (!sn) return undefined;
    for (const cond of filterConfig.conditions) {
      if (cond.kind === "formula" && sameUse(cond.use, sn.use)) {
        return cond.comparisons[output];
      }
    }
    return undefined;
  };
  const outputSortMeta = (id: string, output: string): string | undefined => {
    if (!sortConfig) return undefined;
    const sn = snaps.data?.find((x) => x?.snapshot_id === id);
    if (!sn) return undefined;
    const term = sortConfig.terms.find(
      (t) => t.use.outputs.includes(output) && sameUse(t.use, sn.use),
    );
    if (!term) return undefined;
    const dir = term.direction === "descending" ? "↓" : "↑";
    return sortConfig.method === "weighted" ? `${dir} 权${term.weight}` : dir;
  };
  const scalarHint = (field: "rank" | "score"): string | undefined => {
    if (!filterConfig) return undefined;
    const rules = filterConfig.conditions
      .filter((c): c is Extract<typeof c, { kind: "scalar" }> => c.kind === "scalar" && c.value === field)
      .map((c) => comparisonLabel(c.comparison));
    return rules.length ? rules.join(" · ") : undefined;
  };
  const rankHint = scalarHint("rank");
  const scoreHint = scalarHint("score");

  // 按节点类型与本页数据共同决定展示列，既避免无意义空列，又突出当前节点的核心维度。
  const hasConditions = isFilter ? list.some((m) => m.conditions.length > 0) : false;
  const hasRank = list.some((m) => m.rank !== null);
  const hasScore =
    sortConfig?.method === "lexicographic"
      ? false
      : list.some((m) => m.score !== null);
  const hasShares = list.some((m) => m.shares !== null);
  const hasSources =
    (isSet || nodeKind === "source") &&
    list.some((m) => m.source_ids.length > (nodeKind === "source" ? 1 : 0));
  const showSeq = isTrade || nodeKind === "take";

  const conditionTitles = filterConfig
    ? filterConfig.conditions.map((cond, idx) => `条件${idx + 1}：${conditionLabel(cond, snaps.data)}`)
    : [];
  const configDetails = nodeConfigDetails(node, nodes, kindName, catalog, snaps.data);

  // 保留原有的筛选切换栏形式，同时非筛选节点若无未通过/跳过记录则收起无意义的零计数 tab。
  const tabs: ("members" | "rejected-members" | "skipped-members")[] = [
    "members",
    ...(isFilter || (result.rejected_total ?? 0) > 0 || kind === "rejected-members"
      ? (["rejected-members"] as const)
      : []),
    ...(isFilter || isSort || (result.skipped_total ?? 0) > 0 || kind === "skipped-members"
      ? (["skipped-members"] as const)
      : []),
  ];

  const scoreHeading =
    sortConfig?.method === "weighted"
      ? "综合分"
      : sortConfig?.method === "single"
        ? "排序值"
        : "得分";

  return (
    <div className={cn("bg-card", inDrawer && "flex min-h-0 flex-1 flex-col")}>
      <ErrorBanner error={snaps.error} className="m-2.5" />
      <div
        className={cn(
          "flex flex-wrap items-center gap-2 border-b border-border-soft bg-inset/40 px-4 py-2",
          inDrawer && "flex-none bg-card",
        )}
      >
        {!inDrawer && <span className="text-xs font-semibold text-foreground">{title} · 成员</span>}
        <Tabs
          value={kind}
          onValueChange={(next) => {
            setKind(next as "members" | "rejected-members" | "skipped-members");
            setOffset(0);
            setSearch("");
          }}
          className={cn(!inDrawer && "ml-1")}
        >
          <TabsList aria-label="成员分类">
            {tabs.map((r) => (
              <TabsTrigger key={r} value={r} className="h-6 py-0">
                {memberTabLabel(nodeKind, r, result)}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <div className="ml-auto flex items-center gap-2">
          {rawList.length > 5 && (
            <div className="relative w-44">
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
          {onOpenDrawer && !inDrawer && (
            <Button size="sm" variant="ghost" className="h-6.5 bg-card px-2" onClick={onOpenDrawer}>
              <PanelRightOpen className="size-3" />
              抽屉展开
            </Button>
          )}
        </div>
      </div>
      {configDetails && (
        <div
          className={cn(
            "flex flex-wrap items-center gap-x-2 gap-y-1.5 border-b border-border-soft bg-inset/25 px-4 py-2 text-2xs",
            inDrawer && "max-h-28 flex-none overflow-y-auto",
          )}
        >
          <span className="inline-flex shrink-0 items-center gap-1 font-medium text-muted-foreground">
            <SlidersHorizontal aria-hidden className="size-3 text-faint" />
            {configDetails.heading}
          </span>
          {configDetails.items.map((item, idx) => (
            <span
              key={idx}
              className="rounded-md border border-border-soft bg-card px-2 py-0.5 font-mono text-body"
            >
              {item}
            </span>
          ))}
        </div>
      )}
      {/* 抽屉内由独立滚动容器同时承接纵横滚动，表头相对自身容器 top-0 吸顶，避免被横向滚动容器压住首行。 */}
      <div className={cn(inDrawer ? "min-h-0 flex-1 overflow-auto" : list.length > 0 && "overflow-x-auto")}>
        {!!list.length && (
          <table className="w-full border-separate border-spacing-0 text-xs">
            <thead>
              <tr
                className={cn(
                  "text-2xs text-faint [&>th]:h-8 [&>th]:whitespace-nowrap [&>th]:border-b [&>th]:border-border-soft [&>th]:bg-inset/70 [&>th]:px-4 [&>th]:text-right [&>th]:font-medium",
                  inDrawer && "[&>th]:sticky [&>th]:top-0 [&>th]:z-10 [&>th]:bg-inset",
                )}
              >
                {showSeq && <th className="w-14 !text-left">顺位</th>}
                <th className="!text-left">证券</th>
                {hasSources && <th className="!text-left">来源策略</th>}
                {hasConditions && (
                  <th>
                    条件（{filterConfig?.combine === "any" ? "任一" : "全部"}）
                  </th>
                )}
                {hasRank && (
                  <th>
                    <Tip content={rankHint ? `条件：${rankHint}` : undefined}>
                      <span>
                        {isSort ? "名次" : "原名次"}
                        {rankHint && (
                          <span className="ml-1 rounded bg-overlay/[.05] px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                            {rankHint}
                          </span>
                        )}
                      </span>
                    </Tip>
                  </th>
                )}
                {hasScore && (
                  <th>
                    <Tip content={scoreHint ? `条件：${scoreHint}` : undefined}>
                      <span>
                        {scoreHeading}
                        {scoreHint && (
                          <span className="ml-1 rounded bg-overlay/[.05] px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                            {scoreHint}
                          </span>
                        )}
                      </span>
                    </Tip>
                  </th>
                )}
                {outputs.map((o) => {
                  const cmp = outputComparison(o.id, o.name);
                  const sortMeta = outputSortMeta(o.id, o.name);
                  const hint = cmp ? comparisonLabel(cmp) : sortMeta;
                  const label = colName(o.id, o.name);
                  return (
                    <th key={`${o.id}:${o.name}`} className="max-w-56 truncate">
                      <Tip content={hint ? `${label} (${hint})` : label}>
                        <span>
                          {label}
                          {hint && (
                            <span className="ml-1 rounded bg-overlay/[.05] px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                              {hint}
                            </span>
                          )}
                        </span>
                      </Tip>
                    </th>
                  );
                })}
                {hasShares && <th>股数</th>}
                {kind === "skipped-members" && <th className="!text-left">原因</th>}
              </tr>
            </thead>
            <tbody>
              {list.map((m, i) => (
                <tr
                  key={i}
                  className="tabular-nums transition-colors even:bg-overlay/[.012] hover:bg-primary/[.04] [&>td]:h-9 [&>td]:whitespace-nowrap [&>td]:border-b [&>td]:border-border-soft [&>td]:px-4 [&>td]:text-right [&:last-child>td]:border-b-0"
                >
                  {showSeq && (
                    <td className="!text-left font-mono">
                      <RankNumber value={offset + i + 1} />
                    </td>
                  )}
                  <td className="!text-left text-body">
                    <MemberSecurity member={m} catalog={catalog} />
                  </td>
                  {hasSources && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {m.source_ids.length
                        ? m.source_ids.map((sid) => strategyLabel(sid, catalog)).join("、")
                        : "—"}
                    </td>
                  )}
                  {hasConditions && (
                    <td className="font-mono">
                      {m.conditions.length ? (
                        <Tip
                          content={
                            <div className="space-y-0.5 whitespace-pre-line">
                              {m.conditions
                                .map(
                                  (p, idx) =>
                                    `${conditionTitles[idx] ?? `条件${idx + 1}`} → ${p ? "通过" : "未通过"}`,
                                )
                                .join("\n")}
                            </div>
                          }
                        >
                          <span className="inline-flex items-center gap-1">
                            {m.conditions.map((p, idx) => (
                              <span
                                key={idx}
                                className={cn(
                                  "inline-grid size-[18px] place-items-center rounded border text-2xs font-semibold",
                                  p
                                    ? "border-ok/30 bg-ok/12 text-ok-fg"
                                    : "border-destructive/30 bg-destructive/12 text-fail-fg",
                                )}
                              >
                                {p ? "✓" : "✗"}
                              </span>
                            ))}
                          </span>
                        </Tip>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {hasRank && (
                    <td className="font-mono">
                      {m.rank === null ? "—" : <RankNumber value={m.rank} />}
                    </td>
                  )}
                  {hasScore && (
                    <td className="font-mono font-medium text-foreground">
                      <Tip content={m.score == null ? undefined : String(m.score)}>
                        <span>{num(m.score)}</span>
                      </Tip>
                    </td>
                  )}
                  {outputs.map((o) => {
                    const v = m.outputs[o.id]?.[o.name];
                    const signal = isSignalOutput(o.id, o.name);
                    const cmp = outputComparison(o.id, o.name);
                    const matched =
                      cmp && typeof v === "number" ? compareValue(cmp, v) : undefined;
                    const isBoolSignal = signal && typeof v === "number";
                    const text = isBoolSignal ? (v !== 0 ? "是" : "否") : num(v);
                    const tip =
                      v == null
                        ? undefined
                        : cmp && matched !== undefined
                          ? `${v}（${comparisonLabel(cmp)}：${matched ? "满足" : "不满足"}）`
                          : String(v);
                    return (
                      <td
                        key={`${o.id}:${o.name}`}
                        className={cn(
                          "font-mono",
                          matched === true && "font-medium text-ok-fg",
                          matched === false && "text-fail-fg",
                        )}
                      >
                        <Tip content={tip}>
                          {isBoolSignal ? (
                            <span
                              className={cn(
                                "inline-flex h-5 items-center rounded-md border px-1.5 text-2xs font-medium",
                                v !== 0
                                  ? "border-ok/30 bg-ok/10 text-ok-fg"
                                  : "border-border-soft bg-overlay/[.03] text-faint",
                              )}
                            >
                              {text}
                            </span>
                          ) : (
                            <span>{text}</span>
                          )}
                        </Tip>
                      </td>
                    );
                  })}
                  {hasShares && (
                    <td className="font-mono font-medium text-foreground">
                      {m.shares === null ? "—" : shares(m.shares)}
                    </td>
                  )}
                  {kind === "skipped-members" && (
                    <td className="max-w-72 truncate !text-left text-2xs text-warn-fg">
                      <Tip content={m.problem?.message}>
                        <span>{m.problem?.message ?? "—"}</span>
                      </Tip>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {!page && !members.error ? (
          <div className="space-y-1.5 px-4 py-3">
            <Skeleton className="h-7 w-full" />
            <Skeleton className="h-7 w-full" />
            <Skeleton className="h-7 w-2/3" />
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
                  : kind === "rejected-members"
                    ? "没有未通过成员"
                    : "没有成员"
            }
            count={list.length}
          />
        )}
      </div>
      {page && page.total > limit && (
        <div className="flex flex-none items-center justify-end gap-2 border-t border-border-soft bg-inset/30 px-4 py-2 text-xs">
          <span className="text-2xs text-muted-foreground">第 {offset + 1}–{offset + rawList.length} 项，共 {page.total} 项</span>
          <Button size="sm" disabled={!offset} onClick={() => setOffset(offset - limit)}>上一页</Button>
          <Button size="sm" disabled={offset + limit >= page.total} onClick={() => setOffset(offset + limit)}>下一页</Button>
        </div>
      )}
    </div>
  );
}

/** 名次 / 顺位徽标：前 3 名以轻量胶囊突出层次。 */
function RankNumber({ value }: { value: number }) {
  if (value <= 3) {
    return (
      <span
        className={cn(
          "inline-grid h-5 min-w-5 place-items-center rounded-md px-1 font-mono text-2xs font-semibold",
          value === 1
            ? "bg-primary/14 text-info"
            : "bg-overlay/[.06] text-foreground",
        )}
      >
        {value}
      </span>
    );
  }
  return <span className="text-muted-foreground">{value}</span>;
}

/** 证券展示：有名称时显示「股票名称（SH600000）」，持仓另附所属单元名。 */
function MemberSecurity({
  member,
  catalog,
}: {
  member: Member;
  catalog: NodeCatalog;
}) {
  const s = member.subject as {
    market?: string;
    code?: string;
    unit_id?: string;
    security?: { market: string; code: string };
  };
  const code = s.security
    ? `${s.security.market}${s.security.code}`
    : `${s.market ?? ""}${s.code ?? ""}`;
  const unit = s.security && s.unit_id ? unitLabel(s.unit_id, catalog) : null;
  return (
    <span className="inline-flex items-baseline gap-1.5">
      {member.name ? (
        <>
          <span className="font-medium text-foreground">{member.name}</span>
          <span className="font-mono text-2xs text-muted-foreground">（{code}）</span>
        </>
      ) : (
        <span className="font-mono">{code}</span>
      )}
      {unit && (
        <span className="text-2xs text-faint">· {unit}</span>
      )}
    </span>
  );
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
  poll: { error: ApiError | undefined; loading: boolean };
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
