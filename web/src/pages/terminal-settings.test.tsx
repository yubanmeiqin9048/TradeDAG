import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import { toast } from "@/components/ui/toast";

import { TerminalSettings } from "./terminal-settings";
import { selectRadixOption } from "@/test/radix";

afterEach(() => {
  cleanup();
  toast.clear();
  vi.unstubAllGlobals();
});

it("升级新增默认字段已在启动生效，不妨碍直接重连", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: {} },
    state: "unknown",
    reason: null,
    checked_at: null,
    restart_required: false,
    plugins: [
      {
        plugin_id: "demo",
        name: "示例",
        version: "1.0.0",
        api_version: 2,
        available: true,
        reason: null,
        fields: [
          {
            key: "enabled",
            label: "启用",
            kind: "boolean",
            description: "开关",
            required: true,
            choices: [],
            default: false,
          },
        ],
      },
    ],
  };
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(view), { status: 200 })));
  render(<TerminalSettings />);
  await screen.findByLabelText("启用");
  expect(screen.getByRole("button", { name: "保存终端配置" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeEnabled();
});

it("按插件字段保存类型与默认值，保存后提示重启并禁止重连", async () => {
  const view = {
    configuration: { plugin_id: "missing", values: {} },
    state: "limited",
    reason: "插件缺失",
    checked_at: null,
    restart_required: false,
    plugins: [
      {
        plugin_id: "demo",
        name: "示例终端",
        version: "3.4.5",
        api_version: 2,
        available: true,
        reason: null,
        fields: [
          { key: "account", label: "账号", kind: "text", description: "完整账号", required: true, choices: [], default: null },
          { key: "count", label: "次数", kind: "integer", description: "整次数", required: true, choices: [], default: 2 },
          { key: "enabled", label: "启用", kind: "boolean", description: "开关", required: true, choices: [], default: false },
          { key: "mode", label: "模式", kind: "choice", description: "选择", required: true, choices: ["A", "B"], default: "A" },
        ],
      },
    ],
  };
  const sent: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, options?: RequestInit) => {
      if (options?.method === "PUT") {
        sent.push(JSON.parse(options.body as string));
        view.configuration = sent[0] as typeof view.configuration;
        view.restart_required = true;
      }
      return new Response(JSON.stringify(view), { status: 200, headers: { "Content-Type": "application/json" } });
    }),
  );
  render(<TerminalSettings />);
  selectRadixOption(await screen.findByRole("combobox", { name: "终端插件" }), /示例终端/);
  expect(screen.getByText("版本 3.4.5 · 接口 2 兼容")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("账号"), { target: { value: "0007" } });
  fireEvent.change(screen.getByLabelText("次数"), { target: { value: "3" } });
  fireEvent.click(screen.getByRole("switch", { name: "启用" }));
  selectRadixOption(screen.getByRole("combobox", { name: "模式" }), "B");
  fireEvent.click(screen.getByRole("button", { name: "保存终端配置" }));
  await waitFor(() =>
    expect(sent).toEqual([{ plugin_id: "demo", values: { account: "0007", count: 3, enabled: true, mode: "B" } }]),
  );
  expect(await screen.findByText("配置已保存，请重启工作台后连接。")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeDisabled();
});

it("可选文本可以显式清空声明默认值", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: { note: "preset" } },
    state: "unknown",
    reason: null,
    checked_at: null,
    restart_required: false,
    plugins: [
      {
        plugin_id: "demo",
        name: "示例",
        version: "1.0.0",
        api_version: 2,
        available: true,
        reason: null,
        fields: [
          { key: "note", label: "备注", kind: "text", description: "可留空", required: false, choices: [], default: "preset" },
        ],
      },
    ],
  };
  const sent: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, options?: RequestInit) => {
      if (options?.method === "PUT") sent.push(JSON.parse(options.body as string));
      return new Response(JSON.stringify(view), { status: 200 });
    }),
  );
  render(<TerminalSettings />);
  fireEvent.change(await screen.findByLabelText("备注"), { target: { value: "" } });
  expect(screen.getByLabelText("备注")).toHaveValue("");
  fireEvent.click(screen.getByRole("button", { name: "保存终端配置" }));
  await waitFor(() => expect(sent).toEqual([{ plugin_id: "demo", values: { note: "" } }]));
});

it("已有配置新增必填布尔字段后可直接保存未勾选值", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: { account: "old" } },
    state: "limited",
    reason: null,
    checked_at: null,
    restart_required: false,
    plugins: [
      {
        plugin_id: "demo",
        name: "示例",
        version: "1.0.0",
        api_version: 2,
        available: true,
        reason: null,
        fields: [
          { key: "account", label: "账号", kind: "text", description: "完整账号", required: true, choices: [], default: null },
          { key: "enabled", label: "启用", kind: "boolean", description: "开关", required: true, choices: [], default: null },
        ],
      },
    ],
  };
  const sent: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, options?: RequestInit) => {
      if (options?.method === "PUT") sent.push(JSON.parse(options.body as string));
      return new Response(JSON.stringify(view), { status: 200 });
    }),
  );
  render(<TerminalSettings />);
  fireEvent.change(await screen.findByLabelText("账号"), { target: { value: "new" } });
  expect(screen.getByLabelText("启用")).not.toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "保存终端配置" }));
  await waitFor(() => expect(sent).toEqual([{ plugin_id: "demo", values: { account: "new", enabled: false } }]));
});

it("未保存修改时行内提示不可连接原因，还原后可直接连接并通知状态更新", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: { account: "1001" } },
    state: "unknown",
    reason: "尚未连接",
    checked_at: null as string | null,
    restart_required: false,
    plugins: [
      {
        plugin_id: "demo",
        name: "示例终端",
        version: "2.0.0",
        api_version: 2,
        available: true,
        reason: null,
        fields: [
          { key: "account", label: "账号", kind: "text", description: "资金账号", required: true, choices: [], default: null },
        ],
      },
    ],
  };
  let connects = 0;
  const onStateChange = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, options?: RequestInit) => {
      if (url.endsWith("/terminal/connect") && options?.method === "POST") {
        connects += 1;
        view.state = "available";
        view.reason = "已连接";
        view.checked_at = "2026-12-05T02:20:00Z";
      }
      return new Response(JSON.stringify(view), { status: 200 });
    }),
  );

  render(<TerminalSettings onStateChange={onStateChange} />);
  const account = await screen.findByLabelText("账号");
  fireEvent.change(account, { target: { value: "1002" } });

  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeDisabled();
  expect(screen.getByText("有未保存修改，请先保存或还原后再连接终端")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "还原" }));
  expect(account).toHaveValue("1001");
  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeEnabled();

  fireEvent.click(screen.getByRole("button", { name: "连接／重新连接" }));
  await waitFor(() => expect(connects).toBe(1));
  expect(onStateChange).toHaveBeenCalledTimes(1);
  expect(await screen.findByText("核验于 10:20:00")).toBeInTheDocument();
  expect(screen.getByText("：已连接")).toBeInTheDocument();
});

it("保存终端配置遇到 commit_unknown 时锁定表单并沿用原 Idempotency-Key 重试", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: { account: "1001" } },
    state: "unknown",
    reason: null,
    checked_at: null,
    restart_required: false,
    plugins: [
      {
        plugin_id: "demo",
        name: "示例终端",
        version: "2.0.0",
        api_version: 2,
        available: true,
        reason: null,
        fields: [
          { key: "account", label: "账号", kind: "text", description: "资金账号", required: true, choices: [], default: null },
        ],
      },
    ],
  };
  let attempts = 0;
  const keys: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, options?: RequestInit) => {
      if (options?.method === "PUT") {
        attempts += 1;
        keys.push(new Headers(options.headers).get("Idempotency-Key") ?? "");
        if (attempts === 1) {
          return new Response(JSON.stringify({ code: "commit_unknown", message: "超时" }), { status: 503 });
        }
        view.configuration = JSON.parse(String(options.body));
        view.restart_required = true;
      }
      return new Response(JSON.stringify(view), { status: 200 });
    }),
  );

  render(<TerminalSettings />);
  const account = await screen.findByLabelText("账号");
  fireEvent.change(account, { target: { value: "2002" } });
  fireEvent.click(screen.getByRole("button", { name: "保存终端配置" }));

  expect(await screen.findByText("保存结果未知，请重试同一配置。")).toBeInTheDocument();
  expect(account).toBeDisabled();
  expect(screen.getByLabelText("终端插件")).toBeDisabled();
  expect(screen.getByRole("button", { name: "连接／重新连接" })).toBeDisabled();

  fireEvent.click(screen.getByRole("button", { name: "保存终端配置" }));
  await waitFor(() => expect(attempts).toBe(2));
  expect(keys[0]).not.toBe("");
  expect(keys[1]).toBe(keys[0]);
  expect(await screen.findByText("配置已保存，请重启工作台后连接。")).toBeInTheDocument();
});
