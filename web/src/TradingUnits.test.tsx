import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";

import TradingUnits from "./TradingUnits";
import { jsonResponse } from "./test-mock";

it("单元通过账户查询、预览和确认取得现金，冲突后保留错误供重新预览", async () => {
  const unit = { unit_id: "unit-1", name: "长期", revision: 1, cash: "0.00", max_holdings: 3, allocation_mode: "remaining_slots", archived: false };
  let confirmed = false;
  let conflict = true;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/confirm")) {
      if (conflict) { conflict = false; return jsonResponse({ detail: "账户快照或本地占用已变化，请重新预览。" }, 409); }
      confirmed = true;
      return jsonResponse({ preview_id: "preview-1", confirmed: true });
    }
    if (url.includes("/preview")) {
      const command = JSON.parse(String(init?.body));
      expect(command.cash).toBe("1000.00");
      return jsonResponse({ preview_id: "preview-1", command, confirmed: false });
    }
    if (url.includes("/ledger")) return jsonResponse({ unit: { ...unit, cash: confirmed ? "1000.00" : "0.00" }, positions: [], reservations: [], reserved_cash: "0.00", occupied_slots: 0, pending_items: [] });
    if (url === "/api/account-assets") return jsonResponse({ account: { account_id: "隔离账户", available_cash: "2000.00", completed_at: "2026-11-20T01:00:00Z", positions: [] }, unallocated_cash: confirmed ? "1000.00" : "2000.00", unallocated_positions: [], issues: [] });
    return jsonResponse({ items: [unit], total: 1, updated_at: "2026-11-20T01:00:00Z" });
  }));
  render(<TradingUnits />);
  fireEvent.click(await screen.findByRole("button", { name: "长期" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "查询账户资产" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "查询账户资产" }));
  await screen.findByText(/未分配现金：2000.00/);
  fireEvent.change(screen.getByLabelText("归属现金（元）"), { target: { value: "1000.00" } });
  fireEvent.click(screen.getByRole("button", { name: "预览资产归属" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认本次归属" }));
  await screen.findByRole("alert");
  expect(screen.queryByRole("button", { name: "确认本次归属" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "预览资产归属" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认本次归属" }));
  await waitFor(() => expect(screen.getByText(/单元现金：1000.00/)).toBeInTheDocument());
});
