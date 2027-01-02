import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";

import { backtestAttributionQueryOptions } from "@/shared/api/queries";
import type {
  BacktestAttribution,
  BacktestEquityPoint,
  BacktestReportDetail,
  BacktestScopePerformance,
} from "@/shared/api/resources";
import { CalendarHeatmapPanel, DistributionPanel, OrderStatsPanel } from "@/shared/components/analytics-panels";
import { SecurityLabel, securityText } from "@/shared/components/security-label";
import { pnlToneClass } from "@/shared/lib/backtest-trace";
import { signedYuan } from "@/shared/lib/decimal";
import {
  beijingDateTime,
  beijingTime,
  maxDrawdownPercent,
  roundDecimal,
  shares,
  signedRatioPercent,
  unsignedRatioPercent,
  yuan,
} from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";
import { ErrorBanner } from "@/shared/ui/banner";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { Input } from "@/shared/ui/input";
import { PaginationBar, paginateItems, usePagination } from "@/shared/ui/pagination";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { SidePill } from "@/features/trading-desk/plans/helpers";

import { BacktestDrawdownChart, BacktestPositionChart, BacktestRollingChart } from "./charts";
import { LimitDecisions, type DecisionTrace } from "./decisions";
import type { LedgerFilter } from "./ledgers";

export type AnalysisPeriod = Pick<LedgerFilter, "start_date" | "end_date">;

const link = "cursor-pointer font-medium text-primary hover:underline focus-visible:underline";
const note = "px-4 py-3 text-xs text-muted-foreground";
const dense = "max-2xl:[&_td]:px-2 max-2xl:[&_th]:px-2";

function ScrollTableCard<T>({
  title,
  columns,
  data,
  cells,
  empty = "暂无记录",
  aside,
  footerNote,
  pageSize = 20,
  leftColumns = 1,
  dense: compact = false,
  className,
}: {
  title: string;
  columns: string[];
  data: readonly T[];
  cells: (row: T) => ReactNode[];
  empty?: string;
  aside?: ReactNode;
  footerNote?: string;
  pageSize?: number;
  leftColumns?: number;
  dense?: boolean;
  className?: string;
}) {
  const page = usePagination({ initialPageSize: pageSize, scopeKey: title, resetDeps: [data.length] });
  return (
    <Card className={cn("flex min-h-0 flex-1 flex-col overflow-hidden", className)}>
      <CardHeader title={title} aside={aside} />
      <div className="min-h-0 flex-1 overflow-auto">
        {data.length === 0 ? (
          <p className={note}>{empty}</p>
        ) : (
          <DataTable aria-label={title} containerClassName="overflow-visible" className={compact ? dense : undefined}>
            <DataTableHeader>
              <tr>
                {columns.map((column, i) => (
                  <DataTableHead key={column} numeric={i >= leftColumns}>
                    {column}
                  </DataTableHead>
                ))}
              </tr>
            </DataTableHeader>
            <DataTableBody>
              {paginateItems(data, page.page, page.pageSize).map((row, index) => (
                <DataTableRow key={index}>
                  {cells(row).map((value, i) => (
                    <DataTableCell
                      key={columns[i]}
                      numeric={i >= leftColumns}
                      className={i > 0 && i < leftColumns ? "font-mono tabular-nums" : undefined}
                    >
                      {value}
                    </DataTableCell>
                  ))}
                </DataTableRow>
              ))}
            </DataTableBody>
          </DataTable>
        )}
      </div>
      {footerNote && (
        <p className="flex-none border-t border-border-soft bg-inset/35 px-4 py-1.5 text-2xs text-muted-foreground">
          {footerNote}
        </p>
      )}
      {data.length > page.pageSize && (
        <PaginationBar
          className="flex-none"
          page={page.page}
          pageSize={page.pageSize}
          total={data.length}
          onPageChange={page.setPage}
          density="compact"
        />
      )}
    </Card>
  );
}

type ContributionRow = BacktestAttribution["by_unit"][number];
type NodeContributionRow = BacktestAttribution["by_node"][number];

function ContributionList({
  ariaLabel,
  rows,
  label,
}: {
  ariaLabel: string;
  rows: readonly (readonly [key: string, row: ContributionRow])[];
  label: (key: string, row: ContributionRow) => ReactNode;
}) {
  const maxAbs = Math.max(0, ...rows.map(([, r]) => Math.abs(Number(r.total_pnl) || 0)));
  if (rows.length === 0) return <p className={note}>暂无记录</p>;
  return (
    <ul aria-label={ariaLabel} className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
      {rows.map(([key, r]) => {
        const v = Number(r.total_pnl) || 0;
        const width = maxAbs > 0 ? Math.max(2, (Math.abs(v) / maxAbs) * 100) : 0;
        return (
          <li key={key} className="px-4 py-2.5">
            <div className="flex items-baseline justify-between gap-3 text-xs">
              <span className="min-w-0 truncate font-medium text-foreground">{label(key, r)}</span>
              <span className="flex flex-none items-baseline gap-2.5 font-mono tabular-nums">
                <span className="font-semibold">{money(r.total_pnl)}</span>
                <span className="min-w-16 text-right text-2xs">{percent(r.contribution)}</span>
              </span>
            </div>
            <div aria-hidden className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-muted">
              <div
                className={cn("h-full rounded-full", v >= 0 ? "bg-gain/75" : "bg-loss/75")}
                style={{ width: `${width}%` }}
              />
            </div>
            <dl className="mt-1.5 flex flex-wrap gap-x-4 gap-y-0.5 text-2xs text-faint">
              {(
                [
                  ["已实现", money(r.realized_pnl)],
                  ["浮盈变动", money(r.unrealized_change)],
                  ["期末市值", yuan(r.ending_value)],
                ] as const
              ).map(([name, value]) => (
                <div key={name} className="flex items-baseline gap-1.5">
                  <dt>{name}</dt>
                  <dd className="font-mono text-muted-foreground tabular-nums">{value}</dd>
                </div>
              ))}
            </dl>
          </li>
        );
      })}
    </ul>
  );
}

function ContributionCard({
  title,
  rows,
  label,
  className,
}: {
  title: string;
  rows: readonly (readonly [key: string, row: ContributionRow])[];
  label: (key: string, row: ContributionRow) => ReactNode;
  className?: string;
}) {
  return (
    <Card className={cn("flex min-h-0 flex-col overflow-hidden", className)}>
      <CardHeader title={title} aside={<span className="text-2xs text-faint">净贡献（元） · 占期初资产</span>} />
      <ContributionList ariaLabel={title} rows={rows} label={label} />
    </Card>
  );
}

function NodeContributionList({ rows }: { rows: readonly NodeContributionRow[] }) {
  const maxAbs = Math.max(0, ...rows.map((r) => Math.abs(Number(r.stats.realized_pnl) || 0)));
  if (rows.length === 0) return <p className={note}>暂无已实现节点归因记录</p>;
  return (
    <ul aria-label="节点归因" className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
      {rows.map((row) => {
        const v = Number(row.stats.realized_pnl) || 0;
        const width = maxAbs > 0 ? Math.max(2, (Math.abs(v) / maxAbs) * 100) : 0;
        const nodeLabel = `${row.workflow_name} / ${row.node_name || row.node_id}`;
        const winRateText = row.stats.win_rate != null ? unsignedRatioPercent(row.stats.win_rate) : "—";
        const avgHoldingText =
          row.stats.avg_holding_days != null ? `${roundDecimal(row.stats.avg_holding_days, 2)} 日` : "—";
        return (
          <li key={`${row.workflow_id}:${row.node_id}:${row.side}`} className="px-4 py-2.5">
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="flex min-w-0 items-center gap-1.5">
                <SidePill side={row.side} />
                <span className="truncate font-medium text-foreground" title={nodeLabel}>
                  {nodeLabel}
                </span>
              </span>
              <span className="flex flex-none items-baseline gap-2.5 font-mono tabular-nums">
                <span className="font-semibold">{money(row.stats.realized_pnl)}</span>
                <span className="min-w-16 text-right text-2xs">
                  {row.contribution != null ? percent(row.contribution) : "—"}
                </span>
              </span>
            </div>
            <div aria-hidden className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-muted">
              <div
                className={cn("h-full rounded-full", v >= 0 ? "bg-gain/75" : "bg-loss/75")}
                style={{ width: `${width}%` }}
              />
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-2xs text-faint tabular-nums">
              <span>样本 {row.stats.count} 笔</span>
              <span aria-hidden>·</span>
              <span>胜率 {winRateText}</span>
              <span aria-hidden>·</span>
              <span>均持有 {avgHoldingText}</span>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function money(pnl: string | undefined | null) {
  return pnl == null ? "—" : <span className={pnlToneClass(pnl)}>{signedYuan(pnl)}</span>;
}

function percent(ratio: string | null) {
  return <span className={pnlToneClass(ratio)}>{signedRatioPercent(ratio)}</span>;
}

function IntradayNotice({ detail }: { detail: BacktestReportDetail }) {
  if (!detail.intraday_cutoff) return null;
  return (
    <p className="flex-none rounded-lg border border-warn-border bg-warn-surface/45 px-3.5 py-1.5 text-xs text-warn-fg">
      末日估值截至北京时间 {beijingDateTime(detail.intraday_cutoff)}
      。最差单日、年化波动率和滚动窗口统计至上一收盘。
    </p>
  );
}

function LinkArrow() {
  return <ArrowUpRight aria-hidden className="ml-0.5 inline size-3 align-[-1px]" />;
}

function CalendarLegend() {
  const swatch = "size-2.5 rounded-[3px]";
  return (
    <span className="inline-flex items-center gap-1.5">
      亏损
      <span aria-hidden className="inline-flex gap-[3px]">
        <i className={cn(swatch, "bg-loss/85")} />
        <i className={cn(swatch, "bg-loss/55")} />
        <i className={cn(swatch, "bg-loss/30")} />
        <i className={cn(swatch, "bg-muted ring-1 ring-inset ring-border")} />
        <i className={cn(swatch, "bg-gain/30")} />
        <i className={cn(swatch, "bg-gain/55")} />
        <i className={cn(swatch, "bg-gain/85")} />
      </span>
      盈利
    </span>
  );
}

function DayDetail({
  point,
  selected,
  onOpenDayLedger,
  onOpenDayTrace,
}: {
  point: BacktestEquityPoint | undefined;
  selected: boolean;
  onOpenDayLedger: (date: string, tab: "fills" | "positions") => void;
  onOpenDayTrace: (date: string) => void;
}) {
  return (
    <Card className="flex flex-none flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            {point ? `当日详情 · ${point.trading_date}` : "当日详情"}
            <span className="text-2xs font-normal text-faint">{selected ? "已选中" : "默认显示最后一个交易日"}</span>
          </>
        }
        aside={
          point && (
            <div className="flex flex-wrap gap-1.5">
              <Button type="button" size="sm" variant="secondary" className="h-6 px-2 text-2xs" onClick={() => onOpenDayLedger(point.trading_date, "fills")}>
                当日成交
              </Button>
              <Button type="button" size="sm" variant="secondary" className="h-6 px-2 text-2xs" onClick={() => onOpenDayLedger(point.trading_date, "positions")}>
                当日持仓
              </Button>
              <Button type="button" size="sm" variant="secondary" className="h-6 px-2 text-2xs" onClick={() => onOpenDayTrace(point.trading_date)}>
                追溯轮次
              </Button>
            </div>
          )
        }
      />
      {point ? (
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 px-4 py-3 text-xs sm:grid-cols-4">
          {[
            ["日终总资产", `${yuan(point.total_equity)} 元`],
            ["单位净值", roundDecimal(point.nav, 4)],
            ["当日总盈亏", money(point.daily_pnl)],
            ["当日收益率", percent(point.daily_return)],
            ["水下回撤", maxDrawdownPercent(point.drawdown)],
            ["总仓位占比", unsignedRatioPercent(point.exposure.position_ratio)],
            ["持仓只数 / 现金", `${point.holding_count} 只 / ${yuan(point.cash)} 元`],
            ["当日成交 / 费用", `${point.fill_count} 笔 / ${yuan(point.fee_amount)} 元`],
          ].map(([label, val]) => (
            <div key={String(label)} className="min-w-0">
              <dt className="text-2xs text-faint">{label}</dt>
              <dd className="mt-0.5 truncate font-mono font-medium text-foreground tabular-nums">{val}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className={note}>暂无交易日净值记录。</p>
      )}
    </Card>
  );
}

type RiskMetric = { label: string; value: ReactNode; sub?: ReactNode };

function RiskMetrics({ items }: { items: RiskMetric[] }) {
  return (
    <Card className="flex-none overflow-hidden">
      <dl className="grid grid-cols-2 gap-y-3 py-3 sm:grid-cols-4 xl:grid-cols-[repeat(5,minmax(0,1fr))_minmax(0,1.3fr)_minmax(0,1.45fr)]">
        {items.map(({ label, value, sub }, i) => (
          <div
            key={label}
            className={cn("min-w-0 px-4", i > 0 && "xl:border-l xl:border-border-soft")}
          >
            <dt className="text-2xs text-muted-foreground">{label}</dt>
            <dd className="mt-1 font-mono text-[15px] leading-5 font-semibold text-foreground tabular-nums">{value}</dd>
            {sub && (
              <dd className="mt-0.5 font-mono text-2xs break-words text-faint tabular-nums">{sub}</dd>
            )}
          </div>
        ))}
      </dl>
    </Card>
  );
}

type Drawdown = BacktestScopePerformance["risk"]["drawdowns"][number];

function DrawdownCard({
  data,
  drawdowns,
  selectedDate,
  onSelectDate,
  onPeriod,
}: {
  data: readonly BacktestEquityPoint[];
  drawdowns: readonly Drawdown[];
  selectedDate: string | null;
  onSelectDate: (date: string) => void;
  onPeriod: (period: AnalysisPeriod) => void;
}) {
  const [rowHover, setRowHover] = useState<number | null>(null);
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  const chartHit = hoverDate
    ? drawdowns.findIndex(
        (d) => hoverDate >= d.start_date && (d.recovery_date == null || hoverDate < d.recovery_date),
      )
    : -1;
  const active = rowHover ?? (chartHit >= 0 ? chartHit : null);
  const columns = ["峰值日", "谷底", "修复日", "水下交易日", "深度", "峰谷损失（元）", ""];

  return (
    <Card className="flex min-h-0 flex-col overflow-hidden xl:col-span-7">
      <CardHeader title="回撤区间" hint="按深度列出最深五段，并补入最长段与当前未修复段" />
      <div className="flex h-[190px] flex-col xl:h-auto xl:min-h-[120px] xl:flex-1">
        <BacktestDrawdownChart
          data={data}
          fill
          bands={drawdowns}
          activeBand={active}
          hoverDate={hoverDate}
          onHoverDate={setHoverDate}
          selectedDate={selectedDate}
          onSelectDate={onSelectDate}
        />
      </div>
      {drawdowns.length === 0 ? (
        <p className={cn(note, "border-t border-border-soft")}>区间内没有低于前期峰值的交易日</p>
      ) : (
        <div className="flex-none overflow-x-auto border-t border-border-soft">
          <DataTable aria-label="回撤区间" className={dense}>
            <DataTableHeader>
              <tr>
                {columns.map((column, i) => (
                  <DataTableHead key={i} numeric={i >= 3}>
                    {column || <span className="sr-only">下钻</span>}
                  </DataTableHead>
                ))}
              </tr>
            </DataTableHeader>
            <DataTableBody>
              {drawdowns.map((d, i) => (
                <DataTableRow
                  key={`${d.peak_date}-${d.start_date}`}
                  className={cn(i === active && "bg-loss/[.07] hover:bg-loss/[.07]")}
                  onMouseEnter={() => setRowHover(i)}
                  onMouseLeave={() => setRowHover(null)}
                  onFocus={() => setRowHover(i)}
                  onBlur={() => setRowHover(null)}
                >
                  <DataTableCell className="font-mono tabular-nums">
                    {d.initial_peak ? <span className="font-sans">初始本金</span> : d.peak_date}
                  </DataTableCell>
                  <DataTableCell className="font-mono tabular-nums">{d.trough_date}</DataTableCell>
                  <DataTableCell className="font-mono tabular-nums">
                    {d.recovery_date ?? <span className="font-sans text-warn-fg">未修复</span>}
                  </DataTableCell>
                  <DataTableCell numeric>
                    <span className="inline-flex items-center gap-1.5">
                      {d.is_longest && <Badge tone="mute">最长</Badge>}
                      {d.underwater_days}
                    </span>
                  </DataTableCell>
                  <DataTableCell numeric>
                    <span className="font-semibold text-loss-fg">{maxDrawdownPercent(d.depth)}</span>
                  </DataTableCell>
                  <DataTableCell numeric>{yuan(d.loss_amount)}</DataTableCell>
                  <DataTableCell numeric>
                    <button
                      type="button"
                      className={cn(link, "font-sans")}
                      aria-label={`查看 ${d.start_date} 至 ${d.trough_date} 的收益归因`}
                      onClick={() => onPeriod({ start_date: d.start_date, end_date: d.trough_date })}
                    >
                      归因
                      <LinkArrow />
                    </button>
                  </DataTableCell>
                </DataTableRow>
              ))}
            </DataTableBody>
          </DataTable>
        </div>
      )}
    </Card>
  );
}

export function BacktestRiskView({
  detail,
  scope,
  selectedDate,
  onSelectDate,
  onPeriod,
}: {
  detail: BacktestReportDetail;
  scope: BacktestScopePerformance;
  selectedDate: string | null;
  onSelectDate: (date: string) => void;
  onPeriod: (period: AnalysisPeriod) => void;
}) {
  const { risk, metrics } = scope;
  const rolling60 = risk.rolling;
  const rolling20 = risk.rolling_short ?? [];
  const defaultRollingWindow: 20 | 60 = rolling60.length === 0 ? 20 : 60;
  const [rollingWindow, setRollingWindow] = useState<20 | 60 | null>(null);
  useEffect(() => {
    setRollingWindow(null);
  }, [detail.summary.report_id, scope.scope_id]);
  const activeRollingWindow: 20 | 60 = rollingWindow ?? defaultRollingWindow;
  const activeRollingData = activeRollingWindow === 20 ? rolling20 : rolling60;
  const worstMonth = risk.worst_month;
  const lastPoint = scope.equity_curve.at(-1);
  const longest = risk.drawdowns.find((d) => d.is_longest);
  const open = risk.drawdowns.find((d) => d.recovery_date == null);
  const currentDd = lastPoint ? Number(lastPoint.drawdown) : NaN;
  const downsideText =
    risk.downside_volatility != null && risk.downside_volatility !== ""
      ? unsignedRatioPercent(risk.downside_volatility)
      : "—";

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="flex flex-col gap-3 p-3.5 sm:p-4 xl:h-full xl:min-h-[560px]">
        <IntradayNotice detail={detail} />
        <RiskMetrics
          items={[
            {
              label: "最大回撤",
              value: <span className="text-loss-fg">{maxDrawdownPercent(metrics.max_drawdown)}</span>,
              sub:
                metrics.max_drawdown_peak_date && metrics.max_drawdown_trough_date
                  ? `${metrics.max_drawdown_peak_date.slice(5)} → ${metrics.max_drawdown_trough_date.slice(5)}`
                  : undefined,
            },
            {
              label: "当前回撤",
              value: lastPoint ? (
                <span className={currentDd < 0 ? "text-loss-fg" : undefined}>
                  {maxDrawdownPercent(lastPoint.drawdown)}
                </span>
              ) : (
                "—"
              ),
              sub: !lastPoint
                ? undefined
                : open
                  ? `${open.start_date.slice(5)} 起 ${open.underwater_days} 个交易日`
                  : currentDd < 0
                    ? "未修复"
                    : "处于峰值",
            },
            {
              label: "最长水下",
              value: longest ? `${longest.underwater_days} 个交易日` : "—",
              sub: longest
                ? `${longest.start_date.slice(5)} → ${longest.recovery_date ? longest.recovery_date.slice(5) : "未修复"}`
                : "未出现回撤",
            },
            {
              label: "年化波动率",
              value: unsignedRatioPercent(risk.annualized_volatility),
              sub: `下行波动 ${downsideText}`,
            },
            {
              label: "完整月份胜率",
              value: risk.complete_months > 0 ? unsignedRatioPercent(risk.monthly_win_rate) : "暂无完整月份",
              sub: risk.complete_months > 0 ? `${risk.positive_months} / ${risk.complete_months} 个月盈利` : undefined,
            },
            {
              label: "最差完整月",
              value: worstMonth ? percent(worstMonth.return_rate) : "—",
              sub: worstMonth ? (
                <button
                  type="button"
                  className={link}
                  onClick={() => onPeriod({ start_date: worstMonth.start_date, end_date: worstMonth.end_date })}
                >
                  {worstMonth.start_date.slice(0, 7)} · {money(worstMonth.pnl)} 元
                  <LinkArrow />
                </button>
              ) : undefined,
            },
            {
              label: "最差单日",
              value: risk.worst_day_date ? percent(risk.worst_day_return) : "—",
              sub: risk.worst_day_date ? (
                <button
                  type="button"
                  className={link}
                  onClick={() => onPeriod({ start_date: risk.worst_day_date!, end_date: risk.worst_day_date! })}
                >
                  {risk.worst_day_date} · {money(risk.worst_day_pnl)} 元
                  <LinkArrow />
                </button>
              ) : undefined,
            },
          ]}
        />

        {detail.benchmark_carried_days.length > 0 && (
          <details className="flex-none rounded-lg border border-border-soft bg-card px-4 py-2 text-xs text-muted-foreground">
            <summary className="cursor-pointer text-warn-fg">基准沿用前值 {detail.benchmark_carried_days.length} 日</summary>
            <p className="mt-1 font-mono text-2xs">{detail.benchmark_carried_days.join("、")}</p>
          </details>
        )}

        <div className="grid grid-cols-1 gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-12 xl:grid-rows-1">
          <DrawdownCard
            data={scope.equity_curve}
            drawdowns={risk.drawdowns}
            selectedDate={selectedDate}
            onSelectDate={onSelectDate}
            onPeriod={onPeriod}
          />
          <Card className="flex min-h-0 flex-col overflow-hidden xl:col-span-5">
            <CardHeader
              title={`滚动 ${activeRollingWindow} 个交易日`}
              hint={`每个点为截至当日的 ${activeRollingWindow} 个交易日窗口`}
              aside={
                <ToggleGroup
                  value={[String(activeRollingWindow)]}
                  onValueChange={(vals) => {
                    const next = vals[0];
                    if (next === "20" || next === "60") setRollingWindow(Number(next) as 20 | 60);
                  }}
                  aria-label="滚动窗口切换"
                >
                  <ToggleGroupItem value="20" className="h-6 px-2 text-2xs">
                    20 日
                  </ToggleGroupItem>
                  <ToggleGroupItem value="60" className="h-6 px-2 text-2xs">
                    60 日
                  </ToggleGroupItem>
                </ToggleGroup>
              }
            />
            {activeRollingData.length === 0 ? (
              <p className={note}>已收盘交易日不足 {activeRollingWindow} 天，暂无完整窗口</p>
            ) : (
              <div className="flex h-[260px] flex-col xl:h-auto xl:min-h-0 xl:flex-1">
                <BacktestRollingChart data={activeRollingData} windowDays={activeRollingWindow} fill minHeight={220} />
              </div>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}

export function BacktestCalendarView({
  detail,
  scope,
  selectedDate,
  onSelectDate,
  onPeriod,
  onOpenDayLedger,
  onOpenDayTrace,
}: {
  detail: BacktestReportDetail;
  scope: BacktestScopePerformance;
  selectedDate: string | null;
  onSelectDate: (date: string) => void;
  onPeriod: (period: AnalysisPeriod) => void;
  onOpenDayLedger: (date: string, tab: "fills" | "positions") => void;
  onOpenDayTrace: (date: string) => void;
}) {
  const { risk } = scope;
  const [granularity, setGranularity] = useState<"month" | "year">("month");
  const annual = granularity === "year";
  const selectedPoint = selectedDate
    ? scope.equity_curve.find((pt) => pt.trading_date === selectedDate)
    : undefined;
  const lastPoint = scope.equity_curve.at(-1);

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="flex flex-col gap-3 p-3.5 sm:p-4 xl:h-full xl:min-h-[560px]">
        <IntradayNotice detail={detail} />
        <div className="grid grid-cols-1 gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-[minmax(0,1fr)_minmax(460px,46%)] xl:grid-rows-1 2xl:grid-cols-[minmax(0,1fr)_660px]">
          <div className="flex min-h-0 flex-col gap-3">
            <Card className="flex min-h-0 flex-col overflow-hidden xl:flex-1">
              <CardHeader
                title={`交易日历 · ${scope.name}`}
                aside={<CalendarLegend />}
                hint="颜色深浅按当日总盈亏，点击格子查看当日详情，再次点击取消"
              />
              <div className="min-h-0 flex-1 overflow-y-auto">
                <CalendarHeatmapPanel
                  mode="total"
                  compact
                  data={scope.equity_curve}
                  monthly={risk.monthly_returns}
                  selectedDate={selectedDate}
                  onSelectDate={onSelectDate}
                />
              </div>
            </Card>
            <DayDetail
              point={selectedPoint ?? lastPoint}
              selected={Boolean(selectedPoint)}
              onOpenDayLedger={onOpenDayLedger}
              onOpenDayTrace={onOpenDayTrace}
            />
          </div>

          <ScrollTableCard
            dense
            title={annual ? "年度收益" : "月度收益"}
            aside={
              <ToggleGroup
                value={[granularity]}
                onValueChange={(vals) => {
                  const next = vals[0] as "month" | "year" | undefined;
                  if (next) setGranularity(next);
                }}
                aria-label="分期收益粒度切换"
              >
                <ToggleGroupItem value="month" className="h-6 px-2.5 text-2xs">
                  按月
                </ToggleGroupItem>
                <ToggleGroupItem value="year" className="h-6 px-2.5 text-2xs">
                  按年
                </ToggleGroupItem>
              </ToggleGroup>
            }
            columns={["期间", "交易日", "盈亏（元）", "收益率", "基准", "超额", "费用（元）"]}
            data={[...(annual ? risk.yearly_returns : risk.monthly_returns)].reverse()}
            pageSize={24}
            cells={(p) => [
              <span className="inline-flex items-center gap-1.5">
                <button
                  type="button"
                  className={cn(link, "font-mono")}
                  title={`${p.start_date} ~ ${p.end_date}`}
                  aria-label={`查看 ${p.start_date} 至 ${p.end_date} 的收益归因`}
                  onClick={() => onPeriod({ start_date: p.start_date, end_date: p.end_date })}
                >
                  {p.start_date.slice(0, annual ? 4 : 7)}
                  <LinkArrow />
                </button>
                {p.partial && (
                  <span className="text-2xs text-warn-fg" title={`实际区间 ${p.start_date} ~ ${p.end_date}`}>
                    部分
                  </span>
                )}
              </span>,
              p.trading_days,
              money(p.pnl),
              percent(p.return_rate),
              percent(p.benchmark_return),
              percent(p.excess_return),
              yuan(p.fees),
            ]}
          />
        </div>
      </div>
    </div>
  );
}

export function BacktestAttributionView({
  detail,
  scope,
  period,
  onPeriodChange,
  onLedger,
}: {
  detail: BacktestReportDetail;
  scope: BacktestScopePerformance;
  period?: AnalysisPeriod;
  onPeriodChange: (next: AnalysisPeriod | undefined) => void;
  onLedger: (filter: LedgerFilter, unit?: string) => void;
}) {
  const unit = scope.unit_config?.unit_id;
  const [startInput, setStartInput] = useState(period?.start_date ?? detail.summary.start_date);
  const [endInput, setEndInput] = useState(period?.end_date ?? detail.summary.end_date);
  const [groupMode, setGroupMode] = useState<"unit" | "node">("unit");

  useEffect(() => {
    setStartInput(period?.start_date ?? detail.summary.start_date);
    setEndInput(period?.end_date ?? detail.summary.end_date);
  }, [period?.start_date, period?.end_date, detail.summary.start_date, detail.summary.end_date]);

  const result = useQuery(
    backtestAttributionQueryOptions(detail.summary.report_id, { ...period, unit_id: unit }),
  );
  if (result.isError) {
    return (
      <div className="p-4">
        <ErrorBanner error={result.error} />
      </div>
    );
  }
  const data = result.data;
  if (!data) return <p className={note}>正在核对区间持仓与账本…</p>;

  const range = { start_date: data.start_date, end_date: data.end_date };
  const names = new Map(detail.locked_config.units.map((u) => [u.unit_id, u.name]));
  const fullCols = ["净贡献", "占期初", "已实现", "浮盈变动", "分红", "已含费用", "成交额", "期末市值"];
  const fullVals = (row: (typeof data.by_unit)[number]) => [
    money(row.total_pnl),
    percent(row.contribution),
    money(row.realized_pnl),
    money(row.unrealized_change),
    yuan(row.dividends),
    yuan(row.fees),
    yuan(row.turnover),
    yuan(row.ending_value),
  ];

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="flex flex-col gap-3 p-3.5 sm:p-4 xl:h-full xl:min-h-[520px]">
        <Card className="flex flex-none flex-wrap items-center justify-between gap-3 px-4 py-2.5">
          <dl className="flex flex-wrap gap-x-5 gap-y-1.5 text-xs">
            <div>
              <dt className="text-2xs text-muted-foreground">归因区间</dt>
              <dd className="mt-0.5 font-mono text-[13px] font-semibold tabular-nums">
                {data.start_date} — {data.end_date}
              </dd>
            </div>
            <div>
              <dt className="text-2xs text-muted-foreground">期初资产（元）</dt>
              <dd className="mt-0.5 font-mono text-[13px] font-semibold tabular-nums">
                {yuan(data.opening_equity)}
              </dd>
            </div>
            <div>
              <dt className="text-2xs text-muted-foreground">区间盈亏（元）</dt>
              <dd className="mt-0.5 font-mono text-[13px] font-semibold tabular-nums">
                {money(data.total_pnl)}
              </dd>
            </div>
            <div>
              <dt className="text-2xs text-muted-foreground">盈 / 亏证券</dt>
              <dd className="mt-0.5 font-mono text-[13px] font-semibold tabular-nums">
                {data.positive_security_count ?? 0} / {data.negative_security_count ?? 0} 只
              </dd>
            </div>
            <div>
              <dt className="text-2xs text-muted-foreground">剔除首只盈利股</dt>
              <dd className="mt-0.5 flex items-baseline gap-1.5 font-mono text-[13px] font-semibold tabular-nums">
                {money(data.ex_top_one_pnl)}
                <span className="text-2xs font-medium">
                  {data.ex_top_one_return != null ? percent(data.ex_top_one_return) : "—"}
                </span>
              </dd>
            </div>
            <div>
              <dt className="text-2xs text-muted-foreground">剔除前三盈利股</dt>
              <dd className="mt-0.5 flex items-baseline gap-1.5 font-mono text-[13px] font-semibold tabular-nums">
                {money(data.ex_top_three_pnl)}
                <span className="text-2xs font-medium">
                  {data.ex_top_three_return != null ? percent(data.ex_top_three_return) : "—"}
                </span>
              </dd>
            </div>
          </dl>

          <form
            className="flex flex-wrap items-center gap-1.5"
            onSubmit={(e) => {
              e.preventDefault();
              if (startInput && endInput && startInput <= endInput) {
                onPeriodChange({ start_date: startInput, end_date: endInput });
              }
            }}
          >
            <Input
              type="date"
              aria-label="归因开始日期"
              value={startInput}
              min={detail.summary.start_date}
              max={detail.summary.end_date}
              onChange={(e) => setStartInput(e.target.value)}
              className="h-7 w-34 font-mono text-xs tabular-nums"
            />
            <span className="text-2xs text-faint">至</span>
            <Input
              type="date"
              aria-label="归因结束日期"
              value={endInput}
              min={detail.summary.start_date}
              max={detail.summary.end_date}
              onChange={(e) => setEndInput(e.target.value)}
              className="h-7 w-34 font-mono text-xs tabular-nums"
            />
            <Button type="submit" size="sm" variant="secondary" className="h-7 px-2.5 text-xs">
              应用区间
            </Button>
            {period && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-7 px-2 text-xs text-primary"
                onClick={() => onPeriodChange(undefined)}
              >
                恢复全期
              </Button>
            )}
          </form>
        </Card>

        <div className="grid grid-cols-1 gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-12 xl:grid-rows-1">
          <div className="flex min-h-0 flex-col gap-3 xl:col-span-4">
            <ContributionCard
              className="flex-none"
              title="品种贡献"
              rows={Object.entries(data.by_asset)}
              label={(asset) => (asset === "etf" ? "场内 ETF" : "普通股票")}
            />
            <Card className="flex min-h-0 flex-col overflow-hidden xl:flex-1">
              <CardHeader
                title={groupMode === "unit" ? "单元贡献" : "节点归因"}
                aside={
                  <ToggleGroup
                    value={[groupMode]}
                    onValueChange={(vals) => {
                      const next = vals[0] as "unit" | "node" | undefined;
                      if (next) setGroupMode(next);
                    }}
                    aria-label="归因维度切换"
                  >
                    <ToggleGroupItem value="unit" className="h-6 px-2 text-2xs">
                      单元贡献
                    </ToggleGroupItem>
                    <ToggleGroupItem value="node" className="h-6 px-2 text-2xs">
                      节点归因
                    </ToggleGroupItem>
                  </ToggleGroup>
                }
              />
              {groupMode === "unit" ? (
                <ContributionList
                  ariaLabel="单元贡献"
                  rows={data.by_unit.map((r) => [r.unit_id ?? "", r] as const)}
                  label={(unitId) => (
                    <button type="button" className={link} onClick={() => onLedger(range, unitId)}>
                      {names.get(unitId)}
                      <LinkArrow />
                    </button>
                  )}
                />
              ) : (
                <NodeContributionList rows={data.by_node ?? []} />
              )}
            </Card>
          </div>

          <ScrollTableCard
            className="xl:col-span-8"
            dense
            title="证券贡献"
            aside={<span className="text-2xs text-faint">点击证券查看区间委托</span>}
            footerNote="净贡献 = 卖出已实现盈亏 + 浮盈变动 + 现金分红。费用已计入盈亏，单位为元。"
            columns={["证券", ...fullCols]}
            data={data.by_security}
            cells={(r) => [
              r.security && (
                <button
                  type="button"
                  className={link}
                  onClick={() =>
                    onLedger({ ...range, symbol: `${r.security!.market}.${r.security!.code}` })
                  }
                >
                  <SecurityLabel security={r.security} />
                  <LinkArrow />
                </button>
              ),
              ...fullVals(r),
            ]}
          />
        </div>
      </div>
    </div>
  );
}

const tradeTable = cn(
  "[&_td]:px-1.5 [&_th]:px-1.5 [&_tr>:first-child]:pl-2 [&_tr>:last-child]:pr-2",
  "max-2xl:[&_td]:px-1 max-2xl:[&_th]:px-1 max-2xl:[&_td]:text-2xs",
);

function cycleTime(value: string | null, onTrace?: () => void, traceLabel?: string) {
  if (!value) return "持有中";
  const isIso = value.includes("T");
  const time = isIso ? beijingTime(value) : "";
  const fullText = isIso ? `${value.slice(0, 10)} ${time}` : value;
  const content = isIso ? (
    <>
      {value.slice(2, 10)} {time.slice(0, 5)}
      <span className="max-2xl:hidden">{time.slice(5)}</span>
    </>
  ) : (
    value
  );
  if (onTrace) {
    return (
      <button
        type="button"
        className={cn(link, "font-mono")}
        title={fullText}
        aria-label={traceLabel ? `${traceLabel} ${fullText}` : fullText}
        onClick={onTrace}
      >
        {content}
      </button>
    );
  }
  return <span title={fullText}>{content}</span>;
}

function formatHoldingDays(days: string | null | undefined): string {
  return days != null && days !== "" ? roundDecimal(days, 2) : "—";
}

function holdingDaysPair(winDays: string | null | undefined, lossDays: string | null | undefined): string {
  if ((winDays == null || winDays === "") && (lossDays == null || lossDays === "")) {
    return "—";
  }
  return `${formatHoldingDays(winDays)} / ${formatHoldingDays(lossDays)}`;
}

export interface CycleFillsTarget {
  unitId: string;
  symbol: string;
  startDate: string;
  endDate: string | null;
}

function TradeBreakdown({
  analysis,
  onOpenCycleFills,
  onOpenRunTrace,
}: {
  analysis: BacktestScopePerformance["analysis"];
  onOpenCycleFills?: (target: CycleFillsTarget) => void;
  onOpenRunTrace?: (runId: string, node?: string, symbol?: string) => void;
}) {
  const [view, setView] = useState<"distribution" | "closed" | "holding">("distribution");
  const cycles = analysis.position_cycles;
  if (view === "distribution" || !cycles) {
    return (
      <Card className="flex min-h-0 flex-col overflow-hidden xl:col-span-5">
        <CardHeader
          title="平仓分布"
          aside={cycles && (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="h-7 px-2.5 text-2xs"
              onClick={() => setView(cycles.closed.length ? "closed" : "holding")}
            >
              持仓周期
            </Button>
          )}
        />
        <DistributionPanel distributions={analysis.distributions} batching fill />
        <p className="flex-none border-t border-border-soft bg-inset/35 px-4 py-2 text-2xs text-muted-foreground">
          每笔卖出按实际匹配的买入批次拆分，净卖出款按数量分配至分。持有天数按交易日计算，买入当日记 0 天。
        </p>
      </Card>
    );
  }
  const pair = (first: ReactNode, second: ReactNode) => (
    <>
      <div>{first}</div>
      <div className="text-muted-foreground">{second}</div>
    </>
  );
  return (
    <ScrollTableCard
      key={view}
      className={cn(tradeTable, "xl:col-span-5 [&_td]:h-11 [&_td]:text-2xs")}
      title="持仓周期"
      aside={
        <div className="flex items-center gap-2">
          <ToggleGroup<"closed" | "holding">
            aria-label="持仓周期状态"
            value={[view]}
            onValueChange={([next]) => {
              if (next) setView(next);
            }}
          >
            <ToggleGroupItem value="closed" className="h-[22px] gap-1.5 px-2 text-2xs">
              <span>已结束</span>
              <span className="font-mono text-faint tabular-nums">{cycles.closed.length}</span>
            </ToggleGroupItem>
            <ToggleGroupItem value="holding" className="h-[22px] gap-1.5 px-2 text-2xs">
              <span>持有中</span>
              <span className="font-mono text-faint tabular-nums">{cycles.holding.length}</span>
            </ToggleGroupItem>
          </ToggleGroup>
          <Button
            type="button"
            size="sm"
            variant="secondary"
            className="h-7 px-2.5 text-2xs"
            onClick={() => setView("distribution")}
          >
            平仓分布
          </Button>
        </div>
      }
      columns={["证券/单元", "开仓/清仓", "持有/余量", "买费/卖费", "分红/送转", "已实现"]}
      leftColumns={2}
      data={cycles[view]}
      empty={view === "closed" ? "暂无已结束的持仓周期" : "期末空仓"}
      cells={(row) => {
        const sec = row.position.security;
        const secCode = `${sec.market}${sec.code}`;
        const openRunId = row.open_run_id;
        const closeRunId = row.close_run_id;
        return [
          pair(
            onOpenCycleFills ? (
              <button
                type="button"
                className={cn(link, "font-mono font-semibold")}
                title={`${securityText(row.position)}，点击查看该周期成交明细`}
                onClick={() =>
                  onOpenCycleFills({
                    unitId: row.position.unit_id,
                    symbol: `${sec.market}.${sec.code}`,
                    startDate: row.opened_at.slice(0, 10),
                    endDate: row.closed_at ? row.closed_at.slice(0, 10) : null,
                  })
                }
              >
                {secCode}
              </button>
            ) : (
              <div className="font-mono font-semibold" title={securityText(row.position)}>
                {secCode}
              </div>
            ),
            <div className="max-w-16 truncate 2xl:max-w-24" title={row.unit_name}>{row.unit_name}</div>,
          ),
          pair(
            cycleTime(
              row.opened_at,
              openRunId && onOpenRunTrace
                ? () => onOpenRunTrace(openRunId, row.open_node_id ?? undefined, secCode)
                : undefined,
              "追溯开仓轮次",
            ),
            cycleTime(
              row.closed_at,
              closeRunId && onOpenRunTrace
                ? () => onOpenRunTrace(closeRunId, row.close_node_id ?? undefined, secCode)
                : undefined,
              "追溯清仓轮次",
            ),
          ),
          pair(
            `${row.held_days} 日`,
            <span title={`买入 ${shares(row.bought_shares)} + 送转 ${shares(row.added_shares)} − 卖出 ${shares(row.sold_shares)}`}>
              {shares(row.remaining_shares)}
            </span>,
          ),
          pair(yuan(row.buy_fees), yuan(row.sell_fees)),
          pair(yuan(row.dividends), shares(row.added_shares)),
          pair(money(row.net_pnl), row.return_rate == null ? "—" : percent(row.return_rate)),
        ];
      }}
      footerNote="按单元和证券从空仓起算，开仓日记 0 日。已实现净收益含分红，已扣已售份额的双边费用。"
    />
  );
}

export function BacktestTradesView({
  scope,
  selectedDate,
  onSelectDay,
  onOpenCycleFills,
  onOpenRunTrace,
}: {
  scope: BacktestScopePerformance;
  selectedDate: string | null;
  onSelectDay: (date: string) => void;
  onOpenCycleFills?: (target: CycleFillsTarget) => void;
  onOpenRunTrace?: (runId: string, node?: string, symbol?: string) => void;
}) {
  const { orders, fills, fees, position_cycles: cycles } = scope.analysis;
  const { analysis, equity_curve: curve } = scope;
  const stat = "font-mono font-semibold text-foreground tabular-nums";
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="flex flex-col gap-3 p-3.5 sm:p-4 xl:h-full xl:min-h-[580px]">
        <Card className="flex-none overflow-hidden">
          <OrderStatsPanel stats={orders} />
        </Card>

        <div className="grid flex-none grid-cols-1 gap-3 xl:grid-cols-12">
          <ScrollTableCard
            className={cn(tradeTable, "xl:col-span-6")}
            title="卖出平仓统计"
            columns={["口径", "样本", "胜率", "盈亏比", "利润因子", "均盈亏", "最大盈 / 亏", "连盈 / 亏", "均持有日（盈/亏）"]}
            data={cycles ? [orders, fills, cycles.stats] : [orders, fills]}
            cells={(row) => [
              row === orders ? "卖出原单" : row === fills ? "逐笔成交" : "完整周期",
              row.count,
              unsignedRatioPercent(row.win_rate),
              roundDecimal(row.profit_loss_ratio, 2),
              roundDecimal(row.profit_factor, 2),
              money(row.avg_pnl),
              <span className="whitespace-nowrap max-2xl:flex max-2xl:flex-col">
                {money(row.best_pnl)}<span className="max-2xl:hidden"> / </span>{money(row.worst_pnl)}
              </span>,
              `${row.max_win_streak} / ${row.max_loss_streak}`,
              <span className="whitespace-nowrap">
                {holdingDaysPair(row.avg_win_holding_days, row.avg_loss_holding_days)}
              </span>,
            ]}
          />

          <Card className="flex flex-col overflow-hidden xl:col-span-6">
            <CardHeader
              title="交易费用"
              aside={
                <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                  每万元成交费用 {yuan(fees.fee_turnover_bps)} 元 · 费用占毛利 {unsignedRatioPercent(fees.fee_drag_ratio)}
                </span>
              }
            />
            <DataTable
              aria-label="品种费用 · 按有成交原单累计计费（元）"
              className={tradeTable}
            >
              <DataTableHeader>
                <tr>
                  <DataTableHead>品种</DataTableHead>
                  <DataTableHead numeric>成交额</DataTableHead>
                  <DataTableHead numeric>佣金</DataTableHead>
                  <DataTableHead numeric>印花税</DataTableHead>
                  <DataTableHead numeric>过户费</DataTableHead>
                  <DataTableHead numeric>总费用</DataTableHead>
                  <DataTableHead numeric aria-label="每万元费用">
                    每万元<span className="max-2xl:block">费用</span>
                  </DataTableHead>
                  <DataTableHead numeric aria-label="最低佣金触发率">
                    最低佣金<span className="max-2xl:block">触发率</span>
                  </DataTableHead>
                </tr>
              </DataTableHeader>
              <DataTableBody>
                {scope.analysis.asset_fees.map((row) => (
                  <DataTableRow key={row.asset}>
                    <DataTableCell>{row.asset === "etf" ? "场内 ETF" : "普通股票"}</DataTableCell>
                    <DataTableCell numeric>{yuan(row.fees.total_turnover)}</DataTableCell>
                    <DataTableCell numeric>{yuan(row.commission)}</DataTableCell>
                    <DataTableCell numeric>{yuan(row.stamp_tax)}</DataTableCell>
                    <DataTableCell numeric>{yuan(row.transfer)}</DataTableCell>
                    <DataTableCell numeric>{yuan(row.fees.total_fees)}</DataTableCell>
                    <DataTableCell numeric>{yuan(row.fees.fee_turnover_bps)}</DataTableCell>
                    <DataTableCell numeric>{unsignedRatioPercent(row.fees.min_commission_ratio)}</DataTableCell>
                  </DataTableRow>
                ))}
                {scope.analysis.asset_fees.length !== 1 && (
                  <DataTableRow className="bg-inset/35 font-semibold">
                    <DataTableCell>合计</DataTableCell>
                    <DataTableCell numeric>{yuan(fees.total_turnover)}</DataTableCell>
                    <DataTableCell numeric className="text-faint">—</DataTableCell>
                    <DataTableCell numeric className="text-faint">—</DataTableCell>
                    <DataTableCell numeric className="text-faint">—</DataTableCell>
                    <DataTableCell numeric>{yuan(fees.total_fees)}</DataTableCell>
                    <DataTableCell numeric>{yuan(fees.fee_turnover_bps)}</DataTableCell>
                    <DataTableCell numeric>{unsignedRatioPercent(fees.min_commission_ratio)}</DataTableCell>
                  </DataTableRow>
                )}
              </DataTableBody>
            </DataTable>
          </Card>
        </div>

        <div className="grid grid-cols-1 gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-12 xl:grid-rows-1">
          <TradeBreakdown
            key={scope.scope_id}
            analysis={analysis}
            onOpenCycleFills={onOpenCycleFills}
            onOpenRunTrace={onOpenRunTrace}
          />

          <Card className="flex min-h-[320px] flex-col overflow-hidden xl:col-span-7 xl:min-h-0">
            <CardHeader
              title="仓位与集中度"
              hint="点击曲线任一交易日查看当日持仓"
              aside={
                <dl className="flex flex-wrap justify-end gap-x-4 gap-y-1 text-2xs">
                  {[
                    ["平均仓位", unsignedRatioPercent(analysis.average_position)],
                    ["最高仓位", unsignedRatioPercent(analysis.maximum_position)],
                    ["收盘空仓", `${analysis.cash_days} 日`],
                    ["期末异常估值占总资产", unsignedRatioPercent(analysis.unsettled_ratio)],
                    ["现金核对差异", `${curve.filter((p) => Number(p.cash_flow.difference) !== 0).length} 日`],
                  ].map(([label, value]) => (
                    <div key={label} className="flex items-baseline gap-1.5">
                      <dt className="text-faint">{label}</dt>
                      <dd className={stat}>{value}</dd>
                    </div>
                  ))}
                </dl>
              }
            />
            <BacktestPositionChart data={curve} fill selectedDate={selectedDate} onSelectDate={onSelectDay} />
          </Card>
        </div>
      </div>
    </div>
  );
}

export function BacktestCapitalView({
  scope,
  trace,
  selectedDate,
  onSelectDay,
}: {
  scope: BacktestScopePerformance;
  trace: DecisionTrace;
  selectedDate: string | null;
  onSelectDay: (date: string, tab: "positions" | "fills", side?: "buy" | "sell") => void;
}) {
  const [view, setView] = useState<"position" | "cash" | "limits">("position");
  const dates = [...scope.equity_curve].reverse();
  const unitId = scope.scope_id === "portfolio" ? undefined : scope.scope_id;
  const day = (date: string) => (
    <button
      type="button"
      className={link}
      aria-pressed={selectedDate === date}
      onClick={() => onSelectDay(date, view === "position" ? "positions" : "fills")}
    >
      {date}
      <LinkArrow />
    </button>
  );
  const turnover = (date: string, side: "buy" | "sell", amount: string) => (
    Number(amount) > 0 ? (
      <button type="button" className={link} onClick={() => onSelectDay(date, "fills", side)}>
        {yuan(amount)}
      </button>
    ) : yuan(amount)
  );
  const tabs = (
    <ToggleGroup
      value={[view]}
      onValueChange={([next]) => {
        if (next === "position" || next === "cash" || next === "limits") setView(next);
      }}
      aria-label="仓位与现金切换"
    >
      <ToggleGroupItem value="position" className="h-6 px-2.5 text-2xs">仓位与集中度</ToggleGroupItem>
      <ToggleGroupItem value="cash" className="h-6 px-2.5 text-2xs">每日现金核对</ToggleGroupItem>
      <ToggleGroupItem value="limits" className="h-6 px-2.5 text-2xs">仓位事件</ToggleGroupItem>
    </ToggleGroup>
  );
  return (
    <div className="flex min-h-0 flex-1 flex-col p-3.5 sm:p-4">
      {view === "limits" ? (
        <LimitDecisions trace={trace} unitId={unitId} aside={tabs} />
      ) : (
        <ScrollTableCard
          title={view === "position" ? "每日仓位与集中度" : "每日现金核对"}
          pageSize={50}
          dense
          aside={tabs}
          footerNote={view === "position"
            ? "点击日期查看当日持仓。不可卖数量按股票股数和 ETF 份数分别统计。"
            : "实际减复算 = 日终现金 −（日初现金 + 卖出 − 买入 + 分红 − 费用）。点击日期查看当日成交，点击买卖金额按方向查看。"}
          columns={view === "position"
            ? ["日期", "持仓只数", "总仓位", ...(unitId ? ["当日上限"] : []), "最大单只", "前三只", "不可卖股 / 份", "不可卖市值", "现金", "总资产"]
            : ["日期", "日初现金", "卖出", "买入", "分红", "费用", "日终现金", "实际减复算"]}
          data={dates}
          cells={
            view === "position"
              ? ({ trading_date, exposure, holding_count, cash, total_equity }) => [
                  day(trading_date),
                  holding_count,
                  unsignedRatioPercent(exposure.position_ratio),
                  ...(unitId ? [unsignedRatioPercent(exposure.position_limit)] : []),
                  unsignedRatioPercent(exposure.largest_ratio),
                  unsignedRatioPercent(exposure.top_three_ratio),
                  [shares(exposure.restricted_stocks), shares(exposure.restricted_etfs)].join(" / "),
                  yuan(exposure.restricted_value),
                  yuan(cash),
                  yuan(total_equity),
                ]
              : ({ trading_date, cash_flow: flow, fee_amount, cash }) => [
                  day(trading_date),
                  yuan(flow.opening_cash),
                  turnover(trading_date, "sell", flow.sales),
                  turnover(trading_date, "buy", flow.purchases),
                  yuan(flow.dividends),
                  yuan(fee_amount),
                  yuan(cash),
                  money(flow.difference),
                ]
          }
        />
      )}
    </div>
  );
}
