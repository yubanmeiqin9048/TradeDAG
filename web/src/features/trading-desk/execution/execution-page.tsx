import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMatch, useNavigate, useSearch } from "@tanstack/react-router";
import { ArrowUpRight, CheckCircle2, ClipboardCheck, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { ORDER_TOPICS, orderQueryOptions, queryKeys, unitsPageQueryOptions } from "@/shared/api/queries";
import { api, type Unit } from "@/shared/api/resources";
import { EnvironmentFilterControl } from "@/shared/components/environment-filter";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { SecurityLabel, securityText } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Button, ButtonLink } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { CountBadge } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/shared/ui/sheet";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/shared/ui/tabs";
import { Tip } from "@/shared/ui/tooltip";
import { useEnvironmentFilter } from "@/shared/hooks/use-environment-filter";
import { useMediaQuery } from "@/shared/hooks/use-media-query";
import { avgFillPrice } from "@/shared/lib/decimal";
import { beijingDateTime, formatPrice, shares, shortId, yuan } from "@/shared/lib/format";
import { SIDE } from "@/shared/lib/labels";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

import {
  CANCEL,
  FILTER_META,
  FILTERS,
  OrderDetailSkeleton,
  OrderListSkeleton,
  orderOutcomeBadge,
  RECON,
  type FilterKey,
} from "./helpers";
import { OrderDetail } from "./order-detail";

function isListOrPageShortcutTarget(target: Element | null, list: HTMLElement | null): boolean {
  return Boolean(target && list?.contains(target)) || target === document.body || target === document.documentElement;
}

function hasOpenModalDialog(): boolean {
  return Boolean(document.querySelector('[role="alertdialog"], [role="dialog"]'));
}

export function ExecutionPage() {
  const navigate = useNavigate();
  const selected = useMatch({ from: "/execution/orders/$orderId", shouldThrow: false })?.params.orderId;
  const query = useSearch({ from: "/execution" });
  const { filter = "all", unit_id: scopedUnitId, cycle_id: scopedCycleId } = query;
  const { filter: envFilter, environment, setFilter: setEnvFilter } = useEnvironmentFilter(query.env, "/execution");
  const compact = useMediaQuery("(max-width: 899px)");
  const [detailOpen, setDetailOpen] = useState(Boolean(selected));
  const [search, setSearch] = useState("");
  const [order, setOrder] = useState<SortOrder>("desc");
  const prevCompact = useRef(compact);
  const prevSelected = useRef(selected);

  useEffect(() => {
    const enteredCompact = !prevCompact.current && compact;
    const selectedChanged = prevSelected.current !== selected;
    prevCompact.current = compact;
    prevSelected.current = selected;
    if (!selected) {
      setDetailOpen(false);
      return;
    }
    if (compact && (selectedChanged || enteredCompact)) {
      setDetailOpen(true);
    }
  }, [compact, selected]);
  const { page, pageSize, offset, setPage, setPageSize } = usePagination({
    initialPageSize: 50,
    resetDeps: [filter, environment, scopedUnitId, scopedCycleId, order],
  });

  const ordersParams = {
    reconciliation: filter === "all" || filter === "open" ? undefined : filter,
    open_only: filter === "open" ? true : undefined,
    environment,
    unit_id: scopedUnitId,
    cycle_id: scopedCycleId,
    offset,
    limit: pageSize,
    order,
  };
  const orders = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.orders.list(ordersParams),
      queryFn: (s) => api.orders(ordersParams, s),
      topics: ORDER_TOPICS,
    }),
    placeholderData: keepPreviousData,
  });
  const summaryParams = { environment, unit_id: scopedUnitId, cycle_id: scopedCycleId };
  const summary = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.orders.summary(summaryParams),
      queryFn: (s) => api.orderSummary(summaryParams, s),
      topics: ORDER_TOPICS,
    }),
    placeholderData: keepPreviousData,
  });
  const units = useQuery(unitsPageQueryOptions({ limit: 200 }));
  const detail = useQuery(
    orderQueryOptions(selected ?? "", {
      enabled: Boolean(selected),
    }),
  );

  const unitMap = useMemo(
    () => new Map<string, Unit>((units.data?.items ?? []).map((u) => [u.unit_id, u])),
    [units.data],
  );

  const list = orders.data?.items ?? [];
  const keyword = search.trim().toLowerCase();
  const visibleList = useMemo(() => {
    if (!keyword) return list;
    return list.filter((o) => {
      const unitName = o.unit_id ? (unitMap.get(o.unit_id)?.config.name ?? o.unit_id) : "";
      const sec = o.security ? `${securityText(o.security)} ${o.security.code}` : "";
      const sideText = o.side ? SIDE[o.side] : "";
      const hay = `${sec} ${sideText} ${unitName} ${o.order_id} ${shortId(o.order_id, "O-")} ${o.plan_id} ${shortId(o.plan_id, "P-")} ${o.external_order_id ?? ""}`.toLowerCase();
      return hay.includes(keyword);
    });
  }, [list, keyword, unitMap]);

  const current = selected
    ? detail.data?.order_id === selected
      ? detail.data
      : list.find((o) => o.order_id === selected)
    : (visibleList[0] ?? list[0]);

  const offList = !!selected && !!current && !list.some((o) => o.order_id === current.order_id);

  const sum = summary.data;
  const counts: Record<FilterKey, number | undefined> = {
    open: sum ? sum.tracking + sum.needs_evidence : undefined,
    needs_evidence: sum?.needs_evidence,
    tracking: sum?.tracking,
    reconciled: sum?.reconciled,
    all: sum?.total,
  };
  const possiblySentCount = sum?.possibly_sent ?? 0;

  const refreshAll = () => refetchAll(orders, summary, selected ? detail : undefined);

  const filterSearchPreservingScope = (next: FilterKey) => ({
    ...query,
    filter: next === "all" ? undefined : next,
  });

  const selectFilter = (next: FilterKey) => {
    void navigate({ to: "/execution", search: filterSearchPreservingScope(next), replace: true });
  };

  const selectOrder = (orderId: string) => {
    void navigate({ to: "/execution/orders/$orderId", params: { orderId }, search: query, replace: true });
    if (compact) setDetailOpen(true);
  };

  const listRef = useRef<HTMLUListElement>(null);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const target = event.target instanceof Element ? event.target : document.activeElement;
      const inList = Boolean(target && listRef.current?.contains(target));
      if (!isListOrPageShortcutTarget(target, listRef.current)) return;
      if (hasOpenModalDialog()) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (visibleList.length === 0) return;
        event.preventDefault();
        const idx = visibleList.findIndex((o) => o.order_id === current?.order_id);
        const nextIdx =
          event.key === "ArrowDown" ? Math.min(visibleList.length - 1, idx + 1) : Math.max(0, idx - 1);
        const next = visibleList[nextIdx];
        if (!next) return;
        selectOrder(next.order_id);
        if (inList) listRef.current?.querySelectorAll("button")[nextIdx]?.focus();
      } else if (event.key === "Escape" && selected) {
        selectFilter(filter);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  const initialLoading = orders.isPending && !orders.data;
  const hasScopedQuery = Boolean(scopedUnitId || scopedCycleId);

  const detailContent = current ? (
    <OrderDetail
      key={current.order_id}
      order={current}
      unitMap={unitMap}
      offList={offList}
      onBackToList={() => selectFilter("all")}
      onChanged={() => void refreshAll()}
    />
  ) : selected && detail.isPending ? (
    <OrderDetailSkeleton />
  ) : selected && detail.error ? (
    <Card className="flex flex-1 items-center justify-center">
      <EmptyState
        tone="warn"
        title={`无法读取委托 ${shortId(selected, "O-")}`}
        description={detail.error.problem.message}
        action={
          <div className="flex items-center gap-2">
            <Button size="sm" variant="secondary" onClick={() => void detail.refetch()}>
              <RefreshCw />
              重试读取
            </Button>
            <Button size="sm" variant="ghost" onClick={() => selectFilter("all")}>
              浏览全部委托
            </Button>
          </div>
        }
      />
    </Card>
  ) : initialLoading ? (
    <OrderDetailSkeleton />
  ) : (
    <Card className="flex flex-1 items-center justify-center">
      <EmptyState
        icon={ClipboardCheck}
        title="选择一笔委托查看执行与成交明细"
        description="确认交易计划生成委托后，实盘可在此查询终端回报或补录券商证据，模拟可查看实时盘口撮合与成交明细"
        action={
          <ButtonLink to="/plans" variant="secondary">
            查看交易计划
            <ArrowUpRight className="size-3.5" />
          </ButtonLink>
        }
      />
    </Card>
  );

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden">
      {(summary.error || orders.error) && (
        <div className="flex flex-none flex-col gap-2 border-b border-border-soft px-5 py-2.5">
          {summary.error && (
            <Banner
              tone="warn"
              variant="inline"
              role="alert"
              action={
                <Button size="sm" variant="secondary" onClick={() => void summary.refetch()}>
                  重试统计
                </Button>
              }
            >
              委托统计读取失败（{summary.error.problem.message}），
              {sum ? "分类数量保留上次成功结果，可能已过时" : "分类数量暂不可用"}。
            </Banner>
          )}
          {orders.error && (
            <Banner
              tone="warn"
              variant="inline"
              role="alert"
              action={
                <Button size="sm" variant="secondary" onClick={() => void refreshAll()}>
                  <RefreshCw />
                  重试读取
                </Button>
              }
            >
              委托列表读取失败（{orders.error.problem.message}），当前显示上次成功数据；请勿将空白列表视为无待核对委托。
            </Banner>
          )}
        </div>
      )}

      <div
        className={
          compact
            ? "flex min-h-0 flex-1 flex-col overflow-hidden"
            : "grid min-h-0 flex-1 grid-cols-[296px_minmax(0,1fr)] overflow-hidden xl:grid-cols-[324px_minmax(0,1fr)]"
        }
      >
        <section
          className={
            compact
              ? "flex min-h-0 flex-1 flex-col overflow-hidden bg-background"
              : "flex h-full min-h-0 flex-col overflow-hidden border-r border-border-soft bg-background"
          }
        >
          <CardHeader
            title={
              <>
                委托
                <CountBadge value={orders.data?.total ?? 0} />
              </>
            }
            aside={
              <RefreshButton
                tip="刷新委托列表"
                aria-label="刷新委托列表"
                refreshing={orders.isRefetching || summary.isRefetching}
                onRefresh={refreshAll}
              />
            }
          />

          <div className="flex-none space-y-2 border-b border-border-soft p-2.5">
            <EnvironmentFilterControl
              value={envFilter}
              size="compact"
              fullWidth
              onChange={setEnvFilter}
            />
            {hasScopedQuery && (
              <div className="flex flex-wrap items-center gap-1 text-2xs">
                {scopedUnitId && (
                  <Badge tone="ok">
                    单元：{unitMap.get(scopedUnitId)?.config.name ?? shortId(scopedUnitId, "U-")}
                  </Badge>
                )}
                {scopedCycleId && <Badge tone="ok">周期：{shortId(scopedCycleId, "C-")}</Badge>}
                <Button
                  size="sm"
                  variant="ghost"
                  className="ml-auto h-6 px-1.5 text-2xs"
                  onClick={() => {
                    void navigate({ to: "/execution", search: { env: query.env, from: query.from }, replace: true });
                  }}
                >
                  <X className="size-3" />
                  清除周期
                </Button>
              </div>
            )}

            <Tabs value={filter} onValueChange={(next) => selectFilter(next as FilterKey)}>
              <TabsList
                aria-label="委托状态筛选"
                className="grid w-full grid-cols-5 gap-0.5"
              >
                {FILTERS.map((f) => {
                  const active = filter === f;
                  const c = counts[f];
                  const meta = FILTER_META[f];
                  const Icon = meta.icon;
                  const hasWarn =
                    (f === "needs_evidence" && (c ?? 0) > 0) || (f === "tracking" && possiblySentCount > 0);
                  const iconAccent = active
                    ? "text-foreground"
                    : hasWarn
                      ? "text-body"
                      : "text-muted-foreground";
                  const tipText =
                    f === "tracking" && possiblySentCount > 0
                      ? `${meta.hint} · 其中 ${possiblySentCount} 笔发送结果未知`
                      : meta.hint;
                  const countLoading = summary.isPending && !sum;

                  return (
                    <Tip key={f} content={tipText}>
                      <TabsTrigger
                        value={f}
                        className="relative flex flex-col items-center justify-center gap-0.5 px-1 py-1.5"
                      >
                        {f === "tracking" && possiblySentCount > 0 && (
                          <StatusDot tone="warn" className="absolute top-1 right-1" />
                        )}
                        <span className="flex items-center gap-1">
                          <Icon aria-hidden className={cn("size-3.5", iconAccent)} />
                          {countLoading ? (
                            <Skeleton className="h-3.5 w-4" />
                          ) : (
                            <span
                              className={cn(
                                "font-mono text-xs leading-none font-semibold tabular-nums",
                                hasWarn && !active ? "text-body" : "text-foreground",
                              )}
                            >
                              {c ?? "—"}
                            </span>
                          )}
                        </span>
                        <span
                          className={cn(
                            "text-[11px] leading-none",
                            active ? "font-medium text-foreground" : "text-muted-foreground",
                          )}
                        >
                          {meta.label}
                        </span>
                      </TabsTrigger>
                    </Tip>
                  );
                })}
              </TabsList>
            </Tabs>

            <div className="flex items-center gap-1.5">
              {(list.length > 0 || search !== "") && (
                <div className="relative min-w-0 flex-1">
                  <Search
                    aria-hidden
                    className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                  />
                  <Input
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="搜索股票、单元或编号"
                    aria-label="搜索委托"
                    className="h-7 pr-7 pl-8 text-2xs"
                  />
                  {search && (
                    <button
                      type="button"
                      aria-label="清空委托搜索"
                      onClick={() => setSearch("")}
                      className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
                    >
                      <X className="size-3" />
                    </button>
                  )}
                </div>
              )}
              <SortOrderToggle
                size="xs"
                order={order}
                onChange={setOrder}
                ascLabel="最早在前"
                descLabel="最新在前"
                className="ml-auto flex-none"
              />
            </div>
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            {initialLoading ? (
              <OrderListSkeleton />
            ) : visibleList.length > 0 ? (
              <ul ref={listRef}>
                {visibleList.map((o) => {
                  const [badgeLabel, badgeTone] = orderOutcomeBadge(o, "compact");
                  const on = current?.order_id === o.order_id;
                  const isSim = o.environment === "simulated";
                  const unitName = o.unit_id
                    ? (unitMap.get(o.unit_id)?.config.name ?? shortId(o.unit_id, "U-"))
                    : undefined;
                  const avgPrice = avgFillPrice(o.filled_amount, o.filled_shares, o.security);
                  const timeText = o.effective_at ? beijingDateTime(o.effective_at) : (o.trading_date ?? undefined);
                  return (
                    <li key={o.order_id}>
                      <button
                        type="button"
                        onClick={() => selectOrder(o.order_id)}
                        aria-current={on || undefined}
                        className={cn(
                          "block w-full border-b border-border-soft px-3.5 py-2.5 text-left transition-colors hover:bg-overlay/[.025]",
                          on && "bg-muted/85",
                        )}
                      >
                        <div className="flex items-center gap-1.5">
                          {o.security && o.side ? (
                            <>
                              <span
                                className={cn(
                                  "flex-none text-xs font-semibold",
                                  o.side === "buy" ? "text-buy-fg" : "text-sell-fg",
                                )}
                              >
                                {SIDE[o.side]}
                              </span>
                              <span className="min-w-0 truncate text-xs text-foreground">
                                <SecurityLabel security={o.security} />
                              </span>
                            </>
                          ) : (
                            <span className="font-mono text-xs font-semibold text-foreground">
                              {shortId(o.order_id, "O-")}
                            </span>
                          )}
                          <Badge tone={badgeTone} dot className="ml-auto flex-none">
                            {badgeLabel}
                          </Badge>
                        </div>

                        <div className="mt-1.5 flex items-center gap-1.5 text-2xs">
                          <EnvironmentPill environment={o.environment} />
                          {unitName && <span className="min-w-0 truncate text-muted-foreground">{unitName}</span>}
                          {!isSim && o.external_order_id && (
                            <span className="flex-none rounded bg-inset px-1.5 py-px font-mono text-[10px] text-muted-foreground">
                              #{o.external_order_id}
                            </span>
                          )}
                          {timeText && (
                            <span className="ml-auto flex-none font-mono text-[11px] text-faint tabular-nums">
                              {timeText}
                            </span>
                          )}
                        </div>

                        <div className="mt-1 flex items-center justify-between gap-2 text-2xs text-faint">
                          <span className="min-w-0 truncate font-mono tabular-nums">
                            {o.filled_shares > 0 ? (
                              o.planned_shares && o.filled_shares < o.planned_shares ? (
                                <>已成 {shares(o.filled_shares)} / {shares(o.planned_shares)} 股</>
                              ) : (
                                <>
                                  成交 {shares(o.filled_shares)} 股
                                  {avgPrice && <span className="text-muted-foreground"> · 均 {avgPrice}</span>}
                                </>
                              )
                            ) : o.planned_shares ? (
                              <>
                                委托 {shares(o.planned_shares)} 股
                                {o.limit_price && (
                                  <span className="text-muted-foreground"> · 限 {formatPrice(o.limit_price, o.security)}</span>
                                )}
                              </>
                            ) : (
                              <>计划 {shortId(o.plan_id, "P-")}</>
                            )}
                          </span>
                          <span className="flex-none font-mono tabular-nums">
                            {o.filled_shares > 0 ? (
                              <b className="font-semibold text-foreground">{yuan(o.filled_amount)}</b>
                            ) : o.remaining_shares != null && o.remaining_shares > 0 ? (
                              <span className="text-muted-foreground">余 {shares(o.remaining_shares)} 股</span>
                            ) : !isSim && o.cancel_state !== "none" ? (
                              <span className="text-muted-foreground">{CANCEL[o.cancel_state]}</span>
                            ) : (
                              <span>0 股</span>
                            )}
                          </span>
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : orders.error ? (
              <EmptyState
                compact
                tone="warn"
                title="委托列表读取失败"
                description={orders.error.problem.message}
                action={
                  <Button size="sm" variant="secondary" onClick={() => void refreshAll()}>
                    <RefreshCw />
                    重试
                  </Button>
                }
              />
            ) : keyword ? (
              <EmptyState
                compact
                icon={Search}
                title="没有匹配的委托"
                description={`未找到包含「${search.trim()}」的股票、单元或委托编号`}
                action={
                  <Button size="sm" variant="secondary" onClick={() => setSearch("")}>
                    清空搜索
                  </Button>
                }
              />
            ) : (
              <EmptyState
                compact
                tone={filter === "needs_evidence" ? "ok" : "mute"}
                icon={filter === "needs_evidence" ? CheckCircle2 : ClipboardCheck}
                title={
                  filter === "all"
                    ? "尚无委托记录"
                    : filter === "open"
                      ? "没有未完成的委托"
                      : `没有${RECON[filter][0]}的委托`
                }
                description={
                  filter === "needs_evidence"
                    ? "当前没有需要人工补录券商证据的委托"
                    : filter === "all"
                      ? "交易计划自动提交或人工确认生成委托后，将在此持续跟踪与核对"
                      : "可切换至「全部」浏览历史与在途委托"
                }
                action={
                  filter !== "all" ? (
                    <Button size="sm" variant="secondary" onClick={() => selectFilter("all")}>
                      查看全部委托
                    </Button>
                  ) : (
                    <ButtonLink to="/plans" size="sm" variant="secondary" className="gap-1">
                      查看交易计划
                      <ArrowUpRight className="size-3" />
                    </ButtonLink>
                  )
                }
              />
            )}
          </div>

          <PaginationBar
            density="compact"
            className="flex-none"
            page={page}
            pageSize={pageSize}
            total={orders.data?.total ?? 0}
            itemCount={list.length}
            onPageChange={setPage}
            onPageSizeChange={setPageSize}
            pageSizeOptions={[20, 50, 100, 200]}
          />
        </section>

        {!compact && (
          <div className="flex h-full min-h-0 min-w-0 flex-col overflow-y-auto bg-inset/40 p-4 dark:bg-background">
            {detailContent}
          </div>
        )}
      </div>

      {compact && (
        <Sheet open={detailOpen && Boolean(current || selected)} onOpenChange={setDetailOpen}>
          <SheetContent className="w-[min(720px,94vw)] bg-background p-0">
            <SheetHeader className="bg-card px-4 py-3">
              <SheetTitle>委托详情</SheetTitle>
              <SheetDescription className="sr-only">查看委托执行进度、成交明细与核对依据</SheetDescription>
            </SheetHeader>
            <SheetBody className="p-4">{detailContent}</SheetBody>
          </SheetContent>
        </Sheet>
      )}
    </div>
  );
}
