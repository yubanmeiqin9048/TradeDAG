import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";

import type { TerminalFeatureStatus, TerminalStatus } from "./api";
import { jsonResponse } from "./test-mock";
import { installMemoryStorage } from "./test-storage";
import TerminalDiagnostics from "./TerminalDiagnostics";

function feature(name: string, available: boolean, reason = "最近观测有效，使用前仍须按本次操作复核。"): TerminalFeatureStatus {
  return { feature: name, supported: name !== "history", available, reason };
}

function features(available: boolean): TerminalFeatureStatus[] {
  return [
    feature("buy", available),
    feature("sell", available),
    feature("cancel", available),
    feature("funds", available),
    feature("positions", available),
    feature("orders", available),
    feature("fills", available),
    { feature: "history", supported: false, available: false, reason: "历史范围不支持。" },
  ];
}

function terminalFixture(overrides: Partial<TerminalStatus> = {}): TerminalStatus {
  return {
    state: "available",
    message: "最近终端观测有效；发送与撤单仍按本次账户、日期和市场规则校验。",
    query_available: true,
    features: features(true),
    last_success: "2026-11-19T01:25:12+00:00",
    account_fresh: true,
    available_cash_yuan: "10000",
    ...overrides,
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

interface StateCase {
  state: TerminalStatus["state"];
  label: string;
  message: string;
  detail: string;
}

const stateCases: StateCase[] = [
  {
    state: "not_queried",
    label: "待查询",
    message: "本次启动后尚未查询终端；可发起只读账户查询确认状态。",
    detail: "待查询",
  },
  {
    state: "stale",
    label: "观测过期",
    message: "最近终端观测已超过五秒，并不表示连接已断开；请重新查询取得当前证据。",
    detail: "观测过期",
  },
  {
    state: "partial",
    label: "查询不完整",
    message: "最近终端观测有效，但账户查询证据不完整，请查看各项状态并重新查询。",
    detail: "缺证据",
  },
  {
    state: "unconfigured",
    label: "未配置",
    message: "交易终端未启用或未配置路径，请在设置中配置并重启。",
    detail: "未配置",
  },
];

beforeEach(() => {
  installMemoryStorage();
  window.history.replaceState({}, "", "/status");
});

it.each(stateCases)("将 $state 显示为 $label 并保留单项状态", ({ state, label, message, detail }) => {
  render(
    <TerminalDiagnostics
      terminal={terminalFixture({
        state,
        message,
        query_available: false,
        features: features(false),
        last_success: null,
        account_fresh: false,
        available_cash_yuan: null,
      })}
    />,
  );

  expect(screen.getAllByText(label).length).toBeGreaterThan(0);
  expect(screen.getByText(message)).toBeInTheDocument();
  expect(screen.getAllByText(detail).length).toBeGreaterThan(0);
  expect(screen.queryByText("未开放")).toBeNull();
});

it("完整模式展示每项能力、状态与原因", () => {
  render(<TerminalDiagnostics terminal={terminalFixture()} />);

  const section = screen.getByRole("heading", { name: "交易终端" }).closest("section");
  expect(section).not.toBeNull();
  for (const name of ["买入", "卖出", "撤单", "资金", "持仓", "委托", "成交", "历史"]) {
    expect(within(section as HTMLElement).getByText(name)).toBeInTheDocument();
  }
  expect(within(section as HTMLElement).getByText("历史范围不支持。")).toBeInTheDocument();
  expect(within(section as HTMLElement).getAllByText("最近观测有效，使用前仍须按本次操作复核。").length).toBeGreaterThan(0);
});

it("账户观测新鲜时显示余额，过期后保留最近成功但不展示余额", () => {
  const { rerender } = render(<TerminalDiagnostics terminal={terminalFixture()} />);
  expect(screen.getByText("¥10,000.00")).toBeInTheDocument();

  rerender(
    <TerminalDiagnostics
      terminal={terminalFixture({
        state: "stale",
        message: "最近终端观测已超过五秒，并不表示连接已断开；请重新查询取得当前证据。",
        query_available: false,
        account_fresh: false,
      })}
    />,
  );

  expect(screen.queryByText("¥10,000.00")).toBeNull();
  expect(screen.getByText("账户观测已过期，不展示余额")).toBeInTheDocument();
  expect(screen.getByText(/2026.*11.*19/)).toBeInTheDocument();
});

it("查询账户仅提交 status_check，不带证券参数，并在完成后刷新", async () => {
  const posts: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = typeof input === "string" ? input : String(input);
      if (path === "/api/operations" && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        posts.push(body);
        return jsonResponse(statusCheckTask(body));
      }
      return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
    }),
  );
  const onSettled = vi.fn();
  render(<TerminalDiagnostics terminal={terminalFixture()} onSettled={onSettled} />);

  fireEvent.click(screen.getByRole("button", { name: "查询账户" }));

  await waitFor(() => expect(onSettled).toHaveBeenCalledTimes(1));
  expect(posts).toHaveLength(1);
  expect(posts[0]).toMatchObject({ action: "status_check" });
  expect(posts[0].target_id).toBeUndefined();
  expect(posts[0].combination_id).toBeUndefined();
  expect(typeof posts[0].request_id).toBe("string");
});

it("查询任务被阻止时显示实际结果，不把 HTTP 接收当成查询成功", async () => {
  vi.stubGlobal("fetch", vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
    return jsonResponse({ ...statusCheckTask(body), status: "blocked", message: "当前账户证据不完整，请核对成交费用。" });
  }));
  render(<TerminalDiagnostics terminal={terminalFixture({ account_fresh: false, last_success: null })} />);

  expect(screen.getByText("尚无完整账户证据，不展示余额")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "查询账户" }));
  expect(await screen.findByText("当前账户证据不完整，请核对成交费用。")).toBeInTheDocument();
});

interface FailureCase {
  name: string;
  respond: () => Response | Promise<Response>;
  message: string;
}

const failures: FailureCase[] = [
  {
    name: "网络错误",
    respond: () => Promise.reject(new Error("offline")),
    message: "无法连接本机核心，请确认程序仍在运行后重试。",
  },
  {
    name: "查询错误",
    respond: () => jsonResponse({ detail: "账户查询未完成。" }, 422),
    message: "账户查询未完成。",
  },
];

it.each(failures)("$name 后保留重试入口并可在重试后完成刷新", async ({ respond, message }) => {
  let attempts = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = typeof input === "string" ? input : String(input);
      if (path === "/api/operations" && init?.method === "POST") {
        attempts += 1;
        if (attempts === 1) return respond();
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        return jsonResponse(statusCheckTask(body));
      }
      return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
    }),
  );
  const onSettled = vi.fn();
  render(<TerminalDiagnostics terminal={terminalFixture()} onSettled={onSettled} />);

  fireEvent.click(screen.getByRole("button", { name: "查询账户" }));
  expect(await screen.findByText(message)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await waitFor(() => expect(onSettled).toHaveBeenCalledTimes(1));
  expect(attempts).toBe(2);
  expect(screen.queryByText(message)).toBeNull();
});
