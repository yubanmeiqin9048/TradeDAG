// @vitest-environment node
import { describe, expect, it } from "vitest";

import type { Definition, GraphNode, Run } from "@/shared/api/resources";
import type { Edge } from "./graph";
import {
  computeNodeLineage,
  connectionPortNote,
  extractNodeFormulaIds,
  findLatestMatchingRunForNode,
  formatTradeSizingDetail,
} from "./node-preview";

const KLINE_REQ = {
  mode: "kline" as const,
  uses_history: true,
  uses_event_fields: false,
  uses_dragon_board: false,
  uses_position_fields: false,
  uses_recursive_window: false,
  minimum_bars: 1,
};

const FORMULAS: Definition[] = [
  {
    formula_id: "f-mom",
    name: "竞价动量评分",
    text: "SCORE: 1;",
    archived: false,
    builtin: false,
    input_requirement: KLINE_REQ,
    parameters: [],
    outputs: [{ name: "SCORE", kind: "number", input_requirement: KLINE_REQ }],
  },
];

const GRAPH_NODES: GraphNode[] = [
  {
    node_id: "trg-a",
    x: 0,
    y: 0,
    enabled: true,
    name: "早盘入口",
    config: {
      kind: "trigger",
      name: "早盘入口",
      schedule: { mode: "manual" },
      run_seconds: 300,
      result_seconds: 60,
      plan_seconds: 60,
    },
  },
  {
    node_id: "src-a",
    x: 200,
    y: 0,
    enabled: true,
    name: "",
    config: { kind: "source", plugin_id: "p1", strategy_id: "s1" },
  },
  {
    node_id: "rte-a",
    x: 400,
    y: 0,
    enabled: true,
    name: "",
    config: {
      kind: "route",
      match_mode: "exclusive",
      unit_ids: [],
      show_other: false,
      show_incomputable: false,
      rules: [
        {
          port_id: "r1",
          name: "强势突破",
          custom_name: true,
          condition: { kind: "group", combine: "all", items: [] },
          pass_mode: "every_match",
          confirmation: { mode: "immediate", count: 1, seconds: 60 },
        },
        {
          port_id: "r2",
          name: "次选观察",
          custom_name: true,
          condition: { kind: "group", combine: "all", items: [] },
          pass_mode: "every_match",
          confirmation: { mode: "immediate", count: 1, seconds: 60 },
        },
      ],
    },
  },
  {
    node_id: "take-1",
    x: 640,
    y: 0,
    enabled: true,
    name: "",
    config: { kind: "take", count: 3 },
  },
  {
    node_id: "wl-2",
    x: 640,
    y: 120,
    enabled: true,
    name: "",
    config: {
      kind: "watchlist_write",
      watchlist_id: "wl-1",
      operation: "add",
      update_existing: false,
      capture_fields: [],
    },
  },
  {
    node_id: "orphan",
    x: 0,
    y: 260,
    enabled: true,
    name: "孤立节点",
    config: { kind: "take", count: 5 },
  },
];

const GRAPH_EDGES: Edge[] = [
  {
    edge_id: "e1",
    source_node_id: "trg-a",
    source_port_id: "start",
    target_node_id: "src-a",
    target_port_id: "start",
    kind: "start",
  },
  {
    edge_id: "e2",
    source_node_id: "src-a",
    source_port_id: "out",
    target_node_id: "rte-a",
    target_port_id: "in",
    kind: "data",
  },
  {
    edge_id: "e3",
    source_node_id: "rte-a",
    source_port_id: "r1",
    target_node_id: "take-1",
    target_port_id: "in",
    kind: "data",
  },
  {
    edge_id: "e4",
    source_node_id: "rte-a",
    source_port_id: "r2",
    target_node_id: "wl-2",
    target_port_id: "in",
    kind: "data",
  },
];

describe("node-preview helpers", () => {
  it("按节点计算完整上下游链路并支持条件分流单路出口定向高亮", () => {
    const graph = { nodes: GRAPH_NODES, edges: GRAPH_EDGES };
    const full = computeNodeLineage(graph, "rte-a");
    expect([...full.highlight.nodeIds].sort()).toEqual(["rte-a", "src-a", "take-1", "trg-a", "wl-2"]);
    expect(full.coveringEntryIds).toEqual(["trg-a"]);
    expect(full.directUpstream.map((c) => c.nodeId)).toEqual(["src-a"]);
    expect(full.directDownstream.map((c) => c.nodeId)).toEqual(["take-1", "wl-2"]);

    const scoped = computeNodeLineage(graph, "rte-a", "r1");
    expect([...scoped.highlight.nodeIds].sort()).toEqual(["rte-a", "src-a", "take-1", "trg-a"]);
    expect(scoped.highlight.portKeys.has("rte-a:r1")).toBe(true);
    expect(scoped.highlight.portKeys.has("rte-a:r2")).toBe(false);
    expect(scoped.directDownstream.map((c) => c.nodeId)).toEqual(["take-1"]);

    const orphan = computeNodeLineage(graph, "orphan");
    expect(orphan.coveringEntryIds).toEqual([]);
    expect([...orphan.highlight.nodeIds]).toEqual(["orphan"]);
  });

  it("格式化条件分流连接端口备注", () => {
    const rte = GRAPH_NODES.find((n) => n.node_id === "rte-a");
    const take = GRAPH_NODES.find((n) => n.node_id === "take-1");
    expect(
      connectionPortNote(rte, take, {
        edgeId: "e3",
        nodeId: "take-1",
        sourcePortId: "r1",
        targetPortId: "in",
        kind: "data",
      }),
    ).toBe("强势突破");
  });

  it("提取计算、分流与排序节点中引用的去重公式 ID", () => {
    const computeCfg: GraphNode["config"] = {
      kind: "compute",
      fields: [
        {
          kind: "field",
          name: "y",
          unit: "number",
          value: {
            kind: "formula",
            use: {
              formula_id: "f-mom",
              outputs: ["SCORE"],
              parameters: {},
              inputs: { period: "day", adjustment: "forward", include_in_progress: false, window: 20 },
            },
            output: "SCORE",
          },
        },
        {
          kind: "field",
          name: "x",
          unit: "number",
          value: {
            kind: "formula",
            use: {
              formula_id: "f-mom",
              outputs: ["SCORE"],
              parameters: {},
              inputs: { period: "day", adjustment: "forward", include_in_progress: false, window: 20 },
            },
            output: "SCORE",
          },
        },
      ],
    };
    expect(extractNodeFormulaIds(computeCfg)).toEqual(["f-mom"]);
  });

  it("完整格式化买入、卖出与调仓的仓位/数量配置", () => {
    expect(
      formatTradeSizingDetail(
        "buy",
        {
          mode: "equal_budget",
          value: { kind: "constant", value: 1, unit: "percent" },
          direction: "both",
          min_delta_unit: "amount",
          scale_with_position_limit: true,
          reserve_for_remaining_quota: true,
        },
        2,
        FORMULAS,
      ),
    ).toEqual(["平分剩余预算：100%（按剩余持股名额留余）", "本次买入上限：最多 2 只"]);

    expect(
      formatTradeSizingDetail(
        "buy",
        {
          mode: "total_assets_pct",
          value: { kind: "constant", value: 0.2, unit: "percent" },
          direction: "both",
          min_delta_unit: "amount",
          scale_with_position_limit: false,
          reserve_for_remaining_quota: false,
        },
        null,
        FORMULAS,
      ),
    ).toEqual(["按单元总资产比例：20%（不随总仓位上限缩放）"]);

    expect(
      formatTradeSizingDetail(
        "sell",
        {
          mode: "all",
          direction: "both",
          min_delta_unit: "amount",
          scale_with_position_limit: true,
          reserve_for_remaining_quota: false,
        },
        null,
        FORMULAS,
      ),
    ).toEqual(["全部可卖持仓卖出"]);

    expect(
      formatTradeSizingDetail(
        "rebalance",
        {
          mode: "target_weight_pct",
          value: { kind: "constant", value: 0.25, unit: "percent" },
          direction: "buy_only",
          min_delta_unit: "amount",
          min_delta: { kind: "constant", value: 5000, unit: "yuan" },
          scale_with_position_limit: true,
          reserve_for_remaining_quota: false,
        },
        null,
        FORMULAS,
      ),
    ).toEqual([
      "目标仓位比例：25%（随总仓位上限缩放）",
      "调仓方向：仅允许买入增仓",
      "最小调整差额：≥ 5000 元",
    ]);
  });

  it("提取设置单元仓位节点引用的公式 ID", () => {
    const limitCfg: GraphNode["config"] = {
      kind: "position_limit",
      unit_scope: "fixed",
      unit_ids: ["u1"],
      duration: "today",
      operation: "set",
      value: {
        kind: "formula",
        use: {
          formula_id: "f-pos",
          outputs: ["LIMIT"],
          parameters: {},
          inputs: { period: "day", adjustment: "forward", include_in_progress: false, window: 20 },
        },
        output: "LIMIT",
      },
    };
    expect(extractNodeFormulaIds(limitCfg)).toEqual(["f-pos"]);
  });

  it("仅匹配当前修订且覆盖该节点的最近一轮", () => {
    const baseRun: Run = {
      run_id: "run-old",
      workflow_id: "wf-1",
      revision_id: "rev-old",
      entry_id: "trg-a",
      node_ids: ["src-a", "rte-a"],
      run_seconds: 300,
      result_seconds: 60,
      plan_seconds: 60,
      status: "succeeded",
      trigger_id: "trig-1",
      scheduled_at: null,
      chain_path: [],
      started_at: "2026-05-06T09:30:00+08:00",
      ended_at: "2026-05-06T09:30:05+08:00",
      deadline: "2026-05-06T09:35:00+08:00",
      details_pruned: false,
    };
    const currentOtherEntry: Run = {
      ...baseRun,
      run_id: "run-cur-other",
      revision_id: "rev-cur",
      entry_id: "trg-b",
      node_ids: ["pos-b"],
    };
    const currentMatched: Run = {
      ...baseRun,
      run_id: "run-cur-ok",
      revision_id: "rev-cur",
      entry_id: "trg-a",
      node_ids: ["src-a", "rte-a"],
    };

    expect(findLatestMatchingRunForNode([baseRun], "rev-cur", "src-a", ["trg-a"])).toBeUndefined();
    expect(
      findLatestMatchingRunForNode([currentOtherEntry, currentMatched, baseRun], "rev-cur", "src-a", ["trg-a"])?.run_id,
    ).toBe("run-cur-ok");
  });
});
