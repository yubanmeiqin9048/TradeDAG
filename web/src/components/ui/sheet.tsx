/**
 * 抽屉面板（基于 Radix Dialog）：从右侧滑出展示宽表或二级详情，操作时保留页面上下文。
 */
import { X } from "lucide-react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { useRef, type ComponentProps } from "react";

import { cn } from "@/lib/utils";

export const Sheet = DialogPrimitive.Root;
export const SheetTrigger = DialogPrimitive.Trigger;
export const SheetClose = DialogPrimitive.Close;

export function SheetContent({
  className,
  children,
  onOpenAutoFocus,
  ref,
  ...props
}: ComponentProps<typeof DialogPrimitive.Content>) {
  const contentRef = useRef<HTMLDivElement | null>(null);
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-scrim backdrop-blur-[2px] data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0" />
      <DialogPrimitive.Content
        ref={(node) => {
          contentRef.current = node;
          if (typeof ref === "function") ref(node);
          else if (ref) ref.current = node;
        }}
        tabIndex={-1}
        onOpenAutoFocus={(event) => {
          onOpenAutoFocus?.(event);
          // 抽屉打开时默认聚焦容器本身，避免自动聚焦头部首个带 Tip 的按钮导致气泡提示直接弹出。
          if (!event.defaultPrevented) {
            event.preventDefault();
            contentRef.current?.focus({ preventScroll: true });
          }
        }}
        className={cn(
          "fixed inset-y-0 right-0 z-50 flex h-full w-[min(780px,88vw)] flex-col border-l bg-card text-card-foreground shadow-popover duration-200 focus:outline-none data-[state=closed]:animate-out data-[state=closed]:slide-out-to-right data-[state=open]:animate-in data-[state=open]:slide-in-from-right",
          className,
        )}
        {...props}
      >
        {children}
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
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
        <DialogPrimitive.Close
          aria-label="关闭抽屉"
          className="grid size-7 flex-none place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        >
          <X className="size-4" />
        </DialogPrimitive.Close>
      )}
    </div>
  );
}

export function SheetTitle({
  className,
  ...props
}: ComponentProps<typeof DialogPrimitive.Title>) {
  return <DialogPrimitive.Title className={cn("text-[15px] leading-snug font-semibold", className)} {...props} />;
}

export function SheetDescription({
  className,
  ...props
}: ComponentProps<typeof DialogPrimitive.Description>) {
  return <DialogPrimitive.Description className={cn("mt-0.5 text-2xs text-muted-foreground", className)} {...props} />;
}

export function SheetBody({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("min-h-0 flex-1 overflow-auto", className)} {...props} />;
}
