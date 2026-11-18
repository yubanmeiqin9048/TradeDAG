import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import Automation from "./Automation";

test("确认一个组合只发送该组合的授权请求，卖出仍按股池显示", async () => {
  window.localStorage.clear();
  const posts: Record<string, unknown>[] = [];
  const scopes = [
    { side: "buy", pool_id: "pool", combination_id: "a", pool_name: "甲股池", source: "策略甲", selection_plan: "方案甲", polling_enabled: true, enabled: false },
    { side: "buy", pool_id: "pool", combination_id: "b", pool_name: "甲股池", source: "策略乙", selection_plan: "方案乙", polling_enabled: true, enabled: false },
    { side: "sell", pool_id: "pool", combination_id: null, pool_name: "甲股池", source: null, enabled: false },
  ];
  vi.stubGlobal("fetch", vi.fn(async (path: string, init?: RequestInit) => ({ ok: true, json: async () => {
    if (init?.method === "POST") { posts.push(JSON.parse(String(init.body))); return { status: "passed", message: "已授权甲组合" }; }
    if (path.includes("preview")) {
      expect(path).toBe("/api/automation/preview/buy?pool_id=pool&combination_id=a");
      return { side: "buy", pool_id: "pool", combination_id: "a", preview_token: "alpha", blockers: [], pauses: [], pools: [{ pool_id: "pool", version: 2, configuration: { name: "甲股池", source: "策略甲", selection_plan: "方案甲" }, positions: [] }] };
    }
    return { buy: false, sell: false, scopes };
  }})));
  render(<Automation />);
  fireEvent.click(await screen.findByRole("button", { name: "开启自动买入：甲股池 · 策略甲 · 方案甲" }));
  const preview = await screen.findByRole("region", { name: "自动买入启用预览" });
  expect(preview).toHaveTextContent("预算、槽位和持仓按股池共享");
  expect(preview).not.toHaveTextContent("策略乙");
  expect(screen.getAllByRole("button", { name: "开启自动卖出：甲股池" })).toHaveLength(1);
  expect(posts).toHaveLength(0);
  fireEvent.click(within(preview).getByLabelText("我已核对上述股池和配置范围"));
  fireEvent.click(within(preview).getByRole("button", { name: "确认开启自动买入" }));
  expect(await screen.findByText("已授权甲组合")).toBeVisible();
  expect(posts).toHaveLength(1);
  expect(posts[0]).toMatchObject({ side: "buy", enabled: true, pool_id: "pool", combination_id: "a", preview_token: "alpha" });
});

test("开启自动买入先预览实际范围并确认，关闭不撤单且独立于卖出", async () => {
  window.localStorage.clear();
  const sent: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: string, init?: RequestInit) => ({ ok: true, json: async () => {
    if (init?.method === "POST") { sent.push(JSON.parse(String(init.body))); return { status: "passed", message: "自动开关已开启" }; }
    if (path.includes("preview")) return { side: "buy", enabled: false, preview_token: "current", blockers: [], pauses: [], pools: [{ pool_id: "alpha", version: 3, configuration: { name: "甲股池", buying: { budget_yuan: "10000", allocation: "slots", slots: 2 }, factors: [], polling_start: "09:30", polling_end: "11:30", polling_interval_seconds: 5 }, positions: [] }] };
    return { buy: false, sell: false, sell_interval_seconds: 5, order_tracking: true };
  }})));
  render(<Automation />);
  fireEvent.click(await screen.findByRole("button", { name: "开启自动买入" }));
  const preview = await screen.findByRole("region", { name: "自动买入启用预览" });
  expect(preview).toHaveTextContent("甲股池"); expect(preview).toHaveTextContent("10000");
  expect(preview).toHaveTextContent("关闭不自动撤单");
  fireEvent.click(within(preview).getByLabelText("我已核对上述股池和配置范围"));
  fireEvent.click(within(preview).getByRole("button", { name: "确认开启自动买入" }));
  expect(await screen.findByText("自动开关已开启")).toBeVisible();
  expect(sent[0]).toMatchObject({ side: "buy", enabled: true, preview_token: "current", confirmed_pool_ids: ["alpha"] });
});

test("来源终端未验收时显示阻止原因，不能确认启用", async () => {
  window.localStorage.clear();
  vi.stubGlobal("fetch", vi.fn(async (path: string) => ({ ok: true, json: async () => path.includes("preview") ? { side: "sell", enabled: false, preview_token: "pending", pools: [], pauses: [], blockers: ["终端查询关联尚未通过 Windows 实机验收"] } : { buy: false, sell: false, sell_interval_seconds: 5, order_tracking: true } })));
  render(<Automation />);
  await waitFor(() => expect(screen.getByRole("button", { name: "开启自动买入" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "开启自动卖出" }));
  expect(await screen.findByText("终端查询关联尚未通过 Windows 实机验收")).toBeVisible();
  fireEvent.click(screen.getByLabelText("我已核对上述股池和配置范围"));
  expect(screen.getByRole("button", { name: "确认开启自动卖出" })).toBeDisabled();
});

test("自动设置超时后reload保留原作用范围并查询原请求", async () => {
  window.localStorage.clear();
  const posts: Record<string, unknown>[] = [];
  let failed = false;
  vi.stubGlobal("fetch", vi.fn(async (path: string, init?: RequestInit) => {
    if (init?.method === "POST") { posts.push(JSON.parse(String(init.body))); if (!failed) { failed = true; throw new Error("timeout"); } return { ok: true, json: async () => ({ status: "passed", message: "原自动设置已核实" }) }; }
    return { ok: true, json: async () => path.includes("preview") ? { side: "buy", enabled: false, preview_token: "saved", blockers: [], pauses: [], pools: [{ pool_id: "a", version: 1, configuration: { name: "股池甲", buying: { budget_yuan: "10000" }, factors: [] }, positions: [] }] } : { buy: false, sell: false, sell_interval_seconds: 5, order_tracking: true } };
  }));
  const first = render(<Automation />);
  await waitFor(() => expect(screen.getByRole("button", { name: "开启自动买入" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "开启自动买入" }));
  fireEvent.click(await screen.findByLabelText("我已核对上述股池和配置范围"));
  fireEvent.click(screen.getByRole("button", { name: "确认开启自动买入" }));
  expect(await screen.findByText(/请求结果待核实/)).toBeVisible();
  first.unmount(); render(<Automation />);
  fireEvent.click(await screen.findByRole("button", { name: "查询原自动设置请求" }));
  expect(await screen.findByText("原自动设置已核实")).toBeVisible();
  expect(posts[1]).toEqual(posts[0]);
});

test("自动状态读取失败显示未知并重试自身资源，缓存失败标记过期", async () => {
  let offline = true;
  vi.stubGlobal("fetch", vi.fn(async () => {
    if (offline) return { ok: false, status: 503, json: async () => ({ detail: "自动运行读取失败，请重试" }) };
    return { ok: true, json: async () => ({ buy: true, sell: false, sell_interval_seconds: 8, order_tracking: false }) };
  }));
  render(<Automation />);
  expect(screen.getByLabelText("正在读取自动运行")).toHaveAttribute("aria-busy", "true");
  expect(await screen.findByRole("alert")).toHaveTextContent("自动运行读取失败，请重试");
  expect(screen.getAllByText("状态未知")).toHaveLength(2);
  expect(screen.queryByText("已关闭")).not.toBeInTheDocument();
  offline = false;
  fireEvent.click(screen.getByRole("button", { name: "重试自动运行" }));
  expect(await screen.findByText("已开启")).toBeVisible();
  offline = true;
  window.dispatchEvent(new Event("trading-updated"));
  expect(await screen.findByText(/数据过期 · 最后成功查询/)).toBeVisible();
  expect(screen.getByText("已开启")).toBeVisible();
  expect(screen.getByRole("button", { name: "关闭自动买入" })).toBeDisabled();
});
