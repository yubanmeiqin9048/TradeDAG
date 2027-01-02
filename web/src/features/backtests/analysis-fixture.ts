import type { BacktestScopePerformance } from "@/shared/api/resources";

const stats = {
  count: 0,
  win_count: 0,
  loss_count: 0,
  flat_count: 0,
  realized_pnl: "0.00",
  max_win_streak: 0,
  max_loss_streak: 0,
  current_streak: 0,
  avg_holding_days: null,
  avg_win_holding_days: null,
  avg_loss_holding_days: null,
};

export const scopeAnalysis = {
  analysis: {
    orders: stats,
    fills: { ...stats },
    position_cycles: { stats: { ...stats }, closed: [], holding: [] },
    fees: { total_fees: "0.00", total_turnover: "0.00" },
    execution: {
      submitted_order_count: 0,
      any_filled_order_count: 0,
      fully_filled_count: 0,
      partial_count: 0,
      unfilled_count: 0,
    },
    distributions: {
      return_buckets: [],
      holding_days_buckets: [],
      session_buckets: [],
      weekday_buckets: [],
      monthly_pnl: [],
    },
    asset_fees: [],
    execution_by_security: [],
    execution_by_asset: {},
    impediments: [],
    sessions: [],
    nodes: [],
    average_position: null,
    maximum_position: null,
    cash_days: 0,
    unsettled_ratio: null,
  },
  risk: {
    monthly_returns: [],
    yearly_returns: [],
    complete_months: 0,
    positive_months: 0,
    monthly_win_rate: null,
    worst_month: null,
    drawdowns: [],
    rolling: [],
    rolling_short: [],
    annualized_volatility: null,
    downside_volatility: null,
    worst_day_date: null,
    worst_day_return: null,
    worst_day_pnl: null,
  },
} satisfies Pick<BacktestScopePerformance, "risk" | "analysis">;

export const dailyAnalysis = {
  cash_flow: { opening_cash: "100000.00", purchases: "0", sales: "0", dividends: "0", difference: "0" },
  exposure: {
    position_ratio: "0",
    largest_ratio: "0",
    top_three_ratio: "0",
    restricted_value: "0",
    restricted_stocks: 0,
    restricted_etfs: 0,
    base_position_limit: null,
    position_limit: null,
  },
} satisfies Pick<BacktestScopePerformance["equity_curve"][number], "cash_flow" | "exposure">;
