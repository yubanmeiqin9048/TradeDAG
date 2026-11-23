import { useEffect, useMemo, useRef, useState } from "react";
import type { Graph, NodeConfig, NodeResult, Strategy, Unit } from "../../api/types";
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

/** 节点类型对应的种类圆点着色；画布节点按种类区分，节点面板沿用默认主色。 */
const KIND_DOT: Record<NodeConfig["kind"], string> = {
  source: "before:bg-info",
  positions: "before:bg-violet",
  filter: "before:bg-[#dc6803]",
  set: "before:bg-teal",
  sort: "before:bg-[#6941c6]",
  take: "before:bg-[#475467]",
  buy: "before:bg-success",
  sell: "before:bg-danger",
};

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
      className="relative min-h-0 flex-1 overflow-auto bg-[#fbfcfd] bg-[radial-gradient(circle_at_1px_1px,#dfe3ea_1px,transparent_0)] bg-size-[20px_20px]"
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
          className="relative min-h-full min-w-full"
          style={{ width: bounds.width, height: bounds.height, transform: `scale(${zoom})`, transformOrigin: "0 0" }}
          onPointerDown={(event) => {
            if (event.target === event.currentTarget) {
              onSelectNode(null);
              onSelectEdge(null);
            }
          }}
        >
          <svg
            className="absolute inset-0 h-full w-full overflow-visible"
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
              const highlighted = selectedEdgeId === edge.edge_id || problemEdgeId === edge.edge_id;
              return (
                <path
                  key={edge.edge_id}
                  d={edgePath(source, target)}
                  className={cx(
                    "cursor-pointer fill-none [pointer-events:stroke]",
                    highlighted
                      ? "stroke-primary stroke-2"
                      : "stroke-neutral-dot stroke-[1.5] hover:stroke-primary",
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
                className="cursor-pointer fill-none stroke-primary stroke-[1.5] [pointer-events:stroke] [stroke-dasharray:5_4]"
                markerEnd="url(#blueprint-arrow)"
              />
            ) : null}
          </svg>

          {graph.nodes.map((node) => {
            const result = results.get(node.node_id);
            const selected = selectedNodeId === node.node_id;
            const hasProblem = problemNodeId === node.node_id;
            const title = nodeTitle(node, strategies, units);
            return (
              <div
                key={node.node_id}
                className={cx(
                  "absolute h-[72px] w-[120px] touch-none rounded-md border bg-panel text-left shadow-[0_1px_2px_rgba(16,24,40,0.05)]",
                  "pt-[7px] pr-[9px] pb-[6px] pl-[11px]",
                  hasProblem
                    ? "border-danger-border-strong"
                    : selected
                      ? "border-primary outline-2 outline-offset-1 outline-primary"
                      : "border-line-strong hover:border-neutral-dot",
                )}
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
                <span
                  className={cx(
                    "flex items-center gap-1 text-[10.5px] tracking-[0.03em] text-muted",
                    "before:size-[5px] before:rounded-full before:bg-primary before:content-['']",
                    KIND_DOT[node.config.kind],
                  )}
                >
                  {nodeKindLabel(node.config.kind)}
                </span>
                <span className="mt-px block truncate text-body font-semibold" title={title}>
                  {title}
                </span>
                <span className="mt-[5px] flex items-baseline justify-between gap-1 text-[10.5px] text-muted [&_b]:font-num [&_b]:text-body [&_b]:font-semibold [&_b]:tabular-nums [&_b]:text-ink">
                  <span>{result ? nodeMetricLabel(node.config.kind) : "结果"}</span>
                  <b>{result ? formatNumber(result.total, 0) : "—"}</b>
                </span>
                <span className="absolute top-[7px] right-[7px]" title={result ? resultText(result.status) : "本轮未运行"}>
                  <StateDot tone={result ? resultTone(result.status) : "unknown"} />
                </span>
                <span
                  className="absolute top-1/2 -left-[5px] z-[2] -mt-[5px] size-[10px] rounded-full border-[1.5px] border-line-strong bg-panel hover:border-primary"
                  data-input-node={node.node_id}
                  aria-hidden="true"
                  onPointerDown={(event) => event.stopPropagation()}
                />
                <span
                  className="absolute top-1/2 -right-[5px] z-[2] -mt-[5px] size-[10px] cursor-crosshair rounded-full border-[1.5px] border-line-strong bg-panel hover:border-primary hover:bg-primary"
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
        <div className="absolute inset-0 flex items-center justify-center">
          <div className="px-4 py-7 text-center text-muted">
            <Icon name="workflow" size={24} className="text-neutral-dot" />
            <h3 className="mt-2 text-base font-semibold text-ink">这张工作流还没有节点</h3>
            <p className="mx-auto mt-1 max-w-[44ch] text-[11.5px] leading-[1.55]">
              从来源或持仓起步，再连接筛选、排序、截取与买卖节点。保存后才会产生可触发的修订。
            </p>
            <div className="mt-3">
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
