import { Gauge } from "lucide-react";

import type { PositionLimitDuration, PositionLimitOperation, ValueSpecOutput } from "@/shared/api/resources";
import { useFieldCatalog } from "@/shared/lib/field-catalog";
import {
  POSITION_LIMIT_DURATION_LABEL,
  POSITION_LIMIT_OPERATION_LABEL,
} from "@/shared/lib/labels";
import { Banner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";

import {
  constantOperand,
  SET_STAT_LABELS,
  type NumericOperand,
  type ValueSpec,
} from "../lib/graph";
import { unitLabel, unitLabelWithType } from "../lib/node-summary-helpers";
import { operandText } from "../lib/route-rules";
import { Field, Section, Segmented } from "../inspector-primitives";
import { useAvailableFields, ValueSpecEditor } from "../value-spec-editor";
import { UnitPickerList } from "./shared";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function formatPctRatio(ratio: number): string {
  const pct = Number((ratio * 100).toFixed(4));
  return `${pct}%`;
}

function shortLimitValueLabel(spec: ValueSpec | ValueSpecOutput | null | undefined): string {
  if (!spec) return "未填";
  if (spec.kind === "constant") return formatPctRatio(spec.value);
  if (spec.kind === "field") {
    return operandText(spec as NumericOperand);
  }
  if (spec.kind === "expression") {
    const trimmed = spec.text.trim();
    return trimmed ? `表达式(${trimmed.slice(0, 14)})` : "表达式";
  }
  if (spec.kind === "set_stat") return SET_STAT_LABELS[spec.stat] ?? spec.stat;
  return spec.output ? `公式(${spec.output})` : "公式";
}

function PositionLimitInspector({
  config: c,
  onChange,
  catalog,
  inputs,
  editorContext,
}: NodeInspectorProps<"position_limit">) {
  const fieldCatalog = useFieldCatalog();
  const baseFields = useAvailableFields(editorContext);
  const hasDataInput = inputs.some((item) => item.targetPortId === "in");
  const hasStartInput = inputs.some((item) => item.targetPortId === "start");

  // 独立单测未传 workflowId 时补齐 advice 与 unit 静态字段，便于直接选择外部建议仓位与单元仓位字段。
  const fields =
    editorContext?.workflowId || editorContext?.availableFields
      ? baseFields
      : [
          ...fieldCatalog.fields.advice.map((spec) => ({
            ...spec,
            display_label: spec.label,
            disambiguate_source: false,
          })),
          ...fieldCatalog.fields.unit.map((spec) => ({
            ...spec,
            display_label: spec.label,
            disambiguate_source: false,
          })),
          ...baseFields,
        ];

  const scope = c.unit_scope ?? "fixed";
  const ids = c.unit_ids ?? [];
  const units = catalog.units.filter((u) => !u.archived || ids.includes(u.unit_id));
  const duration: PositionLimitDuration = c.duration ?? "today";
  const operation: PositionLimitOperation = c.operation ?? "set";
  const currentValue: ValueSpec = c.value ?? constantOperand(0.5, "percent");

  const allowedKinds: readonly ValueSpec["kind"][] = hasDataInput
    ? ["constant", "field", "expression", "formula", "set_stat"]
    : ["constant", "field", "expression", "formula"];

  const portHint = hasDataInput
    ? "当前由上游「触发集合」驱动，可沿用输入归属并使用集合统计表达式；不可同时连接「启动」端口。"
    : hasStartInput
      ? "当前由「启动」端口直接触发，需显式指定目标单元；不可同时连接「触发集合」端口。"
      : "「启动」与「触发集合」端口二选一：连「启动」可直接按外部建议或指数指标调仓，连「触发集合」可按集合统计或沿用输入归属调仓。";

  return (
    <>
      <Banner tone="info" variant="inline">
        {portHint}
      </Banner>

      <Section
        title="目标交易单元"
        tip="仅连接「触发集合」端口时支持沿用输入归属；连接「启动」端口时须显式指定目标单元。"
        aside={
          scope === "fixed"
            ? units.length
              ? `已选 ${ids.length} / ${units.length}`
              : undefined
            : "沿用上游"
        }
      >
        {hasDataInput ? (
          <Segmented
            label="目标单元范围"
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
        ) : scope === "inherit" ? (
          <Banner
            tone="warn"
            variant="inline"
            action={
              <Button
                type="button"
                size="sm"
                variant="secondary"
                onClick={() => onChange({ ...c, unit_scope: "fixed" })}
              >
                改为指定单元
              </Button>
            }
          >
            未连接「触发集合」端口时不支持「沿用输入归属」，请切换为指定单元。
          </Banner>
        ) : (
          <p className="text-2xs text-faint">
            固定为指定单元（连接「触发集合」端口后可切换为沿用输入归属）。
          </p>
        )}

        {scope === "fixed" && (
          <UnitPickerList
            ariaLabel="目标交易单元"
            units={units}
            selectedIds={ids}
            onChange={(unit_ids) => onChange({ ...c, unit_ids })}
          />
        )}
      </Section>

      <Section title="仓位调整规则">
        <Field
          label="有效期"
          tip="仅当日：写入当日临时总仓位覆盖，下一交易日自动失效并恢复持久基准。持久基准：直接修改单元持久基准总仓位上限。"
        >
          <Segmented
            label="有效期"
            value={duration}
            options={[
              ["today", "仅当日"],
              ["persistent", "持久基准"],
            ]}
            onChange={(nextDuration) => onChange({ ...c, duration: nextDuration })}
          />
        </Field>

        <Field
          label="写入方式"
          tip="设为：直接设为目标比例。仅下调：仅当目标比例低于当前生效上限时才下调，不主动加仓。"
        >
          <Segmented
            label="写入方式"
            value={operation}
            options={[
              ["set", "设为"],
              ["lower_only", "仅下调"],
            ]}
            onChange={(nextOp) => onChange({ ...c, operation: nextOp })}
          />
        </Field>

        <Field
          label="目标总仓位上限"
          tip="比例口径 0%–100%（0% 表示仅允许卖出，禁止买入或增持）；支持固定值、外部建议仓位字段、参考指数表达式/公式及单元字段。"
        >
          <ValueSpecEditor
            value={currentValue}
            formulas={catalog.formulas}
            fields={fields}
            ariaPrefix="目标总仓位上限"
            defaultUnit="percent"
            lockUnit
            allowSignal={false}
            allowedKinds={allowedKinds}
            onChange={(value) => onChange({ ...c, value })}
          />
        </Field>

        <p className="text-2xs leading-relaxed text-faint">
          同轮内「设置单元仓位」会在所有交易节点之前先行生效；目标环境交易许可关闭时仅记录预览，不改写实际仓位上限。
        </p>
      </Section>
    </>
  );
}

export const positionLimitDescriptor: NodeDescriptor<"position_limit"> = {
  kind: "position_limit",
  visual: {
    icon: Gauge,
    tone: "bg-node-order-bg text-node-order-fg ring-node-order-ring",
  },
  summary(c, catalog) {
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
    const dur = POSITION_LIMIT_DURATION_LABEL[c.duration ?? "today"];
    const op = POSITION_LIMIT_OPERATION_LABEL[c.operation ?? "set"];
    const val = shortLimitValueLabel(c.value);
    return `${dur} · ${op} ${val} · ${target}`;
  },
  summaryLines(c, catalog) {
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
    const dur = POSITION_LIMIT_DURATION_LABEL[c.duration ?? "today"];
    const op = POSITION_LIMIT_OPERATION_LABEL[c.operation ?? "set"];
    const val = shortLimitValueLabel(c.value);
    return {
      primary: `${dur} · ${op} ${val}`,
      secondary: target,
      unconfigured: missing,
    };
  },
  Inspector: PositionLimitInspector,
};
