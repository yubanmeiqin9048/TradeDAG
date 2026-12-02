import {
  blankGraph,
  canConnectKind,
  defaultConfig,
  edgeKind,
  emptyUse,
  removeEdge,
  removeNode,
  validate,
  type DraftNode,
  type Comparison,
  type Graph,
  type NodeConfig,
} from "./graph";

const node = (node_id: string, config: NodeConfig): DraftNode => ({
  node_id,
  x: 0,
  y: 0,
  enabled: true,
  config,
});
const edge = (a: string, b: string) => ({
  edge_id: `${a}>${b}`,
  source_node_id: a,
  target_node_id: b,
  kind: "data" as const,
});
const launch = (a: string, b: string) => ({
  edge_id: `launch:${a}>${b}`,
  source_node_id: a,
  target_node_id: b,
  kind: "launch" as const,
});
const use = { ...emptyUse(), formula_id: "f", outputs: ["o"] };

function chain(): Graph {
  return {
    ...blankGraph(),
    nodes: [
      node("src", { kind: "source", strategy_id: "s1" }),
      node("sort", {
        kind: "sort",
        method: "lexicographic",
        terms: [{ use, direction: "descending", weight: 1 }],
      }),
      node("flt", {
        kind: "filter",
        combine: "all",
        conditions: [
          { kind: "scalar", value: "rank", comparison: { operator: "le", threshold: 3, upper: null } },
        ],
      }),
      node("take", { kind: "take", count: 2 }),
      node("buy", { ...defaultConfig("buy"), unit_id: "u1" } as NodeConfig),
      node("trig", { kind: "trigger", trigger_id: "trig-1", name: "买入" }),
    ],
    edges: [
      edge("src", "sort"),
      edge("sort", "flt"),
      edge("flt", "take"),
      edge("take", "buy"),
      launch("trig", "src"),
    ],
  };
}

describe("图本地校验", () => {
  it("可创建独立触发入口，并按来源类型生成启动或数据连线", () => {
    const trigger = defaultConfig("trigger");
    expect(trigger.kind).toBe("trigger");
    if (trigger.kind !== "trigger") throw new Error("触发配置类型错误");
    expect(trigger.trigger_id).toMatch(/^trigger-/);
    expect(trigger.name).toBe("新入口");
    expect(edgeKind("trigger")).toBe("launch");
    expect(edgeKind("source")).toBe("data");
  });

  it("多输出条件不拆项，空选择和重复输出在保存前被拒绝", () => {
    const g = chain();
    const selection = { ...use, outputs: ["甲", "乙"] };
    g.nodes[2] = node("flt", {
      kind: "filter", combine: "any", conditions: [{
        kind: "formula", use: selection, comparisons: {
          甲: { operator: "gt", threshold: 0, upper: null },
          乙: { operator: "between", threshold: -1, upper: 1 },
        }, combine: "all",
      }],
    });
    expect(validate(g)).toEqual([]);
    for (const outputs of [[], ["甲", "甲"]]) {
      selection.outputs = outputs;
      expect(validate(g)).toContainEqual({ message: "须选择公式与输出", field: "use", node_id: "flt" });
    }
  });

  it("合法链路无问题", () => {
    expect(validate(chain())).toEqual([]);
  });

  it("比较规则须覆盖每个输出，且分别校验范围", () => {
    const g = chain();
    const rules: Record<string, Comparison>[] = [
      { 甲: { operator: "gt" as const, threshold: 0, upper: null } },
      {
        甲: { operator: "gt" as const, threshold: 0, upper: null },
        乙: { operator: "between" as const, threshold: 2, upper: 1 },
      },
    ];
    for (const comparisons of rules) {
      g.nodes[2] = node("flt", {
        kind: "filter", combine: "all", conditions: [{
          kind: "formula", use: { ...use, outputs: ["甲", "乙"] }, comparisons, combine: "any",
        }],
      });
      expect(validate(g).some((issue) => issue.node_id === "flt" && issue.field === "comparisons")).toBe(true);
    }
  });

  it("逐条件排序不提供得分", () => {
    const g = chain();
    g.nodes[2] = node("flt", {
      kind: "filter",
      combine: "all",
      conditions: [
        { kind: "scalar", value: "score", comparison: { operator: "gt", threshold: 0, upper: null } },
      ],
    });
    expect(validate(g)).toEqual([
      { message: "须有本路径可用的排序依据", field: "value", node_id: "flt" },
    ]);
  });

  it("交易节点不能有出边，循环定位到节点", () => {
    const g = chain();
    g.edges.push(edge("buy", "src"));
    expect(validate(g)).toContainEqual({
      message: "无效、重复连线或交易节点非终点",
      field: "edges",
      edge_id: "buy>src",
    });
    const cyc = chain();
    cyc.edges.push(edge("take", "sort"));
    const issues = validate(cyc);
    expect(
      issues
        .filter((i) => i.message === "图中不能有循环")
        .map((i) => i.node_id),
    ).toEqual(["sort", "flt", "take", "buy"]);
  });

  it("差集须指定主输入；删节点清掉引用", () => {
    const g: Graph = {
      ...blankGraph(),
      nodes: [
        node("a", { kind: "source", strategy_id: "s1" }),
        node("b", { kind: "source", strategy_id: "s2" }),
        node("d", {
          kind: "set",
          operation: "difference",
          primary_node_id: "a",
        }),
      ],
      edges: [edge("a", "d"), edge("b", "d")],
    };
    expect(validate(g)).toEqual([]);
    const gone = removeNode(g, "a");
    expect(gone.edges).toEqual([edge("b", "d")]);
    expect(validate(gone).map((i) => i.field)).toEqual([
      "edges",
      "primary_node_id",
    ]);
    expect(removeEdge(g, "a>d").nodes[2].config).toMatchObject({
      primary_node_id: null,
    });
  });

  it("盘口定价不得与集合竞价并用，未选公式提示", () => {
    const g = chain();
    const buy = defaultConfig("buy") as Extract<NodeConfig, { kind: "buy" }>;
    buy.unit_id = "u1";
    buy.rule = {
      ...buy.rule,
      opening_auction: true,
      pricing: { mode: "bid", rank: 1, price: null, offset_pct: "0" },
    };
    g.nodes[4] = node("buy", buy);
    g.nodes[1] = node("sort", {
      kind: "sort",
      method: "single",
      terms: [{ use: emptyUse(), direction: "descending", weight: 1 }],
    });
    expect(validate(g).map((i) => i.message)).toEqual([
      "须选择公式与输出",
      "盘口定价仅限连续竞价有效档位",
    ]);
  });

  it("触发入口只允许启动来源或持仓，后续必须使用数据连线", () => {
    const g = chain();
    g.edges = g.edges.map((e) =>
      e.kind === "launch" ? { ...e, kind: "data" as const } : e,
    );
    expect(validate(g)).toContainEqual({
      message: "触发入口只使用启动连线",
      field: "edges",
      edge_id: "launch:trig>src",
    });

    const badLaunch = chain();
    badLaunch.edges = badLaunch.edges.map((e) =>
      e.kind === "launch" ? { ...e, target_node_id: "sort" } : e,
    );
    expect(validate(badLaunch)).toContainEqual({
      message: "启动连线只能从触发入口指向一个或多个来源/持仓起点",
      field: "edges",
      edge_id: "launch:trig>src",
      trigger_id: "trig-1",
    });
  });

  it("多个入口可分别连接同一起点，未接入口的完整子图允许保存", () => {
    const shared = chain();
    shared.nodes.push(
      node("trig-2", { kind: "trigger", trigger_id: "trig-2", name: "复核" }),
      node("spare", { kind: "source", strategy_id: "s2" }),
    );
    shared.edges.push(launch("trig-2", "src"));
    expect(validate(shared)).toEqual([]);
    expect(shared.edges.filter((e) => e.kind === "launch" && e.target_node_id === "src")).toHaveLength(2);
  });

  it("触发入口只能启动来源或持仓，不能启动另一个入口", () => {
    expect(canConnectKind("trigger", "trigger")).toBe(false);
    const g = chain();
    g.nodes.push(node("trig-2", { kind: "trigger", trigger_id: "trig-2", name: "第二入口" }));
    g.edges = g.edges.map((e) =>
      e.kind === "launch" ? { ...e, target_node_id: "trig-2" } : e,
    );
    expect(validate(g)).toContainEqual({
      message: "启动连线只能从触发入口指向一个或多个来源/持仓起点",
      field: "edges",
      edge_id: "launch:trig>src",
      trigger_id: "trig-1",
    });
  });

  it("入口覆盖范围缺少汇合输入时定位入口、节点与连线", () => {
    const g = chain();
    g.nodes.push(
      node("src-2", { kind: "source", strategy_id: "s2" }),
      node("merge", { kind: "set", operation: "union", primary_node_id: null }),
      node("take-2", { kind: "take", count: 1 }),
      node("trig-2", { kind: "trigger", trigger_id: "trig-2", name: "第二条" }),
    );
    g.edges.push(
      edge("src", "merge"),
      edge("src-2", "merge"),
      edge("merge", "take-2"),
      launch("trig-2", "src-2"),
    );
    expect(validate(g)).toContainEqual({
      message: "汇合节点缺少本入口覆盖的必需输入",
      field: "edges",
      node_id: "merge",
      edge_id: "src>merge",
      trigger_id: "trig-2",
    });
  });
});
