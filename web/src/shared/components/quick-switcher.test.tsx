import { fireEvent, screen, waitFor } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { api, type EntryOverview, type Workflow } from "@/shared/api/resources";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { LiveProvider } from "@/shared/hooks/use-live";
import { resetWorkflowPrefsForTest } from "@/shared/lib/workflow-prefs";
import { WorkflowListPage } from "@/features/workflow-list/workflow-list-page";
import { fakeEventSource } from "@/test/event-source";
import { QuickSwitcher } from "./quick-switcher";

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

function makeEntry(id: string, name: string, opts?: Partial<EntryOverview>): EntryOverview {
  return {
    entry_id: id,
    name,
    paused: false,
    live_authorized: false,
    simulated_authorized: false,
    schedule: { mode: "daily", times: ["09:26:00"] },
    next_scheduled_at: "2026-12-25T01:26:00+00:00",
    schedule_problem: null,
    current_run_id: null,
    latest_skip: null,
    skip_count: 0,
    queued_event_count: 0,
    loop_blocked_event_count: 0,
    latest_event: null,
    ...opts,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
  resetWorkflowPrefsForTest();
  window.history.replaceState(null, "", "#/");
});

it("工作流列表总览页支持搜索、置顶、快捷暂停与二次确认授权", async () => {
  const user = userEvent.setup();
  const onChanged = vi.fn();
  const actionSpy = vi.spyOn(api, "workflowAction").mockResolvedValue(wf("w5", "北向跟踪", { paused: true }));
  const entryActionSpy = vi
    .spyOn(api, "entryAction")
    .mockResolvedValue(makeEntry("e2", "午盘调仓", { paused: false }));
  const entryAuthSpy = vi
    .spyOn(api, "authorizeEntry")
    .mockImplementation(async (_wfId, entryId, env, authorized) =>
      makeEntry(entryId, entryId === "e1" ? "早盘选股" : "午盘调仓", {
        live_authorized: env === "live" ? authorized : false,
        simulated_authorized: env === "simulated" ? authorized : false,
      }),
    );
  vi.spyOn(api, "entries").mockImplementation(async (id) => {
    if (id === "w1") {
      return {
        items: [
          makeEntry("e1", "早盘选股", { live_authorized: true }),
          makeEntry("e2", "午盘调仓", { paused: true }),
          makeEntry("e3", "尾盘风控", { schedule: { mode: "manual" }, next_scheduled_at: null }),
        ],
        total: 3,
        refreshed_at: "2026-12-24T15:00:00+00:00",
      };
    }
    return { items: [], total: 0, refreshed_at: "2026-12-24T15:00:00+00:00" };
  });
  const authSpy = vi.spyOn(api, "authorizeWorkflow").mockResolvedValue(
    wf("w5", "北向跟踪", { live_authorized: true, live_authorized_entries: 2 }),
  );
  const list = [
    wf("w1", "阿尔法·双因子", {
      entry_count: 3,
      running_entries: 2,
      run_state: "partial",
      live_authorized_entries: 1,
    }),
    wf("w2", "竞价打板", { simulated_authorized: true, simulated_authorized_entries: 2 }),
    wf("w3", "尾盘低吸", { paused: true }),
    wf("w4", "持仓风控"),
    wf("w5", "北向跟踪", { has_draft: true }),
    wf("w6", "历史策略", { archived: true }),
  ];

  render(
    <TooltipProvider>
      <WorkflowListPage
        workflows={list}
        loading={false}
        error={undefined}
        onRefresh={vi.fn().mockResolvedValue(undefined)}
        onChanged={onChanged}
        onCreate={vi.fn()}
        onRename={vi.fn()}
        onCopy={vi.fn()}
      />
    </TooltipProvider>,
  );

  expect(screen.getByText("阿尔法·双因子")).toBeInTheDocument();
  const draftBadge = screen.getByText("草稿未发布");
  expect(draftBadge).toBeInTheDocument();
  expect(draftBadge.className).toContain("border-dashed");
  expect(draftBadge.className).not.toContain("bg-warn-surface");
  expect(screen.queryByText("历史策略")).not.toBeInTheDocument();
  const partialCount = screen.getByText("2/3 入口");
  expect(partialCount).toBeInTheDocument();
  expect(partialCount.className).toContain("text-muted-foreground");
  expect(partialCount.className).not.toContain("text-warn-fg");
  const overviewStrip = screen.getByRole("region", { name: "工作流态势概览" });
  expect(overviewStrip.querySelector(".text-warn-fg")).toBeNull();
  const livePartialBtn = screen.getByRole("button", { name: /实盘：部分\(1\/3\)/ });
  expect(livePartialBtn.className).toContain("text-info-fg");
  expect(livePartialBtn.className).not.toContain("bg-warn-surface");
  expect(livePartialBtn.querySelector('[data-env-dot="live"]')).not.toBeNull();
  const simAllBtn = screen.getByRole("button", { name: /模拟：全允许/ });
  expect(simAllBtn.className).toContain("bg-sim-surface");
  expect(simAllBtn.className).toContain("text-sim-fg");
  expect(simAllBtn.className).not.toContain("bg-warn-surface");
  expect(simAllBtn.querySelector('[data-env-dot="simulated"]')).not.toBeNull();

  // 展开入口明细面板，可查看各入口状态、单入口启停及单独操作交易许可
  await user.click(screen.getByRole("button", { name: "展开 阿尔法·双因子 的入口明细" }));
  expect(await screen.findByRole("button", { name: "早盘选股" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "午盘调仓" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "尾盘风控" })).toBeInTheDocument();
  expect(
    screen.getByLabelText("入口 早盘选股 实盘：允许", { selector: "button" }).querySelector('[data-env-dot="live"]'),
  ).not.toBeNull();
  expect(
    screen.getByLabelText("入口 早盘选股 模拟：禁止", { selector: "button" }).querySelector('[data-env-dot="off"]'),
  ).not.toBeNull();
  await user.click(screen.getByRole("button", { name: "恢复入口 午盘调仓" }));
  await waitFor(() => {
    expect(entryActionSpy).toHaveBeenCalledWith("w1", "e2", "resume");
  });
  await user.click(screen.getByLabelText("入口 早盘选股 实盘：允许", { selector: "button" }));
  await waitFor(() => {
    expect(entryAuthSpy).toHaveBeenCalledWith("w1", "e1", "live", false);
  });
  await user.click(screen.getByLabelText("入口 午盘调仓 实盘：禁止", { selector: "button" }));
  await user.click(await screen.findByRole("button", { name: "确认允许入口实盘提交" }));
  await waitFor(() => {
    expect(entryAuthSpy).toHaveBeenCalledWith("w1", "e2", "live", true);
  });
  await user.click(screen.getByRole("button", { name: "收起 阿尔法·双因子 的入口明细" }));

  const activeFilterBtn = screen.getByRole("button", { name: /全部活跃\s*5/ });
  const pausedFilterBtn = screen.getByRole("button", { name: /已暂停\s*1/ });
  const archivedFilterBtn = screen.getByRole("button", { name: /已归档\s*1/ });
  expect(activeFilterBtn).toHaveAttribute("aria-pressed", "true");
  expect(activeFilterBtn).toHaveAttribute("data-pressed");
  expect(activeFilterBtn.className).toContain("data-pressed:bg-card");

  await user.click(pausedFilterBtn);
  expect(pausedFilterBtn).toHaveAttribute("aria-pressed", "true");
  expect(activeFilterBtn).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByText("尾盘低吸")).toBeInTheDocument();
  expect(screen.queryByText("阿尔法·双因子")).not.toBeInTheDocument();

  await user.click(archivedFilterBtn);
  expect(archivedFilterBtn).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("历史策略")).toBeInTheDocument();
  expect(screen.getByLabelText("查看 历史策略", { selector: "button" })).toBeInTheDocument();
  expect(screen.queryByText("尾盘低吸")).not.toBeInTheDocument();

  await user.click(activeFilterBtn);
  expect(activeFilterBtn).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("阿尔法·双因子")).toBeInTheDocument();
  expect(screen.getByLabelText("编排 阿尔法·双因子", { selector: "button" })).toBeInTheDocument();
  expect(screen.getByLabelText("查看 阿尔法·双因子 的运行记录", { selector: "button" })).toBeInTheDocument();
  expect(screen.getByLabelText("更多操作：阿尔法·双因子", { selector: "button" })).toBeInTheDocument();

  const search = screen.getByLabelText("搜索工作流");
  await user.type(search, "北向");
  expect(screen.queryByText("阿尔法·双因子")).not.toBeInTheDocument();
  expect(screen.getByText("北向跟踪")).toBeInTheDocument();

  await user.click(screen.getByLabelText("置顶 北向跟踪", { selector: "button" }));
  expect(screen.getByLabelText("取消置顶 北向跟踪", { selector: "button" })).toHaveAttribute("aria-pressed", "true");

  await user.click(screen.getByLabelText("暂停调度 北向跟踪", { selector: "button" }));
  await waitFor(() => {
    expect(actionSpy).toHaveBeenCalledWith("w5", "pause");
  });

  await user.click(screen.getByRole("button", { name: /实盘：全禁止/ }));
  const confirmBtn = await screen.findByRole("button", { name: "确认允许实盘提交" });
  await user.click(confirmBtn);
  await waitFor(() => {
    expect(authSpy).toHaveBeenCalledWith("w5", "live", true);
  });
  expect(onChanged).toHaveBeenCalled();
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
  const liveSummary = (await screen.findByText("实盘：部分(1/2)")).closest("span")!;
  expect(liveSummary.querySelector('[data-env-dot="live"]')).not.toBeNull();
  const simAllowedSummary = (await screen.findByText("模拟：全允许")).closest("span")!;
  expect(simAllowedSummary.querySelector('[data-env-dot="simulated"]')).not.toBeNull();
  expect(document.querySelector(".bg-warn")).toBeNull();

  fireEvent.change(input, { target: { value: "竞价" } });
  fireEvent.keyDown(input, { key: "Enter" });

  await waitFor(() => {
    expect(window.location.hash).toBe("#/workflows/w2");
  });
});
