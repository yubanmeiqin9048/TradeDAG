/**
 * 状态指示原语（暗座舱注意力分层）：
 * - live：实心靛蓝圆点（进行中 / 实时活跃）
 * - warn：实心琥珀圆点（需关注 / 结果未知 / 受限）
 * - fail：实心警戒红圆点（失败 / 阻断 / 拒单）
 * - ok：静默中性石墨圆点（正常基线 / 可用 / 已通过 / 已完成，不抢交互主色）
 * - mute：空心浅灰圆环（未启用 / 空闲 / 未核验 / 已归档）
 */
import type { Tone } from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";

const DOT_TONE: Record<Tone, string> = {
  live: "bg-info",
  warn: "bg-warn",
  fail: "bg-destructive",
  ok: "bg-hint",
  mute: "border-[1.5px] border-faint bg-transparent",
};

const DOT_RING: Record<Tone, string> = {
  live: "ring-3 ring-info/20",
  warn: "ring-3 ring-warn/20",
  fail: "ring-3 ring-destructive/20",
  ok: "",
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
      data-status-tone={tone}
      className={cn(
        "flex-none rounded-full",
        size === "md" ? "size-2" : "size-1.5",
        DOT_TONE[tone],
        ring && DOT_RING[tone],
        pulse && "animate-pulse",
        className,
      )}
    />
  );
}
