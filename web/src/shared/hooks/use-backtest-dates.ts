import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/shared/api/resources";
import { computeBacktestDateRange, currentBeijingYmd, type DatePresetKey } from "@/shared/lib/backtest-trace";

export function useBacktestDates(open: boolean, initial: DatePresetKey) {
  const calendar = useQuery({
    queryKey: ["backtests", "trading-days", currentBeijingYmd()],
    queryFn: ({ signal }) => api.recentBacktestTradingDays(signal),
    enabled: open,
    staleTime: Infinity,
  });
  const [selection, setSelection] = useState<DatePresetKey | { startDate: string; endDate: string }>(initial);
  const range = typeof selection === "string"
    ? computeBacktestDateRange(selection, calendar.data ?? [])
    : selection;
  return {
    ...range,
    applyPreset: (preset: DatePresetKey) => setSelection(preset),
    setStartDate: (startDate: string) => setSelection({ ...range, startDate }),
    setEndDate: (endDate: string) => setSelection({ ...range, endDate }),
    calendarError: calendar.error,
  };
}
