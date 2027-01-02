import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import type { BacktestScopePerformance } from "@/shared/api/resources";

import { BacktestTradesView } from "./analysis";
import { scopeAnalysis } from "./analysis-fixture";

const closed = {
  position: { unit_id: "a", security: { market: "SH", code: "518880", name: "黄金ETF" } },
  unit_name: "单元甲",
  opened_at: "2026-03-06T10:00:00+08:00",
  closed_at: "2026-03-10T14:00:00+08:00",
  held_days: 2,
  bought_shares: 200,
  sold_shares: 220,
  added_shares: 20,
  remaining_shares: 0,
  buy_fees: "10.00",
  sell_fees: "10.00",
  dividends: "20.00",
  net_pnl: "20.00",
  return_rate: "0.009479",
  open_run_id: "run-open-1",
  open_node_id: "node-buy-1",
  close_run_id: "run-close-1",
  close_node_id: "node-sell-1",
} as const;

const scope: BacktestScopePerformance = {
  ...scopeAnalysis,
  scope_id: "portfolio",
  name: "组合汇总",
  initial_capital: "10000",
  ending_cash: "9020",
  ending_market_value: "1000",
  ending_equity: "10020",
  ending_nav: "1.002",
  order_count: 5,
  fill_count: 6,
  cancelled_order_count: 0,
  dividend_count: 1,
  equity_curve: [],
  holdings: [],
  unsettled_holdings: [],
  metrics: {
    total_return: "0.002",
    cagr: null,
    max_drawdown: "0",
    benchmark_total_return: null,
    excess_return: null,
    active_trading_days: 4,
    positive_trading_days: 1,
    closed_trade_count: 2,
    win_trade_count: 1,
    loss_trade_count: 1,
    annualized_turnover: "0",
    total_fees: "27.5",
    commission_fees: "25",
    stamp_tax_fees: "2.4",
    transfer_fees: "0.1",
    total_cash_dividend: "20",
  },
  analysis: {
    ...scopeAnalysis.analysis,
    orders: {
      ...scopeAnalysis.analysis.orders,
      count: 2,
      win_count: 1,
      loss_count: 1,
      win_rate: "0.5",
      avg_win_holding_days: "3.50",
      avg_loss_holding_days: "1.25",
    },
    position_cycles: {
      stats: {
        ...scopeAnalysis.analysis.orders,
        count: 1,
        win_count: 1,
        win_rate: "1",
        realized_pnl: "20",
        avg_win_holding_days: "2.00",
        avg_loss_holding_days: null,
      },
      closed: [closed],
      holding: [{
        ...closed,
        opened_at: "2026-03-10T14:05:00+08:00",
        closed_at: null,
        held_days: 1,
        remaining_shares: 100,
        bought_shares: 100,
        sold_shares: 0,
        added_shares: 0,
        buy_fees: "5.00",
        sell_fees: "0",
        dividends: "0",
        net_pnl: "0",
        return_rate: null,
        open_run_id: "run-open-2",
        open_node_id: "node-buy-2",
        close_run_id: null,
        close_node_id: null,
      }],
    },
    fees: { total_fees: "27.5", total_turnover: "14220", fee_turnover_bps: "19.34", min_commission_ratio: "0.8" },
    asset_fees: [
      {
        asset: "stock", commission: "5", stamp_tax: "2.4", transfer: "0.1",
        fees: { total_fees: "7.5", total_turnover: "10000", fee_turnover_bps: "7.50", min_commission_ratio: "0.5" },
      },
      {
        asset: "etf", commission: "20", stamp_tax: "0", transfer: "0",
        fees: { total_fees: "20", total_turnover: "4220", fee_turnover_bps: "47.39", min_commission_ratio: "1" },
      },
    ],
  },
};

it("交易统计原位查看已结束和持有中周期，显示各品种的每万元费用与最低佣金触发率", () => {
  render(<BacktestTradesView scope={scope} selectedDate={null} onSelectDay={vi.fn()} />);
  expect(screen.getByRole("row", { name: /完整周期/ })).toHaveTextContent("100.00%");
  const fees = within(screen.getByRole("table", { name: /品种费用/ }));
  expect(fees.getByRole("columnheader", { name: "每万元费用" })).toBeInTheDocument();
  expect(fees.getByRole("columnheader", { name: "最低佣金触发率" })).toBeInTheDocument();
  const feeRates = (name: RegExp) => within(fees.getByRole("row", { name }))
    .getAllByRole("cell").slice(-2).map((cell) => cell.textContent);
  expect(feeRates(/普通股票/)).toEqual(["7.50", "50.00%"]);
  expect(feeRates(/场内 ETF/)).toEqual(["47.39", "100.00%"]);
  expect(feeRates(/合计/)).toEqual(["19.34", "80.00%"]);

  fireEvent.click(screen.getByRole("button", { name: "持仓周期" }));
  const finished = within(screen.getByRole("table", { name: "持仓周期" }));
  expect(finished.getByText("单元甲")).toBeInTheDocument();
  expect(finished.getByText("SH518880")).toBeInTheDocument();
  expect(finished.getByTitle("2026-03-10 14:00:00")).toHaveTextContent("26-03-10 14:00:00");
  expect(finished.getByText("2 日")).toBeInTheDocument();
  expect(finished.getByText("+20.00")).toBeInTheDocument();
  expect(finished.getByText("+0.95%")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "持有中 1" }));
  const active = within(screen.getByRole("table", { name: "持仓周期" }));
  expect(active.getByTitle("2026-03-10 14:05:00")).toHaveTextContent("26-03-10 14:05:00");
  expect(active.getByText("持有中")).toBeInTheDocument();
  expect(active.getByText("100")).toBeInTheDocument();
  expect(active.getByText("—")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "平仓分布" }));
  expect(screen.getByText(/FIFO 匹配批次 ·/)).toBeInTheDocument();
});

it("卖出平仓统计展示盈亏均持有交易日数，持仓周期支持点击证券下钻成交与点击开平仓时刻追溯轮次", () => {
  const onOpenCycleFills = vi.fn();
  const onOpenRunTrace = vi.fn();
  render(
    <BacktestTradesView
      scope={scope}
      selectedDate={null}
      onSelectDay={vi.fn()}
      onOpenCycleFills={onOpenCycleFills}
      onOpenRunTrace={onOpenRunTrace}
    />,
  );

  const statsTable = within(screen.getByRole("table", { name: "卖出平仓统计" }));
  expect(statsTable.getByRole("columnheader", { name: "均持有日（盈/亏）" })).toBeInTheDocument();
  expect(statsTable.getByRole("row", { name: /卖出原单/ })).toHaveTextContent("3.50 / 1.25");
  expect(statsTable.getByRole("row", { name: /逐笔成交/ })).toHaveTextContent("—");
  expect(statsTable.getByRole("row", { name: /完整周期/ })).toHaveTextContent("2.00 / —");

  fireEvent.click(screen.getByRole("button", { name: "持仓周期" }));
  const finished = within(screen.getByRole("table", { name: "持仓周期" }));
  fireEvent.click(finished.getByRole("button", { name: "SH518880" }));
  expect(onOpenCycleFills).toHaveBeenCalledWith({
    unitId: "a",
    symbol: "SH.518880",
    startDate: "2026-03-06",
    endDate: "2026-03-10",
  });

  fireEvent.click(finished.getByRole("button", { name: /追溯开仓轮次 2026-03-06 10:00:00/ }));
  expect(onOpenRunTrace).toHaveBeenCalledWith("run-open-1", "node-buy-1", "SH518880");

  fireEvent.click(finished.getByRole("button", { name: /追溯清仓轮次 2026-03-10 14:00:00/ }));
  expect(onOpenRunTrace).toHaveBeenCalledWith("run-close-1", "node-sell-1", "SH518880");

  fireEvent.click(screen.getByRole("button", { name: "持有中 1" }));
  const active = within(screen.getByRole("table", { name: "持仓周期" }));
  fireEvent.click(active.getByRole("button", { name: "SH518880" }));
  expect(onOpenCycleFills).toHaveBeenLastCalledWith({
    unitId: "a",
    symbol: "SH.518880",
    startDate: "2026-03-10",
    endDate: null,
  });
  fireEvent.click(active.getByRole("button", { name: /追溯开仓轮次 2026-03-10 14:05:00/ }));
  expect(onOpenRunTrace).toHaveBeenLastCalledWith("run-open-2", "node-buy-2", "SH518880");
});
