import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";

import { backtestAttributionQueryOptions } from "@/shared/api/queries";
import type { BacktestReportDetail, BacktestScopePerformance } from "@/shared/api/resources";
import {
  CalendarHeatmapPanel,
  DistributionPanel,
  OrderStatsPanel,
} from "@/shared/components/analytics-panels";
import { SecurityLabel } from "@/shared/components/security-label";
import { pnlToneClass } from "@/shared/lib/backtest-trace";
import { signedYuan } from "@/shared/lib/decimal";
import {
  beijingDateTime,
  maxDrawdownPercent,
  roundDecimal,
  signedRatioPercent,
  unsignedRatioPercent,
  yuan,
} from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { Input } from "@/shared/ui/input";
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

import { BacktestPositionChart, BacktestRollingChart } from "./charts";
import type { LedgerFilter } from "./ledgers";

export type AnalysisPeriod = Pick<LedgerFilter, "start_date" | "end_date">;

const link = "cursor-pointer font-medium text-primary hover:underline focus-visible:underline";
const note = "px-4 py-3 text-xs text-muted-foreground";

function SummaryStrip({ items }: { items: [string, ReactNode][] }) {
  return (
    <Card className="flex-none overflow-hidden">
      <dl className="flex flex-wrap gap-x-7 gap-y-2 px-4 py-2.5 text-xs">
        {items.map(([label, value]) => (
          <div key={label}>
            <dt className="text-2xs text-muted-foreground">{label}</dt>
            <dd className="mt-0.5 font-mono text-[13px] font-semibold tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}

function ScrollTableCard<T>({
  title,
  columns,
  data,
  cells,
  empty = "暂无记录",
  aside,
  footerNote,
  pageSize = 20,
  className,
}: {
  title: string;
  columns: string[];
  data: readonly T[];
  cells: (row: T) => ReactNode[];
  empty?: string;
  aside?: ReactNode;
  footerNote?: string;
  pageSize?: number;
  className?: string;
}) {
  const page = usePagination({ initialPageSize: pageSize, scopeKey: title, resetDeps: [data.length] });
  return (
    <Card className={cn("flex min-h-0 flex-1 flex-col overflow-hidden", className)}>
      <CardHeader title={title} aside={aside} />
      <div className="min-h-0 flex-1 overflow-auto">
        {data.length === 0 ? (
          <p className={note}>{empty}</p>
        ) : (
          <DataTable aria-label={title}>
            <DataTableHeader>
              <tr>
                {columns.map((column, i) => (
                  <DataTableHead key={column} numeric={i > 0}>
                    {column}
                  </DataTableHead>
                ))}
              </tr>
            </DataTableHeader>
            <DataTableBody>
              {paginateItems(data, page.page, page.pageSize).map((row, index) => (
                <DataTableRow key={index}>
                  {cells(row).map((value, i) => (
                    <DataTableCell key={columns[i]} numeric={i > 0}>
                      {value}
                    </DataTableCell>
                  ))}
                </DataTableRow>
              ))}
            </DataTableBody>
          </DataTable>
        )}
      </div>
      {footerNote && (
        <p className="flex-none border-t border-border-soft bg-inset/35 px-4 py-1.5 text-2xs text-muted-foreground">
          {footerNote}
        </p>
      )}
      {data.length > page.pageSize && (
        <PaginationBar
          className="flex-none"
          page={page.page}
          pageSize={page.pageSize}
          total={data.length}
          onPageChange={page.setPage}
          density="compact"
        />
      )}
    </Card>
  );
}

function money(pnl: string | undefined | null) {
  return pnl == null ? "—" : <span className={pnlToneClass(pnl)}>{signedYuan(pnl)}</span>;
}

function percent(ratio: string | null) {
  return <span className={pnlToneClass(ratio)}>{signedRatioPercent(ratio)}</span>;
}

function IntradayNotice({ detail }: { detail: BacktestReportDetail }) {
  if (!detail.intraday_cutoff) return null;
  return (
    <p className="flex-none rounded-lg border border-warn-border bg-warn-surface/45 px-3.5 py-1.5 text-xs text-warn-fg">
      末日估值截至北京时间 {beijingDateTime(detail.intraday_cutoff)}
      。最差单日、年化波动率和滚动窗口统计至上一收盘。
    </p>
  );
}

export function BacktestPeriodsView({
  detail,
  scope,
  onPeriod,
}: {
  detail: BacktestReportDetail;
  scope: BacktestScopePerformance;
  onPeriod: (period: AnalysisPeriod) => void;
}) {
  const { risk } = scope;
  const worstMonth = risk.worst_month;
  const [granularity, setGranularity] = useState<"month" | "year">("month");
  const annual = granularity === "year";

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden p-3.5 sm:p-4">
      <IntradayNotice detail={detail} />
      <SummaryStrip
        items={[
          [
            "完整月份胜率",
            risk.complete_months > 0
              ? `${unsignedRatioPercent(risk.monthly_win_rate)}（${risk.positive_months}/${risk.complete_months}）`
              : "暂无完整月份",
          ],
          [
            "最差完整月",
            worstMonth ? (
              <button
                type="button"
                className={link}
                onClick={() =>
                  onPeriod({ start_date: worstMonth.start_date, end_date: worstMonth.end_date })
                }
              >
                {worstMonth.start_date.slice(0, 7)} {percent(worstMonth.return_rate)} ↗
              </button>
            ) : (
              "—"
            ),
          ],
          [
            "最差单日",
            risk.worst_day_date ? (
              <button
                type="button"
                className={link}
                onClick={() =>
                  onPeriod({ start_date: risk.worst_day_date!, end_date: risk.worst_day_date! })
                }
              >
                {risk.worst_day_date}（{percent(risk.worst_day_return)}） ↗
              </button>
            ) : (
              "—"
            ),
          ],
          ["最差单日盈亏（元）", money(risk.worst_day_pnl)],
          ["年化波动率 · 250 日", unsignedRatioPercent(risk.annualized_volatility)],
        ]}
      />

      {detail.benchmark_carried_days.length > 0 && (
        <details className="flex-none rounded-lg border border-border-soft bg-card px-4 py-2 text-xs text-muted-foreground">
          <summary className="cursor-pointer text-warn-fg">
            基准沿用前值 {detail.benchmark_carried_days.length} 日
          </summary>
          <p className="mt-1 font-mono text-2xs">{detail.benchmark_carried_days.join("、")}</p>
        </details>
      )}

      <ScrollTableCard
        title={annual ? "年度收益" : "月度收益"}
        aside={
          <ToggleGroup
            value={[granularity]}
            onValueChange={(vals) => {
              const next = vals[0] as "month" | "year" | undefined;
              if (next) setGranularity(next);
            }}
            aria-label="分期收益粒度切换"
          >
            <ToggleGroupItem value="month" className="h-6 px-2.5 text-2xs">
              按月
            </ToggleGroupItem>
            <ToggleGroupItem value="year" className="h-6 px-2.5 text-2xs">
              按年
            </ToggleGroupItem>
          </ToggleGroup>
        }
        columns={[
          "期间",
          "实际区间",
          "交易日",
          "盈亏（元）",
          "收益率",
          "基准",
          "超额",
          "费用（元）",
        ]}
        data={[...(annual ? risk.yearly_returns : risk.monthly_returns)].reverse()}
        cells={(p) => [
          <button
            type="button"
            className={link}
            onClick={() => onPeriod({ start_date: p.start_date, end_date: p.end_date })}
          >
            {p.start_date.slice(0, annual ? 4 : 7)} ↗
          </button>,
          [p.start_date, " — ", p.end_date, p.partial ? " · 部分覆盖" : ""].join(""),
          p.trading_days,
          money(p.pnl),
          percent(p.return_rate),
          percent(p.benchmark_return),
          percent(p.excess_return),
          yuan(p.fees),
        ]}
      />
    </div>
  );
}

export function BacktestDrawdownView({
  detail,
  scope,
  onPeriod,
}: {
  detail: BacktestReportDetail;
  scope: BacktestScopePerformance;
  onPeriod: (period: AnalysisPeriod) => void;
}) {
  const { risk } = scope;
  const [rollingView, setRollingView] = useState<"chart" | "table">("chart");

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3.5 sm:p-4 xl:overflow-hidden">
      <IntradayNotice detail={detail} />
      <SummaryStrip
        items={[
          ["最大回撤", <span className="text-loss-fg">{maxDrawdownPercent(scope.metrics.max_drawdown)}</span>],
          ["年化波动率 · 250 日", unsignedRatioPercent(risk.annualized_volatility)],
          [
            "最差单日",
            risk.worst_day_date ? (
              <button
                type="button"
                className={link}
                onClick={() =>
                  onPeriod({ start_date: risk.worst_day_date!, end_date: risk.worst_day_date! })
                }
              >
                {risk.worst_day_date} ↗
              </button>
            ) : (
              "—"
            ),
          ],
          ["当日收益率", percent(risk.worst_day_return)],
          ["当日盈亏（元）", money(risk.worst_day_pnl)],
        ]}
      />

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-12">
        <ScrollTableCard
          className="xl:col-span-7"
          title="回撤区间"
          columns={["峰值日", "首次下跌", "谷底", "修复日", "水下交易日", "深度", "峰谷损失（元）", "区间归因"]}
          data={risk.drawdowns}
          empty="区间内没有低于前期峰值的交易日"
          cells={(d) => [
            d.initial_peak ? "初始本金" : d.peak_date,
            d.start_date,
            d.trough_date,
            d.recovery_date ?? "未修复",
            d.underwater_days + (d.is_longest ? " · 最长" : ""),
            maxDrawdownPercent(d.depth),
            yuan(d.loss_amount),
            <button
              type="button"
              className={link}
              onClick={() => onPeriod({ start_date: d.start_date, end_date: d.trough_date })}
            >
              查峰谷损失 ↗
            </button>,
          ]}
        />

        <Card className="flex min-h-[280px] flex-col overflow-hidden xl:col-span-5 xl:min-h-0">
          <CardHeader
            title="滚动 60 个交易日"
            aside={
              <ToggleGroup
                value={[rollingView]}
                onValueChange={(vals) => {
                  const next = vals[0] as "chart" | "table" | undefined;
                  if (next) setRollingView(next);
                }}
                aria-label="滚动 60 日展示切换"
              >
                <ToggleGroupItem value="chart" className="h-6 px-2 text-2xs">
                  趋势图
                </ToggleGroupItem>
                <ToggleGroupItem value="table" className="h-6 px-2 text-2xs">
                  明细表
                </ToggleGroupItem>
              </ToggleGroup>
            }
          />
          {risk.rolling.length === 0 ? (
            <p className={note}>已收盘交易日不足 60 天，暂无完整窗口</p>
          ) : rollingView === "chart" ? (
            <div className="min-h-0 flex-1 overflow-y-auto">
              <BacktestRollingChart data={risk.rolling} />
            </div>
          ) : (
            <div className="min-h-0 flex-1 overflow-auto">
              <DataTable aria-label="滚动 60 个交易日">
                <DataTableHeader>
                  <tr>
                    <DataTableHead>窗口末日</DataTableHead>
                    <DataTableHead numeric>累计收益率</DataTableHead>
                    <DataTableHead numeric>年化波动率</DataTableHead>
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {[...risk.rolling].reverse().map((r) => (
                    <DataTableRow key={r.trading_date}>
                      <DataTableCell className="font-mono">{r.trading_date}</DataTableCell>
                      <DataTableCell numeric>{percent(r.return_rate)}</DataTableCell>
                      <DataTableCell numeric>{unsignedRatioPercent(r.annualized_volatility)}</DataTableCell>
                    </DataTableRow>
                  ))}
                </DataTableBody>
              </DataTable>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}

export function BacktestAttributionView({
  detail,
  scope,
  period,
  onPeriodChange,
  onLedger,
}: {
  detail: BacktestReportDetail;
  scope: BacktestScopePerformance;
  period?: AnalysisPeriod;
  onPeriodChange: (next: AnalysisPeriod | undefined) => void;
  onLedger: (filter: LedgerFilter, unit?: string) => void;
}) {
  const unit = scope.unit_config?.unit_id;
  const [startInput, setStartInput] = useState(period?.start_date ?? detail.summary.start_date);
  const [endInput, setEndInput] = useState(period?.end_date ?? detail.summary.end_date);

  useEffect(() => {
    setStartInput(period?.start_date ?? detail.summary.start_date);
    setEndInput(period?.end_date ?? detail.summary.end_date);
  }, [period?.start_date, period?.end_date, detail.summary.start_date, detail.summary.end_date]);

  const result = useQuery(
    backtestAttributionQueryOptions(detail.summary.report_id, { ...period, unit_id: unit }),
  );
  if (result.isError) {
    return (
      <div className="p-4">
        <ErrorBanner error={result.error} />
      </div>
    );
  }
  const data = result.data;
  if (!data) return <p className={note}>正在核对区间持仓与账本…</p>;

  const range = { start_date: data.start_date, end_date: data.end_date };
  const names = new Map(detail.locked_config.units.map((u) => [u.unit_id, u.name]));
  const compactCols = ["净贡献", "占期初", "已实现", "浮盈变动", "期末市值"];
  const compactVals = (row: (typeof data.by_unit)[number]) => [
    money(row.total_pnl),
    percent(row.contribution),
    money(row.realized_pnl),
    money(row.unrealized_change),
    yuan(row.ending_value),
  ];
  const fullCols = ["净贡献", "占期初资产", "已实现", "浮盈变动", "分红", "已含费用", "成交额", "期末市值"];
  const fullVals = (row: (typeof data.by_unit)[number]) => [
    money(row.total_pnl),
    percent(row.contribution),
    money(row.realized_pnl),
    money(row.unrealized_change),
    yuan(row.dividends),
    yuan(row.fees),
    yuan(row.turnover),
    yuan(row.ending_value),
  ];

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3.5 sm:p-4 xl:overflow-hidden">
      <Card className="flex flex-none flex-wrap items-center justify-between gap-3 px-4 py-2.5">
        <dl className="flex flex-wrap gap-x-6 gap-y-1.5 text-xs">
          <div>
            <dt className="text-2xs text-muted-foreground">归因区间</dt>
            <dd className="mt-0.5 font-mono text-[13px] font-semibold tabular-nums">
              {data.start_date} — {data.end_date}
            </dd>
          </div>
          <div>
            <dt className="text-2xs text-muted-foreground">期初资产（元）</dt>
            <dd className="mt-0.5 font-mono text-[13px] font-semibold tabular-nums">
              {yuan(data.opening_equity)}
            </dd>
          </div>
          <div>
            <dt className="text-2xs text-muted-foreground">区间盈亏（元）</dt>
            <dd className="mt-0.5 font-mono text-[13px] font-semibold tabular-nums">
              {money(data.total_pnl)}
            </dd>
          </div>
        </dl>

        <form
          className="flex flex-wrap items-center gap-1.5"
          onSubmit={(e) => {
            e.preventDefault();
            if (startInput && endInput && startInput <= endInput) {
              onPeriodChange({ start_date: startInput, end_date: endInput });
            }
          }}
        >
          <Input
            type="date"
            aria-label="归因开始日期"
            value={startInput}
            min={detail.summary.start_date}
            max={detail.summary.end_date}
            onChange={(e) => setStartInput(e.target.value)}
            className="h-7 w-34 font-mono text-xs tabular-nums"
          />
          <span className="text-2xs text-faint">至</span>
          <Input
            type="date"
            aria-label="归因结束日期"
            value={endInput}
            min={detail.summary.start_date}
            max={detail.summary.end_date}
            onChange={(e) => setEndInput(e.target.value)}
            className="h-7 w-34 font-mono text-xs tabular-nums"
          />
          <Button type="submit" size="sm" variant="secondary" className="h-7 px-2.5 text-2xs">
            应用区间
          </Button>
          {period && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-7 px-2 text-2xs text-primary"
              onClick={() => onPeriodChange(undefined)}
            >
              恢复全期
            </Button>
          )}
        </form>
      </Card>

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-12">
        <div className="flex min-h-0 flex-col gap-3 xl:col-span-5">
          <ScrollTableCard
            className="flex-none"
            title="品种贡献"
            columns={["品种", ...compactCols]}
            data={Object.entries(data.by_asset)}
            cells={([asset, r]) => [asset === "etf" ? "场内 ETF" : "普通股票", ...compactVals(r)]}
          />
          <ScrollTableCard
            title="单元贡献"
            columns={["单元", ...compactCols]}
            data={data.by_unit}
            cells={(r) => [
              <button type="button" className={link} onClick={() => onLedger(range, r.unit_id!)}>
                {names.get(r.unit_id!)} ↗
              </button>,
              ...compactVals(r),
            ]}
          />
        </div>

        <ScrollTableCard
          className="xl:col-span-7"
          title="证券贡献"
          aside={<span className="text-2xs text-faint">点击证券查看区间委托</span>}
          footerNote="净贡献 = 卖出已实现盈亏 + 浮盈变动 + 现金分红。费用已计入盈亏，单位为元。"
          columns={["证券", ...fullCols]}
          data={data.by_security}
          cells={(r) => [
            r.security && (
              <button
                type="button"
                className={link}
                onClick={() =>
                  onLedger({ ...range, symbol: `${r.security!.market}.${r.security!.code}` })
                }
              >
                <SecurityLabel security={r.security} /> ↗
              </button>
            ),
            ...fullVals(r),
          ]}
        />
      </div>
    </div>
  );
}

export function BacktestTradesView({ scope }: { scope: BacktestScopePerformance }) {
  const { orders, fills, fees, distributions } = scope.analysis;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3.5 sm:p-4 xl:overflow-hidden">
      <Card className="flex-none overflow-hidden">
        <OrderStatsPanel stats={orders} />
      </Card>

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-12">
        <div className="flex min-h-0 flex-col gap-3 xl:col-span-6">
          <ScrollTableCard
            className="flex-none"
            title="卖出平仓统计"
            columns={[
              "口径",
              "样本",
              "胜率",
              "盈亏比",
              "利润因子",
              "均盈亏",
              "最大盈 / 亏",
              "连盈 / 亏",
            ]}
            data={[orders, fills]}
            cells={(row) => [
              row === orders ? "卖出原单" : "逐笔成交",
              row.count,
              unsignedRatioPercent(row.win_rate),
              roundDecimal(row.profit_loss_ratio, 2),
              roundDecimal(row.profit_factor, 2),
              money(row.avg_pnl),
              <span className="font-mono tabular-nums">
                {money(row.best_pnl)} / {money(row.worst_pnl)}
              </span>,
              `${row.max_win_streak} / ${row.max_loss_streak}`,
            ]}
          />

          <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
            <CardHeader
              title="交易费用"
              aside={
                <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                  每万元费用 {roundDecimal(fees.fee_turnover_bps)} 元 · 拖累{" "}
                  {unsignedRatioPercent(fees.fee_drag_ratio)}
                </span>
              }
            />
            <dl className="flex flex-none flex-wrap gap-x-6 gap-y-1.5 border-b border-border-soft bg-inset/35 px-4 py-2 text-2xs">
              <div>
                <dt className="text-faint">双边成交额</dt>
                <dd className="font-mono font-semibold text-foreground tabular-nums">
                  {yuan(fees.total_turnover)} 元
                </dd>
              </div>
              <div>
                <dt className="text-faint">总费用</dt>
                <dd className="font-mono font-semibold text-foreground tabular-nums">
                  {yuan(fees.total_fees)} 元
                </dd>
              </div>
              <div>
                <dt className="text-faint">最低佣金触发率</dt>
                <dd className="font-mono font-semibold text-foreground tabular-nums">
                  {unsignedRatioPercent(fees.min_commission_ratio)}
                </dd>
              </div>
            </dl>
            <div className="min-h-0 flex-1 overflow-auto">
              <DataTable aria-label="品种费用 · 按有成交原单累计计费（元）">
                <DataTableHeader>
                  <tr>
                    <DataTableHead>品种</DataTableHead>
                    <DataTableHead numeric>成交额</DataTableHead>
                    <DataTableHead numeric>佣金</DataTableHead>
                    <DataTableHead numeric>印花税</DataTableHead>
                    <DataTableHead numeric>过户费</DataTableHead>
                    <DataTableHead numeric>总费用</DataTableHead>
                    <DataTableHead numeric>最低佣金率</DataTableHead>
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {scope.analysis.asset_fees.map((row) => (
                    <DataTableRow key={row.asset}>
                      <DataTableCell>{row.asset === "etf" ? "场内 ETF" : "普通股票"}</DataTableCell>
                      <DataTableCell numeric>{yuan(row.fees.total_turnover)}</DataTableCell>
                      <DataTableCell numeric>{yuan(row.commission)}</DataTableCell>
                      <DataTableCell numeric>{yuan(row.stamp_tax)}</DataTableCell>
                      <DataTableCell numeric>{yuan(row.transfer)}</DataTableCell>
                      <DataTableCell numeric>{yuan(row.fees.total_fees)}</DataTableCell>
                      <DataTableCell numeric>
                        {unsignedRatioPercent(row.fees.min_commission_ratio)}
                      </DataTableCell>
                    </DataTableRow>
                  ))}
                </DataTableBody>
              </DataTable>
            </div>
          </Card>
        </div>

        <Card className="flex min-h-[260px] flex-col overflow-hidden xl:col-span-6 xl:min-h-0">
          <CardHeader title="平仓分布" />
          <div className="min-h-0 flex-1 overflow-y-auto">
            <DistributionPanel distributions={distributions} batching />
          </div>
          <p className="flex-none border-t border-border-soft bg-inset/35 px-4 py-2 text-2xs text-muted-foreground">
            每笔卖出按实际匹配的买入批次拆分，净卖出款按数量分配至分。持有天数按交易日计算，买入当日记 0 天。
          </p>
        </Card>
      </div>
    </div>
  );
}

export function BacktestCapitalView({
  scope,
  selectedDate,
  onSelectDay,
}: {
  scope: BacktestScopePerformance;
  selectedDate: string | null;
  onSelectDay: (date: string, tab: "positions" | "fills") => void;
}) {
  const { analysis, equity_curve: curve } = scope;
  const [view, setView] = useState<"position" | "cash">("position");
  const dates = [...curve].reverse();
  const day = (date: string) => (
    <button
      type="button"
      className={link}
      aria-pressed={selectedDate === date}
      onClick={() => onSelectDay(date, view === "position" ? "positions" : "fills")}
    >
      {date} ↗
    </button>
  );

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-3.5 sm:p-4 xl:overflow-hidden">
      <SummaryStrip
        items={[
          ["平均仓位", unsignedRatioPercent(analysis.average_position)],
          ["最高仓位", unsignedRatioPercent(analysis.maximum_position)],
          ["收盘空仓", `${analysis.cash_days} 日`],
          ["期末异常估值占总资产", unsignedRatioPercent(analysis.unsettled_ratio)],
          ["现金核对差异", `${curve.filter((p) => Number(p.cash_flow.difference) !== 0).length} 日`],
        ]}
      />

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 xl:grid-cols-12">
        <Card className="flex flex-col overflow-hidden xl:col-span-5">
          <CardHeader title="每日仓位与集中度趋势" />
          <BacktestPositionChart
            data={curve}
            wide
            selectedDate={selectedDate}
            onSelectDate={(date) => onSelectDay(date, view === "position" ? "positions" : "fills")}
          />
          <p className="mt-auto border-t border-border-soft bg-inset/35 px-4 py-2 text-2xs text-muted-foreground">
            点击曲线任意交易日可直达对应日期的{view === "position" ? "持仓快照" : "成交明细"}。
          </p>
        </Card>

        <ScrollTableCard
          className="xl:col-span-7"
          title={view === "position" ? "每日仓位与集中度" : "每日现金核对"}
          aside={
            <ToggleGroup
              value={[view]}
              onValueChange={(vals) => {
                const next = vals[0] as "position" | "cash" | undefined;
                if (next) setView(next);
              }}
              aria-label="仓位与现金切换"
            >
              <ToggleGroupItem value="position" className="h-6 px-2.5 text-2xs">
                仓位与集中度
              </ToggleGroupItem>
              <ToggleGroupItem value="cash" className="h-6 px-2.5 text-2xs">
                每日现金核对
              </ToggleGroupItem>
            </ToggleGroup>
          }
          columns={
            view === "position"
              ? [
                  "日期",
                  "持仓只数",
                  "总仓位",
                  "当日上限",
                  "最大单只",
                  "前三只",
                  "不可卖市值",
                  "现金",
                  "总资产",
                ]
              : ["日期", "日初现金", "卖出", "买入", "分红", "费用", "日终现金", "实际减复算"]
          }
          data={dates}
          cells={
            view === "position"
              ? ({ trading_date, exposure, holding_count, cash, total_equity }) => [
                  day(trading_date),
                  holding_count,
                  unsignedRatioPercent(exposure.position_ratio),
                  unsignedRatioPercent(exposure.position_limit),
                  unsignedRatioPercent(exposure.largest_ratio),
                  unsignedRatioPercent(exposure.top_three_ratio),
                  yuan(exposure.restricted_value),
                  yuan(cash),
                  yuan(total_equity),
                ]
              : ({ trading_date, cash_flow: flow, fee_amount, cash }) => [
                  day(trading_date),
                  yuan(flow.opening_cash),
                  yuan(flow.sales),
                  yuan(flow.purchases),
                  yuan(flow.dividends),
                  yuan(fee_amount),
                  yuan(cash),
                  money(flow.difference),
                ]
          }
        />
      </div>
    </div>
  );
}

export function BacktestCalendarView({
  scope,
  selectedDate,
  onSelectDate,
  onOpenDayLedger,
  onOpenDayTrace,
}: {
  scope: BacktestScopePerformance;
  selectedDate: string | null;
  onSelectDate: (date: string) => void;
  onOpenDayLedger: (date: string, tab: "fills" | "positions") => void;
  onOpenDayTrace: (date: string) => void;
}) {
  const activePoint =
    (selectedDate
      ? scope.equity_curve.find((pt) => pt.trading_date === selectedDate)
      : undefined) ?? scope.equity_curve.at(-1);

  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 overflow-y-auto p-3.5 sm:p-4 xl:grid-cols-12 xl:overflow-hidden">
      <Card className="flex min-h-[320px] flex-col overflow-hidden xl:col-span-8 xl:min-h-0">
        <CardHeader title={`盈亏日历 · ${scope.name}`} />
        <div className="min-h-0 flex-1 overflow-y-auto">
          <CalendarHeatmapPanel
            mode="total"
            data={scope.equity_curve}
            selectedDate={selectedDate}
            onSelectDate={onSelectDate}
          />
        </div>
      </Card>

      <Card className="flex flex-col overflow-hidden xl:col-span-4">
        <CardHeader
          title={activePoint ? `当日详情 · ${activePoint.trading_date}` : "当日详情"}
          aside={
            selectedDate ? (
              <span className="text-2xs text-primary">已选中</span>
            ) : (
              <span className="text-2xs text-faint">末日默认</span>
            )
          }
        />
        {activePoint ? (
          <div className="flex flex-1 flex-col justify-between gap-4 p-4">
            <dl className="divide-y divide-border-soft text-xs">
              {[
                ["日终总资产", `${yuan(activePoint.total_equity)} 元`],
                ["单位净值", roundDecimal(activePoint.nav, 4)],
                ["当日总盈亏", money(activePoint.daily_pnl)],
                ["当日收益率", percent(activePoint.daily_return)],
                ["水下回撤", maxDrawdownPercent(activePoint.drawdown)],
                ["总仓位占比", unsignedRatioPercent(activePoint.exposure.position_ratio)],
                ["持仓只数 / 现金", `${activePoint.holding_count} 只 / ${yuan(activePoint.cash)} 元`],
                ["当日成交 / 费用", `${activePoint.fill_count} 笔 / ${yuan(activePoint.fee_amount)} 元`],
              ].map(([label, val]) => (
                <div key={String(label)} className="flex items-baseline justify-between gap-3 py-2">
                  <dt className="text-muted-foreground">{label}</dt>
                  <dd className="font-mono font-medium text-foreground tabular-nums">{val}</dd>
                </div>
              ))}
            </dl>
            <div className="flex flex-wrap gap-2 border-t border-border-soft pt-3">
              <Button
                type="button"
                size="sm"
                variant="secondary"
                onClick={() => onOpenDayLedger(activePoint.trading_date, "fills")}
              >
                查看当日成交
              </Button>
              <Button
                type="button"
                size="sm"
                variant="secondary"
                onClick={() => onOpenDayLedger(activePoint.trading_date, "positions")}
              >
                查看当日持仓
              </Button>
              <Button
                type="button"
                size="sm"
                variant="secondary"
                onClick={() => onOpenDayTrace(activePoint.trading_date)}
              >
                追溯当日轮次
              </Button>
            </div>
          </div>
        ) : (
          <p className={note}>暂无交易日净值记录。</p>
        )}
      </Card>
    </div>
  );
}
