/**
 * 浮层容器（基于 Base UI Popover）：自动定位、碰撞翻转与自定义锚点，
 * 替代手写绝对定位与外部点击监听。
 */
import { Popover as PopoverPrimitive } from "@base-ui/react/popover";
import { useRef } from "react";

import { cn } from "@/lib/utils";

export const Popover = PopoverPrimitive.Root;
export const PopoverTrigger = PopoverPrimitive.Trigger;
export const PopoverClose = PopoverPrimitive.Close;
export const PopoverTitle = PopoverPrimitive.Title;
export const PopoverDescription = PopoverPrimitive.Description;

export type PopoverContentProps = PopoverPrimitive.Popup.Props &
  Pick<PopoverPrimitive.Positioner.Props, "align" | "alignOffset" | "side" | "sideOffset" | "anchor">;

export function PopoverContent({
  className,
  align = "start",
  alignOffset = 0,
  side = "bottom",
  sideOffset = 6,
  anchor,
  initialFocus,
  ref,
  ...props
}: PopoverContentProps) {
  const contentRef = useRef<HTMLDivElement | null>(null);
  return (
    <PopoverPrimitive.Portal>
      <PopoverPrimitive.Positioner
        positionMethod="fixed"
        collisionPadding={8}
        anchor={anchor}
        align={align}
        alignOffset={alignOffset}
        side={side}
        sideOffset={sideOffset}
        className="isolate z-40 outline-none"
      >
        <PopoverPrimitive.Popup
          ref={(node) => {
            contentRef.current = node;
            if (typeof ref === "function") ref(node);
            else if (ref) ref.current = node;
          }}
          tabIndex={-1}
          // 浮层打开时默认聚焦容器本身，避免自动聚焦内部首个带 Tip 的按钮导致气泡提示直接弹出。
          initialFocus={initialFocus ?? contentRef}
          className={cn(
            "z-40 origin-(--transform-origin) overflow-hidden rounded-lg border bg-popover text-popover-foreground shadow-popover outline-none transition-[opacity,transform] duration-150 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0",
            className,
          )}
          {...props}
        />
      </PopoverPrimitive.Positioner>
    </PopoverPrimitive.Portal>
  );
}
