import type { ReactNode } from "react";

import type { Definition, ResultStatus } from "@/shared/api/resources";
import {
  NODE_H,
  NODE_HEADER_H,
  NODE_W,
  ROUTE_FOOTER_ROW_H,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_NODE_W,
  ROUTE_OTHER_PORT_ID,
  ROUTE_ROW_H,
  isRouteSpecialExitVisible,
  nodeHeight,
  nodeWidth,
  type CanvasAnnotation,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeDimensions,
  type NodeKind,
  type RouteExitActivity,
} from "@/features/workflow-editor/lib/graph";
import type { Tone } from "@/shared/lib/labels";
import type { NodeSummaryLines } from "@/features/workflow-editor/lib/node-summary";

export {
  NODE_H,
  NODE_HEADER_H,
  NODE_W,
  ROUTE_FOOTER_ROW_H,
  ROUTE_NODE_W,
  ROUTE_ROW_H,
  isRouteSpecialExitVisible,
  nodeHeight,
  nodeWidth,
  type NodeDimensions,
  type RouteExitActivity,
};

export const NODE_DRAG_MIME = "application/x-tradedag-node-kind";

export type Selection =
  | { node: string; portId?: string }
  | { nodes: string[] }
  | { edge: string }
  | { annotation: string }
  | undefined;

export function selectedNodeIds(sel: Selection): string[] {
  if (!sel) return [];
  if ("node" in sel) return [sel.node];
  if ("nodes" in sel) return sel.nodes;
  return [];
}

export function isNodeSelected(sel: Selection, id: string): boolean {
  if (!sel) return false;
  if ("node" in sel) return sel.node === id;
  if ("nodes" in sel) return sel.nodes.includes(id);
  return false;
}

export function normalizeNodeSelection(ids: Iterable<string>): Selection {
  const unique = [...new Set(ids)];
  if (unique.length === 0) return undefined;
  if (unique.length === 1) return { node: unique[0]! };
  return { nodes: unique };
}

export type PortStatOverlay = {
  portId: string;
  total: number;
  skippedTotal: number;
  status: ResultStatus;
  ratioPercent?: number;
  connected: boolean;
  abnormal?: boolean;
};

export function routeExitActivityFromPorts(
  ports?: Record<string, PortStatOverlay>,
): RouteExitActivity | undefined {
  if (!ports) return undefined;
  const other = ports[ROUTE_OTHER_PORT_ID];
  const inc = ports[ROUTE_INCOMPUTABLE_PORT_ID];
  return {
    otherActive: Boolean(other && (other.total > 0 || other.abnormal)),
    incomputableActive: Boolean(inc && (inc.total > 0 || inc.abnormal)),
  };
}

export type PathHighlight = {
  nodeIds: Set<string>;
  portKeys: Set<string>;
  edgeIds: Set<string>;
};

export type TriggerNodeOverlay = {
  statusLabel: string;
  tone: Tone;
  pulse?: boolean;
  title?: string;
};

export type Overlay = {
  label?: string;
  tone: Tone;
  count?: string;
  outputTotal?: number;
  title?: string;
  quiet?: boolean;
  inputTotal?: number;
  known?: boolean;
  abnormal?: boolean;
  ports?: Record<string, PortStatOverlay>;
};

export type CanvasContextMenuEvent =
  | { kind: "node"; nodeId: string; clientX: number; clientY: number }
  | { kind: "edge"; edgeId: string; clientX: number; clientY: number }
  | { kind: "pane"; worldPos: { x: number; y: number }; clientX: number; clientY: number };

export interface CanvasHandle {
  fit: () => void;
  focusNode: (nodeId: string) => void;
  getViewportCenter: () => { x: number; y: number };
  getPointerWorldPos: () => { x: number; y: number } | null;
  getMeasuredSizes: () => Map<string, NodeDimensions>;
}

export interface CanvasProps {
  graph: Graph;
  kindName: (kind: string) => string;
  summary: (id: string) => string;
  summaryLines?: (id: string) => NodeSummaryLines;
  selection: Selection;
  flagged?: Set<string>;
  overlay?: Map<string, Overlay>;
  triggerOverlay?: Map<string, TriggerNodeOverlay>;
  highlight?: PathHighlight;
  formulas?: readonly Definition[];
  editable?: boolean;
  fitKey?: string;
  autoResolveCollisions?: boolean;
  topLeftPanel?: ReactNode;
  topCenterPanel?: ReactNode;
  bottomLeftPanel?: ReactNode;
  bottomCenterPanel?: ReactNode;
  onSelect?: (selection: Selection) => void;
  onDoubleClickNode?: (nodeId: string) => void;
  onRunToNode?: (nodeId: string) => void;
  onMove?: (id: string, x: number, y: number) => void;
  onMoveNodes?: (moves: Array<{ id: string; x: number; y: number }>) => void;
  onMoveGroup?: (
    annotationId: string,
    pos: { x: number; y: number },
    nodeMoves: Array<{ id: string; x: number; y: number }>,
    annotationMoves: Array<{ id: string; x: number; y: number }>,
  ) => void;
  onConnect?: (
    from: string,
    fromPort: string,
    to: string,
    toPort: string,
  ) => void;
  onReconnectEdge?: (
    oldEdgeId: string,
    next: { from: string; fromPort: string; to: string; toPort: string },
  ) => void;
  onDeleteEdge?: (edgeId: string) => void;
  onInsertOnEdge?: (edgeId: string, screenPos: { x: number; y: number }) => void;
  onDropLink?: (
    sourceId: string,
    worldPos: { x: number; y: number },
    screenPos: { x: number; y: number },
    sourcePortId?: string,
  ) => void;
  onQuickAddFrom?: (
    sourceId: string,
    screenPos: { x: number; y: number },
    sourcePortId?: string,
  ) => void;
  onQuickAddAt?: (
    worldPos: { x: number; y: number },
    screenPos: { x: number; y: number },
  ) => void;
  onDropNodeKind?: (kind: NodeKind, worldPos: { x: number; y: number }) => void;
  onAddRouteRule?: (nodeId: string) => void;
  onRenameRouteRule?: (nodeId: string, portId: string, name: string) => void;
  onUpdateAnnotation?: (annotationId: string, patch: Partial<CanvasAnnotation>) => void;
  onDeleteAnnotation?: (annotationId: string) => void;
  onContextMenu?: (event: CanvasContextMenuEvent) => void;
}

export interface WorkflowNodeData extends Record<string, unknown> {
  draftNode: DraftNode;
  edges: readonly Edge[];
  kindLabel: string;
  summaryText: string;
  summaryLines?: NodeSummaryLines;
  selected: boolean;
  focusedPortId?: string;
  flagged: boolean;
  overlay?: Overlay;
  triggerOverlay?: TriggerNodeOverlay;
  highlight?: PathHighlight;
  formulas?: readonly Definition[];
  editable: boolean;
  onSelectPort?: (nodeId: string, portId: string) => void;
  onQuickAddFrom?: (
    sourceId: string,
    screenPos: { x: number; y: number },
    sourcePortId?: string,
  ) => void;
  onRunToNode?: (nodeId: string) => void;
  onAddRouteRule?: (nodeId: string) => void;
  onRenameRouteRule?: (nodeId: string, portId: string, name: string) => void;
}

export interface AnnotationNodeData extends Record<string, unknown> {
  annotation: CanvasAnnotation;
  editable: boolean;
  selected: boolean;
  onUpdate?: (annotationId: string, patch: Partial<CanvasAnnotation>) => void;
  onDelete?: (annotationId: string) => void;
}

export interface WorkflowEdgeData extends Record<string, unknown> {
  edge: Edge;
  editable: boolean;
  isSelected: boolean;
  isHighlighted: boolean;
  hasHighlight: boolean;
  funnelCount?: number;
  funnelKnown?: boolean;
  funnelAbnormal?: boolean;
  onInsertOnEdge?: (edgeId: string, screenPos: { x: number; y: number }) => void;
  onDeleteEdge?: (edgeId: string) => void;
}
