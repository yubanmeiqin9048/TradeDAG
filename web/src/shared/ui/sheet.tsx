/**
 * 抽屉面板（基于 Base UI Drawer）：原生支持左右侧滑出、滑动手势关闭与初始容器聚焦，
 * 展示宽表或二级详情时保留页面上下文。
 */
import { Drawer as DrawerPrimitive } from "@base-ui/react/drawer";
import { X } from "lucide-react";
import type { ComponentProps } from "react";

import { cn, cnState } from "@/shared/lib/utils";

export function Sheet({
  side = "right",
  ...props
}: Omit<DrawerPrimitive.Root.Props, "swipeDirection"> & { side?: "right" | "left" }) {
  return <DrawerPrimitive.Root {...props} swipeDirection={side} />;
}

export const SheetClose = DrawerPrimitive.Close;

export function SheetContent({ className, ...props }: DrawerPrimitive.Popup.Props) {
  return (
    <DrawerPrimitive.Portal>
      <DrawerPrimitive.Backdrop className="fixed inset-0 z-50 bg-scrim opacity-[calc(1-var(--drawer-swipe-progress))] backdrop-blur-[2px] transition-opacity duration-200 data-ending-style:opacity-0 data-ending-style:duration-[calc(var(--drawer-swipe-strength)*200ms)] data-starting-style:opacity-0 data-swiping:transition-none motion-reduce:transition-none" />
      <DrawerPrimitive.Viewport className="pointer-events-none fixed inset-0 z-50">
        <DrawerPrimitive.Popup
          className={cnState(
            className,
            "pointer-events-auto fixed inset-y-0 flex h-full w-[min(780px,88vw)] flex-col overflow-hidden bg-card text-card-foreground shadow-popover focus:outline-none",
            "data-[swipe-direction=right]:right-0 data-[swipe-direction=right]:border-l data-[swipe-direction=right]:[--slide-out:100%]",
            "data-[swipe-direction=left]:left-0 data-[swipe-direction=left]:border-r data-[swipe-direction=left]:[--slide-out:-100%]",
            "[transform:translateX(var(--drawer-swipe-movement-x))] transition-transform duration-200 data-swiping:select-none data-swiping:transition-none motion-reduce:transition-none",
            "data-starting-style:[transform:translateX(var(--slide-out))] data-ending-style:[transform:translateX(var(--slide-out))] data-ending-style:duration-[calc(var(--drawer-swipe-strength)*200ms)]",
          )}
          {...props}
        />
      </DrawerPrimitive.Viewport>
    </DrawerPrimitive.Portal>
  );
}

export function SheetHeader({
  className,
  children,
  showClose = true,
  ...props
}: ComponentProps<"div"> & { showClose?: boolean }) {
  return (
    <div className={cn("flex flex-none items-start gap-3 border-b px-5 py-4", className)} {...props}>
      <div className="min-w-0 flex-1">{children}</div>
      {showClose && (
        <DrawerPrimitive.Close
          aria-label="关闭抽屉"
          className="grid size-7 flex-none cursor-pointer place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        >
          <X className="size-4" />
        </DrawerPrimitive.Close>
      )}
    </div>
  );
}

export function SheetTitle({
  className,
  ...props
}: DrawerPrimitive.Title.Props) {
  return <DrawerPrimitive.Title className={cnState(className, "text-[15px] leading-snug font-semibold")} {...props} />;
}

export function SheetDescription({
  className,
  ...props
}: DrawerPrimitive.Description.Props) {
  return <DrawerPrimitive.Description className={cnState(className, "mt-0.5 text-2xs text-muted-foreground")} {...props} />;
}

export function SheetBody({ className, ...props }: DrawerPrimitive.Content.Props) {
  return <DrawerPrimitive.Content className={cnState(className, "min-h-0 flex-1 overflow-auto")} {...props} />;
}
