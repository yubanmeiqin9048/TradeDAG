/**
 * 全站统一的交易环境视觉与文字标识胶囊，明确区分「实盘」与「模拟」。
 */
import type { TradingEnvironment } from "@/api/resources";
import { ENVIRONMENT_LABEL, ENVIRONMENT_TRADE_LABEL } from "@/lib/labels";
import { cn } from "@/lib/utils";

export function EnvironmentPill({
  environment,
  muted,
  full = false,
  className,
}: {
  environment: TradingEnvironment;
  muted?: boolean;
  full?: boolean;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex h-[18px] shrink-0 items-center gap-1 rounded border px-1.5 text-2xs font-semibold whitespace-nowrap",
        environment === "live"
          ? "border-info/35 bg-info/12 text-info-fg"
          : "border-warn/35 bg-warn/12 text-warn-fg",
        muted && "opacity-70",
        className,
      )}
    >
      <i
        aria-hidden
        className={cn("size-1.5 rounded-full", environment === "live" ? "bg-info" : "bg-warn")}
      />
      {full ? ENVIRONMENT_TRADE_LABEL[environment] : ENVIRONMENT_LABEL[environment]}
    </span>
  );
}
