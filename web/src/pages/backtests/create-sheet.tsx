import { useQuery } from "@tanstack/react-query";
import { Play } from "lucide-react";
import { useMemo, useState } from "react";

import { allWorkflowsQueryOptions, backtestPreviewQueryOptions } from "@/api/queries";
import {
  api,
  type BacktestApproximations,
  type BacktestFineFallback,
  type BacktestMatchingMode,
  type BacktestReportSummary,
  type BacktestSlippageMode,
  type BacktestUnitConfig,
  type BacktestUnitOverride,
  type CreateBacktestRequest,
  type FeeRule,
} from "@/api/resources";
import { EnvironmentPill } from "@/components/environment-pill";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  Sheet,
  SheetBody,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { useAction } from "@/hooks/use-command";
import { shortId, yuan } from "@/lib/format";
import { FEE_FIELDS, formatSinglePositionPct, parseFeeRule } from "@/pages/units/shared";

import {
  CUSTOM_ETF_OPTION,
  DATE_PRESETS,
  computeBacktestDateRange,
  getBenchmarkIndexOptions,
  isValidPositiveAmount,
  normalizeManualTimes,
  percentToRatioString,
  resolveCustomEtfBenchmark,
  type DatePresetKey,
} from "./helpers";

interface UnitDraftState {
  initialCapital: string;
  customFeeEnabled: boolean;
  feeRule: FeeRule;
}

export interface CreateBacktestSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (report: BacktestReportSummary) => void;
}

export function CreateBacktestSheet({ open, onOpenChange, onCreated }: CreateBacktestSheetProps) {
  const workflowsQuery = useQuery(allWorkflowsQueryOptions({ enabled: open }));
  const savedWorkflows = useMemo(
    () => (workflowsQuery.data?.items ?? []).filter((w) => !w.archived && Boolean(w.revision_id)),
    [workflowsQuery.data?.items],
  );

  const [name, setName] = useState("");
  const [notes, setNotes] = useState("");
  const [selectedWorkflowIds, setSelectedWorkflowIds] = useState<string[]>([]);

  const initialDates = useMemo(() => computeBacktestDateRange("1m"), []);
  const [startDate, setStartDate] = useState(initialDates.startDate);
  const [endDate, setEndDate] = useState(initialDates.endDate);

  const benchmarkIndexOptions = useMemo(() => getBenchmarkIndexOptions(), []);
  const [benchmarkChoice, setBenchmarkChoice] = useState<string>("SH000300");
  const [customEtfCode, setCustomEtfCode] = useState("");

  const [unitDrafts, setUnitDrafts] = useState<Record<string, UnitDraftState>>({});
  const [manualTimes, setManualTimes] = useState<Record<string, string>>({});

  const [matchingMode, setMatchingMode] = useState<BacktestMatchingMode>("standard");
  const [fineFallback, setFineFallback] = useState<BacktestFineFallback>("downgrade");
  const [slippageMode, setSlippageMode] = useState<BacktestSlippageMode>("ticks");
  const [slippageValue, setSlippageValue] = useState("1");
  const [slippageDirty, setSlippageDirty] = useState(false);
  const [volCapPct, setVolCapPct] = useState("25");

  const [approximations, setApproximations] = useState<BacktestApproximations>({
    book_pricing: true,
    static_facts: false,
    non_pit_sources: false,
  });
  const [retainAllNodeTraces, setRetainAllNodeTraces] = useState(false);

  const previewQuery = useQuery(
    backtestPreviewQueryOptions(selectedWorkflowIds, {
      enabled: open && selectedWorkflowIds.length > 0,
    }),
  );
  const preview = previewQuery.data;

  const getUnitDraft = (unit: BacktestUnitConfig): UnitDraftState => {
    const existing = unitDrafts[unit.unit_id];
    if (existing) return existing;
    return {
      initialCapital: unit.initial_capital,
      customFeeEnabled: false,
      feeRule: { ...unit.fee_rule },
    };
  };

  const patchUnitDraft = (unit: BacktestUnitConfig, patch: Partial<UnitDraftState>) => {
    setUnitDrafts((prev) => {
      const base = prev[unit.unit_id] ?? {
        initialCapital: unit.initial_capital,
        customFeeEnabled: false,
        feeRule: { ...unit.fee_rule },
      };
      return {
        ...prev,
        [unit.unit_id]: { ...base, ...patch },
      };
    });
  };

  const toggleWorkflow = (workflowId: string, checked: boolean) => {
    setSelectedWorkflowIds((prev) => {
      if (checked) {
        return prev.includes(workflowId) ? prev : [...prev, workflowId];
      }
      return prev.filter((id) => id !== workflowId);
    });
  };

  const applyDatePreset = (preset: DatePresetKey) => {
    const next = computeBacktestDateRange(preset);
    setStartDate(next.startDate);
    setEndDate(next.endDate);
  };

  const handleMatchingModeChange = (next: BacktestMatchingMode) => {
    setMatchingMode(next);
    if (!slippageDirty) {
      setSlippageValue(next === "fine" ? "0" : "1");
    }
  };

  const benchmarkSelectItems = useMemo(() => {
    const map: Record<string, string> = {};
    for (const opt of benchmarkIndexOptions) {
      map[opt.value] = opt.label;
    }
    map[CUSTOM_ETF_OPTION] = "自定义场内 ETF…";
    return map;
  }, [benchmarkIndexOptions]);

  const preflightErrors = useMemo(() => {
    const errors: string[] = [];
    if (selectedWorkflowIds.length === 0) {
      errors.push("请至少选择一张已保存的交易工作流");
    }
    if (!startDate || !endDate) {
      errors.push("请选择完整的回测起止日期");
    } else if (startDate > endDate) {
      errors.push("回测起始日期不能晚于结束日期");
    }

    if (benchmarkChoice === CUSTOM_ETF_OPTION) {
      const res = resolveCustomEtfBenchmark(customEtfCode);
      if (!res.valid) errors.push(res.error);
    }

    if (preview) {
      for (const issue of preview.issues) {
        errors.push(issue.message);
      }

      let configuredManualCount = 0;
      for (const entry of preview.manual_entries) {
        const key = `${entry.workflow_id}:${entry.entry_id}`;
        const raw = manualTimes[key] ?? "";
        const parsed = normalizeManualTimes(raw);
        if (parsed.invalidToken) {
          errors.push(`手动触发入口「${entry.entry_name}」的模拟时刻「${parsed.invalidToken}」格式无效（应为 HH:MM 或 HH:MM:SS）`);
        } else if (parsed.times.length > 0) {
          configuredManualCount += 1;
        }
      }

      if (!preview.has_auto_triggers && configuredManualCount === 0) {
        if (preview.manual_entries.length > 0) {
          errors.push("所选工作流仅包含手动触发入口，请至少为一个手动入口填写每日模拟触发时刻（如 09:30:00）");
        } else {
          errors.push("所选工作流没有任何已启用的可触发入口，无法启动历史回测");
        }
      }

      for (const unit of preview.units) {
        const draft = unitDrafts[unit.unit_id];
        if (!draft) continue;
        if (draft.initialCapital.trim() !== "" && !isValidPositiveAmount(draft.initialCapital)) {
          errors.push(`回测单元「${unit.name}」的初始资金须为大于 0 的有效金额`);
        }
        if (draft.customFeeEnabled && !parseFeeRule(draft.feeRule)) {
          errors.push(`回测单元「${unit.name}」存在格式无效的覆写费率字段`);
        }
      }
    }

    const slipTrimmed = slippageValue.trim();
    if (slipTrimmed !== "" && (!Number.isFinite(Number(slipTrimmed)) || Number(slipTrimmed) < 0)) {
      errors.push("单边滑点数值须为非负数字");
    }

    const capTrimmed = volCapPct.trim();
    if (capTrimmed !== "") {
      const capNum = Number(capTrimmed);
      if (!Number.isFinite(capNum) || capNum <= 0 || capNum > 100) {
        errors.push("成交量参与比例上限须在 (0, 100] 百分比范围内，或留空表示不限");
      }
    }

    return errors;
  }, [
    benchmarkChoice,
    customEtfCode,
    endDate,
    manualTimes,
    preview,
    selectedWorkflowIds.length,
    slippageValue,
    startDate,
    unitDrafts,
    volCapPct,
  ]);

  const nonPitWarnings = useMemo(() => {
    if (!preview || approximations.non_pit_sources) return [];
    return preview.workflows.flatMap((w) =>
      w.non_pit_strategies.map((s) => `${w.workflow_name} 引用了非历史时点选股目录 ${s}`),
    );
  }, [approximations.non_pit_sources, preview]);

  const createAction = useAction(async (body: CreateBacktestRequest) => api.createBacktest(body));

  const canSubmit =
    selectedWorkflowIds.length > 0 &&
    !previewQuery.isPending &&
    !previewQuery.error &&
    preflightErrors.length === 0 &&
    !createAction.pending;

  const handleSubmit = async () => {
    if (!canSubmit) return;
    let resolvedBenchmark = benchmarkChoice;
    if (benchmarkChoice === CUSTOM_ETF_OPTION) {
      const parsed = resolveCustomEtfBenchmark(customEtfCode);
      if (!parsed.valid) return;
      resolvedBenchmark = parsed.benchmark;
    }

    const unit_overrides: Record<string, BacktestUnitOverride> = {};
    for (const unit of preview?.units ?? []) {
      const draft = unitDrafts[unit.unit_id];
      if (!draft) continue;
      const capTrimmed = draft.initialCapital.trim();
      const capChanged = capTrimmed !== "" && capTrimmed !== unit.initial_capital;
      const parsedFee = draft.customFeeEnabled ? parseFeeRule(draft.feeRule) : undefined;
      if (capChanged || parsedFee) {
        unit_overrides[unit.unit_id] = {
          ...(capChanged ? { initial_capital: capTrimmed } : {}),
          ...(parsedFee ? { fee_rule: parsedFee } : {}),
        };
      }
    }

    const manual_schedules: Record<string, string[]> = {};
    for (const entry of preview?.manual_entries ?? []) {
      const key = `${entry.workflow_id}:${entry.entry_id}`;
      const raw = manualTimes[key] ?? "";
      const { times } = normalizeManualTimes(raw);
      if (times.length > 0) {
        manual_schedules[key] = times;
      }
    }

    const body: CreateBacktestRequest = {
      ...(name.trim() ? { name: name.trim() } : {}),
      notes: notes.trim(),
      workflow_ids: selectedWorkflowIds,
      start_date: startDate,
      end_date: endDate,
      benchmark: resolvedBenchmark,
      unit_overrides,
      manual_schedules,
      matching: {
        matching_mode: matchingMode,
        fine_fallback: fineFallback,
        slippage_mode: slippageMode,
        slippage_value: slippageValue.trim() || (matchingMode === "fine" ? "0" : "1"),
        volume_participation_cap: percentToRatioString(volCapPct),
      },
      approximations,
      retain_all_node_traces: retainAllNodeTraces,
    };

    const created = await createAction.run(body);
    if (created) {
      toast.success("已提交历史回测任务", created.name);
      onCreated(created);
      onOpenChange(false);
    }
  };

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-[min(640px,94vw)]">
        <SheetHeader className="bg-inset/35">
          <div className="flex items-center gap-2">
            <i aria-hidden className="size-2 flex-none rounded-full border-[1.75px] border-sim" />
            <SheetTitle>新建历史回测</SheetTitle>
          </div>
          <SheetDescription>
            选择一张或多张已保存交易工作流，启动瞬间深拷贝锁定工作流修订、轮次公式快照与回测单元参数，完全隔离于实盘与实时模拟账本。
          </SheetDescription>
        </SheetHeader>

        <SheetBody className="divide-y divide-border-soft text-xs">
          {createAction.error && (
            <div className="px-5 py-3">
              <ErrorBanner error={createAction.error} />
            </div>
          )}

          {selectedWorkflowIds.length > 0 && preflightErrors.length > 0 && (
            <div className="px-5 py-3">
              <Banner tone="warn" variant="inline" role="alert">
                <div className="space-y-1">
                  <div className="font-medium text-foreground">启动前校验提示</div>
                  <ul className="list-disc space-y-0.5 pl-4 text-2xs text-warn-fg">
                    {preflightErrors.map((err, idx) => (
                      <li key={idx}>{err}</li>
                    ))}
                  </ul>
                </div>
              </Banner>
            </div>
          )}

          {nonPitWarnings.length > 0 && (
            <div className="px-5 py-3">
              <Banner tone="warn" variant="inline">
                <div className="space-y-0.5 text-2xs">
                  <div className="font-medium text-foreground">非时点选股策略提醒</div>
                  <p className="text-muted-foreground">
                    {nonPitWarnings.join("；")}。若需在历史回测中按上市日期过滤放行，请开启下方「非时点选股目录近似」。
                  </p>
                </div>
              </Banner>
            </div>
          )}

          <section className="space-y-3 px-5 py-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <span className="text-2xs font-medium text-muted-foreground">报告名称（可选）</span>
                <Input
                  aria-label="回测报告名称"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="留空按工作流名称与日期区间自动生成"
                />
              </div>
              <div className="flex flex-col gap-1">
                <span className="text-2xs font-medium text-muted-foreground">备注说明（可选）</span>
                <Input
                  aria-label="回测报告备注"
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                  placeholder="记录参数变更或实验假设…"
                />
              </div>
            </div>
          </section>

          <section className="space-y-2.5 px-5 py-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-2xs font-semibold text-foreground">
                选择协同交易工作流（已选 {selectedWorkflowIds.length} 张）
              </span>
              {savedWorkflows.length > 1 && (
                <div className="flex items-center gap-1">
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-6 px-2 text-2xs"
                    onClick={() => setSelectedWorkflowIds(savedWorkflows.map((w) => w.workflow_id))}
                  >
                    全选
                  </Button>
                  {selectedWorkflowIds.length > 0 && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="h-6 px-2 text-2xs"
                      onClick={() => setSelectedWorkflowIds([])}
                    >
                      清空
                    </Button>
                  )}
                </div>
              )}
            </div>

            {workflowsQuery.isPending && !workflowsQuery.data ? (
              <div className="space-y-1.5">
                <Skeleton className="h-9 w-full" />
                <Skeleton className="h-9 w-full" />
              </div>
            ) : savedWorkflows.length === 0 ? (
              <p className="rounded-lg bg-inset/60 px-3 py-2.5 text-2xs text-faint">
                当前尚无已保存修订的活跃交易工作流，请先在「工作流」工作区创建并保存。
              </p>
            ) : (
              <div className="max-h-48 divide-y divide-border-soft overflow-y-auto rounded-lg border border-border-soft bg-inset/35">
                {savedWorkflows.map((wf) => {
                  const checked = selectedWorkflowIds.includes(wf.workflow_id);
                  const previewItem = preview?.workflows.find((p) => p.workflow_id === wf.workflow_id);
                  return (
                    <label
                      key={wf.workflow_id}
                      className="flex cursor-pointer items-center justify-between gap-3 px-3 py-2 transition-colors hover:bg-accent/45"
                    >
                      <span className="flex min-w-0 items-center gap-2.5">
                        <Checkbox
                          aria-label={`选择工作流 ${wf.name}`}
                          checked={checked}
                          onCheckedChange={(next) => toggleWorkflow(wf.workflow_id, Boolean(next))}
                        />
                        <span className="truncate font-medium text-foreground">{wf.name}</span>
                        {wf.has_draft && <Badge tone="draft">含未发布草稿（回测取已保存修订）</Badge>}
                      </span>
                      <span className="flex shrink-0 items-center gap-1.5 font-mono text-2xs text-faint tabular-nums">
                        {previewItem && (
                          <span>
                            触发 {previewItem.trigger_count}（自动 {previewItem.auto_trigger_count}）·
                          </span>
                        )}
                        <span>{shortId(wf.revision_id, "r-")}</span>
                      </span>
                    </label>
                  );
                })}
              </div>
            )}
          </section>

          <section className="space-y-2.5 px-5 py-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-2xs font-semibold text-foreground">回测日期区间与对比基准</span>
              <div className="flex flex-wrap items-center gap-1">
                {DATE_PRESETS.map((preset) => (
                  <Button
                    key={preset.key}
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-6 px-2 text-[11px]"
                    onClick={() => applyDatePreset(preset.key)}
                  >
                    {preset.label}
                  </Button>
                ))}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">起始日期</span>
                <Input
                  type="date"
                  aria-label="回测起始日期"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                  className="font-mono tabular-nums"
                />
              </div>
              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">结束日期</span>
                <Input
                  type="date"
                  aria-label="回测结束日期"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  className="font-mono tabular-nums"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 pt-1 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">对比基准（默认沪深 300）</span>
                <Select
                  items={benchmarkSelectItems}
                  value={benchmarkChoice}
                  onValueChange={(next) => {
                    if (next) setBenchmarkChoice(next);
                  }}
                >
                  <SelectTrigger aria-label="对比基准选择">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {benchmarkIndexOptions.map((opt) => (
                      <SelectItem key={opt.value} value={opt.value}>
                        {opt.label}
                      </SelectItem>
                    ))}
                    <SelectItem value={CUSTOM_ETF_OPTION}>自定义场内 ETF…</SelectItem>
                  </SelectContent>
                </Select>
              </div>

              {benchmarkChoice === CUSTOM_ETF_OPTION && (
                <div className="flex flex-col gap-1">
                  <span className="text-[11px] text-faint">在围场内 ETF 代码</span>
                  <Input
                    aria-label="自定义对比基准 ETF 代码"
                    value={customEtfCode}
                    onChange={(e) => setCustomEtfCode(e.target.value)}
                    placeholder="如 510300 或 SZ159915"
                    className="font-mono tabular-nums"
                  />
                </div>
              )}
            </div>
          </section>

          <section className="space-y-2.5 px-5 py-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-2xs font-semibold text-foreground">
                关联回测单元配置（{preview?.units.length ?? 0}）
              </span>
              <span className="text-[11px] text-faint">空仓起步 · 独立本金与费率核算</span>
            </div>

            {selectedWorkflowIds.length === 0 ? (
              <p className="rounded-lg bg-inset/60 px-3 py-2 text-2xs text-faint">
                勾选上方交易工作流后将自动提取并去重全部关联回测单元。
              </p>
            ) : previewQuery.isPending && !preview ? (
              <Skeleton className="h-20 w-full rounded-lg" />
            ) : previewQuery.error ? (
              <ErrorBanner error={previewQuery.error} />
            ) : (preview?.units.length ?? 0) === 0 ? (
              <p className="rounded-lg bg-inset/60 px-3 py-2 text-2xs text-faint">
                所选工作流未引用任何交易单元。
              </p>
            ) : (
              <div className="space-y-2.5">
                {preview!.units.map((unit) => {
                  const draft = getUnitDraft(unit);
                  return (
                    <div
                      key={unit.unit_id}
                      className="space-y-2.5 rounded-lg border border-border-soft bg-inset/40 p-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-1.5">
                          <span className="truncate font-semibold text-foreground">{unit.name}</span>
                          <EnvironmentPill environment={unit.source_environment} />
                        </div>
                        <span className="font-mono text-[11px] text-faint tabular-nums">
                          上限 {unit.max_holdings} 只 · {formatSinglePositionPct(unit.max_single_position_pct)}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-2.5">
                        <span className="w-24 shrink-0 text-[11px] text-muted-foreground">
                          初始资金（元）
                        </span>
                        <Input
                          aria-label={`初始资金 ${unit.name}`}
                          value={draft.initialCapital}
                          onChange={(e) => patchUnitDraft(unit, { initialCapital: e.target.value })}
                          placeholder={`默认 ${yuan(unit.initial_capital)} 元`}
                          className="h-7 max-w-56 flex-1 font-mono tabular-nums"
                        />
                        <div className="ml-auto flex items-center gap-2">
                          <span className="text-[11px] text-muted-foreground">
                            覆写普通股与场内 ETF 费率
                          </span>
                          <Switch
                            size="sm"
                            aria-label={`覆写费率 ${unit.name}`}
                            checked={draft.customFeeEnabled}
                            onCheckedChange={(checked) =>
                              patchUnitDraft(unit, { customFeeEnabled: checked })
                            }
                          />
                        </div>
                      </div>

                      {draft.customFeeEnabled && (
                        <div className="grid grid-cols-1 gap-2 border-t border-border-soft pt-2.5 sm:grid-cols-2">
                          {FEE_FIELDS.map((meta) => (
                            <div key={meta.key} className="flex flex-col gap-1">
                              <span className="truncate text-[11px] text-faint">
                                {meta.compactLabel}
                              </span>
                              <Input
                                aria-label={`${meta.compactLabel} ${unit.name}`}
                                value={draft.feeRule[meta.key]}
                                onChange={(e) =>
                                  patchUnitDraft(unit, {
                                    feeRule: { ...draft.feeRule, [meta.key]: e.target.value },
                                  })
                                }
                                placeholder={meta.example}
                                className="h-7 font-mono text-xs tabular-nums"
                              />
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {(preview?.manual_entries.length ?? 0) > 0 && (
            <section className="space-y-2.5 px-5 py-4">
              <div className="flex items-center justify-between gap-2">
                <span className="text-2xs font-semibold text-foreground">
                  手动触发入口每日模拟时刻
                </span>
                <span className="text-[11px] text-faint">
                  北京时间 HH:MM 或 HH:MM:SS，多个时刻用逗号分隔
                </span>
              </div>
              <div className="space-y-2">
                {preview!.manual_entries.map((entry) => {
                  const key = `${entry.workflow_id}:${entry.entry_id}`;
                  return (
                    <div key={key} className="flex flex-wrap items-center gap-2">
                      <span className="w-44 shrink-0 truncate text-[11px] text-body" title={`${entry.workflow_name} · ${entry.entry_name}`}>
                        {selectedWorkflowIds.length > 1
                          ? `${entry.workflow_name} · ${entry.entry_name}`
                          : entry.entry_name}
                      </span>
                      <Input
                        aria-label={`模拟触发时刻 ${entry.entry_name}`}
                        value={manualTimes[key] ?? ""}
                        onChange={(e) =>
                          setManualTimes((prev) => ({ ...prev, [key]: e.target.value }))
                        }
                        placeholder="如 09:30:00, 14:30:00（留空则不自动触发）"
                        className="h-7 flex-1 font-mono tabular-nums"
                      />
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          <section className="space-y-3 px-5 py-4">
            <span className="block text-2xs font-semibold text-foreground">双模回测撮合参数</span>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">回测撮合模式</span>
                <ToggleGroup
                  value={[matchingMode]}
                  onValueChange={(vals) => {
                    const next = vals[0] as BacktestMatchingMode | undefined;
                    if (next) handleMatchingModeChange(next);
                  }}
                  className="w-full"
                >
                  <ToggleGroupItem value="standard" className="flex-1">
                    标准模式
                  </ToggleGroupItem>
                  <ToggleGroupItem value="fine" className="flex-1">
                    精细模式
                  </ToggleGroupItem>
                </ToggleGroup>
              </div>

              {matchingMode === "fine" && (
                <div className="flex flex-col gap-1">
                  <span className="text-[11px] text-faint">缺失历史分笔处理策略</span>
                  <ToggleGroup
                    value={[fineFallback]}
                    onValueChange={(vals) => {
                      const next = vals[0] as BacktestFineFallback | undefined;
                      if (next) setFineFallback(next);
                    }}
                    className="w-full"
                  >
                    <ToggleGroupItem value="downgrade" className="flex-1">
                      自动降级
                    </ToggleGroupItem>
                    <ToggleGroupItem value="strict" className="flex-1">
                      严格报错
                    </ToggleGroupItem>
                  </ToggleGroup>
                </div>
              )}
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">滑点口径</span>
                <ToggleGroup
                  value={[slippageMode]}
                  onValueChange={(vals) => {
                    const next = vals[0] as BacktestSlippageMode | undefined;
                    if (next) setSlippageMode(next);
                  }}
                  className="w-full"
                >
                  <ToggleGroupItem value="ticks" className="flex-1">
                    跳数
                  </ToggleGroupItem>
                  <ToggleGroupItem value="bps" className="flex-1">
                    基点 (bps)
                  </ToggleGroupItem>
                </ToggleGroup>
              </div>

              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">单边滑点数值</span>
                <Input
                  aria-label="单边滑点数值"
                  value={slippageValue}
                  onChange={(e) => {
                    setSlippageDirty(true);
                    setSlippageValue(e.target.value);
                  }}
                  className="font-mono tabular-nums"
                />
              </div>

              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">成交量参与比例上限 (%)</span>
                <Input
                  aria-label="成交量参与比例上限 (%)"
                  value={volCapPct}
                  onChange={(e) => setVolCapPct(e.target.value)}
                  placeholder="默认 25，留空不限"
                  className="font-mono tabular-nums"
                />
              </div>
            </div>
          </section>

          <section className="space-y-2.5 px-5 py-4">
            <span className="block text-2xs font-semibold text-foreground">
              历史近似与轮次追踪明细保留
            </span>

            {(
              [
                [
                  "book_pricing",
                  "盘口档位定价近似",
                  "无历史五档盘口时按触发时点最新价结合最小报价单位折算档位限价（默认开启）",
                ],
                [
                  "static_facts",
                  "静态板块/行业与 ETF 属性近似",
                  "缺失历史当日静态快照时借用当前行业、板块与场内 ETF T+0 回转属性",
                ],
                [
                  "non_pit_sources",
                  "非时点选股目录近似",
                  "允许使用非历史时点选股目录并按上市日期不晚于回测交易日过滤",
                ],
              ] as const
            ).map(([key, title, desc]) => (
              <div
                key={key}
                className="flex items-start justify-between gap-3 rounded-lg bg-inset/45 px-3 py-2"
              >
                <div className="min-w-0 flex-1">
                  <div className="font-medium text-foreground">{title}</div>
                  <p className="mt-0.5 text-[11px] leading-snug text-faint">{desc}</p>
                </div>
                <Switch
                  size="sm"
                  aria-label={title}
                  checked={approximations[key]}
                  onCheckedChange={(checked) =>
                    setApproximations((prev) => ({ ...prev, [key]: checked }))
                  }
                />
              </div>
            ))}

            <div className="flex items-start justify-between gap-3 rounded-lg bg-inset/45 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="font-medium text-foreground">保留全量轮次节点追踪明细</div>
                <p className="mt-0.5 text-[11px] leading-snug text-faint">
                  默认永久保存所有产生计划、委托或撤单动作轮次的决策依据；开启后额外落盘无交易动作轮次的逐股中间节点明细。
                </p>
              </div>
              <Switch
                size="sm"
                aria-label="保留全量轮次节点追踪明细"
                checked={retainAllNodeTraces}
                onCheckedChange={setRetainAllNodeTraces}
              />
            </div>
          </section>
        </SheetBody>

        <div className="flex flex-none items-center justify-between gap-3 border-t border-border-soft bg-inset/40 px-5 py-3">
          <span className="text-[11px] text-faint">
            后台异步推进 · 支持随时协作取消
          </span>
          <div className="flex items-center gap-2">
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button
              type="button"
              variant="primary"
              disabled={!canSubmit}
              pending={createAction.pending}
              pendingText="启动中…"
              onClick={() => void handleSubmit()}
            >
              {!createAction.pending && <Play className="size-3.5" />}
              启动回测
            </Button>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}
