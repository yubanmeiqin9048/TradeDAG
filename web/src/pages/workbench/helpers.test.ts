import { describe, expect, it } from "vitest";
import type { FormulaDefinition, Graph, GraphNode, NodeType } from "../../api/types";
import { connectIssue, normalizeTime, scheduleMode, topoOrder } from "./helpers";

function node(nodeId: string, config: GraphNode["config"], x = 0): GraphNode {
  return { node_id: nodeId, x, y: 0, enabled: true, config };
}

const SOURCE = node("source", { kind: "source", strategy_id: "s", wait_until: null, poll_seconds: 10 });
const POSITIONS = node("positions", { kind: "positions", unit_ids: ["u"] });
const FILTER_A = node("filter-a", {
  kind: "filter",
  conditions: [],
  combine: "all",
});
const FILTER_B = node("filter-b", {
  kind: "filter",
  conditions: [],
  combine: "all",
});

const GRAPH: Graph = {
  nodes: [SOURCE, FILTER_A, FILTER_B, POSITIONS],
  edges: [
    { edge_id: "e1", source_node_id: "source", target_node_id: "filter-a" },
    { edge_id: "e2", source_node_id: "filter-a", target_node_id: "filter-b" },
  ],
  windows: [],
  interval_seconds: null,
  daily_times: [],
  run_seconds: 300,
  result_seconds: 60,
  plan_seconds: 60,
};

const NODE_TYPES: NodeType[] = [
  { kind: "source", name: "来源", input_types: [] },
  { kind: "positions", name: "持仓", input_types: [] },
  { kind: "filter", name: "过滤", input_types: ["candidate"] },
  { kind: "buy", name: "买入", input_types: ["candidate"] },
  { kind: "sell", name: "卖出", input_types: ["position"] },
];

describe("canvas graph validation", () => {
  it("按边顺序返回拓扑序", () => {
    expect(topoOrder(GRAPH).map((entry) => entry.node_id)).toEqual([
      "source",
      "positions",
      "filter-a",
      "filter-b",
    ]);
  });

  it("拒绝自连、重复边与环", () => {
    expect(connectIssue(GRAPH, "filter-a", "filter-a", NODE_TYPES)).toBe("不能连接到自身。");
    expect(connectIssue(GRAPH, "source", "filter-a", NODE_TYPES)).toBe("这条连线已经存在。");
    expect(connectIssue(GRAPH, "filter-b", "source", NODE_TYPES)).toContain("形成环");
  });

  it("拒绝交易节点输出和类型不匹配", () => {
    const buy = node("buy", {
      kind: "buy",
      unit_id: "u",
      rule: {
        priority: 1,
        pricing: {
          mode: "fixed",
          rank: null,
          price: "10",
          offset_pct: "0",
        },
        confirmation: "manual",
        opening_auction: false,
        closing_auction: false,
        pre_submit: false,
      },
    });
    const graph: Graph = { ...GRAPH, nodes: [...GRAPH.nodes, buy] };
    expect(connectIssue(graph, "buy", "filter-a", NODE_TYPES)).toContain("没有输出");
    expect(connectIssue(GRAPH, "positions", "filter-a", NODE_TYPES)).toContain("类型不匹配");
    expect(connectIssue(GRAPH, "source", "positions", NODE_TYPES)).toBeNull();
  });
});

describe("formula helper fixtures", () => {
  it("导出的公式类型可用于构造定义", () => {
    const definition: FormulaDefinition = {
      formula_id: "f1",
      name: "试算",
      text: "值:1;",
      parameters: [],
      outputs: [{ name: "值", kind: "number" }],
      archived: false,
    };
    expect(definition.outputs[0]?.kind).toBe("number");
  });
});

describe("schedule helpers", () => {
  it("按间隔优先判定触发方式", () => {
    expect(scheduleMode({ interval_seconds: null, daily_times: [] })).toBe("manual");
    expect(scheduleMode({ interval_seconds: 0, daily_times: [] })).toBe("interval");
    expect(scheduleMode({ interval_seconds: null, daily_times: ["09:30:00"] })).toBe("daily");
  });

  it("补齐秒并拒绝空值", () => {
    expect(normalizeTime("09:30")).toBe("09:30:00");
    expect(normalizeTime("14:59:59")).toBe("14:59:59");
    expect(normalizeTime("")).toBeNull();
  });
});
