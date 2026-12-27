import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  ArrowUpRight,
  History,
  Pencil,
  Plus,
  Search,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { backtestsListQueryOptions } from "@/api/queries";
import {
  api,
  type BacktestReportSummary,
  type BacktestTaskStatus,
} from "@/api/resources";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Skeleton } from "@/components/ui/skeleton";
import { DataTable, DataTableBody, DataTableHead, DataTableHeader, DataTableRow } from "@/components/ui/table";
import { toast } from "@/components/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useAction } from "@/hooks/use-command";
import { beijingDateTime, roundDecimal, shortId, yuan } from "@/lib/format";
import { refetchAll } from "@/lib/query";
import { cn } from "@/lib/utils";

import { CreateBacktestSheet } from "./create-sheet";
import { EditBacktestDialog } from "./edit-dialog";
import {
  TASK_STATUS_META,
  formatBenchmarkSecurity,
  maxDrawdownPercent,
  metricToneClass,
  signedRatioPercent,
} from "./helpers";

type StatusFilterKey = "all" | "running" | "completed" | "cancelled" | "abnormal";

const STATUS_FILTER_OPTIONS: readonly { key: StatusFilterKey; label: string }[] = [
  { key: "all", label: "全部状态" },
  { key: "running", label: "运行中" },
  { key: "completed", label: "已完成" },
  { key: "cancelled", label: "已取消" },
  { key: "abnormal", label: "异常/失败" },
];

function singleServerStatus(filter: StatusFilterKey): BacktestTaskStatus | undefined {
  if (filter === "completed") return "completed";
  if (filter === "cancelled") return "cancelled";
  return undefined;
}

export interface BacktestReportListViewProps {
  headerActionsExtra?: ReactNode;
  renderSelectionHead?: () => ReactNode;
  renderSelectionCell?: (report: BacktestReportSummary) => ReactNode;
  onReportDeleted?: (reportId: string) => void;
}

export function BacktestReportListView({
  headerActionsExtra,
  renderSelectionHead,
  renderSelectionCell,
  onReportDeleted,
}: BacktestReportListViewProps = {}) {
  const [createOpen, setCreateOpen] = useState(false);
  const [statusFilter, setStatusFilter] = useState<StatusFilterKey>("all");
  const [searchInput, setSearchInput] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [editingReport, setEditingReport] = useState<BacktestReportSummary | null>(null);
  const [deletingReport, setDeletingReport] = useState<BacktestReportSummary | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => setSearchQuery(searchInput.trim()), 150);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const serverStatus = singleServerStatus(statusFilter);
  const listParams = useMemo(
    () => ({
      ...(serverStatus ? { status: serverStatus } : {}),
      ...(searchQuery ? { query: searchQuery } : {}),
      limit: 100,
    }),
    [searchQuery, serverStatus],
  );

  const listQuery = useQuery({
    ...backtestsListQueryOptions(listParams),
    placeholderData: keepPreviousData,
  });

  const activeTasksQuery = useQuery({
    ...backtestsListQueryOptions({ limit: 50 }),
    enabled: Boolean(serverStatus || searchQuery),
  });

  const allKnownItems = activeTasksQuery.data?.items ?? listQuery.data?.items ?? [];
  const runningTasks = useMemo(
    () => allKnownItems.filter((item) => item.status === "running" || item.status === "queued"),
    [allKnownItems],
  );

  const displayedItems = useMemo(() => {
    const raw = listQuery.data?.items ?? [];
    if (statusFilter === "running") {
      return raw.filter((item) => item.status === "running" || item.status === "queued");
    }
    if (statusFilter === "abnormal") {
      return raw.filter((item) => item.status === "failed" || item.status === "interrupted");
    }
    return raw;
  }, [listQuery.data?.items, statusFilter]);

  const cancelAction = useAction(async (reportId: string) => api.cancelBacktest(reportId));
  const deleteAction = useAction(async (reportId: string) => api.deleteBacktestReport(reportId));

  const handleCancel = async (task: BacktestReportSummary) => {
    setCancellingId(task.report_id);
    try {
      const updated = await cancelAction.run(task.report_id);
      if (updated) {
        toast.success("已请求取消回测任务", task.name);
        await refetchAll(listQuery, activeTasksQuery.isEnabled && activeTasksQuery);
      }
    } finally {
      setCancellingId(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deletingReport) return;
    const targetId = deletingReport.report_id;
    const res = await deleteAction.run(targetId);
    if (res) {
      onReportDeleted?.(targetId);
      toast.success("已删除历史回测报告", deletingReport.name);
      await refetchAll(listQuery, activeTasksQuery.isEnabled && activeTasksQuery);
    }
  };

  const hasFilters = statusFilter !== "all" || Boolean(searchQuery);

  return (
    <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-4 sm:p-5">
      <section className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <ToggleGroup
            value={[statusFilter]}
            onValueChange={(vals) => {
              const next = vals[0] as StatusFilterKey | undefined;
              if (next) setStatusFilter(next);
            }}
          >
            {STATUS_FILTER_OPTIONS.map((opt) => (
              <ToggleGroupItem key={opt.key} value={opt.key}>
                {opt.label}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>

          <div className="relative flex items-center">
            <Search aria-hidden className="pointer-events-none absolute left-2.5 size-3.5 text-faint" />
            <Input
              aria-label="搜索回测报告"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="按报告名称或备注搜索…"
              className="h-8 w-56 pl-8 pr-7 sm:w-64"
            />
            {searchInput && (
              <button
                type="button"
                aria-label="清除搜索关键词"
                onClick={() => {
                  setSearchInput("");
                  setSearchQuery("");
                }}
                className="absolute right-2 grid size-4 cursor-pointer place-items-center rounded text-faint hover:text-foreground"
              >
                <X className="size-3" />
              </button>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {headerActionsExtra}
          <RefreshButton
            tip="刷新回测任务与报告列表"
            aria-label="刷新回测任务与报告列表"
            refreshing={listQuery.isRefetching}
            onRefresh={() => refetchAll(listQuery, activeTasksQuery.isEnabled && activeTasksQuery)}
          />
          <Button
            size="sm"
            variant="secondary"
            className="gap-1.5"
            onClick={() => setCreateOpen(true)}
          >
            <Plus className="size-3.5" />
            新建回测
          </Button>
        </div>
      </section>

      {listQuery.error && <ErrorBanner error={listQuery.error} />}
      {cancelAction.error && <ErrorBanner error={cancelAction.error} />}
      {deleteAction.error && <ErrorBanner error={deleteAction.error} />}

      {runningTasks.length > 0 && (
        <section aria-label="运行中回测任务" className="space-y-2.5">
          {runningTasks.map((task) => {
            const pctNum = Math.min(100, Math.max(0, Number(task.progress.progress_pct) || 0));
            const meta = TASK_STATUS_META[task.status];
            const isCancelling = cancelAction.pending && cancellingId === task.report_id;
            return (
              <Card key={task.report_id} className="space-y-2.5 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <Badge tone={meta.tone}>{meta.label}</Badge>
                    <Link
                      to="/backtests/$reportId"
                      params={{ reportId: task.report_id }}
                      className="truncate text-[13px] font-semibold text-foreground hover:text-primary hover:underline"
                    >
                      {task.name}
                    </Link>
                    <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                      {task.start_date} ~ {task.end_date}
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    <Link
                      to="/backtests/$reportId"
                      params={{ reportId: task.report_id }}
                      className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-muted-foreground hover:bg-accent hover:text-foreground"
                    >
                      查看进度详情
                      <ArrowUpRight className="size-3.5" />
                    </Link>
                    <Button
                      type="button"
                      size="sm"
                      variant="secondary"
                      aria-label={`取消回测 ${task.name}`}
                      pending={isCancelling}
                      pendingText="取消中…"
                      onClick={() => void handleCancel(task)}
                      className="text-fail-fg hover:border-fail-border hover:bg-fail-surface"
                    >
                      {!isCancelling && <Square className="size-3 fill-current" />}
                      取消
                    </Button>
                  </div>
                </div>

                <Progress
                  value={pctNum}
                  max={100}
                  aria-label={`${task.name} 推进进度`}
                  className="h-2"
                />

                <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-2xs text-muted-foreground tabular-nums">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    <span>
                      当前虚拟交易日{" "}
                      <b className="font-semibold text-foreground">
                        {task.progress.current_trading_date ?? "准备中"}
                      </b>
                    </span>
                    <span>
                      完成进度{" "}
                      <b className="font-semibold text-foreground">
                        {task.progress.completed_days} / {task.progress.total_days}
                      </b>{" "}
                      交易日（{roundDecimal(task.progress.progress_pct, 2)}%）
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    <span>已执行 {task.progress.run_count} 轮次</span>
                    <span>委托 {task.progress.order_count} 笔</span>
                    <span>成交 {task.progress.fill_count} 笔</span>
                  </div>
                </div>
              </Card>
            );
          })}
        </section>
      )}

      {listQuery.isPending && !listQuery.data ? (
        <Card className="space-y-3 p-4">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-14 w-full" />
          <Skeleton className="h-14 w-full" />
        </Card>
      ) : displayedItems.length === 0 ? (
        <Card>
          <EmptyState
            icon={History}
            title={hasFilters ? "没有匹配筛选条件的回测报告" : "尚无历史回测报告"}
            description={
              hasFilters
                ? "可尝试清除搜索关键词或切换至「全部状态」查看全部回测记录"
                : "选择一张或多张已保存交易工作流，在隔离沙箱内按历史交易日检验净值表现、水下回撤与完整交易账本"
            }
          />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <DataTable>
              <DataTableHeader>
                <tr>
                  {renderSelectionHead && (
                    <DataTableHead className="w-10 px-3">{renderSelectionHead()}</DataTableHead>
                  )}
                  <DataTableHead className="px-4">回测报告与锁定工作流</DataTableHead>
                  <DataTableHead className="px-3">状态</DataTableHead>
                  <DataTableHead className="px-3">回测区间与模式</DataTableHead>
                  <DataTableHead numeric className="px-3">
                    累计收益
                  </DataTableHead>
                  <DataTableHead numeric className="px-3">
                    年化 (CAGR)
                  </DataTableHead>
                  <DataTableHead numeric className="px-3">
                    最大回撤
                  </DataTableHead>
                  <DataTableHead numeric className="px-3">
                    夏普比率
                  </DataTableHead>
                  <DataTableHead numeric className="px-3">
                    期末总资产
                  </DataTableHead>
                  <DataTableHead numeric className="px-4">
                    操作
                  </DataTableHead>
                </tr>
              </DataTableHeader>
              <DataTableBody>
                {displayedItems.map((report) => {
                  const statusMeta = TASK_STATUS_META[report.status];
                  const isRunning = report.status === "running" || report.status === "queued";
                  const reasonText = report.error?.message ?? report.status_reason;
                  return (
                    <DataTableRow key={report.report_id}>
                      {renderSelectionCell && (
                        <td className="px-3 py-2.5 align-middle">{renderSelectionCell(report)}</td>
                      )}
                      <td className="max-w-md px-4 py-2.5">
                        <div className="flex flex-col gap-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Link
                              to="/backtests/$reportId"
                              params={{ reportId: report.report_id }}
                              className="font-semibold text-foreground hover:text-primary hover:underline"
                            >
                              {report.name}
                            </Link>
                            {report.origin === "canvas_replay" && (
                              <Badge tone="mute">画布回放转存</Badge>
                            )}
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5 text-2xs text-muted-foreground">
                            {report.workflows.map((wf) => (
                              <span
                                key={`${wf.workflow_id}:${wf.revision_id}`}
                                className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5 text-[11px] text-body"
                              >
                                <span>{wf.workflow_name}</span>
                                <span className="font-mono text-faint">
                                  {wf.source_kind === "draft"
                                    ? "草稿"
                                    : shortId(wf.revision_id, "r-")}
                                </span>
                              </span>
                            ))}
                            <span className="font-mono text-faint tabular-nums">
                              创建于 {beijingDateTime(report.created_at)}
                            </span>
                          </div>
                          {report.notes && (
                            <p className="truncate text-2xs text-faint">{report.notes}</p>
                          )}
                          {reasonText && (
                            <p
                              className={cn(
                                "text-2xs",
                                report.status === "failed" ? "text-fail-fg" : "text-warn-fg",
                              )}
                            >
                              {reasonText}
                            </p>
                          )}
                        </div>
                      </td>

                      <td className="px-3 py-2.5 whitespace-nowrap">
                        <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
                      </td>

                      <td className="px-3 py-2.5 whitespace-nowrap">
                        <div className="flex flex-col gap-0.5 text-2xs">
                          <span className="font-mono text-foreground tabular-nums">
                            {report.start_date} ~ {report.end_date}（{report.trading_days_count} 日）
                          </span>
                          <span className="text-faint">
                            {report.matching.matching_mode === "fine" ? "精细模式" : "标准模式"} · 基准{" "}
                            <span className="font-mono">
                              {formatBenchmarkSecurity(report.benchmark_security)}
                            </span>
                          </span>
                        </div>
                      </td>

                      <td className="px-3 py-2.5 text-right font-mono whitespace-nowrap tabular-nums">
                        {report.total_return != null ? (
                          <span className={cn("font-semibold", metricToneClass(report.total_return))}>
                            {signedRatioPercent(report.total_return)}
                          </span>
                        ) : (
                          <span className="text-faint">—</span>
                        )}
                      </td>

                      <td className="px-3 py-2.5 text-right font-mono whitespace-nowrap tabular-nums">
                        {report.cagr != null ? (
                          <span className={metricToneClass(report.cagr)}>
                            {signedRatioPercent(report.cagr)}
                          </span>
                        ) : (
                          <span className="text-faint">—</span>
                        )}
                      </td>

                      <td className="px-3 py-2.5 text-right font-mono whitespace-nowrap tabular-nums">
                        {report.max_drawdown != null ? (
                          <span
                            className={
                              Number(report.max_drawdown) > 0 ? "text-loss-fg" : "text-foreground"
                            }
                          >
                            {maxDrawdownPercent(report.max_drawdown)}
                          </span>
                        ) : (
                          <span className="text-faint">—</span>
                        )}
                      </td>

                      <td className="px-3 py-2.5 text-right font-mono whitespace-nowrap tabular-nums">
                        {report.sharpe_ratio != null ? (
                          <span className="text-foreground">
                            {roundDecimal(report.sharpe_ratio, 2)}
                          </span>
                        ) : (
                          <span className="text-faint">—</span>
                        )}
                      </td>

                      <td className="px-3 py-2.5 text-right font-mono whitespace-nowrap tabular-nums">
                        {report.ending_equity != null ? (
                          <span className="text-foreground">{yuan(report.ending_equity)}</span>
                        ) : (
                          <span className="text-faint">{yuan(report.initial_capital)}</span>
                        )}
                      </td>

                      <td className="px-4 py-2.5 text-right whitespace-nowrap">
                        <div className="inline-flex items-center justify-end gap-1">
                          <Link
                            to="/backtests/$reportId"
                            params={{ reportId: report.report_id }}
                            className="inline-flex h-7 items-center gap-1 rounded-md border border-border-soft bg-card px-2 text-2xs font-medium text-foreground shadow-control transition-colors hover:bg-accent"
                          >
                            查看
                          </Link>
                          <Button
                            type="button"
                            size="icon"
                            variant="ghost"
                            aria-label={`编辑报告 ${report.name}`}
                            onClick={() => setEditingReport(report)}
                          >
                            <Pencil className="size-3.5" />
                          </Button>
                          {!isRunning && (
                            <Button
                              type="button"
                              size="icon"
                              variant="ghost"
                              aria-label={`删除报告 ${report.name}`}
                              onClick={() => setDeletingReport(report)}
                              className="text-muted-foreground hover:text-fail-fg"
                            >
                              <Trash2 className="size-3.5" />
                            </Button>
                          )}
                        </div>
                      </td>
                    </DataTableRow>
                  );
                })}
              </DataTableBody>
            </DataTable>
          </div>
        </Card>
      )}

      <CreateBacktestSheet
        open={createOpen}
        onOpenChange={setCreateOpen}
        onCreated={() => {
          void refetchAll(listQuery, activeTasksQuery.isEnabled && activeTasksQuery);
        }}
      />

      <EditBacktestDialog
        report={editingReport}
        onClose={() => setEditingReport(null)}
        onSaved={() => {
          void refetchAll(listQuery, activeTasksQuery.isEnabled && activeTasksQuery);
        }}
      />

      <ConfirmDialog
        open={Boolean(deletingReport)}
        onOpenChange={(open) => {
          if (!open) setDeletingReport(null);
        }}
        tone="danger"
        title="确认删除回测报告"
        description={
          <>
            即将从独立回测存储库中永久移除报告「{deletingReport?.name}」及其关联的逐日资产快照、交易账本与轮次追溯记录。该操作不可撤销。
          </>
        }
        confirmLabel="确认删除"
        pending={deleteAction.pending}
        onConfirm={handleConfirmDelete}
      />
    </div>
  );
}
