// 由 web/scripts/contract.mjs 生成；请修改共享合同而不是手工改动。
export type AccountFreeze = { order_id: string; cash: string; shares: number };
export type AccountHolding = { security: Security_Output; shares: number; sellable_shares: number };
export type AccountSnapshot = { account_snapshot_id: string; received_at: string; available_cash: string; holdings: Array<AccountHolding>; frozen_cash: string; order_freezes?: Array<AccountFreeze> };
export type AllocateLot_Input = { security: Security_Input; shares: number; bought: string; amount: number | string; fee: number | string };
export type AllocateLot_Output = { security: Security_Output; shares: number; bought: string; amount: string; fee: string };
export type Allocation_Input = { unit_id: string; account_snapshot_id: string; cash: number | string; lots: Array<AllocateLot_Input> };
export type Allocation_Output = { unit_id: string; account_snapshot_id: string; cash: string; lots: Array<AllocateLot_Output> };
export type AllocationView = { allocation_id: string; allocation: Allocation_Output; status: "preview" | "confirmed" };
export type Backup = { backup_id: string; store_id: string; format: "trading.workbench.backup/1" };
export type Batch = { batch_id: string; workflow_id: string; run_id: string; intents: Array<Intent>; plan_seconds?: number };
export type BookedFill = { fill_id: string; order_id: string; external_order_id: string; trading_date: string; shares: number; amount: string; broker_fill_id?: string | null };
export type BuyNode_Input = { kind: "buy"; unit_id: string; rule: TradeRule_Input };
export type BuyNode_Output = { kind: "buy"; unit_id: string; rule: TradeRule_Output };
export type Condition = { value: FormulaUse | "score" | "rank"; operator: "eq" | "ne" | "gt" | "ge" | "lt" | "le" | "between"; threshold: number; upper?: number | null };
export type ConnectionSettings = { endpoint: string };
export type ConnectionView = { endpoint: string; connection_id: "gushi" | "eltdx" | "xiadan"; credential_configured: boolean };
export type Credential = { secret: string };
export type Definition = { formula_id: string; name: string; text: string; parameters: Array<Parameter>; outputs: Array<Output>; archived?: boolean };
export type Edge = { edge_id: string; source_node_id: string; target_node_id: string };
export type FeeRule_Input = { commission_rate: number | string; minimum_commission: number | string; buy_tax_rate: number | string; sell_tax_rate: number | string };
export type FeeRule_Output = { commission_rate: string; minimum_commission: string; buy_tax_rate: string; sell_tax_rate: string };
export type Fill_Input = { fill_id: string; order_id: string; external_order_id: string; trading_date: string; shares: number; amount: number | string };
export type Fill_Output = { fill_id: string; order_id: string; external_order_id: string; trading_date: string; shares: number; amount: string };
export type FilterNode = { kind: "filter"; conditions: Array<Condition>; combine: "all" | "any" };
export type FormulaSnapshot = { snapshot_id: string; run_id: string; definition: Definition; use: FormulaUse };
export type FormulaUse = { formula_id: string; output: string; parameters: Record<string, number>; inputs: InputSpec };
export type Graph_Input = { nodes: Array<Node_Input>; edges: Array<Edge>; windows?: Array<Window>; interval_seconds?: number | null; daily_times?: Array<string>; run_seconds?: number; result_seconds?: number; plan_seconds?: number };
export type Graph_Output = { nodes: Array<Node_Output>; edges: Array<Edge>; windows?: Array<Window>; interval_seconds?: number | null; daily_times?: Array<string>; run_seconds?: number; result_seconds?: number; plan_seconds?: number };
export type InputSpec = { period: "day" | "1m" | "5m" | "15m" | "30m" | "60m"; adjustment: "none" | "forward" | "backward"; include_in_progress: boolean; window: number };
export type Intent = { intent_id: string; result_id: string; node_id: string; sequence: number; position: PositionKey_Output; side: Side; rule: TradeRule_Output; deadline: string };
export type Lot = { lot_id: string; position: PositionKey_Output; trading_date: string; remaining_shares: number; remaining_amount: string; remaining_fee: string; fill_id: string | null };
export type Member = { subject: Subject_Output; source_ids: Array<string>; outputs: Record<string, number>; conditions: Array<boolean>; score: number | null; rank: number | null; sort_node_id: string | null; shares: number | null };
export type Name = { name: string };
export type Node_Input = { node_id: string; x: number; y: number; enabled: boolean; config: NodeConfig_Input };
export type Node_Output = { node_id: string; x: number; y: number; enabled: boolean; config: NodeConfig_Output };
export type NodeConfig_Input = SourceNode | PositionsNode | FilterNode | SetNode | SortNode | TakeNode | BuyNode_Input | SellNode_Input;
export type NodeConfig_Output = SourceNode | PositionsNode | FilterNode | SetNode | SortNode | TakeNode | BuyNode_Output | SellNode_Output;
export type NodeResult = { result_id: string; run_id: string; node_id: string; status: "waiting" | "running" | "succeeded" | "disabled" | "read_failed" | "not_computable" | "blocked" | "timed_out" | "expired" | "interrupted" | "failed"; total: number; deadline: string; inputs: Array<Stamp>; snapshot_ids: Array<string>; problem: Problem | null; rejected_total?: number };
export type NodeType = { kind: string; name: string; input_types: Array<string> };
export type Order = { order_id: string; plan_id: string; external_order_id: string | null; send_state: "not_sent" | "possibly_sent" | "terminal_received"; acceptance: "unknown" | "accepted" | "rejected"; termination: "unknown" | "open" | "filled" | "remainder_cancelled" | "rejected" | "not_sent"; cancel_state: "none" | "requested" | "unknown" | "confirmed" | "rejected"; filled_shares: number; filled_amount: string; calculated_fee: string; reconciliation: "tracking" | "needs_evidence" | "reconciled" };
export type OrderEvidence_Input = { evidence_id: string; order_id: string; external_order_id: string | null; observed_at: string; trading_date: string; source_reference: string; fact: "not_sent" | "terminal_received" | "accepted" | "rejected" | "filled" | "remainder_cancelled" | "unknown"; cumulative_shares: number | null; cancelled_shares: number | null; fills: Array<Fill_Input>; cumulative_amount?: number | string | null };
export type OrderEvidence_Output = { evidence_id: string; order_id: string; external_order_id: string | null; observed_at: string; trading_date: string; source_reference: string; fact: "not_sent" | "terminal_received" | "accepted" | "rejected" | "filled" | "remainder_cancelled" | "unknown"; cumulative_shares: number | null; cancelled_shares: number | null; fills: Array<Fill_Output>; cumulative_amount?: string | null };
export type Output = { name: string; kind: "number" | "signal" };
export type Page_Backup_ = { items: Array<Backup>; total: number; refreshed_at: string };
export type Page_Batch_ = { items: Array<Batch>; total: number; refreshed_at: string };
export type Page_BookedFill_ = { items: Array<BookedFill>; total: number; refreshed_at: string };
export type Page_Definition_ = { items: Array<Definition>; total: number; refreshed_at: string };
export type Page_Lot_ = { items: Array<Lot>; total: number; refreshed_at: string };
export type Page_Member_ = { items: Array<Member>; total: number; refreshed_at: string };
export type Page_NodeResult_ = { items: Array<NodeResult>; total: number; refreshed_at: string };
export type Page_OrderEvidence_ = { items: Array<OrderEvidence_Output>; total: number; refreshed_at: string };
export type Page_Order_ = { items: Array<Order>; total: number; refreshed_at: string };
export type Page_Plan_ = { items: Array<Plan>; total: number; refreshed_at: string };
export type Page_Position_ = { items: Array<Position>; total: number; refreshed_at: string };
export type Page_Preset_ = { items: Array<Preset>; total: number; refreshed_at: string };
export type Page_Reference_ = { items: Array<Reference>; total: number; refreshed_at: string };
export type Page_Reservation_ = { items: Array<Reservation>; total: number; refreshed_at: string };
export type Page_Run_ = { items: Array<Run>; total: number; refreshed_at: string };
export type Page_Strategy_ = { items: Array<Strategy>; total: number; refreshed_at: string };
export type Page_Unit_ = { items: Array<Unit>; total: number; refreshed_at: string };
export type Page_Workflow_ = { items: Array<Workflow>; total: number; refreshed_at: string };
export type Parameter = { name: string; kind: "integer" | "number"; default: number; minimum: number; maximum: number };
export type Permission = { authorized: boolean };
export type Plan = { plan_id: string; batch_id: string; intent_ids: Array<string>; main_node_id: string; position: PositionKey_Output; side: Side; limit_price: string; shares: number; estimated_fee: string; fee_rule: FeeRule_Output; rule: TradeRule_Output; input_ids: Array<string>; deadline: string; status: "pending" | "authorized" | "invalid" | "submitted"; reason: string | null };
export type Position = { position: PositionKey_Output; shares: number; sellable_shares: number; reserved_shares: number; cost_price: string };
export type PositionKey_Input = { unit_id: string; security: Security_Input };
export type PositionKey_Output = { unit_id: string; security: Security_Output };
export type PositionsNode = { kind: "positions"; unit_ids: Array<string> };
export type Preset = { preset_id: string; formula_id: string; name: string; parameters: Record<string, number> };
export type Pricing_Input = { mode: "bid" | "ask" | "fixed" | "previous_close" | "open" | "upper_limit" | "lower_limit"; rank?: number | null; price?: number | string | null; offset_pct?: number | string };
export type Pricing_Output = { mode: "bid" | "ask" | "fixed" | "previous_close" | "open" | "upper_limit" | "lower_limit"; rank?: number | null; price?: string | null; offset_pct?: string };
export type Problem = { code: "invalid" | "not_found" | "revision_conflict" | "reference_conflict" | "busy" | "paused" | "unauthorized" | "expired" | "timeout" | "read_failed" | "unsupported" | "missing_input" | "history_short" | "warmup_short" | "division_by_zero" | "overflow" | "insufficient_assets" | "insufficient_evidence" | "commit_unknown" | "format_mismatch" | "blocked"; message: string; workflow_id?: string | null; expected_revision_id?: string | null; current_revision_id?: string | null; node_id?: string | null; edge_id?: string | null; field?: string | null; formula_id?: string | null; output?: string | null; subject?: Subject_Output | null; line?: number | null; column?: number | null; function?: string | null; parameter?: string | null };
export type Reference = { workflow_id: string; revision_id: string; node_id: string; context: "candidate" | "position"; use: FormulaUse };
export type Reservation = { reservation_id: string; order_id: string; position: PositionKey_Output; cash: string; shares: number; status: "active" | "released" | "consumed" };
export type RestoreTarget = { directory: string };
export type Restored = { directory: string; restore_id: string; backup_id: string; store_id: string };
export type Revision = { workflow_id: string; revision_id: string; graph: Graph_Output };
export type Run = { run_id: string; workflow_id: string; revision_id: string; trigger_id: string; started_at: string; deadline: string; ended_at: string | null; status: "running" | "succeeded" | "partial" | "failed" | "timed_out" | "interrupted" };
export type SaveGraph = { expected_revision_id: string; graph: Graph_Input };
export type Security_Input = { market: "SH" | "SZ"; code: string };
export type Security_Output = { market: "SH" | "SZ"; code: string };
export type SellNode_Input = { kind: "sell"; rule: TradeRule_Input };
export type SellNode_Output = { kind: "sell"; rule: TradeRule_Output };
export type ServiceStatus = { service: "gushi" | "eltdx" | "xiadan" | "calendar" | "scheduler" | "reconciliation"; state: "available" | "limited" | "failed" | "unknown" | "open" | "closed"; checked_at: string | null; reason: string | null };
export type SetNode = { kind: "set"; operation: "union" | "intersection" | "difference"; primary_node_id: string | null };
export type Side = "buy" | "sell";
export type SortNode = { kind: "sort"; method: "single" | "lexicographic" | "weighted"; terms: Array<SortTerm> };
export type SortTerm = { use: FormulaUse; direction: "ascending" | "descending"; weight: number };
export type SourceNode = { kind: "source"; strategy_id: string; wait_until: string | null; poll_seconds?: number };
export type Stamp = { input_id: string; received_at: string; source_time: string | null; trading_date: string; source: string };
export type Strategy = { strategy_id: string; name: string };
export type Subject_Input = Security_Input | PositionKey_Input;
export type Subject_Output = Security_Output | PositionKey_Output;
export type TakeNode = { kind: "take"; count: number };
export type TradeRule_Input = { priority: number; pricing: Pricing_Input; confirmation?: "manual" | "auto"; opening_auction?: boolean; closing_auction?: boolean; pre_submit?: boolean };
export type TradeRule_Output = { priority: number; pricing: Pricing_Output; confirmation?: "manual" | "auto"; opening_auction?: boolean; closing_auction?: boolean; pre_submit?: boolean };
export type Trial = { definition: Definition; use: FormulaUse; subject: Subject_Input };
export type TrialValue = { value: number; use: FormulaUse; inputs: Array<Stamp> };
export type Trigger = { revision_id: string };
export type Unassigned = { account_snapshot_id: string; cash: string; holdings: Array<AccountHolding>; differences: Array<string> };
export type Unit = { unit_id: string; config: UnitConfig; archived: boolean; cash: string; reserved_cash: string; occupied_slots: number; blockers: Array<string> };
export type UnitConfig = { name: string; max_holdings: number; allocation: "equal_batch" | "remaining_slots" };
export type Validation = { valid: true };
export type Window = { start: string; end: string };
export type Workflow = { workflow_id: string; name: string; revision_id: string; paused: boolean; authorized: boolean; archived: boolean };
export const operations = {
  list_strategies: ["GET", "/api/workbench/strategies"],
  node_types: ["GET", "/api/workbench/node-types"],
  list_workflows: ["GET", "/api/workbench/workflows"],
  create_workflow: ["POST", "/api/workbench/workflows"],
  get_workflow: ["GET", "/api/workbench/workflows/{workflow_id}"],
  rename_workflow: ["PATCH", "/api/workbench/workflows/{workflow_id}"],
  copy_workflow: ["POST", "/api/workbench/workflows/{workflow_id}/copy"],
  archive_workflow: ["POST", "/api/workbench/workflows/{workflow_id}/archive"],
  restore_workflow: ["POST", "/api/workbench/workflows/{workflow_id}/restore"],
  pause_workflow: ["POST", "/api/workbench/workflows/{workflow_id}/pause"],
  resume_workflow: ["POST", "/api/workbench/workflows/{workflow_id}/resume"],
  set_authorization: ["PUT", "/api/workbench/workflows/{workflow_id}/authorization"],
  validate_graph: ["POST", "/api/workbench/workflows/{workflow_id}/validate"],
  save_revision: ["POST", "/api/workbench/workflows/{workflow_id}/revisions"],
  get_revision: ["GET", "/api/workbench/workflows/{workflow_id}/revisions/{revision_id}"],
  trigger_run: ["POST", "/api/workbench/workflows/{workflow_id}/runs"],
  list_runs: ["GET", "/api/workbench/workflows/{workflow_id}/runs"],
  get_run: ["GET", "/api/workbench/runs/{run_id}"],
  node_results: ["GET", "/api/workbench/runs/{run_id}/results"],
  rejected_members: ["GET", "/api/workbench/results/{result_id}/rejected-members"],
  result_members: ["GET", "/api/workbench/results/{result_id}/members"],
  formula_snapshot: ["GET", "/api/workbench/snapshots/{snapshot_id}"],
  list_formulas: ["GET", "/api/workbench/formulas"],
  get_formula: ["GET", "/api/workbench/formulas/{formula_id}"],
  save_formula: ["PUT", "/api/workbench/formulas/{formula_id}"],
  validate_formula: ["POST", "/api/workbench/formulas/validate"],
  trial_formula: ["POST", "/api/workbench/formulas/trial"],
  archive_formula: ["POST", "/api/workbench/formulas/{formula_id}/archive"],
  formula_references: ["GET", "/api/workbench/formulas/{formula_id}/references"],
  list_presets: ["GET", "/api/workbench/formulas/{formula_id}/presets"],
  save_preset: ["PUT", "/api/workbench/formulas/{formula_id}/presets/{preset_id}"],
  delete_preset: ["DELETE", "/api/workbench/formulas/{formula_id}/presets/{preset_id}"],
  list_units: ["GET", "/api/workbench/units"],
  create_unit: ["POST", "/api/workbench/units"],
  get_unit: ["GET", "/api/workbench/units/{unit_id}"],
  edit_unit: ["PUT", "/api/workbench/units/{unit_id}"],
  archive_unit: ["POST", "/api/workbench/units/{unit_id}/archive"],
  list_positions: ["GET", "/api/workbench/positions"],
  list_lots: ["GET", "/api/workbench/lots"],
  list_reservations: ["GET", "/api/workbench/reservations"],
  account_snapshot: ["GET", "/api/workbench/account"],
  unassigned_assets: ["GET", "/api/workbench/account/unassigned"],
  get_fee_rule: ["GET", "/api/workbench/account/fee-rule"],
  set_fee_rule: ["PUT", "/api/workbench/account/fee-rule"],
  preview_allocation: ["POST", "/api/workbench/allocations"],
  confirm_allocation: ["POST", "/api/workbench/allocations/{allocation_id}/confirm"],
  list_batches: ["GET", "/api/workbench/batches"],
  get_batch: ["GET", "/api/workbench/batches/{batch_id}"],
  list_plans: ["GET", "/api/workbench/plans"],
  get_plan: ["GET", "/api/workbench/plans/{plan_id}"],
  confirm_plan: ["POST", "/api/workbench/plans/{plan_id}/confirm"],
  list_orders: ["GET", "/api/workbench/orders"],
  get_order: ["GET", "/api/workbench/orders/{order_id}"],
  query_order: ["POST", "/api/workbench/orders/{order_id}/query"],
  cancel_order: ["POST", "/api/workbench/orders/{order_id}/cancel"],
  order_fills: ["GET", "/api/workbench/orders/{order_id}/fills"],
  order_evidence: ["GET", "/api/workbench/orders/{order_id}/evidence"],
  reconcile_order: ["POST", "/api/workbench/orders/{order_id}/evidence"],
  connections: ["GET", "/api/workbench/connections"],
  configure_connection: ["PUT", "/api/workbench/connections/{connection_id}"],
  set_credential: ["PUT", "/api/workbench/connections/{connection_id}/credential"],
  clear_credential: ["DELETE", "/api/workbench/connections/{connection_id}/credential"],
  get_status: ["GET", "/api/workbench/status"],
  refresh_status: ["POST", "/api/workbench/status/refresh"],
  list_backups: ["GET", "/api/workbench/backups"],
  create_backup: ["POST", "/api/workbench/backups"],
  verify_backup: ["POST", "/api/workbench/backups/{backup_id}/verify"],
  restore_backup: ["POST", "/api/workbench/backups/{backup_id}/restore"],
} as const;
export type Bodies = {
  list_strategies: undefined;
  node_types: undefined;
  list_workflows: undefined;
  create_workflow: Name;
  get_workflow: undefined;
  rename_workflow: Name;
  copy_workflow: Name;
  archive_workflow: undefined;
  restore_workflow: undefined;
  pause_workflow: undefined;
  resume_workflow: undefined;
  set_authorization: Permission;
  validate_graph: Graph_Input;
  save_revision: SaveGraph;
  get_revision: undefined;
  trigger_run: Trigger;
  list_runs: undefined;
  get_run: undefined;
  node_results: undefined;
  rejected_members: undefined;
  result_members: undefined;
  formula_snapshot: undefined;
  list_formulas: undefined;
  get_formula: undefined;
  save_formula: Definition;
  validate_formula: Definition;
  trial_formula: Trial;
  archive_formula: undefined;
  formula_references: undefined;
  list_presets: undefined;
  save_preset: Preset;
  delete_preset: undefined;
  list_units: undefined;
  create_unit: UnitConfig;
  get_unit: undefined;
  edit_unit: UnitConfig;
  archive_unit: undefined;
  list_positions: undefined;
  list_lots: undefined;
  list_reservations: undefined;
  account_snapshot: undefined;
  unassigned_assets: undefined;
  get_fee_rule: undefined;
  set_fee_rule: FeeRule_Input;
  preview_allocation: Allocation_Input;
  confirm_allocation: undefined;
  list_batches: undefined;
  get_batch: undefined;
  list_plans: undefined;
  get_plan: undefined;
  confirm_plan: undefined;
  list_orders: undefined;
  get_order: undefined;
  query_order: undefined;
  cancel_order: undefined;
  order_fills: undefined;
  order_evidence: undefined;
  reconcile_order: OrderEvidence_Input;
  connections: undefined;
  configure_connection: ConnectionSettings;
  set_credential: Credential;
  clear_credential: undefined;
  get_status: undefined;
  refresh_status: undefined;
  list_backups: undefined;
  create_backup: undefined;
  verify_backup: undefined;
  restore_backup: RestoreTarget;
};
export type Results = {
  list_strategies: Page_Strategy_;
  node_types: Array<NodeType>;
  list_workflows: Page_Workflow_;
  create_workflow: Workflow;
  get_workflow: Workflow;
  rename_workflow: Workflow;
  copy_workflow: Workflow;
  archive_workflow: Workflow;
  restore_workflow: Workflow;
  pause_workflow: Workflow;
  resume_workflow: Workflow;
  set_authorization: Workflow;
  validate_graph: Validation;
  save_revision: Revision;
  get_revision: Revision;
  trigger_run: Run;
  list_runs: Page_Run_;
  get_run: Run;
  node_results: Page_NodeResult_;
  rejected_members: Page_Member_;
  result_members: Page_Member_;
  formula_snapshot: FormulaSnapshot;
  list_formulas: Page_Definition_;
  get_formula: Definition;
  save_formula: Definition;
  validate_formula: Validation;
  trial_formula: TrialValue;
  archive_formula: Definition;
  formula_references: Page_Reference_;
  list_presets: Page_Preset_;
  save_preset: Preset;
  delete_preset: Preset;
  list_units: Page_Unit_;
  create_unit: Unit;
  get_unit: Unit;
  edit_unit: Unit;
  archive_unit: Unit;
  list_positions: Page_Position_;
  list_lots: Page_Lot_;
  list_reservations: Page_Reservation_;
  account_snapshot: AccountSnapshot;
  unassigned_assets: Unassigned;
  get_fee_rule: FeeRule_Output;
  set_fee_rule: FeeRule_Output;
  preview_allocation: AllocationView;
  confirm_allocation: AllocationView;
  list_batches: Page_Batch_;
  get_batch: Batch;
  list_plans: Page_Plan_;
  get_plan: Plan;
  confirm_plan: Order;
  list_orders: Page_Order_;
  get_order: Order;
  query_order: Order;
  cancel_order: Order;
  order_fills: Page_BookedFill_;
  order_evidence: Page_OrderEvidence_;
  reconcile_order: Order;
  connections: Array<ConnectionView>;
  configure_connection: ConnectionView;
  set_credential: ConnectionView;
  clear_credential: ConnectionView;
  get_status: Array<ServiceStatus>;
  refresh_status: Array<ServiceStatus>;
  list_backups: Page_Backup_;
  create_backup: Backup;
  verify_backup: Backup;
  restore_backup: Restored;
};
export const formSchemas = {
  "Name": {
    "additionalProperties": false,
    "properties": {
      "name": {
        "minLength": 1,
        "type": "string"
      }
    },
    "required": [
      "name"
    ],
    "type": "object"
  },
  "Permission": {
    "additionalProperties": false,
    "properties": {
      "authorized": {
        "type": "boolean"
      }
    },
    "required": [
      "authorized"
    ],
    "type": "object"
  },
  "Graph-Input": {
    "properties": {
      "nodes": {
        "items": {
          "$ref": "#/components/schemas/Node-Input"
        },
        "type": "array"
      },
      "edges": {
        "items": {
          "$ref": "#/components/schemas/Edge"
        },
        "type": "array"
      },
      "windows": {
        "default": [],
        "items": {
          "$ref": "#/components/schemas/Window"
        },
        "type": "array"
      },
      "interval_seconds": {
        "anyOf": [
          {
            "type": "integer"
          },
          {
            "type": "null"
          }
        ],
        "default": null
      },
      "daily_times": {
        "default": [],
        "items": {
          "format": "time",
          "type": "string"
        },
        "type": "array"
      },
      "run_seconds": {
        "default": 300,
        "type": "integer"
      },
      "result_seconds": {
        "default": 60,
        "type": "integer"
      },
      "plan_seconds": {
        "default": 60,
        "type": "integer"
      }
    },
    "required": [
      "nodes",
      "edges"
    ],
    "type": "object"
  },
  "Node-Input": {
    "properties": {
      "node_id": {
        "type": "string"
      },
      "x": {
        "type": "number"
      },
      "y": {
        "type": "number"
      },
      "enabled": {
        "type": "boolean"
      },
      "config": {
        "$ref": "#/components/schemas/NodeConfig-Input"
      }
    },
    "required": [
      "node_id",
      "x",
      "y",
      "enabled",
      "config"
    ],
    "type": "object"
  },
  "NodeConfig-Input": {
    "anyOf": [
      {
        "$ref": "#/components/schemas/SourceNode"
      },
      {
        "$ref": "#/components/schemas/PositionsNode"
      },
      {
        "$ref": "#/components/schemas/FilterNode"
      },
      {
        "$ref": "#/components/schemas/SetNode"
      },
      {
        "$ref": "#/components/schemas/SortNode"
      },
      {
        "$ref": "#/components/schemas/TakeNode"
      },
      {
        "$ref": "#/components/schemas/BuyNode-Input"
      },
      {
        "$ref": "#/components/schemas/SellNode-Input"
      }
    ]
  },
  "SourceNode": {
    "properties": {
      "kind": {
        "const": "source",
        "type": "string"
      },
      "strategy_id": {
        "type": "string"
      },
      "wait_until": {
        "anyOf": [
          {
            "format": "time",
            "type": "string"
          },
          {
            "type": "null"
          }
        ]
      },
      "poll_seconds": {
        "default": 10,
        "type": "integer"
      }
    },
    "required": [
      "kind",
      "strategy_id",
      "wait_until"
    ],
    "type": "object"
  },
  "PositionsNode": {
    "properties": {
      "kind": {
        "const": "positions",
        "type": "string"
      },
      "unit_ids": {
        "items": {
          "type": "string"
        },
        "type": "array"
      }
    },
    "required": [
      "kind",
      "unit_ids"
    ],
    "type": "object"
  },
  "FilterNode": {
    "properties": {
      "kind": {
        "const": "filter",
        "type": "string"
      },
      "conditions": {
        "items": {
          "$ref": "#/components/schemas/Condition"
        },
        "type": "array"
      },
      "combine": {
        "enum": [
          "all",
          "any"
        ],
        "type": "string"
      }
    },
    "required": [
      "kind",
      "conditions",
      "combine"
    ],
    "type": "object"
  },
  "Condition": {
    "properties": {
      "value": {
        "anyOf": [
          {
            "$ref": "#/components/schemas/FormulaUse"
          },
          {
            "enum": [
              "score",
              "rank"
            ],
            "type": "string"
          }
        ]
      },
      "operator": {
        "enum": [
          "eq",
          "ne",
          "gt",
          "ge",
          "lt",
          "le",
          "between"
        ],
        "type": "string"
      },
      "threshold": {
        "type": "number"
      },
      "upper": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "null"
          }
        ],
        "default": null
      }
    },
    "required": [
      "value",
      "operator",
      "threshold"
    ],
    "type": "object"
  },
  "FormulaUse": {
    "properties": {
      "formula_id": {
        "type": "string"
      },
      "output": {
        "type": "string"
      },
      "parameters": {
        "additionalProperties": {
          "type": "number"
        },
        "type": "object"
      },
      "inputs": {
        "$ref": "#/components/schemas/InputSpec"
      }
    },
    "required": [
      "formula_id",
      "output",
      "parameters",
      "inputs"
    ],
    "type": "object"
  },
  "InputSpec": {
    "properties": {
      "period": {
        "enum": [
          "day",
          "1m",
          "5m",
          "15m",
          "30m",
          "60m"
        ],
        "type": "string"
      },
      "adjustment": {
        "enum": [
          "none",
          "forward",
          "backward"
        ],
        "type": "string"
      },
      "include_in_progress": {
        "type": "boolean"
      },
      "window": {
        "type": "integer"
      }
    },
    "required": [
      "period",
      "adjustment",
      "include_in_progress",
      "window"
    ],
    "type": "object"
  },
  "SetNode": {
    "properties": {
      "kind": {
        "const": "set",
        "type": "string"
      },
      "operation": {
        "enum": [
          "union",
          "intersection",
          "difference"
        ],
        "type": "string"
      },
      "primary_node_id": {
        "anyOf": [
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ]
      }
    },
    "required": [
      "kind",
      "operation",
      "primary_node_id"
    ],
    "type": "object"
  },
  "SortNode": {
    "properties": {
      "kind": {
        "const": "sort",
        "type": "string"
      },
      "method": {
        "enum": [
          "single",
          "lexicographic",
          "weighted"
        ],
        "type": "string"
      },
      "terms": {
        "items": {
          "$ref": "#/components/schemas/SortTerm"
        },
        "type": "array"
      }
    },
    "required": [
      "kind",
      "method",
      "terms"
    ],
    "type": "object"
  },
  "SortTerm": {
    "properties": {
      "use": {
        "$ref": "#/components/schemas/FormulaUse"
      },
      "direction": {
        "enum": [
          "ascending",
          "descending"
        ],
        "type": "string"
      },
      "weight": {
        "type": "number"
      }
    },
    "required": [
      "use",
      "direction",
      "weight"
    ],
    "type": "object"
  },
  "TakeNode": {
    "properties": {
      "kind": {
        "const": "take",
        "type": "string"
      },
      "count": {
        "type": "integer"
      }
    },
    "required": [
      "kind",
      "count"
    ],
    "type": "object"
  },
  "BuyNode-Input": {
    "properties": {
      "kind": {
        "const": "buy",
        "type": "string"
      },
      "unit_id": {
        "type": "string"
      },
      "rule": {
        "$ref": "#/components/schemas/TradeRule-Input"
      }
    },
    "required": [
      "kind",
      "unit_id",
      "rule"
    ],
    "type": "object"
  },
  "TradeRule-Input": {
    "properties": {
      "priority": {
        "type": "integer"
      },
      "pricing": {
        "$ref": "#/components/schemas/Pricing-Input"
      },
      "confirmation": {
        "default": "manual",
        "enum": [
          "manual",
          "auto"
        ],
        "type": "string"
      },
      "opening_auction": {
        "default": false,
        "type": "boolean"
      },
      "closing_auction": {
        "default": false,
        "type": "boolean"
      },
      "pre_submit": {
        "default": false,
        "type": "boolean"
      }
    },
    "required": [
      "priority",
      "pricing"
    ],
    "type": "object"
  },
  "Pricing-Input": {
    "properties": {
      "mode": {
        "enum": [
          "bid",
          "ask",
          "fixed",
          "previous_close",
          "open",
          "upper_limit",
          "lower_limit"
        ],
        "type": "string"
      },
      "rank": {
        "anyOf": [
          {
            "type": "integer"
          },
          {
            "type": "null"
          }
        ],
        "default": null
      },
      "price": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ],
        "default": null
      },
      "offset_pct": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          }
        ],
        "default": "0"
      }
    },
    "required": [
      "mode"
    ],
    "type": "object"
  },
  "SellNode-Input": {
    "properties": {
      "kind": {
        "const": "sell",
        "type": "string"
      },
      "rule": {
        "$ref": "#/components/schemas/TradeRule-Input"
      }
    },
    "required": [
      "kind",
      "rule"
    ],
    "type": "object"
  },
  "Edge": {
    "properties": {
      "edge_id": {
        "type": "string"
      },
      "source_node_id": {
        "type": "string"
      },
      "target_node_id": {
        "type": "string"
      }
    },
    "required": [
      "edge_id",
      "source_node_id",
      "target_node_id"
    ],
    "type": "object"
  },
  "Window": {
    "properties": {
      "start": {
        "format": "time",
        "type": "string"
      },
      "end": {
        "format": "time",
        "type": "string"
      }
    },
    "required": [
      "start",
      "end"
    ],
    "type": "object"
  },
  "SaveGraph": {
    "properties": {
      "expected_revision_id": {
        "type": "string"
      },
      "graph": {
        "$ref": "#/components/schemas/Graph-Input"
      }
    },
    "required": [
      "expected_revision_id",
      "graph"
    ],
    "type": "object"
  },
  "Trigger": {
    "additionalProperties": false,
    "properties": {
      "revision_id": {
        "type": "string"
      }
    },
    "required": [
      "revision_id"
    ],
    "type": "object"
  },
  "Definition": {
    "properties": {
      "formula_id": {
        "type": "string"
      },
      "name": {
        "type": "string"
      },
      "text": {
        "type": "string"
      },
      "parameters": {
        "items": {
          "$ref": "#/components/schemas/Parameter"
        },
        "type": "array"
      },
      "outputs": {
        "items": {
          "$ref": "#/components/schemas/Output"
        },
        "type": "array"
      },
      "archived": {
        "default": false,
        "type": "boolean"
      }
    },
    "required": [
      "formula_id",
      "name",
      "text",
      "parameters",
      "outputs"
    ],
    "type": "object"
  },
  "Parameter": {
    "properties": {
      "name": {
        "type": "string"
      },
      "kind": {
        "enum": [
          "integer",
          "number"
        ],
        "type": "string"
      },
      "default": {
        "type": "number"
      },
      "minimum": {
        "type": "number"
      },
      "maximum": {
        "type": "number"
      }
    },
    "required": [
      "name",
      "kind",
      "default",
      "minimum",
      "maximum"
    ],
    "type": "object"
  },
  "Output": {
    "properties": {
      "name": {
        "type": "string"
      },
      "kind": {
        "enum": [
          "number",
          "signal"
        ],
        "type": "string"
      }
    },
    "required": [
      "name",
      "kind"
    ],
    "type": "object"
  },
  "Trial": {
    "additionalProperties": false,
    "properties": {
      "definition": {
        "$ref": "#/components/schemas/Definition"
      },
      "use": {
        "$ref": "#/components/schemas/FormulaUse"
      },
      "subject": {
        "$ref": "#/components/schemas/Subject-Input"
      }
    },
    "required": [
      "definition",
      "use",
      "subject"
    ],
    "type": "object"
  },
  "Subject-Input": {
    "anyOf": [
      {
        "$ref": "#/components/schemas/Security-Input"
      },
      {
        "$ref": "#/components/schemas/PositionKey-Input"
      }
    ]
  },
  "Security-Input": {
    "additionalProperties": false,
    "properties": {
      "market": {
        "enum": [
          "SH",
          "SZ"
        ],
        "type": "string"
      },
      "code": {
        "type": "string"
      }
    },
    "required": [
      "market",
      "code"
    ],
    "type": "object"
  },
  "PositionKey-Input": {
    "additionalProperties": false,
    "properties": {
      "unit_id": {
        "type": "string"
      },
      "security": {
        "$ref": "#/components/schemas/Security-Input"
      }
    },
    "required": [
      "unit_id",
      "security"
    ],
    "type": "object"
  },
  "Preset": {
    "additionalProperties": false,
    "properties": {
      "preset_id": {
        "type": "string"
      },
      "formula_id": {
        "type": "string"
      },
      "name": {
        "type": "string"
      },
      "parameters": {
        "additionalProperties": {
          "type": "number"
        },
        "type": "object"
      }
    },
    "required": [
      "preset_id",
      "formula_id",
      "name",
      "parameters"
    ],
    "type": "object"
  },
  "UnitConfig": {
    "properties": {
      "name": {
        "type": "string"
      },
      "max_holdings": {
        "type": "integer"
      },
      "allocation": {
        "enum": [
          "equal_batch",
          "remaining_slots"
        ],
        "type": "string"
      }
    },
    "required": [
      "name",
      "max_holdings",
      "allocation"
    ],
    "type": "object"
  },
  "FeeRule-Input": {
    "properties": {
      "commission_rate": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          }
        ]
      },
      "minimum_commission": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          }
        ]
      },
      "buy_tax_rate": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          }
        ]
      },
      "sell_tax_rate": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          }
        ]
      }
    },
    "required": [
      "commission_rate",
      "minimum_commission",
      "buy_tax_rate",
      "sell_tax_rate"
    ],
    "type": "object"
  },
  "Allocation-Input": {
    "additionalProperties": false,
    "properties": {
      "unit_id": {
        "type": "string"
      },
      "account_snapshot_id": {
        "type": "string"
      },
      "cash": {
        "anyOf": [
          {
            "minimum": 0,
            "type": "number"
          },
          {
            "type": "string"
          }
        ]
      },
      "lots": {
        "items": {
          "$ref": "#/components/schemas/AllocateLot-Input"
        },
        "type": "array"
      }
    },
    "required": [
      "unit_id",
      "account_snapshot_id",
      "cash",
      "lots"
    ],
    "type": "object"
  },
  "AllocateLot-Input": {
    "additionalProperties": false,
    "properties": {
      "security": {
        "$ref": "#/components/schemas/Security-Input"
      },
      "shares": {
        "exclusiveMinimum": 0,
        "type": "integer"
      },
      "bought": {
        "format": "date",
        "type": "string"
      },
      "amount": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          }
        ]
      },
      "fee": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          }
        ]
      }
    },
    "required": [
      "security",
      "shares",
      "bought",
      "amount",
      "fee"
    ],
    "type": "object"
  },
  "OrderEvidence-Input": {
    "properties": {
      "evidence_id": {
        "type": "string"
      },
      "order_id": {
        "type": "string"
      },
      "external_order_id": {
        "anyOf": [
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ]
      },
      "observed_at": {
        "format": "date-time",
        "type": "string"
      },
      "trading_date": {
        "format": "date",
        "type": "string"
      },
      "source_reference": {
        "type": "string"
      },
      "fact": {
        "enum": [
          "not_sent",
          "terminal_received",
          "accepted",
          "rejected",
          "filled",
          "remainder_cancelled",
          "unknown"
        ],
        "type": "string"
      },
      "cumulative_shares": {
        "anyOf": [
          {
            "type": "integer"
          },
          {
            "type": "null"
          }
        ]
      },
      "cancelled_shares": {
        "anyOf": [
          {
            "type": "integer"
          },
          {
            "type": "null"
          }
        ]
      },
      "fills": {
        "items": {
          "$ref": "#/components/schemas/Fill-Input"
        },
        "type": "array"
      },
      "cumulative_amount": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          },
          {
            "type": "null"
          }
        ],
        "default": null
      }
    },
    "required": [
      "evidence_id",
      "order_id",
      "external_order_id",
      "observed_at",
      "trading_date",
      "source_reference",
      "fact",
      "cumulative_shares",
      "cancelled_shares",
      "fills"
    ],
    "type": "object"
  },
  "Fill-Input": {
    "properties": {
      "fill_id": {
        "type": "string"
      },
      "order_id": {
        "type": "string"
      },
      "external_order_id": {
        "type": "string"
      },
      "trading_date": {
        "format": "date",
        "type": "string"
      },
      "shares": {
        "type": "integer"
      },
      "amount": {
        "anyOf": [
          {
            "type": "number"
          },
          {
            "type": "string"
          }
        ]
      }
    },
    "required": [
      "fill_id",
      "order_id",
      "external_order_id",
      "trading_date",
      "shares",
      "amount"
    ],
    "type": "object"
  },
  "ConnectionSettings": {
    "additionalProperties": false,
    "properties": {
      "endpoint": {
        "type": "string"
      }
    },
    "required": [
      "endpoint"
    ],
    "type": "object"
  },
  "Credential": {
    "additionalProperties": false,
    "properties": {
      "secret": {
        "format": "password",
        "type": "string",
        "writeOnly": true
      }
    },
    "required": [
      "secret"
    ],
    "type": "object"
  },
  "RestoreTarget": {
    "additionalProperties": false,
    "properties": {
      "directory": {
        "type": "string"
      }
    },
    "required": [
      "directory"
    ],
    "type": "object"
  }
};
