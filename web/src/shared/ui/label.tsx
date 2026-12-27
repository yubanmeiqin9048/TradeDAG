/**
 * 表单标签（原生 <label>）：防止双击误选文本并与复选框、开关等表单控件关联。
 */
import type { ComponentProps } from "react";

import { cn } from "@/shared/lib/utils";

export function Label({ className, ...props }: ComponentProps<"label">) {
  return (
    <label
      className={cn(
        "text-2xs font-medium text-muted-foreground select-none peer-disabled:cursor-not-allowed peer-disabled:opacity-45 peer-data-disabled:cursor-not-allowed peer-data-disabled:opacity-45",
        className,
      )}
      {...props}
    />
  );
}
