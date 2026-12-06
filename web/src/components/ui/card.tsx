import type { HTMLAttributes, ReactNode } from "react";

import { cn } from "@/lib/utils";

export function Card({ className, ...props }: HTMLAttributes<HTMLElement>) {
  return <section className={cn("rounded-lg border bg-card", className)} {...props} />;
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
    <header className={cn("flex h-12 flex-none items-center justify-between gap-3 border-b px-4", className)}>
      <div className="min-w-0">
        <h2 className="flex items-center gap-2 text-[12.5px] font-semibold">{title}</h2>
        {hint && <span className="block truncate text-2xs text-faint">{hint}</span>}
      </div>
      {aside && <div className="flex-none text-2xs text-faint">{aside}</div>}
    </header>
  );
}
