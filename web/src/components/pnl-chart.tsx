/**
 * 交易收益分析交互式 SVG 图表（瑞士清算白纸风格，零外部图表重依赖，全语义令牌）：
 * - 支持「累计已实现收益曲线」与「每日已实现盈亏柱图」双模式切换；
 * - 全等宽数字读数条随悬停同步更新日期、当日盈亏、累计收益、峰值回撤与交易笔数，零布局抖动；
 * - 自动适配浅色/深色主题，按 A 股红盈绿亏习惯着色。
 */
import { BarChart3 } from "lucide-react";
import { useId, useMemo, useState } from "react";

import type { OverviewDailyPnl } from "@/api/resources";
import { EmptyState } from "@/components/ui/empty-state";
import { isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/lib/decimal";
import { yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

export type PnlChartMode = "cumulative" | "daily";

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

export function PnlChart({
  data,
  mode,
}: {
  data: readonly OverviewDailyPnl[];
  mode: PnlChartMode;
}) {
  const gradId = useId();
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const points = useMemo(
    () =>
      data.map((d) => ({
        raw: d,
        cum: Number(d.cumulative_pnl),
        day: Number(d.realized_pnl),
      })),
    [data],
  );

  if (!points.length) {
    return (
      <EmptyState
        compact
        icon={BarChart3}
        title="选定范围内尚无成交记录"
        description="产生买入或平仓卖出后，这里会按交易日绘制累计已实现收益曲线与每日盈亏分布"
        className="min-h-[248px]"
      />
    );
  }

  const values = points.map((p) => (mode === "cumulative" ? p.cum : p.day));
  const rawMin = Math.min(0, ...values);
  const rawMax = Math.max(0, ...values);
  const span = rawMax - rawMin || 100;
  const pad = span * 0.14;
  const yMin = rawMin - (rawMin < 0 ? pad : span * 0.08);
  const yMax = rawMax + (rawMax > 0 ? pad : span * 0.08);
  const ySpan = yMax - yMin || 1;

  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * PLOT_H;
  const zeroY = yOf(0);
  const xOf = (idx: number) =>
    points.length === 1 ? PAD_L + PLOT_W / 2 : PAD_L + (idx / (points.length - 1)) * PLOT_W;

  const lastCum = points[points.length - 1]!.cum;
  const lineColor = lastCum > 0 ? "var(--gain)" : lastCum < 0 ? "var(--loss)" : "var(--muted-foreground)";

  const linePath = points.map((p, i) => `${i === 0 ? "M" : "L"} ${xOf(i).toFixed(1)} ${yOf(p.cum).toFixed(1)}`).join(" ");
  const areaPath =
    points.length > 1
      ? `${linePath} L ${xOf(points.length - 1).toFixed(1)} ${zeroY.toFixed(1)} L ${xOf(0).toFixed(1)} ${zeroY.toFixed(1)} Z`
      : "";

  const yTicks = [yMax, 0, yMin].filter((val, idx, arr) => arr.findIndex((x) => Math.abs(x - val) < ySpan * 0.12) === idx);
  const xLabelIndices =
    points.length <= 5
      ? points.map((_, i) => i)
      : [0, Math.floor((points.length - 1) / 2), points.length - 1];

  const activeIdx = hoveredIdx !== null && hoveredIdx < points.length ? hoveredIdx : points.length - 1;
  const active = points[activeIdx]!.raw;

  const barStep = PLOT_W / Math.max(points.length, 1);
  const barWidth = Math.max(4, Math.min(28, barStep * 0.56));

  return (
    <div className="flex flex-col">
      {/* 顶部等宽读数条：默认展示末日累计，悬停平滑切换当日明细 */}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 border-b border-border-soft bg-inset/45 px-4 py-2 text-2xs sm:px-5">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono tabular-nums">
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span className="text-faint">
            当日已实现{" "}
            <b className={cn("font-semibold", pnlClass(active.realized_pnl))}>{signedYuan(active.realized_pnl)}</b> 元
          </span>
          <span className="text-faint">
            累计已实现{" "}
            <b className={cn("font-semibold", pnlClass(active.cumulative_pnl))}>{signedYuan(active.cumulative_pnl)}</b> 元
          </span>
          {isNonZeroDecimal(active.drawdown) && (
            <span className="text-faint">
              距峰回撤 <b className="font-semibold text-loss-fg">-{yuan(active.drawdown)}</b> 元
            </span>
          )}
        </div>
        <div className="flex items-center gap-3 font-mono text-faint tabular-nums">
          <span>买 {active.buy_count} · 平 {active.sell_count}</span>
          <span>费 {yuan(active.fees)} 元</span>
        </div>
      </div>

      {/* SVG 画布 */}
      <div className="px-2 py-2.5 sm:px-3">
        <svg
          role="img"
          aria-label={mode === "cumulative" ? "累计已实现收益曲线" : "每日已实现盈亏柱状图"}
          viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
          className="h-[224px] w-full select-none overflow-visible"
          onMouseLeave={() => setHoveredIdx(null)}
        >
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={lineColor} stopOpacity="0.16" />
              <stop offset="100%" stopColor={lineColor} stopOpacity="0.01" />
            </linearGradient>
          </defs>

          {/* 水平网格与 Y 轴刻度 */}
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

          {mode === "cumulative" ? (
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
              {/* 悬停垂线与激活点 */}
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
                    cy={yOf(p.cum)}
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
              const fill =
                p.day > 0 ? "var(--gain)" : p.day < 0 ? "var(--loss)" : "var(--border)";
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

          {/* 透明悬停命中热区 */}
          {points.map((p, idx) => {
            const cx =
              mode === "daily"
                ? points.length === 1
                  ? PAD_L + PLOT_W / 2
                  : PAD_L + barStep * idx + barStep / 2
                : xOf(idx);
            const hitW = points.length === 1 ? PLOT_W : PLOT_W / Math.max(points.length - (mode === "daily" ? 0 : 1), 1);
            return (
              <rect
                key={`hit-${p.raw.trading_date}`}
                x={Math.max(PAD_L, cx - hitW / 2)}
                y={PAD_T}
                width={hitW}
                height={PLOT_H}
                fill="transparent"
                className="cursor-crosshair"
                onMouseEnter={() => setHoveredIdx(idx)}
                onClick={() => setHoveredIdx(idx)}
              />
            );
          })}

          {/* X 轴日期标签 */}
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
                textAnchor={idx === 0 && points.length > 1 ? "start" : idx === points.length - 1 && points.length > 1 ? "end" : "middle"}
                fill="var(--faint)"
                fontSize="10"
                fontFamily="var(--font-mono)"
              >
                {shortDate(p.raw.trading_date)}
              </text>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
