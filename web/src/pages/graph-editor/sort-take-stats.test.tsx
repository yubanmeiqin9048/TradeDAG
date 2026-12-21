import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Definition } from "@/api/resources";
import {
  defaultConfig,
  fieldRefOperand,
  setStatOperand,
  validate,
  type ComputeNode,
  type Graph,
  type NodeConfig,
  type SortNode,
  type TakeNode,
} from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";

import { NodeForm, type Catalog } from "./node-form";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const CATALOG: Catalog = {
  strategies: [],
  units: [
    {
      unit_id: "u1",
      environment: "live",
      config: { name: "主仓", max_holdings: 5, max_single_position_pct: null },
      archived: false,
      cash: "100000",
      reserved_cash: "0",
      occupied_holding_quota: 0,
      submission_paused: false,
      blockers: [],
    },
    {
      unit_id: "u2",
      environment: "live",
      config: { name: "辅仓", max_holdings: 5, max_single_position_pct: null },
      archived: false,
      cash: "100000",
      reserved_cash: "0",
      occupied_holding_quota: 0,
      submission_paused: false,
      blockers: [],
    },
  ],
  formulas: [] as Definition[],
};

describe("Ticket #271 集合统计、组合排序与截取 UI", () => {
  it("单项排序隐藏多条件方式选择器，支持内联前 N；添加第二项后展开同值再比/加权评分与权重", () => {
    let latest: SortNode = {
      kind: "sort",
      method: "single",
      terms: [{ value: fieldRefOperand("market", "amount"), direction: "descending", weight: 1 }],
      top_n: null,
    };

    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(latest);
      latest = cfg as SortNode;
      return <NodeForm config={cfg} catalog={CATALOG} inputs={[]} onChange={setCfg} />;
    }

    render(<Harness />);

    // Single-term sort does NOT show multi-term 排序方式 selector
    expect(screen.queryByRole("radiogroup", { name: "排序方式" })).not.toBeInTheDocument();

    // Enable inline top_n
    const topToggle = screen.getByRole("checkbox", { name: "仅保留前 N 只" });
    fireEvent.click(topToggle);
    expect(latest.top_n).toBe(10);
    const topCountInput = screen.getByLabelText("仅保留前 N 只数量");
    fireEvent.change(topCountInput, { target: { value: "3" } });
    expect(latest.top_n).toBe(3);
    expect(nodeSummary(latest, CATALOG)).toContain("前 3 只");

    // Add 2nd term -> automatically becomes multi-term ("lexicographic") and shows 同值再比 / 加权评分
    fireEvent.click(screen.getByRole("button", { name: "添加排序项" }));
    expect(latest.terms).toHaveLength(2);
    expect(latest.method).toBe("lexicographic");

    const modeGroup = screen.getByRole("radiogroup", { name: "排序方式" });
    expect(within(modeGroup).getByRole("radio", { name: "同值再比" })).toBeChecked();
    expect(within(modeGroup).getByRole("radio", { name: "加权评分" })).toBeInTheDocument();

    // Switch to weighted -> weight inputs appear
    fireEvent.click(within(modeGroup).getByRole("radio", { name: "加权评分" }));
    expect(latest.method).toBe("weighted");
    expect(screen.getAllByLabelText("权重").length).toBeGreaterThanOrEqual(1);
    expect(nodeSummary(latest, CATALOG)).toContain("加权评分");

    // Remove 2nd term -> collapses back to single-term sort
    const removeButtons = screen.getAllByRole("button", { name: "删除排序项" });
    fireEvent.click(removeButtons[removeButtons.length - 1]!);
    expect(latest.terms).toHaveLength(1);
    expect(latest.method).toBe("single");
    expect(screen.queryByRole("radiogroup", { name: "排序方式" })).not.toBeInTheDocument();
  });

  it("独立截取节点可配置保留数量并在说明气泡中明确保留原名次", async () => {
    let latest: TakeNode = defaultConfig("take") as TakeNode;
    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(latest);
      latest = cfg as TakeNode;
      return <NodeForm config={cfg} catalog={CATALOG} inputs={[]} onChange={setCfg} />;
    }

    render(<Harness />);
    fireEvent.focus(screen.getByRole("button", { name: "保留前几项说明" }));
    expect(await screen.findByRole("tooltip")).toHaveTextContent(/保留原名次/);
    const input = screen.getByLabelText("保留数量");
    fireEvent.change(input, { target: { value: "3" } });
    expect(latest.count).toBe(3);
    expect(nodeSummary(latest, CATALOG)).toBe("取前 3 只");
  });

  it("计算节点支持切换值来源为集合统计并配置条件占比与个体占总和比例", async () => {
    let latest: ComputeNode = {
      kind: "compute",
      fields: [
        {
          kind: "field",
          name: "上涨占比",
          unit: "percent",
          value: setStatOperand("count"),
        },
      ],
    };

    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(latest);
      latest = cfg as ComputeNode;
      return <NodeForm config={cfg} catalog={CATALOG} inputs={[]} onChange={setCfg} />;
    }

    render(<Harness />);
    const statSelect = screen.getByRole("combobox", { name: /统计类型/ });
    expect(statSelect).toBeInTheDocument();

    // Switch to match_ratio -> condition sub-editor appears with denominator tooltip
    fireEvent.change(statSelect, { target: { value: "match_ratio" } });
    expect(latest.fields[0]?.kind).toBe("field");
    if (latest.fields[0]?.kind === "field") {
      expect(latest.fields[0].value.kind).toBe("set_stat");
      if (latest.fields[0].value.kind === "set_stat") {
        expect(latest.fields[0].value.stat).toBe("match_ratio");
        expect(latest.fields[0].value.condition?.items.length).toBeGreaterThanOrEqual(1);
      }
    }
    fireEvent.focus(screen.getByRole("button", { name: "统计类型说明" }));
    expect(await screen.findByRole("tooltip")).toHaveTextContent(/有效.*分母/);

    // Switch to share_of_sum -> target value editor appears
    fireEvent.change(statSelect, { target: { value: "share_of_sum" } });
    if (latest.fields[0]?.kind === "field" && latest.fields[0].value.kind === "set_stat") {
      expect(latest.fields[0].value.stat).toBe("share_of_sum");
      expect(latest.fields[0].value.target).not.toBeNull();
    }
  });

  it("本地图校验拦截负 top_n 与多单元未指定单元的持仓排序，放行固定单元排序", () => {
    const baseNodes = [
      {
        node_id: "trg",
        name: "",
        x: 0,
        y: 0,
        enabled: true,
        config: {
          kind: "trigger" as const,
          name: "入口",
          schedule: { mode: "manual" as const },
          run_seconds: 300,
          result_seconds: 60,
          plan_seconds: 60,
        },
      },
      {
        node_id: "pos",
        name: "",
        x: 100,
        y: 0,
        enabled: true,
        config: { kind: "positions" as const, unit_ids: ["u1", "u2"] },
      },
    ];
    const edges = [
      { edge_id: "e1", source_node_id: "trg", source_port_id: "start", target_node_id: "pos", target_port_id: "start", kind: "start" as const },
      { edge_id: "e2", source_node_id: "pos", source_port_id: "out", target_node_id: "s1", target_port_id: "in", kind: "data" as const },
    ];

    const badGraph: Graph = {
      nodes: [
        ...baseNodes,
        {
          node_id: "s1",
          name: "",
          x: 200,
          y: 0,
          enabled: true,
          config: {
            kind: "sort",
            method: "single",
            top_n: -1,
            terms: [{ value: fieldRefOperand("position", "shares", { unit_scope: "current" }), direction: "descending", weight: 1 }],
          },
        },
      ],
      edges,
    };
    const badIssues = validate(badGraph, []);
    expect(badIssues.some((i) => i.node_id === "s1" && i.field === "top_n")).toBe(true);
    expect(badIssues.some((i) => i.node_id === "s1" && i.message.includes("多单元"))).toBe(true);

    const okGraph: Graph = {
      nodes: [
        ...baseNodes,
        {
          node_id: "s1",
          name: "",
          x: 200,
          y: 0,
          enabled: true,
          config: {
            kind: "sort",
            method: "single",
            top_n: 3,
            terms: [{ value: fieldRefOperand("position", "shares", { unit_scope: "fixed", unit_id: "u1" }), direction: "descending", weight: 1 }],
          },
        },
      ],
      edges,
    };
    expect(validate(okGraph, [])).toEqual([]);
  });
});
