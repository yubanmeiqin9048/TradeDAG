import { Clock } from "lucide-react";

import { unitLabel, unitLabelWithType } from "../lib/node-summary-helpers";
import { Field, Section, Segmented } from "../inspector-primitives";
import { UnitPickerList } from "./shared";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function OpenOrdersInspector({ config: c, onChange, catalog }: NodeInspectorProps<"open_orders">) {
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
        <UnitPickerList
          ariaLabel="在途委托单元"
          units={units}
          selectedIds={ids}
          onChange={(unit_ids) => onChange({ ...c, unit_ids })}
        />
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

export const openOrdersDescriptor: NodeDescriptor<"open_orders"> = {
  kind: "open_orders",
  visual: {
    icon: Clock,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  summary(c, catalog) {
    const ids = c.unit_ids ?? [];
    if (!ids.length) return "未选单元";
    const unitText =
      ids.length <= 2 ? ids.map((id) => unitLabel(id, catalog)).join("、") : `${ids.length} 个单元`;
    const parts = [unitText];
    if (c.side) parts.push(c.side === "buy" ? "仅买单" : "仅卖单");
    if (c.scope === "unit_managed") parts.push("单元内受管委托");
    return parts.join(" · ");
  },
  summaryLines(c, catalog) {
    const ids = c.unit_ids ?? [];
    const missing = !ids.length;
    const names = ids.map((id) => unitLabelWithType(id, catalog));
    const parts: string[] = [];
    if (c.side) parts.push(c.side === "buy" ? "仅买单" : "仅卖单");
    parts.push(c.scope === "unit_managed" ? "单元内受管委托" : "当前工作流委托");
    return {
      primary: missing ? "未选交易单元" : names.slice(0, 2).join("、") + (names.length > 2 ? ` 等 ${names.length} 个` : ""),
      secondary: missing ? undefined : parts.join(" · "),
      unconfigured: missing,
    };
  },
  Inspector: OpenOrdersInspector,
};
