import { ArrowDown, ArrowUp, ChevronRight, FlaskConical, Play, Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import {
  api,
  type BatchTrialResponse,
  type Definition,
  type ValueUnit,
} from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import {
  defaultComputedField,
  defaultComputedFormulaOutputs,
  type ComputeFieldSpec,
  type ComputeNode,
  type NodeConfig,
} from "@/lib/graph";
import {
  formatValueWithUnit,
  PROBLEM_CODE_LABEL,
  REFERENCE_INDICES,
  TRIAL_STATUS_LABEL,
  VALUE_UNIT_LABEL,
} from "@/lib/labels";
import { operandText } from "@/lib/route-rules";
import { cn } from "@/lib/utils";

import {
  FormulaParameterBindings,
  KlineInputSpecEditor,
  MissingFallbackEditor,
  ReferenceSecurityPicker,
  useAvailableFields,
  ValueSpecEditor,
  type EditorContext,
} from "./value-spec-editor";

const UNIT_OPTIONS: [ValueUnit, string][] = Object.entries(VALUE_UNIT_LABEL) as [ValueUnit, string][];

function formatSubject(item: BatchTrialResponse["items"][number]): string {
  const s = item.subject;
  const sec = "security" in s ? s.security : s;
  const label = `${sec.market}.${sec.code}`;
  return item.security_name ? `${item.security_name}（${label}）` : label;
}

function problemLocation(problem: BatchTrialResponse["items"][number]["problem"]): string | null {
  if (!problem) return null;
  const parts: string[] = [];
  if (problem.line != null) {
    parts.push(problem.column != null ? `第 ${problem.line} 行第 ${problem.column} 列` : `第 ${problem.line} 行`);
  }
  if (problem.field) parts.push(`字段 ${problem.field}`);
  return parts.length ? parts.join(" · ") : null;
}

function ComputeItemEditor({
  item,
  index,
  total,
  formulas,
  editorContext,
  open,
  onToggle,
  onChange,
  onMoveUp,
  onMoveDown,
  onRemove,
}: {
  item: ComputeFieldSpec;
  index: number;
  total: number;
  formulas: readonly Definition[];
  editorContext?: EditorContext;
  open: boolean;
  onToggle: () => void;
  onChange: (next: ComputeFieldSpec) => void;
  onMoveUp?: () => void;
  onMoveDown?: () => void;
  onRemove?: () => void;
}) {
  const fields = useAvailableFields(editorContext, index);
  const title =
    item.kind === "field"
      ? item.name.trim() || `命名字段 ${index + 1}`
      : (() => {
          const def = formulas.find((f) => f.formula_id === item.use.formula_id);
          return def ? `多输出公式 · ${def.name}` : `多输出公式 ${index + 1}`;
        })();
  const summary =
    item.kind === "field"
      ? operandText(item.value, formulas)
      : item.use.outputs.length
        ? `输出：${item.use.outputs.map((o) => item.aliases?.[o]?.trim() || o).join("、")}`
        : "未选公式输出";

  const def = item.kind === "formula_outputs"
    ? formulas.find((f) => f.formula_id === item.use.formula_id)
    : undefined;

  return (
    <div className="shrink-0 overflow-hidden rounded-xl border border-border-soft bg-card">
      <div className="flex items-center gap-1.5 px-2.5 py-2">
        <button
          type="button"
          onClick={onToggle}
          className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 text-left"
        >
          <ChevronRight
            className={cn("size-3.5 shrink-0 text-faint transition-transform", open && "rotate-90")}
          />
          <span className="inline-flex size-4 shrink-0 items-center justify-center rounded bg-inset font-mono text-[10px] text-muted-foreground">
            {index + 1}
          </span>
          <span className="truncate text-xs font-medium text-foreground">{title}</span>
          <span className="ml-auto truncate font-mono text-2xs text-faint">{summary}</span>
        </button>
        <div className="flex shrink-0 items-center gap-0.5">
          {onMoveUp && (
            <button
              type="button"
              aria-label={`上移第 ${index + 1} 项`}
              onClick={onMoveUp}
              className="grid size-6 cursor-pointer place-items-center rounded text-faint hover:bg-inset hover:text-foreground"
            >
              <ArrowUp className="size-3" />
            </button>
          )}
          {onMoveDown && (
            <button
              type="button"
              aria-label={`下移第 ${index + 1} 项`}
              onClick={onMoveDown}
              className="grid size-6 cursor-pointer place-items-center rounded text-faint hover:bg-inset hover:text-foreground"
            >
              <ArrowDown className="size-3" />
            </button>
          )}
          {onRemove && total > 1 && (
            <button
              type="button"
              aria-label={`删除第 ${index + 1} 项`}
              onClick={onRemove}
              className="grid size-6 cursor-pointer place-items-center rounded text-faint hover:bg-inset hover:text-destructive"
            >
              <Trash2 className="size-3" />
            </button>
          )}
        </div>
      </div>

      {open && (
        <div className="flex flex-col gap-2.5 border-t border-border-soft bg-inset/25 p-2.5">
          {item.kind === "field" ? (
            <>
              <div className="grid grid-cols-[minmax(0,1fr)_108px] gap-2">
                <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
                  字段名称
                  <Input
                    aria-label={`第 ${index + 1} 项字段名称`}
                    value={item.name}
                    placeholder="如 五日均线、超额涨幅"
                    className="h-7 text-xs"
                    onChange={(e) => onChange({ ...item, name: e.target.value })}
                  />
                </label>
                <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
                  展示单位
                  <select
                    aria-label={`第 ${index + 1} 项展示单位`}
                    value={item.unit}
                    onChange={(e) => onChange({ ...item, unit: e.target.value as ValueUnit })}
                    className="h-7 w-full rounded-md border border-input bg-card px-2 text-xs text-foreground outline-none focus:border-foreground/50"
                  >
                    {UNIT_OPTIONS.map(([u, label]) => (
                      <option key={u} value={u}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <ValueSpecEditor
                value={item.value}
                formulas={formulas}
                fields={fields}
                ariaPrefix={item.name.trim() || `第 ${index + 1} 项`}
                defaultUnit={item.unit}
                onChange={(value) => onChange({ ...item, value })}
              />
            </>
          ) : (
            <div className="flex flex-col gap-2.5">
              <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
                公式
                <select
                  aria-label={`第 ${index + 1} 项公式`}
                  value={item.use.formula_id}
                  onChange={(e) => {
                    const picked = formulas.find((f) => f.formula_id === e.target.value);
                    if (!picked) return;
                    onChange({
                      ...item,
                      use: {
                        ...item.use,
                        formula_id: picked.formula_id,
                        outputs: picked.outputs.map((o) => o.name),
                        parameters: Object.fromEntries(
                          picked.parameters.map((p) => [p.name, p.default]),
                        ),
                      },
                      aliases: {},
                    });
                  }}
                  className="h-7 w-full rounded-md border border-input bg-card px-2 text-xs text-foreground outline-none focus:border-foreground/50"
                >
                  <option value="" disabled>
                    选择公式
                  </option>
                  {formulas
                    .filter((f) => !f.archived || f.formula_id === item.use.formula_id)
                    .map((f) => (
                      <option key={f.formula_id} value={f.formula_id}>
                        {f.name}
                      </option>
                    ))}
                </select>
              </label>

              {def && def.outputs.length > 0 && (
                <div className="flex flex-col gap-1.5 rounded-lg border border-border-soft bg-card p-2">
                  <span className="text-2xs font-medium text-muted-foreground">
                    导出输出及可选别名
                  </span>
                  {def.outputs.map((out) => {
                    const checked = item.use.outputs.includes(out.name);
                    const alias = item.aliases?.[out.name] ?? "";
                    return (
                      <div key={out.name} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] items-center gap-2">
                        <label className="flex cursor-pointer items-center gap-1.5 text-xs text-foreground">
                          <Checkbox
                            aria-label={`导出 ${out.name}`}
                            checked={checked}
                            onCheckedChange={(next) => {
                              const nextOuts = next
                                ? [...item.use.outputs, out.name]
                                : item.use.outputs.filter((n) => n !== out.name);
                              onChange({ ...item, use: { ...item.use, outputs: nextOuts } });
                            }}
                          />
                          <span className="truncate">{out.name}</span>
                        </label>
                        {checked && (
                          <Input
                            aria-label={`${out.name} 输出别名`}
                            value={alias}
                            placeholder={`默认：${out.name}`}
                            className="h-6 text-xs"
                            onChange={(e) => {
                              const nextAliases = { ...(item.aliases ?? {}) };
                              if (e.target.value.trim()) nextAliases[out.name] = e.target.value;
                              else delete nextAliases[out.name];
                              onChange({ ...item, aliases: nextAliases });
                            }}
                          />
                        )}
                      </div>
                    );
                  })}
                </div>
              )}

              {def && (
                <FormulaParameterBindings
                  def={def}
                  use={item.use}
                  fields={fields}
                  ariaPrefix={`第 ${index + 1} 项`}
                  onChange={(nextUse) => onChange({ ...item, use: nextUse })}
                />
              )}

              <ReferenceSecurityPicker
                security={item.use.security}
                ariaPrefix={`第 ${index + 1} 项`}
                onChange={(security) =>
                  onChange({ ...item, use: { ...item.use, security } })
                }
              />

              <KlineInputSpecEditor
                spec={item.use.inputs}
                ariaPrefix={`第 ${index + 1} 项`}
                onChange={(inputs) =>
                  onChange({ ...item, use: { ...item.use, inputs } })
                }
              />

              <MissingFallbackEditor
                fallback={item.fallback}
                ariaPrefix={`第 ${index + 1} 项`}
                fields={fields}
                onChange={(fallback) => onChange({ ...item, fallback })}
              />
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** 计算节点属性面板：顺序编辑命名字段与多输出公式，并支持按单股/指数或当前集合即时试算。 */
export function ComputeForm({
  c,
  formulas,
  editorContext,
  onChange,
}: {
  c: ComputeNode;
  formulas: readonly Definition[];
  editorContext?: EditorContext;
  onChange: (next: NodeConfig) => void;
}) {
  const [openIndex, setOpenIndex] = useState<number | null>(0);
  const [trialMode, setTrialMode] = useState<"collection" | "security">(
    editorContext?.graph && editorContext.nodeId ? "collection" : "security",
  );
  const [trialMarket, setTrialMarket] = useState<"SH" | "SZ">("SH");
  const [trialCode, setTrialCode] = useState("600519");
  const [trialFieldIndex, setTrialFieldIndex] = useState(0);
  const [trialPending, setTrialPending] = useState(false);
  const [trialError, setTrialError] = useState<string | null>(null);
  const [trialRes, setTrialRes] = useState<BatchTrialResponse | null>(null);

  const safeFieldIndex = Math.min(trialFieldIndex, Math.max(0, c.fields.length - 1));

  const put = (idx: number, next: ComputeFieldSpec) =>
    onChange({ ...c, fields: c.fields.map((item, i) => (i === idx ? next : item)) });

  const move = (from: number, to: number) => {
    if (to < 0 || to >= c.fields.length) return;
    const next = [...c.fields];
    const [picked] = next.splice(from, 1);
    next.splice(to, 0, picked!);
    onChange({ ...c, fields: next });
    setOpenIndex(to);
  };

  const remove = (idx: number) => {
    if (c.fields.length <= 1) return;
    onChange({ ...c, fields: c.fields.filter((_, i) => i !== idx) });
    if (openIndex === idx) setOpenIndex(Math.max(0, idx - 1));
  };

  const runTrial = async () => {
    const target = c.fields[safeFieldIndex];
    if (!target) return;
    setTrialPending(true);
    setTrialError(null);
    try {
      const valueSpec =
        target.kind === "field"
          ? target.value
          : {
              kind: "formula" as const,
              use: target.use,
              output: target.use.outputs[0] ?? null,
              security: target.use.security ?? null,
              fallback: target.fallback ?? null,
            };
      const res = await api.trialFormulaBatch({
        mode: trialMode,
        security: trialMode === "security" ? { market: trialMarket, code: trialCode } : null,
        securities: [],
        positions: [],
        workflow_id: editorContext?.workflowId ?? null,
        graph: editorContext?.graph ?? null,
        node_id: editorContext?.nodeId ?? null,
        field_index: safeFieldIndex,
        value_spec: valueSpec,
      });
      setTrialRes(res);
    } catch (err) {
      setTrialError(err instanceof Error ? err.message : "试算失败");
      setTrialRes(null);
    } finally {
      setTrialPending(false);
    }
  };

  const activeFieldUnit: ValueUnit =
    c.fields[safeFieldIndex]?.kind === "field" ? c.fields[safeFieldIndex].unit : "number";

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1.5 rounded-xl border border-border-soft bg-inset/45 p-3">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-medium text-foreground">顺序计算项</span>
          <span className="text-2xs text-faint">共 {c.fields.length} 项 · 后项可引用前项</span>
        </div>
        <p className="text-2xs text-muted-foreground">
          本节点固定计算时点与输入范围，生成的命名字段随成员向下游传递，可在条件分流或排序中直接引用。
        </p>
      </div>

      <div className="flex flex-col gap-2">
        {c.fields.map((item, idx) => (
          <ComputeItemEditor
            key={idx}
            item={item}
            index={idx}
            total={c.fields.length}
            formulas={formulas}
            editorContext={editorContext}
            open={openIndex === idx}
            onToggle={() => setOpenIndex(openIndex === idx ? null : idx)}
            onChange={(next) => put(idx, next)}
            onMoveUp={idx > 0 ? () => move(idx, idx - 1) : undefined}
            onMoveDown={idx < c.fields.length - 1 ? () => move(idx, idx + 1) : undefined}
            onRemove={c.fields.length > 1 ? () => remove(idx) : undefined}
          />
        ))}
      </div>

      <div className="grid grid-cols-2 gap-2">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          className="h-7 text-2xs"
          onClick={() => {
            const nextIdx = c.fields.length;
            onChange({
              ...c,
              fields: [...c.fields, defaultComputedField(`指标${nextIdx + 1}`)],
            });
            setOpenIndex(nextIdx);
          }}
        >
          <Plus className="size-3.5" />
          添加命名字段
        </Button>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          className="h-7 text-2xs"
          onClick={() => {
            const nextIdx = c.fields.length;
            onChange({
              ...c,
              fields: [...c.fields, defaultComputedFormulaOutputs()],
            });
            setOpenIndex(nextIdx);
          }}
        >
          <Plus className="size-3.5" />
          添加多输出公式
        </Button>
      </div>

      <Collapsible className="group overflow-hidden rounded-xl border border-border-soft bg-card">
        <CollapsibleTrigger className="flex w-full cursor-pointer items-center gap-1.5 px-3 py-2 text-left text-xs font-medium text-foreground hover:bg-inset/50">
          <FlaskConical className="size-3.5 text-muted-foreground" />
          <span>节点试算</span>
          <span className="ml-auto text-2xs font-normal text-faint">不写轮次或计划</span>
          <ChevronRight className="size-3.5 text-faint transition-transform group-data-open:rotate-90" />
        </CollapsibleTrigger>
        <CollapsibleContent className="flex flex-col gap-2 border-t border-border-soft p-3">
          <div className="grid grid-cols-2 gap-2">
            <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
              试算项
              <select
                aria-label="选择试算项"
                value={String(safeFieldIndex)}
                onChange={(e) => setTrialFieldIndex(Number(e.target.value))}
                className="h-7 rounded-md border border-input bg-card px-2 text-xs text-foreground"
              >
                {c.fields.map((f, idx) => (
                  <option key={idx} value={String(idx)}>
                    {idx + 1}. {f.kind === "field" ? f.name || `字段${idx + 1}` : "多输出公式"}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
              试算范围
              <select
                aria-label="试算范围"
                value={trialMode}
                onChange={(e) => setTrialMode(e.target.value as "collection" | "security")}
                className="h-7 rounded-md border border-input bg-card px-2 text-xs text-foreground"
              >
                <option value="collection">当前输入集合</option>
                <option value="security">单股 / 指数</option>
              </select>
            </label>
          </div>

          {trialMode === "security" && (
            <div className="flex flex-col gap-1.5">
              <div className="grid grid-cols-[72px_minmax(0,1fr)] gap-1.5">
                <select
                  aria-label="试算市场"
                  value={trialMarket}
                  onChange={(e) => setTrialMarket(e.target.value as "SH" | "SZ")}
                  className="h-7 rounded-md border border-input bg-card px-2 text-xs text-foreground"
                >
                  <option value="SH">SH</option>
                  <option value="SZ">SZ</option>
                </select>
                <Input
                  aria-label="试算代码"
                  value={trialCode}
                  maxLength={6}
                  placeholder="6 位代码"
                  className="h-7 font-mono text-xs"
                  onChange={(e) => setTrialCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                />
              </div>
              <div className="flex flex-wrap gap-1">
                {REFERENCE_INDICES.map((idx) => (
                  <button
                    key={`${idx.market}.${idx.code}`}
                    type="button"
                    onClick={() => {
                      setTrialMarket(idx.market);
                      setTrialCode(idx.code);
                    }}
                    className="cursor-pointer rounded border border-border-soft bg-inset px-1.5 py-0.5 text-[10px] text-muted-foreground hover:text-foreground"
                  >
                    {idx.label.split("（")[0]}
                  </button>
                ))}
              </div>
            </div>
          )}

          <Button
            type="button"
            size="sm"
            className="h-7 text-xs"
            disabled={trialPending || (trialMode === "security" && !/^\d{6}$/.test(trialCode))}
            onClick={() => void runTrial()}
          >
            <Play className="size-3" />
            {trialPending ? "试算中…" : "执行试算"}
          </Button>

          {trialError && (
            <p role="alert" className="rounded-md border border-destructive/40 bg-inset px-2 py-1.5 text-2xs text-fail-fg">
              {trialError}
            </p>
          )}

          {trialRes && (
            <div className="flex flex-col gap-1.5">
              {trialRes.items.length === 0 ? (
                <p className="text-2xs text-faint">当前输入集合为空，无可试算对象。</p>
              ) : (
                trialRes.items.map((item, idx) => {
                  const [statusLabel] = TRIAL_STATUS_LABEL[item.status];
                  const problemLabel = item.problem
                    ? PROBLEM_CODE_LABEL[item.problem.code] ?? item.problem.code
                    : null;
                  const loc = problemLocation(item.problem);
                  const outputEntries = Object.entries(item.outputs ?? {});
                  const inputEntries = Object.entries(item.inputs ?? {});
                  return (
                    <div
                      key={idx}
                      className="flex flex-col gap-1 rounded-lg border border-border-soft bg-inset/45 p-2 text-2xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-foreground">{formatSubject(item)}</span>
                        <Badge tone={item.problem ? "warn" : "mute"} className="h-4 px-1.5 text-[10px]">
                          {problemLabel ?? statusLabel}
                        </Badge>
                      </div>
                      {outputEntries.length > 0 && (
                        <div className="flex flex-wrap gap-2 font-mono text-foreground">
                          {outputEntries.map(([k, v]) => (
                            <span key={k}>
                              {k}: {formatValueWithUnit(v, activeFieldUnit)}
                            </span>
                          ))}
                        </div>
                      )}
                      {inputEntries.length > 0 && (
                        <div className="flex flex-wrap gap-2 font-mono text-[10px] text-faint">
                          {inputEntries.map(([k, v]) => (
                            <span key={k}>
                              输入 {k}={v == null ? "缺失" : String(Number(v.toFixed(4)))}
                            </span>
                          ))}
                        </div>
                      )}
                      {item.problem && (
                        <p className="text-fail-fg">
                          {item.problem.message}
                          {loc ? `（${loc}）` : ""}
                        </p>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}
        </CollapsibleContent>
      </Collapsible>
    </div>
  );
}
