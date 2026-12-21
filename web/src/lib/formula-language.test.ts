// @vitest-environment node
import { getFieldCatalog, getFieldLabelMap } from "./field-catalog";
import {
  analyzeFormula,
  completionContext,
  completionsFor,
  formulaInputRequirement,
  getDynainfoCodes,
  getFields,
  getFieldSnippets,
  getFinanceCodes,
  getFunctions,
  getKeywords,
  lineColumnAt,
  offsetAt,
  signatureAt,
} from "./formula-language";
import { syncOutputs, syncParameters } from "../pages/formulas";

const kinds = (text: string) =>
  analyzeFormula(text)
    .tokens.filter((t) => t.text.trim())
    .map((t) => `${t.text}:${t.kind}`);
const messages = (text: string) => analyzeFormula(text).diagnostics.map((d) => d.message);
const labels = (text: string, forced = false) => {
  const analysis = analyzeFormula(text);
  const context = completionContext(analysis, text, text.length);
  return context ? completionsFor(analysis, context, forced).map((i) => i.label) : undefined;
};

describe("公式着色", () => {
  it("区分输出、中间变量、函数、字段、参数、数值与注释", () => {
    expect(kinds("均线:MA(C,N); {说明} X:=1.5")).toEqual([
      "均线:output", "::punctuation", "MA:function", "(:punctuation", "C:field", ",:punctuation", "N:parameter", "):punctuation",
      ";:punctuation", "{说明}:comment", "X:variable", ":=:punctuation", "1.5:number",
    ]);
  });

  it("引用前文声明时沿用其类别", () => {
    expect(kinds("A:=C; B:A>1;").filter((k) => /^[AB]:/.test(k))).toEqual(["A:variable", "B:output", "A:variable"]);
  });

  it("未闭合注释与文本延伸到末尾并提示", () => {
    expect(kinds("A:1 {没完 MA(")).toEqual(["A:output", "::punctuation", "1:number", "{没完 MA(:comment"]);
    expect(messages("A:1 {没完")).toEqual(["注释缺少右花括号 }"]);
    expect(kinds("X:NAMELIKE('ST")).toContain("'ST:string");
    expect(messages("X:NAMELIKE('ST")).toContain("文本缺少结尾引号");
  });

  it("识别累计、计数、区间及持续上穿函数", () => {
    const functions = analyzeFormula("X:SUM(C,BARSCOUNT(C))+BETWEEN(C,1,2)+LONGCROSS(C,O,3)+DYNAINFO(6);")
      .tokens.filter((t) => t.kind === "function")
      .map((t) => t.text);
    expect(functions).toEqual(["SUM", "BARSCOUNT", "BETWEEN", "LONGCROSS", "DYNAINFO"]);
  });
});

describe("推导参数与输出", () => {
  const text = "{注释 Q} A:=MA(C,N);\n快线:A;\n金叉:CROSS(快线,REF(C,M)) AND V>K;";
  it("输出只取 名称: 声明，不含中间变量", () => {
    expect(analyzeFormula(text).outputs).toEqual(["快线", "金叉"]);
  });
  it("参数排除字段、函数、关键字、声明与注释", () => {
    expect(analyzeFormula(text).parameters).toEqual(["N", "M", "K"]);
  });
  it("合法文本没有诊断", () => {
    expect(analyzeFormula(text).diagnostics).toEqual([]);
  });
  it("同步保留已有设置并补默认值", () => {
    const keep = { name: "n", kind: "number" as const, default: 3, minimum: 0, maximum: 9 };
    const params = syncParameters(text, [keep], new Map());
    expect(params[0]).toEqual({ ...keep, name: "N" });
    expect(params.map((p) => p.name)).toEqual(["N", "M", "K"]);
    const outs = syncOutputs(text, [{ name: "金叉", kind: "signal" }], new Map());
    expect(outs).toEqual([{ name: "快线", kind: "number" }, { name: "金叉", kind: "signal" }]);
  });
  it("暂时消失的名称再出现时恢复设置", () => {
    const mem = new Map();
    const first = syncOutputs("X:C>O;", [{ name: "X", kind: "signal" }], mem);
    const gone = syncOutputs("Y:C>O;", first, mem);
    expect(syncOutputs("X:C>O;", gone, mem)).toEqual([{ name: "X", kind: "signal" }]);
  });
  it("单表达式公式自动命名输出，已有唯一输出时沿用", () => {
    expect(syncOutputs("C>MA(C,N)", [], new Map())).toEqual([{ name: "结果", kind: "number" }]);
    expect(syncOutputs("C>MA(C,N)", [{ name: "放量", kind: "signal" }], new Map())).toEqual([{ name: "放量", kind: "signal" }]);
    expect(syncOutputs("A:=C; A>1", [], new Map())).toEqual([{ name: "结果", kind: "number" }]);
    expect(syncOutputs("", [{ name: "X", kind: "number" }], new Map())).toEqual([]);
  });
});

describe("前端诊断", () => {
  it("参数个数", () => {
    expect(messages("X:MA(C);")).toEqual(["MA 需要 2 个参数，当前 1 个"]);
  });
  it("DYNAINFO 与 FINANCE 编号", () => {
    expect(messages("X:DYNAINFO(9);")).toEqual(["DYNAINFO 的编号只能是 3、4、5、6、7、8、10、14、15、54、55"]);
    expect(messages("X:DYNAINFO(26);")).toEqual(["DYNAINFO 的编号只能是 3、4、5、6、7、8、10、14、15、54、55"]);
    expect(messages("X:DYNAINFO(54)+DYNAINFO(55)+DYNAINFO(15);")).toEqual([]);
    expect(messages("X:DYNAINFO(6);")).toEqual([]);
    expect(messages("X:FINANCE(1);")).toEqual(["FINANCE 的编号只能是 42"]);
    expect(messages("X:FINANCE(42);")).toEqual([]);
  });
  it("括号配对", () => {
    expect(messages("X:(C;")).toEqual(["括号未闭合"]);
    expect(messages("X:C);")).toEqual(["多余的右括号"]);
  });
  it("保留名、重复声明与先引用后声明", () => {
    expect(messages("MA:C; X:C; X:O;")).toEqual(["「MA」与函数、字段或关键字重名", "「X」重复声明"]);
    expect(messages("X:Y; Y:=C;")).toEqual(["「Y」在声明之前被引用"]);
  });
  it("未命名表达式的位置", () => {
    expect(messages("C>O; X:C;")).toEqual(["未命名的表达式只能写在公式末尾"]);
    expect(messages("X:C; C>O")).toEqual([]);
  });
  it("不支持的函数", () => {
    expect(messages("X:FOO(C);")).toEqual(["不支持的函数「FOO」"]);
    expect(messages("X:LAST_VALUE(C);")).toEqual(["不支持的函数「LAST_VALUE」"]);
    expect(messages("X:DYNAINFO(7)>CONST(MA(C,20));")).toEqual([]);
  });
});

describe("公式补全", () => {
  it("前缀优先、包含其次，函数插入括号并停在括号内", () => {
    const text = "X:=ma";
    const analysis = analyzeFormula(text);
    const context = completionContext(analysis, text, 5)!;
    expect(context.from).toBe(3);
    const items = completionsFor(analysis, context);
    expect(items.map((i) => i.label)).toEqual(["MA", "MAX", "EMA", "SMA"]);
    expect(items[0]).toMatchObject({ insert: "MA()", caretOffset: -1 });
  });
  it("包含此前声明的名称与参数", () => {
    expect(labels("均线:MA(C,N);\nX:=均")).toEqual(["均线"]);
    expect(labels("X:=MA(C,PERIOD);\nY:=PER")).toEqual(["PERIOD"]);
  });
  it("支持按中文业务提示词检索并插入通达信基础字段与编号表达式", () => {
    expect(labels("X:=上市")).toEqual(["FINANCE(42)"]);
    expect(labels("X:=涨停")).toEqual(["DYNAINFO(54)"]);
    expect(labels("X:=跌停")).toEqual(["DYNAINFO(55)"]);
    expect(labels("X:=最新")).toEqual(["DYNAINFO(7)"]);
    expect(labels("X:=流通股")).toEqual(["CAPITAL"]);
    expect(labels("X:=总股本")).toEqual(["TOTALCAPITAL"]);
    expect(labels("X:=竞价")).toEqual(["竞价最终价", "DYNAINFO(15)"]);
    expect(labels("X:=收盘")).toEqual(["收盘封板", "收盘封单额", "C", "DYNAINFO(3)"]);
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
    expect(signatureAt(analyzeFormula(a), a.length)).toMatchObject({ spec: { name: "REF" }, argument: 1 });
    const b = "X:MA(C,REF(O,1),";
    expect(signatureAt(analyzeFormula(b), b.length)).toMatchObject({ spec: { name: "MA" }, argument: 2 });
  });
  it("行列与偏移互换", () => {
    const text = "A:C;\nB:O;";
    expect(offsetAt(text, 2, 3)).toBe(7);
    expect(lineColumnAt(text, 7)).toEqual({ line: 2, column: 3 });
    expect(offsetAt(text, 9, 1)).toBe(text.length);
  });
});

describe("推导公式 K 线输入需求", () => {
  it("不依赖 K 线的即时、资料、持仓与仅筛选公式返回 none", () => {
    expect(formulaInputRequirement("现价:DYNAINFO(7);\n流通市值:DYNAINFO(7)*CAPITAL*100/100000000;")).toEqual({
      mode: "none",
      usesHistory: false,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement("NOT(NAMELIKE('ST') OR CODELIKE('688') OR INBLOCK('HY.云服务'));")).toEqual({
      mode: "none",
      usesHistory: false,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement("回撤率:(1-DYNAINFO(7)/买入以来最高价)*100;")).toEqual({
      mode: "none",
      usesHistory: false,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement("均线:=MA(C,5);\n现价:DYNAINFO(7);", ["现价"])).toEqual({
      mode: "none",
      usesHistory: false,
      usesDragonBoard: false,
    });
  });

  it("多输出混合公式按所选输出动态判定是否需要 K 线", () => {
    const turnover =
      "实时换手:DYNAINFO(8)/CAPITAL*100;\n末根换手:V/CAPITAL*100;\n前期均值:REF(MA(V,N),1)/CAPITAL*100;";
    expect(formulaInputRequirement(turnover, ["实时换手"])).toEqual({
      mode: "none",
      usesHistory: false,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement(turnover, ["末根换手"])).toEqual({
      mode: "kline",
      usesHistory: true,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement(turnover, ["实时换手", "前期均值"])).toEqual({
      mode: "kline",
      usesHistory: true,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement(turnover)).toEqual({
      mode: "kline",
      usesHistory: true,
      usesDragonBoard: false,
    });
  });

  it("沿输出和中间变量链传递 K 线与事件依赖", () => {
    const belowMa =
      "均线:CONST(MA(C,N));\n偏离:(DYNAINFO(7)/均线-1)*100;\n低于:DYNAINFO(7)<均线*(1-BUFFER/100);";
    expect(formulaInputRequirement(belowMa, ["偏离"])).toEqual({
      mode: "kline",
      usesHistory: true,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement("上榜次数:COUNT(上榜,DAYS);", ["上榜次数"])).toEqual({
      mode: "closed_day",
      usesHistory: false,
      usesDragonBoard: true,
    });
    expect(formulaInputRequirement("封成比:收盘封单额/AMOUNT;", ["封成比"])).toEqual({
      mode: "closed_day",
      usesHistory: true,
      usesDragonBoard: false,
    });
    expect(
      formulaInputRequirement("涨停次数:COUNT(收盘封板,DAYS);\n连板数:BARSLASTCOUNT(收盘封板);", ["连板数"]),
    ).toEqual({
      mode: "closed_day",
      usesHistory: false,
      usesDragonBoard: false,
    });
  });

  it("纯序列窗口函数返回 kline，语法未完成或异常时保守回退为 kline", () => {
    expect(formulaInputRequirement("值:MA(1,5);")).toEqual({
      mode: "kline",
      usesHistory: false,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement("均线:")).toEqual({
      mode: "kline",
      usesHistory: true,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement("值:FOO(1);")).toEqual({
      mode: "kline",
      usesHistory: true,
      usesDragonBoard: false,
    });
    expect(formulaInputRequirement("现价:DYNAINFO(7);", ["不存在的输出"])).toEqual({
      mode: "kline",
      usesHistory: true,
      usesDragonBoard: false,
    });
  });
});

describe("内联表达式模式与上下文动态字段", () => {
  const externalFields = [
    { name: "五日均线", label: "五日均线", summary: "计算 · 命名计算字段" },
    { name: "买入均价", label: "买入均价", summary: "股票池 · 入池价" },
  ];

  it("将上下文外部字段着色为 field 且无诊断，未知标识符报错而不视为公式参数", () => {
    const ok = analyzeFormula("DYNAINFO(7) / 五日均线 - 1", { mode: "expression", externalFields });
    expect(ok.diagnostics).toEqual([]);
    expect(ok.parameters).toEqual([]);
    expect(
      ok.tokens.filter((t) => t.text === "五日均线").map((t) => t.kind),
    ).toEqual(["field"]);

    const bad = analyzeFormula("DYNAINFO(7) / 未知字段", { mode: "expression", externalFields });
    expect(bad.parameters).toEqual([]);
    expect(bad.diagnostics.map((d) => d.message)).toEqual(["未识别的字段或变量「未知字段」"]);
  });

  it("提示内联表达式无需使用 名称: 输出声明，但允许中间变量", () => {
    const withOutput = analyzeFormula("结果:DYNAINFO(7)/五日均线", { mode: "expression", externalFields });
    expect(withOutput.diagnostics.map((d) => d.message)).toContain("内联表达式无需使用「结果:」声明输出");

    const withVar = analyzeFormula("基准:=五日均线;\nDYNAINFO(7)/基准-1", { mode: "expression", externalFields });
    expect(withVar.diagnostics).toEqual([]);
  });

  it("补全候选包含上下文外部字段与通达信函数", () => {
    const text = "DYNAINFO(7) / 五";
    const opts = { mode: "expression" as const, externalFields };
    const analysis = analyzeFormula(text, opts);
    const ctx = completionContext(analysis, text, text.length)!;
    const items = completionsFor(analysis, ctx, false, 60, opts);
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
