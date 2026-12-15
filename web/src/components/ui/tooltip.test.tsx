import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";

import { Tip, TooltipProvider } from "@/components/ui/tooltip";

afterEach(() => cleanup());

function renderTip() {
  render(
    <TooltipProvider>
      <Tip content="账户账本">
        <button type="button">账户账本</button>
      </Tip>
    </TooltipProvider>,
  );
  return screen.getByRole("button", { name: "账户账本" });
}

it("鼠标点击后切出窗口再切回不会因恢复焦点重新弹出气泡提示", async () => {
  const button = renderTip();

  // 真实鼠标点击：pointerdown 期间 Base UI 不因 focus 打开气泡，点击结束气泡保持关闭。
  fireEvent.pointerDown(button);
  fireEvent.focus(button);
  fireEvent.pointerUp(document);
  fireEvent.click(button);
  expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

  // 切到其它应用再切回：浏览器会对仍持有焦点的按钮再次派发 focus，不得重弹气泡。
  fireEvent.blur(window);
  fireEvent.focus(button);
  expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

  // 之后的键盘导航仍应正常显示气泡。
  fireEvent.blur(button);
  fireEvent.keyDown(window, { key: "Tab" });
  button.focus();
  expect(await screen.findByRole("tooltip")).toHaveTextContent("账户账本");
});