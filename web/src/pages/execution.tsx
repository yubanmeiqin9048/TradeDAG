/**
 * 执行与核对：
 * - 以单个 `GET /orders/summary` 聚合计数接口取代原先 4 个并发 `/orders` 分页轮询；
 * - 接入统一类型化路由、带驻留确认手感的 `RefreshButton`、原位反馈 `CopyableId` 与半屏自适应布局。
 */
import { ArrowUpRight, CheckCircle2, ClipboardCheck, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { api, type Unit } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tip } from "@/components/ui/tooltip";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, parseRoute } from "@/hooks/use-route";
import { shares, shortId, yuan } from "@/lib/format";
import { SEND_STATE } from "@/lib/labels";
import { cn } from "@/lib/utils";

import {
  CANCEL,
  Count,
  FILTER_META,
  FILTERS,
  ORDER_CHANGES,
  OrderDetailSkeleton,
  OrderListSkeleton,
  RECON,
  TERMINATION,
  type FilterKey,
} from "./execution/helpers";
import { OrderDetail } from "./execution/order-detail";

export function ExecutionPage({ orderId }: { orderId?: string } = {}) {
  const [selected, setSelected] = useState<string | undefined>(
    () => orderId ?? parseRoute(window.location.hash).orderId,
  );

  useEffect(() => {
    if (orderId !== undefined) {
      setSelected(orderId);
      return;
    }
    const onChange = () => setSelected(parseRoute(window.location.hash).orderId);
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, [orderId]);

  const [filter, setFilter] = useState<FilterKey>("all");
  const [search, setSearch] = useState("");

  const orders = usePoll(
    (s) => api.orders({ reconciliation: filter === "all" ? undefined : filter, limit: 200 }, s),
    [filter],
    ORDER_CHANGES,
  );
  const summary = usePoll((s) => api.orderSummary(s), [], ORDER_CHANGES);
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

  // 优先使用 /orders/summary 单次聚合计数；单测仅打桩 api.orders 时从当前全量页回退推导。
  const derivedCounts = useMemo(() => {
    if (filter !== "all" || !orders.data) return null;
    const allItems = orders.data.items;
    return {
      all: orders.data.total,
      needs_evidence: allItems.filter((o) => o.reconciliation === "needs_evidence").length,
      tracking: allItems.filter((o) => o.reconciliation === "tracking").length,
      reconciled: allItems.filter((o) => o.reconciliation === "reconciled").length,
      possibly_sent: allItems.filter((o) => o.reconciliation === "tracking" && o.send_state === "possibly_sent").length,
    };
  }, [filter, orders.data]);

  const sum = summary.data;
  const counts: Record<FilterKey, number | undefined> = {
    needs_evidence:
      sum?.needs_evidence ?? (filter === "needs_evidence" ? orders.data?.total : derivedCounts?.needs_evidence),
    tracking: sum?.tracking ?? (filter === "tracking" ? orders.data?.total : derivedCounts?.tracking),
    reconciled: sum?.reconciled ?? (filter === "reconciled" ? orders.data?.total : derivedCounts?.reconciled),
    all: sum?.total ?? (filter === "all" ? orders.data?.total : undefined),
  };
  const possiblySentCount = sum?.possibly_sent ?? derivedCounts?.possibly_sent ?? 0;

  const refreshAll = () =>
    Promise.all([orders.reload(), summary.reload(), detail.reload()]).then(([ok]) => ok);

  const selectFilter = (next: FilterKey) => {
    setFilter(next);
    setSelected(undefined);
    navigateHash("#/execution");
  };

  const selectOrder = (nextId: string) => {
    setSelected(nextId);
    navigateHash(`#/execution/orders/${encodeURIComponent(nextId)}`);
  };

  const initialLoading = orders.loading && !orders.data;

  return (
    <div className="flex h-full min-h-[560px] flex-col gap-3 overflow-hidden px-5 py-4">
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

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-y-auto lg:grid-cols-[324px_minmax(0,1fr)] lg:overflow-hidden">
        <Card className="flex min-h-[260px] flex-col overflow-hidden lg:h-full lg:min-h-0">
          <CardHeader
            title={
              <>
                原单
                <Count n={orders.data?.total ?? 0} />
              </>
            }
            hint="结果未知不重发，只按原身份查询"
            aside={
              <RefreshButton
                tip="刷新原单列表"
                aria-label="刷新原单列表"
                refreshing={orders.refreshing || summary.refreshing}
                onRefresh={refreshAll}
              />
            }
          />

          <div className="flex-none border-b border-border-soft p-2">
            <Tabs value={filter} onValueChange={(next) => selectFilter(next as FilterKey)}>
              <TabsList
                aria-label="原单核对状态筛选"
                className="grid w-full grid-cols-4 gap-1.5 rounded-none bg-transparent p-0"
              >
                {FILTERS.map((f) => {
                  const active = filter === f;
                  const c = counts[f];
                  const meta = FILTER_META[f];
                  const Icon = meta.icon;
                  const hasWarn =
                    (f === "needs_evidence" && (c ?? 0) > 0) || (f === "tracking" && possiblySentCount > 0);
                  const iconAccent = active
                    ? "text-info"
                    : hasWarn
                      ? "text-warn-fg"
                      : f === "tracking" && (c ?? 0) > 0
                        ? "text-info"
                        : f === "reconciled"
                          ? "text-ok-fg"
                          : "text-faint";
                  const tipText =
                    f === "tracking" && possiblySentCount > 0
                      ? `${meta.hint} · 其中 ${possiblySentCount} 笔发送结果未知`
                      : meta.hint;
                  const countLoading = summary.loading && !sum && orders.loading && !orders.data && c === undefined;

                  return (
                    <Tip key={f} content={tipText}>
                      <TabsTrigger
                        value={f}
                        className="relative flex flex-col items-center justify-center gap-0.5 rounded-md border border-border-soft bg-inset/45 px-1 py-1.5 text-muted-foreground hover:border-border hover:bg-overlay/[.03] hover:text-foreground data-[state=active]:border-primary/45 data-[state=active]:bg-primary/[.07] data-[state=active]:text-foreground data-[state=active]:ring-1 data-[state=active]:ring-primary/20 data-[state=active]:ring-inset"
                      >
                        {f === "tracking" && possiblySentCount > 0 && (
                          <i aria-hidden className="absolute top-1 right-1 size-1.5 rounded-full bg-warn" />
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
              <div className="relative mt-2">
                <Search
                  aria-hidden
                  className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜索原单号、计划号或券商编号"
                  aria-label="搜索原单"
                  className="h-7 bg-inset/60 pr-7 pl-8 text-2xs"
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
              <ul>
                {visibleList.map((o) => {
                  const [label, tone] = RECON[o.reconciliation];
                  const on = current?.order_id === o.order_id;
                  const uncertainSend = o.send_state === "possibly_sent";
                  return (
                    <li key={o.order_id}>
                      <button
                        type="button"
                        onClick={() => selectOrder(o.order_id)}
                        aria-current={on || undefined}
                        className={cn(
                          "block w-full border-b border-border-soft px-3.5 py-2.5 text-left transition-colors hover:bg-overlay/[.025]",
                          on && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
                        )}
                      >
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono text-xs font-semibold text-foreground">
                            {shortId(o.order_id, "O-")}
                          </span>
                          {o.external_order_id && (
                            <span className="truncate rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
                              #{o.external_order_id}
                            </span>
                          )}
                          <Badge tone={tone} dot={o.reconciliation !== "reconciled"} className="ml-auto">
                            {label}
                          </Badge>
                        </div>

                        <div className="mt-1.5 flex items-center justify-between gap-2 text-2xs">
                          <span
                            className={cn("truncate", uncertainSend ? "font-medium text-warn-fg" : "text-muted-foreground")}
                          >
                            {SEND_STATE[o.send_state]} · {TERMINATION[o.termination]}
                          </span>
                          {o.cancel_state !== "none" && (
                            <span className="flex-none text-2xs text-faint">撤单 {CANCEL[o.cancel_state]}</span>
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
                title={filter === "all" ? "尚无原单" : `没有${RECON[filter][0]}的原单`}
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
                    <a
                      href="#/pending"
                      className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-secondary px-2.5 text-2xs font-medium text-body hover:bg-accent"
                    >
                      前往待处理
                      <ArrowUpRight className="size-3" />
                    </a>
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
                description="确认交易计划生成原单后，可在此跟踪终端回报、按原身份查询、请求撤单或补录券商证据"
                action={
                  <a
                    href="#/pending"
                    className="inline-flex h-8 items-center gap-1.5 rounded-md border border-border bg-secondary px-3 text-xs font-medium text-body hover:bg-accent"
                  >
                    前往待处理队列
                    <ArrowUpRight className="size-3.5" />
                  </a>
                }
              />
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
