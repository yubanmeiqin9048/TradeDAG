import { newKey } from "../../api/client";
import type {
  FormulaDefinition,
  FormulaOutput,
  FormulaParameter,
  FormulaReference,
  Subject,
} from "../../api/types";
import { analyzeFormula, referencedParameters } from "../../lib/formulaLanguage";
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

const NEW_PARAMETER: Omit<FormulaParameter, "name"> = {
  kind: "integer",
  default: 1,
  minimum: 1,
  maximum: 10000,
};

/**
 * 让参数表跟随公式文本：仍被引用的参数保留设置，不再引用的移除，新出现的名称取曾用设置或默认整数参数。
 *
 * :param text: 公式原文
 * :param current: 当前参数表
 * :param remembered: 调用方持有的参数设置缓存，按大写名索引；输入过程中名称暂时消失后再出现时据此恢复
 * :return: 按名称在文本中首次出现顺序排列的参数表
 */
export function syncParameters(
  text: string,
  current: readonly FormulaParameter[],
  remembered: Map<string, FormulaParameter>,
): FormulaParameter[] {
  for (const parameter of current) remembered.set(parameter.name.toUpperCase(), parameter);
  return referencedParameters(text).map(
    (name) => remembered.get(name.toUpperCase()) ?? { name, ...NEW_PARAMETER },
  );
}

/**
 * 让输出表跟随公式文本中的 `名称:` 声明：已有输出保留类型，新声明默认为数值输出。
 * 文本没有任何输出声明时按单表达式公式处理，沿用唯一的已有输出。
 *
 * :param text: 公式原文
 * :param current: 当前输出表
 * :param remembered: 调用方持有的输出设置缓存，按大写名索引
 * :return: 按声明顺序排列、大小写无关去重的输出表
 */
export function syncOutputs(
  text: string,
  current: readonly FormulaOutput[],
  remembered: Map<string, FormulaOutput>,
): FormulaOutput[] {
  for (const output of current) remembered.set(output.name.toUpperCase(), output);
  const names = new Map<string, string>();
  for (const declaration of analyzeFormula(text).declarations) {
    const upper = declaration.name.toUpperCase();
    if (declaration.kind === "output" && !names.has(upper)) names.set(upper, declaration.name);
  }
  if (names.size === 0) return current.length <= 1 ? [...current] : [];
  return [...names].map(([upper, name]) => remembered.get(upper) ?? { name, kind: "number" });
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
