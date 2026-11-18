import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import Pools from "./Pools";

const configuration = { name: "竞价股池", source: "auction_long", processing_order: 1,
  polling_enabled: true, polling_start: "09:20", polling_end: "09:30", polling_interval_seconds: 30, sort: "source" };
const pool = { pool_id: "auction", configuration, version: 2, saved_at: "2026-11-13T02:00:00Z",
  effective_from: "后续轮次使用此版本；已接收的任务继续使用原版本。", batch: null,
  stale: false, last_success: null, last_attempt: null, error_code: null, message: "尚未拉取当天候选。", tasks: [], versions: [] };

test("旧方案显示原规则，填写完整组合前不能确认保存", async () => {
  const previous = { ...configuration, source: "gold_230", sort: "open_rise_asc", polling_start: "09:45", polling_end: "14:30",
    polling_interval_seconds: 17, factors: [{ factor_id: "opening_change", enabled: true, parameters: { threshold: "3" } }] };
  const unsettled = { ...pool, configuration: { ...previous, combinations: [] },
    legacy_mapping: { reason: "旧开盘规则的缺失行情处置不同。", configuration: previous } };
  let saved = unsettled;
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/orders") return { ok: true, json: async () => ({ orders: [], pauses: [], fills: [] }) };
    if (init?.method === "PUT") {
      const input = JSON.parse(init.body as string);
      expect(input.combinations[0]).toMatchObject({ source: "gold_230", selection_plan: "configured", polling_enabled: true,
        polling_start: "09:45", polling_end: "14:30", polling_interval_seconds: 17 });
      saved = { ...pool, configuration: input, version: 3, legacy_mapping: null } as unknown as typeof unsettled;
      return { ok: true, json: async () => saved };
    }
    if (url.startsWith("/api/pools/auction/combinations/")) return { ok: true, json: async () => saved };
    return { ok: true, json: async () => ({ pools: [saved], sources: [{ key: "gold_230", name: "金股230" }] }) };
  });
  vi.stubGlobal("fetch", fetcher);
  render(<Pools />);
  expect(await screen.findByText("旧开盘规则的缺失行情处置不同。")).toBeVisible();
  expect(screen.getByText("gold_230")).toBeVisible();
  expect(screen.getByText(/09:45–14:30 · 17 秒/)).toBeVisible();
  expect(screen.getByRole("button", { name: "拉取并筛选" })).toBeDisabled();
  const save = screen.getByRole("button", { name: "确认并保存组合" });
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "添加组合" }));
  expect(screen.getByLabelText("选股方案")).toHaveValue("");
  fireEvent.change(screen.getByLabelText("外部策略"), { target: { value: "gold_230" } });
  fireEvent.change(screen.getByLabelText("选股方案"), { target: { value: "configured" } });
  fireEvent.click(screen.getByLabelText("启用轮询"));
  fireEvent.change(screen.getByLabelText("轮询开始"), { target: { value: "09:45" } });
  fireEvent.change(screen.getByLabelText("轮询结束"), { target: { value: "14:30" } });
  fireEvent.change(screen.getByLabelText("轮询频率（秒）"), { target: { value: "17" } });
  expect(save).toBeEnabled();
  fireEvent.click(save);
  expect(await screen.findByText("配置 v3 已保存")).toBeVisible();
  expect(screen.queryByText("旧配置待确认 · 轮询已暂停")).not.toBeInTheDocument();
});

test("左树只读取所选组合，停用组合仍显示历史任务", async () => {
  window.localStorage.clear();
  const alpha = { ...configuration, combination_id: "alpha", polling_enabled: false };
  const beta = { ...configuration, combination_id: "beta", source: "morning_star" };
  const endpoints: string[] = [];
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? "GET").toBe("GET");
    if (url === "/api/orders") return { ok: true, json: async () => ({ orders: [], pauses: [], fills: [] }) };
    if (url.startsWith("/api/pools/auction/combinations/")) {
      endpoints.push(url);
      const combo = url.endsWith("alpha") ? alpha : beta;
      return { ok: true, json: async () => ({ ...pool, configuration: combo, combination_id: combo.combination_id,
        message: combo === alpha ? "甲的历史运行" : "乙的运行", stale: combo === alpha }) };
    }
    return { ok: true, json: async () => ({ pools: [{ ...pool, configuration: { ...configuration, combinations: [beta, alpha] } }],
      sources: [{ key: "auction_long", name: "竞价多头策略" }, { key: "morning_star", name: "早晨之星" }] }) };
  });
  vi.stubGlobal("fetch", fetcher);
  render(<Pools />);
  expect(await screen.findByText("乙的运行")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: /竞价多头策略.*已停用/ }));
  expect(await screen.findByText("甲的历史运行")).toBeVisible();
  expect(screen.queryByText("乙的运行")).not.toBeInTheDocument();
  expect(endpoints).toEqual(expect.arrayContaining(["/api/pools/auction/combinations/beta", "/api/pools/auction/combinations/alpha"]));
});

test("股池显式保存，字段错误保留输入，成功显示版本及后续轮次生效", async () => {
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => {
    if (_url === "/api/orders") return { ok: true, json: async () => ({ orders: [], pauses: [], fills: [] }) };
    if (init?.method === "PUT") {
      const input = JSON.parse(init.body as string);
      if (input.polling_end === "09:10") return { ok: false, json: async () => ({ detail: "请求字段非法，请检查输入。", fields: ["body.polling_end"] }) };
      return { ok: true, json: async () => ({ ...pool, configuration: input, version: 3 }) };
    }
    return { ok: true, json: async () => ({ pools: [pool], sources: [{ key: "auction_long", name: "竞价多头策略" }] }) };
  });
  vi.stubGlobal("fetch", fetcher);
  render(<Pools />);
  expect(await screen.findByLabelText("方案名称")).toHaveValue("竞价股池");
  fireEvent.change(screen.getByLabelText("轮询结束"), { target: { value: "09:10" } });
  expect(screen.getByText(/有未保存修改；执行操作/)).toBeVisible();
  fireEvent.click(screen.getByRole("tab", { name: "方案配置" }));
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  expect(await screen.findByText("请检查轮询结束。")).toBeVisible();
  expect(screen.getByLabelText("轮询结束")).toHaveValue("09:10");
  expect(screen.getByLabelText("轮询结束")).toHaveAttribute("aria-invalid", "true");
  fireEvent.change(screen.getByLabelText("轮询结束"), { target: { value: "09:40" } });
  fireEvent.click(screen.getByRole("tab", { name: "方案配置" }));
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  expect(await screen.findByText("配置 v3 已保存")).toBeVisible();
  expect(screen.getByText("后续轮次使用此版本；已接收的任务继续使用原版本。")).toBeVisible();
});

test("拉取使用稳定请求并展示候选缺失、过期数据和任务配置快照", async () => {
  const task = { operation_id: "op-1", request_id: "stable-request", action: "pull_candidates", configuration_version: 2,
    configuration_snapshot: configuration, requested_date: "2026-11-13", status: "completed", error_code: null,
    message: "当天日期校验通过", created_at: "2026-11-13T02:00:00Z", updated_at: "2026-11-13T02:00:00Z" };
  const field = { value: null, trading_date: "2026-11-13", source: "auction_long", fetched_at: "2026-11-13T02:00:00Z", validity: "missing_or_invalid", unit: "pending", reference: "pending", message: "来源字段缺失或无效。" };
  const updated = { ...pool, stale: true, tasks: [task], batch: { batch_id: "batch-1", trading_date: "2026-11-13", requested_date: "2026-11-13", source: "auction_long", configuration_version: 2, date_validation: "valid", fetched_at: "2026-11-13T02:00:00Z",
    candidates: [{ stock_code: "002425", stock_name: "凯撒文化", source_order: 1, source: "auction_long", trading_date: "2026-11-13", fetched_at: "2026-11-13T02:00:00Z", identity_validity: "market_mapping_pending", open_price: field, open_rise: field, sort_block_reason: "开盘涨幅缺失或无效，本轮无法排序。", trade_block_reason: "来源语义待验收" }] } };
  let pulled = false;
  window.localStorage.setItem("pending-pool-auction", "stable-request");
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/orders") return { ok: true, json: async () => ({ orders: [], pauses: [], fills: [] }) };
    if (url === "/api/operations") { pulled = true; expect(JSON.parse(init!.body as string).request_id).toBe("stable-request"); return { ok: true, json: async () => task }; }
    if (url === "/api/operations/op-1") return { ok: true, json: async () => task };
    return { ok: true, json: async () => ({ pools: [pulled ? updated : pool], sources: [{ key: "auction_long", name: "竞价多头策略" }] }) };
  });
  vi.stubGlobal("fetch", fetcher);
  render(<Pools />);
  await screen.findByLabelText("方案名称");
  fireEvent.click(screen.getByRole("tab", { name: "股票与任务" }));
  fireEvent.click(screen.getByRole("button", { name: "查询原拉取并筛选" }));
  expect(await screen.findByText("凯撒文化")).toBeVisible();
  expect(screen.getByText("数据过期：保留最近成功结果，仅供查看；不用于当前交易。")).toBeVisible();
  fireEvent.click(screen.getByText("批次与筛选记录"));
  expect(screen.getByText("2026-11-13 / 2026-11-13 · 日期校验通过")).toBeVisible();
  expect(screen.getByText("已完成 · 配置 v2")).toBeVisible();
  fireEvent.click(screen.getByText("本轮配置快照"));
  expect(screen.getByText(/"name": "竞价股池"/)).toBeVisible();
  expect(window.localStorage.getItem("pending-pool-auction")).toBeNull();
});

test("因子参数无默认值，保存万元参数并展开筛选解释", async () => {
  const definition = { factor_id: "average_amount", name: "日均成交额", parameters: { properties: { period: { type: "integer" }, lower: { type: "number" }, upper: { type: "number" } }, required: ["period", "lower", "upper"] }, custom: false };
  const screened = { ...pool, screening: { operation_id: "screen-1", batch_id: "batch-1", trading_date: "2026-11-13", configuration_version: 2, created_at: "2026-11-13T02:00:00Z", results: [{ stock_code: "600001", status: "passed", factors: [{ factor_id: "average_amount", name: "日均成交额", parameters: { period: 2, lower: 20, upper: 30 }, value: "250000", condition: "20 ≤ 指标 ≤ 30 万元", status: "passed", reason: "满足条件。", input_dates: ["2026-11-11", "2026-11-12"], sources: ["BaoStock"], fetched_at: ["2026-11-13T02:00:00Z"] }] }] } };
  const fetcher = vi.fn(async (_url: string, init?: RequestInit) => {
    if (_url === "/api/orders") return { ok: true, json: async () => ({ orders: [], pauses: [], fills: [] }) };
    if (init?.method === "PUT") {
      const input = JSON.parse(init.body as string);
      expect(input.factors).toEqual([{ factor_id: "average_amount", enabled: true, parameters: { period: 2, lower: 20, upper: 30 } }]);
      return { ok: true, json: async () => ({ ...screened, configuration: input, version: 3 }) };
    }
    return { ok: true, json: async () => ({ pools: [screened], sources: [], factors: [definition] }) };
  });
  vi.stubGlobal("fetch", fetcher);
  render(<Pools />);
  await screen.findByLabelText("方案名称");
  fireEvent.click(screen.getByLabelText("启用日均成交额"));
  expect(screen.getByLabelText("日均成交额 · 交易日数 N")).toHaveValue(null);
  fireEvent.change(screen.getByLabelText("日均成交额 · 交易日数 N"), { target: { value: "2" } });
  fireEvent.change(screen.getByLabelText("日均成交额 · 下限（万元）"), { target: { value: "20" } });
  fireEvent.change(screen.getByLabelText("日均成交额 · 上限（万元）"), { target: { value: "30" } });
  fireEvent.click(screen.getByRole("tab", { name: "方案配置" }));
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  await screen.findByText("配置 v3 已保存");
  fireEvent.click(screen.getByRole("tab", { name: "股票与任务" }));
  fireEvent.click(screen.getByText("批次与筛选记录"));
  fireEvent.click(screen.getByText("600001 · 通过"));
  expect(screen.getByText(/25 万元/)).toBeVisible();
  expect(screen.getByText(/20 ≤ 指标 ≤ 30 万元/)).toBeVisible();
  expect(screen.getByText(/BaoStock/)).toBeVisible();
});

test("预算费用显式保存，买入检查保留稳定请求并显示预占与跳过原因", async () => {
  const planned = { ...pool, budget: { configured_yuan: "10000.00", position_principal_yuan: "0.00", reserved_principal_yuan: "4000.00", reserved_fee_yuan: "5.04", remaining_yuan: "6000.00", occupied_slots: 1 }, account: { available_cash_yuan: "5000.00", unreserved_cash_yuan: "994.96", message: "测试快照" }, buy_plan: { operation_id: "buy-1", batch_id: "batch-1", screening_operation_id: "screen-1", trading_date: "2026-11-13", configuration_version: 3, message: "计划预占不表示提交、受理或成交。", items: [{ stock_code: "000001", status: "reserved", allocation_yuan: "5000.00", quantity: 400, price_yuan: "10.00", principal_yuan: "4000.00", fee_yuan: "5.04", reason: "计划已预占；尚未提交到终端。" }, { stock_code: "600001", status: "skipped", allocation_yuan: "5000.00", quantity: 400, price_yuan: "10.00", principal_yuan: "4000.00", fee_yuan: "5.04", reason: "账户可用现金不足，不缩量。" }] } };
  const task = { operation_id: "buy-1", request_id: "stable-buy", action: "buy_check", configuration_version: 3, status: "completed", error_code: null, message: "计划已保存", created_at: "2026-11-13T02:00:00Z", updated_at: "2026-11-13T02:00:00Z" };
  let bought = false;
  window.localStorage.setItem("pending-buy-auction", "stable-buy");
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/orders") return { ok: true, json: async () => ({ orders: [], pauses: [], fills: [] }) };
    if (init?.method === "PUT") {
      const input = JSON.parse(init.body as string);
      expect(input.buying).toMatchObject({ budget_yuan: "10000", commission_rate: "0.0003", minimum_commission_yuan: "5", transfer_rate: "0.00001", fee_basis: "按测试账户费率预估" });
      return { ok: true, json: async () => ({ ...pool, configuration: input, version: 3 }) };
    }
    if (url === "/api/operations") { expect(JSON.parse(init!.body as string)).toMatchObject({ request_id: "stable-buy", action: "buy_check", target_id: "auction" }); bought = true; return { ok: true, json: async () => task }; }
    if (url === "/api/operations/buy-1") return { ok: true, json: async () => task };
    return { ok: true, json: async () => ({ pools: [bought ? planned : pool], sources: [] }) };
  }));
  render(<Pools />);
  await screen.findByLabelText("方案名称");
  for (const [label, value] of [["本金预算（元）", "10000"], ["佣金费率", "0.0003"], ["最低佣金（元）", "5"], ["过户费率", "0.00001"], ["费用预估依据", "按测试账户费率预估"]]) fireEvent.change(screen.getByLabelText(label), { target: { value } });
  fireEvent.click(screen.getByRole("tab", { name: "方案配置" }));
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  await screen.findByText("配置 v3 已保存");
  fireEvent.click(screen.getByRole("tab", { name: "预算与计划" }));
  fireEvent.click(screen.getByRole("button", { name: "查询原买入检查" }));
  expect(await screen.findByText("计划已预占；尚未提交到终端。")).toBeVisible();
  expect(screen.getByText("账户可用现金不足，不缩量。")).toBeVisible();
  expect(screen.getByText("6000.00 元")).toBeVisible();
  expect(window.localStorage.getItem("pending-buy-auction")).toBeNull();
});

test("拉取并筛选直接执行同一股池，买入前确认作用池且配置离开可取消", async () => {
  window.localStorage.clear();
  const actions: unknown[] = [];
  const task = { operation_id: "pull-direct", request_id: "r1", action: "pull_and_screen", configuration_version: 2, status: "completed", message: "筛选完成" };
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/orders") return { ok: true, json: async () => ({ orders: [], pauses: [], fills: [] }) };
    if (url === "/api/operations") { const payload = JSON.parse(init!.body as string); actions.push(payload); return { ok: true, json: async () => ({ ...task, action: payload.action, request_id: payload.request_id, operation_id: payload.action === "screen_candidates" ? "screen-direct" : "pull-direct" }) }; }
    if (url === "/api/operations/pull-direct") return { ok: true, json: async () => task };
    if (url === "/api/operations/screen-direct") return { ok: true, json: async () => ({ ...task, operation_id: "screen-direct", action: "screen_candidates", message: "筛选完成" }) };
    return { ok: true, json: async () => ({ pools: [pool], sources: [] }) };
  }));
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  render(<Pools />);
  await screen.findByLabelText("方案名称");
  fireEvent.click(screen.getByRole("tab", { name: "股票与任务" }));
  fireEvent.click(screen.getByRole("button", { name: "拉取并筛选" }));
  expect(await screen.findByText("筛选完成")).toBeVisible();
  expect(actions).toEqual([expect.objectContaining({ action: "pull_and_screen", target_id: "auction" })]);
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("tab", { name: "预算与计划" }));
  fireEvent.click(screen.getByRole("button", { name: "立即买入检查" }));
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining("竞价股池"));
  expect(actions).toHaveLength(1); confirm.mockRestore();
});

test("拉取并筛选响应丢失时刷新后重试原请求", async () => {
  window.localStorage.clear();
  const screens: string[] = [];
  const task = { operation_id: "p-reload", action: "pull_and_screen", status: "completed", configuration_version: 2, message: "原筛选完成" };
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/orders") return { ok: true, json: async () => ({ orders: [], fills: [], pauses: [] }) };
    if (url === "/api/operations") {
      const payload = JSON.parse(init!.body as string);
      expect(payload.action).toBe("pull_and_screen");
      screens.push(payload.request_id);
      if (screens.length === 1) throw new Error("超时");
      return { ok: true, json: async () => ({ ...task, request_id: payload.request_id }) };
    }
    if (url === "/api/operations/p-reload") return { ok: true, json: async () => task };
    return { ok: true, json: async () => ({ pools: [pool], sources: [] }) };
  }));
  const mounted = render(<Pools />); await screen.findByLabelText("方案名称");
  fireEvent.click(screen.getByRole("tab", { name: "股票与任务" }));
  fireEvent.click(screen.getByRole("button", { name: "拉取并筛选" }));
  await screen.findByRole("alert"); mounted.unmount();
  render(<Pools />); await screen.findByLabelText("方案名称");
  fireEvent.click(screen.getByRole("tab", { name: "股票与任务" }));
  fireEvent.click(screen.getByRole("button", { name: "查询原拉取并筛选" }));
  expect(await screen.findByText("原筛选完成")).toBeVisible();
  expect(screens).toHaveLength(2); expect(screens[0]).toBe(screens[1]);
});
