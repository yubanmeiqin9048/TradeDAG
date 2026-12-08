/**
 * 浮层容器（基于 Radix Popover）：自动定位、碰撞翻转，替代手写绝对定位与外部点击监听。
 */
import { Popover as PopoverPrimitive } from "radix-ui";
import { useRef, type ComponentProps } from "react";

import { cn } from "@/lib/utils";

export const Popover = PopoverPrimitive.Root;
export const PopoverTrigger = PopoverPrimitive.Trigger;
export const PopoverAnchor = PopoverPrimitive.Anchor;
export const PopoverClose = PopoverPrimitive.Close;

export function PopoverContent({
  className,
  align = "start",
  sideOffset = 6,
  onOpenAutoFocus,
  ref,
  ...props
}: ComponentProps<typeof PopoverPrimitive.Content>) {
  const contentRef = useRef<HTMLDivElement | null>(null);
  return (
    <PopoverPrimitive.Portal>
      <PopoverPrimitive.Content
        ref={(node) => {
          contentRef.current = node;
          if (typeof ref === "function") ref(node);
          else if (ref) ref.current = node;
        }}
        tabIndex={-1}
        align={align}
        sideOffset={sideOffset}
        onOpenAutoFocus={(event) => {
          onOpenAutoFocus?.(event);
          // 浮层打开时默认聚焦容器本身，避免自动聚焦内部首个带 Tip 的按钮导致气泡提示直接弹出。
          if (!event.defaultPrevented) {
            event.preventDefault();
            contentRef.current?.focus({ preventScroll: true });
          }
        }}
        className={cn(
          "z-40 overflow-hidden rounded-lg border bg-popover text-popover-foreground shadow-popover outline-none data-[side=bottom]:slide-in-from-top-1 data-[side=top]:slide-in-from-bottom-1 data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-95 data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95",
          className,
        )}
        {...props}
      />
    </PopoverPrimitive.Portal>
  );
}
