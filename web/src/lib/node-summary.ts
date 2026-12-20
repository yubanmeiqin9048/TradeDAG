/**
 * 节点一句话摘要：画布节点副标题、节点结果表与图编辑器共用，
 * 保证「运行」与「编辑图」两种模式下同一节点显示相同的文字。
 * 目录未读到时回退为插件/策略身份与缺失提示；未选择时如实写「未选…」，不把空值当成名称。
 */
import type { GraphNode, StrategyGroup, Unit } from "@/api/resources";
import { shortId } from "@/lib/format";
import type { NodeConfig } from "@/lib/graph";
import { ENVIRONMENT_LABEL } from "@/lib/labels";
import { formatSourceIdLabel, formatSourceRefLabel, type SourceRef } from "@/lib/source-catalog";

/** 摘要需要的目录：按插件分组的策略目录与交易单元名称。 */
export interface SummaryCatalog {
  strategies: StrategyGroup[];
  units: Unit[];
}

export const SET_LABEL = {
  union: "并集",
  intersection: "交集",
  difference: "差集",
} as const;

export const SORT_LABEL = {
  single: "单项",
  lexicographic: "逐条件",
  weighted: "加权",
} as const;

/**
 * 策略显示名；支持来源节点 `(plugin_id, strategy_id)` 与成员 `source_ids` 复合标识。
 */
export function strategyLabel(ref: string | SourceRef, catalog: SummaryCatalog): string {
  if (typeof ref === "string") return formatSourceIdLabel(ref, catalog.strategies);
  return formatSourceRefLabel(ref, catalog.strategies);
}

/**
 * 交易单元显示名。
 */
export function unitLabel(id: string, catalog: SummaryCatalog): string {
  return catalog.units.find((u) => u.unit_id === id)?.config.name ?? shortId(id, "U-");
}

/**
 * 带交易类型标注的单元名称，如「主仓（实盘）」「试验（模拟）」。
 */
export function unitLabelWithType(id: string, catalog: SummaryCatalog): string {
  const unit = catalog.units.find((u) => u.unit_id === id);
  if (!unit) return shortId(id, "U-");
  return `${unit.config.name}（${ENVIRONMENT_LABEL[unit.environment]}）`;
}

function countConditionLeaves(
  group: Extract<NodeConfig | GraphNode["config"], { kind: "route" }>["rules"][number]["condition"],
): { leaves: number; nested: boolean } {
  let leaves = 0;
  let nested = false;
  for (const item of group.items) {
    if (item.kind === "group") {
      nested = true;
      const sub = countConditionLeaves(item);
      leaves += sub.leaves;
    } else {
      leaves += 1;
    }
  }
  return { leaves, nested };
}

/**
 * 节点摘要，接受已保存修订的节点配置或编辑中的草稿配置。
 */
export function nodeSummary(config: NodeConfig | GraphNode["config"], catalog: SummaryCatalog): string {
  const c = config;
  switch (c.kind) {
    case "trigger":
      return c.name || "未命名入口";
    case "source":
      return strategyLabel({ plugin_id: c.plugin_id, strategy_id: c.strategy_id }, catalog);
    case "positions":
      if (!c.unit_ids.length) return "未选单元";
      return c.unit_ids.length <= 2
        ? `${c.unit_ids.map((id) => unitLabel(id, catalog)).join("、")} 持仓`
        : `${c.unit_ids.length} 个单元的持仓`;
    case "securities":
      if (!c.securities.length) return "未指定股票";
      return c.securities.length <= 2
        ? c.securities.map((s) => s.name || `${s.market}.${s.code}`).join("、")
        : `${c.securities.length} 只指定股票`;
    case "route": {
      if (c.rules.length === 1) {
        const rule = c.rules[0]!;
        const { leaves, nested } = countConditionLeaves(rule.condition);
        return `${leaves} 个条件${nested ? "（含子组）" : ""} · ${rule.condition.combine === "all" ? "全部满足" : "任一满足"}`;
      }
      const modeLabel = c.match_mode === "independent" ? "独立匹配" : "互斥匹配";
      return `${modeLabel} · ${c.rules.length} 路`;
    }
    case "set":
      return SET_LABEL[c.operation] ?? c.operation;
    case "sort":
      return `${SORT_LABEL[c.method]} · ${c.terms.length} 项`;
    case "take":
      return `取前 ${c.count} 只`;
    case "buy":
      if (!c.unit_ids.length) return "未选单元";
      return c.unit_ids.length <= 2
        ? `买入到 ${c.unit_ids.map((id) => unitLabel(id, catalog)).join("、")}`
        : `买入到 ${c.unit_ids.length} 个单元`;
    case "sell":
      return "卖出原单元持仓";
  }
}
