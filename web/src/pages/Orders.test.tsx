import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";

import type { OrdersView, TerminalFeatureStatus, TerminalStatus } from "../api";
import { jsonResponse } from "../test-mock";
import { installMemoryStorage } from "../test-storage";
import Orders from "./Orders";

function feature(name: string, available: boolean, reason = "最近观测有效，使用前仍须按本次操作复核。"): TerminalFeatureStatus {
  return { feature: name, supported: name !== "history", available, reason };
}

function terminalFixture(overrides: Partial<TerminalStatus> = {}): TerminalStatus {
  return {
    state: "available",
    message: "最近终端观测有效；发送与撤单仍按本次账户、日期和市场规则校验。",
    query_available: true,
    features: [
      feature("buy", true),
      feature("sell", false, "最近一次查询未取得本项完整证据，请重新查询。"),
      feature("cancel", true),
      feature("funds", true),
      feature("positions", true),
      feature("orders", true),
      feature("fills", true),
      { feature: "history", supported: false, available: false, reason: "历史范围不支持。" },
    ],
    last_success: "2026-11-19T01:25:12+00:00",
    account_fresh: true,
    available_cash_yuan: "10000",
    ...overrides,
  };
}

function ordersView(terminal: TerminalStatus): OrdersView {
  return {
    terminal,
    pauses: [],
    orders: [],
    fills: [],
    reconciliations: [],
  };
}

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

function installRoutes(view: OrdersView) {
  const posts: Record<string, unknown>[] = [];
  let orderGets = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = typeof input === "string" ? input : String(input);
    if (path === "/api/orders") {
      orderGets += 1;
      return jsonResponse(view);
    }
    if (path === "/api/operations" && init?.method === "POST") {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push(body);
      return jsonResponse(statusCheckTask(body));
    }
    return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, posts, orderGets: () => orderGets };
}

beforeEach(() => {
  installMemoryStorage();
  window.history.replaceState({}, "", "/orders");
});

it("查询能力可用时不因卖出项未取得而告警", async () => {
  installRoutes(ordersView(terminalFixture()));
  render(<Orders />);

  expect(await screen.findByText("终端观测有效")).toBeInTheDocument();
  expect(screen.getByText("卖出 本次未取得")).toBeInTheDocument();
  expect(screen.queryByText("交易能力尚未完整可用")).toBeNull();
  expect(screen.queryByText("交易终端当前不可用")).toBeNull();
  expect(screen.queryByText(/买卖/)).toBeNull();
  expect(document.querySelector(".notice--warn")).toBeNull();
});

it("查询账户提交无证券参数的 status_check，并在完成后重新读取委托", async () => {
  const routes = installRoutes(ordersView(terminalFixture()));
  render(<Orders />);
  await screen.findByText("终端观测有效");
  const before = routes.orderGets();

  fireEvent.click(screen.getByRole("button", { name: "查询账户" }));

  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(Object.keys(routes.posts[0]).sort()).toEqual(["action", "request_id"]);
  expect(routes.posts[0]).toMatchObject({ action: "status_check" });
  await waitFor(() => expect(routes.orderGets()).toBe(before + 1));
});

it("未配置时显示具体状态、原因与设置入口", async () => {
  installRoutes(
    ordersView(
      terminalFixture({
        state: "unconfigured",
        message: "交易终端未启用或未配置路径，请在设置中配置并重启。",
        query_available: false,
        features: [feature("buy", false), feature("sell", false), feature("funds", false), feature("history", false, "历史范围不支持。")],
        last_success: null,
        account_fresh: false,
        available_cash_yuan: null,
      }),
    ),
  );
  render(<Orders />);

  expect(await screen.findByText("终端未配置")).toBeInTheDocument();
  expect(screen.getByText("交易终端未启用或未配置路径，请在设置中配置并重启。")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "去设置" })).toHaveAttribute("href", "/settings");
  expect(screen.queryByText("交易能力尚未完整可用")).toBeNull();
  expect(screen.queryByText("能力准入")).toBeNull();
});
