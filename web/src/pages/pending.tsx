/**
 * 待处理首屏：回答“现在要我做什么”。
 * 待处理队列汇总待确认计划、等待账户证据的计划、结果未知原单、需补证据原单和失败或超时轮次；
 * 最近失效计划不再需要操作，单独列出供查阅。
 * 页面采用视口锁定双栏布局：左栏独立滚动、右栏全高固定，用户可确认待确认计划，
 * 也可经非阻塞 ConfirmDialog 二次确认后取消尚未发送的计划。
 */
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Clock,
  Copy,
  FileSearch,
  Filter,
  Layers,
  Lock,
  RefreshCw,
  Search,
  ShieldAlert,
  X,
  XCircle,
} from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";

import { api, type Order, type Plan, type Run, type ServiceStatus, type Unit, type Workflow } from "@/api/workbench";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useCommand } from "@/hooks/use-command";
import { useNow } from "@/hooks/use-now";
import { usePoll } from "@/hooks/use-poll";
import { UNKNOWN, beijingDateTime, beijingTime, decimal, secondsLeft, shares, shortId, yuan } from "@/lib/format";
import { RUN_STATUS, SEND_STATE, SERVICE, SERVICE_STATE, SIDE, pricingText, sessionsText, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

type PlanMode = "pending" | "authorized" | "invalid" | "submitted";
type QueueFilter = "all" | "pending" | "authorized" | "unknown" | "evidence" | "run";

type Item =
  | { kind: PlanMode; id: string; plan: Plan }
  | { kind: "unknown" | "evidence"; id: string; order: Order }
  | { kind: "run"; id: string; run: Run };

type OtherItem = Exclude<Item, { plan: Plan }>;
type PlanItem = Extract<Item, { plan: Plan }>;

const LIMIT = 200;
const INVALID_LIMIT = 6;
/** 待确认计划剩余时间低于该阈值（秒）时切为紧急高亮，提醒盘中立即决策。 */
const URGENT_SECONDS = 20;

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

const TONE_DOT: Record<Tone, string> = {
  live: "bg-info",
  ok: "bg-ok",
  warn: "bg-warn",
  fail: "bg-destructive",
  mute: "bg-faint",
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

function isServiceBlocked(s: ServiceStatus): boolean {
  return s.state !== "available" && s.state !== "open" && s.state !== "idle";
}

async function copyText(label: string, text: string) {
  try {
    await navigator.clipboard?.writeText(text);
    toast.info(`已复制${label}`, text);
  } catch {
    toast.warn(`无法复制${label}`);
  }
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
  const [filter, setFilter] = useState<QueueFilter>("all");
  const [search, setSearch] = useState("");
  const [expiredOpen, setExpiredOpen] = useState(false);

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

  const counts = {
    pending: items.filter((i) => i.kind === "pending").length,
    authorized: items.filter((i) => i.kind === "authorized").length,
    unknown: items.filter((i) => i.kind === "unknown").length,
    evidence: items.filter((i) => i.kind === "evidence").length,
    run: items.filter((i) => i.kind === "run").length,
  };

  const keyword = search.trim().toLowerCase();
  const filteredItems = items.filter((item) => {
    if (filter !== "all" && item.kind !== filter) return false;
    if (!keyword) return true;
    if ("plan" in item) {
      const p = item.plan;
      const hay = `${p.plan_id} ${shortId(p.plan_id, "P-")} ${p.position.security.market}${p.position.security.code} ${unitName(p.position.unit_id)} ${SIDE[p.side]}`.toLowerCase();
      return hay.includes(keyword);
    }
    if (item.kind === "run") {
      const hay = `${item.run.run_id} ${shortId(item.run.run_id, "R-")} ${wfName(item.run.workflow_id)}`.toLowerCase();
      return hay.includes(keyword);
    }
    const o = item.order;
    const hay = `${o.order_id} ${shortId(o.order_id, "O-")} ${o.plan_id} ${shortId(o.plan_id, "P-")} ${o.external_order_id ?? ""}`.toLowerCase();
    return hay.includes(keyword);
  });

  const fallback = selection?.plan ? (liveSelected ?? selection.plan) : undefined;
  const current =
    [...items, ...closed].find((i) => i.id === selection?.id) ??
    (fallback ? { kind: planMode(fallback, now), id: fallback.plan_id, plan: fallback } : undefined) ??
    (planId && selection?.id === planId ? undefined : (filteredItems[0] ?? items[0]));
  // 查阅队列之外的计划时提供关闭入口，回到队列首项或运行条件。
  const browsing = !!current && !items.some((i) => i.id === current.id);
  const readErrors = Object.values(d).filter((p) => p.error).length;
  const refreshed = d.plans.data?.refreshed_at;
  const nearest = plans[0] ? secondsLeft(plans[0].deadline, now) : undefined;
  const nearestUrgent = nearest !== undefined && nearest > 0 && nearest <= URGENT_SECONDS;
  // 已归档单元不再参与交易，单元资金卡片只统计和展示仍在使用的单元。
  const activeUnits = (d.units.data?.items ?? []).filter((u) => !u.archived);
  const blockedServices = (d.status.data ?? []).filter(isServiceBlocked);
  const queueInitialLoading = d.plans.loading && !d.plans.data && !items.length && !readErrors;

  const refreshAll = () => {
    for (const poll of Object.values(d)) poll.refresh();
    tracked.refresh();
  };

  const toggleKpiFilter = (target: QueueFilter) => {
    setFilter((prev) => (prev === target ? "all" : target));
    setSelection(undefined);
  };

  const filterTabs: { id: QueueFilter; label: string; count: number; show: boolean }[] = [
    { id: "all", label: "全部", count: items.length, show: true },
    { id: "pending", label: "待确认", count: counts.pending, show: true },
    { id: "authorized", label: "等待证据", count: counts.authorized, show: counts.authorized > 0 || filter === "authorized" },
    { id: "unknown", label: "结果未知", count: counts.unknown, show: true },
    { id: "evidence", label: "需补证据", count: counts.evidence, show: true },
    { id: "run", label: "失败轮次", count: counts.run, show: true },
  ];

  const isFiltered = filter !== "all" || keyword !== "";

  return (
    <div className="flex h-full min-h-[600px] gap-5 overflow-hidden px-6 py-5">
      <section className="flex min-h-0 min-w-0 flex-1 flex-col gap-4 overflow-y-auto">
        {readErrors > 0 && (
          <Banner
            tone="warn"
            variant="inline"
            role="alert"
            action={
              <Button size="sm" variant="secondary" onClick={refreshAll}>
                <RefreshCw />
                重试读取
              </Button>
            }
          >
            {readErrors} 项读取失败，当前显示上次成功数据；请勿将空白列表视为无待处理事项。
          </Banner>
        )}

        {blockedServices.length > 0 && items.length > 0 && (
          <Banner
            tone="warn"
            variant="inline"
            action={
              <div className="flex items-center gap-1.5">
                <ServiceStatusPopover status={d.status.data ?? []} />
                <a
                  href="#/system"
                  className="inline-flex h-7 items-center gap-1 rounded-md border border-warn/30 bg-card px-2.5 text-2xs font-medium text-body hover:bg-accent"
                >
                  系统设置
                  <ArrowUpRight className="size-3" />
                </a>
              </div>
            }
          >
            <span>
              <b className="font-semibold">{blockedServices.length} 项运行条件受限</b>（
              {blockedServices.map((s) => SERVICE[s.service]).join("、")}），可能影响计划提交或核对。
            </span>
          </Banner>
        )}

        <div className="grid flex-none grid-cols-4 gap-3">
          <Kpi
            label="待确认"
            value={d.plans.data?.total}
            loading={d.plans.loading && !d.plans.data}
            icon={Clock}
            tone={nearestUrgent ? "fail" : "warn"}
            activeFilter={filter === "pending"}
            onClick={() => toggleKpiFilter("pending")}
          >
            {nearest !== undefined ? (
              <>
                最早{" "}
                <b className={cn("font-mono font-semibold", nearestUrgent ? "text-fail-fg" : "text-warn-fg")}>
                  {countdown(nearest)}
                </b>
                后到期
              </>
            ) : (
              "暂无待确认计划"
            )}
          </Kpi>
          <Kpi
            label="结果未知"
            value={d.tracking.data ? unknown.length : undefined}
            loading={d.tracking.loading && !d.tracking.data}
            icon={AlertTriangle}
            tone="warn"
            activeFilter={filter === "unknown"}
            onClick={() => toggleKpiFilter("unknown")}
          >
            {unknown.length ? "原单可能已发送，不重发" : "无需按原身份核对的原单"}
          </Kpi>
          <Kpi
            label="需补证据"
            value={d.evidence.data?.total}
            loading={d.evidence.loading && !d.evidence.data}
            icon={FileSearch}
            tone="live"
            activeFilter={filter === "evidence"}
            onClick={() => toggleKpiFilter("evidence")}
          >
            {evidence[0]
              ? `已成交 ${shares(evidence[0].filled_shares)} 股，缺明细`
              : "成交证据齐全"}
          </Kpi>
          <Kpi
            label="今日失败轮次"
            value={d.failed.data && d.timedOut.data ? runs.length : undefined}
            loading={(d.failed.loading && !d.failed.data) || (d.timedOut.loading && !d.timedOut.data)}
            icon={XCircle}
            tone="fail"
            activeFilter={filter === "run"}
            onClick={() => toggleKpiFilter("run")}
          >
            {runs[0] ? `${wfName(runs[0].workflow_id)} ${RUN_STATUS[runs[0].status][0]}` : "今日轮次均未失败"}
          </Kpi>
        </div>

        <Card className={cn("flex flex-col overflow-hidden", items.length || isFiltered ? "min-h-[280px] flex-1" : "flex-none")}>
          <CardHeader
            title={
              <>
                待处理队列
                <Count value={items.length} tone={counts.pending > 0 ? "warn" : undefined} />
                {isFiltered && (
                  <span className="text-2xs font-normal text-info">已筛选 {filteredItems.length} 项</span>
                )}
              </>
            }
            hint="需要人工跟进的计划、原单与轮次 · 待确认计划按截止时间升序"
            aside={
              <div className="flex items-center gap-2">
                {readErrors ? (
                  <span className="text-warn-fg">{readErrors} 项读取失败，显示上次数据</span>
                ) : (
                  <Tip content={refreshed ? `上次同步时间：${beijingDateTime(refreshed)}` : "等待首次同步"}>
                    <span className="cursor-default">读取于 {beijingTime(refreshed)}</span>
                  </Tip>
                )}
                <Tip content="立即刷新待处理队列">
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label="刷新队列"
                    onClick={refreshAll}
                    className="size-7 px-0"
                  >
                    <RefreshCw className="size-3.5" />
                  </Button>
                </Tip>
              </div>
            }
          />

          {(items.length > 0 || isFiltered) && (
            <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b bg-inset/60 px-4 py-2">
              <div role="tablist" aria-label="队列分类筛选" className="flex flex-wrap items-center gap-1">
                {filterTabs
                  .filter((tab) => tab.show)
                  .map((tab) => {
                    const active = filter === tab.id;
                    return (
                      <button
                        key={tab.id}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        onClick={() => {
                          setFilter(tab.id);
                          setSelection(undefined);
                        }}
                        className={cn(
                          "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 text-2xs font-medium transition-colors",
                          active
                            ? "border-primary/35 bg-primary/12 text-info"
                            : "border-transparent bg-transparent text-muted-foreground hover:bg-overlay/[.04] hover:text-foreground",
                        )}
                      >
                        <span>{tab.label}</span>
                        <span
                          className={cn(
                            "font-mono text-[10.5px]",
                            active ? "text-info" : tab.count > 0 ? "text-body" : "text-faint",
                          )}
                        >
                          {tab.count}
                        </span>
                      </button>
                    );
                  })}
              </div>
              {(items.length > 4 || keyword !== "") && (
                <div className="relative w-52">
                  <Search
                    aria-hidden
                    className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                  />
                  <Input
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="搜索代码、单元、工作流或编号"
                    aria-label="搜索待处理事项"
                    className="h-7 bg-card pr-7 pl-8 text-2xs"
                  />
                  {search && (
                    <button
                      type="button"
                      aria-label="清空搜索"
                      onClick={() => setSearch("")}
                      className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
                    >
                      <X className="size-3" />
                    </button>
                  )}
                </div>
              )}
            </div>
          )}

          <div className="min-h-0 flex-1 overflow-auto">
            {queueInitialLoading ? (
              <QueueSkeleton />
            ) : filteredItems.length > 0 ? (
              <table className="w-full table-fixed border-collapse text-xs">
                <colgroup>
                  <col className="w-[82px]" />
                  <col className="w-[116px]" />
                  <col className="w-[148px]" />
                  <col />
                  <col className="w-[82px]" />
                  <col className="w-[96px]" />
                </colgroup>
                <thead className="sticky top-0 z-10 bg-card/95 backdrop-blur-[2px]">
                  <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:border-b [&>th]:bg-overlay/[.018] [&>th]:px-2.5 [&>th]:font-medium">
                    <th>编号</th>
                    <th>类型</th>
                    <th>对象</th>
                    <th>内容</th>
                    <th>截止</th>
                    <th>剩余</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredItems.map((item) => (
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
              </table>
            ) : items.length > 0 ? (
              <EmptyState
                compact
                icon={Filter}
                title="当前筛选条件下没有待处理事项"
                description="切换分类标签或清空搜索关键字，即可查看全部待跟进事项"
                action={
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setFilter("all");
                      setSearch("");
                    }}
                  >
                    显示全部（{items.length}）
                  </Button>
                }
              />
            ) : readErrors > 0 ? (
              <EmptyState
                compact
                tone="warn"
                icon={AlertTriangle}
                title="读取失败，暂时无法确认是否有待处理事项"
                description="请确认本机服务运行正常后重新读取队列数据"
                action={
                  <Button size="sm" variant="secondary" onClick={refreshAll}>
                    <RefreshCw />
                    重新读取
                  </Button>
                }
              />
            ) : (
              <EmptyState
                compact
                tone="ok"
                icon={Check}
                title="现在没有需要处理的事项"
                description="新的待确认计划、结果未知原单或失败轮次会出现在这里"
                action={
                  <div className="flex items-center gap-2">
                    <a
                      href="#/workflows"
                      className="inline-flex h-7 items-center gap-1 rounded-md border bg-secondary px-2.5 text-2xs font-medium text-body hover:bg-accent"
                    >
                      前往工作流
                      <ChevronRight className="size-3" />
                    </a>
                    <a
                      href="#/execution"
                      className="inline-flex h-7 items-center gap-1 rounded-md border bg-transparent px-2.5 text-2xs font-medium text-muted-foreground hover:border-input hover:text-foreground"
                    >
                      执行与核对
                    </a>
                  </div>
                }
              />
            )}
          </div>

          {!!items.length && (
            <footer className="flex h-10 flex-none items-center justify-between border-t bg-inset/40 px-4 text-2xs text-faint">
              <span>
                {isFiltered ? (
                  <>
                    显示 <b className="font-medium text-body">{filteredItems.length}</b> / {items.length} 项
                  </>
                ) : (
                  <>共 {items.length} 项</>
                )}{" "}
                · <b className="font-medium text-muted-foreground">{plans.length} 项待确认</b>
                {waiting.length > 0 && ` · ${waiting.length} 项等待账户证据`}
                ，仅待确认计划可在右侧详情提交
              </span>
              <span className="inline-flex items-center gap-1">
                <Lock aria-hidden className="size-3 text-info" />
                计划内容只读 · 确认不可改价改量
              </span>
            </footer>
          )}
        </Card>

        <Card aria-label="最近失效计划" className="flex flex-none flex-col overflow-hidden">
          <CardHeader
            className={cn(!expiredOpen && "border-b-0")}
            title={
              <>
                最近失效计划
                <Count value={closed.length} />
              </>
            }
            hint="已过期、已取消或因故失效，无需处理，仅供查阅"
            aside={
              <div className="flex items-center gap-2">
                <span>读取于 {beijingTime(d.expired.data?.refreshed_at)}</span>
                <Tip content={expiredOpen ? "收起失效计划列表" : "展开查看最近失效计划"}>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={expiredOpen ? "收起失效计划" : "展开失效计划"}
                    aria-expanded={expiredOpen}
                    onClick={() => setExpiredOpen((open) => !open)}
                    className="h-6 gap-1 px-2"
                  >
                    <span>{expiredOpen ? "收起" : "展开"}</span>
                    {expiredOpen ? <ChevronUp className="size-3.5" /> : <ChevronDown className="size-3.5" />}
                  </Button>
                </Tip>
              </div>
            }
          />
          {expiredOpen &&
            (d.expired.loading && !d.expired.data ? (
              <div className="flex flex-col gap-2 px-4 py-3">
                <Skeleton className="h-7 w-full" />
                <Skeleton className="h-7 w-full" />
              </div>
            ) : closed.length ? (
              <table className="w-full table-fixed border-collapse text-xs">
                <colgroup>
                  <col className="w-[82px]" />
                  <col className="w-[148px]" />
                  <col className="w-[34%]" />
                  <col />
                  <col className="w-[152px]" />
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
              <EmptyState compact title="近期没有失效计划" description="已过期或手动取消的固定计划会留档于此" className="py-5" />
            ))}
        </Card>

        <div className="grid flex-none grid-cols-[1.55fr_1fr] gap-4">
          <Card className="flex flex-col overflow-hidden">
            <CardHeader
              title="最近轮次"
              aside={
                <div className="flex items-center gap-2.5">
                  <span>读取于 {beijingTime(d.recent.data?.refreshed_at)}</span>
                  <a href="#/workflows" className="text-info hover:underline">
                    全部工作流
                  </a>
                </div>
              }
            />
            <div className="py-1">
              {d.recent.loading && !d.recent.data ? (
                <div className="flex flex-col gap-2 px-4 py-2.5">
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-full" />
                  <Skeleton className="h-8 w-full" />
                </div>
              ) : (d.recent.data?.items ?? []).length > 0 ? (
                (d.recent.data?.items ?? []).slice(0, 4).map((r) => {
                  const [label, tone] = RUN_STATUS[r.status];
                  return (
                    <a
                      key={r.run_id}
                      href={`#/workflows/${encodeURIComponent(r.workflow_id)}/runs/${encodeURIComponent(r.run_id)}`}
                      aria-label={`查看 ${wfName(r.workflow_id)} 轮次 ${shortId(r.run_id, "#")} 详情`}
                      className="group flex h-11 items-center gap-2.5 border-t border-border-soft px-4 transition-colors first:border-t-0 hover:bg-overlay/[.025]"
                    >
                      <i aria-hidden className={cn("size-1.5 flex-none rounded-full", TONE_DOT[tone])} />
                      <span className="w-28 flex-none truncate text-xs font-medium text-body">{wfName(r.workflow_id)}</span>
                      <span className="w-14 flex-none font-mono text-2xs text-muted-foreground">{shortId(r.run_id, "#")}</span>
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
                })
              ) : (
                <EmptyState
                  compact
                  icon={Activity}
                  title="暂无轮次"
                  description="触发工作流后，最近运行记录会展示在这里"
                  action={
                    <a href="#/workflows" className="text-2xs font-medium text-info hover:underline">
                      前往工作流
                    </a>
                  }
                  className="py-5"
                />
              )}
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
              {d.units.loading && !d.units.data ? (
                <div className="flex flex-col gap-3">
                  <Skeleton className="h-14 w-full" />
                  <Skeleton className="h-14 w-full" />
                </div>
              ) : activeUnits.length > 0 ? (
                <>
                  {activeUnits.slice(0, 3).map((u) => (
                    <UnitLine key={u.unit_id} unit={u} />
                  ))}
                  {activeUnits.length > 3 && (
                    <a href="#/units" className="text-center text-2xs font-medium text-info hover:underline">
                      另有 {activeUnits.length - 3} 个单元，查看全部
                    </a>
                  )}
                </>
              ) : (
                <EmptyState
                  compact
                  icon={Layers}
                  title="尚无交易单元"
                  description="创建交易单元并分配资金后即可参与计划生成"
                  action={
                    <a href="#/units" className="text-2xs font-medium text-info hover:underline">
                      创建单元
                    </a>
                  }
                  className="py-4"
                />
              )}
            </div>
          </Card>
        </div>
      </section>

      <aside className="flex h-full w-[400px] flex-none flex-col overflow-hidden rounded-xl border bg-card">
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
              if (result) {
                setSelection((selected) => (selected?.id === result.plan_id ? { id: result.plan_id, plan: result } : selected));
              }
              d.plans.refresh();
              d.waiting.refresh();
              d.expired.refresh();
              d.tracking.refresh();
              tracked.refresh();
            }}
          />
        ) : current ? (
          <OtherDetail
            key={current.id}
            item={current}
            wfName={wfName}
            onDone={() => {
              d.tracking.refresh();
              d.evidence.refresh();
            }}
          />
        ) : planId && selection?.id === planId ? (
          tracked.error ? (
            <div className="flex flex-1 flex-col justify-center p-4">
              <EmptyState
                compact
                tone="warn"
                icon={AlertTriangle}
                title="无法读取指定计划"
                description={tracked.error.problem.message}
                action={
                  <Button size="sm" variant="secondary" onClick={() => setSelection(undefined)}>
                    回到待处理队列
                  </Button>
                }
              />
            </div>
          ) : (
            <PlanDetailSkeleton />
          )
        ) : (
          <Readiness status={d.status.data} onRefreshed={() => d.status.refresh()} />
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

function Count({ value, tone }: { value: number; tone?: "warn" }) {
  return (
    <span
      className={cn(
        "inline-grid h-[18px] min-w-[20px] place-items-center rounded-[5px] border px-1.5 font-mono text-2xs font-semibold",
        tone === "warn" && value > 0
          ? "border-warn/25 bg-warn/10 text-warn-fg"
          : "bg-overlay/5 text-muted-foreground",
      )}
    >
      {value}
    </span>
  );
}

function SidePill({ side, muted }: { side: Plan["side"]; muted?: boolean }) {
  return (
    <span
      className={cn(
        "inline-flex h-[18px] items-center rounded border px-1.5 text-2xs font-semibold",
        side === "buy"
          ? "border-buy/25 bg-buy/10 text-buy"
          : "border-sell/25 bg-sell/10 text-sell",
        muted && "opacity-70",
      )}
    >
      {SIDE[side]}
    </span>
  );
}

/** 队列首次加载骨架屏，保持与表格一致的节奏感。 */
function QueueSkeleton() {
  return (
    <div className="flex flex-col divide-y divide-border-soft px-4 py-2">
      {Array.from({ length: 4 }, (_, i) => (
        <div key={i} className="flex h-14 items-center gap-3">
          <Skeleton className="h-4 w-14 flex-none" />
          <Skeleton className="h-5 w-20 flex-none rounded-[5px]" />
          <Skeleton className="h-4 w-24 flex-none" />
          <div className="flex min-w-0 flex-1 flex-col gap-1.5">
            <Skeleton className="h-3.5 w-48" />
            <Skeleton className="h-3 w-32" />
          </div>
          <Skeleton className="h-5 w-16 flex-none rounded-[5px]" />
        </div>
      ))}
    </div>
  );
}

/** 深链计划加载中骨架屏。 */
function PlanDetailSkeleton() {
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

/** 有待办且存在服务受限时提供的快速浮层预览，无需离开待处理页即可核对服务原因。 */
function ServiceStatusPopover({ status }: { status: ServiceStatus[] }) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button size="sm" variant="secondary">
          <ShieldAlert className="size-3.5 text-warn-fg" />
          服务详情
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 p-3">
        <div className="mb-2 flex items-center justify-between">
          <span className="text-xs font-semibold text-foreground">运行条件状态</span>
          <a href="#/system" className="text-2xs text-info hover:underline">
            前往系统设置
          </a>
        </div>
        <ul className="divide-y divide-border-soft">
          {status.map((s) => {
            const [label, tone] = SERVICE_STATE[s.state];
            return (
              <li key={s.service} className="flex items-start gap-2.5 py-2 first:pt-0 last:pb-0">
                <i aria-hidden className={cn("mt-1.5 size-1.5 flex-none rounded-full", TONE_DOT[tone])} />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-body">{SERVICE[s.service]}</span>
                    <Badge tone={tone}>{label}</Badge>
                  </div>
                  <p className="mt-0.5 text-2xs leading-snug text-faint">
                    {s.reason ?? (s.checked_at ? `检查于 ${beijingTime(s.checked_at)}` : "尚未检查")}
                  </p>
                </div>
              </li>
            );
          })}
        </ul>
      </PopoverContent>
    </Popover>
  );
}

/** 失效计划只读行：弱化配色，不显示倒计时，完整原因通过 Tip 查看。 */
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
  const note = planNote(p, "invalid", now);
  return (
    <tr
      onClick={onSelect}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onSelect())}
      tabIndex={0}
      aria-selected={selected}
      className={cn(
        "cursor-pointer text-muted-foreground outline-none transition-colors hover:bg-overlay/[.025] focus-visible:bg-overlay/[.04] [&>td]:h-10 [&>td]:border-b [&>td]:border-border-soft [&>td]:px-2.5 [&:last-child>td]:border-b-0",
        selected && "[&>td]:bg-primary/[.07] [&>td:first-child]:shadow-[inset_3px_0_0_var(--primary)]",
      )}
    >
      <td>
        <Tip content={`完整计划编号：${p.plan_id}`}>
          <span className="font-mono text-[11.5px] font-semibold tracking-wide text-muted-foreground">
            {shortId(p.plan_id, "P-")}
          </span>
        </Tip>
      </td>
      <td className="truncate">{unitName(p.position.unit_id)}</td>
      <td className="truncate">
        <span className="inline-flex items-center gap-1.5">
          <SidePill side={p.side} muted />
          <span className="font-mono text-body">
            {p.position.security.market}
            {p.position.security.code}
          </span>
          <span className="text-muted-foreground">· {shares(p.shares)} 股</span>
        </span>
      </td>
      <td className="truncate text-2xs text-faint">
        <Tip content={note}>
          <span className="block truncate">{note}</span>
        </Tip>
      </td>
      <td className="text-right font-mono text-2xs whitespace-nowrap text-faint tabular-nums">
        截止 {deadlineText(p.deadline, now)}
      </td>
    </tr>
  );
}

function Kpi({
  label,
  value,
  loading,
  icon: Icon,
  tone,
  activeFilter,
  onClick,
  children,
}: {
  label: string;
  value: number | undefined;
  loading?: boolean;
  icon: typeof Clock;
  tone: Tone;
  activeFilter?: boolean;
  onClick?: () => void;
  children: ReactNode;
}) {
  // 为 0 时不上状态色，避免空队列看起来像告警。
  const active = typeof value === "number" && value > 0;
  return (
    <button
      type="button"
      aria-pressed={activeFilter}
      onClick={onClick}
      className={cn(
        "group relative flex h-[104px] min-w-0 flex-col overflow-hidden rounded-lg border bg-card px-3.5 py-3 text-left transition-colors hover:border-input hover:bg-overlay/[.015]",
        activeFilter && "border-primary/50 bg-primary/[.03] ring-1 ring-primary/30",
      )}
    >
      {active && (
        <i
          aria-hidden
          className={cn(
            "absolute inset-y-0 left-0 w-[3px]",
            tone === "warn" && "bg-warn",
            tone === "fail" && "bg-destructive",
            tone === "live" && "bg-info",
            tone === "ok" && "bg-ok",
          )}
        />
      )}
      <div className="flex w-full items-center justify-between gap-2">
        <span className="flex items-center gap-1.5 text-2xs font-medium text-muted-foreground">
          {label}
          {activeFilter && (
            <span className="rounded bg-primary/12 px-1 py-px text-[10px] font-semibold text-info">筛选中</span>
          )}
        </span>
        <span
          className={cn(
            "grid size-6 place-items-center rounded-md border transition-colors",
            active && tone === "warn" && "border-warn/25 bg-warn/10 text-warn-fg",
            active && tone === "fail" && "border-destructive/30 bg-destructive/12 text-fail-fg",
            active && tone === "live" && "border-primary/25 bg-primary/10 text-info",
            (!active || tone === "mute") && "bg-overlay/[.03] text-muted-foreground",
          )}
        >
          <Icon className="size-3.5" />
        </span>
      </div>
      {loading ? (
        <Skeleton className="mt-1.5 h-7 w-14" />
      ) : (
        <div className="mt-0.5 font-mono text-[25px] leading-tight font-semibold text-foreground">
          {typeof value === "number" ? value : "—"}
          <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">项</em>
        </div>
      )}
      {loading ? (
        <Skeleton className="mt-auto h-3 w-28" />
      ) : (
        <div className="mt-auto w-full truncate text-2xs text-faint">{children}</div>
      )}
    </button>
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
  let urgent = false;
  if ("plan" in item) {
    const p = item.plan;
    const left = secondsLeft(p.deadline, now);
    urgent = item.kind === "pending" && left > 0 && left <= URGENT_SECONDS;
    const [label, tone, dot] = planBadge(p, item.kind, now);
    cells = (
      <>
        <td>
          <Tip content={`完整计划编号：${p.plan_id}`}>
            <span>
              <Id>{shortId(p.plan_id, "P-")}</Id>
            </span>
          </Tip>
        </td>
        <td>
          <Badge tone={tone} dot={dot}>
            {label}
          </Badge>
        </td>
        <td className="truncate text-body">{unitName(p.position.unit_id)}</td>
        <td className="truncate">
          <span className="inline-flex items-center gap-1.5">
            <SidePill side={p.side} />
            <span className="font-mono font-semibold text-foreground">
              {p.position.security.market}
              {p.position.security.code}
            </span>
            <span className="text-body">· {shares(p.shares)} 股</span>
          </span>
          <span className="mt-0.5 block truncate text-2xs text-muted-foreground">
            {item.kind === "pending" ? (
              <>
                限价 <span className="font-mono text-body">{decimal(p.limit_price)}</span>{" "}
                <span className="text-faint">·</span> 预估费用{" "}
                <span className="font-mono text-body">{yuan(p.estimated_fee)}</span> 元
              </>
            ) : (
              planNote(p, item.kind, now)
            )}
          </span>
        </td>
        <td className="font-mono text-body">{beijingTime(p.deadline)}</td>
        <td>
          {item.kind === "invalid" || item.kind === "submitted" ? (
            <span className="text-2xs text-faint">{item.kind === "invalid" && left <= 0 ? "已到期" : "—"}</span>
          ) : (
            <span
              className={cn(
                "inline-flex h-[22px] items-center gap-1 rounded-[5px] border px-1.5 font-mono text-2xs font-semibold",
                urgent
                  ? "border-destructive/35 bg-destructive/12 text-fail-fg"
                  : left > 0
                    ? "border-warn/25 bg-warn/10 text-warn-fg"
                    : "bg-overlay/[.025] font-sans font-medium text-faint",
              )}
            >
              {left > 0 && <Clock aria-hidden className="size-3 flex-none" />}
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
        <td>
          <Tip content={`完整轮次编号：${r.run_id}`}>
            <span>
              <Id>{shortId(r.run_id, "R-")}</Id>
            </span>
          </Tip>
        </td>
        <td>
          <Badge tone="fail">轮次{label}</Badge>
        </td>
        <td className="truncate text-body">{wfName(r.workflow_id)}</td>
        <td className="truncate">
          <span className="font-medium text-foreground">
            {beijingTime(r.started_at)} 开始，{label}
          </span>
          <span className="mt-0.5 block truncate text-2xs text-muted-foreground">在轮次详情查看各节点原因</span>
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
        <td>
          <Tip content={`完整原单编号：${o.order_id}`}>
            <span>
              <Id>{shortId(o.order_id, "O-")}</Id>
            </span>
          </Tip>
        </td>
        <td>
          <Badge tone={isUnknown ? "warn" : "live"}>{isUnknown ? "结果未知" : "需补证据"}</Badge>
        </td>
        <td className="truncate text-body">
          原单 · <span className="font-mono text-muted-foreground">{shortId(o.plan_id, "P-")}</span>
        </td>
        <td className="truncate">
          <span className="font-medium text-foreground">
            {isUnknown ? `${SEND_STATE[o.send_state]}，不重发` : `已成交 ${shares(o.filled_shares)} 股，缺成交明细`}
          </span>
          <span className="mt-0.5 block truncate text-2xs text-muted-foreground">
            {isUnknown ? "需按原身份查询核对" : `成交金额 ${yuan(o.filled_amount)} 元`}
          </span>
        </td>
        <td className="text-2xs text-faint">{isUnknown ? "—" : "盘后"}</td>
        <td className="text-2xs text-faint">{isUnknown ? "待核对" : "待补录"}</td>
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
        "cursor-pointer outline-none transition-colors hover:bg-overlay/[.025] focus-visible:bg-overlay/[.04] [&>td]:h-14 [&>td]:border-b [&>td]:border-border-soft [&>td]:px-2.5 [&>td]:py-1",
        urgent && !selected && "[&>td]:bg-destructive/[.03] [&>td:first-child]:shadow-[inset_2px_0_0_var(--destructive)]",
        selected && "[&>td]:bg-primary/[.07] [&>td:first-child]:shadow-[inset_3px_0_0_var(--primary)]",
      )}
    >
      {cells}
    </tr>
  );
}

function Id({ children }: { children: ReactNode }) {
  return <span className="font-mono text-[11.5px] font-semibold tracking-wide text-body">{children}</span>;
}

function UnitLine({ unit }: { unit: Unit }) {
  const max = unit.config.max_holdings;
  const blockerText = unit.blockers.join("；");
  return (
    <div>
      <div className="flex items-baseline justify-between text-2xs">
        <span className="truncate font-medium text-body">{unit.config.name}</span>
        <span className="flex-none text-faint">
          名额{" "}
          <b className="font-mono font-semibold text-body">
            {unit.occupied_slots}/{max}
          </b>
        </span>
      </div>
      <div className="mt-1.5 flex items-center justify-between rounded-md bg-inset px-2.5 py-1.5 text-2xs text-faint">
        <span>
          现金 <b className="font-mono font-semibold text-foreground">{yuan(unit.cash)}</b> 元
        </span>
        <span>
          预占 <b className="font-mono font-semibold text-foreground">{yuan(unit.reserved_cash)}</b> 元
        </span>
      </div>
      <Tip content={`已占用 ${unit.occupied_slots} / 最多 ${max} 个持股名额`}>
        <div className="mt-1.5 grid gap-[3px]" style={{ gridTemplateColumns: `repeat(${Math.max(max, 1)}, 1fr)` }}>
          {Array.from({ length: max }, (_, i) => (
            <i key={i} className={cn("h-[5px] rounded-sm bg-slot", i < unit.occupied_slots && "bg-primary")} />
          ))}
        </div>
      </Tip>
      {!!unit.blockers.length && (
        <Tip content={blockerText}>
          <p className="mt-1.5 truncate rounded border border-warn/25 bg-warn/8 px-2 py-0.5 text-2xs text-warn-fg">
            {blockerText}
          </p>
        </Tip>
      )}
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
  const [cancelOpen, setCancelOpen] = useState(false);
  const submitted = planState === "submitted";
  const original = usePoll(
    async (signal) => (submitted ? (await api.orders({ plan_id: plan.plan_id, limit: 1 }, signal)).items[0] : undefined),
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

  const accentBar =
    mode === "invalid"
      ? "bg-border"
      : mode === "authorized" || mode === "submitted"
        ? "bg-info"
        : plan.side === "buy"
          ? "bg-buy"
          : "bg-sell";

  const securityCode = `${plan.position.security.market}${plan.position.security.code}`;

  return (
    <>
      <div aria-hidden className={cn("h-[3px] w-full flex-none", accentBar)} />
      <div className="flex-none border-b px-[18px] pt-3.5 pb-3.5">
        <div className="flex items-center gap-2">
          <Badge tone={tone} dot={dot}>
            {label}
          </Badge>
          <Tip content={`点击复制完整计划编号：${plan.plan_id}`}>
            <button
              type="button"
              onClick={() => void copyText("计划编号", plan.plan_id)}
              className="inline-flex items-center gap-1 rounded px-1 py-0.5 font-mono text-2xs text-muted-foreground transition-colors hover:bg-overlay/5 hover:text-foreground"
            >
              {shortId(plan.plan_id, "P-")}
              <Copy className="size-3 opacity-60" />
            </button>
          </Tip>
          <span
            className={cn(
              "ml-auto inline-flex items-baseline gap-1 rounded-md px-1.5 py-0.5 text-2xs",
              mode === "invalid" || mode === "submitted" || left <= 0
                ? "text-faint"
                : urgent
                  ? "border border-destructive/30 bg-destructive/10 text-fail-fg"
                  : "border border-warn/20 bg-warn/8 text-warn-fg",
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
                剩余 <b className="font-mono text-[12.5px] font-semibold">{countdown(left)}</b>
              </>
            )}
          </span>
          {onClose && (
            <Tip content="关闭详情，回到待处理队列">
              <button
                type="button"
                aria-label="关闭详情"
                onClick={onClose}
                className="-mr-1.5 grid size-6 place-items-center rounded-md text-faint hover:bg-overlay/5 hover:text-foreground"
              >
                <X className="size-3.5" />
              </button>
            </Tip>
          )}
        </div>
        <h2 className="mt-2.5 flex items-center gap-2 text-lg leading-snug font-semibold">
          <SidePill side={plan.side} muted={mode === "invalid"} />
          <span className="font-mono text-[17px] tracking-tight text-foreground">{securityCode}</span>
        </h2>
        <p className="mt-1 text-2xs text-faint">
          {batch.data ? wfName(batch.data.workflow_id) : "读取批次…"} · {unit?.config.name ?? UNKNOWN} · 截止{" "}
          <span className="font-mono">{deadlineText(plan.deadline, now)}</span>
        </p>
        <div className="mt-3 grid grid-cols-3 rounded-lg border bg-inset/70 px-3 py-2.5 [&>div+div]:border-l [&>div+div]:border-border-soft [&>div+div]:pl-3">
          <Stat label="限价" value={decimal(plan.limit_price)} unit="元/股" />
          <Stat label="数量" value={shares(plan.shares)} unit="股" />
          <Stat label="预估费用" value={yuan(plan.estimated_fee)} unit="元" />
        </div>
      </div>

      <Banner variant="strip" tone={actionable ? "info" : "mute"} icon={false} className="px-[18px] py-2">
        <span className="flex items-start gap-1.5">
          <Lock aria-hidden className={cn("mt-0.5 size-3 flex-none", actionable ? "text-info" : "text-faint")} />
          <span>
            {actionable
              ? "只读计划 · 确认后按原样提交，不可改价、改量或费用。"
              : "只读计划 · 当前状态不能确认或修改。"}
          </span>
        </span>
      </Banner>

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
            <Stat label="计划金额" value={yuan(available?.plan_amount)} loading={resourcesLoading} unit="元" small />
            <Stat
              label="剩余名额"
              value={available ? String(available.available_slots) : UNKNOWN}
              loading={resourcesLoading}
              small
            />
            {plan.side === "buy" ? (
              <>
                <Stat
                  label="账户可用现金"
                  value={yuan(available?.account_available_cash)}
                  loading={resourcesLoading}
                  unit="元"
                  small
                />
                <Stat
                  label="单元可用现金"
                  value={yuan(available?.unit_available_cash)}
                  loading={resourcesLoading}
                  unit="元"
                  small
                />
              </>
            ) : (
              <>
                <Stat
                  label="账户可卖数量"
                  value={shares(available?.account_sellable_shares)}
                  loading={resourcesLoading}
                  unit="股"
                  small
                />
                <Stat
                  label="单元可卖数量"
                  value={shares(available?.unit_sellable_shares)}
                  loading={resourcesLoading}
                  unit="股"
                  small
                />
              </>
            )}
          </div>
          <p className="mt-1.5 text-2xs leading-relaxed text-faint">
            计划金额未含费用。发送前核验并预占资源。账户采集于{" "}
            <span className="font-mono">{beijingDateTime(available?.account_observed_at)}</span>
          </p>
          {available?.account_evidence_expired && (
            <Banner tone="warn" variant="inline" className="mt-2">
              账户证据已过期，提交前需等待最新有效账户快照。
            </Banner>
          )}
          <ErrorBanner error={resources.error} className="mt-2" />
        </section>
        <section>
          <SectionTitle tag="只读">身份链</SectionTitle>
          <ol className="text-xs">
            <Chain
              k="工作流"
              v={batch.data ? wfName(batch.data.workflow_id) : "…"}
              href={batch.data ? `#/workflows/${encodeURIComponent(batch.data.workflow_id)}` : undefined}
              tip={batch.data?.workflow_id}
            />
            <Chain
              k="轮次"
              v={batch.data ? shortId(batch.data.run_id, "#") : "…"}
              href={
                batch.data
                  ? `#/workflows/${encodeURIComponent(batch.data.workflow_id)}/runs/${encodeURIComponent(batch.data.run_id)}`
                  : undefined
              }
              tip={batch.data?.run_id}
              mono
            />
            <Chain k="节点" v={plan.main_node_id} mono />
            <Chain k="批次" v={shortId(plan.batch_id, "B-")} tip={plan.batch_id} mono />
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
              extraHref={order ? `#/execution/orders/${encodeURIComponent(order.order_id)}` : undefined}
              mono
              current
            />
          </ol>
        </section>
      </div>

      <div className="flex flex-none flex-col gap-2 border-t bg-inset/35 px-[18px] pt-3 pb-3.5">
        {order ? (
          <Banner tone={order.send_state === "possibly_sent" ? "warn" : "ok"} variant="inline">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span>
                原单 <b className="font-mono font-semibold">{shortId(order.order_id, "O-")}</b> ·{" "}
                {SEND_STATE[order.send_state]}
              </span>
              <a
                href={`#/execution/orders/${encodeURIComponent(order.order_id)}`}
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
            <Button variant="primary" size="lg" disabled={confirm.pending || cancel.pending} onClick={submit}>
              <Check strokeWidth={2.4} />
              {confirm.pending ? "提交中…" : confirm.uncertain ? "按原身份重试" : "确认此计划"}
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
            disabled={confirm.pending || cancel.pending}
            onClick={() => {
              if (cancel.uncertain) {
                void executeCancel();
              } else {
                setCancelOpen(true);
              }
            }}
            className="hover:border-destructive/40 hover:bg-destructive/8 hover:text-fail-fg"
          >
            {cancel.pending ? "取消中…" : cancel.uncertain ? "按原身份重试取消" : "取消计划"}
          </Button>
        )}

        {actionable && (
          <p className="text-center text-2xs text-faint">
            超时未确认将自动失效 · 截止 <span className="font-mono">{beijingTime(plan.deadline)}</span>
          </p>
        )}
      </div>

      <ConfirmDialog
        open={cancelOpen && (cancel.pending || canCancel)}
        onOpenChange={setCancelOpen}
        tone="danger"
        title="取消固定计划"
        description="取消后此计划将永久失效，不会发送至交易终端，且不可恢复。"
        details={
          <dl className="grid grid-cols-[64px_1fr] gap-y-1">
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

/** 原单和轮次的右栏详情，版式与计划详情一致：顶色条、头部摘要、指引横幅、只读字段、底部操作。 */
function OtherDetail({
  item,
  wfName,
  onDone,
}: {
  item: OtherItem;
  wfName: (id: string) => string;
  onDone: () => void;
}) {
  const query = useCommand(api.queryOrder);
  const [queried, setQueried] = useState<Order>();

  if (item.kind === "run") {
    const r = item.run;
    return (
      <>
        <div aria-hidden className="h-[3px] w-full flex-none bg-destructive" />
        <div className="flex-none border-b px-[18px] pt-3.5 pb-3.5">
          <div className="flex items-center gap-2">
            <Badge tone="fail">轮次{RUN_STATUS[r.status][0]}</Badge>
            <Tip content={`点击复制完整轮次编号：${r.run_id}`}>
              <button
                type="button"
                onClick={() => void copyText("轮次编号", r.run_id)}
                className="inline-flex items-center gap-1 rounded px-1 py-0.5 font-mono text-2xs text-muted-foreground transition-colors hover:bg-overlay/5 hover:text-foreground"
              >
                {shortId(r.run_id, "#")}
                <Copy className="size-3 opacity-60" />
              </button>
            </Tip>
          </div>
          <h2 className="mt-2 text-lg leading-snug font-semibold">{wfName(r.workflow_id)}</h2>
          <p className="mt-0.5 text-2xs text-faint">轮次未正常完成，各节点原因见轮次详情</p>
        </div>
        <Banner variant="strip" tone="fail" className="px-[18px] py-2">
          该轮次已{RUN_STATUS[r.status][0]}，请前往工作流画布逐节点检查跳过、受阻或报错原因。
        </Banner>
        <div className="min-h-0 flex-1 overflow-auto px-[18px] py-3">
          <SectionTitle tag="只读">时间</SectionTitle>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
            <Kv k="开始" v={beijingTime(r.started_at)} mono />
            <Kv k="结束" v={beijingTime(r.ended_at)} mono />
            <Kv k="截止" v={beijingTime(r.deadline)} mono />
          </dl>
        </div>
        <div className="flex flex-none flex-col border-t bg-inset/35 px-[18px] pt-3 pb-3.5">
          <DetailLink href={`#/workflows/${encodeURIComponent(r.workflow_id)}/runs/${encodeURIComponent(r.run_id)}`}>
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
      <div aria-hidden className={cn("h-[3px] w-full flex-none", isUnknown ? "bg-warn" : "bg-info")} />
      <div className="flex-none border-b px-[18px] pt-3.5 pb-3.5">
        <div className="flex items-center gap-2">
          <Badge tone={isUnknown ? "warn" : "live"}>{isUnknown ? "结果未知" : "需补证据"}</Badge>
          <Tip content={`点击复制关联计划编号：${o.plan_id}`}>
            <button
              type="button"
              onClick={() => void copyText("计划编号", o.plan_id)}
              className="inline-flex items-center gap-1 rounded px-1 py-0.5 font-mono text-2xs text-muted-foreground transition-colors hover:bg-overlay/5 hover:text-foreground"
            >
              计划 {shortId(o.plan_id, "P-")}
              <Copy className="size-3 opacity-60" />
            </button>
          </Tip>
        </div>
        <div className="mt-2 flex items-center gap-2">
          <h2 className="text-lg leading-snug font-semibold">
            原单 <span className="font-mono">{shortId(o.order_id, "O-")}</span>
          </h2>
          <Tip content={`点击复制完整原单编号：${o.order_id}`}>
            <button
              type="button"
              aria-label="复制原单编号"
              onClick={() => void copyText("原单编号", o.order_id)}
              className="grid size-6 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
            >
              <Copy className="size-3.5" />
            </button>
          </Tip>
        </div>
        <p className="mt-0.5 text-2xs text-faint">
          {isUnknown ? "原单可能已发送，只按原身份查询核对，不会重发" : "已有成交但缺少成交明细，需补录证据后才能入账"}
        </p>
      </div>
      <Banner variant="strip" tone={isUnknown ? "warn" : "info"} className="px-[18px] py-2">
        {isUnknown
          ? "发送超时后系统严禁自动重发，请按原单身份向终端查询回执。"
          : "请在执行与核对页补录成交明细，核对一致后账本才会入账。"}
      </Banner>
      <div className="min-h-0 flex-1 overflow-auto px-[18px] py-3">
        <SectionTitle tag="只读">原单状态</SectionTitle>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
          <Kv k="发送" v={SEND_STATE[o.send_state]} />
          <Kv k="券商编号" v={o.external_order_id ?? UNKNOWN} mono />
          <Kv k="已成交" v={`${shares(o.filled_shares)} 股`} mono />
          <Kv k="成交金额" v={`${yuan(o.filled_amount)} 元`} mono />
          <Kv k="计算费用" v={`${yuan(o.calculated_fee)} 元`} mono />
        </dl>
      </div>
      <div className="flex flex-none flex-col gap-2 border-t bg-inset/35 px-[18px] pt-3 pb-3.5">
        <ErrorBanner error={query.error} />
        {queried && (
          <Banner tone={queried.send_state === "possibly_sent" ? "warn" : "ok"} variant="inline">
            最新查询结果：{SEND_STATE[queried.send_state]}
            {queried.external_order_id ? ` · 券商编号 ${queried.external_order_id}` : ""}
          </Banner>
        )}
        {isUnknown && (
          <Button variant="primary" size="lg" disabled={query.pending} onClick={runQuery}>
            {query.pending ? "查询中…" : query.uncertain ? "按原身份重试查询" : "按原身份查询"}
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
      className="flex h-9 items-center justify-center gap-1 rounded-md border bg-secondary text-[12.5px] font-medium text-body transition-colors hover:bg-accent"
    >
      {children}
      <ChevronRight className="size-3.5" />
    </a>
  );
}

/** 无待办时的右栏：列出影响下单的服务条件，受限项带脱敏原因并支持就地刷新检查。 */
function Readiness({ status, onRefreshed }: { status: ServiceStatus[] | undefined; onRefreshed: () => void }) {
  const refresh = useCommand(api.refreshStatus);
  const blocked = (status ?? []).filter(isServiceBlocked);

  const runRefresh = async () => {
    const result = await refresh.run();
    if (result) {
      toast.success("已刷新运行条件");
      onRefreshed();
    }
  };

  return (
    <div className="flex flex-1 flex-col overflow-hidden">
      <div aria-hidden className={cn("h-[3px] w-full flex-none", blocked.length ? "bg-warn" : "bg-ok")} />
      <div className="flex-none border-b px-[18px] pt-3.5 pb-3.5">
        <div className="flex items-center justify-between gap-2">
          <Badge tone={blocked.length ? "warn" : "ok"} dot>
            {blocked.length ? `${blocked.length} 项条件受限` : "运行条件正常"}
          </Badge>
          <Tip content="立即重新检测各运行服务状态">
            <Button size="sm" variant="ghost" disabled={refresh.pending} onClick={runRefresh} className="h-6 px-2">
              <RefreshCw className={cn("size-3", refresh.pending && "animate-spin")} />
              {refresh.pending ? "检测中…" : "重新检测"}
            </Button>
          </Tip>
        </div>
        <h2 className="mt-2 text-lg font-semibold">运行条件</h2>
        <p className="mt-0.5 text-2xs text-faint">现在没有待处理事项。受限服务会阻止计划生成或提交。</p>
        <ErrorBanner error={refresh.error} className="mt-2" />
      </div>
      <ul className="min-h-0 flex-1 overflow-auto px-[18px]">
        {!status ? (
          <li className="space-y-2.5 py-3">
            {Array.from({ length: 6 }, (_, i) => (
              <div key={i} className="flex items-center gap-3">
                <Skeleton className="h-4 w-12 flex-none" />
                <Skeleton className="h-3.5 flex-1" />
                <Skeleton className="h-5 w-12 flex-none rounded-[5px]" />
              </div>
            ))}
          </li>
        ) : (
          status.map((s) => {
            const [label, tone] = SERVICE_STATE[s.state];
            const detail = s.reason ?? (s.checked_at ? `检查于 ${beijingTime(s.checked_at)}` : "尚未检查");
            return (
              <li key={s.service} className="flex items-start gap-2.5 border-b border-border-soft py-2.5 last:border-b-0">
                <i aria-hidden className={cn("mt-1.5 size-1.5 flex-none rounded-full", TONE_DOT[tone])} />
                <span className="w-12 flex-none pt-0.5 text-xs font-medium text-body">{SERVICE[s.service]}</span>
                <Tip content={s.checked_at ? `${detail}（检查时间 ${beijingDateTime(s.checked_at)}）` : detail}>
                  <span className="min-w-0 flex-1 text-2xs leading-relaxed text-faint">{detail}</span>
                </Tip>
                <Badge tone={tone} className="flex-none">
                  {label}
                </Badge>
              </li>
            );
          })
        )}
      </ul>
      <div className="flex-none border-t bg-inset/35 px-[18px] pt-3 pb-3.5">
        {blocked.length > 0 ? (
          <a
            href="#/system"
            className="flex h-9 items-center justify-center gap-1 rounded-md border bg-secondary text-[12.5px] font-medium text-body transition-colors hover:bg-accent"
          >
            到系统设置补全配置
            <ChevronRight className="size-3.5" />
          </a>
        ) : (
          <a
            href="#/system"
            className="flex h-8 items-center justify-center gap-1 rounded-md border border-transparent text-2xs font-medium text-muted-foreground transition-colors hover:border-border hover:bg-secondary hover:text-body"
          >
            前往系统设置
            <ChevronRight className="size-3" />
          </a>
        )}
      </div>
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
