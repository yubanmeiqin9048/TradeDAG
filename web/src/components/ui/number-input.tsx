/**
 * 数值输入框（基于 Base UI NumberField）：支持键盘上下微调、数值解析校验与失焦格式化，
 * 避免手写正则同步本地文本状态。
 */
import { NumberField as NumberFieldPrimitive } from "@base-ui/react/number-field";

import { cn } from "@/lib/utils";

const INTEGER_FORMAT: Intl.NumberFormatOptions = {
  useGrouping: false,
  maximumFractionDigits: 0,
};

const DECIMAL_FORMAT: Intl.NumberFormatOptions = {
  useGrouping: false,
  maximumFractionDigits: 10,
};

export interface NumberInputProps {
  value: number;
  onChange: (v: number) => void;
  integer?: boolean;
  min?: number;
  max?: number;
  step?: number | "any";
  disabled?: boolean;
  className?: string;
  "aria-label"?: string;
}

export function NumberInput({
  value,
  onChange,
  integer = false,
  min,
  max,
  step,
  disabled,
  className,
  "aria-label": ariaLabel,
}: NumberInputProps) {
  return (
    <NumberFieldPrimitive.Root
      value={value}
      min={min}
      max={max}
      step={step ?? (integer ? 1 : "any")}
      smallStep={integer ? 1 : 0.1}
      largeStep={integer ? 10 : 1}
      disabled={disabled}
      format={integer ? INTEGER_FORMAT : DECIMAL_FORMAT}
      onValueChange={(next) => {
        if (next === null || Number.isNaN(next)) return;
        onChange(integer ? Math.trunc(next) : next);
      }}
      className="min-w-0"
    >
      <NumberFieldPrimitive.Group className="flex min-w-0">
        <NumberFieldPrimitive.Input
          aria-label={ariaLabel}
          className={cn(
            "h-8 w-full min-w-0 rounded-md border border-input bg-card px-2.5 font-mono text-xs text-foreground shadow-control placeholder:text-faint transition-[border-color,box-shadow] duration-150 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/15 focus-visible:outline-none disabled:opacity-45 data-disabled:opacity-45",
            className,
          )}
        />
      </NumberFieldPrimitive.Group>
    </NumberFieldPrimitive.Root>
  );
}
