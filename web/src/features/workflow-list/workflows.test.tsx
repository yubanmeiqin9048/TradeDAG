import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderPage, renderWithRouter as render, startAt } from "@/test/router";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import {
  api,
  type EntryImpact,
  type EntryOverview,
  type FormulaSnapshot,
  type GraphNode,
  type Member,
  type NodeResult,
  type NodeType,
  type Plan,
  type Revision,
  type Run,
} from "@/shared/api/resources";
import { getNodeTypes } from "@/shared/lib/field-catalog";
import { constantOperand, formulaOperand } from "@/features/workflow-editor/lib/graph";
import { LiveProvider } from "@/shared/hooks/use-live";
import { toast } from "@/shared/ui/toast";
import { fakeEventSource, FakeEventSource } from "@/test/event-source";
import { selectOption } from "@/test/ui";
import { ApiError } from "@/shared/api/client";
import { GraphEditor } from "@/features/workflow-editor";
import { RunDetail, WorkflowsPage, type NodeCatalog } from "./workflows-page";

const NOW = "2026-11-29T01:30:00+00:00";

function pickNodeTypes(...kinds: string[]): NodeType[] {
  const wanted = new Set(kinds);
  return getNodeTypes().filter((t) => wanted.has(t.kind));
}

const RUN: Run = {
  run_id: "run-0001",
  workflow_id: "wf-1",
  revision_id: "rev-1",
  entry_id:"entry-1", node_ids:["n-filter","n-sort"], run_seconds:300, result_seconds:60, plan_seconds:60,
  trigger_id: "trig-1",
  scheduled_at: null,
  chain_path: [],
  details_pruned: false,
  started_at: NOW,
  deadline: "2026-11-29T01:35:00+00:00",
  ended_at: "2026-11-29T01:30:05+00:00",
  status: "succeeded",
};

const CATALOG: NodeCatalog = {
  strategies: [
    {
      plugin_id: "niulai",
      plugin_name: "Niulai",
      available: true,
      reason: null,
      strategies: [{ plugin_id: "niulai", strategy_id: "auction_long", name: "竞价长龙", point_in_time: true }],
    },
  ],
  units: [
    {
      unit_id: "u1",
      config: { name: "主板单元", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
      archived: false,
      cash: "100000",
      reserved_cash: "0",
      environment: "live",
      submission_paused: false,
      occupied_holding_quota: 1,
      blockers: [],
    },
  ],
};

const FORMULA: FormulaSnapshot["definition"] = {
  formula_id: "f1",
  name: "技术 · 涨幅",
  text: "涨幅:1;",
  parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 60 }],
  outputs: [{ name: "涨幅", kind: "number" }],
  archived: false,
  builtin: false,
};

const FORMULA_USE = {
  formula_id: "f1",
  outputs: ["涨幅"],
  parameters: { N: constantOperand(5) },
  inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 120 },
};

const FILTER_NODE: GraphNode = {
  node_id: "n-filter",
  x: 0,
  y: 0,
  enabled: true,
  name: "",
  config: {
    kind: "route",
    match_mode: "exclusive",
    show_other: true,
    unit_ids: [],
    rules: [
      {
        port_id: "rule-1",
        name: "满足",
        custom_name: false, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "compare",
              left: formulaOperand(FORMULA_USE, "涨幅"),
              comparison: { operator: "gt", threshold: constantOperand(3), upper: null },
            },
          ],
        },
      },
    ],
    show_incomputable: false,
  },
};

const SORT_NODE: GraphNode = {
  node_id: "n-sort",
  x: 100,
  y: 0,
  enabled: true,
  name: "",
  config: {
    kind: "sort",
    method: "weighted",
    terms: [
      {
        value: formulaOperand(FORMULA_USE, "涨幅"),
        direction: "descending",
        weight: 2,
      },
    ],
  },
};

const SNAP: FormulaSnapshot = {
  snapshot_id: "snap-1",
  run_id: RUN.run_id,
  definition: FORMULA,
  use: FORMULA_USE,
};

startAt("/workflows");
afterEach(() => {
  toast.clear();
  vi.restoreAllMocks();
});

function connectPorts(
  container: HTMLElement,
  srcNode: string,
  srcPort: string,
  tgtNode: string,
  tgtPort: string,
) {
  const outHandle = container.querySelector(
    `[data-port-node='${srcNode}'][data-port-id='${srcPort}']`,
  ) as HTMLElement;
  const inHandle = container.querySelector(
    `[data-port-node='${tgtNode}'][data-port-id='${tgtPort}']`,
  ) as HTMLElement;
  expect(outHandle).not.toBeNull();
  expect(inHandle).not.toBeNull();
  const prev = document.elementFromPoint;
  document.elementFromPoint = () => inHandle;
  try {
    fireEvent.click(outHandle);
    fireEvent.click(inHandle);
  } finally {
    document.elementFromPoint = prev;
  }
}

function historyPage() {
  const page = <T,>(items: T[]) => ({ items, total: items.length, refreshed_at: NOW });
  const old = { ...RUN, entry_id: "alpha", node_ids: ["shared"] };
  const recent = { ...old, run_id: "run-0002", entry_id: "beta", revision_id: "rev-2" };
  const shared: GraphNode = {
    node_id: "shared",
    x: 280,
    y: 40,
    enabled: true,
    name: "",
    config: { kind: "source", plugin_id: "niulai", strategy_id: "auction_long" },
  };
  const entry = (id: string, name: string, y: number): GraphNode => ({
    node_id: id, x: 16, y, enabled: true,
    name: "",
    config: { kind: "trigger", name, schedule: { mode: "manual" }, run_seconds: 300, result_seconds: 60, plan_seconds: 60 },
  });
  const start = (id: string) => ({
    edge_id: id,
    source_node_id: id,
    source_port_id: "start",
    target_node_id: "shared",
    target_port_id: "start",
    kind: "start" as const,
  });
  const original: Revision = {
    workflow_id: old.workflow_id, revision_id: old.revision_id,
    graph: { nodes: [entry("alpha", "原始入口", 48), entry("beta", "备用入口", 136), shared], edges: [start("alpha"), start("beta")] },
  };
  const current: Revision = {
    workflow_id: recent.workflow_id, revision_id: recent.revision_id,
    graph: { nodes: [entry("beta", "新版入口", 40), shared], edges: [start("beta")] },
  };
  vi.spyOn(api, "workflows").mockResolvedValue(page([{
    workflow_id: old.workflow_id, name: "两轮历史", revision_id: current.revision_id,
    paused: true, live_authorized: false, simulated_authorized: false, archived: false,
    entry_count: 1, live_authorized_entries: 0, simulated_authorized_entries: 0, running_entries: 0, run_state: "paused",
    has_draft: false,
  }]));
  const revision = vi.spyOn(api, "revision").mockImplementation(async (_, id) => id === old.revision_id ? original : current);
  vi.spyOn(api, "workflowRuns").mockResolvedValue(page([recent, old]));
  vi.spyOn(api, "run").mockImplementation(async id => id === old.run_id ? old : recent);
  vi.spyOn(api, "entries").mockResolvedValue(page([]));
  vi.spyOn(api, "formulas").mockResolvedValue(page([]));
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  vi.spyOn(api, "strategies").mockResolvedValue(CATALOG.strategies);
  vi.spyOn(api, "nodeTypes").mockResolvedValue(pickNodeTypes("trigger", "source"));
  vi.spyOn(api, "runResults").mockImplementation(async id => page([{
    run_id: id, result_id: id + "-result", node_id: "shared", status: "succeeded",
    total: id === old.run_id ? 3 : 7, skipped_total: 0, input_total: id === old.run_id ? 3 : 7,
    deadline: RUN.deadline, inputs: [], snapshot_ids: [], set_stats: [], problem: null, submission_problem: null,
    ports: [{
      result_id: id + "-result", run_id: id, node_id: "shared", port_id: "out", status: "succeeded",
      total: id === old.run_id ? 3 : 7, skipped_total: 0, input_total: 0,
    }],
    position_limit_actions: [],
  }]));
  HTMLElement.prototype.scrollTo = vi.fn();
  window.location.hash = "#/workflows/wf-1/runs/run-0001";
  return { revision, original, current };
}

function entryControl(id: string): EntryOverview {
  return {
    entry_id: id, name: id, paused: false, live_authorized: false, simulated_authorized: false, schedule: {mode: "manual"},
    next_scheduled_at: null, schedule_problem: null, current_run_id: null,
    latest_skip: null, skip_count: 0, queued_event_count: 0, loop_blocked_event_count: 0,
  };
}

it("总览按全部入口分页显示实盘与模拟提交许可，部分允许时可按环境批量允许或禁止", async () => {
  historyPage();
  const items = [entryControl("首页入口"), { ...entryControl("第二页入口"), live_authorized: true }];
  vi.mocked(api.entries).mockImplementation(async (_, query) => ({
    items: [items[query?.offset ?? 0]], total: items.length, refreshed_at: NOW,
  }));
  renderPage(<WorkflowsPage />);
  const livePerm = await screen.findByText("实盘：部分允许");
  expect(livePerm).toBeInTheDocument();
  expect(livePerm.parentElement?.querySelector('[data-env-dot="live"]')).not.toBeNull();
  const simPerm = screen.getByText("模拟：全禁止");
  expect(simPerm).toBeInTheDocument();
  expect(simPerm.parentElement?.querySelector('[data-env-dot="off"]')).not.toBeNull();
  const pausedBanner = screen.getByText(/全部入口已暂停：不按计划触发/).parentElement;
  expect(pausedBanner?.className).toContain("text-muted-foreground");
  expect(pausedBanner?.className).not.toContain("text-warn");
  fireEvent.click(screen.getByRole("button", { name: "触发入口" }));
  expect(within(await screen.findByRole("region", { name: "第二页入口" })).getByRole("switch", { name: "允许实盘提交" })).toBeChecked();
  expect(within(screen.getByRole("region", { name: "首页入口" })).getByRole("switch", { name: "允许实盘提交" })).not.toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "关闭抽屉" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  const batchBtn = screen.getByRole("button", { name: "提交许可" });
  expect(batchBtn).toBeEnabled();
  fireEvent.click(batchBtn);
  expect(await screen.findByRole("menuitem", { name: "全部允许实盘提交" })).toBeInTheDocument();
  expect(screen.getByRole("menuitem", { name: "全部禁止实盘提交" })).toBeInTheDocument();
  expect(screen.getByRole("menuitem", { name: "全部允许模拟提交" })).toBeInTheDocument();
});

it("按环境批量允许需确认，两种批量操作都会立即同步入口开关与工作流状态且互不干扰", async () => {
  historyPage();
  let items = [entryControl("甲"), { ...entryControl("乙"), live_authorized: true }];
  const workflow = {
    workflow_id: "wf-1", name: "两轮历史", revision_id: "rev-2", paused: false, archived: false,
    live_authorized: false, simulated_authorized: false,
    entry_count: 2, live_authorized_entries: 1, simulated_authorized_entries: 0, running_entries: 2, run_state: "running" as const,
    has_draft: false,
  };
  vi.mocked(api.workflows).mockImplementation(async () => ({ items: [workflow], total: 1, refreshed_at: NOW }));
  vi.mocked(api.entries).mockImplementation(async () => ({ items, total: items.length, refreshed_at: NOW }));
  const authorize = vi.spyOn(api, "authorizeWorkflow").mockImplementation(async (_, environment, authorized) => {
    items = items.map((entry) =>
      environment === "live"
        ? { ...entry, live_authorized: authorized }
        : { ...entry, simulated_authorized: authorized },
    );
    if (environment === "live") workflow.live_authorized = authorized;
    else workflow.simulated_authorized = authorized;
    return workflow;
  });
  const authorizeEntry = vi.spyOn(api, "authorizeEntry");
  renderPage(<WorkflowsPage />);
  await screen.findByText("实盘：部分允许");
  const batchBtn = screen.getByRole("button", { name: "提交许可" });
  fireEvent.click(batchBtn);
  fireEvent.click(await screen.findByRole("menuitem", { name: "全部允许实盘提交" }));
  const dialog = within(await screen.findByRole("alertdialog"));
  expect(dialog.getByText("允许「两轮历史」的全部入口实盘提交？")).toBeInTheDocument();
  expect(dialog.getByText(/自动提交节点将直接执行/)).toBeInTheDocument();
  fireEvent.click(dialog.getByRole("button", { name: "取消" }));
  expect(authorize).not.toHaveBeenCalled();

  fireEvent.click(batchBtn);
  fireEvent.click(await screen.findByRole("menuitem", { name: "全部允许实盘提交" }));
  const workflowReads = vi.mocked(api.workflows).mock.calls.length;
  fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "确认允许实盘提交" }));
  expect(await screen.findByText("实盘：全允许")).toBeInTheDocument();
  expect(screen.getByText("模拟：全禁止")).toBeInTheDocument();
  expect(authorize).toHaveBeenCalledWith("wf-1", "live", true);
  expect(vi.mocked(api.workflows).mock.calls.length).toBeGreaterThan(workflowReads);
  fireEvent.click(screen.getByRole("button", { name: "触发入口" }));
  (await screen.findAllByRole("switch", { name: "允许实盘提交" })).forEach((permission) => expect(permission).toBeChecked());
  (screen.getAllByRole("switch", { name: "允许模拟提交" })).forEach((permission) => expect(permission).not.toBeChecked());
  fireEvent.click(screen.getByRole("button", { name: "关闭抽屉" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

  fireEvent.click(batchBtn);
  fireEvent.click(await screen.findByRole("menuitem", { name: "全部禁止实盘提交" }));
  expect(await screen.findByText("实盘：全禁止")).toBeInTheDocument();
  expect(authorize).toHaveBeenCalledWith("wf-1", "live", false);
  expect(authorizeEntry).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "触发入口" }));
  (await screen.findAllByRole("switch", { name: "允许实盘提交" })).forEach((permission) => expect(permission).not.toBeChecked());
});

it("空图显示实盘与模拟全禁止，但不能批量变更提交许可", async () => {
  historyPage();
  renderPage(<WorkflowsPage />);
  expect(await screen.findByText("实盘：全禁止")).toBeInTheDocument();
  expect(screen.getByText("模拟：全禁止")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "提交许可" })).not.toBeInTheDocument();
});

it("入口甲结果未知时，入口乙成功及修订切换后仍按甲原身份重试", async () => {
  historyPage();
  let revision = "r1";
  vi.mocked(api.workflows).mockImplementation(async () => ({
    items: [{
      workflow_id: "wf-1", name: "买卖", paused: false, live_authorized: false, simulated_authorized: false,
      archived: false, revision_id: revision, entry_count: 2, live_authorized_entries: 0, simulated_authorized_entries: 0, running_entries: 2, run_state: "running",
      has_draft: false,
    }],
    total: 1, refreshed_at: NOW,
  }));
  vi.mocked(api.entries).mockResolvedValue({items: [entryControl("甲"), entryControl("乙")], total: 2, refreshed_at: NOW});
  const trigger = vi.spyOn(api, "triggerRun")
    .mockRejectedValueOnce(new ApiError(503, {code: "commit_unknown", message: "回应丢失"}))
    .mockResolvedValue(RUN);
  const first = renderPage(<WorkflowsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "触发入口" }));
  const a = within(await screen.findByRole("region", {name: "甲"}));
  fireEvent.click(a.getByRole("button", {name: "立即运行"}));
  expect(await a.findByRole("button", {name: "按原身份重试"})).toBeEnabled();
  const original = trigger.mock.calls[0];
  const b = within(screen.getByRole("region", {name: "乙"}));
  fireEvent.click(b.getByRole("button", {name: "立即运行"}));
  await waitFor(() => expect(trigger).toHaveBeenCalledTimes(2));
  expect(trigger.mock.calls[1][0]).not.toEqual(original[0]);
  first.unmount();
  revision = "r2";
  renderPage(<WorkflowsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "触发入口" }));
  const again = within(await screen.findByRole("region", {name: "甲"}));
  fireEvent.click(again.getByRole("button", {name: "按原身份重试"}));
  await waitFor(() => expect(trigger.mock.calls[2]).toEqual(original));
  expect(original.slice(1)).toEqual(["wf-1", "甲", "r1"]);
  fireEvent.click(await screen.findByRole("button", { name: "触发入口" }));
  const reopened = within(await screen.findByRole("region", { name: "甲" }));
  fireEvent.click(await reopened.findByRole("button", {name: "立即运行"}));
  await waitFor(() => expect(trigger.mock.calls[3].slice(1)).toEqual(["wf-1", "甲", "r2"]));
  expect(trigger.mock.calls[3][0]).not.toBe(original[0]);
});

it("从历史轮次切换入口时画布、未参与节点和共享结果均取自所选轮次，编排使用当前草稿", async () => {
  historyPage();
  renderPage(<WorkflowsPage />);
  const oldCanvas = within(await screen.findByRole("region", { name: "轮次原修订画布" }));
  expect(oldCanvas.getByText("原始入口")).toBeInTheDocument();
  expect(oldCanvas.getByText("备用入口")).toBeInTheDocument();
  expect(oldCanvas.getByText("未参与本轮")).toBeInTheDocument();
  expect(await oldCanvas.findByText("候选 3")).toBeInTheDocument();
  expect(screen.queryByText("新版入口")).not.toBeInTheDocument();

  const runSidebar = within(screen.getByRole("complementary", { name: "轮次记录列表" }));
  fireEvent.click(await runSidebar.findByRole("button", { name: /beta/ }));
  await waitFor(() => expect(screen.queryByText("原始入口")).not.toBeInTheDocument());
  const recentCanvas = within(await screen.findByRole("region", { name: "轮次原修订画布" }));
  expect(await recentCanvas.findByText("候选 7")).toBeInTheDocument();
  expect(recentCanvas.getByText("新版入口")).toBeInTheDocument();
  expect(screen.queryByText("候选 3")).not.toBeInTheDocument();

  fireEvent.click(runSidebar.getByRole("button", { name: /alpha/ }));
  await screen.findByText("原始入口");

  fireEvent.click(screen.getByRole("tab", { name: "编排" }));
  await screen.findByText("新版入口");
  fireEvent.click(screen.getByRole("button", { name: "添加节点" }));
  const palette = await screen.findByRole("dialog", { name: "节点面板" });
  fireEvent.click(within(palette).getByRole("button", { name: /^触发入口/ }));
  fireEvent.change(screen.getByRole("textbox", { name: "入口名称" }), { target: { value: "正在编辑" } });
  expect(screen.getByText("正在编辑")).toBeInTheDocument();
  expect(screen.queryByText("候选 3")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "轮次原修订画布" })).not.toBeInTheDocument();
});

it("全屏工作室编排与运行记录共享目录查询，切到运行记录后订阅轮次实时刷新", async () => {
  historyPage();
  window.location.hash = "#/workflows/wf-1";
  renderPage(<LiveProvider source={fakeEventSource}><WorkflowsPage /></LiveProvider>);
  await screen.findByRole("button", { name: "发布新修订" });
  expect(api.strategies).toHaveBeenCalledTimes(1);
  expect(api.units).toHaveBeenCalledTimes(1);
  expect(api.formulas).toHaveBeenCalledTimes(1);
  expect(api.runResults).not.toHaveBeenCalled();

  const source = FakeEventSource.instances.at(-1)!;
  await act(async () => source.emit("open"));
  const unitsBefore = vi.mocked(api.units).mock.calls.length;
  await act(async () => source.emit("change", '["account","runs"]'));
  expect(vi.mocked(api.units).mock.calls.length).toBeGreaterThan(unitsBefore);
  expect(api.runResults).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("tab", { name: /运行记录/ }));
  await screen.findByRole("region", { name: "轮次原修订画布" });
  expect(api.runResults).toHaveBeenCalled();
  const runsBefore = vi.mocked(api.workflowRuns).mock.calls.length;
  await act(async () => source.emit("change", '["runs"]'));
  expect(vi.mocked(api.workflowRuns).mock.calls.length).toBeGreaterThan(runsBefore);
});

it("原修订读取失败时指出轮次与修订，切换到可读轮次才显示画布", async () => {
  const { revision, current } = historyPage();
  revision.mockImplementation(async (_, id) => {
    if (id === current.revision_id) return current;
    throw new ApiError(503, { code: "read_failed", message: "数据库读取失败" });
  });
  renderPage(<WorkflowsPage />);
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("run-0001");
  expect(alert).toHaveTextContent("rev-1");
  expect(alert).toHaveTextContent("数据库读取失败");
  expect(screen.queryByRole("region", { name: "轮次原修订画布" })).not.toBeInTheDocument();
  expect(screen.queryByText("新版入口")).not.toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "本轮节点结果" })).not.toBeInTheDocument();

  const runSidebar = within(screen.getByRole("complementary", { name: "轮次记录列表" }));
  fireEvent.click(await runSidebar.findByRole("button", { name: /beta/ }));
  const canvas = within(await screen.findByRole("region", { name: "轮次原修订画布" }));
  expect(await canvas.findByText("候选 7")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("事件连接可用且轮次仍在运行时刷新已完成的分支", async () => {
  vi.useFakeTimers();
  try {
    const result: NodeResult = {
      result_id: "part", node_id: FILTER_NODE.node_id, run_id: RUN.run_id, status: "waiting",
      total: 0, skipped_total: 0, input_total: 0, deadline: RUN.deadline,
      inputs: [], snapshot_ids: [], set_stats: [], problem: null, submission_problem: null,
      ports: [
        { result_id: "part", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "rule-1", status: "waiting", total: 0, skipped_total: 0 , input_total: 0},
        { result_id: "part", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "other", status: "waiting", total: 0, skipped_total: 0 , input_total: 0},
      ],
      position_limit_actions: [],
    };
    const load = vi.spyOn(api, "runResults").mockImplementation(async () => ({
      items: [{...result}], total: 1, refreshed_at: NOW,
    }));
    render(<LiveProvider source={fakeEventSource}>
      <RunDetail run={{...RUN, status: "running", ended_at: null}} graph={{nodes: [FILTER_NODE], edges: []}}
        kindName={() => "条件分流"} catalog={CATALOG} />
    </LiveProvider>);
    await act(async () => FakeEventSource.instances.at(-1)!.emit("open"));
    result.status = "succeeded";
    result.total = 3;
    const previous = load.mock.calls.length;
    await act(async () => vi.advanceTimersByTimeAsync(5000));
    expect(load).toHaveBeenCalledTimes(previous);
    await act(async () => FakeEventSource.instances.at(-1)!.emit("change", '["runs"]'));
    expect(load.mock.calls.length).toBeGreaterThan(previous);
    expect(screen.getByRole("region", { name: "轮次原修订画布" })).toHaveTextContent("已分流 3");
  } finally {
    vi.useRealTimers();
  }
});

it("轮次结果面板按节点条件差异化展示，并以名称和带市场前缀的代码显示成员", async () => {
  const results: NodeResult[] = [
    {
      result_id: "res-filter",
      run_id: RUN.run_id,
      node_id: FILTER_NODE.node_id,
      status: "succeeded",
      total: 2,
      skipped_total: 0,
      input_total: 2,
      deadline: RUN.deadline,
      inputs: [],
      snapshot_ids: [SNAP.snapshot_id], set_stats: [],
      problem: null,
      submission_problem: null,
      ports: [
        { result_id: "res-filter", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "rule-1", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
        { result_id: "res-filter", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "other", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
      ],
      position_limit_actions: [],
    },
    {
      result_id: "res-sort",
      run_id: RUN.run_id,
      node_id: SORT_NODE.node_id,
      status: "succeeded",
      total: 1,
      skipped_total: 0,
      input_total: 1,
      deadline: RUN.deadline,
      inputs: [],
      snapshot_ids: [SNAP.snapshot_id], set_stats: [],
      problem: null,
      submission_problem: null,
      ports: [{
        result_id: "res-sort", run_id: RUN.run_id, node_id: SORT_NODE.node_id, port_id: "out",
        status: "succeeded", total: 1, skipped_total: 0, input_total: 0,
      }],
      position_limit_actions: [],
    },
  ];
  const filterMembers: Member[] = [
    {
      subject: { market: "SH", code: "600000", name: "浦发银行" },
      source_ids: ["auction_long"],
      outputs: { [SNAP.snapshot_id]: { 涨幅: 5.2 } },
      evaluations: [{
        port_id: "rule-1",
        status: "matched",
        condition: { kind: "group", status: "matched", combine: "all", items: [{ kind: "compare", status: "matched", combine: null, items: [], problem: null, measurement: null }], problem: null, measurement: null },
      }],
      score: null,
      rank: null,
      sort_node_id: null,
      shares: null,
      holdings: [], unit_ids: [],
      problem: null,
      trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
    },
  ];
  const sortMembers: Member[] = [
    {
      subject: { market: "SH", code: "600000", name: "浦发银行" },
      source_ids: ["auction_long"],
      outputs: { [SNAP.snapshot_id]: { 涨幅: 5.2 } },
      evaluations: [],
      score: 100,
      rank: 1,
      sort_node_id: SORT_NODE.node_id,
      shares: null,
      holdings: [], unit_ids: [],
      problem: null,
      trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
    },
  ];

  vi.spyOn(api, "runResults").mockResolvedValue({
    items: results,
    total: results.length,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "portMembers").mockImplementation(async (_runId, nodeId) => ({
    items: nodeId === FILTER_NODE.node_id ? filterMembers : sortMembers,
    total: 1,
    refreshed_at: NOW,
  }));
  vi.spyOn(api, "snapshot").mockResolvedValue(SNAP);

  render(
    <RunDetail
      run={RUN}
      graph={{ nodes: [FILTER_NODE, SORT_NODE], edges: [] }}
      kindName={(k) => ({ route: "条件分流", sort: "排序" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  expect(screen.queryByRole("table", { name: "本轮节点结果" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "汇总表" })).not.toBeInTheDocument();
  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /条件分流 2/ }));

  const drawerEl = await screen.findByRole("dialog");
  await waitFor(() => expect(document.activeElement).toBe(drawerEl));
  expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  const drawer = within(drawerEl);
  expect(await drawer.findByRole("button", { name: "追溯成员 浦发银行 SH600000" })).toBeInTheDocument();
  expect(drawer.getByText("条件分流规则")).toBeInTheDocument();
  expect(drawer.getByText("1. 满足：涨幅(5) > 3")).toBeInTheDocument();
  expect(drawer.getByRole("tab", { name: /满足.*1/ })).toBeInTheDocument();
  expect(drawer.getByRole("tab", { name: /其他.*1/ })).toBeInTheDocument();
  expect(drawer.getByRole("tab", { name: "不可计算 0" })).toBeInTheDocument();
  expect(drawer.getByText("条件（全部）")).toBeInTheDocument();

  fireEvent.click(drawer.getByRole("button", { name: "下一节点" }));
  expect(await drawer.findByText("排序规则（加权评分）")).toBeInTheDocument();
  expect(drawer.getByText("1. 涨幅(5) ↓降序 · 权重 2")).toBeInTheDocument();
  expect(drawer.getByText("名次")).toBeInTheDocument();
  expect(drawer.getByText("综合分")).toBeInTheDocument();
  expect(drawer.getByText("↓ 权2")).toBeInTheDocument();
  expect(drawer.queryByRole("tab", { name: /未通过/ })).not.toBeInTheDocument();
});

it("历史公式快照读取失败时保留原始原因及成员数值", async () => {
  const result: NodeResult = {
    result_id: "filter", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, status: "succeeded",
    total: 1, skipped_total: 0, input_total: 1, deadline: RUN.deadline, inputs: [],
    snapshot_ids: [SNAP.snapshot_id], set_stats: [], problem: null, submission_problem: null,
    ports: [
      { result_id: "filter", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "rule-1", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
      { result_id: "filter", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "other", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
    ],
    position_limit_actions: [],
  };
  vi.spyOn(api, "runResults").mockResolvedValue({ items: [result], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "portMembers").mockResolvedValue({ items: [{
    subject: { market: "SZ", code: "000001", name: "平安银行" }, source_ids: [],
    evaluations: [{
      port_id: "rule-1",
      status: "matched",
      condition: { kind: "group", status: "matched", combine: "all", items: [{ kind: "compare", status: "matched", combine: null, items: [], problem: null, measurement: null }], problem: null, measurement: null },
    }],
    outputs: { [SNAP.snapshot_id]: { 涨幅: 6.8 } }, score: null, rank: null, sort_node_id: null, shares: null, holdings: [], unit_ids: [], problem: null, trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
  }], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "snapshot").mockRejectedValue(new ApiError(503, { code: "read_failed", message: "快照读取失败" }));
  render(<RunDetail run={RUN} graph={{ nodes: [FILTER_NODE], edges: [] }} kindName={k => k} catalog={CATALOG} />);
  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /条件分流 1/ }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(await drawer.findByText(/快照读取失败/)).toBeInTheDocument();
  expect(drawer.getByText("6.8")).toBeInTheDocument();
  expect(drawer.queryByText("1. 满足：涨幅(5) > 3")).not.toBeInTheDocument();
});

it("翻页读取所选节点的成员，切换出口或结果类别从第一页开始", async () => {
  const result: NodeResult = {
    result_id: "filter-page", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, status: "succeeded",
    total: 102, skipped_total: 0, input_total: 102, deadline: RUN.deadline, inputs: [], snapshot_ids: [], set_stats: [],
    problem: null, submission_problem: null,
    ports: [
      { result_id: "filter-page", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "rule-1", status: "succeeded", total: 101, skipped_total: 0 , input_total: 0},
      { result_id: "filter-page", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "other", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
    ],
    position_limit_actions: [],
  };
  vi.spyOn(api, "runResults").mockResolvedValue({ items: [result], total: 1, refreshed_at: NOW });
  const stock = (i: number): Member => ({
    subject: { market: "SZ", code: String(i).padStart(6, "0"), name: `成员${i}` }, source_ids: [],
    evaluations: [], outputs: {}, score: null, rank: null, sort_node_id: null, shares: null, holdings: [], unit_ids: [], problem: null, trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
  });
  const members = Array.from({length: 101}, (_, i) => stock(i + 1));
  const membersSpy = vi.spyOn(api, "portMembers").mockImplementation(async (_runId, _nodeId, portId, _kind, { offset = 0, limit = 100, order = "asc" }) => {
    const base = portId === "rule-1" ? members : [stock(202)];
    const items = order === "desc" ? [...base].reverse() : base;
    return { items: items.slice(offset, offset + limit), total: items.length, refreshed_at: NOW };
  });
  render(<RunDetail run={RUN} graph={{ nodes: [FILTER_NODE], edges: [] }} kindName={k => k} catalog={CATALOG} />);
  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /条件分流 102/ }));
  const drawer = within(await screen.findByRole("dialog"));
  await drawer.findByText("成员1");
  fireEvent.click(drawer.getByRole("button", { name: "下一页" }));
  expect(await drawer.findByText("成员101")).toBeInTheDocument();
  expect(drawer.queryByText("成员1")).not.toBeInTheDocument();
  await selectOption(drawer.getByRole("combobox", { name: "每页条数" }), "20 项/页");
  await waitFor(() =>
    expect(membersSpy).toHaveBeenLastCalledWith(
      RUN.run_id,
      FILTER_NODE.node_id,
      "rule-1",
      "members",
      { offset: 0, limit: 20, order: "asc" },
      expect.any(AbortSignal),
    ),
  );
  expect(await drawer.findByText("成员1")).toBeInTheDocument();
  const jumpInput = drawer.getByRole("textbox", { name: "跳转页码" });
  fireEvent.change(jumpInput, { target: { value: "3" } });
  fireEvent.keyDown(jumpInput, { key: "Enter" });
  expect(await drawer.findByText("成员41")).toBeInTheDocument();
  expect(membersSpy).toHaveBeenLastCalledWith(
    RUN.run_id,
    FILTER_NODE.node_id,
    "rule-1",
    "members",
    { offset: 40, limit: 20, order: "asc" },
    expect.any(AbortSignal),
  );
  fireEvent.click(drawer.getByRole("button", { name: "当前顺序，点击切换为倒序" }));
  await waitFor(() =>
    expect(membersSpy).toHaveBeenLastCalledWith(
      RUN.run_id,
      FILTER_NODE.node_id,
      "rule-1",
      "members",
      { offset: 0, limit: 20, order: "desc" },
      expect.any(AbortSignal),
    ),
  );
  expect(await drawer.findByText("成员101")).toBeInTheDocument();
  fireEvent.click(drawer.getByRole("tab", { name: /其他.*1/ }));
  expect(await drawer.findByText("成员202")).toBeInTheDocument();
  expect(drawer.queryByText("成员101")).not.toBeInTheDocument();
});

const RULE: Plan["rule"] = {
  priority: 0,
  pricing: { mode: "fixed", price: "10", rank: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
  confirmation: "manual",
  shortage_policy: "best_effort",
  opening_auction: false,
  closing_auction: false,
  pre_submit: false,
};

it("轮次详情按实际截止显示来源超时原因和本轮固定期限", async () => {
  const node: GraphNode = {
    node_id: "source", x: 0, y: 0, enabled: true, name: "", config: {kind: "source", plugin_id: "niulai", strategy_id: "auction_long"},
  };
  const run: Run = {...RUN, status: "failed", run_seconds: 180, result_seconds: 41, plan_seconds: 19,
    started_at: "2026-11-29T01:29:00Z", deadline: "2026-11-29T01:32:00Z", node_ids: [node.node_id]};
  vi.spyOn(api, "runResults").mockResolvedValue({
    items: [{
      result_id: "source-result", run_id: run.run_id, node_id: node.node_id, status: "timed_out",
      total: 0, skipped_total: 0, input_total: 0, deadline: NOW, inputs: [], snapshot_ids: [], set_stats: [], submission_problem: null,
      ports: [{
        result_id: "source-result", run_id: run.run_id, node_id: node.node_id, port_id: "out",
        status: "timed_out", total: 0, skipped_total: 0, input_total: 0,
      }],
      problem: {code: "timeout", message: "已到来源等待截止时间", workflow_id: run.workflow_id, node_id: node.node_id,
        entry_id: run.entry_id, revision_id: run.revision_id, current_run_id: null, expected_revision_id: null, current_revision_id: null, edge_id: null,
        field: null, formula_id: null, output: null, subject: null, line: null, column: null, function: null, parameter: null},
      position_limit_actions: [],
    }], total: 1, refreshed_at: NOW,
  });
  render(<RunDetail run={run} graph={{nodes: [node], edges: []}} kindName={k => k} catalog={CATALOG} />);
  fireEvent.click(screen.getByRole("button", { name: "节点总览" }));
  const drawer = within(await screen.findByRole("dialog"));
  const overview = within(await drawer.findByRole("list", { name: "本轮节点总览" }));
  expect(await overview.findByText("已到来源等待截止时间")).toBeInTheDocument();
  expect(overview.getByText("截止 09:30:00")).toBeInTheDocument();
  expect(drawer.getByText(/截止 09:32:00/)).toBeInTheDocument();
  expect(screen.getByText(/最长轮次 180 秒 · 实时结果 41 秒 · 计划 19 秒/)).toBeInTheDocument();
});

it("未授权时买入节点显示没有提交及其原因", async () => {
  const node: GraphNode = {
    node_id: "buy", x: 0, y: 0, enabled: true, name: "", config: { kind: "trade", action: "buy", unit_scope: "fixed", unit_ids: ["u1"], sizing: { mode: "fixed_shares", value: constantOperand(100, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false }, rule: RULE },
  };
  vi.spyOn(api, "runResults").mockResolvedValue({
    items: [{
      result_id: "res-buy", run_id: RUN.run_id, node_id: node.node_id, status: "succeeded", total: 1,
      skipped_total: 0, input_total: 1, deadline: RUN.deadline, inputs: [], snapshot_ids: [], set_stats: [], problem: null,
      ports: [],
      submission_problem: {
        entry_id: RUN.entry_id, current_run_id: null, code: "unauthorized", message: "本轮未获提交授权", workflow_id: RUN.workflow_id, node_id: node.node_id,
        expected_revision_id: null, current_revision_id: null, revision_id: null, edge_id: null, field: null, formula_id: null,
        output: null, subject: null, line: null, column: null, function: null, parameter: null,
      },
      position_limit_actions: [],
    }],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "batches").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  render(<RunDetail run={{...RUN,node_ids:[node.node_id]}} graph={{nodes:[node],edges:[]}} kindName={(k) => k} catalog={CATALOG} />);
  fireEvent.click(screen.getByRole("button", { name: "节点总览" }));
  const drawer = within(await screen.findByRole("dialog"));

  expect(await drawer.findByText("未提交 · 本轮未获提交授权")).toBeInTheDocument();
  expect(within(drawer.getByRole("list", { name: "本轮节点总览" })).getByText("意图已计算")).toBeInTheDocument();
  expect(screen.queryByText("成功", { exact: true })).not.toBeInTheDocument();
});

it("买卖节点区分计算和执行，合并计划也显示在参与节点上", async () => {
  const nodes: GraphNode[] = [
    { node_id: "buy", x: 0, y: 0, enabled: true, name: "", config: { kind: "trade", action: "buy", unit_scope: "fixed", unit_ids: ["u1"], sizing: { mode: "fixed_shares", value: constantOperand(100, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false }, rule: RULE } },
    { node_id: "buy-merged", x: 0, y: 0, enabled: true, name: "", config: { kind: "trade", action: "buy", unit_scope: "fixed", unit_ids: ["u1"], sizing: { mode: "fixed_shares", value: constantOperand(100, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false }, rule: RULE } },
    { node_id: "sell", x: 0, y: 0, enabled: true, name: "", config: { kind: "trade", action: "sell", unit_scope: "inherit", unit_ids: [], sizing: { mode: "all", value: null, direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false }, rule: RULE } },
  ];
  const results: NodeResult[] = nodes.map(({ node_id }) => ({
    result_id: `res-${node_id}`,
    run_id: RUN.run_id,
    node_id,
    status: "succeeded",
    total: node_id === "sell" ? 2 : 1,
    skipped_total: 0,
    input_total: node_id === "sell" ? 2 : 1,
    deadline: RUN.deadline,
    inputs: [],
    snapshot_ids: [], set_stats: [],
    problem: null,
    submission_problem: null,
    ports: [],
    position_limit_actions: [],
  }));
  const position: Plan["position"] = { unit_id: "u1", security: { market: "SH", code: "600000" } };
  const plans: Plan[] = [
    {
      plan_id: "plan-buy",
      batch_id: "batch",
      main_node_id: "buy",
      intent_ids: ["buy", "buy-merged"],
      position,
      side: "buy",
      limit_price: "10",
      shares: 100,
      estimated_fee: "5",
      fee_rule: { commission_rate: "0", minimum_commission: "5", transfer_fee_rate: "0", stamp_tax_rate: "0", etf_commission_rate: "0", etf_minimum_commission: "5" },
      rule: RULE,
      input_ids: [],
      generated_at: "2026-11-20T02:00:00Z",
      deadline: RUN.deadline,
      status: "pending",
      reason: null,
      environment: "live",
      action: "buy",
      current_shares: 0,
      target_shares: 100,
      delta_shares: 100,
      source_node_ids: ["buy", "buy-merged"],
      source_actions: ["buy", "buy"],
      pricing_source_kind: "frozen",
      same_day_sellable: false,
    },
  ];
  plans.push(
    {
      ...plans[0], plan_id: "plan-sell-expired", main_node_id: "sell", intent_ids: ["sell"], side: "sell",
      status: "invalid", reason: "固定计划已过期",
    },
    {
      ...plans[0], plan_id: "plan-sell-submitted", main_node_id: "sell", intent_ids: ["sell-submitted"], side: "sell",
      status: "submitted",
    },
  );
  vi.spyOn(api, "runResults").mockResolvedValue({ items: results, total: results.length, refreshed_at: NOW });
  vi.spyOn(api, "batches").mockResolvedValue({
    items: [{
      batch_id: "batch", workflow_id: RUN.workflow_id, run_id: RUN.run_id, plan_seconds: 60,
      intents: [...results, results[2], results[0], results[2]].map((r, i) => ({
        intent_id: ["buy", "buy-merged", "sell", "sell-submitted", "blocked-buy", "blocked-sell"][i],
        result_id: r.result_id, node_id: r.node_id, sequence: i,
        position,
        action: r.node_id === "sell" ? ("sell" as const) : ("buy" as const),
        sizing: r.node_id === "sell"
          ? { mode: "all" as const, value: null, direction: "both" as const, min_delta_unit: "amount" as const, scale_with_position_limit: true, reserve_for_remaining_quota: false }
          : { mode: "fixed_shares" as const, value: constantOperand(100, "shares"), direction: "both" as const, min_delta_unit: "amount" as const, scale_with_position_limit: true, reserve_for_remaining_quota: false },
        rule: RULE, deadline: RUN.deadline, environment: "live" as const, pricing_input_ids: [],
      })),
    }],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plans").mockResolvedValue({ items: plans, total: plans.length, refreshed_at: NOW });
  vi.spyOn(api, "batchSkips").mockResolvedValue({
    items: [
      { intent_id: "blocked-buy", reason: "已有同向计划", blocking_plan_id: "previous-plan", blocking_order_id: null, conflicting_intent_ids: [], conflicting_node_ids: [] },
      { intent_id: "blocked-sell", reason: "已有反向未决原单", blocking_plan_id: null, blocking_order_id: "original-order", conflicting_intent_ids: [], conflicting_node_ids: [] },
    ],
    total: 2, refreshed_at: NOW,
  });

  render(<RunDetail run={{...RUN,node_ids:nodes.map(n=>n.node_id)}} graph={{nodes,edges:[]}} kindName={(k) => k} catalog={CATALOG} />);
  fireEvent.click(screen.getByRole("button", { name: "节点总览" }));
  const drawer = within(await screen.findByRole("dialog"));

  expect(await drawer.findAllByText("实盘 · 待人工确认（1）")).toHaveLength(2);
  expect(drawer.getByText(/实盘 · 未提交 · 计划已失效：固定计划已过期（1）.*实盘 · 已生成原单（1）/)).toBeInTheDocument();
  expect(screen.getAllByText("计算成功").length).toBeGreaterThan(0);
  const overview = within(drawer.getByRole("list", { name: "本轮节点总览" }));
  expect(overview.getAllByText("意图已计算")).toHaveLength(3);
  expect(overview.getByText("卖出意图 2")).toBeInTheDocument();
  expect(overview.getByRole("link", { name: /已有同向计划/ })).toHaveAttribute("href", "/#/plans/previous-plan");
  expect(overview.getByRole("link", { name: /已有反向未决原单/ })).toHaveAttribute("href", "/#/execution/orders/original-order");

  fireEvent.click(drawer.getByRole("tab", { name: /需关注/ }));
  expect(drawer.getByRole("list", { name: "本轮节点总览" }).querySelectorAll("li")).toHaveLength(2);
  fireEvent.click(overview.getByRole("button", { name: "查看卖出成员" }));
  expect(await drawer.findByText("卖出 · 成员明细")).toBeInTheDocument();
  fireEvent.click(drawer.getByRole("button", { name: "返回节点总览" }));
  expect(await drawer.findByRole("list", { name: "本轮节点总览" })).toBeInTheDocument();
});

it("从画布连接一个新入口，保存后手动运行并查看归属", async () => {
  const wf = {
    workflow_id: "graph", name: "同图检查", revision_id: "r1", paused: false, live_authorized: false,
    simulated_authorized: false, archived: false, entry_count: 0, live_authorized_entries: 0, simulated_authorized_entries: 0, running_entries: 0, run_state: "paused" as const,
    has_draft: false,
  };
  const source: GraphNode = {node_id:"src", x:280, y:40, enabled:true, name: "", config:{kind:"source",plugin_id:"niulai",strategy_id:"auction_long"}};
  const page = <T,>(items: T[]) => ({items,total:items.length,refreshed_at:NOW});
  let rev: Awaited<ReturnType<typeof api.revision>> = {workflow_id:wf.workflow_id,revision_id:"r1",graph:{nodes:[source],edges:[]}};
  let control: EntryOverview[] = [];
  let selected: Run;
  vi.spyOn(api,"workflows").mockImplementation(async()=>page([{...wf,revision_id:rev.revision_id}]));
  vi.spyOn(api,"revision").mockImplementation(async()=>rev);
  vi.spyOn(api,"entries").mockImplementation(async()=>page(control));
  vi.spyOn(api,"workflowRuns").mockResolvedValue(page([]));
  vi.spyOn(api,"units").mockResolvedValue(page([]));
  vi.spyOn(api,"strategies").mockResolvedValue(CATALOG.strategies);
  vi.spyOn(api,"formulas").mockResolvedValue(page([]));
  vi.spyOn(api,"runResults").mockResolvedValue(page([]));
  vi.spyOn(api, "nodeTypes").mockResolvedValue(pickNodeTypes("trigger", "source"));
  const save = vi.spyOn(api,"saveRevision").mockImplementation(async (_wid,body)=>{
    const entry = body.graph.nodes.find(n=>n.config.kind==="trigger")!;
    if (entry.config.kind !== "trigger") throw new Error("缺少入口");
    expect(entry.config).toMatchObject({run_seconds: 90, result_seconds: 25, plan_seconds: 60});
    expect(entry.config.schedule).toEqual({
      mode:"interval", seconds:45,
      windows:[{start:"09:30:00",end:"11:30:00"},{start:"13:01:05",end:"15:00:00"}],
    });
    control=[{entry_id:entry.node_id,name:"开盘检查",paused:true,live_authorized:false,simulated_authorized:false,
      schedule:entry.config.schedule,next_scheduled_at:null,schedule_problem:null,current_run_id:null,
      latest_skip:null,skip_count:0,queued_event_count:0,loop_blocked_event_count:0}];
    rev={...rev,revision_id:"r2",graph:{nodes:[source,{...entry,config:entry.config}],edges:body.graph.edges}};
    return {...rev, affected_entries: [{workflow_id:"graph", workflow_name:wf.name,
      entry_id:entry.node_id, entry_name:"开盘检查", change:"created" as const}]};
  });
  save.mockRejectedValueOnce(new ApiError(422, {
    code: "invalid", message: "来源策略不在目录中", node_id: "src", field: "strategy_id",
  }));
  const skip = {reason:"busy" as const,scheduled_at:NOW,checked_at:NOW,current_run_id:"older-run",revision_id:"r1"};
  vi.spyOn(api,"entrySkips").mockResolvedValue(page([skip]));
  vi.spyOn(api,"entryAction").mockImplementation(async ()=>{
    control=[{...control[0],paused:false,next_scheduled_at:NOW,latest_skip:skip,skip_count:1}];
    return control[0];
  });
  const authorize = vi.spyOn(api, "authorizeEntry").mockImplementation(async (_wid, _entry, environment, authorized) => {
    control = [
      environment === "live"
        ? { ...control[0], live_authorized: authorized }
        : { ...control[0], simulated_authorized: authorized },
    ];
    return control[0];
  });
  const trigger = vi.spyOn(api,"triggerRun").mockImplementation(async (_key,wid,entry_id,revision_id)=>{
    selected = { ...RUN, workflow_id: wid, entry_id, revision_id, node_ids: ["src"] };
    return selected;
  });
  vi.spyOn(api, "run").mockImplementation(async () => selected);
  vi.spyOn(api, "inspectGraph").mockImplementation(async (_wid, g) => {
    const issues = [];
    for (const n of g.nodes) {
      if (n.config.kind !== "trigger") continue;
      if (n.config.run_seconds <= 0) {
        issues.push({ code: "invalid" as const, message: "最长轮次须为正整数秒", node_id: n.node_id, field: "run_seconds" });
      }
      if (n.config.result_seconds <= 0) {
        issues.push({ code: "invalid" as const, message: "实时结果有效期须为正整数秒", node_id: n.node_id, field: "result_seconds" });
      }
      if (!g.edges.some((e) => e.source_node_id === n.node_id)) {
        issues.push({ code: "invalid" as const, message: "触发入口至少连接一条出边", node_id: n.node_id, field: "edges" });
      }
    }
    return { valid: issues.length === 0, issues, warnings: [] };
  });
  HTMLElement.prototype.scrollTo = vi.fn();
  window.location.hash = "#/workflows/graph";
  const { container } = renderPage(<WorkflowsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "添加节点" }));
  const palette = await screen.findByRole("dialog", { name: "节点面板" });
  fireEvent.click(within(palette).getByRole("button", { name: /^触发入口/ }));
  fireEvent.change(screen.getByRole("textbox",{name:"入口名称"}),{target:{value:"开盘检查"}});
  fireEvent.click(screen.getByRole("button", { name: "展开或收起执行期限" }));
  expect(screen.queryByRole("textbox", { name: "计划有效期（秒）" })).not.toBeInTheDocument();
  for (const [label, initial, value] of [
    ["最长轮次（秒）", 300, 90], ["实时结果有效期（秒）", 60, 25],
  ] as const) {
    const input = screen.getByRole("textbox", {name: label});
    expect(input).toHaveValue(String(initial));
    fireEvent.change(input, {target: {value: "0"}});
    expect((await screen.findAllByText(`${label.replace("（秒）", "")}须为正整数秒`)).length).toBeGreaterThan(0);
    fireEvent.change(input, {target: {value: String(value)}});
  }
  await selectOption(screen.getByRole("combobox", { name: "调度模式" }), "交易日指定时刻");
  fireEvent.change(screen.getByLabelText("每日指定时刻 1"), {target:{value:"09:35:07"}});
  await selectOption(screen.getByRole("combobox", { name: "调度模式" }), "交易日窗口内固定间隔");
  fireEvent.change(screen.getByLabelText("间隔秒数"), {target:{value:"45"}});
  fireEvent.click(screen.getByRole("button", { name: "添加窗口" }));
  fireEvent.change(screen.getByLabelText("窗口 2 开始"), {target:{value:"13:01:05"}});
  fireEvent.change(screen.getByLabelText("窗口 2 结束"), {target:{value:"15:00:00"}});
  await waitFor(() => expect(screen.getByRole("button",{name:"发布新修订"})).toBeDisabled());
  const newTriggerNode = [...container.querySelectorAll("[data-canvas-node]")].find(
    (el) => el.getAttribute("data-node-kind") === "trigger",
  ) as HTMLElement;
  const newTriggerId = newTriggerNode.getAttribute("data-canvas-node")!;
  connectPorts(container, newTriggerId, "start", "src", "start");
  await waitFor(() => expect(screen.getByRole("button",{name:"发布新修订"})).toBeEnabled());
  const confirm = vi.spyOn(window, "confirm");
  fireEvent.click(screen.getByRole("button",{name:"发布新修订"}));
  expect(await screen.findByText(/后端：来源策略不在目录中/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "发布新修订" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  const savedImpactBtn = await screen.findByRole("button", { name: /已保存 · 新增 1 入口/ });
  fireEvent.click(savedImpactBtn);
  const impact = within(await screen.findByRole("region", {name: "已保存的入口影响"}));
  expect(impact.getByText("新增").querySelector(".bg-info")).toBeNull();
  expect(impact.getByText(/开盘检查/)).toBeInTheDocument();
  expect(impact.getByText(/暂停且禁止提交/)).toBeInTheDocument();
  expect(confirm).not.toHaveBeenCalled();
  const entryId=control[0].entry_id;
  expect(rev.graph.edges).toMatchObject([{kind:"start",source_node_id:entryId,target_node_id:"src"}]);
  fireEvent.click(await screen.findByRole("button", { name: "触发入口" }));
  const row = within(await screen.findByRole("region",{name:"开盘检查"}));
  expect(row.getByText(/每 45 秒/)).toBeInTheDocument();
  expect(row.getByText(/13:01:05/)).toBeInTheDocument();
  expect(row.getByRole("button",{name:"立即运行"})).toBeDisabled();
  const permission = row.getByRole("switch", { name: "允许实盘提交" });
  expect(permission).not.toBeChecked();
  fireEvent.click(permission);
  const authDialog = await screen.findByRole("alertdialog");
  expect(authDialog).toHaveTextContent("允许入口「开盘检查」实盘提交？");
  expect(authDialog).toHaveTextContent("自动提交节点将直接执行");
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(within(authDialog).getByRole("button", { name: "取消" }));
  expect(authorize).not.toHaveBeenCalled();
  expect(permission).not.toBeChecked();
  fireEvent.click(permission);
  fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "确认允许实盘提交" }));
  expect(await screen.findByText("实盘：全允许")).toBeInTheDocument();
  expect(authorize).toHaveBeenCalledWith("graph", entryId, "live", true);
  expect(permission).toBeChecked();
  expect(row.getByRole("button", { name: "立即运行" })).toBeDisabled();
  fireEvent.click(permission);
  expect(await screen.findByText("实盘：全禁止")).toBeInTheDocument();
  expect(authorize).toHaveBeenCalledWith("graph", entryId, "live", false);
  expect(permission).not.toBeChecked();
  fireEvent.click(row.getByRole("button",{name:"恢复入口"}));
  await waitFor(()=>expect(row.getByRole("button",{name:"立即运行"})).toBeEnabled());
  expect(row.getByText(/下次预定.*09:30:00/)).toBeInTheDocument();
  const skipToggle = row.getByRole("button", { name: /跳过 1 次.*入口忙/, expanded: false });
  fireEvent.click(skipToggle);
  expect(await row.findByRole("button", { name: /查看当时轮次/ })).toBeInTheDocument();
  expect(skipToggle).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(skipToggle);
  expect(skipToggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(row.getByRole("button",{name:"立即运行"}));
  await waitFor(()=>expect(trigger).toHaveBeenCalledWith(expect.any(String),"graph",entryId,"r2"));
  expect(await screen.findByText(/入口 开盘检查 · 轮次/)).toBeInTheDocument();
  window.location.hash="";
}, 15000);

it("复制入口并删除原入口时，在同一次保存前说明两者的运行影响", async () => {
  const wf = {
    workflow_id: "w", name: "盘中", revision_id: "r", paused: false, live_authorized: true,
    simulated_authorized: false, archived: false, entry_count: 1, live_authorized_entries: 1, simulated_authorized_entries: 0, running_entries: 1, run_state: "running" as const,
    has_draft: false,
  };
  const source: GraphNode = { node_id: "src", x: 240, y: 0, enabled: true,
    name: "",
    config: { kind: "source", plugin_id: "niulai", strategy_id: "auction_long" } };
  const entry: GraphNode = { node_id: "original", x: 0, y: 0, enabled: true,
    name: "",
    config: { kind: "trigger", name: "观察", schedule: { mode: "manual" }, run_seconds: 300, result_seconds: 60, plan_seconds: 60 } };
  const edge = {
    edge_id: "start",
    kind: "start" as const,
    source_node_id: "original",
    source_port_id: "start",
    target_node_id: "src",
    target_port_id: "start",
  };
  const revision = { workflow_id: "w", revision_id: "r", graph: { nodes: [entry, source], edges: [edge] } };
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  const affected: EntryImpact[] = [
    { workflow_id: "w", workflow_name: "盘中", entry_id: "original", entry_name: "观察", change: "deleted" },
    { workflow_id: "w", workflow_name: "盘中", entry_id: "copy", entry_name: "观察 副本", change: "created" },
  ];
  vi.spyOn(api, "revisionImpact").mockResolvedValue(affected);
  const save = vi.spyOn(api, "saveRevision").mockResolvedValue({ ...revision, revision_id: "r2", affected_entries: affected });
  const authorize = vi.spyOn(api, "authorizeEntry");
  const confirm = vi.spyOn(window, "confirm");
  render(<GraphEditor wf={wf} revision={revision} nodeTypes={[]} onSaved={() => {}} onClose={() => {}} />);
  const originNode = document.querySelector("[data-canvas-node='original']") as HTMLElement;
  fireEvent.click(originNode);
  fireEvent.click(screen.getByRole("button", { name: "复制入口" }));
  fireEvent.click(originNode);
  fireEvent.click(screen.getByRole("button", { name: "删除节点" }));
  const previewBtn = await screen.findByRole("button", { name: /保存影响 · 删 1 \/ 增 1/ });
  expect(screen.queryByRole("region", { name: "保存影响预览" })).not.toBeInTheDocument();
  fireEvent.click(previewBtn);
  const preview = within(await screen.findByRole("region", { name: "保存影响预览" }));
  expect(preview.getByText(/中断活动轮次并使未发送计划失效/)).toBeInTheDocument();
  expect(preview.getByText(/暂停且禁止提交/)).toBeInTheDocument();
  fireEvent.click(previewBtn);
  fireEvent.click(screen.getByRole("button", { name: "保存为新修订" }));
  const savedBtn = await screen.findByRole("button", { name: /已保存 · 删 1 \/ 增 1/ });
  fireEvent.click(savedBtn);
  expect(await screen.findByRole("region", { name: "已保存的入口影响" })).toBeInTheDocument();
  expect(save).toHaveBeenCalledTimes(1);
  const { graph, expected_revision_id } = save.mock.calls[0][1];
  const copy = graph.nodes.find(n => n.config.kind === "trigger")!;
  expect(copy.node_id).not.toBe("original");
  expect(graph.edges).toMatchObject([{ kind: "start", source_node_id: copy.node_id, target_node_id: "src" }]);
  expect(expected_revision_id).toBe("r");
  expect(authorize).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();
});

it("节点结果支持在右侧抽屉中宽屏查看成员明细", async () => {
  vi.spyOn(api, "runResults").mockResolvedValue({
    items: [
      {
        result_id: "res-drawer",
        run_id: RUN.run_id,
        node_id: FILTER_NODE.node_id,
        status: "succeeded",
        total: 1,
        skipped_total: 0,
        input_total: 1,
        deadline: RUN.deadline,
        inputs: [],
        snapshot_ids: [SNAP.snapshot_id], set_stats: [],
        problem: null,
        submission_problem: null,
        ports: [{
          result_id: "res-drawer", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "rule-1",
          status: "succeeded", total: 1, skipped_total: 0, input_total: 0,
        }],
        position_limit_actions: [],
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "portMembers").mockResolvedValue({
    items: [
      {
        subject: { market: "SH", code: "600519", name: "贵州茅台" },
        source_ids: [],
        outputs: { [SNAP.snapshot_id]: { 涨幅: 4.5 } },
        evaluations: [{
          port_id: "rule-1",
          status: "matched",
          condition: { kind: "group", status: "matched", combine: "all", items: [{ kind: "compare", status: "matched", combine: null, items: [], problem: null, measurement: null }], problem: null, measurement: null },
        }],
        score: null,
        rank: null,
        sort_node_id: null,
        shares: null,
        holdings: [], unit_ids: [],
        problem: null,
        trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "snapshot").mockResolvedValue(SNAP);

  render(
    <RunDetail
      run={{ ...RUN, node_ids: [FILTER_NODE.node_id] }}
      graph={{ nodes: [FILTER_NODE], edges: [] }}
      kindName={(k) => ({ route: "条件分流" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /条件分流 1/ }));
  const drawer = await screen.findByRole("dialog");
  expect(within(drawer).getByText("条件分流 · 成员明细")).toBeInTheDocument();
  expect(await within(drawer).findByText("贵州茅台")).toBeInTheDocument();
  fireEvent.click(within(drawer).getByRole("button", { name: "关闭抽屉" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

it("结果抽屉步骤条显示各节点计数口径，且表头在自身滚动容器 top-0 吸顶不压住首行", async () => {
  const nodes: GraphNode[] = [
    { node_id: "n-source", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "auction_long" } },
    { ...FILTER_NODE, node_id: "n-filter-1" },
    { ...SORT_NODE, node_id: "n-sort" },
    { node_id: "n-take", x: 200, y: 0, enabled: true, name: "", config: { kind: "take", count: 2 } },
    { ...FILTER_NODE, node_id: "n-filter-2" },
    { node_id: "n-buy", x: 300, y: 0, enabled: true, name: "", config: { kind: "trade", action: "buy", unit_scope: "fixed", unit_ids: ["u1"], sizing: { mode: "fixed_shares", value: constantOperand(100, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false }, rule: RULE } },
    { ...FILTER_NODE, node_id: "n-filter-pending" },
  ];
  const counts = [8, 8, 8, 2, 2, 2, 0];
  const results: NodeResult[] = nodes.map((n, idx) => ({
    result_id: `res-${n.node_id}`,
    run_id: RUN.run_id,
    node_id: n.node_id,
    status: n.node_id === "n-filter-pending" ? "waiting" : "succeeded",
    total: counts[idx],
    skipped_total: 0,
    input_total: counts[idx],
    deadline: RUN.deadline,
    inputs: [],
    snapshot_ids: [SNAP.snapshot_id], set_stats: [],
    problem: null,
    submission_problem: null,
    ports: n.config.kind === "trade" ? [] : [{
      result_id: `res-${n.node_id}`,
      run_id: RUN.run_id,
      node_id: n.node_id,
      port_id: "out",
      status: n.node_id === "n-filter-pending" ? "waiting" : "succeeded",
      total: counts[idx],
      skipped_total: 0,
      input_total: counts[idx],
    }],
    position_limit_actions: [],
  }));
  const sortMembers: Member[] = [
    {
      subject: { market: "SZ", code: "002432", name: "九安医疗" },
      source_ids: ["auction_long"],
      outputs: { [SNAP.snapshot_id]: { 涨幅: 7.5 } },
      evaluations: [],
      score: 82.284,
      rank: 1,
      sort_node_id: "n-sort",
      shares: null,
      holdings: [], unit_ids: [],
      problem: null,
      trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
    },
    {
      subject: { market: "SH", code: "600000", name: "浦发银行" },
      source_ids: ["auction_long"],
      outputs: { [SNAP.snapshot_id]: { 涨幅: 5.2 } },
      evaluations: [],
      score: 71.5,
      rank: 2,
      sort_node_id: "n-sort",
      shares: null,
      holdings: [], unit_ids: [],
      problem: null,
      trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
    },
  ];

  vi.spyOn(api, "runResults").mockResolvedValue({ items: results, total: results.length, refreshed_at: NOW });
  vi.spyOn(api, "batches").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "portMembers").mockResolvedValue({ items: sortMembers, total: sortMembers.length, refreshed_at: NOW });
  vi.spyOn(api, "snapshot").mockResolvedValue(SNAP);

  render(
    <RunDetail
      run={{ ...RUN, node_ids: nodes.map((n) => n.node_id) }}
      graph={{ nodes, edges: [] }}
      kindName={(k) => ({ source: "选股来源", route: "条件分流", sort: "排序", take: "截取", buy: "买入" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const expectedLabels = ["候选 8", "条件分流 8", "已排序 8", "保留 2", "条件分流 2", "买入意图 2", "条件分流 —"];
  const stepText = (btn: HTMLElement) => Array.from(btn.querySelectorAll("span"), (el) => el.textContent).join(" ");
  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  expect(pipeline.getAllByRole("button").map(stepText)).toEqual(expectedLabels);

  fireEvent.click(pipeline.getByRole("button", { name: /已排序 8/ }));
  const drawer = await screen.findByRole("dialog");
  const drawerSteps = within(within(drawer).getByRole("navigation", { name: "抽屉步骤切换" }));
  expect(drawerSteps.getAllByRole("button").map(stepText)).toEqual(expectedLabels);

  expect(await within(drawer).findByText("九安医疗")).toBeInTheDocument();
  const table = within(drawer).getByRole("table");
  const headerRow = table.querySelector("thead tr")!;
  expect(headerRow.className).toContain("[&>th]:top-0");
  expect(headerRow.className).not.toContain("top-10");
  expect(table.parentElement?.className).toContain("overflow-auto");
  expect(table.parentElement?.className).not.toContain("overflow-x-auto");
  const bodyRows = Array.from(table.querySelectorAll("tbody tr"));
  expect(bodyRows[0]).toHaveTextContent("九安医疗");
  expect(bodyRows[0]).toHaveTextContent("82.284");
});

it("多分支运行结果按分支链路展示步骤条，并支持在底栏与抽屉中切换分支", async () => {
  const nodes: GraphNode[] = [
    { node_id: "n-source", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "auction_long" } },
    { ...FILTER_NODE, node_id: "n-main-flt" },
    { node_id: "n-buy", x: 300, y: 0, enabled: true, name: "", config: { kind: "trade", action: "buy", unit_scope: "fixed", unit_ids: ["u1"], sizing: { mode: "fixed_shares", value: constantOperand(100, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false }, rule: RULE } },
    { ...SORT_NODE, node_id: "n-var-sort" },
    { node_id: "n-var-take", x: 300, y: 120, enabled: true, name: "", config: { kind: "take", count: 2 } },
  ];
  const edges = [
    { edge_id: "e1", kind: "data" as const, source_node_id: "n-source", source_port_id: "out", target_node_id: "n-main-flt", target_port_id: "in" },
    { edge_id: "e2", kind: "data" as const, source_node_id: "n-main-flt", source_port_id: "rule-1", target_node_id: "n-buy", target_port_id: "in" },
    { edge_id: "e3", kind: "data" as const, source_node_id: "n-source", source_port_id: "out", target_node_id: "n-var-sort", target_port_id: "in" },
    { edge_id: "e4", kind: "data" as const, source_node_id: "n-var-sort", source_port_id: "out", target_node_id: "n-var-take", target_port_id: "in" },
  ];
  const runNodeIds = ["n-source", "n-var-sort", "n-main-flt", "n-var-take", "n-buy"];
  const counts: Record<string, number> = { "n-source": 8, "n-var-sort": 8, "n-main-flt": 4, "n-var-take": 2, "n-buy": 2 };
  const results: NodeResult[] = runNodeIds.map((node_id) => ({
    result_id: `res-${node_id}`,
    run_id: RUN.run_id,
    node_id,
    status: "succeeded",
    total: counts[node_id],
    skipped_total: 0,
    input_total: counts[node_id],
    deadline: RUN.deadline,
    inputs: [],
    snapshot_ids: [SNAP.snapshot_id], set_stats: [],
    problem: null,
    submission_problem: null,
    position_limit_actions: [],
    ports: node_id === "n-buy" ? [] : [{
      result_id: `res-${node_id}`,
      run_id: RUN.run_id,
      node_id,
      port_id: node_id === "n-main-flt" ? "rule-1" : "out",
      status: "succeeded",
      total: counts[node_id],
      skipped_total: 0,
      input_total: counts[node_id],
    }],
  }));

  vi.spyOn(api, "runResults").mockResolvedValue({ items: results, total: results.length, refreshed_at: NOW });
  vi.spyOn(api, "batches").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "portMembers").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "snapshot").mockResolvedValue(SNAP);

  render(
    <RunDetail
      run={{ ...RUN, node_ids: runNodeIds }}
      graph={{ nodes, edges }}
      kindName={(k) => ({ source: "选股来源", route: "条件分流", sort: "排序", take: "截取", buy: "买入" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const stepText = (btn: HTMLElement) => Array.from(btn.querySelectorAll("span"), (el) => el.textContent).join(" ");
  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  expect(pipeline.getAllByRole("button").map(stepText)).toEqual(["候选 8", "条件分流 4", "买入意图 2"]);

  const barSelect = screen.getByRole("combobox", { name: "切换管线分支" });
  await selectOption(barSelect, "分支 2 · 截取 (3)");
  expect(pipeline.getAllByRole("button").map(stepText)).toEqual(["候选 8", "已排序 8", "保留 2"]);
  await selectOption(barSelect, "买入链路 (3)");
  expect(pipeline.getAllByRole("button").map(stepText)).toEqual(["候选 8", "条件分流 4", "买入意图 2"]);

  fireEvent.click(pipeline.getByRole("button", { name: /买入意图 2/ }));
  const drawer = await screen.findByRole("dialog");
  const drawerSteps = within(within(drawer).getByRole("navigation", { name: "抽屉步骤切换" }));
  expect(drawerSteps.getAllByRole("button").map(stepText)).toEqual(["候选 8", "条件分流 4", "买入意图 2"]);
  expect(drawer).toHaveTextContent("买入链路 · 步骤 03/03");

  const drawerSelect = within(drawer).getByRole("combobox", { name: "切换抽屉分支" });
  await selectOption(drawerSelect, "分支 2 · 截取 (3)");
  expect(drawerSteps.getAllByRole("button").map(stepText)).toEqual(["候选 8", "已排序 8", "保留 2"]);
  expect(drawer).toHaveTextContent("分支 2 · 截取 · 步骤 03/03");
  expect(await within(drawer).findByText("成功空集")).toBeInTheDocument();
});

it("多出口条件分流泳道按出口命名分支、展示对应出口计数，并与抽屉端口切页双向联动且去除重复出口堆叠", async () => {
  const nodes: GraphNode[] = [
    { node_id: "src", x: 0, y: 0, enabled: true, name: "", config: { kind: "source", plugin_id: "niulai", strategy_id: "auction_long" } },
    {
      node_id: "rt",
      x: 224,
      y: 0,
      enabled: true,
      name: "",
      config: {
        kind: "route",
        match_mode: "independent",
        show_other: true,
        show_incomputable: false, unit_ids: [],
        rules: [
          {
            port_id: "r1",
            name: "涨幅≥-10%",
            custom_name: true, pass_mode: "every_match" as const,
            condition: {
              kind: "group",
              combine: "all",
              items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 10 , unit: "number"}, upper: null } }],
            },
          },
          {
            port_id: "r2",
            name: "量比≥1.2",
            custom_name: true, pass_mode: "every_match" as const,
            condition: {
              kind: "group",
              combine: "all",
              items: [{ kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "ge", threshold: { kind: "constant", value: 20 , unit: "number"}, upper: null } }],
            },
          },
        ],
      },
    },
    { node_id: "tk1", x: 480, y: 0, enabled: true, name: "", config: { kind: "take", count: 2 } },
    { node_id: "tk2", x: 480, y: 120, enabled: true, name: "", config: { kind: "take", count: 1 } },
  ];
  const edges = [
    { kind: "data" as const, edge_id: "e1", source_node_id: "src", source_port_id: "out", target_node_id: "rt", target_port_id: "in" },
    { kind: "data" as const, edge_id: "e2", source_node_id: "rt", source_port_id: "r1", target_node_id: "tk1", target_port_id: "in" },
    { kind: "data" as const, edge_id: "e3", source_node_id: "rt", source_port_id: "r2", target_node_id: "tk2", target_port_id: "in" },
  ];
  const runNodeIds = ["src", "rt", "tk1", "tk2"];
  const results: NodeResult[] = [
    {
      result_id: "res-src", run_id: RUN.run_id, node_id: "src", status: "succeeded", total: 8, skipped_total: 0, input_total: 8,
      deadline: NOW, inputs: [], snapshot_ids: [], set_stats: [], problem: null, submission_problem: null,
      ports: [{ result_id: "res-src", run_id: RUN.run_id, node_id: "src", port_id: "out", status: "succeeded", total: 8, skipped_total: 0 , input_total: 0}],
      position_limit_actions: [],
    },
    {
      result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", status: "succeeded", total: 5, skipped_total: 0, input_total: 8,
      deadline: NOW, inputs: [], snapshot_ids: [], set_stats: [], problem: null, submission_problem: null,
      ports: [
        { result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", port_id: "r1", status: "succeeded", total: 3, skipped_total: 0 , input_total: 0},
        { result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", port_id: "r2", status: "succeeded", total: 2, skipped_total: 0 , input_total: 0},
        { result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", port_id: "other", status: "succeeded", total: 3, skipped_total: 0 , input_total: 0},
        { result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", port_id: "incomputable", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
      ],
      position_limit_actions: [],
    },
    {
      result_id: "res-tk1", run_id: RUN.run_id, node_id: "tk1", status: "succeeded", total: 2, skipped_total: 0, input_total: 3,
      deadline: NOW, inputs: [], snapshot_ids: [], set_stats: [], problem: null, submission_problem: null,
      ports: [{ result_id: "res-tk1", run_id: RUN.run_id, node_id: "tk1", port_id: "out", status: "succeeded", total: 2, skipped_total: 0 , input_total: 0}],
      position_limit_actions: [],
    },
    {
      result_id: "res-tk2", run_id: RUN.run_id, node_id: "tk2", status: "succeeded", total: 1, skipped_total: 0, input_total: 2,
      deadline: NOW, inputs: [], snapshot_ids: [], set_stats: [], problem: null, submission_problem: null,
      ports: [{ result_id: "res-tk2", run_id: RUN.run_id, node_id: "tk2", port_id: "out", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0}],
      position_limit_actions: [],
    },
  ];
  vi.spyOn(api, "runResults").mockResolvedValue({ items: results, total: results.length, refreshed_at: NOW });
  vi.spyOn(api, "batches").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "portMembers").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  render(
    <RunDetail
      run={{ ...RUN, node_ids: runNodeIds }}
      graph={{ nodes, edges }}
      kindName={(k) => ({ source: "选股来源", route: "条件分流", take: "截取" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const stepText = (btn: HTMLElement) => Array.from(btn.querySelectorAll("span"), (el) => el.textContent).filter(Boolean).join(" ");
  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  expect(pipeline.getAllByRole("button").map(stepText)).toEqual(["候选 8", "涨幅≥-10% 3", "保留 2"]);

  const barSelect = screen.getByRole("combobox", { name: "切换管线分支" });
  await selectOption(barSelect, "量比≥1.2 → 截取 (3)");
  expect(pipeline.getAllByRole("button").map(stepText)).toEqual(["候选 8", "量比≥1.2 2", "保留 1"]);

  fireEvent.click(pipeline.getByRole("button", { name: /量比≥1.2 2/ }));
  const drawer = await screen.findByRole("dialog");
  expect(within(drawer).queryByText("各出口分布")).not.toBeInTheDocument();
  expect(within(drawer).queryByRole("tablist", { name: "输出端口" })).not.toBeInTheDocument();
  expect(drawer).toHaveTextContent("本出口输出");
  expect(drawer).toHaveTextContent("2. 量比≥1.2");
  expect(drawer).not.toHaveTextContent("1. 涨幅≥-10%：");
  expect(within(drawer).getByRole("button", { name: "切换其他出口" })).toBeInTheDocument();

  const drawerSelect = within(drawer).getByRole("combobox", { name: "切换抽屉分支" });
  await selectOption(drawerSelect, "涨幅≥-10% → 截取 (3)");
  expect(drawer).toHaveTextContent("1. 涨幅≥-10%");
  expect(drawer).not.toHaveTextContent("2. 量比≥1.2：");
  const drawerSteps = within(within(drawer).getByRole("navigation", { name: "抽屉步骤切换" }));
  expect(drawerSteps.getAllByRole("button").map(stepText)).toEqual(["候选 8", "涨幅≥-10% 3", "保留 2"]);

  fireEvent.click(within(drawer).getByRole("button", { name: "切换其他出口" }));
  expect(await screen.findByRole("menuitemradio", { name: /涨幅≥-10%/, checked: true })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("menuitemradio", { name: /量比≥1.2/, checked: false }));
  await waitFor(() => expect(screen.queryByRole("menu")).not.toBeInTheDocument());
  expect(drawer).toHaveTextContent("2. 量比≥1.2");
  expect(drawerSteps.getAllByRole("button").map(stepText)).toEqual(["候选 8", "量比≥1.2 2", "保留 1"]);
});

it("图编辑器存在未保存修改时通过确认弹窗决定是否放弃草稿", async () => {
  const wf = {
    workflow_id: "w", name: "草稿检查", revision_id: "r", paused: false, live_authorized: false,
    simulated_authorized: false, archived: false, entry_count: 0, live_authorized_entries: 0, simulated_authorized_entries: 0, running_entries: 0, run_state: "paused" as const,
    has_draft: false,
  };
  const revision = { workflow_id: "w", revision_id: "r", graph: { nodes: [], edges: [] } };
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  const onClose = vi.fn();
  const confirm = vi.spyOn(window, "confirm");

  render(
    <GraphEditor
      wf={wf}
      revision={revision}
      nodeTypes={pickNodeTypes("trigger")}
      onSaved={() => {}}
      onClose={onClose}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: "添加节点" }));
  const palette = await screen.findByRole("dialog", { name: "节点面板" });
  fireEvent.click(within(palette).getByRole("button", { name: /^触发入口/ }));
  fireEvent.click(screen.getByRole("button", { name: "返回运行" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(dialog).toHaveTextContent("放弃未保存的修改？");
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: "继续编辑" }));
  expect(onClose).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "返回运行" }));
  fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "放弃修改" }));
  await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
});

it("工作流列表总览展示态势指标与筛选，点击进入全屏工作室并支持抽屉管理入口与双切页", async () => {
  const wf = {
    workflow_id: "w-multi",
    name: "多入口策略",
    revision_id: "r1",
    paused: false,
    live_authorized: false,
    simulated_authorized: false,
    archived: false,
    entry_count: 3,
    live_authorized_entries: 0,
    simulated_authorized_entries: 0,
    running_entries: 3,
    run_state: "running" as const,
    has_draft: false,
  };
  const makeEntry = (idx: number): EntryOverview => ({
    entry_id: `e-${idx}`,
    name: `入口${idx}`,
    paused: false,
    live_authorized: false,
    simulated_authorized: false,
    schedule: { mode: "manual" },
    next_scheduled_at: null,
    schedule_problem: null,
    current_run_id: null,
    skip_count: 0,
    latest_skip: null,
    queued_event_count: 0,
    loop_blocked_event_count: 0,
  });
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [wf], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "nodeTypes").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  vi.spyOn(api, "workflowRuns").mockResolvedValue(empty);
  vi.spyOn(api, "entries").mockResolvedValue({
    items: [makeEntry(1), makeEntry(2), makeEntry(3)],
    total: 3,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "revision").mockResolvedValue({
    workflow_id: "w-multi",
    revision_id: "r1",
    graph: { nodes: [], edges: [] },
  });

  renderPage(<WorkflowsPage />);
  expect(await screen.findByRole("region", { name: "工作流态势概览" })).toBeInTheDocument();
  const listTable = await screen.findByRole("table");
  expect(listTable.parentElement?.className).toContain("overflow-x-auto");
  fireEvent.click(await screen.findByText("多入口策略"));

  const entryTrigger = await screen.findByRole("button", { name: "触发入口" });
  expect(screen.queryByRole("region", { name: "触发入口" })).not.toBeInTheDocument();

  fireEvent.click(entryTrigger);
  const panel = within(await screen.findByRole("region", { name: "触发入口" }));
  expect(await panel.findByRole("region", { name: "入口1" })).toBeInTheDocument();
  expect(panel.getByRole("region", { name: "入口2" })).toBeInTheDocument();
  expect(panel.getByRole("region", { name: "入口3" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "关闭抽屉" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

  fireEvent.click(screen.getByRole("tab", { name: /运行记录/ }));
  expect(await screen.findByRole("complementary", { name: "轮次记录列表" })).toBeInTheDocument();
});

it("多入口场景下支持在触发入口抽屉按名称筛选，并在常驻轮次侧栏通过下拉选择器按入口筛选轮次", async () => {
  const wf = {
    workflow_id: "w-many",
    name: "多入口策略",
    revision_id: "r1",
    paused: false,
    live_authorized: false,
    simulated_authorized: false,
    archived: false,
    entry_count: 6,
    live_authorized_entries: 1,
    simulated_authorized_entries: 0,
    running_entries: 5,
    run_state: "partial" as const,
    has_draft: false,
  };
  const entriesList: EntryOverview[] = Array.from({ length: 6 }, (_, idx) => ({
    entry_id: `e-${idx + 1}`,
    name: idx === 0 ? "早盘竞价买入" : idx === 5 ? "尾盘止盈卖出" : `盘中检查${idx + 1}`,
    paused: idx === 2,
    live_authorized: idx === 0,
    simulated_authorized: false,
    schedule: { mode: "manual" },
    next_scheduled_at: null,
    schedule_problem: null,
    current_run_id: null,
    skip_count: 0,
    latest_skip: null,
    queued_event_count: 0,
    loop_blocked_event_count: 0,
  }));
  const runsList: Run[] = [
    { ...RUN, run_id: "run-a", workflow_id: wf.workflow_id, revision_id: "r1", entry_id: "e-1", node_ids: [] },
    { ...RUN, run_id: "run-b", workflow_id: wf.workflow_id, revision_id: "r1", entry_id: "e-6", node_ids: [] },
  ];
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [wf], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "nodeTypes").mockResolvedValue([]);
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  vi.spyOn(api, "workflowRuns").mockResolvedValue({ items: runsList, total: runsList.length, refreshed_at: NOW });
  vi.spyOn(api, "runResults").mockResolvedValue(empty);
  vi.spyOn(api, "entries").mockResolvedValue({ items: entriesList, total: entriesList.length, refreshed_at: NOW });
  vi.spyOn(api, "revision").mockResolvedValue({
    workflow_id: wf.workflow_id,
    revision_id: "r1",
    graph: { nodes: [], edges: [] },
  });

  window.location.hash = "#/workflows/w-many";
  renderPage(<WorkflowsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "触发入口" }));
  const entryPanel = within(await screen.findByRole("region", { name: "触发入口" }));
  expect(entryPanel.getByText(/1 实盘允许 · 1 暂停/)).toBeInTheDocument();

  const searchInput = entryPanel.getByRole("textbox", { name: "筛选触发入口" });
  fireEvent.change(searchInput, { target: { value: "尾盘" } });
  expect(entryPanel.getByRole("region", { name: "尾盘止盈卖出" })).toBeInTheDocument();
  expect(entryPanel.queryByRole("region", { name: "早盘竞价买入" })).not.toBeInTheDocument();
  fireEvent.click(entryPanel.getByRole("button", { name: "清空入口筛选" }));
  expect(entryPanel.getByRole("region", { name: "早盘竞价买入" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "关闭抽屉" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

  fireEvent.click(screen.getByRole("tab", { name: /运行记录/ }));
  const runsPanel = within(await screen.findByRole("complementary", { name: "轮次记录列表" }));
  const user = userEvent.setup();
  const filter = runsPanel.getByRole("combobox", { name: "按入口筛选轮次" });
  await user.click(filter);
  expect(await screen.findByRole("option", { name: "全部入口" })).toBeInTheDocument();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(filter).toHaveAttribute("aria-expanded", "false"));
  expect(runsPanel.getByRole("button", { name: /早盘竞价买入/ })).toBeInTheDocument();
  expect(runsPanel.getByRole("button", { name: /尾盘止盈卖出/ })).toBeInTheDocument();
  await selectOption(runsPanel.getByRole("combobox", { name: "按入口筛选轮次" }), "尾盘止盈卖出");
  expect(runsPanel.getByRole("button", { name: /尾盘止盈卖出/ })).toBeInTheDocument();
  expect(runsPanel.queryByRole("button", { name: /早盘竞价买入/ })).not.toBeInTheDocument();
});

it("进入运行记录时默认选中最新轮次，支持侧栏切换历史轮次并一键切回编排", async () => {
  historyPage();
  window.location.hash = "#/workflows/wf-1/runs";
  renderPage(<WorkflowsPage />);

  const runSidebar = within(await screen.findByRole("complementary", { name: "轮次记录列表" }));
  expect(runSidebar.getByRole("button", { name: /beta/ })).toHaveAttribute("aria-current", "true");
  const recentCanvas = within(await screen.findByRole("region", { name: "轮次原修订画布" }));
  expect(await recentCanvas.findByText("候选 7")).toBeInTheDocument();

  fireEvent.click(runSidebar.getByRole("button", { name: /alpha/ }));
  await waitFor(() => expect(screen.queryByText("候选 7")).not.toBeInTheDocument());
  const oldCanvas = within(await screen.findByRole("region", { name: "轮次原修订画布" }));
  expect(await oldCanvas.findByText("候选 3")).toBeInTheDocument();
  expect(oldCanvas.getByText("原始入口")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "回到当前修订" }));
  expect(await screen.findByRole("button", { name: "发布新修订" })).toBeInTheDocument();
  expect(await screen.findByText("新版入口")).toBeInTheDocument();
});

it("旧修订轮次上下文条采用可换行自适应布局，避免期限说明遮挡修订标签与返回按钮", async () => {
  const triggerNode: GraphNode = {
    node_id: "e1",
    x: 0,
    y: 0,
    enabled: true,
    name: "",
    config: { kind: "trigger", name: "卖出入口", schedule: { mode: "manual" }, run_seconds: 300, result_seconds: 60, plan_seconds: 60 },
  };
  const runResultsSpy = vi.spyOn(api, "runResults").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  render(
    <RunDetail
      run={{ ...RUN, entry_id: "e1", revision_id: "a40a1234", node_ids: ["e1"] }}
      graph={{ nodes: [triggerNode], edges: [] }}
      kindName={(k) => k}
      catalog={CATALOG}
      currentRevisionId="rev-curr"
    />,
  );
  await waitFor(() => expect(runResultsSpy).toHaveBeenCalled());

  const heading = screen.getByRole("heading", { name: /入口 卖出入口 · 轮次/ });
  const strip = heading.parentElement;
  expect(strip).not.toBeNull();
  expect(strip).toHaveClass("flex-wrap", "min-h-9");
  expect(strip).not.toHaveClass("h-9");

  const meta = screen.getByText(/最长轮次 300 秒 · 实时结果 60 秒 · 计划 60 秒/).closest("p");
  expect(meta).not.toBeNull();
  expect(meta).toHaveClass("flex-wrap", "basis-full");
  expect(meta).not.toHaveClass("min-w-0");

  expect(screen.getByText(/旧修订 r-A40A/i)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "回到当前修订" })).toBeInTheDocument();
});

it("节点结果面板收敛通过态绿色噪点，仅对未满足条件标红，并按节点类型精简抽屉指标与分类栏", async () => {
  const signalFormula: FormulaSnapshot["definition"] = {
    formula_id: "f-sig",
    name: "板块排除",
    text: "OUT:1;",
    parameters: [],
    outputs: [{ name: "OUT", kind: "signal" }],
    archived: false,
    builtin: false,
  };
  const signalSnap: FormulaSnapshot = {
    snapshot_id: "snap-sig",
    run_id: RUN.run_id,
    definition: signalFormula,
    use: {
      formula_id: "f-sig",
      outputs: ["OUT"],
      parameters: {},
      inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
    },
  };
  const filterNode: GraphNode = {
    node_id: "n-filter-mix",
    x: 0,
    y: 0,
    enabled: true,
    name: "",
    config: {
      kind: "route",
      match_mode: "exclusive",
      show_other: true,
      unit_ids: [],
      rules: [
        {
          port_id: "rule-1",
          name: "满足",
          custom_name: false, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "any",
            items: [
              FILTER_NODE.config.kind === "route"
                ? FILTER_NODE.config.rules[0]!.condition.items[0]!
                : { kind: "compare", left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" }, comparison: { operator: "gt", threshold: { kind: "constant", value: 0 , unit: "number"}, upper: null } },
              {
                kind: "compare",
                left: formulaOperand(signalSnap.use, "OUT"),
                comparison: { operator: "eq", threshold: constantOperand(1), upper: null },
              },
            ],
          },
        },
      ],
      show_incomputable: false,
    },
  };
  const buyNode: GraphNode = {
    node_id: "n-buy-clean",
    x: 200,
    y: 0,
    enabled: true,
    name: "",
    config: { kind: "trade", action: "buy", unit_scope: "fixed", unit_ids: ["u1"], sizing: { mode: "fixed_shares", value: constantOperand(100, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false }, rule: RULE },
  };
  const results: NodeResult[] = [
    {
      result_id: "res-filter-mix",
      run_id: RUN.run_id,
      node_id: filterNode.node_id,
      status: "succeeded",
      total: 2,
      skipped_total: 0,
      input_total: 2,
      deadline: RUN.deadline,
      inputs: [],
      snapshot_ids: [SNAP.snapshot_id, signalSnap.snapshot_id], set_stats: [],
      problem: null,
      submission_problem: null,
      ports: [{
        result_id: "res-filter-mix", run_id: RUN.run_id, node_id: filterNode.node_id, port_id: "rule-1",
        status: "succeeded", total: 2, skipped_total: 0, input_total: 0,
      }],
      position_limit_actions: [],
    },
    {
      result_id: "res-buy-clean",
      run_id: RUN.run_id,
      node_id: buyNode.node_id,
      status: "succeeded",
      total: 1,
      skipped_total: 0,
      input_total: 1,
      deadline: RUN.deadline,
      inputs: [],
      snapshot_ids: [signalSnap.snapshot_id], set_stats: [],
      problem: null,
      submission_problem: null,
      ports: [],
      position_limit_actions: [],
    },
  ];
  const filterMembers: Member[] = [
    {
      subject: { market: "SH", code: "600059", name: "古越龙山" },
      source_ids: [],
      outputs: { [SNAP.snapshot_id]: { 涨幅: 14.101 }, [signalSnap.snapshot_id]: { OUT: 1 } },
      evaluations: [{
        port_id: "rule-1",
        status: "matched",
        condition: {
          kind: "group",
          status: "matched",
          combine: "any",
          items: [
            { kind: "compare", status: "matched", combine: null, items: [], problem: null, measurement: null },
            { kind: "compare", status: "not_evaluated", combine: null, items: [], problem: null, measurement: null },
          ],
          problem: null,
          measurement: null,
        },
      }],
      score: null,
      rank: null,
      sort_node_id: null,
      shares: null,
      holdings: [], unit_ids: [],
      problem: null,
      trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
    },
    {
      subject: { market: "SH", code: "601919", name: "中远海控" },
      source_ids: [],
      outputs: { [SNAP.snapshot_id]: { 涨幅: 1.5 }, [signalSnap.snapshot_id]: { OUT: 0 } },
      evaluations: [{
        port_id: "rule-1",
        status: "not_matched",
        condition: {
          kind: "group",
          status: "not_matched",
          combine: "any",
          items: [
            { kind: "compare", status: "not_matched", combine: null, items: [], problem: null, measurement: null },
            { kind: "compare", status: "not_computable", combine: null, items: [], problem: null, measurement: null },
          ],
          problem: null,
          measurement: null,
        },
      }],
      score: null,
      rank: null,
      sort_node_id: null,
      shares: null,
      holdings: [], unit_ids: [],
      problem: null,
      trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
    },
  ];
  const buyMembers: Member[] = [
    {
      subject: { market: "SH", code: "600059", name: "古越龙山" },
      source_ids: [],
      outputs: { [signalSnap.snapshot_id]: { OUT: 1 } },
      evaluations: [],
      score: 85.382,
      rank: 1,
      sort_node_id: "n-sort",
      shares: null,
      holdings: [], unit_ids: [],
      problem: null,
      trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
    },
  ];
  const position: Plan["position"] = { unit_id: "u1", security: { market: "SH", code: "600059" } };

  vi.spyOn(api, "runResults").mockResolvedValue({ items: results, total: results.length, refreshed_at: NOW });
  vi.spyOn(api, "portMembers").mockImplementation(async (_runId, nodeId) => ({
    items: nodeId === filterNode.node_id ? filterMembers : buyMembers,
    total: nodeId === filterNode.node_id ? filterMembers.length : buyMembers.length,
    refreshed_at: NOW,
  }));
  vi.spyOn(api, "snapshot").mockImplementation(async (sid) => (sid === signalSnap.snapshot_id ? signalSnap : SNAP));
  vi.spyOn(api, "batches").mockResolvedValue({
    items: [{
      batch_id: "b-clean",
      workflow_id: RUN.workflow_id,
      run_id: RUN.run_id,
      plan_seconds: 60,
      intents: [{
        intent_id: "i-1",
        result_id: "res-buy-clean",
        node_id: buyNode.node_id,
        sequence: 0,
        position,
        action: "buy",
        sizing: { mode: "fixed_shares", value: constantOperand(100, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false },
        rule: RULE,
        deadline: RUN.deadline,
        environment: "live",
        pricing_input_ids: [],
      }],
    }],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "batchSkips").mockResolvedValue({
    items: [{ intent_id: "i-1", reason: "不在提交时段", blocking_plan_id: null, blocking_order_id: null, conflicting_intent_ids: [], conflicting_node_ids: [] }],
    total: 1,
    refreshed_at: NOW,
  });

  render(
    <RunDetail
      run={{ ...RUN, node_ids: [filterNode.node_id, buyNode.node_id] }}
      graph={{ nodes: [filterNode, buyNode], edges: [] }}
      kindName={(k) => ({ route: "条件分流", buy: "买入" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /条件分流 2/ }));
  const drawer = within(await screen.findByRole("dialog"));
  await drawer.findByText("古越龙山");

  const passIcon = drawer.getAllByLabelText("满足")[0];
  expect(passIcon.className).not.toContain("bg-ok");
  expect(passIcon.className).not.toContain("text-ok-fg");
  const failIcon = drawer.getAllByLabelText("不满足")[0];
  expect(failIcon.className).toContain("text-fail-fg");
  expect(drawer.getAllByLabelText("未求值")[0]).toBeInTheDocument();
  expect(drawer.getAllByLabelText("不可计算")[0]).toBeInTheDocument();

  const passNumCell = drawer.getByText("14.101").closest("td")!;
  expect(passNumCell.className).not.toContain("text-ok-fg");
  const failNumCell = drawer.getByText("1.5").closest("td")!;
  expect(failNumCell.className).toContain("text-fail-fg");

  const yesChip = drawer.getByText("是");
  expect(drawer.getByText("= 是")).toBeInTheDocument();
  expect(yesChip.className).toContain("font-sans");
  expect(yesChip.className).not.toContain("bg-ok");
  expect(yesChip.className).not.toContain("text-ok-fg");
  fireEvent.focus(yesChip);
  expect(await screen.findByRole("tooltip")).toHaveTextContent("是（= 是：未求值）");
  fireEvent.blur(yesChip);
  const noChip = drawer.getByText("否");
  fireEvent.focus(noChip);
  expect(await screen.findByRole("tooltip")).toHaveTextContent("否（= 是：不可计算）");
  fireEvent.blur(noChip);

  fireEvent.click(drawer.getByRole("button", { name: "下一节点" }));
  await drawer.findByText("执行跳过");
  expect(drawer.queryByRole("tablist", { name: "成员分类" })).not.toBeInTheDocument();
  expect(drawer.queryByText("未通过")).not.toBeInTheDocument();
  const buyYesChip = drawer.getByText("是");
  expect(buyYesChip.className).not.toContain("bg-ok");
  expect(buyYesChip.className).not.toContain("text-ok-fg");
});

it("多出口结果展示全部出口（含零命中与未连接）并按出口查询成员", async () => {
  const targetTake: GraphNode = { node_id: "n-take", x: 300, y: 0, enabled: true, name: "", config: { kind: "take", count: 5 } };
  const multiResult: NodeResult = {
    result_id: "res-multi",
    run_id: RUN.run_id,
    node_id: FILTER_NODE.node_id,
    status: "succeeded",
    total: 2,
    skipped_total: 0,
    input_total: 2,
    deadline: RUN.deadline,
    inputs: [],
    snapshot_ids: [], set_stats: [],
    problem: null,
    submission_problem: null,
    ports: [
      { result_id: "res-multi", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "high", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
      { result_id: "res-multi", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "low", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
      { result_id: "res-multi", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "unconnected", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
    ],
    position_limit_actions: [],
  };
  const takeResult: NodeResult = {
    result_id: "res-take",
    run_id: RUN.run_id,
    node_id: targetTake.node_id,
    status: "succeeded",
    total: 1,
    skipped_total: 0,
    input_total: 1,
    deadline: RUN.deadline,
    inputs: [],
    snapshot_ids: [], set_stats: [],
    problem: null,
    submission_problem: null,
    ports: [
      { result_id: "res-take", run_id: RUN.run_id, node_id: targetTake.node_id, port_id: "out", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
    ],
    position_limit_actions: [],
  };
  vi.spyOn(api, "runResults").mockResolvedValue({ items: [multiResult, takeResult], total: 2, refreshed_at: NOW });
  const portMembers = vi.spyOn(api, "portMembers").mockImplementation(async (_runId, _nodeId, portId) => {
    if (portId === "high") {
      return {
        items: [{
          subject: { market: "SH", code: "600000", name: "浦发银行" }, source_ids: [],
          evaluations: [], outputs: {}, score: null, rank: null, sort_node_id: null, shares: null, holdings: [], unit_ids: [], problem: null, trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
        }],
        total: 1,
        refreshed_at: NOW,
      };
    }
    if (portId === "unconnected") {
      return {
        items: [{
          subject: { market: "SZ", code: "000002", name: "万科A" }, source_ids: [],
          evaluations: [], outputs: {}, score: null, rank: null, sort_node_id: null, shares: null, holdings: [], unit_ids: [], problem: null, trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
        }],
        total: 1,
        refreshed_at: NOW,
      };
    }
    return { items: [], total: 0, refreshed_at: NOW };
  });

  render(
    <RunDetail
      run={{ ...RUN, node_ids: [FILTER_NODE.node_id, targetTake.node_id] }}
      graph={{
        nodes: [FILTER_NODE, targetTake],
        edges: [{
          edge_id: "e-high",
          source_node_id: FILTER_NODE.node_id,
          source_port_id: "high",
          target_node_id: targetTake.node_id,
          target_port_id: "in",
          kind: "data",
        }],
      }}
      kindName={(k) => ({ route: "条件分流", take: "截取" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /high 1/ }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(await drawer.findByText("浦发银行")).toBeInTheDocument();
  expect(portMembers).toHaveBeenCalledWith(RUN.run_id, FILTER_NODE.node_id, "high", "members", { offset: 0, limit: 100, order: "asc" }, expect.anything());

  const portTabs = within(drawer.getByRole("tablist", { name: "输出端口" }));
  fireEvent.click(portTabs.getByRole("tab", { name: /unconnected.*未连接.*1/ }));
  expect(await drawer.findByText("万科A")).toBeInTheDocument();
  expect(portMembers).toHaveBeenCalledWith(RUN.run_id, FILTER_NODE.node_id, "unconnected", "members", { offset: 0, limit: 100, order: "asc" }, expect.anything());

  fireEvent.click(portTabs.getByRole("tab", { name: /low.*0/ }));
  await waitFor(() =>
    expect(portMembers).toHaveBeenCalledWith(RUN.run_id, FILTER_NODE.node_id, "low", "members", { offset: 0, limit: 100, order: "asc" }, expect.anything()),
  );
  expect(drawer.queryByText("万科A")).not.toBeInTheDocument();
});

it("在历史轮次之间切换不同入口时重置抽屉状态且严格隔离原修订结果", async () => {
  historyPage();
  vi.spyOn(api, "portMembers").mockImplementation(async (runId) => ({
    items: [{
      subject: runId === "run-0001"
        ? { market: "SH", code: "600000", name: "旧入口标的" }
        : { market: "SH", code: "600519", name: "新入口标的" },
      source_ids: [],
      evaluations: [],
      outputs: {},
      score: null,
      rank: null,
      sort_node_id: null,
      shares: null,
      holdings: [], unit_ids: [],
      problem: null,
      trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
    }],
    total: 1,
    refreshed_at: NOW,
  }));

  renderPage(<WorkflowsPage />);
  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /候选 3/ }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(await drawer.findByText("旧入口标的")).toBeInTheDocument();
  fireEvent.click(drawer.getByRole("button", { name: "关闭抽屉" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

  const runSidebar = within(screen.getByRole("complementary", { name: "轮次记录列表" }));
  fireEvent.click(await runSidebar.findByRole("button", { name: /beta/ }));
  await waitFor(() => expect(within(screen.getByRole("navigation", { name: "管线节点结果" })).getByRole("button", { name: /候选 7/ })).toBeInTheDocument());
  expect(screen.queryByText("旧入口标的")).not.toBeInTheDocument();
  expect(screen.queryByText("候选 3")).not.toBeInTheDocument();
});

it("运行查看器支持直接下钻未连接的不可计算出口并展示成员原因", async () => {
  const routeResult: NodeResult = {
    result_id: "res-route-inc",
    run_id: RUN.run_id,
    node_id: FILTER_NODE.node_id,
    status: "partial",
    total: 0,
    skipped_total: 2,
    input_total: 2,
    deadline: RUN.deadline,
    inputs: [],
    snapshot_ids: [], set_stats: [],
    problem: null,
    submission_problem: null,
    ports: [
      { result_id: "res-route-inc", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "rule-1", status: "partial", total: 0, skipped_total: 2 , input_total: 0},
      { result_id: "res-route-inc", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "other", status: "partial", total: 0, skipped_total: 2 , input_total: 0},
      { result_id: "res-route-inc", run_id: RUN.run_id, node_id: FILTER_NODE.node_id, port_id: "incomputable", status: "succeeded", total: 2, skipped_total: 0 , input_total: 0},
    ],
    position_limit_actions: [],
  };
  vi.spyOn(api, "runResults").mockResolvedValue({ items: [routeResult], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "portMembers").mockImplementation(async (_runId, _nodeId, portId) => {
    if (portId === "incomputable") {
      return {
        items: [
          {
            subject: { market: "SH", code: "600001", name: "邯郸钢铁" },
            source_ids: [],
            evaluations: [],
            outputs: {},
            score: null,
            rank: null,
            sort_node_id: null,
            shares: null,
            holdings: [], unit_ids: [],
            problem: { code: "history_short", message: "历史 K 线不足 60 根" },
            trade_restricted: true, computed_fields: [], open_orders: [], cancel_actions: [],
          },
          {
            subject: { market: "SH", code: "600002", name: "齐鲁石化" },
            source_ids: [],
            evaluations: [],
            outputs: {},
            score: null,
            rank: null,
            sort_node_id: null,
            shares: null,
            holdings: [], unit_ids: [],
            problem: { code: "history_short", message: "历史 K 线不足 60 根" },
            trade_restricted: true, computed_fields: [], open_orders: [], cancel_actions: [],
          },
        ],
        total: 2,
        refreshed_at: NOW,
      };
    }
    return { items: [], total: 0, refreshed_at: NOW };
  });

  render(
    <RunDetail
      run={{ ...RUN, status: "partial", node_ids: [FILTER_NODE.node_id] }}
      graph={{ nodes: [FILTER_NODE], edges: [] }}
      kindName={(k) => ({ route: "条件分流" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /条件分流/ }));
  const drawer = within(await screen.findByRole("dialog"));
  const portTabs = within(drawer.getByRole("tablist", { name: "输出端口" }));
  fireEvent.click(portTabs.getByRole("tab", { name: /不可计算（未连接） 2/ }));
  expect(await drawer.findByText("邯郸钢铁")).toBeInTheDocument();
  expect(drawer.getByText("齐鲁石化")).toBeInTheDocument();
  expect(drawer.getAllByText("历史 K 线不足 60 根")).toHaveLength(2);
});

it("跨因子比较成员明细展示两侧实测值（含双均线与动态区间）", async () => {
  const ma5Use = {
    formula_id: "ma",
    outputs: ["均线"],
    parameters: { N: constantOperand(5) },
    inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 60 },
  };
  const ma20Use = {
    formula_id: "ma",
    outputs: ["均线"],
    parameters: { N: constantOperand(20) },
    inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 60 },
  };
  const maDef = {
    formula_id: "ma",
    name: "技术 · 均线",
    text: "均线:MA(C,N);",
    parameters: [{ name: "N", kind: "integer" as const, default: 5, minimum: 1, maximum: 120 }],
    outputs: [{ name: "均线", kind: "number" as const }],
    archived: false,
    builtin: false,
  };
  const crossNode: GraphNode = {
    node_id: "n-cross",
    x: 200,
    y: 0,
    enabled: true,
    name: "",
    config: {
      kind: "route",
      match_mode: "exclusive",
      show_other: true,
      show_incomputable: true, unit_ids: [],
      rules: [
        {
          port_id: "golden",
          name: "均线(5) > 均线(20)",
          custom_name: false, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: { kind: "formula", use: ma5Use, output: "均线" },
                comparison: {
                  operator: "gt",
                  threshold: { kind: "formula", use: ma20Use, output: "均线" },
                  upper: null,
                },
              },
            ],
          },
        },
      ],
    },
  };
  const crossResult: NodeResult = {
    result_id: "res-cross",
    run_id: RUN.run_id,
    node_id: "n-cross",
    status: "succeeded",
    total: 1,
    skipped_total: 0,
    input_total: 1,
    deadline: NOW,
    inputs: [],
    snapshot_ids: ["snap-ma5", "snap-ma20"], set_stats: [],
    problem: null,
    submission_problem: null,
    ports: [
      { result_id: "res-cross", run_id: RUN.run_id, node_id: "n-cross", port_id: "golden", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
      { result_id: "res-cross", run_id: RUN.run_id, node_id: "n-cross", port_id: "other", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
      { result_id: "res-cross", run_id: RUN.run_id, node_id: "n-cross", port_id: "incomputable", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
    ],
    position_limit_actions: [],
  };

  vi.spyOn(api, "runResults").mockResolvedValue({ items: [crossResult], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "snapshot").mockImplementation(async (id) => ({
    snapshot_id: id,
    run_id: RUN.run_id,
    definition: maDef,
    use: id === "snap-ma5" ? ma5Use : ma20Use,
  }));
  vi.spyOn(api, "portMembers").mockImplementation(async (_runId, _nodeId, portId) => {
    if (portId === "golden") {
      return {
        items: [
          {
            subject: { market: "SH", code: "600001", name: "邯郸钢铁" },
            source_ids: [],
            evaluations: [
              {
                port_id: "golden",
                status: "matched",
                condition: {
                  kind: "group",
                  status: "matched",
                  combine: "all",
                  items: [
                    {
                      kind: "compare",
                      status: "matched",
                      combine: null,
                      items: [],
                      problem: null,
                      measurement: { left_value: 13.0, right_value: 11.75, upper_value: null },
                    },
                  ],
                  problem: null,
                  measurement: null,
                },
              },
            ],
            outputs: { "snap-ma5": { 均线: 13.0 }, "snap-ma20": { 均线: 11.75 } },
            score: null,
            rank: null,
            sort_node_id: null,
            shares: null,
            holdings: [], unit_ids: [],
            problem: null,
            trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
          },
        ],
        total: 1,
        refreshed_at: NOW,
      };
    }
    return { items: [], total: 0, refreshed_at: NOW };
  });

  render(
    <RunDetail
      run={{ ...RUN, status: "succeeded", node_ids: ["n-cross"] }}
      graph={{ nodes: [crossNode], edges: [] }}
      kindName={(k) => ({ route: "条件分流" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const pipeline = within(await screen.findByRole("navigation", { name: "管线节点结果" }));
  fireEvent.click(pipeline.getByRole("button", { name: /条件分流/ }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(await drawer.findByText("邯郸钢铁")).toBeInTheDocument();
  expect(drawer.getByText(/13(\.00)? vs 11\.75/)).toBeInTheDocument();
});

it("点击运行画布出口下钻成员，选中成员高亮实际路径并展示条件树、实测值、命中出口、停止原因与五类状态", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  const priceDef: FormulaSnapshot["definition"] = {
    formula_id: "f_price",
    name: "原收盘公式",
    text: "价:C;",
    parameters: [],
    outputs: [{ name: "价", kind: "number" }],
    archived: false,
    builtin: false,
  };
  const priceUse = {
    formula_id: "f_price",
    outputs: ["价"],
    parameters: {},
    inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 10 },
  };
  const srcNode: GraphNode = {
    node_id: "src",
    x: 0,
    y: 80,
    enabled: true,
    name: "",
    config: { kind: "source", plugin_id: "niulai", strategy_id: "auction_long" },
  };
  const routeNode: GraphNode = {
    node_id: "rt",
    x: 240,
    y: 40,
    enabled: true,
    name: "",
    config: {
      kind: "route",
      match_mode: "exclusive",
      show_other: true,
      show_incomputable: false, unit_ids: [],
      rules: [
        {
          port_id: "r_high",
          name: "原高价档",
          custom_name: true, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "group",
                combine: "any",
                items: [
                  {
                    kind: "compare",
                    left: formulaOperand({ ...priceUse, outputs: ["均线"] }, "均线"),
                    comparison: { operator: "ge", threshold: constantOperand(20), upper: null },
                  },
                  {
                    kind: "compare",
                    left: formulaOperand({ ...priceUse, outputs: ["价"] }, "价"),
                    comparison: { operator: "ge", threshold: constantOperand(20), upper: null },
                  },
                ],
              },
            ],
          },
        },
        {
          port_id: "r_zero",
          name: "零命中未连档",
          custom_name: true, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: { kind: "formula", use: priceUse, output: "价" },
                comparison: { operator: "ge", threshold: { kind: "constant", value: 99 , unit: "number"}, upper: null },
              },
            ],
          },
        },
      ],
    },
  };
  const takeNode: GraphNode = {
    node_id: "take_1",
    x: 560,
    y: 60,
    enabled: true,
    name: "",
    config: { kind: "take", count: 5 },
  };
  const emptyRoute: GraphNode = {
    node_id: "rt_empty",
    x: 240,
    y: 280,
    enabled: true,
    name: "",
    config: {
      kind: "route",
      match_mode: "exclusive",
      show_other: true,
      show_incomputable: false, unit_ids: [],
      rules: [
        {
          port_id: "e1",
          name: "空输入规则",
          custom_name: true, pass_mode: "every_match" as const,
          condition: {
            kind: "group",
            combine: "all",
            items: [
              {
                kind: "compare",
                left: { kind: "formula", use: priceUse, output: "价" },
                comparison: { operator: "ge", threshold: { kind: "constant", value: 1 , unit: "number"}, upper: null },
              },
            ],
          },
        },
      ],
    },
  };
  const failedNode: GraphNode = {
    node_id: "n_fail",
    x: 560,
    y: 280,
    enabled: true,
    name: "",
    config: { kind: "sort", method: "single", terms: [{ value: formulaOperand(priceUse, "价"), direction: "descending", weight: 1 }] },
  };
  const edges = [
    { kind: "data" as const, edge_id: "e-src-rt", source_node_id: "src", source_port_id: "out", target_node_id: "rt", target_port_id: "in" },
    { kind: "data" as const, edge_id: "e-rt-take", source_node_id: "rt", source_port_id: "r_high", target_node_id: "take_1", target_port_id: "in" },
    { kind: "data" as const, edge_id: "e-other-fail", source_node_id: "rt", source_port_id: "other", target_node_id: "n_fail", target_port_id: "in" },
  ];

  const results: NodeResult[] = [
    {
      result_id: "res-src", run_id: RUN.run_id, node_id: "src", status: "succeeded",
      total: 4, skipped_total: 0, input_total: 4, deadline: NOW, inputs: [], snapshot_ids: [], set_stats: [], problem: null, submission_problem: null,
      ports: [{ result_id: "res-src", run_id: RUN.run_id, node_id: "src", port_id: "out", status: "succeeded", total: 4, skipped_total: 0 , input_total: 0}],
      position_limit_actions: [],
    },
    {
      result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", status: "partial",
      total: 3, skipped_total: 1, input_total: 4, deadline: NOW, inputs: [], snapshot_ids: ["snap-price"], set_stats: [], problem: null, submission_problem: null,
      ports: [
        { result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", port_id: "r_high", status: "partial", total: 2, skipped_total: 1 , input_total: 0},
        { result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", port_id: "r_zero", status: "partial", total: 0, skipped_total: 1 , input_total: 0},
        { result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", port_id: "other", status: "partial", total: 1, skipped_total: 1 , input_total: 0},
        { result_id: "res-rt", run_id: RUN.run_id, node_id: "rt", port_id: "incomputable", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
      ],
      position_limit_actions: [],
    },
    {
      result_id: "res-take", run_id: RUN.run_id, node_id: "take_1", status: "succeeded",
      total: 2, skipped_total: 0, input_total: 2, deadline: NOW, inputs: [], snapshot_ids: [], set_stats: [], problem: null, submission_problem: null,
      ports: [{ result_id: "res-take", run_id: RUN.run_id, node_id: "take_1", port_id: "out", status: "succeeded", total: 2, skipped_total: 0 , input_total: 0}],
      position_limit_actions: [],
    },
    {
      result_id: "res-empty", run_id: RUN.run_id, node_id: "rt_empty", status: "succeeded",
      total: 0, skipped_total: 0, input_total: 0, deadline: NOW, inputs: [], snapshot_ids: ["snap-price"], set_stats: [], problem: null, submission_problem: null,
      ports: [
        { result_id: "res-empty", run_id: RUN.run_id, node_id: "rt_empty", port_id: "e1", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
        { result_id: "res-empty", run_id: RUN.run_id, node_id: "rt_empty", port_id: "other", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
        { result_id: "res-empty", run_id: RUN.run_id, node_id: "rt_empty", port_id: "incomputable", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
      ],
      position_limit_actions: [],
    },
    {
      result_id: "res-fail", run_id: RUN.run_id, node_id: "n_fail", status: "read_failed",
      total: 0, skipped_total: 0, input_total: 0, deadline: NOW, inputs: [], snapshot_ids: [], set_stats: [],
      problem: {
        code: "read_failed", message: "公共行情服务不可用", workflow_id: RUN.workflow_id, node_id: "n_fail",
        expected_revision_id: null, current_revision_id: null, edge_id: null, field: null, formula_id: null,
        output: null, subject: null, line: null, column: null, function: null, parameter: null,
        entry_id: null, current_run_id: null, revision_id: null, port_id: null,
      },
      submission_problem: null,
      ports: [{ result_id: "res-fail", run_id: RUN.run_id, node_id: "n_fail", port_id: "out", status: "read_failed", total: 0, skipped_total: 0 , input_total: 0}],
      position_limit_actions: [],
    },
  ];

  const hitMember: Member = {
    subject: { unit_id: "u1", security: { market: "SH", code: "600000", name: "浦发银行" } },
    source_ids: ["niulai/auction_long"],
    outputs: { "snap-price": { 价: 25 } },
    matched_port_id: "r_high",
    stop_reason: "matched_rule",
    evaluations: [
      {
        port_id: "r_high",
        status: "matched",
        condition: {
          kind: "group",
          status: "matched",
          combine: "all",
          items: [
            {
              kind: "group",
              status: "matched",
              combine: "any",
              items: [
                {
                  kind: "compare",
                  status: "not_computable",
                  combine: null,
                  items: [],
                  problem: { code: "history_short", message: "均线历史不足" },
                  measurement: null,
                },
                {
                  kind: "compare",
                  status: "matched",
                  combine: null,
                  items: [],
                  problem: null,
                  measurement: { left_value: 25, right_value: 20, upper_value: null },
                },
              ],
              problem: null,
              measurement: null,
            },
          ],
          problem: null,
          measurement: null,
        },
      },
      {
        port_id: "r_zero",
        status: "not_evaluated",
        condition: {
          kind: "group",
          status: "not_evaluated",
          combine: "all",
          items: [
            {
              kind: "compare",
              status: "not_evaluated",
              combine: null,
              items: [],
              problem: null,
              measurement: null,
            },
          ],
          problem: null,
          measurement: null,
        },
      },
    ],
    score: null,
    rank: null,
    sort_node_id: null,
    shares: null,
    holdings: [], unit_ids: [],
    problem: null,
    trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
  };

  vi.spyOn(api, "runResults").mockResolvedValue({ items: results, total: results.length, refreshed_at: NOW });
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "snapshot").mockResolvedValue({
    snapshot_id: "snap-price",
    run_id: RUN.run_id,
    definition: priceDef,
    use: priceUse,
  });
  vi.spyOn(api, "portMembers").mockImplementation(async (_runId, _nodeId, portId) => {
    if (portId === "r_high") return { items: [hitMember], total: 1, refreshed_at: NOW };
    return { items: [], total: 0, refreshed_at: NOW };
  });
  const traceSpy = vi.spyOn(api, "memberTrace").mockResolvedValue({
    run_id: RUN.run_id,
    revision_id: RUN.revision_id,
    subject: hitMember.subject,
    node_ids: ["src", "rt", "take_1"],
    edge_ids: ["e-src-rt", "e-rt-take"],
    hops: [
      {
        node_id: "src", node_kind: "source", node_name: "选股来源", result_id: "res-src", result_status: "succeeded",
        port_id: "out", member_kind: "delivered", matched_port_id: null, stop_reason: null,
        evaluations: [], outputs: {}, snapshot_ids: [], rank: null, score: null, shares: null,
        source_ids: ["niulai/auction_long"], holdings: [], computed_fields: [], unit_ids: [], open_orders: [], cancel_actions: [],
        trade_restricted: false, problem: null,
      },
      {
        node_id: "rt", node_kind: "route", node_name: "条件分流", result_id: "res-rt", result_status: "partial",
        port_id: "r_high", member_kind: "delivered", matched_port_id: "r_high", stop_reason: "matched_rule",
        evaluations: hitMember.evaluations, outputs: hitMember.outputs, snapshot_ids: ["snap-price"],
        rank: null, score: null, shares: null, source_ids: ["niulai/auction_long"], holdings: [],
        computed_fields: [], unit_ids: [], open_orders: [], cancel_actions: [],
        trade_restricted: false, problem: null,
      },
      {
        node_id: "take_1", node_kind: "take", node_name: "截取", result_id: "res-take", result_status: "succeeded",
        port_id: "out", member_kind: "delivered", matched_port_id: null, stop_reason: null,
        evaluations: [], outputs: hitMember.outputs, snapshot_ids: [], rank: null, score: null, shares: null,
        source_ids: ["niulai/auction_long"], holdings: [], computed_fields: [], unit_ids: [], open_orders: [], cancel_actions: [],
        trade_restricted: false, problem: null,
      },
    ],
  });

  const { container } = render(
    <RunDetail
      run={{ ...RUN, status: "partial", node_ids: ["src", "rt", "take_1", "rt_empty", "n_fail"] }}
      graph={{ nodes: [srcNode, routeNode, takeNode, emptyRoute, failedNode], edges }}
      kindName={(k) => ({ source: "选股来源", route: "条件分流", take: "截取", sort: "排序" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  const rtCard = await waitFor(() => {
    const el = container.querySelector("[data-canvas-node='rt']") as HTMLElement | null;
    expect(el?.textContent).toContain("输入 4");
    expect(el?.querySelector("[data-route-row='r_high']")?.getAttribute("data-rule-summary")).toContain("原收盘公式");
    return el!;
  });
  const emptyCard = container.querySelector("[data-canvas-node='rt_empty']") as HTMLElement;
  expect(emptyCard.textContent).toContain("输入 0");
  expect(emptyCard.textContent).not.toContain("NaN");

  const zeroRow = rtCard.querySelector("[data-route-row='r_zero']") as HTMLElement;
  fireEvent.click(zeroRow);
  const drawer = within(await screen.findByRole("dialog"));
  expect(await drawer.findByText("成功空集")).toBeInTheDocument();

  fireEvent.click(drawer.getByRole("tab", { name: /原高价档/ }));
  const member = await drawer.findByRole("button", { name: /追溯成员 浦发银行 SH600000 · 主板单元/ });
  member.focus();
  await userEvent.keyboard("{Enter}");
  await waitFor(() => expect(traceSpy).toHaveBeenCalledWith(RUN.run_id, hitMember.subject, expect.anything()));

  await waitFor(() => {
    expect(container.querySelector("[data-canvas-node='rt']")?.getAttribute("data-path-active")).toBe("true");
    expect(container.querySelector("[data-canvas-node='take_1']")?.getAttribute("data-path-active")).toBe("true");
    expect(container.querySelector("[data-canvas-node='rt_empty']")?.getAttribute("data-path-dimmed")).toBe("true");
    expect(container.querySelector("[data-edge-id='e-rt-take']")?.getAttribute("data-edge-path-active")).toBe("true");
  });

  const traceElement = await drawer.findByTestId("member-trace-panel");
  const tracePanel = within(traceElement);
  expect(traceElement).toHaveTextContent("浦发银行 SH600000 · 主板单元");
  expect(container).toHaveTextContent("实际路径高亮：浦发银行 SH600000");
  expect(tracePanel.getByText(/命中规则后停止/)).toBeInTheDocument();
  expect(tracePanel.getByText(/25 vs 20/)).toBeInTheDocument();
  expect(tracePanel.getByText("均线历史不足")).toBeInTheDocument();
  const secondRuleCard = tracePanel.getByTestId("trace-rule-r_zero");
  expect(secondRuleCard.textContent).toContain("未求值");
  expect(secondRuleCard.textContent).not.toContain("实测");

  const widenBtn = drawer.getByRole("button", { name: "加宽抽屉" });
  fireEvent.click(widenBtn);
  expect(drawer.getByRole("button", { name: "恢复标准抽屉宽度" })).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(tracePanel.getByRole("button", { name: "展开追溯面板" }));
  expect(drawer.queryByRole("table")).not.toBeInTheDocument();
  fireEvent.click(tracePanel.getByRole("button", { name: "还原分栏视图" }));
  expect(drawer.getByRole("table")).toBeInTheDocument();

  const failCard = container.querySelector("[data-canvas-node='n_fail']") as HTMLElement;
  fireEvent.click(failCard);
  const failDrawer = within(await screen.findByRole("dialog"));
  expect(await failDrawer.findByText("节点失败")).toBeInTheDocument();
  expect(failDrawer.getAllByText(/公共行情服务不可用/).length).toBeGreaterThan(0);
});

it.each([false, true])("修改匹配模式、公式与规则后按原修订回放，原独立匹配为 %s", async (independent) => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  const priceUse = {
    formula_id: "f_hist",
    outputs: ["价"],
    parameters: {},
    inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 10 },
  };
  const origFormula: FormulaSnapshot["definition"] = {
    formula_id: "f_hist",
    name: "原冻结公式",
    text: "价:C;",
    parameters: [],
    outputs: [{ name: "价", kind: "number" }],
    archived: false,
    builtin: false,
  };
  const editedFormula: FormulaSnapshot["definition"] = {
    ...origFormula,
    name: "新修改公式",
    text: "价:C+100;",
  };
  const origRouteConfig: Extract<GraphNode["config"], { kind: "route" }> = {
    kind: "route",
    match_mode: independent ? "independent" : "exclusive",
    show_other: true,
    show_incomputable: true, unit_ids: [],
    rules: [
      {
        port_id: "r1",
        name: "原第一档",
        custom_name: true, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "compare",
              left: { kind: "formula", use: priceUse, output: "价" },
              comparison: { operator: "ge", threshold: { kind: "constant", value: 20 , unit: "number"}, upper: null },
            },
          ],
        },
      },
      {
        port_id: "r2",
        name: "原第二档",
        custom_name: true, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "compare",
              left: { kind: "formula", use: priceUse, output: "价" },
              comparison: { operator: "ge", threshold: { kind: "constant", value: 10 , unit: "number"}, upper: null },
            },
          ],
        },
      },
    ],
  };
  const origRoute: GraphNode = {
    node_id: "rt",
    x: 240,
    y: 40,
    enabled: true,
    name: "",
    config: origRouteConfig,
  };
  const newRoute: GraphNode = {
    ...origRoute,
    config: {
      ...origRouteConfig,
      match_mode: independent ? "exclusive" : "independent",
      rules: [
        { ...origRouteConfig.rules[1]!, name: "新调序二档" },
        { ...origRouteConfig.rules[0]!, name: "新改名一档" },
      ],
    },
  };
  const entryNode: GraphNode = {
    node_id: "entry-1",
    x: 0,
    y: 40,
    enabled: true,
    name: "",
    config: {
      kind: "trigger",
      name: "主入口",
      schedule: { mode: "manual" },
      run_seconds: 300,
      result_seconds: 60,
      plan_seconds: 60,
    },
  };
  const origRev: Revision = { workflow_id: "wf-1", revision_id: "rev-old", graph: { nodes: [entryNode, origRoute], edges: [] } };
  const newRev: Revision = { workflow_id: "wf-1", revision_id: "rev-new", graph: { nodes: [entryNode, newRoute], edges: [] } };
  const oldRun: Run = { ...RUN, run_id: "run-old", revision_id: "rev-old", node_ids: ["rt"] };

  const page = <T,>(items: T[]) => ({ items, total: items.length, refreshed_at: NOW });
  vi.spyOn(api, "workflows").mockResolvedValue(
    page([{
      workflow_id: "wf-1", name: "历史复盘", revision_id: "rev-new", paused: false, live_authorized: false,
      simulated_authorized: false, archived: false, entry_count: 1, live_authorized_entries: 0, simulated_authorized_entries: 0, running_entries: 1, run_state: "running",
      has_draft: false,
    }]),
  );
  vi.spyOn(api, "entries").mockResolvedValue(page([]));
  vi.spyOn(api, "workflowRuns").mockResolvedValue(page([oldRun]));
  vi.spyOn(api, "run").mockResolvedValue(oldRun);
  vi.spyOn(api, "revision").mockImplementation(async (_wid, rid) => (rid === "rev-old" ? origRev : newRev));
  vi.spyOn(api, "formulas").mockResolvedValue(page([editedFormula]));
  vi.spyOn(api, "strategies").mockResolvedValue(CATALOG.strategies);
  vi.spyOn(api, "units").mockResolvedValue(page(CATALOG.units));
  vi.spyOn(api, "nodeTypes").mockResolvedValue(pickNodeTypes("trigger", "route"));
  vi.spyOn(api, "runResults").mockResolvedValue(
    page([
      {
        result_id: "res-old-rt",
        run_id: "run-old",
        node_id: "rt",
        status: "succeeded",
        total: 1,
        skipped_total: 0,
        input_total: 1,
        deadline: NOW,
        inputs: [],
        snapshot_ids: ["snap-old"], set_stats: [],
        problem: null,
        submission_problem: null,
        ports: [
          { result_id: "res-old-rt", run_id: "run-old", node_id: "rt", port_id: "r1", status: "succeeded", total: 1, skipped_total: 0 , input_total: 0},
          { result_id: "res-old-rt", run_id: "run-old", node_id: "rt", port_id: "r2", status: "succeeded", total: independent ? 1 : 0, skipped_total: 0 , input_total: 0},
          { result_id: "res-old-rt", run_id: "run-old", node_id: "rt", port_id: "other", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
          { result_id: "res-old-rt", run_id: "run-old", node_id: "rt", port_id: "incomputable", status: "succeeded", total: 0, skipped_total: 0 , input_total: 0},
        ],
        position_limit_actions: [],
      },
    ]),
  );
  vi.spyOn(api, "snapshot").mockResolvedValue({
    snapshot_id: "snap-old",
    run_id: "run-old",
    definition: origFormula,
    use: priceUse,
  });
  const m1: Member = {
    subject: { market: "SH", code: "600009", name: "上海机场" },
    source_ids: [],
    outputs: { "snap-old": { 价: 22 } },
    matched_port_id: "r1",
    stop_reason: independent ? null : "matched_rule",
    evaluations: [
      {
        port_id: "r1",
        status: "matched",
        condition: {
          kind: "group",
          status: "matched",
          combine: "all",
          items: [
            {
              kind: "compare",
              status: "matched",
              combine: null,
              items: [],
              problem: null,
              measurement: { left_value: 22, right_value: 20, upper_value: null },
            },
          ],
          problem: null,
          measurement: null,
        },
      },
      {
        port_id: "r2",
        status: "not_evaluated",
        condition: {
          kind: "group",
          status: "not_evaluated",
          combine: "all",
          items: [
            {
              kind: "compare",
              status: "not_evaluated",
              combine: null,
              items: [],
              problem: null,
              measurement: null,
            },
          ],
          problem: null,
          measurement: null,
        },
      },
    ],
    score: null,
    rank: null,
    sort_node_id: null,
    shares: null,
    holdings: [], unit_ids: [],
    problem: null,
    trade_restricted: false, computed_fields: [], open_orders: [], cancel_actions: [],
  };
  if (independent) {
    const second = structuredClone(m1.evaluations[0]!);
    second.port_id = "r2";
    second.condition.items[0]!.measurement!.right_value = 10;
    m1.evaluations[1] = second;
  }
  vi.spyOn(api, "portMembers").mockResolvedValue(page([m1]));
  vi.spyOn(api, "memberTrace").mockResolvedValue({
    run_id: "run-old",
    revision_id: "rev-old",
    subject: m1.subject,
    node_ids: ["rt"],
    edge_ids: [],
    hops: (independent ? ["r1", "r2"] : ["r1"]).map((port_id) => ({
        node_id: "rt",
        node_kind: "route",
        node_name: "条件分流",
        result_id: "res-old-rt",
        result_status: "succeeded",
        port_id,
        member_kind: "delivered" as const,
        matched_port_id: port_id,
        stop_reason: m1.stop_reason,
        evaluations: m1.evaluations,
        outputs: m1.outputs,
        snapshot_ids: ["snap-old"], set_stats: [],
        rank: null,
        score: null,
        shares: null,
        source_ids: [],
        holdings: [],
        computed_fields: [],
        unit_ids: [],
        open_orders: [],
        cancel_actions: [],
        trade_restricted: false,
        problem: null,
      })),
  });
  HTMLElement.prototype.scrollTo = vi.fn();

  window.history.replaceState(null, "", "#/workflows/wf-1/runs/run-old");
  const { container } = renderPage(<WorkflowsPage />);

  const rtCard = await waitFor(() => {
    const el = container.querySelector("[data-canvas-node='rt']") as HTMLElement | null;
    expect(el?.querySelector("[data-route-row='r1']")?.getAttribute("data-rule-summary")).toContain("原冻结公式");
    return el!;
  });
  const rows = Array.from(rtCard.querySelectorAll("[data-rule-index]"));
  expect(rows.map((r) => r.getAttribute("data-route-row"))).toEqual(["r1", "r2"]);
  expect(rtCard.textContent).toContain("原第一档");
  const modeBadge = rtCard.querySelector("[data-route-mode]") as HTMLElement | null;
  expect(modeBadge).toHaveTextContent(independent ? "独立" : "互斥");
  expect(modeBadge?.getAttribute("data-route-summary")).toBe(
    independent ? "独立匹配 · 2 路" : "互斥匹配 · 2 路",
  );
  expect(rtCard.textContent).toContain("原第二档");
  expect(rtCard.textContent).not.toContain("新调序二档");
  expect(rtCard.querySelector("[data-route-row='r1']")?.getAttribute("data-rule-summary")).not.toContain("新修改公式");

  fireEvent.click(rows[0]!);
  const drawer = within(await screen.findByRole("dialog"));
  fireEvent.click(await drawer.findByText("上海机场"));
  const trace = within(await drawer.findByTestId("member-trace-panel"));
  expect(trace.getByText(/原冻结公式 ≥ 20/)).toBeInTheDocument();
  expect(trace.getByText(/22 vs 20/)).toBeInTheDocument();
  if (independent) {
    expect(drawer.getByText(/独立匹配允许多路命中/)).toBeInTheDocument();
    expect(trace.getByText(/22 vs 10/)).toBeInTheDocument();
    expect(trace.getByText(/命中出口：原第一档、原第二档/)).toBeInTheDocument();
    expect(rtCard.querySelectorAll("[data-port-path-active='true'][data-rule-index]")).toHaveLength(2);
  }
  expect(trace.queryByText(/新修改公式/)).not.toBeInTheDocument();
  expect(trace.queryByText(/新改名一档/)).not.toBeInTheDocument();
});

it("同轮实盘与模拟混合买入时在节点总览与抽屉明细分别显示授权计划与未授权预览计划", async () => {
  const mixedCatalog: NodeCatalog = {
    ...CATALOG,
    units: [
      {
        unit_id: "u-live",
        config: { name: "实盘主仓", max_holdings: 2, max_single_position_pct: null, base_position_limit_pct: "1" },
        archived: false,
        cash: "10000",
        reserved_cash: "0",
        environment: "live",
        submission_paused: false,
        occupied_holding_quota: 0,
        blockers: [],
      },
      {
        unit_id: "u-sim",
        config: { name: "模拟对照", max_holdings: 2, max_single_position_pct: null, base_position_limit_pct: "1" },
        archived: false,
        cash: "20000",
        reserved_cash: "0",
        environment: "simulated",
        submission_paused: false,
        occupied_holding_quota: 0,
        blockers: [],
      },
    ],
  };
  const buyNode: GraphNode = {
    node_id: "buy-mixed",
    x: 0,
    y: 0,
    enabled: true,
    name: "",
    config: { kind: "trade", action: "buy", unit_scope: "fixed", unit_ids: ["u-live", "u-sim"], sizing: { mode: "fixed_shares", value: constantOperand(200, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false }, rule: RULE },
  };
  const result: NodeResult = {
    result_id: "res-buy-mixed",
    run_id: RUN.run_id,
    node_id: buyNode.node_id,
    status: "succeeded",
    total: 1,
    skipped_total: 0,
    input_total: 1,
    deadline: RUN.deadline,
    inputs: [],
    snapshot_ids: [], set_stats: [],
    problem: null,
    submission_problem: null,
    ports: [],
    position_limit_actions: [],
  };
  const livePlan: Plan = {
    plan_id: "plan-live-1",
    batch_id: "batch-mix",
    main_node_id: buyNode.node_id,
    intent_ids: ["i-live"],
    position: { unit_id: "u-live", security: { market: "SH", code: "600000" } },
    side: "buy",
    limit_price: "10.00",
    shares: 200,
    estimated_fee: "5.00",
    fee_rule: { commission_rate: "0", minimum_commission: "5", transfer_fee_rate: "0", stamp_tax_rate: "0", etf_commission_rate: "0", etf_minimum_commission: "5" },
    rule: RULE,
    input_ids: [],
    generated_at: NOW,
    deadline: RUN.deadline,
    status: "preview",
    reason: "未获实盘提交授权，仅供预览",
    environment: "live",
    action: "buy",
    current_shares: 0,
    target_shares: 200,
    delta_shares: 200,
    source_node_ids: [buyNode.node_id],
    source_actions: ["buy"],
    pricing_source_kind: "frozen",
    same_day_sellable: false,
  };
  const simPlan: Plan = {
    ...livePlan,
    plan_id: "plan-sim-1",
    intent_ids: ["i-sim"],
    position: { unit_id: "u-sim", security: { market: "SH", code: "600000" } },
    shares: 500,
    status: "pending",
    reason: null,
    environment: "simulated",
  };
  vi.spyOn(api, "runResults").mockResolvedValue({ items: [result], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "batches").mockResolvedValue({
    items: [
      {
        batch_id: "batch-mix",
        workflow_id: RUN.workflow_id,
        run_id: RUN.run_id,
        plan_seconds: 60,
        intents: [
          {
            intent_id: "i-live",
            result_id: result.result_id,
            node_id: buyNode.node_id,
            sequence: 0,
            position: livePlan.position,
            action: "buy",
            sizing: { mode: "fixed_shares", value: constantOperand(200, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false },
            rule: RULE,
            deadline: RUN.deadline,
            environment: "live",
            pricing_input_ids: [],
          },
          {
            intent_id: "i-sim",
            result_id: result.result_id,
            node_id: buyNode.node_id,
            sequence: 0,
            position: simPlan.position,
            action: "buy",
            sizing: { mode: "fixed_shares", value: constantOperand(500, "shares"), direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: false },
            rule: RULE,
            deadline: RUN.deadline,
            environment: "simulated",
            pricing_input_ids: [],
          },
        ],
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plans").mockResolvedValue({ items: [livePlan, simPlan], total: 2, refreshed_at: NOW });
  vi.spyOn(api, "batchSkips").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "portMembers").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  render(
    <RunDetail
      run={{ ...RUN, node_ids: [buyNode.node_id] }}
      graph={{ nodes: [buyNode], edges: [] }}
      kindName={(k) => (k === "buy" ? "买入" : k)}
      catalog={mixedCatalog}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "节点总览" }));
  const drawer = within(await screen.findByRole("dialog"));
  expect(
    await drawer.findByText(/实盘 · 仅预览（未授权）：未获实盘提交授权，仅供预览（1）；模拟 · 待人工确认（1）/),
  ).toBeInTheDocument();

  fireEvent.click(drawer.getByRole("button", { name: "查看买入成员" }));
  expect(await drawer.findByText("实盘主仓")).toBeInTheDocument();
  expect(drawer.getByText("模拟对照")).toBeInTheDocument();
  expect(drawer.getByText("仅预览（未授权）")).toBeInTheDocument();
  expect(drawer.getByText("待人工确认")).toBeInTheDocument();
});

it("顶栏触发入口胶囊展示同批下次触发时间，画布触发节点直接展示状态并支持点击定位到对应入口", async () => {
  const wf = {
    workflow_id: "w-trg-preview",
    name: "双入口策略",
    revision_id: "r1",
    paused: false,
    live_authorized: true,
    simulated_authorized: false,
    archived: false,
    entry_count: 2,
    live_authorized_entries: 1,
    simulated_authorized_entries: 0,
    running_entries: 2,
    run_state: "running" as const,
    has_draft: false,
  };
  const nextIso = "2099-05-06T09:26:00+08:00";
  const entriesList: EntryOverview[] = [
    {
      entry_id: "trg-buy",
      name: "买入入口",
      paused: false,
      live_authorized: true,
      simulated_authorized: false,
      schedule: { mode: "daily", times: ["09:26:00"] },
      next_scheduled_at: nextIso,
      schedule_problem: null,
      current_run_id: null,
      latest_skip: null,
      skip_count: 0,
      queued_event_count: 0,
      loop_blocked_event_count: 0,
    },
    {
      entry_id: "trg-sell",
      name: "T+1 卖出",
      paused: false,
      live_authorized: false,
      simulated_authorized: true,
      schedule: { mode: "daily", times: ["09:26:00"] },
      next_scheduled_at: nextIso,
      schedule_problem: null,
      current_run_id: null,
      latest_skip: null,
      skip_count: 0,
      queued_event_count: 0,
      loop_blocked_event_count: 0,
    },
  ];
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [wf], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "nodeTypes").mockResolvedValue(pickNodeTypes("trigger"));
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "strategies").mockResolvedValue([]);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  vi.spyOn(api, "workflowRuns").mockResolvedValue(empty);
  vi.spyOn(api, "entries").mockResolvedValue({
    items: entriesList,
    total: 2,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "revision").mockResolvedValue({
    workflow_id: wf.workflow_id,
    revision_id: "r1",
    graph: {
      nodes: [
        {
          node_id: "trg-buy",
          x: 0,
          y: 0,
          enabled: true,
          name: "",
          config: {
            kind: "trigger",
            name: "买入入口",
            schedule: { mode: "daily", times: ["09:26:00"] },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        {
          node_id: "trg-sell",
          x: 0,
          y: 160,
          enabled: true,
          name: "",
          config: {
            kind: "trigger",
            name: "T+1 卖出",
            schedule: { mode: "daily", times: ["09:26:00"] },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
      ],
      edges: [],
    },
  });

  window.location.hash = "#/workflows/w-trg-preview";
  renderPage(<WorkflowsPage />);
  const entryButton = await screen.findByRole("button", { name: "触发入口" });
  expect(await within(entryButton).findByText("下次 05/06 09:26 ×2")).toBeInTheDocument();

  const sellCard = await waitFor(() => {
    const el = document.querySelector('[data-canvas-node="trg-sell"]');
    expect(el).not.toBeNull();
    return el as HTMLElement;
  });
  expect(within(sellCard).getByText("调度中")).toBeInTheDocument();
  expect(within(sellCard).getByText("T+1 卖出")).toBeInTheDocument();

  fireEvent.click(entryButton);
  const panel = within(await screen.findByRole("region", { name: "触发入口" }));
  expect(await panel.findByRole("region", { name: "T+1 卖出" })).toBeInTheDocument();
  expect(panel.getByRole("region", { name: "买入入口" })).toBeInTheDocument();
});

it("工作流工作室顶栏在窄容器下支持折行，提交许可胶囊不溢出挤压相邻控件", async () => {
  historyPage();
  vi.mocked(api.entries).mockResolvedValue({
    items: [entryControl("早盘入口")],
    total: 1,
    refreshed_at: NOW,
  });
  renderPage(<WorkflowsPage />);

  const batchBtn = await screen.findByRole("button", { name: "提交许可" });
  expect(batchBtn.className).toContain("shrink-0");
  expect(batchBtn.className).toContain("overflow-hidden");
  expect(batchBtn.closest("header")?.className).toContain("flex-wrap");
});

it("统一编排工作室点击节点直开检查器，双击展开三栏节点调试弹窗", async () => {
  const wf = {
    workflow_id: "w-node-preview",
    name: "全节点检视策略",
    revision_id: "rev-cur",
    paused: false,
    live_authorized: true,
    simulated_authorized: false,
    archived: false,
    entry_count: 1,
    live_authorized_entries: 1,
    simulated_authorized_entries: 0,
    running_entries: 1,
    run_state: "running" as const,
    has_draft: false,
  };
  const unit: NodeCatalog["units"][number] = {
    unit_id: "u-main",
    config: { name: "实盘主仓", max_holdings: 4, max_single_position_pct: "0.3", base_position_limit_pct: "1" },
    archived: false,
    cash: "100000.00",
    reserved_cash: "20000.00",
    environment: "live",
    submission_paused: false,
    occupied_holding_quota: 2,
    blockers: [],
  };
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "workflows").mockResolvedValue({ items: [wf], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "nodeTypes").mockResolvedValue(pickNodeTypes("trigger", "source", "trade", "take"));
  vi.spyOn(api, "units").mockResolvedValue({ items: [unit], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "strategies").mockResolvedValue(CATALOG.strategies);
  vi.spyOn(api, "watchlists").mockResolvedValue([]);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  vi.spyOn(api, "workflowRuns").mockResolvedValue(empty);
  vi.spyOn(api, "entries").mockResolvedValue({
    items: [entryControl("trg-1")],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "workflowDraft").mockResolvedValue({ workflow_id: wf.workflow_id, draft_version: 0, draft: null });
  vi.spyOn(api, "inspectGraph").mockResolvedValue({ valid: true, issues: [], warnings: [] });
  vi.spyOn(api, "revision").mockResolvedValue({
    workflow_id: wf.workflow_id,
    revision_id: "rev-cur",
    graph: {
      nodes: [
        {
          node_id: "trg-1",
          x: 0,
          y: 0,
          enabled: true,
          name: "",
          config: {
            kind: "trigger",
            name: "早盘入口",
            schedule: { mode: "manual" },
            run_seconds: 300,
            result_seconds: 60,
            plan_seconds: 60,
          },
        },
        {
          node_id: "src-1",
          x: 280,
          y: 0,
          enabled: true,
          name: "龙头池来源",
          config: { kind: "source", plugin_id: "niulai", strategy_id: "auction_long" },
        },
        {
          node_id: "buy-1",
          x: 560,
          y: 0,
          enabled: true,
          name: "主仓开仓",
          config: {
            kind: "trade",
            action: "buy",
            unit_scope: "fixed",
            unit_ids: ["u-main"],
            sizing: { mode: "equal_budget", value: { kind: "constant", value: 1, unit: "percent" }, direction: "both", min_delta_unit: "amount", scale_with_position_limit: true, reserve_for_remaining_quota: true },
            max_buy_count: 2,
            rule: RULE,
          },
        },
      ],
      edges: [
        {
          edge_id: "e1",
          source_node_id: "trg-1",
          source_port_id: "start",
          target_node_id: "src-1",
          target_port_id: "start",
          kind: "start",
        },
        {
          edge_id: "e2",
          source_node_id: "src-1",
          source_port_id: "out",
          target_node_id: "buy-1",
          target_port_id: "in",
          kind: "data",
        },
      ],
    },
  });

  window.location.hash = "#/workflows/w-node-preview";
  renderPage(<WorkflowsPage />);
  await screen.findByRole("button", { name: "发布新修订" });

  const buyCard = document.querySelector('[data-canvas-node="buy-1"]') as HTMLElement;
  expect(buyCard).not.toBeNull();
  fireEvent.click(buyCard);

  const inspector = within(await screen.findByLabelText("检查器"));
  expect(inspector.getByDisplayValue("主仓开仓")).toBeInTheDocument();

  fireEvent.doubleClick(buyCard);
  const debugDialog = within(await screen.findByRole("dialog"));
  expect(debugDialog.getByRole("region", { name: "上游输入" })).toBeInTheDocument();
  expect(debugDialog.getByRole("region", { name: "节点配置" })).toBeInTheDocument();
  expect(debugDialog.getByRole("region", { name: "试算输出" })).toBeInTheDocument();
  expect(debugDialog.getAllByRole("button", { name: "试算本节点" }).length).toBeGreaterThan(0);
});

it("运行记录侧栏支持按异常状态筛选与键盘上下键切换轮次，并在上下文条直显整轮交易产出漏斗", async () => {
  historyPage();
  const failedOld: Run = { ...RUN, run_id: "run-0001", entry_id: "alpha", node_ids: ["shared"], status: "failed" };
  const succeededRecent: Run = { ...RUN, run_id: "run-0002", entry_id: "beta", revision_id: "rev-2", node_ids: ["shared"], status: "succeeded" };
  vi.mocked(api.workflowRuns).mockResolvedValue({
    items: [succeededRecent, failedOld],
    total: 2,
    refreshed_at: NOW,
  });
  vi.mocked(api.run).mockImplementation(async (id) => (id === failedOld.run_id ? failedOld : succeededRecent));
  window.location.hash = "#/workflows/wf-1/runs";
  renderPage(<WorkflowsPage />);

  const runSidebar = within(await screen.findByRole("complementary", { name: "轮次记录列表" }));
  const betaBtn = await runSidebar.findByRole("button", { name: /beta/ });
  expect(betaBtn).toHaveAttribute("aria-current", "true");

  await act(async () => {
    betaBtn.focus();
  });
  fireEvent.keyDown(betaBtn, { key: "ArrowDown" });
  const alphaBtn = runSidebar.getByRole("button", { name: /alpha/ });
  await waitFor(() => expect(alphaBtn).toHaveAttribute("aria-current", "true"));

  fireEvent.keyDown(alphaBtn, { key: "ArrowUp" });
  await waitFor(() => expect(betaBtn).toHaveAttribute("aria-current", "true"));

  const statusFilterGroup = within(runSidebar.getByRole("group", { name: "按状态筛选轮次" }));
  fireEvent.click(statusFilterGroup.getByRole("button", { name: /异常/ }));
  expect(runSidebar.getByRole("button", { name: /alpha/ })).toBeInTheDocument();
  expect(runSidebar.queryByRole("button", { name: /beta/ })).not.toBeInTheDocument();
  fireEvent.click(statusFilterGroup.getByRole("button", { name: /全部/ }));
  expect(runSidebar.getByRole("button", { name: /beta/ })).toBeInTheDocument();
});

it("运行记录侧栏与跳过记录支持统一分页、切换每页条数与页码直跳", async () => {
  historyPage();
  const allRuns: Run[] = Array.from({ length: 65 }, (_, i) => ({
    ...RUN,
    run_id: `run-${String(i + 1).padStart(4, "0")}`,
    entry_id: "alpha",
    node_ids: ["shared"],
  }));
  const runsSpy = vi
    .mocked(api.workflowRuns)
    .mockImplementation(async (_wid, { offset = 0, limit = 50, order = "desc" } = {}) => {
      const ordered = order === "asc" ? [...allRuns].reverse() : allRuns;
      return {
        items: ordered.slice(offset, offset + limit),
        total: ordered.length,
        refreshed_at: NOW,
      };
    });
  vi.mocked(api.run).mockImplementation(
    async (rid) => allRuns.find((r) => r.run_id === rid) ?? allRuns[0]!,
  );
  const skipItems = Array.from({ length: 25 }, (_, i) => ({
    reason: "busy" as const,
    scheduled_at: `2026-11-29T01:${String(i).padStart(2, "0")}:00+00:00`,
    checked_at: NOW,
    current_run_id: `run-${String(i + 1).padStart(4, "0")}`,
    revision_id: "rev-2",
  }));
  vi.mocked(api.entries).mockResolvedValue({
    items: [
      {
        ...entryControl("alpha"),
        skip_count: skipItems.length,
        latest_skip: skipItems[0],
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });
  const skipsSpy = vi
    .spyOn(api, "entrySkips")
    .mockImplementation(async (_wid, _eid, { offset = 0, limit = 10, order = "desc" } = {}) => {
      const ordered = order === "asc" ? [...skipItems].reverse() : skipItems;
      return {
        items: ordered.slice(offset, offset + limit),
        total: ordered.length,
        refreshed_at: NOW,
      };
    });

  window.location.hash = "#/workflows/wf-1/runs/run-0001";
  renderPage(<WorkflowsPage />);

  const runSidebarEl = await screen.findByRole("complementary", { name: "轮次记录列表" });
  const runSidebar = within(runSidebarEl);
  await runSidebar.findByText((_, el) => el?.tagName === "SPAN" && el.textContent === "第 1–50 轮，共 65 轮");
  expect(runsSpy).toHaveBeenCalledWith("wf-1", { offset: 0, limit: 50, order: "desc" }, expect.any(AbortSignal));

  await selectOption(runSidebar.getByRole("combobox", { name: "每页条数" }), "20 轮/页");
  await waitFor(() =>
    expect(runsSpy).toHaveBeenLastCalledWith("wf-1", { offset: 0, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );
  await waitFor(() => {
    expect(runSidebarEl.querySelector('[data-run-item-id="run-0001"]')).not.toBeNull();
    expect(runSidebarEl.querySelector('[data-run-item-id="run-0021"]')).toBeNull();
  });

  fireEvent.click(runSidebar.getByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(runsSpy).toHaveBeenLastCalledWith("wf-1", { offset: 20, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );
  await waitFor(() => {
    expect(runSidebarEl.querySelector('[data-run-item-id="run-0021"]')).not.toBeNull();
    expect(runSidebarEl.querySelector('[data-run-item-id="run-0020"]')).toBeNull();
  });

  const jumpInput = runSidebar.getByRole("textbox", { name: "跳转页码" });
  fireEvent.change(jumpInput, { target: { value: "4" } });
  fireEvent.keyDown(jumpInput, { key: "Enter" });
  await waitFor(() =>
    expect(runsSpy).toHaveBeenLastCalledWith("wf-1", { offset: 60, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );
  await waitFor(() => {
    expect(runSidebarEl.querySelector('[data-run-item-id="run-0065"]')).not.toBeNull();
  });

  fireEvent.click(runSidebar.getByRole("button", { name: "当前最新在前，点击切换为最早在前" }));
  await waitFor(() =>
    expect(runsSpy).toHaveBeenLastCalledWith("wf-1", { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal)),
  );
  await waitFor(() => {
    expect(runSidebarEl.querySelector('[data-run-item-id="run-0065"]')).not.toBeNull();
    expect(runSidebarEl.querySelector('[data-run-item-id="run-0046"]')).not.toBeNull();
  });

  fireEvent.click(screen.getByRole("button", { name: "触发入口" }));
  const entryRow = within(await screen.findByRole("region", { name: "alpha" }));
  fireEvent.click(entryRow.getByRole("button", { name: /跳过 25 次/ }));
  expect(await entryRow.findByRole("button", { name: /抽屉查看全部（25）/ })).toBeInTheDocument();
  await waitFor(() =>
    expect(skipsSpy).toHaveBeenCalledWith("wf-1", "alpha", { offset: 0, limit: 10, order: "desc" }, expect.any(AbortSignal)),
  );
  await selectOption(entryRow.getByRole("combobox", { name: "每页条数" }), "20 条/页");
  await waitFor(() =>
    expect(skipsSpy).toHaveBeenLastCalledWith("wf-1", "alpha", { offset: 0, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );
  fireEvent.click(entryRow.getByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(skipsSpy).toHaveBeenLastCalledWith("wf-1", "alpha", { offset: 20, limit: 20, order: "desc" }, expect.any(AbortSignal)),
  );
  fireEvent.click(entryRow.getByRole("button", { name: "当前最新在前，点击切换为最早在前" }));
  await waitFor(() =>
    expect(skipsSpy).toHaveBeenLastCalledWith("wf-1", "alpha", { offset: 0, limit: 20, order: "asc" }, expect.any(AbortSignal)),
  );
});
