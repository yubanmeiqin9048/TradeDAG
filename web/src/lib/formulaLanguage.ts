/**
 * 通达信风格公式的前端词法表，与 factors/workbench/language.py 的 TOKEN、HISTORY、
 * POSITION、ARITY 保持一致。只服务于编辑器高亮、补全和签名提示；校验、保存和试算仍以服务端
 * 公式引擎为准，前端不据此拒绝任何文本。
 */

export type FunctionSpec = {
  name: string;
  /** 参数占位名，长度即服务端要求的参数个数 */
  params: string[];
  summary: string;
};

export type FieldGroup = "history" | "position" | "facts";

export type FieldSpec = {
  name: string;
  group: FieldGroup;
  summary: string;
};

export const FUNCTIONS: readonly FunctionSpec[] = [
  { name: "MA", params: ["X", "N"], summary: "N 周期简单移动平均（含当根）" },
  { name: "EMA", params: ["X", "N"], summary: "指数移动平均，平滑系数 2/(N+1)" },
  { name: "SMA", params: ["X", "N", "M"], summary: "加权移动平均：(M×X + (N−M)×前值) / N" },
  { name: "CROSS", params: ["A", "B"], summary: "当根 A>B 且前一根 A≤B 时取 1，否则取 0" },
  { name: "IF", params: ["COND", "A", "B"], summary: "条件成立取 A，否则取 B" },
  { name: "REF", params: ["X", "N"], summary: "N 周期前的 X" },
  { name: "HHV", params: ["X", "N"], summary: "N 周期内最高值（含当根）" },
  { name: "LLV", params: ["X", "N"], summary: "N 周期内最低值（含当根）" },
  { name: "SUM", params: ["X", "N"], summary: "N 周期累加（含当根）" },
  { name: "COUNT", params: ["COND", "N"], summary: "N 周期内条件成立的次数（含当根）" },
  { name: "ABS", params: ["X"], summary: "绝对值" },
  { name: "MAX", params: ["A", "B"], summary: "两者取大" },
  { name: "MIN", params: ["A", "B"], summary: "两者取小" },
  {
    name: "DYNAINFO",
    params: ["N"],
    summary:
      "即时行情，N 为固定整数：3 昨收、4 当日开盘、5 最高价、7 现价、8 总量（手）、10 总金额（元）、14 涨幅比例（0.05 表示 5%）、26 涨停价；缺失数据不可计算",
  },
  { name: "LAST_VALUE", params: ["X"], summary: "取序列最后一根的值" },
  { name: "CONST", params: ["X"], summary: "将序列最后一根的值固定为本次窗口常量；缺失末值不向前寻找" },
  { name: "STD", params: ["X", "N"], summary: "N 周期估算标准差（含当根），分母 N-1，N 至少为 2" },
  { name: "CODELIKE", params: ["'前缀'"], summary: "证券代码以指定文本开头时为 1" },
  { name: "NAMELIKE", params: ["'前缀'"], summary: "当前证券名称以指定文本开头时为 1" },
  { name: "NAMEINCLUDE", params: ["'文本'"], summary: "当前证券名称包含指定文本时为 1" },
];

export const FIELDS: readonly FieldSpec[] = [
  { name: "CAPITAL", group: "facts", summary: "当前流通股本（手），不是逐日历史股本" },
  { name: "TOTALCAPITAL", group: "facts", summary: "当前总股本（手），不是逐日历史股本" },
  { name: "C", group: "history", summary: "收盘价" },
  { name: "CLOSE", group: "history", summary: "收盘价" },
  { name: "O", group: "history", summary: "开盘价" },
  { name: "OPEN", group: "history", summary: "开盘价" },
  { name: "H", group: "history", summary: "最高价" },
  { name: "HIGH", group: "history", summary: "最高价" },
  { name: "L", group: "history", summary: "最低价" },
  { name: "LOW", group: "history", summary: "最低价" },
  { name: "V", group: "history", summary: "成交量（手）" },
  { name: "VOL", group: "history", summary: "成交量（手）" },
  { name: "AMOUNT", group: "history", summary: "成交额" },
  { name: "持仓成本价", group: "position", summary: "持仓成本价，仅持仓上下文可用" },
  { name: "持仓收益率", group: "position", summary: "持仓收益率，仅持仓上下文可用" },
  { name: "持有交易日数", group: "position", summary: "不含买入日、含判定日，仅持仓上下文可用" },
];

export const KEYWORDS: readonly { name: string; summary: string }[] = [
  { name: "AND", summary: "逻辑与" },
  { name: "OR", summary: "逻辑或" },
  { name: "NOT", summary: "逻辑非" },
];

export const FIELD_GROUP_LABELS: Record<FieldGroup, string> = {
  history: "行情序列",
  position: "持仓",
  facts: "证券资料",
};

const FUNCTION_MAP = new Map(FUNCTIONS.map((spec) => [spec.name, spec]));
const FIELD_MAP = new Map(FIELDS.map((spec) => [spec.name.toUpperCase(), spec]));
const KEYWORD_SET = new Set(KEYWORDS.map((keyword) => keyword.name));

// 与服务端 IDENT、NUMBER、TOKEN 正则等价；服务端 [^\W\d] 以 Unicode 字母和下划线近似。
const IDENT_SOURCE = String.raw`[\p{L}\p{M}_][\p{L}\p{M}\p{N}_]*`;
const NUMBER_SOURCE = String.raw`(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?`;
const TOKEN = new RegExp(
  String.raw`\s+|\{[^{}]*\}|'[^'\r\n]*'|"[^"\r\n]*"|${NUMBER_SOURCE}|${IDENT_SOURCE}|:=|<>|>=|<=|.`,
  "gsu",
);
const IDENT = new RegExp(`^${IDENT_SOURCE}$`, "u");
const NUMBER = new RegExp(`^${NUMBER_SOURCE}$`);
const WORD_CHAR = /[\p{L}\p{M}\p{N}_]/u;
const OPERATORS = new Set(["+", "-", "*", "/", ">", "<", "=", "<>", ">=", "<="]);
const PUNCTUATION = new Set([":=", ":", ";", ",", "(", ")"]);

export type TokenKind =
  | "space"
  | "comment"
  | "number"
  | "string"
  | "function"
  | "field"
  | "keyword"
  | "parameter"
  | "output"
  | "variable"
  | "operator"
  | "punctuation"
  /** 服务端无法解析的符号：未声明的名称、不支持的函数、未闭合的注释括号等 */
  | "unknown";

export type FormulaToken = {
  kind: TokenKind;
  text: string;
  /** 文本中的 UTF-16 起止偏移，end 不含 */
  start: number;
  end: number;
};

export type Declaration = {
  name: string;
  /** `名称:` 为输出，`名称:=` 为中间变量 */
  kind: "output" | "variable";
  start: number;
};

export type FormulaAnalysis = {
  tokens: FormulaToken[];
  declarations: Declaration[];
};

function rawKind(word: string): TokenKind | "identifier" {
  if (/^\s/u.test(word)) return "space";
  if (word.length > 1 && word.startsWith("{") && word.endsWith("}")) return "comment";
  if (NUMBER.test(word)) return "number";
  if (/^(?:'[^'\r\n]*'|"[^"\r\n]*")$/u.test(word)) return "string";
  if (IDENT.test(word)) return "identifier";
  if (OPERATORS.has(word)) return "operator";
  if (PUNCTUATION.has(word)) return "punctuation";
  return "unknown";
}

/**
 * 切分并分类公式文本；分类顺序与服务端表达式解析一致：关键字、函数调用、已声明名称、参数、字段。
 *
 * :param text: 公式原文
 * :param parameters: 草稿声明的参数名，按大小写无关匹配
 * :return: 覆盖全文的记号序列（含空白与注释）及按出现顺序排列的声明
 */
export function analyzeFormula(text: string, parameters: readonly string[] = []): FormulaAnalysis {
  const tokens: Array<Omit<FormulaToken, "kind"> & { kind: TokenKind | "identifier" }> = [];
  for (const match of text.matchAll(TOKEN)) {
    const start = match.index ?? 0;
    tokens.push({ kind: rawKind(match[0]), text: match[0], start, end: start + match[0].length });
  }
  const significant = tokens.filter((token) => token.kind !== "space" && token.kind !== "comment");
  const parameterSet = new Set(parameters.map((name) => name.toUpperCase()));
  const declarations: Declaration[] = [];
  const declared = new Map<string, Declaration>();

  let statementStart = true;
  significant.forEach((token, index) => {
    const next = significant[index + 1]?.text;
    if (statementStart && token.kind === "identifier" && (next === ":=" || next === ":")) {
      const declaration: Declaration = { name: token.text, kind: next === ":" ? "output" : "variable", start: token.start };
      declarations.push(declaration);
      if (!declared.has(token.text.toUpperCase())) declared.set(token.text.toUpperCase(), declaration);
      token.kind = declaration.kind;
    }
    statementStart = token.text === ";";
  });

  significant.forEach((token, index) => {
    if (token.kind !== "identifier") return;
    const upper = token.text.toUpperCase();
    // 服务端只允许引用此前已声明的名称；在声明之前出现的同名符号按未知处理。
    const declaration = declared.get(upper);
    if (KEYWORD_SET.has(upper)) token.kind = "keyword";
    else if (significant[index + 1]?.text === "(") token.kind = FUNCTION_MAP.has(upper) ? "function" : "unknown";
    else if (declaration && declaration.start < token.start) token.kind = declaration.kind;
    else token.kind = parameterSet.has(upper) ? "parameter" : FIELD_MAP.has(upper) ? "field" : "unknown";
  });

  return { tokens: tokens as FormulaToken[], declarations };
}

/**
 * 推导公式文本引用的参数名：既不是关键字、函数名、字段，也未在文本任何位置声明为输出或中间变量的标识符。
 * 函数调用位置的未知名称不算参数，由服务端报告不支持的函数。
 *
 * :param text: 公式原文
 * :return: 按首次出现顺序去重（大小写无关）的参数名，保留首次出现时的写法
 */
export function referencedParameters(text: string): string[] {
  const { tokens, declarations } = analyzeFormula(text);
  const declared = new Set(declarations.map((declaration) => declaration.name.toUpperCase()));
  const significant = tokens.filter((token) => token.kind !== "space" && token.kind !== "comment");
  const seen = new Set<string>();
  const names: string[] = [];
  significant.forEach((token, index) => {
    const upper = token.text.toUpperCase();
    if (
      token.kind !== "unknown" ||
      !IDENT.test(token.text) ||
      significant[index + 1]?.text === "(" ||
      FUNCTION_MAP.has(upper) ||
      declared.has(upper) ||
      seen.has(upper)
    )
      return;
    seen.add(upper);
    names.push(token.text);
  });
  return names;
}

export type CompletionKind = "function" | "field" | "keyword" | "parameter" | "output" | "variable";

export type Completion = {
  label: string;
  kind: CompletionKind;
  detail: string;
  /** 替换当前单词的文本 */
  insert: string;
  /** 插入后光标相对插入文本末尾的偏移；函数补全停在括号内为 -1 */
  caretOffset: number;
};

export type CompletionContext = {
  /** 当前单词起点；补全替换 [from, caret) */
  from: number;
  prefix: string;
};

const KIND_RANK: Record<CompletionKind, number> = {
  variable: 0,
  output: 0,
  parameter: 1,
  function: 2,
  field: 3,
  keyword: 4,
};

/**
 * 取光标前的单词作为补全上下文；位于注释内或单词以数字开头时不补全。
 */
export function completionContext(text: string, caret: number): CompletionContext | null {
  if (text.lastIndexOf("{", caret - 1) > text.lastIndexOf("}", caret - 1)) return null;
  let from = caret;
  while (from > 0 && WORD_CHAR.test(text[from - 1] ?? "")) from -= 1;
  const prefix = text.slice(from, caret);
  if (/^\p{N}/u.test(prefix)) return null;
  return { from, prefix };
}

/**
 * 按前缀筛选补全候选：前文已声明的名称、参数、函数、字段和关键字。
 * 前缀匹配优先于包含匹配；与前缀完全相同的非函数候选不再提示，避免回车被补全占用。
 *
 * :param analysis: 当前文本的分析结果
 * :param parameters: 草稿参数名
 * :param context: 补全上下文
 * :param limit: 最多返回的候选数
 * :return: 排序后的候选，可能为空
 */
export function completionsFor(
  analysis: FormulaAnalysis,
  parameters: readonly string[],
  context: CompletionContext,
  limit = 40,
): Completion[] {
  const candidates: Completion[] = [];
  for (const declaration of analysis.declarations) {
    if (declaration.start >= context.from) continue;
    candidates.push({
      label: declaration.name,
      kind: declaration.kind,
      detail: declaration.kind === "output" ? "前文声明的输出" : "前文声明的中间变量",
      insert: declaration.name,
      caretOffset: 0,
    });
  }
  for (const name of parameters) {
    if (name) candidates.push({ label: name, kind: "parameter", detail: "公式参数", insert: name, caretOffset: 0 });
  }
  for (const spec of FUNCTIONS) {
    candidates.push({
      label: spec.name,
      kind: "function",
      detail: `${spec.name}(${spec.params.join(", ")}) · ${spec.summary}`,
      insert: `${spec.name}()`,
      caretOffset: -1,
    });
  }
  for (const spec of FIELDS) {
    candidates.push({
      label: spec.name,
      kind: "field",
      detail: `${FIELD_GROUP_LABELS[spec.group]} · ${spec.summary}`,
      insert: spec.name,
      caretOffset: 0,
    });
  }
  for (const keyword of KEYWORDS) {
    candidates.push({ label: keyword.name, kind: "keyword", detail: keyword.summary, insert: keyword.name, caretOffset: 0 });
  }

  const prefix = context.prefix.toUpperCase();
  const seen = new Set<string>();
  const ranked: Array<{ item: Completion; score: number }> = [];
  for (const item of candidates) {
    const label = item.label.toUpperCase();
    if (seen.has(label)) continue;
    if (label === prefix && item.kind !== "function") continue;
    const score = label.startsWith(prefix) ? 0 : label.includes(prefix) ? 1 : -1;
    if (score < 0) continue;
    seen.add(label);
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

export type Signature = {
  spec: FunctionSpec;
  /** 光标所在参数的零基序号 */
  argument: number;
};

/**
 * 找出光标所在的最内层已支持函数调用，用于参数提示。
 */
export function signatureAt(analysis: FormulaAnalysis, caret: number): Signature | null {
  const stack: Array<{ spec: FunctionSpec | undefined; argument: number }> = [];
  let previous: FormulaToken | undefined;
  for (const token of analysis.tokens) {
    if (token.end > caret) break;
    if (token.kind === "space" || token.kind === "comment") continue;
    if (token.text === "(") {
      const spec = previous?.kind === "function" ? FUNCTION_MAP.get(previous.text.toUpperCase()) : undefined;
      stack.push({ spec, argument: 0 });
    } else if (token.text === ",") {
      const top = stack[stack.length - 1];
      if (top) top.argument += 1;
    } else if (token.text === ")") {
      stack.pop();
    }
    previous = token;
  }
  for (let index = stack.length - 1; index >= 0; index -= 1) {
    const entry = stack[index];
    if (entry?.spec) return { spec: entry.spec, argument: entry.argument };
  }
  return null;
}

/**
 * 把服务端的一基行列换算为文本偏移；超出范围时收敛到行尾或文末。
 */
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

/**
 * 文本偏移对应的一基行列。
 */
export function lineColumnAt(text: string, offset: number): { line: number; column: number } {
  const before = text.slice(0, offset);
  const line = before.split("\n").length;
  return { line, column: offset - (before.lastIndexOf("\n") + 1) + 1 };
}
