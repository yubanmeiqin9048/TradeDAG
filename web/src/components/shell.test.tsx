import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { api, type ServiceStatus } from "@/api/resources";
import { Shell } from "@/components/shell";
import { toast } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";

const CHECKED_AT = "2026-12-05T01:30:05+00:00";

const HEALTHY_STATUS: ServiceStatus[] = [
  { service: "sources", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: "available" },
  { service: "market", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: "available" },
  { service: "terminal", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: "available" },
  { service: "calendar", state: "open", reason: null, checked_at: CHECKED_AT, plugin_state: null },
  { service: "scheduler", state: "idle", reason: null, checked_at: CHECKED_AT, plugin_state: null },
  { service: "reconciliation", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: null },
];

const DEGRADED_STATUS: ServiceStatus[] = [
  { service: "sources", state: "available", reason: null, checked_at: CHECKED_AT, plugin_state: "available" },
  {
    service: "market",
    state: "failed",
    reason: "插件已启动，但最近外部读取失败",
    checked_at: CHECKED_AT,
    plugin_state: "available",
  },
  {
    service: "terminal",
    state: "limited",
    reason: "终端未连接，无法提交新委托",
    checked_at: CHECKED_AT,
    plugin_state: "available",
  },
  { service: "calendar", state: "open", reason: null, checked_at: CHECKED_AT, plugin_state: null },
  {
    service: "reconciliation",
    state: "failed",
    reason: "最近核对读取失败",
    checked_at: CHECKED_AT,
    plugin_state: null,
  },
];

const emptyPage = (total = 0) => ({ items: [], total, refreshed_at: CHECKED_AT });

function mockShellApis(options?: { status?: ServiceStatus[]; pendingTotal?: number }) {
  vi.spyOn(api, "status").mockResolvedValue(options?.status ?? HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue(emptyPage(options?.pendingTotal ?? 0));
}

afterEach(() => {
  cleanup();
  toast.clear();
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.style.colorScheme = "";
  vi.restoreAllMocks();
});

it("顶栏服务状态通过交互浮层展示完整原因、检查时刻，并支持就地检查与失败后重试", async () => {
  mockShellApis({ status: DEGRADED_STATUS });
  const refresh = vi
    .spyOn(api, "refreshStatus")
    .mockRejectedValueOnce(new ApiError(503, { code: "read_failed", message: "无法连接本机工作台，请检查后重试" }))
    .mockResolvedValueOnce(HEALTHY_STATUS);

  render(
    <TooltipProvider>
      <Shell route="units">
        <div>页面正文</div>
      </Shell>
    </TooltipProvider>,
  );

  const terminalBtn = await screen.findByRole("button", { name: "终端：受限" });
  expect(terminalBtn).not.toHaveAttribute("title");

  fireEvent.click(terminalBtn);
  const popover = within(await screen.findByRole("region", { name: "终端服务状态详情" }));
  expect(popover.getByText("插件状态")).toBeInTheDocument();
  expect(popover.getByText("插件已启动")).toBeInTheDocument();
  expect(popover.getByText("终端未连接，无法提交新委托")).toBeInTheDocument();
  expect(popover.getByText("12/05 09:30:05")).toBeInTheDocument();
  expect(popover.getByRole("link", { name: /前往插件管理/ })).toHaveAttribute("href", "#/plugins");

  // 首次检查失败：浮层内联保留错误提示，按钮切换为「重试」
  fireEvent.click(popover.getByRole("button", { name: "立即检查" }));
  expect(await popover.findByText("无法连接本机工作台，请检查后重试")).toBeInTheDocument();
  const retryBtn = popover.getByRole("button", { name: "重试" });

  vi.mocked(api.status).mockResolvedValue(HEALTHY_STATUS);
  fireEvent.click(retryBtn);
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "终端：可用" })).toBeInTheDocument());
});

it("插件页打开能力服务浮层时区分插件状态与外部状态且不重复展示插件管理链接", async () => {
  mockShellApis({ status: DEGRADED_STATUS });

  render(
    <TooltipProvider>
      <Shell route="plugins">
        <div>插件页</div>
      </Shell>
    </TooltipProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: "行情：失败" }));
  const detail = within(await screen.findByRole("region", { name: "行情服务状态详情" }));
  expect(detail.getByText("插件已启动")).toBeInTheDocument();
  expect(detail.getByText("插件已启动，但最近外部读取失败")).toBeInTheDocument();
  expect(detail.getByText("当前位于插件页")).toBeInTheDocument();
  expect(detail.queryByRole("link", { name: /前往插件管理/ })).not.toBeInTheDocument();
});

it("系统页打开内置服务浮层时不重复展示系统设置跳转链接", async () => {
  mockShellApis({ status: DEGRADED_STATUS });

  render(
    <TooltipProvider>
      <Shell route="system">
        <div>系统页</div>
      </Shell>
    </TooltipProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: "核对：失败" }));
  const detail = within(await screen.findByRole("region", { name: "核对服务状态详情" }));
  expect(detail.getByText("最近核对读取失败")).toBeInTheDocument();
  expect(detail.getByText("当前位于系统页")).toBeInTheDocument();
  expect(detail.queryByRole("link", { name: /前往系统设置/ })).not.toBeInTheDocument();
});

it("服务状态初次读取失败时通过浮层展示错误并支持重试恢复", async () => {
  const statusSpy = vi
    .spyOn(api, "status")
    .mockRejectedValueOnce(new ApiError(503, { code: "read_failed", message: "后端状态接口暂不可用" }))
    .mockResolvedValueOnce(HEALTHY_STATUS);
  vi.spyOn(api, "plans").mockResolvedValue(emptyPage());

  render(
    <TooltipProvider>
      <Shell route="formulas">
        <div>公式库</div>
      </Shell>
    </TooltipProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: "服务状态读取失败" }));
  const panel = within(await screen.findByRole("region", { name: "服务状态读取失败" }));
  expect(panel.getByText("后端状态接口暂不可用")).toBeInTheDocument();

  fireEvent.click(panel.getByRole("button", { name: "重试读取" }));
  await waitFor(() => expect(statusSpy).toHaveBeenCalledTimes(2));
  expect(await screen.findByRole("button", { name: "选股来源：可用" })).toBeInTheDocument();
});
