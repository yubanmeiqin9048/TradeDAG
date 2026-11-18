import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import type { PoolDetail } from "./api";
import { PlanDirectory, RuleSummary, StockWorkspace } from "./PoolWorkspace";

const field = { value: 2.5, trading_date: "2026-11-17", source: "eltdx", fetched_at: "2026-11-17T01:31:00Z", validity: "valid", unit: "百分比", reference: "同日有效昨收参考价", message: "" };
const pool: PoolDetail = {
  pool_id: "opening", configuration: { name: "开盘筛选", source: "auction", processing_order: 1, polling_enabled: false, polling_start: "", polling_end: "", polling_interval_seconds: 30, sort: "open_rise_desc", factors: [{ factor_id: "opening_change", enabled: true, parameters: { threshold: 4 } }] },
  version: 2, saved_at: field.fetched_at, effective_from: "后续轮次生效", stale: false, last_success: field.fetched_at, last_attempt: field.fetched_at, error_code: null, message: "拉取完成", tasks: [], versions: [],
  batch: { batch_id: "batch", trading_date: field.trading_date, requested_date: field.trading_date, source: "auction", configuration_version: 2, fetched_at: field.fetched_at, date_validation: "valid", candidates: [
    { stock_code: "600002", stock_name: "示例乙", source_order: 2, source: "auction", trading_date: field.trading_date, fetched_at: field.fetched_at, identity_validity: "valid", open_price: field, open_rise: field, sort_block_reason: null, trade_block_reason: "" },
    { stock_code: "600001", stock_name: "示例甲", source_order: 1, source: "auction", trading_date: field.trading_date, fetched_at: field.fetched_at, identity_validity: "valid", open_price: field, open_rise: field, sort_block_reason: null, trade_block_reason: "" },
    { stock_code: "600003", stock_name: "示例丙", source_order: 3, source: "auction", trading_date: field.trading_date, fetched_at: field.fetched_at, identity_validity: "valid", open_price: field, open_rise: { ...field, value: null }, sort_block_reason: "统一开盘证据未取得。", trade_block_reason: "" },
  ] },
  screening: { operation_id: "screen", batch_id: "batch", trading_date: field.trading_date, configuration_version: 2, created_at: field.fetched_at, results: [
    { stock_code: "600001", status: "passed", factors: [{ factor_id: "opening_change", name: "开盘涨幅", parameters: { threshold: 4 }, value: "2.5", condition: "指标 ≤ 4%", status: "passed", reason: "满足条件。", input_dates: [field.trading_date], sources: ["eltdx"], fetched_at: [field.fetched_at] }] },
    { stock_code: "600002", status: "rejected", factors: [{ factor_id: "volume_ratio", name: "量比", parameters: { period: 5, threshold: 1.5 }, value: "0.8", condition: "指标 ≥ 1.5 倍", status: "rejected", reason: "量比不足。", input_dates: ["2026-11-16"], sources: ["BaoStock"], fetched_at: [field.fetched_at] }] },
    { stock_code: "600003", status: "uncomputable", factors: [] },
  ] },
};

test("表格保留来源顺序，三态筛选可切换且因子通过不表示可以买入", () => {
  render(<StockWorkspace pool={pool} progress={null} />);
  const rows = within(screen.getByRole("table")).getAllByRole("row");
  expect(rows[1]).toHaveTextContent("示例甲");
  expect(rows[2]).toHaveTextContent("示例乙");
  expect(screen.getByText(/通过候选的执行排序：开盘涨幅降序/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "通过 1" }));
  expect(within(screen.getByRole("table")).getAllByRole("row")).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "查看 示例甲 详情" }));
  expect(screen.getByText("因子通过。资金、持仓、行情和交易准入仍需买入检查。")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "淘汰 1" }));
  expect(screen.queryByRole("complementary", { name: "个股详情" })).not.toBeInTheDocument();
  expect(within(screen.getByRole("table")).getByText("示例乙")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "不可计算 1" }));
  expect(within(screen.getByRole("table")).getByText("示例丙")).toBeVisible();
});

test("详情显示逐项证据，Escape 关闭并把焦点还给股票", () => {
  render(<StockWorkspace pool={pool} progress={null} />);
  const button = screen.getByRole("button", { name: "查看 示例乙 详情" });
  fireEvent.click(button);
  const inspector = screen.getByRole("complementary", { name: "个股详情" });
  expect(inspector).toHaveFocus();
  expect(within(inspector).getAllByText("量比不足。")[0]).toBeVisible();
  fireEvent.click(within(inspector).getByText("查看数据依据"));
  expect(within(inspector).getByText("来源：BaoStock")).toBeVisible();
  fireEvent.keyDown(inspector, { key: "Escape" });
  expect(screen.queryByRole("complementary", { name: "个股详情" })).not.toBeInTheDocument();
  expect(button).toHaveFocus();
});

test("旧配置明确提示更新，其他批次筛选不会套用到当前股票", () => {
  const { rerender } = render(<StockWorkspace pool={{ ...pool, version: 3 }} progress={null} />);
  expect(screen.getByText(/筛选结果与当前配置或候选状态不同/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "查看 示例甲 详情" }));
  expect(screen.getByText(/这是历史筛选结果/)).toBeVisible();
  rerender(<StockWorkspace pool={{ ...pool, screening: { ...pool.screening!, batch_id: "old" } }} progress={null} />);
  expect(within(screen.getByRole("table")).getAllByText("待筛选")).toHaveLength(3);
  expect(screen.getByText("尚未筛选")).toBeVisible();
});

test("历史买入任务不冒充本批次检查，当前任务展示实际状态", () => {
  const task = { operation_id: "buy", request_id: "r", action: "buy_check", configuration_version: 2, batch_id: "old", requested_date: field.trading_date, status: "completed" as const, error_code: null, message: "已完成", created_at: field.fetched_at, updated_at: field.fetched_at };
  const { rerender } = render(<StockWorkspace pool={{ ...pool, tasks: [task] }} progress={null} />);
  expect(screen.getByText("本批次尚未执行")).toBeVisible();
  rerender(<StockWorkspace pool={{ ...pool, tasks: [{ ...task, batch_id: "batch", status: "blocked" }] }} progress={null} />);
  expect(screen.getByText("已阻止")).toBeVisible();
});

test("目录按外部策略分组，搜索方案并保留新建入口", () => {
  const choose = vi.fn();
  const second = { ...pool, pool_id: "volume", configuration: { ...pool.configuration, name: "量能筛选" } };
  render(<PlanDirectory listing={{ pools: [pool, second], sources: [{ key: "auction", name: "竞价长龙" }] }} selectedId="opening" onChoose={choose} />);
  expect(screen.getByText("竞价长龙")).toBeVisible();
  fireEvent.change(screen.getByLabelText("搜索方案名称"), { target: { value: "量能" } });
  expect(screen.queryByRole("button", { name: "开盘筛选" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "量能筛选" }));
  expect(choose).toHaveBeenCalledWith(second);
  fireEvent.click(screen.getByRole("button", { name: "新建" }));
  expect(choose).toHaveBeenLastCalledWith(null);
});

test("规则摘要使用实际因子参数，不把开盘涨幅上限扩展为区间", () => {
  render(<RuleSummary pool={pool} listing={{ pools: [pool], sources: [], factors: [{ factor_id: "opening_change", name: "开盘涨幅", custom: false, parameters: {} }] }} />);
  expect(screen.getByText(/开盘涨幅 ≤ 4%/)).toBeVisible();
  expect(screen.queryByText(/0% 至/)).not.toBeInTheDocument();
});
