import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { FormulaEditor, type FormulaTextProblem } from "./FormulaEditor";

function Harness({ initial = "", problem }: { initial?: string; problem?: FormulaTextProblem | null }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <FormulaEditor value={value} onChange={setValue} parameters={["FAST"]} problem={problem} ariaLabel="公式文本" />
      <output data-testid="value">{value}</output>
    </>
  );
}

describe("formula editor", () => {
  it("输入前缀后用回车接受参数补全", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.type(screen.getByRole("textbox", { name: "公式文本" }), "fa");
    expect(screen.getByRole("option", { name: /FAST/ })).toHaveAttribute("aria-selected", "true");
    await user.keyboard("{Enter}");
    expect(screen.getByTestId("value")).toHaveTextContent("FAST");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("函数补全把光标放进括号", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const input = screen.getByRole("textbox", { name: "公式文本" });
    await user.type(input, "MA");
    await user.keyboard("{Enter}");
    expect(input).toHaveValue("MA()");
    expect((input as HTMLTextAreaElement).selectionStart).toBe(3);
    expect(screen.getByText("N 周期简单移动平均（含当根）")).toBeInTheDocument();
  });

  it("Esc 关闭补全且不改动文本", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.type(screen.getByRole("textbox", { name: "公式文本" }), "CL");
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(screen.getByTestId("value")).toHaveTextContent("CL");
  });

  it("标记服务端错误行列，编辑后标记消失", async () => {
    const user = userEvent.setup();
    const problem = { message: "缺少 )", line: 1, column: 8 };
    render(<Harness initial="A:MA(C;" problem={problem} />);
    const input = screen.getByRole("textbox", { name: "公式文本" });
    expect(await screen.findByText(/第 1 行第 8 列 · 缺少 \)/)).toBeInTheDocument();
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveFocus();
    await user.keyboard("x");
    expect(screen.queryByText(/缺少 \)/)).not.toBeInTheDocument();
    expect(input).not.toHaveAttribute("aria-invalid");
  });
});
