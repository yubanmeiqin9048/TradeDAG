/**
 * 待处理首屏：回答“现在要我做什么”。
 * 待处理队列汇总待确认计划、等待账户证据的计划、结果未知原单、需补证据原单和失败或超时轮次；
 * 最近失效计划不再需要操作，单独列出供查阅。
 * 用户可确认待确认计划，也可取消尚未发送的计划。
 */
import { AlertTriangle, Check, ChevronRight, Clock, FileSearch, Lock, X, XCircle } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";

import { api, type Order, type Plan, type Run, type ServiceStatus, type Unit, type Workflow } from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { useCommand } from "@/hooks/use-command";
import { useNow } from "@/hooks/use-now";
import { usePoll } from "@/hooks/use-poll";
import { UNKNOWN, beijingDateTime, beijingTime, decimal, secondsLeft, shares, shortId, yuan } from "@/lib/format";
import { RUN_STATUS, SEND_STATE, SERVICE, SERVICE_STATE, SIDE, pricingText, sessionsText, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

type PlanMode = "pending" | "authorized" | "invalid" | "submitted";

type Item =
  | { kind: PlanMode; id: string; plan: Plan }
  | { kind: "unknown" | "evidence"; id: string; order: Order }
  | { kind: "run"; id: string; run: Run };

type OtherItem = Exclude<Item, { plan: Plan }>;
type PlanItem = Extract<Item, { plan: Plan }>;

const LIMIT = 200;
const INVALID_LIMIT = 6;

/** 订阅服务端变更主题：连接可用时由事件触发重读，连接不可用时退回原有轮询。 */
const PLAN_CHANGES = { topics: ["plans"] } as const;
const ORDER_CHANGES = { topics: ["orders"] } as const;
const RUN_CHANGES = { topics: ["runs"] } as const;

const PLAN_MODE: Record<PlanMode, [string, Tone, boolean]> = {
  pending: ["待确认计划", "warn", true],
  authorized: ["等待账户证据", "live", true],
  invalid: ["已失效", "mute", false],
  submitted: ["已提交", "ok", false],
};

const PLAN_ORDER: Record<PlanMode, number> = { pending: 0, authorized: 1, submitted: 2, invalid: 3 };
const PLAN_STATUS_ORDER: Record<Plan["status"], number> = { pending: 0, authorized: 1, invalid: 2, submitted: 3 };

/** 计划展示状态由服务端状态和本地截止时间共同决定，超时后立即停止提供确认入口。 */
function planMode(plan: Plan, now: number): PlanMode {
  if (plan.status === "submitted") return "submitted";
  if (plan.status === "authorized") return "authorized";
  if (plan.status === "pending" && secondsLeft(plan.deadline, now) > 0) return "pending";
  return "invalid";
}

/** 等待中的计划只有在服务端写明原因且未到本地截止时间时才显示具体等待原因。 */
function planBadge(plan: Plan, mode: PlanMode, now: number): [string, Tone, boolean] {
  if (mode === "authorized" && (!plan.reason || secondsLeft(plan.deadline, now) <= 0)) {
    return ["等待结果", "mute", false];
  }
  return PLAN_MODE[mode];
}

function planNote(plan: Plan, mode: PlanMode, now: number): string {
  if (mode === "invalid") {
    return plan.status === "invalid" ? (plan.reason ?? "计划已失效") : "已到截止时间，等待服务端确认失效";
  }
  if (mode === "authorized") {
    return plan.reason && secondsLeft(plan.deadline, now) > 0 ? plan.reason : "等待服务端返回最新状态";
  }
  return mode === "submitted" ? "计划已提交，等待原单核对" : "";
}

function usePending() {
  const plans = usePoll((s) => api.plans({ status: "pending", limit: LIMIT }, s), [], PLAN_CHANGES);
  const waiting = usePoll((s) => api.plans({ status: "authorized", limit: LIMIT }, s), [], PLAN_CHANGES);
  const expired = usePoll((s) => api.plans({ status: "invalid", limit: INVALID_LIMIT }, s), [], PLAN_CHANGES);
  const tracking = usePoll((s) => api.orders({ reconciliation: "tracking", limit: LIMIT }, s), [], ORDER_CHANGES);
  const evidence = usePoll(
    (s) => api.orders({ reconciliation: "needs_evidence", limit: LIMIT }, s),
    [],
    ORDER_CHANGES,
  );
  const failed = usePoll((s) => api.runs({ status: "failed", limit: 50 }, s), [], RUN_CHANGES);
  const timedOut = usePoll((s) => api.runs({ status: "timed_out", limit: 50 }, s), [], RUN_CHANGES);
  const recent = usePoll((s) => api.runs({ limit: 6 }, s), [], RUN_CHANGES);
  const units = usePoll((s) => api.units({ limit: LIMIT }, s), []);
  const workflows = usePoll((s) => api.workflows({ limit: LIMIT }, s), []);
  const status = usePoll((s) => api.status(s), []);
  return { plans, waiting, expired, tracking, evidence, failed, timedOut, recent, units, workflows, status };
}

export function PendingPage({ planId }: { planId?: string }) {
  const now = useNow();
  const d = usePending();
  const [selection, setSelection] = useState<{ id: string; plan?: Plan } | undefined>(
    planId ? { id: planId } : undefined,
  );

  const unitName = useMemo(() => {
    const map = new Map<string, Unit>((d.units.data?.items ?? []).map((u) => [u.unit_id, u]));
    return (id: string) => map.get(id)?.config.name ?? shortId(id, "U-");
  }, [d.units.data]);
  const wfName = useMemo(() => {
    const map = new Map<string, Workflow>((d.workflows.data?.items ?? []).map((w) => [w.workflow_id, w]));
    return (id: string) => map.get(id)?.name ?? shortId(id, "W-");
  }, [d.workflows.data]);

  // 选中计划单独读取，列表轮询后计划移出待确认或最近失效分页时仍保留同一计划的反馈。
  const tracked = usePoll<Plan | undefined>(
    (s) => (selection && (selection.plan || selection.id === planId) ? api.plan(selection.id, s) : Promise.resolve(undefined)),
    [selection?.id],
    PLAN_CHANGES,
  );

  const plans = [...(d.plans.data?.items ?? [])].sort((a, b) => a.deadline.localeCompare(b.deadline));
  const waiting = [...(d.waiting.data?.items ?? [])].sort((a, b) => a.deadline.localeCompare(b.deadline));
  const expired = d.expired.data?.items ?? [];
  const unknown = (d.tracking.data?.items ?? []).filter((o) => o.send_state === "possibly_sent");
  const evidence = d.evidence.data?.items ?? [];
  const runs = [...(d.failed.data?.items ?? []), ...(d.timedOut.data?.items ?? [])].filter(
    (r) => beijingDay(r.started_at) === beijingDay(new Date(now).toISOString()),
  );

  const liveSelected = tracked.data?.plan_id === selection?.id ? tracked.data : undefined;
  // 三个列表独立轮询，同一计划可能短暂同时出现在旧响应和失效结果中；按 plan_id 合并，保留更晚状态。
  const planById = new Map<string, Plan>();
  for (const plan of [selection?.plan, ...plans, ...waiting, ...expired, liveSelected]) {
    if (!plan) continue;
    const previous = planById.get(plan.plan_id);
    if (!previous || PLAN_STATUS_ORDER[plan.status] >= PLAN_STATUS_ORDER[previous.status]) {
      planById.set(plan.plan_id, plan);
    }
  }
  const planItems: PlanItem[] = [...planById.values()]
    .map((plan) => ({ kind: planMode(plan, now), id: plan.plan_id, plan }))
    .sort((a, b) => {
      if (a.kind !== b.kind) return PLAN_ORDER[a.kind] - PLAN_ORDER[b.kind];
      const order = a.plan.deadline.localeCompare(b.plan.deadline);
      return a.kind === "invalid" ? -order : order;
    });
  // 待处理队列只放仍需人工跟进的事项；失效计划不再需要操作，单独列在“最近失效计划”中供查阅。
  const items: Item[] = [
    ...planItems.filter((item) => item.kind !== "invalid"),
    ...unknown.map((order) => ({ kind: "unknown" as const, id: order.order_id, order })),
    ...runs.map((run) => ({ kind: "run" as const, id: run.run_id, run })),
    ...evidence.map((order) => ({ kind: "evidence" as const, id: order.order_id, order })),
  ];
  const closed = planItems.filter((item) => item.kind === "invalid");
  const fallback = selection?.plan ? (liveSelected ?? selection.plan) : undefined;
  const current =
    [...items, ...closed].find((i) => i.id === selection?.id) ??
    (fallback ? { kind: planMode(fallback, now), id: fallback.plan_id, plan: fallback } : undefined) ??
    (planId && selection?.id === planId ? undefined : items[0]);
  // 查阅队列之外的计划时提供关闭入口，回到队列首项或运行条件。
  const browsing = !!current && !items.some((i) => i.id === current.id);
  const readErrors = Object.values(d).filter((p) => p.error).length;
  const refreshed = d.plans.data?.refreshed_at;
  const nearest = plans[0] ? secondsLeft(plans[0].deadline, now) : undefined;
  // 已归档单元不再参与交易，单元资金卡片只统计和展示仍在使用的单元。
  const activeUnits = (d.units.data?.items ?? []).filter((u) => !u.archived);

  return (
    <div className="flex min-h-full gap-4 px-6 py-5">
      <section className="flex min-w-0 flex-1 flex-col gap-4">
        <div className="grid flex-none grid-cols-4 gap-3">
          <Kpi label="待确认" value={d.plans.data?.total} icon={Clock} tone="warn">
            {nearest !== undefined ? (
              <>
                最早 <b className="font-medium text-warn">{countdown(nearest)}</b>后到期
              </>
            ) : (
              "暂无待确认计划"
            )}
          </Kpi>
          <Kpi label="结果未知" value={d.tracking.data && unknown.length} icon={AlertTriangle} tone="warn">
            {unknown.length ? "原单可能已发送，不重发" : "无需按原身份核对的原单"}
          </Kpi>
          <Kpi label="需补证据" value={d.evidence.data?.total} icon={FileSearch} tone="mute">
            {evidence[0]
              ? `已成交 ${shares(evidence[0].filled_shares)} 股，缺明细`
              : "成交证据齐全"}
          </Kpi>
          <Kpi label="今日失败轮次" value={d.failed.data && d.timedOut.data && runs.length} icon={XCircle} tone="fail">
            {runs[0] ? `${wfName(runs[0].workflow_id)} ${RUN_STATUS[runs[0].status][0]}` : "今日轮次均未失败"}
          </Kpi>
        </div>

        <Card className={cn("flex flex-col overflow-hidden", items.length ? "min-h-[280px] flex-1" : "flex-none")}>
          <CardHeader
            title={
              <>
                待处理队列
                <Count value={items.length} />
              </>
            }
            hint="需要人工跟进的计划、原单与轮次 · 待确认计划按截止时间升序"
            aside={
              readErrors ? (
                <span className="text-warn-fg">{readErrors} 项读取失败，显示上次数据</span>
              ) : (
                `读取于 ${beijingTime(refreshed)}`
              )
            }
          />
          <div className="min-h-0 flex-1 overflow-auto">
            {!!items.length && <table className="w-full table-fixed border-collapse text-xs">
              <colgroup>
                <col className="w-[76px]" />
                <col className="w-[112px]" />
                <col className="w-[150px]" />
                <col />
                <col className="w-[80px]" />
                <col className="w-[88px]" />
              </colgroup>
              <thead className="sticky top-0 z-10 bg-card">
                <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:border-b [&>th]:bg-overlay/[.014] [&>th]:px-2.5 [&>th]:font-medium">
                  <th>编号</th>
                  <th>类型</th>
                  <th>对象</th>
                  <th>内容</th>
                  <th>截止</th>
                  <th>剩余</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <Row
                    key={`${item.kind}-${item.id}`}
                    item={item}
                    now={now}
                    selected={current?.id === item.id}
                    onSelect={() =>
                      setSelection("plan" in item ? { id: item.id, plan: item.plan } : { id: item.id })
                    }
                    unitName={unitName}
                    wfName={wfName}
                  />
                ))}
              </tbody>
            </table>}
            {!items.length && (
              <div className="flex h-36 flex-col items-center justify-center gap-2 text-center">
                <span
                  className={cn(
                    "grid size-8 place-items-center rounded-full border",
                    readErrors ? "border-warn/25 bg-warn/10 text-warn-fg" : "border-ok/25 bg-ok/10 text-ok-fg",
                  )}
                >
                  {readErrors ? <AlertTriangle className="size-4" /> : <Check className="size-4" strokeWidth={2.4} />}
                </span>
                <p className="text-xs font-medium text-body">
                  {d.plans.loading ? "读取中…" : readErrors ? "读取失败，暂时无法确认是否有待处理事项" : "现在没有需要处理的事项"}
                </p>
                <p className="text-2xs text-faint">新的待确认计划、结果未知原单或失败轮次会出现在这里</p>
              </div>
            )}
          </div>
          {!!items.length && (
            <footer className="flex h-10 flex-none items-center justify-between border-t px-4 text-2xs text-faint">
              <span>
                共 {items.length} 项 · <b className="font-medium text-muted-foreground">{plans.length} 项待确认</b>
                ，仅待确认计划可在右侧详情提交
              </span>
              <span>计划内容只读 · 确认不可改价改量</span>
            </footer>
          )}
        </Card>

        <Card aria-label="最近失效计划" className="flex flex-none flex-col overflow-hidden">
          <CardHeader
            title={
              <>
                最近失效计划
                <Count value={closed.length} />
              </>
            }
            hint="已过期、已取消或因故失效，无需处理，仅供查阅"
            aside={`读取于 ${beijingTime(d.expired.data?.refreshed_at)}`}
          />
          {closed.length ? (
            <table className="w-full table-fixed border-collapse text-xs">
              <colgroup>
                <col className="w-[76px]" />
                <col className="w-[150px]" />
                <col className="w-[34%]" />
                <col />
                <col className="w-[150px]" />
              </colgroup>
              <tbody>
                {closed.map((item) => (
                  <ClosedRow
                    key={item.id}
                    plan={item.plan}
                    now={now}
                    selected={current?.id === item.id}
                    onSelect={() => setSelection({ id: item.id, plan: item.plan })}
                    unitName={unitName}
                  />
                ))}
              </tbody>
            </table>
          ) : (
            <p className="py-5 text-center text-2xs text-faint">
              {d.expired.loading ? "读取中…" : "近期没有失效计划"}
            </p>
          )}
        </Card>

        <div className="grid flex-none grid-cols-[1.6fr_1fr] gap-4">
          <Card className="flex flex-col overflow-hidden">
            <CardHeader title="最近轮次" aside={`读取于 ${beijingTime(d.recent.data?.refreshed_at)}`} />
            <div className="py-1">
              {(d.recent.data?.items ?? []).slice(0, 4).map((r) => {
                const [label, tone] = RUN_STATUS[r.status];
                return (
                  <a
                    key={r.run_id}
                    href={`#/workflows/${encodeURIComponent(r.workflow_id)}/runs/${encodeURIComponent(r.run_id)}`}
                    title="查看轮次详情"
                    className="group flex h-11 items-center gap-2.5 border-t border-border-soft px-4 first:border-t-0 hover:bg-overlay/[.02]"
                  >
                    <span className="w-28 flex-none truncate text-xs font-medium text-body">{wfName(r.workflow_id)}</span>
                    <span className="w-14 flex-none text-2xs text-muted-foreground">{shortId(r.run_id, "#")}</span>
                    <span className="min-w-0 truncate text-2xs text-faint">
                      {deadlineText(r.started_at, now)} 开始 ·{" "}
                      {r.ended_at ? `${beijingTime(r.ended_at)} 结束` : `截止 ${beijingTime(r.deadline)}`}
                    </span>
                    <Badge tone={tone} dot={tone === "live"} className="ml-auto flex-none">
                      {label}
                    </Badge>
                    <ChevronRight className="size-3.5 flex-none text-faint opacity-0 transition-opacity group-hover:opacity-100" />
                  </a>
                );
              })}
              {d.recent.data && !d.recent.data.items.length && <p className="py-6 text-center text-2xs text-faint">暂无轮次</p>}
            </div>
          </Card>
          <Card className="flex flex-col overflow-hidden">
            <CardHeader
              title="单元资金"
              aside={
                <a href="#/units" className="text-info hover:underline">
                  {activeUnits.length} 个单元 · 管理
                </a>
              }
            />
            <div className="flex flex-col gap-3 px-4 py-3 [&>*+*]:border-t [&>*+*]:border-border-soft [&>*+*]:pt-3">
              {activeUnits.slice(0, 3).map((u) => (
                <UnitLine key={u.unit_id} unit={u} />
              ))}
              {d.units.data && !activeUnits.length && (
                <p className="py-3 text-center text-2xs text-faint">
                  尚无交易单元 ·{" "}
                  <a href="#/units" className="text-info hover:underline">
                    创建单元
                  </a>
                </p>
              )}
              {activeUnits.length > 3 && (
                <a href="#/units" className="text-center text-2xs text-info hover:underline">
                  另有 {activeUnits.length - 3} 个单元，查看全部
                </a>
              )}
            </div>
          </Card>
        </div>
      </section>

      <aside className="sticky top-5 flex max-h-[calc(100vh-100px)] w-[384px] flex-none flex-col overflow-hidden rounded-lg border bg-card">
        {current && "plan" in current ? (
          <PlanDetail
            key={current.id}
            plan={current.plan}
            mode={current.kind}
            now={now}
            unit={d.units.data?.items.find((u) => u.unit_id === current.plan.position.unit_id)}
            wfName={wfName}
            onClose={browsing ? () => setSelection(undefined) : undefined}
            onStart={() => setSelection({ id: current.id, plan: current.plan })}
            onDone={(result) => {
              if (result) setSelection((selected) => selected?.id === result.plan_id ? { id: result.plan_id, plan: result } : selected);
              d.plans.refresh();
              d.waiting.refresh();
              d.expired.refresh();
              d.tracking.refresh();
              tracked.refresh();
            }}
          />
        ) : current ? (
          <OtherDetail key={current.id} item={current} wfName={wfName} />
        ) : planId && selection?.id === planId ? (
          <p className="p-4 text-xs">{tracked.error?.problem.message ?? "正在读取指定计划…"}</p>
        ) : (
          <Readiness status={d.status.data} />
        )}
      </aside>
    </div>
  );
}

function beijingDay(iso: string): string {
  return new Date(iso).toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai" });
}

function countdown(s: number): string {
  return s >= 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s} 秒`;
}

/** 带北京时间日期判断的时刻：与当前同属北京时间同一天时只显示时刻，否则带上月日。 */
function deadlineText(iso: string, now: number): string {
  return beijingDay(iso) === beijingDay(new Date(now).toISOString()) ? beijingTime(iso) : beijingDateTime(iso);
}

function Count({ value }: { value: number }) {
  return (
    <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 text-2xs font-medium text-muted-foreground">
      {value}
    </span>
  );
}

/** 失效计划只读行：弱化配色，不显示倒计时，原因直接写在行内。 */
function ClosedRow({
  plan: p,
  now,
  selected,
  onSelect,
  unitName,
}: {
  plan: Plan;
  now: number;
  selected: boolean;
  onSelect: () => void;
  unitName: (id: string) => string;
}) {
  return (
    <tr
      onClick={onSelect}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onSelect())}
      tabIndex={0}
      aria-selected={selected}
      className={cn(
        "cursor-pointer text-muted-foreground outline-none hover:bg-overlay/[.02] focus-visible:bg-overlay/[.03] [&>td]:h-10 [&>td]:border-b [&>td]:border-border-soft [&>td]:px-2.5 [&:last-child>td]:border-b-0",
        selected && "[&>td]:bg-primary/7 [&>td:first-child]:shadow-[inset_2px_0_0_var(--primary)]",
      )}
    >
      <td>
        <span className="text-[11.5px] font-semibold tracking-wide text-muted-foreground">{shortId(p.plan_id, "P-")}</span>
      </td>
      <td className="truncate">{unitName(p.position.unit_id)}</td>
      <td className="truncate">
        <b className={cn("font-semibold opacity-75", p.side === "buy" ? "text-buy" : "text-sell")}>{SIDE[p.side]}</b>{" "}
        <span className="text-body">
          {p.position.security.market}
          {p.position.security.code}
        </span>{" "}
        · {shares(p.shares)} 股
      </td>
      <td className="truncate text-2xs text-faint" title={planNote(p, "invalid", now)}>
        {planNote(p, "invalid", now)}
      </td>
      <td className="text-right font-mono text-2xs whitespace-nowrap text-faint tabular-nums">截止 {deadlineText(p.deadline, now)}</td>
    </tr>
  );
}

function Kpi({
  label,
  value,
  icon: Icon,
  tone,
  children,
}: {
  label: string;
  value: number | undefined | false;
  icon: typeof Clock;
  tone: Tone;
  children: ReactNode;
}) {
  // 为 0 时不上状态色，避免空队列看起来像告警。
  const active = typeof value === "number" && value > 0;
  return (
    <article className="flex h-[100px] min-w-0 flex-col rounded-lg border bg-card px-3.5 py-3">
      <div className="flex items-center justify-between">
        <span className="text-2xs text-muted-foreground">{label}</span>
        <span
          className={cn(
            "grid size-6 place-items-center rounded-md border",
            active && tone === "warn" && "border-warn/20 bg-warn/10 text-warn-fg",
            active && tone === "fail" && "border-destructive/30 bg-destructive/12 text-fail-fg",
            (!active || tone === "mute") && "bg-overlay/[.03] text-muted-foreground",
          )}
        >
          <Icon className="size-3.5" />
        </span>
      </div>
      <div className="mt-0.5 text-[25px] leading-tight font-semibold">
        {typeof value === "number" ? value : "—"}
        <em className="ml-1 text-2xs font-normal text-faint not-italic">项</em>
      </div>
      <div className="mt-auto truncate text-2xs text-faint">{children}</div>
    </article>
  );
}

function Row({
  item,
  now,
  selected,
  onSelect,
  unitName,
  wfName,
}: {
  item: Item;
  now: number;
  selected: boolean;
  onSelect: () => void;
  unitName: (id: string) => string;
  wfName: (id: string) => string;
}) {
  let cells: ReactNode;
  if ("plan" in item) {
    const p = item.plan;
    const left = secondsLeft(p.deadline, now);
    const [label, tone, dot] = planBadge(p, item.kind, now);
    cells = (
      <>
        <td><Id>{shortId(p.plan_id, "P-")}</Id></td>
        <td><Badge tone={tone} dot={dot}>{label}</Badge></td>
        <td className="truncate text-body">{unitName(p.position.unit_id)}</td>
        <td className="truncate">
          <b className={p.side === "buy" ? "text-buy" : "text-sell"}>{SIDE[p.side]}</b> {p.position.security.market}
          {p.position.security.code} · {shares(p.shares)} 股
          <span className="block truncate text-2xs text-muted-foreground">
            {item.kind === "pending" ? (
              <>
                限价 {decimal(p.limit_price)} <span className="text-faint">·</span> 预估费用 {yuan(p.estimated_fee)}
              </>
            ) : (
              planNote(p, item.kind, now)
            )}
          </span>
        </td>
        <td className="text-body">{beijingTime(p.deadline)}</td>
        <td>
          {item.kind === "invalid" || item.kind === "submitted" ? (
            <span className="text-2xs text-faint">{item.kind === "invalid" && left <= 0 ? "已到期" : "—"}</span>
          ) : (
            <span
              className={cn(
                "inline-flex h-[21px] items-center gap-1.5 rounded-[5px] border px-1.5 text-2xs font-semibold",
                left > 0 ? "border-warn/22 bg-warn/9 text-warn-fg" : "bg-overlay/[.025] font-medium text-faint",
              )}
            >
              {left > 0 ? countdown(left) : "已到期"}
            </span>
          )}
        </td>
      </>
    );
  } else if (item.kind === "run") {
    const r = item.run;
    const [label] = RUN_STATUS[r.status];
    cells = (
      <>
        <td><Id>{shortId(r.run_id, "R-")}</Id></td>
        <td><Badge tone="fail">轮次{label}</Badge></td>
        <td className="truncate text-body">{wfName(r.workflow_id)}</td>
        <td className="truncate">
          {beijingTime(r.started_at)} 开始，{label}
          <span className="block truncate text-2xs text-muted-foreground">在轮次详情查看各节点原因</span>
        </td>
        <td className="text-2xs text-faint">已结束</td>
        <td className="text-2xs text-faint">—</td>
      </>
    );
  } else {
    const o = item.order;
    const isUnknown = item.kind === "unknown";
    cells = (
      <>
        <td><Id>{shortId(o.order_id, "O-")}</Id></td>
        <td><Badge tone="warn">{isUnknown ? "结果未知" : "需补证据"}</Badge></td>
        <td className="truncate text-body">原单 · 计划 {shortId(o.plan_id, "P-")}</td>
        <td className="truncate">
          {isUnknown ? `${SEND_STATE[o.send_state]}，不重发` : `已成交 ${shares(o.filled_shares)} 股，缺成交明细`}
          <span className="block truncate text-2xs text-muted-foreground">
            {isUnknown ? "需按原身份查询核对" : `成交金额 ${yuan(o.filled_amount)} 元`}
          </span>
        </td>
        <td className="text-2xs text-faint">{isUnknown ? "—" : "盘后"}</td>
        <td className="text-2xs text-faint">{isUnknown ? "待核对" : "—"}</td>
      </>
    );
  }
  return (
    <tr
      onClick={onSelect}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onSelect())}
      tabIndex={0}
      aria-selected={selected}
      className={cn(
        "cursor-pointer outline-none hover:bg-overlay/[.02] focus-visible:bg-overlay/[.03] [&>td]:h-14 [&>td]:border-b [&>td]:border-border-soft [&>td]:px-2.5 [&>td]:py-1",
        selected && "[&>td]:bg-primary/7 [&>td:first-child]:shadow-[inset_2px_0_0_var(--primary)]",
      )}
    >
      {cells}
    </tr>
  );
}

function Id({ children }: { children: ReactNode }) {
  return <span className="text-[11.5px] font-semibold tracking-wide text-body">{children}</span>;
}

function UnitLine({ unit }: { unit: Unit }) {
  const max = unit.config.max_holdings;
  return (
    <div>
      <div className="flex items-baseline justify-between text-2xs">
        <span className="font-medium text-body">{unit.config.name}</span>
        <span className="text-faint">
          名额 <b className="font-medium text-body">{unit.occupied_slots}/{max}</b>
        </span>
      </div>
      <div className="mt-1 flex justify-between text-2xs text-faint">
        <span>
          现金 <b className="font-semibold text-foreground">{yuan(unit.cash)}</b> 元
        </span>
        <span>
          预占 <b className="font-semibold text-foreground">{yuan(unit.reserved_cash)}</b> 元
        </span>
      </div>
      <div className="mt-1.5 grid gap-[3px]" style={{ gridTemplateColumns: `repeat(${Math.max(max, 1)}, 1fr)` }}>
        {Array.from({ length: max }, (_, i) => (
          <i key={i} className={cn("h-[5px] rounded-sm bg-slot", i < unit.occupied_slots && "bg-primary")} />
        ))}
      </div>
      {!!unit.blockers.length && <p className="mt-1 truncate text-2xs text-warn-fg">{unit.blockers.join("；")}</p>}
    </div>
  );
}

function PlanDetail({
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
  const batch = usePoll((s) => api.batch(plan.batch_id, s), [plan.batch_id]);
  const resources = usePoll((s) => api.planResources(plan.plan_id, s), [plan.plan_id]);
  const available = resources.data;
  const confirm = useCommand(api.confirmPlan);
  const cancel = useCommand(api.cancelPlan);
  const [confirmedOrder, setOrder] = useState<Order>();
  const submitted = planState === "submitted";
  const original = usePoll(
    async (signal) => submitted ? (await api.orders({ plan_id: plan.plan_id, limit: 1 }, signal)).items[0] : undefined,
    [plan.plan_id, submitted],
    ORDER_CHANGES,
  );
  const order = original.data ?? cancel.error?.problem.order ?? confirmedOrder;
  const mode = order ? "submitted" : planState;
  const left = secondsLeft(plan.deadline, now);
  const actionable = mode === "pending" && left > 0;
  const manual = plan.rule.confirmation === "manual";
  const [label, tone, dot] = planBadge(plan, mode, now);

  const submit = async () => {
    onStart();
    const result = await confirm.run(plan.plan_id);
    if (result) {
      setOrder(result);
      onDone();
    }
  };

  return (
    <>
      <div className="flex-none border-b px-[18px] pt-4 pb-3.5">
        <div className="flex items-center gap-2">
          <Badge tone={tone} dot={dot}>{label}</Badge>
          <span className="text-2xs text-muted-foreground">{shortId(plan.plan_id, "P-")}</span>
          <span
            className={cn(
              "ml-auto flex items-baseline gap-1 text-2xs",
              mode === "invalid" || mode === "submitted" || left <= 0 ? "text-faint" : "text-warn",
            )}
          >
            {mode === "submitted" ? (
              "已提交"
            ) : left <= 0 ? (
              "已到期"
            ) : mode === "invalid" ? (
              "已停止"
            ) : (
              <>剩余 <b className="text-[13px] font-semibold">{countdown(left)}</b></>
            )}
          </span>
          {onClose && (
            <button
              type="button"
              aria-label="关闭详情"
              title="关闭详情"
              onClick={onClose}
              className="-mr-1.5 grid size-6 place-items-center rounded-md text-faint hover:bg-overlay/5 hover:text-foreground"
            >
              <X className="size-3.5" />
            </button>
          )}
        </div>
        <h2 className="mt-2 text-lg leading-snug font-semibold">
          <span className={plan.side === "buy" ? "text-buy" : "text-sell"}>{SIDE[plan.side]}</span>{" "}
          <span className="font-mono text-[15px] text-body">
            {plan.position.security.market}
            {plan.position.security.code}
          </span>
        </h2>
        <p className="mt-0.5 text-2xs text-faint">
          {batch.data ? wfName(batch.data.workflow_id) : "读取批次…"} · {unit?.config.name ?? UNKNOWN} · 截止{" "}
          {deadlineText(plan.deadline, now)}
        </p>
        <div className="mt-3 grid grid-cols-3 border-t border-border-soft pt-3 [&>div+div]:border-l [&>div+div]:border-border-soft [&>div+div]:pl-3">
          <Stat label="限价" value={decimal(plan.limit_price)} unit="元/股" />
          <Stat label="数量" value={shares(plan.shares)} unit="股" />
          <Stat label="预估费用" value={yuan(plan.estimated_fee)} unit="元" />
        </div>
      </div>
      <div className="flex flex-none items-start gap-1.5 border-b bg-primary/[.055] px-[18px] py-2 text-2xs leading-normal text-hint">
        <Lock className="mt-0.5 size-3 flex-none text-info" />
        {actionable ? "只读计划 · 确认后按原样提交，不可改价、改量或费用。" : "只读计划 · 当前状态不能确认或修改。"}
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-[18px] [&>section]:border-b [&>section]:border-border-soft [&>section]:py-3 [&>section:last-child]:border-b-0">
        <section>
          <SectionTitle tag="只读">交易规则</SectionTitle>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
            <Kv k="定价" v={pricingText(plan.rule.pricing)} />
            <Kv k="确认方式" v={manual ? "人工" : "自动"} />
            <Kv k="允许时段" v={sessionsText(plan.rule)} />
            <Kv k="优先级" v={String(plan.rule.priority)} />
          </dl>
        </section>
        <section>
          <SectionTitle>计划与可用资源</SectionTitle>
          <div className="grid grid-cols-2 gap-px overflow-hidden rounded-md border bg-border-soft [&>div]:bg-inset [&>div]:px-2.5 [&>div]:py-1.5">
            <Stat label="计划金额" value={yuan(available?.plan_amount)} unit="元" small />
            <Stat label="剩余名额" value={available?.available_slots.toString() ?? UNKNOWN} small />
            {plan.side === "buy" ? (<>
              <Stat label="账户可用现金" value={yuan(available?.account_available_cash)} unit="元" small />
              <Stat label="单元可用现金" value={yuan(available?.unit_available_cash)} unit="元" small />
            </>) : (<>
              <Stat label="账户可卖数量" value={shares(available?.account_sellable_shares)} unit="股" small />
              <Stat label="单元可卖数量" value={shares(available?.unit_sellable_shares)} unit="股" small />
            </>)}
          </div>
          <p className="mt-1 text-2xs text-faint">
            计划金额未含费用。发送前核验并预占资源。账户采集于 {beijingDateTime(available?.account_observed_at)}
            {available?.account_evidence_expired && <span className="ml-1 text-warn-fg">账户证据已过期</span>}
          </p>
          {resources.error && <p role="alert" className="text-2xs text-warn-fg">{resources.error.problem.message}</p>}
        </section>
        <section>
          <SectionTitle tag="只读">身份链</SectionTitle>
          <ol className="text-xs">
            <Chain k="工作流" v={batch.data ? wfName(batch.data.workflow_id) : "…"} />
            <Chain k="轮次" v={batch.data ? shortId(batch.data.run_id, "#") : "…"} />
            <Chain k="节点" v={plan.main_node_id} />
            <Chain k="批次" v={shortId(plan.batch_id, "B-")} />
            <Chain
              k="计划"
              v={shortId(plan.plan_id, "P-")}
              extra={order ? `原单 ${shortId(order.order_id, "O-")}` : mode === "submitted" ? "已生成原单" : "原单未生成"}
              current
            />
          </ol>
        </section>
      </div>

      <div className="flex flex-none flex-col gap-2 border-t px-[18px] pt-3 pb-3.5">
        {order ? (
          <div className="rounded-md border px-3 py-2 text-xs">
            原单 {shortId(order.order_id, "O-")} · {SEND_STATE[order.send_state]}
            <a href={`#/execution/orders/${encodeURIComponent(order.order_id)}`} className="ml-2 text-info hover:underline">
              查看原单
            </a>
          </div>
        ) : actionable ? (
          <>
            {confirm.error && (
              <p role="alert" className="rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg">
                {confirm.error.problem.code === "commit_unknown"
                  ? "未收到回应，结果未知。再次点击会用同一身份核对，不会重复下单。"
                  : confirm.error.problem.message}
              </p>
            )}
            <Button variant="primary" size="lg" disabled={confirm.pending || cancel.pending} onClick={submit}>
              <Check strokeWidth={2.4} />
              {confirm.pending ? "提交中…" : confirm.uncertain ? "按原身份重试" : "确认此计划"}
            </Button>
          </>
        ) : (
          <div
            className={cn(
              "rounded-md border px-3 py-2 text-xs",
              mode === "invalid"
                ? "border-border-soft bg-overlay/[.02] text-muted-foreground"
                : "border-info/20 bg-info/8 text-hint",
            )}
          >
            {mode === "invalid"
              ? `失效原因：${planNote(plan, mode, now)}`
              : mode === "authorized"
                ? `${planNote(plan, mode, now)}，不能重复确认。`
                : "计划已提交，等待原单核对。"}
          </div>
        )}
        {cancel.error && (
          <p role="alert" className="text-xs text-fail-fg">{cancel.error.problem.message}</p>
        )}
        {!order && (mode === "pending" || mode === "authorized") && left > 0 && (
          <Button disabled={confirm.pending || cancel.pending} onClick={async () => {
            if (!cancel.uncertain && !window.confirm(`取消固定计划 ${plan.plan_id}（${plan.position.security.code}，${plan.shares} 股）？取消后此计划永久失效。`)) return;
            onStart();
            onDone(await cancel.run(plan.plan_id));
          }}>
            {cancel.pending ? "取消中…" : cancel.uncertain ? "按原身份重试取消" : "取消计划"}
          </Button>
        )}
        {actionable && (
          <p className="text-center text-2xs text-faint">超时未确认将自动失效 · 截止 {beijingTime(plan.deadline)}</p>
        )}
      </div>
    </>
  );
}

/** 原单和轮次的右栏详情，版式与计划详情一致：头部摘要、只读字段、底部操作。 */
function OtherDetail({ item, wfName }: { item: OtherItem; wfName: (id: string) => string }) {
  const query = useCommand(api.queryOrder);
  if (item.kind === "run") {
    const r = item.run;
    return (
      <>
        <div className="flex-none border-b px-[18px] pt-4 pb-3.5">
          <div className="flex items-center gap-2">
            <Badge tone="fail">轮次{RUN_STATUS[r.status][0]}</Badge>
            <span className="text-2xs text-muted-foreground">{shortId(r.run_id, "#")}</span>
          </div>
          <h2 className="mt-2 text-lg leading-snug font-semibold">{wfName(r.workflow_id)}</h2>
          <p className="mt-0.5 text-2xs text-faint">轮次未正常完成，各节点原因见轮次详情</p>
        </div>
        <div className="min-h-0 flex-1 overflow-auto px-[18px] py-3">
          <SectionTitle tag="只读">时间</SectionTitle>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
            <Kv k="开始" v={beijingTime(r.started_at)} />
            <Kv k="结束" v={beijingTime(r.ended_at)} />
            <Kv k="截止" v={beijingTime(r.deadline)} />
          </dl>
        </div>
        <div className="flex flex-none flex-col border-t px-[18px] pt-3 pb-3.5">
          <DetailLink href={`#/workflows/${encodeURIComponent(r.workflow_id)}/runs/${encodeURIComponent(r.run_id)}`}>
            查看轮次详情
          </DetailLink>
        </div>
      </>
    );
  }
  const o = item.order;
  const isUnknown = item.kind === "unknown";
  return (
    <>
      <div className="flex-none border-b px-[18px] pt-4 pb-3.5">
        <div className="flex items-center gap-2">
          <Badge tone="warn">{isUnknown ? "结果未知" : "需补证据"}</Badge>
          <span className="text-2xs text-muted-foreground">计划 {shortId(o.plan_id, "P-")}</span>
        </div>
        <h2 className="mt-2 text-lg leading-snug font-semibold">原单 {shortId(o.order_id, "O-")}</h2>
        <p className="mt-0.5 text-2xs text-faint">
          {isUnknown ? "原单可能已发送，只按原身份查询核对，不会重发" : "已有成交但缺少成交明细，需补录证据后才能入账"}
        </p>
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-[18px] py-3">
        <SectionTitle tag="只读">原单状态</SectionTitle>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
          <Kv k="发送" v={SEND_STATE[o.send_state]} />
          <Kv k="券商编号" v={o.external_order_id ?? UNKNOWN} />
          <Kv k="已成交" v={`${shares(o.filled_shares)} 股`} />
          <Kv k="成交金额" v={`${yuan(o.filled_amount)} 元`} />
          <Kv k="计算费用" v={`${yuan(o.calculated_fee)} 元`} />
        </dl>
      </div>
      <div className="flex flex-none flex-col gap-2 border-t px-[18px] pt-3 pb-3.5">
        {query.error && (
          <p role="alert" className="rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg">
            {query.error.problem.message}
          </p>
        )}
        {isUnknown && (
          <Button variant="primary" size="lg" disabled={query.pending} onClick={() => query.run(o.order_id)}>
            {query.pending ? "查询中…" : "按原身份查询"}
          </Button>
        )}
        <DetailLink href={`#/execution/orders/${encodeURIComponent(o.order_id)}`}>
          {isUnknown ? "在执行与核对中查看原单" : "到执行与核对补录证据"}
        </DetailLink>
      </div>
    </>
  );
}

function DetailLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a
      href={href}
      className="flex h-9 items-center justify-center gap-1 rounded-md border bg-secondary text-[12.5px] font-medium text-body hover:bg-accent"
    >
      {children}
      <ChevronRight className="size-3.5" />
    </a>
  );
}

/** 无待办时的右栏：列出影响下单的服务条件，受限项带脱敏原因。 */
function Readiness({ status }: { status: ServiceStatus[] | undefined }) {
  const blocked = (status ?? []).filter((s) => s.state !== "available" && s.state !== "open" && s.state !== "idle");
  return (
    <div className="flex flex-1 flex-col">
      <div className="flex-none border-b px-[18px] pt-4 pb-3.5">
        <Badge tone={blocked.length ? "warn" : "ok"} dot>
          {blocked.length ? `${blocked.length} 项条件受限` : "运行条件正常"}
        </Badge>
        <h2 className="mt-2 text-lg font-semibold">运行条件</h2>
        <p className="mt-0.5 text-2xs text-faint">现在没有待处理事项。受限服务会阻止计划生成或提交。</p>
      </div>
      <ul className="min-h-0 flex-1 overflow-auto px-[18px]">
        {(status ?? []).map((s) => {
          const [label, tone] = SERVICE_STATE[s.state];
          return (
            <li key={s.service} className="flex items-start gap-3 border-b border-border-soft py-2.5 last:border-b-0">
              <span className="w-14 flex-none pt-0.5 text-xs font-medium text-body">{SERVICE[s.service]}</span>
              <span className="min-w-0 flex-1 text-2xs text-faint">
                {s.reason ?? (s.checked_at ? `检查于 ${beijingTime(s.checked_at)}` : "尚未检查")}
              </span>
              <Badge tone={tone} className="flex-none">
                {label}
              </Badge>
            </li>
          );
        })}
        {!status && <li className="py-6 text-center text-2xs text-faint">读取服务状态…</li>}
      </ul>
      {!!blocked.length && (
        <div className="flex-none border-t px-[18px] pt-3 pb-3.5">
          <a
            href="#/system"
            className="flex h-9 items-center justify-center rounded-md border bg-secondary text-[12.5px] font-medium text-body hover:bg-accent"
          >
            到系统设置补全配置
          </a>
        </div>
      )}
    </div>
  );
}

function SectionTitle({ children, tag }: { children: ReactNode; tag?: string }) {
  return (
    <div className="mb-2 flex items-center justify-between">
      <span className="text-xs font-semibold text-body">{children}</span>
      {tag && <span className="rounded border px-1.5 text-2xs text-faint">{tag}</span>}
    </div>
  );
}

function Stat({ label, value, unit, small }: { label: string; value: string; unit?: string; small?: boolean }) {
  return (
    <div className="min-w-0">
      <span className="block text-2xs text-faint">{label}</span>
      <b className={cn("block truncate font-semibold", small ? "text-xs" : "text-[15px]")}>
        {value}
        {unit && <em className="ml-0.5 text-2xs font-normal text-faint not-italic">{unit}</em>}
      </b>
    </div>
  );
}

function Kv({ k, v }: { k: string; v: string }) {
  return (
    <div className="flex min-w-0 items-baseline justify-between gap-2">
      <dt className="text-2xs whitespace-nowrap text-faint">{k}</dt>
      <dd className="truncate text-xs font-semibold text-body">{v}</dd>
    </div>
  );
}

function Chain({ k, v, extra, current }: { k: string; v: string; extra?: string; current?: boolean }) {
  return (
    <li className="relative flex min-h-6 items-baseline gap-2 pl-3.5 after:absolute after:top-3.5 after:-bottom-px after:left-[4.5px] after:w-px after:bg-border-soft last:after:hidden">
      <i
        aria-hidden
        className={cn(
          "absolute top-[7px] left-0.5 size-[5px] rounded-full border border-input bg-slot",
          current && "border-info bg-primary shadow-[0_0_0_3px_rgb(59_130_246/.14)]",
        )}
      />
      <span className="w-11 flex-none text-2xs text-faint">{k}</span>
      <span className="min-w-0 truncate font-semibold">
        {v}
        {extra && <span className="ml-1.5 font-normal text-warn-fg">{extra}</span>}
      </span>
    </li>
  );
}
