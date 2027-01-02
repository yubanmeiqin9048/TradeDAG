import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { ArrowUpRight, Receipt, RefreshCw, Search, X } from "lucide-react";
import { useMemo, useState } from "react";

import { queryKeys, unitsPageQueryOptions, workflowsPageQueryOptions } from "@/shared/api/queries";
import { api, type FillRecord, type FillSortKey, type Unit, type Workflow } from "@/shared/api/resources";
import { EnvironmentFilterControl } from "@/shared/components/environment-filter";
import { PeekLink } from "@/shared/components/quick-peek";
import { SecurityLabel, securityText } from "@/shared/components/security-label";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Button, ButtonLink } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { CopyableId } from "@/shared/ui/copy-button";
import { CountBadge } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Skeleton } from "@/shared/ui/skeleton";
import { DataTable, DataTableBody, DataTableHead, DataTableHeader, nextSortState, SortableHead, type SortOrder } from "@/shared/ui/table";
import { Tip } from "@/shared/ui/tooltip";
import { useEnvironmentFilter } from "@/shared/hooks/use-environment-filter";
import { beijingDateTime, formatPrice, shares, shortId, yuan } from "@/shared/lib/format";
import { ENVIRONMENT_LABEL, SIDE } from "@/shared/lib/labels";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { useOrigin } from "@/shared/lib/return-link";
import { cn } from "@/shared/lib/utils";

const FILL_TOPICS = ["orders", "account"] as const;

export function FillsPage() {
  const navigate = useNavigate({ from: "/fills" });
  const query = useSearch({ from: "/fills" });
  const { filter, environment, setFilter } = useEnvironmentFilter(query.env);
  const { unit_id: unitFilter, cycle_id: cycleFilter, order_id: orderFilter } = query;

  const [search, setSearch] = useState("");
  const [sortState, setSortState] = useState<{ sort: FillSortKey; order: SortOrder }>({
    sort: "time",
    order: "desc",
  });
  const { page, pageSize, offset, setPage, setPageSize, resetPage } = usePagination({
    initialPageSize: 50,
    resetDeps: [environment, unitFilter, cycleFilter, orderFilter, sortState.sort, sortState.order],
  });

  const toggleSort = (col: FillSortKey) => {
    setSortState((curr) => nextSortState(curr, col, "desc"));
  };

  const fillsParams = {
    offset,
    limit: pageSize,
    environment,
    unit_id: unitFilter,
    cycle_id: cycleFilter,
    order_id: orderFilter,
    sort: sortState.sort,
    order: sortState.order,
  };
  const fills = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.fills.list(fillsParams),
      queryFn: (signal) => api.fillsList(fillsParams, signal),
      topics: FILL_TOPICS,
    }),
    placeholderData: keepPreviousData,
  });
  const units = useQuery(unitsPageQueryOptions({ limit: 200 }));
  const workflows = useQuery(workflowsPageQueryOptions({ limit: 200 }));

  const unitMap = useMemo(
    () => new Map<string, Unit>((units.data?.items ?? []).map((u) => [u.unit_id, u])),
    [units.data],
  );
  const wfMap = useMemo(
    () => new Map<string, Workflow>((workflows.data?.items ?? []).map((w) => [w.workflow_id, w])),
    [workflows.data],
  );

  const items = fills.data?.items ?? [];
  const total = fills.data?.total ?? 0;
  const keyword = search.trim().toLowerCase();

  const visibleItems = useMemo(() => {
    if (!keyword) return items;
    return items.filter((item) => {
      const unitName = unitMap.get(item.position.unit_id)?.config.name ?? item.position.unit_id;
      const wfName = wfMap.get(item.workflow_id)?.name ?? item.workflow_id;
      const hay = `${securityText(item.position.security)} ${unitName} ${wfName} ${ENVIRONMENT_LABEL[item.environment]} ${SIDE[item.side]} ${item.order_id} ${item.fill_id} ${item.broker_fill_id} ${item.cycle_id ?? ""}`.toLowerCase();
      return hay.includes(keyword);
    });
  }, [items, keyword, unitMap, wfMap]);

  const hasScopedQuery = Boolean(unitFilter || cycleFilter || orderFilter);
  const clearScopedQuery = () => {
    resetPage();
    void navigate({ search: { env: query.env, from: query.from }, replace: true });
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-hidden px-3 py-3 sm:px-5 sm:py-4">
      {fills.error && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          action={
            <Button size="sm" variant="secondary" onClick={() => void fills.refetch()}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          成交记录读取失败（{fills.error.problem.message}），当前显示上次成功结果。
        </Banner>
      )}

      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <CardHeader
          title={
            <>
              成交记录
              {fills.data && <CountBadge value={total} />}
            </>
          }
          hint="工作台已入账成交，按入账倒序排列；实盘外部人工成交请前往「未分配资产」查看"
          aside={
            <div className="flex flex-wrap items-center gap-2">
              {filter !== "simulated" && (
                <ButtonLink to="/units/unassigned" size="sm" variant="ghost" className="gap-1">
                  实盘人工成交
                  <ArrowUpRight className="size-3" />
                </ButtonLink>
              )}
              <RefreshButton
                tip="刷新成交记录"
                aria-label="刷新成交记录"
                refreshing={fills.isRefetching}
                onRefresh={() => refetchAll(fills)}
              />
            </div>
          }
        />

        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-overlay/[.018] px-4 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <EnvironmentFilterControl value={filter} onChange={setFilter} size="compact" />
            {hasScopedQuery && (
              <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                {unitFilter && (
                  <Badge tone="ok">
                    单元：{unitMap.get(unitFilter)?.config.name ?? shortId(unitFilter, "U-")}
                  </Badge>
                )}
                {cycleFilter && (
                  <Badge tone="ok">周期：{shortId(cycleFilter, "C-")}</Badge>
                )}
                {orderFilter && (
                  <Badge tone="mute">原单：{shortId(orderFilter, "O-")}</Badge>
                )}
                <Button size="sm" variant="ghost" className="h-6 px-2 text-2xs" onClick={clearScopedQuery}>
                  <X className="size-3" />
                  清除范围
                </Button>
              </div>
            )}
          </div>

          <div className="relative w-full sm:w-56">
            <Search
              aria-hidden
              className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
            />
            <Input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索证券、单元、原单或成交号"
              aria-label="搜索成交记录"
              className="h-7 bg-card pr-7 pl-8 text-2xs"
            />
            {search && (
              <button
                type="button"
                aria-label="清空成交搜索"
                onClick={() => setSearch("")}
                className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
              >
                <X className="size-3" />
              </button>
            )}
          </div>
        </div>

        {fills.isPending && !fills.data ? (
          <div className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-auto p-4">
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-5/6" />
          </div>
        ) : visibleItems.length > 0 ? (
          <DataTable containerClassName="min-h-0 flex-1 overflow-auto">
              <DataTableHeader className="z-20">
                <tr>
                  <SortableHead
                    active={sortState.sort === "time"}
                    order={sortState.order}
                    onSort={() => toggleSort("time")}
                    className="sticky left-0 z-20 bg-table-head"
                  >
                    成交时间 / 交易日
                  </SortableHead>
                  <DataTableHead>类型与交易单元</DataTableHead>
                  <DataTableHead>证券 / 方向</DataTableHead>
                  <SortableHead
                    numeric
                    active={sortState.sort === "price"}
                    order={sortState.order}
                    onSort={() => toggleSort("price")}
                  >
                    成交价（元）
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={sortState.sort === "shares"}
                    order={sortState.order}
                    onSort={() => toggleSort("shares")}
                  >
                    股数
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={sortState.sort === "amount"}
                    order={sortState.order}
                    onSort={() => toggleSort("amount")}
                  >
                    成交金额（元）
                  </SortableHead>
                  <DataTableHead numeric>费用（元）</DataTableHead>
                  <DataTableHead>追溯</DataTableHead>
                </tr>
              </DataTableHeader>
              <DataTableBody>
                {visibleItems.map((record) => (
                  <FillRow
                    key={record.fill_id}
                    record={record}
                    unitName={unitMap.get(record.position.unit_id)?.config.name ?? shortId(record.position.unit_id, "U-")}
                    wfName={wfMap.get(record.workflow_id)?.name ?? shortId(record.workflow_id, "W-")}
                  />
                ))}
            </DataTableBody>
          </DataTable>
        ) : (
          <div className="min-h-0 flex-1 overflow-auto">
            {keyword ? (
              <EmptyState
                compact
                icon={Search}
                title="没有匹配的成交记录"
                description={`当前页未找到包含「${search.trim()}」的成交记录`}
                className="min-h-full"
                action={
                  <Button size="sm" variant="secondary" onClick={() => setSearch("")}>
                    清空搜索
                  </Button>
                }
              />
            ) : (
              <EmptyState
                icon={Receipt}
                title="暂无成交记录"
                description={
                  filter === "simulated"
                    ? "当前筛选范围内尚无模拟成交；模拟委托按实时盘口或集合竞价撮合后将立即记录于此"
                    : filter === "live"
                      ? "当前筛选范围内尚无已核对入账的实盘工作台成交"
                      : "实盘核对入账或模拟撮合成交后，完整记录与费用将汇总于此"
                }
                className="min-h-full"
                action={
                  hasScopedQuery ? (
                    <Button size="sm" variant="secondary" onClick={clearScopedQuery}>
                      查看全部成交
                    </Button>
                  ) : (
                    <ButtonLink to="/execution" size="sm" variant="secondary" className="gap-1">
                      查看委托记录
                      <ArrowUpRight className="size-3" />
                    </ButtonLink>
                  )
                }
              />
            )}
          </div>
        )}

        {fills.data && (
          <PaginationBar
            className="flex-none"
            page={page}
            pageSize={pageSize}
            total={total}
            itemCount={items.length}
            onPageChange={setPage}
            onPageSizeChange={setPageSize}
            pageSizeOptions={[20, 50, 100]}
          />
        )}
      </Card>
    </div>
  );
}

function FillRow({
  record,
  unitName,
  wfName,
}: {
  record: FillRecord;
  unitName: string;
  wfName: string;
}) {
  const origin = useOrigin();
  const isSimulated = record.environment === "simulated";
  return (
    <tr className="group/row transition-colors hover:bg-overlay/[.02] [&>td]:px-3.5 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5">
      <td className="sticky left-0 z-10 whitespace-nowrap bg-card transition-colors group-hover/row:bg-table-row-hover">
        <div className="font-mono text-foreground">
          {record.filled_at ? beijingDateTime(record.filled_at) : record.trading_date}
        </div>
        <div className="mt-0.5 flex items-center gap-1.5 font-mono text-2xs text-faint">
          {record.filled_at && <span>{record.trading_date}</span>}
          <CopyableId
            value={isSimulated ? record.fill_id : record.broker_fill_id || record.fill_id}
            label="成交编号"
            display={isSimulated ? shortId(record.fill_id, "F-") : record.broker_fill_id || shortId(record.fill_id, "F-")}
          />
        </div>
      </td>
      <td>
        <div className="flex flex-wrap items-center gap-1.5">
          <EnvironmentPill environment={record.environment} />
          <PeekLink
            target={{ kind: "unit", id: record.position.unit_id }}
            className="font-medium text-foreground transition-colors hover:underline"
          >
            {unitName}
          </PeekLink>
        </div>
        {record.cycle_id && (
          <div className="mt-0.5 font-mono text-2xs text-faint">
            周期 {shortId(record.cycle_id, "C-")}
          </div>
        )}
      </td>
      <td className="whitespace-nowrap">
        <div className="inline-flex items-center gap-1.5">
          <SecurityLabel security={record.position.security} />
          <span
            className={cn(
              "inline-flex h-[18px] items-center rounded border px-1.5 text-2xs font-semibold",
              record.side === "buy"
                ? "border-buy/25 bg-buy/10 text-buy-fg"
                : "border-sell/25 bg-sell/10 text-sell-fg",
            )}
          >
            {SIDE[record.side]}
          </span>
        </div>
      </td>
      <td className="text-right font-mono tabular-nums text-body">{formatPrice(record.price, record.position.security)}</td>
      <td className="text-right font-mono tabular-nums font-medium text-foreground">{shares(record.shares)}</td>
      <td className="text-right font-mono tabular-nums font-medium text-foreground">{yuan(record.amount)}</td>
      <td className="text-right font-mono tabular-nums text-muted-foreground">{yuan(record.fee)}</td>
      <td>
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs">
          <Tip content={`原单 ${record.order_id}`}>
            <PeekLink
              target={{ kind: "order", id: record.order_id }}
              className="inline-flex items-center gap-0.5 font-mono text-foreground hover:underline"
            >
              {shortId(record.order_id, "O-")}
              <ArrowUpRight className="size-3" />
            </PeekLink>
          </Tip>
          <PeekLink
            target={{ kind: "plan", id: record.plan_id }}
            className="font-mono text-muted-foreground hover:text-foreground hover:underline"
          >
            {shortId(record.plan_id, "P-")}
          </PeekLink>
          <Link
            to="/workflows/$workflowId/runs/$runId" params={{ workflowId: record.workflow_id, runId: record.run_id }} search={{ from: origin }}
            className="truncate text-muted-foreground hover:text-foreground hover:underline"
          >
            {wfName} · {record.main_node_id}
          </Link>
        </div>
      </td>
    </tr>
  );
}
