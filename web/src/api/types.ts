import type { components } from "./schema";

type Schemas = components["schemas"];

export type Workflow = Schemas["Workflow"];
export type Revision = Schemas["Revision"];
export type Graph = Schemas["Graph-Output"];
export type GraphInput = Schemas["Graph-Input"];
export type GraphNode = Schemas["Node-Output"];
export type GraphNodeInput = Schemas["Node-Input"];
export type NodeConfig = Schemas["NodeConfig-Output"];
export type NodeConfigInput = Schemas["NodeConfig-Input"];
export type SourceNode = Schemas["SourceNode"];
export type PositionsNode = Schemas["PositionsNode"];
export type FilterNode = Schemas["FilterNode"];
export type SetNode = Schemas["SetNode"];
export type SortNode = Schemas["SortNode"];
export type TakeNode = Schemas["TakeNode"];
export type BuyNode = Schemas["BuyNode-Output"];
export type SellNode = Schemas["SellNode-Output"];
export type BuyNodeInput = Schemas["BuyNode-Input"];
export type SellNodeInput = Schemas["SellNode-Input"];
export type SortTerm = Schemas["SortTerm"];
export type Condition = Schemas["Condition"];
export type TradeRule = Schemas["TradeRule-Output"];
export type TradeRuleInput = Schemas["TradeRule-Input"];
export type Pricing = Schemas["Pricing-Output"];
export type PricingInput = Schemas["Pricing-Input"];
export type NodeResult = Schemas["NodeResult"];
export type Run = Schemas["Run"];
export type Member = Schemas["Member"];
export type NodeType = Schemas["NodeType"];
export type FormulaDefinition = Schemas["Definition"];
export type FormulaUse = Schemas["FormulaUse"];
export type FormulaSnapshot = Schemas["FormulaSnapshot"];
export type TrialValue = Schemas["TrialValue"];
export type FormulaReference = Schemas["Reference"];
export type FormulaPreset = Schemas["Preset"];
export type InputSpec = Schemas["InputSpec"];
export type FormulaParameter = Schemas["Parameter"];
export type FormulaOutput = Schemas["Output"];
export type Unit = Schemas["Unit"];
export type UnitConfig = Schemas["UnitConfig"];
export type Position = Schemas["Position"];
export type Lot = Schemas["Lot"];
export type Reservation = Schemas["Reservation"];
export type AccountSnapshot = Schemas["AccountSnapshot"];
export type AccountHolding = Schemas["AccountHolding"];
export type FeeRule = Schemas["FeeRule-Output"];
export type FeeRuleInput = Schemas["FeeRule-Input"];
export type UnassignedAssets = Schemas["Unassigned"];
export type Allocation = Schemas["Allocation-Input"];
export type AllocationView = Schemas["AllocationView"];
export type Batch = Schemas["Batch"];
export type Plan = Schemas["Plan"];
export type Order = Schemas["Order"];
export type BookedFill = Schemas["BookedFill"];
export type OrderEvidence = Schemas["OrderEvidence-Output"];
export type OrderEvidenceInput = Schemas["OrderEvidence-Input"];
export type Strategy = Schemas["Strategy"];
export type ConnectionView = Schemas["ConnectionView"];
export type ConnectionId = ConnectionView["connection_id"];
export type ServiceStatus = Schemas["ServiceStatus"];
export type ServiceName = ServiceStatus["service"];
export type Backup = Schemas["Backup"];
export type Restored = Schemas["Restored"];
export type Problem = Schemas["Problem"];
export type ProblemCode = Problem["code"];
export type Security = Schemas["Security-Output"];
export type PositionKey = Schemas["PositionKey-Output"];
export type Subject = Schemas["Subject-Output"];
export type Side = Schemas["Side"];
export type TradeValue = FormulaUse | "score" | "rank";

export type Page<T> = {
  items: T[];
  total: number;
  refreshed_at: string;
};

export type PageParams = {
  offset?: number;
  limit?: number;
};

export type NodeKind = NodeConfig["kind"];

export const NODE_KIND_LABELS: Record<NodeKind, string> = {
  source: "来源",
  positions: "持仓",
  filter: "过滤",
  set: "集合",
  sort: "排序",
  take: "截取",
  buy: "买入",
  sell: "卖出",
};

export const SIDES: Record<Side, string> = { buy: "买入", sell: "卖出" };

export const RUN_STATUS_LABELS: Record<Run["status"], string> = {
  running: "运行中",
  succeeded: "已完成",
  partial: "部分完成",
  failed: "失败",
  timed_out: "超时",
  interrupted: "已中断",
};

export const RESULT_STATUS_LABELS: Record<NodeResult["status"], string> = {
  waiting: "等待",
  running: "运行中",
  succeeded: "计算完成",
  disabled: "已停用",
  read_failed: "读取失败",
  not_computable: "不可计算",
  blocked: "被阻断",
  timed_out: "超时",
  expired: "已过期",
  interrupted: "已中断",
  failed: "失败",
};

export const PLAN_STATUS_LABELS: Record<Plan["status"], string> = {
  pending: "待确认",
  authorized: "已授权",
  invalid: "已失效",
  submitted: "已提交",
};

export const SEND_STATE_LABELS: Record<Order["send_state"], string> = {
  not_sent: "未发送",
  possibly_sent: "可能已发送",
  terminal_received: "终端已接收",
};

export const ACCEPTANCE_LABELS: Record<Order["acceptance"], string> = {
  unknown: "受理未知",
  accepted: "已受理",
  rejected: "已拒绝",
};

export const TERMINATION_LABELS: Record<Order["termination"], string> = {
  unknown: "未知",
  open: "挂单中",
  filled: "已成交",
  remainder_cancelled: "余量已撤",
  rejected: "已拒绝",
  not_sent: "未发送",
};

export const CANCEL_LABELS: Record<Order["cancel_state"], string> = {
  none: "未申请",
  requested: "已申请",
  unknown: "撤单未知",
  confirmed: "已撤",
  rejected: "撤单被拒",
};

export const RECONCILIATION_LABELS: Record<Order["reconciliation"], string> = {
  tracking: "跟踪中",
  needs_evidence: "待补证据",
  reconciled: "已核对",
};

export const EVIDENCE_FACT_LABELS: Record<OrderEvidence["fact"], string> = {
  not_sent: "未发送",
  terminal_received: "终端已接收",
  accepted: "已受理",
  rejected: "已拒绝",
  filled: "已成交",
  remainder_cancelled: "余量已撤",
  unknown: "结果未知",
};

export const SERVICE_LABELS: Record<ServiceName, string> = {
  gushi: "来源",
  eltdx: "行情",
  terminal: "终端",
  calendar: "日历",
  scheduler: "调度",
  reconciliation: "核对",
};

export const SERVICE_STATE_LABELS: Record<ServiceStatus["state"], string> = {
  available: "可用",
  limited: "受限",
  failed: "失败",
  unknown: "未知",
  open: "开市",
  closed: "休市",
};

export const CONNECTION_LABELS: Record<ConnectionId, string> = {
  gushi: "gushi 选股来源",
  eltdx: "eltdx 行情",
  xiadan: "xiadan 交易终端",
};

export const PERIOD_LABELS: Record<InputSpec["period"], string> = {
  day: "日线",
  "1m": "1 分钟",
  "5m": "5 分钟",
  "15m": "15 分钟",
  "30m": "30 分钟",
  "60m": "60 分钟",
};

export const ADJUSTMENT_LABELS: Record<InputSpec["adjustment"], string> = {
  none: "不复权",
  forward: "前复权",
  backward: "后复权",
};

export const OPERATOR_LABELS: Record<Condition["operator"], string> = {
  eq: "=",
  ne: "≠",
  gt: ">",
  ge: "≥",
  lt: "<",
  le: "≤",
  between: "区间",
};

export const PRICING_LABELS: Record<Pricing["mode"], string> = {
  bid: "买一至买五",
  ask: "卖一至卖五",
  fixed: "指定价格",
  previous_close: "有效昨收",
  open: "开盘价",
  upper_limit: "涨停价",
  lower_limit: "跌停价",
};

export function isSecurity(subject: Subject): subject is Security {
  return "code" in subject;
}

export function isNodeResultSucceeded(result: NodeResult): boolean {
  return result.status === "succeeded";
}

export function isTerminalPlan(plan: Plan): boolean {
  return plan.status === "invalid" || plan.status === "submitted";
}

export function isOpenOrder(order: Order): boolean {
  return order.termination === "open" || order.termination === "unknown";
}
