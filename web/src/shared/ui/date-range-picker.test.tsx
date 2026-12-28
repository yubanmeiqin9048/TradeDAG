import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";

import { DatePicker, DateRangePicker } from "./date-range-picker";
import { Popover, PopoverContent, PopoverTrigger } from "./popover";
import { Sheet, SheetBody, SheetContent, SheetHeader, SheetTitle } from "./sheet";
import { TimePicker } from "./time-picker";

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

it("在 Sheet 抽屉内打开日期选择器时浮层层级不低于抽屉，完整指针点击选区不误关抽屉", async () => {
  const user = userEvent.setup();
  function SheetHarness() {
    const [sheetOpen, setSheetOpen] = useState(true);
    const [startDate, setStartDate] = useState("2026-09-01");
    const [endDate, setEndDate] = useState("2026-10-15");
    return (
      <Sheet open={sheetOpen} onOpenChange={setSheetOpen}>
        <SheetContent>
          <SheetHeader>
            <SheetTitle>测试抽屉</SheetTitle>
          </SheetHeader>
          <SheetBody className="p-4">
            <DateRangePicker
              startDate={startDate}
              endDate={endDate}
              maxDate="2026-10-31"
              presets={[{ key: "1m", label: "近 1 个月" }]}
              activePreset="1m"
              onSelectPreset={() => {
                setStartDate("2026-09-15");
                setEndDate("2026-10-15");
              }}
              onStartDateChange={setStartDate}
              onEndDateChange={setEndDate}
              onRangeChange={(s, e) => {
                setStartDate(s);
                setEndDate(e);
              }}
              startAriaLabel="抽屉起始日期"
              endAriaLabel="抽屉结束日期"
            />
          </SheetBody>
        </SheetContent>
      </Sheet>
    );
  }

  render(<SheetHarness />);
  await user.click(screen.getByRole("button", { name: "打开日期区间日历" }));

  const presetGroup = await screen.findByRole("group", { name: "快捷日期区间" });
  const positioner = presetGroup.closest("[data-side]")?.parentElement as HTMLElement | null;
  expect(positioner?.className).toContain("z-50");

  await user.click(screen.getByRole("button", { name: "2026-10-08" }));
  await user.click(screen.getByRole("button", { name: "2026-10-12" }));

  expect(screen.getByRole("dialog", { name: "测试抽屉" })).toBeInTheDocument();
  expect(screen.getByLabelText("抽屉起始日期")).toHaveValue("2026-10-08");
  expect(screen.getByLabelText("抽屉结束日期")).toHaveValue("2026-10-12");
});

it("在嵌套 Popover 内（画布回放场景）打开日期选择器并点选日期不会误关外层浮层", async () => {
  const user = userEvent.setup();
  function NestedHarness() {
    const [outerOpen, setOuterOpen] = useState(true);
    const [startDate, setStartDate] = useState("2026-10-01");
    const [endDate, setEndDate] = useState("2026-10-15");
    return (
      <Popover open={outerOpen} onOpenChange={setOuterOpen}>
        <PopoverTrigger>画布回放</PopoverTrigger>
        <PopoverContent>
          <div data-testid="outer-popover" className="p-3">
            <DateRangePicker
              compact
              showInlinePresets
              startDate={startDate}
              endDate={endDate}
              maxDate="2026-10-31"
              presets={[{ key: "5d", label: "近 5 个交易日" }]}
              activePreset={null}
              onSelectPreset={() => {
                setStartDate("2026-10-09");
                setEndDate("2026-10-15");
              }}
              onStartDateChange={setStartDate}
              onEndDateChange={setEndDate}
              onRangeChange={(s, e) => {
                setStartDate(s);
                setEndDate(e);
              }}
              startAriaLabel="回放起始"
              endAriaLabel="回放结束"
            />
          </div>
        </PopoverContent>
      </Popover>
    );
  }

  render(<NestedHarness />);
  await user.click(screen.getByRole("button", { name: "打开日期区间日历" }));
  await user.click(await screen.findByRole("button", { name: "2026-10-06" }));
  await user.click(screen.getByRole("button", { name: "2026-10-14" }));

  expect(screen.getByTestId("outer-popover")).toBeInTheDocument();
  expect(screen.getByLabelText("回放起始")).toHaveValue("2026-10-06");
  expect(screen.getByLabelText("回放结束")).toHaveValue("2026-10-14");
});

it("DatePicker 支持单日日历点选、快捷今天与 YYYYMMDD 输入规范化", async () => {
  const user = userEvent.setup();
  function SingleHarness() {
    const [val, setVal] = useState("2026-10-10");
    return <DatePicker ariaLabel="交易日" value={val} onChange={setVal} maxDate="2026-10-31" />;
  }

  render(<SingleHarness />);
  await user.click(screen.getByRole("button", { name: "打开交易日日历" }));
  await user.click(await screen.findByRole("button", { name: "2026-10-16" }));
  expect(screen.getByLabelText("交易日")).toHaveValue("2026-10-16");

  const input = screen.getByLabelText("交易日");
  fireEvent.change(input, { target: { value: "20261005" } });
  fireEvent.blur(input);
  expect(input).toHaveValue("2026-10-05");
});

it("TimePicker 支持常用交易时刻一键点选、时分秒三列选择及紧凑输入规范化", async () => {
  const user = userEvent.setup();
  function ClockHarness() {
    const [val, setVal] = useState("09:26:00");
    return <TimePicker ariaLabel="每日指定时刻 1" value={val} onChange={setVal} />;
  }

  render(<ClockHarness />);
  await user.click(screen.getByRole("button", { name: "打开每日指定时刻 1选择器" }));
  await user.click(await screen.findByRole("button", { name: "14:50" }));
  expect(screen.getByLabelText("每日指定时刻 1")).toHaveValue("14:50:00");

  await user.click(screen.getByRole("button", { name: "打开每日指定时刻 1选择器" }));
  const secList = await screen.findByRole("listbox", { name: "秒" });
  await user.click(within(secList).getByRole("option", { name: "30" }));
  await user.click(screen.getByRole("button", { name: "确定" }));
  expect(screen.getByLabelText("每日指定时刻 1")).toHaveValue("14:50:30");

  const input = screen.getByLabelText("每日指定时刻 1");
  fireEvent.change(input, { target: { value: "0935" } });
  fireEvent.blur(input);
  expect(input).toHaveValue("09:35:00");
});

it("输入框聚焦打开弹层后点击确定、快捷时刻、日期或外部区域均能关闭且不重新弹出", async () => {
  const user = userEvent.setup();
  function Harness() {
    const [time, setTime] = useState("09:30:00");
    const [date, setDate] = useState("2026-10-10");
    return (
      <div>
        <TimePicker ariaLabel="时间" value={time} onChange={setTime} />
        <DatePicker ariaLabel="日期" value={date} onChange={setDate} maxDate="2026-10-31" />
        <button type="button">外部按钮</button>
      </div>
    );
  }
  render(<Harness />);

  const timeInput = screen.getByLabelText("时间");
  await user.click(timeInput);
  await user.click(await screen.findByRole("button", { name: "确定" }));
  expect(screen.queryByRole("button", { name: "确定" })).not.toBeInTheDocument();

  await user.click(timeInput);
  await user.click(await screen.findByRole("button", { name: "14:50" }));
  expect(screen.queryByRole("button", { name: "确定" })).not.toBeInTheDocument();
  expect(timeInput).toHaveValue("14:50:00");

  await user.click(timeInput);
  await user.click(screen.getByRole("button", { name: "外部按钮" }));
  expect(screen.queryByRole("button", { name: "确定" })).not.toBeInTheDocument();

  const dateInput = screen.getByLabelText("日期");
  await user.click(dateInput);
  await user.click(await screen.findByRole("button", { name: "2026-10-16" }));
  expect(screen.queryByRole("button", { name: "2026-10-16" })).not.toBeInTheDocument();
  expect(dateInput).toHaveValue("2026-10-16");

  await user.click(dateInput);
  await user.click(screen.getByRole("button", { name: "外部按钮" }));
  expect(screen.queryByRole("button", { name: "2026-10-16" })).not.toBeInTheDocument();
});
