import { NumberField } from "@base-ui/react/number-field";

import { cn } from "@/shared/lib/utils";

const INTEGER_FORMAT: Intl.NumberFormatOptions = {
  useGrouping: false,
  maximumFractionDigits: 0,
};

const DOUBLE_ROUND_TRIP_SIGNIFICANT_DIGITS = 17;

const DECIMAL_FORMAT: Intl.NumberFormatOptions = {
  useGrouping: false,
  maximumSignificantDigits: DOUBLE_ROUND_TRIP_SIGNIFICANT_DIGITS,
};

interface NumberInputProps {
  value: number;
  onChange: (value: number) => void;
  integer?: boolean;
  className?: string;
  "aria-label": string;
}

/** 必填数值允许临时清空；失焦时 NumberField 从受控值恢复显示。 */
export function NumberInput({
  value,
  onChange,
  integer = false,
  className,
  "aria-label": ariaLabel,
}: NumberInputProps) {
  return (
    <NumberField.Root
      required
      value={value}
      step={integer ? 1 : "any"}
      smallStep={integer ? 1 : 0.1}
      largeStep={integer ? 10 : 1}
      format={integer ? INTEGER_FORMAT : DECIMAL_FORMAT}
      onValueChange={(next) => {
        if (next !== null) onChange(next);
      }}
      className="flex min-w-0"
    >
      <NumberField.Input
        aria-label={ariaLabel}
        className={cn(
          "h-8 w-full min-w-0 rounded-md border border-input bg-card px-2.5 font-mono text-xs text-foreground shadow-control placeholder:text-faint transition-[border-color,box-shadow] duration-150 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/15 focus-visible:outline-none disabled:opacity-45 data-disabled:opacity-45",
          className,
        )}
      />
    </NumberField.Root>
  );
}
