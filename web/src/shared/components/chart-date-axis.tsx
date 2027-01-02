import { useEffect, useRef, useState } from "react";

import { shortMonthDay } from "@/shared/lib/backtest-trace";

export interface ChartDateSelection {
  selectedDate?: string | null;
  onSelectDate?: (tradingDate: string) => void;
}

/** 多张图共用同一悬停日期时传入，由父组件持有状态实现十字线联动。 */
export interface ChartHoverSync {
  hoverDate?: string | null;
  onHoverDate?: (tradingDate: string | null) => void;
}

interface DateAxisProps extends ChartDateSelection, ChartHoverSync {
  data: readonly { trading_date: string }[];
  left: number;
  width: number;
  height: number;
  bars?: boolean;
  /** 是否绘制底部日期刻度；上下叠放的图只让最下面一张显示。 */
  labels?: boolean;
}

/**
 * 量取容器实际像素宽度，让 SVG 的 viewBox 与渲染尺寸一致：曲线铺满卡片，字号与线宽不随缩放变形。
 * 测试环境或首帧无法量取时回退到 `fallback`。
 */
export function useChartWidth(fallback: number) {
  const [ref, size] = useChartSize(fallback, 0);
  return [ref, size.width] as const;
}

/** 同时量取宽高，供高度随父容器伸缩的图表使用；量不到时回退到给定尺寸。 */
export function useChartSize(fallbackWidth: number, fallbackHeight: number) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [size, setSize] = useState({ width: fallbackWidth, height: fallbackHeight });
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      const width = Math.floor(rect?.width ?? 0);
      const height = Math.floor(rect?.height ?? 0);
      setSize((prev) => ({
        width: width > 0 ? width : prev.width,
        height: height > 0 ? height : prev.height,
      }));
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, size] as const;
}

export function useChartDateAxis({
  data,
  left,
  width,
  height,
  bars = false,
  labels = true,
  selectedDate,
  onSelectDate,
  hoverDate,
  onHoverDate,
}: DateAxisProps) {
  const [localHover, setLocalHover] = useState<string | null>(null);
  const controlled = onHoverDate !== undefined;
  const hoveredDate = controlled ? (hoverDate ?? null) : localHover;
  const setHoveredDate = (next: string | null) => {
    if (controlled) onHoverDate(next);
    else setLocalHover(next);
  };
  const last = data.length - 1;
  const hovered = hoveredDate ? data.findIndex((d) => d.trading_date === hoveredDate) : -1;
  const selected = selectedDate ? data.findIndex((d) => d.trading_date === selectedDate) : -1;
  const activeIdx = hovered >= 0 ? hovered : selected >= 0 ? selected : last;
  const step = width / Math.max(1, bars ? data.length : last);
  const xOf = (idx: number) => {
    if (last === 0) return left + width / 2;
    return left + step * (bars ? idx + 0.5 : idx);
  };
  const labelSlots = Math.max(3, Math.min(8, Math.round(width / 160) + 1));
  const labelIndices = !labels
    ? []
    : data.length <= 5
      ? data.map((_, i) => i)
      : [...new Set(Array.from({ length: labelSlots }, (_, i) => Math.round((last * i) / (labelSlots - 1))))];
  const spansYears = data[0]?.trading_date.slice(0, 4) !== data[last]?.trading_date.slice(0, 4);

  const axis = (
    <>
      <g className="pointer-events-none" fill="var(--faint)" fontSize="10" fontFamily="var(--font-mono)">
        {labelIndices.map((idx) => {
          const date = data[idx].trading_date;
          const anchor = idx === 0 && last > 0 ? "start" : idx === last && last > 0 ? "end" : "middle";
          return (
            <text key={date} x={xOf(idx)} y={height - 6} textAnchor={anchor}>
              {spansYears ? date : shortMonthDay(date)}
            </text>
          );
        })}
      </g>
      {data.map(({ trading_date: date }, idx) => {
        const start = idx === 0 ? left : xOf(idx) - step / 2;
        const end = idx === last ? left + width : xOf(idx + 1) - step / 2;
        return (
          <rect
            key={date}
            data-hit-date={date}
            x={start}
            y={0}
            width={end - start}
            height={height}
            fill="transparent"
            className={onSelectDate ? "cursor-pointer" : undefined}
            onMouseEnter={() => setHoveredDate(date)}
            onPointerEnter={() => setHoveredDate(date)}
            onPointerDown={() => setHoveredDate(date)}
            onClick={() => {
              setHoveredDate(date);
              onSelectDate?.(date);
            }}
          />
        );
      })}
    </>
  );

  return { xOf, activeIdx, axis, step, onMouseLeave: () => setHoveredDate(null) };
}
