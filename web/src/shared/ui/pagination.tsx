/**
 * 统一分页控制原语与状态 Hook：
 * - 使用 Base UI Select / Input / Button 与语义 CSS 令牌，对齐 DESIGN.md 规范。
 * - 支持 default / compact 双密度、每页条数切换、页码直跳、总行数缩减自动回钳。
 */
import { type KeyboardEvent, type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/button";
import { Input } from "@/shared/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";

export const DEFAULT_PAGE_SIZE_OPTIONS = [20, 50, 100] as const;

export function clampPage(page: number, total: number, pageSize: number): number {
  const safeTotal = Number.isFinite(total) ? Math.max(0, total) : 0;
  const safePageSize = Number.isFinite(pageSize) ? Math.max(1, pageSize) : 1;
  const totalPages = Math.max(1, Math.ceil(safeTotal / safePageSize));
  if (!Number.isFinite(page)) return 1;
  const intPage = Math.trunc(page);
  if (intPage < 1) return 1;
  if (intPage > totalPages) return totalPages;
  return intPage;
}

export function paginateItems<T>(items: readonly T[], page: number, pageSize: number): T[] {
  const safePageSize = Number.isFinite(pageSize) ? Math.max(1, Math.trunc(pageSize)) : 1;
  const safePage = clampPage(page, items.length, safePageSize);
  const start = (safePage - 1) * safePageSize;
  return items.slice(start, start + safePageSize);
}

export interface UsePaginationOptions {
  initialPage?: number;
  initialPageSize?: number;
  resetDeps?: readonly unknown[];
  scopeKey?: string;
}

export interface UsePaginationResult {
  page: number;
  pageSize: number;
  offset: number;
  setPage: (next: number) => void;
  setPageSize: (next: number) => void;
  resetPage: () => void;
}

function normalizePositiveInt(value: number | undefined, fallback: number): number {
  if (value === undefined || !Number.isFinite(value)) return fallback;
  const intValue = Math.trunc(value);
  return intValue >= 1 ? intValue : fallback;
}

function areDepsEqual(
  prev: readonly unknown[] | undefined,
  next: readonly unknown[] | undefined,
): boolean {
  if (prev === next) return true;
  if (!prev || !next || prev.length !== next.length) return false;
  for (let i = 0; i < prev.length; i += 1) {
    if (!Object.is(prev[i], next[i])) return false;
  }
  return true;
}

export function usePagination(options?: UsePaginationOptions): UsePaginationResult {
  const scope = options?.scopeKey ?? "";
  const resetDeps = options?.resetDeps;
  const [pageSize, setPageSizeState] = useState<number>(() =>
    normalizePositiveInt(options?.initialPageSize, 50),
  );
  const [pageState, setPageState] = useState<{ scope: string; page: number }>({
    scope,
    page: normalizePositiveInt(options?.initialPage, 1),
  });

  // scopeKey 切换时在当次渲染同步回到第 1 页，避免携带旧 offset 触发无效请求闪烁。
  const page = pageState.scope === scope ? pageState.page : 1;
  const offset = (page - 1) * pageSize;

  const prevDepsRef = useRef<readonly unknown[] | undefined>(resetDeps);
  useEffect(() => {
    const prevDeps = prevDepsRef.current;
    prevDepsRef.current = resetDeps;
    const depsChanged = !areDepsEqual(prevDeps, resetDeps);
    setPageState((curr) => {
      if (depsChanged || curr.scope !== scope) {
        return curr.scope === scope && curr.page === 1 ? curr : { scope, page: 1 };
      }
      return curr;
    });
  }, [scope, resetDeps]);

  const setPage = useCallback(
    (next: number) => {
      if (!Number.isFinite(next)) return;
      const nextPage = Math.max(1, Math.trunc(next));
      setPageState((curr) =>
        curr.scope === scope && curr.page === nextPage ? curr : { scope, page: nextPage },
      );
    },
    [scope],
  );

  const setPageSize = useCallback(
    (next: number) => {
      if (!Number.isFinite(next)) return;
      const nextSize = Math.trunc(next);
      if (nextSize < 1) return;
      setPageSizeState((curr) => (curr === nextSize ? curr : nextSize));
      setPageState((curr) =>
        curr.scope === scope && curr.page === 1 ? curr : { scope, page: 1 },
      );
    },
    [scope],
  );

  const resetPage = useCallback(() => {
    setPageState((curr) =>
      curr.scope === scope && curr.page === 1 ? curr : { scope, page: 1 },
    );
  }, [scope]);

  return {
    page,
    pageSize,
    offset,
    setPage,
    setPageSize,
    resetPage,
  };
}

export interface PaginationBarProps {
  /** 1-based 当前页码。 */
  page: number;
  pageSize: number;
  total: number;
  itemCount?: number;
  onPageChange: (page: number) => void;
  onPageSizeChange?: (pageSize: number) => void;
  pageSizeOptions?: readonly number[];
  unitLabel?: string;
  density?: "default" | "compact";
  leadingExtra?: ReactNode;
  disabled?: boolean;
  className?: string;
}

export function PaginationBar({
  page,
  pageSize,
  total,
  itemCount,
  onPageChange,
  onPageSizeChange,
  pageSizeOptions = DEFAULT_PAGE_SIZE_OPTIONS,
  unitLabel = "条",
  density = "default",
  leadingExtra,
  disabled = false,
  className,
}: PaginationBarProps) {
  const safeTotal = Number.isFinite(total) ? Math.max(0, total) : 0;
  const safePageSize = Number.isFinite(pageSize) ? Math.max(1, Math.trunc(pageSize)) : 1;
  const totalPages = Math.max(1, Math.ceil(safeTotal / safePageSize));
  const safePage = clampPage(page, safeTotal, safePageSize);
  const isCompact = density === "compact";

  const shouldClamp = (safeTotal > 0 && page > totalPages) || (safeTotal === 0 && page > 1);
  useEffect(() => {
    if (shouldClamp) {
      onPageChange(safePage);
    }
  }, [shouldClamp, onPageChange, safePage]);

  const [draft, setDraft] = useState(() => String(safePage));
  useEffect(() => {
    setDraft(String(safePage));
  }, [safePage]);

  const sizeOptions = useMemo(() => {
    const merged = new Set<number>();
    for (const raw of pageSizeOptions) {
      if (Number.isFinite(raw)) {
        const value = Math.trunc(raw);
        if (value >= 1) merged.add(value);
      }
    }
    merged.add(safePageSize);
    return [...merged].sort((a, b) => a - b);
  }, [pageSizeOptions, safePageSize]);

  const sizeItems = useMemo(
    () =>
      sizeOptions.map((sz) => ({
        value: String(sz),
        label: `${sz} ${unitLabel}/页`,
      })),
    [sizeOptions, unitLabel],
  );

  if (safeTotal === 0 && page <= 1 && !leadingExtra) {
    return null;
  }

  const start = safeTotal > 0 ? (safePage - 1) * safePageSize + 1 : 0;
  const end =
    safeTotal > 0
      ? itemCount != null
        ? Math.min(safeTotal, (safePage - 1) * safePageSize + Math.max(0, itemCount))
        : Math.min(safeTotal, safePage * safePageSize)
      : 0;

  const commitJump = () => {
    const trimmed = draft.trim();
    if (!/^-?\d+$/.test(trimmed)) {
      setDraft(String(safePage));
      return;
    }
    const parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) {
      setDraft(String(safePage));
      return;
    }
    const clamped = clampPage(parsed, safeTotal, safePageSize);
    if (clamped !== safePage) {
      onPageChange(clamped);
    }
    setDraft(String(safePage));
  };

  const handleJumpKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter" && !event.nativeEvent.isComposing) {
      commitJump();
    }
  };

  return (
    <div
      className={cn(
        "flex flex-wrap items-center justify-between border-t border-border-soft bg-overlay/[.018] text-2xs text-faint",
        isCompact ? "gap-1.5 px-2.5 py-1.5" : "gap-2 px-4 py-2.5 sm:px-5",
        className,
      )}
    >
      <div className={cn("flex min-w-0 flex-wrap items-center", isCompact ? "gap-2" : "gap-3")}>
        <span className="whitespace-nowrap font-mono tabular-nums">
          {safeTotal > 0 ? (
            <>
              第 <b className="font-medium text-body">{start}</b>–
              <b className="font-medium text-body">{end}</b> {unitLabel}，共{" "}
              <b className="font-medium text-body">{safeTotal}</b> {unitLabel}
            </>
          ) : (
            <>
              共 <b className="font-medium text-body">0</b> {unitLabel}
            </>
          )}
        </span>

        {leadingExtra}

        {onPageSizeChange && (
          <div className="inline-flex items-center gap-1 whitespace-nowrap">
            <span>每页</span>
            <Select
              items={sizeItems}
              value={String(safePageSize)}
              disabled={disabled}
              onValueChange={(next) => {
                const picked = Number(next);
                if (Number.isFinite(picked) && Math.trunc(picked) >= 1) {
                  onPageSizeChange(Math.trunc(picked));
                }
              }}
            >
              <SelectTrigger
                size="sm"
                aria-label="每页条数"
                className={cn(
                  "w-auto shrink-0 font-mono tabular-nums",
                  isCompact ? "h-6 px-1.5 text-2xs" : "min-w-[5.5rem]",
                )}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent align="start">
                {sizeItems.map((item) => (
                  <SelectItem key={item.value} value={item.value} className="font-mono tabular-nums">
                    {item.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}
      </div>

      <div className={cn("flex flex-wrap items-center", isCompact ? "gap-1.5" : "gap-2")}>
        <Button
          type="button"
          size="sm"
          variant="secondary"
          disabled={disabled || safePage <= 1}
          onClick={() => onPageChange(safePage - 1)}
          className={cn(isCompact && "h-6 px-2")}
        >
          上一页
        </Button>

        <div className="inline-flex items-center gap-1 whitespace-nowrap">
          <span>第</span>
          <Input
            type="text"
            inputMode="numeric"
            aria-label="跳转页码"
            value={draft}
            disabled={disabled || totalPages <= 1}
            onChange={(event) => setDraft(event.currentTarget.value)}
            onKeyDown={handleJumpKeyDown}
            onBlur={commitJump}
            className={cn(
              "px-1.5 text-center font-mono tabular-nums",
              isCompact ? "h-6 w-10 text-2xs" : "h-7 w-11",
            )}
          />
          <span className="font-mono tabular-nums">/ {totalPages} 页</span>
        </div>

        <Button
          type="button"
          size="sm"
          variant="secondary"
          disabled={disabled || safePage >= totalPages}
          onClick={() => onPageChange(safePage + 1)}
          className={cn(isCompact && "h-6 px-2")}
        >
          下一页
        </Button>
      </div>
    </div>
  );
}
