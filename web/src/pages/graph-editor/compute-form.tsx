import { FlaskConical, Play } from "lucide-react";
import { useState } from "react";

import {
  api,
  type BatchTrialResponse,
  type Definition,
  type ValueUnit,
} from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  constantOperand,
  defaultComputedField,
  defaultComputedFormulaOutputs,
  resolveDefinitionInputRequirement,
  type ComputeFieldSpec,
  type ComputeNode,
  type NodeConfig,
} from "@/lib/graph";
import {
  formatValueWithUnit,
  getReferenceIndices,
  PROBLEM_CODE_LABEL,
  TRIAL_STATUS_LABEL,
  VALUE_UNIT_LABEL,
} from "@/lib/labels";
import { useFieldCatalog } from "@/lib/field-catalog";
import { operandText } from "@/lib/route-rules";

import {
  AddButton,
  AddButtonRow,
  CollapsibleSection,
  Field,
  FormulaCombobox,
  HelpTip,
  Item,
  Segmented,
  Select,
} from "./inspector-primitives";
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
  controlFlow,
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
  controlFlow: boolean;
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
  const selectableFormulas =
    item.kind === "formula_outputs"
      ? formulas.filter((f) => !f.archived || f.formula_id === item.use.formula_id)
      : formulas;

  return (
    <Item
      index={index}
      title={title}
      summary={summary}
      open={open}
      onToggle={onToggle}
      moveUpLabel={`上移第 ${index + 1} 项`}
      moveDownLabel={`下移第 ${index + 1} 项`}
      removeLabel={`删除第 ${index + 1} 项`}
      onMoveUp={onMoveUp}
      onMoveDown={onMoveDown}
      onRemove={total > 1 ? onRemove : undefined}
    >
      {item.kind === "field" ? (
        <>
          <div className="grid grid-cols-[minmax(0,1fr)_108px] gap-2">
            <Field label="字段名称">
              <Input
                aria-label={`第 ${index + 1} 项字段名称`}
                value={item.name}
                placeholder="如 五日均线、超额涨幅"
                onChange={(e) => onChange({ ...item, name: e.target.value })}
              />
            </Field>
            <Field label="展示单位">
              <Select
                ariaLabel={`第 ${index + 1} 项展示单位`}
                value={item.unit}
                options={UNIT_OPTIONS}
                onChange={(unit) => onChange({ ...item, unit })}
              />
            </Field>
          </div>
          <ValueSpecEditor
            value={item.value}
            formulas={formulas}
            fields={fields}
            ariaPrefix={item.name.trim() || `第 ${index + 1} 项`}
            defaultUnit={item.unit}
            units={editorContext?.units}
            controlFlow={controlFlow}
            onChange={(value) => onChange({ ...item, value })}
          />
        </>
      ) : (
        <div className="flex flex-col gap-2.5">
          <Field label="公式">
            <FormulaCombobox
              ariaLabel={`第 ${index + 1} 项公式`}
              value={item.use.formula_id}
              placeholder="选择公式"
              formulas={selectableFormulas}
              onChange={(formulaId) => {
                const picked = selectableFormulas.find((f) => f.formula_id === formulaId);
                if (!picked) return;
                onChange({
                  ...item,
                  use: {
                    ...item.use,
                    formula_id: picked.formula_id,
                    outputs: picked.outputs.map((o) => o.name),
                    parameters: Object.fromEntries(
                      picked.parameters.map((p) => [p.name, constantOperand(p.default)]),
                    ),
                  },
                  aliases: {},
                });
              }}
            />
          </Field>

          {def && def.outputs.length > 0 && (
            <div className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/45 p-2.5">
              <span className="text-2xs font-medium text-muted-foreground">
                导出输出及可选别名
              </span>
              {def.outputs.map((out) => {
                const checked = item.use.outputs.includes(out.name);
                const alias = item.aliases?.[out.name] ?? "";
                return (
                  <div key={out.name} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] items-center gap-2">
                    <Label className="flex cursor-pointer items-center gap-2 text-xs font-normal text-foreground">
                      <Checkbox
                        aria-label={`导出 ${out.name}`}
                        className="size-3.5"
                        checked={checked}
                        onCheckedChange={(next) => {
                          const nextOuts = next
                            ? [...item.use.outputs, out.name]
                            : item.use.outputs.filter((n) => n !== out.name);
                          onChange({ ...item, use: { ...item.use, outputs: nextOuts } });
                        }}
                      />
                      <span className="truncate">{out.name}</span>
                    </Label>
                    {checked && (
                      <Input
                        aria-label={`${out.name} 输出别名`}
                        value={alias}
                        placeholder={`默认：${out.name}`}
                        className="h-7 text-xs"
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
            inputRequirement={
              def
                ? resolveDefinitionInputRequirement(
                    def,
                    def.outputs.length > 0 && item.use.outputs.length > 0 ? item.use.outputs : undefined,
                  )
                : undefined
            }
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
    </Item>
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
  useFieldCatalog();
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

  const trialItemOptions: [string, string][] = c.fields.map((f, idx) => [
    String(idx),
    `${idx + 1}. ${f.kind === "field" ? f.name || `字段${idx + 1}` : "多输出公式"}`,
  ]);

  return (
    <>
      <Field
        label="运行模式"
        tip="股票集合模式逐股计算并可通过启动端口传递集合统计或全局标量；控制流模式无需股票输入，仅引用市场广度、参考指数或固定单元风控指标。"
      >
        <Segmented<"stocks" | "control">
          label="计算节点运行模式"
          value={c.flow_mode ?? "stocks"}
          options={[
            ["stocks", "股票集合"],
            ["control", "控制流"],
          ]}
          onChange={(flow_mode) => onChange({ ...c, flow_mode })}
        />
      </Field>

      <div className="flex items-center justify-between gap-2 px-0.5">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-foreground">
          <span>顺序计算项</span>
          <HelpTip
            label="顺序计算项说明"
            content={
              c.flow_mode === "control"
                ? "按顺序计算全局标量字段，通过启动连线传递给下游控制流分流、来源或交易节点。"
                : "按顺序计算，后项可引用前项。生成的命名字段随股票传递给下游筛选、排序或交易节点。"
            }
          />
        </span>
        <span className="rounded-md border border-border-soft bg-card px-1.5 py-0.5 font-mono text-2xs text-muted-foreground tabular-nums">
          共 {c.fields.length} 项
        </span>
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
            controlFlow={c.flow_mode === "control"}
            open={openIndex === idx}
            onToggle={() => setOpenIndex(openIndex === idx ? null : idx)}
            onChange={(next) => put(idx, next)}
            onMoveUp={idx > 0 ? () => move(idx, idx - 1) : undefined}
            onMoveDown={idx < c.fields.length - 1 ? () => move(idx, idx + 1) : undefined}
            onRemove={c.fields.length > 1 ? () => remove(idx) : undefined}
          />
        ))}
      </div>

      <AddButtonRow stickyAtPanelBottom={false}>
        <AddButton
          onClick={() => {
            const nextIdx = c.fields.length;
            onChange({
              ...c,
              fields: [...c.fields, defaultComputedField(`指标${nextIdx + 1}`)],
            });
            setOpenIndex(nextIdx);
          }}
        >
          添加命名字段
        </AddButton>
        <AddButton
          onClick={() => {
            const nextIdx = c.fields.length;
            onChange({
              ...c,
              fields: [...c.fields, defaultComputedFormulaOutputs()],
            });
            setOpenIndex(nextIdx);
          }}
        >
          添加多输出公式
        </AddButton>
      </AddButtonRow>

      <CollapsibleSection
        title="节点试算"
        icon={<FlaskConical aria-hidden className="size-3.5 text-muted-foreground" />}
        summary="不写轮次或计划"
      >
        <Field label="试算项">
          <Select
            ariaLabel="选择试算项"
            value={String(safeFieldIndex)}
            options={trialItemOptions}
            onChange={(val) => setTrialFieldIndex(Number(val))}
          />
        </Field>

        <Field label="试算范围">
          <Segmented<"collection" | "security">
            label="试算范围"
            value={trialMode}
            options={[
              ["collection", c.flow_mode === "control" ? "当前控制流" : "当前输入集合"],
              ["security", "单股 / 指数"],
            ]}
            onChange={setTrialMode}
          />
        </Field>

        {trialMode === "security" && (
          <div className="flex flex-col gap-2">
            <div className="grid grid-cols-[76px_minmax(0,1fr)] gap-2">
              <Select
                ariaLabel="试算市场"
                value={trialMarket}
                options={[
                  ["SH", "SH"],
                  ["SZ", "SZ"],
                ]}
                onChange={setTrialMarket}
              />
              <Input
                aria-label="试算代码"
                value={trialCode}
                maxLength={6}
                placeholder="6 位代码"
                className="font-mono"
                onChange={(e) => setTrialCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
              />
            </div>
            <div className="flex flex-wrap gap-1.5">
              {getReferenceIndices().map((idx) => (
                <button
                  key={`${idx.market}.${idx.code}`}
                  type="button"
                  onClick={() => {
                    setTrialMarket(idx.market);
                    setTrialCode(idx.code);
                  }}
                  className="cursor-pointer rounded-md border border-border-soft bg-inset px-2 py-0.5 text-2xs text-body transition-colors hover:border-primary/40 hover:bg-primary/8"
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
          variant="secondary"
          pending={trialPending}
          pendingText="试算中…"
          disabled={trialMode === "security" && !/^\d{6}$/.test(trialCode)}
          onClick={() => void runTrial()}
        >
          {!trialPending && <Play className="size-3" />}
          执行试算
        </Button>

        {trialError && (
          <Banner tone="fail" variant="inline">
            {trialError}
          </Banner>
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
      </CollapsibleSection>
    </>
  );
}
