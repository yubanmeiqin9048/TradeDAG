import type { InputHTMLAttributes } from "react";

import { cn } from "@/lib/utils";

export function Input({ className, ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className={cn(
        "h-8 w-full min-w-0 rounded-md border border-input bg-inset px-2.5 text-xs text-foreground placeholder:text-faint transition-colors focus-visible:border-primary focus-visible:outline-none disabled:opacity-45",
        className,
      )}
      {...props}
    />
  );
}
