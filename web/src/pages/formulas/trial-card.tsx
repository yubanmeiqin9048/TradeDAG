import { Check, FlaskConical, Play } from "lucide-react";
import { useEffect, useImperativeHandle, useMemo, useState, type Ref } from "react";

import {
  api,
  type BatchTrialResponse,
  type Definition,
  type FormulaInputRequirement,
  type InputSpec,
  type Preset,
} from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label as FormLabel } from "@/components/ui/label";
import { NumberInput } from "@/components/ui/number-input";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { useFieldCatalog } from "@/lib/field-catalog";
import { constantOperand, defaultInputs, isMarketReferenceCode, marketForCode } from "@/lib/graph";
import {
  getReferenceIndices,
  INPUT_ADJUSTMENT_LABEL,
  INPUT_PERIOD_LABEL,
  PROBLEM_CODE_LABEL,
  TRIAL_STATUS_LABEL,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

import { Field, FormulaErrorBanner, resolveDefinitionInputRequirement } from "./presets-and-refs";

export interface TrialCardHandle {
  runTrialIfValid: () => void;
}

type TrialMode = "security" | "holding" | "collection";

function parseSecurityList(raw: string): Array<{ market: "SH" | "SZ"; code: string }> {
  const out: Array<{ market: "SH" | "SZ"; code: string }> = [];
  const seen = new Set<string>();
  for (const part of raw.split(/[\s,，;；]+/)) {
    const clean = part.trim().toUpperCase();
    if (!clean) continue;
    const prefixed = clean.match(/^(SH|SZ)[.\-_:]?(\d{6})$/);
    if (prefixed) {
      const m = prefixed[1] as "SH" | "SZ";
      const c = prefixed[2]!;
      const k = `${m}.${c}`;
      if (!seen.has(k)) {
        seen.add(k);
        out.push({ market: m, code: c });
      }
      continue;
    }
    if (/^\d{6}$/.test(clean)) {
      const m = marketForCode(clean) ?? (isMarketReferenceCode("SZ", clean) ? "SZ" : "SH");
      const k = `${m}.${clean}`;
      if (!seen.has(k)) {
        seen.add(k);
        out.push({ market: m, code: clean });
      }
    }
  }
  return out;
}

export function TrialCard({
  def,
  liveInputRequirement,
  outputIssue,
  presets,
  presetsRef,
  presetFill,
  trialRef,
}: {
  def: Definition;
  liveInputRequirement?: FormulaInputRequirement;
  outputIssue: string | null;
  presets: Preset[];
  presetsRef?: Ref<HTMLDivElement>;
  presetFill?: { seq: number; values: Record<string, number> };
  trialRef?: Ref<TrialCardHandle>;
}) {
  useFieldCatalog();
  const referenceIndices = getReferenceIndices();
  const [trialMode, setTrialMode] = useState<TrialMode>("security");
  const [selectedOutputs, setSelectedOutputs] = useState<string[]>(() => def.outputs.map((o) => o.name));
  const [market, setMarket] = useState<"SH" | "SZ">("SH");
  const [code, setCode] = useState("");
  const [unitId, setUnitId] = useState("");
  const [collectionText, setCollectionText] = useState("SH.600519, SZ.000001, SH.000300");
  const [inputs, setInputs] = useState<InputSpec>(() => defaultInputs());
  const [params, setParams] = useState<Record<string, number>>({});
  const [batchResult, setBatchResult] = useState<BatchTrialResponse | null>(null);
  const batchTrial = useAction(api.trialFormulaBatch);

  useEffect(() => {
    if (presetFill) setParams(presetFill.values);
  }, [presetFill]);

  const allOutputNames = def.outputs.map((o) => o.name).filter((n) => n.trim() !== "");
  const activeOutputs = useMemo(() => {
    const validSet = new Set(allOutputNames);
    const kept = selectedOutputs.filter((n) => validSet.has(n));
    return kept.length > 0 ? kept : allOutputNames;
  }, [allOutputNames, selectedOutputs]);

  const inputReq = useMemo(
    () =>
      liveInputRequirement ??
      resolveDefinitionInputRequirement(def, def.outputs.length > 0 ? activeOutputs : undefined),
    [def, activeOutputs, liveInputRequirement],
  );
  const effectiveInputs: InputSpec =
    inputReq.mode === "none"
      ? defaultInputs()
      : inputReq.mode === "closed_day"
        ? {
            ...inputs,
            period: "day",
            adjustment: inputReq.uses_history ? inputs.adjustment : "none",
            include_in_progress: false,
          }
        : inputs;

  const hasCustomParams = Object.keys(params).length > 0;
  const parsedCollection = useMemo(() => parseSecurityList(collectionText), [collectionText]);
  const invalidCollectionItem = useMemo(
    () => parsedCollection.find((item) => !isMarketReferenceCode(item.market, item.code)),
    [parsedCollection],
  );
  const trialDisabledReason =
    trialMode === "collection"
      ? parsedCollection.length === 0
        ? "输入至少一只沪深普通 A 股、场内 ETF 或参考指数代码（如 SH.600519, SH.510300, SH.000300）后试算"
        : invalidCollectionItem
          ? `证券「${invalidCollectionItem.market}.${invalidCollectionItem.code}」不是受支持的沪深普通 A 股、场内 ETF 或参考指数`
          : outputIssue ?? (inputReq.mode !== "none" && effectiveInputs.window < 1 ? "窗口根数需不少于 1" : null)
      : trialMode === "holding"
        ? !unitId.trim() || !/^\d{6}$/.test(code)
          ? "填写交易单元标识与 6 位沪深普通 A 股或场内 ETF 代码后试算"
          : marketForCode(code) !== market
            ? "请输入受支持的 6 位沪深普通 A 股或场内 ETF 代码"
            : outputIssue ?? (inputReq.mode !== "none" && effectiveInputs.window < 1 ? "窗口根数需不少于 1" : null)
        : !/^\d{6}$/.test(code)
          ? "填写 6 位证券代码后试算（Ctrl+Enter）"
          : !isMarketReferenceCode(market, code)
            ? "请输入受支持的 6 位沪深普通 A 股、场内 ETF 或参考指数代码"
            : outputIssue ?? (inputReq.mode !== "none" && effectiveInputs.window < 1 ? "窗口根数需不少于 1" : null);
  const valid = trialDisabledReason === null;

  const executeTrial = async () => {
    if (!valid || batchTrial.pending) return;
    const parameters = Object.fromEntries(
      def.parameters.map((p) => [p.name, constantOperand(params[p.name] ?? p.default)]),
    );
    const usePayload = { formula_id: def.formula_id, outputs: activeOutputs, parameters, inputs: effectiveInputs };
    const r = await batchTrial.run({
      mode: trialMode,
      security: trialMode === "security" ? { market, code } : null,
      position: trialMode === "holding" ? { unit_id: unitId.trim(), security: { market, code } } : null,
      securities: trialMode === "collection" ? parsedCollection : [],
      positions: [],
      definition: def,
      use: usePayload,
    });
    if (r) setBatchResult(r);
  };

  useImperativeHandle(trialRef, () => ({
    runTrialIfValid: () => {
      void executeTrial();
    },
  }));

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={
          <span className="inline-flex items-center gap-1.5">
            <FlaskConical aria-hidden className="size-3.5 text-muted-foreground" />
            试算
          </span>
        }
        hint="用当前编辑内容（未保存也可）对证券或持仓试算，支持 Ctrl+Enter 快捷触发"
      />
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void executeTrial();
        }}
      >
        <div className="flex flex-col gap-3.5 px-3.5 py-3.5 sm:px-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex items-center gap-1 rounded-md border border-border-soft bg-inset/60 p-0.5">
              {(
                [
                  ["security", "单股 / 指数"],
                  ["holding", "单份持仓"],
                  ["collection", "批量集合"],
                ] as const
              ).map(([m, label]) => (
                <button
                  key={m}
                  type="button"
                  aria-pressed={trialMode === m}
                  onClick={() => setTrialMode(m)}
                  className={cn(
                    "cursor-pointer rounded px-2.5 py-1 text-2xs transition-colors",
                    trialMode === m
                      ? "bg-card font-medium text-foreground shadow-xs"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {label}
                </button>
              ))}
            </div>
            {trialMode === "security" && (
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-2xs text-faint">参考指数：</span>
                {referenceIndices.map((idx) => (
                  <button
                    key={`${idx.market}.${idx.code}`}
                    type="button"
                    onClick={() => {
                      setMarket(idx.market);
                      setCode(idx.code);
                    }}
                    className="cursor-pointer rounded border border-border-soft bg-inset px-1.5 py-0.5 text-2xs text-muted-foreground hover:text-foreground"
                  >
                    {idx.label.split("（")[0]}
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-end gap-x-3 gap-y-2.5">
            {trialMode === "collection" ? (
              <div className="w-full min-w-0 flex-1 sm:min-w-[260px]">
                <Field label="证券集合（逗号或空格分隔）">
                  <Input
                    aria-label="批量试算证券列表"
                    className="font-mono"
                    placeholder="SH.600519, SH.510300, SZ.159915, SH.000300"
                    value={collectionText}
                    onChange={(e) => setCollectionText(e.target.value)}
                  />
                </Field>
              </div>
            ) : (
              <>
                {trialMode === "holding" && (
                  <Field label="交易单元">
                    <Input
                      aria-label="试算交易单元"
                      className="w-36 font-mono"
                      placeholder="unit-1"
                      value={unitId}
                      onChange={(e) => setUnitId(e.target.value)}
                    />
                  </Field>
                )}
                <Field label="证券">
                  <span className="flex w-44">
                    <Select value={market} onValueChange={(next) => setMarket(next as "SH" | "SZ")}>
                      <SelectTrigger aria-label="交易所" className="w-[62px] flex-none rounded-r-none border-r-0 px-2">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectGroup>
                          <SelectItem value="SH">SH</SelectItem>
                          <SelectItem value="SZ">SZ</SelectItem>
                        </SelectGroup>
                      </SelectContent>
                    </Select>
                    <Input
                      aria-label="试算证券代码"
                      className="min-w-0 flex-1 rounded-l-none font-mono"
                      placeholder="600519 / 510300"
                      value={code}
                      onChange={(e) => {
                        const next = e.target.value.trim();
                        setCode(next);
                        if (/^\d{6}$/.test(next)) {
                          const currentValid =
                            trialMode === "holding"
                              ? marketForCode(next) === market
                              : isMarketReferenceCode(market, next);
                          if (!currentValid) {
                            const inferred =
                              marketForCode(next) ??
                              (trialMode !== "holding"
                                ? isMarketReferenceCode("SZ", next)
                                  ? "SZ"
                                  : isMarketReferenceCode("SH", next)
                                    ? "SH"
                                    : undefined
                                : undefined);
                            if (inferred) setMarket(inferred);
                          }
                        }
                      }}
                    />
                  </span>
                </Field>
              </>
            )}
            {inputReq.mode === "none" ? (
              <span className="flex h-8 items-center text-2xs text-faint">
                当前输出不依赖 K 线，仅按实时行情、证券资料或持仓数据试算
              </span>
            ) : (
              <>
                <Field label="周期">
                  <Select
                    value={inputReq.mode === "closed_day" ? "day" : inputs.period}
                    items={INPUT_PERIOD_LABEL}
                    disabled={inputReq.mode === "closed_day"}
                    onValueChange={(next) => {
                      if (next) setInputs({ ...inputs, period: next as InputSpec["period"] });
                    }}
                  >
                    <SelectTrigger aria-label="试算周期" className="w-24">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectGroup>
                        {(inputReq.mode === "closed_day"
                          ? (["day"] as InputSpec["period"][])
                          : (Object.keys(INPUT_PERIOD_LABEL) as InputSpec["period"][])
                        ).map((k) => (
                          <SelectItem key={k} value={k}>
                            {INPUT_PERIOD_LABEL[k]}
                          </SelectItem>
                        ))}
                      </SelectGroup>
                    </SelectContent>
                  </Select>
                </Field>
                {(inputReq.mode === "kline" || inputReq.uses_history) && (
                  <Field label="复权">
                    <Select
                      value={inputs.adjustment}
                      items={INPUT_ADJUSTMENT_LABEL}
                      onValueChange={(next) => {
                        if (next) setInputs({ ...inputs, adjustment: next as InputSpec["adjustment"] });
                      }}
                    >
                      <SelectTrigger aria-label="试算复权" className="w-24">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectGroup>
                          {(Object.keys(INPUT_ADJUSTMENT_LABEL) as InputSpec["adjustment"][]).map((k) => (
                            <SelectItem key={k} value={k}>
                              {INPUT_ADJUSTMENT_LABEL[k]}
                            </SelectItem>
                          ))}
                        </SelectGroup>
                      </SelectContent>
                    </Select>
                  </Field>
                )}
                <Field label="窗口（根）">
                  <span className="w-20">
                    <NumberInput
                      aria-label="试算窗口"
                      integer
                      value={inputs.window}
                      onChange={(v) => setInputs({ ...inputs, window: v })}
                    />
                  </span>
                </Field>
                {inputReq.mode === "kline" ? (
                  <FormLabel className="flex h-8 cursor-pointer items-center gap-2 text-2xs font-normal text-muted-foreground">
                    <Checkbox
                      className="size-3.5"
                      checked={inputs.include_in_progress}
                      onCheckedChange={(checked) => setInputs({ ...inputs, include_in_progress: checked })}
                    />
                    含未完成的当前 K 线
                  </FormLabel>
                ) : (
                  <span className="flex h-8 items-center text-2xs text-faint">
                    已收盘日线（不含未完成当前 K 线{inputReq.uses_dragon_board ? " · 龙虎榜最多 60 日" : ""}）
                  </span>
                )}
              </>
            )}
          </div>

          {allOutputNames.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft pt-3">
              <span className="mr-1 text-2xs text-faint">试算输出</span>
              <ToggleGroup
                multiple
                aria-label="试算输出选择"
                value={activeOutputs}
                onValueChange={(next) => {
                  if (next.length > 0) {
                    setSelectedOutputs(allOutputNames.filter((n) => next.includes(n)));
                  }
                }}
                className="flex flex-wrap items-center gap-1.5 rounded-none border-0 bg-transparent p-0"
              >
                {def.outputs.map((o) => {
                  if (!o.name.trim()) return null;
                  const selected = activeOutputs.includes(o.name);
                  return (
                    <ToggleGroupItem
                      key={o.name}
                      value={o.name}
                      className="group inline-flex h-7 items-center gap-1.5 rounded-md border border-dashed border-border-soft/85 bg-transparent px-2.5 text-2xs text-faint transition-[color,background-color,border-color,box-shadow] hover:border-solid hover:border-border hover:bg-overlay/[.04] hover:text-foreground data-pressed:border-solid data-pressed:border-foreground/30 data-pressed:bg-inset data-pressed:font-medium data-pressed:text-foreground data-pressed:shadow-control data-pressed:ring-0 dark:data-pressed:border-foreground/30 dark:data-pressed:bg-accent dark:data-pressed:ring-0"
                    >
                      {selected && <Check aria-hidden className="size-3 text-foreground" />}
                      <span className="font-mono">{o.name}</span>
                      <span className="text-2xs text-faint/80 group-data-pressed:text-muted-foreground">
                        {o.kind === "signal" ? "信号" : "数值"}
                      </span>
                    </ToggleGroupItem>
                  );
                })}
              </ToggleGroup>
              {allOutputNames.length > 1 && activeOutputs.length < allOutputNames.length && (
                <button
                  type="button"
                  onClick={() => setSelectedOutputs(allOutputNames)}
                  className="ml-1 text-2xs font-medium text-foreground hover:underline"
                >
                  全选
                </button>
              )}
            </div>
          )}

          {def.parameters.length > 0 && (
            <div className="flex flex-col gap-2.5 border-t border-border-soft pt-3">
              <div ref={presetsRef} className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-2xs text-faint">试算参数</span>
                  {presets.length > 0 && (
                    <>
                      <span className="text-2xs text-faint">· 套用预设：</span>
                      {presets.map((p) => (
                        <button
                          key={p.preset_id}
                          type="button"
                          onClick={() => {
                            const next: Record<string, number> = {};
                            for (const [k, v] of Object.entries(p.parameters as Record<string, unknown>)) {
                              if (typeof v === "number") next[k] = v;
                            }
                            setParams(next);
                          }}
                          className="rounded-md border border-border-soft bg-inset px-2 py-0.5 text-2xs text-body transition-colors hover:border-primary/40 hover:bg-primary/8"
                        >
                          {p.name}
                        </button>
                      ))}
                    </>
                  )}
                </div>
                {hasCustomParams && (
                  <button
                    type="button"
                    onClick={() => setParams({})}
                    className="text-2xs text-muted-foreground hover:text-foreground"
                  >
                    重置为默认值
                  </button>
                )}
              </div>
              <div className="flex flex-wrap items-end gap-x-3 gap-y-2.5">
                {def.parameters.map((p) => (
                  <Field
                    key={p.name}
                    label={
                      <>
                        <span className="font-mono text-syntax-parameter">{p.name || "?"}</span>
                        <span className="ml-1.5 text-faint">
                          {p.minimum}–{p.maximum}
                        </span>
                      </>
                    }
                  >
                    <span className="w-24">
                      <NumberInput
                        aria-label={`试算参数 ${p.name}`}
                        integer={p.kind === "integer"}
                        value={params[p.name] ?? p.default}
                        onChange={(v) => setParams({ ...params, [p.name]: v })}
                      />
                    </span>
                  </Field>
                ))}
              </div>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-3 border-t border-border-soft bg-inset/35 px-3.5 py-3 sm:px-5">
          <div className="min-w-0 flex-1">
            {batchTrial.error ? (
              <FormulaErrorBanner error={batchTrial.error} />
            ) : batchResult ? (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-2xs text-faint">
                  <span>共试算 {batchResult.items.length} 项</span>
                  {batchResult.stamps.length > 0 && (
                    <span className="truncate font-mono">
                      来源 {batchResult.stamps.map((s) => `${s.source} ${s.trading_date}`).join("；")}
                    </span>
                  )}
                </div>
                <div className="flex flex-col gap-1.5">
                  {batchResult.items.map((item, idx) => {
                    const sec = "security" in item.subject ? item.subject.security : item.subject;
                    const unitTag = "unit_id" in item.subject ? ` · ${item.subject.unit_id}` : "";
                    const [statusText, statusTone] = TRIAL_STATUS_LABEL[item.status];
                    const problemTag = item.problem
                      ? PROBLEM_CODE_LABEL[item.problem.code] ?? item.problem.code
                      : null;
                    const locParts: string[] = [];
                    if (item.problem?.line != null) {
                      locParts.push(
                        item.problem.column != null
                          ? `第 ${item.problem.line} 行第 ${item.problem.column} 列`
                          : `第 ${item.problem.line} 行`,
                      );
                    }
                    if (item.problem?.field) locParts.push(`字段 ${item.problem.field}`);
                    const outEntries = Object.entries(item.outputs ?? {});
                    const inEntries = Object.entries(item.inputs ?? {});
                    return (
                      <div
                        key={idx}
                        className="flex flex-col gap-1 rounded-md border border-border-soft bg-card px-3 py-2 text-2xs"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="font-mono font-semibold text-foreground">
                            {sec.market}.{sec.code}
                            {item.security_name ? ` ${item.security_name}` : ""}
                            {unitTag}
                          </span>
                          <Badge tone={item.problem ? "warn" : statusTone}>
                            {problemTag ?? statusText}
                          </Badge>
                        </div>
                        {outEntries.length > 0 && (
                          <div className="flex flex-wrap gap-2 font-mono text-foreground">
                            {outEntries.map(([k, v]) => {
                              const outKind = def.outputs.find((o) => o.name === k)?.kind;
                              const triggered = outKind === "signal" && Boolean(v);
                              return outKind === "signal" ? (
                                <span key={k} className="inline-flex items-center gap-1">
                                  <span className="text-muted-foreground">{k}</span>
                                  <Badge tone={triggered ? "ok" : "mute"} dot={triggered}>
                                    {triggered ? "1 · 触发" : "0 · 未触发"}
                                  </Badge>
                                </span>
                              ) : (
                                <span key={k}>
                                  {k}: <b>{v}</b>
                                </span>
                              );
                            })}
                          </div>
                        )}
                        {inEntries.length > 0 && (
                          <div className="flex flex-wrap gap-2 font-mono text-faint">
                            {inEntries.map(([k, v]) => (
                              <span key={k}>
                                输入 {k}={v == null ? "缺失" : v}
                              </span>
                            ))}
                          </div>
                        )}
                        {item.problem && (
                          <p className="text-fail-fg">
                            {item.problem.message}
                            {locParts.length > 0 ? `（${locParts.join(" · ")}）` : ""}
                          </p>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            ) : (
              <span className="text-2xs text-faint">{trialDisabledReason ?? "点击右侧按钮或按 Ctrl+Enter 立即试算"}</span>
            )}
          </div>

          <Tip content="立即试算（Ctrl+Enter）">
            <Button
              type="submit"
              variant="secondary"
              className="flex-none"
              disabled={!valid}
              pending={batchTrial.pending}
              pendingText="试算中…"
            >
              {!batchTrial.pending && <Play />}
              {batchTrial.error ? "重试" : "试算"}
            </Button>
          </Tip>
        </div>
      </form>
    </Card>
  );
}
