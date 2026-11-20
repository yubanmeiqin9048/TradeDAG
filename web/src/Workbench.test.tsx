import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";

import Workbench from "./Workbench";
import { jsonResponse } from "./test-mock";

it("新建暂停工作流后可命名，重新加载仍读取保存的状态", async () => {
  let saved: Record<string, unknown>[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === "/api/status") return jsonResponse({ state: "running", account_state: "unknown", connections: {
      source: { state: "unconfigured", message: "尚未配置连接" },
      market: { state: "unconfigured", message: "尚未配置连接" },
      terminal: { state: "unconfigured", message: "尚未配置连接" },
    } });
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      expect(body.request_id).toMatch(/^[a-f0-9-]{36}$/);
      saved = [{ workflow_id: "workflow-1", name: body.name, revision: 1, paused: true, submission_enabled: false }];
      return jsonResponse(saved[0], 201);
    }
    if (init?.method === "PATCH") {
      const body = JSON.parse(String(init.body));
      expect(body.expected_revision).toBe(1);
      saved = [{ ...saved[0], name: body.name, revision: 2 }];
      return jsonResponse(saved[0]);
    }
    if (path.startsWith("/api/workflows")) return jsonResponse({ items: saved, total: saved.length, updated_at: "2026-11-20T01:00:00Z" });
    return jsonResponse({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  const first = render(<Workbench />);
  await screen.findByText("尚无工作流");
  fireEvent.change(screen.getByLabelText("工作流名称"), { target: { value: "早盘名单" } });
  fireEvent.click(screen.getByRole("button", { name: "新建工作流" }));
  await screen.findByRole("button", { name: "早盘名单" });
  expect(screen.getByText("暂停 · 提交授权关闭")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("重命名"), { target: { value: "午盘名单" } });
  fireEvent.click(screen.getByRole("button", { name: "保存名称" }));
  await screen.findByRole("button", { name: "午盘名单" });
  first.unmount();
  render(<Workbench />);
  await screen.findByRole("button", { name: "午盘名单" });
  fireEvent.click(screen.getByRole("button", { name: "设置与状态" }));
  await waitFor(() => expect(screen.getAllByText("尚未配置连接")).toHaveLength(3));
  expect(screen.getByText("账户状态未知；空库不表示账户为空。")).toBeInTheDocument();
});

it("离开画布或切换工作流须确认未保存草稿", async () => {
  const workflows = [{ workflow_id: "a", name: "早盘", revision: 1, paused: true, submission_enabled: false, graph: { nodes: [], edges: [] } }, { workflow_id: "b", name: "午盘", revision: 1, paused: true, submission_enabled: false, graph: { nodes: [], edges: [] } }];
  vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ items: workflows, total: 2, updated_at: "2026-11-20T01:00:00Z" })));
  const confirm = vi.fn(() => false); vi.stubGlobal("confirm", confirm);
  render(<Workbench />);
  fireEvent.click(await screen.findByRole("button", { name: "早盘" }));
  fireEvent.click(screen.getByRole("button", { name: "新增来源" }));
  fireEvent.click(screen.getByRole("button", { name: "设置与状态" }));
  expect(screen.getByText("未保存草稿")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "公式库" }));
  expect(screen.getByText("未保存草稿")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "交易单元与持仓" }));
  expect(screen.getByText("未保存草稿")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "午盘" }));
  expect(screen.getByRole("heading", { name: "早盘" })).toBeInTheDocument();
  expect(confirm).toHaveBeenCalledTimes(4);
  confirm.mockReturnValue(true);
  fireEvent.click(screen.getByRole("button", { name: "午盘" }));
  expect(screen.getByRole("heading", { name: "午盘" })).toBeInTheDocument();
  expect(screen.queryByText("未保存草稿")).not.toBeInTheDocument();
});
