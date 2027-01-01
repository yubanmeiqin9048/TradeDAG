import { ArrowRight, X } from "lucide-react";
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
    <div className="flex min-w-0 flex-col px-3.5 py-2.5">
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
            "font-mono text-[18px] leading-none font-semibold tracking-tight tabular-nums",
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
      <dl className="mt-1.5 space-y-0.5 text-[11px] leading-snug">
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
              <div className="mt-1.5 flex h-1 w-full overflow-hidden rounded-full bg-muted">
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
type SidePanelMode = "monthly" | "drawdowns" | "units";

export function BacktestOverviewView({
  detail,
  scope,
  benchmarkLabel,
  selectedDate,
  onToggleDate,
  onOpenDiagnostics,
  onOpenAttribution,
  onOpenPeriods,
  onOpenDrawdown,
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
  onOpenPeriods: () => void;
  onOpenDrawdown: () => void;
  onOpenDayLedger: (date: string, tab: "orders" | "fills" | "positions") => void;
  onOpenDayTrace: (date: string) => void;
  onSelectUnit: (unitId: string) => void;
}) {
  const [auxMode, setAuxMode] = useState<AuxChartMode>("drawdown");
  const [sideMode, setSideMode] = useState<SidePanelMode>("monthly");

  const showUnitsTab = scope.scope_id === "portfolio" && detail.units.length > 1;
  const resolvedSideMode: SidePanelMode =
    sideMode === "units" && !showUnitsTab ? "monthly" : sideMode;

  const selectedPoint = selectedDate
    ? scope.equity_curve.find((pt) => pt.trading_date === selectedDate)
    : undefined;
  const monthlyRows = [...scope.risk.monthly_returns].reverse();
  const drawdowns = scope.risk.drawdowns;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3.5 sm:p-4 xl:overflow-hidden">
      {detail.assumptions && (
        <BacktestHealthStrip
          assumptions={detail.assumptions}
          onOpenDiagnostics={onOpenDiagnostics}
        />
      )}

      {detail.summary.notes && (
        <p className="flex-none text-xs text-muted-foreground">{detail.summary.notes}</p>
      )}

      <BacktestKpiGrid
        scope={scope}
        benchmarkLabel={benchmarkLabel}
        benchmarkAvailable={detail.benchmark_available}
      />

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-12">
        <div className="flex min-h-0 flex-col gap-3 xl:col-span-8">
          <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
            <CardHeader
              title={`净值曲线（${scope.name}）`}
              aside={<span className="font-mono tabular-nums">起始净值 1.0000</span>}
            />
            <BacktestNavChart
              data={scope.equity_curve}
              benchmarkLabel={benchmarkLabel}
              selectedDate={selectedDate}
              onSelectDate={onToggleDate}
            />
          </Card>

          <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
            <CardHeader
              title={
                auxMode === "drawdown"
                  ? `水下回撤（${scope.name}）`
                  : auxMode === "position"
                    ? `每日仓位（${scope.name}）`
                    : `每日盈亏（${scope.name}）`
              }
              aside={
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
              }
            />
            {auxMode === "drawdown" ? (
              <BacktestDrawdownChart
                data={scope.equity_curve}
                selectedDate={selectedDate}
                onSelectDate={onToggleDate}
              />
            ) : auxMode === "position" ? (
              <BacktestPositionChart
                data={scope.equity_curve}
                selectedDate={selectedDate}
                onSelectDate={onToggleDate}
              />
            ) : (
              <BacktestDailyPnlChart
                data={scope.equity_curve}
                selectedDate={selectedDate}
                onSelectDate={onToggleDate}
              />
            )}
          </Card>
        </div>

        <Card className="flex min-h-[320px] flex-col overflow-hidden xl:col-span-4 xl:min-h-0">
          {selectedPoint && (
            <div
              role="region"
              aria-label="当日概览"
              className="flex-none space-y-2 border-b border-border-soft bg-inset/55 px-3.5 py-2.5 text-2xs"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-xs font-semibold text-foreground tabular-nums">
                  {selectedPoint.trading_date}
                </span>
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  className="size-6"
                  aria-label="取消选中交易日"
                  onClick={() => onToggleDate(selectedPoint.trading_date)}
                >
                  <X className="size-3" />
                </Button>
              </div>
              <dl className="grid grid-cols-2 gap-x-3 gap-y-1 font-mono tabular-nums">
                <div className="flex justify-between gap-1">
                  <dt className="text-faint">净值</dt>
                  <dd className="font-semibold text-foreground">{roundDecimal(selectedPoint.nav, 4)}</dd>
                </div>
                <div className="flex justify-between gap-1">
                  <dt className="text-faint">日盈亏</dt>
                  <dd className={cn("font-semibold", pnlToneClass(selectedPoint.daily_pnl))}>
                    {signedYuan(selectedPoint.daily_pnl)}
                  </dd>
                </div>
                <div className="flex justify-between gap-1">
                  <dt className="text-faint">总仓位</dt>
                  <dd className="text-foreground">
                    {unsignedRatioPercent(selectedPoint.exposure.position_ratio)}
                  </dd>
                </div>
                <div className="flex justify-between gap-1">
                  <dt className="text-faint">持仓/成交</dt>
                  <dd className="text-foreground">
                    {selectedPoint.holding_count} 只 / {selectedPoint.fill_count} 笔
                  </dd>
                </div>
              </dl>
              <div className="flex flex-wrap gap-1.5 pt-0.5">
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  className="h-6 px-2 text-2xs"
                  onClick={() => onOpenDayLedger(selectedPoint.trading_date, "fills")}
                >
                  当日成交
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  className="h-6 px-2 text-2xs"
                  onClick={() => onOpenDayLedger(selectedPoint.trading_date, "positions")}
                >
                  当日持仓
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  className="h-6 px-2 text-2xs"
                  onClick={() => onOpenDayTrace(selectedPoint.trading_date)}
                >
                  追溯轮次
                </Button>
              </div>
            </div>
          )}

          <div className="flex flex-none items-center justify-between gap-2 border-b border-border-soft px-3.5 py-2">
            <ToggleGroup
              value={[resolvedSideMode]}
              onValueChange={(vals) => {
                const next = vals[0] as SidePanelMode | undefined;
                if (next) setSideMode(next);
              }}
              aria-label="侧栏切换"
            >
              <ToggleGroupItem value="monthly" className="h-6 px-2 text-2xs">
                月度收益
              </ToggleGroupItem>
              <ToggleGroupItem value="drawdowns" className="h-6 px-2 text-2xs">
                回撤区间
              </ToggleGroupItem>
              {showUnitsTab && (
                <ToggleGroupItem value="units" className="h-6 px-2 text-2xs">
                  单元对比
                </ToggleGroupItem>
              )}
            </ToggleGroup>

            {resolvedSideMode === "monthly" && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-6 gap-0.5 px-1.5 text-2xs"
                onClick={onOpenPeriods}
              >
                全部
                <ArrowRight className="size-3" />
              </Button>
            )}
            {resolvedSideMode === "drawdowns" && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-6 gap-0.5 px-1.5 text-2xs"
                onClick={onOpenDrawdown}
              >
                详情
                <ArrowRight className="size-3" />
              </Button>
            )}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            {resolvedSideMode === "monthly" &&
              (monthlyRows.length === 0 ? (
                <p className="px-4 py-5 text-xs text-muted-foreground">暂无月度收益统计。</p>
              ) : (
                <DataTable aria-label="月度收益速览">
                  <DataTableHeader>
                    <tr>
                      <DataTableHead>月份</DataTableHead>
                      <DataTableHead numeric>收益率</DataTableHead>
                      <DataTableHead numeric>超额</DataTableHead>
                      <DataTableHead numeric>盈亏（元）</DataTableHead>
                    </tr>
                  </DataTableHeader>
                  <DataTableBody>
                    {monthlyRows.map((m) => (
                      <DataTableRow key={`${m.start_date}:${m.end_date}`}>
                        <DataTableCell>
                          <button
                            type="button"
                            className="cursor-pointer font-mono text-2xs font-medium text-primary hover:underline"
                            onClick={() =>
                              onOpenAttribution({ start_date: m.start_date, end_date: m.end_date })
                            }
                          >
                            {m.start_date.slice(0, 7)}
                            {m.partial ? "（部分）" : ""} ↗
                          </button>
                        </DataTableCell>
                        <DataTableCell
                          numeric
                          className={cn("font-semibold", pnlToneClass(m.return_rate))}
                        >
                          {signedRatioPercent(m.return_rate)}
                        </DataTableCell>
                        <DataTableCell numeric className={pnlToneClass(m.excess_return)}>
                          {signedRatioPercent(m.excess_return)}
                        </DataTableCell>
                        <DataTableCell numeric className={pnlToneClass(m.pnl)}>
                          {signedYuan(m.pnl)}
                        </DataTableCell>
                      </DataTableRow>
                    ))}
                  </DataTableBody>
                </DataTable>
              ))}

            {resolvedSideMode === "drawdowns" &&
              (drawdowns.length === 0 ? (
                <p className="px-4 py-5 text-xs text-muted-foreground">
                  区间内没有低于前期峰值的交易日。
                </p>
              ) : (
                <DataTable aria-label="主要回撤区间">
                  <DataTableHeader>
                    <tr>
                      <DataTableHead>峰值 → 谷底</DataTableHead>
                      <DataTableHead numeric>深度</DataTableHead>
                      <DataTableHead numeric>水下</DataTableHead>
                      <DataTableHead numeric>归因</DataTableHead>
                    </tr>
                  </DataTableHeader>
                  <DataTableBody>
                    {drawdowns.map((d, idx) => (
                      <DataTableRow key={`${d.start_date}:${d.trough_date}:${idx}`}>
                        <DataTableCell className="font-mono text-2xs tabular-nums">
                          {d.initial_peak ? "初始" : d.peak_date.slice(5)} → {d.trough_date.slice(5)}
                        </DataTableCell>
                        <DataTableCell numeric className="font-semibold text-loss-fg">
                          {maxDrawdownPercent(d.depth)}
                        </DataTableCell>
                        <DataTableCell numeric className="text-muted-foreground">
                          {d.underwater_days} 天
                        </DataTableCell>
                        <DataTableCell numeric>
                          <button
                            type="button"
                            className="cursor-pointer text-2xs font-medium text-primary hover:underline"
                            onClick={() =>
                              onOpenAttribution({ start_date: d.start_date, end_date: d.trough_date })
                            }
                          >
                            归因 ↗
                          </button>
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
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {detail.units.map((u) => (
                    <DataTableRow key={u.scope_id}>
                      <DataTableCell>
                        <button
                          type="button"
                          className="inline-flex cursor-pointer items-center gap-1.5 font-medium text-foreground hover:text-primary hover:underline"
                          onClick={() => onSelectUnit(u.scope_id)}
                        >
                          {u.unit_config && (
                            <EnvironmentDot
                              environment={u.unit_config.source_environment}
                              authorized
                            />
                          )}
                          <span>{u.name}</span>
                        </button>
                      </DataTableCell>
                      <DataTableCell
                        numeric
                        className={cn("font-semibold", pnlToneClass(u.metrics.total_return))}
                      >
                        {signedRatioPercent(u.metrics.total_return)}
                      </DataTableCell>
                      <DataTableCell
                        numeric
                        className={
                          Number(u.metrics.max_drawdown) > 0 ? "text-loss-fg" : "text-foreground"
                        }
                      >
                        {maxDrawdownPercent(u.metrics.max_drawdown)}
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
  );
}
