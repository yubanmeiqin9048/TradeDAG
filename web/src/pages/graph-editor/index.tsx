import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowUpRight,
  BoxSelect,
  ChevronDown,
  ChevronUp,
  CircleExclamationPoint,
  CircleHelp,
  ClipboardPaste,
  Columns3,
  Copy,
  GitBranch,
  LayoutGrid,
  Maximize,
  Network,
  Pencil,
  Play,
  Plus,
  Redo2,
  Save,
  ShieldCheck,
  StickyNote,
  Trash2,
  Undo2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";

import { ApiError, newCommandKey, type Problem } from "@/api/client";
import {
  formulasListQueryOptions,
  queryKeys,
  strategiesQueryOptions,
  unitsPageQueryOptions,
  watchlistsQueryOptions,
} from "@/api/queries";
import {
  api,
  type CanvasReplayRequest,
  type CanvasReplaySessionSummary,
  type DryRunEventSample,
  type DryRunResponse,
  type EntryImpact,
  type NodeType,
  type Revision,
  type Subject,
  type Workflow,
} from "@/api/resources";
import {
  DryRunResultDrawer,
  buildDryRunOverlay,
  buildEventSampleInput,
  type ManualSampleDraft,
} from "./dry-run-panel";
import { DryRunControl } from "./dry-run-popover";
import { NodeDebugModal } from "./node-debug-modal";
import { QuickNodePalette } from "./quick-node-palette";
import {
  ReplayStockSearchForm,
  ReplayStockTraceFloatingPanel,
  ReplaySummaryStrip,
  ReplayWorkspacePanel,
  buildReplayPathHighlight,
  buildReplayRunOverlay,
  subjectKey,
} from "./replay-panel";
import { ReplayControl } from "./replay-popover";
import { EntryImpactPopover, summarizeEntryImpact } from "@/components/entry-impact";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction, useCommand } from "@/hooks/use-command";
import { useUnsavedGuard } from "@/hooks/use-unsaved-guard";
import { shortId } from "@/lib/format";
import { useOrigin } from "@/lib/return-link";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  autoLayoutGraph,
  blankGraph,
  canConnectPorts,
  cloneSubgraph,
  compatibleInputPorts,
  createAnnotation,
  defaultConfig,
  entryHasTradePath,
  defaultInputPort,
  defaultOutputPort,
  downstreamNodes,
  findPort,
  insertNodeOnEdge,
  insertableKindsForEdge,
  newId,
  nodeHeight,
  nodeWidth,
  placeBranchChild,
  placeNewNode,
  reachableNodes,
  reconnectEdge,
  removeAnnotation,
  removeEdge,
  removeNodes,
  updateAnnotation,
  type AnnotationKind,
  type CanvasAnnotation,
  type DraftNode,
  type Edge,
  type Graph,
  type GraphWarning,
  type NodeConfig,
  type NodeKind,
  type PortDescriptor,
} from "@/lib/graph";
import { TRADE_ACTION_LABEL } from "@/lib/labels";
import { nodeDisplayTitle, nodeSummary, nodeSummaryLines } from "@/lib/node-summary";
import {
  ROUTE_MODES,
  addRouteRule,
  connectedRuleImpact,
  removeRouteRule,
  renameRouteRule,
} from "@/lib/route-rules";
import { cn } from "@/lib/utils";

import {
  Canvas,
  KindIcon,
  NODE_H,
  NODE_W,
  normalizeNodeSelection,
  selectedNodeIds,
  type CanvasContextMenuEvent,
  type CanvasHandle,
  type Overlay,
  type Selection,
  type TriggerNodeOverlay,
} from "./canvas";
import { NodeForm, type Catalog } from "./node-form";

const MAX_HISTORY = 50;
const DRAFT_AUTOSAVE_MS = 300;
const GRAPH_INSPECT_DEBOUNCE_MS = 120;

function normalizeGraphNodes(g: Graph): Graph {
  return {
    ...blankGraph(),
    ...g,
    nodes: (g.nodes ?? []).map((n) => ({ ...n, name: n.name ?? "" })),
    edges: g.edges ?? [],
    annotations: g.annotations ?? [],
  };
}

function toDraft(r: Revision): Graph {
  return normalizeGraphNodes(structuredClone(r.graph) as unknown as Graph);
}

/** 仅含节点逻辑配置与连线的结构指纹；拖动改坐标不会改变它，避免触发入口影响重查与重复校验。 */
function structureOf(g: Graph): string {
  return JSON.stringify({
    nodes: g.nodes.map(({ node_id, enabled, config }) => ({ node_id, enabled, config })),
    edges: g.edges,
  });
}

const PASTE_OVERLAP_TOLERANCE = 16;
const PASTE_OVERLAP_STEP = 24;
const PASTE_OVERLAP_MAX_STEPS = 20;

function pasteAnchorWorld(
  canvas: CanvasHandle | null,
  targetWorld?: { x: number; y: number },
): { x: number; y: number } {
  if (targetWorld) return targetWorld;
  const pointer = canvas?.getPointerWorldPos();
  if (pointer) return pointer;
  const center = canvas?.getViewportCenter() ?? { x: 248, y: 48 };
  return { x: center.x + NODE_W / 2, y: center.y + NODE_H / 2 };
}

function avoidPasteOverlap(
  existing: readonly DraftNode[],
  pasted: readonly DraftNode[],
  offset: { dx: number; dy: number },
): { dx: number; dy: number } {
  let { dx, dy } = offset;
  const overlapsExisting = (ox: number, oy: number) =>
    pasted.some((cn) =>
      existing.some(
        (en) =>
          Math.abs(en.x - (cn.x + ox)) < PASTE_OVERLAP_TOLERANCE &&
          Math.abs(en.y - (cn.y + oy)) < PASTE_OVERLAP_TOLERANCE,
      ),
    );
  let steps = 0;
  while (overlapsExisting(dx, dy) && steps < PASTE_OVERLAP_MAX_STEPS) {
    dx += PASTE_OVERLAP_STEP;
    dy += PASTE_OVERLAP_STEP;
    steps += 1;
  }
  return { dx, dy };
}

function CanvasMenu({ x, y, label, onClose, children, className }: {
  x: number;
  y: number;
  label: string;
  onClose: () => void;
  children: ReactNode;
  className: string;
}) {
  const anchor = useMemo(() => ({ getBoundingClientRect: () => new DOMRect(x, y, 0, 0) }), [x, y]);
  return (
    <DropdownMenu open modal={false} onOpenChange={(open) => !open && onClose()}>
      <DropdownMenuContent anchor={anchor} align="start" sideOffset={0} aria-label={label} className={className}>
        {children}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** 离开编辑器前的异步确认守卫：无未保存修改时立即执行，有修改时弹出确认弹窗。 */
export type LeaveGuard = (proceed: () => void) => void;

export interface StudioEditorNav {
  left?: ReactNode;
  center?: ReactNode;
  rightBefore?: ReactNode;
  rightAfter?: ReactNode;
}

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
  /** 从外部深链跳入时预选并聚焦的节点。 */
  initialNodeId?: string;
  onSaved: () => void;
  onClose: () => void;
  leaveGuard?: RefObject<LeaveGuard | null>;
  /** 嵌入统一工作室顶栏时的插槽；省略时使用独立顶栏（便于单测与独立嵌入）。 */
  studioNav?: StudioEditorNav;
  /** 已归档工作流仅允许查看画布与节点配置，不允许修改草稿或发布。 */
  readOnly?: boolean;
  /** 触发入口节点顶栏状态胶囊数据。 */
  triggerOverlay?: Map<string, TriggerNodeOverlay>;
  /** 顶部状态横幅（如全局暂停或归档提示）。 */
  banners?: ReactNode;
}) {
  const base = useMemo(() => toDraft(revision), [revision]);

  const [graph, setGraph] = useState(base);
  const [past, setPast] = useState<Graph[]>([]);
  const [future, setFuture] = useState<Graph[]>([]);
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
  const clipboardRef = useRef<{ nodes: DraftNode[]; edges: Edge[]; pasteCount: number } | null>(null);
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
  type InsertNodeOpts = {
    connectFrom?: string;
    sourcePortId?: string;
    avoidOverlap?: boolean;
    insertEdgeId?: string;
  };
  const [pendingPortChoice, setPendingPortChoice] = useState<{
    targetLabel: string;
    ports: PortDescriptor[];
    onPick: (portId: string) => void;
  } | null>(null);
  const [pendingSecondRuleNodeId, setPendingSecondRuleNodeId] = useState<string | null>(null);
  const [menu, setMenu] = useState<
    | CanvasContextMenuEvent
    | {
        kind: "quick";
        clientX: number;
        clientY: number;
        worldPos?: { x: number; y: number };
        sourceId?: string;
        sourcePortId?: string;
      }
    | {
        kind: "insert-edge";
        edgeId: string;
        clientX: number;
        clientY: number;
      }
    | "add"
    | null
  >(null);
  const quickAdd = menu && menu !== "add" && menu.kind === "quick" ? menu : null;
  const insertEdgeMenu = menu && menu !== "add" && menu.kind === "insert-edge" ? menu : null;
  const contextMenu =
    menu && menu !== "add" && menu.kind !== "quick" && menu.kind !== "insert-edge" ? menu : null;
  const [checked, setChecked] = useState<string>();
  const [debugModalNodeId, setDebugModalNodeId] = useState<string | null>(null);
  const [dryDrawerExpanded, setDryDrawerExpanded] = useState(false);
  const [issuesCollapsed, setIssuesCollapsed] = useState(false);
  const [drySessionActive, setDrySessionActive] = useState(false);
  const [pendingLeave, setPendingLeave] = useState<(() => void) | null>(null);
  const [pendingRuleDelete, setPendingRuleDelete] = useState<{
    nodeId: string;
    portId: string;
    ruleName: string;
  } | null>(null);
  const strategies = useQuery(strategiesQueryOptions());
  const units = useQuery(unitsPageQueryOptions({ limit: 100 }));
  const formulas = useQuery(formulasListQueryOptions(100));
  const watchlists = useQuery(watchlistsQueryOptions());

  const drySessionIdRef = useRef<string>(
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `dry-${Date.now()}-${Math.random().toString(36).slice(2)}`,
  );
  const drySessionActiveRef = useRef(false);
  const triggerIds = useMemo(
    () => graph.nodes.filter((n) => n.config.kind === "trigger").map((n) => n.node_id),
    [graph.nodes],
  );
  const [dryEntryId, setDryEntryId] = useState<string>(() => triggerIds[0] ?? "all");
  const [dryRealSamples, setDryRealSamples] = useState<DryRunEventSample[]>([]);
  const [drySampleId, setDrySampleId] = useState<string>("");
  const [dryManualDraft, setDryManualDraft] = useState<ManualSampleDraft>({
    market: "SH",
    code: "600519",
    eventTime: "",
    side: "buy",
    fillPrice: "10.00",
    fillShares: "100",
    unitId: "",
  });
  const [dryRunResult, setDryRunResult] = useState<DryRunResponse | null>(null);
  const [dryReportIdx, setDryReportIdx] = useState(0);
  const [dryFocusedNodeId, setDryFocusedNodeId] = useState<string | null>(null);
  const dryRunAction = useAction(api.dryRunWorkflow);
  const dryResetAction = useAction(api.resetDryRunSession);

  const [replaySummary, setReplaySummary] = useState<CanvasReplaySessionSummary | null>(null);
  const [replayPanelExpanded, setReplayPanelExpanded] = useState(true);
  const [replaySelectedDate, setReplaySelectedDate] = useState<string>("");
  const [replaySelectedRunId, setReplaySelectedRunId] = useState<string | null>(null);
  const [replayOnlyTradeRounds, setReplayOnlyTradeRounds] = useState(false);
  const [replayFocusedNodeId, setReplayFocusedNodeId] = useState<string | null>(null);
  const [replayFocusedPortId, setReplayFocusedPortId] = useState<string | undefined>(undefined);
  const [replayStockInput, setReplayStockInput] = useState("");
  const [replayStockQuery, setReplayStockQuery] = useState("");
  const [replayTracedSubject, setReplayTracedSubject] = useState<Subject | undefined>(undefined);
  const activeReplaySessionRef = useRef<string | null>(null);
  const inflightReplaySessionRef = useRef<string | null>(null);
  const replayAbortRef = useRef<AbortController | null>(null);
  const replayCancelledRef = useRef(false);
  const [replayPending, setReplayPending] = useState(false);
  const [replayCancelling, setReplayCancelling] = useState(false);
  const [replayError, setReplayError] = useState<ApiError | undefined>(undefined);
  const replayDeleteAction = useAction(api.deleteCanvasReplay);
  const replaySaveReportCmd = useCommand(api.saveCanvasReplayReport);
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const origin = useOrigin();

  const replayRunQuery = useQuery({
    queryKey: queryKeys.replay.run(
      wf.workflow_id,
      replaySummary?.session_id ?? "",
      replaySelectedRunId ?? "",
    ),
    queryFn: ({ signal }) =>
      api.getCanvasReplayRun(
        wf.workflow_id,
        replaySummary!.session_id,
        replaySelectedRunId!,
        signal,
      ),
    enabled: Boolean(replaySummary && replaySelectedRunId),
  });
  const activeReplayRunDetail =
    replaySummary &&
    replaySelectedRunId &&
    replayRunQuery.data?.session_id === replaySummary.session_id &&
    replayRunQuery.data.run.run_id === replaySelectedRunId
      ? replayRunQuery.data
      : undefined;

  const replayStockTraceQuery = useQuery({
    queryKey: queryKeys.replay.stockTrace(
      wf.workflow_id,
      replaySummary?.session_id ?? "",
      replaySelectedRunId ?? "",
      replayStockQuery,
    ),
    queryFn: ({ signal }) =>
      api.traceCanvasReplayRunStock(
        wf.workflow_id,
        replaySummary!.session_id,
        replaySelectedRunId!,
        replayStockQuery,
        signal,
      ),
    enabled: Boolean(replaySummary && replaySelectedRunId && replayStockQuery),
  });
  const activeReplayStockTrace =
    replayStockQuery &&
    replayStockTraceQuery.data?.run_id === replaySelectedRunId
      ? replayStockTraceQuery.data
      : undefined;

  const replayTracedKey = replayTracedSubject ? subjectKey(replayTracedSubject) : "";
  const replayMemberTraceQuery = useQuery({
    queryKey: queryKeys.replay.memberTrace(
      wf.workflow_id,
      replaySummary?.session_id ?? "",
      replaySelectedRunId ?? "",
      replayTracedKey,
    ),
    queryFn: ({ signal }) =>
      api.canvasReplayMemberTrace(
        wf.workflow_id,
        replaySummary!.session_id,
        replaySelectedRunId!,
        replayTracedSubject!,
        signal,
      ),
    enabled: Boolean(replaySummary && replaySelectedRunId && replayTracedSubject),
  });
  const activeReplayMemberTrace =
    replayTracedSubject &&
    replayMemberTraceQuery.data?.run_id === replaySelectedRunId
      ? replayMemberTraceQuery.data
      : undefined;

  const replayPathHighlight = useMemo(
    () =>
      replaySummary
        ? buildReplayPathHighlight(activeReplayStockTrace, activeReplayMemberTrace)
        : undefined,
    [replaySummary, activeReplayStockTrace, activeReplayMemberTrace],
  );

  useEffect(() => {
    if (dryEntryId === "all") return;
    if (!triggerIds.includes(dryEntryId)) {
      setDryEntryId(triggerIds[0] ?? "all");
    }
  }, [dryEntryId, triggerIds]);

  useEffect(() => {
    const sid = drySessionIdRef.current;
    const wid = wf.workflow_id;
    return () => {
      if (drySessionActiveRef.current) {
        void api.resetDryRunSession(wid, sid).catch(() => undefined);
      }
      if (activeReplaySessionRef.current) {
        void api.deleteCanvasReplay(wid, activeReplaySessionRef.current).catch(() => undefined);
      }
    };
  }, [wf.workflow_id]);

  const activeDryReport = dryRunResult ? (dryRunResult.reports[dryReportIdx] ?? dryRunResult.reports[0]) : undefined;

  const displayGraph = useMemo(() => {
    if (replaySummary?.source_kind === "revision" && activeReplayRunDetail) {
      return normalizeGraphNodes(activeReplayRunDetail.graph as unknown as Graph);
    }
    return graph;
  }, [replaySummary?.source_kind, activeReplayRunDetail, graph]);

  const overlay = useMemo(() => {
    if (activeReplayRunDetail) {
      return buildReplayRunOverlay(displayGraph, activeReplayRunDetail);
    }
    if (activeDryReport) {
      return buildDryRunOverlay(graph, activeDryReport);
    }
    const g = structuralSnapshot.graph;
    const entries = g.nodes.filter((n) => n.config.kind === "trigger").map((n) => n.node_id);
    const reachable = reachableNodes(g, entries);
    const statuses = new Map<string, Overlay>();
    for (const node of g.nodes) {
      if (!reachable.has(node.node_id)) statuses.set(node.node_id, { label: "未参与运行", tone: "mute", quiet: true });
    }
    return statuses;
  }, [activeReplayRunDetail, displayGraph, activeDryReport, graph, structuralSnapshot]);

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
  const json = JSON.stringify(graph);
  const dirty = json !== baseline;
  const hasUnsavedChanges = dirty || hasServerDraft;
  const releaseGuard = useUnsavedGuard(hasUnsavedChanges, `工作流「${wf.name}」节点图`);
  const structuralDirty = structure !== baseStructure;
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
    if (!dirty) return;
    if (!localEditedRef.current) return;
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
    setPast([]);
    setFuture([]);
    setChecked(undefined);
    check.reset();
    save.reset();
    setSel(undefined);
    toast.info("已放弃草稿", "画布已恢复为最近保存的正式修订");
  };

  const pushHistory = (prevGraph: Graph) => {
    localEditedRef.current = true;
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
    localEditedRef.current = true;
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
    localEditedRef.current = true;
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
    const measuredSizes = canvasRef.current?.getMeasuredSizes();
    const next = autoLayoutGraph(graph, measuredSizes);
    if (JSON.stringify(next) === json) return;
    pushHistory(graph);
    setGraph(next);
    toast.info("已按数据流向自动排版", "可按 Ctrl+Z 撤销恢复原位置");
  };

  const summary = (id: string): string => {
    const c = graph.nodes.find((n) => n.node_id === id)?.config;
    return c ? nodeSummary(c, catalog) : "";
  };

  const createNodeAt = (
    kind: NodeKind,
    pos: { x: number; y: number },
    opts?: InsertNodeOpts,
  ) => {
    insertNode(defaultConfig(kind), pos, opts);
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

  /** 面板点击添加：若当前单选节点与新类型兼容，放在其右侧并自动连线；否则落在当前视口中心并避让重叠。 */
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

  const runDryRun = async (targetNodeId?: string) => {
    const sourceKind = hasUnsavedChanges ? "draft" : "revision";
    const entryForReq = targetNodeId
      ? dryEntryId === "all"
        ? undefined
        : dryEntryId
      : dryEntryId || undefined;
    const chosenEntryNode =
      entryForReq && entryForReq !== "all"
        ? graph.nodes.find((n) => n.node_id === entryForReq)
        : undefined;
    const samplePayload = buildEventSampleInput(
      chosenEntryNode,
      drySampleId,
      dryRealSamples,
      dryManualDraft,
      catalog.watchlists ?? [],
      catalog.units,
    );
    const res = await dryRunAction.run(wf.workflow_id, {
      graph,
      source_kind: sourceKind,
      session_id: drySessionIdRef.current,
      entry_id: entryForReq ?? null,
      target_node_id: targetNodeId ?? null,
      event_sample: samplePayload ?? null,
      event_samples: {},
    });
    if (!res) {
      if (dryRunAction.error?.problem.message) {
        toast.error("试运行未通过", dryRunAction.error.problem.message);
      }
      return;
    }
    if (res.mode === "single") {
      drySessionActiveRef.current = true;
      setDrySessionActive(true);
    }
    setDryRunResult(res);
    setDryReportIdx(0);
    setDryFocusedNodeId(targetNodeId ?? null);
    if (!debugModalNodeId) {
      setDryDrawerExpanded(true);
    }
  };

  const resetDryRun = async () => {
    await dryResetAction.run(wf.workflow_id, drySessionIdRef.current);
    drySessionActiveRef.current = false;
    setDrySessionActive(false);
    setDryRunResult(null);
    setDryFocusedNodeId(null);
    toast.success("已重置试运行状态", "临时股票池、来源进度与条件历史均已清空");
  };

  useEffect(
    () => () => {
      replayAbortRef.current?.abort();
    },
    [],
  );

  const cancelCanvasReplay = async () => {
    const sid = inflightReplaySessionRef.current;
    const controller = replayAbortRef.current;
    replayCancelledRef.current = true;
    setReplayCancelling(true);
    controller?.abort();
    try {
      await api.cancelCanvasReplay(wf.workflow_id, sid ? { session_id: sid } : null).catch(() => undefined);
    } finally {
      inflightReplaySessionRef.current = null;
      replayAbortRef.current = null;
      setReplayCancelling(false);
      setReplayPending(false);
      setReplayError(undefined);
    }
    toast.info("已取消画布回放");
  };

  const startCanvasReplay = async (body: CanvasReplayRequest): Promise<boolean> => {
    replayAbortRef.current?.abort();
    const controller = new AbortController();
    const targetSessionId =
      body.session_id && body.session_id.trim()
        ? body.session_id.trim()
        : (activeReplaySessionRef.current ?? `replay-${newCommandKey()}`);
    replayAbortRef.current = controller;
    inflightReplaySessionRef.current = targetSessionId;
    replayCancelledRef.current = false;
    setReplayPending(true);
    setReplayError(undefined);

    let res: CanvasReplaySessionSummary | undefined;
    try {
      res = await api.startCanvasReplay(
        wf.workflow_id,
        { ...body, session_id: targetSessionId },
        controller.signal,
      );
    } catch (err) {
      const wasAborted =
        replayCancelledRef.current ||
        controller.signal.aborted ||
        (err instanceof DOMException && err.name === "AbortError");
      if (!wasAborted) {
        const apiErr =
          err instanceof ApiError
            ? err
            : new ApiError(0, { code: "read_failed", message: "请求未完成" });
        setReplayError(apiErr);
        toast.error("画布回放未通过", apiErr.problem.message);
      }
      return false;
    } finally {
      if (replayAbortRef.current === controller) {
        replayAbortRef.current = null;
        inflightReplaySessionRef.current = null;
        setReplayPending(false);
      }
    }

    activeReplaySessionRef.current = res.session_id;
    replaySaveReportCmd.reset();
    setReplaySummary(res);
    setReplayPanelExpanded(true);
    setReplayOnlyTradeRounds(false);
    setReplayFocusedNodeId(null);
    setReplayFocusedPortId(undefined);
    setReplayStockInput("");
    setReplayStockQuery("");
    setReplayTracedSubject(undefined);
    const firstDay = res.days.find((d) => d.rounds.length > 0) ?? res.days[0];
    setReplaySelectedDate(firstDay?.trading_date ?? "");
    setReplaySelectedRunId(firstDay?.rounds[0]?.run_id ?? null);
    setDryDrawerExpanded(false);
    return true;
  };

  const handleSelectReplayDate = (nextDate: string) => {
    setReplaySelectedDate(nextDate);
    if (!replaySummary) return;
    const day = replaySummary.days.find((d) => d.trading_date === nextDate);
    if (!day) {
      setReplaySelectedRunId(null);
      return;
    }
    const candidates = replayOnlyTradeRounds
      ? day.rounds.filter((r) => r.has_trade_action)
      : day.rounds;
    const nextRun = candidates[0] ?? day.rounds[0];
    setReplaySelectedRunId(nextRun?.run_id ?? null);
  };

  const handleToggleReplayOnlyTradeRounds = (next: boolean) => {
    setReplayOnlyTradeRounds(next);
    if (!next || !replaySummary) return;
    const day =
      replaySummary.days.find((d) => d.trading_date === replaySelectedDate) ??
      replaySummary.days[0];
    if (!day) return;
    const curRound = day.rounds.find((r) => r.run_id === replaySelectedRunId);
    if (!curRound || !curRound.has_trade_action) {
      const firstActionRound = day.rounds.find((r) => r.has_trade_action);
      if (firstActionRound) {
        setReplaySelectedRunId(firstActionRound.run_id);
      }
    }
  };

  const clearCanvasReplay = async () => {
    const sid = replaySummary?.session_id ?? activeReplaySessionRef.current;
    if (sid) {
      await replayDeleteAction.run(wf.workflow_id, sid);
    }
    activeReplaySessionRef.current = null;
    setReplaySummary(null);
    setReplaySelectedDate("");
    setReplaySelectedRunId(null);
    setReplayFocusedNodeId(null);
    setReplayFocusedPortId(undefined);
    setReplayStockInput("");
    setReplayStockQuery("");
    setReplayTracedSubject(undefined);
    setReplayError(undefined);
    replaySaveReportCmd.reset();
    toast.info("已清除画布回放会话");
  };

  const promoteCanvasReplay = async () => {
    if (!replaySummary || replaySaveReportCmd.pending) return;
    const saved = await replaySaveReportCmd.run(wf.workflow_id, replaySummary.session_id);
    if (!saved) return;
    if (autosaveTimerRef.current) {
      clearTimeout(autosaveTimerRef.current);
      autosaveTimerRef.current = null;
      const nextVersion = ++draftVersionRef.current;
      void api
        .saveWorkflowDraft(wf.workflow_id, {
          base_revision_id: revId,
          draft_version: nextVersion,
          graph,
        })
        .catch(() => undefined);
    }
    void queryClient.invalidateQueries({ queryKey: queryKeys.backtests.all });
    toast.success("已保存为正式回测报告", saved.name);
    releaseGuard();
    void navigate({
      to: "/backtests/$reportId",
      params: { reportId: saved.report_id },
      search: origin.startsWith("/workflows") ? { from: origin } : {},
    });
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
        if (sel) {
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
          removeSelected();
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

  const selectedIds = selectedNodeIds(sel);
  const node = sel && "node" in sel ? graph.nodes.find((n) => n.node_id === sel.node) : undefined;

  const quickAddSource = quickAdd?.sourceId
    ? graph.nodes.find((n) => n.node_id === quickAdd.sourceId)
    : undefined;
  const quickAddPort = quickAddSource && (quickAdd?.sourcePortId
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
  const debugModalNode = debugModalNodeId
    ? graph.nodes.find((n) => n.node_id === debugModalNodeId)
    : undefined;

  const nodeIssues = node ? issues.filter((i) => i.node_id === node.node_id) : [];

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header
        className={cn(
          "flex min-h-[48px] flex-none flex-wrap items-center gap-x-2 gap-y-1.5 border-b border-border bg-card px-3 py-1.5 sm:px-4",
          studioNav && "lg:h-12 lg:flex-nowrap lg:justify-between lg:gap-x-2 lg:py-0",
        )}
      >
        {studioNav?.left ? (
          <div className="flex min-w-0 shrink items-center gap-1.5 overflow-hidden">
            {studioNav.left}
            {!readOnly && hasUnsavedChanges && (
              <>
                <Badge tone="draft" className="shrink-0">
                  未发布
                </Badge>
                {draftState === "saving" ? (
                  <span className="hidden shrink-0 text-2xs text-faint 2xl:inline">暂存中…</span>
                ) : hasServerDraft ? (
                  <span className="hidden shrink-0 text-2xs text-faint 2xl:inline">草稿已暂存</span>
                ) : null}
                <Tip content="放弃当前未发布草稿，恢复为最近正式修订">
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label="放弃草稿"
                    disabled={discardingDraft}
                    onClick={() => void discardDraft()}
                    className="h-7 shrink-0 px-1.5 text-2xs text-muted-foreground hover:text-fail-fg 2xl:px-2"
                  >
                    <span className="hidden 2xl:inline">放弃草稿</span>
                    <span className="2xl:hidden">放弃</span>
                  </Button>
                </Tip>
              </>
            )}
          </div>
        ) : (
          <>
            <Button size="sm" variant="ghost" onClick={close} className="-ml-1.5 shrink-0 text-foreground">
              <ArrowLeft />
              返回运行
            </Button>
            <span className="h-4 w-px flex-none bg-border-soft" aria-hidden />
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
              <span className="max-w-[180px] truncate text-[13px] font-semibold text-foreground">{wf.name}</span>
              <Tip content={`当前底稿修订：${revId}`}>
                <span className="hidden font-mono text-2xs text-faint xl:inline">
                  底稿 {shortId(revId, "r-")} · {graph.nodes.length} 节点 · {graph.edges.length} 连线
                </span>
              </Tip>
              {hasUnsavedChanges && (
                <>
                  <Badge tone="draft">未保存</Badge>
                  {draftState === "saving" ? (
                    <span className="text-2xs text-faint">暂存中…</span>
                  ) : hasServerDraft ? (
                    <span className="text-2xs text-faint">草稿已暂存</span>
                  ) : null}
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={discardingDraft}
                    onClick={() => void discardDraft()}
                    className="h-7 px-2 text-2xs text-muted-foreground hover:text-fail-fg"
                  >
                    放弃草稿
                  </Button>
                </>
              )}
            </div>
          </>
        )}

        {studioNav?.center && (
          <div className="mx-auto flex shrink-0 items-center lg:mx-1">{studioNav.center}</div>
        )}

        <div
          className={cn(
            "flex shrink-0 flex-wrap items-center gap-1 2xl:gap-1.5",
            studioNav && "lg:flex-nowrap",
            !studioNav?.center && "ml-auto",
          )}
        >
          {!readOnly && (
            <div className="flex flex-none items-center gap-0.5 border-r border-border-soft pr-1">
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
                  aria-label="自动排版"
                  disabled={graph.nodes.length === 0}
                  onClick={handleAutoLayout}
                  className="size-7 px-0 2xl:w-auto 2xl:px-2.5"
                >
                  <LayoutGrid />
                  <span className="hidden 2xl:inline">自动排版</span>
                </Button>
              </Tip>
            </div>
          )}

          {issues.length > 0 ? (
            <button
              type="button"
              onClick={() => {
                setIssuesCollapsed(false);
                const first = issues.find((i) => i.node_id || i.edge_id);
                if (first?.node_id) {
                  setSel(first.port_id ? { node: first.node_id, portId: first.port_id } : { node: first.node_id });
                  canvasRef.current?.focusNode(first.node_id);
                } else if (first?.edge_id) {
                  setSel({ edge: first.edge_id });
                }
              }}
              className="inline-flex cursor-pointer"
            >
              <Badge tone="fail">{issues.length} 个问题</Badge>
            </button>
          ) : problem ? (
            <button
              type="button"
              onClick={() => setIssuesCollapsed(false)}
              className="inline-flex cursor-pointer"
            >
              <Badge tone="fail">后端未通过</Badge>
            </button>
          ) : checked === structure ? (
            <span className="hidden px-1 text-2xs text-muted-foreground 2xl:inline">
              校验通过
            </span>
          ) : null}

          {warnings.length > 0 && (
            <Popover>
              <PopoverTrigger className="inline-flex cursor-pointer rounded-md focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none">
                <Badge tone="warn">{warnings.length} 项警告</Badge>
              </PopoverTrigger>
              <PopoverContent align="end" className="w-[340px] p-0">
                <div className="border-b border-border-soft bg-inset/60 px-3 py-2 text-xs font-semibold text-foreground">
                  规则检查警告（点击定位）
                </div>
                <ul className="max-h-64 divide-y divide-border-soft/80 overflow-y-auto">
                  {warnings.map((w, wi) => (
                    <li key={wi}>
                      <button
                        type="button"
                        onClick={() => {
                          setSel(w.port_id ? { node: w.node_id, portId: w.port_id } : { node: w.node_id });
                          canvasRef.current?.focusNode(w.node_id);
                        }}
                        className="flex w-full cursor-pointer items-start gap-2 px-3 py-2 text-left text-2xs transition-colors hover:bg-inset"
                      >
                        <AlertTriangle aria-hidden className="mt-0.5 size-3.5 shrink-0 text-warn" />
                        <span className="min-w-0 flex-1 leading-snug text-body">{w.message}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </PopoverContent>
            </Popover>
          )}

          {!readOnly && (
            <span className={cn("inline-flex", studioNav && "hidden 2xl:inline-flex")}>
              <EntryImpactPopover
                load={structuralDirty && issues.length === 0 ? preview : undefined}
                savedEntries={!dirty ? savedImpact : undefined}
              />
            </span>
          )}

          {studioNav?.rightBefore}

          {!readOnly && (
            <>
              <DryRunControl
                workflowId={wf.workflow_id}
                graph={graph}
                hasUnsavedChanges={hasUnsavedChanges}
                selectedEntryId={dryEntryId}
                onSelectEntryId={(next) => {
                  setDryEntryId(next);
                  setDryRealSamples([]);
                  setDrySampleId("");
                }}
                selectedSampleId={drySampleId}
                onSelectSampleId={setDrySampleId}
                realSamples={dryRealSamples}
                onSamplesLoaded={(samples) => {
                  setDryRealSamples(samples);
                  setDrySampleId(samples[0]?.sample_id ?? "manual");
                }}
                manualDraft={dryManualDraft}
                onChangeManualDraft={setDryManualDraft}
                units={catalog.units}
                pending={dryRunAction.pending}
                resetting={dryResetAction.pending}
                hasActiveSession={drySessionActive}
                onRun={() => void runDryRun()}
                onReset={() => void resetDryRun()}
              />

              <ReplayControl
                workflowId={wf.workflow_id}
                revisionId={revId}
                draftGraph={graph}
                savedGraph={formalGraphRef.current}
                hasUnsavedChanges={hasUnsavedChanges}
                units={catalog.units}
                sessionId={replaySummary?.session_id ?? null}
                pending={replayPending}
                cancelling={replayCancelling}
                clearing={replayDeleteAction.pending}
                errorMessage={replayError?.problem.message ?? null}
                onStartReplay={startCanvasReplay}
                onCancelReplay={() => void cancelCanvasReplay()}
                onClearReplay={() => void clearCanvasReplay()}
              />

              <Tip content="运行整图后端语义校验">
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label="后端校验"
                  pending={check.pending}
                  onClick={() => void runCheck()}
                >
                  <ShieldCheck className="size-4" />
                </Button>
              </Tip>

              <Popover>
                <Tip content="编排指南与快捷键">
                  <PopoverTrigger
                    render={
                      <Button size="icon" variant="ghost" aria-label="编排指南">
                        <CircleHelp />
                      </Button>
                    }
                  />
                </Tip>
                <PopoverContent align="end" className="w-80 p-4">
                  <h3 className="text-xs font-semibold">快捷编排与调试</h3>
                  <p className="mt-1 text-xs leading-relaxed text-faint">
                    编辑自动暂存为草稿，不影响线上运行；点击「发布新修订」后才对后续正式轮次生效。
                  </p>
                  <ul className="mt-3 flex flex-col gap-1.5 text-2xs text-body">
                    <li>• 按 <kbd className="rounded border bg-inset px-1 font-mono">/</kbd> 或双击画布空白处快捷搜索添加节点</li>
                    <li>• <strong>双击任意节点</strong>打开三栏调试视窗（输入 | 配置 | 输出）</li>
                    <li>• 从输出端口拖到空白处可就地新建并连接下游节点；拖动已有连线端点可换绑端口</li>
                    <li>• 悬停连线中点可插入节点或删除连线；<kbd className="rounded border bg-inset px-1 font-mono">Ctrl+S</kbd> 发布新修订</li>
                  </ul>
                </PopoverContent>
              </Popover>

              <Tip content="发布为正式新修订（Ctrl+S）">
                <Button
                  size="sm"
                  variant="primary"
                  aria-label={studioNav ? "发布新修订" : "保存为新修订"}
                  disabled={!canSave}
                  pending={save.pending}
                  pendingText="发布中…"
                  onClick={() => void runSave()}
                >
                  {!save.pending && <Save />}
                  {studioNav ? (
                    <>
                      <span className="hidden xl:inline">发布新修订</span>
                      <span className="xl:hidden">发布</span>
                    </>
                  ) : (
                    "保存为新修订"
                  )}
                </Button>
              </Tip>
            </>
          )}

          {studioNav?.rightAfter}
        </div>
      </header>

      {banners}

      {replaySummary && (
        <ReplaySummaryStrip
          summary={replaySummary}
          clearing={replayDeleteAction.pending}
          panelExpanded={replayPanelExpanded}
          onTogglePanel={() => setReplayPanelExpanded((prev) => !prev)}
          onClear={() => void clearCanvasReplay()}
          actionError={replaySaveReportCmd.error}
          actionsExtra={
            <Button
              type="button"
              size="sm"
              variant="secondary"
              pending={replaySaveReportCmd.pending}
              pendingText="转存中…"
              onClick={() => void promoteCanvasReplay()}
              className="h-6 gap-1 px-2 text-2xs"
            >
              {!replaySaveReportCmd.pending && <ArrowUpRight className="size-3" />}
              保存为正式报告
            </Button>
          }
          searchBar={
            <ReplayStockSearchForm
              inputValue={replayStockInput}
              activeQuery={replayStockQuery}
              disabled={!replaySelectedRunId}
              onInputChange={setReplayStockInput}
              onSubmit={(q) => {
                setReplayTracedSubject(undefined);
                setReplayStockQuery(q);
              }}
              onClear={() => {
                setReplayStockInput("");
                setReplayStockQuery("");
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
            highlight={replayPathHighlight}
            formulas={catalog.formulas}
            editable={!readOnly}
            topLeftPanel={
              !readOnly || replayStockQuery || replayTracedSubject ? (
                <div className="flex flex-col items-start gap-2">
                  {!readOnly && (
                    <QuickNodePalette
                      open={menu === "add"}
                      onOpenChange={(open) => setMenu(open ? "add" : null)}
                      nodeTypes={nodeTypes}
                      onAddNode={(kind) => addNode(kind)}
                      onAddAnnotation={(kind) => addAnnotation(kind)}
                    />
                  )}
                  {replaySummary && (replayStockQuery || replayTracedSubject) && (
                    <ReplayStockTraceFloatingPanel
                      graph={displayGraph}
                      kindName={kindName}
                      units={catalog.units}
                      stockQuery={replayStockQuery}
                      stockTrace={activeReplayStockTrace}
                      stockLoading={replayStockTraceQuery.isLoading}
                      stockError={
                        replayStockTraceQuery.error instanceof ApiError
                          ? replayStockTraceQuery.error.problem.message
                          : null
                      }
                      tracedSubject={replayTracedSubject}
                      memberTrace={activeReplayMemberTrace}
                      onJumpNode={(nid, pid) => {
                        setReplayPanelExpanded(true);
                        setReplayFocusedNodeId(nid);
                        setReplayFocusedPortId(pid);
                        canvasRef.current?.focusNode(nid);
                      }}
                      onClearStockSearch={() => {
                        setReplayStockInput("");
                        setReplayStockQuery("");
                      }}
                      onClearMemberTrace={() => setReplayTracedSubject(undefined)}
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
                    onClick={() => copyNodesToClipboard(selectedIds)}
                  >
                    <Copy className="size-3" />
                    复制
                  </Button>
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
              ) : undefined
            }
            bottomLeftPanel={
              dryRunResult && !dryDrawerExpanded && activeDryReport ? (
                <div className="flex items-center gap-2 rounded-lg border border-border bg-card/95 px-3 py-1.5 text-xs shadow-popover backdrop-blur-xs">
                  <Badge
                    tone={
                      activeDryReport.status === "succeeded"
                        ? "ok"
                        : activeDryReport.status === "partial"
                          ? "warn"
                          : "fail"
                    }
                  >
                    试运行
                  </Badge>
                  <span className="text-body">
                    {activeDryReport.entry_name} · {activeDryReport.node_results.length} 步
                  </span>
                  <Button
                    size="sm"
                    variant="secondary"
                    className="h-6 px-2 text-2xs"
                    onClick={() => setDryDrawerExpanded(true)}
                  >
                    展开明细
                  </Button>
                  <button
                    type="button"
                    aria-label="清除试运行叠加"
                    onClick={() => setDryRunResult(null)}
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
            onRunToNode={readOnly ? undefined : (nodeId) => void runDryRun(nodeId)}
            onAddRouteRule={readOnly ? undefined : handleAddRouteRule}
            onRenameRouteRule={readOnly ? undefined : handleRenameRouteRule}
            onUpdateAnnotation={readOnly ? undefined : handleUpdateAnnotation}
            onDeleteAnnotation={readOnly ? undefined : handleDeleteAnnotation}
            onSelect={(next) => {
              setSel(next);
              setMenu(null);
              if (next && "node" in next) {
                setDryFocusedNodeId(next.node);
                if (replaySummary) {
                  setReplayFocusedNodeId(next.node);
                  setReplayFocusedPortId(next.portId);
                }
              }
            }}
            onMoveNodes={readOnly ? undefined : moveNodes}
            onConnect={readOnly ? undefined : connect}
            onReconnectEdge={readOnly ? undefined : handleReconnectEdge}
            onDeleteEdge={readOnly ? undefined : handleDeleteEdge}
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
                    createNodeAt(kind, worldPos, { avoidOverlap: false });
                  }
            }
            onContextMenu={readOnly ? undefined : setMenu}
          />
        </div>

        {node && (
          <aside
            aria-label="检查器"
            className="absolute inset-y-2 right-2 z-30 flex w-[min(376px,calc(100%-16px))] flex-none flex-col overflow-hidden rounded-xl border border-border bg-card shadow-popover xl:static xl:inset-auto xl:z-auto xl:w-[368px] xl:rounded-none xl:border-0 xl:border-l xl:border-border-soft xl:shadow-none 2xl:w-[392px]"
          >
            <div className="flex flex-none flex-col gap-2 border-b border-border-soft px-3.5 py-2.5">
              <div className="flex min-w-0 items-center gap-2.5">
                <KindIcon
                  kind={node.config.kind}
                  action={node.config.kind === "trade" ? node.config.action : undefined}
                  className="size-7 shrink-0 rounded-lg"
                />
                <div className="group/title min-w-0 flex-1">
                  <div className="flex min-w-0 items-center gap-1">
                    {node.config.kind === "trigger" ? (() => {
                      const triggerConfig = node.config;
                      return (
                        <input
                          type="text"
                          aria-label="入口名称"
                          placeholder="触发入口"
                          value={triggerConfig.name}
                          disabled={readOnly}
                          onChange={(e) =>
                            putNode(node.node_id, { config: { ...triggerConfig, name: e.target.value } })
                          }
                          onKeyDown={(e) => {
                            if (e.key === "Enter") e.currentTarget.blur();
                          }}
                          className="-ml-1.5 min-w-0 flex-1 truncate rounded-md bg-transparent px-1.5 py-0.5 text-sm font-semibold text-foreground placeholder:text-foreground/75 transition-colors hover:bg-inset focus:bg-inset/70 focus:ring-1 focus:ring-ring focus:outline-none"
                        />
                      );
                    })() : (
                      <input
                        type="text"
                        aria-label="节点名称"
                        placeholder={
                          node.config.kind === "trade"
                            ? TRADE_ACTION_LABEL[node.config.action]
                            : kindName(node.config.kind)
                        }
                        value={node.name ?? ""}
                        disabled={readOnly}
                        onChange={(e) => putNode(node.node_id, { name: e.target.value })}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") e.currentTarget.blur();
                        }}
                        className="-ml-1.5 min-w-0 flex-1 truncate rounded-md bg-transparent px-1.5 py-0.5 text-sm font-semibold text-foreground placeholder:text-foreground transition-colors hover:bg-inset focus:bg-inset/70 focus:ring-1 focus:ring-ring focus:outline-none"
                      />
                    )}
                    {!readOnly && (
                      <Pencil
                        aria-hidden
                        className="pointer-events-none size-3 shrink-0 text-faint opacity-0 transition-opacity group-hover/title:opacity-100 group-focus-within/title:opacity-0"
                      />
                    )}
                  </div>
                  <Tip content={`节点标识：${node.node_id}`}>
                    <p className="truncate font-mono text-2xs text-faint">
                      {node.config.kind === "trade"
                        ? TRADE_ACTION_LABEL[node.config.action]
                        : kindName(node.config.kind)}
                      {" · "}
                      {shortId(node.node_id.replace(/^n_/, ""), "n-")}
                      {node.config.kind !== "trigger" && !node.enabled && " · 已停用"}
                    </p>
                  </Tip>
                </div>

                <div className="flex shrink-0 items-center gap-1">
                  {!readOnly && node.config.kind !== "trigger" && (
                    <Tip content={node.enabled ? "停用后本节点不参与运行" : "启用此节点"}>
                      <span className="mr-0.5 inline-flex shrink-0 items-center">
                        <Switch
                          size="sm"
                          aria-label="启用节点"
                          checked={node.enabled}
                          onCheckedChange={(checked) => putNode(node.node_id, { enabled: checked })}
                        />
                      </span>
                    </Tip>
                  )}
                  <Tip content="关闭检查器（Esc）">
                    <button
                      type="button"
                      aria-label="关闭检查器"
                      onClick={() => setSel(undefined)}
                      className="grid size-7 shrink-0 place-items-center rounded-md text-faint hover:bg-accent hover:text-foreground"
                    >
                      <X className="size-3.5" />
                    </button>
                  </Tip>
                </div>
              </div>

              {!readOnly && (
                <div className="flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="secondary"
                    aria-label="展开三栏调试"
                    className="h-6 flex-1 px-2 text-2xs"
                    onClick={() => setDebugModalNodeId(node.node_id)}
                  >
                    <Columns3 className="size-3" />
                    三栏调试
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    aria-label="运行到此节点"
                    pending={dryRunAction.pending}
                    pendingText="试算中…"
                    className="h-6 flex-1 px-2 text-2xs"
                    onClick={() => void runDryRun(node.node_id)}
                  >
                    {!dryRunAction.pending && <Play className="size-3" />}
                    试算到此
                  </Button>
                  {node.config.kind === "trigger" ? (
                    <Tip content="复制入口（含启动连线）">
                      <Button
                        size="icon"
                        variant="ghost"
                        className="size-6 shrink-0"
                        aria-label="复制入口"
                        onClick={() => copyEntry(node)}
                      >
                        <Copy className="size-3.5" />
                      </Button>
                    </Tip>
                  ) : (
                    <Tip content="克隆此节点（Ctrl+D）">
                      <Button
                        size="icon"
                        variant="ghost"
                        className="size-6 shrink-0"
                        aria-label="克隆节点"
                        onClick={() => duplicateNodes([node.node_id])}
                      >
                        <Copy className="size-3.5" />
                      </Button>
                    </Tip>
                  )}
                  <Tip content="删除节点（Delete / Backspace）">
                    <Button
                      size="icon"
                      variant="ghost"
                      className="size-6 shrink-0 hover:text-fail-fg"
                      aria-label="删除节点"
                      onClick={removeSelected}
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  </Tip>
                </div>
              )}
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3.5">
              <div className="flex flex-col gap-3.5">
                {!node.enabled && (
                  <Banner tone="mute" variant="inline">
                    当前节点已停用，轮次执行时不会参与计算。
                  </Banner>
                )}
                {nodeIssues.length > 0 && (
                  <div
                    role="alert"
                    className="rounded-lg border border-fail-border bg-fail-surface/75 px-3 py-2.5"
                  >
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
                hasTradePath={node.config.kind === "trigger" ? entryHasTradePath(graph, node.node_id) : true}
                editorContext={{
                  workflowId: wf.workflow_id,
                  nodeId: node.node_id,
                  graph,
                }}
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
                        warnings: warnings.filter((w) => w.node_id === node.node_id),
                      }
                    : undefined
                }
              />
              </div>
            </div>
          </aside>
        )}
      </div>

      {(issues.length > 0 || problem) && (
        <section
          aria-label="校验问题"
          className="flex max-h-40 flex-none flex-col border-t border-fail-border bg-card"
        >
          <div className="flex flex-none items-center justify-between gap-2 bg-fail-surface/65 px-4 py-1.5">
            <h3 className="flex items-center gap-2 text-2xs font-semibold text-fail-fg">
              <CircleExclamationPoint aria-hidden className="size-3.5" />
              <span>校验问题 {issues.length + (problem ? 1 : 0)}</span>
              <span className="font-normal text-muted-foreground">点击问题直达并选中对应节点或连线</span>
            </h3>
            <button
              type="button"
              aria-label={issuesCollapsed ? "展开校验问题" : "收起校验问题"}
              onClick={() => setIssuesCollapsed((prev) => !prev)}
              className="inline-flex h-5 cursor-pointer items-center gap-1 rounded px-1.5 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              {issuesCollapsed ? (
                <>
                  <span>展开</span>
                  <ChevronUp className="size-3" />
                </>
              ) : (
                <>
                  <span>收起</span>
                  <ChevronDown className="size-3" />
                </>
              )}
            </button>
          </div>
          {!issuesCollapsed && (
            <ul className="flex min-h-0 flex-col divide-y divide-border-soft/70 overflow-y-auto border-t border-border-soft px-4 py-1">
              {problem && (
                <li className="py-1 text-2xs text-fail-fg">
                  {conflict ? (
                    `预期修订 ${revId}，当前修订 ${problem.current_revision_id}。关闭编辑器载入最新修订后再改。`
                  ) : (
                    <button
                      type="button"
                      className={cn(
                        "flex w-full items-center gap-1.5 text-left text-2xs text-fail-fg",
                        (problem.node_id || problem.edge_id) && "cursor-pointer hover:underline",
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
                      <span>后端：{problem.message}</span>
                      {problem.port_id && (
                        <span className="font-mono text-faint">端口 {problem.port_id}</span>
                      )}
                      {problem.field && <span className="font-mono text-faint">{problem.field}</span>}
                    </button>
                  )}
                </li>
              )}
              {issues.map((i, k) => {
                const targetNode = i.node_id ? graph.nodes.find((n) => n.node_id === i.node_id) : undefined;
                const targetPort =
                  targetNode && i.port_id ? findPort(targetNode.config, i.port_id) : undefined;
                const nodeTitle = targetNode ? nodeDisplayTitle(targetNode, kindName) : i.node_id;
                const prefix = i.node_id
                  ? targetPort
                    ? `${nodeTitle} · ${targetPort.label}：`
                    : `${nodeTitle}：`
                  : i.edge_id
                    ? "连线："
                    : "";
                return (
                  <li key={k} className="py-1">
                    <button
                      type="button"
                      className={cn(
                        "flex w-full items-center gap-1.5 rounded px-1 py-0.5 text-left text-2xs transition-colors",
                        (i.node_id || i.edge_id) && "cursor-pointer hover:bg-inset",
                      )}
                      onClick={() => {
                        if (i.node_id) {
                          setSel(i.port_id ? { node: i.node_id, portId: i.port_id } : { node: i.node_id });
                          canvasRef.current?.focusNode(i.node_id);
                        } else if (i.edge_id) {
                          setSel({ edge: i.edge_id });
                        }
                      }}
                    >
                      {prefix && <span className="font-medium text-foreground">{prefix}</span>}
                      <span className="text-fail-fg">{i.message}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      )}

      {replaySummary && replayPanelExpanded && (
        <ReplayWorkspacePanel
          workflowId={wf.workflow_id}
          graph={displayGraph}
          summary={replaySummary}
          units={catalog.units}
          selectedDate={replaySelectedDate}
          onSelectDate={handleSelectReplayDate}
          selectedRunId={replaySelectedRunId}
          onSelectRunId={setReplaySelectedRunId}
          onlyTradeRounds={replayOnlyTradeRounds}
          onToggleOnlyTradeRounds={handleToggleReplayOnlyTradeRounds}
          runDetail={activeReplayRunDetail}
          runDetailLoading={replayRunQuery.isLoading}
          runDetailError={
            replayRunQuery.error instanceof ApiError
              ? replayRunQuery.error.problem.message
              : null
          }
          focusedNodeId={replayFocusedNodeId}
          focusedPortId={replayFocusedPortId}
          onFocusNode={(nid, pid) => {
            setReplayFocusedNodeId(nid);
            setReplayFocusedPortId(pid);
            canvasRef.current?.focusNode(nid);
          }}
          onTraceMember={(subject) => {
            setReplayStockInput("");
            setReplayStockQuery("");
            setReplayTracedSubject(subject);
          }}
        />
      )}

      {!replaySummary && dryRunResult && dryDrawerExpanded && (
        <DryRunResultDrawer
          graph={graph}
          response={dryRunResult}
          units={catalog.units}
          activeReportIndex={dryReportIdx}
          onSelectReportIndex={setDryReportIdx}
          focusedNodeId={dryFocusedNodeId}
          onFocusNodeId={(nid) => {
            setDryFocusedNodeId(nid);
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
          onClose={() => setDryDrawerExpanded(false)}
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
          dryRunReport={activeDryReport}
          dryRunPending={dryRunAction.pending}
          focusedPortId={
            sel && "node" in sel && sel.node === debugModalNode.node_id ? sel.portId : undefined
          }
          onFocusPort={(portId) => setSel({ node: debugModalNode.node_id, portId })}
          onChangeNode={(patch) => putNode(debugModalNode.node_id, patch)}
          onDeleteRule={(portId) => handleRequestDeleteRule(debugModalNode.node_id, portId)}
          onRunToNode={() => void runDryRun(debugModalNode.node_id)}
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

      {quickAdd && (
        <CanvasMenu
          x={quickAdd.clientX}
          y={quickAdd.clientY}
          label="快捷添加节点"
          onClose={() => setMenu(null)}
          className="flex max-h-[min(18rem,var(--available-height))] w-52 flex-col rounded-xl p-0"
        >
          <div className="border-b border-border-soft bg-inset px-3 py-1.5 text-2xs font-semibold text-muted-foreground">
            {quickAddSource ? `连接到「${kindName(quickAddSource.config.kind)}」下游` : "在此添加节点"}
          </div>
          <div className="flex flex-col gap-0.5 overflow-y-auto p-1.5">
            {quickAddTypes.map((t) => (
              <DropdownMenuItem
                key={t.kind}
                className="h-8 shrink-0 rounded-lg px-2"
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
                }}
              >
                <KindIcon kind={t.kind} className="size-5" />
                <span className="truncate">{t.name}</span>
              </DropdownMenuItem>
            ))}
            {quickAddTypes.length === 0 && (
              <p className="px-2 py-2 text-2xs text-faint">该节点没有可用的下游类型</p>
            )}
          </div>
        </CanvasMenu>
      )}

      {contextMenu && (
        <CanvasMenu
          x={contextMenu.clientX}
          y={contextMenu.clientY}
          label="画布快捷菜单"
          onClose={() => setMenu((current) => current === contextMenu ? null : current)}
          className="flex w-48 flex-col gap-0.5 rounded-xl p-1.5"
        >
          {contextMenu.kind === "node" ? (
            <>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  copyNodesToClipboard(ids);
                }}
              >
                <Copy className="size-3.5 text-muted-foreground" />
                <span className="flex-1">复制</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+C</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  duplicateNodes(ids);
                }}
              >
                <Copy className="size-3.5 text-muted-foreground" />
                <span className="flex-1">克隆</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+D</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  setMenu(null);
                  setSel({ node: contextMenu.nodeId });
                  setDebugModalNodeId(contextMenu.nodeId);
                }}
              >
                <Columns3 className="size-3.5 text-muted-foreground" />
                <span>三栏调试（输入/输出）</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  setMenu(null);
                  void runDryRun(contextMenu.nodeId);
                }}
              >
                <Play className="size-3.5 text-muted-foreground" />
                <span>运行到此节点</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => selectDownstreamBranch(contextMenu.nodeId)}
              >
                <Network className="size-3.5 text-muted-foreground" />
                <span>选中下游分支</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => cloneDownstreamBranch(contextMenu.nodeId)}
              >
                <GitBranch className="size-3.5 text-muted-foreground" />
                <span>克隆为新分支</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                danger
                className="h-7 px-2"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  update(removeNodes(graphRef.current, ids));
                  setSel(undefined);
                }}
              >
                <Trash2 className="size-3.5" />
                <span className="flex-1">删除</span>
                <span className="font-mono text-[10px] opacity-70">Del</span>
              </DropdownMenuItem>
            </>
          ) : contextMenu.kind === "edge" ? (
            <>
              {(() => {
                const edgeObj = graph.edges.find((e) => e.edge_id === contextMenu.edgeId);
                if (!edgeObj || edgeObj.kind !== "data") return null;
                return (
                  <>
                    <DropdownMenuItem
                      className="h-7 px-2"
                      onClick={() => {
                        setMenu({
                          kind: "insert-edge",
                          edgeId: contextMenu.edgeId,
                          clientX: contextMenu.clientX,
                          clientY: contextMenu.clientY,
                        });
                      }}
                    >
                      <Plus className="size-3.5 text-muted-foreground" />
                      <span>在此连线插入节点…</span>
                    </DropdownMenuItem>
                    <DropdownMenuSeparator />
                  </>
                );
              })()}
              <DropdownMenuItem
                danger
                className="h-7 px-2"
                onClick={() => handleDeleteEdge(contextMenu.edgeId)}
              >
                <Trash2 className="size-3.5" />
                <span className="flex-1">删除连线</span>
                <span className="font-mono text-[10px] opacity-70">Del</span>
              </DropdownMenuItem>
            </>
          ) : (
            <>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  setMenu({
                    kind: "quick",
                    clientX: contextMenu.clientX,
                    clientY: contextMenu.clientY,
                    worldPos: contextMenu.worldPos,
                  });
                }}
              >
                <Plus className="size-3.5 text-muted-foreground" />
                <span>在此添加节点…</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => addAnnotation("group", contextMenu.worldPos)}
              >
                <BoxSelect className="size-3.5 text-muted-foreground" />
                <span>添加分组框</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => addAnnotation("note", contextMenu.worldPos)}
              >
                <StickyNote className="size-3.5 text-muted-foreground" />
                <span>添加便签注释</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={!clipboardRef.current?.nodes.length}
                className="h-7 px-2"
                onClick={() => pasteClipboard(contextMenu.worldPos)}
              >
                <ClipboardPaste className="size-3.5 text-muted-foreground" />
                <span className="flex-1">粘贴</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+V</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => canvasRef.current?.fit()}
              >
                <Maximize className="size-3.5 text-muted-foreground" />
                <span className="flex-1">适应画布</span>
                <span className="font-mono text-[10px] text-faint">F</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={!graph.nodes.length}
                className="h-7 px-2"
                onClick={() => handleAutoLayout()}
              >
                <LayoutGrid className="size-3.5 text-muted-foreground" />
                <span>自动排版</span>
              </DropdownMenuItem>
            </>
          )}
        </CanvasMenu>
      )}

      {insertEdgeMenu && insertEdgeTarget && (
        <CanvasMenu
          x={insertEdgeMenu.clientX}
          y={insertEdgeMenu.clientY}
          label="在线上插入节点"
          onClose={() => setMenu((current) => (current === insertEdgeMenu ? null : current))}
          className="flex max-h-80 w-48 flex-col overflow-hidden rounded-xl"
        >
          <div className="border-b border-border-soft px-3 py-1.5 text-2xs font-medium text-muted-foreground">
            在此连线插入节点
          </div>
          <div className="flex flex-col gap-0.5 overflow-y-auto p-1.5">
            {insertEdgeTypes.map((t) => (
              <DropdownMenuItem
                key={t.kind}
                className="h-8 shrink-0 rounded-lg px-2"
                onClick={() => {
                  const kind = t.kind as NodeKind;
                  const src = graphRef.current.nodes.find((n) => n.node_id === insertEdgeTarget.source_node_id);
                  const tgt = graphRef.current.nodes.find((n) => n.node_id === insertEdgeTarget.target_node_id);
                  const mid =
                    src && tgt
                      ? { x: (src.x + tgt.x) / 2, y: (src.y + tgt.y) / 2 }
                      : { x: 248, y: 80 };
                  createNodeAt(kind, mid, { insertEdgeId: insertEdgeTarget.edge_id, avoidOverlap: false });
                }}
              >
                <KindIcon kind={t.kind} className="size-5" />
                <span className="truncate">{t.name}</span>
              </DropdownMenuItem>
            ))}
            {insertEdgeTypes.length === 0 && (
              <p className="px-2 py-2 text-2xs text-faint">该连线暂无可插入的中间节点</p>
            )}
          </div>
        </CanvasMenu>
      )}

      <Dialog open={!!pendingPortChoice} onOpenChange={(open) => !open && setPendingPortChoice(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>选择输入角色</DialogTitle>
            <DialogDescription>
              「{pendingPortChoice?.targetLabel}」存在多个可用输入角色，请选择本次连线的目标端口。
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            {pendingPortChoice?.ports.map((port) => (
              <button
                key={port.port_id}
                type="button"
                aria-label={port.label}
                className="grid cursor-pointer gap-0.5 rounded-lg border p-3 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => {
                  const pick = pendingPortChoice.onPick;
                  setPendingPortChoice(null);
                  pick(port.port_id);
                }}
              >
                <span className="text-sm font-medium">{port.label}</span>
                <span className="font-mono text-2xs text-faint">端口 {port.port_id}</span>
              </button>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={!!pendingSecondRuleNodeId} onOpenChange={(open) => !open && setPendingSecondRuleNodeId(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>选择匹配模式</DialogTitle>
            <DialogDescription>添加第二路普通规则前请选择匹配方式，之后可随时切换且保留规则与连线。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            {ROUTE_MODES.map(({ value, label, description }) => (
              <button
                key={value}
                type="button"
                aria-label={label}
                aria-describedby={`canvas-route-mode-${value}`}
                className="grid cursor-pointer gap-1 rounded-lg border p-3 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => confirmCanvasSecondRuleMode(value)}
              >
                <span className="text-sm font-medium">{label}</span>
                <span id={`canvas-route-mode-${value}`} className="text-xs leading-relaxed text-muted-foreground">
                  {description}
                </span>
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
        tone="danger"
        title="放弃未保存的修改？"
        description={
          hasServerDraft
            ? "草稿已自动暂存，直接刷新或重开编辑器可恢复；确认放弃将清除未保存草稿并返回运行页。"
            : "当前节点图有尚未保存的改动，离开后草稿不会被保留。"
        }
        confirmLabel="放弃修改"
        cancelLabel="继续编辑"
        onConfirm={() => {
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
