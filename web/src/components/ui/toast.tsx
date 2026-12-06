/**
 * 轻提示条（基于 Radix Toast）：用于保存、授权、触发、复制等瞬时反馈；
 * 严重错误与 commit_unknown 仍应保留在页面内联 Banner，不依赖自动消失的提示条。
 */
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";
import { Toast as ToastPrimitive } from "radix-ui";
import { useEffect, useState } from "react";

import { cn } from "@/lib/utils";

export type ToastTone = "ok" | "info" | "warn" | "fail";

export interface ToastItem {
  id: number;
  tone: ToastTone;
  title: string;
  description?: string;
  duration?: number;
}

type Listener = (items: ToastItem[]) => void;

const MAX_TOASTS = 4;
let seq = 0;
let queue: ToastItem[] = [];
const listeners = new Set<Listener>();

function emit() {
  const snapshot = [...queue];
  for (const fn of listeners) fn(snapshot);
}

function push(tone: ToastTone, title: string, description?: string, duration = 3500): number {
  const id = ++seq;
  queue = [...queue.slice(-(MAX_TOASTS - 1)), { id, tone, title, description, duration }];
  emit();
  return id;
}

function dismiss(id: number) {
  queue = queue.filter((item) => item.id !== id);
  emit();
}

export const toast = {
  success: (title: string, description?: string) => push("ok", title, description),
  info: (title: string, description?: string) => push("info", title, description),
  warn: (title: string, description?: string) => push("warn", title, description, 4500),
  error: (title: string, description?: string) => push("fail", title, description, 5000),
  dismiss,
  /** 仅用于测试重置队列状态。 */
  clear: () => {
    queue = [];
    emit();
  },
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

export function Toaster() {
  const [items, setItems] = useState<ToastItem[]>(queue);
  useEffect(() => {
    listeners.add(setItems);
    setItems([...queue]);
    return () => {
      listeners.delete(setItems);
    };
  }, []);

  return (
    <ToastPrimitive.Provider swipeDirection="right" duration={3500}>
      {items.map((item) => {
        const Icon = ICON[item.tone];
        return (
          <ToastPrimitive.Root
            key={item.id}
            duration={item.duration}
            onOpenChange={(open) => !open && dismiss(item.id)}
            className={cn(
              "pointer-events-auto flex w-80 items-start gap-2.5 rounded-lg border bg-popover px-3.5 py-2.5 text-popover-foreground shadow-popover transition-[opacity,transform] data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:slide-out-to-right-full data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:slide-in-from-bottom-2",
              TONE_CLASS[item.tone],
            )}
          >
            <Icon aria-hidden className="toast-icon mt-0.5 size-4 flex-none" />
            <div className="min-w-0 flex-1">
              <ToastPrimitive.Title className="text-xs font-semibold leading-snug">
                {item.title}
              </ToastPrimitive.Title>
              {item.description && (
                <ToastPrimitive.Description className="mt-0.5 text-2xs leading-relaxed text-muted-foreground">
                  {item.description}
                </ToastPrimitive.Description>
              )}
            </div>
            <ToastPrimitive.Close
              aria-label="关闭提示"
              className="-mr-1 grid size-5 flex-none place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
            >
              <X className="size-3.5" />
            </ToastPrimitive.Close>
          </ToastPrimitive.Root>
        );
      })}
      <ToastPrimitive.Viewport className="pointer-events-none fixed right-5 bottom-5 z-50 flex max-w-[calc(100vw-2.5rem)] flex-col gap-2 outline-none" />
    </ToastPrimitive.Provider>
  );
}
