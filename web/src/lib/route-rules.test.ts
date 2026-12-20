// @vitest-environment node
import type { Definition } from "@/api/resources";
import {
  blankGraph,
  constantOperand,
  defaultConfig,
  emptyUse,
  formulaOperand,
  ROUTE_OTHER_PORT_ID,
  validate,
  type Edge,
  type Graph,
  type NodeConfig,
} from "./graph";
import {
  addRouteRule,
  conditionSummary,
  connectedRuleImpact,
  diagnoseRouteRules,
  duplicateRouteRule,
  isRouteOtherHidden,
  removeRouteRule,
  renameRouteRule,
  reorderRouteRules,
  ruleSummary,
  syncRuleAutoName,
  visibleOutputPorts,
} from "./route-rules";

const FORMULAS: Definition[] = [
  {
    formula_id: "ret",
    name: "持仓收益率",
    text: "收益率:1;",
    parameters: [{ name: "N", kind: "integer", default: 10, minimum: 1, maximum: 100 }],
    outputs: [{ name: "收益率", kind: "number" }],
    archived: false,
  },
];

type RouteConfig = Extract<NodeConfig, { kind: "route" }>;

function tierConfig(): RouteConfig {
  return {
    kind: "route",
    match_mode: "exclusive",
    show_other: true,
    show_incomputable: false, unit_ids: [],
    rules: [
      {
        port_id: "tier-20",
        name: "持仓收益率(10) · 收益率 ≥ 20",
        custom_name: false, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "formula",
              use: { ...emptyUse(), formula_id: "ret", outputs: ["收益率"], parameters: { N: 10 } },
              comparisons: { 收益率: { operator: "ge", threshold: constantOperand(20), upper: null } },
              combine: "all",
            },
          ],
        },
      },
      {
        port_id: "tier-10",
        name: "次级档",
        custom_name: true, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "formula",
              use: { ...emptyUse(), formula_id: "ret", outputs: ["收益率"], parameters: { N: 10 } },
              comparisons: { 收益率: { operator: "ge", threshold: constantOperand(10), upper: null } },
              combine: "all",
            },
          ],
        },
      },
    ],
  };
}

describe("route-rules 多路互斥规则编排与安全操作", () => {
  it("自动根据条件生成规则名且保证同节点唯一，自定义名称不被条件修改覆盖", () => {
    const cfg = tierConfig();
    expect(ruleSummary(cfg.rules[0]!, FORMULAS)).toBe("持仓收益率(10) · 收益率 ≥ 20");

    const edited0 = {
      ...cfg.rules[0]!,
      condition: {
        kind: "group" as const,
        combine: "all" as const,
        items: [
          {
            kind: "formula" as const,
            use: { ...emptyUse(), formula_id: "ret", outputs: ["收益率"], parameters: { N: 10 } },
            comparisons: { 收益率: { operator: "ge" as const, threshold: constantOperand(30), upper: null } },
            combine: "all" as const,
          },
        ],
      },
    };
    const synced0 = syncRuleAutoName([edited0, cfg.rules[1]!], 0, FORMULAS);
    expect(synced0[0]!.name).toBe("持仓收益率(10) · 收益率 ≥ 30");

    const sameAsCustom = syncRuleAutoName(
      [
        edited0,
        { ...cfg.rules[1]!, name: "持仓收益率(10) · 收益率 ≥ 30", custom_name: true, pass_mode: "every_match" as const },
      ],
      0,
      FORMULAS,
    );
    expect(sameAsCustom[0]!.name).toBe("持仓收益率(10) · 收益率 ≥ 30 (2)");

    const edited1 = {
      ...cfg.rules[1]!,
      condition: {
        kind: "group" as const,
        combine: "all" as const,
        items: [
          {
            kind: "formula" as const,
            use: { ...emptyUse(), formula_id: "ret", outputs: ["收益率"], parameters: { N: 20 } },
            comparisons: { 收益率: { operator: "ge" as const, threshold: constantOperand(5), upper: null } },
            combine: "all" as const,
          },
        ],
      },
    };
    const synced1 = syncRuleAutoName([cfg.rules[0]!, edited1], 1, FORMULAS);
    expect(synced1[1]!.name).toBe("次级档");
  });

  it("自定义改名校验非空、禁止与固定出口或同节点其他规则重名", () => {
    const cfg = tierConfig();
    expect(renameRouteRule(cfg, "tier-20", "   ")).toMatchObject({ ok: false });
    expect(renameRouteRule(cfg, "tier-20", "其他")).toMatchObject({ ok: false });
    expect(renameRouteRule(cfg, "tier-20", "次级档")).toMatchObject({ ok: false });

    const ok = renameRouteRule(cfg, "tier-20", "核心止盈");
    expect(ok.ok).toBe(true);
    if (ok.ok) {
      expect(ok.config.rules[0]!.name).toBe("核心止盈");
      expect(ok.config.rules[0]!.custom_name).toBe(true);
    }
  });

  it("复制规则将完整条件与参数深拷贝到紧随下一行，分配独立 port_id 且唯一命名", () => {
    const cfg = tierConfig();
    const { config: next, portId } = duplicateRouteRule(cfg, 0);
    expect(next.rules).toHaveLength(3);
    expect(next.rules[1]!.port_id).toBe(portId);
    expect(portId).not.toBe("tier-20");
    expect(portId).not.toBe("tier-10");
    expect(next.rules[1]!.name).not.toBe(next.rules[0]!.name);
    expect(next.rules[1]!.condition).toEqual(next.rules[0]!.condition);

    const copyCond = next.rules[1]!.condition.items[0]!;
    if (copyCond.kind === "formula") {
      copyCond.use.parameters.N = 99;
      copyCond.comparisons["收益率"]!.threshold = constantOperand(50);
    }
    const origCond = next.rules[0]!.condition.items[0]!;
    if (origCond.kind === "formula") {
      expect(origCond.use.parameters.N).toBe(10);
      expect(origCond.comparisons["收益率"]!.threshold).toEqual(constantOperand(20));
    }
  });

  it("拖动调序仅改变规则优先级顺序并保留原 port_id", () => {
    const cfg = tierConfig();
    const reordered = reorderRouteRules(cfg, 1, 0);
    expect(reordered.rules.map((r) => r.port_id)).toEqual(["tier-10", "tier-20"]);
  });

  it("删除规则仅移除该规则及其连线并保留下游节点；保护最后一条普通规则与兜底", () => {
    const g: Graph = {
      ...blankGraph(),
      nodes: [
        { node_id: "src", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "p", strategy_id: "s" } },
        { node_id: "rt", x: 200, y: 0, enabled: true, name: "", config: tierConfig() },
        { node_id: "t1", x: 460, y: 0, enabled: true, name: "", config: { kind: "take", count: 3 } },
        { node_id: "t2", x: 460, y: 120, enabled: true, name: "", config: { kind: "take", count: 5 } },
      ],
      edges: [
        { kind: "data", edge_id: "e0", source_node_id: "src", source_port_id: "out", target_node_id: "rt", target_port_id: "in" },
        { kind: "data", edge_id: "e1", source_node_id: "rt", source_port_id: "tier-20", target_node_id: "t1", target_port_id: "in" },
        { kind: "data", edge_id: "e2", source_node_id: "rt", source_port_id: "tier-10", target_node_id: "t2", target_port_id: "in" },
      ],
    };

    const impact = connectedRuleImpact(g, "rt", "tier-20");
    expect(impact.edges.map((e) => e.edge_id)).toEqual(["e1"]);
    expect(impact.downstreamNodeIds).toEqual(["t1"]);

    expect(removeRouteRule(g, "rt", ROUTE_OTHER_PORT_ID)).toBeNull();

    const afterDelete = removeRouteRule(g, "rt", "tier-20");
    expect(afterDelete).not.toBeNull();
    expect(afterDelete!.nodes.map((n) => n.node_id)).toEqual(["src", "rt", "t1", "t2"]);
    const rtAfter = afterDelete!.nodes.find((n) => n.node_id === "rt")!.config as RouteConfig;
    expect(rtAfter.rules.map((r) => r.port_id)).toEqual(["tier-10"]);
    expect(afterDelete!.edges.map((e) => e.edge_id)).toEqual(["e0", "e2"]);

    expect(removeRouteRule(afterDelete!, "rt", "tier-10")).toBeNull();
  });

  it("添加规则分配新 port_id 且命名不与现有规则重复", () => {
    const cfg = defaultConfig("route", "exclusive") as RouteConfig;
    const { config: next, portId } = addRouteRule(cfg, FORMULAS);
    expect(next.rules).toHaveLength(2);
    expect(next.rules[1]!.port_id).toBe(portId);
    expect(next.rules[1]!.name).not.toBe(next.rules[0]!.name);
  });

  it("特殊出口「其他」仅未连接时可隐藏，已连接时强制可见且 validate 拒绝隐藏", () => {
    const hiddenCfg: RouteConfig = { ...tierConfig(), show_other: false };
    const unconnectedEdges: Edge[] = [
      { kind: "data", edge_id: "e0", source_node_id: "src", source_port_id: "out", target_node_id: "rt", target_port_id: "in" },
    ];
    expect(isRouteOtherHidden(hiddenCfg, "rt", unconnectedEdges)).toBe(true);
    expect(visibleOutputPorts(hiddenCfg, "rt", unconnectedEdges).map((p) => p.port_id)).toEqual(["tier-20", "tier-10"]);

    const connectedEdges: Edge[] = [
      ...unconnectedEdges,
      { kind: "data", edge_id: "e_other", source_node_id: "rt", source_port_id: "other", target_node_id: "t1", target_port_id: "in" },
    ];
    expect(isRouteOtherHidden(hiddenCfg, "rt", connectedEdges)).toBe(false);
    expect(visibleOutputPorts(hiddenCfg, "rt", connectedEdges).map((p) => p.port_id)).toEqual([
      "tier-20",
      "tier-10",
      "other",
    ]);

    const g: Graph = {
      ...blankGraph(),
      nodes: [
        { node_id: "src", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "p", strategy_id: "s" } },
        { node_id: "rt", x: 200, y: 0, enabled: true, name: "", config: hiddenCfg },
        { node_id: "t1", x: 460, y: 0, enabled: true, name: "", config: { kind: "take", count: 3 } },
      ],
      edges: connectedEdges,
    };
    expect(validate(g)).toContainEqual(
      expect.objectContaining({ node_id: "rt", field: "show_other", port_id: "other" }),
    );
  });

  it("跨因子与区间比较生成清晰可读摘要（如 均线(5) > 均线(20)）", () => {
    const defs: Definition[] = [
      {
        formula_id: "ma",
        name: "技术 · 均线",
        text: "均线:MA(C,N);",
        parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 120 }],
        outputs: [{ name: "均线", kind: "number" }],
        archived: false,
      },
      {
        formula_id: "close",
        name: "行情 · 最新价",
        text: "最新价:C;",
        parameters: [],
        outputs: [{ name: "最新价", kind: "number" }],
        archived: false,
      },
    ];
    const ma5 = { ...emptyUse(), formula_id: "ma", outputs: ["均线"], parameters: { N: 5 } };
    const ma20 = { ...emptyUse(), formula_id: "ma", outputs: ["均线"], parameters: { N: 20 } };
    const ma60 = { ...emptyUse(), formula_id: "ma", outputs: ["均线"], parameters: { N: 60 } };
    const closeUse = { ...emptyUse(), formula_id: "close", outputs: ["最新价"] };

    expect(
      ruleSummary(
        {
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: formulaOperand(ma5, "均线"),
                comparison: { operator: "gt", threshold: formulaOperand(ma20, "均线"), upper: null },
              },
            ],
          },
        },
        defs,
      ),
    ).toBe("均线(5) > 均线(20)");

    expect(
      ruleSummary(
        {
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: formulaOperand(closeUse, "最新价"),
                comparison: {
                  operator: "between",
                  threshold: formulaOperand(ma20, "均线"),
                  upper: formulaOperand(ma60, "均线"),
                },
              },
            ],
          },
        },
        defs,
      ),
    ).toBe("最新价 ∈ [均线(20), 均线(60)]");
  });

  it("静态诊断准确识别同参数确定遮蔽、重复规则与简单区间矛盾，调序后立即更新且不误报不同参数或复杂公式", () => {
    const retUse = { ...emptyUse(), formula_id: "ret", outputs: ["收益率"], parameters: { scale: 1 } };
    const ma5 = { ...emptyUse(), formula_id: "ma", outputs: ["均线"], parameters: { N: 5 } };
    const ma20 = { ...emptyUse(), formula_id: "ma", outputs: ["均线"], parameters: { N: 20 } };
    const ma20Week = {
      ...emptyUse(),
      formula_id: "ma",
      outputs: ["均线"],
      parameters: { N: 20 },
      inputs: { period: "60m" as const, adjustment: "none" as const, include_in_progress: false, window: 20 },
    };

    const geRule = (port_id: string, name: string, threshold: number) => ({
      port_id,
      name,
      custom_name: false, pass_mode: "every_match" as const,
      condition: {
        kind: "group" as const,
        combine: "all" as const,
        items: [
          {
            kind: "formula" as const,
            use: retUse,
            comparisons: { 收益率: { operator: "ge" as const, threshold: constantOperand(threshold), upper: null } },
            combine: "all" as const,
          },
        ],
      },
    });

    const shadowed = diagnoseRouteRules([geRule("r10", "至少10%", 10), geRule("r20", "至少20%", 20)], "exclusive");
    expect(shadowed).toHaveLength(1);
    expect(shadowed[0]).toMatchObject({
      kind: "shadowed",
      port_id: "r20",
      related_port_id: "r10",
    });
    expect(shadowed[0]!.message).toContain("至少20%");
    expect(shadowed[0]!.message).toContain("至少10%");
    const independent = diagnoseRouteRules([
      geRule("r10", "至少10%", 10), geRule("r20", "至少20%", 20), geRule("dup", "重复", 20),
    ], "independent");
    expect(independent.map((warning) => warning.kind)).toEqual(["duplicate"]);
    expect(independent[0]!.message).not.toContain("不会命中");

    expect(diagnoseRouteRules([geRule("r20", "至少20%", 20), geRule("r10", "至少10%", 10)], "exclusive")).toEqual([]);

    const dup = diagnoseRouteRules([
      geRule("r1", "首路", 10),
      {
        port_id: "r2",
        name: "次路",
        custom_name: false, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "compare",
              left: formulaOperand(retUse, "收益率"),
              comparison: { operator: "ge", threshold: constantOperand(10), upper: null },
            },
          ],
        },
      },
    ], "exclusive");
    expect(dup).toHaveLength(1);
    expect(dup[0]).toMatchObject({ kind: "duplicate", port_id: "r2", related_port_id: "r1" });

    const contra = diagnoseRouteRules([
      {
        port_id: "c1",
        name: "矛盾规则",
        custom_name: false, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "compare",
              left: formulaOperand(retUse, "收益率"),
              comparison: { operator: "ge", threshold: constantOperand(20), upper: null },
            },
            {
              kind: "compare",
              left: formulaOperand(retUse, "收益率"),
              comparison: { operator: "le", threshold: constantOperand(10), upper: null },
            },
          ],
        },
      },
    ], "exclusive");
    expect(contra).toHaveLength(1);
    expect(contra[0]).toMatchObject({ kind: "contradiction", port_id: "c1" });

    expect(
      diagnoseRouteRules([
        {
          port_id: "r1",
          name: "MA5",
          custom_name: false, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: formulaOperand(ma5, "均线"),
                comparison: { operator: "ge", threshold: constantOperand(10), upper: null },
              },
            ],
          },
        },
        {
          port_id: "r2",
          name: "MA20",
          custom_name: false, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: formulaOperand(ma20, "均线"),
                comparison: { operator: "ge", threshold: constantOperand(20), upper: null },
              },
            ],
          },
        },
      ], "exclusive"),
    ).toEqual([]);

    expect(
      diagnoseRouteRules([
        {
          port_id: "r1",
          name: "交叉1",
          custom_name: false, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: formulaOperand(ma5, "均线"),
                comparison: { operator: "gt", threshold: formulaOperand(ma20, "均线"), upper: null },
              },
            ],
          },
        },
        {
          port_id: "r2",
          name: "交叉2",
          custom_name: false, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: formulaOperand(ma5, "均线"),
                comparison: { operator: "gt", threshold: formulaOperand(ma20Week, "均线"), upper: null },
              },
            ],
          },
        },
      ], "exclusive"),
    ).toEqual([]);
  });

  it("信号输出摘要以「= 是 / = 否」呈现，并按 {0, 1} 离散域诊断矛盾、重复与遮蔽", () => {
    const limitStatus: Definition = {
      formula_id: "limit-status",
      name: "行情技术 · 涨停状态",
      text: "收盘涨停:收盘封板;开盘涨停:DYNAINFO(4)=DYNAINFO(26);",
      parameters: [],
      outputs: [
        { name: "收盘涨停", kind: "signal" },
        { name: "开盘涨停", kind: "signal" },
      ],
      archived: false,
    };
    const sigUse = { ...emptyUse(), formula_id: "limit-status", outputs: ["收盘涨停"] };
    const yesCond = {
      kind: "formula" as const,
      use: sigUse,
      comparisons: { 收盘涨停: { operator: "eq" as const, threshold: constantOperand(1), upper: null } },
      combine: "all" as const,
    };
    const noCond = {
      kind: "formula" as const,
      use: sigUse,
      comparisons: { 收盘涨停: { operator: "eq" as const, threshold: constantOperand(0), upper: null } },
      combine: "all" as const,
    };

    expect(conditionSummary(yesCond, [limitStatus])).toBe("涨停状态.收盘涨停 · 收盘涨停 = 是");
    expect(conditionSummary(noCond, [limitStatus])).toBe("涨停状态.收盘涨停 · 收盘涨停 = 否");
    expect(
      conditionSummary(
        {
          kind: "compare",
          left: formulaOperand(sigUse, "收盘涨停"),
          comparison: { operator: "eq", threshold: constantOperand(0), upper: null },
        },
        [limitStatus],
      ),
    ).toBe("涨停状态.收盘涨停 = 否");

    const warnings = diagnoseRouteRules(
      [
        {
          port_id: "r1",
          name: "全部",
          custom_name: false, pass_mode: "every_match" as const,
          condition: { kind: "group", combine: "any", items: [yesCond, noCond] },
        },
        {
          port_id: "r2",
          name: "涨停",
          custom_name: false, pass_mode: "every_match" as const,
          condition: { kind: "group", combine: "all", items: [yesCond] },
        },
      ],
      "exclusive",
      [limitStatus],
    );
    expect(warnings).toEqual([
      expect.objectContaining({ kind: "shadowed", port_id: "r2", related_port_id: "r1" }),
    ]);

    const dupWarnings = diagnoseRouteRules(
      [
        {
          port_id: "r1",
          name: "是",
          custom_name: false, pass_mode: "every_match" as const,
          condition: { kind: "group", combine: "all", items: [yesCond] },
        },
        {
          port_id: "r2",
          name: "大于0",
          custom_name: false, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "formula",
                use: sigUse,
                comparisons: { 收盘涨停: { operator: "gt", threshold: constantOperand(0), upper: null } },
                combine: "all",
              },
            ],
          },
        },
      ],
      "exclusive",
      [limitStatus],
    );
    expect(dupWarnings).toEqual([
      expect.objectContaining({ kind: "duplicate", port_id: "r2", related_port_id: "r1" }),
    ]);
  });
});
