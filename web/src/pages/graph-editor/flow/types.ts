import type { Definition, ResultStatus } from "@/api/resources";
import {
  inputPorts,
  outputPorts,
  type CanvasAnnotation,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeKind,
} from "@/lib/graph";
import type { Tone } from "@/lib/labels";
import type { NodeSummaryLines } from "@/lib/node-summary";
import { isRouteIncomputableHidden, isRouteOtherHidden } from "@/lib/route-rules";

export const NODE_W = 240;
export const ROUTE_NODE_W = 268;
export const ROUTE_RUN_NODE_W = 300;
export const NODE_HEADER_H = 40;
export const NODE_BODY_H = 46;
export const NODE_SHELL_PAD_B = 4;
export const NODE_ROW_GAP = 0;
export const NODE_H = NODE_HEADER_H + NODE_BODY_H + NODE_SHELL_PAD_B;
export const ROUTE_HEADER_H = NODE_HEADER_H;
export const ROUTE_ROW_H = 44;
export const ROUTE_FOOTER_ROW_H = 28;
export const SET_PORT_ROW_H = 30;
export const NODE_DRAG_MIME = "application/x-tradedag-node-kind";

export function nodeWidth(n: Pick<DraftNode, "config">, hasRunPorts = false): number {
  if (n.config.kind === "route") return hasRunPorts ? ROUTE_RUN_NODE_W : ROUTE_NODE_W;
  return NODE_W;
}

export function nodeHeight(
  n: Pick<DraftNode, "config"> & { node_id?: string },
  edges: readonly Edge[] = [],
  hasRunPorts = false,
): number {
  if (n.config.kind === "route") {
    const showOther = hasRunPorts || !isRouteOtherHidden(n.config, n.node_id ?? "", edges);
    const showInc = hasRunPorts || !isRouteIncomputableHidden(n.config, n.node_id ?? "", edges);
    return (
      NODE_HEADER_H +
      n.config.rules.length * ROUTE_ROW_H +
      (showOther ? ROUTE_FOOTER_ROW_H : 0) +
      (showInc ? ROUTE_FOOTER_ROW_H : 0) +
      ROUTE_FOOTER_ROW_H
    );
  }
  const inCount = inputPorts(n.config).length;
  const outCount = outputPorts(n.config).length;
  if (outCount > 1) {
    return NODE_HEADER_H + NODE_BODY_H + outCount * ROUTE_FOOTER_ROW_H;
  }
  if (inCount > 1) {
    return NODE_HEADER_H + inCount * SET_PORT_ROW_H;
  }
  return NODE_H;
}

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
  onSelect?: (selection: Selection) => void;
  onDoubleClickNode?: (nodeId: string) => void;
  onRunToNode?: (nodeId: string) => void;
  onMove?: (id: string, x: number, y: number) => void;
  onMoveNodes?: (moves: Array<{ id: string; x: number; y: number }>) => void;
  onConnect?: (
    from: string,
    fromPort: string,
    to: string,
    toPort: string,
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
  onReorderRouteRules?: (nodeId: string, fromIndex: number, toIndex: number) => void;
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
