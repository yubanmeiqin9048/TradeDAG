/**
 * Base UI 交互测试辅助：在 jsdom 中模拟浏览器指针/鼠标序列打开 Select / Combobox 并选择选项，或激活 Tabs 标签页。
 */
import { fireEvent, screen } from "@testing-library/react";

/** 打开 Base UI Select / Combobox 并按可见文案选择选项。 */
export function selectOption(trigger: HTMLElement, optionName: string | RegExp) {
  fireEvent.pointerDown(trigger);
  fireEvent.mouseDown(trigger);
  fireEvent.click(trigger);
  const option = screen.getByRole("option", { name: optionName });
  fireEvent.pointerDown(option);
  fireEvent.mouseDown(option);
  fireEvent.click(option);
}

/** 激活 Base UI TabsTrigger。 */
export function activateTab(tab: HTMLElement) {
  fireEvent.click(tab);
}
