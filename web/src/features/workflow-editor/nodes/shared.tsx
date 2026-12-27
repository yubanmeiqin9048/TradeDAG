import { useState } from "react";

import type { AvailableField, Definition, Unit } from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { yuan } from "@/shared/lib/format";
import {
  COMPARISON_OP_OPTIONS,
  fromUnitDisplayValue,
  toUnitDisplayValue,
  VALUE_UNIT_SUFFIX,
} from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { Checkbox, CheckboxGroup } from "@/shared/ui/checkbox";
import { Input } from "@/shared/ui/input";
import { Label } from "@/shared/ui/label";
import { NumberInput } from "@/shared/ui/number-input";
import { Tip } from "@/shared/ui/tooltip";

import {
  constantOperand,
  signalComparison,
  signalComparisonValue,
  type Comparison,
  type ValueSpec,
  type ValueUnit,
} from "../lib/graph";
import { Empty, Field, Segmented, Select } from "../inspector-primitives";
import { ValueSpecEditor } from "../value-spec-editor";

export const COMPARISON_OPS: [Comparison["operator"], string][] = [...COMPARISON_OP_OPTIONS];

export const shiftOpen = (open: number | null, i: number) =>
  open === null || open < i ? open : open === i ? null : open - 1;

export function UnitPickerList({
  ariaLabel,
  units,
  selectedIds,
  onChange,
}: {
  ariaLabel: string;
  units: Unit[];
  selectedIds: string[];
  onChange: (nextIds: string[]) => void;
}) {
  if (!units.length) return <Empty>尚无交易单元</Empty>;
  return (
    <CheckboxGroup
      aria-label={ariaLabel}
      className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-card"
      value={selectedIds}
      onValueChange={onChange}
    >
      {units.map((u) => {
        const checked = selectedIds.includes(u.unit_id);
        return (
          <Label
            key={u.unit_id}
            className={cn(
              "flex cursor-pointer items-center gap-2 px-2.5 py-2 text-xs font-normal transition-colors",
              checked ? "bg-primary/[.07]" : "hover:bg-inset/60",
            )}
          >
            <Checkbox className="size-3.5 shrink-0" value={u.unit_id} />
            <span className="min-w-0 flex-1 truncate font-medium text-foreground">
              {u.config.name}
            </span>
            <EnvironmentPill environment={u.environment} className="h-4 px-1.5 text-[10px]" />
            <Tip content={`持股名额 ${u.occupied_holding_quota}/${u.config.max_holdings} · 可用现金 ${yuan(u.cash)}`}>
              <span className="shrink-0 font-mono text-2xs text-faint tabular-nums">
                {u.occupied_holding_quota}/{u.config.max_holdings} · {yuan(u.cash)}
              </span>
            </Tip>
            {u.archived && <Badge className="h-4 shrink-0 px-1 text-[10px]">归档</Badge>}
          </Label>
        );
      })}
    </CheckboxGroup>
  );
}

export function CompactSizingValue({
  label,
  tip,
  value,
  unit,
  formulas,
  fields,
  ariaPrefix,
  onChange,
}: {
  label: string;
  tip?: string;
  value: ValueSpec;
  unit: ValueUnit;
  formulas: readonly Definition[];
  fields: readonly AvailableField[];
  ariaPrefix: string;
  onChange: (next: ValueSpec) => void;
}) {
  const [dynamicOpen, setDynamicOpen] = useState(() => value.kind !== "constant");
  const isDynamic = dynamicOpen || value.kind !== "constant";
  const suffix = VALUE_UNIT_SUFFIX[unit];

  return (
    <Field
      label={label}
      tip={tip}
      aside={
        <button
          type="button"
          onClick={() => {
            if (isDynamic) {
              setDynamicOpen(false);
              if (value.kind !== "constant") {
                onChange(constantOperand(0, unit));
              }
            } else {
              setDynamicOpen(true);
            }
          }}
          className="cursor-pointer font-sans text-2xs text-muted-foreground transition-colors hover:text-foreground"
        >
          {isDynamic ? "改为固定值" : "动态值"}
        </button>
      }
    >
      {isDynamic ? (
        <ValueSpecEditor
          value={value}
          formulas={formulas}
          fields={fields}
          ariaPrefix={ariaPrefix}
          defaultUnit={unit}
          lockUnit
          allowSignal={false}
          onChange={onChange}
        />
      ) : (
        <div className="relative">
          <NumberInput
            aria-label={`${ariaPrefix} 数值`}
            integer={unit === "shares"}
            className={cn(suffix && "pr-7")}
            value={toUnitDisplayValue(value.value, unit)}
            onChange={(display) => onChange(constantOperand(fromUnitDisplayValue(display, unit), unit))}
          />
          {suffix && (
            <span className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 font-mono text-2xs text-faint">
              {suffix}
            </span>
          )}
        </div>
      )}
    </Field>
  );
}

export function ClockField({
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

export function SignalComparisonForm({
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

export function ComparisonForm({
  comparison,
  label,
  formulas,
  fields,
  onChange,
}: {
  comparison: Comparison;
  label: string;
  formulas: Definition[];
  fields: readonly AvailableField[];
  onChange: (value: Comparison) => void;
}) {
  const between = comparison.operator === "between";
  const rightLabel = between ? `${label} 下限` : `${label} 右侧`;
  const upperOp = comparison.upper ?? comparison.threshold;
  return (
    <div className="flex flex-col gap-2.5">
      <Field label="比较符">
        <Select
          ariaLabel={`${label} 比较符`}
          value={comparison.operator}
          options={COMPARISON_OPS}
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
      <ValueSpecEditor
        ariaPrefix={rightLabel}
        value={comparison.threshold}
        formulas={formulas}
        fields={fields}
        allowSignal={false}
        onChange={(threshold) => onChange({ ...comparison, threshold })}
      />
      {between && (
        <div className="border-t border-border-soft pt-2">
          <ValueSpecEditor
            ariaPrefix={`${label} 上限`}
            value={upperOp}
            formulas={formulas}
            fields={fields}
            allowSignal={false}
            onChange={(upper) => onChange({ ...comparison, upper })}
          />
        </div>
      )}
    </div>
  );
}
