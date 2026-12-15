import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { NumberInput } from "@/components/ui/number-input";
import { Progress } from "@/components/ui/progress";

afterEach(cleanup);

it("进度按原始区间计算，非有限值不标为完成", () => {
  const { rerender } = render(<Progress min={-10} max={0} value={-5} />);
  const progress = screen.getByRole("progressbar");
  expect(progress).toHaveAttribute("aria-valuemin", "-10");
  expect(progress).toHaveAttribute("aria-valuemax", "0");
  expect(progress).toHaveAttribute("aria-valuenow", "-5");

  rerender(<Progress value={Infinity} />);
  expect(progress).not.toHaveAttribute("aria-valuenow");
});

it("必填数值可临时清空，失焦恢复受控值而不写回空值或零", () => {
  const onChange = vi.fn();
  render(<NumberInput aria-label="窗口根数" integer value={20} onChange={onChange} />);
  const input = screen.getByRole("textbox", { name: "窗口根数" });
  expect(input).toBeRequired();
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "" } });
  expect(input).toHaveValue("");
  fireEvent.blur(input);
  expect(input).toHaveValue("20");
  expect(onChange).not.toHaveBeenCalled();
});

it("整数输入在编辑时允许小数文本，回调只收到原语格式化后的整数", () => {
  const onChange = vi.fn();
  render(<NumberInput aria-label="间隔秒数" integer value={5} onChange={onChange} />);
  const input = screen.getByRole("textbox", { name: "间隔秒数" });
  fireEvent.change(input, { target: { value: "2.8" } });
  expect(input).toHaveValue("2.8");
  expect(onChange).toHaveBeenCalledWith(3);
});

it("小数输入与失焦显示保留细粒度公式阈值", () => {
  function Threshold() {
    const [value, setValue] = useState(1);
    return (
      <>
        <NumberInput aria-label="阈值" value={value} onChange={setValue} />
        <output>{value}</output>
      </>
    );
  }
  render(<Threshold />);
  const input = screen.getByRole("textbox", { name: "阈值" });
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "-0.0000000000123" } });
  expect(screen.getByRole("status")).toHaveTextContent(String(-0.0000000000123));
  fireEvent.blur(input);
  expect(input).toHaveValue("-0.0000000000123");
});
