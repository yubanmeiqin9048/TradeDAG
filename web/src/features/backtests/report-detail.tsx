import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useMatch, useNavigate } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowLeft,
  Pencil,
  SlidersHorizontal,
  Square,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { backtestReportQueryOptions } from "@/shared/api/queries";
import {
  api,
  type BacktestScopePerformance,
} from "@/shared/api/resources";
import { EnvironmentDot } from "@/shared/components/environment-pill";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Input } from "@/shared/ui/input";
import { Progress } from "@/shared/ui/progress";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Skeleton } from "@/shared/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/shared/ui/tabs";
import { toast } from "@/shared/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { Tip } from "@/shared/ui/tooltip";
import { useAction } from "@/shared/hooks/use-command";
import { refetchAll } from "@/shared/lib/query";
import type {
  BacktestAnalyticsSubTab,
  BacktestLedgerSubTab,
  BacktestReportSearch,
  BacktestReportTab,
} from "@/shared/lib/search";
import { cn } from "@/shared/lib/utils";

import { BacktestAnalysis } from "./analysis";
import { BacktestConfigSnapshotSheet } from "./config-sheet";
import { type IssueTarget } from "./diagnostics";
import {
  BacktestAssumptionsBanner,
  BacktestDiagnosticsView,
  summarizeDiagnostics,
} from "./diagnostics-view";
import { EditBacktestDialog } from "./edit-dialog";
import {
  CUSTOM_ETF_OPTION,
  TASK_STATUS_META,
  formatBenchmarkSecurity,
  getBenchmarkIndexOptions,
  resolveCustomEtfBenchmark,
  securityBenchmarkToken,
  unsignedRatioPercent,
} from "./helpers";
import { BacktestLedgersCard, type LedgerFilter } from "./ledgers";
import { BacktestKpiGrid, BacktestOverviewView } from "./overview-view";
import { BacktestRoundTracePanel } from "./round-trace";

export { BacktestAssumptionsBanner, BacktestKpiGrid };

const ANALYTICS_SUBS = new Set<BacktestAnalyticsSubTab>([
  "risk",
  "attribution",
  "trades",
  "capital",
  "calendar",
]);
const LEDGER_SUBS = new Set<BacktestLedgerSubTab>([
  "orders",
  "fills",
  "dividends",
  "positions",
]);

export interface BacktestReportDetailViewProps {
  reportId: string;
}

export function BacktestReportDetailView({ reportId }: BacktestReportDetailViewProps) {
  const navigate = useNavigate({ from: "/backtests/$reportId" });
  const match = useMatch({ from: "/backtests/$reportId", shouldThrow: false });
  const search: BacktestReportSearch = match?.search ?? {};

  const activeTab: BacktestReportTab = search.tab ?? "overview";
  const activeAnalyticsSub: BacktestAnalyticsSubTab =
    search.sub && ANALYTICS_SUBS.has(search.sub as BacktestAnalyticsSubTab)
      ? (search.sub as BacktestAnalyticsSubTab)
      : "risk";
  const activeLedgerSub: BacktestLedgerSubTab =
    search.sub && LEDGER_SUBS.has(search.sub as BacktestLedgerSubTab)
      ? (search.sub as BacktestLedgerSubTab)
      : "orders";

  const scopeId = search.unit ?? "portfolio";
  const benchmarkParam = search.benchmark ?? null;
  const selectedDate = search.date ?? null;

  const [benchmarkChoice, setBenchmarkChoice] = useState<string>("");
  const [customEtfInput, setCustomEtfInput] = useState("");
  const [customEtfError, setCustomEtfError] = useState<string | null>(null);
  const [traceTarget, setTraceTarget] = useState<(IssueTarget & { request: number }) | null>(null);
  const [configOpen, setConfigOpen] = useState(false);
  const [editingOpen, setEditingOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  useEffect(() => {
    setBenchmarkChoice("");
    setCustomEtfInput("");
    setCustomEtfError(null);
    setTraceTarget(null);
  }, [reportId]);

  const updateSearch = (
    patch: Partial<BacktestReportSearch>,
    opts: { replace?: boolean } = {},
  ) => {
    void navigate({
      to: "/backtests/$reportId",
      params: { reportId },
      replace: opts.replace ?? false,
      search: (prev) => ({ ...prev, ...patch }),
    });
  };

  const detailQuery = useQuery({
    ...backtestReportQueryOptions(reportId, benchmarkParam),
    placeholderData: keepPreviousData,
  });
  const detail = detailQuery.data;

  const benchmarkIndexOptions = useMemo(() => getBenchmarkIndexOptions(), []);
  const knownIndexValues = useMemo(
    () => new Set(benchmarkIndexOptions.map((o) => o.value)),
    [benchmarkIndexOptions],
  );

  const effectiveSelectValue = useMemo(() => {
    if (benchmarkChoice) return benchmarkChoice;
    if (!detail) return "SH000300";
    const tok = securityBenchmarkToken(detail.benchmark_security);
    return knownIndexValues.has(tok) ? tok : CUSTOM_ETF_OPTION;
  }, [benchmarkChoice, detail, knownIndexValues]);

  const benchmarkSelectItems = useMemo(() => {
    const map: Record<string, string> = {};
    for (const opt of benchmarkIndexOptions) {
      map[opt.value] = opt.label;
    }
    map[CUSTOM_ETF_OPTION] =
      detail && !knownIndexValues.has(securityBenchmarkToken(detail.benchmark_security))
        ? `自定义 ETF：${formatBenchmarkSecurity(detail.benchmark_security)}`
        : "自定义场内 ETF…";
    return map;
  }, [benchmarkIndexOptions, detail, knownIndexValues]);

  const cancelAction = useAction(async () => api.cancelBacktest(reportId));
  const deleteAction = useAction(async () => api.deleteBacktestReport(reportId));

  const activeScope: BacktestScopePerformance | null = useMemo(() => {
    if (!detail) return null;
    if (scopeId === "portfolio") return detail.portfolio ?? null;
    return detail.units.find((u) => u.scope_id === scopeId) ?? detail.portfolio ?? null;
  }, [detail, scopeId]);

  const ledgerFilter: LedgerFilter | undefined = useMemo(() => {
    if (!search.start && !search.end && !search.symbol && !search.side && !search.status) {
      return undefined;
    }
    return {
      start_date: search.start,
      end_date: search.end,
      symbol: search.symbol,
      side: search.side,
      status: search.status,
    };
  }, [search.start, search.end, search.symbol, search.side, search.status]);

  const attributionPeriod = useMemo(() => {
    if (search.start && search.end) {
      return { start_date: search.start, end_date: search.end };
    }
    return undefined;
  }, [search.start, search.end]);

  if (detailQuery.isPending && !detail) {
    return (
      <div className="flex h-full min-h-0 flex-col bg-background">
        <div className="flex h-12 flex-none items-center gap-3 border-b border-border-soft px-4">
          <Skeleton className="h-6 w-20" />
          <Skeleton className="h-6 w-56" />
        </div>
        <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-5">
          <Skeleton className="h-28 w-full rounded-xl" />
          <Skeleton className="h-64 w-full rounded-xl" />
        </div>
      </div>
    );
  }

  if (detailQuery.error && !detail) {
    return (
      <div className="flex h-full min-h-0 flex-col bg-background">
        <header className="flex h-12 flex-none items-center gap-2 border-b border-border-soft px-4">
          <Link
            to="/backtests"
            className="inline-flex h-8 items-center gap-1 rounded-md px-2 text-xs font-medium text-muted-foreground hover:bg-accent hover:text-foreground"
          >
            <ArrowLeft className="size-3.5" />
            返回回测列表
          </Link>
        </header>
        <div className="mx-auto w-full max-w-[1560px] p-5">
          <ErrorBanner error={detailQuery.error} />
        </div>
      </div>
    );
  }

  if (!detail) return null;

  const { summary } = detail;
  const statusMeta = TASK_STATUS_META[summary.status];
  const isRunning = summary.status === "running" || summary.status === "queued";
  const benchmarkLabel = formatBenchmarkSecurity(detail.benchmark_security);
  const activeUnitId =
    activeScope && activeScope.scope_id !== "portfolio" ? activeScope.scope_id : undefined;
  const diagSummary = summarizeDiagnostics(detail.assumptions);

  const handleBenchmarkSelect = (next: string | null) => {
    if (!next) return;
    setBenchmarkChoice(next);
    setCustomEtfError(null);
    if (next !== CUSTOM_ETF_OPTION) {
      updateSearch({ benchmark: next }, { replace: true });
    }
  };

  const applyCustomEtfBenchmark = () => {
    const parsed = resolveCustomEtfBenchmark(customEtfInput);
    if (!parsed.valid) {
      setCustomEtfError(parsed.error);
      return;
    }
    setCustomEtfError(null);
    updateSearch({ benchmark: parsed.benchmark }, { replace: true });
  };

  const handleTabChange = (next: BacktestReportTab) => {
    if (next === activeTab) return;
    setTraceTarget(null);
    updateSearch({
      tab: next === "overview" ? undefined : next,
      sub: undefined,
      run: next === "trace" ? search.run : undefined,
      node: next === "trace" ? search.node : undefined,
    });
  };

  const handleOpenIssueTrace = (target: IssueTarget) => {
    setTraceTarget((prev) => ({ ...target, request: (prev?.request ?? 0) + 1 }));
    const sec = target.sample.security;
    updateSearch({
      tab: "trace",
      sub: undefined,
      date: undefined,
      start: undefined,
      end: undefined,
      run: undefined,
      node: target.group.source_node_id,
      symbol: sec ? `${sec.market}${sec.code}` : undefined,
    });
  };

  const handleOpenRunTrace = (runId: string) => {
    setTraceTarget(null);
    updateSearch({
      tab: "trace",
      sub: undefined,
      date: undefined,
      start: undefined,
      end: undefined,
      symbol: undefined,
      run: runId,
      node: undefined,
    });
  };

  return (
    <div className="flex h-full min-h-0 flex-col bg-background">
      <header className="flex min-h-12 flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-background px-3 py-1.5 sm:px-4">
        <div className="flex min-w-0 items-center gap-2">
          <Tip content="返回历史回测列表">
            <Link
              to="/backtests"
              className="inline-flex h-8 shrink-0 items-center gap-1 rounded-md px-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
            >
              <ArrowLeft className="size-3.5" />
              <span className="hidden sm:inline">列表</span>
            </Link>
          </Tip>
          <span aria-hidden className="h-4 w-px flex-none bg-border-soft" />
          <div className="flex min-w-0 items-center gap-2">
            <h1 className="truncate text-[14px] font-semibold tracking-[-0.015em] text-foreground">
              {summary.name}
            </h1>
            <Badge tone={statusMeta.tone} className="shrink-0">
              {statusMeta.label}
            </Badge>
            {summary.origin === "canvas_replay" && (
              <Badge tone="mute" className="hidden shrink-0 md:inline-flex">
                画布回放转存
              </Badge>
            )}
            <span className="hidden shrink-0 rounded border border-border-soft bg-inset/65 px-1.5 py-0.5 font-mono text-2xs text-muted-foreground tabular-nums 2xl:inline-flex">
              {summary.start_date} ~ {summary.end_date} · {summary.trading_days_count} 日
            </span>
          </div>
        </div>

        <Tabs
          value={activeTab}
          onValueChange={(next) => handleTabChange(next as BacktestReportTab)}
        >
          <TabsList aria-label="回测报告主视图">
            <TabsTrigger value="overview">总览</TabsTrigger>
            <TabsTrigger value="analytics">归因与绩效</TabsTrigger>
            <TabsTrigger value="ledgers">交易账本</TabsTrigger>
            <TabsTrigger value="trace">轮次画布</TabsTrigger>
            <TabsTrigger value="diagnostics" className="gap-1.5">
              <span>诊断与执行</span>
              {diagSummary.totalAttention > 0 && (
                <span
                  className={cn(
                    "inline-grid h-4 min-w-4 place-items-center rounded-full px-1 font-mono text-[10px] leading-none font-semibold tabular-nums",
                    diagSummary.hasCritical
                      ? "bg-fail-surface text-fail-fg ring-1 ring-fail-border"
                      : "bg-warn-surface text-warn-fg ring-1 ring-warn-border",
                  )}
                >
                  {diagSummary.totalAttention > 99 ? "99+" : diagSummary.totalAttention}
                </span>
              )}
            </TabsTrigger>
          </TabsList>
        </Tabs>

        <div className="flex shrink-0 items-center gap-1.5">
          <Button
            type="button"
            size="sm"
            variant="secondary"
            className="gap-1.5"
            onClick={() => setConfigOpen(true)}
          >
            <SlidersHorizontal className="size-3.5" />
            <span className="hidden md:inline">配置快照</span>
          </Button>
          <RefreshButton
            tip="刷新报告详情"
            aria-label="刷新报告详情"
            refreshing={detailQuery.isRefetching}
            onRefresh={() => refetchAll(detailQuery)}
          />
          <Button
            type="button"
            size="sm"
            variant="secondary"
            onClick={() => setEditingOpen(true)}
          >
            <Pencil className="size-3.5" />
            <span className="hidden xl:inline">编辑信息</span>
          </Button>
          {isRunning ? (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              pending={cancelAction.pending}
              pendingText="取消中…"
              onClick={async () => {
                const res = await cancelAction.run();
                if (res) {
                  toast.success("已请求取消回测任务");
                  await refetchAll(detailQuery);
                }
              }}
              className="text-fail-fg hover:border-fail-border hover:bg-fail-surface"
            >
              {!cancelAction.pending && <Square className="size-3 fill-current" />}
              取消回测
            </Button>
          ) : (
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label="删除此回测报告"
              onClick={() => setDeleteOpen(true)}
              className="text-muted-foreground hover:text-fail-fg"
            >
              <Trash2 className="size-3.5" />
            </Button>
          )}
        </div>
      </header>

      {activeScope && (
        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/75 px-3 py-1.5 sm:px-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-2xs font-medium text-muted-foreground">核算视角</span>
            <ToggleGroup
              aria-label="回测核算视角"
              value={[activeScope.scope_id]}
              onValueChange={(vals) => {
                const next = vals[0];
                if (!next) return;
                updateSearch(
                  { unit: next === "portfolio" ? undefined : next },
                  { replace: true },
                );
              }}
            >
              <ToggleGroupItem value="portfolio" className="h-7 px-2.5 text-2xs">
                组合汇总（{detail.units.length} 单元）
              </ToggleGroupItem>
              {detail.units.map((u) => (
                <ToggleGroupItem
                  key={u.scope_id}
                  value={u.scope_id}
                  className="h-7 gap-1.5 px-2.5 text-2xs"
                >
                  {u.unit_config && (
                    <EnvironmentDot
                      environment={u.unit_config.source_environment}
                      authorized
                    />
                  )}
                  <span>{u.name}</span>
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {(diagSummary.hasCritical || diagSummary.hasWarning) && activeTab !== "diagnostics" && (
              <button
                type="button"
                onClick={() => handleTabChange("diagnostics")}
                className={cn(
                  "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-colors",
                  diagSummary.hasCritical
                    ? "border-fail-border bg-fail-surface/70 text-fail-fg hover:bg-fail-surface"
                    : "border-warn-border bg-warn-surface/70 text-warn-fg hover:bg-warn-surface",
                )}
              >
                <AlertTriangle className="size-3 flex-none" />
                <span>
                  {diagSummary.dataIssueRoots > 0
                    ? `异常根因 ${diagSummary.dataIssueRoots}`
                    : diagSummary.incomputableNodes > 0
                      ? `异常节点 ${diagSummary.incomputableNodes}`
                      : diagSummary.planningSkips > 0
                        ? `规划跳过 ${diagSummary.planningSkips}`
                        : "假设与质量提示"}
                </span>
              </button>
            )}

            <span className="text-2xs font-medium text-muted-foreground">对比基准</span>
            <div className="w-52">
              <Select
                items={benchmarkSelectItems}
                value={effectiveSelectValue}
                onValueChange={handleBenchmarkSelect}
              >
                <SelectTrigger size="sm" aria-label="报告内切换对比基准" className="h-7 text-2xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent align="end">
                  {benchmarkIndexOptions.map((opt) => (
                    <SelectItem key={opt.value} value={opt.value}>
                      {opt.label}
                    </SelectItem>
                  ))}
                  <SelectItem value={CUSTOM_ETF_OPTION}>自定义场内 ETF…</SelectItem>
                </SelectContent>
              </Select>
            </div>

            {effectiveSelectValue === CUSTOM_ETF_OPTION && (
              <form
                className="flex items-center gap-1.5"
                onSubmit={(e) => {
                  e.preventDefault();
                  applyCustomEtfBenchmark();
                }}
              >
                <Input
                  aria-label="报告内自定义基准 ETF 代码"
                  value={customEtfInput}
                  onChange={(e) => setCustomEtfInput(e.target.value)}
                  placeholder="如 510300"
                  className="h-7 w-28 font-mono text-xs tabular-nums"
                />
                <Button type="submit" size="sm" variant="secondary" className="h-7 px-2.5">
                  切换
                </Button>
              </form>
            )}
          </div>
        </div>
      )}

      {(summary.error || summary.status_reason || customEtfError || detailQuery.error || cancelAction.error || deleteAction.error) && (
        <div className="flex-none space-y-1.5 border-b border-border-soft bg-background px-4 py-2">
          {(summary.error || summary.status_reason) && (
            <Banner tone={summary.status === "failed" ? "fail" : "warn"} variant="inline">
              {summary.error?.message ?? summary.status_reason}
            </Banner>
          )}
          {customEtfError && (
            <Banner tone="warn" variant="inline" role="alert">
              {customEtfError}
            </Banner>
          )}
          {detailQuery.error && <ErrorBanner error={detailQuery.error} />}
          {cancelAction.error && <ErrorBanner error={cancelAction.error} />}
          {deleteAction.error && <ErrorBanner error={deleteAction.error} />}
        </div>
      )}

      {isRunning && (
        <div className="flex-none space-y-1.5 border-b border-border-soft bg-inset/45 px-4 py-2.5">
          <Progress
            value={Math.min(100, Math.max(0, (Number(summary.progress.progress) || 0) * 100))}
            max={100}
            aria-label="当前报告回测推进进度"
            className="h-2"
          />
          <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-2xs text-muted-foreground tabular-nums">
            <span>
              当前日期{" "}
              <b className="font-semibold text-foreground">
                {summary.progress.current_trading_date ?? "准备中"}
              </b>{" "}
              · 已完成 {summary.progress.completed_days} / {summary.progress.total_days} 日（
              {unsignedRatioPercent(summary.progress.progress, 2)}）
            </span>
            <span>
              轮次 {summary.progress.run_count} · 委托 {summary.progress.order_count} · 成交{" "}
              {summary.progress.fill_count}
            </span>
          </div>
        </div>
      )}

      {activeTab === "trace" ? (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <BacktestRoundTracePanel
            key={`${reportId}:${search.run ?? traceTarget?.request ?? 0}`}
            fullHeight
            detail={detail}
            sourceRun={search.run}
            initialNodeId={search.node}
            initialSymbol={search.symbol}
            target={traceTarget}
            selectedDate={selectedDate}
            onSelectDate={(next) =>
              updateSearch({ date: next ?? undefined, run: undefined }, { replace: true })
            }
          />
        </div>
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-4 sm:p-5">
            {summary.notes && activeTab === "overview" && (
              <p className="text-xs text-muted-foreground">{summary.notes}</p>
            )}

            {activeTab === "overview" && activeScope && (
              <BacktestOverviewView
                detail={detail}
                scope={activeScope}
                benchmarkLabel={benchmarkLabel}
                selectedDate={selectedDate}
                onToggleDate={(day) =>
                  updateSearch(
                    { date: day === selectedDate ? undefined : day },
                    { replace: true },
                  )
                }
                onOpenDiagnostics={() => handleTabChange("diagnostics")}
                onOpenAttribution={(range) =>
                  updateSearch({
                    tab: "analytics",
                    sub: "attribution",
                    date: undefined,
                    start: range.start_date,
                    end: range.end_date,
                  })
                }
                onOpenAnalytics={(sub) =>
                  updateSearch({ tab: "analytics", sub })
                }
                onOpenDayLedger={(date, sub) =>
                  updateSearch({
                    tab: "ledgers",
                    sub,
                    date,
                    start: undefined,
                    end: undefined,
                  })
                }
                onOpenDayTrace={(date) =>
                  updateSearch({
                    tab: "trace",
                    sub: undefined,
                    date,
                    run: undefined,
                    node: undefined,
                  })
                }
                onSelectUnit={(unitId) =>
                  updateSearch({ unit: unitId }, { replace: true })
                }
              />
            )}

            {activeTab === "analytics" && activeScope && (
              <BacktestAnalysis
                key={reportId}
                scope={activeScope}
                detail={detail}
                activeSub={activeAnalyticsSub}
                onSubChange={(sub) =>
                  updateSearch({ tab: "analytics", sub }, { replace: false })
                }
                period={attributionPeriod}
                onPeriodChange={(next) =>
                  updateSearch(
                    {
                      tab: "analytics",
                      sub: "attribution",
                      start: next?.start_date,
                      end: next?.end_date,
                    },
                    { replace: true },
                  )
                }
                selectedDate={selectedDate}
                onSelectDay={(date, tab) =>
                  updateSearch({
                    tab: "ledgers",
                    sub: tab ?? "fills",
                    date,
                    start: undefined,
                    end: undefined,
                  })
                }
                onOpenDayTrace={(date) =>
                  updateSearch({
                    tab: "trace",
                    sub: undefined,
                    date,
                    run: undefined,
                    node: undefined,
                  })
                }
                onLedger={(filter, unit) =>
                  updateSearch({
                    tab: "ledgers",
                    sub: "orders",
                    date: undefined,
                    unit: unit ?? search.unit,
                    start: filter.start_date,
                    end: filter.end_date,
                    symbol: filter.symbol,
                  })
                }
              />
            )}

            {activeTab === "ledgers" && (
              <BacktestLedgersCard
                detail={detail}
                activeTab={activeLedgerSub}
                onTabChange={(next) =>
                  updateSearch(
                    {
                      tab: "ledgers",
                      sub: next as BacktestLedgerSubTab,
                      status: next === "orders" ? search.status : undefined,
                      side: next === "orders" || next === "fills" ? search.side : undefined,
                    },
                    { replace: false },
                  )
                }
                activeUnitId={activeUnitId}
                selectedDate={selectedDate}
                filter={ledgerFilter}
                onFilterChange={(next) =>
                  updateSearch(
                    {
                      tab: "ledgers",
                      sub: activeLedgerSub,
                      start: next?.start_date,
                      end: next?.end_date,
                      symbol: next?.symbol,
                      side: next?.side,
                      status: next?.status,
                    },
                    { replace: true },
                  )
                }
                onOpenRun={handleOpenRunTrace}
                onClearDateFilter={() =>
                  updateSearch(
                    {
                      date: undefined,
                      start: undefined,
                      end: undefined,
                      symbol: undefined,
                      side: undefined,
                      status: undefined,
                    },
                    { replace: true },
                  )
                }
              />
            )}

            {activeTab === "diagnostics" && (
              <BacktestDiagnosticsView
                detail={detail}
                scope={activeScope}
                onTrace={handleOpenIssueTrace}
              />
            )}
          </div>
        </div>
      )}

      <BacktestConfigSnapshotSheet
        open={configOpen}
        onOpenChange={setConfigOpen}
        detail={detail}
      />

      <EditBacktestDialog
        report={editingOpen ? summary : null}
        onClose={() => setEditingOpen(false)}
        onSaved={() => {
          void refetchAll(detailQuery);
        }}
      />

      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        tone="danger"
        title="确认删除回测报告"
        description={
          <>
            即将永久删除回测报告「{summary.name}」及其全部资产曲线、账本流水与轮次记录。该操作不可撤销。
          </>
        }
        confirmLabel="确认删除"
        pending={deleteAction.pending}
        onConfirm={async () => {
          const res = await deleteAction.run();
          if (res) {
            toast.success("已删除回测报告", summary.name);
            void navigate({ to: "/backtests" });
          }
        }}
      />
    </div>
  );
}
