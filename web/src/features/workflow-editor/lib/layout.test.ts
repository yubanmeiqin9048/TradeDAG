// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  autoLayoutGraph,
  defaultConfig,
  hasNodeCollisions,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeConfig,
} from "./graph";

function node(id: string, config: NodeConfig, x = 0, y = 0): DraftNode {
  return { node_id: id, x, y, enabled: true, name: "", config };
}

function edge(
  from: string,
  to: string,
  kind: "start" | "data" = "data",
  fromPort?: string,
  toPort?: string,
): Edge {
  return {
    edge_id: `${from}-${to}-${fromPort ?? ""}-${toPort ?? ""}`,
    kind,
    source_node_id: from,
    source_port_id: fromPort ?? (kind === "start" ? "start" : "out"),
    target_node_id: to,
    target_port_id: toPort ?? (kind === "start" ? "start" : "in"),
  };
}

describe("upgraded Sugiyama autoLayoutGraph", () => {
  it("多出口条件分流按端口从上到下排序下游，不交叉且消除高卡片右侧的垂直大空洞", () => {
    const baseRoute = defaultConfig("route", "exclusive");
    if (baseRoute.kind !== "route") throw new Error("expected route");
    const r0 = baseRoute.rules[0]!;
    const routeConfig: NodeConfig = {
      ...baseRoute,
      show_other: true,
      rules: [
        { ...r0, port_id: "r-1", name: "强龙" },
        { ...r0, port_id: "r-2", name: "低吸" },
        { ...r0, port_id: "r-3", name: "观察" },
      ],
    };

    const g: Graph = {
      nodes: [
        node("trg", defaultConfig("trigger"), 0, 0),
        node("src", { kind: "source", plugin_id: "p", strategy_id: "s1" }, 100, 0),
        node("rt", routeConfig, 200, 0),
        // 故意倒序摆放初始 Y，验证端口感知排序自动解交叉
        node("t-other", defaultConfig("trade", "buy"), 500, 0),
        node("t-3", defaultConfig("trade", "buy"), 500, 120),
        node("t-2", defaultConfig("trade", "sell"), 500, 240),
        node("t-1", defaultConfig("trade", "buy"), 500, 360),
      ],
      edges: [
        edge("trg", "src", "start"),
        edge("src", "rt"),
        edge("rt", "t-1", "data", "r-1", "in"),
        edge("rt", "t-2", "data", "r-2", "in"),
        edge("rt", "t-3", "data", "r-3", "in"),
        edge("rt", "t-other", "data", "other", "in"),
      ],
    };

    const laid = autoLayoutGraph(g);
    const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));

    expect(byId.get("t-1")!.y).toBeLessThan(byId.get("t-2")!.y);
    expect(byId.get("t-2")!.y).toBeLessThan(byId.get("t-3")!.y);
    expect(byId.get("t-3")!.y).toBeLessThan(byId.get("t-other")!.y);

    // 连续像素排版：右侧矮卡片紧密排列，不再被左侧 290px+ 的分流卡撑出大空洞
    expect(byId.get("t-2")!.y - byId.get("t-1")!.y).toBeLessThanOrEqual(136);
    expect(byId.get("t-3")!.y - byId.get("t-2")!.y).toBeLessThanOrEqual(136);
    expect(byId.get("t-other")!.y - byId.get("t-3")!.y).toBeLessThanOrEqual(136);

    // 分流节点本身居中在 4 个下游分支的纵向区间内
    const rtY = byId.get("rt")!.y;
    expect(rtY).toBeGreaterThan(byId.get("t-1")!.y);
    expect(rtY).toBeLessThan(byId.get("t-other")!.y);

    expect(hasNodeCollisions(laid.nodes, undefined, { edges: laid.edges, editable: true })).toBe(false);
    for (const n of laid.nodes) {
      expect(n.x % 8).toBe(0);
      expect(n.y % 8).toBe(0);
    }
  });

  it("多输入集合差集节点自动按 minuend 在上、subtrahend 在下解交叉并居中对齐", () => {
    const g: Graph = {
      nodes: [
        // 故意让 subtrahend 源在上方、minuend 源在下方
        node("src-sub", { kind: "source", plugin_id: "p", strategy_id: "s2" }, 0, 0),
        node("src-min", { kind: "source", plugin_id: "p", strategy_id: "s1" }, 0, 300),
        node("diff", { kind: "set", operation: "difference" }, 300, 100),
        node("buy", defaultConfig("trade", "buy"), 600, 100),
      ],
      edges: [
        edge("src-min", "diff", "data", "out", "minuend"),
        edge("src-sub", "diff", "data", "out", "subtrahend"),
        edge("diff", "buy"),
      ],
    };

    const laid = autoLayoutGraph(g);
    const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));

    expect(byId.get("src-min")!.y).toBeLessThan(byId.get("src-sub")!.y);
    expect(byId.get("diff")!.y).toBeGreaterThan(byId.get("src-min")!.y);
    expect(byId.get("diff")!.y).toBeLessThan(byId.get("src-sub")!.y);
    expect(hasNodeCollisions(laid.nodes, undefined, { edges: laid.edges, editable: true })).toBe(false);
  });

  it("浮动短前置支路右拉贴近深层合流点，同时保留触发器锚定与短链路终点不右拉", () => {
    const g: Graph = {
      nodes: [
        node("trg", defaultConfig("trigger"), 0, 0),
        node("src", { kind: "source", plugin_id: "p", strategy_id: "s1" }, 100, 0),
        node("cmp", defaultConfig("compute"), 200, 0),
        node("rt", defaultConfig("route", "exclusive"), 300, 0),
        node("srt", defaultConfig("sort"), 400, 0),
        node("join", { kind: "set", operation: "union" }, 500, 0),
        node("buy", defaultConfig("trade", "buy"), 600, 0),
        // 无触发器锚定的短前置支路，直接汇入深层的 join
        node("wl", { kind: "watchlist", watchlist_id: "wl-1" }, 100, 260),
        node("wl-cmp", defaultConfig("compute"), 200, 260),
      ],
      edges: [
        edge("trg", "src", "start"),
        edge("src", "cmp"),
        edge("cmp", "rt"),
        edge("rt", "srt", "data", "rule-1", "in"),
        edge("srt", "join"),
        edge("wl", "wl-cmp"),
        edge("wl-cmp", "join"),
        edge("join", "buy"),
      ],
    };

    const laid = autoLayoutGraph(g);
    const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));

    // wl -> wl-cmp 应被右拉到紧挨 join 左侧的两列（与 rt、srt 同列）
    expect(byId.get("wl-cmp")!.x).toBe(byId.get("srt")!.x);
    expect(byId.get("wl")!.x).toBe(byId.get("rt")!.x);
    // 触发器链依然锚定在最左侧
    expect(byId.get("trg")!.x).toBeLessThan(byId.get("src")!.x);
    expect(byId.get("src")!.x).toBeLessThan(byId.get("wl")!.x);
    expect(hasNodeCollisions(laid.nodes, undefined, { edges: laid.edges, editable: true })).toBe(false);
  });

  it("自动排版后同步重算包裹节点的分组框，保持空分组与便签不受影响", () => {
    const g: Graph = {
      nodes: [
        node("src", { kind: "source", plugin_id: "p", strategy_id: "s1" }, 400, 200),
        node("buy", defaultConfig("trade", "buy"), 100, 300),
      ],
      edges: [edge("src", "buy")],
      annotations: [
        {
          annotation_id: "grp-filled",
          kind: "group",
          x: 60,
          y: 160,
          width: 640,
          height: 280,
          title: "执行组",
          body: "",
          color: "indigo",
        },
        {
          annotation_id: "grp-empty",
          kind: "group",
          x: 900,
          y: 600,
          width: 240,
          height: 160,
          title: "空分组",
          body: "",
          color: "neutral",
        },
        {
          annotation_id: "note-1",
          kind: "note",
          x: 920,
          y: 40,
          width: 220,
          height: 120,
          title: "备忘",
          body: "保留原位",
          color: "amber",
        },
      ],
    };

    const laid = autoLayoutGraph(g);
    const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));
    const filled = laid.annotations!.find((a) => a.annotation_id === "grp-filled")!;
    const empty = laid.annotations!.find((a) => a.annotation_id === "grp-empty")!;
    const note = laid.annotations!.find((a) => a.annotation_id === "note-1")!;

    const src = byId.get("src")!;
    const buy = byId.get("buy")!;
    expect(filled.x).toBeLessThan(src.x);
    expect(filled.y).toBeLessThan(src.y);
    expect(filled.x + filled.width).toBeGreaterThan(buy.x + 240);
    expect(filled.y + filled.height).toBeGreaterThan(buy.y + 96);

    expect(empty).toEqual(g.annotations![1]);
    expect(note).toEqual(g.annotations![2]);
  });

  it("事件触发入口直连计算或分流节点时不空出第 1 列，并沿事件股票出口平直对齐", () => {
    const eventTrigger: NodeConfig = {
      kind: "trigger",
      name: "盘前竞价选股入口",
      schedule: { mode: "watchlist_event", watchlist_id: "wl-1", change: "joined", windows: [] },
      run_seconds: 300,
      result_seconds: 60,
      plan_seconds: 60,
    };

    const g: Graph = {
      nodes: [
        node("t-daily", defaultConfig("trigger"), 0, 0),
        node("pos", { kind: "positions", unit_ids: ["u1"] }, 200, 0),
        node("r-top", defaultConfig("route", "exclusive"), 400, 0),
        node("t-ev", eventTrigger, 0, 260),
        node("cmp", defaultConfig("compute"), 300, 260),
        node("r-ev", defaultConfig("route", "exclusive"), 600, 260),
      ],
      edges: [
        edge("t-daily", "pos", "start"),
        edge("pos", "r-top"),
        edge("t-ev", "cmp", "data", "event_out", "in"),
        edge("cmp", "r-ev"),
      ],
    };

    const laid = autoLayoutGraph(g);
    const byId = new Map(laid.nodes.map((n) => [n.node_id, n]));

    // 事件触发直连的 compute 应紧贴触发列右侧（与上方 positions 同在第 1 列），不留空列
    expect(byId.get("cmp")!.x).toBe(byId.get("pos")!.x);
    expect(byId.get("r-ev")!.x).toBe(byId.get("r-top")!.x);
    expect(hasNodeCollisions(laid.nodes, undefined, { edges: laid.edges, editable: true })).toBe(false);
  });
});
