import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";

import WorkflowEditor from "./WorkflowEditor";
import { jsonResponse } from "./test-mock";
import type { Workflow } from "./workflow-graph";

const initial = { workflow_id: "11111111-1111-4111-8111-111111111111", name: "早盘", revision: 1, paused: true, submission_enabled: false, archived: false, graph: { nodes: [], edges: [] } };

it("画布增删节点、连接和配置只改变草稿，整图一次保存", async () => {
  let saved = initial;
  const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    const command = JSON.parse(String(init?.body));
    expect(command.expected_revision).toBe(1);
    saved = { ...initial, graph: command.graph, revision: 2 };
    return jsonResponse(saved);
  });
  vi.stubGlobal("fetch", fetchMock);
  const first = render(<WorkflowEditor workflow={initial} onSaved={() => {}} onDirty={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "新增来源" }));
  fireEvent.change(screen.getByLabelText("外部策略身份"), { target: { value: "morning" } });
  fireEvent.click(screen.getByRole("button", { name: "新增截取" }));
  fireEvent.change(screen.getByLabelText("前 N 项"), { target: { value: "5" } });
  fireEvent.click(screen.getByRole("button", { name: "来源 1 输出" }));
  fireEvent.click(screen.getByRole("button", { name: "截取 2 输入" }));
  expect(screen.getByText("未保存草稿")).toBeInTheDocument();
  expect(fetchMock).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "保存整图" }));
  await screen.findByText("已保存修订 2");
  expect(saved.graph.nodes).toHaveLength(2);
  expect(saved.graph.edges).toHaveLength(1);
  first.unmount();
  render(<WorkflowEditor workflow={saved} onSaved={() => {}} onDirty={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "连线 来源 1 → 截取 2" }));
  fireEvent.click(screen.getByRole("button", { name: "删除连线" }));
  expect(screen.queryByRole("button", { name: "连线 来源 1 → 截取 2" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "截取 2" }));
  fireEvent.click(screen.getByRole("button", { name: "删除节点" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "截取 2" })).not.toBeInTheDocument());
});

it("保存冲突保留草稿和原修订，重新载入须确认，支持复制归档恢复", async () => {
  const onSaved = vi.fn();
  let archived = false;
  vi.stubGlobal("confirm", vi.fn(() => false));
  const requests: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input); requests.push(path);
    if (init?.method === "PUT") return jsonResponse({ detail: "工作流已被修改，请重新载入后保存。", expected_revision: 1, current_revision: 3, fields: ["graph.nodes.some-node"] }, 409);
    if (path.endsWith("/archive") || path.endsWith("/restore")) { archived = !archived; return jsonResponse({ ...initial, archived, revision: archived ? 4 : 5 }); }
    if (path.endsWith("/copy")) return jsonResponse({ ...initial, workflow_id: "copy", name: "副本" }, 201);
    return jsonResponse({ ...initial, revision: 3 });
  }));
  render(<WorkflowEditor workflow={initial} onSaved={onSaved} onDirty={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "新增来源" }));
  fireEvent.change(screen.getByLabelText("外部策略身份"), { target: { value: "morning" } });
  fireEvent.click(screen.getByRole("button", { name: "保存整图" }));
  await screen.findByRole("alert");
  expect(screen.getByText("已保存修订 1")).toBeInTheDocument();
  expect(screen.getByText("未保存草稿")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "重新载入已保存修订" }));
  expect(requests).toHaveLength(1);
  vi.stubGlobal("confirm", vi.fn(() => true));
  fireEvent.click(screen.getByRole("button", { name: "重新载入已保存修订" }));
  await screen.findByText("已保存修订 3");
  fireEvent.click(screen.getByRole("button", { name: "归档工作流" }));
  await screen.findByText("已归档");
  expect(screen.getByRole("button", { name: "新增来源" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "恢复工作流" }));
  await screen.findByText("已保存修订 5");
  fireEvent.change(screen.getByLabelText("副本名称"), { target: { value: "副本" } });
  fireEvent.click(screen.getByRole("button", { name: "复制已保存修订" }));
  await waitFor(() => expect(onSaved).toHaveBeenLastCalledWith(expect.objectContaining({ workflow_id: "copy", name: "副本" })));
});

it("拖动位置和拖线写入草稿，离开窗口提示未保存", async () => {
  vi.stubGlobal("PointerEvent", MouseEvent);
  const starting: Workflow = { ...initial, graph: { nodes: [{ node_id: "s", kind: "source", position: { x: 30, y: 40 }, config: { strategy_id: "morning" } }, { node_id: "t", kind: "take", position: { x: 400, y: 40 }, config: { count: 2 } }], edges: [] } };
  let sent: Workflow | undefined;
  vi.stubGlobal("fetch", vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => { sent = { ...starting, graph: JSON.parse(String(init?.body)).graph, revision: 2 }; return jsonResponse(sent); }));
  render(<WorkflowEditor workflow={starting} onSaved={() => {}} onDirty={() => {}} />);
  fireEvent.pointerDown(screen.getByRole("button", { name: "来源 1" }), { clientX: 40, clientY: 50 });
  fireEvent.pointerMove(screen.getByLabelText("工作流画布"), { clientX: 100, clientY: 120 });
  fireEvent.pointerUp(screen.getByLabelText("工作流画布"));
  fireEvent.pointerDown(screen.getByRole("button", { name: "来源 1 输出" }));
  fireEvent.pointerUp(screen.getByRole("button", { name: "截取 2 输入" }));
  const beforeUnload = new Event("beforeunload", { cancelable: true }); window.dispatchEvent(beforeUnload);
  expect(beforeUnload.defaultPrevented).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "保存整图" }));
  await screen.findByText("已保存修订 2");
  expect(sent?.graph?.nodes[0].position).toEqual({ x: 90, y: 110 });
  expect(sent?.graph?.edges).toHaveLength(1);
});

it("八类节点均可在右侧编辑对应配置，定价和公式输入保留明确单位", () => {
  render(<WorkflowEditor workflow={initial} onSaved={() => {}} onDirty={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "新增持仓读取" }));
  fireEvent.change(screen.getByLabelText("交易单元身份（逗号分隔）"), { target: { value: "unit-a,unit-b" } });
  fireEvent.click(screen.getByRole("button", { name: "新增筛选" }));
  expect(screen.getByLabelText("公式身份")).toBeInTheDocument();
  expect(screen.getByLabelText("输出名称")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "新增排序" }));
  fireEvent.change(screen.getByLabelText("排序方式"), { target: { value: "weighted" } });
  expect(screen.getByLabelText("权重")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "新增集合运算" }));
  fireEvent.change(screen.getByLabelText("集合操作"), { target: { value: "difference" } });
  expect(screen.getByLabelText("主输入节点")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "新增买入" }));
  expect(screen.getByLabelText("买入交易单元身份")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("定价方式"), { target: { value: "reference" } });
  expect(screen.getByLabelText("偏移（%）")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "新增卖出" }));
  expect(screen.getByText("卖出沿用输入持仓的原交易单元。")).toBeInTheDocument();
  expect(screen.getByLabelText("确认方式")).toHaveValue("manual");
});

it("不合法参数文本仍属于草稿，切换节点不会静默恢复旧参数", () => {
  render(<WorkflowEditor workflow={initial} onSaved={() => {}} onDirty={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "新增筛选" }));
  fireEvent.change(screen.getByLabelText("实际参数（JSON）"), { target: { value: '{"N":' } });
  fireEvent.click(screen.getByRole("button", { name: "新增来源" }));
  fireEvent.click(screen.getByRole("button", { name: "筛选 1" }));
  expect(screen.getByLabelText("实际参数（JSON）")).toHaveValue('{"N":');
});
