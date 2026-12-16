import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { api, type Workflow } from "@/api/resources";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LiveProvider } from "@/hooks/use-live";
import { resetWorkflowPrefsForTest } from "@/lib/workflow-prefs";
import { fakeEventSource } from "@/test/event-source";
import { QuickSwitcher } from "./quick-switcher";
import { WorkflowDock } from "./workflow-dock";

function wf(id: string, name: string, paused = false): Workflow {
  return {
    workflow_id: id,
    name,
    revision_id: `rev-${id}`,
    paused,
    live_authorized: false,
    simulated_authorized: false,
    archived: false,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  resetWorkflowPrefsForTest();
  window.history.replaceState(null, "", "#/");
});

it("左下浮空快切条展示固定槽位、点击直切，并通过 +N 向上弹层搜索与置顶", async () => {
  const user = userEvent.setup();
  const onSelect = vi.fn();
  const onCreate = vi.fn();
  const list = [
    wf("w1", "阿尔法·双因子"),
    wf("w2", "竞价打板"),
    wf("w3", "尾盘低吸", true),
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
      />
    </TooltipProvider>,
  );

  const nav = screen.getByRole("navigation", { name: "快速切换工作流" });
  expect(nav).toHaveTextContent("阿尔法·双因子");
  expect(nav).toHaveTextContent("竞价打板");

  await user.click(screen.getByRole("button", { name: "竞价打板" }));
  expect(onSelect).toHaveBeenCalledWith(list[1]);

  const moreBtn = screen.getByRole("button", { name: /展开其余 \d+ 个工作流/ });
  await user.click(moreBtn);

  const search = await screen.findByLabelText("搜索工作流");
  await user.type(search, "北向");
  await user.click(screen.getByRole("button", { name: "置顶 北向跟踪" }));
  expect(screen.getByRole("button", { name: "取消置顶 北向跟踪" })).toHaveAttribute("aria-pressed", "true");
  expect(nav).toHaveTextContent("北向跟踪");
  await user.click(screen.getByRole("button", { name: /北向跟踪\s*调度中/ }));
  expect(onSelect).toHaveBeenCalledWith(list[4]);
});

it("按 Ctrl+K 呼出全局快切面板，支持搜索工作流并回车直达", async () => {
  vi.spyOn(api, "workflows").mockResolvedValue({
    items: [wf("w1", "阿尔法·双因子"), wf("w2", "竞价打板")],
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
  await screen.findByText("竞价打板");

  fireEvent.change(input, { target: { value: "竞价" } });
  fireEvent.keyDown(input, { key: "Enter" });

  await waitFor(() => {
    expect(window.location.hash).toBe("#/workflows/w2");
  });
});
