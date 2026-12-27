import type { ComponentProps, ReactNode } from "react";

import { cn } from "@/shared/lib/utils";

export function Card({ className, ...props }: ComponentProps<"section">) {
  return <section className={cn("rounded-xl border border-border-soft bg-card shadow-surface", className)} {...props} />;
}

export function CardHeader({
  title,
  hint,
  aside,
  className,
}: {
  title: ReactNode;
  hint?: ReactNode;
  aside?: ReactNode;
  className?: string;
}) {
  return (
    <header className={cn("flex min-h-11 flex-none flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-border-soft px-4 py-2", className)}>
      <div className="min-w-[min(100%,120px)] flex-1">
        <h2 className="flex flex-wrap items-center gap-2 text-[13px] font-semibold tracking-[-0.01em] text-foreground">{title}</h2>
        {hint && <span className="mt-0.5 block truncate text-2xs text-faint">{hint}</span>}
      </div>
      {aside && <div className="max-w-full flex-none text-2xs text-faint">{aside}</div>}
    </header>
  );
}
