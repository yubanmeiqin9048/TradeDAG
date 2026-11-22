import { describe, expect, it } from "vitest";
import {
  formatParameters,
  formatTrialValue,
  newFormulaDraft,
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
