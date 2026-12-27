/**
 * 统一数据表格原语：全站共享同一套表头高度（32px）、吸顶发丝底线、行高（36px）与悬停微底反馈。
 */
import type { ComponentProps } from "react";

import { cn } from "@/shared/lib/utils";

export function DataTable({ className, ...props }: ComponentProps<"table">) {
  return <table className={cn("w-full border-collapse text-xs", className)} {...props} />;
}

export function DataTableHeader({
  sticky = true,
  className,
  ...props
}: ComponentProps<"thead"> & { sticky?: boolean }) {
  return (
    <thead
      className={cn(
        sticky
          ? "sticky top-0 z-10 bg-card shadow-[inset_0_-1px_0_var(--border-soft)]"
          : "border-b border-border-soft bg-card",
        className,
      )}
      {...props}
    />
  );
}

export function DataTableBody({ className, ...props }: ComponentProps<"tbody">) {
  return <tbody className={cn("divide-y divide-border-soft", className)} {...props} />;
}

export function DataTableRow({
  interactive = true,
  className,
  ...props
}: ComponentProps<"tr"> & { interactive?: boolean }) {
  return (
    <tr
      className={cn(interactive && "transition-colors hover:bg-overlay/[.02]", className)}
      {...props}
    />
  );
}

export function DataTableHead({
  numeric = false,
  className,
  ...props
}: ComponentProps<"th"> & { numeric?: boolean }) {
  return (
    <th
      className={cn(
        "h-8 bg-overlay/[.018] px-3.5 text-2xs font-medium whitespace-nowrap text-faint first:pl-5 last:pr-5",
        numeric ? "text-right" : "text-left",
        className,
      )}
      {...props}
    />
  );
}

export function DataTableCell({
  numeric = false,
  className,
  ...props
}: ComponentProps<"td"> & { numeric?: boolean }) {
  return (
    <td
      className={cn(
        "h-9 px-3.5 whitespace-nowrap first:pl-5 last:pr-5",
        numeric ? "text-right font-mono" : "text-left",
        className,
      )}
      {...props}
    />
  );
}
