/**
 * 工作台资源的类型化读取与命令。类型全部来自 OpenAPI 合同生成的 schema.ts。
 */
import { command, get, write } from "./client";
import type { components } from "./schema";

type S = components["schemas"];

export type ServiceStatus = S["ServiceStatus"];
export type WorkbenchOverview = S["WorkbenchOverview"];
export type OverviewRange = "7d" | "30d" | "90d" | "all";
export type OverviewAttributionDimension = "unit" | "workflow" | "node" | "security" | "board";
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
export type Order = S["Order"];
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
export type TerminalRuntimeView = S["TerminalRuntimeView"];
export type PluginsOverview = S["PluginsOverview"];
export type PluginView = S["PluginView"];
export type PluginCapabilityView = S["PluginCapabilityView"];
export type CapabilitySummaryView = S["CapabilitySummaryView"];
export type PluginConfigView = S["PluginConfigView"];
export type PluginConfigFieldView = S["PluginConfigFieldView"];
export type PluginConfigUpdate = S["PluginConfigUpdate"];
export type SingleCapabilitySelection = S["SingleCapabilitySelection"];
export type MultipleCapabilitySelection = S["MultipleCapabilitySelection"];
export type CapabilitySelectionBody = SingleCapabilitySelection | MultipleCapabilitySelection;
export type PluginConfigValue = PluginConfigUpdate["values"][string];
export type AccountReconciliation = S["AccountReconciliation"];
export type AccountResources = S["AccountResources"];
export type AccountSnapshot = S["AccountSnapshot"];
export type CashSync = S["CashSync"];
export type Unassigned = S["Unassigned"];
export type FeeRule = S["FeeRule-Output"];
export type Backup = S["Backup"];
export type BackupEntry = S["BackupEntry"];
export type Restored = S["Restored"];
export type RetentionSettings = S["RetentionSettings"];
export type RunStockTrace = S["RunStockTrace"];
export type StockTraceMatch = S["StockTraceMatch"];
export type UnitTradeTrace = S["UnitTradeTrace"];
export type TraceNodeSummary = S["TraceNodeSummary"];
export type TracePlanningSkip = S["TracePlanningSkip"];
export type TraceDetailState = S["TraceDetailState"];
export type UnitConfig = S["UnitConfig-Output"];
export type UnitConfigInput = S["UnitConfig-Input"];
export type TradeAction = S["TradeAction"];
export type TradeUnitScope = S["TradeUnitScope"];
export type TradeSizing = S["TradeSizing-Output"];
export type ShortagePolicy = S["ShortagePolicy"];
export type Position = S["Position"];
export type Lot = S["Lot"];
export type Reservation = S["Reservation"];
export type AllocationInput = S["Allocation-Input"];
export type AllocationView = S["AllocationView"];
export type BookedFill = S["BookedFill"];
export type NodeType = S["NodeType"];
export type NodeCategory = NodeType["category"];
export type WorkflowDraft = S["WorkflowDraft"];
export type WorkflowDraftState = S["WorkflowDraftState"];
export type DryRunSourceKind = S["DryRunSourceKind"];
export type DryRunStatus = S["DryRunStatus"];
export type DryRunEventSample = S["DryRunEventSample"];
export type DryRunEventSampleInput = S["DryRunEventSampleInput"];
export type EventSamplesResponse = S["EventSamplesResponse"];
export type DryRunPortMembers = S["DryRunPortMembers"];
export type DryRunPreviewSkip = S["DryRunPreviewSkip"];
export type DryRunPreviewCancel = S["DryRunPreviewCancel"];
export type DryRunEntryReport = S["DryRunEntryReport"];
export type DryRunResponse = S["DryRunResponse"];
export type DryRunResetResult = S["DryRunResetResult"];
export type DryRunRequest = S["DryRunRequest"];
export type SaveDraft = S["SaveDraft"];
export type Definition = S["Definition"];
export type Preset = S["Preset"];
export type Reference = S["Reference"];
export type Trial = S["Trial"];
export type TrialValue = S["TrialValue"];
export type InputSpec = S["InputSpec"];
export type ValueUnit = S["ValueUnit"];
export type FieldNamespace = S["FieldNamespace"];
export type ValueSpec = S["ValueSpec-Input"];
export type ConstantValue = S["ConstantValue"];
export type FieldRefValue = S["FieldRefValue-Input"];
export type ExpressionValue = S["ExpressionValue-Input"];
export type FormulaOutputValue = S["FormulaOutputValue-Input"];
export type ComputedValue = S["ComputedValue"];
export type AvailableField = S["AvailableField"];
export type AvailableFieldsRequest = S["AvailableFieldsRequest"];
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
export type Revision = S["Revision"];
export type GraphNode = S["Node-Output"];
export type GraphInput = S["Graph-Input"];
export type SaveGraph = S["SaveGraph"];
export type NodeResult = S["NodeResult"];
export type PortResult = S["PortResult"];
export type ResultStatus = S["ResultStatus"];
export type Subject = S["Subject-Output"];
export type Member = S["Member"];
export type MemberTrace = S["MemberTrace"];
export type MemberTraceHop = S["MemberTraceHop"];
export type RouteStopReason = NonNullable<Member["stop_reason"]>;
export type FormulaSnapshot = S["FormulaSnapshot"];
export type Evidence = S["OrderEvidence-Output"];
export type EvidenceInput = S["OrderEvidence-Input"];

export interface Page<T> {
  items: T[];
  total: number;
  refreshed_at: string;
}

type Paging = { offset?: number; limit?: number };

const seg = encodeURIComponent;

export const api = {
  terminal: (signal?: AbortSignal) => get<TerminalRuntimeView>("/terminal", undefined, signal),
  connectTerminal: () => write<TerminalRuntimeView>("POST", "/terminal/connect"),
  listPlugins: (signal?: AbortSignal) => get<PluginsOverview>("/plugins", undefined, signal),
  getPluginConfig: (pluginId: string, signal?: AbortSignal) =>
    get<PluginConfigView>(`/plugins/${seg(pluginId)}/config`, undefined, signal),
  savePluginConfig: (pluginId: string, values: PluginConfigUpdate["values"]) =>
    write<PluginConfigView>("PUT", `/plugins/${seg(pluginId)}/config`, { values }),
  clearPluginSecret: (pluginId: string, fieldKey: string) =>
    write<PluginConfigView>("DELETE", `/plugins/${seg(pluginId)}/secrets/${seg(fieldKey)}`),
  selectCapabilityPlugins: (capabilityId: string, body: CapabilitySelectionBody) =>
    write<CapabilitySummaryView>("PUT", `/plugins/capabilities/${seg(capabilityId)}`, body),
  status: (signal?: AbortSignal) => get<ServiceStatus[]>("/status", undefined, signal),
  overview: (
    q?: {
      environment?: TradingEnvironment;
      range?: OverviewRange;
      unit_id?: string;
      workflow_id?: string;
      trading_date?: string;
    },
    signal?: AbortSignal,
  ) => get<WorkbenchOverview>("/overview", q, signal),
  overviewPositions: (
    q: Paging & {
      environment?: TradingEnvironment;
      unit_id?: string;
      workflow_id?: string;
      sort?: "market_value" | "unrealized_pnl" | "unrealized_pct" | "today_pnl" | "holding_days";
      search?: string;
    },
    signal?: AbortSignal,
  ) => get<Page<OverviewOpenPosition>>("/overview/positions", q, signal),
  overviewBuys: (
    q: Paging & {
      environment?: TradingEnvironment;
      range?: OverviewRange;
      unit_id?: string;
      workflow_id?: string;
      trading_date?: string;
      status?: "all" | "open" | "closed";
      sort?: "date" | "pnl" | "pct";
      search?: string;
    },
    signal?: AbortSignal,
  ) => get<Page<OverviewBuyPerformance>>("/overview/buys", q, signal),
  overviewClosedTrades: (
    q: Paging & {
      environment?: TradingEnvironment;
      range?: OverviewRange;
      unit_id?: string;
      workflow_id?: string;
      trading_date?: string;
      sort?: "date" | "best" | "worst" | "return_pct";
      search?: string;
    },
    signal?: AbortSignal,
  ) => get<Page<OverviewClosedTrade>>("/overview/closed-trades", q, signal),
  overviewAttributions: (
    q: Paging & {
      dimension?: OverviewAttributionDimension;
      environment?: TradingEnvironment;
      range?: OverviewRange;
      unit_id?: string;
      workflow_id?: string;
      trading_date?: string;
      sort?: "total_pnl" | "realized_pnl" | "win_rate" | "trade_count";
      search?: string;
    },
    signal?: AbortSignal,
  ) => get<Page<OverviewAttributionRow>>("/overview/attributions", q, signal),
  pending: (q?: { environment?: TradingEnvironment }, signal?: AbortSignal) =>
    get<PendingOverview>("/pending", q, signal),
  plans: (
    q: Paging & {
      status?: Plan["status"];
      batch_id?: string;
      unit_id?: string;
      cycle_id?: string;
      expired?: boolean;
      environment?: TradingEnvironment;
    },
    signal?: AbortSignal,
  ) => get<Page<Plan>>("/plans", q, signal),
  orders: (
    q: Paging & {
      plan_id?: string;
      unit_id?: string;
      cycle_id?: string;
      reconciliation?: Order["reconciliation"];
      environment?: TradingEnvironment;
      open_only?: boolean;
    },
    signal?: AbortSignal,
  ) => get<Page<Order>>("/orders", q, signal),
  orderSummary: (
    q?: { environment?: TradingEnvironment; unit_id?: string; cycle_id?: string },
    signal?: AbortSignal,
  ) => get<OrderSummary>("/orders/summary", q, signal),
  fillsList: (
    q: Paging & {
      environment?: TradingEnvironment;
      unit_id?: string;
      order_id?: string;
      cycle_id?: string;
    },
    signal?: AbortSignal,
  ) => get<Page<FillRecord>>("/fills", q, signal),
  runs: (q: Paging & { status?: Run["status"] }, signal?: AbortSignal) => get<Page<Run>>("/runs", q, signal),
  workflows: (q: Paging, signal?: AbortSignal) => get<Page<Workflow>>("/workflows", q, signal),
  units: (q: Paging & { environment?: TradingEnvironment }, signal?: AbortSignal) => get<Page<Unit>>("/units", q, signal),
  batches: (q: Paging & { run_id: string }, signal?: AbortSignal) => get<Page<Batch>>("/batches", q, signal),
  batch: (id: string, signal?: AbortSignal) => get<Batch>(`/batches/${seg(id)}`, undefined, signal),
  batchSkips: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<PlanningSkip>>(`/batches/${seg(id)}/skips`, q, signal),
  planResources: (id: string, signal?: AbortSignal) =>
    get<S["PlanResources"]>(`/plans/${seg(id)}/resources`, undefined, signal),

  confirmPlan: (planId: string) => write<Order>("POST", `/plans/${seg(planId)}/confirm`),
  cancelPlan: (planId: string) => write<Plan>("POST", `/plans/${seg(planId)}/cancel`),
  queryOrder: (key: string, orderId: string) => command<Order>("POST", `/orders/${seg(orderId)}/query`, key),
  cancelOrder: (key: string, orderId: string) => command<Order>("POST", `/orders/${seg(orderId)}/cancel`, key),
  order: (id: string, signal?: AbortSignal) => get<Order>(`/orders/${seg(id)}`, undefined, signal),
  plan: (id: string, signal?: AbortSignal) => get<Plan>(`/plans/${seg(id)}`, undefined, signal),
  fills: (id: string, q: Paging, signal?: AbortSignal) => get<Page<BookedFill>>(`/orders/${seg(id)}/fills`, q, signal),
  orderMatches: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<SimulatedMatch>>(`/orders/${seg(id)}/matches`, q, signal),
  evidence: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<Evidence>>(`/orders/${seg(id)}/evidence`, q, signal),
  addEvidence: (key: string, id: string, body: EvidenceInput) =>
    command<Order>("POST", `/orders/${seg(id)}/evidence`, key, body),

  refreshStatus: () => write<ServiceStatus[]>("POST", "/status/refresh"),

  account: (signal?: AbortSignal) => get<AccountSnapshot>("/account", undefined, signal),
  accountReconciliation: (signal?: AbortSignal) =>
    get<AccountReconciliation | null>("/account/reconciliation", undefined, signal),
  accountResources: (signal?: AbortSignal) => get<AccountResources>("/account/resources", undefined, signal),
  refreshAccount: () => write<AccountReconciliation>("POST", "/account/refresh"),
  unassigned: (signal?: AbortSignal) => get<Unassigned>("/account/unassigned", undefined, signal),
  externalTrades: (q: Paging, signal?: AbortSignal) => get<Page<S["ExternalTrade"]>>("/account/external-trades", q, signal),
  feeRule: (signal?: AbortSignal) => get<FeeRule>("/account/fee-rule", undefined, signal),
  saveFeeRule: (rule: FeeRule) => write<FeeRule>("PUT", "/account/fee-rule", rule),

  formulas: (q: Paging, signal?: AbortSignal) => get<Page<Definition>>("/formulas", q, signal),
  saveFormula: (def: Definition) => write<S["SavedFormula"]>("PUT", `/formulas/${seg(def.formula_id)}`, def),
  formulaImpact: (id: string) => get<EntryImpact[]>(`/formulas/${seg(id)}/impact`),
  validateFormula: (def: Definition) => write<{ valid: boolean }>("POST", "/formulas/validate", def),
  trialFormula: (body: Trial) => write<TrialValue>("POST", "/formulas/trial", body),
  trialFormulaBatch: (body: BatchTrialRequest) => write<BatchTrialResponse>("POST", "/formulas/trial-batch", body),
  archiveFormula: (id: string) => write<Definition>("POST", `/formulas/${seg(id)}/archive`),
  references: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<Reference>>(`/formulas/${seg(id)}/references`, q, signal),
  presets: (id: string, q: Paging, signal?: AbortSignal) => get<Page<Preset>>(`/formulas/${seg(id)}/presets`, q, signal),
  savePreset: (p: Preset) =>
    write<Preset>("PUT", `/formulas/${seg(p.formula_id)}/presets/${seg(p.preset_id)}`, p),
  deletePreset: (formulaId: string, presetId: string) =>
    write<Preset>("DELETE", `/formulas/${seg(formulaId)}/presets/${seg(presetId)}`),

  fieldCatalog: (signal?: AbortSignal) => get<FieldCatalog>("/field-catalog", undefined, signal),
  nodeTypes: (signal?: AbortSignal) => get<NodeType[]>("/node-types", undefined, signal),
  strategies: (signal?: AbortSignal) => get<StrategyGroup[]>("/strategies", undefined, signal),
  createWorkflow: (name: string) => write<Workflow>("POST", "/workflows", { name }),
  renameWorkflow: (id: string, name: string) =>
    write<Workflow>("PATCH", `/workflows/${seg(id)}`, { name }),
  copyWorkflow: (id: string, name: string) =>
    write<Workflow>("POST", `/workflows/${seg(id)}/copy`, { name }),
  workflowAction: (id: string, action: "archive" | "restore" | "pause" | "resume") =>
    write<Workflow>("POST", `/workflows/${seg(id)}/${action}`),
  authorizeWorkflow: (id: string, environment: TradingEnvironment, authorized: boolean) =>
    write<Workflow>("PUT", `/workflows/${seg(id)}/authorization`, { environment, authorized }),
  revision: (wid: string, rid: string, signal?: AbortSignal) =>
    get<Revision>(`/workflows/${seg(wid)}/revisions/${seg(rid)}`, undefined, signal),
  workflowDraft: (id: string, signal?: AbortSignal) =>
    get<WorkflowDraftState>(`/workflows/${seg(id)}/draft`, undefined, signal),
  saveWorkflowDraft: (id: string, body: SaveDraft) =>
    write<WorkflowDraft>("PUT", `/workflows/${seg(id)}/draft`, body),
  discardWorkflowDraft: (id: string, draftVersion?: number) =>
    write<WorkflowDraftState>(
      "DELETE",
      draftVersion !== undefined
        ? `/workflows/${seg(id)}/draft?draft_version=${draftVersion}`
        : `/workflows/${seg(id)}/draft`,
    ),
  validateGraph: (id: string, graph: GraphInput) =>
    write<S["Validation"]>("POST", `/workflows/${seg(id)}/validate`, graph),
  inspectGraph: (id: string, graph: GraphInput, signal?: AbortSignal) =>
    write<GraphInspection>("POST", `/workflows/${seg(id)}/inspect`, graph, signal),
  dryRunWorkflow: (id: string, body: DryRunRequest) =>
    write<DryRunResponse>("POST", `/workflows/${seg(id)}/dry-run`, body),
  resetDryRunSession: (id: string, sessionId: string) =>
    write<DryRunResetResult>("POST", `/workflows/${seg(id)}/dry-run/reset`, { session_id: sessionId }),
  listEventSamples: (
    id: string,
    entryId: string,
    query?: Record<string, string | number | boolean | undefined | null>,
    signal?: AbortSignal,
  ) => get<EventSamplesResponse>(`/workflows/${seg(id)}/entries/${seg(entryId)}/event-samples`, query, signal),
  listAvailableFields: (id: string, body: AvailableFieldsRequest, signal?: AbortSignal) =>
    write<AvailableFieldsResponse>("POST", `/workflows/${seg(id)}/fields`, body, signal),
  saveRevision: (id: string, body: SaveGraph) =>
    write<S["SavedRevision"]>("POST", `/workflows/${seg(id)}/revisions`, body),
  revisionImpact: (id: string, body: SaveGraph) =>
    write<EntryImpact[]>("POST", `/workflows/${seg(id)}/revision-impact`, body),
  workflowRuns: (id: string, q: Paging, signal?: AbortSignal) => get<Page<Run>>(`/workflows/${seg(id)}/runs`, q, signal),
  entries: (id: string, q: Paging, signal?: AbortSignal) => get<Page<EntryOverview>>(`/workflows/${seg(id)}/entries`, q, signal),
  entrySkips: (id: string, entry: string, q: Paging, signal?: AbortSignal) =>
    get<Page<ScheduleSkip>>(`/workflows/${seg(id)}/entries/${seg(entry)}/skips`, q, signal),
  entryEvents: (
    id: string,
    entry: string,
    q: Paging & { status?: EntryEventStatus },
    signal?: AbortSignal,
  ) => get<Page<EntryEvent>>(`/workflows/${seg(id)}/entries/${seg(entry)}/events`, q, signal),
  entryAction: (id: string, entry: string, action: "pause" | "resume") =>
    write<Entry>("POST", `/workflows/${seg(id)}/entries/${seg(entry)}/${action}`),
  authorizeEntry: (id: string, entry: string, environment: TradingEnvironment, authorized: boolean) =>
    write<Entry>("PUT", `/workflows/${seg(id)}/entries/${seg(entry)}/authorization`, { environment, authorized }),
  triggerRun: (key: string, id: string, entry: string, revisionId: string) =>
    command<Run>("POST", `/workflows/${seg(id)}/entries/${seg(entry)}/runs`, key, { revision_id: revisionId }),
  run: (id: string, signal?: AbortSignal) => get<Run>(`/runs/${seg(id)}`, undefined, signal),
  runResults: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<NodeResult>>(`/runs/${seg(id)}/results`, q, signal),
  traceRunStock: (runId: string, query: string, signal?: AbortSignal) =>
    get<RunStockTrace>(`/runs/${seg(runId)}/trace`, { query }, signal),
  retentionSettings: (signal?: AbortSignal) =>
    get<RetentionSettings>("/settings/retention", undefined, signal),
  updateRetentionSettings: (detailRetentionDays: number | null) =>
    write<RetentionSettings>("PUT", "/settings/retention", { detail_retention_days: detailRetentionDays }),
  memberTrace: (runId: string, subject: Subject, signal?: AbortSignal) => {
    const query =
      "security" in subject
        ? { market: subject.security.market, code: subject.security.code, unit_id: subject.unit_id }
        : { market: subject.market, code: subject.code };
    return get<MemberTrace>(`/runs/${seg(runId)}/member-trace`, query, signal);
  },
  portResult: (runId: string, nodeId: string, portId: string, signal?: AbortSignal) =>
    get<PortResult>(`/runs/${seg(runId)}/nodes/${seg(nodeId)}/ports/${seg(portId)}`, undefined, signal),
  portMembers: (
    runId: string,
    nodeId: string,
    portId: string,
    kind: "members" | "skipped-members",
    q: Paging,
    signal?: AbortSignal,
  ) =>
    get<Page<Member>>(
      `/runs/${seg(runId)}/nodes/${seg(nodeId)}/ports/${seg(portId)}/${kind}`,
      q,
      signal,
    ),
  members: (
    id: string,
    kind: "members" | "skipped-members",
    q: Paging & { port_id?: string },
    signal?: AbortSignal,
  ) =>
    get<Page<Member>>(`/results/${seg(id)}/${kind}`, q, signal),
  snapshot: (id: string, signal?: AbortSignal) =>
    get<FormulaSnapshot>(`/snapshots/${seg(id)}`, undefined, signal),

  copyUnit: (id: string, body: S["CopyUnit"]) => write<Unit>("POST", `/units/${seg(id)}/copy`, body),
  cycles: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<S["SimulationCycle"]>>(`/units/${seg(id)}/cycles`, q, signal),
  adjustCash: (id: string, body: S["AdjustCash"]) => write<Unit>("POST", `/units/${seg(id)}/adjustments`, body),
  resetSimulation: (id: string, body: S["ResetSimulation"]) => write<Unit>("POST", `/units/${seg(id)}/reset`, body),
  resumeSimulation: (id: string, body: S["CurrentCycle"]) => write<Unit>("POST", `/units/${seg(id)}/resume`, body),
  saveUnitFee: (id: string, rule: FeeRule) => write<Unit>("PUT", `/units/${seg(id)}/fee-rule`, rule),
  createUnit: (config: S["CreateUnit"]) => write<Unit>("POST", "/units", config),
  updateUnit: (id: string, config: UnitConfigInput) => write<Unit>("PUT", `/units/${seg(id)}`, config),
  archiveUnit: (id: string) => write<Unit>("POST", `/units/${seg(id)}/archive`),
  returnUnitCash: (id: string, amount: string) => write<Unit>("POST", `/units/${seg(id)}/return-cash`, { amount }),
  positions: (q: Paging & { unit_id?: string; environment?: TradingEnvironment }, signal?: AbortSignal) =>
    get<Page<Position>>("/positions", q, signal),
  lots: (q: Paging & { unit_id?: string; environment?: TradingEnvironment }, signal?: AbortSignal) =>
    get<Page<Lot>>("/lots", q, signal),
  reservations: (q: Paging & { unit_id?: string; environment?: TradingEnvironment }, signal?: AbortSignal) =>
    get<Page<Reservation>>("/reservations", q, signal),
  previewAllocation: (body: AllocationInput) => write<AllocationView>("POST", "/allocations", body),
  confirmAllocation: (id: string) =>
    write<AllocationView>("POST", `/allocations/${seg(id)}/confirm`),

  backups: (q: Paging, signal?: AbortSignal) => get<Page<BackupEntry>>("/backups", q, signal),
  createBackup: () => write<Backup>("POST", "/backups"),
  verifyBackup: (id: string) => write<Backup>("POST", `/backups/${seg(id)}/verify`),
  restoreBackup: (id: string, directory: string) =>
    write<Restored>("POST", `/backups/${seg(id)}/restore`, { directory }),

  watchlists: (signal?: AbortSignal) => get<Watchlist[]>("/watchlists", undefined, signal),
  createWatchlist: (body: S["CreateWatchlistRequest"]) => write<Watchlist>("POST", "/watchlists", body),
  watchlist: (id: string, signal?: AbortSignal) => get<WatchlistDetail>(`/watchlists/${seg(id)}`, undefined, signal),
  updateWatchlist: (id: string, body: S["UpdateWatchlistRequest"]) =>
    write<Watchlist>("PATCH", `/watchlists/${seg(id)}`, body),
  deleteWatchlist: (id: string) => write<void>("DELETE", `/watchlists/${seg(id)}`),
  addWatchlistMembers: (id: string, body: S["AddWatchlistMembersRequest"]) =>
    write<WatchlistMutationResult>("POST", `/watchlists/${seg(id)}/members`, body),
  removeWatchlistMembers: (id: string, body: S["RemoveWatchlistMembersRequest"]) =>
    write<WatchlistMutationResult>("DELETE", `/watchlists/${seg(id)}/members`, body),
};
