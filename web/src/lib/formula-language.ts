/**
 * 通达信公式子集的前端词法与轻量诊断；词表与 factors/language.py 的 HISTORY、FACTS、POSITION、ARITY、
 * DYNAINFO 编号保持一致。只服务于着色、补全、签名提示、参数与输出推导和提前提示；
 * 能否校验、保存和试算仍以服务端为准，前端诊断不拦截任何操作。
 */

import type { FieldCatalog } from "@/api/resources";
import { getFieldCatalog } from "@/lib/field-catalog";

export interface FunctionSpec {
  name: string;
  /** 参数占位名，长度即服务端要求的参数个数（变长函数见 minParams） */
  params: string[];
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

export const FUNCTIONS: readonly FunctionSpec[] = [
  { name: "MA", params: ["X", "N"], summary: "N 周期简单移动平均" },
  { name: "EMA", params: ["X", "N"], summary: "N 周期指数移动平均" },
  { name: "SMA", params: ["X", "N", "M"], summary: "加权移动平均，M 为 1 至 N" },
  { name: "REF", params: ["X", "N"], summary: "N 周期前的值" },
  { name: "HHV", params: ["X", "N"], summary: "近 N 周期最高值" },
  { name: "LLV", params: ["X", "N"], summary: "近 N 周期最低值" },
  { name: "SUM", params: ["X", "N"], summary: "近 N 周期累加，N=0 从窗口首个有效值累计，支持序列周期" },
  { name: "BARSCOUNT", params: ["X"], summary: "窗口首个有效值至当前的周期数" },
  { name: "BARSLASTCOUNT", params: ["条件"], summary: "连续成立的周期数；窗口内无法确定起点时不可计算" },
  { name: "COUNT", params: ["条件", "N"], summary: "近 N 周期条件成立次数" },
  { name: "STD", params: ["X", "N"], summary: "估算标准差，N 不小于 2" },
  { name: "CROSS", params: ["A", "B"], summary: "A 在末根上穿 B" },
  { name: "LONGCROSS", params: ["A", "B", "N"], summary: "前 N 周期 A 严格小于 B，末根上穿 B" },
  { name: "BETWEEN", params: ["A", "B", "C"], summary: "A 介于 B 和 C 之间，包含两端，顺序不限" },
  { name: "IF", params: ["条件", "A", "B"], summary: "条件非 0 取 A，否则取 B" },
  { name: "COALESCE", params: ["X", "Y"], minParams: 2, summary: "依次取首个非缺失输入；仅回退输入缺失，不掩盖行情读取故障" },
  { name: "ABS", params: ["X"], summary: "绝对值" },
  { name: "MIN", params: ["A", "B"], summary: "较小值" },
  { name: "MAX", params: ["A", "B"], summary: "较大值" },
  { name: "CONST", params: ["X"], summary: "取序列末值作为常量" },
  {
    name: "DYNAINFO",
    params: ["N"],
    summary: "即时行情，N 为固定编号：3 昨收、4 今开、5 最高、6 最低、7 现价、8 总量（手）、10 总金额（元）、14 涨跌幅比例（0.05 表示 5%）、15 开盘金额（元）、54 涨停价、55 跌停价",
  },
  {
    name: "FINANCE",
    params: ["N"],
    summary: "证券资料，N 为固定编号：42 上市自然日数",
  },
  { name: "CODELIKE", params: ["'前缀'"], summary: "证券代码以该文本开头" },
  { name: "NAMELIKE", params: ["'前缀'"], summary: "证券名称以该文本开头" },
  { name: "NAMEINCLUDE", params: ["'文本'"], summary: "证券名称包含该文本" },
  { name: "INBLOCK", params: ["'HY.行业名'"], summary: "精确匹配当前行业，例如 INBLOCK('HY.云服务')" },
];

export const FIELDS: readonly FieldSpec[] = [
  { name: "上榜", group: "extension", summary: "已收盘日线是否上龙虎榜，最多 60 日，榜单未公布时不可计算" },
  { name: "收盘封板", group: "extension", summary: "已收盘交易日是否封板，覆盖未知时不可计算" },
  { name: "开板次数", group: "extension", summary: "已收盘交易日开板次数，包含回封" },
  { name: "收盘封单额", group: "extension", summary: "已收盘交易日封单额（元）" },
  { name: "买入以来最高价", group: "position", summary: "最早剩余买入批次起的不复权最高价" },
  { name: "竞价最终价", group: "facts", summary: "9:25 最终撮合价格" },
  { name: "当日主力净流入", group: "facts", summary: "当日主力净流入（元）" },
  { name: "C", group: "history", summary: "收盘价", keywords: ["收盘价", "收盘"] },
  { name: "CLOSE", group: "history", summary: "收盘价" },
  { name: "O", group: "history", summary: "开盘价", keywords: ["开盘价", "开盘"] },
  { name: "OPEN", group: "history", summary: "开盘价" },
  { name: "H", group: "history", summary: "最高价", keywords: ["最高价", "最高"] },
  { name: "HIGH", group: "history", summary: "最高价" },
  { name: "L", group: "history", summary: "最低价", keywords: ["最低价", "最低"] },
  { name: "LOW", group: "history", summary: "最低价" },
  { name: "V", group: "history", summary: "成交量（手）", keywords: ["成交量", "成交股数"] },
  { name: "VOL", group: "history", summary: "成交量（手）" },
  { name: "AMOUNT", group: "history", summary: "成交额（元）", keywords: ["成交额"] },
  { name: "CAPITAL", group: "facts", summary: "流通股本（手）", keywords: ["流通股本", "流通盘"] },
  { name: "TOTALCAPITAL", group: "facts", summary: "总股本（手）", keywords: ["总股本"] },
  { name: "持仓成本价", group: "position", summary: "含费成本（元/股），仅持仓上下文" },
  { name: "持仓收益率", group: "position", summary: "比例口径（0.05 表示 5%，可用 5% 直接比较），仅持仓上下文" },
  { name: "持有交易日数", group: "position", summary: "买入当天为 0，仅持仓上下文" },
];

export const KEYWORDS: readonly { name: string; summary: string }[] = [
  { name: "AND", summary: "且" },
  { name: "OR", summary: "或" },
  { name: "NOT", summary: "非" },
];

export const FIELD_GROUP_LABELS: Record<FieldGroup, string> = { history: "标准行情", position: "持仓上下文", facts: "证券资料", extension: "扩展行情" };

export interface FieldSnippet {
  label: string;
  detail: string;
  keywords: readonly string[];
}

const SNIPPET_EXTRA_KEYWORDS: Readonly<Record<string, readonly string[]>> = {
  "DYNAINFO(3)": ["昨收", "前收盘价"],
  "DYNAINFO(4)": ["开盘价", "今开", "开盘"],
  "DYNAINFO(5)": ["最高价", "最高"],
  "DYNAINFO(6)": ["最低价", "最低"],
  "DYNAINFO(7)": ["现价", "最新"],
  "DYNAINFO(8)": ["成交股数", "成交量", "总手"],
  "DYNAINFO(10)": ["成交额", "总额"],
  "DYNAINFO(14)": ["涨幅"],
  "DYNAINFO(15)": ["开盘金额", "竞价金额", "竞价"],
  "DYNAINFO(54)": ["涨停"],
  "DYNAINFO(55)": ["跌停"],
  "FINANCE(42)": ["上市天数", "上市"],
};

let cachedSnippetCatalog: FieldCatalog | null = null;
let cachedSnippets: readonly FieldSnippet[] = [];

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
  const catalog = getFieldCatalog();
  if (cachedSnippetCatalog !== catalog) {
    cachedSnippetCatalog = catalog;
    cachedSnippets = catalog.fields.market
      .filter((spec) => spec.expression_token.startsWith("DYNAINFO(") || spec.expression_token.startsWith("FINANCE("))
      .map((spec) => ({
        label: spec.expression_token,
        detail: `${spec.expression_token.startsWith("FINANCE(") ? "证券资料" : "即时行情"} · ${spec.label}（${spec.description}）`,
        keywords: [spec.label, ...(SNIPPET_EXTRA_KEYWORDS[spec.expression_token] ?? [])],
      }));
  }
  return cachedSnippets;
}

const up = (s: string) => s.toUpperCase();
const FUNCTION_MAP = new Map(FUNCTIONS.map((spec) => [spec.name, spec]));
const FIELD_MAP = new Map(FIELDS.map((spec) => [up(spec.name), spec]));
const KEYWORD_MAP = new Map(KEYWORDS.map((keyword) => [keyword.name, keyword]));
const RESERVED = new Set([...FUNCTION_MAP.keys(), ...FIELD_MAP.keys(), ...KEYWORD_MAP.keys()]);
const HISTORY_FIELD_NAMES = new Set(FIELDS.filter((spec) => spec.group === "history").map((spec) => up(spec.name)));
const EVENT_FIELD_NAMES = new Set(FIELDS.filter((spec) => spec.group === "extension").map((spec) => up(spec.name)));
const SERIES_FUNCTIONS = new Set([
  "REF",
  "MA",
  "SUM",
  "COUNT",
  "HHV",
  "LLV",
  "EMA",
  "SMA",
  "STD",
  "CROSS",
  "LONGCROSS",
  "BARSCOUNT",
  "BARSLASTCOUNT",
]);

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
): void {
  const spec = call.name && FUNCTION_MAP.get(up(call.name.text));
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
    } else if (RESERVED.has(normalizedName)) {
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
    if (KEYWORD_MAP.has(key)) token.kind = "keyword";
    else if (sig[index + 1]?.text === "(") {
      token.kind = FUNCTION_MAP.has(key) ? "function" : "unknown";
      if (token.kind === "unknown") flag(token, `不支持的函数「${token.text}」`);
    } else if (declaration && declaration.start < token.start) token.kind = declaration.kind;
    else if (declaration) {
      token.kind = "unknown";
      flag(token, `「${token.text}」在声明之前被引用`);
    } else if (FIELD_MAP.has(key) || externalFieldMap.has(key)) token.kind = "field";
    else if (FUNCTION_MAP.has(key)) {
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
      reportCallClosing(top, sig, index, flag);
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
  for (const spec of FUNCTIONS) {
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
  for (const spec of FIELDS) {
    candidates.push({
      label: spec.name,
      kind: "field",
      detail: `${FIELD_GROUP_LABELS[spec.group]} · ${spec.summary}`,
      insert: spec.name,
      caretOffset: 0,
      keywords: spec.keywords,
    });
  }
  for (const snippet of getFieldSnippets()) {
    candidates.push({
      label: snippet.label,
      kind: "field",
      detail: snippet.detail,
      insert: snippet.label,
      caretOffset: 0,
      keywords: snippet.keywords,
    });
  }
  for (const keyword of KEYWORDS) {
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
  const stack: { spec: FunctionSpec | undefined; argument: number }[] = [];
  let previous: Token | undefined;
  for (const token of analysis.tokens) {
    if (token.end > caret) break;
    if (token.kind === "space" || token.kind === "comment") continue;
    if (token.text === "(") {
      stack.push({ spec: previous?.kind === "function" ? FUNCTION_MAP.get(up(previous.text)) : undefined, argument: 0 });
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
        if (HISTORY_FIELD_NAMES.has(key)) flags.usesHistory = true;
        if (EVENT_FIELD_NAMES.has(key)) flags.usesEvent = true;
        if (key === "上榜") flags.usesDragonBoard = true;
      } else if (token.kind === "function") {
        if (SERIES_FUNCTIONS.has(key)) flags.usesSeriesFn = true;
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
