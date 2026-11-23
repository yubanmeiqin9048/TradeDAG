import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Graph } from "../../api/types";
import { ScheduleEditor } from "./ScheduleEditor";

const GRAPH: Graph = {
  nodes: [],
  edges: [],
  windows: [{ start: "09:30:00", end: "11:30:00" }],
  interval_seconds: null,
  daily_times: [],
  run_seconds: 300,
  result_seconds: 60,
  plan_seconds: 60,
};

afterEach(cleanup);

describe("ScheduleEditor", () => {
  it("切换为固定间隔时清空每日时刻", () => {
    const onChange = vi.fn();
    render(<ScheduleEditor graph={GRAPH} onChange={onChange} />);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "interval" } });
    expect(onChange).toHaveBeenCalledWith({ interval_seconds: 60, daily_times: [] });
  });

  it("切换为每日时刻时默认取首个窗口开始", () => {
    const onChange = vi.fn();
    render(<ScheduleEditor graph={GRAPH} onChange={onChange} />);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "daily" } });
    expect(onChange).toHaveBeenCalledWith({ interval_seconds: null, daily_times: ["09:30:00"] });
  });

  it("窗口时刻补齐秒并整体替换窗口列表", () => {
    const onChange = vi.fn();
    render(<ScheduleEditor graph={GRAPH} onChange={onChange} />);
    fireEvent.change(screen.getByLabelText("窗口 1 结束"), { target: { value: "11:00" } });
    expect(onChange).toHaveBeenCalledWith({ windows: [{ start: "09:30:00", end: "11:00:00" }] });
  });

  it("只显示调度字段的服务端错误", () => {
    const { rerender } = render(
      <ScheduleEditor graph={GRAPH} problem={{ code: "invalid", message: "自动触发须配置窗口", field: "windows" }} onChange={vi.fn()} />,
    );
    expect(screen.queryByText("自动触发须配置窗口")).not.toBeNull();
    rerender(
      <ScheduleEditor graph={GRAPH} problem={{ code: "invalid", message: "节点标识为空或重复", field: "node_id" }} onChange={vi.fn()} />,
    );
    expect(screen.queryByText("节点标识为空或重复")).toBeNull();
  });
});
