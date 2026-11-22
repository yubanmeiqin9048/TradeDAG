import { newKey } from "../../api/client";
import type {
  FormulaDefinition,
  FormulaReference,
  Subject,
} from "../../api/types";
import { href } from "../../lib/route";

export const REFERENCE_CONTEXT_LABELS: Record<FormulaReference["context"], string> = {
  candidate: "候选",
  position: "持仓",
};

const START_TEXT = "快线:MA(C,FAST);\n慢线:MA(C,SLOW);\n金叉:CROSS(快线,慢线);";

export function newFormulaDraft(): FormulaDefinition {
  return {
    formula_id: `f_${newKey().replace(/-/g, "").slice(0, 10)}`,
    name: "未命名公式",
    text: START_TEXT,
    parameters: [
      { name: "FAST", kind: "integer", default: 5, minimum: 1, maximum: 10000 },
      { name: "SLOW", kind: "integer", default: 20, minimum: 1, maximum: 10000 },
    ],
    outputs: [
      { name: "快线", kind: "number" },
      { name: "慢线", kind: "number" },
      { name: "金叉", kind: "signal" },
    ],
    archived: false,
  };
}

export function formatParameters(parameters: Record<string, number>): string {
  const entries = Object.entries(parameters);
  return entries.length > 0 ? entries.map(([name, value]) => `${name}=${value}`).join(" · ") : "无";
}

export function formatTrialValue(value: number): string {
  if (!Number.isFinite(value)) return String(value);
  return value.toLocaleString("zh-CN", { maximumFractionDigits: 6 });
}

export function trialSubject(
  mode: "security" | "position",
  market: "SH" | "SZ",
  code: string,
  unitId: string,
): Subject {
  if (mode === "position") return { unit_id: unitId, security: { market, code } };
  return { market, code };
}

export function referenceHref(reference: FormulaReference): string {
  return href({
    area: "workflows",
    workflow: reference.workflow_id,
    node: reference.node_id,
  });
}
