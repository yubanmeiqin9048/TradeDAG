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

type AuxChartMode = "drawdown" | "position" | "daily_pnl";

export function BacktestOverviewView({
  detail,
  scope,
  benchmarkLabel,
  selectedDate,
  onToggleDate,
  onOpenDiagnostics,
  onOpenAttribution,
  onOpenAnalytics,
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
  onOpenAnalytics: (sub: "risk" | "attribution" | "trades" | "capital" | "calendar") => void;
  onOpenDayLedger: (date: string, sub: "orders" | "fills" | "positions") => void;
  onOpenDayTrace: (date: string) => void;
  onSelectUnit: (unitId: string) => void;
}) {
  const [auxMode, setAuxMode] = useState<AuxChartMode>("drawdown");

  const selectedPoint = selectedDate
    ? scope.equity_curve.find((pt) => pt.trading_date === selectedDate)
    : undefined;
  const recentMonths = [...scope.risk.monthly_returns].reverse().slice(0, 8);
  const topDrawdowns = scope.risk.drawdowns.slice(0, 5);
  const showUnitSummary = scope.scope_id === "portfolio" && detail.units.length > 1;

  return (
    <div className="space-y-4">
      {detail.assumptions && (
        <BacktestHealthStrip
          assumptions={detail.assumptions}
          onOpenDiagnostics={onOpenDiagnostics}
        />
      )}

      <BacktestKpiGrid
        scope={scope}
        benchmarkLabel={benchmarkLabel}
        benchmarkAvailable={detail.benchmark_available}
      />

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        <Card className="overflow-hidden xl:col-span-7">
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

        <Card className="overflow-hidden xl:col-span-5">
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
                aria-label="辅助图表视图切换"
              >
                <ToggleGroupItem value="drawdown" className="h-6 px-2 text-2xs">
                  回撤
                </ToggleGroupItem>
                <ToggleGroupItem value="position" className="h-6 px-2 text-2xs">
                  仓位
                </ToggleGroupItem>
                <ToggleGroupItem value="daily_pnl" className="h-6 px-2 text-2xs">
                  日盈亏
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

      {selectedPoint && (
        <div
          role="region"
          aria-label="已选交易日速览与跳转"
          className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-border bg-card px-4 py-2.5 text-xs shadow-surface"
        >
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono tabular-nums">
            <span className="font-semibold text-foreground">{selectedPoint.trading_date}</span>
            <span className="text-muted-foreground">
              净值 <b className="font-semibold text-foreground">{roundDecimal(selectedPoint.nav, 4)}</b>
            </span>
            <span className="text-muted-foreground">
              日盈亏{" "}
              <b className={cn("font-semibold", pnlToneClass(selectedPoint.daily_pnl))}>
                {signedYuan(selectedPoint.daily_pnl)} 元
              </b>
            </span>
            <span className="text-muted-foreground">
              仓位{" "}
              <b className="font-semibold text-foreground">
                {unsignedRatioPercent(selectedPoint.exposure.position_ratio)}
              </b>
            </span>
            <span className="text-muted-foreground">
              持仓 <b className="font-semibold text-foreground">{selectedPoint.holding_count}</b> 只 · 成交{" "}
              <b className="font-semibold text-foreground">{selectedPoint.fill_count}</b> 笔
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="h-7 px-2.5 text-2xs"
              onClick={() => onOpenDayLedger(selectedPoint.trading_date, "fills")}
            >
              当日成交
            </Button>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="h-7 px-2.5 text-2xs"
              onClick={() => onOpenDayLedger(selectedPoint.trading_date, "positions")}
            >
              当日持仓
            </Button>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="h-7 px-2.5 text-2xs"
              onClick={() => onOpenDayTrace(selectedPoint.trading_date)}
            >
              追溯轮次
            </Button>
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label="取消选中交易日"
              onClick={() => onToggleDate(selectedPoint.trading_date)}
            >
              <X className="size-3.5" />
            </Button>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        <Card className="overflow-hidden xl:col-span-7">
          <CardHeader
            title="月度收益速览"
            aside={
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-6 gap-1 px-2 text-2xs"
                onClick={() => onOpenAnalytics("risk")}
              >
                全部分期与回撤
                <ArrowRight className="size-3" />
              </Button>
            }
          />
          {recentMonths.length === 0 ? (
            <p className="px-4 py-5 text-xs text-muted-foreground">暂无月度收益统计。</p>
          ) : (
            <DataTable aria-label="月度收益速览">
              <DataTableHeader>
                <tr>
                  <DataTableHead>月份 · 查归因</DataTableHead>
                  <DataTableHead numeric>交易日</DataTableHead>
                  <DataTableHead numeric>盈亏（元）</DataTableHead>
                  <DataTableHead numeric>收益率</DataTableHead>
                  <DataTableHead numeric>超额</DataTableHead>
                  <DataTableHead numeric>费用（元）</DataTableHead>
                </tr>
              </DataTableHeader>
              <DataTableBody>
                {recentMonths.map((m) => (
                  <DataTableRow key={`${m.start_date}:${m.end_date}`}>
                    <DataTableCell>
                      <button
                        type="button"
                        className="cursor-pointer font-mono font-medium text-primary hover:underline"
                        onClick={() =>
                          onOpenAttribution({ start_date: m.start_date, end_date: m.end_date })
                        }
                      >
                        {m.start_date.slice(0, 7)}
                        {m.partial ? " · 部分" : ""} ↗
                      </button>
                    </DataTableCell>
                    <DataTableCell numeric>{m.trading_days}</DataTableCell>
                    <DataTableCell numeric className={pnlToneClass(m.pnl)}>
                      {signedYuan(m.pnl)}
                    </DataTableCell>
                    <DataTableCell numeric className={cn("font-semibold", pnlToneClass(m.return_rate))}>
                      {signedRatioPercent(m.return_rate)}
                    </DataTableCell>
                    <DataTableCell numeric className={pnlToneClass(m.excess_return)}>
                      {signedRatioPercent(m.excess_return)}
                    </DataTableCell>
                    <DataTableCell numeric className="text-muted-foreground">
                      {yuan(m.fees)}
                    </DataTableCell>
                  </DataTableRow>
                ))}
              </DataTableBody>
            </DataTable>
          )}
        </Card>

        <div className="flex flex-col gap-4 xl:col-span-5">
          <Card className="overflow-hidden">
            <CardHeader
              title="主要回撤区间"
              aside={
                <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                  年化波动 {unsignedRatioPercent(scope.risk.annualized_volatility)}
                </span>
              }
            />
            {topDrawdowns.length === 0 ? (
              <p className="px-4 py-5 text-xs text-muted-foreground">
                区间内没有低于前期峰值的交易日。
              </p>
            ) : (
              <DataTable aria-label="主要回撤区间">
                <DataTableHeader>
                  <tr>
                    <DataTableHead>峰值 → 谷底</DataTableHead>
                    <DataTableHead numeric>深度</DataTableHead>
                    <DataTableHead numeric>水下日</DataTableHead>
                    <DataTableHead numeric>归因</DataTableHead>
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {topDrawdowns.map((d, idx) => (
                    <DataTableRow key={`${d.start_date}:${d.trough_date}:${idx}`}>
                      <DataTableCell className="font-mono text-2xs tabular-nums">
                        {d.initial_peak ? "初始本金" : d.peak_date} → {d.trough_date}
                      </DataTableCell>
                      <DataTableCell numeric className="font-semibold text-loss-fg">
                        {maxDrawdownPercent(d.depth)}
                      </DataTableCell>
                      <DataTableCell numeric className="text-muted-foreground">
                        {d.underwater_days}
                        {d.is_longest ? " · 最长" : ""}
                      </DataTableCell>
                      <DataTableCell numeric>
                        <button
                          type="button"
                          className="cursor-pointer text-2xs font-medium text-primary hover:underline"
                          onClick={() =>
                            onOpenAttribution({ start_date: d.start_date, end_date: d.trough_date })
                          }
                        >
                          查归因 ↗
                        </button>
                      </DataTableCell>
                    </DataTableRow>
                  ))}
                </DataTableBody>
              </DataTable>
            )}
          </Card>

          {showUnitSummary && (
            <Card className="overflow-hidden">
              <CardHeader
                title={`回测单元速览（${detail.units.length}）`}
                aside={<span className="text-2xs text-faint">点击切换核算视角</span>}
              />
              <DataTable aria-label="回测单元速览">
                <DataTableHeader>
                  <tr>
                    <DataTableHead>回测单元</DataTableHead>
                    <DataTableHead numeric>累计收益</DataTableHead>
                    <DataTableHead numeric>最大回撤</DataTableHead>
                    <DataTableHead numeric>期末总资产</DataTableHead>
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
                      <DataTableCell numeric className={cn("font-semibold", pnlToneClass(u.metrics.total_return))}>
                        {signedRatioPercent(u.metrics.total_return)}
                      </DataTableCell>
                      <DataTableCell
                        numeric
                        className={Number(u.metrics.max_drawdown) > 0 ? "text-loss-fg" : "text-foreground"}
                      >
                        {maxDrawdownPercent(u.metrics.max_drawdown)}
                      </DataTableCell>
                      <DataTableCell numeric>{yuan(u.ending_equity)}</DataTableCell>
                    </DataTableRow>
                  ))}
                </DataTableBody>
              </DataTable>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
