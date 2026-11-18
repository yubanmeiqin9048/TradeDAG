import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import App from "./App";

test("运行总览显示终端受阻和真实空态，并保留系统状态入口", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({
    ok: true,
    json: async () => url === "/api/automation" ? { buy: false, sell: false, sell_interval_seconds: 5, order_tracking: true } : url === "/api/holdings" ? { positions: [], account_positions: [], checks: [] } : url === "/api/overview" ? {
      automation: { buy: false, sell: false }, configuration_version: 1, recent_tasks: [],
    } : {
      configuration: { valid: true, message: "校验通过" },
      deployment: { host: "127.0.0.1", port: 8765, data_dir: "/local/data", workers: 1,
        schema_revision: "0001_core", source_credentials_configured: false },
      terminal: { state: "unavailable", message: "交易终端不可用；仍可管理系统和查看任务。" },
      capabilities: {
        management: { available: true, message: "本机管理可用" },
        trading: { available: false, message: "交易终端未验收" },
        sources: { available: false, message: "来源尚未验收" },
        markets: { available: false, message: "市场尚未验收" },
      },
    },
  })));
  render(<App />);
  expect(await screen.findByRole("heading", { name: "运行总览" })).toBeVisible();
  expect(await screen.findByText("交易终端不可用；仍可管理系统和查看任务。")).toBeVisible();
  expect(screen.getByText("尚无任务记录")).toBeVisible();
  expect(screen.getByRole("link", { name: "系统状态" })).toHaveAttribute("href", "/status");
  expect(await screen.findAllByText("已关闭")).toHaveLength(2);
});

test("系统状态页显示能力准入和配置校验，部署配置在设置页", async () => {
  window.history.pushState({}, "", "/status");
  render(<App />);
  expect(await screen.findByRole("heading", { name: "系统状态" })).toBeVisible();
  expect(await screen.findByText("能力准入")).toBeVisible();
  expect(screen.getByText("校验通过")).toBeVisible();
  expect(screen.getByRole("link", { name: "查看已生效的部署配置" })).toHaveAttribute("href", "/settings");
  expect(screen.queryByText("监听地址")).not.toBeInTheDocument();
  expect(screen.getAllByText("未开放")).toHaveLength(3);
  window.history.pushState({}, "", "/");
});

test("账户查询成功显示实际资金和查询时间", async () => {
  window.history.replaceState({}, "", "/");
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({ ok: true, json: async () => {
    if (url === "/api/holdings") return { positions: [], account_positions: [], checks: [] };
    if (url === "/api/overview") return { automation: { buy: false, sell: false }, configuration_version: 1, recent_tasks: [] };
    return { configuration: { valid: true, message: "校验通过" }, deployment: {}, terminal: { state: "available", message: "四类查询正常", available_cash_yuan: "101597.98", last_success: "2026-11-15T08:50:00+00:00" }, capabilities: {} };
  } })));
  render(<App />);
  expect(await screen.findByRole("heading", { name: "交易终端查询正常" })).toBeVisible();
  expect(screen.getByText(/账户可用资金 101597.98 元/)).toBeVisible();
});

test("系统状态区分日历缺日、来源失败和在线未验收并显示实际覆盖", async () => {
  window.history.pushState({}, "", "/status");
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({
    ok: true,
    json: async () => url === "/api/holdings" ? { positions: [], account_positions: [], checks: [] } : url === "/api/overview" ? {
      automation: { buy: false, sell: false }, configuration_version: 1, recent_tasks: [],
    } : {
      configuration: { valid: true, message: "校验通过" },
      deployment: { host: "127.0.0.1", port: 8765, data_dir: "/local/data", workers: 1,
        schema_revision: "0002_market_data", source_credentials_configured: false },
      terminal: { state: "unavailable", message: "终端不可用" }, capabilities: {},
      market_data: {
        calendar: { state: "missing_dates", source: "BaoStock", cached_rows: 2,
          coverage_start: "2025-12-31", coverage_end: "2026-01-02", fetched_at: null,
          last_success: null, error_code: "source_failure", message: "BaoStock 来源请求失败。" },
        history: { state: "suspended", source: "BaoStock", cached_rows: 1,
          coverage_start: "2025-12-31", coverage_end: "2025-12-31", fetched_at: null,
          last_success: null, error_code: null, message: "窗口包含停牌。" },
        acceptance: { state: "unverified", available: false, message: "真实来源与北交所历史数据尚未验收。" },
        calendar_contract: "BaoStock 合同为上交所日历；项目共用作 A 股日期依据。",
        units: { price: "元", volume: "股", amount: "元" },
      },
    },
  })));
  render(<App />);
  expect(await screen.findByRole("heading", { name: "日历与历史数据" })).toBeVisible();
  expect(screen.getByText("缺日，无法确认")).toBeVisible();
  expect(screen.getByText("来源请求失败")).toBeVisible();
  expect(screen.getByText("2025-12-31 至 2026-01-02 · 2 条缓存")).toBeVisible();
  expect(screen.getByText("真实来源与北交所历史数据尚未验收。")).toBeVisible();
  expect(screen.getByText("价格：元 · 成交量：股 · 成交额：元；不复权日线及 preclose。" )).toBeVisible();
  window.history.pushState({}, "", "/");
});

test("六个入口页内导航保留全账户暂停和最后成功状态，局部事项定位关联记录", async () => {
  window.history.replaceState({}, "", "/");
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({ ok: true, json: async () => {
    if (url === "/api/overview") return { automation: { buy: false, sell: false }, configuration_version: 4, recent_tasks: [], trading_pauses: [{ scope: "account", message: "查询证据不完整" }, { scope: "stock:000001", message: "结果未知" }] };
    if (url === "/api/pools") return { pools: [], sources: [] };
    if (url === "/api/settings/backups") return [];
    if (url === "/api/automation") return { buy: false, sell: false, sell_interval_seconds: 5, order_tracking: true };
    if (url === "/api/orders") return { orders: [], fills: [], pauses: [], terminal: { accepted: false, message: "待验收" } };
    if (url === "/api/orders") return { orders: [], fills: [], pauses: [], terminal: { accepted: false, message: "待验收" } };
    if (url === "/api/holdings") return { positions: [], account_positions: [], checks: [] };
    return { configuration: { valid: true, message: "校验通过" }, deployment: { host: "127.0.0.1", port: 8765, workers: 1 }, terminal: { state: "unavailable", message: "终端不可用" }, capabilities: {} };
  } })));
  render(<App />);
  expect(await screen.findByRole("region", { name: "全账户暂停" })).toHaveTextContent("查询证据不完整");
  const { fireEvent } = await import("@testing-library/react");
  for (const name of ["策略选股", "持仓", "委托与成交", "系统状态", "设置", "运行总览"]) {
    fireEvent.click(screen.getByRole("link", { name }));
    expect(await screen.findByRole("heading", { name: name === "策略选股" ? "新建选股方案" : name })).toBeVisible();
    expect(screen.getByRole("region", { name: "全账户暂停" })).toBeVisible();
  }
  expect(screen.getByRole("link", { name: /股票 000001/ })).toHaveAttribute("href", "/orders?stock=000001");
});

test("配置未保存时页内导航和返回均可取消，键盘入口保持可聚焦", async () => {
  window.history.replaceState({}, "", "/pools"); window.localStorage.clear();
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({ ok: true, json: async () => {
    if (url === "/api/overview") return { automation: { buy: false, sell: false }, configuration_version: 1, recent_tasks: [] };
    if (url === "/api/pools") return { pools: [], sources: [] };
    if (url === "/api/orders") return { orders: [], fills: [], pauses: [], terminal: { accepted: false, message: "待验收" } };
    return { configuration: { valid: true, message: "校验通过" }, terminal: { state: "unavailable", message: "终端不可用" }, capabilities: {}, deployment: {} };
  } })));
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  const { fireEvent } = await import("@testing-library/react");
  render(<App />);
  fireEvent.change(await screen.findByLabelText("方案名称"), { target: { value: "尚未保存" } });
  const status = screen.getByRole("link", { name: "系统状态" }); status.focus(); expect(status).toHaveFocus(); fireEvent.click(status);
  expect(screen.getByLabelText("方案名称")).toHaveValue("尚未保存"); expect(window.location.pathname).toBe("/pools");
  confirm.mockReturnValue(true); fireEvent.click(status);
  expect(await screen.findByRole("heading", { name: "系统状态" })).toBeVisible(); confirm.mockRestore();
  window.history.replaceState({}, "", "/");
});
