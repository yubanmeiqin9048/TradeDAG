/**
 * 交互式试算工坊：对命名输出或仅筛选条件试算，可套用预设或用 Ctrl+Enter 触发。
 */
import { FlaskConical, Play } from "lucide-react";
import { useEffect, useImperativeHandle, useMemo, useState, type Ref } from "react";

import { api, type Definition, type InputSpec, type Preset, type TrialValue } from "@/api/resources";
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
import { cn } from "@/lib/utils";

import { ADJUST, Field, FormulaErrorBanner, PERIOD } from "./presets-and-refs";

export interface TrialCardHandle {
  runTrialIfValid: () => void;
}

export function TrialCard({
  def,
  outputIssue,
  presets,
  presetsRef,
  presetFill,
  trialRef,
}: {
  def: Definition;
  outputIssue: string | null;
  presets: Preset[];
  presetsRef?: Ref<HTMLDivElement>;
  presetFill?: { seq: number; values: Record<string, number> };
  trialRef?: Ref<TrialCardHandle>;
}) {
  const [selectedOutputs, setSelectedOutputs] = useState<string[]>(() => def.outputs.map((o) => o.name));
  const [market, setMarket] = useState<"SH" | "SZ">("SH");
  const [code, setCode] = useState("");
  const [inputs, setInputs] = useState<InputSpec>({
    period: "day",
    adjustment: "none",
    include_in_progress: false,
    window: 120,
  });
  const [params, setParams] = useState<Record<string, number>>({});
  const [result, setResult] = useState<{
    subject: string;
    period: InputSpec["period"];
    adjustment: InputSpec["adjustment"];
    window: number;
    value: TrialValue;
  }>();
  const trial = useAction(api.trialFormula);

  useEffect(() => {
    if (presetFill) setParams(presetFill.values);
  }, [presetFill]);

  const allOutputNames = def.outputs.map((o) => o.name).filter((n) => n.trim() !== "");
  const activeOutputs = useMemo(() => {
    const validSet = new Set(allOutputNames);
    const kept = selectedOutputs.filter((n) => validSet.has(n));
    return kept.length > 0 ? kept : allOutputNames;
  }, [allOutputNames, selectedOutputs]);

  const hasCustomParams = Object.keys(params).length > 0;
  const trialDisabledReason = !/^\d{6}$/.test(code)
    ? "填写 6 位证券代码后试算（Ctrl+Enter）"
    : outputIssue ?? (inputs.window < 1 ? "窗口根数需不少于 1" : null);
  const valid = trialDisabledReason === null;

  const executeTrial = async () => {
    if (!valid || trial.pending) return;
    const parameters = Object.fromEntries(def.parameters.map((p) => [p.name, params[p.name] ?? p.default]));
    const r = await trial.run({
      definition: def,
      use: { formula_id: def.formula_id, outputs: activeOutputs, parameters, inputs },
      subject: { market, code },
    });
    if (r) {
      setResult({
        subject: `${market}${code}`,
        period: inputs.period,
        adjustment: inputs.adjustment,
        window: inputs.window,
        value: r,
      });
    }
  };

  useImperativeHandle(
    trialRef,
    () => ({
      runTrialIfValid: () => {
        void executeTrial();
      },
    }),
  );

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={
          <span className="inline-flex items-center gap-1.5">
            <FlaskConical aria-hidden className="size-3.5 text-muted-foreground" />
            试算
          </span>
        }
        hint="用当前编辑内容（未保存也可）对一只证券试算，支持 Ctrl+Enter 快捷触发"
      />
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void executeTrial();
        }}
      >
        <div className="flex flex-col gap-3.5 px-5 py-3.5">
          <div className="flex flex-wrap items-end gap-x-3 gap-y-2.5">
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
                  placeholder="600519"
                  value={code}
                  onChange={(e) => setCode(e.target.value.trim())}
                />
              </span>
            </Field>
            <Field label="周期">
              <Select
                value={inputs.period}
                onValueChange={(next) => setInputs({ ...inputs, period: next as InputSpec["period"] })}
              >
                <SelectTrigger aria-label="试算周期" className="w-24">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {(Object.keys(PERIOD) as InputSpec["period"][]).map((k) => (
                      <SelectItem key={k} value={k}>
                        {PERIOD[k]}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>
            <Field label="复权">
              <Select
                value={inputs.adjustment}
                onValueChange={(next) => setInputs({ ...inputs, adjustment: next as InputSpec["adjustment"] })}
              >
                <SelectTrigger aria-label="试算复权" className="w-24">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {(Object.keys(ADJUST) as InputSpec["adjustment"][]).map((k) => (
                      <SelectItem key={k} value={k}>
                        {ADJUST[k]}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>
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
            <FormLabel className="flex h-8 cursor-pointer items-center gap-2 text-2xs font-normal text-muted-foreground">
              <Checkbox
                className="size-3.5"
                checked={inputs.include_in_progress}
                onCheckedChange={(v) => setInputs({ ...inputs, include_in_progress: v === true })}
              />
              含未完成的当前 K 线
            </FormLabel>
          </div>

          {allOutputNames.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 border-t border-border-soft pt-3">
              <span className="mr-1 text-2xs text-faint">试算输出</span>
              <ToggleGroup
                type="multiple"
                aria-label="试算输出选择"
                value={activeOutputs}
                onValueChange={(next) => {
                  if (next.length > 0) {
                    setSelectedOutputs(allOutputNames.filter((n) => next.includes(n)));
                  }
                }}
                className="flex flex-wrap items-center gap-1.5 rounded-none bg-transparent p-0"
              >
                {def.outputs.map((o) => {
                  if (!o.name.trim()) return null;
                  return (
                    <ToggleGroupItem
                      key={o.name}
                      value={o.name}
                      className="inline-flex h-7 items-center gap-1.5 rounded-md border border-border-soft bg-inset/50 px-2.5 text-2xs data-[state=on]:border-info/45 data-[state=on]:bg-info/8 data-[state=on]:font-medium data-[state=on]:text-foreground data-[state=on]:ring-0"
                    >
                      <span className="font-mono">{o.name}</span>
                      <span className="text-2xs text-faint">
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
                  className="ml-1 text-2xs font-medium text-info-fg hover:underline"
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

        <div className="flex flex-wrap items-center gap-3 border-t border-border-soft bg-inset/35 px-5 py-3">
          <div className="min-w-0 flex-1">
            {trial.error ? (
              <FormulaErrorBanner error={trial.error} />
            ) : !result ? (
              <span className="text-2xs text-faint">{trialDisabledReason ?? "点击右侧按钮或按 Ctrl+Enter 立即试算"}</span>
            ) : (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-2xs text-faint">
                  <span className="font-mono font-semibold text-foreground">{result.subject}</span>
                  <span>
                    {PERIOD[result.period]} · {ADJUST[result.adjustment]} · {result.window} 根
                  </span>
                  {result.value.inputs.length > 0 && (
                    <span className="truncate font-mono">
                      来源 {result.value.inputs.map((s) => `${s.source} ${s.trading_date}`).join("；")}
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap gap-2">
                  {result.value.use.outputs.length === 0 && (
                    result.value.matched == null ? (
                      <span className="text-2xs text-faint">未返回筛选结果</span>
                    ) : (
                      <Badge tone={result.value.matched ? "ok" : "mute"} dot={result.value.matched}>
                        {result.value.matched ? "通过" : "不通过"}
                      </Badge>
                    )
                  )}
                  {result.value.use.outputs.map((outName) => {
                    const outKind = def.outputs.find((o) => o.name === outName)?.kind;
                    const rawVal = result.value.outputs[outName];
                    const triggered = outKind === "signal" && Boolean(rawVal);
                    return (
                      <div
                        key={outName}
                        className={cn(
                          "flex items-center gap-2 rounded-md border bg-card px-3 py-1.5",
                          outKind === "signal" && triggered && "border-ok/35 bg-ok/[.06]",
                        )}
                      >
                        <span className="font-mono text-2xs text-muted-foreground">{outName}</span>
                        {outKind === "signal" ? (
                          <Badge tone={triggered ? "ok" : "mute"} dot={triggered}>
                            {triggered ? "1 · 触发" : "0 · 未触发"}
                          </Badge>
                        ) : (
                          <b className="font-mono text-sm font-semibold text-foreground tabular-nums">{rawVal}</b>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>

          <Tip content="立即试算（Ctrl+Enter）">
            <Button
              type="submit"
              variant="primary"
              className="flex-none"
              disabled={!valid}
              pending={trial.pending}
              pendingText="试算中…"
            >
              {!trial.pending && <Play />}
              {trial.error ? "重试" : "试算"}
            </Button>
          </Tip>
        </div>
      </form>
    </Card>
  );
}
