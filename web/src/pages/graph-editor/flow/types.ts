import type { ResultStatus } from "@/api/resources";
import {
  inputPorts,
  outputPorts,
  type CanvasAnnotation,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeKind,
} from "@/lib/graph";
import type { NodeSummaryLines } from "@/lib/node-summary";
import type { Tone } from "@/lib/labels";
import { isRouteIncomputableHidden, isRouteOtherHidden } from "@/lib/route-rules";
import type { Definition } from "@/api/resources";

export const NODE_W = 240;
export const ROUTE_NODE_W = 268;
export const ROUTE_RUN_NODE_W = 300;
export const NODE_HEADER_H = 38;
export const NODE_BODY_H = 44;
export const NODE_SHELL_PAD_B = 8;
export const NODE_ROW_GAP = 4;
export const NODE_H = NODE_HEADER_H + NODE_BODY_H + NODE_SHELL_PAD_B;
export const ROUTE_HEADER_H = NODE_HEADER_H;
export const ROUTE_ROW_H = 42;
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
    const count = n.config.rules.length + (showOther ? 1 : 0) + (showInc ? 1 : 0);
    return (
      NODE_HEADER_H +
      n.config.rules.length * ROUTE_ROW_H +
      (showOther ? ROUTE_FOOTER_ROW_H : 0) +
      (showInc ? ROUTE_FOOTER_ROW_H : 0) +
      Math.max(0, count - 1) * NODE_ROW_GAP +
      NODE_SHELL_PAD_B +
      16
    );
  }
  const maxPorts = Math.max(inputPorts(n.config).length, outputPorts(n.config).length);
  return maxPorts > 1
    ? NODE_HEADER_H + maxPorts * SET_PORT_ROW_H + (maxPorts - 1) * NODE_ROW_GAP + NODE_SHELL_PAD_B
    : NODE_H;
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

/** 运行模式下单个输出端口的统计叠加数据。 */
export type PortStatOverlay = {
  portId: string;
  total: number;
  skippedTotal: number;
  status: ResultStatus;
  ratioPercent?: number;
  connected: boolean;
  abnormal?: boolean;
};

/** 成员实际路径追溯高亮集合。 */
export type PathHighlight = {
  nodeIds: Set<string>;
  portKeys: Set<string>;
  edgeIds: Set<string>;
};

/** 触发入口节点的顶栏状态胶囊数据。 */
export type TriggerNodeOverlay = {
  statusLabel: string;
  tone: Tone;
  pulse?: boolean;
  title?: string;
};

/** 在节点右上角标记参与状态；quiet 为静默微字（如未参与本轮）。 */
export type Overlay = {
  label?: string;
  tone: Tone;
  count?: string;
  /** 数值形式的输出计数，用于自动推导下游数据连线的漏斗计数胶囊。 */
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
  /** 是否允许编辑（拖节点、连线、改注释、插入节点）。未传时按是否提供 onConnect 判断。 */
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
