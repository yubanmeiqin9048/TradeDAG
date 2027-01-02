import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { OverviewDailyPnl } from "@/shared/api/resources";

import { PnlChart } from "./pnl-chart";

const SAMPLE_CURVE: OverviewDailyPnl[] = [
  {
    trading_date: "2026-12-18",
    realized_pnl: "0.00",
    cumulative_pnl: "0.00",
    drawdown_amount: "0.00",
    drawdown_ratio: null,
    cumulative_return: "0.0000",
    buy_count: 1,
    sell_count: 0,
    win_count: 0,
    loss_count: 0,
    turnover: "10000.00",
    fees: "5.00",
  },
  {
    trading_date: "2026-12-21",
    realized_pnl: "2034.85",
    cumulative_pnl: "2034.85",
    drawdown_amount: "0.00",
    drawdown_ratio: null,
    cumulative_return: "0.0203",
    buy_count: 0,
    sell_count: 1,
    win_count: 1,
    loss_count: 0,
    turnover: "20000.00",
    fees: "15.00",
  },
  {
    trading_date: "2026-12-22",
    realized_pnl: "-993.10",
    cumulative_pnl: "1041.75",
    drawdown_amount: "993.10",
    drawdown_ratio: "0.00971234",
    cumulative_return: "0.0104175",
    buy_count: 1,
    sell_count: 0,
    win_count: 0,
    loss_count: 1,
    turnover: "18452.00",
    fees: "1.55",
  },
];

afterEach(() => {
  cleanup();
});

describe("PnlChart", () => {
  it("悬停切换峰值日与回撤日时固定两行信息栏且回撤占位不消失", () => {
    const { container } = render(<PnlChart data={SAMPLE_CURVE} mode="cumulative" />);

    expect(screen.getByText("2026-12-22")).toBeInTheDocument();
    expect(screen.getByText("(+1.04%)")).toBeInTheDocument();
    expect(screen.getByText("(-0.97%)")).toBeInTheDocument();

    const peakHit = container.querySelector('rect[data-hit-date="2026-12-21"]');
    expect(peakHit).not.toBeNull();
    fireEvent.mouseEnter(peakHit!);

    expect(screen.getByText("2026-12-21")).toBeInTheDocument();
    expect(screen.getByText("距峰回撤 0.00 元")).toBeInTheDocument();

    const svg = screen.getByRole("img", { name: "累计已实现收益曲线" });
    fireEvent.mouseLeave(svg);
    expect(screen.getByText("2026-12-22")).toBeInTheDocument();
  });

  it("折线与柱状图模式下命中矩形严格无缝不重叠且不越出绘图区", () => {
    for (const mode of ["cumulative", "daily", "drawdown"] as const) {
      const { container, unmount } = render(<PnlChart data={SAMPLE_CURVE} mode={mode} />);
      const rects = [...container.querySelectorAll<SVGRectElement>("rect[data-hit-date]")];
      expect(rects).toHaveLength(SAMPLE_CURVE.length);

      let prevRight = 58;
      for (const rect of rects) {
        const x = Number(rect.getAttribute("x"));
        const w = Number(rect.getAttribute("width"));
        expect(x).toBeCloseTo(prevRight, 5);
        expect(w).toBeGreaterThan(0);
        prevRight = x + w;
      }
      expect(prevRight).toBeCloseTo(664, 5);
      unmount();
    }
  });

  it("点击命中矩形触发日期下钻回调", () => {
    const onSelect = vi.fn();
    const { container } = render(<PnlChart data={SAMPLE_CURVE} mode="cumulative" onSelectDate={onSelect} />);

    const hit = container.querySelector('rect[data-hit-date="2026-12-21"]');
    expect(hit).not.toBeNull();
    fireEvent.click(hit!);
    expect(onSelect).toHaveBeenCalledWith("2026-12-21");
  });

  it("移出图表返回已选交易日，单点数据在绘图区居中并可整段命中", () => {
    const { container, rerender } = render(
      <PnlChart data={SAMPLE_CURVE} mode="daily" selectedDate="2026-12-18" />,
    );
    fireEvent.mouseEnter(container.querySelector('rect[data-hit-date="2026-12-21"]')!);
    expect(screen.getByText("2026-12-21")).toBeInTheDocument();
    fireEvent.mouseLeave(screen.getByRole("img"));
    expect(screen.getByText("2026-12-18")).toBeInTheDocument();

    rerender(<PnlChart data={SAMPLE_CURVE.slice(-1)} mode="drawdown" selectedDate="2026-12-18" />);
    expect(screen.getByText("2026-12-22")).toBeInTheDocument();
    expect(screen.getByText("12-22")).toHaveAttribute("x", "361");
    expect(container.querySelector("rect[data-hit-date]")).toHaveAttribute("width", "606");
  });

  it("读数条支持自动换行不裁切，并响应 pointerEnter 与 pointerDown 切换读数", () => {
    const { container } = render(<PnlChart data={SAMPLE_CURVE} mode="cumulative" />);
    const dateEl = screen.getByText("2026-12-22");
    const row1 = dateEl.parentElement!;
    const row2 = row1.nextElementSibling!;
    expect(row1.className).toContain("flex-wrap");
    expect(row1.className).not.toContain("overflow-hidden");
    expect(row1.className).not.toContain("whitespace-nowrap");
    expect(row2.className).toContain("flex-wrap");
    expect(row2.className).not.toContain("overflow-hidden");
    expect(row2.className).not.toContain("whitespace-nowrap");

    fireEvent.pointerEnter(container.querySelector('rect[data-hit-date="2026-12-21"]')!);
    expect(screen.getByText("2026-12-21")).toBeInTheDocument();

    fireEvent.pointerDown(container.querySelector('rect[data-hit-date="2026-12-18"]')!);
    expect(screen.getByText("2026-12-18")).toBeInTheDocument();
  });
});
