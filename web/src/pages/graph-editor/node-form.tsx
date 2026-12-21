/**
 * 节点配置表单：按节点种类编辑草稿配置。合法性由 lib/graph 的本地校验与后端校验判定，这里只约束可选值。
 *
 * 版式约定：按语义分组为卡片区块，顶栏展示实时规则摘要；
 * 两三个互斥选项用分段切换，多选项用统一样式下拉框；不常改的 K 线输入折叠为一行摘要胶囊。
 */
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpRight,
  ChevronRight,
  Clock,
  Copy,
  GripVertical,
  Plus,
  RotateCcw,
  SlidersHorizontal,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { Link } from "@tanstack/react-router";
import { api, type Definition, type Preset, type StrategyGroup, type Unit, type Watchlist } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Checkbox, CheckboxGroup } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  Combobox,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxInput,
  ComboboxInputGroup,
  ComboboxItem,
  ComboboxList,
  ComboboxTrigger,
} from "@/components/ui/combobox";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NumberInput } from "@/components/ui/number-input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Select as SelectPrimitive,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Tip } from "@/components/ui/tooltip";
import { yuan } from "@/lib/format";
import { formulaInputRequirement } from "@/lib/formula-language";
import {
  ENTRY_DURATIONS,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  constantOperand,
  defaultComparison,
  defaultConfirmation,
  defaultPricing,
  defaultRule,
  defaultSizingForMode,
  defaultTradeSizing,
  emptyCompareCondition,
  emptyCondition,
  emptyConditionGroup,
  emptyUse,
  expressionOperand,
  fieldOperand,
  fieldRefOperand,
  formulaOperand,
  isScalarFieldRef,
  isSignalOperand,
  isSignalOutput,
  marketForCode,
  scalarOperand,
  setStatOperand,
  signalComparison,
  signalComparisonValue,
  sortTermValue,
  tradeSizingValue,
  type Comparison,
  type ConfirmationRule,
  type FormulaUse,
  type InputSpec,
  type NodeConfig,
  type NumericOperand,
  type PassMode,
  type TradeAction,
  type TradeRule,
  type TradeSizing,
  type ValueSpec,
  type ValueUnit,
} from "@/lib/graph";
import {
  fromUnitDisplayValue,
  pricingOffsetLabel,
  TRADING_SESSIONS,
  sessionsText,
  toUnitDisplayValue,
  VALUE_UNIT_LABEL,
  VALUE_UNIT_SUFFIX,
} from "@/lib/labels";
import {
  addRouteRule,
  comparisonText,
  conditionSummary,
  confirmationSummary,
  diagnoseRouteRules,
  ROUTE_MODES,
  duplicateRouteRule,
  formulaText,
  operandText,
  renameRouteRule,
  reorderRouteRules,
  ruleSummary,
  syncRuleAutoName,
  unavailableScalarsInCondition,
  unavailableScalarsLabel,
  type RouteRuleDiagnostic,
} from "@/lib/route-rules";
import {
  encodeSourceRef,
  formatSourceRefLabel,
  parseSourceRef,
  resolveSourceRef,
  sourceSelectorGroups,
} from "@/lib/source-catalog";
import { ComputeForm } from "./compute-form";
import {
  FormulaParameterBindings,
  HelpTip,
  ReferenceSecurityPicker,
  SearchableFieldPicker,
  SetStatSubEditor,
  useAvailableFields,
  ValueSpecEditor,
  type EditorContext,
} from "./value-spec-editor";
import { cn } from "@/lib/utils";

export interface Catalog {
  strategies: StrategyGroup[];
  units: Unit[];
  formulas: Definition[];
  watchlists?: Watchlist[];
}

type Of<K extends NodeConfig["kind"]> = Extract<NodeConfig, { kind: K }>;
type RouteRuleCfg = Of<"route">["rules"][number];
type GroupCfg = RouteRuleCfg["condition"];
type CondNode = GroupCfg["items"][number];
type Pricing = TradeRule["pricing"];
type Mode = Pricing["mode"];

const OPS: [Comparison["operator"], string][] = [
  ["gt", "大于 (>)"],
  ["ge", "大于等于 (≥)"],
  ["lt", "小于 (<)"],
  ["le", "小于等于 (≤)"],
  ["eq", "等于 (=)"],
  ["ne", "不等于 (≠)"],
  ["between", "介于 [下限, 上限]"],
];

const MODES: [Mode, string][] = [
  ["counterparty", "对手盘口"],
  ["same_side", "同侧盘口"],
  ["bid", "买盘档位"],
  ["ask", "卖盘档位"],
  ["last", "最新价"],
  ["previous_close", "昨收价"],
  ["open", "开盘价"],
  ["upper_limit", "涨停价"],
  ["lower_limit", "跌停价"],
  ["fixed", "固定价格"],
  ["field", "引用字段"],
  ["formula", "公式定价"],
];

const PERIODS: [InputSpec["period"], string][] = [
  ["day", "日线"],
  ["1m", "1 分钟"],
  ["5m", "5 分钟"],
  ["15m", "15 分钟"],
  ["30m", "30 分钟"],
  ["60m", "60 分钟"],
];

const ADJUST: [InputSpec["adjustment"], string][] = [
  ["none", "不复权"],
  ["forward", "前复权"],
  ["backward", "后复权"],
];

const nameOf = <T extends string>(list: [T, string][], v: T) =>
  list.find(([k]) => k === v)?.[1] ?? v;

function uniqueSignalOutput(def: Definition | undefined) {
  const signals = def?.outputs.filter((output) => output.kind === "signal");
  return signals?.length === 1 ? signals[0] : undefined;
}

function defaultComparisonFor(def: Definition | undefined, outputName: string): Comparison {
  return isSignalOutput(def, outputName) ? signalComparison(true) : defaultComparison();
}

/** 删除第 i 项后，展开项下标的去向。 */
const shiftOpen = (open: number | null, i: number) =>
  open === null || open < i ? open : open === i ? null : open - 1;


export function Field({
  label,
  aside,
  tip,
  hint,
  className,
  children,
}: {
  label: string;
  aside?: ReactNode;
  tip?: ReactNode;
  hint?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn("flex min-w-0 flex-col gap-1", className)}>
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex min-w-0 items-center gap-1 text-2xs font-medium text-muted-foreground">
          <span className="truncate">{label}</span>
          {tip && <HelpTip content={tip} label={`${label}说明`} />}
        </span>
        {aside && <span className="truncate font-mono text-2xs text-faint">{aside}</span>}
      </div>
      {children}
      {hint && <span className="text-2xs leading-snug text-faint">{hint}</span>}
    </div>
  );
}

export function Select<T extends string>({
  value,
  options,
  onChange,
  placeholder,
  disabled,
  ariaLabel,
}: {
  value: T | "";
  options: [T, string][];
  onChange: (v: T) => void;
  ariaLabel?: string;
  placeholder?: string;
  disabled?: boolean;
}) {
  const items = [
    ...(value && !options.some(([v]) => v === value)
      ? [{ value, label: `${value}（不可用）` }]
      : []),
    ...options.map(([v, label]) => ({ value: v, label })),
  ];
  return (
    <SelectPrimitive<T>
      value={value || null}
      items={items}
      disabled={disabled}
      onValueChange={(next) => {
        if (next != null) onChange(next);
      }}
    >
      <SelectTrigger aria-label={ariaLabel} className="bg-card">
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        <SelectGroup>
          {items.map(({ value: v, label }) => (
            <SelectItem key={v} value={v}>
              {label}
            </SelectItem>
          ))}
        </SelectGroup>
      </SelectContent>
    </SelectPrimitive>
  );
}

/** 互斥小选项（基于 Base UI RadioGroup）：圆角滑槽 + 卡片高光态，支持方向键漫游。 */
export function Segmented<T extends string>({
  value,
  options,
  onChange,
  disabled,
  label,
}: {
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
  disabled?: boolean;
  label?: string;
}) {
  return (
    <RadioGroup
      aria-label={label}
      value={value}
      disabled={disabled}
      onValueChange={onChange}
      className="grid h-8 min-w-0 auto-cols-fr grid-flow-col gap-0.5 rounded-lg bg-overlay/[.06] p-0.5"
    >
      {options.map(([v, text]) => (
        <RadioGroupItem
          key={v}
          value={v}
          className="flex min-w-0 items-center justify-center rounded-md px-2 text-2xs text-muted-foreground transition-colors hover:text-foreground data-checked:bg-card data-checked:font-medium data-checked:text-foreground data-checked:shadow-xs data-checked:ring-1 data-checked:ring-border"
        >
          <span className="truncate">{text}</span>
        </RadioGroupItem>
      ))}
    </RadioGroup>
  );
}

function Check({
  label,
  checked,
  onChange,
  disabled,
}: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <Label className="flex cursor-pointer items-center gap-2 text-xs font-normal text-body has-disabled:opacity-45">
      <Checkbox
        className="size-3.5"
        checked={checked}
        disabled={disabled}
        onCheckedChange={onChange}
      />
      {label}
    </Label>
  );
}

function OutputOptions({ outputs }: { outputs: Definition["outputs"] }) {
  return outputs.map(({ name, kind }) => (
    <Label
      key={name}
      className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border-soft bg-card px-2.5 py-1 text-xs font-normal text-body transition-colors hover:border-input has-data-checked:border-primary/40 has-data-checked:bg-primary/10 has-data-checked:font-medium has-data-checked:text-foreground"
    >
      <Checkbox className="size-3.5" value={name} />
      {kind === "signal" ? `${name} · 信号` : name}
    </Label>
  ));
}

/** 分组信息卡片：清晰界定配置块，标题右侧附带当前配置的实时摘要胶囊。 */
function Section({
  title,
  aside,
  tip,
  children,
}: {
  title: string;
  aside?: ReactNode;
  tip?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-2.5 rounded-xl border border-border-soft bg-inset/45 p-3">
      <div className="flex min-w-0 items-center gap-1.5">
        <h4 className="shrink-0 text-xs font-semibold text-foreground">{title}</h4>
        {tip && <HelpTip content={tip} label={`${title}说明`} />}
        {aside && (
          <span className="ml-auto max-w-[65%] truncate rounded-md border border-border-soft bg-card px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
            {aside}
          </span>
        )}
      </div>
      {children}
    </section>
  );
}

/** 统一折叠区块：默认收起低频/高级设置，头部右侧展示非默认摘要。 */
function CollapsibleSection({
  title,
  summary,
  open,
  defaultOpen = false,
  onOpenChange,
  triggerAriaLabel,
  children,
}: {
  title: string;
  summary?: ReactNode;
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  triggerAriaLabel?: string;
  children: ReactNode;
}) {
  return (
    <Collapsible
      open={open}
      defaultOpen={defaultOpen}
      onOpenChange={onOpenChange}
      className="group overflow-hidden rounded-xl border border-border-soft bg-inset/35"
    >
      <CollapsibleTrigger
        aria-label={triggerAriaLabel}
        className="flex w-full cursor-pointer items-center justify-between gap-2 px-3 py-2.5 text-left text-xs font-medium text-foreground transition-colors select-none hover:bg-overlay/[.03] focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
      >
        <span className="flex shrink-0 items-center gap-1.5">
          <ChevronRight
            aria-hidden
            className="size-3.5 text-faint transition-transform group-data-open:rotate-90"
          />
          <span>{title}</span>
        </span>
        {summary != null && (
          <span className="min-w-0 truncate font-mono text-2xs font-normal text-muted-foreground tabular-nums">
            {summary}
          </span>
        )}
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-3 border-t border-border-soft bg-card p-3">
        {children}
      </CollapsibleContent>
    </Collapsible>
  );
}

/** 可折叠、可排序、可删除的规则卡片（筛选条件、排序项）：收起时以紧凑胶囊展示完整规则摘要。 */
function Item({
  index,
  title,
  summary,
  warning,
  open,
  onToggle,
  removeLabel,
  onRemove,
  onMoveUp,
  onMoveDown,
  children,
}: {
  index: number;
  title: string;
  summary: string;
  warning?: string;
  open: boolean;
  onToggle: () => void;
  removeLabel: string;
  onRemove?: () => void;
  onMoveUp?: () => void;
  onMoveDown?: () => void;
  children: ReactNode;
}) {
  return (
    <Collapsible
      open={open}
      onOpenChange={onToggle}
      className={cn(
        "overflow-hidden rounded-xl border transition-colors",
        warning
          ? "border-destructive/55 bg-card"
          : open
            ? "border-primary/35 bg-card shadow-xs ring-1 ring-primary/10"
            : "border-border-soft bg-card/70 hover:border-input hover:bg-card",
      )}
    >
      <div className={cn("flex min-h-9 items-center gap-1 pr-1.5", open && "bg-inset/40")}>
        <CollapsibleTrigger className="flex min-h-9 min-w-0 flex-1 cursor-pointer items-center gap-2 pl-2.5 text-left focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none">
          <ChevronRight
            className={cn(
              "size-3.5 shrink-0 text-faint transition-transform",
              open && "rotate-90 text-foreground",
            )}
          />
          <span
            className={cn(
              "grid size-5 shrink-0 place-items-center rounded-md font-mono text-2xs font-semibold",
              open ? "bg-primary/14 text-foreground" : "bg-overlay/[.06] text-muted-foreground",
            )}
          >
            {index + 1}
            </span>
            <span className="shrink-0 text-xs font-medium text-foreground">{title}</span>
            {warning && (
              <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-2xs font-medium text-fail-fg">
                {warning}
              </span>
            )}
            {!open && (
              <Tip content={summary}>
                <span className="min-w-0 truncate rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
                  {summary}
                </span>
              </Tip>
            )}
        </CollapsibleTrigger>
        <div className="ml-auto flex shrink-0 items-center gap-0.5">
          {onMoveUp && (
            <Tip content="上移优先级">
              <button
                type="button"
                aria-label={`上移${title}`}
                className="grid size-6 place-items-center rounded-md text-faint hover:bg-overlay/[.06] hover:text-foreground"
                onClick={onMoveUp}
              >
                <ArrowUp className="size-3" />
              </button>
            </Tip>
          )}
          {onMoveDown && (
            <Tip content="下移优先级">
              <button
                type="button"
                aria-label={`下移${title}`}
                className="grid size-6 place-items-center rounded-md text-faint hover:bg-overlay/[.06] hover:text-foreground"
                onClick={onMoveDown}
              >
                <ArrowDown className="size-3" />
              </button>
            </Tip>
          )}
          {onRemove && (
            <Tip content={removeLabel}>
              <button
                type="button"
                aria-label={removeLabel}
                className="grid size-6 place-items-center rounded-md text-faint hover:bg-accent hover:text-fail-fg focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none"
                onClick={onRemove}
              >
                <Trash2 className="size-3.5" />
              </button>
            </Tip>
          )}
        </div>
      </div>
      <CollapsibleContent className="flex flex-col gap-3 border-t border-border-soft p-3">
        {children}
      </CollapsibleContent>
    </Collapsible>
  );
}

function AddButtonRow({
  children,
  stickyAtPanelBottom = true,
}: {
  children: ReactNode;
  stickyAtPanelBottom?: boolean;
}) {
  return (
    <div
      className={cn(
        "grid auto-cols-fr grid-flow-col gap-2",
        stickyAtPanelBottom && "sticky -bottom-3.5 z-10 -mx-4 -mb-3.5 bg-gradient-to-t from-background via-background to-transparent px-4 pt-2 pb-3.5",
      )}
    >
      {children}
    </div>
  );
}

function AddButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <Button
      size="sm"
      variant="ghost"
      className="w-full rounded-lg border-dashed border-input bg-card hover:border-foreground/35 hover:bg-accent/55 hover:text-foreground"
      onClick={onClick}
    >
      <Plus />
      {children}
    </Button>
  );
}

function Empty({ children }: { children: ReactNode }) {
  return (
    <p className="rounded-xl border border-dashed border-border-soft bg-inset/30 px-3 py-4 text-center text-2xs text-faint">
      {children}
    </p>
  );
}

function ClockField({
  label,
  value,
  change,
  compact = false,
}: {
  label: string;
  value: string;
  change: (value: string) => void;
  compact?: boolean;
}) {
  const input = (
    <Input
      aria-label={label}
      type="time"
      step="1"
      className="font-mono"
      value={value}
      onChange={(e) => change(e.target.value.length === 5 ? e.target.value + ":00" : e.target.value)}
    />
  );
  return compact ? input : <Field label={label}>{input}</Field>;
}

const ORDER_EVENT_KIND_OPTIONS: [
  Extract<Of<"trigger">["schedule"], { mode: "order_event" }>["event_kind"],
  string,
][] = [
  ["each_fill", "每笔成交"],
  ["first_fill", "首次成交"],
  ["all_filled", "全部成交"],
  ["cancelled_remainder", "已撤余量"],
  ["rejected_or_unsent", "拒单或确认未发送"],
  ["any_terminal", "任意终结"],
];

function scheduleSummary(schedule: Of<"trigger">["schedule"]): string {
  switch (schedule.mode) {
    case "manual":
      return "仅手动";
    case "daily": {
      const unique = [...new Set(schedule.times.map((t) => t.trim()).filter(Boolean))].sort();
      if (unique.length === 0) return "每日 未设";
      if (unique.length === 1) return `每日 ${unique[0]}`;
      return `每日 ${unique[0]} 等 ${unique.length} 时刻`;
    }
    case "interval":
      return `每 ${schedule.seconds || "?"}s · ${schedule.windows.length} 个窗口`;
    case "watchlist_event":
      return `股票池${schedule.change === "joined" ? "加入" : "移出"}`;
    case "order_event": {
      const label = ORDER_EVENT_KIND_OPTIONS.find(([k]) => k === schedule.event_kind)?.[1] ?? schedule.event_kind;
      return `委托·${label}`;
    }
  }
}

function ScheduleForm({
  schedule,
  change,
  catalog,
  editorContext,
}: {
  schedule: Of<"trigger">["schedule"];
  change: (schedule: Of<"trigger">["schedule"]) => void;
  catalog: Catalog;
  editorContext?: EditorContext;
}) {
  const watchlists = catalog.watchlists ?? [];
  const activeUnits = catalog.units.filter((u) => !u.archived);
  const tradeNodes = (editorContext?.graph?.nodes ?? []).filter((n) => n.config.kind === "trade");
  return (
    <Section title="触发调度" aside={scheduleSummary(schedule)}>
      <Field label="调度模式">
        <Select
          ariaLabel="调度模式"
          value={schedule.mode}
          options={[
            ["manual", "仅手动"],
            ["daily", "交易日指定时刻"],
            ["interval", "交易日窗口内固定间隔"],
            ["watchlist_event", "股票池变化事件"],
            ["order_event", "委托事件"],
          ]}
          onChange={(mode) => {
            switch (mode) {
              case "manual":
                change({ mode: "manual" });
                break;
              case "daily":
                change({ mode: "daily", times: ["09:30:00"] });
                break;
              case "interval":
                change({
                  mode: "interval",
                  seconds: 30,
                  windows: [
                    { start: "09:30:00", end: "11:30:00" },
                    { start: "13:00:00", end: "15:00:00" },
                  ],
                });
                break;
              case "watchlist_event":
                change({
                  mode: "watchlist_event",
                  watchlist_id: watchlists[0]?.watchlist_id ?? "",
                  change: "joined",
                });
                break;
              case "order_event":
                change({
                  mode: "order_event",
                  event_kind: "each_fill",
                  scope: "current_workflow",
                  node_ids: [],
                  unit_ids: [],
                  side: null,
                });
                break;
            }
          }}
        />
      </Field>

      {schedule.mode === "daily" && (
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="flex items-center gap-1 text-2xs font-medium text-muted-foreground">
              <Clock aria-hidden className="size-3 text-faint" />
              每日指定时刻（北京时间）
            </span>
            <Button
              size="sm"
              variant="ghost"
              className="h-6 px-2"
              onClick={() => {
                const candidate = schedule.times.includes("14:50:00") ? "09:30:00" : "14:50:00";
                change({ ...schedule, times: [...schedule.times, candidate] });
              }}
            >
              <Plus />
              添加时刻
            </Button>
          </div>
          <div className="flex flex-col gap-1.5">
            {schedule.times.map((at, index) => (
              <div
                key={index}
                className="flex items-center gap-1.5 rounded-lg border border-border-soft bg-card px-2 py-1.5"
              >
                <span className="w-8 flex-none text-2xs font-mono text-faint">#{index + 1}</span>
                <div className="min-w-0 flex-1">
                  <ClockField
                    compact
                    label={`每日指定时刻 ${index + 1}`}
                    value={at}
                    change={(value) => {
                      const next = schedule.times.map((item, idx) => (idx === index ? value : item));
                      change({ ...schedule, times: next });
                    }}
                  />
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={`删除时刻 ${index + 1}`}
                  disabled={schedule.times.length <= 1}
                  className="size-7 p-0 text-faint hover:text-fail-fg"
                  onClick={() =>
                    change({
                      ...schedule,
                      times: schedule.times.filter((_, idx) => idx !== index),
                    })
                  }
                >
                  <Trash2 className="size-3.5" />
                </Button>
              </div>
            ))}
          </div>
          {new Set(schedule.times).size < schedule.times.length && (
            <p className="text-2xs text-muted-foreground">重复时刻按精确到秒去重，仅触发一次。</p>
          )}
        </div>
      )}

      {schedule.mode === "interval" && (
        <>
          <Field label="间隔秒数" tip="从各窗口开始对齐，结束时刻不触发，不截断已接纳轮次。">
            <div className="w-32">
              <NumberInput
                aria-label="间隔秒数"
                integer
                value={schedule.seconds}
                onChange={(seconds) => change({ ...schedule, seconds })}
              />
            </div>
          </Field>

          <div className="flex flex-col gap-2">
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1 text-2xs font-medium text-muted-foreground">
                <Clock aria-hidden className="size-3 text-faint" />
                运行时间窗口
              </span>
              <Button
                size="sm"
                variant="ghost"
                className="h-6 px-2"
                onClick={() =>
                  change({ ...schedule, windows: [...schedule.windows, { start: "", end: "" }] })
                }
              >
                <Plus />
                添加窗口
              </Button>
            </div>
            <div className="flex flex-col gap-1.5">
              {schedule.windows.map((win, idx) => (
                <div
                  key={idx}
                  className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)_28px] items-center gap-1.5 rounded-lg border border-border-soft bg-card p-1.5"
                >
                  <ClockField
                    compact
                    label={`窗口 ${idx + 1} 开始`}
                    value={win.start}
                    change={(v) =>
                      change({
                        ...schedule,
                        windows: schedule.windows.map((w, i) => (i === idx ? { ...w, start: v } : w)),
                      })
                    }
                  />
                  <span className="text-2xs text-faint">–</span>
                  <ClockField
                    compact
                    label={`窗口 ${idx + 1} 结束`}
                    value={win.end}
                    change={(v) =>
                      change({
                        ...schedule,
                        windows: schedule.windows.map((w, i) => (i === idx ? { ...w, end: v } : w)),
                      })
                    }
                  />
                  <Tip content={schedule.windows.length < 2 ? "至少保留一个窗口" : "删除窗口"}>
                    <button
                      type="button"
                      aria-label="删除窗口"
                      disabled={schedule.windows.length < 2}
                      onClick={() =>
                        change({
                          ...schedule,
                          windows: schedule.windows.filter((_, i) => i !== idx),
                        })
                      }
                      className="grid size-7 place-items-center rounded-md text-faint transition-colors hover:bg-accent hover:text-fail-fg disabled:pointer-events-none disabled:opacity-35"
                    >
                      <Trash2 className="size-3.5" />
                    </button>
                  </Tip>
                </div>
              ))}
            </div>
          </div>
        </>
      )}

      {schedule.mode === "watchlist_event" && (
        <>
          <Field label="监听股票池" tip="手工维护和工作流写入均按实际成员变化触发，仅更新快照不触发。">
            <Select
              ariaLabel="监听股票池"
              value={schedule.watchlist_id}
              placeholder="选择目标股票池"
              options={watchlists.map((w) => [w.watchlist_id, w.name])}
              onChange={(watchlist_id) => change({ ...schedule, watchlist_id })}
            />
          </Field>
          <Field label="变化方向">
            <Segmented
              label="股票池变化方向"
              value={schedule.change}
              options={[
                ["joined", "成员加入"],
                ["removed", "成员移出"],
              ]}
              onChange={(nextChange) => change({ ...schedule, change: nextChange })}
            />
          </Field>
        </>
      )}

      {schedule.mode === "order_event" && (
        <>
          <Field label="委托事件类型" tip="逐笔成交提供本笔价量；终结事件提供累计股数、金额与成交均价。">
            <Select
              ariaLabel="委托事件类型"
              value={schedule.event_kind}
              options={ORDER_EVENT_KIND_OPTIONS}
              onChange={(event_kind) => change({ ...schedule, event_kind })}
            />
          </Field>
          <Field label="监听范围">
            <Segmented
              label="委托监听范围"
              value={schedule.scope ?? "current_workflow"}
              options={[
                ["current_workflow", "本工作流"],
                ["units", "指定交易单元"],
              ]}
              onChange={(scope) =>
                change({
                  ...schedule,
                  scope,
                  node_ids: scope === "units" ? [] : (schedule.node_ids ?? []),
                })
              }
            />
          </Field>
          {(schedule.scope ?? "current_workflow") === "current_workflow" && tradeNodes.length > 0 && (
            <Field label="来源交易节点" tip="不选表示监听本工作流全部交易节点。">
              <div className="flex flex-wrap gap-1.5">
                {tradeNodes.map((tn) => {
                  const selected = (schedule.node_ids ?? []).includes(tn.node_id);
                  const label = tn.name?.trim() || (tn.config.kind === "trade" ? tn.config.action : tn.node_id);
                  return (
                    <button
                      key={tn.node_id}
                      type="button"
                      onClick={() => {
                        const prev = schedule.node_ids ?? [];
                        const next = selected ? prev.filter((id) => id !== tn.node_id) : [...prev, tn.node_id];
                        change({ ...schedule, node_ids: next });
                      }}
                      className={cn(
                        "rounded-md border px-2 py-1 text-2xs transition-colors",
                        selected
                          ? "border-primary bg-primary/10 font-medium text-foreground"
                          : "border-border-soft bg-card text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
            </Field>
          )}
          <Field
            label={(schedule.scope ?? "current_workflow") === "units" ? "监听交易单元" : "交易单元"}
            tip={(schedule.scope ?? "current_workflow") === "units" ? undefined : "不选表示不限交易单元。"}
          >
            <div className="flex flex-wrap gap-1.5">
              {activeUnits.map((u) => {
                const selected = (schedule.unit_ids ?? []).includes(u.unit_id);
                return (
                  <button
                    key={u.unit_id}
                    type="button"
                    onClick={() => {
                      const prev = schedule.unit_ids ?? [];
                      const next = selected ? prev.filter((id) => id !== u.unit_id) : [...prev, u.unit_id];
                      change({ ...schedule, unit_ids: next });
                    }}
                    className={cn(
                      "rounded-md border px-2 py-1 text-2xs transition-colors",
                      selected
                        ? "border-primary bg-primary/10 font-medium text-foreground"
                        : "border-border-soft bg-card text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {u.config.name}
                  </button>
                );
              })}
            </div>
          </Field>
          <Field label="买卖方向筛选">
            <Segmented
              label="委托方向筛选"
              value={schedule.side ?? "all"}
              options={[
                ["all", "全部"],
                ["buy", "仅买入"],
                ["sell", "仅卖出"],
              ]}
              onChange={(val) => change({ ...schedule, side: val === "all" ? null : val })}
            />
          </Field>
        </>
      )}
    </Section>
  );
}


export interface NodeInputBinding {
  edgeId?: string;
  sourceNodeId?: string;
  sourcePortId?: string;
  targetPortId: string;
  label: string;
  targetPortLabel?: string;
}

export interface RouteEditorContext {
  /** 画布点选或外部定位到的条件分流出口端口身份。 */
  focusedPortId?: string;
  /** 面板切换焦点出口时回传给画布高亮。 */
  onFocusPort?: (portId: string) => void;
  /** 各出口端口当前连出的连线数量。 */
  outgoingCountByPort?: ReadonlyMap<string, number>;
  /** 请求删除普通规则（已连接时由编辑器弹确认框；未连接时直接删除并入撤销栈）。 */
  onDeleteRule?: (portId: string) => void;
  /** 本路径上游是否提供可用排序名次。 */
  ranked?: boolean;
  /** 本路径上游是否提供可用排序得分。 */
  scored?: boolean;
  /** 本路径上游是否提供可用来源策略命中数。 */
  hasStrategyHitCount?: boolean;
}

export function NodeForm({
  config,
  onChange,
  catalog,
  inputs,
  connectedOutputPorts,
  routeContext,
  editorContext,
  hasTradePath = true,
}: {
  config: NodeConfig;
  onChange: (c: NodeConfig) => void;
  catalog: Catalog;
  /** 当前连入本节点的端口接线信息，供差集展示被减数与减数。 */
  inputs: NodeInputBinding[];
  /** 当前节点已有出边连接的输出端口身份集合，用于保护已连接的特殊出口不可隐藏。 */
  connectedOutputPorts?: ReadonlySet<string>;
  /** 条件分流节点的画布同步与安全删除上下文。 */
  routeContext?: RouteEditorContext;
  /** 工作流草稿上下文，用于可用字段查询与节点试算。 */
  editorContext?: EditorContext;
  /** 触发入口下游是否连接了交易执行节点；纯选股路径为 false，隐藏计划有效期。 */
  hasTradePath?: boolean;
}) {
  const [deadlinesOpen, setDeadlinesOpen] = useState(false);
  const c = config;
  switch (c.kind) {
    case "trigger": {
      const visibleDurations = hasTradePath
        ? ENTRY_DURATIONS
        : ENTRY_DURATIONS.filter((item) => item.key !== "plan_seconds");
      const deadlineAside = hasTradePath
        ? `${c.run_seconds}s / ${c.result_seconds}s / ${c.plan_seconds}s`
        : `${c.run_seconds}s / ${c.result_seconds}s`;
      return (
        <>
          <ScheduleForm
            schedule={c.schedule}
            change={(schedule) => onChange({ ...c, schedule })}
            catalog={catalog}
            editorContext={editorContext}
          />

          <CollapsibleSection
            title="执行期限"
            summary={deadlineAside}
            open={deadlinesOpen}
            onOpenChange={setDeadlinesOpen}
            triggerAriaLabel="展开或收起执行期限"
          >
            <div className="flex flex-col gap-2">
              {visibleDurations.map(({ key, label, hint }) => (
                <div
                  key={key}
                  className="grid grid-cols-[minmax(0,1fr)_96px] items-center gap-2"
                >
                  <span className="inline-flex min-w-0 items-center gap-1 text-xs font-medium text-foreground">
                    <span className="truncate">{label}</span>
                    <HelpTip content={hint} label={`${label}说明`} />
                  </span>
                  <NumberInput
                    aria-label={`${label}（秒）`}
                    integer
                    className="text-right"
                    value={c[key]}
                    onChange={(v) => onChange({ ...c, [key]: v })}
                  />
                </div>
              ))}
            </div>
          </CollapsibleSection>
        </>
      );
    }
    case "source": {
      const ref = { plugin_id: c.plugin_id, strategy_id: c.strategy_id };
      const encoded = encodeSourceRef(c.plugin_id, c.strategy_id);
      const status = resolveSourceRef(ref, catalog.strategies);
      const groups = sourceSelectorGroups(catalog.strategies);
      const hasOptions = groups.length > 0;
      const staleLabel =
        status.state === "plugin_missing" ||
        status.state === "plugin_unavailable" ||
        status.state === "strategy_missing"
          ? formatSourceRefLabel(ref, catalog.strategies)
          : null;
      return (
        <Section title="选股策略">
          <Field
            label="来源策略"
            hint={
              hasOptions
                ? undefined
                : "尚无可用的选股来源策略，请先在插件管理中启用选股来源插件"
            }
          >
            <SelectPrimitive
              value={encoded || null}
              items={[
                ...(staleLabel && encoded ? [{ value: encoded, label: staleLabel }] : []),
                ...groups.flatMap((g) => g.options.map((opt) => ({ value: opt.value, label: opt.label }))),
              ]}
              disabled={!hasOptions && !staleLabel}
              onValueChange={(value) => {
                if (!value) return;
                const parsed = parseSourceRef(value);
                if (parsed) onChange({ ...c, plugin_id: parsed.plugin_id, strategy_id: parsed.strategy_id });
              }}
            >
              <SelectTrigger aria-label="来源策略">
                <SelectValue placeholder="选择策略" />
              </SelectTrigger>
              <SelectContent>
                {staleLabel && encoded && (
                  <SelectGroup>
                    <SelectLabel>当前引用（不可用）</SelectLabel>
                    <SelectItem value={encoded} disabled>
                      {staleLabel}
                    </SelectItem>
                  </SelectGroup>
                )}
                {groups.map((group) => (
                  <SelectGroup key={group.plugin_id}>
                    <SelectLabel>{group.plugin_name}</SelectLabel>
                    {group.options.map((opt) => (
                      <SelectItem key={opt.value} value={opt.value}>
                        {opt.label}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                ))}
              </SelectContent>
            </SelectPrimitive>
          </Field>
          {status.state === "plugin_missing" && (
            <div className="flex items-start gap-1.5 rounded-md border border-danger/30 bg-danger/[.06] px-2.5 py-2 text-2xs text-danger">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              <span>引用的选股来源插件「{status.plugin_id}」缺失或未启用，运行时该节点将明确失败。</span>
            </div>
          )}
          {status.state === "plugin_unavailable" && (
            <div className="flex items-start gap-1.5 rounded-md border border-danger/30 bg-danger/[.06] px-2.5 py-2 text-2xs text-danger">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              <span>
                选股来源插件「{status.plugin_name}」当前不可用
                {status.reason ? `（${status.reason}）` : ""}，运行时该节点将明确失败。
              </span>
            </div>
          )}
          {status.state === "strategy_missing" && (
            <div className="flex items-start gap-1.5 rounded-md border border-warning/35 bg-warning/[.08] px-2.5 py-2 text-2xs text-warning-foreground">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              <span>插件「{status.plugin_name}」当前目录中不含策略「{status.strategy_id}」。</span>
            </div>
          )}
        </Section>
      );
    }
    case "positions": {
      const units = catalog.units.filter(
        (u) => !u.archived || c.unit_ids.includes(u.unit_id),
      );
      return (
        <Section
          title="读取持仓范围"
          aside={units.length ? `已选 ${c.unit_ids.length} / ${units.length}` : undefined}
        >
          {units.length ? (
            <CheckboxGroup
              aria-label="读取持仓范围"
              className="flex flex-col gap-1.5"
              value={c.unit_ids}
              onValueChange={(unit_ids) => onChange({ ...c, unit_ids })}
            >
              {units.map((u) => {
                const checked = c.unit_ids.includes(u.unit_id);
                return (
                  <Label
                    key={u.unit_id}
                    className={cn(
                      "flex cursor-pointer items-center gap-2.5 rounded-lg border px-2.5 py-2 text-xs font-normal transition-colors",
                      checked
                        ? "border-primary/35 bg-primary/[.07]"
                        : "border-border-soft bg-card hover:border-input",
                    )}
                  >
                    <Checkbox className="size-3.5" value={u.unit_id} />
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-1.5">
                        <span className="truncate font-medium text-foreground">{u.config.name}</span>
                        <Badge tone={u.environment === "live" ? "live" : "mute"}>
                          {u.environment === "live" ? "实盘" : "模拟"}
                        </Badge>
                      </span>
                      <span className="block font-mono text-2xs text-faint">
                        名额 {u.occupied_holding_quota}/{u.config.max_holdings} · 现金 {yuan(u.cash)}
                      </span>
                    </span>
                    {u.archived && <Badge>已归档</Badge>}
                  </Label>
                );
              })}
            </CheckboxGroup>
          ) : (
            <Empty>尚无交易单元</Empty>
          )}
        </Section>
      );
    }
    case "open_orders": {
      const ids = c.unit_ids ?? [];
      const units = catalog.units.filter((u) => !u.archived || ids.includes(u.unit_id));
      const sideVal = c.side ?? "all";
      const scopeVal = c.scope ?? "current_workflow";
      return (
        <>
          <Section
            title="在途委托单元"
            aside={units.length ? `已选 ${ids.length} / ${units.length}` : undefined}
          >
            {units.length ? (
              <CheckboxGroup
                aria-label="在途委托单元"
                className="flex flex-col gap-1.5"
                value={ids}
                onValueChange={(unit_ids) => onChange({ ...c, unit_ids })}
              >
                {units.map((u) => {
                  const checked = ids.includes(u.unit_id);
                  return (
                    <Label
                      key={u.unit_id}
                      className={cn(
                        "flex cursor-pointer items-center gap-2.5 rounded-lg border px-2.5 py-2 text-xs font-normal transition-colors",
                        checked
                          ? "border-primary/35 bg-primary/[.07]"
                          : "border-border-soft bg-card hover:border-input",
                      )}
                    >
                      <Checkbox className="size-3.5" value={u.unit_id} />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-1.5">
                          <span className="truncate font-medium text-foreground">{u.config.name}</span>
                          <Badge tone={u.environment === "live" ? "live" : "mute"}>
                            {u.environment === "live" ? "实盘" : "模拟"}
                          </Badge>
                        </span>
                        <span className="block font-mono text-2xs text-faint">
                          名额 {u.occupied_holding_quota}/{u.config.max_holdings} · 现金 {yuan(u.cash)}
                        </span>
                      </span>
                      {u.archived && <Badge>已归档</Badge>}
                    </Label>
                  );
                })}
              </CheckboxGroup>
            ) : (
              <Empty>尚无交易单元</Empty>
            )}
          </Section>
          <Section title="筛选条件">
            <Field label="委托方向">
              <Segmented
                label="委托方向"
                value={sideVal}
                options={[
                  ["all", "全部"],
                  ["buy", "仅买单"],
                  ["sell", "仅卖单"],
                ]}
                onChange={(v) => onChange({ ...c, side: v === "all" ? null : v })}
              />
            </Field>
            <Field
              label="委托归属范围"
              tip="默认仅读取本工作流发出的在途委托。选「单元内受管委托」包含所选单元内工作台管理的全部未终结委托。"
            >
              <Segmented
                label="委托归属范围"
                value={scopeVal}
                options={[
                  ["current_workflow", "仅本工作流"],
                  ["unit_managed", "单元内受管委托"],
                ]}
                onChange={(scope) => onChange({ ...c, scope })}
              />
            </Field>
          </Section>
        </>
      );
    }
    case "securities": {
      return <SecuritiesForm c={c} onChange={onChange} />;
    }
    case "watchlist": {
      const list = catalog.watchlists ?? [];
      return (
        <Section title="目标股票池" aside={list.length ? `共 ${list.length} 个` : undefined}>
          <Field label="选择股票池" tip="读取当前有效成员和入池快照。当日有效池按北京时间自然日清空。">
            {list.length ? (
              <Select
                ariaLabel="目标股票池"
                value={c.watchlist_id}
                placeholder="请选择股票池…"
                options={list.map((w) => [
                  w.watchlist_id,
                  `${w.name}（${w.lifetime === "trading_day" ? "当日有效" : "长期有效"} · ${w.member_count} 只）`,
                ])}
                onChange={(watchlist_id) => onChange({ ...c, watchlist_id })}
              />
            ) : (
              <Empty>
                尚无股票池，请先在{" "}
                <Link to="/watchlists" className="underline">
                  股票池管理
                </Link>{" "}
                创建
              </Empty>
            )}
          </Field>
        </Section>
      );
    }
    case "watchlist_write": {
      return (
        <WatchlistWriteForm
          c={c}
          watchlists={catalog.watchlists ?? []}
          editorContext={editorContext}
          onChange={onChange}
        />
      );
    }
    case "compute":
      return (
        <ComputeForm
          c={c}
          formulas={catalog.formulas}
          editorContext={editorContext}
          onChange={onChange}
        />
      );
    case "route":
      return (
        <RouteForm
          c={c}
          onChange={onChange}
          formulas={catalog.formulas}
          units={catalog.units}
          incomputableConnected={
            (routeContext?.outgoingCountByPort?.get(ROUTE_INCOMPUTABLE_PORT_ID) ?? 0) > 0 ||
            (connectedOutputPorts?.has(ROUTE_INCOMPUTABLE_PORT_ID) ?? false)
          }
          routeContext={routeContext}
          editorContext={editorContext}
        />
      );
    case "set": {
      const minuends = inputs.filter((i) => i.targetPortId === "minuend");
      const subtrahends = inputs.filter((i) => i.targetPortId === "subtrahend");
      return (
        <Section title="集合运算">
          <Field
            label="运算方式"
            tip="并集：合并任一上游股票，自动统计来源策略命中数。交集：保留所有上游共有股票。差集：保留「保留名单」且不在「排除名单」中的股票。集合运算会清除上游名次与得分。"
          >
            <Segmented
              label="运算"
              value={c.operation}
              options={[
                ["union", "并集"],
                ["intersection", "交集"],
                ["difference", "差集"],
              ]}
              onChange={(v) => onChange({ ...c, operation: v })}
            />
          </Field>
          {c.operation === "difference" && (
            <div className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/60 p-2.5 text-2xs">
              <div className="flex flex-col gap-1">
                <span className="font-medium text-foreground">保留名单</span>
                {minuends.length > 0 ? (
                  minuends.map((item, idx) => (
                    <span key={item.edgeId ?? `m-${idx}`} className="truncate text-muted-foreground">
                      {item.label}
                    </span>
                  ))
                ) : (
                  <span className="text-faint">未连接，拖线到画布左侧「保留名单」端口</span>
                )}
              </div>
              <div className="flex flex-col gap-1">
                <span className="font-medium text-foreground">排除名单</span>
                {subtrahends.length > 0 ? (
                  subtrahends.map((item, idx) => (
                    <span key={item.edgeId ?? `s-${idx}`} className="truncate text-muted-foreground">
                      {item.label}
                    </span>
                  ))
                ) : (
                  <span className="text-faint">未连接，拖线到画布左侧「排除名单」端口</span>
                )}
              </div>
            </div>
          )}
        </Section>
      );
    }
    case "sort":
      return <SortForm c={c} onChange={onChange} formulas={catalog.formulas} editorContext={editorContext} />;
    case "take":
      return (
        <Section title="截取规则" aside={`前 ${c.count} 项`}>
          <Field label="保留前几项" tip="按上游顺序截取前几项，保留原名次与得分。填 0 输出空集。">
            <div className="w-32">
              <NumberInput
                aria-label="保留数量"
                integer
                value={c.count}
                onChange={(v) => onChange({ ...c, count: v })}
              />
            </div>
          </Field>
        </Section>
      );
    case "trade":
      return (
        <TradeForm
          c={c}
          catalog={catalog}
          editorContext={editorContext}
          onChange={onChange}
        />
      );
    case "cancel": {
      const unitScope = c.unit_scope ?? "inherit";
      const ids = c.unit_ids ?? [];
      const units = catalog.units.filter((u) => !u.archived || ids.includes(u.unit_id));
      const sideVal = c.side ?? "all";
      const orderScope = c.scope ?? "current_workflow";
      return (
        <>
          <Section
            title="撤单单元范围"
            aside={unitScope === "fixed" && units.length ? `已选 ${ids.length} / ${units.length}` : undefined}
          >
            <Field label="单元范围" tip="沿用上游股票集合携带的交易单元归属，按股票与单元匹配在途原单。">
              <Segmented
                label="撤单单元范围"
                value={unitScope}
                options={[
                  ["inherit", "沿用输入归属"],
                  ["fixed", "指定单元"],
                ]}
                onChange={(nextScope) =>
                  onChange({
                    ...c,
                    unit_scope: nextScope,
                    unit_ids: nextScope === "inherit" ? [] : ids,
                  })
                }
              />
            </Field>
            {unitScope === "inherit" ? null : units.length ? (
              <CheckboxGroup
                aria-label="撤单目标交易单元"
                className="flex flex-col gap-1.5"
                value={ids}
                onValueChange={(unit_ids) => onChange({ ...c, unit_ids })}
              >
                {units.map((u) => {
                  const checked = ids.includes(u.unit_id);
                  return (
                    <Label
                      key={u.unit_id}
                      className={cn(
                        "flex cursor-pointer items-center gap-2.5 rounded-lg border px-2.5 py-2 text-xs font-normal transition-colors",
                        checked
                          ? "border-primary/35 bg-primary/[.07]"
                          : "border-border-soft bg-card hover:border-input",
                      )}
                    >
                      <Checkbox className="size-3.5" value={u.unit_id} />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center gap-1.5">
                          <span className="truncate font-medium text-foreground">{u.config.name}</span>
                          <Badge tone={u.environment === "live" ? "live" : "mute"}>
                            {u.environment === "live" ? "实盘" : "模拟"}
                          </Badge>
                        </span>
                        <span className="block font-mono text-2xs text-faint">
                          名额 {u.occupied_holding_quota}/{u.config.max_holdings} · 现金 {yuan(u.cash)}
                        </span>
                      </span>
                      {u.archived && <Badge>已归档</Badge>}
                    </Label>
                  );
                })}
              </CheckboxGroup>
            ) : (
              <Empty>尚无交易单元</Empty>
            )}
          </Section>
          <Section title="撤单筛选与范围">
            <Field label="撤单方向">
              <Segmented
                label="撤单方向"
                value={sideVal}
                options={[
                  ["all", "全部"],
                  ["buy", "仅买单"],
                  ["sell", "仅卖单"],
                ]}
                onChange={(v) => onChange({ ...c, side: v === "all" ? null : v })}
              />
            </Field>
            <Field
              label="撤单归属范围"
              tip="默认仅撤本工作流发出的在途委托。选「单元内受管委托」可撤指定单元内工作台管理的其他工作流委托。"
            >
              <Segmented
                label="撤单归属范围"
                value={orderScope}
                options={[
                  ["current_workflow", "仅本工作流"],
                  ["unit_managed", "单元内受管委托"],
                ]}
                onChange={(scope) => onChange({ ...c, scope })}
              />
            </Field>
            <p className="rounded-md border border-border-soft bg-inset/60 px-2.5 py-2 text-2xs text-muted-foreground">
              目标环境交易许可关闭时，撤单节点仅记录预览结果，不会向终端发起撤单；订单管理页的人工主动撤单独立于工作流许可。
            </p>
          </Section>
        </>
      );
    }
  }
}

interface DetectedComputedField {
  name: string;
  unit: ValueUnit;
  collisionSources: string[];
}

function WatchlistWriteForm({
  c,
  watchlists,
  editorContext,
  onChange,
}: {
  c: Of<"watchlist_write">;
  watchlists: Watchlist[];
  editorContext?: EditorContext;
  onChange: (next: Of<"watchlist_write">) => void;
}) {
  const availableFields = useAvailableFields(editorContext);

  const detectedFields = useMemo<DetectedComputedField[]>(() => {
    const map = new Map<string, DetectedComputedField>();
    for (const field of availableFields) {
      if (field.namespace !== "computed") continue;
      const existing = map.get(field.field);
      const source = field.source_label?.trim();
      if (!existing) {
        map.set(field.field, {
          name: field.field,
          unit: field.unit,
          collisionSources: field.disambiguate_source && source ? [source] : [],
        });
      } else if (field.disambiguate_source && source && !existing.collisionSources.includes(source)) {
        existing.collisionSources.push(source);
      }
    }
    return [...map.values()];
  }, [availableFields]);

  const baseSnapshotItems = useMemo(() => {
    const items = ["入池价格", "入池时间", "来源"];
    if (availableFields.some((f) => f.namespace === "sort" && f.field === "rank")) {
      items.push("排序名次");
    }
    if (availableFields.some((f) => f.namespace === "sort" && f.field === "score")) {
      items.push("排序得分");
    }
    return items;
  }, [availableFields]);

  const selectedNames = useMemo(
    () => (c.capture_fields ?? []).map((name) => name.trim()).filter(Boolean),
    [c.capture_fields],
  );
  const detectedSet = useMemo(() => new Set(detectedFields.map((f) => f.name)), [detectedFields]);
  const validSelected = useMemo(
    () => selectedNames.filter((name) => detectedSet.has(name)),
    [selectedNames, detectedSet],
  );
  const missingSelected = useMemo(
    () => selectedNames.filter((name) => !detectedSet.has(name)),
    [selectedNames, detectedSet],
  );

  const [captureMode, setCaptureMode] = useState<"all" | "selected">(
    selectedNames.length > 0 ? "selected" : "all",
  );
  useEffect(() => {
    setCaptureMode(selectedNames.length > 0 ? "selected" : "all");
  }, [editorContext?.nodeId]);
  useEffect(() => {
    if (selectedNames.length > 0) {
      setCaptureMode("selected");
    }
  }, [selectedNames.length]);

  const effectiveMode: "all" | "selected" = selectedNames.length > 0 ? "selected" : captureMode;
  const activeFieldNames = useMemo(
    () => (effectiveMode === "selected" && selectedNames.length > 0 ? new Set(selectedNames) : detectedSet),
    [effectiveMode, selectedNames, detectedSet],
  );
  const collidedFields = useMemo(
    () => detectedFields.filter((f) => f.collisionSources.length > 1 && activeFieldNames.has(f.name)),
    [detectedFields, activeFieldNames],
  );

  const snapshotAside =
    detectedFields.length === 0 && missingSelected.length === 0
      ? "基础快照"
      : effectiveMode === "all"
        ? `自动 · 全部 ${detectedFields.length} 项`
        : selectedNames.length === 0
          ? "未选（默认全部）"
          : detectedFields.length > 0
            ? `已选 ${selectedNames.length} / ${detectedFields.length} 项`
            : `已选 ${selectedNames.length} 项`;

  const [snapshotOpen, setSnapshotOpen] = useState(
    () => selectedNames.length > 0 || missingSelected.length > 0 || collidedFields.length > 0,
  );
  useEffect(() => {
    if (missingSelected.length > 0 || collidedFields.length > 0) {
      setSnapshotOpen(true);
    }
  }, [missingSelected.length, collidedFields.length]);

  return (
    <>
      <Section title="写入目标与方式">
        <Field label="目标股票池">
          {watchlists.length ? (
            <Select
              ariaLabel="目标股票池"
              value={c.watchlist_id}
              placeholder="请选择股票池…"
              options={watchlists.map((w) => [
                w.watchlist_id,
                `${w.name}（${w.lifetime === "trading_day" ? "当日有效" : "长期有效"}）`,
              ])}
              onChange={(watchlist_id) => onChange({ ...c, watchlist_id })}
            />
          ) : (
            <Empty>
              尚无股票池，请先在{" "}
              <Link to="/watchlists" className="underline">
                股票池管理
              </Link>{" "}
              创建
            </Empty>
          )}
        </Field>
        <Field
          label="写入方式"
          tip="添加：仅加入归属明确成员，已有成员默认保留首次快照。覆盖：用本次名单替换原池，存在未知或读取失败时保留原池。移除：仅移除归属明确成员，不影响持仓。"
        >
          <Segmented
            label="写入方式"
            value={c.operation}
            options={[
              ["add", "添加"],
              ["replace", "覆盖"],
              ["remove", "移除"],
            ]}
            onChange={(operation) =>
              onChange({
                ...c,
                operation,
                update_existing: operation === "add" ? Boolean(c.update_existing) : false,
              })
            }
          />
        </Field>
        {c.operation === "add" && (
          <div className="flex items-center gap-1">
            <Check
              checked={Boolean(c.update_existing)}
              label="更新已有成员快照"
              onChange={(update_existing) => onChange({ ...c, update_existing })}
            />
            <HelpTip
              label="更新已有成员快照说明"
              content="勾选后，池中已有股票会用本次报价、名次、评分及计算字段刷新快照。"
            />
          </div>
        )}
      </Section>

      {c.operation !== "remove" && (
        <CollapsibleSection
          title="入池快照"
          summary={snapshotAside}
          open={snapshotOpen}
          onOpenChange={setSnapshotOpen}
        >
          <div className="flex flex-wrap items-center gap-1.5 text-2xs text-muted-foreground">
            <span className="shrink-0">基础字段</span>
            {baseSnapshotItems.map((label) => (
              <Badge key={label}>{label}</Badge>
            ))}
          </div>

          {detectedFields.length > 0 && (
            <>
              <Field
                label="计算字段捕获"
                tip={
                  effectiveMode === "all"
                    ? "自动保存到达本节点的全部命名计算字段，上游增删字段时同步更新。"
                    : "仅保存勾选的计算字段；不勾选时默认保存全部。"
                }
              >
                <Segmented
                  label="计算字段捕获方式"
                  value={effectiveMode}
                  options={[
                    ["all", "全部上游字段（自动）"],
                    ["selected", "仅捕获所选字段"],
                  ]}
                  onChange={(mode) => {
                    setCaptureMode(mode);
                    if (mode === "all" && selectedNames.length > 0) {
                      onChange({ ...c, capture_fields: [] });
                    }
                  }}
                />
              </Field>

              {effectiveMode === "all" ? (
                <div className="flex flex-wrap gap-1.5" aria-label="自动捕获的上游计算字段">
                  {detectedFields.map((item) => (
                    <span
                      key={item.name}
                      className="inline-flex items-center gap-1 rounded-md border border-border-soft bg-inset/45 px-2 py-0.5 font-mono text-2xs text-foreground"
                    >
                      <span>{item.name}</span>
                    </span>
                  ))}
                </div>
              ) : (
                <div className="flex flex-col gap-2">
                  <div className="flex items-center justify-end gap-1">
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-6 px-1.5 text-2xs"
                      disabled={validSelected.length === detectedFields.length}
                      onClick={() =>
                        onChange({
                          ...c,
                          capture_fields: [...detectedFields.map((f) => f.name), ...missingSelected],
                        })
                      }
                    >
                      全选
                    </Button>
                    {validSelected.length > 0 && (
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 px-1.5 text-2xs"
                        onClick={() => onChange({ ...c, capture_fields: [...missingSelected] })}
                      >
                        清空
                      </Button>
                    )}
                  </div>
                  <CheckboxGroup
                    aria-label="捕获计算字段"
                    className="flex flex-wrap gap-1.5"
                    value={validSelected}
                    onValueChange={(picked) => {
                      const pickedSet = new Set(picked);
                      const orderedValid = detectedFields
                        .map((f) => f.name)
                        .filter((name) => pickedSet.has(name));
                      onChange({ ...c, capture_fields: [...orderedValid, ...missingSelected] });
                    }}
                  >
                    {detectedFields.map((item) => (
                      <Label
                        key={item.name}
                        className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border-soft bg-card px-2.5 py-1 font-mono text-xs font-normal text-body transition-colors hover:border-input has-data-checked:border-primary/40 has-data-checked:bg-primary/10 has-data-checked:font-medium has-data-checked:text-foreground"
                      >
                        <Checkbox className="size-3.5" value={item.name} />
                        <span>{item.name}</span>
                      </Label>
                    ))}
                  </CheckboxGroup>
                </div>
              )}
            </>
          )}

          {missingSelected.length > 0 && (
            <Banner tone="warn" variant="inline" className="flex-col items-stretch gap-2 rounded-lg px-2.5 py-2">
              <div className="text-2xs leading-snug">
                上游未检测到已选捕获字段：<span className="font-mono font-medium">{missingSelected.join("、")}</span>
              </div>
              <div className="flex justify-end">
                <Button
                  size="sm"
                  variant="secondary"
                  className="h-6 px-2 text-2xs"
                  onClick={() => {
                    if (validSelected.length === 0) {
                      setCaptureMode("all");
                    }
                    onChange({ ...c, capture_fields: validSelected });
                  }}
                >
                  移除失效字段
                </Button>
              </div>
            </Banner>
          )}

          {collidedFields.length > 0 && (
            <p className="text-2xs leading-snug text-warn-fg">
              上游多个计算节点输出了同名字段（{collidedFields.map((f) => f.name).join("、")}
              ），入池快照按名称仅保留一份，建议在上游区分字段命名。
            </p>
          )}
        </CollapsibleSection>
      )}
    </>
  );
}

const BUY_SIZING_OPTIONS: [TradeSizing["mode"], string][] = [
  ["fixed_shares", "固定股数"],
  ["fixed_amount", "固定金额（买入预算）"],
  ["available_cash_pct", "可用资金比例"],
  ["total_assets_pct", "单元总资产比例"],
  ["equal_batch", "本批等额分配"],
  ["remaining_quota", "按剩余名额分配"],
];

const SELL_SIZING_OPTIONS: [TradeSizing["mode"], string][] = [
  ["all", "全部卖出"],
  ["fixed_shares", "固定股数"],
  ["fixed_amount", "固定金额"],
  ["position_pct", "持仓比例"],
  ["sellable_pct", "可卖比例"],
];

const REBALANCE_SIZING_OPTIONS: [TradeSizing["mode"], string][] = [
  ["target_shares", "目标股数"],
  ["target_value", "目标市值"],
  ["target_weight_pct", "目标仓位比例"],
  ["equal_weight_batch", "本批等权"],
];

function sizingDefaultUnit(mode: TradeSizing["mode"]): ValueUnit {
  if (mode === "fixed_shares" || mode === "target_shares") return "shares";
  if (mode === "fixed_amount" || mode === "target_value") return "yuan";
  return "percent";
}

function sizingValueMeta(mode: TradeSizing["mode"]): { label: string; hint: string } {
  switch (mode) {
    case "fixed_shares":
      return { label: "买入股数（股）", hint: "在当前持仓基础上增量买入，允许给已有持仓加仓" };
    case "fixed_amount":
      return { label: "买入预算（元，含预计费用）", hint: "按委托限价换算股数；停牌股票不重分其他股票的固定预算" };
    case "available_cash_pct":
      return { label: "可用资金比例", hint: "同批次按同一可用资金基准逐股计算预算（如 20% 对应 0.2）" };
    case "total_assets_pct":
      return { label: "单元总资产比例", hint: "同批次按同一单元总资产基准逐股计算预算" };
    case "equal_batch":
      return { label: "本批分配可用资金比例", hint: "平分指定比例的可用资金给本批可买入股票（如 80% 对应 0.8）" };
    case "position_pct":
      return { label: "持仓比例", hint: "按当前实际持仓股数比例减持，实际申报受可卖量约束" };
    case "sellable_pct":
      return { label: "可卖比例", hint: "按当前可卖股数比例减持" };
    case "target_shares":
      return { label: "目标股数（股）", hint: "本次期望达到的总持仓股数；填 0 表示目标清仓" };
    case "target_value":
      return { label: "目标市值（元）", hint: "按当前有效估值换算目标股数；填 0 表示目标清仓" };
    case "target_weight_pct":
      return { label: "目标仓位比例", hint: "按单元总资产与当前有效估值换算目标仓位" };
    case "equal_weight_batch":
      return {
        label: "本批等权总仓位比例",
        hint: "把指定总资产比例平分为每只输入股票的目标权重；可用资金不足时按买入差额同比例缩减",
      };
    default:
      return { label: "数值", hint: "" };
  }
}

function TradeForm({
  c,
  catalog,
  editorContext,
  onChange,
}: {
  c: Of<"trade">;
  catalog: Catalog;
  editorContext?: EditorContext;
  onChange: (next: Of<"trade">) => void;
}) {
  const fields = useAvailableFields(editorContext);
  const scope = c.unit_scope ?? "fixed";
  const ids = c.unit_ids ?? [];
  const units = catalog.units.filter((u) => !u.archived || ids.includes(u.unit_id));
  const sizing = c.sizing ?? defaultTradeSizing(c.action);
  const rule = c.rule ?? defaultRule(c.action);

  const modeOptions =
    c.action === "buy"
      ? BUY_SIZING_OPTIONS
      : c.action === "sell"
        ? SELL_SIZING_OPTIONS
        : REBALANCE_SIZING_OPTIONS;
  const modeLabel = c.action === "buy" ? "买入方式" : c.action === "sell" ? "卖出方式" : "调仓方式";
  const needsValue = sizing.mode !== "all" && sizing.mode !== "remaining_quota";
  const currentValue = tradeSizingValue(sizing) ?? constantOperand(0, sizingDefaultUnit(sizing.mode));
  const valueMeta =
    c.action === "sell" && sizing.mode === "fixed_shares"
      ? { label: "卖出股数（股）", hint: "在当前持仓基础上减持，受 T+1 可卖量与申报步长约束" }
      : c.action === "sell" && sizing.mode === "fixed_amount"
        ? { label: "卖出金额（元，按股票价值计算）", hint: "按委托限价换算股数，卖出费用另行扣除" }
        : sizingValueMeta(sizing.mode);

  const updateSizingValue = (nextVal: ValueSpec) => {
    const syncShares =
      (sizing.mode === "fixed_shares" || sizing.mode === "target_shares") && nextVal.kind === "constant"
        ? Math.trunc(nextVal.value)
        : null;
    onChange({
      ...c,
      sizing: {
        ...sizing,
        shares: syncShares,
        value: nextVal,
      },
    });
  };

  const minDeltaUnit = sizing.min_delta_unit ?? "amount";
  const minDeltaDefaultUnit: ValueUnit =
    minDeltaUnit === "shares" ? "shares" : minDeltaUnit === "weight_pct" ? "percent" : "yuan";

  return (
    <>
      <Section title="交易操作">
        <Field label="操作类型">
          <Segmented
            label="操作类型"
            value={c.action}
            options={[
              ["buy", "买入"],
              ["sell", "卖出"],
              ["rebalance", "调仓"],
            ]}
            onChange={(nextAction) => {
              const isDefaultPreviousClose =
                rule.pricing?.mode === "previous_close" &&
                (rule.pricing.offset_mode ?? "none") === "none";
              const isDefaultRebalanceCounterparty =
                c.action === "rebalance" &&
                rule.pricing?.mode === "counterparty" &&
                (rule.pricing.rank ?? 1) === 1 &&
                (rule.pricing.offset_mode ?? "none") === "none";
              const nextRule =
                nextAction === "rebalance" && isDefaultPreviousClose
                  ? {
                      ...rule,
                      pricing: defaultPricing("rebalance"),
                      ...BOOK_PRICING_DISABLED_SESSIONS,
                    }
                  : nextAction !== "rebalance" && isDefaultRebalanceCounterparty
                    ? {
                        ...rule,
                        pricing: defaultPricing(nextAction),
                      }
                    : rule;
              onChange({
                ...c,
                action: nextAction,
                sizing: defaultTradeSizing(nextAction, sizing),
                max_buy_count: nextAction === "buy" ? (c.max_buy_count ?? null) : null,
                rule: nextRule,
              });
            }}
          />
        </Field>
      </Section>

      <Section
        title="交易单元"
        aside={scope === "fixed" && units.length ? `已选 ${ids.length} / ${units.length}` : undefined}
      >
        <Field
          label="单元范围"
          tip="指定单元：对所选交易单元执行。沿用输入归属：沿用上游股票集合携带的交易单元归属，各单元独立规划。"
        >
          <Segmented
            label="单元范围"
            value={scope}
            options={[
              ["fixed", "指定单元"],
              ["inherit", "沿用输入归属"],
            ]}
            onChange={(nextScope) =>
              onChange({
                ...c,
                unit_scope: nextScope,
                unit_ids: nextScope === "inherit" ? [] : ids,
              })
            }
          />
        </Field>
        {scope === "inherit" ? null : units.length ? (
          <CheckboxGroup
            aria-label="目标交易单元"
            className="flex flex-col gap-1.5"
            value={ids}
            onValueChange={(unit_ids) => onChange({ ...c, unit_ids })}
          >
            {units.map((u) => {
              const checked = ids.includes(u.unit_id);
              return (
                <Label
                  key={u.unit_id}
                  className={cn(
                    "flex cursor-pointer items-center gap-2.5 rounded-lg border px-2.5 py-2 text-xs font-normal transition-colors",
                    checked
                      ? "border-primary/35 bg-primary/[.07]"
                      : "border-border-soft bg-card hover:border-input",
                  )}
                >
                  <Checkbox className="size-3.5" value={u.unit_id} />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-1.5">
                      <span className="truncate font-medium text-foreground">{u.config.name}</span>
                      <Badge tone={u.environment === "live" ? "live" : "mute"}>
                        {u.environment === "live" ? "实盘" : "模拟"}
                      </Badge>
                    </span>
                    <span className="block font-mono text-2xs text-faint">
                      名额 {u.occupied_holding_quota}/{u.config.max_holdings} · 现金 {yuan(u.cash)}
                    </span>
                  </span>
                  {u.archived && <Badge>已归档</Badge>}
                </Label>
              );
            })}
          </CheckboxGroup>
        ) : (
          <Empty>尚无交易单元</Empty>
        )}
      </Section>

      <Section title="数量与仓位">
        <Field
          label={modeLabel}
          tip={
            sizing.mode === "remaining_quota"
              ? "按单元可用资金除以剩余持股名额计算预算，仅为新开仓股票分配，已有持仓跳过。"
              : undefined
          }
        >
          <Select
            ariaLabel={modeLabel}
            value={sizing.mode}
            options={modeOptions}
            onChange={(nextMode) =>
              onChange({
                ...c,
                sizing: defaultSizingForMode(nextMode, sizing),
              })
            }
          />
        </Field>
        {needsValue && (
          <Field label={valueMeta.label} tip={valueMeta.hint || undefined}>
            <ValueSpecEditor
              value={currentValue}
              formulas={catalog.formulas}
              fields={fields}
              ariaPrefix="交易数量"
              defaultUnit={sizingDefaultUnit(sizing.mode)}
              allowSignal={false}
              onChange={updateSizingValue}
            />
          </Field>
        )}
        {c.action === "rebalance" && (
          <>
            <Field label="调仓方向" tip="仅处理输入名单内的证券，名单外持仓保持不动。">
              <Segmented
                label="调仓方向"
                value={sizing.direction ?? "both"}
                options={[
                  ["both", "双向"],
                  ["buy_only", "仅买入"],
                  ["sell_only", "仅卖出"],
                ]}
                onChange={(direction) =>
                  onChange({
                    ...c,
                    sizing: { ...sizing, direction },
                  })
                }
              />
            </Field>
            <div className="flex items-center gap-1">
              <Label className="flex cursor-pointer items-center gap-2 text-xs font-normal text-foreground">
                <Checkbox
                  aria-label="启用最小调整差额"
                  className="size-3.5"
                  checked={sizing.min_delta != null}
                  onCheckedChange={(checked) =>
                    onChange({
                      ...c,
                      sizing: {
                        ...sizing,
                        min_delta: checked ? constantOperand(minDeltaUnit === "weight_pct" ? 0.01 : 100, minDeltaDefaultUnit) : null,
                      },
                    })
                  }
                />
                <span>最小调整差额</span>
              </Label>
              <HelpTip
                label="最小调整差额说明"
                content="达到阈值时按完整差额调整，未达到则跳过本次调仓。"
              />
            </div>
            {sizing.min_delta != null && (
              <div className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/40 p-2.5">
                <Field label="阈值单位">
                  <Segmented
                    label="阈值单位"
                    value={minDeltaUnit}
                    options={[
                      ["shares", "股"],
                      ["amount", "元"],
                      ["weight_pct", "仓位比例"],
                    ]}
                    onChange={(nextUnit) => {
                      const unitKind: ValueUnit =
                        nextUnit === "shares" ? "shares" : nextUnit === "weight_pct" ? "percent" : "yuan";
                      const nextVal =
                        sizing.min_delta?.kind === "constant"
                          ? constantOperand(nextUnit === "weight_pct" ? 0.01 : 100, unitKind)
                          : sizing.min_delta;
                      onChange({
                        ...c,
                        sizing: {
                          ...sizing,
                          min_delta_unit: nextUnit,
                          min_delta: nextVal,
                        },
                      });
                    }}
                  />
                </Field>
                <Field label="最小调整阈值">
                  <ValueSpecEditor
                    value={sizing.min_delta}
                    formulas={catalog.formulas}
                    fields={fields}
                    ariaPrefix="最小调整阈值"
                    defaultUnit={minDeltaDefaultUnit}
                    allowSignal={false}
                    onChange={(nextMin) =>
                      onChange({
                        ...c,
                        sizing: { ...sizing, min_delta: nextMin },
                      })
                    }
                  />
                </Field>
              </div>
            )}
          </>
        )}
      </Section>

      <RuleForm
        rule={rule}
        action={c.action}
        formulas={catalog.formulas}
        editorContext={editorContext}
        maxBuyCount={c.max_buy_count ?? null}
        onMaxBuyCountChange={(max_buy_count) => onChange({ ...c, max_buy_count })}
        onChange={(nextRule) => onChange({ ...c, rule: nextRule })}
      />
    </>
  );
}

function SecuritiesForm({
  c,
  onChange,
}: {
  c: Of<"securities">;
  onChange: (c: NodeConfig) => void;
}) {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const handleAdd = () => {
    const code = draft.trim().replace(/^(?:SH|SZ)\./i, "");
    const market = marketForCode(code);
    if (!market) {
      setError("请输入受支持的 6 位沪深普通 A 股代码");
      return;
    }
    if (c.securities.some((s) => s.market === market && s.code === code)) {
      setError(`已包含 ${market}.${code}`);
      return;
    }
    setError(null);
    setDraft("");
    onChange({ ...c, securities: [...c.securities, { market, code, name: null }] });
  };
  return (
    <Section title="指定股票" aside={`已选 ${c.securities.length} 只`}>
      <Field label="添加证券代码">
        <div className="flex items-center gap-1.5">
          <Input
            aria-label="添加证券代码"
            placeholder="如 600519"
            value={draft}
            onChange={(event) => {
              setDraft(event.target.value);
              if (error) setError(null);
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                handleAdd();
              }
            }}
          />
          <Button type="button" size="sm" variant="secondary" onClick={handleAdd}>
            添加
          </Button>
        </div>
        {error && <p className="text-2xs text-fail-fg">{error}</p>}
      </Field>
      {c.securities.length ? (
        <div className="flex flex-col gap-1">
          {c.securities.map((sec) => (
            <div
              key={`${sec.market}.${sec.code}`}
              className="flex items-center justify-between gap-2 rounded-lg border border-border-soft bg-card px-2.5 py-1.5 text-xs"
            >
              <span className="font-mono text-foreground">
                {sec.market}.{sec.code}
                {sec.name ? ` ${sec.name}` : ""}
              </span>
              <button
                type="button"
                aria-label={`移除 ${sec.market}.${sec.code}`}
                onClick={() =>
                  onChange({
                    ...c,
                    securities: c.securities.filter(
                      (item) => !(item.market === sec.market && item.code === sec.code),
                    ),
                  })
                }
                className="grid size-6 place-items-center rounded text-faint hover:bg-muted hover:text-foreground"
              >
                <Trash2 className="size-3" />
              </button>
            </div>
          ))}
        </div>
      ) : (
        <Empty>尚未指定股票</Empty>
      )}
    </Section>
  );
}

function ConditionGroupEditor({
  group,
  onChange,
  formulas,
  ranked = true,
  scored = true,
  hasStrategyHitCount = false,
  editorContext,
  depth = 0,
  pathLabel = "",
  actionsStickyAtPanelBottom = true,
  onRemove,
}: {
  group: GroupCfg;
  onChange: (next: GroupCfg) => void;
  formulas: Definition[];
  ranked?: boolean;
  scored?: boolean;
  hasStrategyHitCount?: boolean;
  editorContext?: EditorContext;
  depth?: number;
  pathLabel?: string;
  actionsStickyAtPanelBottom?: boolean;
  onRemove?: () => void;
}) {
  const [open, setOpen] = useState<number | null>(null);
  const putItem = (idx: number, nextItem: CondNode) =>
    onChange({
      ...group,
      items: group.items.map((x, j) => (j === idx ? nextItem : x)),
    });
  const removeItem = (idx: number) => {
    setOpen(shiftOpen(open, idx));
    onChange({
      ...group,
      items: group.items.filter((_, j) => j !== idx),
    });
  };
  const addCondition = () => {
    setOpen(group.items.length);
    onChange({
      ...group,
      items: [...group.items, emptyCondition()],
    });
  };
  const addSubGroup = () => {
    const childCombine: "all" | "any" = group.combine === "all" ? "any" : "all";
    onChange({
      ...group,
      items: [...group.items, emptyConditionGroup(childCombine, true)],
    });
  };

  const combineLabel = depth === 0 ? "条件组合" : `条件组 ${pathLabel} 组合`;
  const combineControl = (
    <Segmented
      label={combineLabel}
      value={group.combine}
      options={[
        ["all", "全部满足（且）"],
        ["any", "任一满足（或）"],
      ]}
      onChange={(combine) => onChange({ ...group, combine })}
    />
  );

  const body = (
    <>
      {depth === 0 && group.items.length >= 2 && (
        <Section title="组合逻辑" aside={`${group.items.length} 项`}>
          <Field
            label="条件之间"
            tip="按配置顺序三值求值。全部满足遇否即否，任一满足遇是即是，未知不短路。"
          >
            {combineControl}
          </Field>
        </Section>
      )}
      {!group.items.length && <Empty>尚无分流条件，点击下方按钮添加</Empty>}
      <div className="flex flex-col gap-2">
        {group.items.map((item, i) => {
          const itemPath = pathLabel ? `${pathLabel}.${i + 1}` : `${i + 1}`;
          if (item.kind === "group") {
            return (
              <ConditionGroupEditor
                key={`group-${i}`}
                group={item}
                onChange={(nextChild) => putItem(i, nextChild)}
                formulas={formulas}
                ranked={ranked}
                scored={scored}
                hasStrategyHitCount={hasStrategyHitCount}
                depth={depth + 1}
                pathLabel={itemPath}
                onRemove={() => removeItem(i)}
              />
            );
          }
          const mode = item.kind;
          const missingScalars = unavailableScalarsInCondition(item, ranked, scored, hasStrategyHitCount);
          const itemWarning = missingScalars.length
            ? `缺少${unavailableScalarsLabel(missingScalars)}`
            : undefined;
          return (
            <Item
              key={`cond-${i}`}
              index={i}
              title={`条件 ${itemPath}`}
              summary={conditionSummary(item, formulas)}
              warning={itemWarning}
              open={open === i}
              onToggle={() => setOpen(open === i ? null : i)}
              removeLabel="删除条件"
              onRemove={() => removeItem(i)}
            >
              <Field label="条件形式">
                <Segmented
                  label="条件形式"
                  value={mode}
                  options={[
                    ["formula", "公式条件"],
                    ["compare", "数值比较"],
                  ]}
                  onChange={(v) => {
                    if (v === mode) return;
                    if (v === "formula") {
                      if (item.kind === "compare" && item.left.kind === "formula" && item.left.output) {
                        putItem(i, {
                          kind: "formula",
                          use: { ...item.left.use, outputs: [item.left.output] },
                          comparisons: { [item.left.output]: item.comparison },
                          combine: "all",
                        });
                      } else {
                        putItem(i, emptyCondition());
                      }
                    } else if (item.kind === "formula" && item.use.outputs.length > 0) {
                      const outName = item.use.outputs[0]!;
                      const def = formulas.find((f) => f.formula_id === item.use.formula_id);
                      putItem(i, {
                        kind: "compare",
                        left: formulaOperand({ ...item.use, outputs: [outName] }, outName),
                        comparison: item.comparisons[outName] ?? defaultComparisonFor(def, outName),
                      });
                    } else {
                      putItem(i, emptyCompareCondition());
                    }
                  }}
                />
              </Field>
              {item.kind === "formula" ? (
                <>
                  <FormulaPicker
                    use={item.use}
                    forFilter
                    formulas={formulas}
                    editorContext={editorContext}
                    onChange={(use) => {
                      const def = formulas.find((f) => f.formula_id === use.formula_id);
                      const sameFormula = use.formula_id === item.use.formula_id;
                      putItem(i, {
                        ...item,
                        use,
                        combine: def?.outputs.length === 0 ? "all" : item.combine,
                        comparisons: Object.fromEntries(
                          use.outputs.map((name): [string, Comparison] => [
                            name,
                            (sameFormula ? item.comparisons[name] : undefined) ?? defaultComparisonFor(def, name),
                          ]),
                        ),
                      });
                    }}
                  />
                  {item.use.outputs.length > 1 && (
                    <Field
                      label="所选输出之间"
                      tip="各输出按配置顺序三值求值，独立于所属条件组组合。"
                    >
                      <Segmented
                        label="输出组合"
                        value={item.combine}
                        options={[
                          ["all", "全部满足"],
                          ["any", "任一满足"],
                        ]}
                        onChange={(combine) => putItem(i, { ...item, combine })}
                      />
                    </Field>
                  )}
                  {item.use.outputs.map((name) => {
                    const def = formulas.find((f) => f.formula_id === item.use.formula_id);
                    const isSignal = isSignalOutput(def, name);
                    return (
                      <div
                        key={`${item.use.formula_id}:${name}`}
                        className="flex flex-col gap-2 rounded-lg border border-border bg-inset/60 p-2.5"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono text-xs font-semibold text-foreground">{name}</span>
                          <span className="rounded bg-card px-1.5 py-0.5 font-mono text-2xs text-muted-foreground">
                            {comparisonText(item.comparisons[name]!, formulas, isSignal)}
                          </span>
                        </div>
                        {isSignal ? (
                          <SignalComparisonForm
                            label={name}
                            comparison={item.comparisons[name]!}
                            onChange={(comparison) =>
                              putItem(i, {
                                ...item,
                                comparisons: { ...item.comparisons, [name]: comparison },
                              })
                            }
                          />
                        ) : (
                          <ComparisonForm
                            label={name}
                            comparison={item.comparisons[name]!}
                            formulas={formulas}
                            ranked={ranked}
                            scored={scored}
                            hasStrategyHitCount={hasStrategyHitCount}
                            editorContext={editorContext}
                            onChange={(comparison) =>
                              putItem(i, {
                                ...item,
                                comparisons: { ...item.comparisons, [name]: comparison },
                              })
                            }
                          />
                        )}
                      </div>
                    );
                  })}
                </>
              ) : (() => {
                const leftIsSignal = isSignalOperand(item.left, formulas);
                return (
                  <div className="flex flex-col gap-2.5">
                    <div className="rounded-lg border border-border bg-inset/60 p-2.5">
                      <OperandEditor
                        label="左侧"
                        valueLabel="左侧数值"
                        operand={item.left}
                        formulas={formulas}
                        ranked={ranked}
                        scored={scored}
                        hasStrategyHitCount={hasStrategyHitCount}
                        editorContext={editorContext}
                        onChange={(left) => {
                          const nextLeftIsSignal = isSignalOperand(left, formulas);
                          let nextComparison = item.comparison;
                          if (nextLeftIsSignal && (!leftIsSignal || signalComparisonValue(item.comparison) === null)) {
                            nextComparison = signalComparison(true);
                          } else if (!nextLeftIsSignal && leftIsSignal) {
                            nextComparison = defaultComparison();
                          }
                          putItem(i, { ...item, left, comparison: nextComparison });
                        }}
                      />
                    </div>
                    <div className="rounded-lg border border-border bg-inset/60 p-2.5">
                      {leftIsSignal ? (
                        <SignalComparisonForm
                          label="比较"
                          comparison={item.comparison}
                          onChange={(comparison) => putItem(i, { ...item, comparison })}
                        />
                      ) : (
                        <ComparisonForm
                          label="比较"
                          comparison={item.comparison}
                          formulas={formulas}
                          ranked={ranked}
                          scored={scored}
                          hasStrategyHitCount={hasStrategyHitCount}
                          editorContext={editorContext}
                          onChange={(comparison) => putItem(i, { ...item, comparison })}
                        />
                      )}
                    </div>
                  </div>
                );
              })()}
            </Item>
          );
        })}
      </div>
      <AddButtonRow stickyAtPanelBottom={actionsStickyAtPanelBottom && depth === 0}>
        <AddButton onClick={addCondition}>添加条件</AddButton>
        <AddButton onClick={addSubGroup}>添加条件组</AddButton>
      </AddButtonRow>
    </>
  );

  if (depth === 0) {
    return body;
  }

  return (
    <section
      aria-label={`条件组 ${pathLabel}`}
      className="flex flex-col gap-2 rounded-lg border border-border border-l-2 border-l-primary/50 bg-inset/40 p-2.5"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <span className="text-xs font-semibold text-foreground">条件组 {pathLabel}</span>
          <Badge className="font-mono text-2xs">
            {group.items.length} 项
          </Badge>
        </div>
        {onRemove && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-6 text-faint hover:text-destructive"
            aria-label="删除条件组"
            onClick={onRemove}
          >
            <Trash2 className="size-3.5" />
          </Button>
        )}
      </div>
      <Field label="组内逻辑">{combineControl}</Field>
      {body}
    </section>
  );
}

function RouteForm({
  c,
  onChange,
  formulas,
  units = [],
  incomputableConnected = false,
  routeContext,
  editorContext,
}: {
  c: Of<"route">;
  onChange: (c: NodeConfig) => void;
  formulas: Definition[];
  units?: Unit[];
  incomputableConnected?: boolean;
  routeContext?: RouteEditorContext;
  editorContext?: EditorContext;
}) {
  const [activePortId, setActivePortId] = useState<string>(
    () => routeContext?.focusedPortId ?? c.rules[0]?.port_id ?? "",
  );
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(
    () =>
      routeContext?.focusedPortId === ROUTE_OTHER_PORT_ID ||
      routeContext?.focusedPortId === ROUTE_INCOMPUTABLE_PORT_ID,
  );
  const [inlineRename, setInlineRename] = useState<{ portId: string; draft: string; error?: string } | null>(null);
  const [pendingModeAction, setPendingModeAction] = useState<
    { kind: "add" } | { kind: "duplicate"; index: number } | null
  >(null);
  const draggingIdxRef = useRef<number | null>(null);
  const [dropIdx, setDropIdx] = useState<number | null>(null);
  const ruleRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const specialOtherRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!routeContext?.focusedPortId) return;
    setActivePortId(routeContext.focusedPortId);
    if (
      routeContext.focusedPortId === ROUTE_OTHER_PORT_ID ||
      routeContext.focusedPortId === ROUTE_INCOMPUTABLE_PORT_ID
    ) {
      setAdvancedOpen(true);
      specialOtherRef.current?.scrollIntoView?.({ block: "nearest" });
    } else {
      ruleRefs.current.get(routeContext.focusedPortId)?.scrollIntoView?.({ block: "nearest" });
    }
  }, [routeContext?.focusedPortId]);

  const resolvedIdx = c.rules.findIndex((r) => r.port_id === activePortId);
  const activeIdx = resolvedIdx >= 0 ? resolvedIdx : 0;
  const activeRule = c.rules[activeIdx];
  const outgoingCounts = routeContext?.outgoingCountByPort;
  const otherCount = outgoingCounts?.get(ROUTE_OTHER_PORT_ID) ?? 0;
  const diagnosticsByPort = useMemo(() => {
    const map = new Map<string, RouteRuleDiagnostic[]>();
    for (const d of diagnoseRouteRules(c.rules, c.match_mode, formulas)) {
      const list = map.get(d.port_id);
      if (list) list.push(d);
      else map.set(d.port_id, [d]);
    }
    return map;
  }, [c.rules, c.match_mode, formulas]);
  const diagnosticBadgeLabel = (kind: RouteRuleDiagnostic["kind"]) =>
    kind === "duplicate" ? "重复" : kind === "contradiction" ? "区间矛盾" : "被遮蔽";

  const focusPort = (portId: string) => {
    setActivePortId(portId);
    routeContext?.onFocusPort?.(portId);
  };

  const updateRule = (idx: number, next: RouteRuleCfg, autoRefreshName = false) => {
    let nextRules = c.rules.map((r, i) => (i === idx ? next : r));
    if (autoRefreshName) {
      nextRules = syncRuleAutoName(nextRules, idx, formulas);
    }
    onChange({
      ...c,
      rules: nextRules,
    });
  };

  const handleAddRule = () => {
    if (c.rules.length === 1) {
      setPendingModeAction({ kind: "add" });
      return;
    }
    const { config: next, portId } = addRouteRule(c, formulas);
    onChange(next);
    focusPort(portId);
  };

  const handleDuplicateRule = (idx: number) => {
    if (c.rules.length === 1) {
      setPendingModeAction({ kind: "duplicate", index: idx });
      return;
    }
    const { config: next, portId } = duplicateRouteRule(c, idx);
    onChange(next);
    focusPort(portId);
  };

  const confirmSecondRuleMode = (match_mode: "exclusive" | "independent") => {
    if (!pendingModeAction) return;
    const { config: next, portId } =
      pendingModeAction.kind === "add"
        ? addRouteRule({ ...c, match_mode }, formulas)
        : duplicateRouteRule({ ...c, match_mode }, pendingModeAction.index);
    setPendingModeAction(null);
    onChange({ ...next, match_mode });
    focusPort(portId);
  };

  const handleReorder = (fromIndex: number, toIndex: number) => {
    if (fromIndex === toIndex) return;
    onChange(reorderRouteRules(c, fromIndex, toIndex));
  };

  const handleDeleteRule = (portId: string) => {
    if (c.rules.length <= 1) return;
    if (routeContext?.onDeleteRule) {
      routeContext.onDeleteRule(portId);
      return;
    }
    const nextRules = c.rules.filter((r) => r.port_id !== portId);
    onChange({ ...c, rules: nextRules });
    if (activePortId === portId && nextRules[0]) {
      focusPort(nextRules[0].port_id);
    }
  };

  const commitInlineRename = (portId: string, draft: string) => {
    const res = renameRouteRule(c, portId, draft);
    if (!res.ok) {
      setInlineRename({ portId, draft, error: res.error });
      return;
    }
    setInlineRename(null);
    onChange(res.config);
  };

  if (!activeRule) {
    return <Empty>尚无分流规则</Empty>;
  }

  const ranked = routeContext?.ranked ?? true;
  const scored = routeContext?.scored ?? true;
  const hasStrategyHitCount = routeContext?.hasStrategyHitCount ?? false;
  const missingByRule = new Map(
    c.rules.map(
      (r) => [r.port_id, unavailableScalarsInCondition(r.condition, ranked, scored, hasStrategyHitCount)] as const,
    ),
  );
  const affectedRules = c.rules
    .map((r) => ({ rule: r, missing: missingByRule.get(r.port_id) ?? [] }))
    .filter((entry) => entry.missing.length > 0);
  return (
    <>
      {affectedRules.length > 0 && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-xl border border-destructive/40 bg-inset px-3 py-2 text-2xs text-fail-fg"
        >
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
          <div className="min-w-0 leading-relaxed">
            上游路径未提供所需排序依据，请改选操作数或先接入对应排序节点：
            {affectedRules
              .map(({ rule, missing }) => `「${rule.name}」（缺少${unavailableScalarsLabel(missing)}）`)
              .join("；")}
          </div>
        </div>
      )}
      <Section
        title="分流规则"
        aside={`${c.rules.length} 路`}
      >
        {c.rules.length >= 2 && (
          <Field
            label="匹配模式"
            tip={ROUTE_MODES.map((mode) => `${mode.label}：${mode.description}`).join(" ")}
          >
            <Segmented<"exclusive" | "independent">
              label="匹配模式"
              value={c.match_mode}
              options={ROUTE_MODES.map(({ value, label }) => [value, label])}
              onChange={(match_mode) => onChange({ ...c, match_mode })}
            />
          </Field>
        )}
        <div className="flex flex-col gap-1.5">
          {c.rules.map((rule, idx) => {
            const isFocused =
              activePortId === rule.port_id || (resolvedIdx < 0 && idx === 0 && activePortId !== ROUTE_OTHER_PORT_ID);
            const connCount = outgoingCounts?.get(rule.port_id) ?? 0;
            const summaryText = ruleSummary(rule, formulas);
            const isRenaming = inlineRename?.portId === rule.port_id;
            const ruleWarnings = diagnosticsByPort.get(rule.port_id) ?? [];
            const missingScalars = missingByRule.get(rule.port_id) ?? [];
            return (
              <div
                key={rule.port_id}
                ref={(el) => {
                  if (el) ruleRefs.current.set(rule.port_id, el);
                  else ruleRefs.current.delete(rule.port_id);
                }}
                data-panel-rule={rule.port_id}
                data-rule-focused={isFocused ? "true" : "false"}
                onDragOver={(e) => {
                  if (draggingIdxRef.current === null) return;
                  e.preventDefault();
                  if (dropIdx !== idx) setDropIdx(idx);
                }}
                onDrop={(e) => {
                  if (draggingIdxRef.current === null) return;
                  e.preventDefault();
                  const from = draggingIdxRef.current;
                  draggingIdxRef.current = null;
                  setDropIdx(null);
                  handleReorder(from, idx);
                }}
                className={cn(
                  "rounded-lg border bg-card transition-colors",
                  missingScalars.length > 0
                    ? "border-destructive/60 ring-1 ring-destructive/15"
                    : isFocused
                      ? "border-primary/65 ring-1 ring-primary/20"
                      : "border-border-soft hover:border-border",
                  dropIdx === idx && "border-t-2 border-t-primary",
                )}
              >
                <div className="flex items-center gap-1.5 px-2 py-1.5">
                  <Tip content="拖动调整规则顺序">
                    <span
                      role="img"
                      draggable
                      aria-label={`拖动调整规则「${rule.name}」顺序`}
                      onDragStart={(e) => {
                        draggingIdxRef.current = idx;
                        e.dataTransfer?.setData("text/plain", rule.port_id);
                      }}
                      onDragEnd={() => {
                        draggingIdxRef.current = null;
                        setDropIdx(null);
                      }}
                      className="grid size-5 flex-none cursor-grab place-items-center rounded text-faint hover:bg-muted hover:text-foreground active:cursor-grabbing"
                    >
                      <GripVertical className="size-3.5" />
                    </span>
                  </Tip>
                  <span className="inline-flex size-4 flex-none items-center justify-center rounded bg-muted font-mono text-[10px] font-semibold text-muted-foreground tabular-nums">
                    {idx + 1}
                  </span>
                  {isRenaming ? (
                    <input
                      type="text"
                      autoFocus
                      aria-label={`重命名规则 ${rule.name}`}
                      value={inlineRename.draft}
                      onChange={(e) =>
                        setInlineRename({ portId: rule.port_id, draft: e.target.value })
                      }
                      onBlur={() => commitInlineRename(rule.port_id, inlineRename.draft)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          commitInlineRename(rule.port_id, inlineRename.draft);
                        } else if (e.key === "Escape") {
                          e.preventDefault();
                          setInlineRename(null);
                        }
                      }}
                      className="h-6 min-w-0 flex-1 rounded border border-primary bg-background px-1.5 text-xs font-medium text-foreground outline-none"
                    />
                  ) : (
                    <Tip content={`${rule.name}（双击自定义名称）`}>
                      <button
                        type="button"
                        onClick={() => focusPort(rule.port_id)}
                        onDoubleClick={(e) => {
                          e.stopPropagation();
                          setInlineRename({ portId: rule.port_id, draft: rule.name });
                        }}
                        className="min-w-0 flex-1 text-left"
                      >
                        <span className="block truncate text-xs font-medium text-foreground">
                          {rule.name}
                        </span>
                        <span className="block truncate font-mono text-[10.5px] text-muted-foreground">
                          {summaryText}
                        </span>
                      </button>
                    </Tip>
                  )}
                  {missingScalars.length > 0 && (
                    <Badge tone="fail" className="h-4 flex-none px-1 text-[10px]">
                      缺少{unavailableScalarsLabel(missingScalars)}
                    </Badge>
                  )}
                  {ruleWarnings.length > 0 && (
                    <Badge tone="warn" className="h-4 flex-none px-1 text-[10px]">
                      {diagnosticBadgeLabel(ruleWarnings[0]!.kind)}
                    </Badge>
                  )}
                  {connCount > 0 && (
                    <Badge className="h-4 flex-none px-1 text-[10px]">已连 {connCount}</Badge>
                  )}
                  <div className="flex flex-none items-center gap-0.5">
                    {rule.custom_name && (
                      <Tip content="恢复随条件自动命名">
                        <button
                          type="button"
                          aria-label={`恢复自动命名 ${rule.name}`}
                          onClick={() => {
                            const nextRules = syncRuleAutoName(
                              c.rules.map((r, i) => (i === idx ? { ...r, custom_name: false } : r)),
                              idx,
                              formulas,
                            );
                            onChange({ ...c, rules: nextRules });
                          }}
                          className="grid size-6 place-items-center rounded text-faint hover:bg-muted hover:text-foreground"
                        >
                          <RotateCcw className="size-3" />
                        </button>
                      </Tip>
                    )}
                    {c.rules.length > 1 && (
                      <>
                        <button
                          type="button"
                          aria-label={`上移规则 ${rule.name}`}
                          disabled={idx === 0}
                          onClick={() => handleReorder(idx, idx - 1)}
                          className="grid size-6 place-items-center rounded text-faint hover:bg-muted hover:text-foreground disabled:pointer-events-none disabled:opacity-30"
                        >
                          <ArrowUp className="size-3" />
                        </button>
                        <button
                          type="button"
                          aria-label={`下移规则 ${rule.name}`}
                          disabled={idx === c.rules.length - 1}
                          onClick={() => handleReorder(idx, idx + 1)}
                          className="grid size-6 place-items-center rounded text-faint hover:bg-muted hover:text-foreground disabled:pointer-events-none disabled:opacity-30"
                        >
                          <ArrowDown className="size-3" />
                        </button>
                      </>
                    )}
                    <Tip content="复制规则与参数到下一行（不复制连线）">
                      <button
                        type="button"
                        aria-label={`复制规则 ${rule.name}`}
                        onClick={() => handleDuplicateRule(idx)}
                        className="grid size-6 place-items-center rounded text-faint hover:bg-muted hover:text-foreground"
                      >
                        <Copy className="size-3" />
                      </button>
                    </Tip>
                    <Tip content={c.rules.length <= 1 ? "至少保留一条普通规则" : "删除规则"}>
                      <button
                        type="button"
                        aria-label={`删除规则 ${rule.name}`}
                        disabled={c.rules.length <= 1}
                        onClick={() => handleDeleteRule(rule.port_id)}
                        className="grid size-6 place-items-center rounded text-faint hover:bg-accent hover:text-fail-fg disabled:pointer-events-none disabled:opacity-30"
                      >
                        <Trash2 className="size-3" />
                      </button>
                    </Tip>
                  </div>
                </div>
                {isRenaming && inlineRename.error && (
                  <p className="border-t border-destructive/20 bg-inset px-2.5 py-1 text-2xs text-fail-fg">
                    {inlineRename.error}
                  </p>
                )}
                {ruleWarnings.length > 0 && (
                  <div className="space-y-1 border-t border-border-soft bg-inset px-2.5 py-1.5">
                    {ruleWarnings.map((d, wi) => (
                      <p
                        key={`${d.kind}-${wi}`}
                        role="status"
                        data-rule-warning={d.kind}
                        className="flex items-start gap-1.5 text-2xs leading-snug text-body"
                      >
                        <AlertTriangle aria-hidden className="mt-0.5 size-3 flex-none" />
                        <span>{d.message}</span>
                      </p>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          onClick={handleAddRule}
          className="h-7 w-full rounded-lg border border-dashed border-input bg-card text-2xs hover:border-foreground/35"
        >
          <Plus className="size-3.5" />
          添加分流规则
        </Button>
      </Section>

      <ConditionGroupEditor
        key={activeRule.port_id}
        group={activeRule.condition}
        onChange={(condition) => updateRule(activeIdx, { ...activeRule, condition }, true)}
        formulas={formulas}
        ranked={routeContext?.ranked ?? true}
        scored={routeContext?.scored ?? true}
        hasStrategyHitCount={routeContext?.hasStrategyHitCount ?? false}
        editorContext={editorContext}
        actionsStickyAtPanelBottom={false}
      />

      {(() => {
        const activeUnits = units.filter((u) => !u.archived);
        const activeConfSummary = confirmationSummary(activeRule);
        const anyConfSummary =
          activeConfSummary || (c.rules.some((r) => confirmationSummary(r)) ? "含频控" : "");
        const nonDefaultRouteMore: string[] = [];
        if (anyConfSummary) nonDefaultRouteMore.push(anyConfSummary);
        if ((c.unit_ids?.length ?? 0) > 0) nonDefaultRouteMore.push(`按单元 ${c.unit_ids!.length} 个`);
        if (Boolean(c.show_other) || otherCount > 0) nonDefaultRouteMore.push("显示「其他」");
        if (Boolean(c.show_incomputable) || incomputableConnected) nonDefaultRouteMore.push("显示「不可计算」");
        return (
          <CollapsibleSection
            title="更多设置"
            summary={nonDefaultRouteMore.length ? nonDefaultRouteMore.join(" · ") : "默认"}
            open={advancedOpen}
            onOpenChange={setAdvancedOpen}
          >
            <div className="flex flex-col gap-2.5">
              {c.rules.length >= 2 && (
                <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                  <span className="font-medium text-foreground">当前规则频控</span>
                  <span className="truncate font-mono text-faint">{activeRule.name}</span>
                </div>
              )}
              <Field
                label="满足确认"
                tip="用于盘中轮询防抖。日频定时运行保持「立即」即可。"
              >
                <Segmented<ConfirmationRule["mode"]>
                  label="确认方式"
                  value={activeRule.confirmation?.mode ?? "immediate"}
                  options={[
                    ["immediate", "立即"],
                    ["consecutive_count", "连续次数"],
                    ["duration_seconds", "持续秒数"],
                  ]}
                  onChange={(mode) => {
                    const prev = activeRule.confirmation ?? defaultConfirmation();
                    updateRule(activeIdx, {
                      ...activeRule,
                      confirmation: {
                        mode,
                        count:
                          mode === "consecutive_count"
                            ? prev.mode === "consecutive_count"
                              ? Math.max(1, prev.count)
                              : prev.count > 1
                                ? prev.count
                                : 3
                            : 1,
                        seconds: mode === "duration_seconds" ? Math.max(1, prev.seconds || 30) : 0,
                      },
                    });
                  }}
                />
              </Field>
              {activeRule.confirmation?.mode === "consecutive_count" && (
                <Field label="连续满足次数">
                  <NumberInput
                    aria-label="连续满足次数"
                    integer
                    value={activeRule.confirmation.count}
                    onChange={(count) =>
                      updateRule(activeIdx, {
                        ...activeRule,
                        confirmation: { ...activeRule.confirmation!, count: Math.max(1, Math.trunc(count)) },
                      })
                    }
                  />
                </Field>
              )}
              {activeRule.confirmation?.mode === "duration_seconds" && (
                <Field label="持续满足秒数">
                  <NumberInput
                    aria-label="持续满足秒数"
                    integer
                    value={activeRule.confirmation.seconds}
                    onChange={(seconds) =>
                      updateRule(activeIdx, {
                        ...activeRule,
                        confirmation: { ...activeRule.confirmation!, seconds: Math.max(1, Math.trunc(seconds)) },
                      })
                    }
                  />
                </Field>
              )}
              <Field
                label="当日通过频次"
                tip="控制同一股票在同交易日内多次命中时的放行方式。转满足时仅在从不满足变为满足的那一轮通过。"
              >
                <Segmented<PassMode>
                  label="放行方式"
                  value={activeRule.pass_mode ?? "every_match"}
                  options={[
                    ["every_match", "每次"],
                    ["first_match", "当日仅首次"],
                    ["rising_edge", "转满足时"],
                  ]}
                  onChange={(pass_mode) => updateRule(activeIdx, { ...activeRule, pass_mode })}
                />
              </Field>
            </div>

            {activeUnits.length > 0 && (
              <div className="border-t border-border-soft pt-3">
                <Field
                  label="按交易单元判断"
                  aside={(c.unit_ids?.length ?? 0) > 0 ? `已选 ${c.unit_ids!.length} 个` : "不限"}
                  tip="对普通股票名单按所选单元的持仓或空仓分别判断，仅把通过的单元交给下游。"
                >
                  <CheckboxGroup
                    value={c.unit_ids ?? []}
                    onValueChange={(next) => onChange({ ...c, unit_ids: next })}
                    className="grid gap-1.5 pt-0.5"
                  >
                    {activeUnits.map((u) => (
                      <Label key={u.unit_id} className="flex cursor-pointer items-center gap-2 text-xs font-normal">
                        <Checkbox value={u.unit_id} />
                        <span>{u.config.name}</span>
                      </Label>
                    ))}
                  </CheckboxGroup>
                </Field>
              </div>
            )}

            <div className="flex flex-col gap-2 border-t border-border-soft pt-3">
              <div className="flex items-center gap-1 text-2xs font-medium text-muted-foreground">
                <span>画布出口</span>
                <HelpTip
                  label="画布出口说明"
                  content="仅控制画布是否展示出口连线点，不影响分流判定。已连接的出口需先断开连线才能隐藏。"
                />
              </div>
              <div
                ref={specialOtherRef}
                data-panel-special-port={ROUTE_OTHER_PORT_ID}
                className={cn(
                  "flex items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset/45 px-2.5 py-2 transition-shadow",
                  activePortId === ROUTE_OTHER_PORT_ID && "ring-1 ring-primary/40",
                )}
              >
                <span className="inline-flex min-w-0 items-center gap-1 text-xs font-medium text-foreground">
                  <span className="truncate">显示「其他」出口</span>
                  <HelpTip
                    label="其他出口说明"
                    content={
                      otherCount > 0
                        ? "已连接下游，断开连线后才可隐藏。仅接收全部普通规则明确不满足的成员。"
                        : "接收全部普通规则明确不满足的成员。未命中且存在不可计算规则时归属仍未知。"
                    }
                  />
                  {otherCount > 0 && (
                    <Badge className="h-4 flex-none px-1 text-[10px]">已连 {otherCount}</Badge>
                  )}
                </span>
                <Switch
                  aria-label="在画布显示「其他」出口"
                  checked={Boolean(c.show_other) || otherCount > 0}
                  disabled={otherCount > 0}
                  onCheckedChange={(checked) => {
                    if (!checked && otherCount > 0) return;
                    onChange({ ...c, show_other: checked });
                  }}
                />
              </div>
              <div
                data-panel-special-port={ROUTE_INCOMPUTABLE_PORT_ID}
                className={cn(
                  "flex items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset/45 px-2.5 py-2 transition-shadow",
                  activePortId === ROUTE_INCOMPUTABLE_PORT_ID && "ring-1 ring-primary/40",
                )}
              >
                <span className="inline-flex min-w-0 items-center gap-1 text-xs font-medium text-foreground">
                  <span className="truncate">显示「不可计算」出口</span>
                  <HelpTip
                    label="不可计算出口说明"
                    content={
                      incomputableConnected
                        ? "已连接下游，断开连线后才可隐藏。须经独立替代判断得出明确结果才可交易。"
                        : "接收至少一路规则缺数据无法判定的成员。展开后可接入替代判断。"
                    }
                  />
                  {incomputableConnected && (
                    <Badge className="h-4 flex-none px-1 text-[10px]">已连接</Badge>
                  )}
                </span>
                <Switch
                  aria-label="展开不可计算出口"
                  checked={Boolean(c.show_incomputable || incomputableConnected)}
                  disabled={incomputableConnected}
                  onCheckedChange={(checked) => {
                    if (!checked && incomputableConnected) return;
                    onChange({ ...c, show_incomputable: checked });
                  }}
                />
              </div>
            </div>
          </CollapsibleSection>
        );
      })()}
      <Dialog open={!!pendingModeAction} onOpenChange={(open) => !open && setPendingModeAction(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>选择匹配模式</DialogTitle>
            <DialogDescription>添加第二路普通规则前请选择匹配方式，之后可随时切换且保留规则与连线。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            {ROUTE_MODES.map(({ value, label, description }) => (
              <button
                key={value}
                type="button"
                aria-label={label}
                aria-describedby={`route-mode-choice-${value}`}
                className="grid cursor-pointer gap-1 rounded-lg border p-3 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => confirmSecondRuleMode(value)}
              >
                <span className="text-sm font-medium">{label}</span>
                <span id={`route-mode-choice-${value}`} className="text-xs text-muted-foreground">
                  {description}
                </span>
              </button>
            ))}
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}

type OperandChoice = "constant" | "field" | "expression" | "formula" | "set_stat" | "rank" | "score" | "strategy_hit_count";

function operandChoiceOf(op: NumericOperand): OperandChoice {
  const scalar = isScalarFieldRef(op);
  if (scalar) return scalar;
  return op.kind;
}

function OperandEditor({
  label,
  valueLabel,
  operand,
  formulas,
  ranked,
  scored,
  hasStrategyHitCount = false,
  numericOnly = false,
  editorContext,
  onChange,
}: {
  label: string;
  valueLabel: string;
  operand: NumericOperand;
  formulas: Definition[];
  ranked: boolean;
  scored: boolean;
  hasStrategyHitCount?: boolean;
  numericOnly?: boolean;
  editorContext?: EditorContext;
  onChange: (next: NumericOperand) => void;
}) {
  const fields = useAvailableFields(editorContext);
  const [exprPickerOpen, setExprPickerOpen] = useState(false);
  const choice = operandChoiceOf(operand);
  const options: [OperandChoice, string][] = [
    ["constant", "常量"],
    ["field", "引用字段"],
    ["expression", "内联表达式"],
    ["formula", "公式输出"],
    ["set_stat", "集合统计"],
    ...(hasStrategyHitCount || choice === "strategy_hit_count"
      ? ([["strategy_hit_count", "来源策略命中数"]] as [OperandChoice, string][])
      : []),
    ...(ranked || choice === "rank" ? ([["rank", "排序名次"]] as [OperandChoice, string][]) : []),
    ...(scored || choice === "score" ? ([["score", "排序得分"]] as [OperandChoice, string][]) : []),
  ];
  const scalarUnavailable =
    (choice === "rank" && !ranked) ||
    (choice === "score" && !scored) ||
    (choice === "strategy_hit_count" && !hasStrategyHitCount);

  const switchKind = (nextKind: OperandChoice) => {
    if (nextKind === choice) return;
    if (nextKind === "constant") {
      onChange(constantOperand(0));
    } else if (nextKind === "field") {
      const first = fields[0];
      onChange(
        first
          ? fieldRefOperand(first.namespace, first.field, {
              source_node_id: first.namespace === "computed" ? first.source_node_id ?? null : null,
            })
          : fieldOperand("market", "last"),
      );
    } else if (nextKind === "expression") {
      onChange(expressionOperand(""));
    } else if (nextKind === "formula") {
      onChange(formulaOperand());
    } else if (nextKind === "set_stat") {
      onChange(setStatOperand("match_ratio"));
    } else {
      onChange(scalarOperand(nextKind));
    }
  };

  return (
    <div className="flex flex-col gap-2">
      <Field label={`${label}类型`}>
        <Select
          ariaLabel={`${label}类型`}
          value={choice}
          options={options}
          onChange={switchKind}
        />
      </Field>
      {operand.kind === "constant" && (
        <div className="grid grid-cols-[minmax(0,1fr)_96px] gap-2">
          <Field label={valueLabel}>
            <div className="flex items-center gap-1.5">
              <NumberInput
                aria-label={valueLabel}
                value={toUnitDisplayValue(operand.value, operand.unit)}
                onChange={(display) =>
                  onChange(constantOperand(fromUnitDisplayValue(display, operand.unit), operand.unit))
                }
              />
              {VALUE_UNIT_SUFFIX[operand.unit] && (
                <span className="shrink-0 font-mono text-xs text-muted-foreground">
                  {VALUE_UNIT_SUFFIX[operand.unit]}
                </span>
              )}
            </div>
          </Field>
          <Field label="单位">
            <Select<ValueUnit>
              ariaLabel={`${valueLabel} 单位`}
              value={operand.unit}
              options={Object.entries(VALUE_UNIT_LABEL) as [ValueUnit, string][]}
              onChange={(unit) => onChange({ ...operand, unit })}
            />
          </Field>
        </div>
      )}
      {operand.kind === "field" && choice === "field" && (
        <div className="flex flex-col gap-2">
          <SearchableFieldPicker
            fields={fields}
            mode="select"
            ariaLabel={`${label} 搜索可用字段`}
            selectedKey={`${operand.namespace}:${operand.field}:${operand.source_node_id ?? ""}`}
            onPick={(picked) =>
              onChange(
                fieldRefOperand(picked.namespace, picked.field, {
                  source_node_id: picked.namespace === "computed" ? picked.source_node_id ?? null : null,
                  security: picked.supports_security_override ? operand.security ?? null : null,
                }),
              )
            }
          />
          {operand.namespace === "market" && (
            <ReferenceSecurityPicker
              security={operand.security}
              ariaPrefix={label}
              onChange={(security) => onChange({ ...operand, security })}
            />
          )}
        </div>
      )}
      {operand.kind === "expression" && (
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-2xs text-muted-foreground">表达式</span>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              className="h-6 px-2 text-2xs"
              onClick={() => setExprPickerOpen((v) => !v)}
            >
              {exprPickerOpen ? "收起字段" : "插入字段"}
            </Button>
          </div>
          <Input
            aria-label={`${label} 表达式`}
            value={operand.text}
            placeholder="如 涨跌幅 >= 5% 或 最新价 / 五日均线 - 1"
            className="font-mono text-xs"
            onChange={(e) => onChange({ ...operand, text: e.target.value })}
          />
          {exprPickerOpen && (
            <SearchableFieldPicker
              fields={fields}
              mode="insert"
              ariaLabel={`${label} 搜索待插入字段`}
              onPick={(picked) => {
                const sep = operand.text.length > 0 && !/[\s(+\-*/=<>]$/.test(operand.text) ? " " : "";
                onChange({ ...operand, text: `${operand.text}${sep}${picked.expression_token}` });
                setExprPickerOpen(false);
              }}
            />
          )}
          <ReferenceSecurityPicker
            security={operand.security}
            ariaPrefix={label}
            onChange={(security) => onChange({ ...operand, security })}
          />
        </div>
      )}
      {operand.kind === "formula" && (
        <FormulaPicker
          ariaPrefix={label}
          use={operand.use}
          formulas={formulas}
          numericOnly={numericOnly}
          editorContext={editorContext}
          onChange={(use) =>
            onChange(formulaOperand(use, use.outputs[0] ?? null))
          }
        />
      )}
      {operand.kind === "set_stat" && (
        <SetStatSubEditor
          value={operand}
          formulas={formulas}
          fields={fields}
          ariaPrefix={label}
          onChange={onChange}
        />
      )}
      {scalarUnavailable && (
        <p className="text-2xs text-fail-fg">
          {choice === "strategy_hit_count"
            ? "上游未提供来源策略命中数，请先接入选股来源。"
            : `上游未提供可用${choice === "rank" ? "排序名次" : "排序得分"}，请改选其他操作数或先接入排序节点。`}
        </p>
      )}
    </div>
  );
}

function SignalComparisonForm({
  comparison,
  label,
  onChange,
}: {
  comparison: Comparison;
  label: string;
  onChange: (value: Comparison) => void;
}) {
  const value = signalComparisonValue(comparison);
  const selected: "yes" | "no" | "" = value === true ? "yes" : value === false ? "no" : "";
  return (
    <div className="flex flex-col gap-1.5">
      <Field label="信号判断">
        <Segmented<"yes" | "no" | "">
          label={`${label} 信号判断`}
          value={selected}
          options={[
            ["yes", "是"],
            ["no", "否"],
          ]}
          onChange={(next) => onChange(signalComparison(next === "yes"))}
        />
      </Field>
      {value === null && (
        <p className="text-2xs text-fail-fg">
          信号输出仅支持判断是或否，请重新选择「是」或「否」。
        </p>
      )}
    </div>
  );
}

function ComparisonForm({
  comparison,
  label,
  formulas,
  ranked,
  scored,
  hasStrategyHitCount = false,
  editorContext,
  onChange,
}: {
  comparison: Comparison;
  label: string;
  formulas: Definition[];
  ranked: boolean;
  scored: boolean;
  hasStrategyHitCount?: boolean;
  editorContext?: EditorContext;
  onChange: (value: Comparison) => void;
}) {
  const between = comparison.operator === "between";
  const rightLabel = between ? `${label} 下限` : `${label} 右侧`;
  const rightValueLabel = `${label} ${between ? "下限" : "阈值"}`;
  const upperOp = comparison.upper ?? comparison.threshold;
  return (
    <div className="flex flex-col gap-2.5">
      <Field label="比较符">
        <Select
          ariaLabel={`${label} 比较符`}
          value={comparison.operator}
          options={OPS}
          onChange={(operator) =>
            onChange({
              ...comparison,
              operator,
              upper:
                operator === "between"
                  ? comparison.upper ?? structuredClone(comparison.threshold)
                  : null,
            })
          }
        />
      </Field>
      <OperandEditor
        label={rightLabel}
        valueLabel={rightValueLabel}
        operand={comparison.threshold}
        formulas={formulas}
        ranked={ranked}
        scored={scored}
        hasStrategyHitCount={hasStrategyHitCount}
        editorContext={editorContext}
        numericOnly
        onChange={(threshold) => onChange({ ...comparison, threshold })}
      />
      {between && (
        <div className="border-t border-border-soft pt-2">
          <OperandEditor
            label={`${label} 上限`}
            valueLabel={`${label} 上限`}
            operand={upperOp}
            formulas={formulas}
            ranked={ranked}
            scored={scored}
            hasStrategyHitCount={hasStrategyHitCount}
            editorContext={editorContext}
            numericOnly
            onChange={(upper) => onChange({ ...comparison, upper })}
          />
        </div>
      )}
    </div>
  );
}

const METHOD_HINT = {
  single: "按单个依据和方向排序，生成从 1 开始的连续名次",
  lexicographic: "同值再比：先比第一项，相同再比下一项；只产生名次，没有综合分",
  weighted: "加权评分：当前集合内各项归一化后按权重求和得到综合分",
} as const;

function sortTermForFormulaOutput(
  baseTerm: Of<"sort">["terms"][number],
  output: string,
): Of<"sort">["terms"][number] {
  const baseUse = baseTerm.use ?? emptyUse();
  return { ...baseTerm, value: null, use: { ...baseUse, outputs: [output] } };
}

function SortForm({
  c,
  onChange,
  formulas,
  editorContext,
}: {
  c: Of<"sort">;
  onChange: (c: NodeConfig) => void;
  formulas: Definition[];
  editorContext?: EditorContext;
}) {
  type Term = Of<"sort">["terms"][number];
  const fields = useAvailableFields(editorContext);
  const put = (i: number, t: Term) =>
    onChange({ ...c, terms: c.terms.map((x, j) => (j === i ? t : x)) });
  const move = (from: number, to: number) => {
    if (to < 0 || to >= c.terms.length) return;
    const next = [...c.terms];
    const [picked] = next.splice(from, 1);
    next.splice(to, 0, picked);
    onChange({ ...c, terms: next });
    if (open === from) setOpen(to);
    else if (open === to) setOpen(from);
  };
  const addForOutputs = (i: number, outputs: string[]) => {
    if (!outputs.length) return;
    const sourceTerm = c.terms[i]!;
    const addedTerms: Term[] = outputs.map((output) => sortTermForFormulaOutput(sourceTerm, output));
    onChange({
      ...c,
      terms: [...c.terms.slice(0, i + 1), ...addedTerms, ...c.terms.slice(i + 1)],
    });
  };
  const weighted = c.method === "weighted";
  const single = c.method === "single" && c.terms.length <= 1;
  const showMethodSelector = c.terms.length >= 2 || c.method !== "single";
  const [open, setOpen] = useState<number | null>(
    c.terms.length === 1 ? 0 : null,
  );
  const dirSign = (d: Term["direction"]) => (d === "descending" ? "↓" : "↑");
  return (
    <>
      {showMethodSelector && (
        <Section title="多项排序方式" aside={`${c.terms.length} 项`}>
          <Field label="排序方式" tip={METHOD_HINT[c.method]}>
            <Segmented<"lexicographic" | "weighted">
              label="排序方式"
              value={c.method === "weighted" ? "weighted" : "lexicographic"}
              options={[
                ["lexicographic", "同值再比"],
                ["weighted", "加权评分"],
              ]}
              onChange={(method) => {
                onChange({
                  ...c,
                  method,
                  terms:
                    method === "weighted"
                      ? c.terms
                      : c.terms.map((t) => ({ ...t, weight: 1 })),
                });
              }}
            />
          </Field>
        </Section>
      )}

      <div className="flex flex-col gap-2">
        {c.terms.map((t, i) => {
          const val = sortTermValue(t);
          const sourceKind: "formula" | "field" | "expression" =
            t.value && t.value.kind !== "formula"
              ? t.value.kind === "field"
                ? "field"
                : "expression"
              : "formula";
          const summaryLabel = val
            ? operandText(val, formulas)
            : t.use
              ? formulaText(t.use, formulas)
              : "未配置排序依据";
          return (
            <Item
              key={i}
              index={i}
              title={single ? "排序依据" : `排序项 ${i + 1}`}
              summary={`${dirSign(t.direction)} ${summaryLabel}${
                weighted ? ` × ${t.weight}` : ""
              }`}
              open={single || open === i}
              onToggle={() => !single && setOpen(open === i ? null : i)}
              removeLabel="删除排序项"
              onMoveUp={!single && i > 0 ? () => move(i, i - 1) : undefined}
              onMoveDown={!single && i < c.terms.length - 1 ? () => move(i, i + 1) : undefined}
              onRemove={
                c.terms.length > 1
                  ? () => {
                      setOpen(shiftOpen(open, i));
                      const nextTerms = c.terms.filter((_, j) => j !== i);
                      onChange({
                        ...c,
                        method: nextTerms.length <= 1 ? "single" : c.method,
                        terms: nextTerms.length <= 1 ? nextTerms.map((x) => ({ ...x, weight: 1 })) : nextTerms,
                      });
                    }
                  : undefined
              }
            >
              <Field label="排序依据类型">
                <Segmented<"formula" | "field" | "expression">
                  label="排序依据类型"
                  value={sourceKind}
                  options={[
                    ["formula", "公式输出"],
                    ["field", "引用字段"],
                    ["expression", "内联表达式"],
                  ]}
                  onChange={(nextKind) => {
                    if (nextKind === sourceKind) return;
                    if (nextKind === "formula") {
                      put(i, { ...t, value: null, use: t.use ?? emptyUse() });
                    } else if (nextKind === "field") {
                      const first = fields[0];
                      put(i, {
                        ...t,
                        use: null,
                        value: first
                          ? fieldRefOperand(first.namespace, first.field, {
                              source_node_id: first.namespace === "computed" ? first.source_node_id ?? null : null,
                            })
                          : fieldRefOperand("market", "change_pct"),
                      });
                    } else {
                      put(i, { ...t, use: null, value: expressionOperand("") });
                    }
                  }}
                />
              </Field>
              {sourceKind === "formula" ? (
                <FormulaPicker
                  use={t.use ?? (t.value?.kind === "formula" ? t.value.use : emptyUse())}
                  formulas={formulas}
                  editorContext={editorContext}
                  onChange={(use) => put(i, { ...t, value: null, use })}
                  onAddOutputs={
                    c.method !== "single"
                      ? (outputs) => addForOutputs(i, outputs)
                      : undefined
                  }
                  addLabel="排序项"
                />
              ) : (
                <ValueSpecEditor
                  value={t.value ?? fieldRefOperand("market", "change_pct")}
                  formulas={formulas}
                  fields={fields}
                  ariaPrefix={single ? "排序依据" : `排序项 ${i + 1}`}
                  onChange={(nextVal: ValueSpec) => {
                    if (nextVal.kind === "formula") {
                      put(i, { ...t, value: null, use: nextVal.use });
                    } else {
                      put(i, { ...t, use: null, value: nextVal });
                    }
                  }}
                />
              )}
              <div
                className={cn("grid gap-2", weighted && "grid-cols-[minmax(0,1fr)_84px]")}
              >
                <Field label="方向">
                  <Segmented
                    label="方向"
                    value={t.direction}
                    options={[
                      ["descending", "从高到低"],
                      ["ascending", "从低到高"],
                    ]}
                    onChange={(direction) => put(i, { ...t, direction })}
                  />
                </Field>
                {weighted && (
                  <Field label="权重">
                    <NumberInput
                      aria-label="权重"
                      value={t.weight}
                      onChange={(weight) => put(i, { ...t, weight })}
                    />
                  </Field>
                )}
              </div>
            </Item>
          );
        })}
      </div>

      <AddButtonRow>
        <AddButton
          onClick={() => {
            setOpen(c.terms.length);
            const nextMethod = c.method === "single" && c.terms.length >= 1 ? "lexicographic" : c.method;
            onChange({
              ...c,
              method: nextMethod,
              terms: [
                ...c.terms,
                { use: emptyUse(), direction: "descending", weight: 1 },
              ],
            });
          }}
        >
          添加排序项
        </AddButton>
      </AddButtonRow>

      <Section title="结果截取" aside={c.top_n != null ? `前 ${c.top_n} 只` : "全部保留"}>
        <div className="flex items-center gap-1">
          <Check
            label="仅保留前 N 只"
            checked={c.top_n != null}
            onChange={(checked) =>
              onChange({
                ...c,
                top_n: checked ? (c.top_n ?? 10) : null,
              })
            }
          />
          <HelpTip
            label="结果截取说明"
            content="排序后立即截取，不可计算成员不占前 N 名额，填 0 输出空集。若筛选后再截取请使用独立截取节点。"
          />
        </div>
        {c.top_n != null && (
          <Field label="保留前几只">
            <div className="w-32">
              <NumberInput
                aria-label="仅保留前 N 只数量"
                integer
                value={c.top_n}
                onChange={(v) => onChange({ ...c, top_n: v })}
              />
            </div>
          </Field>
        )}
      </Section>
    </>
  );
}

/** 可输入搜索的公式选择器（基于 Base UI Combobox）：支持按名称/ID/输出过滤与键盘导航。 */
function FormulaCombobox({
  value,
  formulas,
  onChange,
  placeholder = "选择公式",
  ariaLabel = "公式",
}: {
  value: string;
  formulas: Definition[];
  onChange: (id: string) => void;
  placeholder?: string;
  ariaLabel?: string;
}) {
  const items = useMemo(() => {
    const selected = formulas.find((f) => f.formula_id === value);
    const list: { value: string; label: string; hay: string; unavailable?: boolean }[] = [];
    if (value && !selected) {
      list.push({
        value,
        label: `${value}（不可用）`,
        hay: value.toLowerCase(),
        unavailable: true,
      });
    }
    for (const f of formulas) {
      list.push({
        value: f.formula_id,
        label: f.name,
        hay: [f.name, f.formula_id, ...f.outputs.map((o) => o.name)].join(" ").toLowerCase(),
      });
    }
    return list;
  }, [formulas, value]);

  const selectedItem = useMemo(
    () => items.find((item) => item.value === value) ?? null,
    [items, value],
  );

  return (
    <Combobox
      items={items}
      value={selectedItem}
      openOnInputClick
      autoHighlight
      isItemEqualToValue={(a, b) => a.value === b.value}
      itemToStringLabel={(item) => item.label}
      itemToStringValue={(item) => item.value}
      filter={(item, query) => {
        const needle = query.trim().toLowerCase();
        return !needle || item.hay.includes(needle);
      }}
      onValueChange={(next) => {
        if (next && !next.unavailable) onChange(next.value);
      }}
    >
      <ComboboxInputGroup>
        <ComboboxInput aria-label={ariaLabel} placeholder={placeholder} />
        <ComboboxTrigger aria-label={`展开${ariaLabel}列表`} />
      </ComboboxInputGroup>
      <ComboboxContent>
        <ComboboxEmpty>没有匹配的公式</ComboboxEmpty>
        <ComboboxList aria-label={ariaLabel} className="max-h-64 overflow-y-auto">
          {(item: (typeof items)[number]) => (
            <ComboboxItem key={item.value} value={item} disabled={item.unavailable}>
              {item.label}
            </ComboboxItem>
          )}
        </ComboboxList>
      </ComboboxContent>
    </Combobox>
  );
}

/** 筛选可直接用条件或勾选多个命名输出；排序只能用命名输出。参数与 K 线输入由引用共用。 */
function FormulaPicker({
  use,
  onChange,
  formulas,
  onAddOutputs,
  addLabel,
  forFilter = false,
  numericOnly = false,
  ariaPrefix = "",
  editorContext,
}: {
  use: FormulaUse;
  onChange: (u: FormulaUse) => void;
  formulas: Definition[];
  forFilter?: boolean;
  numericOnly?: boolean;
  onAddOutputs?: (outputs: string[]) => void;
  addLabel?: string;
  ariaPrefix?: string;
  editorContext?: EditorContext;
}) {
  const fields = useAvailableFields(editorContext);
  const [dynamicParamsOpen, setDynamicParamsOpen] = useState(
    () => Object.values(use.parameters).some((v) => typeof v !== "number"),
  );
  const def = formulas.find((f) => f.formula_id === use.formula_id);
  const filterOnly = def?.outputs.length === 0;
  const selectable = formulas.filter((f) => {
    const allowedByKind = numericOnly
      ? f.outputs.some((o) => o.kind === "number") || f.formula_id === use.formula_id
      : forFilter || f.outputs.length > 0;
    return allowedByKind && (!f.archived || f.formula_id === use.formula_id);
  });
  const [picked, setPicked] = useState<string[]>([]);
  const [presets, setPresets] = useState<Preset[]>([]);
  const labelWith = (name: string) => (ariaPrefix ? `${ariaPrefix} ${name}` : name);

  useEffect(() => {
    if (!def || def.parameters.length === 0) {
      setPresets([]);
      return;
    }
    const ctrl = new AbortController();
    Promise.resolve(api.presets(def.formula_id, { offset: 0, limit: 100 }, ctrl.signal))
      .then((res) => {
        if (!ctrl.signal.aborted && res && Array.isArray(res.items)) {
          setPresets(res.items);
        }
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setPresets([]);
      });
    return () => ctrl.abort();
  }, [def?.formula_id, def?.parameters.length]);
  const inputReq = useMemo(
    () =>
      def
        ? formulaInputRequirement(
            def.text,
            def.outputs.length > 0 && use.outputs.length > 0 ? use.outputs : undefined,
          )
        : { mode: "kline" as const, usesHistory: true, usesDragonBoard: false },
    [def, use.outputs],
  );
  const inputsFor = (d: Definition | undefined, outputs: readonly string[]): InputSpec => {
    if (!d) return use.inputs;
    const req = formulaInputRequirement(d.text, d.outputs.length > 0 && outputs.length > 0 ? outputs : undefined);
    if (req.mode === "closed_day") {
      return { ...use.inputs, period: "day", include_in_progress: false };
    }
    return use.inputs;
  };
  const pick = (id: string) => {
    const d = selectable.find((f) => f.formula_id === id);
    if (!d) return;
    const output = numericOnly
      ? d.outputs.find((o) => o.kind === "number")
      : (forFilter ? uniqueSignalOutput(d) : undefined) ?? d.outputs[0];
    const nextOutputs = output ? [output.name] : [];
    setPicked([]);
    onChange({
      ...use,
      formula_id: id,
      outputs: nextOutputs,
      parameters: Object.fromEntries(d.parameters.map((p) => [p.name, p.default])),
      inputs: inputsFor(d, nextOutputs),
    });
  };
  const inputs = use.inputs;
  const setInputs = (patch: Partial<InputSpec>) =>
    onChange({ ...use, inputs: { ...inputs, ...patch } });
  const closedDayMismatch =
    inputReq.mode === "closed_day" && (inputs.period !== "day" || inputs.include_in_progress);
  const multiOut = (def?.outputs.length ?? 0) > 1;
  const otherOutputs = (def?.outputs ?? []).filter(
    (o) => !use.outputs.includes(o.name),
  );
  return (
    <div className="flex flex-col gap-2.5">
      <div
        className={cn(
          "grid gap-2",
          multiOut && !forFilter && "grid-cols-[minmax(0,1fr)_minmax(0,0.75fr)]",
        )}
      >
        <Field
          label="公式"
          hint={!forFilter && filterOnly ? "仅筛选公式不能用于排序，请选择有命名输出的公式。" : undefined}
          aside={
            def && (
              <Link
                to="/formulas/$formulaId" params={{ formulaId: def.formula_id }}
                className="inline-flex items-center gap-0.5 font-normal text-foreground hover:underline"
              >
                打开公式
                <ArrowUpRight className="size-3" />
              </Link>
            )
          }
        >
          <FormulaCombobox
            ariaLabel={labelWith("公式")}
            value={!forFilter && filterOnly ? "" : use.formula_id}
            placeholder="选择公式"
            formulas={selectable}
            onChange={pick}
          />
        </Field>
        {multiOut && !forFilter && (
          <Field label="输出">
            <Select
              ariaLabel={labelWith("输出")}
              value={use.outputs[0] ?? ""}
              placeholder="输出"
              options={(def?.outputs ?? [])
                .filter((o) => !numericOnly || o.kind === "number" || o.name === use.outputs[0])
                .map((o) => [
                  o.name,
                  o.kind === "signal" ? `${o.name} · 信号` : o.name,
                ])}
              onChange={(output) =>
                onChange({ ...use, outputs: [output], inputs: inputsFor(def, [output]) })
              }
            />
          </Field>
        )}
      </div>

      {forFilter && filterOnly && (
        <p className="text-2xs text-muted-foreground">末尾表达式为真时通过，无需设置比较规则。</p>
      )}
      {forFilter && def && !filterOnly && (
        <Field label="选择输出">
          <CheckboxGroup
            aria-label="公式输出"
            className="flex flex-wrap gap-1.5"
            value={use.outputs}
            onValueChange={(selected) => {
              const outputs = def.outputs.map((item) => item.name).filter((name) => selected.includes(name));
              onChange({ ...use, outputs, inputs: inputsFor(def, outputs) });
            }}
          >
            <OutputOptions outputs={def.outputs} />
          </CheckboxGroup>
        </Field>
      )}

      {onAddOutputs && multiOut && otherOutputs.length > 0 && (
        <div className="flex flex-col gap-2 rounded-lg border border-dashed border-border-soft bg-inset/45 p-2.5">
          <span className="text-2xs text-muted-foreground">
            同一公式的其他输出，勾选后一次性追加为新{addLabel ?? "项"}
          </span>
          <CheckboxGroup aria-label="追加输出" className="flex flex-wrap gap-1.5" value={picked} onValueChange={setPicked}>
            <OutputOptions outputs={otherOutputs} />
          </CheckboxGroup>
          <Button
            size="sm"
            variant="ghost"
            className="w-full border-dashed border-input bg-card hover:border-foreground/35 hover:bg-accent/55 hover:text-foreground"
            disabled={!picked.length}
            onClick={() => {
              onAddOutputs(picked);
              setPicked([]);
            }}
          >
            <Plus />
            追加为新{addLabel ?? "项"}
            {picked.length > 0 ? `（${picked.length}）` : ""}
          </Button>
        </div>
      )}

      {def && def.parameters.length > 0 && (
        <div className="rounded-lg border border-border-soft bg-inset/50 p-2.5">
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="text-2xs font-medium text-muted-foreground">
              公式参数
            </span>
            <button
              type="button"
              onClick={() => setDynamicParamsOpen((v) => !v)}
              className="cursor-pointer text-2xs text-faint hover:text-foreground"
            >
              {dynamicParamsOpen ? "切换为固定数值输入" : "绑定字段/表达式参数"}
            </button>
          </div>
          {presets.length > 0 && (
            <div className="mb-2">
              <Field label="参数预设">
                <Select
                  ariaLabel={labelWith("参数预设")}
                  value=""
                  placeholder="套用参数预设"
                  options={presets.map((p) => [p.preset_id, p.name])}
                  onChange={(presetId) => {
                    const preset = presets.find((p) => p.preset_id === presetId);
                    if (!preset) return;
                    onChange({
                      ...use,
                      parameters: {
                        ...Object.fromEntries(def.parameters.map((p) => [p.name, p.default])),
                        ...preset.parameters,
                      },
                    });
                  }}
                />
              </Field>
            </div>
          )}
          {dynamicParamsOpen || Object.values(use.parameters).some((v) => typeof v !== "number") ? (
            <FormulaParameterBindings
              def={def}
              use={use}
              fields={fields}
              ariaPrefix={ariaPrefix}
              onChange={onChange}
            />
          ) : (
            <div className="grid grid-cols-2 gap-2">
              {def.parameters.map((p) => {
                const raw = use.parameters[p.name] ?? p.default;
                return (
                  <Field
                    key={`${use.formula_id}:${p.name}`}
                    label={p.name}
                    aside={`${p.minimum}–${p.maximum}`}
                  >
                    <NumberInput
                      aria-label={labelWith(p.name)}
                      integer={p.kind === "integer"}
                      value={typeof raw === "number" ? raw : p.default}
                      onChange={(v) =>
                        onChange({
                          ...use,
                          parameters: { ...use.parameters, [p.name]: v },
                        })
                      }
                    />
                  </Field>
                );
              })}
            </div>
          )}
        </div>
      )}

      {def && (
        <ReferenceSecurityPicker
          security={use.security}
          ariaPrefix={ariaPrefix}
          onChange={(security) => onChange({ ...use, security })}
        />
      )}

      {inputReq.mode !== "none" && (
        <Collapsible className="group overflow-hidden rounded-lg border border-border-soft bg-inset/35">
          <CollapsibleTrigger className="flex w-full cursor-pointer items-center gap-1.5 px-2.5 py-2 text-left text-2xs text-muted-foreground transition-colors select-none hover:bg-overlay/[.03] hover:text-foreground">
            <ChevronRight className="size-3 shrink-0 transition-transform group-data-open:rotate-90" />
            <SlidersHorizontal aria-hidden className="size-3 shrink-0 text-faint" />
            <span className="font-medium">
              {inputReq.mode === "closed_day" ? "已收盘日线输入" : "K 线输入"}
            </span>
            <span className="ml-auto flex min-w-0 items-center gap-1 truncate font-mono text-2xs text-faint">
                {inputReq.mode === "closed_day" ? (
                  <>
                    <span
                      className={cn(
                        "rounded px-1 py-0.5",
                        closedDayMismatch ? "bg-muted text-body" : "bg-card",
                      )}
                    >
                      {closedDayMismatch
                        ? `${nameOf(PERIODS, inputs.period)}${inputs.include_in_progress ? " · 含当前" : ""}`
                        : "已收盘日线"}
                    </span>
                    {inputReq.usesHistory && (
                      <span className="rounded bg-card px-1 py-0.5">{nameOf(ADJUST, inputs.adjustment)}</span>
                    )}
                    <span className="rounded bg-card px-1 py-0.5">{inputs.window} 根</span>
                  </>
                ) : (
                  <>
                    <span className="rounded bg-card px-1 py-0.5">{nameOf(PERIODS, inputs.period)}</span>
                    <span className="rounded bg-card px-1 py-0.5">{nameOf(ADJUST, inputs.adjustment)}</span>
                    <span className="rounded bg-card px-1 py-0.5">
                      {inputs.window} 根{inputs.include_in_progress ? " · 含当前" : ""}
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
                  onClick={() => setInputs({ period: "day", include_in_progress: false })}
                >
                  改为已收盘日线
                </Button>
              </div>
            )}
            <div className="grid grid-cols-2 gap-2">
              <Field label="周期">
                <Select
                  ariaLabel="周期"
                  value={inputs.period}
                  options={inputReq.mode === "closed_day" ? [["day", "日线"]] : PERIODS}
                  disabled={inputReq.mode === "closed_day" && !closedDayMismatch}
                  onChange={(period) =>
                    setInputs(
                      inputReq.mode === "closed_day"
                        ? { period, include_in_progress: false }
                        : { period },
                    )
                  }
                />
              </Field>
              <Field label="窗口根数">
                <NumberInput
                  aria-label="窗口根数"
                  integer
                  value={inputs.window}
                  onChange={(window) => setInputs({ window })}
                />
              </Field>
            </div>
            {(inputReq.mode === "kline" || inputReq.usesHistory) && (
              <Field label="复权">
                <Segmented
                  label="复权"
                  value={inputs.adjustment}
                  options={ADJUST}
                  onChange={(adjustment) => setInputs({ adjustment })}
                />
              </Field>
            )}
            {inputReq.mode === "kline" ? (
              <Check
                label="包含未完成的当前 K 线"
                checked={inputs.include_in_progress}
                onChange={(include_in_progress) => setInputs({ include_in_progress })}
              />
            ) : (
              <p className="text-2xs text-faint">
                逐日事件仅支持已收盘日线，不含未完成的当前 K 线
                {inputReq.usesDragonBoard ? "；龙虎榜最多回看 60 个交易日" : ""}。
              </p>
            )}
          </CollapsibleContent>
        </Collapsible>
      )}
    </div>
  );
}

const isBookPricingMode = (mode: Mode) =>
  mode === "bid" || mode === "ask" || mode === "counterparty" || mode === "same_side";
const BOOK_PRICING_DISABLED_SESSIONS = {
  opening_auction: false,
  closing_auction: false,
  pre_submit: false,
} as const;

function priceSummary(p: Pricing): string {
  const name = nameOf(MODES, p.mode);
  let base: string;
  if (isBookPricingMode(p.mode)) base = `${name} 第 ${p.rank ?? 1} 档`;
  else if (p.mode === "fixed") base = p.price ? `${p.price} 元` : "未填价格";
  else if (p.mode === "field") base = p.value?.kind === "field" ? `字段 ${p.value.field}` : "未选字段";
  else if (p.mode === "formula") {
    base =
      p.value?.kind === "formula"
        ? `公式 ${p.value.output ?? p.value.use.formula_id}`
        : p.value?.kind === "expression"
          ? `表达式 ${p.value.text || "未填"}`
          : "未选公式";
  } else base = name;
  const offset = pricingOffsetLabel(p);
  return offset ? `${base} ${offset}` : base;
}

function RuleForm({
  rule,
  action,
  formulas,
  editorContext,
  maxBuyCount,
  onMaxBuyCountChange,
  onChange,
}: {
  rule: TradeRule;
  action: TradeAction;
  formulas: readonly Definition[];
  editorContext?: EditorContext;
  maxBuyCount: number | null;
  onMaxBuyCountChange: (v: number | null) => void;
  onChange: (r: TradeRule) => void;
}) {
  const p = rule.pricing ?? defaultRule().pricing!;
  const book = isBookPricingMode(p.mode);
  const fields = useAvailableFields(editorContext);
  const offsetMode = p.offset_mode ?? "none";
  const setMode = (mode: Mode) => {
    const toBook = isBookPricingMode(mode);
    const keepOffset = {
      offset_mode: offsetMode,
      offset_value: p.offset_value ?? "0",
    };
    let pricing: Pricing;
    if (toBook) {
      pricing = { mode, rank: p.rank ?? 1, price: null, value: null, ...keepOffset };
    } else if (mode === "fixed") {
      pricing = { mode, rank: null, price: p.price ?? "", value: null, ...keepOffset };
    } else if (mode === "field") {
      const nextVal: ValueSpec =
        p.value?.kind === "field" ? p.value : fieldRefOperand("market", "last");
      pricing = { mode, rank: null, price: null, value: nextVal, ...keepOffset };
    } else if (mode === "formula") {
      const firstDef = formulas.find((f) => !f.archived && f.outputs.some((o) => o.kind === "number"));
      const firstNumOut = firstDef?.outputs.find((o) => o.kind === "number");
      const defaultFormulaVal: ValueSpec =
        p.value?.kind === "formula" || p.value?.kind === "expression"
          ? p.value
          : firstDef && firstNumOut
            ? formulaOperand(
                {
                  ...emptyUse(),
                  formula_id: firstDef.formula_id,
                  outputs: [firstNumOut.name],
                },
                firstNumOut.name,
              )
            : expressionOperand("DYNAINFO(3)");
      pricing = { mode, rank: null, price: null, value: defaultFormulaVal, ...keepOffset };
    } else {
      pricing = { mode, rank: null, price: null, value: null, ...keepOffset };
    }
    onChange({
      ...rule,
      pricing,
      ...(toBook ? BOOK_PRICING_DISABLED_SESSIONS : {}),
    });
  };
  const offsetSummary = pricingOffsetLabel(p);
  const nonDefaultMore: string[] = [];
  if (action === "buy" && maxBuyCount != null) nonDefaultMore.push(`限买 ${maxBuyCount} 只`);
  if (offsetSummary) nonDefaultMore.push(`偏移 ${offsetSummary}`);
  if ((rule.priority ?? 0) !== 0) nonDefaultMore.push(`优先级 ${rule.priority}`);
  if (rule.shortage_policy === "skip") nonDefaultMore.push("不足跳过");
  if (rule.opening_auction) nonDefaultMore.push("开盘竞价");
  if (rule.closing_auction) nonDefaultMore.push("收盘竞价");
  if (rule.pre_submit) nonDefaultMore.push("提前提交");

  const pctDisplayValue =
    offsetMode === "pct"
      ? (() => {
          const n = Number(p.offset_value ?? "0");
          return Number.isFinite(n) ? String(toUnitDisplayValue(n, "percent")) : String(p.offset_value ?? "0");
        })()
      : String(p.offset_value ?? "0");

  return (
    <>
      <Section title="定价规则" aside={priceSummary(p)}>
        <Field label="价格基准">
          <Select ariaLabel="价格基准" value={p.mode} options={MODES} onChange={setMode} />
        </Field>
        {book && (
          <Field label="档位">
            <Segmented
              label="档位"
              value={String(p.rank ?? 1)}
              options={["1", "2", "3", "4", "5"].map((r) => [r, `${r} 档`])}
              onChange={(r) =>
                onChange({ ...rule, pricing: { ...p, rank: Number(r) } })
              }
            />
          </Field>
        )}
        {p.mode === "fixed" && (
          <Field label="价格（元）">
            <Input
              className="font-mono"
              inputMode="decimal"
              placeholder="例如 12.34"
              value={String(p.price ?? "")}
              onChange={(e) =>
                onChange({
                  ...rule,
                  pricing: { ...p, price: e.target.value.trim() },
                })
              }
            />
          </Field>
        )}
        {p.mode === "field" && (
          <Field label="价格字段">
            <ValueSpecEditor
              value={p.value?.kind === "field" ? p.value : fieldRefOperand("market", "last")}
              formulas={formulas}
              fields={fields}
              ariaPrefix="定价字段"
              defaultUnit="yuan"
              allowSignal={false}
              allowedKinds={["field"]}
              onChange={(nextVal) => onChange({ ...rule, pricing: { ...p, value: nextVal } })}
            />
          </Field>
        )}
        {p.mode === "formula" && (
          <Field label="价格公式">
            <ValueSpecEditor
              value={
                p.value?.kind === "formula" || p.value?.kind === "expression"
                  ? p.value
                  : expressionOperand("DYNAINFO(3)")
              }
              formulas={formulas}
              fields={fields}
              ariaPrefix="定价公式"
              defaultUnit="yuan"
              allowSignal={false}
              allowedKinds={["formula", "expression"]}
              onChange={(nextVal) => onChange({ ...rule, pricing: { ...p, value: nextVal } })}
            />
          </Field>
        )}
      </Section>

      <Section title="执行方式">
        <Field label="确认方式">
          <Segmented
            label="确认方式"
            value={rule.confirmation ?? "manual"}
            options={[
              ["manual", "人工确认"],
              ["auto", "自动确认"],
            ]}
            onChange={(confirmation) => onChange({ ...rule, confirmation })}
          />
        </Field>
        {rule.confirmation === "auto" && (
          <Banner tone="warn" variant="inline" className="items-start rounded-lg px-2.5 py-1.5">
            触发本轮的入口允许提交时，本节点生成的计划会自动发送原单；实时定价依据过期时自动放弃。
          </Banner>
        )}
      </Section>

      <CollapsibleSection
        title="更多设置"
        summary={nonDefaultMore.length ? nonDefaultMore.join(" · ") : "默认"}
      >
        {action === "buy" && (
          <Field
            label="本次最多买入（只）"
            tip="留空表示不限。按本轮、本节点与各单元分别计数，停牌或无法合法申报时按序递补。"
          >
            <div className="w-36">
              <Input
                aria-label="本次最多买入（只）"
                className="font-mono"
                inputMode="numeric"
                placeholder="不限"
                value={maxBuyCount == null ? "" : String(maxBuyCount)}
                onChange={(e) => {
                  const raw = e.target.value.trim();
                  if (!raw) {
                    onMaxBuyCountChange(null);
                    return;
                  }
                  const parsed = Number(raw);
                  if (Number.isInteger(parsed) && parsed > 0) {
                    onMaxBuyCountChange(parsed);
                  }
                }}
              />
            </div>
          </Field>
        )}

        <Field
          label="价格偏移"
          tip="偏移后按 0.01 元四舍五入并复核涨跌停。比例输入百分数，例如 2 表示 +2%。"
        >
          <div className="flex flex-col gap-2">
            <Segmented
              label="价格偏移方式"
              value={offsetMode}
              options={[
                ["none", "不偏移"],
                ["amount", "按金额（元）"],
                ["pct", "按比例（%）"],
              ]}
              onChange={(nextMode) =>
                onChange({
                  ...rule,
                  pricing: {
                    ...p,
                    offset_mode: nextMode,
                    offset_value: nextMode === "none" ? "0" : (p.offset_value ?? "0"),
                  },
                })
              }
            />
            {offsetMode !== "none" && (
              <div className="w-36">
                <Input
                  aria-label={offsetMode === "amount" ? "金额偏移（元）" : "比例偏移（%）"}
                  className="font-mono"
                  inputMode="decimal"
                  placeholder={offsetMode === "amount" ? "如 0.05" : "如 2"}
                  value={pctDisplayValue}
                  onChange={(e) => {
                    const raw = e.target.value.trim();
                    if (offsetMode === "pct") {
                      const parsed = Number(raw);
                      const ratio =
                        raw !== "" && Number.isFinite(parsed)
                          ? String(fromUnitDisplayValue(parsed, "percent"))
                          : raw;
                      onChange({
                        ...rule,
                        pricing: { ...p, offset_mode: "pct", offset_value: ratio },
                      });
                    } else {
                      onChange({
                        ...rule,
                        pricing: { ...p, offset_mode: "amount", offset_value: raw },
                      });
                    }
                  }}
                />
              </div>
            )}
          </div>
        </Field>

        <Field label="优先级" tip="数字越小优先级越高，默认 0。同级冲突时跳过该股票。">
          <div className="w-28">
            <NumberInput
              aria-label="优先级"
              integer
              value={rule.priority ?? 0}
              onChange={(priority) => onChange({ ...rule, priority })}
            />
          </div>
        </Field>

        <Field label="数量不足处理" tip="资金、单股上限或可卖量不足时的处理方式。">
          <Segmented
            label="数量不足处理"
            value={rule.shortage_policy ?? "best_effort"}
            options={[
              ["best_effort", "尽量执行"],
              ["skip", "整笔跳过"],
            ]}
            onChange={(shortage_policy) => onChange({ ...rule, shortage_policy })}
          />
        </Field>

        <Field
          label="下单时段"
          aside={sessionsText(rule)}
          tip={book ? "盘口档位只在连续竞价时段有效，不能用于集合竞价或预埋。" : undefined}
        >
          <div className="flex flex-col gap-1.5">
            {TRADING_SESSIONS.map((item) => {
              const checked = item.id === "continuous" || !!rule[item.id];
              const disabled = item.id === "continuous" || book;
              return (
                <Label
                  key={item.id}
                  className={cn(
                    "flex cursor-pointer items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs font-normal transition-colors",
                    checked
                      ? "border-primary/30 bg-primary/[.05]"
                      : "border-border-soft bg-card hover:border-input",
                    disabled && "cursor-default opacity-75",
                  )}
                >
                  <Checkbox
                    aria-label={item.label}
                    className="size-3.5"
                    checked={checked}
                    disabled={disabled}
                    onCheckedChange={(v) => {
                      if (item.id !== "continuous") {
                        onChange({ ...rule, [item.id]: v });
                      }
                    }}
                  />
                  <span className="inline-flex min-w-0 flex-1 items-center gap-1">
                    <span className="truncate font-medium text-foreground">{item.label}</span>
                    <HelpTip content={item.note} label={`${item.label}说明`} />
                  </span>
                  <span className="shrink-0 font-mono text-2xs text-faint">{item.window}</span>
                </Label>
              );
            })}
          </div>
        </Field>
      </CollapsibleSection>
    </>
  );
}
