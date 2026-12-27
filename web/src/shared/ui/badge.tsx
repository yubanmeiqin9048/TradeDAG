import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";

import { cn } from "@/shared/lib/utils";

/**
 * 语义微标（暗座舱正交语法）：
 * - ok / mute：静默无色中性胶囊（无点、无勾）
 * - draft：无点无勾的虚线中性胶囊（专用于草稿标识）
 * - live：中性胶囊 + 5px 靛蓝圆点（仅进行中/实时态使用圆点）
 * - warn / fail：极淡语义底色 + 细边 + 深语义文字（无需圆点，一眼锁定异常）
 */
const badge = cva(
  "inline-flex h-5 items-center gap-1.5 rounded-md border px-1.5 text-2xs font-medium whitespace-nowrap",
  {
    variants: {
      tone: {
        live: "border-border-soft bg-muted text-body",
        warn: "border-warn-border bg-warn-surface text-warn-fg",
        fail: "border-fail-border bg-fail-surface text-fail-fg",
        ok: "border-border-soft bg-inset text-body",
        mute: "border-border-soft bg-muted text-muted-foreground",
        draft: "border-dashed border-border bg-inset/75 text-muted-foreground",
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
  const resolved = tone ?? "mute";
  const showLiveDot = resolved === "live" && dot !== false;
  return (
    <span {...props} className={cn(badge({ tone: resolved }), className)}>
      {showLiveDot && <i aria-hidden className="size-[5px] flex-none rounded-full bg-info" />}
      {children}
    </span>
  );
}
