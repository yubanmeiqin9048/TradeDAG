import {
  Archive,
  Copy,
  Ellipsis,
  Eye,
  History,
  Pause,
  PenLine,
  Pencil,
  Pin,
  Play,
  Plus,
  RotateCcw,
  Search,
  Workflow as WorkflowIcon,
} from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate } from "@tanstack/react-router";

import type { ApiError } from "@/api/client";
import { api, type Workflow } from "@/api/resources";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusDot } from "@/components/ui/status-dot";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/components/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { toast } from "@/components/ui/toast";
import { useAction } from "@/hooks/use-command";
import { useWorkflowQuickControl } from "@/hooks/use-workflow-quick-control";
import { shortId } from "@/lib/format";
import { cn } from "@/lib/utils";
import { rankWorkflows, useWorkflowPrefs } from "@/lib/workflow-prefs";
import { workflowScheduleState, workflowSubmissionSummary } from "@/lib/workflow-summary";

type ListFilter = "active" | "running" | "paused" | "archived";

export interface WorkflowListPageProps {
  workflows: Workflow[];
  loading: boolean;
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
  error,
  initialFilter,
  onRefresh,
  onChanged,
  onCreate,
  onRename,
  onCopy,
}: WorkflowListPageProps) {
  const navigate = useNavigate();
  const { pinnedIds, recentIds, isPinned, togglePin } = useWorkflowPrefs();
  const [filter, setFilter] = useState<ListFilter>(initialFilter === "running" ? "running" : "active");
  const [query, setQuery] = useState("");
  const [archiveTarget, setArchiveTarget] = useState<Workflow | null>(null);

  const quick = useWorkflowQuickControl(onChanged);
  const wfAction = useAction(api.workflowAction);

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

  const openStudio = (workflowId: string, tab: "edit" | "runs" = "edit") => {
    if (tab === "runs") {
      void navigate({ to: "/workflows/$workflowId/runs", params: { workflowId } });
    } else {
      void navigate({ to: "/workflows/$workflowId", params: { workflowId } });
    }
  };

  const handleArchiveConfirm = async () => {
    if (!archiveTarget) return;
    const target = archiveTarget;
    if (await wfAction.run(target.workflow_id, "archive")) {
      setArchiveTarget(null);
      onChanged();
      toast.success("工作流已归档", target.name);
    }
  };

  const handleRestore = async (wf: Workflow) => {
    if (await wfAction.run(wf.workflow_id, "restore")) {
      onChanged();
      toast.success("工作流已恢复", wf.name);
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-4 sm:px-6">
      <div className="mx-auto flex w-full max-w-[1360px] flex-col gap-4">
        {/* 顶部概览带：克制的 4 项无框发丝指标 */}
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
              {archivedCount > 0 && (
                <span className="text-2xs text-faint">另 {archivedCount} 已归档</span>
              )}
            </div>
          </div>
          <div className="px-4 py-3">
            <div className="text-2xs font-medium text-muted-foreground">调度运行中</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="font-mono text-lg font-semibold text-foreground tabular-nums">
                {runningCount}
              </span>
              <span className="text-2xs text-faint">{pausedCount} 已暂停</span>
            </div>
          </div>
          <div className="px-4 py-3">
            <div className="text-2xs font-medium text-muted-foreground">已开实盘许可</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="font-mono text-lg font-semibold text-foreground tabular-nums">
                {liveAllowedCount}
              </span>
              <span className="text-2xs text-faint">按入口单独控制</span>
            </div>
          </div>
          <div className="px-4 py-3">
            <div className="text-2xs font-medium text-muted-foreground">含未发布草稿</div>
            <div className="mt-1 flex items-baseline gap-2">
              <span
                className={cn(
                  "font-mono text-lg font-semibold tabular-nums",
                  draftCount > 0 ? "text-warn-fg" : "text-foreground",
                )}
              >
                {draftCount}
              </span>
              <span className="text-2xs text-faint">发布后才作用于正式轮次</span>
            </div>
          </div>
        </section>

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
              className="h-8 bg-card pl-8 text-xs"
            />
          </div>

          <div className="ml-auto flex items-center gap-2">
            <RefreshButton onRefresh={onRefresh} label="刷新工作流列表" />
            <Button size="sm" variant="primary" onClick={onCreate}>
              <Plus />
              新建工作流
            </Button>
          </div>
        </div>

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
                <Button size="sm" variant="secondary" onClick={() => void onRefresh()}>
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
          <div className="overflow-hidden rounded-xl border border-border-soft bg-card shadow-surface">
            <DataTable>
              <DataTableHeader sticky={false}>
                <DataTableRow interactive={false} className="bg-inset/60">
                  <DataTableHead className="w-[34%] pl-4">工作流</DataTableHead>
                  <DataTableHead className="w-[18%]">调度状态</DataTableHead>
                  <DataTableHead className="w-[24%]">提交许可（实盘 / 模拟）</DataTableHead>
                  <DataTableHead className="w-[10%]">当前修订</DataTableHead>
                  <DataTableHead className="w-[14%] pr-4 text-right">操作</DataTableHead>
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

                  return (
                    <DataTableRow
                      key={w.workflow_id}
                      className={cn(
                        "group/row cursor-pointer transition-colors hover:bg-inset/50",
                        w.archived && "opacity-70",
                      )}
                      onClick={() => openStudio(w.workflow_id, "edit")}
                    >
                      <DataTableCell className="py-3 pl-4">
                        <div className="flex items-center gap-2.5">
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
                                "grid size-6 flex-none place-items-center rounded-md transition-colors hover:bg-accent",
                                pinned
                                  ? "text-primary opacity-100"
                                  : "text-faint opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100",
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
                                <Badge tone="warn" className="h-[18px] px-1.5 text-[10px]">
                                  草稿未发布
                                </Badge>
                              )}
                            </div>
                            <div className="mt-0.5 flex items-center gap-2 font-mono text-[11px] text-faint">
                              <span>{shortId(w.workflow_id, "W-")}</span>
                              <span>·</span>
                              <span>{w.entry_count} 个触发入口</span>
                            </div>
                          </div>
                        </div>
                      </DataTableCell>

                      <DataTableCell className="py-3">
                        <div className="flex items-center gap-2">
                          <StatusDot tone={schedTone} pulse={schedTone === "live"} />
                          <span className="text-xs font-medium text-foreground">{schedLabel}</span>
                          {!w.archived && (
                            <Tip content={w.paused ? "恢复调度" : "暂停调度"}>
                              <button
                                type="button"
                                disabled={busy}
                                aria-label={w.paused ? `恢复调度 ${w.name}` : `暂停调度 ${w.name}`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void quick.toggleSchedule(w);
                                }}
                                className="ml-1 grid size-6 place-items-center rounded-md border border-transparent text-muted-foreground transition-colors hover:border-border-soft hover:bg-card hover:text-foreground disabled:opacity-40"
                              >
                                {w.paused ? <Play className="size-3" /> : <Pause className="size-3" />}
                              </button>
                            </Tip>
                          )}
                        </div>
                      </DataTableCell>

                      <DataTableCell className="py-3" onClick={(e) => e.stopPropagation()}>
                        {w.archived ? (
                          <span className="text-2xs text-faint">已归档不可提交</span>
                        ) : (
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Tip
                              content={
                                canAuth
                                  ? liveAllowNext
                                    ? "点击允许全部入口实盘提交（需确认）"
                                    : "点击立即禁止全部入口实盘提交"
                                  : "请先在编排中添加触发入口"
                              }
                            >
                              <button
                                type="button"
                                disabled={!canAuth || busy}
                                onClick={() => quick.requestAuthorize(w, "live", liveAllowNext)}
                                className={cn(
                                  "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-colors disabled:pointer-events-none disabled:opacity-45",
                                  live.level === "all"
                                    ? "border-primary/35 bg-primary/[0.08] text-info-fg hover:bg-primary/15"
                                    : live.level === "partial"
                                      ? "border-warn-border bg-warn-surface text-warn-fg hover:bg-warn-surface/80"
                                      : "border-border-soft bg-inset/60 text-muted-foreground hover:border-border hover:text-foreground",
                                )}
                              >
                                <StatusDot
                                  tone={
                                    live.level === "all"
                                      ? "live"
                                      : live.level === "partial"
                                        ? "warn"
                                        : "mute"
                                  }
                                />
                                实盘：{live.label}
                              </button>
                            </Tip>

                            <Tip
                              content={
                                canAuth
                                  ? simAllowNext
                                    ? "点击允许全部入口模拟提交（需确认）"
                                    : "点击立即禁止全部入口模拟提交"
                                  : "请先在编排中添加触发入口"
                              }
                            >
                              <button
                                type="button"
                                disabled={!canAuth || busy}
                                onClick={() => quick.requestAuthorize(w, "simulated", simAllowNext)}
                                className={cn(
                                  "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-colors disabled:pointer-events-none disabled:opacity-45",
                                  sim.level === "all"
                                    ? "border-warn-border bg-warn-surface text-warn-fg hover:bg-warn-surface/80"
                                    : sim.level === "partial"
                                      ? "border-warn-border bg-warn-surface/70 text-warn-fg"
                                      : "border-border-soft bg-inset/60 text-muted-foreground hover:border-border hover:text-foreground",
                                )}
                              >
                                <StatusDot
                                  tone={sim.level === "none" || sim.level === "empty" ? "mute" : "warn"}
                                />
                                模拟：{sim.label}
                              </button>
                            </Tip>
                          </div>
                        )}
                      </DataTableCell>

                      <DataTableCell className="py-3 font-mono text-2xs text-muted-foreground tabular-nums">
                        {shortId(w.revision_id, "r-")}
                      </DataTableCell>

                      <DataTableCell className="py-3 pr-4 text-right" onClick={(e) => e.stopPropagation()}>
                        <div className="inline-flex items-center justify-end gap-1">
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
                  );
                })}
              </DataTableBody>
            </DataTable>
          </div>
        )}
      </div>

      {quick.confirmDialog}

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
