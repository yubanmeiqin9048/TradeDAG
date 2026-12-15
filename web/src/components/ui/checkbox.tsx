/**
 * 复选框（基于 Base UI Checkbox）：替代原生 <input type="checkbox">，统一深浅主题视觉、不确定态与键盘语义。
 */
import { Checkbox as CheckboxPrimitive } from "@base-ui/react/checkbox";
import { Check, Minus } from "lucide-react";

import { cn } from "@/lib/utils";

export function Checkbox({
  className,
  ...props
}: CheckboxPrimitive.Root.Props) {
  return (
    <CheckboxPrimitive.Root
      className={cn(
        "peer grid size-4 shrink-0 cursor-pointer place-items-center rounded-[4px] border border-input bg-card text-info-foreground shadow-control transition-colors outline-none hover:border-ring/70 focus-visible:ring-2 focus-visible:ring-ring/20 data-disabled:cursor-not-allowed data-disabled:opacity-45 data-checked:border-info data-checked:bg-info data-indeterminate:border-info data-indeterminate:bg-info",
        className,
      )}
      {...props}
    >
      <CheckboxPrimitive.Indicator
        className="grid place-items-center text-current"
        render={(indicatorProps, state) => (
          <span {...indicatorProps}>
            {state.indeterminate ? (
              <Minus className="size-3" strokeWidth={2.5} />
            ) : (
              <Check className="size-3" strokeWidth={2.5} />
            )}
          </span>
        )}
      />
    </CheckboxPrimitive.Root>
  );
}
