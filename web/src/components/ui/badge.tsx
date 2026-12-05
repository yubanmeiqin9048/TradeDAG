import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

const badge = cva(
  "inline-flex h-5 items-center gap-1.5 rounded-[5px] border px-1.5 text-2xs font-medium whitespace-nowrap",
  {
    variants: {
      tone: {
        live: "border-primary/30 bg-primary/10 text-info",
        warn: "border-warn/25 bg-warn/10 text-warn-fg",
        fail: "border-destructive/35 bg-destructive/15 text-fail-fg",
        ok: "border-ok/25 bg-ok/10 text-ok-fg",
        mute: "border-border bg-overlay/[.03] text-muted-foreground",
      },
    },
    defaultVariants: { tone: "mute" },
  },
);

export function Badge({
  tone,
  dot,
  className,
  children,
  ...props
}: ComponentProps<"span"> & VariantProps<typeof badge> & { dot?: boolean }) {
  return (
    <span {...props} className={cn(badge({ tone }), className)}>
      {dot && <i aria-hidden className="size-[5px] rounded-full bg-current" />}
      {children}
    </span>
  );
}
