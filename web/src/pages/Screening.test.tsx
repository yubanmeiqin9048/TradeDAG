import { render, screen, within } from "@testing-library/react";

import { listing, overview } from "../test-fixtures";
import { mockRoutes } from "../test-mock";
import Screening from "./Screening";

beforeEach(() => {
  window.history.replaceState({}, "", "/screen");
  mockRoutes({ "/api/pools": listing(), "/api/overview": overview });
});

it("回放候选并仅按筛选因子计数", async () => {
  render(<Screening />);

  const stages = await screen.findByLabelText("流程阶段");
  const stage = (label: string) => within(stages).getByText(label).parentElement as HTMLElement;
  expect(within(stage("候选")).getByText("3")).toBeInTheDocument();
  expect(within(stage("因子")).getByText("3")).toBeInTheDocument();
  expect(within(stage("条件")).getByText("1")).toBeInTheDocument();
  expect(within(stage("排序")).getByText("开盘涨幅降序")).toBeInTheDocument();
  expect(within(stage("有序")).getByText("1")).toBeInTheDocument();

  const rowFor = (code: string) => {
    const row = screen
      .getAllByText(code)
      .map((cell) => cell.closest("tr"))
      .find((value): value is HTMLTableRowElement => value !== null);
    expect(row).toBeDefined();
    return row!;
  };

  const passedRow = rowFor("002371");
  expect(within(passedRow).getByText("1/1")).toBeInTheDocument();

  const rejectedRow = rowFor("600584");
  expect(within(rejectedRow).getByText("1/3")).toBeInTheDocument();

  const missingRow = rowFor("688981");
  expect(within(missingRow).getByText(/2\/3/)).toBeInTheDocument();
  expect(within(missingRow).getByText(/缺测 1/)).toBeInTheDocument();
});
