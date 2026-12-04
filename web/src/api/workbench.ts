/**
 * 工作台资源的类型化读取与命令。类型全部来自 OpenAPI 合同生成的 schema.ts。
 */
import { command, get } from "./client";
import type { components, operations } from "./schema";

type S = components["schemas"];

export type ServiceStatus = S["ServiceStatus"];
export type Plan = S["Plan"];
export type Order = S["Order"];
export type Run = S["Run"];
export type Unit = S["Unit"];
export type Workflow = S["Workflow"];
export type Batch = S["Batch"];
export type PlanningSkip = S["PlanningSkip"];
export type Pricing = S["Pricing-Output"];
export type ConnectionView = S["ConnectionView"];
export type ConnectionId = ConnectionView["connection_id"];
export type TerminalView = S["TerminalView"];
export type TerminalConfiguration = S["TerminalConfiguration"];
export type AccountSnapshot = S["AccountSnapshot"];
export type Unassigned = S["Unassigned"];
export type FeeRule = S["FeeRule-Output"];
export type Backup = S["Backup"];
export type BackupEntry = S["BackupEntry"];
export type Restored = S["Restored"];
export type UnitConfig = S["UnitConfig"];
export type Position = S["Position"];
export type Lot = S["Lot"];
export type Reservation = S["Reservation"];
export type AllocationInput = S["Allocation-Input"];
export type AllocationView = S["AllocationView"];
export type BookedFill = S["BookedFill"];
export type NodeType = S["NodeType"];
export type Definition = S["Definition"];
export type Preset = S["Preset"];
export type Reference = S["Reference"];
export type Trial = S["Trial"];
export type TrialValue = S["TrialValue"];
export type InputSpec = S["InputSpec-Input"];
export type Strategy = S["Strategy"];
export type Entry = S["Entry"];
export type EntryImpact = S["EntryImpact"];
export type EntryOverview = S["EntryOverview"];
export type ScheduleSkip = S["ScheduleSkip"];
export type Revision = S["Revision"];
export type GraphNode = S["Node-Output"];
export type GraphInput = S["Graph-Input"];
export type SaveGraph = S["SaveGraph"];
export type NodeResult = S["NodeResult"];
export type Member = S["Member"];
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
  terminal: (signal?: AbortSignal) => get<TerminalView>("/terminal", undefined, signal),
  saveTerminal: (key: string, body: TerminalConfiguration) => command<TerminalView>("PUT", "/terminal", key, body),
  connectTerminal: (key: string) => command<TerminalView>("POST", "/terminal/connect", key),
  status: (signal?: AbortSignal) => get<ServiceStatus[]>("/status", undefined, signal),
  plans: (
    q: Paging & { status?: Plan["status"]; batch_id?: string; unit_id?: string; expired?: boolean },
    signal?: AbortSignal,
  ) => get<Page<Plan>>("/plans", q, signal),
  orders: (
    q: Paging & { plan_id?: string; unit_id?: string; reconciliation?: Order["reconciliation"] },
    signal?: AbortSignal,
  ) => get<Page<Order>>("/orders", q, signal),
  runs: (q: Paging & { status?: Run["status"] }, signal?: AbortSignal) => get<Page<Run>>("/runs", q, signal),
  workflows: (q: Paging, signal?: AbortSignal) => get<Page<Workflow>>("/workflows", q, signal),
  units: (q: Paging, signal?: AbortSignal) => get<Page<Unit>>("/units", q, signal),
  batches: (q: Paging & { run_id: string }, signal?: AbortSignal) => get<Page<Batch>>("/batches", q, signal),
  batch: (id: string, signal?: AbortSignal) => get<Batch>(`/batches/${seg(id)}`, undefined, signal),
  batchSkips: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<PlanningSkip>>(`/batches/${seg(id)}/skips`, q, signal),
  planResources: (id: string, signal?: AbortSignal) =>
    get<S["PlanResources"]>(`/plans/${seg(id)}/resources`, undefined, signal),

  confirmPlan: (key: string, planId: string) => command<Order>("POST", `/plans/${seg(planId)}/confirm`, key),
  cancelPlan: (key: string, planId: string) => command<Plan>("POST", `/plans/${seg(planId)}/cancel`, key),
  queryOrder: (key: string, orderId: string) => command<Order>("POST", `/orders/${seg(orderId)}/query`, key),
  cancelOrder: (key: string, orderId: string) => command<Order>("POST", `/orders/${seg(orderId)}/cancel`, key),
  order: (id: string, signal?: AbortSignal) => get<Order>(`/orders/${seg(id)}`, undefined, signal),
  plan: (id: string, signal?: AbortSignal) => get<Plan>(`/plans/${seg(id)}`, undefined, signal),
  fills: (id: string, q: Paging, signal?: AbortSignal) => get<Page<BookedFill>>(`/orders/${seg(id)}/fills`, q, signal),
  evidence: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<Evidence>>(`/orders/${seg(id)}/evidence`, q, signal),
  addEvidence: (key: string, id: string, body: EvidenceInput) =>
    command<Order>("POST", `/orders/${seg(id)}/evidence`, key, body),

  connections: (signal?: AbortSignal) => get<ConnectionView[]>("/connections", undefined, signal),
  saveConnection: (key: string, id: ConnectionId, endpoint: string) =>
    command<ConnectionView>("PUT", `/connections/${seg(id)}`, key, { endpoint }),
  setCredential: (key: string, id: operations["set_credential"]["parameters"]["path"]["connection_id"], secret: string) =>
    command<ConnectionView>("PUT", `/connections/${seg(id)}/credential`, key, { secret }),
  clearCredential: (key: string, id: operations["clear_credential"]["parameters"]["path"]["connection_id"]) =>
    command<ConnectionView>("DELETE", `/connections/${seg(id)}/credential`, key),
  refreshStatus: (key: string) => command<ServiceStatus[]>("POST", "/status/refresh", key),

  account: (signal?: AbortSignal) => get<AccountSnapshot>("/account", undefined, signal),
  refreshAccount: (key: string) => command<AccountSnapshot>("POST", "/account/refresh", key),
  unassigned: (signal?: AbortSignal) => get<Unassigned>("/account/unassigned", undefined, signal),
  externalTrades: (q: Paging, signal?: AbortSignal) => get<Page<S["ExternalTrade"]>>("/account/external-trades", q, signal),
  feeRule: (signal?: AbortSignal) => get<FeeRule>("/account/fee-rule", undefined, signal),
  saveFeeRule: (key: string, rule: FeeRule) => command<FeeRule>("PUT", "/account/fee-rule", key, rule),

  formulas: (q: Paging, signal?: AbortSignal) => get<Page<Definition>>("/formulas", q, signal),
  saveFormula: (key: string, def: Definition) => command<S["SavedFormula"]>("PUT", `/formulas/${seg(def.formula_id)}`, key, def),
  formulaImpact: (id: string) => get<EntryImpact[]>(`/formulas/${seg(id)}/impact`),
  validateFormula: (key: string, def: Definition) => command<{ valid: boolean }>("POST", "/formulas/validate", key, def),
  trialFormula: (key: string, body: Trial) => command<TrialValue>("POST", "/formulas/trial", key, body),
  archiveFormula: (key: string, id: string) => command<Definition>("POST", `/formulas/${seg(id)}/archive`, key),
  references: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<Reference>>(`/formulas/${seg(id)}/references`, q, signal),
  presets: (id: string, q: Paging, signal?: AbortSignal) => get<Page<Preset>>(`/formulas/${seg(id)}/presets`, q, signal),
  savePreset: (key: string, p: Preset) =>
    command<Preset>("PUT", `/formulas/${seg(p.formula_id)}/presets/${seg(p.preset_id)}`, key, p),
  deletePreset: (key: string, formulaId: string, presetId: string) =>
    command<Preset>("DELETE", `/formulas/${seg(formulaId)}/presets/${seg(presetId)}`, key),

  nodeTypes: (signal?: AbortSignal) => get<NodeType[]>("/node-types", undefined, signal),
  strategies: (q: Paging, signal?: AbortSignal) => get<Page<Strategy>>("/strategies", q, signal),
  createWorkflow: (key: string, name: string) => command<Workflow>("POST", "/workflows", key, { name }),
  renameWorkflow: (key: string, id: string, name: string) =>
    command<Workflow>("PATCH", `/workflows/${seg(id)}`, key, { name }),
  copyWorkflow: (key: string, id: string, name: string) =>
    command<Workflow>("POST", `/workflows/${seg(id)}/copy`, key, { name }),
  workflowAction: (key: string, id: string, action: "archive" | "restore" | "pause" | "resume") =>
    command<Workflow>("POST", `/workflows/${seg(id)}/${action}`, key),
  authorizeWorkflow: (key: string, id: string, authorized: boolean) =>
    command<Workflow>("PUT", `/workflows/${seg(id)}/authorization`, key, { authorized }),
  revision: (wid: string, rid: string, signal?: AbortSignal) =>
    get<Revision>(`/workflows/${seg(wid)}/revisions/${seg(rid)}`, undefined, signal),
  validateGraph: (key: string, id: string, graph: GraphInput) =>
    command<{ valid: boolean }>("POST", `/workflows/${seg(id)}/validate`, key, graph),
  saveRevision: (key: string, id: string, body: SaveGraph) =>
    command<S["SavedRevision"]>("POST", `/workflows/${seg(id)}/revisions`, key, body),
  revisionImpact: (key: string, id: string, body: SaveGraph) =>
    command<EntryImpact[]>("POST", `/workflows/${seg(id)}/revision-impact`, key, body),
  workflowRuns: (id: string, q: Paging, signal?: AbortSignal) => get<Page<Run>>(`/workflows/${seg(id)}/runs`, q, signal),
  entries: (id: string, q: Paging, signal?: AbortSignal) => get<Page<EntryOverview>>(`/workflows/${seg(id)}/entries`, q, signal),
  entrySkips: (id: string, entry: string, q: Paging, signal?: AbortSignal) =>
    get<Page<ScheduleSkip>>(`/workflows/${seg(id)}/entries/${seg(entry)}/skips`, q, signal),
  entryAction: (key: string, id: string, entry: string, action: "pause" | "resume") =>
    command<Entry>("POST", `/workflows/${seg(id)}/entries/${seg(entry)}/${action}`, key),
  authorizeEntry: (key: string, id: string, entry: string, authorized: boolean) =>
    command<Entry>("PUT", `/workflows/${seg(id)}/entries/${seg(entry)}/authorization`, key, { authorized }),
  triggerRun: (key: string, id: string, entry: string, revisionId: string) =>
    command<Run>("POST", `/workflows/${seg(id)}/entries/${seg(entry)}/runs`, key, { revision_id: revisionId }),
  run: (id: string, signal?: AbortSignal) => get<Run>(`/runs/${seg(id)}`, undefined, signal),
  runResults: (id: string, q: Paging, signal?: AbortSignal) =>
    get<Page<NodeResult>>(`/runs/${seg(id)}/results`, q, signal),
  members: (id: string, kind: "members" | "rejected-members" | "skipped-members", q: Paging, signal?: AbortSignal) =>
    get<Page<Member>>(`/results/${seg(id)}/${kind}`, q, signal),
  snapshot: (id: string, signal?: AbortSignal) =>
    get<FormulaSnapshot>(`/snapshots/${seg(id)}`, undefined, signal),

  createUnit: (key: string, config: UnitConfig) => command<Unit>("POST", "/units", key, config),
  updateUnit: (key: string, id: string, config: UnitConfig) => command<Unit>("PUT", `/units/${seg(id)}`, key, config),
  archiveUnit: (key: string, id: string) => command<Unit>("POST", `/units/${seg(id)}/archive`, key),
  positions: (q: Paging & { unit_id?: string }, signal?: AbortSignal) => get<Page<Position>>("/positions", q, signal),
  lots: (q: Paging & { unit_id?: string }, signal?: AbortSignal) => get<Page<Lot>>("/lots", q, signal),
  reservations: (q: Paging & { unit_id?: string }, signal?: AbortSignal) =>
    get<Page<Reservation>>("/reservations", q, signal),
  previewAllocation: (key: string, body: AllocationInput) => command<AllocationView>("POST", "/allocations", key, body),
  confirmAllocation: (key: string, id: string) =>
    command<AllocationView>("POST", `/allocations/${seg(id)}/confirm`, key),

  backups: (q: Paging, signal?: AbortSignal) => get<Page<BackupEntry>>("/backups", q, signal),
  createBackup: (key: string) => command<Backup>("POST", "/backups", key),
  verifyBackup: (key: string, id: string) => command<Backup>("POST", `/backups/${seg(id)}/verify`, key),
  restoreBackup: (key: string, id: string, directory: string) =>
    command<Restored>("POST", `/backups/${seg(id)}/restore`, key, { directory }),
};
