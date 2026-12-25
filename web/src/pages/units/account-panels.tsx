import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowDownToLine,
  Calculator,
  CheckCircle2,
  PackageOpen,
  Sparkles,
} from "lucide-react";
import { useMemo, useState } from "react";

import { ACCOUNT_TOPICS, queryKeys } from "@/api/queries";
import { api, type FeeRule, type Unit } from "@/api/resources";
import { SecurityLabel } from "@/components/security-label";
import { CountBadge } from "@/components/ui/count-badge";
import { Badge } from "@/components/ui/badge";
import { ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { CopyableId } from "@/components/ui/copy-button";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RefreshButton } from "@/components/ui/refresh-button";
import { toast } from "@/components/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useAction } from "@/hooks/use-command";
import { useVisibleOnce } from "@/hooks/use-visible-once";
import { useUnsavedGuard } from "@/hooks/use-unsaved-guard";
import { DEC, estimateEtfFee, estimateFee, formatRateHint, isPositiveDecimal } from "@/lib/decimal";
import { beijingDateTime, shares, yuan } from "@/lib/format";
import { refetchAll, workbenchQueryOptions } from "@/lib/query";
import { cn } from "@/lib/utils";

import {
  Table,
  TableSkeleton,
  type Account,
  type BasicQuery,
  type Unassigned,
} from "./shared";

export function UnassignedDetail({
  account,
  unassigned,
  canAllocate,
  onAllocateAll,
  onAllocateHolding,
}: {
  account: BasicQuery<Account>;
  unassigned: BasicQuery<Unassigned>;
  canAllocate: boolean;
  onAllocateAll: () => void;
  onAllocateHolding: (holding: Account["holdings"][number]) => void;
}) {
  const a = account.data;
  const u = unassigned.data;
  const hasUnassignedAssets = isPositiveDecimal(u?.cash) || (u?.holdings.length ?? 0) > 0;

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                未分配资产
                <CountBadge value={u?.holdings.length ?? 0} tone={(u?.holdings.length ?? 0) > 0 ? "live" : undefined} />
              </>
            }
            hint="尚未归属到任何交易单元的现金与持仓"
            aside={
              <div className="flex flex-wrap items-center gap-2">
                {u && (
                  <span>
                    现金 <b className="font-mono font-semibold text-foreground">{yuan(u.cash)}</b> 元
                  </span>
                )}
                {canAllocate && hasUnassignedAssets && (
                  <Button size="sm" variant="secondary" onClick={onAllocateAll}>
                    <ArrowDownToLine />
                    归属到单元
                  </Button>
                )}
              </div>
            }
          />
          {unassigned.isPending && !u ? (
            <TableSkeleton rows={3} />
          ) : unassigned.error && !u ? (
            <EmptyState
              compact
              tone="warn"
              title="未分配资产读取失败"
              description={unassigned.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={() => void unassigned.refetch()}>
                  重试
                </Button>
              }
            />
          ) : u && u.holdings.length > 0 ? (
            <Table
              maxHeight="max-h-[300px]"
              head={canAllocate ? ["证券", "持仓（股）", "可卖（股）", "操作"] : ["证券", "持仓（股）", "可卖（股）"]}
              rows={u.holdings.map((h) => {
                const base = [
                  <SecurityLabel key="s" security={h.security} />,
                  <span key="sh" className="font-mono font-medium">
                    {shares(h.shares)}
                  </span>,
                  <span key="se" className="font-mono text-body">
                    {shares(h.sellable_shares)}
                  </span>,
                ];
                if (canAllocate) {
                  base.push(
                    <Button key="op" size="sm" variant="ghost" onClick={() => onAllocateHolding(h)}>
                      归属
                    </Button>,
                  );
                }
                return base;
              })}
            />
          ) : (
            <EmptyState
              compact
              tone="mute"
              icon={CheckCircle2}
              title="没有未分配持仓"
              description={
                isPositiveDecimal(u?.cash)
                  ? `当前仍有未分配现金 ${yuan(u?.cash)} 元，可点击右上角「归属到单元」分配至活跃交易单元`
                  : "账户内全部持仓已明确归属到交易单元"
              }
            />
          )}
        </Card>

        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                账户持仓
                <CountBadge value={a?.holdings.length ?? 0} />
              </>
            }
            hint="下单终端最近一次账户快照"
            aside={a && `收到于 ${beijingDateTime(a.received_at)}`}
          />
          {account.isPending && !a ? (
            <TableSkeleton rows={3} />
          ) : account.error && account.error.problem.code !== "not_found" && !a ? (
            <EmptyState
              compact
              tone="warn"
              title="账户快照读取失败"
              description={account.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={() => void account.refetch()}>
                  重试
                </Button>
              }
            />
          ) : a && a.holdings.length > 0 ? (
            <Table
              maxHeight="max-h-[300px]"
              head={["证券", "持仓（股）", "可卖（股）"]}
              rows={a.holdings.map((h) => [
                <SecurityLabel key="s" security={h.security} />,
                <span key="sh" className="font-mono font-medium">
                  {shares(h.shares)}
                </span>,
                <span key="se" className="font-mono text-body">
                  {shares(h.sellable_shares)}
                </span>,
              ])}
            />
          ) : (
            <EmptyState
              compact
              icon={a ? PackageOpen : AlertTriangle}
              tone={a ? "mute" : "warn"}
              title={a ? "账户无持仓" : "尚无账户快照"}
              description={
                a ? "下单终端返回的账户快照中暂无证券持仓" : "点击顶部「刷新账户」从下单终端采集最新快照"
              }
            />
          )}
        </Card>
      </div>
    </div>
  );
}

export function ExternalTrades({ units }: { units: Unit[] }) {
  const [offset, setOffset] = useState(0);
  const { ref, visible } = useVisibleOnce<HTMLElement>();
  const trades = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.account.externalTrades(offset, 50),
      queryFn: (signal) => api.externalTrades({ offset, limit: 50 }, signal),
      topics: ACCOUNT_TOPICS,
      enabled: visible,
    }),
    placeholderData: keepPreviousData,
  });
  const unitNameById = useMemo(() => new Map(units.map((u) => [u.unit_id, u.config.name])), [units]);
  const items = trades.data?.items ?? [];
  const total = trades.data?.total ?? 0;

  return (
    <Card ref={ref} className="flex-none overflow-hidden">
      <CardHeader
        title={
          <>
            人工成交归属
            {trades.data && <CountBadge value={total} />}
          </>
        }
        hint="费用按账户 A 股交易费用规则累计计算，非券商实际收费；每笔分摊入账后固定"
        aside={
          <RefreshButton
            tip="刷新人工成交归属记录"
            aria-label="刷新人工成交归属"
            refreshing={trades.isRefetching}
            onRefresh={() => refetchAll(trades)}
          />
        }
      />

      {trades.isPending && !trades.data ? (
        <TableSkeleton rows={4} />
      ) : trades.error && !trades.data ? (
        <EmptyState
          compact
          tone="warn"
          title="人工成交归属读取失败"
          description={trades.error.problem.message}
          action={
            <Button size="sm" variant="secondary" onClick={() => void trades.refetch()}>
              重试
            </Button>
          }
        />
      ) : items.length > 0 ? (
        <>
          <Table
            maxHeight="max-h-[380px]"
            head={["成交时间 / 编号", "证券 / 方向", "归属", "股数", "金额", "规则计算费用", "现金变化"]}
            rows={items.flatMap((trade) =>
              trade.allocations.map((part) => [
                <div key="t" className="flex items-center gap-1.5 font-mono text-2xs">
                  <span className="text-body">{beijingDateTime(trade.occurred_at)}</span>
                  <span className="text-faint">/</span>
                  <CopyableId value={trade.fill_id} display={trade.fill_id} label="成交编号" />
                </div>,
                <div key="sec" className="inline-flex items-center justify-end gap-1.5">
                  <SecurityLabel security={trade.security} />
                  <span
                    className={cn(
                      "rounded px-1.5 py-0.5 text-2xs font-semibold",
                      trade.side === "buy" ? "bg-buy/12 text-buy-fg" : "bg-sell/12 text-sell-fg",
                    )}
                  >
                    {trade.side === "buy" ? "买入" : "卖出"}
                  </span>
                </div>,
                part.unit_id ? (
                  <span key="u" className="font-medium text-body">
                    {unitNameById.get(part.unit_id) ?? part.unit_id}
                  </span>
                ) : (
                  <Badge key="u">未分配</Badge>
                ),
                <span key="sh" className="font-mono">
                  {shares(part.shares)}
                </span>,
                <span key="am" className="font-mono">
                  {yuan(part.amount)}
                </span>,
                <span key="fe" className="font-mono text-muted-foreground">
                  {yuan(part.calculated_fee)}
                </span>,
                <span
                  key="cd"
                  className="font-mono font-medium text-foreground"
                >
                  {yuan(part.cash_delta)}
                </span>,
              ]),
            )}
          />
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-soft bg-inset/40 px-4 py-2.5 text-2xs text-faint">
            <span>
              第 <b className="font-mono font-medium text-body">{offset + 1}</b>–
              <b className="font-mono font-medium text-body">{Math.min(offset + items.length, total)}</b> 条，共{" "}
              <b className="font-mono font-medium text-body">{total}</b> 条
            </span>
            <div className="flex items-center gap-2">
              <Button size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>
                上一页
              </Button>
              <Button
                size="sm"
                disabled={!trades.data || offset + 50 >= trades.data.total}
                onClick={() => setOffset(offset + 50)}
              >
                下一页
              </Button>
            </div>
          </div>
        </>
      ) : (
        <EmptyState compact title="尚无已核对入账的人工成交" description="核对并分摊的终端人工成交会按笔归档于此" />
      )}
    </Card>
  );
}

const FEE_FIELDS: [keyof FeeRule, string, string, string, boolean][] = [
  ["commission_rate", "佣金费率", "普通股 · 买卖双向 · 小数", "如 0.00025", true],
  ["minimum_commission", "最低佣金（元）", "普通股 · 每笔委托", "如 5", false],
  ["transfer_fee_rate", "过户费率", "普通股 · 买卖双向 · 小数", "如 0.00001", true],
  ["stamp_tax_rate", "印花税率", "普通股 · 仅卖出 · 小数", "如 0.0005", true],
  ["etf_commission_rate", "ETF 佣金费率", "场内 ETF · 买卖双向 · 小数", "如 0.00025", true],
  ["etf_minimum_commission", "ETF 最低佣金（元）", "场内 ETF · 每笔委托", "如 5", false],
];

const EMPTY_FEE: FeeRule = {
  commission_rate: "",
  minimum_commission: "",
  transfer_fee_rate: "",
  stamp_tax_rate: "",
  etf_commission_rate: "",
  etf_minimum_commission: "",
};
const SAMPLE_AMOUNTS = [10000, 50000, 100000] as const;

export function FeeCard({ rule, onSaved, unitId }: { rule: FeeRule | undefined; onSaved: () => void; unitId?: string }) {
  const base = rule ?? EMPTY_FEE;
  const [draft, setDraft] = useState<FeeRule>(base);
  const [sampleYuan, setSampleYuan] = useState<number>(50000);
  const save = useAction(async (body: FeeRule) => {
    if (unitId) return api.saveUnitFee(unitId, body);
    return api.saveFeeRule(body);
  });

  const dirty = FEE_FIELDS.some(([k]) => draft[k].trim() !== base[k]);
  useUnsavedGuard(dirty, "A 股交易费用", () => setDraft(base));
  const valid = FEE_FIELDS.every(([k]) => DEC.test(draft[k].trim()));
  const estimate = useMemo(() => estimateFee(sampleYuan, draft), [sampleYuan, draft]);
  const etfEstimate = useMemo(() => estimateEtfFee(sampleYuan, draft), [sampleYuan, draft]);

  return (
    <div className="mx-auto flex w-full max-w-4xl min-w-0 flex-col gap-4">
      <Card className="shrink-0 overflow-hidden">
        <CardHeader
          title="A 股交易费用"
          hint={unitId ? "仅用于本虚拟单元后续计划，按原单累计成交金额计费" : "对本账户所有实盘交易单元生效，也是新建虚拟单元的默认费用。各项按原单累计成交金额分别四舍五入到分。"}
          aside={
            <div className="flex items-center gap-1.5">
              {!rule && <Badge tone="warn">未配置</Badge>}
              {dirty && <Badge tone="warn" dot>未保存</Badge>}
            </div>
          }
        />
        <form
          className="flex flex-col gap-4 p-4"
          onSubmit={async (e) => {
            e.preventDefault();
            const body = Object.fromEntries(FEE_FIELDS.map(([k]) => [k, draft[k].trim()])) as FeeRule;
            if (await save.run(body)) {
              onSaved();
              toast.success("A 股交易费用已保存", "新口径将用于后续计划预估与成交入账");
            }
          }}
        >
          <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
            {FEE_FIELDS.map(([k, label, hint, example, isRate]) => {
              const val = draft[k];
              const fieldValid = val.trim() === "" || DEC.test(val.trim());
              const readable = isRate ? formatRateHint(val) : null;
              return (
                <Label
                  key={k}
                  className={cn(
                    "flex flex-col gap-1.5 rounded-lg border bg-inset/45 p-3.5 font-normal transition-colors focus-within:border-primary/50 focus-within:bg-card",
                    !fieldValid && "border-destructive/50",
                  )}
                >
                  <span className="flex items-center justify-between gap-2 text-xs font-medium text-foreground">
                    <span>{label}</span>
                    <span className="rounded bg-overlay/[.05] px-1.5 py-0.5 text-2xs font-normal text-muted-foreground">
                      {hint}
                    </span>
                  </span>
                  <Input
                    inputMode="decimal"
                    className="h-9 bg-card font-mono text-[13.5px]"
                    placeholder={example}
                    value={val}
                    aria-invalid={!fieldValid || undefined}
                    onChange={(e) => setDraft({ ...draft, [k]: e.target.value })}
                  />
                  <span className="min-h-4 text-2xs text-faint">
                    {!fieldValid ? (
                      <span className="text-fail-fg">请输入非负十进制数</span>
                    ) : readable ? (
                      <span className="inline-flex items-center gap-1 text-muted-foreground">
                        <Sparkles aria-hidden className="size-3 text-muted-foreground" />
                        {readable}
                      </span>
                    ) : isRate ? (
                      "填写按成交金额计算的比例小数"
                    ) : (
                      "单笔委托佣金低于此值时按此值计收"
                    )}
                  </span>
                </Label>
              );
            })}
          </div>

          <p className="rounded-lg border border-border-soft bg-inset/50 px-3.5 py-2 text-2xs text-muted-foreground">
            场内 ETF 固定免收印花税与过户费，买卖双向按同一原单累计成交金额适用上方 ETF 佣金费率与 ETF 最低佣金（分笔部分成交不重复计收最低佣金）。
          </p>

          <ErrorBanner error={save.error} />

          <div className="flex items-center justify-end gap-2 border-t border-border-soft pt-3">
            {!valid && dirty && <span className="mr-auto text-2xs text-body">六项均需填写非负十进制数</span>}
            <Button variant="ghost" disabled={!dirty || save.pending} onClick={() => setDraft(base)}>
              还原
            </Button>
            <Button
              type="submit"
              variant={dirty && valid ? "primary" : "secondary"}
              disabled={!dirty || !valid}
              pending={save.pending}
              pendingText="保存中…"
            >
              保存 A 股交易费用
            </Button>
          </div>
        </form>
      </Card>

      <Card className="shrink-0 overflow-hidden">
        <CardHeader
          title={
            <>
              <Calculator aria-hidden className="size-3.5 text-muted-foreground" />
              费用试算参考
            </>
          }
          hint="按上方当前草稿费率实时试算单笔委托费用，便于核对小数位数"
          aside={
            <ToggleGroup
              aria-label="试算委托金额"
              value={[String(sampleYuan)]}
              onValueChange={(next) => {
                if (next[0]) setSampleYuan(Number(next[0]));
              }}
            >
              {SAMPLE_AMOUNTS.map((amt) => (
                <ToggleGroupItem
                  key={amt}
                  value={String(amt)}
                  className="h-6 px-2 font-mono text-2xs"
                >
                  {amt / 10000} 万元
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
          }
        />
        {estimate && etfEstimate ? (
          <div className="divide-y divide-border-soft">
            <div className="grid grid-cols-1 divide-y divide-border-soft sm:grid-cols-2 sm:divide-x sm:divide-y-0">
              <div className="flex flex-col gap-2.5 p-4">
                <div className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-buy-fg">
                    <i aria-hidden className="size-1.5 rounded-full bg-buy" />
                    普通股买入 {sampleYuan.toLocaleString("zh-CN")} 元
                  </span>
                  <span className="font-mono text-sm font-semibold text-foreground">{estimate.buyTotal} 元</span>
                </div>
                <dl className="flex flex-col gap-1 text-2xs text-muted-foreground">
                  <div className="flex justify-between">
                    <dt className="text-faint">佣金{estimate.buyMinApplied ? "（触发最低佣金）" : ""}</dt>
                    <dd className="font-mono text-body">{estimate.buyCommission} 元</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-faint">过户费</dt>
                    <dd className="font-mono text-body">{estimate.transferFee} 元</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-faint">印花税</dt>
                    <dd className="font-mono text-faint">0.00 元</dd>
                  </div>
                </dl>
              </div>
              <div className="flex flex-col gap-2.5 p-4">
                <div className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-sell-fg">
                    <i aria-hidden className="size-1.5 rounded-full bg-sell" />
                    普通股卖出 {sampleYuan.toLocaleString("zh-CN")} 元
                  </span>
                  <span className="font-mono text-sm font-semibold text-foreground">{estimate.sellTotal} 元</span>
                </div>
                <dl className="flex flex-col gap-1 text-2xs text-muted-foreground">
                  <div className="flex justify-between">
                    <dt className="text-faint">佣金{estimate.buyMinApplied ? "（触发最低佣金）" : ""}</dt>
                    <dd className="font-mono text-body">{estimate.buyCommission} 元</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-faint">过户费</dt>
                    <dd className="font-mono text-body">{estimate.transferFee} 元</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-faint">印花税</dt>
                    <dd className="font-mono text-body">{estimate.stampTax} 元</dd>
                  </div>
                </dl>
              </div>
            </div>
            <div className="grid grid-cols-1 divide-y divide-border-soft bg-inset/25 sm:grid-cols-2 sm:divide-x sm:divide-y-0">
              <div className="flex flex-col gap-2.5 p-4">
                <div className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-buy-fg">
                    <i aria-hidden className="size-1.5 rounded-full bg-buy" />
                    场内 ETF 买入 {sampleYuan.toLocaleString("zh-CN")} 元
                  </span>
                  <span className="font-mono text-sm font-semibold text-foreground">{etfEstimate.buyTotal} 元</span>
                </div>
                <dl className="flex flex-col gap-1 text-2xs text-muted-foreground">
                  <div className="flex justify-between">
                    <dt className="text-faint">ETF 佣金{etfEstimate.minApplied ? "（触发最低佣金）" : ""}</dt>
                    <dd className="font-mono text-body">{etfEstimate.commission} 元</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-faint">过户费（免收）</dt>
                    <dd className="font-mono text-faint">0.00 元</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-faint">印花税（免收）</dt>
                    <dd className="font-mono text-faint">0.00 元</dd>
                  </div>
                </dl>
              </div>
              <div className="flex flex-col gap-2.5 p-4">
                <div className="flex items-center justify-between">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-sell-fg">
                    <i aria-hidden className="size-1.5 rounded-full bg-sell" />
                    场内 ETF 卖出 {sampleYuan.toLocaleString("zh-CN")} 元
                  </span>
                  <span className="font-mono text-sm font-semibold text-foreground">{etfEstimate.sellTotal} 元</span>
                </div>
                <dl className="flex flex-col gap-1 text-2xs text-muted-foreground">
                  <div className="flex justify-between">
                    <dt className="text-faint">ETF 佣金{etfEstimate.minApplied ? "（触发最低佣金）" : ""}</dt>
                    <dd className="font-mono text-body">{etfEstimate.commission} 元</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-faint">过户费（免收）</dt>
                    <dd className="font-mono text-faint">0.00 元</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-faint">印花税（免收）</dt>
                    <dd className="font-mono text-faint">0.00 元</dd>
                  </div>
                </dl>
              </div>
            </div>
          </div>
        ) : (
          <p className="px-4 py-5 text-center text-2xs text-faint">补全六项有效费率后即可查看单笔买卖费用试算</p>
        )}
      </Card>
    </div>
  );
}
