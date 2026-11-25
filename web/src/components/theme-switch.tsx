/**
 * 主题切换：浅色 / 深色 / 跟随系统三段按钮，当前项以 aria-pressed 标明。
 */
import { Monitor, Moon, Sun, type LucideIcon } from "lucide-react";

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
    <div role="group" aria-label="界面主题" className={cn("grid grid-cols-3 gap-0.5 rounded-md border bg-inset p-0.5", className)}>
      {OPTIONS.map(({ value: option, label, title, icon: Icon }) => {
        const on = option === value;
        return (
          <button
            key={option}
            type="button"
            title={title}
            aria-label={title}
            aria-pressed={on}
            onClick={() => onChange(option)}
            className={cn(
              "flex h-6 items-center justify-center gap-1 rounded text-2xs text-muted-foreground transition-colors hover:text-foreground",
              on && "bg-card font-medium text-foreground shadow-sm shadow-black/15",
            )}
          >
            <Icon className="size-3" strokeWidth={1.8} />
            {label}
          </button>
        );
      })}
    </div>
  );
}
