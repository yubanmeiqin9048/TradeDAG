import { openapiCall, type OperationQuery } from "./client";
import type { components } from "./schema";

type S = components["schemas"];

export type ServiceStatus = S["ServiceStatus"];
export type Security = S["Security-Output"];
export type WorkbenchOverview = S["WorkbenchOverview"];
export type OverviewRange = NonNullable<OperationQuery<"workbench_overview">["range"]>;
export type OverviewAttributionDimension = NonNullable<OperationQuery<"overview_attributions">["dimension"]>;
export type PositionSortKey = NonNullable<OperationQuery<"overview_positions">["sort"]>;
export type BuyStatusFilter = NonNullable<OperationQuery<"overview_buys">["status"]>;
export type BuySortKey = NonNullable<OperationQuery<"overview_buys">["sort"]>;
export type ClosedSortKey = NonNullable<OperationQuery<"overview_closed_trades">["sort"]>;
export type AttributionSortKey = NonNullable<OperationQuery<"overview_attributions">["sort"]>;
export type BacktestReportSortKey = NonNullable<OperationQuery<"list_backtests">["sort"]>;
export type FillSortKey = NonNullable<OperationQuery<"list_fills">["sort"]>;
export type UnitPositionSortKey = NonNullable<OperationQuery<"list_positions">["sort"]>;
export type LotSortKey = NonNullable<OperationQuery<"list_lots">["sort"]>;
export type ReservationSortKey = NonNullable<OperationQuery<"list_reservations">["sort"]>;
export type EventSamplesQuery = OperationQuery<"list_event_samples">;
export type OverviewCounts = S["OverviewCounts"];
export type OverviewPerformanceSummary = S["OverviewPerformanceSummary"];
export type OverviewDailyPnl = S["OverviewDailyPnl"];
export type OverviewBucketStat = S["OverviewBucketStat"];
export type OverviewMonthlyPnl = S["OverviewMonthlyPnl"];
export type OverviewDistributions = S["OverviewDistributions"];
export type OverviewSkipReasonStat = S["OverviewSkipReasonStat"];
export type OverviewConfirmationStat = S["OverviewConfirmationStat"];
export type OverviewExecutionFunnel = S["OverviewExecutionFunnel"];
export type OverviewFilterOption = S["OverviewFilterOption"];
export type OverviewFilterOptions = S["OverviewFilterOptions"];
export type OverviewDetailTotals = S["OverviewDetailTotals"];
export type OverviewOpenPosition = S["OverviewOpenPosition"];
export type OverviewClosedTrade = S["OverviewClosedTrade"];
export type OverviewBuyPerformance = S["OverviewBuyPerformance"];
export type OverviewAttributionRow = S["OverviewAttributionRow"];
export type PendingCounts = S["PendingCounts"];
export type PendingOverview = S["PendingOverview"];
export type Plan = S["Plan"];
export type PlanStatus = Plan["status"];
export type PricingSourceKind = Plan["pricing_source_kind"];
export type Order = S["Order"];
export type OrderActions = S["OrderActions"];
export type OrderReconciliation = Order["reconciliation"];
export type OrderSummary = S["OrderSummary"];
export type FillRecord = S["FillRecord"];
export type SimulatedMatch = S["SimulatedMatch"];
export type SimulatedMatchLevel = S["SimulatedMatchLevel"];
export type Run = S["Run"];
export type Unit = S["Unit"];
export type TradingEnvironment = S["TradingEnvironment"];
export type Workflow = S["Workflow"];
export type Batch = S["Batch"];
export type PlanningSkip = S["PlanningSkip"];
export type Pricing = S["Pricing-Output"];
export type PricingInput = S["Pricing-Input"];
export type PluginsOverview = S["PluginsOverview"];
export type PluginView = S["PluginView"];
export type PluginCapabilityView = S["PluginCapabilityView"];
export type PluginInstallPreview = S["PluginInstallPreview"];
export type LocalPluginInstallRequest = S["LocalPluginInstallRequest"];
export type PluginInstallRequest = S["PluginInstallRequest"];
export type PluginOperationResult = S["PluginOperationResult"];
export type PluginUninstallResult = S["PluginUninstallResult"];
export type PendingPluginUpgradeView = S["PendingPluginUpgradeView"];
export type PluginUpgradeNoticeView = S["PluginUpgradeNoticeView"];
export type RestartRequestResult = S["RestartRequestResult"];
export type CapabilitySummaryView = S["CapabilitySummaryView"];
export type TerminalCheckView = S["TerminalCheckView"];
export type TerminalSessionStatus = S["TerminalSessionStatus"];
export type PluginConfigView = S["PluginConfigView"];
export type PluginConfigFieldView = S["PluginConfigFieldView"];
export type PluginConfigUpdate = S["PluginConfigUpdate"];
export type SingleCapabilitySelection = S["SingleCapabilitySelection"];
export type MultipleCapabilitySelection = S["MultipleCapabilitySelection"];
export type CapabilitySelectionBody = SingleCapabilitySelection | MultipleCapabilitySelection;
export type PluginConfigValue = PluginConfigUpdate["values"][string];
export type AccountReconciliation = S["AccountReconciliation"];
export type AccountResources = S["AccountResources"];
export type AccountResourceIssueScope = AccountResources["issues"][number]["scope"];
export type AccountSnapshot = S["AccountSnapshot"];
export type CashSync = S["CashSync"];
export type Unassigned = S["Unassigned"];
export type FeeRule = S["FeeRule-Output"];
export type Backup = S["Backup"];
export type BackupEntry = S["BackupEntry"];
export type Restored = S["Restored"];
export type MarketHistoryCacheStatus = S["MarketHistoryCacheStatus"];
export type RetentionSettings = S["RetentionSettings"];
export type RunStockTrace = S["RunStockTrace"];
export type StockTraceMatch = S["StockTraceMatch"];
export type UnitTradeTrace = S["UnitTradeTrace"];
export type TraceNodeSummary = S["TraceNodeSummary"];
export type TracePlanningSkip = S["TracePlanningSkip"];
export type TraceDetailState = S["TraceDetailState"];
export type UnitConfig = S["UnitConfig-Output"];
export type UnitConfigInput = S["UnitConfig-Input"];
export type SetDailyPositionLimit = S["SetDailyPositionLimit"];
export type TodayPositionAdvice = S["TodayPositionAdvice"];
export type PositionLimitDuration = S["PositionLimitDuration"];
export type PositionLimitOperation = S["PositionLimitOperation"];
export type PositionLimitOutcome = S["PositionLimitOutcome"];
export type PositionLimitActionRecord = S["PositionLimitActionRecord"];
export type TradeAction = S["TradeAction"];
export type TradeUnitScope = S["TradeUnitScope"];
export type TradeSizing = S["TradeSizing-Output"];
export type TradeSizingInput = S["TradeSizing-Input"];
export type ShortagePolicy = S["ShortagePolicy"];
export type Position = S["Position"];
export type Lot = S["Lot"];
export type Reservation = S["Reservation"];
export type ReservationStatus = Reservation["status"];
export type AllocationInput = S["Allocation-Input"];
export type AllocationView = S["AllocationView"];
export type BookedFill = S["BookedFill"];
export type NodeType = S["NodeType"];
export type NodeCategory = NodeType["category"];
export type NodeTemplatesCatalog = S["NodeTemplatesCatalog"];
export type WorkflowDraft = Omit<S["WorkflowDraft"], "graph"> & { graph: GraphInput };
export type WorkflowDraftState = Omit<S["WorkflowDraftState"], "draft"> & { draft?: WorkflowDraft | null };
export type SavedRevision = Omit<S["SavedRevision"], "graph"> & { graph: Revision["graph"] };
export type DryRunSourceKind = S["DryRunSourceKind"];
export type DryRunStatus = S["DryRunStatus"];
export type DryRunEventSample = S["DryRunEventSample"];
export type DryRunEventInput = S["DryRunEventInput"];
export type EventSamplesResponse = S["EventSamplesResponse"];
export type DryRunPortMembers = S["DryRunPortMembers"];
export type DryRunPreviewSkip = S["DryRunPreviewSkip"];
export type DryRunPreviewCancel = S["DryRunPreviewCancel"];
export type DryRunEntryReport = S["DryRunEntryReport"];
export type DryRunResponse = S["DryRunResponse"];
export type DryRunResetResult = S["DryRunResetResult"];
export type BacktestMatchingMode = S["BacktestMatchingMode"];
export type BacktestFineFallback = S["BacktestFineFallback"];
export type BacktestSlippageMode = S["BacktestSlippageMode"];
export type HistoricalApproximations = S["HistoricalApproximations"];
export type BacktestMatchingConfig = S["BacktestMatchingConfig-Output"];
export type BacktestMatchingConfigInput = S["BacktestMatchingConfig-Input"];
export type BacktestUnitOverride = S["BacktestUnitOverride"];
export type BacktestUnitConfig = S["BacktestUnitConfig"];
export type BacktestUnitSummary = S["BacktestUnitSummary"];
export type BacktestAssumptionsSummary = S["BacktestAssumptionsSummary"];
export type BacktestDailySnapshot = S["BacktestDailySnapshot"];
export type BacktestDividendRecord = S["BacktestDividendRecord"];
export type BacktestHoldingSummary = S["BacktestHoldingSummary"];
export type CoalescedTriggerNotice = S["CoalescedTriggerNotice"];
export type FineDegradationRecord = S["FineDegradationRecord"];
export type UnsettledHoldingWarning = S["UnsettledHoldingWarning"];
export type ReplayCancelRecord = S["ReplayCancelRecord"];
export type ReplayRoundSummary = S["ReplayRoundSummary"];
export type ReplayDayTimeline = S["ReplayDayTimeline"];
export type ReplayTriggerKind = S["ReplayTriggerKind"];
export type ApproximationKey = S["ApproximationKey"];
export type CanvasReplayCancelRequest = Partial<S["CanvasReplayCancelRequest"]>;
export type CanvasReplayCancelResult = S["CanvasReplayCancelResult"];
export type CanvasReplayDeleteResult = S["CanvasReplayDeleteResult"];
export type CanvasReplaySessionSummary = S["CanvasReplaySessionSummary"];
export type BacktestTaskStatus = S["BacktestTaskStatus"];
export type BacktestReportOrigin = S["BacktestReportOrigin"];
export type BacktestTraceDetailState = S["BacktestTraceDetailState"];
export type BacktestWorkflowSelection = S["BacktestWorkflowSelection"];
export type BacktestManualEntryPreview = S["BacktestManualEntryPreview"];
export type BacktestWorkflowPreview = S["BacktestWorkflowPreview"];
export type BacktestConfigPreview = S["BacktestConfigPreview"];
export type BacktestPreviewRequest = Partial<S["BacktestPreviewRequest"]>;
export type CreateBacktestRequest = Pick<S["CreateBacktestRequest"], "start_date" | "end_date"> &
  Partial<Omit<S["CreateBacktestRequest"], "start_date" | "end_date">>;
export type UpdateBacktestReportRequest = S["UpdateBacktestReportRequest"];
export type SaveCanvasReplayReportRequest = Partial<S["SaveCanvasReplayReportRequest"]>;
export type CompareBacktestsRequest = S["CompareBacktestsRequest"];
export type BatchDeleteBacktestsRequest = S["BatchDeleteBacktestsRequest"];
export type LockedBacktestWorkflowMeta = S["LockedBacktestWorkflowMeta"];
export type LockedBacktestConfig = S["LockedBacktestConfig"];
export type BacktestTaskProgress = S["BacktestTaskProgress"];
export type BacktestEquityPoint = S["BacktestEquityPoint"];
export type BacktestMetrics = S["BacktestMetrics"];
export type BacktestScopePerformance = S["BacktestScopePerformance"];
export type BacktestDailyPosition = S["BacktestDailyPosition"];
export type BacktestOrderRecord = S["BacktestOrderRecord"];
export type BacktestAttribution = S["BacktestAttribution"];
export type BacktestAttributionQuery = OperationQuery<"get_backtest_attribution">;
export type BacktestFillRecord = S["BacktestFillRecord"];
export type BacktestLedgerTotals = S["BacktestLedgerTotals"];
export type BacktestReportSummary = S["BacktestReportSummary"];
export type BacktestReportDetail = S["BacktestReportDetail"];
export type BacktestDecision = S["BacktestDecision"];
export type BacktestRoundSummary = S["BacktestRoundSummary"];
export type BacktestDeleteResult = S["BacktestDeleteResult"];
export type BacktestBatchDeleteResult = S["BacktestBatchDeleteResult"];
export type ComparedBacktestReport = S["ComparedBacktestReport"];
export type BacktestConfigDiffRow = S["BacktestConfigDiffRow"];
export type BacktestAlignedComparisonPoint = S["BacktestAlignedComparisonPoint"];
export type BacktestMetricComparisonRow = S["BacktestMetricComparisonRow"];
export type BacktestComparisonResponse = S["BacktestComparisonResponse"];
export type ListBacktestsQuery = OperationQuery<"list_backtests">;
export type ListBacktestOrdersQuery = OperationQuery<"list_backtest_orders">;
export type ListBacktestFillsQuery = OperationQuery<"list_backtest_fills">;
export type ListBacktestCancelsQuery = OperationQuery<"list_backtest_cancels">;
export type ListBacktestDividendsQuery = OperationQuery<"list_backtest_dividends">;
export type ListBacktestPositionsQuery = OperationQuery<"list_backtest_positions">;
export type ListBacktestDecisionsQuery = OperationQuery<"list_backtest_decisions">;
export type ListBacktestRunsQuery = OperationQuery<"list_backtest_runs">;
type RelaxedGraph<G extends { annotations: unknown }> = Omit<G, "annotations"> & {
  annotations?: G["annotations"];
};

function ensureApiGraph(graph: GraphInput): S["Graph-Input"] {
  return { annotations: [], ...graph };
}

export type CanvasReplayRequest = Omit<S["CanvasReplayRequest"], "graph"> & {
  graph?: GraphInput | null;
};
export type CanvasReplayRunDetail = Omit<S["CanvasReplayRunDetail"], "graph"> & {
  graph: RelaxedGraph<S["CanvasReplayRunDetail"]["graph"]>;
};
export type BacktestRunDetail = Omit<S["BacktestRunDetail"], "graph"> & {
  graph: RelaxedGraph<S["BacktestRunDetail"]["graph"]>;
};
export type DryRunRequest = Omit<S["DryRunRequest"], "graph"> & { graph: GraphInput };
export type SaveDraft = Omit<S["SaveDraft"], "graph"> & { graph: GraphInput };
export type Definition = S["Definition"];
export type DefinitionInput = S["Definition"];
export type FormulaInputRequirement = S["FormulaInputRequirement"];
export type FormulaValidation = S["FormulaValidation"];
export type InspectExpressionRequest = S["InspectExpressionRequest"];
export type Reference = S["Reference"];
export type KlineInput = S["KlineInput"];
export type InputPeriod = KlineInput["period"];
export type InputAdjustment = KlineInput["adjustment"];
export type ValueUnit = S["ValueUnit"];
export type FieldNamespace = S["FieldNamespace"];
export type ValueSpec = S["ValueSpec-Input"];
export type ValueSpecOutput = S["ValueSpec-Output"];
export type ConstantValue = S["ConstantValue"];
export type FieldRefValue = S["FieldRefValue-Input"];
export type ExpressionValue = S["ExpressionValue-Input"];
export type FormulaOutputValue = S["FormulaOutputValue-Input"];
export type ComparisonOperator = S["Comparison-Input"]["operator"];
export type OrderScope = S["OrderScope"];
export type CancelActionOutcome = S["CancelActionOutcome"];
export type OrderEventKind = S["OrderEventKind"];
export type ComputedValue = S["ComputedValue"];
export type AvailableField = S["AvailableField"];
export type AvailableFieldsRequest = Omit<S["AvailableFieldsRequest"], "graph"> & { graph: GraphInput };
export type AvailableFieldsResponse = S["AvailableFieldsResponse"];
export type StaticFieldItem = S["StaticFieldItem"];
export type FieldCatalog = S["FieldCatalogResponse"];
export type FormulaFunctionItem = S["FormulaFunctionItem"];
export type FormulaFieldItem = S["FormulaFieldItem"];
export type FormulaKeywordItem = S["FormulaKeywordItem"];
export type ReferenceIndexItem = S["ReferenceIndexItem"];
export type GraphInspection = S["GraphInspection"];
export type WatchlistLifetime = S["WatchlistLifetime"];
export type WatchlistWriteOperation = S["WatchlistWriteOperation"];
export type WatchlistSnapshotField = S["WatchlistSnapshotField-Output"];
export type WatchlistMember = S["WatchlistMember-Output"];
export type WatchlistSkippedMember = S["WatchlistSkippedMember"];
export type Watchlist = S["Watchlist"];
export type WatchlistDetail = S["WatchlistDetail"];
export type WatchlistDiff = S["WatchlistDiff"];
export type WatchlistMutationResult = S["WatchlistMutationResult"];
export type BatchTrialRequest = S["BatchTrialRequest"];
export type BatchTrialItem = S["BatchTrialItem"];
export type BatchTrialStatus = BatchTrialItem["status"];
export type BatchTrialResponse = S["BatchTrialResponse"];
export type Strategy = S["Strategy"];
export type StrategyGroup = S["StrategyGroup"];
export type Entry = S["Entry"];
export type EntryEvent = S["EntryEvent"];
export type EntryEventStatus = S["EntryEventStatus"];
export type EntryImpact = S["EntryImpact"];
export type EntryOverview = S["EntryOverview"];
export type ScheduleSkip = S["ScheduleSkip"];
export type WatchlistEventSchedule = S["WatchlistEventSchedule"];
export type OrderEventSchedule = S["OrderEventSchedule"];
export type Revision = Omit<S["Revision"], "graph"> & {
  graph: RelaxedGraph<S["Revision"]["graph"]>;
};
export type GraphNode = S["Node-Output"];
export type GraphInput = RelaxedGraph<S["Graph-Input"]>;
export type SaveGraph = Omit<S["SaveGraph"], "graph"> & { graph: GraphInput };
export type NodeResult = S["NodeResult"];
export type PortResult = S["PortResult"];
export type ResultStatus = S["ResultStatus"];
export type Subject = S["Subject-Output"];
export type Member = S["Member"];
export type MemberTrace = S["MemberTrace"];
export type MemberTraceHop = S["MemberTraceHop"];
export type RouteStopReason = NonNullable<Member["stop_reason"]>;
export type FormulaSnapshot = S["FormulaSnapshot"];
export type Evidence = S["TerminalOrderEvidence-Output"];
export type EvidenceInput = S["TerminalOrderEvidence-Input"];

export interface Page<T> {
  items: T[];
  total: number;
  refreshed_at: string;
}

type Paging = { offset?: number; limit?: number };

export const api = {
  connectTerminal: () => openapiCall("POST", "/api/workbench/terminal/connect"),
  listPlugins: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/plugins", { signal }),
  previewPluginInstall: (body: PluginInstallRequest) =>
    openapiCall("POST", "/api/workbench/plugins/install/preview", { body }),
  installPlugin: (body: PluginInstallRequest) =>
    openapiCall("POST", "/api/workbench/plugins/install", { body }),
  previewPluginUpgrade: (pluginId: string, body: PluginInstallRequest) =>
    openapiCall("POST", "/api/workbench/plugins/{plugin_id}/upgrade/preview", { path: { plugin_id: pluginId }, body }),
  upgradePlugin: (pluginId: string, body: PluginInstallRequest) =>
    openapiCall("POST", "/api/workbench/plugins/{plugin_id}/upgrade", { path: { plugin_id: pluginId }, body }),
  rollbackPlugin: (pluginId: string) =>
    openapiCall("POST", "/api/workbench/plugins/{plugin_id}/rollback", { path: { plugin_id: pluginId } }),
  uninstallPlugin: (pluginId: string, deleteConfig = false) =>
    openapiCall("DELETE", "/api/workbench/plugins/{plugin_id}", {
      path: { plugin_id: pluginId },
      query: { delete_config: deleteConfig },
    }),
  checkPluginUpdates: () => openapiCall("POST", "/api/workbench/plugins/updates/check"),
  clearPluginUpgradeNotices: () => openapiCall("DELETE", "/api/workbench/plugins/notices"),
  setPluginDeveloperMode: (enabled: boolean) =>
    openapiCall("PUT", "/api/workbench/plugins/developer-mode", { body: { enabled } }),
  previewDeveloperPluginSource: (directory: string) =>
    openapiCall("POST", "/api/workbench/plugins/developer/preview", { body: { directory } }),
  loadDeveloperPluginSource: (directory: string) =>
    openapiCall("POST", "/api/workbench/plugins/developer/load", { body: { directory } }),
  reloadPlugin: (pluginId: string) =>
    openapiCall("POST", "/api/workbench/plugins/{plugin_id}/reload", { path: { plugin_id: pluginId } }),
  restartWorkbenchForPlugins: () => openapiCall("POST", "/api/workbench/plugins/restart"),
  getPluginConfig: (pluginId: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/plugins/{plugin_id}/config", { path: { plugin_id: pluginId }, signal }),
  savePluginConfig: (pluginId: string, values: PluginConfigUpdate["values"]) =>
    openapiCall("PUT", "/api/workbench/plugins/{plugin_id}/config", { path: { plugin_id: pluginId }, body: { values } }),
  clearPluginSecret: (pluginId: string, fieldKey: string) =>
    openapiCall("DELETE", "/api/workbench/plugins/{plugin_id}/secrets/{field_key}", {
      path: { plugin_id: pluginId, field_key: fieldKey },
    }),
  selectCapabilityPlugins: (capabilityId: string, body: CapabilitySelectionBody) =>
    openapiCall("PUT", "/api/workbench/plugins/capabilities/{capability_id}", {
      path: { capability_id: capabilityId },
      body,
    }),
  status: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/status", { signal }),
  overview: (q?: OperationQuery<"workbench_overview">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/overview", { query: q, signal }),
  overviewPositions: (q: OperationQuery<"overview_positions">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/overview/positions", { query: q, signal }),
  overviewBuys: (q: OperationQuery<"overview_buys">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/overview/buys", { query: q, signal }),
  overviewClosedTrades: (q: OperationQuery<"overview_closed_trades">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/overview/closed-trades", { query: q, signal }),
  overviewAttributions: (q: OperationQuery<"overview_attributions">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/overview/attributions", { query: q, signal }),
  pending: (q?: OperationQuery<"pending_overview">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/pending", { query: q, signal }),
  plans: (q: OperationQuery<"list_plans">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/plans", { query: q, signal }),
  orders: (q: OperationQuery<"list_orders">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/orders", { query: q, signal }),
  orderSummary: (q?: OperationQuery<"order_summary">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/orders/summary", { query: q, signal }),
  fillsList: (q: OperationQuery<"list_fills">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/fills", { query: q, signal }),
  runs: (q: OperationQuery<"list_all_runs">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/runs", { query: q, signal }),
  workflows: (q: Paging, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/workflows", { query: q, signal }),
  units: (q: OperationQuery<"list_units">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/units", { query: q, signal }),
  unit: (unitId: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/units/{unit_id}", { path: { unit_id: unitId }, signal }),
  batches: (q: OperationQuery<"list_batches">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/batches", { query: q, signal }),
  batch: (id: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/batches/{batch_id}", { path: { batch_id: id }, signal }),
  batchSkips: (id: string, q: Paging, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/batches/{batch_id}/skips", { path: { batch_id: id }, query: q, signal }),
  planResources: (id: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/plans/{plan_id}/resources", { path: { plan_id: id }, signal }),

  confirmPlan: (planId: string) =>
    openapiCall("POST", "/api/workbench/plans/{plan_id}/confirm", { path: { plan_id: planId } }),
  cancelPlan: (planId: string) =>
    openapiCall("POST", "/api/workbench/plans/{plan_id}/cancel", { path: { plan_id: planId } }),
  queryOrder: (key: string, orderId: string) =>
    openapiCall("POST", "/api/workbench/orders/{order_id}/query", { path: { order_id: orderId }, key }),
  cancelOrder: (key: string, orderId: string) =>
    openapiCall("POST", "/api/workbench/orders/{order_id}/cancel", { path: { order_id: orderId }, key }),
  order: (id: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/orders/{order_id}", { path: { order_id: id }, signal }),
  plan: (id: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/plans/{plan_id}", { path: { plan_id: id }, signal }),
  fills: (id: string, q: OperationQuery<"order_fills">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/orders/{order_id}/fills", { path: { order_id: id }, query: q, signal }),
  orderMatches: (id: string, q: OperationQuery<"order_matches">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/orders/{order_id}/matches", { path: { order_id: id }, query: q, signal }),
  evidence: (id: string, q: OperationQuery<"order_evidence">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/orders/{order_id}/evidence", { path: { order_id: id }, query: q, signal }),
  addEvidence: (key: string, id: string, body: EvidenceInput) =>
    openapiCall("POST", "/api/workbench/orders/{order_id}/evidence", { path: { order_id: id }, key, body }),

  account: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/account", { signal }),
  accountReconciliation: (signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/account/reconciliation", { signal }),
  accountResources: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/account/resources", { signal }),
  refreshAccount: () => openapiCall("POST", "/api/workbench/account/refresh"),
  unassigned: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/account/unassigned", { signal }),
  externalTrades: (q: OperationQuery<"external_trades">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/account/external-trades", { query: q, signal }),
  feeRule: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/account/fee-rule", { signal }),
  saveFeeRule: (rule: S["FeeRule-Input"]) => openapiCall("PUT", "/api/workbench/account/fee-rule", { body: rule }),

  formulas: (q: Paging, signal?: AbortSignal) => openapiCall("GET", "/api/workbench/formulas", { query: q, signal }),
  saveFormula: (def: DefinitionInput) =>
    openapiCall("PUT", "/api/workbench/formulas/{formula_id}", { path: { formula_id: def.formula_id }, body: def }),
  formulaImpact: (id: string) =>
    openapiCall("GET", "/api/workbench/formulas/{formula_id}/impact", { path: { formula_id: id } }),
  validateFormula: (def: DefinitionInput, signal?: AbortSignal) =>
    openapiCall("POST", "/api/workbench/formulas/validate", { body: def, signal }),
  inspectExpression: (body: InspectExpressionRequest, signal?: AbortSignal) =>
    openapiCall("POST", "/api/workbench/formulas/inspect-expression", { body, signal }),
  trialFormulaBatch: (body: BatchTrialRequest) =>
    openapiCall("POST", "/api/workbench/formulas/trial-batch", { body }),
  archiveFormula: (id: string) =>
    openapiCall("POST", "/api/workbench/formulas/{formula_id}/archive", { path: { formula_id: id } }),
  references: (id: string, q: OperationQuery<"formula_references">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/formulas/{formula_id}/references", { path: { formula_id: id }, query: q, signal }),

  fieldCatalog: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/field-catalog", { signal }),
  strategies: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/strategies", { signal }),
  todayAdvice: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/advice/today", { signal }),
  createWorkflow: (name: string) => openapiCall("POST", "/api/workbench/workflows", { body: { name } }),
  renameWorkflow: (id: string, name: string) =>
    openapiCall("PATCH", "/api/workbench/workflows/{workflow_id}", { path: { workflow_id: id }, body: { name } }),
  copyWorkflow: (id: string, name: string) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/copy", { path: { workflow_id: id }, body: { name } }),
  workflowAction: (id: string, action: "archive" | "restore" | "pause" | "resume") => {
    if (action === "archive") {
      return openapiCall("POST", "/api/workbench/workflows/{workflow_id}/archive", { path: { workflow_id: id } });
    }
    if (action === "restore") {
      return openapiCall("POST", "/api/workbench/workflows/{workflow_id}/restore", { path: { workflow_id: id } });
    }
    if (action === "pause") {
      return openapiCall("POST", "/api/workbench/workflows/{workflow_id}/pause", { path: { workflow_id: id } });
    }
    return openapiCall("POST", "/api/workbench/workflows/{workflow_id}/resume", { path: { workflow_id: id } });
  },
  authorizeWorkflow: (id: string, environment: TradingEnvironment, authorized: boolean) =>
    openapiCall("PUT", "/api/workbench/workflows/{workflow_id}/authorization", {
      path: { workflow_id: id },
      body: { environment, authorized },
    }),
  revision: (wid: string, rid: string, signal?: AbortSignal): Promise<Revision> =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/revisions/{revision_id}", {
      path: { workflow_id: wid, revision_id: rid },
      signal,
    }),
  workflowDraft: (id: string, signal?: AbortSignal): Promise<WorkflowDraftState> =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/draft", { path: { workflow_id: id }, signal }),
  saveWorkflowDraft: (id: string, body: SaveDraft): Promise<WorkflowDraft> =>
    openapiCall("PUT", "/api/workbench/workflows/{workflow_id}/draft", {
      path: { workflow_id: id },
      body: { ...body, graph: ensureApiGraph(body.graph) },
    }),
  discardWorkflowDraft: (id: string, draftVersion?: number) =>
    openapiCall("DELETE", "/api/workbench/workflows/{workflow_id}/draft", {
      path: { workflow_id: id },
      query: draftVersion !== undefined ? { draft_version: draftVersion } : undefined,
    }),
  inspectGraph: (id: string, graph: GraphInput, signal?: AbortSignal) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/inspect", {
      path: { workflow_id: id },
      body: ensureApiGraph(graph),
      signal,
    }),
  dryRunWorkflow: (id: string, body: DryRunRequest) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/dry-run", {
      path: { workflow_id: id },
      body: { ...body, graph: ensureApiGraph(body.graph) },
    }),
  resetDryRunSession: (id: string, sessionId: string) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/dry-run/reset", {
      path: { workflow_id: id },
      body: { session_id: sessionId },
    }),
  startCanvasReplay: (workflowId: string, body: CanvasReplayRequest, signal?: AbortSignal) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/replay", {
      path: { workflow_id: workflowId },
      body: {
        ...body,
        graph: body.graph ? ensureApiGraph(body.graph) : body.graph,
      },
      signal,
    }),
  cancelCanvasReplay: (workflowId: string, body?: CanvasReplayCancelRequest | null) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/replay/cancel", {
      path: { workflow_id: workflowId },
      body: body ? { session_id: body.session_id ?? null } : null,
    }),
  getCanvasReplay: (workflowId: string, sessionId: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/replay/{session_id}", {
      path: { workflow_id: workflowId, session_id: sessionId },
      signal,
    }),
  deleteCanvasReplay: (workflowId: string, sessionId: string) =>
    openapiCall("DELETE", "/api/workbench/workflows/{workflow_id}/replay/{session_id}", {
      path: { workflow_id: workflowId, session_id: sessionId },
    }),
  saveCanvasReplayReport: (
    key: string,
    workflowId: string,
    sessionId: string,
    body?: SaveCanvasReplayReportRequest | null,
  ) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/replay/{session_id}/save-report", {
      path: { workflow_id: workflowId, session_id: sessionId },
      key,
      body: body ? { notes: "", benchmark: "SH000300", ...body } : null,
    }),
  recentBacktestTradingDays: (signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/trading-days", { signal }),
  previewBacktestConfig: (body: BacktestPreviewRequest, signal?: AbortSignal) =>
    openapiCall("POST", "/api/workbench/backtests/preview", {
      body: {
        workflows: body.workflows ?? [],
      },
      signal,
    }),
  compareBacktests: (body: CompareBacktestsRequest, signal?: AbortSignal) =>
    openapiCall("POST", "/api/workbench/backtests/compare", { body, signal }),
  createBacktest: (body: CreateBacktestRequest) =>
    openapiCall("POST", "/api/workbench/backtests", {
      body: {
        name: body.name ?? null,
        notes: body.notes ?? "",
        workflows: body.workflows ?? [],
        start_date: body.start_date,
        end_date: body.end_date,
        benchmark: body.benchmark ?? "SH000300",
        unit_overrides: body.unit_overrides ?? {},
        manual_schedules: body.manual_schedules ?? {},
        matching: body.matching ?? {
          matching_mode: "standard",
          fine_fallback: "downgrade",
          slippage_mode: "ticks",
          volume_participation_cap: "0.25",
        },
        approximations: body.approximations ?? {
          book_pricing: true,
          static_facts: false,
          non_pit_sources: false,
        },
        retain_all_node_traces: body.retain_all_node_traces ?? false,
      },
    }),
  listBacktests: (query?: ListBacktestsQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests", { query, signal }),
  getBacktestReport: (reportId: string, benchmark?: string | null, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}", {
      path: { report_id: reportId },
      query: benchmark ? { benchmark } : undefined,
      signal,
    }),
  updateBacktestReport: (reportId: string, body: UpdateBacktestReportRequest) =>
    openapiCall("PATCH", "/api/workbench/backtests/{report_id}", {
      path: { report_id: reportId },
      body,
    }),
  cancelBacktest: (reportId: string) =>
    openapiCall("POST", "/api/workbench/backtests/{report_id}/cancel", {
      path: { report_id: reportId },
    }),
  deleteBacktestReport: (reportId: string) =>
    openapiCall("DELETE", "/api/workbench/backtests/{report_id}", {
      path: { report_id: reportId },
    }),
  batchDeleteBacktestReports: (body: BatchDeleteBacktestsRequest) =>
    openapiCall("POST", "/api/workbench/backtests/batch-delete", {
      body,
    }),
  getBacktestAttribution: (reportId: string, query: BacktestAttributionQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/attribution", {
      path: { report_id: reportId },
      query,
      signal,
    }),
  listBacktestOrders: (reportId: string, query?: ListBacktestOrdersQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/orders", {
      path: { report_id: reportId },
      query,
      signal,
    }),
  listBacktestFills: (reportId: string, query?: ListBacktestFillsQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/fills", {
      path: { report_id: reportId },
      query,
      signal,
    }),
  listBacktestCancels: (reportId: string, query?: ListBacktestCancelsQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/cancels", {
      path: { report_id: reportId },
      query,
      signal,
    }),
  listBacktestDividends: (reportId: string, query?: ListBacktestDividendsQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/dividends", {
      path: { report_id: reportId },
      query,
      signal,
    }),
  listBacktestPositions: (reportId: string, query?: ListBacktestPositionsQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/positions", {
      path: { report_id: reportId },
      query,
      signal,
    }),
  listBacktestDecisions: (reportId: string, query: ListBacktestDecisionsQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/decisions", {
      path: { report_id: reportId },
      query,
      signal,
    }),
  listBacktestRuns: (reportId: string, query?: ListBacktestRunsQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/runs", {
      path: { report_id: reportId },
      query,
      signal,
    }),
  getBacktestRun: (reportId: string, runId: string, signal?: AbortSignal): Promise<BacktestRunDetail> =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/runs/{run_id}", {
      path: { report_id: reportId, run_id: runId },
      signal,
    }),
  backtestRunPortResult: (
    reportId: string,
    runId: string,
    nodeId: string,
    portId: string,
    signal?: AbortSignal,
  ) =>
    openapiCall(
      "GET",
      "/api/workbench/backtests/{report_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}",
      {
        path: { report_id: reportId, run_id: runId, node_id: nodeId, port_id: portId },
        signal,
      },
    ),
  backtestRunPortMembers: (
    reportId: string,
    runId: string,
    nodeId: string,
    portId: string,
    kind: "members" | "skipped-members",
    q: OperationQuery<"backtest_run_port_members">,
    signal?: AbortSignal,
  ) =>
    kind === "members"
      ? openapiCall(
          "GET",
          "/api/workbench/backtests/{report_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/members",
          {
            path: { report_id: reportId, run_id: runId, node_id: nodeId, port_id: portId },
            query: q,
            signal,
          },
        )
      : openapiCall(
          "GET",
          "/api/workbench/backtests/{report_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members",
          {
            path: { report_id: reportId, run_id: runId, node_id: nodeId, port_id: portId },
            query: q,
            signal,
          },
        ),
  traceBacktestRunStock: (reportId: string, runId: string, query: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backtests/{report_id}/runs/{run_id}/trace", {
      path: { report_id: reportId, run_id: runId },
      query: { query },
      signal,
    }),
  backtestRunMemberTrace: (reportId: string, runId: string, subject: Subject, signal?: AbortSignal) => {
    const query =
      "security" in subject
        ? { market: subject.security.market, code: subject.security.code, unit_id: subject.unit_id }
        : { market: subject.market, code: subject.code };
    return openapiCall("GET", "/api/workbench/backtests/{report_id}/runs/{run_id}/member-trace", {
      path: { report_id: reportId, run_id: runId },
      query,
      signal,
    });
  },
  getCanvasReplayRun: (
    workflowId: string,
    sessionId: string,
    runId: string,
    signal?: AbortSignal,
  ): Promise<CanvasReplayRunDetail> =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}", {
      path: { workflow_id: workflowId, session_id: sessionId, run_id: runId },
      signal,
    }),
  canvasReplayPortResult: (
    workflowId: string,
    sessionId: string,
    runId: string,
    nodeId: string,
    portId: string,
    signal?: AbortSignal,
  ) =>
    openapiCall(
      "GET",
      "/api/workbench/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}",
      {
        path: {
          workflow_id: workflowId,
          session_id: sessionId,
          run_id: runId,
          node_id: nodeId,
          port_id: portId,
        },
        signal,
      },
    ),
  canvasReplayPortMembers: (
    workflowId: string,
    sessionId: string,
    runId: string,
    nodeId: string,
    portId: string,
    kind: "members" | "skipped-members",
    q: OperationQuery<"canvas_replay_port_members">,
    signal?: AbortSignal,
  ) =>
    kind === "members"
      ? openapiCall(
          "GET",
          "/api/workbench/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/members",
          {
            path: {
              workflow_id: workflowId,
              session_id: sessionId,
              run_id: runId,
              node_id: nodeId,
              port_id: portId,
            },
            query: q,
            signal,
          },
        )
      : openapiCall(
          "GET",
          "/api/workbench/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members",
          {
            path: {
              workflow_id: workflowId,
              session_id: sessionId,
              run_id: runId,
              node_id: nodeId,
              port_id: portId,
            },
            query: q,
            signal,
          },
        ),
  traceCanvasReplayRunStock: (
    workflowId: string,
    sessionId: string,
    runId: string,
    query: string,
    signal?: AbortSignal,
  ) =>
    openapiCall(
      "GET",
      "/api/workbench/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/trace",
      {
        path: { workflow_id: workflowId, session_id: sessionId, run_id: runId },
        query: { query },
        signal,
      },
    ),
  canvasReplayMemberTrace: (
    workflowId: string,
    sessionId: string,
    runId: string,
    subject: Subject,
    signal?: AbortSignal,
  ) => {
    const query =
      "security" in subject
        ? { market: subject.security.market, code: subject.security.code, unit_id: subject.unit_id }
        : { market: subject.market, code: subject.code };
    return openapiCall(
      "GET",
      "/api/workbench/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/member-trace",
      {
        path: { workflow_id: workflowId, session_id: sessionId, run_id: runId },
        query,
        signal,
      },
    );
  },
  listEventSamples: (id: string, entryId: string, query?: EventSamplesQuery, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/entries/{entry_id}/event-samples", {
      path: { workflow_id: id, entry_id: entryId },
      query,
      signal,
    }),
  listAvailableFields: (id: string, body: AvailableFieldsRequest, signal?: AbortSignal) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/fields", {
      path: { workflow_id: id },
      body: { ...body, graph: ensureApiGraph(body.graph) },
      signal,
    }),
  saveRevision: (id: string, body: SaveGraph): Promise<SavedRevision> =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/revisions", {
      path: { workflow_id: id },
      body: { ...body, graph: ensureApiGraph(body.graph) },
    }),
  revisionImpact: (id: string, body: SaveGraph) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/revision-impact", {
      path: { workflow_id: id },
      body: { ...body, graph: ensureApiGraph(body.graph) },
    }),
  workflowRuns: (id: string, q: OperationQuery<"list_runs">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/runs", { path: { workflow_id: id }, query: q, signal }),
  entries: (id: string, q: Paging, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/entries", { path: { workflow_id: id }, query: q, signal }),
  entrySkips: (id: string, entry: string, q: OperationQuery<"list_entry_skips">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/entries/{entry_id}/skips", {
      path: { workflow_id: id, entry_id: entry },
      query: q,
      signal,
    }),
  entryEvents: (id: string, entry: string, q: OperationQuery<"list_entry_events">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/workflows/{workflow_id}/entries/{entry_id}/events", {
      path: { workflow_id: id, entry_id: entry },
      query: q,
      signal,
    }),
  entryAction: (id: string, entry: string, action: "pause" | "resume") =>
    action === "pause"
      ? openapiCall("POST", "/api/workbench/workflows/{workflow_id}/entries/{entry_id}/pause", {
          path: { workflow_id: id, entry_id: entry },
        })
      : openapiCall("POST", "/api/workbench/workflows/{workflow_id}/entries/{entry_id}/resume", {
          path: { workflow_id: id, entry_id: entry },
        }),
  authorizeEntry: (id: string, entry: string, environment: TradingEnvironment, authorized: boolean) =>
    openapiCall("PUT", "/api/workbench/workflows/{workflow_id}/entries/{entry_id}/authorization", {
      path: { workflow_id: id, entry_id: entry },
      body: { environment, authorized },
    }),
  triggerRun: (key: string, id: string, entry: string, revisionId: string) =>
    openapiCall("POST", "/api/workbench/workflows/{workflow_id}/entries/{entry_id}/runs", {
      path: { workflow_id: id, entry_id: entry },
      key,
      body: { revision_id: revisionId },
    }),
  run: (id: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/runs/{run_id}", { path: { run_id: id }, signal }),
  runResults: (id: string, q: Paging, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/runs/{run_id}/results", { path: { run_id: id }, query: q, signal }),
  traceRunStock: (runId: string, query: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/runs/{run_id}/trace", { path: { run_id: runId }, query: { query }, signal }),
  retentionSettings: (signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/settings/retention", { signal }),
  updateRetentionSettings: (detailRetentionDays: number | null) =>
    openapiCall("PUT", "/api/workbench/settings/retention", { body: { detail_retention_days: detailRetentionDays } }),
  memberTrace: (runId: string, subject: Subject, signal?: AbortSignal) => {
    const query =
      "security" in subject
        ? { market: subject.security.market, code: subject.security.code, unit_id: subject.unit_id }
        : { market: subject.market, code: subject.code };
    return openapiCall("GET", "/api/workbench/runs/{run_id}/member-trace", {
      path: { run_id: runId },
      query,
      signal,
    });
  },
  portResult: (runId: string, nodeId: string, portId: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/runs/{run_id}/nodes/{node_id}/ports/{port_id}", {
      path: { run_id: runId, node_id: nodeId, port_id: portId },
      signal,
    }),
  portMembers: (
    runId: string,
    nodeId: string,
    portId: string,
    kind: "members" | "skipped-members",
    q: OperationQuery<"port_members">,
    signal?: AbortSignal,
  ) =>
    kind === "members"
      ? openapiCall("GET", "/api/workbench/runs/{run_id}/nodes/{node_id}/ports/{port_id}/members", {
          path: { run_id: runId, node_id: nodeId, port_id: portId },
          query: q,
          signal,
        })
      : openapiCall("GET", "/api/workbench/runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members", {
          path: { run_id: runId, node_id: nodeId, port_id: portId },
          query: q,
          signal,
        }),
  snapshot: (id: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/snapshots/{snapshot_id}", { path: { snapshot_id: id }, signal }),

  copyUnit: (id: string, body: S["CopyUnit"]) =>
    openapiCall("POST", "/api/workbench/units/{unit_id}/copy", { path: { unit_id: id }, body }),
  cycles: (id: string, q: OperationQuery<"list_simulation_cycles">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/units/{unit_id}/cycles", { path: { unit_id: id }, query: q, signal }),
  adjustCash: (id: string, body: S["AdjustCash"]) =>
    openapiCall("POST", "/api/workbench/units/{unit_id}/adjustments", { path: { unit_id: id }, body }),
  resetSimulation: (id: string, body: S["ResetSimulation"]) =>
    openapiCall("POST", "/api/workbench/units/{unit_id}/reset", { path: { unit_id: id }, body }),
  resumeSimulation: (id: string, body: S["CurrentCycle"]) =>
    openapiCall("POST", "/api/workbench/units/{unit_id}/resume", { path: { unit_id: id }, body }),
  saveUnitFee: (id: string, rule: S["FeeRule-Input"]) =>
    openapiCall("PUT", "/api/workbench/units/{unit_id}/fee-rule", { path: { unit_id: id }, body: rule }),
  createUnit: (config: S["CreateUnit"]) => openapiCall("POST", "/api/workbench/units", { body: config }),
  updateUnit: (id: string, config: UnitConfigInput) =>
    openapiCall("PUT", "/api/workbench/units/{unit_id}", { path: { unit_id: id }, body: config }),
  setDailyPositionLimit: (unitId: string, positionLimitPct: number | string) =>
    openapiCall("PUT", "/api/workbench/units/{unit_id}/daily-position-limit", {
      path: { unit_id: unitId },
      body: { position_limit_pct: positionLimitPct },
    }),
  clearDailyPositionLimit: (unitId: string) =>
    openapiCall("DELETE", "/api/workbench/units/{unit_id}/daily-position-limit", {
      path: { unit_id: unitId },
    }),
  archiveUnit: (id: string) => openapiCall("POST", "/api/workbench/units/{unit_id}/archive", { path: { unit_id: id } }),
  returnUnitCash: (id: string, amount: string) =>
    openapiCall("POST", "/api/workbench/units/{unit_id}/return-cash", { path: { unit_id: id }, body: { amount } }),
  positions: (q: OperationQuery<"list_positions">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/positions", { query: q, signal }),
  lots: (q: OperationQuery<"list_lots">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/lots", { query: q, signal }),
  reservations: (q: OperationQuery<"list_reservations">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/reservations", { query: q, signal }),
  previewAllocation: (body: AllocationInput) => openapiCall("POST", "/api/workbench/allocations", { body }),
  confirmAllocation: (id: string) =>
    openapiCall("POST", "/api/workbench/allocations/{allocation_id}/confirm", { path: { allocation_id: id } }),

  backups: (q: OperationQuery<"list_backups">, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/backups", { query: q, signal }),
  createBackup: () => openapiCall("POST", "/api/workbench/backups"),
  verifyBackup: (id: string) =>
    openapiCall("POST", "/api/workbench/backups/{backup_id}/verify", { path: { backup_id: id } }),
  restoreBackup: (id: string, directory: string) =>
    openapiCall("POST", "/api/workbench/backups/{backup_id}/restore", { path: { backup_id: id }, body: { directory } }),
  marketHistoryCacheStatus: (signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/market/history-cache", { signal }),
  clearMarketHistoryCache: (key: string) =>
    openapiCall("DELETE", "/api/workbench/market/history-cache", { key }),

  watchlists: (signal?: AbortSignal) => openapiCall("GET", "/api/workbench/watchlists", { signal }),
  createWatchlist: (body: S["CreateWatchlistRequest"]) => openapiCall("POST", "/api/workbench/watchlists", { body }),
  watchlist: (id: string, signal?: AbortSignal) =>
    openapiCall("GET", "/api/workbench/watchlists/{watchlist_id}", { path: { watchlist_id: id }, signal }),
  updateWatchlist: (id: string, body: S["UpdateWatchlistRequest"]) =>
    openapiCall("PATCH", "/api/workbench/watchlists/{watchlist_id}", { path: { watchlist_id: id }, body }),
  deleteWatchlist: (id: string) =>
    openapiCall("DELETE", "/api/workbench/watchlists/{watchlist_id}", { path: { watchlist_id: id } }),
  addWatchlistMembers: (id: string, body: S["AddWatchlistMembersRequest"]) =>
    openapiCall("POST", "/api/workbench/watchlists/{watchlist_id}/members", { path: { watchlist_id: id }, body }),
  removeWatchlistMembers: (id: string, body: S["RemoveWatchlistMembersRequest"]) =>
    openapiCall("DELETE", "/api/workbench/watchlists/{watchlist_id}/members", { path: { watchlist_id: id }, body }),
};
