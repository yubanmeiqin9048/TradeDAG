import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMatch, useNavigate, useSearch } from "@tanstack/react-router";
import { Layers, Plus, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { ACCOUNT_TOPICS, allUnitsQueryOptions, queryKeys } from "@/api/queries";
import { api, type Unit } from "@/api/resources";
import { EnvironmentFilterControl } from "@/components/environment-filter";
import { EnvironmentPill } from "@/components/environment-pill";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { CountBadge } from "@/components/ui/count-badge";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useEnvironmentFilter } from "@/hooks/use-environment-filter";
import type { UnitsTab } from "@/lib/workspaces";
import { isPositiveDecimal, sumDecimal } from "@/lib/decimal";
import { formatRatioPct, shortId, yuan } from "@/lib/format";
import { workbenchQueryOptions } from "@/lib/query";
import { cn } from "@/lib/utils";

import { ExternalTrades, FeeCard, UnassignedDetail } from "./units/account-panels";
import { AccountStrip } from "./units/account-strip";
import { AllocationSheet } from "./units/allocation-sheet";
import { NEW_LOT, TRADING_MODE_META, type AllocationPreset } from "./units/shared";
import { UnitConfigDialog, UnitDetail } from "./units/unit-detail";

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

  // 选中单元用 replace 写入 URL 并保留环境范围，不占后退步数。
  const selectUnit = (id: string, env = query.env) => {
    void navigate({ to: "/units/$unitId", params: { unitId: id }, search: { ...query, env }, replace: true });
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

  return (
    <div className="flex h-full min-h-0 flex-col gap-3.5 overflow-y-auto px-3 py-3 sm:px-5 sm:py-4 lg:overflow-hidden">
      <AccountStrip
        account={account}
        unassigned={unassigned}
        viewingUnassigned={viewingUnassigned}
        onViewUnassigned={() => switchTab("unassigned")}
        onRefreshed={() => void units.refetch()}
      />

      {viewingUnassigned ? (
        <section className="flex-none lg:min-h-0 lg:flex-1 lg:overflow-y-auto lg:pr-0.5">
          <div className="flex flex-col gap-4">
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
        </section>
      ) : viewingFee ? (
        <section className="flex-none lg:min-h-0 lg:flex-1 lg:overflow-y-auto lg:pr-0.5">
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
        </section>
      ) : (
        <div className="flex flex-none flex-col gap-4 lg:grid lg:min-h-0 lg:flex-1 lg:grid-cols-[316px_minmax(0,1fr)] lg:overflow-hidden">
          <Card className="flex flex-col overflow-hidden lg:h-full lg:min-h-0">
            <CardHeader
              title={
                <>
                  <span>单元列表</span>
                  <CountBadge value={visible.length} />
                </>
              }
              aside={
                <Button size="sm" variant="secondary" onClick={() => setCreateOpen(true)}>
                  <Plus />
                  新建
                </Button>
              }
            />

            <div className="flex-none border-b border-border-soft bg-overlay/[.018] px-3 py-2">
              <EnvironmentFilterControl value={filter} onChange={setFilter} size="compact" fullWidth />
            </div>
            {(visible.length > 4 || search !== "") && (
              <div className="flex-none border-b border-border-soft bg-overlay/[.018] px-3 py-2">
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
                    className="h-7 bg-card pr-7 pl-8 text-2xs"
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
              </div>
            )}

            <div className="lg:min-h-0 lg:flex-1 lg:overflow-y-auto">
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
                    const metrics = u.risk_metrics;
                    const overweightPositive =
                      metrics?.overweight_pct != null && isPositiveDecimal(metrics.overweight_pct);
                    const constraintCount = u.risk_constraints.length;
                    const constraintTip = u.risk_constraints
                      .map((c) => {
                        const modeText = TRADING_MODE_META[c.trading_mode].label;
                        const capText = c.total_position_pct != null ? formatRatioPct(c.total_position_pct) : "不额外限仓";
                        return `${c.label || c.workflow_id}：${modeText} / ${capText}`;
                      })
                      .join("；");
                    return (
                      <li key={u.unit_id}>
                        <button
                          type="button"
                          onClick={() => selectUnit(u.unit_id)}
                          aria-current={active || undefined}
                          className={cn(
                            "group block w-full border-b border-border-soft px-4 py-3 text-left transition-colors hover:bg-overlay/[.025]",
                            active && "bg-muted/85",
                            u.archived && "opacity-75",
                          )}
                        >
                          <div className="flex items-center gap-1.5">
                            <EnvironmentPill environment={u.environment} />
                            <span className="truncate text-xs font-semibold text-foreground">{u.config.name}</span>
                            {u.effective_trading_mode !== "allow_all" && (
                              <Badge tone={TRADING_MODE_META[u.effective_trading_mode].tone}>
                                {TRADING_MODE_META[u.effective_trading_mode].label}
                              </Badge>
                            )}
                            {u.manual_override?.locked_today && <Badge tone="live">锁定</Badge>}
                            {constraintCount > 0 && (
                              <Tip content={constraintTip}>
                                <span>
                                  <Badge tone="mute">约束 {constraintCount}</Badge>
                                </span>
                              </Tip>
                            )}
                            {u.archived && <Badge>已归档</Badge>}
                            {!!u.blockers.length && (
                              <Tip content={u.blockers.map((b) => b.message).join("；")}>
                                <span>
                                  <Badge tone="warn">受阻</Badge>
                                </span>
                              </Tip>
                            )}
                            <span className="ml-auto flex-none font-mono text-2xs text-faint">
                              <b className="font-medium text-body">{u.occupied_holding_quota}</b>/{u.config.max_holdings}
                            </span>
                          </div>
                          <Progress
                            value={Math.round(ratio * 100)}
                            aria-label={`${u.config.name}持股名额占用`}
                            className="mt-2 h-1 bg-slot"
                            indicatorClassName={
                              u.archived ? "bg-faint/50" : u.blockers.length ? "bg-warn" : "bg-primary"
                            }
                          />
                          <div className="mt-2 flex items-center justify-between text-2xs text-faint">
                            <span>
                              现金 <b className="font-mono font-semibold text-foreground">{yuan(u.cash)}</b>
                            </span>
                            <span>
                              预占{" "}
                              <b
                                className={cn(
                                  "font-mono font-medium",
                                  hasReserved ? "font-semibold text-foreground" : "text-muted-foreground",
                                )}
                              >
                                {yuan(u.reserved_cash)}
                              </b>
                            </span>
                          </div>
                          <div className="mt-1.5 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 text-[11px] text-faint">
                            <span>
                              上限{" "}
                              <b className="font-mono font-medium text-body">
                                {formatRatioPct(u.effective_total_position_pct)}
                              </b>
                            </span>
                            <span>
                              仓位{" "}
                              <b className="font-mono font-medium text-body">
                                {formatRatioPct(metrics?.current_position_pct)}
                              </b>
                            </span>
                            <span>
                              含在途{" "}
                              <b className="font-mono font-medium text-body">
                                {formatRatioPct(metrics?.position_with_open_orders_pct)}
                              </b>
                            </span>
                            <span>
                              可增持{" "}
                              <b className="font-mono font-medium text-body">
                                {metrics?.incrementable_budget != null ? yuan(metrics.incrementable_budget) : "—"}
                              </b>
                            </span>
                            <span>
                              超仓{" "}
                              <b
                                className={cn(
                                  "font-mono font-medium",
                                  overweightPositive ? "text-warn-text" : "text-body",
                                )}
                              >
                                {formatRatioPct(metrics?.overweight_pct)}
                              </b>
                            </span>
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
              <div className="flex flex-none flex-col gap-1.5 border-t border-border-soft bg-inset/40 px-4 py-2 text-2xs text-faint">
                {visible.length > 0 && (
                  <div className="flex items-center justify-between">
                    <span>
                      {cashLabel} <b className="font-mono font-medium text-body">{yuan(totalUnitCash)}</b> 元
                    </span>
                    <span>
                      名额 <b className="font-mono font-medium text-body">{totalOccupied}/{totalMax}</b>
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
          </Card>

          <section className="flex min-h-0 min-w-0 flex-col gap-4 lg:overflow-y-auto lg:pr-0.5">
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
                <div className="grid grid-cols-4 gap-3">
                  <Skeleton className="h-16 w-full rounded-lg" />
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
          </section>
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
