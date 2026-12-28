import {
  Background,
  BackgroundVariant,
  ConnectionLineType,
  MarkerType,
  MiniMap,
  Panel,
  ReactFlow,
  ReactFlowProvider,
  SelectionMode,
  useNodesInitialized,
  useReactFlow,
  useViewport,
  type Connection,
  type Edge as RFEdge,
  type EdgeTypes,
  type FinalConnectionState,
  type Node as RFNode,
  type NodeTypes,
  type OnConnectStartParams,
  type OnNodeDrag,
  type OnNodesChange,
  type OnReconnect,
} from "@xyflow/react";
import { Map as MapIcon, Maximize, Minus, Plus } from "lucide-react";
import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
  type DragEvent,
  type MouseEvent as ReactMouseEvent,
} from "react";

import { Separator } from "@/shared/ui/separator";
import { Toggle } from "@/shared/ui/toggle-group";
import { Tip } from "@/shared/ui/tooltip";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  canConnectPorts,
  resolveNodeCollisions,
  type DraftNode,
  type Edge,
  type NodeDimensions,
  type NodeKind,
  type RouteExitActivity,
} from "@/features/workflow-editor/lib/graph";

import { AnnotationNode } from "./flow/annotation-node";
import { KindIcon } from "./flow/kind-icon";
import {
  NODE_DRAG_MIME,
  NODE_H,
  NODE_HEADER_H,
  NODE_W,
  ROUTE_FOOTER_ROW_H,
  ROUTE_NODE_W,
  ROUTE_ROW_H,
  isNodeSelected,
  nodeHeight,
  nodeWidth,
  normalizeNodeSelection,
  routeExitActivityFromPorts,
  selectedNodeIds,
  type AnnotationNodeData,
  type CanvasContextMenuEvent,
  type CanvasHandle,
  type CanvasProps,
  type Overlay,
  type PathHighlight,
  type PortStatOverlay,
  type Selection,
  type TriggerNodeOverlay,
  type WorkflowEdgeData,
  type WorkflowNodeData,
} from "./flow/types";
import { WorkflowEdge } from "./flow/workflow-edge";
import { WorkflowNode } from "./flow/workflow-node";

export {
  KindIcon,
  NODE_DRAG_MIME,
  NODE_H,
  NODE_HEADER_H,
  NODE_W,
  ROUTE_FOOTER_ROW_H,
  ROUTE_NODE_W,
  ROUTE_ROW_H,
  isNodeSelected,
  nodeHeight,
  nodeWidth,
  normalizeNodeSelection,
  selectedNodeIds,
  type CanvasContextMenuEvent,
  type CanvasHandle,
  type CanvasProps,
  type NodeDimensions,
  type Overlay,
  type PathHighlight,
  type PortStatOverlay,
  type Selection,
  type TriggerNodeOverlay,
};

const NODE_TYPES: NodeTypes = {
  workflowNode: WorkflowNode as unknown as NodeTypes[string],
  annotationNode: AnnotationNode as unknown as NodeTypes[string],
};

const EDGE_TYPES: EdgeTypes = {
  workflowEdge: WorkflowEdge as unknown as EdgeTypes[string],
};

const MIN_ZOOM = 0.25;
const MAX_ZOOM = 2;
const SNAP_GRID: [number, number] = [8, 8];
const ANNOTATION_NODE_PREFIX = "ann::";

function snapTo8(value: number): number {
  return Math.round(value / 8) * 8;
}

function toRfAnnotationId(annotationId: string): string {
  return `${ANNOTATION_NODE_PREFIX}${annotationId}`;
}

function fromRfAnnotationId(rfId: string): string | null {
  return rfId.startsWith(ANNOTATION_NODE_PREFIX)
    ? rfId.slice(ANNOTATION_NODE_PREFIX.length)
    : null;
}

function extractClientPoint(ev: MouseEvent | TouchEvent): { x: number; y: number } {
  if ("changedTouches" in ev) {
    const touch = ev.changedTouches[0] ?? ev.touches[0];
    return { x: touch?.clientX ?? 0, y: touch?.clientY ?? 0 };
  }
  return { x: ev.clientX, y: ev.clientY };
}

function resolveEdgeFunnel(
  edge: Edge,
  overlay?: Map<string, Overlay>,
): { count?: number; known: boolean; abnormal: boolean } {
  if (edge.kind !== "data" || !overlay) {
    return { known: false, abnormal: false };
  }
  const srcOverlay = overlay.get(edge.source_node_id);
  if (!srcOverlay || srcOverlay.quiet) {
    return { known: false, abnormal: false };
  }
  const portStat = srcOverlay.ports?.[edge.source_port_id];
  if (portStat) {
    const known = portStat.status === "succeeded" || portStat.status === "partial";
    return {
      count: known ? portStat.total : undefined,
      known,
      abnormal: Boolean(
        portStat.abnormal ||
          (edge.source_port_id === ROUTE_INCOMPUTABLE_PORT_ID && known && portStat.total > 0),
      ),
    };
  }
  if (srcOverlay.known && srcOverlay.outputTotal !== undefined) {
    return {
      count: srcOverlay.outputTotal,
      known: true,
      abnormal: Boolean(srcOverlay.abnormal),
    };
  }
  if (srcOverlay.known && srcOverlay.count) {
    const match = srcOverlay.count.match(/^(\d+)/);
    if (match) {
      return {
        count: Number.parseInt(match[1]!, 10),
        known: true,
        abnormal: Boolean(srcOverlay.abnormal),
      };
    }
  }
  return { known: false, abnormal: Boolean(srcOverlay.abnormal) };
}

function CanvasBottomControls({
  hasNodes,
  showMinimap,
  onToggleMinimap,
  onFit,
}: {
  hasNodes: boolean;
  showMinimap: boolean;
  onToggleMinimap: (next: boolean) => void;
  onFit: () => void;
}) {
  const rf = useReactFlow();
  const { zoom } = useViewport();

  return (
    <Panel position="bottom-right" className="!m-3 flex flex-col items-end gap-2">
      <div className="flex items-center gap-0.5 rounded-lg border border-border bg-card/95 p-0.5 shadow-control backdrop-blur-xs">
        <Tip content="缩小（滚轮向下）">
          <button
            type="button"
            aria-label="缩小"
            className="grid size-7 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:opacity-40"
            disabled={zoom <= MIN_ZOOM + 0.01}
            onClick={() => void rf.zoomOut({ duration: 150 })}
          >
            <Minus className="size-3.5" />
          </button>
        </Tip>
        <Tip content="恢复 100% 视图">
          <button
            type="button"
            aria-label="恢复 100%"
            className="h-7 w-12 rounded-md font-mono text-2xs text-body tabular-nums transition-colors hover:bg-accent"
            onClick={() => void rf.zoomTo(1, { duration: 150 })}
          >
            {Math.round(zoom * 100)}%
          </button>
        </Tip>
        <Tip content="放大（滚轮向上）">
          <button
            type="button"
            aria-label="放大"
            className="grid size-7 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:opacity-40"
            disabled={zoom >= MAX_ZOOM - 0.01}
            onClick={() => void rf.zoomIn({ duration: 150 })}
          >
            <Plus className="size-3.5" />
          </button>
        </Tip>
        <Separator orientation="vertical" className="mx-0.5 h-3.5" />
        <Tip content="适应窗口：居中收拢整张图（F）">
          <button
            type="button"
            className="flex h-7 items-center gap-1 rounded-md px-2 text-2xs font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:opacity-40"
            disabled={!hasNodes}
            onClick={onFit}
          >
            <Maximize className="size-3" />
            适应
          </button>
        </Tip>
        <Tip content={showMinimap ? "隐藏小地图" : "显示小地图"}>
          <Toggle
            aria-label={showMinimap ? "隐藏小地图" : "显示小地图"}
            pressed={showMinimap}
            disabled={!hasNodes}
            onPressedChange={onToggleMinimap}
            className="grid size-7 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:opacity-40 data-pressed:bg-accent data-pressed:text-foreground"
          >
            <MapIcon className="size-3.5" />
          </Toggle>
        </Tip>
      </div>
    </Panel>
  );
}

const CanvasInner = forwardRef<CanvasHandle, CanvasProps>(function CanvasInner(
  {
    graph,
    kindName,
    summary,
    summaryLines,
    selection,
    flagged,
    overlay,
    triggerOverlay,
    highlight,
    formulas,
    editable: editableProp,
    fitKey,
    autoResolveCollisions,
    topLeftPanel,
    topCenterPanel,
    bottomLeftPanel,
    bottomCenterPanel,
    onSelect,
    onDoubleClickNode,
    onRunToNode,
    onMove,
    onMoveNodes,
    onMoveGroup,
    onConnect,
    onReconnectEdge,
    onDeleteEdge,
    onInsertOnEdge,
    onDropLink,
    onQuickAddFrom,
    onQuickAddAt,
    onDropNodeKind,
    onAddRouteRule,
    onRenameRouteRule,
    onUpdateAnnotation,
    onDeleteAnnotation,
    onContextMenu,
  },
  ref,
) {
  const editable = editableProp ?? Boolean(onConnect || onMove || onMoveNodes);
  const shouldResolveCollisions = autoResolveCollisions ?? !editable;
  const rf = useReactFlow();
  const nodesInitialized = useNodesInitialized();
  const wrapperRef = useRef<HTMLDivElement>(null);
  const pointerClientRef = useRef<{ x: number; y: number } | null>(null);
  const connectStartRef = useRef<OnConnectStartParams | null>(null);
  const reconnectingEdgeIdRef = useRef<string | null>(null);
  const didConnectRef = useRef(false);
  const [showMinimap, setShowMinimap] = useState(false);
  const [dragPositions, setDragPositions] = useState<Record<string, { x: number; y: number }>>({});
  const [resizeSizes, setResizeSizes] = useState<Record<string, NodeDimensions>>({});
  const [nodeMeasured, setNodeMeasured] = useState<Record<string, NodeDimensions>>({});
  const nodeMeasuredRef = useRef<Record<string, NodeDimensions>>({});

  const callbacksRef = useRef({
    onSelect,
    onUpdateAnnotation,
    onDeleteAnnotation,
    onQuickAddFrom,
    onRunToNode,
    onAddRouteRule,
    onRenameRouteRule,
    onInsertOnEdge,
    onDeleteEdge,
  });
  callbacksRef.current = {
    onSelect,
    onUpdateAnnotation,
    onDeleteAnnotation,
    onQuickAddFrom,
    onRunToNode,
    onAddRouteRule,
    onRenameRouteRule,
    onInsertOnEdge,
    onDeleteEdge,
  };

  const hasUpdateAnnotation = Boolean(onUpdateAnnotation);
  const hasDeleteAnnotation = Boolean(onDeleteAnnotation);
  const hasQuickAddFrom = Boolean(onQuickAddFrom);
  const hasRunToNode = Boolean(onRunToNode);
  const hasAddRouteRule = Boolean(onAddRouteRule);
  const hasRenameRouteRule = Boolean(onRenameRouteRule);
  const hasInsertOnEdge = Boolean(onInsertOnEdge);
  const hasDeleteEdge = Boolean(onDeleteEdge);

  const stableUpdateAnnotation = useCallback<NonNullable<CanvasProps["onUpdateAnnotation"]>>(
    (annotationId, patch) => {
      callbacksRef.current.onUpdateAnnotation?.(annotationId, patch);
    },
    [],
  );
  const stableDeleteAnnotation = useCallback<NonNullable<CanvasProps["onDeleteAnnotation"]>>(
    (annotationId) => {
      callbacksRef.current.onDeleteAnnotation?.(annotationId);
    },
    [],
  );
  const stableQuickAddFrom = useCallback<NonNullable<CanvasProps["onQuickAddFrom"]>>(
    (sourceId, screenPos, sourcePortId) => {
      callbacksRef.current.onQuickAddFrom?.(sourceId, screenPos, sourcePortId);
    },
    [],
  );
  const stableRunToNode = useCallback<NonNullable<CanvasProps["onRunToNode"]>>(
    (nodeId) => {
      callbacksRef.current.onRunToNode?.(nodeId);
    },
    [],
  );
  const stableAddRouteRule = useCallback<NonNullable<CanvasProps["onAddRouteRule"]>>(
    (nodeId) => {
      callbacksRef.current.onAddRouteRule?.(nodeId);
    },
    [],
  );
  const stableRenameRouteRule = useCallback<NonNullable<CanvasProps["onRenameRouteRule"]>>(
    (nodeId, portId, name) => {
      callbacksRef.current.onRenameRouteRule?.(nodeId, portId, name);
    },
    [],
  );
  const stableInsertOnEdge = useCallback<NonNullable<CanvasProps["onInsertOnEdge"]>>(
    (edgeId, screenPos) => {
      callbacksRef.current.onInsertOnEdge?.(edgeId, screenPos);
    },
    [],
  );
  const stableDeleteEdge = useCallback<NonNullable<CanvasProps["onDeleteEdge"]>>(
    (edgeId) => {
      callbacksRef.current.onDeleteEdge?.(edgeId);
    },
    [],
  );

  const selectedAnnotationId =
    selection && "annotation" in selection ? selection.annotation : undefined;
  const focusedPortId =
    selection && "node" in selection ? selection.portId : undefined;
  const selectedEdgeId =
    selection && "edge" in selection ? selection.edge : undefined;

  const routeActivityByNode = useMemo(() => {
    const map = new Map<string, RouteExitActivity>();
    if (!overlay) return map;
    for (const [nodeId, ov] of overlay.entries()) {
      const act = routeExitActivityFromPorts(ov.ports);
      if (act) map.set(nodeId, act);
    }
    return map;
  }, [overlay]);

  const activeRfNodeIds = useMemo(() => {
    const ids = new Set<string>();
    for (const n of graph.nodes) ids.add(n.node_id);
    for (const ann of graph.annotations ?? []) ids.add(toRfAnnotationId(ann.annotation_id));
    return ids;
  }, [graph.nodes, graph.annotations]);

  useEffect(() => {
    setNodeMeasured((prev) => {
      let pruned = false;
      const next: Record<string, NodeDimensions> = {};
      for (const [id, dims] of Object.entries(prev)) {
        if (activeRfNodeIds.has(id)) {
          next[id] = dims;
        } else {
          pruned = true;
        }
      }
      if (!pruned) return prev;
      nodeMeasuredRef.current = next;
      return next;
    });
    setResizeSizes((prev) => {
      let pruned = false;
      const next: Record<string, NodeDimensions> = {};
      for (const [id, dims] of Object.entries(prev)) {
        if (activeRfNodeIds.has(id)) {
          next[id] = dims;
        } else {
          pruned = true;
        }
      }
      return pruned ? next : prev;
    });
    setDragPositions((prev) => {
      let pruned = false;
      const next: Record<string, { x: number; y: number }> = {};
      for (const [id, pos] of Object.entries(prev)) {
        if (activeRfNodeIds.has(id)) {
          next[id] = pos;
        } else {
          pruned = true;
        }
      }
      return pruned ? next : prev;
    });
  }, [activeRfNodeIds]);

  useEffect(() => {
    if (!editable) {
      setResizeSizes((prev) => (Object.keys(prev).length > 0 ? {} : prev));
      setDragPositions((prev) => (Object.keys(prev).length > 0 ? {} : prev));
    }
  }, [editable]);

  const measuredSizes = useMemo(() => {
    const map = new Map<string, NodeDimensions>();
    for (const n of graph.nodes) {
      const dims = nodeMeasured[n.node_id];
      if (dims && dims.width > 0 && dims.height > 0) {
        map.set(n.node_id, { width: Math.round(dims.width), height: Math.round(dims.height) });
      }
    }
    return map;
  }, [graph.nodes, nodeMeasured]);

  const collisionFreePositions = useMemo(() => {
    if (!shouldResolveCollisions || graph.nodes.length <= 1) return null;
    return resolveNodeCollisions(graph.nodes, measuredSizes, {
      edges: graph.edges,
      editable,
      routeActivityByNode,
    });
  }, [
    shouldResolveCollisions,
    graph.nodes,
    graph.edges,
    measuredSizes,
    editable,
    routeActivityByNode,
  ]);

  const handleSelectPort = useCallback((nodeId: string, portId: string) => {
    callbacksRef.current.onSelect?.({ node: nodeId, portId });
  }, []);

  const rfNodes = useMemo<RFNode[]>(() => {
    const annNodes: RFNode<AnnotationNodeData>[] = (graph.annotations ?? []).map((ann) => {
      const rfId = toRfAnnotationId(ann.annotation_id);
      const isSelectedAnn = selectedAnnotationId === ann.annotation_id;
      const liveSize = resizeSizes[rfId];
      const width = liveSize?.width ?? ann.width;
      const height = liveSize?.height ?? ann.height;
      const measured = liveSize ?? nodeMeasured[rfId] ?? nodeMeasuredRef.current[rfId];
      const isGroup = ann.kind === "group";
      return {
        id: rfId,
        type: "annotationNode",
        className: isGroup ? "tradedag-group-node" : "tradedag-note-node",
        position: dragPositions[rfId] ?? { x: ann.x, y: ann.y },
        width,
        height,
        style: isGroup ? { width, height, pointerEvents: "none" } : { width, height },
        ...(isGroup ? { dragHandle: ".tradedag-group-drag-handle" } : {}),
        ...(measured ? { measured } : {}),
        ...(liveSize ? { resizing: true } : {}),
        zIndex: isGroup ? -10 : isSelectedAnn ? 15 : 5,
        selected: isSelectedAnn,
        draggable: editable,
        selectable: !isGroup,
        data: {
          annotation: ann,
          editable,
          selected: isSelectedAnn,
          onUpdate: hasUpdateAnnotation ? stableUpdateAnnotation : undefined,
          onDelete: hasDeleteAnnotation ? stableDeleteAnnotation : undefined,
        },
      };
    });

    const wfNodes: RFNode<WorkflowNodeData>[] = graph.nodes.map((n: DraftNode) => {
      const sel = isNodeSelected(selection, n.node_id);
      const nodeOverlay = overlay?.get(n.node_id);
      const routeActivity = routeActivityByNode.get(n.node_id);
      const resolvedPos = collisionFreePositions?.get(n.node_id);
      const measured = nodeMeasured[n.node_id] ?? nodeMeasuredRef.current[n.node_id];
      return {
        id: n.node_id,
        type: "workflowNode",
        position: dragPositions[n.node_id] ?? resolvedPos ?? { x: n.x, y: n.y },
        initialWidth: nodeWidth(n),
        initialHeight: nodeHeight(n, graph.edges, { editable, routeActivity }),
        ...(measured ? { measured } : {}),
        zIndex: sel ? 20 : 10,
        selected: sel,
        draggable: editable,
        selectable: true,
        data: {
          draftNode: n,
          edges: graph.edges,
          kindLabel: kindName(n.config.kind),
          summaryText: summary(n.node_id),
          summaryLines: summaryLines?.(n.node_id),
          selected: sel,
          focusedPortId: sel ? focusedPortId : undefined,
          flagged: Boolean(flagged?.has(n.node_id)),
          overlay: nodeOverlay,
          triggerOverlay: triggerOverlay?.get(n.node_id),
          highlight,
          formulas,
          editable,
          onSelectPort: handleSelectPort,
          onQuickAddFrom: hasQuickAddFrom ? stableQuickAddFrom : undefined,
          onRunToNode: hasRunToNode ? stableRunToNode : undefined,
          onAddRouteRule: hasAddRouteRule ? stableAddRouteRule : undefined,
          onRenameRouteRule: hasRenameRouteRule ? stableRenameRouteRule : undefined,
        },
      };
    });

    return [...annNodes, ...wfNodes];
  }, [
    dragPositions,
    resizeSizes,
    nodeMeasured,
    collisionFreePositions,
    routeActivityByNode,
    graph.annotations,
    graph.nodes,
    graph.edges,
    selectedAnnotationId,
    editable,
    hasUpdateAnnotation,
    stableUpdateAnnotation,
    hasDeleteAnnotation,
    stableDeleteAnnotation,
    selection,
    kindName,
    summary,
    summaryLines,
    focusedPortId,
    flagged,
    overlay,
    triggerOverlay,
    highlight,
    formulas,
    handleSelectPort,
    hasQuickAddFrom,
    stableQuickAddFrom,
    hasRunToNode,
    stableRunToNode,
    hasAddRouteRule,
    stableAddRouteRule,
    hasRenameRouteRule,
    stableRenameRouteRule,
  ]);

  const rfEdges = useMemo<RFEdge<WorkflowEdgeData>[]>(() => {
    const hasHighlight = Boolean(highlight && highlight.edgeIds.size > 0);
    return graph.edges.map((e) => {
      const funnel = resolveEdgeFunnel(e, overlay);
      const isHighlighted = Boolean(highlight?.edgeIds.has(e.edge_id));
      const isSelected = selectedEdgeId === e.edge_id;
      const markerColor =
        isHighlighted || isSelected
          ? "var(--info)"
          : funnel.abnormal
            ? "var(--warn)"
            : e.kind === "start"
              ? "var(--muted-foreground)"
              : "var(--faint)";
      return {
        id: e.edge_id,
        type: "workflowEdge",
        source: e.source_node_id,
        sourceHandle: e.source_port_id,
        target: e.target_node_id,
        targetHandle: e.target_port_id,
        selected: isSelected,
        animated: isHighlighted,
        reconnectable: editable && Boolean(onReconnectEdge),
        markerEnd: {
          type: MarkerType.ArrowClosed,
          width: 15,
          height: 15,
          color: markerColor,
        },
        data: {
          edge: e,
          editable,
          isSelected,
          isHighlighted,
          hasHighlight,
          funnelCount: funnel.count,
          funnelKnown: funnel.known,
          funnelAbnormal: funnel.abnormal,
          onInsertOnEdge: hasInsertOnEdge ? stableInsertOnEdge : undefined,
          onDeleteEdge: hasDeleteEdge ? stableDeleteEdge : undefined,
        },
      };
    });
  }, [
    graph.edges,
    overlay,
    highlight,
    selectedEdgeId,
    editable,
    onReconnectEdge,
    hasInsertOnEdge,
    stableInsertOnEdge,
    hasDeleteEdge,
    stableDeleteEdge,
  ]);

  const fit = useCallback(() => {
    if (!graph.nodes.length && !(graph.annotations?.length)) return;
    void rf.fitView({ padding: 0.14, maxZoom: 1.05, duration: 180 });
  }, [rf, graph.nodes.length, graph.annotations?.length]);

  const lastFittedKeyRef = useRef<string | null>(null);
  const effectiveFitKey = fitKey ?? "__initial__";

  useEffect(() => {
    if (!graph.nodes.length) return;
    if (lastFittedKeyRef.current === effectiveFitKey) return;
    const animateDuration = lastFittedKeyRef.current === null ? 0 : 160;
    if (nodesInitialized) {
      lastFittedKeyRef.current = effectiveFitKey;
      const raf = requestAnimationFrame(() => {
        void rf.fitView({ padding: 0.14, maxZoom: 1.05, duration: animateDuration });
      });
      return () => cancelAnimationFrame(raf);
    }
    const fallbackTimer = setTimeout(() => {
      if (lastFittedKeyRef.current !== effectiveFitKey) {
        lastFittedKeyRef.current = effectiveFitKey;
        void rf.fitView({ padding: 0.14, maxZoom: 1.05, duration: 0 });
      }
    }, 80);
    return () => clearTimeout(fallbackTimer);
  }, [effectiveFitKey, graph.nodes.length, nodesInitialized, rf]);

  const collectMeasuredSizes = useCallback((): Map<string, NodeDimensions> => {
    const out = new Map<string, NodeDimensions>();
    for (const n of graph.nodes) {
      const internal = rf.getInternalNode(n.node_id);
      const w = internal?.measured?.width;
      const h = internal?.measured?.height;
      if (w && h && w > 0 && h > 0) {
        out.set(n.node_id, { width: Math.round(w), height: Math.round(h) });
      }
    }
    return out;
  }, [graph.nodes, rf]);

  useImperativeHandle(
    ref,
    () => ({
      fit,
      focusNode: (nodeId: string) => {
        const internal = rf.getInternalNode(nodeId);
        if (internal) {
          const pos = internal.internals.positionAbsolute;
          const w = internal.measured?.width || nodeWidth(internal.data.draftNode as DraftNode);
          const h =
            internal.measured?.height ||
            nodeHeight(internal.data.draftNode as DraftNode, graph.edges, {
              editable,
              routeActivity: routeActivityByNode.get(nodeId),
            });
          void rf.setCenter(pos.x + w / 2, pos.y + h / 2, {
            zoom: Math.max(rf.getZoom(), 0.9),
            duration: 220,
          });
          return;
        }
        const target = graph.nodes.find((n) => n.node_id === nodeId);
        if (!target) return;
        const pos = collisionFreePositions?.get(nodeId) ?? target;
        const w = nodeWidth(target);
        const h = nodeHeight(target, graph.edges, {
          editable,
          routeActivity: routeActivityByNode.get(nodeId),
        });
        void rf.setCenter(pos.x + w / 2, pos.y + h / 2, {
          zoom: Math.max(rf.getZoom(), 0.9),
          duration: 220,
        });
      },
      getViewportCenter: () => {
        const rect = wrapperRef.current?.getBoundingClientRect();
        if (!rect || rect.width === 0 || rect.height === 0) {
          return { x: 160, y: 120 };
        }
        return rf.screenToFlowPosition({
          x: rect.left + rect.width / 2,
          y: rect.top + rect.height / 2,
        });
      },
      getPointerWorldPos: () => {
        const pt = pointerClientRef.current;
        if (!pt) return null;
        return rf.screenToFlowPosition(pt);
      },
      getMeasuredSizes: collectMeasuredSizes,
    }),
    [
      fit,
      rf,
      graph.nodes,
      graph.edges,
      editable,
      routeActivityByNode,
      collisionFreePositions,
      collectMeasuredSizes,
    ],
  );

  const handleNodesChange: OnNodesChange = useCallback(
    (changes) => {
      const dimChanges = changes.getByType("dimensions");
      if (dimChanges.length > 0) {
        let measuredChanged = false;
        const nextMeasured = { ...nodeMeasuredRef.current };
        const resizeUpdates: Array<{ id: string; width: number; height: number }> = [];
        const resizeEndedIds: string[] = [];

        for (const c of dimChanges) {
          const w = c.dimensions?.width;
          const h = c.dimensions?.height;
          if (w !== undefined && h !== undefined && w > 0 && h > 0) {
            const prevDims = nextMeasured[c.id];
            if (!prevDims || prevDims.width !== w || prevDims.height !== h) {
              nextMeasured[c.id] = { width: w, height: h };
              measuredChanged = true;
            }
          }
          if (editable) {
            if (c.resizing === true && w !== undefined && h !== undefined && w > 0 && h > 0) {
              resizeUpdates.push({ id: c.id, width: w, height: h });
            } else if (c.resizing === false) {
              resizeEndedIds.push(c.id);
            }
          }
        }

        if (measuredChanged) {
          nodeMeasuredRef.current = nextMeasured;
          setNodeMeasured(nextMeasured);
        }

        if (resizeUpdates.length > 0 || resizeEndedIds.length > 0) {
          setResizeSizes((prev) => {
            let changed = false;
            const next = { ...prev };
            for (const u of resizeUpdates) {
              const cur = next[u.id];
              if (!cur || cur.width !== u.width || cur.height !== u.height) {
                next[u.id] = { width: u.width, height: u.height };
                changed = true;
              }
            }
            for (const id of resizeEndedIds) {
              if (id in next) {
                delete next[id];
                changed = true;
              }
            }
            return changed ? next : prev;
          });
        }

        if (resizeEndedIds.length > 0) {
          setDragPositions((prev) => {
            let changed = false;
            const next = { ...prev };
            for (const id of resizeEndedIds) {
              if (id in next) {
                delete next[id];
                changed = true;
              }
            }
            return changed ? next : prev;
          });
        }
      }

      if (!editable) return;
      const posChanges = changes.getByType("position");
      if (posChanges.length === 0) return;
      setDragPositions((prev) => {
        let changed = false;
        const next = { ...prev };
        for (const c of posChanges) {
          if (c.position) {
            const cur = next[c.id];
            if (!cur || cur.x !== c.position.x || cur.y !== c.position.y) {
              next[c.id] = c.position;
              changed = true;
            }
          }
        }
        return changed ? next : prev;
      });
    },
    [editable],
  );

  const groupDragRef = useRef<{
    annId: string;
    rfId: string;
    startX: number;
    startY: number;
    nodes: Array<{ id: string; x: number; y: number }>;
    notes: Array<{ id: string; rfId: string; x: number; y: number }>;
  } | null>(null);

  const handleNodeDragStart: OnNodeDrag = useCallback(
    (ev, node) => {
      groupDragRef.current = null;
      if (!editable) return;
      const annId = fromRfAnnotationId(node.id);
      if (!annId) return;
      const ann = (graph.annotations ?? []).find((a) => a.annotation_id === annId);
      if (!ann || ann.kind !== "group") return;
      onSelect?.({ annotation: annId });
      if (ev.altKey) return;

      const x0 = ann.x;
      const y0 = ann.y;
      const x1 = ann.x + ann.width;
      const y1 = ann.y + ann.height;

      const enclosedNodes: Array<{ id: string; x: number; y: number }> = [];
      for (const n of graph.nodes) {
        const measured = nodeMeasuredRef.current[n.node_id];
        const w = measured?.width ?? nodeWidth(n);
        const h = measured?.height ?? nodeHeight(n, graph.edges, { editable, routeActivity: routeActivityByNode.get(n.node_id) });
        const cx = n.x + w / 2;
        const cy = n.y + h / 2;
        if (cx >= x0 && cx <= x1 && cy >= y0 && cy <= y1) {
          enclosedNodes.push({ id: n.node_id, x: n.x, y: n.y });
        }
      }

      const enclosedNotes: Array<{ id: string; rfId: string; x: number; y: number }> = [];
      for (const other of graph.annotations ?? []) {
        if (other.annotation_id === annId || other.kind === "group") continue;
        const cx = other.x + other.width / 2;
        const cy = other.y + other.height / 2;
        if (cx >= x0 && cx <= x1 && cy >= y0 && cy <= y1) {
          enclosedNotes.push({
            id: other.annotation_id,
            rfId: toRfAnnotationId(other.annotation_id),
            x: other.x,
            y: other.y,
          });
        }
      }

      groupDragRef.current = {
        annId,
        rfId: node.id,
        startX: ann.x,
        startY: ann.y,
        nodes: enclosedNodes,
        notes: enclosedNotes,
      };
    },
    [editable, graph.annotations, graph.edges, graph.nodes, onSelect, routeActivityByNode],
  );

  const handleNodeDrag: OnNodeDrag = useCallback(
    (_ev, node) => {
      const active = groupDragRef.current;
      if (!active || active.rfId !== node.id) return;
      const dx = node.position.x - active.startX;
      const dy = node.position.y - active.startY;
      setDragPositions((prev) => {
        const next: Record<string, { x: number; y: number }> = {
          ...prev,
          [active.rfId]: node.position,
        };
        for (const child of active.nodes) {
          next[child.id] = { x: child.x + dx, y: child.y + dy };
        }
        for (const note of active.notes) {
          next[note.rfId] = { x: note.x + dx, y: note.y + dy };
        }
        return next;
      });
    },
    [],
  );

  const handleNodeDragStop: OnNodeDrag = useCallback(
    (_ev, node, draggedNodes) => {
      const activeGroup = groupDragRef.current;
      groupDragRef.current = null;
      setDragPositions({});
      if (!editable) return;

      if (activeGroup && activeGroup.rfId === node.id) {
        const nextX = snapTo8(node.position.x);
        const nextY = snapTo8(node.position.y);
        const dx = nextX - activeGroup.startX;
        const dy = nextY - activeGroup.startY;
        if (dx === 0 && dy === 0) return;
        const movedNodes = activeGroup.nodes.map((c) => ({
          id: c.id,
          x: snapTo8(c.x + dx),
          y: snapTo8(c.y + dy),
        }));
        const movedNotes = activeGroup.notes.map((n) => ({
          id: n.id,
          x: snapTo8(n.x + dx),
          y: snapTo8(n.y + dy),
        }));
        if (onMoveGroup) {
          onMoveGroup(activeGroup.annId, { x: nextX, y: nextY }, movedNodes, movedNotes);
          return;
        }
        onUpdateAnnotation?.(activeGroup.annId, { x: nextX, y: nextY });
        for (const note of movedNotes) {
          onUpdateAnnotation?.(note.id, { x: note.x, y: note.y });
        }
        if (movedNodes.length > 0) {
          if (onMoveNodes) onMoveNodes(movedNodes);
          else if (onMove) {
            for (const m of movedNodes) onMove(m.id, m.x, m.y);
          }
        }
        return;
      }

      const wfMoves: Array<{ id: string; x: number; y: number }> = [];
      for (const item of draggedNodes) {
        const x = snapTo8(item.position.x);
        const y = snapTo8(item.position.y);
        const annId = fromRfAnnotationId(item.id);
        if (annId) {
          onUpdateAnnotation?.(annId, { x, y });
        } else {
          wfMoves.push({ id: item.id, x, y });
        }
      }
      if (wfMoves.length === 1 && onMove && !onMoveNodes) {
        onMove(wfMoves[0]!.id, wfMoves[0]!.x, wfMoves[0]!.y);
      } else if (wfMoves.length > 0) {
        if (onMoveNodes) onMoveNodes(wfMoves);
        else if (onMove) {
          for (const m of wfMoves) onMove(m.id, m.x, m.y);
        }
      }
    },
    [editable, onMove, onMoveGroup, onMoveNodes, onUpdateAnnotation],
  );

  const isValidConnection = useCallback(
    (conn: Connection | RFEdge) => {
      if (!conn.source || !conn.target || !conn.sourceHandle || !conn.targetHandle) return false;
      if (fromRfAnnotationId(conn.source) || fromRfAnnotationId(conn.target)) return false;
      return canConnectPorts(graph, conn.source, conn.sourceHandle, conn.target, conn.targetHandle, {
        ignoreEdgeId: reconnectingEdgeIdRef.current ?? undefined,
      }).ok;
    },
    [graph],
  );

  const handleConnect = useCallback(
    (conn: Connection) => {
      didConnectRef.current = true;
      if (!conn.source || !conn.target || !conn.sourceHandle || !conn.targetHandle) return;
      onConnect?.(conn.source, conn.sourceHandle, conn.target, conn.targetHandle);
    },
    [onConnect],
  );

  const handleReconnectStart = useCallback(
    (_ev: ReactMouseEvent, edge: RFEdge<WorkflowEdgeData>) => {
      reconnectingEdgeIdRef.current = edge.id;
    },
    [],
  );

  const handleReconnect: OnReconnect = useCallback(
    (oldEdge, newConn) => {
      reconnectingEdgeIdRef.current = null;
      didConnectRef.current = true;
      if (!newConn.source || !newConn.sourceHandle || !newConn.target || !newConn.targetHandle) {
        return;
      }
      onReconnectEdge?.(oldEdge.id, {
        from: newConn.source,
        fromPort: newConn.sourceHandle,
        to: newConn.target,
        toPort: newConn.targetHandle,
      });
    },
    [onReconnectEdge],
  );

  const handleReconnectEnd = useCallback(() => {
    reconnectingEdgeIdRef.current = null;
  }, []);

  const handleConnectStart = useCallback(
    (_ev: MouseEvent | TouchEvent, params: OnConnectStartParams) => {
      connectStartRef.current = params;
      didConnectRef.current = false;
    },
    [],
  );

  const handleConnectEnd = useCallback(
    (ev: MouseEvent | TouchEvent, connectionState: FinalConnectionState) => {
      const start = connectStartRef.current;
      connectStartRef.current = null;
      if (
        !editable ||
        didConnectRef.current ||
        connectionState.isValid === true ||
        !start?.nodeId ||
        start.handleType !== "source"
      ) {
        return;
      }

      const { x: clientX, y: clientY } = extractClientPoint(ev);
      const rect = wrapperRef.current?.getBoundingClientRect();
      if (
        rect &&
        rect.width > 0 &&
        rect.height > 0 &&
        (clientX < rect.left ||
          clientX > rect.right ||
          clientY < rect.top ||
          clientY > rect.bottom)
      ) {
        return;
      }

      const hitFromPoint =
        typeof document.elementFromPoint === "function"
          ? document.elementFromPoint(clientX, clientY)
          : null;
      const hitEl =
        hitFromPoint && wrapperRef.current?.contains(hitFromPoint)
          ? hitFromPoint
          : (ev.target as Element | null);

      if (hitEl?.closest(".react-flow__panel")) return;
      if (hitEl?.closest(".react-flow__handle") || connectionState.toHandle) return;

      const targetCard = hitEl?.closest("[data-canvas-node]");
      if (targetCard) {
        const targetNodeId = targetCard.getAttribute("data-canvas-node");
        if (targetNodeId && targetNodeId !== start.nodeId && start.handleId && onConnect) {
          onConnect(start.nodeId, start.handleId, targetNodeId, "");
        }
        return;
      }

      if (hitEl?.closest(".tradedag-note-node")) return;
      if (!onDropLink) return;
      if (hitEl && wrapperRef.current && !wrapperRef.current.contains(hitEl)) return;

      const worldPos = rf.screenToFlowPosition({ x: clientX, y: clientY });
      onDropLink(
        start.nodeId,
        {
          x: snapTo8(worldPos.x),
          y: snapTo8(worldPos.y - NODE_H / 2),
        },
        { x: clientX, y: clientY },
        start.handleId ?? undefined,
      );
    },
    [editable, onConnect, onDropLink, rf],
  );

  const handleSelectionChange = useCallback(
    ({ nodes, edges }: { nodes: RFNode[]; edges: RFEdge[] }) => {
      if (!onSelect) return;
      const wfIds = nodes.filter((n) => !fromRfAnnotationId(n.id)).map((n) => n.id);
      if (wfIds.length > 1) {
        const prevIds = selectedNodeIds(selection);
        if (
          prevIds.length === wfIds.length &&
          wfIds.every((id) => prevIds.includes(id))
        ) {
          return;
        }
        onSelect(normalizeNodeSelection(wfIds));
        return;
      }
      if (wfIds.length === 1) {
        const id = wfIds[0]!;
        if (selection && "node" in selection && selection.node === id) return;
        onSelect({ node: id });
        return;
      }
      const annNode = nodes.find((n) => fromRfAnnotationId(n.id));
      if (annNode) {
        const annId = fromRfAnnotationId(annNode.id)!;
        if (selection && "annotation" in selection && selection.annotation === annId) return;
        onSelect({ annotation: annId });
        return;
      }
      if (edges.length === 1) {
        const edgeId = edges[0]!.id;
        if (selection && "edge" in selection && selection.edge === edgeId) return;
        onSelect({ edge: edgeId });
      }
    },
    [onSelect, selection],
  );

  const handleDragOver = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      if (!editable) return;
      if (e.dataTransfer.types.includes(NODE_DRAG_MIME)) {
        e.preventDefault();
        e.dataTransfer.dropEffect = "copy";
      }
    },
    [editable],
  );

  const handleDrop = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      if (!editable || !onDropNodeKind) return;
      const kind = e.dataTransfer.getData(NODE_DRAG_MIME) as NodeKind;
      if (!kind) return;
      e.preventDefault();
      const pos = rf.screenToFlowPosition({ x: e.clientX, y: e.clientY });
      onDropNodeKind(kind, {
        x: snapTo8(pos.x - NODE_W / 2),
        y: snapTo8(pos.y - NODE_H / 2),
      });
    },
    [editable, onDropNodeKind, rf],
  );

  const lastPaneClickRef = useRef<{ time: number; x: number; y: number }>({ time: 0, x: 0, y: 0 });

  return (
    <div
      ref={wrapperRef}
      data-canvas-viewport
      className="tradedag-flow relative h-full w-full overflow-hidden bg-inset select-none"
      onPointerMove={(e) => {
        pointerClientRef.current = { x: e.clientX, y: e.clientY };
      }}
      onPointerLeave={() => {
        pointerClientRef.current = null;
      }}
      onDragOver={handleDragOver}
      onDrop={handleDrop}
    >
      <ReactFlow
        nodes={rfNodes}
        edges={rfEdges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        connectionLineType={ConnectionLineType.Bezier}
        onNodesChange={handleNodesChange}
        onNodeDragStart={handleNodeDragStart}
        onNodeDrag={handleNodeDrag}
        onNodeDragStop={handleNodeDragStop}
        onConnect={editable ? handleConnect : undefined}
        onConnectStart={editable ? handleConnectStart : undefined}
        onConnectEnd={editable ? handleConnectEnd : undefined}
        edgesReconnectable={editable && Boolean(onReconnectEdge)}
        onReconnectStart={editable && onReconnectEdge ? handleReconnectStart : undefined}
        onReconnect={editable && onReconnectEdge ? handleReconnect : undefined}
        onReconnectEnd={editable && onReconnectEdge ? handleReconnectEnd : undefined}
        isValidConnection={isValidConnection}
        onSelectionChange={handleSelectionChange}
        onNodeClick={(ev, node) => {
          if ((ev.target as Element | null)?.closest(".react-flow__handle")) return;
          const annId = fromRfAnnotationId(node.id);
          if (annId) {
            onSelect?.({ annotation: annId });
            return;
          }
          if (ev.shiftKey) {
            const cur = selectedNodeIds(selection);
            const next = cur.includes(node.id)
              ? cur.filter((id) => id !== node.id)
              : [...cur, node.id];
            onSelect?.(normalizeNodeSelection(next));
            return;
          }
          onSelect?.({ node: node.id });
        }}
        onNodeDoubleClick={(_ev, node) => {
          if (fromRfAnnotationId(node.id)) return;
          onDoubleClickNode?.(node.id);
        }}
        onEdgeClick={(_ev, edge) => {
          onSelect?.({ edge: edge.id });
        }}
        onPaneClick={(ev) => {
          onSelect?.(undefined);
          if (editable && onQuickAddAt) {
            const now = Date.now();
            const prev = lastPaneClickRef.current;
            if (
              now - prev.time < 320 &&
              Math.hypot(ev.clientX - prev.x, ev.clientY - prev.y) < 10
            ) {
              const worldPos = rf.screenToFlowPosition({ x: ev.clientX, y: ev.clientY });
              onQuickAddAt(
                { x: snapTo8(worldPos.x), y: snapTo8(worldPos.y - NODE_H / 2) },
                { x: ev.clientX, y: ev.clientY },
              );
              lastPaneClickRef.current = { time: 0, x: 0, y: 0 };
              return;
            }
            lastPaneClickRef.current = { time: now, x: ev.clientX, y: ev.clientY };
          }
        }}
        onNodeContextMenu={(ev, node) => {
          if (!onContextMenu || fromRfAnnotationId(node.id)) return;
          ev.preventDefault();
          onContextMenu({ kind: "node", nodeId: node.id, clientX: ev.clientX, clientY: ev.clientY });
        }}
        onEdgeContextMenu={(ev, edge) => {
          if (!onContextMenu) return;
          ev.preventDefault();
          onContextMenu({ kind: "edge", edgeId: edge.id, clientX: ev.clientX, clientY: ev.clientY });
        }}
        onPaneContextMenu={(ev) => {
          if (!onContextMenu) return;
          ev.preventDefault();
          const worldPos = rf.screenToFlowPosition({ x: ev.clientX, y: ev.clientY });
          onContextMenu({
            kind: "pane",
            worldPos: { x: snapTo8(worldPos.x), y: snapTo8(worldPos.y) },
            clientX: ev.clientX,
            clientY: ev.clientY,
          });
        }}
        minZoom={MIN_ZOOM}
        maxZoom={MAX_ZOOM}
        snapToGrid={editable}
        snapGrid={SNAP_GRID}
        nodesDraggable={editable}
        nodesConnectable={editable}
        elementsSelectable
        panOnDrag
        selectionMode={SelectionMode.Partial}
        zoomOnDoubleClick={false}
        deleteKeyCode={null}
        proOptions={{ hideAttribution: true }}
      >
        <Background
          variant={BackgroundVariant.Dots}
          gap={20}
          size={1.25}
          color="var(--border)"
        />
        {topLeftPanel && (
          <Panel position="top-left" className="!m-3">
            {topLeftPanel}
          </Panel>
        )}
        {topCenterPanel && (
          <Panel position="top-center" className="!m-3">
            {topCenterPanel}
          </Panel>
        )}
        {bottomLeftPanel && (
          <Panel position="bottom-left" className="!m-3">
            {bottomLeftPanel}
          </Panel>
        )}
        {bottomCenterPanel && (
          <Panel position="bottom-center" className="!m-3">
            {bottomCenterPanel}
          </Panel>
        )}
        {showMinimap && graph.nodes.length > 0 && (
          <MiniMap
            pannable
            zoomable
            position="bottom-right"
            nodeBorderRadius={4}
            nodeStrokeWidth={1.5}
            style={{ bottom: 48, right: 12, width: 180, height: 112 }}
            nodeColor={(node) => {
              if (fromRfAnnotationId(node.id)) return "var(--inset)";
              return node.selected
                ? "var(--info)"
                : "color-mix(in srgb, var(--muted-foreground) 32%, var(--card))";
            }}
            nodeStrokeColor={(node) => {
              if (fromRfAnnotationId(node.id)) return "var(--border)";
              return node.selected ? "var(--info)" : "var(--muted-foreground)";
            }}
          />
        )}
        <CanvasBottomControls
          hasNodes={graph.nodes.length > 0}
          showMinimap={showMinimap}
          onToggleMinimap={setShowMinimap}
          onFit={fit}
        />
      </ReactFlow>

      {!graph.nodes.length && editable && (
        <div className="pointer-events-none absolute inset-0 z-10 grid place-items-center p-6">
          <div className="flex max-w-sm flex-col items-center gap-1.5 rounded-xl border border-dashed border-border bg-card/90 px-6 py-4 text-center shadow-surface backdrop-blur-xs">
            <span className="text-xs font-semibold text-foreground">空白画布</span>
            <p className="text-2xs leading-relaxed text-muted-foreground">
              点击左上角「添加节点」、按{" "}
              <kbd className="rounded border border-border-soft bg-inset px-1 font-mono text-[10px] text-body">
                /
              </kbd>{" "}
              快捷搜索，或双击空白处搭建工作流；从节点右侧端口拖出连线到空白处即可连续追加下游节点
            </p>
          </div>
        </div>
      )}
    </div>
  );
});

export const Canvas = forwardRef<CanvasHandle, CanvasProps>(function Canvas(props, ref) {
  return (
    <ReactFlowProvider>
      <CanvasInner {...props} ref={ref} />
    </ReactFlowProvider>
  );
});
