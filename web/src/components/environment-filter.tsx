/**
 * 全站共用的交易类型筛选器（全部 / 实盘 / 模拟），在单元管理、盘中执行、原单与成交页保持一致交互。
 */
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import type { EnvironmentFilter } from "@/hooks/use-environment-filter";
import { cn } from "@/lib/utils";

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
}: {
  value: EnvironmentFilter;
  onChange: (next: EnvironmentFilter) => void;
  className?: string;
  size?: "default" | "compact";
}) {
  return (
    <ToggleGroup
      aria-label="交易类型筛选"
      className={cn("shrink-0", className)}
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
          className={cn(size === "compact" ? "h-7 px-2 text-xs whitespace-nowrap" : "whitespace-nowrap")}
        >
          {opt.label}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  );
}
