import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useMatch, useNavigate } from "@tanstack/react-router";
import { ArrowLeft, Pencil, SlidersHorizontal, Square, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { backtestReportQueryOptions } from "@/shared/api/queries";
import { api, type BacktestScopePerformance } from "@/shared/api/resources";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Input } from "@/shared/ui/input";
import { Progress } from "@/shared/ui/progress";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Skeleton } from "@/shared/ui/skeleton";
import { toast } from "@/shared/ui/toast";
import { Tip } from "@/shared/ui/tooltip";
import { useAction } from "@/shared/hooks/use-command";
import { refetchAll } from "@/shared/lib/query";
import type { BacktestReportSearch, BacktestReportTab } from "@/shared/lib/search";
import { cn } from "@/shared/lib/utils";

import {
  BacktestAttributionView,
  BacktestCapitalView,
  BacktestCalendarView,
  BacktestRiskView,
  BacktestTradesView,
} from "./analysis";
import { ComparisonPicker } from "./comparison-picker";
import { BacktestConfigSnapshotSheet } from "./config-sheet";
import type { DecisionTrace } from "./decisions";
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
  comparisonId,
  formatBenchmarkSecurity,
  getBenchmarkIndexOptions,
  resolveCustomEtfBenchmark,
  securityBenchmarkToken,
  unsignedRatioPercent,
} from "./helpers";
import { BacktestLedgersCard, type CoreBacktestLedgerTab, type LedgerFilter } from "./ledgers";
import { BacktestKpiGrid, BacktestOverviewView } from "./overview-view";
import { BacktestRoundTracePanel } from "./round-trace";

export { BacktestAssumptionsBanner, BacktestKpiGrid };

interface ReportSectionTab {
  id: BacktestReportTab;
  label: string;
  count?: number;
}

/** 顶部一级视图；账本和排查类视图在一级视图下再分二级。 */
interface ReportSection {
  id: string;
  label: string;
  tabs: ReportSectionTab[];
  attention?: { count: number; critical: boolean };
}

export interface BacktestReportDetailViewProps {
  reportId: string;
}

export function BacktestReportDetailView({ reportId }: BacktestReportDetailViewProps) {
  const navigate = useNavigate({ from: "/backtests/$reportId" });
  const match = useMatch({ from: "/backtests/$reportId", shouldThrow: false });
  const search: BacktestReportSearch = match?.search ?? {};

  const activeTab: BacktestReportTab = search.tab ?? "overview";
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

  const scopeSelectItems = useMemo(() => {
    const map: Record<string, string> = {};
    if (!detail) return map;
    map.portfolio = `组合汇总（${detail.units.length} 单元）`;
    for (const u of detail.units) {
      map[u.scope_id] = u.name;
    }
    return map;
  }, [detail]);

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
        <div className="flex h-11 flex-none items-center gap-3 border-b border-border-soft px-4">
          <Skeleton className="h-5 w-16" />
          <Skeleton className="h-5 w-52" />
        </div>
        <div className="flex min-h-0 flex-1">
          <div className="flex flex-1 flex-col gap-3 p-4">
            <Skeleton className="h-24 w-full rounded-xl" />
            <Skeleton className="flex-1 rounded-xl" />
          </div>
        </div>
      </div>
    );
  }

  if (detailQuery.error && !detail) {
    return (
      <div className="flex h-full min-h-0 flex-col bg-background">
        <header className="flex h-11 flex-none items-center gap-2 border-b border-border-soft px-4">
          <Link
            to="/backtests"
            className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-xs font-medium text-muted-foreground hover:bg-accent hover:text-foreground"
          >
            <ArrowLeft className="size-3.5" />
            返回列表
          </Link>
        </header>
        <div className="p-4">
          <ErrorBanner error={detailQuery.error} />
        </div>
      </div>
    );
  }

  if (!detail) return null;

  const { summary, ledger_totals: totals } = detail;
  const statusMeta = TASK_STATUS_META[summary.status];
  const isRunning = summary.status === "running" || summary.status === "queued";
  const benchmarkLabel = formatBenchmarkSecurity(detail.benchmark_security);
  const activeUnitId =
    activeScope && activeScope.scope_id !== "portfolio" ? activeScope.scope_id : undefined;
  const diagSummary = summarizeDiagnostics(detail.assumptions);

  const sections: ReportSection[] = [
    { id: "overview", label: "概览", tabs: [{ id: "overview", label: "概览" }] },
    {
      id: "risk",
      label: "收益与风险",
      tabs: [
        { id: "risk", label: "回撤与波动" },
        { id: "calendar", label: "日历与分期" },
      ],
    },
    { id: "attribution", label: "收益归因", tabs: [{ id: "attribution", label: "收益归因" }] },
    { id: "trades", label: "交易统计", tabs: [{ id: "trades", label: "交易统计" }] },
    {
      id: "records",
      label: "交易记录",
      tabs: [
        { id: "orders", label: "委托明细", count: totals.orders },
        { id: "fills", label: "成交明细", count: totals.fills },
        { id: "positions", label: "每日持仓", count: totals.daily_positions },
        { id: "capital", label: "每日资金" },
        { id: "dividends", label: "除权派息", count: totals.dividends },
      ],
    },
    {
      id: "audit",
      label: "运行排查",
      attention:
        diagSummary.totalAttention > 0
          ? { count: diagSummary.totalAttention, critical: diagSummary.hasCritical }
          : undefined,
      tabs: [
        { id: "trace", label: "轮次追溯", count: totals.runs },
        { id: "diagnostics", label: "异常与执行" },
      ],
    },
  ];
  const activeSection =
    sections.find((section) => section.tabs.some((tab) => tab.id === activeTab)) ?? sections[0]!;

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
      run: next === "trace" ? search.run : undefined,
      node: next === "trace" ? search.node : undefined,
      status: next === "orders" ? search.status : undefined,
      side: next === "orders" || next === "fills" ? search.side : undefined,
    });
  };

  const handleOpenIssueTrace = (target: IssueTarget) => {
    setTraceTarget((prev) => ({ ...target, request: (prev?.request ?? 0) + 1 }));
    const sec = target.sample.security;
    updateSearch({
      tab: "trace",
      date: undefined,
      start: undefined,
      end: undefined,
      run: undefined,
      node: target.group.source_node_id,
      symbol: sec ? `${sec.market}${sec.code}` : undefined,
    });
  };

  const handleOpenRunTrace = (runId: string, node?: string, symbol?: string) => {
    setTraceTarget(null);
    updateSearch({
      tab: "trace",
      date: undefined,
      start: undefined,
      end: undefined,
      symbol,
      run: runId,
      node,
      side: undefined,
      status: undefined,
    });
  };

  const trace: DecisionTrace = {
    detail,
    onOpenDecision: ({ source, node_id, security }) =>
      handleOpenRunTrace(source.run_id, node_id, security ? security.market + security.code : undefined),
  };

  const isLedgerTab =
    activeTab === "orders" ||
    activeTab === "fills" ||
    activeTab === "dividends" ||
    activeTab === "positions";

  const headerActions = (
    <div className="flex flex-none items-center gap-1">
      <Button
        type="button"
        size="sm"
        variant="secondary"
        className="h-7 gap-1 px-2 text-2xs"
        onClick={() => setConfigOpen(true)}
      >
        <SlidersHorizontal className="size-3.5" />
        <span>回测配置</span>
      </Button>
      <RefreshButton
        tip="刷新报告详情"
        aria-label="刷新报告详情"
        refreshing={detailQuery.isRefetching}
        onRefresh={() => refetchAll(detailQuery)}
      />
      <Button
        type="button"
        size="icon"
        variant="ghost"
        aria-label="编辑报告信息"
        onClick={() => setEditingOpen(true)}
      >
        <Pencil className="size-3.5" />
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
          className="h-7 px-2 text-2xs text-fail-fg hover:border-fail-border hover:bg-fail-surface"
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
  );

  const scopeControls = activeScope && (
    <div className="flex flex-none flex-wrap items-center gap-1.5">
      <div className="w-auto min-w-[9rem] max-w-[12rem]">
        <Select
          items={scopeSelectItems}
          value={activeScope.scope_id}
          onValueChange={(next) => {
            if (!next) return;
            updateSearch({ unit: next === "portfolio" ? undefined : next }, { replace: true });
          }}
        >
          <SelectTrigger size="sm" aria-label="统计范围" className="h-7 text-2xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent align="end">
            <SelectItem value="portfolio">组合汇总（{detail.units.length} 单元）</SelectItem>
            {detail.units.map((u) => (
              <SelectItem key={u.scope_id} value={u.scope_id}>
                {u.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {summary.status === "completed" && detail.units.length > 1 && (
        <ComparisonPicker
          label="对比单元"
          reports={[summary]}
          initialIds={detail.units
            .map((u) => u.scope_id)
            .sort((a, b) => Number(b === activeUnitId) - Number(a === activeUnitId))
            .map((id) => comparisonId(reportId, id))}
          onCompare={(ids) => void navigate({
            to: "/backtests/compare",
            search: { ids: ids.join(","), benchmark: search.benchmark },
          })}
        />
      )}
      <div className="w-auto min-w-[9rem] max-w-[12rem]">
        <Select items={benchmarkSelectItems} value={effectiveSelectValue} onValueChange={handleBenchmarkSelect}>
          <SelectTrigger size="sm" aria-label="对比基准" className="h-7 text-2xs">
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
          className="flex items-center gap-1"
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
            className="h-7 w-24 font-mono text-xs tabular-nums"
          />
          <Button type="submit" size="sm" variant="secondary" className="h-7 px-2">
            切换
          </Button>
        </form>
      )}
    </div>
  );

  const openDayLedger = (date: string, tab: "orders" | "fills" | "positions", side?: "buy" | "sell") =>
    updateSearch({ tab, date, side, start: undefined, end: undefined, symbol: undefined, status: undefined });
  const openDayTrace = (date: string) =>
    updateSearch({ tab: "trace", date, run: undefined, node: undefined });
  const openAttribution = (range: { start_date?: string; end_date?: string }) =>
    updateSearch({ tab: "attribution", date: undefined, start: range.start_date, end: range.end_date });
  const toggleDate = (day: string) =>
    updateSearch({ date: day === selectedDate ? undefined : day }, { replace: true });

  return (
    <div className="flex h-full min-h-0 flex-col bg-background">
      <header className="flex-none border-b border-border-soft bg-background">
        <div className="flex h-11 items-center justify-between gap-3 px-3 sm:px-4">
          <div className="flex min-w-0 items-center gap-2">
            <Tip content="返回历史回测列表">
              <Link
                to="/backtests"
                className="inline-flex h-7 shrink-0 items-center gap-1 rounded-md px-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              >
                <ArrowLeft className="size-3.5" />
                <span className="hidden sm:inline">列表</span>
              </Link>
            </Tip>
            <span aria-hidden className="h-4 w-px flex-none bg-border-soft" />
            <h1 className="truncate text-[14px] font-semibold tracking-[-0.015em] text-foreground">{summary.name}</h1>
            <Badge tone={statusMeta.tone} className="shrink-0">
              {statusMeta.label}
            </Badge>
            {summary.origin === "canvas_replay" && (
              <Badge tone="mute" className="hidden shrink-0 xl:inline-flex">
                画布回放转存
              </Badge>
            )}
            <span className="hidden shrink-0 font-mono text-2xs text-muted-foreground tabular-nums xl:inline">
              {summary.start_date} ~ {summary.end_date} · {summary.trading_days_count} 个交易日
            </span>
          </div>
          {headerActions}
        </div>

        <div className="flex min-h-10 flex-wrap items-end justify-between gap-x-4 gap-y-1.5 px-3 sm:px-4">
          <nav
            aria-label="回测报告导航"
            className="-mb-px flex min-w-0 items-end gap-3 overflow-x-auto [scrollbar-width:none]"
          >
            <div className="flex items-end">
              {sections.map((section) => {
                const active = section.id === activeSection.id;
                return (
                  <button
                    key={section.id}
                    type="button"
                    aria-current={active ? "page" : undefined}
                    onClick={() => {
                      if (!active) handleTabChange(section.tabs[0]!.id);
                    }}
                    className={cn(
                      "inline-flex h-10 shrink-0 cursor-pointer items-center gap-1.5 border-b-2 px-3 text-xs whitespace-nowrap transition-colors",
                      active
                        ? "border-foreground font-medium text-foreground"
                        : "border-transparent text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {section.label}
                    {section.attention && (
                      <span
                        className={cn(
                          "inline-grid h-4 min-w-4 place-items-center rounded-full border px-1 font-mono text-[10px] leading-none font-semibold tabular-nums",
                          section.attention.critical
                            ? "border-fail-border bg-fail-surface text-fail-fg"
                            : "border-warn-border bg-warn-surface text-warn-fg",
                        )}
                      >
                        {section.attention.count > 99 ? "99+" : section.attention.count}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
            {activeSection.tabs.length > 1 && (
              <div className="mb-1.5 flex shrink-0 items-center gap-0.5 rounded-lg border border-border-soft/75 bg-inset p-0.5">
                {activeSection.tabs.map((tab) => {
                  const active = tab.id === activeTab;
                  return (
                    <button
                      key={tab.id}
                      type="button"
                      aria-current={active ? "page" : undefined}
                      onClick={() => handleTabChange(tab.id)}
                      className={cn(
                        "inline-flex h-6 cursor-pointer items-center gap-1.5 rounded-md px-2 text-2xs whitespace-nowrap transition-colors",
                        active
                          ? "bg-card font-medium text-foreground shadow-control ring-1 ring-border-soft dark:bg-accent dark:ring-border"
                          : "text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {tab.label}
                      {tab.count !== undefined && (
                        <span className="font-mono text-[10px] text-faint tabular-nums">{tab.count}</span>
                      )}
                    </button>
                  );
                })}
              </div>
            )}
          </nav>
          <div className="pb-1.5">{scopeControls}</div>
        </div>
      </header>

      {(summary.error ||
        summary.status_reason ||
        customEtfError ||
        detailQuery.error ||
        cancelAction.error ||
        deleteAction.error) && (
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
        <div className="flex-none space-y-1.5 border-b border-border-soft bg-inset/45 px-4 py-2">
          <Progress
            value={Math.min(100, Math.max(0, (Number(summary.progress.progress) || 0) * 100))}
            max={100}
            aria-label="当前报告回测推进进度"
            className="h-1.5"
          />
          <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-2xs text-muted-foreground tabular-nums">
            <span>
              当前日期{" "}
              <b className="font-semibold text-foreground">{summary.progress.current_trading_date ?? "准备中"}</b> ·
              已完成 {summary.progress.completed_days} / {summary.progress.total_days} 日（
              {unsignedRatioPercent(summary.progress.progress, 2)}）
            </span>
            <span>
              轮次 {summary.progress.run_count} · 委托 {summary.progress.order_count} · 成交{" "}
              {summary.progress.fill_count}
            </span>
          </div>
        </div>
      )}

      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background">
        {activeTab === "overview" && activeScope && (
          <BacktestOverviewView
            detail={detail}
            scope={activeScope}
            benchmarkLabel={benchmarkLabel}
            selectedDate={selectedDate}
            onToggleDate={toggleDate}
            onOpenDiagnostics={() => handleTabChange("diagnostics")}
            onOpenAttribution={openAttribution}
            onOpenRisk={handleTabChange}
            onOpenDayLedger={openDayLedger}
            onOpenDayTrace={openDayTrace}
            onSelectUnit={(unitId) => updateSearch({ unit: unitId }, { replace: true })}
          />
        )}

        {activeTab === "risk" && activeScope && (
          <BacktestRiskView
            detail={detail}
            scope={activeScope}
            selectedDate={selectedDate}
            onSelectDate={toggleDate}
            onPeriod={openAttribution}
          />
        )}

        {activeTab === "calendar" && activeScope && (
          <BacktestCalendarView
            detail={detail}
            scope={activeScope}
            selectedDate={selectedDate}
            onSelectDate={toggleDate}
            onPeriod={openAttribution}
            onOpenDayLedger={openDayLedger}
            onOpenDayTrace={openDayTrace}
          />
        )}

        {activeTab === "attribution" && activeScope && (
          <BacktestAttributionView
            detail={detail}
            scope={activeScope}
            period={attributionPeriod}
            onPeriodChange={(next) =>
              updateSearch(
                { tab: "attribution", start: next?.start_date, end: next?.end_date },
                { replace: true },
              )
            }
            onLedger={(filter, unit) =>
              updateSearch({
                tab: "orders",
                date: undefined,
                unit: unit ?? search.unit,
                start: filter.start_date,
                end: filter.end_date,
                symbol: filter.symbol,
              })
            }
          />
        )}

        {activeTab === "trades" && activeScope && (
          <BacktestTradesView
            scope={activeScope}
            selectedDate={selectedDate}
            onSelectDay={(date) => openDayLedger(date, "positions")}
            onOpenCycleFills={({ unitId, symbol, startDate, endDate }) =>
              updateSearch({
                tab: "fills",
                date: undefined,
                unit: scopeId === "portfolio" ? unitId : search.unit,
                symbol,
                start: startDate,
                end: endDate ?? detail.summary.end_date,
                side: undefined,
                status: undefined,
              })
            }
            onOpenRunTrace={handleOpenRunTrace}
          />
        )}

        {activeTab === "capital" && activeScope && (
          <BacktestCapitalView
            scope={activeScope}
            selectedDate={selectedDate}
            trace={trace}
            onSelectDay={openDayLedger}
          />
        )}

        {isLedgerTab && (
          <BacktestLedgersCard
            detail={detail}
            activeTab={activeTab as CoreBacktestLedgerTab}
            activeUnitId={activeUnitId}
            selectedDate={selectedDate}
            filter={ledgerFilter}
            onFilterChange={(next) =>
              updateSearch(
                {
                  tab: activeTab,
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

        {activeTab === "trace" && (
          <BacktestRoundTracePanel
            key={`${reportId}:${search.run ?? traceTarget?.request ?? 0}`}
            fullHeight
            detail={detail}
            sourceRun={search.run}
            initialNodeId={search.node}
            initialSymbol={search.symbol}
            target={traceTarget}
            selectedDate={selectedDate}
            onSelectDate={(next) => updateSearch({ date: next ?? undefined, run: undefined }, { replace: true })}
          />
        )}

        {activeTab === "diagnostics" && (
          <BacktestDiagnosticsView trace={trace} scope={activeScope} onTrace={handleOpenIssueTrace} />
        )}
      </div>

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
