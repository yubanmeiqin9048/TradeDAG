import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import type { FeeRule } from "@/api/workbench";

import { UnitsPage } from "./units";

const NOW = "2026-12-04T02:30:00+00:00";
const FEE: FeeRule = {
  commission_rate: "0.00025",
  minimum_commission: "5",
  transfer_fee_rate: "0.00001",
  stamp_tax_rate: "0.0005",
};

afterEach(() => vi.unstubAllGlobals());

it("A 股交易费用说明四项口径并按新字段保存", async () => {
  let current = FEE;
  const sent: FeeRule[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/units")) {
        return new Response(JSON.stringify({ items: [], total: 0, refreshed_at: NOW }), { status: 200 });
      }
      if (path.endsWith("/account/fee-rule")) {
        if (options?.method === "PUT") {
          current = JSON.parse(options.body as string) as FeeRule;
          sent.push(current);
        }
        return new Response(JSON.stringify(current), { status: 200 });
      }
      return new Response(JSON.stringify({ code: "not_found", message: "尚无账户快照" }), { status: 404 });
    }),
  );

  render(<UnitsPage />);

  const entry = await screen.findByRole("button", { name: /A 股交易费用/ });
  expect(entry).toHaveTextContent("最低 5 元");
  fireEvent.click(entry);

  expect(await screen.findByRole("heading", { name: "A 股交易费用" })).toBeInTheDocument();
  expect(screen.getByText(/对本账户所有交易单元生效/)).toBeInTheDocument();
  expect(screen.getByText("每笔委托")).toBeInTheDocument();
  expect(screen.getByText(/仅卖出/)).toBeInTheDocument();
  expect(screen.getAllByText(/买卖双向/)).toHaveLength(2);

  const commission = screen.getByLabelText(/佣金费率/);
  expect(commission).toHaveAttribute("placeholder", "如 0.00025");
  expect(screen.getByLabelText(/最低佣金（元）/)).toHaveAttribute("placeholder", "如 5");
  expect(screen.getByLabelText(/过户费率/)).toHaveAttribute("placeholder", "如 0.00001");
  expect(screen.getByLabelText(/印花税率/)).toHaveAttribute("placeholder", "如 0.0005");

  fireEvent.change(commission, { target: { value: "0.0003" } });
  fireEvent.change(screen.getByLabelText(/最低佣金（元）/), { target: { value: "6" } });
  fireEvent.change(screen.getByLabelText(/过户费率/), { target: { value: "0.00002" } });
  fireEvent.change(screen.getByLabelText(/印花税率/), { target: { value: "0.0006" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 A 股交易费用" }));

  await waitFor(() =>
    expect(sent).toEqual([
      {
        commission_rate: "0.0003",
        minimum_commission: "6",
        transfer_fee_rate: "0.00002",
        stamp_tax_rate: "0.0006",
      },
    ]),
  );
});
