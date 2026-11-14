import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import App from "./App";

test("运行总览显示终端受阻和真实空态，并保留系统状态入口", async () => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({
    ok: true,
    json: async () => url === "/api/overview" ? {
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
  expect(screen.getAllByText("已关闭")).toHaveLength(2);
});

test("系统状态页显示能力准入、配置校验及凭据配置状态", async () => {
  window.history.pushState({}, "", "/status");
  render(<App />);
  expect(await screen.findByRole("heading", { name: "系统状态" })).toBeVisible();
  expect(await screen.findByText("能力准入")).toBeVisible();
  expect(screen.getByText("校验通过")).toBeVisible();
  expect(screen.getByText("未配置 · 凭据值不在页面显示")).toBeVisible();
  expect(screen.getAllByText("未开放")).toHaveLength(3);
  window.history.pushState({}, "", "/");
});

test("系统状态区分日历缺日、来源失败和在线未验收并显示实际覆盖", async () => {
  window.history.pushState({}, "", "/status");
  vi.stubGlobal("fetch", vi.fn(async (url: string) => ({
    ok: true,
    json: async () => url === "/api/overview" ? {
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
