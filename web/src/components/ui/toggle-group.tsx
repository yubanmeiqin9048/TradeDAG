/**
 * 切换按钮组（基于 Base UI ToggleGroup + Toggle）：用于单选或多选紧凑选项组（筛选胶囊、多输出芯片等），
 * 提供方向键漫游焦点与标准 aria-pressed / data-pressed 状态管理。
 */
import { Toggle as TogglePrimitive } from "@base-ui/react/toggle";
import { ToggleGroup as ToggleGroupPrimitive } from "@base-ui/react/toggle-group";

import { cn } from "@/lib/utils";

export function ToggleGroup({
  className,
  ...props
}: ToggleGroupPrimitive.Props) {
  return (
    <ToggleGroupPrimitive
      className={cn("inline-flex items-center gap-0.5 rounded-lg bg-muted p-0.5", className)}
      {...props}
    />
  );
}

export function ToggleGroupItem({
  className,
  ...props
}: TogglePrimitive.Props) {
  return (
    <TogglePrimitive
      className={cn(
        "inline-flex cursor-pointer items-center justify-center gap-1 rounded-md px-2 py-1 text-2xs text-muted-foreground transition-[color,background-color,box-shadow] duration-150 outline-none hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-45 data-disabled:pointer-events-none data-disabled:opacity-45 data-pressed:bg-card data-pressed:font-medium data-pressed:text-foreground data-pressed:shadow-control",
        className,
      )}
      {...props}
    />
  );
}
