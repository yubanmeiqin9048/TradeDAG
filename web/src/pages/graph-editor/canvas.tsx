/**
 * 图画布：拖动节点改坐标，从右侧端口拖到另一节点建立连线，点击节点或连线选中。
 * 拖动空白处平移，Ctrl+滚轮或左下角按钮缩放，「适应」把整张图收进视口。
 * 坐标只用于展示，不决定执行次序或优先级。
 */
import { Maximize, Minus, Plus } from "lucide-react";
import { useEffect, useRef, useState, type PointerEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { connectionKind, isStart, isTerminal, type Graph } from "@/lib/graph";
import type { Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

export const NODE_W = 164;
export const NODE_H = 56;
const GRID = 8;
const PAD = 160;
const MIN_ZOOM = 0.4;
const MAX_ZOOM = 1.5;

export type Selection = { node: string } | { edge: string } | undefined;

/** 在节点右上角标记参与状态。 */
export type Overlay = { label: string; tone: Tone; count?: string; title?: string };

const snap = (v: number) => Math.max(0, Math.round(v / GRID) * GRID);
const clamp = (z: number) =>
  Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.round(z * 100) / 100));

/** 节点类别色条：来源蓝、处理灰、买入红、卖出绿（A 股习惯）。 */
function stripe(kind: string): string {
  if (kind === "buy") return "before:bg-buy";
  if (kind === "sell") return "before:bg-sell";
  if (isStart(kind as never)) return "before:bg-info";
  return "before:bg-faint/60";
}

/** 连线贝塞尔曲线；目标在左侧（往回连）时控制点只按纵向距离外伸，避免大幅斜穿画布。 */
function curve(x1: number, y1: number, x2: number, y2: number) {
  const d =
    x2 >= x1
      ? Math.max(40, (x2 - x1) / 2)
      : Math.min(120, Math.max(48, Math.abs(y2 - y1) / 2));
  return `M${x1},${y1} C${x1 + d},${y1} ${x2 - d},${y2} ${x2},${y2}`;
}

export function Canvas({
  graph,
  kindName,
  summary,
  selection,
  flagged,
  overlay,
  onSelect,
  onMove,
  onConnect,
}: {
  graph: Graph;
  kindName: (kind: string) => string;
  summary: (nodeId: string) => string;
  selection: Selection;
  /** 草稿校验定位到的节点与连线。 */
  flagged?: Set<string>;
  /** 草稿可达性或指定轮次的结果标记。 */
  overlay?: Map<string, Overlay>;
  onSelect?: (s: Selection) => void;
  onMove?: (id: string, x: number, y: number) => void;
  onConnect?: (source: string, target: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(1);
  const [drag, setDrag] = useState<{ id: string; dx: number; dy: number }>();
  const [link, setLink] = useState<{ from: string; x: number; y: number }>();
  const [pan, setPan] = useState<{
    cx: number;
    cy: number;
    sl: number;
    st: number;
    moved: boolean;
  }>();
  const left = Math.min(0, ...graph.nodes.map(n => n.x));
  const top = Math.min(0, ...graph.nodes.map(n => n.y));
  const nodes = left || top
    ? graph.nodes.map(n => ({ ...n, x: n.x - left, y: n.y - top }))
    : graph.nodes;
  const byId = new Map(nodes.map((n) => [n.node_id, n]));
  const width = Math.max(720, ...nodes.map((n) => n.x + NODE_W + PAD));
  const height = Math.max(360, ...nodes.map((n) => n.y + NODE_H + PAD));

  /** 指针位置换算为图坐标（已除去缩放）。 */
  const at = (e: PointerEvent) => {
    const el = ref.current!;
    const r = el.getBoundingClientRect();
    return {
      x: (e.clientX - r.left + el.scrollLeft) / zoom,
      y: (e.clientY - r.top + el.scrollTop) / zoom,
    };
  };

  /** 以视口内 (cx, cy) 为中心缩放，保持该点下的内容不动。 */
  const zoomAt = (next: number, cx?: number, cy?: number) => {
    const el = ref.current;
    const z = clamp(next);
    if (!el || z === zoom) return;
    const px = cx ?? el.clientWidth / 2;
    const py = cy ?? el.clientHeight / 2;
    const gx = (el.scrollLeft + px) / zoom;
    const gy = (el.scrollTop + py) / zoom;
    setZoom(z);
    requestAnimationFrame(() => el.scrollTo(gx * z - px, gy * z - py));
  };

  const fit = () => {
    const el = ref.current;
    if (!el || !nodes.length || !el.clientWidth || !el.clientHeight) return;
    const x0 = Math.min(...nodes.map((n) => n.x)) - 24;
    const y0 = Math.min(...nodes.map((n) => n.y)) - 24;
    const x1 = Math.max(...nodes.map((n) => n.x)) + NODE_W + 24;
    const y1 = Math.max(...nodes.map((n) => n.y)) + NODE_H + 24;
    const z = Math.min(
      1,
      clamp(Math.min(el.clientWidth / (x1 - x0), el.clientHeight / (y1 - y0))),
    );
    setZoom(z);
    requestAnimationFrame(() => el.scrollTo(Math.max(0, x0) * z, Math.max(0, y0) * z));
  };

  // 打开时若整张图放不下，先缩到能看全（不会放大）。
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(fit, []);

  // Ctrl+滚轮缩放；需要非被动监听才能阻止浏览器整页缩放。
  const zoomRef = useRef(zoomAt);
  zoomRef.current = zoomAt;
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const r = el.getBoundingClientRect();
      zoomRef.current(
        zoom * (e.deltaY < 0 ? 1.1 : 1 / 1.1),
        e.clientX - r.left,
        e.clientY - r.top,
      );
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoom]);

  const end = () => {
    if (pan && !pan.moved) onSelect?.(undefined);
    setDrag(undefined);
    setLink(undefined);
    setPan(undefined);
  };

  return (
    <div className="relative h-full min-h-0">
      <div
        ref={ref}
        className={cn(
          "h-full overflow-auto bg-inset [background-image:radial-gradient(var(--border)_1px,transparent_1px)] [background-size:16px_16px]",
          pan?.moved && "cursor-grabbing",
        )}
        onPointerMove={(e) => {
          if (pan) {
            const dx = e.clientX - pan.cx;
            const dy = e.clientY - pan.cy;
            if (!pan.moved && Math.abs(dx) + Math.abs(dy) > 3)
              setPan({ ...pan, moved: true });
            ref.current!.scrollTo(pan.sl - dx, pan.st - dy);
            return;
          }
          const p = at(e);
          if (drag) onMove?.(drag.id, snap(p.x - drag.dx), snap(p.y - drag.dy));
          else if (link) setLink({ ...link, x: p.x, y: p.y });
        }}
        onPointerUp={end}
        onPointerLeave={end}
        // 节点、端口与连线都会阻止冒泡，能到这里的只有空白处：拖动平移，单击取消选中。
        onPointerDown={(e) =>
          e.button === 0 &&
          setPan({
            cx: e.clientX,
            cy: e.clientY,
            sl: ref.current!.scrollLeft,
            st: ref.current!.scrollTop,
            moved: false,
          })
        }
      >
        <div
          style={{ width: width * zoom, height: height * zoom }}
          className="relative"
        >
          <div
            style={{
              width,
              height,
              transform: `scale(${zoom})`,
              transformOrigin: "0 0",
            }}
            className="absolute top-0 left-0"
          >
            <svg
              width={width}
              height={height}
              className="pointer-events-none absolute top-0 left-0"
            >
              {graph.edges.map((e) => {
                const a = byId.get(e.source_node_id);
                const b = byId.get(e.target_node_id);
                if (!a || !b) return null;
                const on =
                  selection && "edge" in selection && selection.edge === e.edge_id;
                const bad = flagged?.has(e.edge_id);
                const d = curve(a.x + NODE_W, a.y + NODE_H / 2, b.x, b.y + NODE_H / 2);
                return (
                  <g
                    key={e.edge_id}
                    className={onConnect ? "pointer-events-auto cursor-pointer" : undefined}
                    onPointerDown={(ev) => {
                      ev.stopPropagation();
                      onSelect?.({ edge: e.edge_id });
                    }}
                  >
                    <path d={d} stroke="transparent" strokeWidth={12} fill="none" />
                    <path
                      d={d}
                      fill="none"
                      strokeWidth={on ? 2.5 : 1.75}
                      strokeDasharray={e.kind === "start" ? "6 3" : undefined}
                      className={cn(
                        bad
                          ? "stroke-destructive"
                          : on
                            ? "stroke-primary"
                            : "stroke-muted-foreground",
                      )}
                    />
                  </g>
                );
              })}
              {link &&
                (() => {
                  const a = byId.get(link.from)!;
                  return (
                    <path
                      d={curve(a.x + NODE_W, a.y + NODE_H / 2, link.x, link.y)}
                      fill="none"
                      strokeWidth={1.5}
                      strokeDasharray="4 3"
                      className="stroke-primary"
                    />
                  );
                })()}
            </svg>
            {nodes.map((n) => {
              const kind = n.config.kind;
              const on =
                selection && "node" in selection && selection.node === n.node_id;
              const bad = flagged?.has(n.node_id);
              const res = overlay?.get(n.node_id);
              return (
                <div
                  key={n.node_id}
                  style={{ left: n.x, top: n.y, width: NODE_W, height: NODE_H }}
                  className={cn(
                    "absolute flex touch-none flex-col justify-center gap-0.5 rounded-md border border-input bg-card pr-3 pl-4 shadow-md shadow-black/30 select-none",
                    onMove && "cursor-grab hover:border-muted-foreground/60 active:cursor-grabbing",
                    "before:absolute before:inset-y-2 before:left-1.5 before:w-[3px] before:rounded-full before:content-['']",
                    stripe(kind),
                    !n.enabled && "opacity-50",
                    bad && "border-destructive/70",
                    on && "ring-2 ring-primary/70",
                    link && link.from !== n.node_id && connectionKind(byId.get(link.from)!.config.kind,kind) && "border-primary/60",
                  )}
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    if (onMove) {
                      const p = at(e);
                      setDrag({ id: n.node_id, dx: p.x - n.x, dy: p.y - n.y });
                    }
                    onSelect?.({ node: n.node_id });
                  }}
                  onPointerUp={() =>
                    link && link.from !== n.node_id && onConnect?.(link.from, n.node_id)
                  }
                >
                  {kind !== "trigger" && (
                    <span className="absolute top-1/2 -left-[6px] size-3 -translate-y-1/2 rounded-full border-2 border-input bg-inset" />
                  )}
                  <span className="flex items-center gap-1.5 text-xs font-semibold">
                    {kindName(kind)}
                    {!n.enabled && (
                      <span className="text-2xs font-normal text-faint">已停用</span>
                    )}
                  </span>
                  <span className="truncate text-2xs text-muted-foreground">
                    {summary(n.node_id)}
                  </span>
                  {res && (
                    <span
                      className="pointer-events-none absolute -top-2.5 right-2 flex items-center gap-1"
                      title={res.title}
                    >
                      {res.count && (
                        <span className="rounded bg-card px-1 font-mono text-2xs text-body tabular-nums shadow-sm">
                          {res.count}
                        </span>
                      )}
                      <Badge tone={res.tone} dot={res.tone === "live"}>
                        {res.label}
                      </Badge>
                    </span>
                  )}
                  {onConnect && !isTerminal(kind) && (
                    <span
                      title={kind === "trigger" ? "拖到来源或持仓建立启动连线" : "拖到下游节点建立数据连线"}
                      className="absolute top-1/2 -right-[7px] size-3.5 -translate-y-1/2 cursor-crosshair rounded-full border-2 border-primary bg-primary/40 hover:bg-primary"
                      onPointerDown={(e) => {
                        e.stopPropagation();
                        const p = at(e);
                        setLink({ from: n.node_id, x: p.x, y: p.y });
                      }}
                    />
                  )}
                </div>
              );
            })}
          </div>
        </div>
        {!graph.nodes.length && onConnect && (
          <p className="pointer-events-none absolute inset-0 grid place-items-center text-xs text-faint">
            从上方添加节点，再从节点右侧端口拖线连接
          </p>
        )}
      </div>
      <div className="absolute bottom-3 left-3 flex items-center gap-0.5 rounded-md border bg-card/95 p-0.5 shadow-md shadow-black/30">
        <button
          type="button"
          aria-label="缩小"
          title="缩小（Ctrl+滚轮）"
          className="grid size-6 place-items-center rounded text-muted-foreground hover:bg-overlay/5 hover:text-foreground disabled:opacity-40"
          disabled={zoom <= MIN_ZOOM}
          onClick={() => zoomAt(zoom / 1.2)}
        >
          <Minus className="size-3.5" />
        </button>
        <button
          type="button"
          title="恢复 100%"
          className="h-6 w-11 rounded font-mono text-2xs text-body tabular-nums hover:bg-overlay/5"
          onClick={() => zoomAt(1)}
        >
          {Math.round(zoom * 100)}%
        </button>
        <button
          type="button"
          aria-label="放大"
          title="放大（Ctrl+滚轮）"
          className="grid size-6 place-items-center rounded text-muted-foreground hover:bg-overlay/5 hover:text-foreground disabled:opacity-40"
          disabled={zoom >= MAX_ZOOM}
          onClick={() => zoomAt(zoom * 1.2)}
        >
          <Plus className="size-3.5" />
        </button>
        <span className="mx-0.5 h-4 w-px bg-border" aria-hidden />
        <button
          type="button"
          title="适应窗口：把整张图收进视口"
          className="flex h-6 items-center gap-1 rounded px-1.5 text-2xs text-muted-foreground hover:bg-overlay/5 hover:text-foreground disabled:opacity-40"
          disabled={!graph.nodes.length}
          onClick={fit}
        >
          <Maximize className="size-3" />
          适应
        </button>
      </div>
    </div>
  );
}
