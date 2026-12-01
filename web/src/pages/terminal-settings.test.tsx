import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import { TerminalSettings } from "./terminal-settings";

afterEach(() => vi.unstubAllGlobals());

it("升级新增默认字段已在启动生效，不妨碍直接重连", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: {} }, state: "unknown", reason: null,
    checked_at: null, restart_required: false,
    plugins: [{ plugin_id: "demo", name: "示例", version: "1.0.0", api_version: 2, available: true, reason: null, fields: [
      { key: "enabled", label: "启用", kind: "boolean", description: "开关", required: true, choices: [], default: false },
    ] }],
  };
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(view), { status: 200 })));
  render(<TerminalSettings />);
  await screen.findByLabelText("启用");
  expect(screen.getByRole("button", { name: "保存终端配置" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeEnabled();
});

it("按插件字段保存类型与默认值，保存后提示重启并禁止重连", async () => {
  const view = {
    configuration: { plugin_id: "missing", values: {} }, state: "limited", reason: "插件缺失",
    checked_at: null, restart_required: false,
    plugins: [{ plugin_id: "demo", name: "示例终端", version: "3.4.5", api_version: 2, available: true, reason: null, fields: [
      { key: "account", label: "账号", kind: "text", description: "完整账号", required: true, choices: [], default: null },
      { key: "count", label: "次数", kind: "integer", description: "整次数", required: true, choices: [], default: 2 },
      { key: "enabled", label: "启用", kind: "boolean", description: "开关", required: true, choices: [], default: false },
      { key: "mode", label: "模式", kind: "choice", description: "选择", required: true, choices: ["A", "B"], default: "A" },
    ] }],
  };
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: string, options?: RequestInit) => {
    if (options?.method === "PUT") {
      sent.push(JSON.parse(options.body as string));
      view.configuration = sent[0] as typeof view.configuration;
      view.restart_required = true;
    }
    return new Response(JSON.stringify(view), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  render(<TerminalSettings />);
  fireEvent.change(await screen.findByLabelText("终端插件"), { target: { value: "demo" } });
  expect(screen.getByText("版本 3.4.5 · 接口 2 兼容")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("账号"), { target: { value: "0007" } });
  fireEvent.change(screen.getByLabelText("次数"), { target: { value: "3" } });
  fireEvent.click(screen.getByLabelText("启用"));
  fireEvent.change(screen.getByLabelText("模式"), { target: { value: "B" } });
  fireEvent.click(screen.getByRole("button", { name: "保存终端配置" }));
  await waitFor(() => expect(sent).toEqual([{ plugin_id: "demo", values: { account: "0007", count: 3, enabled: true, mode: "B" } }]));
  expect(await screen.findByText("配置已保存，请重启工作台后连接。" )).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeDisabled();
  vi.unstubAllGlobals();
});

it("可选文本可以显式清空声明默认值", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: { note: "preset" } }, state: "unknown", reason: null,
    checked_at: null, restart_required: false,
    plugins: [{ plugin_id: "demo", name: "示例", version: "1.0.0", api_version: 2, available: true, reason: null, fields: [
      { key: "note", label: "备注", kind: "text", description: "可留空", required: false, choices: [], default: "preset" },
    ] }],
  };
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: string, options?: RequestInit) => {
    if (options?.method === "PUT") sent.push(JSON.parse(options.body as string));
    return new Response(JSON.stringify(view), { status: 200 });
  }));
  render(<TerminalSettings />);
  fireEvent.change(await screen.findByLabelText("备注"), { target: { value: "" } });
  expect(screen.getByLabelText("备注")).toHaveValue("");
  fireEvent.click(screen.getByRole("button", { name: "保存终端配置" }));
  await waitFor(() => expect(sent).toEqual([{ plugin_id: "demo", values: { note: "" } }]));
});

it("已有配置新增必填布尔字段后可直接保存未勾选值", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: { account: "old" } }, state: "limited", reason: null,
    checked_at: null, restart_required: false,
    plugins: [{ plugin_id: "demo", name: "示例", version: "1.0.0", api_version: 2, available: true, reason: null, fields: [
      { key: "account", label: "账号", kind: "text", description: "完整账号", required: true, choices: [], default: null },
      { key: "enabled", label: "启用", kind: "boolean", description: "开关", required: true, choices: [], default: null },
    ] }],
  };
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (_url: string, options?: RequestInit) => {
    if (options?.method === "PUT") sent.push(JSON.parse(options.body as string));
    return new Response(JSON.stringify(view), { status: 200 });
  }));
  render(<TerminalSettings />);
  fireEvent.change(await screen.findByLabelText("账号"), { target: { value: "new" } });
  expect(screen.getByLabelText("启用")).not.toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "保存终端配置" }));
  await waitFor(() => expect(sent).toEqual([{ plugin_id: "demo", values: { account: "new", enabled: false } }]));
});
