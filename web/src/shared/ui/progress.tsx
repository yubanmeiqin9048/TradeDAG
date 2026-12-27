/**
 * 进度条（基于 Base UI Progress）：提供标准 role="progressbar" 与 aria-valuenow 语义，
 * 由原语自动计算填充比例，用于成交与管线进度。
 */
import { Progress as ProgressPrimitive } from "@base-ui/react/progress";

import { cn, cnState } from "@/shared/lib/utils";

export function Progress({
  className,
  indicatorClassName,
  ...props
}: ProgressPrimitive.Root.Props & { indicatorClassName?: string }) {
  return (
    <ProgressPrimitive.Root
      className={cnState(className, "relative h-1.5 w-full shrink-0 overflow-hidden rounded-full bg-overlay/[.07]")}
      {...props}
    >
      <ProgressPrimitive.Track className="h-full w-full overflow-hidden rounded-full">
        <ProgressPrimitive.Indicator
          className={cn(
            "h-full rounded-full bg-primary transition-[width] duration-150 data-indeterminate:hidden",
            indicatorClassName,
          )}
        />
      </ProgressPrimitive.Track>
    </ProgressPrimitive.Root>
  );
}
