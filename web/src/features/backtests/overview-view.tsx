import { ArrowRight, ArrowUpRight, X } from "lucide-react";
import { useState, type ReactNode } from "react";

import type { BacktestReportDetail, BacktestScopePerformance } from "@/shared/api/resources";
import { EnvironmentDot } from "@/shared/components/environment-pill";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { HelpTip } from "@/shared/ui/tooltip";
import { signedYuan } from "@/shared/lib/decimal";
import { UNKNOWN, roundDecimal, yuan } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";
import { formatPositionLimitPct } from "@/features/units-account/shared";

import {
  BacktestDailyPnlChart,
  BacktestDrawdownChart,
  BacktestNavChart,
  BacktestPositionChart,
} from "./charts";
import { BacktestHealthStrip } from "./diagnostics-view";
import {
  maxDrawdownPercent,
  pnlToneClass,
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
    <div className="flex min-w-0 flex-col px-3.5 py-2">
      <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
        <span className="inline-flex min-w-0 items-center gap-1">
          <span className="truncate">{title}</span>
          {tip && <HelpTip content={tip} label={`${title}说明`} />}
        </span>
        {aside}
      </div>
      <div className="mt-1 flex items-baseline gap-1.5">
        <span
          className={cn(
            "font-mono text-[17px] leading-none font-semibold tracking-tight tabular-nums",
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
      <dl className="mt-1.5 text-[11px] leading-4">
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
  const ddRecoveryText = !hasDrawdown ? "—" : m.max_drawdown_recovery_date ?? "尚未修复";

  return (
    <section aria-label="核心回测绩效指标" className="flex-none">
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
            tip="按日收益率计算的年化风险调整收益，无风险利率按 0%、每年 250 个交易日折算。"
            primary={m.sharpe_ratio != null ? roundDecimal(m.sharpe_ratio, 2) : "—"}
            rows={[
              {
                label: "索提诺比率",
                value: m.sortino_ratio != null ? roundDecimal(m.sortino_ratio, 2) : "—",
              },
              {
                label: "卡玛比率",
                value: m.calmar_ratio != null ? roundDecimal(m.calmar_ratio, 2) : "—",
              },
              {
                label: "年化波动率",
                value: unsignedRatioPercent(scope.risk.annualized_volatility),
              },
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
              <div className="mt-1 flex h-1 w-full overflow-hidden rounded-full bg-muted">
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

type AuxChartMode = "drawdown" | "position" | "daily_pnl";
type SidePanelMode = "monthly" | "excess" | "drawdowns" | "units";
type PeriodReturn = BacktestScopePerformance["risk"]["monthly_returns"][number];

const MONTHS = ["1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"];

/** 收益热力格：盈利红、亏损绿（A 股习惯），深浅按本表最大绝对收益分三档。 */
function returnCellTone(ratio: string | null | undefined, maxAbs: number): string {
  const v = Number(ratio);
  if (ratio == null || !Number.isFinite(v)) return "text-faint";
  if (v === 0) return "bg-muted text-muted-foreground";
  const level = maxAbs > 0 ? Math.abs(v) / maxAbs : 0;
  if (v > 0) return level > 0.6 ? "bg-gain/30 text-gain-fg" : level > 0.25 ? "bg-gain/18 text-gain-fg" : "bg-gain/8 text-gain-fg";
  return level > 0.6 ? "bg-loss/30 text-loss-fg" : level > 0.25 ? "bg-loss/18 text-loss-fg" : "bg-loss/8 text-loss-fg";
}

/** 月份为行、年份为列的收益矩阵，末行为全年；适合窄侧栏。点击单元格打开该期间的收益归因。 */
export function MonthlyReturnsGrid({
  monthly,
  yearly,
  showExcess,
  benchmarkLabel,
  benchmarkAvailable,
  onOpen,
}: {
  monthly: readonly PeriodReturn[];
  yearly: readonly PeriodReturn[];
  showExcess: boolean;
  benchmarkLabel: string;
  benchmarkAvailable: boolean;
  onOpen: (range: { start_date: string; end_date: string }) => void;
}) {
  const metric = showExcess ? "超额" : "收益";
  const years = [...new Set(monthly.map((m) => m.start_date.slice(0, 4)))].sort();
  if (years.length === 0) {
    return <p className="px-4 py-5 text-xs text-muted-foreground">暂无月度{metric}统计。</p>;
  }
  const byKey = new Map(monthly.map((m) => [m.start_date.slice(0, 7), m]));
  const yearByKey = new Map(yearly.map((y) => [y.start_date.slice(0, 4), y]));
  const excess = (period: PeriodReturn) => benchmarkAvailable ? period.excess_return : null;
  const rate = (period: PeriodReturn) => showExcess ? excess(period) : period.return_rate;
  const maxAbs = monthly.reduce((max, month) => {
    const value = rate(month);
    return value == null ? max : Math.max(max, Math.abs(Number(value)));
  }, 0);
  const places = years.length > 3 ? 1 : 2;

  function cell(period: PeriodReturn | undefined, label: string, annual = false) {
    if (!period) {
      return <span className="flex h-full items-center justify-end px-2 font-mono text-2xs text-faint">—</span>;
    }
    const value = rate(period);
    const tone = annual
      ? cn("bg-inset font-semibold ring-1 ring-border-soft", value == null ? "text-faint" : pnlToneClass(value))
      : returnCellTone(value, maxAbs);
    const partial = period.partial ? "（部分覆盖）" : "";
    const benchmark = benchmarkAvailable ? period.benchmark_return : null;
    const title = [
      `${period.start_date} ~ ${period.end_date}${partial}`,
      `收益 ${signedRatioPercent(period.return_rate)} · 超额 ${signedRatioPercent(excess(period))}`,
      `基准 ${benchmarkLabel} ${benchmark == null ? "缺失" : signedRatioPercent(benchmark)}`,
      `盈亏 ${signedYuan(period.pnl)} 元`,
    ].join("\n");
    return (
      <button
        type="button"
        onClick={() => onOpen({ start_date: period.start_date, end_date: period.end_date })}
        aria-label={`${label}${metric} ${signedRatioPercent(value)}${partial}，查看归因`}
        title={title}
        className={cn(
          "flex h-full w-full cursor-pointer items-center justify-end rounded-[5px] px-2 font-mono text-2xs font-medium tabular-nums transition-[filter] hover:brightness-110 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
          tone,
          period.partial && "italic",
        )}
      >
        {value == null ? "—" : signedRatioPercent(value, places)}
      </button>
    );
  }

  return (
    <table
      aria-label={`月度${metric}矩阵`}
      aria-description={showExcess ? `基准 ${benchmarkLabel}` : undefined}
      className="w-full table-fixed border-separate border-spacing-x-[3px] border-spacing-y-px px-2.5 pb-2"
    >
      <thead>
        <tr className="text-2xs text-faint">
          <th className="w-12 py-1 pl-1.5 text-left font-normal">月份</th>
          {years.map((y) => (
            <th key={y} className="px-2 py-1 text-right font-mono font-medium text-muted-foreground tabular-nums">
              {y}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {MONTHS.map((m, i) => (
          <tr key={m} className="h-5">
            <th className="pl-1.5 text-left text-2xs font-normal text-muted-foreground">{m}</th>
            {years.map((year) => {
              const period = byKey.get(`${year}-${String(i + 1).padStart(2, "0")}`);
              return (
                <td key={year} className="p-0">
                  {cell(period, `${year} 年 ${m}`)}
                </td>
              );
            })}
          </tr>
        ))}
        <tr className="h-6">
          <th className="pl-1.5 text-left text-2xs font-medium text-foreground">全年</th>
          {years.map((year) => (
            <td key={year} className="p-0 pt-1">
              {cell(yearByKey.get(year), `${year} 年全年`, true)}
            </td>
          ))}
        </tr>
      </tbody>
    </table>
  );
}

export function BacktestOverviewView({
  detail,
  scope,
  benchmarkLabel,
  selectedDate,
  onToggleDate,
  onOpenDiagnostics,
  onOpenAttribution,
  onOpenRisk,
  onOpenDayLedger,
  onOpenDayTrace,
  onSelectUnit,
}: {
  detail: BacktestReportDetail;
  scope: BacktestScopePerformance;
  benchmarkLabel: string;
  selectedDate: string | null;
  onToggleDate: (date: string) => void;
  onOpenDiagnostics: () => void;
  onOpenAttribution: (range: { start_date: string; end_date: string }) => void;
  onOpenRisk: (tab: "risk" | "calendar") => void;
  onOpenDayLedger: (date: string, tab: "orders" | "fills" | "positions") => void;
  onOpenDayTrace: (date: string) => void;
  onSelectUnit: (unitId: string) => void;
}) {
  const [auxMode, setAuxMode] = useState<AuxChartMode>("drawdown");
  const [logScale, setLogScale] = useState(false);
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  const showUnitsTab = scope.scope_id === "portfolio" && detail.units.length > 1;
  const [sideMode, setSideMode] = useState<SidePanelMode>("monthly");
  const resolvedSideMode: SidePanelMode = sideMode === "units" && !showUnitsTab ? "monthly" : sideMode;
  const showMonthly = resolvedSideMode === "monthly" || resolvedSideMode === "excess";
  const drawdowns = scope.risk.drawdowns;
  const hasSelection = Boolean(
    selectedDate && scope.equity_curve.some((pt) => pt.trading_date === selectedDate),
  );

  const chartSync = {
    data: scope.equity_curve,
    selectedDate,
    onSelectDate: onToggleDate,
    hoverDate,
    onHoverDate: setHoverDate,
  };

  const dayActions = hasSelection && selectedDate && (
    <>
      <Button type="button" size="sm" variant="secondary" className="h-6 px-2 text-2xs" onClick={() => onOpenDayLedger(selectedDate, "fills")}>
        当日成交
      </Button>
      <Button type="button" size="sm" variant="secondary" className="h-6 px-2 text-2xs" onClick={() => onOpenDayLedger(selectedDate, "positions")}>
        当日持仓
      </Button>
      <Button type="button" size="sm" variant="secondary" className="h-6 px-2 text-2xs" onClick={() => onOpenDayTrace(selectedDate)}>
        追溯轮次
      </Button>
      <Button
        type="button"
        size="icon"
        variant="ghost"
        className="size-6"
        aria-label="取消选中交易日"
        onClick={() => onToggleDate(selectedDate)}
      >
        <X className="size-3" />
      </Button>
    </>
  );

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      {/* 宽屏按视口高度排成一屏；视口过矮时由最小高度兜底改为滚动，避免图表被裁切。 */}
      <div className="flex flex-col gap-3 p-3.5 sm:p-4 xl:h-full xl:min-h-[650px]">
        {detail.assumptions && (
          <BacktestHealthStrip
            assumptions={detail.assumptions}
            unitSelected={scope.scope_id !== "portfolio"}
            onOpenDiagnostics={onOpenDiagnostics}
          />
        )}

        {detail.summary.notes && <p className="flex-none truncate text-xs text-muted-foreground">{detail.summary.notes}</p>}

        <BacktestKpiGrid
          scope={scope}
          benchmarkLabel={benchmarkLabel}
          benchmarkAvailable={detail.benchmark_available}
        />

        <div className="grid grid-cols-1 gap-3 xl:min-h-0 xl:flex-1 xl:grid-cols-12">
          <Card className="flex flex-col overflow-hidden xl:col-span-8 xl:min-h-0">
            <CardHeader
              title={
                <>
                  净值曲线（{scope.name}）
                  <HelpTip content="点击曲线选中交易日，可查看当日成交、持仓与轮次；再次点击同一天取消。" label="净值曲线说明" />
                </>
              }
              aside={
                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant={logScale ? "secondary" : "ghost"}
                    aria-pressed={logScale}
                    className={cn("h-6 px-2 text-2xs", logScale && "ring-1 ring-border")}
                    onClick={() => setLogScale((prev) => !prev)}
                  >
                    对数
                  </Button>
                  <ToggleGroup
                    value={[auxMode]}
                    onValueChange={(vals) => {
                      const next = vals[0] as AuxChartMode | undefined;
                      if (next) setAuxMode(next);
                    }}
                    aria-label="图表切换"
                  >
                    <ToggleGroupItem value="drawdown" className="h-6 px-2 text-2xs">
                      水下回撤
                    </ToggleGroupItem>
                    <ToggleGroupItem value="position" className="h-6 px-2 text-2xs">
                      每日仓位
                    </ToggleGroupItem>
                    <ToggleGroupItem value="daily_pnl" className="h-6 px-2 text-2xs">
                      每日盈亏
                    </ToggleGroupItem>
                  </ToggleGroup>
                </div>
              }
            />
            <div className="flex min-h-[190px] flex-[2] flex-col">
              <BacktestNavChart
                {...chartSync}
                fill
                logScale={logScale}
                benchmarkLabel={benchmarkLabel}
                height={230}
                dateLabels={false}
                readoutExtra={dayActions}
              />
            </div>
            <div className="flex min-h-[96px] flex-1 flex-col border-t border-border-soft/70">
              {auxMode === "drawdown" ? (
                <BacktestDrawdownChart {...chartSync} fill height={120} readout={false} />
              ) : auxMode === "position" ? (
                <BacktestPositionChart {...chartSync} fill height={120} readout={false} />
              ) : (
                <BacktestDailyPnlChart {...chartSync} fill height={120} readout={false} />
              )}
            </div>
          </Card>

          <Card className="flex min-h-[360px] flex-col overflow-hidden xl:col-span-4 xl:min-h-0">
            <CardHeader
              className="gap-x-1 px-3"
              title={
                <ToggleGroup<SidePanelMode>
                  value={[resolvedSideMode]}
                  onValueChange={(vals) => {
                    if (vals[0]) setSideMode(vals[0]);
                  }}
                  aria-label="侧栏切换"
                >
                  <ToggleGroupItem value="monthly" className="h-6 px-1.5 text-2xs">
                    月度收益
                  </ToggleGroupItem>
                  <ToggleGroupItem value="excess" className="h-6 px-1.5 text-2xs" title={`基准 ${benchmarkLabel}`}>
                    月度超额
                  </ToggleGroupItem>
                  <ToggleGroupItem value="drawdowns" className="h-6 px-1.5 text-2xs">
                    回撤区间
                  </ToggleGroupItem>
                  {showUnitsTab && (
                    <ToggleGroupItem value="units" className="h-6 px-1.5 text-2xs">
                      单元对比
                    </ToggleGroupItem>
                  )}
                </ToggleGroup>
              }
              aside={
                resolvedSideMode !== "units" && (
                  <Button type="button" size="sm" variant="ghost" className="h-6 gap-0.5 px-1.5 text-2xs" onClick={() => onOpenRisk(showMonthly ? "calendar" : "risk")}>
                    明细
                    <ArrowRight className="size-3" />
                  </Button>
                )
              }
            />

            <div className="min-h-0 flex-1 overflow-y-auto">
              {showMonthly && (
                <MonthlyReturnsGrid
                  monthly={scope.risk.monthly_returns}
                  yearly={scope.risk.yearly_returns}
                  showExcess={resolvedSideMode === "excess"}
                  benchmarkLabel={benchmarkLabel}
                  benchmarkAvailable={detail.benchmark_available}
                  onOpen={onOpenAttribution}
                />
              )}

              {resolvedSideMode === "drawdowns" &&
                (drawdowns.length === 0 ? (
                  <p className="px-4 py-5 text-xs text-muted-foreground">区间内没有低于前期峰值的交易日。</p>
                ) : (
                  <DataTable aria-label="主要回撤区间">
                    <DataTableHeader>
                      <tr>
                        <DataTableHead>峰值 → 谷底</DataTableHead>
                        <DataTableHead numeric>深度</DataTableHead>
                        <DataTableHead numeric>水下</DataTableHead>
                        <DataTableHead numeric>修复</DataTableHead>
                      </tr>
                    </DataTableHeader>
                    <DataTableBody>
                      {drawdowns.map((d, idx) => (
                        <DataTableRow key={`${d.start_date}:${d.trough_date}:${idx}`}>
                          <DataTableCell className="font-mono text-2xs whitespace-nowrap tabular-nums">
                            <button
                              type="button"
                              className="inline-flex cursor-pointer items-center gap-0.5 text-primary hover:underline"
                              title="查看该回撤区间的收益归因"
                              onClick={() => onOpenAttribution({ start_date: d.start_date, end_date: d.trough_date })}
                            >
                              {d.initial_peak ? "初始" : d.peak_date.slice(2)} → {d.trough_date.slice(5)}
                              <ArrowUpRight className="size-3" />
                            </button>
                          </DataTableCell>
                          <DataTableCell numeric className="font-semibold text-loss-fg">
                            {maxDrawdownPercent(d.depth)}
                          </DataTableCell>
                          <DataTableCell numeric className="text-muted-foreground">
                            {d.underwater_days} 日
                          </DataTableCell>
                          <DataTableCell numeric className={d.recovery_date ? "text-muted-foreground" : "text-warn-fg"}>
                            {d.recovery_date ? d.recovery_date.slice(5) : "未修复"}
                          </DataTableCell>
                        </DataTableRow>
                      ))}
                    </DataTableBody>
                  </DataTable>
                ))}

              {resolvedSideMode === "units" && showUnitsTab && (
                <DataTable aria-label="回测单元速览">
                  <DataTableHeader>
                    <tr>
                      <DataTableHead>回测单元</DataTableHead>
                      <DataTableHead numeric>累计收益</DataTableHead>
                      <DataTableHead numeric>最大回撤</DataTableHead>
                      <DataTableHead numeric>夏普</DataTableHead>
                    </tr>
                  </DataTableHeader>
                  <DataTableBody>
                    {detail.units.map((u) => (
                      <DataTableRow key={u.scope_id}>
                        <DataTableCell>
                          <button
                            type="button"
                            className="inline-flex max-w-[150px] cursor-pointer items-center gap-1.5 font-medium text-foreground hover:text-primary hover:underline"
                            title={`${u.name} · 期末资产 ${yuan(u.ending_equity)} 元`}
                            onClick={() => onSelectUnit(u.scope_id)}
                          >
                            {u.unit_config && (
                              <EnvironmentDot environment={u.unit_config.source_environment} authorized />
                            )}
                            <span className="truncate">{u.name}</span>
                          </button>
                        </DataTableCell>
                        <DataTableCell numeric className={cn("font-semibold", pnlToneClass(u.metrics.total_return))}>
                          {signedRatioPercent(u.metrics.total_return)}
                        </DataTableCell>
                        <DataTableCell
                          numeric
                          className={Number(u.metrics.max_drawdown) > 0 ? "text-loss-fg" : "text-foreground"}
                        >
                          {maxDrawdownPercent(u.metrics.max_drawdown)}
                        </DataTableCell>
                        <DataTableCell numeric>
                          {u.metrics.sharpe_ratio != null ? roundDecimal(u.metrics.sharpe_ratio, 2) : "—"}
                        </DataTableCell>
                      </DataTableRow>
                    ))}
                  </DataTableBody>
                </DataTable>
              )}
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
