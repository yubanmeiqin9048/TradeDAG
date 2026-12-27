/**
 * 通用模态弹窗（基于 Base UI Dialog）：用于轻量创建、改名、复制等聚焦表单。
 */
import { Dialog as DialogPrimitive } from "@base-ui/react/dialog";
import { X } from "lucide-react";
import type { ComponentProps } from "react";

import { cn, cnState } from "@/shared/lib/utils";

export const Dialog = DialogPrimitive.Root;

export function DialogContent({
  className,
  children,
  showClose = true,
  ...props
}: DialogPrimitive.Popup.Props & { showClose?: boolean }) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Backdrop className="fixed inset-0 z-50 bg-scrim backdrop-blur-[2px] transition-opacity duration-150 data-ending-style:opacity-0 data-starting-style:opacity-0 motion-reduce:transition-none" />
      <DialogPrimitive.Popup
        className={cnState(
          className,
          "fixed top-1/2 left-1/2 z-50 grid max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 gap-4 overflow-y-auto rounded-xl border bg-card p-5 text-card-foreground shadow-popover focus:outline-none",
          "transition-[opacity,scale] duration-150 data-ending-style:scale-95 data-ending-style:opacity-0 data-starting-style:scale-95 data-starting-style:opacity-0 motion-reduce:transition-none",
        )}
        {...props}
      >
        {children}
        {showClose && (
          <DialogPrimitive.Close
            aria-label="关闭弹窗"
            className="absolute top-3.5 right-3.5 grid size-7 cursor-pointer place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          >
            <X className="size-4" />
          </DialogPrimitive.Close>
        )}
      </DialogPrimitive.Popup>
    </DialogPrimitive.Portal>
  );
}

export function DialogHeader({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("flex flex-col gap-1 pr-7", className)} {...props} />;
}

export function DialogTitle({
  className,
  ...props
}: DialogPrimitive.Title.Props) {
  return <DialogPrimitive.Title className={cnState(className, "text-[15px] leading-snug font-semibold")} {...props} />;
}

export function DialogDescription({
  className,
  ...props
}: DialogPrimitive.Description.Props) {
  return <DialogPrimitive.Description className={cnState(className, "text-2xs leading-relaxed text-muted-foreground")} {...props} />;
}

export function DialogFooter({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("flex items-center justify-end gap-2 pt-1", className)} {...props} />;
}
