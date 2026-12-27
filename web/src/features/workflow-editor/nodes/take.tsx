import { Scissors } from "lucide-react";

import { NumberInput } from "@/shared/ui/number-input";

import { Field, Section } from "../inspector-primitives";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function TakeInspector({ config: c, onChange }: NodeInspectorProps<"take">) {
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
}

export const takeDescriptor: NodeDescriptor<"take"> = {
  kind: "take",
  visual: {
    icon: Scissors,
    tone: "bg-node-order-bg text-node-order-fg ring-node-order-ring",
  },
  summary(c) {
    return `取前 ${c.count} 只`;
  },
  summaryLines(c) {
    return {
      primary: `截取前 ${c.count} 只`,
      secondary: "按当前有序集合位置保留",
    };
  },
  Inspector: TakeInspector,
};
