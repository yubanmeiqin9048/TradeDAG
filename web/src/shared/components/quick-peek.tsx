import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, linkOptions } from "@tanstack/react-router";
import { ArrowUpRight, Check, Layers, Lock, Receipt, RefreshCw, Search, ShieldAlert, Wallet } from "lucide-react";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

import { isPlanCancellationConflict } from "@/shared/api/client";
import {
  ACCOUNT_TOPICS,
  ORDER_TOPICS,
  RESOURCE_TOPICS,
  batchQueryOptions,
  orderQueryOptions,
  planQueryOptions,
  queryKeys,
  unitDetailQueryOptions,
} from "@/shared/api/queries";
import { api, type Order, type Plan, type Position, type Unit } from "@/shared/api/resources";
import { EnvironmentPill } from "./environment-pill";
import { SecurityLabel, securityText } from "./security-label";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button, ButtonLink } from "@/shared/ui/button";
import { CopyableId } from "@/shared/ui/copy-button";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/shared/ui/sheet";
import { Skeleton } from "@/shared/ui/skeleton";
import { toast } from "@/shared/ui/toast";
import { useAction, useCommand } from "@/shared/hooks/use-command";
import { useNow } from "@/shared/hooks/use-now";
import { subtractDecimal } from "@/shared/lib/decimal";
import { UNKNOWN, beijingDateTime, beijingTime, formatPrice, secondsLeft, shares, shortId, yuan } from "@/shared/lib/format";
import {
  ACCEPTANCE,
  ENVIRONMENT_LABEL,
  ENVIRONMENT_TRADE_LABEL,
  RUN_STATUS,
  SEND_STATE,
  SIDE,
  orderTerminationLabel,
  pricingText,
} from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { useOrigin } from "@/shared/lib/return-link";
import { cn } from "@/shared/lib/utils";
import { EvidenceSheet } from "@/features/trading-desk/execution/evidence-sheet";
import { RECON } from "@/features/trading-desk/execution/helpers";
import { countdown, deadlineText, planBadge, planMode, planNote, URGENT_SECONDS } from "@/features/trading-desk/plans/helpers";

export type PeekTarget =
  | { kind: "plan"; id: string }
  | { kind: "order"; id: string }
  | { kind: "unit"; id: string };

interface QuickPeekContextValue {
  target: PeekTarget | null;
  openPeek: (target: PeekTarget) => void;
  closePeek: () => void;
  available: boolean;
}

const QuickPeekContext = createContext<QuickPeekContextValue>({
  target: null,
  openPeek: () => {},
  closePeek: () => {},
  available: false,
});

export function useQuickPeek() {
  return useContext(QuickPeekContext);
}

/** 通用速览触发器：在 Provider 内打开右侧速览抽屉，否则降级为带来源返回的链接。 */
export function PeekLink({
  target,
  className,
  children,
}: {
  target: PeekTarget;
  className?: string;
  children: ReactNode;
}) {
  const peek = useQuickPeek();
  const from = useOrigin();
  if (!peek.available) {
    return (
      <Link {...fullPage(target, from)} className={className}>
        {children}
      </Link>
    );
  }
  return (
    <button
      type="button"
      onClick={() => peek.openPeek(target)}
      className={cn("cursor-pointer text-left", className)}
    >
      {children}
    </button>
  );
}

function fullPage(target: PeekTarget, from: string) {
  switch (target.kind) {
    case "plan":
      return linkOptions({ to: "/plans/$planId", params: { planId: target.id }, search: { from } });
    case "order":
      return linkOptions({ to: "/execution/orders/$orderId", params: { orderId: target.id }, search: { from } });
    case "unit":
      return linkOptions({ to: "/units/$unitId", params: { unitId: target.id }, search: { from } });
  }
}

export function QuickPeekProvider({ children }: { children: ReactNode }) {
  const [target, setTarget] = useState<PeekTarget | null>(null);

  const openPeek = useCallback((next: PeekTarget) => {
    setTarget(next);
  }, []);

  const closePeek = useCallback(() => {
    setTarget(null);
  }, []);

  const value = useMemo<QuickPeekContextValue>(
    () => ({ target, openPeek, closePeek, available: true }),
    [target, openPeek, closePeek],
  );

  return (
    <QuickPeekContext.Provider value={value}>
      {children}
      <Sheet open={target !== null} onOpenChange={(open) => !open && setTarget(null)}>
        <SheetContent className="w-[min(480px,92vw)]">
          {target && (
            <QuickPeekBody
              key={`${target.kind}:${target.id}`}
              target={target}
              onSelect={setTarget}
              onClose={closePeek}
            />
          )}
        </SheetContent>
      </Sheet>
    </QuickPeekContext.Provider>
  );
}

function QuickPeekBody({
  target,
  onSelect,
  onClose,
}: {
  target: PeekTarget;
  onSelect: (next: PeekTarget) => void;
  onClose: () => void;
}) {
  if (target.kind === "plan") {
    return <PlanPeekContent planId={target.id} onSelect={onSelect} onClose={onClose} />;
  }
  if (target.kind === "order") {
    return <OrderPeekContent orderId={target.id} onSelect={onSelect} onClose={onClose} />;
  }
  return <UnitPeekContent unitId={target.id} onClose={onClose} />;
}

function PeekSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="space-y-2">
      <h3 className="text-2xs font-medium text-faint">{title}</h3>
      {children}
    </div>
  );
}

function PeekKv({ label, value, mono }: { label: string; value: ReactNode; mono?: boolean }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-2xs text-faint">{label}</dt>
      <dd className={cn("text-xs text-foreground", mono && "font-mono tabular-nums")}>{value}</dd>
    </div>
  );
}

function PlanPeekContent({
  planId,
  onSelect,
  onClose,
}: {
  planId: string;
  onSelect: (next: PeekTarget) => void;
  onClose: () => void;
}) {
  const now = useNow();
  const queryClient = useQueryClient();
  const planQuery = useQuery(planQueryOptions(planId));
  const plan: Plan | undefined = planQuery.data;
  const unitQuery = useQuery(
    unitDetailQueryOptions(plan?.position.unit_id ?? "", { enabled: Boolean(plan?.position.unit_id) }),
  );
  const batchQuery = useQuery(batchQueryOptions(plan?.batch_id ?? "", { enabled: Boolean(plan?.batch_id) }));
  const linkedOrderQuery = useQuery(
    workbenchQueryOptions<Order | null>({
      queryKey: queryKeys.plans.linkedOrder(plan?.plan_id ?? ""),
      queryFn: (signal) => api.orders({ plan_id: plan!.plan_id, limit: 1 }, signal).then((p) => p.items[0] ?? null),
      topics: ORDER_TOPICS,
      enabled: Boolean(plan && plan.status === "submitted"),
    }),
  );
  const resourcesQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.plans.resources(planId),
      queryFn: (signal) => api.planResources(planId, signal),
      topics: RESOURCE_TOPICS,
      enabled: Boolean(plan && (plan.status === "pending" || plan.status === "authorized")),
    }),
  );
  const confirm = useAction(api.confirmPlan);
  const cancel = useAction(api.cancelPlan);
  const [confirmedOrder, setConfirmedOrder] = useState<Order>();
  const [cancelledPlan, setCancelledPlan] = useState<Plan>();
  const [cancelOpen, setCancelOpen] = useState(false);

  const effectivePlan = cancelledPlan?.plan_id === plan?.plan_id ? cancelledPlan : plan;
  const conflictOrder = isPlanCancellationConflict(cancel.error?.problem)
    ? (cancel.error.problem.order ?? undefined)
    : undefined;
  const order = linkedOrderQuery.data ?? conflictOrder ?? confirmedOrder;
  const rawMode = effectivePlan ? planMode(effectivePlan, now) : "pending";
  const mode = order ? "submitted" : rawMode;
  const left = effectivePlan ? secondsLeft(effectivePlan.deadline, now) : 0;
  const actionable = Boolean(effectivePlan && mode === "pending" && left > 0);
  const urgent = actionable && left <= URGENT_SECONDS;
  const canCancel = Boolean(effectivePlan && !order && (mode === "pending" || mode === "authorized") && left > 0);

  const from = useOrigin();
  const full = fullPage({ kind: "plan", id: planId }, from);
  const [statusText, statusTone, statusDot] = effectivePlan
    ? planBadge(effectivePlan, mode, now)
    : (["计划", "live", false] as const);

  const syncAfterPlanMutation = () => {
    void planQuery.refetch();
    void queryClient.invalidateQueries({ queryKey: queryKeys.pending.all });
    void queryClient.invalidateQueries({ queryKey: queryKeys.plans.all });
    void queryClient.invalidateQueries({ queryKey: queryKeys.orders.all });
    void queryClient.invalidateQueries({ queryKey: queryKeys.overview.all });
  };

  const handleConfirm = async () => {
    if (!effectivePlan) return;
    const result = await confirm.run(effectivePlan.plan_id);
    if (result) {
      setConfirmedOrder(result);
      toast.success("已提交交易计划", `${shortId(effectivePlan.plan_id, "P-")} → 原单 ${shortId(result.order_id, "O-")}`);
      syncAfterPlanMutation();
    }
  };

  const handleCancel = async () => {
    if (!effectivePlan) return;
    const result = await cancel.run(effectivePlan.plan_id);
    if (result) {
      setCancelledPlan(result);
      setCancelOpen(false);
      toast.info("已取消固定计划", `${shortId(effectivePlan.plan_id, "P-")} 已永久失效`);
    }
    syncAfterPlanMutation();
  };

  const unit = unitQuery.data;
  const unitLabel = unit?.config.name ?? (effectivePlan ? shortId(effectivePlan.position.unit_id, "U-") : UNKNOWN);
  const available = resourcesQuery.data;
  const isSimulated = effectivePlan?.environment === "simulated";
  const envLabel = effectivePlan ? ENVIRONMENT_LABEL[effectivePlan.environment] : "";
  const envTradeLabel = effectivePlan ? ENVIRONMENT_TRADE_LABEL[effectivePlan.environment] : "";

  return (
    <>
      <SheetHeader>
        <div className="flex items-center justify-between gap-2 pr-7">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <Badge tone={statusTone} dot={statusDot}>
              {statusText}
            </Badge>
            {effectivePlan && <EnvironmentPill environment={effectivePlan.environment} muted={mode === "invalid"} full />}
            <CopyableId value={planId} prefix="P-" label="计划编号" />
          </div>
          <div className="flex items-center gap-1.5">
            {effectivePlan && mode === "pending" && left > 0 && (
              <span
                className={cn(
                  "inline-flex items-baseline gap-1 rounded-md px-2 py-0.5 text-2xs",
                  urgent ? "bg-fail-surface text-fail-fg" : "bg-muted text-body",
                )}
              >
                剩余 <b className="font-mono text-xs font-semibold tabular-nums">{countdown(left)}</b>
              </span>
            )}
            <ButtonLink {...full} onClick={onClose} size="sm" variant="ghost" className="h-7 gap-1 px-2 text-2xs">
              完整页面
              <ArrowUpRight className="size-3" />
            </ButtonLink>
          </div>
        </div>
        <SheetTitle className="mt-1.5 flex items-center gap-2 text-base">
          {effectivePlan ? (
            <>
              <span className={effectivePlan.side === "buy" ? "text-buy-fg" : "text-sell-fg"}>
                {SIDE[effectivePlan.side]}
              </span>
              <SecurityLabel security={effectivePlan.position.security} />
            </>
          ) : (
            <span>固定计划速览</span>
          )}
        </SheetTitle>
        <SheetDescription>原地核对委托参数、可用资源与溯源链路，支持直接确认提交或取消计划</SheetDescription>
      </SheetHeader>

      <SheetBody className="flex flex-col gap-5 p-5">
        {planQuery.error && <ErrorBanner error={planQuery.error} />}
        {planQuery.isPending && !effectivePlan ? (
          <div className="space-y-3">
            <Skeleton className="h-14 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        ) : effectivePlan ? (
          <>
            <PeekSection title="委托参数">
              <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 rounded-lg border border-border-soft bg-inset/50 p-3.5">
                <PeekKv label="限价" value={`${formatPrice(effectivePlan.limit_price, effectivePlan.position.security)} 元/股`} mono />
                <PeekKv label="委托股数" value={`${shares(effectivePlan.shares)} 股`} mono />
                <PeekKv label="定价规则" value={pricingText(effectivePlan.rule.pricing)} />
                <PeekKv label="预估费用" value={`${yuan(effectivePlan.estimated_fee)} 元`} mono />
                <PeekKv
                  label="截止时间"
                  value={
                    effectivePlan.deadline_reason
                      ? `${beijingDateTime(effectivePlan.deadline)}（${effectivePlan.deadline_reason}）`
                      : beijingDateTime(effectivePlan.deadline)
                  }
                  mono
                />
                <PeekKv
                  label="所属单元"
                  value={
                    <button
                      type="button"
                      onClick={() => onSelect({ kind: "unit", id: effectivePlan.position.unit_id })}
                      className="cursor-pointer text-xs font-medium text-foreground underline-offset-2 hover:underline"
                    >
                      {unitLabel}
                    </button>
                  }
                />
              </dl>
            </PeekSection>

            {(mode === "pending" || mode === "authorized") && (
              <PeekSection title="可用资源核对">
                {resourcesQuery.isPending && !available ? (
                  <Skeleton className="h-16 w-full" />
                ) : (
                  <>
                    <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 rounded-lg border border-border-soft bg-inset/50 p-3.5">
                      <PeekKv label="计划金额" value={`${yuan(available?.plan_amount)} 元`} mono />
                      <PeekKv
                        label="剩余名额"
                        value={available ? String(available.remaining_holding_quota) : UNKNOWN}
                        mono
                      />
                      {effectivePlan.side === "buy" ? (
                        <>
                          {!isSimulated && (
                            <PeekKv label="账户推算可用现金" value={`${yuan(available?.account_available_cash)} 元`} mono />
                          )}
                          <PeekKv
                            label={isSimulated ? "虚拟单元可用现金" : "单元可用现金"}
                            value={`${yuan(available?.unit_available_cash)} 元`}
                            mono
                          />
                        </>
                      ) : (
                        <>
                          {!isSimulated && (
                            <PeekKv
                              label="账户推算可卖数量"
                              value={`${shares(available?.account_sellable_shares)} 股`}
                              mono
                            />
                          )}
                          <PeekKv
                            label={isSimulated ? "虚拟单元可卖数量" : "单元可卖数量"}
                            value={`${shares(available?.unit_sellable_shares)} 股`}
                            mono
                          />
                        </>
                      )}
                    </dl>
                    {available?.account_resource_issues.map((issue) => (
                      <Banner key={`${issue.scope}:${issue.security?.code ?? ""}`} tone="warn" variant="inline">
                        {issue.security ? `${securityText(issue.security)}：` : ""}
                        {issue.reason}
                      </Banner>
                    ))}
                    <ErrorBanner error={resourcesQuery.error} />
                  </>
                )}
              </PeekSection>
            )}

            <PeekSection title="追溯链路">
              <div className="space-y-2 rounded-lg border border-border-soft bg-card p-3.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-faint">批次编号</span>
                  <CopyableId value={effectivePlan.batch_id} prefix="B-" label="批次编号" />
                </div>
                {batchQuery.data && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-faint">来源轮次</span>
                    <Link
                      to="/workflows/$workflowId/runs/$runId"
                      params={{ workflowId: batchQuery.data.workflow_id, runId: batchQuery.data.run_id }}
                      search={{ from }}
                      onClick={onClose}
                      className="inline-flex items-center gap-1 font-mono text-foreground hover:underline"
                    >
                      {shortId(batchQuery.data.run_id, "R-")}
                      <ArrowUpRight className="size-3 text-faint" />
                    </Link>
                  </div>
                )}
                {order && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-faint">已生成原单</span>
                    <button
                      type="button"
                      onClick={() => onSelect({ kind: "order", id: order.order_id })}
                      className="inline-flex cursor-pointer items-center gap-1 font-mono text-foreground hover:underline"
                    >
                      {shortId(order.order_id, "O-")}
                      <Receipt className="size-3 text-faint" />
                    </button>
                  </div>
                )}
              </div>
            </PeekSection>

            <div className="mt-auto flex flex-col gap-2 border-t border-border-soft pt-3">
              {order ? (
                <Banner tone={order.send_state === "possibly_sent" ? "warn" : "ok"} variant="inline">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span>
                      原单 <b className="font-mono font-semibold">{shortId(order.order_id, "O-")}</b> ·{" "}
                      {SEND_STATE[order.send_state]}
                    </span>
                    <button
                      type="button"
                      onClick={() => onSelect({ kind: "order", id: order.order_id })}
                      className="inline-flex cursor-pointer items-center gap-0.5 font-medium text-foreground hover:underline"
                    >
                      查看原单
                      <ArrowUpRight className="size-3" />
                    </button>
                  </div>
                </Banner>
              ) : actionable ? (
                <>
                  <ErrorBanner error={confirm.error} />
                  <ErrorBanner error={cancel.error} />
                  <div className="rounded-md border border-border-soft bg-inset/60 px-3 py-2 text-2xs leading-relaxed text-body">
                    <div className="flex flex-wrap items-center gap-1.5 font-medium text-foreground">
                      <EnvironmentPill environment={effectivePlan.environment} />
                      <span className={effectivePlan.side === "buy" ? "text-buy-fg" : "text-sell-fg"}>
                        {envLabel}
                        {SIDE[effectivePlan.side]}
                      </span>
                      <span>· {unitLabel}</span>
                      <span>· <SecurityLabel security={effectivePlan.position.security} /></span>
                    </div>
                    <div className="mt-1 font-mono text-muted-foreground tabular-nums">
                      限价 {formatPrice(effectivePlan.limit_price, effectivePlan.position.security)} 元 × {shares(effectivePlan.shares)} 股 · 预估费用{" "}
                      {yuan(effectivePlan.estimated_fee)} 元
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="primary"
                      disabled={cancel.pending}
                      pending={confirm.pending}
                      pendingText="提交中…"
                      onClick={() => void handleConfirm()}
                      className="flex-1"
                    >
                      {!confirm.pending && <Check strokeWidth={2.4} />}
                      {`确认${envLabel}${SIDE[effectivePlan.side]}`}
                    </Button>
                    {canCancel && (
                      <Button
                        variant="secondary"
                        disabled={confirm.pending}
                        pending={cancel.pending}
                        pendingText="取消中…"
                        onClick={() => setCancelOpen(true)}
                        className="hover:border-destructive/40 hover:bg-accent hover:text-fail-fg"
                      >
                        取消计划
                      </Button>
                    )}
                  </div>
                  <p className="flex items-center justify-center gap-1 text-center text-2xs text-faint">
                    <Lock aria-hidden className="size-3" />
                    <span>
                      按固定限价与数量原样提交 · 截止 <span className="font-mono">{beijingTime(effectivePlan.deadline)}</span>
                    </span>
                  </p>
                </>
              ) : (
                <>
                  <ErrorBanner error={cancel.error} />
                  <Banner tone={mode === "invalid" || mode === "preview" ? "mute" : "info"} variant="inline">
                    <span className="text-xs">
                      {mode === "invalid"
                        ? `失效原因：${planNote(effectivePlan, mode, now)}`
                        : mode === "authorized"
                          ? `${planNote(effectivePlan, mode, now)}，不能重复确认。`
                          : mode === "preview"
                            ? planNote(effectivePlan, mode, now)
                            : "计划已提交，等待原单核对。"}
                    </span>
                  </Banner>
                  <div className="flex items-center gap-2">
                    {canCancel && (
                      <Button
                        variant="secondary"
                        size="sm"
                        pending={cancel.pending}
                        pendingText="取消中…"
                        onClick={() => setCancelOpen(true)}
                        className="hover:border-destructive/40 hover:bg-accent hover:text-fail-fg"
                      >
                        取消计划
                      </Button>
                    )}
                    <ButtonLink {...full} onClick={onClose} variant="secondary" size="sm" className="flex-1 gap-1">
                      前往交易计划
                      <ArrowUpRight className="size-3.5" />
                    </ButtonLink>
                  </div>
                </>
              )}
            </div>

            <ConfirmDialog
              open={cancelOpen && (cancel.pending || canCancel)}
              onOpenChange={setCancelOpen}
              tone="danger"
              title="取消固定计划"
              description={
                isSimulated
                  ? "取消后此模拟计划将永久失效，不会提交模拟委托，且不可恢复。"
                  : "取消后此计划将永久失效，不会发送至交易终端，且不可恢复。"
              }
              details={
                <dl className="grid grid-cols-[64px_1fr] gap-y-1">
                  <dt className="text-faint">交易类型</dt>
                  <dd className="font-medium text-foreground">{envTradeLabel}</dd>
                  <dt className="text-faint">交易单元</dt>
                  <dd className="font-medium text-foreground">{unitLabel}</dd>
                  <dt className="text-faint">计划编号</dt>
                  <dd className="truncate font-mono font-medium text-foreground">{effectivePlan.plan_id}</dd>
                  <dt className="text-faint">标的与方向</dt>
                  <dd className="font-medium text-foreground">
                    {SIDE[effectivePlan.side]} <SecurityLabel security={effectivePlan.position.security} />
                  </dd>
                  <dt className="text-faint">数量与限价</dt>
                  <dd className="font-mono font-medium text-foreground">
                    {shares(effectivePlan.shares)} 股 · {formatPrice(effectivePlan.limit_price, effectivePlan.position.security)} 元/股
                  </dd>
                  <dt className="text-faint">截止时间</dt>
                  <dd className="font-mono text-muted-foreground">{deadlineText(effectivePlan.deadline, now)}</dd>
                </dl>
              }
              confirmLabel="确认取消计划"
              cancelLabel="保留计划"
              pending={cancel.pending}
              onConfirm={handleCancel}
            />
          </>
        ) : null}
      </SheetBody>
    </>
  );
}

function OrderPeekContent({
  orderId,
  onSelect,
  onClose,
}: {
  orderId: string;
  onSelect: (next: PeekTarget) => void;
  onClose: () => void;
}) {
  const orderQuery = useQuery(orderQueryOptions(orderId));
  const order: Order | undefined = orderQuery.data;
  const planQuery = useQuery(planQueryOptions(order?.plan_id ?? "", { enabled: Boolean(order?.plan_id), topics: [] }));
  const fillsQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.orders.fills(orderId, { offset: 0, limit: 10 }),
      queryFn: (signal) => api.fills(orderId, { limit: 10 }, signal),
      topics: ORDER_TOPICS,
    }),
  );
  const queryOrder = useCommand(api.queryOrder);
  const [evidenceOpen, setEvidenceOpen] = useState(false);

  const full = fullPage({ kind: "order", id: orderId }, useOrigin());
  const recon = order ? RECON[order.reconciliation] : undefined;
  const isUnknown = Boolean(order?.actions?.is_unknown);
  const canQuery = Boolean(order?.actions?.can_query);
  const canAddEvidence = Boolean(order?.actions?.can_add_evidence);

  const handleQuery = async () => {
    if (!order) return;
    const res = await queryOrder.run(order.order_id);
    if (res) {
      toast.success("已完成原单核对查询", `${shortId(res.order_id, "O-")} · ${SEND_STATE[res.send_state]}`);
      void orderQuery.refetch();
      void fillsQuery.refetch();
    }
  };

  return (
    <>
      <SheetHeader>
        <div className="flex items-center justify-between gap-2 pr-7">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            {order && <EnvironmentPill environment={order.environment} full />}
            {recon && <Badge tone={recon[1]}>{recon[0]}</Badge>}
            <CopyableId value={orderId} prefix="O-" label="原单编号" />
          </div>
          <ButtonLink {...full} onClick={onClose} size="sm" variant="ghost" className="h-7 gap-1 px-2 text-2xs">
            完整页面
            <ArrowUpRight className="size-3" />
          </ButtonLink>
        </div>
        <SheetTitle className="mt-1.5 flex items-center gap-2 text-base">
          {planQuery.data ? (
            <>
              <span className={planQuery.data.side === "buy" ? "text-buy-fg" : "text-sell-fg"}>
                {SIDE[planQuery.data.side]}
              </span>
              <SecurityLabel security={planQuery.data.position.security} />
            </>
          ) : (
            <span>原单速览 · {shortId(orderId, "O-")}</span>
          )}
        </SheetTitle>
        <SheetDescription>核对发送态、成交进度与证据链路，支持原地查态与补录券商证据</SheetDescription>
      </SheetHeader>

      <SheetBody className="flex flex-col gap-5 p-5">
        {orderQuery.error && <ErrorBanner error={orderQuery.error} />}
        {queryOrder.error && <ErrorBanner error={queryOrder.error} />}
        {orderQuery.isPending && !order ? (
          <div className="space-y-3">
            <Skeleton className="h-14 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        ) : order ? (
          <>
            {isUnknown && (
              <Banner tone="warn" className="text-xs">
                发送结果未知：切勿重复下单，请先按原单身份查询终端状态或补录券商凭证。
              </Banner>
            )}

            <PeekSection title="状态与进度">
              <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 rounded-lg border border-border-soft bg-inset/50 p-3.5">
                <PeekKv label="发送态" value={SEND_STATE[order.send_state]} />
                <PeekKv label="受理态" value={ACCEPTANCE[order.acceptance]} />
                <PeekKv label="终态" value={orderTerminationLabel(order.termination, order.filled_shares)} />
                <PeekKv
                  label="剩余股数"
                  value={order.remaining_shares != null ? `${shares(order.remaining_shares)} 股` : UNKNOWN}
                  mono
                />
                <PeekKv
                  label="成交股数"
                  value={
                    planQuery.data
                      ? `${shares(order.filled_shares)} / ${shares(planQuery.data.shares)} 股`
                      : `${shares(order.filled_shares)} 股`
                  }
                  mono
                />
                <PeekKv label="已成金额" value={`${yuan(order.filled_amount)} 元`} mono />
                <PeekKv label="券商原单号" value={order.external_order_id ?? UNKNOWN} mono />
                <PeekKv label="计算费用" value={`${yuan(order.calculated_fee)} 元`} mono />
              </dl>
            </PeekSection>

            <PeekSection title="关联对象">
              <div className="space-y-2 rounded-lg border border-border-soft bg-card p-3.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-faint">来源计划</span>
                  <button
                    type="button"
                    onClick={() => onSelect({ kind: "plan", id: order.plan_id })}
                    className="cursor-pointer font-mono text-foreground hover:underline"
                  >
                    {shortId(order.plan_id, "P-")}
                  </button>
                </div>
                {planQuery.data && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-faint">所属单元</span>
                    <button
                      type="button"
                      onClick={() => onSelect({ kind: "unit", id: planQuery.data!.position.unit_id })}
                      className="cursor-pointer font-mono text-foreground hover:underline"
                    >
                      {shortId(planQuery.data.position.unit_id, "U-")}
                    </button>
                  </div>
                )}
              </div>
            </PeekSection>

            <PeekSection title={`已记成交（${fillsQuery.data?.total ?? 0}）`}>
              {fillsQuery.isPending && !fillsQuery.data ? (
                <Skeleton className="h-12 w-full" />
              ) : (fillsQuery.data?.items.length ?? 0) > 0 ? (
                <div className="divide-y divide-border-soft rounded-lg border border-border-soft bg-card text-xs">
                  {fillsQuery.data!.items.map((f) => (
                    <div key={f.fill_id} className="flex items-center justify-between gap-2 px-3 py-2 font-mono tabular-nums">
                      <span className="text-muted-foreground">{f.trading_date}</span>
                      <span>
                        {shares(f.shares)} 股 · {yuan(f.amount)} 元
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="rounded-lg border border-border-soft bg-inset/40 px-3 py-2.5 text-xs text-faint">
                  暂无已入账成交记录
                </p>
              )}
            </PeekSection>

            <div className="mt-auto flex flex-wrap items-center gap-2 border-t border-border-soft pt-3">
              {canQuery && (
                <Button
                  size="sm"
                  variant={isUnknown ? "primary" : "secondary"}
                  disabled={queryOrder.pending}
                  onClick={() => void handleQuery()}
                  className="gap-1.5"
                >
                  {queryOrder.pending ? <RefreshCw className="size-3.5 animate-spin" /> : <Search className="size-3.5" />}
                  查询原单状态
                </Button>
              )}
              {canAddEvidence && (
                <Button
                  size="sm"
                  variant={isUnknown ? "secondary" : "primary"}
                  onClick={() => setEvidenceOpen(true)}
                  className="gap-1.5"
                >
                  <ShieldAlert className="size-3.5" />
                  补录券商证据
                </Button>
              )}
              <ButtonLink {...full} onClick={onClose} variant="ghost" size="sm" className="ml-auto gap-1">
                前往原单核对
                <ArrowUpRight className="size-3.5" />
              </ButtonLink>
            </div>

            {evidenceOpen && (
              <EvidenceSheet
                open={evidenceOpen}
                onOpenChange={setEvidenceOpen}
                order={order}
                plan={planQuery.data}
                onDone={() => {
                  void orderQuery.refetch();
                  void fillsQuery.refetch();
                }}
              />
            )}
          </>
        ) : null}
      </SheetBody>
    </>
  );
}

function UnitPeekContent({ unitId, onClose }: { unitId: string; onClose: () => void }) {
  const unitQuery = useQuery(unitDetailQueryOptions(unitId));
  const positionsQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.units.positions(unitId, { offset: 0, limit: 50 }),
      queryFn: (signal) => api.positions({ unit_id: unitId, limit: 50 }, signal),
      topics: ACCOUNT_TOPICS,
    }),
  );

  const unit: Unit | undefined = unitQuery.data;
  const positions: Position[] = (positionsQuery.data?.items ?? []).filter((p) => p.shares > 0);
  const from = useOrigin();
  const full = fullPage({ kind: "unit", id: unitId }, from);
  const availableCash = unit ? subtractDecimal(unit.cash, unit.reserved_cash) : undefined;

  return (
    <>
      <SheetHeader>
        <div className="flex items-center justify-between gap-2 pr-7">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            {unit && <EnvironmentPill environment={unit.environment} full />}
            {unit?.archived && <Badge tone="mute">已归档</Badge>}
            {unit && unit.blockers.length > 0 && <Badge tone="warn">有差异阻断</Badge>}
            {unit?.submission_paused && <Badge tone="warn">暂停提交</Badge>}
            <CopyableId value={unitId} prefix="U-" label="单元编号" />
          </div>
          <ButtonLink {...full} onClick={onClose} size="sm" variant="ghost" className="h-7 gap-1 px-2 text-2xs">
            完整页面
            <ArrowUpRight className="size-3" />
          </ButtonLink>
        </div>
        <SheetTitle className="mt-1.5 flex items-center gap-2 text-base">
          <Wallet className="size-4 text-muted-foreground" />
          <span>{unit?.config.name ?? `交易单元 ${shortId(unitId, "U-")}`}</span>
        </SheetTitle>
        <SheetDescription>核对单元资金占用、当前持仓与快捷流水入口</SheetDescription>
      </SheetHeader>

      <SheetBody className="flex flex-col gap-5 p-5">
        {unitQuery.error && <ErrorBanner error={unitQuery.error} />}
        {unitQuery.isPending && !unit ? (
          <div className="space-y-3">
            <Skeleton className="h-20 w-full" />
            <Skeleton className="h-28 w-full" />
          </div>
        ) : unit ? (
          <>
            <PeekSection title="资金与名额">
              <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 rounded-lg border border-border-soft bg-inset/50 p-3.5">
                <PeekKv label="可用资金" value={`${yuan(availableCash)} 元`} mono />
                <PeekKv label="现金余额" value={`${yuan(unit.cash)} 元`} mono />
                <PeekKv label="在途预占" value={`${yuan(unit.reserved_cash)} 元`} mono />
                <PeekKv
                  label="持股名额"
                  value={`${unit.occupied_holding_quota} / ${unit.config.max_holdings}`}
                  mono
                />
              </dl>
            </PeekSection>

            <PeekSection title={`当前持仓（${positions.length}）`}>
              {positionsQuery.isPending && !positionsQuery.data ? (
                <Skeleton className="h-16 w-full" />
              ) : positions.length > 0 ? (
                <div className="divide-y divide-border-soft rounded-lg border border-border-soft bg-card text-xs">
                  {positions.map((pos) => (
                    <div
                      key={`${pos.position.security.market}:${pos.position.security.code}`}
                      className="flex items-center justify-between gap-2 px-3 py-2.5"
                    >
                      <SecurityLabel security={pos.position.security} />
                      <div className="text-right font-mono tabular-nums">
                        <div className="text-foreground">{shares(pos.shares)} 股</div>
                        <div className="text-2xs text-faint">
                          可卖 {shares(pos.sellable_shares)}
                          {pos.reserved_shares > 0 ? ` · 预占 ${shares(pos.reserved_shares)}` : ""}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="rounded-lg border border-border-soft bg-inset/40 px-3 py-2.5 text-xs text-faint">
                  当前空仓
                </p>
              )}
            </PeekSection>

            <div className="mt-auto flex flex-wrap items-center gap-2 border-t border-border-soft pt-3">
              <ButtonLink
                to="/execution" search={{ unit_id: unitId, from }}
                onClick={onClose}
                variant="secondary"
                size="sm"
                className="gap-1"
              >
                <Receipt className="size-3.5" />
                单元委托
              </ButtonLink>
              <ButtonLink
                to="/fills" search={{ unit_id: unitId, from }}
                onClick={onClose}
                variant="secondary"
                size="sm"
                className="gap-1"
              >
                <Layers className="size-3.5" />
                单元成交
              </ButtonLink>
              <ButtonLink {...full} onClick={onClose} variant="secondary" size="sm" className="ml-auto gap-1">
                管理该单元
                <ArrowUpRight className="size-3.5" />
              </ButtonLink>
            </div>
          </>
        ) : (
          <p className="text-xs text-muted-foreground">未找到该交易单元</p>
        )}
      </SheetBody>
    </>
  );
}

export { RUN_STATUS };
