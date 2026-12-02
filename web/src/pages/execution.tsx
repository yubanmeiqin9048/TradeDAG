/**
 * 执行与核对：按核对状态浏览原单；选中原单查看发送/受理/终态/撤单、已入账成交与证据，
 * 可按原身份查询、请求撤单、补录券商证据。证据身份按一次补录意图生成，重试沿用，成功后才更换。
 */
import { FileSearch, Plus, Receipt, X, type LucideIcon } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";

import { newCommandKey, type ApiError } from "@/api/client";
import { api, type Evidence, type EvidenceInput, type Order } from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { UNKNOWN, beijingDateTime, beijingTime, decimal, shares, shortId, yuan } from "@/lib/format";
import { ACCEPTANCE, SEND_STATE, SIDE, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

const RECON: Record<Order["reconciliation"], [string, Tone]> = {
  tracking: ["跟踪中", "live"],
  needs_evidence: ["需补证据", "warn"],
  reconciled: ["已核对", "ok"],
};

const TERMINATION: Record<Order["termination"], string> = {
  unknown: "未知",
  open: "未终结",
  filled: "全部成交",
  remainder_cancelled: "余量已撤",
  rejected: "已拒绝",
  not_sent: "未发送",
};

const CANCEL: Record<Order["cancel_state"], string> = {
  none: "未请求",
  requested: "已请求",
  unknown: "结果未知",
  confirmed: "已确认",
  rejected: "被拒绝",
};

const FACT: Record<EvidenceInput["fact"], string> = {
  not_sent: "未发送",
  terminal_received: "终端已接收",
  accepted: "已受理",
  rejected: "已拒绝",
  filled: "全部成交",
  remainder_cancelled: "余量已撤",
  unknown: "未知",
};

const FILTERS: (Order["reconciliation"] | "all")[] = ["needs_evidence", "tracking", "reconciled", "all"];

/** 订阅服务端变更主题：连接可用时由事件触发重读，连接不可用时退回原有轮询。 */
const PLAN_CHANGES = { topics: ["plans"] } as const;
const ORDER_CHANGES = { topics: ["orders"] } as const;

function linkedOrder(): string | undefined {
  const match = /^#\/execution\/orders\/([^/]+)$/.exec(window.location.hash);
  if (!match) return undefined;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return undefined;
  }
}

export function ExecutionPage() {
  const [selected, setSelected] = useState(linkedOrder);
  useEffect(() => {
    const onChange = () => setSelected(linkedOrder());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  const [filter, setFilter] = useState<Order["reconciliation"] | "all">(selected ? "all" : "needs_evidence");
  const orders = usePoll(
    (s) => api.orders({ reconciliation: filter === "all" ? undefined : filter, limit: 200 }, s),
    [filter],
    ORDER_CHANGES,
  );
  const detail = usePoll(
    (signal) => selected ? api.order(selected, signal) : Promise.resolve(undefined),
    [selected],
    ORDER_CHANGES,
  );
  const list = orders.data?.items ?? [];
  const current = selected ? (detail.data?.order_id === selected ? detail.data : undefined) : list[0];

  return (
    <div className="grid grid-cols-[320px_minmax(0,1fr)] items-start gap-4 px-6 py-5">
      {/* 导航栏吸顶、最多一屏高：内容少时按内容收缩，内容多时在栏内滚动，不强行撑满。 */}
      <aside className="sticky top-5 flex max-h-[calc(100vh-100px)] flex-col">
      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <CardHeader
          title={
            <>
              原单
              <Count n={orders.data?.total ?? 0} />
            </>
          }
          hint="结果未知不重发，只按原身份查询"
          aside={orders.data && `读取于 ${beijingTime(orders.data.refreshed_at)}`}
        />
        <div className="grid grid-cols-4 gap-1 border-b p-2">
          {FILTERS.map((f) => (
            <button
              key={f}
              aria-pressed={filter === f}
              onClick={() => {
                setFilter(f);
                window.location.hash = "#/execution";
              }}
              className={cn(
                "h-7 rounded-[5px] text-2xs text-muted-foreground transition-colors hover:text-foreground",
                filter === f && "bg-secondary font-medium text-foreground shadow-[inset_0_0_0_1px_var(--input)]",
              )}
            >
              {f === "all" ? "全部" : RECON[f][0]}
            </button>
          ))}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto">
        <ul>
          {list.map((o) => {
            const [label, tone] = RECON[o.reconciliation];
            const on = current?.order_id === o.order_id;
            return (
              <li key={o.order_id}>
                <button
                  onClick={() => { window.location.hash = `#/execution/orders/${encodeURIComponent(o.order_id)}`; }}
                  aria-current={on || undefined}
                  className={cn(
                    "block w-full border-b border-border-soft px-4 py-2.5 text-left hover:bg-overlay/[.02]",
                    on && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
                  )}
                >
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-xs font-semibold text-body">{shortId(o.order_id, "O-")}</span>
                    <span className="text-2xs text-faint">计划 {shortId(o.plan_id, "P-")}</span>
                    <Badge tone={tone} className="ml-auto">
                      {label}
                    </Badge>
                  </div>
                  <div className="mt-1 flex justify-between text-2xs text-faint">
                    <span>
                      {SEND_STATE[o.send_state]} · {TERMINATION[o.termination]}
                    </span>
                    <span>
                      成交 <b className="font-semibold text-foreground">{shares(o.filled_shares)}</b> 股
                    </span>
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
        <Status poll={orders} empty={filter === "all" ? "尚无原单" : `没有${RECON[filter][0]}的原单`} count={list.length} />
        </div>
      </Card>
      </aside>

      {current ? (
        <OrderDetail key={current.order_id} order={current} onChanged={() => { orders.refresh(); detail.refresh(); }} />
      ) : (
        <Card className="grid h-64 place-items-center text-xs text-faint">
          {selected ? (detail.error?.problem.message ?? "读取原单中…")
            : orders.loading ? "读取中…" : "确认计划生成原单后，在这里跟踪执行与核对"}
        </Card>
      )}
    </div>
  );
}

function OrderDetail({ order, onChanged }: { order: Order; onChanged: () => void }) {
  const id = order.order_id;
  const plan = usePoll((s) => api.plan(order.plan_id, s), [order.plan_id], PLAN_CHANGES);
  const fills = usePoll((s) => api.fills(id, { limit: 200 }, s), [id], ORDER_CHANGES);
  const evidence = usePoll((s) => api.evidence(id, { limit: 200 }, s), [id], ORDER_CHANGES);
  const query = useCommand(api.queryOrder);
  const cancel = useCommand(api.cancelOrder);
  const [recording, setRecording] = useState(order.reconciliation === "needs_evidence");
  const [label, tone] = RECON[order.reconciliation];
  const p = plan.data;
  const fillItems = fills.data?.items ?? [];
  const evidenceItems = evidence.data?.items ?? [];
  const cancellable = order.termination === "open" && (order.cancel_state === "none" || order.cancel_state === "rejected");
  const changed = () => (onChanged(), fills.refresh(), evidence.refresh());

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Card>
        <div className="flex items-start gap-4 px-[18px] pt-4 pb-3.5">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Badge tone={tone} dot>
                {label}
              </Badge>
              <span className="font-mono text-2xs text-faint" title={id}>
                {shortId(id, "O-")}
              </span>
            </div>
            <h2 className="mt-2 text-lg font-semibold">
              {p ? (
                <>
                  <span className={p.side === "buy" ? "text-buy" : "text-sell"}>{SIDE[p.side]}</span>{" "}
                  <span className="font-mono text-[15px] text-body">
                    {p.position.security.market}
                    {p.position.security.code}
                  </span>
                  <span className="ml-2 text-xs font-normal text-muted-foreground">
                    {shares(p.shares)} 股 · 限价 {decimal(p.limit_price)}
                  </span>
                </>
              ) : (
                `原单 ${shortId(id, "O-")}`
              )}
            </h2>
            <p className="mt-0.5 text-2xs text-faint">
              计划 {shortId(order.plan_id, "P-")} · 券商编号 {order.external_order_id ?? UNKNOWN}
            </p>
          </div>
          <div className="ml-auto flex gap-2">
            <Button size="sm" disabled={query.pending} onClick={async () => (await query.run(id)) && changed()}>
              {query.pending ? "查询中…" : "按原身份查询"}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={!cancellable || cancel.pending}
              title={cancellable ? undefined : "仅未终结且无在途撤单的原单可撤"}
              onClick={async () => {
                if (!window.confirm("请求撤销该原单的未成交余量？已成交部分不受影响。")) return;
                if (await cancel.run(id)) changed();
              }}
            >
              {cancel.pending ? "请求中…" : "撤单"}
            </Button>
          </div>
        </div>
        <div className="grid grid-cols-4 border-t [&>div]:px-[18px] [&>div]:py-3 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <Figure label="发送" value={SEND_STATE[order.send_state]} />
          <Figure label="受理" value={ACCEPTANCE[order.acceptance]} />
          <Figure label="终态" value={TERMINATION[order.termination]} />
          <Figure label="撤单" value={CANCEL[order.cancel_state]} />
        </div>
        <div className="grid grid-cols-3 border-t [&>div]:px-[18px] [&>div]:py-3 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <Figure label="已成交" value={shares(order.filled_shares)} unit="股" big />
          <Figure label="成交金额" value={yuan(order.filled_amount)} unit="元" big />
          <Figure label="计算费用" value={yuan(order.calculated_fee)} unit="元" big />
        </div>
        {order.send_state === "possibly_sent" && (
          <div className="border-t border-warn/25 bg-warn/8 px-[18px] py-2 text-2xs text-warn-fg">
            原单可能已发送、结果未知：不会重发。请按原身份查询，或补录券商证据。
          </div>
        )}
        <ErrorLine error={query.error ?? cancel.error} className="mx-[18px] mb-3" />
      </Card>

      {/* 两张明细卡等高：内容各自在卡内滚动，空状态居中，避免一侧撑高、另一侧留下大片空白。 */}
      <div className="grid grid-cols-2 gap-4">
        <Card className="flex h-80 flex-col overflow-hidden">
          <CardHeader
            title={
              <>
                已入账成交
                <Count n={fills.data?.total ?? 0} />
              </>
            }
            hint="核对后计入单元持仓与资金"
          />
          {fillItems.length ? (
            <div className="min-h-0 flex-1 overflow-y-auto">
              <Table
                head={["成交编号", "交易日", "股数", "金额"]}
                rows={fillItems.map((f) => [
                  <span key="f" className="font-mono" title={f.fill_id}>
                    {f.broker_fill_id ?? shortId(f.fill_id, "F-")}
                  </span>,
                  f.trading_date,
                  shares(f.shares),
                  yuan(f.amount),
                ])}
              />
            </div>
          ) : (
            <PanelEmpty
              poll={fills}
              icon={Receipt}
              title="尚无入账成交"
              hint="补录券商证据并核对后，成交会出现在这里"
            />
          )}
        </Card>
        <Card className="flex h-80 flex-col overflow-hidden">
          <CardHeader
            title={
              <>
                证据
                <Count n={evidence.data?.total ?? 0} />
              </>
            }
            hint="券商回报、终端截图等来源的观察记录"
            aside={
              !recording && (
                <Button size="sm" onClick={() => setRecording(true)}>
                  <Plus />
                  补录
                </Button>
              )
            }
          />
          {evidenceItems.length ? (
            <ul className="min-h-0 flex-1 overflow-y-auto">
              {evidenceItems.map((e) => (
                <EvidenceLine key={e.evidence_id} e={e} />
              ))}
            </ul>
          ) : (
            <PanelEmpty
              poll={evidence}
              icon={FileSearch}
              title="尚无证据"
              hint={recording ? "在下方补录券商回报或终端截图" : "点右上角「补录」记录券商回报或终端截图"}
            />
          )}
        </Card>
      </div>

      {recording && (
        <EvidenceForm
          order={order}
          onCancel={() => setRecording(false)}
          onDone={() => {
            setRecording(false);
            changed();
          }}
        />
      )}
    </div>
  );
}

function EvidenceLine({ e }: { e: Evidence }) {
  return (
    <li className="border-b border-border-soft px-4 py-2.5 last:border-b-0">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs">
        <b className="font-semibold whitespace-nowrap">{FACT[e.fact]}</b>
        <span className="whitespace-nowrap text-2xs text-faint">{e.trading_date}</span>
        <span className="ml-auto whitespace-nowrap text-2xs text-faint">观察于 {beijingDateTime(e.observed_at)}</span>
      </div>
      <p className="mt-0.5 truncate text-2xs text-muted-foreground">
        累计 {e.cumulative_shares ?? UNKNOWN} 股 · {e.cumulative_amount ? `${yuan(e.cumulative_amount)} 元` : "金额未知"}
        {e.cancelled_shares ? ` · 已撤 ${e.cancelled_shares} 股` : ""} · 成交 {e.fills.length} 笔 · 来源 {e.source_reference}
      </p>
    </li>
  );
}

type FillDraft = { fill_id: string; shares: string; amount: string };
const DEC = /^\d+(\.\d+)?$/;
const INT = /^\d+$/;

function today(): string {
  return new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" });
}

function EvidenceForm({ order, onCancel, onDone }: { order: Order; onCancel: () => void; onDone: () => void }) {
  // 一次补录意图一个证据身份：失败重试沿用，成功后表单关闭。
  const [evidenceId] = useState(newCommandKey);
  const [fact, setFact] = useState<EvidenceInput["fact"]>("filled");
  const [external, setExternal] = useState(order.external_order_id ?? "");
  const [date, setDate] = useState(today);
  const [source, setSource] = useState("");
  const [cumShares, setCumShares] = useState("");
  const [cumAmount, setCumAmount] = useState("");
  const [cancelled, setCancelled] = useState("");
  const [fills, setFills] = useState<FillDraft[]>([]);
  const save = useCommand(api.addEvidence);

  const optInt = (v: string) => v.trim() === "" || INT.test(v.trim());
  const fillsValid = fills.every((f) => f.fill_id.trim() !== "" && INT.test(f.shares) && Number(f.shares) > 0 && DEC.test(f.amount.trim()));
  const needExternal = fills.length > 0;
  const valid =
    source.trim() !== "" &&
    /^\d{4}-\d{2}-\d{2}$/.test(date) &&
    optInt(cumShares) &&
    optInt(cancelled) &&
    (cumAmount.trim() === "" || DEC.test(cumAmount.trim())) &&
    fillsValid &&
    (!needExternal || external.trim() !== "");
  const setFill = (i: number, patch: Partial<FillDraft>) => setFills(fills.map((f, j) => (j === i ? { ...f, ...patch } : f)));
  const intOrNull = (v: string) => (v.trim() === "" ? null : Number(v.trim()));

  return (
    <Card>
      <CardHeader title="补录证据" hint="按券商凭证原文填写；成交编号保留前导零，未知项留空" />
      <form
        className="px-4 py-3"
        onSubmit={async (e) => {
          e.preventDefault();
          const ext = external.trim() || null;
          const body: EvidenceInput = {
            evidence_id: evidenceId,
            order_id: order.order_id,
            external_order_id: ext,
            observed_at: new Date().toISOString(),
            trading_date: date,
            source_reference: source.trim(),
            fact,
            cumulative_shares: intOrNull(cumShares),
            cancelled_shares: intOrNull(cancelled),
            cumulative_amount: cumAmount.trim() || null,
            fills: fills.map((f) => ({
              fill_id: f.fill_id.trim(),
              order_id: order.order_id,
              external_order_id: ext ?? "",
              trading_date: date,
              shares: Number(f.shares),
              amount: f.amount.trim(),
            })),
          };
          if (await save.run(order.order_id, body)) onDone();
        }}
      >
        {/* 字段按内容定宽、可换行：7 个字段用等宽栅格会剩下一格空位。 */}
        <div className="flex flex-wrap items-end gap-x-3 gap-y-2.5">
          <Field label="事实" className="w-40">
            <select
              className="h-8 rounded-md border border-input bg-inset px-2 text-xs"
              value={fact}
              onChange={(e) => setFact(e.target.value as EvidenceInput["fact"])}
            >
              {(Object.keys(FACT) as EvidenceInput["fact"][]).map((k) => (
                <option key={k} value={k}>
                  {FACT[k]}
                </option>
              ))}
            </select>
          </Field>
          <Field label="券商委托编号" className="w-44">
            <Input className="font-mono" value={external} onChange={(e) => setExternal(e.target.value)} placeholder="未知留空" />
          </Field>
          <Field label="交易日" className="w-36">
            <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
          </Field>
          <Field label="来源" className="w-72">
            <Input value={source} onChange={(e) => setSource(e.target.value)} placeholder="如 交割单 2026-11-24 第 3 行" />
          </Field>
          <Field label="累计成交（股）" className="w-40">
            <Input inputMode="numeric" className="font-mono" value={cumShares} onChange={(e) => setCumShares(e.target.value)} placeholder="未知留空" />
          </Field>
          <Field label="累计成交金额（元）" className="w-44">
            <Input inputMode="decimal" className="font-mono" value={cumAmount} onChange={(e) => setCumAmount(e.target.value)} placeholder="未知留空" />
          </Field>
          <Field label="已撤（股）" className="w-36">
            <Input inputMode="numeric" className="font-mono" value={cancelled} onChange={(e) => setCancelled(e.target.value)} placeholder="未知留空" />
          </Field>
        </div>
        <div className="mt-3 flex items-center justify-between">
          <span className="text-2xs text-faint">逐笔成交明细</span>
          <Button size="sm" variant="ghost" onClick={() => setFills([...fills, { fill_id: "", shares: "", amount: "" }])}>
            <Plus />
            添加成交
          </Button>
        </div>
        {fills.map((f, i) => (
          <div key={i} className="mt-2 grid grid-cols-[1fr_120px_160px_28px] items-center gap-1.5">
            <Input aria-label="成交编号" placeholder="成交编号（原文）" className="font-mono" value={f.fill_id} onChange={(e) => setFill(i, { fill_id: e.target.value })} />
            <Input aria-label="股数" placeholder="股数" inputMode="numeric" className="font-mono" value={f.shares} onChange={(e) => setFill(i, { shares: e.target.value.trim() })} />
            <Input aria-label="金额" placeholder="金额（元）" inputMode="decimal" className="font-mono" value={f.amount} onChange={(e) => setFill(i, { amount: e.target.value })} />
            <button
              type="button"
              aria-label="移除成交"
              className="grid size-7 place-items-center rounded-md text-faint hover:bg-overlay/5 hover:text-foreground"
              onClick={() => setFills(fills.filter((_, j) => j !== i))}
            >
              <X className="size-3.5" />
            </button>
          </div>
        ))}
        <ErrorLine error={save.error} className="mt-3" />
        <div className="mt-3 flex items-center justify-end gap-2">
          {needExternal && !external.trim() && (
            <span className="mr-auto text-2xs text-warn-fg">填写逐笔成交时需要券商委托编号</span>
          )}
          <Button variant="ghost" onClick={onCancel}>
            取消
          </Button>
          <Button type="submit" variant="primary" disabled={!valid || save.pending}>
            {save.pending ? "提交中…" : save.uncertain ? "按原身份重试" : "提交证据"}
          </Button>
        </div>
      </form>
    </Card>
  );
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  if (!rows.length) return null;
  return (
    <table className="w-full text-xs">
      <thead>
        <tr className="text-2xs text-faint [&>th]:h-8 [&>th]:border-b [&>th]:bg-overlay/[.014] [&>th]:px-4 [&>th]:text-right [&>th]:font-medium [&>th:first-child]:text-left">
          {head.map((h) => (
            <th key={h}>{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} className="border-b border-border-soft last:border-b-0 [&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td:first-child]:text-left">
            {r.map((c, j) => (
              <td key={j}>{c}</td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Field({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    <label className={cn("flex min-w-0 flex-col gap-1", className)}>
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </label>
  );
}

function Figure({ label, value, unit, big }: { label: string; value: string; unit?: string; big?: boolean }) {
  return (
    <div className="min-w-0">
      <span className="block text-2xs text-faint">{label}</span>
      <b className={cn("mt-0.5 block truncate font-semibold", big ? "text-[15px]" : "text-xs text-body")}>
        {value}
        {unit && <em className="ml-0.5 text-2xs font-normal text-faint not-italic">{unit}</em>}
      </b>
    </div>
  );
}

/** 卡片头里的条目数，与交易单元、待处理队列的计数样式一致。 */
function Count({ n }: { n: number }) {
  return (
    <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 text-2xs font-medium text-muted-foreground">
      {n}
    </span>
  );
}

/** 卡片空态：居中说明没有记录和下一步操作；读取中、读取失败也占同一位置，避免布局跳动。 */
function PanelEmpty({
  poll,
  icon: Icon,
  title,
  hint,
}: {
  poll: { error: ApiError | undefined; loading: boolean };
  icon: LucideIcon;
  title: string;
  hint: string;
}) {
  if (poll.loading || poll.error) {
    return (
      <p className="grid min-h-0 flex-1 place-items-center px-4 text-2xs text-faint">
        {poll.loading ? "读取中…" : <span className="text-warn-fg">{poll.error?.problem.message}</span>}
      </p>
    );
  }
  return (
    <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2.5 px-6 text-center">
      <span className="grid size-9 place-items-center rounded-lg border bg-inset text-faint">
        <Icon className="size-4" strokeWidth={1.6} />
      </span>
      <div>
        <p className="text-xs font-medium text-muted-foreground">{title}</p>
        <p className="mt-0.5 text-2xs text-faint">{hint}</p>
      </div>
    </div>
  );
}

function Status({ poll, empty, count }: { poll: { error: ApiError | undefined; loading: boolean }; empty: string; count: number | undefined }) {
  if (count) return null;
  const text = poll.loading ? "读取中…" : poll.error ? <span className="text-warn-fg">{poll.error.problem.message}</span> : empty;
  return <p className="px-4 py-5 text-center text-2xs text-faint">{text}</p>;
}

function ErrorLine({ error, className }: { error: ApiError | undefined; className?: string }) {
  if (!error) return null;
  return (
    <p role="alert" className={cn("rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg", className)}>
      {error.problem.code === "commit_unknown" ? "未收到回应，结果未知。再次操作会沿用同一身份。" : error.problem.message}
    </p>
  );
}
