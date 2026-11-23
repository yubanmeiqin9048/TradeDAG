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
