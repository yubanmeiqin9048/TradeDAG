import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";

import { jsonResponse } from "../test-mock";
import Settings from "./Settings";

const baseLocal = {
  available: true,
  restart_required: false,
  message: "修改本机配置后须重启程序。",
  source: { configured: false, timeout_seconds: 15 },
  market: { host: null, port: null },
  terminal: { configured: false, account_configured: false, path: null, timeout_seconds: 5 },
  factors: { directory: null },
  program: { host: "127.0.0.1", mode: "production", operation_timeout_seconds: 5, port: 8765 },
};

beforeEach(() => {
  let configured = false;
  let restartRequired = false;
  window.history.replaceState({}, "", "/settings");
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = typeof input === "string" ? input : String(input);
    if (path === "/api/status") {
      return jsonResponse({
        deployment: {
          host: "127.0.0.1",
          port: 8765,
          data_dir: "C:/demo",
          workers: 1,
          schema_revision: "13",
          source_credentials_configured: false,
          mode: "production",
        },
      });
    }
    if (path === "/api/automation") {
      return jsonResponse({ buy: false, sell: false, sell_interval_seconds: 5, order_tracking: true });
    }
    if (path === "/api/settings/backups") return jsonResponse([]);
    if (path === "/api/settings/local" && init?.method === "PUT") {
      const body = JSON.parse(String(init.body)) as {
        source: { api_key: string | null; timeout_seconds: number };
        market: { host: string; port: number | null };
        terminal: { configured: boolean };
        factors: { directory: string };
        program: { mode: "production" | "simulation"; operation_timeout_seconds: number; port: number };
      };
      configured = body.source.api_key !== null && body.source.api_key !== "";
      restartRequired = true;
      return jsonResponse({
        ...baseLocal,
        source: { configured, timeout_seconds: body.source.timeout_seconds },
        market: { host: body.market.host || null, port: body.market.port },
        terminal: { configured: body.terminal.configured, account_configured: false, path: null, timeout_seconds: 5 },
        factors: { directory: body.factors.directory || null },
        program: { host: "127.0.0.1", ...body.program },
        restart_required: true,
        message: "已保存到本机配置，重启程序后生效。",
      });
    }
    if (path === "/api/settings/local") {
      return jsonResponse({ ...baseLocal, source: { configured, timeout_seconds: 15 }, restart_required: restartRequired });
    }
    return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
});

it("从设置页保存本机连接配置且不回显秘密", async () => {
  const fetchMock = vi.mocked(fetch);
  render(<Settings />);

  expect(await screen.findByText("选股来源 · gushi.in")).toBeInTheDocument();
  expect(screen.getByText("文件未配置")).toBeInTheDocument();

  const input = screen.getByLabelText(/新的 API Key/);
  fireEvent.change(input, { target: { value: "abc123" } });
  fireEvent.click(screen.getByRole("button", { name: "保存本机配置" }));

  expect(await screen.findByText("已保存到本机配置，重启程序后生效。")).toBeInTheDocument();
  expect(screen.getByLabelText(/新的 API Key/)).toHaveValue("");
  expect(screen.getByText("等待重启")).toBeInTheDocument();

  const put = fetchMock.mock.calls.find(
    ([path, init]) => path === "/api/settings/local" && (init as RequestInit | undefined)?.method === "PUT",
  );
  expect(put).toBeDefined();
  const body = JSON.parse(String((put![1] as RequestInit).body)) as {
    source: { api_key: string; timeout_seconds: number };
    terminal: { configured: boolean };
    program: { mode: string; port: number };
  };
  expect(body.source.api_key).toBe("abc123");
  expect(body.source.timeout_seconds).toBe(15);
  expect(body.terminal.configured).toBe(false);
  expect(body.program.mode).toBe("production");
  expect(body.program.port).toBe(8765);
});

it("清除 API Key 时按已保存配置提交，不保存未提交的端口修改", async () => {
  const fetchMock = vi.mocked(fetch);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<Settings />);

  expect(await screen.findByText("选股来源 · gushi.in")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText(/新的 API Key/), { target: { value: "abc123" } });
  fireEvent.click(screen.getByRole("button", { name: "保存本机配置" }));
  expect(await screen.findByText("已保存到本机配置，重启程序后生效。")).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText(/监听端口/), { target: { value: "9999" } });
  fireEvent.click(screen.getByRole("button", { name: "清除 API Key" }));

  await waitFor(() => {
    const puts = fetchMock.mock.calls.filter(
      ([path, init]) => path === "/api/settings/local" && (init as RequestInit | undefined)?.method === "PUT",
    );
    expect(puts).toHaveLength(2);
  });
  const puts = fetchMock.mock.calls.filter(
    ([path, init]) => path === "/api/settings/local" && (init as RequestInit | undefined)?.method === "PUT",
  );
  const body = JSON.parse(String((puts.at(-1)![1] as RequestInit).body)) as {
    source: { api_key: string | null };
    program: { port: number };
  };
  expect(body.source.api_key).toBe("");
  expect(body.program.port).toBe(8765);
});
