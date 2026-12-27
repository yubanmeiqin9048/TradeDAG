/**
 * 轻提示条（基于 Base UI Toast + createToastManager）：用于保存、授权、触发、复制等瞬时反馈；
 * 严重错误与 commit_unknown 仍应保留在页面内联 Banner，不依赖自动消失的提示条。
 */
import { Toast as ToastPrimitive } from "@base-ui/react/toast";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

import { cn } from "@/shared/lib/utils";

type ToastTone = "ok" | "info" | "warn" | "fail";

const toastManager = ToastPrimitive.createToastManager();

function push(type: ToastTone, title: string, description?: string, timeout?: number) {
  return toastManager.add({ title, description, type, timeout });
}

export const toast = {
  success: (title: string, description?: string) => push("ok", title, description),
  info: (title: string, description?: string) => push("info", title, description),
  warn: (title: string, description?: string) => push("warn", title, description, 4500),
  error: (title: string, description?: string) => push("fail", title, description, 5000),
  dismiss: toastManager.close,
  clear: () => toastManager.close(),
};

const ICON: Record<string, typeof Info> = {
  ok: CheckCircle2,
  info: Info,
  warn: AlertTriangle,
  fail: XCircle,
};

function ToastList() {
  const { toasts } = ToastPrimitive.useToastManager();
  return (
    <ToastPrimitive.Portal>
      <ToastPrimitive.Viewport className="pointer-events-none fixed right-5 bottom-5 z-50 flex max-w-[calc(100vw-2.5rem)] flex-col gap-2 outline-none">
        {toasts.map((item) => {
          const Icon = ICON[item.type ?? "info"] ?? Info;
          return (
            <ToastPrimitive.Root
              key={item.id}
              toast={item}
              swipeDirection="right"
              className={cn(
                "pointer-events-auto flex w-80 max-w-full touch-pan-y items-start gap-2.5 rounded-lg border bg-popover px-3.5 py-2.5 shadow-popover select-none data-limited:hidden",
                "data-[type=ok]:border-border-soft data-[type=ok]:text-body data-[type=info]:border-border-soft data-[type=info]:text-body",
                "data-[type=warn]:border-border-soft data-[type=warn]:text-body data-[type=fail]:border-destructive/35 data-[type=fail]:text-fail-fg",
                "[transform:translateX(var(--toast-swipe-movement-x))] transition-[opacity,transform] duration-150 data-swiping:transition-none motion-reduce:transition-none",
                "data-starting-style:[transform:translateY(0.5rem)] data-starting-style:opacity-0 data-ending-style:[transform:translateX(calc(100%+var(--toast-swipe-movement-x)))] data-ending-style:opacity-0",
              )}
            >
              <ToastPrimitive.Content className="flex min-w-0 flex-1 items-start gap-2.5">
                <Icon aria-hidden className="mt-0.5 size-4 flex-none" />
                <div className="min-w-0 flex-1 text-popover-foreground">
                  <ToastPrimitive.Title className="text-xs leading-snug font-semibold" />
                  <ToastPrimitive.Description className="mt-0.5 text-2xs leading-relaxed text-muted-foreground" />
                </div>
                <ToastPrimitive.Close
                  aria-label="关闭提示"
                  className="-mr-1 grid size-5 flex-none cursor-pointer place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
                >
                  <X className="size-3.5" />
                </ToastPrimitive.Close>
              </ToastPrimitive.Content>
            </ToastPrimitive.Root>
          );
        })}
      </ToastPrimitive.Viewport>
    </ToastPrimitive.Portal>
  );
}

export function Toaster() {
  return (
    <ToastPrimitive.Provider toastManager={toastManager} timeout={3500} limit={4}>
      <ToastList />
    </ToastPrimitive.Provider>
  );
}
