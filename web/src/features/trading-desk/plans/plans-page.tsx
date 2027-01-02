import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMatch, useNavigate, useSearch } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  ChevronRight,
  Clock,
  Filter,
  History,
  RefreshCw,
  Search,
  X,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { PENDING_TOPICS, PLAN_TOPICS, planQueryOptions, queryKeys, statusQueryOptions } from "@/shared/api/queries";
import { api, type Plan, type Unit, type Workflow } from "@/shared/api/resources";
import { EnvironmentFilterControl } from "@/shared/components/environment-filter";
import { SecurityLabel, securityText } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Button, ButtonLink } from "@/shared/ui/button";
import { Card } from "@/shared/ui/card";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/shared/ui/sheet";
import { Skeleton } from "@/shared/ui/skeleton";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { Tip } from "@/shared/ui/tooltip";
import { useEnvironmentFilter } from "@/shared/hooks/use-environment-filter";
import { useMediaQuery } from "@/shared/hooks/use-media-query";
import { useNow } from "@/shared/hooks/use-now";
import { formatPrice, secondsLeft, shares, shortId, yuan } from "@/shared/lib/format";
import { ENVIRONMENT_LABEL, SERVICE, SIDE, type Tone } from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

import { PlanDetail, PlanDetailSkeleton } from "./detail-panel";
import {
  countdown,
  deadlineText,
  EnvironmentPill,
  isServiceBlocked,
  PLAN_ORDER,
  planBadge,
  planMode,
  planNote,
  SidePill,
  URGENT_SECONDS,
  type PlanFilter,
  type PlanItem,
} from "./helpers";

interface FilterChipSpec {
  id: PlanFilter;
  label: string;
  count: number;
  tone?: Tone;
  icon?: LucideIcon;
  extra?: ReactNode;
}

function nextPendingPlanAfter(
  candidates: readonly PlanItem[],
  doneId: string,
  now: number,
): PlanItem | undefined {
  const pool = candidates.filter((item) => item.id !== doneId);
  const nextPlan = pool
    .filter((item) => item.kind === "pending" && secondsLeft(item.plan.deadline, now) > 0)
    .sort((a, b) => a.plan.deadline.localeCompare(b.plan.deadline) || a.id.localeCompare(b.id))[0];
  return nextPlan ?? pool.find((item) => item.kind === "authorized");
}

function queueRowForTarget(
  target: Element | null,
  queueBody: HTMLElement | null,
): HTMLTableRowElement | null {
  const row = target?.closest("tr");
  return row && queueBody?.contains(row) ? (row as HTMLTableRowElement) : null;
}

function isPageBodyTarget(target: Element | null): boolean {
  return target === document.body || target === document.documentElement;
}

function hasOpenModalDialog(): boolean {
  return Boolean(document.querySelector('[role="alertdialog"], [role="dialog"]'));
}

export function PlansPage() {
  const now = useNow();
  const navigate = useNavigate();
  const query = useSearch({ from: "/plans" });
  const filter: PlanFilter = query.filter ?? "active";
  const planId = useMatch({ from: "/plans/$planId", shouldThrow: false })?.params.planId;
  const { filter: envFilter, environment, setFilter: setEnvFilter } = useEnvironmentFilter(query.env, "/plans");
  const compact = useMediaQuery("(max-width: 1023px)");
  const overview = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.pending.overview(environment),
      queryFn: (s) => api.pending(environment ? { environment } : undefined, s),
      topics: PENDING_TOPICS,
    }),
    placeholderData: keepPreviousData,
  });
  const status = useQuery(statusQueryOptions());
  const [snapshot, setSnapshot] = useState<Plan>();
  const activeSelectedId = planId ?? snapshot?.plan_id;
  const selection = activeSelectedId
    ? { id: activeSelectedId, plan: snapshot?.plan_id === activeSelectedId ? snapshot : undefined }
    : undefined;
  const [compactOpen, setCompactOpen] = useState(Boolean(planId));
  const [search, setSearch] = useState("");
  const prevCompact = useRef(compact);
  const prevPlanId = useRef(planId);

  useEffect(() => {
    const enteredCompact = !prevCompact.current && compact;
    const planIdChanged = prevPlanId.current !== planId;
    prevCompact.current = compact;
    prevPlanId.current = planId;
    if (!planId) {
      setCompactOpen(false);
      return;
    }
    if (compact && (planIdChanged || enteredCompact)) {
      setCompactOpen(true);
    }
  }, [compact, planId]);

  useEffect(() => {
    if (!planId) setSnapshot(undefined);
  }, [environment, planId]);

  const setFilter = (next: PlanFilter) => {
    void navigate({ to: "/plans", search: { ...query, filter: next === "active" ? undefined : next }, replace: true });
  };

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

  const pendingPlans = data?.pending_plans ?? [];
  const waitingPlans = data?.authorized_plans ?? [];
  const expiredPlans = data?.invalid_plans ?? [];

  const listedPlans = [...pendingPlans, ...waitingPlans, ...expiredPlans];
  const selectedPlanListed = selection
    ? listedPlans.some((plan) => plan.plan_id === selection.id)
    : false;
  const shouldFetchSelectedPlanDetail = Boolean(
    selection && (selection.plan || selection.id === planId) && !selectedPlanListed,
  );
  const tracked = useQuery(
    planQueryOptions(selection?.id ?? "", {
      enabled: Boolean(shouldFetchSelectedPlanDetail && selection),
      topics: PLAN_TOPICS,
    }),
  );

  const liveSelected = tracked.data?.plan_id === selection?.id ? tracked.data : undefined;
  const planById = new Map<string, Plan>(listedPlans.map((plan) => [plan.plan_id, plan]));
  if (liveSelected && !planById.has(liveSelected.plan_id)) {
    planById.set(liveSelected.plan_id, liveSelected);
  } else if (selection?.plan && !planById.has(selection.plan.plan_id)) {
    planById.set(selection.plan.plan_id, selection.plan);
  }

  const planItems: PlanItem[] = [...planById.values()]
    .map((plan) => ({
      kind: planMode(plan, now),
      id: plan.plan_id,
      plan,
    }))
    .sort((a, b) => {
      if (a.kind !== b.kind) return PLAN_ORDER[a.kind] - PLAN_ORDER[b.kind];
      const order = a.plan.deadline.localeCompare(b.plan.deadline);
      return a.kind === "invalid" ? -order : order;
    });

  const activeItems = planItems.filter((item) => item.kind === "pending" || item.kind === "authorized");
  const invalidItems = planItems.filter((item) => item.kind === "invalid");

  const apiCounts = data?.counts;
  const counts = {
    pending: apiCounts?.pending_plans ?? 0,
    authorized: apiCounts?.authorized_plans ?? 0,
    invalid: apiCounts?.invalid_plans ?? 0,
  };
  const activeTotal = counts.pending + counts.authorized;

  const keyword = search.trim().toLowerCase();
  const sourcePool: PlanItem[] = filter === "invalid" ? invalidItems : activeItems;

  const visibleItems = sourcePool.filter((item) => {
    if (filter !== "active" && filter !== "invalid" && item.kind !== filter) {
      return false;
    }
    if (!keyword) return true;
    const p = item.plan;
    const hay = `${p.plan_id} ${shortId(p.plan_id, "P-")} ${ENVIRONMENT_LABEL[p.environment]} ${securityText(p.position.security)} ${unitName(p.position.unit_id)} ${SIDE[p.side]} ${p.reason ?? ""}`.toLowerCase();
    return hay.includes(keyword);
  });

  const fallback = selection?.plan ? (liveSelected ?? selection.plan) : undefined;
  const current =
    planItems.find((i) => i.id === selection?.id) ??
    (fallback ? { kind: planMode(fallback, now), id: fallback.plan_id, plan: fallback } : undefined) ??
    (planId && selection?.id === planId ? undefined : visibleItems[0]);

  const browsing = !!current && !activeItems.some((i) => i.id === current.id) && filter !== "invalid";
  const readErrors = Number(Boolean(overview.error)) + Number(Boolean(status.error));
  const nearest = pendingPlans[0] ? secondsLeft(pendingPlans[0].deadline, now) : undefined;
  const nearestUrgent = nearest !== undefined && nearest > 0 && nearest <= URGENT_SECONDS;
  const blockedServices = (status.data ?? []).filter((s) => {
    if (!isServiceBlocked(s)) return false;
    if (envFilter === "simulated" && (s.service === "terminal" || s.service === "reconciliation")) return false;
    return true;
  });
  const queueInitialLoading = overview.isPending && !data && !activeItems.length && !readErrors;
  const isDeepLoading = Boolean(planId && selection?.id === planId && !current);
  const showDetailPane = Boolean(current || isDeepLoading);

  const setSelection = (item?: PlanItem) => {
    const options = { search: query, replace: true };
    setSnapshot(item?.plan);
    if (!item) void navigate({ ...options, to: "/plans" });
    else void navigate({ ...options, to: "/plans/$planId", params: { planId: item.id } });
  };

  const advanceFrom = (doneId: string, handledPlan?: Plan) => {
    const next = nextPendingPlanAfter(filter === "invalid" ? activeItems : visibleItems, doneId, now);
    if (next) setSelection(next);
    else if (handledPlan) setSnapshot(handledPlan);
  };

  const refreshAll = () =>
    Promise.all([
      overview.refetch(),
      status.refetch(),
      shouldFetchSelectedPlanDetail && selection ? tracked.refetch() : undefined,
    ]).then(([result]) => !result.isError);

  const selectItem = (item: PlanItem) => {
    setSelection(item);
    if (compact) setCompactOpen(true);
  };

  const queueBody = useRef<HTMLTableSectionElement>(null);
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const target = event.target instanceof Element ? event.target : document.activeElement;
      const focusedRow = queueRowForTarget(target, queueBody.current);
      if (!focusedRow && !isPageBodyTarget(target)) return;
      if (hasOpenModalDialog()) return;

      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (visibleItems.length === 0) return;
        event.preventDefault();
        const idx = focusedRow?.sectionRowIndex ?? visibleItems.findIndex((item) => item.id === current?.id);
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
          setSelection(nextItem);
          if (focusedRow) queueBody.current?.rows[nextIdx]?.querySelector("button")?.focus();
        }
      } else if (event.key === "Escape") {
        if (search) setSearch("");
        else if (browsing) setSelection(undefined);
        else if (filter !== "active") setFilter("active");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [browsing, current, filter, search, visibleItems]);

  const isFiltered = filter !== "active" || keyword !== "";

  const filterChips: FilterChipSpec[] = [
    {
      id: "pending",
      label: "待确认",
      count: counts.pending,
      tone: nearestUrgent ? "fail" : "warn",
      icon: Clock,
      extra:
        nearest !== undefined && nearest > 0 ? (
          <span className={cn("font-mono", nearestUrgent ? "text-fail-fg" : "text-body")}>
            · {countdown(nearest)}
          </span>
        ) : undefined,
    },
    ...(counts.authorized > 0 || filter === "authorized"
      ? [{ id: "authorized" as const, label: "等待证据", count: counts.authorized, tone: "live" as const }]
      : []),
    { id: "invalid", label: "最近失效", count: counts.invalid, tone: "mute", icon: History },
  ];

  const detailContent = current ? (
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
      onStart={() => setSelection(current)}
      onDone={(result) => {
        advanceFrom(current.id, result);
        void overview.refetch();
        if (shouldFetchSelectedPlanDetail && selection) void tracked.refetch();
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
              回到待处理计划
            </Button>
          }
        />
      </div>
    ) : (
      <PlanDetailSkeleton />
    )
  ) : null;

  const showDockedDetailPane = !compact && showDetailPane;
  const showCompactDetailSheet = compact && showDetailPane;

  return (
    <div className="flex h-full min-h-0 overflow-hidden bg-background">
      <section aria-label="交易计划队列" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        {(readErrors > 0 || (blockedServices.length > 0 && (activeItems.length > 0 || filter === "invalid"))) && (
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
                {readErrors} 项读取失败，当前显示上次成功数据；请勿将空白列表视为无待确认计划。
              </Banner>
            )}

            {blockedServices.length > 0 && (activeItems.length > 0 || filter === "invalid") && (
              <Banner
                tone="warn"
                variant="inline"
                action={
                  <ButtonLink to="/plugins" size="sm" variant="secondary" className="gap-1 border-border-soft">
                    插件管理
                    <ArrowUpRight className="size-3" />
                  </ButtonLink>
                }
              >
                <span>
                  <b className="font-semibold">{blockedServices.length} 项运行条件受限</b>（
                  {blockedServices.map((s) => SERVICE[s.service]).join("、")}），可能影响实盘计划提交或账户核对。
                </span>
              </Banner>
            )}
          </div>
        )}

        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-overlay/[.018] px-3 py-2 sm:px-5">
          <EnvironmentFilterControl
            value={envFilter}
            size="compact"
            onChange={setEnvFilter}
          />
          <ToggleGroup
            role="toolbar"
            aria-label="计划状态筛选"
            value={[filter]}
            onValueChange={(next) => {
              const resolved = (next[0] ?? "active") as PlanFilter;
              setFilter(resolved);
            }}
            className="max-w-full flex-wrap"
          >
            <ToggleGroupItem
              value="active"
              className="h-7 shrink-0 px-2 text-xs whitespace-nowrap"
            >
              <span>全部待办</span>
              <span className="font-mono text-2xs font-semibold text-muted-foreground">
                {data ? activeTotal : "—"}
              </span>
            </ToggleGroupItem>

            {filterChips.map((chip) => {
              const Icon = chip.icon;
              const active = filter === chip.id;
              const hasItems = chip.count > 0 && chip.id !== "invalid";
              return (
                <ToggleGroupItem
                  key={chip.id}
                  value={chip.id}
                  className={cn(
                    "h-7 shrink-0 px-2 text-xs whitespace-nowrap",
                    !active && hasItems && chip.tone === "fail" && "text-fail-fg hover:bg-card/60",
                    !active && hasItems && chip.tone === "warn" && "text-body hover:bg-card/60",
                  )}
                >
                  {Icon && <Icon aria-hidden className="size-3.5" />}
                  <span>{chip.label}</span>
                  <span className="font-mono text-2xs font-semibold">{data ? chip.count : "—"}</span>
                  {chip.extra}
                </ToggleGroupItem>
              );
            })}
          </ToggleGroup>

          <div className="ml-auto flex min-w-0 flex-1 items-center justify-end gap-1.5 sm:flex-none sm:gap-2">
            {isFiltered && (
              <button
                type="button"
                onClick={() => {
                  setFilter("active");
                  setSearch("");
                }}
                className="shrink-0 whitespace-nowrap rounded-md px-2 py-1 text-2xs font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              >
                显示全部
              </button>
            )}
            {(activeItems.length + invalidItems.length > 0 || keyword !== "") && (
              <div className="relative min-w-[140px] flex-1 sm:w-48 sm:flex-none md:w-60">
                <Search
                  aria-hidden
                  className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜索股票、单元、计划号或原因"
                  aria-label="搜索交易计划"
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
            <RefreshButton
              tip="立即刷新交易计划"
              aria-label="刷新交易计划"
              refreshing={overview.isRefetching}
              onRefresh={refreshAll}
            />
          </div>
        </div>

        <div className="@container min-h-0 flex-1 overflow-auto">
          {queueInitialLoading ? (
            <PlanQueueSkeleton />
          ) : visibleItems.length > 0 ? (
            <table className="w-full min-w-[700px] table-fixed border-collapse text-xs">
              <colgroup>
                <col className="w-[80px]" />
                <col className={filter === "invalid" ? "w-[76px]" : "w-[108px]"} />
                <col className="w-[152px] @[880px]:w-[180px] @[1040px]:w-[220px]" />
                <col />
                <col className="w-[84px] @[880px]:w-[132px]" />
                <col className={filter === "invalid" ? "w-[76px]" : "w-[112px]"} />
              </colgroup>
              <thead className="sticky top-0 z-20 bg-inset">
                <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:border-b [&>th]:border-border-soft [&>th]:px-2 [&>th]:font-medium [&>th:first-child]:pl-4 [&>th:last-child]:pr-4">
                  <th className="sticky left-0 z-20 bg-inset">计划号</th>
                  <th>状态</th>
                  <th>交易单元</th>
                  <th>标的与委托内容</th>
                  <th>截止</th>
                  <th>剩余</th>
                </tr>
              </thead>
              <tbody ref={queueBody}>
                {visibleItems.map((item) => (
                  <PlanRow
                    key={`${item.kind}-${item.id}`}
                    item={item}
                    now={now}
                    selected={current?.id === item.id}
                    onSelect={() => selectItem(item)}
                    unitName={unitName}
                  />
                ))}
              </tbody>
            </table>
          ) : filter === "invalid" ? (
            <EmptyState
              compact
              icon={History}
              title={keyword ? "没有匹配的失效计划" : "近期没有失效计划"}
              description="已过期、被替换或手动取消的固定计划会留档于此"
              className="min-h-full"
              action={
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setFilter("active");
                    setSearch("");
                  }}
                >
                  返回待处理计划
                </Button>
              }
            />
          ) : activeItems.length > 0 ? (
            <EmptyState
              compact
              icon={Filter}
              title="当前筛选条件下没有交易计划"
              description="切换状态标签或清空搜索关键字，即可查看全部待处理计划"
              className="min-h-full"
              action={
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setFilter("active");
                    setSearch("");
                  }}
                >
                  显示全部（{activeItems.length}）
                </Button>
              }
            />
          ) : readErrors > 0 ? (
            <EmptyState
              compact
              tone="warn"
              icon={AlertTriangle}
              title="读取失败，暂时无法确认是否有待确认计划"
              description="请确认本机服务运行正常后重新读取"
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
              title={`暂无待确认计划，但有 ${blockedServices.length} 项运行条件受限`}
              description={
                blockedServices.every((s) => s.service === "terminal" || s.service === "reconciliation")
                  ? `${blockedServices.map((s) => SERVICE[s.service]).join("、")}尚未就绪，仅影响实盘提交与核对；模拟交易无需终端，可正常运行并查看记录`
                  : `${blockedServices.map((s) => SERVICE[s.service]).join("、")}尚未就绪，请先在设置中完成插件接入与终端连接`
              }
              className="min-h-full"
              action={
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <ButtonLink to="/plugins" size="sm" variant="primary">
                    前往设置接入插件
                    <ChevronRight className="size-3" />
                  </ButtonLink>
                  <ButtonLink to="/execution" size="sm" variant="secondary">
                    查看委托记录
                  </ButtonLink>
                </div>
              }
            />
          ) : (
            <EmptyState
              tone="ok"
              icon={Check}
              title="当前没有待确认的交易计划"
              description="已授权且设为自动确认的计划会直接提交为原单；需人工确认的固定计划会实时推送至此"
              className="min-h-full"
              action={
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <ButtonLink to="/execution" size="sm" variant="secondary">
                    查看委托记录
                    <ChevronRight className="size-3" />
                  </ButtonLink>
                  <ButtonLink to="/workflows" size="sm" variant="ghost">
                    前往工作流
                  </ButtonLink>
                </div>
              }
            />
          )}
        </div>
      </section>

      {showDockedDetailPane && (
        <aside className="flex h-full w-[424px] flex-none flex-col border-l border-border-soft bg-inset p-4">
          <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
            {detailContent}
          </Card>
        </aside>
      )}

      {showCompactDetailSheet && (
        <Sheet open={compactOpen} onOpenChange={setCompactOpen}>
          <SheetContent className="flex w-[min(420px,92vw)] flex-col p-0">
            <SheetHeader className="sr-only">
              <SheetTitle>交易计划详情</SheetTitle>
              <SheetDescription>查看并确认或取消所选固定交易计划</SheetDescription>
            </SheetHeader>
            {detailContent}
          </SheetContent>
        </Sheet>
      )}
    </div>
  );
}

function PlanQueueSkeleton() {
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

function PlanRow({
  item,
  now,
  selected,
  onSelect,
  unitName,
}: {
  item: PlanItem;
  now: number;
  selected: boolean;
  onSelect: () => void;
  unitName: (id: string) => string;
}) {
  const p = item.plan;
  const left = secondsLeft(p.deadline, now);
  const urgent = item.kind === "pending" && left > 0 && left <= URGENT_SECONDS;
  const [label, tone, dot] = planBadge(p, item.kind, now);
  const isInvalid = item.kind === "invalid";

  return (
    <tr
      onClick={onSelect}
      aria-current={selected ? "true" : undefined}
      data-selected={selected ? "true" : undefined}
      className={cn(
        "group/row cursor-pointer outline-none transition-colors hover:bg-overlay/[.025] has-focus-visible:ring-2 has-focus-visible:ring-ring has-focus-visible:ring-inset [&>td]:h-14 [&>td]:border-b [&>td]:border-border-soft [&>td]:px-2 [&>td]:py-1 [&>td:first-child]:pl-4 [&>td:last-child]:pr-4",
        urgent && !selected && "[&>td]:bg-inset",
        selected && "[&>td]:bg-muted",
      )}
    >
      <td
        className={cn(
          "sticky left-0 z-10 transition-colors",
          selected
            ? "bg-muted"
            : urgent
              ? "bg-inset"
              : "bg-card group-hover/row:bg-table-row-hover",
        )}
      >
        <Tip content={`完整计划编号：${item.id}`}>
          <button
            type="button"
            className="cursor-pointer font-mono text-[11.5px] font-semibold tracking-wide text-body outline-none"
          >
            <span className="sr-only">查看计划 </span>
            {shortId(item.id, "P-")}
          </button>
        </Tip>
      </td>
      <td>
        <Badge tone={tone} dot={dot}>
          {label}
        </Badge>
      </td>
      <td className="truncate text-body">
        <span className="inline-flex max-w-full items-center gap-1.5">
          <EnvironmentPill environment={p.environment} muted={isInvalid} />
          <span className="truncate" title={unitName(p.position.unit_id)}>
            {unitName(p.position.unit_id)}
          </span>
        </span>
      </td>
      <td className="truncate">
        <span className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
          <SidePill side={p.side} muted={isInvalid} />
          <span className={isInvalid ? "text-body" : "text-foreground"}>
            <SecurityLabel security={p.position.security} />
          </span>
          <span className="text-body">· {shares(p.shares)} 股</span>
        </span>
        <span className="mt-0.5 block truncate text-2xs text-muted-foreground">
          {item.kind === "pending" ? (
            <>
              限价 <span className="font-mono text-body">{formatPrice(p.limit_price, p.position.security)}</span>{" "}
              <span className="text-faint">·</span> 预估费用{" "}
              <span className="font-mono text-body">{yuan(p.estimated_fee)}</span> 元
            </>
          ) : (
            planNote(p, item.kind, now)
          )}
        </span>
      </td>
      <td className="font-mono text-body">
        <div>{deadlineText(p.deadline, now)}</div>
        {p.deadline_reason && <div className="font-sans text-2xs text-faint">{p.deadline_reason}</div>}
      </td>
      <td>
        {isInvalid || item.kind === "submitted" || item.kind === "preview" ? (
          <span className="text-2xs text-faint">{isInvalid && left <= 0 ? "已到期" : "—"}</span>
        ) : (
          <span
            className={cn(
              "inline-flex h-[22px] items-center gap-1 rounded-[5px] border px-1.5 font-mono text-2xs font-semibold whitespace-nowrap",
              urgent
                ? "border-destructive/35 bg-muted text-fail-fg"
                : left > 0
                  ? "border-border-soft bg-muted text-body"
                  : "bg-overlay/[.025] font-sans font-medium text-faint",
            )}
          >
            {left > 0 && <Clock aria-hidden className="size-3 flex-none" />}
            {left > 0 ? countdown(left) : "已到期"}
          </span>
        )}
      </td>
    </tr>
  );
}
