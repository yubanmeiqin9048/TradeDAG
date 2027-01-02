import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowUpRight,
  ChevronRight,
  History,
  Pencil,
  Plus,
  Search,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { Fragment, useEffect, useMemo, useState, type ReactNode } from "react";

import { backtestReportQueryOptions, backtestsListQueryOptions } from "@/shared/api/queries";
import {
  api,
  type BacktestReportSortKey,
  type BacktestReportSummary,
  type BacktestTaskStatus,
} from "@/shared/api/resources";
import { EnvironmentDot } from "@/shared/components/environment-pill";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card } from "@/shared/ui/card";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Progress } from "@/shared/ui/progress";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Skeleton } from "@/shared/ui/skeleton";
import {
  DataTable,
  DataTableBody,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
  SortableHead,
  nextSortState,
  type SortOrder,
} from "@/shared/ui/table";
import { toast } from "@/shared/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { useAction } from "@/shared/hooks/use-command";
import { beijingDateTime, roundDecimal, shortId, unsignedRatioPercent, yuan } from "@/shared/lib/format";
import { refetchAll } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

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

function serverStatuses(filter: StatusFilterKey): BacktestTaskStatus[] | undefined {
  switch (filter) {
    case "running":
      return ["running", "queued"];
    case "completed":
      return ["completed"];
    case "cancelled":
      return ["cancelled"];
    case "abnormal":
      return ["failed", "interrupted"];
    case "all":
    default:
      return undefined;
  }
}

export interface BacktestReportListViewProps {
  headerActionsExtra?: ReactNode;
  renderSelectionHead?: () => ReactNode;
  renderSelectionCell?: (report: BacktestReportSummary, unit?: BacktestReportSummary["units"][number]) => ReactNode;
  initialExpanded?: string[];
  onReportDeleted?: (reportId: string) => void;
}

const COL_RANGE = "hidden @[600px]:table-cell";
const COL_DRAWDOWN = "hidden @[600px]:table-cell";
const COL_EQUITY = "hidden @[760px]:table-cell";
const COL_SECONDARY_METRIC = "hidden @[980px]:table-cell";

function PerformanceCells({
  metrics,
  equity,
  capital,
}: {
  metrics: Pick<BacktestReportSummary, "total_return" | "cagr" | "max_drawdown" | "sharpe_ratio">;
  equity?: string | null;
  capital: string;
}) {
  const numeric = "px-1.5 py-2 text-right font-mono whitespace-nowrap tabular-nums @[1260px]:px-2.5";
  return (
    <>
      <td className={cn(numeric, "font-semibold", metricToneClass(metrics.total_return))}>
        {metrics.total_return != null ? signedRatioPercent(metrics.total_return) : "—"}
      </td>
      <td className={cn(numeric, COL_SECONDARY_METRIC, metricToneClass(metrics.cagr))}>
        {metrics.cagr != null ? signedRatioPercent(metrics.cagr) : "—"}
      </td>
      <td className={cn(numeric, COL_DRAWDOWN, Number(metrics.max_drawdown) > 0 && "text-loss-fg")}>
        {metrics.max_drawdown != null ? maxDrawdownPercent(metrics.max_drawdown) : "—"}
      </td>
      <td className={cn(numeric, COL_SECONDARY_METRIC)}>
        {metrics.sharpe_ratio != null ? roundDecimal(metrics.sharpe_ratio, 2) : "—"}
      </td>
      <td className={cn(numeric, "px-2 @[1260px]:px-2.5", COL_EQUITY, equity == null && "text-faint")}>
        {yuan(equity ?? capital)}
      </td>
    </>
  );
}

function UnitMetricPlaceholderCells({ pending }: { pending: boolean }) {
  const cellClass = "px-1.5 py-2 text-right font-mono text-faint whitespace-nowrap @[1260px]:px-2.5";
  const content = pending ? <Skeleton className="ml-auto h-3.5 w-12" /> : "—";
  return (
    <>
      <td className={cellClass}>{content}</td>
      <td className={cn(cellClass, COL_SECONDARY_METRIC)}>{content}</td>
      <td className={cn(cellClass, COL_DRAWDOWN)}>{content}</td>
      <td className={cn(cellClass, COL_SECONDARY_METRIC)}>{content}</td>
      <td className={cn(cellClass, "px-2 @[1260px]:px-2.5", COL_EQUITY)}>{content}</td>
    </>
  );
}

function UnitRows({
  report,
  renderSelectionCell,
}: {
  report: BacktestReportSummary;
  renderSelectionCell: BacktestReportListViewProps["renderSelectionCell"];
}) {
  const detail = useQuery(backtestReportQueryOptions(report.report_id));
  const scopes = new Map(detail.data?.units.map((scope) => [scope.scope_id, scope]));
  return (
    <>
      {detail.error && (
        <DataTableRow>
          <td colSpan={renderSelectionCell ? 10 : 9} className="p-2 whitespace-normal">
            <ErrorBanner error={detail.error} />
            <Button size="sm" variant="ghost" onClick={() => void detail.refetch()}>重新加载单元绩效</Button>
          </td>
        </DataTableRow>
      )}
      {report.units.map((unit) => {
        const scope = scopes.get(unit.unit_id);
        return (
          <DataTableRow key={unit.unit_id} className="bg-inset/40">
            {renderSelectionCell && (
              <td className="py-2 pr-1 pl-3 align-middle">
                <div className="flex items-center">{renderSelectionCell(report, unit)}</div>
              </td>
            )}
            <td
              className={cn(
                "min-w-0 py-2 pr-2 align-middle",
                renderSelectionCell ? "pl-6" : "pl-7",
              )}
              colSpan={2}
            >
              <div className="flex min-w-0 items-center gap-1.5">
                <EnvironmentDot environment={unit.source_environment} authorized />
                <Link
                  to="/backtests/$reportId"
                  params={{ reportId: report.report_id }}
                  search={{ unit: unit.unit_id }}
                  title={unit.name}
                  className="truncate font-medium text-foreground hover:text-primary hover:underline"
                >
                  {unit.name}
                </Link>
              </div>
            </td>
            <td className={cn("px-2 py-2 align-middle text-2xs whitespace-nowrap text-muted-foreground", COL_RANGE)}>
              <div className="truncate" title={`初始资金 ${yuan(unit.initial_capital)}`}>
                初始资金 <span className="font-mono tabular-nums">{yuan(unit.initial_capital)}</span>
              </div>
            </td>
            {scope ? (
              <PerformanceCells metrics={scope.metrics} equity={scope.ending_equity} capital={unit.initial_capital} />
            ) : (
              <UnitMetricPlaceholderCells pending={detail.isPending} />
            )}
            <td className="py-2 pr-3 pl-1.5" />
          </DataTableRow>
        );
      })}
    </>
  );
}

export function BacktestReportListView({
  headerActionsExtra,
  renderSelectionHead,
  renderSelectionCell,
  initialExpanded = [],
  onReportDeleted,
}: BacktestReportListViewProps = {}) {
  const [expanded, setExpanded] = useState(initialExpanded);
  const [createOpen, setCreateOpen] = useState(false);
  const [statusFilter, setStatusFilter] = useState<StatusFilterKey>("all");
  const [searchInput, setSearchInput] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [sortState, setSortState] = useState<{ sort: BacktestReportSortKey; order: SortOrder }>({
    sort: "created_at",
    order: "desc",
  });
  const [editingReport, setEditingReport] = useState<BacktestReportSummary | null>(null);
  const [deletingReport, setDeletingReport] = useState<BacktestReportSummary | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => setSearchQuery(searchInput.trim()), 150);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const statuses = useMemo(() => serverStatuses(statusFilter), [statusFilter]);
  const pagination = usePagination({
    initialPageSize: 20,
    scopeKey: JSON.stringify([statusFilter, searchQuery, sortState.sort, sortState.order]),
  });

  const listParams = useMemo(
    () => ({
      ...(statuses ? { status: statuses } : {}),
      ...(searchQuery ? { query: searchQuery } : {}),
      sort: sortState.sort,
      order: sortState.order,
      offset: pagination.offset,
      limit: pagination.pageSize,
    }),
    [pagination.offset, pagination.pageSize, searchQuery, sortState.order, sortState.sort, statuses],
  );

  const handleSort = (column: BacktestReportSortKey) => {
    setSortState((curr) => nextSortState(curr, column, "desc"));
  };

  const listQuery = useQuery({
    ...backtestsListQueryOptions(listParams),
    placeholderData: keepPreviousData,
  });

  const needsActiveTasksQuery =
    Boolean(statuses || searchQuery) ||
    pagination.page > 1 ||
    (listQuery.data != null && listQuery.data.total > listQuery.data.items.length);

  const activeTasksQuery = useQuery({
    ...backtestsListQueryOptions({ status: ["running", "queued"], limit: 50 }),
    enabled: needsActiveTasksQuery,
  });

  const runningTasks = useMemo(() => {
    const source = needsActiveTasksQuery
      ? (activeTasksQuery.data?.items ??
        (statusFilter === "all" && !searchQuery ? listQuery.data?.items : undefined) ??
        [])
      : (listQuery.data?.items ?? []);
    return source.filter((item) => item.status === "running" || item.status === "queued");
  }, [
    activeTasksQuery.data?.items,
    listQuery.data?.items,
    needsActiveTasksQuery,
    searchQuery,
    statusFilter,
  ]);

  const displayedItems = listQuery.data?.items ?? [];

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
  const hasSelectionColumn = Boolean(renderSelectionHead || renderSelectionCell);

  return (
    <div className="flex h-full min-h-0 w-full flex-col gap-3 overflow-hidden px-3 py-3 sm:px-5 sm:py-4">
      <section className="flex flex-none flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <ToggleGroup
            value={[statusFilter]}
            onValueChange={(vals) => {
              const next = vals[0] as StatusFilterKey | undefined;
              if (next) setStatusFilter(next);
            }}
            className="max-w-full flex-wrap"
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
              className="h-8 w-52 pl-8 pr-7 sm:w-60"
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

      {(listQuery.error || cancelAction.error || deleteAction.error) && (
        <div className="flex-none space-y-2">
          {listQuery.error && <ErrorBanner error={listQuery.error} />}
          {cancelAction.error && <ErrorBanner error={cancelAction.error} />}
          {deleteAction.error && <ErrorBanner error={deleteAction.error} />}
        </div>
      )}

      {runningTasks.length > 0 && (
        <section
          aria-label="运行中回测任务"
          className="max-h-[28vh] flex-none space-y-2 overflow-y-auto"
        >
          {runningTasks.map((task) => {
            const pctNum = Math.min(100, Math.max(0, (Number(task.progress.progress) || 0) * 100));
            const meta = TASK_STATUS_META[task.status];
            const isCancelling = cancelAction.pending && cancellingId === task.report_id;
            return (
              <Card key={task.report_id} className="space-y-2 px-3.5 py-2.5">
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

                  <div className="flex items-center gap-1.5">
                    <Link
                      to="/backtests/$reportId"
                      params={{ reportId: task.report_id }}
                      className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs text-muted-foreground hover:bg-accent hover:text-foreground"
                    >
                      查看详情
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
                  className="h-1.5"
                />

                <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-2xs text-muted-foreground tabular-nums">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    <span>
                      当前日期{" "}
                      <b className="font-semibold text-foreground">
                        {task.progress.current_trading_date ?? "准备中"}
                      </b>
                    </span>
                    <span>
                      进度{" "}
                      <b className="font-semibold text-foreground">
                        {task.progress.completed_days} / {task.progress.total_days}
                      </b>{" "}
                      日（{unsignedRatioPercent(task.progress.progress, 2)}）
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    <span>轮次 {task.progress.run_count}</span>
                    <span>委托 {task.progress.order_count}</span>
                    <span>成交 {task.progress.fill_count}</span>
                  </div>
                </div>
              </Card>
            );
          })}
        </section>
      )}

      {listQuery.isPending && !listQuery.data ? (
        <Card className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden p-4">
          <Skeleton className="h-6 w-48 flex-none" />
          <Skeleton className="h-12 w-full flex-none" />
          <Skeleton className="h-12 w-full flex-none" />
        </Card>
      ) : displayedItems.length === 0 ? (
        <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <div className="flex min-h-0 flex-1 flex-col justify-center overflow-y-auto">
            <EmptyState
              icon={History}
              title={hasFilters ? "没有匹配的回测报告" : "尚无历史回测报告"}
              description={
                hasFilters
                  ? "清除搜索词或切换至「全部状态」查看全部记录。"
                  : "选择已保存的工作流，按历史行情验证收益、回撤与交易明细。"
              }
            />
          </div>
          {listQuery.data && (
            <PaginationBar
              className="flex-none px-3"
              density="compact"
              page={pagination.page}
              pageSize={pagination.pageSize}
              total={listQuery.data.total}
              itemCount={0}
              onPageChange={pagination.setPage}
              onPageSizeChange={pagination.setPageSize}
              pageSizeOptions={[20, 50, 100]}
              unitLabel="份"
            />
          )}
        </Card>
      ) : (
        <Card className="@container flex min-h-0 flex-1 flex-col overflow-hidden">
          <DataTable
            containerClassName="min-h-0 flex-1 overflow-y-auto overflow-x-hidden"
            className="table-fixed"
          >
            <colgroup>
              {hasSelectionColumn && <col className="w-[38px] @[1260px]:w-[42px]" />}
              <col />
              <col className="w-[74px] @[1260px]:w-[82px]" />
              <col className="hidden w-[176px] @[600px]:table-column @[980px]:w-[188px] @[1260px]:w-[238px]" />
              <col className="w-[82px] @[1260px]:w-[92px]" />
              <col className="hidden w-[80px] @[980px]:table-column @[1260px]:w-[88px]" />
              <col className="hidden w-[80px] @[600px]:table-column @[1260px]:w-[88px]" />
              <col className="hidden w-[74px] @[980px]:table-column @[1260px]:w-[84px]" />
              <col className="hidden w-[114px] @[760px]:table-column @[1260px]:w-[126px]" />
              <col className="w-[74px] @[1260px]:w-[122px]" />
            </colgroup>
            <DataTableHeader>
              <tr>
                {hasSelectionColumn && (
                  <DataTableHead className="pr-1 pl-3 first:pl-3">
                    {renderSelectionHead?.()}
                  </DataTableHead>
                )}
                <SortableHead
                  active={sortState.sort === "created_at"}
                  order={sortState.order}
                  onSort={() => handleSort("created_at")}
                  className={cn("px-2.5 @[1260px]:px-3.5", !hasSelectionColumn && "first:pl-3.5")}
                >
                  报告 / 工作流
                </SortableHead>
                <DataTableHead className="px-1.5 @[1260px]:px-2.5">状态</DataTableHead>
                <SortableHead
                  active={sortState.sort === "start_date"}
                  order={sortState.order}
                  onSort={() => handleSort("start_date")}
                  className={cn("px-2 @[1260px]:px-3", COL_RANGE)}
                >
                  区间与口径
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "total_return"}
                  order={sortState.order}
                  onSort={() => handleSort("total_return")}
                  className="px-1.5 @[1260px]:px-2.5"
                >
                  总收益率
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "cagr"}
                  order={sortState.order}
                  onSort={() => handleSort("cagr")}
                  className={cn("px-1.5 @[1260px]:px-2.5", COL_SECONDARY_METRIC)}
                >
                  年化收益
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "max_drawdown"}
                  order={sortState.order}
                  onSort={() => handleSort("max_drawdown")}
                  className={cn("px-1.5 @[1260px]:px-2.5", COL_DRAWDOWN)}
                >
                  最大回撤
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "sharpe_ratio"}
                  order={sortState.order}
                  onSort={() => handleSort("sharpe_ratio")}
                  className={cn("px-1.5 @[1260px]:px-2.5", COL_SECONDARY_METRIC)}
                >
                  夏普比率
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "ending_equity"}
                  order={sortState.order}
                  onSort={() => handleSort("ending_equity")}
                  className={cn("px-2 @[1260px]:px-2.5", COL_EQUITY)}
                >
                  期末资产
                </SortableHead>
                <DataTableHead numeric className="pr-3 pl-1.5 last:pr-3 @[1260px]:px-3">
                  操作
                </DataTableHead>
              </tr>
            </DataTableHeader>
            <DataTableBody>
              {displayedItems.map((report) => {
                const statusMeta = TASK_STATUS_META[report.status];
                const isRunning = report.status === "running" || report.status === "queued";
                const reasonText = report.error?.message ?? report.status_reason;
                const planningSkipCount = report.planning_skip_count ?? 0;
                const incomputableNodeCount = report.incomputable_node_count ?? 0;
                const isExpanded = expanded.includes(report.report_id);
                const hasUnits = report.status === "completed" && report.units.length > 0;
                const modeLabel = report.matching.matching_mode === "fine" ? "精细模式" : "标准模式";
                const benchmarkText = formatBenchmarkSecurity(report.benchmark_security);
                const rangeTip = `${report.start_date} ~ ${report.end_date}（${report.trading_days_count} 日） · ${modeLabel} · 基准 ${benchmarkText}`;
                return (
                  <Fragment key={report.report_id}>
                    <DataTableRow>
                      {hasSelectionColumn && (
                        <td className="py-2 pr-1 pl-3 align-middle">
                          <div className="flex items-center">{renderSelectionCell?.(report)}</div>
                        </td>
                      )}
                      <td
                        className={cn(
                          "min-w-0 px-2.5 py-2 align-middle @[1260px]:px-3.5",
                          !hasSelectionColumn && "pl-3.5",
                        )}
                      >
                        <div className="flex min-w-0 flex-col gap-0.5">
                          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                            <span className="inline-flex min-w-0 max-w-full items-center gap-1.5">
                              {hasUnits && (
                                <button
                                  type="button"
                                  aria-expanded={isExpanded}
                                  aria-label={`${isExpanded ? "收起" : "展开"}单元绩效 ${report.name}`}
                                  onClick={() =>
                                    setExpanded((prev) =>
                                      isExpanded
                                        ? prev.filter((id) => id !== report.report_id)
                                        : [...prev, report.report_id],
                                    )
                                  }
                                  className="inline-flex h-5 shrink-0 cursor-pointer items-center gap-0.5 rounded-md bg-inset px-1.5 text-2xs font-medium text-body hover:bg-accent"
                                >
                                  <ChevronRight className={cn("size-3", isExpanded && "rotate-90")} />
                                  {report.units.length} 单元
                                </button>
                              )}
                              <Link
                                to="/backtests/$reportId"
                                params={{ reportId: report.report_id }}
                                title={report.name}
                                className="min-w-0 truncate font-semibold text-foreground hover:text-primary hover:underline"
                              >
                                {report.name}
                              </Link>
                            </span>
                            {report.origin === "canvas_replay" && (
                              <Badge tone="mute" className="shrink-0">
                                画布回放转存
                              </Badge>
                            )}
                            {planningSkipCount > 0 && (
                              <Badge
                                tone="warn"
                                title={`规划跳过 ${planningSkipCount} 次`}
                                className="shrink-0 font-mono tabular-nums"
                              >
                                <AlertTriangle aria-hidden className="size-3 flex-none" />
                                规划跳过 {planningSkipCount}
                              </Badge>
                            )}
                            {incomputableNodeCount > 0 && (
                              <Badge
                                tone="fail"
                                title={`不可计算/异常节点 ${incomputableNodeCount} 次`}
                                className="shrink-0 font-mono tabular-nums"
                              >
                                <AlertTriangle aria-hidden className="size-3 flex-none" />
                                异常节点 {incomputableNodeCount}
                              </Badge>
                            )}
                          </div>
                          <div className="flex min-w-0 flex-wrap items-center gap-1.5 text-2xs text-muted-foreground">
                            {report.workflows.map((wf) => (
                              <span
                                key={`${wf.workflow_id}:${wf.revision_id}`}
                                title={wf.workflow_name}
                                className="inline-flex min-w-0 max-w-full items-center gap-1 rounded bg-inset px-1.5 py-0.5 text-[11px] text-body"
                              >
                                <span className="truncate">{wf.workflow_name}</span>
                                <span className="shrink-0 font-mono text-faint">
                                  {wf.source_kind === "draft"
                                    ? "草稿"
                                    : shortId(wf.revision_id, "r-")}
                                </span>
                              </span>
                            ))}
                            <span className="truncate font-mono text-faint tabular-nums">
                              创建于 {beijingDateTime(report.created_at)}
                            </span>
                          </div>
                          {report.notes && (
                            <p className="truncate text-2xs text-faint" title={report.notes}>
                              {report.notes}
                            </p>
                          )}
                          {reasonText && (
                            <p
                              title={reasonText}
                              className={cn(
                                "line-clamp-2 wrap-anywhere text-2xs",
                                report.status === "failed" ? "text-fail-fg" : "text-warn-fg",
                              )}
                            >
                              {reasonText}
                            </p>
                          )}
                        </div>
                      </td>

                      <td className="px-1.5 py-2 align-middle whitespace-nowrap @[1260px]:px-2.5">
                        <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
                      </td>

                      <td
                        className={cn(
                          "min-w-0 px-2 py-2 align-middle whitespace-nowrap @[1260px]:px-3",
                          COL_RANGE,
                        )}
                      >
                        <div className="flex min-w-0 flex-col gap-0.5 text-2xs" title={rangeTip}>
                          <span className="truncate font-mono text-foreground tabular-nums">
                            {report.start_date} ~ {report.end_date}
                            <span className="hidden @[1260px]:inline">
                              （{report.trading_days_count} 日）
                            </span>
                          </span>
                          <span className="truncate text-faint">
                            <span className="font-mono tabular-nums @[1260px]:hidden">
                              {report.trading_days_count} 日 ·{" "}
                            </span>
                            {modeLabel} · 基准{" "}
                            <span className="font-mono">{benchmarkText}</span>
                          </span>
                        </div>
                      </td>

                      <PerformanceCells
                        metrics={report}
                        equity={report.ending_equity}
                        capital={report.initial_capital}
                      />

                      <td className="py-2 pr-3 pl-1.5 text-right align-middle whitespace-nowrap @[1260px]:px-3">
                        <div className="inline-flex items-center justify-end gap-0.5 @[1260px]:gap-1">
                          <Link
                            to="/backtests/$reportId"
                            params={{ reportId: report.report_id }}
                            className="hidden h-7 items-center gap-1 rounded-md border border-border-soft bg-card px-2 text-2xs font-medium text-foreground shadow-control transition-colors hover:bg-accent @[1260px]:inline-flex"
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
                    {hasUnits && isExpanded && (
                      <UnitRows report={report} renderSelectionCell={renderSelectionCell} />
                    )}
                  </Fragment>
                );
              })}
            </DataTableBody>
          </DataTable>
          {listQuery.data && (
            <PaginationBar
              className="flex-none px-3"
              density="compact"
              page={pagination.page}
              pageSize={pagination.pageSize}
              total={listQuery.data.total}
              itemCount={displayedItems.length}
              onPageChange={pagination.setPage}
              onPageSizeChange={pagination.setPageSize}
              pageSizeOptions={[20, 50, 100]}
              unitLabel="份"
            />
          )}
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
            永久删除报告「{deletingReport?.name}」及对应的资产快照、交易明细与轮次记录。删除后无法恢复。
          </>
        }
        confirmLabel="确认删除"
        pending={deleteAction.pending}
        onConfirm={handleConfirmDelete}
      />
    </div>
  );
}
