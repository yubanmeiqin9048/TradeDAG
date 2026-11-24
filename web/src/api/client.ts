import type {
  Allocation,
  AllocationView,
  Backup,
  Batch,
  BookedFill,
  ConnectionId,
  ConnectionView,
  FeeRule,
  FeeRuleInput,
  FormulaDefinition,
  FormulaPreset,
  FormulaReference,
  FormulaSnapshot,
  FormulaUse,
  GraphInput,
  NodeResult,
  NodeType,
  Order,
  OrderEvidence,
  OrderEvidenceInput,
  Page,
  PageParams,
  Plan,
  Position,
  Problem,
  ProblemCode,
  Reservation,
  Restored,
  Run,
  Security,
  ServiceStatus,
  Strategy,
  Subject,
  Unit,
  UnitConfig,
  UnassignedAssets,
  Workflow,
} from "./types";
import type { components } from "./schema";

type Schemas = components["schemas"];
type Trial = Schemas["Trial"];

const BASE = "/api/workbench";

export type ProblemLike = Pick<Problem, "code" | "message"> & Partial<Omit<Problem, "code" | "message">>;

export class ProblemError extends Error {
  readonly problem: ProblemLike;
  readonly status: number;

  constructor(problem: ProblemLike, status: number) {
    super(problem.message);
    this.name = "ProblemError";
    this.problem = problem;
    this.status = status;
  }
}

export function isProblem(value: unknown): value is ProblemLike {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as ProblemLike).code === "string" &&
    typeof (value as ProblemLike).message === "string"
  );
}

type QueryValue = string | number | boolean | null | undefined;

function query(params?: Record<string, QueryValue>): string {
  if (!params) return "";
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const encoded = search.toString();
  return encoded ? `?${encoded}` : "";
}

type RequestOptions = {
  body?: unknown;
  key?: string;
  signal?: AbortSignal;
};

async function request<T>(method: string, path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["Idempotency-Key"] = options.key ?? newKey();
  let response: Response;
  try {
    response = await fetch(BASE + path, {
      method,
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
    });
  } catch (error) {
    if (options.signal?.aborted) throw error;
    throw new ProblemError({ code: "read_failed", message: "无法连接本机工作台，请确认后端仍在运行。" }, 0);
  }
  const text = await response.text();
  let data: unknown = undefined;
  if (text) {
    try {
      data = JSON.parse(text) as unknown;
    } catch {
      data = undefined;
    }
  }
  if (!response.ok) {
    const problem = isProblem(data)
      ? data
      : { code: "read_failed" as ProblemCode, message: `请求未完成（HTTP ${response.status}）` };
    throw new ProblemError(problem, response.status);
  }
  return data as T;
}

export function newKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `key-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function encodeSegment(value: string): string {
  return encodeURIComponent(value);
}

export type Paged<T> = Page<T> & { params: PageParams };

const pageQuery = (params: PageParams = {}) => ({ offset: params.offset ?? 0, limit: params.limit ?? 50 });

export const api = {
  workflows: {
    list: (params?: PageParams) => request<Page<Workflow>>("GET", `/workflows${query(pageQuery(params))}`),
    create: (name: string) => request<Workflow>("POST", "/workflows", { body: { name } }),
    get: (id: string) => request<Workflow>("GET", `/workflows/${encodeSegment(id)}`),
    rename: (id: string, name: string) =>
      request<Workflow>("PATCH", `/workflows/${encodeSegment(id)}`, { body: { name } }),
    copy: (id: string, name: string) =>
      request<Workflow>("POST", `/workflows/${encodeSegment(id)}/copy`, { body: { name } }),
    action: (id: string, action: "archive" | "restore" | "pause" | "resume") =>
      request<Workflow>("POST", `/workflows/${encodeSegment(id)}/${action}`),
    authorize: (id: string, authorized: boolean) =>
      request<Workflow>("PUT", `/workflows/${encodeSegment(id)}/authorization`, { body: { authorized } }),
    validate: (id: string, graph: GraphInput) =>
      request<{ valid: true }>("POST", `/workflows/${encodeSegment(id)}/validate`, { body: graph }),
    saveRevision: (id: string, expectedRevisionId: string, graph: GraphInput) =>
      request<Schemas["Revision"]>("POST", `/workflows/${encodeSegment(id)}/revisions`, {
        body: { expected_revision_id: expectedRevisionId, graph },
      }),
    revision: (id: string, revisionId: string) =>
      request<Schemas["Revision"]>(
        "GET",
        `/workflows/${encodeSegment(id)}/revisions/${encodeSegment(revisionId)}`,
      ),
    trigger: (id: string, revisionId: string) =>
      request<Run>("POST", `/workflows/${encodeSegment(id)}/runs`, { body: { revision_id: revisionId } }),
    runs: (id: string, params?: PageParams) =>
      request<Page<Run>>("GET", `/workflows/${encodeSegment(id)}/runs${query(pageQuery(params))}`),
  },
  runs: {
    get: (runId: string) => request<Run>("GET", `/runs/${encodeSegment(runId)}`),
    results: (runId: string, params?: PageParams) =>
      request<Page<NodeResult>>("GET", `/runs/${encodeSegment(runId)}/results${query(pageQuery(params))}`),
    members: (resultId: string, params?: PageParams) =>
      request<Page<Schemas["Member"]>>(
        "GET",
        `/results/${encodeSegment(resultId)}/members${query(pageQuery(params))}`,
      ),
    rejectedMembers: (resultId: string, params?: PageParams) =>
      request<Page<Schemas["Member"]>>(
        "GET",
        `/results/${encodeSegment(resultId)}/rejected-members${query(pageQuery(params))}`,
      ),
    snapshot: (snapshotId: string) =>
      request<FormulaSnapshot>("GET", `/snapshots/${encodeSegment(snapshotId)}`),
  },
  meta: {
    nodeTypes: () => request<NodeType[]>("GET", "/node-types"),
    strategies: (params?: PageParams) =>
      request<Page<Strategy>>("GET", `/strategies${query(pageQuery(params))}`),
  },
  formulas: {
    list: (params?: PageParams) =>
      request<Page<FormulaDefinition>>("GET", `/formulas${query(pageQuery(params))}`),
    get: (id: string) => request<FormulaDefinition>("GET", `/formulas/${encodeSegment(id)}`),
    save: (definition: FormulaDefinition) =>
      request<FormulaDefinition>("PUT", `/formulas/${encodeSegment(definition.formula_id)}`, {
        body: definition,
      }),
    validate: (definition: FormulaDefinition) =>
      request<{ valid: true }>("POST", "/formulas/validate", { body: definition }),
    trial: (definition: FormulaDefinition, use: FormulaUse, subject: Subject) =>
      request<Schemas["TrialValue"]>("POST", "/formulas/trial", {
        body: { definition, use, subject } satisfies Trial,
      }),
    archive: (id: string) =>
      request<FormulaDefinition>("POST", `/formulas/${encodeSegment(id)}/archive`),
    references: (id: string, params?: PageParams) =>
      request<Page<FormulaReference>>(
        "GET",
        `/formulas/${encodeSegment(id)}/references${query(pageQuery(params))}`,
      ),
    presets: (id: string, params?: PageParams) =>
      request<Page<FormulaPreset>>(
        "GET",
        `/formulas/${encodeSegment(id)}/presets${query(pageQuery(params))}`,
      ),
    savePreset: (preset: FormulaPreset) =>
      request<FormulaPreset>(
        "PUT",
        `/formulas/${encodeSegment(preset.formula_id)}/presets/${encodeSegment(preset.preset_id)}`,
        { body: preset },
      ),
    deletePreset: (formulaId: string, presetId: string) =>
      request<FormulaPreset>(
        "DELETE",
        `/formulas/${encodeSegment(formulaId)}/presets/${encodeSegment(presetId)}`,
      ),
  },
  units: {
    list: (params?: PageParams) => request<Page<Unit>>("GET", `/units${query(pageQuery(params))}`),
    create: (config: UnitConfig) => request<Unit>("POST", "/units", { body: config }),
    get: (id: string) => request<Unit>("GET", `/units/${encodeSegment(id)}`),
    edit: (id: string, config: UnitConfig) =>
      request<Unit>("PUT", `/units/${encodeSegment(id)}`, { body: config }),
    archive: (id: string) => request<Unit>("POST", `/units/${encodeSegment(id)}/archive`),
    positions: (unitId: string, params?: PageParams) =>
      request<Page<Position>>(
        "GET",
        `/positions${query({ unit_id: unitId, ...pageQuery(params) })}`,
      ),
    lots: (unitId: string, params?: PageParams) =>
      request<Page<Schemas["Lot"]>>("GET", `/lots${query({ unit_id: unitId, ...pageQuery(params) })}`),
    reservations: (unitId: string, params?: PageParams) =>
      request<Page<Reservation>>(
        "GET",
        `/reservations${query({ unit_id: unitId, ...pageQuery(params) })}`,
      ),
  },
  account: {
    snapshot: () => request<Schemas["AccountSnapshot"]>("GET", "/account"),
    unassigned: () => request<UnassignedAssets>("GET", "/account/unassigned"),
    feeRule: () => request<FeeRule>("GET", "/account/fee-rule"),
    setFeeRule: (rule: FeeRuleInput) => request<FeeRule>("PUT", "/account/fee-rule", { body: rule }),
    previewAllocation: (allocation: Allocation) =>
      request<AllocationView>("POST", "/allocations", { body: allocation }),
    confirmAllocation: (allocationId: string) =>
      request<AllocationView>(
        "POST",
        `/allocations/${encodeSegment(allocationId)}/confirm`,
      ),
  },
  execution: {
    batches: (params?: PageParams & { run_id?: string }) =>
      request<Page<Batch>>(
        "GET",
        `/batches${query({ ...pageQuery(params), run_id: params?.run_id })}`,
      ),
    batch: (id: string) => request<Batch>("GET", `/batches/${encodeSegment(id)}`),
    plans: (params?: PageParams & { batch_id?: string; unit_id?: string; status?: string }) =>
      request<Page<Plan>>(
        "GET",
        `/plans${query({
          ...pageQuery(params),
          batch_id: params?.batch_id,
          unit_id: params?.unit_id,
          status: params?.status,
        })}`,
      ),
    plan: (id: string) => request<Plan>("GET", `/plans/${encodeSegment(id)}`),
    confirmPlan: (id: string) => request<Order>("POST", `/plans/${encodeSegment(id)}/confirm`),
    orders: (params?: PageParams & { plan_id?: string; unit_id?: string; reconciliation?: string }) =>
      request<Page<Order>>(
        "GET",
        `/orders${query({
          ...pageQuery(params),
          plan_id: params?.plan_id,
          unit_id: params?.unit_id,
          reconciliation: params?.reconciliation,
        })}`,
      ),
    order: (id: string) => request<Order>("GET", `/orders/${encodeSegment(id)}`),
    queryOrder: (id: string) => request<Order>("POST", `/orders/${encodeSegment(id)}/query`),
    cancelOrder: (id: string) => request<Order>("POST", `/orders/${encodeSegment(id)}/cancel`),
    fills: (id: string, params?: PageParams) =>
      request<Page<BookedFill>>(
        "GET",
        `/orders/${encodeSegment(id)}/fills${query(pageQuery(params))}`,
      ),
    evidence: (id: string, params?: PageParams) =>
      request<Page<OrderEvidence>>(
        "GET",
        `/orders/${encodeSegment(id)}/evidence${query(pageQuery(params))}`,
      ),
    reconcile: (id: string, evidence: OrderEvidenceInput) =>
      request<Order>("POST", `/orders/${encodeSegment(id)}/evidence`, { body: evidence }),
  },
  admin: {
    terminal: () => request<Schemas["TerminalView"]>("GET", "/terminal"),
    configureTerminal: (configuration: Schemas["TerminalConfiguration"]) =>
      request<Schemas["TerminalView"]>("PUT", "/terminal", { body: configuration }),
    connectTerminal: () => request<Schemas["TerminalView"]>("POST", "/terminal/connect"),
    connections: () => request<ConnectionView[]>("GET", "/connections"),
    configure: (id: ConnectionId, endpoint: string) =>
      request<ConnectionView>("PUT", `/connections/${encodeSegment(id)}`, { body: { endpoint } }),
    setCredential: (id: ConnectionId, secret: string) =>
      request<ConnectionView>("PUT", `/connections/${encodeSegment(id)}/credential`, {
        body: { secret },
      }),
    clearCredential: (id: ConnectionId) =>
      request<ConnectionView>("DELETE", `/connections/${encodeSegment(id)}/credential`),
    status: () => request<ServiceStatus[]>("GET", "/status"),
    refreshStatus: () => request<ServiceStatus[]>("POST", "/status/refresh"),
    backups: (params?: PageParams) =>
      request<Page<Backup>>("GET", `/backups${query(pageQuery(params))}`),
    createBackup: () => request<Backup>("POST", "/backups"),
    verifyBackup: (id: string) => request<Backup>("POST", `/backups/${encodeSegment(id)}/verify`),
    restoreBackup: (id: string, directory: string) =>
      request<Restored>("POST", `/backups/${encodeSegment(id)}/restore`, { body: { directory } }),
  },
};

export type Api = typeof api;

export function securityText(security: Security): string {
  return `${security.code} · ${security.market === "SH" ? "沪" : "深"}`;
}
