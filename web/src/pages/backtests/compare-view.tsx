import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowLeft, BarChart3, GitCompareArrows } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { BACKTEST_TOPICS, queryKeys } from "@/api/queries";
import {
  api,
  type BacktestAlignedComparisonPoint,
  type BacktestComparisonResponse,
  type BacktestMetricComparisonRow,
  type ComparedBacktestReport,
} from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/components/ui/table";
import { UNKNOWN, roundDecimal, yuan } from "@/lib/format";
import { refetchAll, workbenchQueryOptions } from "@/lib/query";
import { cn } from "@/lib/utils";

import {
  CUSTOM_ETF_OPTION,
  formatBenchmarkSecurity,
  getBenchmarkIndexOptions,
  maxDrawdownPercent,
  metricToneClass,
  resolveCustomEtfBenchmark,
  securityBenchmarkToken,
  signedRatioPercent,
  unsignedRatioPercent,
} from "./helpers";

interface SeriesStyle {
  readonly stroke: string;
  readonly dotClass: string;
  readonly dash?: string;
}

const REPORT_SERIES_PALETTE: readonly SeriesStyle[] = [
  { stroke: "var(--sim)", dotClass: "bg-sim" },
  { stroke: "var(--sell)", dotClass: "bg-sell" },
  { stroke: "var(--warn)", dotClass: "bg-warn" },
  { stroke: "var(--node-cancel-fg)", dotClass: "bg-node-cancel-fg", dash: "6 2.5" },
  { stroke: "var(--node-fetch-fg)", dotClass: "bg-node-fetch-fg", dash: "2.5 2.5" },
];

const CHART_W = 860;
const CHART_H = 260;
const PAD_L = 56;
const PAD_R = 18;
const PAD_T = 18;
const PAD_B = 28;

function shortDate(iso: string): string {
  return iso.length >= 10 ? iso.slice(5) : iso;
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

export function BacktestComparisonNavChart({
  reports,
  series,
  benchmarkLabel,
  benchmarkAvailable,
}: {
  reports: readonly ComparedBacktestReport[];
  series: readonly BacktestAlignedComparisonPoint[];
  benchmarkLabel: string;
  benchmarkAvailable: boolean;
}) {
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const parsed = useMemo(() => {
    const benchVals = series.map((pt) =>
      benchmarkAvailable && pt.benchmark_nav != null ? Number(pt.benchmark_nav) : null,
    );
    const reportVals = new Map<string, (number | null)[]>();
    for (const rep of reports) {
      const rid = rep.summary.report_id;
      reportVals.set(
        rid,
        series.map((pt) => {
          const raw = pt.nav_by_report[rid];
          return raw != null ? Number(raw) : null;
        }),
      );
    }
    return { benchVals, reportVals };
  }, [benchmarkAvailable, reports, series]);

  if (series.length === 0) {
    return (
      <EmptyState
        compact
        icon={BarChart3}
        title="尚无对齐日度净值序列"
        description="所选回测报告生成日度收盘快照后，将在此叠加绘制单位净值与对比基准曲线"
        className="min-h-[240px]"
      />
    );
  }

  const plotW = CHART_W - PAD_L - PAD_R;
  const plotH = CHART_H - PAD_T - PAD_B;

  const allVals: number[] = [1];
  for (const v of parsed.benchVals) {
    if (v != null && Number.isFinite(v)) allVals.push(v);
  }
  for (const arr of parsed.reportVals.values()) {
    for (const v of arr) {
      if (v != null && Number.isFinite(v)) allVals.push(v);
    }
  }

  const rawMin = Math.min(...allVals);
  const rawMax = Math.max(...allVals);
  const span = rawMax - rawMin || 0.04;
  const pad = span * 0.14;
  const yMin = Math.max(0, rawMin - pad);
  const yMax = rawMax + pad;
  const ySpan = yMax - yMin || 0.04;

  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;
  const xOf = (idx: number) =>
    series.length === 1 ? PAD_L + plotW / 2 : PAD_L + (idx / (series.length - 1)) * plotW;

  const benchPath = buildSegmentedSvgPath(parsed.benchVals, xOf, yOf);

  const yTicks = [yMax, 1, yMin].filter(
    (val, idx, arr) => arr.findIndex((x) => Math.abs(x - val) < ySpan * 0.15) === idx,
  );
  const xLabelIndices =
    series.length <= 6
      ? series.map((_, i) => i)
      : [0, Math.floor((series.length - 1) / 2), series.length - 1];

  const activeIdx =
    hoveredIdx !== null && hoveredIdx < series.length ? hoveredIdx : series.length - 1;
  const activePoint = series[activeIdx]!;

  const hitBounds = (idx: number) => {
    if (series.length === 1) return { x: PAD_L, width: plotW };
    const left = idx === 0 ? PAD_L : (xOf(idx - 1) + xOf(idx)) / 2;
    const right = idx === series.length - 1 ? PAD_L + plotW : (xOf(idx) + xOf(idx + 1)) / 2;
    return { x: left, width: Math.max(1, right - left) };
  };

  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 border-b border-border-soft bg-inset/45 px-4 py-2 font-mono text-2xs tabular-nums">
        <span className="font-semibold text-foreground">{activePoint.trading_date}</span>
        {reports.map((rep, idx) => {
          const rid = rep.summary.report_id;
          const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
          const rawNav = activePoint.nav_by_report[rid];
          return (
            <span key={rid} className="inline-flex items-center gap-1.5 text-muted-foreground">
              <i aria-hidden className={cn("size-2 flex-none rounded-full", style.dotClass)} />
              <span className="max-w-[160px] truncate font-sans">{rep.summary.name}</span>
              <b className="font-semibold text-foreground">
                {rawNav != null ? roundDecimal(rawNav, 4) : "—"}
              </b>
            </span>
          );
        })}
        <span className="inline-flex items-center gap-1.5 text-muted-foreground">
          <i aria-hidden className="h-0.5 w-2.5 flex-none bg-info" />
          <span className="font-sans">基准（{benchmarkLabel}）</span>
          <b className="font-semibold text-foreground">
            {benchmarkAvailable && activePoint.benchmark_nav != null
              ? roundDecimal(activePoint.benchmark_nav, 4)
              : "未知"}
          </b>
        </span>
      </div>

      <div className="px-2 py-2.5 sm:px-3">
        <svg
          role="img"
          aria-label="多报告净值与基准叠加对比曲线"
          viewBox={`0 0 ${CHART_W} ${CHART_H}`}
          className="h-[260px] w-full select-none overflow-visible"
          onMouseLeave={() => setHoveredIdx(null)}
        >
          <g className="pointer-events-none">
            {yTicks.map((tick, idx) => {
              const y = yOf(tick);
              const isOne = Math.abs(tick - 1) < 0.0005;
              return (
                <g key={idx}>
                  <line
                    x1={PAD_L}
                    y1={y}
                    x2={CHART_W - PAD_R}
                    y2={y}
                    stroke={isOne ? "var(--border)" : "var(--border-soft)"}
                    strokeWidth={isOne ? 1 : 0.75}
                    strokeDasharray={isOne ? undefined : "3 3"}
                  />
                  <text
                    x={PAD_L - 8}
                    y={y + 3.5}
                    textAnchor="end"
                    fill="var(--faint)"
                    fontSize="10"
                    fontFamily="var(--font-mono)"
                  >
                    {tick.toFixed(3)}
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
              const rid = rep.summary.report_id;
              const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
              const vals = parsed.reportVals.get(rid) ?? [];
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

            {parsed.benchVals[activeIdx] != null && (
              <circle
                cx={xOf(activeIdx)}
                cy={yOf(parsed.benchVals[activeIdx]!)}
                r={3}
                fill="var(--card)"
                stroke="var(--info)"
                strokeWidth={1.75}
              />
            )}

            {reports.map((rep, idx) => {
              const rid = rep.summary.report_id;
              const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
              const val = parsed.reportVals.get(rid)?.[activeIdx];
              if (val == null || !Number.isFinite(val)) return null;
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

            {xLabelIndices.map((idx) => {
              const pt = series[idx]!;
              return (
                <text
                  key={`x-${pt.trading_date}`}
                  x={xOf(idx)}
                  y={CHART_H - 6}
                  textAnchor={
                    idx === 0 && series.length > 1
                      ? "start"
                      : idx === series.length - 1 && series.length > 1
                        ? "end"
                        : "middle"
                  }
                  fill="var(--faint)"
                  fontSize="10"
                  fontFamily="var(--font-mono)"
                >
                  {shortDate(pt.trading_date)}
                </text>
              );
            })}
          </g>

          {series.map((pt, idx) => {
            const { x, width } = hitBounds(idx);
            return (
              <rect
                key={`hit-cmp-${pt.trading_date}`}
                data-hit-date={pt.trading_date}
                x={x}
                y={0}
                width={width}
                height={CHART_H}
                fill="transparent"
                className="cursor-pointer"
                onMouseEnter={() => setHoveredIdx(idx)}
                onClick={() => setHoveredIdx(idx)}
              />
            );
          })}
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
      toneClass: metricToneClass(val),
    };
  }
  if (key === "max_drawdown") {
    const formatted = maxDrawdownPercent(val);
    return {
      text: formatted === UNKNOWN ? "—" : formatted,
      toneClass: Number(val) > 0 ? "text-loss-fg" : "text-foreground",
    };
  }
  if (key === "daily_win_rate" || key === "trade_win_rate") {
    const formatted = unsignedRatioPercent(val);
    return {
      text: formatted === UNKNOWN ? "—" : formatted,
      toneClass: "text-foreground",
    };
  }
  if (key === "sharpe_ratio" || key === "calmar_ratio" || key === "profit_loss_ratio") {
    return { text: roundDecimal(val, 2), toneClass: "text-foreground" };
  }
  if (key === "annualized_turnover") {
    return { text: `${roundDecimal(val, 2)} 倍`, toneClass: "text-foreground" };
  }
  if (
    key === "total_fees" ||
    key === "commission_fees" ||
    key === "stamp_tax_fees" ||
    key === "transfer_fees"
  ) {
    return { text: `${yuan(val)} 元`, toneClass: "text-foreground" };
  }
  return { text: val, toneClass: "text-foreground" };
}

export interface BacktestCompareViewProps {
  reportIds: readonly string[];
  onBack: () => void;
}

export function BacktestCompareView({ reportIds, onBack }: BacktestCompareViewProps) {
  const [benchmarkParam, setBenchmarkParam] = useState<string | null>(null);
  const [benchmarkChoice, setBenchmarkChoice] = useState<string>("");
  const [customEtfInput, setCustomEtfInput] = useState("");
  const [customEtfError, setCustomEtfError] = useState<string | null>(null);
  const [onlyDiffs, setOnlyDiffs] = useState(false);

  const reportIdsKey = reportIds.join(",");
  useEffect(() => {
    setBenchmarkParam(null);
    setBenchmarkChoice("");
    setCustomEtfInput("");
    setCustomEtfError(null);
  }, [reportIdsKey]);

  const compareQuery = useQuery({
    ...workbenchQueryOptions<BacktestComparisonResponse>({
      queryKey: queryKeys.backtests.compare(reportIds, benchmarkParam),
      queryFn: (signal) =>
        api.compareBacktests(
          {
            report_ids: [...reportIds],
            ...(benchmarkParam ? { benchmark: benchmarkParam } : {}),
          },
          signal,
        ),
      topics: BACKTEST_TOPICS,
      enabled: reportIds.length >= 2 && reportIds.length <= 5,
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
      setBenchmarkParam(next);
    }
  };

  const applyCustomEtfBenchmark = () => {
    const parsed = resolveCustomEtfBenchmark(customEtfInput);
    if (!parsed.valid) {
      setCustomEtfError(parsed.error);
      return;
    }
    setCustomEtfError(null);
    setBenchmarkParam(parsed.benchmark);
  };

  if (compareQuery.isPending && !data) {
    return (
      <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-4 sm:p-5">
        <Skeleton className="h-12 w-96 rounded-xl" />
        <Skeleton className="h-64 w-full rounded-xl" />
        <Skeleton className="h-64 w-full rounded-xl" />
      </div>
    );
  }

  if (compareQuery.error && !data) {
    return (
      <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-4 sm:p-5">
        <div>
          <Button type="button" size="sm" variant="ghost" onClick={onBack}>
            <ArrowLeft className="size-3.5" />
            返回报告列表
          </Button>
        </div>
        <ErrorBanner error={compareQuery.error} />
      </div>
    );
  }

  if (!data) return null;

  const benchmarkLabel = formatBenchmarkSecurity(data.benchmark_security);
  const diffCount = data.config_diffs.filter((d) => d.has_diff).length;
  const visibleConfigRows = onlyDiffs
    ? data.config_diffs.filter((d) => d.has_diff)
    : data.config_diffs;

  return (
    <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-4 sm:p-5">
      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={onBack}
                className="-ml-1.5 h-6 px-1.5 text-2xs text-muted-foreground hover:text-foreground"
              >
                <ArrowLeft className="size-3.5" />
                返回报告列表
              </Button>
              <Badge tone="mute">{data.reports.length} 份报告并排对比</Badge>
              {data.aligned_dates.length > 0 && (
                <Badge tone="mute" className="font-mono tabular-nums">
                  对齐区间 {data.aligned_dates[0]} ~ {data.aligned_dates.at(-1)}（
                  {data.aligned_dates.length} 交易日）
                </Badge>
              )}
            </div>

            <h2 className="flex items-center gap-2 text-[16px] font-semibold tracking-[-0.015em] text-foreground">
              <GitCompareArrows aria-hidden className="size-4 text-muted-foreground" />
              多回测报告并排对比
            </h2>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span className="text-2xs font-medium text-muted-foreground">统一对比基准</span>
            <div className="w-56">
              <Select
                items={benchmarkSelectItems}
                value={effectiveSelectValue}
                onValueChange={handleBenchmarkSelect}
              >
                <SelectTrigger size="sm" aria-label="对比视图切换基准">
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
                  aria-label="对比视图自定义基准 ETF 代码"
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

            <RefreshButton
              tip="刷新多报告对比数据"
              aria-label="刷新多报告对比数据"
              refreshing={compareQuery.isRefetching}
              onRefresh={() => refetchAll(compareQuery)}
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 pt-0.5 text-xs">
          {data.reports.map((rep, idx) => {
            const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
            return (
              <span
                key={rep.summary.report_id}
                className="inline-flex items-center gap-1.5 rounded-md border border-border-soft bg-inset/60 px-2.5 py-1"
              >
                <i aria-hidden className={cn("size-2.5 flex-none rounded-full", style.dotClass)} />
                <Link
                  to="/backtests/$reportId"
                  params={{ reportId: rep.summary.report_id }}
                  className="font-medium text-foreground hover:text-primary hover:underline"
                >
                  {rep.summary.name}
                </Link>
                {rep.summary.origin === "canvas_replay" && <Badge tone="mute">画布回放转存</Badge>}
              </span>
            );
          })}
        </div>
      </Card>

      {compareQuery.error && <ErrorBanner error={compareQuery.error} />}
      {customEtfError && (
        <Banner tone="warn" variant="inline" role="alert">
          {customEtfError}
        </Banner>
      )}

      <section aria-label="配置差异对比">
        <Card className="overflow-hidden">
          <CardHeader
            title="配置差异对比"
            aside={
              <div className="flex items-center gap-3">
                <Badge tone={diffCount > 0 ? "warn" : "mute"} className="font-mono tabular-nums">
                  {diffCount} 项差异 / 共 {data.config_diffs.length} 项
                </Badge>
                <div className="flex items-center gap-1.5 text-2xs">
                  <span className="text-muted-foreground">仅看差异项</span>
                  <Switch
                    size="sm"
                    aria-label="仅看配置差异项"
                    checked={onlyDiffs}
                    onCheckedChange={setOnlyDiffs}
                  />
                </div>
              </div>
            }
          />
          {visibleConfigRows.length === 0 ? (
            <div className="px-4 py-5 text-center text-xs text-muted-foreground">
              所选报告在全部回测配置维度上完全一致。
            </div>
          ) : (
            <div className="overflow-x-auto">
              <DataTable>
                <DataTableHeader>
                  <tr>
                    <DataTableHead className="w-44">配置维度</DataTableHead>
                    <DataTableHead className="w-24">比对结论</DataTableHead>
                    {data.reports.map((rep, idx) => {
                      const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
                      return (
                        <DataTableHead key={rep.summary.report_id}>
                          <span className="inline-flex items-center gap-1.5">
                            <i
                              aria-hidden
                              className={cn("size-2 flex-none rounded-full", style.dotClass)}
                            />
                            <span className="max-w-[220px] truncate text-foreground">
                              {rep.summary.name}
                            </span>
                          </span>
                        </DataTableHead>
                      );
                    })}
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {visibleConfigRows.map((row) => (
                    <DataTableRow
                      key={row.key}
                      className={row.has_diff ? "bg-warn-surface/40" : undefined}
                    >
                      <DataTableCell className="font-medium text-foreground">
                        {row.label}
                      </DataTableCell>
                      <DataTableCell>
                        <Badge tone={row.has_diff ? "warn" : "mute"}>
                          {row.has_diff ? "存在差异" : "一致"}
                        </Badge>
                      </DataTableCell>
                      {data.reports.map((rep) => {
                        const val = row.values[rep.summary.report_id] ?? "—";
                        return (
                          <DataTableCell
                            key={rep.summary.report_id}
                            className={cn(
                              "max-w-xs whitespace-normal font-mono text-2xs leading-relaxed break-words tabular-nums",
                              row.has_diff ? "font-medium text-foreground" : "text-muted-foreground",
                            )}
                          >
                            {val}
                          </DataTableCell>
                        );
                      })}
                    </DataTableRow>
                  ))}
                </DataTableBody>
              </DataTable>
            </div>
          )}
        </Card>
      </section>

      <Card className="overflow-hidden">
        <CardHeader
          title="叠加净值与基准对比曲线"
          aside={
            <span className="font-mono text-2xs text-muted-foreground tabular-nums">
              基准 {benchmarkLabel} · 1.0000 起始归一
            </span>
          }
        />
        <BacktestComparisonNavChart
          reports={data.reports}
          series={data.aligned_series}
          benchmarkLabel={benchmarkLabel}
          benchmarkAvailable={data.benchmark_available}
        />
      </Card>

      <section aria-label="核心绩效指标并排对比">
        <Card className="overflow-hidden">
          <CardHeader
            title="核心绩效指标并排对比"
            aside={
              <span className="text-2xs text-muted-foreground">
                统一对比基准：{benchmarkLabel}
              </span>
            }
          />
          <div className="overflow-x-auto">
            <DataTable>
              <DataTableHeader>
                <tr>
                  <DataTableHead className="w-52">绩效指标</DataTableHead>
                  {data.reports.map((rep, idx) => {
                    const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
                    return (
                      <DataTableHead key={rep.summary.report_id} numeric>
                        <span className="inline-flex items-center justify-end gap-1.5">
                          <i
                            aria-hidden
                            className={cn("size-2 flex-none rounded-full", style.dotClass)}
                          />
                          <span className="max-w-[200px] truncate font-sans text-foreground">
                            {rep.summary.name}
                          </span>
                        </span>
                      </DataTableHead>
                    );
                  })}
                </tr>
              </DataTableHeader>
              <DataTableBody>
                <DataTableRow>
                  <DataTableCell className="font-medium text-foreground">起始总本金</DataTableCell>
                  {data.reports.map((rep) => (
                    <DataTableCell
                      key={rep.summary.report_id}
                      numeric
                      className="text-muted-foreground tabular-nums"
                    >
                      {yuan(rep.summary.initial_capital)} 元
                    </DataTableCell>
                  ))}
                </DataTableRow>

                <DataTableRow>
                  <DataTableCell className="font-medium text-foreground">期末总资产</DataTableCell>
                  {data.reports.map((rep) => (
                    <DataTableCell
                      key={rep.summary.report_id}
                      numeric
                      className="font-medium text-foreground tabular-nums"
                    >
                      {rep.summary.ending_equity != null
                        ? `${yuan(rep.summary.ending_equity)} 元`
                        : "—"}
                    </DataTableCell>
                  ))}
                </DataTableRow>

                {data.metric_rows.map((row: BacktestMetricComparisonRow) => (
                  <DataTableRow key={row.key}>
                    <DataTableCell className="font-medium text-foreground">
                      {row.label}
                    </DataTableCell>
                    {data.reports.map((rep) => {
                      const cell = formatMetricCell(
                        row.key,
                        row.values[rep.summary.report_id],
                        data.benchmark_available,
                      );
                      return (
                        <DataTableCell
                          key={rep.summary.report_id}
                          numeric
                          className={cn(
                            "tabular-nums",
                            row.key === "total_return" && "font-semibold",
                            cell.toneClass,
                          )}
                        >
                          {cell.text}
                        </DataTableCell>
                      );
                    })}
                  </DataTableRow>
                ))}
              </DataTableBody>
            </DataTable>
          </div>
        </Card>
      </section>
    </div>
  );
}
