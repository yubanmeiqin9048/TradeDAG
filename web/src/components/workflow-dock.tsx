/**
 * 画布左上角浮空工作流快切条与工作流态势面板：
 * - 锚定于画布左上角（top-3 left-3），与右下角缩放条错落对称，零遮挡底排卖出链路；
 * - 胶囊按视口宽度展示 2~4 个常用/最近工作流，仅在开放实盘或模拟许可时亮出克制单字微标，悬停展示完整调度与提交许可；
 * - 末尾「+N ▾」向下展开工作流态势与就地快控面板：支持搜索、键盘导航、置顶、整图暂停/恢复与实盘/模拟提交许可开关。
 */
import { Check, ChevronDown, Pause, Pin, Play, Plus, Search } from "lucide-react";
import { useMemo, useState, type KeyboardEvent } from "react";

import type { ApiError } from "@/api/client";
import type { TradingEnvironment, Workflow } from "@/api/resources";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { CountBadge } from "@/components/ui/count-badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusDot } from "@/components/ui/status-dot";
import { Tip } from "@/components/ui/tooltip";
import { useMediaQuery } from "@/hooks/use-media-query";
import { useWorkflowQuickControl } from "@/hooks/use-workflow-quick-control";
import { cn } from "@/lib/utils";
import { rankWorkflows, selectDockWorkflows, useWorkflowPrefs } from "@/lib/workflow-prefs";
import {
  workflowScheduleState,
  workflowSubmissionSummary,
  workflowTooltipText,
  type SubmissionSummary,
} from "@/lib/workflow-summary";

export { workflowScheduleState };

function permDotTone(summary: SubmissionSummary): "ok" | "warn" | "mute" {
  if (summary.level === "all") return "ok";
  if (summary.level === "partial") return "warn";
  return "mute";
}

function DockPermissionTag({ w }: { w: Workflow }) {
  if (w.archived) return null;
  const live = workflowSubmissionSummary(w, "live");
  const sim = workflowSubmissionSummary(w, "simulated");
  const showLive = live.level === "all" || live.level === "partial";
  const showSim = sim.level === "all" || sim.level === "partial";
  if (!showLive && !showSim) return null;
  return (
    <span className="flex flex-none items-center gap-1">
      {showLive && (
        <span className="inline-flex h-4 items-center gap-1 rounded-md border border-border-soft bg-card px-1 font-mono text-[10px] leading-none font-medium text-muted-foreground tabular-nums">
          <i aria-hidden className={cn("size-1 rounded-full", live.level === "all" ? "bg-ok" : "bg-warn")} />
          {live.level === "partial" ? `实${live.shortLabel}` : "实"}
        </span>
      )}
      {showSim && (
        <span className="inline-flex h-4 items-center gap-1 rounded-md border border-border-soft bg-card px-1 font-mono text-[10px] leading-none font-medium text-muted-foreground tabular-nums">
          <i aria-hidden className={cn("size-1 rounded-full", sim.level === "all" ? "bg-ok" : "bg-warn")} />
          {sim.level === "partial" ? `模${sim.shortLabel}` : "模"}
        </span>
      )}
    </span>
  );
}

export interface WorkflowPickerPanelProps {
  list: Workflow[];
  current?: Workflow;
  archivedCount: number;
  showArchived: boolean;
  onShowArchived: (v: boolean) => void;
  poll: { error: ApiError | undefined; loading: boolean };
  onSelect: (w: Workflow) => void;
  onCreate: () => void;
  onClose: () => void;
  alwaysShowSearch?: boolean;
  busyId?: string | null;
  onToggleSchedule?: (w: Workflow) => void;
  onRequestAuthorize?: (w: Workflow, env: TradingEnvironment, next: boolean) => void;
}

/** 左上角浮空条展开的工作流态势与就地快控面板。 */
export function WorkflowPickerPanel({
  list,
  current,
  archivedCount,
  showArchived,
  onShowArchived,
  poll,
  onSelect,
  onCreate,
  onClose,
  alwaysShowSearch = false,
  busyId,
  onToggleSchedule,
  onRequestAuthorize,
}: WorkflowPickerPanelProps) {
  const { pinnedIds, recentIds, isPinned, togglePin } = useWorkflowPrefs();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);

  const ranked = useMemo(
    () => rankWorkflows(list, pinnedIds, recentIds),
    [list, pinnedIds, recentIds],
  );
  const needle = query.trim().toLowerCase();
  const filtered = useMemo(
    () => (needle ? ranked.filter((w) => w.name.toLowerCase().includes(needle)) : ranked),
    [ranked, needle],
  );
  const showSearch = alwaysShowSearch || list.length > 3;
  const clampedIndex = filtered.length > 0 ? Math.min(activeIndex, filtered.length - 1) : -1;

  const handleKeyDown = (e: KeyboardEvent) => {
    if (!filtered.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex((i) => (i + 1) % filtered.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex((i) => (i - 1 + filtered.length) % filtered.length);
    } else if (e.key === "Enter" && clampedIndex >= 0) {
      const target = filtered[clampedIndex];
      if (target) {
        e.preventDefault();
        onClose();
        onSelect(target);
      }
    }
  };

  return (
    <div onKeyDown={handleKeyDown} className="overflow-hidden">
      <div className="flex h-10 items-center gap-2 border-b border-border-soft bg-inset/45 px-3.5">
        <span className="text-xs font-semibold text-foreground">工作流</span>
        <CountBadge value={list.length} />
        <Button
          size="sm"
          variant="secondary"
          className="ml-auto h-6 gap-1 px-2 text-2xs"
          onClick={() => {
            onClose();
            onCreate();
          }}
        >
          <Plus className="size-3" />
          新建
        </Button>
      </div>
      {showSearch && (
        <div className="relative border-b border-border-soft bg-background/60 p-2">
          <Search aria-hidden className="pointer-events-none absolute top-1/2 left-4 size-3.5 -translate-y-1/2 text-faint" />
          <Input
            aria-label="搜索工作流"
            placeholder="按名称筛选…"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveIndex(0);
            }}
            className="h-7 bg-card pl-7 text-2xs"
          />
        </div>
      )}
      <ul className="max-h-80 space-y-1 overflow-y-auto p-1.5">
        {filtered.map((w, idx) => {
          const on = current?.workflow_id === w.workflow_id;
          const highlighted = idx === clampedIndex && showSearch;
          const pinned = isPinned(w.workflow_id);
          const busy = busyId === w.workflow_id;
          const [sched, schedTone] = workflowScheduleState(w);
          const live = workflowSubmissionSummary(w, "live");
          const sim = workflowSubmissionSummary(w, "simulated");
          const canAuthorize = !w.archived && (w.entry_count ?? 0) > 0 && Boolean(onRequestAuthorize);
          const liveAllowNext = live.level !== "all";
          const simAllowNext = sim.level !== "all";

          return (
            <li
              key={w.workflow_id}
              onMouseEnter={() => setActiveIndex(idx)}
              className={cn(
                "group/item flex flex-col gap-2 rounded-lg border px-2.5 py-2 transition-colors",
                on
                  ? "border-border-soft bg-inset/90"
                  : highlighted
                    ? "border-transparent bg-muted/70"
                    : "border-transparent hover:bg-overlay/[.04]",
                w.archived && "opacity-60",
              )}
            >
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  aria-current={on || undefined}
                  onClick={() => {
                    onClose();
                    onSelect(w);
                  }}
                  className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 rounded text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <StatusDot tone={schedTone} />
                  <span className="truncate text-xs font-medium text-foreground">{w.name}</span>
                  <span className="flex-none text-2xs text-muted-foreground">{sched}</span>
                  {on && <Check aria-hidden className="size-3.5 flex-none text-foreground" />}
                </button>
                <div className="flex flex-none items-center gap-0.5">
                  {!w.archived && (
                    <Tip content={pinned ? "取消置顶" : "置顶到常用快切"}>
                      <button
                        type="button"
                        aria-label={pinned ? `取消置顶 ${w.name}` : `置顶 ${w.name}`}
                        aria-pressed={pinned}
                        onClick={(e) => {
                          e.stopPropagation();
                          togglePin(w.workflow_id);
                        }}
                        className={cn(
                          "grid size-6 cursor-pointer place-items-center rounded-md transition-colors hover:bg-overlay/[.08] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                          pinned
                            ? "text-foreground opacity-100"
                            : "text-faint opacity-0 group-hover/item:opacity-100 focus-visible:opacity-100",
                        )}
                      >
                        <Pin className={cn("size-3", pinned && "fill-current")} />
                      </button>
                    </Tip>
                  )}
                  {!w.archived && onToggleSchedule && (
                    <Tip content={w.paused ? "恢复调度" : "暂停调度"}>
                      <button
                        type="button"
                        disabled={busy}
                        aria-label={w.paused ? `恢复调度 ${w.name}` : `暂停调度 ${w.name}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          onToggleSchedule(w);
                        }}
                        className="grid size-6 cursor-pointer place-items-center rounded-md text-muted-foreground transition-colors hover:bg-overlay/[.08] hover:text-foreground disabled:opacity-40 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                      >
                        {w.paused ? <Play className="size-3" /> : <Pause className="size-3" />}
                      </button>
                    </Tip>
                  )}
                </div>
              </div>

              {!w.archived && (
                <div className="flex flex-wrap items-center gap-1.5 pl-3.5">
                  <Tip
                    content={
                      canAuthorize
                        ? liveAllowNext
                          ? "点击允许全部入口实盘提交（需确认）"
                          : "点击立即禁止全部入口实盘提交"
                        : "当前无触发入口，请在编辑图添加入口"
                    }
                  >
                    <button
                      type="button"
                      disabled={!canAuthorize || busy}
                      aria-label={`${w.name} 实盘：${live.label}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        onRequestAuthorize?.(w, "live", liveAllowNext);
                      }}
                      className="inline-flex h-5 cursor-pointer items-center gap-1.5 rounded-md border border-border-soft bg-card px-1.5 text-2xs font-medium text-body transition-colors hover:border-border hover:bg-accent disabled:cursor-default disabled:opacity-55 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    >
                      <StatusDot tone={permDotTone(live)} />
                      <span>实盘：{live.label}</span>
                    </button>
                  </Tip>
                  <Tip
                    content={
                      canAuthorize
                        ? simAllowNext
                          ? "点击允许全部入口模拟提交（需确认）"
                          : "点击立即禁止全部入口模拟提交"
                        : "当前无触发入口，请在编辑图添加入口"
                    }
                  >
                    <button
                      type="button"
                      disabled={!canAuthorize || busy}
                      aria-label={`${w.name} 模拟：${sim.label}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        onRequestAuthorize?.(w, "simulated", simAllowNext);
                      }}
                      className="inline-flex h-5 cursor-pointer items-center gap-1.5 rounded-md border border-border-soft bg-card px-1.5 text-2xs font-medium text-body transition-colors hover:border-border hover:bg-accent disabled:cursor-default disabled:opacity-55 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    >
                      <StatusDot tone={permDotTone(sim)} />
                      <span>模拟：{sim.label}</span>
                    </button>
                  </Tip>
                  <span className="ml-auto text-2xs text-faint">{sched}</span>
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {filtered.length === 0 && (
        poll.loading ? (
          <div className="space-y-1.5 px-4 py-3">
            <Skeleton className="h-6 w-full" />
            <Skeleton className="h-6 w-3/4" />
          </div>
        ) : poll.error ? (
          <div className="px-3 py-2">
            <Banner tone="warn" variant="inline">
              {poll.error.problem.message}
            </Banner>
          </div>
        ) : (
          <div className="px-3 py-4 text-center text-2xs text-faint">
            {needle ? "没有匹配的工作流" : "尚无工作流 · 点右上角「新建」创建"}
          </div>
        )
      )}
      <div className="flex items-center justify-between gap-2 border-t border-border-soft bg-inset/45 px-3.5 py-2 text-2xs text-faint">
        {archivedCount > 0 ? (
          <Label className="flex cursor-pointer items-center gap-2 text-2xs font-normal text-muted-foreground hover:text-foreground">
            <Checkbox
              className="size-3.5"
              checked={showArchived}
              onCheckedChange={onShowArchived}
            />
            显示已归档（{archivedCount}）
          </Label>
        ) : (
          <span>点击许可徽标可就地切换</span>
        )}
        <span className="font-mono text-[10px] text-faint">Ctrl K 全站快切</span>
      </div>
    </div>
  );
}

export interface WorkflowDockProps {
  list: Workflow[];
  current?: Workflow;
  archivedCount: number;
  showArchived: boolean;
  onShowArchived: (v: boolean) => void;
  poll: { error: ApiError | undefined; loading: boolean };
  onSelect: (w: Workflow) => void;
  onCreate: () => void;
  onChanged?: () => void;
  /** header 嵌于工作室单行顶栏左侧（默认推荐，不遮挡画布）；floating 保留浮空形态供兼容复用。 */
  variant?: "header" | "floating";
}

/** 工作流快切条：单行槽位 + 末尾向下态势/快控弹层，默认可内嵌于工作室顶栏左侧。 */
export function WorkflowDock({
  list,
  current,
  archivedCount,
  showArchived,
  onShowArchived,
  poll,
  onSelect,
  onCreate,
  onChanged,
  variant = "floating",
}: WorkflowDockProps) {
  const [open, setOpen] = useState(false);
  const { pinnedIds, recentIds, isPinned } = useWorkflowPrefs();
  const control = useWorkflowQuickControl(onChanged);
  const isWide = useMediaQuery("(min-width: 1280px)");
  const isMedium = useMediaQuery("(min-width: 768px)");
  const maxSlots =
    variant === "header" ? (isWide ? 3 : isMedium ? 2 : 1) : isWide ? 4 : isMedium ? 3 : 2;

  const { visible, overflow } = useMemo(
    () => selectDockWorkflows(list, current?.workflow_id, pinnedIds, recentIds, maxSlots),
    [list, current?.workflow_id, pinnedIds, recentIds, maxSlots],
  );

  if (!list.length) return null;

  const isHeader = variant === "header";

  if (isHeader) {
    const activeWf = current ?? list[0];
    const [activeSched, activeSchedTone] = workflowScheduleState(activeWf);
    return (
      <>
        <nav aria-label="切换工作流" className="flex min-w-0 shrink items-center">
          <Popover
            open={open}
            onOpenChange={(next) => {
              if (!next && control.confirmOpen) return;
              setOpen(next);
            }}
          >
            <Tip side="bottom" content={`${activeWf.name} · ${activeSched} · 点击切换或新建工作流`}>
              <PopoverTrigger
                aria-label={`切换工作流：${activeWf.name}`}
                className={cn(
                  "flex h-7 max-w-[220px] min-w-0 cursor-pointer items-center gap-2 rounded-md border border-border-soft bg-inset/60 px-2.5 text-xs font-medium text-foreground transition-colors hover:border-border hover:bg-accent/70 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                  open && "border-border bg-accent",
                  activeWf.archived && "opacity-70",
                )}
              >
                <StatusDot tone={activeSchedTone} />
                <span className="truncate">{activeWf.name}</span>
                {list.length > 1 && (
                  <span className="flex-none font-mono text-[10px] text-faint tabular-nums">
                    {list.length}
                  </span>
                )}
                <ChevronDown
                  aria-hidden
                  className={cn(
                    "size-3.5 flex-none text-faint transition-transform duration-150",
                    open && "rotate-180 text-foreground",
                  )}
                />
              </PopoverTrigger>
            </Tip>
            <PopoverContent
              side="bottom"
              align="start"
              sideOffset={8}
              className="w-[380px] max-w-[calc(100vw-24px)] p-0"
            >
              <WorkflowPickerPanel
                list={list}
                current={current}
                archivedCount={archivedCount}
                showArchived={showArchived}
                onShowArchived={onShowArchived}
                poll={poll}
                busyId={control.busyId}
                onSelect={onSelect}
                onCreate={onCreate}
                alwaysShowSearch={list.length > 3}
                onToggleSchedule={(w) => void control.toggleSchedule(w)}
                onRequestAuthorize={control.requestAuthorize}
                onClose={() => setOpen(false)}
              />
            </PopoverContent>
          </Popover>
        </nav>
        {control.confirmDialog}
      </>
    );
  }

  return (
    <>
      <nav
        aria-label="快速切换工作流"
        data-canvas-ui
        onPointerDown={(e) => e.stopPropagation()}
        className="absolute top-3 left-3 z-20 max-w-[calc(100%-24px)]"
      >
        <div className="flex items-center gap-0.5 rounded-lg border border-border bg-card/95 p-0.5 shadow-control backdrop-blur-xs">
          {visible.map((w) => {
            const on = current?.workflow_id === w.workflow_id;
            const pinned = isPinned(w.workflow_id);
            const [, schedTone] = workflowScheduleState(w);
            return (
              <Tip key={w.workflow_id} side="bottom" content={workflowTooltipText(w)}>
                <button
                  type="button"
                  aria-current={on ? "page" : undefined}
                  onClick={() => {
                    if (!on) onSelect(w);
                  }}
                  className={cn(
                    "flex h-6 max-w-[168px] min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-2 text-2xs transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                    on
                      ? "bg-card font-medium text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
                      : "text-muted-foreground hover:bg-overlay/[.045] hover:text-foreground",
                    w.archived && "opacity-60",
                  )}
                >
                  <StatusDot tone={schedTone} />
                  {pinned && <Pin aria-hidden className="size-2.5 flex-none text-faint" />}
                  <span className="truncate">{w.name}</span>
                  <DockPermissionTag w={w} />
                </button>
              </Tip>
            );
          })}

          <Separator orientation="vertical" className="mx-0.5 h-3.5" />

          <Popover
            open={open}
            onOpenChange={(next) => {
              if (!next && control.confirmOpen) return;
              setOpen(next);
            }}
          >
            <PopoverTrigger
              aria-label={
                overflow.length > 0
                  ? `展开其余 ${overflow.length} 个工作流`
                  : "展开全部工作流与许可控制"
              }
              className={cn(
                "flex h-6 cursor-pointer items-center gap-1 rounded-md px-1.5 text-2xs font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                open && "bg-accent text-foreground",
              )}
            >
              {overflow.length > 0 && (
                <span className="font-mono tabular-nums">+{overflow.length}</span>
              )}
              <ChevronDown
                aria-hidden
                className={cn("size-3.5 transition-transform duration-150", open && "rotate-180")}
              />
            </PopoverTrigger>
            <PopoverContent side="bottom" align="start" sideOffset={8} className="w-[380px] max-w-[calc(100vw-24px)] p-0">
              <WorkflowPickerPanel
                list={list}
                current={current}
                archivedCount={archivedCount}
                showArchived={showArchived}
                onShowArchived={onShowArchived}
                poll={poll}
                onSelect={onSelect}
                onCreate={onCreate}
                onClose={() => setOpen(false)}
                alwaysShowSearch={overflow.length > 0 || list.length > 3}
                busyId={control.busyId}
                onToggleSchedule={(w) => void control.toggleSchedule(w)}
                onRequestAuthorize={control.requestAuthorize}
              />
            </PopoverContent>
          </Popover>
        </div>
      </nav>
      {control.confirmDialog}
    </>
  );
}
