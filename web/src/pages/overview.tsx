/**
 * 总览默认首页（`#/`、`#/overview`）：
 * - 顶部 4 项实盘资产指标（严格仅取真实证券账户，未连接或数值未知时显式标注，绝不渲染为 0）；
 * - 中部 4 项全范围工作状态统计（运行中工作流、待确认计划、未完成委托、异常事项），点击直达对应业务页并选中核对范围；
 * - 下半区为可按全部/实盘/模拟筛选的活跃交易单元表与最近成交列表，未连接终端时仍可完整查看虚拟单元与模拟成交。
 */
import {
  AlertTriangle,
  ArrowUpRight,
  Clock,
  Layers,
  Pause,
  Play,
  Receipt,
  RefreshCw,
  Send,
  Wallet,
  Workflow as WorkflowIcon,
  type LucideIcon,
} from "lucide-react";

import { api, type OverviewFill, type OverviewUnit, type TradingEnvironment, type Workflow } from "@/api/resources";
import { EnvironmentFilterControl } from "@/components/environment-filter";
import { SecurityLabel } from "@/components/security-label";
import { EnvironmentPill } from "@/components/environment-pill";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button, ButtonLink } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { CountBadge } from "@/components/ui/count-badge";
import { EmptyState } from "@/components/ui/empty-state";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Skeleton } from "@/components/ui/skeleton";
import { Tip } from "@/components/ui/tooltip";
import { useEnvironmentFilter } from "@/hooks/use-environment-filter";
import { usePoll } from "@/hooks/use-poll";
import { useRoute } from "@/hooks/use-route";
import { useWorkflowQuickControl } from "@/hooks/use-workflow-quick-control";
import { isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/lib/decimal";
import { beijingDateTime, decimal, shares, shortId, yuan } from "@/lib/format";
import { SIDE } from "@/lib/labels";
import { cn } from "@/lib/utils";
import { rankWorkflows, useWorkflowPrefs } from "@/lib/workflow-prefs";
import { workflowScheduleState, workflowSubmissionSummary, type SubmissionSummary } from "@/lib/workflow-summary";

const OVERVIEW_CHANGES = {
  topics: ["account", "plans", "orders", "workflows", "runs", "status"],
} as const;

async function loadActiveWorkflows(signal: AbortSignal) {
  const first = await api.workflows({ limit: 200 }, signal);
  const items = [...first.items];
  while (items.length < first.total) {
    const next = await api.workflows({ limit: 200, offset: items.length }, signal);
    if (!next.items.length) break;
    items.push(...next.items);
  }
  return { ...first, items };
}

function permButtonClass(summary: SubmissionSummary): string {
  if (summary.level === "all") return "border-ok/25 bg-ok/10 text-ok-fg hover:bg-ok/16";
  if (summary.level === "partial") return "border-warn/30 bg-warn/10 text-warn-fg hover:bg-warn/16";
  return "border-border-soft bg-inset/80 text-faint hover:border-border hover:text-muted-foreground";
}

function pnlToneClass(value: string): string {
  if (!isNonZeroDecimal(value)) return "text-muted-foreground";
  return isPositiveDecimal(value) ? "text-buy-fg" : "text-sell-fg";
}

export function OverviewPage() {
  const route = useRoute();
  const { filter, environment, setFilter } = useEnvironmentFilter(route.filterEnv);
  const { pinnedIds, recentIds } = useWorkflowPrefs();
  const overview = usePoll(
    (signal) => api.overview(environment ? { environment } : undefined, signal),
    [environment],
    OVERVIEW_CHANGES,
  );
  const workflows = usePoll((signal) => loadActiveWorkflows(signal), [], { topics: ["workflows"] });
  const workflowControl = useWorkflowQuickControl(() => {
    workflows.refresh();
    overview.refresh();
  });

  const data = overview.data;
  const live = data?.live_account;
  const counts = data?.counts;
  const units = data?.units ?? [];
  const recentFills = data?.recent_fills ?? [];
  const initialLoading = overview.loading && !data;
  const activeWorkflows = rankWorkflows(
    (workflows.data?.items ?? []).filter((w) => !w.archived),
    pinnedIds,
    recentIds,
  );
  const workflowsLoading = workflows.loading && !workflows.data;

  const liveMetrics = live
    ? [
        {
          id: "total_asset",
          label: "实盘总资产",
          value: live.total_asset,
          reason: live.total_asset_reason,
          signed: false,
        },
        {
          id: "available_cash",
          label: "可用资金",
          value: live.available_cash,
          reason: live.available_cash_reason,
          signed: false,
        },
        {
          id: "market_value",
          label: "持仓市值",
          value: live.market_value,
          reason: live.market_value_reason,
          signed: false,
        },
        {
          id: "daily_pnl",
          label: "当日盈亏",
          value: live.daily_pnl,
          reason: live.daily_pnl_reason,
          signed: true,
        },
      ]
    : [];

  const workCards: {
    id: string;
    label: string;
    href: string;
    count: number | undefined;
    detail: string;
    icon: LucideIcon;
    highlight?: "warn" | "live";
  }[] = [
    {
      id: "running_workflows",
      label: "运行中工作流",
      href: "#/workflows?status=running",
      count: counts?.running_workflows,
      detail: counts ? `共 ${counts.active_workflows} 个未归档工作流` : "读取中…",
      icon: WorkflowIcon,
    },
    {
      id: "pending_plans",
      label: "待确认计划",
      href: "#/pending?env=all&filter=pending",
      count: counts?.pending_plans,
      detail: "跨实盘与模拟全部待确认",
      icon: Clock,
      highlight: (counts?.pending_plans ?? 0) > 0 ? "warn" : undefined,
    },
    {
      id: "open_orders",
      label: "未完成委托",
      href: "#/execution?env=all&open=true",
      count: counts?.open_orders,
      detail: "跟踪中与待补证据原单",
      icon: Send,
      highlight: (counts?.open_orders ?? 0) > 0 ? "live" : undefined,
    },
    {
      id: "anomalies",
      label: "异常事项",
      href: "#/pending?env=all&filter=attention",
      count: counts?.anomalies,
      detail: counts
        ? counts.anomalies > 0
          ? `未知 ${counts.unknown_orders} · 补证据 ${counts.evidence_orders} · 失败 ${counts.failed_runs + counts.timed_out_runs}`
          : "无未知原单、待补证据或当日失败轮次"
        : "读取中…",
      icon: AlertTriangle,
      highlight: (counts?.anomalies ?? 0) > 0 ? "warn" : undefined,
    },
  ];

  return (
    <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-4 px-4 py-4 sm:px-5">
      {overview.error && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          action={
            <Button size="sm" variant="secondary" onClick={() => void overview.reload()}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          总览数据读取失败（{overview.error.problem.message}），
          {data ? "当前展示上次成功快照。" : "请确认本机服务正常运行后重试。"}
        </Banner>
      )}

      {/* 1. 实盘账户四项资产指标（严格仅真实账户，绝不混入虚拟单元或把未知显示为 0） */}
      <section aria-label="实盘账户资产">
        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                <Wallet aria-hidden className="size-4 text-muted-foreground" />
                <span>实盘账户资产</span>
                {live && (
                  <Badge tone={live.connected ? "ok" : "warn"} dot>
                    {live.connected ? "已连接" : "未连接"}
                  </Badge>
                )}
              </>
            }
            hint={
              live?.connected
                ? live.snapshot_received_at
                  ? `仅统计真实证券账户，不含虚拟单元 · 基准快照 ${beijingDateTime(live.snapshot_received_at)}`
                  : "仅统计真实证券账户，不含虚拟单元"
                : "仅统计真实证券账户，不含虚拟单元；未连接终端时虚拟单元与模拟成交照常可用"
            }
            aside={
              <div className="flex flex-wrap items-center gap-2">
                {live && !live.connected && (
                  <ButtonLink href="#/plugins" size="sm" variant="secondary" className="gap-1">
                    终端接入设置
                    <ArrowUpRight className="size-3" />
                  </ButtonLink>
                )}
                <ButtonLink href="#/units" size="sm" variant="ghost" className="gap-1">
                  账户账本
                  <ArrowUpRight className="size-3" />
                </ButtonLink>
                <RefreshButton
                  tip="刷新总览数据"
                  aria-label="刷新总览"
                  refreshing={overview.refreshing}
                  onRefresh={() => overview.reload()}
                />
              </div>
            }
          />

          {live && !live.connected && (
            <Banner tone="warn" variant="strip" className="border-t-0 px-4 py-2 text-xs">
              <span>
                实盘账户未连接（{live.status_reason ?? "请前往设置连接终端并刷新核对"}），以下实盘指标暂不可用；下方虚拟交易单元与模拟成交可正常查看。
              </span>
            </Banner>
          )}

          {live && live.connected && live.status_reason && (
            <Banner tone="warn" variant="strip" className="border-t-0 px-4 py-2 text-xs">
              <span>实盘核对提示：{live.status_reason}</span>
            </Banner>
          )}

          {initialLoading ? (
            <div className="grid grid-cols-2 divide-y divide-border-soft sm:grid-cols-4 sm:divide-x sm:divide-y-0">
              {Array.from({ length: 4 }, (_, idx) => (
                <div key={idx} className="space-y-2 px-4 py-3.5 sm:px-5">
                  <Skeleton className="h-3.5 w-20" />
                  <Skeleton className="h-7 w-32" />
                  <Skeleton className="h-3 w-24" />
                </div>
              ))}
            </div>
          ) : live ? (
            <div className="grid grid-cols-2 divide-y divide-border-soft sm:grid-cols-4 sm:divide-x sm:divide-y-0">
              {liveMetrics.map((metric) => {
                const known = metric.value !== null && metric.value !== undefined;
                const formatted = known
                  ? metric.signed
                    ? signedYuan(metric.value!)
                    : yuan(metric.value!)
                  : "—";
                const unavailableTag = !live.connected ? "未连接" : "未知";
                return (
                  <div key={metric.id} className="flex flex-col gap-1 px-4 py-3.5 sm:px-5">
                    <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                      <span>{metric.label}</span>
                      {!known && <Badge tone={!live.connected ? "warn" : "mute"}>{unavailableTag}</Badge>}
                    </div>
                    <div className="mt-0.5 flex items-baseline gap-1.5">
                      <span
                        className={cn(
                          "font-mono text-xl leading-none font-semibold tracking-tight tabular-nums",
                          !known
                            ? "text-faint"
                            : metric.signed
                              ? pnlToneClass(metric.value!)
                              : "text-foreground",
                        )}
                      >
                        {formatted}
                      </span>
                      {known && <span className="text-2xs text-faint">元</span>}
                    </div>
                    <p className="truncate text-2xs text-faint" title={metric.reason ?? undefined}>
                      {known ? "真实账户口径" : (metric.reason ?? `${unavailableTag}，不以 0 替代`)}
                    </p>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="px-4 py-6 text-center text-xs text-muted-foreground">暂无法读取实盘账户资产</div>
          )}
        </Card>
      </section>

      {/* 2. 四项全范围工作状态统计（可点击直达并核对） */}
      <section aria-label="工作状态统计" className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {workCards.map((card) => {
          const Icon = card.icon;
          return (
            <a
              key={card.id}
              href={card.href}
              className={cn(
                "group flex flex-col justify-between gap-2 rounded-xl border bg-card px-4 py-3.5 transition-[border-color,background-color,box-shadow] duration-150 hover:border-input hover:bg-accent/35 hover:shadow-control focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                "border-border",
              )}
            >
              <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                <span className="inline-flex items-center gap-1.5 font-medium text-body">
                  <Icon
                    aria-hidden
                    className={cn(
                      "size-3.5",
                      card.highlight === "warn"
                        ? "text-warn"
                        : card.highlight === "live"
                          ? "text-info"
                          : "text-muted-foreground",
                    )}
                  />
                  {card.label}
                </span>
                <ArrowUpRight
                  aria-hidden
                  className="size-3.5 text-faint transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-foreground"
                />
              </div>
              <div className="flex items-baseline justify-between gap-2">
                {initialLoading ? (
                  <Skeleton className="h-7 w-12" />
                ) : (
                  <span
                    className={cn(
                      "font-mono text-2xl leading-none font-semibold tracking-tight tabular-nums text-foreground",
                    )}
                  >
                    {card.count ?? "—"}
                  </span>
                )}
              </div>
              <span className="truncate text-2xs text-faint">{card.detail}</span>
            </a>
          );
        })}
      </section>

      {/* 3. 活跃工作流调度与提交许可快览（免点进即可查看与就地快控） */}
      <section aria-label="工作流调度与提交许可">
        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                <WorkflowIcon aria-hidden className="size-4 text-muted-foreground" />
                <span>工作流调度与提交许可</span>
                {workflows.data && <CountBadge value={activeWorkflows.length} />}
              </>
            }
            hint="一屏核对各活跃工作流的调度与实盘/模拟提交许可；点名称直达画布，点许可徽标可就地切换（允许提交须确认）"
            aside={
              <ButtonLink href="#/workflows" size="sm" variant="ghost" className="gap-1">
                策略编排
                <ArrowUpRight className="size-3" />
              </ButtonLink>
            }
          />

          <div className="overflow-x-auto">
            {workflowsLoading ? (
              <div className="flex flex-col gap-2.5 p-4">
                <Skeleton className="h-9 w-full" />
                <Skeleton className="h-9 w-5/6" />
              </div>
            ) : workflows.error && !workflows.data ? (
              <div className="p-4">
                <Banner
                  tone="warn"
                  variant="inline"
                  action={
                    <Button size="sm" variant="secondary" onClick={() => void workflows.reload()}>
                      <RefreshCw />
                      重试读取
                    </Button>
                  }
                >
                  工作流列表读取失败（{workflows.error.problem.message}）
                </Banner>
              </div>
            ) : activeWorkflows.length > 0 ? (
              <table className="w-full border-collapse text-xs">
                <thead className="border-b border-border-soft bg-inset/60">
                  <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:px-3.5 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
                    <th>工作流</th>
                    <th>调度状态</th>
                    <th>实盘许可</th>
                    <th>模拟许可</th>
                    <th className="text-right">快捷操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-soft">
                  {activeWorkflows.map((wf) => (
                    <WorkflowOverviewRow
                      key={wf.workflow_id}
                      workflow={wf}
                      busy={workflowControl.busyId === wf.workflow_id}
                      onToggleSchedule={() => void workflowControl.toggleSchedule(wf)}
                      onRequestAuthorize={(env, next) => workflowControl.requestAuthorize(wf, env, next)}
                    />
                  ))}
                </tbody>
              </table>
            ) : (
              <EmptyState
                compact
                icon={WorkflowIcon}
                title="暂无活跃工作流"
                description="前往策略编排新建工作流后，可在这里一屏核对调度状态与实盘/模拟提交许可"
                action={
                  <ButtonLink href="#/workflows" size="sm" variant="primary" className="gap-1">
                    前往策略编排
                    <ArrowUpRight className="size-3" />
                  </ButtonLink>
                }
              />
            )}
          </div>
        </Card>
      </section>

      {/* 4. 可筛选活跃交易单元表（与单元管理页相同范围数据一致） */}
      <section aria-label="交易单元表现">
        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                <Layers aria-hidden className="size-4 text-muted-foreground" />
                <span>交易单元</span>
                {data && <CountBadge value={data.units_total} />}
              </>
            }
            hint="展示活跃单元资产与交易盈亏（虚拟单元排除资金增减），与单元管理页同范围一致"
            aside={
              <div className="flex flex-wrap items-center gap-2">
                <EnvironmentFilterControl value={filter} onChange={setFilter} size="compact" />
                <ButtonLink href="#/units" size="sm" variant="ghost" className="gap-1">
                  管理单元
                  <ArrowUpRight className="size-3" />
                </ButtonLink>
              </div>
            }
          />

          <div className="overflow-x-auto">
            {initialLoading ? (
              <div className="flex flex-col gap-2.5 p-4">
                <Skeleton className="h-9 w-full" />
                <Skeleton className="h-9 w-full" />
                <Skeleton className="h-9 w-5/6" />
              </div>
            ) : units.length > 0 ? (
              <table className="w-full border-collapse text-xs">
                <thead className="border-b border-border-soft bg-inset/60">
                  <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:px-3.5 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
                    <th>名称</th>
                    <th>类型</th>
                    <th className="text-right">总资产（元）</th>
                    <th className="text-right">可用资金（元）</th>
                    <th className="text-right">持仓数</th>
                    <th className="text-right">盈亏（元）</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-soft">
                  {units.map((unit) => (
                    <UnitOverviewRow key={unit.unit_id} unit={unit} />
                  ))}
                </tbody>
              </table>
            ) : filter !== "all" ? (
              <EmptyState
                compact
                icon={Layers}
                title={`当前筛选下没有${filter === "live" ? "实盘" : "模拟"}交易单元`}
                description="切换筛选条件查看其他类型单元，或前往单元管理页新建"
                action={
                  <div className="flex flex-wrap items-center justify-center gap-2">
                    <Button size="sm" variant="secondary" onClick={() => setFilter("all")}>
                      显示全部单元
                    </Button>
                    <ButtonLink href="#/units" size="sm" variant="ghost">
                      管理单元
                    </ButtonLink>
                  </div>
                }
              />
            ) : (
              <EmptyState
                compact
                icon={Layers}
                title="暂无活跃交易单元"
                description="可前往交易单元页创建实盘或虚拟交易单元，无需连接终端即可开始模拟交易"
                action={
                  <ButtonLink href="#/units" size="sm" variant="primary" className="gap-1">
                    前往创建单元
                    <ArrowUpRight className="size-3" />
                  </ButtonLink>
                }
              />
            )}
          </div>
        </Card>
      </section>

      {/* 4. 最近成交列表（带「查看全部」跳转至全局成交记录页） */}
      <section aria-label="最近成交">
        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                <Receipt aria-hidden className="size-4 text-muted-foreground" />
                <span>最近成交</span>
                {data && <CountBadge value={data.fills_total} />}
              </>
            }
            hint="按入账倒序展示工作台最近成交（实盘与模拟分开标识）"
            aside={
              <ButtonLink href="#/fills" size="sm" variant="ghost" className="gap-1">
                查看全部
                <ArrowUpRight className="size-3" />
              </ButtonLink>
            }
          />

          <div className="overflow-x-auto">
            {initialLoading ? (
              <div className="flex flex-col gap-2.5 p-4">
                <Skeleton className="h-9 w-full" />
                <Skeleton className="h-9 w-full" />
                <Skeleton className="h-9 w-5/6" />
              </div>
            ) : recentFills.length > 0 ? (
              <table className="w-full border-collapse text-xs">
                <thead className="border-b border-border-soft bg-inset/60">
                  <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:px-3.5 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
                    <th>时间</th>
                    <th>单元</th>
                    <th>类型</th>
                    <th>证券</th>
                    <th>方向</th>
                    <th className="text-right">价格（元）</th>
                    <th className="text-right">数量（股）</th>
                    <th className="text-right">追溯</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-soft">
                  {recentFills.map((fill) => (
                    <RecentFillRow key={fill.fill_id} fill={fill} />
                  ))}
                </tbody>
              </table>
            ) : (
              <EmptyState
                compact
                icon={Receipt}
                title="暂无成交记录"
                description="实盘核对入账或模拟按实时行情撮合成交后，最近成交将汇总显示于此"
                action={
                  <ButtonLink href="#/fills" size="sm" variant="secondary" className="gap-1">
                    查看成交记录页
                    <ArrowUpRight className="size-3" />
                  </ButtonLink>
                }
              />
            )}
          </div>
        </Card>
      </section>
      {workflowControl.confirmDialog}
    </div>
  );
}

function WorkflowOverviewRow({
  workflow,
  busy,
  onToggleSchedule,
  onRequestAuthorize,
}: {
  workflow: Workflow;
  busy: boolean;
  onToggleSchedule: () => void;
  onRequestAuthorize: (environment: TradingEnvironment, next: boolean) => void;
}) {
  const [sched, schedTone] = workflowScheduleState(workflow);
  const live = workflowSubmissionSummary(workflow, "live");
  const sim = workflowSubmissionSummary(workflow, "simulated");
  const hasEntries = (workflow.entry_count ?? 0) > 0;
  const liveAllowNext = live.level !== "all";
  const simAllowNext = sim.level !== "all";

  return (
    <tr className="transition-colors hover:bg-overlay/[.02] [&>td]:px-3.5 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5">
      <td>
        <div className="flex min-w-0 items-center gap-2">
          <a
            href={`#/workflows/${encodeURIComponent(workflow.workflow_id)}`}
            className="truncate font-medium text-foreground transition-colors hover:underline"
          >
            {workflow.name}
          </a>
          <span className="flex-none font-mono text-2xs text-faint tabular-nums">
            {workflow.entry_count ?? 0} 入口
          </span>
        </div>
      </td>
      <td className="whitespace-nowrap">
        <Badge tone={schedTone} dot={schedTone !== "mute"}>
          {sched}
        </Badge>
      </td>
      <td className="whitespace-nowrap">
        <Tip
          content={
            hasEntries
              ? liveAllowNext
                ? "点击允许全部入口实盘提交（需确认）"
                : "点击立即禁止全部入口实盘提交"
              : "当前无触发入口，请在编辑图添加入口"
          }
        >
          <button
            type="button"
            disabled={!hasEntries || busy}
            aria-label={`${workflow.name} 实盘许可：${live.label}`}
            onClick={() => onRequestAuthorize("live", liveAllowNext)}
            className={cn(
              "inline-flex h-6 cursor-pointer items-center rounded-md border px-2 font-mono text-2xs leading-none transition-colors tabular-nums disabled:cursor-default disabled:opacity-60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
              permButtonClass(live),
            )}
          >
            {live.label}
          </button>
        </Tip>
      </td>
      <td className="whitespace-nowrap">
        <Tip
          content={
            hasEntries
              ? simAllowNext
                ? "点击允许全部入口模拟提交（需确认）"
                : "点击立即禁止全部入口模拟提交"
              : "当前无触发入口，请在编辑图添加入口"
          }
        >
          <button
            type="button"
            disabled={!hasEntries || busy}
            aria-label={`${workflow.name} 模拟许可：${sim.label}`}
            onClick={() => onRequestAuthorize("simulated", simAllowNext)}
            className={cn(
              "inline-flex h-6 cursor-pointer items-center rounded-md border px-2 font-mono text-2xs leading-none transition-colors tabular-nums disabled:cursor-default disabled:opacity-60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
              permButtonClass(sim),
            )}
          >
            {sim.label}
          </button>
        </Tip>
      </td>
      <td className="text-right whitespace-nowrap">
        <div className="inline-flex items-center gap-1.5">
          <Button
            size="sm"
            variant="ghost"
            disabled={busy}
            className="h-6 px-2 text-2xs"
            onClick={onToggleSchedule}
          >
            {workflow.paused ? <Play className="size-3" /> : <Pause className="size-3" />}
            {workflow.paused ? "恢复调度" : "暂停调度"}
          </Button>
          <a
            href={`#/workflows/${encodeURIComponent(workflow.workflow_id)}`}
            className="inline-flex h-6 items-center gap-0.5 rounded-md px-1.5 text-2xs text-muted-foreground transition-colors hover:bg-overlay/[.045] hover:text-foreground"
          >
            画布
            <ArrowUpRight className="size-3" />
          </a>
        </div>
      </td>
    </tr>
  );
}

function UnitOverviewRow({ unit }: { unit: OverviewUnit }) {
  const assetKnown = unit.total_asset !== null && unit.total_asset !== undefined;
  const pnlKnown = unit.pnl !== null && unit.pnl !== undefined;
  return (
    <tr className="transition-colors hover:bg-overlay/[.02] [&>td]:px-3.5 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5">
      <td>
        <div className="flex flex-wrap items-center gap-1.5">
          <a
            href={`#/units/${encodeURIComponent(unit.unit_id)}`}
            className="font-medium text-foreground transition-colors hover:text-foreground hover:underline"
          >
            {unit.name}
          </a>
          {unit.has_blockers && <Badge tone="warn">受阻</Badge>}
          {unit.submission_paused && <Badge tone="mute">已暂停</Badge>}
        </div>
      </td>
      <td className="whitespace-nowrap">
        <EnvironmentPill environment={unit.environment} />
      </td>
      <td className="text-right font-mono tabular-nums">
        {assetKnown ? (
          <span className="font-medium text-foreground">{yuan(unit.total_asset)}</span>
        ) : (
          <Tip content={unit.valuation_reason ?? "缺少有效现价，无法计算总资产"}>
            <span className="inline-flex items-center gap-1 text-faint">
              <span>—</span>
              <Badge tone="mute">未知</Badge>
            </span>
          </Tip>
        )}
      </td>
      <td className="text-right font-mono tabular-nums text-body">{yuan(unit.available_cash)}</td>
      <td className="text-right font-mono tabular-nums text-body">
        <span className="font-medium text-foreground">{unit.position_count}</span>
        <span className="ml-0.5 text-2xs text-faint">只</span>
      </td>
      <td className="text-right font-mono tabular-nums">
        {pnlKnown ? (
          <span className={cn("font-medium", pnlToneClass(unit.pnl!))}>{signedYuan(unit.pnl!)}</span>
        ) : (
          <Tip content={unit.valuation_reason ?? "缺少有效现价，无法计算持仓盈亏"}>
            <span className="inline-flex items-center gap-1 text-faint">
              <span>—</span>
              <Badge tone="mute">未知</Badge>
            </span>
          </Tip>
        )}
      </td>
    </tr>
  );
}

function RecentFillRow({ fill }: { fill: OverviewFill }) {
  return (
    <tr className="transition-colors hover:bg-overlay/[.02] [&>td]:px-3.5 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5">
      <td className="whitespace-nowrap font-mono text-body">
        {fill.filled_at ? beijingDateTime(fill.filled_at) : fill.trading_date}
      </td>
      <td>
        <a
          href={`#/units/${encodeURIComponent(fill.unit_id)}`}
          className="font-medium text-foreground transition-colors hover:text-foreground hover:underline"
        >
          {fill.unit_name}
        </a>
      </td>
      <td className="whitespace-nowrap">
        <EnvironmentPill environment={fill.environment} />
      </td>
      <td className="whitespace-nowrap text-foreground">
        <SecurityLabel security={fill.security} />
      </td>
      <td className="whitespace-nowrap">
        <span
          className={cn(
            "inline-flex h-[18px] items-center rounded border px-1.5 text-2xs font-semibold",
            "border-border-soft bg-muted",
            fill.side === "buy" ? "text-buy-fg" : "text-sell-fg",
          )}
        >
          {SIDE[fill.side]}
        </span>
      </td>
      <td className="text-right font-mono tabular-nums text-body">{decimal(fill.price)}</td>
      <td className="text-right font-mono tabular-nums font-medium text-foreground">{shares(fill.shares)}</td>
      <td className="text-right whitespace-nowrap">
        <a
          href={`#/execution/orders/${encodeURIComponent(fill.order_id)}`}
          className="inline-flex items-center gap-0.5 font-mono text-2xs text-foreground hover:underline"
        >
          {shortId(fill.order_id, "O-")}
          <ArrowUpRight className="size-3" />
        </a>
      </td>
    </tr>
  );
}
