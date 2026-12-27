/**
 * 分隔线（基于 Base UI Separator）：统一水平与垂直分隔语义，替代手写 <span className="h-4 w-px bg-border" />。
 */
import { Separator as SeparatorPrimitive } from "@base-ui/react/separator";

import { cnState } from "@/shared/lib/utils";

export function Separator({
  className,
  orientation = "horizontal",
  ...props
}: SeparatorPrimitive.Props) {
  return (
    <SeparatorPrimitive
      orientation={orientation}
      className={cnState(
        className,
        "shrink-0 bg-border",
        orientation === "horizontal" ? "h-px w-full" : "h-4 w-px",
      )}
      {...props}
    />
  );
}
