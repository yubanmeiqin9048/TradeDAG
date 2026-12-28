import { useRef, useState, type MutableRefObject, type RefObject } from "react";

import { toast } from "@/shared/ui/toast";

import {
  normalizeNodeSelection,
  selectedNodeIds,
  type CanvasHandle,
  type Selection,
} from "./canvas";
import {
  avoidPasteOverlap,
  MAX_HISTORY,
  pasteAnchorWorld,
  type InsertNodeOpts,
  type PendingPortChoice,
  type PendingRuleDelete,
} from "./editor-helpers";
import {
  autoLayoutGraph,
  canConnectPorts,
  cloneSubgraph,
  compatibleInputPorts,
  createAnnotation,
  defaultConfig,
  defaultInputPort,
  defaultOutputPort,
  downstreamNodes,
  findPort,
  insertNodeOnEdge,
  newId,
  nodeHeight,
  nodeWidth,
  placeBranchChild,
  placeNewNode,
  reconnectEdge,
  removeAnnotation,
  removeEdge,
  removeNodes,
  ROUTE_INCOMPUTABLE_PORT_ID,
  updateAnnotation,
  type AnnotationKind,
  type CanvasAnnotation,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeConfig,
  type NodeKind,
} from "./lib/graph";
import { nodeDisplayTitle } from "./lib/node-summary";
import { addRouteRule, connectedRuleImpact, removeRouteRule, renameRouteRule } from "./lib/route-rules";
import type { Catalog } from "./nodes/types";

export function useGraphMutations({
  graph,
  setGraph,
  graphRef,
  localEditedRef,
  canvasRef,
  sel,
  setSel,
  readOnly,
  catalog,
  kindName,
  onAfterStructuralEdit,
}: {
  graph: Graph;
  setGraph: (next: Graph) => void;
  graphRef: MutableRefObject<Graph>;
  localEditedRef: MutableRefObject<boolean>;
  canvasRef: RefObject<CanvasHandle | null>;
  sel: Selection;
  setSel: (next: Selection | ((prev: Selection) => Selection)) => void;
  readOnly: boolean;
  catalog: Catalog;
  kindName: (kind: string) => string;
  onAfterStructuralEdit: () => void;
}) {
  const [past, setPast] = useState<Graph[]>([]);
  const [future, setFuture] = useState<Graph[]>([]);
  const clipboardRef = useRef<{ nodes: DraftNode[]; edges: Edge[]; pasteCount: number } | null>(null);
  const [pendingPortChoice, setPendingPortChoice] = useState<PendingPortChoice | null>(null);
  const [pendingSecondRuleNodeId, setPendingSecondRuleNodeId] = useState<string | null>(null);
  const [pendingRuleDelete, setPendingRuleDelete] = useState<PendingRuleDelete | null>(null);

  const clearHistory = () => {
    setPast([]);
    setFuture([]);
  };

  const pushHistory = (prevGraph: Graph) => {
    localEditedRef.current = true;
    setPast((p) => [...p.slice(-(MAX_HISTORY - 1)), prevGraph]);
    setFuture([]);
  };

  const update = (nextGraph: Graph) => {
    pushHistory(graphRef.current);
    setGraph(nextGraph);
    onAfterStructuralEdit();
  };

  const undo = () => {
    if (past.length === 0) return;
    localEditedRef.current = true;
    const current = graphRef.current;
    const previous = past[past.length - 1]!;
    setPast((p) => p.slice(0, -1));
    setFuture((f) => [current, ...f.slice(0, MAX_HISTORY - 1)]);
    setGraph(previous);
    onAfterStructuralEdit();
  };

  const redo = () => {
    if (future.length === 0) return;
    localEditedRef.current = true;
    const current = graphRef.current;
    const next = future[0]!;
    setFuture((f) => f.slice(1));
    setPast((p) => [...p.slice(-(MAX_HISTORY - 1)), current]);
    setGraph(next);
    onAfterStructuralEdit();
  };

  const handleAutoLayout = (currentJson: string) => {
    if (graph.nodes.length === 0) return;
    const measuredSizes = canvasRef.current?.getMeasuredSizes();
    const next = autoLayoutGraph(graph, measuredSizes);
    if (JSON.stringify(next) === currentJson) return;
    pushHistory(graph);
    setGraph(next);
    toast.info("已按数据流向自动排版", "可按 Ctrl+Z 撤销恢复原位置");
  };

  const insertNode = (
    config: NodeConfig,
    pos: { x: number; y: number },
    opts?: InsertNodeOpts,
  ) => {
    const current = graphRef.current;
    if (opts?.insertEdgeId) {
      const targetEdge = current.edges.find((e) => e.edge_id === opts.insertEdgeId);
      if (!targetEdge) return;
      const srcNode = current.nodes.find((n) => n.node_id === targetEdge.source_node_id);
      const srcPort = srcNode ? findPort(srcNode.config, targetEdge.source_port_id) : undefined;
      const probe: DraftNode = { node_id: "__insert__", x: pos.x, y: pos.y, enabled: true, name: "", config };
      const available = srcPort ? compatibleInputPorts({ edges: [] }, probe, srcPort) : [];
      const commitInsert = (inputPortId?: string) => {
        const res = insertNodeOnEdge(graphRef.current, opts.insertEdgeId!, config, { inputPortId });
        if (!res) {
          toast.error("无法在线上插入节点", "目标连线不兼容该节点类型");
          return;
        }
        update(res.graph);
        setSel({ node: res.nodeId });
      };
      if (available.length > 1) {
        setPendingPortChoice({
          targetLabel: kindName(config.kind),
          ports: available,
          onPick: (portId) => commitInsert(portId),
        });
        return;
      }
      commitInsert(available[0]?.port_id);
      return;
    }

    const coord = opts?.avoidOverlap === false ? pos : placeNewNode(current.nodes, pos);
    const node: DraftNode = {
      node_id: newId("n"),
      x: coord.x,
      y: coord.y,
      enabled: true,
      name: "",
      config,
    };
    const commitAdd = (chosenTargetPortId?: string) => {
      const baseGraph = graphRef.current;
      const next = { ...baseGraph, nodes: [...baseGraph.nodes, node], edges: [...baseGraph.edges] };
      if (opts?.connectFrom) {
        const source = baseGraph.nodes.find((n) => n.node_id === opts.connectFrom);
        const sourcePort = source
          ? (opts.sourcePortId ? findPort(source.config, opts.sourcePortId) : defaultOutputPort(source.config))
          : undefined;
        const targetPort = chosenTargetPortId
          ? findPort(node.config, chosenTargetPortId)
          : sourcePort
            ? defaultInputPort(baseGraph, node, sourcePort)
            : undefined;
        if (source && sourcePort && targetPort) {
          const verdict = canConnectPorts(
            next, source.node_id, sourcePort.port_id, node.node_id, targetPort.port_id,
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

    if (opts?.connectFrom) {
      const source = current.nodes.find((n) => n.node_id === opts.connectFrom);
      const sourcePort = source
        ? (opts.sourcePortId ? findPort(source.config, opts.sourcePortId) : defaultOutputPort(source.config))
        : undefined;
      const available = sourcePort ? compatibleInputPorts(current, node, sourcePort) : [];
      if (available.length > 1) {
        setPendingPortChoice({
          targetLabel: kindName(config.kind),
          ports: available,
          onPick: (portId) => commitAdd(portId),
        });
        return;
      }
      commitAdd(available[0]?.port_id);
      return;
    }
    commitAdd();
  };

  const createNodeAt = (
    kind: NodeKind,
    pos: { x: number; y: number },
    opts?: InsertNodeOpts,
  ) => {
    insertNode(defaultConfig(kind), pos, opts);
  };

  const addNode = (kind: NodeKind) => {
    const current = graphRef.current;
    const activeId = sel && "node" in sel ? sel.node : undefined;
    const activeNode = activeId ? current.nodes.find((n) => n.node_id === activeId) : undefined;
    const activeOut = activeNode ? defaultOutputPort(activeNode.config) : undefined;
    const probe = { node_id: "__add_probe__", config: defaultConfig(kind) };
    if (activeNode && activeOut && compatibleInputPorts({ edges: [] }, probe, activeOut).length > 0) {
      const pos = placeBranchChild(current, activeNode.node_id);
      createNodeAt(kind, pos, { connectFrom: activeNode.node_id, avoidOverlap: false });
      return;
    }
    const center = canvasRef.current?.getViewportCenter() ?? { x: 248, y: 48 };
    createNodeAt(kind, center);
  };

  const copyEntry = (node: DraftNode) => {
    if (node.config.kind !== "trigger") return;
    const h = canvasRef.current?.getMeasuredSizes().get(node.node_id)?.height ?? nodeHeight(node, graph.edges);
    const copy = {
      ...node,
      node_id: newId("n"),
      x: node.x + 24,
      y: node.y + h + 24,
      config: { ...node.config, name: `${node.config.name} 副本` },
    };
    const starts = graph.edges
      .filter((e) => e.kind === "start" && e.source_node_id === node.node_id)
      .map((e) => ({ ...e, edge_id: newId("e"), source_node_id: copy.node_id }));
    update({ ...graph, nodes: [...graph.nodes, copy], edges: [...graph.edges, ...starts] });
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

    const anchor = pasteAnchorWorld(canvasRef.current, targetWorld);
    const measured = canvasRef.current?.getMeasuredSizes();

    const minX = Math.min(...clip.nodes.map((n) => n.x));
    const maxX = Math.max(
      ...clip.nodes.map((n) => n.x + (measured?.get(n.node_id)?.width ?? nodeWidth(n))),
    );
    const minY = Math.min(...clip.nodes.map((n) => n.y));
    const maxY = Math.max(
      ...clip.nodes.map((n) => n.y + (measured?.get(n.node_id)?.height ?? nodeHeight(n, clip.edges))),
    );
    const boxCenterX = (minX + maxX) / 2;
    const boxCenterY = (minY + maxY) / 2;

    const { dx, dy } = avoidPasteOverlap(current.nodes, clip.nodes, {
      dx: anchor.x - boxCenterX,
      dy: anchor.y - boxCenterY,
    });

    const clipIds = clip.nodes.map((node) => node.node_id);
    const { graph: withClones, newIds } = cloneSubgraph(
      { nodes: clip.nodes, edges: clip.edges, annotations: [] },
      clipIds,
      { dx, dy },
    );
    update({
      ...current,
      nodes: [...current.nodes, ...withClones.nodes.slice(clip.nodes.length)],
      edges: [...current.edges, ...withClones.edges.slice(clip.edges.length)],
    });
    setSel(normalizeNodeSelection(newIds));
  };

  const duplicateNodes = (ids: string[]) => {
    if (!ids.length) return;
    const current = graphRef.current;
    const picked = current.nodes.filter((n) => ids.includes(n.node_id));
    if (!picked.length) return;
    const measured = canvasRef.current?.getMeasuredSizes();
    const minY = Math.min(...picked.map((n) => n.y));
    const maxBottom = Math.max(
      ...picked.map((n) => n.y + (measured?.get(n.node_id)?.height ?? nodeHeight(n, current.edges))),
    );
    const dy = Math.round((maxBottom - minY + 32) / 8) * 8;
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
    const measured = canvasRef.current?.getMeasuredSizes();
    const minY = Math.min(...picked.map((n) => n.y));
    const maxBottom = Math.max(
      ...picked.map((n) => n.y + (measured?.get(n.node_id)?.height ?? nodeHeight(n, current.edges))),
    );
    const dy = Math.round((maxBottom - minY + 32) / 8) * 8;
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

  const moveGroup = (
    annotationId: string,
    pos: { x: number; y: number },
    nodeMoves: Array<{ id: string; x: number; y: number }>,
    annotationMoves: Array<{ id: string; x: number; y: number }>,
  ) => {
    const current = graphRef.current;
    const nodePatch = new Map(nodeMoves.map((m) => [m.id, m]));
    const annPatch = new Map<string, { x: number; y: number }>([
      [annotationId, pos],
      ...annotationMoves.map((m): [string, { x: number; y: number }] => [m.id, { x: m.x, y: m.y }]),
    ]);
    let changed = false;
    const nextNodes = current.nodes.map((n) => {
      const m = nodePatch.get(n.node_id);
      if (!m || (n.x === m.x && n.y === m.y)) return n;
      changed = true;
      return { ...n, x: m.x, y: m.y };
    });
    const nextAnnotations = (current.annotations ?? []).map((a) => {
      const m = annPatch.get(a.annotation_id);
      if (!m || (a.x === m.x && a.y === m.y)) return a;
      changed = true;
      return { ...a, x: m.x, y: m.y };
    });
    if (!changed) return;
    pushHistory(current);
    setGraph({ ...current, nodes: nextNodes, annotations: nextAnnotations });
  };

  const connect = (
    sourceNodeId: string,
    sourcePortId: string,
    targetNodeId: string,
    targetPortId: string,
  ) => {
    const current = graphRef.current;
    const finalizeConnect = (resolvedTargetPortId: string) => {
      const cur = graphRef.current;
      const verdict = canConnectPorts(
        cur,
        sourceNodeId,
        sourcePortId,
        targetNodeId,
        resolvedTargetPortId,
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
        target_port_id: resolvedTargetPortId,
      };
      update({ ...cur, edges: [...cur.edges, edge] });
      setSel({ edge: edge.edge_id });
    };

    if (!targetPortId) {
      const srcNode = current.nodes.find((n) => n.node_id === sourceNodeId);
      const tgtNode = current.nodes.find((n) => n.node_id === targetNodeId);
      const srcPort = srcNode ? findPort(srcNode.config, sourcePortId) : undefined;
      if (tgtNode && srcPort) {
        const available = compatibleInputPorts(current, tgtNode, srcPort);
        if (available.length > 1) {
          setPendingPortChoice({
            targetLabel: nodeDisplayTitle(tgtNode, kindName),
            ports: available,
            onPick: (portId) => finalizeConnect(portId),
          });
          return;
        }
        if (available.length === 1) {
          finalizeConnect(available[0]!.port_id);
          return;
        }
      }
    }
    finalizeConnect(targetPortId);
  };

  const putNode = (id: string, patch: { config?: NodeConfig; enabled?: boolean; name?: string }) => {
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
    if (target.config.rules.length === 1) {
      setPendingSecondRuleNodeId(nodeId);
      return;
    }
    const { config: nextConfig, portId } = addRouteRule(target.config, catalog.formulas);
    putNode(nodeId, { config: nextConfig });
    setSel({ node: nodeId, portId });
  };

  const confirmCanvasSecondRuleMode = (match_mode: "exclusive" | "independent") => {
    if (!pendingSecondRuleNodeId) return;
    const nodeId = pendingSecondRuleNodeId;
    setPendingSecondRuleNodeId(null);
    const target = graphRef.current.nodes.find((n) => n.node_id === nodeId);
    if (!target || target.config.kind !== "route") return;
    const { config: nextConfig, portId } = addRouteRule({ ...target.config, match_mode }, catalog.formulas);
    putNode(nodeId, { config: { ...nextConfig, match_mode } });
    setSel({ node: nodeId, portId });
  };

  const handleReconnectEdge = (
    oldEdgeId: string,
    nextConn: { from: string; fromPort: string; to: string; toPort: string },
  ) => {
    const cur = graphRef.current;
    const commitReconnect = (resolvedTargetPort: string) => {
      const res = reconnectEdge(graphRef.current, oldEdgeId, {
        ...nextConn,
        toPort: resolvedTargetPort,
      });
      if (!res.ok) {
        toast.error("无法重连端口", res.reason);
        return;
      }
      update(res.graph);
      setSel({ edge: res.edge.edge_id });
    };

    if (!nextConn.toPort) {
      const srcNode = cur.nodes.find((n) => n.node_id === nextConn.from);
      const tgtNode = cur.nodes.find((n) => n.node_id === nextConn.to);
      const srcPort = srcNode ? findPort(srcNode.config, nextConn.fromPort) : undefined;
      const withoutOld = { edges: cur.edges.filter((e) => e.edge_id !== oldEdgeId) };
      if (tgtNode && srcPort) {
        const available = compatibleInputPorts(withoutOld, tgtNode, srcPort);
        if (available.length > 1) {
          setPendingPortChoice({
            targetLabel: nodeDisplayTitle(tgtNode, kindName),
            ports: available,
            onPick: (portId) => commitReconnect(portId),
          });
          return;
        }
        if (available.length === 1) {
          commitReconnect(available[0]!.port_id);
          return;
        }
      }
    }
    commitReconnect(nextConn.toPort);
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

  const confirmDeleteRule = () => {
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
  };

  const handleDeleteEdge = (edgeId: string) => {
    update(removeEdge(graphRef.current, edgeId));
    setSel((prev) => (prev && "edge" in prev && prev.edge === edgeId ? undefined : prev));
  };

  const addAnnotation = (kind: AnnotationKind, worldPos?: { x: number; y: number }) => {
    const pos = worldPos ?? canvasRef.current?.getViewportCenter() ?? { x: 160, y: 120 };
    const created = createAnnotation(kind, pos);
    const cur = graphRef.current;
    update({ ...cur, annotations: [...(cur.annotations ?? []), created] });
    setSel({ annotation: created.annotation_id });
  };

  const handleUpdateAnnotation = (annotationId: string, patch: Partial<CanvasAnnotation>) => {
    const cur = graphRef.current;
    const next = updateAnnotation(cur, annotationId, patch);
    if (next !== cur) update(next);
  };

  const handleDeleteAnnotation = (annotationId: string) => {
    const cur = graphRef.current;
    const next = removeAnnotation(cur, annotationId);
    if (next !== cur) update(next);
    setSel((prev) =>
      prev && "annotation" in prev && prev.annotation === annotationId ? undefined : prev,
    );
  };

  const deleteNodes = (ids: string[]) => {
    update(removeNodes(graphRef.current, ids));
    setSel(undefined);
  };

  const removeSelected = () => {
    if (!sel || readOnly) return;
    if ("edge" in sel) {
      handleDeleteEdge(sel.edge);
      return;
    }
    if ("annotation" in sel) {
      handleDeleteAnnotation(sel.annotation);
      return;
    }
    update(removeNodes(graph, selectedNodeIds(sel)));
    setSel(undefined);
  };

  return {
    past,
    future,
    clipboardRef,
    pendingPortChoice,
    setPendingPortChoice,
    pendingSecondRuleNodeId,
    setPendingSecondRuleNodeId,
    pendingRuleDelete,
    setPendingRuleDelete,
    clearHistory,
    undo,
    redo,
    handleAutoLayout,
    createNodeAt,
    addNode,
    copyEntry,
    copyNodesToClipboard,
    pasteClipboard,
    duplicateNodes,
    selectDownstreamBranch,
    cloneDownstreamBranch,
    moveNodes,
    moveGroup,
    connect,
    putNode,
    handleAddRouteRule,
    confirmCanvasSecondRuleMode,
    handleReconnectEdge,
    handleRenameRouteRule,
    handleRequestDeleteRule,
    confirmDeleteRule,
    handleDeleteEdge,
    addAnnotation,
    handleUpdateAnnotation,
    handleDeleteAnnotation,
    deleteNodes,
    removeSelected,
  };
}
