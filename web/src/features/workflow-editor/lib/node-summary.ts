import type { GraphNode } from "@/shared/api/resources";

import type { NodeConfig, NodeKind } from "./graph";
import {
  nodeDisplayTitle,
  SET_LABEL,
  SORT_LABEL,
  strategyLabel,
  unitLabel,
  unitLabelWithType,
  watchlistLabel,
  type NodeSummaryLines,
  type SummaryCatalog,
} from "./node-summary-helpers";
import { NODE_REGISTRY } from "../nodes/registry";

export {
  nodeDisplayTitle,
  SET_LABEL,
  SORT_LABEL,
  strategyLabel,
  unitLabel,
  unitLabelWithType,
  watchlistLabel,
  type NodeSummaryLines,
  type SummaryCatalog,
};

export function nodeSummary(
  config: NodeConfig | GraphNode["config"],
  catalog: SummaryCatalog,
): string {
  const descriptor = NODE_REGISTRY[config.kind as NodeKind];
  return descriptor.summary(config as never, catalog);
}

export function nodeSummaryLines(
  config: NodeConfig | GraphNode["config"],
  catalog: SummaryCatalog,
): NodeSummaryLines {
  const descriptor = NODE_REGISTRY[config.kind as NodeKind];
  return descriptor.summaryLines(config as never, catalog);
}
