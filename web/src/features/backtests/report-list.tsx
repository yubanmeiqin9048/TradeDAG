import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowUpRight,
  ChevronRight,
  GitCompareArrows,
  History,
  Pencil,
  Plus,
  Search,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { Fragment, useEffect, useMemo, useState } from "react";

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
import { Checkbox } from "@/shared/ui/checkbox";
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
import { Tip } from "@/shared/ui/tooltip";
import { useAction } from "@/shared/hooks/use-command";
import { beijingDateTime, roundDecimal, shortId, unsignedRatioPercent, yuan } from "@/shared/lib/format";
import { refetchAll } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

import { CreateBacktestSheet } from "./create-sheet";
import { EditBacktestDialog } from "./edit-dialog";
import {
  MAX_COMPARE,
  TASK_STATUS_META,
  comparisonId,
  comparisonTarget,
  formatBenchmarkSecurity,
  isBacktestReportSelectable,
  isUnitSelectionId,
  maxDrawdownPercent,
  mergeSelection,
  metricToneClass,
  removeReportsFromSelection,
  signedRatioPercent,
  toggleSelection,
} from "./helpers";

const MIN_COMPARE = 2;
const SELECT_ALL_PAGE_SIZE = 200;
const BATCH_DELETE_PREVIEW_LIMIT = 5;

type SelectedReportMeta = {
  name: string;
  status: BacktestTaskStatus;
};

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
  selectedIds?: string[];
  onSelectedIdsChange?: (updater: string[] | ((prev: string[]) => string[])) => void;
  onCompare?: (ids: string[]) => void;
}

function PerformanceCells({
  metrics,
  equity,
  capital,
}: {
  metrics: Pick<BacktestReportSummary, "total_return" | "cagr" | "max_drawdown" | "sharpe_ratio">;
  equity?: string | null;
  capital: string;
}) {
  const numeric = "px-1.5 py-2 text-right font-mono whitespace-nowrap tabular-nums 2xl:px-2.5";
  return (
    <>
      <td className={cn(numeric, "font-semibold", metricToneClass(metrics.total_return))}>
        {metrics.total_return != null ? signedRatioPercent(metrics.total_return) : "—"}
      </td>
      <td className={cn(numeric, metricToneClass(metrics.cagr))}>
        {metrics.cagr != null ? signedRatioPercent(metrics.cagr) : "—"}
      </td>
      <td className={cn(numeric, Number(metrics.max_drawdown) > 0 && "text-loss-fg")}>
        {metrics.max_drawdown != null ? maxDrawdownPercent(metrics.max_drawdown) : "—"}
      </td>
      <td className={numeric}>
        {metrics.sharpe_ratio != null ? roundDecimal(metrics.sharpe_ratio, 2) : "—"}
      </td>
      <td className={cn(numeric, "px-2 2xl:px-2.5", equity == null && "text-faint")}>
        {yuan(equity ?? capital)}
      </td>
    </>
  );
}

function UnitRows({
  report,
  hasSelection,
  selectedSet,
  onToggleUnit,
}: {
  report: BacktestReportSummary;
  hasSelection: boolean;
  selectedSet: ReadonlySet<string>;
  onToggleUnit?: (report: BacktestReportSummary, unitId: string, checked: boolean) => void;
}) {
  const detail = useQuery(backtestReportQueryOptions(report.report_id));
  const scopes = new Map(detail.data?.units.map((scope) => [scope.scope_id, scope]));
  return (
    <>
      {detail.error && (
        <DataTableRow>
          <td colSpan={hasSelection ? 10 : 9} className="p-2 whitespace-normal">
            <ErrorBanner error={detail.error} />
            <Button size="sm" variant="ghost" onClick={() => void detail.refetch()}>重新加载单元绩效</Button>
          </td>
        </DataTableRow>
      )}
      {report.units.map((unit) => {
        const scope = scopes.get(unit.unit_id);
        const id = comparisonId(report.report_id, unit.unit_id);
        return (
          <DataTableRow key={unit.unit_id} className="bg-inset/40">
            {hasSelection && (
              <td className="py-2 pr-1 pl-3 align-middle">
                <div className="flex items-center">
                  <Checkbox
                    aria-label={`勾选对比单元 ${report.name} · ${unit.name}`}
                    checked={selectedSet.has(id)}
                    onCheckedChange={(checked) => onToggleUnit?.(report, unit.unit_id, Boolean(checked))}
                  />
                </div>
              </td>
            )}
            <td
              className={cn(
                "sticky left-0 z-10 min-w-0 bg-inset py-2 pr-2 align-middle",
                hasSelection ? "pl-6" : "pl-7",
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
            <td className="px-2 py-2 align-middle text-2xs whitespace-nowrap text-muted-foreground 2xl:px-3">
              <div className="truncate" title={`初始资金 ${yuan(unit.initial_capital)}`}>
                初始资金 <span className="font-mono tabular-nums">{yuan(unit.initial_capital)}</span>
              </div>
            </td>
            {scope ? (
              <PerformanceCells metrics={scope.metrics} equity={scope.ending_equity} capital={unit.initial_capital} />
            ) : (
              <td colSpan={5} className="px-3 py-2 text-center text-faint">
                {detail.isPending ? <Skeleton className="h-4 w-full" /> : "暂无单元绩效"}
              </td>
            )}
            <td className="py-2 pr-3 pl-1" />
          </DataTableRow>
        );
      })}
    </>
  );
}

export function BacktestReportListView({
  selectedIds = [],
  onSelectedIdsChange,
  onCompare,
}: BacktestReportListViewProps = {}) {
  const [expanded, setExpanded] = useState<string[]>(() =>
    selectedIds.filter(isUnitSelectionId).map((id) => comparisonTarget(id).report_id),
  );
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
  const [batchDeleteOpen, setBatchDeleteOpen] = useState(false);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [selectedMeta, setSelectedMeta] = useState<Record<string, SelectedReportMeta>>({});
  const [selectedAllScope, setSelectedAllScope] = useState<string | null>(null);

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

  const displayedItems = useMemo(() => listQuery.data?.items ?? [], [listQuery.data?.items]);
  const displayedById = useMemo(
    () => new Map(displayedItems.map((item) => [item.report_id, item])),
    [displayedItems],
  );

  const hasSelection = Boolean(onSelectedIdsChange);
  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const selectableReports = useMemo(
    () => displayedItems.filter((item) => isBacktestReportSelectable(item.status)),
    [displayedItems],
  );
  const selectedPageReportCount = useMemo(
    () => selectableReports.filter((item) => selectedSet.has(item.report_id)).length,
    [selectableReports, selectedSet],
  );
  const allPageSelected =
    selectableReports.length > 0 && selectedPageReportCount === selectableReports.length;
  const somePageSelected = selectedPageReportCount > 0 && !allPageSelected;
  const selectedReportIds = useMemo(
    () => selectedIds.filter((id) => !isUnitSelectionId(id)),
    [selectedIds],
  );
  const selectedUnitIds = useMemo(
    () => selectedIds.filter((id) => isUnitSelectionId(id)),
    [selectedIds],
  );

  const resolveReportMeta = (reportId: string): SelectedReportMeta | undefined => {
    const live = displayedById.get(reportId);
    if (live) return { name: live.name, status: live.status };
    return selectedMeta[reportId];
  };

  const rememberReports = (reports: readonly BacktestReportSummary[]) => {
    if (reports.length === 0) return;
    setSelectedMeta((prev) => {
      let changed = false;
      const next = { ...prev };
      for (const item of reports) {
        const curr = prev[item.report_id];
        if (!curr || curr.name !== item.name || curr.status !== item.status) {
          next[item.report_id] = { name: item.name, status: item.status };
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  };

  const filterScopeKey = JSON.stringify([statusFilter, searchQuery]);
  const totalCount = listQuery.data?.total ?? 0;

  const cancelAction = useAction(async (reportId: string) => api.cancelBacktest(reportId));
  const deleteAction = useAction(async (reportId: string) => api.deleteBacktestReport(reportId));
  const batchDeleteAction = useAction(async (reportIds: string[]) =>
    api.batchDeleteBacktestReports({ report_ids: reportIds }),
  );
  const selectAllMatchingAction = useAction(async () => {
    const collected: BacktestReportSummary[] = [];
    let offset = 0;
    let total = Infinity;
    while (offset < total) {
      const page = await api.listBacktests({
        ...(statuses ? { status: statuses } : {}),
        ...(searchQuery ? { query: searchQuery } : {}),
        sort: sortState.sort,
        order: sortState.order,
        offset,
        limit: SELECT_ALL_PAGE_SIZE,
      });
      total = page.total;
      if (page.items.length === 0) break;
      collected.push(...page.items);
      offset += page.items.length;
    }
    return collected;
  });

  const handleToggleReport = (report: BacktestReportSummary, checked: boolean) => {
    if (!onSelectedIdsChange) return;
    if (checked) {
      rememberReports([report]);
    } else {
      setSelectedAllScope(null);
    }
    onSelectedIdsChange((prev) => toggleSelection(prev, report.report_id, checked));
  };

  const handleToggleUnit = (report: BacktestReportSummary, unitId: string, checked: boolean) => {
    if (!onSelectedIdsChange) return;
    if (checked) {
      rememberReports([report]);
    }
    onSelectedIdsChange((prev) =>
      toggleSelection(prev, comparisonId(report.report_id, unitId), checked),
    );
  };

  const handleTogglePageSelectAll = (checked: boolean) => {
    if (!onSelectedIdsChange || selectableReports.length === 0) return;
    if (checked) {
      rememberReports(selectableReports);
      const pageIds = selectableReports.map((item) => item.report_id);
      onSelectedIdsChange((prev) => mergeSelection(prev, pageIds));
      return;
    }
    const pageIdSet = new Set(selectableReports.map((item) => item.report_id));
    setSelectedAllScope(null);
    onSelectedIdsChange((prev) => prev.filter((id) => !pageIdSet.has(id)));
  };

  const handleSelectAllMatching = async () => {
    if (!onSelectedIdsChange) return;
    const allItems = await selectAllMatchingAction.run();
    if (!allItems) return;
    const selectable = allItems.filter((item) => isBacktestReportSelectable(item.status));
    const skippedRunning = allItems.length - selectable.length;
    rememberReports(selectable);
    onSelectedIdsChange((prev) =>
      mergeSelection(
        prev,
        selectable.map((item) => item.report_id),
      ),
    );
    setSelectedAllScope(filterScopeKey);
    if (skippedRunning > 0) {
      toast.info(
        `已全选 ${selectable.length} 份可操作报告`,
        `已跳过 ${skippedRunning} 项运行中任务`,
      );
    }
  };

  const handleClearSelection = () => {
    setSelectedAllScope(null);
    setSelectedMeta({});
    onSelectedIdsChange?.([]);
  };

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
      const removed = new Set([targetId]);
      onSelectedIdsChange?.((prev) => removeReportsFromSelection(prev, removed));
      setSelectedMeta((prev) => {
        if (!(targetId in prev)) return prev;
        const next = { ...prev };
        delete next[targetId];
        return next;
      });
      setSelectedAllScope(null);
      toast.success("已删除历史回测报告", deletingReport.name);
      await refetchAll(listQuery, activeTasksQuery.isEnabled && activeTasksQuery);
    }
  };

  const handleConfirmBatchDelete = async () => {
    if (selectedReportIds.length === 0) return;
    const targetIds = [...selectedReportIds];
    const res = await batchDeleteAction.run(targetIds);
    if (res) {
      const removed = new Set([...res.deleted_ids, ...res.missing_ids]);
      onSelectedIdsChange?.((prev) => removeReportsFromSelection(prev, removed));
      setSelectedMeta((prev) => {
        const next = { ...prev };
        for (const id of removed) delete next[id];
        return next;
      });
      setSelectedAllScope(null);
      if (res.deleted_ids.length > 0 && res.missing_ids.length === 0) {
        toast.success(`已删除 ${res.deleted_ids.length} 份历史回测报告`);
      } else if (res.deleted_ids.length > 0) {
        toast.success(
          `已删除 ${res.deleted_ids.length} 份历史回测报告`,
          `另有 ${res.missing_ids.length} 份已不存在`,
        );
      } else {
        toast.info("所选回测报告已不存在");
      }
      await refetchAll(listQuery, activeTasksQuery.isEnabled && activeTasksQuery);
    }
  };

  const hasNonCompletedSelected = selectedIds.some((id) => {
    const meta = resolveReportMeta(comparisonTarget(id).report_id);
    return meta != null && meta.status !== "completed";
  });
  const canCompare =
    !hasNonCompletedSelected &&
    selectedIds.length >= MIN_COMPARE &&
    selectedIds.length <= MAX_COMPARE;
  const compareTip = canCompare
    ? "对比收益、回撤、配置和成交差异"
    : hasNonCompletedSelected
      ? "仅已完成的回测报告可参与并排对比，请取消勾选未完成项"
      : selectedIds.length > MAX_COMPARE
        ? `并排对比最多支持 ${MAX_COMPARE} 个组合或单元，当前已勾选 ${selectedIds.length} 项`
        : "勾选 2 至 5 个已完成报告或单元，展开已完成报告可选单元";

  const canBatchDelete = selectedReportIds.length > 0;
  const batchDeleteTip = canBatchDelete
    ? "批量删除已勾选的回测报告（删除前需二次确认）"
    : selectedUnitIds.length > 0
      ? "仅支持批量删除整份回测报告，单元勾选仅用于并排对比"
      : "勾选已完成、已取消或异常的回测报告后可批量删除";

  const canSelectAllMatching =
    allPageSelected && totalCount > displayedItems.length && selectedAllScope !== filterScopeKey;

  const selectionSummaryLabel =
    selectedReportIds.length > 0 && selectedUnitIds.length > 0
      ? `已选 ${selectedReportIds.length} 份报告、${selectedUnitIds.length} 个单元`
      : selectedReportIds.length > 0
        ? `已选 ${selectedReportIds.length} 份报告`
        : `已选 ${selectedUnitIds.length} 个单元`;

  const batchDeletePreviewNames = selectedReportIds
    .slice(0, BATCH_DELETE_PREVIEW_LIMIT)
    .map((id) => resolveReportMeta(id)?.name ?? id);
  const batchDeleteOverflowCount = Math.max(
    0,
    selectedReportIds.length - batchDeletePreviewNames.length,
  );

  const selectionFooterExtra =
    hasSelection && selectedIds.length > 0 ? (
      <div
        role="status"
        aria-live="polite"
        aria-label="已选回测报告状态"
        className="inline-flex flex-wrap items-center gap-2 whitespace-nowrap"
      >
        <span aria-hidden className="h-3 w-px bg-border-soft" />
        <span className="font-medium text-foreground tabular-nums">{selectionSummaryLabel}</span>
        {canSelectAllMatching && (
          <button
            type="button"
            disabled={selectAllMatchingAction.pending}
            onClick={() => void handleSelectAllMatching()}
            className="cursor-pointer rounded-sm font-medium text-info-fg hover:underline focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none disabled:cursor-wait disabled:opacity-60"
          >
            {selectAllMatchingAction.pending
              ? "全选中…"
              : `全选全部 ${totalCount} 份`}
          </button>
        )}
        <button
          type="button"
          onClick={handleClearSelection}
          className="cursor-pointer rounded-sm text-muted-foreground hover:text-foreground hover:underline focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
        >
          清空勾选
        </button>
      </div>
    ) : undefined;

  const hasFilters = statusFilter !== "all" || Boolean(searchQuery);
  const hasSelectionColumn = hasSelection;

  return (
    <div className="flex h-full min-h-0 w-full flex-col gap-3 overflow-hidden px-3 py-3 sm:px-4 sm:py-3.5">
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
              <ToggleGroupItem key={opt.key} value={opt.key} className="h-[22px] px-2.5 text-2xs">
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
              className="h-7 w-52 pl-8 pr-7 sm:w-60"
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
          {onCompare && (
            <Tip content={compareTip}>
              <span>
                <Button
                  type="button"
                  size="sm"
                  variant={canCompare ? "primary" : "secondary"}
                  disabled={!canCompare}
                  onClick={() => onCompare(selectedIds)}
                  className="h-7 gap-1.5 px-2.5 text-xs"
                >
                  <GitCompareArrows className="size-3.5" />
                  <span>并排对比</span>
                  {selectedIds.length > 0 && (
                    <span
                      className={cn(
                        "inline-grid h-4 min-w-4 place-items-center rounded px-1 font-mono text-2xs leading-none font-semibold tabular-nums",
                        canCompare
                          ? "bg-primary-foreground/20"
                          : "bg-inset text-muted-foreground",
                      )}
                    >
                      {selectedIds.length}
                    </span>
                  )}
                </Button>
              </span>
            </Tip>
          )}
          {hasSelection && (
            <Tip content={batchDeleteTip}>
              <span>
                <Button
                  type="button"
                  size="sm"
                  variant={canBatchDelete ? "danger" : "secondary"}
                  disabled={!canBatchDelete}
                  onClick={() => setBatchDeleteOpen(true)}
                  className="h-7 gap-1.5 px-2.5 text-xs"
                >
                  <Trash2 className="size-3.5" />
                  <span>删除所选</span>
                  {canBatchDelete && (
                    <span className="inline-grid h-4 min-w-4 place-items-center rounded bg-destructive-foreground/20 px-1 font-mono text-2xs leading-none font-semibold tabular-nums">
                      {selectedReportIds.length}
                    </span>
                  )}
                </Button>
              </span>
            </Tip>
          )}
          <RefreshButton
            tip="刷新回测任务与报告列表"
            aria-label="刷新回测任务与报告列表"
            refreshing={listQuery.isRefetching}
            onRefresh={() => refetchAll(listQuery, activeTasksQuery.isEnabled && activeTasksQuery)}
          />
          <Button
            type="button"
            size="sm"
            variant="secondary"
            className="h-7 gap-1.5 px-2.5 text-xs"
            onClick={() => setCreateOpen(true)}
          >
            <Plus className="size-3.5" />
            <span>新建回测</span>
          </Button>
        </div>
      </section>

      {(listQuery.error ||
        cancelAction.error ||
        deleteAction.error ||
        batchDeleteAction.error ||
        selectAllMatchingAction.error) && (
        <div className="flex-none space-y-2">
          {listQuery.error && <ErrorBanner error={listQuery.error} />}
          {cancelAction.error && <ErrorBanner error={cancelAction.error} />}
          {deleteAction.error && <ErrorBanner error={deleteAction.error} />}
          {batchDeleteAction.error && <ErrorBanner error={batchDeleteAction.error} />}
          {selectAllMatchingAction.error && <ErrorBanner error={selectAllMatchingAction.error} />}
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
                      variant="danger"
                      aria-label={`取消回测 ${task.name}`}
                      pending={isCancelling}
                      pendingText="取消中…"
                      onClick={() => void handleCancel(task)}
                      className="h-7 gap-1.5 px-2.5 text-xs"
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
              extra={selectionFooterExtra}
            />
          )}
        </Card>
      ) : (
        <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <DataTable
            containerClassName="min-h-0 flex-1 overflow-auto"
            className={cn(
              "table-fixed",
              hasSelectionColumn ? "min-w-[1008px]" : "min-w-[970px]",
            )}
          >
            <colgroup>
              {hasSelectionColumn && <col className="w-[38px] 2xl:w-[42px]" />}
              <col />
              <col className="w-[78px] 2xl:w-[84px]" />
              <col className="w-[208px] 2xl:w-[244px]" />
              <col className="w-[80px] 2xl:w-[90px]" />
              <col className="w-[78px] 2xl:w-[88px]" />
              <col className="w-[78px] 2xl:w-[88px]" />
              <col className="w-[72px] 2xl:w-[82px]" />
              <col className="w-[112px] 2xl:w-[124px]" />
              <col className="w-[76px] 2xl:w-[88px]" />
            </colgroup>
            <DataTableHeader className="z-20">
              <tr>
                {hasSelectionColumn && (
                  <DataTableHead className="pr-1 pl-3 first:pl-3">
                    <div className="flex items-center">
                      <Tip
                        content={
                          selectableReports.length === 0
                            ? "当前页无可勾选的已终结回测报告"
                            : allPageSelected
                              ? "取消全选当前页"
                              : "全选当前页可操作报告"
                        }
                      >
                        <span className="inline-flex">
                          <Checkbox
                            aria-label="全选当前页回测报告"
                            checked={allPageSelected}
                            indeterminate={somePageSelected}
                            disabled={selectableReports.length === 0}
                            onCheckedChange={(checked) =>
                              handleTogglePageSelectAll(Boolean(checked))
                            }
                          />
                        </span>
                      </Tip>
                    </div>
                  </DataTableHead>
                )}
                <SortableHead
                  active={sortState.sort === "created_at"}
                  order={sortState.order}
                  onSort={() => handleSort("created_at")}
                  className={cn("sticky left-0 z-20 bg-table-head px-2.5 2xl:px-3.5", !hasSelectionColumn && "first:pl-3")}
                >
                  报告 / 工作流
                </SortableHead>
                <DataTableHead className="px-1.5 2xl:px-2.5">状态</DataTableHead>
                <SortableHead
                  active={sortState.sort === "start_date"}
                  order={sortState.order}
                  onSort={() => handleSort("start_date")}
                  className="px-2 2xl:px-3"
                >
                  区间与口径
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "total_return"}
                  order={sortState.order}
                  onSort={() => handleSort("total_return")}
                  className="px-1.5 2xl:px-2.5"
                >
                  总收益率
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "cagr"}
                  order={sortState.order}
                  onSort={() => handleSort("cagr")}
                  className="px-1.5 2xl:px-2.5"
                >
                  年化收益
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "max_drawdown"}
                  order={sortState.order}
                  onSort={() => handleSort("max_drawdown")}
                  className="px-1.5 2xl:px-2.5"
                >
                  最大回撤
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "sharpe_ratio"}
                  order={sortState.order}
                  onSort={() => handleSort("sharpe_ratio")}
                  className="px-1.5 2xl:px-2.5"
                >
                  夏普比率
                </SortableHead>
                <SortableHead
                  numeric
                  active={sortState.sort === "ending_equity"}
                  order={sortState.order}
                  onSort={() => handleSort("ending_equity")}
                  className="px-2 2xl:px-2.5"
                >
                  期末资产
                </SortableHead>
                <DataTableHead numeric className="pr-3 pl-1 last:pr-3 2xl:px-3">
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
                const benchmarkShortText =
                  report.benchmark_security.name?.trim() ||
                  `${report.benchmark_security.market}.${report.benchmark_security.code}`;
                const rangeTip = `${report.start_date} ~ ${report.end_date}（${report.trading_days_count} 日） · ${modeLabel} · 基准 ${benchmarkText}`;
                return (
                  <Fragment key={report.report_id}>
                    <DataTableRow>
                      {hasSelectionColumn && (
                        <td className="py-2 pr-1 pl-3 align-middle">
                          <div className="flex items-center">
                            {isRunning ? (
                              <Tip content="运行中的回测任务不可对比或删除，请先取消">
                                <span className="inline-flex">
                                  <Checkbox
                                    aria-label={`勾选报告 ${report.name}`}
                                    checked={false}
                                    disabled
                                  />
                                </span>
                              </Tip>
                            ) : (
                              <Checkbox
                                aria-label={`勾选报告 ${report.name}`}
                                checked={selectedSet.has(report.report_id)}
                                onCheckedChange={(checked) =>
                                  handleToggleReport(report, Boolean(checked))
                                }
                              />
                            )}
                          </div>
                        </td>
                      )}
                      <td
                        className={cn(
                          "sticky left-0 z-10 min-w-0 bg-card px-2.5 py-2 align-middle transition-colors group-hover/row:bg-table-row-hover 2xl:px-3.5",
                          !hasSelectionColumn && "pl-3",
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
                                className="inline-flex min-w-0 max-w-full items-center gap-1 rounded bg-inset px-1.5 py-0.5 text-2xs text-body"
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

                      <td className="px-1.5 py-2 align-middle whitespace-nowrap 2xl:px-2.5">
                        <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
                      </td>

                      <td className="min-w-0 px-2 py-2 align-middle whitespace-nowrap 2xl:px-3">
                        <div className="flex min-w-0 flex-col gap-0.5 text-2xs" title={rangeTip}>
                          <span className="truncate font-mono text-foreground tabular-nums">
                            {report.start_date} ~ {report.end_date}
                            <span className="hidden 2xl:inline">
                              （{report.trading_days_count} 日）
                            </span>
                          </span>
                          <span className="truncate text-faint">
                            <span className="font-mono tabular-nums 2xl:hidden">
                              {report.trading_days_count} 日 ·{" "}
                            </span>
                            {modeLabel} · 基准{" "}
                            <span className="font-mono 2xl:hidden">{benchmarkShortText}</span>
                            <span className="hidden font-mono 2xl:inline">{benchmarkText}</span>
                          </span>
                        </div>
                      </td>

                      <PerformanceCells
                        metrics={report}
                        equity={report.ending_equity}
                        capital={report.initial_capital}
                      />

                      <td className="py-2 pr-3 pl-1 text-right align-middle whitespace-nowrap 2xl:px-3">
                        <div className="inline-flex items-center justify-end gap-0.5 2xl:gap-1">
                          <Tip content="编辑报告">
                            <Button
                              type="button"
                              size="icon"
                              variant="ghost"
                              aria-label={`编辑报告 ${report.name}`}
                              onClick={() => setEditingReport(report)}
                            >
                              <Pencil className="size-3.5" />
                            </Button>
                          </Tip>
                          {!isRunning && (
                            <Tip content="删除报告">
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
                            </Tip>
                          )}
                        </div>
                      </td>
                    </DataTableRow>
                    {hasUnits && isExpanded && (
                      <UnitRows
                        report={report}
                        hasSelection={hasSelectionColumn}
                        selectedSet={selectedSet}
                        onToggleUnit={handleToggleUnit}
                      />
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
              extra={selectionFooterExtra}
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

      <ConfirmDialog
        open={batchDeleteOpen && selectedReportIds.length > 0}
        onOpenChange={setBatchDeleteOpen}
        tone="danger"
        title={
          selectedReportIds.length === 1
            ? "确认删除回测报告"
            : `确认删除 ${selectedReportIds.length} 份回测报告`
        }
        description={
          selectedReportIds.length === 1 ? (
            <>
              永久删除报告「{batchDeletePreviewNames[0]}」及对应的资产快照、交易明细与轮次记录。删除后无法恢复。
            </>
          ) : (
            <>
              永久删除已选的 {selectedReportIds.length} 份历史回测报告及对应的资产快照、交易明细与轮次记录。删除后无法恢复。
            </>
          )
        }
        details={
          selectedReportIds.length > 1 ? (
            <ul className="min-w-0 space-y-1">
              {batchDeletePreviewNames.map((name, idx) => (
                <li key={`${selectedReportIds[idx]}`} className="truncate" title={name}>
                  · {name}
                </li>
              ))}
              {batchDeleteOverflowCount > 0 && (
                <li className="text-muted-foreground">
                  …及其他 {batchDeleteOverflowCount} 份报告
                </li>
              )}
            </ul>
          ) : undefined
        }
        confirmLabel="确认删除"
        pending={batchDeleteAction.pending}
        onConfirm={handleConfirmBatchDelete}
      />
    </div>
  );
}
