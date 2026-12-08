/**
 * 图画布：拖动节点改坐标，从右侧端口拖到另一节点建立连线，点击节点或连线选中。
 * 拖动空白处平移，Ctrl+滚轮或右下角按钮缩放，「适应」把整张图收进视口。
 * 只读时（无拖动与连线回调）画布按图的包围盒收紧并在视口内居中。
 * 坐标只用于展示，不决定执行次序或优先级。
 */
import {
  ArrowDownRight,
  ArrowUpRight,
  Briefcase,
  Database,
  Funnel,
  ListOrdered,
  Maximize,
  Merge,
  Minus,
  Plus,
  Scissors,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useRef, useState, type PointerEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { Separator } from "@/components/ui/separator";
import { Tip } from "@/components/ui/tooltip";
import { connectionKind, isTerminal, type Graph } from "@/lib/graph";
import type { Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

export const NODE_W = 172;
export const NODE_H = 56;
const GRID = 8;
const PAD = 160;
/** 只读画布在图包围盒四周留的边距（px），容纳节点上方的结果徽标。 */
const MARGIN = 32;
const MIN_ZOOM = 0.4;
const MAX_ZOOM = 1.5;

export type Selection = { node: string } | { edge: string } | undefined;

/** 在节点右上角标记参与状态；quiet 为静默微字（如未参与本轮），避免满屏贴纸噪声。 */
export type Overlay = {
  label?: string;
  tone: Tone;
  count?: string;
  title?: string;
  /** 静默次级态：节点降透且标签退为轻文字，不叠重描边徽标。 */
  quiet?: boolean;
};

/** 按 8px 网格对齐；允许负图坐标，避免居中偏移后画布上半/左半区域拖不上去。 */
const snap = (v: number) => Math.round(v / GRID) * GRID;
const clamp = (z: number) =>
  Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.round(z * 100) / 100));

const NEUTRAL = "bg-inset text-muted-foreground";
const ENTRY_TONE = "bg-muted text-foreground";

/** 节点类别的图标与克制语义色调：严守无色系框架，仅 A 股买入红、卖出绿携带方向色彩。 */
const KIND_VISUAL: Record<string, { icon: LucideIcon; tone: string }> = {
  trigger: { icon: Zap, tone: ENTRY_TONE },
  source: { icon: Database, tone: ENTRY_TONE },
  positions: { icon: Briefcase, tone: ENTRY_TONE },
  filter: { icon: Funnel, tone: NEUTRAL },
  set: { icon: Merge, tone: NEUTRAL },
  sort: { icon: ListOrdered, tone: NEUTRAL },
  take: { icon: Scissors, tone: NEUTRAL },
  buy: { icon: ArrowUpRight, tone: "bg-buy/10 text-buy-fg" },
  sell: { icon: ArrowDownRight, tone: "bg-sell/10 text-sell-fg" },
};

/** 节点类别图标块，画布、节点面板与结果表共用同一套视觉。 */
export function KindIcon({ kind, className }: { kind: string; className?: string }) {
  const visual = KIND_VISUAL[kind] ?? { icon: Funnel, tone: NEUTRAL };
  const Icon = visual.icon;
  return (
    <span aria-hidden className={cn("grid size-7 flex-none place-items-center rounded-md", visual.tone, className)}>
      <Icon className="size-3.5" strokeWidth={2} />
    </span>
  );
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
  /** 外层容器：尺寸不受滚动条影响，作为适应与铺底的视口尺寸来源。 */
  const frameRef = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(1);
  const [drag, setDrag] = useState<{
    id: string;
    dx: number;
    dy: number;
    x: number;
    y: number;
    cx: number;
    cy: number;
    moved: boolean;
  }>();
  const [press, setPress] = useState<{
    target: Exclude<Selection, undefined>;
    cx: number;
    cy: number;
    moved: boolean;
  }>();
  const [link, setLink] = useState<{ from: string; x: number; y: number }>();
  const [pan, setPan] = useState<{
    cx: number;
    cy: number;
    sl: number;
    st: number;
    moved: boolean;
  }>();
  const readOnly = !onMove && !onConnect;
  const xs = graph.nodes.map(n => n.x);
  const ys = graph.nodes.map(n => n.y);
  const minX = xs.length ? Math.min(...xs) : 0;
  const minY = ys.length ? Math.min(...ys) : 0;
  const boxW = xs.length ? Math.max(...xs) + NODE_W - minX : 0;
  const boxH = ys.length ? Math.max(...ys) + NODE_H - minY : 0;
  // 视图偏移只影响显示：渲染坐标 = 图坐标 + origin，保存的坐标不变。
  // 查看与编辑共用同一套偏移与适应规则，切换模式时图的位置和缩放保持一致。
  const [origin, setOrigin] = useState(() => ({ x: MARGIN - minX, y: MARGIN - minY }));
  const [view, setView] = useState({ w: 0, h: 0 });
  // 拖动期间在画布内本地覆写该节点坐标，松手时再提交给父组件，避免 60fps 触发整图校验与重绘。
  const nodes = graph.nodes.map((n) => {
    const gx = drag && drag.id === n.node_id ? drag.x : n.x;
    const gy = drag && drag.id === n.node_id ? drag.y : n.y;
    return { ...n, x: gx + origin.x, y: gy + origin.y };
  });
  const byId = new Map(nodes.map((n) => [n.node_id, n]));
  // 平时只在最远节点外留边距并至少铺满视口；拖动节点时临时多留空间，便于往右下拖出。
  const room = drag ? PAD : MARGIN;
  const width = Math.max(Math.floor(view.w / zoom), ...nodes.map((n) => n.x + NODE_W + room));
  const height = Math.max(Math.floor(view.h / zoom), ...nodes.map((n) => n.y + NODE_H + room));

  /** 指针位置换算为渲染坐标（已除去缩放与滚动）。 */
  const atView = (e: PointerEvent) => {
    const el = ref.current!;
    const r = el.getBoundingClientRect();
    return {
      x: (e.clientX - r.left + el.scrollLeft) / zoom,
      y: (e.clientY - r.top + el.scrollTop) / zoom,
    };
  };
  /** 指针位置换算为图坐标。 */
  const at = (e: PointerEvent) => {
    const p = atView(e);
    return { x: p.x - origin.x, y: p.y - origin.y };
  };

  /** 以视口内 (cx, cy) 为中心缩放，保持该点下的内容不动。 */
  const zoomAt = (next: number, cx?: number, cy?: number) => {
    const el = ref.current;
    const z = clamp(next);
    if (!el || z === zoom) return;
    manualZoom.current = true;
    const px = cx ?? el.clientWidth / 2;
    const py = cy ?? el.clientHeight / 2;
    const gx = (el.scrollLeft + px) / zoom;
    const gy = (el.scrollTop + py) / zoom;
    setZoom(z);
    requestAnimationFrame(() => el.scrollTo(gx * z - px, gy * z - py));
  };

  /**
   * 适应：缩放到整张图放得下（不放大超过 100%），并把图的包围盒放在视口正中。
   * 视口尺寸取外层容器而不是滚动区：滚动条出现或消失会改变滚动区可用宽高，
   * 若以它为准会形成「适应 → 出现滚动条 → 尺寸变化 → 再适应」的循环抖动。
   * 缩放比与偏移都向下取整，保证内容不超出视口、不产生滚动条。
   */
  const fit = () => {
    const box = frameRef.current;
    const el = ref.current;
    if (!box || !el || !box.clientWidth || !box.clientHeight) return;
    const vw = box.clientWidth;
    const vh = box.clientHeight;
    lastSize.current = { w: vw, h: vh };
    setView({ w: vw, h: vh });
    if (!graph.nodes.length) return;
    const ratio = Math.min(vw / (boxW + 2 * MARGIN), vh / (boxH + 2 * MARGIN));
    const z = Math.min(1, Math.max(MIN_ZOOM, Math.floor(ratio * 100) / 100));
    const x = Math.floor(Math.max(MARGIN, (vw / z - boxW) / 2) - minX);
    const y = Math.floor(Math.max(MARGIN, (vh / z - boxH) / 2) - minY);
    setZoom(z);
    setOrigin((o) => (o.x === x && o.y === y ? o : { x, y }));
    requestAnimationFrame(() => el.scrollTo(0, 0));
  };
  const fitRef = useRef(fit);
  fitRef.current = fit;
  // 用户手动缩放后不再自动适应，避免打断查看。
  const manualZoom = useRef(false);
  // 上次适应时的外层尺寸；尺寸没变的通知直接忽略。
  const lastSize = useRef({ w: 0, h: 0 });

  // 打开时若整张图放不下，先缩到能看全（不会放大），并居中。
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(fit, []);

  // 外层尺寸变化（如展开或收起结果抽屉、窗口缩放）时：查看模式重新适应；
  // 编辑模式只更新铺底尺寸，不移动正在编辑的图。
  useEffect(() => {
    const box = frameRef.current;
    if (!box || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      const w = box.clientWidth;
      const h = box.clientHeight;
      if (!w || !h || (w === lastSize.current.w && h === lastSize.current.h)) return;
      lastSize.current = { w, h };
      if (readOnly && !manualZoom.current) fitRef.current();
      else setView({ w, h });
    });
    observer.observe(box);
    return () => observer.disconnect();
  }, [readOnly]);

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

  const finishPointer = () => {
    if (pan && !pan.moved) onSelect?.(undefined);
    if (drag) {
      if (drag.moved) onMove?.(drag.id, drag.x, drag.y);
      else onSelect?.({ node: drag.id });
    }
    if (press && !press.moved) onSelect?.(press.target);
    setDrag(undefined);
    setPress(undefined);
    setLink(undefined);
    setPan(undefined);
  };

  const cancelPointer = () => {
    if (drag && drag.moved) onMove?.(drag.id, drag.x, drag.y);
    setDrag(undefined);
    setPress(undefined);
    setLink(undefined);
    setPan(undefined);
  };

  return (
    <div ref={frameRef} className="relative h-full min-h-0 overflow-hidden">
      <div
        ref={ref}
        className={cn(
          "h-full overflow-auto bg-inset [background-image:radial-gradient(var(--border)_0.9px,transparent_0.9px)] [background-size:22px_22px]",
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
          if (drag) {
            if (!drag.moved && Math.abs(e.clientX - drag.cx) + Math.abs(e.clientY - drag.cy) <= 3) {
              return;
            }
            const p = at(e);
            // 允许自由拖到可视画布的上半与左半区域，仅确保渲染坐标保留顶部/左侧边距不跑出画布外。
            const minGraphX = Math.ceil((MARGIN - origin.x) / GRID) * GRID;
            const minGraphY = Math.ceil((MARGIN - origin.y) / GRID) * GRID;
            const x = Math.max(snap(p.x - drag.dx), minGraphX);
            const y = Math.max(snap(p.y - drag.dy), minGraphY);
            if (!drag.moved || x !== drag.x || y !== drag.y) {
              setDrag({ ...drag, x, y, moved: true });
            }
          } else if (press) {
            if (!press.moved && Math.abs(e.clientX - press.cx) + Math.abs(e.clientY - press.cy) > 4) {
              setPress({ ...press, moved: true });
            }
          } else if (link) setLink({ ...link, ...atView(e) });
        }}
        onPointerUp={finishPointer}
        onPointerLeave={cancelPointer}
        onPointerCancel={cancelPointer}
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
              className="pointer-events-none absolute top-0 left-0 overflow-visible"
            >
              <defs>
                <marker id="edge-arrow-data" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
                  <path d="M1,1.5 L7,4 L1,6.5 z" className="fill-muted-foreground/65" />
                </marker>
                <marker id="edge-arrow-start" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
                  <path d="M1,1.5 L7,4 L1,6.5 z" className="fill-faint/75" />
                </marker>
                <marker id="edge-arrow-active" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
                  <path d="M1,1.5 L7,4 L1,6.5 z" className="fill-primary" />
                </marker>
                <marker id="edge-arrow-bad" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
                  <path d="M1,1.5 L7,4 L1,6.5 z" className="fill-destructive" />
                </marker>
              </defs>
              {graph.edges.map((e) => {
                const a = byId.get(e.source_node_id);
                const b = byId.get(e.target_node_id);
                if (!a || !b) return null;
                const on =
                  selection && "edge" in selection && selection.edge === e.edge_id;
                const bad = flagged?.has(e.edge_id);
                const startEdge = e.kind === "start";
                const d = curve(a.x + NODE_W, a.y + NODE_H / 2, b.x - 2, b.y + NODE_H / 2);
                const marker = bad
                  ? "url(#edge-arrow-bad)"
                  : on
                    ? "url(#edge-arrow-active)"
                    : startEdge
                      ? "url(#edge-arrow-start)"
                      : "url(#edge-arrow-data)";
                return (
                  <g
                    key={e.edge_id}
                    className={onConnect ? "pointer-events-auto cursor-pointer" : undefined}
                    onPointerDown={(ev) => {
                      ev.stopPropagation();
                      if ((!ev.button || ev.button === 0) && onSelect) {
                        setPress({ target: { edge: e.edge_id }, cx: ev.clientX ?? 0, cy: ev.clientY ?? 0, moved: false });
                      }
                    }}
                  >
                    <path d={d} stroke="transparent" strokeWidth={14} fill="none" />
                    <path
                      d={d}
                      fill="none"
                      strokeLinecap="round"
                      strokeWidth={on ? 2.5 : 1.75}
                      strokeDasharray={startEdge ? "5 4" : undefined}
                      markerEnd={marker}
                      className={cn(
                        "transition-colors",
                        bad
                          ? "stroke-destructive"
                          : on
                            ? "stroke-primary"
                            : startEdge
                              ? "stroke-faint/65"
                              : "stroke-muted-foreground/55",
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
                      strokeWidth={2}
                      strokeDasharray="4 3"
                      markerEnd="url(#edge-arrow-active)"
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
              const muted = res?.quiet ?? (res?.tone === "mute" && !res.count && !res.label);
              return (
                <div
                  key={n.node_id}
                  style={{ left: n.x, top: n.y, width: NODE_W, height: NODE_H }}
                  className={cn(
                    "absolute flex touch-none items-center gap-2.5 rounded-xl border bg-card pr-3 pl-3 shadow-node transition-[border-color,box-shadow,transform] select-none",
                    onSelect && "cursor-pointer hover:border-input hover:shadow-node-hover",
                    onMove && "cursor-grab active:cursor-grabbing",
                    !n.enabled && "border-dashed opacity-55",
                    muted && "border-border-soft opacity-50 shadow-none",
                    bad && "border-destructive/75 ring-2 ring-destructive/15",
                    res?.tone === "fail" && !bad && "border-destructive/55",
                    res?.tone === "warn" && !bad && "border-warn/50",
                    res?.tone === "live" && !on && "border-info/50",
                    on && "border-foreground/60 ring-2 ring-foreground/10",
                    link && link.from !== n.node_id && connectionKind(byId.get(link.from)!.config.kind, kind) && "border-foreground/50 ring-2 ring-foreground/10",
                  )}
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    if (e.button && e.button !== 0) return;
                    if (onMove) {
                      const p = at(e);
                      const gx = n.x - origin.x;
                      const gy = n.y - origin.y;
                      setDrag({
                        id: n.node_id,
                        dx: p.x - gx,
                        dy: p.y - gy,
                        x: gx,
                        y: gy,
                        cx: e.clientX ?? 0,
                        cy: e.clientY ?? 0,
                        moved: false,
                      });
                    } else if (onSelect) {
                      setPress({
                        target: { node: n.node_id },
                        cx: e.clientX ?? 0,
                        cy: e.clientY ?? 0,
                        moved: false,
                      });
                    }
                  }}
                  onPointerUp={() => {
                    if (link && link.from !== n.node_id) {
                      onConnect?.(link.from, n.node_id);
                      setLink(undefined);
                    }
                  }}
                >
                  {kind !== "trigger" && (
                    <span className="absolute top-1/2 -left-[5px] size-2.5 -translate-y-1/2 rounded-full border-2 border-input bg-card" />
                  )}
                  <KindIcon kind={kind} />
                  <span className="flex min-w-0 flex-col gap-0.5">
                    <span className="flex items-center gap-1.5 text-xs leading-tight font-semibold">
                      {kindName(kind)}
                      {!n.enabled && (
                        <span className="text-2xs font-normal text-faint">已停用</span>
                      )}
                    </span>
                    <span className="truncate text-2xs leading-tight text-muted-foreground">
                      {summary(n.node_id)}
                    </span>
                  </span>
                  {res && (
                    <Tip content={res.title}>
                      <span
                        className={cn(
                          "absolute -top-2.5 right-2 flex items-center gap-1",
                          !res.title && "pointer-events-none",
                        )}
                      >
                        {res.quiet ? (
                          res.label && (
                            <span className="rounded bg-inset/95 px-1.5 text-[10px] leading-4 text-faint">
                              {res.label}
                            </span>
                          )
                        ) : (
                          <>
                            {res.count && (
                              <span className="inline-flex h-[19px] items-center gap-1 rounded-[5px] border border-border bg-card px-1.5 font-mono text-2xs leading-none text-foreground shadow-control tabular-nums">
                                {!res.label && (
                                  <i
                                    aria-hidden
                                    className={cn(
                                      "size-[5px] rounded-full",
                                      res.tone === "ok"
                                        ? "bg-ok"
                                        : res.tone === "warn"
                                          ? "bg-warn"
                                          : res.tone === "fail"
                                            ? "bg-destructive"
                                            : res.tone === "live"
                                              ? "bg-info"
                                              : "bg-faint",
                                    )}
                                  />
                                )}
                                {res.count}
                              </span>
                            )}
                            {res.label && (
                              <span className="rounded-[5px] bg-card shadow-control">
                                <Badge tone={res.tone} dot={res.tone === "live"}>
                                  {res.label}
                                </Badge>
                              </span>
                            )}
                          </>
                        )}
                      </span>
                    </Tip>
                  )}
                  {!onConnect && !isTerminal(kind) && (
                    <span className="absolute top-1/2 -right-[5px] size-2.5 -translate-y-1/2 rounded-full border-2 border-input bg-card" />
                  )}
                  {onConnect && !isTerminal(kind) && (
                    <Tip content={kind === "trigger" ? "拖到来源或持仓建立启动连线" : "拖到下游节点建立数据连线"}>
                      <span
                        aria-label={kind === "trigger" ? "拖到来源或持仓建立启动连线" : "拖到下游节点建立数据连线"}
                        // 与查看模式的端口同一外观，悬停时放大并变为主色；伪元素扩大可点区域。
                        className="absolute top-1/2 -right-[5px] size-2.5 -translate-y-1/2 cursor-crosshair rounded-full border-2 border-input bg-card transition-transform before:absolute before:-inset-2 before:content-[''] hover:scale-150 hover:border-primary hover:bg-primary"
                        onPointerDown={(e) => {
                          e.stopPropagation();
                          const p = atView(e);
                          setLink({ from: n.node_id, x: p.x, y: p.y });
                        }}
                      />
                    </Tip>
                  )}
                </div>
              );
            })}
          </div>
        </div>
        {!graph.nodes.length && onConnect && (
          <div className="pointer-events-none absolute inset-0 grid place-items-center">
            <p className="flex flex-col items-center gap-1 text-center text-xs text-faint">
              <span className="font-medium text-muted-foreground">空白画布</span>
              从左侧节点面板添加「触发入口」和起点，再从节点右侧端口拖线连接
            </p>
          </div>
        )}
      </div>
      <div className="absolute right-3 bottom-3 flex items-center gap-0.5 rounded-lg border border-border bg-card p-0.5 shadow-control">
        <Tip content="缩小（Ctrl+滚轮）">
          <button
            type="button"
            aria-label="缩小"
            className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
            disabled={zoom <= MIN_ZOOM}
            onClick={() => zoomAt(zoom / 1.2)}
          >
            <Minus className="size-3.5" />
          </button>
        </Tip>
        <Tip content="恢复 100%">
          <button
            type="button"
            aria-label="恢复 100%"
            className="h-6 w-11 rounded-md font-mono text-2xs text-body tabular-nums hover:bg-accent"
            onClick={() => zoomAt(1)}
          >
            {Math.round(zoom * 100)}%
          </button>
        </Tip>
        <Tip content="放大（Ctrl+滚轮）">
          <button
            type="button"
            aria-label="放大"
            className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
            disabled={zoom >= MAX_ZOOM}
            onClick={() => zoomAt(zoom * 1.2)}
          >
            <Plus className="size-3.5" />
          </button>
        </Tip>
        <Separator orientation="vertical" className="mx-0.5 h-3.5" />
        <Tip content="适应窗口：把整张图收进视口">
          <button
            type="button"
            className="flex h-6 items-center gap-1 rounded-md px-2 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
            disabled={!graph.nodes.length}
            onClick={() => ((manualZoom.current = false), fit())}
          >
            <Maximize className="size-3" />
            适应
          </button>
        </Tip>
      </div>
    </div>
  );
}
