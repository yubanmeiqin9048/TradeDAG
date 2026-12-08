/**
 * 统一条目计数角标：替代各页面重复编写的 Count 小组件。
 */
import { cn } from "@/lib/utils";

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
        "inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border px-1.5 font-mono text-2xs font-semibold tabular-nums",
        isPositiveWarn
          ? "border-warn/25 bg-warn/10 text-warn-fg"
          : tone === "live"
            ? "border-info/30 bg-info/10 text-info"
            : "border-border bg-overlay/5 font-medium text-muted-foreground",
        className,
      )}
    >
      {value}
    </span>
  );
}
