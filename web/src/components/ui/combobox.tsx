/**
 * 可搜索组合选择器（基于 Base UI Combobox）：提供原生输入框过滤、方向键导航、
 * aria-activedescendant 与受控选项状态，替代手写 Popover + Input 组合框。
 */
import { Combobox as ComboboxPrimitive } from "@base-ui/react/combobox";
import { Check, ChevronDown } from "lucide-react";

import { cn } from "@/lib/utils";

export const Combobox = ComboboxPrimitive.Root;
export const ComboboxList = ComboboxPrimitive.List;
export const ComboboxCollection = ComboboxPrimitive.Collection;

export function ComboboxInputGroup({
  className,
  ...props
}: ComboboxPrimitive.InputGroup.Props) {
  return (
    <ComboboxPrimitive.InputGroup
      className={cn("relative flex w-full min-w-0 items-center", className)}
      {...props}
    />
  );
}

export function ComboboxInput({
  className,
  ...props
}: ComboboxPrimitive.Input.Props) {
  return (
    <ComboboxPrimitive.Input
      className={cn(
        "h-8 w-full min-w-0 rounded-md border border-input bg-card pr-7 pl-2.5 text-xs text-foreground shadow-control placeholder:text-faint transition-[border-color,box-shadow] duration-150 hover:border-ring/50 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/15 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-45",
        className,
      )}
      {...props}
    />
  );
}

export function ComboboxTrigger({
  className,
  children,
  ...props
}: ComboboxPrimitive.Trigger.Props) {
  return (
    <ComboboxPrimitive.Trigger
      className={cn(
        "absolute right-0 flex h-8 w-7 cursor-pointer items-center justify-center text-faint hover:text-foreground [&[data-popup-open]_svg]:rotate-180",
        className,
      )}
      {...props}
    >
      {children ?? <ChevronDown aria-hidden className="size-3.5 shrink-0 transition-transform" />}
    </ComboboxPrimitive.Trigger>
  );
}

export type ComboboxContentProps = ComboboxPrimitive.Popup.Props &
  Pick<ComboboxPrimitive.Positioner.Props, "align" | "alignOffset" | "side" | "sideOffset">;

export function ComboboxContent({
  className,
  align = "start",
  alignOffset = 0,
  side = "bottom",
  sideOffset = 4,
  ...props
}: ComboboxContentProps) {
  return (
    <ComboboxPrimitive.Portal>
      <ComboboxPrimitive.Positioner
        positionMethod="fixed"
        align={align}
        alignOffset={alignOffset}
        side={side}
        sideOffset={sideOffset}
        className="isolate z-50 outline-none"
      >
        <ComboboxPrimitive.Popup
          className={cn(
            "z-50 max-h-(--available-height,16rem) w-(--anchor-width) min-w-[8rem] origin-(--transform-origin) overflow-hidden rounded-lg border bg-popover p-1 text-popover-foreground shadow-popover outline-none transition-[opacity,transform] duration-150 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0",
            className,
          )}
          {...props}
        />
      </ComboboxPrimitive.Positioner>
    </ComboboxPrimitive.Portal>
  );
}

export function ComboboxItem({
  className,
  children,
  ...props
}: ComboboxPrimitive.Item.Props) {
  return (
    <ComboboxPrimitive.Item
      className={cn(
        "relative flex w-full cursor-pointer items-center rounded-md py-1.5 pr-7 pl-2 text-xs text-body outline-none select-none transition-colors data-highlighted:bg-overlay/[.06] data-highlighted:text-foreground data-disabled:pointer-events-none data-disabled:opacity-45 data-selected:font-medium data-selected:text-foreground",
        className,
      )}
      {...props}
    >
      <span className="min-w-0 flex-1 truncate">{children}</span>
      <ComboboxPrimitive.ItemIndicator
        render={
          <span className="pointer-events-none absolute right-2 flex size-3.5 items-center justify-center text-info" />
        }
      >
        <Check className="size-3.5" strokeWidth={2.2} />
      </ComboboxPrimitive.ItemIndicator>
    </ComboboxPrimitive.Item>
  );
}

export function ComboboxEmpty({
  className,
  ...props
}: ComboboxPrimitive.Empty.Props) {
  return (
    <ComboboxPrimitive.Empty
      className={cn("px-2 py-2 text-center text-2xs text-faint empty:hidden", className)}
      {...props}
    />
  );
}
