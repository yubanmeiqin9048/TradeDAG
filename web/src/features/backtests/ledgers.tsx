import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Receipt, Search, X } from "lucide-react";
import { Fragment, useEffect, useMemo, useState } from "react";

import {
  backtestDividendsQueryOptions,
  backtestFillsQueryOptions,
  backtestOrdersQueryOptions,
  backtestPositionsQueryOptions,
} from "@/shared/api/queries";
import type { BacktestOrderRecord, BacktestReportDetail } from "@/shared/api/resources";
import { SecurityLabel } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card } from "@/shared/ui/card";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/popover";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Skeleton } from "@/shared/ui/skeleton";
import {
  DataTable,
  DataTableBody,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
  SortableHead,
  type SortOrder,
} from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { pnlToneClass, replayOrderStatusLabel } from "@/shared/lib/backtest-trace";
import { signedYuan } from "@/shared/lib/decimal";
import {
  beijingTime,
  formatPrice,
  roundDecimal,
  shares,
  signedRatioPercent,
  unsignedRatioPercent,
  yuan,
} from "@/shared/lib/format";
import type { BacktestOrderStatusFilter } from "@/shared/lib/search";
import { isEtfSecurity } from "@/features/workflow-editor/lib/graph";
import { cn } from "@/shared/lib/utils";
import { SidePill } from "@/features/trading-desk/plans/helpers";

export type CoreBacktestLedgerTab = "orders" | "fills" | "dividends" | "positions";

export interface LedgerFilter {
  start_date?: string;
  end_date?: string;
  symbol?: string;
  side?: BacktestOrderRecord["side"];
  status?: BacktestOrderStatusFilter;
}

export interface BacktestLedgersCardProps {
  detail: BacktestReportDetail;
  activeTab: CoreBacktestLedgerTab;
  activeUnitId?: string;
  selectedDate?: string | null;
  filter?: LedgerFilter;
  onFilterChange?: (next: LedgerFilter | undefined) => void;
  onOpenRun?: (id: string) => void;
  onClearDateFilter?: () => void;
}

const LEDGER_TITLES: Record<CoreBacktestLedgerTab, string> = {
  orders: "委托明细",
  fills: "成交明细",
  dividends: "除权派息",
  positions: "每日持仓",
};

const ORDER_STATUS_ITEMS: Record<string, string> = {
  __all__: "全部状态",
  filled: "全部成交",
  remainder_cancelled: "余量已撤",
  rejected: "已拒绝",
  not_sent: "未发送",
  open: "挂单中",
};

function OrderImpediments({ record }: { record: BacktestOrderRecord }) {
  const remaining = record.shares - record.order.filled_shares;
  if (!record.impediments) {
    return <span className="text-faint">{remaining > 0 ? "缺乏证据" : "—"}</span>;
  }
  const { first, last, count } = record.impediments;
  const events = count === 1 ? { "首次 / 末次": first } : { 首次: first, 末次: last };
  return (
    <Popover>
      <PopoverTrigger className="inline-flex cursor-pointer items-center gap-1 text-primary hover:underline">
        {last.reason} ×{count}
        <ChevronDown aria-hidden className="size-3" />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[min(320px,calc(100vw-1rem))] space-y-2 p-3 text-xs">
        <div className="flex justify-between gap-2 font-medium">
          <span>撮合受阻 {count} 次</span>
          <span className="text-muted-foreground">未成交 {shares(remaining)} 股/份</span>
        </div>
        {Object.entries(events).map(([label, event]) => (
          <div key={label} className="space-y-1 border-t border-border-soft pt-2">
            <div className="flex items-baseline gap-2">
              <span className="text-muted-foreground">{label}</span>
              <span className="font-mono tabular-nums">{beijingTime(event.at)}</span>
              <span>{event.reason}</span>
            </div>
            <p className="break-words text-2xs text-muted-foreground">{event.detail}</p>
          </div>
        ))}
      </PopoverContent>
    </Popover>
  );
}

export function BacktestLedgersCard({
  detail,
  activeTab,
  activeUnitId,
  selectedDate,
  filter,
  onFilterChange,
  onOpenRun,
  onClearDateFilter,
}: BacktestLedgersCardProps) {
  const reportId = detail.summary.report_id;
  const [order, setOrder] = useState<SortOrder>("asc");
  const [symbolInput, setSymbolInput] = useState(filter?.symbol ?? "");
  const [expandedFillId, setExpandedFillId] = useState<string | null>(null);

  useEffect(() => {
    setSymbolInput(filter?.symbol ?? "");
  }, [filter?.symbol]);

  useEffect(() => {
    const trimmed = symbolInput.trim();
    const current = (filter?.symbol ?? "").trim();
    if (trimmed === current) return;
    const timer = window.setTimeout(() => {
      const next: LedgerFilter = { ...filter, symbol: trimmed || undefined };
      const hasAny = Boolean(
        next.start_date || next.end_date || next.symbol || next.side || next.status,
      );
      onFilterChange?.(hasAny ? next : undefined);
    }, 200);
    return () => window.clearTimeout(timer);
  }, [symbolInput, filter, onFilterChange]);

  const pagination = usePagination({
    initialPageSize: 50,
    scopeKey: JSON.stringify([
      reportId,
      activeTab,
      activeUnitId ?? "",
      selectedDate ?? "",
      filter?.start_date ?? "",
      filter?.end_date ?? "",
      filter?.symbol ?? "",
      filter?.side ?? "",
      filter?.status ?? "",
      order,
    ]),
  });
  const toggleOrder = () => setOrder((prev) => (prev === "asc" ? "desc" : "asc"));

  const unitNameById = useMemo(
    () => new Map(detail.locked_config.units.map((u) => [u.unit_id, u.name])),
    [detail.locked_config.units],
  );
  const wfNameById = useMemo(
    () => new Map(detail.locked_config.workflows.map((w) => [w.workflow_id, w.workflow_name])),
    [detail.locked_config.workflows],
  );

  const baseParams = useMemo(
    () => ({
      ...(activeUnitId ? { unit_id: activeUnitId } : {}),
      ...(filter?.start_date ? { start_date: filter.start_date } : {}),
      ...(filter?.end_date ? { end_date: filter.end_date } : {}),
      ...(filter?.symbol ? { symbol: filter.symbol } : {}),
      ...(selectedDate ? { trading_date: selectedDate } : {}),
      order,
      offset: pagination.offset,
      limit: pagination.pageSize,
    }),
    [
      activeUnitId,
      filter?.start_date,
      filter?.end_date,
      filter?.symbol,
      order,
      pagination.offset,
      pagination.pageSize,
      selectedDate,
    ],
  );

  const ordersParams = useMemo(
    () => ({
      ...baseParams,
      ...(filter?.side ? { side: filter.side } : {}),
      ...(filter?.status ? { termination: filter.status } : {}),
    }),
    [baseParams, filter?.side, filter?.status],
  );

  const fillsParams = useMemo(
    () => ({
      ...baseParams,
      ...(filter?.side ? { side: filter.side } : {}),
    }),
    [baseParams, filter?.side],
  );

  const ordersQuery = useQuery({
    ...backtestOrdersQueryOptions(reportId, ordersParams, {
      enabled: activeTab === "orders",
    }),
    placeholderData: keepPreviousData,
  });
  const fillsQuery = useQuery({
    ...backtestFillsQueryOptions(reportId, fillsParams, {
      enabled: activeTab === "fills",
    }),
    placeholderData: keepPreviousData,
  });
  const dividendsQuery = useQuery({
    ...backtestDividendsQueryOptions(reportId, baseParams, {
      enabled: activeTab === "dividends",
    }),
    placeholderData: keepPreviousData,
  });
  const positionsQuery = useQuery({
    ...backtestPositionsQueryOptions(reportId, baseParams, {
      enabled: activeTab === "positions",
    }),
    placeholderData: keepPreviousData,
  });

  const activeUnitLabel = activeUnitId ? unitNameById.get(activeUnitId) ?? activeUnitId : null;
  const hasActiveFilter = Boolean(
    selectedDate ||
      filter?.start_date ||
      filter?.end_date ||
      filter?.symbol ||
      filter?.side ||
      filter?.status,
  );
  const showSideFilter = activeTab === "orders" || activeTab === "fills";
  const showStatusFilter = activeTab === "orders";

  const updateFilter = (patch: Partial<LedgerFilter>) => {
    const next: LedgerFilter = { ...filter, ...patch };
    const hasAny = Boolean(
      next.start_date || next.end_date || next.symbol || next.side || next.status,
    );
    onFilterChange?.(hasAny ? next : undefined);
  };

  const handleClearAllFilters = () => {
    setSymbolInput("");
    onClearDateFilter?.();
    onFilterChange?.(undefined);
  };

  const activePageData =
    activeTab === "orders"
      ? ordersQuery.data
      : activeTab === "fills"
        ? fillsQuery.data
        : activeTab === "dividends"
          ? dividendsQuery.data
          : positionsQuery.data;

  return (
    <section
      aria-label="回测交易账本明细"
      className="flex min-h-0 flex-1 flex-col overflow-hidden p-3.5 sm:p-4"
    >
      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/35 px-4 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-[13px] font-semibold text-foreground">
              {LEDGER_TITLES[activeTab]}
            </h2>

            <div className="relative flex items-center">
              <Search aria-hidden className="pointer-events-none absolute left-2.5 size-3.5 text-faint" />
              <Input
                aria-label="按证券代码或名称筛选账本"
                value={symbolInput}
                onChange={(e) => setSymbolInput(e.target.value)}
                placeholder="代码或简称，如 600519"
                className="h-7 w-44 pl-8 pr-6 font-mono text-xs sm:w-52"
              />
              {symbolInput && (
                <button
                  type="button"
                  aria-label="清空证券筛选"
                  onClick={() => {
                    setSymbolInput("");
                    updateFilter({ symbol: undefined });
                  }}
                  className="absolute right-1.5 grid size-4 cursor-pointer place-items-center rounded text-faint hover:text-foreground"
                >
                  <X className="size-3" />
                </button>
              )}
            </div>

            {showSideFilter && (
              <ToggleGroup
                value={[filter?.side ?? "all"]}
                onValueChange={(vals) => {
                  const next = vals[0];
                  if (!next) return;
                  updateFilter({
                    side: next === "all" ? undefined : (next as BacktestOrderRecord["side"]),
                  });
                }}
                aria-label="按买卖方向筛选"
              >
                <ToggleGroupItem value="all" className="h-[22px] px-2.5 text-2xs">
                  全部方向
                </ToggleGroupItem>
                <ToggleGroupItem value="buy" className="h-[22px] px-2.5 text-2xs">
                  买入
                </ToggleGroupItem>
                <ToggleGroupItem value="sell" className="h-[22px] px-2.5 text-2xs">
                  卖出
                </ToggleGroupItem>
              </ToggleGroup>
            )}

            {showStatusFilter && (
              <div className="w-auto max-w-36">
                <Select
                  items={ORDER_STATUS_ITEMS}
                  value={filter?.status ?? "__all__"}
                  onValueChange={(next) => {
                    if (!next) return;
                    updateFilter({
                      status: next === "__all__" ? undefined : (next as BacktestOrderStatusFilter),
                    });
                  }}
                >
                  <SelectTrigger size="sm" aria-label="按委托终结状态筛选" className="h-7 text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.entries(ORDER_STATUS_ITEMS).map(([val, label]) => (
                      <SelectItem key={val} value={val}>
                        {label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5 text-2xs">
            {activeUnitLabel && <Badge tone="ok">单元：{activeUnitLabel}</Badge>}
            {(selectedDate || filter?.start_date || filter?.end_date || filter?.symbol) && (
              <span className="inline-flex h-6 items-center gap-1 rounded-md border border-border-soft bg-card px-2 font-mono text-foreground tabular-nums">
                <span>
                  {selectedDate
                    ? `交易日 ${selectedDate}`
                    : [
                        filter?.symbol,
                        filter?.start_date && filter?.end_date
                          ? `${filter.start_date} 至 ${filter.end_date}`
                          : filter?.start_date || filter?.end_date,
                      ]
                        .filter(Boolean)
                        .join(" ")}
                </span>
                <button
                  type="button"
                  aria-label={filter ? "清除区间和证券筛选" : "清除交易日筛选"}
                  onClick={handleClearAllFilters}
                  className="grid size-4 cursor-pointer place-items-center rounded text-faint hover:text-foreground"
                >
                  <X className="size-3" />
                </button>
              </span>
            )}
            {hasActiveFilter && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-7 gap-1 px-2 text-2xs text-muted-foreground"
                onClick={handleClearAllFilters}
              >
                <X className="size-3" />
                重置筛选
              </Button>
            )}
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-auto">
          {activeTab === "orders" && (
            <>
              {ordersQuery.error && (
                <div className="p-4">
                  <ErrorBanner error={ordersQuery.error} />
                </div>
              )}
              {ordersQuery.isPending && !ordersQuery.data ? (
                <div className="space-y-2 p-4">
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-full" />
                </div>
              ) : (ordersQuery.data?.items.length ?? 0) === 0 ? (
                <EmptyState
                  compact
                  icon={Receipt}
                  title="当前筛选下无回测委托记录"
                  description="工作流产生交易计划并提交委托后，将在此记录委托限价、数量与终结状态"
                />
              ) : (
                <DataTable>
                  <DataTableHeader>
                    <tr>
                      <SortableHead active order={order} onSort={toggleOrder} className="px-4">
                        提交时间
                      </SortableHead>
                      <DataTableHead className="px-3">工作流 / 单元</DataTableHead>
                      <DataTableHead className="px-3">标的</DataTableHead>
                      <DataTableHead className="px-3">方向</DataTableHead>
                      <DataTableHead numeric className="px-3">
                        限价
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        已成 / 委托
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        已成金额（元）
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        费用（元）
                      </DataTableHead>
                      <DataTableHead className="px-4">状态</DataTableHead>
                      <DataTableHead className="px-3">撮合受阻</DataTableHead>
                    </tr>
                  </DataTableHeader>
                  <DataTableBody>
                    {ordersQuery.data!.items.map((rec) => {
                      const statusLabel = replayOrderStatusLabel(rec.order);
                      return (
                        <DataTableRow key={rec.order_id}>
                          <td className="px-4 py-2 font-mono text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                            {rec.trading_date} {beijingTime(rec.submitted_at)}
                          </td>
                          <td className="px-3 py-2 text-xs whitespace-nowrap">
                            {onOpenRun ? (
                              <button
                                type="button"
                                className="cursor-pointer text-primary hover:underline"
                                onClick={() => onOpenRun(rec.run_id)}
                                title="追溯委托轮次"
                              >
                                {rec.workflow_name}
                                <span aria-hidden="true"> ↗</span>
                              </button>
                            ) : (
                              rec.workflow_name
                            )}
                            <span className="mx-1 text-faint">·</span>
                            <span className="text-muted-foreground">{rec.unit_name}</span>
                          </td>
                          <td className="px-3 py-2 text-xs whitespace-nowrap">
                            <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                              <SecurityLabel security={rec.security} />
                              {isEtfSecurity(rec.security) && <Badge tone="mute">ETF</Badge>}
                            </span>
                          </td>
                          <td className="px-3 py-2 whitespace-nowrap">
                            <SidePill side={rec.side} />
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-xs font-medium whitespace-nowrap text-foreground tabular-nums">
                            {formatPrice(rec.limit_price, rec.security)}
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-body tabular-nums">
                            {shares(rec.order.filled_shares)} / {shares(rec.shares)}
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-foreground tabular-nums">
                            {yuan(rec.order.filled_amount)}
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                            {yuan(rec.order.calculated_fee)}
                          </td>
                          <td className="px-4 py-2 whitespace-nowrap">
                            <Badge
                              tone={
                                rec.order.termination === "rejected"
                                  ? "fail"
                                  : rec.order.termination === "filled"
                                    ? "ok"
                                    : "mute"
                              }
                            >
                              {statusLabel}
                            </Badge>
                          </td>
                          <td className="px-3 py-2 text-xs whitespace-nowrap">
                            <OrderImpediments record={rec} />
                          </td>
                        </DataTableRow>
                      );
                    })}
                  </DataTableBody>
                </DataTable>
              )}
            </>
          )}

          {activeTab === "fills" && (
            <>
              {fillsQuery.error && (
                <div className="p-4">
                  <ErrorBanner error={fillsQuery.error} />
                </div>
              )}
              {fillsQuery.isPending && !fillsQuery.data ? (
                <div className="space-y-2 p-4">
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-full" />
                </div>
              ) : (fillsQuery.data?.items.length ?? 0) === 0 ? (
                <EmptyState
                  compact
                  icon={Receipt}
                  title="当前筛选下无回测成交记录"
                  description="委托满足历史竞价、分钟线或分笔成交条件后将在此逐笔入账"
                />
              ) : (
                <DataTable>
                  <DataTableHeader>
                    <tr>
                      <SortableHead active order={order} onSort={toggleOrder} className="px-4">
                        成交时间
                      </SortableHead>
                      <DataTableHead className="px-3">工作流 / 单元</DataTableHead>
                      <DataTableHead className="px-3">标的</DataTableHead>
                      <DataTableHead className="px-3">方向</DataTableHead>
                      <DataTableHead numeric className="px-3">
                        成交价
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        数量
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        金额（元）
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        费用（元）
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        移除成本 / 批次
                      </DataTableHead>
                      <DataTableHead numeric className="px-4">
                        已实现盈亏
                      </DataTableHead>
                    </tr>
                  </DataTableHeader>
                  <DataTableBody>
                    {fillsQuery.data!.items.map((fill) => {
                      const sec = fill.position.security;
                      const unitName = unitNameById.get(fill.position.unit_id) ?? fill.position.unit_id;
                      const wfName = wfNameById.get(fill.workflow_id) ?? fill.workflow_id;
                      const isSellExpanded = fill.side === "sell" && expandedFillId === fill.fill_id;
                      return (
                        <Fragment key={fill.fill_id}>
                          <DataTableRow>
                            <td className="px-4 py-2 font-mono text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                              {fill.trading_date}
                              {fill.filled_at ? ` ${beijingTime(fill.filled_at)}` : ""}
                            </td>
                            <td className="px-3 py-2 text-xs whitespace-nowrap">
                              {onOpenRun ? (
                                <button
                                  type="button"
                                  className="cursor-pointer text-primary hover:underline"
                                  onClick={() => onOpenRun(fill.run_id)}
                                  title="追溯成交来源轮次"
                                >
                                  {wfName}
                                  <span aria-hidden="true"> ↗</span>
                                </button>
                              ) : (
                                wfName
                              )}
                              <span className="mx-1 text-faint">·</span>
                              <span className="text-muted-foreground">{unitName}</span>
                              <div className="mt-0.5 text-2xs text-faint">{fill.main_node_id}</div>
                            </td>
                            <td className="px-3 py-2 text-xs whitespace-nowrap">
                              <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                                <SecurityLabel security={sec} />
                                {isEtfSecurity(sec) && <Badge tone="mute">ETF</Badge>}
                              </span>
                            </td>
                            <td className="px-3 py-2 whitespace-nowrap">
                              <SidePill side={fill.side} />
                            </td>
                            <td className="px-3 py-2 text-right font-mono text-xs font-medium whitespace-nowrap text-foreground tabular-nums">
                              {formatPrice(fill.price, sec)}
                            </td>
                            <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-body tabular-nums">
                              {shares(fill.shares)}
                            </td>
                            <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-foreground tabular-nums">
                              {yuan(fill.amount)}
                            </td>
                            <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                              {yuan(fill.fee)}
                            </td>
                            <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap tabular-nums">
                              {fill.side === "sell" ? (
                                <button
                                  type="button"
                                  aria-expanded={isSellExpanded}
                                  onClick={() =>
                                    setExpandedFillId(isSellExpanded ? null : fill.fill_id)
                                  }
                                  className="inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-primary transition-colors hover:bg-accent"
                                >
                                  {isSellExpanded ? (
                                    <ChevronDown className="size-3" />
                                  ) : (
                                    <ChevronRight className="size-3" />
                                  )}
                                  <span>
                                    {yuan(fill.cost_removed)} / {fill.matches.length} 批
                                  </span>
                                </button>
                              ) : (
                                <span className="text-faint">—</span>
                              )}
                            </td>
                            <td
                              className={cn(
                                "px-4 py-2 text-right font-mono text-xs font-medium whitespace-nowrap tabular-nums",
                                pnlToneClass(fill.realized_pnl),
                              )}
                            >
                              {fill.realized_pnl == null ? "—" : signedYuan(fill.realized_pnl)}
                            </td>
                          </DataTableRow>
                          {isSellExpanded && (
                            <tr className="bg-inset/50">
                              <td colSpan={10} className="px-5 py-2.5">
                                <div className="space-y-1.5">
                                  <div className="text-2xs font-medium text-muted-foreground">
                                    匹配的买入批次（共 {fill.matches.length} 批）
                                  </div>
                                  <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-3">
                                    {fill.matches.map((match, index) => (
                                      <div
                                        key={match.buy_fill_id ?? index}
                                        className="flex flex-col gap-1 rounded-lg border border-border-soft bg-card px-3 py-2 text-2xs"
                                      >
                                        <div className="flex items-center justify-between gap-2">
                                          {match.buy_run_id && match.buy_workflow_id ? (
                                            <button
                                              type="button"
                                              className="cursor-pointer font-medium text-primary hover:underline"
                                              onClick={() => onOpenRun?.(match.buy_run_id!)}
                                              title="追溯买入轮次"
                                            >
                                              {match.buy_date} ·{" "}
                                              {wfNameById.get(match.buy_workflow_id) ??
                                                match.buy_workflow_id}{" "}
                                              / {match.buy_node_id} ↗
                                            </button>
                                          ) : (
                                            <span className="font-medium text-foreground">
                                              {match.buy_date} · 买入来源未记录
                                            </span>
                                          )}
                                        </div>
                                        <div className="font-mono text-muted-foreground tabular-nums">
                                          {shares(match.shares)} 股 · 成本 {yuan(match.cost)} 元 · 持有{" "}
                                          {match.held_days} 个交易日
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                </div>
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      );
                    })}
                  </DataTableBody>
                </DataTable>
              )}
            </>
          )}

          {activeTab === "dividends" && (
            <>
              {dividendsQuery.error && (
                <div className="p-4">
                  <ErrorBanner error={dividendsQuery.error} />
                </div>
              )}
              {dividendsQuery.isPending && !dividendsQuery.data ? (
                <div className="space-y-2 p-4">
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-full" />
                </div>
              ) : (dividendsQuery.data?.items.length ?? 0) === 0 ? (
                <EmptyState
                  compact
                  icon={Receipt}
                  title="当前筛选下无除权派息记录"
                  description="隔夜持仓跨越除权除息日时，盘前自动结算税前现金分红与送转股份额"
                />
              ) : (
                <DataTable>
                  <DataTableHeader>
                    <tr>
                      <SortableHead active order={order} onSort={toggleOrder} className="px-4">
                        除权除息日
                      </SortableHead>
                      <DataTableHead className="px-3">单元</DataTableHead>
                      <DataTableHead className="px-3">标的</DataTableHead>
                      <DataTableHead numeric className="px-3">
                        登记持仓
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        每 10 股派现（元）
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        每 10 股送转
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        现金入账（元）
                      </DataTableHead>
                      <DataTableHead numeric className="px-4">
                        新增股数
                      </DataTableHead>
                    </tr>
                  </DataTableHeader>
                  <DataTableBody>
                    {dividendsQuery.data!.items.map((div) => {
                      const unitName = unitNameById.get(div.unit_id) ?? div.unit_id;
                      return (
                        <DataTableRow key={div.dividend_id}>
                          <td className="px-4 py-2 font-mono text-xs whitespace-nowrap text-foreground tabular-nums">
                            {div.ex_date}
                          </td>
                          <td className="px-3 py-2 text-xs whitespace-nowrap text-muted-foreground">
                            {unitName}
                          </td>
                          <td className="px-3 py-2 text-xs whitespace-nowrap">
                            <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                              <SecurityLabel security={div.security} />
                              {isEtfSecurity(div.security) && <Badge tone="mute">ETF</Badge>}
                            </span>
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-body tabular-nums">
                            {shares(div.base_shares)}
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-body tabular-nums">
                            {yuan(div.cash_dividend_per_10)}
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-body tabular-nums">
                            {roundDecimal(div.bonus_shares_per_10, 2)}
                          </td>
                          <td className="px-3 py-2 text-right font-mono text-xs font-medium whitespace-nowrap text-gain-fg tabular-nums">
                            {yuan(div.cash_payout)}
                          </td>
                          <td className="px-4 py-2 text-right font-mono text-xs whitespace-nowrap text-foreground tabular-nums">
                            {div.added_shares > 0 ? `+${shares(div.added_shares)}` : "0"}
                          </td>
                        </DataTableRow>
                      );
                    })}
                  </DataTableBody>
                </DataTable>
              )}
            </>
          )}

          {activeTab === "positions" && (
            <>
              {positionsQuery.error && (
                <div className="p-4">
                  <ErrorBanner error={positionsQuery.error} />
                </div>
              )}
              {positionsQuery.isPending && !positionsQuery.data ? (
                <div className="space-y-2 p-4">
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-full" />
                </div>
              ) : (positionsQuery.data?.items.length ?? 0) === 0 ? (
                <EmptyState
                  compact
                  icon={Receipt}
                  title="当前筛选下无每日持仓记录"
                  description="回测交易日收盘持有证券时，按日记录成本价、收盘价、浮盈与持有交易日数"
                />
              ) : (
                <DataTable>
                  <DataTableHeader>
                    <tr>
                      <SortableHead active order={order} onSort={toggleOrder} className="px-4">
                        交易日
                      </SortableHead>
                      <DataTableHead className="px-3">单元</DataTableHead>
                      <DataTableHead className="px-3">标的</DataTableHead>
                      <DataTableHead numeric className="px-3">
                        持仓 / 可卖
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        成本价
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        收盘价
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        市值（元）
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        浮盈（收益率）
                      </DataTableHead>
                      <DataTableHead numeric className="px-3">
                        仓位
                      </DataTableHead>
                      <DataTableHead numeric className="px-4">
                        持有天数
                      </DataTableHead>
                    </tr>
                  </DataTableHeader>
                  <DataTableBody>
                    {positionsQuery.data!.items.map((pos) => (
                      <DataTableRow
                        key={`${pos.trading_date}:${pos.unit_id}:${pos.security.market}.${pos.security.code}`}
                      >
                        <td className="px-4 py-2 font-mono text-xs whitespace-nowrap text-foreground tabular-nums">
                          {pos.trading_date}
                        </td>
                        <td className="px-3 py-2 text-xs whitespace-nowrap text-muted-foreground">
                          {pos.unit_name}
                        </td>
                        <td className="px-3 py-2 text-xs whitespace-nowrap">
                          <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                            <SecurityLabel security={pos.security} />
                            {isEtfSecurity(pos.security) && <Badge tone="mute">ETF</Badge>}
                          </span>
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-body tabular-nums">
                          {shares(pos.shares)} / {shares(pos.sellable_shares)}
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-body tabular-nums">
                          {formatPrice(pos.cost_price, pos.security)}
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-xs font-medium whitespace-nowrap text-foreground tabular-nums">
                          {formatPrice(pos.valuation_price, pos.security)}
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-foreground tabular-nums">
                          {yuan(pos.market_value)}
                        </td>
                        <td
                          className={cn(
                            "px-3 py-2 text-right font-mono text-xs whitespace-nowrap tabular-nums",
                            pnlToneClass(pos.unrealized_pnl, "text-muted-foreground"),
                          )}
                        >
                          {signedYuan(pos.unrealized_pnl)}（{signedRatioPercent(pos.return_rate)}）
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                          {unsignedRatioPercent(pos.weight, 2)}
                        </td>
                        <td className="px-4 py-2 text-right font-mono text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                          {pos.held_days} 日
                        </td>
                      </DataTableRow>
                    ))}
                  </DataTableBody>
                </DataTable>
              )}
            </>
          )}
        </div>

        {activePageData && (
          <PaginationBar
            className="flex-none"
            page={pagination.page}
            pageSize={pagination.pageSize}
            total={activePageData.total}
            itemCount={activePageData.items.length}
            onPageChange={pagination.setPage}
            onPageSizeChange={pagination.setPageSize}
            pageSizeOptions={[20, 50, 100]}
          />
        )}
      </Card>
    </section>
  );
}
