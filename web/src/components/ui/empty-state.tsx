/**
 * 统一空状态：清晰区分“无数据”与“读取失败”，提供温和图标、说明和下一步操作入口。
 */
import { AlertTriangle, CheckCircle2, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
  tone = "mute",
  compact = false,
  className,
}: {
  icon?: LucideIcon;
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  tone?: "mute" | "primary" | "warn" | "ok";
  compact?: boolean;
  className?: string;
}) {
  const ResolvedIcon = Icon ?? (tone === "warn" ? AlertTriangle : tone === "ok" ? CheckCircle2 : undefined);
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center text-center",
        compact ? "gap-2 px-4 py-6" : "gap-2.5 px-6 py-10",
        className,
      )}
    >
      {ResolvedIcon && (
        <span
          aria-hidden
          className={cn(
            "grid place-items-center rounded-xl border",
            compact ? "size-8" : "size-11",
            tone === "primary" && "border-primary/25 bg-primary/10 text-info",
            tone === "warn" && "border-warn/25 bg-warn/10 text-warn-fg",
            tone === "ok" && "border-ok/25 bg-ok/10 text-ok-fg",
            tone === "mute" && "border-border bg-inset text-faint",
          )}
        >
          <ResolvedIcon className={compact ? "size-4" : "size-5"} strokeWidth={1.6} />
        </span>
      )}
      <div className="max-w-xs space-y-1">
        <p className={cn("font-medium", compact ? "text-xs text-muted-foreground" : "text-sm font-semibold text-foreground")}>
          {title}
        </p>
        {description && <p className="text-2xs leading-relaxed text-faint">{description}</p>}
      </div>
      {action && <div className="pt-1">{action}</div>}
    </div>
  );
}
