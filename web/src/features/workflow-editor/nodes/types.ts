import type { LucideIcon } from "lucide-react";
import type { ComponentType } from "react";

import type { Definition, GraphNode, StrategyGroup, Unit, Watchlist } from "@/shared/api/resources";

import type { GraphWarning, NodeConfig, NodeKind } from "../lib/graph";
import type { NodeSummaryLines, SummaryCatalog } from "../lib/node-summary-helpers";
import type { EditorContext } from "../value-spec-editor";

export interface Catalog {
  strategies: StrategyGroup[];
  units: Unit[];
  formulas: Definition[];
  watchlists?: Watchlist[];
}

export interface NodeInputBinding {
  edgeId?: string;
  sourceNodeId?: string;
  sourcePortId?: string;
  targetPortId: string;
  label: string;
  targetPortLabel?: string;
}

export interface RouteEditorContext {
  focusedPortId?: string;
  onFocusPort?: (portId: string) => void;
  outgoingCountByPort?: ReadonlyMap<string, number>;
  onDeleteRule?: (portId: string) => void;
  warnings?: readonly GraphWarning[];
}

export type NodeConfigOf<K extends NodeKind> = Extract<NodeConfig, { kind: K }>;
export type AnyNodeConfigOf<K extends NodeKind> = Extract<NodeConfig | GraphNode["config"], { kind: K }>;

export interface NodeVisual {
  icon: LucideIcon;
  tone: string;
}

export interface NodeInspectorProps<K extends NodeKind = NodeKind> {
  config: NodeConfigOf<K>;
  onChange: (next: NodeConfig) => void;
  catalog: Catalog;
  inputs: NodeInputBinding[];
  connectedOutputPorts?: ReadonlySet<string>;
  routeContext?: RouteEditorContext;
  editorContext?: EditorContext;
  hasTradePath?: boolean;
}

export interface NodeDescriptor<K extends NodeKind = NodeKind> {
  kind: K;
  visual: NodeVisual;
  resolveVisual?: (action?: string | null) => NodeVisual;
  summary: (config: AnyNodeConfigOf<K>, catalog: SummaryCatalog) => string;
  summaryLines: (config: AnyNodeConfigOf<K>, catalog: SummaryCatalog) => NodeSummaryLines;
  Inspector: ComponentType<NodeInspectorProps<K>>;
}
