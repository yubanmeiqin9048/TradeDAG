import { Briefcase } from "lucide-react";

import { unitLabel, unitLabelWithType } from "../lib/node-summary-helpers";
import { Section } from "../inspector-primitives";
import { UnitPickerList } from "./shared";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function PositionsInspector({ config: c, onChange, catalog }: NodeInspectorProps<"positions">) {
  const units = catalog.units.filter((u) => !u.archived || c.unit_ids.includes(u.unit_id));
  return (
    <Section
      title="读取持仓范围"
      aside={units.length ? `已选 ${c.unit_ids.length} / ${units.length}` : undefined}
    >
      <UnitPickerList
        ariaLabel="读取持仓范围"
        units={units}
        selectedIds={c.unit_ids}
        onChange={(unit_ids) => onChange({ ...c, unit_ids })}
      />
    </Section>
  );
}

export const positionsDescriptor: NodeDescriptor<"positions"> = {
  kind: "positions",
  visual: {
    icon: Briefcase,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  summary(c, catalog) {
    if (!c.unit_ids.length) return "未选单元";
    return c.unit_ids.length <= 2
      ? `${c.unit_ids.map((id) => unitLabel(id, catalog)).join("、")} 持仓`
      : `${c.unit_ids.length} 个单元的持仓`;
  },
  summaryLines(c, catalog) {
    const missing = !c.unit_ids.length;
    const names = c.unit_ids.map((id) => unitLabelWithType(id, catalog));
    return {
      primary: missing ? "未选交易单元" : names.slice(0, 2).join("、") + (names.length > 2 ? ` 等 ${names.length} 个` : ""),
      secondary: missing ? undefined : "读取当前持仓集合",
      unconfigured: missing,
    };
  },
  Inspector: PositionsInspector,
};
