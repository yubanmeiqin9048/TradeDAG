import type {
  CanvasAnnotation,
  DraftNode,
  Edge,
  Graph,
  NodeConfig,
  NodeDimensions,
  NodeKind,
  PortDescriptor,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  RouteExitActivity,
} from "./graph";

const LAYOUT_X0 = 80;
const LAYOUT_Y0 = 64;
const LAYOUT_COL_CLEARANCE = 88;
const LAYOUT_NODE_GAP_Y = 32;
const LAYOUT_DUMMY_HEIGHT = 24;
const LAYOUT_DUMMY_GAP_Y = 16;
const LAYOUT_COMPONENT_GAP = 64;
const LAYOUT_GRID = 8;
const GROUP_PAD_X = 24;
const GROUP_PAD_TOP = 48;
const GROUP_PAD_BOTTOM = 24;
const PORT_ORDER_WEIGHT = 0.8;
const CROSSING_SWEEP_PASSES = 6;
const COORDINATE_RELAX_PASSES = 4;

export interface LayoutGeometry {
  nodeW: number;
  nodeHeaderH: number;
  routeRowH: number;
  routeFooterRowH: number;
  routeOtherPortId: typeof ROUTE_OTHER_PORT_ID;
  routeIncomputablePortId: typeof ROUTE_INCOMPUTABLE_PORT_ID;
  isStart: (kind: NodeKind) => boolean;
  inputPorts: (config: NodeConfig) => PortDescriptor[];
  outputPorts: (config: NodeConfig) => PortDescriptor[];
  isRouteSpecialExitVisible: (
    config: Extract<NodeConfig, { kind: "route" }>,
    nodeId: string,
    edges: readonly Edge[],
    portId: typeof ROUTE_OTHER_PORT_ID | typeof ROUTE_INCOMPUTABLE_PORT_ID,
    activity?: RouteExitActivity,
  ) => boolean;
  estimateHeight: (n: Pick<DraftNode, "config"> & { node_id?: string }, edges: readonly Edge[]) => number;
  resolveBoxSize: (
    n: Pick<DraftNode, "node_id" | "config">,
    edges: readonly Edge[],
    measuredSizes?: ReadonlyMap<string, NodeDimensions>,
  ) => NodeDimensions;
}

interface PortAnchor {
  order: number;
  offsetY: number;
}

interface NodePortMetrics {
  inPorts: Map<string, PortAnchor>;
  outPorts: Map<string, PortAnchor>;
  defaultIn: PortAnchor;
  defaultOut: PortAnchor;
}

interface VirtualEdge {
  from: string;
  to: string;
  fromPortOrder: number;
  fromPortOffsetY: number;
  toPortOrder: number;
  toPortOffsetY: number;
}

function snapGrid(value: number): number {
  return Math.round(value / LAYOUT_GRID) * LAYOUT_GRID;
}

function snapUpGrid(value: number): number {
  return Math.ceil(value / LAYOUT_GRID) * LAYOUT_GRID;
}

function baseStageColumn(kind: NodeKind, isStart: (k: NodeKind) => boolean): number {
  if (kind === "trigger") return 0;
  if (isStart(kind)) return 1;
  return 2;
}

function buildNodePortMetrics(
  n: DraftNode,
  edges: readonly Edge[],
  size: NodeDimensions,
  geo: LayoutGeometry,
): NodePortMetrics {
  const estimatedH = Math.max(1, geo.estimateHeight(n, edges));
  const scaleY = size.height / estimatedH;
  const clampY = (rawY: number) => Math.max(12, Math.min(size.height - 12, rawY * scaleY));

  const inPorts = new Map<string, PortAnchor>();
  const outPorts = new Map<string, PortAnchor>();
  const ins = geo.inputPorts(n.config);
  const outs = geo.outputPorts(n.config);

  if (ins.length > 1) {
    ins.forEach((port, idx) => {
      inPorts.set(port.port_id, {
        order: idx / ins.length,
        offsetY: clampY(geo.nodeHeaderH + idx * 32 + 16),
      });
    });
  } else {
    const singleInY =
      n.config.kind === "route" || outs.length > 1 ? Math.min(geo.nodeHeaderH / 2, size.height / 2) : size.height / 2;
    for (const port of ins) {
      inPorts.set(port.port_id, { order: 0, offsetY: singleInY });
    }
  }

  if (n.config.kind === "route") {
    const headerH = n.config.rules.length > 1 ? 46 : geo.nodeHeaderH;
    const visibleOuts: Array<{ portId: string; rawY: number }> = n.config.rules.map((rule, idx) => ({
      portId: rule.port_id,
      rawY: headerH + idx * geo.routeRowH + geo.routeRowH / 2,
    }));
    let footerOffset = headerH + n.config.rules.length * geo.routeRowH;
    if (geo.isRouteSpecialExitVisible(n.config, n.node_id, edges, geo.routeOtherPortId)) {
      visibleOuts.push({
        portId: geo.routeOtherPortId,
        rawY: footerOffset + geo.routeFooterRowH / 2,
      });
      footerOffset += geo.routeFooterRowH;
    }
    if (geo.isRouteSpecialExitVisible(n.config, n.node_id, edges, geo.routeIncomputablePortId)) {
      visibleOuts.push({
        portId: geo.routeIncomputablePortId,
        rawY: footerOffset + geo.routeFooterRowH / 2,
      });
    }
    visibleOuts.forEach((item, idx) => {
      outPorts.set(item.portId, {
        order: visibleOuts.length > 0 ? idx / visibleOuts.length : 0,
        offsetY: clampY(item.rawY),
      });
    });
  } else if (outs.length > 1) {
    outs.forEach((port, idx) => {
      outPorts.set(port.port_id, {
        order: idx / outs.length,
        offsetY: clampY(geo.nodeHeaderH + 48 + idx * geo.routeFooterRowH + geo.routeFooterRowH / 2),
      });
    });
  } else {
    for (const port of outs) {
      outPorts.set(port.port_id, { order: 0, offsetY: size.height / 2 });
    }
  }

  return {
    inPorts,
    outPorts,
    defaultIn: { order: 0, offsetY: size.height / 2 },
    defaultOut: { order: 0, offsetY: size.height / 2 },
  };
}

function assignTightLayers(
  nodes: readonly DraftNode[],
  incoming: ReadonlyMap<string, readonly string[]>,
  outgoing: ReadonlyMap<string, readonly string[]>,
  byId: ReadonlyMap<string, DraftNode>,
  geo: LayoutGeometry,
): Map<string, number> {
  const indeg = new Map<string, number>();
  const depth = new Map<string, number>();
  for (const n of nodes) {
    indeg.set(n.node_id, incoming.get(n.node_id)?.length ?? 0);
    depth.set(n.node_id, baseStageColumn(n.config.kind, geo.isStart));
  }

  const queue = nodes.filter((n) => (indeg.get(n.node_id) ?? 0) === 0).map((n) => n.node_id);
  const topoOrder: string[] = [];
  const visited = new Set<string>();

  while (queue.length > 0) {
    const id = queue.shift()!;
    if (visited.has(id)) continue;
    visited.add(id);
    topoOrder.push(id);
    const d = depth.get(id) ?? 0;
    for (const childId of outgoing.get(id) ?? []) {
      const child = byId.get(childId)!;
      const nextDepth = Math.max(depth.get(childId) ?? 0, d + 1, baseStageColumn(child.config.kind, geo.isStart));
      depth.set(childId, nextDepth);
      const nextIndeg = (indeg.get(childId) ?? 1) - 1;
      indeg.set(childId, nextIndeg);
      if (nextIndeg === 0) queue.push(childId);
    }
  }

  for (const n of nodes) {
    if (!visited.has(n.node_id)) {
      topoOrder.push(n.node_id);
    }
  }

  // 将无外部入边（且不含触发器锚点）的短前置链整体右拉贴近下游合流节点，压缩跨列长边
  for (let pass = 0; pass < 3; pass += 1) {
    let moved = false;
    for (let i = topoOrder.length - 1; i >= 0; i -= 1) {
      const id = topoOrder[i]!;
      const node = byId.get(id);
      if (!node || node.config.kind === "trigger") continue;
      const outs = outgoing.get(id) ?? [];
      if (outs.length === 0) continue;

      const ins = incoming.get(id) ?? [];
      const minChildDepth = Math.min(...outs.map((c) => depth.get(c) ?? 0));
      const curDepth = depth.get(id) ?? 0;
      const slack = minChildDepth - 1 - curDepth;
      if (slack <= 0) continue;

      if (ins.length < outs.length) {
        depth.set(id, curDepth + slack);
        moved = true;
        continue;
      }

      const block = collectFloatingPrefixBlock(id, incoming, outgoing, byId);
      if (block && block.size > 1) {
        let blockSlack = Infinity;
        for (const memberId of block) {
          const memberDepth = depth.get(memberId) ?? 0;
          for (const outId of outgoing.get(memberId) ?? []) {
            if (!block.has(outId)) {
              blockSlack = Math.min(blockSlack, (depth.get(outId) ?? 0) - 1 - memberDepth);
            }
          }
        }
        if (Number.isFinite(blockSlack) && blockSlack > 0) {
          for (const memberId of block) {
            depth.set(memberId, (depth.get(memberId) ?? 0) + blockSlack);
          }
          moved = true;
        }
      }
    }
    if (!moved) break;
  }

  return depth;
}

function collectFloatingPrefixBlock(
  seedId: string,
  incoming: ReadonlyMap<string, readonly string[]>,
  outgoing: ReadonlyMap<string, readonly string[]>,
  byId: ReadonlyMap<string, DraftNode>,
): Set<string> | null {
  const block = new Set<string>([seedId]);
  const stack = [seedId];
  while (stack.length > 0) {
    const cur = stack.pop()!;
    const node = byId.get(cur);
    if (!node || node.config.kind === "trigger") return null;
    for (const parentId of incoming.get(cur) ?? []) {
      if (!block.has(parentId)) {
        block.add(parentId);
        stack.push(parentId);
      }
    }
  }
  let extOut = 0;
  for (const memberId of block) {
    for (const outId of outgoing.get(memberId) ?? []) {
      if (!block.has(outId)) extOut += 1;
    }
  }
  return extOut > 0 ? block : null;
}

function countPairCrossings(
  leftOrder: readonly string[],
  rightOrder: readonly string[],
  edgesBetween: readonly VirtualEdge[],
): number {
  if (edgesBetween.length <= 1) return 0;
  const leftRank = new Map(leftOrder.map((id, idx) => [id, idx]));
  const rightRank = new Map(rightOrder.map((id, idx) => [id, idx]));
  const coords = edgesBetween.map((e) => ({
    s: (leftRank.get(e.from) ?? 0) + e.fromPortOrder * PORT_ORDER_WEIGHT,
    t: (rightRank.get(e.to) ?? 0) + e.toPortOrder * PORT_ORDER_WEIGHT,
  }));
  let crossings = 0;
  for (let i = 0; i < coords.length; i += 1) {
    const a = coords[i]!;
    for (let j = i + 1; j < coords.length; j += 1) {
      const b = coords[j]!;
      if ((a.s < b.s && a.t > b.t) || (a.s > b.s && a.t < b.t)) {
        crossings += 1;
      }
    }
  }
  return crossings;
}

function countGraphCrossings(
  layers: readonly number[],
  buckets: ReadonlyMap<number, readonly string[]>,
  layerEdges: ReadonlyMap<number, readonly VirtualEdge[]>,
): number {
  let total = 0;
  for (let i = 0; i < layers.length - 1; i += 1) {
    const left = layers[i]!;
    const right = layers[i + 1]!;
    total += countPairCrossings(
      buckets.get(left) ?? [],
      buckets.get(right) ?? [],
      layerEdges.get(left) ?? [],
    );
  }
  return total;
}

function solveColumnPava(
  bucket: readonly string[],
  targets: readonly number[],
  weights: readonly number[],
  boxHeight: (id: string) => number,
  gapBetween: (upper: string, lower: string) => number,
): number[] {
  const n = bucket.length;
  if (n === 0) return [];
  const prefix = new Array<number>(n);
  prefix[0] = 0;
  for (let i = 1; i < n; i += 1) {
    prefix[i] = prefix[i - 1]! + boxHeight(bucket[i - 1]!) + gapBetween(bucket[i - 1]!, bucket[i]!);
  }

  interface Block {
    start: number;
    end: number;
    sumW: number;
    sumWZ: number;
  }

  const stack: Block[] = [];
  for (let i = 0; i < n; i += 1) {
    const w = weights[i] ?? 1;
    const z = targets[i]! - prefix[i]!;
    stack.push({ start: i, end: i, sumW: w, sumWZ: w * z });
    while (stack.length >= 2) {
      const top = stack[stack.length - 1]!;
      const prev = stack[stack.length - 2]!;
      if (prev.sumWZ / prev.sumW <= top.sumWZ / top.sumW) break;
      prev.end = top.end;
      prev.sumW += top.sumW;
      prev.sumWZ += top.sumWZ;
      stack.pop();
    }
  }

  const result = new Array<number>(n);
  for (const block of stack) {
    const mean = block.sumWZ / block.sumW;
    for (let i = block.start; i <= block.end; i += 1) {
      result[i] = mean + prefix[i]!;
    }
  }
  return result;
}

function midpoint(values: readonly number[]): number {
  if (values.length === 1) return values[0]!;
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of values) {
    if (v < lo) lo = v;
    if (v > hi) hi = v;
  }
  return (lo + hi) / 2;
}

function refitGroupAnnotations(
  annotations: CanvasAnnotation[] | undefined,
  oldNodes: readonly DraftNode[],
  newNodes: readonly DraftNode[],
  sizeById: ReadonlyMap<string, NodeDimensions>,
): CanvasAnnotation[] | undefined {
  if (!annotations || annotations.length === 0) return annotations;
  const newById = new Map(newNodes.map((n) => [n.node_id, n]));

  return annotations.map((ann) => {
    if (ann.kind !== "group") return ann;
    const x0 = ann.x;
    const y0 = ann.y;
    const x1 = ann.x + ann.width;
    const y1 = ann.y + ann.height;

    const members: DraftNode[] = [];
    for (const oldNode of oldNodes) {
      const sz = sizeById.get(oldNode.node_id);
      if (!sz) continue;
      const cx = oldNode.x + sz.width / 2;
      const cy = oldNode.y + sz.height / 2;
      if (cx >= x0 && cx <= x1 && cy >= y0 && cy <= y1) {
        const moved = newById.get(oldNode.node_id);
        if (moved) members.push(moved);
      }
    }
    if (members.length === 0) return ann;

    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const m of members) {
      const sz = sizeById.get(m.node_id)!;
      minX = Math.min(minX, m.x);
      minY = Math.min(minY, m.y);
      maxX = Math.max(maxX, m.x + sz.width);
      maxY = Math.max(maxY, m.y + sz.height);
    }

    const nextX = snapGrid(minX - GROUP_PAD_X);
    const nextY = snapGrid(minY - GROUP_PAD_TOP);
    const nextRight = snapUpGrid(maxX + GROUP_PAD_X);
    const nextBottom = snapUpGrid(maxY + GROUP_PAD_BOTTOM);
    return {
      ...ann,
      x: nextX,
      y: nextY,
      width: Math.max(160, nextRight - nextX),
      height: Math.max(120, nextBottom - nextY),
    };
  });
}

/**
 * 升级版 Sugiyama DAG 自动排版：
 * - 按弱连通分量拆分独立流程并各自成块纵向排布；
 * - 拓扑最长路径分层 + 浮动短前置链右拉紧缩长边；
 * - 端口感知（`route` 多出口 / `set` 多入口）交叉最小化（双向重心扫描 + 邻接交换）；
 * - 连续像素纵坐标分配（PAVA 1D 约束松弛 + 端口锚点对齐 + 窄走线通道），最后对齐 8px 网格。
 */
export function runSugiyamaLayout(
  g: Graph,
  geo: LayoutGeometry,
  measuredSizes?: ReadonlyMap<string, NodeDimensions>,
): Graph {
  if (g.nodes.length === 0) return g;

  const byId = new Map(g.nodes.map((n) => [n.node_id, n]));
  const sizeById = new Map<string, NodeDimensions>();
  const metricsById = new Map<string, NodePortMetrics>();
  for (const n of g.nodes) {
    const size = geo.resolveBoxSize(n, g.edges, measuredSizes);
    sizeById.set(n.node_id, size);
    metricsById.set(n.node_id, buildNodePortMetrics(n, g.edges, size, geo));
  }

  const incoming = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));
  const outgoing = new Map<string, string[]>(g.nodes.map((n) => [n.node_id, []]));
  const validEdges: Edge[] = [];
  const connectedOutPorts = new Map<string, Set<string>>();
  const connectedInPorts = new Map<string, Set<string>>();

  for (const e of g.edges) {
    if (!byId.has(e.source_node_id) || !byId.has(e.target_node_id) || e.source_node_id === e.target_node_id) {
      continue;
    }
    validEdges.push(e);
    const outSet = connectedOutPorts.get(e.source_node_id) ?? new Set<string>();
    outSet.add(e.source_port_id);
    connectedOutPorts.set(e.source_node_id, outSet);
    const inSet = connectedInPorts.get(e.target_node_id) ?? new Set<string>();
    inSet.add(e.target_port_id);
    connectedInPorts.set(e.target_node_id, inSet);

    const inc = incoming.get(e.target_node_id)!;
    if (!inc.includes(e.source_node_id)) {
      inc.push(e.source_node_id);
      outgoing.get(e.source_node_id)!.push(e.target_node_id);
    }
  }

  const depth = assignTightLayers(g.nodes, incoming, outgoing, byId, geo);
  const uniqueCols = [...new Set(depth.values())].sort((a, b) => a - b);
  const colIndex = new Map(uniqueCols.map((c, idx) => [c, idx]));
  const nodeCol = new Map<string, number>();
  const colMaxWidth = new Map<number, number>();
  for (const n of g.nodes) {
    const c = colIndex.get(depth.get(n.node_id) ?? 0) ?? 0;
    nodeCol.set(n.node_id, c);
    const w = sizeById.get(n.node_id)?.width ?? geo.nodeW;
    colMaxWidth.set(c, Math.max(colMaxWidth.get(c) ?? geo.nodeW, w));
  }

  const colX = new Map<number, number>();
  let curColX = LAYOUT_X0;
  for (let c = 0; c < uniqueCols.length; c += 1) {
    colX.set(c, snapGrid(curColX));
    curColX += snapGrid((colMaxWidth.get(c) ?? geo.nodeW) + LAYOUT_COL_CLEARANCE);
  }

  const seenComp = new Set<string>();
  const components: DraftNode[][] = [];
  for (const n of g.nodes) {
    if (seenComp.has(n.node_id)) continue;
    const comp: DraftNode[] = [];
    const bfs = [n.node_id];
    seenComp.add(n.node_id);
    while (bfs.length > 0) {
      const cur = bfs.shift()!;
      comp.push(byId.get(cur)!);
      for (const nb of [...(incoming.get(cur) ?? []), ...(outgoing.get(cur) ?? [])]) {
        if (!seenComp.has(nb)) {
          seenComp.add(nb);
          bfs.push(nb);
        }
      }
    }
    components.push(comp);
  }

  components.sort((a, b) => {
    const minYA = Math.min(...a.map((n) => n.y));
    const minYB = Math.min(...b.map((n) => n.y));
    if (minYA !== minYB) return minYA - minYB;
    return Math.min(...a.map((n) => n.x)) - Math.min(...b.map((n) => n.x));
  });

  const assignedX = new Map<string, number>();
  const assignedY = new Map<string, number>();
  let yOffset = LAYOUT_Y0;

  for (const comp of components) {
    const compIds = new Set(comp.map((n) => n.node_id));
    const vLayer = new Map<string, number>();
    const vInEdges = new Map<string, VirtualEdge[]>();
    const vOutEdges = new Map<string, VirtualEdge[]>();
    const origPos = new Map<string, { x: number; y: number }>();
    const dummyIds = new Set<string>();

    for (const n of comp) {
      vLayer.set(n.node_id, nodeCol.get(n.node_id) ?? 0);
      vInEdges.set(n.node_id, []);
      vOutEdges.set(n.node_id, []);
      origPos.set(n.node_id, { x: n.x, y: n.y });
    }

    const addVirtualEdge = (ve: VirtualEdge) => {
      vOutEdges.get(ve.from)!.push(ve);
      vInEdges.get(ve.to)!.push(ve);
    };

    let dummySeq = 0;
    for (const e of validEdges) {
      if (!compIds.has(e.source_node_id) || !compIds.has(e.target_node_id)) continue;
      const cu = nodeCol.get(e.source_node_id) ?? 0;
      const cv = nodeCol.get(e.target_node_id) ?? 0;
      if (cv <= cu) continue;

      const srcMetrics = metricsById.get(e.source_node_id)!;
      const tgtMetrics = metricsById.get(e.target_node_id)!;
      const srcAnchor = srcMetrics.outPorts.get(e.source_port_id) ?? srcMetrics.defaultOut;
      const tgtAnchor = tgtMetrics.inPorts.get(e.target_port_id) ?? tgtMetrics.defaultIn;

      if (cv === cu + 1) {
        addVirtualEdge({
          from: e.source_node_id,
          to: e.target_node_id,
          fromPortOrder: srcAnchor.order,
          fromPortOffsetY: srcAnchor.offsetY,
          toPortOrder: tgtAnchor.order,
          toPortOffsetY: tgtAnchor.offsetY,
        });
      } else {
        const srcOrig = origPos.get(e.source_node_id)!;
        const tgtOrig = origPos.get(e.target_node_id)!;
        let prev = e.source_node_id;
        let prevPortOrder = srcAnchor.order;
        let prevPortOffsetY = srcAnchor.offsetY;
        const span = cv - cu;

        for (let c = cu + 1; c < cv; c += 1) {
          const dummyId = `__dummy_${dummySeq++}`;
          dummyIds.add(dummyId);
          vLayer.set(dummyId, c);
          vInEdges.set(dummyId, []);
          vOutEdges.set(dummyId, []);
          const ratio = (c - cu) / span;
          origPos.set(dummyId, {
            x: srcOrig.x + (tgtOrig.x - srcOrig.x) * ratio,
            y: srcOrig.y + (tgtOrig.y - srcOrig.y) * ratio,
          });
          addVirtualEdge({
            from: prev,
            to: dummyId,
            fromPortOrder: prevPortOrder,
            fromPortOffsetY: prevPortOffsetY,
            toPortOrder: 0,
            toPortOffsetY: LAYOUT_DUMMY_HEIGHT / 2,
          });
          prev = dummyId;
          prevPortOrder = 0;
          prevPortOffsetY = LAYOUT_DUMMY_HEIGHT / 2;
        }
        addVirtualEdge({
          from: prev,
          to: e.target_node_id,
          fromPortOrder: prevPortOrder,
          fromPortOffsetY: prevPortOffsetY,
          toPortOrder: tgtAnchor.order,
          toPortOffsetY: tgtAnchor.offsetY,
        });
      }
    }

    const cmpOrig = (a: string, b: string) => {
      const pa = origPos.get(a)!;
      const pb = origPos.get(b)!;
      return pa.y - pb.y || pa.x - pb.x || a.localeCompare(b);
    };

    // 端口感知 DFS 初始化同列顺序，使条件分流多出口及同分支节点天然按序相邻
    const layerBuckets = new Map<number, string[]>();
    const dfsVisited = new Set<string>();
    const pushToLayer = (id: string) => {
      const c = vLayer.get(id) ?? 0;
      const arr = layerBuckets.get(c) ?? [];
      arr.push(id);
      layerBuckets.set(c, arr);
    };
    const dfs = (id: string) => {
      if (dfsVisited.has(id)) return;
      dfsVisited.add(id);
      pushToLayer(id);
      const outs = [...(vOutEdges.get(id) ?? [])].sort((ea, eb) => {
        if (ea.fromPortOrder !== eb.fromPortOrder) return ea.fromPortOrder - eb.fromPortOrder;
        return cmpOrig(ea.to, eb.to);
      });
      for (const edge of outs) dfs(edge.to);
    };

    const roots = [...vLayer.keys()].filter((id) => (vInEdges.get(id)?.length ?? 0) === 0).sort(cmpOrig);
    for (const r of roots) dfs(r);
    for (const id of [...vLayer.keys()].sort(cmpOrig)) {
      if (!dfsVisited.has(id)) dfs(id);
    }

    const layers = [...layerBuckets.keys()].sort((a, b) => a - b);
    const layerEdges = new Map<number, VirtualEdge[]>();
    for (const layer of layers) {
      const edgesOut: VirtualEdge[] = [];
      for (const id of layerBuckets.get(layer) ?? []) {
        for (const ve of vOutEdges.get(id) ?? []) {
          edgesOut.push(ve);
        }
      }
      layerEdges.set(layer, edgesOut);
    }

    const sortLayerForward = (layer: number, prevLayer: number) => {
      const ref = layerBuckets.get(prevLayer);
      const cur = layerBuckets.get(layer);
      if (!ref || !cur || cur.length <= 1) return;
      const refPos = new Map(ref.map((id, idx) => [id, idx]));
      const curPos = new Map(cur.map((id, idx) => [id, idx]));
      cur.sort((a, b) => {
        const ea = vInEdges.get(a) ?? [];
        const eb = vInEdges.get(b) ?? [];
        const sa =
          ea.length > 0
            ? ea.reduce((sum, e) => sum + (refPos.get(e.from) ?? 0) + e.fromPortOrder * PORT_ORDER_WEIGHT, 0) /
              ea.length
            : curPos.get(a)!;
        const sb =
          eb.length > 0
            ? eb.reduce((sum, e) => sum + (refPos.get(e.from) ?? 0) + e.fromPortOrder * PORT_ORDER_WEIGHT, 0) /
              eb.length
            : curPos.get(b)!;
        if (Math.abs(sa - sb) > 1e-6) return sa - sb;
        return curPos.get(a)! - curPos.get(b)!;
      });
    };

    const sortLayerBackward = (layer: number, nextLayer: number) => {
      const ref = layerBuckets.get(nextLayer);
      const cur = layerBuckets.get(layer);
      if (!ref || !cur || cur.length <= 1) return;
      const refPos = new Map(ref.map((id, idx) => [id, idx]));
      const curPos = new Map(cur.map((id, idx) => [id, idx]));
      cur.sort((a, b) => {
        const ea = vOutEdges.get(a) ?? [];
        const eb = vOutEdges.get(b) ?? [];
        const sa =
          ea.length > 0
            ? ea.reduce((sum, e) => sum + (refPos.get(e.to) ?? 0) + e.toPortOrder * PORT_ORDER_WEIGHT, 0) / ea.length
            : curPos.get(a)!;
        const sb =
          eb.length > 0
            ? eb.reduce((sum, e) => sum + (refPos.get(e.to) ?? 0) + e.toPortOrder * PORT_ORDER_WEIGHT, 0) / eb.length
            : curPos.get(b)!;
        if (Math.abs(sa - sb) > 1e-6) return sa - sb;
        return curPos.get(a)! - curPos.get(b)!;
      });
    };

    const localCrossings = (layerIdx: number): number => {
      let c = 0;
      const layer = layers[layerIdx]!;
      if (layerIdx > 0) {
        const prev = layers[layerIdx - 1]!;
        c += countPairCrossings(layerBuckets.get(prev) ?? [], layerBuckets.get(layer) ?? [], layerEdges.get(prev) ?? []);
      }
      if (layerIdx < layers.length - 1) {
        const next = layers[layerIdx + 1]!;
        c += countPairCrossings(
          layerBuckets.get(layer) ?? [],
          layerBuckets.get(next) ?? [],
          layerEdges.get(layer) ?? [],
        );
      }
      return c;
    };

    const transposePass = () => {
      for (let i = 0; i < layers.length; i += 1) {
        const cur = layerBuckets.get(layers[i]!)!;
        if (cur.length <= 1) continue;
        let improved = true;
        while (improved) {
          improved = false;
          for (let j = 0; j < cur.length - 1; j += 1) {
            const before = localCrossings(i);
            const tmp = cur[j]!;
            cur[j] = cur[j + 1]!;
            cur[j + 1] = tmp;
            const after = localCrossings(i);
            if (after < before) {
              improved = true;
            } else {
              cur[j + 1] = cur[j]!;
              cur[j] = tmp;
            }
          }
        }
      }
    };

    let bestCrossings = countGraphCrossings(layers, layerBuckets, layerEdges);
    let bestOrder = new Map<number, string[]>([...layerBuckets.entries()].map(([k, v]) => [k, [...v]]));

    for (let pass = 0; pass < CROSSING_SWEEP_PASSES && bestCrossings > 0; pass += 1) {
      for (let i = 1; i < layers.length; i += 1) {
        sortLayerForward(layers[i]!, layers[i - 1]!);
      }
      transposePass();
      let curCrossings = countGraphCrossings(layers, layerBuckets, layerEdges);
      if (curCrossings < bestCrossings) {
        bestCrossings = curCrossings;
        bestOrder = new Map([...layerBuckets.entries()].map(([k, v]) => [k, [...v]]));
      }
      if (bestCrossings === 0) break;

      for (let i = layers.length - 2; i >= 0; i -= 1) {
        sortLayerBackward(layers[i]!, layers[i + 1]!);
      }
      transposePass();
      curCrossings = countGraphCrossings(layers, layerBuckets, layerEdges);
      if (curCrossings < bestCrossings) {
        bestCrossings = curCrossings;
        bestOrder = new Map([...layerBuckets.entries()].map(([k, v]) => [k, [...v]]));
      }
    }

    for (const [layer, order] of bestOrder.entries()) {
      layerBuckets.set(layer, order);
    }

    // 连续像素纵坐标分配：根据卡片真实高度、端口锚点与窄走线通道做 PAVA 双向松弛
    const boxHeight = (id: string) =>
      dummyIds.has(id) ? LAYOUT_DUMMY_HEIGHT : (sizeById.get(id)?.height ?? 96);
    const gapBetween = (upper: string, lower: string) =>
      dummyIds.has(upper) || dummyIds.has(lower) ? LAYOUT_DUMMY_GAP_Y : LAYOUT_NODE_GAP_Y;

    const usesPortAnchor = (e: VirtualEdge) =>
      dummyIds.has(e.from) ||
      dummyIds.has(e.to) ||
      (connectedOutPorts.get(e.from)?.size ?? 0) > 1 ||
      (connectedInPorts.get(e.to)?.size ?? 0) > 1;

    const desiredChildY = (e: VirtualEdge, parentY: number) =>
      usesPortAnchor(e) ? parentY + e.fromPortOffsetY - e.toPortOffsetY : parentY;

    const desiredParentY = (e: VirtualEdge, childY: number) =>
      usesPortAnchor(e) ? childY + e.toPortOffsetY - e.fromPortOffsetY : childY;

    const yPos = new Map<string, number>();

    for (const layer of layers) {
      const bucket = layerBuckets.get(layer)!;
      let cursor = 0;
      for (let j = 0; j < bucket.length; j += 1) {
        const id = bucket[j]!;
        const ins = (vInEdges.get(id) ?? []).filter((e) => yPos.has(e.from));
        const ideal = ins.length > 0 ? midpoint(ins.map((e) => desiredChildY(e, yPos.get(e.from)!))) : cursor;
        const y = j === 0 ? ideal : Math.max(cursor, ideal);
        yPos.set(id, y);
        cursor = y + boxHeight(id) + (j < bucket.length - 1 ? gapBetween(id, bucket[j + 1]!) : 0);
      }
    }

    const relaxBackward = () => {
      for (let i = layers.length - 2; i >= 0; i -= 1) {
        const bucket = layerBuckets.get(layers[i]!)!;
        const targets: number[] = [];
        const weights: number[] = [];
        for (const id of bucket) {
          const outs = (vOutEdges.get(id) ?? []).filter((e) => yPos.has(e.to));
          if (outs.length > 0) {
            targets.push(midpoint(outs.map((e) => desiredParentY(e, yPos.get(e.to)!))));
            weights.push(dummyIds.has(id) ? 1 : 2);
          } else {
            targets.push(yPos.get(id) ?? 0);
            weights.push(0.5);
          }
        }
        const solved = solveColumnPava(bucket, targets, weights, boxHeight, gapBetween);
        bucket.forEach((id, idx) => yPos.set(id, solved[idx]!));
      }
    };

    const relaxForward = () => {
      for (let i = 1; i < layers.length; i += 1) {
        const bucket = layerBuckets.get(layers[i]!)!;
        const targets: number[] = [];
        const weights: number[] = [];
        for (const id of bucket) {
          const ins = (vInEdges.get(id) ?? []).filter((e) => yPos.has(e.from));
          if (ins.length > 0) {
            targets.push(midpoint(ins.map((e) => desiredChildY(e, yPos.get(e.from)!))));
            weights.push(dummyIds.has(id) ? 1 : 2);
          } else {
            targets.push(yPos.get(id) ?? 0);
            weights.push(0.5);
          }
        }
        const solved = solveColumnPava(bucket, targets, weights, boxHeight, gapBetween);
        bucket.forEach((id, idx) => yPos.set(id, solved[idx]!));
      }
    };

    for (let pass = 0; pass < COORDINATE_RELAX_PASSES; pass += 1) {
      relaxBackward();
      relaxForward();
    }
    relaxBackward();

    const realMinY = Math.min(...comp.map((n) => yPos.get(n.node_id) ?? 0));
    const shiftY = yOffset - realMinY;

    const snappedY = new Map<string, number>();
    for (const layer of layers) {
      const realInLayer = (layerBuckets.get(layer) ?? []).filter((id) => !dummyIds.has(id));
      let minAllowed = -Infinity;
      for (const id of realInLayer) {
        const raw = (yPos.get(id) ?? 0) + shiftY;
        const snapped = Math.max(snapGrid(raw), minAllowed);
        snappedY.set(id, snapped);
        minAllowed = snapped + snapUpGrid(boxHeight(id) + LAYOUT_NODE_GAP_Y);
      }
    }

    const defaultColStep = geo.nodeW + LAYOUT_COL_CLEARANCE;
    let compMaxBottom = yOffset;
    for (const n of comp) {
      const col = nodeCol.get(n.node_id) ?? 0;
      const y = snappedY.get(n.node_id) ?? yOffset;
      assignedX.set(n.node_id, colX.get(col) ?? snapGrid(LAYOUT_X0 + col * defaultColStep));
      assignedY.set(n.node_id, y);
      compMaxBottom = Math.max(compMaxBottom, y + (sizeById.get(n.node_id)?.height ?? 96));
    }

    yOffset = snapUpGrid(compMaxBottom + LAYOUT_COMPONENT_GAP);
  }

  const nextNodes = g.nodes.map((n) => ({
    ...n,
    x: assignedX.get(n.node_id) ?? n.x,
    y: assignedY.get(n.node_id) ?? n.y,
  }));

  const nextAnnotations = refitGroupAnnotations(g.annotations, g.nodes, nextNodes, sizeById);

  return {
    ...g,
    nodes: nextNodes,
    ...(nextAnnotations !== undefined ? { annotations: nextAnnotations } : {}),
  };
}
