import { fireEvent, render, screen } from "@testing-library/react";
import { vi } from "vitest";

import UnitFeeSettings from "./UnitFeeSettings";
import { jsonResponse } from "./test-mock";

it("费用设置以小数费率保存并显示规则计费口径", async () => {
  vi.stubGlobal("fetch", vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method !== "PUT") return jsonResponse(null);
    const command = JSON.parse(String(init.body));
    expect(command.expected_revision).toBe(0);
    expect(command.commission_rate).toBe("0.0003");
    expect(command.minimum_commission).toBe("5.00");
    return jsonResponse({ ...command, revision: 1, rule_id: "rule-1" });
  }));
  render(<UnitFeeSettings />);
  await screen.findByText("尚未配置费用规则");
  fireEvent.change(screen.getByLabelText("佣金费率"), { target: { value: "0.0003" } });
  fireEvent.change(screen.getByLabelText("最低佣金（元）"), { target: { value: "5.00" } });
  fireEvent.click(screen.getByRole("button", { name: "保存费用规则" }));
  await screen.findByText("当前费用设置修订 1");
  expect(screen.getByText(/不代表券商对账费用/)).toBeInTheDocument();
});
