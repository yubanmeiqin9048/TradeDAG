import { CalendarDays, Filter, GitBranch } from "lucide-react";
import { useMemo, useState } from "react";

import type {
  OverviewBucketStat,
  OverviewDailyPnl,
  OverviewDistributions,
  OverviewExecutionFunnel,
  OverviewMonthlyPnl,
  OverviewPerformanceSummary,
} from "@/shared/api/resources";
import { EmptyState } from "@/shared/ui/empty-state";
import { DataTable, DataTableBody, DataTableHead, DataTableHeader } from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { HelpTip, Tip } from "@/shared/ui/tooltip";
import { isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/shared/lib/decimal";
import { decimal, roundDecimal, signedRatioPercent, unsignedRatioPercent, yuan } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";

type DistKind = "return" | "holding" | "session" | "weekday" | "monthly";

function pnlToneClass(value: string | null | undefined, zeroClass = "text-muted-foreground"): string {
  if (!value || !isNonZeroDecimal(value)) return zeroClass;
  return isPositiveDecimal(value) ? "text-gain-fg" : "text-loss-fg";
}

function signedPct(value: string): string {
  return signedRatioPercent(value, 2);
}

function signedBps(value: string): string {
  const trimmed = value.trim();
  const formatted = decimal(trimmed, 1);
  if (!isNonZeroDecimal(trimmed)) return `${formatted} bps`;
  return trimmed.startsWith("-") ? `${formatted} bps` : `+${formatted} bps`;
}

export function OrderStatsPanel({ stats }: { stats: OverviewPerformanceSummary["order_stats"] }) {
  return (
    <section
      aria-label="卖出原单统计"
      className="flex flex-wrap items-center gap-x-5 gap-y-2 bg-inset/45 px-4 py-2 text-2xs text-muted-foreground [&_b]:font-mono [&_b]:font-semibold [&_b]:tabular-nums"
    >
      <div className="flex items-center gap-1.5">
        <span className="font-medium text-foreground">原单胜率</span>
        <HelpTip
          label="原单统计口径"
          content="同一卖出原单的多笔成交合并计算扣费后的已实现盈亏，按末笔成交排序。原单胜率 = 盈利原单数 ÷ 有成交的卖出原单数，持平计入分母。"
        />
        <b className="text-sm text-foreground">{stats.win_rate == null ? "—" : unsignedRatioPercent(stats.win_rate)}</b>
      </div>
      <span>
        有成交的卖出原单 <b className="text-foreground">{stats.count} 单</b>
        <span className="ml-2 font-mono tabular-nums">盈 {stats.win_count} · 亏 {stats.loss_count} · 平 {stats.flat_count}</span>
      </span>
      <span>
        已实现净收益 <b className={pnlToneClass(stats.realized_pnl)}>{signedYuan(stats.realized_pnl)} 元</b>
      </span>
      <span>
        单均已实现盈亏{" "}
        <b className={pnlToneClass(stats.avg_pnl)}>{stats.avg_pnl == null ? "—" : `${signedYuan(stats.avg_pnl)} 元`}</b>
      </span>
      <span>
        盈亏比 <b className="text-foreground">{stats.profit_loss_ratio == null ? "—" : roundDecimal(stats.profit_loss_ratio)}</b>
      </span>
      <span>
        利润因子 <b className="text-foreground">{stats.profit_factor == null ? "—" : roundDecimal(stats.profit_factor)}</b>
      </span>
      <span>
        最长连盈 / 连亏 <b className="text-foreground">{stats.max_win_streak} / {stats.max_loss_streak} 单</b>
      </span>
    </section>
  );
}

export function DistributionPanel({
  distributions,
  batching = false,
  fill = false,
}: {
  distributions: OverviewDistributions;
  batching?: boolean;
  /** 随父级 flex 容器伸缩：分布行均分可用高度（单行不超过 56px），超出时内部滚动。 */
  fill?: boolean;
}) {
  const [selectedKind, setKind] = useState<DistKind>("return");
  const showMonthly = !batching && distributions.monthly_pnl.length > 0;
  const kind = selectedKind === "monthly" && !showMonthly ? "return" : selectedKind;
  const buckets: readonly OverviewBucketStat[] = {
    return: distributions.return_buckets,
    holding: distributions.holding_days_buckets,
    session: distributions.session_buckets,
    weekday: distributions.weekday_buckets,
    monthly: [],
  }[kind];
  const hasSamples = kind === "monthly" || buckets.some((b) => b.count > 0);
  const maxCount = Math.max(1, ...buckets.map((b) => b.count));

  return (
    <div className={cn("@container flex flex-col", fill && "min-h-0 flex-1")}>
      <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/45 px-4 py-1.5">
        <ToggleGroup<DistKind>
          className="flex-wrap"
          value={[kind]}
          onValueChange={(next) => {
            if (next[0]) setKind(next[0]);
          }}
          aria-label="分布维度切换"
        >
          <ToggleGroupItem value="return" className="h-6 px-2 text-2xs">
            收益率区间
          </ToggleGroupItem>
          <ToggleGroupItem value="holding" className="h-6 px-2 text-2xs">
            持有交易日
          </ToggleGroupItem>
          <ToggleGroupItem value="session" className="h-6 px-2 text-2xs">
            买入时段
          </ToggleGroupItem>
          <ToggleGroupItem value="weekday" className="h-6 px-2 text-2xs">
            星期分布
          </ToggleGroupItem>
          {showMonthly && (
            <ToggleGroupItem value="monthly" className="h-6 px-2 text-2xs">
              月度汇总
            </ToggleGroupItem>
          )}
        </ToggleGroup>
        <span className="inline-flex items-center gap-1 text-2xs text-faint">
          {batching ? "FIFO 匹配批次 · 已实现盈亏（元）" : "逐笔平仓 · 已实现盈亏（元）"}
          {batching && (
            <HelpTip
              label="FIFO 匹配批次口径"
              content="每次卖出按先进先出顺序匹配买入批次。一次卖出匹配多个买入批次时，每个匹配批次单独计入胜率分母。"
            />
          )}
        </span>
      </div>

      {!hasSamples ? (
        <EmptyState
          compact
          icon={Filter}
          title={batching ? "选定范围内尚无 FIFO 匹配批次" : "选定范围内尚无平仓分布样本"}
          description="产生卖出平仓成交后，可按收益率区间、持有交易日、买入时段或星期查看分布"
          className="min-h-[172px]"
        />
      ) : kind === "monthly" ? (
        <MonthlyBreakdownTable rows={distributions.monthly_pnl} />
      ) : (
        <div
          className={cn(
            "divide-y divide-border-soft overflow-y-auto px-4 py-0.5",
            fill ? "flex min-h-0 flex-1 flex-col" : "max-h-[192px]",
          )}
        >
          {buckets.map((b) => {
            const widthPct = b.count > 0 ? Math.max(4, Math.round((b.count / maxCount) * 100)) : 0;
            return (
              <div
                key={b.key}
                className={cn(
                  "grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] items-center gap-x-3 gap-y-1 py-1.5 text-xs @[440px]:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]",
                  fill && "max-h-14 flex-1",
                )}
              >
                <div className="truncate font-medium text-foreground" title={b.label}>
                  {b.label}
                </div>
                <div className="flex items-center gap-2">
                  <div className="h-2 flex-1 overflow-hidden rounded-full bg-muted">
                    {b.count > 0 && (
                      <div className="flex h-full overflow-hidden rounded-full" style={{ width: `${widthPct}%` }}>
                        <span className="bg-gain" style={{ flexGrow: b.win_count }} />
                        <span className="bg-loss" style={{ flexGrow: b.loss_count }} />
                        <span className="bg-border" style={{ flexGrow: b.count - b.win_count - b.loss_count }} />
                      </div>
                    )}
                  </div>
                  <span className="min-w-10 text-right font-mono text-2xs text-muted-foreground tabular-nums">
                    {b.count} {batching ? "批" : "笔"}
                  </span>
                </div>
                <div className="col-span-2 flex items-center justify-between gap-3 font-mono text-2xs tabular-nums @[440px]:col-span-1 @[440px]:justify-end">
                  <span className="text-muted-foreground @[440px]:min-w-[5.5rem] @[440px]:text-right">
                    {batching ? "批次胜率" : "逐笔胜率"} {b.win_rate != null ? unsignedRatioPercent(b.win_rate, 0) : "—"}
                  </span>
                  <span className={cn("@[440px]:hidden @[560px]:inline-block @[560px]:min-w-[5.5rem] @[560px]:text-right", pnlToneClass(b.avg_return))}>
                    {batching ? "批均" : "笔均"} {b.avg_return != null ? signedPct(b.avg_return) : "—"}
                  </span>
                  <span className={cn("min-w-[88px] text-right font-semibold", pnlToneClass(b.total_pnl))}>
                    {b.count > 0 ? signedYuan(b.total_pnl) : "—"}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function MonthlyBreakdownTable({ rows }: { rows: readonly OverviewMonthlyPnl[] }) {
  return (
    <DataTable containerClassName="max-h-[192px] overflow-auto">
      <DataTableHeader>
        <tr>
          <DataTableHead>月份</DataTableHead>
          <DataTableHead numeric>买/平</DataTableHead>
          <DataTableHead numeric>逐笔胜率</DataTableHead>
          <DataTableHead numeric>成交额</DataTableHead>
          <DataTableHead numeric>费用</DataTableHead>
          <DataTableHead numeric>已实现净收益</DataTableHead>
        </tr>
      </DataTableHeader>
      <DataTableBody>
        {[...rows].reverse().map((m) => (
          <tr
            key={m.month}
            className="transition-colors hover:bg-overlay/[.02] [&>td]:h-8 [&>td]:px-3.5 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
          >
            <td className="font-mono font-medium text-foreground tabular-nums">{m.month}</td>
            <td className="text-right font-mono text-muted-foreground tabular-nums">
              {m.buy_count}/{m.sell_count}
            </td>
            <td className="text-right font-mono text-muted-foreground tabular-nums">
              {m.win_rate != null ? unsignedRatioPercent(m.win_rate, 1) : "—"}
            </td>
            <td className="text-right font-mono text-muted-foreground tabular-nums">{yuan(m.turnover)}</td>
            <td className="text-right font-mono text-faint tabular-nums">{yuan(m.fees)}</td>
            <td className={cn("text-right font-mono font-semibold tabular-nums", pnlToneClass(m.realized_pnl))}>
              {signedYuan(m.realized_pnl)}
            </td>
          </tr>
        ))}
      </DataTableBody>
    </DataTable>
  );
}

type CalendarSeries =
  | { mode: "realized"; data: readonly OverviewDailyPnl[] }
  | { mode: "total"; data: readonly { trading_date: string; daily_pnl: string | null; daily_return?: string | null }[] };

type CalendarDay = {
  date: string;
  pnl: string | null;
  dailyReturn?: string | null;
  overview?: OverviewDailyPnl;
};

function heatmapTone(pnl: string | null, maxAbs: number, compact: boolean): string {
  if (pnl == null) return "border border-dashed border-border text-faint";
  const value = Number(pnl);
  const strong = Math.abs(value) > maxAbs * 0.6;
  if (compact) {
    const medium = Math.abs(value) > maxAbs * 0.25;
    if (value > 0) return strong ? "bg-gain/85" : medium ? "bg-gain/55" : "bg-gain/30";
    if (value < 0) return strong ? "bg-loss/85" : medium ? "bg-loss/55" : "bg-loss/30";
    return "bg-muted ring-1 ring-inset ring-border";
  }
  if (value > 0) {
    return strong ? "bg-gain/30 text-gain-fg border-gain/40" : "bg-gain/15 text-gain-fg border-gain/25";
  }
  if (value < 0) {
    return strong ? "bg-loss/30 text-loss-fg border-loss/40" : "bg-loss/15 text-loss-fg border-loss/25";
  }
  return "bg-muted text-muted-foreground border-border-soft";
}

export function CalendarHeatmapPanel({
  mode,
  data,
  compact = false,
  monthly,
  selectedDate,
  onSelectDate,
}: CalendarSeries & {
  compact?: boolean;
  monthly?: readonly { start_date: string; return_rate: string }[];
  selectedDate?: string | null;
  onSelectDate: (tradingDate: string) => void;
}) {
  const metric = mode === "total" ? "每日总盈亏" : "当日已实现盈亏";
  const { groups, maxAbs, hasMissing } = useMemo(() => {
    const rows: CalendarDay[] = mode === "total"
      ? data.map((d) => ({ date: d.trading_date, pnl: d.daily_pnl, dailyReturn: d.daily_return }))
      : data.map((d) => ({ date: d.trading_date, pnl: d.realized_pnl, overview: d }));
    const byMonth = new Map<string, CalendarDay[]>();
    const monthReturns = new Map(monthly?.map((m) => [m.start_date.slice(0, 7), m.return_rate]));
    let maxAbs = 0;
    let hasMissing = false;
    for (const row of rows) {
      const month = row.date.slice(0, 7);
      const list = byMonth.get(month);
      if (list) list.push(row);
      else byMonth.set(month, [row]);
      if (row.pnl == null) hasMissing = true;
      else maxAbs = Math.max(maxAbs, Math.abs(Number(row.pnl)));
    }
    const groups = Array.from(byMonth, ([month, days]) => ({
      month,
      days,
      rate: monthReturns.get(month),
      firstWeekday: (new Date(`${month}-01T00:00:00Z`).getUTCDay() + 6) % 7,
    }));
    return { groups: compact ? groups : groups.reverse(), maxAbs, hasMissing };
  }, [compact, data, mode, monthly]);

  if (!data.length) {
    if (compact) return <p className="px-4 py-3 text-xs text-muted-foreground">暂无交易日净值记录。</p>;
    return (
      <EmptyState
        compact
        icon={CalendarDays}
        title="暂无交易日历盈亏记录"
        description={mode === "total" ? "回测生成日终资产记录后，可按交易日查看总盈亏" : "产生成交后，可按交易日查看已实现盈亏"}
        className="min-h-[200px]"
      />
    );
  }

  function renderDay({ date, pnl, dailyReturn, overview }: CalendarDay, firstWeekday: number) {
    const offset = firstWeekday + Number(date.slice(8)) - 1;
    if (compact && offset % 7 > 4) return null;
    const amount = pnl == null ? "缺失" : signedYuan(pnl);
    const label = `${date} · ${metric} ${amount}${pnl == null ? "" : " 元"}`;
    const details = overview
      ? `${label} · 买 ${overview.buy_count} / 平 ${overview.sell_count} · 费 ${yuan(overview.fees)} 元`
      : label;
    const onlyBought = overview && overview.sell_count === 0 && overview.buy_count > 0;
    const selected = selectedDate === date;
    const button = (
      <button
        key={date}
        type="button"
        aria-label={details}
        aria-pressed={selected}
        onClick={() => onSelectDate(date)}
        title={compact ? `${details} · 收益 ${signedRatioPercent(dailyReturn)}` : undefined}
        style={compact ? { gridColumnStart: offset % 7 + 1, gridRowStart: Math.floor(offset / 7) + 1 } : undefined}
        className={cn(
          "cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          compact
            ? "h-4 rounded-[3px] transition-[filter] hover:brightness-125 2xl:h-5"
            : "flex min-w-[68px] flex-col items-start rounded-md border px-2 py-1 text-left font-mono text-2xs transition-all hover:brightness-95",
          heatmapTone(pnl, maxAbs, compact),
          selected && "ring-2 ring-offset-1 ring-offset-card",
          selected && (compact ? "ring-foreground" : "ring-ring"),
        )}
      >
        {!compact && (
          <>
            <span className="text-[10px] opacity-80">{date.slice(5)}</span>
            <span className="font-semibold tabular-nums">
              {onlyBought ? `买 ${overview.buy_count} 笔` : amount}
            </span>
          </>
        )}
      </button>
    );
    return compact ? button : <Tip key={date} content={details}>{button}</Tip>;
  }

  const calendar = (
    <div
      className={compact
        ? "grid grid-cols-[repeat(auto-fill,minmax(100px,1fr))] gap-3 p-4 2xl:grid-cols-[repeat(auto-fill,minmax(124px,1fr))]"
        : "max-h-[176px] space-y-2.5 overflow-y-auto px-4 py-2.5"}
    >
      {groups.map(({ month, days, rate, firstWeekday }) => (
        <div key={month} className={compact ? "min-w-0" : "space-y-1.5"}>
          <div className={cn(
            "flex justify-between font-mono text-2xs",
            compact ? "mb-1 items-baseline tabular-nums" : "items-center",
          )}>
            <span className="font-semibold text-foreground">{month}</span>
            {compact ? (
              rate != null && <span className={pnlToneClass(rate, "text-foreground")}>{signedRatioPercent(rate)}</span>
            ) : (
              <span className="text-faint">{days.length} 个交易日</span>
            )}
          </div>
          {compact && (
            <div className="mb-[3px] grid grid-cols-5 gap-[3px] text-center text-[9px] leading-none text-faint">
              {["一", "二", "三", "四", "五"].map((day) => <span key={day}>{day}</span>)}
            </div>
          )}
          <div className={compact ? "grid grid-cols-5 gap-[3px]" : "flex flex-wrap gap-1.5"}>
            {days.map((day) => renderDay(day, firstWeekday))}
          </div>
        </div>
      ))}
    </div>
  );
  if (compact) return calendar;

  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/45 px-4 py-1.5 text-2xs text-faint">
        <span>{metric}（元） · 点击日期筛选明细，再次点击取消</span>
        <div className="flex items-center gap-2 font-mono">
          <span className="inline-flex items-center gap-1">
            <span className="size-2.5 rounded-xs bg-loss/70" /> 亏损
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="size-2.5 rounded-xs bg-muted" /> {mode === "total" ? "持平" : "持平/仅买"}
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="size-2.5 rounded-xs bg-gain/70" /> 盈利
          </span>
          {hasMissing && (
            <span className="inline-flex items-center gap-1">
              <span className="size-2.5 rounded-xs border border-dashed border-border" /> 缺失
            </span>
          )}
        </div>
      </div>

      {calendar}
    </div>
  );
}

type ExecutionStats = Pick<
  OverviewExecutionFunnel,
  | "submitted_order_count"
  | "any_filled_order_count"
  | "fully_filled_count"
  | "partial_count"
  | "unfilled_count"
  | "fill_rate"
  | "order_fill_rate"
  | "mean_completion_rate"
>;

function OrderExecutionStats({ execution }: { execution: ExecutionStats }) {
  const rates = [
    { label: "数量成交率", value: execution.fill_rate, hint: "总成交数量 ÷ 总委托数量" },
    {
      label: "原单有成交率",
      value: execution.order_fill_rate,
      hint: `有成交 ${execution.any_filled_order_count} 单 / 已提交 ${execution.submitted_order_count} 单`,
    },
    { label: "原单平均完成度", value: execution.mean_completion_rate, hint: "逐单计算成交比例，等权平均" },
  ];
  const breakdown = [
    { label: "全成", count: execution.fully_filled_count, color: "bg-info" },
    { label: "部分成交", count: execution.partial_count, color: "bg-info/45" },
    { label: "零成交", count: execution.unfilled_count, color: "bg-border" },
  ];

  return (
    <section aria-label="原单执行统计" className="@container px-4 py-3 sm:px-5">
      <div className="grid items-center gap-3 @[760px]:grid-cols-[3fr_2fr]">
        <dl className="grid grid-cols-3 gap-2">
          {rates.map(({ label, value, hint }) => (
            <div key={label} className="space-y-1">
              <dt className="text-2xs text-muted-foreground">{label}</dt>
              <dd className="font-mono text-base leading-none font-semibold text-foreground tabular-nums">
                {value == null ? "—" : unsignedRatioPercent(value)}
              </dd>
              <dd className="text-2xs text-faint tabular-nums">{hint}</dd>
            </div>
          ))}
        </dl>
        <div className="space-y-2">
          <div className="flex flex-wrap justify-between gap-1 text-2xs text-muted-foreground">
            {breakdown.map(({ label, count, color }) => (
              <span key={label} className="inline-flex items-center gap-1.5">
                <i aria-hidden className={cn("size-2 rounded-xs", color)} />
                {label} <b className="font-mono font-semibold text-foreground tabular-nums">{count} 单</b>
              </span>
            ))}
          </div>
          <div aria-hidden className="flex h-1.5 overflow-hidden rounded-full bg-muted">
            {breakdown.map(({ label, count, color }) => (
              <span key={label} className={color} style={{ flexGrow: count }} />
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}

export function ExecutionFunnelPanel(props: { execution: ExecutionStats } | { funnel: OverviewExecutionFunnel }) {
  if ("execution" in props) return <OrderExecutionStats execution={props.execution} />;

  const { funnel } = props;
  const hasAny = funnel.intent_count > 0 || funnel.plan_count > 0 || funnel.submitted_order_count > 0;

  if (!hasAny) {
    return (
      <EmptyState
        compact
        icon={GitBranch}
        title="当前条件下暂无执行转化数据"
        description="工作流产生交易意图、固定计划与原单委托后，这里会展示从信号到成交的转化漏斗、跳过原因与滑点统计"
      />
    );
  }

  const stages = [
    { label: "交易意图", count: funnel.intent_count, hint: `跳过 ${funnel.skipped_intent_count}` },
    {
      label: "固定计划",
      count: funnel.plan_count,
      hint: `过期 ${funnel.expired_plan_count} · 取消 ${funnel.cancelled_plan_count} · 替换 ${funnel.replaced_plan_count}`,
    },
    { label: "已提交原单", count: funnel.submitted_order_count, hint: `在途 ${funnel.open_order_count} · 拒/未发 ${funnel.rejected_order_count}` },
    {
      label: "成交完结",
      count: funnel.filled_order_count + funnel.partial_cancelled_order_count,
      hint: `全成 ${funnel.filled_order_count} · 部成撤余 ${funnel.partial_cancelled_order_count}`,
    },
  ];
  const baseCount = Math.max(1, funnel.intent_count, funnel.plan_count, funnel.submitted_order_count);

  return (
    <div className="divide-y divide-border-soft">
      <div className="grid grid-cols-2 divide-border-soft sm:grid-cols-4 sm:divide-x">
        {stages.map((st, idx) => {
          const pct = Math.min(100, Math.round((st.count / baseCount) * 100));
          return (
            <div key={st.label} className={cn("flex flex-col gap-1.5 px-4 py-3.5 sm:px-5", idx >= 2 && "border-t border-border-soft sm:border-t-0")}>
              <div className="flex items-center justify-between text-2xs text-muted-foreground">
                <span>{st.label}</span>
                <span className="font-mono text-faint tabular-nums">{pct}%</span>
              </div>
              <div className="font-mono text-lg leading-none font-semibold text-foreground tabular-nums">
                {st.count}
              </div>
              <div className="h-1 w-full overflow-hidden rounded-full bg-muted">
                <div className="h-full rounded-full bg-info/80" style={{ width: `${pct}%` }} />
              </div>
              <p className="truncate font-mono text-2xs text-faint tabular-nums">{st.hint}</p>
            </div>
          );
        })}
      </div>

      <OrderExecutionStats execution={funnel} />

      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 bg-inset/45 px-4 py-2.5 text-2xs sm:px-5">
        <Tip content="滑点（bps）= 实际成交均价偏离计划限价的万分比；正数表示不利滑点（买贵/卖低），负数表示价格改善">
          <span className="text-muted-foreground">
            综合滑点{" "}
            <b
              className={cn(
                "font-mono font-semibold tabular-nums",
                funnel.avg_slippage_bps != null && isNonZeroDecimal(funnel.avg_slippage_bps)
                  ? isPositiveDecimal(funnel.avg_slippage_bps)
                    ? "text-loss-fg"
                    : "text-gain-fg"
                  : "text-foreground",
              )}
            >
              {funnel.avg_slippage_bps != null ? signedBps(funnel.avg_slippage_bps) : "—"}
            </b>
          </span>
        </Tip>
        <span className="text-muted-foreground">
          买入滑点{" "}
          <b className="font-mono font-medium text-foreground tabular-nums">
            {funnel.buy_slippage_bps != null ? signedBps(funnel.buy_slippage_bps) : "—"}
          </b>
        </span>
        <span className="text-muted-foreground">
          卖出滑点{" "}
          <b className="font-mono font-medium text-foreground tabular-nums">
            {funnel.sell_slippage_bps != null ? signedBps(funnel.sell_slippage_bps) : "—"}
          </b>
        </span>
        <span className="font-mono text-faint tabular-nums">滑点样本 {funnel.slippage_sample_count} 单</span>
      </div>

      <div className="grid grid-cols-1 divide-y divide-border-soft xl:grid-cols-2 xl:divide-x xl:divide-y-0">
        <div className="min-w-0">
          <div className="flex items-center justify-between border-b border-border-soft bg-overlay/[.018] px-5 py-2 text-2xs font-medium text-muted-foreground">
            <span>规划阶段跳过原因排行</span>
            <span className="font-mono text-faint">共跳过 {funnel.skipped_intent_count} 次</span>
          </div>
          {funnel.top_skip_reasons.length > 0 ? (
            <div className="divide-y divide-border-soft px-5 py-1">
              {funnel.top_skip_reasons.map((item) => (
                <div key={item.reason} className="flex items-center justify-between gap-3 py-2 text-xs">
                  <span className="min-w-0 truncate text-body" title={item.reason}>
                    {item.reason}
                  </span>
                  <div className="flex flex-none items-center gap-2 font-mono text-2xs tabular-nums">
                    <span className="font-medium text-foreground">{item.count} 次</span>
                    <span className="w-11 text-right text-faint">{unsignedRatioPercent(item.share_ratio, 1)}</span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <p className="px-5 py-6 text-center text-xs text-faint">选定范围内无规划跳过记录</p>
          )}
        </div>

        <div className="min-w-0">
          <div className="flex items-center justify-between border-b border-border-soft bg-overlay/[.018] px-5 py-2 text-2xs font-medium text-muted-foreground">
            <span>人工确认 vs 自动确认对比</span>
            <span className="font-mono text-faint">{funnel.confirmation_stats.length} 类方式</span>
          </div>
          {funnel.confirmation_stats.length > 0 ? (
            <DataTable>
              <DataTableHeader sticky={false}>
                <tr>
                  <DataTableHead className="px-3">确认方式</DataTableHead>
                  <DataTableHead numeric className="px-3">计划/提交</DataTableHead>
                  <DataTableHead numeric className="px-3">有成交单</DataTableHead>
                  <DataTableHead numeric className="px-3">逐笔平仓胜率</DataTableHead>
                  <DataTableHead numeric className="px-3">已实现净收益</DataTableHead>
                </tr>
              </DataTableHeader>
              <DataTableBody>
                {funnel.confirmation_stats.map((row) => (
                  <tr
                    key={row.mode}
                    className="transition-colors hover:bg-overlay/[.02] [&>td]:h-9 [&>td]:px-3 [&>td:first-child]:pl-5 [&>td:last-child]:pr-5"
                  >
                    <td className="font-medium text-foreground">
                      {row.mode === "manual" ? "人工确认" : "自动确认"}
                    </td>
                    <td className="text-right font-mono text-muted-foreground tabular-nums">
                      {row.plan_count}/{row.submitted_count}
                    </td>
                    <td className="text-right font-mono text-muted-foreground tabular-nums">
                      {row.filled_order_count}
                    </td>
                    <td className="text-right font-mono text-muted-foreground tabular-nums">
                      {row.win_rate != null ? unsignedRatioPercent(row.win_rate, 1) : "—"}
                    </td>
                    <td className={cn("text-right font-mono font-semibold tabular-nums", pnlToneClass(row.realized_pnl))}>
                      {signedYuan(row.realized_pnl)}
                    </td>
                  </tr>
                ))}
              </DataTableBody>
            </DataTable>
          ) : (
            <p className="px-5 py-6 text-center text-xs text-faint">暂无确认方式对比样本</p>
          )}
        </div>
      </div>
    </div>
  );
}
