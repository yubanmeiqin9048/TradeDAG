import { describe, expect, it } from "vitest";
import {
  analyzeFormula,
  completionContext,
  completionsFor,
  lineColumnAt,
  offsetAt,
  referencedParameters,
  signatureAt,
} from "./formulaLanguage";

const kinds = (text: string, parameters: string[] = []) =>
  analyzeFormula(text, parameters)
    .tokens.filter((token) => token.kind !== "space")
    .map((token) => [token.text, token.kind]);

describe("formula language", () => {
  it("通达信股本和名称字符串不被误识别成参数", () => {
    const text = "允许:NOT(NAMELIKE('ST') OR NAMEINCLUDE('退')) AND CODELIKE('00');换手:V/CAPITAL*100;波动:STD(C,N);";
    expect(referencedParameters(text)).toEqual(["N"]);
    expect(kinds(text, ["N"])).toContainEqual(["'ST'", "string"]);
    expect(kinds(text, ["N"])).toContainEqual(["CAPITAL", "field"]);
    expect(kinds(text, ["N"])).toContainEqual(["STD", "function"]);
  });
  it("按服务端解析顺序分类记号", () => {
    expect(kinds("快线:MA(C,N);{注释}\nX:=快线>1 AND NOT 未知;", ["n"])).toEqual([
      ["快线", "output"],
      [":", "punctuation"],
      ["MA", "function"],
      ["(", "punctuation"],
      ["C", "field"],
      [",", "punctuation"],
      ["N", "parameter"],
      [")", "punctuation"],
      [";", "punctuation"],
      ["{注释}", "comment"],
      ["X", "variable"],
      [":=", "punctuation"],
      ["快线", "output"],
      [">", "operator"],
      ["1", "number"],
      ["AND", "keyword"],
      ["NOT", "keyword"],
      ["未知", "unknown"],
      [";", "punctuation"],
    ]);
  });

  it("从文本推导参数：排除字段、关键字、函数和任意位置的声明", () => {
    expect(
      referencedParameters(
        "DIF:EMA(C,SHORT)-EMA(C,LONG);DEA:EMA(DIF,signal);MACD:2*(DIF-DEA)+X AND NOT FOO(Y);X:=short;{N}",
      ),
    ).toEqual(["SHORT", "LONG", "signal", "Y"]);
    expect(referencedParameters("A:MA(C,5);")).toEqual([]);
  });

  it("DYNAINFO 按函数高亮，参数推导只保留编码参数", () => {
    expect(kinds("X:dynainfo(N);", ["N"])).toEqual([
      ["X", "output"],
      [":", "punctuation"],
      ["dynainfo", "function"],
      ["(", "punctuation"],
      ["N", "parameter"],
      [")", "punctuation"],
      [";", "punctuation"],
    ]);
    expect(referencedParameters("X:DYNAINFO(3)+DYNAINFO(4)+dynainfo(7)+DYNAINFO(14);")).toEqual([]);
    expect(referencedParameters("X:DYNAINFO(N)+dynainfo(n);")).toEqual(["N"]);
    expect(referencedParameters("X:DYNAINFO")).toEqual([]);
  });

  it.each(["当前最新价", "当日实际开盘价", "有效昨收", "当日涨跌幅"])("%s 不再作为内置字段", (name) => {
    const text = `X:${name};`;
    expect(kinds(text)).toContainEqual([name, "unknown"]);
    expect(referencedParameters(text)).toEqual([name]);
    expect(completionsFor(analyzeFormula(text), [], { from: 0, prefix: name.slice(0, 2) }).map((item) => item.label)).not.toContain(name);
  });

  it.each(["持仓成本价", "持仓收益率", "持有交易日数"])("%s 保留字段高亮和持仓补全", (name) => {
    const text = `X:${name};`;
    expect(kinds(text)).toContainEqual([name, "field"]);
    expect(referencedParameters(text)).toEqual([]);
    expect(completionsFor(analyzeFormula(text), [], { from: 0, prefix: name.slice(0, 2) })).toContainEqual({
      label: name,
      kind: "field",
      detail: expect.stringMatching(/^持仓 · /),
      insert: name,
      caretOffset: 0,
    });
  });

  it("声明前的引用和不支持的函数按未知处理", () => {
    expect(kinds("A:B+FOO(C);B:=C;")).toEqual([
      ["A", "output"],
      [":", "punctuation"],
      ["B", "unknown"],
      ["+", "operator"],
      ["FOO", "unknown"],
      ["(", "punctuation"],
      ["C", "field"],
      [")", "punctuation"],
      [";", "punctuation"],
      ["B", "variable"],
      [":=", "punctuation"],
      ["C", "field"],
      [";", "punctuation"],
    ]);
  });

  it("补全优先给出前文声明，函数补全带括号", () => {
    const text = "快线:MA(C,5);\n慢线:快";
    const analysis = analyzeFormula(text);
    const context = completionContext(text, text.length);
    expect(context).toEqual({ from: text.length - 1, prefix: "快" });
    expect(completionsFor(analysis, [], context!)[0]).toMatchObject({ label: "快线", kind: "output" });

    const [first] = completionsFor(analysis, [], { from: 0, prefix: "ma" });
    expect(first).toMatchObject({ label: "MA", insert: "MA()", caretOffset: -1 });
    expect(completionsFor(analysis, ["FAST"], { from: 0, prefix: "fa" }).map((item) => item.label)).toEqual([
      "FAST",
    ]);
  });

  it("注释内和数字开头不补全", () => {
    expect(completionContext("{MA", 3)).toBeNull();
    expect(completionContext("1E", 2)).toBeNull();
  });

  it("DYNAINFO 补全和签名说明支持的编码与涨幅单位", () => {
    const text = "X:dyn";
    const completions = completionsFor(analyzeFormula(text), [], completionContext(text, text.length)!);
    expect(completions).toEqual([
      {
        label: "DYNAINFO",
        kind: "function",
        detail: expect.stringContaining("DYNAINFO(N) · "),
        insert: "DYNAINFO()",
        caretOffset: -1,
      },
    ]);

    const call = "X:MAX(C,dynainfo(";
    const signature = signatureAt(analyzeFormula(call), call.length);
    expect(signature).toMatchObject({ spec: { name: "DYNAINFO", params: ["N"] }, argument: 0 });
    for (const detail of ["3 昨收", "4 当日开盘", "5 最高价", "7 现价", "8 总量（手）", "10 总金额（元）", "14 涨幅比例", "0.05 表示 5%", "26 涨停价"]) {
      expect(completions[0]?.detail).toContain(detail);
      expect(signature?.spec.summary).toContain(detail);
    }
  });

  it("签名提示取最内层函数和当前参数序号", () => {
    const sma = "X:SMA(C,5,";
    expect(signatureAt(analyzeFormula(sma), sma.length)).toMatchObject({ spec: { name: "SMA" }, argument: 2 });
    const nested = "X:MA(REF(C,1),";
    expect(signatureAt(analyzeFormula(nested), nested.length)).toMatchObject({ spec: { name: "MA" }, argument: 1 });
    expect(signatureAt(analyzeFormula("X:MA(C,5)"), 9)).toBeNull();
  });

  it("一基行列与偏移互换并收敛越界位置", () => {
    expect(offsetAt("ab\ncd", 2, 2)).toBe(4);
    expect(lineColumnAt("ab\ncd", 4)).toEqual({ line: 2, column: 2 });
    expect(offsetAt("ab\ncd", 1, 10)).toBe(2);
    expect(offsetAt("ab\ncd", 5, 1)).toBe(5);
  });
});
