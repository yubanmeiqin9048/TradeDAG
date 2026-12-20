// @vitest-environment node
import {
  autoLayoutGraph,
  blankGraph,
  canConnectPorts,
  cloneSubgraph,
  compatibleInputPorts,
  constantOperand,
  defaultConfig,
  defaultOutputPort,
  emptyUse,
  entryHasTradePath,
  extractRunBranches,
  fieldRefOperand,
  formulaOperand,
  insertNodeOnEdge,
  insertableKindsForEdge,
  nodePorts,
  reachableNodes,
  removeEdge,
  removeNode,
  routeInputCapabilities,
  scalarOperand,
  validate,
  type DraftNode,
  type Comparison,
  type Edge,
  type Graph,
  type NodeConfig,
} from "./graph";
import { unavailableScalarsInCondition, unavailableScalarsLabel } from "./route-rules";

const node = (node_id: string, config: NodeConfig, name = ""): DraftNode => ({
  node_id,
  x: 0,
  y: 0,
  enabled: true,
  name,
  config,
});
const edge = (
  a: string,
  b: string,
  kind: "start" | "data" = "data",
  source_port_id = kind === "start" ? "start" : "out",
  target_port_id = kind === "start" ? "start" : "in",
): Edge => ({
  kind,
  edge_id: `${a}:${source_port_id}>${b}:${target_port_id}`,
  source_node_id: a,
  source_port_id,
  target_node_id: b,
  target_port_id,
});
const use = { ...emptyUse(), formula_id: "f", outputs: ["o"] };

const route = (
  items: Extract<NodeConfig, { kind: "route" }>["rules"][number]["condition"]["items"],
  combine: "all" | "any" = "all",
  port_id = "rule-1",
  name = "满足",
  show_incomputable = false,
): NodeConfig => ({
  kind: "route",
  match_mode: "exclusive",
  show_other: true,
  show_incomputable, unit_ids: [],
  rules: [{ port_id, name, condition: { kind: "group", combine, items }, custom_name: false, pass_mode: "every_match" as const }],
});

function chain(): Graph {
  return {
    ...blankGraph(),
    nodes: [
      node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
      node("sort", {
        kind: "sort",
        method: "lexicographic",
        terms: [{ use, direction: "descending", weight: 1 }],
      }),
      node("flt", route([{ kind: "compare", left: scalarOperand("rank"), comparison: { operator: "le", threshold: constantOperand(3), upper: null } }])),
      node("take", { kind: "take", count: 2 }),
      node("buy", { ...defaultConfig("trade", "buy"), unit_ids: ["u1"] } as NodeConfig),
    ],
    edges: [
      edge("src", "sort"),
      edge("sort", "flt"),
      edge("flt", "take", "data", "rule-1", "in"),
      edge("take", "buy"),
    ],
  };
}

describe("图本地校验", () => {
  it("多输出条件不拆项，空选择和重复输出在保存前被拒绝", () => {
    const g = chain();
    const selection = { ...use, outputs: ["甲", "乙"] };
    g.nodes[2] = node("flt", route([{
      kind: "formula", use: selection, comparisons: {
        甲: { operator: "gt", threshold: constantOperand(0), upper: null },
        乙: { operator: "between", threshold: constantOperand(-1), upper: constantOperand(1) },
      }, combine: "all",
    }], "any"));
    const formulas = [{ formula_id: "f", outputs: [{ name: "甲", kind: "number" as const }, { name: "乙", kind: "number" as const }] }];
    expect(validate(g, formulas)).toEqual([]);
    for (const outputs of [[], ["甲", "甲"]]) {
      selection.outputs = outputs;
      expect(validate(g, formulas)).toContainEqual(expect.objectContaining({ message: "须选择公式与输出", field: "use", node_id: "flt" }));
    }
  });

  it("仅筛选公式只可作为无需比较与输出组合的分流条件", () => {
    const g = chain();
    const direct = { ...use, formula_id: "direct", outputs: [] };
    const formulas = [{ formula_id: "direct", outputs: [] }];
    const condition = { kind: "formula" as const, use: direct, comparisons: {}, combine: "all" as const };
    g.nodes[2] = node("flt", route([condition], "any"));
    expect(validate(g, formulas)).toEqual([]);
    g.nodes[2] = node("flt", route([{
      ...condition, combine: "any", comparisons: { o: { operator: "gt", threshold: constantOperand(0), upper: null } },
    }], "any"));
    expect(validate(g, formulas)).toEqual([
      expect.objectContaining({ field: "comparisons", node_id: "flt" }),
      expect.objectContaining({ field: "combine", node_id: "flt" }),
    ]);
    g.nodes[2] = node("flt", route([condition], "any"));
    g.nodes[1] = node("sort", {
      kind: "sort", method: "single", terms: [{ use: direct, direction: "descending", weight: 1 }],
    });
    expect(validate(g, formulas)).toContainEqual({ message: "仅筛选公式不能用于排序", field: "terms", node_id: "sort" });
  });

  it("条件分流声明规则、兜底与不可计算出口并校验规则端口与名称唯一性", () => {
    const def = defaultConfig("route", "exclusive");
    expect(nodePorts(def).map((p) => [p.port_id, p.label, p.direction])).toEqual([
      ["in", "输入", "in"],
      ["rule-1", "满足", "out"],
      ["other", "其他", "out"],
      ["incomputable", "不可计算", "out"],
    ]);
    const g = chain();
    g.nodes[2] = node("flt", { kind: "route", match_mode: "exclusive", show_other: true, show_incomputable: false, unit_ids: [], rules: [] });
    expect(validate(g)).toContainEqual(expect.objectContaining({ node_id: "flt", field: "rules" }));
    g.nodes[2] = node("flt", route([{ kind: "compare", left: scalarOperand("rank"), comparison: { operator: "le", threshold: constantOperand(3), upper: null } }], "all", "other", "冲突"));
    expect(validate(g)).toContainEqual(expect.objectContaining({ node_id: "flt", field: "ports" }));
  });

  it("条件分流递归校验嵌套条件组，拒绝空子组与嵌套无效条件", () => {
    const g = chain();
    g.nodes[2] = node(
      "flt",
      route([
        { kind: "compare", left: scalarOperand("rank"), comparison: { operator: "le", threshold: constantOperand(3), upper: null } },
        { kind: "group", combine: "any", items: [] },
      ]),
    );
    expect(validate(g)).toContainEqual(expect.objectContaining({ node_id: "flt", field: "conditions" }));

    g.nodes[2] = node(
      "flt",
      route([
        {
          kind: "group",
          combine: "any",
          items: [
            { kind: "compare", left: scalarOperand("score"), comparison: { operator: "gt", threshold: constantOperand(0), upper: null } },
          ],
        },
      ]),
    );
    expect(validate(g)).toContainEqual(expect.objectContaining({ node_id: "flt", field: "value" }));

    g.nodes[2] = node(
      "flt",
      route([
        {
          kind: "group",
          combine: "any",
          items: [
            { kind: "compare", left: scalarOperand("rank"), comparison: { operator: "le", threshold: constantOperand(3), upper: null } },
          ],
        },
      ]),
    );
    expect(validate(g)).toEqual([]);
  });

  it("不可计算出口默认隐藏、已连不可隐藏，且阻止未经有效替代判断的交易连线", () => {
    const formulas = [
      { formula_id: "ma60", text: "值:MA(C,60);", outputs: [{ name: "值", kind: "number" as const }] },
      { formula_id: "held", text: "值:持有交易日数;", outputs: [{ name: "值", kind: "number" as const }] },
      { formula_id: "const", text: "值:1;", outputs: [{ name: "值", kind: "number" as const }] },
    ];
    const cond = (fid: string) => ({
      kind: "formula" as const,
      use: { ...emptyUse(), formula_id: fid, outputs: ["值"] },
      comparisons: { 值: { operator: "gt" as const, threshold: constantOperand(0), upper: null } },
      combine: "all" as const,
    });
    const pos = node("pos", { kind: "positions", unit_ids: ["u1"] });
    const sell = node("sell", defaultConfig("trade", "sell"));
    const sortNode = node("sort", {
      kind: "sort",
      method: "single",
      terms: [{ use: { ...emptyUse(), formula_id: "held", outputs: ["值"] }, direction: "descending", weight: 1 }],
    });

    const hiddenConnected: Graph = {
      nodes: [
        pos,
        node("r1", route([cond("ma60")], "all", "rule-1", "满足", false)),
        node("r2", route([cond("held")])),
      ],
      edges: [edge("pos", "r1"), edge("r1", "r2", "data", "incomputable", "in")],
    };
    expect(validate(hiddenConnected, formulas)).toContainEqual(
      expect.objectContaining({ node_id: "r1", field: "show_incomputable", port_id: "incomputable" }),
    );

    const baseOpen: Graph = {
      nodes: [pos, node("r1", route([cond("ma60")], "all", "rule-1", "满足", true)), sell],
      edges: [edge("pos", "r1")],
    };
    expect(canConnectPorts(baseOpen, "r1", "incomputable", "sell", "in")).toMatchObject({ ok: false });
    const directIllegal: Graph = {
      ...baseOpen,
      edges: [...baseOpen.edges, edge("r1", "sell", "data", "incomputable", "in")],
    };
    expect(validate(directIllegal, formulas)).toContainEqual(
      expect.objectContaining({ node_id: "sell", field: "edges" }),
    );

    const viaSortBase: Graph = {
      nodes: [pos, node("r1", route([cond("ma60")], "all", "rule-1", "满足", true)), sortNode, sell],
      edges: [edge("pos", "r1"), edge("r1", "sort", "data", "incomputable", "in")],
    };
    expect(canConnectPorts(viaSortBase, "sort", "out", "sell", "in")).toMatchObject({ ok: false });
    const viaSortIllegal: Graph = {
      ...viaSortBase,
      edges: [...viaSortBase.edges, edge("sort", "sell")],
    };
    expect(validate(viaSortIllegal, formulas)).toContainEqual(
      expect.objectContaining({ node_id: "sell", field: "edges" }),
    );

    const viaConstIllegal: Graph = {
      nodes: [
        pos,
        node("r1", route([cond("ma60")], "all", "rule-1", "满足", true)),
        node("r2", route([cond("const")])),
        sell,
      ],
      edges: [
        edge("pos", "r1"),
        edge("r1", "r2", "data", "incomputable", "in"),
        edge("r2", "sell", "data", "rule-1", "in"),
      ],
    };
    expect(validate(viaConstIllegal, formulas)).toContainEqual(
      expect.objectContaining({ node_id: "sell", field: "edges" }),
    );

    for (const outPort of ["rule-1", "other"]) {
      const validAlt: Graph = {
        nodes: [
          pos,
          node("r1", route([cond("ma60")], "all", "rule-1", "满足", true)),
          node("r2", route([cond("held")])),
          sell,
        ],
        edges: [
          edge("pos", "r1"),
          edge("r1", "r2", "data", "incomputable", "in"),
          edge("r2", "sell", "data", outPort, "in"),
        ],
      };
      expect(validate(validAlt, formulas)).toEqual([]);
    }

    const mixedUnion: Graph = {
      nodes: [
        pos,
        node("r1", route([cond("ma60")], "all", "rule-1", "满足", true)),
        node("u", { kind: "set", operation: "union" }),
        sell,
      ],
      edges: [
        edge("pos", "r1"),
        edge("r1", "u", "data", "rule-1", "in"),
        edge("r1", "u", "data", "incomputable", "in"),
        edge("u", "sell"),
      ],
    };
    expect(validate(mixedUnion, formulas)).toEqual([]);
  });

  it("合法链路无问题", () => {
    expect(validate(chain())).toEqual([]);
  });

  it("比较规则须覆盖每个输出，且分别校验范围", () => {
    const g = chain();
    const rules: Record<string, Comparison>[] = [
      { 甲: { operator: "gt" as const, threshold: constantOperand(0), upper: null } },
      {
        甲: { operator: "gt" as const, threshold: constantOperand(0), upper: null },
        乙: { operator: "between" as const, threshold: constantOperand(2), upper: constantOperand(1) },
      },
    ];
    for (const comparisons of rules) {
      g.nodes[2] = node("flt", route([{
        kind: "formula", use: { ...use, outputs: ["甲", "乙"] }, comparisons, combine: "any",
      }]));
      expect(validate(g).some((issue) => issue.node_id === "flt" && issue.field === "comparisons")).toBe(true);
    }
  });

  it("逐条件排序不提供得分", () => {
    const g = chain();
    g.nodes[2] = node("flt", route([
      { kind: "compare", left: scalarOperand("score"), comparison: { operator: "gt", threshold: constantOperand(0), upper: null } },
    ]));
    expect(validate(g)).toEqual([
      { message: "须有本路径可用的排序依据", field: "value", node_id: "flt", port_id: "rule-1" },
    ]);
  });

  it("交易节点不能有出边，循环定位到节点", () => {
    const g = chain();
    g.edges.push(edge("buy", "src"));
    expect(validate(g)).toContainEqual(
      expect.objectContaining({
        node_id: "buy",
        edge_id: "buy:out>src:in",
        port_id: "out",
        field: "source_port_id",
      }),
    );
    const cyc = chain();
    cyc.edges.push(edge("take", "sort"));
    const issues = validate(cyc);
    expect(
      issues
        .filter((i) => i.message === "图中不能有循环")
        .map((i) => i.node_id),
    ).toEqual(["sort", "flt", "take", "buy"]);
  });

  it("差集以显式 minuend 与 subtrahend 端口区分角色，连接次序不改变语义", () => {
    const g: Graph = {
      ...blankGraph(),
      nodes: [
        node("a", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("b", { kind: "source", plugin_id: "niulai", strategy_id: "s2" }),
        node("d", {
          kind: "set",
          operation: "difference",
        }),
      ],
      edges: [edge("b", "d", "data", "out", "subtrahend"), edge("a", "d", "data", "out", "minuend")],
    };
    expect(nodePorts(g.nodes[2].config).map((p) => p.port_id)).toEqual(["minuend", "subtrahend", "out"]);
    expect(validate(g)).toEqual([]);
    const gone = removeNode(g, "a");
    expect(gone.edges).toEqual([edge("b", "d", "data", "out", "subtrahend")]);
    expect(validate(gone)).toContainEqual(expect.objectContaining({ node_id: "d", port_id: "minuend", field: "edges" }));
    const withoutMinuend = removeEdge(g, "a:out>d:minuend");
    expect(validate(withoutMinuend)).toContainEqual(
      expect.objectContaining({ node_id: "d", port_id: "minuend", field: "edges" }),
    );
  });

  it("即时连线校验拒不存在端口、方向或类型不符、循环与超限，并允许同对节点不同端口多连", () => {
    const g: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("pos", { kind: "positions", unit_ids: ["u1"] }),
        node("diff", { kind: "set", operation: "difference" }),
        node("take", { kind: "take", count: 2 }),
        node("sell", defaultConfig("trade", "sell")),
      ],
      edges: [
        edge("src", "diff", "data", "out", "minuend"),
        edge("diff", "take", "data", "out", "in"),
      ],
    };
    expect(canConnectPorts(g, "src", "missing", "diff", "subtrahend").ok).toBe(false);
    expect(canConnectPorts(g, "src", "out", "diff", "missing").ok).toBe(false);
    expect(canConnectPorts(g, "take", "in", "diff", "subtrahend").ok).toBe(false);
    expect(canConnectPorts(g, "src", "out", "take", "out").ok).toBe(false);
    const sellCheck = canConnectPorts(g, "src", "out", "sell", "in");
    expect(sellCheck.ok).toBe(false);
    if (!sellCheck.ok) expect(sellCheck.reason).toContain("单元归属");
    expect(canConnectPorts(g, "pos", "out", "diff", "subtrahend")).toEqual({ ok: true, kind: "data" });
    expect(canConnectPorts(g, "take", "out", "diff", "subtrahend").ok).toBe(false);
    expect(canConnectPorts(g, "src", "out", "diff", "minuend").ok).toBe(false);
    expect(canConnectPorts(g, "src", "out", "diff", "subtrahend")).toEqual({ ok: true, kind: "data" });
  });

  it("盘口定价不得与集合竞价并用，未选公式提示", () => {
    const g = chain();
    const buy = defaultConfig("trade", "buy") as Extract<NodeConfig, { kind: "trade" }>;
    buy.unit_ids = ["u1"];
    buy.rule = {
      ...buy.rule,
      opening_auction: true,
      pricing: { mode: "bid", rank: 1, price: null, value: null, offset_mode: "none", offset_value: "0" },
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


});

it("入口只能连接起点，且须覆盖汇合所需的每个输入", () => {
  const g: Graph = {
    nodes: [
      node("entry", defaultConfig("trigger")),
      node("a", { kind: "source", plugin_id: "niulai", strategy_id: "first" }),
      node("b", { kind: "source", plugin_id: "niulai", strategy_id: "second" }),
      node("join", { kind: "set", operation: "union" }),
    ],
    edges: [edge("entry", "a", "start"), edge("a", "join"), edge("b", "join")],
  };
  expect(validate(g)).toContainEqual(
    expect.objectContaining({ entry_id: "entry", node_id: "join", edge_id: "b:out>join:in", port_id: "in" }),
  );
  g.edges.push(edge("entry", "b", "start"));
  expect(validate(g)).toEqual([]);
  g.edges.push(edge("entry", "join", "start"));
  expect(validate(g)).toContainEqual(expect.objectContaining({ edge_id: "entry:start>join:start" }));
  g.edges = [edge("entry", "a"), edge("entry", "join", "start"), edge("a", "join")];
  expect([...reachableNodes(g, ["entry"])]).toEqual(["entry"]);
});

it("入口调度支持多时刻每日调度且独立于交易时段（允许午休与盘前盘后时刻）", () => {
  const config = defaultConfig("trigger");
  if (config.kind !== "trigger") throw new Error("缺少入口配置");
  const interval = (start: string, end: string, seconds: number) => ({
    mode: "interval" as const,
    seconds,
    windows: [{ start, end }],
  });
  const cases: Array<[Extract<NodeConfig, { kind: "trigger" }>["schedule"], boolean]> = [
    [{ mode: "daily", times: ["12:00:00"] }, true],
    [{ mode: "daily", times: ["09:30:00", "11:30:00", "14:50:00"] }, true],
    [{ mode: "daily", times: ["09:30:00", "09:30:00"] }, true],
    [{ mode: "daily", times: [] }, false],
    [interval("12:30:00", "13:01:00", 3600), true],
    [interval("11:30:00", "13:00:00", 60), true],
    [interval("13:00:00", "12:00:00", 60), false],
  ];
  for (const [schedule, valid] of cases) {
    const graph = {
      nodes: [
        node("入口", { ...config, schedule }),
        node("来源", { kind: "source", plugin_id: "niulai", strategy_id: "s" }),
      ],
      edges: [edge("入口", "来源", "start")],
    };
    const errors = validate(graph);
    if (valid) expect(errors).toEqual([]);
    else expect(errors).toContainEqual(expect.objectContaining({ node_id: "入口", field: "schedule" }));
  }

  const pureSelectionGraph: Graph = {
    nodes: [
      node("入口", config),
      node("来源", { kind: "source", plugin_id: "niulai", strategy_id: "s" }),
      node("截取", { kind: "take", count: 5 }),
    ],
    edges: [edge("入口", "来源", "start"), edge("来源", "截取")],
  };
  expect(entryHasTradePath(pureSelectionGraph, "入口")).toBe(false);

  const tradeGraph: Graph = {
    nodes: [...pureSelectionGraph.nodes, node("买入", defaultConfig("trade", "buy"))],
    edges: [...pureSelectionGraph.edges, edge("截取", "买入")],
  };
  expect(entryHasTradePath(tradeGraph, "入口")).toBe(true);
});

it("来源节点必须同时具备 plugin_id 与 strategy_id", () => {
  expect(validate({ nodes: [node("src", { kind: "source", plugin_id: "", strategy_id: "s1" })], edges: [] })).toContainEqual({
    message: "须选择来源策略",
    field: "source",
    node_id: "src",
  });
  expect(validate({ nodes: [node("src", { kind: "source", plugin_id: "alpha", strategy_id: "" })], edges: [] })).toContainEqual({
    message: "须选择来源策略",
    field: "source",
    node_id: "src",
  });
});

it("autoLayoutGraph 按拓扑数据流分层排列节点并对齐 8px 网格", () => {
  const messy: Graph = {
    nodes: [
      { ...node("buy", { ...defaultConfig("trade", "buy"), unit_ids: ["u1"] } as NodeConfig), x: 10, y: 300 },
      { ...node("flt", defaultConfig("route", "exclusive")), x: 500, y: 15 },
      { ...node("src1", { kind: "source", plugin_id: "g", strategy_id: "s1" }), x: 400, y: 200 },
      { ...node("src2", { kind: "source", plugin_id: "g", strategy_id: "s2" }), x: 400, y: 50 },
      { ...node("join", defaultConfig("set")), x: 120, y: 100 },
      { ...node("trg", defaultConfig("trigger")), x: 800, y: 400 },
    ],
    edges: [
      edge("trg", "src1", "start"),
      edge("trg", "src2", "start"),
      edge("src1", "join"),
      edge("src2", "join"),
      edge("join", "flt"),
      edge("flt", "buy", "data", "rule-1", "in"),
    ],
  };

  const laid = autoLayoutGraph(messy);
  const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));
  expect(byId.get("trg")!.x).toBeLessThan(byId.get("src1")!.x);
  expect(byId.get("src1")!.x).toBe(byId.get("src2")!.x);
  expect(byId.get("src1")!.y).not.toBe(byId.get("src2")!.y);
  expect(byId.get("src1")!.x).toBeLessThan(byId.get("join")!.x);
  expect(byId.get("join")!.x).toBeLessThan(byId.get("flt")!.x);
  expect(byId.get("flt")!.x).toBeLessThan(byId.get("buy")!.x);
  for (const n of laid.nodes) {
    expect(n.x % 8).toBe(0);
    expect(n.y % 8).toBe(0);
  }
});

it("autoLayoutGraph 将多分支与独立流程分块平直排布，不把短链路终点拉到最右", () => {
  const g: Graph = {
    nodes: [
      { ...node("buy-trg", defaultConfig("trigger")), x: 0, y: 0 },
      { ...node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }), x: 100, y: 0 },
      { ...node("a1", defaultConfig("route", "exclusive")), x: 200, y: 0 },
      { ...node("a2", defaultConfig("sort")), x: 300, y: 0 },
      { ...node("a3", defaultConfig("take")), x: 400, y: 0 },
      { ...node("a4", defaultConfig("route", "exclusive")), x: 500, y: 0 },
      { ...node("buy", { ...defaultConfig("trade", "buy"), unit_ids: ["u1"] } as NodeConfig), x: 600, y: 0 },
      { ...node("b1", defaultConfig("sort")), x: 200, y: 120 },
      { ...node("b2", defaultConfig("take")), x: 300, y: 120 },
      { ...node("c1", defaultConfig("route", "exclusive")), x: 200, y: 240 },
      { ...node("c2", defaultConfig("sort")), x: 300, y: 240 },
      { ...node("c3", defaultConfig("take")), x: 400, y: 240 },
      { ...node("c4", defaultConfig("route", "exclusive")), x: 500, y: 240 },
      { ...node("sell-trg", defaultConfig("trigger")), x: 0, y: 400 },
      { ...node("pos", { kind: "positions", unit_ids: ["u1"] }), x: 100, y: 400 },
      { ...node("s1", defaultConfig("route", "exclusive")), x: 200, y: 400 },
      { ...node("sell", defaultConfig("trade", "sell")), x: 300, y: 400 },
    ],
    edges: [
      edge("buy-trg", "src", "start"),
      edge("src", "a1"),
      edge("a1", "a2", "data", "rule-1", "in"),
      edge("a2", "a3"),
      edge("a3", "a4"),
      edge("a4", "buy", "data", "rule-1", "in"),
      edge("src", "b1"),
      edge("b1", "b2"),
      edge("src", "c1"),
      edge("c1", "c2", "data", "rule-1", "in"),
      edge("c2", "c3"),
      edge("c3", "c4"),
      edge("sell-trg", "pos", "start"),
      edge("pos", "s1"),
      edge("s1", "sell", "data", "rule-1", "in"),
    ],
  };

  const laid = autoLayoutGraph(g);
  const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));

  expect(byId.get("a1")!.y).toBe(byId.get("buy")!.y);
  expect(byId.get("b1")!.y).toBe(byId.get("b2")!.y);
  expect(byId.get("c1")!.y).toBe(byId.get("c4")!.y);
  expect(byId.get("a1")!.y).toBeLessThan(byId.get("b1")!.y);
  expect(byId.get("b1")!.y).toBeLessThan(byId.get("c1")!.y);

  const buyMaxY = Math.max(...["buy-trg", "src", "a1", "b1", "c1", "buy"].map((id) => byId.get(id)!.y));
  const sellMinY = Math.min(...["sell-trg", "pos", "s1", "sell"].map((id) => byId.get(id)!.y));
  expect(sellMinY).toBeGreaterThan(buyMaxY);
  expect(byId.get("sell-trg")!.y).toBe(byId.get("sell")!.y);
  expect(byId.get("sell")!.x).toBeLessThan(byId.get("buy")!.x);
  expect(byId.get("s1")!.x - byId.get("pos")!.x).toBe(224);
  expect(byId.get("sell")!.x - byId.get("s1")!.x).toBe(248);
});

it("extractRunBranches 按数据边拆分多分支并优先排列买卖终点链路", () => {
  const nodes: DraftNode[] = [
    node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
    node("var-sort", defaultConfig("sort")),
    node("var-take", defaultConfig("take")),
    node("main-flt", defaultConfig("route", "exclusive")),
    node("main-buy", { ...defaultConfig("trade", "buy"), unit_ids: ["u1"] } as NodeConfig),
  ];
  const edges = [
    edge("src", "var-sort"),
    edge("var-sort", "var-take"),
    edge("src", "main-flt"),
    edge("main-flt", "main-buy", "data", "rule-1", "in"),
  ];
  const runNodeIds = ["src", "var-sort", "main-flt", "var-take", "main-buy"];

  const branches = extractRunBranches(runNodeIds, nodes, edges);
  expect(branches).toEqual([
    { id: "main-buy", leafNodeId: "main-buy", nodeIds: ["src", "main-flt", "main-buy"], routePorts: { "main-flt": "rule-1" } },
    { id: "var-take", leafNodeId: "var-take", nodeIds: ["src", "var-sort", "var-take"] },
  ]);

  expect(extractRunBranches(runNodeIds, nodes, [])).toEqual([
    { id: "__all__", leafNodeId: "main-buy", nodeIds: runNodeIds },
  ]);
});

it("支持同一分流节点的多出口连入同一集合运算（并集/交集/差集）、扇出、嵌套与混合交易资格推导", () => {
  const formulas = [
    { formula_id: "ma", name: "MA", text: "值:MA(C,5);", outputs: [{ name: "值", kind: "number" as const }] },
  ];
  const rule = (port_id: string, name: string, threshold: number) => ({
    port_id,
    name,
    custom_name: false, pass_mode: "every_match" as const,
    condition: {
      kind: "group" as const,
      combine: "all" as const,
      items: [
        {
          kind: "formula" as const,
          use: {
            formula_id: "ma",
            outputs: ["值"],
            parameters: {},
            inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 5 },
          },
          comparisons: { 值: { operator: "ge" as const, threshold: constantOperand(threshold), upper: null } },
          combine: "all" as const,
        },
      ],
    },
  });
  const baseGraph: Graph = {
    nodes: [
      node("trg", defaultConfig("trigger")),
      node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
      node("r1", {
        kind: "route",
        match_mode: "exclusive",
        rules: [rule("tier-20", "高档", 20), rule("tier-10", "中档", 10)],
        show_other: true,
        show_incomputable: true, unit_ids: [],
      }),
      node("r2", { kind: "route", match_mode: "exclusive", rules: [rule("sub-1", "子档", 30)], show_other: true, show_incomputable: false, unit_ids: [] }),
      node("u", { kind: "set", operation: "union" }),
      node("inter", { kind: "set", operation: "intersection" }),
      node("diff", { kind: "set", operation: "difference" }),
      node("u_mixed", { kind: "set", operation: "union" }),
      node("buy", { ...defaultConfig("trade", "buy"), unit_ids: ["u1"] } as NodeConfig),
    ],
    edges: [
      edge("trg", "src", "start"),
      edge("src", "r1"),
      edge("r1", "u", "data", "tier-20", "in"),
      edge("r1", "u", "data", "tier-10", "in"),
      edge("r1", "inter", "data", "tier-20", "in"),
      edge("r1", "inter", "data", "tier-10", "in"),
      edge("r1", "diff", "data", "tier-20", "minuend"),
      edge("r1", "diff", "data", "tier-10", "subtrahend"),
      edge("r1", "r2", "data", "tier-20", "in"),
      edge("u", "u_mixed", "data", "out", "in"),
      edge("r1", "u_mixed", "data", "incomputable", "in"),
      edge("u_mixed", "buy", "data", "out", "in"),
    ],
  };

  expect(validate(baseGraph, formulas)).toEqual([]);
  expect(canConnectPorts(baseGraph, "r1", "other", "diff", "subtrahend", formulas)).toEqual({ ok: true, kind: "data" });
  expect(canConnectPorts(baseGraph, "r1", "tier-20", "u", "in", formulas).ok).toBe(false);
  const laid = autoLayoutGraph(baseGraph);
  const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));
  expect(byId.get("u")!.x).toBeGreaterThan(byId.get("r1")!.x);
  expect(byId.get("diff")!.x).toBeGreaterThan(byId.get("r1")!.x);
  expect(byId.get("buy")!.x).toBeGreaterThan(byId.get("u_mixed")!.x);
});

describe("统一数值操作数本地校验与能力推导 (#249)", () => {
  it("支持同公式不同参数跨因子比较，并拒绝无效操作数、仅筛选公式操作数与无排序依据的名次/得分", () => {
    const formulas = [
      { formula_id: "ma", outputs: [{ name: "均线", kind: "number" as const }], text: "均线:MA(C,N);" },
      { formula_id: "close", outputs: [{ name: "收盘", kind: "number" as const }], text: "收盘:C;" },
      { formula_id: "flt_only", outputs: [], text: "C>10;" },
    ];
    const ma5 = { ...emptyUse(), formula_id: "ma", outputs: ["均线"], parameters: { N: 5 } };
    const ma20 = { ...emptyUse(), formula_id: "ma", outputs: ["均线"], parameters: { N: 20 } };
    const closeUse = { ...emptyUse(), formula_id: "close", outputs: ["收盘"] };

    const validGraph: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node(
          "rt",
          route([
            {
              kind: "compare",
              left: formulaOperand(ma5, "均线"),
              comparison: { operator: "gt", threshold: formulaOperand(ma20, "均线"), upper: null },
            },
            {
              kind: "compare",
              left: formulaOperand(closeUse, "收盘"),
              comparison: {
                operator: "between",
                threshold: formulaOperand(ma5, "均线"),
                upper: formulaOperand(ma20, "均线"),
              },
            },
          ]),
        ),
      ],
      edges: [edge("src", "rt")],
    };
    expect(validate(validGraph, formulas)).toEqual([]);
    expect(routeInputCapabilities(validGraph, "rt")).toEqual({ ranked: false, scored: false, hasStrategyHitCount: true });

    const badOperandGraph: Graph = {
      ...validGraph,
      nodes: [
        validGraph.nodes[0]!,
        node(
          "rt",
          route([
            {
              kind: "compare",
              left: formulaOperand({ ...emptyUse(), formula_id: "flt_only", outputs: [] }, ""),
              comparison: { operator: "gt", threshold: scalarOperand("rank"), upper: null },
            },
          ]),
        ),
      ],
    };
    const issues = validate(badOperandGraph, formulas);
    expect(issues).toContainEqual(expect.objectContaining({ node_id: "rt", field: "comparisons" }));
    expect(issues).toContainEqual(expect.objectContaining({ node_id: "rt", field: "value" }));

    const blockedConstTrade: Graph = {
      ...blankGraph(),
      nodes: [
        node("pos", { kind: "positions", unit_ids: ["u1"] }),
        node("r1", {
          ...(route([
            {
              kind: "compare",
              left: formulaOperand(ma5, "均线"),
              comparison: { operator: "gt", threshold: formulaOperand(ma20, "均线"), upper: null },
            },
          ]) as Extract<NodeConfig, { kind: "route" }>),
          show_incomputable: true,
        }),
        node(
          "r2",
          route([
            {
              kind: "compare",
              left: constantOperand(10),
              comparison: { operator: "gt", threshold: constantOperand(5), upper: null },
            },
          ]),
        ),
        node("sell", defaultConfig("trade", "sell")),
      ],
      edges: [
        edge("pos", "r1"),
        edge("r1", "r2", "data", "incomputable", "in"),
        edge("r2", "sell", "data", "rule-1", "in"),
      ],
    };
    expect(validate(blockedConstTrade, formulas)).toContainEqual(
      expect.objectContaining({ node_id: "sell", field: "edges" }),
    );
  });

  it("多输出 FormulaCondition 逐输出校验纯常量：any 含纯常量出口拒绝对规则出口解限，all 含纯常量出口拒绝对兜底出口解限", () => {
    const formulas = [
      { formula_id: "f_real", outputs: [{ name: "值", kind: "number" as const }], text: "值: C;" },
      {
        formula_id: "f_mixed",
        outputs: [
          { name: "A", kind: "number" as const },
          { name: "B", kind: "number" as const },
        ],
        text: "A: C; B: 1;",
      },
    ];
    const realUse = { ...emptyUse(), formula_id: "f_real", outputs: ["值"] };
    const mixedUse = { ...emptyUse(), formula_id: "f_mixed", outputs: ["A", "B"] };
    const buildGraph = (combine: "all" | "any", outPort: "rule-1" | "other"): Graph => ({
      ...blankGraph(),
      nodes: [
        node("pos", { kind: "positions", unit_ids: ["u1"] }),
        node("r1", {
          ...(route([
            {
              kind: "formula",
              use: realUse,
              comparisons: { 值: { operator: "gt", threshold: constantOperand(0), upper: null } },
              combine: "all",
            },
          ]) as Extract<NodeConfig, { kind: "route" }>),
          show_incomputable: true,
        }),
        node(
          "r2",
          route([
            {
              kind: "formula",
              use: mixedUse,
              comparisons: {
                A: { operator: "gt", threshold: constantOperand(0), upper: null },
                B: { operator: "eq", threshold: constantOperand(combine === "any" ? 1 : 2), upper: null },
              },
              combine,
            },
          ]),
        ),
        node("sell", defaultConfig("trade", "sell")),
      ],
      edges: [
        edge("pos", "r1"),
        edge("r1", "r2", "data", "incomputable", "in"),
        edge("r2", "sell", "data", outPort, "in"),
      ],
    });

    expect(validate(buildGraph("any", "rule-1"), formulas)).toContainEqual(
      expect.objectContaining({ node_id: "sell", field: "edges" }),
    );
    expect(validate(buildGraph("any", "other"), formulas)).toEqual([]);

    expect(validate(buildGraph("all", "other"), formulas)).toContainEqual(
      expect.objectContaining({ node_id: "sell", field: "edges" }),
    );
    expect(validate(buildGraph("all", "rule-1"), formulas)).toEqual([]);
  });

  it("按上游能力传递推导名次与得分：逐条件仅有名次、分流/截取保留、集合运算清零、显式重排恢复，并定位失效标量引用", () => {
    const scoreUse = { ...emptyUse(), formula_id: "f_score", outputs: ["分"] };
    const formulas = [{ formula_id: "f_score", outputs: [{ name: "分", kind: "number" as const }] }];
    const sortNode = (id: string, method: "single" | "weighted" | "lexicographic") =>
      node(id, {
        kind: "sort",
        method,
        terms: [{ use: scoreUse, direction: "descending", weight: 1 }],
      });
    const rankCond = {
      kind: "compare" as const,
      left: scalarOperand("rank"),
      comparison: { operator: "le" as const, threshold: constantOperand(2), upper: null },
    };
    const scoreCond = {
      kind: "compare" as const,
      left: scalarOperand("score"),
      comparison: { operator: "ge" as const, threshold: constantOperand(60), upper: null },
    };

    const lexGraph: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        sortNode("sort_lex", "lexicographic"),
        node("take1", { kind: "take", count: 3 }),
        node("rt_rank", route([rankCond])),
        node("rt_score", route([scoreCond])),
      ],
      edges: [
        edge("src", "sort_lex"),
        edge("sort_lex", "take1"),
        edge("take1", "rt_rank"),
        edge("take1", "rt_score"),
      ],
    };
    expect(routeInputCapabilities(lexGraph, "rt_rank")).toEqual({ ranked: true, scored: false, hasStrategyHitCount: true });
    expect(routeInputCapabilities(lexGraph, "rt_score")).toEqual({ ranked: true, scored: false, hasStrategyHitCount: true });
    const lexIssues = validate(lexGraph, formulas);
    expect(lexIssues).toEqual([
      { message: "须有本路径可用的排序依据", field: "value", node_id: "rt_score", port_id: "rule-1" },
    ]);

    const pipeline: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        sortNode("sort1", "weighted"),
        node("rt1", route([rankCond])),
        node("take1", { kind: "take", count: 2 }),
        node("rt2", route([rankCond, scoreCond])),
        node("set1", { kind: "set", operation: "union" }),
        node("rt_after_set", route([rankCond])),
        sortNode("sort2", "single"),
        node("rt_resorted", route([rankCond, scoreCond])),
      ],
      edges: [
        edge("src", "sort1"),
        edge("sort1", "rt1"),
        edge("rt1", "take1", "data", "rule-1", "in"),
        edge("take1", "rt2"),
        edge("rt1", "set1", "data", "rule-1", "in"),
        edge("rt1", "set1", "data", "other", "in"),
        edge("set1", "rt_after_set"),
        edge("set1", "sort2"),
        edge("sort2", "rt_resorted"),
      ],
    };
    expect(routeInputCapabilities(pipeline, "rt1")).toEqual({ ranked: true, scored: true, hasStrategyHitCount: true });
    expect(routeInputCapabilities(pipeline, "rt2")).toEqual({ ranked: true, scored: true, hasStrategyHitCount: true });
    expect(routeInputCapabilities(pipeline, "rt_after_set")).toEqual({ ranked: false, scored: false, hasStrategyHitCount: true });
    expect(routeInputCapabilities(pipeline, "rt_resorted")).toEqual({ ranked: true, scored: true, hasStrategyHitCount: true });
    expect(validate(pipeline, formulas)).toEqual([
      { message: "须有本路径可用的排序依据", field: "value", node_id: "rt_after_set", port_id: "rule-1" },
    ]);

    const nested = {
      kind: "group" as const,
      combine: "all" as const,
      items: [
        rankCond,
        {
          kind: "group" as const,
          combine: "any" as const,
          items: [
            {
              kind: "formula" as const,
              use: scoreUse,
              comparisons: {
                分: { operator: "between" as const, threshold: constantOperand(10), upper: scalarOperand("score") },
              },
              combine: "all" as const,
            },
          ],
        },
      ],
    };
    expect(unavailableScalarsInCondition(nested, true, true)).toEqual([]);
    expect(unavailableScalarsInCondition(nested, true, false)).toEqual(["score"]);
    expect(unavailableScalarsInCondition(nested, false, true)).toEqual(["rank"]);
    expect(unavailableScalarsInCondition(nested, false, false)).toEqual(["rank", "score"]);
    expect(unavailableScalarsLabel(["rank"])).toBe("排序名次");
    expect(unavailableScalarsLabel(["score"])).toBe("排序得分");
    expect(unavailableScalarsLabel(["rank", "score"])).toBe("排序名次、排序得分");
  });

  it("信号输出仅允许以 = 1 / = 0 判断是或否，且禁止作为数值比较的右操作数或区间端点", () => {
    const formulas = [
      {
        formula_id: "limit-status",
        outputs: [
          { name: "收盘涨停", kind: "signal" as const },
          { name: "开盘涨停", kind: "signal" as const },
        ],
      },
      { formula_id: "price", outputs: [{ name: "现价", kind: "number" as const }] },
    ];
    const sigUse = { ...emptyUse(), formula_id: "limit-status", outputs: ["收盘涨停"] };
    const numUse = { ...emptyUse(), formula_id: "price", outputs: ["现价"] };
    const graphWith = (item: Extract<NodeConfig, { kind: "route" }>["rules"][number]["condition"]["items"][number]): Graph => ({
      ...blankGraph(),
      nodes: [
        node("s", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("rt", route([item])),
      ],
      edges: [edge("s", "rt")],
    });

    expect(
      validate(
        graphWith({
          kind: "formula",
          use: sigUse,
          comparisons: { 收盘涨停: { operator: "eq", threshold: constantOperand(1), upper: null } },
          combine: "all",
        }),
        formulas,
      ),
    ).toEqual([]);
    expect(
      validate(
        graphWith({
          kind: "compare",
          left: formulaOperand(sigUse, "收盘涨停"),
          comparison: { operator: "eq", threshold: constantOperand(0), upper: null },
        }),
        formulas,
      ),
    ).toEqual([]);

    expect(
      validate(
        graphWith({
          kind: "formula",
          use: sigUse,
          comparisons: { 收盘涨停: { operator: "gt", threshold: constantOperand(0), upper: null } },
          combine: "all",
        }),
        formulas,
      ),
    ).toContainEqual(expect.objectContaining({ node_id: "rt", field: "comparisons", message: "信号输出仅支持判断是或否" }));
    expect(
      validate(
        graphWith({
          kind: "compare",
          left: formulaOperand(sigUse, "收盘涨停"),
          comparison: { operator: "eq", threshold: constantOperand(2), upper: null },
        }),
        formulas,
      ),
    ).toContainEqual(expect.objectContaining({ node_id: "rt", field: "comparisons", message: "信号输出仅支持判断是或否" }));

    expect(
      validate(
        graphWith({
          kind: "compare",
          left: formulaOperand(numUse, "现价"),
          comparison: { operator: "gt", threshold: formulaOperand(sigUse, "收盘涨停"), upper: null },
        }),
        formulas,
      ),
    ).toContainEqual(
      expect.objectContaining({
        node_id: "rt",
        field: "comparisons",
        message: "信号输出不能作为数值比较的右操作数或区间端点",
      }),
    );
  });

  it("买入节点校验多选单元：拒绝空列表、空项或重复单元，允许同时选择实盘与模拟单元", () => {
    const withUnits = (unit_ids: string[]): Graph => {
      const g = chain();
      g.nodes[4] = node("buy", { ...defaultConfig("trade", "buy"), unit_ids } as NodeConfig);
      return g;
    };
    const formulas = [{ formula_id: "f", outputs: [{ name: "值", kind: "number" as const }] }];
    expect(validate(withUnits(["u-live", "u-sim"]), formulas)).toEqual([]);
    expect(validate(withUnits([]), formulas)).toContainEqual(
      expect.objectContaining({ node_id: "buy", field: "unit_ids" }),
    );
    expect(validate(withUnits(["u-live", "u-live"]), formulas)).toContainEqual(
      expect.objectContaining({ node_id: "buy", field: "unit_ids" }),
    );
    expect(validate(withUnits(["  "]), formulas)).toContainEqual(
      expect.objectContaining({ node_id: "buy", field: "unit_ids" }),
    );
  });

  it("统一股票集合支持指定股票、多来源混合集合与字段级接线约束", () => {
    const formulas = [{ formula_id: "f", outputs: [{ name: "值", kind: "number" as const }] }];
    const hitCond = {
      kind: "compare" as const,
      left: scalarOperand("strategy_hit_count"),
      comparison: { operator: "ge" as const, threshold: constantOperand(2), upper: null },
    };
    const mixed: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("sec", { kind: "securities", securities: [{ market: "SH", code: "600519" }] }),
        node("pos", { kind: "positions", unit_ids: ["u1"] }),
        node("uni", { kind: "set", operation: "union" }),
        node("diff", { kind: "set", operation: "difference" }),
        node("rt_hit", route([hitCond])),
        node("buy", { ...defaultConfig("trade", "buy"), unit_ids: ["u1"] } as NodeConfig),
      ],
      edges: [
        edge("src", "uni", "data", "out", "in"),
        edge("sec", "uni", "data", "out", "in"),
        edge("uni", "diff", "data", "out", "minuend"),
        edge("pos", "diff", "data", "out", "subtrahend"),
        edge("diff", "rt_hit"),
        edge("rt_hit", "buy", "data", "rule-1", "in"),
      ],
    };
    expect(validate(mixed, formulas)).toEqual([]);
    expect(routeInputCapabilities(mixed, "rt_hit")).toEqual({
      ranked: false,
      scored: false,
      hasStrategyHitCount: true,
    });

    const noSourceHit: Graph = {
      ...blankGraph(),
      nodes: [
        node("sec", { kind: "securities", securities: [{ market: "SH", code: "600519" }] }),
        node("rt_hit", route([hitCond])),
      ],
      edges: [edge("sec", "rt_hit")],
    };
    expect(routeInputCapabilities(noSourceHit, "rt_hit").hasStrategyHitCount).toBe(false);
    expect(validate(noSourceHit, formulas)).toContainEqual(
      expect.objectContaining({ node_id: "rt_hit", field: "value" }),
    );

    const badSec: Graph = {
      ...blankGraph(),
      nodes: [
        node("sec_empty", { kind: "securities", securities: [] }),
        node("sec_dup", {
          kind: "securities",
          securities: [
            { market: "SH", code: "600519" },
            { market: "SH", code: "600519" },
          ],
        }),
      ],
      edges: [],
    };
    const secIssues = validate(badSec, formulas);
    expect(secIssues).toContainEqual(expect.objectContaining({ node_id: "sec_empty", field: "securities" }));
    expect(secIssues).toContainEqual(expect.objectContaining({ node_id: "sec_dup", field: "securities" }));

    const sellNoHolding: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("sell", defaultConfig("trade", "sell")),
      ],
      edges: [edge("src", "sell")],
    };
    expect(validate(sellNoHolding, formulas)).toContainEqual(
      expect.objectContaining({ node_id: "sell", field: "edges" }),
    );
  });

  it("仅在存在多个可用输入角色时判定接线有歧义", () => {
    const src = node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" });
    const diff = node("diff", { kind: "set", operation: "difference" });
    const union = node("union", { kind: "set", operation: "union" });
    const outPort = defaultOutputPort(src.config)!;

    const emptyGraph: Graph = { nodes: [src, diff, union], edges: [] };
    expect(compatibleInputPorts(emptyGraph, union, outPort).map((p) => p.port_id)).toEqual(["in"]);
    expect(compatibleInputPorts(emptyGraph, diff, outPort).map((p) => p.port_id)).toEqual(["minuend", "subtrahend"]);

    const minuendTaken: Graph = {
      nodes: [src, diff],
      edges: [edge("src", "diff", "data", "out", "minuend")],
    };
    expect(compatibleInputPorts(minuendTaken, diff, outPort).map((p) => p.port_id)).toEqual(["subtrahend"]);
  });

  it("在线上插入节点会拆分为两段连线并保持原端口语义，克隆节点组保留自定义名称", () => {
    const src = { ...node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }, "早盘来源"), x: 80, y: 120 };
    const buy = { ...node("buy", { ...defaultConfig("trade", "buy"), unit_ids: ["u1"] } as NodeConfig, "主仓买入"), x: 520, y: 120 };
    const e1 = edge("src", "buy", "data", "out", "in");
    const g: Graph = { nodes: [src, buy], edges: [e1] };

    const kinds = insertableKindsForEdge(
      g,
      e1,
      ["trigger", "source", "positions", "securities", "route", "set", "sort", "take", "trade"],
    );
    expect(kinds).toEqual(["route", "set", "sort", "take"]);

    const inserted = insertNodeOnEdge(g, e1.edge_id, defaultConfig("take"));
    expect(inserted).not.toBeNull();
    expect(inserted!.graph.nodes).toHaveLength(3);
    expect(inserted!.graph.edges).toHaveLength(2);
    expect(inserted!.graph.edges.some((e) => e.edge_id === e1.edge_id)).toBe(false);
    expect(inserted!.graph.edges).toContainEqual(
      expect.objectContaining({
        source_node_id: "src",
        source_port_id: "out",
        target_node_id: inserted!.nodeId,
        target_port_id: "in",
        kind: "data",
      }),
    );
    expect(inserted!.graph.edges).toContainEqual(
      expect.objectContaining({
        source_node_id: inserted!.nodeId,
        source_port_id: "out",
        target_node_id: "buy",
        target_port_id: "in",
        kind: "data",
      }),
    );

    const cloned = cloneSubgraph(inserted!.graph, ["src", inserted!.nodeId], { dx: 0, dy: 160 });
    expect(cloned.newIds).toHaveLength(2);
    const clonedSrc = cloned.graph.nodes.find((n) => cloned.newIds.includes(n.node_id) && n.config.kind === "source");
    expect(clonedSrc?.name).toBe("早盘来源");
  });

  it("克隆子图时只重映射组内计算字段来源", () => {
    const first = node("first", {
      kind: "compute",
      fields: [{ kind: "field", name: "value", unit: "number", value: constantOperand(1) }],
    });
    const second = node("second", {
      kind: "compute",
      fields: [
        {
          kind: "field",
          name: "internal",
          unit: "number",
          value: fieldRefOperand("computed", "value", { source_node_id: "first" }),
        },
        {
          kind: "field",
          name: "external",
          unit: "number",
          value: fieldRefOperand("computed", "value", { source_node_id: "outside" }),
        },
      ],
    });

    const cloned = cloneSubgraph({ nodes: [first, second], edges: [edge("first", "second")] }, ["first", "second"], {
      dx: 100,
      dy: 100,
    });
    const clonedSecond = cloned.graph.nodes.find((item) => item.node_id === cloned.newIds[1])!;
    expect(clonedSecond.config).toMatchObject({
      fields: [{ value: { source_node_id: cloned.newIds[0] } }, { value: { source_node_id: "outside" } }],
    });
  });
});
