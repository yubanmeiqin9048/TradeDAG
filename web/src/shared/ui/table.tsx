/**
 * 统一数据表格原语：全站共享同一套表头高度（32px）、吸顶发丝底线、行高（36px）、横向滚动容器与悬停微底反馈。
 */
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import type { ComponentProps } from "react";

import { cn, cnState } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/button";

export type SortOrder = "asc" | "desc";

export function nextSortState<K extends string>(
  current: { sort: K; order: SortOrder },
  column: K,
  defaultOrder: SortOrder = "desc",
): { sort: K; order: SortOrder } {
  if (current.sort === column) {
    return { sort: column, order: current.order === "desc" ? "asc" : "desc" };
  }
  return { sort: column, order: defaultOrder };
}

export function compareNullable<T>(
  a: T | null | undefined,
  b: T | null | undefined,
  compare: (x: T, y: T) => number,
  order: SortOrder,
): number {
  const aNull = a == null;
  const bNull = b == null;
  if (aNull && bNull) return 0;
  if (aNull) return 1;
  if (bNull) return -1;
  const result = compare(a, b);
  if (result === 0) return 0;
  return order === "asc" ? result : -result;
}

export function DataTable({
  className,
  containerClassName,
  ...props
}: ComponentProps<"table"> & { containerClassName?: string }) {
  return (
    <div className={cn("w-full overflow-x-auto", containerClassName)}>
      <table className={cn("w-full border-collapse text-xs", className)} {...props} />
    </div>
  );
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
          ? "sticky top-0 z-10 bg-table-head shadow-[inset_0_-1px_0_var(--border-soft)]"
          : "border-b border-border-soft bg-table-head",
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
        "h-8 bg-table-head px-3.5 text-2xs font-medium whitespace-nowrap text-faint first:pl-5 last:pr-5",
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

export function SortableHead({
  active,
  order,
  onSort,
  numeric = false,
  className,
  children,
  ...props
}: Omit<ComponentProps<"th">, "onClick"> & {
  active: boolean;
  order: SortOrder;
  onSort: () => void;
  numeric?: boolean;
}) {
  return (
    <DataTableHead
      numeric={numeric}
      aria-sort={active ? (order === "asc" ? "ascending" : "descending") : "none"}
      className={className}
      {...props}
    >
      <button
        type="button"
        onClick={onSort}
        className={cn(
          "group inline-flex cursor-pointer items-center gap-1 rounded-sm font-medium transition-colors hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none",
          numeric && "ml-auto flex-row-reverse",
          active ? "text-foreground" : "text-faint",
        )}
      >
        <span>{children}</span>
        {active ? (
          order === "asc" ? (
            <ArrowUp aria-hidden className="size-3 shrink-0" />
          ) : (
            <ArrowDown aria-hidden className="size-3 shrink-0" />
          )
        ) : (
          <ArrowUpDown aria-hidden className="size-3 shrink-0 opacity-50 group-hover:opacity-100" />
        )}
      </button>
    </DataTableHead>
  );
}

export function SortOrderToggle({
  order,
  onChange,
  ascLabel = "升序",
  descLabel = "降序",
  size = "sm",
  className,
  ...props
}: Omit<ComponentProps<typeof Button>, "size" | "onChange" | "children"> & {
  order: SortOrder;
  onChange: (next: SortOrder) => void;
  ascLabel?: string;
  descLabel?: string;
  size?: "xs" | "sm";
}) {
  const currentLabel = order === "asc" ? ascLabel : descLabel;
  const nextOrder: SortOrder = order === "asc" ? "desc" : "asc";
  const nextLabel = nextOrder === "asc" ? ascLabel : descLabel;
  return (
    <Button
      type="button"
      variant="secondary"
      size="sm"
      aria-label={`当前${currentLabel}，点击切换为${nextLabel}`}
      {...props}
      onClick={() => onChange(nextOrder)}
      className={cnState(
        className,
        "gap-1 px-2 text-2xs [&_svg]:size-3",
        size === "xs" ? "h-6" : "h-7",
      )}
    >
      {order === "asc" ? (
        <ArrowUp aria-hidden className="size-3 shrink-0" />
      ) : (
        <ArrowDown aria-hidden className="size-3 shrink-0" />
      )}
      <span>{currentLabel}</span>
    </Button>
  );
}
