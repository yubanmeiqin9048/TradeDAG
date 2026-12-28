import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { api } from "@/shared/api/resources";
import { computeBacktestDateRange, currentBeijingYmd, type DatePresetKey } from "@/shared/lib/backtest-trace";

const ALL_PRESET_KEYS: readonly DatePresetKey[] = ["5d", "10d", "1m", "3m", "1y", "ytd"];

export function useBacktestDates(open: boolean, initial: DatePresetKey) {
  const calendar = useQuery({
    queryKey: ["backtests", "trading-days", currentBeijingYmd()],
    queryFn: ({ signal }) => api.recentBacktestTradingDays(signal),
    enabled: open,
    staleTime: Infinity,
  });
  const tradingDays = calendar.data ?? [];
  const [selection, setSelection] = useState<DatePresetKey | { startDate: string; endDate: string }>(initial);
  const range = typeof selection === "string"
    ? computeBacktestDateRange(selection, tradingDays)
    : selection;

  const activePreset = useMemo<DatePresetKey | null>(() => {
    if (typeof selection === "string") return selection;
    if (!range.startDate || !range.endDate || tradingDays.length === 0) return null;
    for (const key of ALL_PRESET_KEYS) {
      const computed = computeBacktestDateRange(key, tradingDays);
      if (computed.startDate === range.startDate && computed.endDate === range.endDate) {
        return key;
      }
    }
    return null;
  }, [range.endDate, range.startDate, selection, tradingDays]);

  const maxDate = tradingDays.at(-1) || currentBeijingYmd();

  return {
    ...range,
    activePreset,
    maxDate,
    tradingDays,
    applyPreset: (preset: DatePresetKey) => setSelection(preset),
    setRange: (startDate: string, endDate: string) => setSelection({ startDate, endDate }),
    setStartDate: (startDate: string) => setSelection({ ...range, startDate }),
    setEndDate: (endDate: string) => setSelection({ ...range, endDate }),
    calendarError: calendar.error,
  };
}
