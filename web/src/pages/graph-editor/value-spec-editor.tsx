import { ChevronRight, CircleHelp, Search, SlidersHorizontal, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import {
  api,
  type AvailableField,
  type Definition,
  type FieldNamespace,
  type InputSpec,
  type ValueUnit,
} from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { NumberInput } from "@/components/ui/number-input";
import { Tip } from "@/components/ui/tooltip";
import {
  collectAvailableFieldsLocal,
  constantOperand,
  defaultInputs,
  expressionOperand,
  FIELD_LABEL_BY_KEY,
  fieldRefOperand,
  formulaOperand,
  SET_STAT_LABELS,
  setStatOperand,
  type CompareCondition,
  type Comparison,
  type ConditionGroup,
  type ExpressionValue,
  type FieldRefValue,
  type FormulaOutputValue,
  type FormulaUse,
  type Graph,
  type SetStatKind,
  type SetStatValue,
  type ValueSpec,
} from "@/lib/graph";
import {
  fromUnitDisplayValue,
  REFERENCE_INDICES,
  toUnitDisplayValue,
  VALUE_UNIT_LABEL,
  VALUE_UNIT_SUFFIX,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

export interface EditorContext {
  workflowId?: string;
  nodeId?: string;
  graph?: Graph;
}

const PERIOD_OPTIONS: [InputSpec["period"], string][] = [
  ["day", "日线"],
  ["60m", "60 分钟"],
  ["30m", "30 分钟"],
  ["15m", "15 分钟"],
  ["5m", "5 分钟"],
  ["1m", "1 分钟"],
];

const ADJUST_OPTIONS: [InputSpec["adjustment"], string][] = [
  ["none", "不复权"],
  ["forward", "前复权"],
  ["backward", "后复权"],
];

const CATEGORY_LABEL: Record<AvailableField["category"], string> = {
  computed: "计算",
  market: "行情",
  source: "来源",
  watchlist: "股票池",
  unit: "单元",
  position: "持仓",
  trade: "交易",
  open_order: "在途",
  sort: "排序",
  event: "委托事件",
};

const UNIT_OPTIONS: [ValueUnit, string][] = (
  Object.entries(VALUE_UNIT_LABEL) as [ValueUnit, string][]
);

/**
 * 读取当前编辑节点处可用业务字段：立即给出本地推导结果，并在具备 workflowId 与草稿图时同步请求后端字段接口。
 */
export function useAvailableFields(
  editorContext: EditorContext | undefined,
  fieldIndex?: number | null,
): AvailableField[] {
  const local = useMemo(() => {
    if (!editorContext?.graph || !editorContext.nodeId) {
      return collectAvailableFieldsLocal({ nodes: [], edges: [] }, "", fieldIndex);
    }
    return collectAvailableFieldsLocal(editorContext.graph, editorContext.nodeId, fieldIndex);
  }, [editorContext?.graph, editorContext?.nodeId, fieldIndex]);

  const [remote, setRemote] = useState<AvailableField[] | null>(null);
  const graphKey = useMemo(
    () => (editorContext?.graph ? JSON.stringify(editorContext.graph) : ""),
    [editorContext?.graph],
  );

  useEffect(() => {
    const workflowId = editorContext?.workflowId;
    const nodeId = editorContext?.nodeId;
    const graph = editorContext?.graph;
    if (!workflowId || !nodeId || !graph) {
      setRemote(null);
      return;
    }
    let cancelled = false;
    Promise.resolve(
      api.listAvailableFields(workflowId, {
        graph,
        node_id: nodeId,
        query: "",
        field_index: fieldIndex ?? null,
      }),
    )
      .then((res) => {
        if (!cancelled && res && Array.isArray(res.fields)) {
          setRemote(res.fields);
        }
      })
      .catch(() => {
        if (!cancelled) setRemote(null);
      });
    return () => {
      cancelled = true;
    };
  }, [editorContext?.workflowId, editorContext?.nodeId, graphKey, fieldIndex]);

  return remote ?? local;
}

/** 轻量下拉框，保持与 node-form 视觉一致，避免循环依赖。 */
function SimpleSelect<T extends string>({
  ariaLabel,
  value,
  options,
  placeholder,
  onChange,
}: {
  ariaLabel: string;
  value: T | "";
  options: readonly [T, string][];
  placeholder?: string;
  onChange: (value: T) => void;
}) {
  return (
    <select
      aria-label={ariaLabel}
      value={value}
      onChange={(e) => onChange(e.target.value as T)}
      className="h-7 w-full rounded-md border border-input bg-card px-2 text-xs text-foreground outline-none focus:border-foreground/50"
    >
      {placeholder && (
        <option value="" disabled>
          {placeholder}
        </option>
      )}
      {options.map(([optVal, optLabel]) => (
        <option key={optVal} value={optVal}>
          {optLabel}
        </option>
      ))}
    </select>
  );
}

/**
 * 可搜索业务字段选择器；支持“选择字段引用”与“向表达式插入字段”两种模式。
 * 仅在异源同名冲突时通过 display_label 标明来源节点。
 */
export function SearchableFieldPicker({
  fields,
  mode,
  selectedKey,
  ariaLabel = "搜索可用字段",
  onPick,
}: {
  fields: readonly AvailableField[];
  mode: "select" | "insert";
  selectedKey?: string;
  ariaLabel?: string;
  onPick: (field: AvailableField) => void;
}) {
  const [query, setQuery] = useState("");
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return fields;
    return fields.filter((f) =>
      [f.label, f.display_label, f.field, f.expression_token, f.source_label ?? "", f.description]
        .join(" ")
        .toLowerCase()
        .includes(q),
    );
  }, [fields, query]);

  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-border-soft bg-card p-2">
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2 size-3 -translate-y-1/2 text-faint" />
        <Input
          aria-label={ariaLabel}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜索中文名称、字段标识或来源…"
          className="h-7 pl-6.5 text-xs"
        />
      </div>
      <div className="max-h-40 overflow-y-auto divide-y divide-border-soft/60">
        {filtered.length === 0 ? (
          <p className="py-2 text-center text-2xs text-faint">没有匹配的可用字段</p>
        ) : (
          filtered.map((item) => {
            const itemKey = `${item.namespace}:${item.field}:${item.source_node_id ?? ""}`;
            const isSelected = selectedKey === itemKey;
            const suffix = VALUE_UNIT_SUFFIX[item.unit];
            return (
              <button
                key={itemKey}
                type="button"
                onClick={() => onPick(item)}
                className={cn(
                  "flex w-full cursor-pointer items-center justify-between gap-2 px-2 py-1.5 text-left text-xs transition-colors hover:bg-inset",
                  isSelected && "bg-inset font-medium text-foreground",
                )}
              >
                <span className="min-w-0 truncate">
                  {item.display_label}
                  {mode === "insert" && item.expression_token !== item.display_label && (
                    <span className="ml-1 font-mono text-2xs text-faint">
                      {item.expression_token}
                    </span>
                  )}
                </span>
                <span className="flex shrink-0 items-center gap-1">
                  {suffix && (
                    <span className="font-mono text-2xs text-faint">{suffix}</span>
                  )}
                  <Badge tone="mute" className="h-4 px-1 text-[10px]">
                    {CATEGORY_LABEL[item.category]}
                  </Badge>
                </span>
              </button>
            );
          })
        )}
      </div>
    </div>
  );
}

export function HelpTip({ content, label = "说明" }: { content?: ReactNode; label?: string }) {
  if (!content) return null;
  return (
    <Tip content={content} side="top">
      <button
        type="button"
        aria-label={label}
        className="inline-flex size-4 shrink-0 cursor-help items-center justify-center rounded-full text-faint transition-colors hover:bg-overlay/[.06] hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
      >
        <CircleHelp aria-hidden className="size-3" />
      </button>
    </Tip>
  );
}

/** 可选参考证券或指数选择器：默认折叠为单行摘要「当前股票」，按需展开切换参考指数或自定义代码。 */
export function ReferenceSecurityPicker({
  security,
  ariaPrefix = "",
  onChange,
}: {
  security: { market: "SH" | "SZ"; code: string; name?: string | null } | null | undefined;
  ariaPrefix?: string;
  onChange: (next: { market: "SH" | "SZ"; code: string; name?: string | null } | null) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const currentKey = security ? `${security.market}.${security.code}` : "__current__";
  const matchedPreset = REFERENCE_INDICES.find((idx) => `${idx.market}.${idx.code}` === currentKey);
  const isPreset = Boolean(matchedPreset);
  const [customOpen, setCustomOpen] = useState(Boolean(security && !isPreset));
  const [market, setMarket] = useState<"SH" | "SZ">(security?.market ?? "SH");
  const [code, setCode] = useState(security?.code ?? "");

  const selectValue = !security ? "__current__" : isPreset ? currentKey : "__custom__";
  const summary = !security
    ? "当前股票"
    : matchedPreset
      ? matchedPreset.label.split("（")[0]
      : `${security.market}.${security.code}`;

  return (
    <Collapsible
      defaultOpen={Boolean(security)}
      className="group overflow-hidden rounded-lg border border-border-soft bg-inset/35"
    >
      <CollapsibleTrigger className="flex w-full cursor-pointer items-center gap-1.5 px-2.5 py-1.5 text-left text-2xs text-muted-foreground transition-colors select-none hover:bg-overlay/[.03] hover:text-foreground">
        <ChevronRight className="size-3 shrink-0 transition-transform group-data-open:rotate-90" />
        <span className="font-medium">参考证券</span>
        <span className="ml-auto truncate font-mono text-2xs text-faint">{summary}</span>
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-1.5 border-t border-border-soft/70 p-2.5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-2xs font-medium text-muted-foreground">参考证券 / 指数</span>
          {security && (
            <button
              type="button"
              onClick={() => {
                setCustomOpen(false);
                onChange(null);
              }}
              className="inline-flex cursor-pointer items-center gap-0.5 text-2xs text-faint hover:text-foreground"
            >
              <X className="size-3" />
              恢复当前股票
            </button>
          )}
        </div>
        <SimpleSelect
          ariaLabel={`${prefix}参考证券`}
          value={selectValue}
          options={[
            ["__current__", "当前股票"],
            ...REFERENCE_INDICES.map((idx): [string, string] => [
              `${idx.market}.${idx.code}`,
              idx.label,
            ]),
            ["__custom__", "其他证券或指数…"],
          ]}
          onChange={(val) => {
            if (val === "__current__") {
              setCustomOpen(false);
              onChange(null);
              return;
            }
            if (val === "__custom__") {
              setCustomOpen(true);
              return;
            }
            const found = REFERENCE_INDICES.find((idx) => `${idx.market}.${idx.code}` === val);
            if (found) {
              setCustomOpen(false);
              setMarket(found.market);
              setCode(found.code);
              onChange({ market: found.market, code: found.code, name: found.label.split("（")[0] });
            }
          }}
        />
        {customOpen && (
          <div className="grid grid-cols-[72px_minmax(0,1fr)] gap-1.5">
            <SimpleSelect
              ariaLabel={`${prefix}参考市场`}
              value={market}
              options={[
                ["SH", "SH"],
                ["SZ", "SZ"],
              ]}
              onChange={(m) => {
                setMarket(m);
                if (/^\d{6}$/.test(code)) onChange({ market: m, code });
              }}
            />
            <Input
              aria-label={`${prefix}参考证券代码`}
              value={code}
              placeholder="6 位代码，如 000300"
              maxLength={6}
              className="h-7 font-mono text-xs"
              onChange={(e) => {
                const nextCode = e.target.value.replace(/\D/g, "").slice(0, 6);
                setCode(nextCode);
                if (/^\d{6}$/.test(nextCode)) {
                  onChange({ market, code: nextCode });
                }
              }}
            />
          </div>
        )}
      </CollapsibleContent>
    </Collapsible>
  );
}

/** 轻量 K 线输入口径面板（周期、复权、进行中 K 线、窗口根数）。 */
export function KlineInputSpecEditor({
  spec,
  ariaPrefix = "",
  onChange,
}: {
  spec: InputSpec;
  ariaPrefix?: string;
  onChange: (next: InputSpec) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const periodLabel = PERIOD_OPTIONS.find(([v]) => v === spec.period)?.[1] ?? spec.period;
  const adjustLabel = ADJUST_OPTIONS.find(([v]) => v === spec.adjustment)?.[1] ?? spec.adjustment;
  return (
    <Collapsible className="group overflow-hidden rounded-lg border border-border-soft bg-inset/35">
      <CollapsibleTrigger className="flex w-full cursor-pointer items-center gap-1.5 px-2.5 py-1.5 text-left text-2xs text-muted-foreground transition-colors select-none hover:bg-overlay/[.03] hover:text-foreground">
        <ChevronRight className="size-3 shrink-0 transition-transform group-data-open:rotate-90" />
        <SlidersHorizontal aria-hidden className="size-3 shrink-0 text-faint" />
        <span className="font-medium">K 线口径</span>
        <span className="ml-auto flex items-center gap-1 font-mono text-2xs text-faint">
          <span>{periodLabel}</span>
          <span>·</span>
          <span>{adjustLabel}</span>
          <span>·</span>
          <span>{spec.include_in_progress ? "含进行中" : "已收盘"}</span>
          <span>·</span>
          <span>{spec.window}根</span>
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-2 border-t border-border-soft/70 p-2.5">
        <div className="grid grid-cols-2 gap-2">
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            周期
            <SimpleSelect
              ariaLabel={`${prefix}K 线周期`}
              value={spec.period}
              options={PERIOD_OPTIONS}
              onChange={(period) => onChange({ ...spec, period })}
            />
          </label>
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            复权
            <SimpleSelect
              ariaLabel={`${prefix}复权方式`}
              value={spec.adjustment}
              options={ADJUST_OPTIONS}
              onChange={(adjustment) => onChange({ ...spec, adjustment })}
            />
          </label>
        </div>
        <div className="grid grid-cols-2 items-end gap-2">
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            窗口根数
            <NumberInput
              aria-label={`${prefix}窗口根数`}
              integer
              value={spec.window}
              onChange={(window) => onChange({ ...spec, window: Math.max(1, Math.trunc(window)) })}
            />
          </label>
          <label className="flex h-7 cursor-pointer items-center gap-1.5 text-2xs text-foreground">
            <Checkbox
              aria-label={`${prefix}含进行中 K 线`}
              checked={spec.include_in_progress}
              onCheckedChange={(checked) => onChange({ ...spec, include_in_progress: Boolean(checked) })}
            />
            包含进行中 K 线
          </label>
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
}

/** 显式单股缺失回退值编辑器；仅在单股字段缺失时生效，不掩盖公共行情故障。 */
export function MissingFallbackEditor({
  fallback,
  unit = "number",
  ariaPrefix = "",
  fields,
  onChange,
}: {
  fallback: ValueSpec | number | null | undefined;
  unit?: ValueUnit;
  ariaPrefix?: string;
  fields: readonly AvailableField[];
  onChange: (next: ValueSpec | number | null) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const mode: "none" | "constant" | "field" =
    fallback == null
      ? "none"
      : typeof fallback === "number" || fallback.kind === "constant"
        ? "constant"
        : "field";
  const constVal =
    typeof fallback === "number"
      ? fallback
      : fallback && fallback.kind === "constant"
        ? fallback.value
        : 0;
  const constUnit =
    fallback && typeof fallback !== "number" && fallback.kind === "constant"
      ? fallback.unit
      : unit;

  const fallbackSummary =
    mode === "none"
      ? "不可计算"
      : mode === "constant"
        ? `固定值 ${toUnitDisplayValue(constVal, constUnit)}${VALUE_UNIT_SUFFIX[constUnit]}`
        : fallback && typeof fallback !== "number" && fallback.kind === "field"
          ? `替代 ${FIELD_LABEL_BY_KEY[`${fallback.namespace}:${fallback.field}`] ?? fallback.field}`
          : "替代字段";

  return (
    <Collapsible
      defaultOpen={mode !== "none"}
      className="group overflow-hidden rounded-lg border border-border-soft bg-inset/35"
    >
      <CollapsibleTrigger className="flex w-full cursor-pointer items-center gap-1.5 px-2.5 py-1.5 text-left text-2xs text-muted-foreground transition-colors select-none hover:bg-overlay/[.03] hover:text-foreground">
        <ChevronRight className="size-3 shrink-0 transition-transform group-data-open:rotate-90" />
        <span className="font-medium">缺失回退</span>
        <span className="ml-auto truncate font-mono text-2xs text-faint">{fallbackSummary}</span>
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-1.5 border-t border-border-soft/70 p-2.5">
        <div className="flex items-center gap-1">
          <span className="text-2xs font-medium text-muted-foreground">单股缺失回退</span>
          <HelpTip
            label="单股缺失回退说明"
            content="仅在单只股票字段缺失时生效，不掩盖公共行情故障。"
          />
        </div>
        <SimpleSelect
          ariaLabel={`${prefix}缺失回退方式`}
          value={mode}
          options={[
            ["none", "不设置（缺失时不可计算）"],
            ["constant", "固定替代值"],
            ["field", "替代字段"],
          ]}
          onChange={(nextMode) => {
            if (nextMode === "none") onChange(null);
            else if (nextMode === "constant") onChange(constantOperand(0, unit));
            else onChange(fieldRefOperand("market", "previous_close"));
          }}
        />
        {mode === "constant" && (
          <div className="flex items-center gap-1.5">
            <NumberInput
              aria-label={`${prefix}缺失回退值`}
              value={toUnitDisplayValue(constVal, constUnit)}
              onChange={(display) =>
                onChange(constantOperand(fromUnitDisplayValue(display, constUnit), constUnit))
              }
            />
            {VALUE_UNIT_SUFFIX[constUnit] && (
              <span className="shrink-0 font-mono text-xs text-muted-foreground">
                {VALUE_UNIT_SUFFIX[constUnit]}
              </span>
            )}
          </div>
        )}
        {mode === "field" && fallback && typeof fallback !== "number" && fallback.kind === "field" && (
          <SearchableFieldPicker
            fields={fields}
            mode="select"
            ariaLabel={`${prefix}搜索替代字段`}
            selectedKey={`${fallback.namespace}:${fallback.field}:${fallback.source_node_id ?? ""}`}
            onPick={(picked) =>
              onChange(
                fieldRefOperand(picked.namespace as FieldNamespace, picked.field, {
                  source_node_id: picked.namespace === "computed" ? picked.source_node_id ?? null : null,
                }),
              )
            }
          />
        )}
      </CollapsibleContent>
    </Collapsible>
  );
}

/** 公式参数绑定编辑器：支持每个参数在「固定数值」与「动态字段/计算结果」间切换。 */
export function FormulaParameterBindings({
  def,
  use,
  fields,
  ariaPrefix = "",
  onChange,
}: {
  def: Definition;
  use: FormulaUse;
  fields: readonly AvailableField[];
  ariaPrefix?: string;
  onChange: (nextUse: FormulaUse) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  if (def.parameters.length === 0) return null;

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/45 p-2.5">
      <span className="text-2xs font-medium text-muted-foreground">公式参数绑定</span>
      {def.parameters.map((p) => {
        const raw = use.parameters[p.name] ?? p.default;
        const bindingMode: "number" | "field" | "expression" =
          typeof raw === "number"
            ? "number"
            : raw.kind === "field"
              ? "field"
              : raw.kind === "expression"
                ? "expression"
                : "number";
        const numericVal =
          typeof raw === "number" ? raw : raw.kind === "constant" ? raw.value : p.default;
        return (
          <div
            key={`${def.formula_id}:${p.name}`}
            className="flex flex-col gap-1.5 rounded-md border border-border-soft/70 bg-card p-2"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-foreground">
                {p.name}
                <span className="ml-1 font-mono text-2xs font-normal text-faint">
                  ({p.minimum}–{p.maximum})
                </span>
              </span>
              <div className="w-28">
                <SimpleSelect
                  ariaLabel={`${prefix}${p.name} 绑定方式`}
                  value={bindingMode}
                  options={[
                    ["number", "固定数值"],
                    ["field", "绑定字段"],
                    ["expression", "内联表达式"],
                  ]}
                  onChange={(nextMode) => {
                    if (nextMode === "number") {
                      onChange({
                        ...use,
                        parameters: { ...use.parameters, [p.name]: p.default },
                      });
                    } else if (nextMode === "field") {
                      const first = fields[0];
                      onChange({
                        ...use,
                        parameters: {
                          ...use.parameters,
                          [p.name]: first
                            ? fieldRefOperand(first.namespace as FieldNamespace, first.field, {
                                source_node_id:
                                  first.namespace === "computed" ? first.source_node_id ?? null : null,
                              })
                            : fieldRefOperand("market", "last"),
                        },
                      });
                    } else {
                      onChange({
                        ...use,
                        parameters: {
                          ...use.parameters,
                          [p.name]: expressionOperand(""),
                        },
                      });
                    }
                  }}
                />
              </div>
            </div>
            {bindingMode === "number" && (
              <NumberInput
                aria-label={`${prefix}${p.name}`}
                integer={p.kind === "integer"}
                value={numericVal}
                onChange={(v) =>
                  onChange({
                    ...use,
                    parameters: { ...use.parameters, [p.name]: v },
                  })
                }
              />
            )}
            {bindingMode === "field" && typeof raw !== "number" && raw.kind === "field" && (
              <SearchableFieldPicker
                fields={fields}
                mode="select"
                ariaLabel={`${prefix}${p.name} 搜索字段`}
                selectedKey={`${raw.namespace}:${raw.field}:${raw.source_node_id ?? ""}`}
                onPick={(picked) =>
                  onChange({
                    ...use,
                    parameters: {
                      ...use.parameters,
                      [p.name]: fieldRefOperand(picked.namespace as FieldNamespace, picked.field, {
                        source_node_id:
                          picked.namespace === "computed" ? picked.source_node_id ?? null : null,
                      }),
                    },
                  })
                }
              />
            )}
            {bindingMode === "expression" && typeof raw !== "number" && raw.kind === "expression" && (
              <Input
                aria-label={`${prefix}${p.name} 表达式`}
                value={raw.text}
                placeholder="如 昨收价 * 1.05"
                className="h-7 font-mono text-xs"
                onChange={(e) =>
                  onChange({
                    ...use,
                    parameters: {
                      ...use.parameters,
                      [p.name]: { ...raw, text: e.target.value },
                    },
                  })
                }
              />
            )}
          </div>
        );
      })}
    </div>
  );
}

/**
 * 统一 ValueSpec 编辑器：支持常量（含 % <-> 0.2 单位换算）、可搜索字段引用、
 * 内联表达式（支持搜索并插入字段）和公式输出（含动态参数绑定与参考指数）。
 */
export function ValueSpecEditor({
  value,
  formulas,
  fields,
  ariaPrefix = "",
  defaultUnit = "number",
  lockUnit = false,
  allowSignal = true,
  showFallback = true,
  allowedKinds,
  onChange,
}: {
  value: ValueSpec;
  formulas: readonly Definition[];
  fields: readonly AvailableField[];
  ariaPrefix?: string;
  defaultUnit?: ValueUnit;
  lockUnit?: boolean;
  allowSignal?: boolean;
  showFallback?: boolean;
  allowedKinds?: readonly ValueSpec["kind"][];
  onChange: (next: ValueSpec) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const [pickerOpen, setPickerOpen] = useState(false);
  const exprRef = useRef<HTMLTextAreaElement | null>(null);

  const switchKind = (nextKind: ValueSpec["kind"]) => {
    if (nextKind === value.kind) return;
    if (nextKind === "constant") {
      onChange(constantOperand(0, defaultUnit));
    } else if (nextKind === "field") {
      const first = fields[0];
      onChange(
        first
          ? fieldRefOperand(first.namespace as FieldNamespace, first.field, {
              source_node_id: first.namespace === "computed" ? first.source_node_id ?? null : null,
            })
          : fieldRefOperand("market", "last"),
      );
    } else if (nextKind === "expression") {
      onChange(expressionOperand(""));
    } else if (nextKind === "set_stat") {
      onChange(setStatOperand("count"));
    } else {
      const firstDef = formulas.find((f) => !f.archived && (allowSignal || f.outputs.some((o) => o.kind === "number")));
      if (firstDef) {
        const out = firstDef.outputs[0]?.name ?? "";
        onChange(
          formulaOperand(
            {
              formula_id: firstDef.formula_id,
              outputs: out ? [out] : [],
              parameters: Object.fromEntries(firstDef.parameters.map((p) => [p.name, p.default])),
              inputs: defaultInputs(),
            },
            out || null,
          ),
        );
      } else {
        onChange(formulaOperand());
      }
    }
  };

  const insertToken = (expr: ExpressionValue, token: string) => {
    const el = exprRef.current;
    const text = expr.text;
    if (el && el.selectionStart != null && el.selectionEnd != null) {
      const start = el.selectionStart;
      const end = el.selectionEnd;
      const nextText = `${text.slice(0, start)}${token}${text.slice(end)}`;
      onChange({ ...expr, text: nextText });
    } else {
      const sep = text.length > 0 && !/[\s(+\-*/=<>]$/.test(text) ? " " : "";
      onChange({ ...expr, text: `${text}${sep}${token}` });
    }
  };

  const kindOptions: [ValueSpec["kind"], string][] = (
    [
      ["constant", "固定值"],
      ["field", "引用字段"],
      ["expression", "内联表达式"],
      ["formula", "公式输出"],
      ["set_stat", "集合统计"],
    ] as [ValueSpec["kind"], string][]
  ).filter(([k]) => !allowedKinds || allowedKinds.includes(k));

  return (
    <div className="flex flex-col gap-2">
      {kindOptions.length > 1 && (
        <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
          值来源
          <SimpleSelect
            ariaLabel={`${prefix}值来源`}
            value={value.kind}
            options={kindOptions}
            onChange={switchKind}
          />
        </label>
      )}

      {value.kind === "constant" && (
        <div className={cn("grid gap-2", !lockUnit && "grid-cols-[minmax(0,1fr)_108px]")}>
          <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
            <span className="inline-flex items-center gap-1">
              <span>数值</span>
              {value.unit === "percent" && (
                <HelpTip label="百分比输入说明" content="直接输入百分数，例如 20 表示 20%。" />
              )}
            </span>
            <div className="flex items-center gap-1.5">
              <NumberInput
                aria-label={`${prefix}数值`}
                value={toUnitDisplayValue(value.value, value.unit)}
                onChange={(display) =>
                  onChange(constantOperand(fromUnitDisplayValue(display, value.unit), value.unit))
                }
              />
              {VALUE_UNIT_SUFFIX[value.unit] && (
                <span className="shrink-0 font-mono text-xs text-muted-foreground">
                  {VALUE_UNIT_SUFFIX[value.unit]}
                </span>
              )}
            </div>
          </label>
          {!lockUnit && (
            <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
              单位
              <SimpleSelect
                ariaLabel={`${prefix}单位`}
                value={value.unit}
                options={UNIT_OPTIONS}
                onChange={(unit) => onChange({ ...value, unit })}
              />
            </label>
          )}
        </div>
      )}

      {value.kind === "field" && (
        <FieldRefSubEditor
          value={value}
          fields={fields}
          ariaPrefix={ariaPrefix}
          showFallback={showFallback}
          onChange={onChange}
        />
      )}

      {value.kind === "expression" && (
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1 text-2xs font-medium text-muted-foreground">
              <span>表达式</span>
              <HelpTip
                label="表达式语法说明"
                content="支持 20% 比例写法、通达信函数如 MA(C,5) 及 COALESCE。"
              />
            </span>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="h-6 px-2 text-2xs"
              onClick={() => setPickerOpen((o) => !o)}
            >
              {pickerOpen ? "收起字段" : "插入字段"}
            </Button>
          </div>
          <textarea
            ref={exprRef}
            aria-label={`${prefix}表达式`}
            rows={2}
            value={value.text}
            placeholder="例如：最新价 / 五日均线 - 1 或 涨跌幅 >= 5%"
            onChange={(e) => onChange({ ...value, text: e.target.value })}
            className="w-full rounded-md border border-input bg-card px-2.5 py-1.5 font-mono text-xs text-foreground outline-none focus:border-foreground/50"
          />
          {pickerOpen && (
            <SearchableFieldPicker
              fields={fields}
              mode="insert"
              ariaLabel={`${prefix}搜索待插入字段`}
              onPick={(picked) => {
                insertToken(value, picked.expression_token);
                setPickerOpen(false);
              }}
            />
          )}
          <ReferenceSecurityPicker
            security={value.security}
            ariaPrefix={ariaPrefix}
            onChange={(security) => onChange({ ...value, security })}
          />
          <KlineInputSpecEditor
            spec={value.input_spec ?? defaultInputs()}
            ariaPrefix={ariaPrefix}
            onChange={(input_spec) => onChange({ ...value, input_spec })}
          />
          {showFallback && (
            <MissingFallbackEditor
              fallback={value.fallback}
              unit={defaultUnit}
              ariaPrefix={ariaPrefix}
              fields={fields}
              onChange={(fallback) => onChange({ ...value, fallback })}
            />
          )}
        </div>
      )}

      {value.kind === "formula" && (
        <FormulaOutputSubEditor
          value={value}
          formulas={formulas}
          fields={fields}
          ariaPrefix={ariaPrefix}
          allowSignal={allowSignal}
          showFallback={showFallback}
          defaultUnit={defaultUnit}
          onChange={onChange}
        />
      )}

      {value.kind === "set_stat" && (
        <SetStatSubEditor
          value={value}
          formulas={formulas}
          fields={fields}
          ariaPrefix={ariaPrefix}
          showFallback={showFallback}
          defaultUnit={defaultUnit}
          onChange={onChange}
        />
      )}
    </div>
  );
}

const SET_STAT_OPTIONS: [SetStatKind, string][] = [
  ["count", SET_STAT_LABELS.count],
  ["match_count", SET_STAT_LABELS.match_count],
  ["match_ratio", SET_STAT_LABELS.match_ratio],
  ["sum", SET_STAT_LABELS.sum],
  ["avg", SET_STAT_LABELS.avg],
  ["max", SET_STAT_LABELS.max],
  ["min", SET_STAT_LABELS.min],
  ["share_of_sum", SET_STAT_LABELS.share_of_sum],
];

const SET_STAT_HINT: Record<SetStatKind, string> = {
  count: "当前输入集合中归属确定的成员总数；空集返回 0",
  match_count: "当前输入集合中明确满足条件的成员数；缺失样本单独计入缺失数",
  match_ratio: "以有效明确判断数为分母（不含缺失样本），结果按比例存储",
  sum: "当前输入集合有效样本之和；无有效样本时不可计算",
  avg: "当前输入集合有效样本平均值；无有效样本时不可计算",
  max: "当前输入集合有效样本最大值；无有效样本时不可计算",
  min: "当前输入集合有效样本最小值；无有效样本时不可计算",
  share_of_sum: "当前输入集合内各股占有效总和比例；在计算节点固定后不受下游过滤影响",
};

const COMPARE_OPS: [Comparison["operator"], string][] = [
  ["gt", ">"],
  ["ge", "≥"],
  ["lt", "<"],
  ["le", "≤"],
  ["eq", "="],
  ["ne", "≠"],
  ["between", "区间"],
];

export function SetStatSubEditor({
  value,
  formulas,
  fields,
  ariaPrefix = "",
  showFallback = true,
  defaultUnit = "number",
  onChange,
}: {
  value: SetStatValue;
  formulas: readonly Definition[];
  fields: readonly AvailableField[];
  ariaPrefix?: string;
  showFallback?: boolean;
  defaultUnit?: ValueUnit;
  onChange: (next: SetStatValue) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const isConditionStat = value.stat === "match_count" || value.stat === "match_ratio";
  const isTargetStat =
    value.stat === "sum" ||
    value.stat === "avg" ||
    value.stat === "max" ||
    value.stat === "min" ||
    value.stat === "share_of_sum";

  const conditionGroup: ConditionGroup = value.condition ?? {
    kind: "group",
    combine: "all",
    items: [
      {
        kind: "compare",
        left: fieldRefOperand("market", "change_pct"),
        comparison: { operator: "gt", threshold: constantOperand(0, "percent"), upper: null },
      },
    ],
  };

  const firstCompare: CompareCondition | null =
    conditionGroup.items[0]?.kind === "compare" ? conditionGroup.items[0] : null;

  const updateFirstCompare = (nextCompare: CompareCondition) => {
    const rest = conditionGroup.items.slice(1);
    onChange({
      ...value,
      condition: {
        ...conditionGroup,
        items: [nextCompare, ...rest],
      },
    });
  };

  return (
    <div className="flex flex-col gap-2 rounded-md border border-border/80 bg-muted/20 p-2">
      <div className="flex flex-col gap-1 text-2xs text-muted-foreground">
        <span className="inline-flex items-center gap-1">
          <span>统计类型</span>
          <HelpTip label="统计类型说明" content={SET_STAT_HINT[value.stat]} />
        </span>
        <SimpleSelect
          ariaLabel={`${prefix}统计类型`}
          value={value.stat}
          options={SET_STAT_OPTIONS}
          onChange={(nextStat) => {
            const next = setStatOperand(nextStat, {
              target: value.target,
              condition: value.condition,
              fallback: value.fallback,
            });
            onChange(next);
          }}
        />
      </div>

      {isTargetStat && (
        <div className="flex flex-col gap-1.5 border-t border-border/60 pt-2">
          <span className="text-2xs font-medium text-muted-foreground">统计目标值</span>
          <ValueSpecEditor
            value={value.target ?? fieldRefOperand("market", "last")}
            formulas={formulas}
            fields={fields}
            ariaPrefix={`${prefix}统计目标`}
            defaultUnit={defaultUnit}
            showFallback={false}
            onChange={(target) => onChange({ ...value, target })}
          />
        </div>
      )}

      {isConditionStat && firstCompare && (
        <div className="flex flex-col gap-2 border-t border-border/60 pt-2">
          <span className="text-2xs font-medium text-muted-foreground">统计条件</span>
          <ValueSpecEditor
            value={firstCompare.left}
            formulas={formulas}
            fields={fields}
            ariaPrefix={`${prefix}条件左值`}
            defaultUnit={defaultUnit}
            showFallback={false}
            onChange={(left) => updateFirstCompare({ ...firstCompare, left })}
          />
          <div className="grid grid-cols-[84px_minmax(0,1fr)] gap-2">
            <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
              比较
              <SimpleSelect
                ariaLabel={`${prefix}条件比较符`}
                value={firstCompare.comparison.operator}
                options={COMPARE_OPS}
                onChange={(operator) =>
                  updateFirstCompare({
                    ...firstCompare,
                    comparison: {
                      ...firstCompare.comparison,
                      operator,
                      upper: operator === "between" ? firstCompare.comparison.upper ?? constantOperand(0) : null,
                    },
                  })
                }
              />
            </label>
            <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
              阈值
              {firstCompare.comparison.threshold.kind === "constant" ? (
                <NumberInput
                  aria-label={`${prefix}条件阈值`}
                  value={toUnitDisplayValue(
                    firstCompare.comparison.threshold.value,
                    firstCompare.comparison.threshold.unit,
                  )}
                  onChange={(display) => {
                    const unit =
                      firstCompare.comparison.threshold.kind === "constant"
                        ? firstCompare.comparison.threshold.unit
                        : "number";
                    updateFirstCompare({
                      ...firstCompare,
                      comparison: {
                        ...firstCompare.comparison,
                        threshold: constantOperand(fromUnitDisplayValue(display, unit), unit),
                      },
                    });
                  }}
                />
              ) : (
                <ValueSpecEditor
                  value={firstCompare.comparison.threshold}
                  formulas={formulas}
                  fields={fields}
                  ariaPrefix={`${prefix}条件阈值`}
                  showFallback={false}
                  onChange={(threshold) =>
                    updateFirstCompare({
                      ...firstCompare,
                      comparison: { ...firstCompare.comparison, threshold },
                    })
                  }
                />
              )}
            </label>
          </div>
        </div>
      )}

      {showFallback && (
        <MissingFallbackEditor
          fallback={value.fallback}
          fields={fields}
          ariaPrefix={ariaPrefix}
          unit={defaultUnit}
          onChange={(fallback) => onChange({ ...value, fallback })}
        />
      )}
    </div>
  );
}

function FieldRefSubEditor({
  value,
  fields,
  ariaPrefix,
  showFallback,
  onChange,
}: {
  value: FieldRefValue;
  fields: readonly AvailableField[];
  ariaPrefix: string;
  showFallback: boolean;
  onChange: (next: FieldRefValue) => void;
}) {
  const matched = fields.find(
    (f) =>
      f.namespace === value.namespace &&
      f.field === value.field &&
      (value.source_node_id ? f.source_node_id === value.source_node_id : true),
  );
  const currentLabel =
    matched?.display_label ??
    FIELD_LABEL_BY_KEY[`${value.namespace}:${value.field}`] ??
    (value.field || "未选字段");
  const supportsSecurity =
    matched?.supports_security_override ?? value.namespace === "market";

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2 rounded-md border border-border-soft bg-inset/50 px-2.5 py-1.5 text-xs">
        <span className="truncate font-medium text-foreground">{currentLabel}</span>
        {matched && (
          <Badge tone="mute" className="h-4 px-1 text-[10px]">
            {CATEGORY_LABEL[matched.category]}
          </Badge>
        )}
      </div>
      <SearchableFieldPicker
        fields={fields}
        mode="select"
        ariaLabel={ariaPrefix ? `${ariaPrefix} 搜索可用字段` : "搜索可用字段"}
        selectedKey={`${value.namespace}:${value.field}:${value.source_node_id ?? ""}`}
        onPick={(picked) =>
          onChange(
            fieldRefOperand(picked.namespace as FieldNamespace, picked.field, {
              source_node_id: picked.namespace === "computed" ? picked.source_node_id ?? null : null,
              security: picked.supports_security_override ? value.security ?? null : null,
              fallback: value.fallback ?? null,
            }),
          )
        }
      />
      {supportsSecurity && (
        <ReferenceSecurityPicker
          security={value.security}
          ariaPrefix={ariaPrefix}
          onChange={(security) => onChange({ ...value, security })}
        />
      )}
      {showFallback && (
        <MissingFallbackEditor
          fallback={value.fallback}
          unit={matched?.unit ?? "number"}
          ariaPrefix={ariaPrefix}
          fields={fields}
          onChange={(fallback) => onChange({ ...value, fallback })}
        />
      )}
    </div>
  );
}

function FormulaOutputSubEditor({
  value,
  formulas,
  fields,
  ariaPrefix,
  allowSignal,
  showFallback,
  defaultUnit,
  onChange,
}: {
  value: FormulaOutputValue;
  formulas: readonly Definition[];
  fields: readonly AvailableField[];
  ariaPrefix: string;
  allowSignal: boolean;
  showFallback: boolean;
  defaultUnit: ValueUnit;
  onChange: (next: FormulaOutputValue) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const selectable = formulas.filter(
    (f) =>
      (!f.archived || f.formula_id === value.use.formula_id) &&
      (allowSignal || f.outputs.some((o) => o.kind === "number") || f.formula_id === value.use.formula_id),
  );
  const def = formulas.find((f) => f.formula_id === value.use.formula_id);
  const outputOptions: [string, string][] = [
    ...(def?.outputs ?? [])
      .filter((o) => allowSignal || o.kind === "number")
      .map((o): [string, string] => [
        o.name,
        o.kind === "signal" ? `${o.name}（信号）` : o.name,
      ]),
    ...(allowSignal ? ([["__signal__", "末尾信号（布尔条件）"]] as [string, string][]) : []),
  ];
  const selectedOutput = value.output ? value.output : "__signal__";

  return (
    <div className="flex flex-col gap-2">
      <div className="grid grid-cols-2 gap-2">
        <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
          公式
          <SimpleSelect
            ariaLabel={`${prefix}选择公式`}
            value={value.use.formula_id}
            placeholder="选择公式"
            options={selectable.map((f): [string, string] => [f.formula_id, f.name])}
            onChange={(formulaId) => {
              const picked = selectable.find((f) => f.formula_id === formulaId);
              if (!picked) return;
              const firstOut = picked.outputs.find((o) => allowSignal || o.kind === "number")?.name ?? "";
              onChange({
                ...value,
                use: {
                  ...value.use,
                  formula_id: formulaId,
                  outputs: firstOut ? [firstOut] : [],
                  parameters: Object.fromEntries(picked.parameters.map((p) => [p.name, p.default])),
                },
                output: firstOut || null,
              });
            }}
          />
        </label>
        <label className="flex flex-col gap-1 text-2xs text-muted-foreground">
          输出
          <SimpleSelect
            ariaLabel={`${prefix}公式输出`}
            value={selectedOutput}
            placeholder="选择输出"
            options={outputOptions}
            onChange={(out) => {
              if (out === "__signal__") {
                onChange({
                  ...value,
                  use: { ...value.use, outputs: [] },
                  output: null,
                });
              } else {
                onChange({
                  ...value,
                  use: { ...value.use, outputs: [out] },
                  output: out,
                });
              }
            }}
          />
        </label>
      </div>
      {def && (
        <FormulaParameterBindings
          def={def}
          use={value.use}
          fields={fields}
          ariaPrefix={ariaPrefix}
          onChange={(nextUse) => onChange({ ...value, use: nextUse })}
        />
      )}
      <ReferenceSecurityPicker
        security={value.security ?? value.use.security}
        ariaPrefix={ariaPrefix}
        onChange={(security) =>
          onChange({
            ...value,
            security,
            use: { ...value.use, security },
          })
        }
      />
      <KlineInputSpecEditor
        spec={value.use.inputs}
        ariaPrefix={ariaPrefix}
        onChange={(inputs) => onChange({ ...value, use: { ...value.use, inputs } })}
      />
      {showFallback && (
        <MissingFallbackEditor
          fallback={value.fallback}
          unit={defaultUnit}
          ariaPrefix={ariaPrefix}
          fields={fields}
          onChange={(fallback) => onChange({ ...value, fallback })}
        />
      )}
    </div>
  );
}
