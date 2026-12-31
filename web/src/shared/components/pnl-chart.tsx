import { BarChart3 } from "lucide-react";
import { useId, useMemo, useState } from "react";

import type { OverviewDailyPnl } from "@/shared/api/resources";
import { EmptyState } from "@/shared/ui/empty-state";
import { isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/shared/lib/decimal";
import { maxDrawdownPercent, signedRatioPercent, yuan } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";

export type PnlChartMode = "cumulative" | "daily" | "drawdown";

const VIEW_W = 680;
const VIEW_H = 224;
const PAD_L = 58;
const PAD_R = 16;
const PAD_T = 18;
const PAD_B = 28;
const PLOT_W = VIEW_W - PAD_L - PAD_R;
const PLOT_H = VIEW_H - PAD_T - PAD_B;

function shortDate(iso: string): string {
  return iso.length >= 10 ? iso.slice(5) : iso;
}

function compactAxisYuan(value: number): string {
  if (Math.abs(value) >= 10000) {
    return `${(value / 10000).toFixed(1)}万`;
  }
  if (Math.abs(value) >= 1000) {
    return `${(value / 1000).toFixed(1)}k`;
  }
  return value.toFixed(0);
}

function pnlClass(value: string): string {
  if (!isNonZeroDecimal(value)) return "text-muted-foreground";
  return isPositiveDecimal(value) ? "text-gain-fg" : "text-loss-fg";
}

function signedPct(value: string): string {
  return signedRatioPercent(value, 2);
}

export function PnlChart({
  data,
  mode,
  selectedDate,
  onSelectDate,
}: {
  data: readonly OverviewDailyPnl[];
  mode: PnlChartMode;
  selectedDate?: string | null;
  onSelectDate?: (tradingDate: string) => void;
}) {
  const gradId = useId();
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const points = useMemo(
    () =>
      data.map((d) => ({
        raw: d,
        cum: Number(d.cumulative_pnl),
        day: Number(d.realized_pnl),
        dd: -Math.abs(Number(d.drawdown_amount)),
      })),
    [data],
  );

  if (!points.length) {
    return (
      <EmptyState
        compact
        icon={BarChart3}
        title="选定范围内尚无成交记录"
        description="产生买入或平仓卖出后，这里会按交易日绘制累计已实现收益曲线、每日盈亏分布与水下回撤"
        className="min-h-[248px]"
      />
    );
  }

  const values = points.map((p) => (mode === "cumulative" ? p.cum : mode === "daily" ? p.day : p.dd));
  const rawMin = Math.min(0, ...values);
  const rawMax = mode === "drawdown" ? 0 : Math.max(0, ...values);
  const span = rawMax - rawMin || 100;
  const pad = span * 0.14;
  const yMin = rawMin - (rawMin < 0 ? pad : span * 0.08);
  const yMax = mode === "drawdown" ? span * 0.04 : rawMax + (rawMax > 0 ? pad : span * 0.08);
  const ySpan = yMax - yMin || 1;

  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * PLOT_H;
  const zeroY = yOf(0);
  const xOf = (idx: number) =>
    points.length === 1 ? PAD_L + PLOT_W / 2 : PAD_L + (idx / (points.length - 1)) * PLOT_W;

  const lastCum = points[points.length - 1]!.cum;
  const lineColor =
    mode === "drawdown"
      ? "var(--loss)"
      : lastCum > 0
        ? "var(--gain)"
        : lastCum < 0
          ? "var(--loss)"
          : "var(--muted-foreground)";

  const seriesY = (p: (typeof points)[number]) => (mode === "drawdown" ? yOf(p.dd) : yOf(p.cum));
  const linePath = points.map((p, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${seriesY(p).toFixed(1)}`).join(" ");
  const areaPath =
    points.length > 1
      ? `${linePath} L ${xOf(points.length - 1).toFixed(1)} ${zeroY.toFixed(1)} L ${xOf(0).toFixed(1)} ${zeroY.toFixed(1)} Z`
      : "";

  const yTicks = [yMax, 0, yMin].filter(
    (val, idx, arr) => arr.findIndex((x) => Math.abs(x - val) < ySpan * 0.12) === idx,
  );
  const xLabelIndices =
    points.length <= 5 ? points.map((_, i) => i) : [0, Math.floor((points.length - 1) / 2), points.length - 1];

  const selectedIdx = selectedDate ? points.findIndex((p) => p.raw.trading_date === selectedDate) : -1;
  const activeIdx =
    hoveredIdx !== null && hoveredIdx < points.length
      ? hoveredIdx
      : selectedIdx >= 0
        ? selectedIdx
        : points.length - 1;
  const active = points[activeIdx]!.raw;

  const barStep = PLOT_W / Math.max(points.length, 1);
  const barWidth = Math.max(4, Math.min(28, barStep * 0.56));
  const hitBounds = (idx: number): { x: number; width: number } => {
    if (points.length === 1) return { x: PAD_L, width: PLOT_W };
    if (mode === "daily") {
      return { x: PAD_L + barStep * idx, width: barStep };
    }
    const left = idx === 0 ? PAD_L : (xOf(idx - 1) + xOf(idx)) / 2;
    const right = idx === points.length - 1 ? PAD_L + PLOT_W : (xOf(idx) + xOf(idx + 1)) / 2;
    return { x: left, width: Math.max(1, right - left) };
  };

  const ariaLabel =
    mode === "cumulative" ? "累计已实现收益曲线" : mode === "daily" ? "每日已实现盈亏柱状图" : "累计收益水下回撤曲线";

  return (
    <div className="flex flex-col">
      <div className="flex flex-col gap-1 border-b border-border-soft bg-inset/45 px-4 py-2 text-2xs sm:px-5">
        <div className="flex h-4 items-center gap-x-4 overflow-hidden whitespace-nowrap font-mono tabular-nums">
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span className="text-faint">
            当日已实现{" "}
            <b className={cn("font-semibold", pnlClass(active.realized_pnl))}>{signedYuan(active.realized_pnl)}</b> 元
          </span>
          <span className="text-faint">
            累计{" "}
            <b className={cn("font-semibold", pnlClass(active.cumulative_pnl))}>{signedYuan(active.cumulative_pnl)}</b>{" "}
            元
            {active.cumulative_return && (
              <span className={cn("ml-1", pnlClass(active.cumulative_return))}>
                ({signedPct(active.cumulative_return)})
              </span>
            )}
          </span>
        </div>
        <div className="flex h-4 items-center justify-between gap-x-4 overflow-hidden whitespace-nowrap font-mono text-faint tabular-nums">
          <div className="flex items-center gap-3">
            <span>
              买 {active.buy_count} · 平 {active.sell_count}
            </span>
            <span>额 {yuan(active.turnover)}</span>
            <span>费 {yuan(active.fees)}</span>
          </div>
          {isNonZeroDecimal(active.drawdown_amount) ? (
            <span>
              距峰回撤 <b className="font-semibold text-loss-fg">-{yuan(active.drawdown_amount)}</b> 元
              {active.drawdown_ratio && (
                <span className="ml-1 text-loss-fg">({maxDrawdownPercent(active.drawdown_ratio, 2)})</span>
              )}
            </span>
          ) : (
            <span>距峰回撤 0.00 元</span>
          )}
        </div>
      </div>

      <div className="px-2 py-2.5 sm:px-3">
        <svg
          role="img"
          aria-label={ariaLabel}
          viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
          className="h-[224px] w-full select-none overflow-visible"
          onMouseLeave={() => setHoveredIdx(null)}
        >
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={lineColor} stopOpacity={mode === "drawdown" ? "0.02" : "0.16"} />
              <stop offset="100%" stopColor={lineColor} stopOpacity={mode === "drawdown" ? "0.18" : "0.01"} />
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
                    x2={VIEW_W - PAD_R}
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
                    {isZero ? "0" : compactAxisYuan(tick)}
                  </text>
                </g>
              );
            })}

            {mode !== "daily" ? (
              <>
                {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}
                {points.length > 1 && (
                  <path
                    d={linePath}
                    fill="none"
                    stroke={lineColor}
                    strokeWidth={2}
                    strokeLinejoin="round"
                    strokeLinecap="round"
                  />
                )}
                <line
                  x1={xOf(activeIdx)}
                  y1={PAD_T}
                  x2={xOf(activeIdx)}
                  y2={PAD_T + PLOT_H}
                  stroke="var(--border)"
                  strokeWidth={1}
                  strokeDasharray="2 2"
                />
                {points.map((p, idx) => {
                  const isAct = idx === activeIdx;
                  if (!isAct && points.length > 24) return null;
                  return (
                    <circle
                      key={p.raw.trading_date}
                      cx={xOf(idx)}
                      cy={seriesY(p)}
                      r={isAct ? 4 : 2.2}
                      fill={isAct ? lineColor : "var(--card)"}
                      stroke={lineColor}
                      strokeWidth={isAct ? 2 : 1.5}
                    />
                  );
                })}
              </>
            ) : (
              points.map((p, idx) => {
                const cx = points.length === 1 ? PAD_L + PLOT_W / 2 : PAD_L + barStep * idx + barStep / 2;
                const y = yOf(p.day);
                const barH = Math.max(Math.abs(y - zeroY), p.day === 0 ? 1.5 : 2.5);
                const barY = p.day >= 0 ? Math.min(y, zeroY - barH) : zeroY;
                const isAct = idx === activeIdx;
                const fill = p.day > 0 ? "var(--gain)" : p.day < 0 ? "var(--loss)" : "var(--border)";
                return (
                  <rect
                    key={p.raw.trading_date}
                    x={cx - barWidth / 2}
                    y={barY}
                    width={barWidth}
                    height={barH}
                    rx={2}
                    fill={fill}
                    fillOpacity={isAct ? 1 : 0.72}
                  />
                );
              })
            )}

            {xLabelIndices.map((idx) => {
              const p = points[idx]!;
              const cx =
                mode === "daily"
                  ? points.length === 1
                    ? PAD_L + PLOT_W / 2
                    : PAD_L + barStep * idx + barStep / 2
                  : xOf(idx);
              return (
                <text
                  key={`x-${p.raw.trading_date}`}
                  x={cx}
                  y={VIEW_H - 6}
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
                key={`hit-${p.raw.trading_date}`}
                data-hit-date={p.raw.trading_date}
                x={x}
                y={0}
                width={width}
                height={VIEW_H}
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
