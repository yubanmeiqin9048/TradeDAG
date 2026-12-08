/**
 * 切换按钮组（基于 Radix ToggleGroup）：用于单选或多选紧凑选项组（外观、模式切换、筛选胶囊、多输出芯片），
 * 提供方向键漫游焦点与标准 aria-pressed / data-[state=on] 状态管理。
 */
import { ToggleGroup as ToggleGroupPrimitive } from "radix-ui";
import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

export function ToggleGroup({
  className,
  ...props
}: ComponentProps<typeof ToggleGroupPrimitive.Root>) {
  return (
    <ToggleGroupPrimitive.Root
      className={cn("inline-flex items-center gap-0.5 rounded-lg bg-muted p-0.5", className)}
      {...props}
    />
  );
}

export function ToggleGroupItem({
  className,
  ...props
}: ComponentProps<typeof ToggleGroupPrimitive.Item>) {
  return (
    <ToggleGroupPrimitive.Item
      className={cn(
        "inline-flex items-center justify-center gap-1 rounded-md px-2 py-1 text-2xs text-muted-foreground transition-[color,background-color,box-shadow] duration-150 outline-none hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-45 data-[state=on]:bg-card data-[state=on]:font-medium data-[state=on]:text-foreground data-[state=on]:shadow-control aria-checked:bg-card aria-checked:font-medium aria-checked:text-foreground aria-checked:shadow-control",
        className,
      )}
      {...props}
    />
  );
}
