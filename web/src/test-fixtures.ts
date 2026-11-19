import type {
  Candidate,
  CandidateScreening,
  FactorDefinition,
  FactorExplanation,
  FactorLibrary,
  OpeningField,
  PoolDetail,
  PoolListing,
} from "./api";

const TRADING_DATE = "2026-11-18";
const FETCHED_AT = "2026-11-18T01:25:12+00:00";

const FACTOR_NAMES: Record<string, string> = {
  volume_ratio: "昨日成交量相对前 N 日均量",
  yesterday_change: "昨日涨幅",
  opening_change: "开盘涨幅",
};

export const volumeDefinition: FactorDefinition = {
  factor_id: "volume_ratio",
  name: "昨日成交量相对前 N 日均量",
  custom: false,
  parameters: {
    properties: {
      period: { type: "integer", title: "交易日数" },
      threshold: { type: "number", title: "阈值" },
    },
    required: ["period", "threshold"],
  },
};

function opening(value: number): OpeningField {
  return {
    value,
    trading_date: TRADING_DATE,
    source: "eltdx",
    fetched_at: FETCHED_AT,
    validity: "valid",
    unit: "%",
    reference: "演示行情",
    message: "",
  };
}

export function candidate(code: string, name: string, index: number, rise = 3.82): Candidate {
  return {
    stock_code: code,
    stock_name: name,
    source_order: index,
    source: "auction_long",
    trading_date: TRADING_DATE,
    fetched_at: FETCHED_AT,
    identity_validity: "valid",
    open_price: opening(10),
    open_rise: opening(rise),
    sort_block_reason: null,
    trade_block_reason: "",
  };
}

export function explanation(
  factorId: string,
  status: string,
  value: string | null,
  extra: Partial<FactorExplanation> = {},
): FactorExplanation {
  return {
    factor_id: factorId,
    name: FACTOR_NAMES[factorId] ?? factorId,
    parameters: { threshold: "1.8" },
    value,
    condition: "",
    step: factorId,
    basis: "",
    status,
    reason: status === "passed" ? "满足条件。" : status === "rejected" ? "不满足筛选条件。" : "",
    input_dates: [TRADING_DATE],
    sources: ["eltdx"],
    fetched_at: [FETCHED_AT],
    ...extra,
  };
}

const passed: CandidateScreening = {
  stock_code: "002371",
  status: "passed",
  reason: "满足筛选条件。",
  score: "3.82",
  rank: 1,
  factors: [
    explanation("volume_ratio", "passed", "2.41", { condition: "指标 ≥ 1.8 倍" }),
    explanation("opening_change", "passed", "3.82", { condition: "指标 ≤ 5.0%", step: "开盘涨幅排序" }),
  ],
};

const rejected: CandidateScreening = {
  stock_code: "600584",
  status: "rejected",
  reason: "不满足筛选条件。",
  score: null,
  rank: null,
  factors: [
    explanation("volume_ratio", "passed", "2.31", { condition: "指标 ≥ 1.8 倍" }),
    explanation("yesterday_change", "rejected", "9.21", { condition: "指标 ≤ 8.0%" }),
    explanation("opening_change", "not_run", null, { condition: "指标 ≤ 5.0%", reason: "前置条件已淘汰。" }),
  ],
};

const missing: CandidateScreening = {
  stock_code: "688981",
  status: "uncomputable",
  reason: "筛选所需指标不可计算。",
  score: null,
  rank: null,
  factors: [
    explanation("volume_ratio", "passed", "1.90", { condition: "指标 ≥ 1.8 倍" }),
    explanation("yesterday_change", "passed", "4.12", { condition: "指标 ≤ 8.0%" }),
    explanation("opening_change", "uncomputable", null, {
      condition: "指标 ≤ 5.0%",
      reason: "统一开盘证据未取得，后续步骤未运行。",
    }),
  ],
};

export const screeningResults: CandidateScreening[] = [passed, rejected, missing];

export const pool: PoolDetail = {
  pool_id: "pool-1",
  configuration: {
    name: "半导体早盘",
    source: "auction_long",
    processing_order: 1,
    polling_enabled: false,
    polling_start: "09:25",
    polling_end: "15:00",
    polling_interval_seconds: 30,
    sort: "open_rise_desc",
    factors: [{ factor_id: "volume_ratio", enabled: true, parameters: { period: "5", threshold: "1.8" } }],
    selection_plan: "configured",
    combinations: null,
  },
  version: 7,
  saved_at: FETCHED_AT,
  effective_from: TRADING_DATE,
  stale: false,
  last_success: FETCHED_AT,
  last_attempt: FETCHED_AT,
  error_code: null,
  message: "",
  batch: {
    batch_id: "batch-demo-1",
    trading_date: TRADING_DATE,
    requested_date: TRADING_DATE,
    source: "auction_long",
    configuration_version: 7,
    fetched_at: FETCHED_AT,
    date_validation: "valid",
    candidates: [
      candidate("002371", "北方华创", 0, 3.82),
      candidate("600584", "长电科技", 1, 9.21),
      candidate("688981", "中芯国际", 2, 0),
    ],
  },
  tasks: [],
  screening: {
    operation_id: "op-demo-1",
    batch_id: "batch-demo-1",
    trading_date: TRADING_DATE,
    configuration_version: 7,
    created_at: FETCHED_AT,
    ordered: ["002371"],
    selection: { plan_id: "configured", version: "1", rules: [] },
    results: screeningResults,
  },
};

export function listing(value: PoolDetail = pool): PoolListing {
  return {
    pools: [value],
    sources: [{ key: "auction_long", name: "竞价长龙" }],
    factors: [volumeDefinition],
    factor_failures: [],
    selection_plans: [{ plan_id: "configured", version: "1", name: "按当前筛选配置" }],
  };
}

export function library(): FactorLibrary {
  return {
    factors: [volumeDefinition],
    factor_failures: [],
    selection_plans: [{ plan_id: "configured", version: "1", name: "按当前筛选配置" }],
    presets: [
      {
        preset_id: "preset-standard",
        name: "标准",
        factor_id: "volume_ratio",
        parameters: { period: "5", threshold: "1.8" },
        note: "早盘常用量比条件",
        updated_at: FETCHED_AT,
        usage: [{ pool_id: "pool-1", pool_name: "半导体早盘", combination_id: null }],
      },
    ],
    preset_error: "",
  };
}

export const overview = {
  automation: { buy: false, sell: false },
  configuration_version: 7,
  recent_tasks: [],
  trading_pauses: [],
};
