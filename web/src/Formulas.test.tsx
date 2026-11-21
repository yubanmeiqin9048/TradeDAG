import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { FormulaEditor } from "./Formulas";
import { transport, page } from "./test-transport";
it("试算使用编辑中的文本和递推窗口，不保存或触发运行", async () => {
  const def = {
    formula_id: "macd",
    name: "MACD",
    text: "DIF:C;",
    outputs: [{ name: "DIF", kind: "number" as const }],
    parameters: [],
  };
  const calls = transport((m, p, b) =>
    m === "GET"
      ? page([])
      : p === "/formulas/trial"
        ? { value: 4.25, use: (b as { use: unknown }).use, inputs: [] }
        : undefined,
  );
  render(<FormulaEditor initial={def} changed={() => {}} />);
  fireEvent.change(screen.getByLabelText("公式文本"), { target: { value: "DIF:C*2;" } });
  fireEvent.change(screen.getByLabelText("代码"), { target: { value: "000001" } });
  fireEvent.click(screen.getByRole("button", { name: "试算当前草稿" }));
  expect(await screen.findByText("4.25")).toBeVisible();
  expect(calls.filter((c) => c.method !== "GET").map((c) => c.body)).toEqual([
    expect.objectContaining({
      definition: { ...def, text: "DIF:C*2;" },
      subject: { market: "SZ", code: "000001" },
      use: expect.objectContaining({ inputs: expect.objectContaining({ window: 500 }) }),
    }),
  ]);
});
