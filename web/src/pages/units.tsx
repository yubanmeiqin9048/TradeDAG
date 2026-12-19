/**
 * 交易单元与账户资产页：
 * - 顶部：结构化双组账户概览条（本地推算决策口径 vs 终端实测基准）；
 * - 二级视图导航：将原先被塞在左栏列表脚底的全局「未分配资产」与「A 股交易费用」解耦为顶层切页（支持 `#/units`、`#/units/unassigned`、`#/units/fee-rule` 深链），
 *   让左栏纯粹服务于交易单元列表管理。
 */
import { Layers, Plus, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { api, type TradingEnvironment, type Unit } from "@/api/resources";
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
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, useRoute, type UnitsTab } from "@/hooks/use-route";
import { isPositiveDecimal, sumDecimal } from "@/lib/decimal";
import { shortId, yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

import { ExternalTrades, FeeCard, UnassignedDetail } from "./units/account-panels";
import { AccountStrip } from "./units/account-strip";
import { AllocationSheet } from "./units/allocation-sheet";
import { ACCOUNT_CHANGES, NEW_LOT, type AllocationPreset } from "./units/shared";
import { UnitConfigDialog, UnitDetail } from "./units/unit-detail";

async function loadUnits(environment: TradingEnvironment | undefined, signal: AbortSignal) {
  const first = await api.units({ environment, limit: 200 }, signal);
  const items = [...first.items];
  while (items.length < first.total) {
    const next = await api.units({ environment, limit: 200, offset: items.length }, signal);
    if (!next.items.length) break;
    items.push(...next.items);
  }
  return { ...first, items };
}

export function UnitsPage({
  tab = "units",
  unitId,
  embedded = false,
}: {
  tab?: UnitsTab;
  unitId?: string;
  embedded?: boolean;
} = {}) {
  const route = useRoute();
  const { filter, environment, setFilter } = useEnvironmentFilter(route.filterEnv);
  const [activeTab, setActiveTab] = useState<UnitsTab>(tab);
  const units = usePoll((s) => loadUnits(environment, s), [environment], ACCOUNT_CHANGES);
  const account = usePoll((s) => api.account(s), [], ACCOUNT_CHANGES);
  const unassigned = usePoll((s) => api.unassigned(s), [], ACCOUNT_CHANGES);
  const fee = usePoll((s) => api.feeRule(s), [], {
    ...ACCOUNT_CHANGES,
    // 独立页的切页按钮显示费率摘要，嵌入工作台时只在交易费率页读取。
    enabled: !embedded || activeTab === "fee-rule",
  });

  const [selectedUnitId, setSelectedUnitId] = useState<string | undefined>(unitId);
  const [createOpen, setCreateOpen] = useState(false);
  const [copyFrom, setCopyFrom] = useState<Unit>();
  const [showArchived, setShowArchived] = useState(false);
  const [search, setSearch] = useState("");
  const [allocationSheet, setAllocationSheet] = useState<AllocationPreset | null>(null);
  const [allocationEpoch, setAllocationEpoch] = useState(0);

  useEffect(() => {
    setActiveTab(tab);
  }, [tab]);

  useEffect(() => {
    if (unitId) setSelectedUnitId(unitId);
  }, [unitId]);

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
      : (list.find((u) => u.unit_id === selectedUnitId) ?? list[0]);

  const feeMissing = !fee.data && fee.error?.problem.code === "missing_input";

  const totalOccupied = visible.reduce((n, u) => n + u.occupied_holding_quota, 0);
  const totalMax = visible.reduce((n, u) => n + u.config.max_holdings, 0);
  const cashLabel = filter === "simulated" ? "模拟现金" : "实盘现金";
  const totalUnitCash = sumDecimal(visible.filter((u) => filter !== "all" || u.environment === "live").map((u) => u.cash));

  const switchTab = (next: UnitsTab) => {
    const hash = next === "units" ? "#/units" : `#/units/${next}`;
    navigateHash(hash, () => setActiveTab(next));
  };

  // 选中单元用 replace 写入 URL 并保留环境范围，不占后退步数。
  const unitHash = (id: string | undefined) => {
    const path = id ? `#/units/${encodeURIComponent(id)}` : "#/units";
    return route.filterEnv ? `${path}?env=${route.filterEnv}` : path;
  };
  const selectUnit = (id: string) => {
    setSelectedUnitId(id);
    navigateHash(unitHash(id), undefined, { replace: true });
  };

  // ↑/↓ 切换单元，Esc 取消选中；只响应页面空白处或列表内的按键，与盘中执行一致。
  const listRef = useRef<HTMLUListElement>(null);
  useEffect(() => {
    if (viewingUnassigned || viewingFee) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const target = event.target instanceof Element ? event.target : document.activeElement;
      const inList = Boolean(target && listRef.current?.contains(target));
      if (!inList && target !== document.body && target !== document.documentElement) return;
      if (document.querySelector('[role="alertdialog"], [role="dialog"]')) return;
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
        setSelectedUnitId(undefined);
        navigateHash(unitHash(undefined), undefined, { replace: true });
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
        onRefreshed={() => void units.refresh()}
      />

      {viewingUnassigned ? (
        <section className="flex flex-none flex-col gap-4 lg:min-h-0 lg:flex-1 lg:overflow-y-auto lg:pr-0.5">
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
        </section>
      ) : viewingFee ? (
        <section className="flex flex-none flex-col lg:min-h-0 lg:flex-1 lg:overflow-y-auto lg:pr-0.5">
          {fee.data || feeMissing ? (
            <FeeCard key={JSON.stringify(fee.data ?? null)} rule={fee.data} onSaved={() => void fee.refresh()} />
          ) : fee.loading ? (
            <Card className="mx-auto w-full max-w-4xl overflow-hidden">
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
                  <Button size="sm" variant="secondary" onClick={() => void fee.refresh()}>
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
              hint="独立核算现金、持仓与持股名额"
              aside={
                <Button size="sm" variant="primary" onClick={() => setCreateOpen(true)}>
                  <Plus />
                  新建
                </Button>
              }
            />

            <div className="flex-none border-b border-border-soft bg-inset/45 px-3 py-2">
              <EnvironmentFilterControl value={filter} onChange={setFilter} size="compact" fullWidth />
            </div>
            {(visible.length > 4 || search !== "") && (
              <div className="flex-none border-b border-border-soft bg-inset/50 px-3 py-2">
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
              {units.loading && !units.data ? (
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
                    <Button size="sm" variant="secondary" onClick={() => void units.refresh()}>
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
                  void units.refresh();
                  void unassigned.refresh();
                }}
                onOpenAllocate={() => openAllocate({ unitId: current.unit_id })}
              />
            ) : units.loading && !units.data ? (
              <Card className="flex flex-col gap-4 p-5">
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
          setFilter("all");
          setSearch("");
          selectUnit(u.unit_id);
          void units.refresh();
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
          void units.refresh();
          void unassigned.refresh();
          setAllocationEpoch((n) => n + 1);
        }}
      />
    </div>
  );
}
