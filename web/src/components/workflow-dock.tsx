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

function permPillClass(summary: SubmissionSummary): string {
  if (summary.level === "all") {
    return "border-ok/25 bg-ok/10 text-ok-fg hover:bg-ok/16";
  }
  if (summary.level === "partial") {
    return "border-warn/30 bg-warn/10 text-warn-fg hover:bg-warn/16";
  }
  return "border-border-soft bg-inset/80 text-faint hover:border-border hover:text-muted-foreground";
}

function DockPermissionTag({ w }: { w: Workflow }) {
  if (w.archived) return null;
  const live = workflowSubmissionSummary(w, "live");
  const sim = workflowSubmissionSummary(w, "simulated");
  const showLive = live.level === "all" || live.level === "partial";
  const showSim = sim.level === "all" || sim.level === "partial";
  if (!showLive && !showSim) return null;
  return (
    <span className="flex flex-none items-center gap-0.5">
      {showLive && (
        <span
          className={cn(
            "rounded px-1 py-px font-mono text-[9.5px] leading-none font-medium tabular-nums",
            live.level === "all" ? "bg-ok/12 text-ok-fg" : "bg-warn/14 text-warn-fg",
          )}
        >
          {live.level === "partial" ? `实${live.shortLabel}` : "实"}
        </span>
      )}
      {showSim && (
        <span
          className={cn(
            "rounded px-1 py-px font-mono text-[9.5px] leading-none font-medium tabular-nums",
            sim.level === "all" ? "bg-info/12 text-info-fg" : "bg-warn/14 text-warn-fg",
          )}
        >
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
    <div onKeyDown={handleKeyDown}>
      <div className="flex h-10 items-center gap-2 border-b px-3">
        <span className="text-xs font-semibold">工作流</span>
        <CountBadge value={list.length} />
        <Button
          size="sm"
          variant="ghost"
          className="ml-auto h-6 px-2"
          onClick={() => {
            onClose();
            onCreate();
          }}
        >
          <Plus />
          新建
        </Button>
      </div>
      {showSearch && (
        <div className="relative border-b p-2">
          <Search aria-hidden className="pointer-events-none absolute top-1/2 left-4 size-3.5 -translate-y-1/2 text-faint" />
          <Input
            aria-label="搜索工作流"
            placeholder="按名称筛选…"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveIndex(0);
            }}
            className="h-7 pl-7 text-2xs"
          />
        </div>
      )}
      <ul className="max-h-80 divide-y divide-border-soft/70 overflow-y-auto py-0.5">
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
                "group/item flex flex-col gap-1.5 px-3 py-2 transition-colors hover:bg-overlay/[.04]",
                (on || highlighted) && "bg-muted/70",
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
                  className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring rounded"
                >
                  <StatusDot tone={schedTone} />
                  <span className="truncate text-xs font-medium text-foreground">{w.name}</span>
                  <span className="flex-none text-2xs text-faint">{sched}</span>
                </button>
                <div className="flex flex-none items-center gap-1">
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
                  {on && <Check aria-hidden className="size-3.5 flex-none text-foreground" />}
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
                      className={cn(
                        "inline-flex h-5 cursor-pointer items-center gap-1 rounded border px-1.5 font-mono text-[10.5px] leading-none transition-colors tabular-nums disabled:cursor-default disabled:opacity-60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        permPillClass(live),
                      )}
                    >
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
                      className={cn(
                        "inline-flex h-5 cursor-pointer items-center gap-1 rounded border px-1.5 font-mono text-[10.5px] leading-none transition-colors tabular-nums disabled:cursor-default disabled:opacity-60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        permPillClass(sim),
                      )}
                    >
                      <span>模拟：{sim.label}</span>
                    </button>
                  </Tip>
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
      <div className="flex items-center justify-between gap-2 border-t px-3 py-2 text-2xs text-faint">
        {archivedCount > 0 ? (
          <Label className="flex cursor-pointer items-center gap-2 text-2xs font-normal text-faint hover:text-muted-foreground">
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
        <kbd className="rounded border border-border-soft bg-inset px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
          Ctrl K
        </kbd>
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
}

/** 画布左上角浮空工作流快切条：固定单行槽位 + 末尾向下态势/快控弹层。 */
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
}: WorkflowDockProps) {
  const [open, setOpen] = useState(false);
  const { pinnedIds, recentIds, isPinned } = useWorkflowPrefs();
  const control = useWorkflowQuickControl(onChanged);
  const isWide = useMediaQuery("(min-width: 1280px)");
  const isMedium = useMediaQuery("(min-width: 768px)");
  const maxSlots = isWide ? 4 : isMedium ? 3 : 2;

  const { visible, overflow } = useMemo(
    () => selectDockWorkflows(list, current?.workflow_id, pinnedIds, recentIds, maxSlots),
    [list, current?.workflow_id, pinnedIds, recentIds, maxSlots],
  );

  if (!list.length) return null;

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
                      ? "bg-accent font-medium text-foreground"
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
