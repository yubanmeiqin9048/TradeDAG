import { act, cleanup, configure, fireEvent, getConfig, screen, waitFor, within } from "@testing-library/react";
import { renderWithRouter as render, startAt } from "@/test/router";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";

import {
  api,
  type CapabilitySummaryView,
  type PluginConfigView,
  type PluginsOverview,
  type PluginView,
} from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { FALLBACK_POLL_MS } from "@/shared/lib/query";
import { LiveProvider } from "@/shared/hooks/use-live";
import { fakeEventSource, FakeEventSource } from "@/test/event-source";
import { selectOption } from "@/test/ui";

import { PluginsPage } from "./plugins-page";

const { asyncUtilTimeout } = getConfig();
beforeAll(() => configure({ asyncUtilTimeout: 5000 }));
afterAll(() => configure({ asyncUtilTimeout }));

startAt("/plugins");
afterEach(() => {
  cleanup();
  toast.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("备份页不读取或刷新插件目录，切回插件页时补读", async () => {
  vi.spyOn(api, "status").mockResolvedValue([]);
  vi.spyOn(api, "backups").mockResolvedValue({ items: [], total: 0, refreshed_at: "2026-12-09T02:00:00Z" });
  const plugins = vi.spyOn(api, "listPlugins").mockResolvedValue({
    plugins: [], capabilities: [], directory_error: null, developer_mode: false, pending_upgrades: [], upgrade_notices: [],
  });
  const page = (tab: "plugins" | "backups") => <LiveProvider source={fakeEventSource}><PluginsPage tab={tab} /></LiveProvider>;
  const view = render(page("backups"));
  expect(await screen.findByText("尚无备份")).toBeInTheDocument();
  const source = FakeEventSource.instances.at(-1)!;
  await act(async () => source.emit("open"));
  await act(async () => source.emit("change", '["status"]'));
  expect(plugins).not.toHaveBeenCalled();

  view.rerender(page("plugins"));
  expect(await screen.findByText("尚未发现任何插件")).toBeInTheDocument();
  expect(plugins).toHaveBeenCalledTimes(1);
  view.rerender(page("backups"));
  await act(async () => source.emit("change", '["status"]'));
  expect(plugins).toHaveBeenCalledTimes(1);
  view.rerender(page("plugins"));
  await waitFor(() => expect(plugins).toHaveBeenCalledTimes(2));
});

function makeComboPlugin(overrides?: Partial<PluginView>): PluginView {
  return {
    plugin_id: "combo",
    name: "全能接入插件",
    version: "2.1.0",
    framework_version: 2,
    state: "available",
    reason: null,
    dependencies: ["httpx2"],
    configurable: true,
    source_kind: "local",
    editable: false,
    can_rollback: false,
    can_reload: false,
    reload_epoch: 0,
    is_managed: true,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "available", selected: true, reason: null },
      { capability_id: "market", declared_version: 4, state: "available", selected: true, reason: null },
    ],
    ...overrides,
  };
}

function makeUnselectedPlugin(): PluginView {
  return {
    plugin_id: "alt_source",
    name: "备用选股插件",
    version: "1.0.3",
    framework_version: 2,
    state: "unselected",
    reason: null,
    dependencies: [],
    configurable: true,
    source_kind: "local",
    editable: false,
    can_rollback: false,
    can_reload: false,
    reload_epoch: 0,
    is_managed: true,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "unselected", selected: false, reason: null },
    ],
  };
}

function makeBrokenPlugin(): PluginView {
  return {
    plugin_id: "broken_tdx",
    name: "故障行情插件",
    version: null,
    framework_version: null,
    state: "load_failed",
    reason: "插件导入失败，请检查第三方依赖",
    dependencies: ["pytdx>=1.7", "numpy>=2.0"],
    configurable: false,
    source_kind: "package",
    editable: false,
    can_rollback: false,
    can_reload: false,
    reload_epoch: 0,
    is_managed: false,
    capabilities: [],
  };
}

function makeTerminalPlugin(): PluginView {
  return {
    plugin_id: "xiadan",
    name: "同花顺终端",
    version: "2.0.0",
    framework_version: 2,
    state: "available",
    reason: null,
    dependencies: ["pywinauto"],
    configurable: true,
    source_kind: "local",
    editable: false,
    can_rollback: false,
    can_reload: false,
    reload_epoch: 0,
    is_managed: true,
    capabilities: [
      { capability_id: "terminal", declared_version: 2, state: "available", selected: true, reason: null },
    ],
  };
}

function makeComboConfig(overrides?: Partial<PluginConfigView>): PluginConfigView {
  return {
    plugin_id: "combo",
    name: "全能接入插件",
    fields: [
      { key: "endpoint", label: "服务地址", kind: "text", description: "HTTPS 根地址", required: true, choices: [], default: "https://example.invalid" },
      { key: "exe_path", label: "客户端路径", kind: "path", description: "本地可执行文件", required: false, choices: [], default: null },
      { key: "retries", label: "重试次数", kind: "integer", description: "整数次", required: true, choices: [], default: 2 },
      { key: "use_gzip", label: "启用压缩", kind: "boolean", description: "请求压缩开关", required: true, choices: [], default: false },
      { key: "channel", label: "线路", kind: "choice", description: "接入线路", required: true, choices: ["主线", "备线"], default: "主线" },
      { key: "api_token", label: "访问令牌", kind: "secret", description: "接口鉴权令牌", required: true, choices: [], default: null },
    ],
    values: {
      endpoint: "https://source.example.invalid",
      exe_path: "C:\\tools\\combo.exe",
      retries: 3,
      use_gzip: false,
      channel: "主线",
    },
    secrets: { api_token: true },
    ...overrides,
  };
}

function renderPluginsPage() {
  return render(
    <TooltipProvider>
      <PluginsPage />
    </TooltipProvider>,
  );
}

it("渲染全部 6 种配置字段，留空敏感项提交时省略以保留原值，显式清空发出 DELETE 并立即进入待配置", async () => {
  let plugin = makeComboPlugin();
  let config = makeComboConfig();
  const savedBodies: unknown[] = [];
  const clearedSecrets: string[] = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/combo/config") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        savedBodies.push(body);
        config = {
          ...config,
          values: { ...config.values, ...body.values },
        };
        delete config.values.api_token;
        plugin = makeComboPlugin({ state: "available" });
        return new Response(JSON.stringify(config));
      }
      if (path.endsWith("/plugins/combo/secrets/api_token") && options?.method === "DELETE") {
        clearedSecrets.push("api_token");
        config = { ...config, secrets: { api_token: false } };
        plugin = makeComboPlugin({ state: "pending_config", reason: "缺少必需凭据，已进入待配置；请补全并保存后自动恢复" });
        return new Response(JSON.stringify(config));
      }
      if (path.endsWith("/plugins/combo/config")) {
        return new Response(JSON.stringify(config));
      }
      if (path.endsWith("/plugins")) {
        const overview: PluginsOverview = {
          plugins: [plugin],
          capabilities: [
            {
              capability_id: "sources",
              name: "选股来源",
              api_version: 1,
              selection: "multiple",
              active_selection: ["combo"],
              configured_selection: ["combo"],
              plugin_state: plugin.state === "available" ? "available" : "unavailable",
              service_state: plugin.state === "available" ? "available" : "limited",
              checked_at: "2026-12-05T02:00:00Z",
              reason: plugin.reason,
            },
          ],
          directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
        };
        return new Response(JSON.stringify(overview));
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const endpointInput = await screen.findByLabelText("服务地址");
  const pathInput = screen.getByLabelText("客户端路径");
  const retriesInput = screen.getByLabelText("重试次数");
  const gzipSwitch = screen.getByRole("switch", { name: "启用压缩" });
  const channelSelect = screen.getByRole("combobox", { name: "线路" });
  const tokenInput = screen.getByLabelText("访问令牌") as HTMLInputElement;

  expect(tokenInput.type).toBe("password");
  fireEvent.click(screen.getByRole("button", { name: "显示访问令牌", pressed: false }));
  expect(tokenInput.type).toBe("text");
  expect(tokenInput).toHaveValue("");
  fireEvent.click(screen.getByRole("button", { name: "隐藏访问令牌", pressed: true }));
  expect(tokenInput.type).toBe("password");
  expect(screen.getByText("已设置")).toBeInTheDocument();

  fireEvent.change(endpointInput, { target: { value: "https://next.example.invalid" } });
  fireEvent.change(pathInput, { target: { value: "D:\\app\\combo.exe" } });
  fireEvent.change(retriesInput, { target: { value: "5" } });
  fireEvent.click(gzipSwitch);
  await selectOption(channelSelect, "备线");

  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  await waitFor(() =>
    expect(savedBodies).toEqual([
      {
        values: {
          endpoint: "https://next.example.invalid",
          exe_path: "D:\\app\\combo.exe",
          retries: 5,
          use_gzip: true,
          channel: "备线",
        },
      },
    ]),
  );
  expect("api_token" in (savedBodies[0] as { values: Record<string, unknown> }).values).toBe(false);
  expect(screen.queryByText(/需要重启工作台后才会生效/)).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "清空凭据" }));
  expect(await screen.findByText("清空「访问令牌」凭据？")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "确认清空" }));

  await waitFor(() => expect(clearedSecrets).toEqual(["api_token"]));
  expect(await screen.findByText("未设置")).toBeInTheDocument();
  expect(await screen.findByText(/缺少必需凭据，已进入待配置；补全并保存后自动恢复/)).toBeInTheDocument();
});

it("支持单选替换与显式清空为 null，以及多选增删与显式清空为空列表并立即生效", async () => {
  let terminalCap: CapabilitySummaryView = {
    capability_id: "terminal",
    name: "终端接入",
    api_version: 2,
    selection: "single",
    active_selection: ["xiadan"],
    configured_selection: ["xiadan"],
    plugin_state: "available",
    service_state: "unknown",
    checked_at: null,
    reason: "请确认终端已就绪，再点击连接",
  };
  let sourcesCap: CapabilitySummaryView = {
    capability_id: "sources",
    name: "选股来源",
    api_version: 1,
    selection: "multiple",
    active_selection: ["combo"],
    configured_selection: ["combo", "missing_source"],
    plugin_state: "available",
    service_state: "failed",
    checked_at: "2026-12-05T02:10:00Z",
    reason: "插件已启动，但最近外部读取失败",
  };
  const sentCapabilities: Array<{ cap: string; body: unknown }> = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/capabilities/terminal") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        sentCapabilities.push({ cap: "terminal", body });
        const next = body.plugin_id ? [body.plugin_id] : [];
        terminalCap = {
          ...terminalCap,
          active_selection: next,
          configured_selection: next,
          plugin_state: next.length ? "available" : "unselected",
        };
        return new Response(JSON.stringify(terminalCap));
      }
      if (path.endsWith("/plugins/capabilities/sources") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        sentCapabilities.push({ cap: "sources", body });
        sourcesCap = {
          ...sourcesCap,
          active_selection: body.plugin_ids,
          configured_selection: body.plugin_ids,
          plugin_state: body.plugin_ids.length ? "available" : "unselected",
        };
        return new Response(JSON.stringify(sourcesCap));
      }
      if (path.endsWith("/plugins/xiadan/config")) {
        return new Response(
          JSON.stringify({
            plugin_id: "xiadan",
            name: "同花顺终端",
            fields: [],
            values: {},
            secrets: {},
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: [makeTerminalPlugin(), makeComboPlugin(), makeUnselectedPlugin()],
            capabilities: [terminalCap, sourcesCap],
            directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const terminalSection = within(await screen.findByRole("region", { name: "终端接入能力选用" }));
  const terminalSelect = terminalSection.getByRole("combobox", { name: "终端接入选用插件" });
  await selectOption(terminalSelect, "未选择（无）");
  await selectOption(terminalSelect, /同花顺终端/);
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();

  await selectOption(terminalSelect, "未选择（无）");
  fireEvent.click(terminalSection.getByRole("button", { name: "保存选用" }));
  await waitFor(() =>
    expect(sentCapabilities).toContainEqual({ cap: "terminal", body: { plugin_id: null } }),
  );

  const sourcesSection = within(screen.getByRole("region", { name: "选股来源能力选用" }));
  expect(sourcesSection.getByText("插件已启动")).toBeInTheDocument();
  expect(sourcesSection.getByText("外部：失败")).toBeInTheDocument();

  const sourcesGroup = within(sourcesSection.getByRole("group", { name: "选股来源选用插件" }));
  expect(sourcesGroup.getByRole("checkbox", { name: /全能接入插件/ })).toBeChecked();
  const missing = sourcesGroup.getByRole("checkbox", { name: "missing_source" });
  expect(missing).toBeChecked();
  fireEvent.click(missing);
  expect(sourcesGroup.queryByRole("checkbox", { name: "missing_source" })).not.toBeInTheDocument();
  const alternate = sourcesGroup.getByRole("checkbox", { name: /备用选股插件/ });
  fireEvent.click(alternate);
  expect(alternate).toBeChecked();
  fireEvent.click(sourcesSection.getByRole("button", { name: "保存选用" }));
  await waitFor(() =>
    expect(sentCapabilities).toContainEqual({
      cap: "sources",
      body: { plugin_ids: ["combo", "alt_source"] },
    }),
  );

  await within(screen.getByRole("region", { name: "选股来源能力选用" })).findByText(
    /全能接入插件.*备用选股插件/,
  );
  const updatedSources = within(screen.getByRole("region", { name: "选股来源能力选用" }));
  fireEvent.click(updatedSources.getByRole("button", { name: "清空已选" }));
  fireEvent.click(updatedSources.getByRole("button", { name: "保存选用" }));
  await waitFor(() =>
    expect(sentCapabilities).toContainEqual({
      cap: "sources",
      body: { plugin_ids: [] },
    }),
  );
  expect(screen.queryByText(/需要重启工作台后才会生效/)).not.toBeInTheDocument();
});

it("未选用插件可预编辑并在保存失败时保留可修正输入，加载失败插件展示依赖列表", async () => {
  vi.useFakeTimers();
  let configGetCount = 0;
  let loseWriteResponse = false;
  const overview: PluginsOverview = {
    plugins: [makeUnselectedPlugin(), makeBrokenPlugin()],
    capabilities: [],
    directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
  };
  let unselectedConfig: PluginConfigView = {
    plugin_id: "alt_source",
    name: "备用选股插件",
    fields: [
      { key: "endpoint", label: "接口地址", kind: "text", description: "HTTPS 地址", required: true, choices: [], default: "" },
    ],
    values: { endpoint: "" },
    secrets: {},
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/alt_source/config") && options?.method === "PUT") {
        if (loseWriteResponse) {
          const body = JSON.parse(String(options.body)) as { values: PluginConfigView["values"] };
          unselectedConfig = { ...unselectedConfig, values: body.values };
          throw new Error("写入后连接断开");
        }
        return new Response(
          JSON.stringify({ code: "invalid", message: "插件配置无效，请按插件字段说明填写" }),
          { status: 422 },
        );
      }
      if (path.endsWith("/plugins/alt_source/config")) {
        configGetCount += 1;
        return new Response(JSON.stringify(unselectedConfig));
      }
      if (path.endsWith("/plugins")) {
        return new Response(JSON.stringify(overview));
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();
  await act(async () => {});

  const endpoint = screen.getByLabelText("接口地址");
  fireEvent.change(endpoint, { target: { value: "not-a-url" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "保存配置" })));
  expect(screen.getByText("插件配置无效，请按插件字段说明填写")).toBeInTheDocument();
  expect(endpoint).toHaveValue("not-a-url");
  expect(configGetCount).toBe(1);

  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS));
  expect(endpoint).toHaveValue("not-a-url");
  expect(configGetCount).toBe(2);

  unselectedConfig = { ...unselectedConfig, values: { endpoint: "https://other-tab.example.invalid" } };
  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS));
  expect(configGetCount).toBe(3);
  expect(endpoint).toHaveValue("not-a-url");

  loseWriteResponse = true;
  fireEvent.change(endpoint, { target: { value: "https://saved.example.invalid" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "保存配置" })));
  expect(configGetCount).toBe(4);
  expect(endpoint).toHaveValue("https://saved.example.invalid");
  expect(screen.getByRole("button", { name: "保存配置" })).toBeDisabled();

  await act(async () => fireEvent.click(screen.getByRole("button", { name: /故障行情插件/ })));
  expect(screen.getByText("当前插件不可编辑配置")).toBeInTheDocument();
  expect(screen.getByText("pytdx>=1.7")).toBeInTheDocument();
  expect(screen.getByText("numpy>=2.0")).toBeInTheDocument();
});

it("配置写入结果未知时禁止重发，核对失败可重读，读到不同值会保留草稿", async () => {
  const overview: PluginsOverview = {
    plugins: [makeComboPlugin()],
    capabilities: [],
    directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
  };
  const config = makeComboConfig();
  const pendingReads: Array<(response: Response) => void> = [];
  let needsVerification = false;
  let writes = 0;

  vi.stubGlobal("fetch", vi.fn(async (input: string, options?: RequestInit) => {
    const path = new URL(input, "http://localhost").pathname;
    if (path.endsWith("/plugins/combo/config")) {
      if (options?.method === "PUT") {
        writes += 1;
        needsVerification = true;
        throw new Error("连接断开");
      }
      if (needsVerification) return new Promise<Response>((resolve) => pendingReads.push(resolve));
      return new Response(JSON.stringify(config));
    }
    return new Response(JSON.stringify(path.endsWith("/plugins") ? overview : []));
  }));

  renderPluginsPage();
  const endpoint = await screen.findByLabelText("服务地址");
  const save = screen.getByRole("button", { name: "保存配置" });
  const clear = screen.getByRole("button", { name: "清空凭据" });
  fireEvent.change(endpoint, { target: { value: "https://draft.invalid" } });
  await act(async () => fireEvent.click(save));
  expect(pendingReads).toHaveLength(1);
  expect(save).toBeDisabled();
  expect(clear).toBeDisabled();
  fireEvent.submit(endpoint.closest("form")!);
  expect(writes).toBe(1);

  await act(async () => pendingReads[0](new Response(null, { status: 503 })));
  expect(save).toBeDisabled();
  expect(clear).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "重试核对" }));
  expect(pendingReads).toHaveLength(2);
  expect(save).toBeDisabled();

  const latest = { ...config, values: { ...config.values, endpoint: "https://server.invalid", retries: 4 } };
  await act(async () => pendingReads[1](new Response(JSON.stringify(latest))));
  expect(endpoint).toHaveValue("https://draft.invalid");
  expect(screen.getByLabelText("重试次数")).toHaveValue(4);
  expect(save).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "还原" }));
  expect(endpoint).toHaveValue("https://server.invalid");
  expect(save).toBeDisabled();
});

it("清空凭据结果未知时，核对到凭据已清空后禁止再次确认", async () => {
  const overview: PluginsOverview = {
    plugins: [makeComboPlugin()],
    capabilities: [],
    directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
  };
  const config = makeComboConfig();
  const pendingReads: Array<(response: Response) => void> = [];
  let deletes = 0;

  vi.stubGlobal("fetch", vi.fn(async (input: string, options?: RequestInit) => {
    const path = new URL(input, "http://localhost").pathname;
    if (path.endsWith("/plugins/combo/secrets/api_token") && options?.method === "DELETE") {
      deletes += 1;
      throw new Error("连接断开");
    }
    if (path.endsWith("/plugins/combo/config")) {
      if (deletes) return new Promise<Response>((resolve) => pendingReads.push(resolve));
      return new Response(JSON.stringify(config));
    }
    return new Response(JSON.stringify(path.endsWith("/plugins") ? overview : []));
  }));

  renderPluginsPage();
  const endpoint = await screen.findByLabelText("服务地址");
  fireEvent.change(endpoint, { target: { value: "https://draft.invalid" } });
  const clear = screen.getByRole("button", { name: "清空凭据" });
  fireEvent.click(clear);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "确认清空" })));
  expect(pendingReads).toHaveLength(1);
  expect(clear).toBeDisabled();
  expect(screen.getByRole("button", { name: "保存配置" })).toBeDisabled();

  await act(async () => pendingReads[0](new Response(JSON.stringify({ ...config, secrets: { api_token: false } }))));
  expect(screen.queryByRole("button", { name: "确认清空" })).not.toBeInTheDocument();
  expect(screen.getByText("未设置")).toBeInTheDocument();
  expect(clear).toBeDisabled();
  expect(endpoint).toHaveValue("https://draft.invalid");
  expect(screen.getByRole("button", { name: "保存配置" })).toBeEnabled();
  expect(deletes).toBe(1);
});

it.each([true, false])("切换插件后仍按原插件核对结果未知的写入（失败前切回：%s）", async (returnBeforeFailure) => {
  vi.useFakeTimers();
  const overview: PluginsOverview = {
    plugins: [makeComboPlugin(), makeUnselectedPlugin()],
    capabilities: [],
    directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
  };
  const config = makeComboConfig();
  const otherConfig = {
    ...config,
    plugin_id: "alt_source",
    fields: config.fields.filter((field) => field.key === "endpoint").map((field) => ({ ...field, label: "备用地址" })),
  };
  const writes: Array<(error: Error) => void> = [];
  const reads: Array<(response: Response) => void> = [];
  let writeFailed = false;
  let otherReads = 0;

  vi.stubGlobal("fetch", vi.fn(async (input: string, options?: RequestInit) => {
    const path = new URL(input, "http://localhost").pathname;
    if (path.endsWith("/plugins/combo/config")) {
      if (options?.method === "PUT") return new Promise<Response>((_, reject) => writes.push(reject));
      if (writeFailed) return new Promise<Response>((resolve) => reads.push(resolve));
      return new Response(JSON.stringify(config));
    }
    if (path.endsWith("/plugins/alt_source/config")) {
      otherReads += 1;
      return new Response(JSON.stringify(otherConfig));
    }
    return new Response(JSON.stringify(path.endsWith("/plugins") ? overview : []));
  }));

  renderPluginsPage();
  await act(async () => {});
  const endpoint = screen.getByLabelText("服务地址");
  fireEvent.change(endpoint, { target: { value: "https://draft.invalid" } });
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  expect(writes).toHaveLength(1);

  await act(async () => fireEvent.click(screen.getByRole("button", { name: /备用选股插件/ })));
  const otherEndpoint = screen.getByLabelText("备用地址");
  fireEvent.change(otherEndpoint, { target: { value: "https://other-draft.invalid" } });
  expect(screen.getByRole("button", { name: "保存配置" })).toBeEnabled();

  const returnToOriginal = () => fireEvent.click(screen.getByRole("button", { name: /全能接入插件/ }));
  if (returnBeforeFailure) {
    await act(async () => returnToOriginal());
    expect(screen.getByRole("button", { name: "保存中…" })).toBeDisabled();
  }

  writeFailed = true;
  await act(async () => writes[0](new Error("连接断开")));
  expect(reads).toHaveLength(1);
  if (!returnBeforeFailure) {
    expect(otherReads).toBe(1);
    expect(otherEndpoint).toHaveValue("https://other-draft.invalid");
    expect(screen.getByRole("button", { name: "保存配置" })).toBeEnabled();
    await act(async () => returnToOriginal());
  }
  expect(screen.getByRole("button", { name: "保存配置" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "清空凭据" })).toBeDisabled();
  fireEvent.submit(endpoint.closest("form")!);
  expect(writes).toHaveLength(1);

  const latest = { ...config, values: { ...config.values, endpoint: "https://server.invalid" } };
  await act(async () => reads[0](new Response(JSON.stringify(latest))));
  expect(endpoint).toHaveValue("https://draft.invalid");
  expect(screen.getByRole("button", { name: "保存配置" })).toBeEnabled();
});

it("迟到的旧 GET /plugins 响应不会覆盖已保存的能力选择或后续草稿", async () => {
  let sourcesCap: CapabilitySummaryView = {
    capability_id: "sources",
    name: "选股来源",
    api_version: 1,
    selection: "multiple",
    active_selection: ["combo"],
    configured_selection: ["combo"],
    plugin_state: "available",
    service_state: "available",
    checked_at: "2026-12-05T02:10:00Z",
    reason: null,
  };
  let pluginsGetCount = 0;
  let resolveStalePluginsGet: ((res: Response) => void) | null = null;
  const staleSnapshot: PluginsOverview = {
    plugins: [makeComboPlugin(), makeUnselectedPlugin()],
    capabilities: [{ ...sourcesCap }],
    directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
  };

  vi.stubGlobal(
    "fetch",
    vi.fn((input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/capabilities/sources") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body)) as { plugin_ids: string[] };
        sourcesCap = {
          ...sourcesCap,
          active_selection: body.plugin_ids,
          configured_selection: body.plugin_ids,
        };
        return Promise.resolve(new Response(JSON.stringify(sourcesCap)));
      }
      if (path.endsWith("/plugins/combo/config")) {
        return Promise.resolve(new Response(JSON.stringify(makeComboConfig())));
      }
      if (path.endsWith("/plugins")) {
        pluginsGetCount += 1;
        if (pluginsGetCount === 2) {
          return new Promise<Response>((resolve) => {
            resolveStalePluginsGet = resolve;
          });
        }
        return Promise.resolve(
          new Response(
            JSON.stringify({
              plugins: [makeComboPlugin(), makeUnselectedPlugin()],
              capabilities: [sourcesCap],
              directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
            } satisfies PluginsOverview),
          ),
        );
      }
      return Promise.resolve(new Response(JSON.stringify([])));
    }),
  );

  renderPluginsPage();

  const sourcesSection = within(await screen.findByRole("region", { name: "选股来源能力选用" }));
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  await waitFor(() => expect(resolveStalePluginsGet).not.toBeNull());

  fireEvent.click(sourcesSection.getByRole("checkbox", { name: /备用选股插件/ }));
  fireEvent.click(sourcesSection.getByRole("button", { name: "保存选用" }));
  await within(screen.getByRole("region", { name: "选股来源能力选用" })).findByText(
    /全能接入插件.*备用选股插件/,
  );

  fireEvent.click(sourcesSection.getByRole("button", { name: "清空已选" }));
  expect(sourcesSection.getByText("当前为空选择（不启用任何插件）")).toBeInTheDocument();

  await act(async () => resolveStalePluginsGet!(new Response(JSON.stringify(staleSnapshot))));
  expect(pluginsGetCount).toBeGreaterThanOrEqual(3);

  const after = within(screen.getByRole("region", { name: "选股来源能力选用" }));
  expect(after.getByText(/全能接入插件.*备用选股插件/)).toBeInTheDocument();
  expect(after.getByText("当前为空选择（不启用任何插件）")).toBeInTheDocument();
  expect(after.getByRole("button", { name: "保存选用" })).toBeEnabled();
});

it("迟到的旧 GET /plugins/{id}/config 响应不会覆盖已保存配置、已清空凭据或后续输入草稿", async () => {
  const overview: PluginsOverview = {
    plugins: [makeComboPlugin()],
    capabilities: [],
    directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
  };
  let config = makeComboConfig();
  const staleConfigSnapshot = makeComboConfig();
  let configGetCount = 0;
  let resolveStaleConfigGet: ((res: Response) => void) | null = null;
  let resolveFreshConfigGet: ((res: Response) => void) | null = null;

  vi.stubGlobal(
    "fetch",
    vi.fn((input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/combo/config") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        config = {
          ...config,
          values: { ...config.values, ...body.values },
        };
        return Promise.resolve(new Response(JSON.stringify(config)));
      }
      if (path.endsWith("/plugins/combo/secrets/api_token") && options?.method === "DELETE") {
        config = { ...config, secrets: { api_token: false } };
        return Promise.resolve(new Response(JSON.stringify(config)));
      }
      if (path.endsWith("/plugins/combo/config")) {
        configGetCount += 1;
        if (configGetCount === 2) {
          return new Promise<Response>((resolve) => {
            resolveStaleConfigGet = resolve;
          });
        }
        if (configGetCount === 3) {
          return new Promise<Response>((resolve) => {
            resolveFreshConfigGet = resolve;
          });
        }
        return Promise.resolve(new Response(JSON.stringify(config)));
      }
      if (path.endsWith("/plugins")) {
        return Promise.resolve(new Response(JSON.stringify(overview)));
      }
      return Promise.resolve(new Response(JSON.stringify([])));
    }),
  );

  renderPluginsPage();

  const endpointInput = await screen.findByLabelText("服务地址");
  fireEvent.change(endpointInput, { target: { value: "https://saved-first.invalid" } });
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  await waitFor(() => expect(resolveStaleConfigGet).not.toBeNull());

  fireEvent.click(screen.getByRole("button", { name: "清空凭据" }));
  expect(await screen.findByText("清空「访问令牌」凭据？")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "确认清空" }));
  expect(await screen.findByText("未设置")).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("服务地址"), { target: { value: "https://draft-after-save.invalid" } });

  await act(async () => resolveStaleConfigGet!(new Response(JSON.stringify(staleConfigSnapshot))));
  await waitFor(() => expect(resolveFreshConfigGet).not.toBeNull());

  expect(screen.getByLabelText("服务地址")).toHaveValue("https://draft-after-save.invalid");
  expect(screen.getByText("未设置")).toBeInTheDocument();

  await act(async () => resolveFreshConfigGet!(new Response(JSON.stringify(config))));
  expect(screen.getByLabelText("服务地址")).toHaveValue("https://draft-after-save.invalid");
  expect(screen.getByText("未设置")).toBeInTheDocument();
});

it("零字段插件磁盘配置损坏（invalid_config）时展示修复提示并允许保存空配置立即生效", async () => {
  let zeroPlugin: PluginView = {
    plugin_id: "zero_plugin",
    name: "零字段插件",
    version: "1.0.0",
    framework_version: 2,
    state: "invalid_config",
    reason: "插件配置无效或不完整，请修正并保存后自动恢复",
    dependencies: [],
    configurable: true,
    source_kind: "local",
    editable: false,
    can_rollback: false,
    can_reload: false,
    reload_epoch: 0,
    is_managed: true,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "unavailable", selected: true, reason: "插件配置无效" },
    ],
  };
  let zeroConfig: PluginConfigView = {
    plugin_id: "zero_plugin",
    name: "零字段插件",
    fields: [],
    values: {},
    secrets: {},
  };
  const savedBodies: unknown[] = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/zero_plugin/config") && options?.method === "PUT") {
        savedBodies.push(JSON.parse(String(options.body)));
        zeroPlugin = { ...zeroPlugin, state: "available", reason: null };
        return new Response(JSON.stringify(zeroConfig));
      }
      if (path.endsWith("/plugins/zero_plugin/config")) {
        return new Response(JSON.stringify(zeroConfig));
      }
      if (path.endsWith("/plugins")) {
        return new Response(JSON.stringify({ plugins: [zeroPlugin], capabilities: [], directory_error: null, developer_mode: false, pending_upgrades: [], upgrade_notices: [] } satisfies PluginsOverview));
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const saveButton = await screen.findByRole("button", { name: "保存配置" });
  expect(saveButton).toBeEnabled();
  fireEvent.click(saveButton);

  await waitFor(() => expect(savedBodies).toEqual([{ values: {} }]));
  expect(screen.queryByText(/需要重启工作台后才会生效/)).not.toBeInTheDocument();
});

it("在插件页验证终端连接并立即启用插件能力，无需切换页面", async () => {
  let terminalCap: CapabilitySummaryView = {
    capability_id: "terminal",
    name: "终端接入",
    api_version: 2,
    selection: "single",
    active_selection: ["xiadan"],
    configured_selection: ["xiadan"],
    plugin_state: "available",
    service_state: "unknown",
    checked_at: null,
    reason: "请确认终端已就绪，再点击连接",
  };
  let sourcesCap: CapabilitySummaryView = {
    capability_id: "sources",
    name: "选股来源",
    api_version: 1,
    selection: "multiple",
    active_selection: [],
    configured_selection: [],
    plugin_state: "unselected",
    service_state: "limited",
    checked_at: null,
    reason: "未选择选股来源插件",
  };
  let connects = 0;

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/terminal/connect") && options?.method === "POST") {
        connects += 1;
        if (connects === 1) {
          return new Response(JSON.stringify({ code: "read_failed", message: "未检测到已登录终端窗口" }), {
            status: 503,
          });
        }
        terminalCap = {
          ...terminalCap,
          service_state: "available",
          checked_at: "2026-12-05T02:20:00Z",
          reason: "已连接",
        };
        return new Response(JSON.stringify(terminalCap));
      }
      if (path.endsWith("/plugins/capabilities/sources") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body)) as { plugin_ids: string[] };
        sourcesCap = {
          ...sourcesCap,
          active_selection: body.plugin_ids,
          configured_selection: body.plugin_ids,
          plugin_state: body.plugin_ids.length ? "available" : "unselected",
        };
        return new Response(JSON.stringify(sourcesCap));
      }
      if (path.endsWith("/plugins/xiadan/config") || path.endsWith("/plugins/alt_source/config")) {
        return new Response(
          JSON.stringify({
            plugin_id: path.includes("xiadan") ? "xiadan" : "alt_source",
            name: "测试配置",
            fields: [],
            values: {},
            secrets: {},
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: [makeTerminalPlugin(), makeUnselectedPlugin()],
            capabilities: [terminalCap, sourcesCap],
            directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const termSection = within(await screen.findByRole("region", { name: "终端接入能力选用" }));
  expect(termSection.getByText("会话就绪")).toBeInTheDocument();

  const connectBtn = termSection.getByRole("button", { name: "连接／重新连接" });
  fireEvent.click(connectBtn);
  expect(await termSection.findByText("未检测到已登录终端窗口")).toBeInTheDocument();

  fireEvent.click(connectBtn);
  await waitFor(() => expect(connects).toBe(2));
  expect(await termSection.findByText("核验于 10:20:00")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /备用选股插件/ }));
  fireEvent.click(await screen.findByRole("button", { name: "加入选股来源" }));
  expect(await screen.findByRole("button", { name: "已保存选用（点击停用）" })).toBeInTheDocument();
});

it("分别展示终端登录、身份与完整核对结果，并在失败后提供对应恢复操作", async () => {
  let step = 0;
  let terminalCap: CapabilitySummaryView = {
    capability_id: "terminal",
    name: "终端接入",
    api_version: 2,
    selection: "single",
    active_selection: ["xiadan"],
    configured_selection: ["xiadan"],
    plugin_state: "available",
    service_state: "unknown",
    checked_at: null,
    reason: "终端当前离线，请确认已手动登录后点击连接",
    terminal_session: {
      connection_state: "offline",
      login: { state: "unverified", reason: "尚未连接，请确认已手动登录终端" },
      identity: { state: "unverified", reason: "待连接后核验绑定账户" },
      reconciliation: { state: "unverified", reason: "完整核对未完成，已阻止新委托" },
      orders_blocked: true,
      checked_at: null,
      recovery_action: "connect",
      recovery_hint: "终端当前离线，请确认已手动登录后点击连接",
    },
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/terminal/connect") && options?.method === "POST") {
        step += 1;
        if (step === 1) {
          terminalCap = {
            ...terminalCap,
            service_state: "failed",
            checked_at: "2026-12-05T02:20:00Z",
            reason: "未检测到已登录终端窗口",
            terminal_session: {
              connection_state: "offline",
              login: { state: "failed", reason: "未检测到已登录终端窗口" },
              identity: { state: "unverified", reason: "终端未登录或不可用，尚未核验账户身份" },
              reconciliation: { state: "unverified", reason: "完整核对未完成，禁止将终端不可用视为空账户" },
              orders_blocked: true,
              checked_at: "2026-12-05T02:20:00Z",
              recovery_action: "check_login",
              recovery_hint: "请确认终端已手动启动并登录后重新连接",
            },
          };
          return new Response(JSON.stringify({ code: "read_failed", message: "未检测到已登录终端窗口" }), {
            status: 503,
          });
        }
        if (step === 2) {
          terminalCap = {
            ...terminalCap,
            service_state: "failed",
            checked_at: "2026-12-05T02:21:00Z",
            reason: "终端账户身份不一致",
            terminal_session: {
              connection_state: "blocked",
              login: { state: "verified", reason: null },
              identity: { state: "failed", reason: "终端账户身份不一致" },
              reconciliation: { state: "unverified", reason: "身份核验未通过，已拒绝连接并阻止新委托" },
              orders_blocked: true,
              checked_at: "2026-12-05T02:21:00Z",
              recovery_action: "verify_account",
              recovery_hint: "请核对终端当前登录账户与配置账户一致后重新连接",
            },
          };
          return new Response(JSON.stringify({ code: "blocked", message: "终端账户身份不一致" }), {
            status: 409,
          });
        }
        if (step === 3) {
          terminalCap = {
            ...terminalCap,
            service_state: "limited",
            checked_at: "2026-12-05T02:22:00Z",
            reason: "历史委托读取失败",
            terminal_session: {
              connection_state: "blocked",
              login: { state: "verified", reason: null },
              identity: { state: "verified", reason: null },
              reconciliation: { state: "failed", reason: "历史委托读取失败" },
              orders_blocked: true,
              checked_at: "2026-12-05T02:22:00Z",
              recovery_action: "reconcile",
              recovery_hint: "完整核对尚未通过，已阻止新委托；请在排除异常后重新核对",
            },
          };
          return new Response(JSON.stringify(terminalCap));
        }
        terminalCap = {
          ...terminalCap,
          service_state: "available",
          checked_at: "2026-12-05T02:23:00Z",
          reason: null,
          terminal_session: {
            connection_state: "connected",
            login: { state: "verified", reason: null },
            identity: { state: "verified", reason: null },
            reconciliation: { state: "verified", reason: null },
            orders_blocked: false,
            checked_at: "2026-12-05T02:23:00Z",
            recovery_action: null,
            recovery_hint: null,
          },
        };
        return new Response(JSON.stringify(terminalCap));
      }
      if (path.endsWith("/plugins/xiadan/config")) {
        return new Response(
          JSON.stringify({
            plugin_id: "xiadan",
            name: "同花顺终端",
            fields: [],
            values: {},
            secrets: {},
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: [makeTerminalPlugin()],
            capabilities: [terminalCap],
            directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();
  const termSection = within(await screen.findByRole("region", { name: "终端接入能力选用" }));
  expect(termSection.getByText("离线待连接")).toBeInTheDocument();
  expect(termSection.getByText(/完整核对通过前已阻止新委托/)).toBeInTheDocument();

  fireEvent.click(termSection.getByRole("button", { name: "连接／重新连接" }));
  expect(await termSection.findByRole("button", { name: "检查登录后重试" })).toBeInTheDocument();
  expect(termSection.getByText("人工登录")).toBeInTheDocument();
  expect(termSection.getByText("账户身份")).toBeInTheDocument();
  expect(termSection.getByText("完整核对")).toBeInTheDocument();

  fireEvent.click(termSection.getByRole("button", { name: "检查登录后重试" }));
  expect(await termSection.findByRole("button", { name: "核验账户后重连" })).toBeInTheDocument();
  expect(termSection.getAllByText("终端账户身份不一致").length).toBeGreaterThanOrEqual(1);

  fireEvent.click(termSection.getByRole("button", { name: "核验账户后重连" }));
  expect(await termSection.findByRole("button", { name: "重新核对" })).toBeInTheDocument();
  expect(termSection.getByText("历史委托读取失败")).toBeInTheDocument();

  fireEvent.click(termSection.getByRole("button", { name: "重新核对" }));
  expect(await termSection.findByText("已连接")).toBeInTheDocument();
  expect(termSection.queryByText(/完整核对通过前已阻止新委托/)).not.toBeInTheDocument();
});

it("默认模式仅提供 ZIP 与 Git 安装来源，支持预览、重复 ID 升级引导、安装后查看版本能力并预保存配置", async () => {
  let installed = false;
  let savedEndpoint = "https://example.invalid";

  const makeInstalledPlugin = (): PluginView => ({
    plugin_id: "git_demo",
    name: "Git 演示插件",
    version: "1.2.0",
    framework_version: 2,
    requires_python: ">=3.14",
    state: "unselected",
    reason: "已安装，尚未启用；请按需配置并在能力选用中启用",
    dependencies: ["demo-sdk>=1.0"],
    configurable: true,
    source_kind: "git",
    editable: false,
    can_rollback: false,
    can_reload: false,
    reload_epoch: 0,
    is_managed: true,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "unselected", selected: false, reason: null },
    ],
  });

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/install/preview") && options?.method === "POST") {
        if (!installed) {
          return new Response(
            JSON.stringify({
              plugin_id: "git_demo",
              name: "Git 演示插件",
              version: "1.2.0",
              framework_version: 2,
              requires_python: ">=3.14",
              capabilities: [
                { capability_id: "sources", declared_version: 1, state: "discovered", reason: null },
              ],
              dependencies: ["demo-sdk>=1.0"],
              compatible: true,
              already_installed: false,
              installed_version: null,
              can_install: true,
              reason: null,
              source_kind: "git",
              dependency_conflicts: [],
              dependencies_to_install: [],
              restart_packages: [],
            }),
          );
        }
        return new Response(
          JSON.stringify({
            plugin_id: "git_demo",
            name: "Git 演示插件",
            version: "2.0.0",
            framework_version: 2,
            requires_python: ">=3.14",
            capabilities: [
              { capability_id: "sources", declared_version: 1, state: "discovered", reason: null },
            ],
            dependencies: ["demo-sdk>=1.0"],
            compatible: true,
            already_installed: true,
            installed_version: "1.2.0",
            can_install: false,
            reason: "插件已安装，请通过同 ID 升级流程更新版本",
            source_kind: "git",
            dependency_conflicts: [],
            dependencies_to_install: [],
            restart_packages: [],
          }),
        );
      }
      if (path.endsWith("/plugins/install") && options?.method === "POST") {
        installed = true;
        return new Response(
          JSON.stringify({
            status: "installed",
            plugin: makeInstalledPlugin(),
            pending_upgrade: null,
            installed_dependencies: [],
            message: "已安装 Git 演示插件 1.2.0",
          }),
        );
      }
      if (path.endsWith("/plugins/git_demo/config") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body)) as { values: { endpoint: string } };
        savedEndpoint = body.values.endpoint;
        return new Response(
          JSON.stringify({
            plugin_id: "git_demo",
            name: "Git 演示插件",
            fields: [
              { key: "endpoint", label: "来源地址", kind: "text", description: "服务地址", required: true, choices: [], default: "https://example.invalid" },
            ],
            values: { endpoint: savedEndpoint },
            secrets: {},
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins/git_demo/config")) {
        return new Response(
          JSON.stringify({
            plugin_id: "git_demo",
            name: "Git 演示插件",
            fields: [
              { key: "endpoint", label: "来源地址", kind: "text", description: "服务地址", required: true, choices: [], default: "https://example.invalid" },
            ],
            values: { endpoint: savedEndpoint },
            secrets: {},
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: installed ? [makeInstalledPlugin()] : [],
            capabilities: [
              {
                capability_id: "sources",
                name: "选股来源",
                api_version: 1,
                selection: "multiple",
                active_selection: [],
                configured_selection: [],
                plugin_state: "unselected",
                service_state: "limited",
                checked_at: null,
                reason: null,
              },
            ],
            directory_error: null,
            developer_mode: false,
            pending_upgrades: [],
            upgrade_notices: [],
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const openInstallButtons = await screen.findAllByRole("button", { name: "安装插件" });
  fireEvent.click(openInstallButtons[0]);
  const installDialog = await screen.findByRole("dialog");

  expect(within(installDialog).queryByRole("tab", { name: "本地源码" })).not.toBeInTheDocument();
  expect(within(installDialog).queryByRole("tab", { name: "本地目录" })).not.toBeInTheDocument();
  fireEvent.click(within(installDialog).getByRole("tab", { name: "Git 仓库" }));
  fireEvent.change(within(installDialog).getByLabelText("Git 仓库地址"), {
    target: { value: "https://github.com/org/tradedag-git-demo.git" },
  });
  fireEvent.change(within(installDialog).getByLabelText("分支或标签"), {
    target: { value: "v1.2.0" },
  });
  fireEvent.click(within(installDialog).getByRole("button", { name: "预览检查" }));
  expect(await within(installDialog).findByText(/首次安装仅登记声明/)).toBeInTheDocument();
  expect(within(installDialog).getByText("Python >=3.14")).toBeInTheDocument();

  fireEvent.click(within(installDialog).getByRole("button", { name: "确认安装" }));
  const endpointInput = await screen.findByLabelText(/来源地址/);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.getByText("版本 1.2.0")).toBeInTheDocument();
  expect(screen.getByText("框架 v2")).toBeInTheDocument();
  expect(screen.getByText("Python >=3.14")).toBeInTheDocument();

  fireEvent.change(endpointInput, { target: { value: "https://saved.example.invalid" } });
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  await waitFor(() => expect(savedEndpoint).toBe("https://saved.example.invalid"));

  fireEvent.click(screen.getByRole("button", { name: "安装插件" }));
  const reopenDialog = await screen.findByRole("dialog");
  fireEvent.click(within(reopenDialog).getByRole("tab", { name: "Git 仓库" }));
  fireEvent.change(within(reopenDialog).getByLabelText("Git 仓库地址"), {
    target: { value: "https://github.com/org/tradedag-git-demo.git" },
  });
  fireEvent.change(within(reopenDialog).getByLabelText("分支或标签"), {
    target: { value: "v2.0.0" },
  });
  fireEvent.click(within(reopenDialog).getByRole("button", { name: "预览检查" }));
  expect(await within(reopenDialog).findByText(/请通过同 ID 升级流程更新版本/)).toBeInTheDocument();
  expect(within(reopenDialog).getByRole("button", { name: "转为升级该插件" })).toBeInTheDocument();
  expect(within(reopenDialog).getByRole("button", { name: "确认安装" })).toBeDisabled();
});

it("展示待重启依赖升级横幅、Git 更新提示、手动回退、卸载默认保留配置及开发者模式调试入口", async () => {
  let developerMode = false;
  let restartCalled = false;
  let rollbackCalled = false;
  let reloadCalled = false;
  let uninstallQuery = "";

  const gitPlugin: PluginView = {
    plugin_id: "git_src",
    name: "Git 选股插件",
    version: "1.1.0",
    framework_version: 2,
    requires_python: ">=3.14",
    state: "available",
    reason: null,
    dependencies: [],
    configurable: true,
    source_kind: "git",
    editable: false,
    source_location: "https://example.invalid/org/git_src.git",
    source_ref: "v1.1.0",
    installed_commit: "abcdef1234567890",
    previous_version: "1.0.0",
    can_rollback: true,
    latest_version: "1.3.0",
    latest_tag: "v1.3.0",
    can_reload: false,
    reload_epoch: 1,
    is_managed: true,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "available", selected: true, reason: null },
    ],
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const url = new URL(input, "http://localhost");
      const path = url.pathname;
      if (path.endsWith("/plugins/restart") && options?.method === "POST") {
        restartCalled = true;
        return new Response(
          JSON.stringify({ scheduled: true, pending_count: 1, message: "正在重启工作台并完成共享依赖更新" }),
        );
      }
      if (path.endsWith("/plugins/developer-mode") && options?.method === "PUT") {
        developerMode = (JSON.parse(String(options.body)) as { enabled: boolean }).enabled;
        return new Response(
          JSON.stringify({
            plugins: [{ ...gitPlugin, can_reload: developerMode }],
            capabilities: [],
            directory_error: null,
            developer_mode: developerMode,
            pending_upgrades: [],
            upgrade_notices: [],
          } satisfies PluginsOverview),
        );
      }
      if (path.endsWith("/plugins/git_src/rollback") && options?.method === "POST") {
        rollbackCalled = true;
        return new Response(
          JSON.stringify({
            status: "rolled_back",
            plugin: { ...gitPlugin, version: "1.0.0", can_rollback: false, previous_version: null },
            pending_upgrade: null,
            installed_dependencies: [],
            message: "已回退至 1.0.0",
          }),
        );
      }
      if (path.endsWith("/plugins/git_src/reload") && options?.method === "POST") {
        reloadCalled = true;
        return new Response(JSON.stringify({ ...gitPlugin, can_reload: true, reload_epoch: 2 }));
      }
      if (path.endsWith("/plugins/git_src") && options?.method === "DELETE") {
        uninstallQuery = url.search;
        return new Response(
          JSON.stringify({
            plugin_id: "git_src",
            config_deleted: false,
            files_deleted: true,
            deactivated_capabilities: ["sources"],
            message: "已卸载",
          }),
        );
      }
      if (path.endsWith("/plugins/git_src/config")) {
        return new Response(
          JSON.stringify({
            plugin_id: "git_src",
            name: "Git 选股插件",
            fields: [],
            values: {},
            secrets: {},
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: [{ ...gitPlugin, can_reload: developerMode }],
            capabilities: [],
            directory_error: null,
            developer_mode: developerMode,
            pending_upgrades: [
              {
                plugin_id: "git_src",
                operation: "upgrade",
                version: "1.3.0",
                source_kind: "git",
                packages: ["live-lib>=2.0"],
                created_at: "2026-12-23T02:00:00Z",
              },
            ],
            upgrade_notices: [],
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  expect(await screen.findByText(/有新版本 v1.3.0/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "检查 Git 更新" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "手动重载" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "重启并完成升级" }));
  await waitFor(() => expect(restartCalled).toBe(true));

  fireEvent.click(screen.getByRole("switch", { name: "开发者模式" }));
  expect(await screen.findByRole("button", { name: "手动重载" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "手动重载" }));
  await waitFor(() => expect(reloadCalled).toBe(true));

  fireEvent.click(screen.getByRole("button", { name: /回退至 1.0.0/ }));
  const confirmRb = await screen.findByRole("button", { name: "确认回退" });
  fireEvent.click(confirmRb);
  await waitFor(() => expect(rollbackCalled).toBe(true));

  fireEvent.click(screen.getByRole("button", { name: "卸载" }));
  const dialog = await screen.findByRole("alertdialog");
  const deleteCfgCheckbox = within(dialog).getByRole("checkbox");
  expect(deleteCfgCheckbox).not.toBeChecked();
  fireEvent.click(within(dialog).getByRole("button", { name: "确认卸载" }));
  await waitFor(() => expect(uninstallQuery).toBe("?delete_config=false"));
});

it("已安装插件预览同时存在待重启依赖时仍提供转为升级按钮，并支持清除升级通知", async () => {
  let clearedNotices = false;
  const noticeOverview: PluginsOverview = {
    plugins: [makeComboPlugin()],
    capabilities: [],
    directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [
      {
        plugin_id: "combo",
        version: "2.2.0",
        message: "重启后新版本启动失败，已自动回退",
        created_at: "2026-12-23T03:00:00Z",
      },
    ],
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/notices") && options?.method === "DELETE") {
        clearedNotices = true;
        return new Response(JSON.stringify({ ...noticeOverview, upgrade_notices: [] } satisfies PluginsOverview));
      }
      if (path.endsWith("/plugins/install/preview") && options?.method === "POST") {
        return new Response(
          JSON.stringify({
            plugin_id: "combo",
            name: "全能接入插件",
            version: "2.2.0",
            framework_version: 2,
            requires_python: ">=3.14",
            capabilities: [
              { capability_id: "sources", declared_version: 1, state: "discovered", reason: null },
            ],
            dependencies: ["live-lib>=2.0"],
            compatible: true,
            already_installed: true,
            installed_version: "2.1.0",
            can_install: false,
            reason: "插件已安装，请通过同 ID 升级流程更新版本",
            source_kind: "git",
            dependency_conflicts: [],
            dependencies_to_install: [],
            restart_packages: ["live-lib>=2.0"],
          }),
        );
      }
      if (path.endsWith("/plugins/combo/config")) {
        return new Response(
          JSON.stringify({
            plugin_id: "combo",
            name: "全能接入插件",
            fields: [],
            values: {},
            secrets: {},
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify(clearedNotices ? { ...noticeOverview, upgrade_notices: [] } : noticeOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  expect(await screen.findByText(/重启后新版本启动失败/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "清除通知" }));
  await waitFor(() => expect(clearedNotices).toBe(true));

  fireEvent.click(screen.getByRole("button", { name: "安装插件" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("tab", { name: "Git 仓库" }));
  fireEvent.change(within(dialog).getByLabelText("Git 仓库地址"), {
    target: { value: "https://github.com/org/tradedag-combo.git" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "预览检查" }));
  expect(await within(dialog).findByText(/需要替换已加载的共享依赖（live-lib>=2.0）/)).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole("button", { name: "转为升级该插件" }));

  const upgradeDialog = await screen.findByRole("dialog");
  expect(within(upgradeDialog).getByText("升级插件：全能接入插件")).toBeInTheDocument();
  expect(within(upgradeDialog).queryByRole("tab", { name: "本地源码" })).not.toBeInTheDocument();
  expect(within(upgradeDialog).queryByRole("tab", { name: "本地目录" })).not.toBeInTheDocument();
});

it("安装弹窗选择 ZIP 后自动触发预览检查并支持清除重选", async () => {
  let previewCalls = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/install/preview") && options?.method === "POST") {
        previewCalls += 1;
        return new Response(
          JSON.stringify({
            plugin_id: "zip_demo",
            name: "ZIP 演示插件",
            version: "1.0.0",
            framework_version: 2,
            requires_python: ">=3.14",
            capabilities: [
              { capability_id: "sources", declared_version: 1, state: "discovered", reason: null },
            ],
            dependencies: [],
            compatible: true,
            already_installed: false,
            installed_version: null,
            can_install: true,
            reason: null,
            source_kind: "zip",
            dependency_conflicts: [],
            dependencies_to_install: [],
            restart_packages: [],
          }),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: [],
            capabilities: [],
            directory_error: null,
            developer_mode: false,
            pending_upgrades: [],
            upgrade_notices: [],
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const openButtons = await screen.findAllByRole("button", { name: "安装插件" });
  fireEvent.click(openButtons[0]);
  const dialog = await screen.findByRole("dialog");

  const zipFile = new File([new Uint8Array([80, 75, 3, 4])], "zip-demo.zip", { type: "application/zip" });
  const fileInput = within(dialog).getByLabelText("插件 ZIP 安装包");
  fireEvent.change(fileInput, { target: { files: [zipFile] } });

  expect(await within(dialog).findByText("zip-demo.zip")).toBeInTheDocument();
  expect(await within(dialog).findByText("ZIP 演示插件")).toBeInTheDocument();
  expect(previewCalls).toBe(1);

  fireEvent.click(within(dialog).getByRole("button", { name: "移除已选 ZIP 文件" }));
  expect(within(dialog).queryByText("zip-demo.zip")).not.toBeInTheDocument();
  expect(within(dialog).getByText("点击选择或拖拽 .zip 安装包")).toBeInTheDocument();
});

it("开发者模式下安装弹窗展示本地源码切页（无复制安装分支），支持预览检查并直连加载", async () => {
  let loadedDir = "";
  const linkedPlugin: PluginView = {
    plugin_id: "dev_demo",
    name: "开发源码插件",
    version: "0.1.0",
    framework_version: 2,
    requires_python: ">=3.14",
    state: "unselected",
    reason: null,
    dependencies: ["dev-lib>=1.0"],
    configurable: true,
    source_kind: "editable",
    source_location: "C:\\workspace\\tradedag-dev-demo",
    editable: true,
    can_rollback: false,
    can_reload: true,
    reload_epoch: 0,
    is_managed: false,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "unselected", selected: false, reason: null },
    ],
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/developer/preview") && options?.method === "POST") {
        return new Response(
          JSON.stringify({
            plugin_id: "dev_demo",
            name: "开发源码插件",
            version: "0.1.0",
            framework_version: 2,
            requires_python: ">=3.14",
            capabilities: [
              { capability_id: "sources", declared_version: 1, state: "discovered", reason: null },
            ],
            dependencies: ["dev-lib>=1.0"],
            compatible: true,
            already_installed: false,
            installed_version: null,
            can_install: true,
            reason: null,
            source_kind: "editable",
            dependency_conflicts: [],
            dependencies_to_install: ["dev-lib>=1.0"],
            restart_packages: [],
          }),
        );
      }
      if (path.endsWith("/plugins/developer/load") && options?.method === "POST") {
        loadedDir = (JSON.parse(String(options.body)) as { directory: string }).directory;
        return new Response(JSON.stringify(linkedPlugin));
      }
      if (path.endsWith("/plugins/dev_demo/config")) {
        return new Response(
          JSON.stringify({
            plugin_id: "dev_demo",
            name: "开发源码插件",
            fields: [],
            values: {},
            secrets: {},
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: loadedDir ? [linkedPlugin] : [],
            capabilities: [],
            directory_error: null,
            developer_mode: true,
            pending_upgrades: [],
            upgrade_notices: [],
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const openButtons = await screen.findAllByRole("button", { name: "安装插件" });
  fireEvent.click(openButtons[0]);
  const dialog = await screen.findByRole("dialog");

  fireEvent.click(within(dialog).getByRole("tab", { name: "本地源码" }));
  expect(within(dialog).queryByRole("button", { name: "复制安装" })).not.toBeInTheDocument();
  expect(within(dialog).queryByRole("button", { name: "源码直连" })).not.toBeInTheDocument();

  fireEvent.change(within(dialog).getByLabelText("本机源码目录路径"), {
    target: { value: "C:\\workspace\\tradedag-dev-demo" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "预览检查" }));
  expect(await within(dialog).findByText(/源码直连不会自动安装第三方依赖/)).toBeInTheDocument();
  expect(within(dialog).getByText(/以可编辑方式链接本地源码/)).toBeInTheDocument();

  fireEvent.click(within(dialog).getByRole("button", { name: "链接本地源码" }));
  await waitFor(() => expect(loadedDir).toBe("C:\\workspace\\tradedag-dev-demo"));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("仓位建议（advice）单选能力正常展示、切换插件并保存生效", async () => {
  const advicePlugin: PluginView = {
    plugin_id: "demo_advice",
    name: "宏观仓位建议",
    version: "1.0.0",
    framework_version: 3,
    state: "unselected",
    reason: null,
    dependencies: [],
    configurable: true,
    source_kind: "local",
    editable: false,
    can_rollback: false,
    can_reload: false,
    reload_epoch: 0,
    is_managed: true,
    capabilities: [
      { capability_id: "advice", declared_version: 1, state: "unselected", selected: false, reason: null },
    ],
  };
  let selectedId: string | null = null;
  const savedSelections: unknown[] = [];

  vi.spyOn(api, "status").mockResolvedValue([]);
  vi.spyOn(api, "getPluginConfig").mockResolvedValue({
    plugin_id: "demo_advice",
    name: "宏观仓位建议",
    fields: [],
    values: {},
    secrets: {},
  });
  vi.spyOn(api, "listPlugins").mockImplementation(async () => ({
    plugins: [
      {
        ...advicePlugin,
        state: selectedId ? "available" : "unselected",
        capabilities: [
          {
            capability_id: "advice",
            declared_version: 1,
            state: selectedId ? "available" : "unselected",
            selected: Boolean(selectedId),
            reason: null,
          },
        ],
      },
    ],
    capabilities: [
      {
        capability_id: "advice",
        name: "仓位建议",
        api_version: 1,
        selection: "single",
        configured_selection: selectedId ? [selectedId] : [],
        active_selection: selectedId ? [selectedId] : [],
        plugin_state: selectedId ? "available" : "unselected",
        service_state: selectedId ? "available" : "unknown",
        checked_at: null,
        reason: null,
        terminal_session: null,
      },
    ],
    directory_error: null,
    developer_mode: false,
    pending_upgrades: [],
    upgrade_notices: [],
  }));
  vi.spyOn(api, "selectCapabilityPlugins").mockImplementation(async (capId, body) => {
    savedSelections.push([capId, body]);
    selectedId = "plugin_id" in body ? body.plugin_id : null;
    return {
      capability_id: "advice",
      name: "仓位建议",
      api_version: 1,
      selection: "single",
      configured_selection: selectedId ? [selectedId] : [],
      active_selection: selectedId ? [selectedId] : [],
      plugin_state: selectedId ? "available" : "unselected",
      service_state: selectedId ? "available" : "unknown",
      checked_at: null,
      reason: null,
      terminal_session: null,
    };
  });

  render(
    <TooltipProvider>
      <PluginsPage embedded />
    </TooltipProvider>,
  );

  const section = await screen.findByRole("region", { name: "仓位建议能力选用" });
  expect(within(section).getByText("advice · v1")).toBeInTheDocument();
  await selectOption(within(section).getByRole("combobox", { name: "仓位建议选用插件" }), /宏观仓位建议/);
  fireEvent.click(within(section).getByRole("button", { name: "保存选用" }));

  await waitFor(() => expect(savedSelections).toEqual([["advice", { plugin_id: "demo_advice" }]]));
  expect(await within(section).findByText("插件已启动")).toBeInTheDocument();
});
