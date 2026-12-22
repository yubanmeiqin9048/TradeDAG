import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";

import { OkCheckMark } from "@/components/ui/status-dot";
import { cn } from "@/lib/utils";

const badge = cva(
  "inline-flex h-5 items-center gap-1.5 rounded-md border px-1.5 text-2xs font-medium whitespace-nowrap",
  {
    variants: {
      tone: {
        live: "border-border-soft bg-muted text-body",
        warn: "border-border-soft bg-muted text-body",
        fail: "border-border-soft bg-muted text-body",
        ok: "border-border-soft bg-inset text-body",
        mute: "border-border-soft bg-muted text-muted-foreground",
      },
    },
    defaultVariants: { tone: "mute" },
  },
);

type BadgeTone = NonNullable<VariantProps<typeof badge>["tone"]>;

const DOT_TONE: Record<Exclude<BadgeTone, "ok">, string> = {
  live: "bg-info",
  warn: "bg-warn",
  fail: "bg-destructive",
  mute: "bg-faint",
};

export function Badge({
  tone,
  dot,
  className,
  children,
  ...props
}: ComponentProps<"span"> & VariantProps<typeof badge> & { dot?: boolean }) {
  const resolved = tone ?? "mute";
  const showIndicator = dot ?? (resolved === "live" || resolved === "warn" || resolved === "fail");
  return (
    <span {...props} className={cn(badge({ tone: resolved }), className)}>
      {showIndicator &&
        (resolved === "ok" ? (
          <OkCheckMark className="size-[11px]" />
        ) : (
          <i aria-hidden className={cn("size-[5px] flex-none rounded-full", DOT_TONE[resolved])} />
        ))}
      {children}
    </span>
  );
}
