import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { renderWithQuery as render } from "@/test/router";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Definition } from "@/api/resources";
import {
  defaultConfig,
  fieldRefOperand,
  setStatOperand,
  type ComputeNode,
  type NodeConfig,
  type SortNode,
  type TakeNode,
} from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";
import { selectOption } from "@/test/ui";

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
      config: { name: "主仓", max_holdings: 5, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
      archived: false,
      cash: "100000",
      reserved_cash: "0",
      occupied_holding_quota: 0,
      effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
      blockers: [],
    },
    {
      unit_id: "u2",
      environment: "live",
      config: { name: "辅仓", max_holdings: 5, max_single_position_pct: null, max_total_position_pct: "1", default_trading_mode: "allow_all", default_total_position_pct: null },
      archived: false,
      cash: "100000",
      reserved_cash: "0",
      occupied_holding_quota: 0,
      effective_trading_mode: "allow_all", effective_total_position_pct: "1", risk_constraints: [],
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
      kind: "compute", flow_mode: "stocks",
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
    await selectOption(statSelect, "满足条件占比");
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
    await selectOption(statSelect, "个体占总和比例");
    if (latest.fields[0]?.kind === "field" && latest.fields[0].value.kind === "set_stat") {
      expect(latest.fields[0].value.stat).toBe("share_of_sum");
      expect(latest.fields[0].value.target).not.toBeNull();
    }
  });
});
