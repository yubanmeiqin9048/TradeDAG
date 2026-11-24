import { completions, tokenize } from "./formula-language";

const kinds = (text: string, params: string[] = []) =>
  tokenize(text, params)
    .filter((t) => t.text.trim())
    .map((t) => `${t.text}:${t.kind}`);

describe("公式着色", () => {
  it("区分声明、函数、字段、参数、数值与注释", () => {
    expect(kinds("均线:MA(C,N); {说明} X:=1.5", ["N"])).toEqual([
      "均线:declare", "::plain", "MA:function", "(:plain", "C:field", ",:plain", "N:parameter", "):plain", ";:plain",
      "{说明}:comment", "X:declare", ":=:plain", "1.5:number",
    ]);
  });

  it("未闭合注释与文本延伸到末尾", () => {
    expect(kinds("A:1 {没完 MA(")).toEqual(["A:declare", "::plain", "1:number", "{没完 MA(:comment"]);
    expect(kinds("NAMELIKE('ST")).toEqual(["NAMELIKE:function", "(:plain", "'ST:string"]);
  });

  it("识别累计、计数、区间及持续上穿函数", () => {
    const functions = tokenize("SUM(C,BARSCOUNT(C))+BETWEEN(C,1,2)+LONGCROSS(C,O,3)+DYNAINFO(6)")
      .filter((token) => token.kind === "function")
      .map((token) => token.text);
    expect(functions).toEqual(["SUM", "BARSCOUNT", "BETWEEN", "LONGCROSS", "DYNAINFO"]);
  });
});

describe("公式补全", () => {
  const labels = (text: string, params: string[] = [], all = false) => completions(text, text.length, params, all)?.items.map((i) => i.label);

  it("按前缀大小写无关匹配，函数带签名并插入左括号", () => {
    const hit = completions("X:=ma", 5, []);
    expect(hit?.from).toBe(3);
    expect(hit?.items.map((i) => i.label)).toEqual(["MA(X,N)", "MAX(A,B)"]);
    expect(hit?.items[0]?.insert).toBe("MA(");
  });

  it("包含此前声明的变量与参数", () => {
    expect(labels("均线:MA(C,N);\nX:=均", ["N"])).toEqual(["均线"]);
    expect(labels("X:=N", ["N"])).toEqual(["N", "NAMELIKE('ST')", "NAMEINCLUDE('退')", "NOT"]);
  });

  it("注释、文本内及空前缀不弹出", () => {
    expect(labels("{MA")).toBeUndefined();
    expect(labels("NAMELIKE('MA")).toBeUndefined();
    expect(labels("X:=")).toBeUndefined();
    expect(labels("X:=", [], true)?.length).toBeGreaterThan(20);
  });

  it("新函数带签名并说明区间、累计和最低价语义", () => {
    expect(labels("bars")).toEqual(["BARSCOUNT(X)"]);
    expect(labels("bet")).toEqual(["BETWEEN(A,B,C)"]);
    expect(labels("long")).toEqual(["LONGCROSS(A,B,N)"]);
    expect(completions("sum", 3, [])?.items[0]?.detail).toContain("N=0");
    expect(completions("dyn", 3, [])?.items[0]?.detail).toContain("6 为当日最低价");
  });
});
