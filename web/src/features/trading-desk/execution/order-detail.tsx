import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  Activity,
  FileSearch,
  FileText,
  Layers,
  Plus,
  Receipt,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { useMemo, useState, type Ref } from "react";

import type { ApiError } from "@/shared/api/client";
import { ORDER_TOPICS, PLAN_TOPICS, batchQueryOptions, planQueryOptions, queryKeys, workflowsPageQueryOptions } from "@/shared/api/queries";
import {
  api,
  type BookedFill,
  type Evidence,
  type Order,
  type Plan,
  type SimulatedMatch,
  type Unit,
  type Workflow,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { PeekLink } from "@/shared/components/quick-peek";
import { SecurityLabel } from "@/shared/components/security-label";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { DataTable, DataTableBody, DataTableCell, DataTableHead, DataTableHeader, DataTableRow, SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { CopyableId } from "@/shared/ui/copy-button";
import { CountBadge } from "@/shared/ui/count-badge";
import { EmptyState } from "@/shared/ui/empty-state";
import { PaginationBar, usePagination, type UsePaginationResult } from "@/shared/ui/pagination";
import { Progress } from "@/shared/ui/progress";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { toast } from "@/shared/ui/toast";
import { Tip } from "@/shared/ui/tooltip";
import { useCommand } from "@/shared/hooks/use-command";
import { useVisibleOnce } from "@/shared/hooks/use-visible-once";
import { avgFillPrice, sumDecimal } from "@/shared/lib/decimal";
import { UNKNOWN, beijingDateTime, beijingTime, formatPrice, shares, shortId, yuan, type PriceSecurity } from "@/shared/lib/format";
import { ACCEPTANCE, ENVIRONMENT_TRADE_LABEL, SEND_STATE, SIDE, type Tone } from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { useOrigin } from "@/shared/lib/return-link";
import { cn } from "@/shared/lib/utils";

import { EvidenceSheet } from "./evidence-sheet";
import {
  acceptanceTone,
  CANCEL,
  cancelTone,
  FACT_META,
  orderOutcomeBadge,
  orderTerminationLabel,
  sendTone,
  shortRunLabel,
  SIM_MATCH_MODE,
  SIM_MATCH_OUTCOME,
  terminationTone,
} from "./helpers";

export function OrderDetail({
  order,
  unitMap,
  offList,
  onBackToList,
  onChanged,
}: {
  order: Order;
  unitMap: Map<string, Unit>;
  offList: boolean;
  onBackToList: () => void;
  onChanged: () => void;
}) {
  const id = order.order_id;
  const from = useOrigin();
  const isSimulated = order.environment === "simulated";
  const plan = useQuery(planQueryOptions(order.plan_id, { topics: PLAN_TOPICS }));
  const p = plan.data;
  const batch = useQuery(batchQueryOptions(p?.batch_id ?? "", { enabled: Boolean(p?.batch_id) }));
  const workflows = useQuery(
    workflowsPageQueryOptions({ limit: 200 }, { enabled: Boolean(batch.data?.workflow_id) }),
  );

  const fillsView = useVisibleOnce<HTMLElement>();
  const rightView = useVisibleOnce<HTMLElement>();
  const [fillsOrder, setFillsOrder] = useState<SortOrder>("asc");
  const [evidenceOrder, setEvidenceOrder] = useState<SortOrder>("asc");
  const [matchesOrder, setMatchesOrder] = useState<SortOrder>("asc");
  const fillsPaging = usePagination({ initialPageSize: 20, scopeKey: `${id}:${fillsOrder}` });
  const evidencePaging = usePagination({ initialPageSize: 20, scopeKey: `${id}:${evidenceOrder}` });
  const matchesPaging = usePagination({ initialPageSize: 20, scopeKey: `${id}:${matchesOrder}` });
  const fills = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.orders.fills(id, {
        offset: fillsPaging.offset,
        limit: fillsPaging.pageSize,
        order: fillsOrder,
      }),
      queryFn: (s) =>
        api.fills(id, { offset: fillsPaging.offset, limit: fillsPaging.pageSize, order: fillsOrder }, s),
      topics: ORDER_TOPICS,
      enabled: fillsView.visible,
    }),
  );
  const evidence = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.orders.evidence(id, {
        offset: evidencePaging.offset,
        limit: evidencePaging.pageSize,
        order: evidenceOrder,
      }),
      queryFn: (s) =>
        api.evidence(id, { offset: evidencePaging.offset, limit: evidencePaging.pageSize, order: evidenceOrder }, s),
      topics: ORDER_TOPICS,
      enabled: !isSimulated && rightView.visible,
    }),
  );
  const matches = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.orders.matches(id, {
        offset: matchesPaging.offset,
        limit: matchesPaging.pageSize,
        order: matchesOrder,
      }),
      queryFn: (s) =>
        api.orderMatches(id, { offset: matchesPaging.offset, limit: matchesPaging.pageSize, order: matchesOrder }, s),
      topics: ORDER_TOPICS,
      enabled: isSimulated && rightView.visible,
    }),
  );
  const query = useCommand(api.queryOrder);
  const cancel = useCommand(api.cancelOrder);

  const [cancelOpen, setCancelOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [evidenceSession, setEvidenceSession] = useState(0);

  const [outcomeLabel, outcomeTone] = orderOutcomeBadge(order, "full");
  const security = p?.position.security ?? order.security ?? undefined;
  const side = p?.side ?? order.side ?? undefined;
  const unitId = p?.position.unit_id ?? order.unit_id ?? undefined;
  const limitPrice = p?.limit_price ?? order.limit_price ?? undefined;
  const unitName = unitId ? (unitMap.get(unitId)?.config.name ?? shortId(unitId, "U-")) : undefined;
  const wfMap = useMemo(
    () => new Map<string, Workflow>((workflows.data?.items ?? []).map((w) => [w.workflow_id, w])),
    [workflows.data],
  );
  const workflowName = batch.data ? (wfMap.get(batch.data.workflow_id)?.name ?? shortId(batch.data.workflow_id, "W-")) : undefined;

  const fillItems = fills.data?.items ?? [];
  const evidenceItems = evidence.data?.items ?? [];
  const matchItems = matches.data?.items ?? [];
  const isReconciled = order.reconciliation === "reconciled";
  const canCancel = Boolean(order.actions?.can_cancel);
  const showCancelAction = !isReconciled || canCancel;
  const cancelDisabledReason = !canCancel && !isReconciled ? (order.actions?.cancel_blocked_reason ?? null) : null;
  const canQuery = Boolean(order.actions?.can_query);
  const canAddEvidence = Boolean(order.actions?.can_add_evidence);
  const isUnknown = Boolean(order.actions?.is_unknown);

  const changed = () => {
    onChanged();
    if (fillsView.visible) void fills.refetch();
    if (isSimulated) {
      if (rightView.visible) void matches.refetch();
    } else if (rightView.visible) {
      void evidence.refetch();
    }
  };

  const handleQuery = async () => {
    const updated = await query.run(id);
    if (updated) {
      changed();
      const [nextLabel] = orderOutcomeBadge(updated, "full");
      toast.success(
        "已查询最新状态",
        `${shortId(id, "O-")} · ${nextLabel}（成交 ${shares(updated.filled_shares)} 股）`,
      );
    }
  };

  const handleCancel = async () => {
    const updated = await cancel.run(id);
    if (updated) {
      changed();
      toast.success(
        isSimulated ? "已撤销模拟余单" : "撤单请求已提交",
        isSimulated
          ? `${shortId(id, "O-")} · 余量已撤销并释放虚拟预占`
          : `${shortId(id, "O-")} · 撤单状态：${CANCEL[updated.cancel_state]}`,
      );
    }
  };

  const plannedShares = p?.shares ?? order.planned_shares ?? 0;
  const fillRatio =
    plannedShares > 0 ? Math.min(100, Math.round((order.filled_shares / plannedShares) * 100)) : null;
  const remainingShares = order.remaining_shares ?? null;
  const avgPrice = avgFillPrice(order.filled_amount, order.filled_shares, security);

  const needsActionPrimary = canAddEvidence && (order.reconciliation === "needs_evidence" || isUnknown);
  const terminationText = orderTerminationLabel(order);
  const executionStatusText =
    order.termination === "open"
      ? order.filled_shares > 0
        ? "部分成交"
        : isSimulated
          ? "挂单等待"
          : "挂单中"
      : terminationText;
  const simLedgerStatus: [string, Tone] =
    order.termination === "filled"
      ? ["已入虚拟账本", "ok"]
      : order.termination === "remainder_cancelled"
        ? [order.filled_shares > 0 ? "已入账 · 余量释放" : "预占已释放", "mute"]
        : [order.filled_shares > 0 ? "余量预占中" : "资金/持仓预占中", "live"];
  const liveReconStatus: [string, Tone] =
    order.reconciliation === "reconciled"
      ? ["已核对入账", "ok"]
      : order.reconciliation === "needs_evidence"
        ? ["需补录凭证", "warn"]
        : ["等待终端回报", "live"];

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4">
      {offList && (
        <Banner
          tone="info"
          variant="inline"
          action={
            <Button size="sm" variant="secondary" onClick={onBackToList}>
              切换至全部列表
            </Button>
          }
        >
          正在通过直达链接查看委托 <span className="font-mono font-medium">{shortId(id, "O-")}</span>（当前不在左侧筛选队列中）。
        </Banner>
      )}

      <Card className="flex-none overflow-hidden">
        <div className="flex flex-wrap items-start justify-between gap-4 px-[18px] pt-4 pb-3.5">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <EnvironmentPill environment={order.environment} full />
              <Badge tone={outcomeTone} dot>
                {outcomeLabel}
              </Badge>
              {unitId && unitName && (
                <PeekLink
                  target={{ kind: "unit", id: unitId }}
                  className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5 text-2xs text-muted-foreground transition-colors hover:text-foreground"
                >
                  <Layers className="size-2.5 text-faint" />
                  {unitName}
                </PeekLink>
              )}
            </div>

            <h2 className="mt-2 flex flex-wrap items-baseline gap-x-2 gap-y-1 text-lg font-semibold">
              {security && side ? (
                <>
                  <span className={side === "buy" ? "text-buy-fg" : "text-sell-fg"}>{SIDE[side]}</span>
                  <span className="text-[16px] text-foreground">
                    <SecurityLabel security={security} />
                  </span>
                  {plannedShares > 0 && (
                    <span className="text-xs font-normal text-muted-foreground">
                      委托 {shares(plannedShares)} 股
                      {limitPrice && (
                        <>
                          {" · 限价 "}
                          <span className="font-mono text-body">{formatPrice(limitPrice, security)}</span> 元
                        </>
                      )}
                    </span>
                  )}
                </>
              ) : (
                <span>委托 {shortId(id, "O-")}</span>
              )}
            </h2>

            <div className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-2xs text-faint">
              {isSimulated ? (
                <span className="font-mono text-muted-foreground">
                  提交于 {order.effective_at ? beijingDateTime(order.effective_at) : UNKNOWN}
                </span>
              ) : (
                <>
                  {order.trading_date && (
                    <>
                      <span className="font-mono text-muted-foreground">交易日 {order.trading_date}</span>
                      <span aria-hidden className="text-border">·</span>
                    </>
                  )}
                  {order.external_order_id ? (
                    <CopyableId
                      value={order.external_order_id}
                      label="券商委托编号"
                      display={`券商编号 ${order.external_order_id}`}
                    />
                  ) : (
                    <span className="font-mono">券商编号 {UNKNOWN}</span>
                  )}
                </>
              )}
              <span aria-hidden className="text-border">·</span>
              <CopyableId value={id} prefix="O-" label="委托编号" />
            </div>
          </div>

          <div className="flex flex-none flex-wrap items-center gap-2">
            {canQuery && (
              <Tip content="按原委托身份向终端查询最新状态，不会重复下单">
                <Button
                  size="sm"
                  variant="secondary"
                  pending={query.pending}
                  pendingText="查询中…"
                  onClick={() => void handleQuery()}
                >
                  {!query.pending && <RefreshCw />}
                  {query.uncertain ? "重试查询" : "查询终端"}
                </Button>
              </Tip>
            )}
            {canAddEvidence && (
              <Button size="sm" variant={needsActionPrimary ? "primary" : "secondary"} onClick={() => setEvidenceOpen(true)}>
                <Plus />
                补录证据
              </Button>
            )}
            {showCancelAction && (
              <Button
                size="sm"
                variant="ghost"
                disabled={!canCancel}
                pending={cancel.pending}
                pendingText={isSimulated ? "撤销中…" : "请求中…"}
                onClick={() => setCancelOpen(true)}
              >
                {!cancel.pending && <XCircle />}
                {cancel.uncertain ? "重试撤单" : isSimulated ? "撤销余单" : "撤单"}
              </Button>
            )}
          </div>
        </div>

        {!isSimulated && isUnknown && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0">
            委托可能已发送，结果未知。系统不会重发，请向终端查询状态，或依据券商凭证补录证据。
          </Banner>
        )}
        {!isSimulated && !isUnknown && order.reconciliation === "needs_evidence" && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0">
            当前缺少终态或成交凭证，请补录券商证据以完成核对并入账至单元持仓与资金。
          </Banner>
        )}
        {isSimulated && order.waiting_reason && (
          <Banner tone="info" variant="strip" className="border-t border-b-0">
            <span className="font-semibold">当前挂单原因：</span>
            <span>{order.waiting_reason}</span>
          </Banner>
        )}

        {isSimulated ? (
          <div className="grid grid-cols-2 border-t border-border-soft bg-overlay/[.018] sm:grid-cols-4 [&>div]:px-[18px] [&>div]:py-3 [&>div:nth-child(even)]:border-l [&>div:nth-child(even)]:border-border-soft [&>div:nth-child(n+3)]:border-t [&>div:nth-child(n+3)]:border-border-soft sm:[&>div:nth-child(n+3)]:border-t-0 sm:[&>div+div]:border-l sm:[&>div+div]:border-border-soft">
            <StageCell
              label="提交时间"
              value={order.effective_at ? beijingTime(order.effective_at) : "已生效"}
              tone="ok"
            />
            <StageCell
              label="成交状态"
              value={executionStatusText}
              tone={terminationTone(order.termination, order.send_state)}
              calm={isReconciled && order.termination === "remainder_cancelled"}
            />
            <StageCell
              label="未成余量"
              value={remainingShares != null ? `${shares(remainingShares)} 股` : UNKNOWN}
              tone={remainingShares && remainingShares > 0 ? "live" : "mute"}
            />
            <StageCell label="账本状态" value={simLedgerStatus[0]} tone={simLedgerStatus[1]} />
          </div>
        ) : (
          <div className="grid grid-cols-2 border-t border-border-soft bg-overlay/[.018] sm:grid-cols-4 [&>div]:px-[18px] [&>div]:py-3 [&>div:nth-child(even)]:border-l [&>div:nth-child(even)]:border-border-soft [&>div:nth-child(n+3)]:border-t [&>div:nth-child(n+3)]:border-border-soft sm:[&>div:nth-child(n+3)]:border-t-0 sm:[&>div+div]:border-l sm:[&>div+div]:border-border-soft">
            <StageCell label="终端报单" value={SEND_STATE[order.send_state]} tone={sendTone(order.send_state)} />
            <StageCell label="券商受理" value={ACCEPTANCE[order.acceptance]} tone={acceptanceTone(order.acceptance)} />
            <StageCell
              label="成交结果"
              value={executionStatusText}
              tone={terminationTone(order.termination, order.send_state)}
              calm={isReconciled && order.termination === "remainder_cancelled"}
            />
            {order.cancel_state !== "none" ? (
              <StageCell label="撤单状态" value={CANCEL[order.cancel_state]} tone={cancelTone(order.cancel_state)} />
            ) : (
              <StageCell label="核对入账" value={liveReconStatus[0]} tone={liveReconStatus[1]} />
            )}
          </div>
        )}

        <div className="grid grid-cols-1 divide-y divide-border-soft border-t border-border-soft sm:grid-cols-3 sm:divide-x sm:divide-y-0 [&>div]:px-[18px] [&>div]:py-3.5">
          <div className="min-w-0">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-2xs text-faint">已成交</span>
              {fillRatio !== null && (
                <span className="font-mono text-2xs font-medium text-muted-foreground">{fillRatio}%</span>
              )}
            </div>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {shares(order.filled_shares)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">股</em>
            </b>
            {plannedShares > 0 && side && (
              <div className="mt-2">
                <Progress
                  value={fillRatio ?? 0}
                  aria-label="成交进度"
                  indicatorClassName={side === "buy" ? "bg-buy" : "bg-sell"}
                />
                <p className="mt-1 font-mono text-[11px] text-faint">
                  委托 {shares(plannedShares)} 股
                  {remainingShares !== null && remainingShares > 0 && ` · 余量 ${shares(remainingShares)} 股`}
                </p>
              </div>
            )}
          </div>

          <div className="min-w-0">
            <span className="block text-2xs text-faint">成交金额</span>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {yuan(order.filled_amount)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">元</em>
            </b>
            <p className="mt-1.5 font-mono text-[11px] text-faint">
              {avgPrice
                ? `成交均价 ${avgPrice} 元`
                : limitPrice
                  ? `委托限价 ${formatPrice(limitPrice, security)} 元`
                  : "暂无成交均价"}
            </p>
          </div>

          <div className="min-w-0">
            <span className="block text-2xs text-faint">交易费用</span>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {yuan(order.calculated_fee)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">元</em>
            </b>
            <p className="mt-1.5 font-mono text-[11px] text-faint">
              {p ? `计划预估 ${yuan(p.estimated_fee)} 元` : "按当前 A 股费用规则核算"}
            </p>
          </div>
        </div>

        {p && (
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 border-t border-border-soft bg-overlay/[.018] px-[18px] py-2.5 text-2xs">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="font-medium text-muted-foreground">来源</span>
              {batch.data ? (
                <>
                  <Link
                    to="/workflows/$workflowId" params={{ workflowId: batch.data.workflow_id }} search={{ from }}
                    className="font-medium text-foreground hover:underline"
                  >
                    {workflowName}
                  </Link>
                  <span aria-hidden className="text-border">·</span>
                  <Tip content={`完整轮次编号：${batch.data.run_id}`}>
                    <Link
                      to="/workflows/$workflowId/runs/$runId" params={{ workflowId: batch.data.workflow_id, runId: batch.data.run_id }} search={{ from }}
                      className="font-mono text-muted-foreground hover:text-foreground hover:underline"
                    >
                      轮次 {shortRunLabel(batch.data.run_id)}
                    </Link>
                  </Tip>
                  <span aria-hidden className="text-border">·</span>
                </>
              ) : null}
              <Tip content={`完整计划编号：${p.plan_id}`}>
                <PeekLink
                  target={{ kind: "plan", id: p.plan_id }}
                  className="font-mono text-muted-foreground hover:text-foreground hover:underline"
                >
                  计划 {shortId(p.plan_id, "P-")}
                </PeekLink>
              </Tip>
              {p.cycle_id && (
                <>
                  <span aria-hidden className="text-border">·</span>
                  <Link
                    to="/units/$unitId" params={{ unitId: p.position.unit_id }} search={{ from }}
                    className="font-mono text-muted-foreground hover:text-foreground hover:underline"
                  >
                    模拟周期 {shortId(p.cycle_id, "C-")}
                  </Link>
                </>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px] text-faint">
              <span>节点 {p.main_node_id}</span>
              <span>批次 {shortId(p.batch_id, "B-")}</span>
            </div>
          </div>
        )}

        {(cancelDisabledReason || query.error || cancel.error) && (
          <div className="flex flex-col gap-2 border-t border-border-soft bg-overlay/[.018] px-[18px] py-2.5">
            {cancelDisabledReason && (
              <p className="flex items-center gap-1.5 text-2xs text-faint">
                <ShieldAlert aria-hidden className="size-3 flex-none" />
                <span>撤单不可用：{cancelDisabledReason}</span>
              </p>
            )}
            <ErrorBanner error={query.error} />
            <ErrorBanner error={cancel.error} />
          </div>
        )}
      </Card>

      <div className="grid min-h-[300px] flex-1 grid-cols-1 gap-4 xl:grid-cols-2">
        <BookedFillsCard
          ref={fillsView.ref}
          fills={fills}
          items={fillItems}
          isSimulated={isSimulated}
          security={security}
          pagination={fillsPaging}
          order={fillsOrder}
          onOrderChange={setFillsOrder}
        />
        {isSimulated ? (
          <SimulatedMatchesCard
            ref={rightView.ref}
            matches={matches}
            items={matchItems}
            side={p?.side}
            security={p?.position.security}
            pagination={matchesPaging}
            order={matchesOrder}
            onOrderChange={setMatchesOrder}
          />
        ) : (
          <EvidenceCard
            ref={rightView.ref}
            evidence={evidence}
            items={evidenceItems}
            pagination={evidencePaging}
            order={evidenceOrder}
            onOrderChange={setEvidenceOrder}
            onAdd={canAddEvidence ? () => setEvidenceOpen(true) : undefined}
          />
        )}
      </div>

      <ConfirmDialog
        open={cancelOpen}
        onOpenChange={setCancelOpen}
        tone="danger"
        title={isSimulated ? "确认撤销模拟余单" : "确认请求撤单"}
        description={
          isSimulated
            ? "将在本地立即撤销该模拟委托尚未成交的余量，并释放对应虚拟资金或持仓预占；已成交部分不受影响，不会访问交易终端。"
            : "将向交易终端发出撤单请求，仅撤销该原单尚未成交的余量；已经成交的部分不受影响。"
        }
        confirmLabel={isSimulated ? "确认撤销模拟余单" : "确认撤单"}
        cancelLabel="暂不撤单"
        pending={cancel.pending}
        details={
          <dl className="grid grid-cols-[72px_minmax(0,1fr)] gap-y-1.5">
            <dt className="text-faint">交易类型</dt>
            <dd className="font-medium text-foreground">{ENVIRONMENT_TRADE_LABEL[order.environment]}</dd>
            {unitName && (
              <>
                <dt className="text-faint">交易单元</dt>
                <dd className="font-medium text-foreground">{unitName}</dd>
              </>
            )}
            <dt className="text-faint">原单编号</dt>
            <dd className="truncate font-mono">{id}</dd>
            {p && (
              <>
                <dt className="text-faint">委托标的</dt>
                <dd className="font-mono">
                  <span
                    className={cn(
                      "mr-1.5 font-sans font-medium",
                      p.side === "buy" ? "text-buy-fg" : "text-sell-fg",
                    )}
                  >
                    {SIDE[p.side]}
                  </span>
                  <SecurityLabel security={p.position.security} /> · 限价 {formatPrice(p.limit_price, p.position.security)} 元
                </dd>
              </>
            )}
            {!isSimulated && (
              <>
                <dt className="text-faint">券商编号</dt>
                <dd className="font-mono">{order.external_order_id ?? UNKNOWN}</dd>
              </>
            )}
            <dt className="text-faint">成交进度</dt>
            <dd className="font-mono">
              已成 {shares(order.filled_shares)} 股
              {p ? ` / 计划 ${shares(p.shares)} 股` : ""}
              {remainingShares != null && remainingShares > 0 ? `（余 ${shares(remainingShares)} 股）` : ""}
            </dd>
          </dl>
        }
        onConfirm={handleCancel}
      />

      {canAddEvidence && (
        <EvidenceSheet
          key={`${order.order_id}-${evidenceSession}`}
          open={evidenceOpen}
          onOpenChange={setEvidenceOpen}
          order={order}
          plan={p}
          onDone={() => {
            setEvidenceOpen(false);
            setEvidenceSession((n) => n + 1);
            changed();
          }}
        />
      )}
    </div>
  );
}

function StageCell({
  label,
  value,
  tone,
  calm = false,
}: {
  label: string;
  value: string;
  tone: Tone;
  calm?: boolean;
}) {
  return (
    <div className="min-w-0">
      <div className="text-2xs text-faint">{label}</div>
      <div className="mt-1 flex items-center gap-1.5">
        <StatusDot tone={tone} />
        <b
          className={cn(
            "truncate text-xs font-semibold",
            tone === "fail"
              ? "text-fail-fg"
              : tone === "warn" && !calm
                ? "text-foreground"
                : tone === "live"
                  ? "text-foreground"
                  : tone === "mute"
                    ? "text-body"
                    : "text-foreground",
          )}
        >
          {value}
        </b>
      </div>
    </div>
  );
}

function BookedFillsCard({
  ref,
  fills,
  items,
  isSimulated,
  security,
  pagination,
  order,
  onOrderChange,
}: {
  ref: Ref<HTMLElement>;
  fills: UseQueryResult<{ items: BookedFill[]; total: number; refreshed_at: string }, ApiError>;
  items: BookedFill[];
  isSimulated: boolean;
  security?: PriceSecurity;
  pagination: UsePaginationResult;
  order: SortOrder;
  onOrderChange: (next: SortOrder) => void;
}) {
  const totalShares = useMemo(() => items.reduce((n, f) => n + f.shares, 0), [items]);
  const totalAmount = useMemo(() => sumDecimal(items.map((f) => f.amount)), [items]);

  return (
    <Card ref={ref} className="flex min-h-0 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            成交明细
            {fills.data && <CountBadge value={fills.data.total} />}
          </>
        }
        hint={isSimulated ? "已计入虚拟单元持仓与资金" : "核对后计入单元持仓与资金"}
        aside={
          <div className="flex items-center gap-2">
            {items.length > 0 && (
              <span className="font-mono text-2xs text-muted-foreground">
                {shares(totalShares)} 股 · {yuan(totalAmount)} 元
              </span>
            )}
            <SortOrderToggle
              size="xs"
              order={order}
              onChange={onOrderChange}
              ascLabel="最早在前"
              descLabel="最新在前"
            />
          </div>
        }
      />

      {fills.isPending && !fills.data ? (
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-7 w-full" />
          <Skeleton className="h-7 w-full" />
          <Skeleton className="h-7 w-5/6" />
        </div>
      ) : fills.error && items.length === 0 ? (
        <EmptyState
          compact
          tone="warn"
          title="成交明细读取失败"
          description={fills.error.problem.message}
          className="min-h-0 flex-1"
          action={
            <Button size="sm" variant="secondary" onClick={() => void fills.refetch()}>
              <RefreshCw />
              重试
            </Button>
          }
        />
      ) : items.length > 0 ? (
        <DataTable containerClassName="min-h-0 flex-1 overflow-auto">
          <DataTableHeader>
              <tr>
                <DataTableHead className="first:pl-4">交易日 / 编号</DataTableHead>
                <DataTableHead numeric>成交价（元）</DataTableHead>
                <DataTableHead numeric>股数</DataTableHead>
                <DataTableHead numeric className="last:pr-4">成交金额（元）</DataTableHead>
              </tr>
            </DataTableHeader>
            <DataTableBody>
              {items.map((f) => {
                const codeVal = isSimulated ? f.fill_id : f.broker_fill_id || f.fill_id;
                const displayVal = isSimulated ? shortId(f.fill_id, "F-") : f.broker_fill_id || shortId(f.fill_id, "F-");
                const fillPrice = avgFillPrice(f.amount, f.shares, security);
                return (
                  <DataTableRow key={f.fill_id}>
                    <DataTableCell className="first:pl-4">
                      <div className="font-mono text-xs text-foreground">{f.trading_date}</div>
                      <div className="mt-0.5 text-2xs text-faint">
                        <CopyableId value={codeVal} label="成交编号" display={displayVal} />
                      </div>
                    </DataTableCell>
                    <DataTableCell numeric className="font-mono tabular-nums text-body">
                      {fillPrice ?? "—"}
                    </DataTableCell>
                    <DataTableCell numeric className="tabular-nums">{shares(f.shares)}</DataTableCell>
                    <DataTableCell numeric className="font-medium tabular-nums last:pr-4">{yuan(f.amount)}</DataTableCell>
                  </DataTableRow>
                );
              })}
            </DataTableBody>
            {items.length > 1 && (
              <tfoot className="sticky bottom-0 bg-card shadow-[inset_0_1px_0_var(--border-soft)]">
                <tr className="bg-overlay/[.018] text-2xs font-semibold [&>td]:h-8 [&>td]:px-4 [&>td]:text-right [&>td:first-child]:text-left">
                  <td colSpan={2} className="text-muted-foreground">
                    合计（{items.length} 笔）
                  </td>
                  <td className="font-mono tabular-nums">{shares(totalShares)}</td>
                  <td className="font-mono tabular-nums">{yuan(totalAmount)}</td>
                </tr>
              </tfoot>
            )}
          </DataTable>
      ) : (
        <EmptyState
          compact
          icon={Receipt}
          title="尚无入账成交"
          description={
            isSimulated
              ? "模拟委托生效后将按实时有效盘口或集合竞价撮合成交并入账"
              : "补录券商证据并核对后，成交会出现在这里"
          }
          className="min-h-0 flex-1"
        />
      )}

      {fills.data && (
        <PaginationBar
          density="compact"
          className="flex-none"
          page={pagination.page}
          pageSize={pagination.pageSize}
          total={fills.data.total}
          itemCount={items.length}
          onPageChange={pagination.setPage}
          onPageSizeChange={pagination.setPageSize}
          pageSizeOptions={[20, 50, 100]}
        />
      )}
    </Card>
  );
}

function SimulatedMatchesCard({
  ref,
  matches,
  items,
  side,
  security,
  pagination,
  order,
  onOrderChange,
}: {
  ref: Ref<HTMLElement>;
  matches: UseQueryResult<{ items: SimulatedMatch[]; total: number; refreshed_at: string }, ApiError>;
  items: SimulatedMatch[];
  side: Plan["side"] | undefined;
  security?: PriceSecurity;
  pagination: UsePaginationResult;
  order: SortOrder;
  onOrderChange: (next: SortOrder) => void;
}) {
  return (
    <Card ref={ref} className="flex min-h-0 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            模拟撮合记录
            {matches.data && <CountBadge value={matches.data.total} />}
          </>
        }
        hint="按实时对手盘五档与集合竞价撮合，非券商真实成交凭证"
        aside={
          <div className="flex items-center gap-2">
            <SortOrderToggle
              size="xs"
              order={order}
              onChange={onOrderChange}
              ascLabel="最早在前"
              descLabel="最新在前"
            />
            <Button size="sm" variant="ghost" onClick={() => void matches.refetch()}>
              <RefreshCw className="size-3" />
              刷新
            </Button>
          </div>
        }
      />

      {matches.isPending && !matches.data ? (
        <div className="flex flex-col gap-3 p-4">
          <Skeleton className="h-20 w-full" />
          <Skeleton className="h-20 w-full" />
        </div>
      ) : matches.error && items.length === 0 ? (
        <EmptyState
          compact
          tone="warn"
          title="撮合依据读取失败"
          description={matches.error.problem.message}
          className="min-h-0 flex-1"
          action={
            <Button size="sm" variant="secondary" onClick={() => void matches.refetch()}>
              <RefreshCw />
              重试
            </Button>
          }
        />
      ) : items.length > 0 ? (
        <ul className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
          {items.map((m) => (
            <SimulatedMatchLine key={m.match_id} match={m} side={side} security={security} />
          ))}
        </ul>
      ) : (
        <EmptyState
          compact
          icon={Activity}
          title="尚无撮合依据记录"
          description="模拟委托生效后，收到新的有效实时盘口或到达集合竞价时点将记录撮合依据"
          className="min-h-0 flex-1"
        />
      )}

      {matches.data && (
        <PaginationBar
          density="compact"
          className="flex-none"
          page={pagination.page}
          pageSize={pagination.pageSize}
          total={matches.data.total}
          itemCount={items.length}
          onPageChange={pagination.setPage}
          onPageSizeChange={pagination.setPageSize}
          pageSizeOptions={[20, 50, 100]}
        />
      )}
    </Card>
  );
}

function SimulatedMatchLine({
  match: m,
  side,
  security,
}: {
  match: SimulatedMatch;
  side: Plan["side"] | undefined;
  security?: PriceSecurity;
}) {
  const [outcomeLabel, outcomeTone] = SIM_MATCH_OUTCOME[m.outcome];
  const isAuction = m.mode === "open_auction" || m.mode === "close_auction";
  const levelPrefix = side === "buy" ? "卖" : side === "sell" ? "买" : "档";
  const hasFee = Boolean(m.fee_delta && m.fee_delta !== "0" && m.fee_delta !== "0.00");
  const primaryTime = m.quote_source_time ? beijingDateTime(m.quote_source_time) : null;
  const receivedTime = m.quote_received_at ? beijingDateTime(m.quote_received_at) : null;
  const observedTime = beijingDateTime(m.observed_at);

  const metaNotes: string[] = [];
  if (!m.quote_received_at) {
    metaNotes.push("采集时间不可用");
  } else if (receivedTime && receivedTime !== primaryTime) {
    metaNotes.push(`盘口采集 ${receivedTime}`);
  }
  if (!primaryTime || (observedTime !== primaryTime && observedTime !== receivedTime)) {
    metaNotes.push(`判定 ${observedTime}`);
  }
  if (m.quote_sequence != null) {
    metaNotes.push(`行情序号 ${m.quote_sequence}`);
  }

  return (
    <li className="px-4 py-3 transition-colors hover:bg-overlay/[.015]">
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge tone={outcomeTone} dot>
          {outcomeLabel}
        </Badge>
        <Badge tone="mute">{SIM_MATCH_MODE[m.mode]}</Badge>
        <span
          className={cn(
            "ml-auto font-mono text-2xs whitespace-nowrap tabular-nums",
            primaryTime ? "text-muted-foreground" : "font-sans font-medium text-body",
          )}
        >
          {primaryTime ? `行情 ${primaryTime}` : "行情时间不可用"}
        </span>
      </div>

      <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-2xs">
        {m.filled_shares > 0 ? (
          <>
            <span className="text-muted-foreground">
              本次成交 <b className="font-mono font-semibold text-foreground tabular-nums">+{shares(m.filled_shares)} 股</b>
            </span>
            <span className="font-mono text-body tabular-nums">金额 {yuan(m.filled_amount)} 元</span>
            {hasFee && <span className="font-mono text-muted-foreground tabular-nums">费用 {yuan(m.fee_delta)} 元</span>}
            {m.remaining_shares > 0 ? (
              <span className="font-mono text-muted-foreground tabular-nums">余 {shares(m.remaining_shares)} 股</span>
            ) : m.cumulative_filled_shares > m.filled_shares ? (
              <span className="font-mono text-faint tabular-nums">累计 {shares(m.cumulative_filled_shares)} 股</span>
            ) : null}
          </>
        ) : (
          <span className="font-mono text-muted-foreground tabular-nums">
            本次未成交 · 剩余 {shares(m.remaining_shares)} 股
          </span>
        )}
      </div>

      {isAuction && (
        <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md border border-border-soft bg-inset/60 px-2.5 py-1.5 text-2xs">
          <span>
            竞价成交价：
            <b className="font-mono font-semibold text-foreground">
              {m.auction_price != null ? `${formatPrice(m.auction_price, security)} 元` : "数据缺失"}
            </b>
          </span>
          <span>
            竞价成交量：
            <b className="font-mono font-semibold text-foreground">
              {m.auction_shares != null ? `${shares(m.auction_shares)} 股` : "数据缺失"}
            </b>
          </span>
        </div>
      )}

      {m.levels.length > 0 && (
        <div className="mt-2 overflow-x-auto rounded-md border border-border-soft bg-inset/50">
          <table className="w-full text-[11px]">
            <thead>
              <tr className="border-b border-border-soft text-faint [&>th]:px-2.5 [&>th]:py-1 [&>th]:text-right [&>th]:font-medium [&>th:first-child]:text-left">
                <th>档位</th>
                <th>价格</th>
                <th>成交股数</th>
                <th>金额（元）</th>
                <th>对手盘量</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft font-mono tabular-nums">
              {m.levels.map((lv) => {
                const reduced = lv.available_shares !== lv.visible_shares;
                return (
                  <tr key={lv.fill_id} className="[&>td]:px-2.5 [&>td]:py-1 [&>td]:text-right [&>td:first-child]:text-left">
                    <td className="font-sans text-muted-foreground">
                      {levelPrefix}
                      {lv.rank}
                    </td>
                    <td className="font-medium text-foreground">{formatPrice(lv.price, security)}</td>
                    <td className="font-semibold text-foreground">{shares(lv.filled_shares)}</td>
                    <td className="text-body">{yuan(lv.amount)}</td>
                    <td className="text-muted-foreground">
                      {reduced ? (
                        <Tip content={`本单前可用 ${shares(lv.available_shares)} 股，盘口挂量 ${shares(lv.visible_shares)} 股`}>
                          <span>
                            可用 {shares(lv.available_shares)} / {shares(lv.visible_shares)}
                          </span>
                        </Tip>
                      ) : (
                        shares(lv.visible_shares)
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {m.waiting_reason && (
        <p className="mt-2 rounded-md border border-border-soft bg-inset px-2.5 py-1.5 text-2xs leading-relaxed text-body">
          {m.waiting_reason}
        </p>
      )}

      {metaNotes.length > 0 && (
        <p className="mt-2 font-mono text-[11px] text-faint tabular-nums">{metaNotes.join(" · ")}</p>
      )}
    </li>
  );
}

function EvidenceCard({
  ref,
  evidence,
  items,
  pagination,
  order,
  onOrderChange,
  onAdd,
}: {
  ref: Ref<HTMLElement>;
  evidence: UseQueryResult<{ items: Evidence[]; total: number; refreshed_at: string }, ApiError>;
  items: Evidence[];
  pagination: UsePaginationResult;
  order: SortOrder;
  onOrderChange: (next: SortOrder) => void;
  onAdd?: () => void;
}) {
  return (
    <Card ref={ref} className="flex min-h-0 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            券商证据
            {evidence.data && <CountBadge value={evidence.data.total} />}
          </>
        }
        hint="券商回报、交割单与终端截图等观察记录"
        aside={
          <div className="flex items-center gap-2">
            <SortOrderToggle
              size="xs"
              order={order}
              onChange={onOrderChange}
              ascLabel="最早在前"
              descLabel="最新在前"
            />
            {items.length > 0 && onAdd ? (
              <Button size="sm" variant="ghost" onClick={onAdd}>
                <Plus />
                补充记录
              </Button>
            ) : null}
          </div>
        }
      />

      {evidence.isPending && !evidence.data ? (
        <div className="flex flex-col gap-3 p-4">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
      ) : evidence.error && items.length === 0 ? (
        <EmptyState
          compact
          tone="warn"
          title="证据列表读取失败"
          description={evidence.error.problem.message}
          className="min-h-0 flex-1"
          action={
            <Button size="sm" variant="secondary" onClick={() => void evidence.refetch()}>
              <RefreshCw />
              重试
            </Button>
          }
        />
      ) : items.length > 0 ? (
        <ul className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
          {items.map((e) => (
            <EvidenceLine key={e.evidence_id} e={e} />
          ))}
        </ul>
      ) : (
        <EmptyState
          compact
          icon={FileSearch}
          title="尚无券商证据"
          description={onAdd ? "点击「补录证据」记录券商成交回报、交割单或终端委托截图" : "当前原单未记录人工补录券商证据"}
          className="min-h-0 flex-1"
          action={
            onAdd ? (
              <Button size="sm" variant="secondary" onClick={onAdd}>
                <Plus />
                立即补录证据
              </Button>
            ) : undefined
          }
        />
      )}

      {evidence.data && (
        <PaginationBar
          density="compact"
          className="flex-none"
          page={pagination.page}
          pageSize={pagination.pageSize}
          total={evidence.data.total}
          itemCount={items.length}
          onPageChange={pagination.setPage}
          onPageSizeChange={pagination.setPageSize}
          pageSizeOptions={[20, 50, 100]}
        />
      )}
    </Card>
  );
}

function EvidenceLine({ e }: { e: Evidence }) {
  const meta = FACT_META[e.fact];
  return (
    <li className="px-4 py-3 transition-colors hover:bg-overlay/[.015]">
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <Badge tone={meta.tone} dot>
          {meta.label}
        </Badge>
        <span className="font-mono text-2xs text-muted-foreground">{e.trading_date}</span>
        <span className="ml-auto font-mono text-2xs whitespace-nowrap text-faint">记录于 {beijingDateTime(e.observed_at)}</span>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-body">
        <span className="font-mono">
          累计成交 <b className="font-semibold">{e.cumulative_shares ?? UNKNOWN}</b> 股
        </span>
        <span className="font-mono text-muted-foreground">
          {e.cumulative_amount ? `${yuan(e.cumulative_amount)} 元` : "金额未知"}
        </span>
        {e.cancelled_shares !== null && e.cancelled_shares > 0 && (
          <span className="font-mono text-body">已撤 {shares(e.cancelled_shares)} 股</span>
        )}
        {e.external_order_id && <span className="font-mono text-faint">券商编号 {e.external_order_id}</span>}
        <CopyableId value={e.evidence_id} prefix="E-" label="证据编号" />
      </div>

      <p className="mt-1.5 flex items-start gap-1.5 text-xs leading-relaxed text-muted-foreground">
        <FileText aria-hidden className="mt-0.5 size-3 flex-none text-faint" />
        <span className="min-w-0 break-words">{e.source_reference}</span>
      </p>

      {e.fills.length > 0 && (
        <div className="mt-2 rounded-md border border-border-soft bg-inset/60 px-2.5 py-1.5">
          <div className="flex flex-col gap-1">
            {e.fills.map((f) => (
              <div key={f.fill_id} className="flex items-center justify-between gap-2 font-mono text-[11px]">
                <span className="truncate text-muted-foreground">{f.fill_id}</span>
                <span className="flex-none text-body">
                  {shares(f.shares)} 股 · {yuan(f.amount)} 元
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </li>
  );
}
