import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import {
  api,
  type FormulaSnapshot,
  type GraphNode,
  type Member,
  type NodeResult,
  type Plan,
  type PlanDecision,
  type Revision,
  type Run,
  type Workflow,
} from "@/api/workbench";
import { RunDetail, WorkflowDetail, type NodeCatalog } from "./workflows";

const NOW = "2026-11-29T01:30:00+00:00";

const RUN: Run = {
  run_id: "run-0001",
  workflow_id: "wf-1",
  revision_id: "rev-1",
  trigger_id: "trig-1",
  trigger_key: "manual:one",
  started_at: NOW,
  deadline: "2026-11-29T01:35:00+00:00",
  ended_at: "2026-11-29T01:30:05+00:00",
  status: "succeeded",
  scope_node_ids: ["n-filter", "n-sort"],
  run_seconds: 300,
  result_seconds: 60,
  plan_seconds: 60,
};

const CATALOG: NodeCatalog = {
  strategies: [{ strategy_id: "auction_long", name: "竞价长龙" }],
  units: [
    {
      unit_id: "u1",
      config: { name: "主板单元", max_holdings: 5, allocation: "equal_batch" },
      archived: false,
      cash: "100000",
      reserved_cash: "0",
      occupied_slots: 1,
      blockers: [],
    },
  ],
  formulas: [
    {
      formula_id: "f1",
      name: "技术 · 涨幅",
      text: "涨幅:1;",
      parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 60 }],
      outputs: [{ name: "涨幅", kind: "number" }],
      archived: false,
    },
  ],
};

const FILTER_NODE: GraphNode = {
  node_id: "n-filter",
  x: 0,
  y: 0,
  enabled: true,
  config: {
    kind: "filter",
    combine: "all",
    conditions: [
      {
        kind: "formula",
        combine: "all",
        use: {
          formula_id: "f1",
          outputs: ["涨幅"],
          parameters: { N: 5 },
          inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
        },
        comparisons: { 涨幅: { operator: "gt", threshold: 3, upper: null } },
      },
    ],
  },
};

const SORT_NODE: GraphNode = {
  node_id: "n-sort",
  x: 100,
  y: 0,
  enabled: true,
  config: {
    kind: "sort",
    method: "weighted",
    terms: [
      {
        use: {
          formula_id: "f1",
          outputs: ["涨幅"],
          parameters: { N: 5 },
          inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
        },
        direction: "descending",
        weight: 2,
      },
    ],
  },
};

const SNAP: FormulaSnapshot = {
  snapshot_id: "snap-1",
  run_id: RUN.run_id,
  definition: CATALOG.formulas[0],
  use: {
    formula_id: "f1",
    outputs: ["涨幅"],
    parameters: { N: 5 },
    inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
  },
};

afterEach(() => {
  vi.restoreAllMocks();
});

it("轮次结果面板按节点条件差异化展示，并以股票名称（代码）形式显示成员", async () => {
  const results: NodeResult[] = [
    {
      result_id: "res-filter",
      run_id: RUN.run_id,
      node_id: FILTER_NODE.node_id,
      status: "succeeded",
      total: 1,
      rejected_total: 1,
      skipped_total: 0,
      deadline: RUN.deadline,
      inputs: [],
      snapshot_ids: [SNAP.snapshot_id],
      problem: null,
      submission_problem: null,
    },
    {
      result_id: "res-sort",
      run_id: RUN.run_id,
      node_id: SORT_NODE.node_id,
      status: "succeeded",
      total: 1,
      rejected_total: 0,
      skipped_total: 0,
      deadline: RUN.deadline,
      inputs: [],
      snapshot_ids: [SNAP.snapshot_id],
      problem: null,
      submission_problem: null,
    },
  ];
  const filterMembers: Member[] = [
    {
      subject: { market: "SH", code: "600000" },
      name: "浦发银行",
      source_ids: ["auction_long"],
      outputs: { [SNAP.snapshot_id]: { 涨幅: 5.2 } },
      conditions: [true],
      score: null,
      rank: null,
      sort_node_id: null,
      shares: null,
      problem: null,
    },
  ];
  const sortMembers: Member[] = [
    {
      subject: { market: "SH", code: "600000" },
      name: "浦发银行",
      source_ids: ["auction_long"],
      outputs: { [SNAP.snapshot_id]: { 涨幅: 5.2 } },
      conditions: [],
      score: 100,
      rank: 1,
      sort_node_id: SORT_NODE.node_id,
      shares: null,
      problem: null,
    },
  ];

  vi.spyOn(api, "runResults").mockResolvedValue({
    items: results,
    total: results.length,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "members").mockImplementation(async (rid) => ({
    items: rid === "res-filter" ? filterMembers : sortMembers,
    total: 1,
    refreshed_at: NOW,
  }));
  vi.spyOn(api, "snapshot").mockResolvedValue(SNAP);

  render(
    <RunDetail
      run={RUN}
      nodes={[FILTER_NODE, SORT_NODE]}
      order={new Map([[FILTER_NODE.node_id, 0], [SORT_NODE.node_id, 1]])}
      stale={false}
      kindName={(k) => ({ filter: "筛选", sort: "排序" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  expect(await screen.findByText("1 个条件 · 全部满足")).toBeInTheDocument();
  expect(screen.getByText("加权 · 1 项")).toBeInTheDocument();

  // 展开筛选节点：展示筛选条件规则、通过/未通过/不可计算切页、条件列和股票名称（代码）
  fireEvent.click(screen.getByText("1 个条件 · 全部满足"));
  expect(await screen.findByText("浦发银行")).toBeInTheDocument();
  expect(screen.getByText("（SH600000）")).toBeInTheDocument();
  expect(screen.getByText("筛选条件（全部满足）")).toBeInTheDocument();
  expect(screen.getByText("1. 涨幅(5) > 3")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "通过 1" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "未通过 1" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "不可计算 0" })).toBeInTheDocument();
  expect(screen.getByText("条件（全部）")).toBeInTheDocument();

  // 切换到排序节点：展示排序规则（加权）、名次与综合分列、方向与权重提示，不出现“未通过”切页
  fireEvent.click(screen.getByText("加权 · 1 项"));
  expect(await screen.findByText("排序规则（加权）")).toBeInTheDocument();
  expect(screen.getByText("1. 涨幅(5) ↓降序 · 权重 2")).toBeInTheDocument();
  expect(screen.getByText("名次")).toBeInTheDocument();
  expect(screen.getByText("综合分")).toBeInTheDocument();
  expect(screen.getByText("↓ 权2")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /未通过/ })).not.toBeInTheDocument();
});

const RULE: Plan["rule"] = {
  priority: 0,
  pricing: { mode: "fixed", price: "10", rank: null, offset_pct: "0" },
  confirmation: "manual",
  opening_auction: false,
  closing_auction: false,
  pre_submit: false,
};

it("未授权时买入节点显示没有提交及其原因", async () => {
  const node: GraphNode = {
    node_id: "buy", x: 0, y: 0, enabled: true, config: { kind: "buy", unit_id: "u1", rule: RULE },
  };
  vi.spyOn(api, "runResults").mockResolvedValue({
    items: [{
      result_id: "res-buy", run_id: RUN.run_id, node_id: node.node_id, status: "succeeded", total: 1,
      rejected_total: 0, skipped_total: 0, deadline: RUN.deadline, inputs: [], snapshot_ids: [], problem: null,
      submission_problem: {
        code: "unauthorized", message: "本轮未获提交授权", workflow_id: RUN.workflow_id, node_id: node.node_id,
        trigger_id: RUN.trigger_id, current_run_id: null,
        expected_revision_id: null, current_revision_id: null, edge_id: null, field: null, formula_id: null,
        output: null, subject: null, line: null, column: null, function: null, parameter: null,
      },
    }],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "batches").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  render(<RunDetail run={RUN} nodes={[node]} order={new Map()} stale={false} kindName={(k) => k} catalog={CATALOG} />);

  expect(await screen.findByText("未提交 · 本轮未获提交授权")).toBeInTheDocument();
  expect(screen.getByText("意图已计算")).toBeInTheDocument();
  expect(screen.queryByText("成功", { exact: true })).not.toBeInTheDocument();
});

it("轮次详情标明入口并将未覆盖节点显示为未参与运行", async () => {
  const results = vi.spyOn(api, "runResults").mockResolvedValue({
    items: [
      {
        result_id: "res-filter", run_id: RUN.run_id, node_id: FILTER_NODE.node_id,
        status: "not_participating", total: 0, rejected_total: 0, skipped_total: 0,
        deadline: RUN.deadline, inputs: [], snapshot_ids: [], problem: null, submission_problem: null,
      },
    ],
    total: 1,
    refreshed_at: NOW,
  });

  render(
    <RunDetail
      run={RUN}
      triggerName="买入路径"
      nodes={[FILTER_NODE]}
      order={new Map([[FILTER_NODE.node_id, 0]])}
      stale={false}
      kindName={(k) => ({ filter: "筛选" }[k] ?? k)}
      catalog={CATALOG}
    />,
  );

  expect(screen.getByText(/入口 买入路径/)).toBeInTheDocument();
  expect(await screen.findByText("未参与运行")).toBeInTheDocument();
  expect(results).toHaveBeenCalledWith(RUN.run_id, { limit: 200 }, expect.any(AbortSignal));
});

it("选择历史轮次时显示该轮原修订而不是当前草稿", async () => {
  const workflow: Workflow = {
    workflow_id: "wf-history",
    name: "历史图",
    revision_id: "rev-current",
    paused: false,
    authorized: false,
    archived: false,
    triggers: [],
  };
  const historicalRun: Run = {
    ...RUN,
    workflow_id: workflow.workflow_id,
    revision_id: "rev-old",
    scope_node_ids: ["old-source"],
  };
  const oldNode: GraphNode = {
    node_id: "old-source", x: 0, y: 0, enabled: true, config: { kind: "source", strategy_id: "auction_long" },
  };
  const oldTrigger: GraphNode = {
    node_id: "old-trigger", x: -100, y: 0, enabled: true,
    config: { kind: "trigger", trigger_id: RUN.trigger_id, name: "旧入口" },
  };
  const draftNode: GraphNode = {
    node_id: "draft-source", x: 0, y: 0, enabled: true, config: { kind: "source", strategy_id: "morning_star" },
  };
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "workflowRuns").mockResolvedValue({
    items: [], total: 0, refreshed_at: NOW,
  });
  vi.spyOn(api, "run").mockResolvedValue(historicalRun);
  vi.spyOn(api, "revision").mockImplementation(async (_wid, revisionId) => ({
    workflow_id: workflow.workflow_id,
    revision_id: revisionId,
    graph: revisionId === "rev-old"
      ? {
          nodes: [oldTrigger, oldNode],
          edges: [{ edge_id: "old-launch", source_node_id: "old-trigger", target_node_id: "old-source", kind: "launch" }],
        }
      : { nodes: [draftNode], edges: [] },
  }));
  vi.spyOn(api, "nodeTypes").mockResolvedValue([
    { kind: "source", name: "选股来源", input_types: [] },
  ]);
  vi.spyOn(api, "strategies").mockResolvedValue({
    items: [
      { strategy_id: "auction_long", name: "竞价长龙" },
      { strategy_id: "morning_star", name: "晨星草稿" },
    ],
    total: 2,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  vi.spyOn(api, "runResults").mockResolvedValue({
    items: [{
      result_id: "result-old", run_id: historicalRun.run_id, node_id: oldNode.node_id,
      status: "succeeded", total: 0, rejected_total: 0, skipped_total: 0,
      deadline: historicalRun.deadline, inputs: [], snapshot_ids: [], problem: null, submission_problem: null,
    }],
    total: 1,
    refreshed_at: NOW,
  });

  render(
    <WorkflowDetail
      wf={workflow}
      runId={historicalRun.run_id}
      editing={false}
      onChanged={() => undefined}
      nav={<div />}
    />,
  );

  expect(await screen.findByText("策略 竞价长龙")).toBeInTheDocument();
  expect(screen.getByText(/按旧修订/)).toBeInTheDocument();
  expect(screen.getByText(/入口 旧入口/)).toBeInTheDocument();
  expect(screen.queryByText("策略 晨星草稿")).not.toBeInTheDocument();
});

it("切换共享节点轮次时清空上一轮成员并显示本轮结果", async () => {
  const workflow: Workflow = {
    workflow_id: "wf-switch",
    name: "共享节点轮次",
    revision_id: "rev-shared",
    paused: false,
    authorized: false,
    archived: false,
    triggers: [
      { trigger_id: "entry-a", name: "甲入口", paused: false, authorized: false },
      { trigger_id: "entry-b", name: "乙入口", paused: false, authorized: false },
    ],
  };
  const runA: Run = {
    ...RUN,
    run_id: "run-a",
    workflow_id: workflow.workflow_id,
    revision_id: workflow.revision_id,
    trigger_id: "entry-a",
  };
  const runB: Run = {
    ...runA,
    run_id: "run-b",
    trigger_id: "entry-b",
    started_at: "2026-11-29T01:31:00+00:00",
  };
  const shared: GraphNode = {
    node_id: "shared-filter",
    x: 0,
    y: 0,
    enabled: true,
    config: {
      kind: "filter",
      combine: "all",
      conditions: [
        {
          kind: "formula",
          use: SNAP.use,
          comparisons: { 涨幅: { operator: "gt", threshold: 3, upper: null } },
          combine: "all",
        },
      ],
    },
  };
  const result = (run: Run): NodeResult => ({
    result_id: `result-${run.run_id}`,
    run_id: run.run_id,
    node_id: shared.node_id,
    status: "succeeded",
    total: 1,
    rejected_total: 0,
    skipped_total: 0,
    deadline: run.deadline,
    inputs: [],
    snapshot_ids: [SNAP.snapshot_id],
    problem: null,
    submission_problem: null,
  });
  const member = (name: string, code: string): Member => ({
    subject: { market: "SH", code },
    name,
    source_ids: ["auction_long"],
    outputs: { [SNAP.snapshot_id]: { 涨幅: 5.2 } },
    conditions: [true],
    score: null,
    rank: null,
    sort_node_id: null,
    shares: null,
    problem: null,
  });
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "workflowRuns").mockResolvedValue({
    items: [runB, runA], total: 2, refreshed_at: NOW,
  });
  vi.spyOn(api, "revision").mockResolvedValue({
    workflow_id: workflow.workflow_id,
    revision_id: workflow.revision_id,
    graph: { nodes: [shared], edges: [] },
  });
  vi.spyOn(api, "nodeTypes").mockResolvedValue([
    { kind: "filter", name: "筛选", input_types: ["candidate"] },
  ]);
  vi.spyOn(api, "strategies").mockResolvedValue(empty);
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "formulas").mockResolvedValue({ items: CATALOG.formulas, total: 1, refreshed_at: NOW });
  const results = vi.spyOn(api, "runResults").mockImplementation(async (runId) => ({
    items: [result(runId === runA.run_id ? runA : runB)],
    total: 1,
    refreshed_at: NOW,
  }));
  vi.spyOn(api, "members").mockImplementation(async (resultId) => ({
    items: [resultId === `result-${runA.run_id}`
      ? member("本轮甲股票", "600001")
      : member("本轮乙股票", "600002")],
    total: 1,
    refreshed_at: NOW,
  }));
  vi.spyOn(api, "snapshot").mockResolvedValue(SNAP);

  const view = (selected: Run) => (
    <WorkflowDetail
      wf={workflow}
      runId={selected.run_id}
      editing={false}
      onChanged={() => undefined}
      nav={<div />}
    />
  );
  const { rerender } = render(view(runA));

  fireEvent.click(await screen.findByRole("row", { name: /筛选/ }));
  expect(await screen.findByText("本轮甲股票")).toBeInTheDocument();
  rerender(view(runB));

  expect(screen.queryByText("本轮甲股票")).not.toBeInTheDocument();
  fireEvent.click(await screen.findByRole("row", { name: /筛选/ }));
  expect(await screen.findByText("本轮乙股票")).toBeInTheDocument();
  await waitFor(() => expect(results).toHaveBeenCalledWith(runB.run_id, { limit: 200 }, expect.any(AbortSignal)));
});

it("切换不同原修订时不残留上一轮画布", async () => {
  const workflow: Workflow = {
    workflow_id: "wf-revision-switch",
    name: "修订切换",
    revision_id: "rev-draft",
    paused: false,
    authorized: false,
    archived: false,
    triggers: [
      { trigger_id: "entry-a", name: "甲入口", paused: false, authorized: false },
      { trigger_id: "entry-b", name: "乙入口", paused: false, authorized: false },
    ],
  };
  const runA: Run = {
    ...RUN,
    run_id: "run-old-a",
    workflow_id: workflow.workflow_id,
    revision_id: "rev-old-a",
    trigger_id: "entry-a",
  };
  const runB: Run = {
    ...runA,
    run_id: "run-old-b",
    revision_id: "rev-old-b",
    trigger_id: "entry-b",
    started_at: "2026-11-29T01:31:00+00:00",
  };
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "workflowRuns").mockResolvedValue({
    items: [runB, runA], total: 2, refreshed_at: NOW,
  });
  vi.spyOn(api, "revision").mockImplementation(async (_wid, revisionId) => ({
    workflow_id: workflow.workflow_id,
    revision_id: revisionId,
    graph: {
      nodes: [{
        node_id: revisionId,
        x: 0,
        y: 0,
        enabled: true,
        config: {
          kind: "source",
          strategy_id: revisionId === runA.revision_id ? "auction_long" : "morning_star",
        },
      }],
      edges: [],
    },
  }));
  vi.spyOn(api, "nodeTypes").mockResolvedValue([
    { kind: "source", name: "选股来源", input_types: [] },
  ]);
  vi.spyOn(api, "strategies").mockResolvedValue({
    items: [
      { strategy_id: "auction_long", name: "竞价长龙" },
      { strategy_id: "morning_star", name: "晨星草稿" },
    ],
    total: 2,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  vi.spyOn(api, "runResults").mockResolvedValue(empty);

  const view = (selected: Run) => (
    <WorkflowDetail
      wf={workflow}
      runId={selected.run_id}
      editing={false}
      onChanged={() => undefined}
      nav={<div />}
    />
  );
  const { rerender } = render(view(runA));

  expect(await screen.findByText("策略 竞价长龙")).toBeInTheDocument();
  rerender(view(runB));
  expect(screen.queryByText("策略 竞价长龙")).not.toBeInTheDocument();
  expect(await screen.findByText("策略 晨星草稿")).toBeInTheDocument();
});

it("原修订读取失败时明确报错且不回退当前草稿", async () => {
  const workflow: Workflow = {
    workflow_id: "wf-broken",
    name: "损坏历史",
    revision_id: "rev-current",
    paused: false,
    authorized: false,
    archived: false,
    triggers: [],
  };
  const historicalRun: Run = {
    ...RUN,
    workflow_id: workflow.workflow_id,
    revision_id: "rev-unavailable",
  };
  const draftNode: GraphNode = {
    node_id: "draft-source", x: 0, y: 0, enabled: true, config: { kind: "source", strategy_id: "morning_star" },
  };
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "workflowRuns").mockResolvedValue({
    items: [historicalRun], total: 1, refreshed_at: NOW,
  });
  vi.spyOn(api, "revision").mockImplementation(async (_wid, revisionId) => {
    if (revisionId === "rev-unavailable") {
      throw new ApiError(422, {
        code: "unsupported",
        message: "已保存的工作流数据格式不受支持；原数据保持不变",
      });
    }
    return { workflow_id: workflow.workflow_id, revision_id: revisionId, graph: { nodes: [draftNode], edges: [] } };
  });
  vi.spyOn(api, "nodeTypes").mockResolvedValue([
    { kind: "source", name: "选股来源", input_types: [] },
  ]);
  vi.spyOn(api, "strategies").mockResolvedValue({
    items: [{ strategy_id: "morning_star", name: "晨星草稿" }], total: 1, refreshed_at: NOW,
  });
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  const results = vi.spyOn(api, "runResults").mockResolvedValue(empty);

  render(
    <WorkflowDetail
      wf={workflow}
      runId={historicalRun.run_id}
      editing={false}
      onChanged={() => undefined}
      nav={<div />}
    />,
  );

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "原修订读取失败：已保存的工作流数据格式不受支持；原数据保持不变",
  );
  expect(screen.queryByText(/策略 晨星草稿/)).not.toBeInTheDocument();
  expect(results).not.toHaveBeenCalled();
});

it("每个入口的手动运行命令携带自己的稳定触发身份", async () => {
  const workflow: Workflow = {
    workflow_id: "wf-2",
    name: "双入口流程",
    revision_id: "rev-2",
    paused: false,
    authorized: false,
    archived: false,
    triggers: [
      { trigger_id: "entry-a", name: "甲入口", paused: false, authorized: false },
      { trigger_id: "entry-b", name: "乙入口", paused: false, authorized: false },
    ],
  };
  const revision: Revision = {
    workflow_id: workflow.workflow_id,
    revision_id: workflow.revision_id,
    graph: { nodes: [], edges: [] },
  };
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "revision").mockResolvedValue(revision);
  vi.spyOn(api, "nodeTypes").mockResolvedValue([]);
  vi.spyOn(api, "strategies").mockResolvedValue(empty);
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  vi.spyOn(api, "workflowRuns").mockResolvedValue(empty);
  const triggerRun = vi.spyOn(api, "triggerRun").mockResolvedValue({
    ...RUN,
    run_id: "run-entry-b",
    workflow_id: workflow.workflow_id,
    revision_id: workflow.revision_id,
    trigger_id: "entry-b",
  });

  render(
    <WorkflowDetail
      wf={workflow}
      editing={false}
      onChanged={() => undefined}
      nav={<div />}
    />,
  );

  const entry = (await screen.findByText("乙入口")).closest("li");
  expect(entry).not.toBeNull();
  fireEvent.click(within(entry!).getByRole("button", { name: "立即运行" }));
  await waitFor(() =>
    expect(triggerRun).toHaveBeenCalledWith(expect.any(String), workflow.workflow_id, workflow.revision_id, "entry-b"),
  );
  await waitFor(() => expect(window.location.hash).toBe("#/workflows/wf-2/runs/run-entry-b"));
});

it("买卖节点区分计算和执行，合并计划也显示在参与节点上", async () => {
  const nodes: GraphNode[] = [
    { node_id: "buy", x: 0, y: 0, enabled: true, config: { kind: "buy", unit_id: "u1", rule: RULE } },
    { node_id: "buy-merged", x: 0, y: 0, enabled: true, config: { kind: "buy", unit_id: "u1", rule: RULE } },
    { node_id: "sell", x: 0, y: 0, enabled: true, config: { kind: "sell", rule: RULE } },
  ];
  const results: NodeResult[] = nodes.map(({ node_id }) => ({
    result_id: `res-${node_id}`,
    run_id: RUN.run_id,
    node_id,
    status: "succeeded",
    total: node_id === "sell" ? 2 : 1,
    rejected_total: 0,
    skipped_total: 0,
    deadline: RUN.deadline,
    inputs: [],
    snapshot_ids: [],
    problem: null,
    submission_problem: null,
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
      fee_rule: { commission_rate: "0", minimum_commission: "5", buy_tax_rate: "0", sell_tax_rate: "0" },
      rule: RULE,
      input_ids: [],
      deadline: RUN.deadline,
      status: "pending",
      reason: null,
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
      intents: [...results, results[2]].map((r, i) => ({
        intent_id: i === 3 ? "sell-submitted" : r.node_id, result_id: r.result_id, node_id: r.node_id, sequence: i === 3 ? 2 : 1,
        position, side: r.node_id === "sell" ? "sell" : "buy", rule: RULE, deadline: RUN.deadline,
      })),
    }],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plans").mockResolvedValue({ items: plans, total: plans.length, refreshed_at: NOW });
  vi.spyOn(api, "batchDecisions").mockResolvedValue([]);

  render(<RunDetail run={RUN} nodes={nodes} order={new Map()} stale={false} kindName={(k) => k} catalog={CATALOG} />);

  expect(await screen.findAllByText("待人工确认（1）")).toHaveLength(2);
  expect(screen.getByText(/未提交 · 计划已失效：固定计划已过期（1）.*已生成原单（1）/)).toBeInTheDocument();
  expect(screen.getByText("计算成功")).toBeInTheDocument();
  expect(screen.getAllByText("意图已计算")).toHaveLength(3);
  expect(screen.getByText("卖出意图 2")).toBeInTheDocument();
});

it("未生成计划时显示冲突原因并链接到阻挡计划", async () => {
  const node: GraphNode = {
    node_id: "sell", x: 0, y: 0, enabled: true, config: { kind: "sell", rule: { ...RULE, confirmation: "auto" } },
  };
  const result: NodeResult = {
    result_id: "res-sell", run_id: RUN.run_id, node_id: node.node_id, status: "succeeded", total: 1,
    rejected_total: 0, skipped_total: 0, deadline: RUN.deadline, inputs: [], snapshot_ids: [], problem: null,
    submission_problem: null,
  };
  const position = { unit_id: "sell-unit", security: { market: "SH" as const, code: "600001" } };
  const decision: PlanDecision = {
    batch_id: "batch-sell", intent_id: "intent-sell", node_id: "sell", position, side: "sell",
    reason: "已有反向计划", problem_code: "blocked", blocker: { kind: "plan", id: "existing-plan" }, plan_id: null,
  };
  vi.spyOn(api, "runResults").mockResolvedValue({ items: [result], total: 1, refreshed_at: NOW });
  vi.spyOn(api, "batches").mockResolvedValue({
    items: [{
      batch_id: "batch-sell", workflow_id: RUN.workflow_id, run_id: RUN.run_id, plan_seconds: 60,
      intents: [{
        intent_id: "intent-sell", result_id: result.result_id, node_id: "sell", sequence: 1,
        position, side: "sell", rule: node.config.kind === "sell" ? node.config.rule : RULE, deadline: RUN.deadline,
      }],
    }],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plans").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });
  vi.spyOn(api, "batchDecisions").mockResolvedValue([decision]);

  render(<RunDetail run={RUN} nodes={[node]} order={new Map()} stale={false} kindName={(k) => k} catalog={CATALOG} />);

  expect(await screen.findByText(/未生成计划 · 已有反向计划/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /计划 P-EXIS/ })).toHaveAttribute(
    "href",
    "#/pending?plan=existing-plan",
  );
});
