/**
 * 全站共用的交易类型筛选器（全部 / 实盘 / 模拟），在总览、交易计划、原单、成交与单元管理页保持一致交互。
 */
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import type { EnvironmentFilter } from "@/shared/hooks/use-environment-filter";
import { cn } from "@/shared/lib/utils";

const OPTIONS: readonly { value: EnvironmentFilter; label: string }[] = [
  { value: "all", label: "全部" },
  { value: "live", label: "实盘" },
  { value: "simulated", label: "模拟" },
];

export function EnvironmentFilterControl({
  value,
  onChange,
  className,
  size = "default",
  fullWidth = false,
}: {
  value: EnvironmentFilter;
  onChange: (next: EnvironmentFilter) => void;
  className?: string;
  size?: "default" | "compact";
  fullWidth?: boolean;
}) {
  return (
    <ToggleGroup
      aria-label="交易类型筛选"
      className={cn(fullWidth ? "grid w-full grid-cols-3" : "shrink-0", className)}
      value={[value]}
      onValueChange={([next]) => {
        if (next === "all" || next === "live" || next === "simulated") {
          onChange(next);
        }
      }}
    >
      {OPTIONS.map((opt) => (
        <ToggleGroupItem
          key={opt.value}
          value={opt.value}
          className={cn(
            fullWidth && "w-full justify-center",
            size === "compact" ? "h-7 px-2 text-xs whitespace-nowrap" : "whitespace-nowrap",
          )}
        >
          {opt.label}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  );
}
