import { Clock } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { cn } from "@/shared/lib/utils";
import { Popover, PopoverContent } from "./popover";

export interface TimePickerProps {
  value: string;
  onChange: (value: string) => void;
  ariaLabel?: string;
  placeholder?: string;
  className?: string;
}

const HOURS = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, "0"));
const MINUTES_SECONDS = Array.from({ length: 60 }, (_, i) => String(i).padStart(2, "0"));

const TRADING_PRESETS: readonly { value: string; label: string }[] = [
  { value: "09:15:00", label: "09:15" },
  { value: "09:25:00", label: "09:25" },
  { value: "09:30:00", label: "09:30" },
  { value: "11:30:00", label: "11:30" },
  { value: "13:00:00", label: "13:00" },
  { value: "14:50:00", label: "14:50" },
  { value: "14:57:00", label: "14:57" },
  { value: "15:00:00", label: "15:00" },
];

function parseHms(raw: string): { h: string; m: string; s: string } | null {
  const trimmed = raw.trim();
  const colon = /^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$/.exec(trimmed);
  if (colon) {
    return {
      h: colon[1]!.padStart(2, "0"),
      m: colon[2]!,
      s: colon[3] ?? "00",
    };
  }
  const compact4 = /^([01]\d|2[0-3])([0-5]\d)$/.exec(trimmed);
  if (compact4) {
    return { h: compact4[1]!, m: compact4[2]!, s: "00" };
  }
  const compact6 = /^([01]\d|2[0-3])([0-5]\d)([0-5]\d)$/.exec(trimmed);
  if (compact6) {
    return { h: compact6[1]!, m: compact6[2]!, s: compact6[3]! };
  }
  return null;
}

export function normalizeTypedTime(raw: string): string | null {
  const parsed = parseHms(raw);
  if (!parsed) return null;
  return `${parsed.h}:${parsed.m}:${parsed.s}`;
}

function TimeColumn({
  label,
  options,
  selected,
  open,
  onSelect,
}: {
  label: string;
  options: readonly string[];
  selected: string;
  open: boolean;
  onSelect: (val: string) => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open || !listRef.current) return;
    const active = listRef.current.querySelector<HTMLElement>('[aria-selected="true"]');
    if (active && typeof active.scrollIntoView === "function") {
      active.scrollIntoView({ block: "center" });
    }
  }, [open, selected]);

  return (
    <div className="flex w-14 flex-col">
      <div className="border-b border-border-soft py-1 text-center text-[10.5px] font-medium text-faint">
        {label}
      </div>
      <div
        ref={listRef}
        role="listbox"
        aria-label={label}
        className="h-44 overflow-y-auto overscroll-contain p-1"
      >
        {options.map((opt) => {
          const isSelected = opt === selected;
          return (
            <button
              key={opt}
              type="button"
              role="option"
              aria-selected={isSelected}
              onClick={() => onSelect(opt)}
              className={cn(
                "flex h-6.5 w-full cursor-pointer items-center justify-center rounded-md font-mono text-xs tabular-nums transition-colors",
                isSelected
                  ? "bg-primary font-semibold text-primary-foreground shadow-control"
                  : "text-body hover:bg-accent hover:text-foreground",
              )}
            >
              {opt}
            </button>
          );
        })}
      </div>
    </div>
  );
}

export function TimePicker({
  value,
  onChange,
  ariaLabel = "时间",
  placeholder = "HH:MM:SS",
  className,
}: TimePickerProps) {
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

  const parsed = useMemo(() => parseHms(value) ?? { h: "09", m: "30", s: "00" }, [value]);

  const commitPart = (patch: Partial<{ h: string; m: string; s: string }>) => {
    const next = { ...parsed, ...patch };
    onChange(`${next.h}:${next.m}:${next.s}`);
  };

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
          maxLength={8}
          onFocus={openFromInputFocus}
          onClick={() => setOpen(true)}
          onChange={(e) => onChange(e.target.value)}
          onBlur={(e) => {
            const normalized = normalizeTypedTime(e.target.value);
            if (normalized && normalized !== value) onChange(normalized);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              const normalized = normalizeTypedTime(value);
              if (normalized && normalized !== value) onChange(normalized);
              closePopover();
            } else if (e.key === "Escape") {
              closePopover();
            }
          }}
          className="min-w-0 flex-1 bg-transparent font-mono text-xs text-foreground tabular-nums placeholder:text-faint focus:outline-none"
        />

        <button
          type="button"
          aria-label={`打开${ariaLabel}选择器`}
          aria-expanded={open}
          onClick={() => setOpen((prev) => !prev)}
          className="grid size-6 shrink-0 cursor-pointer place-items-center rounded text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <Clock className="size-3.5" />
        </button>
      </div>

      <PopoverContent
        anchor={anchorRef}
        align="start"
        sideOffset={6}
        initialFocus={false}
        finalFocus={false}
        className="w-auto p-0"
      >
        <div className="flex flex-col">
          <div className="border-b border-border-soft bg-inset/45 p-2">
            <div className="mb-1 text-[10.5px] font-medium text-faint">常用交易时刻</div>
            <div className="grid grid-cols-4 gap-1">
              {TRADING_PRESETS.map((preset) => {
                const active = value === preset.value;
                return (
                  <button
                    key={preset.value}
                    type="button"
                    aria-pressed={active}
                    onClick={() => {
                      onChange(preset.value);
                      closePopover();
                    }}
                    className={cn(
                      "h-6 cursor-pointer rounded border px-1.5 font-mono text-[11px] tabular-nums transition-colors",
                      active
                        ? "border-primary/40 bg-primary/10 font-semibold text-info-fg"
                        : "border-border-soft bg-card text-body hover:border-border hover:bg-accent/60 hover:text-foreground",
                    )}
                  >
                    {preset.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex divide-x divide-border-soft">
            <TimeColumn
              label="时"
              options={HOURS}
              selected={parsed.h}
              open={open}
              onSelect={(h) => commitPart({ h })}
            />
            <TimeColumn
              label="分"
              options={MINUTES_SECONDS}
              selected={parsed.m}
              open={open}
              onSelect={(m) => commitPart({ m })}
            />
            <TimeColumn
              label="秒"
              options={MINUTES_SECONDS}
              selected={parsed.s}
              open={open}
              onSelect={(s) => commitPart({ s })}
            />
          </div>

          <div className="flex items-center justify-between border-t border-border-soft bg-inset/35 px-2.5 py-1.5 text-[11px]">
            <span className="font-mono text-muted-foreground tabular-nums">
              {parsed.h}:{parsed.m}:{parsed.s}
            </span>
            <button
              type="button"
              onClick={() => {
                onChange(`${parsed.h}:${parsed.m}:${parsed.s}`);
                closePopover();
              }}
              className="cursor-pointer rounded bg-primary px-2 py-0.5 font-medium text-primary-foreground transition-colors hover:bg-primary-hover"
            >
              确定
            </button>
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
