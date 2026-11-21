import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { Ownership, Fees } from "./Ledger";
import { transport } from "./test-transport";
it("仅确认已预览的归属，重新编辑使预览失效", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const calls = transport((_, p, b) =>
    p === "/allocations"
      ? { allocation_id: "a1", allocation: b, status: "preview" }
      : {
          allocation_id: "a1",
          allocation: { unit_id: "u", account_snapshot_id: "s", cash: "10.50", lots: [] },
          status: "confirmed",
        },
  );
  render(
    <Ownership
      unit_id="u"
      assets={{ cash: "30", account_snapshot_id: "s", holdings: [], differences: [] }}
      changed={() => {}}
    />,
  );
  const cash = screen.getByLabelText("现金（元）");
  fireEvent.change(cash, { target: { value: "10.50" } });
  fireEvent.click(screen.getByText("预览资产归属"));
  expect(await screen.findByRole("button", { name: "确认此份归属" })).toBeEnabled();
  fireEvent.change(cash, { target: { value: "11.50" } });
  expect(screen.queryByText("确认此份归属")).toBeNull();
  fireEvent.click(screen.getByText("预览资产归属"));
  fireEvent.click(await screen.findByText("确认此份归属"));
  await waitFor(() =>
    expect(calls.at(-1)).toMatchObject({ method: "POST", path: "/allocations/a1/confirm", body: undefined }),
  );
  expect(calls[1].body).toEqual({ account_snapshot_id: "s", unit_id: "u", cash: "11.50", lots: [] });
});
it("初始费用缺失不假定零费率，仍然可以显式设置", async () => {
  const calls = transport((m) =>
    m === "GET"
      ? Response.json({ code: "missing_input", message: "尚未配置费用规则" }, { status: 409 })
      : { commission_rate: "0.001", minimum_commission: "5", buy_tax_rate: "0", sell_tax_rate: "0.001" },
  );
  render(<Fees />);
  expect(await screen.findByText("尚未配置费用规则")).toBeVisible();
  expect(screen.getByText("保存费用规则")).toBeDisabled();
  for (const [text, value] of [
    ["佣金率（0.001 表示千一）", "0.001"],
    ["最低佣金（元）", "5"],
    ["买入税率", "0"],
    ["卖出税率", "0.001"],
  ])
    fireEvent.change(screen.getByLabelText(text), { target: { value } });
  fireEvent.click(screen.getByText("保存费用规则"));
  await waitFor(() =>
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      commission_rate: "0.001",
      minimum_commission: "5",
      buy_tax_rate: "0",
      sell_tax_rate: "0.001",
    }),
  );
});
