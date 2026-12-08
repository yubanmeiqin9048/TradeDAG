/**
 * 账户概览条：将原先平铺无主次的 7 列重组为「交易决策口径（本地推算）」与「终端实测基准」两组，
 * 清晰区分推算可用资源与终端快照采集时点，并提供带加载手感的「刷新账户」完整核对入口。
 */
import { ArrowUpRight, ChevronDown, Info, RefreshCw } from "lucide-react";

import { api } from "@/api/resources";
import { CountBadge } from "@/components/ui/count-badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CopyableId } from "@/components/ui/copy-button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { routeHref } from "@/hooks/use-route";
import { isLargeCashSyncDelta, isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/lib/decimal";
import { beijingDateTime, shares, shortId, yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

import {
  ACCOUNT_CHANGES,
  Figure,
  reconciliationIssues,
  reportReconciliation,
  Sec,
  type Account,
  type AccountResources,
  type BasicPoll,
  type ProjectionBasis,
  type Unassigned,
} from "./shared";

const RESOURCE_ISSUE_SCOPES = {
  all: "全部资源",
  cash: "现金",
  holdings: "持仓",
  security: "证券",
} as const;

function formatResourceIssue(issue: AccountResources["issues"][number]): string {
  const scope = issue.security ? `${issue.security.market}${issue.security.code}` : RESOURCE_ISSUE_SCOPES[issue.scope];
  return `${scope} · ${issue.reason}`;
}

export function AccountStrip({
  account,
  unassigned,
  viewingUnassigned,
  onViewUnassigned,
  onRefreshed,
}: {
  account: BasicPoll<Account>;
  unassigned: BasicPoll<Unassigned>;
  viewingUnassigned: boolean;
  onViewUnassigned: () => void;
  onRefreshed: () => void;
}) {
  const refresh = useAction(api.refreshAccount);
  const reconciliation = usePoll((signal) => api.accountReconciliation(signal), [], ACCOUNT_CHANGES);
  const resources = usePoll((signal) => api.accountResources(signal), [], ACCOUNT_CHANGES);
  const latestCheck = reconciliation.data;
  const projected = resources.data;
  const basis = projected?.baseline;
  const cashSync = projected?.cash_sync ?? latestCheck?.cash_sync ?? null;
  const hasCashSyncDelta = cashSync !== null && isNonZeroDecimal(cashSync.delta);
  const largeCashSyncDelta = hasCashSyncDelta && isLargeCashSyncDelta(cashSync.delta);
  const a = account.data;
  const u = unassigned.data;
  const missing =
    account.error && account.error.problem.code !== "not_found" ? account.error.problem.message : "尚无账户快照";
  const hasUnassignedCash = isPositiveDecimal(u?.cash);
  const hasUnassignedHoldings = (u?.holdings.length ?? 0) > 0;
  const projectedHoldingsUnknown =
    projected?.issues.some((issue) => issue.scope === "all" || issue.scope === "holdings") ?? false;
  const projectedHoldingsCount =
    projected && !projectedHoldingsUnknown ? String(projected.holdings.length) : undefined;

  return (
    <Card className="flex-none overflow-hidden">
      <div className="grid grid-cols-1 divide-y divide-border-soft xl:grid-cols-[1.15fr_1.35fr] xl:divide-x xl:divide-y-0">
        {/* 第一组：交易决策口径（本地推算与未分配池） */}
        <div className="flex flex-col">
          <div className="flex items-center justify-between border-b border-border-soft bg-primary/[.03] px-3.5 py-1.5 text-2xs">
            <span className="font-semibold text-body">交易决策口径（本地推算）</span>
            {basis ? (
              <span className="inline-flex items-center gap-1 text-faint">
                <span>覆盖至 {basis.covered_through}</span>
                <ProjectionBasisPopover basis={basis} />
              </span>
            ) : (
              <span className="text-faint">等待首次完整核对基准</span>
            )}
          </div>
          <div className="grid flex-1 grid-cols-2 sm:grid-cols-4 [&>*]:px-3.5 [&>*]:py-2.5 [&>*+*]:border-l [&>*+*]:border-border-soft">
            <Figure
              label="推算可用现金"
              labelAside={!basis ? undefined : undefined}
              value={yuan(projected?.available_cash)}
              unit={projected?.available_cash != null ? "元" : undefined}
              loading={resources.loading && !projected}
            />
            <Popover>
              <PopoverTrigger asChild>
                <button
                  type="button"
                  disabled={!projected}
                  aria-label="查看账户推算持仓"
                  className="group min-w-0 text-left transition-colors hover:bg-overlay/[.025] disabled:cursor-default disabled:hover:bg-transparent"
                >
                  <Figure
                    label="推算持仓"
                    labelAside={
                      projected && (
                        <ChevronDown className="size-3 flex-none text-faint transition-colors group-hover:text-foreground" />
                      )
                    }
                    value={projectedHoldingsCount ?? "—"}
                    unit={projectedHoldingsCount != null ? "只" : undefined}
                    loading={resources.loading && !projected}
                  />
                </button>
              </PopoverTrigger>
              {projected && (
                <PopoverContent align="start" className="w-80 p-3.5 text-2xs">
                  <div className="flex items-center justify-between gap-2 pb-2">
                    <div className="flex items-center gap-1.5">
                      <span className="text-xs font-semibold text-foreground">账户推算持仓</span>
                      {!projectedHoldingsUnknown && <CountBadge value={projected.holdings.length} />}
                    </div>
                    <span className="text-2xs text-faint">本地费用规则</span>
                  </div>
                  <div className="max-h-64 overflow-y-auto border-t border-border-soft pt-2">
                    {projected.holdings.length ? (
                      <table className="w-full text-right">
                        <thead>
                          <tr className="text-2xs font-medium text-faint">
                            <th className="pb-1.5 text-left font-medium">证券</th>
                            <th className="pb-1.5 font-medium">持有（股）</th>
                            <th className="pb-1.5 font-medium">可卖（股）</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-border-soft">
                          {projected.holdings.map((holding) => (
                            <tr key={`${holding.security.market}${holding.security.code}`}>
                              <td className="py-1.5 text-left">
                                <Sec m={holding.security.market} c={holding.security.code} />
                              </td>
                              <td className="py-1.5 font-mono text-body">
                                {holding.shares != null ? shares(holding.shares) : "—"}
                              </td>
                              <td className="py-1.5 font-mono text-body">
                                {holding.sellable_shares != null ? shares(holding.sellable_shares) : "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : projectedHoldingsUnknown ? (
                      <p className="py-2 text-warn-fg">推算持仓未知</p>
                    ) : (
                      <p className="py-2 text-faint">当前无持仓</p>
                    )}
                  </div>
                  {basis && (
                    <p className="mt-2 border-t border-border-soft pt-2 text-2xs text-faint">
                      基准实测 {beijingDateTime(basis.snapshot_received_at)} · 覆盖 {basis.covered_from} 至{" "}
                      {basis.covered_through}
                    </p>
                  )}
                </PopoverContent>
              )}
            </Popover>
            <button
              type="button"
              onClick={onViewUnassigned}
              className={cn(
                "min-w-0 text-left transition-colors hover:bg-overlay/[.025]",
                viewingUnassigned && "bg-primary/6",
              )}
            >
              <Figure
                label="未分配现金"
                value={u ? yuan(u.cash) : "—"}
                unit={u ? "元" : undefined}
                loading={unassigned.loading && !u}
                emphasis={hasUnassignedCash ? "info" : undefined}
              />
            </button>
            <button
              type="button"
              onClick={onViewUnassigned}
              className={cn(
                "min-w-0 text-left transition-colors hover:bg-overlay/[.025]",
                viewingUnassigned && "bg-primary/6",
              )}
            >
              <Figure
                label="未分配持仓"
                value={u ? String(u.holdings.length) : "—"}
                unit={u ? "只" : undefined}
                loading={unassigned.loading && !u}
                emphasis={hasUnassignedHoldings ? "info" : undefined}
              />
            </button>
          </div>
        </div>

        {/* 第二组：终端实测快照与主动核对 */}
        <div className="flex flex-col">
          <div className="flex items-center justify-between border-b border-border-soft bg-inset/50 px-3.5 py-1.5 text-2xs">
            <span className="font-semibold text-muted-foreground">终端实测快照</span>
            <span className="inline-flex items-center gap-1 text-faint">
              {a ? (
                <>
                  <span className="font-mono text-body">采集于 {beijingDateTime(a.received_at)}</span>
                  <SnapshotPopover snapshot={a} />
                </>
              ) : account.loading ? (
                <Skeleton className="h-3.5 w-28" />
              ) : (
                <span className="text-warn-fg">{missing}</span>
              )}
            </span>
          </div>
          <div className="flex flex-1 items-center">
            <div className="grid min-w-0 flex-1 grid-cols-3 [&>*]:px-3.5 [&>*]:py-2.5 [&>*+*]:border-l [&>*+*]:border-border-soft">
              <Figure
                label="实测可用现金"
                value={a ? yuan(a.available_cash) : "—"}
                unit={a ? "元" : undefined}
                loading={account.loading && !a}
              />
              <Figure
                label="实测冻结现金"
                value={a ? yuan(a.frozen_cash) : "—"}
                unit={a ? "元" : undefined}
                loading={account.loading && !a}
              />
              <Figure
                label="实测持仓"
                value={a ? String(a.holdings.length) : "—"}
                unit={a ? "只" : undefined}
                loading={account.loading && !a}
              />
            </div>

            <div className="flex flex-none items-center border-l border-border-soft bg-inset/30 px-3.5 py-2.5">
              <Tip content="补采委托和成交，核对交易归属、现金、持仓与冻结">
                <Button
                  size="sm"
                  variant="secondary"
                  pending={refresh.pending}
                  pendingText="采集中…"
                  onClick={async () => {
                    const snap = await refresh.run();
                    if (snap) {
                      void account.refresh();
                      void unassigned.refresh();
                      void reconciliation.refresh();
                      void resources.refresh();
                      onRefreshed();
                      reportReconciliation(snap);
                    }
                  }}
                >
                  {!refresh.pending && <RefreshCw />}
                  刷新账户
                </Button>
              </Tip>
            </div>
          </div>
        </div>
      </div>

      {refresh.error && <ErrorBanner error={refresh.error} className="mx-3.5 my-2.5" />}

      {!!projected?.issues.length && (
        <Banner tone="warn" variant="strip" className="border-t border-b-0 border-warn/25 px-4 py-2">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="font-semibold">本地推算受限</span>
            <span className="text-body">{projected.issues.map(formatResourceIssue).join("；")}</span>
          </div>
        </Banner>
      )}

      {latestCheck && !latestCheck.complete && (
        <Banner tone="warn" variant="strip" className="border-t border-b-0 border-warn/25 px-4 py-2">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="font-semibold">账户核对未完成</span>
            <span className="text-body">{reconciliationIssues(latestCheck).join("；")}</span>
            <span className="font-mono text-muted-foreground">
              ·{" "}
              {latestCheck.snapshot
                ? `本轮实测于 ${beijingDateTime(latestCheck.snapshot.received_at)}`
                : `本轮核对于 ${beijingDateTime(latestCheck.checked_at)}`}
            </span>
          </div>
        </Banner>
      )}

      {cashSync && hasCashSyncDelta && (
        <Banner
          tone={largeCashSyncDelta ? "warn" : "info"}
          variant="strip"
          className={cn("border-t border-b-0 px-4 py-2", largeCashSyncDelta ? "border-warn/25" : "border-info/25")}
        >
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="font-semibold">
              {largeCashSyncDelta ? "大额现金同步差额提示" : "已按实测现金同步未分配余额"}
            </span>
            <span className="text-body">
              现金同步差额 <span className="font-mono font-medium">{signedYuan(cashSync.delta)} 元</span>
              （同步前未分配 {yuan(cashSync.previous_unassigned_cash)} 元 → 实测总现金{" "}
              {yuan(cashSync.measured_total_cash)} 元，同步后未分配 {yuan(cashSync.unassigned_cash)} 元）
            </span>
            <span className="font-mono text-muted-foreground">
              · 快照 {shortId(cashSync.account_snapshot_id, "A-")} · 同步于 {beijingDateTime(cashSync.synced_at)}
            </span>
          </div>
        </Banner>
      )}

      {!!u?.differences.length && (
        <Banner
          tone="warn"
          variant="strip"
          className="border-t border-b-0 border-warn/25 px-4 py-2"
          action={
            <div className="flex items-center gap-1.5">
              {!viewingUnassigned && (
                <Button size="sm" variant="secondary" onClick={onViewUnassigned}>
                  查看未分配资产
                </Button>
              )}
              <a
                href={routeHref.ledger("orders")}
                className="inline-flex h-7 items-center gap-1 rounded-md border border-warn/30 bg-card px-2.5 text-2xs font-medium text-body hover:bg-accent"
              >
                委托与成交核对
                <ArrowUpRight className="size-3" />
              </a>
            </div>
          }
        >
          <span className="font-semibold">待核对差异 · 受影响交易不得继续：</span>
          <span className="text-body">{u.differences.join("；")}</span>
        </Banner>
      )}
    </Card>
  );
}

function ProjectionBasisPopover({ basis }: { basis: ProjectionBasis }) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="查看推算基准详情"
          className="grid size-4 flex-none place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
        >
          <Info className="size-3" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72 p-3.5 text-2xs">
        <div className="flex items-center justify-between gap-2 pb-2">
          <span className="text-xs font-semibold text-foreground">本地推算基准</span>
        </div>
        <dl className="flex flex-col gap-1.5 border-t border-border-soft pt-2.5 text-muted-foreground">
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">基准实测</dt>
            <dd className="font-mono text-body">{beijingDateTime(basis.snapshot_received_at)}</dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">核对时间</dt>
            <dd className="font-mono text-body">{beijingDateTime(basis.checked_at)}</dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">活动覆盖</dt>
            <dd className="font-mono text-body">
              {basis.covered_from} 至 {basis.covered_through}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">费用口径</dt>
            <dd className="text-body">本地费用规则</dd>
          </div>
        </dl>
      </PopoverContent>
    </Popover>
  );
}

function SnapshotPopover({ snapshot }: { snapshot: Account }) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="查看账户快照详情"
          className="grid size-5 place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
        >
          <Info className="size-3.5" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72 p-3.5 text-2xs">
        <div className="flex items-center justify-between gap-2 pb-2">
          <span className="text-xs font-semibold text-foreground">账户快照详情</span>
        </div>
        <dl className="flex flex-col gap-1.5 border-t border-border-soft pt-2.5 text-muted-foreground">
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">快照编号</dt>
            <dd>
              <CopyableId value={snapshot.account_snapshot_id} prefix="AS-" label="快照编号" />
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">采集时间</dt>
            <dd className="font-mono text-body">{beijingDateTime(snapshot.received_at)}</dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">资源版本</dt>
            <dd className="font-mono text-body">#{snapshot.resource_revision}</dd>
          </div>
        </dl>
      </PopoverContent>
    </Popover>
  );
}
