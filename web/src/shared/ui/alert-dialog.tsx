import { AlertDialog } from "@base-ui/react/alert-dialog";
import { AlertTriangle } from "lucide-react";
import { useRef, type ReactNode } from "react";

import { Button } from "./button";
import { DialogContent, DialogFooter, DialogTitle } from "./dialog";

export interface ConfirmDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: ReactNode;
  details?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "default" | "danger";
  pending?: boolean;
  onConfirm: () => void | Promise<void>;
}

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
  const cancelRef = useRef<HTMLButtonElement>(null);

  return (
    <AlertDialog.Root
      open={open}
      onOpenChange={(next, eventDetails) => {
        if (!next && pending) {
          eventDetails.cancel();
          return;
        }
        onOpenChange(next);
      }}
    >
      <DialogContent showClose={false} initialFocus={tone === "danger" ? cancelRef : undefined}>
        <div className="flex items-start gap-3">
          {tone === "danger" && (
            <span
              aria-hidden
              className="mt-0.5 grid size-9 flex-none place-items-center rounded-lg border border-destructive/30 bg-muted text-fail-fg"
            >
              <AlertTriangle className="size-4" />
            </span>
          )}
          <div className="min-w-0 flex-1">
            <DialogTitle>{title}</DialogTitle>
            <AlertDialog.Description className="mt-1.5 text-xs leading-relaxed wrap-anywhere text-muted-foreground">
              {description}
            </AlertDialog.Description>
          </div>
        </div>
        {details && (
          <div className="min-w-0 rounded-lg border border-border-soft bg-inset px-3 py-2.5 text-2xs leading-relaxed text-body">
            {details}
          </div>
        )}
        <DialogFooter>
          <AlertDialog.Close ref={cancelRef} disabled={pending} render={<Button variant="secondary" />}>
            {cancelLabel}
          </AlertDialog.Close>
          <Button
            variant={tone === "danger" ? "danger" : "primary"}
            pending={pending}
            pendingText="处理中…"
            onClick={async () => {
              await onConfirm();
              onOpenChange(false);
            }}
          >
            {confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </AlertDialog.Root>
  );
}
