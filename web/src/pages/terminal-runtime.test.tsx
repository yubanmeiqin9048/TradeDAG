import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import type { TerminalRuntimeView } from "@/api/workbench";
import { toast } from "@/components/ui/toast";

import { TerminalRuntimeCard } from "./terminal-runtime";

afterEach(() => {
  cleanup();
  toast.clear();
  vi.unstubAllGlobals();
});

it("会话就绪时可直接点击连接并通知状态更新，同时提供前往插件页配置入口", async () => {
  const view: TerminalRuntimeView = {
    plugin_id: "xiadan",
    plugin_name: "同花顺独立下单",
    plugin_version: "8.0.0",
    session_ready: true,
    state: "unknown",
    reason: "请人工启动并登录终端，再点击连接",
    checked_at: null,
    restart_required: false,
  };
  let connects = 0;
  const onStateChange = vi.fn();

  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith("/terminal/connect") && options?.method === "POST") {
        connects += 1;
        view.state = "available";
        view.reason = "已连接";
        view.checked_at = "2026-12-05T02:20:00Z";
      }
      return new Response(JSON.stringify(view), { status: 200 });
    }),
  );

  render(<TerminalRuntimeCard onStateChange={onStateChange} />);
  expect(await screen.findByText("同花顺独立下单")).toBeInTheDocument();
  expect(screen.getByText("v8.0.0")).toBeInTheDocument();

  const pluginLink = screen.getByRole("link", { name: /前往插件页配置/ });
  expect(pluginLink).toHaveAttribute("href", "#/plugins");

  const connectButton = screen.getByRole("button", { name: "连接／重新连接" });
  expect(connectButton).toBeEnabled();

  fireEvent.click(connectButton);
  await waitFor(() => expect(connects).toBe(1));
  expect(onStateChange).toHaveBeenCalledTimes(1);
  expect(await screen.findByText("核验于 10:20:00")).toBeInTheDocument();
  expect(screen.getByText("：已连接")).toBeInTheDocument();
});

it("存在待重启配置变更或未建立会话时禁用连接并展示行内原因", async () => {
  const pendingRestart: TerminalRuntimeView = {
    plugin_id: "xiadan",
    plugin_name: "同花顺独立下单",
    plugin_version: "8.0.0",
    session_ready: true,
    state: "limited",
    reason: "终端配置已保存，请重启工作台后连接",
    checked_at: null,
    restart_required: true,
  };
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(pendingRestart), { status: 200 })));

  const { unmount } = render(<TerminalRuntimeCard />);
  expect(await screen.findByText("终端插件选择或配置已保存，请重启工作台后连接。")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeDisabled();
  unmount();

  const noSession: TerminalRuntimeView = {
    plugin_id: null,
    plugin_name: null,
    plugin_version: null,
    session_ready: false,
    state: "limited",
    reason: "未选择终端插件，请在插件页面选择兼容终端插件并重启",
    checked_at: null,
    restart_required: false,
  };
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(noSession), { status: 200 })));

  render(<TerminalRuntimeCard />);
  expect(await screen.findByText("未选用终端插件")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeDisabled();
  expect(screen.getByText("当前未建立可用终端会话，请先在插件页选择并配置兼容终端插件后重启")).toBeInTheDocument();
});

it("连接失败时展示错误横幅并保留重试能力", async () => {
  const view: TerminalRuntimeView = {
    plugin_id: "xiadan",
    plugin_name: "同花顺独立下单",
    plugin_version: "8.0.0",
    session_ready: true,
    state: "unknown",
    reason: "尚未连接",
    checked_at: null,
    restart_required: false,
  };
  let attempts = 0;

  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith("/terminal/connect") && options?.method === "POST") {
        attempts += 1;
        return new Response(JSON.stringify({ code: "read_failed", message: "未检测到已登录终端窗口" }), {
          status: 503,
        });
      }
      return new Response(JSON.stringify(view), { status: 200 });
    }),
  );

  render(<TerminalRuntimeCard />);
  const connectButton = await screen.findByRole("button", { name: "连接／重新连接" });
  fireEvent.click(connectButton);
  expect(await screen.findByText("未检测到已登录终端窗口")).toBeInTheDocument();
  expect(connectButton).toBeEnabled();
  expect(attempts).toBe(1);
});
