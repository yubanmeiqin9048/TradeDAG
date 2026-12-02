import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { api, type Revision, type Workflow } from "@/api/workbench";

import { GraphEditor } from ".";

vi.mock("./canvas", () => ({
  Canvas: ({ flagged, onSelect }: { flagged: Set<string>; onSelect: (value: unknown) => void }) => (
    <div data-testid="canvas" data-flagged={[...flagged].join("|")}>
      <button type="button" onClick={() => onSelect({ node: "trigger" })}>选择入口</button>
    </div>
  ),
}));

vi.mock("./node-form", () => ({
  NodeForm: ({
    config,
    onChange,
  }: {
    config: { kind: string; [key: string]: unknown };
    onChange: (value: unknown) => void;
  }) =>
    config.kind === "trigger" ? (
      <button type="button" onClick={() => onChange({ ...config, name: "已修改入口" })}>修改入口</button>
    ) : null,
}));

const NOW = "2026-12-02T01:00:00+00:00";

afterEach(() => {
  vi.restoreAllMocks();
});

it("后端保存错误按节点身份标回画布并显示字段", async () => {
  const workflow: Workflow = {
    workflow_id: "wf-edit",
    name: "编辑测试",
    revision_id: "rev-empty",
    paused: true,
    authorized: false,
    archived: false,
    triggers: [],
  };
  const revision: Revision = {
    workflow_id: workflow.workflow_id,
    revision_id: workflow.revision_id,
    graph: {
      nodes: [
        { node_id: "trigger", x: 0, y: 0, enabled: true, config: { kind: "trigger", trigger_id: "entry", name: "入口" } },
        { node_id: "source", x: 100, y: 0, enabled: true, config: { kind: "source", strategy_id: "auction_long" } },
      ],
      edges: [{ edge_id: "launch", source_node_id: "trigger", target_node_id: "source", kind: "launch" }],
    },
  };
  const empty = { items: [], total: 0, refreshed_at: NOW };
  vi.spyOn(api, "strategies").mockResolvedValue(empty);
  vi.spyOn(api, "units").mockResolvedValue(empty);
  vi.spyOn(api, "formulas").mockResolvedValue(empty);
  vi.spyOn(api, "workflowRuns").mockResolvedValue(empty);
  const save = vi.spyOn(api, "saveRevision").mockImplementation(async (_key, _id, body) => {
    const trigger = body.graph.nodes.find((node) => node.config.kind === "trigger");
    throw new ApiError(422, {
      code: "invalid",
      message: "触发入口配置无效",
      field: "trigger_id",
      node_id: trigger?.node_id,
    });
  });

  render(
    <GraphEditor
      wf={workflow}
      revision={revision}
      nodeTypes={[{ kind: "trigger", name: "触发入口", input_types: [] }]}
      onSaved={() => undefined}
      onClose={() => undefined}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: "选择入口" }));
  fireEvent.click(screen.getByRole("button", { name: "修改入口" }));
  fireEvent.click(screen.getByRole("button", { name: "保存为新修订" }));

  expect(await screen.findByText(/后端：触发入口配置无效/)).toBeInTheDocument();
  expect(screen.getByText("trigger_id")).toBeInTheDocument();
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(screen.getByTestId("canvas").dataset.flagged).toContain("trigger");
});
