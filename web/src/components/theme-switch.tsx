/**
 * 主题切换（基于 Base UI RadioGroup）：浅色 / 深色 / 跟随系统三段必选单选，支持方向键漫游焦点。
 */
import { Monitor, Moon, Sun, type LucideIcon } from "lucide-react";

import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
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
    <RadioGroup
      aria-label="界面主题"
      value={value}
      onValueChange={(next) => {
        if (next && next !== value) onChange(next as ThemePreference);
      }}
      className={cn("grid grid-cols-3 gap-0.5 rounded-lg bg-sidebar-inset p-0.5", className)}
    >
      {OPTIONS.map(({ value: option, label, title, icon: Icon }) => (
        <Tip key={option} content={title}>
          <RadioGroupItem
            value={option}
            aria-label={title}
            className="inline-flex h-6 items-center justify-center gap-1 rounded-md px-0 py-0 text-2xs text-muted-foreground transition-[color,background-color,box-shadow] duration-150 hover:text-foreground data-checked:bg-card data-checked:font-medium data-checked:text-foreground data-checked:shadow-control"
          >
            <Icon className="size-3" strokeWidth={1.8} />
            {label}
          </RadioGroupItem>
        </Tip>
      ))}
    </RadioGroup>
  );
}
