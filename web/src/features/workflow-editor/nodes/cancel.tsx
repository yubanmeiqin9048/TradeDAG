import { CircleX } from "lucide-react";

import { unitLabel, unitLabelWithType } from "../lib/node-summary-helpers";
import { Field, Section, Segmented } from "../inspector-primitives";
import { UnitPickerList } from "./shared";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function CancelInspector({ config: c, onChange, catalog }: NodeInspectorProps<"cancel">) {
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
        {unitScope === "inherit" ? null : (
          <UnitPickerList
            ariaLabel="撤单目标交易单元"
            units={units}
            selectedIds={ids}
            onChange={(unit_ids) => onChange({ ...c, unit_ids })}
          />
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
        <p className="text-2xs leading-relaxed text-faint">
          目标环境交易许可关闭时，撤单节点仅记录预览结果，不会向终端发起撤单；订单管理页的人工主动撤单独立于工作流许可。
        </p>
      </Section>
    </>
  );
}

export const cancelDescriptor: NodeDescriptor<"cancel"> = {
  kind: "cancel",
  visual: {
    icon: CircleX,
    tone: "bg-node-cancel-bg text-node-cancel-fg ring-node-cancel-ring",
  },
  summary(c, catalog) {
    const scope = c.unit_scope ?? "inherit";
    const ids = c.unit_ids ?? [];
    const target =
      scope === "inherit"
        ? "沿用输入归属"
        : !ids.length
          ? "未选单元"
          : ids.length <= 2
            ? ids.map((id) => unitLabel(id, catalog)).join("、")
            : `${ids.length} 个单元`;
    const parts = [`撤单 · ${target}`];
    if (c.side) parts.push(c.side === "buy" ? "仅买单" : "仅卖单");
    if (c.scope === "unit_managed") parts.push("单元内受管委托");
    return parts.join(" · ");
  },
  summaryLines(c, catalog) {
    const scope = c.unit_scope ?? "inherit";
    const ids = c.unit_ids ?? [];
    const missing = scope !== "inherit" && ids.length === 0;
    const target =
      scope === "inherit"
        ? "沿用输入归属"
        : missing
          ? "未选交易单元"
          : ids.slice(0, 2).map((id) => unitLabelWithType(id, catalog)).join("、") +
            (ids.length > 2 ? ` 等 ${ids.length} 个` : "");
    const extras: string[] = [];
    if (c.side) extras.push(c.side === "buy" ? "仅撤买单" : "仅撤卖单");
    extras.push(c.scope === "unit_managed" ? "单元内受管委托" : "当前工作流委托");
    return {
      primary: `撤单 · ${target}`,
      secondary: extras.join(" · "),
      unconfigured: missing,
    };
  },
  Inspector: CancelInspector,
};
