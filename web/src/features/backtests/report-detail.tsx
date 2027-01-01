import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useMatch, useNavigate } from "@tanstack/react-router";
import {
  Activity,
  ArrowLeft,
  BarChart3,
  CalendarDays,
  FileSpreadsheet,
  GitBranch,
  Layers,
  LayoutDashboard,
  Pencil,
  PieChart,
  Receipt,
  Repeat2,
  ShieldAlert,
  SlidersHorizontal,
  Square,
  Trash2,
  TrendingDown,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { backtestReportQueryOptions } from "@/shared/api/queries";
import { api, type BacktestScopePerformance } from "@/shared/api/resources";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { CountBadge } from "@/shared/ui/count-badge";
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
  BacktestCalendarView,
  BacktestCapitalView,
  BacktestDrawdownView,
  BacktestPeriodsView,
  BacktestTradesView,
} from "./analysis";
import { BacktestConfigSnapshotSheet } from "./config-sheet";
import { type IssueTarget } from "./diagnostics";
import {
  BacktestAssumptionsBanner,
  BacktestExecutionView,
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
import { BacktestLedgersCard, type CoreBacktestLedgerTab, type LedgerFilter } from "./ledgers";
import { BacktestKpiGrid, BacktestOverviewView } from "./overview-view";
import { BacktestRoundTracePanel } from "./round-trace";

export { BacktestAssumptionsBanner, BacktestKpiGrid };

interface RailItem {
  id: BacktestReportTab;
  label: string;
  icon: LucideIcon;
  count?: number;
  attention?: { count: number; critical: boolean };
}

interface RailGroup {
  id: string;
  label?: string;
  items: RailItem[];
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
          <div className="hidden w-[188px] flex-none border-r border-border-soft bg-inset/50 p-3 lg:block">
            <Skeleton className="h-7 w-full" />
          </div>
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

  const railGroups: RailGroup[] = [
    {
      id: "summary",
      items: [{ id: "overview", label: "总览", icon: LayoutDashboard }],
    },
    {
      id: "analytics",
      label: "收益与风险",
      items: [
        { id: "periods", label: "月度与年度", icon: BarChart3 },
        { id: "drawdown", label: "回撤与波动", icon: TrendingDown },
        { id: "attribution", label: "收益归因", icon: PieChart },
        { id: "trades", label: "平仓与费用", icon: Repeat2 },
        { id: "capital", label: "仓位与现金", icon: Wallet },
        { id: "calendar", label: "盈亏日历", icon: CalendarDays },
      ],
    },
    {
      id: "ledgers",
      label: "交易账本",
      items: [
        { id: "orders", label: "委托明细", icon: Receipt, count: totals.orders },
        { id: "fills", label: "成交明细", icon: FileSpreadsheet, count: totals.fills },
        { id: "dividends", label: "除权派息", icon: Layers, count: totals.dividends },
        { id: "positions", label: "每日持仓", icon: Wallet, count: totals.daily_positions },
      ],
    },
    {
      id: "audit",
      label: "运行与排查",
      items: [
        { id: "trace", label: "轮次追溯", icon: GitBranch, count: totals.runs },
        {
          id: "diagnostics",
          label: "异常与近似",
          icon: ShieldAlert,
          attention:
            diagSummary.totalAttention > 0
              ? { count: diagSummary.totalAttention, critical: diagSummary.hasCritical }
              : undefined,
        },
        { id: "execution", label: "执行统计", icon: Activity },
      ],
    },
  ];

  const mobileTabItems: Record<string, string> = {};
  for (const g of railGroups) {
    for (const item of g.items) {
      mobileTabItems[item.id] = g.label ? `${g.label} · ${item.label}` : item.label;
    }
  }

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

  const handleOpenRunTrace = (runId: string) => {
    setTraceTarget(null);
    updateSearch({
      tab: "trace",
      date: undefined,
      start: undefined,
      end: undefined,
      symbol: undefined,
      run: runId,
      node: undefined,
    });
  };

  const isLedgerTab =
    activeTab === "orders" ||
    activeTab === "fills" ||
    activeTab === "dividends" ||
    activeTab === "positions";

  return (
    <div className="flex h-full min-h-0 flex-col bg-background">
      <header className="flex min-h-11 flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-background px-3 py-1 sm:px-4">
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
          <h1 className="truncate text-[14px] font-semibold tracking-[-0.015em] text-foreground">
            {summary.name}
          </h1>
          <Badge tone={statusMeta.tone} className="shrink-0">
            {statusMeta.label}
          </Badge>
          {summary.origin === "canvas_replay" && (
            <Badge tone="mute" className="hidden shrink-0 xl:inline-flex">
              画布回放转存
            </Badge>
          )}
          <span className="hidden shrink-0 font-mono text-2xs text-muted-foreground tabular-nums 2xl:inline">
            {summary.start_date} ~ {summary.end_date}（{summary.trading_days_count} 日）
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {activeScope && (
            <div className="w-44">
              <Select
                items={scopeSelectItems}
                value={activeScope.scope_id}
                onValueChange={(next) => {
                  if (!next) return;
                  updateSearch(
                    { unit: next === "portfolio" ? undefined : next },
                    { replace: true },
                  );
                }}
              >
                <SelectTrigger size="sm" aria-label="统计范围" className="h-7 text-2xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent align="end">
                  <SelectItem value="portfolio">
                    组合汇总（{detail.units.length} 单元）
                  </SelectItem>
                  {detail.units.map((u) => (
                    <SelectItem key={u.scope_id} value={u.scope_id}>
                      {u.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}

          {activeScope && (
            <div className="w-48">
              <Select
                items={benchmarkSelectItems}
                value={effectiveSelectValue}
                onValueChange={handleBenchmarkSelect}
              >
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
          )}

          {activeScope && effectiveSelectValue === CUSTOM_ETF_OPTION && (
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

          <span aria-hidden className="hidden h-4 w-px bg-border-soft sm:inline-block" />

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

      <div className="flex flex-none items-center gap-2 border-b border-border-soft bg-inset/60 px-3 py-1.5 lg:hidden">
        <span className="text-2xs font-medium text-muted-foreground">视图</span>
        <div className="flex-1">
          <Select
            items={mobileTabItems}
            value={activeTab}
            onValueChange={(next) => {
              if (next) handleTabChange(next as BacktestReportTab);
            }}
          >
            <SelectTrigger size="sm" aria-label="切换回测报告视图" className="h-7 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {Object.entries(mobileTabItems).map(([val, label]) => (
                <SelectItem key={val} value={val}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      <div className="flex min-h-0 flex-1 overflow-hidden">
        <nav
          aria-label="回测报告导航"
          className="hidden w-[188px] flex-none flex-col gap-3 overflow-y-auto border-r border-border-soft bg-inset/50 px-2.5 py-3 lg:flex"
        >
          {railGroups.map((group) => (
            <div key={group.id} className="space-y-0.5">
              {group.label && (
                <div className="px-2 pb-1 text-[11px] font-medium text-faint">{group.label}</div>
              )}
              {group.items.map((item) => {
                const Icon = item.icon;
                const active = item.id === activeTab;
                return (
                  <button
                    key={item.id}
                    type="button"
                    aria-current={active ? "page" : undefined}
                    onClick={() => handleTabChange(item.id)}
                    className={cn(
                      "flex h-8 w-full cursor-pointer items-center gap-2 rounded-lg px-2 text-xs transition-colors",
                      active
                        ? "bg-accent font-medium text-foreground"
                        : "text-sidebar-foreground hover:bg-overlay/[.045] hover:text-foreground",
                    )}
                  >
                    <Icon
                      className={cn(
                        "size-3.5 flex-none",
                        active ? "text-foreground" : "text-muted-foreground",
                      )}
                      strokeWidth={active ? 2 : 1.75}
                    />
                    <span className="truncate">{item.label}</span>
                    {item.attention ? (
                      <span
                        className={cn(
                          "ml-auto inline-grid h-[18px] min-w-[20px] place-items-center rounded-full border px-1 font-mono text-[10px] leading-none font-semibold tabular-nums",
                          item.attention.critical
                            ? "border-fail-border bg-fail-surface text-fail-fg"
                            : "border-warn-border bg-warn-surface text-warn-fg",
                        )}
                      >
                        {item.attention.count > 99 ? "99+" : item.attention.count}
                      </span>
                    ) : item.count !== undefined ? (
                      <CountBadge value={item.count} className="ml-auto" />
                    ) : null}
                  </button>
                );
              })}
            </div>
          ))}
        </nav>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background">
          {activeTab === "overview" && activeScope && (
            <BacktestOverviewView
              detail={detail}
              scope={activeScope}
              benchmarkLabel={benchmarkLabel}
              selectedDate={selectedDate}
              onToggleDate={(day) =>
                updateSearch({ date: day === selectedDate ? undefined : day }, { replace: true })
              }
              onOpenDiagnostics={() => handleTabChange("diagnostics")}
              onOpenAttribution={(range) =>
                updateSearch({
                  tab: "attribution",
                  date: undefined,
                  start: range.start_date,
                  end: range.end_date,
                })
              }
              onOpenPeriods={() => handleTabChange("periods")}
              onOpenDrawdown={() => handleTabChange("drawdown")}
              onOpenDayLedger={(date, tab) =>
                updateSearch({
                  tab,
                  date,
                  start: undefined,
                  end: undefined,
                })
              }
              onOpenDayTrace={(date) =>
                updateSearch({
                  tab: "trace",
                  date,
                  run: undefined,
                  node: undefined,
                })
              }
              onSelectUnit={(unitId) => updateSearch({ unit: unitId }, { replace: true })}
            />
          )}

          {activeTab === "periods" && activeScope && (
            <BacktestPeriodsView
              detail={detail}
              scope={activeScope}
              onPeriod={(range) =>
                updateSearch({
                  tab: "attribution",
                  start: range.start_date,
                  end: range.end_date,
                })
              }
            />
          )}

          {activeTab === "drawdown" && activeScope && (
            <BacktestDrawdownView
              detail={detail}
              scope={activeScope}
              onPeriod={(range) =>
                updateSearch({
                  tab: "attribution",
                  start: range.start_date,
                  end: range.end_date,
                })
              }
            />
          )}

          {activeTab === "attribution" && activeScope && (
            <BacktestAttributionView
              detail={detail}
              scope={activeScope}
              period={attributionPeriod}
              onPeriodChange={(next) =>
                updateSearch(
                  {
                    tab: "attribution",
                    start: next?.start_date,
                    end: next?.end_date,
                  },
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

          {activeTab === "trades" && activeScope && <BacktestTradesView scope={activeScope} />}

          {activeTab === "capital" && activeScope && (
            <BacktestCapitalView
              scope={activeScope}
              selectedDate={selectedDate}
              onSelectDay={(date, tab) =>
                updateSearch({
                  tab,
                  date,
                  start: undefined,
                  end: undefined,
                })
              }
            />
          )}

          {activeTab === "calendar" && activeScope && (
            <BacktestCalendarView
              scope={activeScope}
              selectedDate={selectedDate}
              onSelectDate={(day) =>
                updateSearch({ date: day === selectedDate ? undefined : day }, { replace: true })
              }
              onOpenDayLedger={(date, tab) =>
                updateSearch({
                  tab,
                  date,
                  start: undefined,
                  end: undefined,
                })
              }
              onOpenDayTrace={(date) =>
                updateSearch({
                  tab: "trace",
                  date,
                  run: undefined,
                  node: undefined,
                })
              }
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
              onSelectDate={(next) =>
                updateSearch({ date: next ?? undefined, run: undefined }, { replace: true })
              }
            />
          )}

          {activeTab === "diagnostics" && detail.assumptions && (
            <BacktestAssumptionsBanner
              assumptions={detail.assumptions}
              onTrace={handleOpenIssueTrace}
            />
          )}

          {activeTab === "execution" && (
            <BacktestExecutionView detail={detail} scope={activeScope} />
          )}
        </div>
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
