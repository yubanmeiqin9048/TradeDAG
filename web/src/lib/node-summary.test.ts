// @vitest-environment node
import { describe, expect, it } from "vitest";

import type { DraftNode, NodeConfig } from "@/lib/graph";
import { nodeDisplayTitle, nodeSummary, type SummaryCatalog } from "@/lib/node-summary";

const CATALOG: SummaryCatalog = {
  strategies: [
    {
      plugin_id: "niulai",
      plugin_name: "Niulai",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "早盘强势" }],
    },
  ],
  units: [
    {
      unit_id: "u-live",
      environment: "live",
      config: { name: "主仓", max_holdings: 5, max_single_position_pct: null },
      archived: false,
      cash: "100000",
      reserved_cash: "0",
      occupied_holding_quota: 0,
      blockers: [],
      submission_paused: false,
    },
  ],
};

describe("nodeDisplayTitle", () => {
  const kindName = (kind: string) =>
    ({ trigger: "触发入口", source: "选股来源", buy: "买入", sell: "卖出", route: "条件分流" })[kind] ?? kind;

  it("优先展示自定义名称，否则回退入口名或节点类型名", () => {
    const srcDefault: DraftNode = {
      node_id: "n-1",
      x: 0,
      y: 0,
      enabled: true,
      name: "",
      config: { kind: "source", plugin_id: "niulai", strategy_id: "s1" },
    };
    expect(nodeDisplayTitle(srcDefault, kindName)).toBe("选股来源");

    const srcNamed: DraftNode = { ...srcDefault, name: "早盘龙头池" };
    expect(nodeDisplayTitle(srcNamed, kindName)).toBe("早盘龙头池");

    const trgNamedByConfig: DraftNode = {
      node_id: "n-2",
      x: 0,
      y: 0,
      enabled: true,
      name: "",
      config: {
        kind: "trigger",
        name: "开盘入口",
        schedule: { mode: "manual" },
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
      },
    };
    expect(nodeDisplayTitle(trgNamedByConfig, kindName)).toBe("开盘入口");
    expect(nodeDisplayTitle({ ...trgNamedByConfig, name: "覆盖入口名" }, kindName)).toBe("覆盖入口名");
  });
});

describe("nodeSummary", () => {
  it("买入与卖出摘要展示单元、定价与提交方式，并保留非默认折叠设置", () => {
    const defaultBuy: NodeConfig = {
      kind: "trade",
      action: "buy",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      sizing: { mode: "fixed_shares", shares: 200 },
      rule: {
        priority: 0,
        pricing: { mode: "ask", rank: 1, price: null, value: null, offset_mode: "none", offset_value: "0" },
        confirmation: "manual",
        shortage_policy: "best_effort",
        opening_auction: false,
        closing_auction: false,
        pre_submit: false,
      },
    };
    const basicText = nodeSummary(defaultBuy, CATALOG);
    expect(basicText).toContain("买入");
    expect(basicText).toContain("主仓");
    expect(basicText).toContain("买 200 股");
    expect(basicText).toContain("卖 1 档");
    expect(basicText).toContain("人工确认");
    expect(basicText).not.toContain("优先级");
    expect(basicText).not.toContain("开盘竞价");

    const advancedBuy: NodeConfig = {
      kind: "trade",
      action: "buy",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      sizing: { mode: "fixed_shares", shares: 300 },
      rule: {
        priority: 3,
        pricing: { mode: "previous_close", rank: null, price: null, value: null, offset_mode: "pct", offset_value: "0.02" },
        confirmation: "auto",
        shortage_policy: "skip",
        opening_auction: true,
        closing_auction: false,
        pre_submit: true,
      },
    };
    const advText = nodeSummary(advancedBuy, CATALOG);
    expect(advText).toContain("主仓");
    expect(advText).toContain("昨收价 +2%");
    expect(advText).toContain("自动提交");
    expect(advText).toContain("优先级 3");
    expect(advText).toContain("不足跳过");
    expect(advText).toContain("开盘竞价");
    expect(advText).toContain("提前提交");

    const advancedSell: NodeConfig = {
      kind: "trade",
      action: "sell",
      unit_scope: "inherit",
      unit_ids: [],
      sizing: { mode: "all", shares: null },
      rule: {
        priority: 2,
        pricing: { mode: "fixed", rank: null, price: "12.50", value: null, offset_mode: "none", offset_value: "0" },
        confirmation: "auto",
        shortage_policy: "best_effort",
        opening_auction: false,
        closing_auction: true,
        pre_submit: false,
      },
    };
    const sellText = nodeSummary(advancedSell, CATALOG);
    expect(sellText).toContain("沿用输入归属");
    expect(sellText).toContain("全部卖出");
    expect(sellText).toContain("固定 12.50");
    expect(sellText).toContain("自动提交");
    expect(sellText).toContain("优先级 2");
    expect(sellText).toContain("收盘竞价");

    const rebalanceNode: NodeConfig = {
      kind: "trade",
      action: "rebalance",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      sizing: { mode: "target_shares", shares: 1200 },
      rule: {
        priority: 0,
        pricing: { mode: "counterparty", rank: 1, price: null, value: null, offset_mode: "none", offset_value: "0" },
        confirmation: "manual",
        shortage_policy: "best_effort",
        opening_auction: false,
        closing_auction: false,
        pre_submit: false,
      },
    };
    expect(nodeSummary(rebalanceNode, CATALOG)).toContain("调仓");
    expect(nodeSummary(rebalanceNode, CATALOG)).toContain("目标 1200 股");
  });

  it("触发入口摘要展示调度方式，并在非默认期限折叠时仍显示期限摘要", () => {
    const defaultTrigger: NodeConfig = {
      kind: "trigger",
      name: "开盘入口",
      schedule: { mode: "daily", times: ["09:30:00"] },
      run_seconds: 300,
      result_seconds: 60,
      plan_seconds: 60,
    };
    expect(nodeSummary(defaultTrigger, CATALOG)).toContain("每日 09:30");
    expect(nodeSummary(defaultTrigger, CATALOG)).not.toContain("期限");

    const customDeadlineTrigger: NodeConfig = {
      ...defaultTrigger,
      run_seconds: 180,
      result_seconds: 30,
      plan_seconds: 90,
    };
    expect(nodeSummary(customDeadlineTrigger, CATALOG)).toContain("期限 180/30/90s");
  });
});
