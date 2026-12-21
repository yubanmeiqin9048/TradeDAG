import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Watchlist } from "@/api/resources";
import { TooltipProvider } from "@/components/ui/tooltip";
import {
  collectAvailableFieldsLocal,
  defaultComputedField,
  defaultConfig,
  validate,
  type DraftNode,
  type Graph,
  type NodeConfig,
} from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";
import { renderWithRouter } from "@/test/router";

import { NodeForm, type Catalog } from "./node-form";

const WATCHLISTS: Watchlist[] = [
  {
    watchlist_id: "wl-1",
    name: "早盘观察池",
    lifetime: "trading_day",
    created_at: "2026-11-20T09:30:00+08:00",
    updated_at: "2026-11-20T09:35:00+08:00",
    member_count: 3,
    trading_date: "2026-11-20",
  },
  {
    watchlist_id: "wl-2",
    name: "长期核心池",
    lifetime: "permanent",
    created_at: "2026-11-19T09:30:00+08:00",
    updated_at: "2026-11-20T09:35:00+08:00",
    member_count: 5,
    trading_date: null,
  },
];

const CATALOG: Catalog = {
  strategies: [],
  units: [],
  formulas: [],
  watchlists: WATCHLISTS,
};

function makeNode(node_id: string, config: NodeConfig): DraftNode {
  return { node_id, x: 0, y: 0, enabled: true, config, name: "" };
}

describe("Watchlist & WatchlistWrite nodes", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("exposes watchlist fields locally when downstream of WatchlistNode and validates missing watchlist", () => {
    const graph: Graph = {
      nodes: [
        makeNode("t1", defaultConfig("trigger")),
        makeNode("wl", { kind: "watchlist", watchlist_id: "wl-1" }),
        makeNode("flt", {
          kind: "route",
          match_mode: "exclusive",
          show_other: false,
          show_incomputable: false,
          unit_ids: [],
          rules: [
            {
              port_id: "r1",
              name: "涨过入池价",
              custom_name: false,
              pass_mode: "every_match",
              condition: {
                kind: "group",
                combine: "all",
                items: [
                  {
                    kind: "compare",
                    left: { kind: "field", namespace: "market", field: "last", unit_scope: "current" },
                    comparison: {
                      operator: "gt",
                      threshold: { kind: "field", namespace: "watchlist", field: "entry_price", unit_scope: "current" },
                    },
                  },
                ],
              },
            },
          ],
        }),
      ],
      edges: [
        { edge_id: "e1", source_node_id: "t1", source_port_id: "start", target_node_id: "wl", target_port_id: "start", kind: "start" },
        { edge_id: "e2", source_node_id: "wl", source_port_id: "out", target_node_id: "flt", target_port_id: "in", kind: "data" },
      ],
    };

    expect(validate(graph)).toEqual([]);
    const fields = collectAvailableFieldsLocal(graph, "flt");
    const wlFields = fields.filter((f) => f.namespace === "watchlist").map((f) => f.field);
    expect(wlFields).toEqual([
      "entry_price",
      "entry_rank",
      "entry_score",
      "days_in_watchlist",
      "elapsed_seconds_in_watchlist",
    ]);

    const badGraph: Graph = {
      ...graph,
      nodes: [
        graph.nodes[0]!,
        makeNode("wl", { kind: "watchlist", watchlist_id: "" }),
        graph.nodes[2]!,
      ],
    };
    expect(validate(badGraph)).toContainEqual(
      expect.objectContaining({ node_id: "wl", field: "watchlist_id" }),
    );
  });

  it("auto-detects upstream computed fields in WatchlistWriteNode and toggles selection via checkboxes", () => {
    let config: NodeConfig = {
      kind: "watchlist_write",
      watchlist_id: "wl-1",
      operation: "add",
      update_existing: false,
      capture_fields: [],
    };
    const buildGraph = (wrConfig: NodeConfig): Graph => ({
      nodes: [
        makeNode("t1", defaultConfig("trigger")),
        makeNode("src", { kind: "source", plugin_id: "p1", strategy_id: "s1" }),
        makeNode("cmp", {
          kind: "compute",
          fields: [
            defaultComputedField("early_strength"),
            defaultComputedField("ma_bias"),
          ],
        }),
        makeNode("wr", wrConfig),
      ],
      edges: [
        { edge_id: "e1", source_node_id: "t1", source_port_id: "start", target_node_id: "src", target_port_id: "start", kind: "start" },
        { edge_id: "e2", source_node_id: "src", source_port_id: "out", target_node_id: "cmp", target_port_id: "in", kind: "data" },
        { edge_id: "e3", source_node_id: "cmp", source_port_id: "out", target_node_id: "wr", target_port_id: "in", kind: "data" },
      ],
    });
    const onChange = vi.fn((next: NodeConfig) => {
      config = next;
    });
    const renderForm = () => (
      <TooltipProvider>
        <NodeForm
          config={config}
          catalog={CATALOG}
          inputs={[]}
          editorContext={{ nodeId: "wr", graph: buildGraph(config) }}
          onChange={onChange}
        />
      </TooltipProvider>
    );

    const { rerender } = renderWithRouter(renderForm());

    expect(nodeSummary(config, CATALOG)).toBe("添加 → 早盘观察池");
    expect(screen.queryByLabelText("指定捕获字段")).toBeNull();
    expect(screen.getByText("自动 · 全部 2 项")).toBeTruthy();
    // 入池快照默认折叠，展开后查看并切换上游计算字段捕获
    expect(screen.queryByText("early_strength")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /入池快照/ }));
    expect(screen.getByText("early_strength")).toBeTruthy();
    expect(screen.getByText("ma_bias")).toBeTruthy();

    fireEvent.click(screen.getByText("更新已有成员快照"));
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ kind: "watchlist_write", operation: "add", update_existing: true }),
    );
    expect(nodeSummary(config, CATALOG)).toBe("添加 → 早盘观察池 · 更新已有快照");
    rerender(renderForm());

    fireEvent.click(screen.getByRole("radio", { name: "仅捕获所选字段" }));
    fireEvent.click(screen.getByText("early_strength"));
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ capture_fields: ["early_strength"] }),
    );
    expect(nodeSummary(config, CATALOG)).toBe("添加 → 早盘观察池 · 更新已有快照 · 捕获 1 字段");
    rerender(renderForm());

    fireEvent.click(screen.getByRole("button", { name: "全选" }));
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ capture_fields: ["early_strength", "ma_bias"] }),
    );
    rerender(renderForm());

    fireEvent.click(screen.getByRole("radio", { name: "覆盖" }));
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ operation: "replace", update_existing: false }),
    );
    expect(nodeSummary(config, CATALOG)).toBe("覆盖 → 早盘观察池 · 捕获 2 字段");
    rerender(renderForm());

    fireEvent.click(screen.getByRole("radio", { name: "全部上游字段（自动）" }));
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ capture_fields: [] }),
    );
    expect(nodeSummary(config, CATALOG)).toBe("覆盖 → 早盘观察池");
  });

  it("warns and validates stale capture_fields when upstream computed fields are missing", () => {
    let config: NodeConfig = {
      kind: "watchlist_write",
      watchlist_id: "wl-1",
      operation: "add",
      update_existing: false,
      capture_fields: ["deleted_field"],
    };
    const buildGraph = (wrConfig: NodeConfig): Graph => ({
      nodes: [
        makeNode("t1", defaultConfig("trigger")),
        makeNode("src", { kind: "source", plugin_id: "p1", strategy_id: "s1" }),
        makeNode("wr", wrConfig),
      ],
      edges: [
        { edge_id: "e1", source_node_id: "t1", source_port_id: "start", target_node_id: "src", target_port_id: "start", kind: "start" },
        { edge_id: "e2", source_node_id: "src", source_port_id: "out", target_node_id: "wr", target_port_id: "in", kind: "data" },
      ],
    });
    expect(validate(buildGraph(config))).toContainEqual(
      expect.objectContaining({ node_id: "wr", field: "capture_fields" }),
    );
    expect(
      validate(buildGraph({ ...config, operation: "remove" })),
    ).toEqual([]);

    const onChange = vi.fn((next: NodeConfig) => {
      config = next;
    });
    renderWithRouter(
      <TooltipProvider>
        <NodeForm
          config={config}
          catalog={CATALOG}
          inputs={[]}
          editorContext={{ nodeId: "wr", graph: buildGraph(config) }}
          onChange={onChange}
        />
      </TooltipProvider>,
    );

    expect(screen.getByText(/deleted_field/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "移除失效字段" }));
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ capture_fields: [] }),
    );
  });
});
