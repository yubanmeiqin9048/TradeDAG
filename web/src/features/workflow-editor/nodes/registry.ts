import { GitFork } from "lucide-react";

import type { NodeKind } from "../lib/graph";
import { cancelDescriptor } from "./cancel";
import { computeDescriptor } from "./compute";
import { openOrdersDescriptor } from "./open-orders";
import { positionLimitDescriptor } from "./position-limit";
import { positionsDescriptor } from "./positions";
import { routeDescriptor } from "./route";
import { securitiesDescriptor } from "./securities";
import { setDescriptor } from "./set";
import { sortDescriptor } from "./sort";
import { sourceDescriptor } from "./source";
import { takeDescriptor } from "./take";
import { tradeDescriptor } from "./trade";
import { triggerDescriptor } from "./trigger";
import type { NodeDescriptor, NodeVisual } from "./types";
import { watchlistDescriptor } from "./watchlist";
import { watchlistWriteDescriptor } from "./watchlist-write";

export type NodeRegistry = { [K in NodeKind]: NodeDescriptor<K> };

export const NODE_REGISTRY: NodeRegistry = {
  trigger: triggerDescriptor,
  source: sourceDescriptor,
  watchlist: watchlistDescriptor,
  watchlist_write: watchlistWriteDescriptor,
  positions: positionsDescriptor,
  open_orders: openOrdersDescriptor,
  securities: securitiesDescriptor,
  compute: computeDescriptor,
  route: routeDescriptor,
  sort: sortDescriptor,
  take: takeDescriptor,
  set: setDescriptor,
  position_limit: positionLimitDescriptor,
  trade: tradeDescriptor,
  cancel: cancelDescriptor,
};

const FALLBACK_VISUAL: NodeVisual = {
  icon: GitFork,
  tone: "bg-inset text-muted-foreground ring-border-soft",
};

export function getNodeDescriptor<K extends NodeKind>(kind: K): NodeDescriptor<K> {
  return NODE_REGISTRY[kind];
}

export function getNodeVisual(kind: string, action?: string | null): NodeVisual {
  const descriptor = NODE_REGISTRY[kind as NodeKind];
  if (!descriptor) {
    if (kind === "buy" || kind === "sell" || kind === "rebalance") {
      return tradeDescriptor.resolveVisual?.(kind) ?? tradeDescriptor.visual;
    }
    return FALLBACK_VISUAL;
  }
  return descriptor.resolveVisual ? descriptor.resolveVisual(action) : descriptor.visual;
}
