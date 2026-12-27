/**
 * 统一条目计数角标：替代各页面重复编写的 Count 小组件。
 */
import { cn } from "@/shared/lib/utils";

export function CountBadge({
  value,
  tone = "mute",
  className,
}: {
  value: number | string;
  tone?: "mute" | "warn" | "live";
  className?: string;
}) {
  const isPositiveWarn = tone === "warn" && (typeof value === "number" ? value > 0 : value !== "0");
  return (
    <span
      className={cn(
        "inline-grid h-[18px] min-w-[18px] place-items-center rounded-full px-1.5 font-mono text-2xs font-medium tabular-nums",
        isPositiveWarn
          ? "bg-muted text-body font-semibold"
          : tone === "live"
            ? "bg-muted text-foreground font-semibold"
            : "bg-muted text-muted-foreground",
        className,
      )}
    >
      {value}
    </span>
  );
}
