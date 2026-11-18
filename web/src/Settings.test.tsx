import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import App from "./App";

test("设置保存已生效的运行参数，恢复必须选择并确认已校验备份", async () => {
  window.history.replaceState({}, "", "/settings");
  const backup = { backup_id: "backup-1234", created_at: "2026-11-18T02:00:00Z", database_version: 12 };
  let backups: typeof backup[] = [];
  const fetch = vi.fn(async (url: string, options?: RequestInit) => ({ ok: true, json: async () => {
    if (url === "/api/settings/backups/restore") return { message: "恢复完成，自动买卖均关闭。" };
    if (url === "/api/settings/backups" && options?.method === "POST") { backups = [backup]; return backup; }
    if (url === "/api/settings/backups") return backups;
    if (url === "/api/automation/settings") return { sell_interval_seconds: 22, order_tracking: false };
    if (url === "/api/automation") return { sell_interval_seconds: 13, order_tracking: true };
    if (url === "/api/overview") return { automation: { buy: false, sell: false }, configuration_version: 1, recent_tasks: [] };
    return { configuration: { valid: true, message: "校验通过" }, deployment: { host: "127.0.0.1", port: 8890, data_dir: "C:/isolated/data", workers: 1, schema_revision: "12", source_credentials_configured: true }, terminal: { state: "unavailable" }, capabilities: {} };
  } }));
  vi.stubGlobal("fetch", fetch);
  render(<App />);
  expect(await screen.findByRole("heading", { name: "设置", level: 1 })).toBeVisible();
  expect(await screen.findByText("127.0.0.1:8890")).toBeVisible();
  const interval = await screen.findByRole("spinbutton", { name: "卖出检查间隔（秒）" });
  await waitFor(() => expect(interval).toHaveValue(13));
  fireEvent.change(interval, { target: { value: "22" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "独立跟踪已有委托" }));
  fireEvent.click(screen.getByRole("button", { name: "保存运行设置" }));
  await waitFor(() => expect(fetch.mock.calls.some(([url, options]) => url === "/api/automation/settings" && options?.body === JSON.stringify({ sell_interval_seconds: 22, order_tracking: false }))).toBe(true));
  fireEvent.click(await screen.findByRole("button", { name: "创建备份" }));
  const choice = await screen.findByRole("radio", { name: /backup-1234/ });
  expect(choice).not.toBeChecked();
  fireEvent.click(choice);
  const restore = screen.getByRole("button", { name: "确认恢复备份" });
  expect(restore).toBeDisabled();
  expect(fetch.mock.calls.some(([url]) => url.endsWith("/restore"))).toBe(false);
  fireEvent.click(screen.getByRole("checkbox", { name: "我确认恢复所选备份" }));
  fireEvent.click(restore);
  expect(await screen.findByText("恢复完成，自动买卖均关闭。")).toBeVisible();
  expect(fetch.mock.calls.some(([url, options]) => url.endsWith("/restore") && options?.body === JSON.stringify({ backup_id: "backup-1234", confirmed: true }))).toBe(true);
  window.history.replaceState({}, "", "/");
});
