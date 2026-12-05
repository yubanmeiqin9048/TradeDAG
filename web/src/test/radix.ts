/**
 * Radix UI 交互测试辅助：在 jsdom 中模拟浏览器对 Radix Select 与 Tabs 的标准事件序列。
 */
import { fireEvent, screen } from "@testing-library/react";

/** 打开 Radix Select 并按可见文案选择选项。 */
export function selectRadixOption(trigger: HTMLElement, optionName: string | RegExp) {
  fireEvent.keyDown(trigger, { key: "ArrowDown" });
  const option = screen.getByRole("option", { name: optionName });
  fireEvent.click(option);
}

/** 激活 Radix TabsTrigger（Radix 默认在主鼠标按下时切换标签页）。 */
export function activateRadixTab(tab: HTMLElement) {
  fireEvent.mouseDown(tab, { button: 0 });
  fireEvent.click(tab);
}
