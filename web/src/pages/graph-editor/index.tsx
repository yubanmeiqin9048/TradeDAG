/**
 * 节点图编辑器：以当前修订为底稿编辑整份图，嵌在工作流工作室的编辑模式中。
 * 布局为「编辑工具条 → 画布（含左上角悬浮添加节点胶囊）| 检查器 → 校验问题」，与查看模式共用同一画布视觉。
 * 支持本地草稿撤销/重做（Ctrl+Z / Ctrl+Y）、一键 DAG 拓扑自动排版、Delete / Backspace 删除与 Ctrl+S 保存修订。
 */
import {
  ArrowLeft,
  Check,
  ChevronDown,
  CircleExclamationPoint,
  CircleHelp,
  ClipboardPaste,
  Copy,
  GitBranch,
  GitMerge,
  LayoutGrid,
  Maximize,
  Network,
  Plus,
  Redo2,
  Save,
  ShieldCheck,
  Trash2,
  Undo2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";

import {
  api,
  type EntryImpact,
  type NodeType,
  type Revision,
  type Workflow,
} from "@/api/resources";
import { EntryImpactPopover, summarizeEntryImpact } from "@/components/entry-impact";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { useUnsavedGuard } from "@/hooks/use-unsaved-guard";
import { shortId } from "@/lib/format";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  autoLayoutGraph,
  blankGraph,
  canConnectPorts,
  cloneSubgraph,
  connectionKind,
  defaultConfig,
  defaultInputPort,
  defaultOutputPort,
  downstreamNodes,
  findPort,
  isStart,
  isTerminal,
  newId,
  placeBranchChild,
  placeNewNode,
  reachableNodes,
  removeEdge,
  removeNodes,
  routeInputCapabilities,
  validate,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeConfig,
  type NodeKind,
} from "@/lib/graph";
import { optimizeGraphWiring } from "@/lib/graph-optimize";
import { nodeSummary } from "@/lib/node-summary";
import {
  ROUTE_MODES,
  addRouteRule,
  connectedRuleImpact,
  diagnoseGraph,
  removeRouteRule,
  renameRouteRule,
  reorderRouteRules,
} from "@/lib/route-rules";
import { cn } from "@/lib/utils";

import {
  Canvas,
  KindIcon,
  NODE_DRAG_MIME,
  NODE_H,
  NODE_W,
  normalizeNodeSelection,
  selectedNodeIds,
  type CanvasContextMenuEvent,
  type CanvasHandle,
  type Overlay,
  type Selection,
} from "./canvas";
import { NodeForm, type Catalog } from "./node-form";

const MAX_HISTORY = 50;

function toDraft(r: Revision): Graph {
  return { ...blankGraph(), ...(structuredClone(r.graph) as unknown as Graph) };
}

/** 仅含节点逻辑配置与连线的结构指纹；拖动改坐标不会改变它，避免触发入口影响重查与重复校验。 */
function structureOf(g: Graph): string {
  return JSON.stringify({
    nodes: g.nodes.map(({ node_id, enabled, config }) => ({ node_id, enabled, config })),
    edges: g.edges,
  });
}

/** 离开编辑器前的异步确认守卫：无未保存修改时立即执行，有修改时弹出确认弹窗。 */
export type LeaveGuard = (proceed: () => void) => void;

export function GraphEditor({
  wf,
  revision,
  nodeTypes,
  onSaved,
  onClose,
  leaveGuard,
}: {
  wf: Workflow;
  revision: Revision;
  nodeTypes: NodeType[];
  onSaved: () => void;
  onClose: () => void;
  leaveGuard?: RefObject<LeaveGuard | null>;
}) {
  const base = useMemo(() => {
    const g = toDraft(revision);
    const dx = Math.min(0, ...g.nodes.map((n) => n.x));
    const dy = Math.min(0, ...g.nodes.map((n) => n.y));
    if (!dx && !dy) return g;
    return {
      ...g,
      nodes: g.nodes.map((n) => ({
        ...n,
        x: n.x - dx + (dx ? 24 : 0),
        y: n.y - dy + (dy ? 24 : 0),
      })),
    };
  }, [revision]);

  const [graph, setGraph] = useState(base);
  const [past, setPast] = useState<Graph[]>([]);
  const [future, setFuture] = useState<Graph[]>([]);
  const graphRef = useRef(graph);
  graphRef.current = graph;

  const [revId, setRevId] = useState(revision.revision_id);
  const [savedImpact, setSavedImpact] = useState<EntryImpact[]>();
  const structure = useMemo(() => structureOf(graph), [graph]);
  const [baseline, setBaseline] = useState(() => JSON.stringify(base));
  const [baseStructure, setBaseStructure] = useState(() => structureOf(base));

  const preview = useCallback(
    () =>
      api.revisionImpact(wf.workflow_id, {
        expected_revision_id: revId,
        graph: graphRef.current,
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [wf.workflow_id, revId, structure],
  );

  const canvasRef = useRef<CanvasHandle>(null);
  const clipboardRef = useRef<{ nodes: DraftNode[]; edges: Edge[]; pasteCount: number } | null>(null);
  const [sel, setSel] = useState<Selection>();
  const [pendingRoute, setPendingRoute] = useState<{
    pos: { x: number; y: number };
    opts?: { connectFrom?: string; sourcePortId?: string; avoidOverlap?: boolean };
  } | null>(null);
  const [quickAdd, setQuickAdd] = useState<{
    screenX: number;
    screenY: number;
    worldPos?: { x: number; y: number };
    sourceId?: string;
    sourcePortId?: string;
  } | null>(null);
  const [contextMenu, setContextMenu] = useState<CanvasContextMenuEvent | null>(null);
  const [checked, setChecked] = useState<string>();
  const [addMenuOpen, setAddMenuOpen] = useState(false);
  const [pendingLeave, setPendingLeave] = useState<(() => void) | null>(null);
  const [pendingRuleDelete, setPendingRuleDelete] = useState<{
    nodeId: string;
    portId: string;
    ruleName: string;
  } | null>(null);
  const strategies = usePoll((s) => api.strategies(s), []);
  const units = usePoll((s) => api.units({ limit: 100 }, s), [], { topics: ["account"] });
  const formulas = usePoll((s) => api.formulas({ limit: 100 }, s), [], { topics: ["formulas"] });

  const overlay = useMemo(() => {
    const g = graphRef.current;
    const entries = g.nodes.filter((n) => n.config.kind === "trigger").map((n) => n.node_id);
    const reachable = reachableNodes(g, entries);
    const statuses = new Map<string, Overlay>();
    for (const node of g.nodes) {
      if (!reachable.has(node.node_id)) statuses.set(node.node_id, { label: "未参与运行", tone: "mute", quiet: true });
    }
    return statuses;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [structure]);

  const check = useAction(api.validateGraph);
  const save = useAction(api.saveRevision);

  const formulaDefinitions = formulas.data?.items;
  const catalog: Catalog = {
    strategies: strategies.data ?? [],
    units: units.data?.items ?? [],
    formulas: formulaDefinitions ?? [],
  };
  const kindName = (kind: string) => nodeTypes.find((t) => t.kind === kind)?.name ?? kind;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const issues = useMemo(() => validate(graphRef.current, formulaDefinitions), [structure, formulaDefinitions]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const warnings = useMemo(() => diagnoseGraph(graphRef.current), [structure]);
  const problem = (save.error ?? check.error)?.problem;
  const flagged = new Set(
    [
      ...issues.flatMap((i) => [i.entry_id, i.node_id, i.edge_id]),
      problem?.entry_id,
      problem?.node_id,
      problem?.edge_id,
    ].filter((x): x is string => !!x),
  );
  const json = JSON.stringify(graph);
  const dirty = json !== baseline;
  const releaseGuard = useUnsavedGuard(dirty, `工作流「${wf.name}」节点图`);
  const structuralDirty = structure !== baseStructure;
  const conflict = problem?.code === "revision_conflict";
  const canSave = !save.pending && dirty && issues.length === 0 && !conflict;

  const pushHistory = (prevGraph: Graph) => {
    setPast((p) => [...p.slice(-(MAX_HISTORY - 1)), prevGraph]);
    setFuture([]);
  };

  /** 结构性修改：记入撤销栈，并清掉过时的校验结论与后端问题。 */
  const update = (nextGraph: Graph) => {
    pushHistory(graphRef.current);
    setGraph(nextGraph);
    setChecked(undefined);
    check.reset();
    save.reset();
  };

  const undo = () => {
    if (past.length === 0) return;
    const previous = past[past.length - 1]!;
    setPast((p) => p.slice(0, -1));
    setFuture((f) => [graphRef.current, ...f.slice(0, MAX_HISTORY - 1)]);
    setGraph(previous);
    setChecked(undefined);
    check.reset();
    save.reset();
  };

  const redo = () => {
    if (future.length === 0) return;
    const next = future[0]!;
    setFuture((f) => f.slice(1));
    setPast((p) => [...p.slice(-(MAX_HISTORY - 1)), graphRef.current]);
    setGraph(next);
    setChecked(undefined);
    check.reset();
    save.reset();
  };

  const handleAutoLayout = () => {
    if (graph.nodes.length === 0) return;
    const next = autoLayoutGraph(graph);
    if (JSON.stringify(next) === json) return;
    pushHistory(graph);
    setGraph(next);
    toast.info("已按数据流向自动排版", "可按 Ctrl+Z 撤销恢复原位置");
  };

  const handleOptimizeWiring = () => {
    if (graph.nodes.length === 0) return;
    const res = optimizeGraphWiring(graph);
    if (!res.changed) {
      toast.info("当前连线已是最优", "未发现可合并的重复分支或可复用的筛选包含关系");
      return;
    }
    update(res.graph);
    setSel(undefined);
    const details: string[] = [];
    if (res.nodesRemoved > 0) details.push(`合并了 ${res.nodesRemoved} 个冗余节点`);
    if (res.sharedFiltersCreated > 0) details.push(`抽取了 ${res.sharedFiltersCreated} 个共享筛选`);
    if (res.conditionsReduced > 0) details.push(`减少 ${res.conditionsReduced} 条重复条件`);
    if (details.length === 0 && res.edgesChanged > 0) details.push(`优化了 ${res.edgesChanged} 条连线`);
    toast.success("已优化连线并自动排版", `${details.join(" · ")}，可按 Ctrl+Z 撤销`);
  };

  const summary = (id: string): string => {
    const c = graph.nodes.find((n) => n.node_id === id)?.config;
    return c ? nodeSummary(c, catalog) : "";
  };

  const createNodeAt = (
    kind: NodeKind,
    pos: { x: number; y: number },
    opts?: NonNullable<typeof pendingRoute>["opts"],
  ) => {
    if (kind === "route") {
      setPendingRoute({ pos, opts });
      return;
    }
    insertNode(defaultConfig(kind), pos, opts);
  };

  const insertNode = (
    config: NodeConfig,
    pos: { x: number; y: number },
    opts?: NonNullable<typeof pendingRoute>["opts"],
  ) => {
    const current = graphRef.current;
    const coord = opts?.avoidOverlap === false ? pos : placeNewNode(current.nodes, pos);
    const node: DraftNode = {
      node_id: newId("n"),
      x: coord.x,
      y: coord.y,
      enabled: true,
      config,
    };
    const next = { ...current, nodes: [...current.nodes, node], edges: [...current.edges] };
    if (opts?.connectFrom) {
      const source = current.nodes.find((n) => n.node_id === opts.connectFrom);
      const sourcePort = source
        ? (opts.sourcePortId ? findPort(source.config, opts.sourcePortId) : defaultOutputPort(source.config))
        : undefined;
      const targetPort = sourcePort ? defaultInputPort(current, node, sourcePort) : undefined;
      if (source && sourcePort && targetPort) {
        const verdict = canConnectPorts(
          next, source.node_id, sourcePort.port_id, node.node_id, targetPort.port_id, catalog.formulas,
        );
        if (!verdict.ok) {
          toast.error("无法建立连线", verdict.reason);
          return;
        }
        next.edges.push({
          kind: verdict.kind,
          edge_id: newId("e"),
          source_node_id: opts.connectFrom,
          source_port_id: sourcePort.port_id,
          target_node_id: node.node_id,
          target_port_id: targetPort.port_id,
        });
      }
    }
    update(next);
    setSel({ node: node.node_id });
  };

  /** 面板点击添加：若当前单选节点与新类型兼容，放在其右侧并自动连线；否则落在当前视口中心并避让重叠。 */
  const addNode = (kind: NodeKind) => {
    const current = graphRef.current;
    const activeId = sel && "node" in sel ? sel.node : undefined;
    const activeNode = activeId ? current.nodes.find((n) => n.node_id === activeId) : undefined;
    if (activeNode && connectionKind(activeNode.config.kind, kind)) {
      const pos = placeBranchChild(current, activeNode.node_id);
      createNodeAt(kind, pos, { connectFrom: activeNode.node_id, avoidOverlap: false });
      return;
    }
    const center = canvasRef.current?.getViewportCenter() ?? { x: 248, y: 48 };
    createNodeAt(kind, center);
  };

  const copyEntry = (node: DraftNode) => {
    if (node.config.kind !== "trigger") return;
    const copy = {
      ...node,
      node_id: newId("n"),
      x: node.x + 24,
      y: node.y + NODE_H + 20,
      config: { ...node.config, name: `${node.config.name} 副本` },
    };
    const starts = graph.edges
      .filter((e) => e.kind === "start" && e.source_node_id === node.node_id)
      .map((e) => ({ ...e, edge_id: newId("e"), source_node_id: copy.node_id }));
    update({ nodes: [...graph.nodes, copy], edges: [...graph.edges, ...starts] });
    setSel({ node: copy.node_id });
    toast.info("已复制触发入口", copy.config.name);
  };

  const copyNodesToClipboard = (ids: string[]) => {
    const current = graphRef.current;
    const picked = new Set(ids);
    const pickedNodes = current.nodes.filter((n) => picked.has(n.node_id));
    if (!pickedNodes.length) return;
    const pickedEdges = current.edges.filter(
      (e) => picked.has(e.source_node_id) && picked.has(e.target_node_id),
    );
    clipboardRef.current = {
      nodes: structuredClone(pickedNodes),
      edges: structuredClone(pickedEdges),
      pasteCount: 0,
    };
    toast.info(
      pickedNodes.length > 1 ? `已复制 ${pickedNodes.length} 个节点` : `已复制「${kindName(pickedNodes[0]!.config.kind)}」`,
      pickedEdges.length > 0 ? `含 ${pickedEdges.length} 条内部连线，按 Ctrl+V 粘贴` : "按 Ctrl+V 粘贴",
    );
  };

  const pasteClipboard = (targetWorld?: { x: number; y: number }) => {
    const clip = clipboardRef.current;
    if (!clip || !clip.nodes.length) return;
    const current = graphRef.current;
    clip.pasteCount += 1;

    // 优先粘贴到显式位置（右键）或当前光标所在的画布世界坐标；光标不在画布内时退回到视口中心。
    const anchor =
      targetWorld ??
      canvasRef.current?.getPointerWorldPos() ??
      (() => {
        const c = canvasRef.current?.getViewportCenter() ?? { x: 248, y: 48 };
        return { x: c.x + NODE_W / 2, y: c.y + NODE_H / 2 };
      })();

    const minX = Math.min(...clip.nodes.map((n) => n.x));
    const maxX = Math.max(...clip.nodes.map((n) => n.x + NODE_W));
    const minY = Math.min(...clip.nodes.map((n) => n.y));
    const maxY = Math.max(...clip.nodes.map((n) => n.y + NODE_H));
    const boxCenterX = (minX + maxX) / 2;
    const boxCenterY = (minY + maxY) / 2;

    let dx = anchor.x - boxCenterX;
    let dy = anchor.y - boxCenterY;

    // 连续在同一位置粘贴时，若与现有节点几乎完全重合则自动向右下错位避让。
    const overlapsExisting = (ox: number, oy: number) =>
      clip.nodes.some((cn) =>
        current.nodes.some(
          (en) => Math.abs(en.x - (cn.x + ox)) < 16 && Math.abs(en.y - (cn.y + oy)) < 16,
        ),
      );
    let guard = 0;
    while (overlapsExisting(dx, dy) && guard < 20) {
      dx += 24;
      dy += 24;
      guard++;
    }

    const synthetic: Graph = {
      nodes: [...current.nodes, ...clip.nodes.map((n) => ({ ...n, node_id: `__clip_${n.node_id}` }))],
      edges: [
        ...current.edges,
        ...clip.edges.map((e) => ({
          ...e,
          edge_id: `__clip_${e.edge_id}`,
          source_node_id: `__clip_${e.source_node_id}`,
          target_node_id: `__clip_${e.target_node_id}`,
        })),
      ],
    };
    const clipIds = clip.nodes.map((n) => `__clip_${n.node_id}`);
    const { graph: withClones, newIds } = cloneSubgraph(synthetic, clipIds, { dx, dy });
    const addedNodes = withClones.nodes.filter((n) => newIds.includes(n.node_id));
    const addedEdges = withClones.edges.filter(
      (e) => newIds.includes(e.source_node_id) && newIds.includes(e.target_node_id),
    );
    update({
      ...current,
      nodes: [...current.nodes, ...addedNodes],
      edges: [...current.edges, ...addedEdges],
    });
    setSel(normalizeNodeSelection(newIds));
  };

  const duplicateNodes = (ids: string[]) => {
    if (!ids.length) return;
    const current = graphRef.current;
    const picked = current.nodes.filter((n) => ids.includes(n.node_id));
    if (!picked.length) return;
    const minY = Math.min(...picked.map((n) => n.y));
    const maxY = Math.max(...picked.map((n) => n.y));
    const dy = maxY - minY + 88;
    const { graph: next, newIds } = cloneSubgraph(current, ids, { dx: 0, dy });
    update(next);
    setSel(normalizeNodeSelection(newIds));
    toast.info(newIds.length > 1 ? `已克隆 ${newIds.length} 个节点` : "已克隆节点");
  };

  const selectDownstreamBranch = (nodeId: string) => {
    const ids = downstreamNodes(graphRef.current, nodeId);
    if (!ids.length) return;
    setSel(normalizeNodeSelection(ids));
    toast.info(`已选中下游分支（${ids.length} 个节点）`, "可整体拖动、Ctrl+D 克隆或 Delete 删除");
  };

  const cloneDownstreamBranch = (nodeId: string) => {
    const current = graphRef.current;
    const ids = downstreamNodes(current, nodeId);
    if (!ids.length) return;
    const picked = current.nodes.filter((n) => ids.includes(n.node_id));
    const minY = Math.min(...picked.map((n) => n.y));
    const maxY = Math.max(...picked.map((n) => n.y));
    const dy = maxY - minY + 88;
    const { graph: next, newIds } = cloneSubgraph(current, ids, { dx: 0, dy }, { connectParentsOf: nodeId });
    update(next);
    setSel(normalizeNodeSelection(newIds));
    toast.info(`已克隆新分支（${newIds.length} 个节点）`, "已自动连接到原上游端口");
  };

  const moveNodes = (moves: Array<{ id: string; x: number; y: number }>) => {
    const current = graphRef.current;
    const patch = new Map(moves.map((m) => [m.id, m]));
    let changed = false;
    const nextNodes = current.nodes.map((n) => {
      const m = patch.get(n.node_id);
      if (!m || (n.x === m.x && n.y === m.y)) return n;
      changed = true;
      return { ...n, x: m.x, y: m.y };
    });
    if (!changed) return;
    pushHistory(current);
    setGraph({ ...current, nodes: nextNodes });
  };

  const connect = (
    sourceNodeId: string,
    sourcePortId: string,
    targetNodeId: string,
    targetPortId: string,
  ) => {
    const current = graphRef.current;
    const verdict = canConnectPorts(
      current,
      sourceNodeId,
      sourcePortId,
      targetNodeId,
      targetPortId,
      catalog.formulas,
    );
    if (!verdict.ok) {
      toast.error("无法建立连线", verdict.reason);
      return;
    }
    const edge: Edge = {
      kind: verdict.kind,
      edge_id: newId("e"),
      source_node_id: sourceNodeId,
      source_port_id: sourcePortId,
      target_node_id: targetNodeId,
      target_port_id: targetPortId,
    };
    update({ ...current, edges: [...current.edges, edge] });
    setSel({ edge: edge.edge_id });
  };

  const putNode = (id: string, patch: { config?: NodeConfig; enabled?: boolean }) => {
    const prev = graph.nodes.find((n) => n.node_id === id);
    if (
      patch.config?.kind === "route" &&
      !patch.config.show_incomputable &&
      graph.edges.some(
        (e) =>
          e.kind === "data" &&
          e.source_node_id === id &&
          e.source_port_id === ROUTE_INCOMPUTABLE_PORT_ID,
      )
    ) {
      toast.error("无法隐藏出口", "已连接的「不可计算」出口不可隐藏");
      return;
    }
    let nextEdges = graph.edges;
    if (prev && prev.config.kind === "set" && patch.config?.kind === "set" && prev.config.operation !== patch.config.operation) {
      const toDiff = patch.config.operation === "difference";
      const fromDiff = prev.config.operation === "difference";
      if (toDiff && !fromDiff) {
        let assignedMinuend = false;
        nextEdges = graph.edges.map((e) => {
          if (e.target_node_id !== id || e.kind !== "data") return e;
          const target_port_id = assignedMinuend ? "subtrahend" : "minuend";
          assignedMinuend = true;
          return { ...e, target_port_id };
        });
      } else if (!toDiff && fromDiff) {
        const seen = new Set<string>();
        nextEdges = [];
        for (const e of graph.edges) {
          if (e.target_node_id !== id || e.kind !== "data") {
            nextEdges.push(e);
            continue;
          }
          const key = `${e.source_node_id}\0${e.source_port_id}`;
          if (seen.has(key)) continue;
          seen.add(key);
          nextEdges.push({ ...e, target_port_id: "in" });
        }
      }
    }
    update({
      ...graph,
      nodes: graph.nodes.map((n) => (n.node_id === id ? { ...n, ...patch } : n)),
      edges: nextEdges,
    });
  };

  const handleAddRouteRule = (nodeId: string) => {
    const target = graph.nodes.find((n) => n.node_id === nodeId);
    if (!target || target.config.kind !== "route") return;
    const { config: nextConfig, portId } = addRouteRule(target.config, catalog.formulas);
    putNode(nodeId, { config: nextConfig });
    setSel({ node: nodeId, portId });
  };

  const handleReorderRouteRules = (nodeId: string, fromIndex: number, toIndex: number) => {
    const target = graph.nodes.find((n) => n.node_id === nodeId);
    if (!target || target.config.kind !== "route") return;
    const nextConfig = reorderRouteRules(target.config, fromIndex, toIndex);
    if (nextConfig !== target.config) {
      putNode(nodeId, { config: nextConfig });
    }
  };

  const handleRenameRouteRule = (nodeId: string, portId: string, name: string) => {
    const target = graph.nodes.find((n) => n.node_id === nodeId);
    if (!target || target.config.kind !== "route") return;
    const result = renameRouteRule(target.config, portId, name);
    if (!result.ok) {
      toast.error("无法重命名规则", result.error);
      return;
    }
    putNode(nodeId, { config: result.config });
  };

  const handleRequestDeleteRule = (nodeId: string, portId: string) => {
    const target = graph.nodes.find((n) => n.node_id === nodeId);
    if (!target || target.config.kind !== "route") return;
    if (target.config.rules.length <= 1) return;
    const rule = target.config.rules.find((r) => r.port_id === portId);
    if (!rule) return;
    const impact = connectedRuleImpact(graph, nodeId, portId);
    if (impact.edges.length > 0) {
      setPendingRuleDelete({ nodeId, portId, ruleName: rule.name });
      return;
    }
    const next = removeRouteRule(graph, nodeId, portId);
    if (!next) return;
    update(next);
    const remaining = target.config.rules.find((r) => r.port_id !== portId);
    if (sel && "node" in sel && sel.node === nodeId && sel.portId === portId) {
      setSel(remaining ? { node: nodeId, portId: remaining.port_id } : { node: nodeId });
    }
  };

  const handleDeleteEdge = (edgeId: string) => {
    update(removeEdge(graphRef.current, edgeId));
    setSel((prev) => (prev && "edge" in prev && prev.edge === edgeId ? undefined : prev));
  };

  const removeSelected = () => {
    if (!sel) return;
    if ("edge" in sel) {
      handleDeleteEdge(sel.edge);
      return;
    }
    update(removeNodes(graph, selectedNodeIds(sel)));
    setSel(undefined);
  };

  const runCheck = async () => {
    const res = await check.run(wf.workflow_id, graph);
    if (res) {
      setChecked(structure);
      const warnCount = res.warnings?.length ?? 0;
      toast.success(
        "后端校验通过",
        `${graph.nodes.length} 个节点 · ${graph.edges.length} 条连线${warnCount > 0 ? ` · ${warnCount} 项规则警告` : ""}`,
      );
    }
  };

  const runSave = async () => {
    if (!canSave) return;
    const saved = await save.run(wf.workflow_id, {
      expected_revision_id: revId,
      graph,
    });
    if (!saved) return;
    setRevId(saved.revision_id);
    setSavedImpact(saved.affected_entries);
    setBaseline(json);
    setBaseStructure(structure);
    setChecked(structure);
    setPast([]);
    setFuture([]);
    onSaved();
    toast.success(
      "已保存为新修订",
      `${shortId(saved.revision_id, "r-")} · ${summarizeEntryImpact(saved.affected_entries)}`,
    );
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (pendingRoute) return;
      const t = e.target as HTMLElement | null;
      const inField = Boolean(
        t && (["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName) || t.isContentEditable),
      );
      const mod = e.ctrlKey || e.metaKey;

      const key = e.key.toLowerCase();

      if (mod && key === "s") {
        e.preventDefault();
        void runSave();
        return;
      }
      if (inField) return;

      if (e.key === "Escape") {
        if (addMenuOpen || quickAdd || contextMenu) {
          setAddMenuOpen(false);
          setQuickAdd(null);
          setContextMenu(null);
        } else if (sel) {
          setSel(undefined);
        }
        return;
      }

      if (mod && key === "z") {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
        return;
      }
      if (mod && key === "y") {
        e.preventDefault();
        redo();
        return;
      }
      if (mod && key === "a") {
        e.preventDefault();
        setSel(normalizeNodeSelection(graphRef.current.nodes.map((n) => n.node_id)));
        return;
      }
      if (mod && key === "c") {
        const ids = selectedNodeIds(sel);
        if (ids.length) {
          e.preventDefault();
          copyNodesToClipboard(ids);
        }
        return;
      }
      if (mod && key === "v") {
        if (clipboardRef.current?.nodes.length) {
          e.preventDefault();
          pasteClipboard();
        }
        return;
      }
      if (mod && key === "d") {
        const ids = selectedNodeIds(sel);
        if (ids.length) {
          e.preventDefault();
          duplicateNodes(ids);
        }
        return;
      }
      if (!mod && !e.altKey && key === "f") {
        e.preventDefault();
        canvasRef.current?.fit();
        return;
      }
      if (e.key === "Delete" || e.key === "Backspace") {
        if (sel) {
          e.preventDefault();
          removeSelected();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const requestLeave: LeaveGuard = (proceed) => {
    if (!dirty) {
      proceed();
      return;
    }
    setPendingLeave(() => proceed);
  };
  const close = () => requestLeave(onClose);
  useEffect(() => {
    if (!leaveGuard) return;
    leaveGuard.current = requestLeave;
    return () => {
      leaveGuard.current = null;
    };
  });

  const selectedIds = selectedNodeIds(sel);
  const node = sel && "node" in sel ? graph.nodes.find((n) => n.node_id === sel.node) : undefined;

  // 点击浮层外部时关闭添加节点下拉、快捷添加菜单与右键菜单。
  useEffect(() => {
    if (!addMenuOpen && !quickAdd && !contextMenu) return;
    const closeMenus = (e: MouseEvent) => {
      if ((e.target as HTMLElement | null)?.closest("[data-editor-popover]")) return;
      setAddMenuOpen(false);
      setQuickAdd(null);
      setContextMenu(null);
    };
    window.addEventListener("pointerdown", closeMenus);
    return () => window.removeEventListener("pointerdown", closeMenus);
  }, [addMenuOpen, contextMenu, quickAdd]);

  const quickAddSource = quickAdd?.sourceId
    ? graph.nodes.find((n) => n.node_id === quickAdd.sourceId)
    : undefined;
  const quickAddTypes = quickAddSource
    ? nodeTypes.filter((t) => Boolean(connectionKind(quickAddSource.config.kind, t.kind as NodeKind)))
    : nodeTypes;
  const label = (id: string) => {
    const n = graph.nodes.find((x) => x.node_id === id);
    return n ? `${kindName(n.config.kind)} · ${summary(id)}` : id;
  };

  const groups = (
    [
      ["入口", (k: NodeKind) => k === "trigger"],
      ["起点", (k: NodeKind) => isStart(k)],
      ["处理", (k: NodeKind) => k !== "trigger" && !isStart(k) && !isTerminal(k)],
      ["下单", (k: NodeKind) => isTerminal(k)],
    ] as const
  )
    .map(([group, match]) => ({ group, types: nodeTypes.filter((t) => match(t.kind as NodeKind)) }))
    .filter((g) => g.types.length);
  const nodeIssues = node ? issues.filter((i) => i.node_id === node.node_id) : [];

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex h-[48px] flex-none items-center gap-x-2 overflow-x-auto border-b border-border bg-card px-4 whitespace-nowrap [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        <Button size="sm" variant="ghost" onClick={close} className="-ml-1.5 text-foreground">
          <ArrowLeft />
          返回运行
        </Button>
        <span className="h-4 w-px flex-none bg-border-soft" aria-hidden />
        <div className="flex min-w-0 items-center gap-2">
          <span className="max-w-[180px] truncate text-[13px] font-semibold text-foreground">{wf.name}</span>
          <Tip content={`当前底稿修订：${revId}`}>
            <span className="hidden font-mono text-2xs text-faint xl:inline">
              底稿 {shortId(revId, "r-")} · {graph.nodes.length} 节点 · {graph.edges.length} 连线
            </span>
          </Tip>
          {dirty && (
            <Badge tone="warn" dot>
              未保存
            </Badge>
          )}
        </div>

        <div className="ml-1 flex flex-none items-center gap-0.5 border-l border-border-soft pl-2">
          <Tip content="撤销（Ctrl+Z）">
            <Button
              size="icon"
              variant="ghost"
              aria-label="撤销"
              disabled={past.length === 0}
              onClick={undo}
            >
              <Undo2 />
            </Button>
          </Tip>
          <Tip content="重做（Ctrl+Y）">
            <Button
              size="icon"
              variant="ghost"
              aria-label="重做"
              disabled={future.length === 0}
              onClick={redo}
            >
              <Redo2 />
            </Button>
          </Tip>
          <Tip content="按拓扑数据流向自动分层对齐节点">
            <Button
              size="sm"
              variant="ghost"
              disabled={graph.nodes.length === 0}
              onClick={handleAutoLayout}
            >
              <LayoutGrid />
              自动排版
            </Button>
          </Tip>
          <Tip content="合并重复前置分支并按筛选条件包含关系自动优化连线，同时重新排版（可 Ctrl+Z 撤销）">
            <Button
              size="sm"
              variant="ghost"
              disabled={graph.nodes.length === 0}
              onClick={handleOptimizeWiring}
            >
              <GitMerge />
              优化连线
            </Button>
          </Tip>
        </div>

        <div className="ml-auto flex flex-none items-center gap-1.5">
          {issues.length ? (
            <Badge tone="fail">{issues.length} 个问题</Badge>
          ) : problem ? (
            <Badge tone="fail">后端未通过</Badge>
          ) : checked === structure ? (
            <span className="inline-flex items-center gap-1 px-1.5 text-2xs font-medium text-ok-fg">
              <Check aria-hidden className="size-3" />
              后端校验通过
            </span>
          ) : null}
          {warnings.length > 0 && <Badge tone="warn">{warnings.length} 项警告</Badge>}
          <EntryImpactPopover
            load={structuralDirty && issues.length === 0 ? preview : undefined}
            savedEntries={!dirty ? savedImpact : undefined}
          />
          <Popover>
            <Tip content="编排指南">
              <PopoverTrigger asChild>
                <Button size="icon" variant="ghost" aria-label="编排指南">
                  <CircleHelp />
                </Button>
              </PopoverTrigger>
            </Tip>
            <PopoverContent align="end" className="w-80 p-4">
              <h3 className="text-xs font-semibold">快速编排步骤</h3>
              <p className="mt-1 text-xs leading-relaxed text-faint">
                点击画布上的任意节点即可在右侧打开属性检查器；悬停或选中连线可点击删除按钮、右键或按 Delete 删除。
              </p>
              <ol className="mt-3 flex flex-col gap-2 text-xs text-body">
                {[
                  "点击左上角「添加节点」添加「触发入口」，设置调度与时限",
                  "从入口右侧端口拖线到来源或持仓，建立启动连线",
                  "依次连接筛选、集合、排序、截取等处理节点",
                  "可点击「自动排版」一键对齐，Ctrl+S 保存为新修订",
                ].map((step, i) => (
                  <li key={step} className="flex gap-2">
                    <span className="grid size-5 flex-none place-items-center rounded-full bg-muted font-mono text-2xs text-muted-foreground">
                      {i + 1}
                    </span>
                    <span className="leading-5">{step}</span>
                  </li>
                ))}
              </ol>
            </PopoverContent>
          </Popover>
          <span className="mx-0.5 h-4 w-px bg-border-soft" aria-hidden />
          <Button
            size="sm"
            variant="secondary"
            disabled={issues.length > 0}
            pending={check.pending}
            pendingText="校验中…"
            onClick={() => void runCheck()}
          >
            {!check.pending && <ShieldCheck />}
            后端校验
          </Button>
          <Tip content="保存为新修订（Ctrl+S）">
            <Button
              size="sm"
              variant="primary"
              disabled={!canSave}
              pending={save.pending}
              pendingText="保存中…"
              onClick={() => void runSave()}
            >
              {!save.pending && <Save />}
              保存为新修订
            </Button>
          </Tip>
        </div>
      </header>

      <div className="flex min-h-[440px] flex-1 overflow-hidden">
        <div className="relative min-h-0 min-w-0 flex-1 overflow-hidden">
          <Canvas
            ref={canvasRef}
            graph={graph}
            kindName={kindName}
            summary={summary}
            selection={sel}
            flagged={flagged}
            overlay={overlay}
            formulas={catalog.formulas}
            onAddRouteRule={handleAddRouteRule}
            onReorderRouteRules={handleReorderRouteRules}
            onRenameRouteRule={handleRenameRouteRule}
            onSelect={(next) => {
              setSel(next);
              setAddMenuOpen(false);
              setQuickAdd(null);
              setContextMenu(null);
            }}
            onMoveNodes={moveNodes}
            onConnect={connect}
            onDeleteEdge={handleDeleteEdge}
            onDropLink={(sourceId, worldPos, screenPos, sourcePortId) => {
              setAddMenuOpen(false);
              setContextMenu(null);
              setQuickAdd({
                sourceId,
                sourcePortId,
                worldPos,
                screenX: screenPos.x,
                screenY: screenPos.y,
              });
            }}
            onQuickAddFrom={(sourceId, screenPos, sourcePortId) => {
              setAddMenuOpen(false);
              setContextMenu(null);
              setQuickAdd({
                sourceId,
                sourcePortId,
                screenX: screenPos.x,
                screenY: screenPos.y,
              });
            }}
            onQuickAddAt={(worldPos, screenPos) => {
              setAddMenuOpen(false);
              setContextMenu(null);
              setQuickAdd({
                worldPos,
                screenX: screenPos.x,
                screenY: screenPos.y,
              });
            }}
            onDropNodeKind={(kind, worldPos) => {
              setAddMenuOpen(false);
              createNodeAt(kind, worldPos, { avoidOverlap: false });
            }}
            onContextMenu={(ev) => {
              setAddMenuOpen(false);
              setQuickAdd(null);
              setContextMenu(ev);
            }}
          />

          {selectedIds.length > 1 && (
            <div
              data-canvas-ui
              className="absolute top-3 left-1/2 z-20 flex -translate-x-1/2 items-center gap-1 rounded-lg border border-border bg-card/95 px-2.5 py-1 shadow-control backdrop-blur-xs"
            >
              <span className="px-1 text-2xs font-medium text-foreground">
                已选 {selectedIds.length} 个节点
              </span>
              <span className="h-3.5 w-px bg-border-soft" aria-hidden />
              <Button
                size="sm"
                variant="ghost"
                className="h-6 px-2 text-2xs"
                onClick={() => duplicateNodes(selectedIds)}
              >
                <Copy className="size-3" />
                克隆
              </Button>
              <Button
                size="sm"
                variant="ghost"
                className="h-6 px-2 text-2xs hover:text-fail-fg"
                onClick={removeSelected}
              >
                <Trash2 className="size-3" />
                删除
              </Button>
              <button
                type="button"
                aria-label="取消多选"
                className="grid size-6 place-items-center rounded-md text-faint hover:bg-accent hover:text-foreground"
                onClick={() => setSel(undefined)}
              >
                <X className="size-3" />
              </button>
            </div>
          )}

          <div
            data-canvas-ui
            data-editor-popover
            className="absolute top-3 left-3 z-20 flex flex-col items-start"
            onPointerDown={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              aria-haspopup="menu"
              aria-expanded={addMenuOpen}
              onClick={() => {
                setQuickAdd(null);
                setContextMenu(null);
                setAddMenuOpen((open) => !open);
              }}
              className={cn(
                "inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-full border border-border bg-card/95 px-3 text-xs font-medium text-foreground shadow-control backdrop-blur-xs transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                addMenuOpen && "bg-muted",
              )}
            >
              <Plus aria-hidden className="size-3.5 text-muted-foreground" />
              <span>添加节点</span>
              <ChevronDown
                aria-hidden
                className={cn("size-3.5 text-faint transition-transform", addMenuOpen && "rotate-180")}
              />
            </button>
            {addMenuOpen && (
              <div
                role="menu"
                aria-label="添加节点"
                className="mt-1.5 flex max-h-[min(420px,calc(100vh-140px))] w-48 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-popover"
              >
                <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto p-1.5">
                  {groups.map(({ group, types }) => (
                    <div key={group} className="flex flex-col gap-0.5">
                      <div className="px-2 pt-1 pb-0.5 text-2xs font-medium tracking-[.06em] text-faint">
                        {group}
                      </div>
                      {types.map((t) => (
                        <button
                          key={t.kind}
                          type="button"
                          role="menuitem"
                          draggable
                          onDragStart={(e) => {
                            e.dataTransfer.setData(NODE_DRAG_MIME, t.kind);
                            e.dataTransfer.effectAllowed = "copy";
                          }}
                          onDragEnd={() => setAddMenuOpen(false)}
                          onClick={() => {
                            addNode(t.kind as NodeKind);
                            setAddMenuOpen(false);
                          }}
                          className="group flex h-8 cursor-pointer items-center gap-2 rounded-lg px-2 text-left text-xs text-body transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                        >
                          <KindIcon kind={t.kind} className="size-5" />
                          <span className="min-w-0 flex-1 truncate">{t.name}</span>
                        </button>
                      ))}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>

        {node && (
          <aside
            aria-label="检查器"
            className="flex w-[384px] flex-none flex-col overflow-hidden border-l border-border-soft bg-background"
          >
            <div className="flex min-w-0 flex-none items-center gap-2.5 border-b border-border-soft bg-inset px-4 py-3">
              <KindIcon kind={node.config.kind} className="size-8 rounded-lg" />
              <div className="min-w-0 flex-1">
                <h3 className="text-sm font-semibold whitespace-nowrap">{kindName(node.config.kind)}</h3>
                <Tip content={`节点标识：${node.node_id}`}>
                  <p className="mt-0.5 truncate font-mono text-2xs text-faint">
                    {shortId(node.node_id.replace(/^n_/, ""), "n-")}
                    {node.config.kind !== "trigger" && ` · ${node.enabled ? "已启用" : "已停用"}`}
                  </p>
                </Tip>
              </div>
              {node.config.kind !== "trigger" && (
                <Tip content="停用的节点在轮次中记为已停用">
                  <span className="inline-flex shrink-0 items-center">
                    <Switch
                      size="sm"
                      aria-label="启用节点"
                      checked={node.enabled}
                      onCheckedChange={(checked) => putNode(node.node_id, { enabled: checked })}
                    />
                  </span>
                </Tip>
              )}
              <Tip content="删除节点（Delete / Backspace）">
                <Button
                  size="sm"
                  variant="ghost"
                  className="shrink-0 px-1.5 hover:text-fail-fg"
                  aria-label="删除节点"
                  onClick={removeSelected}
                >
                  <Trash2 />
                </Button>
              </Tip>
              <Tip content="关闭检查器">
                <button
                  type="button"
                  aria-label="关闭检查器"
                  onClick={() => setSel(undefined)}
                  className="grid size-7 shrink-0 place-items-center rounded-md text-faint hover:bg-overlay/[.05] hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              </Tip>
            </div>
            <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-4 py-3.5">
              {!node.enabled && (
                <Banner tone="mute" variant="inline">
                  当前节点已停用，轮次执行时不会参与计算。
                </Banner>
              )}
              {nodeIssues.length > 0 && (
                <Banner tone="fail" variant="inline" icon={false} className="block rounded-xl px-3 py-2.5">
                  <p className="mb-1 flex items-center gap-1.5 text-2xs font-semibold text-fail-fg">
                    <CircleExclamationPoint aria-hidden className="size-3.5" />
                    需修正 {nodeIssues.length} 项配置问题
                  </p>
                  <ul className="list-disc space-y-0.5 pl-4">
                    {nodeIssues.map((i, k) => (
                      <li key={k} className="text-2xs text-fail-fg">
                        {i.message}
                      </li>
                    ))}
                  </ul>
                </Banner>
              )}
              {node.config.kind === "trigger" && (
                <div className="flex items-center justify-between rounded-lg border border-border-soft bg-inset/60 px-3 py-2">
                  <span className="text-2xs text-muted-foreground">快捷复用入口与启动连线</span>
                  <Button size="sm" variant="secondary" className="h-6 px-2" onClick={() => copyEntry(node)}>
                    <Copy />
                    复制入口
                  </Button>
                </div>
              )}
              <NodeForm
                key={node.node_id}
                config={node.config}
                catalog={catalog}
                inputs={graph.edges
                  .filter((e) => e.target_node_id === node.node_id)
                  .map((e) => {
                    const srcNode = graph.nodes.find((n) => n.node_id === e.source_node_id);
                    const srcPort = srcNode ? findPort(srcNode.config, e.source_port_id) : undefined;
                    const tgtPort = findPort(node.config, e.target_port_id);
                    return {
                      edgeId: e.edge_id,
                      sourceNodeId: e.source_node_id,
                      sourcePortId: e.source_port_id,
                      targetPortId: e.target_port_id,
                      label: srcPort ? `${label(e.source_node_id)} · ${srcPort.label}` : label(e.source_node_id),
                      targetPortLabel: tgtPort?.label ?? e.target_port_id,
                    };
                  })}
                connectedOutputPorts={
                  new Set(
                    graph.edges
                      .filter((e) => e.source_node_id === node.node_id)
                      .map((e) => e.source_port_id),
                  )
                }
                onChange={(config) => putNode(node.node_id, { config })}
                routeContext={
                  node.config.kind === "route"
                    ? {
                        focusedPortId:
                          sel && "node" in sel && sel.node === node.node_id ? sel.portId : undefined,
                        onFocusPort: (portId) => setSel({ node: node.node_id, portId }),
                        outgoingCountByPort: (() => {
                          const counts = new Map<string, number>();
                          for (const e of graph.edges) {
                            if (e.source_node_id === node.node_id) {
                              counts.set(e.source_port_id, (counts.get(e.source_port_id) ?? 0) + 1);
                            }
                          }
                          return counts;
                        })(),
                        onDeleteRule: (portId) => handleRequestDeleteRule(node.node_id, portId),
                        ...routeInputCapabilities(graph, node.node_id),
                      }
                    : undefined
                }
              />
            </div>
          </aside>
        )}
      </div>

      {(issues.length > 0 || problem) && (
        <section
          aria-label="校验问题"
          className="flex max-h-40 flex-none flex-col border-t border-destructive/25 bg-card shadow-danger-panel"
        >
          <h3 className="flex flex-none items-center gap-2 border-b border-border-soft bg-destructive/[.06] px-5 py-2 text-2xs font-semibold text-fail-fg">
            <CircleExclamationPoint aria-hidden className="size-3.5" />
            校验问题 {issues.length + (problem ? 1 : 0)}
            <span className="font-normal text-muted-foreground">点问题定位到对应节点或连线</span>
          </h3>
          <ul className="flex min-h-0 flex-col gap-1 overflow-y-auto px-5 py-2">
            {problem && (
              <li className="text-2xs text-fail-fg">
                {conflict ? (
                  `预期修订 ${revId}，当前修订 ${problem.current_revision_id}。关闭编辑器载入最新修订后再改。`
                ) : (
                  <button
                    type="button"
                    className={cn(
                      "text-left text-2xs text-fail-fg",
                      (problem.node_id || problem.edge_id) && "hover:underline",
                    )}
                    onClick={() => {
                      if (problem.node_id) {
                        setSel(
                          problem.port_id
                            ? { node: problem.node_id, portId: problem.port_id }
                            : { node: problem.node_id },
                        );
                        canvasRef.current?.focusNode(problem.node_id);
                      } else if (problem.edge_id) {
                        setSel({ edge: problem.edge_id });
                      }
                    }}
                  >
                    后端：{problem.message}
                    {problem.port_id && (
                      <span className="ml-1.5 font-mono text-faint">端口 {problem.port_id}</span>
                    )}
                    {problem.field && <span className="ml-1.5 font-mono text-faint">{problem.field}</span>}
                  </button>
                )}
              </li>
            )}
            {issues.map((i, k) => {
              const targetNode = i.node_id ? graph.nodes.find((n) => n.node_id === i.node_id) : undefined;
              const targetPort =
                targetNode && i.port_id ? findPort(targetNode.config, i.port_id) : undefined;
              const prefix = i.node_id
                ? targetPort
                  ? `${label(i.node_id)} · ${targetPort.label}：`
                  : `${label(i.node_id)}：`
                : i.edge_id
                  ? "连线："
                  : "";
              return (
                <li key={k}>
                  <button
                    type="button"
                    className={cn("text-left text-2xs text-fail-fg", (i.node_id || i.edge_id) && "hover:underline")}
                    onClick={() => {
                      if (i.node_id) {
                        setSel(i.port_id ? { node: i.node_id, portId: i.port_id } : { node: i.node_id });
                        canvasRef.current?.focusNode(i.node_id);
                      } else if (i.edge_id) {
                        setSel({ edge: i.edge_id });
                      }
                    }}
                  >
                    {prefix}
                    {i.message}
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {quickAdd && (
        <div
          data-editor-popover
          role="menu"
          aria-label="快捷添加节点"
          style={{
            left: Math.max(8, Math.min(quickAdd.screenX, (typeof window !== "undefined" ? window.innerWidth : 1200) - 216)),
            top: Math.max(8, Math.min(quickAdd.screenY, (typeof window !== "undefined" ? window.innerHeight : 800) - 300)),
          }}
          className="fixed z-50 flex max-h-72 w-52 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-popover"
        >
          <div className="border-b border-border-soft bg-inset px-3 py-1.5 text-2xs font-semibold text-muted-foreground">
            {quickAddSource ? `连接到「${kindName(quickAddSource.config.kind)}」下游` : "在此添加节点"}
          </div>
          <div className="flex flex-col gap-0.5 overflow-y-auto p-1.5">
            {quickAddTypes.map((t) => (
              <button
                key={t.kind}
                type="button"
                role="menuitem"
                className="flex h-8 items-center gap-2 rounded-lg px-2 text-left text-xs text-body transition-colors hover:bg-muted"
                onClick={() => {
                  const kind = t.kind as NodeKind;
                  if (quickAdd.sourceId) {
                    const pos = quickAdd.worldPos ?? placeBranchChild(graphRef.current, quickAdd.sourceId);
                    createNodeAt(kind, pos, {
                      connectFrom: quickAdd.sourceId,
                      sourcePortId: quickAdd.sourcePortId,
                      avoidOverlap: false,
                    });
                  } else {
                    const pos = quickAdd.worldPos ?? canvasRef.current?.getViewportCenter() ?? { x: 248, y: 48 };
                    createNodeAt(kind, pos, { avoidOverlap: false });
                  }
                  setQuickAdd(null);
                }}
              >
                <KindIcon kind={t.kind} className="size-5" />
                <span className="truncate">{t.name}</span>
              </button>
            ))}
            {quickAddTypes.length === 0 && (
              <p className="px-2 py-2 text-2xs text-faint">该节点没有可用的下游类型</p>
            )}
          </div>
        </div>
      )}

      {contextMenu && (
        <div
          data-editor-popover
          role="menu"
          aria-label="画布快捷菜单"
          style={{
            left: Math.max(8, Math.min(contextMenu.clientX, (typeof window !== "undefined" ? window.innerWidth : 1200) - 208)),
            top: Math.max(8, Math.min(contextMenu.clientY, (typeof window !== "undefined" ? window.innerHeight : 800) - 240)),
          }}
          className="fixed z-50 flex w-48 flex-col gap-0.5 rounded-xl border border-border bg-card p-1.5 shadow-popover"
        >
          {contextMenu.kind === "node" ? (
            <>
              <button
                type="button"
                role="menuitem"
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-body hover:bg-muted"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  copyNodesToClipboard(ids);
                  setContextMenu(null);
                }}
              >
                <Copy className="size-3.5 text-muted-foreground" />
                <span className="flex-1">复制</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+C</span>
              </button>
              <button
                type="button"
                role="menuitem"
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-body hover:bg-muted"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  duplicateNodes(ids);
                  setContextMenu(null);
                }}
              >
                <Copy className="size-3.5 text-muted-foreground" />
                <span className="flex-1">克隆</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+D</span>
              </button>
              <div className="my-0.5 h-px bg-border-soft" />
              <button
                type="button"
                role="menuitem"
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-body hover:bg-muted"
                onClick={() => {
                  selectDownstreamBranch(contextMenu.nodeId);
                  setContextMenu(null);
                }}
              >
                <Network className="size-3.5 text-muted-foreground" />
                <span>选中下游分支</span>
              </button>
              <button
                type="button"
                role="menuitem"
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-body hover:bg-muted"
                onClick={() => {
                  cloneDownstreamBranch(contextMenu.nodeId);
                  setContextMenu(null);
                }}
              >
                <GitBranch className="size-3.5 text-muted-foreground" />
                <span>克隆为新分支</span>
              </button>
              <div className="my-0.5 h-px bg-border-soft" />
              <button
                type="button"
                role="menuitem"
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-fail-fg hover:bg-destructive/10"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  update(removeNodes(graphRef.current, ids));
                  setSel(undefined);
                  setContextMenu(null);
                }}
              >
                <Trash2 className="size-3.5" />
                <span className="flex-1">删除</span>
                <span className="font-mono text-[10px] opacity-70">Del</span>
              </button>
            </>
          ) : contextMenu.kind === "edge" ? (
            <button
              type="button"
              role="menuitem"
              className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-fail-fg hover:bg-destructive/10"
              onClick={() => {
                handleDeleteEdge(contextMenu.edgeId);
                setContextMenu(null);
              }}
            >
              <Trash2 className="size-3.5" />
              <span className="flex-1">删除连线</span>
              <span className="font-mono text-[10px] opacity-70">Del</span>
            </button>
          ) : (
            <>
              <button
                type="button"
                role="menuitem"
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-body hover:bg-muted"
                onClick={() => {
                  setQuickAdd({
                    screenX: contextMenu.clientX,
                    screenY: contextMenu.clientY,
                    worldPos: { x: contextMenu.worldX, y: contextMenu.worldY },
                  });
                  setContextMenu(null);
                }}
              >
                <Plus className="size-3.5 text-muted-foreground" />
                <span>在此添加节点…</span>
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={!clipboardRef.current?.nodes.length}
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-body hover:bg-muted disabled:opacity-40"
                onClick={() => {
                  pasteClipboard({ x: contextMenu.worldX, y: contextMenu.worldY });
                  setContextMenu(null);
                }}
              >
                <ClipboardPaste className="size-3.5 text-muted-foreground" />
                <span className="flex-1">粘贴</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+V</span>
              </button>
              <div className="my-0.5 h-px bg-border-soft" />
              <button
                type="button"
                role="menuitem"
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-body hover:bg-muted"
                onClick={() => {
                  canvasRef.current?.fit();
                  setContextMenu(null);
                }}
              >
                <Maximize className="size-3.5 text-muted-foreground" />
                <span className="flex-1">适应画布</span>
                <span className="font-mono text-[10px] text-faint">F</span>
              </button>
              <button
                type="button"
                role="menuitem"
                disabled={!graph.nodes.length}
                className="flex h-7 items-center gap-2 rounded-md px-2 text-left text-xs text-body hover:bg-muted disabled:opacity-40"
                onClick={() => {
                  handleAutoLayout();
                  setContextMenu(null);
                }}
              >
                <LayoutGrid className="size-3.5 text-muted-foreground" />
                <span>自动排版</span>
              </button>
            </>
          )}
        </div>
      )}

      <Dialog open={!!pendingRoute} onOpenChange={(open) => !open && setPendingRoute(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>选择匹配模式</DialogTitle>
            <DialogDescription>选择后添加条件分流节点，之后可在检查器中切换模式。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            {ROUTE_MODES.map(({ value, label, description }) => (
              <button
                key={value}
                type="button"
                aria-label={label}
                aria-describedby={`mode-${value}`}
                className="grid cursor-pointer gap-1 rounded-lg border p-3 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => {
                  if (!pendingRoute) return;
                  insertNode(defaultConfig("route", value), pendingRoute.pos, pendingRoute.opts);
                  setPendingRoute(null);
                }}
              >
                <span className="text-sm font-medium">{label}</span>
                <span id={`mode-${value}`} className="text-xs leading-relaxed text-muted-foreground">{description}</span>
              </button>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={!!pendingRuleDelete}
        onOpenChange={(open) => !open && setPendingRuleDelete(null)}
        tone="danger"
        title={pendingRuleDelete ? `删除规则「${pendingRuleDelete.ruleName}」？` : "删除规则？"}
        description={
          pendingRuleDelete
            ? (() => {
                const impact = connectedRuleImpact(
                  graph,
                  pendingRuleDelete.nodeId,
                  pendingRuleDelete.portId,
                );
                return `该出口当前连接了 ${impact.edges.length} 条连线、涉及 ${impact.downstreamNodeIds.length} 个下游节点。确认后仅删除该规则及其连线，下游节点及其配置将被完整保留。`;
              })()
            : ""
        }
        details={
          pendingRuleDelete ? (
            (() => {
              const impact = connectedRuleImpact(
                graph,
                pendingRuleDelete.nodeId,
                pendingRuleDelete.portId,
              );
              return (
                <div className="flex flex-col gap-1.5 text-2xs">
                  <p className="font-medium text-foreground">受影响的连线与下游节点：</p>
                  <ul className="list-disc space-y-0.5 pl-4 text-muted-foreground">
                    {impact.edges.map((e) => {
                      const tgtNode = graph.nodes.find((n) => n.node_id === e.target_node_id);
                      const tgtPort = tgtNode ? findPort(tgtNode.config, e.target_port_id) : undefined;
                      return (
                        <li key={e.edge_id}>
                          {pendingRuleDelete.ruleName} → {label(e.target_node_id)}
                          {tgtPort ? ` · ${tgtPort.label}` : ""}
                        </li>
                      );
                    })}
                  </ul>
                </div>
              );
            })()
          ) : undefined
        }
        confirmLabel="确认删除规则"
        cancelLabel="取消"
        onConfirm={() => {
          if (!pendingRuleDelete) return;
          const { nodeId, portId } = pendingRuleDelete;
          const next = removeRouteRule(graph, nodeId, portId);
          setPendingRuleDelete(null);
          if (!next) return;
          update(next);
          const updatedNode = next.nodes.find((n) => n.node_id === nodeId);
          const firstPort =
            updatedNode?.config.kind === "route" ? updatedNode.config.rules[0]?.port_id : undefined;
          setSel(firstPort ? { node: nodeId, portId: firstPort } : { node: nodeId });
        }}
      />

      <ConfirmDialog
        open={!!pendingLeave}
        onOpenChange={(open) => !open && setPendingLeave(null)}
        tone="warn"
        title="放弃未保存的修改？"
        description="当前节点图有尚未保存的改动，离开后草稿不会被保留。"
        confirmLabel="放弃修改"
        cancelLabel="继续编辑"
        onConfirm={() => {
          const proceed = pendingLeave;
          setPendingLeave(null);
          releaseGuard();
          proceed?.();
        }}
      />
    </div>
  );
}
