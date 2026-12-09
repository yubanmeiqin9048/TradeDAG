/**
 * 原单详情面板：四阶段执行状态管线、成交进度与费用对照、已入账成交粘性表头与券商证据时间线。
 */
import {
  ArrowUpRight,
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

import { api, type BookedFill, type Evidence, type Order, type Unit } from "@/api/resources";
import { StatusDot } from "@/components/ui/status-dot";
import { CountBadge } from "@/components/ui/count-badge";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { CopyableId } from "@/components/ui/copy-button";
import { EmptyState } from "@/components/ui/empty-state";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useCommand } from "@/hooks/use-command";
import { usePoll, type Poll } from "@/hooks/use-poll";
import { useVisibleOnce } from "@/hooks/use-visible-once";
import { avgFillPrice, sumDecimal } from "@/lib/decimal";
import { UNKNOWN, beijingDateTime, decimal, shares, shortId, yuan } from "@/lib/format";
import { ACCEPTANCE, SEND_STATE, SIDE, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

import { EvidenceSheet } from "./evidence-sheet";
import {
  acceptanceTone,
  CANCEL,
  cancelTone,
  FACT_META,
  nonCancellableReason,
  ORDER_CHANGES,
  PLAN_CHANGES,
  RECON,
  sendTone,
  TERMINATION,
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
  const plan = usePoll((s) => api.plan(order.plan_id, s), [order.plan_id], PLAN_CHANGES);
  const fillsView = useVisibleOnce<HTMLElement>();
  const evidenceView = useVisibleOnce<HTMLElement>();
  const fills = usePoll((s) => api.fills(id, { limit: 200 }, s), [id], { ...ORDER_CHANGES, enabled: fillsView.visible });
  const evidence = usePoll((s) => api.evidence(id, { limit: 200 }, s), [id], {
    ...ORDER_CHANGES,
    enabled: evidenceView.visible,
  });
  const query = useCommand(api.queryOrder);
  const cancel = useCommand(api.cancelOrder);

  const [cancelOpen, setCancelOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [evidenceSession, setEvidenceSession] = useState(0);

  const [label, tone] = RECON[order.reconciliation];
  const p = plan.data;
  const unitName = p ? (unitMap.get(p.position.unit_id)?.config.name ?? shortId(p.position.unit_id, "U-")) : undefined;
  const fillItems = fills.data?.items ?? [];
  const evidenceItems = evidence.data?.items ?? [];
  const cancellable =
    order.termination === "open" && (order.cancel_state === "none" || order.cancel_state === "rejected");
  const cancelDisabledReason = cancellable ? null : nonCancellableReason(order);

  const changed = () => {
    onChanged();
    void fills.refresh();
    void evidence.refresh();
  };

  const handleQuery = async () => {
    const updated = await query.run(id);
    if (updated) {
      changed();
      const [nextLabel] = RECON[updated.reconciliation];
      toast.success(
        "已按原身份查询最新状态",
        `${shortId(id, "O-")} · ${nextLabel}（${TERMINATION[updated.termination]}，成交 ${shares(updated.filled_shares)} 股）`,
      );
    }
  };

  const handleCancel = async () => {
    const updated = await cancel.run(id);
    if (updated) {
      changed();
      toast.success("撤单请求已提交", `${shortId(id, "O-")} · 撤单状态：${CANCEL[updated.cancel_state]}`);
    }
  };

  const plannedShares = p?.shares ?? 0;
  const fillRatio =
    plannedShares > 0 ? Math.min(100, Math.round((order.filled_shares / plannedShares) * 100)) : null;
  const remainingShares = plannedShares > 0 ? Math.max(0, plannedShares - order.filled_shares) : null;
  const avgPrice = avgFillPrice(order.filled_amount, order.filled_shares);

  const needsActionPrimary = order.reconciliation === "needs_evidence" || order.send_state === "possibly_sent";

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
          正在通过直达链接查看原单 <span className="font-mono font-medium">{shortId(id, "O-")}</span>（当前不在左侧筛选队列中）。
        </Banner>
      )}

      <Card className="flex-none overflow-hidden">
        <div className="flex flex-wrap items-start justify-between gap-4 px-[18px] pt-4 pb-3.5">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={tone} dot>
                {label}
              </Badge>
              <CopyableId value={id} prefix="O-" label="原单编号" />
              {unitName && (
                <span className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5 text-2xs text-muted-foreground">
                  <Layers className="size-2.5 text-faint" />
                  {unitName}
                </span>
              )}
            </div>

            <h2 className="mt-2 flex flex-wrap items-baseline gap-x-2 gap-y-1 text-lg font-semibold">
              {p ? (
                <>
                  <span className={p.side === "buy" ? "text-buy-fg" : "text-sell-fg"}>{SIDE[p.side]}</span>
                  <span className="font-mono text-[16px] text-foreground">
                    {p.position.security.market}
                    {p.position.security.code}
                  </span>
                  <span className="text-xs font-normal text-muted-foreground">
                    计划 {shares(p.shares)} 股 · 限价 <span className="font-mono text-body">{decimal(p.limit_price)}</span> 元
                  </span>
                </>
              ) : (
                <span>原单 {shortId(id, "O-")}</span>
              )}
            </h2>

            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-faint">
              <Tip content={`完整计划编号：${order.plan_id}`}>
                <a
                  href={`#/pending/plans/${encodeURIComponent(order.plan_id)}`}
                  className="inline-flex items-center gap-0.5 font-mono text-muted-foreground transition-colors hover:text-info-fg"
                >
                  计划 {shortId(order.plan_id, "P-")}
                  <ArrowUpRight className="size-3" />
                </a>
              </Tip>
              <span aria-hidden className="text-border">
                ·
              </span>
              {order.external_order_id ? (
                <CopyableId
                  value={order.external_order_id}
                  label="券商委托编号"
                  display={`券商编号 ${order.external_order_id}`}
                />
              ) : (
                <span className="font-mono">券商编号 {UNKNOWN}</span>
              )}
            </div>
          </div>

          <div className="flex flex-none flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="secondary"
              pending={query.pending}
              pendingText="查询中…"
              onClick={() => void handleQuery()}
            >
              {!query.pending && <RefreshCw />}
              {query.uncertain ? "按原身份重试查询" : "按原身份查询"}
            </Button>
            <Button size="sm" variant={needsActionPrimary ? "primary" : "secondary"} onClick={() => setEvidenceOpen(true)}>
              <Plus />
              补录证据
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={!cancellable}
              pending={cancel.pending}
              pendingText="请求中…"
              onClick={() => setCancelOpen(true)}
            >
              {!cancel.pending && <XCircle />}
              {cancel.uncertain ? "重试撤单" : "撤单"}
            </Button>
          </div>
        </div>

        {order.send_state === "possibly_sent" && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0">
            原单可能已发送、结果未知：系统绝不会重发。请按原身份查询终端，或依据券商凭证补录证据。
          </Banner>
        )}
        {order.send_state !== "possibly_sent" && order.reconciliation === "needs_evidence" && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0">
            当前缺少终态或成交凭证，需补录券商证据后方可完成核对并入账至单元持仓与资金。
          </Banner>
        )}

        <div className="grid grid-cols-2 border-t border-border-soft bg-inset/35 sm:grid-cols-4 [&>div]:px-[18px] [&>div]:py-3 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <StageCell step="1" label="发送" value={SEND_STATE[order.send_state]} tone={sendTone(order.send_state)} />
          <StageCell step="2" label="受理" value={ACCEPTANCE[order.acceptance]} tone={acceptanceTone(order.acceptance)} />
          <StageCell
            step="3"
            label="终态"
            value={TERMINATION[order.termination]}
            tone={terminationTone(order.termination, order.send_state)}
            calm={order.reconciliation === "reconciled" && order.termination === "remainder_cancelled"}
          />
          <StageCell step="4" label="撤单" value={CANCEL[order.cancel_state]} tone={cancelTone(order.cancel_state)} />
        </div>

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
            {p && (
              <div className="mt-2">
                <Progress
                  value={fillRatio ?? 0}
                  aria-label="成交进度"
                  indicatorClassName={
                    order.filled_shares >= p.shares ? "bg-ok" : p.side === "buy" ? "bg-buy" : "bg-sell"
                  }
                />
                <p className="mt-1 font-mono text-[11px] text-faint">
                  计划 {shares(p.shares)} 股
                  {remainingShares !== null && remainingShares > 0 && ` · 未成 ${shares(remainingShares)} 股`}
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
              {avgPrice ? `成交均价 ${avgPrice} 元` : p ? `委托限价 ${decimal(p.limit_price)} 元` : "暂无成交均价"}
            </p>
          </div>

          <div className="min-w-0">
            <span className="block text-2xs text-faint">计算费用</span>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {yuan(order.calculated_fee)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">元</em>
            </b>
            <p className="mt-1.5 font-mono text-[11px] text-faint">
              {p ? `计划预估 ${yuan(p.estimated_fee)} 元` : "按当前 A 股费用规则核算"}
            </p>
          </div>
        </div>

        {(cancelDisabledReason || query.error || cancel.error) && (
          <div className="flex flex-col gap-2 border-t border-border-soft bg-inset/25 px-[18px] py-2.5">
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
        <BookedFillsCard ref={fillsView.ref} fills={fills} items={fillItems} />
        <EvidenceCard ref={evidenceView.ref} evidence={evidence} items={evidenceItems} onAdd={() => setEvidenceOpen(true)} />
      </div>

      <ConfirmDialog
        open={cancelOpen}
        onOpenChange={setCancelOpen}
        tone="warn"
        title="确认请求撤单"
        description="将向交易终端发出撤单请求，仅撤销该原单尚未成交的余量；已经成交的部分不受影响。"
        confirmLabel="确认撤单"
        cancelLabel="暂不撤单"
        pending={cancel.pending}
        details={
          <dl className="grid grid-cols-[72px_minmax(0,1fr)] gap-y-1.5">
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
                  {p.position.security.market}
                  {p.position.security.code} · 限价 {decimal(p.limit_price)} 元
                </dd>
              </>
            )}
            <dt className="text-faint">券商编号</dt>
            <dd className="font-mono">{order.external_order_id ?? UNKNOWN}</dd>
            <dt className="text-faint">成交进度</dt>
            <dd className="font-mono">
              已成 {shares(order.filled_shares)} 股
              {p ? ` / 计划 ${shares(p.shares)} 股` : ""}
            </dd>
          </dl>
        }
        onConfirm={handleCancel}
      />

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
    </div>
  );
}

function StageCell({
  step,
  label,
  value,
  tone,
  calm = false,
}: {
  step: string;
  label: string;
  value: string;
  tone: Tone;
  calm?: boolean;
}) {
  return (
    <div className="min-w-0">
      <div className="flex items-center gap-1.5 text-2xs text-faint">
        <span className="font-mono text-2xs opacity-70">{step}</span>
        <span>{label}</span>
      </div>
      <div className="mt-1 flex items-center gap-1.5">
        <StatusDot tone={tone} />
        <b
          className={cn(
            "truncate text-xs font-semibold",
            tone === "fail"
              ? "text-fail-fg"
              : tone === "warn" && !calm
                ? "text-warn-fg"
                : tone === "live"
                  ? "text-info-fg"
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
}: {
  ref: Ref<HTMLElement>;
  fills: Poll<{ items: BookedFill[]; total: number; refreshed_at: string }>;
  items: BookedFill[];
}) {
  const totalShares = useMemo(() => items.reduce((n, f) => n + f.shares, 0), [items]);
  const totalAmount = useMemo(() => sumDecimal(items.map((f) => f.amount)), [items]);

  return (
    <Card ref={ref} className="flex min-h-0 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            已入账成交
            {fills.data && <CountBadge value={fills.data.total} />}
          </>
        }
        hint="核对后计入单元持仓与资金"
        aside={
          items.length > 0 && (
            <span className="font-mono text-2xs text-muted-foreground">
              {shares(totalShares)} 股 · {yuan(totalAmount)} 元
            </span>
          )
        }
      />

      {fills.loading && !fills.data ? (
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-7 w-full" />
          <Skeleton className="h-7 w-full" />
          <Skeleton className="h-7 w-5/6" />
        </div>
      ) : fills.error && items.length === 0 ? (
        <EmptyState
          compact
          tone="warn"
          title="入账成交读取失败"
          description={fills.error.problem.message}
          className="min-h-0 flex-1"
          action={
            <Button size="sm" variant="secondary" onClick={() => void fills.refresh()}>
              <RefreshCw />
              重试
            </Button>
          }
        />
      ) : items.length > 0 ? (
        <div className="min-h-0 flex-1 overflow-y-auto">
          <table className="w-full text-xs">
            <thead className="sticky top-0 z-10 bg-card shadow-[inset_0_-1px_0_var(--border)]">
              <tr className="text-2xs text-faint [&>th]:h-8 [&>th]:bg-overlay/[.02] [&>th]:px-4 [&>th]:text-right [&>th]:font-medium [&>th:first-child]:text-left">
                <th>成交编号</th>
                <th>交易日</th>
                <th>股数</th>
                <th>成交金额（元）</th>
              </tr>
            </thead>
            <tbody>
              {items.map((f) => (
                <tr
                  key={f.fill_id}
                  className="border-b border-border-soft transition-colors last:border-b-0 hover:bg-overlay/[.02] [&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td:first-child]:text-left"
                >
                  <td>
                    <CopyableId
                      value={f.broker_fill_id ?? f.fill_id}
                      label="成交编号"
                      display={f.broker_fill_id ?? shortId(f.fill_id, "F-")}
                    />
                  </td>
                  <td className="font-mono text-muted-foreground">{f.trading_date}</td>
                  <td className="font-mono tabular-nums">{shares(f.shares)}</td>
                  <td className="font-mono font-medium tabular-nums">{yuan(f.amount)}</td>
                </tr>
              ))}
            </tbody>
            {items.length > 1 && (
              <tfoot className="sticky bottom-0 bg-card shadow-[inset_0_1px_0_var(--border)]">
                <tr className="bg-overlay/[.02] text-2xs font-semibold [&>td]:h-8 [&>td]:px-4 [&>td]:text-right [&>td:first-child]:text-left">
                  <td colSpan={2} className="text-muted-foreground">
                    合计（{items.length} 笔）
                  </td>
                  <td className="font-mono tabular-nums">{shares(totalShares)}</td>
                  <td className="font-mono tabular-nums">{yuan(totalAmount)}</td>
                </tr>
              </tfoot>
            )}
          </table>
        </div>
      ) : (
        <EmptyState
          compact
          icon={Receipt}
          title="尚无入账成交"
          description="补录券商证据并核对后，成交会出现在这里"
          className="min-h-0 flex-1"
        />
      )}
    </Card>
  );
}

function EvidenceCard({
  ref,
  evidence,
  items,
  onAdd,
}: {
  ref: Ref<HTMLElement>;
  evidence: Poll<{ items: Evidence[]; total: number; refreshed_at: string }>;
  items: Evidence[];
  onAdd: () => void;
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
          items.length > 0 ? (
            <Button size="sm" variant="ghost" onClick={onAdd}>
              <Plus />
              补充记录
            </Button>
          ) : undefined
        }
      />

      {evidence.loading && !evidence.data ? (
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
            <Button size="sm" variant="secondary" onClick={() => void evidence.refresh()}>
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
          description="点击「补录证据」记录券商成交回报、交割单或终端委托截图"
          className="min-h-0 flex-1"
          action={
            <Button size="sm" variant="secondary" onClick={onAdd}>
              <Plus />
              立即补录证据
            </Button>
          }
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
        {e.fact === "rejected" ? (
          <Badge tone="fail" dot>
            {meta.label}
          </Badge>
        ) : (
          <span className="inline-flex h-5 items-center gap-1.5 rounded-md border border-border-soft bg-inset px-1.5 text-2xs font-medium whitespace-nowrap text-body">
            <StatusDot tone={meta.tone} />
            {meta.label}
          </span>
        )}
        <span className="font-mono text-2xs text-muted-foreground">{e.trading_date}</span>
        <CopyableId value={e.evidence_id} prefix="E-" label="证据编号" />
        <span className="ml-auto font-mono text-2xs whitespace-nowrap text-faint">观察于 {beijingDateTime(e.observed_at)}</span>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-body">
        <span className="font-mono">
          累计 <b className="font-semibold">{e.cumulative_shares ?? UNKNOWN}</b> 股
        </span>
        <span className="font-mono text-muted-foreground">
          {e.cumulative_amount ? `${yuan(e.cumulative_amount)} 元` : "金额未知"}
        </span>
        {e.cancelled_shares !== null && e.cancelled_shares > 0 && (
          <span className="font-mono text-warn-fg">已撤 {shares(e.cancelled_shares)} 股</span>
        )}
        {e.external_order_id && <span className="font-mono text-faint">券商号 {e.external_order_id}</span>}
        <span className="font-mono text-faint">明细 {e.fills.length} 笔</span>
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
