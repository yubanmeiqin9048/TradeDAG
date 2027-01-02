import { BarChart3, Layers, TrendingDown } from "lucide-react";
import { useId, useMemo, useState, type ReactNode } from "react";

import type { BacktestEquityPoint, BacktestScopePerformance } from "@/shared/api/resources";
import {
  type ChartDateSelection,
  type ChartHoverSync,
  useChartDateAxis,
  useChartSize,
} from "@/shared/components/chart-date-axis";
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

/** 测试环境或首帧量不到宽度时使用的回退宽度。 */
const FALLBACK_W = 680;
const PAD_L = 56;
const PAD_R = 16;
const PAD_T = 12;
const PAD_B = 24;

type ChartProps = {
  data: readonly BacktestEquityPoint[];
  /** 绘图区高度（像素），宽度随容器自适应。 */
  height?: number;
  /** 是否在图上方显示当日读数条；多图叠放时只让主图显示。 */
  readout?: boolean;
  /** 是否绘制底部日期刻度。 */
  dateLabels?: boolean;
  /** 高度随父级 flex 容器伸缩（父级需给出确定高度），`height` 只作量取前的回退值。 */
  fill?: boolean;
} & ChartDateSelection &
  ChartHoverSync;

/** 在 [min, max] 内取约 count 个 1/2/5 × 10^n 步长的整齐刻度。 */
export function niceTicks(min: number, max: number, count = 4): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max) || max <= min) return [min];
  const raw = (max - min) / Math.max(1, count);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm >= 7 ? 10 : norm >= 3 ? 5 : norm >= 1.5 ? 2 : 1) * mag;
  const ticks: number[] = [];
  for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-6; v += step) {
    ticks.push(Math.abs(v) < step * 1e-6 ? 0 : v);
  }
  return ticks;
}

function YGrid({
  ticks,
  yOf,
  width,
  baseline,
  format,
}: {
  ticks: readonly number[];
  yOf: (v: number) => number;
  width: number;
  baseline?: number;
  format: (v: number) => string;
}) {
  return (
    <g className="pointer-events-none">
      {ticks.map((tick) => {
        const y = yOf(tick);
        const isBase = baseline != null && Math.abs(tick - baseline) < 1e-9;
        return (
          <g key={tick}>
            <line
              x1={PAD_L}
              y1={y}
              x2={width - PAD_R}
              y2={y}
              stroke={isBase ? "var(--border)" : "var(--border-soft)"}
              strokeWidth={isBase ? 1 : 0.75}
              strokeDasharray={isBase ? undefined : "3 3"}
            />
            <text
              x={PAD_L - 8}
              y={y + 3.5}
              textAnchor="end"
              fill="var(--faint)"
              fontSize="10"
              fontFamily="var(--font-mono)"
            >
              {format(tick)}
            </text>
          </g>
        );
      })}
    </g>
  );
}

function Readout({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-border-soft bg-inset/45 px-4 py-1.5 font-mono text-2xs text-muted-foreground tabular-nums">
      {children}
    </div>
  );
}

function Cursor({ x, plotH }: { x: number; plotH: number }) {
  return (
    <line
      x1={x}
      y1={PAD_T}
      x2={x}
      y2={PAD_T + plotH}
      stroke="var(--border)"
      strokeWidth={1}
      strokeDasharray="2 2"
    />
  );
}

function linePath(values: readonly (number | null)[], xOf: (i: number) => number, yOf: (v: number) => number) {
  const parts: string[] = [];
  let open = false;
  values.forEach((v, i) => {
    if (v == null || !Number.isFinite(v)) {
      open = false;
      return;
    }
    parts.push(`${open ? "L" : "M"} ${xOf(i).toFixed(1)} ${yOf(v).toFixed(1)}`);
    open = true;
  });
  return parts.join(" ");
}

function ChartSvg({
  label,
  width,
  height,
  fill = false,
  scale,
  onMouseLeave,
  children,
}: {
  label: string;
  width: number;
  height: number;
  fill?: boolean;
  scale?: "linear" | "log";
  onMouseLeave: () => void;
  children: ReactNode;
}) {
  return (
    <svg
      role="img"
      aria-label={label}
      data-scale={scale}
      viewBox={`0 0 ${width} ${height}`}
      width="100%"
      height={height}
      className={cn("block select-none", fill && "absolute inset-0")}
      onMouseLeave={onMouseLeave}
    >
      {children}
    </svg>
  );
}

export function BacktestNavChart({
  data,
  benchmarkLabel,
  selectedDate,
  onSelectDate,
  hoverDate,
  onHoverDate,
  height: heightProp = 240,
  fill = false,
  readout = true,
  dateLabels = true,
  logScale = false,
  readoutExtra,
}: ChartProps & {
  benchmarkLabel: string;
  /** 启用对数纵轴坐标（仅对有效正净值生效）。 */
  logScale?: boolean;
  /** 读数条末尾追加内容（如选中交易日后的下钻按钮）。 */
  readoutExtra?: ReactNode;
}) {
  const gradId = useId();
  const [ref, size] = useChartSize(FALLBACK_W, heightProp);
  const width = size.width;
  const height = fill ? Math.max(48, size.height) : heightProp;
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: width - PAD_L - PAD_R,
    height,
    labels: dateLabels,
    selectedDate,
    onSelectDate,
    hoverDate,
    onHoverDate,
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

  const plotH = height - PAD_T - (dateLabels ? PAD_B : 8);
  const allVals = [1];
  for (const p of points) {
    if (Number.isFinite(p.nav)) allVals.push(p.nav);
    if (p.bench != null && Number.isFinite(p.bench)) allVals.push(p.bench);
  }
  const useLog = Boolean(logScale && allVals.every((v) => v > 0));
  const rawMin = Math.min(...allVals);
  const rawMax = Math.max(...allVals);
  const span = rawMax - rawMin || 0.04;
  const yMin = useLog ? Math.max(0.01, rawMin - span * 0.06) : Math.max(0, rawMin - span * 0.06);
  const yMax = useLog ? Math.max(yMin * 1.04, rawMax + span * 0.06) : rawMax + span * 0.06;
  const ySpan = yMax - yMin || 0.04;
  const logMin = Math.log(Math.max(0.01, yMin));
  const logMax = Math.log(Math.max(0.0101, yMax));
  const logSpan = logMax - logMin || 0.04;
  const yOf = useLog
    ? (val: number) => PAD_T + ((logMax - Math.log(Math.max(0.01, val))) / logSpan) * plotH
    : (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;
  const ticks = [...new Set([...niceTicks(yMin, yMax, Math.max(3, Math.round(plotH / 50))), 1])]
    .filter((t) => !useLog || t > 0)
    .sort((a, b) => a - b);
  const digits = ySpan < 0.2 ? 3 : 2;

  const active = data[activeIdx]!;
  const navPath = linePath(
    points.map((p) => p.nav),
    xOf,
    yOf,
  );
  const baseY = yOf(1);
  const areaPath =
    points.length > 1
      ? `${navPath} L ${xOf(points.length - 1).toFixed(1)} ${baseY.toFixed(1)} L ${xOf(0).toFixed(1)} ${baseY.toFixed(1)} Z`
      : "";
  const benchPath = linePath(
    points.map((p) => p.bench),
    xOf,
    yOf,
  );
  const activeDd = Number(active.drawdown) < 0;

  return (
    <div className={cn("flex flex-col", fill && "min-h-0 flex-1")}>
      {readout && (
        <Readout>
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span className="inline-flex items-center gap-1.5">
            <i aria-hidden className="size-2 rounded-full bg-sim" />
            净值 <b className="font-semibold text-foreground">{roundDecimal(active.nav, 4)}</b>
          </span>
          <span className="inline-flex items-center gap-1.5">
            <i aria-hidden className="h-0.5 w-2.5 bg-info" />
            基准（{benchmarkLabel}）{" "}
            <b className="font-semibold text-foreground">
              {active.benchmark_nav != null ? roundDecimal(active.benchmark_nav, 4) : "未知"}
            </b>
          </span>
          <span>
            日收益{" "}
            <b className={cn("font-semibold", pnlToneClass(active.daily_return, "text-foreground"))}>
              {signedRatioPercent(active.daily_return)}
            </b>
          </span>
          <span>
            日盈亏{" "}
            <b className={cn("font-semibold", pnlToneClass(active.daily_pnl, "text-foreground"))}>
              {signedYuan(active.daily_pnl)}
            </b>{" "}
            元
          </span>
          <span>
            回撤{" "}
            <b className={cn("font-semibold", activeDd ? "text-loss-fg" : "text-foreground")}>
              {maxDrawdownPercent(active.drawdown, 2)}
            </b>
          </span>
          <span>
            仓位{" "}
            <b className="font-semibold text-foreground">
              {unsignedRatioPercent(active.exposure.position_ratio)}
            </b>{" "}
            · 持仓 {active.holding_count} 只
          </span>
          {readoutExtra && <span className="ml-auto flex items-center gap-1.5">{readoutExtra}</span>}
        </Readout>
      )}

      <div ref={ref} className={cn("px-1 pt-1", fill && "relative min-h-0 flex-1 p-0")}>
        <ChartSvg
          label="策略净值与对比基准曲线"
          scale={useLog ? "log" : "linear"}
          width={width}
          height={height}
          fill={fill}
          onMouseLeave={onMouseLeave}
        >
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--sim)" stopOpacity="0.16" />
              <stop offset="100%" stopColor="var(--sim)" stopOpacity="0.01" />
            </linearGradient>
          </defs>
          <YGrid ticks={ticks} yOf={yOf} width={width} baseline={1} format={(v) => v.toFixed(digits)} />
          <g className="pointer-events-none">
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
            <Cursor x={xOf(activeIdx)} plotH={plotH} />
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
        </ChartSvg>
      </div>
    </div>
  );
}

/** 水下回撤图上的一段回撤区间：从峰值日铺到修复日，未修复时铺到最后一个交易日。 */
export type DrawdownBand = { peak_date: string; recovery_date: string | null };

export function BacktestDrawdownChart({
  data,
  selectedDate,
  onSelectDate,
  hoverDate,
  onHoverDate,
  height: heightProp = 180,
  fill = false,
  readout = true,
  bands,
  activeBand = null,
}: ChartProps & {
  /** 在曲线背后用浅色底块标出的回撤区间。 */
  bands?: readonly DrawdownBand[];
  /** 需要加深强调的区间下标。 */
  activeBand?: number | null;
}) {
  const gradId = useId();
  const [ref, size] = useChartSize(FALLBACK_W, heightProp);
  const width = size.width;
  const height = fill ? Math.max(48, size.height) : heightProp;
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: width - PAD_L - PAD_R,
    height,
    selectedDate,
    onSelectDate,
    hoverDate,
    onHoverDate,
  });

  const points = useMemo(() => data.map((pt) => Math.min(0, (Number(pt.drawdown) || 0) * 100)), [data]);

  if (points.length === 0) {
    return (
      <EmptyState
        compact
        icon={TrendingDown}
        title="尚无水下回撤序列"
        description="回测完成后展示逐日距历史峰值的水下回撤幅度"
        className="min-h-[160px]"
      />
    );
  }

  const plotH = height - PAD_T - PAD_B;
  const minDd = Math.min(0, ...points);
  const span = Math.abs(minDd) || 2;
  const yMin = minDd - span * 0.06;
  const yMax = 0;
  const ySpan = yMax - yMin || 2;
  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;
  const zeroY = yOf(0);
  const ticks = niceTicks(yMin, 0, Math.max(2, Math.round(plotH / 40)));
  const active = data[activeIdx]!;

  const ddPath = linePath(points, xOf, yOf);
  const areaPath =
    points.length > 1
      ? `${ddPath} L ${xOf(points.length - 1).toFixed(1)} ${zeroY.toFixed(1)} L ${xOf(0).toFixed(1)} ${zeroY.toFixed(1)} Z`
      : "";
  const dateIndex = new Map(data.map((pt, i) => [pt.trading_date, i]));
  const bandRects = (bands ?? []).flatMap((band, i) => {
    const from = dateIndex.get(band.peak_date);
    const to = band.recovery_date ? dateIndex.get(band.recovery_date) : data.length - 1;
    if (from == null || to == null || to < from) return [];
    const x0 = xOf(from);
    return [{ i, x: x0, w: Math.max(2, xOf(to) - x0) }];
  });

  return (
    <div className={cn("flex flex-col", fill && "min-h-0 flex-1")}>
      {readout && (
        <Readout>
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span>
            水下回撤{" "}
            <b className={cn("font-semibold", Number(active.drawdown) < 0 ? "text-loss-fg" : "text-foreground")}>
              {maxDrawdownPercent(active.drawdown, 2)}
            </b>
          </span>
          <span>净值 {roundDecimal(active.nav, 4)}</span>
        </Readout>
      )}
      <div ref={ref} className={cn("px-1", fill && "relative min-h-0 flex-1 p-0")}>
        <ChartSvg label="水下回撤曲线" width={width} height={height} fill={fill} onMouseLeave={onMouseLeave}>
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--loss)" stopOpacity="0.04" />
              <stop offset="100%" stopColor="var(--loss)" stopOpacity="0.22" />
            </linearGradient>
          </defs>
          {bandRects.length > 0 && (
            <g className="pointer-events-none">
              {bandRects.map(({ i, x, w }) => (
                <rect
                  key={i}
                  x={x}
                  y={PAD_T}
                  width={w}
                  height={plotH}
                  fill="var(--loss)"
                  fillOpacity={i === activeBand ? 0.16 : 0.05}
                  stroke={i === activeBand ? "var(--loss)" : "none"}
                  strokeOpacity={0.45}
                  strokeWidth={1}
                />
              ))}
            </g>
          )}
          <YGrid ticks={ticks} yOf={yOf} width={width} baseline={0} format={(v) => `${v.toFixed(v === 0 ? 0 : 1)}%`} />
          <g className="pointer-events-none">
            {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}
            {points.length > 1 && (
              <path
                d={ddPath}
                fill="none"
                stroke="var(--loss)"
                strokeWidth={1.5}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            )}
            <Cursor x={xOf(activeIdx)} plotH={plotH} />
            <circle
              cx={xOf(activeIdx)}
              cy={yOf(points[activeIdx]!)}
              r={3.5}
              fill="var(--loss)"
              stroke="var(--card)"
              strokeWidth={1.5}
            />
          </g>
          {axis}
        </ChartSvg>
      </div>
    </div>
  );
}

export function BacktestPositionChart({
  data,
  selectedDate,
  onSelectDate,
  hoverDate,
  onHoverDate,
  height: heightProp = 180,
  fill = false,
  readout = true,
}: ChartProps) {
  const gradId = useId();
  const [ref, size] = useChartSize(FALLBACK_W, heightProp);
  const width = size.width;
  const height = fill ? Math.max(48, size.height) : heightProp;
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: width - PAD_L - PAD_R,
    height,
    selectedDate,
    onSelectDate,
    hoverDate,
    onHoverDate,
  });

  const clampPct = (v: number) => Math.max(0, Math.min(100, v * 100));
  const points = useMemo(
    () =>
      data.map((pt) => ({
        posPct: clampPct(Number(pt.exposure.position_ratio) || 0),
        largestPct: clampPct(Number(pt.exposure.largest_ratio) || 0),
        limitPct: pt.exposure.position_limit != null ? clampPct(Number(pt.exposure.position_limit)) : null,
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
        className="min-h-[160px]"
      />
    );
  }

  const plotH = height - PAD_T - PAD_B;
  const yOf = (pct: number) => PAD_T + ((100 - pct) / 100) * plotH;
  const zeroY = yOf(0);
  const active = data[activeIdx]!;
  const posPath = linePath(
    points.map((p) => p.posPct),
    xOf,
    yOf,
  );
  const areaPath =
    points.length > 1
      ? `${posPath} L ${xOf(points.length - 1).toFixed(1)} ${zeroY.toFixed(1)} L ${xOf(0).toFixed(1)} ${zeroY.toFixed(1)} Z`
      : "";
  const largestPath = linePath(
    points.map((p) => p.largestPct),
    xOf,
    yOf,
  );
  const limitPath = linePath(
    points.map((p) => p.limitPct),
    xOf,
    yOf,
  );

  return (
    <div className={cn("flex flex-col", fill && "min-h-0 flex-1")}>
      {readout && (
        <Readout>
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span className="inline-flex items-center gap-1.5">
            <i aria-hidden className="size-2 rounded-full bg-info" />
            总仓位{" "}
            <b className="font-semibold text-foreground">{unsignedRatioPercent(active.exposure.position_ratio)}</b>
          </span>
          <span className="inline-flex items-center gap-1.5">
            <i aria-hidden className="h-0.5 w-2.5 bg-chart-series-2" />
            最大单只{" "}
            <b className="font-semibold text-foreground">{unsignedRatioPercent(active.exposure.largest_ratio)}</b>
          </span>
          <span>
            持仓 {active.holding_count} 只 · 现金 {yuan(active.cash)} 元
          </span>
          {active.exposure.position_limit != null && (
            <span>当日上限 {unsignedRatioPercent(active.exposure.position_limit)}</span>
          )}
        </Readout>
      )}
      <div ref={ref} className={cn("px-1", fill && "relative min-h-0 flex-1 p-0")}>
        <ChartSvg label="每日仓位与集中度曲线" width={width} height={height} fill={fill} onMouseLeave={onMouseLeave}>
          <defs>
            <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--info)" stopOpacity="0.16" />
              <stop offset="100%" stopColor="var(--info)" stopOpacity="0.01" />
            </linearGradient>
          </defs>
          <YGrid ticks={[0, 50, 100]} yOf={yOf} width={width} baseline={0} format={(v) => `${v}%`} />
          <g className="pointer-events-none">
            {areaPath && <path d={areaPath} fill={`url(#${gradId})`} />}
            {limitPath && (
              <path d={limitPath} fill="none" stroke="var(--warn)" strokeWidth={1.25} strokeDasharray="4 3" />
            )}
            {points.length > 1 && (
              <path
                d={largestPath}
                fill="none"
                stroke="var(--chart-series-2)"
                strokeWidth={1.25}
                strokeDasharray="3 2.5"
                strokeLinejoin="round"
              />
            )}
            {points.length > 1 && (
              <path d={posPath} fill="none" stroke="var(--info)" strokeWidth={1.5} strokeLinejoin="round" />
            )}
            <Cursor x={xOf(activeIdx)} plotH={plotH} />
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
        </ChartSvg>
      </div>
    </div>
  );
}

export function BacktestDailyPnlChart({
  data,
  selectedDate,
  onSelectDate,
  hoverDate,
  onHoverDate,
  height: heightProp = 180,
  fill = false,
  readout = true,
}: ChartProps) {
  const [ref, size] = useChartSize(FALLBACK_W, heightProp);
  const width = size.width;
  const height = fill ? Math.max(48, size.height) : heightProp;
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: width - PAD_L - PAD_R,
    height,
    selectedDate,
    onSelectDate,
    hoverDate,
    onHoverDate,
  });

  const values = useMemo(() => data.map((pt) => Number(pt.daily_pnl) || 0), [data]);

  if (values.length === 0) {
    return (
      <EmptyState
        compact
        icon={BarChart3}
        title="尚无每日盈亏序列"
        description="回测完成后按交易日绘制每日净盈亏柱状图"
        className="min-h-[160px]"
      />
    );
  }

  const plotW = width - PAD_L - PAD_R;
  const plotH = height - PAD_T - PAD_B;
  const maxAbs = Math.max(1, ...values.map((v) => Math.abs(v))) * 1.08;
  const yOf = (val: number) => PAD_T + ((maxAbs - val) / (maxAbs * 2)) * plotH;
  const zeroY = yOf(0);
  const barWidth = Math.max(1, Math.min(12, (plotW / Math.max(values.length, 1)) * 0.7));
  const ticks = niceTicks(-maxAbs, maxAbs, 4);
  const active = data[activeIdx]!;
  const compactYuan = (v: number) =>
    v === 0 ? "0" : `${v > 0 ? "+" : ""}${Math.abs(v) >= 10000 ? `${(v / 10000).toFixed(1)}万` : Math.round(v)}`;

  return (
    <div className={cn("flex flex-col", fill && "min-h-0 flex-1")}>
      {readout && (
        <Readout>
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span>
            当日盈亏{" "}
            <b className={cn("font-semibold", pnlToneClass(active.daily_pnl))}>{signedYuan(active.daily_pnl)} 元</b>
          </span>
          <span>
            日收益率{" "}
            <b className={cn("font-semibold", pnlToneClass(active.daily_return, "text-foreground"))}>
              {signedRatioPercent(active.daily_return)}
            </b>
          </span>
          <span>
            成交 {active.fill_count} 笔 · 费用 {yuan(active.fee_amount)} 元
          </span>
        </Readout>
      )}
      <div ref={ref} className={cn("px-1", fill && "relative min-h-0 flex-1 p-0")}>
        <ChartSvg label="每日盈亏柱状图" width={width} height={height} fill={fill} onMouseLeave={onMouseLeave}>
          <YGrid ticks={ticks} yOf={yOf} width={width} baseline={0} format={compactYuan} />
          <g className="pointer-events-none">
            {values.map((val, i) => {
              const y = val >= 0 ? yOf(val) : zeroY;
              const h = Math.max(1, Math.abs(yOf(val) - zeroY));
              const barFill = val > 0 ? "var(--gain)" : val < 0 ? "var(--loss)" : "var(--border)";
              return (
                <rect
                  key={data[i]!.trading_date}
                  x={xOf(i) - barWidth / 2}
                  y={y}
                  width={barWidth}
                  height={h}
                  rx={Math.min(1.5, barWidth / 3)}
                  fill={barFill}
                  fillOpacity={i === activeIdx ? 1 : 0.7}
                />
              );
            })}
            <Cursor x={xOf(activeIdx)} plotH={plotH} />
          </g>
          {axis}
        </ChartSvg>
      </div>
    </div>
  );
}

export function BacktestRollingChart({
  data,
  windowDays = 60,
  height: heightProp = 220,
  fill = false,
}: {
  data: BacktestScopePerformance["risk"]["rolling"];
  windowDays?: 20 | 60;
  height?: number;
  /** 高度随父级 flex 容器伸缩，`height` 同时作为最小高度。 */
  fill?: boolean;
}) {
  const [mode, setMode] = useState<"return" | "volatility" | "sharpe">("return");
  const [ref, size] = useChartSize(FALLBACK_W, heightProp);
  const width = size.width;
  const height = fill ? Math.max(heightProp, size.height) : heightProp;
  const { activeIdx, axis, xOf, onMouseLeave } = useChartDateAxis({
    data,
    left: PAD_L,
    width: width - PAD_L - PAD_R,
    height,
  });

  const values = useMemo(
    () =>
      data.map((r) => {
        if (mode === "sharpe") {
          return r.sharpe_ratio != null ? Number(r.sharpe_ratio) : null;
        }
        const raw = mode === "return" ? r.return_rate : r.annualized_volatility;
        return raw != null ? Number(raw) * 100 : null;
      }),
    [data, mode],
  );

  if (data.length === 0) return null;

  const validVals = values.filter((v): v is number => v != null && Number.isFinite(v));
  const safeIdx = Math.min(activeIdx, data.length - 1);
  const active = data[safeIdx]!;
  const stroke =
    mode === "return" ? "var(--sim)" : mode === "volatility" ? "var(--chart-series-2)" : "var(--info)";

  const plotH = height - PAD_T - PAD_B;
  const rawMin = validVals.length > 0 ? Math.min(mode === "volatility" ? validVals[0]! : 0, ...validVals) : 0;
  const rawMax = validVals.length > 0 ? Math.max(mode === "volatility" ? validVals[0]! : 0, ...validVals) : 1;
  const span = rawMax - rawMin || (mode === "sharpe" ? 1 : 2);
  const yMin = mode === "volatility" ? Math.max(0, rawMin - span * 0.08) : rawMin - span * 0.08;
  const yMax = rawMax + span * 0.08;
  const ySpan = yMax - yMin || (mode === "sharpe" ? 1 : 2);
  const yOf = (val: number) => PAD_T + ((yMax - val) / ySpan) * plotH;
  const ticks = niceTicks(yMin, yMax, Math.max(3, Math.round(plotH / 50)));
  const path = linePath(values, xOf, yOf);
  const chartLabel =
    mode === "return"
      ? `滚动 ${windowDays} 日累计收益率曲线`
      : mode === "volatility"
        ? `滚动 ${windowDays} 日年化波动率曲线`
        : `滚动 ${windowDays} 日夏普比率曲线`;

  return (
    <div className={cn("flex flex-col", fill && "min-h-0 flex-1")}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/45 px-4 py-1.5">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono text-2xs text-muted-foreground tabular-nums">
          <span className="font-semibold text-foreground">{active.trading_date}</span>
          <span>
            {windowDays} 日收益{" "}
            <b className={cn("font-semibold", pnlToneClass(active.return_rate, "text-foreground"))}>
              {signedRatioPercent(active.return_rate)}
            </b>
          </span>
          <span>
            年化波动率{" "}
            <b className="font-semibold text-foreground">{unsignedRatioPercent(active.annualized_volatility)}</b>
          </span>
          <span>
            {windowDays} 日夏普{" "}
            <b className="font-semibold text-foreground">
              {active.sharpe_ratio != null ? roundDecimal(active.sharpe_ratio, 2) : "—"}
            </b>
          </span>
        </div>
        <ToggleGroup
          value={[mode]}
          onValueChange={(vals) => {
            const next = vals[0] as "return" | "volatility" | "sharpe" | undefined;
            if (next) setMode(next);
          }}
          aria-label={`滚动 ${windowDays} 日指标切换`}
        >
          <ToggleGroupItem value="return" className="h-6 px-2 text-2xs">
            收益率
          </ToggleGroupItem>
          <ToggleGroupItem value="volatility" className="h-6 px-2 text-2xs">
            年化波动率
          </ToggleGroupItem>
          <ToggleGroupItem value="sharpe" className="h-6 px-2 text-2xs">
            夏普
          </ToggleGroupItem>
        </ToggleGroup>
      </div>
      {validVals.length === 0 ? (
        <p className="px-4 py-5 text-xs text-muted-foreground">当前窗口暂无可计算的滚动指标序列。</p>
      ) : (
        <div
          ref={ref}
          className={cn("px-1 pt-1", fill && "relative min-h-0 flex-1 p-0")}
          style={fill ? { minHeight: heightProp } : undefined}
        >
          <ChartSvg
            label={chartLabel}
            width={width}
            height={height}
            fill={fill}
            onMouseLeave={onMouseLeave}
          >
            <YGrid
              ticks={ticks}
              yOf={yOf}
              width={width}
              baseline={mode === "volatility" ? undefined : 0}
              format={
                mode === "sharpe"
                  ? (v) => v.toFixed(2)
                  : (v) => `${v.toFixed(Math.abs(ySpan) < 10 ? 1 : 0)}%`
              }
            />
            <g className="pointer-events-none">
              {path && (
                <path d={path} fill="none" stroke={stroke} strokeWidth={1.75} strokeLinejoin="round" strokeLinecap="round" />
              )}
              <Cursor x={xOf(safeIdx)} plotH={plotH} />
              {values[safeIdx] != null && (
                <circle
                  cx={xOf(safeIdx)}
                  cy={yOf(values[safeIdx]!)}
                  r={3.5}
                  fill={stroke}
                  stroke="var(--card)"
                  strokeWidth={1.5}
                />
              )}
            </g>
            {axis}
          </ChartSvg>
        </div>
      )}
    </div>
  );
}
