import { ChevronRight, Lock, Workflow } from "lucide-react";
import type { ReactNode } from "react";

import type {
  BacktestReportDetail,
  BacktestUnitConfig,
  FormulaSnapshot,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { Badge } from "@/shared/ui/badge";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/shared/ui/collapsible";
import { CopyableId } from "@/shared/ui/copy-button";
import { CountBadge } from "@/shared/ui/count-badge";
import {
  Sheet,
  SheetBody,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/shared/ui/sheet";
import { StatusDot } from "@/shared/ui/status-dot";
import { HelpTip } from "@/shared/ui/tooltip";
import { APPROXIMATION_SWITCH_ITEMS } from "@/shared/lib/backtest-trace";
import { beijingDateTime, roundDecimal, unsignedRatioPercent, yuan } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";
import { formatPositionLimitPct } from "@/features/units-account/shared";

import { formatBenchmarkSecurity, ratioToPercentString } from "./helpers";

function SectionHeading({
  title,
  count,
  aside,
}: {
  title: string;
  count?: number;
  aside?: ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-2">
      <div className="flex min-w-0 items-center gap-1.5">
        <h3 className="text-2xs font-semibold text-foreground">{title}</h3>
        {count !== undefined && <CountBadge value={count} />}
      </div>
      {aside && <div className="flex shrink-0 items-center gap-1.5">{aside}</div>}
    </div>
  );
}

function MetricCell({
  label,
  tip,
  value,
  mono = false,
  className,
}: {
  label: string;
  tip?: string;
  value: ReactNode;
  mono?: boolean;
  className?: string;
}) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-0.5", className)}>
      <dt className="inline-flex items-center gap-1 text-2xs text-faint">
        <span>{label}</span>
        {tip && <HelpTip content={tip} label={`${label}说明`} />}
      </dt>
      <dd className={cn("min-w-0 text-xs text-foreground", mono && "font-mono tabular-nums")}>
        {value}
      </dd>
    </div>
  );
}

function UnitConfigCard({
  unit,
  defaultFeeOpen,
}: {
  unit: BacktestUnitConfig;
  defaultFeeOpen: boolean;
}) {
  const { fee_rule: fee } = unit;
  return (
    <div className="overflow-hidden rounded-lg border border-border-soft bg-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/35 px-3.5 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-xs font-semibold text-foreground">{unit.name}</span>
          <EnvironmentPill environment={unit.source_environment} />
        </div>
        <CopyableId value={unit.unit_id} prefix="U-" label="单元编号" className="shrink-0" />
      </div>

      <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 px-3.5 py-3 sm:grid-cols-4">
        <MetricCell
          label="初始资金"
          value={
            <span>
              <span className="font-mono font-semibold text-foreground tabular-nums">
                {yuan(unit.initial_capital)}
              </span>
              <span className="ml-0.5 text-2xs text-faint">元</span>
            </span>
          }
        />
        <MetricCell
          label="最大持股数"
          value={
            <span>
              <span className="font-mono font-medium text-foreground tabular-nums">
                {unit.max_holdings}
              </span>
              <span className="ml-0.5 text-2xs text-faint">只</span>
            </span>
          }
        />
        <MetricCell
          label="单股最大仓位"
          value={
            unit.max_single_position_pct != null ? (
              <span className="font-mono font-medium tabular-nums">
                {unsignedRatioPercent(unit.max_single_position_pct)}
              </span>
            ) : (
              <span className="text-muted-foreground">不限制</span>
            )
          }
        />
        <MetricCell
          label="起始总仓位上限"
          mono
          value={<span className="font-medium">{formatPositionLimitPct(unit.base_position_limit_pct)}</span>}
        />
      </dl>

      <Collapsible defaultOpen={defaultFeeOpen}>
        <CollapsibleTrigger className="group flex w-full cursor-pointer items-center gap-2 border-t border-border-soft bg-inset/20 px-3.5 py-2 text-left text-2xs transition-colors hover:bg-accent/40 focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset">
          <ChevronRight
            aria-hidden
            className="size-3.5 shrink-0 text-faint transition-transform duration-150 group-data-panel-open:rotate-90 group-data-panel-open:text-foreground"
          />
          <span className="shrink-0 font-medium text-muted-foreground">费用规则</span>
          <span className="min-w-0 flex-1 truncate text-right font-mono text-faint tabular-nums">
            佣金 {unsignedRatioPercent(fee.commission_rate, 4)}（最低 {yuan(fee.minimum_commission)} 元）· 印花税{" "}
            {unsignedRatioPercent(fee.stamp_tax_rate, 4)}
          </span>
        </CollapsibleTrigger>
        <CollapsibleContent>
          <dl className="grid grid-cols-1 gap-x-5 gap-y-2.5 border-t border-border-soft/75 bg-inset/35 px-3.5 py-3 sm:grid-cols-2">
            <MetricCell
              label="普通股佣金 / 最低"
              mono
              value={`${unsignedRatioPercent(fee.commission_rate, 4)} / ${yuan(fee.minimum_commission)} 元`}
            />
            <MetricCell
              label="场内 ETF 佣金 / 最低"
              mono
              value={`${unsignedRatioPercent(fee.etf_commission_rate, 4)} / ${yuan(fee.etf_minimum_commission)} 元`}
            />
            <MetricCell label="印花税（仅卖出）" mono value={unsignedRatioPercent(fee.stamp_tax_rate, 4)} />
            <MetricCell label="过户费" mono value={unsignedRatioPercent(fee.transfer_fee_rate, 4)} />
          </dl>
        </CollapsibleContent>
      </Collapsible>
    </div>
  );
}

function FormulaSnapshotRow({ snap }: { snap: FormulaSnapshot }) {
  const hasSource = Boolean(snap.definition.text?.trim());
  const idControls = (
    <div className="flex shrink-0 items-center gap-1">
      <CopyableId value={snap.definition.formula_id} prefix="F-" label="公式编号" />
      <CopyableId
        value={snap.snapshot_id}
        prefix="fs-"
        label="公式快照编号"
        className="rounded-md border border-border-soft bg-inset/60 px-1.5 py-0.5 text-body"
      />
    </div>
  );

  if (!hasSource) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
        <span className="min-w-0 truncate font-medium text-foreground">{snap.definition.name}</span>
        {idControls}
      </div>
    );
  }

  return (
    <Collapsible>
      <div className="flex items-center gap-2 px-2 py-1.5">
        <CollapsibleTrigger className="group flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 rounded-md px-1.5 py-1 text-left transition-colors hover:bg-overlay/[.03] focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none">
          <ChevronRight
            aria-hidden
            className="size-3.5 shrink-0 text-faint transition-transform duration-150 group-data-panel-open:rotate-90 group-data-panel-open:text-foreground"
          />
          <span className="truncate font-medium text-foreground">{snap.definition.name}</span>
        </CollapsibleTrigger>
        {idControls}
      </div>
      <CollapsibleContent>
        <div className="border-t border-border-soft/75 bg-inset/35 px-3.5 py-2.5">
          <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-md border border-border-soft bg-card px-3 py-2 font-mono text-2xs leading-relaxed text-body">
            {snap.definition.text}
          </pre>
        </div>
      </CollapsibleContent>
    </Collapsible>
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
  const volCapValue = locked.matching.volume_participation_cap
    ? `${roundDecimal(ratioToPercentString(locked.matching.volume_participation_cap), 0)}%`
    : null;
  const slippageLabel = `${locked.matching.slippage_value} ${locked.matching.slippage_mode === "ticks" ? "跳" : "bps"}`;
  const matchingModeLabel =
    locked.matching.matching_mode === "fine"
      ? `精细模式（缺分笔${locked.matching.fine_fallback === "strict" ? "严格报错" : "自动降级"}）`
      : "标准模式";
  const enabledApproxCount = APPROXIMATION_SWITCH_ITEMS.filter(
    (item) => locked.approximations[item.key],
  ).length;
  const manualEntries = Object.entries(locked.manual_schedules);
  const workflowNameById = new Map(locked.workflows.map((wf) => [wf.workflow_id, wf.workflow_name]));
  const benchmarkName = locked.benchmark_security.name?.trim();
  const benchmarkCode = `${locked.benchmark_security.market}.${locked.benchmark_security.code}`;

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-[min(600px,94vw)] sm:max-w-[600px]">
        <SheetHeader className="bg-inset/35">
          <div className="flex flex-wrap items-center gap-2">
            <SheetTitle className="flex items-center gap-1.5">
              <Lock aria-hidden className="size-3.5 text-muted-foreground" />
              <span>回测配置</span>
            </SheetTitle>
            <Badge tone="ok">已锁定快照</Badge>
            <CopyableId value={summary.report_id} prefix="BT-" label="报告编号" />
          </div>
          <SheetDescription>
            创建于 {beijingDateTime(summary.created_at)}，所用工作流修订、回测单元参数与公式快照均已固定，不受后续编辑影响。
          </SheetDescription>
        </SheetHeader>

        <SheetBody className="divide-y divide-border-soft text-xs">
          <section className="space-y-2.5 px-5 py-4">
            <SectionHeading title="参与工作流" count={locked.workflows.length} />
            <div className="divide-y divide-border-soft overflow-hidden rounded-lg border border-border-soft bg-inset/35">
              {locked.workflows.map((wf) => (
                <div
                  key={`${wf.workflow_id}:${wf.revision_id}`}
                  className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5"
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <Workflow aria-hidden className="size-3.5 flex-none text-muted-foreground" />
                    <span className="truncate font-medium text-foreground">{wf.workflow_name}</span>
                    <CopyableId
                      value={wf.workflow_id}
                      prefix="W-"
                      label="工作流编号"
                      className="shrink-0"
                    />
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    {wf.source_kind === "draft" ? (
                      <Badge tone="draft">草稿快照</Badge>
                    ) : (
                      <CopyableId
                        value={wf.revision_id}
                        prefix="r-"
                        label="修订编号"
                        className="rounded-md border border-border-soft bg-card px-2 py-0.5 text-body shadow-control hover:bg-accent"
                      />
                    )}
                  </div>
                </div>
              ))}
            </div>
          </section>

          <section className="space-y-3 px-5 py-4">
            <SectionHeading title="区间与撮合规则" />
            <dl className="grid grid-cols-1 gap-x-5 gap-y-3 rounded-lg border border-border-soft bg-inset/40 p-3.5 sm:grid-cols-2">
              <MetricCell
                label="回测区间"
                className="sm:col-span-2"
                value={
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono font-medium text-foreground tabular-nums">
                      {summary.start_date} ~ {summary.end_date}
                    </span>
                    <Badge tone="mute" className="font-mono tabular-nums">
                      {summary.trading_days_count} 交易日
                    </Badge>
                  </div>
                }
              />
              <MetricCell
                label="默认对比基准"
                value={
                  benchmarkName ? (
                    <span className="inline-flex flex-wrap items-baseline gap-1.5">
                      <span className="font-medium text-foreground">{benchmarkName}</span>
                      <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                        {benchmarkCode}
                      </span>
                    </span>
                  ) : (
                    <span className="font-mono font-medium tabular-nums">
                      {formatBenchmarkSecurity(locked.benchmark_security)}
                    </span>
                  )
                }
              />
              <MetricCell
                label="撮合模式"
                tip="标准模式按历史分钟 K 线撮合；精细模式优先按历史分笔成交撮合。"
                value={<span className="font-medium text-foreground">{matchingModeLabel}</span>}
              />
              <MetricCell
                label="单边滑点"
                tip="按最小报价跳数或万分比（bps）计算单边不利滑点。"
                mono
                value={<span className="font-medium">{slippageLabel}</span>}
              />
              <MetricCell
                label="单步成交量参与上限"
                tip="单笔成交不超过该时段成交量的此比例，未设置表示不限。"
                value={
                  volCapValue ? (
                    <span className="font-mono font-medium tabular-nums">{volCapValue}</span>
                  ) : (
                    <span className="text-muted-foreground">不限制</span>
                  )
                }
              />
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border-soft pt-2.5 sm:col-span-2">
                <dt className="inline-flex items-center gap-1 text-2xs text-faint">
                  <span>逐股明细保留策略</span>
                  <HelpTip
                    label="逐股明细保留策略说明"
                    content="默认保存产生计划、委托或撤单的轮次明细；开启后同时保存无交易轮次的逐股中间记录。"
                  />
                </dt>
                <dd>
                  <Badge tone={locked.retain_all_node_traces ? "ok" : "mute"}>
                    {locked.retain_all_node_traces ? "全量轮次保留" : "仅保留有交易动作轮次"}
                  </Badge>
                </dd>
              </div>
            </dl>
          </section>

          <section className="space-y-2.5 px-5 py-4">
            <SectionHeading
              title="历史数据近似"
              aside={
                <Badge tone={enabledApproxCount > 0 ? "warn" : "ok"}>
                  {enabledApproxCount > 0 ? `已开启 ${enabledApproxCount} 项` : "未启用近似"}
                </Badge>
              }
            />
            <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-card">
              {APPROXIMATION_SWITCH_ITEMS.map(({ key, title, description }) => {
                const enabled = locked.approximations[key];
                return (
                  <div key={key} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                    <span className="inline-flex min-w-0 items-center gap-2">
                      <StatusDot tone={enabled ? "warn" : "mute"} />
                      <span className="truncate font-medium text-foreground">{title}</span>
                      <HelpTip content={description} label={`${title}说明`} />
                    </span>
                    <Badge tone={enabled ? "warn" : "mute"} className="shrink-0">
                      {enabled ? "已开启" : "已关闭"}
                    </Badge>
                  </div>
                );
              })}
            </div>
          </section>

          <section className="space-y-3 px-5 py-4">
            <SectionHeading title="回测单元与费用规则" count={locked.units.length} />
            <div className="space-y-3">
              {locked.units.map((unit) => (
                <UnitConfigCard
                  key={unit.unit_id}
                  unit={unit}
                  defaultFeeOpen={locked.units.length === 1}
                />
              ))}
            </div>
          </section>

          {manualEntries.length > 0 && (
            <section className="space-y-2.5 px-5 py-4">
              <SectionHeading title="手动触发模拟排程" count={manualEntries.length} />
              <div className="divide-y divide-border-soft overflow-hidden rounded-lg border border-border-soft bg-inset/35">
                {manualEntries.map(([entryKey, dailyTimes]) => {
                  const sepIndex = entryKey.indexOf(":");
                  const wfId = sepIndex > 0 ? entryKey.slice(0, sepIndex) : "";
                  const entryId = sepIndex > 0 ? entryKey.slice(sepIndex + 1) : entryKey;
                  const wfName = wfId ? workflowNameById.get(wfId) : undefined;
                  return (
                    <div
                      key={entryKey}
                      className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5"
                    >
                      <div className="flex min-w-0 items-center gap-1.5">
                        {wfName && (
                          <span className="truncate font-medium text-foreground">{wfName}</span>
                        )}
                        <span className="truncate font-mono text-2xs text-muted-foreground">
                          {wfName ? `· ${entryId}` : entryKey}
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-1">
                        {(dailyTimes ?? []).map((t) => (
                          <Badge key={t} tone="mute" className="font-mono tabular-nums">
                            {t}
                          </Badge>
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          {locked.formula_snapshots.length > 0 && (
            <section className="space-y-2.5 px-5 py-4">
              <SectionHeading title="锁定公式快照" count={locked.formula_snapshots.length} />
              <div className="divide-y divide-border-soft overflow-hidden rounded-lg border border-border-soft bg-card">
                {locked.formula_snapshots.map((snap) => (
                  <FormulaSnapshotRow
                    key={`${snap.definition.formula_id}:${snap.snapshot_id}`}
                    snap={snap}
                  />
                ))}
              </div>
            </section>
          )}
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}
