/**
 * 总览交易数据分析看板（`#/`、`#/overview`）：
 * - 顶部控制与待办脉搏条：全站环境筛选（全部/实盘/模拟）+ 时间范围（近 7 天/30 天/90 天/全部）+ 紧凑 4 项运行状态胶囊；
 * - 第一层：5 项核心交易绩效 KPI（综合总收益、平仓胜率、每笔均收益、盈亏比、交易笔数与费用）；
 * - 第二层：12 栅格非对称主视觉（左 8 列交互式收益曲线/每日盈亏柱图，右 4 列风险与效率剖析清单）；
 * - 第三层：分段切换明细分析区（历史买入收益追踪 | 每笔平仓收益明细 | 单元与标的归因排行），关联单元与原单支持右侧抽屉速览。
 */
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  BarChart3,
  Clock,
  Layers,
  Receipt,
  Send,
  TrendingUp,
  Workflow as WorkflowIcon,
} from "lucide-react";
import { useMemo, useState } from "react";

import {
  api,
  type OverviewBuyPerformance,
  type OverviewClosedTrade,
  type OverviewRange,
  type OverviewSecurityPerformance,
  type OverviewUnitPerformance,
} from "@/api/resources";
import { EnvironmentFilterControl } from "@/components/environment-filter";
import { EnvironmentPill } from "@/components/environment-pill";
import { PnlChart, type PnlChartMode } from "@/components/pnl-chart";
import { PeekLink } from "@/components/quick-peek";
import { SecurityLabel } from "@/components/security-label";
import { Badge } from "@/components/ui/badge";
import { ErrorBanner } from "@/components/ui/banner";
import { ButtonLink } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { CountBadge } from "@/components/ui/count-badge";
import { EmptyState } from "@/components/ui/empty-state";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusDot } from "@/components/ui/status-dot";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { useEnvironmentFilter } from "@/hooks/use-environment-filter";
import { usePoll } from "@/hooks/use-poll";
import { useRoute } from "@/hooks/use-route";
import { compareDecimal, isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/lib/decimal";
import { decimal, shares, shortId, yuan } from "@/lib/format";
import { navigationSnapshot } from "@/lib/navigation";
import { withFrom } from "@/lib/return-link";
import { cn } from "@/lib/utils";

const OVERVIEW_CHANGES = {
  topics: ["account", "plans", "orders", "workflows", "runs", "status"],
} as const;

const RANGE_OPTIONS: { value: OverviewRange; label: string }[] = [
  { value: "7d", label: "近 7 天" },
  { value: "30d", label: "近 30 天" },
  { value: "90d", label: "近 90 天" },
  { value: "all", label: "全部" },
];

type DetailTab = "buys" | "closed" | "attribution";
type BuyStatusFilter = "all" | "open" | "closed";
type BuySortKey = "date" | "pnl" | "pct";
type ClosedSortKey = "date" | "best" | "worst";

function fromOverview(href: string): string {
  const current = navigationSnapshot();
  return withFrom(href, current && current !== "#" ? current : "#/overview");
}

function pnlToneClass(value: string | null | undefined): string {
  if (!value || !isNonZeroDecimal(value)) return "text-muted-foreground";
  return isPositiveDecimal(value) ? "text-buy-fg" : "text-sell-fg";
}

function signedPct(value: string): string {
  const trimmed = value.trim();
  const formatted = decimal(trimmed, 2);
  if (!isNonZeroDecimal(trimmed)) return `${formatted}%`;
  return trimmed.startsWith("-") ? `${formatted}%` : `+${formatted}%`;
}

function buyStatusBadge(status: OverviewBuyPerformance["status"]): { label: string; tone: "live" | "warn" | "mute" } {
  if (status === "open") return { label: "持仓中", tone: "live" };
  if (status === "partial") return { label: "部分卖出", tone: "warn" };
  return { label: "已清仓", tone: "mute" };
}

export function OverviewPage() {
  const route = useRoute();
  const { filter, environment, setFilter } = useEnvironmentFilter(route.filterEnv);
  const [range, setRange] = useState<OverviewRange>("all");
  const [chartMode, setChartMode] = useState<PnlChartMode>("cumulative");
  const [detailTab, setDetailTab] = useState<DetailTab>("buys");
  const [buyStatus, setBuyStatus] = useState<BuyStatusFilter>("all");
  const [buySort, setBuySort] = useState<BuySortKey>("date");
  const [closedSort, setClosedSort] = useState<ClosedSortKey>("date");

  const overview = usePoll(
    (signal) => api.overview({ ...(environment ? { environment } : {}), range }, signal),
    [environment, range],
    OVERVIEW_CHANGES,
  );

  const data = overview.data;
  const counts = data?.counts;
  const summary = data?.summary;
  const curve = data?.equity_curve ?? [];
  const rawBuys = data?.buy_records ?? [];
  const rawClosed = data?.closed_trades ?? [];
  const unitStats = data?.unit_stats ?? [];
  const securityStats = data?.security_stats ?? [];
  const initialLoading = overview.loading && !data;

  const buys = useMemo(() => {
    const filtered =
      buyStatus === "all"
        ? rawBuys
        : buyStatus === "closed"
          ? rawBuys.filter((b) => b.status === "closed")
          : rawBuys.filter((b) => b.status !== "closed");
    const list = [...filtered];
    if (buySort === "date") return list;
    list.sort((a, b) => {
      const av = buySort === "pnl" ? a.total_pnl : a.return_pct;
      const bv = buySort === "pnl" ? b.total_pnl : b.return_pct;
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      return compareDecimal(bv, av);
    });
    return list;
  }, [rawBuys, buyStatus, buySort]);

  const closedTrades = useMemo(() => {
    const list = [...rawClosed];
    if (closedSort === "date") return list;
    list.sort((a, b) =>
      closedSort === "best"
        ? compareDecimal(b.realized_pnl, a.realized_pnl)
        : compareDecimal(a.realized_pnl, b.realized_pnl),
    );
    return list;
  }, [rawClosed, closedSort]);

  const winRatio =
    summary && summary.sell_count > 0 ? Math.round((summary.win_count / summary.sell_count) * 100) : 0;
  const lossRatio =
    summary && summary.sell_count > 0 ? Math.round((summary.loss_count / summary.sell_count) * 100) : 0;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-4 py-4 sm:px-6 sm:py-5">
      {overview.error && <ErrorBanner error={overview.error} />}

      {/* 0. 单行控制与待办脉搏栏 */}
      <section
        aria-label="分析筛选与运行脉搏"
        className="flex flex-wrap items-center justify-between gap-2.5"
      >
        <div className="flex flex-wrap items-center gap-2">
          <EnvironmentFilterControl value={filter} onChange={setFilter} size="compact" />
          <ToggleGroup
            value={[range]}
            onValueChange={(next) => {
              const picked = next[0] as OverviewRange | undefined;
              if (picked) setRange(picked);
            }}
            aria-label="统计时间范围"
          >
            {RANGE_OPTIONS.map((opt) => (
              <ToggleGroupItem key={opt.value} value={opt.value} className="h-7 px-2.5 text-xs">
                {opt.label}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </div>

        <nav aria-label="运行脉搏快捷入口" className="flex flex-wrap items-center gap-1.5">
          <PulsePill
            href={fromOverview("#/workflows?status=running")}
            icon={WorkflowIcon}
            label="运行工作流"
            count={counts?.running_workflows}
          />
          <PulsePill
            href={fromOverview("#/pending?filter=pending")}
            icon={Clock}
            label="待确认"
            count={counts?.pending_plans}
            tone={counts && counts.pending_plans > 0 ? "warn" : undefined}
          />
          <PulsePill
            href={fromOverview("#/execution?open=true")}
            icon={Send}
            label="在途委托"
            count={counts?.open_orders}
          />
          <PulsePill
            href={fromOverview("#/pending?filter=attention")}
            icon={AlertTriangle}
            label="异常"
            count={counts?.anomalies}
            tone={counts && counts.anomalies > 0 ? "warn" : undefined}
          />
          <RefreshButton
            tip="刷新分析看板"
            aria-label="刷新分析看板"
            refreshing={overview.refreshing}
            onRefresh={() => overview.reload()}
          />
        </nav>
      </section>

      {/* 1. 核心交易绩效 5 项 KPI 条 */}
      <section aria-label="核心交易绩效">
        <Card className="overflow-hidden">
          {initialLoading ? (
            <div className="grid grid-cols-2 divide-y divide-border-soft sm:grid-cols-3 lg:grid-cols-5 lg:divide-x lg:divide-y-0">
              {Array.from({ length: 5 }, (_, idx) => (
                <div key={idx} className="space-y-2 px-4 py-3.5 sm:px-5">
                  <Skeleton className="h-3.5 w-20" />
                  <Skeleton className="h-7 w-28" />
                  <Skeleton className="h-3 w-24" />
                </div>
              ))}
            </div>
          ) : summary ? (
            <div className="grid grid-cols-2 divide-y divide-border-soft sm:grid-cols-3 lg:grid-cols-5 lg:divide-x lg:divide-y-0">
              {/* KPI 1: 综合总收益 */}
              <div className="flex flex-col gap-1 px-4 py-3.5 sm:px-5">
                <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                  <span>综合净收益</span>
                  {summary.total_pnl == null && <Badge tone="warn">浮盈未知</Badge>}
                </div>
                <div className="mt-0.5 flex items-baseline gap-1.5">
                  <span
                    className={cn(
                      "font-mono text-xl leading-none font-semibold tracking-tight tabular-nums",
                      summary.total_pnl != null ? pnlToneClass(summary.total_pnl) : pnlToneClass(summary.realized_pnl),
                    )}
                  >
                    {summary.total_pnl != null ? signedYuan(summary.total_pnl) : signedYuan(summary.realized_pnl)}
                  </span>
                  <span className="text-2xs text-faint">元</span>
                </div>
                <p className="truncate font-mono text-2xs text-faint tabular-nums">
                  已实现 {signedYuan(summary.realized_pnl)} · 浮盈{" "}
                  {summary.unrealized_pnl != null ? signedYuan(summary.unrealized_pnl) : "未知"}
                </p>
              </div>

              {/* KPI 2: 平仓胜率 */}
              <div className="flex flex-col gap-1 px-4 py-3.5 sm:px-5">
                <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                  <span>平仓胜率</span>
                  {summary.sell_count > 0 && (
                    <span className="font-mono text-2xs text-faint tabular-nums">{summary.sell_count} 笔平仓</span>
                  )}
                </div>
                <div className="mt-0.5 flex items-baseline gap-1.5">
                  <span className="font-mono text-xl leading-none font-semibold tracking-tight text-foreground tabular-nums">
                    {summary.win_rate_pct != null ? `${decimal(summary.win_rate_pct, 1)}%` : "—"}
                  </span>
                </div>
                {summary.sell_count > 0 ? (
                  <div className="space-y-1">
                    <div className="flex h-1 w-full overflow-hidden rounded-full bg-muted">
                      {winRatio > 0 && <span className="bg-buy" style={{ width: `${winRatio}%` }} />}
                      {lossRatio > 0 && <span className="bg-sell" style={{ width: `${lossRatio}%` }} />}
                    </div>
                    <p className="truncate font-mono text-2xs text-faint tabular-nums">
                      {summary.win_count} 盈 · {summary.loss_count} 亏
                      {summary.flat_count > 0 ? ` · ${summary.flat_count} 平` : ""}
                    </p>
                  </div>
                ) : (
                  <p className="text-2xs text-faint">暂无已平仓样本</p>
                )}
              </div>

              {/* KPI 3: 每笔平均收益 */}
              <div className="flex flex-col gap-1 px-4 py-3.5 sm:px-5">
                <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                  <span>每笔平均收益</span>
                </div>
                <div className="mt-0.5 flex items-baseline gap-1.5">
                  <span
                    className={cn(
                      "font-mono text-xl leading-none font-semibold tracking-tight tabular-nums",
                      summary.avg_trade_pnl != null ? pnlToneClass(summary.avg_trade_pnl) : "text-faint",
                    )}
                  >
                    {summary.avg_trade_pnl != null ? signedYuan(summary.avg_trade_pnl) : "—"}
                  </span>
                  {summary.avg_trade_pnl != null && <span className="text-2xs text-faint">元</span>}
                </div>
                <p className="truncate font-mono text-2xs text-faint tabular-nums">
                  {summary.avg_trade_return_pct != null
                    ? `每笔均收益率 ${signedPct(summary.avg_trade_return_pct)}`
                    : "平仓后自动统计期望值"}
                </p>
              </div>

              {/* KPI 4: 盈亏比（利润因子） */}
              <div className="flex flex-col gap-1 px-4 py-3.5 sm:px-5">
                <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                  <span>盈亏比</span>
                  <Tip content="利润因子 = 总盈利额 ÷ 总亏损额绝对值">
                    <span className="text-2xs text-faint">PF</span>
                  </Tip>
                </div>
                <div className="mt-0.5 flex items-baseline gap-1.5">
                  <span className="font-mono text-xl leading-none font-semibold tracking-tight text-foreground tabular-nums">
                    {summary.profit_factor != null
                      ? decimal(summary.profit_factor, 2)
                      : summary.win_count > 0
                        ? "∞"
                        : "—"}
                  </span>
                </div>
                <p className="truncate font-mono text-2xs text-faint tabular-nums">
                  {summary.avg_win != null || summary.avg_loss != null
                    ? `均盈 ${summary.avg_win != null ? signedYuan(summary.avg_win) : "—"} · 均亏 ${summary.avg_loss != null ? signedYuan(summary.avg_loss) : "—"}`
                    : "需同时含盈利与亏损平仓"}
                </p>
              </div>

              {/* KPI 5: 交易笔数与费用 */}
              <div className="flex flex-col gap-1 px-4 py-3.5 sm:px-5">
                <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                  <span>交易笔数</span>
                </div>
                <div className="mt-0.5 flex items-baseline gap-1.5">
                  <span className="font-mono text-xl leading-none font-semibold tracking-tight text-foreground tabular-nums">
                    {summary.trade_count}
                  </span>
                  <span className="text-2xs text-faint">笔</span>
                </div>
                <p className="truncate font-mono text-2xs text-faint tabular-nums">
                  买 {summary.buy_count} · 平 {summary.sell_count} · 费 {yuan(summary.total_fees)} 元
                </p>
              </div>
            </div>
          ) : (
            <div className="px-4 py-6 text-center text-xs text-muted-foreground">暂无法读取绩效汇总</div>
          )}
        </Card>
      </section>

      {/* 2. 主视觉区：8 列收益曲线 / 每日盈亏 + 4 列风险与效率剖析 */}
      <section aria-label="收益曲线与风险剖析" className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        <Card className="overflow-hidden xl:col-span-8">
          <CardHeader
            title={
              <>
                <BarChart3 aria-hidden className="size-4 text-muted-foreground" />
                <span>{chartMode === "cumulative" ? "累计已实现收益曲线" : "每日已实现盈亏分布"}</span>
              </>
            }
            hint="按平仓卖出交易日汇总已实现净收益（已扣买卖费用、排除资金调整）"
            aside={
              <ToggleGroup
                value={[chartMode]}
                onValueChange={(next) => {
                  const picked = next[0] as PnlChartMode | undefined;
                  if (picked) setChartMode(picked);
                }}
                aria-label="收益图表模式"
              >
                <ToggleGroupItem value="cumulative" className="h-6 px-2 text-2xs">
                  累计曲线
                </ToggleGroupItem>
                <ToggleGroupItem value="daily" className="h-6 px-2 text-2xs">
                  每日盈亏
                </ToggleGroupItem>
              </ToggleGroup>
            }
          />
          {initialLoading ? (
            <div className="space-y-3 p-5">
              <Skeleton className="h-6 w-2/3" />
              <Skeleton className="h-[200px] w-full" />
            </div>
          ) : (
            <PnlChart data={curve} mode={chartMode} />
          )}
        </Card>

        <Card className="flex flex-col overflow-hidden xl:col-span-4">
          <CardHeader
            title={
              <>
                <Activity aria-hidden className="size-4 text-muted-foreground" />
                <span>风险与效率剖析</span>
              </>
            }
            aside={
              <ButtonLink href={fromOverview("#/units")} size="sm" variant="ghost" className="gap-1">
                账户账本
                <ArrowUpRight className="size-3" />
              </ButtonLink>
            }
          />
          {initialLoading ? (
            <div className="space-y-3 p-4">
              {Array.from({ length: 6 }, (_, idx) => (
                <Skeleton key={idx} className="h-6 w-full" />
              ))}
            </div>
          ) : summary ? (
            <dl className="divide-y divide-border-soft text-xs">
              <RiskRow
                label="单笔最大盈利"
                value={summary.best_trade_pnl != null ? `${signedYuan(summary.best_trade_pnl)} 元` : "—"}
                toneClass={pnlToneClass(summary.best_trade_pnl)}
              />
              <RiskRow
                label="单笔最大亏损"
                value={summary.worst_trade_pnl != null ? `${signedYuan(summary.worst_trade_pnl)} 元` : "—"}
                toneClass={pnlToneClass(summary.worst_trade_pnl)}
              />
              <RiskRow
                label="累计曲线最大回撤"
                value={isNonZeroDecimal(summary.max_drawdown) ? `-${yuan(summary.max_drawdown)} 元` : "0.00 元"}
                toneClass={isNonZeroDecimal(summary.max_drawdown) ? "text-sell-fg" : "text-muted-foreground"}
              />
              <RiskRow
                label="平仓平均持有天数"
                value={summary.avg_holding_days != null ? `${decimal(summary.avg_holding_days, 1)} 天` : "—"}
              />
              <RiskRow
                label={`当前持仓浮盈（${summary.open_holding_count} 只）`}
                value={
                  summary.unrealized_pnl != null ? (
                    <span className="inline-flex items-baseline gap-1.5">
                      <span>{signedYuan(summary.unrealized_pnl)} 元</span>
                      {summary.unrealized_pnl_pct && (
                        <span className="text-2xs">{signedPct(summary.unrealized_pnl_pct)}</span>
                      )}
                    </span>
                  ) : (
                    <Tip content={summary.valuation_reason ?? "部分持仓缺少有效现价"}>
                      <Badge tone="warn">未知</Badge>
                    </Tip>
                  )
                }
                toneClass={pnlToneClass(summary.unrealized_pnl)}
              />
              <RiskRow
                label="当前持仓成本 / 市值"
                value={
                  summary.open_market_value != null
                    ? `${yuan(summary.open_cost)} / ${yuan(summary.open_market_value)} 元`
                    : `${yuan(summary.open_cost)} / 未知`
                }
              />
              <RiskRow label="选定范围累计费用" value={`${yuan(summary.total_fees)} 元`} />
            </dl>
          ) : null}
        </Card>
      </section>

      {/* 3. 分段分析明细区：历史买入收益 | 每笔平仓收益 | 单元与标的归因 */}
      <section aria-label="交易收益明细分析">
        <Card className="overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-border-soft px-4 py-2.5 sm:px-5">
            <Tabs value={detailTab} onValueChange={(next) => setDetailTab(next as DetailTab)}>
              <TabsList aria-label="分析明细视图">
                <TabsTrigger value="buys" className="gap-1.5">
                  历史买入收益
                  {data && <CountBadge value={rawBuys.length} />}
                </TabsTrigger>
                <TabsTrigger value="closed" className="gap-1.5">
                  每笔平仓收益
                  {data && <CountBadge value={rawClosed.length} />}
                </TabsTrigger>
                <TabsTrigger value="attribution" className="gap-1.5">
                  单元与标的归因
                  {data && <CountBadge value={unitStats.length} />}
                </TabsTrigger>
              </TabsList>
            </Tabs>

            <div className="flex flex-wrap items-center gap-2">
              {detailTab === "buys" && (
                <>
                  <ToggleGroup
                    value={[buyStatus]}
                    onValueChange={(next) => {
                      const picked = next[0] as BuyStatusFilter | undefined;
                      if (picked) setBuyStatus(picked);
                    }}
                    aria-label="买入状态筛选"
                  >
                    <ToggleGroupItem value="all" className="h-6 px-2 text-2xs">
                      全部
                    </ToggleGroupItem>
                    <ToggleGroupItem value="open" className="h-6 px-2 text-2xs">
                      持仓中
                    </ToggleGroupItem>
                    <ToggleGroupItem value="closed" className="h-6 px-2 text-2xs">
                      已清仓
                    </ToggleGroupItem>
                  </ToggleGroup>
                  <ToggleGroup
                    value={[buySort]}
                    onValueChange={(next) => {
                      const picked = next[0] as BuySortKey | undefined;
                      if (picked) setBuySort(picked);
                    }}
                    aria-label="买入收益排序"
                  >
                    <ToggleGroupItem value="date" className="h-6 px-2 text-2xs">
                      按买入日
                    </ToggleGroupItem>
                    <ToggleGroupItem value="pnl" className="h-6 px-2 text-2xs">
                      按收益额
                    </ToggleGroupItem>
                    <ToggleGroupItem value="pct" className="h-6 px-2 text-2xs">
                      按收益率
                    </ToggleGroupItem>
                  </ToggleGroup>
                </>
              )}

              {detailTab === "closed" && (
                <ToggleGroup
                  value={[closedSort]}
                  onValueChange={(next) => {
                    const picked = next[0] as ClosedSortKey | undefined;
                    if (picked) setClosedSort(picked);
                  }}
                  aria-label="平仓收益排序"
                >
                  <ToggleGroupItem value="date" className="h-6 px-2 text-2xs">
                    按卖出日
                  </ToggleGroupItem>
                  <ToggleGroupItem value="best" className="h-6 px-2 text-2xs">
                    盈利最高
                  </ToggleGroupItem>
                  <ToggleGroupItem value="worst" className="h-6 px-2 text-2xs">
                    亏损最大
                  </ToggleGroupItem>
                </ToggleGroup>
              )}

              <ButtonLink href={fromOverview("#/fills")} size="sm" variant="ghost" className="gap-1">
                原始成交
                <ArrowUpRight className="size-3" />
              </ButtonLink>
            </div>
          </div>

          {initialLoading ? (
            <div className="space-y-2.5 p-5">
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-5/6" />
            </div>
          ) : detailTab === "buys" ? (
            <BuyPerformanceTable items={buys} />
          ) : detailTab === "closed" ? (
            <ClosedTradesTable items={closedTrades} />
          ) : (
            <AttributionTables units={unitStats} securities={securityStats} />
          )}
        </Card>
      </section>
    </div>
  );
}

function PulsePill({
  href,
  icon: Icon,
  label,
  count,
  tone,
}: {
  href: string;
  icon: typeof Clock;
  label: string;
  count: number | undefined;
  tone?: "warn";
}) {
  return (
    <a
      href={href}
      className={cn(
        "inline-flex h-7 items-center gap-1.5 rounded-md border border-border-soft bg-card px-2 text-2xs font-medium transition-colors hover:border-border hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
        tone === "warn" ? "text-foreground" : "text-muted-foreground",
      )}
    >
      {tone === "warn" ? <StatusDot tone="warn" /> : <Icon aria-hidden className="size-3 flex-none" />}
      <span>{label}</span>
      <span className="font-mono font-semibold tabular-nums">{count ?? 0}</span>
    </a>
  );
}

function RiskRow({
  label,
  value,
  toneClass,
}: {
  label: string;
  value: React.ReactNode;
  toneClass?: string;
}) {
  return (
    <div className="flex items-center justify-between gap-3 px-4 py-2.5 sm:px-5">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className={cn("font-mono font-medium text-foreground tabular-nums", toneClass)}>{value}</dd>
    </div>
  );
}

function BuyPerformanceTable({ items }: { items: readonly OverviewBuyPerformance[] }) {
  if (!items.length) {
    return (
      <EmptyState
        compact
        icon={TrendingUp}
        title="当前条件下暂无历史买入记录"
        description="执行买入成交后，系统会自动按 FIFO 追踪每笔买入的落袋收益、剩余持仓浮盈亏与持有天数"
      />
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-xs">
        <thead className="border-b border-border-soft bg-inset/60">
          <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:px-3.5 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
            <th>买入日期</th>
            <th>证券</th>
            <th>交易单元</th>
            <th>状态</th>
            <th className="text-right">买均价 × 股数</th>
            <th className="text-right">已卖 / 现价</th>
            <th className="text-right">持有</th>
            <th className="text-right">历史买入总收益</th>
            <th className="text-right">原单</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {items.map((item) => {
            const st = buyStatusBadge(item.status);
            return (
              <tr
                key={item.fill_id}
                className="transition-colors hover:bg-accent/35 [&>td]:px-3.5 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
              >
                <td className="font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                  {item.bought_date}
                </td>
                <td className="whitespace-nowrap">
                  <SecurityLabel security={item.security} />
                </td>
                <td className="whitespace-nowrap">
                  <div className="inline-flex items-center gap-1.5">
                    <PeekLink
                      target={{ kind: "unit", id: item.unit_id }}
                      fallbackHref={`#/units/${encodeURIComponent(item.unit_id)}`}
                      className="font-medium text-foreground hover:underline"
                    >
                      {item.unit_name}
                    </PeekLink>
                    <EnvironmentPill environment={item.environment} />
                  </div>
                </td>
                <td className="whitespace-nowrap">
                  <Badge tone={st.tone}>{st.label}</Badge>
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  <span className="text-foreground">{decimal(item.avg_buy_price, 3)}</span>
                  <span className="mx-1 text-faint">×</span>
                  <span className="text-muted-foreground">{shares(item.bought_shares)}</span>
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {item.status === "closed" ? (
                    <span className="text-faint">已全卖</span>
                  ) : (
                    <>
                      <span className="text-muted-foreground">
                        {item.sold_shares > 0 ? `已卖 ${shares(item.sold_shares)} · ` : ""}
                      </span>
                      {item.last_price != null ? (
                        <span className="text-foreground">{decimal(item.last_price, 2)}</span>
                      ) : (
                        <Tip content={item.valuation_reason ?? "缺少有效现价"}>
                          <span className="text-warn-fg">未知</span>
                        </Tip>
                      )}
                    </>
                  )}
                </td>
                <td className="text-right font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                  {item.holding_days} 天
                </td>
                <td className="text-right font-mono whitespace-nowrap tabular-nums">
                  {item.total_pnl != null ? (
                    <Tip
                      content={`含费成本 ${yuan(item.bought_cost)} 元 · 已落袋 ${signedYuan(item.realized_pnl)} 元${
                        item.remaining_shares > 0 && item.unrealized_pnl != null
                          ? ` · 剩余浮盈 ${signedYuan(item.unrealized_pnl)} 元`
                          : ""
                      }`}
                    >
                      <span className="inline-flex items-baseline gap-1.5">
                        <span className={cn("font-semibold", pnlToneClass(item.total_pnl))}>
                          {signedYuan(item.total_pnl)}
                        </span>
                        {item.return_pct && (
                          <span className={cn("text-2xs", pnlToneClass(item.return_pct))}>
                            {signedPct(item.return_pct)}
                          </span>
                        )}
                      </span>
                    </Tip>
                  ) : (
                    <Tip content={item.valuation_reason ?? "剩余持仓缺少有效现价"}>
                      <Badge tone="warn">未知</Badge>
                    </Tip>
                  )}
                </td>
                <td className="text-right whitespace-nowrap">
                  <PeekLink
                    target={{ kind: "order", id: item.order_id }}
                    fallbackHref={`#/execution/orders/${encodeURIComponent(item.order_id)}`}
                    className="inline-flex items-center gap-0.5 font-mono text-2xs text-faint hover:text-foreground hover:underline"
                  >
                    {shortId(item.order_id, "O-")}
                    <ArrowUpRight className="size-3" />
                  </PeekLink>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function ClosedTradesTable({ items }: { items: readonly OverviewClosedTrade[] }) {
  if (!items.length) {
    return (
      <EmptyState
        compact
        icon={Receipt}
        title="当前条件下暂无已平仓交易"
        description="卖出成交入账后，这里会按每笔平仓呈现精确 FIFO 成本、费用、净收益与收益率"
      />
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-xs">
        <thead className="border-b border-border-soft bg-inset/60">
          <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:px-3.5 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
            <th>卖出日期</th>
            <th>证券</th>
            <th>交易单元</th>
            <th className="text-right">卖出股数</th>
            <th className="text-right">成本 → 净卖额</th>
            <th className="text-right">卖费</th>
            <th className="text-right">持有</th>
            <th className="text-right">每笔净收益</th>
            <th className="text-right">原单</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border-soft">
          {items.map((trade) => (
            <tr
              key={trade.fill_id}
              className="transition-colors hover:bg-accent/35 [&>td]:px-3.5 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
            >
              <td className="font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                {trade.trading_date}
              </td>
              <td className="whitespace-nowrap">
                <SecurityLabel security={trade.security} />
              </td>
              <td className="whitespace-nowrap">
                <div className="inline-flex items-center gap-1.5">
                  <PeekLink
                    target={{ kind: "unit", id: trade.unit_id }}
                    fallbackHref={`#/units/${encodeURIComponent(trade.unit_id)}`}
                    className="font-medium text-foreground hover:underline"
                  >
                    {trade.unit_name}
                  </PeekLink>
                  <EnvironmentPill environment={trade.environment} />
                </div>
              </td>
              <td className="text-right font-mono text-foreground tabular-nums">{shares(trade.shares)}</td>
              <td className="text-right font-mono whitespace-nowrap tabular-nums">
                <span className="text-muted-foreground">{yuan(trade.cost)}</span>
                <span className="mx-1 text-faint">→</span>
                <span className="text-foreground">{yuan(trade.proceeds)}</span>
              </td>
              <td className="text-right font-mono text-muted-foreground tabular-nums">{yuan(trade.fee)}</td>
              <td className="text-right font-mono whitespace-nowrap text-muted-foreground tabular-nums">
                {trade.holding_days != null ? `${trade.holding_days} 天` : "—"}
              </td>
              <td className="text-right font-mono whitespace-nowrap tabular-nums">
                <span className="inline-flex items-baseline gap-1.5">
                  <span className={cn("font-semibold", pnlToneClass(trade.realized_pnl))}>
                    {signedYuan(trade.realized_pnl)}
                  </span>
                  {trade.return_pct && (
                    <span className={cn("text-2xs", pnlToneClass(trade.return_pct))}>
                      {signedPct(trade.return_pct)}
                    </span>
                  )}
                </span>
              </td>
              <td className="text-right whitespace-nowrap">
                <PeekLink
                  target={{ kind: "order", id: trade.order_id }}
                  fallbackHref={`#/execution/orders/${encodeURIComponent(trade.order_id)}`}
                  className="inline-flex items-center gap-0.5 font-mono text-2xs text-faint hover:text-foreground hover:underline"
                >
                  {shortId(trade.order_id, "O-")}
                  <ArrowUpRight className="size-3" />
                </PeekLink>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function AttributionTables({
  units,
  securities,
}: {
  units: readonly OverviewUnitPerformance[];
  securities: readonly OverviewSecurityPerformance[];
}) {
  if (!units.length && !securities.length) {
    return (
      <EmptyState
        compact
        icon={Layers}
        title="尚无归因统计数据"
        description="新建交易单元并产生交易后，可在此对比各单元与各标的的胜率与收益贡献"
      />
    );
  }

  return (
    <div className="grid grid-cols-1 divide-y divide-border-soft xl:grid-cols-2 xl:divide-x xl:divide-y-0">
      {/* 左表：按交易单元归因 */}
      <div className="min-w-0">
        <div className="flex items-center justify-between border-b border-border-soft bg-inset/45 px-5 py-2 text-2xs font-medium text-muted-foreground">
          <span>按交易单元归因</span>
          <span className="font-mono text-faint">{units.length} 个活跃单元</span>
        </div>
        {units.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-xs">
              <thead className="border-b border-border-soft bg-inset/30">
                <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:px-3 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
                  <th>交易单元</th>
                  <th className="text-right">买/平</th>
                  <th className="text-right">胜率</th>
                  <th className="text-right">已实现</th>
                  <th className="text-right">总收益</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-soft">
                {units.map((u) => (
                  <tr
                    key={u.unit_id}
                    className="transition-colors hover:bg-accent/35 [&>td]:px-3 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
                  >
                    <td className="whitespace-nowrap">
                      <div className="inline-flex items-center gap-1.5">
                        <PeekLink
                          target={{ kind: "unit", id: u.unit_id }}
                          fallbackHref={`#/units/${encodeURIComponent(u.unit_id)}`}
                          className="font-medium text-foreground hover:underline"
                        >
                          {u.name}
                        </PeekLink>
                        <EnvironmentPill environment={u.environment} />
                      </div>
                    </td>
                    <td className="text-right font-mono text-muted-foreground tabular-nums">
                      {u.buy_count}/{u.sell_count}
                    </td>
                    <td className="text-right font-mono text-muted-foreground tabular-nums">
                      {u.win_rate_pct != null ? `${decimal(u.win_rate_pct, 1)}%` : "—"}
                    </td>
                    <td className={cn("text-right font-mono tabular-nums", pnlToneClass(u.realized_pnl))}>
                      {signedYuan(u.realized_pnl)}
                    </td>
                    <td className="text-right font-mono tabular-nums">
                      {u.total_pnl != null ? (
                        <span className={cn("font-semibold", pnlToneClass(u.total_pnl))}>
                          {signedYuan(u.total_pnl)}
                        </span>
                      ) : (
                        <Tip content={u.valuation_reason ?? "部分持仓缺少有效现价"}>
                          <Badge tone="warn">未知</Badge>
                        </Tip>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="px-5 py-6 text-center text-xs text-faint">暂无活跃交易单元</p>
        )}
      </div>

      {/* 右表：按证券标的归因 */}
      <div className="min-w-0">
        <div className="flex items-center justify-between border-b border-border-soft bg-inset/45 px-5 py-2 text-2xs font-medium text-muted-foreground">
          <span>按证券标的归因</span>
          <span className="font-mono text-faint">{securities.length} 只标的</span>
        </div>
        {securities.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-xs">
              <thead className="border-b border-border-soft bg-inset/30">
                <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:px-3 [&>th]:font-medium [&>th:first-child]:pl-5 [&>th:last-child]:pr-5">
                  <th>证券</th>
                  <th className="text-right">买/平</th>
                  <th className="text-right">胜率</th>
                  <th className="text-right">已实现</th>
                  <th className="text-right">总收益</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border-soft">
                {securities.map((s) => (
                  <tr
                    key={`${s.security.market}:${s.security.code}`}
                    className="transition-colors hover:bg-accent/35 [&>td]:px-3 [&>td]:py-2.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
                  >
                    <td className="whitespace-nowrap">
                      <SecurityLabel security={s.security} />
                    </td>
                    <td className="text-right font-mono text-muted-foreground tabular-nums">
                      {s.buy_count}/{s.sell_count}
                    </td>
                    <td className="text-right font-mono text-muted-foreground tabular-nums">
                      {s.win_rate_pct != null ? `${decimal(s.win_rate_pct, 1)}%` : "—"}
                    </td>
                    <td className={cn("text-right font-mono tabular-nums", pnlToneClass(s.realized_pnl))}>
                      {signedYuan(s.realized_pnl)}
                    </td>
                    <td className="text-right font-mono tabular-nums">
                      {s.total_pnl != null ? (
                        <span className={cn("font-semibold", pnlToneClass(s.total_pnl))}>
                          {signedYuan(s.total_pnl)}
                        </span>
                      ) : (
                        <Tip content={s.valuation_reason ?? "部分持仓缺少有效现价"}>
                          <Badge tone="warn">未知</Badge>
                        </Tip>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="px-5 py-6 text-center text-xs text-faint">暂无证券交易记录</p>
        )}
      </div>
    </div>
  );
}
