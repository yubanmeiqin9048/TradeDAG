import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, Copy, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";

import { ApiError, type Problem } from "@/shared/api/client";
import {
  formulasListQueryOptions,
  strategiesQueryOptions,
  unitsPageQueryOptions,
  watchlistsQueryOptions,
} from "@/shared/api/queries";
import {
  api,
  type EntryImpact,
  type NodeType,
  type Revision,
  type Workflow,
} from "@/shared/api/resources";
import { useAction } from "@/shared/hooks/use-command";
import { useUnsavedGuard } from "@/shared/hooks/use-unsaved-guard";
import { summarizeEntryImpact } from "@/shared/components/entry-impact";
import { shortId } from "@/shared/lib/format";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { toast } from "@/shared/ui/toast";

import {
  Canvas,
  normalizeNodeSelection,
  selectedNodeIds,
  type CanvasHandle,
  type Overlay,
  type Selection,
  type TriggerNodeOverlay,
} from "./canvas";
import { CanvasContextMenus } from "./canvas-context-menu";
import { buildDryRunOverlay, DryRunResultDrawer } from "./dry-run-panel";
import { EditorDialogs } from "./editor-dialogs";
import {
  DRAFT_AUTOSAVE_MS,
  GRAPH_INSPECT_DEBOUNCE_MS,
  normalizeGraphNodes,
  structureOf,
  toDraft,
  type EditorMenuState,
  type LeaveGuard,
  type StudioEditorNav,
} from "./editor-helpers";
import { EditorIssuesDock } from "./editor-issues-dock";
import { EditorToolbar } from "./editor-toolbar";
import { InspectorDrawer } from "./inspector-drawer";
import {
  compatibleInputPorts,
  defaultConfig,
  defaultOutputPort,
  entryHasTradePath,
  findPort,
  insertableKindsForEdge,
  reachableNodes,
  type Graph,
  type GraphWarning,
  type NodeKind,
} from "./lib/graph";
import { nodeDisplayTitle, nodeSummary, nodeSummaryLines } from "./lib/node-summary";
import { NodeDebugModal } from "./node-debug-modal";
import type { Catalog } from "./node-form";
import { QuickNodePalette } from "./quick-node-palette";
import {
  buildReplayRunOverlay,
  ReplayStockSearchForm,
  ReplayStockTraceFloatingPanel,
  ReplaySummaryStrip,
  ReplayWorkspacePanel,
} from "./replay-panel";
import { useCanvasReplay } from "./use-canvas-replay";
import { useDryRun } from "./use-dry-run";
import { useGraphMutations } from "./use-graph-mutations";

export type { LeaveGuard, StudioEditorNav };

export function GraphEditor({
  wf,
  revision,
  nodeTypes,
  initialNodeId,
  onSaved,
  onClose,
  leaveGuard,
  studioNav,
  readOnly = false,
  triggerOverlay,
  banners,
}: {
  wf: Workflow;
  revision: Revision;
  nodeTypes: NodeType[];
  initialNodeId?: string;
  onSaved: () => void;
  onClose: () => void;
  leaveGuard?: RefObject<LeaveGuard | null>;
  studioNav?: StudioEditorNav;
  readOnly?: boolean;
  triggerOverlay?: Map<string, TriggerNodeOverlay>;
  banners?: ReactNode;
}) {
  const base = useMemo(() => toDraft(revision), [revision]);
  const [graph, setGraph] = useState(base);
  const graphRef = useRef(graph);
  graphRef.current = graph;

  const [revId, setRevId] = useState(revision.revision_id);
  const [savedImpact, setSavedImpact] = useState<EntryImpact[]>();
  const structure = useMemo(() => structureOf(graph), [graph]);
  const structuralSnapshot = useMemo(
    () => ({ fingerprint: structure, graph: graphRef.current }),
    [structure],
  );
  const formalGraphRef = useRef<Graph>(base);
  const [baseline, setBaseline] = useState(() => JSON.stringify(base));
  const [baseStructure, setBaseStructure] = useState(() => structureOf(base));

  const draftVersionRef = useRef(0);
  const draftLoadedRef = useRef(false);
  const localEditedRef = useRef(false);
  const autosaveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [hasServerDraft, setHasServerDraft] = useState(false);
  const [draftState, setDraftState] = useState<"idle" | "saving" | "saved">("idle");
  const [discardingDraft, setDiscardingDraft] = useState(false);

  const preview = useCallback(
    () =>
      api.revisionImpact(wf.workflow_id, {
        expected_revision_id: revId,
        graph: structuralSnapshot.graph,
      }),
    [wf.workflow_id, revId, structuralSnapshot],
  );

  const canvasRef = useRef<CanvasHandle>(null);
  const [sel, setSel] = useState<Selection>(() =>
    initialNodeId && base.nodes.some((n) => n.node_id === initialNodeId)
      ? { node: initialNodeId }
      : undefined,
  );
  const initialFocusDoneRef = useRef(false);
  useEffect(() => {
    if (!initialNodeId || initialFocusDoneRef.current) return;
    if (!graph.nodes.some((n) => n.node_id === initialNodeId)) return;
    initialFocusDoneRef.current = true;
    setSel({ node: initialNodeId });
    canvasRef.current?.focusNode(initialNodeId);
  }, [initialNodeId, graph.nodes]);

  const [menu, setMenu] = useState<EditorMenuState>(null);
  const quickAdd = menu && menu !== "add" && menu.kind === "quick" ? menu : null;
  const insertEdgeMenu = menu && menu !== "add" && menu.kind === "insert-edge" ? menu : null;
  const [checked, setChecked] = useState<string>();
  const [debugModalNodeId, setDebugModalNodeId] = useState<string | null>(null);
  const [issuesCollapsed, setIssuesCollapsed] = useState(false);
  const [pendingLeave, setPendingLeave] = useState<(() => void) | null>(null);

  const strategies = useQuery(strategiesQueryOptions());
  const units = useQuery(unitsPageQueryOptions({ limit: 100 }));
  const formulas = useQuery(formulasListQueryOptions(100));
  const watchlists = useQuery(watchlistsQueryOptions());

  const check = useAction(api.inspectGraph);
  const save = useAction(api.saveRevision);
  const [inspection, setInspection] = useState<{ issues: Problem[]; warnings: GraphWarning[] }>({
    issues: [],
    warnings: [],
  });
  const firstInspectRef = useRef(true);

  const formulaDefinitions = formulas.data?.items;
  const catalog: Catalog = {
    strategies: strategies.data ?? [],
    units: units.data?.items ?? [],
    formulas: formulaDefinitions ?? [],
    watchlists: watchlists.data ?? [],
  };
  const kindName = (kind: string) =>
    nodeTypes.find((t) => t.kind === kind)?.name ??
    (kind === "trigger" ? "触发入口" : kind === "trade" ? "交易" : kind);

  const json = JSON.stringify(graph);
  const dirty = json !== baseline;
  const hasUnsavedChanges = dirty || hasServerDraft;
  const releaseGuard = useUnsavedGuard(hasUnsavedChanges, `工作流「${wf.name}」节点图`);
  const structuralDirty = structure !== baseStructure;

  const dry = useDryRun({
    workflowId: wf.workflow_id,
    graph,
    hasUnsavedChanges,
    catalog,
    debugModalNodeId,
  });

  const flushAutosaveDraft = useCallback(
    (currentRevId: string, currentGraph: Graph) => {
      if (!autosaveTimerRef.current) return;
      clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
      const nextVersion = ++draftVersionRef.current;
      void api
        .saveWorkflowDraft(wf.workflow_id, {
          base_revision_id: currentRevId,
          draft_version: nextVersion,
          graph: currentGraph,
        })
        .catch(() => undefined);
    },
    [wf.workflow_id],
  );

  const replay = useCanvasReplay({
    workflowId: wf.workflow_id,
    revId,
    graph,
    flushAutosaveDraft,
    releaseGuard,
    onStartSuccess: () => dry.setDryDrawerExpanded(false),
  });

  const mutations = useGraphMutations({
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
    onAfterStructuralEdit: () => {
      setChecked(undefined);
      check.reset();
      save.reset();
    },
  });

  const displayGraph = useMemo(() => {
    if (replay.replaySummary?.source_kind === "revision" && replay.activeReplayRunDetail) {
      return normalizeGraphNodes(replay.activeReplayRunDetail.graph as unknown as Graph);
    }
    return graph;
  }, [replay.replaySummary?.source_kind, replay.activeReplayRunDetail, graph]);

  const overlay = useMemo(() => {
    if (replay.activeReplayRunDetail) {
      return buildReplayRunOverlay(displayGraph, replay.activeReplayRunDetail);
    }
    if (dry.activeDryReport) {
      return buildDryRunOverlay(graph, dry.activeDryReport);
    }
    const g = structuralSnapshot.graph;
    const entries = g.nodes.filter((n) => n.config.kind === "trigger").map((n) => n.node_id);
    const reachable = reachableNodes(g, entries);
    const statuses = new Map<string, Overlay>();
    for (const node of g.nodes) {
      if (!reachable.has(node.node_id)) statuses.set(node.node_id, { label: "未参与运行", tone: "mute", quiet: true });
    }
    return statuses;
  }, [replay.activeReplayRunDetail, displayGraph, dry.activeDryReport, graph, structuralSnapshot]);

  useEffect(() => {
    const controller = new AbortController();
    const delay = firstInspectRef.current ? 0 : GRAPH_INSPECT_DEBOUNCE_MS;
    firstInspectRef.current = false;
    const run = () => {
      void api
        .inspectGraph(wf.workflow_id, structuralSnapshot.graph, controller.signal)
        .then((res) => {
          if (controller.signal.aborted || !res) return;
          setInspection({ issues: res.issues, warnings: res.warnings });
        })
        .catch(() => undefined);
    };
    const timer = delay > 0 ? setTimeout(run, delay) : null;
    if (delay === 0) run();
    return () => {
      if (timer) clearTimeout(timer);
      controller.abort();
    };
  }, [wf.workflow_id, structuralSnapshot, formulaDefinitions]);

  const { issues, warnings } = inspection;
  const problem = (save.error ?? check.error)?.problem;
  useEffect(() => {
    if (issues.length > 0 || problem) {
      setIssuesCollapsed(false);
    }
  }, [issues.length, problem]);

  const flagged = new Set(
    [
      ...issues.flatMap((i) => [i.entry_id, i.node_id, i.edge_id]),
      problem?.entry_id,
      problem?.node_id,
      problem?.edge_id,
    ].filter((x): x is string => !!x),
  );
  const conflict = problem?.code === "revision_conflict";
  const canSave = !save.pending && hasUnsavedChanges && issues.length === 0 && !conflict;

  useEffect(() => {
    const controller = new AbortController();
    draftLoadedRef.current = false;
    localEditedRef.current = false;
    void api
      .workflowDraft(wf.workflow_id, controller.signal)
      .then((state) => {
        if (controller.signal.aborted || !state) return;
        draftLoadedRef.current = true;
        draftVersionRef.current = Math.max(draftVersionRef.current, state.draft_version ?? 0);
        if (state.draft && !localEditedRef.current) {
          const restored = normalizeGraphNodes(state.draft.graph);
          setGraph(restored);
          setHasServerDraft(true);
          setDraftState("saved");
        }
      })
      .catch(() => {
        draftLoadedRef.current = true;
      });
    return () => {
      controller.abort();
      if (autosaveTimerRef.current) {
        clearTimeout(autosaveTimerRef.current);
        autosaveTimerRef.current = null;
      }
    };
  }, [wf.workflow_id]);

  useEffect(() => {
    if (!dirty || !localEditedRef.current) return;
    if (autosaveTimerRef.current) clearTimeout(autosaveTimerRef.current);
    const snapshotGraph = graph;
    const baseRev = revId;
    autosaveTimerRef.current = setTimeout(() => {
      autosaveTimerRef.current = null;
      const nextVersion = ++draftVersionRef.current;
      setDraftState("saving");
      void api
        .saveWorkflowDraft(wf.workflow_id, {
          base_revision_id: baseRev,
          draft_version: nextVersion,
          graph: snapshotGraph,
        })
        .then((saved) => {
          if (saved && saved.draft_version >= draftVersionRef.current) {
            draftVersionRef.current = saved.draft_version;
          }
          setHasServerDraft(true);
          setDraftState("saved");
        })
        .catch((err: unknown) => {
          if (err instanceof ApiError && err.status === 409 && err.problem.current_draft_version) {
            draftVersionRef.current = Math.max(draftVersionRef.current, err.problem.current_draft_version);
          }
          setDraftState("idle");
        });
    }, DRAFT_AUTOSAVE_MS);
    return () => {
      if (autosaveTimerRef.current) {
        clearTimeout(autosaveTimerRef.current);
        autosaveTimerRef.current = null;
      }
    };
  }, [dirty, json, revId, wf.workflow_id, graph]);

  const discardDraft = async () => {
    if (autosaveTimerRef.current) {
      clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
    setDiscardingDraft(true);
    const nextVersion = ++draftVersionRef.current;
    try {
      const res = await api.discardWorkflowDraft(wf.workflow_id, nextVersion);
      if (res) {
        draftVersionRef.current = Math.max(draftVersionRef.current, res.draft_version ?? nextVersion);
      }
    } catch {
      // ignore network failure when resetting local unsaved state
    } finally {
      setDiscardingDraft(false);
    }
    const formal = structuredClone(formalGraphRef.current);
    localEditedRef.current = false;
    setGraph(formal);
    setHasServerDraft(false);
    setDraftState("idle");
    mutations.clearHistory();
    setChecked(undefined);
    check.reset();
    save.reset();
    setSel(undefined);
    toast.info("已放弃草稿", "画布已恢复为最近保存的正式修订");
  };

  const runCheck = async () => {
    const res = await check.run(wf.workflow_id, graph);
    if (!res) return;
    setInspection({ issues: res.issues, warnings: res.warnings });
    if (res.valid) {
      setChecked(structure);
      const warnCount = res.warnings.length;
      toast.success(
        "后端校验通过",
        `${graph.nodes.length} 个节点 · ${graph.edges.length} 条连线${warnCount > 0 ? ` · ${warnCount} 项规则警告` : ""}`,
      );
    } else {
      setChecked(undefined);
      toast.error("后端校验未通过", `发现 ${res.issues.length} 个问题`);
    }
  };

  const runSave = async () => {
    if (!canSave) return;
    if (autosaveTimerRef.current) {
      clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
    }
    const draftVersion = draftVersionRef.current > 0 ? draftVersionRef.current : undefined;
    const saved = await save.run(wf.workflow_id, {
      expected_revision_id: revId,
      graph,
      ...(draftVersion !== undefined ? { draft_version: draftVersion } : {}),
    });
    if (!saved) return;
    formalGraphRef.current = structuredClone(graph);
    localEditedRef.current = false;
    setHasServerDraft(false);
    setDraftState("idle");
    setRevId(saved.revision_id);
    setSavedImpact(saved.affected_entries);
    setBaseline(json);
    setBaseStructure(structure);
    setChecked(structure);
    mutations.clearHistory();
    onSaved();
    toast.success(
      "已保存为新修订",
      `${shortId(saved.revision_id, "r-")} · ${summarizeEntryImpact(saved.affected_entries)}`,
    );
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (menu || e.defaultPrevented) return;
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
        if (sel) setSel(undefined);
        return;
      }
      if (mod && key === "z") {
        e.preventDefault();
        if (e.shiftKey) mutations.redo();
        else mutations.undo();
        return;
      }
      if (mod && key === "y") {
        e.preventDefault();
        mutations.redo();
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
          mutations.copyNodesToClipboard(ids);
        }
        return;
      }
      if (mod && key === "v") {
        if (mutations.clipboardRef.current?.nodes.length) {
          e.preventDefault();
          mutations.pasteClipboard();
        }
        return;
      }
      if (mod && key === "d") {
        const ids = selectedNodeIds(sel);
        if (ids.length) {
          e.preventDefault();
          mutations.duplicateNodes(ids);
        }
        return;
      }
      if (!mod && !e.altKey && (e.key === "/" || e.key === "Tab") && !readOnly && !debugModalNodeId) {
        e.preventDefault();
        setMenu((cur) => (cur === "add" ? null : "add"));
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
          mutations.removeSelected();
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const requestLeave: LeaveGuard = (proceed) => {
    if (!hasUnsavedChanges) {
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

  const summary = (id: string): string => {
    const c = graph.nodes.find((n) => n.node_id === id)?.config;
    return c ? nodeSummary(c, catalog) : "";
  };
  const label = (id: string) => {
    const n = graph.nodes.find((x) => x.node_id === id);
    return n ? `${nodeDisplayTitle(n, kindName)} · ${summary(id)}` : id;
  };
  const summaryLinesOf = useCallback(
    (id: string) => {
      const n = graph.nodes.find((x) => x.node_id === id);
      return n ? nodeSummaryLines(n.config, catalog) : { primary: "" };
    },
    [graph.nodes, catalog],
  );

  const selectedIds = selectedNodeIds(sel);
  const node = sel && "node" in sel ? graph.nodes.find((n) => n.node_id === sel.node) : undefined;
  const debugModalNode = debugModalNodeId
    ? graph.nodes.find((n) => n.node_id === debugModalNodeId)
    : undefined;

  const quickAddSource = quickAdd?.sourceId
    ? graph.nodes.find((n) => n.node_id === quickAdd.sourceId)
    : undefined;
  const quickAddPort =
    quickAddSource &&
    (quickAdd?.sourcePortId
      ? findPort(quickAddSource.config, quickAdd.sourcePortId)
      : defaultOutputPort(quickAddSource.config));
  const quickAddTypes = nodeTypes.filter((type) => {
    if (!quickAddSource) return true;
    if (!quickAddPort) return false;
    const probe = { node_id: "__quick_add__", config: defaultConfig(type.kind as NodeKind) };
    return compatibleInputPorts({ edges: [] }, probe, quickAddPort).length > 0;
  });

  const insertEdgeTarget = insertEdgeMenu
    ? graph.edges.find((e) => e.edge_id === insertEdgeMenu.edgeId)
    : undefined;
  const insertEdgeTypes = useMemo(() => {
    if (!insertEdgeTarget) return [];
    const allowed = new Set(
      insertableKindsForEdge(
        graph,
        insertEdgeTarget,
        nodeTypes.map((t) => t.kind as NodeKind),
      ),
    );
    return nodeTypes.filter((t) => allowed.has(t.kind as NodeKind));
  }, [graph, insertEdgeTarget, nodeTypes]);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <EditorToolbar
        workflowId={wf.workflow_id}
        workflowName={wf.name}
        revId={revId}
        graph={graph}
        formalGraph={formalGraphRef.current}
        studioNav={studioNav}
        readOnly={readOnly}
        hasUnsavedChanges={hasUnsavedChanges}
        dirty={dirty}
        structuralDirty={structuralDirty}
        draftState={draftState}
        hasServerDraft={hasServerDraft}
        discardingDraft={discardingDraft}
        onDiscardDraft={() => void discardDraft()}
        onClose={close}
        canUndo={mutations.past.length > 0}
        canRedo={mutations.future.length > 0}
        onUndo={mutations.undo}
        onRedo={mutations.redo}
        onAutoLayout={() => mutations.handleAutoLayout(json)}
        issues={issues}
        warnings={warnings}
        problem={problem}
        checkedMatchesStructure={checked === structure}
        onRevealIssues={() => setIssuesCollapsed(false)}
        onFocusIssue={(nextSel, focusId) => {
          setSel(nextSel);
          if (focusId) canvasRef.current?.focusNode(focusId);
        }}
        previewImpact={preview}
        savedImpact={savedImpact}
        units={catalog.units}
        dryEntryId={dry.dryEntryId}
        onSelectDryEntryId={(next) => {
          dry.setDryEntryId(next);
          dry.setDryRealSamples([]);
          dry.setDrySampleId("");
        }}
        drySampleId={dry.drySampleId}
        onSelectDrySampleId={dry.setDrySampleId}
        dryRealSamples={dry.dryRealSamples}
        onDrySamplesLoaded={(samples) => {
          dry.setDryRealSamples(samples);
          dry.setDrySampleId(samples[0]?.sample_id ?? "manual");
        }}
        dryManualDraft={dry.dryManualDraft}
        onChangeDryManualDraft={dry.setDryManualDraft}
        dryRunPending={dry.dryRunAction.pending}
        dryResetPending={dry.dryResetAction.pending}
        drySessionActive={dry.drySessionActive}
        onRunDryRun={() => void dry.runDryRun()}
        onResetDryRun={() => void dry.resetDryRun()}
        replaySessionId={replay.replaySummary?.session_id ?? null}
        replayPending={replay.replayPending}
        replayCancelling={replay.replayCancelling}
        replayClearing={replay.replayDeleteAction.pending}
        replayErrorMessage={replay.replayError?.problem.message ?? null}
        onStartReplay={replay.startCanvasReplay}
        onCancelReplay={() => void replay.cancelCanvasReplay()}
        onClearReplay={() => void replay.clearCanvasReplay()}
        checkPending={check.pending}
        onRunCheck={() => void runCheck()}
        canSave={canSave}
        savePending={save.pending}
        onRunSave={() => void runSave()}
      />

      {banners}

      {replay.replaySummary && (
        <ReplaySummaryStrip
          summary={replay.replaySummary}
          clearing={replay.replayDeleteAction.pending}
          panelExpanded={replay.replayPanelExpanded}
          onTogglePanel={() => replay.setReplayPanelExpanded((prev) => !prev)}
          onClear={() => void replay.clearCanvasReplay()}
          actionError={replay.replaySaveReportCmd.error}
          actionsExtra={
            <Button
              type="button"
              size="sm"
              variant="secondary"
              pending={replay.replaySaveReportCmd.pending}
              pendingText="转存中…"
              onClick={() => void replay.promoteCanvasReplay()}
              className="h-6 gap-1 px-2 text-2xs"
            >
              {!replay.replaySaveReportCmd.pending && <ArrowUpRight className="size-3" />}
              保存为正式报告
            </Button>
          }
          searchBar={
            <ReplayStockSearchForm
              inputValue={replay.replayStockInput}
              activeQuery={replay.replayStockQuery}
              disabled={!replay.replaySelectedRunId}
              onInputChange={replay.setReplayStockInput}
              onSubmit={(q) => {
                replay.setReplayTracedSubject(undefined);
                replay.setReplayStockQuery(q);
              }}
              onClear={() => {
                replay.setReplayStockInput("");
                replay.setReplayStockQuery("");
              }}
            />
          }
        />
      )}

      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        <div className="relative min-h-0 min-w-0 flex-1 overflow-hidden">
          <Canvas
            ref={canvasRef}
            fitKey={wf.workflow_id}
            graph={displayGraph}
            kindName={kindName}
            summary={summary}
            summaryLines={summaryLinesOf}
            selection={sel}
            flagged={flagged}
            overlay={overlay}
            triggerOverlay={triggerOverlay}
            highlight={replay.replayPathHighlight}
            formulas={catalog.formulas}
            editable={!readOnly}
            topLeftPanel={
              !readOnly || replay.replayStockQuery || replay.replayTracedSubject ? (
                <div className="flex flex-col items-start gap-2">
                  {!readOnly && (
                    <QuickNodePalette
                      open={menu === "add"}
                      onOpenChange={(open) => setMenu(open ? "add" : null)}
                      nodeTypes={nodeTypes}
                      onAddNode={(kind) => mutations.addNode(kind)}
                      onAddAnnotation={(kind) => mutations.addAnnotation(kind)}
                    />
                  )}
                  {replay.replaySummary && (replay.replayStockQuery || replay.replayTracedSubject) && (
                    <ReplayStockTraceFloatingPanel
                      graph={displayGraph}
                      kindName={kindName}
                      units={catalog.units}
                      stockQuery={replay.replayStockQuery}
                      stockTrace={replay.activeReplayStockTrace}
                      stockLoading={replay.replayStockTraceQuery.isLoading}
                      stockError={
                        replay.replayStockTraceQuery.error instanceof ApiError
                          ? replay.replayStockTraceQuery.error.problem.message
                          : null
                      }
                      tracedSubject={replay.replayTracedSubject}
                      memberTrace={replay.activeReplayMemberTrace}
                      onJumpNode={(nid, pid) => {
                        replay.setReplayPanelExpanded(true);
                        replay.setReplayFocusedNodeId(nid);
                        replay.setReplayFocusedPortId(pid);
                        canvasRef.current?.focusNode(nid);
                      }}
                      onClearStockSearch={() => {
                        replay.setReplayStockInput("");
                        replay.setReplayStockQuery("");
                      }}
                      onClearMemberTrace={() => replay.setReplayTracedSubject(undefined)}
                    />
                  )}
                </div>
              ) : undefined
            }
            topCenterPanel={
              selectedIds.length > 1 && !readOnly ? (
                <div className="flex max-w-[calc(100vw-32px)] flex-wrap items-center justify-center gap-1 rounded-lg border border-border bg-card/95 px-2.5 py-1 shadow-control backdrop-blur-xs">
                  <span className="px-1 text-2xs font-medium text-foreground">
                    已选 {selectedIds.length} 个节点
                  </span>
                  <span className="h-3.5 w-px bg-border-soft" aria-hidden />
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-6 px-2 text-2xs"
                    onClick={() => mutations.copyNodesToClipboard(selectedIds)}
                  >
                    <Copy className="size-3" />
                    复制
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-6 px-2 text-2xs"
                    onClick={() => mutations.duplicateNodes(selectedIds)}
                  >
                    <Copy className="size-3" />
                    克隆
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-6 px-2 text-2xs hover:text-fail-fg"
                    onClick={mutations.removeSelected}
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
              ) : undefined
            }
            bottomLeftPanel={
              dry.dryRunResult && !dry.dryDrawerExpanded && dry.activeDryReport ? (
                <div className="flex items-center gap-2 rounded-lg border border-border bg-card/95 px-3 py-1.5 text-xs shadow-popover backdrop-blur-xs">
                  <Badge
                    tone={
                      dry.activeDryReport.status === "succeeded"
                        ? "ok"
                        : dry.activeDryReport.status === "partial"
                          ? "warn"
                          : "fail"
                    }
                  >
                    试运行
                  </Badge>
                  <span className="text-body">
                    {dry.activeDryReport.entry_name} · {dry.activeDryReport.node_results.length} 步
                  </span>
                  <Button
                    size="sm"
                    variant="secondary"
                    className="h-6 px-2 text-2xs"
                    onClick={() => dry.setDryDrawerExpanded(true)}
                  >
                    展开明细
                  </Button>
                  <button
                    type="button"
                    aria-label="清除试运行叠加"
                    onClick={() => dry.setDryRunResult(null)}
                    className="grid size-5 place-items-center rounded text-faint hover:bg-accent hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                </div>
              ) : undefined
            }
            onDoubleClickNode={(nodeId) => {
              setSel({ node: nodeId });
              if (!readOnly) setDebugModalNodeId(nodeId);
            }}
            onRunToNode={readOnly ? undefined : (nodeId) => void dry.runDryRun(nodeId)}
            onAddRouteRule={readOnly ? undefined : mutations.handleAddRouteRule}
            onRenameRouteRule={readOnly ? undefined : mutations.handleRenameRouteRule}
            onUpdateAnnotation={readOnly ? undefined : mutations.handleUpdateAnnotation}
            onDeleteAnnotation={readOnly ? undefined : mutations.handleDeleteAnnotation}
            onSelect={(next) => {
              setSel(next);
              setMenu(null);
              if (next && "node" in next) {
                dry.setDryFocusedNodeId(next.node);
                if (replay.replaySummary) {
                  replay.setReplayFocusedNodeId(next.node);
                  replay.setReplayFocusedPortId(next.portId);
                }
              }
            }}
            onMoveNodes={readOnly ? undefined : mutations.moveNodes}
            onMoveGroup={readOnly ? undefined : mutations.moveGroup}
            onConnect={readOnly ? undefined : mutations.connect}
            onReconnectEdge={readOnly ? undefined : mutations.handleReconnectEdge}
            onDeleteEdge={readOnly ? undefined : mutations.handleDeleteEdge}
            onInsertOnEdge={
              readOnly
                ? undefined
                : (edgeId, screenPos) => {
                    setMenu({
                      kind: "insert-edge",
                      edgeId,
                      clientX: screenPos.x,
                      clientY: screenPos.y,
                    });
                  }
            }
            onDropLink={
              readOnly
                ? undefined
                : (sourceId, worldPos, screenPos, sourcePortId) => {
                    setMenu({
                      kind: "quick",
                      sourceId,
                      sourcePortId,
                      worldPos,
                      clientX: screenPos.x,
                      clientY: screenPos.y,
                    });
                  }
            }
            onQuickAddFrom={
              readOnly
                ? undefined
                : (sourceId, screenPos, sourcePortId) => {
                    setMenu({
                      kind: "quick",
                      sourceId,
                      sourcePortId,
                      clientX: screenPos.x,
                      clientY: screenPos.y,
                    });
                  }
            }
            onQuickAddAt={
              readOnly
                ? undefined
                : (worldPos, screenPos) => {
                    setMenu({
                      kind: "quick",
                      worldPos,
                      clientX: screenPos.x,
                      clientY: screenPos.y,
                    });
                  }
            }
            onDropNodeKind={
              readOnly
                ? undefined
                : (kind, worldPos) => {
                    setMenu(null);
                    mutations.createNodeAt(kind, worldPos, { avoidOverlap: false });
                  }
            }
            onContextMenu={readOnly ? undefined : setMenu}
          />
        </div>

        {node && (
          <InspectorDrawer
            workflowId={wf.workflow_id}
            graph={graph}
            node={node}
            sel={sel}
            readOnly={readOnly}
            catalog={catalog}
            issues={issues}
            warnings={warnings}
            dryRunPending={dry.dryRunAction.pending}
            kindName={kindName}
            labelOf={label}
            onPutNode={mutations.putNode}
            onClose={() => setSel(undefined)}
            onOpenDebug={(nid) => setDebugModalNodeId(nid)}
            onRunToNode={(nid) => void dry.runDryRun(nid)}
            onCopyEntry={mutations.copyEntry}
            onDuplicateNode={(nid) => mutations.duplicateNodes([nid])}
            onRemoveSelected={mutations.removeSelected}
            onFocusRoutePort={(nid, pid) => setSel({ node: nid, portId: pid })}
            onRequestDeleteRule={mutations.handleRequestDeleteRule}
          />
        )}
      </div>

      <EditorIssuesDock
        graph={graph}
        revId={revId}
        issues={issues}
        problem={problem}
        conflict={conflict}
        collapsed={issuesCollapsed}
        onToggleCollapsed={() => setIssuesCollapsed((prev) => !prev)}
        kindName={kindName}
        onSelect={setSel}
        onFocusNode={(nid) => canvasRef.current?.focusNode(nid)}
      />

      {replay.replaySummary && replay.replayPanelExpanded && (
        <ReplayWorkspacePanel
          workflowId={wf.workflow_id}
          graph={displayGraph}
          summary={replay.replaySummary}
          units={catalog.units}
          selectedDate={replay.replaySelectedDate}
          onSelectDate={replay.handleSelectReplayDate}
          selectedRunId={replay.replaySelectedRunId}
          onSelectRunId={replay.setReplaySelectedRunId}
          onlyTradeRounds={replay.replayOnlyTradeRounds}
          onToggleOnlyTradeRounds={replay.handleToggleReplayOnlyTradeRounds}
          runDetail={replay.activeReplayRunDetail}
          runDetailLoading={replay.replayRunQuery.isLoading}
          runDetailError={
            replay.replayRunQuery.error instanceof ApiError
              ? replay.replayRunQuery.error.problem.message
              : null
          }
          focusedNodeId={replay.replayFocusedNodeId}
          focusedPortId={replay.replayFocusedPortId}
          onFocusNode={(nid, pid) => {
            replay.setReplayFocusedNodeId(nid);
            replay.setReplayFocusedPortId(pid);
            canvasRef.current?.focusNode(nid);
          }}
          onTraceMember={(subject) => {
            replay.setReplayStockInput("");
            replay.setReplayStockQuery("");
            replay.setReplayTracedSubject(subject);
          }}
        />
      )}

      {!replay.replaySummary && dry.dryRunResult && dry.dryDrawerExpanded && (
        <DryRunResultDrawer
          graph={graph}
          response={dry.dryRunResult}
          units={catalog.units}
          activeReportIndex={dry.dryReportIdx}
          onSelectReportIndex={dry.setDryReportIdx}
          focusedNodeId={dry.dryFocusedNodeId}
          onFocusNodeId={(nid) => {
            dry.setDryFocusedNodeId(nid);
            setSel({ node: nid });
            canvasRef.current?.focusNode(nid);
          }}
          onOpenDebugNode={
            readOnly
              ? undefined
              : (nid) => {
                  setSel({ node: nid });
                  setDebugModalNodeId(nid);
                }
          }
          onClose={() => dry.setDryDrawerExpanded(false)}
        />
      )}

      {debugModalNode && (
        <NodeDebugModal
          open={Boolean(debugModalNode)}
          onOpenChange={(open) => !open && setDebugModalNodeId(null)}
          workflowId={wf.workflow_id}
          graph={graph}
          node={debugModalNode}
          nodeTypes={nodeTypes}
          kindName={kindName}
          catalog={catalog}
          labelOf={label}
          issues={issues}
          warnings={warnings}
          dryRunReport={dry.activeDryReport}
          dryRunPending={dry.dryRunAction.pending}
          focusedPortId={
            sel && "node" in sel && sel.node === debugModalNode.node_id ? sel.portId : undefined
          }
          onFocusPort={(portId) => setSel({ node: debugModalNode.node_id, portId })}
          onChangeNode={(patch) => mutations.putNode(debugModalNode.node_id, patch)}
          onDeleteRule={(portId) => mutations.handleRequestDeleteRule(debugModalNode.node_id, portId)}
          onRunToNode={() => void dry.runDryRun(debugModalNode.node_id)}
          onSelectNode={(nextId) => {
            setSel({ node: nextId });
            setDebugModalNodeId(nextId);
            canvasRef.current?.focusNode(nextId);
          }}
          hasTradePath={
            debugModalNode.config.kind === "trigger"
              ? entryHasTradePath(graph, debugModalNode.node_id)
              : true
          }
        />
      )}

      <CanvasContextMenus
        menu={menu}
        setMenu={setMenu}
        graph={graphRef.current}
        selectedIds={selectedIds}
        hasClipboard={Boolean(mutations.clipboardRef.current?.nodes.length)}
        quickAddSource={quickAddSource}
        quickAddTypes={quickAddTypes}
        insertEdgeTarget={insertEdgeTarget}
        insertEdgeTypes={insertEdgeTypes}
        kindName={kindName}
        getViewportCenter={() => canvasRef.current?.getViewportCenter() ?? { x: 248, y: 48 }}
        onFitCanvas={() => canvasRef.current?.fit()}
        onCreateNodeAt={mutations.createNodeAt}
        onCopyNodes={mutations.copyNodesToClipboard}
        onDuplicateNodes={mutations.duplicateNodes}
        onOpenDebugNode={(nid) => {
          setSel({ node: nid });
          setDebugModalNodeId(nid);
        }}
        onRunToNode={(nid) => void dry.runDryRun(nid)}
        onSelectDownstream={mutations.selectDownstreamBranch}
        onCloneDownstream={mutations.cloneDownstreamBranch}
        onDeleteNodes={mutations.deleteNodes}
        onDeleteEdge={mutations.handleDeleteEdge}
        onAddAnnotation={mutations.addAnnotation}
        onPasteClipboard={mutations.pasteClipboard}
        onAutoLayout={() => mutations.handleAutoLayout(json)}
      />

      <EditorDialogs
        graph={graph}
        labelOf={label}
        pendingPortChoice={mutations.pendingPortChoice}
        onClearPortChoice={() => mutations.setPendingPortChoice(null)}
        pendingSecondRuleNodeId={mutations.pendingSecondRuleNodeId}
        onClearSecondRule={() => mutations.setPendingSecondRuleNodeId(null)}
        onConfirmSecondRuleMode={mutations.confirmCanvasSecondRuleMode}
        pendingRuleDelete={mutations.pendingRuleDelete}
        onClearRuleDelete={() => mutations.setPendingRuleDelete(null)}
        onConfirmRuleDelete={mutations.confirmDeleteRule}
        pendingLeave={pendingLeave}
        hasServerDraft={hasServerDraft}
        onClearLeave={() => setPendingLeave(null)}
        onConfirmLeave={() => {
          const proceed = pendingLeave;
          setPendingLeave(null);
          if (autosaveTimerRef.current) {
            clearTimeout(autosaveTimerRef.current);
            autosaveTimerRef.current = null;
          }
          if (hasServerDraft || dirty) {
            const nextVersion = ++draftVersionRef.current;
            void api.discardWorkflowDraft(wf.workflow_id, nextVersion).catch(() => {});
          }
          releaseGuard();
          proceed?.();
        }}
      />
    </div>
  );
}
