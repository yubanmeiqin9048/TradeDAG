/**
 * 待处理首屏：纯粹聚焦「现在要我做什么」。
 * - 做减法：移除底部「最近轮次 + 单元资金」仪表盘拼盘、移除空队列右栏重复的 6 项服务状态表与受限浮层；
 *   将 4 张高大 KPI 卡与独立「最近失效计划」折叠卡压缩为单行紧凑筛选条，把视口空间全部还给待处理队列。
 * - 做加法：支持键盘 `↑ / ↓` 快速切换队列项与 `Escape` 退出筛选/详情、带驻留确认手感的刷新按钮、以及半屏（<= 1024px）自动侧滑详情抽屉。
 */
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  ChevronRight,
  Clock,
  FileSearch,
  Filter,
  History,
  RefreshCw,
  Search,
  X,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { api, type Plan, type Unit, type Workflow } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Tip } from "@/components/ui/tooltip";
import { useMediaQuery } from "@/hooks/use-media-query";
import { useNow } from "@/hooks/use-now";
import { usePoll } from "@/hooks/use-poll";
import { useWorkbenchStatus } from "@/hooks/use-status";
import { sumDecimal } from "@/lib/decimal";
import { beijingTime, decimal, secondsLeft, shares, shortId, yuan } from "@/lib/format";
import { RUN_STATUS, SEND_STATE, SERVICE, SIDE, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

import { OtherDetail, PlanDetail, PlanDetailSkeleton } from "./pending/detail-panel";
import {
  beijingDay,
  countdown,
  deadlineText,
  isServiceBlocked,
  PLAN_ORDER,
  planBadge,
  planMode,
  planNote,
  SidePill,
  URGENT_SECONDS,
  type Item,
  type PlanItem,
  type QueueFilter,
} from "./pending/helpers";

const PENDING_CHANGES = { topics: ["plans", "orders", "runs", "account", "workflows"] } as const;
const PLAN_CHANGES = { topics: ["plans"] } as const;

interface FilterChipSpec {
  id: QueueFilter;
  label: string;
  count: number;
  tone?: Tone;
  icon?: LucideIcon;
  extra?: ReactNode;
}

export function PendingPage({ planId }: { planId?: string }) {
  const now = useNow();
  const compact = useMediaQuery("(max-width: 1024px)");
  const overview = usePoll((s) => api.pending(s), [], PENDING_CHANGES);
  const status = useWorkbenchStatus();
  const [selection, setSelection] = useState<{ id: string; plan?: Plan } | undefined>(
    planId ? { id: planId } : undefined,
  );
  const [compactOpen, setCompactOpen] = useState(Boolean(planId));
  const [filter, setFilter] = useState<QueueFilter>("all");
  const [search, setSearch] = useState("");

  const data = overview.data;
  const unitList = data?.units ?? [];
  const workflowList = data?.workflows ?? [];

  const unitName = useMemo(() => {
    const map = new Map<string, Unit>(unitList.map((u) => [u.unit_id, u]));
    return (id: string) => map.get(id)?.config.name ?? shortId(id, "U-");
  }, [unitList]);

  const wfName = useMemo(() => {
    const map = new Map<string, Workflow>(workflowList.map((w) => [w.workflow_id, w]));
    return (id: string) => map.get(id)?.name ?? shortId(id, "W-");
  }, [workflowList]);

  const plans = data?.pending_plans ?? [];
  const waiting = data?.authorized_plans ?? [];
  const expired = data?.invalid_plans ?? [];
  const unknown = data?.unknown_orders ?? [];
  const evidence = data?.evidence_orders ?? [];
  const runs = [...(data?.failed_runs ?? []), ...(data?.timed_out_runs ?? [])].filter(
    (r) => beijingDay(r.started_at) === beijingDay(new Date(now).toISOString()),
  );

  // 仅查阅队列外的计划（深链或刚离开分页的选中项）时单独读取详情，避免常规列表重复拉取。
  const listedPlans = [...plans, ...waiting, ...expired];
  const inOverview = selection ? listedPlans.some((p) => p.plan_id === selection.id) : false;
  const shouldTrack = Boolean(selection && (selection.plan || selection.id === planId) && !inOverview);
  const tracked = usePoll<Plan | undefined>(
    (s) => (shouldTrack && selection ? api.plan(selection.id, s) : Promise.resolve(undefined)),
    [selection?.id, shouldTrack],
    PLAN_CHANGES,
  );

  const liveSelected = tracked.data?.plan_id === selection?.id ? tracked.data : undefined;
  const planById = new Map<string, Plan>(listedPlans.map((plan) => [plan.plan_id, plan]));
  if (liveSelected && !planById.has(liveSelected.plan_id)) {
    planById.set(liveSelected.plan_id, liveSelected);
  } else if (selection?.plan && !planById.has(selection.plan.plan_id)) {
    planById.set(selection.plan.plan_id, selection.plan);
  }

  const planItems: PlanItem[] = [...planById.values()]
    .map((plan) => ({ kind: planMode(plan, now), id: plan.plan_id, plan }))
    .sort((a, b) => {
      if (a.kind !== b.kind) return PLAN_ORDER[a.kind] - PLAN_ORDER[b.kind];
      const order = a.plan.deadline.localeCompare(b.plan.deadline);
      return a.kind === "invalid" ? -order : order;
    });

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
    invalid: closed.length,
  };

  const keyword = search.trim().toLowerCase();
  const sourcePool: Item[] = filter === "invalid" ? closed : items;

  const visibleItems = sourcePool.filter((item) => {
    if (filter !== "all" && filter !== "invalid" && item.kind !== filter) return false;
    if (!keyword) return true;
    if ("plan" in item) {
      const p = item.plan;
      const hay = `${p.plan_id} ${shortId(p.plan_id, "P-")} ${p.position.security.market}${p.position.security.code} ${unitName(p.position.unit_id)} ${SIDE[p.side]} ${p.reason ?? ""}`.toLowerCase();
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
    (planId && selection?.id === planId ? undefined : visibleItems[0]);

  const browsing = !!current && !items.some((i) => i.id === current.id) && filter !== "invalid";
  const readErrors = Number(Boolean(overview.error)) + Number(Boolean(status.error));
  const nearest = plans[0] ? secondsLeft(plans[0].deadline, now) : undefined;
  const nearestUrgent = nearest !== undefined && nearest > 0 && nearest <= URGENT_SECONDS;
  const blockedServices = (status.data ?? []).filter(isServiceBlocked);
  const queueInitialLoading = overview.loading && !data && !items.length && !readErrors;
  const isDeepLoading = Boolean(planId && selection?.id === planId && !current);
  const showDetailPane = Boolean(current || isDeepLoading);

  const refreshAll = () =>
    Promise.all([overview.reload(), status.reload(), tracked.reload()]).then(([ok]) => ok);

  const toggleFilter = (target: QueueFilter) => {
    setFilter((prev) => (prev === target ? "all" : target));
    setSelection(undefined);
  };

  const selectItem = (item: Item) => {
    setSelection("plan" in item ? { id: item.id, plan: item.plan } : { id: item.id });
    if (compact) setCompactOpen(true);
  };

  // 键盘盘中快操：↑/↓ 在可见队列中移动选中项，Escape 清空搜索或退出队列外查阅
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
      if (document.querySelector('[role="alertdialog"], [role="dialog"]')) return;

      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (visibleItems.length === 0) return;
        event.preventDefault();
        const idx = current ? visibleItems.findIndex((item) => item.id === current.id) : -1;
        const nextIdx =
          event.key === "ArrowDown"
            ? idx < 0
              ? 0
              : Math.min(visibleItems.length - 1, idx + 1)
            : idx <= 0
              ? 0
              : idx - 1;
        const nextItem = visibleItems[nextIdx];
        if (nextItem) {
          setSelection("plan" in nextItem ? { id: nextItem.id, plan: nextItem.plan } : { id: nextItem.id });
        }
      } else if (event.key === "Escape") {
        if (search) setSearch("");
        else if (browsing) setSelection(undefined);
        else if (filter !== "all") setFilter("all");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [browsing, current, filter, search, visibleItems]);

  const isFiltered = filter !== "all" || keyword !== "";

  const filterChips: FilterChipSpec[] = [
    {
      id: "pending",
      label: "待确认",
      count: counts.pending,
      tone: nearestUrgent ? "fail" : "warn",
      icon: Clock,
      extra:
        nearest !== undefined && nearest > 0 ? (
          <span className={cn("font-mono", nearestUrgent ? "text-fail-fg" : "text-warn-fg")}>
            · {countdown(nearest)}
          </span>
        ) : undefined,
    },
    ...(counts.authorized > 0
      ? [{ id: "authorized" as const, label: "等待证据", count: counts.authorized, tone: "live" as const }]
      : []),
    { id: "unknown", label: "结果未知", count: counts.unknown, tone: "warn", icon: AlertTriangle },
    { id: "evidence", label: "需补证据", count: counts.evidence, tone: "live", icon: FileSearch },
    { id: "run", label: "失败轮次", count: counts.run, tone: "fail", icon: XCircle },
    { id: "invalid", label: "最近失效", count: counts.invalid, tone: "mute", icon: History },
  ];

  const detailContent =
    current && "plan" in current ? (
      <PlanDetail
        key={current.id}
        plan={current.plan}
        mode={current.kind}
        now={now}
        unit={unitList.find((u) => u.unit_id === current.plan.position.unit_id)}
        wfName={wfName}
        onClose={
          compact
            ? () => setCompactOpen(false)
            : browsing
              ? () => setSelection(undefined)
              : undefined
        }
        onStart={() => setSelection({ id: current.id, plan: current.plan })}
        onDone={(result) => {
          if (result) {
            setSelection((selected) =>
              selected?.id === result.plan_id ? { id: result.plan_id, plan: result } : selected,
            );
          }
          void overview.refresh();
          void tracked.refresh();
        }}
      />
    ) : current ? (
      <OtherDetail
        key={current.id}
        item={current}
        wfName={wfName}
        onClose={compact ? () => setCompactOpen(false) : undefined}
        onDone={() => {
          void overview.refresh();
        }}
      />
    ) : isDeepLoading ? (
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
    ) : null;

  const totalUnitCash = useMemo(
    () => (unitList.length > 0 ? sumDecimal(unitList.filter((u) => !u.archived).map((u) => u.cash)) : undefined),
    [unitList],
  );
  const activeWorkflows = useMemo(() => workflowList.filter((w) => !w.archived), [workflowList]);
  const runningWorkflows = useMemo(() => activeWorkflows.filter((w) => !w.paused), [activeWorkflows]);
  const attentionTotal = counts.unknown + counts.evidence + counts.run;

  return (
    <div className="flex h-full min-h-[540px] overflow-hidden bg-background">
      <section aria-label="待处理队列" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        {/* 细线分隔的一体化盘中概览带：待确认、未知异常、策略调度与单元现金同屏可扫 */}
        <div className="grid flex-none grid-cols-2 divide-y divide-border-soft border-b border-border-soft bg-inset/75 sm:grid-cols-4 sm:divide-x sm:divide-y-0">
          <div className="px-4 py-3 sm:px-5">
            <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
              <span>待确认计划</span>
              {nearest !== undefined && nearest > 0 && (
                <span
                  className={cn(
                    "font-mono font-semibold",
                    nearestUrgent ? "text-fail-fg" : "text-warn-fg",
                  )}
                >
                  最紧 {countdown(nearest)}
                </span>
              )}
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span
                className={cn(
                  "font-mono text-lg leading-none font-semibold tracking-tight",
                  nearestUrgent ? "text-fail-fg" : counts.pending > 0 ? "text-foreground" : "text-muted-foreground",
                )}
              >
                {data ? counts.pending : "—"}
              </span>
              <span className="truncate text-2xs text-faint">
                {counts.authorized > 0 ? `${counts.authorized} 笔待证据` : "按截止升序"}
              </span>
            </div>
          </div>

          <div
            className={cn(
              "border-l border-border-soft px-4 py-3 sm:border-l-0 sm:px-5",
              attentionTotal > 0 && "bg-warn/[.05]",
            )}
          >
            <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
              <span>未知与异常</span>
              {counts.unknown > 0 && <span className="font-medium text-warn-fg">{counts.unknown} 未知</span>}
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span
                className={cn(
                  "font-mono text-lg leading-none font-semibold tracking-tight",
                  attentionTotal > 0 ? "text-warn-fg" : "text-muted-foreground",
                )}
              >
                {data ? attentionTotal : "—"}
              </span>
              <span className="truncate text-2xs text-faint">
                {attentionTotal > 0 ? `补证据 ${counts.evidence} · 失败 ${counts.run}` : "无未知或失败"}
              </span>
            </div>
          </div>

          <div className="px-4 py-3 sm:px-5">
            <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
              <span>策略调度与入口</span>
              <a href="#/workflows" className="text-2xs font-medium text-muted-foreground transition-colors hover:text-info-fg">
                管理
              </a>
            </div>
            <div className="mt-1 flex items-baseline gap-2">
              <span className="font-mono text-lg leading-none font-semibold tracking-tight text-foreground">
                {data ? `${runningWorkflows.length}/${activeWorkflows.length}` : "—"}
              </span>
              <span className="truncate text-2xs text-faint">
                {activeWorkflows.length === 0
                  ? "尚未配置策略"
                  : runningWorkflows.length > 0
                    ? "运行中 · 入口按图授权"
                    : "调度均已暂停"}
              </span>
            </div>
          </div>

          <div className="border-l border-border-soft px-4 py-3 sm:border-l-0 sm:px-5">
            <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
              <span>活跃单元现金</span>
              <a href="#/units" className="text-2xs font-medium text-muted-foreground transition-colors hover:text-info-fg">
                账本
              </a>
            </div>
            <div className="mt-1 flex items-baseline gap-1.5">
              <span className="truncate font-mono text-lg leading-none font-semibold tracking-tight text-foreground">
                {totalUnitCash !== undefined ? `¥ ${yuan(totalUnitCash)}` : "—"}
              </span>
              <span className="flex-none text-2xs text-faint">
                {data ? `${unitList.filter((u) => !u.archived).length} 单元` : ""}
              </span>
            </div>
          </div>
        </div>

        {(readErrors > 0 || (blockedServices.length > 0 && (items.length > 0 || filter === "invalid"))) && (
          <div className="flex flex-none flex-col gap-2 border-b border-border-soft px-4 py-2.5 sm:px-5">
            {readErrors > 0 && (
              <Banner
                tone="warn"
                variant="inline"
                role="alert"
                action={
                  <Button size="sm" variant="secondary" onClick={() => void refreshAll()}>
                    <RefreshCw />
                    重试读取
                  </Button>
                }
              >
                {readErrors} 项读取失败，当前显示上次成功数据；请勿将空白列表视为无待处理事项。
              </Banner>
            )}

            {blockedServices.length > 0 && (items.length > 0 || filter === "invalid") && (
              <Banner
                tone="warn"
                variant="inline"
                action={
                  <a
                    href="#/plugins"
                    className="inline-flex h-7 items-center gap-1 rounded-md border border-warn/30 bg-card px-2.5 text-2xs font-medium text-body hover:bg-accent"
                  >
                    插件与接入
                    <ArrowUpRight className="size-3" />
                  </a>
                }
              >
                <span>
                  <b className="font-semibold">{blockedServices.length} 项运行条件受限</b>（
                  {blockedServices.map((s) => SERVICE[s.service]).join("、")}），可能影响计划提交或核对。
                </span>
              </Banner>
            )}
          </div>
        )}

        {/* 单行横向可滚筛选条 + 右侧固定搜索与刷新 */}
        <div className="flex flex-none items-center gap-2 border-b border-border-soft px-4 py-2 sm:px-5">
          <div className="min-w-0 flex-1 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
            <div
              role="toolbar"
              aria-label="队列分类筛选"
              className="inline-flex flex-nowrap items-center gap-0.5 rounded-lg bg-muted p-0.5 whitespace-nowrap"
            >
              <button
                type="button"
                aria-pressed={filter === "all"}
                onClick={() => {
                  setFilter("all");
                  setSelection(undefined);
                }}
                className={cn(
                  "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-xs transition-[color,background-color,box-shadow] duration-150",
                  filter === "all"
                    ? "bg-card font-medium text-foreground shadow-control"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                <span>全部待办</span>
                <span className="font-mono text-2xs font-semibold text-muted-foreground">
                  {data ? items.length : "—"}
                </span>
              </button>

              {filterChips.map((chip) => {
                const Icon = chip.icon;
                const active = filter === chip.id;
                const hasItems = chip.count > 0 && chip.id !== "invalid";
                return (
                  <button
                    key={chip.id}
                    type="button"
                    aria-pressed={active}
                    onClick={() => toggleFilter(chip.id)}
                    className={cn(
                      "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-xs transition-[color,background-color,box-shadow] duration-150",
                      active
                        ? "bg-card font-medium text-foreground shadow-control"
                        : hasItems && chip.tone === "fail"
                          ? "text-fail-fg hover:bg-card/60"
                          : hasItems && chip.tone === "warn"
                            ? "text-warn-fg hover:bg-card/60"
                            : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {Icon && <Icon aria-hidden className="size-3.5" />}
                    <span>{chip.label}</span>
                    <span className="font-mono text-2xs font-semibold">{data ? chip.count : "—"}</span>
                    {chip.extra}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="flex flex-none items-center gap-1.5 sm:gap-2">
            {isFiltered && (
              <button
                type="button"
                onClick={() => {
                  setFilter("all");
                  setSearch("");
                  setSelection(undefined);
                }}
                className="rounded-md px-2 py-1 text-2xs font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              >
                显示全部
              </button>
            )}
            {(items.length + closed.length > 0 || keyword !== "") && (
              <div className="relative hidden w-44 sm:block md:w-56">
                <Search
                  aria-hidden
                  className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜索代码、单元、工作流或编号"
                  aria-label="搜索待处理事项"
                  className="h-7 pr-7 pl-8 text-2xs"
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
            <RefreshButton
              tip="立即刷新待处理队列"
              aria-label="刷新队列"
              refreshing={overview.refreshing}
              onRefresh={refreshAll}
            />
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-auto">
          {queueInitialLoading ? (
            <QueueSkeleton />
          ) : visibleItems.length > 0 ? (
            <table className="w-full table-fixed border-collapse text-xs">
              <colgroup>
                <col className="w-[88px]" />
                <col className="w-[116px]" />
                <col className="w-[144px]" />
                <col />
                <col className="w-[86px]" />
                <col className="w-[8.5rem]" />
              </colgroup>
              <thead className="sticky top-0 z-10 bg-inset/95 backdrop-blur-[2px]">
                <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:border-b [&>th]:border-border-soft [&>th]:px-3 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
                  <th>编号</th>
                  <th>类型</th>
                  <th>对象</th>
                  <th>内容</th>
                  <th>截止</th>
                  <th>剩余</th>
                </tr>
              </thead>
              <tbody>
                {visibleItems.map((item) => (
                  <QueueRow
                    key={`${item.kind}-${item.id}`}
                    item={item}
                    now={now}
                    selected={current?.id === item.id}
                    onSelect={() => selectItem(item)}
                    unitName={unitName}
                    wfName={wfName}
                  />
                ))}
              </tbody>
            </table>
          ) : filter === "invalid" ? (
            <EmptyState
              compact
              icon={History}
              title={keyword ? "没有匹配的失效计划" : "近期没有失效计划"}
              description="已过期或手动取消的固定计划会留档于此"
              className="min-h-full"
              action={
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setFilter("all");
                    setSearch("");
                  }}
                >
                  返回待处理队列
                </Button>
              }
            />
          ) : items.length > 0 ? (
            <EmptyState
              compact
              icon={Filter}
              title="当前筛选条件下没有待处理事项"
              description="切换分类标签或清空搜索关键字，即可查看全部待跟进事项"
              className="min-h-full"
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
              className="min-h-full"
              action={
                <Button size="sm" variant="secondary" onClick={() => void refreshAll()}>
                  <RefreshCw />
                  重新读取
                </Button>
              }
            />
          ) : blockedServices.length > 0 ? (
            <EmptyState
              tone="warn"
              icon={AlertTriangle}
              title={`暂无待确认队列，但有 ${blockedServices.length} 项运行条件受限`}
              description={`${blockedServices.map((s) => SERVICE[s.service]).join("、")}尚未就绪，请先在设置中完成插件接入与终端连接后再进入盘中执行`}
              className="min-h-full"
              action={
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <Button asChild size="sm" variant="primary">
                    <a href="#/plugins">
                      前往设置接入插件
                      <ChevronRight className="size-3" />
                    </a>
                  </Button>
                  <Button asChild size="sm" variant="secondary">
                    <a href="#/workflows">前往策略编排</a>
                  </Button>
                </div>
              }
            />
          ) : (
            <EmptyState
              tone="ok"
              icon={Check}
              title="现在没有需要处理的事项"
              description="新的待确认计划、结果未知原单或失败轮次会实时推送至此"
              className="min-h-full"
              action={
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <Button asChild size="sm" variant="secondary">
                    <a href="#/workflows">
                      前往策略编排
                      <ChevronRight className="size-3" />
                    </a>
                  </Button>
                  <Button asChild size="sm" variant="ghost">
                    <a href="#/execution">查看原单核对</a>
                  </Button>
                </div>
              }
            />
          )}
        </div>
      </section>

      {/* 宽屏票据式执行详情：柔和井位底托起微浮票据卡 */}
      {!compact && showDetailPane && (
        <aside className="flex h-full w-[424px] flex-none flex-col border-l border-border-soft bg-inset p-4">
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-surface">
            {detailContent}
          </div>
        </aside>
      )}

      {/* 半屏并排自适应：<= 1024px 时以侧滑抽屉打开详情，避免横向滚动截断确认按钮 */}
      {compact && (
        <Sheet open={compactOpen && showDetailPane} onOpenChange={setCompactOpen}>
          <SheetContent className="flex w-[min(420px,92vw)] flex-col p-0">
            <SheetHeader className="sr-only">
              <SheetTitle>待处理详情</SheetTitle>
              <SheetDescription>查看并处理所选计划、原单或失败轮次</SheetDescription>
            </SheetHeader>
            {detailContent}
          </SheetContent>
        </Sheet>
      )}
    </div>
  );
}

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

function QueueRow({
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
    const isInvalid = item.kind === "invalid";
    cells = (
      <>
        <td>
          <Tip content={`完整计划编号：${p.plan_id}`}>
            <span className="font-mono text-[11.5px] font-semibold tracking-wide text-body">
              {shortId(p.plan_id, "P-")}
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
            <SidePill side={p.side} muted={isInvalid} />
            <span className={cn("font-mono font-semibold", isInvalid ? "text-body" : "text-foreground")}>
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
        <td className="font-mono text-body">{deadlineText(p.deadline, now)}</td>
        <td>
          {isInvalid || item.kind === "submitted" ? (
            <span className="text-2xs text-faint">{isInvalid && left <= 0 ? "已到期" : "—"}</span>
          ) : (
            <span
              className={cn(
                "inline-flex h-[22px] items-center gap-1 rounded-[5px] border px-1.5 font-mono text-2xs font-semibold whitespace-nowrap",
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
            <span className="font-mono text-[11.5px] font-semibold tracking-wide text-body">
              {shortId(r.run_id, "R-")}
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
            <span className="font-mono text-[11.5px] font-semibold tracking-wide text-body">
              {shortId(o.order_id, "O-")}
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
      aria-current={selected ? "true" : undefined}
      data-selected={selected ? "true" : undefined}
      className={cn(
        "cursor-pointer outline-none transition-colors hover:bg-overlay/[.025] focus-visible:bg-overlay/[.04] focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset [&>td]:h-14 [&>td]:border-b [&>td]:border-border-soft [&>td]:px-3 [&>td]:py-1 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5",
        urgent && !selected && "[&>td]:bg-destructive/[.035]",
        selected && "[&>td]:bg-muted/80",
      )}
    >
      {cells}
    </tr>
  );
}
