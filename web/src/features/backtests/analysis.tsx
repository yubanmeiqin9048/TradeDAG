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
import type { BacktestAnalyticsSubTab } from "@/shared/lib/search";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/shared/ui/tabs";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";

import { BacktestPositionChart, BacktestRollingChart } from "./charts";
import type { LedgerFilter } from "./ledgers";

export interface AnalysisProps {
  detail: BacktestReportDetail;
  scope: BacktestScopePerformance;
  activeSub: BacktestAnalyticsSubTab;
  onSubChange: (next: BacktestAnalyticsSubTab) => void;
  period?: Period;
  onPeriodChange: (next: Period | undefined) => void;
  selectedDate: string | null;
  onSelectDay: (date: string, tab?: "positions" | "fills") => void;
  onOpenDayTrace: (date: string) => void;
  onLedger: (filter: LedgerFilter, unit?: string) => void;
}

type Period = Pick<LedgerFilter, "start_date" | "end_date">;
const link = "cursor-pointer font-medium text-primary hover:underline focus-visible:underline";
const note = "px-5 py-3 text-xs text-muted-foreground";

function Summary({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="flex flex-wrap gap-x-7 gap-y-3 px-5 py-4 text-xs">
      {items.map(([label, value]) => (
        <div key={label}>
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="mt-1 font-mono text-sm font-semibold tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Rows<T>({
  title,
  columns,
  data,
  cells,
  empty = "暂无记录",
  aside,
  framed = false,
}: {
  title: string;
  columns: string[];
  data: readonly T[];
  cells: (row: T) => ReactNode[];
  empty?: string;
  aside?: ReactNode;
  framed?: boolean;
}) {
  const page = usePagination({ initialPageSize: 10, scopeKey: title, resetDeps: [data.length] });
  const body = (
    <>
      {framed ? (
        <CardHeader title={title} aside={aside} />
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2 px-5 py-3">
          <h4 className="text-xs font-semibold text-foreground">{title}</h4>
          {aside}
        </div>
      )}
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
      {data.length > page.pageSize && (
        <PaginationBar
          page={page.page}
          pageSize={page.pageSize}
          total={data.length}
          onPageChange={page.setPage}
          density="compact"
        />
      )}
    </>
  );

  if (framed) {
    return <Card className="overflow-hidden">{body}</Card>;
  }
  return <section className="border-t border-border-soft">{body}</section>;
}

function money(pnl: string | undefined | null) {
  return pnl == null ? "—" : <span className={pnlToneClass(pnl)}>{signedYuan(pnl)}</span>;
}

function percent(ratio: string | null) {
  return <span className={pnlToneClass(ratio)}>{signedRatioPercent(ratio)}</span>;
}

function RiskPanel({
  scope,
  onPeriod,
}: {
  scope: BacktestScopePerformance;
  onPeriod: (period: Period) => void;
}) {
  const { risk } = scope;
  const worstMonth = risk.worst_month;
  const [granularity, setGranularity] = useState<"month" | "year">("month");
  const annual = granularity === "year";

  return (
    <>
      <Summary
        items={[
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
        ]}
      />
      <Rows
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
          "期间 · 查贡献",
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
      <Rows
        title="日终权益回撤 · 最深五段、最长及当前未修复区间"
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
      <BacktestRollingChart data={risk.rolling} />
      <Rows
        title="滚动 60 个交易日"
        columns={["窗口末日", "累计收益率", "年化波动率"]}
        data={[...risk.rolling].reverse()}
        cells={(r) => [r.trading_date, percent(r.return_rate), unsignedRatioPercent(r.annualized_volatility)]}
        empty="已收盘交易日不足 60 天，暂无完整窗口"
      />
    </>
  );
}

function CapitalPanel({ scope, onSelectDay, selectedDate }: AnalysisProps) {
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
    <>
      <Summary
        items={[
          ["平均仓位", unsignedRatioPercent(analysis.average_position)],
          ["最高仓位", unsignedRatioPercent(analysis.maximum_position)],
          ["收盘空仓", `${analysis.cash_days} 日`],
          ["期末异常估值占总资产", unsignedRatioPercent(analysis.unsettled_ratio)],
          ["现金核对差异", `${curve.filter((p) => Number(p.cash_flow.difference) !== 0).length} 日`],
        ]}
      />
      <div className="border-t border-border-soft">
        <BacktestPositionChart
          data={curve}
          wide
          selectedDate={selectedDate}
          onSelectDate={(date) => onSelectDay(date, view === "position" ? "positions" : "fills")}
        />
      </div>
      <div className="flex items-center justify-between border-t border-border-soft bg-inset/35 px-5 py-2.5">
        <ToggleGroup
          value={[view]}
          onValueChange={(vals) => {
            const next = vals[0] as "position" | "cash" | undefined;
            if (next) setView(next);
          }}
          aria-label="仓位与现金明细视图切换"
        >
          <ToggleGroupItem value="position" className="h-7 px-3 text-xs">
            仓位与集中度
          </ToggleGroupItem>
          <ToggleGroupItem value="cash" className="h-7 px-3 text-xs">
            每日现金核对
          </ToggleGroupItem>
        </ToggleGroup>
        <span className="text-2xs text-faint">点击日期直达对应交易日持仓或成交账本</span>
      </div>
      {view === "position" ? (
        <Rows
          title="持仓占日终总资产比例 · 同一证券跨单元合并"
          columns={[
            "日期 · 查持仓",
            "持仓只数",
            "总仓位",
            "单元当日上限",
            "最大单只",
            "前三只",
            "不可卖市值（元）",
            "现金（元）",
            "总资产（元）",
          ]}
          data={dates}
          cells={({ trading_date, exposure, holding_count, cash, total_equity }) => [
            day(trading_date),
            holding_count,
            unsignedRatioPercent(exposure.position_ratio),
            unsignedRatioPercent(exposure.position_limit),
            unsignedRatioPercent(exposure.largest_ratio),
            unsignedRatioPercent(exposure.top_three_ratio),
            yuan(exposure.restricted_value),
            yuan(cash),
            yuan(total_equity),
          ]}
        />
      ) : (
        <Rows
          title="日终现金 = 日初现金 + 卖出 − 买入 + 现金分红 − 费用（元）"
          columns={["日期 · 查成交", "日初现金", "卖出", "买入", "分红", "费用", "日终现金", "实际减复算"]}
          data={dates}
          cells={({ trading_date, cash_flow: flow, fee_amount, cash }) => [
            day(trading_date),
            yuan(flow.opening_cash),
            yuan(flow.sales),
            yuan(flow.purchases),
            yuan(flow.dividends),
            yuan(fee_amount),
            yuan(cash),
            money(flow.difference),
          ]}
        />
      )}
    </>
  );
}

function AttributionPanel({
  detail,
  scope,
  period,
  onPeriodChange,
  onLedger,
}: AnalysisProps) {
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
  if (result.isError) return <div className="p-4"><ErrorBanner error={result.error} /></div>;
  const data = result.data;
  if (!data) return <p className={note}>正在核对区间持仓与账本…</p>;
  const range = { start_date: data.start_date, end_date: data.end_date };
  const names = new Map(detail.locked_config.units.map((u) => [u.unit_id, u.name]));
  const columns = ["净贡献", "占期初资产", "已实现", "浮盈变动", "分红", "已含费用", "成交额", "期末市值"];
  const values = (row: (typeof data.by_unit)[number]) => [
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
    <div className="space-y-4 p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border-soft bg-inset/40 px-4 py-3">
        <dl className="flex flex-wrap gap-x-7 gap-y-2 text-xs">
          <div>
            <dt className="text-muted-foreground">归因区间</dt>
            <dd className="mt-0.5 font-mono text-sm font-semibold tabular-nums">
              {data.start_date} — {data.end_date}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">期初资产（元）</dt>
            <dd className="mt-0.5 font-mono text-sm font-semibold tabular-nums">
              {yuan(data.opening_equity)}
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">区间盈亏（元）</dt>
            <dd className="mt-0.5 font-mono text-sm font-semibold tabular-nums">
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
            className="h-7 w-36 font-mono text-xs tabular-nums"
          />
          <span className="text-2xs text-faint">至</span>
          <Input
            type="date"
            aria-label="归因结束日期"
            value={endInput}
            min={detail.summary.start_date}
            max={detail.summary.end_date}
            onChange={(e) => setEndInput(e.target.value)}
            className="h-7 w-36 font-mono text-xs tabular-nums"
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
      </div>

      <p className="text-2xs text-muted-foreground">
        净贡献 = 卖出已实现盈亏 + 浮盈变动 + 现金分红。费用已计入盈亏，金额单位为元。点击单元或证券可直达对应区间的交易账本。
      </p>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Rows
          framed
          title="品种贡献"
          columns={["品种", ...columns]}
          data={Object.entries(data.by_asset)}
          cells={([asset, r]) => [asset === "etf" ? "场内 ETF" : "普通股票", ...values(r)]}
        />
        <Rows
          framed
          title="单元贡献"
          columns={["单元 · 查账本", ...columns]}
          data={data.by_unit}
          cells={(r) => [
            <button type="button" className={link} onClick={() => onLedger(range, r.unit_id!)}>
              {names.get(r.unit_id!)} ↗
            </button>,
            ...values(r),
          ]}
        />
      </div>

      <Rows
        framed
        title="证券贡献"
        columns={["证券 · 查账本", ...columns]}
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
          ...values(r),
        ]}
      />
    </div>
  );
}

function TradePanel({ scope }: AnalysisProps) {
  const { orders, fills, fees, distributions } = scope.analysis;
  return (
    <>
      <OrderStatsPanel stats={orders} />
      <Rows
        title="卖出平仓 · 同一原单按最后成交顺序合并"
        columns={[
          "口径",
          "样本数",
          "胜率",
          "盈亏比",
          "利润因子",
          "平均盈亏（元）",
          "平均收益率",
          "最大盈利",
          "最大亏损",
          "最长连盈 / 连亏",
        ]}
        data={[orders, fills]}
        cells={(row) => [
          row === orders ? "卖出原单" : "逐笔成交",
          row.count,
          unsignedRatioPercent(row.win_rate),
          roundDecimal(row.profit_loss_ratio, 4),
          roundDecimal(row.profit_factor, 4),
          money(row.avg_pnl),
          signedRatioPercent(row.avg_return),
          money(row.best_pnl),
          money(row.worst_pnl),
          `${row.max_win_streak} / ${row.max_loss_streak}`,
        ]}
      />
      <Summary
        items={[
          ["双边成交额（元）", yuan(fees.total_turnover)],
          ["费用（元）", yuan(fees.total_fees)],
          ["每万元成交费用（元）", roundDecimal(fees.fee_turnover_bps)],
          ["触发最低佣金的成交原单占比", unsignedRatioPercent(fees.min_commission_ratio)],
          ["费用 / 逐笔盈利合计", unsignedRatioPercent(fees.fee_drag_ratio)],
        ]}
      />
      <Rows
        title="品种费用 · 按有成交原单累计计费（元）"
        columns={["品种", "成交额", "佣金", "印花税", "过户费", "总费用", "每万元费用", "最低佣金触发率"]}
        data={scope.analysis.asset_fees}
        cells={(row) => [
          row.asset === "etf" ? "场内 ETF" : "普通股票",
          yuan(row.fees.total_turnover),
          yuan(row.commission),
          yuan(row.stamp_tax),
          yuan(row.transfer),
          yuan(row.fees.total_fees),
          roundDecimal(row.fees.fee_turnover_bps),
          unsignedRatioPercent(row.fees.min_commission_ratio),
        ]}
      />
      <div className="border-t border-border-soft">
        <DistributionPanel distributions={distributions} batching />
      </div>
      <p className={note}>
        每笔卖出按实际匹配的买入批次拆分，净卖出款按数量分配至分。持有天数按交易日计算，买入当日记 0 天。
      </p>
    </>
  );
}

export function BacktestAnalysis(props: AnalysisProps) {
  const { scope, activeSub, onSubChange } = props;
  return (
    <Card className="min-w-0 overflow-hidden">
      <Tabs
        value={activeSub}
        onValueChange={(value) => onSubChange(value as BacktestAnalyticsSubTab)}
      >
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border-soft bg-inset/35 px-4 py-2.5">
          <TabsList aria-label="回测分析维度" className="max-w-full overflow-x-auto">
            <TabsTrigger value="risk">分期与回撤</TabsTrigger>
            <TabsTrigger value="attribution">收益归因</TabsTrigger>
            <TabsTrigger value="trades">平仓与费用</TabsTrigger>
            <TabsTrigger value="capital">仓位与现金</TabsTrigger>
            <TabsTrigger value="calendar">盈亏日历</TabsTrigger>
          </TabsList>
          <span className="text-2xs text-muted-foreground">当前视角：{scope.name}</span>
        </div>

        {props.detail.intraday_cutoff && (
          <p className="border-b border-border-soft bg-warn-surface/40 px-5 py-2 text-xs text-warn-fg">
            末日估值截至北京时间 {beijingDateTime(props.detail.intraday_cutoff)}
            。最差单日、年化波动率和滚动窗口统计至上一收盘。
          </p>
        )}

        <TabsContent value="risk" className="rounded-none">
          {props.detail.benchmark_carried_days.length > 0 && (
            <details className={note}>
              <summary className="cursor-pointer text-warn-fg">
                基准沿用前值 {props.detail.benchmark_carried_days.length} 日
              </summary>
              {props.detail.benchmark_carried_days.join("、")}
            </details>
          )}
          <RiskPanel
            scope={scope}
            onPeriod={(range) => {
              props.onPeriodChange(range);
              onSubChange("attribution");
            }}
          />
        </TabsContent>

        <TabsContent value="attribution" className="rounded-none">
          <AttributionPanel {...props} />
        </TabsContent>

        <TabsContent value="trades" className="rounded-none">
          <TradePanel {...props} />
        </TabsContent>

        <TabsContent value="capital" className="rounded-none">
          <CapitalPanel {...props} />
        </TabsContent>

        <TabsContent value="calendar" className="rounded-none">
          <CalendarHeatmapPanel
            mode="total"
            data={scope.equity_curve}
            selectedDate={props.selectedDate}
            onSelectDate={(date) => props.onSelectDay(date, "fills")}
          />
        </TabsContent>
      </Tabs>
    </Card>
  );
}
