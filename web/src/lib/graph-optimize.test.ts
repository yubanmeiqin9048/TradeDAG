// @vitest-environment node
import {
  blankGraph,
  constantOperand,
  defaultConfig,
  emptyUse,
  validate,
  type Comparison,
  type DraftNode,
  type Edge,
  type FormulaCondition,
  type Graph,
  type NodeConfig,
} from "./graph";
import { optimizeGraphWiring } from "./graph-optimize";

const node = (node_id: string, config: NodeConfig, enabled = true): DraftNode => ({
  node_id,
  x: 0,
  y: 0,
  enabled,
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

function formulaCond(formulaId: string, output: string, comparison: Comparison, n = 10): FormulaCondition {
  return {
    kind: "formula",
    combine: "all",
    use: {
      ...emptyUse(),
      formula_id: formulaId,
      outputs: [output],
      parameters: { N: n },
    },
    comparisons: { [output]: comparison },
  };
}

function weightedSortConfig(): NodeConfig {
  return {
    kind: "sort",
    method: "weighted",
    terms: [
      {
        direction: "descending",
        weight: 1,
        use: { ...emptyUse(), formula_id: "builtin-turnover-surge", outputs: ["倍数"], parameters: { N: 5 } },
      },
      {
        direction: "ascending",
        weight: 1,
        use: { ...emptyUse(), formula_id: "builtin-n-day-change", outputs: ["涨幅"], parameters: { N: 10 } },
      },
    ],
  };
}

function routeNode(conditions: FormulaCondition[], combine: "all" | "any" = "all"): Extract<NodeConfig, { kind: "route" }> {
  return {
    kind: "route",
    match_mode: "exclusive",
    show_other: true,
    show_incomputable: false,
    rules: [{ port_id: "rule-1", name: "满足", condition: { kind: "group", combine, items: conditions }, custom_name: false }],
  };
}

function excludeBoardFilter(): NodeConfig {
  return routeNode([
    {
      kind: "formula",
      combine: "all",
      use: { ...emptyUse(), formula_id: "builtin-exclude-board", outputs: [], parameters: { GEM: 1, MAIN: 0, STAR: 1 } },
      comparisons: {},
    },
  ]);
}

describe("工作流连线优化 optimizeGraphWiring", () => {
  const threshold = (value: number) => formulaCond("change", "涨幅", {
    operator: "ge", threshold: constantOperand(value), upper: null,
  });

  it("独立匹配化简同一公式的重复判断，保留模式和出口设置", () => {
    const config = routeNode([threshold(3), threshold(5)]);
    config.match_mode = "independent";
    config.show_other = false;
    config.show_incomputable = true;
    config.rules[0]!.port_id = "stable";
    const graph = {
      ...blankGraph(),
      nodes: [node("src", defaultConfig("source")), node("route", config)],
      edges: [edge("src", "route")],
    };
    const result = optimizeGraphWiring(graph);
    expect(result.conditionsReduced).toBe(1);
    expect(result.graph.nodes.find((item) => item.node_id === "route")?.config).toMatchObject({
      match_mode: "independent", show_other: false, show_incomputable: true,
      rules: [{ port_id: "stable", condition: { items: [threshold(5)] } }],
    });
    expect(optimizeGraphWiring(result.graph).changed).toBe(false);
  });

  it("不合并两个禁用节点，也不覆盖不同的出口名称、显示设置或匹配模式", () => {
    const config = routeNode([threshold(3)]);
    const variants: NodeConfig[] = [
      { ...config, show_other: false }, { ...config, show_incomputable: true },
      { ...config, match_mode: "independent" },
      { ...config, rules: [{ ...config.rules[0]!, name: "策略甲", custom_name: true }] },
    ];
    for (const variant of [...variants, config]) {
      const enabled = variant !== config;
      const graph = {
        ...blankGraph(),
        nodes: [node("src", defaultConfig("source")), node("a", config, enabled), node("b", variant, enabled)],
        edges: [edge("src", "a"), edge("src", "b")],
      };
      expect(optimizeGraphWiring(graph).graph).toBe(graph);
    }
  });

  it("合并相同的多路独立分流时按端口统计连线，保留不同出口的下游", () => {
    const config = routeNode([threshold(3)]);
    config.match_mode = "independent";
    config.rules.push({ ...routeNode([threshold(5)]).rules[0]!, port_id: "second", name: "第二路" });
    const graph = {
      ...blankGraph(),
      nodes: [node("src", defaultConfig("source")), node("a", config), node("b", config),
        node("set", { kind: "set", operation: "union" })],
      edges: [edge("src", "a"), edge("src", "b"), edge("a", "set", "data", "rule-1"), edge("b", "set", "data", "second")],
    };
    const result = optimizeGraphWiring(graph);
    expect(result.edgesChanged).toBe(3);
    expect(result.graph.edges.filter((item) => item.target_node_id === "set").map((item) => item.source_port_id))
      .toEqual(["rule-1", "second"]);
  });

  it("同一输出的更严阈值不能提前跳过中间的行情请求", () => {
    const threshold = (value: number) => ({ operator: "gt" as const, threshold: constantOperand(value), upper: null });
    const original = routeNode([
      formulaCond("signal", "值", threshold(0)),
      formulaCond("history", "均线", threshold(1)),
      formulaCond("signal", "值", threshold(5)),
    ]);
    const graph: Graph = {
      ...blankGraph(),
      nodes: [node("src", defaultConfig("source")), node("route", original)],
      edges: [edge("src", "route")],
    };
    expect(optimizeGraphWiring(graph).graph.nodes.find((item) => item.node_id === "route")?.config).toEqual(original);
  });

  it("保留短路判断的条件顺序和多输出顺序", () => {
    const comparison = { operator: "ge" as const, threshold: constantOperand(1), upper: null };
    const cheap = formulaCond("false", "信号", comparison);
    const costly = formulaCond("history", "均线", comparison);
    const multi = (outputs: string[]): FormulaCondition => ({
      ...cheap,
      use: { ...cheap.use, formula_id: "multi", outputs },
      comparisons: { 信号: comparison, 均线: comparison },
    });
    const graph: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "source", strategy_id: "s" }),
        node("first", routeNode([cheap, costly])),
        node("second", routeNode([costly, cheap])),
        node("third", routeNode([multi(["信号", "均线"])])),
        node("fourth", routeNode([multi(["均线", "信号"])])),
      ],
      edges: ["first", "second", "third", "fourth"].map((id) => edge("src", id)),
    };
    expect(optimizeGraphWiring(graph).graph.nodes.map((item) => item.config)).toEqual(graph.nodes.map((item) => item.config));
  });

  it("合并双因子变体中的重复分支，保留并行阈值、各自加权排序与幂等性", () => {
    const chg10 = formulaCond("builtin-n-day-change", "涨幅", { operator: "ge", threshold: constantOperand(-10), upper: null }, 10);
    const chg5 = formulaCond("builtin-n-day-change", "涨幅", { operator: "ge", threshold: constantOperand(-5), upper: null }, 10);
    const vol12 = formulaCond("builtin-previous-volume-ratio", "量比", { operator: "ge", threshold: constantOperand(1.2), upper: null }, 5);

    const buyCfg = defaultConfig("buy") as Extract<NodeConfig, { kind: "buy" }>;
    buyCfg.unit_id = "u1";

    // 5 条平铺变体（人工直接复制粘贴出来的写法）：
    // B0: Source -> Sort0 -> Take0 -> Excl0
    // B1: Source -> F(涨幅>=-10) -> Sort1 -> Take1 -> Excl1 -> Buy
    // B2: Source -> F(涨幅>=-10) -> F(量比>=1.2) -> Sort2 -> Take2 -> Excl2
    // B3: Source -> F(涨幅>=-5) -> Sort3 -> Take3 -> Excl3
    // B4: Source -> F(涨幅>=-5) -> F(量比>=1.2) -> Sort4 -> Take4 -> Excl4
    const g: Graph = {
      ...blankGraph(),
      nodes: [
        node("trg", { ...defaultConfig("trigger"), name: "买入入口" } as NodeConfig),
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "auction_alpha" }),

        node("sort0", weightedSortConfig()),
        node("take0", { kind: "take", count: 2 }),
        node("excl0", excludeBoardFilter()),

        node("f1", routeNode([chg10])),
        node("sort1", weightedSortConfig()),
        node("take1", { kind: "take", count: 2 }),
        node("excl1", excludeBoardFilter()),
        node("buy", buyCfg),

        node("f2a", routeNode([chg10])),
        node("f2b", routeNode([vol12])),
        node("sort2", weightedSortConfig()),
        node("take2", { kind: "take", count: 2 }),
        node("excl2", excludeBoardFilter()),

        node("f3", routeNode([chg5])),
        node("sort3", weightedSortConfig()),
        node("take3", { kind: "take", count: 2 }),
        node("excl3", excludeBoardFilter()),

        node("f4a", routeNode([chg5])),
        node("f4b", routeNode([vol12])),
        node("sort4", weightedSortConfig()),
        node("take4", { kind: "take", count: 2 }),
        node("excl4", excludeBoardFilter()),
      ],
      edges: [
        edge("trg", "src", "start"),

        edge("src", "sort0"),
        edge("sort0", "take0"),
        edge("take0", "excl0"),

        edge("src", "f1"),
        edge("f1", "sort1", "data", "rule-1", "in"),
        edge("sort1", "take1"),
        edge("take1", "excl1"),
        edge("excl1", "buy", "data", "rule-1", "in"),

        edge("src", "f2a"),
        edge("f2a", "f2b", "data", "rule-1", "in"),
        edge("f2b", "sort2", "data", "rule-1", "in"),
        edge("sort2", "take2"),
        edge("take2", "excl2"),

        edge("src", "f3"),
        edge("f3", "sort3", "data", "rule-1", "in"),
        edge("sort3", "take3"),
        edge("take3", "excl3"),

        edge("src", "f4a"),
        edge("f4a", "f4b", "data", "rule-1", "in"),
        edge("f4b", "sort4", "data", "rule-1", "in"),
        edge("sort4", "take4"),
        edge("take4", "excl4"),
      ],
    };

    const res = optimizeGraphWiring(g);
    expect(res.changed).toBe(true);
    expect(validate(res.graph)).toEqual([]);

    // 原本前端筛选区有 6 个筛选节点（f1, f2a, f2b, f3, f4a, f4b），优化后只剩 4 个，减少 2 个节点
    expect(res.nodesRemoved).toBe(2);
    // 5 条加权排序节点必须全部保留（加权归一化与筛选不可交换）
    expect(res.graph.nodes.filter((n) => n.config.kind === "sort")).toHaveLength(5);
    expect(res.graph.nodes.filter((n) => n.config.kind === "buy")).toHaveLength(1);

    // 涨幅 >= -5% 应当串联在 涨幅 >= -10% 下游，而不是直接从 src 分叉
    const srcChildren = res.graph.edges
      .filter((e) => e.kind === "data" && e.source_node_id === "src")
      .map((e) => e.target_node_id);
    expect(srcChildren.sort()).toEqual(["f1", "f3", "sort0"]);

    // 幂等：再优化一次不再产生变化
    const res2 = optimizeGraphWiring(res.graph);
    expect(res2.changed).toBe(false);
  });

  it("自动抽取多分支共享筛选条件，并串联同公式区间包含链", () => {
    const chg10 = formulaCond("builtin-n-day-change", "涨幅", { operator: "ge", threshold: constantOperand(-10), upper: null }, 10);
    const turn2 = formulaCond("builtin-turnover", "换手", { operator: "ge", threshold: constantOperand(2), upper: null }, 5);
    const vol12 = formulaCond("builtin-volume-ratio", "量比", { operator: "ge", threshold: constantOperand(1.2), upper: null }, 5);
    const vol15 = formulaCond("builtin-volume-ratio", "量比", { operator: "ge", threshold: constantOperand(1.5), upper: null }, 5);
    const pe50 = formulaCond("builtin-pe", "市盈率", { operator: "le", threshold: constantOperand(50), upper: null }, 1);

    const g: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("b1", routeNode([chg10, turn2, vol12])),
        node("b2", routeNode([chg10, turn2, vol15])),
        node("b3", routeNode([chg10, turn2, pe50])),
        node("t1", { kind: "take", count: 2 }),
        node("t2", { kind: "take", count: 2 }),
        node("t3", { kind: "take", count: 2 }),
      ],
      edges: [
        edge("src", "b1"),
        edge("src", "b2"),
        edge("src", "b3"),
        edge("b1", "t1", "data", "rule-1", "in"),
        edge("b2", "t2", "data", "rule-1", "in"),
        edge("b3", "t3", "data", "rule-1", "in"),
      ],
    };

    const res = optimizeGraphWiring(g);
    expect(res.changed).toBe(true);
    expect(validate(res.graph)).toEqual([]);
    // 原本 3 个筛选节点共 9 条条件；抽取共享 (涨幅>=-10 ∧ 换手>=2) 后，总条件数降为 2+1+1+1 = 5
    expect(res.sharedFiltersCreated).toBe(1);
    expect(res.conditionsReduced).toBe(4);
    // src 下游只剩 1 个共享筛选节点
    const srcOut = res.graph.edges.filter((e) => e.source_node_id === "src");
    expect(srcOut).toHaveLength(1);
    // 幂等
    expect(optimizeGraphWiring(res.graph).changed).toBe(false);
  });

  it("消除链内被上游蕴含的冗余筛选节点", () => {
    const chg5 = formulaCond("builtin-n-day-change", "涨幅", { operator: "ge", threshold: constantOperand(-5), upper: null }, 10);
    const chg10 = formulaCond("builtin-n-day-change", "涨幅", { operator: "ge", threshold: constantOperand(-10), upper: null }, 10);

    const g: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("f1", routeNode([chg5])),
        node("f2", routeNode([chg10])),
        node("take", { kind: "take", count: 2 }),
      ],
      edges: [edge("src", "f1"), edge("f1", "f2", "data", "rule-1", "in"), edge("f2", "take", "data", "rule-1", "in")],
    };

    const res = optimizeGraphWiring(g);
    expect(res.changed).toBe(true);
    expect(validate(res.graph)).toEqual([]);
    expect(res.nodesRemoved).toBe(1);
    expect(res.graph.nodes.filter((n) => n.config.kind === "route")).toHaveLength(1);
  });

  it("合并同入口下重复的 来源→排序→截取 前缀，同时保留各自独立的买入终点", () => {
    const buy1 = defaultConfig("buy") as Extract<NodeConfig, { kind: "buy" }>;
    buy1.unit_id = "u1";
    const buy2 = defaultConfig("buy") as Extract<NodeConfig, { kind: "buy" }>;
    buy2.unit_id = "u2";

    const g: Graph = {
      ...blankGraph(),
      nodes: [
        node("trg", { ...defaultConfig("trigger"), name: "早盘" } as NodeConfig),
        node("src1", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("src2", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("sort1", weightedSortConfig()),
        node("sort2", weightedSortConfig()),
        node("take1", { kind: "take", count: 3 }),
        node("take2", { kind: "take", count: 3 }),
        node("buy1", buy1),
        node("buy2", buy2),
      ],
      edges: [
        edge("trg", "src1", "start"),
        edge("trg", "src2", "start"),
        edge("src1", "sort1"),
        edge("sort1", "take1"),
        edge("take1", "buy1"),
        edge("src2", "sort2"),
        edge("sort2", "take2"),
        edge("take2", "buy2"),
      ],
    };

    const res = optimizeGraphWiring(g);
    expect(res.changed).toBe(true);
    expect(validate(res.graph)).toEqual([]);
    expect(res.nodesRemoved).toBe(3);
    expect(res.graph.nodes.filter((n) => n.config.kind === "buy")).toHaveLength(2);
    expect(res.graph.nodes.filter((n) => n.config.kind === "take")).toHaveLength(1);
  });

  it("严守语义边界：不合并不同入口的起点、不合并禁用节点、带环图安全跳过", () => {
    // 1. 不同触发入口的同配置起点不可合并（否则入口覆盖范围串线）
    const crossEntry: Graph = {
      ...blankGraph(),
      nodes: [
        node("t1", { ...defaultConfig("trigger"), name: "入口A" } as NodeConfig),
        node("t2", { ...defaultConfig("trigger"), name: "入口B" } as NodeConfig),
        node("s1", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("s2", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
      ],
      edges: [edge("t1", "s1", "start"), edge("t2", "s2", "start")],
    };
    expect(optimizeGraphWiring(crossEntry).changed).toBe(false);

    // 2. 启用与禁用节点不可合并
    const chg10 = formulaCond("builtin-n-day-change", "涨幅", { operator: "ge", threshold: constantOperand(-10), upper: null }, 10);
    const disabledMix: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("f_on", routeNode([chg10]), true),
        node("f_off", routeNode([chg10]), false),
      ],
      edges: [edge("src", "f_on"), edge("src", "f_off")],
    };
    expect(optimizeGraphWiring(disabledMix).changed).toBe(false);

    // 3. 带环图安全返回不卡死
    const cyclic: Graph = {
      ...blankGraph(),
      nodes: [
        node("a", { kind: "take", count: 1 }),
        node("b", { kind: "take", count: 1 }),
      ],
      edges: [edge("a", "b"), edge("b", "a")],
    };
    expect(optimizeGraphWiring(cyclic).changed).toBe(false);
  });

  it("合并上游筛选节点时保留差集节点的 minuend 与 subtrahend 端口角色", () => {
    const chg10 = formulaCond("builtin-n-day-change", "涨幅", { operator: "ge", threshold: constantOperand(-10), upper: null }, 10);
    const vol12 = formulaCond("builtin-volume-ratio", "量比", { operator: "ge", threshold: constantOperand(1.2), upper: null }, 5);

    const g: Graph = {
      ...blankGraph(),
      nodes: [
        node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("f1", routeNode([chg10])),
        node("f2", routeNode([chg10])),
        node("f3", routeNode([vol12])),
        node("diff", { kind: "set", operation: "difference" }),
      ],
      edges: [
        edge("src", "f1"),
        edge("src", "f2"),
        edge("src", "f3"),
        edge("f2", "diff", "data", "rule-1", "minuend"),
        edge("f3", "diff", "data", "rule-1", "subtrahend"),
      ],
    };

    const res = optimizeGraphWiring(g);
    expect(res.changed).toBe(true);
    expect(validate(res.graph)).toEqual([]);
    const diffEdges = res.graph.edges.filter((e) => e.target_node_id === "diff");
    expect(diffEdges).toContainEqual(
      expect.objectContaining({ source_node_id: "f1", source_port_id: "rule-1", target_port_id: "minuend" }),
    );
    expect(diffEdges).toContainEqual(
      expect.objectContaining({ source_node_id: "f3", source_port_id: "rule-1", target_port_id: "subtrahend" }),
    );
  });
});
