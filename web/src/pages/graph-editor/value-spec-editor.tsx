import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowUpRight, ChevronRight, Plus, Search, SlidersHorizontal, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { formulaPresetsQueryOptions } from "@/api/queries";
import {
  api,
  type AvailableField,
  type Definition,
  type FieldNamespace,
  type FormulaInputRequirement,
  type InputSpec,
  type Preset,
  type Unit,
  type ValueUnit,
} from "@/api/resources";
import { FormulaEditor, type FormulaEditorHandle } from "@/components/formula-editor";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox, CheckboxGroup } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NumberInput } from "@/components/ui/number-input";
import { fieldLabel, useFieldCatalog } from "@/lib/field-catalog";
import type { ExternalFieldSpec } from "@/lib/formula-language";
import {
  constantOperand,
  defaultInputs,
  expressionOperand,
  fieldRefOperand,
  formulaOperand,
  resolveDefinitionInputRequirement,
  SET_STAT_LABELS,
  setStatOperand,
  type CompareCondition,
  type Comparison,
  type ConditionGroup,
  type FieldRefValue,
  type FormulaOutputValue,
  type FormulaUse,
  type Graph,
  type SetStatKind,
  type SetStatValue,
  type ValueSpec,
} from "@/lib/graph";
import {
  COMPARISON_OP_SIGN,
  fromUnitDisplayValue,
  getReferenceIndices,
  INPUT_ADJUSTMENT_LABEL,
  INPUT_ADJUSTMENT_OPTIONS,
  INPUT_PERIOD_LABEL,
  INPUT_PERIOD_OPTIONS,
  toUnitDisplayValue,
  VALUE_UNIT_LABEL,
  VALUE_UNIT_SUFFIX,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

import {
  Check,
  Field,
  FormulaCombobox,
  HelpTip,
  Segmented,
  Select,
} from "./inspector-primitives";

export { HelpTip };

export interface EditorContext {
  workflowId?: string;
  nodeId?: string;
  graph?: Graph;
  availableFields?: readonly AvailableField[];
  units?: readonly Unit[];
}

const PERIOD_OPTIONS: [InputSpec["period"], string][] = INPUT_PERIOD_OPTIONS.map((o) => [o.value, o.label]);

const ADJUST_OPTIONS: [InputSpec["adjustment"], string][] = INPUT_ADJUSTMENT_OPTIONS.map((o) => [o.value, o.label]);

const CATEGORY_LABEL: Record<AvailableField["category"], string> = {
  computed: "计算",
  market: "行情",
  market_breadth: "市场广度",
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

function toExternalFields(fields: readonly AvailableField[]): ExternalFieldSpec[] {
  return fields.map((f) => ({
    name: f.expression_token,
    label: f.display_label,
    summary: [CATEGORY_LABEL[f.category], f.description].filter(Boolean).join(" · "),
  }));
}

/**
 * 读取当前编辑节点处可用业务字段：在具备 workflowId 与草稿图时由后端 POST /workflows/{id}/fields 统一计算，
 * 未提供 workflowId 时优先使用注入字段列表，否则仅回退静态行情字段（不再在前端重复推导整图字段能力）。
 */
export function useAvailableFields(
  editorContext: EditorContext | undefined,
  fieldIndex?: number | null,
): AvailableField[] {
  const catalog = useFieldCatalog();
  const fallbackFields = useMemo<AvailableField[]>(() => {
    if (editorContext?.availableFields) {
      return [...editorContext.availableFields];
    }
    return [...catalog.fields.market, ...catalog.fields.market_breadth].map((spec) => ({
      ...spec,
      display_label: spec.label,
      disambiguate_source: false,
    }));
  }, [catalog, editorContext?.availableFields]);

  const [remote, setRemote] = useState<{ nodeId: string; fields: AvailableField[] } | null>(null);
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
    const controller = new AbortController();
    Promise.resolve(
      api.listAvailableFields(
        workflowId,
        {
          graph,
          node_id: nodeId,
          query: "",
          field_index: fieldIndex ?? null,
        },
        controller.signal,
      ),
    )
      .then((res) => {
        if (!controller.signal.aborted && res && Array.isArray(res.fields)) {
          setRemote({ nodeId, fields: res.fields });
        }
      })
      .catch(() => {
        // 保留最近一次有效字段或回退静态行情字段，避免编辑抖动
      });
    return () => {
      controller.abort();
    };
  }, [editorContext?.workflowId, editorContext?.nodeId, graphKey, fieldIndex]);

  if (remote && remote.nodeId === editorContext?.nodeId) {
    return remote.fields;
  }
  return fallbackFields;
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
  const [category, setCategory] = useState<"all" | AvailableField["category"]>("all");
  const categories = useMemo(() => {
    const present = new Set(fields.map((f) => f.category));
    return (Object.keys(CATEGORY_LABEL) as AvailableField["category"][]).filter((cat) => present.has(cat));
  }, [fields]);
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return fields.filter((f) => {
      if (category !== "all" && f.category !== category) return false;
      if (!q) return true;
      return [
        f.label,
        f.display_label,
        f.field,
        f.expression_token,
        CATEGORY_LABEL[f.category],
        f.source_label ?? "",
        f.description,
      ]
        .join(" ")
        .toLowerCase()
        .includes(q);
    });
  }, [fields, query, category]);

  return (
    <div className="flex flex-col gap-1.5 rounded-lg border border-border-soft bg-card p-2">
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint" />
        <Input
          aria-label={ariaLabel}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜索中文名称、字段标识或来源…"
          className="h-7 pl-7 text-xs"
        />
      </div>
      {categories.length > 1 && (
        <div role="group" aria-label="可用字段分组筛选" className="flex flex-wrap gap-1">
          <button
            type="button"
            aria-pressed={category === "all"}
            onClick={() => setCategory("all")}
            className={cn(
              "cursor-pointer rounded px-1.5 py-0.5 text-[10px] transition-colors",
              category === "all"
                ? "bg-secondary font-medium text-foreground ring-1 ring-input"
                : "bg-inset text-faint hover:text-foreground",
            )}
          >
            全部
          </button>
          {categories.map((cat) => (
            <button
              key={cat}
              type="button"
              aria-pressed={category === cat}
              onClick={() => setCategory(cat)}
              className={cn(
                "cursor-pointer rounded px-1.5 py-0.5 text-[10px] transition-colors",
                category === cat
                  ? "bg-secondary font-medium text-foreground ring-1 ring-input"
                  : "bg-inset text-faint hover:text-foreground",
              )}
            >
              {CATEGORY_LABEL[cat]}
            </button>
          ))}
        </div>
      )}
      <div className="max-h-40 divide-y divide-border-soft/60 overflow-y-auto">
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

/**
 * 统一内联表达式编辑器：复用通用 FormulaEditor（语法着色、函数签名、上下文可用字段补全与轻量诊断），
 * 并提供「插入字段」快捷面板。
 */
export function InlineExpressionEditor({
  value,
  fields,
  ariaLabel,
  searchAriaLabel,
  placeholder = "例如：最新价 / 五日均线 - 1 或 涨跌幅 >= 5%",
  label = "表达式",
  tip = "支持 20% 比例写法、通达信函数如 MA(C,5) 及 COALESCE；按 Ctrl+空格 补全函数与可用字段。",
  minLines = 2,
  onChange,
}: {
  value: string;
  fields: readonly AvailableField[];
  ariaLabel: string;
  searchAriaLabel?: string;
  placeholder?: string;
  label?: string;
  tip?: string;
  minLines?: number;
  onChange: (next: string) => void;
}) {
  const [pickerOpen, setPickerOpen] = useState(false);
  const editorRef = useRef<FormulaEditorHandle | null>(null);
  const externalFields = useMemo(() => toExternalFields(fields), [fields]);

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex min-w-0 items-center gap-1 text-2xs font-medium text-muted-foreground">
          <span className="truncate">{label}</span>
          {tip && <HelpTip label={`${label}语法说明`} content={tip} />}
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
      <FormulaEditor
        editorRef={editorRef}
        mode="expression"
        compact
        minLines={minLines}
        value={value}
        externalFields={externalFields}
        ariaLabel={ariaLabel}
        placeholder={placeholder}
        onChange={onChange}
      />
      {pickerOpen && (
        <SearchableFieldPicker
          fields={fields}
          mode="insert"
          ariaLabel={searchAriaLabel ?? `${ariaLabel} 搜索待插入字段`}
          onPick={(picked) => {
            editorRef.current?.insertSnippet(picked.expression_token);
            setPickerOpen(false);
          }}
        />
      )}
    </div>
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
  useFieldCatalog();
  const referenceIndices = getReferenceIndices();
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const currentKey = security ? `${security.market}.${security.code}` : "__current__";
  const matchedPreset = referenceIndices.find((idx) => `${idx.market}.${idx.code}` === currentKey);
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
      <CollapsibleTrigger className="flex w-full cursor-pointer items-center gap-1.5 px-2.5 py-2 text-left text-2xs text-muted-foreground transition-colors select-none hover:bg-overlay/[.03] hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none">
        <ChevronRight className="size-3 shrink-0 transition-transform group-data-open:rotate-90" />
        <span className="font-medium">参考证券</span>
        <span className="ml-auto truncate rounded bg-card px-1.5 py-0.5 font-mono text-2xs text-faint">
          {summary}
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-2 border-t border-border-soft bg-card p-2.5">
        <Field
          label="参考证券 / 指数"
          aside={
            security && (
              <button
                type="button"
                onClick={() => {
                  setCustomOpen(false);
                  onChange(null);
                }}
                className="inline-flex cursor-pointer items-center gap-0.5 font-sans text-2xs text-faint hover:text-foreground"
              >
                <X className="size-3" />
                恢复当前股票
              </button>
            )
          }
        >
          <Select
            ariaLabel={`${prefix}参考证券`}
            value={selectValue}
            options={[
              ["__current__", "当前股票"],
              ...referenceIndices.map((idx): [string, string] => [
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
              const found = referenceIndices.find((idx) => `${idx.market}.${idx.code}` === val);
              if (found) {
                setCustomOpen(false);
                setMarket(found.market);
                setCode(found.code);
                onChange({ market: found.market, code: found.code, name: found.label.split("（")[0] });
              }
            }}
          />
        </Field>
        {customOpen && (
          <div className="grid grid-cols-[76px_minmax(0,1fr)] gap-2">
            <Select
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
              className="font-mono"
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

/** 轻量 K 线输入口径面板（周期、复权、进行中 K 线、窗口根数）；依据后端 input_requirement 自动隐藏或锁定已收盘日线。 */
export function KlineInputSpecEditor({
  spec,
  inputRequirement,
  ariaPrefix = "",
  onChange,
}: {
  spec: InputSpec;
  inputRequirement?: FormulaInputRequirement;
  ariaPrefix?: string;
  onChange: (next: InputSpec) => void;
}) {
  const mode = inputRequirement?.mode ?? "kline";
  if (mode === "none") return null;

  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const periodLabel = INPUT_PERIOD_LABEL[spec.period];
  const adjustLabel = INPUT_ADJUSTMENT_LABEL[spec.adjustment];
  const closedDay = mode === "closed_day";
  const closedDayMismatch = closedDay && (spec.period !== "day" || spec.include_in_progress);

  return (
    <Collapsible className="group overflow-hidden rounded-lg border border-border-soft bg-inset/35">
      <CollapsibleTrigger className="flex w-full cursor-pointer items-center gap-1.5 px-2.5 py-2 text-left text-2xs text-muted-foreground transition-colors select-none hover:bg-overlay/[.03] hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none">
        <ChevronRight className="size-3 shrink-0 transition-transform group-data-open:rotate-90" />
        <SlidersHorizontal aria-hidden className="size-3 shrink-0 text-faint" />
        <span className="font-medium">{closedDay ? "已收盘日线输入" : "K 线输入"}</span>
        <span className="ml-auto flex min-w-0 items-center gap-1 truncate font-mono text-2xs text-faint">
          {closedDay ? (
            <>
              <span className={cn("rounded px-1 py-0.5", closedDayMismatch ? "bg-muted text-body" : "bg-card")}>
                {closedDayMismatch ? `${periodLabel}${spec.include_in_progress ? " · 含当前" : ""}` : "已收盘日线"}
              </span>
              {inputRequirement?.uses_history && <span className="rounded bg-card px-1 py-0.5">{adjustLabel}</span>}
              <span className="rounded bg-card px-1 py-0.5">{spec.window} 根</span>
            </>
          ) : (
            <>
              <span className="rounded bg-card px-1 py-0.5">{periodLabel}</span>
              <span className="rounded bg-card px-1 py-0.5">{adjustLabel}</span>
              <span className="rounded bg-card px-1 py-0.5">
                {spec.window} 根{spec.include_in_progress ? " · 含当前" : ""}
              </span>
            </>
          )}
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-2.5 border-t border-border-soft bg-card p-2.5">
        {closedDayMismatch && (
          <div className="flex items-center justify-between gap-2 rounded-md border border-border-soft bg-muted px-2.5 py-1.5 text-2xs text-body">
            <span>逐日事件仅支持已收盘日线，当前配置保存时会被拒绝。</span>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="h-6 flex-none px-2 text-2xs"
              onClick={() => onChange({ ...spec, period: "day", include_in_progress: false })}
            >
              改为已收盘日线
            </Button>
          </div>
        )}
        <div className="grid grid-cols-2 gap-2">
          <Field label="周期">
            <Select
              ariaLabel={`${prefix}K 线周期`}
              value={spec.period}
              options={closedDay ? [["day", "日线"]] : PERIOD_OPTIONS}
              disabled={closedDay && !closedDayMismatch}
              onChange={(period) =>
                onChange(closedDay ? { ...spec, period, include_in_progress: false } : { ...spec, period })
              }
            />
          </Field>
          <Field label="窗口根数">
            <NumberInput
              aria-label={`${prefix}窗口根数`}
              integer
              value={spec.window}
              onChange={(window) => onChange({ ...spec, window: Math.max(1, Math.trunc(window)) })}
            />
          </Field>
        </div>
        {(!closedDay || inputRequirement?.uses_history) && (
          <Field label="复权">
            <Segmented
              label={`${prefix}复权方式`}
              value={spec.adjustment}
              options={ADJUST_OPTIONS}
              onChange={(adjustment) => onChange({ ...spec, adjustment })}
            />
          </Field>
        )}
        {closedDay ? (
          <p className="text-2xs text-faint">
            逐日事件仅支持已收盘日线，不含未完成的当前 K 线
            {inputRequirement?.uses_dragon_board ? "；龙虎榜最多回看 60 个交易日" : ""}。
          </p>
        ) : (
          <Check
            label="包含未完成的当前 K 线"
            ariaLabel={`${prefix}含进行中 K 线`}
            checked={spec.include_in_progress}
            onChange={(checked) => onChange({ ...spec, include_in_progress: checked })}
          />
        )}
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
  fallback: ValueSpec | null | undefined;
  unit?: ValueUnit;
  ariaPrefix?: string;
  fields: readonly AvailableField[];
  onChange: (next: ValueSpec | null) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const mode: "none" | "constant" | "field" =
    fallback == null
      ? "none"
      : fallback.kind === "constant"
        ? "constant"
        : "field";
  const constVal = fallback?.kind === "constant" ? fallback.value : 0;
  const constUnit = fallback?.kind === "constant" ? fallback.unit : unit;

  const fallbackSummary =
    mode === "none"
      ? "不可计算"
      : mode === "constant"
        ? `固定值 ${toUnitDisplayValue(constVal, constUnit)}${VALUE_UNIT_SUFFIX[constUnit]}`
        : fallback?.kind === "field"
          ? `替代 ${fieldLabel(fallback.namespace, fallback.field) ?? fallback.field}`
          : "替代字段";

  return (
    <Collapsible
      defaultOpen={mode !== "none"}
      className="group overflow-hidden rounded-lg border border-border-soft bg-inset/35"
    >
      <CollapsibleTrigger className="flex w-full cursor-pointer items-center gap-1.5 px-2.5 py-2 text-left text-2xs text-muted-foreground transition-colors select-none hover:bg-overlay/[.03] hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none">
        <ChevronRight className="size-3 shrink-0 transition-transform group-data-open:rotate-90" />
        <span className="font-medium">缺失回退</span>
        <span className="ml-auto truncate rounded bg-card px-1.5 py-0.5 font-mono text-2xs text-faint">
          {fallbackSummary}
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-2 border-t border-border-soft bg-card p-2.5">
        <Field
          label="单股缺失回退"
          tip="仅在单只股票字段缺失时生效，不掩盖公共行情故障。"
        >
          <Select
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
        </Field>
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
        {mode === "field" && fallback?.kind === "field" && (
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

/** 公式参数绑定编辑器：支持参数预设套用，以及每个参数在「固定数值」与「动态字段/内联表达式」间切换。 */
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
  const presetsQuery = useQuery(
    formulaPresetsQueryOptions(
      def.formula_id,
      { offset: 0, limit: 100 },
      { enabled: def.parameters.length > 0 },
    ),
  );
  const presets: Preset[] =
    def.parameters.length > 0 && Array.isArray(presetsQuery.data?.items)
      ? presetsQuery.data.items
      : [];

  if (def.parameters.length === 0) return null;

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/45 p-2.5">
      <span className="text-2xs font-medium text-muted-foreground">公式参数绑定</span>
      {presets.length > 0 && (
        <Field label="参数预设">
          <Select
            ariaLabel={`${prefix}参数预设`}
            value=""
            placeholder="套用参数预设"
            options={presets.map((p) => [p.preset_id, p.name])}
            onChange={(presetId) => {
              const preset = presets.find((p) => p.preset_id === presetId);
              if (!preset) return;
              const nextParams: Record<string, ValueSpec> = Object.fromEntries(
                def.parameters.map((p) => [p.name, constantOperand(p.default)]),
              );
              for (const [k, v] of Object.entries(preset.parameters as Record<string, unknown>)) {
                if (typeof v === "number") nextParams[k] = constantOperand(v);
              }
              onChange({ ...use, parameters: nextParams });
            }}
          />
        </Field>
      )}
      {def.parameters.map((p) => {
        const raw = use.parameters[p.name];
        const bindingMode: "number" | "field" | "expression" =
          raw?.kind === "field"
            ? "field"
            : raw?.kind === "expression"
              ? "expression"
              : "number";
        const numericVal = raw?.kind === "constant" ? raw.value : p.default;
        return (
          <div
            key={`${def.formula_id}:${p.name}`}
            className="flex flex-col gap-2 rounded-lg border border-border-soft bg-card p-2.5"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-foreground">
                {p.name}
                <span className="ml-1 font-mono text-2xs font-normal text-faint">
                  ({p.minimum}–{p.maximum})
                </span>
              </span>
              <div className="w-28 shrink-0">
                <Select
                  size="sm"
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
                        parameters: { ...use.parameters, [p.name]: constantOperand(p.default) },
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
                    parameters: { ...use.parameters, [p.name]: constantOperand(v) },
                  })
                }
              />
            )}
            {bindingMode === "field" && raw?.kind === "field" && (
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
            {bindingMode === "expression" && raw?.kind === "expression" && (
              <InlineExpressionEditor
                value={raw.text}
                fields={fields}
                minLines={1}
                label="参数表达式"
                ariaLabel={`${prefix}${p.name} 表达式`}
                searchAriaLabel={`${prefix}${p.name} 搜索待插入字段`}
                placeholder="如 昨收价 * 1.05"
                onChange={(text) =>
                  onChange({
                    ...use,
                    parameters: {
                      ...use.parameters,
                      [p.name]: { ...raw, text },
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
 * 内联表达式（复用 FormulaEditor 与可用字段补全/插入）和公式输出（含动态参数绑定与参考指数）。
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
  units,
  controlFlow = false,
  onAddFormulaOutputs,
  addFormulaOutputsLabel,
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
  units?: readonly Unit[];
  controlFlow?: boolean;
  onAddFormulaOutputs?: (outputs: string[]) => void;
  addFormulaOutputsLabel?: string;
  onChange: (next: ValueSpec) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";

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
        const out = firstDef.outputs.find((o) => allowSignal || o.kind === "number")?.name ?? "";
        const req = resolveDefinitionInputRequirement(firstDef, out ? [out] : undefined);
        const baseInputs = defaultInputs();
        onChange(
          formulaOperand(
            {
              formula_id: firstDef.formula_id,
              outputs: out ? [out] : [],
              parameters: Object.fromEntries(firstDef.parameters.map((p) => [p.name, constantOperand(p.default)])),
              inputs: req.mode === "closed_day" ? { ...baseInputs, period: "day", include_in_progress: false } : baseInputs,
            },
            out || null,
          ),
        );
      } else {
        onChange(formulaOperand());
      }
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
    <div className="flex flex-col gap-2.5">
      {kindOptions.length > 1 && (
        <Field label="值来源">
          <Select
            ariaLabel={`${prefix}值来源`}
            value={value.kind}
            options={kindOptions}
            onChange={switchKind}
          />
        </Field>
      )}

      {value.kind === "constant" && (
        <div className={cn("grid gap-2", !lockUnit && "grid-cols-[minmax(0,1fr)_108px]")}>
          <Field
            label="数值"
            tip={value.unit === "percent" ? "直接输入百分数，例如 20 表示 20%。" : undefined}
          >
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
          </Field>
          {!lockUnit && (
            <Field label="单位">
              <Select
                ariaLabel={`${prefix}单位`}
                value={value.unit}
                options={UNIT_OPTIONS}
                onChange={(unit) => onChange({ ...value, unit })}
              />
            </Field>
          )}
        </div>
      )}

      {value.kind === "field" && (
        <FieldRefSubEditor
          value={value}
          fields={fields}
          ariaPrefix={ariaPrefix}
          showFallback={showFallback}
          units={units}
          controlFlow={controlFlow}
          onChange={onChange}
        />
      )}

      {value.kind === "expression" && (
        <div className="flex flex-col gap-2">
          <InlineExpressionEditor
            value={value.text}
            fields={fields}
            ariaLabel={`${prefix}表达式`}
            searchAriaLabel={`${prefix}搜索待插入字段`}
            onChange={(text) => onChange({ ...value, text })}
          />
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
          onAddOutputs={onAddFormulaOutputs}
          addLabel={addFormulaOutputsLabel}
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

const COMPARE_OPS: [Comparison["operator"], string][] = (
  ["gt", "ge", "lt", "le", "eq", "ne", "between"] as const
).map((op) => [op, op === "between" ? "区间" : COMPARISON_OP_SIGN[op]]);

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
    <div className="flex flex-col gap-2.5 rounded-lg border border-border-soft bg-inset/45 p-2.5">
      <Field label="统计类型" tip={SET_STAT_HINT[value.stat]}>
        <Select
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
      </Field>

      {isTargetStat && (
        <div className="flex flex-col gap-2 border-t border-border-soft pt-2.5">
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
        <div className="flex flex-col gap-2 border-t border-border-soft pt-2.5">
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
            <Field label="比较">
              <Select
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
            </Field>
            <Field label="阈值">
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
            </Field>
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
  units,
  controlFlow = false,
  onChange,
}: {
  value: FieldRefValue;
  fields: readonly AvailableField[];
  ariaPrefix: string;
  showFallback: boolean;
  units?: readonly Unit[];
  controlFlow?: boolean;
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
    fieldLabel(value.namespace, value.field) ??
    (value.field || "未选字段");
  const supportsSecurity =
    matched?.supports_security_override ?? value.namespace === "market";
  const activeUnits = (units ?? []).filter((u) => !u.archived);
  const showUnitPicker =
    value.namespace === "unit" && (controlFlow || value.unit_scope === "fixed" || activeUnits.length > 0);
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";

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
        onPick={(picked) => {
          const isUnit = picked.namespace === "unit";
          const nextScope: FieldRefValue["unit_scope"] =
            isUnit && controlFlow ? "fixed" : isUnit ? value.unit_scope ?? "current" : "current";
          const nextUnitId =
            nextScope === "fixed"
              ? value.unit_id ?? activeUnits[0]?.unit_id ?? ""
              : null;
          onChange(
            fieldRefOperand(picked.namespace as FieldNamespace, picked.field, {
              source_node_id: picked.namespace === "computed" ? picked.source_node_id ?? null : null,
              security: picked.supports_security_override ? value.security ?? null : null,
              unit_scope: nextScope,
              unit_id: nextUnitId,
              fallback: value.fallback ?? null,
            }),
          );
        }}
      />
      {showUnitPicker && (
        <div className="flex flex-col gap-1.5 rounded-lg border border-border-soft bg-inset/40 p-2">
          {!controlFlow && (
            <Field label="单元作用域">
              <Segmented<"current" | "fixed">
                label={`${prefix}单元作用域`}
                value={value.unit_scope}
                options={[
                  ["current", "当前归属单元"],
                  ["fixed", "指定交易单元"],
                ]}
                onChange={(unit_scope) =>
                  onChange({
                    ...value,
                    unit_scope,
                    unit_id: unit_scope === "fixed" ? value.unit_id ?? activeUnits[0]?.unit_id ?? "" : null,
                  })
                }
              />
            </Field>
          )}
          {(controlFlow || value.unit_scope === "fixed") && (
            <Field label="目标交易单元">
              <Select
                ariaLabel={`${prefix}目标交易单元`}
                value={value.unit_id ?? ""}
                placeholder="选择交易单元"
                options={activeUnits.map((u): [string, string] => [u.unit_id, u.config.name])}
                onChange={(unit_id) => onChange({ ...value, unit_scope: "fixed", unit_id })}
              />
            </Field>
          )}
        </div>
      )}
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
  onAddOutputs,
  addLabel,
  onChange,
}: {
  value: FormulaOutputValue;
  formulas: readonly Definition[];
  fields: readonly AvailableField[];
  ariaPrefix: string;
  allowSignal: boolean;
  showFallback: boolean;
  defaultUnit: ValueUnit;
  onAddOutputs?: (outputs: string[]) => void;
  addLabel?: string;
  onChange: (next: FormulaOutputValue) => void;
}) {
  const prefix = ariaPrefix ? `${ariaPrefix} ` : "";
  const [pickedOther, setPickedOther] = useState<string[]>([]);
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
    ...(allowSignal && (!def || def.outputs.length === 0)
      ? ([["__signal__", "末尾信号（布尔条件）"]] as [string, string][])
      : []),
  ];
  const selectedOutput = value.output ? value.output : "__signal__";
  const inputReq = useMemo(
    () =>
      def
        ? resolveDefinitionInputRequirement(
            def,
            def.outputs.length > 0 && value.use.outputs.length > 0 ? value.use.outputs : undefined,
          )
        : undefined,
    [def, value.use.outputs],
  );
  const inputsFor = (d: Definition | undefined, outputs: readonly string[]): InputSpec => {
    if (!d) return value.use.inputs;
    const req = resolveDefinitionInputRequirement(d, d.outputs.length > 0 && outputs.length > 0 ? outputs : undefined);
    if (req.mode === "closed_day") {
      return { ...value.use.inputs, period: "day", include_in_progress: false };
    }
    return value.use.inputs;
  };
  const otherOutputs = (def?.outputs ?? []).filter(
    (o) => (allowSignal || o.kind === "number") && !value.use.outputs.includes(o.name),
  );

  return (
    <div className="flex flex-col gap-2.5">
      <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,0.8fr)] gap-2">
        <Field
          label="公式"
          aside={
            def && (
              <Link
                to="/formulas/$formulaId"
                params={{ formulaId: def.formula_id }}
                className="inline-flex items-center gap-0.5 font-normal text-foreground hover:underline"
              >
                打开公式
                <ArrowUpRight className="size-3" />
              </Link>
            )
          }
        >
          <FormulaCombobox
            ariaLabel={`${prefix}选择公式`}
            value={value.use.formula_id}
            placeholder="选择公式"
            formulas={selectable}
            onChange={(formulaId) => {
              const picked = selectable.find((f) => f.formula_id === formulaId);
              if (!picked) return;
              const firstOut = picked.outputs.find((o) => allowSignal || o.kind === "number")?.name ?? "";
              const nextOutputs = firstOut ? [firstOut] : [];
              setPickedOther([]);
              onChange({
                ...value,
                use: {
                  ...value.use,
                  formula_id: formulaId,
                  outputs: nextOutputs,
                  parameters: Object.fromEntries(picked.parameters.map((p) => [p.name, constantOperand(p.default)])),
                  inputs: inputsFor(picked, nextOutputs),
                },
                output: firstOut || null,
              });
            }}
          />
        </Field>
        <Field label="输出">
          <Select
            ariaLabel={`${prefix}公式输出`}
            value={selectedOutput}
            placeholder="选择输出"
            options={outputOptions}
            onChange={(out) => {
              if (out === "__signal__") {
                onChange({
                  ...value,
                  use: { ...value.use, outputs: [], inputs: inputsFor(def, []) },
                  output: null,
                });
              } else {
                onChange({
                  ...value,
                  use: { ...value.use, outputs: [out], inputs: inputsFor(def, [out]) },
                  output: out,
                });
              }
            }}
          />
        </Field>
      </div>
      {onAddOutputs && (def?.outputs.length ?? 0) > 1 && otherOutputs.length > 0 && (
        <div className="flex flex-col gap-2 rounded-lg border border-dashed border-border-soft bg-inset/45 p-2.5">
          <span className="text-2xs text-muted-foreground">
            同一公式的其他输出，勾选后一次性追加为新{addLabel ?? "项"}
          </span>
          <CheckboxGroup
            aria-label="追加输出"
            className="flex flex-wrap gap-1.5"
            value={pickedOther}
            onValueChange={setPickedOther}
          >
            {otherOutputs.map((o) => (
              <Label
                key={o.name}
                className="flex cursor-pointer items-center gap-1.5 rounded-md border border-border-soft bg-card px-2 py-1 text-2xs font-normal"
              >
                <Checkbox value={o.name} className="size-3.5" />
                <span className="font-mono text-foreground">{o.name}</span>
              </Label>
            ))}
          </CheckboxGroup>
          <Button
            size="sm"
            variant="ghost"
            className="w-full border-dashed border-input bg-card hover:border-foreground/35 hover:bg-accent/55 hover:text-foreground"
            disabled={!pickedOther.length}
            onClick={() => {
              onAddOutputs(pickedOther);
              setPickedOther([]);
            }}
          >
            <Plus />
            追加为新{addLabel ?? "项"}
            {pickedOther.length > 0 ? `（${pickedOther.length}）` : ""}
          </Button>
        </div>
      )}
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
        security={value.use.security}
        ariaPrefix={ariaPrefix}
        onChange={(security) =>
          onChange({
            ...value,
            use: { ...value.use, security },
          })
        }
      />
      <KlineInputSpecEditor
        spec={value.use.inputs}
        inputRequirement={inputReq}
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
