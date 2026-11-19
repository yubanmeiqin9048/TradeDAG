import { useMemo } from "react";

import type { CombinationConfiguration, PoolConfiguration, PoolDetail } from "./api";
import { useResource, type Resource } from "./data";
import { queryValue } from "./router";

export type CombinationMode = "legacy" | "none" | "explicit";

export interface CombinationSelection {
  mode: CombinationMode;
  options: CombinationConfiguration[];
  selected: CombinationConfiguration | null;
  /** 仅显式历史深链允许选中已从当前配置移除的组合。 */
  removed: boolean;
}

export interface CombinationDetail {
  detail: PoolDetail | null;
  loading: boolean;
  error: string;
  archived: boolean;
  refresh: Resource<PoolDetail>["refresh"];
}

function removedCombination(combinationId: string): CombinationConfiguration {
  return {
    combination_id: combinationId,
    source: "",
    selection_plan: "configured",
    polling_enabled: false,
    polling_start: "—",
    polling_end: "—",
    polling_interval_seconds: 0,
  };
}

/**
 * null/undefined 保留旧单组合语义；空数组表示显式不启用组合。
 */
export function selectCombination(
  configuration: PoolConfiguration | null | undefined,
  query: string | null,
  options: { allowRemoved?: boolean } = {},
): CombinationSelection {
  const combinations = configuration?.combinations;
  if (combinations == null) return { mode: "legacy", options: [], selected: null, removed: false };
  if (combinations.length === 0) {
    if (options.allowRemoved && query) {
      return { mode: "explicit", options: [], selected: removedCombination(query), removed: true };
    }
    return { mode: "none", options: [], selected: null, removed: false };
  }
  const found = combinations.find((item) => item.combination_id === query);
  if (found) return { mode: "explicit", options: combinations, selected: found, removed: false };
  if (options.allowRemoved && query) {
    return { mode: "explicit", options: combinations, selected: removedCombination(query), removed: true };
  }
  return { mode: "explicit", options: combinations, selected: combinations[0], removed: false };
}

export function useCombinationSelection(
  pool: PoolDetail | null,
  location: string,
  options: { allowRemoved?: boolean } = {},
): CombinationSelection {
  const query = queryValue(location, "combination");
  return useMemo(
    () => selectCombination(pool?.configuration, query, options),
    [pool, query, options.allowRemoved],
  );
}

export function selectedCombinationId(selection: CombinationSelection): string | null {
  return selection.mode === "explicit" ? selection.selected?.combination_id ?? null : null;
}

/**
 * 防重键必须区分组合；JSON 数组编码避免拼接分隔符造成股池与组合互相碰撞。
 */
export function operationKey(poolId: string, combinationId: string | null): string {
  return JSON.stringify([poolId, combinationId]);
}

export function combinationPath(poolId: string, combinationId: string, operationId?: string | null): string {
  const path = `/api/pools/${encodeURIComponent(poolId)}/combinations/${encodeURIComponent(combinationId)}`;
  return operationId ? `${path}?operation_id=${encodeURIComponent(operationId)}` : path;
}

/**
 * 显式组合读取独立详情；旧单组合继续使用父详情，显式空数组不退回父详情冒充组合。
 * 历史回放把 operation_id 交给后端，保证批次与筛选结果来自同一运行快照。
 */
export function useCombinationDetail(
  pool: PoolDetail | null,
  selection: CombinationSelection,
  options: { intervalMs?: number; operationId?: string | null } = {},
): CombinationDetail {
  const path =
    pool && selection.mode === "explicit" && selection.selected
      ? combinationPath(pool.pool_id, selection.selected.combination_id, options.operationId)
      : null;
  const resource = useResource<PoolDetail>(path, { intervalMs: options.intervalMs });
  if (selection.mode === "legacy") {
    return { detail: pool, loading: false, error: "", archived: false, refresh: resource.refresh };
  }
  const selectedId = selection.selected?.combination_id ?? null;
  const data =
    path &&
    resource.data &&
    resource.data.pool_id === pool?.pool_id &&
    resource.data.combination_id === selectedId
      ? resource.data
      : null;
  return {
    detail: data,
    loading: path ? resource.loading || (data === null && !resource.error) : false,
    error: path ? resource.error : "",
    archived: data?.archived ?? false,
    refresh: resource.refresh,
  };
}

export function combinationReady(selection: CombinationSelection, detail: CombinationDetail): boolean {
  if (selection.mode === "none" || selection.removed || !detail.detail || detail.archived) return false;
  return selection.mode === "legacy" || (!detail.loading && !detail.error);
}

export function CombinationSelect({
  selection,
  sources,
  onChange,
}: {
  selection: CombinationSelection;
  sources: { key: string; name: string }[];
  onChange: (combinationId: string) => void;
}) {
  if (selection.mode !== "explicit" || !selection.selected) return null;
  return (
    <label className="field min-w-[180px]">
      <span className="label">轮询组合</span>
      <select
        aria-label="轮询组合"
        className="input"
        onChange={(event) => onChange(event.target.value)}
        value={selection.selected.combination_id}
      >
        {selection.removed && selection.selected ? (
          <option value={selection.selected.combination_id}>
            {selection.selected.combination_id} · 已移除
          </option>
        ) : null}
        {selection.options.map((item) => (
          <option key={item.combination_id} value={item.combination_id}>
            {item.combination_id} · {sources.find((source) => source.key === item.source)?.name ?? item.source}
            {item.polling_enabled ? "" : " · 停用自动轮询"}
          </option>
        ))}
      </select>
    </label>
  );
}
