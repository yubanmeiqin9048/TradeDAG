import {
  Check,
  ChevronDown,
  Ellipsis,
  Play,
  Plus,
  Search,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { type Workflow } from "@/shared/api/resources";
import { EnvironmentDot } from "@/shared/components/environment-pill";
import { useAction } from "@/shared/hooks/use-command";
import { type WorkflowTriggerSummary } from "@/shared/lib/entry-summary";
import { cn } from "@/shared/lib/utils";
import { workflowScheduleState } from "@/shared/lib/workflow-summary";
import { Badge } from "@/shared/ui/badge";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/dropdown-menu";
import { Input } from "@/shared/ui/input";
import { Label } from "@/shared/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/popover";
import { StatusDot } from "@/shared/ui/status-dot";

export function TriggerHoverPreview({ summary }: { summary: WorkflowTriggerSummary }) {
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


export function WorkflowFormDialog({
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
export function MoreMenu({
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


export function StudioWorkflowSwitcher({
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
