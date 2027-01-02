import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  GitBranch,
  Lock,
  Route,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ApiError } from "@/shared/api/client";
import {
  backtestRunDetailQueryOptions,
  backtestRunsQueryOptions,
  queryKeys,
} from "@/shared/api/queries";
import {
  api,
  type BacktestReportDetail,
  type BacktestRoundSummary,
  type Member,
  type Subject,
  type Unit,
} from "@/shared/api/resources";
import { PositionLimitActionsList } from "@/shared/components/position-limit-actions";
import { SecurityLabel } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { EmptyState } from "@/shared/ui/empty-state";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Skeleton } from "@/shared/ui/skeleton";
import { Switch } from "@/shared/ui/switch";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/shared/ui/tabs";
import {
  CANCEL_OUTCOME_LABEL,
  RULE_EVAL_STATUS_LABEL,
  TRIGGER_KIND_LABEL,
  WATCHLIST_OP_LABEL,
  collectLeafMeasurements,
  displayNodeName,
  portDisplayLabel,
  replayOrderStatusLabel,
  subjectKey,
  subjectParts,
} from "@/shared/lib/backtest-trace";
import { getNodeTypes } from "@/shared/lib/field-catalog";
import {
  beijingDateTime,
  beijingTime,
  formatPrice,
  roundDecimal,
  shares,
  shortId,
  yuan,
} from "@/shared/lib/format";
import { ROUTE_INCOMPUTABLE_PORT_ID, blankGraph, type Graph } from "@/features/workflow-editor/lib/graph";
import {
  RESULT_STATUS,
  ROUTE_STOP_REASON,
  TRADE_ACTION_LABEL,
  formatValueWithUnit,
  type Tone,
} from "@/shared/lib/labels";
import { nodeSummary, nodeSummaryLines, type SummaryCatalog } from "@/features/workflow-editor/lib/node-summary";
import { cn } from "@/shared/lib/utils";
import { Canvas, type CanvasHandle, type Selection } from "@/features/workflow-editor/canvas";
import {
  ReplayStockSearchForm,
  ReplayStockTraceFloatingPanel,
  buildReplayPathHighlight,
  buildReplayRunOverlay,
} from "@/features/workflow-editor/replay-panel";
import { IssueEvidence, issueField, type IssueTarget } from "./diagnostics";

const ALL_FILTER = "__all__";
const ROUND_PAGE_SIZE = 50;
const DEFAULT_SUMMARY_ONLY_NOTICE = "仅保留摘要与交易轮次依据";
const ISSUE_NODE_STATUSES = new Set([
  "partial",
  "read_failed",
  "not_computable",
  "blocked",
  "timed_out",
  "expired",
  "interrupted",
  "failed",
]);

function isIssueNode(nr: { status: string; skipped_total: number; problem?: unknown }): boolean {
  return ISSUE_NODE_STATUSES.has(nr.status) || nr.skipped_total > 0 || Boolean(nr.problem);
}

function normalizeLockedGraph(raw: unknown): Graph {
  const g = (raw ?? {}) as Partial<Graph>;
  return {
    ...blankGraph(),
    ...g,
    nodes: (g.nodes ?? []).map((n) => ({ ...n, name: n.name ?? "" })),
    edges: g.edges ?? [],
    annotations: g.annotations ?? [],
  };
}

interface DiscoveredEntryOption {
  entryId: string;
  entryName: string;
  workflowId: string;
  workflowName: string;
}

export interface BacktestRoundTracePanelProps {
  detail: BacktestReportDetail;
  target?: IssueTarget | null;
  sourceRun?: string;
  initialNodeId?: string;
  initialSymbol?: string;
  selectedDate?: string | null;
  onSelectDate?: (next: string | null) => void;
  fullHeight?: boolean;
}

export function BacktestRoundTracePanel({
  detail,
  target,
  sourceRun,
  initialNodeId,
  initialSymbol,
  selectedDate,
  onSelectDate,
  fullHeight = false,
}: BacktestRoundTracePanelProps) {
  const reportId = detail.summary.report_id;
  const multiWorkflow = detail.locked_config.workflows.length > 1;
  const canvasRef = useRef<CanvasHandle>(null);

  const [runFilter, setRunFilter] = useState(sourceRun);
  const [dateFilter, setDateFilter] = useState<string>(() => selectedDate ?? ALL_FILTER);
  const [workflowFilter, setWorkflowFilter] = useState<string>(ALL_FILTER);
  const [entryFilter, setEntryFilter] = useState<string>(ALL_FILTER);
  const [onlyTradeActions, setOnlyTradeActions] = useState(false);
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [onlyIssueNodes, setOnlyIssueNodes] = useState(false);
  const [roundsOrder, setRoundsOrder] = useState<SortOrder>("asc");
  const [selectedRunId, setSelectedRunId] = useState<string | null>(target?.sample.run_id ?? sourceRun ?? null);
  const issue = target?.sample.run_id === selectedRunId ? target : null;
  const panelRef = useRef<HTMLElement>(null);
  const selectedButton = useRef<HTMLButtonElement>(null);

  const roundsPagination = usePagination({
    initialPageSize: ROUND_PAGE_SIZE,
    initialPage: target ? Math.ceil(target.sample.sequence / ROUND_PAGE_SIZE) : 1,
    scopeKey: JSON.stringify([
      reportId,
      runFilter,
      dateFilter,
      workflowFilter,
      entryFilter,
      onlyTradeActions,
      onlyIssues,
      roundsOrder,
    ]),
  });

  const [inspectorTab, setInspectorTab] = useState<"nodes" | "round-actions">(
    sourceRun && initialNodeId ? "round-actions" : "nodes",
  );
  const [focusedNodeId, setFocusedNodeId] = useState<string | null>(
    issue?.group.source_node_id ?? initialNodeId ?? null,
  );
  const [focusedPortId, setFocusedPortId] = useState<string | undefined>(undefined);
  const [activePortId, setActivePortId] = useState<string>("");
  const [memberKind, setMemberKind] = useState<"members" | "skipped-members">("members");
  const [memberOrder, setMemberOrder] = useState<SortOrder>("asc");

  const [stockInput, setStockInput] = useState(initialSymbol ?? "");
  const [stockQuery, setStockQuery] = useState(initialSymbol ?? "");
  const [tracedSubject, setTracedSubject] = useState<Subject | undefined>(undefined);

  const [knownDates, setKnownDates] = useState<string[]>([]);
  const [knownEntries, setKnownEntries] = useState<DiscoveredEntryOption[]>([]);

  useEffect(() => {
    setDateFilter(selectedDate ?? ALL_FILTER);
  }, [selectedDate]);

  useEffect(() => {
    if (target || sourceRun) panelRef.current?.scrollIntoView?.({ block: "start" });
  }, [target, sourceRun]);

  const runsParams = useMemo(
    () => ({
      ...(runFilter ? { run_id: runFilter } : {}),
      ...(dateFilter !== ALL_FILTER ? { trading_date: dateFilter } : {}),
      ...(workflowFilter !== ALL_FILTER ? { workflow_id: workflowFilter } : {}),
      ...(entryFilter !== ALL_FILTER ? { entry_id: entryFilter } : {}),
      ...(onlyTradeActions ? { has_trade_action: true } : {}),
      ...(onlyIssues ? { has_issue: true } : {}),
      order: roundsOrder,
      offset: roundsPagination.offset,
      limit: roundsPagination.pageSize,
    }),
    [
      runFilter,
      dateFilter,
      entryFilter,
      onlyTradeActions,
      onlyIssues,
      roundsOrder,
      roundsPagination.offset,
      roundsPagination.pageSize,
      workflowFilter,
    ],
  );

  const runsQuery = useQuery({
    ...backtestRunsQueryOptions(reportId, runsParams),
    placeholderData: keepPreviousData,
  });

  useEffect(() => {
    const items = runsQuery.data?.items;
    if (!items || items.length === 0) return;
    setKnownDates((prev) => {
      const merged = new Set(prev);
      for (const r of items) merged.add(r.trading_date);
      const sorted = [...merged].sort();
      return sorted.length === prev.length && sorted.every((d, i) => d === prev[i]) ? prev : sorted;
    });
    setKnownEntries((prev) => {
      const byId = new Map(prev.map((e) => [e.entryId, e]));
      let changed = false;
      for (const r of items) {
        if (!byId.has(r.entry_id)) {
          byId.set(r.entry_id, {
            entryId: r.entry_id,
            entryName: r.entry_name,
            workflowId: r.workflow_id,
            workflowName: r.workflow_name,
          });
          changed = true;
        }
      }
      return changed ? [...byId.values()] : prev;
    });
  }, [runsQuery.data?.items]);

  const rounds = runsQuery.data?.items ?? [];

  useEffect(() => {
    if (runsQuery.isPending || runsQuery.isPlaceholderData || runsQuery.isError) return;
    if (rounds.length === 0) {
      setSelectedRunId(null);
      return;
    }
    if (!selectedRunId || !rounds.some((r) => r.run_id === selectedRunId)) {
      setSelectedRunId(rounds[0]!.run_id);
    }
  }, [rounds, selectedRunId, runsQuery.isPending, runsQuery.isPlaceholderData, runsQuery.isError]);

  useEffect(() => {
    if (issue) selectedButton.current?.scrollIntoView?.({ block: "nearest" });
  }, [issue, rounds]);

  useEffect(() => {
    setFocusedNodeId(
      issue?.group.source_node_id ?? (selectedRunId === sourceRun ? (initialNodeId ?? null) : null),
    );
    setFocusedPortId(undefined);
    setActivePortId("");
    setMemberKind("members");
    const security = issue?.sample.security;
    const query = security
      ? security.market + security.code
      : selectedRunId === sourceRun
        ? (initialSymbol ?? "")
        : "";
    setStockInput(query);
    setStockQuery(query);
    setTracedSubject(undefined);
  }, [selectedRunId, issue, sourceRun, initialNodeId, initialSymbol]);

  const runDetailQuery = useQuery(
    backtestRunDetailQueryOptions(reportId, selectedRunId ?? "", {
      enabled: Boolean(selectedRunId),
    }),
  );
  const runDetail =
    selectedRunId && runDetailQuery.data?.run.run_id === selectedRunId
      ? runDetailQuery.data
      : undefined;
  const activeRoundSummary: BacktestRoundSummary | undefined = useMemo(
    () => rounds.find((r) => r.run_id === selectedRunId),
    [rounds, selectedRunId],
  );

  const isDetailAvailable = runDetail?.trace_detail_state === "available";

  const lockedGraph = useMemo(
    () => (runDetail ? normalizeLockedGraph(runDetail.graph) : blankGraph()),
    [runDetail],
  );

  const lockedUnits: Unit[] = useMemo(
    () =>
      detail.locked_config.units.map((u) => ({
        unit_id: u.unit_id,
        config: {
          name: u.name,
          max_holdings: u.max_holdings,
          max_single_position_pct: u.max_single_position_pct,
          base_position_limit_pct: u.base_position_limit_pct,
        },
        archived: false,
        cash: u.initial_capital,
        reserved_cash: "0.00",
        occupied_holding_quota: 0,
        blockers: [],
        environment: u.source_environment,
        fee_rule: u.fee_rule,
        cycle_id: null,
        submission_paused: false,
      })),
    [detail.locked_config.units],
  );

  const lockedFormulas = useMemo(() => {
    const byFormulaId = new Map<string, (typeof detail.locked_config.formula_snapshots)[number]["definition"]>();
    for (const snap of runDetail?.formula_snapshots ?? []) {
      byFormulaId.set(snap.definition.formula_id, snap.definition);
    }
    for (const snap of detail.locked_config.formula_snapshots) {
      if (!byFormulaId.has(snap.definition.formula_id)) {
        byFormulaId.set(snap.definition.formula_id, snap.definition);
      }
    }
    return [...byFormulaId.values()];
  }, [detail.locked_config.formula_snapshots, runDetail?.formula_snapshots]);

  const lockedCatalog: SummaryCatalog = useMemo(
    () => ({
      strategies: [],
      units: lockedUnits,
      watchlists: [],
    }),
    [lockedUnits],
  );

  const nodeTypeMap = useMemo(
    () => new Map(getNodeTypes().map((t) => [t.kind, t.name])),
    [],
  );
  const kindName = useCallback(
    (kind: string) =>
      nodeTypeMap.get(kind) ??
      (kind === "trigger" ? "触发入口" : kind === "trade" ? "交易" : kind),
    [nodeTypeMap],
  );

  const summaryOf = useCallback(
    (id: string) => {
      const node = lockedGraph.nodes.find((n) => n.node_id === id);
      return node ? nodeSummary(node.config, lockedCatalog) : "";
    },
    [lockedCatalog, lockedGraph.nodes],
  );

  const summaryLinesOf = useCallback(
    (id: string) => {
      const node = lockedGraph.nodes.find((n) => n.node_id === id);
      return node ? nodeSummaryLines(node.config, lockedCatalog) : { primary: "" };
    },
    [lockedCatalog, lockedGraph.nodes],
  );

  const canvasOverlay = useMemo(
    () => (runDetail ? buildReplayRunOverlay(lockedGraph, runDetail) : undefined),
    [lockedGraph, runDetail],
  );

  const stockTraceQuery = useQuery({
    queryKey: queryKeys.backtests.stockTrace(reportId, selectedRunId ?? "", stockQuery),
    queryFn: ({ signal }) =>
      api.traceBacktestRunStock(reportId, selectedRunId!, stockQuery, signal),
    enabled: Boolean(selectedRunId && isDetailAvailable && stockQuery),
  });
  const activeStockTrace =
    stockQuery && stockTraceQuery.data?.run_id === selectedRunId
      ? stockTraceQuery.data
      : undefined;

  const tracedSubjectKey = tracedSubject ? subjectKey(tracedSubject) : "";
  const memberTraceQuery = useQuery({
    queryKey: queryKeys.backtests.memberTrace(reportId, selectedRunId ?? "", tracedSubjectKey),
    queryFn: ({ signal }) =>
      api.backtestRunMemberTrace(reportId, selectedRunId!, tracedSubject!, signal),
    enabled: Boolean(selectedRunId && isDetailAvailable && tracedSubject),
  });
  const activeMemberTrace =
    tracedSubject && memberTraceQuery.data?.run_id === selectedRunId
      ? memberTraceQuery.data
      : undefined;

  const pathHighlight = useMemo(
    () =>
      isDetailAvailable
        ? buildReplayPathHighlight(activeStockTrace, activeMemberTrace)
        : undefined,
    [activeMemberTrace, activeStockTrace, isDetailAvailable],
  );

  const issueNodeResults = useMemo(
    () => (runDetail?.node_results ?? []).filter(isIssueNode),
    [runDetail?.node_results],
  );
  const visibleNodeResults = onlyIssueNodes ? issueNodeResults : (runDetail?.node_results ?? []);

  const activeNodeResult = useMemo(() => {
    if (visibleNodeResults.length === 0) return undefined;
    if (focusedNodeId) {
      const matched = visibleNodeResults.find((r) => r.node_id === focusedNodeId);
      if (matched) return matched;
    }
    return visibleNodeResults[0];
  }, [focusedNodeId, visibleNodeResults]);

  const activeNode = activeNodeResult
    ? lockedGraph.nodes.find((n) => n.node_id === activeNodeResult.node_id)
    : undefined;

  useEffect(() => {
    if (focusedPortId) {
      setActivePortId(focusedPortId);
    } else {
      setActivePortId("");
    }
    setMemberKind("members");
  }, [activeNodeResult?.node_id, focusedPortId]);

  const resolvedPortId = useMemo(() => {
    const ports = activeNodeResult?.ports ?? [];
    if (activePortId && ports.some((p) => p.port_id === activePortId)) return activePortId;
    return ports[0]?.port_id ?? "out";
  }, [activeNodeResult, activePortId]);

  const activePortStat = activeNodeResult?.ports.find((p) => p.port_id === resolvedPortId);

  const memberScope = JSON.stringify([
    reportId,
    runDetail?.run.run_id,
    activeNodeResult?.node_id,
    resolvedPortId,
    memberKind,
    memberOrder,
  ]);
  const memberPagination = usePagination({
    initialPageSize: 100,
    scopeKey: memberScope,
  });
  const portMembersQuery = useQuery({
    queryKey: queryKeys.backtests.portMembers(
      reportId,
      runDetail?.run.run_id ?? "",
      activeNodeResult?.node_id ?? "",
      resolvedPortId,
      memberKind,
      memberPagination.offset,
      memberPagination.pageSize,
      memberOrder,
    ),
    queryFn: ({ signal }) =>
      api.backtestRunPortMembers(
        reportId,
        runDetail!.run.run_id,
        activeNodeResult!.node_id,
        resolvedPortId,
        memberKind,
        { offset: memberPagination.offset, limit: memberPagination.pageSize, order: memberOrder },
        signal,
      ),
    enabled: Boolean(
      inspectorTab === "nodes" &&
        isDetailAvailable &&
        runDetail &&
        activeNodeResult &&
        (activeNodeResult.ports.length > 0 ||
          activeNodeResult.total > 0 ||
          activeNodeResult.skipped_total > 0),
    ),
  });
  const [knownMemberTotal, setKnownMemberTotal] = useState<{ scope: string; total: number }>({
    scope: "",
    total: 0,
  });
  useEffect(() => {
    const nextTotal = portMembersQuery.data?.total;
    if (nextTotal !== undefined) {
      setKnownMemberTotal((curr) =>
        curr.scope === memberScope && curr.total === nextTotal
          ? curr
          : { scope: memberScope, total: nextTotal },
      );
    }
  }, [memberScope, portMembersQuery.data?.total]);
  const resolvedMemberTotal =
    portMembersQuery.data?.total ??
    (knownMemberTotal.scope === memberScope ? knownMemberTotal.total : undefined);

  const planById = useMemo(
    () => new Map((runDetail?.plans ?? []).map((p) => [p.plan_id, p])),
    [runDetail?.plans],
  );

  const dateSelectOptions = useMemo(() => {
    const set = new Set<string>(knownDates);
    for (const pt of detail.portfolio?.equity_curve ?? []) {
      set.add(pt.trading_date);
    }
    if (dateFilter !== ALL_FILTER) set.add(dateFilter);
    return [...set].sort();
  }, [dateFilter, detail.portfolio?.equity_curve, knownDates]);

  const dateItemsMap = useMemo(() => {
    const map: Record<string, string> = { [ALL_FILTER]: "全部交易日" };
    for (const d of dateSelectOptions) map[d] = d;
    return map;
  }, [dateSelectOptions]);

  const workflowItemsMap = useMemo(() => {
    const map: Record<string, string> = { [ALL_FILTER]: "全部工作流" };
    for (const wf of detail.locked_config.workflows) {
      map[wf.workflow_id] = wf.workflow_name;
    }
    return map;
  }, [detail.locked_config.workflows]);

  const filteredEntryOptions = useMemo(
    () =>
      knownEntries.filter((e) =>
        workflowFilter === ALL_FILTER ? true : e.workflowId === workflowFilter,
      ),
    [knownEntries, workflowFilter],
  );

  const entryItemsMap = useMemo(() => {
    const map: Record<string, string> = { [ALL_FILTER]: "全部触发入口" };
    for (const e of filteredEntryOptions) {
      map[e.entryId] = multiWorkflow ? `${e.workflowName} · ${e.entryName}` : e.entryName;
    }
    return map;
  }, [filteredEntryOptions, multiWorkflow]);

  const unitNameOf = useCallback(
    (unitId: string) => lockedUnits.find((u) => u.unit_id === unitId)?.config.name ?? unitId,
    [lockedUnits],
  );

  const roundPositionLimitActions = useMemo(
    () => (runDetail?.node_results ?? []).flatMap((nr) => nr.position_limit_actions ?? []),
    [runDetail?.node_results],
  );

  const roundActionCount =
    (runDetail?.plans.length ?? 0) +
    (runDetail?.skips.length ?? 0) +
    (runDetail?.cancels.length ?? 0) +
    (runDetail?.watchlist_diffs.length ?? 0) +
    roundPositionLimitActions.length;

  const canvasSelection: Selection = useMemo(
    () =>
      focusedNodeId
        ? { node: focusedNodeId, ...(focusedPortId ? { portId: focusedPortId } : {}) }
        : undefined,
    [focusedNodeId, focusedPortId],
  );

  const totalRounds = runsQuery.data?.total ?? 0;

  return (
    <section
      ref={panelRef}
      aria-label="运行轮次追溯视图"
      className={cn(
        "flex flex-col scroll-mt-12 bg-card",
        fullHeight && "min-h-0 flex-1 overflow-hidden",
      )}
    >
      {runFilter && (
        <button type="button" className="cursor-pointer self-start px-4 py-2 text-xs text-primary hover:underline" onClick={() => setRunFilter(undefined)}>
          当前仅显示账本来源轮次 · 查看全部轮次
        </button>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-border-soft bg-inset/25 px-4 py-2.5 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-auto max-w-40">
            <Select
              items={dateItemsMap}
              value={dateFilter}
              onValueChange={(next) => {
                if (!next) return;
                setDateFilter(next);
                onSelectDate?.(next === ALL_FILTER ? null : next);
              }}
            >
              <SelectTrigger size="sm" aria-label="按交易日筛选">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL_FILTER}>全部交易日</SelectItem>
                {dateSelectOptions.map((d) => (
                  <SelectItem key={d} value={d}>
                    {d}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="w-auto max-w-48">
            <Select
              items={workflowItemsMap}
              value={workflowFilter}
              onValueChange={(next) => {
                if (!next) return;
                setWorkflowFilter(next);
                setEntryFilter(ALL_FILTER);
              }}
            >
              <SelectTrigger size="sm" aria-label="按工作流筛选">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL_FILTER}>全部工作流</SelectItem>
                {detail.locked_config.workflows.map((wf) => (
                  <SelectItem key={wf.workflow_id} value={wf.workflow_id}>
                    {wf.workflow_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="w-auto max-w-56">
            <Select
              items={entryItemsMap}
              value={entryFilter}
              onValueChange={(next) => {
                if (!next) return;
                setEntryFilter(next);
              }}
            >
              <SelectTrigger size="sm" aria-label="按触发入口筛选">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL_FILTER}>全部触发入口</SelectItem>
                {filteredEntryOptions.map((e) => (
                  <SelectItem key={e.entryId} value={e.entryId}>
                    {multiWorkflow ? `${e.workflowName} · ${e.entryName}` : e.entryName}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-4">
          <label className="flex cursor-pointer items-center gap-2 text-2xs select-none">
            <span className="text-muted-foreground">仅看异常轮次</span>
            <Switch size="sm" aria-label="仅看异常轮次" checked={onlyIssues} onCheckedChange={setOnlyIssues} />
          </label>
          <label className="flex cursor-pointer items-center gap-2 text-2xs select-none">
            <span className="text-muted-foreground">仅看交易/撤单动作轮次</span>
            <Switch
              size="sm"
              aria-label="仅看交易/撤单动作轮次"
              checked={onlyTradeActions}
              onCheckedChange={setOnlyTradeActions}
            />
          </label>
        </div>
      </div>

      {runsQuery.error && (
        <div className="p-4">
          <ErrorBanner error={runsQuery.error} />
        </div>
      )}

      {issue && (
        <Banner tone="fail" variant="strip">
          <IssueEvidence group={issue.group} sample={issue.sample} />
        </Banner>
      )}

      <div
        className={cn(
          "flex flex-col lg:flex-row lg:overflow-hidden",
          fullHeight ? "min-h-0 flex-1 overflow-y-auto lg:overflow-hidden" : "lg:h-[clamp(660px,76vh,800px)]",
        )}
      >
        <div
          role="region"
          aria-label="运行轮次列表"
          className="flex max-h-[220px] min-h-0 w-full flex-none flex-col border-b border-border-soft bg-inset/25 lg:h-full lg:max-h-none lg:w-[244px] lg:border-r lg:border-b-0 xl:w-[268px]"
        >
          <div className="flex flex-none items-center justify-between gap-2 border-b border-border-soft bg-inset/40 px-3 py-1.5 text-2xs">
            <span className="font-medium text-muted-foreground">触发轮次</span>
            <SortOrderToggle
              size="xs"
              order={roundsOrder}
              onChange={setRoundsOrder}
              ascLabel="顺序"
              descLabel="倒序"
            />
          </div>
          <div className="min-h-0 flex-1 divide-y divide-border-soft/75 overflow-y-auto">
            {runsQuery.isPending && !runsQuery.data ? (
              <div className="space-y-2 p-3">
                <Skeleton className="h-14 w-full rounded-lg" />
                <Skeleton className="h-14 w-full rounded-lg" />
                <Skeleton className="h-14 w-full rounded-lg" />
              </div>
            ) : rounds.length === 0 ? (
              <EmptyState
                compact
                icon={GitBranch}
                title="当前筛选下无运行轮次"
                description={
                  onlyIssues || onlyTradeActions
                    ? "可关闭「仅看异常轮次」「仅看交易/撤单动作轮次」或放宽交易日与触发入口筛选"
                    : "回测任务完成后将按虚拟时间因果顺序记录每次触发轮次"
                }
              />
            ) : (
              rounds.map((round) => {
                const active = round.run_id === selectedRunId;
                return (
                  <button
                    key={round.run_id}
                    ref={active ? selectedButton : undefined}
                    aria-pressed={active}
                    type="button"
                    onClick={() => setSelectedRunId(round.run_id)}
                    className={cn(
                      "flex w-full cursor-pointer flex-col gap-1 px-3 py-2.5 text-left text-xs transition-colors",
                      active
                        ? "bg-card font-medium text-foreground shadow-control"
                        : round.has_trade_action
                          ? "bg-sim-surface/35 hover:bg-card/75"
                          : "hover:bg-card/65",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-semibold text-foreground tabular-nums">
                        {round.trading_date} {beijingTime(round.virtual_time)}
                      </span>
                      <span className="flex items-center gap-1">
                        <Badge tone="mute">{TRIGGER_KIND_LABEL[round.trigger_kind]}</Badge>
                        {round.status !== "succeeded" && (
                          <Badge tone={round.status === "partial" ? "warn" : "fail"}>
                            {round.status === "partial" ? "部分完成" : "失败"}
                          </Badge>
                        )}
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center gap-1 text-2xs">
                      {multiWorkflow && (
                        <span className="rounded bg-inset px-1.5 py-0.5 text-2xs text-body">
                          {round.workflow_name}
                        </span>
                      )}
                      <span className="truncate text-muted-foreground">{round.entry_name}</span>
                      {round.plan_count > 0 && (
                        <Badge tone="ok" className="font-mono tabular-nums">
                          计划 {round.plan_count}
                        </Badge>
                      )}
                      {round.submitted_order_count > 0 && (
                        <Badge tone="ok" className="font-mono tabular-nums">
                          委托 {round.submitted_order_count}
                        </Badge>
                      )}
                      {round.cancel_request_count > 0 && (
                        <Badge tone="warn" className="font-mono tabular-nums">
                          撤单 {round.cancel_request_count}
                        </Badge>
                      )}
                      {round.skip_count > 0 && (
                        <Badge tone="warn" className="font-mono tabular-nums">
                          跳过 {round.skip_count}
                        </Badge>
                      )}
                      {round.issue_node_count > 0 && (
                        <Badge tone="fail" className="font-mono tabular-nums">
                          异常节点 {round.issue_node_count}
                        </Badge>
                      )}
                      {round.watchlist_change_count > 0 && (
                        <Badge tone="mute" className="font-mono tabular-nums">
                          池变 {round.watchlist_change_count}
                        </Badge>
                      )}
                      {round.trace_detail_state === "summary_only" && (
                        <Badge tone="mute">仅摘要</Badge>
                      )}
                    </div>
                  </button>
                );
              })
            )}
          </div>

          {runsQuery.data && (
            <PaginationBar
              density="compact"
              className="flex-none"
              page={roundsPagination.page}
              pageSize={roundsPagination.pageSize}
              total={totalRounds}
              itemCount={rounds.length}
              onPageChange={roundsPagination.setPage}
              onPageSizeChange={roundsPagination.setPageSize}
              pageSizeOptions={[20, 50, 100]}
              unitLabel="轮"
            />
          )}
        </div>

        <div className="flex min-w-0 flex-none flex-col lg:h-full lg:min-h-0 lg:flex-1 lg:overflow-hidden">
          {!selectedRunId ? (
            <div className="grid flex-1 place-items-center p-6">
              <EmptyState
                compact
                icon={GitBranch}
                title="请选择左侧触发轮次"
                description="选择任意历史轮次即可在锁定的原工作流修订只读画布上查看节点出口计数与交易决策依据"
              />
            </div>
          ) : runDetailQuery.isPending && !runDetail ? (
            <div className="space-y-3 p-4">
              <Skeleton className="h-8 w-72" />
              <Skeleton className="h-[360px] w-full rounded-xl" />
              <Skeleton className="h-40 w-full rounded-xl" />
            </div>
          ) : runDetailQuery.error && !runDetail ? (
            <div className="p-4">
              <ErrorBanner error={runDetailQuery.error} />
            </div>
          ) : runDetail ? (
            <>
              <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/45 px-3.5 py-2 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center gap-1 font-semibold text-foreground">
                    <Lock aria-hidden className="size-3 text-muted-foreground" />
                    {runDetail.workflow_name}
                  </span>
                  <Badge tone={runDetail.source_kind === "draft" ? "draft" : "mute"} className="font-mono">
                    {runDetail.source_kind === "draft"
                      ? "锁定草稿快照"
                      : `锁定修订 ${shortId(runDetail.revision_id, "r-")}`}
                  </Badge>
                  {activeRoundSummary && (
                    <Badge tone="mute">
                      {activeRoundSummary.entry_name} ·{" "}
                      {TRIGGER_KIND_LABEL[runDetail.trigger_kind]}
                    </Badge>
                  )}
                  <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                    虚拟时刻 {beijingDateTime(runDetail.run.started_at)}
                  </span>
                </div>

                {isDetailAvailable ? (
                  <ReplayStockSearchForm
                    inputValue={stockInput}
                    activeQuery={stockQuery}
                    onInputChange={setStockInput}
                    onSubmit={(q) => {
                      setTracedSubject(undefined);
                      setStockQuery(q);
                    }}
                    onClear={() => {
                      setStockInput("");
                      setStockQuery("");
                    }}
                  />
                ) : (
                  <Badge tone="warn">
                    {runDetail.trace_detail_notice || DEFAULT_SUMMARY_ONLY_NOTICE}
                  </Badge>
                )}
              </div>

              {!isDetailAvailable && (
                <Banner tone="info" variant="strip" role="status">
                  <span className="font-medium text-foreground">
                    {runDetail.trace_detail_notice || DEFAULT_SUMMARY_ONLY_NOTICE}
                  </span>
                  <span className="ml-1.5 text-muted-foreground">
                    —— 该无交易动作轮次未持久化普通逐股中间明细，只读画布与右侧节点列表展示各节点及出口计数摘要。
                  </span>
                </Banner>
              )}

              <div className="flex flex-col lg:min-h-0 lg:flex-1 lg:overflow-hidden xl:flex-row">
                <div
                  aria-label="报告锁定只读画布"
                  className="relative h-[300px] min-w-0 flex-none overflow-hidden border-b border-border-soft bg-inset lg:h-auto lg:min-h-[220px] lg:flex-1 xl:min-h-0 xl:border-r xl:border-b-0"
                >
                  <Canvas
                    ref={canvasRef}
                    fitKey={`${reportId}:${runDetail.run.run_id}:${runDetail.revision_id}`}
                    graph={lockedGraph}
                    kindName={kindName}
                    summary={summaryOf}
                    summaryLines={summaryLinesOf}
                    formulas={lockedFormulas}
                    editable={false}
                    autoResolveCollisions
                    selection={canvasSelection}
                    overlay={canvasOverlay}
                    highlight={pathHighlight}
                    topLeftPanel={
                      isDetailAvailable && (stockQuery || tracedSubject) ? (
                        <ReplayStockTraceFloatingPanel
                          graph={lockedGraph}
                          kindName={kindName}
                          units={lockedUnits}
                          stockQuery={stockQuery}
                          stockTrace={activeStockTrace}
                          stockLoading={stockTraceQuery.isLoading}
                          stockError={
                            stockTraceQuery.error instanceof ApiError
                              ? stockTraceQuery.error.problem.message
                              : null
                          }
                          tracedSubject={tracedSubject}
                          memberTrace={activeMemberTrace}
                          onJumpNode={(nid, pid) => {
                            setInspectorTab("nodes");
                            if (onlyIssueNodes && !issueNodeResults.some((r) => r.node_id === nid)) {
                              setOnlyIssueNodes(false);
                            }
                            setFocusedNodeId(nid);
                            setFocusedPortId(pid);
                            canvasRef.current?.focusNode(nid);
                          }}
                          onClearStockSearch={() => {
                            setStockInput("");
                            setStockQuery("");
                          }}
                          onClearMemberTrace={() => setTracedSubject(undefined)}
                        />
                      ) : undefined
                    }
                    onSelect={(next) => {
                      if (next && "node" in next) {
                        setInspectorTab("nodes");
                        if (onlyIssueNodes && !issueNodeResults.some((r) => r.node_id === next.node)) {
                          setOnlyIssueNodes(false);
                        }
                        setFocusedNodeId(next.node);
                        setFocusedPortId(next.portId);
                      }
                    }}
                  />
                </div>

                <div className="flex min-h-[340px] w-full flex-none flex-col bg-card lg:h-[280px] lg:min-h-0 lg:flex-none xl:h-full xl:w-[456px] 2xl:w-[536px]">
                  <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/40 px-3 py-1.5">
                    <Tabs
                      value={inspectorTab}
                      onValueChange={(v) => setInspectorTab(v as "nodes" | "round-actions")}
                    >
                      <TabsList aria-label="轮次明细视图切换" className="h-7 p-0.5">
                        <TabsTrigger value="nodes" className="h-6 px-2.5 py-0 text-2xs">
                          本轮节点追溯 ({runDetail.node_results.length})
                        </TabsTrigger>
                        <TabsTrigger value="round-actions" className="h-6 px-2.5 py-0 text-2xs">
                          本轮动作与跳过 ({roundActionCount})
                        </TabsTrigger>
                      </TabsList>
                    </Tabs>

                    {inspectorTab === "nodes" && (
                      <label className="flex cursor-pointer items-center gap-1.5 text-2xs select-none">
                        <span
                          className={cn(
                            issueNodeResults.length > 0 ? "text-foreground" : "text-muted-foreground",
                          )}
                        >
                          仅看异常节点
                          {issueNodeResults.length > 0 && (
                            <span className="ml-1 font-mono text-fail-fg tabular-nums">
                              ({issueNodeResults.length})
                            </span>
                          )}
                        </span>
                        <Switch
                          size="sm"
                          aria-label="仅看异常节点"
                          checked={onlyIssueNodes}
                          onCheckedChange={setOnlyIssueNodes}
                        />
                      </label>
                    )}
                  </div>

                  {inspectorTab === "nodes" && (
                    runDetail.node_results.length === 0 ? (
                      <p className="px-3.5 py-4 text-2xs text-faint">当前轮次暂无节点执行结果。</p>
                    ) : (
                      <div className="flex min-h-0 flex-1 flex-col text-xs">
                        <div
                          aria-label="本轮节点列表"
                          className="max-h-[34%] flex-none divide-y divide-border-soft/75 overflow-y-auto border-b border-border-soft bg-inset/25"
                        >
                          {visibleNodeResults.length === 0 ? (
                            <div className="flex items-center justify-between gap-2 px-3 py-2.5 text-2xs text-muted-foreground">
                              <span>本轮无异常或跳过节点</span>
                              <button
                                type="button"
                                className="cursor-pointer font-medium text-primary hover:underline"
                                onClick={() => setOnlyIssueNodes(false)}
                              >
                                显示全部节点
                              </button>
                            </div>
                          ) : (
                            visibleNodeResults.map((nr) => {
                              const nodeObj = lockedGraph.nodes.find((n) => n.node_id === nr.node_id);
                              const known = nr.status === "succeeded" || nr.status === "partial";
                              const isSelected = nr.node_id === activeNodeResult?.node_id;
                              const abnormal = isIssueNode(nr);
                              const [statusLabel, statusTone] = RESULT_STATUS[nr.status] ?? [
                                nr.status,
                                "mute" as Tone,
                              ];
                              return (
                                <button
                                  key={nr.result_id}
                                  type="button"
                                  onClick={() => {
                                    setFocusedNodeId(nr.node_id);
                                    setFocusedPortId(undefined);
                                    canvasRef.current?.focusNode(nr.node_id);
                                  }}
                                  className={cn(
                                    "flex w-full cursor-pointer items-center justify-between gap-2 px-3 py-1.5 text-left transition-colors",
                                    isSelected
                                      ? "bg-card font-medium text-foreground shadow-control"
                                      : "hover:bg-card/65",
                                  )}
                                >
                                  <span className="flex min-w-0 items-center gap-1.5">
                                    <span className="truncate font-medium text-foreground">
                                      {displayNodeName(nodeObj, nr.node_id)}
                                    </span>
                                    {abnormal && (
                                      <Badge
                                        tone={nr.status === "succeeded" ? "warn" : statusTone}
                                        className="shrink-0"
                                      >
                                        {nr.status === "succeeded" ? "有跳过" : statusLabel}
                                      </Badge>
                                    )}
                                  </span>
                                  <span className="shrink-0 font-mono text-2xs text-muted-foreground tabular-nums">
                                    入 {nr.input_total} · 出 {known ? nr.total : "—"} · 跳{" "}
                                    {nr.skipped_total}
                                  </span>
                                </button>
                              );
                            })
                          )}
                        </div>

                        <div
                          role="region"
                          aria-label="节点出口成员明细"
                          className="flex min-h-0 flex-1 flex-col"
                        >
                          {activeNodeResult?.problem && (
                            <p className="flex-none border-b border-fail-border/60 bg-fail-surface/40 px-3 py-1.5 text-2xs text-fail-fg">
                              {activeNodeResult.problem.message}
                              {activeNodeResult.problem.field && (
                                <> · 字段 {issueField(activeNodeResult.problem.field)}</>
                              )}
                            </p>
                          )}

                          {activeNodeResult && !isDetailAvailable && (
                            <div className="min-h-0 flex-1 space-y-2 overflow-y-auto p-3">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="text-2xs font-medium text-foreground">
                                  {displayNodeName(activeNode, activeNodeResult.node_id)} · 出口计数摘要
                                </span>
                                <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                                  输入 {activeNodeResult.input_total} · 输出 {activeNodeResult.total} · 跳过{" "}
                                  {activeNodeResult.skipped_total}
                                </span>
                              </div>

                              {(activeNodeResult.position_limit_actions?.length ?? 0) > 0 && (
                                <PositionLimitActionsList
                                  title="单元总仓位上限变更"
                                  actions={activeNodeResult.position_limit_actions}
                                  unitNameOf={unitNameOf}
                                />
                              )}

                              {activeNodeResult.ports.length > 0 ? (
                                <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-inset/30">
                                  {activeNodeResult.ports.map((p) => {
                                    const [statusLabel, statusTone] = RESULT_STATUS[p.status] ?? [
                                      p.status,
                                      "mute" as Tone,
                                    ];
                                    const ratioPct =
                                      p.hit_ratio != null
                                        ? `${Math.round(p.hit_ratio * 1000) / 10}%`
                                        : activeNodeResult.input_total > 0
                                          ? `${Math.round((p.total / activeNodeResult.input_total) * 1000) / 10}%`
                                          : null;
                                    return (
                                      <div
                                        key={p.port_id}
                                        className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-2xs"
                                      >
                                        <div className="flex items-center gap-1.5">
                                          <span className="font-medium text-foreground">
                                            {portDisplayLabel(activeNode, p.port_id)}
                                          </span>
                                          <Badge
                                            tone={
                                              p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && p.total > 0
                                                ? "warn"
                                                : statusTone
                                            }
                                          >
                                            {statusLabel}
                                          </Badge>
                                        </div>
                                        <div className="flex items-center gap-3 font-mono text-body tabular-nums">
                                          <span>交付 {p.total}</span>
                                          <span>跳过 {p.skipped_total}</span>
                                          {ratioPct && (
                                            <span className="text-muted-foreground">命中 {ratioPct}</span>
                                          )}
                                        </div>
                                      </div>
                                    );
                                  })}
                                </div>
                              ) : (
                                <div className="rounded-lg border border-border-soft bg-inset/30 px-3 py-2.5 text-2xs text-muted-foreground">
                                  本节点已完成执行（输入 {activeNodeResult.input_total} · 输出{" "}
                                  {activeNodeResult.total} · 跳过 {activeNodeResult.skipped_total}），
                                  {runDetail.trace_detail_notice || DEFAULT_SUMMARY_ONLY_NOTICE}。
                                </div>
                              )}
                            </div>
                          )}

                          {activeNodeResult && isDetailAvailable && (
                            <>
                              <div className="flex flex-none flex-wrap items-center justify-between gap-1.5 border-b border-border-soft bg-inset/35 px-3 py-1.5">
                                <div className="flex min-w-0 flex-wrap items-center gap-1">
                                  {activeNodeResult.ports.length > 1 ? (
                                    activeNodeResult.ports.map((p) => (
                                      <button
                                        key={p.port_id}
                                        type="button"
                                        onClick={() => {
                                          setActivePortId(p.port_id);
                                          setMemberKind("members");
                                        }}
                                        className={cn(
                                          "cursor-pointer rounded-md border px-2 py-0.5 text-2xs transition-colors",
                                          p.port_id === resolvedPortId
                                            ? "border-border bg-card font-medium text-foreground shadow-control"
                                            : "border-border-soft bg-inset/50 text-muted-foreground hover:text-foreground",
                                        )}
                                      >
                                        {portDisplayLabel(activeNode, p.port_id)}{" "}
                                        <span className="font-mono tabular-nums">{p.total}</span>
                                      </button>
                                    ))
                                  ) : (
                                    <span className="truncate text-2xs font-medium text-foreground">
                                      {displayNodeName(activeNode, activeNodeResult.node_id)} · 出口明细
                                    </span>
                                  )}
                                </div>

                                <div className="flex flex-none items-center gap-1.5">
                                  <SortOrderToggle
                                    size="xs"
                                    order={memberOrder}
                                    onChange={setMemberOrder}
                                    ascLabel="顺序"
                                    descLabel="倒序"
                                  />
                                  <div className="inline-flex items-center gap-0.5 rounded-md bg-muted p-0.5">
                                    <button
                                      type="button"
                                      onClick={() => setMemberKind("members")}
                                      className={cn(
                                        "cursor-pointer rounded px-2 py-0.5 text-2xs transition-colors",
                                        memberKind === "members"
                                          ? "bg-card font-medium text-foreground shadow-control"
                                          : "text-muted-foreground hover:text-foreground",
                                      )}
                                    >
                                      交付{" "}
                                      {activePortStat ? activePortStat.total : activeNodeResult.total}
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() => setMemberKind("skipped-members")}
                                      className={cn(
                                        "cursor-pointer rounded px-2 py-0.5 text-2xs transition-colors",
                                        memberKind === "skipped-members"
                                          ? "bg-card font-medium text-foreground shadow-control"
                                          : "text-muted-foreground hover:text-foreground",
                                      )}
                                    >
                                      跳过{" "}
                                      {activePortStat
                                        ? activePortStat.skipped_total
                                        : activeNodeResult.skipped_total}
                                    </button>
                                  </div>
                                </div>
                              </div>

                              <div className="min-h-0 flex-1 space-y-2 overflow-y-auto px-3 py-2">
                                {(activeNodeResult.position_limit_actions?.length ?? 0) > 0 && (
                                  <PositionLimitActionsList
                                    title="单元总仓位上限变更"
                                    actions={activeNodeResult.position_limit_actions}
                                    unitNameOf={unitNameOf}
                                  />
                                )}

                                {portMembersQuery.isError ? (
                                  <ErrorBanner error={portMembersQuery.error} />
                                ) : portMembersQuery.isLoading ? (
                                  <Skeleton className="h-20 w-full rounded-lg" />
                                ) : (portMembersQuery.data?.items.length ?? 0) === 0 ? (
                                  <p className="rounded-lg bg-inset/45 px-3 py-3 text-2xs text-faint">
                                    当前节点出口无{memberKind === "members" ? "交付" : "跳过"}成员记录。
                                  </p>
                                ) : (
                                  <ul className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-inset/30">
                                    {portMembersQuery.data!.items.map((m: Member, idx: number) => {
                                      const s = subjectParts(m.subject);
                                      const computedFields = m.computed_fields ?? [];

                                      return (
                                        <li
                                          key={idx}
                                          className="flex flex-col gap-1 px-2.5 py-2 text-2xs"
                                        >
                                          <div className="flex flex-wrap items-center justify-between gap-2">
                                            <div className="flex min-w-0 items-center gap-1.5">
                                              <span className="font-medium text-foreground">
                                                {s.name || s.code}
                                              </span>
                                              {s.name && (
                                                <span className="font-mono text-muted-foreground">
                                                  {s.code}
                                                </span>
                                              )}
                                              {m.rank != null && (
                                                <Badge tone="ok" className="font-mono tabular-nums">
                                                  第 {m.rank} 名
                                                </Badge>
                                              )}
                                              {m.score != null && (
                                                <span className="font-mono text-muted-foreground tabular-nums">
                                                  分 {roundDecimal(String(m.score), 2)}
                                                </span>
                                              )}
                                            </div>

                                            <Button
                                              type="button"
                                              size="sm"
                                              variant="ghost"
                                              className="h-6 px-2 text-2xs"
                                              onClick={() => {
                                                setStockInput("");
                                                setStockQuery("");
                                                setTracedSubject(m.subject);
                                              }}
                                            >
                                              <Route className="size-3" />
                                              路径高亮
                                            </Button>
                                          </div>

                                          {computedFields.length > 0 && (
                                            <div className="flex flex-wrap gap-1">
                                              {computedFields.map((cf) => (
                                                <span
                                                  key={`${cf.source_node_id}:${cf.name}`}
                                                  className={cn(
                                                    "inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-mono text-2xs tabular-nums",
                                                    cf.value == null
                                                      ? "bg-warn-surface text-warn-fg"
                                                      : "bg-card text-body ring-1 ring-border-soft",
                                                  )}
                                                >
                                                  <span className="font-sans text-muted-foreground">
                                                    {cf.name}
                                                  </span>
                                                  <span>
                                                    {cf.value == null
                                                      ? "不可计算"
                                                      : formatValueWithUnit(cf.value, cf.unit)}
                                                  </span>
                                                </span>
                                              ))}
                                            </div>
                                          )}

                                          {m.evaluations.length > 0 && (
                                            <div className="flex flex-wrap items-center gap-1">
                                              {m.evaluations.map((ev) => {
                                                const ruleTitle = portDisplayLabel(
                                                  activeNode,
                                                  ev.port_id,
                                                );
                                                const statusText =
                                                  ev.hold_reason ||
                                                  (RULE_EVAL_STATUS_LABEL[ev.status] ?? ev.status);
                                                const measurements = collectLeafMeasurements(
                                                  ev.condition,
                                                );
                                                const isWarn =
                                                  ev.status === "not_computable" ||
                                                  (ev.status === "matched" && ev.passed === false);
                                                return (
                                                  <span
                                                    key={ev.port_id}
                                                    className={cn(
                                                      "inline-flex flex-wrap items-center gap-1 rounded px-1.5 py-0.5 text-2xs",
                                                      isWarn
                                                        ? "bg-warn-surface text-warn-fg"
                                                        : ev.status === "matched"
                                                          ? "bg-card font-medium text-foreground ring-1 ring-border-soft"
                                                          : "bg-inset text-faint",
                                                    )}
                                                  >
                                                    <span>
                                                      {ruleTitle} · {statusText}
                                                    </span>
                                                    {measurements.length > 0 && (
                                                      <span className="font-mono text-muted-foreground tabular-nums">
                                                        （{measurements.join("；")}）
                                                      </span>
                                                    )}
                                                  </span>
                                                );
                                              })}
                                              {m.stop_reason && ROUTE_STOP_REASON[m.stop_reason] && (
                                                <span className="text-2xs text-faint">
                                                  （{ROUTE_STOP_REASON[m.stop_reason]}）
                                                </span>
                                              )}
                                            </div>
                                          )}

                                          {m.problem?.message && (
                                            <p className="text-2xs text-warn-fg">
                                              {m.problem.message}
                                              {m.problem.field && (
                                                <> · 字段 {issueField(m.problem.field)}</>
                                              )}
                                            </p>
                                          )}
                                        </li>
                                      );
                                    })}
                                  </ul>
                                )}
                              </div>

                              {resolvedMemberTotal !== undefined && (
                                <PaginationBar
                                  density="compact"
                                  className="flex-none border-t border-border-soft"
                                  page={memberPagination.page}
                                  pageSize={memberPagination.pageSize}
                                  total={resolvedMemberTotal}
                                  itemCount={portMembersQuery.data?.items.length}
                                  onPageChange={memberPagination.setPage}
                                  onPageSizeChange={memberPagination.setPageSize}
                                  pageSizeOptions={[20, 50, 100, 200]}
                                  unitLabel="项"
                                />
                              )}
                            </>
                          )}
                        </div>
                      </div>
                    )
                  )}

                  {inspectorTab === "round-actions" && (
                    <div className="min-h-0 flex-1 overflow-y-auto p-3 text-xs">
                      <div className="flex flex-col gap-2">
                      {roundPositionLimitActions.length > 0 && (
                        <PositionLimitActionsList
                          title="单元总仓位上限变更"
                          actions={roundPositionLimitActions}
                          unitNameOf={unitNameOf}
                        />
                      )}

                      {runDetail.plans.map((p) => {
                        const sec = p.position.security;
                        const linkedOrd = runDetail.orders.find((o) => o.plan_id === p.plan_id);
                        return (
                          <div
                            key={p.plan_id}
                            className="flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-lg border border-border-soft bg-inset/40 px-3 py-1.5 text-2xs"
                          >
                            <Badge tone="ok">{TRADE_ACTION_LABEL[p.action]}</Badge>
                            <span className="font-medium text-foreground">
                              <SecurityLabel security={sec} />
                            </span>
                            <span
                              className={cn(
                                "font-mono font-medium tabular-nums",
                                p.side === "buy" ? "text-buy-fg" : "text-sell-fg",
                              )}
                            >
                              {p.side === "buy" ? "买入" : "卖出"} {shares(p.shares)} 股 @{" "}
                              {formatPrice(p.limit_price, sec)}
                            </span>
                            <span className="font-mono text-faint tabular-nums">
                              预估费 {yuan(p.estimated_fee)} 元
                            </span>
                            {linkedOrd && (
                              <span className="font-mono text-muted-foreground tabular-nums">
                                {replayOrderStatusLabel(linkedOrd)}（已成{" "}
                                {shares(linkedOrd.filled_shares)} 股）
                                {linkedOrd.waiting_reason ? ` · ${linkedOrd.waiting_reason}` : ""}
                              </span>
                            )}
                          </div>
                        );
                      })}

                      {runDetail.fills.map((f) => {
                        const ord = runDetail.orders.find((o) => o.order_id === f.order_id);
                        const plan = ord ? planById.get(ord.plan_id) : undefined;
                        const sec = plan?.position.security;
                        const unitPrice =
                          f.shares > 0 ? String(Number(f.amount) / f.shares) : null;
                        return (
                          <div
                            key={f.fill_id}
                            className="flex flex-wrap items-center gap-2 rounded-lg border border-border-soft bg-inset/40 px-3 py-1.5 text-2xs"
                          >
                            <Badge tone="ok">成交</Badge>
                            {sec && (
                              <span className="font-medium text-foreground">
                                <SecurityLabel security={sec} />
                              </span>
                            )}
                            <span className="font-mono text-body tabular-nums">
                              {shares(f.shares)} 股
                              {unitPrice != null ? ` @ ${formatPrice(unitPrice, sec)}` : ""} · 金额{" "}
                              {yuan(f.amount)} 元
                            </span>
                          </div>
                        );
                      })}

                      {runDetail.skips.map((sk) => (
                        <div
                          key={sk.intent_id}
                          className="flex flex-wrap items-center gap-2 rounded-lg border border-warn-border bg-warn-surface/65 px-3 py-1.5 text-2xs"
                        >
                          <Badge tone="warn">规划跳过</Badge>
                          <span className="font-medium text-foreground">
                            {sk.node_name}（{TRADE_ACTION_LABEL[sk.action]}）
                          </span>
                          <span className="text-warn-fg">{sk.reason}</span>
                        </div>
                      ))}

                      {runDetail.cancels.map((c) => (
                        <div
                          key={c.cancel_id}
                          className="flex flex-wrap items-center gap-2 rounded-lg border border-border-soft bg-inset/40 px-3 py-1.5 text-2xs"
                        >
                          <Badge tone={c.outcome === "confirmed" ? "ok" : "warn"}>
                            {CANCEL_OUTCOME_LABEL[c.outcome] ?? c.outcome}
                          </Badge>
                          <span className="font-medium text-foreground">
                            <SecurityLabel security={c.security} />
                          </span>
                          <span className="font-mono text-muted-foreground tabular-nums">
                            撤除 {shares(c.cancelled_shares)} 股
                          </span>
                          {c.reason && <span className="text-warn-fg">{c.reason}</span>}
                        </div>
                      ))}

                      {runDetail.watchlist_diffs.map((d) => (
                        <div
                          key={`${d.watchlist_id}-${d.occurred_at}`}
                          className="flex flex-wrap items-center gap-2 rounded-lg border border-border-soft bg-inset/40 px-3 py-1.5 text-2xs"
                        >
                          <span className="font-medium text-foreground">
                            股票池：{d.watchlist_name}
                          </span>
                          <Badge tone="mute">
                            {WATCHLIST_OP_LABEL[d.operation] ?? d.operation}
                          </Badge>
                          <span className="font-mono text-muted-foreground tabular-nums">
                            +{d.joined.length} / -{d.removed.length} / 更新 {d.updated.length}
                          </span>
                        </div>
                      ))}

                      {roundActionCount === 0 && (
                        <p className="py-3 text-2xs text-faint">
                          本轮未产生交易计划、规划跳过、撤单、仓位上限调整或股票池变更。
                        </p>
                      )}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            </>
          ) : null}
        </div>
      </div>
    </section>
  );
}
