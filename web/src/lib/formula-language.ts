/**
 * 通达信公式子集的前端词法与轻量诊断；函数、字段、关键字、序列函数及 DYNAINFO/FINANCE 编号
 * 全部由后端 GET /api/workbench/field-catalog 统一下发，不在前端重复维护词表。
 * 只服务于着色、补全、签名提示、参数与输出推导和提前提示；能否校验、保存和试算仍以服务端为准。
 */

import type { FieldCatalog } from "@/api/resources";
import { getFieldCatalog } from "@/lib/field-catalog";

export interface FunctionSpec {
  name: string;
  /** 参数占位名，长度即服务端要求的参数个数（变长函数见 minParams） */
  params: readonly string[];
  minParams?: number;
  summary: string;
}

export type FieldGroup = "history" | "position" | "facts" | "extension";

export interface FieldSpec {
  name: string;
  group: FieldGroup;
  summary: string;
  /** 中文业务提示词（仅用于补全检索，不作为公式语言保留标识符） */
  keywords?: readonly string[];
}

export interface KeywordSpec {
  name: string;
  summary: string;
}

export interface ExternalFieldSpec {
  /** 表达式中实际输入的标识符（如 expression_token）。 */
  name: string;
  /** 展示名称（与 name 不同时附在补全说明中）。 */
  label?: string;
  /** 来源或语义说明。 */
  summary?: string;
}

export interface AnalyzeFormulaOptions {
  /**
   * - `formula`（默认）：公式库完整公式，允许 `名称:` 输出声明与自由参数。
   * - `expression`：工作流内联表达式，支持 `externalFields` 上下文变量，不把未知标识符当作公式参数。
   */
  mode?: "formula" | "expression";
  /** 当前节点上下文提供的额外可用字段（上游计算字段、股票池/交易事实字段等）。 */
  externalFields?: readonly ExternalFieldSpec[];
}

export const FIELD_GROUP_LABELS: Record<FieldGroup, string> = {
  history: "标准行情",
  position: "持仓上下文",
  facts: "证券资料",
  extension: "扩展行情",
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
  historyFieldNames: ReadonlySet<string>;
  eventFieldNames: ReadonlySet<string>;
  seriesFunctions: ReadonlySet<string>;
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
      historyFieldNames: new Set(catalog.language.history.map(up)),
      eventFieldNames: new Set(catalog.language.event_fields.map(up)),
      seriesFunctions: new Set(catalog.language.series_functions.map(up)),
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

/** 服务端 CURRENT 表支持的 DYNAINFO 编号（运行时来自 GET /api/workbench/field-catalog） */
export function getDynainfoCodes(): readonly number[] {
  return getFieldCatalog().language.dynainfo_codes;
}

/** 服务端 FACTS 表支持的 FINANCE 编号（运行时来自 GET /api/workbench/field-catalog） */
export function getFinanceCodes(): readonly number[] {
  return getFieldCatalog().language.finance_codes;
}

/** 通达信带编号基础字段的补全项，直接由后端市场字段目录实时生成，支持按中文业务词检索 */
export function getFieldSnippets(): readonly FieldSnippet[] {
  return getLanguageIndex().snippets;
}

const IDENT_SOURCE = String.raw`[\p{L}_][\p{L}\p{N}_]*`;
const NUMBER_SOURCE = String.raw`(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?%?`;
const UNTERMINATED_COMMENT_SOURCE = String.raw`\{[^{}]*\}?`;
const UNTERMINATED_SINGLE_QUOTED_SOURCE = String.raw`'[^'\r\n]*'?`;
const UNTERMINATED_DOUBLE_QUOTED_SOURCE = String.raw`"[^"\r\n]*"?`;
const TOKEN_PATTERNS_IN_SERVER_ORDER = [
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
];
const TOKEN = new RegExp(TOKEN_PATTERNS_IN_SERVER_ORDER.join("|"), "gu");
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
  /** 服务端无法解析的符号：不支持的函数、声明前引用、非法字符等 */
  | "unknown";

export interface Token {
  kind: TokenKind;
  text: string;
  /** 文本中的 UTF-16 起止偏移，end 不含 */
  start: number;
  end: number;
}

export interface Declaration {
  name: string;
  /** `名称:` 为输出，`名称:=` 为中间变量 */
  kind: "output" | "variable";
  start: number;
  end: number;
}

/** 前端提前发现的问题；只作提示，不阻止校验或保存 */
export interface Diagnostic {
  start: number;
  end: number;
  message: string;
}

export interface FormulaAnalysis {
  tokens: Token[];
  declarations: Declaration[];
  /** 文本引用的参数名，按首次出现顺序、大小写无关去重，保留首次写法 */
  parameters: string[];
  /** `名称:` 声明的输出名，按声明顺序、大小写无关去重 */
  outputs: string[];
  /** 存在未命名的表达式语句（用于推导旧式单输出） */
  bareExpression: boolean;
  /** 有且仅有一个末尾未命名表达式，其前只有中间变量声明 */
  filterExpression: boolean;
  diagnostics: Diagnostic[];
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

/** 注释或文本记号是否已闭合 */
function closed(token: { kind: string; text: string }): boolean {
  const close = token.kind === "comment" ? "}" : token.text[0];
  return token.text.length > 1 && token.text.endsWith(close ?? "");
}

const unique = (names: string[]) => {
  const seen = new Set<string>();
  return names.filter((name) => !seen.has(up(name)) && !!seen.add(up(name)));
};

function declarationKindAt(
  token: Working,
  nextText: string | undefined,
): Declaration["kind"] | null {
  if (token.kind !== "identifier") return null;
  if (nextText === ":") return "output";
  if (nextText === ":=") return "variable";
  return null;
}

type CallFrame = { name?: Working; open: number; commas: number };
type DiagnosticFlag = (token: { start: number; end: number }, message: string) => void;

function reportUnclosedCalls(stack: CallFrame[], sig: Working[], flag: DiagnosticFlag): void {
  for (const entry of stack) flag(sig[entry.open]!, "括号未闭合");
  stack.length = 0;
}

function reportCallClosing(
  call: CallFrame,
  sig: Working[],
  closingIndex: number,
  flag: DiagnosticFlag,
  lang: LanguageIndex,
): void {
  const spec = call.name && lang.functionMap.get(up(call.name.text));
  if (!call.name || !spec) return;
  const count = closingIndex === call.open + 1 ? 0 : call.commas + 1;
  if (spec.minParams !== undefined) {
    if (count < spec.minParams) {
      flag(call.name, `${spec.name} 至少需要 ${spec.minParams} 个参数，当前 ${count} 个`);
    }
  } else if (count !== spec.params.length) {
    flag(call.name, `${spec.name} 需要 ${spec.params.length} 个参数，当前 ${count} 个`);
  } else if (spec.name === "DYNAINFO") {
    const dynainfoCodes = getDynainfoCodes();
    const args = sig.slice(call.open + 1, closingIndex);
    const code = args.length === 1 && args[0]?.kind === "number" ? Number(args[0].text) : NaN;
    if (dynainfoCodes.length > 0 && !dynainfoCodes.includes(code)) {
      flag(call.name, `DYNAINFO 的编号只能是 ${dynainfoCodes.join("、")}`);
    }
  } else if (spec.name === "FINANCE") {
    const financeCodes = getFinanceCodes();
    const args = sig.slice(call.open + 1, closingIndex);
    const code = args.length === 1 && args[0]?.kind === "number" ? Number(args[0].text) : NaN;
    if (financeCodes.length > 0 && !financeCodes.includes(code)) {
      flag(call.name, `FINANCE 的编号只能是 ${financeCodes.join("、")}`);
    }
  }
}

/**
 * 切分、分类并诊断公式文本。分类顺序与服务端解析一致：语句开头的声明、关键字、函数调用、
 * 此前已声明的名称、字段，其余标识符在公式模式下为参数、在内联表达式模式下提示未识别。
 *
 * :param text: 公式原文
 * :param options: 分析模式与上下文动态字段
 * :return: 覆盖全文的记号（含空白与注释）、声明、推导出的参数与输出及诊断
 */
export function analyzeFormula(text: string, options?: AnalyzeFormulaOptions): FormulaAnalysis {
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
  const diagnostics: Diagnostic[] = [];
  const flag = (token: { start: number; end: number }, message: string) =>
    diagnostics.push({ start: token.start, end: token.end, message });
  for (const token of tokens) {
    if (token.kind === "comment" && !closed(token)) flag(token, "注释缺少右花括号 }");
    else if (token.kind === "string" && !closed(token)) flag(token, "文本缺少结尾引号");
    else if (token.kind === "unknown") flag(token, `不支持的字符「${token.text}」`);
  }
  const sig = tokens.filter((token) => token.kind !== "space" && token.kind !== "comment");

  const declarations: Declaration[] = [];
  const declared = new Map<string, Declaration>();
  const statements: { token: Working; named: boolean }[] = [];
  let atStatementStart = true;
  sig.forEach((token, index) => {
    if (token.text === ";") {
      atStatementStart = true;
      return;
    }
    if (!atStatementStart) return;
    atStatementStart = false;
    const declarationKind = declarationKindAt(token, sig[index + 1]?.text);
    const named = declarationKind !== null;
    statements.push({ token, named });
    if (!declarationKind) return;
    const declaration: Declaration = {
      name: token.text,
      kind: declarationKind,
      start: token.start,
      end: token.end,
    };
    const normalizedName = up(token.text);
    if (mode === "expression" && declarationKind === "output") {
      flag(token, `内联表达式无需使用「${token.text}:」声明输出`);
    } else if (lang.reserved.has(normalizedName)) {
      flag(token, `「${token.text}」与函数、字段或关键字重名`);
    } else if (declared.has(normalizedName)) {
      flag(token, `「${token.text}」重复声明`);
    } else {
      declared.set(normalizedName, declaration);
    }
    declarations.push(declaration);
    token.kind = declarationKind;
  });

  const outputs = unique(declarations.filter((d) => d.kind === "output").map((d) => d.name));
  const last = statements.at(-1);
  let bareCount = 0;
  for (const statement of statements) {
    if (statement.named) continue;
    bareCount += 1;
    if (statement !== last) flag(statement.token, "未命名的表达式只能写在公式末尾");
  }

  const parameters: string[] = [];
  const seen = new Set<string>();
  sig.forEach((token, index) => {
    if (token.kind !== "identifier") return;
    const key = up(token.text);
    const declaration = declared.get(key);
    if (lang.keywordMap.has(key)) token.kind = "keyword";
    else if (sig[index + 1]?.text === "(") {
      token.kind = lang.functionMap.has(key) ? "function" : "unknown";
      if (token.kind === "unknown") flag(token, `不支持的函数「${token.text}」`);
    } else if (declaration && declaration.start < token.start) token.kind = declaration.kind;
    else if (declaration) {
      token.kind = "unknown";
      flag(token, `「${token.text}」在声明之前被引用`);
    } else if (lang.fieldMap.has(key) || externalFieldMap.has(key)) token.kind = "field";
    else if (lang.functionMap.has(key)) {
      token.kind = "function";
      flag(token, `函数「${token.text}」后缺少括号`);
    } else if (mode === "expression") {
      token.kind = "unknown";
      flag(token, `未识别的字段或变量「${token.text}」`);
    } else {
      token.kind = "parameter";
      if (!seen.has(key)) (seen.add(key), parameters.push(token.text));
    }
  });

  const callStack: CallFrame[] = [];
  const reportUnclosed = () => reportUnclosedCalls(callStack, sig, flag);
  sig.forEach((token, index) => {
    if (token.text === "(") {
      const previous = sig[index - 1];
      callStack.push({ name: previous?.kind === "function" ? previous : undefined, open: index, commas: 0 });
    } else if (token.text === ",") {
      const top = callStack.at(-1);
      if (top) top.commas += 1;
      else flag(token, "逗号只能出现在函数参数之间");
    } else if (token.text === ")") {
      const top = callStack.pop();
      if (!top) return flag(token, "多余的右括号");
      reportCallClosing(top, sig, index, flag, lang);
    } else if (token.text === ";") reportUnclosed();
  });
  reportUnclosed();

  diagnostics.sort((a, b) => a.start - b.start || a.end - b.end);
  return {
    tokens: tokens as Token[],
    declarations,
    parameters,
    outputs,
    bareExpression: bareCount > 0,
    filterExpression: outputs.length === 0 && bareCount === 1 && last?.named === false,
    diagnostics,
  };
}

export type CompletionKind = "function" | "field" | "keyword" | "parameter" | "output" | "variable";

export interface Completion {
  label: string;
  kind: CompletionKind;
  detail: string;
  /** 替换当前单词的文本 */
  insert: string;
  /** 插入后光标相对插入文本末尾的偏移；函数补全停在括号内为 -1 */
  caretOffset: number;
}

export interface CompletionContext {
  /** 当前单词起点；补全替换 [from, caret) */
  from: number;
  prefix: string;
}

const KIND_RANK: Record<CompletionKind, number> = { variable: 0, output: 0, parameter: 1, function: 2, field: 3, keyword: 4 };

/**
 * 取光标前的单词作为补全上下文；光标位于注释或文本内、或单词以数字开头时不补全。
 */
export function completionContext(analysis: FormulaAnalysis, text: string, caret: number): CompletionContext | null {
  const inside = analysis.tokens.some(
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

/**
 * 按前缀筛选补全候选：此前声明的名称、参数、函数、字段和关键字，大小写无关。
 * 前缀匹配优先于包含匹配；与前缀完全相同的非函数候选不再提示，避免回车被补全占用。
 *
 * :param forced: Ctrl+空格触发，空前缀时列出全部
 * :return: 排序后的候选，可能为空
 */
export function completionsFor(
  analysis: FormulaAnalysis,
  context: CompletionContext,
  forced = false,
  limit = 60,
  options?: AnalyzeFormulaOptions,
): Completion[] {
  if (!context.prefix && !forced) return [];
  const candidates: (Completion & { keywords?: readonly string[] })[] = [];
  for (const d of analysis.declarations) {
    if (d.start >= context.from) continue;
    candidates.push({ label: d.name, kind: d.kind, detail: d.kind === "output" ? "前文声明的输出" : "前文声明的中间变量", insert: d.name, caretOffset: 0 });
  }
  for (const name of analysis.parameters) {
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
    candidates.push({ label: keyword.name, kind: "keyword", detail: keyword.summary, insert: `${keyword.name} `, caretOffset: 0 });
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
  /** 光标所在参数的零基序号 */
  argument: number;
}

/** 光标所在的最内层已支持函数调用，用于参数提示。 */
export function signatureAt(analysis: FormulaAnalysis, caret: number): Signature | null {
  const lang = getLanguageIndex();
  const stack: { spec: FunctionSpec | undefined; argument: number }[] = [];
  let previous: Token | undefined;
  for (const token of analysis.tokens) {
    if (token.end > caret) break;
    if (token.kind === "space" || token.kind === "comment") continue;
    if (token.text === "(") {
      stack.push({ spec: previous?.kind === "function" ? lang.functionMap.get(up(previous.text)) : undefined, argument: 0 });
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

/** 把服务端的一基行列换算为文本偏移；超出范围时收敛到行尾或文末。 */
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

/** 文本偏移对应的一基行列。 */
export function lineColumnAt(text: string, offset: number): { line: number; column: number } {
  const before = text.slice(0, offset);
  const line = before.split("\n").length;
  return { line, column: offset - (before.lastIndexOf("\n") + 1) + 1 };
}

export type InputRequirementMode = "none" | "closed_day" | "kline";

export interface FormulaInputRequirement {
  /** none：不依赖 K 线；closed_day：逐日事件仅支持已收盘日线；kline：通用 K 线输入 */
  mode: InputRequirementMode;
  /** 是否直接或间接引用了 K 线历史字段（C/O/H/L/V/AMOUNT） */
  usesHistory: boolean;
  /** 是否引用了龙虎榜字段「上榜」（最多回看 60 个交易日） */
  usesDragonBoard: boolean;
}

const FALLBACK_INPUT_REQUIREMENT: FormulaInputRequirement = {
  mode: "kline",
  usesHistory: true,
  usesDragonBoard: false,
};

interface ExprDepFlags {
  usesHistory: boolean;
  usesEvent: boolean;
  usesDragonBoard: boolean;
  usesSeriesFn: boolean;
}

/**
 * 结合公式文本与选定输出推导 K 线输入需求，与后端 factors/validation.py 的依赖规则保持一致。
 * 文本为空、存在前端诊断或无法解析时保守回退为常规 K 线输入，不拦截服务端校验。
 */
export function formulaInputRequirement(
  text: string,
  selectedOutputs?: readonly string[],
): FormulaInputRequirement {
  const lang = getLanguageIndex();
  const analysis = analyzeFormula(text);
  const sig = analysis.tokens.filter((token) => token.kind !== "space" && token.kind !== "comment");
  if (sig.length === 0 || analysis.diagnostics.length > 0) return FALLBACK_INPUT_REQUIREMENT;

  const statements: Token[][] = [];
  let current: Token[] = [];
  for (const token of sig) {
    if (token.text === ";") {
      if (current.length > 0) {
        statements.push(current);
        current = [];
      }
    } else {
      current.push(token);
    }
  }
  if (current.length > 0) statements.push(current);
  if (statements.length === 0) return FALLBACK_INPUT_REQUIREMENT;

  const declaredDeps = new Map<string, ExprDepFlags>();
  const outputDeps = new Map<string, ExprDepFlags>();
  let bareDep: ExprDepFlags | null = null;

  for (const stmt of statements) {
    const first = stmt[0]!;
    const second = stmt[1];
    const isNamed = (first.kind === "output" || first.kind === "variable") && (second?.text === ":" || second?.text === ":=");
    const rhs = isNamed ? stmt.slice(2) : stmt;
    if (rhs.length === 0) return FALLBACK_INPUT_REQUIREMENT;

    const flags: ExprDepFlags = {
      usesHistory: false,
      usesEvent: false,
      usesDragonBoard: false,
      usesSeriesFn: false,
    };
    for (const token of rhs) {
      if (token.kind === "unknown") return FALLBACK_INPUT_REQUIREMENT;
      const key = up(token.text);
      if (token.kind === "field") {
        if (lang.historyFieldNames.has(key)) flags.usesHistory = true;
        if (lang.eventFieldNames.has(key)) flags.usesEvent = true;
        if (key === "上榜") flags.usesDragonBoard = true;
      } else if (token.kind === "function") {
        if (lang.seriesFunctions.has(key)) flags.usesSeriesFn = true;
      } else if (token.kind === "variable" || token.kind === "output") {
        const ref = declaredDeps.get(key);
        if (ref) {
          flags.usesHistory ||= ref.usesHistory;
          flags.usesEvent ||= ref.usesEvent;
          flags.usesDragonBoard ||= ref.usesDragonBoard;
          flags.usesSeriesFn ||= ref.usesSeriesFn;
        }
      }
    }

    if (isNamed) {
      const nameKey = up(first.text);
      declaredDeps.set(nameKey, flags);
      if (second?.text === ":") outputDeps.set(nameKey, flags);
    } else {
      bareDep = flags;
    }
  }

  let targets: ExprDepFlags[] = [];
  if (selectedOutputs && selectedOutputs.length > 0) {
    if (outputDeps.size === 0 && bareDep) {
      targets = [bareDep];
    } else {
      for (const name of selectedOutputs) {
        const dep = outputDeps.get(up(name));
        if (!dep) return FALLBACK_INPUT_REQUIREMENT;
        targets.push(dep);
      }
    }
  } else if (outputDeps.size > 0) {
    targets = [...outputDeps.values()];
  } else if (bareDep) {
    targets = [bareDep];
  } else {
    return FALLBACK_INPUT_REQUIREMENT;
  }

  const usesHistory = targets.some((dep) => dep.usesHistory);
  const usesEvent = targets.some((dep) => dep.usesEvent);
  const usesDragonBoard = targets.some((dep) => dep.usesDragonBoard);
  const usesSeriesFn = targets.some((dep) => dep.usesSeriesFn);

  if (usesEvent) return { mode: "closed_day", usesHistory, usesDragonBoard };
  if (usesHistory || usesSeriesFn) return { mode: "kline", usesHistory, usesDragonBoard: false };
  return { mode: "none", usesHistory: false, usesDragonBoard: false };
}
