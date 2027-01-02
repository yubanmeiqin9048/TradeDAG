/**
 * 工作台服务端查询的统一 queryKey 与 queryOptions 工厂。
 * 所有页面、Shell、QuickSwitcher 与 QuickPeek 共享同一套键空间，确保跨组件缓存复用、请求去重与 SSE 按主题失效一致。
 */
import type { ChangeTopic } from "./events";
import {
  api,
  type AvailableField,
  type BacktestConfigPreview,
  type BacktestDailyPosition,
  type BacktestDividendRecord,
  type BacktestOrderRecord,
  type BacktestFillRecord,
  type BacktestAttribution,
  type BacktestAttributionQuery,
  type BacktestReportDetail,
  type BacktestReportSummary,
  type Definition,
  type EntryOverview,
  type EventSamplesQuery,
  type EventSamplesResponse,
  type FormulaSnapshot,
  type GraphInput,
  type ListBacktestDividendsQuery,
  type ListBacktestFillsQuery,
  type ListBacktestOrdersQuery,
  type ListBacktestPositionsQuery,
  type ListBacktestDecisionsQuery,
  type ListBacktestRunsQuery,
  type ListBacktestsQuery,
  type BacktestDecision,
  type BacktestRoundSummary,
  type BacktestRunDetail,
  type Order,
  type Page,
  type Plan,
  type PluginConfigView,
  type PluginsOverview,
  type Revision,
  type ServiceStatus,
  type StrategyGroup,
  type TodayPositionAdvice,
  type TradingEnvironment,
  type Unit,
  type Watchlist,
  type Workflow,
  type WorkflowDraftState,
} from "./resources";
import { workbenchQueryOptions } from "@/shared/lib/query";
import type { SortOrder } from "@/shared/ui/table";

export const STATUS_TOPICS: readonly ChangeTopic[] = ["status", "runs"];
export const ACCOUNT_TOPICS: readonly ChangeTopic[] = ["account", "orders"];
export const ORDER_TOPICS: readonly ChangeTopic[] = ["orders"];
export const PLAN_TOPICS: readonly ChangeTopic[] = ["plans"];
export const BACKTEST_TOPICS: readonly ChangeTopic[] = ["backtests"];
export const PENDING_TOPICS: readonly ChangeTopic[] = ["plans", "orders", "runs", "workflows", "account"];
export const OVERVIEW_TOPICS: readonly ChangeTopic[] = ["account", "orders", "plans", "workflows", "runs"];
export const OVERVIEW_DETAIL_TOPICS: readonly ChangeTopic[] = ["account", "orders", "workflows"];
export const RESOURCE_TOPICS: readonly ChangeTopic[] = ["account", "plans", "orders"];

export const queryKeys = {
  fieldCatalog: ["field-catalog"] as const,
  status: ["status"] as const,
  strategies: ["strategies"] as const,
  advice: {
    today: ["advice", "today"] as const,
  },
  plugins: {
    overview: ["plugins", "overview"] as const,
    config: (pluginId: string) => ["plugins", pluginId, "config"] as const,
  },
  backups: {
    list: (params: { offset: number; limit: number; order?: SortOrder }) => ["backups", params] as const,
    retention: ["settings", "retention"] as const,
    historyCache: ["market", "history-cache"] as const,
  },
  workflows: {
    root: ["workflows"] as const,
    all: ["workflows", "all"] as const,
    page: (params: { offset?: number; limit?: number }) => ["workflows", "page", params] as const,
    revision: (workflowId: string, revisionId: string) =>
      ["workflows", workflowId, "revisions", revisionId] as const,
    draft: (workflowId: string) => ["workflows", workflowId, "draft"] as const,
    eventSamples: (workflowId: string, entryId: string, query: EventSamplesQuery | undefined) =>
      ["workflows", workflowId, "entries", entryId, "event-samples", query ?? null] as const,
    availableFields: (
      workflowId: string,
      nodeId: string,
      fieldIndex: number | null,
      graphKey: string,
    ) => ["workflows", workflowId, "available-fields", nodeId, fieldIndex, graphKey] as const,
    runs: (workflowId: string, params: { offset: number; limit: number; order?: SortOrder }) =>
      ["workflows", workflowId, "runs", params] as const,
    entries: (workflowId: string, revisionId: string) =>
      ["workflows", workflowId, "entries", revisionId] as const,
    entryEvents: (
      workflowId: string,
      entryId: string,
      cursor: { queued: number; loopBlocked: number; latestEventId: string | undefined },
    ) => ["workflows", workflowId, "entries", entryId, "events", cursor] as const,
    entrySkips: (
      workflowId: string,
      entryId: string,
      params: { offset: number; limit: number; order?: SortOrder; skipCount: number },
    ) => ["workflows", workflowId, "entries", entryId, "skips", params] as const,
  },
  runs: {
    detail: (runId: string) => ["runs", runId] as const,
    results: (runId: string, status: string) => ["runs", runId, "results", status] as const,
    execution: (runId: string, status: string) => ["runs", runId, "execution", status] as const,
    snapshots: (snapshotIds: readonly string[]) => ["snapshots", "batch", snapshotIds] as const,
    nodeSnapshots: (snapshotIds: readonly string[]) => ["snapshots", "node", snapshotIds] as const,
    stockTrace: (runId: string, query: string) => ["runs", runId, "trace", query] as const,
    memberTrace: (runId: string, key: string) => ["runs", runId, "member-trace", key] as const,
    members: (
      runId: string,
      nodeId: string,
      resultId: string,
      portId: string | undefined,
      kind: "members" | "skipped-members",
      offset: number,
      limit: number,
      order?: SortOrder,
      cursor?: {
        status: string;
        total: number;
        skippedTotal: number;
        portStatus?: string;
        portTotal?: number;
        portSkippedTotal?: number;
      },
    ) =>
      [
        "runs",
        runId,
        "nodes",
        nodeId,
        resultId,
        portId ?? "",
        kind,
        order !== undefined ? { offset, limit, order } : { offset, limit },
        cursor ?? null,
      ] as const,
  },
  units: {
    all: (environment: TradingEnvironment | undefined) => ["units", "all", environment ?? "all"] as const,
    detail: (unitId: string) => ["units", "detail", unitId] as const,
    page: (params: { offset?: number; limit?: number; environment?: TradingEnvironment }) =>
      ["units", "page", params] as const,
    positions: (unitId: string, params: { offset: number; limit: number; sort?: string; order?: SortOrder }) =>
      ["units", unitId, "positions", params] as const,
    lots: (unitId: string, params: { offset: number; limit: number; sort?: string; order?: SortOrder }) =>
      ["units", unitId, "lots", params] as const,
    reservations: (unitId: string, params: { offset: number; limit: number; sort?: string; order?: SortOrder }) =>
      ["units", unitId, "reservations", params] as const,
    cycles: (unitId: string, offset: number, limit: number, order?: SortOrder) =>
      ["units", unitId, "cycles", order !== undefined ? { offset, limit, order } : { offset, limit }] as const,
  },
  account: {
    snapshot: ["account", "snapshot"] as const,
    reconciliation: ["account", "reconciliation"] as const,
    resources: ["account", "resources"] as const,
    unassigned: ["account", "unassigned"] as const,
    externalTrades: (offset: number, limit: number, order?: SortOrder) =>
      ["account", "external-trades", order !== undefined ? { offset, limit, order } : { offset, limit }] as const,
    feeRule: ["account", "fee-rule"] as const,
  },
  plans: {
    all: ["plans"] as const,
    list: (params: Record<string, unknown>) => ["plans", "list", params] as const,
    detail: (planId: string) => ["plans", planId] as const,
    resources: (planId: string) => ["plans", planId, "resources"] as const,
    linkedOrder: (planId: string) => ["plans", planId, "linked-order"] as const,
  },
  batches: {
    detail: (batchId: string) => ["batches", batchId] as const,
  },
  orders: {
    all: ["orders"] as const,
    list: (params: Record<string, unknown>) => ["orders", "list", params] as const,
    summary: (params: Record<string, unknown>) => ["orders", "summary", params] as const,
    detail: (orderId: string) => ["orders", orderId] as const,
    fills: (orderId: string, params: { offset: number; limit: number; order?: SortOrder }) =>
      ["orders", orderId, "fills", params] as const,
    evidence: (orderId: string, params: { offset: number; limit: number; order?: SortOrder }) =>
      ["orders", orderId, "evidence", params] as const,
    matches: (orderId: string, params: { offset: number; limit: number; order?: SortOrder }) =>
      ["orders", orderId, "matches", params] as const,
  },
  fills: {
    list: (params: Record<string, unknown>) => ["fills", "list", params] as const,
  },
  pending: {
    all: ["pending"] as const,
    overview: (environment: TradingEnvironment | undefined) =>
      ["pending", "overview", environment ?? "all"] as const,
  },
  overview: {
    all: ["overview"] as const,
    summary: (params: Record<string, unknown>) => ["overview", "summary", params] as const,
    detail: (params: Record<string, unknown>) => ["overview", "detail", params] as const,
  },
  formulas: {
    list: (limit: number) => ["formulas", "list", { limit }] as const,
    references: (formulaId: string, params: { offset: number; limit: number; order?: SortOrder }) =>
      ["formulas", formulaId, "references", params] as const,
  },
  watchlists: {
    list: ["watchlists", "list"] as const,
    detail: (watchlistId: string) => ["watchlists", watchlistId] as const,
  },
  replay: {
    summary: (workflowId: string, sessionId: string) =>
      ["workflows", workflowId, "replay", sessionId] as const,
    run: (workflowId: string, sessionId: string, runId: string) =>
      ["workflows", workflowId, "replay", sessionId, "runs", runId] as const,
    portMembers: (
      workflowId: string,
      sessionId: string,
      runId: string,
      nodeId: string,
      portId: string,
      kind: "members" | "skipped-members",
      offset: number,
      limit: number,
      order?: SortOrder,
    ) =>
      [
        "workflows",
        workflowId,
        "replay",
        sessionId,
        "runs",
        runId,
        "nodes",
        nodeId,
        portId,
        kind,
        order !== undefined ? { offset, limit, order } : { offset, limit },
      ] as const,
    stockTrace: (workflowId: string, sessionId: string, runId: string, query: string) =>
      ["workflows", workflowId, "replay", sessionId, "runs", runId, "trace", query] as const,
    memberTrace: (workflowId: string, sessionId: string, runId: string, key: string) =>
      ["workflows", workflowId, "replay", sessionId, "runs", runId, "member-trace", key] as const,
  },
  backtests: {
    all: ["backtests"] as const,
    tradingDays: (asOfDate: string) => ["backtests", "trading-days", asOfDate] as const,
    list: (params: ListBacktestsQuery = {}) => ["backtests", "list", params] as const,
    preview: (workflowIds: readonly string[]) => ["backtests", "preview", workflowIds] as const,
    detail: (reportId: string, benchmark?: string | null) =>
      ["backtests", "detail", reportId, benchmark ?? "default"] as const,
    attribution: (reportId: string, params: BacktestAttributionQuery) =>
      ["backtests", "detail", reportId, "attribution", params] as const,
    orders: (reportId: string, params: ListBacktestOrdersQuery = {}) =>
      ["backtests", "detail", reportId, "orders", params] as const,
    fills: (reportId: string, params: ListBacktestFillsQuery = {}) =>
      ["backtests", "detail", reportId, "fills", params] as const,
    dividends: (reportId: string, params: ListBacktestDividendsQuery = {}) =>
      ["backtests", "detail", reportId, "dividends", params] as const,
    positions: (reportId: string, params: ListBacktestPositionsQuery = {}) =>
      ["backtests", "detail", reportId, "positions", params] as const,
    decisions: (reportId: string, params: ListBacktestDecisionsQuery) =>
      ["backtests", "detail", reportId, "decisions", params] as const,
    runs: (reportId: string, params: ListBacktestRunsQuery = {}) =>
      ["backtests", "detail", reportId, "runs", params] as const,
    run: (reportId: string, runId: string) => ["backtests", "detail", reportId, "runs", runId] as const,
    portMembers: (
      reportId: string,
      runId: string,
      nodeId: string,
      portId: string,
      kind: "members" | "skipped-members",
      offset: number,
      limit: number,
      order?: SortOrder,
    ) =>
      [
        "backtests",
        "detail",
        reportId,
        "runs",
        runId,
        "nodes",
        nodeId,
        portId,
        kind,
        order !== undefined ? { offset, limit, order } : { offset, limit },
      ] as const,
    stockTrace: (reportId: string, runId: string, query: string) =>
      ["backtests", "detail", reportId, "runs", runId, "trace", query] as const,
    memberTrace: (reportId: string, runId: string, key: string) =>
      ["backtests", "detail", reportId, "runs", runId, "member-trace", key] as const,
    compare: (reportIds: readonly string[], benchmark?: string | null) =>
      ["backtests", "compare", reportIds, benchmark ?? "default"] as const,
  },
};

export async function loadAllWorkflows(signal: AbortSignal): Promise<Page<Workflow>> {
  const first = await api.workflows({ limit: 200 }, signal);
  const items = [...first.items];
  while (items.length < first.total) {
    const next = await api.workflows({ limit: 200, offset: items.length }, signal);
    if (!next.items.length) break;
    items.push(...next.items);
  }
  return { ...first, items };
}

export async function loadAllUnits(
  environment: TradingEnvironment | undefined,
  signal: AbortSignal,
): Promise<Page<Unit>> {
  const first = await api.units({ environment, limit: 200 }, signal);
  const items = [...first.items];
  while (items.length < first.total) {
    const next = await api.units({ environment, limit: 200, offset: items.length }, signal);
    if (!next.items.length) break;
    items.push(...next.items);
  }
  return { ...first, items };
}

export function statusQueryOptions() {
  return workbenchQueryOptions<ServiceStatus[]>({
    queryKey: queryKeys.status,
    queryFn: (signal) => api.status(signal),
    topics: STATUS_TOPICS,
  });
}

export async function loadAllWorkflowEntries(
  workflowId: string,
  signal: AbortSignal,
): Promise<Page<EntryOverview>> {
  const first = await api.entries(workflowId, { offset: 0, limit: 100 }, signal);
  const items = [...first.items];
  while (items.length < first.total) {
    const next = await api.entries(workflowId, { offset: items.length, limit: 100 }, signal);
    if (!next.items.length) break;
    items.push(...next.items);
  }
  return { ...first, items };
}

export function workflowEntriesQueryOptions(
  workflowId: string,
  revisionId: string,
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<Page<EntryOverview>>({
    queryKey: queryKeys.workflows.entries(workflowId, revisionId),
    queryFn: (signal) => loadAllWorkflowEntries(workflowId, signal),
    topics: ["workflows", "runs"],
    ...options,
  });
}

export function allWorkflowsQueryOptions(options?: { enabled?: boolean }) {
  return workbenchQueryOptions<Page<Workflow>>({
    queryKey: queryKeys.workflows.all,
    queryFn: (signal) => loadAllWorkflows(signal),
    topics: ["workflows"],
    ...options,
  });
}

export function workflowsPageQueryOptions(
  params: { offset?: number; limit?: number } = { limit: 200 },
  options?: { enabled?: boolean; topics?: readonly ChangeTopic[] },
) {
  return workbenchQueryOptions<Page<Workflow>>({
    queryKey: queryKeys.workflows.page(params),
    queryFn: (signal) => api.workflows(params, signal),
    topics: options?.topics ?? ["workflows"],
    enabled: options?.enabled,
  });
}

export function unitDetailQueryOptions(unitId: string, options?: { enabled?: boolean }) {
  return workbenchQueryOptions<Unit>({
    queryKey: queryKeys.units.detail(unitId),
    queryFn: (signal) => api.unit(unitId, signal),
    topics: ACCOUNT_TOPICS,
    ...options,
  });
}

export function unitsPageQueryOptions(
  params: { offset?: number; limit?: number; environment?: TradingEnvironment } = { limit: 200 },
  options?: { enabled?: boolean; topics?: readonly ChangeTopic[] },
) {
  return workbenchQueryOptions<Page<Unit>>({
    queryKey: queryKeys.units.page(params),
    queryFn: (signal) => api.units(params, signal),
    topics: options?.topics ?? ACCOUNT_TOPICS,
    enabled: options?.enabled,
  });
}

export function allUnitsQueryOptions(environment: TradingEnvironment | undefined) {
  return workbenchQueryOptions<Page<Unit>>({
    queryKey: queryKeys.units.all(environment),
    queryFn: (signal) => loadAllUnits(environment, signal),
    topics: ACCOUNT_TOPICS,
  });
}

export function watchlistsQueryOptions(options?: { enabled?: boolean }) {
  return workbenchQueryOptions<Watchlist[]>({
    queryKey: queryKeys.watchlists.list,
    queryFn: (signal) => api.watchlists(signal),
    topics: ["watchlists"],
    ...options,
  });
}

export function formulasListQueryOptions(limit = 500, options?: { enabled?: boolean }) {
  return workbenchQueryOptions<Page<Definition>>({
    queryKey: queryKeys.formulas.list(limit),
    queryFn: (signal) => api.formulas({ limit }, signal),
    topics: ["formulas"],
    ...options,
  });
}

export function strategiesQueryOptions(options?: { enabled?: boolean }) {
  return workbenchQueryOptions<StrategyGroup[]>({
    queryKey: queryKeys.strategies,
    queryFn: (signal) => api.strategies(signal),
    ...options,
  });
}

export function todayAdviceQueryOptions(options?: { enabled?: boolean }) {
  return workbenchQueryOptions<TodayPositionAdvice>({
    queryKey: queryKeys.advice.today,
    queryFn: (signal) => api.todayAdvice(signal),
    topics: ["status"],
    ...options,
  });
}

export function revisionQueryOptions(workflowId: string, revisionId: string) {
  return workbenchQueryOptions<Revision>({
    queryKey: queryKeys.workflows.revision(workflowId, revisionId),
    queryFn: (signal) => api.revision(workflowId, revisionId, signal),
    staleTime: Infinity,
  });
}

export function workflowDraftQueryOptions(
  workflowId: string,
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<WorkflowDraftState>({
    queryKey: queryKeys.workflows.draft(workflowId),
    queryFn: (signal) => api.workflowDraft(workflowId, signal),
    gcTime: 0,
    enabled: (options?.enabled ?? true) && Boolean(workflowId),
  });
}

export function workflowEventSamplesQueryOptions(
  workflowId: string,
  entryId: string,
  query: EventSamplesQuery | undefined,
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<EventSamplesResponse>({
    queryKey: queryKeys.workflows.eventSamples(workflowId, entryId, query),
    queryFn: (signal) => api.listEventSamples(workflowId, entryId, query, signal),
    enabled: (options?.enabled ?? true) && Boolean(workflowId) && Boolean(entryId) && query !== undefined,
  });
}

export function availableFieldsQueryOptions(
  workflowId: string,
  nodeId: string,
  fieldIndex: number | null,
  graphKey: string,
  graph: GraphInput | undefined,
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<AvailableField[] | null>({
    queryKey: queryKeys.workflows.availableFields(workflowId, nodeId, fieldIndex, graphKey),
    queryFn: async (signal) => {
      const res = await api.listAvailableFields(
        workflowId,
        { graph: graph!, node_id: nodeId, query: "", field_index: fieldIndex },
        signal,
      );
      return res && Array.isArray(res.fields) ? res.fields : null;
    },
    enabled: (options?.enabled ?? true) && Boolean(workflowId) && Boolean(nodeId) && Boolean(graph),
  });
}

export function planQueryOptions(
  planId: string,
  options?: { enabled?: boolean; topics?: readonly ChangeTopic[] },
) {
  return workbenchQueryOptions<Plan>({
    queryKey: queryKeys.plans.detail(planId),
    queryFn: (signal) => api.plan(planId, signal),
    topics: options?.topics ?? PLAN_TOPICS,
    enabled: options?.enabled,
  });
}

export function batchQueryOptions(batchId: string, options?: { enabled?: boolean }) {
  return workbenchQueryOptions({
    queryKey: queryKeys.batches.detail(batchId),
    queryFn: (signal) => api.batch(batchId, signal),
    enabled: options?.enabled,
  });
}

export function orderQueryOptions(
  orderId: string,
  options?: { enabled?: boolean; topics?: readonly ChangeTopic[] },
) {
  return workbenchQueryOptions<Order>({
    queryKey: queryKeys.orders.detail(orderId),
    queryFn: (signal) => api.order(orderId, signal),
    topics: options?.topics ?? ORDER_TOPICS,
    enabled: options?.enabled,
  });
}

export function pluginsOverviewQueryOptions(options?: { enabled?: boolean }) {
  return workbenchQueryOptions<PluginsOverview>({
    queryKey: queryKeys.plugins.overview,
    queryFn: (signal) => api.listPlugins(signal),
    topics: ["status"],
    ...options,
  });
}

export function pluginConfigQueryOptions(pluginId: string, options?: { enabled?: boolean }) {
  return workbenchQueryOptions<PluginConfigView>({
    queryKey: queryKeys.plugins.config(pluginId),
    queryFn: (signal) => api.getPluginConfig(pluginId, signal),
    topics: ["status"],
    ...options,
  });
}

export function snapshotBatchQueryOptions(snapshotIds: readonly string[], options?: { enabled?: boolean }) {
  return workbenchQueryOptions<FormulaSnapshot[]>({
    queryKey: queryKeys.runs.snapshots(snapshotIds),
    queryFn: async (signal) => {
      if (!snapshotIds.length) return [];
      const settled = await Promise.allSettled(snapshotIds.map((id) => api.snapshot(id, signal)));
      const loaded: FormulaSnapshot[] = [];
      for (const item of settled) {
        if (item.status === "fulfilled") loaded.push(item.value);
      }
      return loaded;
    },
    staleTime: Infinity,
    ...options,
  });
}

export function nodeSnapshotsQueryOptions(
  snapshotIds: readonly string[],
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<FormulaSnapshot[]>({
    queryKey: queryKeys.runs.nodeSnapshots(snapshotIds),
    queryFn: (signal) => Promise.all(snapshotIds.map((id) => api.snapshot(id, signal))),
    staleTime: Infinity,
    enabled: (options?.enabled ?? true) && snapshotIds.length > 0,
  });
}

export function backtestTradingDaysQueryOptions(
  asOfDate: string,
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<string[]>({
    queryKey: queryKeys.backtests.tradingDays(asOfDate),
    queryFn: (signal) => api.recentBacktestTradingDays(signal),
    staleTime: Infinity,
    enabled: options?.enabled,
  });
}

export function backtestPreviewQueryOptions(
  workflowIds: readonly string[],
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<BacktestConfigPreview>({
    queryKey: queryKeys.backtests.preview(workflowIds),
    queryFn: (signal) =>
      api.previewBacktestConfig(
        { workflows: workflowIds.map((workflow_id) => ({ workflow_id })) },
        signal,
      ),
    topics: ["workflows", "account", "formulas"],
    enabled: (options?.enabled ?? true) && workflowIds.length > 0,
  });
}

export function backtestsListQueryOptions(
  params: ListBacktestsQuery = { limit: 100 },
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<Page<BacktestReportSummary>>({
    queryKey: queryKeys.backtests.list(params),
    queryFn: (signal) => api.listBacktests(params, signal),
    topics: BACKTEST_TOPICS,
    enabled: options?.enabled,
  });
}

export function backtestReportQueryOptions(
  reportId: string,
  benchmark?: string | null,
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<BacktestReportDetail>({
    queryKey: queryKeys.backtests.detail(reportId, benchmark),
    queryFn: (signal) => api.getBacktestReport(reportId, benchmark, signal),
    topics: BACKTEST_TOPICS,
    enabled: (options?.enabled ?? true) && Boolean(reportId),
  });
}

export function backtestAttributionQueryOptions(reportId: string, params: BacktestAttributionQuery) {
  return workbenchQueryOptions<BacktestAttribution>({
    queryKey: queryKeys.backtests.attribution(reportId, params),
    queryFn: (signal) => api.getBacktestAttribution(reportId, params, signal),
    topics: BACKTEST_TOPICS,
  });
}

export function backtestOrdersQueryOptions(
  reportId: string,
  params: ListBacktestOrdersQuery = { limit: 50 },
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<Page<BacktestOrderRecord>>({
    queryKey: queryKeys.backtests.orders(reportId, params),
    queryFn: (signal) => api.listBacktestOrders(reportId, params, signal),
    topics: BACKTEST_TOPICS,
    enabled: (options?.enabled ?? true) && Boolean(reportId),
  });
}

export function backtestFillsQueryOptions(
  reportId: string,
  params: ListBacktestFillsQuery = { limit: 50 },
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<Page<BacktestFillRecord>>({
    queryKey: queryKeys.backtests.fills(reportId, params),
    queryFn: (signal) => api.listBacktestFills(reportId, params, signal),
    topics: BACKTEST_TOPICS,
    enabled: (options?.enabled ?? true) && Boolean(reportId),
  });
}

export function backtestDividendsQueryOptions(
  reportId: string,
  params: ListBacktestDividendsQuery = { limit: 50 },
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<Page<BacktestDividendRecord>>({
    queryKey: queryKeys.backtests.dividends(reportId, params),
    queryFn: (signal) => api.listBacktestDividends(reportId, params, signal),
    topics: BACKTEST_TOPICS,
    enabled: (options?.enabled ?? true) && Boolean(reportId),
  });
}

export function backtestPositionsQueryOptions(
  reportId: string,
  params: ListBacktestPositionsQuery = { limit: 50 },
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<Page<BacktestDailyPosition>>({
    queryKey: queryKeys.backtests.positions(reportId, params),
    queryFn: (signal) => api.listBacktestPositions(reportId, params, signal),
    topics: BACKTEST_TOPICS,
    enabled: (options?.enabled ?? true) && Boolean(reportId),
  });
}

export function backtestDecisionsQueryOptions(reportId: string, params: ListBacktestDecisionsQuery) {
  return workbenchQueryOptions<Page<BacktestDecision>>({
    queryKey: queryKeys.backtests.decisions(reportId, params),
    queryFn: (signal) => api.listBacktestDecisions(reportId, params, signal),
    topics: BACKTEST_TOPICS,
  });
}

export function backtestRunsQueryOptions(
  reportId: string,
  params: ListBacktestRunsQuery = { limit: 50 },
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<Page<BacktestRoundSummary>>({
    queryKey: queryKeys.backtests.runs(reportId, params),
    queryFn: (signal) => api.listBacktestRuns(reportId, params, signal),
    topics: BACKTEST_TOPICS,
    enabled: (options?.enabled ?? true) && Boolean(reportId),
  });
}

export function backtestRunDetailQueryOptions(
  reportId: string,
  runId: string,
  options?: { enabled?: boolean },
) {
  return workbenchQueryOptions<BacktestRunDetail>({
    queryKey: queryKeys.backtests.run(reportId, runId),
    queryFn: (signal) => api.getBacktestRun(reportId, runId, signal),
    staleTime: Infinity,
    enabled: (options?.enabled ?? true) && Boolean(reportId) && Boolean(runId),
  });
}
