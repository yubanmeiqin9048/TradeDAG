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
