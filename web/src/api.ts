export interface TaskProgress {
  operation_id: string;
  request_id: string;
  action: string;
  configuration_version: number;
  configuration_snapshot?: PoolConfiguration | null;
  selection?: SelectionIdentity | null;
  combination_id?: string | null;
  screening?: ScreeningRound | null;
  batch_id?: string | null;
  requested_date?: string | null;
  target_id?: string | null;
  status: "queued" | "running" | "completed" | "blocked" | "failed" | "interrupted" | "waiting";
  error_code: string | null;
  message: string;
  created_at: string;
  updated_at: string;
}

export interface ScreeningRound {
  operation_id: string;
  batch_id: string;
  trading_date: string;
  configuration_version: number;
  created_at: string;
  ordered?: string[] | null;
  blocked_reason?: string;
  selection?: SelectionIdentity | null;
  results: CandidateScreening[];
}

export interface CandidateScreening {
  stock_code: string;
  status: "passed" | "rejected" | "uncomputable" | "not_run" | string;
  reason?: string;
  score?: string | null;
  rank?: number | null;
  factors: FactorExplanation[];
}

export interface FactorExplanation {
  factor_id: string;
  name: string;
  parameters: Record<string, unknown>;
  value: string | null;
  condition: string;
  step?: string;
  basis?: string;
  status: "passed" | "rejected" | "uncomputable" | "not_run" | string;
  reason: string;
  input_dates: string[];
  sources: string[];
  fetched_at: string[];
  evidence?: unknown;
}

export interface SelectionIdentity {
  plan_id: string;
  version: string;
  rules: string[];
}

export interface PoolConfiguration {
  name: string;
  source: string;
  processing_order: number;
  polling_enabled: boolean;
  polling_start: string;
  polling_end: string;
  polling_interval_seconds: number;
  sort: string;
  factors?: FactorConfiguration[];
  buying?: BudgetConfiguration | null;
  selling?: SellConfiguration | null;
  selection_plan?: string;
  combinations?: CombinationConfiguration[] | null;
}

export interface FactorConfiguration {
  factor_id: string;
  enabled: boolean;
  parameters: Record<string, string>;
}

export interface CombinationConfiguration {
  combination_id: string;
  source: string;
  selection_plan?: string;
  polling_enabled: boolean;
  polling_start: string;
  polling_end: string;
  polling_interval_seconds: number;
}

export interface BudgetConfiguration {
  budget_yuan: string;
  allocation: "equal_cash" | "slots";
  slots: number | null;
  commission_rate: string;
  minimum_commission_yuan: string;
  transfer_rate: string;
  fee_basis: string;
  buy_slippage_pct: string;
}

export interface SellConfiguration {
  take_profit_pct?: string | null;
  stop_loss_pct?: string | null;
  max_holding_days?: number | null;
  timed?: { trading_days: number; submit_time: string } | null;
  sell_slippage_pct?: string;
  auction_discount_pct?: string | null;
}

export interface Candidate {
  stock_code: string;
  stock_name: string;
  source_order: number;
  source: string;
  trading_date: string;
  fetched_at: string;
  identity_validity: string;
  open_price: OpeningField;
  open_rise: OpeningField;
  sort_block_reason: string | null;
  trade_block_reason: string;
}

export interface OpeningField {
  value: number | null;
  trading_date: string;
  source: string;
  fetched_at: string;
  validity: string;
  unit: string;
  reference: string;
  message: string;
}

export interface PoolDetail {
  automatic_buy_enabled?: boolean;
  archived?: boolean;
  pool_id: string;
  combination_id?: string | null;
  configuration: PoolConfiguration;
  version: number;
  saved_at: string | null;
  effective_from: string;
  stale: boolean;
  last_success: string | null;
  last_attempt: string | null;
  error_code: string | null;
  message: string;
  configuration_errors?: string[];
  legacy_mapping?: { reason: string; configuration: PoolConfiguration } | null;
  batch: {
    batch_id: string;
    trading_date: string;
    requested_date: string;
    source: string;
    configuration_version: number;
    fetched_at: string;
    date_validation: string;
    candidates: Candidate[];
  } | null;
  tasks: TaskProgress[];
  screening?: ScreeningRound | null;
  selected_operation_id?: string | null;
  selected_run_status?: string | null;
  budget?: BudgetSummary | null;
  account?: {
    available_cash_yuan: string | null;
    unreserved_cash_yuan: string | null;
    message: string;
    fetched_at?: string | null;
  } | null;
  buy_plan?: BuyPlan | null;
  buy_plans?: BuyPlan[];
  selection?: SelectionIdentity | null;
}

export interface BudgetSummary {
  configured_yuan: string | null;
  position_principal_yuan: string;
  reserved_principal_yuan: string;
  reserved_fee_yuan: string;
  remaining_yuan: string;
  occupied_slots: number;
}

export interface BuyPlan {
  operation_id: string;
  batch_id: string;
  screening_operation_id: string | null;
  trading_date: string;
  configuration_version: number;
  message: string;
  items: {
    stock_code: string;
    status: string;
    reason: string;
    allocation_yuan: string | null;
    quantity: number | null;
    price_yuan: string | null;
    principal_yuan: string | null;
    fee_yuan: string | null;
  }[];
}

export interface PoolListing {
  pools: PoolDetail[];
  sources: { key: string; name: string }[];
  factors: FactorDefinition[];
  factor_failures: { file: string; message: string }[];
  selection_plans: { plan_id: string; version: string; name: string }[];
}

export interface FactorDefinition {
  factor_id: string;
  name: string;
  custom: boolean;
  parameters: {
    properties?: Record<string, { type?: string; title?: string; enum?: unknown[] }>;
    required?: string[];
  };
}

export interface FactorPresetView {
  preset_id: string;
  name: string;
  factor_id: string;
  parameters: Record<string, string>;
  note: string;
  updated_at: string | null;
  usage: { pool_id: string; pool_name: string; combination_id: string | null }[];
}

export interface FactorLibrary {
  factors: FactorDefinition[];
  factor_failures: { file: string; message: string }[];
  selection_plans: { plan_id: string; version: string; name: string }[];
  presets: FactorPresetView[];
  preset_error: string;
}

export interface Overview {
  automation: { buy: boolean; sell: boolean };
  configuration_version: number;
  recent_tasks: TaskProgress[];
  trading_pauses: { scope: string; message: string }[];
}

export interface SystemStatus {
  configuration: { valid: boolean; message: string };
  deployment: {
    host: string;
    port: number;
    data_dir: string;
    workers: number;
    schema_revision: string;
    source_credentials_configured: boolean;
    mode?: "production" | "simulation";
    operation_timeout_seconds?: number;
    account_configured?: boolean;
    implementations?: Record<string, string>;
  };
  terminal: {
    state: string;
    message: string;
    last_success?: string | null;
    available_cash_yuan?: string | null;
  };
  market_data?: {
    calendar: DataSourceStatus;
    history: DataSourceStatus;
    acceptance: { state: string; available: boolean; message: string };
    calendar_contract: string;
    units: { price: string; volume: string; amount: string };
  };
  capabilities: Record<string, { available: boolean; message: string }>;
}

export interface DataSourceStatus {
  state: string;
  source: string;
  cached_rows: number;
  coverage_start: string | null;
  coverage_end: string | null;
  fetched_at: string | null;
  last_success: string | null;
  error_code: string | null;
  message: string;
}

export interface HoldingsView {
  positions: {
    pool_id: string;
    stock_code: string;
    quantity: number;
    principal_yuan: string;
    average_buy_price_yuan: string;
    sellable_quantity: number;
    reserved_quantity: number;
    lots: { filled_on: string; quantity: number; holding_days: number | null }[];
  }[];
  account_positions: {
    stock_code: string;
    quantity: number;
    sellable_quantity: number;
    external_quantity: number;
    expected_quantity: number;
    fetched_at: string;
  }[];
  checks: {
    operation_id: string;
    pool_id: string;
    items: { stock_code: string; triggers: string[]; reason: string; order_id: string | null }[];
  }[];
}

export interface OrdersView {
  external_reconciliation?: { available: boolean; history_start: string | null; message: string };
  reconciliations?: {
    evidence?: string;
    request_id: string;
    scope: string;
    status: string;
    message: string;
    created_at: string;
  }[];
  recoveries?: {
    recovery_id: string;
    status: string;
    backup_created_at: string;
    differences: { table: string; identity: string[]; evidence: Record<string, unknown> }[];
  }[];
  terminal: { accepted: boolean; message: string };
  pauses: { scope: string; message: string }[];
  orders: {
    side?: "buy" | "sell";
    updated_at?: string;
    order_id: string;
    operation_id: string;
    pool_id: string;
    stock_code: string;
    trading_date: string;
    configuration_version: number;
    quantity: number;
    price_yuan: string;
    status: string;
    contract_no: string | null;
    cancel_status: string;
    filled_quantity: number;
    filled_amount_yuan: string;
    filled_fee_yuan: string;
    message: string;
    reservation: { quantity: number; principal_yuan: string; fee_yuan: string };
  }[];
  fills: {
    side?: "buy" | "sell";
    trading_date: string;
    contract_no: string;
    trade_id: string;
    pool_id: string;
    stock_code: string;
    quantity: number;
    amount_yuan: string;
    fee_yuan: string;
  }[];
}

export interface AutomationView {
  buy: boolean;
  sell: boolean;
  sell_interval_seconds: number;
  order_tracking: boolean;
  scopes?: AutomationScope[];
}

export interface LocalSettingsView {
  available: boolean;
  restart_required: boolean;
  message: string;
  source: { configured: boolean; timeout_seconds: number };
  market: { host: string | null; port: number | null };
  terminal: { configured: boolean; account_configured: boolean; path: string | null; timeout_seconds: number };
  factors: { directory: string | null };
  program: {
    host: string;
    mode: "production" | "simulation";
    operation_timeout_seconds: number;
    port: number;
  };
}

export interface AutomationScope {
  side: "buy" | "sell";
  pool_id: string;
  combination_id: string | null;
  pool_name: string;
  source: string | null;
  selection_plan: string | null;
  polling_enabled: boolean | null;
  enabled: boolean;
}

export interface AutomationPreview {
  side: "buy" | "sell";
  enabled: boolean;
  preview_token: string;
  blockers: string[];
  pool_id?: string | null;
  combination_id?: string | null;
  pauses: { scope: string; message: string }[];
  pools: {
    pool_id: string;
    version: number;
    configuration: PoolConfiguration;
    selection?: { version: string; rules: string[] } | null;
    positions: { stock_code: string; quantity: number }[];
  }[];
}

export interface AcceptanceView {
  sources: AcceptanceGroup[];
  markets: AcceptanceGroup[];
  terminals: AcceptanceGroup[];
  evidence: {
    evidence_id: string;
    scope: string;
    key: string;
    item: string;
    result: string;
    verification: string;
    verified_at: string;
    version: string;
    reference: string;
    notes: string;
  }[];
}

export interface AcceptanceGroup {
  key: string;
  name: string;
  available: boolean;
  items: {
    item: string;
    label: string;
    state: string;
    required_verification: string;
    evidence: { reference: string; notes: string; version: string; verified_at: string } | null;
  }[];
}

export interface BackupView {
  backup_id: string;
  database_version: number;
  created_at: string;
}

export class ApiError extends Error {
  fields: string[];
  status: number;

  constructor(message: string, fields: string[] = [], status = 400) {
    super(message);
    this.name = "ApiError";
    this.fields = fields;
    this.status = status;
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { ...init, signal: init?.signal ?? AbortSignal.timeout(15000) });
  } catch {
    throw new Error("无法连接本机核心，请确认程序仍在运行后重试。");
  }
  if (!response.ok) {
    const error: unknown = await response.json().catch(() => ({}));
    const payload = typeof error === "object" && error !== null ? (error as Record<string, unknown>) : {};
    throw new ApiError(
      typeof payload.detail === "string" ? payload.detail : "请求未完成，请刷新后重试。",
      Array.isArray(payload.fields) ? payload.fields.filter((item): item is string => typeof item === "string") : [],
      response.status,
    );
  }
  return (await response.json()) as T;
}

export const jsonHeaders = { "Content-Type": "application/json" };
