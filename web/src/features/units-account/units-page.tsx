import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMatch, useNavigate, useSearch } from "@tanstack/react-router";
import { Layers, Plus, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { ACCOUNT_TOPICS, allUnitsQueryOptions, queryKeys } from "@/shared/api/queries";
import { api, type Unit } from "@/shared/api/resources";
import { EnvironmentFilterControl } from "@/shared/components/environment-filter";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { Checkbox } from "@/shared/ui/checkbox";
import { CountBadge } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { Label } from "@/shared/ui/label";
import { Progress } from "@/shared/ui/progress";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/shared/ui/sheet";
import { Skeleton } from "@/shared/ui/skeleton";
import { toast } from "@/shared/ui/toast";
import { Tip } from "@/shared/ui/tooltip";
import { useEnvironmentFilter } from "@/shared/hooks/use-environment-filter";
import { useMediaQuery } from "@/shared/hooks/use-media-query";
import type { UnitsTab } from "@/shared/lib/workspaces";
import { isPositiveDecimal, sumDecimal } from "@/shared/lib/decimal";
import { shortId, yuan } from "@/shared/lib/format";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

import { ExternalTrades, FeeCard, UnassignedDetail } from "./account-panels";
import { AccountStrip } from "./account-strip";
import { AllocationSheet } from "./allocation-sheet";
import {
  NEW_LOT,
  formatPositionLimitPct,
  resolveUnitPositionLimit,
  type AllocationPreset,
} from "./shared";
import { UnitConfigDialog, UnitDetail } from "./unit-detail";

function isListOrPageShortcutTarget(target: Element | null, list: HTMLElement | null): boolean {
  return Boolean(target && list?.contains(target)) || target === document.body || target === document.documentElement;
}

function hasOpenModalDialog(): boolean {
  return Boolean(document.querySelector('[role="alertdialog"], [role="dialog"]'));
}

export function UnitsPage({
  tab,
  embedded = false,
}: {
  tab?: UnitsTab;
  embedded?: boolean;
} = {}) {
  const navigate = useNavigate();
  const query = useSearch({ from: "/units" });
  const { filter, environment, setFilter } = useEnvironmentFilter(query.env, "/units");
  const unitId = useMatch({ from: "/units/$unitId", shouldThrow: false })?.params.unitId;
  const unassignedTab = useMatch({ from: "/units/unassigned", shouldThrow: false });
  const feeTab = useMatch({ from: "/units/fee-rule", shouldThrow: false });
  const activeTab = tab ?? (unassignedTab ? "unassigned" : feeTab ? "fee-rule" : "units");
  const units = useQuery({
    ...allUnitsQueryOptions(environment),
    placeholderData: keepPreviousData,
  });
  const account = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.account.snapshot,
      queryFn: (s) => api.account(s),
      topics: ACCOUNT_TOPICS,
    }),
  );
  const unassigned = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.account.unassigned,
      queryFn: (s) => api.unassigned(s),
      topics: ACCOUNT_TOPICS,
    }),
  );
  const feeSummaryNeeded = !embedded || activeTab === "fee-rule";
  const fee = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.account.feeRule,
      queryFn: (s) => api.feeRule(s),
      topics: ACCOUNT_TOPICS,
      enabled: feeSummaryNeeded,
    }),
  );

  const [createOpen, setCreateOpen] = useState(false);
  const [copyFrom, setCopyFrom] = useState<Unit>();
  const [showArchived, setShowArchived] = useState(false);
  const [search, setSearch] = useState("");
  const [allocationSheet, setAllocationSheet] = useState<AllocationPreset | null>(null);
  const [allocationEpoch, setAllocationEpoch] = useState(0);
  const compact = useMediaQuery("(max-width: 899px)");
  const [detailOpen, setDetailOpen] = useState(Boolean(unitId));
  const prevCompact = useRef(compact);
  const prevUnitId = useRef(unitId);

  useEffect(() => {
    const enteredCompact = !prevCompact.current && compact;
    const unitIdChanged = prevUnitId.current !== unitId;
    prevCompact.current = compact;
    prevUnitId.current = unitId;
    if (!unitId) {
      setDetailOpen(false);
      return;
    }
    if (compact && (unitIdChanged || enteredCompact)) {
      setDetailOpen(true);
    }
  }, [compact, unitId]);

  const all = units.data?.items ?? [];
  const live = all.filter((u) => u.environment === "live");
  const activeUnits = live.filter((u) => !u.archived);
  const matching = all.filter((u) => filter === "all" || u.environment === filter);
  const archivedCount = matching.filter((u) => u.archived).length;
  const visible = matching.filter((u) => showArchived || !u.archived);

  const keyword = search.trim().toLowerCase();
  const list = useMemo(() => {
    if (!keyword) return visible;
    return visible.filter((u) => {
      const hay = `${u.config.name} ${u.unit_id} ${shortId(u.unit_id, "U-")}`.toLowerCase();
      return hay.includes(keyword);
    });
  }, [visible, keyword]);

  const viewingUnassigned = activeTab === "unassigned";
  const viewingFee = activeTab === "fee-rule";
  const current =
    viewingUnassigned || viewingFee
      ? undefined
      : (list.find((u) => u.unit_id === unitId) ?? list[0]);

  const feeMissing = !fee.data && fee.error?.problem.code === "missing_input";

  const totalOccupied = visible.reduce((n, u) => n + u.occupied_holding_quota, 0);
  const totalMax = visible.reduce((n, u) => n + u.config.max_holdings, 0);
  const cashLabel = filter === "simulated" ? "模拟现金" : "实盘现金";
  const totalUnitCash = sumDecimal(visible.filter((u) => filter !== "all" || u.environment === "live").map((u) => u.cash));

  const switchTab = (next: UnitsTab) => {
    void navigate({ to: next === "units" ? "/units" : `/units/${next}`, search: query });
  };

  const selectUnit = (id: string, env = query.env) => {
    void navigate({ to: "/units/$unitId", params: { unitId: id }, search: { ...query, env }, replace: true });
    if (compact) setDetailOpen(true);
  };

  const listRef = useRef<HTMLUListElement>(null);
  useEffect(() => {
    if (viewingUnassigned || viewingFee) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const target = event.target instanceof Element ? event.target : document.activeElement;
      const inList = Boolean(target && listRef.current?.contains(target));
      if (!isListOrPageShortcutTarget(target, listRef.current)) return;
      if (hasOpenModalDialog()) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (list.length === 0) return;
        event.preventDefault();
        const idx = list.findIndex((u) => u.unit_id === current?.unit_id);
        const nextIdx = event.key === "ArrowDown" ? Math.min(list.length - 1, idx + 1) : Math.max(0, idx - 1);
        const next = list[nextIdx];
        if (!next) return;
        selectUnit(next.unit_id);
        if (inList) listRef.current?.querySelectorAll("button")[nextIdx]?.focus();
      } else if (event.key === "Escape" && unitId) {
        void navigate({ to: "/units", search: query, replace: true });
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  const openAllocate = (preset: AllocationPreset) => {
    setAllocationSheet(preset);
  };

  const accountStrip = (
    <AccountStrip
      account={account}
      unassigned={unassigned}
      viewingUnassigned={viewingUnassigned}
      onViewUnassigned={() => switchTab("unassigned")}
      onRefreshed={() => void units.refetch()}
    />
  );

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden">
      {viewingUnassigned ? (
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto bg-inset/40 p-3 sm:p-4 dark:bg-background">
          {accountStrip}
          <UnassignedDetail
            account={account}
            unassigned={unassigned}
            canAllocate={activeUnits.length > 0}
            onAllocateAll={() => openAllocate({ unitId: activeUnits[0]?.unit_id })}
            onAllocateHolding={(h) =>
              openAllocate({
                unitId: activeUnits[0]?.unit_id,
                initialLots: [
                  {
                    ...NEW_LOT,
                    market: h.security.market as "SH" | "SZ",
                    code: h.security.code,
                    shares: String(h.shares),
                  },
                ],
              })
            }
          />
          <ExternalTrades units={live} />
        </div>
      ) : viewingFee ? (
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto bg-inset/40 p-3 sm:p-4 dark:bg-background">
          {accountStrip}
          {fee.data || feeMissing ? (
            <FeeCard key={JSON.stringify(fee.data ?? null)} rule={fee.data} onSaved={() => void fee.refetch()} />
          ) : fee.isPending ? (
            <Card className="mx-auto w-full max-w-4xl shrink-0 overflow-hidden">
              <CardHeader title="A 股交易费用" hint="实盘统一费率与虚拟单元初始费率" />
              <div className="grid grid-cols-2 gap-4 p-4">
                <Skeleton className="h-24 w-full rounded-lg" />
                <Skeleton className="h-24 w-full rounded-lg" />
                <Skeleton className="h-24 w-full rounded-lg" />
                <Skeleton className="h-24 w-full rounded-lg" />
              </div>
            </Card>
          ) : (
            <Card className="mx-auto w-full max-w-4xl">
              <CardHeader title="A 股交易费用" />
              <EmptyState
                compact
                tone="warn"
                title="A 股交易费用读取失败"
                description={fee.error?.problem.message ?? "请稍后重试"}
                action={
                  <Button size="sm" variant="secondary" onClick={() => void fee.refetch()}>
                    <RefreshCw />
                    重新读取
                  </Button>
                }
              />
            </Card>
          )}
        </div>
      ) : (
        <div
          className={
            compact
              ? "flex min-h-0 flex-1 flex-col overflow-y-auto bg-background"
              : "grid min-h-0 flex-1 grid-cols-[296px_minmax(0,1fr)] overflow-hidden xl:grid-cols-[324px_minmax(0,1fr)]"
          }
        >
          {compact && (
            <div className="flex-none border-b border-border-soft bg-inset/40 p-3 dark:bg-background">
              {accountStrip}
            </div>
          )}

          <section
            className={
              compact
                ? "flex min-h-[360px] flex-1 flex-col overflow-hidden bg-background"
                : "flex h-full min-h-0 flex-col overflow-hidden border-r border-border-soft bg-background"
            }
          >
            <CardHeader
              title={
                <>
                  <span>单元列表</span>
                  <CountBadge value={visible.length} />
                </>
              }
              aside={
                <div className="flex items-center gap-1.5">
                  <RefreshButton
                    tip="刷新交易单元"
                    aria-label="刷新交易单元"
                    refreshing={units.isRefetching}
                    onRefresh={() => void units.refetch()}
                  />
                  <Button size="sm" variant="secondary" onClick={() => setCreateOpen(true)}>
                    <Plus />
                    新建
                  </Button>
                </div>
              }
            />

            <div className="flex-none space-y-2 border-b border-border-soft p-2.5">
              <EnvironmentFilterControl value={filter} onChange={setFilter} size="compact" fullWidth />
              {(all.length > 0 || search !== "") && (
                <div className="relative">
                  <Search
                    aria-hidden
                    className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                  />
                  <Input
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="搜索单元名称或编号"
                    aria-label="搜索交易单元"
                    className="h-7 pr-7 pl-8 text-2xs"
                  />
                  {search && (
                    <button
                      type="button"
                      aria-label="清空单元搜索"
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
              {units.isPending && !units.data ? (
                <div className="flex flex-col gap-2.5 p-3">
                  <Skeleton className="h-[68px] w-full rounded-lg" />
                  <Skeleton className="h-[68px] w-full rounded-lg" />
                  <Skeleton className="h-[68px] w-full rounded-lg" />
                </div>
              ) : units.error && !units.data ? (
                <EmptyState
                  compact
                  tone="warn"
                  title="交易单元读取失败"
                  description={units.error.problem.message}
                  action={
                    <Button size="sm" variant="secondary" onClick={() => void units.refetch()}>
                      <RefreshCw />
                      重试
                    </Button>
                  }
                />
              ) : list.length > 0 ? (
                <ul ref={listRef}>
                  {list.map((u) => {
                    const active = current?.unit_id === u.unit_id;
                    const ratio =
                      u.config.max_holdings > 0 ? Math.min(1, u.occupied_holding_quota / u.config.max_holdings) : 0;
                    const hasReserved = isPositiveDecimal(u.reserved_cash);
                    const limit = resolveUnitPositionLimit(u);
                    return (
                      <li key={u.unit_id}>
                        <button
                          type="button"
                          onClick={() => selectUnit(u.unit_id)}
                          aria-current={active || undefined}
                          className={cn(
                            "group block w-full border-b border-border-soft px-3.5 py-2.5 text-left transition-colors hover:bg-overlay/[.025]",
                            active && "bg-muted/85",
                            u.archived && "opacity-75",
                          )}
                        >
                          <div className="flex items-center gap-1.5">
                            <EnvironmentPill environment={u.environment} />
                            <span className="truncate text-xs font-semibold text-foreground">{u.config.name}</span>
                            {u.archived && <Badge>已归档</Badge>}
                            {!!u.blockers.length && (
                              <Tip content={u.blockers.map((b) => b.message).join("；")}>
                                <span>
                                  <Badge tone="warn">受阻</Badge>
                                </span>
                              </Tip>
                            )}
                            <span className="ml-auto flex-none font-mono text-2xs text-faint tabular-nums">
                              <b className="font-medium text-body">{u.occupied_holding_quota}</b>/{u.config.max_holdings}
                            </span>
                          </div>
                          <Progress
                            value={Math.round(ratio * 100)}
                            aria-label={`${u.config.name}持股名额占用`}
                            className="mt-1.5 h-1 bg-slot"
                            indicatorClassName={
                              u.archived ? "bg-faint/50" : u.blockers.length ? "bg-warn" : "bg-primary"
                            }
                          />
                          <div className="mt-1.5 flex items-center justify-between gap-2 text-2xs text-faint">
                            <span>
                              现金 <b className="font-mono font-semibold text-foreground tabular-nums">{yuan(u.cash)}</b>
                            </span>
                            <span>
                              预占{" "}
                              <b
                                className={cn(
                                  "font-mono font-medium tabular-nums",
                                  hasReserved ? "font-semibold text-foreground" : "text-muted-foreground",
                                )}
                              >
                                {yuan(u.reserved_cash)}
                              </b>
                            </span>
                          </div>
                          <div className="mt-1 flex flex-wrap items-center justify-between gap-1 text-2xs">
                            <span className="text-faint">
                              总仓位上限{" "}
                              <b className="font-mono font-medium text-body tabular-nums">
                                {formatPositionLimitPct(limit.effectivePct)}
                              </b>
                            </span>
                            <div className="flex items-center gap-1">
                              {limit.isZero && (
                                <Badge tone="warn" className="h-4 px-1.5 text-[10px]">
                                  仅允许卖出
                                </Badge>
                              )}
                              {limit.isDailyOverride ? (
                                <Tip
                                  content={`单日临时 ${formatPositionLimitPct(limit.effectivePct)} · 目标交易日 ${limit.dailyDate}（持久基准 ${formatPositionLimitPct(limit.basePct)}）`}
                                >
                                  <span>
                                    <Badge tone="live" className="h-4 px-1.5 text-[10px]">
                                      单日临时 {limit.dailyDate?.slice(5)}
                                    </Badge>
                                  </span>
                                </Tip>
                              ) : (
                                <span className="text-[10.5px] text-faint">
                                  持久基准
                                </span>
                              )}
                            </div>
                          </div>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              ) : keyword ? (
                <EmptyState
                  compact
                  icon={Search}
                  title="没有匹配的交易单元"
                  description="尝试更换单元名称或编号关键字"
                  action={
                    <Button size="sm" variant="secondary" onClick={() => setSearch("")}>
                      清空搜索
                    </Button>
                  }
                />
              ) : (
                <EmptyState
                  compact
                  icon={Layers}
                  title="尚无交易单元"
                  description="可新建实盘或虚拟交易单元"
                  action={
                    <Button size="sm" variant="secondary" onClick={() => setCreateOpen(true)}>
                      <Plus />
                      创建单元
                    </Button>
                  }
                />
              )}
            </div>

            {(visible.length > 0 || archivedCount > 0) && (
              <div className="flex flex-none flex-col gap-1.5 border-t border-border-soft bg-inset/40 px-3.5 py-2 text-2xs text-faint">
                {visible.length > 0 && (
                  <div className="flex items-center justify-between">
                    <span>
                      {cashLabel} <b className="font-mono font-medium text-body tabular-nums">{yuan(totalUnitCash)}</b> 元
                    </span>
                    <span>
                      名额 <b className="font-mono font-medium text-body tabular-nums">{totalOccupied}/{totalMax}</b>
                    </span>
                  </div>
                )}
                {archivedCount > 0 && (
                  <Label className="flex cursor-pointer items-center gap-1.5 text-2xs font-normal text-muted-foreground">
                    <Checkbox
                      className="size-3.5"
                      checked={showArchived}
                      onCheckedChange={setShowArchived}
                    />
                    <span>显示已归档单元（{archivedCount}）</span>
                  </Label>
                )}
              </div>
            )}
          </section>

          {!compact && (
            <div className="@container flex h-full min-h-0 min-w-0 flex-col gap-4 overflow-y-auto bg-inset/40 p-4 dark:bg-background">
              {accountStrip}
              {current ? (
                <UnitDetail
                  key={`${current.unit_id}-${current.cycle_id}-${allocationEpoch}`}
                  unit={current}
                  onCopy={() => setCopyFrom(current)}
                  unassigned={unassigned}
                  onChanged={() => {
                    void units.refetch();
                    void unassigned.refetch();
                  }}
                  onOpenAllocate={() => openAllocate({ unitId: current.unit_id })}
                />
              ) : units.isPending && !units.data ? (
                <Card className="flex flex-none flex-col gap-4 p-5">
                  <Skeleton className="h-8 w-52" />
                  <div className="grid grid-cols-3 gap-3">
                    <Skeleton className="h-16 w-full rounded-lg" />
                    <Skeleton className="h-16 w-full rounded-lg" />
                    <Skeleton className="h-16 w-full rounded-lg" />
                  </div>
                  <Skeleton className="h-44 w-full rounded-lg" />
                </Card>
              ) : (
                <Card className="flex flex-1 items-center justify-center">
                  <EmptyState
                    icon={Layers}
                    tone="primary"
                    title={all.length ? "当前筛选下没有单元" : "创建第一个交易单元"}
                    description="实盘使用账户分配的资产，虚拟单元可直接指定初始资金。"
                    action={
                      <Button variant="primary" onClick={() => setCreateOpen(true)}>
                        <Plus />
                        新建交易单元
                      </Button>
                    }
                  />
                </Card>
              )}
            </div>
          )}

          {compact && (
            <Sheet open={detailOpen && Boolean(current)} onOpenChange={setDetailOpen}>
              <SheetContent className="w-[min(720px,94vw)] bg-background p-0">
                <SheetHeader className="bg-card px-4 py-3">
                  <SheetTitle>交易单元详情</SheetTitle>
                  <SheetDescription className="sr-only">查看交易单元持仓、资金配置与运行状态</SheetDescription>
                </SheetHeader>
                <SheetBody className="@container p-4">
                  {current && (
                    <UnitDetail
                      key={`${current.unit_id}-${current.cycle_id}-${allocationEpoch}`}
                      unit={current}
                      onCopy={() => setCopyFrom(current)}
                      unassigned={unassigned}
                      onChanged={() => {
                        void units.refetch();
                        void unassigned.refetch();
                      }}
                      onOpenAllocate={() => openAllocate({ unitId: current.unit_id })}
                    />
                  )}
                </SheetBody>
              </SheetContent>
            </Sheet>
          )}
        </div>
      )}

      <UnitConfigDialog
        open={createOpen || !!copyFrom}
        copyFrom={copyFrom}
        onOpenChange={(open) => {
          if (!open) setCopyFrom(undefined);
          setCreateOpen(open);
        }}
        title={copyFrom ? "复制交易单元" : "新建交易单元"}
        description={copyFrom ? "只复制配置。新单元独立建账，类型保存后固定。" : "创建后类型固定。实盘使用账户分配的资产，虚拟单元从空仓开始，无需连接终端。"}
        submitLabel={copyFrom ? "确认复制" : "创建单元"}
        onDone={(u) => {
          setSearch("");
          selectUnit(u.unit_id, "all");
          void units.refetch();
          toast.success("已创建交易单元", u.config.name);
        }}
      />

      <AllocationSheet
        preset={allocationSheet}
        onClose={() => setAllocationSheet(null)}
        activeUnits={activeUnits}
        account={account}
        unassigned={unassigned}
        onConfirmed={() => {
          void units.refetch();
          void unassigned.refetch();
          setAllocationEpoch((n) => n + 1);
        }}
      />
    </div>
  );
}
