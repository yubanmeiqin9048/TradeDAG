import { useQuery } from "@tanstack/react-query";
import { Link, linkOptions } from "@tanstack/react-router";
import { ArrowUpRight, Check, ChevronRight, Lock, ShieldAlert, X } from "lucide-react";
import { useState, type ReactNode } from "react";

import { isPlanCancellationConflict } from "@/api/client";
import { ORDER_TOPICS, RESOURCE_TOPICS, batchQueryOptions, planQueryOptions, queryKeys } from "@/api/queries";
import { api, type Order, type Plan, type Unit } from "@/api/resources";
import { PeekLink, type PeekTarget } from "@/components/quick-peek";
import { SecurityLabel, securityText } from "@/components/security-label";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button, ButtonLink } from "@/components/ui/button";
import { CopyableId } from "@/components/ui/copy-button";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction, useCommand } from "@/hooks/use-command";
import { UNKNOWN, beijingDateTime, beijingTime, decimal, secondsLeft, shares, shortId, yuan } from "@/lib/format";
import {
  ENVIRONMENT_LABEL,
  ENVIRONMENT_TRADE_LABEL,
  PRICING_SOURCE_KIND,
  RUN_STATUS,
  SEND_STATE,
  SIDE,
  TRADE_ACTION_LABEL,
  orderTerminationLabel,
  pricingText,
  sessionsText,
} from "@/lib/labels";
import { workbenchQueryOptions } from "@/lib/query";
import { useOrigin } from "@/lib/return-link";
import { cn } from "@/lib/utils";
import { EvidenceSheet } from "@/pages/execution/evidence-sheet";

import {
  countdown,
  deadlineText,
  EnvironmentPill,
  planBadge,
  planNote,
  SectionTitle,
  SidePill,
  URGENT_SECONDS,
  type OtherItem,
  type PlanMode,
} from "./helpers";

export function PlanDetail({
  plan,
  mode: planState,
  now,
  unit,
  wfName,
  onClose,
  onStart,
  onDone,
}: {
  plan: Plan;
  mode: PlanMode;
  now: number;
  unit: Unit | undefined;
  wfName: (id: string) => string;
  onClose?: () => void;
  onStart: () => void;
  onDone: (plan?: Plan) => void;
}) {
  const batch = useQuery(batchQueryOptions(plan.batch_id));
  const from = useOrigin();
  const resources = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.plans.resources(plan.plan_id),
      queryFn: (s) => api.planResources(plan.plan_id, s),
      topics: RESOURCE_TOPICS,
    }),
  );
  const available = resources.data;
  const confirm = useAction(api.confirmPlan);
  const cancel = useAction(api.cancelPlan);
  const [confirmedOrder, setOrder] = useState<Order>();
  const [cancelOpen, setCancelOpen] = useState(false);
  const submitted = planState === "submitted";
  const original = useQuery(
    workbenchQueryOptions<Order | null>({
      queryKey: queryKeys.plans.linkedOrder(plan.plan_id),
      queryFn: async (signal) => (await api.orders({ plan_id: plan.plan_id, limit: 1 }, signal)).items[0] ?? null,
      topics: ORDER_TOPICS,
      enabled: submitted,
    }),
  );
  const conflictOrder = isPlanCancellationConflict(cancel.error?.problem)
    ? (cancel.error.problem.order ?? undefined)
    : undefined;
  const order = original.data ?? conflictOrder ?? confirmedOrder;
  const mode = order ? "submitted" : planState;
  const left = secondsLeft(plan.deadline, now);
  const actionable = mode === "pending" && left > 0;
  const urgent = actionable && left <= URGENT_SECONDS;
  const canCancel = !order && (mode === "pending" || mode === "authorized") && left > 0;
  const manual = plan.rule.confirmation === "manual";
  const [label, tone, dot] = planBadge(plan, mode, now);
  const resourcesLoading = resources.isPending && !available;

  const submit = async () => {
    onStart();
    const result = await confirm.run(plan.plan_id);
    if (result) {
      setOrder(result);
      toast.success("已提交交易计划", `${shortId(plan.plan_id, "P-")} → 原单 ${shortId(result.order_id, "O-")}`);
      onDone();
    }
  };

  const executeCancel = async () => {
    onStart();
    const result = await cancel.run(plan.plan_id);
    if (result) {
      toast.info("已取消固定计划", `${shortId(plan.plan_id, "P-")} 已永久失效`);
    }
    onDone(result);
  };

  const securityLabel = <SecurityLabel security={plan.position.security} />;
  const isSimulated = plan.environment === "simulated";
  const envLabel = ENVIRONMENT_LABEL[plan.environment];
  const envTradeLabel = ENVIRONMENT_TRADE_LABEL[plan.environment];
  const confirmButtonLabel = `确认${envLabel}${SIDE[plan.side]}`;

  return (
    <>
      <div className="flex-none border-b border-border-soft px-5 pt-4 pb-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={tone} dot={dot}>
            {label}
          </Badge>
          <EnvironmentPill environment={plan.environment} muted={mode === "invalid"} full />
          <CopyableId value={plan.plan_id} prefix="P-" label="计划编号" />
          <span
            className={cn(
              "ml-auto inline-flex items-baseline gap-1 rounded-md px-2 py-0.5 text-2xs",
              mode === "invalid" || mode === "submitted" || mode === "preview" || left <= 0
                ? "text-faint"
                : urgent
                  ? "bg-muted text-fail-fg"
                  : "bg-muted text-body",
            )}
          >
            {mode === "submitted" ? (
              "已提交"
            ) : mode === "preview" ? (
              "仅预览"
            ) : left <= 0 ? (
              "已到期"
            ) : mode === "invalid" ? (
              "已停止"
            ) : (
              <>
                剩余 <b className="font-mono text-[14px] font-semibold">{countdown(left)}</b>
              </>
            )}
          </span>
          {onClose && (
            <Tip content="关闭详情">
              <Button
                size="icon"
                variant="ghost"
                aria-label="关闭详情"
                onClick={onClose}
                className="-mr-1.5 size-6 text-faint hover:text-foreground"
              >
                <X className="size-3.5" />
              </Button>
            </Tip>
          )}
        </div>

        <h2 className="mt-3 flex flex-wrap items-center gap-2 text-lg leading-snug font-semibold">
          <SidePill side={plan.side} muted={mode === "invalid"} />
          {securityLabel}
        </h2>
        <p className="mt-1 text-2xs text-faint">
          {batch.data ? wfName(batch.data.workflow_id) : "读取批次…"} · {unit?.config.name ?? UNKNOWN} · 截止{" "}
          <span className="font-mono">{deadlineText(plan.deadline, now)}</span>
        </p>
        <p className="mt-0.5 text-2xs text-faint">依据于 {beijingDateTime(plan.generated_at)} 固定</p>

        <div className="mt-3.5 grid grid-cols-3 rounded-lg border border-border-soft bg-inset px-3 py-2.5 [&>div+div]:border-l [&>div+div]:border-border-soft [&>div+div]:pl-3">
          <Stat label="限价" value={decimal(plan.limit_price)} unit="元/股" />
          <Stat label="数量" value={shares(plan.shares)} unit="股" />
          <Stat label="预估费用" value={yuan(plan.estimated_fee)} unit="元" />
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-5 [&>section]:border-b [&>section]:border-border-soft [&>section]:py-3.5 [&>section:last-child]:border-b-0">
        <section>
          <SectionTitle>交易规则</SectionTitle>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
            <Kv k="交易类型" v={envTradeLabel} />
            <Kv
              k="交易单元"
              v={
                unit ? (
                  <PeekLink
                    target={{ kind: "unit", id: plan.position.unit_id }}
                    className="text-foreground hover:underline"
                  >
                    {unit.config.name}
                  </PeekLink>
                ) : (
                  UNKNOWN
                )
              }
            />
            <Kv k="定价" v={pricingText(plan.rule.pricing)} />
            <Kv k="定价依据" v={PRICING_SOURCE_KIND[plan.pricing_source_kind]} />
            <Kv k="确认方式" v={manual ? "人工" : "自动"} />
            <Kv k="允许时段" v={sessionsText(plan.rule)} />
            {(plan.rule.priority ?? 0) !== 0 && <Kv k="优先级" v={String(plan.rule.priority)} />}
            <Kv k="原意图" v={TRADE_ACTION_LABEL[plan.action]} />
            <Kv
              k="目标与差额"
              v={`${shares(plan.current_shares)} → ${shares(plan.target_shares)} 股（${plan.delta_shares >= 0 ? "+" : ""}${shares(plan.delta_shares)}）`}
            />
            {plan.source_node_ids.length > 1 && (
              <Kv
                k="合并来源"
                v={plan.source_node_ids
                  .map((nid, idx) => {
                    const act = plan.source_actions[idx];
                    return act ? `${nid}（${TRADE_ACTION_LABEL[act]}）` : nid;
                  })
                  .join("、")}
              />
            )}
          </dl>
        </section>

        <section>
          <SectionTitle>计划与可用资源</SectionTitle>
          <div className="grid grid-cols-2 gap-px overflow-hidden rounded-md border bg-border-soft [&>div]:bg-inset [&>div]:px-2.5 [&>div]:py-1.5">
            <Stat label="计划金额" value={yuan(available?.plan_amount)} loading={resourcesLoading} unit="元" small />
            <Stat
              label="剩余名额"
              value={available ? String(available.remaining_holding_quota) : UNKNOWN}
              loading={resourcesLoading}
              small
            />
            {plan.side === "buy" ? (
              <>
                {!isSimulated && (
                  <Stat
                    label="账户推算可用现金"
                    value={yuan(available?.account_available_cash)}
                    loading={resourcesLoading}
                    unit="元"
                    small
                  />
                )}
                <Stat
                  label={isSimulated ? "虚拟单元可用现金" : "单元可用现金"}
                  value={yuan(available?.unit_available_cash)}
                  loading={resourcesLoading}
                  unit="元"
                  small
                />
              </>
            ) : (
              <>
                {!isSimulated && (
                  <Stat
                    label="账户推算可卖数量"
                    value={shares(available?.account_sellable_shares)}
                    loading={resourcesLoading}
                    unit="股"
                    small
                  />
                )}
                <Stat
                  label={isSimulated ? "虚拟单元可卖数量" : "单元可卖数量"}
                  value={shares(available?.unit_sellable_shares)}
                  loading={resourcesLoading}
                  unit="股"
                  small
                />
              </>
            )}
          </div>
          <p className="mt-1.5 text-2xs leading-relaxed text-faint">
            {isSimulated
              ? "计划金额未含费用；模拟交易仅校验虚拟单元可用资源，不调用真实终端或占用实盘账户。"
              : "计划金额未含费用；发送前将按最新本地推算资源核验并预占。"}
          </p>
          {available?.account_baseline && (
            <div className="mt-1.5 space-y-0.5 text-2xs text-faint">
              <p>基准实测于 {beijingDateTime(available.account_baseline.snapshot_received_at)}</p>
              <p>核对于 {beijingDateTime(available.account_baseline.checked_at)}</p>
              <p>
                活动覆盖 {available.account_baseline.covered_from} 至 {available.account_baseline.covered_through}
              </p>
            </div>
          )}
          {available?.account_resource_issues.map((issue) => (
            <Banner key={`${issue.scope}:${issue.security?.code ?? ""}`} tone="warn" variant="inline" className="mt-2">
              {issue.security ? `${securityText(issue.security)}：` : ""}
              {issue.reason}
            </Banner>
          ))}
          <ErrorBanner error={resources.error} className="mt-2" />
        </section>

        <section>
          <SectionTitle>身份链</SectionTitle>
          <ol className="text-xs">
            <Chain
              k="工作流"
              v={batch.data ? wfName(batch.data.workflow_id) : "…"}
              target={batch.data ? workflowTarget(batch.data.workflow_id, from) : undefined}
              tip={batch.data?.workflow_id}
            />
            <Chain
              k="轮次"
              v={batch.data ? shortId(batch.data.run_id, "#") : "…"}
              target={batch.data ? workflowTarget(batch.data.workflow_id, from, batch.data.run_id) : undefined}
              tip={batch.data?.run_id}
              mono
            />
            <Chain k="节点" v={plan.main_node_id} mono />
            <Chain k="批次" v={shortId(plan.batch_id, "B-")} tip={plan.batch_id} mono />
            {plan.cycle_id && (
              <Chain
                k="周期"
                v={shortId(plan.cycle_id, "C-")}
                peek={{ kind: "unit", id: plan.position.unit_id }}
                tip={plan.cycle_id}
                mono
              />
            )}
            {plan.replaces_plan_id && (
              <Chain
                k="替换"
                v={shortId(plan.replaces_plan_id, "P-")}
                peek={{ kind: "plan", id: plan.replaces_plan_id }}
                tip={plan.replaces_plan_id}
                mono
              />
            )}
            <Chain
              k="计划"
              v={shortId(plan.plan_id, "P-")}
              tip={plan.plan_id}
              extra={
                order
                  ? `原单 ${shortId(order.order_id, "O-")}`
                  : plan.replaced_by_plan_id
                    ? `替代计划 ${shortId(plan.replaced_by_plan_id, "P-")}`
                    : mode === "submitted"
                      ? "已生成原单"
                      : "原单未生成"
              }
              extraPeek={
                order
                  ? { kind: "order", id: order.order_id }
                  : plan.replaced_by_plan_id
                    ? { kind: "plan", id: plan.replaced_by_plan_id }
                    : undefined
              }
              mono
              current
            />
          </ol>
        </section>
      </div>

      <div className="flex flex-none flex-col gap-2 border-t border-border-soft bg-inset/70 px-5 pt-3.5 pb-4">
        {order ? (
          <Banner tone={order.send_state === "possibly_sent" ? "warn" : "ok"} variant="inline">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span>
                原单 <b className="font-mono font-semibold">{shortId(order.order_id, "O-")}</b> ·{" "}
                {SEND_STATE[order.send_state]}
              </span>
              <PeekLink
                target={{ kind: "order", id: order.order_id }}
                className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
              >
                查看原单
                <ArrowUpRight className="size-3" />
              </PeekLink>
            </div>
          </Banner>
        ) : actionable ? (
          <>
            <ErrorBanner error={confirm.error} />
            <div
              data-testid="confirm-summary"
              className="rounded-md border border-border-soft bg-card px-3 py-2 text-2xs leading-relaxed text-body"
            >
              <div className="flex flex-wrap items-center gap-1.5 font-medium text-foreground">
                <EnvironmentPill environment={plan.environment} />
                <span className={plan.side === "buy" ? "text-buy-fg" : "text-sell-fg"}>
                  {envLabel}
                  {SIDE[plan.side]}
                </span>
                <span>· {unit?.config.name ?? shortId(plan.position.unit_id, "U-")}</span>
                <span>· {securityLabel}</span>
              </div>
              <div className="mt-1 font-mono text-muted-foreground">
                限价 {decimal(plan.limit_price)} 元 × {shares(plan.shares)} 股 · 预估费用 {yuan(plan.estimated_fee)} 元
              </div>
            </div>
            <Button
              variant="primary"
              size="lg"
              disabled={cancel.pending}
              pending={confirm.pending}
              pendingText="提交中…"
              onClick={() => void submit()}
            >
              {!confirm.pending && <Check strokeWidth={2.4} />}
              {confirmButtonLabel}
            </Button>
          </>
        ) : (
          <Banner tone={mode === "invalid" || mode === "preview" ? "mute" : "info"} variant="inline">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span>
                {mode === "invalid"
                  ? `失效原因：${planNote(plan, mode, now)}`
                  : mode === "authorized"
                    ? `${planNote(plan, mode, now)}，不能重复确认。`
                    : mode === "preview"
                      ? planNote(plan, mode, now)
                      : "计划已提交，等待原单核对。"}
              </span>
              {mode === "invalid" && plan.replaced_by_plan_id && (
                <PeekLink
                  target={{ kind: "plan", id: plan.replaced_by_plan_id }}
                  className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
                >
                  查看替代计划
                  <ArrowUpRight className="size-3" />
                </PeekLink>
              )}
            </div>
          </Banner>
        )}

        <ErrorBanner error={cancel.error} />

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

        {actionable && (
          <p className="flex items-center justify-center gap-1 text-center text-2xs text-faint">
            <Lock aria-hidden className="size-3" />
            <span>
              按固定限价与数量原样提交 · 截止 <span className="font-mono">{beijingTime(plan.deadline)}</span>
            </span>
          </p>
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
            <dd className="font-medium text-foreground">{unit?.config.name ?? shortId(plan.position.unit_id, "U-")}</dd>
            <dt className="text-faint">计划编号</dt>
            <dd className="truncate font-mono font-medium text-foreground">{plan.plan_id}</dd>
            <dt className="text-faint">标的与方向</dt>
            <dd className="font-medium text-foreground">
              {SIDE[plan.side]} {securityLabel}
            </dd>
            <dt className="text-faint">数量与限价</dt>
            <dd className="font-mono font-medium text-foreground">
              {shares(plan.shares)} 股 · {decimal(plan.limit_price)} 元/股
            </dd>
            <dt className="text-faint">预估费用</dt>
            <dd className="font-mono text-body">{yuan(plan.estimated_fee)} 元</dd>
            <dt className="text-faint">截止时间</dt>
            <dd className="font-mono text-muted-foreground">{deadlineText(plan.deadline, now)}</dd>
          </dl>
        }
        confirmLabel="确认取消计划"
        cancelLabel="保留计划"
        pending={cancel.pending}
        onConfirm={executeCancel}
      />
    </>
  );
}

export function OtherDetail({
  item,
  wfName,
  onClose,
  onDone,
}: {
  item: OtherItem;
  wfName: (id: string) => string;
  onClose?: () => void;
  onDone: () => void;
}) {
  const query = useCommand(api.queryOrder);
  const from = useOrigin();
  const cancel = useCommand(api.cancelOrder);
  const [queried, setQueried] = useState<Order>();
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);
  const orderPlanId = item.kind === "run" ? undefined : (queried ?? item.order).plan_id;
  const orderPlan = useQuery(
    planQueryOptions(orderPlanId ?? "", { enabled: Boolean(orderPlanId), topics: [] }),
  );

  if (item.kind === "run") {
    const r = item.run;
    return (
      <>
        <div className="flex-none border-b border-border-soft px-5 pt-4 pb-3.5">
          <div className="flex items-center gap-2">
            <Badge tone="fail">轮次{RUN_STATUS[r.status][0]}</Badge>
            <CopyableId value={r.run_id} prefix="#" label="轮次编号" />
            {onClose && (
              <Button
                size="icon"
                variant="ghost"
                aria-label="关闭详情"
                onClick={onClose}
                className="ml-auto -mr-1.5 size-6 border-transparent text-faint hover:text-foreground"
              >
                <X className="size-3.5" />
              </Button>
            )}
          </div>
          <h2 className="mt-2 text-lg leading-snug font-semibold">{wfName(r.workflow_id)}</h2>
          <p className="mt-0.5 text-2xs text-faint">轮次未正常完成，各节点跳过、受阻或报错原因见轮次详情</p>
        </div>
        <div className="min-h-0 flex-1 overflow-auto px-5 py-3.5">
          <SectionTitle>时间</SectionTitle>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
            <Kv k="开始" v={beijingTime(r.started_at)} mono />
            <Kv k="结束" v={beijingTime(r.ended_at)} mono />
            <Kv k="截止" v={beijingTime(r.deadline)} mono />
          </dl>
        </div>
        <div className="flex flex-none flex-col border-t border-border-soft bg-inset/70 px-5 pt-3.5 pb-4">
          <DetailLink target={workflowTarget(r.workflow_id, from, r.run_id)}>
            查看轮次详情
          </DetailLink>
        </div>
      </>
    );
  }

  const o = queried ?? item.order;
  const isUnknown = Boolean(o.actions?.is_unknown);
  const canQuery = Boolean(o.actions?.can_query);
  const canEvidence = Boolean(o.actions?.can_add_evidence);
  const canCancel = Boolean(o.actions?.can_cancel);

  const runQuery = async () => {
    const result = await query.run(o.order_id);
    if (result) {
      setQueried(result);
      toast.success("已完成原单核对查询", `原单 ${shortId(result.order_id, "O-")} · ${SEND_STATE[result.send_state]}`);
      onDone();
    }
  };

  const runCancel = async () => {
    const result = await cancel.run(o.order_id);
    if (result) {
      setQueried(result);
      setCancelOpen(false);
      toast.info("已提交原单撤单指令", `原单 ${shortId(result.order_id, "O-")}`);
      onDone();
    }
  };

  return (
    <>
      <div className="flex-none border-b border-border-soft px-5 pt-4 pb-3.5">
        <div className="flex flex-wrap items-center gap-2">
          <EnvironmentPill environment={o.environment} full />
          <Badge tone="warn">{isUnknown ? "结果未知" : "需补证据"}</Badge>
          <PeekLink
            target={{ kind: "plan", id: o.plan_id }}
            className="font-mono text-2xs text-muted-foreground hover:text-foreground hover:underline"
          >
            计划 {shortId(o.plan_id, "P-")}
          </PeekLink>
          {onClose && (
            <Button
              size="icon"
              variant="ghost"
              aria-label="关闭详情"
              onClick={onClose}
              className="ml-auto -mr-1.5 size-6 border-transparent text-faint hover:text-foreground"
            >
              <X className="size-3.5" />
            </Button>
          )}
        </div>
        <div className="mt-2 flex items-center gap-2">
          <h2 className="flex items-center gap-2 text-lg leading-snug font-semibold">
            {orderPlan.data ? (
              <>
                <span className={orderPlan.data.side === "buy" ? "text-buy-fg" : "text-sell-fg"}>
                  {SIDE[orderPlan.data.side]}
                </span>
                <SecurityLabel security={orderPlan.data.position.security} />
              </>
            ) : (
              <>
                原单 <span className="font-mono">{shortId(o.order_id, "O-")}</span>
              </>
            )}
          </h2>
          <CopyableId value={o.order_id} prefix="O-" label="原单编号" />
        </div>
        <p className="mt-0.5 text-2xs text-faint">
          {isUnknown
            ? "原单可能已发送。系统只按原单身份查询终端回执，不会重发"
            : "已有成交但缺少成交明细，可在此直接滑出抽屉补录券商证据并入账"}
        </p>
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-5 py-3.5">
        <SectionTitle>原单状态</SectionTitle>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
          <Kv k="发送" v={SEND_STATE[o.send_state]} />
          <Kv k="终态" v={orderTerminationLabel(o.termination, o.filled_shares)} />
          <Kv k="券商编号" v={o.external_order_id ?? UNKNOWN} mono />
          <Kv k="已成交" v={`${shares(o.filled_shares)} 股`} mono />
          {o.remaining_shares != null && (
            <Kv k="剩余未成" v={`${shares(o.remaining_shares)} 股`} mono />
          )}
          <Kv k="成交金额" v={`${yuan(o.filled_amount)} 元`} mono />
          <Kv k="计算费用" v={`${yuan(o.calculated_fee)} 元`} mono />
          {orderPlan.data && (
            <Kv
              k="交易单元"
              v={
                <PeekLink
                  target={{ kind: "unit", id: orderPlan.data.position.unit_id }}
                  className="font-mono text-foreground hover:underline"
                >
                  {shortId(orderPlan.data.position.unit_id, "U-")}
                </PeekLink>
              }
            />
          )}
        </dl>
      </div>
      <div className="flex flex-none flex-col gap-2 border-t border-border-soft bg-inset/70 px-5 pt-3.5 pb-4">
        <ErrorBanner error={query.error ?? cancel.error} />
        {queried && (
          <Banner tone={queried.send_state === "possibly_sent" ? "warn" : "ok"} variant="inline">
            最新查询结果：{SEND_STATE[queried.send_state]}
            {queried.external_order_id ? ` · 券商编号 ${queried.external_order_id}` : ""}
          </Banner>
        )}
        {canQuery && (
          <Button
            variant={isUnknown ? "primary" : "secondary"}
            size="lg"
            pending={query.pending}
            pendingText="查询中…"
            onClick={() => void runQuery()}
          >
            {query.uncertain ? "按原身份重试查询" : "按原身份查询"}
          </Button>
        )}
        {canEvidence && (
          <Button
            variant={isUnknown ? "secondary" : "primary"}
            size="lg"
            onClick={() => setEvidenceOpen(true)}
            className="gap-1.5"
          >
            <ShieldAlert className="size-3.5" />
            补录券商证据
          </Button>
        )}
        <div className="flex items-center gap-2">
          {canCancel && (
            <Button
              variant="secondary"
              size="sm"
              disabled={cancel.pending}
              onClick={() => setCancelOpen(true)}
              className="flex-none"
            >
              撤单
            </Button>
          )}
          <DetailLink target={orderTarget(o.order_id, from)}>
            在委托与成交中查看完整原单
          </DetailLink>
        </div>
      </div>

      {evidenceOpen && (
        <EvidenceSheet
          open={evidenceOpen}
          onOpenChange={setEvidenceOpen}
          order={o}
          plan={orderPlan.data}
          onDone={() => {
            setEvidenceOpen(false);
            onDone();
          }}
        />
      )}

      <ConfirmDialog
        open={cancelOpen}
        onOpenChange={(open) => !cancel.pending && setCancelOpen(open)}
        title={`确认撤回原单 ${shortId(o.order_id, "O-")}？`}
        description="将向券商终端按原单身份发送撤单指令；已成交部分不受影响。"
        confirmLabel="确认撤单"
        tone="danger"
        pending={cancel.pending}
        onConfirm={() => void runCancel()}
      />
    </>
  );
}

export function PlanDetailSkeleton() {
  return (
    <div className="flex flex-1 flex-col">
      <div className="flex-none space-y-3 border-b px-[18px] pt-4 pb-3.5">
        <div className="flex items-center justify-between">
          <Skeleton className="h-5 w-24" />
          <Skeleton className="h-5 w-16" />
        </div>
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-3.5 w-52" />
        <div className="grid grid-cols-3 gap-3 pt-1">
          <Skeleton className="h-11" />
          <Skeleton className="h-11" />
          <Skeleton className="h-11" />
        </div>
      </div>
      <div className="flex-1 space-y-4 px-[18px] py-4">
        <Skeleton className="h-16 w-full" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-28 w-full" />
      </div>
    </div>
  );
}

function workflowTarget(workflowId: string, from: string, runId?: string) {
  return runId ? linkOptions({ to: "/workflows/$workflowId/runs/$runId", params: { workflowId, runId }, search: { from } })
    : linkOptions({ to: "/workflows/$workflowId", params: { workflowId }, search: { from } });
}

function orderTarget(orderId: string, from: string) {
  return linkOptions({ to: "/execution/orders/$orderId", params: { orderId }, search: { from } });
}

function DetailLink({ target, children }: { target: ReturnType<typeof workflowTarget | typeof orderTarget>; children: ReactNode }) {
  return (
    <ButtonLink {...target} variant="secondary" size="lg" className="w-full gap-1 text-[12.5px]">
      {children}
      <ChevronRight className="size-3.5" />
    </ButtonLink>
  );
}

function Stat({
  label,
  value,
  unit,
  small,
  loading,
}: {
  label: string;
  value: string;
  unit?: string;
  small?: boolean;
  loading?: boolean;
}) {
  return (
    <div className="min-w-0">
      <span className="block text-2xs text-faint">{label}</span>
      {loading ? (
        <Skeleton className={cn("mt-1", small ? "h-4 w-16" : "h-5 w-20")} />
      ) : (
        <b className={cn("block truncate font-mono font-semibold text-foreground", small ? "text-xs" : "text-[15px]")}>
          {value}
          {unit && <em className="ml-0.5 font-sans text-2xs font-normal text-faint not-italic">{unit}</em>}
        </b>
      )}
    </div>
  );
}

function Kv({ k, v, mono }: { k: string; v: ReactNode; mono?: boolean }) {
  return (
    <div className="flex min-w-0 items-baseline justify-between gap-2">
      <dt className="text-2xs whitespace-nowrap text-faint">{k}</dt>
      <dd className={cn("truncate text-xs font-semibold text-body", mono && "font-mono")}>{v}</dd>
    </div>
  );
}

function Chain({
  k,
  v,
  extra,
  target,
  peek,
  extraPeek,
  tip,
  mono,
  current,
}: {
  k: string;
  v: string;
  extra?: string;
  target?: ReturnType<typeof workflowTarget>;
  peek?: PeekTarget;
  extraPeek?: PeekTarget;
  tip?: string;
  mono?: boolean;
  current?: boolean;
}) {
  const valueNode =
    peek ? (
      <PeekLink target={peek} className={cn("text-foreground hover:underline", mono && "font-mono")}>
        {v}
      </PeekLink>
    ) : target ? (
      <Link {...target} className={cn("text-foreground hover:underline", mono && "font-mono")}>
        {v}
      </Link>
    ) : (
      <span className={cn(mono && "font-mono")}>{v}</span>
    );

  return (
    <li className="relative flex min-h-6 items-baseline gap-2 pl-3.5 after:absolute after:top-3.5 after:-bottom-px after:left-[4.5px] after:w-px after:bg-border-soft last:after:hidden">
      <i
        aria-hidden
        className={cn(
          "absolute top-[7px] left-0.5 size-[5px] rounded-full border border-input bg-slot",
          current && "border-info bg-primary ring-3 ring-primary/15",
        )}
      />
      <span className="w-11 flex-none text-2xs text-faint">{k}</span>
      <span className="min-w-0 truncate font-semibold text-body">
        {tip ? (
          <Tip content={tip}>
            <span>{valueNode}</span>
          </Tip>
        ) : (
          valueNode
        )}
        {extra &&
          (extraPeek ? (
            <PeekLink
              target={extraPeek}
              className="ml-1.5 font-normal text-foreground hover:underline"
            >
              {extra}
            </PeekLink>
          ) : (
            <span className="ml-1.5 font-normal text-body">{extra}</span>
          ))}
      </span>
    </li>
  );
}
