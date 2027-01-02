/**
 * 浮层容器（基于 Base UI Popover）：自动定位、碰撞翻转与自定义锚点，
 * 替代手写绝对定位与外部点击监听。
 */
import { Popover as PopoverPrimitive } from "@base-ui/react/popover";
import { useRender } from "@base-ui/react/use-render";
import { useRef } from "react";

import { cnState } from "@/shared/lib/utils";

export const Popover = PopoverPrimitive.Root;
export const PopoverTrigger = PopoverPrimitive.Trigger;

type PopoverContentProps = PopoverPrimitive.Popup.Props &
  Pick<PopoverPrimitive.Positioner.Props, "align" | "alignOffset" | "side" | "sideOffset" | "anchor">;

export function PopoverContent({
  className,
  align = "start",
  alignOffset,
  side,
  sideOffset = 6,
  anchor,
  initialFocus,
  ...props
}: PopoverContentProps) {
  // 默认聚焦容器，避免首个按钮的 Tip 自动弹出；由 Base UI 合并内部与调用方的 ref。
  const contentRef = useRef<HTMLDivElement>(null);
  const popup = useRender({
    ref: contentRef,
    render: (
      <PopoverPrimitive.Popup
        initialFocus={initialFocus ?? contentRef}
        className={cnState(
          className,
          "max-h-(--available-height) max-w-[calc(100vw-1rem)] origin-(--transform-origin) overflow-hidden rounded-lg border bg-popover text-popover-foreground shadow-popover outline-none",
          "transition-[opacity,scale] duration-150 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0 data-instant:transition-none motion-reduce:transition-none",
        )}
        {...props}
      />
    ),
  });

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
        className="isolate z-50 outline-none"
      >
        {popup}
      </PopoverPrimitive.Positioner>
    </PopoverPrimitive.Portal>
  );
}
