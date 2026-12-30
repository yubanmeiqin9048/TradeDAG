import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  GitFork,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { ApiError } from "@/shared/api/client";
import { queryKeys } from "@/shared/api/queries";
import {
  api,
  type FormulaSnapshot,
  type GraphNode,
  type NodeResult,
  type Subject,
} from "@/shared/api/resources";
import { PositionLimitActionsList } from "@/shared/components/position-limit-actions";
import { SecurityLabel, securityText } from "@/shared/components/security-label";
import { formatPrice, shares, shortId } from "@/shared/lib/format";
import {
  CANCEL_OUTCOME_LABEL,
  calcPortRatioPercent,
  formatPortRatio,
  formatValueWithUnit,
  isNodeFailureStatus,
  RESULT_STATUS,
  SIDE,
} from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuRadioItemIndicator,
  DropdownMenuTrigger,
} from "@/shared/ui/dropdown-menu";
import { Input } from "@/shared/ui/input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/shared/ui/tabs";
import { Tip } from "@/shared/ui/tooltip";

import {
  isScalarFieldRef,
  nodePorts,
  ROUTE_INCOMPUTABLE_PORT_ID,
  type Comparison,
  type ConditionNode,
  type NumericOperand,
} from "@/features/workflow-editor/lib/graph";
import { strategyLabel, unitLabelWithType } from "@/features/workflow-editor/lib/node-summary";
import { comparisonText, conditionSummary, operandText } from "@/features/workflow-editor/lib/route-rules";
import {
  collectLeafConditions,
  EVAL_STATUS_LABEL,
  evaluationLeaves,
  evaluationMeasurementText,
  nodeConfigDetails,
  sameUse,
  snapshotDefinitions,
  subjectKey,
  type NodeCatalog,
} from "./run-stock-trace";

export function outputPortLabel(node: GraphNode | undefined, portId: string): string {
  if (node) {
    const found = nodePorts(node.config).find((p) => p.direction === "out" && p.port_id === portId);
    if (found) return found.label;
  }
  return portId;
}

/** 根据成员视图与节点类型，返回切页标签。 */
export function memberTabLabel(
  nodeKind: GraphNode["config"]["kind"] | undefined,
  tab: "members" | "skipped-members",
  result: Pick<NodeResult, "total" | "skipped_total">,
): string {
  if (tab === "skipped-members") return `不可计算 ${result.skipped_total ?? 0}`;
  const noun: Record<GraphNode["config"]["kind"], string> = {
    trigger: "入口",
    source: "候选",
    watchlist: "入池成员",
    positions: "持仓",
    open_orders: "在途委托",
    securities: "指定股票",
    compute: "计算结果",
    route: "已分流",
    set: "结果",
    sort: "已排序",
    take: "保留",
    watchlist_write: "写入股票池",
    position_limit: "设置仓位",
    trade: "交易意图",
    cancel: "撤单",
  };
  return `${nodeKind ? noun[nodeKind] : "保留"} ${result.total}`;
}

function mergeSnapshotIds(
  nodeSnapshotIds: readonly string[] | undefined,
  memberSnapshotIds: readonly string[],
): string[] {
  return Array.from(new Set([...(nodeSnapshotIds ?? []), ...memberSnapshotIds]));
}

function orderSnapshotIdsNodeFirst(
  nodeSnapshotIds: readonly string[] | undefined,
  memberSnapshotIds: readonly string[],
): string[] {
  const nodeIds = nodeSnapshotIds ?? [];
  return [
    ...nodeIds.filter((id) => memberSnapshotIds.includes(id)),
    ...memberSnapshotIds.filter((id) => !nodeIds.includes(id)),
  ];
}

const MEMBER_TABLE_SCROLL_CLASS = "min-h-[180px] flex-1 overflow-auto";
const MEMBER_TABLE_HEAD_ROW_CLASS =
  "text-2xs text-faint [&>th]:sticky [&>th]:top-0 [&>th]:z-10 [&>th]:h-8 [&>th]:whitespace-nowrap [&>th]:border-b [&>th]:border-border-soft [&>th]:bg-inset [&>th]:px-3 [&>th]:text-right [&>th]:font-medium sm:[&>th]:px-4";

export function Members({
  result,
  node,
  nodes,
  edges,
  kindName,
  catalog,
  initialPortId,
  swimlanePortId,
  onActivePortChange,
  runSnapshots,
  selectedSubjectKey,
  onSelectSubject,
  traceExpanded = false,
  tracePanel,
}: {
  result: NodeResult;
  node: GraphNode | undefined;
  nodes: GraphNode[];
  edges: readonly { source_node_id: string; source_port_id: string; target_node_id: string; target_port_id: string; kind: string }[];
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  initialPortId?: string;
  swimlanePortId?: string;
  onActivePortChange?: (portId: string) => void;
  runSnapshots?: FormulaSnapshot[];
  selectedSubjectKey?: string;
  onSelectSubject: (subject: Subject) => void;
  traceExpanded?: boolean;
  tracePanel?: ReactNode;
}) {
  const [kind, setKind] = useState<"members" | "skipped-members">("members");
  const [order, setOrder] = useState<SortOrder>("asc");
  const [activePortId, setActivePortId] = useState<string>(
    () => initialPortId ?? result.ports[0]?.port_id ?? "",
  );
  const [search, setSearch] = useState("");
  useEffect(() => {
    if (initialPortId && result.ports.some((p) => p.port_id === initialPortId)) {
      setActivePortId(initialPortId);
      if (initialPortId === ROUTE_INCOMPUTABLE_PORT_ID) setKind("members");
      setSearch("");
    }
  }, [initialPortId, result.result_id]);
  const multiPort = result.ports.length > 1;
  const resolvedPortId =
    result.ports.find((p) => p.port_id === activePortId)?.port_id ?? result.ports[0]?.port_id ?? "";
  const activePort = result.ports.find((p) => p.port_id === resolvedPortId);
  const queryPortId = resolvedPortId || "out";
  const {
    page: currentPage,
    pageSize,
    offset,
    setPage,
    setPageSize,
  } = usePagination({
    initialPageSize: 100,
    scopeKey: JSON.stringify([result.result_id, resolvedPortId, kind, order]),
  });
  const members = useQuery({
    ...workbenchQueryOptions({
      queryKey: [
        ...queryKeys.runs.members(
          result.run_id,
          result.node_id,
          result.result_id,
          queryPortId,
          kind,
          offset,
          pageSize,
          order,
        ),
        result.status,
        result.total,
        result.skipped_total,
        activePort?.status,
        activePort?.total,
        activePort?.skipped_total,
      ],
      queryFn: async (s) => {
        const page = await api.portMembers(
          result.run_id,
          result.node_id,
          queryPortId,
          kind,
          { offset, limit: pageSize, order },
          s,
        );
        return { kind, portId: resolvedPortId, offset, limit: pageSize, order, page };
      },
      topics: ["runs"],
    }),
    placeholderData: keepPreviousData,
  });
  const pageData =
    members.data?.kind === kind &&
    members.data.portId === resolvedPortId &&
    members.data.offset === offset &&
    members.data.limit === pageSize &&
    members.data.order === order
      ? members.data.page
      : undefined;
  const rawList = pageData?.items ?? [];
  const needle = search.trim().toLowerCase();
  const list = needle
    ? rawList.filter((m) => securityText(m.subject).toLowerCase().includes(needle))
    : rawList;
  const nodeKind = node?.config.kind;
  const isRoute = nodeKind === "route";
  const isSort = nodeKind === "sort";
  const isTrade = nodeKind === "trade";
  const routeConfig = node?.config.kind === "route" ? node.config : undefined;
  const activeRouteRule =
    routeConfig?.rules.find((r) => r.port_id === resolvedPortId) ??
    (routeConfig?.rules.length === 1 ? routeConfig.rules[0] : undefined);
  const sortConfig = node?.config.kind === "sort" ? node.config : undefined;
  const memberSnapshotIds = Array.from(
    new Set(list.flatMap((m) => Object.keys(m.outputs ?? {}))),
  );
  const snapshotIds = mergeSnapshotIds(result.snapshot_ids, memberSnapshotIds);
  const snaps = useQuery(
    workbenchQueryOptions({
      queryKey: ["snapshots", "node", snapshotIds],
      queryFn: (s) => Promise.all(snapshotIds.map((id) => api.snapshot(id, s))),
      enabled: snapshotIds.length > 0,
      staleTime: Infinity,
    }),
  );
  const resolvedSnaps = useMemo(() => {
    const byId = new Map<string, FormulaSnapshot>();
    for (const sn of runSnapshots ?? []) byId.set(sn.snapshot_id, sn);
    for (const sn of snaps.data ?? []) byId.set(sn.snapshot_id, sn);
    return [...byId.values()];
  }, [runSnapshots, snaps.data]);
  const resolvedDefs = useMemo(() => snapshotDefinitions(resolvedSnaps), [resolvedSnaps]);
  const orderedSnapshotIds = orderSnapshotIdsNodeFirst(result.snapshot_ids, memberSnapshotIds);
  const outputs = orderedSnapshotIds.flatMap((id) => {
    const names = Array.from(new Set(list.flatMap((m) => Object.keys(m.outputs[id] ?? {}))));
    return names.map((name) => ({ id, name }));
  });
  const colName = (id: string, output: string) => {
    const sn = resolvedSnaps.find((x) => x?.snapshot_id === id);
    if (!sn) return shortId(id, "#");
    const d = sn.definition;
    const name = d.name.split(" · ").pop() || d.name;
    const args = d.parameters.map((p) => {
      const val = sn.use.parameters[p.name];
      return val != null ? operandText(val as NumericOperand, resolvedDefs) : String(p.default);
    });
    const out = d.outputs.length > 1 ? `.${output}` : "";
    return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}`;
  };
  const isSignalOutput = (id: string, output: string) => {
    const sn = resolvedSnaps.find((x) => x?.snapshot_id === id);
    return sn?.definition.outputs.find((o) => o.name === output)?.kind === "signal";
  };
  const activeLeafConditions = activeRouteRule ? collectLeafConditions(activeRouteRule.condition) : [];
  const outputComparison = (id: string, output: string) => {
    if (!activeRouteRule) return undefined;
    const sn = resolvedSnaps.find((x) => x?.snapshot_id === id);
    if (!sn) return undefined;
    for (const [index, cond] of activeLeafConditions.entries()) {
      if (cond.left.kind === "formula" && cond.left.output === output && sameUse(cond.left.use, sn.use)) {
        return { comparison: cond.comparison, index };
      }
    }
    return undefined;
  };
  const outputSortMeta = (id: string, output: string): string | undefined => {
    if (!sortConfig) return undefined;
    const sn = resolvedSnaps.find((x) => x?.snapshot_id === id);
    if (!sn) return undefined;
    const term = sortConfig.terms.find((t) => {
      const use = t.value.kind === "formula" ? t.value.use : null;
      return Boolean(use && use.outputs.includes(output) && sameUse(use, sn.use));
    });
    if (!term) return undefined;
    const dir = term.direction === "descending" ? "↓" : "↑";
    return sortConfig.method === "weighted" ? `${dir} 权${term.weight}` : dir;
  };
  const scalarHint = (field: "rank" | "score"): string | undefined => {
    if (!activeRouteRule) return undefined;
    const rules = activeLeafConditions
      .filter((c) => isScalarFieldRef(c.left as NumericOperand) === field)
      .map((c) => comparisonText(c.comparison as Comparison, resolvedDefs));
    return rules.length ? rules.join(" · ") : undefined;
  };
  const computedCols = useMemo(() => {
    const seen = new Map<string, { source_node_id: string; source_node_name: string; name: string }>();
    for (const m of list) {
      for (const cf of m.computed_fields ?? []) {
        const key = `${cf.source_node_id}\0${cf.name}`;
        if (!seen.has(key)) {
          seen.set(key, {
            source_node_id: cf.source_node_id,
            source_node_name: cf.source_node_name,
            name: cf.name,
          });
        }
      }
    }
    const items = [...seen.values()];
    const nameCounts = new Map<string, number>();
    for (const item of items) nameCounts.set(item.name, (nameCounts.get(item.name) ?? 0) + 1);
    return items.map((item) => ({
      ...item,
      key: `${item.source_node_id}\0${item.name}`,
      label: (nameCounts.get(item.name) ?? 0) > 1 ? `${item.name}（${item.source_node_name}）` : item.name,
    }));
  }, [list]);
  const rankHint = scalarHint("rank");
  const scoreHint = scalarHint("score");

  const memberColumns = {
    conditions: isRoute && list.some((m) => m.evaluations.length > 0),
    rank: list.some((m) => m.rank !== null),
    score: sortConfig?.method !== "lexicographic" && list.some((m) => m.score !== null),
    hitCount: list.some((m) => m.strategy_hit_count != null),
    holdings: list.some((m) => (m.holdings?.length ?? 0) > 0),
    openOrders: list.some((m) => (m.open_orders?.length ?? 0) > 0),
    cancelActions: list.some((m) => (m.cancel_actions?.length ?? 0) > 0),
    shares: list.some((m) => m.shares !== null && (m.holdings?.length ?? 0) === 0),
    sources: list.some((m) => (m.source_ids?.length ?? 0) > 0),
    sequence: isTrade || nodeKind === "take",
  };

  const conditionTitles = activeRouteRule
    ? activeRouteRule.condition.items.map((cond, idx) => `条件${idx + 1}：${conditionSummary(cond as ConditionNode, resolvedDefs)}`)
    : [];
  const isSwimlaneScoped = Boolean(multiPort && swimlanePortId && resolvedPortId === swimlanePortId);
  const activePortKnown = activePort
    ? activePort.status === "succeeded" || activePort.status === "partial"
    : false;
  const activePortRatio =
    activePort && activePortKnown
      ? formatPortRatio(calcPortRatioPercent(activePort.total, result.input_total, activePortKnown))
      : undefined;
  const configDetails = nodeConfigDetails(
    node,
    nodes,
    edges,
    kindName,
    catalog,
    snaps.data,
    multiPort ? resolvedPortId : undefined,
    isSwimlaneScoped,
  );

  const isIncomputablePort = resolvedPortId === ROUTE_INCOMPUTABLE_PORT_ID;
  const hasProblem =
    kind === "skipped-members" || isIncomputablePort || list.some((m) => m.problem != null);
  const tabs: ("members" | "skipped-members")[] = [
    "members",
    ...(!isIncomputablePort && (isRoute || isSort || (result.skipped_total ?? 0) > 0 || kind === "skipped-members")
      ? (["skipped-members"] as const)
      : []),
  ];

  const scoreHeading =
    sortConfig?.method === "weighted"
      ? "综合分"
      : sortConfig?.method === "single"
        ? "排序值"
        : "得分";

  const selectPort = (portId: string) => {
    setActivePortId(portId);
    onActivePortChange?.(portId);
    if (portId === ROUTE_INCOMPUTABLE_PORT_ID) setKind("members");
    setSearch("");
  };
  const showTabs = tabs.length > 1;
  const showSearch = rawList.length > 5;
  const showOrderToggle = (pageData?.total ?? 0) > 1 || order !== "asc";
  const showToolbar = multiPort || showTabs || showSearch || showOrderToggle;

  return (
    <div className={cn("flex min-h-0 flex-1 flex-col bg-card", !traceExpanded && "overflow-y-auto")}>
      <ErrorBanner error={snaps.error} className="m-2.5" />
      {!traceExpanded && showToolbar && (
        <div className="flex flex-none flex-wrap items-center gap-1.5 border-b border-border-soft bg-card px-3 py-1.5 sm:gap-2 sm:px-5 sm:py-2">
          {multiPort &&
            (isSwimlaneScoped ? (
              <span className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-border-soft bg-inset/70 px-2.5 text-2xs font-medium text-foreground">
                <GitFork aria-hidden className="size-3 shrink-0 text-faint" />
                <span className="max-w-[140px] truncate sm:max-w-[200px]">{outputPortLabel(node, resolvedPortId)}</span>
                <span className="font-mono font-semibold tabular-nums">
                  {activePortKnown && activePort ? activePort.total : "—"}
                </span>
                {activePortKnown && result.input_total > 0 && activePortRatio && activePortRatio !== "—" && (
                  <span className="font-mono text-[10px] text-faint tabular-nums">{activePortRatio}</span>
                )}
              </span>
            ) : (
              <Tabs value={resolvedPortId} onValueChange={selectPort}>
                <TabsList aria-label="输出端口" className="h-7 p-0.5">
                  {result.ports.map((p) => {
                    const connected = edges.some(
                      (e) => e.kind === "data" && e.source_node_id === result.node_id && e.source_port_id === p.port_id,
                    );
                    const portKnown = p.status === "succeeded" || p.status === "partial";
                    const ratio = formatPortRatio(calcPortRatioPercent(p.total, result.input_total, portKnown));
                    return (
                      <TabsTrigger
                        key={p.port_id}
                        value={p.port_id}
                        className={cn(
                          "h-6 gap-1 px-2 py-0 text-2xs",
                          portKnown && p.total === 0 && "opacity-65",
                          p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && p.total > 0 && "text-warn-fg",
                        )}
                      >
                        <span>
                          {outputPortLabel(node, p.port_id)}
                          {!connected ? "（未连接）" : ""}
                        </span>{" "}
                        <span className="font-mono tabular-nums">
                          {portKnown ? p.total : "—"}
                        </span>
                        {portKnown && result.input_total > 0 && (
                          <>
                            {" "}
                            <span className="font-mono text-[10px] text-faint tabular-nums">{ratio}</span>
                          </>
                        )}
                      </TabsTrigger>
                    );
                  })}
                </TabsList>
              </Tabs>
            ))}
          {showTabs ? (
            <Tabs
              value={kind}
              onValueChange={(next) => {
                setKind(next as "members" | "skipped-members");
                setSearch("");
              }}
            >
              <TabsList aria-label="成员分类" className="h-7 p-0.5">
                {tabs.map((r) => (
                  <TabsTrigger key={r} value={r} className="h-6 px-2.5 py-0 text-2xs">
                    {memberTabLabel(nodeKind, r, activePort ?? result)}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          ) : (
            <span className="inline-flex h-7 items-center text-2xs font-medium text-muted-foreground tabular-nums">
              {memberTabLabel(nodeKind, kind, activePort ?? result)}
            </span>
          )}
          <div className="ml-auto flex items-center gap-2">
            {isSwimlaneScoped && (
              <DropdownMenu>
                <DropdownMenuTrigger
                  aria-label="切换其他出口"
                  className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-md px-2 text-2xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                >
                  <span>其他出口</span>
                  <ChevronDown aria-hidden className="size-3 text-faint" />
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="min-w-[200px]">
                  <DropdownMenuRadioGroup aria-label="输出端口" value={resolvedPortId} onValueChange={selectPort}>
                    {result.ports.map((p) => {
                      const connected = edges.some(
                        (e) => e.kind === "data" && e.source_node_id === result.node_id && e.source_port_id === p.port_id,
                      );
                      const portKnown = p.status === "succeeded" || p.status === "partial";
                      const ratio = formatPortRatio(calcPortRatioPercent(p.total, result.input_total, portKnown));
                      return (
                        <DropdownMenuRadioItem
                          key={p.port_id}
                          value={p.port_id}
                          closeOnClick
                          className="flex cursor-pointer items-center justify-between gap-3 rounded-md px-2.5 py-1.5 text-xs text-body outline-none select-none transition-colors data-highlighted:bg-accent"
                        >
                          <span className="flex min-w-0 items-center gap-1.5">
                            <DropdownMenuRadioItemIndicator keepMounted className="shrink-0 text-foreground data-unchecked:invisible">
                              <Check aria-hidden className="size-3.5" />
                            </DropdownMenuRadioItemIndicator>
                            <span className="truncate">
                              {outputPortLabel(node, p.port_id)}
                              {!connected ? "（未连接）" : ""}
                            </span>
                          </span>
                          <span className="shrink-0 font-mono text-2xs text-muted-foreground tabular-nums">
                            {portKnown ? p.total : "—"}
                            {portKnown && result.input_total > 0 && ratio !== "—" ? ` · ${ratio}` : ""}
                          </span>
                        </DropdownMenuRadioItem>
                      );
                    })}
                  </DropdownMenuRadioGroup>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
            {showOrderToggle && (
              <SortOrderToggle
                size="xs"
                ascLabel="顺序"
                descLabel="倒序"
                order={order}
                onChange={setOrder}
              />
            )}
            {showSearch && (
              <div className="relative w-36 sm:w-44">
                <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-3 -translate-y-1/2 text-faint" />
                <Input
                  aria-label="筛选证券名称或代码"
                  placeholder="搜名称或代码…"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  className="h-7 pr-6 pl-7 text-2xs"
                />
                {search && (
                  <button
                    type="button"
                    aria-label="清除搜索"
                    onClick={() => setSearch("")}
                    className="absolute top-1/2 right-1.5 grid size-4 -translate-y-1/2 place-items-center rounded text-faint hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      )}
      {!traceExpanded && configDetails && (
        <div className="flex max-h-16 flex-none flex-wrap items-center gap-x-2 gap-y-1 overflow-y-auto border-b border-border-soft bg-inset/30 px-3 py-1.5 text-2xs sm:max-h-24 sm:px-5">
          <span className="inline-flex shrink-0 items-center gap-1 font-medium text-muted-foreground">
            <SlidersHorizontal aria-hidden className="size-3 text-faint" />
            {configDetails.heading}
          </span>
          {configDetails.items.map((item, idx) => (
            <span key={idx} className="inline-flex items-center gap-2 font-sans text-body tabular-nums">
              {idx > 0 && <span aria-hidden className="text-faint">·</span>}
              <span>{item}</span>
            </span>
          ))}
          {!isSwimlaneScoped && routeConfig?.match_mode === "independent" && (
            <span className="text-2xs text-faint">· 独立匹配允许多路命中</span>
          )}
        </div>
      )}
      {!traceExpanded && (result.position_limit_actions?.length ?? 0) > 0 && (
        <div className="flex-none border-b border-border-soft bg-inset/30 px-3 py-2 sm:px-5">
          <PositionLimitActionsList
            title="单元总仓位上限变更"
            actions={result.position_limit_actions}
            unitNameOf={(uid) => unitLabelWithType(uid, catalog)}
          />
        </div>
      )}
      {!traceExpanded && result.watchlist_diff && (
        <div
          data-testid="watchlist-diff-summary"
          className="flex flex-none flex-wrap items-center gap-2 border-b border-border-soft bg-inset/40 px-3 py-1.5 text-2xs sm:px-5"
        >
          <span className="font-medium text-foreground">
            股票池变更（{result.watchlist_diff.watchlist_name}）
          </span>
          <Badge tone="ok">加入 {result.watchlist_diff.joined.length}</Badge>
          <Badge tone="mute">移出 {result.watchlist_diff.removed.length}</Badge>
          <Badge tone="mute">更新 {result.watchlist_diff.updated.length}</Badge>
          <Badge tone="mute">保留 {result.watchlist_diff.unchanged.length}</Badge>
          {result.watchlist_diff.skipped.length > 0 && (
            <Badge tone="warn">跳过未知 {result.watchlist_diff.skipped.length}</Badge>
          )}
        </div>
      )}
      {!traceExpanded && result.problem && node?.config.kind === "watchlist_write" && (
        <div data-testid="watchlist-write-failure" className="flex-none border-b border-border-soft px-3 py-2 sm:px-5">
          <Banner tone="warn" variant="inline">
            <span className="font-medium">股票池写入未生效：</span>
            {result.problem.message}
          </Banner>
        </div>
      )}
      {!traceExpanded && (
      <div className={MEMBER_TABLE_SCROLL_CLASS}>
        {!!list.length && (
          <table className="w-full border-separate border-spacing-0 text-xs">
            <thead>
              <tr className={MEMBER_TABLE_HEAD_ROW_CLASS}>
                {memberColumns.sequence && <th className="w-14 !text-left">顺位</th>}
                <th className="!text-left">证券</th>
                {memberColumns.sources && <th className="!text-left">来源策略</th>}
                {memberColumns.hitCount && <th>策略命中数</th>}
                {memberColumns.conditions && (
                  <th className="!text-center">
                    条件（{activeRouteRule?.condition.combine === "any" ? "任一" : "全部"}）
                  </th>
                )}
                {memberColumns.rank && (
                  <th>
                    <Tip content={rankHint ? `条件：${rankHint}` : undefined}>
                      <span>
                        {isSort ? "名次" : "原名次"}
                        {rankHint && (
                          <span className="ml-1 rounded border border-border-soft bg-card/80 px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                            {rankHint}
                          </span>
                        )}
                      </span>
                    </Tip>
                  </th>
                )}
                {memberColumns.score && (
                  <th>
                    <Tip content={scoreHint ? `条件：${scoreHint}` : undefined}>
                      <span>
                        {scoreHeading}
                        {scoreHint && (
                          <span className="ml-1 rounded border border-border-soft bg-card/80 px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                            {scoreHint}
                          </span>
                        )}
                      </span>
                    </Tip>
                  </th>
                )}
                {outputs.map((o) => {
                  const cmp = outputComparison(o.id, o.name)?.comparison;
                  const signal = isSignalOutput(o.id, o.name);
                  const sortMeta = outputSortMeta(o.id, o.name);
                  const hint = cmp ? comparisonText(cmp as Comparison, resolvedDefs, signal) : sortMeta;
                  const label = colName(o.id, o.name);
                  return (
                    <th key={`${o.id}:${o.name}`} className="max-w-56 truncate">
                      <Tip content={hint ? `${label} (${hint})` : label}>
                        <span>
                          {label}
                          {hint && (
                            <span className="ml-1 rounded border border-border-soft bg-card/80 px-1 py-0.5 font-mono text-2xs text-muted-foreground">
                              {hint}
                            </span>
                          )}
                        </span>
                      </Tip>
                    </th>
                  );
                })}
                {computedCols.map((col) => (
                  <th key={col.key} className="max-w-44 truncate">
                    <Tip content={col.label}>
                      <span>{col.label}</span>
                    </Tip>
                  </th>
                ))}
                {memberColumns.holdings && <th className="!text-left">各单元持仓</th>}
                {memberColumns.openOrders && <th className="!text-left">在途委托明细</th>}
                {memberColumns.cancelActions && <th className="!text-left">撤单处理</th>}
                {memberColumns.shares && <th>股数</th>}
                {hasProblem && <th className="!text-left">原因</th>}
              </tr>
            </thead>
            <tbody>
              {list.map((m, i) => {
                const mKey = subjectKey(m.subject);
                const isTraced = selectedSubjectKey === mKey;
                const ruleEval = m.evaluations.find((evaluation) => evaluation.port_id === activeRouteRule?.port_id);
                const leaves = ruleEval ? evaluationLeaves(ruleEval.condition) : [];
                return (
                <tr
                  key={i}
                  data-member-row={mKey}
                  aria-selected={isTraced || undefined}
                  onClick={() => onSelectSubject(m.subject)}
                  className={cn(
                    "cursor-pointer tabular-nums transition-colors even:bg-inset/35 hover:bg-inset/70 [&>td]:h-9 [&>td]:whitespace-nowrap [&>td]:border-b [&>td]:border-border-soft [&>td]:px-3 [&>td]:text-right sm:[&>td]:px-4 [&:last-child>td]:border-b-0",
                    isTraced && "bg-inset hover:bg-accent",
                  )}
                >
                  {memberColumns.sequence && (
                    <td className="!text-left font-mono">
                      <RankNumber value={offset + i + 1} />
                    </td>
                  )}
                  <td className="!text-left text-body">
                    <button
                      type="button"
                      className="inline-flex cursor-pointer items-center gap-1.5 rounded-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    >
                      <span className="sr-only">追溯成员 </span>
                      {isTraced && <StatusDot tone="live" />}
                      <SecurityLabel security={m.subject} />
                      {"unit_id" in m.subject && (
                        <span className="text-2xs text-faint">· {unitLabelWithType(m.subject.unit_id, catalog)}</span>
                      )}
                    </button>
                  </td>
                  {memberColumns.sources && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {m.source_ids.length
                        ? m.source_ids.map((sid) => strategyLabel(sid, catalog)).join("、")
                        : "—"}
                    </td>
                  )}
                  {memberColumns.hitCount && (
                    <td className="font-mono font-medium text-foreground">
                      {m.strategy_hit_count == null ? "—" : m.strategy_hit_count}
                    </td>
                  )}
                  {memberColumns.conditions && (
                    <td className="!text-center">
                      {m.evaluations.length ? (() => {
                        const activeEval =
                          (activeRouteRule
                            ? m.evaluations.find((ev) => ev.port_id === activeRouteRule.port_id)
                            : undefined) ?? m.evaluations[0]!;
                        const items = activeEval.condition.items;
                        const condNodes = activeRouteRule?.condition.items ?? [];
                        const inlineMeasurements = items
                          .map((item, idx) => evaluationMeasurementText(item, condNodes[idx], resolvedDefs))
                          .filter((x): x is string => x !== null);
                        return (
                          <Tip
                            content={
                              <div className="space-y-0.5 whitespace-pre-line">
                                {items
                                  .map((item, idx) => {
                                    const meas = evaluationMeasurementText(item, condNodes[idx], resolvedDefs);
                                    return `${conditionTitles[idx] ?? `条件${idx + 1}`} → ${EVAL_STATUS_LABEL[item.status]}${meas ? `（实测 ${meas}）` : ""}`;
                                  })
                                  .join("\n")}
                              </div>
                            }
                          >
                            <span className="inline-flex flex-col items-center justify-center gap-0.5">
                              <span className="inline-flex items-center justify-center gap-1">
                                {items.map((item, idx) => (
                                  <span
                                    key={idx}
                                    aria-label={EVAL_STATUS_LABEL[item.status]}
                                    className={cn(
                                      "inline-grid size-5 place-items-center rounded-md border text-[10px] font-medium",
                                      item.status === "matched"
                                        ? "border-border-soft bg-inset text-body"
                                        : item.status === "not_matched"
                                          ? "border-destructive/25 bg-inset text-fail-fg"
                                          : item.status === "not_computable"
                                            ? "border-warn-border bg-warn-surface text-warn-fg"
                                            : "border-border-soft bg-inset/40 text-faint",
                                    )}
                                  >
                                    {item.status === "matched" ? (
                                      <Check aria-hidden className="size-3" strokeWidth={2.25} />
                                    ) : item.status === "not_matched" ? (
                                      <X aria-hidden className="size-3" strokeWidth={2.25} />
                                    ) : item.status === "not_computable" ? (
                                      <AlertTriangle aria-hidden className="size-3" strokeWidth={2.25} />
                                    ) : (
                                      <span aria-hidden>—</span>
                                    )}
                                  </span>
                                ))}
                              </span>
                              {inlineMeasurements.length > 0 && (
                                <span className="font-mono text-2xs text-muted-foreground">
                                  {inlineMeasurements.join(" · ")}
                                </span>
                              )}
                            </span>
                          </Tip>
                        );
                      })() : (
                        <span className="text-faint">—</span>
                      )}
                    </td>
                  )}
                  {memberColumns.rank && (
                    <td className="font-mono">
                      {m.rank === null ? "—" : <RankNumber value={m.rank} muted={!isSort} />}
                    </td>
                  )}
                  {memberColumns.score && (
                    <td className="font-mono font-medium text-foreground">
                      <Tip content={m.score == null ? undefined : String(m.score)}>
                        <span>{num(m.score)}</span>
                      </Tip>
                    </td>
                  )}
                  {outputs.map((o) => {
                    const v = m.outputs[o.id]?.[o.name];
                    const signal = isSignalOutput(o.id, o.name);
                    const reference = outputComparison(o.id, o.name);
                    const leaf = reference && leaves[reference.index];
                    const status = leaf?.status;
                    const matched = status === "matched" ? true : status === "not_matched" ? false : undefined;
                    const isBoolSignal = signal && typeof v === "number";
                    const text = isBoolSignal ? (v !== 0 ? "是" : "否") : num(v);
                    const tipValue = isBoolSignal ? text : String(v);
                    const tip =
                      v == null
                        ? undefined
                        : reference && status
                          ? `${tipValue}（${comparisonText(reference.comparison as Comparison, resolvedDefs, signal)}：${EVAL_STATUS_LABEL[status]}）`
                          : tipValue;
                    return (
                      <td
                        key={`${o.id}:${o.name}`}
                        className={cn(
                          "font-mono text-foreground",
                          matched === true && "font-medium",
                          matched === false && "font-medium text-fail-fg",
                        )}
                      >
                        <Tip content={tip}>
                          {isBoolSignal ? (
                            <Badge
                              tone={matched === false ? "fail" : reference && !matched ? "mute" : v !== 0 ? "ok" : "mute"}
                              className={cn(
                                "font-sans",
                                matched !== false && v === 0 && "border-border-soft/60 bg-transparent font-normal text-faint",
                              )}
                            >
                              {text}
                            </Badge>
                          ) : (
                            <span>{text}</span>
                          )}
                        </Tip>
                      </td>
                    );
                  })}
                  {computedCols.map((col) => {
                    const cf = (m.computed_fields ?? []).find(
                      (item) => item.source_node_id === col.source_node_id && item.name === col.name,
                    );
                    const formatted =
                      cf?.value == null ? "—" : formatValueWithUnit(cf.value, cf.unit);
                    return (
                      <td key={col.key} className="font-mono text-foreground">
                        <span>{formatted}</span>
                      </td>
                    );
                  })}
                  {memberColumns.holdings && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {(m.holdings?.length ?? 0) > 0 ? (
                        <div className="flex flex-wrap gap-1.5 font-mono tabular-nums">
                          {(m.holdings ?? []).map((h) => (
                            <span key={h.unit_id} className="rounded bg-inset px-1.5 py-0.5">
                              {unitLabelWithType(h.unit_id, catalog)} · {shares(h.shares)}股(可卖{shares(h.sellable_shares)}) · 成本{h.cost_price}
                            </span>
                          ))}
                        </div>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {memberColumns.openOrders && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {(m.open_orders?.length ?? 0) > 0 ? (
                        <div className="flex flex-wrap gap-1.5 font-mono tabular-nums">
                          {(m.open_orders ?? []).map((o) => (
                            <span key={o.order_id} className="rounded bg-inset px-1.5 py-0.5">
                              {unitLabelWithType(o.unit_id, catalog)} · {SIDE[o.side]} {formatPrice(o.order_price, "security" in m.subject ? m.subject.security : m.subject)}元 · 成{shares(o.filled_shares)}/报{shares(o.order_shares)}/余{shares(o.remaining_shares)} · 等待{Math.round(o.wait_seconds)}s · {shortId(o.order_id, "O-")}
                            </span>
                          ))}
                        </div>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {memberColumns.cancelActions && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {(m.cancel_actions?.length ?? 0) > 0 ? (
                        <div className="flex flex-wrap gap-1.5 font-mono tabular-nums">
                          {(m.cancel_actions ?? []).map((act) => {
                            const [label, tone] = CANCEL_OUTCOME_LABEL[act.outcome];
                            return (
                              <span key={act.order_id} className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5">
                                <Badge tone={tone}>{label}</Badge>
                                <span>
                                  {unitLabelWithType(act.unit_id, catalog)} · {SIDE[act.side]} 余{shares(act.remaining_shares)}股 · {shortId(act.order_id, "O-")}
                                </span>
                                {act.reason && <span className="text-faint">({act.reason})</span>}
                              </span>
                            );
                          })}
                        </div>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {memberColumns.shares && (
                    <td className="font-mono font-medium text-foreground">
                      {m.shares === null ? "—" : shares(m.shares)}
                    </td>
                  )}
                  {hasProblem && (
                    <td className="max-w-72 truncate !text-left text-2xs text-body">
                      <Tip content={m.problem?.message}>
                        <span>{m.problem?.message ?? "—"}</span>
                      </Tip>
                    </td>
                  )}
                </tr>
                );
              })}
            </tbody>
          </table>
        )}
        {!pageData && !members.error ? (
          <div className="space-y-1.5 px-4 py-3">
            <Skeleton className="h-7 w-full" />
            <Skeleton className="h-7 w-full" />
            <Skeleton className="h-7 w-2/3" />
          </div>
        ) : list.length === 0 && !members.error && !needle && isNodeFailureStatus(result.status) ? (
          <div data-state-kind="node_failed" className="p-4">
            <EmptyState
              tone="warn"
              title="节点失败"
              description={result.problem?.message ?? `节点执行未成功（${RESULT_STATUS[result.status][0]}），未产出可消费成员`}
            />
          </div>
        ) : list.length === 0 && !members.error && !needle && kind === "members" && (result.status === "succeeded" || result.status === "partial") ? (
          <div data-state-kind="empty_set" className="p-4">
            <EmptyState
              tone="mute"
              title="成功空集"
              description={
                result.input_total === 0
                  ? "本节点输入为空，已成功产出空集合（0 项）"
                  : `本出口已成功完成，零命中产出空集合（0 / ${result.input_total} · 0%）`
              }
            />
          </div>
        ) : (
          <PollStatus
            poll={{ loading: false, error: members.error }}
            compact
            empty={
              needle
                ? `本页没有匹配「${search.trim()}」的证券`
                : kind === "skipped-members"
                  ? "没有不可计算成员"
                  : "没有成员"
            }
            count={list.length}
          />
        )}
      </div>
      )}
      {tracePanel}
      {!traceExpanded && pageData && (
        <PaginationBar
          className="flex-none"
          page={currentPage}
          pageSize={pageSize}
          total={pageData.total}
          itemCount={rawList.length}
          pageSizeOptions={[20, 50, 100, 200]}
          unitLabel="项"
          onPageChange={setPage}
          onPageSizeChange={setPageSize}
        />
      )}
    </div>
  );
}

export function RankNumber({ value, muted = false }: { value: number; muted?: boolean }) {
  if (muted) {
    return <span className="text-muted-foreground">{value}</span>;
  }
  if (value <= 3) {
    return (
      <span
        className={cn(
          "inline-grid h-5 min-w-5 place-items-center rounded-md px-1 font-mono text-2xs font-semibold",
          value === 1
            ? "bg-primary text-primary-foreground"
            : "border border-border-soft bg-inset text-foreground",
        )}
      >
        {value}
      </span>
    );
  }
  return <span className="text-muted-foreground">{value}</span>;
}

/** 公式值截短显示：≥100 保留 2 位，≥1 保留 3 位，其余 4 位；完整值放在悬停提示里。 */
export function num(v: unknown): string {
  if (typeof v !== "number") return v == null ? "—" : String(v);
  const a = Math.abs(v);
  return v.toLocaleString("en-US", {
    maximumFractionDigits: a >= 100 ? 2 : a >= 1 ? 3 : 4,
    useGrouping: false,
  });
}

/** 统一异步列表状态：将加载、错误与空状态在视觉上彻底区分。 */
export function PollStatus({
  poll,
  empty,
  emptyHint,
  emptyAction,
  count,
  compact = false,
}: {
  poll: { error: ApiError | null | undefined; loading: boolean };
  empty: string;
  emptyHint?: string;
  emptyAction?: ReactNode;
  count: number | undefined;
  compact?: boolean;
}) {
  if (count) return null;
  if (poll.loading) {
    return (
      <div className="space-y-1.5 px-4 py-3">
        <Skeleton className="h-6 w-full" />
        <Skeleton className="h-6 w-3/4" />
      </div>
    );
  }
  if (poll.error) {
    return (
      <div className="px-3 py-2">
        <Banner tone="warn" variant="inline">
          {poll.error.problem.message}
        </Banner>
      </div>
    );
  }
  return <EmptyState compact={compact} title={empty} description={emptyHint} action={emptyAction} />;
}
