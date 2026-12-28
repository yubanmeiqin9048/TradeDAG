import {
  ArrowRight,
  Calendar,
  Check,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { currentBeijingYmd } from "@/shared/lib/backtest-trace";
import { cn } from "@/shared/lib/utils";
import { Popover, PopoverContent } from "./popover";

export interface DateRangePreset<K extends string = string> {
  readonly key: K;
  readonly label: string;
}

export interface DateRangePickerProps<K extends string = string> {
  startDate: string;
  endDate: string;
  onStartDateChange: (value: string) => void;
  onEndDateChange: (value: string) => void;
  onRangeChange: (start: string, end: string) => void;
  presets?: readonly DateRangePreset<K>[];
  activePreset?: K | null;
  onSelectPreset?: (key: K) => void;
  maxDate?: string;
  startAriaLabel?: string;
  endAriaLabel?: string;
  compact?: boolean;
  showInlinePresets?: boolean;
  className?: string;
}

const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"] as const;
const YMD_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

function parseYmd(ymd: string): { year: number; month: number; day: number } | null {
  const m = YMD_RE.exec(ymd.trim());
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  const day = Number(m[3]);
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  const check = new Date(Date.UTC(year, month - 1, day));
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() !== month - 1 ||
    check.getUTCDate() !== day
  ) {
    return null;
  }
  return { year, month, day };
}

function formatYmd(year: number, month: number, day: number): string {
  return `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

function normalizeTypedDate(raw: string): string | null {
  const trimmed = raw.trim();
  if (parseYmd(trimmed)) return trimmed;
  const compact = /^(\d{4})(\d{2})(\d{2})$/.exec(trimmed);
  if (compact) {
    const candidate = `${compact[1]}-${compact[2]}-${compact[3]}`;
    if (parseYmd(candidate)) return candidate;
  }
  return null;
}

function addMonths(ym: { year: number; month: number }, delta: number): { year: number; month: number } {
  const total = ym.year * 12 + (ym.month - 1) + delta;
  const year = Math.floor(total / 12);
  const month = ((total % 12) + 12) % 12 + 1;
  return { year, month };
}

function calendarDaysCount(startDate: string, endDate: string): number | null {
  const s = parseYmd(startDate);
  const e = parseYmd(endDate);
  if (!s || !e || startDate > endDate) return null;
  const ms =
    Date.UTC(e.year, e.month - 1, e.day) - Date.UTC(s.year, s.month - 1, s.day);
  return Math.round(ms / 86_400_000) + 1;
}

interface DayCell {
  ymd: string;
  day: number;
  inMonth: boolean;
  isWeekend: boolean;
}

function buildMonthGrid(year: number, month: number): DayCell[] {
  const firstDow = (new Date(Date.UTC(year, month - 1, 1)).getUTCDay() + 6) % 7; // Mon=0..Sun=6
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const prevYm = addMonths({ year, month }, -1);
  const daysInPrev = new Date(Date.UTC(prevYm.year, prevYm.month, 0)).getUTCDate();
  const nextYm = addMonths({ year, month }, 1);

  const cells: DayCell[] = [];
  for (let i = firstDow - 1; i >= 0; i -= 1) {
    const d = daysInPrev - i;
    const dow = cells.length % 7;
    cells.push({
      ymd: formatYmd(prevYm.year, prevYm.month, d),
      day: d,
      inMonth: false,
      isWeekend: dow >= 5,
    });
  }
  for (let d = 1; d <= daysInMonth; d += 1) {
    const dow = cells.length % 7;
    cells.push({
      ymd: formatYmd(year, month, d),
      day: d,
      inMonth: true,
      isWeekend: dow >= 5,
    });
  }
  let nextDay = 1;
  while (cells.length < 42) {
    const dow = cells.length % 7;
    cells.push({
      ymd: formatYmd(nextYm.year, nextYm.month, nextDay),
      day: nextDay,
      inMonth: false,
      isWeekend: dow >= 5,
    });
    nextDay += 1;
  }
  return cells;
}

function MonthGrid({
  year,
  month,
  today,
  maxDate,
  rangeStart,
  rangeEnd,
  onPickDay,
  onHoverDay,
}: {
  year: number;
  month: number;
  today: string;
  maxDate?: string;
  rangeStart: string;
  rangeEnd: string;
  onPickDay: (ymd: string) => void;
  onHoverDay: (ymd: string | null) => void;
}) {
  const cells = useMemo(() => buildMonthGrid(year, month), [year, month]);

  return (
    <div className="w-[224px] select-none">
      <div className="mb-1.5 grid grid-cols-7 text-center">
        {WEEKDAYS.map((w, idx) => (
          <span
            key={w}
            className={cn(
              "py-1 text-[10.5px] font-medium",
              idx >= 5 ? "text-faint/75" : "text-muted-foreground",
            )}
          >
            {w}
          </span>
        ))}
      </div>
      <div
        className="grid grid-cols-7 gap-y-0.5"
        onMouseLeave={() => onHoverDay(null)}
      >
        {cells.map((cell) => {
          if (!cell.inMonth) {
            return <span key={cell.ymd} aria-hidden className="h-7" />;
          }
          const disabled = Boolean(maxDate && cell.ymd > maxDate);
          const isStart = rangeStart !== "" && cell.ymd === rangeStart;
          const isEnd = rangeEnd !== "" && cell.ymd === rangeEnd;
          const isEndpoint = isStart || isEnd;
          const inRange =
            rangeStart !== "" &&
            rangeEnd !== "" &&
            cell.ymd > rangeStart &&
            cell.ymd < rangeEnd;
          const isToday = cell.ymd === today;
          const singleDay = isStart && isEnd;

          return (
            <div
              key={cell.ymd}
              className={cn(
                "relative flex h-7 items-center justify-center",
                inRange && "bg-primary/12",
                isStart && rangeEnd && !singleDay && "rounded-l-md bg-primary/12",
                isEnd && rangeStart && !singleDay && "rounded-r-md bg-primary/12",
              )}
            >
              <button
                type="button"
                disabled={disabled}
                tabIndex={disabled ? -1 : 0}
                aria-label={cell.ymd}
                aria-pressed={isEndpoint}
                onMouseEnter={() => {
                  if (!disabled) onHoverDay(cell.ymd);
                }}
                onClick={() => {
                  if (!disabled) onPickDay(cell.ymd);
                }}
                className={cn(
                  "relative grid size-7 place-items-center rounded-md font-mono text-[11.5px] tabular-nums transition-colors focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none",
                  disabled && "cursor-not-allowed text-faint/40",
                  !disabled &&
                    !isEndpoint &&
                    (cell.isWeekend
                      ? "text-faint hover:bg-accent hover:text-foreground"
                      : "text-foreground hover:bg-accent"),
                  isEndpoint && "bg-primary font-semibold text-primary-foreground shadow-control",
                )}
              >
                <span>{cell.day}</span>
                {isToday && !isEndpoint && (
                  <span
                    aria-hidden
                    className="absolute bottom-1 size-1 rounded-full bg-info"
                  />
                )}
              </button>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function DateRangePicker<K extends string = string>({
  startDate,
  endDate,
  onStartDateChange,
  onEndDateChange,
  onRangeChange,
  presets,
  activePreset,
  onSelectPreset,
  maxDate,
  startAriaLabel = "起始日期",
  endAriaLabel = "结束日期",
  compact = false,
  showInlinePresets = false,
  className,
}: DateRangePickerProps<K>) {
  const [open, setOpen] = useState(false);
  const [pendingStart, setPendingStart] = useState<string | null>(null);
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  const anchorRef = useRef<HTMLDivElement>(null);
  // 弹层关闭时 Base UI 会把焦点归还输入框；抑制这次程序化聚焦以免触发 onFocus 立即重开。
  const suppressFocusOpenRef = useRef(false);
  const closePopover = () => {
    suppressFocusOpenRef.current = true;
    setOpen(false);
    requestAnimationFrame(() => {
      suppressFocusOpenRef.current = false;
    });
  };
  const openFromInputFocus = () => {
    if (!suppressFocusOpenRef.current) setOpen(true);
  };

  const today = useMemo(() => currentBeijingYmd(), []);
  const monthCount = compact ? 1 : 2;

  const deriveInitialMonth = () => {
    const parsedEnd = parseYmd(endDate) ?? parseYmd(maxDate ?? "") ?? parseYmd(today)!;
    return monthCount === 2
      ? addMonths({ year: parsedEnd.year, month: parsedEnd.month }, -1)
      : { year: parsedEnd.year, month: parsedEnd.month };
  };

  const [viewMonth, setViewMonth] = useState<{ year: number; month: number }>(deriveInitialMonth);

  useEffect(() => {
    if (!open) {
      setPendingStart(null);
      setHoverDate(null);
      return;
    }
    const parsedEnd = parseYmd(endDate) ?? parseYmd(startDate) ?? parseYmd(maxDate ?? "") ?? parseYmd(today)!;
    setViewMonth(
      monthCount === 2
        ? addMonths({ year: parsedEnd.year, month: parsedEnd.month }, -1)
        : { year: parsedEnd.year, month: parsedEnd.month },
    );
  }, [open, endDate, startDate, maxDate, today, monthCount]);

  const rightMonth = addMonths(viewMonth, 1);

  const [previewStart, previewEnd] = useMemo(() => {
    if (pendingStart) {
      if (hoverDate) {
        return pendingStart <= hoverDate
          ? [pendingStart, hoverDate]
          : [hoverDate, pendingStart];
      }
      return [pendingStart, pendingStart];
    }
    if (startDate && endDate && startDate <= endDate) {
      return [startDate, endDate];
    }
    return [startDate, endDate];
  }, [pendingStart, hoverDate, startDate, endDate]);

  const handlePickDay = (ymd: string) => {
    if (!pendingStart) {
      setPendingStart(ymd);
      setHoverDate(ymd);
      return;
    }
    const [nextStart, nextEnd] =
      pendingStart <= ymd ? [pendingStart, ymd] : [ymd, pendingStart];
    onRangeChange(nextStart, nextEnd);
    setPendingStart(null);
    setHoverDate(null);
    closePopover();
  };

  const handlePresetClick = (key: K) => {
    onSelectPreset?.(key);
    setPendingStart(null);
    setHoverDate(null);
    closePopover();
  };

  const activePresetLabel = presets?.find((p) => p.key === activePreset)?.label;
  const spanDays = calendarDaysCount(startDate, endDate);
  const invalidOrder = Boolean(startDate && endDate && startDate > endDate);

  return (
    <div className={cn("flex flex-col gap-2", className)}>
      {showInlinePresets && presets && presets.length > 0 && (
        <div
          role="group"
          aria-label="快捷日期区间"
          className="flex flex-wrap items-center gap-1"
        >
          {presets.map((preset) => {
            const active = activePreset === preset.key;
            return (
              <button
                key={preset.key}
                type="button"
                aria-pressed={active}
                onClick={() => handlePresetClick(preset.key)}
                className={cn(
                  "h-6 cursor-pointer rounded-md border px-2 text-[11px] font-medium transition-colors",
                  active
                    ? "border-primary/40 bg-primary/10 text-info-fg"
                    : "border-border-soft bg-card text-muted-foreground hover:border-border hover:bg-accent/60 hover:text-foreground",
                )}
              >
                {preset.label}
              </button>
            );
          })}
        </div>
      )}

      <Popover
        open={open}
        onOpenChange={(next, details) => {
          if (!next && details?.reason === "outside-press") {
            const target = details.event?.target as Node | null;
            if (target && anchorRef.current?.contains(target)) return;
          }
          if (next) setOpen(true);
          else closePopover();
        }}
      >
        <div
          ref={anchorRef}
          className={cn(
            "flex items-center gap-1 rounded-md border bg-card px-2 shadow-control transition-colors focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/20",
            compact ? "h-8" : "h-9",
            invalidOrder ? "border-destructive" : "border-input",
          )}
        >
          <button
            type="button"
            aria-label="打开日期区间日历"
            aria-expanded={open}
            onClick={() => setOpen((prev) => !prev)}
            className="grid size-6 shrink-0 cursor-pointer place-items-center rounded text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          >
            <Calendar className="size-3.5" />
          </button>

          <input
            type="text"
            inputMode="numeric"
            aria-label={startAriaLabel}
            value={startDate}
            placeholder="YYYY-MM-DD"
            maxLength={10}
            onFocus={openFromInputFocus}
            onClick={() => setOpen(true)}
            onChange={(e) => onStartDateChange(e.target.value)}
            onBlur={(e) => {
              const normalized = normalizeTypedDate(e.target.value);
              if (normalized && normalized !== startDate) onStartDateChange(normalized);
            }}
            onKeyDown={(e) => {
              if (e.key === "Escape") closePopover();
            }}
            className="min-w-0 flex-1 bg-transparent text-center font-mono text-xs text-foreground tabular-nums placeholder:text-faint focus:outline-none"
          />

          <ArrowRight aria-hidden className="size-3 shrink-0 text-faint" />

          <input
            type="text"
            inputMode="numeric"
            aria-label={endAriaLabel}
            value={endDate}
            placeholder="YYYY-MM-DD"
            maxLength={10}
            onFocus={openFromInputFocus}
            onClick={() => setOpen(true)}
            onChange={(e) => onEndDateChange(e.target.value)}
            onBlur={(e) => {
              const normalized = normalizeTypedDate(e.target.value);
              if (normalized && normalized !== endDate) onEndDateChange(normalized);
            }}
            onKeyDown={(e) => {
              if (e.key === "Escape") closePopover();
            }}
            className="min-w-0 flex-1 bg-transparent text-center font-mono text-xs text-foreground tabular-nums placeholder:text-faint focus:outline-none"
          />

          {!compact && (
            <button
              type="button"
              onClick={() => setOpen((prev) => !prev)}
              className={cn(
                "shrink-0 cursor-pointer rounded px-1.5 py-0.5 text-[11px] font-medium transition-colors",
                activePresetLabel
                  ? "bg-primary/10 text-info-fg hover:bg-primary/15"
                  : "bg-inset text-muted-foreground hover:bg-accent hover:text-foreground",
              )}
            >
              {activePresetLabel ?? (spanDays != null ? `${spanDays} 天` : "自定义")}
            </button>
          )}
        </div>

        <PopoverContent
          anchor={anchorRef}
          align="start"
          sideOffset={6}
          initialFocus={false}
          finalFocus={false}
          className="w-auto p-0"
        >
          <div className={cn("flex", compact ? "flex-col" : "flex-col sm:flex-row")}>
            {presets && presets.length > 0 && !showInlinePresets && (
              <div
                role="group"
                aria-label="快捷日期区间"
                className="flex flex-row flex-wrap gap-1 border-b border-border-soft bg-inset/45 p-2 sm:w-32 sm:flex-col sm:border-r sm:border-b-0"
              >
                <span className="hidden px-2 py-1 text-[10.5px] font-medium text-faint sm:block">
                  快捷区间
                </span>
                {presets.map((preset) => {
                  const active = activePreset === preset.key;
                  return (
                    <button
                      key={preset.key}
                      type="button"
                      aria-pressed={active}
                      onClick={() => handlePresetClick(preset.key)}
                      className={cn(
                        "flex cursor-pointer items-center justify-between gap-1.5 rounded-md px-2 py-1.5 text-left text-xs transition-colors",
                        active
                          ? "bg-primary/10 font-medium text-info-fg"
                          : "text-body hover:bg-accent/70 hover:text-foreground",
                      )}
                    >
                      <span className="whitespace-nowrap">{preset.label}</span>
                      {active && <Check aria-hidden className="size-3 shrink-0" />}
                    </button>
                  );
                })}
              </div>
            )}

            <div className="flex flex-col">
              <div className="flex items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
                <div className="flex items-center gap-0.5">
                  <button
                    type="button"
                    aria-label="上一年"
                    onClick={() => setViewMonth((m) => addMonths(m, -12))}
                    className="grid size-6 cursor-pointer place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
                  >
                    <ChevronsLeft className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label="上一月"
                    onClick={() => setViewMonth((m) => addMonths(m, -1))}
                    className="grid size-6 cursor-pointer place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
                  >
                    <ChevronLeft className="size-3.5" />
                  </button>
                </div>

                <div className="flex flex-1 items-center justify-around font-mono text-xs font-semibold text-foreground tabular-nums">
                  <span>
                    {viewMonth.year}年 {viewMonth.month}月
                  </span>
                  {monthCount === 2 && (
                    <span>
                      {rightMonth.year}年 {rightMonth.month}月
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-0.5">
                  <button
                    type="button"
                    aria-label="下一月"
                    onClick={() => setViewMonth((m) => addMonths(m, 1))}
                    className="grid size-6 cursor-pointer place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
                  >
                    <ChevronRight className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    aria-label="下一年"
                    onClick={() => setViewMonth((m) => addMonths(m, 12))}
                    className="grid size-6 cursor-pointer place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
                  >
                    <ChevronsRight className="size-3.5" />
                  </button>
                </div>
              </div>

              <div className={cn("flex gap-4 p-3", monthCount === 2 && "flex-col sm:flex-row")}>
                <MonthGrid
                  year={viewMonth.year}
                  month={viewMonth.month}
                  today={today}
                  maxDate={maxDate}
                  rangeStart={previewStart}
                  rangeEnd={previewEnd}
                  onPickDay={handlePickDay}
                  onHoverDay={setHoverDate}
                />
                {monthCount === 2 && (
                  <MonthGrid
                    year={rightMonth.year}
                    month={rightMonth.month}
                    today={today}
                    maxDate={maxDate}
                    rangeStart={previewStart}
                    rangeEnd={previewEnd}
                    onPickDay={handlePickDay}
                    onHoverDay={setHoverDate}
                  />
                )}
              </div>

              <div className="flex items-center justify-between border-t border-border-soft bg-inset/35 px-3 py-1.5 text-[11px] text-muted-foreground">
                <span>
                  {pendingStart
                    ? `已选起始 ${pendingStart}，请点击结束日期`
                    : spanDays != null
                      ? `已选 ${spanDays} 个自然日`
                      : "点击起止日期或直接输入 YYYY-MM-DD"}
                </span>
                {pendingStart && (
                  <button
                    type="button"
                    onClick={() => {
                      setPendingStart(null);
                      setHoverDate(null);
                    }}
                    className="cursor-pointer text-info-fg hover:underline"
                  >
                    重选
                  </button>
                )}
              </div>
            </div>
          </div>
        </PopoverContent>
      </Popover>
    </div>
  );
}

export interface DatePickerProps {
  value: string;
  onChange: (value: string) => void;
  ariaLabel?: string;
  placeholder?: string;
  maxDate?: string;
  className?: string;
}

export function DatePicker({
  value,
  onChange,
  ariaLabel = "日期",
  placeholder = "YYYY-MM-DD",
  maxDate,
  className,
}: DatePickerProps) {
  const [open, setOpen] = useState(false);
  const anchorRef = useRef<HTMLDivElement>(null);
  // 弹层关闭时 Base UI 会把焦点归还输入框；抑制这次程序化聚焦以免触发 onFocus 立即重开。
  const suppressFocusOpenRef = useRef(false);
  const closePopover = () => {
    suppressFocusOpenRef.current = true;
    setOpen(false);
    requestAnimationFrame(() => {
      suppressFocusOpenRef.current = false;
    });
  };
  const openFromInputFocus = () => {
    if (!suppressFocusOpenRef.current) setOpen(true);
  };
  const today = useMemo(() => currentBeijingYmd(), []);

  const [viewMonth, setViewMonth] = useState<{ year: number; month: number }>(() => {
    const parsed = parseYmd(value) ?? parseYmd(today)!;
    return { year: parsed.year, month: parsed.month };
  });

  useEffect(() => {
    if (!open) return;
    const parsed = parseYmd(value) ?? parseYmd(today)!;
    setViewMonth({ year: parsed.year, month: parsed.month });
  }, [open, value, today]);

  const validValue = parseYmd(value) ? value : "";
  const canPickToday = !maxDate || today <= maxDate;

  return (
    <Popover
      open={open}
      onOpenChange={(next, details) => {
        if (!next && details?.reason === "outside-press") {
          const target = details.event?.target as Node | null;
          if (target && anchorRef.current?.contains(target)) return;
        }
        if (next) setOpen(true);
        else closePopover();
      }}
    >
      <div
        ref={anchorRef}
        className={cn(
          "flex h-8 items-center gap-1 rounded-md border border-input bg-card pr-1 pl-2.5 shadow-control transition-colors focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/20",
          className,
        )}
      >
        <input
          type="text"
          inputMode="numeric"
          aria-label={ariaLabel}
          value={value}
          placeholder={placeholder}
          maxLength={10}
          onFocus={openFromInputFocus}
          onClick={() => setOpen(true)}
          onChange={(e) => onChange(e.target.value)}
          onBlur={(e) => {
            const normalized = normalizeTypedDate(e.target.value);
            if (normalized && normalized !== value) onChange(normalized);
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape") closePopover();
          }}
          className="min-w-0 flex-1 bg-transparent font-mono text-xs text-foreground tabular-nums placeholder:text-faint focus:outline-none"
        />

        <button
          type="button"
          aria-label={`打开${ariaLabel}日历`}
          aria-expanded={open}
          onClick={() => setOpen((prev) => !prev)}
          className="grid size-6 shrink-0 cursor-pointer place-items-center rounded text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <Calendar className="size-3.5" />
        </button>
      </div>

      <PopoverContent
        anchor={anchorRef}
        align="start"
        sideOffset={6}
        initialFocus={false}
        className="w-auto p-0"
      >
        <div className="flex flex-col">
          <div className="flex items-center justify-between gap-2 border-b border-border-soft px-3 py-2">
            <div className="flex items-center gap-0.5">
              <button
                type="button"
                aria-label="上一年"
                onClick={() => setViewMonth((m) => addMonths(m, -12))}
                className="grid size-6 cursor-pointer place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
              >
                <ChevronsLeft className="size-3.5" />
              </button>
              <button
                type="button"
                aria-label="上一月"
                onClick={() => setViewMonth((m) => addMonths(m, -1))}
                className="grid size-6 cursor-pointer place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
              >
                <ChevronLeft className="size-3.5" />
              </button>
            </div>

            <span className="font-mono text-xs font-semibold text-foreground tabular-nums">
              {viewMonth.year}年 {viewMonth.month}月
            </span>

            <div className="flex items-center gap-0.5">
              <button
                type="button"
                aria-label="下一月"
                onClick={() => setViewMonth((m) => addMonths(m, 1))}
                className="grid size-6 cursor-pointer place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
              >
                <ChevronRight className="size-3.5" />
              </button>
              <button
                type="button"
                aria-label="下一年"
                onClick={() => setViewMonth((m) => addMonths(m, 12))}
                className="grid size-6 cursor-pointer place-items-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
              >
                <ChevronsRight className="size-3.5" />
              </button>
            </div>
          </div>

          <div className="p-3">
            <MonthGrid
              year={viewMonth.year}
              month={viewMonth.month}
              today={today}
              maxDate={maxDate}
              rangeStart={validValue}
              rangeEnd={validValue}
              onPickDay={(ymd) => {
                onChange(ymd);
                closePopover();
              }}
              onHoverDay={() => {}}
            />
          </div>

          <div className="flex items-center justify-between border-t border-border-soft bg-inset/35 px-3 py-1.5 text-[11px] text-muted-foreground">
            <span>直接输入 YYYY-MM-DD 或点选日期</span>
            {canPickToday && (
              <button
                type="button"
                onClick={() => {
                  onChange(today);
                  closePopover();
                }}
                className="cursor-pointer font-medium text-info-fg hover:underline"
              >
                今天
              </button>
            )}
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
