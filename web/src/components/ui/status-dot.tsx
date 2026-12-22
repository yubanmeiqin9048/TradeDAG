/**
 * 状态指示原语：ok 态渲染 Linear 风格实心靛蓝圆白勾，其余语义（live/warn/fail/mute）渲染圆点。
 */
import type { Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

const DOT_BG: Record<Exclude<Tone, "ok">, string> = {
  live: "bg-info",
  warn: "bg-warn",
  fail: "bg-destructive",
  mute: "bg-faint",
};

const DOT_RING: Record<Tone, string> = {
  live: "ring-3 ring-border-soft",
  ok: "ring-3 ring-ok/15",
  warn: "ring-3 ring-border-soft",
  fail: "ring-3 ring-destructive/20",
  mute: "",
};

/** Linear 风格实心圆白勾，供 StatusDot 与 Badge 的 ok 完成/正常态共用。 */
export function OkCheckMark({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden
      data-status-indicator="ok-check"
      viewBox="0 0 16 16"
      fill="none"
      className={cn("flex-none rounded-full text-ok", className)}
    >
      <circle cx="8" cy="8" r="8" fill="currentColor" />
      <path
        d="M4.8 8.3L7 10.5L11.4 5.9"
        stroke="var(--primary-foreground)"
        strokeWidth="1.9"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function StatusDot({
  tone,
  size = "sm",
  ring = false,
  pulse = false,
  className,
}: {
  tone: Tone;
  size?: "sm" | "md";
  ring?: boolean;
  pulse?: boolean;
  className?: string;
}) {
  if (tone === "ok") {
    return (
      <OkCheckMark
        className={cn(
          size === "md" ? "size-3.5" : "size-3",
          ring && DOT_RING.ok,
          pulse && "animate-pulse",
          className,
        )}
      />
    );
  }
  return (
    <i
      aria-hidden
      className={cn(
        "flex-none rounded-full",
        size === "md" ? "size-2" : "size-1.5",
        DOT_BG[tone],
        ring && DOT_RING[tone],
        pulse && "animate-pulse",
        className,
      )}
    />
  );
}
