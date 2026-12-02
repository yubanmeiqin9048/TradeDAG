import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import {
  api,
  type FormulaSnapshot,
  type GraphNode,
  type Member,
  type NodeResult,
  type Plan,
  type Run,
} from "@/api/workbench";
import { ApiError } from "@/api/client";
import { RunDetail, WorkflowsPage, type NodeCatalog } from "./workflows";

const NOW = "2026-11-29T01:30:00+00:00";

const RUN: Run = {
  run_id: "run-0001",
  workflow_id: "wf-1",
  revision_id: "rev-1",
  entry_id:"entry-1", node_ids:["n-filter","n-sort"], run_seconds:300, result_seconds:60, plan_seconds:60,
  trigger_id: "trig-1",
  scheduled_at: null,
  started_at: NOW,
  deadline: "2026-11-29T01:35:00+00:00",
  ended_at: "2026-11-29T01:30:05+00:00",
  status: "succeeded",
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

it("轮次详情按实际截止显示来源超时原因和本轮固定期限", async () => {
  const node: GraphNode = {
    node_id: "source", x: 0, y: 0, enabled: true, config: {kind: "source", strategy_id: "auction_long"},
  };
  const run: Run = {...RUN, status: "failed", run_seconds: 180, result_seconds: 41, plan_seconds: 19,
    started_at: "2026-11-29T01:29:00Z", deadline: "2026-11-29T01:32:00Z", node_ids: [node.node_id]};
  vi.spyOn(api, "runResults").mockResolvedValue({
    items: [{
      result_id: "source-result", run_id: run.run_id, node_id: node.node_id, status: "timed_out",
      total: 0, rejected_total: 0, skipped_total: 0, deadline: NOW, inputs: [], snapshot_ids: [], submission_problem: null,
      problem: {code: "timeout", message: "已到来源等待截止时间", workflow_id: run.workflow_id, node_id: node.node_id,
        entry_id: run.entry_id, current_run_id: null, expected_revision_id: null, current_revision_id: null, edge_id: null,
        field: null, formula_id: null, output: null, subject: null, line: null, column: null, function: null, parameter: null},
    }], total: 1, refreshed_at: NOW,
  });
  render(<RunDetail run={run} nodes={[node]} order={new Map()} stale kindName={k => k} catalog={CATALOG} />);
  const row = within(await screen.findByRole("row", {name: /已到来源等待截止时间/}));
  expect(row.getByText("截止 09:30:00")).toBeInTheDocument();
  expect(screen.getByText(/截止 09:32:00/)).toBeInTheDocument();
  expect(screen.getByText(/最长轮次 180 秒 · 实时结果 41 秒 · 计划 19 秒/)).toBeInTheDocument();
});

it("未授权时买入节点显示没有提交及其原因", async () => {
  const node: GraphNode = {
    node_id: "buy", x: 0, y: 0, enabled: true, config: { kind: "buy", unit_id: "u1", rule: RULE },
  };
  vi.spyOn(api, "runResults").mockResolvedValue({
    items: [{
      result_id: "res-buy", run_id: RUN.run_id, node_id: node.node_id, status: "succeeded", total: 1,
      rejected_total: 0, skipped_total: 0, deadline: RUN.deadline, inputs: [], snapshot_ids: [], problem: null,
      submission_problem: {
        entry_id: RUN.entry_id, current_run_id: null, code: "unauthorized", message: "本轮未获提交授权", workflow_id: RUN.workflow_id, node_id: node.node_id,
        expected_revision_id: null, current_revision_id: null, edge_id: null, field: null, formula_id: null,
        output: null, subject: null, line: null, column: null, function: null, parameter: null,
      },
    }],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "batches").mockResolvedValue({ items: [], total: 0, refreshed_at: NOW });

  render(<RunDetail run={{...RUN,node_ids:[node.node_id]}} nodes={[node]} order={new Map()} stale={false} kindName={(k) => k} catalog={CATALOG} />);

  expect(await screen.findByText("未提交 · 本轮未获提交授权")).toBeInTheDocument();
  expect(screen.getByText("意图已计算")).toBeInTheDocument();
  expect(screen.queryByText("成功", { exact: true })).not.toBeInTheDocument();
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
      intents: [...results, results[2], results[0], results[2]].map((r, i) => ({
        intent_id: ["buy", "buy-merged", "sell", "sell-submitted", "blocked-buy", "blocked-sell"][i],
        result_id: r.result_id, node_id: r.node_id, sequence: i,
        position, side: r.node_id === "sell" ? "sell" : "buy", rule: RULE, deadline: RUN.deadline,
      })),
    }],
    total: 1,
    refreshed_at: NOW,
  });
  vi.spyOn(api, "plans").mockResolvedValue({ items: plans, total: plans.length, refreshed_at: NOW });
  vi.spyOn(api, "batchSkips").mockResolvedValue({
    items: [
      { intent_id: "blocked-buy", reason: "已有同向计划", blocking_plan_id: "previous-plan", blocking_order_id: null },
      { intent_id: "blocked-sell", reason: "已有反向未决原单", blocking_plan_id: null, blocking_order_id: "original-order" },
    ],
    total: 2, refreshed_at: NOW,
  });

  render(<RunDetail run={{...RUN,node_ids:nodes.map(n=>n.node_id)}} nodes={nodes} order={new Map()} stale={false} kindName={(k) => k} catalog={CATALOG} />);

  expect(await screen.findAllByText("待人工确认（1）")).toHaveLength(2);
  expect(screen.getByText(/未提交 · 计划已失效：固定计划已过期（1）.*已生成原单（1）/)).toBeInTheDocument();
  expect(screen.getByText("计算成功")).toBeInTheDocument();
  expect(screen.getAllByText("意图已计算")).toHaveLength(3);
  expect(screen.getByText("卖出意图 2")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /已有同向计划/ })).toHaveAttribute("href", "#/pending/plans/previous-plan");
  expect(screen.getByRole("link", { name: /已有反向未决原单/ })).toHaveAttribute("href", "#/execution/orders/original-order");
});

it("从画布连接一个新入口，保存后手动运行并查看归属", async () => {
  const wf = {workflow_id:"graph", name:"同图检查", revision_id:"r1", paused:false, authorized:false, archived:false};
  const source: GraphNode = {node_id:"src", x:280, y:40, enabled:true, config:{kind:"source",strategy_id:"auction_long"}};
  const page = <T,>(items: T[]) => ({items,total:items.length,refreshed_at:NOW});
  let rev: Awaited<ReturnType<typeof api.revision>> = {workflow_id:wf.workflow_id,revision_id:"r1",graph:{nodes:[source],edges:[]}};
  let control: Awaited<ReturnType<typeof api.entries>> = [];
  let selected: Run;
  vi.spyOn(api,"workflows").mockImplementation(async()=>page([{...wf,revision_id:rev.revision_id}]));
  vi.spyOn(api,"revision").mockImplementation(async()=>rev);
  vi.spyOn(api,"entries").mockImplementation(async()=>control);
  vi.spyOn(api,"workflowRuns").mockResolvedValue(page([]));
  vi.spyOn(api,"units").mockResolvedValue(page([]));
  vi.spyOn(api,"strategies").mockResolvedValue(page(CATALOG.strategies));
  vi.spyOn(api,"formulas").mockResolvedValue(page([]));
  vi.spyOn(api,"runResults").mockResolvedValue(page([]));
  vi.spyOn(api,"nodeTypes").mockResolvedValue([
    {kind:"trigger",name:"触发入口",input_types:[]}, {kind:"source",name:"选股来源",input_types:[]},
  ]);
  const save = vi.spyOn(api,"saveRevision").mockImplementation(async (_key,_wid,body)=>{
    const entry = body.graph.nodes.find(n=>n.config.kind==="trigger")!;
    if (entry.config.kind !== "trigger") throw new Error("缺少入口");
    expect(entry.config).toMatchObject({run_seconds: 90, result_seconds: 25, plan_seconds: 18});
    expect(entry.config.schedule).toEqual({
      mode:"interval", seconds:45,
      windows:[{start:"09:30:00",end:"11:30:00"},{start:"13:01:05",end:"15:00:00"}],
    });
    control=[{entry_id:entry.node_id,name:"开盘检查",paused:true,authorized:false,
      schedule:entry.config.schedule,next_scheduled_at:null,schedule_problem:null,current_run_id:null,
      last_unchecked:null,latest_skip:null,skip_count:0}];
    rev={...rev,revision_id:"r2",graph:{nodes:[source,{...entry,config:entry.config}],edges:body.graph.edges}};
    return rev;
  });
  save.mockRejectedValueOnce(new ApiError(422, {
    code: "invalid", message: "来源策略不在目录中", node_id: "src", field: "strategy_id",
  }));
  const skip = {reason:"busy" as const,detail:null,scheduled_at:NOW,checked_at:NOW,current_run_id:"older-run",revision_id:"r1"};
  vi.spyOn(api,"entrySkips").mockResolvedValue(page([skip]));
  vi.spyOn(api,"entryAction").mockImplementation(async ()=>{
    control=[{...control[0],paused:false,next_scheduled_at:NOW,latest_skip:skip,skip_count:1}];
    return control[0];
  });
  const authorize = vi.spyOn(api, "authorizeEntry").mockImplementation(async (_key, _wid, _entry, authorized) => {
    control = [{ ...control[0], authorized }];
    return control[0];
  });
  const trigger = vi.spyOn(api,"triggerRun").mockImplementation(async (_key,wid,entry_id,revision_id)=>{
    selected = { ...RUN, workflow_id: wid, entry_id, revision_id, node_ids: ["src"] };
    return selected;
  });
  vi.spyOn(api, "run").mockImplementation(async () => selected);
  HTMLElement.prototype.scrollTo = vi.fn();
  window.location.hash="#/workflows/graph/edit";
  render(<WorkflowsPage/>);
  fireEvent.click(await screen.findByRole("button",{name:"触发入口"}));
  fireEvent.change(screen.getByRole("textbox",{name:"入口名称"}),{target:{value:"开盘检查"}});
  for (const [label, initial, value] of [
    ["最长轮次（秒）", 300, 90], ["实时结果有效期（秒）", 60, 25], ["计划有效期（秒）", 60, 18],
  ] as const) {
    const input = screen.getByRole("spinbutton", {name: label});
    expect(input).toHaveValue(initial);
    fireEvent.change(input, {target: {value: "0"}});
    expect(screen.getByText(`${label.replace("（秒）", "")}须为正整数秒`)).toBeInTheDocument();
    fireEvent.change(input, {target: {value: String(value)}});
  }
  fireEvent.change(screen.getByLabelText("调度模式"), {target:{value:"daily"}});
  fireEvent.change(screen.getByLabelText("每日指定时刻"), {target:{value:"09:35:07"}});
  fireEvent.change(screen.getByLabelText("调度模式"), {target:{value:"interval"}});
  fireEvent.change(screen.getByLabelText("间隔秒数"), {target:{value:"45"}});
  fireEvent.change(screen.getByLabelText("窗口 2 开始"), {target:{value:"13:01:05"}});
  expect(screen.getByRole("button",{name:"保存为新修订"})).toBeDisabled();
  const port=screen.getByTitle("拖到来源或持仓建立启动连线");
  fireEvent.pointerDown(port);
  fireEvent.pointerUp(screen.getByText("竞价长龙",{exact:true}));
  fireEvent.click(screen.getByRole("button",{name:"保存为新修订"}));
  expect(await screen.findByText(/后端：来源策略不在目录中/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "保存为新修订" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
  const entryId=control[0].entry_id;
  expect(rev.graph.edges).toMatchObject([{kind:"start",source_node_id:entryId,target_node_id:"src"}]);
  fireEvent.click(screen.getByRole("button",{name:"关闭"}));
  const row = within(await screen.findByRole("region",{name:"开盘检查"}));
  expect(row.getByText(/每 45 秒/)).toBeInTheDocument();
  expect(row.getByText(/13:01:05/)).toBeInTheDocument();
  expect(row.getByRole("button",{name:"立即运行"})).toBeDisabled();
  fireEvent.click(row.getByRole("button", { name: "授权入口提交" }));
  await waitFor(() => expect(authorize).toHaveBeenCalledWith(expect.any(String), "graph", entryId, true));
  expect(await row.findByRole("button", { name: "撤销入口授权" })).toBeEnabled();
  expect(row.getByRole("button", { name: "立即运行" })).toBeDisabled();
  fireEvent.click(row.getByRole("button", { name: "撤销入口授权" }));
  await waitFor(() => expect(authorize).toHaveBeenCalledWith(expect.any(String), "graph", entryId, false));
  fireEvent.click(row.getByRole("button",{name:"恢复入口"}));
  await waitFor(()=>expect(row.getByRole("button",{name:"立即运行"})).toBeEnabled());
  expect(row.getByText(/下次预定.*09:30:00/)).toBeInTheDocument();
  fireEvent.click(row.getByRole("button",{name:/跳过 1 次.*入口忙/}));
  expect(await row.findByRole("button",{name:/查看当时轮次/})).toBeInTheDocument();
  fireEvent.click(row.getByRole("button",{name:"立即运行"}));
  await waitFor(()=>expect(trigger).toHaveBeenCalledWith(expect.any(String),"graph",entryId,"r2"));
  expect(await screen.findByText(/入口 开盘检查 · 轮次/)).toBeInTheDocument();
  window.location.hash="";
});
