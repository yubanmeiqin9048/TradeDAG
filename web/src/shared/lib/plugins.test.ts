// @vitest-environment node
import { describe, expect, it } from "vitest";

import type {
  PluginConfigView,
  PluginView,
  ServiceStatus,
} from "@/shared/api/resources";
import {
  buildCapabilitySelectionBody,
  buildPluginConfigUpdate,
  CAPABILITY_PLUGIN_STATE,
  createPluginConfigDraft,
  describeCapabilityService,
  formatSelectionSummary,
  isCapabilitySelectionDirty,
  isPluginConfigDirty,
  PLUGIN_CAPABILITY_STATE,
  PLUGIN_STATE,
  selectablePluginsForCapability,
  selectSingleCapability,
  toggleMultipleCapability,
  hasPluginUpdate,
  PLUGIN_SOURCE_LABEL,
  bytesToBase64,
} from "./plugins";

const ALL_FIELDS_CONFIG: PluginConfigView = {
  plugin_id: "combo",
  name: "组合插件",
  fields: [
    { key: "endpoint", label: "服务地址", kind: "text", description: "HTTPS 地址", required: true, choices: [], default: "https://example.invalid" },
    { key: "binary", label: "程序路径", kind: "path", description: "可执行文件", required: false, choices: [], default: null },
    { key: "timeout", label: "超时秒数", kind: "integer", description: "整数秒", required: true, choices: [], default: 5 },
    { key: "verbose", label: "详细模式", kind: "boolean", description: "开关", required: true, choices: [], default: null },
    { key: "mode", label: "模式", kind: "choice", description: "枚举", required: false, choices: ["fast", "safe"], default: "safe" },
    { key: "token", label: "访问令牌", kind: "secret", description: "敏感凭据", required: true, choices: [], default: null },
  ],
  values: {
    endpoint: "https://source.example.invalid",
    binary: "C:\\tools\\app.exe",
    timeout: 10,
    mode: "fast",
  },
  secrets: {
    token: true,
  },
};

describe("插件配置草稿与提交组装", () => {
  it("初始化草稿补全默认值且不将敏感项回填进输入值", () => {
    const draft = createPluginConfigDraft(ALL_FIELDS_CONFIG);
    expect(draft.values).toEqual({
      endpoint: "https://source.example.invalid",
      binary: "C:\\tools\\app.exe",
      timeout: 10,
      verbose: false,
      mode: "fast",
    });
    expect(draft.secrets).toEqual({ token: "" });
    expect("token" in draft.values).toBe(false);
  });

  it("敏感项留空或未修改时提交体省略该字段，保留原已保存凭据", () => {
    const draft = createPluginConfigDraft(ALL_FIELDS_CONFIG);
    draft.values.timeout = 15;
    draft.values.verbose = true;
    draft.values.mode = "safe";

    const payload = buildPluginConfigUpdate(ALL_FIELDS_CONFIG.fields, draft);
    expect(payload).toEqual({
      values: {
        endpoint: "https://source.example.invalid",
        binary: "C:\\tools\\app.exe",
        timeout: 15,
        verbose: true,
        mode: "safe",
      },
    });
    expect("token" in payload.values).toBe(false);
  });

  it("输入新敏感值时写入提交体并标记配置存在未保存改动", () => {
    const draft = createPluginConfigDraft(ALL_FIELDS_CONFIG);
    expect(isPluginConfigDirty(ALL_FIELDS_CONFIG, draft)).toBe(false);

    const updated = { ...draft, secrets: { ...draft.secrets, token: "new-secret-value" } };
    expect(isPluginConfigDirty(ALL_FIELDS_CONFIG, updated)).toBe(true);
    expect(buildPluginConfigUpdate(ALL_FIELDS_CONFIG.fields, updated).values.token).toBe("new-secret-value");
  });

  it("可选文本字段清空为空串时显式提交空串，敏感项未输入时省略该字段", () => {
    const draft = createPluginConfigDraft(ALL_FIELDS_CONFIG);
    draft.values.binary = "";
    const payload = buildPluginConfigUpdate(ALL_FIELDS_CONFIG.fields, draft);
    expect(payload.values.binary).toBe("");
    expect("token" in payload.values).toBe(false);
  });
});

describe("能力插件选择状态与提交组装", () => {
  it("单选能力替换原选择，且支持显式清空为 null", () => {
    const replaced = selectSingleCapability("xiadan_v2");
    expect(replaced).toEqual(["xiadan_v2"]);
    expect(buildCapabilitySelectionBody("single", replaced)).toEqual({ plugin_id: "xiadan_v2" });

    const cleared = selectSingleCapability(null);
    expect(cleared).toEqual([]);
    expect(buildCapabilitySelectionBody("single", cleared)).toEqual({ plugin_id: null });

    expect(selectSingleCapability("   ")).toEqual([]);
  });

  it("多选能力支持增量勾选、取消勾选、去重与显式清空为空列表", () => {
    let selected: string[] = [];
    selected = toggleMultipleCapability(selected, "niulai", true);
    expect(selected).toEqual(["niulai"]);
    selected = toggleMultipleCapability(selected, "niulai", true);
    expect(selected).toEqual(["niulai"]);
    selected = toggleMultipleCapability(selected, "alt_source", true);
    expect(selected).toEqual(["niulai", "alt_source"]);
    expect(buildCapabilitySelectionBody("multiple", selected)).toEqual({ plugin_ids: ["niulai", "alt_source"] });

    selected = toggleMultipleCapability(selected, "niulai", false);
    expect(selected).toEqual(["alt_source"]);

    selected = toggleMultipleCapability(selected, "alt_source", false);
    expect(selected).toEqual([]);
    expect(buildCapabilitySelectionBody("multiple", selected)).toEqual({ plugin_ids: [] });
  });

  it("准确判定能力选择的未保存改动", () => {
    expect(isCapabilitySelectionDirty(["xiadan"], ["xiadan"], "single")).toBe(false);
    expect(isCapabilitySelectionDirty(["xiadan"], ["other"], "single")).toBe(true);
    expect(isCapabilitySelectionDirty(["xiadan"], [], "single")).toBe(true);
    expect(isCapabilitySelectionDirty([], [], "single")).toBe(false);

    expect(isCapabilitySelectionDirty(["a", "b"], ["a", "b"], "multiple")).toBe(false);
    expect(isCapabilitySelectionDirty(["a", "b"], ["b", "a"], "multiple")).toBe(true);
    expect(isCapabilitySelectionDirty(["a"], [], "multiple")).toBe(true);
  });

  it("仅忽略全空白 ID，保留带前导空格的已选插件", () => {
    const pluginId = " niulai";
    expect(buildCapabilitySelectionBody("single", selectSingleCapability(pluginId))).toEqual({ plugin_id: pluginId });
    const selected = toggleMultipleCapability(["niulai"], pluginId, true);
    expect(buildCapabilitySelectionBody("multiple", [...selected, " ", pluginId])).toEqual({ plugin_ids: ["niulai", pluginId] });
    expect(isCapabilitySelectionDirty(["niulai"], [pluginId], "multiple")).toBe(true);
    expect(toggleMultipleCapability(selected, "niulai", false)).toEqual([pluginId]);
  });

  it("按能力筛出可选插件时排除框架不兼容、加载失败与单项能力不兼容插件", () => {
    const plugins: PluginView[] = [
      {
        plugin_id: "combo",
        name: "全能插件",
        version: "1.0.0",
        framework_version: 2,
        requires_python: ">=3.14",
        state: "available",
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
          { capability_id: "sources", declared_version: 1, state: "available", selected: true, reason: null },
          { capability_id: "market", declared_version: 2, state: "incompatible", selected: false, reason: "能力版本不匹配" },
        ],
      },
      {
        plugin_id: "unselected_src",
        name: "备用选股",
        version: "1.0.0",
        framework_version: 2,
        requires_python: ">=3.14",
        state: "unselected",
        reason: null,
        dependencies: [],
        configurable: true,
        source_kind: "zip",
        editable: false,
        can_rollback: false,
        can_reload: false,
        reload_epoch: 0,
        is_managed: true,
        capabilities: [
          { capability_id: "sources", declared_version: 1, state: "unselected", selected: false, reason: null },
        ],
      },
      {
        plugin_id: "broken",
        name: "损坏插件",
        version: null,
        framework_version: null,
        requires_python: null,
        state: "load_failed",
        reason: "导入失败",
        dependencies: ["requests"],
        configurable: false,
        source_kind: "package",
        editable: false,
        can_rollback: false,
        can_reload: false,
        reload_epoch: 0,
        is_managed: false,
        capabilities: [
          { capability_id: "sources", declared_version: null, state: "unavailable", selected: false, reason: "导入失败" },
        ],
      },
    ];

    expect(selectablePluginsForCapability(plugins, "sources").map((p) => p.plugin_id)).toEqual([
      "combo",
      "unselected_src",
    ]);
    expect(selectablePluginsForCapability(plugins, "market")).toEqual([]);
  });
});

describe("插件与能力状态文案及汇总辅助", () => {
  it("完整映射 10 种插件生命周期状态、5 种单项能力状态与 4 种能力插件汇总状态", () => {
    expect(Object.keys(PLUGIN_STATE).sort()).toEqual([
      "available",
      "close_failed",
      "discovered",
      "incompatible",
      "invalid_config",
      "load_failed",
      "not_found",
      "pending_config",
      "start_failed",
      "unselected",
    ]);
    expect(PLUGIN_STATE.not_found[0]).toBe("未发现");
    expect(PLUGIN_STATE.pending_config[0]).toBe("待配置");
    expect(PLUGIN_STATE.invalid_config[0]).toBe("配置无效");
    expect(PLUGIN_STATE.close_failed[0]).toBe("关闭失败");

    expect(Object.keys(PLUGIN_CAPABILITY_STATE).sort()).toEqual([
      "available",
      "discovered",
      "incompatible",
      "unavailable",
      "unselected",
    ]);
    expect(Object.keys(CAPABILITY_PLUGIN_STATE).sort()).toEqual([
      "available",
      "partial",
      "unavailable",
      "unselected",
    ]);
  });

  it("格式化能力选择摘要时明确区分空选择与已选插件名", () => {
    const names = new Map([
      ["niulai", "Niulai 选股"],
      ["alt", "备用来源"],
    ]);
    expect(formatSelectionSummary([], names)).toBe("未选择");
    expect(formatSelectionSummary(["niulai", "missing_id"], names)).toBe("Niulai 选股、missing_id");
  });

  it("服务状态汇总区分插件启动状态与外部读取可达性", () => {
    const startedButFailed: ServiceStatus = {
      service: "market",
      state: "failed",
      checked_at: "2026-12-05T02:00:00Z",
      reason: "插件已启动，但最近外部读取失败",
      plugin_state: "available",
    };
    const desc = describeCapabilityService(startedButFailed);
    expect(desc.isPluginCapability).toBe(true);
    expect(desc.pluginBadge).toEqual(["插件已启动", "ok"]);
    expect(desc.externalBadge).toEqual(["失败", "fail"]);

    const builtinCalendar: ServiceStatus = {
      service: "calendar",
      state: "open",
      checked_at: "2026-12-05T02:00:00Z",
      reason: null,
      plugin_state: null,
    };
    const calDesc = describeCapabilityService(builtinCalendar);
    expect(calDesc.isPluginCapability).toBe(false);
    expect(calDesc.pluginBadge).toBeNull();
    expect(calDesc.externalBadge).toEqual(["交易日", "ok"]);
  });

  it("识别插件来源文案、Git 可用更新与 Base64 字节编码", () => {
    expect(PLUGIN_SOURCE_LABEL.zip).toBe("ZIP 包");
    expect(PLUGIN_SOURCE_LABEL.git).toBe("Git 仓库");
    expect(PLUGIN_SOURCE_LABEL.editable).toBe("本地源码");
    expect(bytesToBase64(new Uint8Array([80, 75, 3, 4]))).toBe("UEsDBA==");
    const basePlugin: PluginView = {
      plugin_id: "git_demo",
      name: "Git 插件",
      version: "1.0.0",
      framework_version: 2,
      state: "available",
      reason: null,
      dependencies: [],
      configurable: true,
      source_kind: "git",
      editable: false,
      latest_version: "1.2.0",
      can_rollback: false,
      can_reload: false,
      reload_epoch: 0,
      is_managed: true,
      capabilities: [],
    };
    expect(hasPluginUpdate(basePlugin)).toBe(true);
    expect(hasPluginUpdate({ ...basePlugin, latest_version: "1.0.0" })).toBe(false);
    expect(hasPluginUpdate({ ...basePlugin, latest_version: null })).toBe(false);
  });
});
