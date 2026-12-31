// @vitest-environment node
import { describe, expect, it } from "vitest";

import { constantOperand, fieldRefOperand, type DraftNode, type NodeConfig } from "./graph";
import { nodeDisplayTitle, nodeSummary, nodeSummaryLines, type SummaryCatalog } from "./node-summary";

const CATALOG: SummaryCatalog = {
  strategies: [
    {
      plugin_id: "niulai",
      plugin_name: "Niulai",
      available: true,
      strategies: [{ plugin_id: "niulai", strategy_id: "s1", name: "早盘强势", point_in_time: true }],
    },
  ],
  units: [
    {
      unit_id: "u-live",
      environment: "live",
      config: { name: "主仓", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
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
      sizing: {
        mode: "fixed_shares",
        value: constantOperand(200, "shares"),
        direction: "both",
        min_delta_unit: "amount",
        scale_with_position_limit: true,
        reserve_for_remaining_quota: false,
      },
      rule: {
        priority: 0,
        pricing: { mode: "counterparty", rank: 1, value: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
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
    expect(basicText).toContain("对手 1 档");
    expect(basicText).toContain("人工确认");
    expect(basicText).not.toContain("优先级");
    expect(basicText).not.toContain("开盘竞价");

    const advancedBuy: NodeConfig = {
      kind: "trade",
      action: "buy",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      sizing: {
        mode: "fixed_shares",
        value: constantOperand(300, "shares"),
        direction: "both",
        min_delta_unit: "amount",
        scale_with_position_limit: true,
        reserve_for_remaining_quota: false,
      },
      rule: {
        priority: 3,
        pricing: {
          mode: "value",
          rank: null,
          value: fieldRefOperand("market", "previous_close"),
          offset_mode: "ratio",
          offset_value: "0.02",
          clamp_to_limits: true,
        },
        confirmation: "auto",
        shortage_policy: "skip",
        opening_auction: true,
        closing_auction: false,
        pre_submit: true,
      },
    };
    const advText = nodeSummary(advancedBuy, CATALOG);
    expect(advText).toContain("主仓");
    expect(advText).toContain("昨收价 +2% 截断");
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
      sizing: {
        mode: "all",
        value: null,
        direction: "both",
        min_delta_unit: "amount",
        scale_with_position_limit: true,
        reserve_for_remaining_quota: false,
      },
      rule: {
        priority: 2,
        pricing: {
          mode: "value",
          rank: null,
          value: constantOperand(12.5, "yuan"),
          offset_mode: "none",
          offset_value: "0",
          clamp_to_limits: false,
        },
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
    expect(sellText).toContain("固定 12.5 元");
    expect(sellText).toContain("自动提交");
    expect(sellText).toContain("优先级 2");
    expect(sellText).toContain("收盘竞价");

    const rebalanceNode: NodeConfig = {
      kind: "trade",
      action: "rebalance",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      sizing: {
        mode: "target_shares",
        value: constantOperand(1200, "shares"),
        direction: "both",
        min_delta_unit: "amount",
        scale_with_position_limit: true,
        reserve_for_remaining_quota: false,
      },
      rule: {
        priority: 0,
        pricing: { mode: "counterparty", rank: 1, value: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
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

  it("交易节点摘要展示多种资金分配方式、调仓方向/阈值与折叠买入上限", () => {
    const baseRule = {
      priority: 0,
      pricing: { mode: "counterparty" as const, rank: 1, value: null, offset_mode: "none" as const, offset_value: "0", clamp_to_limits: false },
      confirmation: "auto" as const,
      shortage_policy: "best_effort" as const,
      opening_auction: false,
      closing_auction: false,
      pre_submit: false,
    };

    const equalBudgetBuy: NodeConfig = {
      kind: "trade",
      action: "buy",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      sizing: {
        mode: "equal_budget",
        value: { kind: "constant", value: 0.8, unit: "percent" },
        direction: "both",
        min_delta_unit: "amount",
        scale_with_position_limit: true,
        reserve_for_remaining_quota: true,
      },
      max_buy_count: 3,
      rule: baseRule,
    };
    const eqText = nodeSummary(equalBudgetBuy, CATALOG);
    expect(eqText).toContain("平分剩余预算 80%");
    expect(eqText).toContain("按剩余名额留余");
    expect(eqText).toContain("限买 3 只");

    const totalAssetsBuy: NodeConfig = {
      kind: "trade",
      action: "buy",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      sizing: {
        mode: "total_assets_pct",
        value: { kind: "constant", value: 0.2, unit: "percent" },
        direction: "both",
        min_delta_unit: "amount",
        scale_with_position_limit: false,
        reserve_for_remaining_quota: false,
      },
      rule: baseRule,
    };
    expect(nodeSummary(totalAssetsBuy, CATALOG)).toContain("总资产 20%");
    expect(nodeSummary(totalAssetsBuy, CATALOG)).toContain("不随总仓位缩放");

    const ewRebalance: NodeConfig = {
      kind: "trade",
      action: "rebalance",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      sizing: {
        mode: "equal_weight_batch",
        value: { kind: "constant", value: 0.6, unit: "percent" },
        direction: "buy_only",
        min_delta: { kind: "constant", value: 0.01, unit: "percent" },
        min_delta_unit: "weight_pct",
        scale_with_position_limit: true,
        reserve_for_remaining_quota: false,
      },
      rule: baseRule,
    };
    const ewText = nodeSummary(ewRebalance, CATALOG);
    expect(ewText).toContain("本批等权 60%");
    expect(ewText).toContain("仅买入");
    expect(ewText).toContain("差额≥1%");

    const ewLines = nodeSummaryLines(ewRebalance, CATALOG);
    expect(ewLines.primary).toContain("本批等权 60%");
    expect(ewLines.secondary).toContain("主仓（实盘）");
    expect(ewLines.secondary).toContain("对手 1 档");
    expect(ewLines.secondary).not.toContain("自动提交");
    expect(ewLines.secondary).not.toContain("人工确认");
  });

  it("设置单元仓位节点摘要展示有效期、写入方式、目标比例与单元范围", () => {
    const posLimitFixed: NodeConfig = {
      kind: "position_limit",
      unit_scope: "fixed",
      unit_ids: ["u-live"],
      duration: "today",
      operation: "lower_only",
      value: { kind: "field", namespace: "advice", field: "position_pct", unit_scope: "current" },
    };
    expect(nodeSummary(posLimitFixed, CATALOG)).toContain("仅当日 · 仅下调 外部建议仓位 · 主仓");
    const lines = nodeSummaryLines(posLimitFixed, CATALOG);
    expect(lines.primary).toBe("仅当日 · 仅下调 外部建议仓位");
    expect(lines.secondary).toBe("主仓（实盘）");
    expect(lines.unconfigured).toBe(false);

    const posLimitUnconfigured: NodeConfig = {
      kind: "position_limit",
      unit_scope: "fixed",
      unit_ids: [],
      duration: "persistent",
      operation: "set",
      value: { kind: "constant", value: 0.5, unit: "percent" },
    };
    const emptyLines = nodeSummaryLines(posLimitUnconfigured, CATALOG);
    expect(emptyLines.primary).toBe("持久基准 · 设为 50%");
    expect(emptyLines.secondary).toBe("未选交易单元");
    expect(emptyLines.unconfigured).toBe(true);
  });
});
