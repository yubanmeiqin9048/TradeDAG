import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, ChevronDown, Info, RefreshCw } from "lucide-react";

import { ACCOUNT_TOPICS, RESOURCE_TOPICS, queryKeys } from "@/shared/api/queries";
import { api, type AccountResourceIssueScope } from "@/shared/api/resources";
import { SecurityLabel, securityText } from "@/shared/components/security-label";
import { CountBadge } from "@/shared/ui/count-badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button, ButtonLink } from "@/shared/ui/button";
import { Card } from "@/shared/ui/card";
import { CopyableId } from "@/shared/ui/copy-button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/popover";
import { Skeleton } from "@/shared/ui/skeleton";
import { Tip } from "@/shared/ui/tooltip";
import { useAction } from "@/shared/hooks/use-command";
import { isLargeCashSyncDelta, isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/shared/lib/decimal";
import { beijingDateTime, shares, shortId, yuan } from "@/shared/lib/format";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

import {
  Figure,
  reconciliationIssues,
  reportReconciliation,
  type Account,
  type AccountResources,
  type BasicQuery,
  type ProjectionBasis,
  type Unassigned,
} from "./shared";

const PROJECTION_GROUP_LABEL = "交易决策口径（本地推算）";
const TERMINAL_SNAPSHOT_GROUP_LABEL = "终端实测快照";

const RESOURCE_ISSUE_SCOPES: Record<AccountResourceIssueScope, string> = {
  all: "全部资源",
  cash: "现金",
  holdings: "持仓",
  security: "证券",
};

function formatResourceIssue(issue: AccountResources["issues"][number]): string {
  const scope = issue.security ? securityText(issue.security) : RESOURCE_ISSUE_SCOPES[issue.scope];
  return `${scope} · ${issue.reason}`;
}

export function AccountStrip({
  account,
  unassigned,
  viewingUnassigned,
  onViewUnassigned,
  onRefreshed,
}: {
  account: BasicQuery<Account>;
  unassigned: BasicQuery<Unassigned>;
  viewingUnassigned: boolean;
  onViewUnassigned: () => void;
  onRefreshed: () => void;
}) {
  const refresh = useAction(api.refreshAccount);
  const reconciliation = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.account.reconciliation,
      queryFn: (signal) => api.accountReconciliation(signal),
      topics: ACCOUNT_TOPICS,
    }),
  );
  const resources = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.account.resources,
      queryFn: (signal) => api.accountResources(signal),
      topics: RESOURCE_TOPICS,
    }),
  );
  const latestCheck = reconciliation.data;
  const projectedResources = resources.data;
  const projectionBasis = projectedResources?.baseline;
  const cashSync = projectedResources?.cash_sync ?? latestCheck?.cash_sync ?? null;
  const hasCashSyncDelta = cashSync !== null && isNonZeroDecimal(cashSync.delta);
  const largeCashSyncDelta = hasCashSyncDelta && isLargeCashSyncDelta(cashSync.delta);
  const accountSnapshot = account.data;
  const unassignedAssets = unassigned.data;
  const missing =
    account.error && account.error.problem.code !== "not_found" ? account.error.problem.message : "尚无账户快照";
  const hasUnassignedCash = isPositiveDecimal(unassignedAssets?.cash);
  const hasUnassignedHoldings = (unassignedAssets?.holdings.length ?? 0) > 0;
  const projectedHoldingsUnknown =
    projectedResources?.issues.some((issue) => issue.scope === "all" || issue.scope === "holdings") ?? false;
  const projectedHoldingsCount =
    projectedResources && !projectedHoldingsUnknown ? String(projectedResources.holdings.length) : undefined;

  const refreshAccountAndReconcile = async () => {
    const snapshot = await refresh.run();
    if (!snapshot) return;
    void account.refetch();
    void unassigned.refetch();
    void reconciliation.refetch();
    void resources.refetch();
    onRefreshed();
    reportReconciliation(snapshot);
  };

  return (
    <Card className="@container flex-none overflow-hidden">
      <div className="grid grid-cols-1 divide-y divide-border-soft @[780px]:grid-cols-[1.12fr_1.32fr] @[780px]:divide-x @[780px]:divide-y-0">
        <div className="flex flex-col">
          <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 border-b border-border-soft bg-inset/75 px-3 py-1 text-[11px]">
            <span className="font-medium text-body">{PROJECTION_GROUP_LABEL}</span>
            {projectionBasis ? (
              <span className="inline-flex items-center gap-1 text-faint">
                <span>覆盖至 {projectionBasis.covered_through}</span>
                <ProjectionBasisPopover basis={projectionBasis} />
              </span>
            ) : (
              <span className="text-faint">等待首次完整核对基准</span>
            )}
          </div>
          <div className="grid flex-1 grid-cols-2 sm:grid-cols-4 [&>*]:px-3 [&>*]:py-2 [&>*:nth-child(even)]:border-l [&>*:nth-child(even)]:border-border-soft [&>*:nth-child(n+3)]:border-t [&>*:nth-child(n+3)]:border-border-soft sm:[&>*:nth-child(n+3)]:border-t-0 sm:[&>*+*]:border-l sm:[&>*+*]:border-border-soft">
            <Figure
              size="compact"
              label="推算可用现金"
              value={yuan(projectedResources?.available_cash)}
              unit={projectedResources?.available_cash != null ? "元" : undefined}
              loading={resources.isPending && !projectedResources}
            />
            <Popover>
              <PopoverTrigger
                disabled={!projectedResources}
                aria-label="查看账户推算持仓"
                className="group flex min-w-0 cursor-pointer flex-col justify-start text-left transition-colors hover:bg-overlay/[.025] disabled:cursor-default disabled:hover:bg-transparent"
              >
                <Figure
                  size="compact"
                  label="推算持仓"
                  labelAside={
                    projectedResources && (
                      <ChevronDown className="size-3 flex-none text-faint transition-colors group-hover:text-foreground" />
                    )
                  }
                  value={projectedHoldingsCount ?? "—"}
                  unit={projectedHoldingsCount != null ? "只" : undefined}
                  loading={resources.isPending && !projectedResources}
                />
              </PopoverTrigger>
              {projectedResources && (
                <PopoverContent align="start" className="w-[min(320px,calc(100vw-1rem))] p-3.5 text-2xs">
                  <div className="flex items-center justify-between gap-2 pb-2">
                    <div className="flex items-center gap-1.5">
                      <span className="text-xs font-semibold text-foreground">账户推算持仓</span>
                      {!projectedHoldingsUnknown && <CountBadge value={projectedResources.holdings.length} />}
                    </div>
                    <span className="text-2xs text-faint">本地费用规则</span>
                  </div>
                  <div className="max-h-64 overflow-auto border-t border-border-soft pt-2">
                    {projectedResources.holdings.length ? (
                      <table className="w-full text-right">
                        <thead>
                          <tr className="text-2xs font-medium whitespace-nowrap text-faint">
                            <th className="pr-2 pb-1.5 text-left font-medium">证券</th>
                            <th className="px-2 pb-1.5 font-medium">持有（股）</th>
                            <th className="pb-1.5 pl-2 font-medium">可卖（股）</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-border-soft">
                          {projectedResources.holdings.map((holding) => (
                            <tr key={`${holding.security.market}${holding.security.code}`}>
                              <td className="py-1.5 pr-2 text-left whitespace-nowrap">
                                <SecurityLabel security={holding.security} />
                              </td>
                              <td className="px-2 py-1.5 font-mono whitespace-nowrap text-body">
                                {holding.shares != null ? shares(holding.shares) : "—"}
                              </td>
                              <td className="py-1.5 pl-2 font-mono whitespace-nowrap text-body">
                                {holding.sellable_shares != null ? shares(holding.sellable_shares) : "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : projectedHoldingsUnknown ? (
                      <p className="py-2 text-body">推算持仓未知</p>
                    ) : (
                      <p className="py-2 text-faint">当前无持仓</p>
                    )}
                  </div>
                  {projectionBasis && (
                    <p className="mt-2 border-t border-border-soft pt-2 text-2xs text-faint">
                      基准实测 {beijingDateTime(projectionBasis.snapshot_received_at)} · 覆盖 {projectionBasis.covered_from} 至{" "}
                      {projectionBasis.covered_through}
                    </p>
                  )}
                </PopoverContent>
              )}
            </Popover>
            <button
              type="button"
              onClick={onViewUnassigned}
              className={cn(
                "flex min-w-0 flex-col justify-start text-left transition-colors hover:bg-overlay/[.025]",
                viewingUnassigned && "bg-muted/70",
              )}
            >
              <Figure
                size="compact"
                label="未分配现金"
                value={unassignedAssets ? yuan(unassignedAssets.cash) : "—"}
                unit={unassignedAssets ? "元" : undefined}
                loading={unassigned.isPending && !unassignedAssets}
                emphasis={hasUnassignedCash ? "info" : undefined}
              />
            </button>
            <button
              type="button"
              onClick={onViewUnassigned}
              className={cn(
                "flex min-w-0 flex-col justify-start text-left transition-colors hover:bg-overlay/[.025]",
                viewingUnassigned && "bg-muted/70",
              )}
            >
              <Figure
                size="compact"
                label="未分配持仓"
                value={unassignedAssets ? String(unassignedAssets.holdings.length) : "—"}
                unit={unassignedAssets ? "只" : undefined}
                loading={unassigned.isPending && !unassignedAssets}
                emphasis={hasUnassignedHoldings ? "info" : undefined}
              />
            </button>
          </div>
        </div>

        <div className="flex flex-col">
          <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 border-b border-border-soft bg-inset/75 px-3 py-1 text-[11px]">
            <span className="font-medium text-body">{TERMINAL_SNAPSHOT_GROUP_LABEL}</span>
            <span className="inline-flex items-center gap-1 text-faint">
              {accountSnapshot ? (
                <>
                  <span>采集于 {beijingDateTime(accountSnapshot.received_at)}</span>
                  <SnapshotPopover snapshot={accountSnapshot} />
                </>
              ) : account.isPending ? (
                <Skeleton className="h-3.5 w-28" />
              ) : (
                <span className="text-body">{missing}</span>
              )}
            </span>
          </div>
          <div className="flex flex-1 flex-col sm:flex-row">
            <div className="grid min-w-0 flex-1 grid-cols-2 min-[420px]:grid-cols-3 [&>*]:px-3 [&>*]:py-2 [&>*:nth-child(2)]:border-l [&>*:nth-child(2)]:border-border-soft [&>*:nth-child(3)]:col-span-2 [&>*:nth-child(3)]:border-t [&>*:nth-child(3)]:border-border-soft min-[420px]:[&>*:nth-child(3)]:col-span-1 min-[420px]:[&>*:nth-child(3)]:border-t-0 min-[420px]:[&>*:nth-child(3)]:border-l">
              <Figure
                size="compact"
                label="实测可用现金"
                value={accountSnapshot ? yuan(accountSnapshot.available_cash) : "—"}
                unit={accountSnapshot ? "元" : undefined}
                loading={account.isPending && !accountSnapshot}
              />
              <Figure
                size="compact"
                label="实测冻结现金"
                value={accountSnapshot ? yuan(accountSnapshot.frozen_cash) : "—"}
                unit={accountSnapshot ? "元" : undefined}
                loading={account.isPending && !accountSnapshot}
              />
              <Figure
                size="compact"
                label="实测持仓"
                value={accountSnapshot ? String(accountSnapshot.holdings.length) : "—"}
                unit={accountSnapshot ? "只" : undefined}
                loading={account.isPending && !accountSnapshot}
              />
            </div>

            <div className="flex flex-none items-center justify-end border-t border-border-soft bg-inset/30 px-3 py-1.5 sm:border-t-0 sm:border-l sm:py-2">
              <Tip content="补采委托和成交，核对交易归属、现金、持仓与冻结">
                <Button
                  size="sm"
                  variant="secondary"
                  pending={refresh.pending}
                  pendingText="采集中…"
                  onClick={() => void refreshAccountAndReconcile()}
                >
                  {!refresh.pending && <RefreshCw />}
                  刷新账户
                </Button>
              </Tip>
            </div>
          </div>
        </div>
      </div>

      {refresh.error && <ErrorBanner error={refresh.error} className="mx-3 my-2" />}

      {!!projectedResources?.issues.length && (
        <Banner tone="warn" variant="strip" className="border-t border-b-0 px-3.5 py-1.5 text-2xs leading-relaxed">
          <p>
            <span className="mr-2 font-medium text-foreground">本地推算受限</span>
            <span className="text-body">{projectedResources.issues.map(formatResourceIssue).join("；")}</span>
          </p>
        </Banner>
      )}

      {latestCheck && !latestCheck.complete && (
        <Banner tone="warn" variant="strip" className="border-t border-b-0 px-3.5 py-1.5 text-2xs leading-relaxed">
          <p>
            <span className="mr-2 font-medium text-foreground">账户核对未完成</span>
            <span className="text-body">{reconciliationIssues(latestCheck).join("；")}</span>
            <span className="ml-2 font-mono whitespace-nowrap text-muted-foreground">
              ·{" "}
              {latestCheck.snapshot
                ? `本轮实测于 ${beijingDateTime(latestCheck.snapshot.received_at)}`
                : `本轮核对于 ${beijingDateTime(latestCheck.checked_at)}`}
            </span>
          </p>
        </Banner>
      )}

      {cashSync && hasCashSyncDelta && (
        <Banner
          tone={largeCashSyncDelta ? "warn" : "info"}
          variant="strip"
          className="border-t border-b-0 px-3.5 py-1.5 text-2xs leading-relaxed"
        >
          <p>
            <span className="mr-2 font-medium text-foreground">
              {largeCashSyncDelta ? "大额现金同步差额提示" : "已按实测现金同步未分配余额"}
            </span>
            <span className="text-body">
              现金同步差额 <span className="font-mono font-medium">{signedYuan(cashSync.delta)} 元</span>
              （同步前未分配 {yuan(cashSync.previous_unassigned_cash)} 元 → 实测总现金{" "}
              {yuan(cashSync.measured_total_cash)} 元，同步后未分配 {yuan(cashSync.unassigned_cash)} 元）
            </span>
            <span className="ml-2 font-mono whitespace-nowrap text-muted-foreground">
              · 快照 {shortId(cashSync.account_snapshot_id, "A-")} · 同步于 {beijingDateTime(cashSync.synced_at)}
            </span>
          </p>
        </Banner>
      )}

      {!!unassignedAssets?.differences.length && (
        <Banner
          tone="warn"
          variant="strip"
          className="border-t border-b-0 px-3.5 py-1.5 text-2xs"
          action={
            <div className="flex items-center gap-1.5">
              {!viewingUnassigned && (
                <Button size="sm" variant="secondary" onClick={onViewUnassigned}>
                  查看未分配资产
                </Button>
              )}
              <ButtonLink to="/execution" size="sm" variant="secondary" className="gap-1">
                执行与核对
                <ArrowUpRight className="size-3" />
              </ButtonLink>
            </div>
          }
        >
          <span className="font-medium text-foreground">待核对差异 · 受影响交易不得继续：</span>
          <span className="text-body">{unassignedAssets.differences.join("；")}</span>
        </Banner>
      )}
    </Card>
  );
}

function ProjectionBasisPopover({ basis }: { basis: ProjectionBasis }) {
  return (
    <Popover>
      <PopoverTrigger
        aria-label="查看推算基准详情"
        className="grid size-4 flex-none cursor-pointer place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
      >
        <Info className="size-3" />
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[min(288px,calc(100vw-1rem))] p-3.5 text-2xs">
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
      <PopoverTrigger
        aria-label="查看账户快照详情"
        className="grid size-4 flex-none cursor-pointer place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
      >
        <Info className="size-3" />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[min(288px,calc(100vw-1rem))] p-3.5 text-2xs">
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
