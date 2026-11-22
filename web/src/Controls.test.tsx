import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { History } from "./History";
import { WorkflowEditor } from "./Workflow";
import { at, page, transport } from "./test-transport";
import type { Workflow, SaveGraph } from "./contract.generated";
const initial = {
  workflow_id: "w",
  name: "收盘规则",
  revision_id: "r",
  paused: true,
  authorized: false,
  archived: false,
};
it("控制分别确认、归档暂停并关许可，恢复不重放；核对历史时读取原修订与公式快照", async () => {
  let state: Workflow = { ...initial };
  const run = {
    workflow_id: "w",
    revision_id: "old",
    run_id: "last",
    trigger_id: "trigger",
    started_at: at,
    ended_at: at,
    deadline: at,
    status: "succeeded",
  };
  const calls = transport((m, p, b) => {
    if (m === "GET") {
      if (p === "/node-types") return [];
      if (p.endsWith("/runs")) return page([run]);
      if (p === "/runs/last") return run;
      if (p.endsWith("/old")) return { workflow_id: "w", revision_id: "old", graph: { nodes: [], edges: [] } };
      if (p.endsWith("/results"))
        return page([
          {
            result_id: "result",
            run_id: "last",
            node_id: "take",
            status: "succeeded",
            total: 1,
            inputs: [],
            snapshot_ids: ["snap"],
            deadline: at,
            problem: null,
          },
        ]);
      if (p.endsWith("/members"))
        return page([
          {
            subject: { market: "SZ", code: "000001" },
            source_ids: ["source"],
            outputs: { snap: 7 },
            conditions: [true],
            score: 0.25,
            rank: 3,
            sort_node_id: "sort",
            shares: null,
          },
        ]);
      if (p.endsWith("/snap"))
        return {
          snapshot_id: "snap",
          run_id: "last",
          definition: {
            formula_id: "f",
            name: "旧轮定义",
            text: "A:7;",
            parameters: [],
            outputs: [{ name: "A", kind: "number" }],
          },
          use: {
            formula_id: "f",
            output: "A",
            parameters: {},
            inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 21 },
          },
        };
    }
    if (p.endsWith("/resume")) state = { ...state, paused: false };
    if (p.endsWith("/authorization")) state = { ...state, authorized: (b as { authorized: boolean }).authorized };
    if (p.endsWith("/archive")) state = { ...state, paused: true, authorized: false, archived: true };
    if (p.endsWith("/restore")) state = { ...state, archived: false };
    return state;
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(
    <WorkflowEditor
      initial={state}
      revision={{ workflow_id: "w", revision_id: "r", graph: { nodes: [], edges: [] } }}
      changed={() => {}}
    />,
  );
  fireEvent.click(await screen.findByText("恢复运行"));
  await screen.findByText("暂停运行");
  fireEvent.click(screen.getByText("开启提交授权"));
  await screen.findByText("关闭提交授权");
  fireEvent.click(screen.getByText("归档工作流"));
  await waitFor(() => expect(screen.getByText("运行已保存修订 r")).toBeDisabled());
  fireEvent.click(screen.getByText("恢复工作流"));
  await waitFor(() => expect(screen.getByText("恢复运行")).toBeEnabled());
  expect(screen.getByText("开启提交授权")).toBeEnabled();
  fireEvent.click(await screen.findByText("查看公式快照 snap"));
  expect(await screen.findByText("旧轮定义")).toBeVisible();
  expect(await within(screen.getByRole("region", { name: "已保存成员" })).findByText("000001")).toBeVisible();
  expect(calls.filter((c) => c.method !== "GET").map((c) => c.path)).toEqual([
    "/workflows/w/resume",
    "/workflows/w/authorization",
    "/workflows/w/archive",
    "/workflows/w/restore",
  ]);
});
it("保存期间继续编辑不会被较早完成的修订响应抹去", async () => {
  let finish: () => void = () => {};
  const delay = new Promise<void>((r) => {
    finish = r;
  });
  const calls = transport(async (_, p, b) =>
    p === "/node-types"
      ? [{ kind: "take", name: "截取", input_types: [] }]
      : p.endsWith("/validate")
        ? { valid: true }
        : p.endsWith("/revisions")
          ? (await delay, { workflow_id: "w", revision_id: "new", graph: (b as SaveGraph).graph })
          : page([]),
  );
  render(
    <WorkflowEditor
      initial={initial}
      revision={{ workflow_id: "w", revision_id: "r", graph: { nodes: [], edges: [] } }}
      changed={() => {}}
    />,
  );
  fireEvent.click(await screen.findByText("添加截取"));
  fireEvent.click(screen.getByText("校验并保存新修订"));
  await waitFor(() => expect(calls.some((c) => c.path.endsWith("/revisions"))).toBe(true));
  fireEvent.change(screen.getByLabelText("截取数量"), { target: { value: 8 } });
  finish();
  await screen.findByText("运行已保存修订 new");
  expect(screen.getByLabelText("截取数量")).toHaveValue(8);
  expect(screen.getByText(/已保存修订 new · 未保存草稿/)).toBeVisible();
});

it("条件全部不满足和真正空输入分开显示，未通过成员只在核对区展示", async () => {
  const run = {workflow_id:"w", revision_id:"rev", run_id:"r", trigger_id:"t", started_at:at, ended_at:at, deadline:at, status:"succeeded"};
  transport((_, p) => {
    if (p.endsWith("/runs")) return page([run]);
    if (p === "/runs/r") return run;
    if (p.endsWith("/rev")) return {workflow_id:"w", revision_id:"rev", graph:{nodes:[],edges:[]}};
    if (p.endsWith("/results")) return page([1,0].map(n => ({result_id:`n${n}`, node_id:`筛选${n}`, status:"succeeded", total:0, rejected_total:n, snapshot_ids:[], run_id:"r", deadline:at, problem:null, inputs:[]})));
    if (p.endsWith("/rejected-members")) return page([{subject:{market:"SH",code:"600001"}, source_ids:[], outputs:{snap:5}, conditions:[false], score:20, rank:3, sort_node_id:"sort", shares:null}]);
    return page([]);
  });
  render(<History workflow_id="w" version={0} />);
  expect(await screen.findByText("条件不满足")).toBeVisible();
  expect(await within(screen.getByRole("region", {name:"未通过筛选的成员"})).findByText("600001")).toBeVisible();
  expect(within(screen.getByRole("region", {name:"已保存成员"})).queryByText("600001")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name:/筛选0/}));
  expect(await screen.findByText("成功空集")).toBeVisible();
  expect(screen.queryByRole("region", {name:"未通过筛选的成员"})).toBeNull();
});
