/**
 * 抽屉面板（基于 Base UI Drawer）：原生支持左右侧滑出、滑动手势关闭与初始容器聚焦，
 * 展示宽表或二级详情时保留页面上下文。
 */
import { Drawer as DrawerPrimitive } from "@base-ui/react/drawer";
import { X } from "lucide-react";
import { createContext, useContext, useRef, type ComponentProps } from "react";

import { cn } from "@/lib/utils";

type SheetSide = "right" | "left";

const SheetSideContext = createContext<SheetSide>("right");

export function Sheet({
  side = "right",
  swipeDirection,
  ...props
}: DrawerPrimitive.Root.Props & { side?: SheetSide }) {
  return (
    <SheetSideContext.Provider value={side}>
      <DrawerPrimitive.Root swipeDirection={swipeDirection ?? side} {...props} />
    </SheetSideContext.Provider>
  );
}

export const SheetTrigger = DrawerPrimitive.Trigger;
export const SheetClose = DrawerPrimitive.Close;

export function SheetContent({
  className,
  children,
  side: sideProp,
  initialFocus,
  ref,
  ...props
}: DrawerPrimitive.Popup.Props & { side?: SheetSide }) {
  const ctxSide = useContext(SheetSideContext);
  const side = sideProp ?? ctxSide;
  const contentRef = useRef<HTMLDivElement | null>(null);

  return (
    <DrawerPrimitive.Portal>
      <DrawerPrimitive.Backdrop className="fixed inset-0 z-50 bg-scrim backdrop-blur-[2px] transition-opacity duration-200 data-ending-style:opacity-0 data-starting-style:opacity-0" />
      <DrawerPrimitive.Viewport className="fixed inset-0 z-50 pointer-events-none">
        <DrawerPrimitive.Popup
          ref={(node) => {
            contentRef.current = node;
            if (typeof ref === "function") ref(node);
            else if (ref) ref.current = node;
          }}
          tabIndex={-1}
          // 抽屉打开时默认聚焦容器本身，避免自动聚焦头部首个带 Tip 的按钮导致气泡提示直接弹出。
          initialFocus={initialFocus ?? contentRef}
          className={cn(
            "pointer-events-auto fixed inset-y-0 z-50 flex h-full w-[min(780px,88vw)] flex-col bg-card text-card-foreground shadow-popover transition-transform duration-200 focus:outline-none",
            side === "right"
              ? "right-0 border-l data-ending-style:translate-x-full data-starting-style:translate-x-full"
              : "left-0 border-r data-ending-style:-translate-x-full data-starting-style:-translate-x-full",
            className,
          )}
          {...props}
        >
          {children}
        </DrawerPrimitive.Popup>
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
  return <DrawerPrimitive.Title className={cn("text-[15px] leading-snug font-semibold", className)} {...props} />;
}

export function SheetDescription({
  className,
  ...props
}: DrawerPrimitive.Description.Props) {
  return <DrawerPrimitive.Description className={cn("mt-0.5 text-2xs text-muted-foreground", className)} {...props} />;
}

export function SheetBody({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("min-h-0 flex-1 overflow-auto", className)} {...props} />;
}
