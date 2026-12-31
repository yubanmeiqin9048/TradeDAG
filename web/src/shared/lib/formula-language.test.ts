// @vitest-environment node
import { getFieldCatalog, getFieldLabelMap } from "./field-catalog";
import {
  completionContext,
  completionsFor,
  getDynainfoCodes,
  getFields,
  getFieldSnippets,
  getFinanceCodes,
  getFunctions,
  getKeywords,
  lineColumnAt,
  offsetAt,
  signatureAt,
  tokenizeFormula,
} from "./formula-language";
import { syncOutputs, syncParameters } from "@/features/formulas/formulas-page";

const kinds = (text: string) =>
  tokenizeFormula(text)
    .tokens.filter((t) => t.text.trim())
    .map((t) => `${t.text}:${t.kind}`);
const labels = (text: string, forced = false) => {
  const lex = tokenizeFormula(text);
  const context = completionContext(lex, text, text.length);
  return context ? completionsFor(lex, context, forced).map((i) => i.label) : undefined;
};

describe("公式着色", () => {
  it("区分输出、中间变量、函数、字段、参数、数值与注释", () => {
    expect(kinds("均线:MA(C,N); {说明} X:=1.5")).toEqual([
      "均线:output",
      "::punctuation",
      "MA:function",
      "(:punctuation",
      "C:field",
      ",:punctuation",
      "N:parameter",
      "):punctuation",
      ";:punctuation",
      "{说明}:comment",
      "X:variable",
      ":=:punctuation",
      "1.5:number",
    ]);
  });

  it("引用前文声明时沿用其类别", () => {
    expect(kinds("A:=C; B:A>1;").filter((k) => /^[AB]:/.test(k))).toEqual(["A:variable", "B:output", "A:variable"]);
  });

  it("未闭合注释与文本延伸到末尾", () => {
    expect(kinds("A:1 {没完 MA(")).toEqual(["A:output", "::punctuation", "1:number", "{没完 MA(:comment"]);
    expect(kinds("X:NAMELIKE('ST")).toContain("'ST:string");
  });

  it("识别累计、计数、区间及持续上穿函数", () => {
    const functions = tokenizeFormula("X:SUM(C,BARSCOUNT(C))+BETWEEN(C,1,2)+LONGCROSS(C,O,3)+DYNAINFO(6);")
      .tokens.filter((t) => t.kind === "function")
      .map((t) => t.text);
    expect(functions).toEqual(["SUM", "BARSCOUNT", "BETWEEN", "LONGCROSS", "DYNAINFO"]);
  });
});

describe("推导参数与输出", () => {
  const text = "{注释 Q} A:=MA(C,N);\n快线:A;\n金叉:CROSS(快线,REF(C,M)) AND V>K;";
  const req = {
    mode: "kline" as const,
    uses_history: true,
    uses_event_fields: false,
    uses_dragon_board: false,
    uses_position_fields: false,
    uses_recursive_window: false,
    minimum_bars: 1,
  };

  it("输出只取 名称: 声明，不含中间变量", () => {
    expect(tokenizeFormula(text).outputs).toEqual(["快线", "金叉"]);
  });
  it("参数排除字段、函数、关键字、声明与注释", () => {
    expect(tokenizeFormula(text).parameters).toEqual(["N", "M", "K"]);
  });
  it("同步保留已有设置并补默认值", () => {
    const keep = { name: "n", kind: "number" as const, default: 3, minimum: 0, maximum: 9 };
    const params = syncParameters(text, [keep], new Map());
    expect(params[0]).toEqual({ ...keep, name: "N" });
    expect(params.map((p) => p.name)).toEqual(["N", "M", "K"]);
    const outs = syncOutputs(text, [{ name: "金叉", kind: "signal", input_requirement: req }], new Map());
    expect(outs).toEqual([
      { name: "快线", kind: "number", input_requirement: req },
      { name: "金叉", kind: "signal", input_requirement: req },
    ]);
  });
  it("暂时消失的名称再出现时恢复设置", () => {
    const mem = new Map();
    const first = syncOutputs("X:C>O;", [{ name: "X", kind: "signal", input_requirement: req }], mem);
    const gone = syncOutputs("Y:C>O;", first, mem);
    expect(syncOutputs("X:C>O;", gone, mem)).toEqual([{ name: "X", kind: "signal", input_requirement: req }]);
  });
  it("单表达式公式自动命名输出，已有唯一输出时沿用", () => {
    expect(syncOutputs("C>MA(C,N)", [], new Map())).toEqual([{ name: "结果", kind: "number", input_requirement: req }]);
    expect(syncOutputs("C>MA(C,N)", [{ name: "放量", kind: "signal", input_requirement: req }], new Map())).toEqual([
      { name: "放量", kind: "signal", input_requirement: req },
    ]);
    expect(syncOutputs("A:=C; A>1", [], new Map())).toEqual([{ name: "结果", kind: "number", input_requirement: req }]);
    expect(syncOutputs("", [{ name: "X", kind: "number", input_requirement: req }], new Map())).toEqual([]);
  });
});

describe("公式补全", () => {
  it("前缀优先、包含其次，函数插入括号并停在括号内", () => {
    const text = "X:=ma";
    const lex = tokenizeFormula(text);
    const context = completionContext(lex, text, 5)!;
    expect(context.from).toBe(3);
    const items = completionsFor(lex, context);
    expect(items.map((i) => i.label)).toEqual(["MA", "MAX", "EMA", "SMA"]);
    expect(items[0]).toMatchObject({ insert: "MA()", caretOffset: -1 });
  });
  it("包含此前声明的名称与参数", () => {
    expect(labels("均线:MA(C,N);\nX:=均")).toEqual(["均线"]);
    expect(labels("X:=MA(C,PERIOD);\nY:=PER")).toEqual(["PERIOD"]);
  });
  it("支持按中文业务提示词检索并插入通达信基础字段与编号表达式", () => {
    expect(labels("X:=上市")).toEqual(["FINANCE(42)"]);
    expect(labels("X:=涨停")).toEqual(["涨停价"]);
    expect(labels("X:=跌停")).toEqual(["跌停价"]);
    expect(labels("X:=最新")).toEqual(["DYNAINFO(7)"]);
    expect(labels("X:=流通股")).toEqual(["CAPITAL"]);
    expect(labels("X:=总股本")).toEqual(["TOTALCAPITAL"]);
    expect(labels("X:=竞价")).toEqual(["竞价未匹配比", "竞价未匹配额", "DYNAINFO(15)"]);
    expect(labels("X:=未匹配")).toEqual(["竞价未匹配比", "竞价未匹配额"]);
    expect(labels("X:=卖压")).toEqual(["竞价未匹配比", "竞价未匹配额"]);
    expect(labels("X:=收盘")).toEqual(["收盘封板", "收盘封单额", "C", "DYNAINFO(3)"]);
    expect(labels("X:=IO")).toContain("DYNAINFO(54)");
    expect(labels("X:=参考净值")).toEqual(["DYNAINFO(54)"]);
    expect(labels("X:=折溢")).toEqual(["折溢价率"]);
    expect(labels("X:=溢价率")).toEqual(["折溢价率"]);
    expect(labels("X:=折价率")).toEqual(["折溢价率"]);
    expect(labels("X:=品种类型")).toEqual(["FINANCE(3)"]);
    expect(labels("X:=场内ETF")).toEqual(["FINANCE(3)"]);
    expect(labels("X:=ZTP")).toEqual(["ZTPRICE"]);
    expect(labels("X:=DTP")).toEqual(["DTPRICE"]);
  });
  it("将涨停价、跌停价、折溢价率、竞价未匹配字段与 ZTPRICE/DTPRICE/FINANCE(3)/DYNAINFO(54) 正确着色且不误判为参数", () => {
    const lex = tokenizeFormula(
      "信号:FINANCE(3)=7 AND DYNAINFO(54)>0 AND 折溢价率<1.5% AND 竞价未匹配比<-3% AND 竞价未匹配额<0 AND C>=ZTPRICE(REF(C,1),0.1) AND C<=涨停价;",
    );
    expect(lex.parameters).toEqual([]);
    expect(lex.tokens.filter((t) => t.kind === "field").map((t) => t.text)).toEqual([
      "折溢价率",
      "竞价未匹配比",
      "竞价未匹配额",
      "C",
      "C",
      "C",
      "涨停价",
    ]);
    expect(lex.tokens.filter((t) => t.kind === "function").map((t) => t.text)).toEqual([
      "FINANCE",
      "DYNAINFO",
      "ZTPRICE",
      "REF",
    ]);
  });
  it("注释、文本内不弹出；空前缀只在强制时列出全部", () => {
    expect(labels("{MA")).toBeUndefined();
    expect(labels("X:NAMELIKE('MA")).toBeUndefined();
    expect(labels("X:=")).toEqual([]);
    expect(labels("X:=", true)!.length).toBeGreaterThan(20);
  });
});

describe("签名与行列", () => {
  it("签名提示定位最内层调用与当前参数", () => {
    const a = "X:MA(C,REF(O,";
    expect(signatureAt(tokenizeFormula(a), a.length)).toMatchObject({ spec: { name: "REF" }, argument: 1 });
    const b = "X:MA(C,REF(O,1),";
    expect(signatureAt(tokenizeFormula(b), b.length)).toMatchObject({ spec: { name: "MA" }, argument: 2 });
  });
  it("行列与偏移互换", () => {
    const text = "A:C;\nB:O;";
    expect(offsetAt(text, 2, 3)).toBe(7);
    expect(lineColumnAt(text, 7)).toEqual({ line: 2, column: 3 });
    expect(offsetAt(text, 9, 1)).toBe(text.length);
  });
});

describe("内联表达式模式与上下文动态字段", () => {
  const externalFields = [
    { name: "五日均线", label: "五日均线", summary: "计算 · 命名计算字段" },
    { name: "买入均价", label: "买入均价", summary: "股票池 · 入池价" },
  ];

  it("将上下文外部字段着色为 field，未知标识符着色为 unknown 而不视为公式参数", () => {
    const ok = tokenizeFormula("DYNAINFO(7) / 五日均线 - 1", { mode: "expression", externalFields });
    expect(ok.parameters).toEqual([]);
    expect(ok.tokens.filter((t) => t.text === "五日均线").map((t) => t.kind)).toEqual(["field"]);

    const bad = tokenizeFormula("DYNAINFO(7) / 未知字段", { mode: "expression", externalFields });
    expect(bad.parameters).toEqual([]);
    expect(bad.tokens.filter((t) => t.text === "未知字段").map((t) => t.kind)).toEqual(["unknown"]);
  });

  it("补全候选包含上下文外部字段与通达信函数", () => {
    const text = "DYNAINFO(7) / 五";
    const opts = { mode: "expression" as const, externalFields };
    const lex = tokenizeFormula(text, opts);
    const ctx = completionContext(lex, text, text.length)!;
    const items = completionsFor(lex, ctx, false, 60, opts);
    expect(items[0]).toMatchObject({ label: "五日均线", kind: "field", insert: "五日均线" });
  });
});

describe("与后端字段及公式语言目录实时同步", () => {
  it("函数表名称、参数个数与变长下限与后端 ARITY 严格一致", () => {
    const fieldCatalog = getFieldCatalog();
    const arity = fieldCatalog.language.arity;
    const variadic = fieldCatalog.language.variadic_min_arity;
    const functions = getFunctions();
    expect(functions.map((f) => f.name).sort()).toEqual(Object.keys(arity).sort());
    for (const fn of functions) {
      expect(fn.params.length).toBe(arity[fn.name]);
      expect(fn.minParams).toBe(variadic[fn.name]);
    }
    expect(getKeywords().map((k) => k.name)).toEqual(fieldCatalog.language.keywords.map((k) => k.name));
  });

  it("语言内置字段与分组与后端 language 目录严格一致", () => {
    const fieldCatalog = getFieldCatalog();
    const expectedGroups = new Map<string, string>();
    for (const name of fieldCatalog.language.history) expectedGroups.set(name, "history");
    for (const name of fieldCatalog.language.current_symbols) expectedGroups.set(name, "facts");
    for (const name of fieldCatalog.language.fact_symbols) expectedGroups.set(name, "facts");
    for (const name of fieldCatalog.language.position) expectedGroups.set(name, "position");
    for (const name of fieldCatalog.language.event_fields) expectedGroups.set(name, "extension");

    const fields = getFields();
    expect(fields.map((f) => f.name).sort()).toEqual([...expectedGroups.keys()].sort());
    for (const field of fields) {
      expect(field.group).toBe(expectedGroups.get(field.name));
    }
  });

  it("编号补全项与标签映射完整覆盖后端静态字段目录", () => {
    const fieldCatalog = getFieldCatalog();
    const expectedSnippets = [
      ...getDynainfoCodes().map((code) => `DYNAINFO(${code})`),
      ...getFinanceCodes().map((code) => `FINANCE(${code})`),
    ].sort();
    expect(getFieldSnippets().map((s) => s.label).sort()).toEqual(expectedSnippets);

    const allStaticKeys = Object.values(fieldCatalog.fields)
      .flat()
      .map((f) => `${f.namespace}:${f.field}`)
      .sort();
    expect(Object.keys(getFieldLabelMap()).sort()).toEqual(allStaticKeys);
  });
});
