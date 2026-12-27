import { History, Play, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import type {
  BacktestApproximations,
  BacktestFineFallback,
  BacktestMatchingMode,
  BacktestSlippageMode,
  BacktestUnitOverride,
  CanvasReplayRequest,
  FeeRule,
  Unit,
} from "@/api/resources";
import { EnvironmentPill } from "@/components/environment-pill";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { yuan } from "@/lib/format";
import type { ConditionGroup, ConditionNode, DraftNode, Graph, ValueSpec } from "@/lib/graph";
import { FEE_FIELDS } from "@/pages/units/shared";

import { Field, Segmented } from "./inspector-primitives";

const DEFAULT_FEE_RULE: FeeRule = {
  commission_rate: "0.00025",
  minimum_commission: "5",
  transfer_fee_rate: "0.00001",
  stamp_tax_rate: "0.0005",
  etf_commission_rate: "0.00025",
  etf_minimum_commission: "5",
};

function collectValueSpecUnitIds(spec: ValueSpec | null | undefined, out: Set<string>): void {
  if (!spec) return;
  if (spec.kind === "field") {
    if (spec.unit_scope === "fixed" && spec.unit_id && spec.unit_id.trim()) {
      out.add(spec.unit_id.trim());
    }
    collectValueSpecUnitIds(spec.fallback, out);
    return;
  }
  if (spec.kind === "expression") {
    collectValueSpecUnitIds(spec.fallback, out);
    return;
  }
  if (spec.kind === "formula") {
    for (const param of Object.values(spec.use.parameters ?? {})) {
      collectValueSpecUnitIds(param, out);
    }
    collectValueSpecUnitIds(spec.fallback, out);
    return;
  }
  if (spec.kind === "set_stat") {
    collectValueSpecUnitIds(spec.target, out);
    if (spec.condition) {
      collectConditionUnitIds(spec.condition, out);
    }
    collectValueSpecUnitIds(spec.fallback, out);
  }
}

function collectConditionUnitIds(node: ConditionNode | ConditionGroup, out: Set<string>): void {
  if (node.kind === "group") {
    for (const item of node.items) {
      collectConditionUnitIds(item, out);
    }
    return;
  }
  collectValueSpecUnitIds(node.left, out);
  collectValueSpecUnitIds(node.comparison.threshold, out);
  collectValueSpecUnitIds(node.comparison.upper, out);
}

export function extractReferencedUnitIds(graph: Graph): string[] {
  const out = new Set<string>();
  const addIds = (ids: readonly string[] | undefined) => {
    for (const uid of ids ?? []) {
      if (uid && uid.trim()) out.add(uid.trim());
    }
  };
  for (const node of graph.nodes) {
    const cfg = node.config;
    if (cfg.kind === "trigger") {
      if (cfg.schedule.mode === "order_event") {
        addIds(cfg.schedule.unit_ids);
      }
    } else if (cfg.kind === "positions" || cfg.kind === "open_orders") {
      addIds(cfg.unit_ids);
    } else if (cfg.kind === "cancel") {
      if (cfg.unit_scope === "fixed") addIds(cfg.unit_ids);
    } else if (cfg.kind === "trade") {
      if (cfg.unit_scope === "fixed") addIds(cfg.unit_ids);
      collectValueSpecUnitIds(cfg.rule.pricing.value, out);
      collectValueSpecUnitIds(cfg.sizing.value, out);
      collectValueSpecUnitIds(cfg.sizing.min_delta, out);
    } else if (cfg.kind === "route") {
      addIds(cfg.unit_ids);
      for (const rule of cfg.rules) {
        collectConditionUnitIds(rule.condition, out);
      }
    } else if (cfg.kind === "compute") {
      for (const item of cfg.fields) {
        if (item.kind === "field") {
          collectValueSpecUnitIds(item.value, out);
        } else {
          for (const param of Object.values(item.use.parameters ?? {})) {
            collectValueSpecUnitIds(param, out);
          }
          collectValueSpecUnitIds(item.fallback, out);
        }
      }
    } else if (cfg.kind === "sort") {
      for (const term of cfg.terms) {
        collectValueSpecUnitIds(term.value, out);
      }
    }
  }
  return [...out];
}

export function extractEnabledManualEntries(graph: Graph): DraftNode[] {
  return graph.nodes.filter(
    (n) => n.enabled && n.config.kind === "trigger" && n.config.schedule.mode === "manual",
  );
}

function entryDisplayName(node: DraftNode): string {
  if (node.name && node.name.trim()) return node.name.trim();
  if (node.config.kind === "trigger" && node.config.name.trim()) return node.config.name.trim();
  return node.node_id;
}

function formatYmd(d: Date): string {
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function currentBeijingUtcDate(): Date {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const y = Number(parts.find((p) => p.type === "year")?.value ?? "2026");
  const m = Number(parts.find((p) => p.type === "month")?.value ?? "1");
  const d = Number(parts.find((p) => p.type === "day")?.value ?? "1");
  return new Date(Date.UTC(y, m - 1, d));
}

function rollBackToWeekday(dateUtc: Date): Date {
  const cur = new Date(dateUtc.getTime());
  while (cur.getUTCDay() === 0 || cur.getUTCDay() === 6) {
    cur.setUTCDate(cur.getUTCDate() - 1);
  }
  return cur;
}

export function computePresetDateRange(preset: "5d" | "10d" | "1m", refUtc?: Date): {
  startDate: string;
  endDate: string;
} {
  const base = refUtc ? new Date(refUtc.getTime()) : currentBeijingUtcDate();
  base.setUTCDate(base.getUTCDate() - 1);
  const end = rollBackToWeekday(base);
  const start = new Date(end.getTime());

  if (preset === "1m") {
    start.setUTCMonth(start.getUTCMonth() - 1);
    const aligned = rollBackToWeekday(start);
    return { startDate: formatYmd(aligned), endDate: formatYmd(end) };
  }

  let remainingWeekdays = preset === "5d" ? 4 : 9;
  while (remainingWeekdays > 0) {
    start.setUTCDate(start.getUTCDate() - 1);
    const dow = start.getUTCDay();
    if (dow !== 0 && dow !== 6) {
      remainingWeekdays -= 1;
    }
  }
  return { startDate: formatYmd(start), endDate: formatYmd(end) };
}

export function normalizeManualTimes(raw: string): string[] {
  const tokens = raw
    .split(/[,，;\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  const normalized: string[] = [];
  for (const tok of tokens) {
    const clean = /^\d{2}:\d{2}$/.test(tok) ? `${tok}:00` : tok;
    if (!normalized.includes(clean)) {
      normalized.push(clean);
    }
  }
  return normalized;
}

function percentToRatioString(rawPct: string): string | null {
  const trimmed = rawPct.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return trimmed;
  const ratio = Number((parsed / 100).toFixed(6));
  return String(ratio);
}

interface UnitOverrideDraft {
  initialCapital: string;
  customFeeEnabled: boolean;
  feeRule: FeeRule;
}

export interface ReplayControlProps {
  workflowId: string;
  revisionId: string;
  draftGraph: Graph;
  savedGraph: Graph;
  hasUnsavedChanges: boolean;
  units: readonly Unit[];
  accountFeeRule?: FeeRule | null;
  sessionId: string | null;
  pending: boolean;
  clearing: boolean;
  errorMessage?: string | null;
  onStartReplay: (body: CanvasReplayRequest) => Promise<boolean>;
  onClearReplay: () => void;
}

export function ReplayControl({
  revisionId,
  draftGraph,
  savedGraph,
  hasUnsavedChanges,
  units,
  accountFeeRule,
  sessionId,
  pending,
  clearing,
  errorMessage,
  onStartReplay,
  onClearReplay,
}: ReplayControlProps) {
  const [open, setOpen] = useState(false);
  const [sourceKind, setSourceKind] = useState<"draft" | "revision">(
    hasUnsavedChanges ? "draft" : "revision",
  );
  const [userPickedSource, setUserPickedSource] = useState(false);

  useEffect(() => {
    if (!userPickedSource) {
      setSourceKind(hasUnsavedChanges ? "draft" : "revision");
    }
  }, [hasUnsavedChanges, userPickedSource]);

  const initialDates = useMemo(() => computePresetDateRange("5d"), []);
  const [startDate, setStartDate] = useState(initialDates.startDate);
  const [endDate, setEndDate] = useState(initialDates.endDate);

  const [unitDrafts, setUnitDrafts] = useState<Record<string, UnitOverrideDraft>>({});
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

  const targetGraph = sourceKind === "draft" ? draftGraph : savedGraph;
  const referencedUnitIds = useMemo(() => extractReferencedUnitIds(targetGraph), [targetGraph]);
  const manualEntries = useMemo(() => extractEnabledManualEntries(targetGraph), [targetGraph]);
  const unitById = useMemo(() => new Map(units.map((u) => [u.unit_id, u])), [units]);

  const getUnitDraft = (uid: string): UnitOverrideDraft => {
    const existing = unitDrafts[uid];
    if (existing) return existing;
    const u = unitById.get(uid);
    const baseFee = u?.fee_rule ?? accountFeeRule ?? DEFAULT_FEE_RULE;
    return {
      initialCapital: "",
      customFeeEnabled: false,
      feeRule: { ...baseFee },
    };
  };

  const patchUnitDraft = (uid: string, patch: Partial<UnitOverrideDraft>) => {
    setUnitDrafts((prev) => {
      const base = prev[uid] ?? getUnitDraft(uid);
      return { ...prev, [uid]: { ...base, ...patch } };
    });
  };

  const handleMatchingModeChange = (next: BacktestMatchingMode) => {
    setMatchingMode(next);
    if (!slippageDirty) {
      setSlippageValue(next === "fine" ? "0" : "1");
    }
  };

  const applyPreset = (preset: "5d" | "10d" | "1m") => {
    const range = computePresetDateRange(preset);
    setStartDate(range.startDate);
    setEndDate(range.endDate);
  };

  const handleStart = async () => {
    const unit_overrides: Record<string, BacktestUnitOverride> = {};
    for (const uid of referencedUnitIds) {
      const d = unitDrafts[uid];
      if (!d) continue;
      const cap = d.initialCapital.trim();
      const fee = d.customFeeEnabled ? d.feeRule : null;
      if (cap || fee) {
        unit_overrides[uid] = {
          ...(cap ? { initial_capital: cap } : {}),
          ...(fee ? { fee_rule: fee } : {}),
        };
      }
    }

    const manual_schedules: Record<string, string[]> = {};
    for (const entry of manualEntries) {
      const raw = manualTimes[entry.node_id] ?? "";
      const times = normalizeManualTimes(raw);
      if (times.length > 0) {
        manual_schedules[entry.node_id] = times;
      }
    }

    const requestBody: CanvasReplayRequest = {
      source_kind: sourceKind,
      graph: sourceKind === "draft" ? draftGraph : null,
      revision_id: revisionId,
      session_id: sessionId,
      start_date: startDate,
      end_date: endDate,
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
    };

    const ok = await onStartReplay(requestBody);
    if (ok) {
      setOpen(false);
    }
  };

  const hasActiveSession = Boolean(sessionId);

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tip content="按历史交易日区间回放当前工作流草稿或正式修订，逐轮核查节点流向与交易依据">
        <PopoverTrigger
          render={
            <Button size="sm" variant="secondary" className="relative gap-1.5">
              {hasActiveSession ? (
                <i
                  aria-hidden
                  className="size-2 flex-none rounded-full border-[1.75px] border-sim"
                />
              ) : (
                <History className="size-3.5" />
              )}
              画布回放
            </Button>
          }
        />
      </Tip>

      <PopoverContent align="end" className="flex max-h-[min(82dvh,680px)] w-[420px] flex-col overflow-hidden p-0">
        <div className="flex flex-none items-center justify-between gap-2 border-b border-border-soft bg-inset/50 px-3.5 py-2.5">
          <div className="flex items-center gap-1.5">
            <i aria-hidden className="size-2 flex-none rounded-full border-[1.75px] border-sim" />
            <span className="text-xs font-semibold text-foreground">画布回放配置</span>
          </div>
          <div className="flex items-center gap-1">
            {hasActiveSession && <Badge tone="ok">回放会话中</Badge>}
            <Badge tone={sourceKind === "draft" ? "draft" : "mute"}>
              {sourceKind === "draft" ? "基于草稿" : "基于已保存修订"}
            </Badge>
          </div>
        </div>

        <div className="flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto px-3.5 py-3 text-xs">
          {errorMessage && (
            <Banner tone="fail" variant="inline" role="alert">
              {errorMessage}
            </Banner>
          )}

          <Field label="回放目标">
            <Segmented<"draft" | "revision">
              label="回放目标"
              value={sourceKind}
              options={[
                ["draft", "当前工作流草稿"],
                ["revision", "已保存修订"],
              ]}
              onChange={(next) => {
                setUserPickedSource(true);
                setSourceKind(next);
              }}
            />
          </Field>

          <div className="flex flex-col gap-1.5 border-t border-border-soft pt-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-2xs font-medium text-muted-foreground">回放日期区间</span>
              <div className="flex items-center gap-1">
                {(
                  [
                    ["5d", "近 5 个交易日"],
                    ["10d", "近 10 个交易日"],
                    ["1m", "近 1 个月"],
                  ] as const
                ).map(([key, label]) => (
                  <Button
                    key={key}
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-5 px-1.5 text-[10.5px]"
                    onClick={() => applyPreset(key)}
                  >
                    {label}
                  </Button>
                ))}
              </div>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">起始日期</span>
                <Input
                  type="date"
                  aria-label="回放开始日期"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                  className="h-7 font-mono text-xs tabular-nums"
                />
              </div>
              <div className="flex flex-col gap-1">
                <span className="text-[11px] text-faint">结束日期</span>
                <Input
                  type="date"
                  aria-label="回放结束日期"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  className="h-7 font-mono text-xs tabular-nums"
                />
              </div>
            </div>
          </div>

          <div className="flex flex-col gap-2 border-t border-border-soft pt-3">
            <div className="flex items-center justify-between">
              <span className="text-2xs font-medium text-muted-foreground">
                回测单元映射（{referencedUnitIds.length}）
              </span>
              <span className="text-[11px] text-faint">空仓起步 · 隔离核算</span>
            </div>
            {referencedUnitIds.length === 0 ? (
              <p className="rounded-lg bg-inset/60 px-2.5 py-2 text-2xs text-faint">
                当前图未引用交易单元（仅含选股/筛选节点的草稿仍可回放节点流向，含交易/撤单节点需绑定单元）。
              </p>
            ) : (
              <div className="flex flex-col gap-2">
                {referencedUnitIds.map((uid) => {
                  const unit = unitById.get(uid);
                  const unitName = unit?.config.name ?? uid;
                  const draft = getUnitDraft(uid);
                  const defaultCapHint =
                    unit?.environment === "simulated" && unit.cash
                      ? `默认本金（当前周期 ${yuan(unit.cash)} 元）`
                      : "留空采用默认起始资金";
                  return (
                    <div
                      key={uid}
                      className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/45 p-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-1.5">
                          <span className="truncate font-medium text-foreground">{unitName}</span>
                          {unit && <EnvironmentPill environment={unit.environment} />}
                        </div>
                        <span className="shrink-0 font-mono text-[10.5px] text-faint tabular-nums">
                          上限 {unit?.config.max_holdings ?? "—"} 只
                        </span>
                      </div>

                      <div className="flex items-center gap-2">
                        <span className="w-20 shrink-0 text-[11px] text-muted-foreground">初始资金(元)</span>
                        <Input
                          aria-label={`初始资金 ${unitName}`}
                          value={draft.initialCapital}
                          onChange={(e) => patchUnitDraft(uid, { initialCapital: e.target.value })}
                          placeholder={defaultCapHint}
                          className="h-7 flex-1 font-mono text-xs tabular-nums"
                        />
                      </div>

                      <div className="flex items-center justify-between gap-2 pt-0.5">
                        <span className="text-[11px] text-muted-foreground">
                          覆写普通股与场内 ETF 费率
                        </span>
                        <Switch
                          size="sm"
                          aria-label={`自定义费率 ${unitName}`}
                          checked={draft.customFeeEnabled}
                          onCheckedChange={(checked) =>
                            patchUnitDraft(uid, { customFeeEnabled: checked })
                          }
                        />
                      </div>

                      {draft.customFeeEnabled && (
                        <div className="grid grid-cols-2 gap-2 border-t border-border-soft pt-2">
                          {FEE_FIELDS.map((meta) => (
                            <div key={meta.key} className="flex flex-col gap-1">
                              <span className="truncate text-[10.5px] text-faint">
                                {meta.compactLabel}
                              </span>
                              <Input
                                aria-label={`${meta.compactLabel} ${unitName}`}
                                value={draft.feeRule[meta.key]}
                                onChange={(e) =>
                                  patchUnitDraft(uid, {
                                    feeRule: { ...draft.feeRule, [meta.key]: e.target.value },
                                  })
                                }
                                placeholder={meta.example}
                                className="h-6.5 font-mono text-[11px] tabular-nums"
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
          </div>

          {manualEntries.length > 0 && (
            <div className="flex flex-col gap-2 border-t border-border-soft pt-3">
              <div className="flex items-center justify-between">
                <span className="text-2xs font-medium text-muted-foreground">
                  手动触发入口每日模拟时刻
                </span>
                <span className="text-[11px] text-faint">留空则不自动触发</span>
              </div>
              {manualEntries.map((entry) => {
                const name = entryDisplayName(entry);
                return (
                  <div key={entry.node_id} className="flex items-center gap-2">
                    <span className="w-28 shrink-0 truncate text-[11px] text-body" title={name}>
                      {name}
                    </span>
                    <Input
                      aria-label={`模拟触发时刻 ${name}`}
                      value={manualTimes[entry.node_id] ?? ""}
                      onChange={(e) =>
                        setManualTimes((prev) => ({ ...prev, [entry.node_id]: e.target.value }))
                      }
                      placeholder="如 09:30, 14:30:00"
                      className="h-7 flex-1 font-mono text-xs tabular-nums"
                    />
                  </div>
                );
              })}
            </div>
          )}

          <div className="flex flex-col gap-2.5 border-t border-border-soft pt-3">
            <Field label="回测撮合模式">
              <Segmented<BacktestMatchingMode>
                label="回测撮合模式"
                value={matchingMode}
                options={[
                  ["standard", "标准模式"],
                  ["fine", "精细模式"],
                ]}
                onChange={handleMatchingModeChange}
              />
            </Field>

            {matchingMode === "fine" && (
              <Field label="历史分笔缺失处理策略">
                <Segmented<BacktestFineFallback>
                  label="历史分笔缺失处理策略"
                  value={fineFallback}
                  options={[
                    ["downgrade", "自动降级"],
                    ["strict", "严格报错"],
                  ]}
                  onChange={setFineFallback}
                />
              </Field>
            )}

            <div className="grid grid-cols-2 gap-2">
              <Field label="滑点口径">
                <Segmented<BacktestSlippageMode>
                  label="滑点口径"
                  value={slippageMode}
                  options={[
                    ["ticks", "跳数"],
                    ["bps", "基点 (bps)"],
                  ]}
                  onChange={setSlippageMode}
                />
              </Field>
              <Field label="单边滑点数值">
                <Input
                  aria-label="单边滑点数值"
                  value={slippageValue}
                  onChange={(e) => {
                    setSlippageDirty(true);
                    setSlippageValue(e.target.value);
                  }}
                  className="h-8 font-mono text-xs tabular-nums"
                />
              </Field>
            </div>

            <Field
              label="成交量参与比例上限 (%)"
              aside={volCapPct.trim() ? `${volCapPct.trim()}%` : "不限"}
            >
              <Input
                aria-label="成交量参与比例上限 (%)"
                value={volCapPct}
                onChange={(e) => setVolCapPct(e.target.value)}
                placeholder="默认 25，留空表示不限"
                className="h-7 font-mono text-xs tabular-nums"
              />
            </Field>
          </div>

          <div className="flex flex-col gap-2 border-t border-border-soft pt-3">
            <span className="text-2xs font-medium text-muted-foreground">历史近似开关</span>
            {(
              [
                [
                  "book_pricing",
                  "盘口档位定价近似",
                  "无历史五档盘口时按最新价结合最小报价单位折算档位限价（默认开启）",
                ],
                [
                  "static_facts",
                  "静态板块/行业与 ETF 属性近似",
                  "缺失历史当日静态快照时借用当前行业、板块与 ETF T+0 属性",
                ],
                [
                  "non_pit_sources",
                  "非时点选股目录近似",
                  "允许使用非历史时点选股目录并按上市日期 ≤ 交易日过滤",
                ],
              ] as const
            ).map(([key, title, desc]) => (
              <div
                key={key}
                className="flex items-start justify-between gap-3 rounded-lg bg-inset/45 px-2.5 py-2"
              >
                <div className="min-w-0 flex-1">
                  <div className="text-xs font-medium text-foreground">{title}</div>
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
          </div>
        </div>

        <div className="flex flex-none items-center justify-between gap-2 border-t border-border-soft bg-inset/40 px-3.5 py-2.5">
          {hasActiveSession ? (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              pending={clearing}
              pendingText="清除中…"
              onClick={() => {
                onClearReplay();
                setOpen(false);
              }}
              className="text-muted-foreground hover:text-fail-fg"
            >
              {!clearing && <Trash2 className="size-3.5" />}
              清除会话
            </Button>
          ) : (
            <span className="text-[11px] text-faint">不影响实盘与实时模拟账本</span>
          )}
          <Button
            type="button"
            size="sm"
            variant="primary"
            pending={pending}
            pendingText="回放中…"
            onClick={() => void handleStart()}
          >
            {!pending && <Play className="size-3.5" />}
            开始回放
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
