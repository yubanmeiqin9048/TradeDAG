import { useEffect, useMemo, useRef, useState } from "react";
import type { Graph, NodeResult, Strategy, Unit } from "../../api/types";
import { Icon } from "../../components/Icon";
import { Button, StateDot, cx } from "../../components/ui";
import { formatNumber } from "../../lib/format";
import {
  edgePath,
  graphBounds,
  nodeKindLabel,
  nodeMetricLabel,
  nodeTitle,
  resultText,
  resultTone,
} from "./helpers";

type CanvasProps = {
  graph: Graph;
  selectedNodeId: string | null;
  selectedEdgeId: string | null;
  results: Map<string, NodeResult>;
  problemNodeId?: string | null;
  problemEdgeId?: string | null;
  zoom: number;
  strategies: Strategy[];
  units: Unit[];
  onSelectNode: (id: string | null) => void;
  onSelectEdge: (id: string | null) => void;
  onMoveNode: (id: string, x: number, y: number) => void;
  onConnect: (sourceId: string, targetId: string) => void;
  onAddNode: () => void;
};

type DragState = {
  nodeId: string;
  startX: number;
  startY: number;
  originX: number;
  originY: number;
};

type PendingState = {
  sourceId: string;
  startX: number;
  startY: number;
  x: number;
  y: number;
};

const GRID = 8;

function snap(value: number): number {
  return Math.round(value / GRID) * GRID;
}

export function Canvas({
  graph,
  selectedNodeId,
  selectedEdgeId,
  results,
  problemNodeId,
  problemEdgeId,
  zoom,
  strategies,
  units,
  onSelectNode,
  onSelectEdge,
  onMoveNode,
  onConnect,
  onAddNode,
}: CanvasProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<DragState | null>(null);
  const [pending, setPending] = useState<PendingState | null>(null);
  const pendingRef = useRef<PendingState | null>(null);
  const pendingActive = pending !== null;
  const bounds = useMemo(() => graphBounds(graph), [graph]);
  const nodesById = useMemo(() => new Map(graph.nodes.map((node) => [node.node_id, node])), [graph.nodes]);

  const toCanvas = (clientX: number, clientY: number) => {
    const element = scrollRef.current;
    if (!element) return { x: 0, y: 0 };
    const rect = element.getBoundingClientRect();
    return {
      x: (clientX - rect.left + element.scrollLeft) / zoom,
      y: (clientY - rect.top + element.scrollTop) / zoom,
    };
  };

  useEffect(() => {
    if (!drag) return;
    const move = (event: PointerEvent) => {
      const dx = (event.clientX - drag.startX) / zoom;
      const dy = (event.clientY - drag.startY) / zoom;
      onMoveNode(drag.nodeId, snap(drag.originX + dx), snap(drag.originY + dy));
    };
    const up = () => setDrag(null);
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up, { once: true });
    window.addEventListener("pointercancel", up, { once: true });
    return () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
    };
  }, [drag, onMoveNode, zoom]);

  useEffect(() => {
    pendingRef.current = pending;
  }, [pending]);

  useEffect(() => {
    if (!pendingActive) return;
    const move = (event: PointerEvent) => {
      const point = toCanvas(event.clientX, event.clientY);
      setPending((current) => (current ? { ...current, x: point.x, y: point.y } : current));
    };
    const up = (event: PointerEvent) => {
      const current = pendingRef.current;
      const element = document.elementFromPoint(event.clientX, event.clientY);
      const input = element instanceof Element ? element.closest<HTMLElement>("[data-input-node]") : null;
      const targetId = input?.dataset.inputNode;
      if (current && targetId) onConnect(current.sourceId, targetId);
      setPending(null);
    };
    const cancel = () => setPending(null);
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up, { once: true });
    window.addEventListener("pointercancel", cancel, { once: true });
    return () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
    };
  }, [onConnect, pendingActive, zoom]);

  return (
    <div
      className="canvas"
      ref={scrollRef}
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) {
          onSelectNode(null);
          onSelectEdge(null);
        }
      }}
    >
      <div style={{ position: "relative", width: bounds.width * zoom, height: bounds.height * zoom }}>
        <div
          className="canvas-inner"
          style={{ width: bounds.width, height: bounds.height, transform: `scale(${zoom})`, transformOrigin: "0 0" }}
          onPointerDown={(event) => {
            if (event.target === event.currentTarget) {
              onSelectNode(null);
              onSelectEdge(null);
            }
          }}
        >
          <svg
            className="canvas-svg"
            viewBox={`0 0 ${bounds.width} ${bounds.height}`}
            width={bounds.width}
            height={bounds.height}
            aria-hidden="true"
          >
            <defs>
              <marker id="blueprint-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
                <path d="M0 0L8 4L0 8Z" fill="#98a2b3" />
              </marker>
            </defs>
            {graph.edges.map((edge) => {
              const source = nodesById.get(edge.source_node_id);
              const target = nodesById.get(edge.target_node_id);
              if (!source || !target) return null;
              return (
                <path
                  key={edge.edge_id}
                  d={edgePath(source, target)}
                  className={cx(
                    "edge",
                    selectedEdgeId === edge.edge_id && "is-selected",
                    problemEdgeId === edge.edge_id && "is-selected",
                  )}
                  markerEnd="url(#blueprint-arrow)"
                  onClick={(event) => {
                    event.stopPropagation();
                    onSelectEdge(edge.edge_id);
                    onSelectNode(null);
                  }}
                >
                  <title>{`${nodeTitle(source, strategies, units)} → ${nodeTitle(target, strategies, units)}`}</title>
                </path>
              );
            })}
            {pending ? (
              <path
                d={`M ${pending.startX} ${pending.startY} C ${pending.startX + 34} ${pending.startY}, ${pending.x - 34} ${pending.y}, ${pending.x} ${pending.y}`}
                className="edge is-pending"
                markerEnd="url(#blueprint-arrow)"
              />
            ) : null}
          </svg>

          {graph.nodes.map((node) => {
            const result = results.get(node.node_id);
            const selected = selectedNodeId === node.node_id;
            const title = nodeTitle(node, strategies, units);
            return (
              <div
                key={node.node_id}
                className={cx("node", selected && "selected", problemNodeId === node.node_id && "has-problem")}
                data-kind={node.config.kind}
                style={{ left: node.x, top: node.y }}
                role="button"
                tabIndex={0}
                aria-pressed={selected}
                aria-label={`${nodeKindLabel(node.config.kind)} ${title}`}
                onPointerDown={(event) => {
                  if (event.button !== 0) return;
                  event.preventDefault();
                  event.stopPropagation();
                  onSelectNode(node.node_id);
                  onSelectEdge(null);
                  setDrag({
                    nodeId: node.node_id,
                    startX: event.clientX,
                    startY: event.clientY,
                    originX: node.x,
                    originY: node.y,
                  });
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    onSelectNode(node.node_id);
                    onSelectEdge(null);
                  }
                }}
              >
                <span className="node-kind">{nodeKindLabel(node.config.kind)}</span>
                <span className="node-name" title={title}>
                  {title}
                </span>
                <span className="node-metric">
                  <span>{result ? nodeMetricLabel(node.config.kind) : "结果"}</span>
                  <b>{result ? formatNumber(result.total, 0) : "—"}</b>
                </span>
                <span className="node-state" title={result ? resultText(result.status) : "本轮未运行"}>
                  <StateDot tone={result ? resultTone(result.status) : "unknown"} />
                </span>
                <span
                  className="node-port in"
                  data-input-node={node.node_id}
                  aria-hidden="true"
                  onPointerDown={(event) => event.stopPropagation()}
                />
                <span
                  className="node-port out"
                  aria-label={`从 ${title} 拖出连线`}
                  role="button"
                  tabIndex={-1}
                  onPointerDown={(event) => {
                    if (event.button !== 0) return;
                    event.preventDefault();
                    event.stopPropagation();
                    const startX = node.x + 120;
                    const startY = node.y + 36;
                    setPending({ sourceId: node.node_id, startX, startY, x: startX, y: startY });
                  }}
                />
              </div>
            );
          })}
        </div>
      </div>

      {graph.nodes.length === 0 ? (
        <div className="canvas-empty">
          <div className="empty">
            <Icon name="workflow" size={24} className="empty-icon" />
            <h3>这张工作流还没有节点</h3>
            <p>从来源或持仓起步，再连接筛选、排序、截取与买卖节点。保存后才会产生可触发的修订。</p>
            <div className="empty-action">
              <Button variant="primary" icon="plus" onClick={onAddNode}>
                添加第一个节点
              </Button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
