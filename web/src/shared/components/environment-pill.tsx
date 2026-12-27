/**
 * 全站统一的交易环境视觉与文字标识原语，通过色彩与实心/空心几何形态明确区分「实盘」与「模拟」。
 */
import type { TradingEnvironment } from "@/shared/api/resources";
import { ENVIRONMENT_LABEL, ENVIRONMENT_TRADE_LABEL } from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";

export function EnvironmentDot({
  environment,
  authorized = true,
  size = "sm",
  className,
}: {
  environment: TradingEnvironment;
  authorized?: boolean;
  size?: "sm" | "md";
  className?: string;
}) {
  const dotState = !authorized ? "off" : environment;
  return (
    <i
      aria-hidden
      data-env-dot={dotState}
      className={cn(
        "flex-none rounded-full",
        size === "md" ? "size-2" : "size-1.5",
        !authorized
          ? "border-[1.5px] border-faint bg-transparent"
          : environment === "live"
            ? "bg-info"
            : "border-[1.75px] border-sim bg-transparent",
        className,
      )}
    />
  );
}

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
        "inline-flex h-5 shrink-0 items-center gap-1.5 rounded-md border px-1.5 text-2xs font-medium whitespace-nowrap",
        "border-border-soft bg-muted text-body",
        muted && "opacity-70",
        className,
      )}
    >
      <EnvironmentDot environment={environment} />
      {full ? ENVIRONMENT_TRADE_LABEL[environment] : ENVIRONMENT_LABEL[environment]}
    </span>
  );
}
