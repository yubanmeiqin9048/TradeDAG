import { render, screen, fireEvent, within, waitFor } from "@testing-library/react";
import { it, expect } from "vitest";
import { FormulaEditor } from "./Formulas";
import { page, transport } from "./test-transport";
it("引用冲突显示位置；编辑预设时对同一命令的未知结果重试沿用幂等键", async () => {
  const f = {
    formula_id: "f",
    name: "当前公式",
    parameters: [],
    outputs: [{ name: "A", kind: "number" as const }],
    text: "A:1;",
  };
  const preset = { formula_id: "f", preset_id: "pre", name: "开盘参数", parameters: { N: 8 } },
    use = {
      formula_id: "f",
      output: "A",
      parameters: { N: 8 },
      inputs: { period: "day", adjustment: "none", window: 21, include_in_progress: false },
    };
  let retries = 0;
  const calls = transport((m, p, b) =>
    p.endsWith("/references")
      ? page([{ workflow_id: "w", revision_id: "r", node_id: "n", context: "candidate", use }])
      : p.endsWith("/presets")
        ? page([preset])
        : m === "PUT" && p.endsWith("/pre")
          ? retries++
            ? b
            : Response.json({ code: "commit_unknown", message: "写入结果未知" }, { status: 503 })
          : Response.json(
              {
                code: "reference_conflict",
                message: "当前输出被引用",
                node_id: "n",
                workflow_id: "w",
                field: "outputs",
              },
              { status: 409 },
            ),
  );
  render(<FormulaEditor initial={f} changed={() => {}} />);
  expect(await screen.findByText("定位引用节点")).toHaveAttribute("href", expect.stringContaining("node_id=n"));
  fireEvent.click(screen.getByText("保存当前定义"));
  expect(await screen.findByText("当前输出被引用")).toBeVisible();
  fireEvent.click(await screen.findByRole("button", { name: "开盘参数" }));
  const edit = screen.getByLabelText("N");
  fireEvent.change(edit, { target: { value: "13" } });
  fireEvent.click(screen.getByText("保存命名预设"));
  expect(await screen.findByText("写入结果未知")).toBeVisible();
  fireEvent.click(screen.getByText("保存命名预设"));
  await waitFor(() => expect(calls.filter((c) => c.path.endsWith("/pre"))).toHaveLength(2));
  const [first, second] = calls.filter((c) => c.path.endsWith("/pre"));
  expect(second.key).toBe(first.key);
  expect(second.body).toEqual({ ...preset, parameters: { N: 13 } });
  expect(within(screen.getByRole("region", { name: "当前引用位置" })).getByText("8")).toBeVisible();
});
