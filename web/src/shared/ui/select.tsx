/**
 * 下拉选择器（基于 Base UI Select）：替代原生 <select>，原生支持 null / 空值选项与 items 标签映射，
 * 保持深浅主题、圆角、阴影与键盘导航一致。
 */
import { Select as SelectPrimitive } from "@base-ui/react/select";
import { Check, ChevronDown, ChevronUp } from "lucide-react";

import { cnState } from "@/shared/lib/utils";

export const Select = SelectPrimitive.Root;
export const SelectGroup = SelectPrimitive.Group;
export const SelectValue = SelectPrimitive.Value;

export function SelectTrigger({
  className,
  size = "md",
  children,
  ...props
}: SelectPrimitive.Trigger.Props & { size?: "sm" | "md" }) {
  return (
    <SelectPrimitive.Trigger
      className={cnState(
        className,
        "flex w-full min-w-0 cursor-pointer items-center justify-between gap-1.5 rounded-md border border-input bg-card text-xs text-foreground shadow-control transition-[border-color,box-shadow] duration-150 outline-none hover:border-ring/50 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/15 disabled:cursor-not-allowed disabled:opacity-45 data-disabled:cursor-not-allowed data-disabled:opacity-45 data-placeholder:text-faint [&>span]:truncate",
        size === "sm" ? "h-7 px-2" : "h-8 px-2.5",
      )}
      {...props}
    >
      {children}
      <SelectPrimitive.Icon className="shrink-0 text-faint">
        <ChevronDown className="size-3.5" />
      </SelectPrimitive.Icon>
    </SelectPrimitive.Trigger>
  );
}

export function SelectContent({
  className,
  children,
  align = "start",
  ...props
}: SelectPrimitive.Popup.Props & Pick<SelectPrimitive.Positioner.Props, "align">) {
  return (
    <SelectPrimitive.Portal>
      <SelectPrimitive.Positioner
        positionMethod="fixed"
        align={align}
        sideOffset={4}
        alignItemWithTrigger={false}
        className="isolate z-50 outline-none"
      >
        <SelectPrimitive.Popup
          className={cnState(
            className,
            "relative flex max-h-(--available-height) min-w-(--anchor-width) flex-col origin-(--transform-origin) overflow-hidden rounded-lg border bg-popover text-popover-foreground shadow-popover outline-none transition-[opacity,transform] duration-150 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0",
          )}
          {...props}
        >
          <SelectPrimitive.ScrollUpArrow className="top-0 z-10 flex h-5 w-full cursor-default items-center justify-center bg-popover text-faint">
            <ChevronUp className="size-3.5" />
          </SelectPrimitive.ScrollUpArrow>
          <SelectPrimitive.List className="min-h-0 max-h-72 scroll-py-6 overflow-y-auto overscroll-contain p-1">
            {children}
          </SelectPrimitive.List>
          <SelectPrimitive.ScrollDownArrow className="bottom-0 z-10 flex h-5 w-full cursor-default items-center justify-center bg-popover text-faint">
            <ChevronDown className="size-3.5" />
          </SelectPrimitive.ScrollDownArrow>
        </SelectPrimitive.Popup>
      </SelectPrimitive.Positioner>
    </SelectPrimitive.Portal>
  );
}

export function SelectLabel({
  className,
  ...props
}: SelectPrimitive.GroupLabel.Props) {
  return (
    <SelectPrimitive.GroupLabel
      className={cnState(className, "px-2 py-1 text-2xs font-semibold text-faint")}
      {...props}
    />
  );
}

export function SelectItem({
  className,
  children,
  ...props
}: SelectPrimitive.Item.Props) {
  return (
    <SelectPrimitive.Item
      className={cnState(
        className,
        "relative flex w-full cursor-pointer items-center rounded-md py-1.5 pr-7 pl-2 text-xs text-body outline-none select-none transition-colors data-highlighted:bg-overlay/[.06] data-highlighted:text-foreground data-disabled:pointer-events-none data-disabled:opacity-45 data-selected:font-medium data-selected:text-foreground",
      )}
      {...props}
    >
      <SelectPrimitive.ItemText className="min-w-0 flex-1 truncate">
        {children}
      </SelectPrimitive.ItemText>
      <SelectPrimitive.ItemIndicator className="pointer-events-none absolute right-2 text-foreground">
        <Check className="size-3.5" strokeWidth={2.2} />
      </SelectPrimitive.ItemIndicator>
    </SelectPrimitive.Item>
  );
}
