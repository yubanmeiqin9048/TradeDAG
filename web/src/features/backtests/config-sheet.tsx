import { Lock } from "lucide-react";

import type { BacktestReportDetail } from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { Badge } from "@/shared/ui/badge";
import {
  Sheet,
  SheetBody,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/shared/ui/sheet";
import { STATIC_FACTS_LABEL } from "@/shared/lib/backtest-trace";
import { beijingDateTime, roundDecimal, shortId, unsignedRatioPercent, yuan } from "@/shared/lib/format";
import { formatPositionLimitPct } from "@/features/units-account/shared";

import { formatBenchmarkSecurity, ratioToPercentString } from "./helpers";

function KvRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-1.5 text-xs">
      <dt className="shrink-0 text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-right font-mono text-foreground tabular-nums">{value}</dd>
    </div>
  );
}

export function BacktestConfigSnapshotSheet({
  open,
  onOpenChange,
  detail,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  detail: BacktestReportDetail;
}) {
  const { summary, locked_config: locked } = detail;
  const volCapLabel = locked.matching.volume_participation_cap
    ? `${roundDecimal(ratioToPercentString(locked.matching.volume_participation_cap), 0)}%`
    : "不限制";
  const slippageLabel = `${locked.matching.slippage_value} ${locked.matching.slippage_mode === "ticks" ? "跳" : "bps"}`;
  const matchingModeLabel =
    locked.matching.matching_mode === "fine"
      ? `精细模式（缺分笔${locked.matching.fine_fallback === "strict" ? "严格报错" : "自动降级"}）`
      : "标准模式";

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-[min(560px,94vw)] sm:max-w-[560px]">
        <SheetHeader>
          <SheetTitle className="flex items-center gap-2">
            <Lock className="size-4 text-muted-foreground" />
            <span>锁定回测配置快照</span>
          </SheetTitle>
          <SheetDescription>
            报告创建于 {beijingDateTime(summary.created_at)}，所用工作流修订、回测单元参数与公式快照均已固定，不受后续编辑影响。
          </SheetDescription>
        </SheetHeader>

        <SheetBody className="space-y-5">
          <section className="space-y-2">
            <h3 className="text-xs font-semibold text-foreground">
              参与工作流（{locked.workflows.length}）
            </h3>
            <div className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/40">
              {locked.workflows.map((wf) => (
                <div
                  key={`${wf.workflow_id}:${wf.revision_id}`}
                  className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-xs"
                >
                  <div className="min-w-0">
                    <div className="font-medium text-foreground">{wf.workflow_name}</div>
                    <div className="font-mono text-2xs text-faint">{wf.workflow_id}</div>
                  </div>
                  <Badge tone={wf.source_kind === "draft" ? "draft" : "mute"} className="font-mono">
                    {wf.source_kind === "draft" ? "草稿快照" : shortId(wf.revision_id, "r-")}
                  </Badge>
                </div>
              ))}
            </div>
          </section>

          <section className="space-y-2">
            <h3 className="text-xs font-semibold text-foreground">区间与撮合规则</h3>
            <dl className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/40 px-3">
              <KvRow
                label="回测区间"
                value={`${summary.start_date} ~ ${summary.end_date}（${summary.trading_days_count} 交易日）`}
              />
              <KvRow label="默认对比基准" value={formatBenchmarkSecurity(locked.benchmark_security)} />
              <KvRow label="撮合模式" value={matchingModeLabel} />
              <KvRow label="滑点设置" value={slippageLabel} />
              <KvRow label="单步成交量参与上限" value={volCapLabel} />
              <KvRow
                label="逐股明细保留策略"
                value={locked.retain_all_node_traces ? "全量轮次保留" : "仅保留有交易动作轮次"}
              />
              <KvRow
                label="盘口档位定价近似"
                value={locked.approximations.book_pricing ? "已开启" : "关闭"}
              />
              <KvRow
                label={`${STATIC_FACTS_LABEL}近似`}
                value={locked.approximations.static_facts ? "已开启" : "关闭"}
              />
              <KvRow
                label="非时点选股目录近似"
                value={locked.approximations.non_pit_sources ? "已开启" : "关闭"}
              />
            </dl>
          </section>

          <section className="space-y-2">
            <h3 className="text-xs font-semibold text-foreground">
              回测单元与费用规则（{locked.units.length}）
            </h3>
            <div className="space-y-2.5">
              {locked.units.map((u) => (
                <div
                  key={u.unit_id}
                  className="rounded-lg border border-border-soft bg-inset/40 px-3 py-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 pb-1.5">
                    <span className="text-xs font-semibold text-foreground">{u.name}</span>
                    <EnvironmentPill environment={u.source_environment} />
                  </div>
                  <dl className="divide-y divide-border-soft/75 border-t border-border-soft">
                    <KvRow label="初始资金" value={`${yuan(u.initial_capital)} 元`} />
                    <KvRow label="最大持股数" value={`${u.max_holdings} 只`} />
                    <KvRow
                      label="单股最大仓位"
                      value={
                        u.max_single_position_pct != null
                          ? unsignedRatioPercent(u.max_single_position_pct)
                          : "不限制"
                      }
                    />
                    <KvRow
                      label="起始总仓位上限"
                      value={formatPositionLimitPct(u.base_position_limit_pct)}
                    />
                    <KvRow
                      label="普通股佣金 / 最低"
                      value={`${unsignedRatioPercent(u.fee_rule.commission_rate, 4)} / ${yuan(u.fee_rule.minimum_commission)} 元`}
                    />
                    <KvRow
                      label="印花税 / 过户费"
                      value={`${unsignedRatioPercent(u.fee_rule.stamp_tax_rate, 4)} / ${unsignedRatioPercent(u.fee_rule.transfer_fee_rate, 4)}`}
                    />
                    <KvRow
                      label="场内 ETF 佣金 / 最低"
                      value={`${unsignedRatioPercent(u.fee_rule.etf_commission_rate, 4)} / ${yuan(u.fee_rule.etf_minimum_commission)} 元`}
                    />
                  </dl>
                </div>
              ))}
            </div>
          </section>

          {Object.keys(locked.manual_schedules).length > 0 && (
            <section className="space-y-2">
              <h3 className="text-xs font-semibold text-foreground">
                手动触发模拟排程（{Object.keys(locked.manual_schedules).length}）
              </h3>
              <div className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/40">
                {Object.entries(locked.manual_schedules).map(([entryKey, dailyTimes]) => (
                  <div
                    key={entryKey}
                    className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
                  >
                    <span className="font-mono text-2xs font-medium text-foreground">
                      {entryKey}
                    </span>
                    <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                      {(dailyTimes ?? []).join("、")}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          )}

          {locked.formula_snapshots.length > 0 && (
            <section className="space-y-2">
              <h3 className="text-xs font-semibold text-foreground">
                锁定公式快照（{locked.formula_snapshots.length}）
              </h3>
              <div className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/40">
                {locked.formula_snapshots.map((snap) => (
                  <div
                    key={`${snap.definition.formula_id}:${snap.snapshot_id}`}
                    className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
                  >
                    <div className="min-w-0">
                      <div className="font-medium text-foreground">{snap.definition.name}</div>
                      <div className="font-mono text-2xs text-faint">
                        {snap.definition.formula_id}
                      </div>
                    </div>
                    <span className="font-mono text-2xs text-muted-foreground">
                      {shortId(snap.snapshot_id, "fs-")}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          )}
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}
