import { Merge } from "lucide-react";

import { SET_LABEL } from "../lib/node-summary-helpers";
import { Field, Section, Segmented } from "../inspector-primitives";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function SetInspector({ config: c, onChange, inputs }: NodeInspectorProps<"set">) {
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
        <div className="divide-y divide-border-soft/75 rounded-lg bg-inset/65 px-2.5 text-2xs">
          <div className="flex flex-col gap-1 py-2">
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
          <div className="flex flex-col gap-1 py-2">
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

export const setDescriptor: NodeDescriptor<"set"> = {
  kind: "set",
  visual: {
    icon: Merge,
    tone: "bg-node-compute-bg text-node-compute-fg ring-node-compute-ring",
  },
  summary(c) {
    return SET_LABEL[c.operation] ?? c.operation;
  },
  summaryLines(c) {
    return { primary: SET_LABEL[c.operation] ?? c.operation };
  },
  Inspector: SetInspector,
};
