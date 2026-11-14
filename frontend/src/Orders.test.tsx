import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import Orders from "./Orders";

test("委托页面区分累计成交和预占，撤单确认后保留稳定请求用于超时重查", async () => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
  const view = { terminal: { accepted: false, message: "Windows 查询待验收" }, pauses: [{ scope: "stock:000001", message: "未知委托暂停该股票所有股池" }], fills: [], orders: [{ order_id: "o1", operation_id: "buy-1", pool_id: "a", stock_code: "000001", trading_date: "2026-11-13", configuration_version: 2, status: "partially_filled", quantity: 900, price_yuan: "10.00", contract_no: "000123", filled_quantity: 200, filled_amount_yuan: "1980.00", filled_fee_yuan: "2.00", cancel_status: "none", message: "可靠成交已记账", reservation: { quantity: 700, principal_yuan: "7000.00", fee_yuan: "5.09" } }] };
  const requests: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/operations") {
      const request = JSON.parse(init!.body as string); requests.push(request.request_id);
      expect(request).toMatchObject({ action: "order_cancel", target_id: "o1" });
      throw new Error("连接中断");
    }
    return { ok: true, json: async () => view };
  }));
  render(<Orders />);
  expect(await screen.findByText("000123")).toBeVisible();
  expect(screen.getByText("200 股 / 1980.00 元")).toBeVisible();
  expect(screen.getByText("700 股 / 7000.00 元")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "撤销余量" }));
  expect(requests).toHaveLength(0);
  expect(screen.getByRole("dialog", { name: "确认撤销余量" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "确认撤单" }));
  expect(await screen.findByText(/保留原请求标识/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "查询原操作" }));
  await waitFor(() => expect(requests).toHaveLength(2));
  expect(requests[0]).toBe(requests[1]);
});

test("从具体未知委托填写人工证据，失败保留输入且恢复为独立动作", async () => {
  window.localStorage.clear();
  const view = { terminal: { accepted: true, message: "测试终端" }, pauses: [{ scope: "stock:000001", message: "结果未知" }], reconciliations: [], recoveries: [], fills: [], orders: [{ order_id: "unknown1", pool_id: "a", stock_code: "000001", trading_date: "2026-11-13", configuration_version: 1, status: "unknown", quantity: 900, price_yuan: "10.00", contract_no: null, filled_quantity: 0, filled_amount_yuan: "0.00", filled_fee_yuan: "0.00", cancel_status: "none", message: "可能已发送", reservation: { quantity: 900, principal_yuan: "9000.00", fee_yuan: "5.00" } }] };
  const requests: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/orders/reconcile") { requests.push(JSON.parse(init!.body as string)); return { ok: true, json: async () => ({ status: "failed", message: "核对未通过，归属证据不足" }) }; }
    return { ok: true, json: async () => view };
  }));
  render(<Orders />);
  fireEvent.click(await screen.findByRole("button", { name: "人工核对" }));
  fireEvent.change(screen.getByLabelText("核实合同号"), { target: { value: "000123" } });
  fireEvent.change(screen.getByLabelText("核对来源与说明"), { target: { value: "券商历史委托核实" } });
  fireEvent.click(screen.getByRole("button", { name: "提交具体委托核对" }));
  expect(await screen.findByText("核对未通过，归属证据不足")).toBeVisible();
  expect(screen.getByLabelText("核实合同号")).toHaveValue("000123");
  expect(requests[0]).toMatchObject({ order_id: "unknown1", pool_id: "a", contract_no: "000123", final_status: "cancelled" });
  expect(screen.queryByRole("button", { name: "明确恢复此范围" })).not.toBeInTheDocument();
});

test("核对超时刷新后冻结原证据并查询原请求，收到失败审计后才允许修改", async () => {
  window.localStorage.clear();
  const view = { terminal: { accepted: true, message: "测试终端" }, pauses: [], fills: [], orders: [{ order_id: "reload1", pool_id: "a", stock_code: "000001", trading_date: "2026-11-13", status: "unknown", quantity: 100, price_yuan: "10", contract_no: "c1", filled_quantity: 0, filled_amount_yuan: "0", filled_fee_yuan: "0", cancel_status: "none", message: "待核对", reservation: { quantity: 100, principal_yuan: "1000", fee_yuan: "5" } }] };
  const requests: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/orders/reconcile") { requests.push(JSON.parse(init!.body as string)); if (requests.length === 1) throw new Error("超时"); return { ok: true, json: async () => ({ status: "failed", message: "股池份额证据不足" }) }; }
    return { ok: true, json: async () => view };
  }));
  const first = render(<Orders />);
  fireEvent.click(await screen.findByRole("button", { name: "人工核对" }));
  fireEvent.change(screen.getByLabelText("核对来源与说明"), { target: { value: "券商历史记录" } });
  fireEvent.click(screen.getByRole("button", { name: "提交具体委托核对" }));
  await screen.findByText(/请求结果待核实/);
  first.unmount(); render(<Orders />);
  expect(await screen.findByLabelText("核实合同号")).toHaveValue("c1");
  expect(screen.getByLabelText("核对来源与说明")).toHaveValue("券商历史记录");
  expect(screen.getByLabelText("核实合同号")).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "查询原核对请求" }));
  expect(await screen.findByText("股池份额证据不足")).toBeVisible();
  expect(requests[1]).toEqual(requests[0]);
  expect(screen.getByLabelText("核实合同号")).toBeEnabled();
});

test("旧备份补核逐笔填写账户外部成交，超时后冻结原归属并跨刷新查询", async () => {
  window.localStorage.clear();
  const view = { terminal: { accepted: true, message: "测试终端" }, pauses: [], orders: [], fills: [], recoveries: [{ recovery_id: "r1", status: "pending", backup_created_at: "2026-11-13", differences: [{ table: "trade_fills", identity: ["fill1"], evidence: { stock_code: "000001" } }] }] };
  const requests: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/recovery/catch-up") { requests.push(JSON.parse(init!.body as string)); if (requests.length === 1) throw new Error("超时"); return { ok: true, json: async () => ({ status: "failed", message: "完整历史证据仍缺失" }) }; }
    return { ok: true, json: async () => view };
  }));
  const first = render(<Orders />);
  fireEvent.click(await screen.findByLabelText(/trade_fills/));
  fireEvent.change(screen.getByLabelText("历史交易与归属核对说明"), { target: { value: "逐笔核实券商成交" } });
  fireEvent.click(screen.getByRole("button", { name: "添加账户外部成交" }));
  for (const [name, value] of [["证券代码 1", "000001"], ["原委托日 1", "2026-11-13"], ["实际成交日 1", "2026-11-14"], ["合同号 1", "c2"], ["成交编号 1", "t2"], ["股数 1", "100"], ["金额（元）1", "1000"], ["费用（元）1", "5"]]) fireEvent.change(screen.getByLabelText(name), { target: { value } });
  fireEvent.click(screen.getByRole("button", { name: "提交逐笔交易及归属补核" }));
  await screen.findByRole("button", { name: "查询原恢复请求" });
  first.unmount(); render(<Orders />);
  fireEvent.click(await screen.findByRole("button", { name: "查询原恢复请求" }));
  expect(await screen.findByText("完整历史证据仍缺失")).toBeVisible();
  expect(requests[0]).toMatchObject({ recovery_id: "r1", confirmed_differences: [["fill1"]], external_fills: [{ ownership: "account_external", stock_code: "000001", side: "buy", quantity: 100, original_order_date: "2026-11-13", trading_date: "2026-11-14", contract_no: "c2", trade_id: "t2", amount_yuan: "1000", fee_yuan: "5" }] });
  expect(requests[1]).toEqual(requests[0]);
});

test("委托刷新失败仍可查看原记录并标注过期，未知委托没有重试与释放入口", async () => {
  window.localStorage.clear();
  let offline = false;
  vi.stubGlobal("fetch", vi.fn(async () => {
    if (offline) throw new Error("断连");
    return { ok: true, json: async () => ({ terminal: { accepted: false, message: "待验收" }, pauses: [{ scope: "stock:000001", message: "结果未知" }], fills: [], orders: [{ order_id: "stale1", operation_id: "op1", pool_id: "a", stock_code: "000001", trading_date: "2026-11-13", status: "unknown", quantity: 100, price_yuan: "10", contract_no: "c3", filled_quantity: 0, filled_amount_yuan: "0", filled_fee_yuan: "0", cancel_status: "none", message: "结果未知须核对", reservation: { quantity: 100, principal_yuan: "1000", fee_yuan: "5" } }] }) };
  }));
  render(<Orders />);
  await screen.findByText("c3"); offline = true;
  fireEvent.click(screen.getByRole("button", { name: "刷新记录" }));
  expect(await screen.findByText(/数据过期 · 最后成功查询/)).toBeVisible();
  expect(screen.getByText("c3")).toBeVisible();
  expect(screen.queryByRole("button", { name: "重新尝试" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "明确恢复此范围" })).not.toBeInTheDocument();
});

test("已接收撤单刷新页面后查询原任务进度，不再发送撤单", async () => {
  window.localStorage.clear();
  const task = { operation_id: "cancel-task", request_id: "r-cancel", action: "order_cancel", status: "running", message: "撤单待确认", configuration_version: 2 };
  const view = { terminal: { accepted: true, message: "测试终端" }, pauses: [], fills: [], orders: [{ order_id: "accepted1", operation_id: "op1", pool_id: "a", stock_code: "000001", trading_date: "2026-11-13", status: "accepted", quantity: 100, price_yuan: "10", contract_no: "c4", filled_quantity: 0, filled_amount_yuan: "0", filled_fee_yuan: "0", cancel_status: "none", message: "已受理", reservation: { quantity: 100, principal_yuan: "1000", fee_yuan: "5" } }] };
  let sends = 0; let queried = false;
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url === "/api/operations") { sends++; return { ok: true, json: async () => task }; }
    if (url === "/api/operations/cancel-task") { queried = true; return { ok: true, json: async () => ({ ...task, status: "completed", message: "原任务已完成" }) }; }
    return { ok: true, json: async () => view };
  }));
  const first = render(<Orders />);
  fireEvent.click(await screen.findByRole("button", { name: "撤销余量" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("合同号 c4 · 未成交余量 100 股");
  fireEvent.click(screen.getByRole("button", { name: "确认撤单" }));
  await screen.findByText("撤单待确认"); first.unmount(); render(<Orders />);
  expect(await screen.findByText("原任务已完成")).toBeVisible();
  expect(queried).toBe(true); expect(sends).toBe(1);
});

test("日常外部成交核对无需旧备份，超时重载后原范围和逐笔证据保持不变", async () => {
  window.localStorage.clear();
  const posts: Record<string, unknown>[] = [];
  let failed = false;
  vi.stubGlobal("fetch", vi.fn(async (_path: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posts.push(JSON.parse(String(init.body)));
      if (!failed) { failed = true; throw new Error("timeout"); }
      return { ok: true, json: async () => ({ status: "passed", message: "外部成交核对通过，暂停保留" }) };
    }
    return { ok: true, json: async () => ({ orders: [], fills: [], pauses: [{ scope: "stock:000001", message: "外部手工交易差异" }], recoveries: [], reconciliations: [], terminal: { accepted: true, message: "模拟终端" }, external_reconciliation: { available: true, history_start: "2026-11-13", message: "完整历史" } }) };
  }));
  const first = render(<Orders />);
  const form = await screen.findByRole("form", { name: "日常外部成交核对" });
  fireEvent.change(within(form).getByLabelText("核对证券代码"), { target: { value: "000001" } });
  fireEvent.change(within(form).getByLabelText("完整历史截止日"), { target: { value: "2026-11-16" } });
  fireEvent.click(within(form).getByRole("button", { name: "添加账户外部成交" }));
  for (const [label, value] of [["原委托日 1", "2026-11-13"], ["实际成交日 1", "2026-11-16"], ["合同号 1", "manual-contract"], ["成交编号 1", "trade-manual"], ["股数 1", "100"], ["金额（元）1", "1000"], ["费用（元）1", "5"], ["外部交易核对来源与说明", "终端逐笔确认"]]) fireEvent.change(within(form).getByLabelText(label), { target: { value } });
  fireEvent.click(within(form).getByLabelText("我已核对完整历史范围、买卖方向及全部外部成交归属"));
  fireEvent.click(within(form).getByRole("button", { name: "提交外部逐笔核对" }));
  expect(await screen.findByText(/请求结果待核实/)).toBeVisible();
  first.unmount(); render(<Orders />);
  const frozen = await screen.findByRole("form", { name: "日常外部成交核对" });
  expect(within(frozen).getByLabelText("合同号 1")).toBeDisabled();
  expect(within(frozen).getByLabelText("合同号 1")).toHaveValue("manual-contract");
  fireEvent.click(within(frozen).getByRole("button", { name: "查询原外部核对请求" }));
  expect(await screen.findByText("外部成交核对通过，暂停保留")).toBeVisible();
  expect(posts[1]).toEqual(posts[0]);
  expect(posts[0]).toMatchObject({ stock_code: "000001", history_start: "2026-11-13", history_end: "2026-11-16", external_fills: [{ stock_code: "000001", side: "buy", quantity: 100, ownership: "account_external" }] });
});
