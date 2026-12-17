/**
 * 状态圆点原语：统一全站五类语义色与可选外环/呼吸态。
 */
import type { Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

const DOT_BG: Record<Tone, string> = {
  live: "bg-info",
  ok: "bg-ok",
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
