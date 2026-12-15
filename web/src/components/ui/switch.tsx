/**
 * 布尔开关（基于 Base UI Switch）：用于启用/停用或即时状态切换，提供标准 role="switch" 语义。
 */
import { Switch as SwitchPrimitive } from "@base-ui/react/switch";

import { cn } from "@/lib/utils";

export function Switch({
  className,
  size = "md",
  ...props
}: SwitchPrimitive.Root.Props & { size?: "sm" | "md" }) {
  return (
    <SwitchPrimitive.Root
      className={cn(
        "peer inline-flex shrink-0 cursor-pointer items-center rounded-full border border-transparent bg-input transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring/25 data-disabled:cursor-not-allowed data-disabled:opacity-45 data-checked:bg-info",
        size === "sm" ? "h-4 w-7" : "h-5 w-9",
        className,
      )}
      {...props}
    >
      <SwitchPrimitive.Thumb
        className={cn(
          "pointer-events-none block rounded-full bg-info-foreground shadow-control ring-0 transition-transform",
          size === "sm"
            ? "size-3 translate-x-0.5 data-checked:translate-x-3.5"
            : "size-4 translate-x-0.5 data-checked:translate-x-4.5",
        )}
      />
    </SwitchPrimitive.Root>
  );
}
