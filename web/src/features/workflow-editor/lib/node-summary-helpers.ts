import type { GraphNode, StrategyGroup, Unit, Watchlist } from "@/shared/api/resources";
import { shortId } from "@/shared/lib/format";
import { ENVIRONMENT_LABEL, TRADE_ACTION_LABEL } from "@/shared/lib/labels";
import { formatSourceIdLabel, formatSourceRefLabel, type SourceRef } from "@/shared/lib/source-catalog";

import type { DraftNode } from "./graph";

export interface SummaryCatalog {
  strategies: StrategyGroup[];
  units: Unit[];
  watchlists?: Watchlist[];
}

export interface NodeSummaryLines {
  primary: string;
  secondary?: string;
  unconfigured?: boolean;
}

export const SET_LABEL = {
  union: "并集",
  intersection: "交集",
  difference: "差集",
} as const;

export const SORT_LABEL = {
  single: "单项",
  lexicographic: "同值再比",
  weighted: "加权评分",
} as const;

export function strategyLabel(ref: string | SourceRef, catalog: SummaryCatalog): string {
  if (typeof ref === "string") return formatSourceIdLabel(ref, catalog.strategies);
  return formatSourceRefLabel(ref, catalog.strategies);
}

export function unitLabel(id: string, catalog: SummaryCatalog): string {
  return catalog.units.find((u) => u.unit_id === id)?.config.name ?? shortId(id, "U-");
}

export function watchlistLabel(id: string, catalog: SummaryCatalog): string {
  return catalog.watchlists?.find((w) => w.watchlist_id === id)?.name ?? shortId(id, "WL-");
}

export function unitLabelWithType(id: string, catalog: SummaryCatalog): string {
  const unit = catalog.units.find((u) => u.unit_id === id);
  if (!unit) return shortId(id, "U-");
  return `${unit.config.name}（${ENVIRONMENT_LABEL[unit.environment]}）`;
}

export function nodeDisplayTitle(
  node: Pick<DraftNode | GraphNode, "name" | "config">,
  kindName: (kind: string) => string,
): string {
  const custom = (node.name ?? "").trim();
  if (custom) return custom;
  if (node.config.kind === "trigger" && node.config.name.trim()) {
    return node.config.name.trim();
  }
  if (node.config.kind === "trade") {
    return TRADE_ACTION_LABEL[node.config.action] ?? kindName(node.config.kind);
  }
  return kindName(node.config.kind);
}
