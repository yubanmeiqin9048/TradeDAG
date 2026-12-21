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
  insertNodeOnEdge,
  insertableKindsForEdge,
  nodePorts,
  reachableNodes,
  routeInputCapabilities,
  scalarOperand,
  type DraftNode,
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
  show_incomputable,
  unit_ids: [],
  rules: [{ port_id, name, condition: { kind: "group", combine, items }, custom_name: false, pass_mode: "every_match" as const }],
});

describe("工作流图端口、连线与布局纯逻辑", () => {
  it("条件分流声明规则、兜底与不可计算出口", () => {
    const def = defaultConfig("route", "exclusive");
    expect(nodePorts(def).map((p) => [p.port_id, p.label, p.direction])).toEqual([
      ["in", "输入", "in"],
      ["rule-1", "满足", "out"],
      ["other", "其他", "out"],
      ["incomputable", "不可计算", "out"],
    ]);
  });

  it("不可计算出口阻止直接或经排序绕行连接交易节点", () => {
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

    const baseOpen: Graph = {
      nodes: [pos, node("r1", route([cond("ma60")], "all", "rule-1", "满足", true)), sell],
      edges: [edge("pos", "r1")],
    };
    expect(canConnectPorts(baseOpen, "r1", "incomputable", "sell", "in")).toMatchObject({ ok: false });

    const viaSortBase: Graph = {
      nodes: [pos, node("r1", route([cond("ma60")], "all", "rule-1", "满足", true)), sortNode, sell],
      edges: [edge("pos", "r1"), edge("r1", "sort", "data", "incomputable", "in")],
    };
    expect(canConnectPorts(viaSortBase, "sort", "out", "sell", "in")).toMatchObject({ ok: false });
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

  it("可达性与交易路径判断准确识别纯选股路径与含交易路径", () => {
    const config = defaultConfig("trigger");
    const pureSelectionGraph: Graph = {
      nodes: [
        node("入口", config),
        node("来源", { kind: "source", plugin_id: "niulai", strategy_id: "s" }),
        node("截取", { kind: "take", count: 5 }),
      ],
      edges: [edge("入口", "来源", "start"), edge("来源", "截取")],
    };
    expect([...reachableNodes(pureSelectionGraph, ["入口"])]).toEqual(["入口", "来源", "截取"]);
    expect(entryHasTradePath(pureSelectionGraph, "入口")).toBe(false);

    const tradeGraph: Graph = {
      nodes: [...pureSelectionGraph.nodes, node("买入", defaultConfig("trade", "buy"))],
      edges: [...pureSelectionGraph.edges, edge("截取", "买入")],
    };
    expect(entryHasTradePath(tradeGraph, "入口")).toBe(true);

    const wrongKindGraph: Graph = {
      nodes: [
        node("entry", defaultConfig("trigger")),
        node("a", { kind: "source", plugin_id: "niulai", strategy_id: "first" }),
        node("join", { kind: "set", operation: "union" }),
      ],
      edges: [edge("entry", "a"), edge("entry", "join", "start"), edge("a", "join")],
    };
    expect([...reachableNodes(wrongKindGraph, ["entry"])]).toEqual(["entry"]);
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

  it("支持同一分流节点的多出口连入同一集合运算并完成自动排版", () => {
    const rule = (port_id: string, name: string, threshold: number) => ({
      port_id,
      name,
      custom_name: false,
      pass_mode: "every_match" as const,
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
          show_incomputable: true,
          unit_ids: [],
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

    expect(canConnectPorts(baseGraph, "r1", "other", "diff", "subtrahend")).toEqual({ ok: true, kind: "data" });
    expect(canConnectPorts(baseGraph, "r1", "tier-20", "u", "in").ok).toBe(false);
    const laid = autoLayoutGraph(baseGraph);
    const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));
    expect(byId.get("u")!.x).toBeGreaterThan(byId.get("r1")!.x);
    expect(byId.get("diff")!.x).toBeGreaterThan(byId.get("r1")!.x);
    expect(byId.get("buy")!.x).toBeGreaterThan(byId.get("u_mixed")!.x);
  });

  it("按上游能力传递推导名次、得分与来源策略命中数，并识别失效标量引用", () => {
    const scoreUse = { ...emptyUse(), formula_id: "f_score", outputs: ["分"] };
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

    const noSourceHit: Graph = {
      ...blankGraph(),
      nodes: [
        node("sec", { kind: "securities", securities: [{ market: "SH", code: "600519" }] }),
        node("rt_hit", route([rankCond])),
      ],
      edges: [edge("sec", "rt_hit")],
    };
    expect(routeInputCapabilities(noSourceHit, "rt_hit").hasStrategyHitCount).toBe(false);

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
