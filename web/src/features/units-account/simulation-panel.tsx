import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowLeftRight, ArrowUpRight, ChevronRight, RotateCcw } from "lucide-react";
import { useState, type FormEvent } from "react";

import { ACCOUNT_TOPICS, queryKeys } from "@/shared/api/queries";
import { api, type FeeRule, type Unit } from "@/shared/api/resources";
import { PeekLink } from "@/shared/components/quick-peek";
import { SecurityLabel } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/shared/ui/collapsible";
import { CountBadge } from "@/shared/ui/count-badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/dialog";
import { Input } from "@/shared/ui/input";
import { Label } from "@/shared/ui/label";
import {
  Sheet,
  SheetBody,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/shared/ui/sheet";
import { Skeleton } from "@/shared/ui/skeleton";
import { toast } from "@/shared/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { useAction } from "@/shared/hooks/use-command";
import {
  CENT_DEC,
  DEC,
  compareDecimal,
  isNonZeroDecimal,
  isPositiveDecimal,
  signedYuan,
} from "@/shared/lib/decimal";
import { beijingDateTime, shares, yuan } from "@/shared/lib/format";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { useOrigin } from "@/shared/lib/return-link";
import { cn } from "@/shared/lib/utils";

import { FeeCard } from "./account-panels";
import { Field } from "./shared";

type SimulationCycle = Awaited<ReturnType<typeof api.cycles>>["items"][number];

function pnlToneClass(value: string): string {
  if (isPositiveDecimal(value)) return "text-gain-fg";
  if (isNonZeroDecimal(value)) return "text-loss-fg";
  return "text-foreground";
}

function formatRatePercent(raw: string): string {
  const trimmed = raw.trim();
  if (!DEC.test(trimmed)) return trimmed;
  const [intRaw, fracRaw = ""] = trimmed.split(".");
  if (BigInt(intRaw + fracRaw) === 0n) return "0%";
  const paddedFrac = fracRaw.padEnd(2, "0");
  const head = (intRaw + paddedFrac.slice(0, 2)).replace(/^0+(?=\d)/, "");
  const tail = paddedFrac.slice(2).replace(/0+$/, "");
  return `${tail ? `${head}.${tail}` : head}%`;
}

function formatFeeSummary(rule: FeeRule): string {
  return `佣金 ${formatRatePercent(rule.commission_rate)}（最低 ${yuan(rule.minimum_commission)} 元）· 过户 ${formatRatePercent(rule.transfer_fee_rate)} · 印花 ${formatRatePercent(rule.stamp_tax_rate)} · ETF 佣金 ${formatRatePercent(rule.etf_commission_rate)}（最低 ${yuan(rule.etf_minimum_commission)} 元，免过户与印花税）`;
}

export function SimulationPanel({
  unit,
  cycleId,
  available,
  onChanged,
}: {
  unit: Unit;
  cycleId: string;
  available: string;
  onChanged: () => void;
}) {
  const id = unit.unit_id;
  const from = useOrigin();
  const [offset, setOffset] = useState(0);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [adjustOpen, setAdjustOpen] = useState(false);
  const [resetOpen, setResetOpen] = useState(false);
  const [feeOpen, setFeeOpen] = useState(false);

  const cycles = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.units.cycles(id, offset, 20),
      queryFn: (signal) => api.cycles(id, { offset, limit: 20 }, signal),
      topics: ACCOUNT_TOPICS,
    }),
    placeholderData: keepPreviousData,
  });
  const resume = useAction(api.resumeSimulation);

  const items = cycles.data?.items ?? [];
  const totalCycles = cycles.data?.total ?? 0;
  const currentCycle = offset === 0 ? items.find((c) => c.cycle_id === cycleId) : undefined;
  const historyCycles = currentCycle ? items.filter((c) => c.cycle_id !== cycleId) : items;
  const historyTotal = Math.max(historyCycles.length, totalCycles - (offset === 0 && currentCycle ? 1 : 0));
  const showHistoryExpanded = offset > 0 || historyOpen;

  return (
    <Card className="overflow-hidden text-xs">
      <CardHeader
        title={
          <>
            <span>模拟周期</span>
            {totalCycles > 0 && <CountBadge value={totalCycles} />}
            {unit.submission_paused && (
              <Badge tone="warn" dot>
                已暂停提交
              </Badge>
            )}
          </>
        }
        hint={
          unit.submission_paused
            ? "重置后默认暂停新委托，准备就绪后点击「恢复模拟提交」"
            : "已实现盈亏扣除交易费用，资金增减单独记录"
        }
        aside={
          !unit.archived && (
            <div className="flex flex-wrap items-center gap-2">
              {unit.submission_paused && (
                <Button
                  size="sm"
                  variant="primary"
                  pending={resume.pending}
                  onClick={async () => {
                    if (await resume.run(id, { cycle_id: cycleId })) {
                      toast.success("已恢复模拟提交", unit.config.name);
                      onChanged();
                    }
                  }}
                >
                  恢复模拟提交
                </Button>
              )}
              <Button size="sm" variant="secondary" onClick={() => setAdjustOpen(true)}>
                <ArrowLeftRight />
                调整资金
              </Button>
              <Button size="sm" variant="secondary" onClick={() => setResetOpen(true)}>
                <RotateCcw />
                重置周期
              </Button>
            </div>
          )
        }
      />

      {(resume.error || cycles.error) && (
        <ErrorBanner error={resume.error ?? cycles.error} className="mx-4 mt-3" />
      )}

      {cycles.isPending && !cycles.data ? (
        <div className="flex flex-col gap-2 px-4 py-3">
          <Skeleton className="h-12 w-full rounded-lg" />
        </div>
      ) : items.length > 0 ? (
        <div className="divide-y divide-border-soft">
          {currentCycle && (
            <CycleRow cycle={currentCycle} isCurrent unitId={id} from={from} />
          )}

          {historyCycles.length > 0 && (
            <Collapsible
              open={showHistoryExpanded}
              onOpenChange={(next) => {
                setHistoryOpen(next);
                if (!next && offset > 0) setOffset(0);
              }}
            >
              <CollapsibleTrigger className="flex w-full cursor-pointer items-center justify-between gap-2 px-4 py-2.5 text-left transition-colors hover:bg-overlay/[.025] focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset">
                <span className="inline-flex items-center gap-2">
                  <ChevronRight
                    aria-hidden
                    className={cn(
                      "size-3.5 shrink-0 text-faint transition-transform duration-150",
                      showHistoryExpanded && "rotate-90 text-foreground",
                    )}
                  />
                  <span className="text-xs font-medium text-body">历史周期</span>
                  <CountBadge value={historyTotal} />
                </span>
                <span className="text-2xs text-faint">
                  {showHistoryExpanded ? "收起" : "展开查看"}
                </span>
              </CollapsibleTrigger>
              <CollapsibleContent className="border-t border-border-soft bg-inset/25">
                <div className="divide-y divide-border-soft">
                  {historyCycles.map((cycle) => (
                    <CycleRow
                      key={cycle.cycle_id}
                      cycle={cycle}
                      isCurrent={false}
                      unitId={id}
                      from={from}
                    />
                  ))}
                </div>
                {totalCycles > 20 && (
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-soft bg-inset/40 px-4 py-2 text-2xs text-faint">
                    <span>
                      第 <b className="font-mono font-medium text-body">{offset + 1}</b>–
                      <b className="font-mono font-medium text-body">{Math.min(offset + items.length, totalCycles)}</b>{" "}
                      期，共 <b className="font-mono font-medium text-body">{totalCycles}</b> 期
                    </span>
                    <div className="flex items-center gap-2">
                      <Button size="sm" disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 20))}>
                        上一页
                      </Button>
                      <Button
                        size="sm"
                        disabled={offset + 20 >= totalCycles}
                        onClick={() => setOffset(offset + 20)}
                      >
                        下一页
                      </Button>
                    </div>
                  </div>
                )}
              </CollapsibleContent>
            </Collapsible>
          )}
        </div>
      ) : (
        <p className="px-4 py-3 text-2xs text-faint">暂无模拟周期记录</p>
      )}

      {!unit.archived && unit.fee_rule && (
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5 border-t border-border-soft bg-inset/30 px-4 py-2.5">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs">
            <span className="font-medium text-body">单元费用规则</span>
            <span className="font-mono text-muted-foreground tabular-nums">
              {formatFeeSummary(unit.fee_rule)}
            </span>
          </div>
          <Button
            size="sm"
            variant="ghost"
            className="h-6 px-2 text-2xs text-foreground"
            onClick={() => setFeeOpen(true)}
          >
            修改费率
          </Button>
        </div>
      )}

      <AdjustCashDialog
        open={adjustOpen}
        onOpenChange={setAdjustOpen}
        unit={unit}
        cycleId={cycleId}
        available={available}
        onDone={() => {
          setOffset(0);
          if (!offset) void cycles.refetch();
          onChanged();
        }}
      />

      <ResetCycleDialog
        open={resetOpen}
        onOpenChange={setResetOpen}
        unit={unit}
        cycleId={cycleId}
        onDone={() => {
          setOffset(0);
          if (!offset) void cycles.refetch();
          onChanged();
        }}
      />

      {!unit.archived && unit.fee_rule && (
        <Sheet open={feeOpen} onOpenChange={setFeeOpen}>
          <SheetContent className="w-[min(680px,92vw)]">
            <SheetHeader>
              <SheetTitle>单元费用规则 · {unit.config.name}</SheetTitle>
              <SheetDescription>
                仅用于本虚拟单元后续计划与模拟撮合，按原单累计成交金额分项四舍五入到分计费。
              </SheetDescription>
            </SheetHeader>
            <SheetBody className="bg-background p-5">
              {feeOpen && (
                <FeeCard
                  key={JSON.stringify(unit.fee_rule)}
                  unitId={id}
                  rule={unit.fee_rule}
                  onSaved={() => {
                    setFeeOpen(false);
                    onChanged();
                  }}
                />
              )}
            </SheetBody>
          </SheetContent>
        </Sheet>
      )}
    </Card>
  );
}

function CycleRow({
  cycle,
  isCurrent,
  unitId,
  from,
}: {
  cycle: SimulationCycle;
  isCurrent: boolean;
  unitId: string;
  from: ReturnType<typeof useOrigin>;
}) {
  const [open, setOpen] = useState(false);
  const hasEntries = cycle.adjustments.length > 0 || cycle.trades.length > 0;

  return (
    <Collapsible open={open} onOpenChange={setOpen}>
      <CollapsibleTrigger className="flex w-full cursor-pointer items-start gap-2.5 px-4 py-3 text-left transition-colors hover:bg-overlay/[.025] focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset">
        <ChevronRight
          aria-hidden
          className={cn(
            "mt-0.5 size-3.5 shrink-0 text-faint transition-transform duration-150",
            open && "rotate-90 text-foreground",
          )}
        />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <span className="inline-flex flex-wrap items-center gap-1.5">
              {isCurrent && (
                <span className="rounded bg-muted px-1.5 py-0.5 text-2xs font-medium text-foreground">
                  当前
                </span>
              )}
              <span className="font-mono text-xs font-medium text-foreground tabular-nums">
                {beijingDateTime(cycle.started_at)} 至 {cycle.ended_at ? beijingDateTime(cycle.ended_at) : "当前"}
              </span>
            </span>
            <span className="inline-flex items-baseline gap-1.5 text-2xs text-faint">
              <span>已实现盈亏</span>
              <b className={cn("font-mono text-xs font-semibold tabular-nums", pnlToneClass(cycle.realized_pnl))}>
                {signedYuan(cycle.realized_pnl)} 元
              </b>
            </span>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs text-muted-foreground tabular-nums">
            <span>
              初始 <b className="font-mono font-medium text-body">{yuan(cycle.initial_cash)}</b> 元
            </span>
            <span aria-hidden className="text-border">·</span>
            <span>
              净调整 <b className="font-mono font-medium text-body">{signedYuan(cycle.net_adjustment)}</b> 元
            </span>
            {!isCurrent && (
              <>
                <span aria-hidden className="text-border">·</span>
                <span>
                  期末现金 <b className="font-mono font-medium text-body">{yuan(cycle.cash)}</b> 元
                </span>
              </>
            )}
            <span aria-hidden className="text-border">·</span>
            <span>
              成交 <b className="font-mono font-medium text-body">{cycle.trades.length}</b> 笔
            </span>
            {cycle.adjustments.length > 0 && (
              <>
                <span aria-hidden className="text-border">·</span>
                <span>
                  调资 <b className="font-mono font-medium text-body">{cycle.adjustments.length}</b> 次
                </span>
              </>
            )}
          </div>
        </div>
      </CollapsibleTrigger>

      <CollapsibleContent className="border-t border-border-soft bg-inset/35">
        <div className="flex flex-col gap-2 px-4 py-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2 text-2xs">
            <div className="flex flex-wrap items-center gap-3">
              <Link
                to="/execution"
                search={{ unit_id: unitId, cycle_id: cycle.cycle_id, from }}
                className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
              >
                查看本周期委托
                <ArrowUpRight aria-hidden className="size-3 text-faint" />
              </Link>
              <Link
                to="/fills"
                search={{ unit_id: unitId, cycle_id: cycle.cycle_id, from }}
                className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
              >
                查看本周期成交
                <ArrowUpRight aria-hidden className="size-3 text-faint" />
              </Link>
            </div>
            {isCurrent && (
              <span className="font-mono text-2xs text-faint tabular-nums">
                周期现金 {yuan(cycle.cash)} 元
              </span>
            )}
          </div>

          {hasEntries ? (
            <ul className="max-h-56 divide-y divide-border-soft/75 overflow-y-auto rounded-lg border border-border-soft bg-card tabular-nums">
              {cycle.adjustments.map((entry, index) => {
                const isReduce = entry.amount.startsWith("-");
                const absAmount = entry.amount.replace(/^-/, "");
                return (
                  <li
                    key={`adj-${index}`}
                    className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-3 py-2 text-2xs"
                  >
                    <span className="inline-flex flex-wrap items-center gap-2">
                      <span className="font-mono text-faint">{beijingDateTime(entry.adjusted_at)}</span>
                      <span className="rounded bg-muted px-1.5 py-0.5 font-medium text-body">
                        {isReduce ? "减少资金" : "追加资金"}
                      </span>
                      <span className="font-mono font-medium text-foreground">
                        {isReduce ? "减少" : "追加"} {yuan(absAmount)} 元
                      </span>
                    </span>
                    <span className="font-mono text-muted-foreground">余额 {yuan(entry.balance)} 元</span>
                  </li>
                );
              })}
              {cycle.trades.map((trade) => (
                <li
                  key={trade.fill_id}
                  className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-3 py-2 text-2xs"
                >
                  <span className="inline-flex flex-wrap items-center gap-2">
                    <span className="font-mono text-faint">{trade.trading_date}</span>
                    <span
                      className={cn(
                        "rounded px-1.5 py-0.5 font-semibold",
                        trade.side === "buy" ? "bg-buy/12 text-buy-fg" : "bg-sell/12 text-sell-fg",
                      )}
                    >
                      {trade.side === "buy" ? "买入" : "卖出"}
                    </span>
                    <SecurityLabel security={trade.security} />
                    <span className="font-mono text-body">{shares(trade.shares)} 股</span>
                    <span className="font-mono font-medium text-foreground">{yuan(trade.amount)} 元</span>
                    <span className="font-mono text-faint">费用 {yuan(trade.fee)} 元</span>
                  </span>
                  <PeekLink
                    target={{ kind: "order", id: trade.order_id }}
                    className="font-mono text-2xs font-medium text-foreground hover:underline"
                  >
                    原单详情
                  </PeekLink>
                </li>
              ))}
            </ul>
          ) : (
            <p className="py-1 text-2xs text-faint">本周期尚无资金调整与成交记录</p>
          )}
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
}

function AdjustCashDialog({
  open,
  onOpenChange,
  unit,
  cycleId,
  available,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  unit: Unit;
  cycleId: string;
  available: string;
  onDone: () => void;
}) {
  const [direction, setDirection] = useState<"add" | "reduce">("add");
  const [amount, setAmount] = useState("");
  const adjust = useAction(api.adjustCash);

  const trimmed = amount.trim();
  const formatValid = CENT_DEC.test(trimmed) && isPositiveDecimal(trimmed);
  const exceedsAvailable = direction === "reduce" && formatValid && compareDecimal(trimmed, available) > 0;
  const canSubmit = formatValid && !exceedsAvailable && !adjust.pending;

  const handleOpenChange = (next: boolean) => {
    if (next) {
      setDirection("add");
      setAmount("");
      adjust.reset();
    }
    onOpenChange(next);
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!canSubmit) return;
    const signedAmount = direction === "reduce" ? `-${trimmed}` : trimmed;
    if (await adjust.run(unit.unit_id, { cycle_id: cycleId, amount: signedAmount })) {
      toast.success(
        direction === "add" ? "已追加模拟资金" : "已减少模拟资金",
        `${unit.config.name} ${direction === "add" ? "+" : "-"}${yuan(trimmed)} 元`,
      );
      onOpenChange(false);
      onDone();
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>调整模拟资金 · {unit.config.name}</DialogTitle>
          <DialogDescription>
            资金增减单独记入当前模拟周期账本，不计入已实现盈亏。减少金额不能超过当前未预占现金。
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="flex flex-col gap-3.5">
          <dl className="grid grid-cols-3 gap-2 rounded-md border border-border-soft bg-inset px-3 py-2.5 text-2xs tabular-nums">
            <div>
              <dt className="text-faint">单元现金</dt>
              <dd className="mt-0.5 font-mono text-xs font-medium text-foreground">{yuan(unit.cash)} 元</dd>
            </div>
            <div>
              <dt className="text-faint">在途预占</dt>
              <dd className="mt-0.5 font-mono text-xs font-medium text-body">{yuan(unit.reserved_cash)} 元</dd>
            </div>
            <div>
              <dt className="text-faint">最多可减少</dt>
              <dd className="mt-0.5 font-mono text-xs font-medium text-foreground">{yuan(available)} 元</dd>
            </div>
          </dl>

          <div className="flex flex-col gap-1.5">
            <span className="text-2xs text-faint">调整方向</span>
            <ToggleGroup
              aria-label="调整方向"
              value={[direction]}
              onValueChange={(next) => {
                const picked = next[0];
                if (picked === "add" || picked === "reduce") {
                  setDirection(picked);
                  adjust.reset();
                }
              }}
              className="grid w-full grid-cols-2"
            >
              <ToggleGroupItem value="add" className="h-7 text-xs">
                追加资金
              </ToggleGroupItem>
              <ToggleGroupItem value="reduce" className="h-7 text-xs">
                减少资金
              </ToggleGroupItem>
            </ToggleGroup>
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor="sim-adjust-amount">调整金额（元）</Label>
              {direction === "reduce" && isPositiveDecimal(available) && (
                <button
                  type="button"
                  className="cursor-pointer text-2xs font-medium text-foreground hover:underline"
                  onClick={() => setAmount(available)}
                >
                  填入全部可减少
                </button>
              )}
            </div>
            <Input
              id="sim-adjust-amount"
              inputMode="decimal"
              placeholder="例如 10000.00"
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
              className="font-mono"
              autoFocus
            />
          </div>

          {trimmed !== "" && !formatValid && (
            <Banner tone="fail" variant="inline">
              请输入大于零且精确到分的金额
            </Banner>
          )}
          {exceedsAvailable && (
            <Banner tone="fail" variant="inline">
              减少金额不能超过当前未预占现金（{yuan(available)} 元）
            </Banner>
          )}
          {adjust.error && <ErrorBanner error={adjust.error} />}

          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button
              type="submit"
              variant="primary"
              disabled={!canSubmit}
              pending={adjust.pending}
              pendingText="提交中…"
            >
              {direction === "add" ? "确认追加" : "确认减少"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ResetCycleDialog({
  open,
  onOpenChange,
  unit,
  cycleId,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  unit: Unit;
  cycleId: string;
  onDone: () => void;
}) {
  const [initial, setInitial] = useState("1000000");
  const reset = useAction(api.resetSimulation);
  const trimmed = initial.trim();
  const valid = CENT_DEC.test(trimmed);

  const handleOpenChange = (next: boolean) => {
    if (next) {
      setInitial("1000000");
      reset.reset();
    }
    onOpenChange(next);
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!valid || reset.pending) return;
    if (await reset.run(unit.unit_id, { cycle_id: cycleId, initial_cash: trimmed })) {
      toast.success("已重置模拟周期", `${unit.config.name} 新周期初始资金 ${yuan(trimmed)} 元`);
      onOpenChange(false);
      onDone();
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>重置虚拟单元「{unit.config.name}」</DialogTitle>
          <DialogDescription>
            结束当前周期并终止余单，释放预占。旧计划失效，交易记录保留。新周期开启后空仓，需主动恢复模拟提交。
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="flex flex-col gap-3.5">
          <Field label="新周期初始资金（元）">
            <Input
              inputMode="decimal"
              value={initial}
              onChange={(e) => setInitial(e.target.value)}
              className="font-mono"
              autoFocus
            />
          </Field>
          {reset.error && <ErrorBanner error={reset.error} />}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button
              type="submit"
              variant="danger"
              pending={reset.pending}
              pendingText="重置中…"
              disabled={!valid}
            >
              确认重置
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
