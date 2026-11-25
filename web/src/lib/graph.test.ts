import {
  blankGraph,
  defaultConfig,
  emptyUse,
  removeEdge,
  removeNode,
  validate,
  type DraftNode,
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
});
const use = { ...emptyUse(), formula_id: "f", output: "o" };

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
          { value: "rank", operator: "le", threshold: 3, upper: null },
        ],
      }),
      node("take", { kind: "take", count: 2 }),
      node("buy", { ...defaultConfig("buy"), unit_id: "u1" } as NodeConfig),
    ],
    edges: [
      edge("src", "sort"),
      edge("sort", "flt"),
      edge("flt", "take"),
      edge("take", "buy"),
    ],
  };
}

describe("图本地校验", () => {
  it("合法链路无问题", () => {
    expect(validate(chain())).toEqual([]);
  });

  it("逐条件排序不提供得分", () => {
    const g = chain();
    g.nodes[2] = node("flt", {
      kind: "filter",
      combine: "all",
      conditions: [
        { value: "score", operator: "gt", threshold: 0, upper: null },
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

  it("每日时刻须在窗口内", () => {
    const g = {
      ...chain(),
      windows: [{ start: "09:30", end: "10:00:00" }],
      daily_times: ["10:00:00"],
    };
    expect(validate(g)).toEqual([
      { message: "每日时刻须唯一且在窗口内", field: "daily_times" },
    ]);
  });
});
