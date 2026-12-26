import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";

import { FormulaEditor } from "@/components/formula-editor";

function ControlledEditor({ initial = "" }: { initial?: string }) {
  const [text, setText] = useState(initial);
  return <FormulaEditor value={text} onChange={setText} />;
}

describe("FormulaEditor 自动补全与中文输入法", () => {
  it("中文拼音输入法在带分隔符组合并上屏后自动弹出补全并可回车接受", async () => {
    render(<ControlledEditor initial="a:=" />);
    const input = screen.getByRole("textbox", { name: "公式文本" }) as HTMLTextAreaElement;
    fireEvent.focus(input);

    // 模拟主流拼音输入法：先输入带分隔符的预编辑串 zui'xin，再上屏为更短的中文“最新”（Chromium 顺序：change -> compositionEnd）
    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: "a:=zui'xin", selectionStart: 10, selectionEnd: 10 } });
    expect(screen.queryByRole("listbox", { name: "补全候选" })).not.toBeInTheDocument();

    fireEvent.change(input, { target: { value: "a:=最新", selectionStart: 5, selectionEnd: 5 } });
    input.setSelectionRange(5, 5);
    fireEvent.compositionEnd(input);

    const option = await screen.findByRole("option", { name: /DYNAINFO\(7\)/ });
    expect(option).toBeInTheDocument();

    fireEvent.keyDown(input, { key: "Enter" });
    expect(input.value).toBe("a:=DYNAINFO(7)");
  });

  it("兼容 compositionEnd 早于 change 触发的浏览器顺序并可补全 FINANCE(3)", async () => {
    render(<ControlledEditor initial="a:=" />);
    const input = screen.getByRole("textbox", { name: "公式文本" }) as HTMLTextAreaElement;
    fireEvent.focus(input);

    fireEvent.compositionStart(input);
    fireEvent.change(input, { target: { value: "a:=pin'zhong", selectionStart: 12, selectionEnd: 12 } });
    fireEvent.compositionEnd(input);
    fireEvent.change(input, { target: { value: "a:=品种", selectionStart: 5, selectionEnd: 5 } });

    expect(await screen.findByRole("option", { name: /FINANCE\(3\)/ })).toBeInTheDocument();
  });

  it("Esc 关闭补全后退格不会重新弹出", async () => {
    render(<ControlledEditor initial="a:=" />);
    const input = screen.getByRole("textbox", { name: "公式文本" }) as HTMLTextAreaElement;
    fireEvent.focus(input);

    fireEvent.change(input, { target: { value: "a:=ma", selectionStart: 5, selectionEnd: 5 } });
    expect(await screen.findByRole("listbox", { name: "补全候选" })).toBeInTheDocument();

    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("listbox", { name: "补全候选" })).not.toBeInTheDocument();

    fireEvent.change(input, { target: { value: "a:=m", selectionStart: 4, selectionEnd: 4 } });
    expect(screen.queryByRole("listbox", { name: "补全候选" })).not.toBeInTheDocument();
  });
});
