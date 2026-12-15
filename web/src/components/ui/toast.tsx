/**
 * 轻提示条（基于 Base UI Toast + createToastManager）：用于保存、授权、触发、复制等瞬时反馈；
 * 严重错误与 commit_unknown 仍应保留在页面内联 Banner，不依赖自动消失的提示条。
 */
import { Toast as ToastPrimitive } from "@base-ui/react/toast";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

import { cn } from "@/lib/utils";

export type ToastTone = "ok" | "info" | "warn" | "fail";

export const toastManager = ToastPrimitive.createToastManager<{ tone: ToastTone }>();

function push(tone: ToastTone, title: string, description?: string, timeout = 3500): string {
  return toastManager.add({
    title,
    description,
    type: tone,
    timeout,
    data: { tone },
  });
}

export const toast = {
  success: (title: string, description?: string) => push("ok", title, description),
  info: (title: string, description?: string) => push("info", title, description),
  warn: (title: string, description?: string) => push("warn", title, description, 4500),
  error: (title: string, description?: string) => push("fail", title, description, 5000),
  dismiss: (id?: string) => toastManager.close(id),
  /** 仅用于测试重置队列状态。 */
  clear: () => toastManager.close(),
};

const ICON = {
  ok: CheckCircle2,
  info: Info,
  warn: AlertTriangle,
  fail: XCircle,
} as const;

const TONE_CLASS: Record<ToastTone, string> = {
  ok: "border-ok/30 [&_svg.toast-icon]:text-ok-fg",
  info: "border-info/30 [&_svg.toast-icon]:text-info",
  warn: "border-warn/30 [&_svg.toast-icon]:text-warn-fg",
  fail: "border-destructive/35 [&_svg.toast-icon]:text-fail-fg",
};

function ToastList() {
  const { toasts } = ToastPrimitive.useToastManager();
  return (
    <ToastPrimitive.Portal>
      <ToastPrimitive.Viewport className="pointer-events-none fixed right-5 bottom-5 z-50 flex max-w-[calc(100vw-2.5rem)] flex-col gap-2 outline-none">
        {toasts.map((item) => {
          const tone = ((item.data as { tone?: ToastTone } | undefined)?.tone ??
            (item.type as ToastTone | undefined) ??
            "info");
          const Icon = ICON[tone] ?? Info;
          return (
            <ToastPrimitive.Root
              key={item.id}
              toast={item}
              swipeDirection="right"
              className={cn(
                "pointer-events-auto flex w-80 items-start gap-2.5 rounded-lg border bg-popover px-3.5 py-2.5 text-popover-foreground shadow-popover transition-[opacity,transform] duration-150 data-ending-style:translate-x-full data-ending-style:opacity-0 data-limited:hidden data-starting-style:translate-y-2 data-starting-style:opacity-0",
                TONE_CLASS[tone],
              )}
            >
              <ToastPrimitive.Content className="flex min-w-0 flex-1 items-start gap-2.5">
                <Icon aria-hidden className="toast-icon mt-0.5 size-4 flex-none" />
                <div className="min-w-0 flex-1">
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
