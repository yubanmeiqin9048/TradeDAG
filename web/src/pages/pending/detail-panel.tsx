/**
 * 待处理详情面板：固定计划确认/取消、结果未知原单查询、需补证据原单引导与失败轮次跳转。
 */
import { ArrowUpRight, Check, ChevronRight, Lock, X } from "lucide-react";
import { useState, type ReactNode } from "react";

import { api, type Order, type Plan, type Unit } from "@/api/resources";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button, ButtonLink } from "@/components/ui/button";
import { CopyableId } from "@/components/ui/copy-button";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction, useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { UNKNOWN, beijingDateTime, beijingTime, decimal, secondsLeft, shares, shortId, yuan } from "@/lib/format";
import { ENVIRONMENT_LABEL, ENVIRONMENT_TRADE_LABEL, RUN_STATUS, SEND_STATE, SIDE, pricingText, sessionsText } from "@/lib/labels";
import { linkFrom } from "@/lib/return-link";
import { cn } from "@/lib/utils";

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

const ORDER_CHANGES = { topics: ["orders"] } as const;
const RESOURCE_CHANGES = { topics: ["plans", "orders", "account"] } as const;

export function PlanDetail({
  plan,
  securityName,
  mode: planState,
  now,
  unit,
  wfName,
  onClose,
  onStart,
  onDone,
}: {
  plan: Plan;
  securityName?: string;
  mode: PlanMode;
  now: number;
  unit: Unit | undefined;
  wfName: (id: string) => string;
  onClose?: () => void;
  onStart: () => void;
  onDone: (plan?: Plan) => void;
}) {
  const batch = usePoll((s) => api.batch(plan.batch_id, s), [plan.batch_id]);
  const resources = usePoll((s) => api.planResources(plan.plan_id, s), [plan.plan_id], RESOURCE_CHANGES);
  const available = resources.data;
  const confirm = useAction(api.confirmPlan);
  const cancel = useAction(api.cancelPlan);
  const [confirmedOrder, setOrder] = useState<Order>();
  const [cancelOpen, setCancelOpen] = useState(false);
  const submitted = planState === "submitted";
  const original = usePoll(
    async (signal) =>
      submitted ? (await api.orders({ plan_id: plan.plan_id, limit: 1 }, signal)).items[0] : undefined,
    [plan.plan_id, submitted],
    ORDER_CHANGES,
  );
  const order = original.data ?? cancel.error?.problem.order ?? confirmedOrder;
  const mode = order ? "submitted" : planState;
  const left = secondsLeft(plan.deadline, now);
  const actionable = mode === "pending" && left > 0;
  const urgent = actionable && left <= URGENT_SECONDS;
  const canCancel = !order && (mode === "pending" || mode === "authorized") && left > 0;
  const manual = plan.rule.confirmation === "manual";
  const [label, tone, dot] = planBadge(plan, mode, now);
  const resourcesLoading = resources.loading && !available;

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

  const securityCode = `${plan.position.security.market}${plan.position.security.code}`;
  const isSimulated = plan.environment === "simulated";
  const envLabel = ENVIRONMENT_LABEL[plan.environment];
  const envTradeLabel = ENVIRONMENT_TRADE_LABEL[plan.environment];
  const confirmButtonLabel = `确认${envLabel}${SIDE[plan.side]}`;

  return (
    <>
      <div className="flex-none border-b border-border-soft px-5 pt-4 pb-4">
        <div className="flex items-center gap-2">
          <Badge tone={tone} dot={dot}>
            {label}
          </Badge>
          <EnvironmentPill environment={plan.environment} muted={mode === "invalid"} full />
          <CopyableId value={plan.plan_id} prefix="P-" label="计划编号" />
          <span
            className={cn(
              "ml-auto inline-flex items-baseline gap-1 rounded-md px-2 py-0.5 text-2xs",
              mode === "invalid" || mode === "submitted" || left <= 0
                ? "text-faint"
                : urgent
                  ? "bg-destructive/10 text-fail-fg"
                  : "bg-warn/10 text-warn-fg",
            )}
          >
            {mode === "submitted" ? (
              "已提交"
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
          {securityName && <span>{securityName}</span>}
          <span className="font-mono text-[19px] tracking-tight text-foreground">{securityCode}</span>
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
            <Kv k="交易单元" v={unit?.config.name ?? UNKNOWN} />
            <Kv k="定价" v={pricingText(plan.rule.pricing)} />
            <Kv k="确认方式" v={manual ? "人工" : "自动"} />
            <Kv k="允许时段" v={sessionsText(plan.rule)} />
            <Kv k="优先级" v={String(plan.rule.priority)} />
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
              {issue.security ? `${issue.security.market}${issue.security.code}：` : ""}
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
              href={batch.data ? linkFrom(`#/workflows/${encodeURIComponent(batch.data.workflow_id)}`) : undefined}
              tip={batch.data?.workflow_id}
            />
            <Chain
              k="轮次"
              v={batch.data ? shortId(batch.data.run_id, "#") : "…"}
              href={
                batch.data
                  ? linkFrom(`#/workflows/${encodeURIComponent(batch.data.workflow_id)}/runs/${encodeURIComponent(batch.data.run_id)}`)
                  : undefined
              }
              tip={batch.data?.run_id}
              mono
            />
            <Chain k="节点" v={plan.main_node_id} mono />
            <Chain k="批次" v={shortId(plan.batch_id, "B-")} tip={plan.batch_id} mono />
            {plan.cycle_id && (
              <Chain
                k="周期"
                v={shortId(plan.cycle_id, "C-")}
                href={linkFrom(`#/units/${encodeURIComponent(plan.position.unit_id)}`)}
                tip={plan.cycle_id}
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
                  : mode === "submitted"
                    ? "已生成原单"
                    : "原单未生成"
              }
              extraHref={order ? linkFrom(`#/execution/orders/${encodeURIComponent(order.order_id)}`) : undefined}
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
              <a
                href={linkFrom(`#/execution/orders/${encodeURIComponent(order.order_id)}`)}
                className="inline-flex items-center gap-0.5 font-medium text-info hover:underline"
              >
                查看原单
                <ArrowUpRight className="size-3" />
              </a>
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
                <span className="font-mono">· {securityCode}</span>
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
          <Banner tone={mode === "invalid" ? "mute" : "info"} variant="inline">
            <span className="text-xs">
              {mode === "invalid"
                ? `失效原因：${planNote(plan, mode, now)}`
                : mode === "authorized"
                  ? `${planNote(plan, mode, now)}，不能重复确认。`
                  : "计划已提交，等待原单核对。"}
            </span>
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
            className="hover:border-destructive/40 hover:bg-destructive/8 hover:text-fail-fg"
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
              {SIDE[plan.side]} <span className="font-mono">{securityCode}</span>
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
  const [queried, setQueried] = useState<Order>();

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
          <DetailLink href={linkFrom(`#/workflows/${encodeURIComponent(r.workflow_id)}/runs/${encodeURIComponent(r.run_id)}`)}>
            查看轮次详情
          </DetailLink>
        </div>
      </>
    );
  }

  const o = queried ?? item.order;
  const isUnknown = item.kind === "unknown";

  const runQuery = async () => {
    const result = await query.run(o.order_id);
    if (result) {
      setQueried(result);
      toast.success("已完成原单核对查询", `原单 ${shortId(result.order_id, "O-")} · ${SEND_STATE[result.send_state]}`);
      onDone();
    }
  };

  return (
    <>
      <div className="flex-none border-b border-border-soft px-5 pt-4 pb-3.5">
        <div className="flex items-center gap-2">
          <EnvironmentPill environment={o.environment} full />
          <Badge tone={isUnknown ? "warn" : "live"}>{isUnknown ? "结果未知" : "需补证据"}</Badge>
          <CopyableId value={o.plan_id} label="计划编号" display={`计划 ${shortId(o.plan_id, "P-")}`} />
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
          <h2 className="text-lg leading-snug font-semibold">
            原单 <span className="font-mono">{shortId(o.order_id, "O-")}</span>
          </h2>
          <CopyableId value={o.order_id} label="原单编号" display="复制编号" />
        </div>
        <p className="mt-0.5 text-2xs text-faint">
          {isUnknown
            ? "原单可能已发送。系统只按原单身份查询终端回执，不会重发"
            : "已有成交但缺少成交明细，需在执行与核对页补录证据后入账"}
        </p>
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-5 py-3.5">
        <SectionTitle>原单状态</SectionTitle>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
          <Kv k="发送" v={SEND_STATE[o.send_state]} />
          <Kv k="券商编号" v={o.external_order_id ?? UNKNOWN} mono />
          <Kv k="已成交" v={`${shares(o.filled_shares)} 股`} mono />
          <Kv k="成交金额" v={`${yuan(o.filled_amount)} 元`} mono />
          <Kv k="计算费用" v={`${yuan(o.calculated_fee)} 元`} mono />
        </dl>
      </div>
      <div className="flex flex-none flex-col gap-2 border-t border-border-soft bg-inset/70 px-5 pt-3.5 pb-4">
        <ErrorBanner error={query.error} />
        {queried && (
          <Banner tone={queried.send_state === "possibly_sent" ? "warn" : "ok"} variant="inline">
            最新查询结果：{SEND_STATE[queried.send_state]}
            {queried.external_order_id ? ` · 券商编号 ${queried.external_order_id}` : ""}
          </Banner>
        )}
        {isUnknown && o.environment === "live" && (
          <Button
            variant="primary"
            size="lg"
            pending={query.pending}
            pendingText="查询中…"
            onClick={() => void runQuery()}
          >
            {query.uncertain ? "按原身份重试查询" : "按原身份查询"}
          </Button>
        )}
        <DetailLink href={linkFrom(`#/execution/orders/${encodeURIComponent(o.order_id)}`)}>
          {isUnknown ? "在执行与核对中查看原单" : "到执行与核对补录证据"}
        </DetailLink>
      </div>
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

function DetailLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <ButtonLink href={href} variant="secondary" size="lg" className="w-full gap-1 text-[12.5px]">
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

function Kv({ k, v, mono }: { k: string; v: string; mono?: boolean }) {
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
  href,
  extraHref,
  tip,
  mono,
  current,
}: {
  k: string;
  v: string;
  extra?: string;
  href?: string;
  extraHref?: string;
  tip?: string;
  mono?: boolean;
  current?: boolean;
}) {
  const valueNode = href ? (
    <a href={href} className={cn("text-info hover:underline", mono && "font-mono")}>
      {v}
    </a>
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
          (extraHref ? (
            <a href={extraHref} className="ml-1.5 font-normal text-info hover:underline">
              {extra}
            </a>
          ) : (
            <span className="ml-1.5 font-normal text-warn-fg">{extra}</span>
          ))}
      </span>
    </li>
  );
}
