/**
 * 节点一句话摘要：画布节点副标题、节点结果表与图编辑器共用，
 * 保证「运行」与「编辑图」两种模式下同一节点显示相同的文字。
 * 目录未读到时回退为短身份；未选择时如实写「未选…」，不把空值当成名称。
 */
import type { GraphNode, Strategy, Unit } from "@/api/workbench";
import { shortId } from "@/lib/format";
import type { NodeConfig } from "@/lib/graph";

/** 摘要需要的目录：策略名称与交易单元名称。 */
export interface SummaryCatalog {
  strategies: Strategy[];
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
 * 策略显示名。
 *
 * :param id: 策略身份
 * :param catalog: 策略与单元目录
 * :return: 目录中的名称；目录里没有时返回原身份
 */
export function strategyLabel(id: string, catalog: SummaryCatalog): string {
  return catalog.strategies.find((s) => s.strategy_id === id)?.name ?? id;
}

/**
 * 交易单元显示名。
 *
 * :param id: 单元身份
 * :param catalog: 策略与单元目录
 * :return: 目录中的名称；目录里没有时返回 `U-` 前缀的短身份
 */
export function unitLabel(id: string, catalog: SummaryCatalog): string {
  return catalog.units.find((u) => u.unit_id === id)?.config.name ?? shortId(id, "U-");
}

/**
 * 节点摘要，接受已保存修订的节点配置或编辑中的草稿配置。
 *
 * :param config: 节点配置
 * :param catalog: 策略与单元目录
 * :return: 显示在节点名称下方的一句话
 */
export function nodeSummary(config: NodeConfig | GraphNode["config"], catalog: SummaryCatalog): string {
  const c = config;
  switch (c.kind) {
    case "trigger":
      return c.name || "未命名入口";
    case "source":
      return c.strategy_id ? strategyLabel(c.strategy_id, catalog) : "未选策略";
    case "positions":
      if (!c.unit_ids.length) return "未选单元";
      return c.unit_ids.length <= 2
        ? `${c.unit_ids.map((id) => unitLabel(id, catalog)).join("、")} 持仓`
        : `${c.unit_ids.length} 个单元的持仓`;
    case "filter":
      return `${c.conditions.length} 个条件 · ${c.combine === "all" ? "全部满足" : "任一满足"}`;
    case "set":
      return SET_LABEL[c.operation] ?? c.operation;
    case "sort":
      return `${SORT_LABEL[c.method]} · ${c.terms.length} 项`;
    case "take":
      return `取前 ${c.count} 只`;
    case "buy":
      return c.unit_id ? `买入到 ${unitLabel(c.unit_id, catalog)}` : "未选单元";
    case "sell":
      return "卖出原单元持仓";
  }
}
