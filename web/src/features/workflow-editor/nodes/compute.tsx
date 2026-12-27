import { Calculator } from "lucide-react";

import { ComputeForm } from "../compute-form";
import type { AnyNodeConfigOf, NodeDescriptor, NodeInspectorProps } from "./types";

function computedFieldNames(c: AnyNodeConfigOf<"compute">): string[] {
  const names: string[] = [];
  for (const item of c.fields) {
    if (item.kind === "field") {
      if (item.name.trim()) names.push(item.name.trim());
    } else {
      const aliases = item.aliases ?? {};
      const outs = item.use.outputs.length
        ? item.use.outputs.map((o) => aliases[o]?.trim() || o)
        : ["信号"];
      names.push(...outs);
    }
  }
  return names;
}

function ComputeInspector({ config: c, onChange, catalog, editorContext }: NodeInspectorProps<"compute">) {
  return (
    <ComputeForm
      c={c}
      formulas={catalog.formulas}
      editorContext={editorContext}
      onChange={onChange}
    />
  );
}

export const computeDescriptor: NodeDescriptor<"compute"> = {
  kind: "compute",
  visual: {
    icon: Calculator,
    tone: "bg-node-compute-bg text-node-compute-fg ring-node-compute-ring",
  },
  summary(c) {
    const names = computedFieldNames(c);
    if (!names.length) return "未配置计算项";
    const preview = names.length <= 2 ? names.join("、") : `${names.slice(0, 2).join("、")} 等`;
    return `计算 ${names.length} 项：${preview}`;
  },
  summaryLines(c) {
    const names = computedFieldNames(c);
    if (!names.length) return { primary: "未配置计算字段", unconfigured: true };
    return {
      primary: names.slice(0, 3).join("、") + (names.length > 3 ? ` 等 ${names.length} 项` : ""),
      secondary: `新增 ${names.length} 个计算字段`,
    };
  },
  Inspector: ComputeInspector,
};
