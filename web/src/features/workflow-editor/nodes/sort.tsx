import { ListOrdered } from "lucide-react";
import { useState } from "react";

import { cn } from "@/shared/lib/utils";
import { NumberInput } from "@/shared/ui/number-input";

import { emptyUse, formulaOperand } from "../lib/graph";
import { SORT_LABEL } from "../lib/node-summary-helpers";
import { operandText } from "../lib/route-rules";
import { AddButton, AddButtonRow, Check, Field, HelpTip, Item, Section, Segmented } from "../inspector-primitives";
import { useAvailableFields, ValueSpecEditor } from "../value-spec-editor";
import { shiftOpen } from "./shared";
import type { NodeConfigOf, NodeDescriptor, NodeInspectorProps } from "./types";

const METHOD_HINT = {
  single: "按单个依据和方向排序，生成从 1 开始的连续名次",
  lexicographic: "同值再比：先比第一项，相同再比下一项；只产生名次，没有综合分",
  weighted: "加权评分：当前集合内各项归一化后按权重求和得到综合分",
} as const;

type SortTerm = NodeConfigOf<"sort">["terms"][number];

function sortTermForFormulaOutput(baseTerm: SortTerm, output: string): SortTerm {
  const baseUse = baseTerm.value.kind === "formula" ? baseTerm.value.use : emptyUse();
  return { ...baseTerm, value: formulaOperand({ ...baseUse, outputs: [output] }, output) };
}

function SortInspector({ config: c, onChange, catalog, editorContext }: NodeInspectorProps<"sort">) {
  const formulas = catalog.formulas;
  const fields = useAvailableFields(editorContext);
  const put = (i: number, t: SortTerm) =>
    onChange({ ...c, terms: c.terms.map((x, j) => (j === i ? t : x)) });
  const move = (from: number, to: number) => {
    if (to < 0 || to >= c.terms.length) return;
    const next = [...c.terms];
    const [picked] = next.splice(from, 1);
    next.splice(to, 0, picked!);
    onChange({ ...c, terms: next });
    if (open === from) setOpen(to);
    else if (open === to) setOpen(from);
  };
  const addForOutputs = (i: number, outputs: string[]) => {
    if (!outputs.length) return;
    const sourceTerm = c.terms[i]!;
    const addedTerms: SortTerm[] = outputs.map((output) => sortTermForFormulaOutput(sourceTerm, output));
    onChange({
      ...c,
      terms: [...c.terms.slice(0, i + 1), ...addedTerms, ...c.terms.slice(i + 1)],
    });
  };
  const weighted = c.method === "weighted";
  const single = c.method === "single" && c.terms.length <= 1;
  const showMethodSelector = c.terms.length >= 2 || c.method !== "single";
  const [open, setOpen] = useState<number | null>(c.terms.length === 1 ? 0 : null);
  const dirSign = (d: SortTerm["direction"]) => (d === "descending" ? "↓" : "↑");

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
          const summaryLabel = operandText(t.value, formulas);
          return (
            <Item
              key={i}
              index={i}
              title={single ? "排序依据" : `排序项 ${i + 1}`}
              summary={`${dirSign(t.direction)} ${summaryLabel}${weighted ? ` × ${t.weight}` : ""}`}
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
              <ValueSpecEditor
                value={t.value}
                formulas={formulas}
                fields={fields}
                allowSignal={false}
                allowedKinds={["formula", "field", "expression"]}
                ariaPrefix={single ? "排序依据" : `排序项 ${i + 1}`}
                onAddFormulaOutputs={c.method !== "single" ? (outputs) => addForOutputs(i, outputs) : undefined}
                addFormulaOutputsLabel="排序项"
                onChange={(nextVal) => put(i, { ...t, value: nextVal })}
              />
              <div className={cn("grid gap-2", weighted && "grid-cols-[minmax(0,1fr)_84px]")}>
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
              terms: [...c.terms, { value: formulaOperand(), direction: "descending", weight: 1 }],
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

export const sortDescriptor: NodeDescriptor<"sort"> = {
  kind: "sort",
  visual: {
    icon: ListOrdered,
    tone: "bg-node-order-bg text-node-order-fg ring-node-order-ring",
  },
  summary(c) {
    const base = `${SORT_LABEL[c.method]} · ${c.terms.length} 项`;
    return c.top_n != null ? `${base} · 前 ${c.top_n} 只` : base;
  },
  summaryLines(c) {
    const missing = c.terms.length === 0;
    return {
      primary: `${SORT_LABEL[c.method]} · ${c.terms.length} 项依据`,
      secondary: c.top_n != null ? `仅保留前 ${c.top_n} 只` : "保留全部并附名次",
      unconfigured: missing,
    };
  },
  Inspector: SortInspector,
};
