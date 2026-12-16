/**
 * 画布左下角浮空工作流快切条与共用工作流选择面板：
 * - 与画布右下角缩放控制条对称，遵循瑞士清算白纸的无色系边框与微阴影体系；
 * - 固定单行可见槽位（按视口宽度自适应 2~4 项），置顶与最近访问优先，当前激活项始终可见；
 * - 末尾「+N ▾」向上弹出全量检索、置顶管理、新建与归档切换面板。
 */
import { Check, ChevronUp, Pin, Plus, Search } from "lucide-react";
import { useMemo, useState, type KeyboardEvent } from "react";

import type { ApiError } from "@/api/client";
import type { Workflow } from "@/api/resources";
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
import type { Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";
import { rankWorkflows, selectDockWorkflows, useWorkflowPrefs } from "@/lib/workflow-prefs";

export function workflowScheduleState(w: Workflow): [string, Tone] {
  if (w.archived) return ["已归档", "mute"];
  return w.paused ? ["已暂停", "warn"] : ["调度中", "ok"];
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
}

/** 顶栏下拉与左下角「+N」弹层共用的工作流列表面板（支持搜索、键盘选择、置顶与归档开关）。 */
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
      <ul className="max-h-72 overflow-y-auto py-1">
        {filtered.map((w, idx) => {
          const on = current?.workflow_id === w.workflow_id;
          const highlighted = idx === clampedIndex && showSearch;
          const pinned = isPinned(w.workflow_id);
          const [sched, schedTone] = workflowScheduleState(w);
          return (
            <li key={w.workflow_id} className="group/item relative flex items-center">
              <button
                type="button"
                aria-current={on || undefined}
                onMouseEnter={() => setActiveIndex(idx)}
                onClick={() => {
                  onClose();
                  onSelect(w);
                }}
                className={cn(
                  "flex w-full items-center gap-2.5 py-2 pr-14 pl-3 text-left transition-colors hover:bg-overlay/[.04]",
                  (on || highlighted) && "bg-muted/80",
                  w.archived && "opacity-60",
                )}
              >
                <StatusDot tone={schedTone} />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1">
                    <span className="truncate text-xs font-medium">{w.name}</span>
                  </span>
                  <span className="block text-2xs text-faint">{sched}</span>
                </span>
              </button>
              <div className="absolute right-2 flex items-center gap-1">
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
                        "grid size-6 place-items-center rounded-md transition-colors hover:bg-overlay/[.08] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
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
          <span>按置顶与最近访问排序</span>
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
}

/** 画布左下角浮空工作流快切条：固定单行槽位 + 末尾向上弹层。 */
export function WorkflowDock({
  list,
  current,
  archivedCount,
  showArchived,
  onShowArchived,
  poll,
  onSelect,
  onCreate,
}: WorkflowDockProps) {
  const [open, setOpen] = useState(false);
  const { pinnedIds, recentIds, isPinned } = useWorkflowPrefs();
  const isWide = useMediaQuery("(min-width: 1280px)");
  const isMedium = useMediaQuery("(min-width: 768px)");
  const maxSlots = isWide ? 4 : isMedium ? 3 : 2;

  const { visible, overflow } = useMemo(
    () => selectDockWorkflows(list, current?.workflow_id, pinnedIds, recentIds, maxSlots),
    [list, current?.workflow_id, pinnedIds, recentIds, maxSlots],
  );

  if (!list.length) return null;

  return (
    <nav
      aria-label="快速切换工作流"
      data-canvas-ui
      onPointerDown={(e) => e.stopPropagation()}
      className="absolute bottom-3 left-3 z-10 max-w-[calc(100%-252px)]"
    >
      <div className="flex items-center gap-0.5 rounded-lg border border-border bg-card p-0.5 shadow-control">
        {visible.map((w) => {
          const on = current?.workflow_id === w.workflow_id;
          const pinned = isPinned(w.workflow_id);
          const [sched, schedTone] = workflowScheduleState(w);
          return (
            <Tip key={w.workflow_id} side="top" content={`${w.name} · ${sched}`}>
              <button
                type="button"
                aria-current={on ? "page" : undefined}
                onClick={() => {
                  if (!on) onSelect(w);
                }}
                className={cn(
                  "flex h-6 max-w-[136px] min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-2 text-2xs transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                  on
                    ? "bg-accent font-medium text-foreground"
                    : "text-muted-foreground hover:bg-overlay/[.045] hover:text-foreground",
                  w.archived && "opacity-60",
                )}
              >
                <StatusDot tone={schedTone} />
                {pinned && <Pin aria-hidden className="size-2.5 flex-none text-faint" />}
                <span className="truncate">{w.name}</span>
              </button>
            </Tip>
          );
        })}

        <Separator orientation="vertical" className="mx-0.5 h-3.5" />

        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger
            aria-label={
              overflow.length > 0
                ? `展开其余 ${overflow.length} 个工作流`
                : "展开全部工作流与置顶管理"
            }
            className={cn(
              "flex h-6 cursor-pointer items-center gap-1 rounded-md px-1.5 text-2xs font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
              open && "bg-accent text-foreground",
            )}
          >
            {overflow.length > 0 && (
              <span className="font-mono tabular-nums">+{overflow.length}</span>
            )}
            <ChevronUp
              aria-hidden
              className={cn("size-3.5 transition-transform duration-150", open && "rotate-180")}
            />
          </PopoverTrigger>
          <PopoverContent side="top" align="start" sideOffset={8} className="w-80 p-0">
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
            />
          </PopoverContent>
        </Popover>
      </div>
    </nav>
  );
}
