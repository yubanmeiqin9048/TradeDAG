import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Receipt, X } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";

import {
  backtestDividendsQueryOptions,
  backtestFillsQueryOptions,
  backtestOrdersQueryOptions,
  backtestPositionsQueryOptions,
} from "@/shared/api/queries";
import type { BacktestReportDetail } from "@/shared/api/resources";
import { SecurityLabel } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { ErrorBanner } from "@/shared/ui/banner";
import { Card } from "@/shared/ui/card";
import { CountBadge } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/shared/ui/tabs";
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
import { isEtfSecurity } from "@/features/workflow-editor/lib/graph";
import { cn } from "@/shared/lib/utils";
import { SidePill } from "@/features/trading-desk/plans/helpers";

export type CoreBacktestLedgerTab = "orders" | "fills" | "dividends" | "positions";

export interface BacktestExtraTab {
  value: string;
  label: string;
  count?: number;
  content: ReactNode;
}

export interface LedgerFilter {
  start_date: string;
  end_date: string;
  symbol?: string;
}

export interface BacktestLedgersCardProps {
  filter?: LedgerFilter;
  onOpenRun?: (id: string) => void;
  detail: BacktestReportDetail;
  activeTab: string;
  onTabChange: (next: string) => void;
  activeUnitId?: string;
  selectedDate?: string | null;
  onClearDateFilter?: () => void;
  extraTabs?: readonly BacktestExtraTab[];
}

export function BacktestLedgersCard({
  detail,
  activeTab,
  filter,
  onOpenRun,
  onTabChange,
  activeUnitId,
  selectedDate,
  onClearDateFilter,
  extraTabs = [],
}: BacktestLedgersCardProps) {
  const reportId = detail.summary.report_id;
  const [order, setOrder] = useState<SortOrder>("asc");
  const pagination = usePagination({
    initialPageSize: 50,
    scopeKey: JSON.stringify([reportId, activeTab, activeUnitId ?? "", selectedDate ?? "", filter, order]),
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

  const queryParams = useMemo(
    () => ({
      ...(activeUnitId ? { unit_id: activeUnitId } : {}),
      ...filter,
      ...(selectedDate ? { trading_date: selectedDate } : {}),
      order,
      offset: pagination.offset,
      limit: pagination.pageSize,
    }),
    [activeUnitId, order, pagination.offset, pagination.pageSize, selectedDate, filter],
  );

  const ordersQuery = useQuery({
    ...backtestOrdersQueryOptions(reportId, queryParams, {
      enabled: activeTab === "orders",
    }),
    placeholderData: keepPreviousData,
  });
  const fillsQuery = useQuery({
    ...backtestFillsQueryOptions(reportId, queryParams, {
      enabled: activeTab === "fills",
    }),
    placeholderData: keepPreviousData,
  });
  const dividendsQuery = useQuery({
    ...backtestDividendsQueryOptions(reportId, queryParams, {
      enabled: activeTab === "dividends",
    }),
    placeholderData: keepPreviousData,
  });
  const positionsQuery = useQuery({
    ...backtestPositionsQueryOptions(reportId, queryParams, {
      enabled: activeTab === "positions",
    }),
    placeholderData: keepPreviousData,
  });

  const totals = detail.ledger_totals;
  const activeUnitLabel = activeUnitId ? unitNameById.get(activeUnitId) ?? activeUnitId : null;

  return (
    <section aria-label="回测交易账本明细">
      <Card className="overflow-hidden">
        <Tabs
          value={activeTab}
          onValueChange={(next) => {
            if (typeof next === "string") onTabChange(next);
          }}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/35 px-4 py-2.5">
            <TabsList>
              <TabsTrigger value="orders">
                <span>委托明细</span>
                {!activeUnitId && !selectedDate && !filter && <CountBadge value={totals.orders} />}
              </TabsTrigger>
              <TabsTrigger value="fills">
                <span>成交明细</span>
                {!activeUnitId && !selectedDate && !filter && <CountBadge value={totals.fills} />}
              </TabsTrigger>
              <TabsTrigger value="dividends">
                <span>除权派息流水</span>
                {!activeUnitId && !selectedDate && !filter && <CountBadge value={totals.dividends} />}
              </TabsTrigger>
              <TabsTrigger value="positions">
                <span>每日持仓快照</span>
                {!activeUnitId && !selectedDate && !filter && <CountBadge value={totals.daily_positions} />}
              </TabsTrigger>
              {extraTabs.map((tab) => (
                <TabsTrigger key={tab.value} value={tab.value}>
                  <span>{tab.label}</span>
                  {tab.count !== undefined && <CountBadge value={tab.count} />}
                </TabsTrigger>
              ))}
            </TabsList>

            <div className="flex flex-wrap items-center gap-1.5 text-2xs">
              {activeUnitLabel && <Badge tone="ok">单元：{activeUnitLabel}</Badge>}
              {(selectedDate || filter) && (
                <span className="inline-flex h-6 items-center gap-1 rounded-md border border-border-soft bg-card px-2 font-mono text-foreground tabular-nums">
                  <span>{filter ? [filter.symbol, filter.start_date, "至", filter.end_date].filter(Boolean).join(" ") : "交易日 " + selectedDate}</span>
                  {onClearDateFilter && (
                    <button
                      type="button"
                      aria-label={filter ? "清除区间和证券筛选" : "清除交易日筛选"}
                      onClick={onClearDateFilter}
                      className="grid size-4 cursor-pointer place-items-center rounded text-faint hover:text-foreground"
                    >
                      <X className="size-3" />
                    </button>
                  )}
                </span>
              )}
            </div>
          </div>

          <TabsContent value="orders" className="rounded-none">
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
                description="工作流产生交易计划并自动提交在途委托后，将在此记录委托限价、数量与终结状态"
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
                              {onOpenRun ? <button className="cursor-pointer text-primary hover:underline" onClick={() => onOpenRun(rec.run_id)} title="追溯委托轮次">{rec.workflow_name}<span aria-hidden="true"> ↗</span></button> : rec.workflow_name}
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
                          </DataTableRow>
                        );
                      })}
                    </DataTableBody>
                  </DataTable>
            )}
            {ordersQuery.data && (
              <PaginationBar
                page={pagination.page}
                pageSize={pagination.pageSize}
                total={ordersQuery.data.total}
                itemCount={ordersQuery.data.items.length}
                onPageChange={pagination.setPage}
                onPageSizeChange={pagination.setPageSize}
                pageSizeOptions={[20, 50, 100]}
              />
            )}
          </TabsContent>

          <TabsContent value="fills" className="rounded-none">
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
                description="在途委托满足历史竞价、分钟包络或分笔条件成交后将在此逐笔入账"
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
                        <DataTableHead numeric className="px-4">
                          费用（元）
                        </DataTableHead>
                        <DataTableHead numeric className="px-3">移除成本 / 批次</DataTableHead>
                        <DataTableHead numeric className="px-3">已实现盈亏</DataTableHead>
                      </tr>
                    </DataTableHeader>
                    <DataTableBody>
                      {fillsQuery.data!.items.map((fill) => {
                        const sec = fill.position.security;
                        const unitName = unitNameById.get(fill.position.unit_id) ?? fill.position.unit_id;
                        const wfName = wfNameById.get(fill.workflow_id) ?? fill.workflow_id;
                        return (
                          <DataTableRow key={fill.fill_id}>
                            <td className="px-4 py-2 font-mono text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                              {fill.trading_date}
                              {fill.filled_at ? ` ${beijingTime(fill.filled_at)}` : ""}
                            </td>
                            <td className="px-3 py-2 text-xs whitespace-nowrap">
                              {onOpenRun ? <button className="cursor-pointer text-primary hover:underline" onClick={() => onOpenRun(fill.run_id)} title="追溯成交来源轮次">{wfName}<span aria-hidden="true"> ↗</span></button> : wfName}
                              <span className="mx-1 text-faint">·</span>
                              <span className="text-muted-foreground">{unitName}</span>
                              <div className="mt-1 text-2xs text-faint">{fill.main_node_id}</div>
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
                            <td className="px-4 py-2 text-right font-mono text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                              {yuan(fill.fee)}
                            </td>
                            <td className="px-3 text-right font-mono text-xs whitespace-nowrap">
                              {fill.side === "sell" ? (
                                <details>
                                  <summary className="cursor-pointer text-primary">{yuan(fill.cost_removed)} / {fill.matches.length} 批</summary>
                                  {fill.matches.map((match,index) => (
                                    <div key={match.buy_fill_id ?? index} className="py-1">
                                      {match.buy_run_id && match.buy_workflow_id ? <button className="cursor-pointer text-primary hover:underline" onClick={() => onOpenRun?.(match.buy_run_id!)} title="追溯买入轮次">
                                        {match.buy_date} · {wfNameById.get(match.buy_workflow_id) ?? match.buy_workflow_id} / {match.buy_node_id} ↗
                                      </button> : <span>{match.buy_date} · 买入来源未记录</span>}
                                      <p>{shares(match.shares)} · 成本 {yuan(match.cost)} 元 · 持有 {match.held_days} 个交易日</p>
                                    </div>
                                  ))}
                                </details>
                              ) : "—"}
                            </td>
                            <td className={cn("px-3 text-right font-mono text-xs whitespace-nowrap", pnlToneClass(fill.realized_pnl))}>
                              {fill.realized_pnl == null ? "—" : signedYuan(fill.realized_pnl)}
                            </td>
                          </DataTableRow>
                        );
                      })}
                    </DataTableBody>
                  </DataTable>
            )}
            {fillsQuery.data && (
              <PaginationBar
                page={pagination.page}
                pageSize={pagination.pageSize}
                total={fillsQuery.data.total}
                itemCount={fillsQuery.data.items.length}
                onPageChange={pagination.setPage}
                onPageSizeChange={pagination.setPageSize}
                pageSizeOptions={[20, 50, 100]}
              />
            )}
          </TabsContent>

          <TabsContent value="dividends" className="rounded-none">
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
                description="隔夜持仓跨越生效除权除息日时，盘前自动结算税前现金分红与送转股份额"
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
            {dividendsQuery.data && (
              <PaginationBar
                page={pagination.page}
                pageSize={pagination.pageSize}
                total={dividendsQuery.data.total}
                itemCount={dividendsQuery.data.items.length}
                onPageChange={pagination.setPage}
                onPageSizeChange={pagination.setPageSize}
                pageSizeOptions={[20, 50, 100]}
              />
            )}
          </TabsContent>

          <TabsContent value="positions" className="rounded-none">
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
                title="当前筛选下无每日收盘持仓快照"
                description="回测交易日收盘持有证券时，将按日记录摊薄成本价、收盘估值价、浮动盈亏与持有交易日数"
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
            {positionsQuery.data && (
              <PaginationBar
                page={pagination.page}
                pageSize={pagination.pageSize}
                total={positionsQuery.data.total}
                itemCount={positionsQuery.data.items.length}
                onPageChange={pagination.setPage}
                onPageSizeChange={pagination.setPageSize}
                pageSizeOptions={[20, 50, 100]}
              />
            )}
          </TabsContent>

          {extraTabs.map((tab) => (
            <TabsContent key={tab.value} value={tab.value} className="rounded-none">
              {tab.content}
            </TabsContent>
          ))}
        </Tabs>
      </Card>
    </section>
  );
}
