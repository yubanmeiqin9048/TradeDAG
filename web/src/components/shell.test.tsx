import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { api, type ServiceStatus } from "@/api/workbench";
import { Shell } from "@/components/shell";
import { toast } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";

const CHECKED_AT = "2026-12-05T01:30:05+00:00";

const HEALTHY_STATUS: ServiceStatus[] = [
  { service: "gushi", state: "available", reason: null, checked_at: CHECKED_AT },
  { service: "eltdx", state: "available", reason: null, checked_at: CHECKED_AT },
  { service: "terminal", state: "available", reason: null, checked_at: CHECKED_AT },
  { service: "calendar", state: "open", reason: null, checked_at: CHECKED_AT },
  { service: "scheduler", state: "idle", reason: null, checked_at: CHECKED_AT },
  { service: "reconciliation", state: "available", reason: null, checked_at: CHECKED_AT },
];

const DEGRADED_STATUS: ServiceStatus[] = [
  { service: "gushi", state: "available", reason: null, checked_at: CHECKED_AT },
  { service: "eltdx", state: "failed", reason: "行情服务器连接超时", checked_at: CHECKED_AT },
  { service: "terminal", state: "limited", reason: "终端未连接，无法提交新委托", checked_at: CHECKED_AT },
  { service: "calendar", state: "open", reason: null, checked_at: CHECKED_AT },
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

it("顶栏服务状态通过交互浮层展示完整原因、检查时刻，并支持就地检查与 commit_unknown 按原身份重试", async () => {
  mockShellApis({ status: DEGRADED_STATUS });
  const refresh = vi
    .spyOn(api, "refreshStatus")
    .mockRejectedValueOnce(new ApiError(504, { code: "commit_unknown", message: "请求超时" }))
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
  expect(popover.getByText("终端未连接，无法提交新委托")).toBeInTheDocument();
  expect(popover.getByText("12/05 09:30:05")).toBeInTheDocument();
  expect(popover.getByRole("link", { name: /前往系统设置/ })).toHaveAttribute("href", "#/system");

  // 首次检查遇到 commit_unknown：浮层内联保留不确定提示，再次点击沿用同一 Idempotency-Key
  fireEvent.click(popover.getByRole("button", { name: "立即检查" }));
  expect(await popover.findByText(/未收到回应，结果未知/)).toBeInTheDocument();
  const retryBtn = popover.getByRole("button", { name: "按原身份重试" });
  const firstKey = refresh.mock.calls[0][0];

  vi.mocked(api.status).mockResolvedValue(HEALTHY_STATUS);
  fireEvent.click(retryBtn);
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(2));
  expect(refresh.mock.calls[1][0]).toBe(firstKey);
  await waitFor(() => expect(screen.getByRole("button", { name: "终端：可用" })).toBeInTheDocument());
});

it("系统页打开服务浮层时不重复展示系统设置跳转链接", async () => {
  mockShellApis({ status: DEGRADED_STATUS });

  render(
    <TooltipProvider>
      <Shell route="system">
        <div>系统页</div>
      </Shell>
    </TooltipProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: "eltdx：失败" }));
  const detail = within(await screen.findByRole("region", { name: "eltdx服务状态详情" }));
  expect(detail.getByText("行情服务器连接超时")).toBeInTheDocument();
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
  expect(await screen.findByRole("button", { name: "gushi：可用" })).toBeInTheDocument();
});
