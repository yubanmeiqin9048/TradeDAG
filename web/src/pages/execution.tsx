/**
 * 执行与核对：
 * - 共用全站「全部 / 实盘 / 模拟」筛选并跨页持久化，联动 `GET /orders` 与 `GET /orders/summary` 完整筛选范围计数；
 * - 支持从模拟周期深链按 `unit_id` / `cycle_id` 查看历史或当前周期原单；
 * - 接入统一类型化路由、带驻留确认手感的 `RefreshButton`、原位反馈 `CopyableId` 与半屏自适应布局。
 */
import { ArrowUpRight, CheckCircle2, ClipboardCheck, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { api, type Unit } from "@/api/resources";
import { EnvironmentFilterControl } from "@/components/environment-filter";
import { EnvironmentPill } from "@/components/environment-pill";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button, ButtonLink } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { CountBadge } from "@/components/ui/count-badge";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusDot } from "@/components/ui/status-dot";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tip } from "@/components/ui/tooltip";
import { useEnvironmentFilter } from "@/hooks/use-environment-filter";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, useRoute } from "@/hooks/use-route";
import { shares, shortId, yuan } from "@/lib/format";
import { SEND_STATE } from "@/lib/labels";
import { cn } from "@/lib/utils";

import {
  CANCEL,
  FILTER_META,
  FILTERS,
  ORDER_CHANGES,
  OrderDetailSkeleton,
  OrderListSkeleton,
  orderTerminationLabel,
  RECON,
  type FilterKey,
} from "./execution/helpers";
import { OrderDetail } from "./execution/order-detail";

export function ExecutionPage({
  orderId,
  unitId,
  cycleId,
  initialFilter,
}: {
  orderId?: string;
  unitId?: string;
  cycleId?: string;
  initialFilter?: FilterKey;
} = {}) {
  const route = useRoute();
  const routedId = orderId ?? route.orderId;
  const routedFilter = initialFilter ?? route.executionFilter;
  const scopedUnitId = unitId ?? route.filterUnitId;
  const scopedCycleId = cycleId ?? route.filterCycleId;
  const { filter: envFilter, environment, setFilter: setEnvFilter } = useEnvironmentFilter(route.filterEnv);

  const [selected, setSelected] = useState<string | undefined>(routedId);

  useEffect(() => {
    setSelected(routedId);
  }, [routedId]);

  const [filter, setFilter] = useState<FilterKey>(routedFilter ?? "all");
  const [search, setSearch] = useState("");

  // URL 是筛选条件的唯一来源：没有 filter 参数即「全部」。
  useEffect(() => {
    setFilter(routedFilter ?? "all");
  }, [routedFilter]);

  const orders = usePoll(
    (s) =>
      api.orders(
        {
          reconciliation: filter === "all" || filter === "open" ? undefined : filter,
          open_only: filter === "open" ? true : undefined,
          environment,
          unit_id: scopedUnitId,
          cycle_id: scopedCycleId,
          limit: 200,
        },
        s,
      ),
    [filter, environment, scopedUnitId, scopedCycleId],
    ORDER_CHANGES,
  );
  const summary = usePoll(
    (s) => api.orderSummary({ environment, unit_id: scopedUnitId, cycle_id: scopedCycleId }, s),
    [environment, scopedUnitId, scopedCycleId],
    ORDER_CHANGES,
  );
  const units = usePoll((s) => api.units({ limit: 200 }, s), [], { topics: ["account"] });
  const detail = usePoll(
    (signal) => (selected ? api.order(selected, signal) : Promise.resolve(undefined)),
    [selected],
    ORDER_CHANGES,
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
      const hay = `${o.order_id} ${shortId(o.order_id, "O-")} ${o.plan_id} ${shortId(o.plan_id, "P-")} ${o.external_order_id ?? ""}`.toLowerCase();
      return hay.includes(keyword);
    });
  }, [list, keyword]);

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

  const refreshAll = () =>
    Promise.all([orders.reload(), summary.reload(), detail.reload()]).then((results) => results.every(Boolean));

  // 选中项与筛选条件一并写入 URL，并保留单元、周期与环境范围。
  const hashFor = (orderKey: string | undefined, nextFilter: FilterKey) => {
    const query = new URLSearchParams();
    if (route.filterEnv) query.set("env", route.filterEnv);
    if (scopedUnitId) query.set("unit_id", scopedUnitId);
    if (scopedCycleId) query.set("cycle_id", scopedCycleId);
    if (nextFilter !== "all") query.set("filter", nextFilter);
    const qs = query.toString();
    const path = orderKey ? `#/execution/orders/${encodeURIComponent(orderKey)}` : "#/execution";
    return qs ? `${path}?${qs}` : path;
  };

  const selectFilter = (next: FilterKey) => {
    setFilter(next);
    setSelected(undefined);
    navigateHash(hashFor(undefined, next), undefined, { replace: true });
  };

  const selectOrder = (nextId: string) => {
    setSelected(nextId);
    navigateHash(hashFor(nextId, filter), undefined, { replace: true });
  };

  // ↑/↓ 切换原单，Esc 取消选中；只响应页面空白处或列表内的按键，与盘中执行一致。
  const listRef = useRef<HTMLUListElement>(null);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const target = event.target instanceof Element ? event.target : document.activeElement;
      const inList = Boolean(target && listRef.current?.contains(target));
      if (!inList && target !== document.body && target !== document.documentElement) return;
      if (document.querySelector('[role="alertdialog"], [role="dialog"]')) return;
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
        setSelected(undefined);
        navigateHash(hashFor(undefined, filter), undefined, { replace: true });
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  const initialLoading = orders.loading && !orders.data;
  const hasScopedQuery = Boolean(scopedUnitId || scopedCycleId);

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-hidden px-5 py-4">
      {summary.error && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          action={
            <Button size="sm" variant="secondary" onClick={() => void summary.reload()}>
              重试统计
            </Button>
          }
        >
          原单统计读取失败（{summary.error.problem.message}），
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
          原单列表读取失败（{orders.error.problem.message}），当前显示上次成功数据；请勿将空白列表视为无待核对原单。
        </Banner>
      )}

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-y-auto lg:grid-cols-[332px_minmax(0,1fr)] lg:overflow-hidden">
        <Card className="flex min-h-[260px] flex-col overflow-hidden lg:h-full lg:min-h-0">
          <CardHeader
            title={
              <>
                原单
                <CountBadge value={orders.data?.total ?? 0} />
              </>
            }
            hint={envFilter === "simulated" ? "模拟委托按实时盘口与集合竞价撮合" : "结果未知不重发，只按原身份查询"}
            aside={
              <RefreshButton
                tip="刷新原单列表"
                aria-label="刷新原单列表"
                refreshing={orders.refreshing || summary.refreshing}
                onRefresh={refreshAll}
              />
            }
          />

          <div className="flex-none space-y-2 border-b border-border-soft p-2.5">
            <div className="flex flex-wrap items-center justify-between gap-1.5">
              <EnvironmentFilterControl
                value={envFilter}
                size="compact"
                onChange={(next) => {
                  setEnvFilter(next);
                  setSelected(undefined);
                }}
              />
              {hasScopedQuery && (
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-6 px-1.5 text-2xs"
                  onClick={() => {
                    setSelected(undefined);
                    navigateHash("#/execution");
                  }}
                >
                  <X className="size-3" />
                  清除周期
                </Button>
              )}
            </div>
            {hasScopedQuery && (
              <div className="flex flex-wrap items-center gap-1 text-2xs">
                {scopedUnitId && (
                  <Badge tone="live">
                    单元：{unitMap.get(scopedUnitId)?.config.name ?? shortId(scopedUnitId, "U-")}
                  </Badge>
                )}
                {scopedCycleId && <Badge tone="warn">周期：{shortId(scopedCycleId, "C-")}</Badge>}
              </div>
            )}

            <Tabs value={filter} onValueChange={(next) => selectFilter(next as FilterKey)}>
              <TabsList
                aria-label="原单核对状态筛选"
                className="grid w-full grid-cols-5 gap-0.5 rounded-lg bg-muted p-0.5"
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
                      ? "text-warn-fg"
                      : "text-muted-foreground";
                  const tipText =
                    f === "tracking" && possiblySentCount > 0
                      ? `${meta.hint} · 其中 ${possiblySentCount} 笔发送结果未知`
                      : meta.hint;
                  const countLoading = summary.loading && !sum;

                  return (
                    <Tip key={f} content={tipText}>
                      <TabsTrigger
                        value={f}
                        className="relative flex flex-col items-center justify-center gap-0.5 rounded-md px-1 py-1.5 text-muted-foreground hover:text-foreground data-active:bg-card data-active:text-foreground data-active:shadow-control"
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
                                hasWarn && !active ? "text-warn-fg" : "text-foreground",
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

            {(list.length > 0 || search !== "") && (
              <div className="relative">
                <Search
                  aria-hidden
                  className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜索原单号、计划号或券商编号"
                  aria-label="搜索原单"
                  className="h-7 pr-7 pl-8 text-2xs"
                />
                {search && (
                  <button
                    type="button"
                    aria-label="清空原单搜索"
                    onClick={() => setSearch("")}
                    className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </div>
            )}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            {initialLoading ? (
              <OrderListSkeleton />
            ) : visibleList.length > 0 ? (
              <ul ref={listRef}>
                {visibleList.map((o) => {
                  const [label, tone] = RECON[o.reconciliation];
                  const on = current?.order_id === o.order_id;
                  const uncertainSend = o.send_state === "possibly_sent";
                  const isSim = o.environment === "simulated";
                  const statusSummary = isSim
                    ? `${o.termination === "open" ? "模拟撮合中" : "模拟已终结"} · ${orderTerminationLabel(o)}`
                    : `${SEND_STATE[o.send_state]} · ${orderTerminationLabel(o)}`;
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
                          <EnvironmentPill environment={o.environment} />
                          <span className="font-mono text-xs font-semibold text-foreground">
                            {shortId(o.order_id, "O-")}
                          </span>
                          {!isSim && o.external_order_id && (
                            <span className="truncate rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
                              #{o.external_order_id}
                            </span>
                          )}
                          <Badge tone={tone} dot className="ml-auto">
                            {label}
                          </Badge>
                        </div>

                        <div className="mt-1.5 flex items-center justify-between gap-2 text-2xs">
                          <span
                            className={cn("truncate", uncertainSend ? "font-medium text-warn-fg" : "text-muted-foreground")}
                          >
                            {statusSummary}
                          </span>
                          {!isSim && o.cancel_state !== "none" && (
                            <span className="flex-none text-2xs text-faint">撤单 {CANCEL[o.cancel_state]}</span>
                          )}
                          {isSim && o.remaining_shares != null && o.remaining_shares > 0 && (
                            <span className="flex-none font-mono text-2xs text-faint">余 {shares(o.remaining_shares)} 股</span>
                          )}
                        </div>

                        <div className="mt-1 flex items-center justify-between text-2xs text-faint">
                          <span className="font-mono">计划 {shortId(o.plan_id, "P-")}</span>
                          <span className="font-mono">
                            成交 <b className="font-semibold text-foreground">{shares(o.filled_shares)}</b> 股
                            {o.filled_shares > 0 && (
                              <span className="ml-1 text-muted-foreground">· {yuan(o.filled_amount)}</span>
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
                title="原单列表读取失败"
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
                title="没有匹配的原单"
                description={`未找到包含「${search.trim()}」的原单编号、计划编号或券商编号`}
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
                    ? "尚无原单"
                    : filter === "open"
                      ? "没有未完成的原单"
                      : `没有${RECON[filter][0]}的原单`
                }
                description={
                  filter === "needs_evidence"
                    ? "当前没有需要人工补录券商证据的原单"
                    : filter === "all"
                      ? "在待处理页面确认交易计划生成原单后，将在此持续跟踪与核对"
                      : "可切换至「全部」浏览历史与在途原单"
                }
                action={
                  filter !== "all" ? (
                    <Button size="sm" variant="secondary" onClick={() => selectFilter("all")}>
                      查看全部原单
                    </Button>
                  ) : (
                    <ButtonLink href="#/pending" size="sm" variant="secondary" className="gap-1">
                      前往待处理
                      <ArrowUpRight className="size-3" />
                    </ButtonLink>
                  )
                }
              />
            )}
          </div>
        </Card>

        <div className="flex min-h-0 min-w-0 flex-col lg:h-full lg:overflow-y-auto lg:pr-0.5">
          {current ? (
            <OrderDetail
              key={current.order_id}
              order={current}
              unitMap={unitMap}
              offList={offList}
              onBackToList={() => selectFilter("all")}
              onChanged={() => void refreshAll()}
            />
          ) : selected && detail.loading ? (
            <OrderDetailSkeleton />
          ) : selected && detail.error ? (
            <Card className="flex flex-1 items-center justify-center">
              <EmptyState
                tone="warn"
                title={`无法读取原单 ${shortId(selected, "O-")}`}
                description={detail.error.problem.message}
                action={
                  <div className="flex items-center gap-2">
                    <Button size="sm" variant="secondary" onClick={() => void detail.refresh()}>
                      <RefreshCw />
                      重试读取
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => selectFilter("all")}>
                      浏览全部原单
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
                title="选择一个原单查看执行与核对明细"
                description="确认交易计划生成原单后，实盘可在此跟踪终端回报、按原身份查询或补录证据；模拟可查看实时撮合依据与余量状态"
                action={
                  <ButtonLink href="#/pending" variant="secondary">
                    前往待处理队列
                    <ArrowUpRight className="size-3.5" />
                  </ButtonLink>
                }
              />
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
