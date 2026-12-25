// @vitest-environment node
import { describe, expect, it } from "vitest";

import { tokenizeFormula } from "./formula-language";
import {
  constantOperand,
  defaultComputedField,
  defaultConfig,
  expressionOperand,
  isEtfCode,
  isEtfSecurity,
  isMarketReferenceCode,
  marketForCode,
  nodePorts,
} from "./graph";
import {
  formatValueWithUnit,
  fromUnitDisplayValue,
  getReferenceIndices,
  toUnitDisplayValue,
} from "./labels";
import { nodeSummary } from "./node-summary";
import { operandText } from "./route-rules";

describe("Ticket #270 命名计算与统一值来源纯逻辑", () => {
  it("支持百分比比例换算与单位格式化（20% <-> 0.2）", () => {
    expect(toUnitDisplayValue(0.2, "percent")).toBe(20);
    expect(fromUnitDisplayValue(20, "percent")).toBe(0.2);
    expect(formatValueWithUnit(0.2, "percent")).toBe("20%");
    expect(formatValueWithUnit(100, "yuan")).toBe("100 元");
    expect(operandText(constantOperand(0.05, "percent"))).toBe("5%");
  });

  it("通达信子集支持百分号字面量、COALESCE、通达信行情字段与末尾未命名信号", () => {
    const a1 = tokenizeFormula("MA5:MA(C,5); DYNAINFO(14)>=5% AND C>MA5");
    expect(a1.outputs).toEqual(["MA5"]);
    expect(a1.bareExpression).toBe(true);

    const a2 = tokenizeFormula("安全值:COALESCE(当日主力净流入, DYNAINFO(10), 0);");
    expect(a2.outputs).toEqual(["安全值"]);
  });

  it("ComputeNode 默认配置、端口与画布摘要正确", () => {
    const cfg = defaultConfig("compute");
    expect(cfg.kind).toBe("compute");
    expect(nodePorts(cfg).map((p) => `${p.direction}:${p.port_id}`)).toEqual(["in:in", "out:out"]);

    const summary = nodeSummary(
      {
        kind: "compute",
        fields: [
          { ...defaultComputedField("五日均线"), value: expressionOperand("MA(C,5)") },
          { ...defaultComputedField("超额涨幅"), unit: "percent", value: expressionOperand("DYNAINFO(14)") },
        ],
      },
      { strategies: [], units: [] },
    );
    expect(summary).toBe("计算 2 项：五日均线、超额涨幅");
  });

  it("支持场内 ETF 与指数参考证券校验且规则目录由后端 field-catalog 下发", () => {
    expect(marketForCode("510300")).toBe("SH");
    expect(marketForCode("588000")).toBe("SH");
    expect(marketForCode("551000")).toBe("SH");
    expect(marketForCode("158001")).toBe("SZ");
    expect(marketForCode("159915")).toBe("SZ");
    expect(marketForCode("510301")).toBeUndefined();
    expect(marketForCode("588002")).toBeUndefined();
    expect(marketForCode("508000")).toBeUndefined();
    expect(marketForCode("160105")).toBeUndefined();
    expect(marketForCode("430047")).toBeUndefined();

    expect(isEtfCode("510300")).toBe(true);
    expect(isEtfCode("159915")).toBe(true);
    expect(isEtfCode("510301")).toBe(false);
    expect(isEtfCode("600519")).toBe(false);
    expect(isEtfSecurity({ market: "SH", code: "510300" })).toBe(true);
    expect(isEtfSecurity({ market: "SZ", code: "510300" })).toBe(false);
    expect(isEtfSecurity({ market: "SZ", code: "158001" })).toBe(true);
    expect(isEtfSecurity({ market: "SH", code: "600519" })).toBe(false);

    expect(isMarketReferenceCode("SH", "000300")).toBe(true);
    expect(isMarketReferenceCode("SZ", "399006")).toBe(true);
    expect(isMarketReferenceCode("SH", "510300")).toBe(true);
    expect(isMarketReferenceCode("SZ", "159915")).toBe(true);
    expect(isMarketReferenceCode("SH", "510301")).toBe(false);
    expect(isMarketReferenceCode("SH", "508000")).toBe(false);
    const indices = getReferenceIndices();
    for (const idx of indices) {
      expect(isMarketReferenceCode(idx.market, idx.code)).toBe(true);
    }
    const indexKeys = indices.map((idx) => `${idx.market}.${idx.code}`);
    expect(indexKeys).toContain("SH.000852");
    expect(indexKeys).toContain("SH.000905");
    expect(indexKeys).toContain("SH.000688");
    expect(indexKeys).toContain("SZ.399303");
  });
});
