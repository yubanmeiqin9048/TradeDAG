import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  ChevronRight,
  GitFork,
  Layers,
  Maximize2,
  Minimize2,
  RotateCcw,
  Search,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { queryKeys, snapshotBatchQueryOptions } from "@/shared/api/queries";
import {
  api,
  type Batch,
  type Definition,
  type NodeResult,
  type Plan,
  type Revision,
  type RunStockTrace,
  type Subject,
  type TradingEnvironment,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { beijingTime, shortId } from "@/shared/lib/format";
import {
  calcPortRatioPercent,
  formatPortRatio,
  isNodeFailureStatus,
  pipelineStepLabel,
  RESULT_STATUS,
  resultCountText,
  RUN_STATUS,
  TRADE_ACTION_LABEL,
  type Tone,
} from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { CopyableId } from "@/shared/ui/copy-button";
import { Input } from "@/shared/ui/input";
import { Progress } from "@/shared/ui/progress";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { Toggle } from "@/shared/ui/toggle-group";
import { Tip } from "@/shared/ui/tooltip";

import {
  Canvas,
  type Overlay,
  type PathHighlight,
  type PortStatOverlay,
} from "@/features/workflow-editor/canvas";
import {
  extractRunBranches,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  type Graph,
  type RunBranch,
} from "@/features/workflow-editor/lib/graph";
import { nodeSummary, nodeSummaryLines } from "@/features/workflow-editor/lib/node-summary";
import { RunDetailDrawer } from "./run-detail-drawer";
import {
  allPages,
  BranchSelect,
  duration,
  frozenSnapshotIdsForResults,
  nodeResultsForRun,
  overlayLabelForResult,
  tradeOutcome,
  type NodeSkip,
  type RunDrawerState,
  type RunViewProps,
} from "./run-history";
import { outputPortLabel } from "./run-members";
import {
  RunStockSearchFloat,
  subjectKey,
} from "./run-stock-trace";
import { ContextStrip, useWorkflowNavigation } from "./workflow-navigation";

export function RunDetail({
  run,
  initialNodeId,
  graph,
  kindName,
  catalog,
  currentRevisionId,
  followLatest = false,
  latestRunId,
  onToggleFollowLatest,
  onClearRun,
}: RunViewProps & { graph: Revision["graph"] }) {
  const go = useWorkflowNavigation();
  const stale = !!currentRevisionId && currentRevisionId !== run.revision_id;
  const nodes = graph.nodes;
  const results = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.runs.results(run.run_id, run.status),
      queryFn: (s) => allPages(offset => api.runResults(run.run_id, { offset, limit: 200 }, s)),
      topics: ["runs"],
    }),
  );
  const entry = nodes.find(n=>n.node_id===run.entry_id)?.config;
  const hasTrades = nodes.some((n) => run.node_ids.includes(n.node_id) && n.config.kind === "trade");
  const execution = useQuery(
    workbenchQueryOptions({
      queryKey: [...queryKeys.runs.execution(run.run_id), run.status],
      queryFn: async (signal) => {
        const { items: [batch] } = await api.batches({ run_id: run.run_id, limit: 1 }, signal);
        const plansByNode = new Map<string, Plan[]>();
        const skipsByNode = new Map<string, NodeSkip[]>();
        if (!batch) {
          return {
            batch: null as Batch | null,
            allPlans: [] as Plan[],
            allSkips: [] as NodeSkip[],
            plansByNode,
            skipsByNode,
          };
        }
        const intents = new Map(batch.intents.map((intent) => [intent.intent_id, intent]));
        const [plans, skips] = await Promise.all([
          allPages((offset) => api.plans({ batch_id: batch.batch_id, offset, limit: 200 }, signal)),
          allPages((offset) => api.batchSkips(batch.batch_id, { offset, limit: 200 }, signal)),
        ]);
        for (const plan of plans.items) {
          const nodeIds = new Set(plan.intent_ids.map((id) => intents.get(id)?.node_id ?? plan.main_node_id));
          for (const nodeId of nodeIds) {
            const group = plansByNode.get(nodeId) ?? [];
            group.push(plan);
            plansByNode.set(nodeId, group);
          }
        }
        const allSkips: NodeSkip[] = [];
        for (const skip of skips.items) {
          const intent = intents.get(skip.intent_id);
          if (!intent) continue;
          const enriched: NodeSkip = { ...skip, position: intent.position, environment: intent.environment };
          allSkips.push(enriched);
          const group = skipsByNode.get(intent.node_id) ?? [];
          group.push(enriched);
          skipsByNode.set(intent.node_id, group);
        }
        return {
          batch,
          allPlans: plans.items,
          allSkips,
          plansByNode,
          skipsByNode,
        };
      },
      enabled: hasTrades,
      topics: ["plans", "runs"],
    }),
  );
  const byNode = nodeResultsForRun(results.data?.items ?? [], run.run_id);
  const list = run.node_ids.flatMap(id => byNode.get(id) ?? []);
  const frozenSnapshotIds = useMemo(
    () => frozenSnapshotIdsForResults(list),
    [list.map((r) => `${r.result_id}:${(r.snapshot_ids ?? []).join(",")}`).join("|")],
  );
  const runSnapshotsQuery = useQuery(
    snapshotBatchQueryOptions(frozenSnapshotIds, { enabled: frozenSnapshotIds.length > 0 }),
  );
  const runSnapshots = runSnapshotsQuery.data ?? [];
  const runFormulas = useMemo<Definition[]>(() => {
    const byFormulaId = new Map<string, Definition>();
    for (const snap of runSnapshots) {
      if (!byFormulaId.has(snap.definition.formula_id)) {
        byFormulaId.set(snap.definition.formula_id, snap.definition);
      }
    }
    return [...byFormulaId.values()];
  }, [runSnapshots]);
  const [tracedSubject, setTracedSubject] = useState<Subject>();
  const tracedKey = tracedSubject ? subjectKey(tracedSubject) : "";
  const [stockSearchInput, setStockSearchInput] = useState("");
  const [stockSearchQuery, setStockSearchQuery] = useState("");
  const stockTraceQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.runs.stockTrace(run.run_id, stockSearchQuery),
      queryFn: (s) => api.traceRunStock(run.run_id, stockSearchQuery, s),
      enabled: Boolean(stockSearchQuery),
    }),
  );
  const activeStockTrace: RunStockTrace | undefined =
    stockSearchQuery && stockTraceQuery.data?.run_id === run.run_id ? stockTraceQuery.data : undefined;
  const memberTraceQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.runs.memberTrace(run.run_id, tracedKey),
      queryFn: (s) => api.memberTrace(run.run_id, tracedSubject!, s),
      enabled: Boolean(tracedSubject),
    }),
  );
  const activeTrace = tracedSubject && memberTraceQuery.data?.run_id === run.run_id ? memberTraceQuery.data : undefined;
  const pathHighlight = useMemo<PathHighlight | undefined>(() => {
    if (activeStockTrace && activeStockTrace.matches.length > 0) {
      const nodeIds = new Set<string>();
      const portKeys = new Set<string>();
      const edgeIds = new Set<string>();
      for (const match of activeStockTrace.matches) {
        for (const nid of match.visited_node_ids) nodeIds.add(nid);
        for (const eid of match.traversed_edge_ids) edgeIds.add(eid);
        for (const hop of match.hops) {
          if (hop.port_id) portKeys.add(`${hop.node_id}:${hop.port_id}`);
        }
      }
      return { nodeIds, portKeys, edgeIds };
    }
    if (!activeTrace) return undefined;
    return {
      nodeIds: new Set(activeTrace.node_ids),
      portKeys: new Set(
        activeTrace.hops
          .filter((h) => Boolean(h.port_id))
          .map((h) => `${h.node_id}:${h.port_id}`),
      ),
      edgeIds: new Set(activeTrace.edge_ids),
    };
  }, [activeStockTrace, activeTrace]);
  const branches = useMemo(
    () => extractRunBranches(run.node_ids, nodes, graph.edges),
    [run.node_ids, nodes, graph.edges],
  );
  const [activeBranchId, setActiveBranchId] = useState<string>();
  const activeBranch = branches.find((b) => b.id === activeBranchId) ?? branches[0];
  const branchList = activeBranch
    ? activeBranch.nodeIds.flatMap((id) => byNode.get(id) ?? [])
    : list;
  const covered = new Set(run.node_ids);
  const overlay = new Map<string, Overlay>();
  for (const n of nodes) {
    const id = n.node_id;
    const r = byNode.get(id);
    if (id === run.entry_id) {
      overlay.set(id, { label: "发起入口", tone: run.status === "running" ? "live" : "mute" });
    } else if (!covered.has(id)) {
      overlay.set(id, { label: "未参与本轮", tone: "mute", quiet: true });
    } else if (r) {
      const [label, tone] = RESULT_STATUS[r.status];
      const known = r.status === "succeeded" || r.status === "partial";
      const nodeFailed = isNodeFailureStatus(r.status);
      const trade = n.config.kind === "trade";
      const independent = n.config.kind === "route" && n.config.match_mode === "independent";
      const tradeAction = n.config.kind === "trade" ? n.config.action : undefined;
      const count = known
        ? resultCountText(n.config.kind, r, independent ? "不可计算" : undefined, tradeAction)
        : undefined;
      const tradeResultCompleted = trade && r.status === "succeeded";
      const showLabel = overlayLabelForResult(r, tradeResultCompleted, count, label);
      const incompPort = r.ports.find((p) => p.port_id === ROUTE_INCOMPUTABLE_PORT_ID);
      const abnormal = nodeFailed || (incompPort ? incompPort.total > 0 : r.skipped_total > 0);
      let portsOverlay: Record<string, PortStatOverlay> | undefined;
      if (n.config.kind === "route" && r.ports.length > 0) {
        portsOverlay = {};
        for (const p of r.ports) {
          const portKnown = p.status === "succeeded" || p.status === "partial";
          const connected = graph.edges.some(
            (e) => e.kind === "data" && e.source_node_id === id && e.source_port_id === p.port_id,
          );
          portsOverlay[p.port_id] = {
            portId: p.port_id,
            total: p.total,
            skippedTotal: p.skipped_total,
            status: p.status,
            ratioPercent:
              p.hit_ratio != null
                ? Math.round(p.hit_ratio * 1000) / 10
                : calcPortRatioPercent(p.total, r.input_total, portKnown),
            connected,
            abnormal: p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && p.total > 0,
          };
        }
      }
      overlay.set(id, {
        label: showLabel,
        tone: tradeResultCompleted ? "mute" : tone,
        count,
        outputTotal: known ? r.total : undefined,
        title: r.problem?.message ?? r.submission_problem?.message,
        inputTotal: r.input_total,
        known,
        abnormal,
        ports: portsOverlay,
      });
    }
  }
  const nodeOf = (nodeId: string) => nodes.find((x) => x.node_id === nodeId);
  const kindOf = (nodeId: string) => {
    const n = nodeOf(nodeId);
    if (!n) return "节点";
    if (n.config.kind === "trade") return TRADE_ACTION_LABEL[n.config.action];
    return kindName(n.config.kind);
  };
  const [label, tone] = RUN_STATUS[run.status];
  const [drawerState, setDrawerState] = useState<RunDrawerState>({ mode: "closed" });
  const initialNodeOpenedRef = useRef(false);
  const [drawerWide, setDrawerWide] = useState(false);
  const [traceExpanded, setTraceExpanded] = useState(false);
  const drawerResultId = drawerState.mode === "node" ? drawerState.resultId : undefined;
  const drawerPortId = drawerState.mode === "node" ? drawerState.portId : undefined;
  const branchRouteOutlet = (branch: RunBranch): { nodeId: string; portId: string; label: string } | undefined => {
    if (!branch.routePorts) return undefined;
    for (let i = branch.nodeIds.length - 1; i >= 0; i -= 1) {
      const nid = branch.nodeIds[i]!;
      const pid = branch.routePorts[nid];
      if (pid) return { nodeId: nid, portId: pid, label: outputPortLabel(nodeOf(nid), pid) };
    }
    return undefined;
  };
  const branchLabel = (branch: RunBranch, idx: number) => {
    const leaf = nodeOf(branch.leafNodeId);
    const outlet = branchRouteOutlet(branch);
    if (leaf?.config.kind === "trade") {
      const action = leaf.config.action;
      const sameActionCount = branches.filter((b) => {
        const cfg = nodeOf(b.leafNodeId)?.config;
        return cfg?.kind === "trade" && cfg.action === action;
      }).length;
      const label = TRADE_ACTION_LABEL[action];
      const base = `${label}链路`;
      if (sameActionCount <= 1) return base;
      return outlet ? `${label} · ${outlet.label}` : `${base} ${idx + 1}`;
    }
    if (outlet) {
      return `${outlet.label} → ${kindOf(branch.leafNodeId)}`;
    }
    return `分支 ${idx + 1} · ${kindOf(branch.leafNodeId)}`;
  };
  const selectBranch = (branchId: string) => {
    setActiveBranchId(branchId);
    const nextBranch = branches.find((b) => b.id === branchId);
    if (!nextBranch || !drawerResultId) return;
    const cur = list.find((r) => r.result_id === drawerResultId);
    if (cur && nextBranch.nodeIds.includes(cur.node_id)) {
      const matchedPort = nextBranch.routePorts?.[cur.node_id];
      if (matchedPort) {
        setDrawerState({ mode: "node", resultId: cur.result_id, portId: matchedPort });
      }
      return;
    }
    const nextResults = nextBranch.nodeIds.flatMap((id) => byNode.get(id) ?? []);
    const target = nextResults[nextResults.length - 1] ?? nextResults[0];
    if (target) {
      setDrawerState({
        mode: "node",
        resultId: target.result_id,
        portId: nextBranch.routePorts?.[target.node_id],
      });
    }
  };
  const openDrawerFor = (rid: string, portId?: string) => {
    const target = list.find((r) => r.result_id === rid);
    let nextBranch = activeBranch;
    if (target && branches.length > 1) {
      if (portId) {
        const portMatched = branches.find((b) => b.routePorts?.[target.node_id] === portId);
        if (portMatched && portMatched.id !== activeBranch?.id) {
          setActiveBranchId(portMatched.id);
          nextBranch = portMatched;
        } else if (!activeBranch?.nodeIds.includes(target.node_id)) {
          const nodeMatched = branches.find((b) => b.nodeIds.includes(target.node_id));
          if (nodeMatched) {
            setActiveBranchId(nodeMatched.id);
            nextBranch = nodeMatched;
          }
        }
      } else if (!activeBranch?.nodeIds.includes(target.node_id)) {
        const matched = branches.find((b) => b.nodeIds.includes(target.node_id));
        if (matched) {
          setActiveBranchId(matched.id);
          nextBranch = matched;
        }
      }
    }
    const resolvedPort = portId ?? (target ? nextBranch?.routePorts?.[target.node_id] : undefined);
    setDrawerState({ mode: "node", resultId: rid, portId: resolvedPort });
  };
  useEffect(() => {
    if (!initialNodeId || initialNodeOpenedRef.current) return;
    const target = byNode.get(initialNodeId);
    if (!target) return;
    initialNodeOpenedRef.current = true;
    openDrawerFor(target.result_id);
  }, [initialNodeId, results.data]);
  const handleDrawerPortChange = (nextPortId: string) => {
    if (drawerState.mode !== "node") return;
    setDrawerState({ mode: "node", resultId: drawerState.resultId, portId: nextPortId });
    if (!drawerResult || branches.length <= 1) return;
    if (activeBranch?.routePorts?.[drawerResult.node_id] === nextPortId) return;
    const matched = branches.find((b) => b.routePorts?.[drawerResult.node_id] === nextPortId);
    if (matched) setActiveBranchId(matched.id);
  };
  const drawerIndex = branchList.findIndex((r) => r.result_id === drawerResultId);
  const drawerResult = drawerIndex >= 0 ? branchList[drawerIndex] : list.find((r) => r.result_id === drawerResultId);
  const activeBranchIndex = activeBranch ? branches.findIndex((b) => b.id === activeBranch.id) : -1;
  const activeBranchName = activeBranch && activeBranchIndex >= 0 ? branchLabel(activeBranch, activeBranchIndex) : undefined;
  const ok = list.filter((r) => r.status === "succeeded" || r.status === "partial").length;
  const pct = list.length > 0 ? Math.round((ok / list.length) * 100) : 0;

  const describeSwimlaneStep = (r: NodeResult, meta: ReturnType<typeof describeResult>) => {
    const branchPortId = activeBranch?.routePorts?.[r.node_id];
    const portResult = branchPortId ? r.ports.find((p) => p.port_id === branchPortId) : undefined;
    const portLabel = branchPortId ? outputPortLabel(meta.node, branchPortId) : undefined;
    const isRouteOutlet =
      meta.node?.config.kind === "route" &&
      Boolean(branchPortId) &&
      Boolean(portLabel) &&
      (meta.node.config.rules.length > 1 ||
        branchPortId === ROUTE_OTHER_PORT_ID ||
        branchPortId === ROUTE_INCOMPUTABLE_PORT_ID ||
        (portLabel !== "满足" && portLabel !== "筛选通过"));
    const portKnown = portResult
      ? portResult.status === "succeeded" || portResult.status === "partial"
      : meta.known;
    const countText = portResult ? (portKnown ? portResult.total : "—") : meta.known ? r.total : "—";
    const ratio =
      portResult && portKnown
        ? formatPortRatio(calcPortRatioPercent(portResult.total, r.input_total, portKnown))
        : undefined;
    const dotTone: Tone = portResult
      ? portResult.status === "failed" || portResult.status === "read_failed" || portResult.status === "blocked"
        ? "fail"
        : branchPortId === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && portResult.total > 0
          ? "warn"
          : RESULT_STATUS[portResult.status][1]
      : meta.outcomeTone === "fail"
        ? "fail"
        : meta.attention
          ? "warn"
          : meta.statusTone;
    return {
      branchPortId,
      portResult,
      portLabel,
      isRouteOutlet,
      portKnown,
      countText,
      ratio,
      dotTone,
    };
  };

  /** 计算单个节点的执行进度文案、语气与阻挡项，供底部汇总表与右侧抽屉复用。 */
  const describeResult = (r: NodeResult) => {
    const [statusLabel, statusTone] = RESULT_STATUS[r.status];
    const known = r.status === "succeeded" || r.status === "partial";
    const node = nodeOf(r.node_id);
    const kind = node?.config.kind;
    const tradeAction = node?.config.kind === "trade" ? node.config.action : undefined;
    const independent = node?.config.kind === "route" && node.config.match_mode === "independent";
    const trade = kind === "trade";
    let outcome = r.problem?.message;
    let outcomeTone: "mute" | "ok" | "warn" | "info" | "fail" = r.problem ? "fail" : "mute";
    if (trade && known) {
      if (r.submission_problem || !r.total || execution.data) {
        outcome = tradeOutcome(run, r, execution.data?.plansByNode.get(r.node_id) ?? []);
        if (execution.error && !r.submission_problem && r.total) outcome += " · 刷新失败，显示上次记录";
        if (r.submission_problem || outcome.startsWith("未提交")) outcomeTone = "warn";
        else if (outcome.includes("已生成原单")) outcomeTone = "ok";
        else if (outcome.includes("待人工确认") || outcome.includes("已授权待发送")) outcomeTone = "info";
      } else {
        outcome = execution.error ? "执行进度读取失败" : "读取执行进度…";
        if (execution.error) outcomeTone = "warn";
      }
    }
    const summary = node ? nodeSummary(node.config, catalog) : undefined;
    const plans = execution.data?.plansByNode.get(r.node_id) ?? [];
    const skips = execution.data?.skipsByNode.get(r.node_id) ?? [];
    const badgeLabel = trade && r.status === "succeeded" ? "意图已计算" : statusLabel;
    const badgeTone: Tone = trade && r.status === "succeeded" ? "mute" : statusTone;
    const attention = outcomeTone === "fail" || outcomeTone === "warn" || skips.length > 0;
    return {
      statusLabel,
      statusTone,
      badgeLabel,
      badgeTone,
      known,
      node,
      tradeAction,
      kind,
      independent,
      trade,
      outcome,
      outcomeTone,
      summary,
      plans,
      skips,
      attention,
    };
  };

  const attentionResults = list.filter((r) => describeResult(r).attention);
  const drawerWidthToggle = (
    <Tip content={drawerWide ? "恢复标准抽屉宽度" : "加宽抽屉以容纳更多因子列"}>
      <Toggle
        render={<Button size="icon" variant="ghost" />}
        aria-label={drawerWide ? "恢复标准抽屉宽度" : "加宽抽屉"}
        pressed={drawerWide}
        onPressedChange={setDrawerWide}
      >
        {drawerWide ? <Minimize2 className="size-3.5" /> : <Maximize2 className="size-3.5" />}
      </Toggle>
    </Tip>
  );
  const drawerOpen = drawerState.mode !== "closed";
  const drawerPanelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!drawerOpen) return;
    drawerPanelRef.current?.focus();
  }, [drawerOpen]);
  const drawerMeta = drawerResult ? describeResult(drawerResult) : undefined;
  const overviewFilter = drawerState.mode === "overview" ? drawerState.filter : "all";
  const overviewList =
    overviewFilter === "attention" && attentionResults.length > 0 ? attentionResults : list;
  const runStatusLabel =
    hasTrades && (run.status === "succeeded" || run.status === "partial") ? `计算${label}` : label;
  const entryDisplayName = entry?.kind === "trigger" ? entry.name : run.entry_id;

  const failedNodesCount = list.filter((r) => isNodeFailureStatus(r.status)).length;
  const incomputableNodesCount = list.filter((r) => (r.skipped_total ?? 0) > 0).length;
  const allPlans = execution.data?.allPlans ?? [];
  const allSkips = execution.data?.allSkips ?? [];
  const batchIntents = execution.data?.batch?.intents ?? [];
  const computedIntentCount =
    batchIntents.length > 0
      ? batchIntents.length
      : list
          .filter((r) => nodeOf(r.node_id)?.config.kind === "trade" && (r.status === "succeeded" || r.status === "partial"))
          .reduce((sum, r) => sum + r.total, 0);
  const submittedPlansCount = allPlans.filter((p) => p.status === "submitted").length;
  const pendingPlansCount = allPlans.filter((p) => p.status === "pending" || p.status === "authorized").length;
  const previewPlansCount = allPlans.filter((p) => p.status === "preview").length;
  const involvedEnvs = useMemo<TradingEnvironment[]>(() => {
    const envSet = new Set<TradingEnvironment>();
    for (const intent of batchIntents) envSet.add(intent.environment);
    for (const plan of allPlans) envSet.add(plan.environment);
    if (envSet.size === 0 && hasTrades) {
      const unitById = new Map(catalog.units.map((u) => [u.unit_id, u]));
      for (const nid of run.node_ids) {
        const n = nodes.find((x) => x.node_id === nid);
        if (n?.config.kind === "trade") {
          for (const uid of n.config.unit_ids) {
            const unit = unitById.get(uid);
            if (unit) envSet.add(unit.environment);
          }
        }
      }
    }
    const ordered: TradingEnvironment[] = [];
    if (envSet.has("live")) ordered.push("live");
    if (envSet.has("simulated")) ordered.push("simulated");
    return ordered;
  }, [batchIntents, allPlans, hasTrades, catalog.units, run.node_ids, nodes]);
  const hasRunDigest =
    involvedEnvs.length > 0 ||
    failedNodesCount > 0 ||
    incomputableNodesCount > 0 ||
    (hasTrades && Boolean(execution.data));

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <ContextStrip>
        <h2 className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs font-semibold">
          <span className="max-w-full truncate">
            入口 {entryDisplayName} · 轮次 <span className="font-mono">{shortId(run.run_id, "#")}</span>
          </span>
          <Badge tone={tone}>
            {runStatusLabel}
          </Badge>
          {involvedEnvs.map((env) => (
            <EnvironmentPill key={env} environment={env} className="h-[18px] px-1.5 font-normal" />
          ))}
          {run.details_pruned && (
            <Badge tone="mute" title="非交易受保护的普通逐股中间明细已按保留天数清理，摘要与交易依据仍保留">
              已清理
            </Badge>
          )}
          {onToggleFollowLatest && (
            <Button
              size="sm"
              variant={followLatest ? "secondary" : "ghost"}
              className="h-6 px-2 text-2xs"
              aria-pressed={followLatest}
              onClick={() => onToggleFollowLatest(!followLatest)}
            >
              {followLatest ? "跟随最新轮次" : latestRunId && latestRunId !== run.run_id ? "已固定本轮 · 切至最新" : "已固定本轮"}
            </Button>
          )}
        </h2>
        <form
          className="flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault();
            const q = stockSearchInput.trim();
            setTracedSubject(undefined);
            setStockSearchQuery(q);
          }}
        >
          <div className="relative flex items-center">
            <Search aria-hidden className="pointer-events-none absolute left-2 size-3 text-faint" />
            <Input
              aria-label="按代码或简称追踪股票"
              placeholder="代码或简称追踪…"
              value={stockSearchInput}
              onChange={(e) => setStockSearchInput(e.target.value)}
              className="h-6.5 w-36 pl-6.5 pr-2 text-2xs sm:w-44"
            />
          </div>
          <Button type="submit" size="sm" variant="secondary" className="h-6.5 px-2 text-2xs">
            追踪
          </Button>
          {stockSearchQuery && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6.5 px-1.5 text-2xs"
              aria-label="清除股票追踪"
              onClick={() => {
                setStockSearchInput("");
                setStockSearchQuery("");
              }}
            >
              <X className="size-3" />
            </Button>
          )}
        </form>
        {stale ? (
          <span className="ml-auto flex flex-none items-center gap-2 text-2xs whitespace-nowrap @6xl:order-3 @6xl:pl-2">
            <Tip content={`本轮执行时的修订 ${run.revision_id}；编辑图使用当前修订 ${currentRevisionId}`}>
              <span className="cursor-help rounded-[5px] border border-border-soft bg-card px-1.5 py-0.5 font-mono text-muted-foreground">
                旧修订 {shortId(run.revision_id, "r-")}
              </span>
            </Tip>
            <button
              type="button"
              className="font-medium text-foreground hover:underline"
              onClick={() => (onClearRun ? onClearRun() : go(run.workflow_id))}
            >
              回到当前修订
            </button>
          </span>
        ) : (
          <span className="ml-auto flex flex-none items-center gap-2 text-2xs whitespace-nowrap @6xl:order-3 @6xl:pl-2">
            <CopyableId
              value={run.revision_id}
              label="原修订编号"
              display={`原修订 ${shortId(run.revision_id, "r-")}`}
            />
            {onClearRun && (
              <Tip content="取消选择轮次，返回当前修订纯净画布">
                <button
                  type="button"
                  className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
                  onClick={onClearRun}
                >
                  <X aria-hidden className="size-3" />
                  退出轮次
                </button>
              </Tip>
            )}
          </span>
        )}
        <p className="flex basis-full flex-wrap items-center gap-x-2.5 gap-y-1 text-2xs text-muted-foreground @6xl:order-2 @6xl:basis-auto">
          <span className="font-mono whitespace-nowrap tabular-nums">{beijingTime(run.started_at)} 开始</span>
          {run.ended_at && (
            <span className="font-mono whitespace-nowrap tabular-nums sm:border-l sm:border-border-soft sm:pl-2.5">
              {beijingTime(run.ended_at)} 结束 · 用时 {duration(run)}
            </span>
          )}
          <span className="font-mono whitespace-nowrap tabular-nums sm:border-l sm:border-border-soft sm:pl-2.5">
            截止 {beijingTime(run.deadline)}
          </span>
          <span className="hidden whitespace-nowrap sm:inline sm:border-l sm:border-border-soft sm:pl-2.5">
            最长轮次 {run.run_seconds} 秒 · 实时结果 {run.result_seconds} 秒 · 计划 {run.plan_seconds} 秒
          </span>
          {hasRunDigest && (
            <span
              data-testid="run-summary-strip"
              className="ml-auto inline-flex flex-wrap items-center gap-1.5 font-mono text-[11px] tabular-nums"
            >
              {hasTrades && execution.data && (
                <button
                  type="button"
                  onClick={() => setDrawerState({ mode: "overview", filter: "all" })}
                  className="inline-flex items-center gap-1.5 rounded-md border border-border-soft bg-card/85 px-2 py-0.5 text-2xs text-body transition-colors hover:border-border hover:bg-card hover:text-foreground"
                >
                  <span>意图 {computedIntentCount}</span>
                  <span className="text-faint">·</span>
                  <span>计划 {allPlans.length}</span>
                  {submittedPlansCount > 0 && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="font-medium text-foreground">原单 {submittedPlansCount}</span>
                    </>
                  )}
                  {pendingPlansCount > 0 && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="font-medium text-warn-fg">待确认 {pendingPlansCount}</span>
                    </>
                  )}
                  {previewPlansCount > 0 && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="text-faint">预览 {previewPlansCount}</span>
                    </>
                  )}
                  {allSkips.length > 0 && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="font-medium text-warn-fg">规划跳过 {allSkips.length}</span>
                    </>
                  )}
                </button>
              )}
              {failedNodesCount > 0 && (
                <Badge tone="fail" className="h-4.5 px-1.5 text-[10px]">
                  失败节点 {failedNodesCount}
                </Badge>
              )}
              {incomputableNodesCount > 0 && (
                <Badge tone="warn" className="h-4.5 px-1.5 text-[10px]">
                  含跳过节点 {incomputableNodesCount}
                </Badge>
              )}
            </span>
          )}
        </p>
      </ContextStrip>
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
      <section aria-label="轮次原修订画布" className="relative min-h-0 min-w-0 flex-1">
        <Canvas
          graph={graph}
          kindName={kindName}
          formulas={runFormulas}
          editable={false}
          fitKey={`${run.run_id}:${run.revision_id}`}
          autoResolveCollisions
          selection={drawerResult ? { node: drawerResult.node_id, portId: drawerPortId } : undefined}
          summary={(id) => nodeSummary(nodes.find((n) => n.node_id === id)!.config, catalog)}
          summaryLines={(id) => nodeSummaryLines(nodes.find((n) => n.node_id === id)!.config, catalog)}
          overlay={overlay}
          highlight={pathHighlight}
          onSelect={(s) => {
            const rid = s && "node" in s ? byNode.get(s.node)?.result_id : undefined;
            if (rid) openDrawerFor(rid, s && "node" in s ? s.portId : undefined);
            else setDrawerState({ mode: "closed" });
          }}
          topLeftPanel={
            stockSearchQuery || tracedSubject ? (
              <RunStockSearchFloat
                stockSearchQuery={stockSearchQuery}
                stockTraceQuery={stockTraceQuery}
                activeStockTrace={activeStockTrace}
                tracedSubject={tracedSubject}
                activeTrace={activeTrace}
                drawerResult={drawerResult}
                list={list}
                nodes={nodes}
                kindName={kindName}
                catalog={catalog}
                onClearStockSearch={() => {
                  setStockSearchInput("");
                  setStockSearchQuery("");
                }}
                onClearTrace={() => {
                  setTracedSubject(undefined);
                  setTraceExpanded(false);
                }}
                onOpenDrawerFor={openDrawerFor}
              />
            ) : undefined
          }
        />
      </section>


      <RunDetailDrawer
        drawerOpen={drawerOpen}
        drawerPanelRef={drawerPanelRef}
        drawerState={drawerState}
        setDrawerState={setDrawerState}
        drawerWide={drawerWide}
        drawerWidthToggle={drawerWidthToggle}
        drawerResult={drawerResult}
        drawerResultId={drawerResultId}
        drawerPortId={drawerPortId}
        drawerMeta={drawerMeta}
        drawerIndex={drawerIndex}
        run={run}
        tone={tone}
        runStatusLabel={runStatusLabel}
        entryDisplayName={entryDisplayName}
        ok={ok}
        list={list}
        overviewFilter={overviewFilter}
        overviewList={overviewList}
        attentionResults={attentionResults}
        results={results}
        graph={graph as unknown as Graph}
        nodes={nodes}
        branches={branches}
        activeBranch={activeBranch}
        activeBranchName={activeBranchName}
        branchList={branchList}
        branchLabel={branchLabel}
        selectBranch={selectBranch}
        kindName={kindName}
        kindOf={kindOf}
        catalog={catalog}
        describeResult={describeResult}
        describeSwimlaneStep={describeSwimlaneStep}
        openDrawerFor={openDrawerFor}
        handleDrawerPortChange={handleDrawerPortChange}
        runSnapshots={runSnapshots}
        tracedKey={tracedKey}
        tracedSubject={tracedSubject}
        setTracedSubject={setTracedSubject}
        traceExpanded={traceExpanded}
        setTraceExpanded={setTraceExpanded}
        activeTrace={activeTrace}
        memberTraceQuery={memberTraceQuery}
      />
      </div>

      <div className="flex h-11 min-w-0 flex-none items-center gap-1.5 overflow-hidden border-t border-border-soft bg-card/95 px-3 sm:gap-2.5 sm:px-4">
        <Tip content="在右侧抽屉查看本轮全部节点状态、执行进度与阻挡项">
          <button
            type="button"
            aria-label="节点总览"
            aria-haspopup="dialog"
            onClick={() => setDrawerState({ mode: "overview", filter: "all" })}
            className={cn(
              "inline-flex h-7 flex-none items-center gap-1.5 rounded-md border px-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:gap-2 sm:px-2.5",
              drawerState.mode === "overview"
                ? "border-foreground/45 bg-inset text-foreground shadow-control"
                : "border-border-soft bg-inset/65 text-body hover:border-border hover:bg-accent/70 hover:text-foreground",
            )}
          >
            <Layers aria-hidden className="size-3.5 text-muted-foreground" />
            <span>节点总览</span>
            {list.length > 0 && (
              <span className="flex items-center gap-1.5">
                <Progress
                  value={pct}
                  aria-label="管线节点完成进度"
                  className="hidden h-1 w-8 bg-slot sm:block"
                  indicatorClassName="bg-foreground/75"
                />
                <span className="font-mono text-2xs text-faint tabular-nums">{ok}/{list.length}</span>
              </span>
            )}
          </button>
        </Tip>

        {(branches.length > 1 || branchList.length > 0) && (
          <span className="h-4 w-px flex-none bg-border-soft" aria-hidden />
        )}

        {branches.length > 1 && activeBranch && (
          <div className="flex min-w-0 flex-none items-center">
            <BranchSelect
              ariaLabel="切换管线分支"
              value={activeBranch.id}
              branches={branches}
              labelOf={branchLabel}
              onValueChange={selectBranch}
            />
          </div>
        )}

        {branchList.length > 0 ? (
          <nav
            aria-label="管线节点结果"
            onWheel={(e) => {
              if (e.deltaY !== 0 && !e.ctrlKey && !e.metaKey) {
                e.currentTarget.scrollLeft += e.deltaY;
              }
            }}
            className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
          >
            {branchList.map((r, idx) => {
              const meta = describeResult(r);
              const step = describeSwimlaneStep(r, meta);
              const active = r.result_id === drawerResultId;
              return (
                <div key={r.result_id} className="flex flex-none items-center gap-0.5">
                  {idx > 0 && <ChevronRight aria-hidden className="size-3 text-faint/55" />}
                  <Tip
                    content={
                      <div className="flex flex-col gap-0.5">
                        <div className="font-semibold">
                          {kindOf(r.node_id)}
                          {step.portLabel ? ` · ${step.portLabel}` : meta.summary ? ` · ${meta.summary}` : ""}
                        </div>
                        <div className="text-muted-foreground">
                          {meta.badgeLabel}
                          {step.portResult && step.portKnown
                            ? ` · 本出口 ${step.portResult.total}${step.ratio && step.ratio !== "—" ? `（${step.ratio}）` : ""}`
                            : meta.known && meta.kind
                              ? ` · ${resultCountText(meta.kind, r, meta.independent ? "不可计算" : undefined, meta.tradeAction)}`
                              : ""}
                          {" · "}截止 {beijingTime(r.deadline)}
                          {r.deadline_reason ? `（${r.deadline_reason}）` : ""}
                        </div>
                        {meta.outcome && <div className="text-body">{meta.outcome}</div>}
                        <div className="text-2xs text-faint">点击在右侧抽屉查看详情</div>
                      </div>
                    }
                  >
                    <button
                      type="button"
                      onClick={() => openDrawerFor(r.result_id, step.branchPortId)}
                      className={cn(
                        "inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-2xs whitespace-nowrap transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        active
                          ? "border-foreground/45 bg-inset font-medium text-foreground shadow-control"
                          : meta.attention
                            ? "border-border-soft bg-inset text-foreground hover:border-input"
                            : "border-border-soft bg-card text-muted-foreground hover:border-input hover:bg-inset/50 hover:text-foreground",
                      )}
                    >
                      <StatusDot tone={step.dotTone} />
                      {step.isRouteOutlet ? (
                        <>
                          <GitFork aria-hidden className="size-3 shrink-0 text-faint" />
                          <span className="max-w-[136px] truncate">{step.portLabel}</span>
                        </>
                      ) : (
                        <span>{pipelineStepLabel(meta.kind, meta.known, kindOf(r.node_id), meta.tradeAction)}</span>
                      )}
                      <span className="font-mono text-[11px] font-semibold text-foreground tabular-nums">
                        {step.countText}
                      </span>
                    </button>
                  </Tip>
                </div>
              );
            })}
          </nav>
        ) : results.isPending && !results.data ? (
          <div className="flex flex-1 items-center gap-2">
            <Skeleton className="h-6 w-20 rounded-md" />
            <Skeleton className="h-6 w-24 rounded-md" />
            <Skeleton className="h-6 w-20 rounded-md" />
          </div>
        ) : results.error ? (
          <div className="flex min-w-0 flex-1 items-center gap-2 text-2xs text-body">
            <AlertTriangle aria-hidden className="size-3.5 shrink-0" />
            <span className="truncate">{results.error.problem.message}</span>
            <Button size="sm" variant="ghost" className="h-6 shrink-0 px-2 text-2xs" onClick={() => void results.refetch()}>
              <RotateCcw className="size-3" />
              重试
            </Button>
          </div>
        ) : (
          <span className="flex-1 text-2xs text-faint">该轮次尚无节点结果</span>
        )}

        {attentionResults.length > 0 && (
          <div className="ml-auto flex flex-none items-center">
            <Tip
              content={
                attentionResults.length === 1
                  ? "直接定位到异常或未提交节点"
                  : `查看全部 ${attentionResults.length} 个需关注节点`
              }
            >
              <button
                type="button"
                aria-label="查看异常 / 未提交"
                onClick={() => {
                  if (attentionResults.length === 1) {
                    openDrawerFor(attentionResults[0]!.result_id);
                  } else {
                    setDrawerState({ mode: "overview", filter: "attention" });
                  }
                }}
                className="inline-flex h-7 items-center gap-1.5 rounded-md border border-warn-border bg-warn-surface px-2 text-2xs font-medium text-warn-fg transition-colors hover:bg-warn-surface/80 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring sm:px-2.5"
              >
                <AlertTriangle aria-hidden className="size-3.5" />
                <span className="hidden sm:inline">需关注</span>
                <span className="font-mono font-semibold tabular-nums">{attentionResults.length}</span>
              </button>
            </Tip>
          </div>
        )}
      </div>
    </div>
  );
}
