/**
 * 全局成交记录页（`#/fills`）：
 * - 共用全站「全部 / 实盘 / 模拟」筛选并跨页持久化；
 * - 对接 `GET /api/workbench/fills`，按后端完整筛选范围分页展示成交时间、单元、环境、证券、方向、成交价、股数、金额与费用；
 * - 每条成交可沿原单、固定计划、批次、工作流轮次与模拟周期完整追溯，实盘外部人工成交保持独立在「未分配资产」展示。
 */
import { ArrowUpRight, Receipt, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { api, type FillRecord, type Unit, type Workflow } from "@/api/resources";
import { EnvironmentFilterControl } from "@/components/environment-filter";
import { PeekLink } from "@/components/quick-peek";
import { SecurityLabel, securityText } from "@/components/security-label";
import { EnvironmentPill } from "@/components/environment-pill";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button, ButtonLink } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { CopyableId } from "@/components/ui/copy-button";
import { CountBadge } from "@/components/ui/count-badge";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tip } from "@/components/ui/tooltip";
import { useEnvironmentFilter } from "@/hooks/use-environment-filter";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, useRoute } from "@/hooks/use-route";
import { beijingDateTime, decimal, shares, shortId, yuan } from "@/lib/format";
import { ENVIRONMENT_LABEL, SIDE } from "@/lib/labels";
import { linkFrom } from "@/lib/return-link";
import { cn } from "@/lib/utils";

const PAGE_SIZE = 50;
const FILL_CHANGES = { topics: ["orders", "account"] } as const;

export function FillsPage({
  unitId: propUnitId,
  cycleId: propCycleId,
  orderId: propOrderId,
}: {
  unitId?: string;
  cycleId?: string;
  orderId?: string;
} = {}) {
  const route = useRoute();
  const { filter, environment, setFilter } = useEnvironmentFilter(route.filterEnv);
  const unitFilter = propUnitId ?? route.filterUnitId;
  const cycleFilter = propCycleId ?? route.filterCycleId;
  const orderFilter = propOrderId ?? route.filterOrderId;

  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");

  useEffect(() => {
    setOffset(0);
  }, [environment, unitFilter, cycleFilter, orderFilter]);

  const fills = usePoll(
    (signal) =>
      api.fillsList(
        {
          offset,
          limit: PAGE_SIZE,
          environment,
          unit_id: unitFilter,
          cycle_id: cycleFilter,
          order_id: orderFilter,
        },
        signal,
      ),
    [offset, environment, unitFilter, cycleFilter, orderFilter],
    FILL_CHANGES,
  );
  const units = usePoll((signal) => api.units({ limit: 200 }, signal), [], { topics: ["account"] });
  const workflows = usePoll((signal) => api.workflows({ limit: 200 }, signal), [], { topics: ["workflows"] });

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
    setOffset(0);
    navigateHash("#/fills");
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-hidden px-5 py-4">
      {fills.error && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          action={
            <Button size="sm" variant="secondary" onClick={() => void fills.reload()}>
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
                <ButtonLink href="#/units/unassigned" size="sm" variant="ghost" className="gap-1">
                  实盘人工成交
                  <ArrowUpRight className="size-3" />
                </ButtonLink>
              )}
              <RefreshButton
                tip="刷新成交记录"
                aria-label="刷新成交记录"
                refreshing={fills.refreshing}
                onRefresh={() => fills.reload()}
              />
            </div>
          }
        />

        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/45 px-4 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <EnvironmentFilterControl value={filter} onChange={setFilter} size="compact" />
            {hasScopedQuery && (
              <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                {unitFilter && (
                  <Badge tone="live">
                    单元：{unitMap.get(unitFilter)?.config.name ?? shortId(unitFilter, "U-")}
                  </Badge>
                )}
                {cycleFilter && (
                  <Badge tone="warn">周期：{shortId(cycleFilter, "C-")}</Badge>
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

          <div className="relative w-56">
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

        <div className="min-h-0 flex-1 overflow-auto">
          {fills.loading && !fills.data ? (
            <div className="flex flex-col gap-2.5 p-4">
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-5/6" />
            </div>
          ) : visibleItems.length > 0 ? (
            <table className="w-full border-collapse text-xs">
              <thead className="sticky top-0 z-10 bg-card shadow-[inset_0_-1px_0_var(--border)]">
                <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:bg-overlay/[.02] [&>th]:px-3.5 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
                  <th>成交时间 / 交易日</th>
                  <th>类型与交易单元</th>
                  <th>证券 / 方向</th>
                  <th className="text-right">成交价（元）</th>
                  <th className="text-right">股数</th>
                  <th className="text-right">成交金额（元）</th>
                  <th className="text-right">费用（元）</th>
                  <th>追溯</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-soft">
                {visibleItems.map((record) => (
                  <FillRow
                    key={record.fill_id}
                    record={record}
                    unitName={unitMap.get(record.position.unit_id)?.config.name ?? shortId(record.position.unit_id, "U-")}
                    wfName={wfMap.get(record.workflow_id)?.name ?? shortId(record.workflow_id, "W-")}
                  />
                ))}
              </tbody>
            </table>
          ) : keyword ? (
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
                  <ButtonLink href="#/execution" size="sm" variant="secondary" className="gap-1">
                    查看原单与核对
                    <ArrowUpRight className="size-3" />
                  </ButtonLink>
                )
              }
            />
          )}
        </div>

        {fills.data && (total > 0 || offset > 0) && (
          <div className="flex flex-none items-center justify-between border-t border-border-soft bg-inset/40 px-5 py-2.5 text-2xs text-faint">
            <span>
              第 <b className="font-mono font-medium text-body">{total === 0 ? 0 : offset + 1}</b>–
              <b className="font-mono font-medium text-body">{Math.min(offset + items.length, total)}</b> 条，共{" "}
              <b className="font-mono font-medium text-body">{total}</b> 条
            </span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
                上一页
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={offset + PAGE_SIZE >= total}
                onClick={() => setOffset(offset + PAGE_SIZE)}
              >
                下一页
              </Button>
            </div>
          </div>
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
  const isSimulated = record.environment === "simulated";
  return (
    <tr className="transition-colors hover:bg-overlay/[.02] [&>td]:px-3.5 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5">
      <td className="whitespace-nowrap">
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
            fallbackHref={`#/units/${encodeURIComponent(record.position.unit_id)}`}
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
      <td className="text-right font-mono tabular-nums text-body">{decimal(record.price)}</td>
      <td className="text-right font-mono tabular-nums font-medium text-foreground">{shares(record.shares)}</td>
      <td className="text-right font-mono tabular-nums font-medium text-foreground">{yuan(record.amount)}</td>
      <td className="text-right font-mono tabular-nums text-muted-foreground">{yuan(record.fee)}</td>
      <td>
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs">
          <Tip content={`原单 ${record.order_id}`}>
            <PeekLink
              target={{ kind: "order", id: record.order_id }}
              fallbackHref={`#/execution/orders/${encodeURIComponent(record.order_id)}`}
              className="inline-flex items-center gap-0.5 font-mono text-foreground hover:underline"
            >
              {shortId(record.order_id, "O-")}
              <ArrowUpRight className="size-3" />
            </PeekLink>
          </Tip>
          <PeekLink
            target={{ kind: "plan", id: record.plan_id }}
            fallbackHref={`#/pending/plans/${encodeURIComponent(record.plan_id)}`}
            className="font-mono text-muted-foreground hover:text-foreground hover:underline"
          >
            {shortId(record.plan_id, "P-")}
          </PeekLink>
          <a
            href={linkFrom(`#/workflows/${encodeURIComponent(record.workflow_id)}/runs/${encodeURIComponent(record.run_id)}`)}
            className="truncate text-muted-foreground hover:text-foreground hover:underline"
          >
            {wfName} · {record.main_node_id}
          </a>
        </div>
      </td>
    </tr>
  );
}
