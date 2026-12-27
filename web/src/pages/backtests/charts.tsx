import { BarChart3, TrendingDown } from "lucide-react";
import { useId, useMemo, useState } from "react";

import type { BacktestEquityPoint } from "@/api/resources";
import { EmptyState } from "@/components/ui/empty-state";
import { isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/lib/decimal";
import { roundDecimal, signedPercent, yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

const NAV_W = 680;
const NAV_H = 224;
const DD_W = 520;
const DD_H = 224;
const PAD_L = 56;
const PAD_R = 16;
const PAD_T = 18;
const PAD_B = 28;

function shortDate(iso: string): string {
  return iso.length >= 10 ? iso.slice(5) : iso;
}

function deltaToneClass(value: string): string {
  if (!isNonZeroDecimal(value)) return "text-muted-foreground";
  return isPositiveDecimal(value) ? "text-gain-fg" : "text-loss-fg";
}

export function BacktestNavChart({
  data,
  benchmarkLabel,
  selectedDate,
  onSelectDate,
}: {
  data: readonly BacktestEquityPoint[];
  benchmarkLabel: string;
  selectedDate?: string | null;
  onSelectDate?: (tradingDate: string) => void;
}) {
  const gradId = useId();
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const points = useMemo(
    () =>
      data.map((pt) => ({
        raw: pt,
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
        className="min-h-[240px]"
      />
    );
  }

  const plotW = NAV_W - PAD_L - PAD_R;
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
  const xOf = (idx: number) =>
    points.length === 1 ? PAD_L + plotW / 2 : PAD_L + (idx / (points.length - 1)) * plotW;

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
  const xLabelIndices =
    points.length <= 5
      ? points.map((_, i) => i)
      : [0, Math.floor((points.length - 1) / 2), points.length - 1];

  const selectedIdx = selectedDate
    ? points.findIndex((p) => p.raw.trading_date === selectedDate)
    : -1;
  const activeIdx =
    hoveredIdx !== null && hoveredIdx < points.length
      ? hoveredIdx
      : selectedIdx >= 0
        ? selectedIdx
        : points.length - 1;
  const active = points[activeIdx]!.raw;

  const hitBounds = (idx: number) => {
    if (points.length === 1) return { x: PAD_L, width: plotW };
    const left = idx === 0 ? PAD_L : (xOf(idx - 1) + xOf(idx)) / 2;
    const right = idx === points.length - 1 ? PAD_L + plotW : (xOf(idx) + xOf(idx + 1)) / 2;
    return { x: left, width: Math.max(1, right - left) };
  };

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
              <b className={cn("font-semibold", deltaToneClass(active.daily_return_pct))}>
                {signedPercent(active.daily_return_pct)}
              </b>
            </span>
            <span>
              日盈亏{" "}
              <b className={cn("font-semibold", deltaToneClass(active.daily_pnl))}>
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

      <div className="px-2 py-2.5 sm:px-3">
        <svg
          role="img"
          aria-label="策略净值与对比基准曲线"
          viewBox={`0 0 ${NAV_W} ${NAV_H}`}
          className="h-[224px] w-full select-none overflow-visible"
          onMouseLeave={() => setHoveredIdx(null)}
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

            {xLabelIndices.map((idx) => {
              const p = points[idx]!;
              return (
                <text
                  key={`x-${p.raw.trading_date}`}
                  x={xOf(idx)}
                  y={NAV_H - 6}
                  textAnchor={
                    idx === 0 && points.length > 1
                      ? "start"
                      : idx === points.length - 1 && points.length > 1
                        ? "end"
                        : "middle"
                  }
                  fill="var(--faint)"
                  fontSize="10"
                  fontFamily="var(--font-mono)"
                >
                  {shortDate(p.raw.trading_date)}
                </text>
              );
            })}
          </g>

          {points.map((p, idx) => {
            const { x, width } = hitBounds(idx);
            return (
              <rect
                key={`hit-nav-${p.raw.trading_date}`}
                data-hit-date={p.raw.trading_date}
                x={x}
                y={0}
                width={width}
                height={NAV_H}
                fill="transparent"
                className="cursor-pointer"
                onMouseEnter={() => setHoveredIdx(idx)}
                onClick={() => {
                  setHoveredIdx(idx);
                  onSelectDate?.(p.raw.trading_date);
                }}
              />
            );
          })}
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
  selectedDate?: string | null;
  onSelectDate?: (tradingDate: string) => void;
}) {
  const gradId = useId();
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const points = useMemo(
    () =>
      data.map((pt) => ({
        raw: pt,
        ddPct: Math.min(0, Number(pt.drawdown_pct) || 0),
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
        className="min-h-[240px]"
      />
    );
  }

  const plotW = DD_W - PAD_L - PAD_R;
  const plotH = DD_H - PAD_T - PAD_B;

  const minDd = Math.min(0, ...points.map((p) => p.ddPct));
  const span = Math.abs(minDd) || 2;
  const yMin = minDd - span * 0.16;
  const yMax = span * 0.04;
  const ySpan = yMax - yMin || 2;

  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;
  const zeroY = yOf(0);
  const xOf = (idx: number) =>
    points.length === 1 ? PAD_L + plotW / 2 : PAD_L + (idx / (points.length - 1)) * plotW;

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
  const xLabelIndices =
    points.length <= 5
      ? points.map((_, i) => i)
      : [0, Math.floor((points.length - 1) / 2), points.length - 1];

  const selectedIdx = selectedDate
    ? points.findIndex((p) => p.raw.trading_date === selectedDate)
    : -1;
  const activeIdx =
    hoveredIdx !== null && hoveredIdx < points.length
      ? hoveredIdx
      : selectedIdx >= 0
        ? selectedIdx
        : points.length - 1;
  const active = points[activeIdx]!.raw;
  const activeDdNonZero = Number(active.drawdown_pct) < 0;

  const hitBounds = (idx: number) => {
    if (points.length === 1) return { x: PAD_L, width: plotW };
    const left = idx === 0 ? PAD_L : (xOf(idx - 1) + xOf(idx)) / 2;
    const right = idx === points.length - 1 ? PAD_L + plotW : (xOf(idx) + xOf(idx + 1)) / 2;
    return { x: left, width: Math.max(1, right - left) };
  };

  return (
    <div className="flex flex-col">
      <div className="flex flex-col gap-1 border-b border-border-soft bg-inset/45 px-4 py-2 text-2xs">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono tabular-nums">
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span>
            当日水下回撤{" "}
            <b className={cn("font-semibold", activeDdNonZero ? "text-loss-fg" : "text-foreground")}>
              {roundDecimal(active.drawdown_pct, 2)}%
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

      <div className="px-2 py-2.5 sm:px-3">
        <svg
          role="img"
          aria-label="水下回撤曲线"
          viewBox={`0 0 ${DD_W} ${DD_H}`}
          className="h-[224px] w-full select-none overflow-visible"
          onMouseLeave={() => setHoveredIdx(null)}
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

            {xLabelIndices.map((idx) => {
              const p = points[idx]!;
              return (
                <text
                  key={`x-dd-${p.raw.trading_date}`}
                  x={xOf(idx)}
                  y={DD_H - 6}
                  textAnchor={
                    idx === 0 && points.length > 1
                      ? "start"
                      : idx === points.length - 1 && points.length > 1
                        ? "end"
                        : "middle"
                  }
                  fill="var(--faint)"
                  fontSize="10"
                  fontFamily="var(--font-mono)"
                >
                  {shortDate(p.raw.trading_date)}
                </text>
              );
            })}
          </g>

          {points.map((p, idx) => {
            const { x, width } = hitBounds(idx);
            return (
              <rect
                key={`hit-dd-${p.raw.trading_date}`}
                data-hit-date={p.raw.trading_date}
                x={x}
                y={0}
                width={width}
                height={DD_H}
                fill="transparent"
                className="cursor-pointer"
                onMouseEnter={() => setHoveredIdx(idx)}
                onClick={() => {
                  setHoveredIdx(idx);
                  onSelectDate?.(p.raw.trading_date);
                }}
              />
            );
          })}
        </svg>
      </div>
    </div>
  );
}
