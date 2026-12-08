/**
 * 主题切换（基于 Radix ToggleGroup）：浅色 / 深色 / 跟随系统三段单选，支持方向键漫游焦点。
 */
import { Monitor, Moon, Sun, type LucideIcon } from "lucide-react";

import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import type { ThemePreference } from "@/lib/theme";
import { cn } from "@/lib/utils";

const OPTIONS: { value: ThemePreference; label: string; title: string; icon: LucideIcon }[] = [
  { value: "light", label: "浅色", title: "浅色模式", icon: Sun },
  { value: "dark", label: "深色", title: "深色模式", icon: Moon },
  { value: "system", label: "系统", title: "跟随系统主题", icon: Monitor },
];

export function ThemeSwitch({
  value,
  onChange,
  className,
}: {
  value: ThemePreference;
  onChange: (value: ThemePreference) => void;
  className?: string;
}) {
  return (
    <ToggleGroup
      type="single"
      aria-label="界面主题"
      value={value}
      onValueChange={(next) => {
        if (next) onChange(next as ThemePreference);
      }}
      className={cn("grid grid-cols-3 gap-0.5 rounded-lg bg-sidebar-inset p-0.5", className)}
    >
      {OPTIONS.map(({ value: option, label, title, icon: Icon }) => (
        <Tip key={option} content={title}>
          <ToggleGroupItem
            value={option}
            aria-label={title}
            className="flex h-6 items-center justify-center gap-1 rounded px-0 py-0 text-2xs"
          >
            <Icon className="size-3" strokeWidth={1.8} />
            {label}
          </ToggleGroupItem>
        </Tip>
      ))}
    </ToggleGroup>
  );
}
