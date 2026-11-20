export type FormulaParameter = { name: string; type: "integer" | "number"; default: number; minimum: number; maximum: number };
export type FormulaOutput = { name: string; kind: "number" | "signal" };
export type FormulaDefinition = { name: string; source: string; parameters: FormulaParameter[]; outputs: FormulaOutput[] };
export type Formula = { formula_id: string; definition: FormulaDefinition; archived: boolean; updated_at: string };
export type FormulaPage = { items: Formula[]; total: number; updated_at: string };
export type FormulaResult = { output: string; kind: "number" | "signal"; value: number; parameters: Record<string, number> };
export type FormulaPreset = { name: string; parameters: Record<string, number> };
export type FormulaReference = { workflow_id: string; node_id: string; field: string };

export async function formulaRequest<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`/api/formulas${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await response.json();
  if (!response.ok) {
    const diagnostic = value.diagnostic;
    throw new Error(diagnostic
      ? `第 ${diagnostic.line} 行，第 ${diagnostic.column} 列：${diagnostic.message}${diagnostic.field ? `（${diagnostic.field}）` : ""}`
      : `${value.detail || "公式请求失败，请重试。"}${value.fields?.length ? `（${value.fields.join("、")}）` : ""}`);
  }
  return value as T;
}
