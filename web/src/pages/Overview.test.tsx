import { render, screen, within } from "@testing-library/react";

import { listing, overview } from "../test-fixtures";
import { mockRoutes } from "../test-mock";
import Overview from "./Overview";

beforeEach(() => {
  window.history.replaceState({}, "", "/");
  mockRoutes({ "/api/pools": listing(), "/api/overview": overview });
});

it("按批次展示候选、因子汇总与单股指标", async () => {
  render(<Overview />);

  expect(await screen.findByText("3 只候选，1 只通过，1 只淘汰，1 只待复查。")).toBeInTheDocument();

  const summary = await screen.findByLabelText("报告摘要");
  expect(within(summary).getByText("候选")).toBeInTheDocument();
  expect(within(summary).getByText("3")).toBeInTheDocument();
  expect(within(summary).getAllByText("1")).toHaveLength(3);

  const factors = screen.getByLabelText("逐因子指标单");
  expect(within(factors).getByText("量比")).toBeInTheDocument();
  expect(within(factors).getByText("昨日涨幅")).toBeInTheDocument();
  expect(within(factors).getByText("开盘涨幅")).toBeInTheDocument();
  expect(within(factors).getByText("1/1")).toBeInTheDocument();

  expect(screen.getByText("002371 北方华创")).toBeInTheDocument();
});
