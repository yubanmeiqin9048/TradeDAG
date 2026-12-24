/**
 * 基于 React Flow (@xyflow/react) 的无限画布引擎。
 * 统一服务于「编排」与「运行记录」双切页：
 * - 宽节点卡片 + 两行结构化摘要 + 克制语义图标底色；
 * - 数据连线中点自动叠加通过股数漏斗胶囊，0 通过分支降透，单股追溯路径高亮；
 * - 支持分组框 / 便签注释（可缩放、调色、就地编辑）、拖线到空白处建节点、连线中点插入节点、
 *   双击空白处快捷添加、拖入节点面板项、小地图与缩放控制。
 */
import {
  Background,
  BackgroundVariant,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  SelectionMode,
  useReactFlow,
  useViewport,
  type Connection,
  type Edge as RFEdge,
  type EdgeTypes,
  type Node as RFNode,
  type NodeTypes,
  type OnConnectStartParams,
  type OnNodeDrag,
  type OnNodesChange,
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
} from "react";

import { Separator } from "@/components/ui/separator";
import { Toggle } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  canConnectPorts,
  type DraftNode,
  type Edge,
  type NodeKind,
} from "@/lib/graph";

import { AnnotationNode } from "./flow/annotation-node";
import { KindIcon } from "./flow/kind-icon";
import {
  NODE_DRAG_MIME,
  NODE_H,
  NODE_HEADER_H,
  NODE_BODY_H,
  NODE_ROW_GAP,
  NODE_SHELL_PAD_B,
  NODE_W,
  ROUTE_FOOTER_ROW_H,
  ROUTE_HEADER_H,
  ROUTE_NODE_W,
  ROUTE_ROW_H,
  ROUTE_RUN_NODE_W,
  SET_PORT_ROW_H,
  isNodeSelected,
  nodeHeight,
  nodeWidth,
  normalizeNodeSelection,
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
  NODE_BODY_H,
  NODE_DRAG_MIME,
  NODE_H,
  NODE_HEADER_H,
  NODE_ROW_GAP,
  NODE_SHELL_PAD_B,
  NODE_W,
  ROUTE_FOOTER_ROW_H,
  ROUTE_HEADER_H,
  ROUTE_NODE_W,
  ROUTE_ROW_H,
  ROUTE_RUN_NODE_W,
  SET_PORT_ROW_H,
  isNodeSelected,
  nodeHeight,
  nodeWidth,
  normalizeNodeSelection,
  selectedNodeIds,
  type CanvasContextMenuEvent,
  type CanvasHandle,
  type CanvasProps,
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

function toRfAnnotationId(annotationId: string): string {
  return `${ANNOTATION_NODE_PREFIX}${annotationId}`;
}

function fromRfAnnotationId(rfId: string): string | null {
  return rfId.startsWith(ANNOTATION_NODE_PREFIX)
    ? rfId.slice(ANNOTATION_NODE_PREFIX.length)
    : null;
}

/** 推导某条数据边上流过的股票数量，用于在连线中点展示漏斗计数胶囊。 */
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
        portStat.abnormal || (edge.source_port_id === ROUTE_INCOMPUTABLE_PORT_ID && known && portStat.total > 0),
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
    <div
      data-canvas-ui
      className="pointer-events-auto absolute right-3 bottom-3 z-20 flex flex-col items-end gap-2"
      onPointerDown={(e) => e.stopPropagation()}
    >
      <div className="flex items-center gap-0.5 rounded-lg border border-border bg-card/95 p-0.5 shadow-control backdrop-blur-xs">
        <Tip content="缩小（滚轮向下）">
          <button
            type="button"
            aria-label="缩小"
            className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
            disabled={zoom <= MIN_ZOOM + 0.01}
            onClick={() => void rf.zoomOut({ duration: 150 })}
          >
            <Minus className="size-3.5" />
          </button>
        </Tip>
        <Tip content="恢复 100%">
          <button
            type="button"
            aria-label="恢复 100%"
            className="h-6 w-11 rounded-md font-mono text-2xs text-body tabular-nums hover:bg-accent"
            onClick={() => void rf.zoomTo(1, { duration: 150 })}
          >
            {Math.round(zoom * 100)}%
          </button>
        </Tip>
        <Tip content="放大（滚轮向上）">
          <button
            type="button"
            aria-label="放大"
            className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
            disabled={zoom >= MAX_ZOOM - 0.01}
            onClick={() => void rf.zoomIn({ duration: 150 })}
          >
            <Plus className="size-3.5" />
          </button>
        </Tip>
        <Separator orientation="vertical" className="mx-0.5 h-3.5" />
        <Tip content="适应窗口：把整张图居中收进视口（F）">
          <button
            type="button"
            className="flex h-6 items-center gap-1 rounded-md px-2 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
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
            className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40 data-pressed:bg-accent data-pressed:text-foreground"
          >
            <MapIcon className="size-3.5" />
          </Toggle>
        </Tip>
      </div>
    </div>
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
    onSelect,
    onDoubleClickNode,
    onRunToNode,
    onMove,
    onMoveNodes,
    onConnect,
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
  const rf = useReactFlow();
  const wrapperRef = useRef<HTMLDivElement>(null);
  const pointerClientRef = useRef<{ x: number; y: number } | null>(null);
  const connectStartRef = useRef<OnConnectStartParams | null>(null);
  const didConnectRef = useRef(false);
  const [showMinimap, setShowMinimap] = useState(false);
  const [dragPositions, setDragPositions] = useState<Record<string, { x: number; y: number }>>({});

  const selectedAnnotationId =
    selection && "annotation" in selection ? selection.annotation : undefined;
  const focusedPortId =
    selection && "node" in selection ? selection.portId : undefined;
  const selectedEdgeId =
    selection && "edge" in selection ? selection.edge : undefined;

  const handleSelectPort = useCallback(
    (nodeId: string, portId: string) => {
      onSelect?.({ node: nodeId, portId });
    },
    [onSelect],
  );

  // 纯声明式派生 React Flow 节点：仅在拖动过程中叠加本地坐标偏移，彻底杜绝 useEffect 同步循环
  const rfNodes = useMemo<RFNode[]>(() => {
    const annNodes: RFNode<AnnotationNodeData>[] = (graph.annotations ?? []).map((ann) => {
      const rfId = toRfAnnotationId(ann.annotation_id);
      return {
        id: rfId,
        type: "annotationNode",
        position: dragPositions[rfId] ?? { x: ann.x, y: ann.y },
        width: ann.width,
        height: ann.height,
        style: { width: ann.width, height: ann.height },
        zIndex: ann.kind === "group" ? -10 : 5,
        selected: selectedAnnotationId === ann.annotation_id,
        draggable: editable,
        selectable: true,
        data: {
          annotation: ann,
          editable,
          selected: selectedAnnotationId === ann.annotation_id,
          onUpdate: onUpdateAnnotation,
          onDelete: onDeleteAnnotation,
        },
      };
    });

    const wfNodes: RFNode<WorkflowNodeData>[] = graph.nodes.map((n: DraftNode) => {
      const sel = isNodeSelected(selection, n.node_id);
      const nodeOverlay = overlay?.get(n.node_id);
      const hasRunPorts = Boolean(nodeOverlay?.ports);
      return {
        id: n.node_id,
        type: "workflowNode",
        position: dragPositions[n.node_id] ?? { x: n.x, y: n.y },
        initialWidth: nodeWidth(n, hasRunPorts),
        initialHeight: nodeHeight(n, graph.edges, hasRunPorts),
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
          onQuickAddFrom,
          onRunToNode,
          onAddRouteRule,
          onRenameRouteRule,
        },
      };
    });

    return [...annNodes, ...wfNodes];
  }, [
    dragPositions,
    graph.annotations,
    graph.nodes,
    graph.edges,
    selectedAnnotationId,
    editable,
    onUpdateAnnotation,
    onDeleteAnnotation,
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
    onQuickAddFrom,
    onRunToNode,
    onAddRouteRule,
    onRenameRouteRule,
  ]);

  const rfEdges = useMemo<RFEdge<WorkflowEdgeData>[]>(() => {
    const hasHighlight = Boolean(highlight && highlight.edgeIds.size > 0);
    return graph.edges.map((e) => {
      const funnel = resolveEdgeFunnel(e, overlay);
      const isHighlighted = Boolean(highlight?.edgeIds.has(e.edge_id));
      return {
        id: e.edge_id,
        type: "workflowEdge",
        source: e.source_node_id,
        sourceHandle: e.source_port_id,
        target: e.target_node_id,
        targetHandle: e.target_port_id,
        selected: selectedEdgeId === e.edge_id,
        animated: isHighlighted,
        data: {
          edge: e,
          editable,
          isSelected: selectedEdgeId === e.edge_id,
          isHighlighted,
          hasHighlight,
          funnelCount: funnel.count,
          funnelKnown: funnel.known,
          funnelAbnormal: funnel.abnormal,
          onInsertOnEdge,
          onDeleteEdge,
        },
      };
    });
  }, [graph.edges, overlay, highlight, selectedEdgeId, editable, onInsertOnEdge, onDeleteEdge]);

  const fit = useCallback(() => {
    if (!graph.nodes.length && !(graph.annotations?.length)) return;
    void rf.fitView({ padding: 0.16, maxZoom: 1.05, duration: 180 });
  }, [rf, graph.nodes.length, graph.annotations?.length]);

  const initialFitDone = useRef(false);
  useEffect(() => {
    if (initialFitDone.current || !graph.nodes.length) return;
    initialFitDone.current = true;
    const timer = requestAnimationFrame(() => {
      void rf.fitView({ padding: 0.16, maxZoom: 1.05, duration: 0 });
    });
    return () => cancelAnimationFrame(timer);
  }, [graph.nodes.length, rf]);

  useImperativeHandle(
    ref,
    () => ({
      fit,
      focusNode: (nodeId: string) => {
        const target = graph.nodes.find((n) => n.node_id === nodeId);
        if (!target) return;
        const w = nodeWidth(target, Boolean(overlay?.get(nodeId)?.ports));
        const h = nodeHeight(target, graph.edges, Boolean(overlay?.get(nodeId)?.ports));
        void rf.setCenter(target.x + w / 2, target.y + h / 2, {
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
    }),
    [fit, graph.nodes, graph.edges, overlay, rf],
  );

  const handleNodesChange: OnNodesChange = useCallback(
    (changes) => {
      if (!editable) return;
      const posChanges = changes.getByType("position");
      if (posChanges.length === 0) return;
      setDragPositions((prev) => {
        let changed = false;
        const next = { ...prev };
        for (const c of posChanges) {
          if (c.position) {
            next[c.id] = c.position;
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    },
    [editable],
  );

  const handleNodeDragStop: OnNodeDrag = useCallback(
    (_ev, _node, draggedNodes) => {
      setDragPositions({});
      if (!editable) return;
      const wfMoves: Array<{ id: string; x: number; y: number }> = [];
      for (const item of draggedNodes) {
        const x = Math.round(item.position.x / 8) * 8;
        const y = Math.round(item.position.y / 8) * 8;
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
    [editable, onMove, onMoveNodes, onUpdateAnnotation],
  );

  const isValidConnection = useCallback(
    (conn: Connection | RFEdge) => {
      if (!conn.source || !conn.target || !conn.sourceHandle || !conn.targetHandle) return false;
      if (fromRfAnnotationId(conn.source) || fromRfAnnotationId(conn.target)) return false;
      return canConnectPorts(
        graph,
        conn.source,
        conn.sourceHandle,
        conn.target,
        conn.targetHandle,
      ).ok;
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

  const handleConnectStart = useCallback((_ev: MouseEvent | TouchEvent, params: OnConnectStartParams) => {
    connectStartRef.current = params;
    didConnectRef.current = false;
  }, []);

  const handleConnectEnd = useCallback(
    (ev: MouseEvent | TouchEvent) => {
      const start = connectStartRef.current;
      connectStartRef.current = null;
      if (!editable || !onDropLink || didConnectRef.current || !start?.nodeId || start.handleType !== "source") {
        return;
      }
      const target = ev.target as Element | null;
      if (!target?.closest(".react-flow__pane")) return;
      const clientX = "changedTouches" in ev ? ev.changedTouches[0]?.clientX ?? 0 : ev.clientX;
      const clientY = "changedTouches" in ev ? ev.changedTouches[0]?.clientY ?? 0 : ev.clientY;
      const worldPos = rf.screenToFlowPosition({ x: clientX, y: clientY });
      onDropLink(
        start.nodeId,
        { x: Math.round(worldPos.x / 8) * 8, y: Math.round(worldPos.y / 8) * 8 },
        { x: clientX, y: clientY },
        start.handleId ?? undefined,
      );
    },
    [editable, onDropLink, rf],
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

  const handleDragOver = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!editable) return;
    if (e.dataTransfer.types.includes(NODE_DRAG_MIME)) {
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    }
  }, [editable]);

  const handleDrop = useCallback(
    (e: DragEvent<HTMLDivElement>) => {
      if (!editable || !onDropNodeKind) return;
      const kind = e.dataTransfer.getData(NODE_DRAG_MIME) as NodeKind;
      if (!kind) return;
      e.preventDefault();
      const pos = rf.screenToFlowPosition({ x: e.clientX, y: e.clientY });
      onDropNodeKind(kind, { x: Math.round(pos.x / 8) * 8, y: Math.round(pos.y / 8) * 8 });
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
        onNodesChange={handleNodesChange}
        onNodeDragStop={handleNodeDragStop}
        onConnect={editable ? handleConnect : undefined}
        onConnectStart={editable ? handleConnectStart : undefined}
        onConnectEnd={editable ? handleConnectEnd : undefined}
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
                { x: Math.round(worldPos.x / 8) * 8, y: Math.round(worldPos.y / 8) * 8 },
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
            worldPos: { x: Math.round(worldPos.x / 8) * 8, y: Math.round(worldPos.y / 8) * 8 },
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
          size={1.1}
          color="var(--border)"
        />
        {showMinimap && graph.nodes.length > 0 && (
          <MiniMap
            pannable
            zoomable
            position="bottom-right"
            style={{ marginBottom: 48, marginRight: 12, width: 176, height: 108 }}
            nodeColor={(node) => {
              if (fromRfAnnotationId(node.id)) return "var(--border-soft)";
              return node.selected ? "var(--primary)" : "var(--muted-foreground)";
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
        <div className="pointer-events-none absolute inset-0 z-10 grid place-items-center">
          <div className="flex flex-col items-center gap-1.5 rounded-xl border border-dashed border-border bg-card/80 px-6 py-4 text-center backdrop-blur-xs">
            <span className="text-xs font-semibold text-foreground">空白画布</span>
            <p className="text-2xs text-muted-foreground">
              点击左上角「添加节点」、按 <kbd className="rounded border border-border bg-inset px-1 font-mono text-[10px]">/</kbd> 快捷搜索，或双击画布空白处开始搭建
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
