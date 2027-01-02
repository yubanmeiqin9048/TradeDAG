import { AlertTriangle, ArrowRight, CheckCircle2, ShieldAlert } from "lucide-react";
import { useState } from "react";

import type {
  BacktestAssumptionsSummary,
  BacktestScopePerformance,
} from "@/shared/api/resources";
import { ExecutionFunnelPanel } from "@/shared/components/analytics-panels";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { PaginationBar, paginateItems, usePagination } from "@/shared/ui/pagination";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { STATIC_FACTS_LABEL, pnlToneClass } from "@/shared/lib/backtest-trace";
import { signedYuan } from "@/shared/lib/decimal";
import { formatPrice, shares, unsignedRatioPercent, yuan } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";

import { PlanningSkips, type DecisionTrace } from "./decisions";
import { DataIssueList, type IssueTarget } from "./diagnostics";
import { ExecutionBreakdown } from "./execution-breakdown";
import { UNSETTLED_STATUS_LABEL } from "./helpers";
import { SourceCoverage } from "./source-coverage";

const dense = "max-2xl:[&_td]:h-8 max-2xl:[&_td]:px-2 max-2xl:[&_th]:px-2";
const nodeDense = cn(dense, "max-2xl:[&_td]:px-1.5 max-2xl:[&_th]:px-1.5 max-2xl:[&_td]:text-2xs");

export interface DiagnosticsCounts {
  planningSkips: number;
  dataIssueRoots: number;
  incomputableNodes: number;
  fineDegradations: number;
  unsettledHoldings: number;
  approximationCount: number;
  hasCritical: boolean;
  hasWarning: boolean;
  totalAttention: number;
}

export function summarizeDiagnostics(
  assumptions: BacktestAssumptionsSummary | null | undefined,
): DiagnosticsCounts {
  if (!assumptions) {
    return {
      planningSkips: 0,
      dataIssueRoots: 0,
      incomputableNodes: 0,
      fineDegradations: 0,
      unsettledHoldings: 0,
      approximationCount: 0,
      hasCritical: false,
      hasWarning: false,
      totalAttention: 0,
    };
  }
  const dataIssueRoots = assumptions.data_issues?.root_count ?? 0;
  const incomputableNodes = assumptions.incomputable_node_count;
  const planningSkips = assumptions.planning_skip_count;
  const fineDegradations = assumptions.fine_degraded_order_count;
  const unsettledHoldings = assumptions.unsettled_holdings.length;
  const approx = assumptions.approximations;
  const approximationCount =
    (approx.book_pricing ? 1 : 0) +
    (approx.static_facts ? 1 : 0) +
    (approx.non_pit_sources ? 1 : 0);

  const hasCritical =
    dataIssueRoots > 0 || incomputableNodes > 0 || assumptions.data_issue_reasons.length > 0;
  const hasWarning =
    planningSkips > 0 ||
    assumptions.planning_skip_reasons.length > 0 ||
    fineDegradations > 0 ||
    unsettledHoldings > 0 ||
    assumptions.coalesced_triggers.length > 0 ||
    approximationCount > 0;

  const totalAttention =
    (dataIssueRoots > 0 ? dataIssueRoots : incomputableNodes) +
    planningSkips +
    fineDegradations +
    unsettledHoldings;

  return {
    planningSkips,
    dataIssueRoots,
    incomputableNodes,
    fineDegradations,
    unsettledHoldings,
    approximationCount,
    hasCritical,
    hasWarning,
    totalAttention,
  };
}

export function BacktestHealthStrip({
  assumptions,
  onOpenDiagnostics,
  unitSelected,
}: {
  assumptions: BacktestAssumptionsSummary;
  onOpenDiagnostics: () => void;
  unitSelected: boolean;
}) {
  const counts = summarizeDiagnostics(assumptions);
  const { approximations: approx } = assumptions;

  if (
    !counts.hasCritical &&
    !counts.hasWarning &&
    assumptions.tick_series_days.length === 0 &&
    assumptions.minute_precision_trade_days.length === 0
  ) {
    return null;
  }

  return (
    <section
      aria-label="数据质量与回测假设摘要"
      className={cn(
        "flex flex-none flex-wrap items-center justify-between gap-2 rounded-lg border px-3.5 py-1.5 text-xs",
        counts.hasCritical
          ? "border-fail-border bg-fail-surface/45"
          : "border-warn-border bg-warn-surface/55",
      )}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <AlertTriangle
          aria-hidden
          className={cn("size-3.5 flex-none", counts.hasCritical ? "text-fail-fg" : "text-warn-fg")}
        />
        <span className="font-semibold text-foreground">
          {unitSelected && "全报告 · "}
          {counts.hasCritical ? "本次回测存在数据异常" : "本次回测启用了近似口径或存在降级"}
        </span>
        {counts.dataIssueRoots > 0 && (
          <Badge tone="fail" className="font-mono tabular-nums">
            异常根因 {counts.dataIssueRoots}
          </Badge>
        )}
        {counts.incomputableNodes > 0 && counts.dataIssueRoots === 0 && (
          <Badge tone="fail" className="font-mono tabular-nums">
            异常节点 {counts.incomputableNodes}
          </Badge>
        )}
        {counts.planningSkips > 0 && (
          <Badge tone="warn" className="font-mono tabular-nums">
            规划跳过 {counts.planningSkips}
          </Badge>
        )}
        {counts.fineDegradations > 0 && (
          <Badge tone="warn" className="font-mono tabular-nums">
            分笔降级 {counts.fineDegradations} 笔
          </Badge>
        )}
        {counts.unsettledHoldings > 0 && (
          <Badge tone="warn" className="font-mono tabular-nums">
            未了结持仓 {counts.unsettledHoldings} 只
          </Badge>
        )}
        {approx.book_pricing && <Badge tone="warn">盘口定价近似</Badge>}
        {approx.static_facts && <Badge tone="warn">{STATIC_FACTS_LABEL}近似</Badge>}
        {approx.non_pit_sources && <Badge tone="warn">非时点目录近似</Badge>}
      </div>

      <Button
        type="button"
        size="sm"
        variant="secondary"
        className="h-6 shrink-0 gap-1 px-2 text-2xs"
        onClick={onOpenDiagnostics}
      >
        查看异常与执行
        <ArrowRight className="size-3" />
      </Button>
    </section>
  );
}

function coverage(value: number, total: number) {
  return total ? `${value} / ${total}（${unsignedRatioPercent(String(value / total))}）` : "—";
}

function PrecisionDays({ days }: { days: string[] }) {
  if (days.length <= 12) return <span className="font-mono tabular-nums">{days.join("、")}</span>;
  return (
    <details className="mt-1">
      <summary className="cursor-pointer text-primary">查看全部 {days.length} 日</summary>
      <span className="font-mono tabular-nums">{days.join("、")}</span>
    </details>
  );
}

function DiagnosticsColumn({
  assumptions,
  trace,
  onTrace,
  className,
}: {
  assumptions: BacktestAssumptionsSummary;
  trace?: DecisionTrace;
  onTrace?: (target: IssueTarget) => void;
  className?: string;
}) {
  const { approximations: approx } = assumptions;
  const planningSkipCount = assumptions.planning_skip_count;
  const planningSkipReasons = assumptions.planning_skip_reasons;
  const incomputableNodeCount = assumptions.incomputable_node_count;
  const dataIssueReasons = assumptions.data_issue_reasons;
  const minutePrecisionTradeDays = assumptions.minute_precision_trade_days;
  const hasPlanningSkips = planningSkipCount > 0 || planningSkipReasons.length > 0;
  const issues = assumptions.data_issues;
  const hasDataIssues =
    (issues?.root_count ?? 0) > 0 || incomputableNodeCount > 0 || dataIssueReasons.length > 0;
  const hasDiagnostics = hasPlanningSkips || hasDataIssues;

  return (
    <section
      aria-label="假设与数据质量警示"
      className={cn("flex min-h-0 flex-col gap-3", className)}
    >
      <Card
        className={cn(
          "flex min-h-0 flex-col overflow-hidden",
          hasDiagnostics ? "xl:flex-[1.25]" : "flex-none",
        )}
      >
        <div
          className={cn(
            "flex min-h-11 flex-none flex-wrap items-center justify-between gap-2 border-b px-4 py-2 text-xs",
            hasDataIssues
              ? "border-fail-border bg-fail-surface/40"
              : hasPlanningSkips
                ? "border-warn-border bg-warn-surface/50"
                : "border-border-soft",
          )}
        >
          <div className="flex items-center gap-2">
            {hasDiagnostics ? (
              <ShieldAlert
                aria-hidden
                className={cn("size-4 flex-none", hasDataIssues ? "text-fail-fg" : "text-warn-fg")}
              />
            ) : (
              <CheckCircle2 aria-hidden className="size-4 flex-none text-muted-foreground" />
            )}
            <h2 className="text-[13px] font-semibold tracking-[-0.01em] text-foreground">异常记录</h2>
          </div>
          {hasDiagnostics ? (
            <span className="text-2xs text-muted-foreground">点击样本定位对应轮次与源节点</span>
          ) : (
            <Badge tone="ok">无异常</Badge>
          )}
        </div>

        {!hasDiagnostics ? (
          <p className="px-4 py-3 text-2xs text-muted-foreground">
            本次回测无执行异常，全部触发轮次均正常完成，未出现跳过、公式缺失或覆盖失败。
          </p>
        ) : (
          <div role="alert" className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3.5 text-xs">
            {hasPlanningSkips && <PlanningSkips assumptions={assumptions} trace={trace} />}

            {issues && issues.root_count > 0 && (
              <DataIssueList issues={issues} onTrace={onTrace} expanded />
            )}

            {!issues && hasDataIssues && (
              <div className="space-y-1.5">
                <div className="font-medium text-fail-fg">
                  不可计算/异常节点原因（共 {incomputableNodeCount} 次）
                </div>
                {dataIssueReasons.length > 0 && (
                  <ul
                    aria-label="数据异常原因列表"
                    className="divide-y divide-border-soft/75 rounded-lg border border-fail-border/60 bg-inset/35 px-3 text-2xs text-body"
                  >
                    {dataIssueReasons.map((item) => (
                      <li
                        key={item.reason}
                        className="flex items-baseline justify-between gap-3 py-1.5"
                      >
                        <span className="min-w-0 break-words">{item.reason}</span>
                        <span className="shrink-0 font-mono text-fail-fg tabular-nums">
                          ×{item.count}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </div>
        )}
      </Card>

      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <CardHeader title="近似口径与降级记录" />
        <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto p-3.5 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            {planningSkipCount > 0 && (
              <Badge tone="warn" className="font-mono tabular-nums">
                规划跳过 {planningSkipCount} 次
              </Badge>
            )}
            {incomputableNodeCount > 0 && (
              <Badge tone="fail" className="font-mono tabular-nums">
                不可计算/异常节点 {incomputableNodeCount} 次
              </Badge>
            )}
            {approx.book_pricing && (
              <Badge tone="warn" className="font-mono tabular-nums">
                盘口档位定价近似
                {assumptions.book_pricing_count > 0 ? ` ×${assumptions.book_pricing_count}` : ""}
              </Badge>
            )}
            {approx.static_facts && (
              <Badge tone="warn" className="font-mono tabular-nums">
                {STATIC_FACTS_LABEL}近似
                {assumptions.static_facts_count > 0 ? ` ×${assumptions.static_facts_count}` : ""}
              </Badge>
            )}
            {approx.non_pit_sources && (
              <Badge tone="warn" className="font-mono tabular-nums">
                非时点选股目录近似
                {assumptions.non_pit_sources_count > 0
                  ? ` ×${assumptions.non_pit_sources_count}`
                  : ""}
              </Badge>
            )}
            {!approx.book_pricing && !approx.static_facts && !approx.non_pit_sources && (
              <Badge tone="mute">未开启任何历史近似开关</Badge>
            )}
          </div>

          <SourceCoverage assumptions={assumptions} />

          {(assumptions.unknown_listing_count ?? 0) > 0 && (
            <p className="text-2xs text-warn-fg">
              近似目录保留了 {assumptions.unknown_listing_count} 只上市日期未知的证券
            </p>
          )}

          <ul className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/35 text-2xs text-body">
            {assumptions.coalesced_triggers.length > 0 && (
              <li className="px-3.5 py-2.5">
                <span className="font-medium text-warn-fg">亚分钟间隔触发合并：</span>
                {assumptions.coalesced_triggers
                  .map(
                    (ct) =>
                      `${ct.entry_name}（${ct.original_seconds}s → ${ct.coalesced_seconds}s，每分钟至多触发 1 次）`,
                  )
                  .join("；")}
              </li>
            )}

            {(assumptions.fine_degraded_order_count > 0 ||
              assumptions.fine_degradations.length > 0) && (
              <li className="px-3.5 py-2.5">
                <span className="font-medium text-warn-fg">
                  精细模式分笔降级 {assumptions.fine_degraded_order_count} 笔：
                </span>
                <span className="font-mono tabular-nums">
                  {assumptions.fine_degradations
                    .map(
                      (d) =>
                        `${d.trading_date} ${d.security.market}.${d.security.code}${d.security.name ? ` ${d.security.name}` : ""}（${d.order_count} 笔：${d.reason}）`,
                    )
                    .join("；")}
                </span>
              </li>
            )}

            {assumptions.tick_series_days.length > 0 && (
              <li className="px-3.5 py-2.5">
                <span className="font-medium text-warn-fg">
                  远期 240 点历史分时包络（{assumptions.tick_series_days.length} 个交易日）：
                </span>
                <PrecisionDays days={assumptions.tick_series_days} />
              </li>
            )}

            {minutePrecisionTradeDays.length > 0 && (
              <li className="px-3.5 py-2.5">
                <span className="font-medium text-warn-fg">
                  分钟级分笔序号插值（{minutePrecisionTradeDays.length} 个交易日）：
                </span>
                <PrecisionDays days={minutePrecisionTradeDays} />
              </li>
            )}

            {assumptions.unsettled_holdings.length > 0 && (
              <li className="px-3.5 py-2.5">
                <span className="font-medium text-warn-fg">
                  尾部未了结停牌/退市持仓警示（{assumptions.unsettled_holdings.length} 只）：
                </span>
                <span className="font-mono tabular-nums">
                  {assumptions.unsettled_holdings
                    .map((w) => {
                      const secCode = `${w.security.market}.${w.security.code}`;
                      const secName = w.security.name?.trim() ? ` ${w.security.name.trim()}` : "";
                      const statusLabel = UNSETTLED_STATUS_LABEL[w.status];
                      const valPrice = formatPrice(w.last_valuation_price, w.security);
                      return `${secCode}${secName}（${statusLabel}，${shares(w.shares)} 股/份 @ ${valPrice} 元，最近有效收盘日 ${w.last_price_date ?? "未知"}，冻结市值 ${yuan(w.market_value)} 元：${w.reason}）`;
                    })
                    .join("；")}
                </span>
              </li>
            )}

            {assumptions.dividend_tax_note && (
              <li className="px-3.5 py-2.5 text-muted-foreground">
                <span className="font-medium text-body">除权派息口径：</span>
                {assumptions.dividend_tax_note}
              </li>
            )}

            {assumptions.coalesced_triggers.length === 0 &&
              assumptions.fine_degraded_order_count === 0 &&
              assumptions.fine_degradations.length === 0 &&
              assumptions.tick_series_days.length === 0 &&
              minutePrecisionTradeDays.length === 0 &&
              assumptions.unsettled_holdings.length === 0 &&
              !assumptions.dividend_tax_note && (
                <li className="px-3.5 py-3 text-muted-foreground">
                  无降级、分时包络、亚分钟合并或尾部未了结停牌持仓。
                </li>
              )}
          </ul>
        </div>
      </Card>
    </section>
  );
}

export function BacktestDiagnosticsView({
  trace,
  scope,
  onTrace,
}: {
  trace: DecisionTrace;
  scope: BacktestScopePerformance | null;
  onTrace?: (target: IssueTarget) => void;
}) {
  const { detail } = trace;
  const assumptions = detail.assumptions;
  const fine = detail.locked_config.matching.matching_mode === "fine";
  const unitSelected = scope && scope.scope_id !== "portfolio";
  const days = detail.summary.trading_days_count;
  const entries = assumptions?.entry_activity ?? [];
  const orders = detail.ledger_totals.orders;
  const [rightTab, setRightTab] = useState<"nodes" | "entries" | "quality">("nodes");

  const nodesData = scope?.analysis.nodes ?? [];
  const nodePage = usePagination({
    initialPageSize: 15,
    scopeKey: "exec-nodes",
    resetDeps: [nodesData.length],
  });
  const entryPage = usePagination({
    initialPageSize: 15,
    scopeKey: "exec-entries",
    resetDeps: [entries.length],
  });

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="flex flex-col gap-3 p-3.5 sm:p-4 xl:h-full xl:min-h-[580px]">
        {assumptions && (
          <Card className="flex-none overflow-hidden">
            {unitSelected && (
              <div className="border-b border-border-soft bg-inset/35 px-3.5 py-1.5 text-2xs text-muted-foreground">
                全报告 · 数据质量、近似与降级统计覆盖全部单元
              </div>
            )}
            <dl aria-label="全报告数据质量" className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 [&>*]:border-border-soft [&>*:nth-child(n+3)]:border-t sm:[&>*:nth-child(3)]:border-t-0 sm:[&>*:nth-child(n+4)]:border-t lg:[&>*:nth-child(n+4)]:border-t-0 [&>*:not(:first-child)]:border-l">
              {[
                [
                  "保留逐股明细 / 总轮次",
                  coverage(
                    entries.reduce((sum, r) => sum + r.detail_runs, 0),
                    detail.ledger_totals.runs,
                  ),
                ],
                ["分时包络日 / 交易日", coverage(assumptions.tick_series_days.length, days)],
                [
                  "分笔插值日 / 交易日",
                  fine ? coverage(assumptions.minute_precision_trade_days.length, days) : "—",
                ],
                ["降级原单 / 委托", fine ? coverage(assumptions.fine_degraded_order_count, orders) : "—"],
                ["缺分笔拒单 / 委托", fine ? coverage(assumptions.strict_rejections, orders) : "—"],
                [
                  "期末异常估值占总资产",
                  unsignedRatioPercent(detail.portfolio?.analysis.unsettled_ratio),
                ],
              ].map(([label, value]) => (
                <div key={label} className="px-3.5 py-2.5">
                  <dt className="text-2xs text-muted-foreground">{label}</dt>
                  <dd className="mt-0.5 font-mono text-xs font-semibold text-foreground tabular-nums">
                    {value}
                  </dd>
                </div>
              ))}
            </dl>
          </Card>
        )}

        <div className="grid grid-cols-1 gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-[minmax(0,4.6fr)_minmax(0,7.4fr)] xl:grid-rows-1">
          {assumptions ? (
            <DiagnosticsColumn
              assumptions={assumptions}
              trace={trace}
              onTrace={onTrace}
            />
          ) : (
            <Card className="flex flex-col overflow-hidden">
              <CardHeader title="异常与近似" />
              <p className="px-4 py-4 text-xs text-muted-foreground">暂无近似与异常摘要。</p>
            </Card>
          )}

          <div className="flex min-h-0 flex-col gap-3">
            {scope && (
              <Card className="flex-none overflow-hidden">
                <CardHeader title={`执行漏斗 · ${scope.name}`} />
                <ExecutionFunnelPanel execution={scope.analysis.execution} />
              </Card>
            )}

            <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
              <CardHeader
                title={{ nodes: "主交易节点执行", entries: "全报告 · 触发入口", quality: "成交质量" }[rightTab]}
                aside={
                  <ToggleGroup
                    value={[rightTab]}
                    onValueChange={(vals) => {
                      const next = vals[0] as "nodes" | "entries" | "quality" | undefined;
                      if (next) setRightTab(next);
                    }}
                    aria-label="执行明细表切换"
                  >
                    <ToggleGroupItem value="nodes" className="h-[22px] gap-1.5 px-2.5 text-2xs">
                      <span>交易节点</span>
                      <span className="font-mono text-faint tabular-nums">{nodesData.length}</span>
                    </ToggleGroupItem>
                    <ToggleGroupItem value="entries" className="h-[22px] gap-1.5 px-2.5 text-2xs">
                      <span>触发入口</span>
                      <span className="font-mono text-faint tabular-nums">{entries.length}</span>
                    </ToggleGroupItem>
                    {scope && (
                      <ToggleGroupItem value="quality" className="h-[22px] px-2.5 text-2xs">
                        成交质量
                      </ToggleGroupItem>
                    )}
                  </ToggleGroup>
                }
              />
              <div className={cn("min-h-0 flex-1 overflow-auto", rightTab === "quality" && "flex flex-col")}>
                {rightTab === "quality" && scope ? (
                  <ExecutionBreakdown scope={scope} />
                ) : rightTab === "nodes" ? (
                  nodesData.length === 0 ? (
                    <p className="px-4 py-4 text-xs text-muted-foreground">暂无主交易节点执行记录</p>
                  ) : (
                    <DataTable aria-label="主交易节点执行" containerClassName="overflow-visible" className={nodeDense}>
                      <DataTableHeader>
                        <tr>
                          <DataTableHead>工作流 / 节点</DataTableHead>
                          <DataTableHead numeric>方向</DataTableHead>
                          <DataTableHead numeric>委托</DataTableHead>
                          <DataTableHead numeric>全部成交</DataTableHead>
                          <DataTableHead numeric>部分成交</DataTableHead>
                          <DataTableHead numeric>未成交</DataTableHead>
                          <DataTableHead numeric>拒绝或未发</DataTableHead>
                          <DataTableHead numeric>数量成交率</DataTableHead>
                          <DataTableHead numeric>原单成交率</DataTableHead>
                          <DataTableHead numeric>已实现盈亏</DataTableHead>
                          <DataTableHead numeric>平仓胜率</DataTableHead>
                        </tr>
                      </DataTableHeader>
                      <DataTableBody>
                        {paginateItems(nodesData, nodePage.page, nodePage.pageSize).map((n, i) => {
                          const hasRealized = Boolean(n.realized && n.realized.count > 0);
                          return (
                            <DataTableRow key={`${n.workflow_name}:${n.node_id}:${n.side}:${i}`}>
                              <DataTableCell title={n.node_id}>
                                {`${n.workflow_name} / ${n.node_name || n.node_id}`}
                              </DataTableCell>
                              <DataTableCell numeric>{n.side === "buy" ? "买入" : "卖出"}</DataTableCell>
                              <DataTableCell numeric>{n.execution.submitted_order_count}</DataTableCell>
                              <DataTableCell numeric>{n.execution.fully_filled_count}</DataTableCell>
                              <DataTableCell numeric>{n.execution.partial_count}</DataTableCell>
                              <DataTableCell numeric>{n.execution.unfilled_count}</DataTableCell>
                              <DataTableCell numeric>{n.rejected}</DataTableCell>
                              <DataTableCell numeric>
                                {unsignedRatioPercent(n.execution.fill_rate)}
                              </DataTableCell>
                              <DataTableCell numeric>
                                {unsignedRatioPercent(n.execution.order_fill_rate)}
                              </DataTableCell>
                              <DataTableCell
                                numeric
                                className={
                                  hasRealized
                                    ? cn("font-semibold", pnlToneClass(n.realized!.realized_pnl))
                                    : "text-faint"
                                }
                              >
                                {hasRealized ? signedYuan(n.realized!.realized_pnl) : "—"}
                              </DataTableCell>
                              <DataTableCell
                                numeric
                                className={
                                  hasRealized && n.realized!.win_rate != null ? undefined : "text-faint"
                                }
                              >
                                {hasRealized && n.realized!.win_rate != null
                                  ? unsignedRatioPercent(n.realized!.win_rate)
                                  : "—"}
                              </DataTableCell>
                            </DataTableRow>
                          );
                        })}
                      </DataTableBody>
                    </DataTable>
                  )
                ) : entries.length === 0 ? (
                  <p className="px-4 py-4 text-xs text-muted-foreground">暂无触发入口记录</p>
                ) : (
                  <DataTable aria-label="全报告 · 触发入口" containerClassName="overflow-visible" className={dense}>
                    <DataTableHeader>
                      <tr>
                        <DataTableHead>工作流 / 入口</DataTableHead>
                        <DataTableHead numeric>触发轮次</DataTableHead>
                        <DataTableHead numeric>超时</DataTableHead>
                        <DataTableHead numeric>有效计划</DataTableHead>
                        <DataTableHead numeric>跳过意图</DataTableHead>
                        <DataTableHead numeric>委托</DataTableHead>
                        <DataTableHead numeric>保留明细 / 轮次</DataTableHead>
                      </tr>
                    </DataTableHeader>
                    <DataTableBody>
                      {paginateItems(entries, entryPage.page, entryPage.pageSize).map((r, i) => (
                        <DataTableRow key={`${r.workflow_name}:${r.entry_name}:${i}`}>
                          <DataTableCell>{`${r.workflow_name} / ${r.entry_name}`}</DataTableCell>
                          <DataTableCell numeric>{r.runs}</DataTableCell>
                          <DataTableCell numeric>{r.timeouts}</DataTableCell>
                          <DataTableCell numeric>{r.plans}</DataTableCell>
                          <DataTableCell numeric>{r.skips}</DataTableCell>
                          <DataTableCell numeric>{r.submitted}</DataTableCell>
                          <DataTableCell numeric>{coverage(r.detail_runs, r.runs)}</DataTableCell>
                        </DataTableRow>
                      ))}
                    </DataTableBody>
                  </DataTable>
                )}
              </div>
              {rightTab === "nodes" && nodesData.length > nodePage.pageSize && (
                <PaginationBar
                  className="flex-none"
                  page={nodePage.page}
                  pageSize={nodePage.pageSize}
                  total={nodesData.length}
                  onPageChange={nodePage.setPage}
                  density="compact"
                />
              )}
              {rightTab === "entries" && entries.length > entryPage.pageSize && (
                <PaginationBar
                  className="flex-none"
                  page={entryPage.page}
                  pageSize={entryPage.pageSize}
                  total={entries.length}
                  onPageChange={entryPage.setPage}
                  density="compact"
                />
              )}
            </Card>

            {scope && (
              <Card className="flex max-h-[40%] flex-none flex-col overflow-hidden">
                <CardHeader title="按原单提交时段统计 · 北京时间" />
                <div className="min-h-0 flex-1 overflow-auto">
                  {scope.analysis.sessions.length === 0 ? (
                    <p className="px-4 py-4 text-xs text-muted-foreground">暂无记录</p>
                  ) : (
                    <DataTable aria-label="按原单提交时段统计 · 北京时间" containerClassName="overflow-visible" className={dense}>
                      <DataTableHeader>
                        <tr>
                          <DataTableHead>时段</DataTableHead>
                          <DataTableHead numeric>委托</DataTableHead>
                          <DataTableHead numeric>成交原单</DataTableHead>
                          <DataTableHead numeric>数量成交率</DataTableHead>
                          <DataTableHead numeric>成交额（元）</DataTableHead>
                        </tr>
                      </DataTableHeader>
                      <DataTableBody>
                        {scope.analysis.sessions.map((s) => (
                          <DataTableRow key={s.label}>
                            <DataTableCell>{s.label}</DataTableCell>
                            <DataTableCell numeric>{s.execution.submitted_order_count}</DataTableCell>
                            <DataTableCell numeric>{s.execution.any_filled_order_count}</DataTableCell>
                            <DataTableCell numeric>
                              {unsignedRatioPercent(s.execution.fill_rate)}
                            </DataTableCell>
                            <DataTableCell numeric>{yuan(s.turnover)}</DataTableCell>
                          </DataTableRow>
                        ))}
                      </DataTableBody>
                    </DataTable>
                  )}
                </div>
              </Card>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export function BacktestAssumptionsBanner({
  assumptions,
  onTrace,
}: {
  assumptions: BacktestAssumptionsSummary;
  onTrace?: (target: IssueTarget) => void;
}) {
  return <DiagnosticsColumn assumptions={assumptions} onTrace={onTrace} className="p-3.5 sm:p-4" />;
}
