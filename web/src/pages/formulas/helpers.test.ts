import { describe, expect, it } from "vitest";
import type { FormulaOutput, FormulaParameter } from "../../api/types";
import {
  formatParameters,
  formatTrialValue,
  newFormulaDraft,
  syncOutputs,
  syncParameters,
  trialSubject,
} from "./helpers";

describe("formula helpers", () => {
  it("新公式带可运行的最小模板", () => {
    const formula = newFormulaDraft();
    expect(formula.formula_id).toMatch(/^f_[a-z0-9]+$/);
    expect(formula.parameters.map((item) => item.name)).toEqual(["FAST", "SLOW"]);
    expect(formula.outputs.map((item) => item.name)).toEqual(["快线", "慢线", "金叉"]);
    expect(formula.archived).toBe(false);
  });

  it("参数表跟随文本增删并恢复曾用设置", () => {
    const fast: FormulaParameter = { name: "FAST", kind: "number", default: 3, minimum: 2, maximum: 9 };
    const remembered = new Map<string, FormulaParameter>();
    const added = syncParameters("A:MA(C,FAST)+MA(C,SLOW);", [fast], remembered);
    expect(added).toEqual([
      fast,
      { name: "SLOW", kind: "integer", default: 1, minimum: 1, maximum: 10000 },
    ]);
    const removed = syncParameters("A:MA(C,SL);", added, remembered);
    expect(removed.map((item) => item.name)).toEqual(["SL"]);
    expect(syncParameters("A:MA(C,fast);", removed, remembered)).toEqual([fast]);
  });

  it("输出表跟随 名称: 声明，单表达式沿用唯一输出", () => {
    const remembered = new Map<string, FormulaOutput>();
    const signal: FormulaOutput = { name: "金叉", kind: "signal" };
    expect(syncOutputs("DIF:C-O;X:=DIF;金叉:CROSS(DIF,0);", [signal], remembered)).toEqual([
      { name: "DIF", kind: "number" },
      signal,
    ]);
    expect(syncOutputs("C>O", [signal], remembered)).toEqual([signal]);
    expect(syncOutputs("", [signal, { name: "DIF", kind: "number" }], remembered)).toEqual([]);
  });

  it("参数和数值展示保留业务口径", () => {
    expect(formatParameters({ FAST: 5, SLOW: 20 })).toBe("FAST=5 · SLOW=20");
    expect(formatParameters({})).toBe("无");
    expect(formatTrialValue(1.23456789)).toBe("1.234568");
    expect(formatTrialValue(1)).toBe("1");
  });

  it("持仓上下文带单元身份", () => {
    expect(trialSubject("security", "SZ", "000001", "u1")).toEqual({
      market: "SZ",
      code: "000001",
    });
    expect(trialSubject("position", "SH", "600000", "u1")).toEqual({
      unit_id: "u1",
      security: { market: "SH", code: "600000" },
    });
  });
});
