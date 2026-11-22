import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import App from "./App";
import { page, transport } from "./test-transport";
it("从工作流进入六区；分页保留完整总数，离开草稿必须明确放弃", async () => {
  window.history.replaceState(null, "", "/");
  const w = {
    workflow_id: "w1",
    name: "开盘规则",
    revision_id: "r1",
    archived: false,
    authorized: false,
    paused: true,
  };
  const calls = transport((_, p, __, q) =>
    p === "/workflows"
      ? page(Number(q.get("offset")) === 0 ? [w] : [{ ...w, workflow_id: "w2", name: "第二页规则" }], 51)
      : p === "/workflows/w1"
        ? w
        : p.endsWith("/revisions/r1")
          ? { workflow_id: "w1", revision_id: "r1", graph: { nodes: [], edges: [] } }
          : p === "/node-types"
            ? [{ kind: "source", name: "来源", input_types: [] }]
            : p === "/status"
              ? [{ service: "calendar", state: "closed", reason: "休市", checked_at: null }]
              : page([]),
  );
  render(<App />);
  fireEvent.click(await screen.findByText("下一页"));
  expect(await screen.findByText(/第二页规则/)).toBeVisible();
  expect(calls.at(-1)?.query.get("offset")).toBe("50");
  fireEvent.click(screen.getByText("上一页"));
  fireEvent.click(await screen.findByText(/开盘规则 · 暂停/));
  fireEvent.click(await screen.findByText("添加来源"));
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  fireEvent.click(screen.getByRole("link", { name: "系统状态" }));
  expect(screen.getByText("节点设置")).toBeVisible();
  expect(confirm).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("link", { name: "系统状态" }));
  expect(await screen.findByText("休市")).toBeVisible();
  await waitFor(() =>
    expect(screen.getByRole("link", { name: "系统状态" })).toHaveAttribute("aria-current", "page"),
  );
});
