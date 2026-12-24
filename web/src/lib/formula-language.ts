/**
 * 通达信公式子集的前端词法辅助；函数、字段、关键字及 DYNAINFO/FINANCE 编号
 * 全部由后端 GET /api/workbench/field-catalog 统一下发，不在前端重复维护词表。
 * 仅服务于编辑器着色、补全、函数签名提示以及公式表单的参数/输出列表同步；
 * 语义校验、错误定位与 K 线输入需求（input_requirement）统一由后端裁决。
 */

import type { FieldCatalog } from "@/api/resources";
import { getFieldCatalog } from "@/lib/field-catalog";

export interface FunctionSpec {
  name: string;
  params: readonly string[];
  minParams?: number;
  summary: string;
}

export type FieldGroup = "history" | "position" | "facts" | "extension" | "market_breadth";

export interface FieldSpec {
  name: string;
  group: FieldGroup;
  summary: string;
  keywords?: readonly string[];
}

export interface KeywordSpec {
  name: string;
  summary: string;
}

export interface ExternalFieldSpec {
  name: string;
  label?: string;
  summary?: string;
}

export interface TokenizeFormulaOptions {
  mode?: "formula" | "expression";
  externalFields?: readonly ExternalFieldSpec[];
}

export const FIELD_GROUP_LABELS: Record<FieldGroup, string> = {
  history: "标准行情",
  position: "持仓上下文",
  facts: "证券资料",
  extension: "扩展行情",
  market_breadth: "市场广度",
};

export interface FieldSnippet {
  label: string;
  detail: string;
  keywords: readonly string[];
}

const up = (s: string) => s.toUpperCase();

interface LanguageIndex {
  functions: readonly FunctionSpec[];
  fields: readonly FieldSpec[];
  keywords: readonly KeywordSpec[];
  snippets: readonly FieldSnippet[];
  functionMap: ReadonlyMap<string, FunctionSpec>;
  fieldMap: ReadonlyMap<string, FieldSpec>;
  keywordMap: ReadonlyMap<string, KeywordSpec>;
  reserved: ReadonlySet<string>;
}

let cachedCatalog: FieldCatalog | null = null;
let cachedIndex: LanguageIndex | null = null;

function getLanguageIndex(): LanguageIndex {
  const catalog = getFieldCatalog();
  if (cachedCatalog !== catalog || !cachedIndex) {
    cachedCatalog = catalog;
    const functions: FunctionSpec[] = catalog.language.functions.map((spec) => ({
      name: spec.name,
      params: spec.params,
      ...(spec.min_params != null ? { minParams: spec.min_params } : {}),
      summary: spec.summary,
    }));
    const fields: FieldSpec[] = catalog.language.fields.map((spec) => ({
      name: spec.name,
      group: spec.group,
      summary: spec.summary,
      ...(spec.keywords.length > 0 ? { keywords: spec.keywords } : {}),
    }));
    const keywords: KeywordSpec[] = catalog.language.keywords.map((kw) => ({
      name: kw.name,
      summary: kw.summary,
    }));
    const snippets: FieldSnippet[] = catalog.fields.market
      .filter((spec) => spec.expression_token.startsWith("DYNAINFO(") || spec.expression_token.startsWith("FINANCE("))
      .map((spec) => ({
        label: spec.expression_token,
        detail: `${spec.expression_token.startsWith("FINANCE(") ? "证券资料" : "即时行情"} · ${spec.label}（${spec.description}）`,
        keywords: [spec.label, ...spec.keywords],
      }));
    const functionMap = new Map(functions.map((spec) => [up(spec.name), spec]));
    const fieldMap = new Map(fields.map((spec) => [up(spec.name), spec]));
    const keywordMap = new Map(keywords.map((kw) => [up(kw.name), kw]));
    cachedIndex = {
      functions,
      fields,
      keywords,
      snippets,
      functionMap,
      fieldMap,
      keywordMap,
      reserved: new Set([...functionMap.keys(), ...fieldMap.keys(), ...keywordMap.keys()]),
    };
  }
  return cachedIndex;
}

export function getFunctions(): readonly FunctionSpec[] {
  return getLanguageIndex().functions;
}

export function getFields(): readonly FieldSpec[] {
  return getLanguageIndex().fields;
}

export function getKeywords(): readonly KeywordSpec[] {
  return getLanguageIndex().keywords;
}

export function getDynainfoCodes(): readonly number[] {
  return getFieldCatalog().language.dynainfo_codes;
}

export function getFinanceCodes(): readonly number[] {
  return getFieldCatalog().language.finance_codes;
}

export function getFieldSnippets(): readonly FieldSnippet[] {
  return getLanguageIndex().snippets;
}

const IDENT_SOURCE = String.raw`[\p{L}_][\p{L}\p{N}_]*`;
const NUMBER_SOURCE = String.raw`(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?%?`;
const UNTERMINATED_COMMENT_SOURCE = String.raw`\{[^{}]*\}?`;
const UNTERMINATED_SINGLE_QUOTED_SOURCE = String.raw`'[^'\r\n]*'?`;
const UNTERMINATED_DOUBLE_QUOTED_SOURCE = String.raw`"[^"\r\n]*"?`;
const TOKEN = new RegExp(
  [
    String.raw`\s+`,
    UNTERMINATED_COMMENT_SOURCE,
    UNTERMINATED_SINGLE_QUOTED_SOURCE,
    UNTERMINATED_DOUBLE_QUOTED_SOURCE,
    NUMBER_SOURCE,
    IDENT_SOURCE,
    ":=",
    "<>",
    ">=",
    "<=",
    String.raw`[\s\S]`,
  ].join("|"),
  "gu",
);
const IDENT = new RegExp(`^${IDENT_SOURCE}$`, "u");
const NUMBER = new RegExp(`^${NUMBER_SOURCE}$`);
const OPERATORS = new Set(["+", "-", "*", "/", ">", "<", "=", "<>", ">=", "<="]);
const PUNCTUATION = new Set([":=", ":", ";", ",", "(", ")"]);

export type TokenKind =
  | "space"
  | "comment"
  | "string"
  | "number"
  | "function"
  | "field"
  | "keyword"
  | "parameter"
  | "output"
  | "variable"
  | "operator"
  | "punctuation"
  | "unknown";

export interface Token {
  kind: TokenKind;
  text: string;
  start: number;
  end: number;
}

export interface Declaration {
  name: string;
  kind: "output" | "variable";
  start: number;
  end: number;
}

export interface FormulaLexResult {
  tokens: Token[];
  declarations: Declaration[];
  parameters: string[];
  outputs: string[];
  bareExpression: boolean;
}

type Working = Omit<Token, "kind"> & { kind: TokenKind | "identifier" };

function rawKind(word: string): Working["kind"] {
  const head = word[0] ?? "";
  if (/\s/u.test(head)) return "space";
  if (head === "{") return "comment";
  if (head === "'" || head === '"') return "string";
  if (NUMBER.test(word)) return "number";
  if (IDENT.test(word)) return "identifier";
  if (OPERATORS.has(word)) return "operator";
  if (PUNCTUATION.has(word)) return "punctuation";
  return "unknown";
}

function closed(token: { kind: string; text: string }): boolean {
  const close = token.kind === "comment" ? "}" : token.text[0];
  return token.text.length > 1 && token.text.endsWith(close ?? "");
}

const unique = (names: string[]) => {
  const seen = new Set<string>();
  return names.filter((name) => !seen.has(up(name)) && !!seen.add(up(name)));
};

/**
 * 纯词法切分与标识符归类：服务于语法着色、补全、函数签名定位与参数/输出列表推导，
 * 不做参数个数、编号范围或依赖数据流校验（统一由服务端 /formulas/validate 裁决）。
 */
export function tokenizeFormula(text: string, options?: TokenizeFormulaOptions): FormulaLexResult {
  const lang = getLanguageIndex();
  const mode = options?.mode ?? "formula";
  const externalFieldMap = new Map<string, ExternalFieldSpec>();
  for (const field of options?.externalFields ?? []) {
    const key = up(field.name);
    if (key && !externalFieldMap.has(key)) externalFieldMap.set(key, field);
  }
  const tokens: Working[] = [];
  for (const match of text.matchAll(TOKEN)) {
    const start = match.index ?? 0;
    tokens.push({ kind: rawKind(match[0]), text: match[0], start, end: start + match[0].length });
  }
  const sig = tokens.filter((token) => token.kind !== "space" && token.kind !== "comment");

  const declarations: Declaration[] = [];
  const declared = new Map<string, Declaration>();
  let bareExpression = false;
  let atStatementStart = true;
  sig.forEach((token, index) => {
    if (token.text === ";") {
      atStatementStart = true;
      return;
    }
    if (!atStatementStart) return;
    atStatementStart = false;
    const nextText = sig[index + 1]?.text;
    const declarationKind: Declaration["kind"] | null =
      token.kind === "identifier" && nextText === ":"
        ? "output"
        : token.kind === "identifier" && nextText === ":="
          ? "variable"
          : null;
    if (!declarationKind) {
      bareExpression = true;
      return;
    }
    const declaration: Declaration = {
      name: token.text,
      kind: declarationKind,
      start: token.start,
      end: token.end,
    };
    const key = up(token.text);
    if (!lang.reserved.has(key) && !declared.has(key)) {
      declared.set(key, declaration);
    }
    declarations.push(declaration);
    token.kind = declarationKind;
  });

  const outputs = unique(declarations.filter((d) => d.kind === "output").map((d) => d.name));
  const parameters: string[] = [];
  const seen = new Set<string>();
  sig.forEach((token, index) => {
    if (token.kind !== "identifier") return;
    const key = up(token.text);
    const declaration = declared.get(key);
    if (lang.keywordMap.has(key)) token.kind = "keyword";
    else if (sig[index + 1]?.text === "(") {
      token.kind = lang.functionMap.has(key) ? "function" : "unknown";
    } else if (declaration && declaration.start < token.start) {
      token.kind = declaration.kind;
    } else if (lang.fieldMap.has(key) || externalFieldMap.has(key)) {
      token.kind = "field";
    } else if (lang.functionMap.has(key)) {
      token.kind = "function";
    } else if (mode === "expression") {
      token.kind = "unknown";
    } else {
      token.kind = "parameter";
      if (!seen.has(key)) {
        seen.add(key);
        parameters.push(token.text);
      }
    }
  });

  return {
    tokens: tokens as Token[],
    declarations,
    parameters,
    outputs,
    bareExpression,
  };
}

export type CompletionKind = "function" | "field" | "keyword" | "parameter" | "output" | "variable";

export interface Completion {
  label: string;
  kind: CompletionKind;
  detail: string;
  insert: string;
  caretOffset: number;
}

export interface CompletionContext {
  from: number;
  prefix: string;
}

const KIND_RANK: Record<CompletionKind, number> = {
  variable: 0,
  output: 0,
  parameter: 1,
  function: 2,
  field: 3,
  keyword: 4,
};

export function completionContext(lex: FormulaLexResult, text: string, caret: number): CompletionContext | null {
  const inside = lex.tokens.some(
    (token) =>
      (token.kind === "comment" || token.kind === "string") &&
      token.start < caret &&
      (caret < token.end || !closed(token)),
  );
  if (inside) return null;
  const prefix = /[\p{L}\p{N}_]+$/u.exec(text.slice(0, caret))?.[0] ?? "";
  if (/^\p{N}/u.test(prefix)) return null;
  return { from: caret - prefix.length, prefix };
}

export function completionsFor(
  lex: FormulaLexResult,
  context: CompletionContext,
  forced = false,
  limit = 60,
  options?: TokenizeFormulaOptions,
): Completion[] {
  if (!context.prefix && !forced) return [];
  const candidates: (Completion & { keywords?: readonly string[] })[] = [];
  for (const d of lex.declarations) {
    if (d.start >= context.from) continue;
    candidates.push({
      label: d.name,
      kind: d.kind,
      detail: d.kind === "output" ? "前文声明的输出" : "前文声明的中间变量",
      insert: d.name,
      caretOffset: 0,
    });
  }
  for (const name of lex.parameters) {
    candidates.push({ label: name, kind: "parameter", detail: "公式参数", insert: name, caretOffset: 0 });
  }
  const lang = getLanguageIndex();
  for (const spec of lang.functions) {
    candidates.push({
      label: spec.name,
      kind: "function",
      detail: `${spec.name}(${spec.params.join(",")}) · ${spec.summary}`,
      insert: `${spec.name}()`,
      caretOffset: -1,
    });
  }
  for (const spec of options?.externalFields ?? []) {
    const detailParts = [spec.label && spec.label !== spec.name ? spec.label : null, spec.summary].filter(Boolean);
    candidates.push({
      label: spec.name,
      kind: "field",
      detail: detailParts.join(" · ") || "当前节点可用字段",
      insert: spec.name,
      caretOffset: 0,
      keywords: spec.label && spec.label !== spec.name ? [spec.label] : undefined,
    });
  }
  for (const spec of lang.fields) {
    candidates.push({
      label: spec.name,
      kind: "field",
      detail: `${FIELD_GROUP_LABELS[spec.group]} · ${spec.summary}`,
      insert: spec.name,
      caretOffset: 0,
      keywords: spec.keywords,
    });
  }
  for (const snippet of lang.snippets) {
    candidates.push({
      label: snippet.label,
      kind: "field",
      detail: snippet.detail,
      insert: snippet.label,
      caretOffset: 0,
      keywords: snippet.keywords,
    });
  }
  for (const keyword of lang.keywords) {
    candidates.push({
      label: keyword.name,
      kind: "keyword",
      detail: keyword.summary,
      insert: `${keyword.name} `,
      caretOffset: 0,
    });
  }

  const prefix = up(context.prefix);
  const seen = new Set<string>();
  const ranked: { item: Completion; score: number }[] = [];
  for (const entry of candidates) {
    const label = up(entry.label);
    if (seen.has(label) || (prefix && label === prefix && entry.kind !== "function")) continue;
    let score = -1;
    if (label.startsWith(prefix)) score = 0;
    else if (label.includes(prefix)) score = 1;
    else if (prefix && entry.keywords) {
      if (entry.keywords.some((kw) => up(kw).startsWith(prefix))) score = 2;
      else if (entry.keywords.some((kw) => up(kw).includes(prefix))) score = 3;
    }
    if (score < 0) continue;
    seen.add(label);
    const { keywords: _keywords, ...item } = entry;
    ranked.push({ item, score });
  }
  ranked.sort(
    (a, b) =>
      a.score - b.score ||
      KIND_RANK[a.item.kind] - KIND_RANK[b.item.kind] ||
      a.item.label.length - b.item.label.length ||
      a.item.label.localeCompare(b.item.label),
  );
  return ranked.slice(0, limit).map((entry) => entry.item);
}

export interface Signature {
  spec: FunctionSpec;
  argument: number;
}

export function signatureAt(lex: FormulaLexResult, caret: number): Signature | null {
  const lang = getLanguageIndex();
  const stack: { spec: FunctionSpec | undefined; argument: number }[] = [];
  let previous: Token | undefined;
  for (const token of lex.tokens) {
    if (token.end > caret) break;
    if (token.kind === "space" || token.kind === "comment") continue;
    if (token.text === "(") {
      stack.push({
        spec: previous?.kind === "function" ? lang.functionMap.get(up(previous.text)) : undefined,
        argument: 0,
      });
    } else if (token.text === ",") {
      const top = stack.at(-1);
      if (top) top.argument += 1;
    } else if (token.text === ")") stack.pop();
    else if (token.text === ";") stack.length = 0;
    previous = token;
  }
  for (let index = stack.length - 1; index >= 0; index -= 1) {
    const entry = stack[index];
    if (entry?.spec) return { spec: entry.spec, argument: entry.argument };
  }
  return null;
}

export function offsetAt(text: string, line: number, column: number): number {
  let offset = 0;
  for (let current = 1; current < line; current += 1) {
    const next = text.indexOf("\n", offset);
    if (next < 0) return text.length;
    offset = next + 1;
  }
  const lineEnd = text.indexOf("\n", offset);
  return Math.min(offset + Math.max(column - 1, 0), lineEnd < 0 ? text.length : lineEnd);
}

export function lineColumnAt(text: string, offset: number): { line: number; column: number } {
  const before = text.slice(0, offset);
  const line = before.split("\n").length;
  return { line, column: offset - (before.lastIndexOf("\n") + 1) + 1 };
}
