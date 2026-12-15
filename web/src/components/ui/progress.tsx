/**
 * 进度条（基于 Base UI Progress）：提供标准 role="progressbar" 与 aria-valuenow 语义，
 * 由原语自动计算填充比例，用于成交与管线进度。
 */
import { Progress as ProgressPrimitive } from "@base-ui/react/progress";

import { cn } from "@/lib/utils";

export function Progress({
  className,
  indicatorClassName,
  value = 0,
  max = 100,
  ...props
}: ProgressPrimitive.Root.Props & { indicatorClassName?: string }) {
  const safeMax = max > 0 ? max : 100;
  const clamped = value == null ? null : Math.min(Math.max(value, 0), safeMax);
  return (
    <ProgressPrimitive.Root
      value={clamped}
      max={safeMax}
      className={cn("relative h-1.5 w-full overflow-hidden rounded-full bg-overlay/[.07]", className)}
      {...props}
    >
      <ProgressPrimitive.Track className="h-full w-full overflow-hidden rounded-full">
        <ProgressPrimitive.Indicator
          className={cn(
            "h-full rounded-full bg-primary transition-[width] duration-150",
            indicatorClassName,
          )}
        />
      </ProgressPrimitive.Track>
    </ProgressPrimitive.Root>
  );
}
