import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { DateRangePicker } from "./date-range-picker";

afterEach(cleanup);

it("支持快捷区间高亮选中、双月日历两步选区自动排序及直接输入 YYYYMMDD 格式化", () => {
  const onPreset = vi.fn();
  function Harness() {
    const [startDate, setStartDate] = useState("2026-09-01");
    const [endDate, setEndDate] = useState("2026-10-15");
    const [activePreset, setActivePreset] = useState<"5d" | "1m" | null>("1m");
    return (
      <DateRangePicker
        startDate={startDate}
        endDate={endDate}
        maxDate="2026-10-31"
        presets={[
          { key: "5d", label: "近 5 交易日" },
          { key: "1m", label: "近 1 个月" },
        ]}
        activePreset={activePreset}
        onSelectPreset={(k) => {
          onPreset(k);
          setActivePreset(k);
          if (k === "5d") {
            setStartDate("2026-10-09");
            setEndDate("2026-10-15");
          }
        }}
        onStartDateChange={(v) => {
          setActivePreset(null);
          setStartDate(v);
        }}
        onEndDateChange={(v) => {
          setActivePreset(null);
          setEndDate(v);
        }}
        onRangeChange={(s, e) => {
          setActivePreset(null);
          setStartDate(s);
          setEndDate(e);
        }}
        startAriaLabel="测试起始日期"
        endAriaLabel="测试结束日期"
      />
    );
  }

  render(<Harness />);

  // 打开日历弹层，校验当前快捷区间高亮
  fireEvent.click(screen.getByRole("button", { name: "打开日期区间日历" }));
  const presetGroup = screen.getByRole("group", { name: "快捷日期区间" });
  expect(within(presetGroup).getByRole("button", { name: "近 1 个月" })).toHaveAttribute("aria-pressed", "true");
  expect(within(presetGroup).getByRole("button", { name: "近 5 交易日" })).toHaveAttribute("aria-pressed", "false");

  // 点击另一个快捷区间
  fireEvent.click(within(presetGroup).getByRole("button", { name: "近 5 交易日" }));
  expect(onPreset).toHaveBeenCalledWith("5d");
  expect(screen.getByLabelText("测试起始日期")).toHaveValue("2026-10-09");
  expect(screen.getByLabelText("测试结束日期")).toHaveValue("2026-10-15");

  // 重新打开日历，反向点击两个日期自动按起止排序
  fireEvent.click(screen.getByRole("button", { name: "打开日期区间日历" }));
  fireEvent.click(screen.getByRole("button", { name: "2026-10-20" }));
  expect(screen.getByText(/已选起始 2026-10-20/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "2026-10-10" }));
  expect(screen.getByLabelText("测试起始日期")).toHaveValue("2026-10-10");
  expect(screen.getByLabelText("测试结束日期")).toHaveValue("2026-10-20");

  // 直接输入紧凑 8 位日期自动规范为 YYYY-MM-DD
  const startInput = screen.getByLabelText("测试起始日期");
  fireEvent.change(startInput, { target: { value: "20260908" } });
  fireEvent.blur(startInput);
  expect(startInput).toHaveValue("2026-09-08");
});
