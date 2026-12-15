/**
 * 下拉操作菜单（基于 Base UI Menu）：提供标准菜单语义、键盘上下导航与危险项分隔。
 */
import { Menu as MenuPrimitive } from "@base-ui/react/menu";

import { cnState } from "@/lib/utils";

export const DropdownMenu = MenuPrimitive.Root;
export const DropdownMenuTrigger = MenuPrimitive.Trigger;
export const DropdownMenuGroup = MenuPrimitive.Group;
export const DropdownMenuRadioGroup = MenuPrimitive.RadioGroup;
export const DropdownMenuRadioItem = MenuPrimitive.RadioItem;
export const DropdownMenuRadioItemIndicator = MenuPrimitive.RadioItemIndicator;

type DropdownMenuContentProps = MenuPrimitive.Popup.Props &
  Pick<MenuPrimitive.Positioner.Props, "anchor" | "align" | "alignOffset" | "side" | "sideOffset">;

export function DropdownMenuContent({
  className,
  anchor,
  align = "end",
  alignOffset,
  side,
  sideOffset = 6,
  ...props
}: DropdownMenuContentProps) {
  return (
    <MenuPrimitive.Portal>
      <MenuPrimitive.Positioner
        positionMethod="fixed"
        anchor={anchor}
        align={align}
        alignOffset={alignOffset}
        side={side}
        sideOffset={sideOffset}
        className="isolate z-50 outline-none"
      >
        <MenuPrimitive.Popup
          className={cnState(
            className,
            "max-h-(--available-height) min-w-44 origin-(--transform-origin) overflow-y-auto overscroll-contain rounded-lg border bg-popover p-1 text-popover-foreground shadow-popover outline-none",
            "transition-[opacity,scale] duration-150 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0 data-instant:transition-none motion-reduce:transition-none",
          )}
          {...props}
        />
      </MenuPrimitive.Positioner>
    </MenuPrimitive.Portal>
  );
}

export function DropdownMenuItem({
  className,
  danger = false,
  ...props
}: MenuPrimitive.Item.Props & { danger?: boolean }) {
  return (
    <MenuPrimitive.Item
      className={cnState(
        className,
        "flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-1.5 text-xs text-body outline-none select-none transition-colors data-highlighted:bg-overlay/[.06] data-disabled:pointer-events-none data-disabled:opacity-45 [&_svg]:size-3.5 [&_svg]:shrink-0",
        danger && "text-fail-fg data-highlighted:bg-destructive/10 data-highlighted:text-fail-fg",
      )}
      {...props}
    />
  );
}

export function DropdownMenuLabel({
  className,
  ...props
}: MenuPrimitive.GroupLabel.Props) {
  return (
    <MenuPrimitive.GroupLabel
      className={cnState(className, "px-2.5 py-1 text-2xs font-semibold text-faint")}
      {...props}
    />
  );
}

export function DropdownMenuSeparator({
  className,
  ...props
}: MenuPrimitive.Separator.Props) {
  return <MenuPrimitive.Separator className={cnState(className, "-mx-1 my-1 h-px bg-border-soft")} {...props} />;
}
