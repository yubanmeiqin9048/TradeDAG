import { Activity, BarChart3, Layers, TrendingDown } from "lucide-react";
import { useId, useMemo, useState } from "react";

import type { BacktestEquityPoint, BacktestScopePerformance } from "@/shared/api/resources";
import { type ChartDateSelection, useChartDateAxis } from "@/shared/components/chart-date-axis";
import { EmptyState } from "@/shared/ui/empty-state";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { pnlToneClass } from "@/shared/lib/backtest-trace";
import { signedYuan } from "@/shared/lib/decimal";
import {
  maxDrawdownPercent,
  roundDecimal,
  signedRatioPercent,
  unsignedRatioPercent,
  yuan,
} from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";

const NAV_W = 680;
const NAV_H = 196;
const DD_W = 680;
const DD_H = 180;
const ROLL_W = 540;
const ROLL_H = 220;
const PAD_L = 56;
const PAD_R = 16;
const PAD_T = 16;
const PAD_B = 26;

export function BacktestNavChart({
  data,
  benchmarkLabel,
  selectedDate,
  onSelectDate,
}: {
  data: readonly BacktestEquityPoint[];
  benchmarkLabel: string;
} & ChartDateSelection) {
  const gradId = useId();
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: NAV_W - PAD_L - PAD_R,
    height: NAV_H,
    selectedDate,
    onSelectDate,
  });

  const points = useMemo(
    () =>
      data.map((pt) => ({
        nav: Number(pt.nav),
        bench: pt.benchmark_nav != null ? Number(pt.benchmark_nav) : null,
      })),
    [data],
  );

  if (points.length === 0) {
    return (
      <EmptyState
        compact
        icon={BarChart3}
        title="尚无日度净值序列"
        description="回测任务推进完成后将按交易日绘制单位净值与对比基准曲线"
        className="min-h-[248px]"
      />
    );
  }

  const plotH = NAV_H - PAD_T - PAD_B;

  const allVals = [1];
  for (const p of points) {
    if (Number.isFinite(p.nav)) allVals.push(p.nav);
    if (p.bench != null && Number.isFinite(p.bench)) allVals.push(p.bench);
  }
  const rawMin = Math.min(...allVals);
  const rawMax = Math.max(...allVals);
  const span = rawMax - rawMin || 0.04;
  const pad = span * 0.14;
  const yMin = Math.max(0, rawMin - pad);
  const yMax = rawMax + pad;
  const ySpan = yMax - yMin || 0.04;

  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;
  const active = data[activeIdx]!;

  const baseY = yOf(1);
  const navPath = points
    .map((p, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${yOf(p.nav).toFixed(1)}`)
    .join(" ");
  const areaPath =
    points.length > 1
      ? `${navPath} L ${xOf(points.length - 1).toFixed(1)} ${baseY.toFixed(1)} L ${xOf(0).toFixed(1)} ${baseY.toFixed(1)} Z`
      : "";

  const benchSegments: string[] = [];
  let inBenchSeg = false;
  for (let i = 0; i < points.length; i += 1) {
    const b = points[i]!.bench;
    if (b == null || !Number.isFinite(b)) {
      inBenchSeg = false;
      continue;
    }
    benchSegments.push(`${inBenchSeg ? "L" : "M"} ${xOf(i).toFixed(1)} ${yOf(b).toFixed(1)}`);
    inBenchSeg = true;
  }
  const benchPath = benchSegments.join(" ");

  const yTicks = [yMax, 1, yMin].filter(
    (val, idx, arr) => arr.findIndex((x) => Math.abs(x - val) < ySpan * 0.15) === idx,
  );
  return (
    <div className="flex flex-col">
      <div className="flex flex-col gap-1 border-b border-border-soft bg-inset/45 px-4 py-2 text-2xs">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono tabular-nums">
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span className="inline-flex items-center gap-1.5 text-muted-foreground">
            <i aria-hidden className="size-2 rounded-full bg-sim" />
            净值 <b className="font-semibold text-foreground">{roundDecimal(active.nav, 4)}</b>
          </span>
          <span className="inline-flex items-center gap-1.5 text-muted-foreground">
            <i aria-hidden className="h-0.5 w-2.5 bg-info" />
            基准（{benchmarkLabel}）{" "}
            <b className="font-semibold text-foreground">
              {active.benchmark_nav != null ? roundDecimal(active.benchmark_nav, 4) : "未知"}
            </b>
          </span>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono text-faint tabular-nums">
          <div className="flex flex-wrap items-center gap-3">
            <span>
              日收益{" "}
              <b className={cn("font-semibold", pnlToneClass(active.daily_return, "text-muted-foreground"))}>
                {signedRatioPercent(active.daily_return)}
              </b>
            </span>
            <span>
              日盈亏{" "}
              <b className={cn("font-semibold", pnlToneClass(active.daily_pnl, "text-muted-foreground"))}>
                {signedYuan(active.daily_pnl)}
              </b>{" "}
              元
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <span>总资产 {yuan(active.total_equity)} 元</span>
            <span>持仓 {active.holding_count} 只</span>
          </div>
        </div>
      </div>

      <div className="min-h-0 flex-1 px-2 py-2 sm:px-3">
        <svg
          role="img"
          aria-label="策略净值与对比基准曲线"
          viewBox={`0 0 ${NAV_W} ${NAV_H}`}
          className="h-[196px] w-full select-none overflow-visible"
          onMouseLeave={onMouseLeave}
        >
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--sim)" stopOpacity="0.16" />
              <stop offset="100%" stopColor="var(--sim)" stopOpacity="0.01" />
            </linearGradient>
          </defs>

          <g className="pointer-events-none">
            {yTicks.map((tick, idx) => {
              const y = yOf(tick);
              const isOne = Math.abs(tick - 1) < 0.0005;
              return (
                <g key={idx}>
                  <line
                    x1={PAD_L}
                    y1={y}
                    x2={NAV_W - PAD_R}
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

            {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}

            {benchPath && (
              <path
                d={benchPath}
                fill="none"
                stroke="var(--info)"
                strokeWidth={1.5}
                strokeDasharray="4 3"
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            )}

            {points.length > 1 && (
              <path
                d={navPath}
                fill="none"
                stroke="var(--sim)"
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            )}

            <line
              x1={xOf(activeIdx)}
              y1={PAD_T}
              x2={xOf(activeIdx)}
              y2={PAD_T + plotH}
              stroke="var(--border)"
              strokeWidth={1}
              strokeDasharray="2 2"
            />

            {points[activeIdx]!.bench != null && (
              <circle
                cx={xOf(activeIdx)}
                cy={yOf(points[activeIdx]!.bench!)}
                r={3}
                fill="var(--card)"
                stroke="var(--info)"
                strokeWidth={1.75}
              />
            )}
            <circle
              cx={xOf(activeIdx)}
              cy={yOf(points[activeIdx]!.nav)}
              r={4}
              fill="var(--sim)"
              stroke="var(--card)"
              strokeWidth={1.5}
            />
          </g>
          {axis}
        </svg>
      </div>
    </div>
  );
}

export function BacktestDrawdownChart({
  data,
  selectedDate,
  onSelectDate,
}: {
  data: readonly BacktestEquityPoint[];
} & ChartDateSelection) {
  const gradId = useId();
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: DD_W - PAD_L - PAD_R,
    height: DD_H,
    selectedDate,
    onSelectDate,
  });

  const points = useMemo(
    () =>
      data.map((pt) => ({
        ddPct: Math.min(0, (Number(pt.drawdown) || 0) * 100),
      })),
    [data],
  );

  if (points.length === 0) {
    return (
      <EmptyState
        compact
        icon={TrendingDown}
        title="尚无水下回撤序列"
        description="回测完成后展示逐日距历史峰值的水下回撤幅度"
        className="min-h-[248px]"
      />
    );
  }

  const plotH = DD_H - PAD_T - PAD_B;

  const minDd = Math.min(0, ...points.map((p) => p.ddPct));
  const span = Math.abs(minDd) || 2;
  const yMin = minDd - span * 0.16;
  const yMax = span * 0.04;
  const ySpan = yMax - yMin || 2;

  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;
  const zeroY = yOf(0);
  const active = data[activeIdx]!;

  const ddPath = points
    .map((p, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${yOf(p.ddPct).toFixed(1)}`)
    .join(" ");
  const areaPath =
    points.length > 1
      ? `${ddPath} L ${xOf(points.length - 1).toFixed(1)} ${zeroY.toFixed(1)} L ${xOf(0).toFixed(1)} ${zeroY.toFixed(1)} Z`
      : "";

  const yTicks = [0, minDd / 2, minDd].filter(
    (val, idx, arr) => arr.findIndex((x) => Math.abs(x - val) < ySpan * 0.15) === idx,
  );
  const activeDdNonZero = Number(active.drawdown) < 0;

  return (
    <div className="flex flex-col">
      <div className="flex flex-col gap-1 border-b border-border-soft bg-inset/45 px-4 py-2 text-2xs">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono tabular-nums">
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span>
            当日水下回撤{" "}
            <b className={cn("font-semibold", activeDdNonZero ? "text-loss-fg" : "text-foreground")}>
              {maxDrawdownPercent(active.drawdown, 2)}
            </b>
          </span>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono text-faint tabular-nums">
          <span>单位净值 {roundDecimal(active.nav, 4)}</span>
          <span>
            当日成交 {active.fill_count} 笔 · 费用 {yuan(active.fee_amount)} 元
          </span>
        </div>
      </div>

      <div className="min-h-0 flex-1 px-2 py-2 sm:px-3">
        <svg
          role="img"
          aria-label="水下回撤曲线"
          viewBox={`0 0 ${DD_W} ${DD_H}`}
          className="h-[180px] w-full select-none overflow-visible"
          onMouseLeave={onMouseLeave}
        >
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--loss)" stopOpacity="0.03" />
              <stop offset="100%" stopColor="var(--loss)" stopOpacity="0.20" />
            </linearGradient>
          </defs>

          <g className="pointer-events-none">
            {yTicks.map((tick, idx) => {
              const y = yOf(tick);
              const isZero = Math.abs(tick) < 0.001;
              return (
                <g key={idx}>
                  <line
                    x1={PAD_L}
                    y1={y}
                    x2={DD_W - PAD_R}
                    y2={y}
                    stroke={isZero ? "var(--border)" : "var(--border-soft)"}
                    strokeWidth={isZero ? 1 : 0.75}
                    strokeDasharray={isZero ? undefined : "3 3"}
                  />
                  <text
                    x={PAD_L - 8}
                    y={y + 3.5}
                    textAnchor="end"
                    fill="var(--faint)"
                    fontSize="10"
                    fontFamily="var(--font-mono)"
                  >
                    {isZero ? "0.0%" : `${tick.toFixed(1)}%`}
                  </text>
                </g>
              );
            })}

            {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}

            {points.length > 1 && (
              <path
                d={ddPath}
                fill="none"
                stroke="var(--loss)"
                strokeWidth={1.75}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            )}

            <line
              x1={xOf(activeIdx)}
              y1={PAD_T}
              x2={xOf(activeIdx)}
              y2={PAD_T + plotH}
              stroke="var(--border)"
              strokeWidth={1}
              strokeDasharray="2 2"
            />

            <circle
              cx={xOf(activeIdx)}
              cy={yOf(points[activeIdx]!.ddPct)}
              r={3.5}
              fill="var(--loss)"
              stroke="var(--card)"
              strokeWidth={1.5}
            />
          </g>
          {axis}
        </svg>
      </div>
    </div>
  );
}

export function BacktestPositionChart({
  data,
  selectedDate,
  onSelectDate,
  wide = false,
}: {
  data: readonly BacktestEquityPoint[];
  wide?: boolean;
} & ChartDateSelection) {
  const gradId = useId();
  const width = wide ? ROLL_W : DD_W;
  const height = wide ? ROLL_H : DD_H;
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: width - PAD_L - PAD_R,
    height,
    selectedDate,
    onSelectDate,
  });

  const points = useMemo(
    () =>
      data.map((pt) => ({
        posPct: Math.max(0, Math.min(100, (Number(pt.exposure.position_ratio) || 0) * 100)),
        largestPct: Math.max(0, Math.min(100, (Number(pt.exposure.largest_ratio) || 0) * 100)),
        limitPct:
          pt.exposure.position_limit != null
            ? Math.max(0, Math.min(100, Number(pt.exposure.position_limit) * 100))
            : null,
      })),
    [data],
  );

  if (points.length === 0) {
    return (
      <EmptyState
        compact
        icon={Layers}
        title="尚无日度仓位序列"
        description="回测完成后按日展示总仓位占比、最大单只集中度与单元总仓位上限"
        className="min-h-[200px]"
      />
    );
  }

  const plotH = height - PAD_T - PAD_B;
  const yOf = (pct: number) => PAD_T + ((100 - pct) / 100) * plotH;
  const zeroY = yOf(0);
  const active = data[activeIdx]!;

  const posPath = points
    .map((p, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${yOf(p.posPct).toFixed(1)}`)
    .join(" ");
  const areaPath =
    points.length > 1
      ? `${posPath} L ${xOf(points.length - 1).toFixed(1)} ${zeroY.toFixed(1)} L ${xOf(0).toFixed(1)} ${zeroY.toFixed(1)} Z`
      : "";
  const largestPath = points
    .map((p, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${yOf(p.largestPct).toFixed(1)}`)
    .join(" ");

  const limitSegments: string[] = [];
  let inLimit = false;
  for (let i = 0; i < points.length; i += 1) {
    const lim = points[i]!.limitPct;
    if (lim == null || !Number.isFinite(lim)) {
      inLimit = false;
      continue;
    }
    limitSegments.push(`${inLimit ? "L" : "M"} ${xOf(i).toFixed(1)} ${yOf(lim).toFixed(1)}`);
    inLimit = true;
  }
  const limitPath = limitSegments.join(" ");

  const yTicks = [100, 50, 0];

  return (
    <div className="flex flex-col">
      <div className="flex flex-col gap-1 border-b border-border-soft bg-inset/45 px-4 py-2 text-2xs">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono tabular-nums">
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <div className="flex flex-wrap items-center gap-3">
            <span className="inline-flex items-center gap-1.5 text-muted-foreground">
              <i aria-hidden className="size-2 rounded-full bg-info" />
              总仓位{" "}
              <b className="font-semibold text-foreground">
                {unsignedRatioPercent(active.exposure.position_ratio)}
              </b>
            </span>
            <span className="inline-flex items-center gap-1.5 text-muted-foreground">
              <i aria-hidden className="h-0.5 w-2.5 bg-chart-series-2" />
              最大单只{" "}
              <b className="font-semibold text-foreground">
                {unsignedRatioPercent(active.exposure.largest_ratio)}
              </b>
            </span>
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono text-faint tabular-nums">
          <span>
            持仓 {active.holding_count} 只 · 现金 {yuan(active.cash)} 元
          </span>
          <span>
            当日上限{" "}
            {active.exposure.position_limit != null
              ? unsignedRatioPercent(active.exposure.position_limit)
              : "未限制"}
          </span>
        </div>
      </div>

      <div className="min-h-0 flex-1 px-2 py-2 sm:px-3">
        <svg
          role="img"
          aria-label="每日仓位与集中度曲线"
          viewBox={`0 0 ${width} ${height}`}
          className={cn("w-full select-none overflow-visible", wide ? "h-[220px]" : "h-[180px]")}
          onMouseLeave={onMouseLeave}
        >
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--info)" stopOpacity="0.16" />
              <stop offset="100%" stopColor="var(--info)" stopOpacity="0.01" />
            </linearGradient>
          </defs>

          <g className="pointer-events-none">
            {yTicks.map((tick) => {
              const y = yOf(tick);
              return (
                <g key={tick}>
                  <line
                    x1={PAD_L}
                    y1={y}
                    x2={width - PAD_R}
                    y2={y}
                    stroke={tick === 0 ? "var(--border)" : "var(--border-soft)"}
                    strokeWidth={tick === 0 ? 1 : 0.75}
                    strokeDasharray={tick === 0 ? undefined : "3 3"}
                  />
                  <text
                    x={PAD_L - 8}
                    y={y + 3.5}
                    textAnchor="end"
                    fill="var(--faint)"
                    fontSize="10"
                    fontFamily="var(--font-mono)"
                  >
                    {tick}%
                  </text>
                </g>
              );
            })}

            {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}

            {limitPath && (
              <path
                d={limitPath}
                fill="none"
                stroke="var(--warn)"
                strokeWidth={1.25}
                strokeDasharray="4 3"
              />
            )}

            {points.length > 1 && (
              <path
                d={largestPath}
                fill="none"
                stroke="var(--chart-series-2)"
                strokeWidth={1.35}
                strokeDasharray="3 2.5"
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            )}

            {points.length > 1 && (
              <path
                d={posPath}
                fill="none"
                stroke="var(--info)"
                strokeWidth={1.85}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            )}

            <line
              x1={xOf(activeIdx)}
              y1={PAD_T}
              x2={xOf(activeIdx)}
              y2={PAD_T + plotH}
              stroke="var(--border)"
              strokeWidth={1}
              strokeDasharray="2 2"
            />

            <circle
              cx={xOf(activeIdx)}
              cy={yOf(points[activeIdx]!.posPct)}
              r={3.5}
              fill="var(--info)"
              stroke="var(--card)"
              strokeWidth={1.5}
            />
          </g>
          {axis}
        </svg>
      </div>
    </div>
  );
}

export function BacktestDailyPnlChart({
  data,
  selectedDate,
  onSelectDate,
}: {
  data: readonly BacktestEquityPoint[];
} & ChartDateSelection) {
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: DD_W - PAD_L - PAD_R,
    height: DD_H,
    selectedDate,
    onSelectDate,
  });

  const values = useMemo(() => data.map((pt) => Number(pt.daily_pnl) || 0), [data]);

  if (values.length === 0) {
    return (
      <EmptyState
        compact
        icon={BarChart3}
        title="尚无每日盈亏序列"
        description="回测完成后按交易日绘制每日净盈亏柱状图"
        className="min-h-[248px]"
      />
    );
  }

  const plotW = DD_W - PAD_L - PAD_R;
  const plotH = DD_H - PAD_T - PAD_B;
  const maxAbs = Math.max(1, ...values.map((v) => Math.abs(v))) * 1.15;
  const yOf = (val: number) => PAD_T + ((maxAbs - val) / (maxAbs * 2)) * plotH;
  const zeroY = yOf(0);
  const barWidth = Math.max(2, Math.min(14, (plotW / Math.max(values.length, 1)) * 0.66));
  const active = data[activeIdx]!;

  const yTicks = [maxAbs, 0, -maxAbs];

  return (
    <div className="flex flex-col">
      <div className="flex flex-col gap-1 border-b border-border-soft bg-inset/45 px-4 py-2 text-2xs">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono tabular-nums">
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span>
            当日总盈亏{" "}
            <b className={cn("font-semibold", pnlToneClass(active.daily_pnl))}>
              {signedYuan(active.daily_pnl)} 元
            </b>
          </span>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono text-faint tabular-nums">
          <span>
            日收益率{" "}
            <b className={cn("font-semibold", pnlToneClass(active.daily_return, "text-muted-foreground"))}>
              {signedRatioPercent(active.daily_return)}
            </b>
          </span>
          <span>
            成交 {active.fill_count} 笔 · 费用 {yuan(active.fee_amount)} 元
          </span>
        </div>
      </div>

      <div className="min-h-0 flex-1 px-2 py-2 sm:px-3">
        <svg
          role="img"
          aria-label="每日盈亏柱状图"
          viewBox={`0 0 ${DD_W} ${DD_H}`}
          className="h-[180px] w-full select-none overflow-visible"
          onMouseLeave={onMouseLeave}
        >
          <g className="pointer-events-none">
            {yTicks.map((tick, idx) => {
              const y = yOf(tick);
              const isZero = tick === 0;
              return (
                <g key={idx}>
                  <line
                    x1={PAD_L}
                    y1={y}
                    x2={DD_W - PAD_R}
                    y2={y}
                    stroke={isZero ? "var(--border)" : "var(--border-soft)"}
                    strokeWidth={isZero ? 1 : 0.75}
                    strokeDasharray={isZero ? undefined : "3 3"}
                  />
                  <text
                    x={PAD_L - 8}
                    y={y + 3.5}
                    textAnchor="end"
                    fill="var(--faint)"
                    fontSize="10"
                    fontFamily="var(--font-mono)"
                  >
                    {isZero ? "0" : `${tick > 0 ? "+" : ""}${Math.round(tick).toLocaleString("zh-CN")}`}
                  </text>
                </g>
              );
            })}

            {values.map((val, i) => {
              const cx = xOf(i);
              const y = val >= 0 ? yOf(val) : zeroY;
              const h = Math.max(1, Math.abs(yOf(val) - zeroY));
              const isSelected = i === activeIdx;
              const fill = val > 0 ? "var(--gain)" : val < 0 ? "var(--loss)" : "var(--border)";
              return (
                <rect
                  key={data[i]!.trading_date}
                  x={cx - barWidth / 2}
                  y={y}
                  width={barWidth}
                  height={h}
                  rx={1.5}
                  fill={fill}
                  fillOpacity={isSelected ? 1 : 0.68}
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

export function BacktestRollingChart({
  data,
}: {
  data: BacktestScopePerformance["risk"]["rolling"];
}) {
  const [mode, setMode] = useState<"return" | "volatility">("return");
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: ROLL_W - PAD_L - PAD_R,
    height: ROLL_H,
  });

  const values = useMemo(
    () =>
      data.map((r) => {
        const raw = mode === "return" ? r.return_rate : r.annualized_volatility;
        return raw != null ? Number(raw) * 100 : null;
      }),
    [data, mode],
  );

  if (data.length === 0) return null;

  const validVals = values.filter((v): v is number => v != null && Number.isFinite(v));
  if (validVals.length === 0) return null;

  const plotH = ROLL_H - PAD_T - PAD_B;
  const rawMin = Math.min(mode === "return" ? 0 : validVals[0]!, ...validVals);
  const rawMax = Math.max(mode === "return" ? 0 : validVals[0]!, ...validVals);
  const span = rawMax - rawMin || 2;
  const yMin = mode === "volatility" ? Math.max(0, rawMin - span * 0.12) : rawMin - span * 0.12;
  const yMax = rawMax + span * 0.12;
  const ySpan = yMax - yMin || 2;
  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;

  const segments: string[] = [];
  let inSeg = false;
  for (let i = 0; i < values.length; i += 1) {
    const v = values[i];
    if (v == null || !Number.isFinite(v)) {
      inSeg = false;
      continue;
    }
    segments.push(`${inSeg ? "L" : "M"} ${xOf(i).toFixed(1)} ${yOf(v).toFixed(1)}`);
    inSeg = true;
  }
  const path = segments.join(" ");
  const active = data[activeIdx]!;
  const stroke = mode === "return" ? "var(--sim)" : "var(--chart-series-2)";
  const yTicks =
    mode === "return"
      ? [yMax, 0, yMin].filter(
          (val, idx, arr) => arr.findIndex((x) => Math.abs(x - val) < ySpan * 0.15) === idx,
        )
      : [yMax, (yMax + yMin) / 2, yMin];

  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/40 px-4 py-2 text-2xs">
        <div className="flex flex-wrap items-center gap-3 font-mono tabular-nums">
          <span className="inline-flex items-center gap-1.5 font-sans font-semibold text-foreground">
            <Activity className="size-3.5 text-muted-foreground" />
            滚动 60 日趋势
          </span>
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span>
            累计收益{" "}
            <b className={cn("font-semibold", pnlToneClass(active.return_rate))}>
              {signedRatioPercent(active.return_rate)}
            </b>
          </span>
          <span>
            年化波动率{" "}
            <b className="font-semibold text-foreground">
              {unsignedRatioPercent(active.annualized_volatility)}
            </b>
          </span>
        </div>

        <ToggleGroup
          value={[mode]}
          onValueChange={(vals) => {
            const next = vals[0] as "return" | "volatility" | undefined;
            if (next) setMode(next);
          }}
          aria-label="滚动 60 日指标切换"
        >
          <ToggleGroupItem value="return" className="h-6 px-2 text-2xs">
            滚动收益率
          </ToggleGroupItem>
          <ToggleGroupItem value="volatility" className="h-6 px-2 text-2xs">
            年化波动率
          </ToggleGroupItem>
        </ToggleGroup>
      </div>

      <div className="px-2 py-2 sm:px-3">
        <svg
          role="img"
          aria-label={mode === "return" ? "滚动 60 日累计收益率曲线" : "滚动 60 日年化波动率曲线"}
          viewBox={`0 0 ${ROLL_W} ${ROLL_H}`}
          className="h-[220px] w-full select-none overflow-visible"
          onMouseLeave={onMouseLeave}
        >
          <g className="pointer-events-none">
            {yTicks.map((tick, idx) => {
              const y = yOf(tick);
              const isZero = mode === "return" && Math.abs(tick) < 0.001;
              return (
                <g key={idx}>
                  <line
                    x1={PAD_L}
                    y1={y}
                    x2={ROLL_W - PAD_R}
                    y2={y}
                    stroke={isZero ? "var(--border)" : "var(--border-soft)"}
                    strokeWidth={isZero ? 1 : 0.75}
                    strokeDasharray={isZero ? undefined : "3 3"}
                  />
                  <text
                    x={PAD_L - 8}
                    y={y + 3.5}
                    textAnchor="end"
                    fill="var(--faint)"
                    fontSize="10"
                    fontFamily="var(--font-mono)"
                  >
                    {tick.toFixed(1)}%
                  </text>
                </g>
              );
            })}

            {path && (
              <path
                d={path}
                fill="none"
                stroke={stroke}
                strokeWidth={1.85}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            )}

            <line
              x1={xOf(activeIdx)}
              y1={PAD_T}
              x2={xOf(activeIdx)}
              y2={PAD_T + plotH}
              stroke="var(--border)"
              strokeWidth={1}
              strokeDasharray="2 2"
            />

            {values[activeIdx] != null && (
              <circle
                cx={xOf(activeIdx)}
                cy={yOf(values[activeIdx]!)}
                r={3.5}
                fill={stroke}
                stroke="var(--card)"
                strokeWidth={1.5}
              />
            )}
          </g>
          {axis}
        </svg>
      </div>
    </div>
  );
}
