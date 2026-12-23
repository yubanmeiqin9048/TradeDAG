import { act, cleanup, configure, fireEvent, getConfig, screen, waitFor, within } from "@testing-library/react";
import { renderWithRouter as render, startAt } from "@/test/router";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";

import {
  api,
  type CapabilitySummaryView,
  type PluginConfigView,
  type PluginsOverview,
  type PluginView,
} from "@/api/resources";
import { toast } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { FALLBACK_POLL_MS } from "@/lib/query";
import { LiveProvider } from "@/hooks/use-live";
import { fakeEventSource, FakeEventSource } from "@/test/event-source";
import { selectOption } from "@/test/ui";

import { PluginsPage } from "./plugins";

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
    plugins: [], capabilities: [], restart_required: false, directory_error: null,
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
    framework_version: 1,
    state: "available",
    reason: null,
    dependencies: ["httpx2"],
    configurable: true,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "available", selected: true, reason: null },
      { capability_id: "market", declared_version: 1, state: "available", selected: true, reason: null },
    ],
    ...overrides,
  };
}

function makeUnselectedPlugin(): PluginView {
  return {
    plugin_id: "alt_source",
    name: "备用选股插件",
    version: "1.0.3",
    framework_version: 1,
    state: "unselected",
    reason: null,
    dependencies: [],
    configurable: true,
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
    capabilities: [],
  };
}

function makeTerminalPlugin(): PluginView {
  return {
    plugin_id: "xiadan",
    name: "同花顺终端",
    version: "8.0.0",
    framework_version: 1,
    state: "available",
    reason: null,
    dependencies: ["pywinauto"],
    configurable: true,
    capabilities: [
      { capability_id: "terminal", declared_version: 8, state: "available", selected: true, reason: null },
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
    restart_required: false,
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

it("渲染全部 6 种配置字段，留空敏感项提交时省略以保留原值，显式清空发出 DELETE 并提示重启", async () => {
  let overview: PluginsOverview = {
    plugins: [makeComboPlugin()],
    capabilities: [
      {
        capability_id: "sources",
        name: "选股来源",
        api_version: 1,
        selection: "multiple",
        active_selection: ["combo"],
        configured_selection: ["combo"],
        restart_required: false,
        plugin_state: "available",
        service_state: "available",
        checked_at: "2026-12-05T02:00:00Z",
        reason: null,
      },
    ],
    restart_required: false,
    directory_error: null,
  };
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
          restart_required: true,
        };
        delete config.values.api_token;
        overview = { ...overview, restart_required: true };
        return new Response(JSON.stringify(config));
      }
      if (path.endsWith("/plugins/combo/secrets/api_token") && options?.method === "DELETE") {
        clearedSecrets.push("api_token");
        config = { ...config, secrets: { api_token: false }, restart_required: true };
        overview = { ...overview, restart_required: true };
        return new Response(JSON.stringify(config));
      }
      if (path.endsWith("/plugins/combo/config")) {
        return new Response(JSON.stringify(config));
      }
      if (path.endsWith("/plugins")) {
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
  expect(await screen.findByText(/需要重启工作台后才会生效/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "清空凭据" }));
  expect(await screen.findByText("清空「访问令牌」凭据？")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "确认清空" }));

  await waitFor(() => expect(clearedSecrets).toEqual(["api_token"]));
  expect(await screen.findByText("未设置")).toBeInTheDocument();
});

it("支持单选替换与显式清空为 null，以及多选增删与显式清空为空列表", async () => {
  let terminalCap: CapabilitySummaryView = {
    capability_id: "terminal",
    name: "终端接入",
    api_version: 8,
    selection: "single",
    active_selection: ["xiadan"],
    configured_selection: ["xiadan"],
    restart_required: false,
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
    restart_required: true,
    plugin_state: "available",
    service_state: "failed",
    checked_at: "2026-12-05T02:10:00Z",
    reason: "插件已启动，但最近外部读取失败",
  };
  let globalRestart = false;
  const sentCapabilities: Array<{ cap: string; body: unknown }> = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/capabilities/terminal") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        sentCapabilities.push({ cap: "terminal", body });
        terminalCap = {
          ...terminalCap,
          configured_selection: body.plugin_id ? [body.plugin_id] : [],
          restart_required: true,
        };
        globalRestart = true;
        return new Response(JSON.stringify(terminalCap));
      }
      if (path.endsWith("/plugins/capabilities/sources") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        sentCapabilities.push({ cap: "sources", body });
        sourcesCap = {
          ...sourcesCap,
          configured_selection: body.plugin_ids,
          restart_required: true,
        };
        globalRestart = true;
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
            restart_required: false,
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: [makeTerminalPlugin(), makeComboPlugin(), makeUnselectedPlugin()],
            capabilities: [terminalCap, sourcesCap],
            restart_required: globalRestart,
            directory_error: null,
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
  expect(await screen.findByText(/需要重启工作台后才会生效/)).toBeInTheDocument();
});

it("未选用插件可预编辑并清晰展示后端脱敏校验错误，加载失败插件展示依赖列表", async () => {
  vi.useFakeTimers();
  let configGetCount = 0;
  let loseWriteResponse = false;
  const overview: PluginsOverview = {
    plugins: [makeUnselectedPlugin(), makeBrokenPlugin()],
    capabilities: [],
    restart_required: false,
    directory_error: null,
  };
  let unselectedConfig: PluginConfigView = {
    plugin_id: "alt_source",
    name: "备用选股插件",
    fields: [
      { key: "endpoint", label: "接口地址", kind: "text", description: "HTTPS 地址", required: true, choices: [], default: "" },
    ],
    values: { endpoint: "" },
    secrets: {},
    restart_required: false,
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

  unselectedConfig = { ...unselectedConfig, restart_required: true };
  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS));
  expect(screen.getByText("需要重启生效")).toBeInTheDocument();
  expect(screen.getByText("该插件配置或选用状态已变更，需要重启工作台后生效。")).toBeInTheDocument();
  expect(endpoint).toHaveValue("not-a-url");
  expect(configGetCount).toBe(2);

  unselectedConfig = { ...unselectedConfig, values: { endpoint: "https://other-tab.example.invalid" }, restart_required: false };
  await act(async () => vi.advanceTimersByTime(FALLBACK_POLL_MS));
  expect(configGetCount).toBe(3);
  expect(endpoint).toHaveValue("not-a-url");
  expect(screen.queryByText("需要重启生效")).not.toBeInTheDocument();
  expect(screen.queryByText("该插件配置或选用状态已变更，需要重启工作台后生效。")).not.toBeInTheDocument();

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

it("能力选用撤回最后一次变更后，即使总览读取失败也清除顶部重启提示", async () => {
  let sourcesCap: CapabilitySummaryView = {
    capability_id: "sources",
    name: "选股来源",
    api_version: 1,
    selection: "multiple",
    active_selection: ["combo"],
    configured_selection: ["combo"],
    restart_required: false,
    plugin_state: "available",
    service_state: "available",
    checked_at: "2026-12-05T02:10:00Z",
    reason: null,
  };
  let globalRestart = false;
  let failOverview = false;

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/capabilities/sources") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body)) as { plugin_ids: string[] };
        const matchesActive =
          body.plugin_ids.length === sourcesCap.active_selection.length &&
          body.plugin_ids.every((id, index) => id === sourcesCap.active_selection[index]);
        sourcesCap = {
          ...sourcesCap,
          configured_selection: body.plugin_ids,
          restart_required: !matchesActive,
        };
        globalRestart = !matchesActive;
        return new Response(JSON.stringify(sourcesCap));
      }
      if (path.endsWith("/plugins/combo/config")) {
        return new Response(JSON.stringify(makeComboConfig({ restart_required: globalRestart })));
      }
      if (path.endsWith("/plugins")) {
        if (failOverview) {
          return new Response(JSON.stringify({ code: "read_failed", message: "暂时无法读取总览" }), { status: 503 });
        }
        return new Response(
          JSON.stringify({
            plugins: [makeComboPlugin(), makeUnselectedPlugin()],
            capabilities: [sourcesCap],
            restart_required: globalRestart,
            directory_error: null,
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const sourcesSection = within(await screen.findByRole("region", { name: "选股来源能力选用" }));
  fireEvent.click(sourcesSection.getByRole("checkbox", { name: /备用选股插件/ }));
  fireEvent.click(sourcesSection.getByRole("button", { name: "保存选用" }));
  expect(await screen.findByText(/需要重启工作台后才会生效/)).toBeInTheDocument();
  await within(screen.getByRole("region", { name: "选股来源能力选用" })).findByText(
    /全能接入插件.*备用选股插件/,
  );

  const updatedSection = within(screen.getByRole("region", { name: "选股来源能力选用" }));
  failOverview = true;
  fireEvent.click(updatedSection.getByRole("checkbox", { name: /备用选股插件/ }));
  fireEvent.click(updatedSection.getByRole("button", { name: "保存选用" }));

  expect(await screen.findByText("暂时无法读取总览")).toBeInTheDocument();
  expect(screen.queryByText(/需要重启工作台后才会生效/)).not.toBeInTheDocument();
});

it("配置写入结果未知时禁止重发，核对失败可重读，读到不同值会保留草稿", async () => {
  const overview: PluginsOverview = {
    plugins: [makeComboPlugin()],
    capabilities: [],
    restart_required: false,
    directory_error: null,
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
    restart_required: false,
    directory_error: null,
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
    restart_required: false,
    directory_error: null,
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
    restart_required: false,
    plugin_state: "available",
    service_state: "available",
    checked_at: "2026-12-05T02:10:00Z",
    reason: null,
  };
  let globalRestart = false;
  let pluginsGetCount = 0;
  let resolveStalePluginsGet: ((res: Response) => void) | null = null;
  const staleSnapshot: PluginsOverview = {
    plugins: [makeComboPlugin(), makeUnselectedPlugin()],
    capabilities: [{ ...sourcesCap }],
    restart_required: false,
    directory_error: null,
  };

  vi.stubGlobal(
    "fetch",
    vi.fn((input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/capabilities/sources") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body)) as { plugin_ids: string[] };
        sourcesCap = {
          ...sourcesCap,
          configured_selection: body.plugin_ids,
          restart_required: true,
        };
        globalRestart = true;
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
              restart_required: globalRestart,
              directory_error: null,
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
    restart_required: false,
    directory_error: null,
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
          restart_required: true,
        };
        return Promise.resolve(new Response(JSON.stringify(config)));
      }
      if (path.endsWith("/plugins/combo/secrets/api_token") && options?.method === "DELETE") {
        config = { ...config, secrets: { api_token: false }, restart_required: true };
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

it("零字段插件磁盘配置损坏（invalid_config）时展示修复提示并允许保存空配置", async () => {
  const zeroPlugin: PluginView = {
    plugin_id: "zero_plugin",
    name: "零字段插件",
    version: "1.0.0",
    framework_version: 1,
    state: "invalid_config",
    reason: "插件配置无效或不完整，请检查配置后重启",
    dependencies: [],
    configurable: true,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "unavailable", selected: true, reason: "插件配置无效" },
    ],
  };
  let overview: PluginsOverview = {
    plugins: [zeroPlugin],
    capabilities: [],
    restart_required: false,
    directory_error: null,
  };
  let zeroConfig: PluginConfigView = {
    plugin_id: "zero_plugin",
    name: "零字段插件",
    fields: [],
    values: {},
    secrets: {},
    restart_required: false,
  };
  const savedBodies: unknown[] = [];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/zero_plugin/config") && options?.method === "PUT") {
        savedBodies.push(JSON.parse(String(options.body)));
        zeroConfig = { ...zeroConfig, restart_required: true };
        overview = { ...overview, restart_required: true };
        return new Response(JSON.stringify(zeroConfig));
      }
      if (path.endsWith("/plugins/zero_plugin/config")) {
        return new Response(JSON.stringify(zeroConfig));
      }
      if (path.endsWith("/plugins")) {
        return new Response(JSON.stringify(overview));
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const saveButton = await screen.findByRole("button", { name: "保存配置" });
  expect(saveButton).toBeEnabled();
  fireEvent.click(saveButton);

  await waitFor(() => expect(savedBodies).toEqual([{ values: {} }]));
  expect(await screen.findByText(/需要重启工作台后才会生效/)).toBeInTheDocument();
});

it("在插件页验证终端连接并启用插件能力，无需切换页面", async () => {
  let terminalCap: CapabilitySummaryView = {
    capability_id: "terminal",
    name: "终端接入",
    api_version: 8,
    selection: "single",
    active_selection: ["xiadan"],
    configured_selection: ["xiadan"],
    restart_required: false,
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
    restart_required: false,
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
        sourcesCap = { ...sourcesCap, configured_selection: body.plugin_ids, restart_required: true };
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
            restart_required: false,
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({
            plugins: [makeTerminalPlugin(), makeUnselectedPlugin()],
            capabilities: [terminalCap, sourcesCap],
            restart_required: sourcesCap.restart_required,
            directory_error: null,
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

it("支持本地目录安装预览、重复 ID 升级引导、安装后查看版本能力并预保存配置", async () => {
  let installed = false;
  let savedEndpoint = "https://example.invalid";

  const makeInstalledPlugin = (): PluginView => ({
    plugin_id: "local_demo",
    name: "本地演示插件",
    version: "1.2.0",
    framework_version: 2,
    requires_python: ">=3.14",
    state: "unselected",
    reason: "已安装，尚未启用；请按需配置并在能力选用中启用",
    dependencies: ["demo-sdk>=1.0"],
    configurable: true,
    capabilities: [
      { capability_id: "sources", declared_version: 1, state: "unselected", selected: false, reason: null },
    ],
  });

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/plugins/install/local/preview") && options?.method === "POST") {
        if (!installed) {
          return new Response(
            JSON.stringify({
              plugin_id: "local_demo",
              name: "本地演示插件",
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
            }),
          );
        }
        return new Response(
          JSON.stringify({
            plugin_id: "local_demo",
            name: "本地演示插件",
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
          }),
        );
      }
      if (path.endsWith("/plugins/install/local") && options?.method === "POST") {
        installed = true;
        return new Response(JSON.stringify(makeInstalledPlugin()));
      }
      if (path.endsWith("/plugins/local_demo/config") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body)) as { values: { endpoint: string } };
        savedEndpoint = body.values.endpoint;
        return new Response(
          JSON.stringify({
            plugin_id: "local_demo",
            name: "本地演示插件",
            fields: [
              { key: "endpoint", label: "来源地址", kind: "text", description: "服务地址", required: true, choices: [], default: "https://example.invalid" },
            ],
            values: { endpoint: savedEndpoint },
            secrets: {},
            restart_required: false,
          } satisfies PluginConfigView),
        );
      }
      if (path.endsWith("/plugins/local_demo/config")) {
        return new Response(
          JSON.stringify({
            plugin_id: "local_demo",
            name: "本地演示插件",
            fields: [
              { key: "endpoint", label: "来源地址", kind: "text", description: "服务地址", required: true, choices: [], default: "https://example.invalid" },
            ],
            values: { endpoint: savedEndpoint },
            secrets: {},
            restart_required: false,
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
                restart_required: false,
                plugin_state: "unselected",
                service_state: "limited",
                checked_at: null,
                reason: null,
              },
            ],
            restart_required: false,
            directory_error: null,
          } satisfies PluginsOverview),
        );
      }
      return new Response(JSON.stringify([]));
    }),
  );

  renderPluginsPage();

  const dirInput = await screen.findByLabelText("本机源码目录路径");
  fireEvent.change(dirInput, { target: { value: "C:\\src\\local_demo" } });
  fireEvent.click(screen.getByRole("button", { name: "预览检查" }));
  expect(await screen.findByText(/首次安装仅登记并加载声明/)).toBeInTheDocument();
  expect(screen.getByText("Python >=3.14")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "确认安装" }));
  const endpointInput = await screen.findByLabelText(/来源地址/);
  expect(screen.queryByText(/首次安装仅登记并加载声明/)).not.toBeInTheDocument();
  expect(screen.getByText("版本 1.2.0")).toBeInTheDocument();
  expect(screen.getByText("框架 v2")).toBeInTheDocument();
  expect(screen.getByText("Python >=3.14")).toBeInTheDocument();

  fireEvent.change(endpointInput, { target: { value: "https://saved.example.invalid" } });
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  await waitFor(() => expect(savedEndpoint).toBe("https://saved.example.invalid"));

  fireEvent.change(dirInput, { target: { value: "C:\\src_v2\\local_demo" } });
  fireEvent.click(screen.getByRole("button", { name: "预览检查" }));
  expect(await screen.findByText(/请通过同 ID 升级流程更新版本/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "确认安装" })).toBeDisabled();
});

