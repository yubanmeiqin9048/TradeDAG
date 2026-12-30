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
  entryHasTradePath,
  extractRunBranches,
  fieldRefOperand,
  formulaOperand,
  hasNodeCollisions,
  insertNodeOnEdge,
  insertableKindsForEdge,
  isRouteSpecialExitVisible,
  nodeHeight,
  nodePorts,
  nodeWidth,
  reachableNodes,
  reconnectEdge,
  resolveNodeCollisions,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_NODE_W,
  ROUTE_OTHER_PORT_ID,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeConfig,
} from "./graph";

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

  it("即时结构连线校验拒不存在端口、方向或类型不符、循环与超限，并允许同对节点不同端口多连", () => {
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
    expect(byId.get("s1")!.x - byId.get("pos")!.x).toBe(328);
    expect(byId.get("sell")!.x - byId.get("s1")!.x).toBe(368);

    const measured = new Map([
      ["pos", { width: 260, height: 110 }],
      ["s1", { width: 296, height: 220 }],
    ]);
    const laidWithMeasured = autoLayoutGraph(g, measured);
    const measuredById = new Map(laidWithMeasured.nodes.map((n) => [n.node_id, n]));
    expect(measuredById.get("s1")!.x - measuredById.get("pos")!.x).toBe(352);
    expect(measuredById.get("sell")!.x - measuredById.get("s1")!.x).toBe(384);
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
            kind: "compare" as const,
            left: formulaOperand(
              {
                formula_id: "ma",
                outputs: ["值"],
                parameters: {},
                inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 5 },
              },
              "值",
            ),
            comparison: { operator: "ge" as const, threshold: constantOperand(threshold), upper: null },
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

  it("resolveNodeCollisions 保序消解密集多分支节点碰撞并联动对齐水平泳道，零命中隐藏出口不虚撑卡高", () => {
    const rawCfg = defaultConfig("route", "independent");
    if (rawCfg.kind !== "route") throw new Error("expected route config");
    const routeCfg = rawCfg;
    expect(nodeWidth({ config: routeCfg })).toBe(ROUTE_NODE_W);
    expect(
      isRouteSpecialExitVisible(routeCfg, "r0", [], ROUTE_OTHER_PORT_ID, { otherActive: false }),
    ).toBe(false);
    expect(
      isRouteSpecialExitVisible(routeCfg, "r0", [], ROUTE_OTHER_PORT_ID, { otherActive: true }),
    ).toBe(true);
    expect(
      isRouteSpecialExitVisible(routeCfg, "r0", [], ROUTE_INCOMPUTABLE_PORT_ID, {
        incomputableActive: false,
      }),
    ).toBe(false);
    expect(
      isRouteSpecialExitVisible(routeCfg, "r0", [], ROUTE_INCOMPUTABLE_PORT_ID, {
        incomputableActive: true,
      }),
    ).toBe(true);
    expect(
      nodeHeight({ node_id: "r0", config: routeCfg }, [], {
        editable: false,
        routeActivity: { otherActive: false, incomputableActive: false },
      }),
    ).toBeLessThan(
      nodeHeight({ node_id: "r0", config: routeCfg }, [], {
        editable: false,
        routeActivity: { otherActive: true, incomputableActive: true },
      }),
    );

    const crampedNodes: DraftNode[] = [
      { ...node("calc", defaultConfig("compute")), x: 80, y: 80 },
      { ...node("r-main", routeCfg), x: 300, y: 80 },
      ...[0, 1, 2, 3, 4].map((idx) => ({
        ...node(`sort-${idx}`, defaultConfig("sort")),
        x: 560,
        y: 80 + idx * 84,
      })),
      ...[0, 1, 2, 3, 4].map((idx) => ({
        ...node(`board-${idx}`, defaultConfig("route")),
        x: 800,
        y: 80 + idx * 84,
      })),
      { ...node("buy-top", defaultConfig("trade", "buy")), x: 1056, y: 80 },
      { ...node("watch-bot", defaultConfig("route")), x: 1056, y: 80 + 4 * 84 },
    ];
    const crampedEdges: Edge[] = [
      edge("calc", "r-main"),
      ...[0, 1, 2, 3, 4].flatMap((idx) => [
        edge("r-main", `sort-${idx}`, "data", "rule-1", "in"),
        edge(`sort-${idx}`, `board-${idx}`),
      ]),
      edge("board-0", "buy-top", "data", "rule-1", "in"),
      edge("board-4", "watch-bot", "data", "rule-1", "in"),
    ];

    const measured = new Map<string, { width: number; height: number }>(
      crampedNodes.map((n) => [
        n.node_id,
        {
          width: nodeWidth(n),
          height: n.config.kind === "route" ? 136 : 96,
        },
      ]),
    );

    expect(hasNodeCollisions(crampedNodes, measured, { edges: crampedEdges })).toBe(true);
    const resolved = resolveNodeCollisions(crampedNodes, measured, { edges: crampedEdges });
    const afterNodes = crampedNodes.map((n) => ({ ...n, ...(resolved.get(n.node_id) ?? {}) }));
    expect(hasNodeCollisions(afterNodes, measured, { edges: crampedEdges })).toBe(false);

    for (let idx = 0; idx < 4; idx += 1) {
      expect(resolved.get(`board-${idx}`)!.y).toBeLessThan(resolved.get(`board-${idx + 1}`)!.y);
    }
    expect(resolved.get("watch-bot")!.y).toBe(resolved.get("board-4")!.y);
  });

  it("reconnectEdge 支持在单输入上限端口换绑上游连线并阻止成环", () => {
    const g: Graph = {
      nodes: [
        node("s1", { kind: "source", plugin_id: "niulai", strategy_id: "s1" }),
        node("s2", { kind: "source", plugin_id: "niulai", strategy_id: "s2" }),
        node("tk", { kind: "take", count: 3 }),
      ],
      edges: [edge("s1", "tk", "data", "out", "in")],
    };
    const oldId = g.edges[0]!.edge_id;
    const ok = reconnectEdge(g, oldId, {
      from: "s2",
      fromPort: "out",
      to: "tk",
      toPort: "in",
    });
    expect(ok.ok).toBe(true);
    if (ok.ok) {
      expect(ok.graph.edges).toHaveLength(1);
      expect(ok.edge.source_node_id).toBe("s2");
    }

    const cycle = reconnectEdge(g, oldId, {
      from: "tk",
      fromPort: "out",
      to: "tk",
      toPort: "in",
    });
    expect(cycle.ok).toBe(false);
  });

  it("position_limit 节点的 start 与 in 端口严格互斥，已连其一时拒绝连另一端口", () => {
    const trg = node("trg", defaultConfig("trigger"));
    const src = node("src", { kind: "source", plugin_id: "niulai", strategy_id: "s1" });
    const pos = node("pos", defaultConfig("position_limit"));

    const empty: Graph = { nodes: [trg, src, pos], edges: [] };
    expect(canConnectPorts(empty, "trg", "start", "pos", "start")).toEqual({ ok: true, kind: "start" });
    expect(canConnectPorts(empty, "src", "out", "pos", "in")).toEqual({ ok: true, kind: "data" });

    const withStart: Graph = {
      nodes: [trg, src, pos],
      edges: [edge("trg", "pos", "start", "start", "start")],
    };
    const blockedIn = canConnectPorts(withStart, "src", "out", "pos", "in");
    expect(blockedIn.ok).toBe(false);
    if (!blockedIn.ok) expect(blockedIn.reason).toContain("二选一");

    const withIn: Graph = {
      nodes: [trg, src, pos],
      edges: [edge("src", "pos", "data", "out", "in")],
    };
    const blockedStart = canConnectPorts(withIn, "trg", "start", "pos", "start");
    expect(blockedStart.ok).toBe(false);
    if (!blockedStart.ok) expect(blockedStart.reason).toContain("二选一");
  });
});
