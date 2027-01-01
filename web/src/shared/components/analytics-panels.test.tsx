import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { CalendarHeatmapPanel, DistributionPanel, ExecutionFunnelPanel } from "./analytics-panels";

afterEach(cleanup);

it("总盈亏日历区分现金金额、持平与缺失，并将交易日交给外层联动筛选", () => {
  const onSelectDate = vi.fn();
  render(
    <CalendarHeatmapPanel
      mode="total"
      data={[
        { trading_date: "2026-12-31", daily_pnl: "-105.55" },
        { trading_date: "2027-01-04", daily_pnl: "0.00" },
        { trading_date: "2027-01-05", daily_pnl: null },
        { trading_date: "2027-01-06", daily_pnl: "1000.05" },
      ]}
      selectedDate="2027-01-04"
      onSelectDate={onSelectDate}
    />,
  );

  const flat = screen.getByRole("button", { name: "2027-01-04 · 每日总盈亏 0.00 元", pressed: true });
  expect(flat).toHaveTextContent("0.00");
  expect(screen.getByRole("button", { name: "2027-01-05 · 每日总盈亏 缺失" })).toHaveTextContent("缺失");
  expect(screen.getByRole("button", { name: "2026-12-31 · 每日总盈亏 -105.55 元" })).toHaveClass("text-loss-fg");
  const gain = screen.getByRole("button", { name: "2027-01-06 · 每日总盈亏 +1,000.05 元", pressed: false });
  expect(gain).toHaveClass("text-gain-fg");
  fireEvent.click(gain);
  expect(onSelectDate).toHaveBeenCalledWith("2027-01-06");
  fireEvent.click(flat);
  expect(onSelectDate).toHaveBeenLastCalledWith("2027-01-04");
});

it("回测按 FIFO 匹配批次展示分布和胜率，并隐藏月度汇总", () => {
  render(
    <DistributionPanel
      batching
      distributions={{
        return_buckets: [
          {
            key: "0_3",
            label: "0% ~ 3%",
            count: 2,
            win_count: 1,
            loss_count: 0,
            win_rate: "0.50",
            total_pnl: "12.50",
            avg_pnl: "6.25",
            avg_return: "0.0125",
          },
        ],
        holding_days_buckets: [],
        session_buckets: [],
        weekday_buckets: [],
        monthly_pnl: [],
      }}
    />,
  );

  expect(screen.getByText("FIFO 匹配批次 · 已实现盈亏（元）")).toBeInTheDocument();
  expect(screen.getByText("2 批")).toBeInTheDocument();
  expect(screen.getByText("批次胜率 50%")).toBeInTheDocument();
  expect(screen.getByText("批均 +1.25%")).toBeInTheDocument();
  expect(screen.queryByText("月度汇总")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "持有交易日" }));
  expect(screen.getByText("选定范围内尚无 FIFO 匹配批次")).toBeInTheDocument();
});

it("回测只展示原单执行数据，区分零成交与无样本", () => {
  const counts = { any_filled_order_count: 0, fully_filled_count: 0, partial_count: 0 };
  const { rerender } = render(
    <ExecutionFunnelPanel
      execution={{
        ...counts,
        submitted_order_count: 3,
        unfilled_count: 3,
        fill_rate: "0.00",
        order_fill_rate: "0.00",
        mean_completion_rate: "0.00",
      }}
    />,
  );

  expect(screen.getAllByText("0.00%")).toHaveLength(3);
  expect(screen.getByRole("region", { name: "原单执行统计" })).toHaveTextContent("零成交 3 单");
  expect(screen.queryByText("交易意图")).not.toBeInTheDocument();
  expect(screen.queryByText("确认方式")).not.toBeInTheDocument();
  expect(screen.queryByText("综合滑点")).not.toBeInTheDocument();

  rerender(<ExecutionFunnelPanel execution={{ ...counts, submitted_order_count: 0, unfilled_count: 0 }} />);
  expect(screen.getAllByText("—")).toHaveLength(3);
});
