import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";

import type { SystemStatus, TerminalFeatureStatus, TerminalStatus } from "../api";
import { jsonResponse } from "../test-mock";
import { installMemoryStorage } from "../test-storage";
import Status from "./Status";

function feature(name: string, available: boolean, reason = "本次启动后尚未查询终端；可发起只读账户查询确认状态。"): TerminalFeatureStatus {
  return { feature: name, supported: name !== "history", available, reason };
}

function terminalFixture(overrides: Partial<TerminalStatus> = {}): TerminalStatus {
  return {
    state: "not_queried",
    message: "本次启动后尚未查询终端；可发起只读账户查询确认状态。",
    query_available: false,
    features: [
      feature("buy", false),
      feature("sell", false),
      feature("cancel", false),
      feature("funds", false),
      feature("positions", false),
      feature("orders", false),
      feature("fills", false),
      { feature: "history", supported: false, available: false, reason: "历史范围不支持。" },
    ],
    last_success: null,
    account_fresh: false,
    available_cash_yuan: null,
    ...overrides,
  };
}

function systemStatus(terminal: TerminalStatus): SystemStatus {
  return {
    configuration: { valid: true, message: "本机配置有效；未配置能力保持不可用。" },
    deployment: {
      host: "127.0.0.1",
      port: 8765,
      data_dir: "C:/demo",
      workers: 1,
      schema_revision: "14",
      source_credentials_configured: false,
      mode: "production",
    },
    terminal,
    capabilities: {
      management: { available: true, message: "管理核心可用。" },
      trading: { available: terminal.query_available, message: terminal.message },
      sources: { available: false, message: "选股来源凭据尚未配置。" },
      markets: {
        available: false,
        message: "交易日历尚无有效缓存；筛选与交易检查会按需获取，页面刷新只读取缓存。",
      },
    },
  };
}

const automation = {
  buy: false,
  sell: false,
  sell_interval_seconds: 5,
  order_tracking: true,
  scopes: [],
};

function statusCheckTask(body: Record<string, unknown>) {
  return {
    operation_id: "op-status-check",
    request_id: body.request_id,
    action: "status_check",
    configuration_version: 7,
    status: "completed",
    error_code: null,
    message: "终端状态已检查。",
    created_at: "2026-11-19T01:25:12+00:00",
    updated_at: "2026-11-19T01:25:12+00:00",
  };
}

function installRoutes(status: SystemStatus) {
  const posts: Record<string, unknown>[] = [];
  let statusGets = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = typeof input === "string" ? input : String(input);
    if (path === "/api/status") {
      statusGets += 1;
      return jsonResponse(status);
    }
    if (path === "/api/automation") return jsonResponse(automation);
    if (path === "/api/operations" && init?.method === "POST") {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push(body);
      return jsonResponse(statusCheckTask(body));
    }
    return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, posts, statusGets: () => statusGets };
}

it.each([
  ["stale", "缓存已过期"],
  ["conflict", "日期冲突，待核对"],
])("本机组件保留 %s 日历缓存状态，不误报为无缓存", async (state, label) => {
  const status = systemStatus(terminalFixture());
  const source = {
    state, source: "eltdx", cached_rows: 1, coverage_start: "2026-11-19", coverage_end: "2026-11-19",
    fetched_at: "2026-11-18T01:00:00Z", last_success: "2026-11-18T01:00:00Z", error_code: null, message: "保留旧日历证据。",
  };
  status.market_data = {
    calendar: source, history: { ...source, state: "empty" }, calendar_contract: "隔离日历",
    units: { price: "元", volume: "股", amount: "元" },
  };
  installRoutes(status);
  render(<Status />);
  const section = (await screen.findByRole("heading", { name: "本机组件" })).closest("section") as HTMLElement;
  expect(within(section).getByText(label)).toBeInTheDocument();
  expect(within(section).queryByText("尚无缓存")).toBeNull();
});

beforeEach(() => {
  installMemoryStorage();
  window.history.replaceState({}, "", "/status");
});

it("展示终端单项状态与完整查询项，不使用聚合准入表述", async () => {
  installRoutes(systemStatus(terminalFixture()));
  render(<Status />);

  expect(await screen.findByText("本机组件")).toBeInTheDocument();
  expect(screen.getByText("交易日历缓存")).toBeInTheDocument();
  expect(screen.getByText("尚无缓存")).toBeInTheDocument();
  expect(screen.getAllByText("待查询").length).toBeGreaterThan(0);

  expect(screen.queryByText("能力准入")).toBeNull();
  expect(screen.queryByText("市场准入")).toBeNull();
  expect(screen.queryByText("未开放")).toBeNull();
  expect(screen.queryByText("交易终端当前不可用")).toBeNull();

  const terminalSection = screen.getByRole("heading", { name: "交易终端" }).closest("section");
  expect(terminalSection).not.toBeNull();
  for (const name of ["买入", "卖出", "撤单", "资金", "持仓", "委托", "成交", "历史"]) {
    expect(within(terminalSection as HTMLElement).getByText(name)).toBeInTheDocument();
  }
  expect(within(terminalSection as HTMLElement).getByText("历史范围不支持。")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "去设置" })).toHaveAttribute("href", "/settings");
  expect(screen.getByRole("button", { name: "查询账户" })).toBeInTheDocument();
});

it("页面刷新只重新读取状态，不提交终端查询", async () => {
  const routes = installRoutes(systemStatus(terminalFixture()));
  render(<Status />);
  await screen.findByText("本机组件");
  const before = routes.statusGets();

  fireEvent.click(screen.getByRole("button", { name: "刷新" }));

  await waitFor(() => expect(routes.statusGets()).toBe(before + 1));
  expect(routes.posts).toHaveLength(0);
});

it("查询账户提交无证券参数的 status_check，并在完成后刷新状态", async () => {
  const routes = installRoutes(systemStatus(terminalFixture()));
  render(<Status />);
  await screen.findByText("本机组件");
  const before = routes.statusGets();

  fireEvent.click(screen.getByRole("button", { name: "查询账户" }));

  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(Object.keys(routes.posts[0]).sort()).toEqual(["action", "request_id"]);
  expect(routes.posts[0]).toMatchObject({ action: "status_check" });
  await waitFor(() => expect(routes.statusGets()).toBe(before + 1));
});
