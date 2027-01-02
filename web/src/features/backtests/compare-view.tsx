import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { ArrowLeft, BarChart3, GitCompareArrows } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";

import { BACKTEST_TOPICS, queryKeys } from "@/shared/api/queries";
import {
  api,
  type BacktestAlignedComparisonPoint,
  type BacktestComparisonResponse,
  type BacktestMetricComparisonRow,
  type ComparedBacktestReport,
} from "@/shared/api/resources";
import { useChartDateAxis, useChartSize, type ChartHoverSync } from "@/shared/components/chart-date-axis";
import { SecurityLabel } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { PaginationBar, paginateItems, usePagination } from "@/shared/ui/pagination";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Skeleton } from "@/shared/ui/skeleton";
import { Switch } from "@/shared/ui/switch";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";
import { HelpTip } from "@/shared/ui/tooltip";
import { compareDecimal, parseSignedDecimal, subtractDecimal } from "@/shared/lib/decimal";
import { UNKNOWN, roundDecimal, shares, yuan } from "@/shared/lib/format";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { useOrigin } from "@/shared/lib/return-link";
import type { BacktestCompareTab } from "@/shared/lib/search";
import { cn } from "@/shared/lib/utils";
import { SidePill } from "@/features/trading-desk/plans/helpers";

import {
  CUSTOM_ETF_OPTION,
  MAX_COMPARE,
  comparisonTarget,
  formatBenchmarkSecurity,
  getBenchmarkIndexOptions,
  maxDrawdownPercent,
  pnlToneClass,
  resolveCustomEtfBenchmark,
  securityBenchmarkToken,
  signedRatioPercent,
  unsignedRatioPercent,
} from "./helpers";
import { niceTicks } from "./charts";
import { ComparisonPicker } from "./comparison-picker";

interface SeriesStyle {
  readonly stroke: string;
  readonly dotClass: string;
  readonly dash?: string;
}

const REPORT_SERIES_PALETTE: readonly SeriesStyle[] = [
  { stroke: "var(--chart-series-1)", dotClass: "bg-chart-series-1" },
  { stroke: "var(--chart-series-2)", dotClass: "bg-chart-series-2" },
  { stroke: "var(--chart-series-3)", dotClass: "bg-chart-series-3" },
  { stroke: "var(--chart-series-4)", dotClass: "bg-chart-series-4", dash: "6 2.5" },
  { stroke: "var(--chart-series-5)", dotClass: "bg-chart-series-5", dash: "2.5 2.5" },
];

const FALLBACK_CHART_W = 680;
const FALLBACK_NAV_H = 260;
const FALLBACK_DD_H = 160;
const PAD_L = 56;
const PAD_R = 16;
const PAD_T = 12;
const PAD_B_LABELS = 24;
const PAD_B_COMPACT = 10;
const LOG_NAV_FLOOR = 0.01;

function logTicks(min: number, max: number): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max) || min <= 0 || max <= min) return [min];
  if (max / min < 2.5) return niceTicks(min, max, 5);
  const ticks: number[] = [];
  const startExp = Math.floor(Math.log10(min));
  const endExp = Math.ceil(Math.log10(max));
  for (let exp = startExp; exp <= endExp; exp += 1) {
    const base = 10 ** exp;
    for (const mult of [1, 2, 5]) {
      const val = mult * base;
      if (val >= min && val <= max) ticks.push(val);
    }
  }
  return ticks.length >= 2 ? ticks : niceTicks(min, max, 5);
}

function reportLabels(reports: readonly ComparedBacktestReport[]): string[] {
  if (reports.some((report) => report.scope_id !== "portfolio")) {
    const scopes = reports.map((report) => report.scope_name);
    if (new Set(scopes).size === scopes.length) return scopes;
    const names = reports.map(comparisonName);
    if (new Set(names).size === names.length) return names;
    return names.map((name, i) => `#${i + 1} ${name}`);
  }
  const ranges = reports.map((r) => `${r.summary.start_date} ~ ${r.summary.end_date}`);
  if (new Set(ranges).size === ranges.length) return ranges;
  const names = reports.map((r) => r.summary.name);
  if (new Set(names).size === names.length) return names;
  return ranges.map((range, i) => `#${i + 1} ${range}`);
}

function buildSegmentedSvgPath(
  values: readonly (number | null)[],
  xOf: (idx: number) => number,
  yOf: (val: number) => number,
): string {
  const cmds: string[] = [];
  let inSeg = false;
  for (let i = 0; i < values.length; i += 1) {
    const val = values[i];
    if (val == null || !Number.isFinite(val)) {
      inSeg = false;
      continue;
    }
    cmds.push(`${inSeg ? "L" : "M"} ${xOf(i).toFixed(1)} ${yOf(val).toFixed(1)}`);
    inSeg = true;
  }
  return cmds.join(" ");
}

function comparisonName(report: ComparedBacktestReport) {
  return report.scope_id === "portfolio"
    ? report.summary.name
    : `${report.scope_name} · ${report.summary.name}`;
}

interface ComparisonChartProps {
  labels: readonly string[];
  reports: readonly ComparedBacktestReport[];
  series: readonly BacktestAlignedComparisonPoint[];
  benchmarkLabel: string;
  benchmarkAvailable: boolean;
  logScale?: boolean;
}

function ComparisonCharts(props: ComparisonChartProps) {
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  if (props.series.length === 0) {
    return (
      <EmptyState
        compact
        icon={BarChart3}
        title="尚无对齐日度净值序列"
        description="所选回测报告生成日度收盘快照后，将在此叠加绘制单位净值与对比基准曲线"
        className="min-h-[240px] flex-1"
      />
    );
  }
  const sync = { hoverDate, onHoverDate: setHoverDate };
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ComparisonChart
        {...props}
        {...sync}
        mode="nav"
        logScale={props.logScale}
        dateLabels={false}
        fallbackHeight={FALLBACK_NAV_H}
        className="min-h-[200px] flex-[1.55]"
      />
      <ComparisonChart
        {...props}
        {...sync}
        mode="drawdown"
        logScale={false}
        dateLabels
        fallbackHeight={FALLBACK_DD_H}
        className="min-h-[140px] flex-1 border-t border-border-soft"
      />
    </div>
  );
}

function ComparisonChart({
  reports,
  labels,
  series,
  benchmarkLabel,
  benchmarkAvailable,
  logScale = false,
  mode,
  dateLabels = true,
  fallbackHeight,
  className,
  hoverDate,
  onHoverDate,
}: ComparisonChartProps &
  ChartHoverSync & {
    mode: "nav" | "drawdown";
    dateLabels?: boolean;
    fallbackHeight: number;
    className?: string;
  }) {
  const [chartRef, size] = useChartSize(FALLBACK_CHART_W, fallbackHeight);
  const chartW = size.width;
  const chartH = Math.max(88, size.height);
  const padB = dateLabels ? PAD_B_LABELS : PAD_B_COMPACT;
  const { xOf, activeIdx, axis, onMouseLeave } = useChartDateAxis({
    data: series,
    left: PAD_L,
    width: chartW - PAD_L - PAD_R,
    height: chartH,
    labels: dateLabels,
    hoverDate,
    onHoverDate,
  });
  const drawdown = mode === "drawdown";
  const useLog = !drawdown && logScale;
  const field = drawdown ? "drawdown_by_report" : "nav_by_report";
  const baseline = drawdown ? 0 : 1;
  const parsed = useMemo(() => {
    const benchVals = series.map((pt) =>
      !drawdown && benchmarkAvailable && pt.benchmark_nav != null ? Number(pt.benchmark_nav) : null,
    );
    const reportVals = new Map<string, (number | null)[]>();
    for (const rep of reports) {
      const rid = rep.comparison_id;
      reportVals.set(
        rid,
        series.map((pt) => {
          const raw = pt[field][rid];
          return raw != null ? Number(raw) : null;
        }),
      );
    }
    return { benchVals, reportVals };
  }, [benchmarkAvailable, drawdown, field, reports, series]);

  const plotH = Math.max(24, chartH - PAD_T - padB);

  const allVals: number[] = [baseline];
  for (const v of parsed.benchVals) {
    if (v != null && Number.isFinite(v)) allVals.push(v);
  }
  for (const arr of parsed.reportVals.values()) {
    for (const v of arr) {
      if (v != null && Number.isFinite(v)) allVals.push(v);
    }
  }

  let yMin: number;
  let yMax: number;
  let yOf: (val: number) => number;
  if (useLog) {
    const posVals = allVals.filter((v) => v > 0);
    const rawMin = Math.max(LOG_NAV_FLOOR, Math.min(...posVals));
    const rawMax = Math.max(LOG_NAV_FLOOR, Math.max(...posVals));
    const rawLogMin = Math.log(rawMin);
    const rawLogMax = Math.log(rawMax);
    const logRange = rawLogMax - rawLogMin;
    const logPad = logRange > 0 ? logRange * 0.06 : 0.04;
    yMin = Math.max(LOG_NAV_FLOOR, Math.exp(rawLogMin - logPad));
    yMax = Math.max(yMin * 1.01, Math.exp(rawLogMax + logPad));
    const logMin = Math.log(yMin);
    const logMax = Math.log(yMax);
    const logSpan = logMax - logMin || 0.04;
    yOf = (val: number) => PAD_T + ((logMax - Math.log(Math.max(LOG_NAV_FLOOR, val))) / logSpan) * plotH;
  } else {
    const rawMin = Math.min(...allVals);
    const rawMax = Math.max(...allVals);
    const span = rawMax - rawMin || 0.04;
    const pad = span * 0.06;
    yMin = drawdown ? Math.max(-1, rawMin - pad) : Math.max(0, rawMin - pad);
    yMax = drawdown ? 0 : rawMax + pad;
    const ySpan = yMax - yMin || 0.04;
    yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;
  }

  const filterPlotValues = (vals: readonly (number | null)[]) =>
    useLog ? vals.map((v) => (v != null && Number.isFinite(v) && v > 0 ? v : null)) : vals;
  const benchPlotVals = filterPlotValues(parsed.benchVals);
  const benchPath = buildSegmentedSvgPath(benchPlotVals, xOf, yOf);

  const tickCount = Math.max(3, Math.round(plotH / 48));
  const rawTicks = useLog ? logTicks(yMin, yMax) : niceTicks(yMin, yMax, tickCount);
  const baseY = yOf(baseline);
  const yTicks = [
    ...rawTicks.filter((val) => Math.abs(yOf(val) - baseY) > plotH * 0.08),
    baseline,
  ];
  const tickDigits = yMax - yMin < 0.2 ? 3 : 2;
  const activePoint = series[activeIdx]!;

  return (
    <div className={cn("flex min-h-0 min-w-0 flex-col", className)}>
      <div className="flex flex-none flex-wrap items-center gap-x-3 gap-y-1 border-b border-border-soft bg-inset/45 px-3.5 py-1.5 text-xs tabular-nums">
        <span className="font-semibold text-foreground">{drawdown ? "回撤" : "净值"}</span>
        <span className="font-mono font-semibold text-foreground">{activePoint.trading_date}</span>
        {reports.map((rep, idx) => {
          const rid = rep.comparison_id;
          const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
          const value = activePoint[field][rid];
          return (
            <span key={rid} className="inline-flex items-center gap-1.5 text-muted-foreground">
              <i aria-hidden className={cn("size-2 flex-none rounded-full", style.dotClass)} />
              <span title={comparisonName(rep)} className="max-w-[120px] truncate text-2xs">
                {labels[idx]}
              </span>
              <b className="font-mono text-xs font-semibold text-foreground">
                {value == null ? "—" : drawdown ? maxDrawdownPercent(value) : roundDecimal(value, 4)}
              </b>
            </span>
          );
        })}
        {!drawdown && (
          <span className="inline-flex items-center gap-1.5 text-muted-foreground">
            <i aria-hidden className="h-0.5 w-2.5 flex-none bg-info" />
            <span className="text-2xs">基准 {benchmarkLabel}</span>
            <b className="font-mono text-xs font-semibold text-foreground">
              {benchmarkAvailable && activePoint.benchmark_nav != null
                ? roundDecimal(activePoint.benchmark_nav, 4)
                : "未知"}
            </b>
          </span>
        )}
      </div>

      <div ref={chartRef} className="relative min-h-0 flex-1">
        <svg
          role="img"
          aria-label={drawdown ? "回撤叠加对比曲线" : "净值与基准叠加对比曲线"}
          data-scale={useLog ? "log" : "linear"}
          viewBox={`0 0 ${chartW} ${chartH}`}
          width="100%"
          height={chartH}
          className="absolute inset-0 block select-none"
          onMouseLeave={onMouseLeave}
        >
          <g className="pointer-events-none">
            {yTicks.map((tick, idx) => {
              const y = yOf(tick);
              const isBaseline = tick === baseline;
              return (
                <g key={idx}>
                  <line
                    x1={PAD_L}
                    y1={y}
                    x2={chartW - PAD_R}
                    y2={y}
                    stroke={isBaseline ? "var(--border)" : "var(--border-soft)"}
                    strokeWidth={isBaseline ? 1 : 0.75}
                    strokeDasharray={isBaseline ? undefined : "3 3"}
                  />
                  <text
                    x={PAD_L - 8}
                    y={y + 3.5}
                    textAnchor="end"
                    fill="var(--faint)"
                    fontSize="11"
                    fontFamily="var(--font-mono)"
                  >
                    {drawdown ? `${(tick * 100).toFixed(2)}%` : tick.toFixed(tickDigits)}
                  </text>
                </g>
              );
            })}

            {benchPath && (
              <path
                d={benchPath}
                fill="none"
                stroke="var(--info)"
                strokeWidth={1.5}
                strokeDasharray="4 3.5"
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            )}

            {reports.map((rep, idx) => {
              const rid = rep.comparison_id;
              const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
              const vals = filterPlotValues(parsed.reportVals.get(rid) ?? []);
              const pathD = buildSegmentedSvgPath(vals, xOf, yOf);
              const validIndices = vals
                .map((v, i) => (v != null && Number.isFinite(v) ? i : -1))
                .filter((i) => i >= 0);

              return (
                <g key={rid}>
                  {pathD && (
                    <path
                      d={pathD}
                      fill="none"
                      stroke={style.stroke}
                      strokeWidth={2}
                      strokeDasharray={style.dash}
                      strokeLinejoin="round"
                      strokeLinecap="round"
                    />
                  )}
                  {validIndices.length === 1 && (
                    <circle
                      cx={xOf(validIndices[0]!)}
                      cy={yOf(vals[validIndices[0]!]!)}
                      r={3.5}
                      fill={style.stroke}
                      stroke="var(--card)"
                      strokeWidth={1.5}
                    />
                  )}
                </g>
              );
            })}

            <line
              x1={xOf(activeIdx)}
              y1={PAD_T}
              x2={xOf(activeIdx)}
              y2={PAD_T + plotH}
              stroke="var(--border)"
              strokeWidth={1}
              strokeDasharray="2 2"
            />

            {benchPlotVals[activeIdx] != null && (
              <circle
                cx={xOf(activeIdx)}
                cy={yOf(benchPlotVals[activeIdx]!)}
                r={3}
                fill="var(--card)"
                stroke="var(--info)"
                strokeWidth={1.75}
              />
            )}

            {reports.map((rep, idx) => {
              const rid = rep.comparison_id;
              const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
              const val = parsed.reportVals.get(rid)?.[activeIdx];
              if (val == null || !Number.isFinite(val) || (useLog && val <= 0)) return null;
              return (
                <circle
                  key={`dot-${rid}`}
                  cx={xOf(activeIdx)}
                  cy={yOf(val)}
                  r={3.5}
                  fill={style.stroke}
                  stroke="var(--card)"
                  strokeWidth={1.5}
                />
              );
            })}
          </g>
          {axis}
        </svg>
      </div>
    </div>
  );
}

function formatMetricCell(
  key: string,
  val: string | null | undefined,
  benchmarkAvailable: boolean,
): { text: string; toneClass: string } {
  if ((key === "benchmark_total_return" || key === "excess_return") && !benchmarkAvailable) {
    return { text: "未知", toneClass: "text-faint" };
  }
  if (val == null || val === "") {
    return { text: "—", toneClass: "text-faint" };
  }
  if (
    key === "total_return" ||
    key === "cagr" ||
    key === "benchmark_total_return" ||
    key === "excess_return"
  ) {
    const formatted = signedRatioPercent(val);
    return {
      text: formatted === UNKNOWN ? "—" : formatted,
      toneClass: pnlToneClass(val),
    };
  }
  if (key === "max_drawdown") {
    const formatted = maxDrawdownPercent(val);
    return {
      text: formatted === UNKNOWN ? "—" : formatted,
      toneClass: Number(val) > 0 ? "text-loss-fg" : "text-foreground",
    };
  }
  if (key === "daily_win_rate" || key === "trade_win_rate" || key === "average_position" || key === "maximum_position") {
    const formatted = unsignedRatioPercent(val);
    return {
      text: formatted === UNKNOWN ? "—" : formatted,
      toneClass: "text-foreground",
    };
  }
  if (
    key === "sharpe_ratio" ||
    key === "sortino_ratio" ||
    key === "calmar_ratio" ||
    key === "profit_loss_ratio"
  ) {
    return { text: roundDecimal(val, 2), toneClass: "text-foreground" };
  }
  if (key === "annualized_turnover") {
    return { text: `${roundDecimal(val, 2)} 倍`, toneClass: "text-foreground" };
  }
  if (
    key === "initial_capital" ||
    key === "ending_equity" ||
    key === "total_fees" ||
    key === "commission_fees" ||
    key === "stamp_tax_fees" ||
    key === "transfer_fees"
  ) {
    return { text: `${yuan(val)} 元`, toneClass: "text-foreground" };
  }
  return { text: val, toneClass: "text-foreground" };
}

type MetricDirection = "higher" | "lower" | "neutral";

const ALWAYS_HIGHER_METRIC_KEYS = new Set([
  "total_return",
  "cagr",
  "excess_return",
  "sharpe_ratio",
  "sortino_ratio",
  "calmar_ratio",
  "daily_win_rate",
  "trade_win_rate",
  "profit_loss_ratio",
]);

const FEE_METRIC_KEYS = new Set([
  "total_fees",
  "commission_fees",
  "stamp_tax_fees",
  "transfer_fees",
]);

const PERCENT_DELTA_METRIC_KEYS = new Set([
  "total_return",
  "cagr",
  "benchmark_total_return",
  "excess_return",
  "max_drawdown",
  "daily_win_rate",
  "trade_win_rate",
  "average_position",
  "maximum_position",
]);

const RATIO_DELTA_METRIC_KEYS = new Set([
  "sharpe_ratio",
  "sortino_ratio",
  "calmar_ratio",
  "profit_loss_ratio",
]);

const AMOUNT_DELTA_METRIC_KEYS = new Set([
  "initial_capital",
  "ending_equity",
  "total_fees",
  "commission_fees",
  "stamp_tax_fees",
  "transfer_fees",
]);

function parseFiniteMetric(raw: string | null | undefined): number | null {
  if (raw == null || raw.trim() === "") return null;
  const num = Number(raw);
  return Number.isFinite(num) ? num : null;
}

function hasSameInitialCapital(
  rows: readonly BacktestMetricComparisonRow[],
  reportIds: readonly string[],
): boolean {
  if (reportIds.length < 2) return false;
  const initRow = rows.find((row) => row.key === "initial_capital");
  if (!initRow) return false;
  const firstRaw = initRow.values[reportIds[0]!];
  const firstNum = parseFiniteMetric(firstRaw);
  if (firstRaw == null || firstNum == null) return false;
  return reportIds.slice(1).every((rid) => {
    const raw = initRow.values[rid];
    const num = parseFiniteMetric(raw);
    if (raw == null || num == null) return false;
    return parseSignedDecimal(firstRaw) && parseSignedDecimal(raw)
      ? compareDecimal(firstRaw, raw) === 0
      : num === firstNum;
  });
}

function metricDirection(key: string, sameInitialCapital: boolean): MetricDirection {
  if (ALWAYS_HIGHER_METRIC_KEYS.has(key)) return "higher";
  if (key === "ending_equity") return sameInitialCapital ? "higher" : "neutral";
  if (key === "max_drawdown") return "lower";
  if (FEE_METRIC_KEYS.has(key)) return sameInitialCapital ? "lower" : "neutral";
  return "neutral";
}

function findBestMetricValue(
  row: BacktestMetricComparisonRow,
  reportIds: readonly string[],
  direction: MetricDirection,
  benchmarkAvailable: boolean,
): number | null {
  if (direction === "neutral") return null;
  if ((row.key === "benchmark_total_return" || row.key === "excess_return") && !benchmarkAvailable) {
    return null;
  }
  const nums: number[] = [];
  for (const rid of reportIds) {
    const num = parseFiniteMetric(row.values[rid]);
    if (num != null) nums.push(num);
  }
  if (nums.length < 2) return null;
  const minVal = Math.min(...nums);
  const maxVal = Math.max(...nums);
  if (minVal === maxVal) return null;
  return direction === "higher" ? maxVal : minVal;
}

function signedFixed(value: string, places = 2): string {
  const rounded = roundDecimal(value, places);
  if (!/^-?[\d,]+(?:\.\d+)?$/.test(rounded)) return rounded;
  const isZero = /^0+(?:\.0+)?$/.test(rounded.replace(/,/g, ""));
  if (isZero || rounded.startsWith("-")) return rounded;
  return `+${rounded}`;
}

function formatMetricDelta(
  key: string,
  val: string | null | undefined,
  baseVal: string | null | undefined,
  direction: MetricDirection,
  benchmarkAvailable: boolean,
): { text: string; toneClass: string } | null {
  if ((key === "benchmark_total_return" || key === "excess_return") && !benchmarkAvailable) {
    return null;
  }
  const num = parseFiniteMetric(val);
  const baseNum = parseFiniteMetric(baseVal);
  if (num == null || baseNum == null || val == null || baseVal == null) return null;

  const delta = num - baseNum;
  if (key === "benchmark_total_return" && delta === 0) return null;

  const diffStr =
    parseSignedDecimal(val) && parseSignedDecimal(baseVal)
      ? subtractDecimal(val, baseVal)
      : String(delta);

  let rawText: string | null = null;
  if (PERCENT_DELTA_METRIC_KEYS.has(key)) {
    const formatted = signedRatioPercent(diffStr, 2);
    if (formatted !== UNKNOWN) rawText = formatted;
  } else if (RATIO_DELTA_METRIC_KEYS.has(key)) {
    rawText = signedFixed(diffStr, 2);
  } else if (key === "annualized_turnover") {
    rawText = `${signedFixed(diffStr, 2)} 倍`;
  } else if (AMOUNT_DELTA_METRIC_KEYS.has(key)) {
    rawText = signedFixed(diffStr, 2);
  }
  if (!rawText) return null;

  const isDisplayedZero = !rawText.startsWith("+") && !rawText.startsWith("-");
  let toneClass = "text-faint";
  if (!isDisplayedZero && delta !== 0) {
    if (direction === "higher") {
      toneClass = delta > 0 ? "text-gain-fg" : "text-loss-fg";
    } else if (direction === "lower") {
      toneClass = delta < 0 ? "text-gain-fg" : "text-loss-fg";
    }
  }
  return { text: `Δ ${rawText}`, toneClass };
}

type CommonPeriod = NonNullable<BacktestComparisonResponse["common_period"]>;
type FillDiff = CommonPeriod["fill_diffs"][number];

function executionRate(rate: string | null | undefined, count?: number, total?: number) {
  if (rate == null) return <span className="text-faint">—</span>;
  return (
    <span className="inline-flex items-baseline gap-2">
      {count != null && <span className="text-2xs text-faint">{count} / {total}</span>}
      <span className="font-medium text-foreground">{unsignedRatioPercent(rate)}</span>
    </span>
  );
}

function ExecutionTable<T>({
  title,
  aside,
  columns,
  rows,
  labelWidthClass = "w-44",
}: {
  title: string;
  aside: string;
  columns: { id: string; heading: ReactNode; value: T }[];
  rows: [string, (value: T) => ReactNode, string?][];
  labelWidthClass?: string;
}) {
  return (
    <Card aria-label={title} className="flex min-w-0 flex-col overflow-hidden">
      <CardHeader title={title} aside={aside} className="min-h-10 py-1.5" />
      <div className="overflow-x-auto">
        <DataTable containerClassName="overflow-visible">
          <DataTableHeader>
            <tr>
              <DataTableHead className={cn("sticky left-0 z-10 bg-table-head", labelWidthClass)}>
                指标
              </DataTableHead>
              {columns.map(({ id, heading }) => (
                <DataTableHead key={id} numeric>
                  {heading}
                </DataTableHead>
              ))}
            </tr>
          </DataTableHeader>
          <DataTableBody>
            {rows.map(([label, render, detail]) => (
              <DataTableRow key={label}>
                <DataTableCell className="sticky left-0 bg-card text-xs font-medium text-foreground">
                  <span>{label}</span>
                  {detail && <span className="font-normal text-2xs text-faint"> · {detail}</span>}
                </DataTableCell>
                {columns.map(({ id, value }) => (
                  <DataTableCell key={id} numeric className="text-xs tabular-nums">
                    {render(value) ?? "—"}
                  </DataTableCell>
                ))}
              </DataTableRow>
            ))}
          </DataTableBody>
        </DataTable>
      </div>
    </Card>
  );
}

const FILL_DIFFERENCE_LABELS = {
  presence: "部分对象无成交",
  shares: "成交量",
  amount: "成交额",
  weighted_price: "加权均价",
  fees: "费用",
  order_count: "原单数",
  fill_count: "成交笔数",
} satisfies Record<FillDiff["differences"][number], string>;

function differenceLabels(row: FillDiff) {
  return row.differences.map((key) => FILL_DIFFERENCE_LABELS[key]).join("、");
}

function FillDifferences({
  reports,
  labels,
  period,
  range,
}: {
  reports: ComparedBacktestReport[];
  labels: readonly string[];
  period: CommonPeriod;
  range: string;
}) {
  const pagination = usePagination({ initialPageSize: 20, resetDeps: [reports] });
  const rows = paginateItems(period.fill_diffs, pagination.page, pagination.pageSize);
  const unitNames = new Map(reports[0]?.locked_config.units.map((u) => [u.unit_id, u.name]));
  const byScope = reports.some((report) => report.scope_id !== "portfolio");
  const outside = reports.flatMap(({ comparison_id }, index) =>
    period.outside_periods[comparison_id].map((segment) => ({ ...segment, comparison_id, index })),
  );
  const excluded = byScope ? [] : reports.flatMap((report) =>
    report.locked_config.units
      .filter((unit) => !period.comparable_unit_ids.includes(unit.unit_id))
      .map((unit) => report.summary.name + " · " + unit.name),
  );
  return (
    <section aria-label="成交差异对比" className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <CardHeader
          title="成交差异对比"
          aside={<span className="font-mono text-2xs tabular-nums">共同完整区间 {range}</span>}
          className="min-h-10 py-1.5"
        />
        {outside.length > 0 && (
          <div className="flex flex-none flex-wrap items-center gap-x-5 gap-y-1 border-b border-border-soft bg-inset/45 px-4 py-1.5 text-2xs text-muted-foreground tabular-nums">
            <span className="text-xs font-medium text-foreground">共同区间外</span>
            {outside.map(({ comparison_id, index, trading_dates, order_count, fill_count }) => (
              <span key={comparison_id + trading_dates[0]} className="inline-flex flex-wrap items-center gap-1.5">
                <i aria-hidden className={cn("size-2 rounded-full", REPORT_SERIES_PALETTE[index]!.dotClass)} />
                <span className="max-w-48 truncate" title={comparisonName(reports[index]!)}>{labels[index]}</span>
                <span className="border-l border-border pl-1.5 font-mono" title={trading_dates.join("、")}>
                  {trading_dates[0]}
                  {trading_dates.length > 1 && <> ~ {trading_dates.at(-1)}（{trading_dates.length} 日）</>}
                </span>
                · 提交 {order_count} 单 · 成交 {fill_count} 笔
              </span>
            ))}
          </div>
        )}
        {excluded.length > 0 && (
          <p className="flex-none border-b border-border-soft px-4 py-2 text-xs text-muted-foreground">
            以下单元在部分报告中缺失，成交不可比。{excluded.join("、")}
          </p>
        )}
        {rows.length === 0 ? (
          <p className="px-4 py-6 text-center text-xs text-muted-foreground">
            {!byScope && period.comparable_unit_ids.length === 0
              ? "所选报告没有标识相同的回测单元，无法比较成交。"
              : "共同完整区间内，逐日成交汇总无差异。"}
          </p>
        ) : (
          <>
            <div className="min-h-0 flex-1 overflow-auto">
              <DataTable containerClassName="overflow-visible" className="[&_td]:h-8">
                <DataTableHeader>
                  <tr>
                    <DataTableHead>{byScope ? "交易日" : "交易日 / 单元"}</DataTableHead>
                    <DataTableHead>证券 / 方向</DataTableHead>
                    <DataTableHead>差异项</DataTableHead>
                    <DataTableHead>对比对象</DataTableHead>
                    <DataTableHead numeric>成交量</DataTableHead>
                    <DataTableHead numeric>成交额（元）</DataTableHead>
                    <DataTableHead numeric>加权均价（元）</DataTableHead>
                    <DataTableHead numeric>费用（元）</DataTableHead>
                    <DataTableHead numeric>原单数</DataTableHead>
                    <DataTableHead numeric>成交笔数</DataTableHead>
                  </tr>
                </DataTableHeader>
                {rows.map((row) => (
                  <DataTableBody
                    key={[row.trading_date, row.unit_id, row.security.market, row.security.code, row.side].join(":")}
                    className="border-b border-border"
                  >
                    {reports.map((report, index) => {
                      const value = row.values[report.comparison_id];
                      return (
                        <DataTableRow key={report.comparison_id}>
                          {index === 0 && (
                            <>
                              <DataTableCell rowSpan={reports.length} className="py-2 align-top text-xs">
                                <div className="font-mono text-foreground tabular-nums">{row.trading_date}</div>
                                {row.unit_id && (
                                  <div className="mt-0.5 text-2xs text-muted-foreground" title={row.unit_id}>
                                    {unitNames.get(row.unit_id) ?? row.unit_id}
                                  </div>
                                )}
                              </DataTableCell>
                              <DataTableCell rowSpan={reports.length} className="py-2 align-top text-xs">
                                <div className="inline-flex items-center gap-1.5">
                                  <SecurityLabel security={row.security} />
                                  <SidePill side={row.side} />
                                </div>
                              </DataTableCell>
                              <DataTableCell rowSpan={reports.length} className="py-2 align-top text-xs">
                                {row.split_only ? (
                                  <Badge tone="mute">仅拆分不同 · {differenceLabels(row)}</Badge>
                                ) : (
                                  <div className="max-w-44 whitespace-normal leading-snug text-warn-fg">
                                    {differenceLabels(row)}
                                  </div>
                                )}
                              </DataTableCell>
                            </>
                          )}
                          <DataTableCell className="max-w-64 text-xs first:pl-3.5" title={comparisonName(report)}>
                            <span className="inline-flex max-w-full items-center gap-1.5">
                              <i
                                aria-hidden
                                className={cn(
                                  "size-2 flex-none rounded-full",
                                  REPORT_SERIES_PALETTE[index % REPORT_SERIES_PALETTE.length]!.dotClass,
                                )}
                              />
                              <span className="truncate">{labels[index]}</span>
                            </span>
                          </DataTableCell>
                          {value ? (
                            <>
                              <DataTableCell numeric className="text-xs">{shares(value.shares)}</DataTableCell>
                              <DataTableCell numeric className="text-xs">{yuan(value.amount)}</DataTableCell>
                              <DataTableCell numeric className="text-xs">{roundDecimal(value.weighted_price, 6)}</DataTableCell>
                              <DataTableCell numeric className="text-xs">{yuan(value.fees)}</DataTableCell>
                              <DataTableCell numeric className="text-xs">{value.order_count}</DataTableCell>
                              <DataTableCell numeric className="text-xs">{value.fill_count}</DataTableCell>
                            </>
                          ) : (
                            <DataTableCell colSpan={6} className="text-center text-xs text-faint">无成交</DataTableCell>
                          )}
                        </DataTableRow>
                      );
                    })}
                  </DataTableBody>
                ))}
              </DataTable>
            </div>
            <PaginationBar
              className="flex-none"
              density="compact"
              page={pagination.page}
              pageSize={pagination.pageSize}
              total={period.fill_diffs.length}
              itemCount={rows.length}
              unitLabel="组"
              onPageChange={pagination.setPage}
              onPageSizeChange={pagination.setPageSize}
            />
          </>
        )}
      </Card>
    </section>
  );
}

export interface BacktestCompareViewProps {
  comparisonIds: readonly string[];
  initialBenchmark?: string;
  activeTab?: BacktestCompareTab;
  onBack: () => void;
}

export function BacktestCompareView({
  comparisonIds,
  initialBenchmark,
  activeTab = "performance",
  onBack,
}: BacktestCompareViewProps) {
  const navigate = useNavigate({ from: "/backtests/compare" });
  const origin = useOrigin();
  const [benchmarkChoice, setBenchmarkChoice] = useState<string>("");
  const [customEtfInput, setCustomEtfInput] = useState("");
  const [customEtfError, setCustomEtfError] = useState<string | null>(null);
  const [onlyDiffs, setOnlyDiffs] = useState(false);
  const [useCommonPeriod, setUseCommonPeriod] = useState(false);
  const [baselineId, setBaselineId] = useState<string | null>(null);
  const [logScale, setLogScale] = useState(false);

  const benchmarkParam = initialBenchmark ?? null;
  const comparisonIdsKey = comparisonIds.join(",");
  const targets = comparisonIds.map(comparisonTarget);
  const hasUnits = targets.some((target) => target.scope_id !== "portfolio");

  const setCompareSearch = (
    patch: { ids?: string; benchmark?: string; tab?: BacktestCompareTab },
    replace = true,
  ) => {
    void navigate({
      to: "/backtests/compare",
      replace,
      search: (prev) => ({
        ...prev,
        ids: comparisonIdsKey,
        ...patch,
      }),
    });
  };

  const compareQuery = useQuery({
    ...workbenchQueryOptions<BacktestComparisonResponse>({
      queryKey: queryKeys.backtests.compare(comparisonIds, benchmarkParam),
      queryFn: (signal) =>
        api.compareBacktests(
          {
            ...(hasUnits ? { targets } : { report_ids: [...comparisonIds] }),
            ...(benchmarkParam ? { benchmark: benchmarkParam } : {}),
          },
          signal,
        ),
      topics: BACKTEST_TOPICS,
      enabled: comparisonIds.length >= 2 && comparisonIds.length <= MAX_COMPARE,
    }),
    placeholderData: keepPreviousData,
  });

  const data = compareQuery.data;

  const benchmarkIndexOptions = useMemo(() => getBenchmarkIndexOptions(), []);
  const knownIndexValues = useMemo(
    () => new Set(benchmarkIndexOptions.map((o) => o.value)),
    [benchmarkIndexOptions],
  );

  const effectiveSelectValue = useMemo(() => {
    if (benchmarkChoice) return benchmarkChoice;
    if (!data) return "SH000300";
    const tok = securityBenchmarkToken(data.benchmark_security);
    return knownIndexValues.has(tok) ? tok : CUSTOM_ETF_OPTION;
  }, [benchmarkChoice, data, knownIndexValues]);

  const benchmarkSelectItems = useMemo(() => {
    const map: Record<string, string> = {};
    for (const opt of benchmarkIndexOptions) {
      map[opt.value] = opt.label;
    }
    map[CUSTOM_ETF_OPTION] =
      data && !knownIndexValues.has(securityBenchmarkToken(data.benchmark_security))
        ? `自定义 ETF：${formatBenchmarkSecurity(data.benchmark_security)}`
        : "自定义场内 ETF…";
    return map;
  }, [benchmarkIndexOptions, data, knownIndexValues]);

  const handleBenchmarkSelect = (next: string | null) => {
    if (!next) return;
    setBenchmarkChoice(next);
    setCustomEtfError(null);
    if (next !== CUSTOM_ETF_OPTION) {
      setCompareSearch({ benchmark: next }, true);
    }
  };

  const applyCustomEtfBenchmark = () => {
    const parsed = resolveCustomEtfBenchmark(customEtfInput);
    if (!parsed.valid) {
      setCustomEtfError(parsed.error);
      return;
    }
    setCustomEtfError(null);
    setCompareSearch({ benchmark: parsed.benchmark }, true);
  };

  if (comparisonIds.length < 2) {
    return (
      <div className="flex h-full min-h-0 flex-col bg-background">
        <header className="flex h-11 flex-none items-center gap-2 border-b border-border-soft px-4">
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={onBack}
            className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="size-3.5" />
            返回报告列表
          </Button>
        </header>
        <div className="p-4">
          <Card>
            <EmptyState
              icon={GitCompareArrows}
              title="请选择 2 至 5 个组合或单元"
              description="在历史回测列表勾选已完成的报告，或展开报告勾选单元。"
              action={
                <Button type="button" size="sm" variant="secondary" onClick={onBack}>
                  返回回测列表
                </Button>
              }
            />
          </Card>
        </div>
      </div>
    );
  }

  if (compareQuery.isPending && !data) {
    return (
      <div className="flex h-full min-h-0 flex-col bg-background">
        <div className="flex h-11 flex-none items-center gap-3 border-b border-border-soft px-4">
          <Skeleton className="h-5 w-24" />
          <Skeleton className="h-5 w-56" />
        </div>
        <div className="grid flex-1 grid-cols-1 gap-3 p-4 xl:grid-cols-12">
          <Skeleton className="h-80 rounded-xl xl:col-span-7" />
          <Skeleton className="h-80 rounded-xl xl:col-span-5" />
        </div>
      </div>
    );
  }

  if (compareQuery.error && !data) {
    return (
      <div className="flex h-full min-h-0 flex-col bg-background">
        <header className="flex h-11 flex-none items-center gap-2 border-b border-border-soft px-4">
          <Button type="button" size="sm" variant="ghost" onClick={onBack}>
            <ArrowLeft className="size-3.5" />
            返回报告列表
          </Button>
        </header>
        <div className="p-4">
          <ErrorBanner error={compareQuery.error} />
        </div>
      </div>
    );
  }

  if (!data) return null;

  const benchmarkLabel = formatBenchmarkSecurity(data.benchmark_security);
  const common = data.common_period;
  const commonSeries = common?.aligned_series ?? [];
  const commonRange = commonSeries.length
    ? `${commonSeries[0]!.trading_date} ~ ${commonSeries.at(-1)!.trading_date}（${commonSeries.length} 交易日）`
    : "";
  const active = useCommonPeriod && common ? common : data;
  const diffCount = data.config_diffs.filter((d) => d.has_diff).length;
  const visibleConfigRows = onlyDiffs
    ? data.config_diffs.filter((d) => d.has_diff)
    : data.config_diffs;
  const resolvedTab: BacktestCompareTab = activeTab === "fills" && !common ? "performance" : activeTab;

  const labels = reportLabels(data.reports);
  const reportIds = data.reports.map((rep) => rep.comparison_id);
  const effectiveBaselineId =
    baselineId === "none"
      ? "none"
      : baselineId && reportIds.includes(baselineId)
        ? baselineId
        : (reportIds[0] ?? "none");
  const baselineSelectItems: Record<string, string> = { none: "不显示差值" };
  data.reports.forEach((rep, idx) => {
    baselineSelectItems[rep.comparison_id] = labels[idx]!;
  });
  const sameInitialCapital = hasSameInitialCapital(active.metric_rows, reportIds);
  const sourceReports = [...new Map(data.reports.map((report) => [report.summary.report_id, report])).values()];
  const compareTabs: { id: BacktestCompareTab; label: string; badge?: ReactNode }[] = [
    { id: "performance", label: "净值与绩效" },
    { id: "execution", label: "执行质量" },
    {
      id: "config",
      label: "配置差异",
      badge:
        diffCount > 0 ? (
          <span className="inline-grid h-4 min-w-4 place-items-center rounded-full border border-warn-border bg-warn-surface px-1 font-mono text-2xs leading-none font-semibold text-warn-fg tabular-nums">
            {diffCount}
          </span>
        ) : undefined,
    },
    ...(common
      ? [
          {
            id: "fills" as const,
            label: "成交差异",
            badge: (
              <span className="font-mono text-2xs text-faint tabular-nums">{common.fill_diffs.length}</span>
            ),
          },
        ]
      : []),
  ];

  const reportHead = (idx: number, className?: string) => {
    const rep = data.reports[idx]!;
    const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
    return (
      <span className={cn("inline-flex min-w-0 items-center gap-1.5", className)} title={comparisonName(rep)}>
        <i aria-hidden className={cn("size-2 flex-none rounded-full", style.dotClass)} />
        <span className="truncate font-sans text-foreground">{labels[idx]}</span>
      </span>
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col bg-background">
      <header className="flex-none border-b border-border-soft bg-background">
        <div className="flex h-11 items-center justify-between gap-3 px-3 sm:px-4">
          <div className="flex min-w-0 items-center gap-2">
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={onBack}
              className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
            >
              <ArrowLeft className="size-3.5" />
              返回报告列表
            </Button>
            <span aria-hidden className="h-4 w-px flex-none bg-border-soft" />
            <h1 className="truncate text-[14px] font-semibold tracking-[-0.015em] text-foreground">
              {hasUnits ? "回测对比" : `${data.reports.length} 份回测报告对比`}
            </h1>
            <ComparisonPicker
              label="调整对比"
              count={data.reports.length}
              reports={sourceReports.map(({ summary }) => summary)}
              initialIds={comparisonIds}
              onCompare={(ids) => setCompareSearch({ ids: ids.join(",") }, false)}
            />
            {data.aligned_dates.length > 0 && (
              <span className="hidden font-mono text-2xs text-muted-foreground tabular-nums xl:inline">
                覆盖 {data.aligned_dates[0]} ~ {data.aligned_dates.at(-1)} · {data.aligned_dates.length} 个交易日
              </span>
            )}
          </div>
          <RefreshButton
            tip="刷新回测对比数据"
            aria-label="刷新回测对比数据"
            refreshing={compareQuery.isRefetching}
            onRefresh={() => refetchAll(compareQuery)}
          />
        </div>

        <div className="flex min-h-10 flex-wrap items-end justify-between gap-x-4 gap-y-1.5 px-3 sm:px-4">
          <nav aria-label="对比视图导航" className="-mb-px flex min-w-0 items-end overflow-x-auto [scrollbar-width:none]">
            {compareTabs.map((tab) => {
              const active = tab.id === resolvedTab;
              return (
                <button
                  key={tab.id}
                  type="button"
                  aria-current={active ? "page" : undefined}
                  onClick={() => setCompareSearch({ tab: tab.id === "performance" ? undefined : tab.id }, false)}
                  className={cn(
                    "inline-flex h-10 shrink-0 cursor-pointer items-center gap-1.5 border-b-2 px-3 text-xs whitespace-nowrap transition-colors",
                    active
                      ? "border-foreground font-medium text-foreground"
                      : "border-transparent text-muted-foreground hover:text-foreground",
                  )}
                >
                  {tab.label}
                  {tab.badge}
                </button>
              );
            })}
          </nav>

          <div className="flex flex-wrap items-center gap-2 pb-1.5">
            {common && (
              <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <span>只看共同区间</span>
                <span className="hidden font-mono text-2xs text-faint tabular-nums 2xl:inline">{commonRange}</span>
                <Switch
                  size="sm"
                  aria-label={resolvedTab === "execution" ? "按共同完整区间比较原单执行" : "按共同完整区间比较净值和绩效"}
                  checked={useCommonPeriod}
                  onCheckedChange={setUseCommonPeriod}
                />
              </label>
            )}
            <div className="w-auto max-w-[13rem]">
              <Select items={benchmarkSelectItems} value={effectiveSelectValue} onValueChange={handleBenchmarkSelect}>
                <SelectTrigger size="sm" aria-label="对比视图切换基准" className="h-7 text-xs">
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
                  aria-label="对比视图自定义基准 ETF 代码"
                  value={customEtfInput}
                  onChange={(e) => setCustomEtfInput(e.target.value)}
                  placeholder="如 510300"
                  className="h-7 w-24 font-mono text-xs tabular-nums"
                />
                <Button type="submit" size="sm" variant="secondary" className="h-7 px-2.5 text-xs">
                  切换
                </Button>
              </form>
            )}
          </div>
        </div>
      </header>

      {(compareQuery.error || customEtfError) && (
        <div className="flex-none space-y-1.5 border-b border-border-soft bg-background px-4 py-2">
          {compareQuery.error && <ErrorBanner error={compareQuery.error} />}
          {customEtfError && (
            <Banner tone="warn" variant="inline" role="alert">
              {customEtfError}
            </Banner>
          )}
        </div>
      )}

      <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto p-3 sm:p-3.5 xl:overflow-hidden">
        <Card className="flex-none overflow-hidden">
          <ul
            aria-label="参与对比的组合与单元"
            className="flex flex-wrap items-center gap-x-5 gap-y-1 px-3.5 py-1.5 text-xs"
          >
            {data.reports.map((rep, idx) => {
              const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
              const showDateRange = !rep.summary.name.includes(rep.summary.start_date);
              return (
                <li key={rep.comparison_id} className="inline-flex min-w-0 items-center gap-1.5">
                  <i aria-hidden className={cn("size-2 flex-none rounded-full", style.dotClass)} />
                  <Link
                    to="/backtests/$reportId"
                    params={{ reportId: rep.summary.report_id }}
                    search={{
                      from: origin,
                      unit: rep.scope_id === "portfolio" ? undefined : rep.scope_id,
                      benchmark: initialBenchmark,
                    }}
                    className="max-w-[260px] truncate font-medium text-foreground hover:text-primary hover:underline"
                    title={comparisonName(rep)}
                  >
                    {comparisonName(rep)}
                  </Link>
                  {showDateRange && (
                    <span className="shrink-0 font-mono text-2xs text-faint tabular-nums">
                      {rep.summary.start_date} ~ {rep.summary.end_date}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </Card>

        {resolvedTab === "performance" && (
          <div
            className={cn(
              "grid min-h-0 flex-1 grid-cols-1 gap-3 xl:overflow-hidden",
              data.reports.length >= 4
                ? "xl:grid-cols-2"
                : "xl:grid-cols-[minmax(0,1.2fr)_minmax(440px,1fr)]",
            )}
          >
            <Card className="flex min-h-[420px] flex-col overflow-hidden xl:min-h-0">
              <CardHeader
                className="min-h-10 py-1.5"
                title={
                  <>
                    净值与回撤
                    {common && (
                      <HelpTip
                        content={
                          useCommonPeriod
                            ? "仅比较各报告均已收盘的交易日。各组合或单元按前次收盘权益归一，承接原持仓。报告首日按初始本金归一。"
                            : "各报告按原区间计算净值和绩效，曲线空缺处为报告未覆盖的交易日。"
                        }
                        label="净值与回撤说明"
                      />
                    )}
                  </>
                }
                aside={
                  <div className="flex flex-wrap items-center justify-end gap-2.5">
                    <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
                      <span>对数</span>
                      <Switch
                        size="sm"
                        aria-label="净值曲线对数坐标"
                        checked={logScale}
                        onCheckedChange={setLogScale}
                      />
                    </label>
                    <span aria-hidden className="hidden h-3.5 w-px bg-border-soft sm:inline-block" />
                    <span className="text-2xs text-muted-foreground">
                      {active === data ? "各报告原区间" : commonRange} · 基准 {benchmarkLabel}
                    </span>
                  </div>
                }
              />
              {!common && (
                <p className="flex-none border-b border-warn-border bg-warn-surface/45 px-4 py-1.5 text-xs text-warn-fg">
                  所选报告没有共同完整交易区间，无法比较区间绩效和成交。下方展示各报告原区间。
                </p>
              )}
              <ComparisonCharts
                reports={data.reports}
                labels={labels}
                series={active.aligned_series}
                benchmarkLabel={benchmarkLabel}
                benchmarkAvailable={active.benchmark_available}
                logScale={logScale}
              />
            </Card>

            <section aria-label="核心绩效指标并排对比" className="flex min-h-[360px] flex-col xl:min-h-0">
              <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
                <CardHeader
                  className="min-h-10 py-1.5"
                  title="绩效指标"
                  aside={
                    <div className="flex flex-wrap items-center justify-end gap-2.5">
                      <div className="flex items-center gap-1.5">
                        <span className="text-xs text-muted-foreground">对照基线</span>
                        <div className="w-auto max-w-[13rem]">
                          <Select
                            items={baselineSelectItems}
                            value={effectiveBaselineId}
                            onValueChange={(next) => {
                              if (next) setBaselineId(next);
                            }}
                          >
                            <SelectTrigger size="sm" aria-label="绩效对照基线" className="h-7 text-xs">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent align="end">
                              {data.reports.map((rep, idx) => (
                                <SelectItem key={rep.comparison_id} value={rep.comparison_id}>
                                  {labels[idx]}
                                </SelectItem>
                              ))}
                              <SelectItem value="none">不显示差值</SelectItem>
                            </SelectContent>
                          </Select>
                        </div>
                      </div>
                      <span aria-hidden className="hidden h-3.5 w-px bg-border-soft sm:inline-block" />
                      <span className="text-2xs text-muted-foreground">基准 {benchmarkLabel}</span>
                    </div>
                  }
                />
                <div className="min-h-0 flex-1 overflow-auto">
                  <DataTable containerClassName="overflow-visible" className="[&_td]:h-auto">
                    <DataTableHeader>
                      <tr>
                        <DataTableHead className="sticky left-0 z-10 w-36 bg-table-head">指标</DataTableHead>
                        {data.reports.map((rep, idx) => {
                          const isBaseline = effectiveBaselineId === rep.comparison_id;
                          return (
                            <DataTableHead key={rep.comparison_id} numeric>
                              <span className="inline-flex max-w-[220px] items-center justify-end gap-1.5">
                                {reportHead(idx, "min-w-0")}
                                {isBaseline && (
                                  <Badge tone="mute" className="h-[18px] px-1.5">
                                    基线
                                  </Badge>
                                )}
                              </span>
                            </DataTableHead>
                          );
                        })}
                      </tr>
                    </DataTableHeader>
                    <DataTableBody>
                      {active.metric_rows.map((row: BacktestMetricComparisonRow) => {
                        const direction = metricDirection(row.key, sameInitialCapital);
                        const bestValue = findBestMetricValue(
                          row,
                          reportIds,
                          direction,
                          active.benchmark_available,
                        );
                        const baseRaw =
                          effectiveBaselineId !== "none" ? row.values[effectiveBaselineId] : undefined;
                        return (
                          <DataTableRow key={row.key}>
                            <DataTableCell className="sticky left-0 bg-card py-[2.5px] text-xs font-medium text-foreground">
                              {row.label}
                            </DataTableCell>
                            {data.reports.map((rep) => {
                              const rawVal = row.values[rep.comparison_id];
                              const cell = formatMetricCell(
                                row.key,
                                rawVal,
                                active.benchmark_available,
                              );
                              const numericVal = parseFiniteMetric(rawVal);
                              const isBest = bestValue != null && numericVal === bestValue;
                              const delta =
                                effectiveBaselineId !== "none" &&
                                rep.comparison_id !== effectiveBaselineId
                                  ? formatMetricDelta(
                                      row.key,
                                      rawVal,
                                      baseRaw,
                                      direction,
                                      active.benchmark_available,
                                    )
                                  : null;
                              return (
                                <DataTableCell
                                  key={rep.comparison_id}
                                  numeric
                                  data-best={isBest ? "true" : undefined}
                                  className={cn(
                                    "py-[2.5px] align-middle tabular-nums",
                                    isBest && "bg-gain/[.06]",
                                  )}
                                >
                                  <div className="flex flex-col items-end">
                                    <div className="inline-flex items-center justify-end gap-1">
                                      {isBest && (
                                        <i
                                          aria-hidden
                                          className="size-1.5 flex-none rounded-full bg-gain"
                                        />
                                      )}
                                      <span
                                        className={cn(
                                          "text-xs leading-[15px]",
                                          (row.key === "total_return" || isBest) && "font-semibold",
                                          cell.toneClass,
                                        )}
                                      >
                                        {cell.text}
                                      </span>
                                    </div>
                                    {delta && (
                                      <span
                                        data-delta=""
                                        className={cn(
                                          "font-mono text-2xs leading-[12px] tabular-nums",
                                          delta.toneClass,
                                        )}
                                      >
                                        {delta.text}
                                      </span>
                                    )}
                                  </div>
                                </DataTableCell>
                              );
                            })}
                          </DataTableRow>
                        );
                      })}
                    </DataTableBody>
                  </DataTable>
                </div>
              </Card>
            </section>
          </div>
        )}

        {resolvedTab === "execution" && (
          <div className="grid min-h-0 flex-1 grid-cols-1 content-start gap-3 overflow-y-auto xl:grid-cols-2 xl:items-start">
            <ExecutionTable
              title="原单执行"
              aside={active === data ? "各对象原区间" : commonRange}
              labelWidthClass="w-40"
              columns={data.reports.map(({ comparison_id }, index) => ({
                id: comparison_id,
                heading: reportHead(index, "max-w-44 justify-end"),
                value: active.execution_by_target[comparison_id],
              }))}
              rows={[
                ["提交原单数", (stats) => stats.submitted_order_count],
                [
                  "全成 / 部成 / 未成",
                  (stats) =>
                    [stats.fully_filled_count, stats.partial_count, stats.unfilled_count].join(" / "),
                ],
                [
                  "原单有成交率",
                  (stats) =>
                    executionRate(stats.order_fill_rate, stats.any_filled_order_count, stats.submitted_order_count),
                ],
                ["数量成交率", (stats) => executionRate(stats.fill_rate)],
                ["原单等权完成率", (stats) => executionRate(stats.mean_completion_rate)],
              ]}
            />
            <ExecutionTable
              title="全报告执行质量"
              aside="全部单元 · 原区间"
              labelWidthClass="w-56"
              columns={sourceReports.map(({ summary, assumptions }) => ({
                id: summary.report_id,
                heading: (
                  <span className="inline-flex max-w-44 items-center gap-1.5 text-foreground" title={summary.name}>
                    {data.reports.map(
                      ({ comparison_id, summary: source }, index) =>
                        source.report_id === summary.report_id && (
                          <i
                            key={comparison_id}
                            aria-hidden
                            className={cn("size-2 flex-none rounded-full", REPORT_SERIES_PALETTE[index]!.dotClass)}
                          />
                        ),
                    )}
                    <span className="truncate">{summary.name}</span>
                  </span>
                ),
                value: {
                  progress: summary.progress,
                  assumptions,
                  quality: data.report_quality[summary.report_id],
                },
              }))}
              rows={[
                ["触发轮次", ({ progress }) => progress.run_count],
                [
                  "规划跳过率",
                  ({ quality, progress }) =>
                    executionRate(quality?.planning_skip_rate, quality?.planning_skip_runs, progress.run_count),
                  "有跳过轮次 / 总轮次",
                ],
                [
                  "实际降级率",
                  ({ quality, assumptions, progress }) =>
                    executionRate(
                      quality?.fine_degradation_rate,
                      assumptions?.fine_degraded_order_count,
                      progress.order_count,
                    ),
                  "降级 / 精细原单",
                ],
                [
                  "严格拒单率",
                  ({ quality, assumptions, progress }) =>
                    executionRate(quality?.strict_rejection_rate, assumptions?.strict_rejections, progress.order_count),
                  "拒单 / 精细原单",
                ],
                ["盘口定价近似次数", ({ assumptions }) => assumptions?.book_pricing_count],
                ["静态属性近似次数", ({ assumptions }) => assumptions?.static_facts_count],
                ["非时点选股近似次数", ({ assumptions }) => assumptions?.non_pit_sources_count],
              ]}
            />
          </div>
        )}

        {resolvedTab === "config" && (
          <section aria-label="配置差异对比" className="flex min-h-0 flex-1 flex-col overflow-hidden">
            <Card className="flex min-h-0 max-h-full flex-col overflow-hidden">
              <CardHeader
                className="min-h-10 py-1.5"
                title="配置差异"
                aside={
                  <div className="flex items-center gap-3">
                    <Badge tone={diffCount > 0 ? "warn" : "mute"} className="font-mono tabular-nums">
                      {diffCount} 项差异 / 共 {data.config_diffs.length} 项
                    </Badge>
                    <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
                      <span>仅看差异项</span>
                      <Switch
                        size="sm"
                        aria-label="仅看配置差异项"
                        checked={onlyDiffs}
                        onCheckedChange={setOnlyDiffs}
                      />
                    </label>
                  </div>
                }
              />
              <div className="min-h-0 flex-1 overflow-auto">
                {visibleConfigRows.length === 0 ? (
                  <div className="px-4 py-6 text-center text-xs text-muted-foreground">
                    所选组合和单元的配置一致。
                  </div>
                ) : (
                  <DataTable containerClassName="overflow-visible">
                    <DataTableHeader>
                      <tr>
                        <DataTableHead className="sticky left-0 z-10 w-36 bg-table-head">配置项</DataTableHead>
                        <DataTableHead className="w-20">结论</DataTableHead>
                        {data.reports.map((rep, idx) => (
                          <DataTableHead key={rep.comparison_id} className="min-w-[180px]">
                            {reportHead(idx, "max-w-[280px]")}
                          </DataTableHead>
                        ))}
                      </tr>
                    </DataTableHeader>
                    <DataTableBody>
                      {visibleConfigRows.map((row) => (
                        <DataTableRow key={row.key}>
                          <DataTableCell className="sticky left-0 bg-card py-2.5 align-top text-xs font-medium text-foreground">
                            {row.label}
                          </DataTableCell>
                          <DataTableCell className="py-2.5 align-top">
                            <Badge tone={row.has_diff ? "warn" : "mute"}>{row.has_diff ? "不同" : "一致"}</Badge>
                          </DataTableCell>
                          {data.reports.map((rep) => (
                            <DataTableCell
                              key={rep.comparison_id}
                              className={cn(
                                "py-2.5 align-top font-sans text-xs leading-relaxed break-words whitespace-normal tabular-nums",
                                row.has_diff ? "font-medium text-foreground" : "text-muted-foreground",
                              )}
                            >
                              {row.values[rep.comparison_id] ?? "—"}
                            </DataTableCell>
                          ))}
                        </DataTableRow>
                      ))}
                    </DataTableBody>
                  </DataTable>
                )}
              </div>
            </Card>
          </section>
        )}

        {resolvedTab === "fills" && common && (
          <FillDifferences reports={data.reports} labels={labels} period={common} range={commonRange} />
        )}
      </div>
    </div>
  );
}
