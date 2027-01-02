import type { ComponentProps } from "react";

import { cn } from "@/shared/lib/utils";

export function Label({ className, ...props }: ComponentProps<"label">) {
  return (
    <label
      className={cn(
        "text-2xs font-medium text-muted-foreground select-none peer-disabled:cursor-not-allowed peer-disabled:opacity-45 peer-data-disabled:cursor-not-allowed peer-data-disabled:opacity-45",
        className,
      )}
      {...props}
    />
  );
}
