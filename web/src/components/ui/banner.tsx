/**
 * 横幅与内联警示条：统一页面顶部状态条与命令错误提示，支持内联快捷操作。
 */
import { AlertCircle, AlertTriangle, CheckCircle2, Info } from "lucide-react";
import type { ReactNode } from "react";

import type { ApiError } from "@/api/client";
import { cn } from "@/lib/utils";

export type BannerTone = "info" | "warn" | "fail" | "ok" | "mute";

const TONE_CLASS: Record<BannerTone, string> = {
  info: "border-info/25 bg-info/8 text-hint [&_svg.banner-icon]:text-info",
  warn: "border-warn/25 bg-warn/8 text-warn-fg [&_svg.banner-icon]:text-warn-fg",
  fail: "border-destructive/35 bg-destructive/12 text-fail-fg [&_svg.banner-icon]:text-fail-fg",
  ok: "border-ok/25 bg-ok/8 text-ok-fg [&_svg.banner-icon]:text-ok-fg",
  mute: "border-border bg-overlay/[.03] text-muted-foreground [&_svg.banner-icon]:text-faint",
};

const ICON = {
  info: Info,
  warn: AlertTriangle,
  fail: AlertCircle,
  ok: CheckCircle2,
  mute: Info,
} as const;

export function Banner({
  tone = "info",
  variant = "strip",
  icon = true,
  action,
  role,
  className,
  children,
}: {
  tone?: BannerTone;
  /** strip 为通栏顶条，inline 为带圆角的卡片内警示条。 */
  variant?: "strip" | "inline";
  icon?: boolean;
  action?: ReactNode;
  role?: "alert" | "status";
  className?: string;
  children: ReactNode;
}) {
  const Icon = ICON[tone];
  return (
    <div
      role={role ?? (tone === "fail" ? "alert" : undefined)}
      className={cn(
        "flex flex-none items-center gap-2 text-2xs leading-relaxed",
        variant === "strip" ? "border-b px-4 py-1.5" : "rounded-md border px-3 py-2",
        TONE_CLASS[tone],
        className,
      )}
    >
      {icon && <Icon aria-hidden className="banner-icon size-3.5 flex-none" />}
      <div className="min-w-0 flex-1">{children}</div>
      {action && <div className="flex flex-none items-center gap-1.5">{action}</div>}
    </div>
  );
}

/** 统一写请求错误条：区分 commit_unknown（结果未知，需核对后再决定是否重试）与普通错误。 */
export function ErrorBanner({
  error,
  className,
}: {
  error: ApiError | undefined;
  className?: string;
}) {
  if (!error) return null;
  const uncertain = error.problem.code === "commit_unknown";
  return (
    <Banner tone={uncertain ? "warn" : "fail"} variant="inline" role="alert" className={className}>
      {uncertain ? "未收到回应，结果未知。请先核对结果，再决定是否重试。" : error.problem.message}
    </Banner>
  );
}
