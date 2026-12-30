import { ArrowLeftRight, CircleEqual, CircleMinus, CirclePlus, UserCheck, Zap } from "lucide-react";
import { useState } from "react";

import type { GraphNode, Pricing as ResourcePricing, TradeSizing as TradeSizingOutput, ValueSpecOutput } from "@/shared/api/resources";
import { getTradeRules, useFieldCatalog } from "@/shared/lib/field-catalog";
import {
  fromUnitDisplayValue,
  PRICING_MODE_LABEL,
  pricingOffsetLabel,
  sessionsText,
  toUnitDisplayValue,
  TRADE_ACTION_LABEL,
  TRADING_SESSIONS,
  VALUE_UNIT_SUFFIX,
} from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";
import { Checkbox } from "@/shared/ui/checkbox";
import { Input } from "@/shared/ui/input";
import { Label } from "@/shared/ui/label";
import { NumberInput } from "@/shared/ui/number-input";

import {
  constantOperand,
  defaultPricing,
  defaultPricingForMode,
  defaultRule,
  defaultSizingForMode,
  defaultTradeSizing,
  emptyUse,
  expressionOperand,
  fieldRefOperand,
  formulaOperand,
  SET_STAT_LABELS,
  type TradeRule,
  type TradeSizing,
  type ValueSpec,
  type ValueUnit,
} from "../lib/graph";
import { unitLabel, unitLabelWithType } from "../lib/node-summary-helpers";
import { operandText } from "../lib/route-rules";
import { CollapsibleSection, Field, HelpTip, Section, Segmented, Select } from "../inspector-primitives";
import { useAvailableFields, ValueSpecEditor, type EditorContext } from "../value-spec-editor";
import { CompactSizingValue, UnitPickerList } from "./shared";
import type { Catalog, NodeConfigOf, NodeDescriptor, NodeInspectorProps, NodeVisual } from "./types";

type Pricing = TradeRule["pricing"];
type Mode = Pricing["mode"];
type AnyTradeRule = TradeRule | Extract<GraphNode["config"], { kind: "trade" }>["rule"];

const MODES: [Mode, string][] = Object.entries(PRICING_MODE_LABEL) as [Mode, string][];

function pricingModeOptions(action: NodeConfigOf<"trade">["action"], currentMode: Mode): [Mode, string][] {
  const options: [Mode, string][] = [];
  for (const [mode, label] of MODES) {
    if (mode === "bid" || mode === "ask") {
      if (mode === currentMode) options.push([mode, label]);
      continue;
    }
    if (mode === "counterparty") {
      options.push([
        mode,
        action === "buy" ? "对手盘口（卖盘）" : action === "sell" ? "对手盘口（买盘）" : label,
      ]);
      continue;
    }
    if (mode === "same_side") {
      options.push([
        mode,
        action === "buy" ? "同侧盘口（买盘）" : action === "sell" ? "同侧盘口（卖盘）" : label,
      ]);
      continue;
    }
    options.push([mode, label]);
  }
  return options;
}

const isBookPricingMode = (mode: Mode) => getTradeRules().book_pricing_modes.includes(mode);
const BOOK_PRICING_DISABLED_SESSIONS = {
  opening_auction: false,
  closing_auction: false,
  pre_submit: false,
} as const;

function priceSummary(p: Pricing): string {
  const name = PRICING_MODE_LABEL[p.mode];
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
  const parts = [offset ? `${base} ${offset}` : base];
  if (p.clamp_to_limits) parts.push("超涨跌停截断");
  return parts.join(" · ");
}

function pricingShortLabel(p: TradeRule["pricing"] | ResourcePricing): string {
  let base: string;
  if (p.mode === "counterparty") {
    base = `对手 ${p.rank ?? 1} 档`;
  } else if (p.mode === "same_side") {
    base = `同侧 ${p.rank ?? 1} 档`;
  } else if (p.mode === "bid" || p.mode === "ask") {
    base = `${PRICING_MODE_LABEL[p.mode].slice(0, 1)} ${p.rank ?? 1} 档`;
  } else if (p.mode === "fixed") {
    base = p.price ? `固定 ${p.price} 元` : "固定未填";
  } else if (p.mode === "field") {
    base = p.value?.kind === "field" ? `字段 ${p.value.field}` : PRICING_MODE_LABEL.field;
  } else if (p.mode === "formula") {
    base =
      p.value?.kind === "formula"
        ? `公式 ${p.value.output ?? p.value.use.formula_id}`
        : p.value?.kind === "expression"
          ? `表达式 ${p.value.text || "未填"}`
          : PRICING_MODE_LABEL.formula;
  } else {
    base = PRICING_MODE_LABEL[p.mode] ?? p.mode;
  }
  const offset = pricingOffsetLabel(p);
  const label = offset ? `${base} ${offset}` : base;
  return p.clamp_to_limits ? `${label} 截断` : label;
}

function formatPctRatio(ratio: number): string {
  const pct = Number((ratio * 100).toFixed(4));
  return `${pct}%`;
}

function shortValueSpecLabel(
  spec: ValueSpec | ValueSpecOutput | null | undefined,
  kind: "shares" | "yuan" | "percent",
): string {
  if (!spec) return "未填";
  if (spec.kind === "constant") {
    if (kind === "percent") return formatPctRatio(spec.value);
    if (kind === "yuan") return `${spec.value} 元`;
    return `${spec.value} 股`;
  }
  if (spec.kind === "field") return spec.field;
  if (spec.kind === "expression") return spec.text.trim() ? `表达式(${spec.text.trim().slice(0, 12)})` : "表达式";
  if (spec.kind === "set_stat") return SET_STAT_LABELS[spec.stat] ?? spec.stat;
  return spec.output ? `公式(${spec.output})` : "公式";
}

function tradeSizingSummaryParts(
  action: "buy" | "sell" | "rebalance",
  sizing: TradeSizing | TradeSizingOutput | undefined,
  maxBuyCount?: number | null,
): string[] {
  const parts: string[] = [];
  const mode = sizing?.mode;
  const val = sizing?.value ?? null;
  if (action === "buy") {
    if (mode === "fixed_amount") parts.push(`买入 ${shortValueSpecLabel(val, "yuan")}`);
    else if (mode === "total_assets_pct") {
      parts.push(`总资产 ${shortValueSpecLabel(val, "percent")}`);
      if (sizing?.scale_with_position_limit === false) parts.push("不随总仓位缩放");
    } else if (mode === "equal_budget") {
      parts.push(`平分剩余预算 ${shortValueSpecLabel(val, "percent")}`);
      if (sizing?.reserve_for_remaining_quota) parts.push("按剩余名额留余");
    } else parts.push(`买 ${shortValueSpecLabel(val, "shares")}`);
    if (maxBuyCount != null) parts.push(`限买 ${maxBuyCount} 只`);
  } else if (action === "sell") {
    if (mode === "all") parts.push("全部卖出");
    else if (mode === "fixed_amount") parts.push(`卖出 ${shortValueSpecLabel(val, "yuan")}`);
    else if (mode === "position_pct") parts.push(`持仓 ${shortValueSpecLabel(val, "percent")}`);
    else if (mode === "sellable_pct") parts.push(`可卖 ${shortValueSpecLabel(val, "percent")}`);
    else parts.push(`卖 ${shortValueSpecLabel(val, "shares")}`);
  } else {
    if (mode === "target_value") parts.push(`目标市值 ${shortValueSpecLabel(val, "yuan")}`);
    else if (mode === "target_weight_pct") {
      parts.push(`目标仓位 ${shortValueSpecLabel(val, "percent")}`);
      if (sizing?.scale_with_position_limit === false) parts.push("不随总仓位缩放");
    } else if (mode === "equal_weight_batch") {
      parts.push(`本批等权 ${shortValueSpecLabel(val, "percent")}`);
      if (sizing?.scale_with_position_limit === false) parts.push("不随总仓位缩放");
    } else parts.push(`目标 ${shortValueSpecLabel(val, "shares")}`);
    if (sizing?.direction === "buy_only") parts.push("仅买入");
    else if (sizing?.direction === "sell_only") parts.push("仅卖出");
    if (sizing?.min_delta) {
      const unitKind =
        sizing.min_delta_unit === "shares" ? "shares" : sizing.min_delta_unit === "weight_pct" ? "percent" : "yuan";
      parts.push(`差额≥${shortValueSpecLabel(sizing.min_delta, unitKind)}`);
    }
  }
  return parts;
}

function tradeRuleSummaryParts(
  rule: AnyTradeRule,
  opts?: { includeConfirmation?: boolean },
): string[] {
  const parts: string[] = [
    pricingShortLabel(
      rule.pricing ?? {
        mode: "previous_close",
        rank: null,
        price: null,
        value: null,
        offset_mode: "none",
        offset_value: "0",
        clamp_to_limits: false,
      },
    ),
  ];
  if (opts?.includeConfirmation ?? true) {
    parts.push(rule.confirmation === "auto" ? "自动提交" : "人工确认");
  }
  if ((rule.priority ?? 0) !== 0) parts.push(`优先级 ${rule.priority}`);
  if (rule.shortage_policy === "skip") parts.push("不足跳过");
  if (rule.opening_auction) parts.push("开盘竞价");
  if (rule.closing_auction) parts.push("收盘竞价");
  if (rule.pre_submit) parts.push("提前提交");
  return parts;
}

const SIZING_MODE_LABEL: Record<TradeSizing["mode"], string> = {
  fixed_shares: "固定股数",
  fixed_amount: "固定金额",
  total_assets_pct: "占总资产比例",
  equal_budget: "平分剩余预算",
  all: "全部卖出",
  position_pct: "持仓比例",
  sellable_pct: "可卖比例",
  target_shares: "目标股数",
  target_value: "目标市值",
  target_weight_pct: "目标仓位比例",
  equal_weight_batch: "本批等权",
};

function sizingOptionsForAction(action: NodeConfigOf<"trade">["action"]): [TradeSizing["mode"], string][] {
  const rules = getTradeRules();
  const modes =
    action === "buy"
      ? rules.buy_sizing_modes
      : action === "sell"
        ? rules.sell_sizing_modes
        : rules.rebalance_sizing_modes;
  return modes.map((mode) => [mode as TradeSizing["mode"], SIZING_MODE_LABEL[mode as TradeSizing["mode"]] ?? mode]);
}

function sizingDefaultUnit(mode: TradeSizing["mode"]): ValueUnit {
  if (mode === "fixed_shares" || mode === "target_shares") return "shares";
  if (mode === "fixed_amount" || mode === "target_value") return "yuan";
  return "percent";
}

function sizingValueMeta(mode: TradeSizing["mode"]): { label: string; hint: string } {
  switch (mode) {
    case "fixed_shares":
      return { label: "买入股数", hint: "在当前持仓基础上增量买入，允许给已有持仓加仓。" };
    case "fixed_amount":
      return { label: "买入预算", hint: "含预计买入费用，按委托限价换算股数；停牌股票不重分预算。" };
    case "total_assets_pct":
      return { label: "占总资产比例", hint: "同批次按同一单元总资产基准逐股计算预算，默认随单元生效总仓位上限等比缩放。" };
    case "equal_budget":
      return { label: "使用剩余预算比例", hint: "在单元总仓位上限约束的可增持预算内，按该比例（默认 100%）平分给本批股票。" };
    case "position_pct":
      return { label: "持仓比例", hint: "按当前实际持仓股数比例减持，受可卖量约束。" };
    case "sellable_pct":
      return { label: "可卖比例", hint: "按当前可卖股数比例减持。" };
    case "target_shares":
      return { label: "目标股数", hint: "期望达到的总持仓股数，填 0 表示清仓。" };
    case "target_value":
      return { label: "目标市值", hint: "按当前有效估值换算目标股数，填 0 表示清仓。" };
    case "target_weight_pct":
      return { label: "目标仓位", hint: "按单元总资产与当前有效估值换算目标仓位。" };
    case "equal_weight_batch":
      return {
        label: "总仓位比例",
        hint: "将指定总资产比例平分为每只输入股票的目标权重；资金不足时按差额同比例缩减。",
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
  c: NodeConfigOf<"trade">;
  catalog: Catalog;
  editorContext?: EditorContext;
  onChange: (next: NodeConfigOf<"trade">) => void;
}) {
  useFieldCatalog();
  const fields = useAvailableFields(editorContext);
  const scope = c.unit_scope ?? "fixed";
  const ids = c.unit_ids ?? [];
  const units = catalog.units.filter((u) => !u.archived || ids.includes(u.unit_id));
  const sizing = c.sizing ?? defaultTradeSizing(c.action);
  const rule = c.rule ?? defaultRule(c.action);
  const p = rule.pricing ?? defaultRule().pricing!;
  const book = isBookPricingMode(p.mode);
  const offsetMode = p.offset_mode ?? "none";

  const modeOptions = sizingOptionsForAction(c.action);
  const modeLabel = c.action === "buy" ? "买入方式" : c.action === "sell" ? "卖出方式" : "调仓方式";
  const needsValue = sizing.mode !== "all";
  const supportsPositionLimitScale =
    (c.action === "buy" && sizing.mode === "total_assets_pct") ||
    (c.action === "rebalance" &&
      (sizing.mode === "target_weight_pct" || sizing.mode === "equal_weight_batch"));
  const supportsReserveQuota = c.action === "buy" && sizing.mode === "equal_budget";
  const sizingUnit = sizingDefaultUnit(sizing.mode);
  const currentValue = sizing.value ?? constantOperand(0, sizingUnit);
  const valueMeta =
    c.action === "sell" && sizing.mode === "fixed_shares"
      ? { label: "卖出股数", hint: "在当前持仓基础上减持，受 T+1 可卖量与申报步长约束。" }
      : c.action === "sell" && sizing.mode === "fixed_amount"
        ? { label: "卖出金额", hint: "按委托限价换算股数，卖出费用另行扣除。" }
        : sizingValueMeta(sizing.mode);

  const updateSizingValue = (nextVal: ValueSpec) => {
    onChange({
      ...c,
      sizing: {
        ...sizing,
        value: nextVal,
      },
    });
  };

  const setRule = (nextRule: TradeRule) => onChange({ ...c, rule: nextRule });

  const setPricingMode = (mode: Mode) => {
    const toBook = isBookPricingMode(mode);
    const base = defaultPricingForMode(mode);
    const pricing: Pricing = {
      ...base,
      offset_mode: offsetMode,
      offset_value: p.offset_value ?? base.offset_value,
      clamp_to_limits: p.clamp_to_limits ?? false,
    };
    if (toBook && p.rank != null) pricing.rank = p.rank;
    else if (mode === "fixed" && p.price) pricing.price = p.price;
    else if (mode === "field") {
      pricing.value = p.value?.kind === "field" ? p.value : base.value ?? fieldRefOperand("market", "last");
    } else if (mode === "formula") {
      if (p.value?.kind === "formula" || p.value?.kind === "expression") {
        pricing.value = p.value;
      } else {
        const firstDef = catalog.formulas.find((f) => !f.archived && f.outputs.some((o) => o.kind === "number"));
        const firstNumOut = firstDef?.outputs.find((o) => o.kind === "number");
        pricing.value =
          firstDef && firstNumOut
            ? formulaOperand(
                {
                  ...emptyUse(),
                  formula_id: firstDef.formula_id,
                  outputs: [firstNumOut.name],
                  parameters: Object.fromEntries(firstDef.parameters.map((param) => [param.name, constantOperand(param.default)])),
                },
                firstNumOut.name,
              )
            : base.value ?? expressionOperand("DYNAINFO(3)");
      }
    }
    setRule({
      ...rule,
      pricing,
      ...(toBook ? BOOK_PRICING_DISABLED_SESSIONS : {}),
    });
  };

  const [sizingDynamic, setSizingDynamic] = useState(() => currentValue.kind !== "constant");
  const isSizingDynamic = sizingDynamic || currentValue.kind !== "constant";
  const sizingSuffix = VALUE_UNIT_SUFFIX[sizingUnit];
  const minDeltaUnit = sizing.min_delta_unit ?? "amount";
  const minDeltaDefaultUnit: ValueUnit =
    minDeltaUnit === "shares" ? "shares" : minDeltaUnit === "weight_pct" ? "percent" : "yuan";

  const pricingOptions = pricingModeOptions(c.action, p.mode);
  const priorityValue = rule.priority ?? 0;
  const activeTradeNodeCount = editorContext?.graph
    ? editorContext.graph.nodes.filter((n) => n.enabled !== false && n.config.kind === "trade").length
    : undefined;
  const offsetSummary = pricingOffsetLabel(p);
  const nonDefaultMore: string[] = [];
  if (c.action === "buy" && c.max_buy_count != null) nonDefaultMore.push(`限买 ${c.max_buy_count} 只`);
  if (c.action === "rebalance" && sizing.min_delta != null) {
    nonDefaultMore.push(`最小差额 ${operandText(sizing.min_delta, catalog.formulas)}`);
  }
  if (offsetSummary) nonDefaultMore.push(`偏移 ${offsetSummary}`);
  if (p.clamp_to_limits) nonDefaultMore.push("超涨跌停截断");
  if (rule.shortage_policy === "skip") nonDefaultMore.push("不足跳过");
  if (rule.opening_auction) nonDefaultMore.push("开盘竞价");
  if (rule.closing_auction) nonDefaultMore.push("收盘竞价");
  if (rule.pre_submit) nonDefaultMore.push("提前提交");
  if (priorityValue !== 0) nonDefaultMore.push(`优先级 ${priorityValue}`);

  const pctDisplayValue =
    offsetMode === "pct"
      ? (() => {
          const n = Number(p.offset_value ?? "0");
          return Number.isFinite(n) ? String(toUnitDisplayValue(n, "percent")) : String(p.offset_value ?? "0");
        })()
      : String(p.offset_value ?? "0");

  return (
    <>
      <Segmented
        label="操作类型"
        value={c.action}
        options={[
          ["buy", "买入"],
          ["sell", "卖出"],
          ["rebalance", "调仓"],
        ]}
        renderIndicator={(action, active) => (
          <i
            aria-hidden
            className={cn(
              "size-1.5 shrink-0 rounded-full",
              action === "buy" ? "bg-buy" : action === "sell" ? "bg-sell" : "bg-info",
              !active && "opacity-55",
            )}
          />
        )}
        onChange={(nextAction) => {
          setSizingDynamic(false);
          const isDefaultPreviousClose =
            rule.pricing?.mode === "previous_close" &&
            (rule.pricing.offset_mode ?? "none") === "none" &&
            !rule.pricing.clamp_to_limits;
          const isDefaultRebalanceCounterparty =
            c.action === "rebalance" &&
            rule.pricing?.mode === "counterparty" &&
            (rule.pricing.rank ?? 1) === 1 &&
            (rule.pricing.offset_mode ?? "none") === "none" &&
            !rule.pricing.clamp_to_limits;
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

      <Section
        title="交易单元"
        tip="指定单元：对所选交易单元执行。沿用输入归属：沿用上游股票集合携带的交易单元归属，各单元独立规划。"
        aside={
          scope === "fixed"
            ? units.length
              ? `已选 ${ids.length} / ${units.length}`
              : undefined
            : "沿用上游"
        }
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
        {scope === "fixed" && (
          <UnitPickerList
            ariaLabel="目标交易单元"
            units={units}
            selectedIds={ids}
            onChange={(unit_ids) => onChange({ ...c, unit_ids })}
          />
        )}
      </Section>

      <Section title="委托参数" aside={priceSummary(p)}>
        <div
          className={cn(
            "grid gap-2",
            needsValue && !isSizingDynamic && "grid-cols-2 items-start",
          )}
        >
          <Field label={modeLabel}>
            <Select
              ariaLabel={modeLabel}
              value={sizing.mode}
              options={modeOptions}
              onChange={(nextMode) => {
                setSizingDynamic(false);
                onChange({
                  ...c,
                  sizing: defaultSizingForMode(nextMode, sizing),
                });
              }}
            />
          </Field>
          {needsValue && (
            <Field
              label={valueMeta.label}
              tip={valueMeta.hint || undefined}
              aside={
                <button
                  type="button"
                  onClick={() => {
                    if (isSizingDynamic) {
                      setSizingDynamic(false);
                      if (currentValue.kind !== "constant") {
                        updateSizingValue(constantOperand(0, sizingUnit));
                      }
                    } else {
                      setSizingDynamic(true);
                    }
                  }}
                  className="cursor-pointer font-sans text-2xs text-muted-foreground transition-colors hover:text-foreground"
                >
                  {isSizingDynamic ? "改为固定值" : "动态值"}
                </button>
              }
            >
              {isSizingDynamic ? (
                <ValueSpecEditor
                  value={currentValue}
                  formulas={catalog.formulas}
                  fields={fields}
                  ariaPrefix="交易数量"
                  defaultUnit={sizingUnit}
                  lockUnit
                  allowSignal={false}
                  onChange={updateSizingValue}
                />
              ) : (
                <div className="relative">
                  <NumberInput
                    aria-label="交易数量 数值"
                    integer={sizingUnit === "shares"}
                    className={cn(sizingSuffix && "pr-7")}
                    value={toUnitDisplayValue(currentValue.value, sizingUnit)}
                    onChange={(display) =>
                      updateSizingValue(constantOperand(fromUnitDisplayValue(display, sizingUnit), sizingUnit))
                    }
                  />
                  {sizingSuffix && (
                    <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 font-mono text-2xs text-faint">
                      {sizingSuffix}
                    </span>
                  )}
                </div>
              )}
            </Field>
          )}
        </div>
        {supportsPositionLimitScale && (
          <Label className="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset/45 px-2.5 py-2 text-xs font-normal text-foreground transition-colors hover:bg-inset/70">
            <span className="inline-flex min-w-0 items-center gap-1">
              <span className="truncate font-medium">随总仓位上限缩放</span>
              <HelpTip
                label="随总仓位上限缩放说明"
                content="默认开启。按比例计算的目标仓位或预算会乘以交易单元当前生效的总仓位上限（例如上限 50% 时，原 20% 缩放为 10%）。"
              />
            </span>
            <Checkbox
              aria-label="随总仓位上限缩放"
              className="size-3.5 shrink-0"
              checked={sizing.scale_with_position_limit ?? true}
              onCheckedChange={(checked) =>
                onChange({
                  ...c,
                  sizing: { ...sizing, scale_with_position_limit: !!checked },
                })
              }
            />
          </Label>
        )}
        {supportsReserveQuota && (
          <Label className="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset/45 px-2.5 py-2 text-xs font-normal text-foreground transition-colors hover:bg-inset/70">
            <span className="inline-flex min-w-0 items-center gap-1">
              <span className="truncate font-medium">按剩余持股名额留余</span>
              <HelpTip
                label="按剩余持股名额留余说明"
                content="开启后仅用于新开仓（已有持仓跳过），并按「本批新开仓只数与剩余持股名额中的较大值」平分剩余预算，为后续标的留余。"
              />
            </span>
            <Checkbox
              aria-label="按剩余持股名额留余"
              className="size-3.5 shrink-0"
              checked={sizing.reserve_for_remaining_quota ?? false}
              onCheckedChange={(checked) =>
                onChange({
                  ...c,
                  sizing: { ...sizing, reserve_for_remaining_quota: !!checked },
                })
              }
            />
          </Label>
        )}
        {c.action === "rebalance" && (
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
        )}

        <div className="flex flex-col gap-2.5 border-t border-border-soft pt-2.5">
          <div className={cn("grid gap-2", p.mode === "fixed" && "grid-cols-2 items-start")}>
            <Field label="价格基准">
              <Select ariaLabel="价格基准" value={p.mode} options={pricingOptions} onChange={setPricingMode} />
            </Field>
            {p.mode === "fixed" && (
              <Field label="委托价格">
                <div className="relative">
                  <Input
                    aria-label="委托价格（元）"
                    className="pr-7 font-mono"
                    inputMode="decimal"
                    placeholder="如 12.34"
                    value={String(p.price ?? "")}
                    onChange={(e) =>
                      setRule({
                        ...rule,
                        pricing: { ...p, price: e.target.value.trim() },
                      })
                    }
                  />
                  <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 font-mono text-2xs text-faint">
                    元
                  </span>
                </div>
              </Field>
            )}
          </div>
          {book && (
            <Field label="档位">
              <Segmented
                label="档位"
                value={String(p.rank ?? 1)}
                options={["1", "2", "3", "4", "5"].map((r) => [r, `${r} 档`])}
                onChange={(r) => setRule({ ...rule, pricing: { ...p, rank: Number(r) } })}
              />
            </Field>
          )}
          {p.mode === "field" && (
            <Field label="价格字段">
              <ValueSpecEditor
                value={p.value?.kind === "field" ? p.value : fieldRefOperand("market", "last")}
                formulas={catalog.formulas}
                fields={fields}
                ariaPrefix="定价字段"
                defaultUnit="yuan"
                allowSignal={false}
                allowedKinds={["field"]}
                onChange={(nextVal) => setRule({ ...rule, pricing: { ...p, value: nextVal } })}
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
                formulas={catalog.formulas}
                fields={fields}
                ariaPrefix="定价公式"
                defaultUnit="yuan"
                allowSignal={false}
                allowedKinds={["formula", "expression"]}
                onChange={(nextVal) => setRule({ ...rule, pricing: { ...p, value: nextVal } })}
              />
            </Field>
          )}
        </div>

        <div className="flex flex-col gap-2 border-t border-border-soft pt-2.5">
          <Field
            label="下单确认"
            tip="人工确认：生成计划后由人工核对提交。自动确认：触发入口允许提交时自动发送原单，实时定价依据过期时自动放弃。"
          >
            <Segmented
              label="确认方式"
              value={rule.confirmation ?? "manual"}
              options={[
                ["manual", "人工确认"],
                ["auto", "自动确认"],
              ]}
              renderIndicator={(mode, active) =>
                mode === "auto" ? (
                  <Zap
                    aria-hidden
                    className={cn("size-3 shrink-0", active ? "text-info-fg" : "text-faint")}
                  />
                ) : (
                  <UserCheck
                    aria-hidden
                    className={cn("size-3 shrink-0", active ? "text-body" : "text-faint")}
                  />
                )
              }
              onChange={(confirmation) => setRule({ ...rule, confirmation })}
            />
          </Field>
        </div>
      </Section>

      <CollapsibleSection
        title="更多设置"
        summary={nonDefaultMore.length ? nonDefaultMore.join(" · ") : "默认"}
      >
        <div className="flex flex-col gap-2.5">
          <Field
            label="价格偏移"
            tip="偏移后按品种最小报价单位（普通股 0.01 元、场内 ETF 0.001 元）四舍五入并复核涨跌停。比例输入百分数，例如 2 表示 +2%。"
          >
            <div className="flex flex-col gap-2">
              <Segmented
                label="价格偏移方式"
                value={offsetMode}
                options={[
                  ["none", "不偏移"],
                  ["amount", "按金额"],
                  ["pct", "按比例"],
                ]}
                onChange={(nextMode) =>
                  setRule({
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
                <div className="relative">
                  <Input
                    aria-label={offsetMode === "amount" ? "金额偏移（元）" : "比例偏移（%）"}
                    className="pr-8 font-mono"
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
                        setRule({
                          ...rule,
                          pricing: { ...p, offset_mode: "pct", offset_value: ratio },
                        });
                      } else {
                        setRule({
                          ...rule,
                          pricing: { ...p, offset_mode: "amount", offset_value: raw },
                        });
                      }
                    }}
                  />
                  <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 font-mono text-2xs text-faint">
                    {offsetMode === "amount" ? "元" : "%"}
                  </span>
                </div>
              )}
            </div>
          </Field>

          <Label className="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset/45 px-2.5 py-2 text-xs font-normal text-foreground transition-colors hover:bg-inset/70">
            <span className="inline-flex min-w-0 items-center gap-1">
              <span className="truncate font-medium">超涨跌停自动截断</span>
              <HelpTip
                label="超涨跌停自动截断说明"
                content="开启后，委托限价高于涨停价时截断至涨停价，低于跌停价时截断至跌停价；关闭时超界将拒绝规划。"
              />
            </span>
            <Checkbox
              aria-label="超涨跌停自动截断"
              className="size-3.5 shrink-0"
              checked={!!p.clamp_to_limits}
              onCheckedChange={(checked) =>
                setRule({
                  ...rule,
                  pricing: { ...p, clamp_to_limits: !!checked },
                })
              }
            />
          </Label>
        </div>

        <div className="flex flex-col gap-2.5 border-t border-border-soft pt-3">
          <Field label="数量不足处理" tip="资金、单股上限或可卖量不足时的处理方式。">
            <Segmented
              label="数量不足处理"
              value={rule.shortage_policy ?? "best_effort"}
              options={[
                ["best_effort", "尽量执行"],
                ["skip", "整笔跳过"],
              ]}
              onChange={(shortage_policy) => setRule({ ...rule, shortage_policy })}
            />
          </Field>

          {c.action === "rebalance" && (
            <div className="flex flex-col gap-2">
              <Label className="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset/45 px-2.5 py-2 text-xs font-normal text-foreground transition-colors hover:bg-inset/70">
                <span className="inline-flex min-w-0 items-center gap-1">
                  <span className="truncate font-medium">最小调整差额</span>
                  <HelpTip
                    label="最小调整差额说明"
                    content="达到阈值时按完整差额调整，未达到则跳过本次调仓。"
                  />
                </span>
                <Checkbox
                  aria-label="启用最小调整差额"
                  className="size-3.5 shrink-0"
                  checked={sizing.min_delta != null}
                  onCheckedChange={(checked) =>
                    onChange({
                      ...c,
                      sizing: {
                        ...sizing,
                        min_delta: checked
                          ? constantOperand(minDeltaUnit === "weight_pct" ? 0.01 : 100, minDeltaDefaultUnit)
                          : null,
                      },
                    })
                  }
                />
              </Label>
              {sizing.min_delta != null && (
                <div className="flex flex-col gap-2 rounded-lg bg-inset/60 p-2.5">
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
                  <CompactSizingValue
                    key={`min-delta:${minDeltaUnit}`}
                    label="最小调整阈值"
                    value={sizing.min_delta}
                    unit={minDeltaDefaultUnit}
                    formulas={catalog.formulas}
                    fields={fields}
                    ariaPrefix="最小调整阈值"
                    onChange={(nextMin) =>
                      onChange({
                        ...c,
                        sizing: { ...sizing, min_delta: nextMin },
                      })
                    }
                  />
                </div>
              )}
            </div>
          )}

          {c.action === "buy" ? (
            <div className="grid grid-cols-2 items-start gap-2.5">
              <Field
                label="本次最多买入"
                tip="留空表示不限。按本轮、本节点与各单元分别计数，停牌或无法合法申报时按序递补。"
              >
                <div className="relative">
                  <Input
                    aria-label="本次最多买入（只）"
                    className="pr-7 font-mono"
                    inputMode="numeric"
                    placeholder="不限"
                    value={c.max_buy_count == null ? "" : String(c.max_buy_count)}
                    onChange={(e) => {
                      const raw = e.target.value.trim();
                      if (!raw) {
                        onChange({ ...c, max_buy_count: null });
                        return;
                      }
                      const parsed = Number(raw);
                      if (Number.isInteger(parsed) && parsed > 0) {
                        onChange({ ...c, max_buy_count: parsed });
                      }
                    }}
                  />
                  <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 font-mono text-2xs text-faint">
                    只
                  </span>
                </div>
              </Field>
              <Field
                label="优先级"
                tip={
                  activeTradeNodeCount !== undefined && activeTradeNodeCount <= 1 && priorityValue === 0
                    ? "当前工作流仅 1 个启用交易节点，保持默认 0 即可。同轮多交易节点冲突或共用单元争抢资金时，数字越小越优先。"
                    : "同轮多交易节点冲突、跨实盘单元同股反向或共用单元分配资金时，数字越小越优先；同级冲突跳过。"
                }
              >
                <NumberInput
                  aria-label="优先级"
                  integer
                  value={priorityValue}
                  onChange={(priority) => setRule({ ...rule, priority })}
                />
              </Field>
            </div>
          ) : (
            <div className="grid grid-cols-[minmax(0,1fr)_96px] items-center gap-2">
              <span className="inline-flex min-w-0 items-center gap-1 text-2xs font-medium text-muted-foreground">
                <span className="truncate">优先级</span>
                <HelpTip
                  label="优先级说明"
                  content={
                    activeTradeNodeCount !== undefined && activeTradeNodeCount <= 1 && priorityValue === 0
                      ? "当前工作流仅 1 个启用交易节点，保持默认 0 即可。同轮多交易节点冲突或共用单元争抢资金时，数字越小越优先。"
                      : "同轮多交易节点冲突、跨实盘单元同股反向或共用单元分配资金时，数字越小越优先；同级冲突跳过。"
                  }
                />
              </span>
              <NumberInput
                aria-label="优先级"
                integer
                className="text-right"
                value={priorityValue}
                onChange={(priority) => setRule({ ...rule, priority })}
              />
            </div>
          )}
        </div>

        <div className="border-t border-border-soft pt-3">
          <Field
            label="下单时段"
            aside={sessionsText(rule)}
            tip={book ? "盘口档位只在连续竞价时段有效，不能用于集合竞价或预埋。" : undefined}
          >
            <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-card">
              {TRADING_SESSIONS.map((item) => {
                const checked = item.id === "continuous" || !!rule[item.id];
                const disabled = item.id === "continuous" || book;
                return (
                  <Label
                    key={item.id}
                    className={cn(
                      "flex cursor-pointer items-center gap-2 px-2.5 py-2 text-xs font-normal transition-colors",
                      checked ? "bg-primary/[.05]" : "hover:bg-inset/60",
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
                          setRule({ ...rule, [item.id]: v });
                        }
                      }}
                    />
                    <span className="inline-flex min-w-0 flex-1 items-center gap-1">
                      <span className="truncate font-medium text-foreground">{item.label}</span>
                      <HelpTip content={item.note} label={`${item.label}说明`} />
                    </span>
                    <span className="shrink-0 font-mono text-2xs text-faint tabular-nums">{item.window}</span>
                  </Label>
                );
              })}
            </div>
          </Field>
        </div>
      </CollapsibleSection>
    </>
  );
}

function TradeInspector({ config, onChange, catalog, editorContext }: NodeInspectorProps<"trade">) {
  return (
    <TradeForm
      c={config}
      catalog={catalog}
      editorContext={editorContext}
      onChange={onChange}
    />
  );
}

const TRADE_ACTION_VISUALS: Record<string, NodeVisual> = {
  buy: {
    icon: CirclePlus,
    tone: "bg-buy/11 text-buy-fg ring-buy/22",
  },
  sell: {
    icon: CircleMinus,
    tone: "bg-sell/11 text-sell-fg ring-sell/22",
  },
  rebalance: {
    icon: CircleEqual,
    tone: "bg-node-trigger-bg text-node-trigger-fg ring-node-trigger-ring",
  },
};

const DEFAULT_TRADE_VISUAL: NodeVisual = {
  icon: ArrowLeftRight,
  tone: "bg-buy/10 text-buy-fg ring-buy/20",
};

export const tradeDescriptor: NodeDescriptor<"trade"> = {
  kind: "trade",
  visual: DEFAULT_TRADE_VISUAL,
  resolveVisual(action) {
    return (action && TRADE_ACTION_VISUALS[action]) || DEFAULT_TRADE_VISUAL;
  },
  summary(c, catalog) {
    const actionLabel = TRADE_ACTION_LABEL[c.action];
    const scope = c.unit_scope ?? "fixed";
    const ids = c.unit_ids ?? [];
    const target =
      scope === "inherit"
        ? "沿用输入归属"
        : !ids.length
          ? "未选单元"
          : ids.length <= 2
            ? ids.map((id) => unitLabel(id, catalog)).join("、")
            : `${ids.length} 个单元`;
    const sizingParts = tradeSizingSummaryParts(c.action, c.sizing, c.max_buy_count);
    return [`${actionLabel} · ${target}`, ...sizingParts, ...tradeRuleSummaryParts(c.rule ?? {})].join(" · ");
  },
  summaryLines(c, catalog) {
    const actionLabel = TRADE_ACTION_LABEL[c.action];
    const scope = c.unit_scope ?? "fixed";
    const ids = c.unit_ids ?? [];
    const missing = scope !== "inherit" && ids.length === 0;
    const target =
      scope === "inherit"
        ? "沿用输入归属"
        : missing
          ? "未选交易单元"
          : ids.slice(0, 2).map((id) => unitLabelWithType(id, catalog)).join("、") +
            (ids.length > 2 ? ` 等 ${ids.length} 个` : "");
    const sizing = tradeSizingSummaryParts(c.action, c.sizing, c.max_buy_count);
    const rules = tradeRuleSummaryParts(c.rule ?? {}, { includeConfirmation: false });
    return {
      primary: `${actionLabel} · ${sizing.join(" · ")}`,
      secondary: `${target} · ${rules.join(" · ")}`,
      unconfigured: missing,
    };
  },
  Inspector: TradeInspector,
};
