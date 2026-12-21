// @vitest-environment node
import { describe, expect, it } from "vitest";

import { analyzeFormula } from "./formula-language";
import {
  collectAvailableFieldsLocal,
  constantOperand,
  defaultComputedField,
  defaultConfig,
  expressionOperand,
  fieldRefOperand,
  isMarketReferenceCode,
  nodePorts,
  validate,
  type DraftNode,
  type Edge,
  type Graph,
} from "./graph";
import {
  formatValueWithUnit,
  fromUnitDisplayValue,
  REFERENCE_INDICES,
  toUnitDisplayValue,
} from "./labels";
import { nodeSummary } from "./node-summary";
import { operandText } from "./route-rules";

const mkNode = (node_id: string, config: DraftNode["config"], name = ""): DraftNode => ({
  node_id,
  name,
  x: 0,
  y: 0,
  enabled: true,
  config,
});

const mkEdge = (source: string, target: string, sourcePort = "out", targetPort = "in"): Edge => ({
  edge_id: `${source}-${target}-${sourcePort}-${targetPort}`,
  source_node_id: source,
  source_port_id: sourcePort,
  target_node_id: target,
  target_port_id: targetPort,
  kind: "data",
});

describe("Ticket #270 命名计算与统一值来源纯逻辑", () => {
  it("支持百分比比例换算与单位格式化（20% <-> 0.2）", () => {
    expect(toUnitDisplayValue(0.2, "percent")).toBe(20);
    expect(fromUnitDisplayValue(20, "percent")).toBe(0.2);
    expect(formatValueWithUnit(0.2, "percent")).toBe("20%");
    expect(formatValueWithUnit(100, "yuan")).toBe("100 元");
    expect(operandText(constantOperand(0.05, "percent"))).toBe("5%");
  });

  it("通达信子集支持百分号字面量、COALESCE、通达信行情字段与末尾未命名信号", () => {
    const a1 = analyzeFormula("MA5:MA(C,5); DYNAINFO(14)>=5% AND C>MA5");
    expect(a1.diagnostics).toEqual([]);
    expect(a1.outputs).toEqual(["MA5"]);
    expect(a1.bareExpression).toBe(true);

    const a2 = analyzeFormula("安全值:COALESCE(当日主力净流入, DYNAINFO(10), 0);");
    expect(a2.diagnostics).toEqual([]);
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

  it("可用字段收集：同源去重不显来源，异源同名冲突时才标明来源节点，同节点按顺序可见", () => {
    const src = mkNode("src", { kind: "source", plugin_id: "p", strategy_id: "s" });
    const c1 = mkNode(
      "c1",
      {
        kind: "compute",
        fields: [
          { ...defaultComputedField("强度"), value: expressionOperand("DYNAINFO(14)") },
          { ...defaultComputedField("二阶"), value: expressionOperand("强度 * 2") },
        ],
      },
      "早盘计算",
    );
    const c2 = mkNode(
      "c2",
      {
        kind: "compute",
        fields: [{ ...defaultComputedField("强度"), value: expressionOperand("C / O - 1") }],
      },
      "尾盘计算",
    );
    const merge = mkNode("u", { kind: "set", operation: "union" });
    const rt = mkNode("rt", defaultConfig("route", "exclusive"));

    // 同源菱形汇聚：c1 -> rA & rB -> merge -> rt，仅一个 c1 的「强度」，不标来源
    const sameSourceGraph: Graph = {
      nodes: [src, c1, mkNode("t1", { kind: "take", count: 5 }), mkNode("t2", { kind: "take", count: 3 }), merge, rt],
      edges: [
        mkEdge("src", "c1"),
        mkEdge("c1", "t1"),
        mkEdge("c1", "t2"),
        mkEdge("t1", "u"),
        mkEdge("t2", "u"),
        mkEdge("u", "rt"),
      ],
    };
    const sameFields = collectAvailableFieldsLocal(sameSourceGraph, "rt");
    const strengthSame = sameFields.filter((f) => f.namespace === "computed" && f.field === "强度");
    expect(strengthSame).toHaveLength(1);
    expect(strengthSame[0]!.disambiguate_source).toBe(false);
    expect(strengthSame[0]!.display_label).toBe("强度");

    // 同节点顺序可见性：编辑 c1 第 0 项看不到「强度」，编辑第 1 项能看到「强度」但看不到「二阶」
    const at0 = collectAvailableFieldsLocal(sameSourceGraph, "c1", 0);
    expect(at0.some((f) => f.namespace === "computed" && f.field === "强度")).toBe(false);
    const at1 = collectAvailableFieldsLocal(sameSourceGraph, "c1", 1);
    expect(at1.some((f) => f.namespace === "computed" && f.field === "强度")).toBe(true);
    expect(at1.some((f) => f.namespace === "computed" && f.field === "二阶")).toBe(false);

    // 异源同名冲突：c1 和 c2 都产出「强度」汇聚到 u -> rt
    const collideGraph: Graph = {
      nodes: [src, c1, c2, merge, rt],
      edges: [mkEdge("src", "c1"), mkEdge("src", "c2"), mkEdge("c1", "u"), mkEdge("c2", "u"), mkEdge("u", "rt")],
    };
    const collideFields = collectAvailableFieldsLocal(collideGraph, "rt");
    const strengthCollide = collideFields.filter((f) => f.namespace === "computed" && f.field === "强度");
    expect(strengthCollide).toHaveLength(2);
    expect(strengthCollide.every((f) => f.disambiguate_source)).toBe(true);
    expect(strengthCollide.map((f) => f.display_label)).toEqual(["强度（早盘计算）", "强度（尾盘计算）"]);
  });

  it("支持指数参考证券校验并拦截异源同名未消歧引用", () => {
    expect(isMarketReferenceCode("SH", "000300")).toBe(true);
    expect(isMarketReferenceCode("SZ", "399006")).toBe(true);
    expect(isMarketReferenceCode("SH", "510300")).toBe(false);
    for (const idx of REFERENCE_INDICES) {
      expect(isMarketReferenceCode(idx.market, idx.code)).toBe(true);
    }
    const indexKeys = REFERENCE_INDICES.map((idx) => `${idx.market}.${idx.code}`);
    expect(indexKeys).toContain("SH.000852");
    expect(indexKeys).toContain("SH.000905");
    expect(indexKeys).toContain("SH.000688");
    expect(indexKeys).toContain("SZ.399303");

    const g: Graph = {
      nodes: [
        mkNode("src", { kind: "source", plugin_id: "p", strategy_id: "s" }),
        mkNode("c1", { kind: "compute", fields: [{ ...defaultComputedField("基准"), value: fieldRefOperand("market", "change_pct", { security: { market: "SH", code: "000300" } }) }] }, "A"),
        mkNode("c2", { kind: "compute", fields: [{ ...defaultComputedField("基准"), value: expressionOperand("DYNAINFO(14)") }] }, "B"),
        mkNode("u", { kind: "set", operation: "union" }),
        mkNode("c3", { kind: "compute", fields: [{ ...defaultComputedField("差值"), value: fieldRefOperand("computed", "基准") }] }),
      ],
      edges: [mkEdge("src", "c1"), mkEdge("src", "c2"), mkEdge("c1", "u"), mkEdge("c2", "u"), mkEdge("u", "c3")],
    };
    const issues = validate(g);
    expect(issues.some((i) => i.node_id === "c3" && i.message.includes("多个同名计算字段"))).toBe(true);
  });
});
