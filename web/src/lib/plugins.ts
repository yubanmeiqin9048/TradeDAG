/**
 * 通用插件管理纯逻辑：配置草稿与敏感项提交组装、能力选择状态及插件状态文案映射。
 */
import type {
  CapabilitySelectionBody,
  CapabilitySummaryView,
  PluginCapabilityView,
  PluginConfigFieldView,
  PluginConfigUpdate,
  PluginConfigValue,
  PluginConfigView,
  PluginInstallRequest,
  PluginView,
  ServiceStatus,
} from "@/api/resources";
import { SERVICE_STATE, type Tone } from "@/lib/labels";

export interface PluginConfigDraft {
  values: Record<string, PluginConfigValue | undefined>;
  secrets: Record<string, string>;
}

/**
 * 从后端配置视图初始化表单草稿：补全非敏感字段默认值，敏感项输入始终为空串且绝不进入 values。
 */
export function createPluginConfigDraft(view: PluginConfigView): PluginConfigDraft {
  const values: Record<string, PluginConfigValue | undefined> = {};
  const secrets: Record<string, string> = {};
  for (const field of view.fields) {
    if (field.kind === "secret") {
      secrets[field.key] = "";
      continue;
    }
    const current = view.values[field.key];
    if (current !== undefined) {
      values[field.key] = current;
    } else if (field.default !== null && field.default !== undefined) {
      values[field.key] = field.default;
    } else if (field.kind === "boolean" && field.required) {
      values[field.key] = false;
    }
  }
  return { values, secrets };
}

/**
 * 组装保存配置的 PUT 请求体：敏感项留空或未填写时完全省略，保留后端已保存凭据。
 */
export function buildPluginConfigUpdate(
  fields: readonly PluginConfigFieldView[],
  draft: PluginConfigDraft,
): PluginConfigUpdate {
  const values: Record<string, PluginConfigValue> = {};
  for (const field of fields) {
    if (field.kind === "secret") {
      const nextSecret = draft.secrets[field.key] ?? "";
      if (nextSecret !== "") {
        values[field.key] = nextSecret;
      }
      continue;
    }
    const raw = draft.values[field.key];
    if (raw === undefined) continue;
    if (field.kind === "integer") {
      if (typeof raw === "number" && Number.isInteger(raw)) {
        values[field.key] = raw;
      }
    } else if (field.kind === "boolean") {
      if (typeof raw === "boolean") {
        values[field.key] = raw;
      }
    } else if (field.kind === "choice") {
      if (typeof raw === "string" && raw !== "") {
        values[field.key] = raw;
      }
    } else if (typeof raw === "string") {
      values[field.key] = raw;
    }
  }
  return { values };
}

/**
 * 判断表单草稿相对初始视图是否存在未保存修改（含新输入的敏感项）。
 */
export function isPluginConfigDirty(view: PluginConfigView, draft: PluginConfigDraft): boolean {
  const baseline = buildPluginConfigUpdate(view.fields, createPluginConfigDraft(view)).values;
  const current = buildPluginConfigUpdate(view.fields, draft).values;
  const keys = new Set([...Object.keys(baseline), ...Object.keys(current)]);
  for (const key of keys) {
    if (baseline[key] !== current[key]) return true;
  }
  return false;
}

function uniqueIds(ids: readonly string[]): string[] {
  const result: string[] = [];
  const seen = new Set<string>();
  for (const id of ids) {
    if (!id.trim() || seen.has(id)) continue;
    seen.add(id);
    result.push(id);
  }
  return result;
}

/**
 * 单选能力切换选择：传入空值或空白时表示显式清空选择。
 */
export function selectSingleCapability(nextPluginId: string | null): string[] {
  return nextPluginId?.trim() ? [nextPluginId] : [];
}

/**
 * 多选能力增量勾选或取消勾选一个插件，保持原有顺序并去重。
 */
export function toggleMultipleCapability(
  current: readonly string[],
  pluginId: string,
  selected: boolean,
): string[] {
  const clean = uniqueIds(current);
  if (!pluginId.trim()) return clean;
  if (selected) {
    return clean.includes(pluginId) ? clean : [...clean, pluginId];
  }
  return clean.filter((item) => item !== pluginId);
}

/**
 * 按能力选择策略构造 PUT /plugins/capabilities/{capability_id} 提交体。
 */
export function buildCapabilitySelectionBody(
  selection: CapabilitySummaryView["selection"],
  pluginIds: readonly string[],
): CapabilitySelectionBody {
  const clean = uniqueIds(pluginIds);
  if (selection === "single") {
    return { plugin_id: clean[0] ?? null };
  }
  return { plugin_ids: clean };
}

/**
 * 判断能力选择的草稿是否相对已保存配置发生变化。
 */
export function isCapabilitySelectionDirty(
  configuredSelection: readonly string[],
  draftSelection: readonly string[],
  strategy: CapabilitySummaryView["selection"],
): boolean {
  const saved = uniqueIds(configuredSelection);
  const draft = uniqueIds(draftSelection);
  if (strategy === "single") {
    return (saved[0] ?? null) !== (draft[0] ?? null);
  }
  if (saved.length !== draft.length) return true;
  return saved.some((id, index) => id !== draft[index]);
}

/**
 * 筛出可供指定能力选用的兼容插件（已加载通过框架校验且该能力未标为不兼容）。
 */
export function selectablePluginsForCapability(
  plugins: readonly PluginView[],
  capabilityId: string,
): PluginView[] {
  return plugins.filter(
    (plugin) =>
      plugin.configurable &&
      plugin.capabilities.some(
        (cap) => cap.capability_id === capabilityId && cap.state !== "incompatible",
      ),
  );
}

export const PLUGIN_STATE: Record<PluginView["state"], [string, Tone]> = {
  discovered: ["已发现", "mute"],
  incompatible: ["不兼容", "fail"],
  unselected: ["未选用", "mute"],
  load_failed: ["加载失败", "fail"],
  pending_config: ["待配置", "warn"],
  invalid_config: ["配置无效", "warn"],
  start_failed: ["启动失败", "fail"],
  available: ["可用", "ok"],
  close_failed: ["关闭失败", "fail"],
  not_found: ["未发现", "fail"],
};

export const PLUGIN_CAPABILITY_STATE: Record<PluginCapabilityView["state"], [string, Tone]> = {
  discovered: ["已发现", "mute"],
  incompatible: ["不兼容", "fail"],
  unselected: ["未选用", "mute"],
  unavailable: ["不可用", "warn"],
  available: ["可用", "ok"],
};

export const CAPABILITY_PLUGIN_STATE: Record<CapabilitySummaryView["plugin_state"], [string, Tone]> = {
  unselected: ["未选用", "mute"],
  unavailable: ["插件不可用", "fail"],
  partial: ["部分可用", "warn"],
  available: ["插件已启动", "ok"],
};

export const PLUGIN_SOURCE_LABEL: Record<NonNullable<PluginView["source_kind"]>, string> = {
  local: "本地安装",
  zip: "ZIP 包",
  git: "Git 仓库",
  dev_source: "源码直连",
  directory: "目录发现",
  memory: "内存替身",
};

/**
 * 判断插件是否存在 Git 检查到的更高可用版本。
 */
export function hasPluginUpdate(plugin: PluginView): boolean {
  return Boolean(plugin.latest_version && plugin.latest_version !== plugin.version);
}

/**
 * 将二进制字节序列编码为标准 Base64 字符串，供 ZIP 上传接口提交。
 */
export function bytesToBase64(bytes: Uint8Array): string {
  const chunkSize = 0x8000;
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
  }
  return btoa(binary);
}

/**
 * 将能力已选插件标识列表格式化为展示摘要；空列表显式返回“未选择”。
 */
export function formatSelectionSummary(
  selection: readonly string[],
  pluginNames: ReadonlyMap<string, string>,
): string {
  if (selection.length === 0) return "未选择";
  return selection.map((id) => pluginNames.get(id) ?? id).join("、");
}

/**
 * 将能力或内置服务的 ServiceStatus 拆分为“插件启动状态”与“外部可达/运行状态”两层语义；
 * 是否属于插件能力直接以后端是否返回 plugin_state 为准，不硬编码能力名集合。
 */
export function describeCapabilityService(service: ServiceStatus): {
  isPluginCapability: boolean;
  pluginBadge: [string, Tone] | null;
  externalBadge: [string, Tone];
} {
  const isPluginCapability = service.plugin_state != null;
  const pluginBadge = service.plugin_state ? CAPABILITY_PLUGIN_STATE[service.plugin_state] : null;
  const externalBadge = SERVICE_STATE[service.state];
  return { isPluginCapability, pluginBadge, externalBadge };
}

export function buildPluginRequest({
  sourceTab,
  zipFile,
  repoUrl,
  gitRef,
  directory,
}: {
  sourceTab: PluginInstallRequest["source_kind"];
  zipFile: { filename: string; base64: string } | null;
  repoUrl: string;
  gitRef: string;
  directory: string;
}): PluginInstallRequest | null {
  if (sourceTab === "zip") {
    if (!zipFile) return null;
    return { source_kind: "zip", filename: zipFile.filename, content_base64: zipFile.base64 };
  }
  if (sourceTab === "git") {
    const url = repoUrl.trim();
    const ref = gitRef.trim();
    if (!url || !ref) return null;
    return { source_kind: "git", repo_url: url, ref };
  }
  const dir = directory.trim();
  if (!dir) return null;
  return { source_kind: "local", directory: dir };
}
