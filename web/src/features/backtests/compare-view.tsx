import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { ArrowLeft, BarChart3, GitCompareArrows, Receipt, SlidersHorizontal } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { BACKTEST_TOPICS, queryKeys } from "@/shared/api/queries";
import {
  api,
  type BacktestAlignedComparisonPoint,
  type BacktestComparisonResponse,
  type BacktestMetricComparisonRow,
  type ComparedBacktestReport,
} from "@/shared/api/resources";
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
import { UNKNOWN, roundDecimal, shares, yuan } from "@/shared/lib/format";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { useOrigin } from "@/shared/lib/return-link";
import type { BacktestCompareTab } from "@/shared/lib/search";
import { cn } from "@/shared/lib/utils";
import { SidePill } from "@/features/trading-desk/plans/helpers";

import {
  CUSTOM_ETF_OPTION,
  formatBenchmarkSecurity,
  getBenchmarkIndexOptions,
  maxDrawdownPercent,
  pnlToneClass,
  resolveCustomEtfBenchmark,
  securityBenchmarkToken,
  shortMonthDay,
  signedRatioPercent,
  unsignedRatioPercent,
} from "./helpers";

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

const CHART_W = 860;
const CHART_H = 260;
const PAD_L = 56;
const PAD_R = 18;
const PAD_T = 18;
const PAD_B = 28;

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
                  {shortMonthDay(pt.trading_date)}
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
  if (key === "sharpe_ratio" || key === "calmar_ratio" || key === "profit_loss_ratio") {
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

type CommonPeriod = NonNullable<BacktestComparisonResponse["common_period"]>;
type FillDiff = CommonPeriod["fill_diffs"][number];

const FILL_DIFFERENCE_LABELS = {
  presence: "部分报告无成交",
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
  period,
  range,
}: {
  reports: ComparedBacktestReport[];
  period: CommonPeriod;
  range: string;
}) {
  const pagination = usePagination({ initialPageSize: 20, resetDeps: [reports] });
  const rows = paginateItems(period.fill_diffs, pagination.page, pagination.pageSize);
  const unitNames = new Map(reports[0]?.locked_config.units.map((u) => [u.unit_id, u.name]));
  const excluded = reports.flatMap((report) =>
    report.locked_config.units
      .filter((unit) => !period.comparable_unit_ids.includes(unit.unit_id))
      .map((unit) => report.summary.name + " · " + unit.name),
  );
  return (
    <section aria-label="跨报告成交差异">
      <Card className="overflow-hidden">
        <CardHeader
          title="跨报告成交差异"
          aside={<span className="tabular-nums">共同完整区间 {range}</span>}
        />
        {excluded.length > 0 && (
          <p className="border-b border-border-soft px-4 py-2 text-xs text-muted-foreground">
            以下单元在部分报告中缺失，成交不可比。{excluded.join("、")}
          </p>
        )}
        {rows.length === 0 ? (
          <p className="px-4 py-5 text-center text-xs text-muted-foreground">
            {period.comparable_unit_ids.length === 0
              ? "所选报告没有标识相同的回测单元，无法比较成交。"
              : "共同完整区间内，可比单元的逐日成交汇总无差异。"}
          </p>
        ) : (
          <>
            <DataTable>
              <DataTableHeader>
                <tr>
                  <DataTableHead>交易日 / 单元</DataTableHead>
                  <DataTableHead>证券 / 方向</DataTableHead>
                  <DataTableHead>差异项</DataTableHead>
                  <DataTableHead>报告</DataTableHead>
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
                  {reports.map(({ summary }, index) => {
                    const value = row.values[summary.report_id];
                    return (
                      <DataTableRow key={summary.report_id}>
                        {index === 0 && (
                          <>
                            <DataTableCell rowSpan={reports.length}>
                              <div className="font-mono tabular-nums">{row.trading_date}</div>
                              <span className="text-muted-foreground" title={row.unit_id}>
                                {unitNames.get(row.unit_id) ?? row.unit_id}
                              </span>
                            </DataTableCell>
                            <DataTableCell rowSpan={reports.length}>
                              <div className="mb-1"><SecurityLabel security={row.security} /></div>
                              <SidePill side={row.side} />
                            </DataTableCell>
                            <DataTableCell rowSpan={reports.length}>
                              {row.split_only ? (
                                <Badge tone="mute">仅拆分不同（{differenceLabels(row)}）</Badge>
                              ) : (
                                <div className="max-w-40 whitespace-normal text-warn-fg">
                                  {differenceLabels(row)}
                                </div>
                              )}
                            </DataTableCell>
                          </>
                        )}
                        <DataTableCell className="max-w-56 truncate" title={summary.name}>
                          {summary.name}
                        </DataTableCell>
                        {value ? (
                          <>
                            <DataTableCell numeric>{shares(value.shares)}</DataTableCell>
                            <DataTableCell numeric>{yuan(value.amount)}</DataTableCell>
                            <DataTableCell numeric>{roundDecimal(value.weighted_price, 6)}</DataTableCell>
                            <DataTableCell numeric>{yuan(value.fees)}</DataTableCell>
                            <DataTableCell numeric>{value.order_count}</DataTableCell>
                            <DataTableCell numeric>{value.fill_count}</DataTableCell>
                          </>
                        ) : (
                          <DataTableCell colSpan={6} className="text-center text-faint">无成交</DataTableCell>
                        )}
                      </DataTableRow>
                    );
                  })}
                </DataTableBody>
              ))}
            </DataTable>
            <PaginationBar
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
  reportIds: readonly string[];
  initialBenchmark?: string;
  activeTab?: BacktestCompareTab;
  onBack: () => void;
}

export function BacktestCompareView({
  reportIds,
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

  const benchmarkParam = initialBenchmark ?? null;
  const reportIdsKey = reportIds.join(",");
  useEffect(() => {
    setUseCommonPeriod(false);
    setBenchmarkChoice("");
    setCustomEtfInput("");
    setCustomEtfError(null);
  }, [reportIdsKey]);

  const setCompareSearch = (
    patch: { benchmark?: string; tab?: BacktestCompareTab },
    replace = true,
  ) => {
    void navigate({
      to: "/backtests/compare",
      replace,
      search: (prev) => ({
        ...prev,
        ids: reportIdsKey,
        ...patch,
      }),
    });
  };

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

  if (reportIds.length < 2) {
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
              title="请选择 2 至 5 份已完成报告进行对比"
              description="返回历史回测列表勾选需要对比的报告。"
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

  return (
    <div className="flex h-full min-h-0 flex-col bg-background">
      <header className="flex min-h-11 flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-background px-3 py-1 sm:px-4">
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
          <h1 className="flex items-center gap-2 text-[14px] font-semibold tracking-[-0.015em] text-foreground">
            <GitCompareArrows aria-hidden className="size-4 text-muted-foreground" />
            <span>多回测报告并排对比</span>
          </h1>
          <Badge tone="mute">{data.reports.length} 份报告并排对比</Badge>
          {data.aligned_dates.length > 0 && (
            <span className="hidden font-mono text-2xs text-muted-foreground tabular-nums xl:inline">
              对齐区间 {data.aligned_dates[0]} ~ {data.aligned_dates.at(-1)}（
              {data.aligned_dates.length} 交易日）
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {common && (
            <label className="flex items-center gap-1.5 text-2xs text-muted-foreground">
              <span className="hidden font-mono tabular-nums lg:inline">共同完整区间 {commonRange}</span>
              <span className="lg:hidden">共同区间</span>
              <Switch
                size="sm"
                aria-label="按共同完整区间比较净值和绩效"
                checked={useCommonPeriod}
                onCheckedChange={setUseCommonPeriod}
              />
            </label>
          )}

          <div className="w-48">
            <Select
              items={benchmarkSelectItems}
              value={effectiveSelectValue}
              onValueChange={handleBenchmarkSelect}
            >
              <SelectTrigger size="sm" aria-label="对比视图切换基准" className="h-7 text-2xs">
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
              <Button type="submit" size="sm" variant="secondary" className="h-7 px-2">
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

      <div className="flex flex-none items-center gap-2 border-b border-border-soft bg-inset/60 px-3 py-1.5 lg:hidden">
        <span className="text-2xs font-medium text-muted-foreground">视图</span>
        <div className="flex items-center gap-1">
          <Button
            type="button"
            size="sm"
            variant={resolvedTab === "performance" ? "secondary" : "ghost"}
            className="h-7 px-2.5 text-2xs"
            onClick={() => setCompareSearch({ tab: undefined }, false)}
          >
            净值与绩效
          </Button>
          <Button
            type="button"
            size="sm"
            variant={resolvedTab === "config" ? "secondary" : "ghost"}
            className="h-7 px-2.5 text-2xs"
            onClick={() => setCompareSearch({ tab: "config" }, false)}
          >
            配置差异
          </Button>
          {common && (
            <Button
              type="button"
              size="sm"
              variant={resolvedTab === "fills" ? "secondary" : "ghost"}
              className="h-7 px-2.5 text-2xs"
              onClick={() => setCompareSearch({ tab: "fills" }, false)}
            >
              成交差异
            </Button>
          )}
        </div>
      </div>

      <div className="flex min-h-0 flex-1 overflow-hidden">
        <aside
          aria-label="对比视图导航"
          className="hidden w-[204px] flex-none flex-col gap-4 overflow-y-auto border-r border-border-soft bg-inset/50 px-2.5 py-3 lg:flex"
        >
          <div className="space-y-0.5">
            <div className="px-2 pb-1 text-[11px] font-medium text-faint">对比维度</div>
            <button
              type="button"
              aria-current={resolvedTab === "performance" ? "page" : undefined}
              onClick={() => setCompareSearch({ tab: undefined }, false)}
              className={cn(
                "flex h-8 w-full cursor-pointer items-center gap-2 rounded-lg px-2 text-xs transition-colors",
                resolvedTab === "performance"
                  ? "bg-accent font-medium text-foreground"
                  : "text-sidebar-foreground hover:bg-overlay/[.045] hover:text-foreground",
              )}
            >
              <BarChart3 className="size-3.5 flex-none" />
              <span>净值与绩效</span>
            </button>
            <button
              type="button"
              aria-current={resolvedTab === "config" ? "page" : undefined}
              onClick={() => setCompareSearch({ tab: "config" }, false)}
              className={cn(
                "flex h-8 w-full cursor-pointer items-center gap-2 rounded-lg px-2 text-xs transition-colors",
                resolvedTab === "config"
                  ? "bg-accent font-medium text-foreground"
                  : "text-sidebar-foreground hover:bg-overlay/[.045] hover:text-foreground",
              )}
            >
              <SlidersHorizontal className="size-3.5 flex-none" />
              <span>配置差异</span>
              {diffCount > 0 && (
                <span className="ml-auto inline-grid h-[18px] min-w-[20px] place-items-center rounded-full border border-warn-border bg-warn-surface px-1 font-mono text-[10px] leading-none font-semibold text-warn-fg tabular-nums">
                  {diffCount}
                </span>
              )}
            </button>
            {common && (
              <button
                type="button"
                aria-current={resolvedTab === "fills" ? "page" : undefined}
                onClick={() => setCompareSearch({ tab: "fills" }, false)}
                className={cn(
                  "flex h-8 w-full cursor-pointer items-center gap-2 rounded-lg px-2 text-xs transition-colors",
                  resolvedTab === "fills"
                    ? "bg-accent font-medium text-foreground"
                    : "text-sidebar-foreground hover:bg-overlay/[.045] hover:text-foreground",
                )}
              >
                <Receipt className="size-3.5 flex-none" />
                <span>成交差异</span>
                <span className="ml-auto font-mono text-2xs text-muted-foreground tabular-nums">
                  {common.fill_diffs.length}
                </span>
              </button>
            )}
          </div>

          <div className="space-y-1.5 border-t border-border-soft pt-3">
            <div className="px-2 text-[11px] font-medium text-faint">参与报告</div>
            <ul className="space-y-1">
              {data.reports.map((rep, idx) => {
                const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
                return (
                  <li
                    key={rep.summary.report_id}
                    className="flex items-start gap-2 rounded-md px-2 py-1.5 text-xs hover:bg-overlay/[.04]"
                  >
                    <i
                      aria-hidden
                      className={cn("mt-1.5 size-2 flex-none rounded-full", style.dotClass)}
                    />
                    <div className="min-w-0 flex-1">
                      <Link
                        to="/backtests/$reportId"
                        params={{ reportId: rep.summary.report_id }}
                        search={{ from: origin }}
                        className="block truncate font-medium text-foreground hover:text-primary hover:underline"
                      >
                        {rep.summary.name}
                      </Link>
                      <div className="font-mono text-[10.5px] text-faint tabular-nums">
                        {rep.summary.start_date} ~ {rep.summary.end_date}
                      </div>
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        </aside>

        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden p-3.5 sm:p-4">
          {resolvedTab === "performance" && (
            <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 overflow-y-auto xl:grid-cols-12 xl:overflow-hidden">
              <Card className="flex flex-col overflow-hidden xl:col-span-7">
                <CardHeader
                  title="净值对比曲线"
                  aside={
                    <span className="text-2xs text-muted-foreground">
                      {active === data ? "各报告原区间" : commonRange} · 基准 {benchmarkLabel}
                    </span>
                  }
                />
                <p className="flex-none border-b border-border-soft px-4 py-2 text-xs text-muted-foreground">
                  {!common
                    ? "所选报告没有共同完整交易区间，无法比较区间绩效和成交。下方展示各报告原区间。"
                    : useCommonPeriod
                      ? "仅比较各报告均已收盘的交易日。组合按前次收盘总资产归一，承接原持仓。报告首日按初始本金归一。"
                      : "各报告按原区间计算净值和绩效，曲线空缺处为报告未覆盖的交易日。"}
                </p>
                <BacktestComparisonNavChart
                  reports={data.reports}
                  series={active.aligned_series}
                  benchmarkLabel={benchmarkLabel}
                  benchmarkAvailable={active.benchmark_available}
                />
              </Card>

              <section
                aria-label="核心绩效指标并排对比"
                className="flex min-h-[280px] flex-col xl:col-span-5 xl:min-h-0"
              >
                <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
                  <CardHeader
                    title="核心绩效指标并排对比"
                    aside={
                      <span className="text-2xs text-muted-foreground">基准 {benchmarkLabel}</span>
                    }
                  />
                  <div className="min-h-0 flex-1 overflow-auto">
                    <DataTable>
                      <DataTableHeader>
                        <tr>
                          <DataTableHead className="w-40">绩效指标</DataTableHead>
                          {data.reports.map((rep, idx) => {
                            const style = REPORT_SERIES_PALETTE[idx % REPORT_SERIES_PALETTE.length]!;
                            return (
                              <DataTableHead key={rep.summary.report_id} numeric>
                                <span className="inline-flex items-center justify-end gap-1.5">
                                  <i
                                    aria-hidden
                                    className={cn("size-2 flex-none rounded-full", style.dotClass)}
                                  />
                                  <span className="max-w-[140px] truncate font-sans text-foreground">
                                    {rep.summary.name}
                                  </span>
                                </span>
                              </DataTableHead>
                            );
                          })}
                        </tr>
                      </DataTableHeader>
                      <DataTableBody>
                        {active.metric_rows.map((row: BacktestMetricComparisonRow) => (
                          <DataTableRow key={row.key}>
                            <DataTableCell className="font-medium text-foreground">
                              {row.label}
                            </DataTableCell>
                            {data.reports.map((rep) => {
                              const cell = formatMetricCell(
                                row.key,
                                row.values[rep.summary.report_id],
                                active.benchmark_available,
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
          )}

          {resolvedTab === "config" && (
            <section aria-label="配置差异对比" className="flex min-h-0 flex-1 flex-col">
              <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
                <CardHeader
                  title="配置差异对比"
                  aside={
                    <div className="flex items-center gap-3">
                      <Badge
                        tone={diffCount > 0 ? "warn" : "mute"}
                        className="font-mono tabular-nums"
                      >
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
                <div className="min-h-0 flex-1 overflow-auto">
                  {visibleConfigRows.length === 0 ? (
                    <div className="px-4 py-5 text-center text-xs text-muted-foreground">
                      所选报告在全部回测配置维度上完全一致。
                    </div>
                  ) : (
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
                                    row.has_diff
                                      ? "font-medium text-foreground"
                                      : "text-muted-foreground",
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
                  )}
                </div>
              </Card>
            </section>
          )}

          {resolvedTab === "fills" && common && (
            <div className="min-h-0 flex-1 overflow-auto">
              <FillDifferences reports={data.reports} period={common} range={commonRange} />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
