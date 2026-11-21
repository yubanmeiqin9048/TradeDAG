import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { WorkflowEditor } from "./Workflow";
import { page, transport } from "./test-transport";
const workflow = {
  workflow_id: "flow",
  name: "测试图",
  revision_id: "r1",
  paused: false,
  authorized: true,
  archived: false,
};
const revision = { workflow_id: "flow", revision_id: "r1", graph: { nodes: [], edges: [] } };
it("草稿先整图校验，修订冲突不覆盖；真实运行只携带已保存修订", async () => {
  const calls = transport((m, p) =>
    p === "/node-types"
      ? [{ kind: "take", name: "截取", input_types: ["candidate"] }]
      : m === "GET"
        ? page([])
        : p.endsWith("/validate")
          ? { valid: true }
          : p.endsWith("/revisions")
            ? Response.json(
                {
                  code: "revision_conflict",
                  message: "修订已变更",
                  expected_revision_id: "r1",
                  current_revision_id: "r2",
                },
                { status: 409 },
              )
            : {
                run_id: "run1",
                workflow_id: "flow",
                revision_id: "r1",
                trigger_id: "t1",
                started_at: "2026-11-20T09:30:00+08:00",
                deadline: "2026-11-20T09:35:00+08:00",
                ended_at: null,
                status: "running",
              },
  );
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<WorkflowEditor initial={workflow} revision={revision} changed={() => {}} />);
  fireEvent.click(await screen.findByRole("button", { name: "添加截取" }));
  fireEvent.change(screen.getByLabelText("截取数量"), { target: { value: "7" } });
  fireEvent.click(screen.getByRole("button", { name: "校验并保存新修订" }));
  expect(await screen.findByText("修订已变更")).toBeVisible();
  const writes = calls.filter((r) => r.method !== "GET");
  expect(writes.map((r) => r.path)).toEqual(["/workflows/flow/validate", "/workflows/flow/revisions"]);
  expect(writes[1].body).toMatchObject({
    expected_revision_id: "r1",
    graph: { nodes: [{ config: { kind: "take", count: 7 } }] },
  });
  expect(screen.getByLabelText("截取数量")).toHaveValue(7);
  fireEvent.click(screen.getByRole("button", { name: "运行已保存修订 r1" }));
  await waitFor(() =>
    expect(calls.at(-1)?.body ?? calls.find((r) => r.method === "POST" && r.path.endsWith("/runs"))?.body).toEqual(
      { revision_id: "r1" },
    ),
  );
  expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("可能真实发单"));
});
