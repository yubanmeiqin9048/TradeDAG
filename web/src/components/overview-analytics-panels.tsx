import { CalendarDays, Filter, GitBranch } from "lucide-react";
import { useMemo, useState } from "react";

import type {
  OverviewBucketStat,
  OverviewDailyPnl,
  OverviewDistributions,
  OverviewExecutionFunnel,
  OverviewMonthlyPnl,
} from "@/api/resources";
import { EmptyState } from "@/components/ui/empty-state";
import { DataTable, DataTableBody, DataTableHead, DataTableHeader } from "@/components/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { isNonZeroDecimal, isPositiveDecimal, signedYuan } from "@/lib/decimal";
import { decimal, yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

type DistKind = "return" | "holding" | "session" | "weekday" | "monthly";

function pnlToneClass(value: string | null | undefined): string {
  if (!value || !isNonZeroDecimal(value)) return "text-muted-foreground";
  return isPositiveDecimal(value) ? "text-gain-fg" : "text-loss-fg";
}

function signedPct(value: string): string {
  const trimmed = value.trim();
  const formatted = decimal(trimmed, 2);
  if (!isNonZeroDecimal(trimmed)) return `${formatted}%`;
  return trimmed.startsWith("-") ? `${formatted}%` : `+${formatted}%`;
}

function signedBps(value: string): string {
  const trimmed = value.trim();
  const formatted = decimal(trimmed, 1);
  if (!isNonZeroDecimal(trimmed)) return `${formatted} bps`;
  return trimmed.startsWith("-") ? `${formatted} bps` : `+${formatted} bps`;
}

export function DistributionPanel({ distributions }: { distributions: OverviewDistributions }) {
  const [kind, setKind] = useState<DistKind>("return");

  const buckets: readonly OverviewBucketStat[] = useMemo(() => {
    if (kind === "return") return distributions.return_buckets;
    if (kind === "holding") return distributions.holding_days_buckets;
    if (kind === "session") return distributions.session_buckets;
    if (kind === "weekday") return distributions.weekday_buckets;
    return [];
  }, [distributions, kind]);

  const hasSamples =
    kind === "monthly" ? distributions.monthly_pnl.length > 0 : buckets.some((b) => b.count > 0);
  const maxCount = Math.max(1, ...buckets.map((b) => b.count));

  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/45 px-4 py-2 sm:px-5">
        <ToggleGroup
          value={[kind]}
          onValueChange={(next) => {
            const picked = next[0] as DistKind | undefined;
            if (picked) setKind(picked);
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
          <ToggleGroupItem value="monthly" className="h-6 px-2 text-2xs">
            月度汇总
          </ToggleGroupItem>
        </ToggleGroup>
        <span className="text-2xs text-faint">按平仓成交精确统计各分桶胜率与盈亏</span>
      </div>

      {!hasSamples ? (
        <EmptyState
          compact
          icon={Filter}
          title="选定范围内尚无平仓分布样本"
          description="产生卖出平仓成交后，将按收益率区间、持有交易日、买入时段、星期与月份自动汇总分布"
          className="min-h-[216px]"
        />
      ) : kind === "monthly" ? (
        <MonthlyBreakdownTable rows={distributions.monthly_pnl} />
      ) : (
        <div className="divide-y divide-border-soft px-4 py-1 sm:px-5">
          {buckets.map((b) => {
            const widthPct = b.count > 0 ? Math.max(4, Math.round((b.count / maxCount) * 100)) : 0;
            const winPct = b.count > 0 ? Math.round((b.win_count / b.count) * 100) : 0;
            const lossPct = b.count > 0 ? Math.round((b.loss_count / b.count) * 100) : 0;
            return (
              <div
                key={b.key}
                className="grid grid-cols-12 items-center gap-2 py-2 text-xs"
              >
                <div className="col-span-4 truncate font-medium text-foreground sm:col-span-3">
                  {b.label}
                </div>
                <div className="col-span-4 flex items-center gap-2 sm:col-span-4">
                  <div className="h-2 flex-1 overflow-hidden rounded-full bg-muted">
                    {b.count > 0 && (
                      <div className="flex h-full overflow-hidden rounded-full" style={{ width: `${widthPct}%` }}>
                        {winPct > 0 && <span className="bg-gain" style={{ width: `${winPct}%` }} />}
                        {lossPct > 0 && <span className="bg-loss" style={{ width: `${lossPct}%` }} />}
                        {winPct + lossPct < 100 && (
                          <span className="bg-border" style={{ width: `${100 - winPct - lossPct}%` }} />
                        )}
                      </div>
                    )}
                  </div>
                  <span className="w-10 text-right font-mono text-2xs text-muted-foreground tabular-nums">
                    {b.count} 笔
                  </span>
                </div>
                <div className="col-span-4 flex items-center justify-end gap-3 font-mono text-2xs tabular-nums sm:col-span-5">
                  <span className="text-muted-foreground">
                    胜率 {b.win_rate_pct != null ? `${decimal(b.win_rate_pct, 0)}%` : "—"}
                  </span>
                  <span className={cn("hidden sm:inline", pnlToneClass(b.avg_return_pct))}>
                    均 {b.avg_return_pct != null ? signedPct(b.avg_return_pct) : "—"}
                  </span>
                  <span className={cn("min-w-[72px] text-right font-semibold", pnlToneClass(b.total_pnl))}>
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
    <div className="max-h-[240px] overflow-auto">
      <DataTable>
        <DataTableHeader sticky={false}>
          <tr>
            <DataTableHead>月份</DataTableHead>
            <DataTableHead numeric>买/平</DataTableHead>
            <DataTableHead numeric>胜率</DataTableHead>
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
                {m.win_rate_pct != null ? `${decimal(m.win_rate_pct, 1)}%` : "—"}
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
    </div>
  );
}

export function CalendarHeatmapPanel({
  data,
  selectedDate,
  onSelectDate,
}: {
  data: readonly OverviewDailyPnl[];
  selectedDate?: string | null;
  onSelectDate: (tradingDate: string) => void;
}) {
  const { groups, maxAbs } = useMemo(() => {
    const byMonth = new Map<string, OverviewDailyPnl[]>();
    let maxVal = 0;
    for (const day of data) {
      const m = day.trading_date.slice(0, 7);
      const list = byMonth.get(m);
      if (list) list.push(day);
      else byMonth.set(m, [day]);
      maxVal = Math.max(maxVal, Math.abs(Number(day.realized_pnl)));
    }
    return {
      groups: [...byMonth.entries()].reverse(),
      maxAbs: maxVal || 1,
    };
  }, [data]);

  if (!data.length) {
    return (
      <EmptyState
        compact
        icon={CalendarDays}
        title="暂无交易日历盈亏记录"
        description="产生交易后，这里按交易日呈现实盘/模拟盈亏热力格，点击任意日期可下钻筛选当日明细"
        className="min-h-[248px]"
      />
    );
  }

  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/45 px-4 py-2 text-2xs text-faint sm:px-5">
        <span>点击任意交易日格可按单日下钻筛选，再次点击取消</span>
        <div className="flex items-center gap-2 font-mono">
          <span className="inline-flex items-center gap-1">
            <span className="size-2.5 rounded-xs bg-loss/70" /> 亏损
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="size-2.5 rounded-xs bg-muted" /> 持平/仅买
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="size-2.5 rounded-xs bg-gain/70" /> 盈利
          </span>
        </div>
      </div>

      <div className="max-h-[228px] space-y-3 overflow-y-auto px-4 py-3 sm:px-5">
        {groups.map(([month, days]) => (
          <div key={month} className="space-y-1.5">
            <div className="flex items-center justify-between text-2xs text-muted-foreground">
              <span className="font-mono font-semibold text-foreground">{month}</span>
              <span className="font-mono text-faint">{days.length} 个交易日</span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {days.map((d) => {
                const val = Number(d.realized_pnl);
                const intensity = Math.min(1, Math.abs(val) / maxAbs);
                const isSelected = selectedDate === d.trading_date;
                const levelClass =
                  val > 0
                    ? intensity > 0.6
                      ? "bg-gain/30 text-gain-fg border-gain/40"
                      : "bg-gain/15 text-gain-fg border-gain/25"
                    : val < 0
                      ? intensity > 0.6
                        ? "bg-loss/30 text-loss-fg border-loss/40"
                        : "bg-loss/15 text-loss-fg border-loss/25"
                      : "bg-muted text-muted-foreground border-border-soft";
                return (
                  <Tip
                    key={d.trading_date}
                    content={`${d.trading_date} · 已实现 ${signedYuan(d.realized_pnl)} 元 · 买 ${d.buy_count} / 平 ${d.sell_count} · 费 ${yuan(d.fees)} 元`}
                  >
                    <button
                      type="button"
                      onClick={() => onSelectDate(d.trading_date)}
                      className={cn(
                        "flex min-w-[68px] cursor-pointer flex-col items-start rounded-md border px-2 py-1 text-left font-mono text-2xs transition-all hover:brightness-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        levelClass,
                        isSelected && "ring-2 ring-ring ring-offset-1 ring-offset-card",
                      )}
                    >
                      <span className="text-[10px] opacity-80">{d.trading_date.slice(5)}</span>
                      <span className="font-semibold tabular-nums">
                        {isNonZeroDecimal(d.realized_pnl) ? signedYuan(d.realized_pnl) : `买${d.buy_count}`}
                      </span>
                    </button>
                  </Tip>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function ExecutionFunnelPanel({ funnel }: { funnel: OverviewExecutionFunnel }) {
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

      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 bg-inset/45 px-4 py-2.5 text-2xs sm:px-5">
        <span className="text-muted-foreground">
          申报股数成交率{" "}
          <b className="font-mono font-semibold text-foreground tabular-nums">
            {funnel.fill_rate_pct != null ? `${decimal(funnel.fill_rate_pct, 1)}%` : "—"}
          </b>
        </span>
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
                    <span className="w-11 text-right text-faint">{decimal(item.share_pct, 1)}%</span>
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
            <div className="overflow-x-auto">
              <DataTable>
                <DataTableHeader sticky={false}>
                  <tr>
                    <DataTableHead className="px-3">确认方式</DataTableHead>
                    <DataTableHead numeric className="px-3">计划/提交</DataTableHead>
                    <DataTableHead numeric className="px-3">有成交单</DataTableHead>
                    <DataTableHead numeric className="px-3">平仓胜率</DataTableHead>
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
                        {row.win_rate_pct != null ? `${decimal(row.win_rate_pct, 1)}%` : "—"}
                      </td>
                      <td className={cn("text-right font-mono font-semibold tabular-nums", pnlToneClass(row.realized_pnl))}>
                        {signedYuan(row.realized_pnl)}
                      </td>
                    </tr>
                  ))}
                </DataTableBody>
              </DataTable>
            </div>
          ) : (
            <p className="px-5 py-6 text-center text-xs text-faint">暂无确认方式对比样本</p>
          )}
        </div>
      </div>
    </div>
  );
}
