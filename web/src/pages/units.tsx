/**
 * 交易单元与账户资产页：
 * - 顶部：结构化双组账户概览条（本地推算决策口径 vs 终端实测基准）；
 * - 二级视图导航：将原先被塞在左栏列表脚底的全局「未分配资产」与「A 股交易费用」解耦为顶层切页（支持 `#/units`、`#/units/unassigned`、`#/units/fee-rule` 深链），
 *   让左栏纯粹服务于交易单元列表管理。
 */
import { Layers, Plus, Receipt, RefreshCw, Search, Wallet, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { api } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, routeHref, type UnitsTab } from "@/hooks/use-route";
import { isPositiveDecimal, sumDecimal } from "@/lib/decimal";
import { shortId, yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

import { ExternalTrades, FeeCard, UnassignedDetail } from "./units/account-panels";
import { AccountStrip } from "./units/account-strip";
import { AllocationSheet } from "./units/allocation-sheet";
import { ACCOUNT_CHANGES, NEW_LOT, type AllocationPreset } from "./units/shared";
import { UnitConfigDialog, UnitDetail } from "./units/unit-detail";

export function UnitsPage({
  tab = "units",
  unitId,
}: {
  tab?: UnitsTab;
  unitId?: string;
} = {}) {
  const units = usePoll((s) => api.units({ limit: 200 }, s), [], ACCOUNT_CHANGES);
  const account = usePoll((s) => api.account(s), [], ACCOUNT_CHANGES);
  const unassigned = usePoll((s) => api.unassigned(s), [], ACCOUNT_CHANGES);
  const fee = usePoll((s) => api.feeRule(s), [], ACCOUNT_CHANGES);

  const [activeTab, setActiveTab] = useState<UnitsTab>(tab);
  const [selectedUnitId, setSelectedUnitId] = useState<string | undefined>(unitId);
  const [createOpen, setCreateOpen] = useState(false);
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
  const activeUnits = useMemo(() => all.filter((u) => !u.archived), [all]);
  const archivedCount = all.length - activeUnits.length;
  const visible = useMemo(() => all.filter((u) => showArchived || !u.archived), [all, showArchived]);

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
      : (all.find((u) => u.unit_id === selectedUnitId) ?? list[0] ?? visible[0]);

  const ua = unassigned.data;
  const feeMissing = !fee.data && fee.error?.problem.code === "missing_input";

  const blockedCount = visible.filter((u) => u.blockers.length > 0).length;
  const totalOccupied = visible.reduce((n, u) => n + u.occupied_holding_quota, 0);
  const totalMax = visible.reduce((n, u) => n + u.config.max_holdings, 0);
  const totalUnitCash = sumDecimal(visible.map((u) => u.cash));

  const switchTab = (next: UnitsTab) => {
    const hash =
      next === "units"
        ? routeHref.ledger("units")
        : next === "unassigned"
          ? routeHref.ledger("unassigned")
          : routeHref.feeRule();
    navigateHash(hash, () => setActiveTab(next));
  };

  const openAllocate = (preset: AllocationPreset) => {
    setAllocationSheet(preset);
  };

  return (
    <div className="flex h-full min-h-[560px] flex-col gap-3.5 overflow-hidden px-5 py-4">
      <AccountStrip
        account={account}
        unassigned={unassigned}
        viewingUnassigned={viewingUnassigned}
        onViewUnassigned={() => switchTab("unassigned")}
        onRefreshed={() => void units.refresh()}
      />

      {/* 顶层二级视图导航：解耦交易单元与全局账户级设置 */}
      <div
        role="toolbar"
        aria-label="交易单元与账户视图切换"
        className="flex flex-none flex-wrap items-center gap-2"
      >
        <button
          type="button"
          aria-pressed={activeTab === "units"}
          onClick={() => switchTab("units")}
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-md border px-3 text-xs font-medium transition-[color,background-color,border-color,transform] duration-100 active:scale-[0.98]",
            activeTab === "units"
              ? "border-primary/45 bg-primary/10 text-foreground ring-1 ring-primary/20"
              : "border-border bg-card text-muted-foreground hover:text-foreground",
          )}
        >
          <Layers className={cn("size-3.5", activeTab === "units" ? "text-info" : "text-faint")} />
          <span>交易单元</span>
          <span className="rounded bg-overlay/[.06] px-1.5 py-px font-mono text-2xs text-muted-foreground">
            {visible.length}
          </span>
          {blockedCount > 0 && <Badge tone="warn">{blockedCount} 受阻</Badge>}
        </button>

        <button
          type="button"
          aria-pressed={viewingUnassigned}
          onClick={() => switchTab("unassigned")}
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-md border px-3 text-xs font-medium transition-[color,background-color,border-color,transform] duration-100 active:scale-[0.98]",
            viewingUnassigned
              ? "border-primary/45 bg-primary/10 text-foreground ring-1 ring-primary/20"
              : "border-border bg-card text-muted-foreground hover:text-foreground",
          )}
        >
          <Wallet className={cn("size-3.5", viewingUnassigned ? "text-info" : "text-faint")} />
          <span>未分配资产与人工成交</span>
          {!!ua?.differences.length && <Badge tone="warn">待核对</Badge>}
        </button>

        <button
          type="button"
          aria-pressed={viewingFee}
          onClick={() => switchTab("fee-rule")}
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-md border px-3 text-xs font-medium transition-[color,background-color,border-color,transform] duration-100 active:scale-[0.98]",
            viewingFee
              ? "border-primary/45 bg-primary/10 text-foreground ring-1 ring-primary/20"
              : "border-border bg-card text-muted-foreground hover:text-foreground",
          )}
        >
          <Receipt className={cn("size-3.5", viewingFee ? "text-info" : "text-faint")} />
          <span>A 股交易费用</span>
          {feeMissing ? (
            <Badge tone="warn">未配置</Badge>
          ) : fee.data ? (
            <span className="font-mono text-2xs text-faint">
              佣金 {fee.data.commission_rate} · 最低 {fee.data.minimum_commission} 元
            </span>
          ) : null}
        </button>
      </div>

      {viewingUnassigned ? (
        <section className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto pr-0.5">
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
          <ExternalTrades units={all} />
        </section>
      ) : viewingFee ? (
        <section className="flex min-h-0 flex-1 flex-col overflow-y-auto pr-0.5">
          {fee.data || feeMissing ? (
            <FeeCard key={JSON.stringify(fee.data ?? null)} rule={fee.data} onSaved={() => void fee.refresh()} />
          ) : fee.loading ? (
            <Card className="mx-auto w-full max-w-4xl overflow-hidden">
              <CardHeader title="A 股交易费用" hint="对本账户所有交易单元生效" />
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
        <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-y-auto lg:grid-cols-[316px_minmax(0,1fr)] lg:overflow-hidden">
          <Card className="flex min-h-[240px] flex-col overflow-hidden lg:h-full lg:min-h-0">
            <CardHeader
              title={
                <>
                  <span>单元列表</span>
                  <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 font-mono text-2xs font-medium text-muted-foreground">
                    {visible.length}
                  </span>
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

            <div className="min-h-0 flex-1 overflow-y-auto">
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
                <ul>
                  {list.map((u) => {
                    const active = current?.unit_id === u.unit_id;
                    const ratio =
                      u.config.max_holdings > 0 ? Math.min(1, u.occupied_holding_quota / u.config.max_holdings) : 0;
                    const hasReserved = isPositiveDecimal(u.reserved_cash);
                    return (
                      <li key={u.unit_id}>
                        <button
                          type="button"
                          onClick={() => {
                            setSelectedUnitId(u.unit_id);
                            navigateHash(routeHref.ledgerUnit(u.unit_id));
                          }}
                          aria-current={active || undefined}
                          className={cn(
                            "group block w-full border-b border-border-soft px-4 py-3 text-left transition-colors hover:bg-overlay/[.025]",
                            active && "bg-primary/8 shadow-[inset_3px_0_0_var(--primary)]",
                            u.archived && "opacity-75",
                          )}
                        >
                          <div className="flex items-center gap-1.5">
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
                          <div className="mt-2 h-1 w-full overflow-hidden rounded-full bg-slot">
                            <div
                              className={cn(
                                "h-full rounded-full transition-[width,background-color]",
                                u.archived ? "bg-faint/50" : u.blockers.length ? "bg-warn" : "bg-primary",
                              )}
                              style={{ width: `${Math.round(ratio * 100)}%` }}
                            />
                          </div>
                          <div className="mt-2 flex items-center justify-between text-2xs text-faint">
                            <span>
                              现金 <b className="font-mono font-semibold text-foreground">{yuan(u.cash)}</b>
                            </span>
                            <span>
                              预占{" "}
                              <b
                                className={cn(
                                  "font-mono font-medium",
                                  hasReserved ? "font-semibold text-info" : "text-muted-foreground",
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
                  tone="primary"
                  title="尚无交易单元"
                  description="创建交易单元并归属资金后，工作流即可独立核算仓位"
                  action={
                    <Button size="sm" variant="primary" onClick={() => setCreateOpen(true)}>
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
                      合计现金 <b className="font-mono font-medium text-body">{yuan(totalUnitCash)}</b> 元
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
                      onCheckedChange={(v) => setShowArchived(v === true)}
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
                key={`${current.unit_id}-${allocationEpoch}`}
                unit={current}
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
                  title="创建第一个交易单元"
                  description="为策略分配独立的现金、持仓批次与持股名额上限；创建后即可查看持仓、预占并归属未分配资产。"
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
        open={createOpen}
        onOpenChange={setCreateOpen}
        title="新建交易单元"
        description="设置单元名称、持股名额上限与买入资金分配方式；创建后可在右侧归属现金与持仓。"
        submitLabel="创建单元"
        action={api.createUnit}
        onDone={(u) => {
          setSelectedUnitId(u.unit_id);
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
