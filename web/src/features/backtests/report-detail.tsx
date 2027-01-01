import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowLeft,
  Pencil,
  Square,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { backtestReportQueryOptions } from "@/shared/api/queries";
import {
  api,
  type BacktestAssumptionsSummary,
  type BacktestReportDetail,
  type BacktestScopePerformance,
} from "@/shared/api/resources";
import { EnvironmentDot } from "@/shared/components/environment-pill";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { Input } from "@/shared/ui/input";
import { Progress } from "@/shared/ui/progress";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Skeleton } from "@/shared/ui/skeleton";
import { toast } from "@/shared/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { HelpTip } from "@/shared/ui/tooltip";
import { STATIC_FACTS_LABEL } from "@/shared/lib/backtest-trace";
import { useAction } from "@/shared/hooks/use-command";
import {
  UNKNOWN,
  formatPrice,
  roundDecimal,
  shares,
  shortId,
  yuan,
} from "@/shared/lib/format";
import { refetchAll } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

import { formatPositionLimitPct } from "@/features/units-account/shared";
import { BacktestDrawdownChart, BacktestNavChart } from "./charts";
import { DataIssueList, type IssueTarget } from "./diagnostics";
import { EditBacktestDialog } from "./edit-dialog";
import { BacktestAnalysis } from "./analysis";
import { BacktestLedgersCard, type LedgerFilter, type BacktestExtraTab } from "./ledgers";
import { BacktestRoundTracePanel } from "./round-trace";
import {
  CUSTOM_ETF_OPTION,
  TASK_STATUS_META,
  UNSETTLED_STATUS_LABEL,
  formatBenchmarkSecurity,
  getBenchmarkIndexOptions,
  maxDrawdownPercent,
  pnlToneClass,
  ratioToPercentString,
  resolveCustomEtfBenchmark,
  securityBenchmarkToken,
  signedRatioPercent,
  unsignedRatioPercent,
} from "./helpers";

function KpiCell({
  title,
  tip,
  aside,
  primary,
  unit,
  toneClass = "text-foreground",
  bar,
  rows,
}: {
  title: string;
  tip?: ReactNode;
  aside?: ReactNode;
  primary: string;
  unit?: string;
  toneClass?: string;
  bar?: ReactNode;
  rows: { label: string; value: ReactNode }[];
}) {
  return (
    <div className="flex min-w-0 flex-col px-4 py-3.5 2xl:px-5">
      <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
        <span className="inline-flex min-w-0 items-center gap-1">
          <span className="truncate">{title}</span>
          {tip && <HelpTip content={tip} label={`${title}说明`} />}
        </span>
        {aside}
      </div>
      <div className="mt-1.5 flex items-baseline gap-1.5">
        <span
          className={cn(
            "font-mono text-xl leading-none font-semibold tracking-tight tabular-nums",
            primary === UNKNOWN || primary === "—" ? "text-faint" : toneClass,
          )}
        >
          {primary === UNKNOWN ? "—" : primary}
        </span>
        {unit && primary !== UNKNOWN && primary !== "—" && (
          <span className="text-2xs text-faint">{unit}</span>
        )}
      </div>
      {bar}
      <dl className="mt-2.5 space-y-1 text-2xs">
        {rows.map((r) => (
          <div key={r.label} className="flex items-center justify-between gap-2">
            <dt className="truncate text-faint">{r.label}</dt>
            <dd className="shrink-0 font-mono text-body tabular-nums">{r.value}</dd>
          </div>
        ))}
      </dl>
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
  const { approximations: approx } = assumptions;
  const planningSkipCount = assumptions.planning_skip_count;
  const planningSkipReasons = assumptions.planning_skip_reasons;
  const incomputableNodeCount = assumptions.incomputable_node_count;
  const dataIssueReasons = assumptions.data_issue_reasons;
  const minutePrecisionTradeDays = assumptions.minute_precision_trade_days;
  const hasPlanningSkips = planningSkipCount > 0 || planningSkipReasons.length > 0;
  const issues = assumptions.data_issues;
  const hasDataIssues = (issues?.root_count ?? 0) > 0 || incomputableNodeCount > 0 || dataIssueReasons.length > 0;
  const hasDiagnostics = hasPlanningSkips || hasDataIssues;

  return (
    <section
      aria-label="假设与数据质量警示"
      className={cn(
        "space-y-2.5 rounded-xl border px-4 py-3 text-xs",
        hasDataIssues
          ? "border-fail-border bg-fail-surface/40"
          : "border-warn-border bg-warn-surface/50",
      )}
    >
      <div className="flex flex-wrap items-center gap-2">
        <AlertTriangle
          aria-hidden
          className={cn("size-3.5 flex-none", hasDataIssues ? "text-fail-fg" : "text-warn-fg")}
        />
        <span className="font-semibold text-foreground">回测假设与数据说明</span>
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
        {(assumptions.unknown_listing_count ?? 0) > 0 && (
          <span>近似目录保留了 {assumptions.unknown_listing_count} 只上市日期未知的证券</span>
        )}
        {approx.non_pit_sources && (
          <Badge tone="warn" className="font-mono tabular-nums">
            非时点选股目录近似
            {assumptions.non_pit_sources_count > 0 ? ` ×${assumptions.non_pit_sources_count}` : ""}
          </Badge>
        )}
        {!approx.book_pricing && !approx.static_facts && !approx.non_pit_sources && (
          <Badge tone="mute">未开启任何历史近似开关</Badge>
        )}
      </div>

      {hasDiagnostics && (
        <Banner
          tone={hasDataIssues ? "fail" : "warn"}
          variant="inline"
          role="alert"
          className={cn(
            "items-start",
            hasDataIssues
              ? "border-fail-border bg-fail-surface/70"
              : "border-warn-border bg-warn-surface/70",
          )}
        >
          <div className="space-y-2">
            <p className="font-medium text-foreground">
              检测到执行跳过或节点数据异常，请核查以下原因后再评估回测结果。
            </p>
            {hasPlanningSkips && (
              <div className="space-y-1">
                <div className="font-medium text-warn-fg">
                  规划跳过原因（共 {planningSkipCount} 次）
                </div>
                {planningSkipReasons.length > 0 && (
                  <ul
                    aria-label="规划跳过原因列表"
                    className="space-y-0.5 text-2xs text-body"
                  >
                    {planningSkipReasons.map((item) => (
                      <li
                        key={item.reason}
                        className="flex items-baseline justify-between gap-3"
                      >
                        <span className="min-w-0 break-words">{item.reason}</span>
                        <span className="shrink-0 font-mono text-warn-fg tabular-nums">
                          ×{item.count}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            {issues && issues.root_count > 0 && <DataIssueList issues={issues} onTrace={onTrace} />}
            {!issues && hasDataIssues && (
              <div className="space-y-1">
                <div className="font-medium text-fail-fg">
                  不可计算/异常节点原因（共 {incomputableNodeCount} 次）
                </div>
                {dataIssueReasons.length > 0 && (
                  <ul
                    aria-label="数据异常原因列表"
                    className="space-y-0.5 text-2xs text-body"
                  >
                    {dataIssueReasons.map((item) => (
                      <li
                        key={item.reason}
                        className="flex items-baseline justify-between gap-3"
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
        </Banner>
      )}

      <ul className="space-y-1 text-2xs text-body">
        {assumptions.coalesced_triggers.length > 0 && (
          <li>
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
          <li>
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
          <li>
            <span className="font-medium text-warn-fg">
              远期 240 点历史分时包络（{assumptions.tick_series_days.length} 个交易日）：
            </span>
            <span className="font-mono tabular-nums">
              {assumptions.tick_series_days.slice(0, 8).join("、")}
              {assumptions.tick_series_days.length > 8
                ? ` 等共 ${assumptions.tick_series_days.length} 日`
                : ""}
            </span>
          </li>
        )}

        {minutePrecisionTradeDays.length > 0 && (
          <li>
            <span className="font-medium text-warn-fg">
              分钟级分笔序号插值（{minutePrecisionTradeDays.length} 个交易日）：
            </span>
            <span className="font-mono tabular-nums">
              {minutePrecisionTradeDays.slice(0, 8).join("、")}
              {minutePrecisionTradeDays.length > 8
                ? ` 等共 ${minutePrecisionTradeDays.length} 日`
                : ""}
            </span>
          </li>
        )}

        {assumptions.unsettled_holdings.length > 0 && (
          <li>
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
                  return `${secCode}${secName}（${statusLabel}，${shares(w.shares)} 股/份 @ ${valPrice} 元，冻结市值 ${yuan(w.market_value)} 元：${w.reason}）`;
                })
                .join("；")}
            </span>
          </li>
        )}

        {assumptions.dividend_tax_note && (
          <li className="text-muted-foreground">
            <span className="font-medium text-body">除权派息口径：</span>
            {assumptions.dividend_tax_note}
          </li>
        )}
      </ul>
    </section>
  );
}

export function BacktestKpiGrid({
  scope,
  benchmarkLabel,
  benchmarkAvailable,
}: {
  scope: BacktestScopePerformance;
  benchmarkLabel: string;
  benchmarkAvailable: boolean;
}) {
  const m = scope.metrics;
  const closedCount = m.closed_trade_count;
  const winBarPct = closedCount > 0 ? Math.round((m.win_trade_count / closedCount) * 1000) / 10 : 0;
  const lossBarPct =
    closedCount > 0 ? Math.round((m.loss_trade_count / closedCount) * 1000) / 10 : 0;

  const hasDrawdown = Number(m.max_drawdown) > 0;
  const ddSpanText =
    m.max_drawdown_peak_date && m.max_drawdown_trough_date
      ? `${m.max_drawdown_peak_date} → ${m.max_drawdown_trough_date}`
      : "区间无回撤";
  const ddRecoveryText = !hasDrawdown
    ? "—"
    : m.max_drawdown_recovery_date ?? "尚未修复";

  return (
    <section aria-label="核心回测绩效指标">
      <Card className="overflow-hidden">
        <div className="grid grid-cols-2 sm:grid-cols-4 [&>*]:border-border-soft [&>*:nth-child(n+3)]:border-t sm:[&>*:nth-child(3)]:border-t-0 sm:[&>*:nth-child(4)]:border-t-0 sm:[&>*:nth-child(n+5)]:border-t [&>*:nth-child(even)]:border-l sm:[&>*:nth-child(even)]:border-l-0 sm:[&>*:nth-child(4n+2)]:border-l sm:[&>*:nth-child(4n+3)]:border-l sm:[&>*:nth-child(4n+4)]:border-l">
          <KpiCell
            title="累计收益率"
            aside={
              <span className="font-mono text-2xs text-faint tabular-nums">
                净值 {roundDecimal(scope.ending_nav, 4)}
              </span>
            }
            primary={signedRatioPercent(m.total_return)}
            toneClass={pnlToneClass(m.total_return)}
            rows={[
              { label: "起始本金", value: `${yuan(scope.initial_capital)} 元` },
              { label: "期末总资产", value: `${yuan(scope.ending_equity)} 元` },
              ...(scope.unit_config
                ? [
                    {
                      label: "起始总仓位上限",
                      value: formatPositionLimitPct(scope.unit_config.base_position_limit_pct),
                    },
                  ]
                : []),
            ]}
          />

          <KpiCell
            title="年化收益率"
            tip="按每年 250 个交易日折算的复合年化收益率。"
            primary={m.cagr != null ? signedRatioPercent(m.cagr) : "—"}
            toneClass={pnlToneClass(m.cagr)}
            rows={[
              { label: "期末现金", value: `${yuan(scope.ending_cash)} 元` },
              { label: "期末持仓市值", value: `${yuan(scope.ending_market_value)} 元` },
            ]}
          />

          <KpiCell
            title="累计超额收益"
            tip="策略累计收益率减去同期基准累计收益率。"
            aside={!benchmarkAvailable ? <Badge tone="warn">基准缺失</Badge> : undefined}
            primary={
              benchmarkAvailable && m.excess_return != null
                ? signedRatioPercent(m.excess_return)
                : "未知"
            }
            toneClass={pnlToneClass(m.excess_return)}
            rows={[
              {
                label: "基准累计收益",
                value:
                  benchmarkAvailable && m.benchmark_total_return != null ? (
                    <span className={pnlToneClass(m.benchmark_total_return)}>
                      {signedRatioPercent(m.benchmark_total_return)}
                    </span>
                  ) : (
                    "未知"
                  ),
              },
              { label: "对比基准", value: benchmarkLabel },
            ]}
          />

          <KpiCell
            title="最大回撤"
            tip="区间内净值从历史峰值回落到谷底的最大跌幅。"
            primary={maxDrawdownPercent(m.max_drawdown)}
            toneClass={hasDrawdown ? "text-loss-fg" : "text-foreground"}
            rows={[
              { label: "峰值 → 谷底", value: ddSpanText },
              { label: "修复日期", value: ddRecoveryText },
            ]}
          />

          <KpiCell
            title="夏普比率"
            tip="按日收益率计算的年化风险调整收益，无风险利率按 0% 折算（×√250）。"
            primary={m.sharpe_ratio != null ? roundDecimal(m.sharpe_ratio, 2) : "—"}
            rows={[
              {
                label: "卡玛比率",
                value: m.calmar_ratio != null ? roundDecimal(m.calmar_ratio, 2) : "—",
              },
              { label: "折算口径", value: "0.00% · √250" },
            ]}
          />

          <KpiCell
            title="日胜率"
            tip="有持仓或成交的活动交易日中，当日收益为正的天数占比。"
            primary={m.daily_win_rate != null ? unsignedRatioPercent(m.daily_win_rate) : "—"}
            rows={[
              {
                label: "正收益 / 活动日",
                value: `${m.positive_trading_days} / ${m.active_trading_days} 日`,
              },
              { label: "累计现金派息", value: `${yuan(m.total_cash_dividend)} 元` },
            ]}
          />

          <KpiCell
            title="卖出原单胜率"
            tip="按先进先出（FIFO）分摊买入成本和费用。同一卖出原单的成交合并后，盈利单数占有成交卖单数的比例。"
            aside={
              closedCount > 0 ? (
                <span className="font-mono text-2xs text-faint tabular-nums">
                  {closedCount} 张卖单
                </span>
              ) : undefined
            }
            primary={m.trade_win_rate != null ? unsignedRatioPercent(m.trade_win_rate) : "—"}
            bar={
              <div className="mt-2 flex h-1 w-full overflow-hidden rounded-full bg-muted">
                {winBarPct > 0 && <span className="bg-gain" style={{ width: `${winBarPct}%` }} />}
                {lossBarPct > 0 && <span className="bg-loss" style={{ width: `${lossBarPct}%` }} />}
              </div>
            }
            rows={[
              {
                label: "盈 / 亏单数",
                value:
                  closedCount > 0 ? `盈 ${m.win_trade_count} / 亏 ${m.loss_trade_count}` : "—",
              },
              {
                label: "扣费盈亏比",
                value: m.profit_loss_ratio != null ? roundDecimal(m.profit_loss_ratio, 2) : "—",
              },
            ]}
          />

          <KpiCell
            title="累计交易费用"
            tip="含普通股与场内 ETF 佣金、卖出印花税及过户费。"
            aside={
              <span className="font-mono text-2xs text-faint tabular-nums">
                年化换手 {roundDecimal(m.annualized_turnover, 2)} 倍
              </span>
            }
            primary={yuan(m.total_fees)}
            unit="元"
            rows={[
              { label: "佣金（股+ETF）", value: `${yuan(m.commission_fees)} 元` },
              {
                label: "印花税 / 过户费",
                value: `${yuan(m.stamp_tax_fees)} / ${yuan(m.transfer_fees)} 元`,
              },
            ]}
          />
        </div>
      </Card>
    </section>
  );
}

export interface BacktestReportDetailViewProps {
  reportId: string;
  extraLedgerTabs?: readonly BacktestExtraTab[];
  renderLedgersSection?: (ctx: {
    detail: BacktestReportDetail;
    activeUnitId: string | undefined;
    selectedDate: string | null;
    onClearDateFilter: () => void;
  }) => ReactNode;
}

export function BacktestReportDetailView({
  reportId,
  extraLedgerTabs,
  renderLedgersSection,
}: BacktestReportDetailViewProps) {
  const navigate = useNavigate();
  const [scopeId, setScopeId] = useState<string>("portfolio");
  const [benchmarkParam, setBenchmarkParam] = useState<string | null>(null);
  const [benchmarkChoice, setBenchmarkChoice] = useState<string>("");
  const [customEtfInput, setCustomEtfInput] = useState("");
  const [customEtfError, setCustomEtfError] = useState<string | null>(null);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [ledgerFilter, setLedgerFilter] = useState<LedgerFilter>();
  const [sourceRun, setSourceRun] = useState<string>();
  const [ledgerTab, setLedgerTab] = useState("orders");
  const [traceTarget, setTraceTarget] = useState<(IssueTarget & { request: number }) | null>(null);
  const [editingOpen, setEditingOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  useEffect(() => {
    setScopeId("portfolio");
    setBenchmarkParam(null);
    setBenchmarkChoice("");
    setCustomEtfInput("");
    setCustomEtfError(null);
    setSelectedDate(null);
    setLedgerFilter(undefined);
    setSourceRun(undefined);
    setLedgerTab("orders");
    setTraceTarget(null);
  }, [reportId]);

  const detailQuery = useQuery({
    ...backtestReportQueryOptions(reportId, benchmarkParam),
    placeholderData: keepPreviousData,
  });
  const detail = detailQuery.data;

  const benchmarkIndexOptions = useMemo(() => getBenchmarkIndexOptions(), []);
  const knownIndexValues = useMemo(
    () => new Set(benchmarkIndexOptions.map((o) => o.value)),
    [benchmarkIndexOptions],
  );

  const effectiveSelectValue = useMemo(() => {
    if (benchmarkChoice) return benchmarkChoice;
    if (!detail) return "SH000300";
    const tok = securityBenchmarkToken(detail.benchmark_security);
    return knownIndexValues.has(tok) ? tok : CUSTOM_ETF_OPTION;
  }, [benchmarkChoice, detail, knownIndexValues]);

  const benchmarkSelectItems = useMemo(() => {
    const map: Record<string, string> = {};
    for (const opt of benchmarkIndexOptions) {
      map[opt.value] = opt.label;
    }
    map[CUSTOM_ETF_OPTION] =
      detail && !knownIndexValues.has(securityBenchmarkToken(detail.benchmark_security))
        ? `自定义 ETF：${formatBenchmarkSecurity(detail.benchmark_security)}`
        : "自定义场内 ETF…";
    return map;
  }, [benchmarkIndexOptions, detail, knownIndexValues]);

  const cancelAction = useAction(async () => api.cancelBacktest(reportId));
  const deleteAction = useAction(async () => api.deleteBacktestReport(reportId));

  const activeScope: BacktestScopePerformance | null = useMemo(() => {
    if (!detail) return null;
    if (scopeId === "portfolio") return detail.portfolio ?? null;
    return detail.units.find((u) => u.scope_id === scopeId) ?? detail.portfolio ?? null;
  }, [detail, scopeId]);

  if (detailQuery.isPending && !detail) {
    return (
      <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-4 sm:p-5">
        <Skeleton className="h-10 w-80" />
        <Skeleton className="h-24 w-full rounded-xl" />
        <Skeleton className="h-56 w-full rounded-xl" />
      </div>
    );
  }

  if (detailQuery.error && !detail) {
    return (
      <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-4 sm:p-5">
        <div>
          <Link
            to="/backtests"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="size-3.5" />
            返回回测列表
          </Link>
        </div>
        <ErrorBanner error={detailQuery.error} />
      </div>
    );
  }

  if (!detail) return null;

  const { summary, locked_config: locked } = detail;
  const statusMeta = TASK_STATUS_META[summary.status];
  const isRunning = summary.status === "running" || summary.status === "queued";
  const volCapLabel = locked.matching.volume_participation_cap
    ? `量比上限 ${roundDecimal(ratioToPercentString(locked.matching.volume_participation_cap), 0)}%`
    : "量比不限";
  const slippageLabel = `滑点 ${locked.matching.slippage_value} ${locked.matching.slippage_mode === "ticks" ? "跳" : "bps"}`;
  const benchmarkLabel = formatBenchmarkSecurity(detail.benchmark_security);
  const activeUnitId =
    activeScope && activeScope.scope_id !== "portfolio" ? activeScope.scope_id : undefined;

  const selectDate = (next: string | null) => {
    setSelectedDate(next);
    setLedgerFilter(undefined);
    setSourceRun(undefined);
    setTraceTarget(null);
  };
  const toggleDay = (day: string) => selectDate(day === selectedDate ? null : day);
  const roundTraceTab: BacktestExtraTab = {
    value: "round-trace",
    label: "运行轮次追溯",
    count: detail.ledger_totals.runs,
    content: (
      <BacktestRoundTracePanel
        key={reportId + ":" + (sourceRun ?? traceTarget?.request ?? 0)}
        sourceRun={sourceRun}
        target={traceTarget}
        detail={detail}
        selectedDate={selectedDate}
        onSelectDate={selectDate}
      />
    ),
  };
  const mergedExtraTabs = extraLedgerTabs ? [roundTraceTab, ...extraLedgerTabs] : [roundTraceTab];

  const handleBenchmarkSelect = (next: string | null) => {
    if (!next) return;
    setBenchmarkChoice(next);
    setCustomEtfError(null);
    if (next !== CUSTOM_ETF_OPTION) {
      setBenchmarkParam(next);
    }
  };

  const applyCustomEtfBenchmark = () => {
    const parsed = resolveCustomEtfBenchmark(customEtfInput);
    if (!parsed.valid) {
      setCustomEtfError(parsed.error);
      return;
    }
    setCustomEtfError(null);
    setBenchmarkParam(parsed.benchmark);
  };

  return (
    <div className="mx-auto flex w-full max-w-[1560px] flex-col gap-4 p-4 sm:p-5">
      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <Link
                to="/backtests"
                className="inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-2xs font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
              >
                <ArrowLeft className="size-3.5" />
                返回回测列表
              </Link>
              <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
              {summary.origin === "canvas_replay" && <Badge tone="mute">画布回放转存</Badge>}
            </div>

            <h2 className="text-[16px] font-semibold tracking-[-0.015em] text-foreground">
              {summary.name}
            </h2>

            {summary.notes && <p className="text-xs text-muted-foreground">{summary.notes}</p>}

            <div className="flex flex-wrap items-center gap-1.5 pt-0.5 text-2xs">
              {locked.workflows.map((wf) => (
                <span
                  key={`${wf.workflow_id}:${wf.revision_id}`}
                  className="inline-flex items-center gap-1.5 rounded-md border border-border-soft bg-inset px-2 py-0.5 text-body"
                >
                  <span className="font-medium text-foreground">{wf.workflow_name}</span>
                  <span className="font-mono text-faint">
                    {wf.source_kind === "draft" ? "草稿快照" : shortId(wf.revision_id, "r-")}
                  </span>
                </span>
              ))}

              <Badge tone="mute" className="font-mono tabular-nums">
                {summary.start_date} ~ {summary.end_date}（{summary.trading_days_count} 交易日）
              </Badge>

              <Badge tone="mute">
                {locked.matching.matching_mode === "fine"
                  ? `精细模式（缺分笔${locked.matching.fine_fallback === "strict" ? "严格报错" : "自动降级"}）`
                  : "标准模式"}{" "}
                · {slippageLabel} · {volCapLabel}
              </Badge>

              {locked.formula_snapshots.length > 0 && (
                <Badge tone="mute" className="font-mono tabular-nums">
                  锁定公式快照 {locked.formula_snapshots.length} 项
                </Badge>
              )}

              {locked.units.map((u) => (
                <Badge key={u.unit_id} tone="mute" className="font-mono tabular-nums">
                  {u.name} · 起始总仓位 {formatPositionLimitPct(u.base_position_limit_pct)}
                </Badge>
              ))}
            </div>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-1.5">
            <RefreshButton
              tip="刷新报告详情"
              aria-label="刷新报告详情"
              refreshing={detailQuery.isRefetching}
              onRefresh={() => refetchAll(detailQuery)}
            />
            <Button
              type="button"
              size="sm"
              variant="secondary"
              onClick={() => setEditingOpen(true)}
            >
              <Pencil className="size-3.5" />
              编辑信息
            </Button>
            {isRunning ? (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                pending={cancelAction.pending}
                pendingText="取消中…"
                onClick={async () => {
                  const res = await cancelAction.run();
                  if (res) {
                    toast.success("已请求取消回测任务");
                    await refetchAll(detailQuery);
                  }
                }}
                className="text-fail-fg hover:border-fail-border hover:bg-fail-surface"
              >
                {!cancelAction.pending && <Square className="size-3 fill-current" />}
                取消回测
              </Button>
            ) : (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                aria-label="删除此回测报告"
                onClick={() => setDeleteOpen(true)}
                className="text-muted-foreground hover:text-fail-fg"
              >
                <Trash2 className="size-3.5" />
                删除报告
              </Button>
            )}
          </div>
        </div>

        {(summary.error || summary.status_reason) && (
          <Banner tone={summary.status === "failed" ? "fail" : "warn"} variant="inline">
            {summary.error?.message ?? summary.status_reason}
          </Banner>
        )}

        {isRunning && (
          <div className="space-y-2 rounded-lg border border-border-soft bg-inset/45 p-3">
            <Progress
              value={Math.min(100, Math.max(0, (Number(summary.progress.progress) || 0) * 100))}
              max={100}
              aria-label="当前报告回测推进进度"
              className="h-2"
            />
            <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-2xs text-muted-foreground tabular-nums">
              <span>
                当前日期{" "}
                <b className="font-semibold text-foreground">
                  {summary.progress.current_trading_date ?? "准备中"}
                </b>{" "}
                · 已完成 {summary.progress.completed_days} / {summary.progress.total_days} 日（
                {unsignedRatioPercent(summary.progress.progress, 2)}）
              </span>
              <span>
                轮次 {summary.progress.run_count} · 委托 {summary.progress.order_count} · 成交{" "}
                {summary.progress.fill_count}
              </span>
            </div>
          </div>
        )}
      </Card>

      {detailQuery.error && <ErrorBanner error={detailQuery.error} />}
      {cancelAction.error && <ErrorBanner error={cancelAction.error} />}
      {deleteAction.error && <ErrorBanner error={deleteAction.error} />}

      {detail.assumptions && (
        <BacktestAssumptionsBanner
          assumptions={detail.assumptions}
          onTrace={renderLedgersSection ? undefined : (target) => {
            setSelectedDate(null);
            setSourceRun(undefined);
            setLedgerFilter(undefined);
            setLedgerTab("round-trace");
            setTraceTarget((prev) => ({ ...target, request: (prev?.request ?? 0) + 1 }));
          }}
        />
      )}

      {activeScope && (
        <>
          <section className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-2xs font-medium text-muted-foreground">核算视角</span>
              <ToggleGroup
                aria-label="回测核算视角"
                value={[activeScope.scope_id]}
                onValueChange={(vals) => {
                  const next = vals[0];
                  if (next) setScopeId(next);
                }}
              >
                <ToggleGroupItem value="portfolio">
                  组合汇总（{detail.units.length} 单元）
                </ToggleGroupItem>
                {detail.units.map((u) => (
                  <ToggleGroupItem key={u.scope_id} value={u.scope_id} className="gap-1.5">
                    {u.unit_config && (
                      <EnvironmentDot
                        environment={u.unit_config.source_environment}
                        authorized
                      />
                    )}
                    <span>{u.name}</span>
                  </ToggleGroupItem>
                ))}
              </ToggleGroup>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <span className="text-2xs font-medium text-muted-foreground">对比基准</span>
              <div className="w-56">
                <Select
                  items={benchmarkSelectItems}
                  value={effectiveSelectValue}
                  onValueChange={handleBenchmarkSelect}
                >
                  <SelectTrigger size="sm" aria-label="报告内切换对比基准">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent align="end">
                    {benchmarkIndexOptions.map((opt) => (
                      <SelectItem key={opt.value} value={opt.value}>
                        {opt.label}
                      </SelectItem>
                    ))}
                    <SelectItem value={CUSTOM_ETF_OPTION}>自定义场内 ETF…</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              {effectiveSelectValue === CUSTOM_ETF_OPTION && (
                <form
                  className="flex items-center gap-1.5"
                  onSubmit={(e) => {
                    e.preventDefault();
                    applyCustomEtfBenchmark();
                  }}
                >
                  <Input
                    aria-label="报告内自定义基准 ETF 代码"
                    value={customEtfInput}
                    onChange={(e) => setCustomEtfInput(e.target.value)}
                    placeholder="如 510300"
                    className="h-7 w-28 font-mono text-xs tabular-nums"
                  />
                  <Button type="submit" size="sm" variant="secondary" className="h-7 px-2.5">
                    切换
                  </Button>
                </form>
              )}
            </div>
          </section>

          {customEtfError && (
            <Banner tone="warn" variant="inline" role="alert">
              {customEtfError}
            </Banner>
          )}

          <BacktestKpiGrid
            scope={activeScope}
            benchmarkLabel={benchmarkLabel}
            benchmarkAvailable={detail.benchmark_available}
          />

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            <Card className="overflow-hidden xl:col-span-7">
              <CardHeader
                title={`净值曲线（${activeScope.name}）`}
                aside={<span className="font-mono tabular-nums">起始净值 1.0000</span>}
              />
              <BacktestNavChart
                data={activeScope.equity_curve}
                benchmarkLabel={benchmarkLabel}
                selectedDate={selectedDate}
                onSelectDate={toggleDay}
              />
            </Card>

            <Card className="overflow-hidden xl:col-span-5">
              <CardHeader
                title={`水下回撤曲线（${activeScope.name}）`}
                aside={
                  <span className="font-mono text-loss-fg tabular-nums">
                    最大回撤 {maxDrawdownPercent(activeScope.metrics.max_drawdown)}
                  </span>
                }
              />
              <BacktestDrawdownChart
                data={activeScope.equity_curve}
                selectedDate={selectedDate}
                onSelectDate={toggleDay}
              />
            </Card>
          </div>
          <BacktestAnalysis
            key={reportId}
            scope={activeScope}
            detail={detail}
            selectedDate={selectedDate}
            onSelectDay={(date, tab) => {
              selectDate(date);
              setLedgerTab(tab ?? "fills");
            }}
            onLedger={(filter, unit) => {
              selectDate(null);
              if (unit) setScopeId(unit);
              setLedgerFilter(filter);
              setLedgerTab("orders");
            }}
          />
        </>
      )}

      {renderLedgersSection ? (
        renderLedgersSection({
          detail,
          activeUnitId,
          selectedDate,
          onClearDateFilter: () => setSelectedDate(null),
        })
      ) : (
        <BacktestLedgersCard
          detail={detail}
          activeTab={ledgerTab}
          onTabChange={(tab) => {
            setTraceTarget(null);
            setSourceRun(undefined);
            if (tab === "round-trace") setLedgerFilter(undefined);
            setLedgerTab(tab);
          }}
          activeUnitId={activeUnitId}
          selectedDate={selectedDate}
          filter={ledgerFilter}
          onOpenRun={(id) => {
            selectDate(null);
            setSourceRun(id);
            setLedgerTab("round-trace");
          }}
          onClearDateFilter={() => selectDate(null)}
          extraTabs={mergedExtraTabs}
        />
      )}

      <EditBacktestDialog
        report={editingOpen ? summary : null}
        onClose={() => setEditingOpen(false)}
        onSaved={() => {
          void refetchAll(detailQuery);
        }}
      />

      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        tone="danger"
        title="确认删除回测报告"
        description={
          <>
            即将永久删除回测报告「{summary.name}」及其全部资产曲线、账本流水与轮次记录。该操作不可撤销。
          </>
        }
        confirmLabel="确认删除"
        pending={deleteAction.pending}
        onConfirm={async () => {
          const res = await deleteAction.run();
          if (res) {
            toast.success("已删除回测报告", summary.name);
            void navigate({ to: "/backtests" });
          }
        }}
      />
    </div>
  );
}
