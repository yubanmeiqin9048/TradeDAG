/**
 * 选股来源节点 `(plugin_id, strategy_id)` 与按插件分组策略目录之间的纯逻辑映射与状态展示。
 */
import type { StrategyGroup } from "@/api/workbench";

export interface SourceRef {
  plugin_id: string;
  strategy_id: string;
}

export type SourceRefStatus =
  | { state: "unset" }
  | {
      state: "available";
      plugin_id: string;
      plugin_name: string;
      strategy_id: string;
      strategy_name: string;
    }
  | {
      state: "plugin_unavailable";
      plugin_id: string;
      plugin_name: string;
      strategy_id: string;
      reason: string | null;
    }
  | {
      state: "plugin_missing";
      plugin_id: string;
      strategy_id: string;
    }
  | {
      state: "strategy_missing";
      plugin_id: string;
      plugin_name: string;
      strategy_id: string;
    };

export interface SourceSelectorOption {
  value: string;
  label: string;
  strategy_id: string;
}

export interface SourceSelectorGroup {
  plugin_id: string;
  plugin_name: string;
  options: SourceSelectorOption[];
}

/**
 * 将 `(plugin_id, strategy_id)` 编码为选择器与成员来源标识共用的复合键。
 * `plugin_id` 为源码目录名，不含 `/`，因此首斜杠切分无歧义。
 */
export function encodeSourceRef(pluginId: string, strategyId: string): string {
  const pid = pluginId.trim();
  const sid = strategyId.trim();
  if (!pid || !sid) return "";
  return `${pid}/${sid}`;
}

/**
 * 解析 `"plugin_id/strategy_id"` 复合键；允许 `strategy_id` 自身包含 `/`。
 */
export function parseSourceRef(raw: string): SourceRef | null {
  const idx = raw.indexOf("/");
  if (idx <= 0 || idx === raw.length - 1) return null;
  const plugin_id = raw.slice(0, idx).trim();
  const strategy_id = raw.slice(idx + 1).trim();
  if (!plugin_id || !strategy_id) return null;
  return { plugin_id, strategy_id };
}

/**
 * 按插件分组策略目录解析来源引用，明确区分可用、插件不可用、插件缺失与策略未提供。
 */
export function resolveSourceRef(ref: SourceRef, groups: StrategyGroup[]): SourceRefStatus {
  const plugin_id = ref.plugin_id.trim();
  const strategy_id = ref.strategy_id.trim();
  if (!plugin_id || !strategy_id) return { state: "unset" };
  const group = groups.find((g) => g.plugin_id === plugin_id);
  if (!group) return { state: "plugin_missing", plugin_id, strategy_id };
  if (!group.available) {
    return {
      state: "plugin_unavailable",
      plugin_id: group.plugin_id,
      plugin_name: group.plugin_name,
      strategy_id,
      reason: group.reason ?? null,
    };
  }
  const strategy = group.strategies.find((s) => s.strategy_id === strategy_id);
  if (!strategy) {
    return {
      state: "strategy_missing",
      plugin_id: group.plugin_id,
      plugin_name: group.plugin_name,
      strategy_id,
    };
  }
  return {
    state: "available",
    plugin_id: group.plugin_id,
    plugin_name: group.plugin_name,
    strategy_id: strategy.strategy_id,
    strategy_name: strategy.name,
  };
}

/**
 * 格式化来源节点或复合引用的展示标签，避免不同插件同名策略混淆。
 */
export function formatSourceRefLabel(ref: SourceRef, groups: StrategyGroup[]): string {
  const resolved = resolveSourceRef(ref, groups);
  switch (resolved.state) {
    case "unset":
      return "未选策略";
    case "available":
      return `${resolved.plugin_name} · ${resolved.strategy_name}`;
    case "plugin_unavailable":
      return `${resolved.plugin_name} · ${resolved.strategy_id}（插件不可用）`;
    case "plugin_missing":
      return `${resolved.plugin_id} · ${resolved.strategy_id}（插件缺失）`;
    case "strategy_missing":
      return `${resolved.plugin_name} · ${resolved.strategy_id}（策略未提供）`;
  }
}

/**
 * 格式化成员 `source_ids` 中的单条来源记录（格式为 `"plugin_id/strategy_id"`）。
 */
export function formatSourceIdLabel(sourceId: string, groups: StrategyGroup[]): string {
  const parsed = parseSourceRef(sourceId);
  if (parsed) return formatSourceRefLabel(parsed, groups);
  const matches = groups.flatMap((g) =>
    g.strategies
      .filter((s) => s.strategy_id === sourceId)
      .map((s) => `${g.plugin_name} · ${s.name}`),
  );
  return matches.length === 1 ? matches[0] : sourceId;
}

/**
 * 提取可供来源节点选择器展示的可用插件策略分组。
 */
export function sourceSelectorGroups(groups: StrategyGroup[]): SourceSelectorGroup[] {
  return groups
    .filter((g) => g.available && g.strategies.length > 0)
    .map((g) => ({
      plugin_id: g.plugin_id,
      plugin_name: g.plugin_name,
      options: g.strategies.map((s) => ({
        value: encodeSourceRef(s.plugin_id, s.strategy_id),
        label: s.name,
        strategy_id: s.strategy_id,
      })),
    }));
}
