import { fireEvent, render, screen, within, createEvent } from "@testing-library/react";
import { expect, it } from "vitest";
import { WorkflowEditor } from "./Workflow";
import { transport, page } from "./test-transport";
import type { Graph_Input } from "./contract.generated";
const names = {
  source: "来源",
  positions: "读取持仓",
  filter: "筛选",
  set: "集合",
  sort: "排序",
  take: "截取",
  buy: "买入",
  sell: "卖出",
};
it("八类节点与业务参数进入整图；可移动、连线、删除，预设只复制实际参数", async () => {
  const definition = {
    formula_id: "ma-cross",
    name: "均线",
    text: "A:MA(C,N);",
    parameters: [{ name: "N", kind: "integer", default: 20, minimum: 1, maximum: 100 }],
    outputs: [{ name: "A", kind: "number" }],
  };
  const calls = transport((_, p) =>
    p === "/node-types"
      ? Object.entries(names).map(([kind, name]) => ({ kind, name, input_types: [] }))
      : p === "/formulas"
        ? page([definition])
        : p.endsWith("/presets")
          ? page([{ formula_id: "ma-cross", preset_id: "p1", name: "短线模板", parameters: { N: 5 } }])
          : p.endsWith("/validate")
            ? Response.json({ code: "invalid", message: "交易路径不完整", field: "edges" }, { status: 422 })
            : page([]),
  );
  render(
    <WorkflowEditor
      initial={{
        workflow_id: "w",
        name: "图",
        revision_id: "r",
        paused: true,
        authorized: false,
        archived: false,
      }}
      revision={{ workflow_id: "w", revision_id: "r", graph: { nodes: [], edges: [] } }}
      changed={() => {}}
    />,
  );
  for (const name of Object.values(names))
    fireEvent.click(await screen.findByRole("button", { name: "添加" + name }));
  const canvas = within(screen.getByRole("region", { name: "流程画布" })),
    aside = within(screen.getByRole("complementary"));
  const source = canvas.getByRole("button", { name: /^来源 / });
  fireEvent.click(source);
  fireEvent.change(aside.getByLabelText("外部策略"), { target: { value: "gushi-opaque" } });
  const sort = canvas.getByRole("button", { name: /^排序 / }),
    sortId = sort.title;
  fireEvent.change(aside.getByLabelText("连线目标"), { target: { value: sortId } });
  fireEvent.click(aside.getByText("连接到目标"));
  fireEvent.click(sort);
  fireEvent.click(aside.getByText("添加排序项"));
  fireEvent.click(aside.getByText("选用当前公式"));
  fireEvent.click(await aside.findByText("均线"));
  fireEvent.click(aside.getByText("选择参数预设"));
  fireEvent.click(await aside.findByText("短线模板"));
  expect(aside.getByLabelText("窗口根数")).toHaveValue(21);
  expect(aside.getByLabelText("N")).toHaveValue(5);
  const dataTransfer = { setData: () => {} };
  const dragEvent = createEvent.dragStart(source, { dataTransfer });
  Object.defineProperties(dragEvent, { clientX: { value: 5 }, clientY: { value: 5 } });
  fireEvent(source, dragEvent);
  const plane = screen.getByRole("region", { name: "流程画布" }).firstElementChild!;
  const drop = createEvent.drop(plane, { dataTransfer });
  Object.defineProperties(drop, { clientX: { value: 200 }, clientY: { value: 210 } });
  fireEvent(plane, drop);
  fireEvent.click(screen.getByText("校验整图"));
  expect(await screen.findByText("交易路径不完整")).toBeVisible();
  const graph = calls.find((c) => c.path.endsWith("/validate"))!.body as Graph_Input;
  expect(graph.nodes.map((n) => n.config.kind)).toEqual(Object.keys(names));
  expect(graph.nodes[0]).toMatchObject({ x: 195, y: 205, config: { strategy_id: "gushi-opaque" } });
  expect(graph.nodes[4].config).toMatchObject({
    terms: [{ use: { formula_id: "ma-cross", output: "A", parameters: { N: 5 }, inputs: { window: 21 } } }],
  });
  expect(graph.edges).toMatchObject([{ source_node_id: source.title, target_node_id: sortId }]);
  fireEvent.click(aside.getByText("删除节点及相连边"));
  expect(canvas.queryByRole("button", { name: /^排序 / })).toBeNull();
  expect(screen.queryByRole("button", { name: "删除连线" })).toBeNull();
});
