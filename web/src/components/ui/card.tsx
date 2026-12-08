import type { HTMLAttributes, ReactNode } from "react";

import { cn } from "@/lib/utils";

export function Card({ className, ...props }: HTMLAttributes<HTMLElement>) {
  return <section className={cn("rounded-xl border border-border bg-card shadow-surface", className)} {...props} />;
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
    <header className={cn("flex min-h-12 flex-none items-center justify-between gap-3 border-b border-border-soft px-4 py-2.5", className)}>
      <div className="min-w-0">
        <h2 className="flex items-center gap-2 text-[13px] font-semibold tracking-[-0.01em] text-foreground">{title}</h2>
        {hint && <span className="mt-0.5 block truncate text-2xs text-faint">{hint}</span>}
      </div>
      {aside && <div className="flex-none text-2xs text-faint">{aside}</div>}
    </header>
  );
}
