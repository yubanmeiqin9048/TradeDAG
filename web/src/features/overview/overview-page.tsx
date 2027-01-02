import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, linkOptions, useSearch } from "@tanstack/react-router";
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  BarChart3,
  Briefcase,
  ChevronDown,
  ChevronUp,
  Clock,
  Download,
  Filter,
  GitBranch,
  Layers,
  Receipt,
  Search,
  Send,
  TrendingUp,
  Workflow as WorkflowIcon,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { OVERVIEW_DETAIL_TOPICS, OVERVIEW_TOPICS, queryKeys } from "@/shared/api/queries";
import {
  api,
  type AttributionSortKey,
  type BuySortKey,
  type BuyStatusFilter,
  type ClosedSortKey,
  type OverviewAttributionDimension,
  type OverviewAttributionRow,
  type OverviewBuyPerformance,
  type OverviewClosedTrade,
  type OverviewCounts,
  type OverviewOpenPosition,
  type OverviewRange,
  type Page,
  type PositionSortKey,
} from "@/shared/api/resources";
import {
  CalendarHeatmapPanel,
  DistributionPanel,
  ExecutionFunnelPanel,
  OrderStatsPanel,
} from "@/shared/components/analytics-panels";
import { EnvironmentFilterControl } from "@/shared/components/environment-filter";
import { EnvironmentDot, EnvironmentPill } from "@/shared/components/environment-pill";
import { PnlChart } from "@/shared/components/pnl-chart";
import { PeekLink } from "@/shared/components/quick-peek";
import { SecurityLabel } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button, ButtonLink } from "@/shared/ui/button";
import { Card } from "@/shared/ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/shared/ui/collapsible";
import { CountBadge } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { DataTable, DataTableBody, DataTableHead, DataTableHeader, nextSortState, SortableHead, type SortOrder } from "@/shared/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/shared/ui/tabs";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { HelpTip, Tip } from "@/shared/ui/tooltip";
import { useEnvironmentFilter } from "@/shared/hooks/use-environment-filter";
import { isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/shared/lib/decimal";
import {
  decimal,
  formatPrice,
  maxDrawdownPercent,
  ratioToPercentString,
  shares,
  shortId,
  signedRatioPercent,
  unsignedRatioPercent,
  yuan,
} from "@/shared/lib/format";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { useOrigin } from "@/shared/lib/return-link";
import { cn } from "@/shared/lib/utils";

const ANALYTICS_COLLAPSED_KEY = "workbench.overview.analytics.collapsed";

function readStoredAnalyticsOpen(): boolean {
  try {
    return localStorage.getItem(ANALYTICS_COLLAPSED_KEY) !== "1";
  } catch {
    return true;
  }
}

const RANGE_OPTIONS: { value: OverviewRange; label: string }[] = [
  { value: "7d", label: "近 7 天" },
  { value: "30d", label: "近 30 天" },
  { value: "90d", label: "近 90 天" },
  { value: "all", label: "全部" },
];

type ChartViewMode = "cumulative" | "daily" | "drawdown" | "distributions" | "calendar";
type DetailTab = "positions" | "buys" | "closed" | "attribution" | "funnel";
type DetailPollResult =
  | { tab: "positions"; page: Page<OverviewOpenPosition> }
  | { tab: "buys"; page: Page<OverviewBuyPerformance> }
  | { tab: "closed"; page: Page<OverviewClosedTrade> }
  | { tab: "attribution"; page: Page<OverviewAttributionRow> }
  | { tab: "funnel"; page: null };

const ATTRIBUTION_DIMENSIONS: { value: OverviewAttributionDimension; label: string }[] = [
  { value: "unit", label: "交易单元" },
  { value: "workflow", label: "工作流" },
  { value: "node", label: "交易节点" },
  { value: "security", label: "证券标的" },
  { value: "board", label: "市场板块" },
];

function pulseLinks(from: string, counts?: OverviewCounts) {
  const orderAnomalies = (counts?.unknown_orders ?? 0) + (counts?.evidence_orders ?? 0);
  const runAnomalies = (counts?.failed_runs ?? 0) + (counts?.timed_out_runs ?? 0);
  const anomalyLink =
    orderAnomalies === 0 && runAnomalies > 0
      ? linkOptions({ to: "/workflows", search: { from } })
      : (counts?.unknown_orders ?? 0) === 0 && (counts?.evidence_orders ?? 0) > 0
        ? linkOptions({ to: "/execution", search: { filter: "needs_evidence", from } })
        : linkOptions({ to: "/execution", search: { filter: "open", from } });
  return [
    linkOptions({ to: "/workflows", search: { status: "running", from } }),
    linkOptions({ to: "/plans", search: { filter: "pending", from } }),
    linkOptions({ to: "/execution", search: { filter: "open", from } }),
    anomalyLink,
  ] as const;
}

function pnlToneClass(value: string | null | undefined): string {
  if (!value || !isNonZeroDecimal(value)) return "text-muted-foreground";
  return isPositiveDecimal(value) ? "text-gain-fg" : "text-loss-fg";
}

function signedPct(value: string): string {
  return signedRatioPercent(value, 2);
}

function pctToneClass(value: string | null | undefined): string {
  if (!value) return "text-muted-foreground";
  const formatted = signedRatioPercent(value, 2);
  if (formatted.startsWith("+")) return "text-gain-fg";
  if (formatted.startsWith("-")) return "text-loss-fg";
  return "text-muted-foreground";
}

function buyStatusBadge(status: OverviewBuyPerformance["status"]): { label: string; tone: "live" | "ok" | "mute" } {
  if (status === "open") return { label: "持仓中", tone: "live" };
  if (status === "partial") return { label: "部分卖出", tone: "ok" };
  return { label: "已清仓", tone: "mute" };
}

function formatHoldingLabel(tradingDays: number | null | undefined, calendarDays: number | null | undefined): string {
  if (tradingDays != null) return `${tradingDays} 交易日`;
  if (calendarDays != null) return `${calendarDays} 天`;
  return "—";
}

function csvCell(val: string | number | null | undefined): string {
  const raw = val == null ? "" : String(val);
  if (/[",\r\n]/.test(raw)) return `"${raw.replace(/"/g, '""')}"`;
  return raw;
}

function downloadCsv(filename: string, headers: string[], rows: (string | number | null | undefined)[][]) {
  const lines = [headers.map(csvCell).join(","), ...rows.map((r) => r.map(csvCell).join(","))];
  const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}

export function OverviewPage() {
  const query = useSearch({ from: "/" });
  const { filter, environment, setFilter } = useEnvironmentFilter(query.env);
  const from = useOrigin();

  const [range, setRange] = useState<OverviewRange>("7d");
  const [unitId, setUnitId] = useState<string | null>(null);
  const [workflowId, setWorkflowId] = useState<string | null>(null);
  const [tradingDate, setTradingDate] = useState<string | null>(null);

  const [chartView, setChartView] = useState<ChartViewMode>("cumulative");
  const [analyticsOpen, setAnalyticsOpen] = useState<boolean>(readStoredAnalyticsOpen);
  const [detailTab, setDetailTab] = useState<DetailTab>("buys");

  const handleAnalyticsOpenChange = (open: boolean) => {
    setAnalyticsOpen(open);
    try {
      localStorage.setItem(ANALYTICS_COLLAPSED_KEY, open ? "0" : "1");
    } catch {
    }
  };

  const [posSort, setPosSort] = useState<PositionSortKey>("market_value");
  const [posOrder, setPosOrder] = useState<SortOrder>("desc");
  const [buyStatus, setBuyStatus] = useState<BuyStatusFilter>("all");
  const [buySort, setBuySort] = useState<BuySortKey>("date");
  const [buyOrder, setBuyOrder] = useState<SortOrder>("desc");
  const [closedSort, setClosedSort] = useState<ClosedSortKey>("date");
  const [closedOrder, setClosedOrder] = useState<SortOrder>("desc");
  const [attrDimension, setAttrDimension] = useState<OverviewAttributionDimension>("unit");
  const [attrSort, setAttrSort] = useState<AttributionSortKey>("total_pnl");
  const [attrOrder, setAttrOrder] = useState<SortOrder>("desc");

  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const { page, pageSize, offset, setPage, setPageSize } = usePagination({
    initialPageSize: 20,
    resetDeps: [
      environment,
      range,
      unitId,
      workflowId,
      tradingDate,
      detailTab,
      posSort,
      posOrder,
      buyStatus,
      buySort,
      buyOrder,
      closedSort,
      closedOrder,
      attrDimension,
      attrSort,
      attrOrder,
      search,
    ],
  });

  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(searchInput.trim()), 200);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    setUnitId(null);
  }, [environment]);

  const overviewParams = {
    ...(environment ? { environment } : {}),
    range,
    ...(unitId ? { unit_id: unitId } : {}),
    ...(workflowId ? { workflow_id: workflowId } : {}),
    ...(tradingDate ? { trading_date: tradingDate } : {}),
  };
  const overview = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.overview.summary(overviewParams),
      queryFn: (signal) => api.overview(overviewParams, signal),
      topics: OVERVIEW_TOPICS,
    }),
    placeholderData: keepPreviousData,
  });

  const detailParams = {
    detailTab,
    environment,
    range,
    unitId,
    workflowId,
    tradingDate,
    posSort,
    posOrder,
    buyStatus,
    buySort,
    buyOrder,
    closedSort,
    closedOrder,
    attrDimension,
    attrSort,
    attrOrder,
    search,
    offset,
    pageSize,
  };
  const detail = useQuery({
    ...workbenchQueryOptions<DetailPollResult>({
      queryKey: queryKeys.overview.detail(detailParams),
      queryFn: async (signal) => {
        const baseScope = {
          ...(environment ? { environment } : {}),
          ...(unitId ? { unit_id: unitId } : {}),
          ...(workflowId ? { workflow_id: workflowId } : {}),
          ...(search ? { search } : {}),
          offset,
          limit: pageSize,
        };
        if (detailTab === "positions") {
          return {
            tab: "positions",
            page: await api.overviewPositions({ ...baseScope, sort: posSort, order: posOrder }, signal),
          };
        }
        if (detailTab === "buys") {
          return {
            tab: "buys",
            page: await api.overviewBuys(
              {
                ...baseScope,
                range,
                ...(tradingDate ? { trading_date: tradingDate } : {}),
                status: buyStatus,
                sort: buySort,
                order: buyOrder,
              },
              signal,
            ),
          };
        }
        if (detailTab === "closed") {
          return {
            tab: "closed",
            page: await api.overviewClosedTrades(
              {
                ...baseScope,
                range,
                ...(tradingDate ? { trading_date: tradingDate } : {}),
                sort: closedSort,
                order: closedOrder,
              },
              signal,
            ),
          };
        }
        return {
          tab: "attribution",
          page: await api.overviewAttributions(
            {
              ...baseScope,
              dimension: attrDimension,
              range,
              ...(tradingDate ? { trading_date: tradingDate } : {}),
              sort: attrSort,
              order: attrOrder,
            },
            signal,
          ),
        };
      },
      topics: OVERVIEW_DETAIL_TOPICS,
      enabled: detailTab !== "funnel",
    }),
    placeholderData: keepPreviousData,
  });

  const data = overview.data;
  const counts = data?.counts;
  const [running, pending, openOrders, attention] = pulseLinks(from, counts);
  const summary = data?.summary;
  const curve = data?.equity_curve ?? [];
  const distributions = data?.distributions;
  const funnel = data?.execution_funnel;
  const totals = data?.detail_totals;
  const filterOptions = data?.filters;
  const initialLoading = overview.isPending && !data;

  const unitItems = useMemo(
    () => [
      { value: null, label: "全部单元" },
      ...(filterOptions?.units.map((u) => ({ value: u.id, label: u.name })) ?? []),
    ],
    [filterOptions?.units],
  );
  const wfItems = useMemo(
    () => [
      { value: null, label: "全部工作流" },
      ...(filterOptions?.workflows.map((w) => ({ value: w.id, label: w.name })) ?? []),
    ],
    [filterOptions?.workflows],
  );

  const winRatio =
    summary && summary.sell_count > 0 ? Math.round((summary.win_count / summary.sell_count) * 100) : 0;
  const lossRatio =
    summary && summary.sell_count > 0 ? Math.round((summary.loss_count / summary.sell_count) * 100) : 0;
  const posRatioBar =
    summary?.position_ratio != null ? Math.min(100, Math.max(0, Math.round(Number(summary.position_ratio) * 100))) : 0;

  const toggleDateFilter = (day: string) => {
    setTradingDate((prev) => (prev === day ? null : day));
  };

  const matchedDetail = detail.data?.tab === detailTab ? detail.data : null;
  const detailPage = matchedDetail && matchedDetail.tab !== "funnel" ? matchedDetail.page : null;
  const detailItems = detailPage?.items ?? [];
  const detailTotal = detailPage?.total ?? 0;

  const handleExportCsv = () => {
    if (!matchedDetail || matchedDetail.tab === "funnel" || !matchedDetail.page.items.length) return;
    if (matchedDetail.tab === "positions") {
      const list = matchedDetail.page.items;
      downloadCsv(
        "tradedag-positions.csv",
        ["证券代码", "证券名称", "板块", "交易单元", "环境", "持仓股数", "可卖股数", "含费成本价", "现价", "今日涨跌%", "市值", "占比%", "今日盈亏", "浮盈亏", "浮盈%", "持有交易日"],
        list.map((p) => [
          `${p.security.market}${p.security.code}`,
          p.security.name ?? "",
          p.board,
          p.unit_name,
          p.environment,
          p.shares,
          p.sellable_shares,
          p.cost_price,
          p.last_price,
          ratioToPercentString(p.change_rate),
          p.market_value,
          ratioToPercentString(p.position_weight),
          p.today_pnl,
          p.unrealized_pnl,
          ratioToPercentString(p.unrealized_return),
          p.holding_trading_days ?? p.holding_days,
        ]),
      );
      return;
    }
    if (matchedDetail.tab === "buys") {
      const list = matchedDetail.page.items;
      downloadCsv(
        "tradedag-buys.csv",
        ["买入日期", "证券代码", "证券名称", "板块", "交易单元", "来源工作流", "状态", "买均价", "股数", "含费成本", "已实现", "浮盈亏", "总收益", "收益率%", "持有交易日"],
        list.map((b) => [
          b.bought_date,
          `${b.security.market}${b.security.code}`,
          b.security.name ?? "",
          b.board,
          b.unit_name,
          b.workflow_name ?? "",
          b.status,
          b.avg_buy_price,
          b.bought_shares,
          b.bought_cost,
          b.realized_pnl,
          b.unrealized_pnl,
          b.total_pnl,
          ratioToPercentString(b.return_rate),
          b.holding_trading_days ?? b.holding_days,
        ]),
      );
      return;
    }
    if (matchedDetail.tab === "closed") {
      const list = matchedDetail.page.items;
      downloadCsv(
        "tradedag-closed-trades.csv",
        ["卖出日期", "买入日期", "证券代码", "证券名称", "板块", "交易单元", "买入工作流", "卖出工作流", "卖出节点", "股数", "成本", "净卖额", "卖费", "净收益", "收益率%", "持有交易日"],
        list.map((t) => [
          t.trading_date,
          t.buy_date ?? "",
          `${t.security.market}${t.security.code}`,
          t.security.name ?? "",
          t.board,
          t.unit_name,
          t.buy_workflow_name ?? "",
          t.sell_workflow_name ?? "",
          t.sell_node_name ?? "",
          t.shares,
          t.cost,
          t.proceeds,
          t.fee,
          t.realized_pnl,
          ratioToPercentString(t.return_rate),
          t.holding_trading_days ?? t.holding_days,
        ]),
      );
      return;
    }
    if (matchedDetail.tab === "attribution") {
      const list = matchedDetail.page.items;
      downloadCsv(
        `tradedag-attribution-${attrDimension}.csv`,
        ["维度", "名称", "说明", "买入笔数", "平仓笔数", "胜率%", "利润因子", "均收益率%", "成交额", "费用", "已实现", "浮盈", "总收益"],
        list.map((a) => [
          a.dimension,
          a.label,
          a.sublabel ?? "",
          a.buy_count,
          a.sell_count,
          ratioToPercentString(a.win_rate),
          a.profit_factor,
          ratioToPercentString(a.avg_return),
          a.turnover,
          a.total_fees,
          a.realized_pnl,
          a.unrealized_pnl,
          a.total_pnl,
        ]),
      );
    }
  };

  const chartTitle =
    chartView === "cumulative"
      ? "累计已实现收益曲线"
      : chartView === "daily"
        ? "每日已实现盈亏分布"
        : chartView === "drawdown"
          ? "累计收益水下回撤"
          : chartView === "distributions"
            ? "多维行为与周期分布"
            : "交易日盈亏热力日历";

  const chartHint =
    chartView === "distributions"
      ? "按收益率区间、持有交易日、买入时段、星期与自然月剖析交易结构"
      : chartView === "calendar"
        ? "按交易日着色展示已实现盈亏，点击日期格可下钻查看当日明细"
        : "按平仓卖出交易日汇总已实现净收益（已扣买卖费用、排除资金调整；点击日期可下钻）";

  const attrCountForTab =
    totals == null
      ? undefined
      : attrDimension === "unit"
        ? totals.units
        : attrDimension === "workflow"
          ? totals.workflows
          : attrDimension === "node"
            ? totals.nodes
            : attrDimension === "security"
              ? totals.securities
              : totals.boards;

  const tableContainerClass = cn(
    "min-h-[280px] max-h-[min(520px,62vh)] flex-1 overflow-auto",
    analyticsOpen
      ? "[@media(min-height:800px)]:@[1020px]:min-h-0 [@media(min-height:800px)]:@[1020px]:max-h-none"
      : "[@media(min-height:600px)]:@[820px]:min-h-0 [@media(min-height:600px)]:@[820px]:max-h-none",
  );

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden">
      <section
        aria-label="分析筛选与运行脉搏"
        className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-background px-3 py-2 sm:px-5"
      >
        <div className="flex flex-wrap items-center gap-2">
          <EnvironmentFilterControl value={filter} onChange={setFilter} size="compact" />
          <ToggleGroup
            value={[range]}
            onValueChange={(next) => {
              const picked = next[0] as OverviewRange | undefined;
              if (picked) {
                setRange(picked);
                setTradingDate(null);
              }
            }}
            aria-label="统计时间范围"
          >
            {RANGE_OPTIONS.map((opt) => (
              <ToggleGroupItem key={opt.value} value={opt.value} className="h-7 px-2.5 text-xs">
                {opt.label}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>

          {filterOptions && filterOptions.units.length > 0 && (
            <Select
              value={unitId}
              items={unitItems}
              onValueChange={(next) => setUnitId(next ?? null)}
            >
              <SelectTrigger
                size="sm"
                aria-label="按交易单元筛选"
                className={cn(
                  "h-7 w-auto min-w-[110px] max-w-[168px]",
                  unitId && "border-ring/50 bg-inset font-medium",
                )}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent align="start" className="min-w-[180px] max-w-[260px]">
                <SelectItem value={null}>全部单元</SelectItem>
                {filterOptions.units.map((u) => (
                  <SelectItem key={u.id} value={u.id}>
                    <span className="flex min-w-0 items-center gap-1.5">
                      {u.environment && <EnvironmentDot environment={u.environment} />}
                      <span className="truncate">{u.name}</span>
                    </span>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}

          {filterOptions && filterOptions.workflows.length > 0 && (
            <Select
              value={workflowId}
              items={wfItems}
              onValueChange={(next) => setWorkflowId(next ?? null)}
            >
              <SelectTrigger
                size="sm"
                aria-label="按工作流筛选"
                className={cn(
                  "h-7 w-auto min-w-[110px] max-w-[168px]",
                  workflowId && "border-ring/50 bg-inset font-medium",
                )}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent align="start" className="min-w-[180px] max-w-[260px]">
                <SelectItem value={null}>全部工作流</SelectItem>
                {filterOptions.workflows.map((w) => (
                  <SelectItem key={w.id} value={w.id}>
                    {w.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}

          {tradingDate && (
            <button
              type="button"
              onClick={() => setTradingDate(null)}
              className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-md border border-ring/40 bg-inset px-2 font-mono text-2xs font-medium text-foreground transition-colors hover:bg-accent"
            >
              <Filter className="size-3 text-info-fg" />
              <span>日期 {tradingDate}</span>
              <X className="size-3 text-faint" />
            </button>
          )}
        </div>

        <nav aria-label="运行脉搏快捷入口" className="flex flex-wrap items-center gap-1.5">
          <PulsePill target={running} icon={WorkflowIcon} label="运行工作流" count={counts?.running_workflows} />
          <PulsePill
            target={pending}
            icon={Clock}
            label="待确认"
            count={counts?.pending_plans}
            tone={counts && counts.pending_plans > 0 ? "warn" : undefined}
          />
          <PulsePill target={openOrders} icon={Send} label="在途委托" count={counts?.open_orders} />
          <PulsePill
            target={attention}
            icon={AlertTriangle}
            label="异常"
            count={counts?.anomalies}
            tone={counts && counts.anomalies > 0 ? "warn" : undefined}
          />
          <RefreshButton
            tip="刷新分析看板"
            aria-label="刷新分析看板"
            refreshing={overview.isRefetching || detail.isRefetching}
            onRefresh={() => refetchAll(overview, detailTab !== "funnel" && detail)}
          />
        </nav>
      </section>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div
          className={cn(
            "flex min-h-full flex-col gap-2.5 px-3 py-2.5 sm:px-5 sm:py-3",
            analyticsOpen
              ? "[@media(min-height:800px)]:@[1020px]:h-full"
              : "[@media(min-height:600px)]:@[820px]:h-full",
          )}
        >
          {overview.error && <ErrorBanner error={overview.error} className="flex-none" />}
          {detail.error && <ErrorBanner error={detail.error} className="flex-none" />}

          <section aria-label="核心交易绩效" className="flex-none">
            <Card className="overflow-hidden">
              {initialLoading ? (
                <div className="grid grid-cols-2 gap-px bg-border-soft @[560px]:grid-cols-3 @[1020px]:grid-cols-6">
                  {Array.from({ length: 6 }, (_, idx) => (
                    <div key={idx} className="space-y-1.5 bg-card px-3.5 py-2.5 2xl:px-4">
                      <Skeleton className="h-3.5 w-20" />
                      <Skeleton className="h-6 w-24" />
                      <div className="space-y-1 pt-1.5">
                        <Skeleton className="h-3 w-full" />
                        <Skeleton className="h-3 w-full" />
                      </div>
                    </div>
                  ))}
                </div>
              ) : summary ? (
                <div className="grid grid-cols-2 gap-px bg-border-soft @[560px]:grid-cols-3 @[1020px]:grid-cols-6">
                  <div className="flex min-w-0 flex-col bg-card px-3.5 py-2.5 2xl:px-4">
                    <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                      <span>综合净收益</span>
                      {summary.total_pnl == null ? (
                        <Badge tone="warn">浮盈未知</Badge>
                      ) : summary.total_return ? (
                        <span className={cn("font-mono text-2xs tabular-nums", pnlToneClass(summary.total_return))}>
                          {signedPct(summary.total_return)}
                        </span>
                      ) : null}
                    </div>
                    <div className="mt-1 flex items-baseline gap-1">
                      <span
                        className={cn(
                          "font-mono text-lg leading-none font-semibold tracking-tight tabular-nums",
                          summary.total_pnl != null ? pnlToneClass(summary.total_pnl) : pnlToneClass(summary.realized_pnl),
                        )}
                      >
                        {summary.total_pnl != null ? signedYuan(summary.total_pnl) : signedYuan(summary.realized_pnl)}
                      </span>
                      <span className="text-2xs text-faint">元</span>
                    </div>
                    <KpiSubRows
                      rows={[
                        { label: "已实现", value: signedYuan(summary.realized_pnl) },
                        {
                          label: "浮盈",
                          value: summary.unrealized_pnl != null ? signedYuan(summary.unrealized_pnl) : "未知",
                        },
                      ]}
                    />
                  </div>

                  <div className="flex min-w-0 flex-col bg-card px-3.5 py-2.5 2xl:px-4">
                    <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                      <Tip content="今日盈亏 = 今日平仓已实现 + 昨仓按昨收计算的当日涨跌 + 今买按含费成本计算的当日浮盈">
                        <span>今日盈亏</span>
                      </Tip>
                      {summary.today_pnl == null && (
                        <Tip content={summary.today_pnl_reason ?? "部分持仓缺少有效现价或昨收"}>
                          <Badge tone="warn">未知</Badge>
                        </Tip>
                      )}
                    </div>
                    <div className="mt-1 flex items-baseline gap-1">
                      <span
                        className={cn(
                          "font-mono text-lg leading-none font-semibold tracking-tight tabular-nums",
                          summary.today_pnl != null ? pnlToneClass(summary.today_pnl) : "text-faint",
                        )}
                      >
                        {summary.today_pnl != null ? signedYuan(summary.today_pnl) : "—"}
                      </span>
                      {summary.today_pnl != null && <span className="text-2xs text-faint">元</span>}
                    </div>
                    <KpiSubRows
                      rows={[
                        { label: "今平", value: signedYuan(summary.today_realized_pnl) },
                        {
                          label: "持仓",
                          value: summary.today_holding_pnl != null ? signedYuan(summary.today_holding_pnl) : "未知",
                        },
                      ]}
                    />
                  </div>

                  <div className="flex min-w-0 flex-col bg-card px-3.5 py-2.5 2xl:px-4">
                    <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                      <span>仓位与资产</span>
                      {summary.mixed_environments ? (
                        <Tip content="当前筛选同时包含实盘与模拟活跃单元；切换单一环境查看独立资金">
                          <span className="font-mono text-2xs text-faint">双环境</span>
                        </Tip>
                      ) : (
                        <span className="font-mono text-2xs text-faint tabular-nums">
                          名额 {summary.occupied_holding_quota}/{summary.max_holding_quota}
                        </span>
                      )}
                    </div>
                    <div className="mt-1 flex items-baseline gap-1">
                      <span className="font-mono text-lg leading-none font-semibold tracking-tight text-foreground tabular-nums">
                        {summary.position_ratio != null ? unsignedRatioPercent(summary.position_ratio) : "—"}
                      </span>
                      <span className="text-2xs text-faint">仓位</span>
                    </div>
                    <div className="mt-1.5 h-1 w-full overflow-hidden rounded-full bg-muted">
                      <div className="h-full rounded-full bg-info/80" style={{ width: `${posRatioBar}%` }} />
                    </div>
                    <KpiSubRows
                      className="pt-1.5"
                      rows={[
                        {
                          label: "资产",
                          value: summary.total_equity != null ? yuan(summary.total_equity) : "未知",
                        },
                        { label: "现金", value: yuan(summary.total_cash) },
                      ]}
                    />
                  </div>

                  <div className="flex min-w-0 flex-col bg-card px-3.5 py-2.5 2xl:px-4">
                    <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                      <span className="inline-flex items-center gap-1">
                        逐笔平仓胜率
                        <HelpTip
                          label="逐笔统计口径"
                          content="每笔卖出成交分别计算扣费后的已实现盈亏。胜率为盈利平仓笔数除以全部平仓笔数，持平计入分母。"
                        />
                      </span>
                      {summary.sell_count > 0 && (
                        <span className="font-mono text-2xs text-faint tabular-nums">{summary.sell_count} 笔平仓</span>
                      )}
                    </div>
                    <div className="mt-1 flex items-baseline gap-1">
                      <span className="font-mono text-lg leading-none font-semibold tracking-tight text-foreground tabular-nums">
                        {summary.trade_win_rate != null ? unsignedRatioPercent(summary.trade_win_rate) : "—"}
                      </span>
                    </div>
                    <div className="mt-1.5 flex h-1 w-full overflow-hidden rounded-full bg-muted">
                      {summary.sell_count > 0 && winRatio > 0 && (
                        <span className="bg-gain" style={{ width: `${winRatio}%` }} />
                      )}
                      {summary.sell_count > 0 && lossRatio > 0 && (
                        <span className="bg-loss" style={{ width: `${lossRatio}%` }} />
                      )}
                    </div>
                    <KpiSubRows
                      className="pt-1.5"
                      rows={[
                        {
                          label: "盈 / 亏",
                          value: summary.sell_count > 0 ? `${summary.win_count} / ${summary.loss_count}` : "—",
                        },
                        {
                          label: "当前连势",
                          value:
                            summary.sell_count === 0
                              ? "—"
                              : summary.current_streak > 0
                                ? `${summary.current_streak} 连盈`
                                : summary.current_streak < 0
                                  ? `${Math.abs(summary.current_streak)} 连亏`
                                  : "—",
                        },
                      ]}
                    />
                  </div>

                  <div className="flex min-w-0 flex-col bg-card px-3.5 py-2.5 2xl:px-4">
                    <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                      <span>笔均已实现盈亏</span>
                      <span className="font-mono text-2xs text-faint tabular-nums">{summary.sell_count} 笔</span>
                    </div>
                    <div className="mt-1 flex items-baseline gap-1">
                      <span
                        className={cn(
                          "font-mono text-lg leading-none font-semibold tracking-tight tabular-nums",
                          summary.avg_trade_pnl != null ? pnlToneClass(summary.avg_trade_pnl) : "text-faint",
                        )}
                      >
                        {summary.avg_trade_pnl != null ? signedYuan(summary.avg_trade_pnl) : "—"}
                      </span>
                      {summary.avg_trade_pnl != null && <span className="text-2xs text-faint">元</span>}
                    </div>
                    <KpiSubRows
                      rows={
                        summary.avg_trade_return != null
                          ? [
                              { label: "均收益率", value: signedPct(summary.avg_trade_return) },
                              { label: "买 / 平", value: `${summary.buy_count} / ${summary.sell_count}` },
                            ]
                          : [
                              { label: "买 / 平", value: `${summary.buy_count} / ${summary.sell_count}` },
                              { label: "累计费用", value: yuan(summary.total_fees) },
                            ]
                      }
                    />
                  </div>

                  <div className="flex min-w-0 flex-col bg-card px-3.5 py-2.5 2xl:px-4">
                    <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                      <span>逐笔利润因子</span>
                      <Tip content="利润因子 PF = 总盈利 ÷ |总亏损|；赔率 = 单笔均盈 ÷ |单笔均亏|">
                        <span className="font-mono text-2xs text-faint">
                          赔率 {summary.profit_loss_ratio != null ? decimal(summary.profit_loss_ratio, 2) : "—"}
                        </span>
                      </Tip>
                    </div>
                    <div className="mt-1 flex items-baseline gap-1">
                      <span className="font-mono text-lg leading-none font-semibold tracking-tight text-foreground tabular-nums">
                        {summary.profit_factor != null
                          ? decimal(summary.profit_factor, 2)
                          : summary.win_count > 0
                            ? "∞"
                            : "—"}
                      </span>
                      <span className="text-2xs text-faint">PF</span>
                    </div>
                    <KpiSubRows
                      rows={[
                        { label: "均盈", value: summary.avg_win != null ? signedYuan(summary.avg_win) : "—" },
                        { label: "均亏", value: summary.avg_loss != null ? signedYuan(summary.avg_loss) : "—" },
                      ]}
                    />
                  </div>
                </div>
              ) : (
                <div className="px-4 py-5 text-center text-xs text-muted-foreground">暂无法读取绩效汇总</div>
              )}
              {summary && (
                <div className="border-t border-border-soft">
                  <OrderStatsPanel stats={summary.order_stats} />
                </div>
              )}
            </Card>
          </section>

          <section aria-label="收益曲线与风险剖析" className="flex-none">
            <Card className="overflow-hidden">
              <Collapsible open={analyticsOpen} onOpenChange={handleAnalyticsOpenChange}>
                <header
                  className={cn(
                    "flex min-h-9 flex-wrap items-center justify-between gap-x-3 gap-y-1.5 px-4 py-1.5",
                    analyticsOpen && "border-b border-border-soft",
                  )}
                >
                  <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
                    <h2 className="flex items-center gap-1.5 text-[13px] font-semibold tracking-[-0.01em] text-foreground">
                      <BarChart3 aria-hidden className="size-3.5 text-muted-foreground" />
                      <span>{analyticsOpen ? chartTitle : "收益曲线与风险剖析"}</span>
                      {analyticsOpen && <HelpTip content={chartHint} label="图表口径说明" />}
                    </h2>
                    {analyticsOpen ? (
                      <ToggleGroup
                        value={[chartView]}
                        onValueChange={(next) => {
                          const picked = next[0] as ChartViewMode | undefined;
                          if (picked) setChartView(picked);
                        }}
                        aria-label="收益图表模式"
                      >
                        <ToggleGroupItem value="cumulative" className="h-6 px-2 text-2xs">
                          累计曲线
                        </ToggleGroupItem>
                        <ToggleGroupItem value="daily" className="h-6 px-2 text-2xs">
                          每日盈亏
                        </ToggleGroupItem>
                        <ToggleGroupItem value="drawdown" className="h-6 px-2 text-2xs">
                          水下回撤
                        </ToggleGroupItem>
                        <ToggleGroupItem value="distributions" className="h-6 px-2 text-2xs">
                          行为分布
                        </ToggleGroupItem>
                        <ToggleGroupItem value="calendar" className="h-6 px-2 text-2xs">
                          盈亏日历
                        </ToggleGroupItem>
                      </ToggleGroup>
                    ) : (
                      summary && (
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 font-mono text-2xs text-muted-foreground tabular-nums">
                          <span>
                            最大回撤{" "}
                            <b
                              className={cn(
                                "font-medium",
                                isNonZeroDecimal(summary.max_drawdown_amount) ? "text-loss-fg" : "text-muted-foreground",
                              )}
                            >
                              {isNonZeroDecimal(summary.max_drawdown_amount) ? `-${yuan(summary.max_drawdown_amount)}` : "0.00"} 元
                            </b>
                          </span>
                          <span>
                            连盈/连亏{" "}
                            <b className="font-medium text-foreground">
                              {summary.max_win_streak}/{summary.max_loss_streak}
                            </b>
                          </span>
                          <span>
                            累计费用 <b className="font-medium text-foreground">{yuan(summary.total_fees)} 元</b>
                          </span>
                        </div>
                      )
                    )}
                  </div>

                  <div className="flex flex-none items-center gap-1">
                    <ButtonLink to="/units" search={{ from }} size="sm" variant="ghost" className="h-6 gap-1 px-2 text-2xs">
                      账户账本
                      <ArrowUpRight className="size-3" />
                    </ButtonLink>
                    <CollapsibleTrigger
                      render={
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-label={analyticsOpen ? "收起收益曲线与风险剖析" : "展开收益曲线与风险剖析"}
                          className="h-6 gap-1 px-2 text-2xs text-muted-foreground hover:text-foreground"
                        />
                      }
                    >
                      <span>{analyticsOpen ? "收起" : "展开"}</span>
                      {analyticsOpen ? (
                        <ChevronUp aria-hidden className="size-3" />
                      ) : (
                        <ChevronDown aria-hidden className="size-3" />
                      )}
                    </CollapsibleTrigger>
                  </div>
                </header>

                <CollapsibleContent>
                  <div className="grid grid-cols-1 divide-y divide-border-soft @[820px]:grid-cols-12 @[820px]:divide-x @[820px]:divide-y-0">
                    <div className="min-w-0 @[820px]:col-span-7 @[1280px]:col-span-8">
                      {initialLoading ? (
                        <div className="space-y-2.5 p-4">
                          <Skeleton className="h-5 w-2/3" />
                          <Skeleton className="h-[164px] w-full" />
                        </div>
                      ) : chartView === "distributions" && distributions ? (
                        <DistributionPanel distributions={distributions} />
                      ) : chartView === "calendar" ? (
                        <CalendarHeatmapPanel mode="realized" data={curve} selectedDate={tradingDate} onSelectDate={toggleDateFilter} />
                      ) : (
                        <PnlChart
                          data={curve}
                          mode={chartView === "daily" ? "daily" : chartView === "drawdown" ? "drawdown" : "cumulative"}
                          selectedDate={tradingDate}
                          onSelectDate={toggleDateFilter}
                        />
                      )}
                    </div>

                    <div className="flex min-w-0 flex-col @[820px]:col-span-5 @[1280px]:col-span-4">
                      <div className="flex h-7 flex-none items-center justify-between border-b border-border-soft bg-inset/45 px-4 text-2xs font-medium text-muted-foreground">
                        <span className="inline-flex items-center gap-1.5">
                          <Activity aria-hidden className="size-3 text-faint" />
                          风险与效率剖析
                        </span>
                        {summary && (
                          <span className="font-mono text-faint tabular-nums">
                            {summary.open_holding_count} 只在持
                          </span>
                        )}
                      </div>
                      {initialLoading ? (
                        <div className="space-y-2 p-3.5">
                          {Array.from({ length: 7 }, (_, idx) => (
                            <Skeleton key={idx} className="h-5 w-full" />
                          ))}
                        </div>
                      ) : summary ? (
                        <dl className="divide-y divide-border-soft text-xs">
                          <RiskRow
                            label="单笔最大盈利 / 亏损"
                            value={
                              <span className="inline-flex items-center gap-1.5">
                                <span className={pnlToneClass(summary.best_trade_pnl)}>
                                  {summary.best_trade_pnl != null ? signedYuan(summary.best_trade_pnl) : "—"}
                                </span>
                                <span className="text-faint">/</span>
                                <span className={pnlToneClass(summary.worst_trade_pnl)}>
                                  {summary.worst_trade_pnl != null ? signedYuan(summary.worst_trade_pnl) : "—"}
                                </span>
                              </span>
                            }
                          />
                          <RiskRow
                            label="累计曲线最大回撤"
                            value={
                              <span className="inline-flex items-baseline gap-1.5">
                                <span>
                                  {isNonZeroDecimal(summary.max_drawdown_amount) ? `-${yuan(summary.max_drawdown_amount)} 元` : "0.00 元"}
                                </span>
                                {summary.max_drawdown && isNonZeroDecimal(summary.max_drawdown) && (
                                  <span className="text-2xs">({maxDrawdownPercent(summary.max_drawdown, 2)})</span>
                                )}
                                {summary.max_drawdown_days > 0 && (
                                  <span className="text-2xs text-faint">{summary.max_drawdown_days}日</span>
                                )}
                              </span>
                            }
                            toneClass={isNonZeroDecimal(summary.max_drawdown_amount) ? "text-loss-fg" : "text-muted-foreground"}
                          />
                          <RiskRow
                            label="最大连盈 / 最大连亏"
                            value={
                              <span className="inline-flex items-center gap-1.5">
                                <span className={summary.max_win_streak > 0 ? "text-gain-fg" : "text-muted-foreground"}>
                                  {summary.max_win_streak} 连盈
                                </span>
                                <span className="text-faint">/</span>
                                <span className={summary.max_loss_streak > 0 ? "text-loss-fg" : "text-muted-foreground"}>
                                  {summary.max_loss_streak} 连亏
                                </span>
                              </span>
                            }
                          />
                          <RiskRow
                            label="平仓平均持有周期"
                            value={
                              summary.avg_holding_trading_days != null
                                ? `${decimal(summary.avg_holding_trading_days, 1)} 交易日`
                                : summary.avg_holding_days != null
                                  ? `${decimal(summary.avg_holding_days, 1)} 天`
                                  : "—"
                            }
                          />
                          <RiskRow
                            label={`当前持仓浮盈（${summary.open_holding_count} 只）`}
                            value={
                              summary.unrealized_pnl != null ? (
                                <span className="inline-flex items-baseline gap-1.5">
                                  <span>{signedYuan(summary.unrealized_pnl)} 元</span>
                                  {summary.unrealized_return && (
                                    <span className="text-2xs">{signedPct(summary.unrealized_return)}</span>
                                  )}
                                </span>
                              ) : (
                                <Tip content={summary.valuation_reason ?? "部分持仓缺少有效现价"}>
                                  <Badge tone="warn">未知</Badge>
                                </Tip>
                              )
                            }
                            toneClass={pnlToneClass(summary.unrealized_pnl)}
                          />
                          <RiskRow
                            label="持仓成本 / 市值 · 前3集中度"
                            value={
                              <span className="inline-flex items-baseline gap-1.5">
                                <span>
                                  {summary.open_market_value != null
                                    ? `${yuan(summary.open_cost)} / ${yuan(summary.open_market_value)}`
                                    : `${yuan(summary.open_cost)} / 未知`}
                                </span>
                                {summary.top3_concentration && (
                                  <span className="text-2xs text-faint">Top3 {unsignedRatioPercent(summary.top3_concentration, 0)}</span>
                                )}
                              </span>
                            }
                          />
                          <RiskRow
                            label="累计费用 · 侵蚀 / 摩擦"
                            value={
                              <Tip
                                content={`累计成交额 ${yuan(summary.total_turnover)} 元${
                                  summary.min_commission_ratio != null
                                    ? ` · 触发最低佣金占比 ${unsignedRatioPercent(summary.min_commission_ratio, 1)}`
                                    : ""
                                }`}
                              >
                                <span className="inline-flex items-baseline gap-1.5">
                                  <span>{yuan(summary.total_fees)} 元</span>
                                  {summary.fee_drag_ratio != null && (
                                    <span className="text-2xs text-faint">侵蚀 {unsignedRatioPercent(summary.fee_drag_ratio, 1)}</span>
                                  )}
                                  {summary.fee_turnover_bps != null && (
                                    <span className="text-2xs text-faint">{decimal(summary.fee_turnover_bps, 1)}bps</span>
                                  )}
                                </span>
                              </Tip>
                            }
                          />
                        </dl>
                      ) : null}
                    </div>
                  </div>
                </CollapsibleContent>
              </Collapsible>
            </Card>
          </section>

          <section
            aria-label="交易收益明细分析"
            className={cn(
              "flex flex-1 flex-col",
              analyticsOpen
                ? "[@media(min-height:800px)]:@[1020px]:min-h-0"
                : "[@media(min-height:600px)]:@[820px]:min-h-0",
            )}
          >
            <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
              <div className="flex flex-none flex-wrap items-center justify-between gap-x-2 gap-y-1.5 border-b border-border-soft px-4 py-1.5">
                <Tabs value={detailTab} onValueChange={(next) => setDetailTab(next as DetailTab)} className="max-w-full">
                  <TabsList aria-label="分析明细视图" className="max-w-full flex-wrap">
                    <TabsTrigger value="positions" className="gap-1 px-2">
                      当前持仓
                      {totals && <CountBadge value={totals.open_positions} />}
                    </TabsTrigger>
                    <TabsTrigger value="buys" className="gap-1 px-2">
                      历史买入收益
                      {totals && <CountBadge value={totals.buy_records} />}
                    </TabsTrigger>
                    <TabsTrigger value="closed" className="gap-1 px-2">
                      每笔平仓收益
                      {totals && <CountBadge value={totals.closed_trades} />}
                    </TabsTrigger>
                    <TabsTrigger value="attribution" className="gap-1 px-2">
                      多维归因
                      {attrCountForTab != null && <CountBadge value={attrCountForTab} />}
                    </TabsTrigger>
                    <TabsTrigger value="funnel" className="gap-1 px-2">
                      执行漏斗
                      {funnel && <CountBadge value={funnel.plan_count} />}
                    </TabsTrigger>
                  </TabsList>
                </Tabs>

                <div className="flex flex-wrap items-center gap-1.5">
                  {detailTab !== "funnel" && (
                    <div className="relative w-36 @[1360px]:w-44">
                      <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-faint" />
                      <Input
                        value={searchInput}
                        onChange={(e) => setSearchInput(e.target.value)}
                        placeholder="搜索代码 / 名称 / 单元..."
                        aria-label="搜索明细"
                        className="h-7 pr-6 pl-7 text-xs"
                      />
                  {searchInput && (
                    <button
                      type="button"
                      aria-label="清空搜索"
                      onClick={() => {
                        setSearchInput("");
                        setSearch("");
                      }}
                      className="absolute top-1/2 right-1.5 -translate-y-1/2 cursor-pointer text-faint hover:text-foreground"
                    >
                      <X className="size-3" />
                    </button>
                  )}
                </div>
              )}

              {detailTab === "positions" && (
                <ToggleGroup
                  value={[posSort]}
                  onValueChange={(next) => {
                    const picked = next[0] as PositionSortKey | undefined;
                    if (picked) setPosSort(picked);
                  }}
                  aria-label="持仓排序"
                >
                  <ToggleGroupItem value="market_value" className="h-6 px-2 text-2xs">
                    按市值
                  </ToggleGroupItem>
                  <ToggleGroupItem value="unrealized_pnl" className="h-6 px-2 text-2xs">
                    按浮盈额
                  </ToggleGroupItem>
                  <ToggleGroupItem value="unrealized_return" className="h-6 px-2 text-2xs">
                    按浮盈率
                  </ToggleGroupItem>
                  <ToggleGroupItem value="today_pnl" className="h-6 px-2 text-2xs">
                    按今日
                  </ToggleGroupItem>
                </ToggleGroup>
              )}

              {detailTab === "buys" && (
                <>
                  <ToggleGroup
                    value={[buyStatus]}
                    onValueChange={(next) => {
                      const picked = next[0] as BuyStatusFilter | undefined;
                      if (picked) setBuyStatus(picked);
                    }}
                    aria-label="买入状态筛选"
                  >
                    <ToggleGroupItem value="all" className="h-6 px-2 text-2xs">
                      全部
                    </ToggleGroupItem>
                    <ToggleGroupItem value="open" className="h-6 px-2 text-2xs">
                      持仓中
                    </ToggleGroupItem>
                    <ToggleGroupItem value="closed" className="h-6 px-2 text-2xs">
                      已清仓
                    </ToggleGroupItem>
                  </ToggleGroup>
                  <ToggleGroup
                    value={[buySort]}
                    onValueChange={(next) => {
                      const picked = next[0] as BuySortKey | undefined;
                      if (picked) setBuySort(picked);
                    }}
                    aria-label="买入收益排序"
                  >
                    <ToggleGroupItem value="date" className="h-6 px-2 text-2xs">
                      按买入日
                    </ToggleGroupItem>
                    <ToggleGroupItem value="pnl" className="h-6 px-2 text-2xs">
                      按收益额
                    </ToggleGroupItem>
                    <ToggleGroupItem value="return_rate" className="h-6 px-2 text-2xs">
                      按收益率
                    </ToggleGroupItem>
                  </ToggleGroup>
                </>
              )}

              {detailTab === "closed" && (
                <ToggleGroup
                  value={[closedSort]}
                  onValueChange={(next) => {
                    const picked = next[0] as ClosedSortKey | undefined;
                    if (picked) setClosedSort(picked);
                  }}
                  aria-label="平仓收益排序"
                >
                  <ToggleGroupItem value="date" className="h-6 px-2 text-2xs">
                    按卖出日
                  </ToggleGroupItem>
                  <ToggleGroupItem value="realized_pnl" className="h-6 px-2 text-2xs">
                    按盈亏额
                  </ToggleGroupItem>
                  <ToggleGroupItem value="return_rate" className="h-6 px-2 text-2xs">
                    按收益率
                  </ToggleGroupItem>
                </ToggleGroup>
              )}

              {detailTab === "attribution" && (
                <ToggleGroup
                  value={[attrSort]}
                  onValueChange={(next) => {
                    const picked = next[0] as AttributionSortKey | undefined;
                    if (picked) setAttrSort(picked);
                  }}
                  aria-label="归因排序"
                >
                  <ToggleGroupItem value="total_pnl" className="h-6 px-2 text-2xs">
                    按总收益
                  </ToggleGroupItem>
                  <ToggleGroupItem value="realized_pnl" className="h-6 px-2 text-2xs">
                    按已实现
                  </ToggleGroupItem>
                  <ToggleGroupItem value="win_rate" className="h-6 px-2 text-2xs">
                    按胜率
                  </ToggleGroupItem>
                  <ToggleGroupItem value="trade_count" className="h-6 px-2 text-2xs">
                    按笔数
                  </ToggleGroupItem>
                </ToggleGroup>
              )}

              {detailTab !== "funnel" && detailItems.length > 0 && (
                <Button size="sm" variant="secondary" onClick={handleExportCsv} className="h-7 gap-1 px-2 text-2xs">
                  <Download className="size-3" />
                  导出当前页
                </Button>
              )}

              <ButtonLink to="/fills" search={{ from }} size="sm" variant="ghost" className="gap-1">
                原始成交
                <ArrowUpRight className="size-3" />
              </ButtonLink>
            </div>
          </div>

          {detailTab === "attribution" && (
            <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/35 px-4 py-1.5">
              <ToggleGroup
                value={[attrDimension]}
                onValueChange={(next) => {
                  const picked = next[0] as OverviewAttributionDimension | undefined;
                  if (picked) setAttrDimension(picked);
                }}
                aria-label="归因维度"
              >
                {ATTRIBUTION_DIMENSIONS.map((dim) => {
                  const cnt =
                    totals == null
                      ? undefined
                      : dim.value === "unit"
                        ? totals.units
                        : dim.value === "workflow"
                          ? totals.workflows
                          : dim.value === "node"
                            ? totals.nodes
                            : dim.value === "security"
                              ? totals.securities
                              : totals.boards;
                  return (
                    <ToggleGroupItem key={dim.value} value={dim.value} className="h-6 gap-1 px-2 text-2xs">
                      <span>{dim.label}</span>
                      {cnt != null && <span className="font-mono text-[10px] opacity-70">{cnt}</span>}
                    </ToggleGroupItem>
                  );
                })}
              </ToggleGroup>
              <span className="text-2xs text-faint">点击单元或工作流可一键下钻全页筛选</span>
            </div>
          )}

          {detailTab === "funnel" ? (
            initialLoading || !funnel ? (
              <div className="space-y-2.5 p-5">
                <Skeleton className="h-16 w-full" />
                <Skeleton className="h-24 w-full" />
              </div>
            ) : (
              <div className={tableContainerClass}>
                <ExecutionFunnelPanel funnel={funnel} />
              </div>
            )
          ) : !matchedDetail || matchedDetail.tab === "funnel" ? (
            <div className="space-y-2.5 p-5">
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-5/6" />
            </div>
          ) : matchedDetail.tab === "positions" ? (
            <OpenPositionsTable
              items={matchedDetail.page.items}
              sort={posSort}
              order={posOrder}
              containerClassName={tableContainerClass}
              onSort={(col) => {
                const next = nextSortState({ sort: posSort, order: posOrder }, col, "desc");
                setPosSort(next.sort);
                setPosOrder(next.order);
              }}
            />
          ) : matchedDetail.tab === "buys" ? (
            <BuyPerformanceTable
              items={matchedDetail.page.items}
              sort={buySort}
              order={buyOrder}
              containerClassName={tableContainerClass}
              onSort={(col) => {
                const next = nextSortState({ sort: buySort, order: buyOrder }, col, "desc");
                setBuySort(next.sort);
                setBuyOrder(next.order);
              }}
            />
          ) : matchedDetail.tab === "closed" ? (
            <ClosedTradesTable
              items={matchedDetail.page.items}
              sort={closedSort}
              order={closedOrder}
              containerClassName={tableContainerClass}
              onSort={(col) => {
                const next = nextSortState({ sort: closedSort, order: closedOrder }, col, "desc");
                setClosedSort(next.sort);
                setClosedOrder(next.order);
              }}
            />
          ) : (
            <AttributionTable
              dimension={attrDimension}
              items={matchedDetail.page.items}
              activeUnitId={unitId}
              activeWorkflowId={workflowId}
              containerClassName={tableContainerClass}
              onDrillUnit={(id) => setUnitId((prev) => (prev === id ? null : id))}
              onDrillWorkflow={(id) => setWorkflowId((prev) => (prev === id ? null : id))}
              sort={attrSort}
              order={attrOrder}
              onSort={(col) => {
                const next = nextSortState({ sort: attrSort, order: attrOrder }, col, "desc");
                setAttrSort(next.sort);
                setAttrOrder(next.order);
              }}
            />
          )}

          {detailTab !== "funnel" && detailPage && (
            <PaginationBar
              density="compact"
              className="flex-none px-4 py-1.5"
              page={page}
              pageSize={pageSize}
              total={detailTotal}
              itemCount={detailItems.length}
              onPageChange={setPage}
              onPageSizeChange={setPageSize}
              pageSizeOptions={[20, 50, 100]}
            />
          )}
            </Card>
          </section>
        </div>
      </div>
    </div>
  );
}

function PulsePill({
  target,
  icon: Icon,
  label,
  count,
  tone,
}: {
  target: ReturnType<typeof pulseLinks>[number];
  icon: typeof Clock;
  label: string;
  count: number | undefined;
  tone?: "warn";
}) {
  return (
    <Link
      {...target}
      className={cn(
        "inline-flex h-7 items-center gap-1.5 rounded-md border border-border-soft bg-card px-2 text-2xs font-medium transition-colors hover:border-border hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
        tone === "warn" ? "text-foreground" : "text-muted-foreground",
      )}
    >
      {tone === "warn" ? <StatusDot tone="warn" /> : <Icon aria-hidden className="size-3 flex-none" />}
      <span>{label}</span>
      <span className="font-mono font-semibold tabular-nums">{count ?? 0}</span>
    </Link>
  );
}

function KpiSubRows({
  rows,
  className,
}: {
  rows: readonly { label: string; value: React.ReactNode }[];
  className?: string;
}) {
  return (
    <dl className={cn("mt-auto space-y-0.5 pt-1.5 text-2xs leading-4", className)}>
      {rows.map((row) => (
        <div key={row.label} className="flex items-baseline justify-between gap-2">
          <dt className="shrink-0 text-faint">{row.label}</dt>
          <dd className="whitespace-nowrap font-mono text-muted-foreground tabular-nums">{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function RiskRow({
  label,
  value,
  toneClass,
}: {
  label: string;
  value: React.ReactNode;
  toneClass?: string;
}) {
  return (
    <div className="flex items-center justify-between gap-2 px-4 py-1.5">
      <dt className="shrink-0 whitespace-nowrap text-muted-foreground">{label}</dt>
      <dd className={cn("min-w-0 text-right font-mono font-medium whitespace-nowrap text-foreground tabular-nums", toneClass)}>
        {value}
      </dd>
    </div>
  );
}

function WorkflowLink({
  workflowId,
  name,
  nodeId,
  fallback = "—",
  className,
}: {
  workflowId?: string | null;
  name?: string | null;
  nodeId?: string | null;
  fallback?: string;
  className?: string;
}) {
  const from = useOrigin();
  if (!workflowId || !name) {
    return <span className={className}>{name ?? fallback}</span>;
  }
  return (
    <Link
      to="/workflows/$workflowId"
      params={{ workflowId }}
      search={{ from, ...(nodeId ? { node: nodeId } : {}) }}
      className={cn(
        "text-foreground underline-offset-2 transition-colors hover:text-primary hover:underline",
        className,
      )}
    >
      {name}
    </Link>
  );
}

function OpenPositionsTable({
  items,
  sort,
  order,
  containerClassName,
  onSort,
}: {
  items: readonly OverviewOpenPosition[];
  sort: PositionSortKey;
  order: SortOrder;
  containerClassName?: string;
  onSort: (col: PositionSortKey) => void;
}) {
  if (!items.length) {
    return (
      <EmptyState
        compact
        icon={Briefcase}
        title="当前条件下暂无活跃持仓"
        description="买入成交后，同一交易单元下同一证券的多个批次会在此合并展示实时市值、占比、今日盈亏与累计浮盈"
      />
    );
  }

  return (
    <DataTable containerClassName={containerClassName}>
      <DataTableHeader className="z-20">
        <tr>
          <DataTableHead className="sticky left-0 z-20 bg-table-head">证券 / 板块</DataTableHead>
            <DataTableHead>交易单元</DataTableHead>
            <DataTableHead>来源工作流</DataTableHead>
            <DataTableHead numeric>持仓 / 可卖</DataTableHead>
            <DataTableHead numeric>成本价</DataTableHead>
            <DataTableHead numeric>现价 / 今日涨跌</DataTableHead>
            <SortableHead numeric active={sort === "market_value"} order={order} onSort={() => onSort("market_value")}>
              市值 / 占比
            </SortableHead>
            <SortableHead numeric active={sort === "today_pnl"} order={order} onSort={() => onSort("today_pnl")}>
              今日盈亏
            </SortableHead>
            <SortableHead numeric active={sort === "unrealized_pnl"} order={order} onSort={() => onSort("unrealized_pnl")}>
              浮盈额
            </SortableHead>
            <SortableHead numeric active={sort === "unrealized_return"} order={order} onSort={() => onSort("unrealized_return")}>
              浮盈率
            </SortableHead>
            <SortableHead numeric active={sort === "holding_days"} order={order} onSort={() => onSort("holding_days")}>
              持有
            </SortableHead>
          </tr>
        </DataTableHeader>
        <DataTableBody>
          {items.map((pos) => {
            const priceCell =
              pos.last_price != null ? (
                <span className="inline-flex items-baseline gap-1.5">
                  <span className="text-foreground">{formatPrice(pos.last_price, pos.security)}</span>
                  {pos.change_rate != null ? (
                    <span className={cn("text-2xs", pctToneClass(pos.change_rate))}>
                      {signedPct(pos.change_rate)}
                    </span>
                  ) : (
                    <span className="text-2xs text-faint">—</span>
                  )}
                </span>
              ) : null;

            return (
              <tr
                key={`${pos.unit_id}:${pos.security.market}:${pos.security.code}`}
                className="group/row transition-colors hover:bg-overlay/[.02] [&>td]:h-9 [&>td]:px-3.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
              >
                <td className="sticky left-0 z-10 bg-card whitespace-nowrap transition-colors group-hover/row:bg-table-row-hover">
                  <div className="inline-flex items-center gap-1.5">
                    <SecurityLabel security={pos.security} />
                    <span className="text-2xs text-faint">{pos.board}</span>
                  </div>
                </td>
                <td className="whitespace-nowrap">
                  <div className="inline-flex items-center gap-1.5">
                    <PeekLink
                      target={{ kind: "unit", id: pos.unit_id }}
                      className="font-medium text-foreground hover:underline"
                    >
                      {pos.unit_name}
                    </PeekLink>
                    <EnvironmentPill environment={pos.environment} />
                  </div>
                </td>
                <td className="max-w-[140px] truncate text-2xs text-muted-foreground">
                  <WorkflowLink
                    workflowId={pos.workflow_id}
                    name={pos.workflow_name}
                    fallback="外部归属"
                  />
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  <span className="text-foreground">{shares(pos.shares)}</span>
                  <span className="mx-1 text-faint">/</span>
                  <span className="text-muted-foreground">{shares(pos.sellable_shares)}</span>
                </td>
                <td className="text-right font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                  <Tip content={`含费总成本 ${yuan(pos.cost)} 元`}>
                    <span>{decimal(pos.cost_price, 3)}</span>
                  </Tip>
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {priceCell != null ? (
                    pos.previous_close != null ? (
                      <Tip content={`昨收 ${formatPrice(pos.previous_close, pos.security)} 元`}>{priceCell}</Tip>
                    ) : (
                      priceCell
                    )
                  ) : (
                    <Tip content={pos.valuation_reason ?? "缺少有效现价"}>
                      <span className="text-warn-fg">未知</span>
                    </Tip>
                  )}
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {pos.market_value != null ? (
                    <>
                      <span className="text-foreground">{yuan(pos.market_value)}</span>
                      {pos.position_weight != null && (
                        <span className="ml-1 text-2xs text-faint">{unsignedRatioPercent(pos.position_weight, 1)}</span>
                      )}
                    </>
                  ) : (
                    <span className="text-warn-fg">未知</span>
                  )}
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {pos.today_pnl != null ? (
                    <span className={cn("font-medium", pnlToneClass(pos.today_pnl))}>
                      {signedYuan(pos.today_pnl)}
                    </span>
                  ) : (
                    <span className="text-warn-fg">未知</span>
                  )}
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {pos.unrealized_pnl != null ? (
                    <span className={cn("font-semibold", pnlToneClass(pos.unrealized_pnl))}>
                      {signedYuan(pos.unrealized_pnl)}
                    </span>
                  ) : (
                    <Tip content={pos.valuation_reason ?? "缺少有效现价"}>
                      <Badge tone="warn">未知</Badge>
                    </Tip>
                  )}
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {pos.unrealized_return != null ? (
                    <span className={cn("text-2xs", pnlToneClass(pos.unrealized_return))}>
                      {signedPct(pos.unrealized_return)}
                    </span>
                  ) : (
                    <span className="text-faint">—</span>
                  )}
                </td>
                <td className="text-right font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                  {formatHoldingLabel(pos.holding_trading_days, pos.holding_days)}
                </td>
              </tr>
            );
          })}
        </DataTableBody>
      </DataTable>
  );
}

function BuyPerformanceTable({
  items,
  sort,
  order,
  containerClassName,
  onSort,
}: {
  items: readonly OverviewBuyPerformance[];
  sort: BuySortKey;
  order: SortOrder;
  containerClassName?: string;
  onSort: (col: BuySortKey) => void;
}) {
  if (!items.length) {
    return (
      <EmptyState
        compact
        icon={TrendingUp}
        title="当前条件下暂无历史买入记录"
        description="执行买入成交后，系统会自动按 FIFO 追踪每笔买入的落袋收益、剩余持仓浮盈亏与持有交易日"
      />
    );
  }

  return (
    <DataTable containerClassName={containerClassName}>
      <DataTableHeader className="z-20">
        <tr>
          <SortableHead
            active={sort === "date"}
            order={order}
            onSort={() => onSort("date")}
            className="sticky left-0 z-20 bg-table-head"
          >
            买入日期
          </SortableHead>
            <DataTableHead>证券</DataTableHead>
            <DataTableHead>交易单元</DataTableHead>
            <DataTableHead>来源工作流</DataTableHead>
            <DataTableHead>状态</DataTableHead>
            <DataTableHead numeric>买均价 × 股数</DataTableHead>
            <DataTableHead numeric>已卖 / 现价</DataTableHead>
            <DataTableHead numeric>持有</DataTableHead>
            <SortableHead numeric active={sort === "pnl"} order={order} onSort={() => onSort("pnl")}>
              总收益
            </SortableHead>
            <SortableHead numeric active={sort === "return_rate"} order={order} onSort={() => onSort("return_rate")}>
              收益率
            </SortableHead>
            <DataTableHead numeric>原单</DataTableHead>
          </tr>
        </DataTableHeader>
        <DataTableBody>
          {items.map((item) => {
            const st = buyStatusBadge(item.status);
            return (
              <tr
                key={item.fill_id}
                className="group/row transition-colors hover:bg-overlay/[.02] [&>td]:h-9 [&>td]:px-3.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
              >
                <td className="sticky left-0 z-10 bg-card font-mono whitespace-nowrap text-muted-foreground tabular-nums transition-colors group-hover/row:bg-table-row-hover">{item.bought_date}</td>
                <td className="whitespace-nowrap">
                  <div className="inline-flex items-center gap-1.5">
                    <SecurityLabel security={item.security} />
                    {item.board && <span className="text-2xs text-faint">{item.board}</span>}
                  </div>
                </td>
                <td className="whitespace-nowrap">
                  <div className="inline-flex items-center gap-1.5">
                    <PeekLink
                      target={{ kind: "unit", id: item.unit_id }}
                      className="font-medium text-foreground hover:underline"
                    >
                      {item.unit_name}
                    </PeekLink>
                    <EnvironmentPill environment={item.environment} />
                  </div>
                </td>
                <td className="max-w-[140px] truncate text-2xs text-muted-foreground">
                  <WorkflowLink
                    workflowId={item.workflow_id}
                    name={item.workflow_name}
                    nodeId={item.main_node_id}
                    fallback="—"
                  />
                </td>
                <td className="whitespace-nowrap">
                  <Badge tone={st.tone}>{st.label}</Badge>
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  <span className="text-foreground">{decimal(item.avg_buy_price, 3)}</span>
                  <span className="mx-1 text-faint">×</span>
                  <span className="text-muted-foreground">{shares(item.bought_shares)}</span>
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {item.status === "closed" ? (
                    <span className="text-faint">已全卖</span>
                  ) : (
                    <>
                      <span className="text-muted-foreground">
                        {item.sold_shares > 0 ? `已卖 ${shares(item.sold_shares)} · ` : ""}
                      </span>
                      {item.last_price != null ? (
                        <span className="text-foreground">{formatPrice(item.last_price, item.security)}</span>
                      ) : (
                        <Tip content={item.valuation_reason ?? "缺少有效现价"}>
                          <span className="text-warn-fg">未知</span>
                        </Tip>
                      )}
                    </>
                  )}
                </td>
                <td className="text-right font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                  {formatHoldingLabel(item.holding_trading_days, item.holding_days)}
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {item.total_pnl != null ? (
                    <Tip
                      content={`含费成本 ${yuan(item.bought_cost)} 元 · 已落袋 ${signedYuan(item.realized_pnl)} 元${
                        item.remaining_shares > 0 && item.unrealized_pnl != null
                          ? ` · 剩余浮盈 ${signedYuan(item.unrealized_pnl)} 元`
                          : ""
                      }`}
                    >
                      <span className={cn("font-semibold", pnlToneClass(item.total_pnl))}>
                        {signedYuan(item.total_pnl)}
                      </span>
                    </Tip>
                  ) : (
                    <Tip content={item.valuation_reason ?? "剩余持仓缺少有效现价"}>
                      <Badge tone="warn">未知</Badge>
                    </Tip>
                  )}
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {item.return_rate != null ? (
                    <span className={cn("text-2xs", pnlToneClass(item.return_rate))}>
                      {signedPct(item.return_rate)}
                    </span>
                  ) : (
                    <span className="text-faint">—</span>
                  )}
                </td>
                <td className="text-right whitespace-nowrap">
                  <PeekLink
                    target={{ kind: "order", id: item.order_id }}
                    className="inline-flex items-center gap-0.5 font-mono text-2xs text-faint hover:text-foreground hover:underline"
                  >
                    {shortId(item.order_id, "O-")}
                    <ArrowUpRight className="size-3" />
                  </PeekLink>
                </td>
              </tr>
            );
          })}
        </DataTableBody>
      </DataTable>
  );
}

function ClosedTradesTable({
  items,
  sort,
  order,
  containerClassName,
  onSort,
}: {
  items: readonly OverviewClosedTrade[];
  sort: ClosedSortKey;
  order: SortOrder;
  containerClassName?: string;
  onSort: (col: ClosedSortKey) => void;
}) {
  if (!items.length) {
    return (
      <EmptyState
        compact
        icon={Receipt}
        title="当前条件下暂无已平仓交易"
        description="卖出成交入账后，这里会按每笔平仓呈现精确 FIFO 成本、费用、净收益、收益率与来源工作流节点"
      />
    );
  }

  return (
    <DataTable containerClassName={containerClassName}>
      <DataTableHeader className="z-20">
        <tr>
          <SortableHead
            active={sort === "date"}
            order={order}
            onSort={() => onSort("date")}
            className="sticky left-0 z-20 bg-table-head"
          >
            卖出日期
          </SortableHead>
            <DataTableHead>证券</DataTableHead>
            <DataTableHead>交易单元</DataTableHead>
            <DataTableHead>买 / 卖来源</DataTableHead>
            <DataTableHead numeric>卖出股数</DataTableHead>
            <DataTableHead numeric>成本 → 净卖额</DataTableHead>
            <DataTableHead numeric>卖费</DataTableHead>
            <DataTableHead numeric>持有</DataTableHead>
            <SortableHead numeric active={sort === "realized_pnl"} order={order} onSort={() => onSort("realized_pnl")}>
              净收益
            </SortableHead>
            <SortableHead numeric active={sort === "return_rate"} order={order} onSort={() => onSort("return_rate")}>
              收益率
            </SortableHead>
            <DataTableHead numeric>原单</DataTableHead>
          </tr>
        </DataTableHeader>
        <DataTableBody>
          {items.map((trade) => (
            <tr
              key={trade.fill_id}
              className="group/row transition-colors hover:bg-overlay/[.02] [&>td]:h-9 [&>td]:px-3.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
            >
              <td className="sticky left-0 z-10 bg-card font-mono whitespace-nowrap text-muted-foreground tabular-nums transition-colors group-hover/row:bg-table-row-hover">{trade.trading_date}</td>
              <td className="whitespace-nowrap">
                <div className="inline-flex items-center gap-1.5">
                  <SecurityLabel security={trade.security} />
                  {trade.board && <span className="text-2xs text-faint">{trade.board}</span>}
                </div>
              </td>
              <td className="whitespace-nowrap">
                <div className="inline-flex items-center gap-1.5">
                  <PeekLink
                    target={{ kind: "unit", id: trade.unit_id }}
                    className="font-medium text-foreground hover:underline"
                  >
                    {trade.unit_name}
                  </PeekLink>
                  <EnvironmentPill environment={trade.environment} />
                </div>
              </td>
              <td className="max-w-[200px] truncate text-2xs text-muted-foreground">
                <Tip
                  content={`买：${trade.buy_workflow_name ?? "外部归属"} · 卖：${trade.sell_workflow_name ?? "—"} (${trade.sell_node_name ?? "—"})`}
                >
                  <span className="inline-flex max-w-full items-center gap-1">
                    <WorkflowLink
                      workflowId={trade.buy_workflow_id}
                      name={trade.buy_workflow_name}
                      fallback="外部"
                      className="truncate"
                    />
                    <span className="shrink-0 text-faint">→</span>
                    <WorkflowLink
                      workflowId={trade.sell_workflow_id}
                      name={trade.sell_workflow_name}
                      nodeId={trade.sell_node_id}
                      fallback="—"
                      className="truncate"
                    />
                  </span>
                </Tip>
              </td>
              <td className="text-right font-mono text-foreground tabular-nums">{shares(trade.shares)}</td>
              <td className="text-right font-mono whitespace-nowrap tabular-nums">
                <span className="text-muted-foreground">{yuan(trade.cost)}</span>
                <span className="mx-1 text-faint">→</span>
                <span className="text-foreground">{yuan(trade.proceeds)}</span>
              </td>
              <td className="text-right font-mono text-muted-foreground tabular-nums">{yuan(trade.fee)}</td>
              <td className="text-right font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                {formatHoldingLabel(trade.holding_trading_days, trade.holding_days)}
              </td>
              <td className="text-right font-mono whitespace-nowrap tabular-nums">
                <span className={cn("font-semibold", pnlToneClass(trade.realized_pnl))}>
                  {signedYuan(trade.realized_pnl)}
                </span>
              </td>
              <td className="text-right font-mono whitespace-nowrap tabular-nums">
                {trade.return_rate != null ? (
                  <span className={cn("text-2xs", pnlToneClass(trade.return_rate))}>
                    {signedPct(trade.return_rate)}
                  </span>
                ) : (
                  <span className="text-faint">—</span>
                )}
              </td>
              <td className="text-right whitespace-nowrap">
                <PeekLink
                  target={{ kind: "order", id: trade.order_id }}
                  className="inline-flex items-center gap-0.5 font-mono text-2xs text-faint hover:text-foreground hover:underline"
                >
                  {shortId(trade.order_id, "O-")}
                  <ArrowUpRight className="size-3" />
                </PeekLink>
              </td>
            </tr>
          ))}
        </DataTableBody>
      </DataTable>
  );
}

function AttributionTable({
  dimension,
  items,
  activeUnitId,
  activeWorkflowId,
  containerClassName,
  onDrillUnit,
  onDrillWorkflow,
  sort,
  order,
  onSort,
}: {
  dimension: OverviewAttributionDimension;
  items: readonly OverviewAttributionRow[];
  activeUnitId: string | null;
  activeWorkflowId: string | null;
  containerClassName?: string;
  onDrillUnit: (id: string) => void;
  onDrillWorkflow: (id: string) => void;
  sort: AttributionSortKey;
  order: SortOrder;
  onSort: (col: AttributionSortKey) => void;
}) {
  if (!items.length) {
    return (
      <EmptyState
        compact
        icon={dimension === "node" ? GitBranch : Layers}
        title="尚无该维度归因统计数据"
        description="产生交易后，可按交易单元、工作流、交易节点、证券标的或市场板块横向对比胜率、利润因子与收益贡献"
      />
    );
  }

  const headLabel =
    dimension === "unit"
      ? "交易单元"
      : dimension === "workflow"
        ? "工作流"
        : dimension === "node"
          ? "交易节点"
          : dimension === "security"
            ? "证券标的"
            : "市场板块";

  return (
    <DataTable containerClassName={containerClassName}>
      <DataTableHeader className="z-20">
        <tr>
          <DataTableHead className="sticky left-0 z-20 bg-table-head">{headLabel}</DataTableHead>
            <SortableHead numeric active={sort === "trade_count"} order={order} onSort={() => onSort("trade_count")}>
              买/平 (持仓)
            </SortableHead>
            <SortableHead numeric active={sort === "win_rate"} order={order} onSort={() => onSort("win_rate")}>
              胜率
            </SortableHead>
            <DataTableHead numeric>PF</DataTableHead>
            <DataTableHead numeric>均收益率</DataTableHead>
            <DataTableHead numeric>成交额 / 费用</DataTableHead>
            <SortableHead numeric active={sort === "realized_pnl"} order={order} onSort={() => onSort("realized_pnl")}>
              已实现
            </SortableHead>
            <DataTableHead numeric>浮盈</DataTableHead>
            <SortableHead numeric active={sort === "total_pnl"} order={order} onSort={() => onSort("total_pnl")}>
              总收益
            </SortableHead>
          </tr>
        </DataTableHeader>
        <DataTableBody>
          {items.map((row) => {
            const isDrilled =
              (dimension === "unit" && row.unit_id && activeUnitId === row.unit_id) ||
              (dimension === "workflow" && row.workflow_id && activeWorkflowId === row.workflow_id);
            return (
              <tr
                key={row.key}
                className={cn(
                  "group/row transition-colors hover:bg-overlay/[.02] [&>td]:h-9 [&>td]:px-3.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5",
                  isDrilled && "bg-inset/50",
                )}
              >
                <td className="sticky left-0 z-10 bg-card whitespace-nowrap transition-colors group-hover/row:bg-table-row-hover">
                  <div className="inline-flex items-center gap-1.5">
                    {row.dimension === "security" && row.security ? (
                      <SecurityLabel security={row.security} />
                    ) : row.dimension === "unit" && row.unit_id ? (
                      <>
                        <PeekLink
                          target={{ kind: "unit", id: row.unit_id }}
                          className="font-medium text-foreground hover:underline"
                        >
                          {row.label}
                        </PeekLink>
                        {row.environment && <EnvironmentPill environment={row.environment} />}
                        <button
                          type="button"
                          onClick={() => onDrillUnit(row.unit_id!)}
                          className="cursor-pointer rounded border border-border-soft bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground hover:border-ring/50 hover:text-foreground"
                        >
                          {isDrilled ? "取消筛选" : "筛选"}
                        </button>
                      </>
                    ) : row.dimension === "workflow" && row.workflow_id ? (
                      <>
                        <WorkflowLink
                          workflowId={row.workflow_id}
                          name={row.label}
                          className="font-medium"
                        />
                        <button
                          type="button"
                          onClick={() => onDrillWorkflow(row.workflow_id!)}
                          className="cursor-pointer rounded border border-border-soft bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground hover:border-ring/50 hover:text-foreground"
                        >
                          {isDrilled ? "取消筛选" : "筛选"}
                        </button>
                      </>
                    ) : row.dimension === "node" && row.workflow_id ? (
                      <WorkflowLink
                        workflowId={row.workflow_id}
                        name={row.label}
                        nodeId={row.node_id}
                        className="font-medium"
                      />
                    ) : (
                      <span className="font-medium text-foreground">{row.label}</span>
                    )}
                    {row.sublabel && <span className="text-2xs text-faint">{row.sublabel}</span>}
                  </div>
                </td>
                <td className="text-right font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                  {row.buy_count}/{row.sell_count}
                  {row.open_positions > 0 && <span className="ml-1 text-2xs text-faint">({row.open_positions})</span>}
                </td>
                <td className="text-right font-mono text-muted-foreground tabular-nums">
                  {row.win_rate != null ? unsignedRatioPercent(row.win_rate, 1) : "—"}
                </td>
                <td className="text-right font-mono text-muted-foreground tabular-nums">
                  {row.profit_factor != null ? decimal(row.profit_factor, 2) : row.win_count > 0 ? "∞" : "—"}
                </td>
                <td className={cn("text-right font-mono tabular-nums", pnlToneClass(row.avg_return))}>
                  {row.avg_return != null ? signedPct(row.avg_return) : "—"}
                </td>
                <td className="text-right font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                  <span>{yuan(row.turnover)}</span>
                  <span className="mx-1 text-faint">/</span>
                  <span className="text-faint">{yuan(row.total_fees)}</span>
                </td>
                <td className={cn("text-right font-mono tabular-nums", pnlToneClass(row.realized_pnl))}>
                  {signedYuan(row.realized_pnl)}
                </td>
                <td className="text-right font-mono tabular-nums">
                  {row.unrealized_pnl != null ? (
                    <span className={pnlToneClass(row.unrealized_pnl)}>{signedYuan(row.unrealized_pnl)}</span>
                  ) : (
                    <Tip content={row.valuation_reason ?? "部分持仓缺少有效现价"}>
                      <span className="text-warn-fg">未知</span>
                    </Tip>
                  )}
                </td>
                <td className="text-right font-mono tabular-nums">
                  {row.total_pnl != null ? (
                    <span className={cn("font-semibold", pnlToneClass(row.total_pnl))}>
                      {signedYuan(row.total_pnl)}
                    </span>
                  ) : (
                    <Tip content={row.valuation_reason ?? "部分持仓缺少有效现价"}>
                      <Badge tone="warn">未知</Badge>
                    </Tip>
                  )}
                </td>
              </tr>
            );
          })}
        </DataTableBody>
      </DataTable>
  );
}
