/**
 * 通达信公式子集的轻量着色与补全；词表与 factors/language.py 一致。
 * 只做显示辅助，不做校验——能否保存以后端校验为准。
 */

export type TokenKind = "plain" | "comment" | "string" | "number" | "function" | "field" | "keyword" | "parameter" | "declare";

export interface Token {
  text: string;
  kind: TokenKind;
  start: number;
  end: number;
}

export interface Completion {
  label: string;
  insert: string;
  detail: string;
}

const FUNCTIONS: Record<string, [signature: string, detail: string]> = {
  MA: ["MA(X,N)", "N 周期简单移动平均"],
  EMA: ["EMA(X,N)", "N 周期指数移动平均"],
  SMA: ["SMA(X,N,M)", "加权移动平均，M 为 1 至 N"],
  REF: ["REF(X,N)", "N 周期前的值"],
  HHV: ["HHV(X,N)", "近 N 周期最高值"],
  LLV: ["LLV(X,N)", "近 N 周期最低值"],
  SUM: ["SUM(X,N)", "近 N 周期累加，N=0 从窗口首个有效值累计，支持序列周期"],
  BARSCOUNT: ["BARSCOUNT(X)", "窗口首个有效值至当前的周期数"],
  COUNT: ["COUNT(X,N)", "近 N 周期条件成立次数"],
  STD: ["STD(X,N)", "估算标准差，N 不小于 2"],
  CROSS: ["CROSS(A,B)", "A 在末根上穿 B"],
  LONGCROSS: ["LONGCROSS(A,B,N)", "前 N 周期 A 严格小于 B，末根上穿 B"],
  BETWEEN: ["BETWEEN(A,B,C)", "A 介于 B 和 C 之间，包含两端，顺序不限"],
  IF: ["IF(条件,A,B)", "条件非 0 取 A，否则取 B"],
  ABS: ["ABS(X)", "绝对值"],
  MIN: ["MIN(A,B)", "较小值"],
  MAX: ["MAX(A,B)", "较大值"],
  LAST_VALUE: ["LAST_VALUE(X)", "历史序列末值"],
  CONST: ["CONST(X)", "取序列末值作为常量"],
  DYNAINFO: ["DYNAINFO(N)", "即时行情，N 为 3、4、5、6、7、8、10、14、26；6 为当日最低价"],
  CODELIKE: ["CODELIKE('60')", "证券代码以该文本开头"],
  NAMELIKE: ["NAMELIKE('ST')", "证券名称以该文本开头"],
  NAMEINCLUDE: ["NAMEINCLUDE('退')", "证券名称包含该文本"],
};

const FIELDS: Record<string, string> = {
  C: "收盘价",
  CLOSE: "收盘价",
  O: "开盘价",
  OPEN: "开盘价",
  H: "最高价",
  HIGH: "最高价",
  L: "最低价",
  LOW: "最低价",
  V: "成交量（手）",
  VOL: "成交量（手）",
  AMOUNT: "成交额（元）",
  CAPITAL: "流通股本（手）",
  TOTALCAPITAL: "总股本（手）",
  持仓成本价: "含费成本（元/股），仅持仓上下文",
  持仓收益率: "百分数，5 表示 5%，仅持仓上下文",
  持有交易日数: "买入当天为 0，仅持仓上下文",
};

const KEYWORDS: Record<string, string> = { AND: "且", OR: "或", NOT: "非" };

// 与后端记号同序；注释与文本未闭合时延伸到末尾，便于着色。
const TOKEN =
  /\s+|\{[^}]*\}?|'[^'\r\n]*'?|"[^"\r\n]*"?|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[\p{L}_][\p{L}\p{N}_]*|:=|<>|>=|<=|[\s\S]/uy;
const IDENT = /^[\p{L}_]/u;

const upper = (s: string) => s.toUpperCase();

/** 切分并着色；声明（行首 名称:= / 名称:）、函数调用、字段、关键字、参数各自成类。 */
export function tokenize(text: string, parameters: string[] = []): Token[] {
  const params = new Set(parameters.map((p) => upper(p.trim())).filter(Boolean));
  const tokens: Token[] = [];
  for (let i = 0; i < text.length; ) {
    TOKEN.lastIndex = i;
    const word = TOKEN.exec(text)?.[0] ?? text.slice(i);
    tokens.push({ text: word, kind: "plain", start: i, end: i + word.length });
    i += word.length;
  }
  let next = "";
  for (let i = tokens.length - 1; i >= 0; i--) {
    const t = tokens[i]!;
    const c = t.text[0]!;
    const w = upper(t.text);
    if (/\s/.test(c)) continue;
    if (c === "{") t.kind = "comment";
    else if (c === "'" || c === '"') t.kind = "string";
    else if (/[0-9.]/.test(c) && t.text !== ".") t.kind = "number";
    else if (IDENT.test(c)) {
      if (w in KEYWORDS) t.kind = "keyword";
      else if (next === "(" && w in FUNCTIONS) t.kind = "function";
      else if (w in FIELDS) t.kind = "field";
      else if (params.has(w)) t.kind = "parameter";
      else if (next === ":=" || next === ":") t.kind = "declare";
    }
    if (t.kind !== "comment") next = t.text;
  }
  return tokens;
}

/**
 * 光标处补全候选：此前声明的变量、参数、函数、字段与关键字，按前缀大小写无关匹配。
 *
 * :param all: 为真时空前缀也列出全部（Ctrl+空格）。
 * :return: 替换起点与候选；位于注释或文本内时为 null。
 */
export function completions(text: string, cursor: number, parameters: string[], all = false): { from: number; items: Completion[] } | null {
  const prefix = /[\p{L}\p{N}_]+$/u.exec(text.slice(0, cursor))?.[0] ?? "";
  if ((!prefix && !all) || /^\p{N}/u.test(prefix)) return null;
  const from = cursor - prefix.length;
  const before = tokenize(text.slice(0, from), parameters);
  const last = before.at(-1);
  if (last?.kind === "comment" && !last.text.endsWith("}")) return null;
  if (last?.kind === "string" && (last.text.length < 2 || !last.text.endsWith(last.text[0]!))) return null;

  const key = upper(prefix);
  const items: Completion[] = [];
  const seen = new Set<string>();
  const add = (name: string, label: string, insert: string, detail: string) => {
    if (upper(name).startsWith(key) && !seen.has(upper(name))) (seen.add(upper(name)), items.push({ label, insert, detail }));
  };
  for (const t of before) if (t.kind === "declare") add(t.text, t.text, t.text, "变量");
  for (const p of parameters.map((p) => p.trim()).filter(Boolean)) add(p, p, p, "参数");
  for (const [name, [signature, detail]] of Object.entries(FUNCTIONS)) add(name, signature, `${name}(`, detail);
  for (const [name, detail] of Object.entries(FIELDS)) add(name, name, name, detail);
  for (const [name, detail] of Object.entries(KEYWORDS)) add(name, name, `${name} `, detail);
  return { from, items };
}
