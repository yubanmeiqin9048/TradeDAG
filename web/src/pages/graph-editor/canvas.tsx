/**
 * 无限图画布：基于单一相机变换 (x, y, zoom) 驱动世界坐标与动态点阵网格。
 * - 平移：拖动空白处、中键任意位置拖动、或按住 Space 拖动。
 * - 缩放：滚轮以鼠标为中心缩放，或使用右下角缩放条与「适应」按钮。
 * - 编排：拖动节点（支持 Shift 点击/框选多选整体拖动）、边缘自动平移、从端口拖线连线或拖到空白处就地建节点、
 *   点击节点右侧「+」快捷追加下游、从左侧面板拖入画布、右键菜单与可折叠小地图。
 * - 只读模式（无编辑回调）保留平移、缩放、适应与点选查看，并在容器尺寸变化时自动适应。
 */
import {
  AlertTriangle,
  ArrowLeftRight,
  Bookmark,
  BookmarkPlus,
  Briefcase,
  Calculator,
  CircleEqual,
  CircleMinus,
  CirclePlus,
  CircleX,
  Clock,
  Database,
  GitFork,
  GripVertical,
  List,
  ListOrdered,
  Map as MapIcon,
  Maximize,
  Merge,
  Minus,
  Plus,
  Scissors,
  ShieldAlert,
  Trash2,
  Zap,
  type LucideIcon,
} from "lucide-react";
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
  type PointerEvent,
} from "react";

import type { Definition, ResultStatus } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Separator } from "@/components/ui/separator";
import { StatusDot } from "@/components/ui/status-dot";
import { Toggle } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import {
  canConnectPorts,
  compatibleInputPorts,
  defaultInputPort,
  findPort,
  inputPorts,
  outputPorts,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeKind,
} from "@/lib/graph";
import { formatPortRatio, type Tone } from "@/lib/labels";
import { nodeDisplayTitle } from "@/lib/node-summary";
import {
  isRouteIncomputableHidden,
  isRouteOtherHidden,
  ROUTE_MODES,
  routeSummary,
  ruleSummary,
  visibleOutputPorts,
} from "@/lib/route-rules";
import { cn } from "@/lib/utils";

export const NODE_W = 176;
export const ROUTE_NODE_W = 192;
export const ROUTE_RUN_NODE_W = 236;
export const NODE_HEADER_H = 32;
export const NODE_BODY_H = 30;
export const NODE_SHELL_PAD_B = 6;
export const NODE_ROW_GAP = 4;
export const NODE_H = NODE_HEADER_H + NODE_BODY_H + NODE_SHELL_PAD_B;
export const ROUTE_HEADER_H = NODE_HEADER_H;
export const ROUTE_ROW_H = NODE_BODY_H;
export const ROUTE_FOOTER_ROW_H = 24;
export const SET_PORT_ROW_H = 28;
export const MAIN_PORT_Y = NODE_HEADER_H + NODE_BODY_H / 2;
export const NODE_DRAG_MIME = "application/x-tradedag-node-kind";

/** 计算节点卡片宽度：条件分流节点略宽以容纳序号、名称、摘要与运行统计。 */
export function nodeWidth(n: Pick<DraftNode, "config">, hasRunPorts = false): number {
  if (n.config.kind === "route") return hasRunPorts ? ROUTE_RUN_NODE_W : ROUTE_NODE_W;
  return NODE_W;
}

/** 计算节点卡片高度：外白卡承托 + 内嵌同心柔舱；条件分流与多端口节点按舱行数与 4px 间距展开。 */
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
      NODE_SHELL_PAD_B
    );
  }
  const maxPorts = Math.max(inputPorts(n.config).length, outputPorts(n.config).length);
  return maxPorts > 1
    ? NODE_HEADER_H + maxPorts * SET_PORT_ROW_H + (maxPorts - 1) * NODE_ROW_GAP + NODE_SHELL_PAD_B
    : NODE_H;
}

function portOffsetYForNode(
  node: DraftNode,
  portId: string,
  direction: "in" | "out",
  edges: readonly Edge[] = [],
  hasRunPorts = false,
): number {
  if (node.config.kind === "route") {
    if (direction === "in") return MAIN_PORT_Y;
    const ruleStride = ROUTE_ROW_H + NODE_ROW_GAP;
    const idx = node.config.rules.findIndex((r) => r.port_id === portId);
    if (idx >= 0) return NODE_HEADER_H + idx * ruleStride + ROUTE_ROW_H / 2;
    const rulesEnd =
      NODE_HEADER_H +
      node.config.rules.length * ROUTE_ROW_H +
      node.config.rules.length * NODE_ROW_GAP;
    if (portId === ROUTE_OTHER_PORT_ID) {
      return rulesEnd + ROUTE_FOOTER_ROW_H / 2;
    }
    if (portId === ROUTE_INCOMPUTABLE_PORT_ID) {
      const showOther = hasRunPorts || !isRouteOtherHidden(node.config, node.node_id, edges);
      return rulesEnd + (showOther ? ROUTE_FOOTER_ROW_H + NODE_ROW_GAP : 0) + ROUTE_FOOTER_ROW_H / 2;
    }
    return MAIN_PORT_Y;
  }
  const list = direction === "in" ? inputPorts(node.config) : outputPorts(node.config);
  const maxPorts = Math.max(inputPorts(node.config).length, outputPorts(node.config).length);
  if (maxPorts <= 1) return MAIN_PORT_Y;
  const totalBodyH = maxPorts * SET_PORT_ROW_H + (maxPorts - 1) * NODE_ROW_GAP;
  if (list.length <= 1) return NODE_HEADER_H + totalBodyH / 2;
  const idx = list.findIndex((p) => p.port_id === portId);
  if (idx < 0) return MAIN_PORT_Y;
  return NODE_HEADER_H + idx * (SET_PORT_ROW_H + NODE_ROW_GAP) + SET_PORT_ROW_H / 2;
}

function portPoint(
  node: DraftNode,
  portId: string,
  fallbackDirection: "in" | "out",
  edges: readonly Edge[] = [],
  hasRunPorts = false,
): { x: number; y: number } {
  const port = findPort(node.config, portId, fallbackDirection);
  const direction = port?.direction ?? fallbackDirection;
  const y = node.y + portOffsetYForNode(node, portId, direction, edges, hasRunPorts);
  const x = direction === "in" ? node.x - 4 : node.x + nodeWidth(node, hasRunPorts);
  return { x, y };
}

const GRID = 8;
/** 适应窗口时在图包围盒四周留的边距（px），容纳节点上方的结果徽标与右侧快捷按钮。 */
const MARGIN = 48;
/** 运行态展开条件分流出口后的最小纵向/横向安全间距（px），避免卡片与上方结果徽标互相遮挡。 */
const RUN_MIN_Y_GAP = 36;
const RUN_MIN_X_GAP = 36;
const RUN_ALIGN_TOL = 12;
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 2;
const AUTOPAN_EDGE = 48;
const AUTOPAN_MAX_SPEED = 14;
const MINIMAP_W = 168;
const MINIMAP_H = 104;
const TOP_QUICK_ADD_CLEARANCE = 44;
const BOTTOM_CANVAS_CONTROLS_CLEARANCE = 44;
const GRID_FINE_SPACING = 22;
const GRID_COARSE_SPACING = 44;
const GRID_ZOOM_THRESHOLD = 0.5;
const GRID_FINE_DOT_RADIUS = 0.95;
const GRID_COARSE_DOT_RADIUS = 0.8;
const NODE_HEADER_STYLE = { height: NODE_HEADER_H } as const;
const CANVAS_BOTTOM_RIGHT_CONTROLS_CLASS = "absolute right-3 bottom-3 z-10 flex flex-col items-end gap-2";
const CANVAS_ZOOM_BAR_CLASS = "flex items-center gap-0.5 rounded-lg border border-border bg-card p-0.5 shadow-control";

export type Selection =
  | { node: string; portId?: string }
  | { nodes: string[] }
  | { edge: string }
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

interface OverlayLayoutBox {
  node: DraftNode;
  origX: number;
  origY: number;
  x: number;
  y: number;
  width: number;
  height: number;
  widthDelta: number;
  heightDelta: number;
}

function shiftRightOfWidenedOverlays(items: OverlayLayoutBox[]): void {
  const byX = [...items].sort((a, b) => a.origX - b.origX || a.origY - b.origY);
  for (let i = 0; i < byX.length; i++) {
    const left = byX[i]!;
    if (left.widthDelta <= 0) continue;
    for (let j = i + 1; j < byX.length; j++) {
      const right = byX[j]!;
      if (right.origX <= left.origX + RUN_ALIGN_TOL) continue;
      const yOverlap = left.y < right.y + right.height && right.y < left.y + left.height;
      if (!yOverlap) continue;
      const neededX = left.x + left.width + RUN_MIN_X_GAP;
      if (neededX > right.x) {
        const dx = neededX - right.x;
        const threshold = right.origX - RUN_ALIGN_TOL;
        for (const item of items) {
          if (item.origX >= threshold) item.x += dx;
        }
      }
    }
  }
}

function shiftDownOfTallerOverlays(items: OverlayLayoutBox[]): void {
  const byY = [...items].sort((a, b) => a.origY - b.origY || a.origX - b.origX);
  for (let i = 0; i < byY.length; i++) {
    const upper = byY[i]!;
    if (upper.heightDelta <= 0) continue;
    for (let j = i + 1; j < byY.length; j++) {
      const lower = byY[j]!;
      if (lower.origY <= upper.origY + RUN_ALIGN_TOL) continue;
      const xOverlap = upper.x < lower.x + lower.width && lower.x < upper.x + upper.width;
      if (!xOverlap) continue;
      const neededY = upper.y + upper.height + RUN_MIN_Y_GAP;
      if (neededY > lower.y) {
        const dy = neededY - lower.y;
        const threshold = lower.origY - RUN_ALIGN_TOL;
        for (const item of items) {
          if (item.origY >= threshold) item.y += dy;
        }
      }
    }
  }
}

export function resolveOverlayLayout(
  nodes: readonly DraftNode[],
  edges: readonly Edge[],
  overlay?: Map<string, Overlay>,
): DraftNode[] {
  if (!overlay || nodes.length < 2) return nodes as DraftNode[];
  const items: OverlayLayoutBox[] = nodes.map((n) => {
    const hasRunPorts = Boolean(overlay.get(n.node_id)?.ports);
    const width = nodeWidth(n, hasRunPorts);
    const height = nodeHeight(n, edges, hasRunPorts);
    const widthDelta = width - nodeWidth(n, false);
    const heightDelta = height - nodeHeight(n, edges, false);
    return { node: n, origX: n.x, origY: n.y, x: n.x, y: n.y, width, height, widthDelta, heightDelta };
  });
  if (!items.some((it) => it.widthDelta > 0 || it.heightDelta > 0)) return nodes as DraftNode[];

  shiftRightOfWidenedOverlays(items);
  shiftDownOfTallerOverlays(items);

  let changed = false;
  const out = items.map((it) => {
    if (it.x === it.node.x && it.y === it.node.y) return it.node;
    changed = true;
    return { ...it.node, x: it.x, y: it.y };
  });
  return changed ? out : (nodes as DraftNode[]);
}

/** 运行模式下单个输出端口的统计叠加数据。 */
export type PortStatOverlay = {
  portId: string;
  total: number;
  skippedTotal: number;
  status: ResultStatus;
  /** 占本节点有效输入数的百分比（0-100）；空输入或节点未完成时为空，永不展示 NaN%。 */
  ratioPercent?: number;
  connected: boolean;
  /** 是否存在异常成员或属于不可计算异常出口。 */
  abnormal?: boolean;
};

/** 成员实际路径追溯高亮集合。 */
export type PathHighlight = {
  nodeIds: Set<string>;
  portKeys: Set<string>;
  edgeIds: Set<string>;
};

/** 预览态触发入口节点的顶栏状态胶囊数据。 */
export type TriggerNodeOverlay = {
  statusLabel: string;
  tone: Tone;
  pulse?: boolean;
  title?: string;
};

/** 在节点右上角标记参与状态；quiet 为静默微字（如未参与本轮），避免满屏贴纸噪声。 */
export type Overlay = {
  label?: string;
  tone: Tone;
  count?: string;
  title?: string;
  /** 静默次级态：节点降透且标签退为轻文字，不叠重描边徽标。 */
  quiet?: boolean;
  /** 运行模式下进入本节点的有效成员总数。 */
  inputTotal?: number;
  /** 运行模式下节点是否已产出确定结果（succeeded / partial）。 */
  known?: boolean;
  /** 运行模式下节点是否带有不可计算异常或节点失败。 */
  abnormal?: boolean;
  /** 运行模式下各输出端口统计（按 port_id 索引）。 */
  ports?: Record<string, PortStatOverlay>;
  /** 预览模式下触发入口节点的实时状态与提交许可。 */
  trigger?: TriggerNodeOverlay;
};

export type CanvasContextMenuEvent =
  | { kind: "node"; nodeId: string; clientX: number; clientY: number; worldX: number; worldY: number }
  | { kind: "edge"; edgeId: string; clientX: number; clientY: number; worldX: number; worldY: number }
  | { kind: "canvas"; clientX: number; clientY: number; worldX: number; worldY: number };

export interface CanvasHandle {
  getViewportCenter(): { x: number; y: number };
  getPointerWorldPos(): { x: number; y: number } | null;
  screenToWorld(clientX: number, clientY: number): { x: number; y: number };
  fit(): void;
  focusNode(nodeId: string): void;
  zoomIn(): void;
  zoomOut(): void;
  resetZoom(): void;
}

interface Camera {
  x: number;
  y: number;
  zoom: number;
}

/** 按 8px 网格对齐；无限画布支持任意正负图坐标。 */
const snap = (v: number) => Math.round(v / GRID) * GRID;
const clampZoom = (z: number) =>
  Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.round(z * 100) / 100));

function isSpaceKeyEvent(event: KeyboardEvent): boolean {
  return event.code === "Space";
}

function isCanvasPanGesture(button: number, spacePanHeld: boolean): boolean {
  return button === 1 || (button === 0 && spacePanHeld);
}

function nodeDefersPointerToCanvasPan(button: number, spacePanHeld: boolean): boolean {
  return spacePanHeld || button === 1;
}

function worldLayerStyle(camera: Camera) {
  return {
    transform: `translate3d(${camera.x}px, ${camera.y}px, 0) scale(${camera.zoom})`,
    transformOrigin: "0 0",
  } as const;
}

function gridPatternForCamera(camera: Camera) {
  const coarsen = camera.zoom < GRID_ZOOM_THRESHOLD;
  const step = (coarsen ? GRID_COARSE_SPACING : GRID_FINE_SPACING) * camera.zoom;
  return {
    step,
    offsetX: ((camera.x % step) + step) % step,
    offsetY: ((camera.y % step) + step) % step,
    dotRadius: coarsen ? GRID_COARSE_DOT_RADIUS : GRID_FINE_DOT_RADIUS,
  };
}

function isPointerInAutoPanEdge(lx: number, ly: number, width: number, height: number): boolean {
  return (
    lx < AUTOPAN_EDGE ||
    lx > width - AUTOPAN_EDGE ||
    ly < AUTOPAN_EDGE ||
    ly > height - AUTOPAN_EDGE
  );
}

function autoPanVelocity(lx: number, ly: number, width: number, height: number) {
  let vx = 0;
  let vy = 0;
  if (lx < AUTOPAN_EDGE) vx = ((AUTOPAN_EDGE - lx) / AUTOPAN_EDGE) * AUTOPAN_MAX_SPEED;
  else if (lx > width - AUTOPAN_EDGE) vx = -((lx - (width - AUTOPAN_EDGE)) / AUTOPAN_EDGE) * AUTOPAN_MAX_SPEED;
  if (ly < AUTOPAN_EDGE) vy = ((AUTOPAN_EDGE - ly) / AUTOPAN_EDGE) * AUTOPAN_MAX_SPEED;
  else if (ly > height - AUTOPAN_EDGE) vy = -((ly - (height - AUTOPAN_EDGE)) / AUTOPAN_EDGE) * AUTOPAN_MAX_SPEED;
  return { vx, vy };
}

const NEUTRAL = "bg-inset text-muted-foreground";
const ENTRY_TONE = "bg-muted text-foreground";

/** 节点类别的图标与克制语义色调：严守无色系框架，仅 A 股红买、天青蓝卖携带方向色彩。 */
const KIND_VISUAL: Record<string, { icon: LucideIcon; tone: string }> = {
  trigger: { icon: Zap, tone: ENTRY_TONE },
  source: { icon: Database, tone: ENTRY_TONE },
  watchlist: { icon: Bookmark, tone: ENTRY_TONE },
  positions: { icon: Briefcase, tone: ENTRY_TONE },
  open_orders: { icon: Clock, tone: ENTRY_TONE },
  securities: { icon: List, tone: ENTRY_TONE },
  compute: { icon: Calculator, tone: NEUTRAL },
  route: { icon: GitFork, tone: NEUTRAL },
  set: { icon: Merge, tone: NEUTRAL },
  sort: { icon: ListOrdered, tone: NEUTRAL },
  take: { icon: Scissors, tone: NEUTRAL },
  watchlist_write: { icon: BookmarkPlus, tone: NEUTRAL },
  buy: { icon: CirclePlus, tone: "bg-buy/10 text-buy-fg" },
  sell: { icon: CircleMinus, tone: "bg-sell/10 text-sell-fg" },
  rebalance: { icon: CircleEqual, tone: "bg-primary/10 text-primary" },
  trade: { icon: ArrowLeftRight, tone: NEUTRAL },
  cancel: { icon: CircleX, tone: "bg-sell/10 text-sell-fg" },
  unit_risk: { icon: ShieldAlert, tone: "bg-warn/15 text-warn-fg" },
};

/** 节点类别图标块，画布、节点面板与结果表共用同一套视觉。 */
export function KindIcon({
  kind,
  action,
  className,
  iconClassName,
}: {
  kind: string;
  action?: string | null;
  className?: string;
  iconClassName?: string;
}) {
  const key = kind === "trade" && action ? action : kind;
  const visual = KIND_VISUAL[key] ?? { icon: GitFork, tone: NEUTRAL };
  const Icon = visual.icon;
  return (
    <span aria-hidden className={cn("grid size-7 flex-none place-items-center rounded-md", visual.tone, className)}>
      <Icon className={cn("size-3.5", iconClassName)} strokeWidth={2} />
    </span>
  );
}

/** 连线贝塞尔曲线；前向短间距按比例收缩控制点避免倒折回钩，目标在左侧时按纵向距离平滑回绕。 */
function curve(x1: number, y1: number, x2: number, y2: number) {
  const dx = x2 - x1;
  const dy = Math.abs(y2 - y1);
  const d =
    dx >= 16
      ? Math.min(Math.max(dx * 0.48, Math.min(dy * 0.3, dx * 0.6)), Math.max(dx * 0.6, 120))
      : Math.min(120, Math.max(44, dy * 0.45));
  return `M${x1},${y1} C${x1 + d},${y1} ${x2 - d},${y2} ${x2},${y2}`;
}

function isUnconfiguredSummary(text: string): boolean {
  return !text || text.startsWith("未选") || text === "未命名入口";
}

function isEditableTarget(el: EventTarget | null): boolean {
  const t = el as HTMLElement | null;
  return Boolean(t && (["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName) || t.isContentEditable));
}

interface NodeDragState {
  anchorId: string;
  portId?: string;
  shiftKey: boolean;
  startWorldX: number;
  startWorldY: number;
  cx: number;
  cy: number;
  dx: number;
  dy: number;
  origins: Map<string, { x: number; y: number }>;
  moved: boolean;
}

function applyDragPreview(nodes: readonly DraftNode[], drag: NodeDragState | undefined): DraftNode[] {
  if (!drag?.moved) return nodes as DraftNode[];
  return nodes.map((n) => {
    const orig = drag.origins.get(n.node_id);
    return orig ? { ...n, x: orig.x + drag.dx, y: orig.y + drag.dy } : n;
  });
}

export interface CanvasProps {
  graph: Graph;
  kindName: (kind: string) => string;
  summary: (nodeId: string) => string;
  selection: Selection;
  /** 草稿校验定位到的节点与连线。 */
  flagged?: Set<string>;
  /** 草稿可达性或指定轮次的结果标记。 */
  overlay?: Map<string, Overlay>;
  /** 选中成员时的实际流转路径高亮。 */
  highlight?: PathHighlight;
  /** 限制只读态哪些节点展示可点击手势与点击触发；未提供时所有节点均可点击。 */
  isNodeSelectable?: (node: DraftNode) => boolean;
  onSelect?: (s: Selection) => void;
  onMove?: (id: string, x: number, y: number) => void;
  /** 多选节点整体移动回调；未提供时逐个回退到 onMove。 */
  onMoveNodes?: (moves: Array<{ id: string; x: number; y: number }>) => void;
  onConnect?: (
    sourceNodeId: string,
    sourcePortId: string,
    targetNodeId: string,
    targetPortId: string,
  ) => void;
  /** 点击连线中点快捷删除按钮时回调。 */
  onDeleteEdge?: (edgeId: string) => void;
  /** 点击连线中点「+」按钮，在线上插入中间节点。 */
  onInsertOnEdge?: (edgeId: string, screenPos: { x: number; y: number }) => void;
  /** 从端口拖线到空白处松手，用于就地弹出兼容节点选择器。 */
  onDropLink?: (
    sourceId: string,
    worldPos: { x: number; y: number },
    screenPos: { x: number; y: number },
    sourcePortId?: string,
  ) => void;
  /** 点击节点右侧「+」按钮，快捷追加下游节点。 */
  onQuickAddFrom?: (
    sourceId: string,
    screenPos: { x: number; y: number },
    sourcePortId?: string,
  ) => void;
  /** 空白处双击，在指针处就地弹出快捷添加浮层。 */
  onQuickAddAt?: (worldPos: { x: number; y: number }, screenPos: { x: number; y: number }) => void;
  /** 从左侧节点面板拖入画布并松手。 */
  onDropNodeKind?: (kind: NodeKind, worldPos: { x: number; y: number }) => void;
  /** 右键节点或画布空白处。 */
  onContextMenu?: (event: CanvasContextMenuEvent) => void;
  /** 公式定义目录，用于在画布条件分流卡片中实时展示每路条件摘要。 */
  formulas?: readonly Definition[];
  /** 在画布条件分流卡片上快捷新增一条规则。 */
  onAddRouteRule?: (nodeId: string) => void;
  /** 在画布条件分流卡片上拖动调整规则优先级顺序。 */
  onReorderRouteRules?: (nodeId: string, fromIndex: number, toIndex: number) => void;
  /** 在画布条件分流卡片上双击自定义重命名规则。 */
  onRenameRouteRule?: (nodeId: string, portId: string, name: string) => void;
}

export const Canvas = forwardRef<CanvasHandle, CanvasProps>(function Canvas(
  {
    graph,
    kindName,
    summary,
    selection,
    flagged,
    overlay,
    highlight,
    isNodeSelectable,
    onSelect,
    onMove,
    onMoveNodes,
    onConnect,
    onDeleteEdge,
    onInsertOnEdge,
    onDropLink,
    onQuickAddFrom,
    onQuickAddAt,
    onDropNodeKind,
    onContextMenu,
    formulas,
    onAddRouteRule,
    onReorderRouteRules,
    onRenameRouteRule,
  },
  ref,
) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const [camera, setCamera] = useState<Camera>({ x: MARGIN, y: MARGIN, zoom: 1 });
  const cameraRef = useRef(camera);
  cameraRef.current = camera;

  const [view, setView] = useState({ w: 0, h: 0 });
  const [spacePanHeld, setSpacePanHeld] = useState(false);
  const [showMinimap, setShowMinimap] = useState(false);
  const [dropActive, setDropActive] = useState(false);
  const [hoveredEdgeId, setHoveredEdgeId] = useState<string | null>(null);
  const [hoveredDeleteEdgeId, setHoveredDeleteEdgeId] = useState<string | null>(null);

  const [drag, setDrag] = useState<NodeDragState>();
  const [editingRule, setEditingRule] = useState<{
    nodeId: string;
    portId: string;
    draft: string;
  } | null>(null);
  const draggingRuleRef = useRef<{ nodeId: string; fromIndex: number } | null>(null);
  const [dropRuleTarget, setDropRuleTarget] = useState<{
    nodeId: string;
    index: number;
  } | null>(null);
  const [press, setPress] = useState<{
    target: Exclude<Selection, undefined>;
    shiftKey: boolean;
    cx: number;
    cy: number;
    moved: boolean;
  }>();
  const [link, setLink] = useState<{
    from: string;
    fromPort: string;
    fromDir: "in" | "out";
    x: number;
    y: number;
    cx: number;
    cy: number;
    moved: boolean;
  }>();
  const [pan, setPan] = useState<{
    cx: number;
    cy: number;
    camX: number;
    camY: number;
    clearOnClick: boolean;
    moved: boolean;
  }>();
  const [marquee, setMarquee] = useState<{
    x1: number;
    y1: number;
    x2: number;
    y2: number;
    additive: boolean;
    moved: boolean;
  }>();

  const pointerPosRef = useRef<{ clientX: number; clientY: number } | null>(null);
  const hoverPointerRef = useRef<{ clientX: number; clientY: number } | null>(null);
  const manualZoom = useRef(false);
  const lastSize = useRef({ w: 0, h: 0 });
  const graphRef = useRef(graph);
  graphRef.current = graph;

  const readOnly = !onMove && !onMoveNodes && !onConnect && !onDeleteEdge;
  const canMove = Boolean(onMove || onMoveNodes);

  const layoutNodes = useMemo(
    () => (canMove ? graph.nodes : resolveOverlayLayout(graph.nodes, graph.edges, overlay)),
    [canMove, graph.edges, graph.nodes, overlay],
  );
  const layoutNodesRef = useRef(layoutNodes);
  layoutNodesRef.current = layoutNodes;
  const overlayRef = useRef(overlay);
  overlayRef.current = overlay;
  const expandedOverlayCount = useMemo(() => {
    if (!overlay || canMove) return 0;
    let count = 0;
    for (const n of graph.nodes) {
      if (overlay.get(n.node_id)?.ports) count += 1;
    }
    return count;
  }, [canMove, graph.nodes, overlay]);

  const clientToWorld = useCallback((clientX: number, clientY: number, cam = cameraRef.current) => {
    const el = viewportRef.current;
    if (!el) return { x: 0, y: 0 };
    const r = el.getBoundingClientRect();
    return {
      x: (clientX - r.left - cam.x) / cam.zoom,
      y: (clientY - r.top - cam.y) / cam.zoom,
    };
  }, []);

  const zoomAt = useCallback((nextZoom: number, vx?: number, vy?: number) => {
    const el = viewportRef.current;
    const cam = cameraRef.current;
    const z = clampZoom(nextZoom);
    if (!el || z === cam.zoom) return;
    manualZoom.current = true;
    const px = vx ?? el.clientWidth / 2;
    const py = vy ?? el.clientHeight / 2;
    const wx = (px - cam.x) / cam.zoom;
    const wy = (py - cam.y) / cam.zoom;
    const next: Camera = {
      x: px - wx * z,
      y: py - wy * z,
      zoom: z,
    };
    cameraRef.current = next;
    setCamera(next);
  }, []);

  const fit = useCallback(() => {
    const el = viewportRef.current;
    if (!el || !el.clientWidth || !el.clientHeight) return;
    const vw = el.clientWidth;
    const vh = el.clientHeight;
    lastSize.current = { w: vw, h: vh };
    setView({ w: vw, h: vh });
    const list = layoutNodesRef.current;
    if (!list.length) {
      const reset: Camera = { x: vw / 2 - 240, y: vh / 2 - 80, zoom: 1 };
      cameraRef.current = reset;
      setCamera(reset);
      return;
    }
    const ov = overlayRef.current;
    const xs = list.map((n) => n.x);
    const ys = list.map((n) => n.y);
    const minX = Math.min(...xs);
    const minY = Math.min(...ys);
    const boxW = Math.max(...list.map((n) => n.x + nodeWidth(n, Boolean(ov?.get(n.node_id)?.ports)))) - minX;
    const boxH =
      Math.max(...list.map((n) => n.y + nodeHeight(n, graphRef.current.edges, Boolean(ov?.get(n.node_id)?.ports)))) -
      minY;
    const availH = Math.max(120, vh - TOP_QUICK_ADD_CLEARANCE - BOTTOM_CANVAS_CONTROLS_CLEARANCE);
    const ratio = Math.min(vw / (boxW + 2 * MARGIN), availH / (boxH + 2 * MARGIN));
    const z = Math.min(1, Math.max(MIN_ZOOM, Math.floor(ratio * 100) / 100));
    const x = Math.round((vw - boxW * z) / 2 - minX * z);
    const y = Math.round(TOP_QUICK_ADD_CLEARANCE + (availH - boxH * z) / 2 - minY * z);
    const next: Camera = { x, y, zoom: z };
    cameraRef.current = next;
    setCamera(next);
  }, []);

  const focusNode = useCallback((nodeId: string) => {
    const el = viewportRef.current;
    const target = layoutNodesRef.current.find((n) => n.node_id === nodeId);
    if (!el || !target) return;
    const vw = el.clientWidth || view.w;
    const vh = el.clientHeight || view.h;
    if (!vw || !vh) return;
    const hasRunPorts = Boolean(overlayRef.current?.get(target.node_id)?.ports);
    const z = Math.max(cameraRef.current.zoom, 0.85);
    const next: Camera = {
      x: Math.round(vw / 2 - (target.x + nodeWidth(target, hasRunPorts) / 2) * z),
      y: Math.round(vh / 2 - (target.y + nodeHeight(target, graphRef.current.edges, hasRunPorts) / 2) * z),
      zoom: z,
    };
    manualZoom.current = true;
    cameraRef.current = next;
    setCamera(next);
  }, [view.h, view.w]);

  useImperativeHandle(
    ref,
    () => ({
      getViewportCenter() {
        const el = viewportRef.current;
        const cam = cameraRef.current;
        const vw = el?.clientWidth || view.w || 800;
        const vh = el?.clientHeight || view.h || 600;
        return {
          x: (vw / 2 - cam.x) / cam.zoom - NODE_W / 2,
          y: (vh / 2 - cam.y) / cam.zoom - NODE_H / 2,
        };
      },
      getPointerWorldPos() {
        const ptr = hoverPointerRef.current;
        if (!ptr) return null;
        return clientToWorld(ptr.clientX, ptr.clientY);
      },
      screenToWorld(clientX: number, clientY: number) {
        return clientToWorld(clientX, clientY);
      },
      fit() {
        manualZoom.current = false;
        fit();
      },
      focusNode,
      zoomIn() {
        zoomAt(cameraRef.current.zoom * 1.2);
      },
      zoomOut() {
        zoomAt(cameraRef.current.zoom / 1.2);
      },
      resetZoom() {
        zoomAt(1);
      },
    }),
    [clientToWorld, fit, focusNode, view.h, view.w, zoomAt],
  );

  const refitUnlessUserZoomed = useCallback(() => {
    if (!manualZoom.current) fit();
  }, [fit]);

  useEffect(() => {
    refitUnlessUserZoomed();
  }, [expandedOverlayCount, refitUnlessUserZoomed]);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      const w = el.clientWidth;
      const h = el.clientHeight;
      if (!w || !h || (w === lastSize.current.w && h === lastSize.current.h)) return;
      lastSize.current = { w, h };
      const shouldAutoFitReadOnlyView = readOnly && !manualZoom.current;
      if (shouldAutoFitReadOnlyView) fit();
      else setView({ w, h });
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [fit, readOnly]);

  // 滚轮直接以鼠标为中心缩放（兼容触控板捏合与普通滚轮）；非被动监听以阻止页面滚动/整页缩放。
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      const factor = e.deltaY < 0 ? 1.1 : 1 / 1.1;
      zoomAt(cameraRef.current.zoom * factor, e.clientX - r.left, e.clientY - r.top);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoomAt]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (isSpaceKeyEvent(e) && !e.repeat && !isEditableTarget(e.target)) {
        e.preventDefault();
        setSpacePanHeld(true);
      }
    };
    const onKeyUp = (e: KeyboardEvent) => {
      if (isSpaceKeyEvent(e)) setSpacePanHeld(false);
    };
    const onBlur = () => setSpacePanHeld(false);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
    };
  }, []);

  const autoPanFrameRef = useRef<number>(0);
  const autoPanGestureActiveRef = useRef(false);
  autoPanGestureActiveRef.current = Boolean((drag && drag.moved) || link || (marquee && marquee.moved));

  const stopAutoPan = useCallback(() => {
    if (autoPanFrameRef.current) {
      cancelAnimationFrame(autoPanFrameRef.current);
      autoPanFrameRef.current = 0;
    }
  }, []);

  const scheduleAutoPan = useCallback(() => {
    if (autoPanFrameRef.current || !autoPanGestureActiveRef.current) return;
    const el = viewportRef.current;
    const ptr = pointerPosRef.current;
    if (!el || !ptr) return;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const lx = ptr.clientX - r.left;
    const ly = ptr.clientY - r.top;
    if (!isPointerInAutoPanEdge(lx, ly, r.width, r.height)) return;

    const tick = () => {
      autoPanFrameRef.current = 0;
      if (!autoPanGestureActiveRef.current) return;
      const box = viewportRef.current;
      const p = pointerPosRef.current;
      if (!box || !p) return;
      const rect = box.getBoundingClientRect();
      const px = p.clientX - rect.left;
      const py = p.clientY - rect.top;
      const { vx, vy } = autoPanVelocity(px, py, rect.width, rect.height);
      if (vx === 0 && vy === 0) return;

      const prev = cameraRef.current;
      const next: Camera = { x: prev.x + vx, y: prev.y + vy, zoom: prev.zoom };
      cameraRef.current = next;
      setCamera(next);
      const world = clientToWorld(p.clientX, p.clientY, next);
      setDrag((d) =>
        d && d.moved
          ? { ...d, dx: snap(world.x - d.startWorldX), dy: snap(world.y - d.startWorldY) }
          : d,
      );
      setLink((l) => (l ? { ...l, x: world.x, y: world.y } : l));
      setMarquee((m) => (m ? { ...m, x2: world.x, y2: world.y } : m));
      autoPanFrameRef.current = requestAnimationFrame(tick);
    };
    autoPanFrameRef.current = requestAnimationFrame(tick);
  }, [clientToWorld]);

  useEffect(() => stopAutoPan, [stopAutoPan]);

  const nodes = applyDragPreview(layoutNodes, drag);
  const byId = new Map(nodes.map((n) => [n.node_id, n]));

  const commitDraggedNodes = (d: NonNullable<typeof drag>) => {
    const moves: Array<{ id: string; x: number; y: number }> = [];
    for (const [id, orig] of d.origins) {
      const nx = orig.x + d.dx;
      const ny = orig.y + d.dy;
      if (nx !== orig.x || ny !== orig.y) moves.push({ id, x: nx, y: ny });
    }
    if (!moves.length) return;
    if (onMoveNodes) {
      onMoveNodes(moves);
    } else if (onMove) {
      for (const m of moves) onMove(m.id, m.x, m.y);
    }
  };

  const toggleNodeSelect = (nodeId: string, additive: boolean) => {
    if (!onSelect) return;
    if (!additive || !canMove) {
      onSelect({ node: nodeId });
      return;
    }
    const current = new Set(selectedNodeIds(selection));
    if (current.has(nodeId)) current.delete(nodeId);
    else current.add(nodeId);
    onSelect(normalizeNodeSelection(current));
  };

  const finishPointer = (e?: PointerEvent) => {
    if (pan && !pan.moved && pan.clearOnClick) {
      onSelect?.(undefined);
    }
    if (marquee) {
      if (marquee.moved && onSelect) {
        const minX = Math.min(marquee.x1, marquee.x2);
        const maxX = Math.max(marquee.x1, marquee.x2);
        const minY = Math.min(marquee.y1, marquee.y2);
        const maxY = Math.max(marquee.y1, marquee.y2);
        const hit = graph.nodes
          .filter(
            (n) =>
              n.x + nodeWidth(n) >= minX &&
              n.x <= maxX &&
              n.y + nodeHeight(n, graph.edges) >= minY &&
              n.y <= maxY,
          )
          .map((n) => n.node_id);
        if (marquee.additive) {
          onSelect(normalizeNodeSelection([...selectedNodeIds(selection), ...hit]));
        } else {
          onSelect(normalizeNodeSelection(hit));
        }
      } else if (!marquee.moved && !marquee.additive) {
        onSelect?.(undefined);
      }
    }
    if (drag) {
      if (drag.moved) commitDraggedNodes(drag);
      else if (drag.portId && !drag.shiftKey) onSelect?.({ node: drag.anchorId, portId: drag.portId });
      else toggleNodeSelect(drag.anchorId, drag.shiftKey);
    }
    if (press && !press.moved) {
      if ("node" in press.target) {
        if (press.target.portId && !press.shiftKey) onSelect?.(press.target);
        else toggleNodeSelect(press.target.node, press.shiftKey);
      } else {
        onSelect?.(press.target);
      }
    }
    if (link && link.moved && link.fromDir === "out" && onDropLink && e) {
      const world = clientToWorld(e.clientX, e.clientY);
      onDropLink(link.from, world, { x: e.clientX, y: e.clientY }, link.fromPort);
    }
    setDrag(undefined);
    setPress(undefined);
    setLink(undefined);
    setPan(undefined);
    setMarquee(undefined);
    pointerPosRef.current = null;
    stopAutoPan();
  };

  const cancelPointer = () => {
    if (drag && drag.moved) commitDraggedNodes(drag);
    setDrag(undefined);
    setPress(undefined);
    setLink(undefined);
    setPan(undefined);
    setMarquee(undefined);
    pointerPosRef.current = null;
    stopAutoPan();
  };

  const { step: gridStep, offsetX: gridOffsetX, offsetY: gridOffsetY, dotRadius } = gridPatternForCamera(camera);

  const beginCanvasPan = (event: PointerEvent, clearOnClick: boolean) => {
    setPan({
      cx: event.clientX,
      cy: event.clientY,
      camX: cameraRef.current.x,
      camY: cameraRef.current.y,
      clearOnClick,
      moved: false,
    });
  };

  const beginAdditiveMarqueeSelection = (event: PointerEvent) => {
    const p = clientToWorld(event.clientX, event.clientY);
    setMarquee({ x1: p.x, y1: p.y, x2: p.x, y2: p.y, additive: true, moved: false });
  };

  const handleDragOver = (e: DragEvent) => {
    if (!onDropNodeKind) return;
    if (!e.dataTransfer.types.includes(NODE_DRAG_MIME)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    if (!dropActive) setDropActive(true);
  };

  const handleDrop = (e: DragEvent) => {
    setDropActive(false);
    if (!onDropNodeKind) return;
    const raw = e.dataTransfer.getData(NODE_DRAG_MIME);
    if (!raw) return;
    const kind = raw as NodeKind;
    if (!kind) return;
    e.preventDefault();
    const world = clientToWorld(e.clientX, e.clientY);
    onDropNodeKind(kind, { x: snap(world.x - NODE_W / 2), y: snap(world.y - NODE_H / 2) });
  };

  const handleBlankDoubleClick = (e: ReactMouseEvent) => {
    if (!onQuickAddAt) return;
    if ((e.target as HTMLElement).closest("[data-canvas-node],[data-canvas-ui],[data-edge-id],[data-edge-delete]")) {
      return;
    }
    const world = clientToWorld(e.clientX, e.clientY);
    onQuickAddAt(world, { x: e.clientX, y: e.clientY });
  };

  const handleBlankContextMenu = (e: ReactMouseEvent) => {
    if (!onContextMenu) return;
    if ((e.target as HTMLElement).closest("[data-canvas-node],[data-canvas-ui],[data-edge-id],[data-edge-delete]")) {
      return;
    }
    e.preventDefault();
    const world = clientToWorld(e.clientX, e.clientY);
    onContextMenu({
      kind: "canvas",
      clientX: e.clientX,
      clientY: e.clientY,
      worldX: world.x,
      worldY: world.y,
    });
  };

  const selectedCount = selectedNodeIds(selection).length;
  const showEdgeActions = Boolean(onDeleteEdge && !link && !drag && !pan && !marquee);
  const edgeBtnScale = camera.zoom < 0.85 ? Math.min(1 / camera.zoom, 1.6) : 1;
  const renderedEdges = graph.edges.flatMap((e) => {
    const a = byId.get(e.source_node_id);
    const b = byId.get(e.target_node_id);
    if (!a || !b) return [];
    const on = Boolean(selection && "edge" in selection && selection.edge === e.edge_id);
    const hovered = Boolean(onDeleteEdge && hoveredEdgeId === e.edge_id);
    const deleteHovered = Boolean(onDeleteEdge && hoveredDeleteEdgeId === e.edge_id);
    const bothSelected =
      selectedCount > 1 &&
      isNodeSelected(selection, e.source_node_id) &&
      isNodeSelected(selection, e.target_node_id);
    const bad = Boolean(flagged?.has(e.edge_id));
    const startEdge = e.kind === "start";
    const edgePathActive = Boolean(highlight?.edgeIds.has(e.edge_id));
    const edgePathDimmed = Boolean(highlight && !edgePathActive);
    const aHasRunPorts = Boolean(overlay?.get(a.node_id)?.ports);
    const bHasRunPorts = Boolean(overlay?.get(b.node_id)?.ports);
    const p1 = portPoint(a, e.source_port_id, "out", graph.edges, aHasRunPorts);
    const p2 = portPoint(b, e.target_port_id, "in", graph.edges, bHasRunPorts);
    const d = curve(p1.x, p1.y, p2.x, p2.y);
    return [
      {
        edge: e,
        d,
        midX: (p1.x + p2.x) / 2,
        midY: (p1.y + p2.y) / 2,
        on,
        hovered,
        deleteHovered,
        bothSelected,
        bad,
        startEdge,
        edgePathActive,
        edgePathDimmed,
      },
    ];
  });

  return (
    <div
      ref={viewportRef}
      data-canvas-viewport
      style={{
        backgroundImage: `radial-gradient(var(--border) ${dotRadius}px, transparent ${dotRadius}px)`,
        backgroundSize: `${gridStep}px ${gridStep}px`,
        backgroundPosition: `${gridOffsetX}px ${gridOffsetY}px`,
      }}
      className={cn(
        "relative h-full min-h-0 w-full overflow-hidden bg-inset select-none",
        (pan?.moved || (spacePanHeld && pan)) && "cursor-grabbing",
        spacePanHeld && !pan && "cursor-grab",
        marquee && "cursor-crosshair",
        dropActive && "ring-2 ring-inset ring-primary/40",
      )}
      onDragOver={handleDragOver}
      onDragLeave={() => setDropActive(false)}
      onDrop={handleDrop}
      onDoubleClick={handleBlankDoubleClick}
      onContextMenu={handleBlankContextMenu}
      onPointerDown={(e) => {
        if ((e.target as HTMLElement).closest("[data-canvas-ui]")) return;
        pointerPosRef.current = { clientX: e.clientX, clientY: e.clientY };
        if (isCanvasPanGesture(e.button, spacePanHeld)) {
          e.preventDefault();
          beginCanvasPan(e, false);
          return;
        }
        if (e.button && e.button !== 0) return;
        if (e.shiftKey && canMove) {
          beginAdditiveMarqueeSelection(e);
          return;
        }
        beginCanvasPan(e, true);
      }}
      onPointerMove={(e) => {
        pointerPosRef.current = { clientX: e.clientX, clientY: e.clientY };
        if (Number.isFinite(e.clientX) && Number.isFinite(e.clientY)) {
          hoverPointerRef.current = { clientX: e.clientX, clientY: e.clientY };
        }
        if (pan) {
          const dx = e.clientX - pan.cx;
          const dy = e.clientY - pan.cy;
          if (!pan.moved && Math.abs(dx) + Math.abs(dy) > 3) {
            setPan({ ...pan, moved: true });
          }
          const next: Camera = {
            x: pan.camX + dx,
            y: pan.camY + dy,
            zoom: cameraRef.current.zoom,
          };
          cameraRef.current = next;
          setCamera(next);
          return;
        }
        if (marquee) {
          const p = clientToWorld(e.clientX, e.clientY);
          const moved = marquee.moved || Math.abs(p.x - marquee.x1) + Math.abs(p.y - marquee.y1) > 4;
          setMarquee({ ...marquee, x2: p.x, y2: p.y, moved });
          if (moved) scheduleAutoPan();
          return;
        }
        if (drag) {
          if (!drag.moved && Math.abs(e.clientX - drag.cx) + Math.abs(e.clientY - drag.cy) <= 3) {
            return;
          }
          const p = clientToWorld(e.clientX, e.clientY);
          const dx = snap(p.x - drag.startWorldX);
          const dy = snap(p.y - drag.startWorldY);
          if (!drag.moved || dx !== drag.dx || dy !== drag.dy) {
            setDrag({ ...drag, dx, dy, moved: true });
          }
          scheduleAutoPan();
          return;
        }
        if (press) {
          if (!press.moved && Math.abs(e.clientX - press.cx) + Math.abs(e.clientY - press.cy) > 4) {
            setPress({ ...press, moved: true });
          }
          return;
        }
        if (link) {
          const p = clientToWorld(e.clientX, e.clientY);
          const moved = link.moved || Math.abs(e.clientX - link.cx) + Math.abs(e.clientY - link.cy) > 8;
          setLink({ ...link, x: p.x, y: p.y, moved });
          if (moved) scheduleAutoPan();
        }
      }}
      onPointerUp={(e) => finishPointer(e)}
      onPointerLeave={() => {
        hoverPointerRef.current = null;
        setHoveredEdgeId(null);
        setHoveredDeleteEdgeId(null);
        cancelPointer();
      }}
      onPointerCancel={cancelPointer}
    >
      <div
        style={worldLayerStyle(camera)}
        className="pointer-events-none absolute top-0 left-0 h-0 w-0"
      >
        <svg
          width="1"
          height="1"
          className="pointer-events-none absolute top-0 left-0 overflow-visible"
        >
          <defs>
            <marker id="edge-arrow-data" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5.5" markerHeight="5.5" orient="auto">
              <path d="M1.5,1.8 L7,4 L1.5,6.2 L2.8,4 z" className="fill-muted-foreground/65" />
            </marker>
            <marker id="edge-arrow-start" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5.5" markerHeight="5.5" orient="auto">
              <path d="M1.5,1.8 L7,4 L1.5,6.2 L2.8,4 z" className="fill-faint/75" />
            </marker>
            <marker id="edge-arrow-active" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5.5" markerHeight="5.5" orient="auto">
              <path d="M1.5,1.8 L7,4 L1.5,6.2 L2.8,4 z" className="fill-primary" />
            </marker>
            <marker id="edge-arrow-bad" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="5.5" markerHeight="5.5" orient="auto">
              <path d="M1.5,1.8 L7,4 L1.5,6.2 L2.8,4 z" className="fill-destructive" />
            </marker>
          </defs>
          {renderedEdges.map(
            ({
              edge: e,
              d,
              on,
              hovered,
              deleteHovered,
              bothSelected,
              bad,
              startEdge,
              edgePathActive,
              edgePathDimmed,
            }) => {
              const marker =
                bad || deleteHovered
                  ? "url(#edge-arrow-bad)"
                  : on || bothSelected || edgePathActive || hovered
                    ? "url(#edge-arrow-active)"
                    : startEdge
                      ? "url(#edge-arrow-start)"
                      : "url(#edge-arrow-data)";
              return (
                <g
                  key={e.edge_id}
                  data-edge-id={e.edge_id}
                  data-source-node={e.source_node_id}
                  data-source-port={e.source_port_id}
                  data-target-node={e.target_node_id}
                  data-target-port={e.target_port_id}
                  data-edge-path-active={edgePathActive ? "true" : undefined}
                  data-edge-path-dimmed={edgePathDimmed ? "true" : undefined}
                  className={cn(
                    (onConnect || onDeleteEdge) && "pointer-events-auto cursor-pointer",
                    edgePathDimmed && "opacity-25",
                  )}
                  onMouseEnter={() => {
                    if (onDeleteEdge) setHoveredEdgeId(e.edge_id);
                  }}
                  onMouseLeave={(ev) => {
                    if (!onDeleteEdge) return;
                    const related = ev.relatedTarget as Element | null;
                    if (
                      related?.closest("[data-edge-action]")?.getAttribute("data-edge-action") === e.edge_id ||
                      related?.closest("[data-edge-delete]")?.getAttribute("data-edge-delete") === e.edge_id
                    ) {
                      return;
                    }
                    setHoveredEdgeId((cur) => (cur === e.edge_id ? null : cur));
                  }}
                  onPointerDown={(ev) => {
                    if (nodeDefersPointerToCanvasPan(ev.button, spacePanHeld)) return;
                    ev.stopPropagation();
                    if ((!ev.button || ev.button === 0) && onSelect) {
                      setPress({
                        target: { edge: e.edge_id },
                        shiftKey: ev.shiftKey,
                        cx: ev.clientX ?? 0,
                        cy: ev.clientY ?? 0,
                        moved: false,
                      });
                    }
                  }}
                  onContextMenu={(ev) => {
                    if (!onContextMenu) return;
                    ev.preventDefault();
                    ev.stopPropagation();
                    onSelect?.({ edge: e.edge_id });
                    const world = clientToWorld(ev.clientX, ev.clientY);
                    onContextMenu({
                      kind: "edge",
                      edgeId: e.edge_id,
                      clientX: ev.clientX,
                      clientY: ev.clientY,
                      worldX: world.x,
                      worldY: world.y,
                    });
                  }}
                >
                  <path d={d} stroke="transparent" strokeWidth={16} fill="none" />
                  <path
                    d={d}
                    fill="none"
                    strokeLinecap="round"
                    strokeWidth={edgePathActive ? 2.5 : on || bothSelected ? 2 : hovered ? 2 : 1.5}
                    strokeDasharray={startEdge ? "4.5 3.5" : undefined}
                    markerEnd={marker}
                    className={cn(
                      "transition-colors",
                      bad || deleteHovered
                        ? "stroke-destructive"
                        : on || bothSelected || edgePathActive
                          ? "stroke-primary"
                          : hovered
                            ? "stroke-foreground/80"
                            : startEdge
                              ? "stroke-faint/60"
                              : "stroke-muted-foreground/48",
                    )}
                  />
                </g>
              );
            },
          )}
          {link &&
            (() => {
              const a = byId.get(link.from);
              if (!a) return null;
              const startPt = portPoint(a, link.fromPort, link.fromDir, graph.edges);
              return (
                <path
                  d={curve(startPt.x, startPt.y, link.x, link.y)}
                  fill="none"
                  strokeWidth={2}
                  strokeDasharray="4 3"
                  markerEnd="url(#edge-arrow-active)"
                  className="stroke-primary"
                />
              );
            })()}
          {marquee && marquee.moved && (
            <rect
              x={Math.min(marquee.x1, marquee.x2)}
              y={Math.min(marquee.y1, marquee.y2)}
              width={Math.abs(marquee.x2 - marquee.x1)}
              height={Math.abs(marquee.y2 - marquee.y1)}
              rx={4}
              className="fill-primary/10 stroke-primary"
              strokeWidth={1.25 / camera.zoom}
              strokeDasharray={`${4 / camera.zoom} ${3 / camera.zoom}`}
            />
          )}
        </svg>

        {nodes.map((n) => {
          const kind = n.config.kind;
          const isRoute = n.config.kind === "route";
          const res = overlay?.get(n.node_id);
          const hasRunPorts = Boolean(res?.ports);
          const triggerMeta = n.config.kind === "trigger" ? res?.trigger : undefined;
          const nodeSelectable = Boolean(onSelect && (!isNodeSelectable || isNodeSelectable(n)));
          const ins = inputPorts(n.config);
          const outs =
            isRoute && hasRunPorts
              ? outputPorts(n.config)
              : visibleOutputPorts(n.config, n.node_id, graph.edges);
          const w = nodeWidth(n, hasRunPorts);
          const h = nodeHeight(n, graph.edges, hasRunPorts);
          const on = isNodeSelected(selection, n.node_id);
          const focusedPortId =
            selection && "node" in selection && selection.node === n.node_id ? selection.portId : undefined;
          const bad = flagged?.has(n.node_id);
          const muted = res?.quiet ?? (res?.tone === "mute" && !res.count && !res.label && !res.trigger);
          const pathActive = Boolean(highlight?.nodeIds.has(n.node_id));
          const pathDimmed = Boolean(highlight && !pathActive);
          const linkTargetValid = Boolean(
            link &&
              link.fromDir === "out" &&
              ins.some((p) => canConnectPorts(graph, link.from, link.fromPort, n.node_id, p.port_id).ok),
          );
          const startNodePointer = (e: PointerEvent, portId?: string) => {
            if (nodeDefersPointerToCanvasPan(e.button, spacePanHeld)) return;
            e.stopPropagation();
            if (e.button && e.button !== 0) return;
            pointerPosRef.current = { clientX: e.clientX ?? 0, clientY: e.clientY ?? 0 };
            if (canMove) {
              const p = clientToWorld(e.clientX ?? 0, e.clientY ?? 0);
              const activeIds =
                isNodeSelected(selection, n.node_id) && !e.shiftKey
                  ? selectedNodeIds(selection)
                  : [n.node_id];
              const origins = new Map<string, { x: number; y: number }>();
              for (const id of activeIds) {
                const target = graph.nodes.find((item) => item.node_id === id);
                if (target) origins.set(id, { x: target.x, y: target.y });
              }
              if (!origins.has(n.node_id)) origins.set(n.node_id, { x: n.x, y: n.y });
              setDrag({
                anchorId: n.node_id,
                portId,
                shiftKey: e.shiftKey,
                startWorldX: p.x,
                startWorldY: p.y,
                cx: e.clientX ?? 0,
                cy: e.clientY ?? 0,
                dx: 0,
                dy: 0,
                origins,
                moved: false,
              });
            } else if (nodeSelectable) {
              setPress({
                target: portId ? { node: n.node_id, portId } : { node: n.node_id },
                shiftKey: e.shiftKey,
                cx: e.clientX ?? 0,
                cy: e.clientY ?? 0,
                moved: false,
              });
            }
          };
          const commitInlineRename = (nodeId: string, portId: string, draft: string) => {
            setEditingRule(null);
            onRenameRouteRule?.(nodeId, portId, draft);
          };
          const nodeSummaryText = isRoute ? "" : summary(n.node_id);
          const connectedIn = new Set(
            graph.edges
              .filter((e) => e.target_node_id === n.node_id)
              .map((e) => e.target_port_id),
          );
          const connectedOut = new Set(
            graph.edges
              .filter((e) => e.source_node_id === n.node_id)
              .map((e) => e.source_port_id),
          );
          const showRouteOther =
            n.config.kind === "route" &&
            (hasRunPorts || !isRouteOtherHidden(n.config, n.node_id, graph.edges));
          const showRouteInc =
            n.config.kind === "route" &&
            (hasRunPorts || !isRouteIncomputableHidden(n.config, n.node_id, graph.edges));
          return (
            <div
              key={n.node_id}
              data-canvas-node={n.node_id}
              data-trigger-card={n.config.kind === "trigger" ? "true" : undefined}
              data-path-active={pathActive ? "true" : undefined}
              data-path-dimmed={pathDimmed ? "true" : undefined}
              style={{ left: n.x, top: n.y, width: w, height: h }}
              className={cn(
                "group/node pointer-events-auto absolute flex touch-none flex-col items-stretch rounded-[12px] border border-border/90 bg-card shadow-node transition-[border-color,box-shadow,opacity] select-none",
                nodeSelectable && !spacePanHeld && "cursor-pointer hover:border-input hover:shadow-node-hover",
                canMove && !spacePanHeld && "cursor-grab active:cursor-grabbing",
                spacePanHeld && "cursor-grab",
                !n.enabled && "border-dashed opacity-55",
                muted && !pathActive && "border-border-soft opacity-50 shadow-none",
                pathDimmed && "opacity-35",
                bad && "border-destructive/75 ring-2 ring-destructive/15",
                res?.tone === "fail" && !bad && !pathActive && "border-destructive/55",
                res?.tone === "warn" && !bad && !pathActive && "border-border-soft",
                res?.tone === "live" && !on && !pathActive && "border-border-soft",
                on && !pathActive && "border-foreground/60 ring-2 ring-foreground/15",
                pathActive && "border-primary ring-2 ring-primary/25 shadow-node-hover",
                linkTargetValid && "border-primary ring-2 ring-primary/20",
              )}
              onContextMenu={(e) => {
                if (!onContextMenu) return;
                e.preventDefault();
                e.stopPropagation();
                if (!isNodeSelected(selection, n.node_id)) {
                  onSelect?.({ node: n.node_id });
                }
                const world = clientToWorld(e.clientX, e.clientY);
                onContextMenu({
                  kind: "node",
                  nodeId: n.node_id,
                  clientX: e.clientX,
                  clientY: e.clientY,
                  worldX: world.x,
                  worldY: world.y,
                });
              }}
              onPointerDown={(e) => startNodePointer(e)}
              onPointerUp={(e) => {
                if (link && link.from !== n.node_id) {
                  e.stopPropagation();
                  const sourceNode = byId.get(link.from);
                  const sourcePort = sourceNode ? findPort(sourceNode.config, link.fromPort, "out") : undefined;
                  const available = sourcePort ? compatibleInputPorts(graph, n, sourcePort) : [];
                  if (available.length > 1) {
                    onConnect?.(link.from, link.fromPort, n.node_id, "");
                    setLink(undefined);
                    return;
                  }
                  const targetPort =
                    available[0] ?? (sourcePort && defaultInputPort(graph, n, sourcePort)) ?? ins[0];
                  onConnect?.(link.from, link.fromPort, n.node_id, targetPort?.port_id ?? "");
                  setLink(undefined);
                }
              }}
            >
              {ins.map((port) => {
                const topPx = portOffsetYForNode(n, port.port_id, "in", graph.edges, hasRunPorts);
                const isConnected = connectedIn.has(port.port_id);
                const dropCheck = link
                  ? canConnectPorts(graph, link.from, link.fromPort, n.node_id, port.port_id)
                  : undefined;
                const validDrop = Boolean(dropCheck?.ok);
                const dropHint = dropCheck && !dropCheck.ok ? dropCheck.reason : port.label;
                return (
                  <span
                    key={port.port_id}
                    data-port-node={n.node_id}
                    data-port-id={port.port_id}
                    data-port-direction="in"
                    data-port-hint={dropCheck && !dropCheck.ok ? dropCheck.reason : undefined}
                    title={dropHint}
                    aria-label={`输入端口 ${port.label}`}
                    style={{ top: topPx }}
                    className={cn(
                      "absolute -left-[4px] size-2 -translate-y-1/2 rounded-full border-[1.5px] bg-card ring-2 ring-card transition-transform",
                      isConnected ? "border-muted-foreground/75" : "border-input",
                      onConnect && "cursor-crosshair before:absolute before:-inset-2 before:content-[''] hover:scale-150 hover:border-primary hover:bg-primary",
                      validDrop && "scale-125 border-primary bg-primary",
                    )}
                    onPointerDown={(e) => {
                      if (!onConnect || spacePanHeld || (e.button && e.button !== 0)) return;
                      e.stopPropagation();
                      pointerPosRef.current = { clientX: e.clientX, clientY: e.clientY };
                      const p = clientToWorld(e.clientX, e.clientY);
                      setLink({
                        from: n.node_id,
                        fromPort: port.port_id,
                        fromDir: "in",
                        x: p.x,
                        y: p.y,
                        cx: e.clientX,
                        cy: e.clientY,
                        moved: false,
                      });
                    }}
                    onPointerUp={(e) => {
                      if (!link) return;
                      e.stopPropagation();
                      onConnect?.(link.from, link.fromPort, n.node_id, port.port_id);
                      setLink(undefined);
                    }}
                  />
                );
              })}
              <div
                style={NODE_HEADER_STYLE}
                className="flex flex-none items-center gap-2 px-2.5"
              >
                <KindIcon
                  kind={kind}
                  action={n.config.kind === "trade" ? n.config.action : undefined}
                  className="size-[22px] rounded-[6px] ring-1 ring-inset ring-foreground/[0.06]"
                  iconClassName="size-3"
                />
                <span className="flex min-w-0 flex-1 items-center gap-1.5 text-[12px] leading-none font-semibold tracking-[-0.01em] text-foreground">
                  <span className="truncate">{nodeDisplayTitle(n, kindName)}</span>
                  {n.name?.trim() && n.config.kind !== "trigger" && (
                    <span className="flex-none rounded bg-inset px-1 py-0.5 text-[9.5px] leading-none font-normal text-faint">
                      {kindName(kind)}
                    </span>
                  )}
                  {(n.config.kind === "compute" || n.config.kind === "route") &&
                    n.config.flow_mode === "control" && (
                      <span
                        data-flow-mode="control"
                        className="flex-none rounded bg-muted px-1.5 py-0.5 text-[9.5px] leading-none font-medium text-foreground"
                      >
                        控制流
                      </span>
                    )}
                  {n.config.kind === "route" &&
                    n.config.rules.length >= 2 &&
                    (() => {
                      const routeCfg = n.config;
                      const modeMeta = ROUTE_MODES.find((m) => m.value === routeCfg.match_mode);
                      const isIndependent = routeCfg.match_mode === "independent";
                      const summaryText = routeSummary(routeCfg);
                      return (
                        <Tip
                          content={
                            <span className="flex flex-col gap-0.5">
                              <span className="font-medium text-popover-foreground">{summaryText}</span>
                              {modeMeta && (
                                <span className="text-muted-foreground">{modeMeta.description}</span>
                              )}
                            </span>
                          }
                        >
                          <span
                            data-route-mode={routeCfg.match_mode}
                            data-route-summary={summaryText}
                            className={cn(
                              "flex-none rounded px-1.5 py-0.5 text-[9.5px] leading-none font-medium",
                              isIndependent
                                ? "bg-muted text-foreground"
                                : "bg-inset text-muted-foreground",
                            )}
                          >
                            {isIndependent ? "独立" : "互斥"}
                          </span>
                        </Tip>
                      );
                    })()}
                  {!n.enabled && (
                    <span className="flex-none rounded bg-inset px-1 py-0.5 text-[9.5px] leading-none font-normal text-faint">
                      已停用
                    </span>
                  )}
                </span>
                {triggerMeta && (
                  <Tip content={triggerMeta.title}>
                    <span
                      data-trigger-status={triggerMeta.statusLabel}
                      className="inline-flex flex-none items-center gap-1 rounded bg-inset px-1.5 py-0.5 text-[9.5px] leading-none font-medium text-body"
                    >
                      <StatusDot tone={triggerMeta.tone} pulse={triggerMeta.pulse} />
                      <span>{triggerMeta.statusLabel}</span>
                    </span>
                  </Tip>
                )}
                {n.config.kind === "set" && n.config.operation === "difference" && (
                  <span className="flex-none rounded bg-inset px-1.5 py-0.5 text-[9.5px] leading-none font-medium text-muted-foreground">
                    差集
                  </span>
                )}
                {isRoute && res?.known && res.inputTotal !== undefined && (
                  <span className="flex-none rounded bg-inset px-1.5 py-0.5 font-mono text-[10px] leading-none font-medium text-muted-foreground tabular-nums">
                    输入 {res.inputTotal}
                  </span>
                )}
                {isRoute && res?.abnormal && (
                  <Tip content={res.title ?? "存在不可计算成员或节点异常"}>
                    <span
                      data-abnormal-badge="true"
                      className={cn(
                        "inline-flex flex-none items-center gap-0.5 rounded px-1 py-0.5 text-[10px] leading-none font-medium",
                        res.tone === "fail"
                          ? "bg-destructive/12 text-fail-fg"
                          : "bg-muted text-body",
                      )}
                    >
                      <AlertTriangle aria-hidden className="size-2.5" />
                      异常
                    </span>
                  </Tip>
                )}
                {isRoute && onAddRouteRule && (
                  <Tip content="添加分流规则">
                    <button
                      type="button"
                      aria-label="添加分流规则"
                      onPointerDown={(e) => e.stopPropagation()}
                      onClick={(e) => {
                        e.stopPropagation();
                        onAddRouteRule(n.node_id);
                      }}
                      className="grid size-5 flex-none place-items-center rounded-[6px] text-muted-foreground transition-colors hover:bg-inset hover:text-foreground"
                    >
                      <Plus className="size-3.5" />
                    </button>
                  </Tip>
                )}
              </div>
              {n.config.kind === "route" ? (
                <div className="flex flex-col gap-1 px-1.5 pb-1.5">
                  {n.config.rules.map((rule, idx) => {
                    const isRowFocused = focusedPortId === rule.port_id;
                    const isEditing =
                      editingRule?.nodeId === n.node_id && editingRule.portId === rule.port_id;
                    const isDropHere =
                      dropRuleTarget?.nodeId === n.node_id && dropRuleTarget.index === idx;
                    const liveSummary = ruleSummary(rule, formulas ?? []);
                    const isControlRoute = n.config.kind === "route" && n.config.flow_mode === "control";
                    const portStat = res?.ports?.[rule.port_id];
                    const portKnown =
                      portStat !== undefined &&
                      (portStat.status === "succeeded" || portStat.status === "partial");
                    const isSkippedPort = portStat?.status === "skipped";
                    const isZeroHit = Boolean(isSkippedPort || (portKnown && portStat.total === 0));
                    const isPortPathActive = Boolean(
                      highlight?.portKeys.has(`${n.node_id}:${rule.port_id}`),
                    );
                    return (
                      <div
                        key={rule.port_id}
                        data-route-row={rule.port_id}
                        data-rule-index={idx}
                        data-rule-summary={liveSummary}
                        data-zero-hit={isZeroHit ? "true" : undefined}
                        data-port-path-active={isPortPathActive ? "true" : undefined}
                        style={{ height: ROUTE_ROW_H }}
                        onPointerDown={(e) => startNodePointer(e, rule.port_id)}
                        onDragOver={(e) => {
                          if (draggingRuleRef.current?.nodeId !== n.node_id) return;
                          e.preventDefault();
                          e.stopPropagation();
                          if (
                            dropRuleTarget?.nodeId !== n.node_id ||
                            dropRuleTarget.index !== idx
                          ) {
                            setDropRuleTarget({ nodeId: n.node_id, index: idx });
                          }
                        }}
                        onDrop={(e) => {
                          if (draggingRuleRef.current?.nodeId !== n.node_id) return;
                          e.preventDefault();
                          e.stopPropagation();
                          const fromIndex = draggingRuleRef.current.fromIndex;
                          draggingRuleRef.current = null;
                          setDropRuleTarget(null);
                          if (fromIndex !== idx) {
                            onReorderRouteRules?.(n.node_id, fromIndex, idx);
                          }
                        }}
                        className={cn(
                          "flex items-center gap-1.5 rounded-[7px] bg-inset/75 pr-2 ring-1 ring-inset ring-border-soft/90 transition-colors",
                          onReorderRouteRules ? "pl-1.5" : "pl-2",
                          isPortPathActive && "bg-primary/[.10] ring-primary/35",
                          !isPortPathActive && isRowFocused && "bg-primary/[.06] ring-primary/25",
                          !isPortPathActive && !isRowFocused && "hover:bg-inset",
                          isZeroHit && !isPortPathActive && !isRowFocused && "opacity-55",
                          isDropHere && "ring-2 ring-primary/60",
                        )}
                      >
                        {onReorderRouteRules && (
                          <Tip content="拖动调整规则顺序">
                            <span
                              role="img"
                              draggable
                              data-rule-drag-handle={rule.port_id}
                              aria-label={`拖动调整规则「${rule.name}」顺序`}
                              onPointerDown={(e) => e.stopPropagation()}
                              onDragStart={(e) => {
                                e.stopPropagation();
                                draggingRuleRef.current = { nodeId: n.node_id, fromIndex: idx };
                                e.dataTransfer?.setData("text/plain", rule.port_id);
                              }}
                              onDragEnd={() => {
                                draggingRuleRef.current = null;
                                setDropRuleTarget(null);
                              }}
                              className="grid size-4 flex-none cursor-grab place-items-center rounded text-faint hover:bg-card/80 hover:text-foreground active:cursor-grabbing"
                            >
                              <GripVertical className="size-3" />
                            </span>
                          </Tip>
                        )}
                        <span
                          className={cn(
                            "inline-flex size-4 flex-none items-center justify-center rounded-[4px] font-mono text-[10px] font-semibold tabular-nums",
                            isPortPathActive
                              ? "bg-primary text-primary-foreground"
                              : isRowFocused
                                ? "bg-foreground/12 text-foreground"
                                : "bg-card text-muted-foreground ring-1 ring-inset ring-border-soft",
                          )}
                        >
                          {idx + 1}
                        </span>
                        {isEditing ? (
                          <input
                            type="text"
                            autoFocus
                            aria-label="重命名规则"
                            value={editingRule.draft}
                            onPointerDown={(e) => e.stopPropagation()}
                            onClick={(e) => e.stopPropagation()}
                            onChange={(e) =>
                              setEditingRule({ ...editingRule, draft: e.target.value })
                            }
                            onBlur={() =>
                              commitInlineRename(n.node_id, rule.port_id, editingRule.draft)
                            }
                            onKeyDown={(e) => {
                              e.stopPropagation();
                              if (e.key === "Enter") {
                                e.preventDefault();
                                commitInlineRename(n.node_id, rule.port_id, editingRule.draft);
                              } else if (e.key === "Escape") {
                                e.preventDefault();
                                setEditingRule(null);
                              }
                            }}
                            className="h-5 min-w-0 flex-1 rounded border border-primary bg-card px-1 text-[11.5px] font-medium text-foreground outline-none"
                          />
                        ) : (
                          <Tip
                            content={
                              <span className="flex flex-col gap-0.5">
                                <span className="font-medium text-popover-foreground">
                                  {onRenameRouteRule ? `${rule.name}（双击重命名）` : rule.name}
                                </span>
                                {liveSummary && (
                                  <span className="text-muted-foreground">{liveSummary}</span>
                                )}
                              </span>
                            }
                          >
                            <span
                              onDoubleClick={(e) => {
                                if (!onRenameRouteRule) return;
                                e.stopPropagation();
                                setEditingRule({
                                  nodeId: n.node_id,
                                  portId: rule.port_id,
                                  draft: rule.name,
                                });
                              }}
                              className="min-w-0 flex-1 truncate text-[12px] leading-none font-medium text-foreground"
                            >
                              {rule.name}
                            </span>
                          </Tip>
                        )}
                        {portStat && (
                          <span className="ml-auto flex flex-none items-center gap-1 font-mono text-[10px] tabular-nums">
                            {!portStat.connected && (
                              <span className="rounded bg-card px-1 text-[9px] text-faint">未连</span>
                            )}
                            {isControlRoute ? (
                              <span
                                className={cn(
                                  "font-sans font-medium",
                                  portKnown && portStat.total > 0 ? "text-foreground" : "text-faint",
                                )}
                              >
                                {isSkippedPort ? "未触发" : portKnown && portStat.total > 0 ? "已激活" : "—"}
                              </span>
                            ) : (
                              <>
                                <span
                                  className={cn(
                                    "font-semibold",
                                    isZeroHit ? "text-faint" : "text-foreground",
                                  )}
                                >
                                  {portKnown ? portStat.total : "—"}
                                </span>
                                <span className="text-faint">
                                  {portKnown ? formatPortRatio(portStat.ratioPercent) : "—"}
                                </span>
                              </>
                            )}
                          </span>
                        )}
                      </div>
                    );
                  })}
                  {showRouteOther &&
                    (() => {
                      const isControlRoute = n.config.kind === "route" && n.config.flow_mode === "control";
                      const portStat = res?.ports?.[ROUTE_OTHER_PORT_ID];
                      const portKnown =
                        portStat !== undefined &&
                        (portStat.status === "succeeded" || portStat.status === "partial");
                      const isSkippedPort = portStat?.status === "skipped";
                      const isZeroHit = Boolean(isSkippedPort || (portKnown && portStat.total === 0));
                      const isPortPathActive = Boolean(
                        highlight?.portKeys.has(`${n.node_id}:${ROUTE_OTHER_PORT_ID}`),
                      );
                      return (
                        <div
                          data-route-row={ROUTE_OTHER_PORT_ID}
                          data-zero-hit={isZeroHit ? "true" : undefined}
                          data-port-path-active={isPortPathActive ? "true" : undefined}
                          style={{ height: ROUTE_FOOTER_ROW_H }}
                          onPointerDown={(e) => startNodePointer(e, ROUTE_OTHER_PORT_ID)}
                          className={cn(
                            "flex flex-none items-center justify-between rounded-[6px] bg-muted/45 px-2 text-[10.5px] text-muted-foreground transition-colors",
                            isPortPathActive && "bg-primary/[.10] text-foreground ring-1 ring-inset ring-primary/30",
                            !isPortPathActive && focusedPortId === ROUTE_OTHER_PORT_ID && "bg-primary/[.06] text-foreground ring-1 ring-inset ring-primary/20",
                            isZeroHit && !isPortPathActive && focusedPortId !== ROUTE_OTHER_PORT_ID && "opacity-55",
                          )}
                        >
                          <span className="flex items-center gap-1.5 font-medium">
                            {isPortPathActive && (
                              <span aria-hidden className="size-1.5 flex-none rounded-full bg-primary" />
                            )}
                            <span>其他</span>
                            {!portStat && (
                              <span className="rounded bg-card/85 px-1 py-0.5 text-[9px] leading-none text-faint">
                                兜底
                              </span>
                            )}
                          </span>
                          {portStat ? (
                            <span className="flex items-center gap-1 font-mono text-[10px] tabular-nums">
                              {!portStat.connected && (
                                <span className="rounded bg-card/85 px-1 text-[9px] text-faint">未连</span>
                              )}
                              {isControlRoute ? (
                                <span
                                  className={cn(
                                    "font-sans font-medium",
                                    portKnown && portStat.total > 0 ? "text-foreground" : "text-faint",
                                  )}
                                >
                                  {isSkippedPort ? "未触发" : portKnown && portStat.total > 0 ? "已激活" : "—"}
                                </span>
                              ) : (
                                <>
                                  <span className={cn("font-semibold", isZeroHit ? "text-faint" : "text-foreground")}>
                                    {portKnown ? portStat.total : "—"}
                                  </span>
                                  <span className="text-faint">
                                    {portKnown ? formatPortRatio(portStat.ratioPercent) : "—"}
                                  </span>
                                </>
                              )}
                            </span>
                          ) : null}
                        </div>
                      );
                    })()}
                  {showRouteInc &&
                    (() => {
                      const isControlRoute = n.config.kind === "route" && n.config.flow_mode === "control";
                      const portStat = res?.ports?.[ROUTE_INCOMPUTABLE_PORT_ID];
                      const portKnown =
                        portStat !== undefined &&
                        (portStat.status === "succeeded" || portStat.status === "partial");
                      const isSkippedPort = portStat?.status === "skipped";
                      const isZeroHit = Boolean(isSkippedPort || (portKnown && portStat.total === 0));
                      const isPortPathActive = Boolean(
                        highlight?.portKeys.has(`${n.node_id}:${ROUTE_INCOMPUTABLE_PORT_ID}`),
                      );
                      const hasIncHits = Boolean(portKnown && portStat.total > 0);
                      return (
                        <div
                          data-route-row={ROUTE_INCOMPUTABLE_PORT_ID}
                          data-zero-hit={isZeroHit ? "true" : undefined}
                          data-port-path-active={isPortPathActive ? "true" : undefined}
                          style={{ height: ROUTE_FOOTER_ROW_H }}
                          onPointerDown={(e) => startNodePointer(e, ROUTE_INCOMPUTABLE_PORT_ID)}
                          className={cn(
                            "flex flex-none items-center justify-between rounded-[6px] px-2 text-[10.5px] transition-colors",
                            hasIncHits
                              ? "bg-muted text-body ring-1 ring-inset ring-border-soft"
                              : "bg-muted/45 text-muted-foreground",
                            isPortPathActive && "bg-primary/[.10] ring-1 ring-inset ring-primary/30",
                            !isPortPathActive && focusedPortId === ROUTE_INCOMPUTABLE_PORT_ID && "bg-primary/[.06] ring-1 ring-inset ring-primary/20",
                            isZeroHit && !isPortPathActive && focusedPortId !== ROUTE_INCOMPUTABLE_PORT_ID && "opacity-55",
                          )}
                        >
                          <span className="flex items-center gap-1.5 font-medium">
                            {isPortPathActive && (
                              <span aria-hidden className="size-1.5 flex-none rounded-full bg-primary" />
                            )}
                            <span>不可计算</span>
                            {(!portStat || hasIncHits) && (
                              <span className="rounded bg-muted px-1 py-0.5 text-[9px] leading-none text-body">
                                异常
                              </span>
                            )}
                          </span>
                          {portStat ? (
                            <span className="flex items-center gap-1 font-mono text-[10px] tabular-nums">
                              {!portStat.connected && (
                                <span className="rounded bg-card/85 px-1 text-[9px] text-faint">未连</span>
                              )}
                              {isControlRoute ? (
                                <span
                                  className={cn(
                                    "font-sans font-medium",
                                    hasIncHits ? "text-body" : "text-faint",
                                  )}
                                >
                                  {isSkippedPort ? "未触发" : hasIncHits ? "已激活" : "—"}
                                </span>
                              ) : (
                                <>
                                  <span
                                    className={cn(
                                      "font-semibold",
                                      isZeroHit ? "text-faint" : "text-body",
                                    )}
                                  >
                                    {portKnown ? portStat.total : "—"}
                                  </span>
                                  <span className="text-faint">
                                    {portKnown ? formatPortRatio(portStat.ratioPercent) : "—"}
                                  </span>
                                </>
                              )}
                            </span>
                          ) : null}
                        </div>
                      );
                    })()}
                </div>
              ) : ins.length > 1 ? (
                <div className="flex flex-col gap-1 px-1.5 pb-1.5">
                  {ins.map((port) => (
                    <div
                      key={port.port_id}
                      style={{ height: SET_PORT_ROW_H }}
                      className="flex flex-none items-center rounded-[7px] bg-inset/75 px-2.5 text-[11.5px] font-medium text-body ring-1 ring-inset ring-border-soft/90"
                    >
                      <span className="truncate">{port.label}</span>
                    </div>
                  ))}
                </div>
              ) : outs.length > 1 ? (
                <div className="flex flex-col gap-1 px-1.5 pb-1.5">
                  {outs.map((port) => (
                    <div
                      key={port.port_id}
                      style={{ height: SET_PORT_ROW_H }}
                      className="flex flex-none items-center justify-end rounded-[7px] bg-inset/75 px-2.5 text-[11.5px] font-medium text-body ring-1 ring-inset ring-border-soft/90"
                    >
                      <span className="truncate">{port.label}</span>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="px-1.5 pb-1.5">
                  <div
                    style={{ height: NODE_BODY_H }}
                    className="flex items-center rounded-[7px] bg-inset/75 px-2.5 ring-1 ring-inset ring-border-soft/90"
                  >
                    <Tip content={nodeSummaryText.length > 12 ? nodeSummaryText : undefined}>
                      <span
                        className={cn(
                          "min-w-0 flex-1 truncate leading-snug",
                          isUnconfiguredSummary(nodeSummaryText)
                            ? "text-[11.5px] font-normal text-faint"
                            : "text-[12px] font-medium text-body",
                        )}
                      >
                        {nodeSummaryText}
                      </span>
                    </Tip>
                  </div>
                </div>
              )}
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
                          <Badge
                            tone={res.tone}
                            dot={!res.label}
                            className="h-[19px] gap-1 rounded-[5px] border-border bg-card font-mono leading-none font-normal text-foreground shadow-control tabular-nums"
                          >
                            {res.count}
                          </Badge>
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
              {!onConnect &&
                outs.map((port) => {
                  const dotActive = Boolean(highlight?.portKeys.has(`${n.node_id}:${port.port_id}`));
                  const isConnected = connectedOut.has(port.port_id);
                  return (
                    <span
                      key={port.port_id}
                      data-port-node={n.node_id}
                      data-port-id={port.port_id}
                      data-port-direction="out"
                      style={{ top: portOffsetYForNode(n, port.port_id, "out", graph.edges, hasRunPorts) }}
                      className={cn(
                        "absolute -right-[4px] size-2 -translate-y-1/2 rounded-full border-[1.5px] bg-card ring-2 ring-card",
                        dotActive
                          ? "scale-125 border-primary bg-primary"
                          : isConnected
                            ? "border-muted-foreground/75"
                            : "border-input",
                      )}
                    />
                  );
                })}
              {onConnect && outs.length > 0 && (
                <>
                  {outs.map((port) => {
                    const topPx = portOffsetYForNode(n, port.port_id, "out", graph.edges);
                    const isConnected = connectedOut.has(port.port_id);
                    const ariaLabel =
                      outs.length === 1 && !isRoute
                        ? port.edge_kind === "start"
                          ? "拖到来源或持仓建立启动连线"
                          : "拖到下游节点建立数据连线"
                        : `输出端口 ${port.label}`;
                    return (
                      <Tip
                        key={port.port_id}
                        content={
                          port.edge_kind === "start"
                            ? "拖到来源/持仓连线，或拖到空白处直接建节点"
                            : `从「${port.label}」拖到下游端口连线，或拖到空白处直接建节点`
                        }
                      >
                        <span
                          data-port-node={n.node_id}
                          data-port-id={port.port_id}
                          data-port-direction="out"
                          aria-label={ariaLabel}
                          style={{ top: topPx }}
                          className={cn(
                            "absolute -right-[4px] size-2 -translate-y-1/2 cursor-crosshair rounded-full border-[1.5px] bg-card ring-2 ring-card transition-transform before:absolute before:-inset-2 before:content-[''] hover:scale-150 hover:border-primary hover:bg-primary",
                            isConnected ? "border-muted-foreground/75" : "border-input",
                          )}
                          onPointerDown={(e) => {
                            if (spacePanHeld || (e.button && e.button !== 0)) return;
                            e.stopPropagation();
                            pointerPosRef.current = { clientX: e.clientX, clientY: e.clientY };
                            const p = clientToWorld(e.clientX, e.clientY);
                            setLink({
                              from: n.node_id,
                              fromPort: port.port_id,
                              fromDir: "out",
                              x: p.x,
                              y: p.y,
                              cx: e.clientX,
                              cy: e.clientY,
                              moved: false,
                            });
                          }}
                          onPointerUp={(e) => {
                            if (!link) return;
                            e.stopPropagation();
                            if (link.from === n.node_id && link.fromPort === port.port_id && !link.moved) {
                              if (isRoute) onSelect?.({ node: n.node_id, portId: port.port_id });
                              setLink(undefined);
                              return;
                            }
                            onConnect?.(link.from, link.fromPort, n.node_id, port.port_id);
                            setLink(undefined);
                          }}
                        />
                      </Tip>
                    );
                  })}
                  {onQuickAddFrom &&
                    !link &&
                    outs.map((port) => {
                      const addLabel =
                        outs.length === 1
                          ? `在「${kindName(kind)}」右侧追加下游节点`
                          : `在「${port.label}」出口右侧追加下游节点`;
                      return (
                        <Tip key={`add-${port.port_id}`} content={addLabel}>
                          <button
                            type="button"
                            data-port-add={port.port_id}
                            aria-label={addLabel}
                            style={{ top: portOffsetYForNode(n, port.port_id, "out", graph.edges) }}
                            className={cn(
                              "absolute -right-7 grid size-5 -translate-y-1/2 place-items-center rounded-full border border-border bg-card text-muted-foreground shadow-control transition-opacity hover:border-primary hover:bg-primary hover:text-primary-foreground",
                              on ? "opacity-100" : "opacity-0 group-hover/node:opacity-100 focus-visible:opacity-100",
                            )}
                            onPointerDown={(e) => e.stopPropagation()}
                            onClick={(e) => {
                              e.stopPropagation();
                              const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
                              onQuickAddFrom(
                                n.node_id,
                                { x: rect.right + 6, y: rect.top + rect.height / 2 },
                                port.port_id,
                              );
                            }}
                          >
                            <Plus className="size-3" />
                          </button>
                        </Tip>
                      );
                    })}
                </>
              )}
            </div>
          );
        })}

        {showEdgeActions &&
          renderedEdges
            .filter(({ on, hovered }) => on || hovered)
            .map(({ edge: e, midX, midY, hovered }) => (
              <div
                key={e.edge_id}
                data-edge-action={e.edge_id}
                style={{
                  left: midX,
                  top: midY,
                  transform:
                    edgeBtnScale === 1
                      ? "translate(-50%, -50%)"
                      : `translate(-50%, -50%) scale(${edgeBtnScale})`,
                }}
                className={cn(
                  "pointer-events-auto absolute flex items-center gap-1",
                  hovered ? "z-20" : "z-10",
                )}
                onMouseEnter={() => {
                  setHoveredEdgeId(e.edge_id);
                }}
                onMouseLeave={(ev) => {
                  setHoveredDeleteEdgeId((cur) => (cur === e.edge_id ? null : cur));
                  const related = ev.relatedTarget as Element | null;
                  if (related?.closest("[data-edge-id]")?.getAttribute("data-edge-id") === e.edge_id) {
                    return;
                  }
                  setHoveredEdgeId((cur) => (cur === e.edge_id ? null : cur));
                }}
                onPointerDown={(ev) => ev.stopPropagation()}
                onDoubleClick={(ev) => ev.stopPropagation()}
                onContextMenu={(ev) => ev.stopPropagation()}
              >
                {onInsertOnEdge && e.kind === "data" && (
                  <Tip content="在此连线插入节点">
                    <button
                      type="button"
                      data-edge-insert={e.edge_id}
                      aria-label="在此连线插入节点"
                      className="grid size-6 place-items-center rounded-full border border-border bg-card text-muted-foreground shadow-control transition-colors hover:border-primary hover:bg-primary hover:text-primary-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                      onClick={(ev) => {
                        ev.stopPropagation();
                        const rect = (ev.currentTarget as HTMLElement).getBoundingClientRect();
                        onInsertOnEdge(e.edge_id, { x: rect.right + 6, y: rect.top + rect.height / 2 });
                      }}
                    >
                      <Plus className="size-3.5" />
                    </button>
                  </Tip>
                )}
                <Tip content="删除连线（Delete）">
                  <button
                    type="button"
                    data-edge-delete={e.edge_id}
                    aria-label="删除连线"
                    className="grid size-6 place-items-center rounded-full border border-border bg-card text-muted-foreground shadow-control transition-colors hover:border-destructive hover:bg-destructive hover:text-destructive-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    onMouseEnter={() => {
                      setHoveredEdgeId(e.edge_id);
                      setHoveredDeleteEdgeId(e.edge_id);
                    }}
                    onMouseLeave={() => {
                      setHoveredDeleteEdgeId((cur) => (cur === e.edge_id ? null : cur));
                    }}
                    onClick={(ev) => {
                      ev.stopPropagation();
                      setHoveredEdgeId(null);
                      setHoveredDeleteEdgeId(null);
                      onDeleteEdge?.(e.edge_id);
                    }}
                  >
                    <Trash2 className="size-3.5" />
                  </button>
                </Tip>
              </div>
            ))}
      </div>

      {!graph.nodes.length && onConnect && (
        <div className="pointer-events-none absolute inset-0 grid place-items-center">
          <p className="flex flex-col items-center gap-1 text-center text-xs text-faint">
            <span className="font-medium text-muted-foreground">空白画布</span>
            点击左上角「添加节点」添加或拖入节点，双击空白处也可快捷添加
          </p>
        </div>
      )}

      <div
        data-canvas-ui
        className={CANVAS_BOTTOM_RIGHT_CONTROLS_CLASS}
        onPointerDown={(e) => e.stopPropagation()}
      >
        {showMinimap && graph.nodes.length > 0 && (
          <Minimap
            nodes={nodes}
            edges={graph.edges}
            overlay={overlay}
            selection={selection}
            camera={camera}
            viewW={view.w || viewportRef.current?.clientWidth || 800}
            viewH={view.h || viewportRef.current?.clientHeight || 600}
            onNavigate={(wx, wy) => {
              const vw = viewportRef.current?.clientWidth || view.w || 800;
              const vh = viewportRef.current?.clientHeight || view.h || 600;
              const next: Camera = {
                x: vw / 2 - wx * cameraRef.current.zoom,
                y: vh / 2 - wy * cameraRef.current.zoom,
                zoom: cameraRef.current.zoom,
              };
              manualZoom.current = true;
              cameraRef.current = next;
              setCamera(next);
            }}
          />
        )}
        <div className={CANVAS_ZOOM_BAR_CLASS}>
          <Tip content="缩小（滚轮向下）">
            <button
              type="button"
              aria-label="缩小"
              className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
              disabled={camera.zoom <= MIN_ZOOM}
              onClick={() => zoomAt(camera.zoom / 1.2)}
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
              {Math.round(camera.zoom * 100)}%
            </button>
          </Tip>
          <Tip content="放大（滚轮向上）">
            <button
              type="button"
              aria-label="放大"
              className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
              disabled={camera.zoom >= MAX_ZOOM}
              onClick={() => zoomAt(camera.zoom * 1.2)}
            >
              <Plus className="size-3.5" />
            </button>
          </Tip>
          <Separator orientation="vertical" className="mx-0.5 h-3.5" />
          <Tip content="适应窗口：把整张图居中收进视口（F）">
            <button
              type="button"
              className="flex h-6 items-center gap-1 rounded-md px-2 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
              disabled={!graph.nodes.length}
              onClick={() => {
                manualZoom.current = false;
                fit();
              }}
            >
              <Maximize className="size-3" />
              适应
            </button>
          </Tip>
          <Tip content={showMinimap ? "隐藏小地图" : "显示小地图"}>
            <Toggle
              aria-label={showMinimap ? "隐藏小地图" : "显示小地图"}
              pressed={showMinimap}
              disabled={!graph.nodes.length}
              onPressedChange={setShowMinimap}
              className="grid size-6 place-items-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40 data-pressed:bg-accent data-pressed:text-foreground"
            >
              <MapIcon className="size-3.5" />
            </Toggle>
          </Tip>
        </div>
      </div>
    </div>
  );
});

function Minimap({
  nodes,
  edges,
  overlay,
  selection,
  camera,
  viewW,
  viewH,
  onNavigate,
}: {
  nodes: Graph["nodes"];
  edges: Graph["edges"];
  overlay?: Map<string, Overlay>;
  selection: Selection;
  camera: Camera;
  viewW: number;
  viewH: number;
  onNavigate: (worldX: number, worldY: number) => void;
}) {
  const dragging = useRef(false);
  const byId = new Map(nodes.map((n) => [n.node_id, n]));
  const widthOf = (n: DraftNode) => nodeWidth(n, Boolean(overlay?.get(n.node_id)?.ports));
  const heightOf = (n: DraftNode) => nodeHeight(n, edges, Boolean(overlay?.get(n.node_id)?.ports));

  const viewLeft = -camera.x / camera.zoom;
  const viewTop = -camera.y / camera.zoom;
  const viewRight = viewLeft + viewW / camera.zoom;
  const viewBottom = viewTop + viewH / camera.zoom;

  const pad = 120;
  const minX = Math.min(viewLeft, ...nodes.map((n) => n.x)) - pad;
  const minY = Math.min(viewTop, ...nodes.map((n) => n.y)) - pad;
  const maxX = Math.max(viewRight, ...nodes.map((n) => n.x + widthOf(n))) + pad;
  const maxY = Math.max(viewBottom, ...nodes.map((n) => n.y + heightOf(n))) + pad;
  const spanW = Math.max(1, maxX - minX);
  const spanH = Math.max(1, maxY - minY);
  const scale = Math.min(MINIMAP_W / spanW, MINIMAP_H / spanH);
  const offsetX = (MINIMAP_W - spanW * scale) / 2;
  const offsetY = (MINIMAP_H - spanH * scale) / 2;

  const toMiniX = (wx: number) => offsetX + (wx - minX) * scale;
  const toMiniY = (wy: number) => offsetY + (wy - minY) * scale;

  const jump = (e: PointerEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - r.left;
    const my = e.clientY - r.top;
    const wx = minX + (mx - offsetX) / scale;
    const wy = minY + (my - offsetY) / scale;
    onNavigate(wx, wy);
  };

  return (
    <div
      aria-label="画布小地图"
      className="overflow-hidden rounded-lg border border-border bg-card/95 p-1 shadow-control backdrop-blur-xs"
    >
      <svg
        width={MINIMAP_W}
        height={MINIMAP_H}
        className="block cursor-pointer rounded bg-inset/80"
        onPointerDown={(e) => {
          e.stopPropagation();
          dragging.current = true;
          jump(e);
        }}
        onPointerMove={(e) => {
          if (!dragging.current) return;
          e.stopPropagation();
          jump(e);
        }}
        onPointerUp={() => {
          dragging.current = false;
        }}
        onPointerLeave={() => {
          dragging.current = false;
        }}
      >
        {edges.map((e) => {
          const a = byId.get(e.source_node_id);
          const b = byId.get(e.target_node_id);
          if (!a || !b) return null;
          return (
            <line
              key={e.edge_id}
              x1={toMiniX(a.x + widthOf(a))}
              y1={toMiniY(a.y + heightOf(a) / 2)}
              x2={toMiniX(b.x)}
              y2={toMiniY(b.y + heightOf(b) / 2)}
              className="stroke-muted-foreground/45"
              strokeWidth={1}
            />
          );
        })}
        {nodes.map((n) => {
          const active = isNodeSelected(selection, n.node_id);
          return (
            <rect
              key={n.node_id}
              x={toMiniX(n.x)}
              y={toMiniY(n.y)}
              width={Math.max(4, widthOf(n) * scale)}
              height={Math.max(3, heightOf(n) * scale)}
              rx={1.5}
              className={active ? "fill-primary" : "fill-muted-foreground/60"}
            />
          );
        })}
        <rect
          x={toMiniX(viewLeft)}
          y={toMiniY(viewTop)}
          width={Math.max(6, (viewRight - viewLeft) * scale)}
          height={Math.max(6, (viewBottom - viewTop) * scale)}
          rx={2}
          className="fill-primary/10 stroke-primary/70"
          strokeWidth={1}
        />
      </svg>
    </div>
  );
}
