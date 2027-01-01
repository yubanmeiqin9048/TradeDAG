import { useState } from "react";

import { shortMonthDay } from "@/shared/lib/backtest-trace";

export interface ChartDateSelection {
  selectedDate?: string | null;
  onSelectDate?: (tradingDate: string) => void;
}

interface DateAxisProps extends ChartDateSelection {
  data: readonly { trading_date: string }[];
  left: number;
  width: number;
  height: number;
  bars?: boolean;
}

export function useChartDateAxis({
  data,
  left,
  width,
  height,
  bars = false,
  selectedDate,
  onSelectDate,
}: DateAxisProps) {
  const [hoveredDate, setHoveredDate] = useState<string | null>(null);
  const last = data.length - 1;
  const hovered = hoveredDate ? data.findIndex((d) => d.trading_date === hoveredDate) : -1;
  const selected = selectedDate ? data.findIndex((d) => d.trading_date === selectedDate) : -1;
  const activeIdx = hovered >= 0 ? hovered : selected >= 0 ? selected : last;
  const step = width / Math.max(1, bars ? data.length : last);
  const xOf = (idx: number) => {
    if (last === 0) return left + width / 2;
    return left + step * (bars ? idx + 0.5 : idx);
  };
  const labelIndices = data.length <= 5 ? data.map((_, i) => i) : [0, Math.floor(last / 2), last];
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
