import { fireEvent, screen, waitFor } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { api, type Workflow } from "@/api/resources";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LiveProvider } from "@/hooks/use-live";
import { resetWorkflowPrefsForTest } from "@/lib/workflow-prefs";
import { fakeEventSource } from "@/test/event-source";
import { QuickSwitcher } from "./quick-switcher";
import { WorkflowDock } from "./workflow-dock";

function wf(
  id: string,
  name: string,
  opts?: Partial<Workflow>,
): Workflow {
  return {
    workflow_id: id,
    name,
    revision_id: `rev-${id}`,
    paused: false,
    live_authorized: false,
    simulated_authorized: false,
    archived: false,
    entry_count: 2,
    live_authorized_entries: 0,
    simulated_authorized_entries: 0,
    running_entries: opts?.paused ? 0 : 2,
    run_state: opts?.archived || opts?.paused ? "paused" : "running",
    has_draft: false,
    ...opts,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  resetWorkflowPrefsForTest();
  window.history.replaceState(null, "", "#/");
});

it("左上浮空快切条展示槽位与许可微标，展开后支持搜索、置顶与就地快控", async () => {
  const user = userEvent.setup();
  const onSelect = vi.fn();
  const onCreate = vi.fn();
  const onChanged = vi.fn();
  const actionSpy = vi.spyOn(api, "workflowAction").mockResolvedValue(wf("w5", "北向跟踪", { paused: true }));
  const authSpy = vi.spyOn(api, "authorizeWorkflow").mockResolvedValue(
    wf("w5", "北向跟踪", { live_authorized: true, live_authorized_entries: 2 }),
  );
  const list = [
    wf("w1", "阿尔法·双因子", { live_authorized_entries: 1 }),
    wf("w2", "竞价打板", { simulated_authorized: true, simulated_authorized_entries: 2 }),
    wf("w3", "尾盘低吸", { paused: true }),
    wf("w4", "持仓风控"),
    wf("w5", "北向跟踪"),
  ];

  render(
    <TooltipProvider>
      <WorkflowDock
        list={list}
        current={list[0]}
        archivedCount={0}
        showArchived={false}
        onShowArchived={vi.fn()}
        poll={{ error: undefined, loading: false }}
        onSelect={onSelect}
        onCreate={onCreate}
        onChanged={onChanged}
      />
    </TooltipProvider>,
  );

  const nav = screen.getByRole("navigation", { name: "快速切换工作流" });
  expect(nav).toHaveTextContent("阿尔法·双因子");
  expect(nav).toHaveTextContent("实1/2");
  expect(nav).toHaveTextContent("竞价打板");
  expect(nav).toHaveTextContent("模");

  await user.click(screen.getByRole("button", { name: /竞价打板/ }));
  expect(onSelect).toHaveBeenCalledWith(list[1]);

  const moreBtn = screen.getByRole("button", { name: /展开其余 \d+ 个工作流/ });
  await user.click(moreBtn);

  const search = await screen.findByLabelText("搜索工作流");
  await user.type(search, "北向");
  await user.click(screen.getByRole("button", { name: "置顶 北向跟踪" }));
  expect(screen.getByRole("button", { name: "取消置顶 北向跟踪" })).toHaveAttribute("aria-pressed", "true");
  expect(nav).toHaveTextContent("北向跟踪");

  await user.click(screen.getByRole("button", { name: "暂停调度 北向跟踪" }));
  await waitFor(() => {
    expect(actionSpy).toHaveBeenCalledWith("w5", "pause");
  });

  await user.click(screen.getByRole("button", { name: "北向跟踪 实盘：全禁止" }));
  const confirmBtn = await screen.findByRole("button", { name: "确认允许实盘提交" });
  await user.click(confirmBtn);
  await waitFor(() => {
    expect(authSpy).toHaveBeenCalledWith("w5", "live", true);
  });
  expect(onChanged).toHaveBeenCalled();

  await user.click(screen.getByRole("button", { name: /北向跟踪\s*运行中/ }));
  expect(onSelect).toHaveBeenCalledWith(list[4]);
});

it("按 Ctrl+K 呼出全局快切面板，展示提交许可状态并回车直达", async () => {
  vi.spyOn(api, "workflows").mockResolvedValue({
    items: [
      wf("w1", "阿尔法·双因子", { live_authorized_entries: 1 }),
      wf("w2", "竞价打板", { simulated_authorized: true, simulated_authorized_entries: 2 }),
    ],
    total: 2,
    refreshed_at: "2026-12-17T00:00:00+00:00",
  });

  render(
    <TooltipProvider>
      <LiveProvider source={fakeEventSource}>
        <QuickSwitcher />
      </LiveProvider>
    </TooltipProvider>,
  );

  fireEvent.keyDown(window, { key: "k", ctrlKey: true });

  const input = await screen.findByLabelText("搜索工作流或页面");
  await screen.findByText("实盘：部分(1/2)");
  await screen.findByText("模拟：全允许");

  fireEvent.change(input, { target: { value: "竞价" } });
  fireEvent.keyDown(input, { key: "Enter" });

  await waitFor(() => {
    expect(window.location.hash).toBe("#/workflows/w2");
  });
});
