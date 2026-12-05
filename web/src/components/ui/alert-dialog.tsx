/**
 * 确认弹窗（基于 Radix AlertDialog）：用于授权、归档、放弃未保存修改等高风险或不可逆操作，
 * 替代原生 window.confirm，保持主题一致且不阻塞事件流与倒计时。
 */
import { AlertTriangle, ShieldAlert } from "lucide-react";
import { AlertDialog as AlertDialogPrimitive } from "radix-ui";
import type { ComponentProps, ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export const AlertDialog = AlertDialogPrimitive.Root;
export const AlertDialogTrigger = AlertDialogPrimitive.Trigger;
export const AlertDialogTitle = AlertDialogPrimitive.Title;
export const AlertDialogDescription = AlertDialogPrimitive.Description;
export const AlertDialogAction = AlertDialogPrimitive.Action;
export const AlertDialogCancel = AlertDialogPrimitive.Cancel;

export function AlertDialogContent({
  className,
  ...props
}: ComponentProps<typeof AlertDialogPrimitive.Content>) {
  return (
    <AlertDialogPrimitive.Portal>
      <AlertDialogPrimitive.Overlay className="fixed inset-0 z-50 bg-scrim backdrop-blur-[2px] data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0" />
      <AlertDialogPrimitive.Content
        className={cn(
          "fixed top-1/2 left-1/2 z-50 grid w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 gap-4 rounded-xl border bg-card p-5 text-card-foreground shadow-popover duration-150 focus:outline-none data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=closed]:zoom-out-95 data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95",
          className,
        )}
        {...props}
      />
    </AlertDialogPrimitive.Portal>
  );
}

export interface ConfirmDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: ReactNode;
  details?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "default" | "warn" | "danger";
  pending?: boolean;
  onConfirm: () => void | Promise<void>;
}

/** 标准化二次确认弹窗：区分普通、警示（如授权提交）与危险（如归档/丢弃）语气。 */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  details,
  confirmLabel = "确认",
  cancelLabel = "取消",
  tone = "default",
  pending = false,
  onConfirm,
}: ConfirmDialogProps) {
  return (
    <AlertDialog open={open} onOpenChange={(next) => !pending && onOpenChange(next)}>
      <AlertDialogContent>
        <div className="flex items-start gap-3">
          {tone !== "default" && (
            <span
              aria-hidden
              className={cn(
                "mt-0.5 grid size-9 flex-none place-items-center rounded-lg border",
                tone === "danger"
                  ? "border-destructive/30 bg-destructive/12 text-fail-fg"
                  : "border-warn/25 bg-warn/10 text-warn-fg",
              )}
            >
              {tone === "danger" ? <AlertTriangle className="size-4" /> : <ShieldAlert className="size-4" />}
            </span>
          )}
          <div className="min-w-0 flex-1">
            <AlertDialogPrimitive.Title className="text-[15px] leading-snug font-semibold">
              {title}
            </AlertDialogPrimitive.Title>
            <AlertDialogPrimitive.Description className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
              {description}
            </AlertDialogPrimitive.Description>
          </div>
        </div>
        {details && (
          <div className="rounded-lg border bg-inset px-3 py-2.5 text-2xs leading-relaxed text-body">
            {details}
          </div>
        )}
        <div className="flex items-center justify-end gap-2 pt-1">
          <AlertDialogPrimitive.Cancel asChild>
            <Button variant="ghost" disabled={pending}>
              {cancelLabel}
            </Button>
          </AlertDialogPrimitive.Cancel>
          <Button
            variant={tone === "danger" ? "danger" : "primary"}
            disabled={pending}
            onClick={async () => {
              await onConfirm();
              onOpenChange(false);
            }}
          >
            {pending ? "处理中…" : confirmLabel}
          </Button>
        </div>
      </AlertDialogContent>
    </AlertDialog>
  );
}
