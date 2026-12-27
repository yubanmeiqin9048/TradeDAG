/**
 * 工作流快速切换的本地偏好状态：
 * - 置顶常用工作流（pinnedIds）与最近访问顺序（recentIds），持久化至 localStorage；
 * - 提供纯函数排序与左下浮空条槽位切分，供浮空快切条、顶栏切换器与全局 Ctrl+K 面板共用。
 */
import { useSyncExternalStore } from "react";

import type { Workflow } from "@/shared/api/resources";

const PINNED_KEY = "workbench.workflows.pinned";
const RECENT_KEY = "workbench.workflows.recent";
const MAX_RECENT = 20;

export interface WorkflowPrefsSnapshot {
  pinnedIds: string[];
  recentIds: string[];
}

const listeners = new Set<() => void>();

function readIdList(key: string): string[] {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const seen = new Set<string>();
    const out: string[] = [];
    for (const item of parsed) {
      if (typeof item === "string" && item && !seen.has(item)) {
        seen.add(item);
        out.push(item);
      }
    }
    return out;
  } catch {
    return [];
  }
}

function writeIdList(key: string, ids: string[]) {
  try {
    localStorage.setItem(key, JSON.stringify(ids));
  } catch {
    // 忽略存储受限环境
  }
}

let snapshot: WorkflowPrefsSnapshot = {
  pinnedIds: readIdList(PINNED_KEY),
  recentIds: readIdList(RECENT_KEY),
};

function emit(next: WorkflowPrefsSnapshot) {
  snapshot = next;
  for (const fn of listeners) fn();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): WorkflowPrefsSnapshot {
  return snapshot;
}

/** 仅用于测试重置内存与存储状态。 */
export function resetWorkflowPrefsForTest() {
  writeIdList(PINNED_KEY, []);
  writeIdList(RECENT_KEY, []);
  emit({ pinnedIds: [], recentIds: [] });
}

export function togglePinnedWorkflow(workflowId: string) {
  const exists = snapshot.pinnedIds.includes(workflowId);
  const pinnedIds = exists
    ? snapshot.pinnedIds.filter((id) => id !== workflowId)
    : [...snapshot.pinnedIds, workflowId];
  writeIdList(PINNED_KEY, pinnedIds);
  emit({ ...snapshot, pinnedIds });
}

export function recordWorkflowVisit(workflowId: string) {
  if (!workflowId || snapshot.recentIds[0] === workflowId) return;
  const recentIds = [workflowId, ...snapshot.recentIds.filter((id) => id !== workflowId)].slice(0, MAX_RECENT);
  writeIdList(RECENT_KEY, recentIds);
  emit({ ...snapshot, recentIds });
}

export function useWorkflowPrefs() {
  const state = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  return {
    pinnedIds: state.pinnedIds,
    recentIds: state.recentIds,
    isPinned: (workflowId: string) => state.pinnedIds.includes(workflowId),
    togglePin: togglePinnedWorkflow,
    recordVisit: recordWorkflowVisit,
  };
}

/**
 * 工作流统一排序：置顶项（按置顶顺序）> 最近访问项（按访问时间倒序）> 调度中优先 > 原顺序；
 * 已归档工作流始终排在活跃项之后。
 */
export function rankWorkflows(
  list: Workflow[],
  pinnedIds: readonly string[],
  recentIds: readonly string[],
): Workflow[] {
  const pinOrder = new Map(pinnedIds.map((id, idx) => [id, idx]));
  const recentOrder = new Map(recentIds.map((id, idx) => [id, idx]));
  const originalOrder = new Map(list.map((w, idx) => [w.workflow_id, idx]));

  return [...list].sort((a, b) => {
    if (a.archived !== b.archived) return a.archived ? 1 : -1;

    const pinA = pinOrder.get(a.workflow_id);
    const pinB = pinOrder.get(b.workflow_id);
    if (pinA !== undefined || pinB !== undefined) {
      if (pinA === undefined) return 1;
      if (pinB === undefined) return -1;
      return pinA - pinB;
    }

    const recA = recentOrder.get(a.workflow_id);
    const recB = recentOrder.get(b.workflow_id);
    if (recA !== undefined || recB !== undefined) {
      if (recA === undefined) return 1;
      if (recB === undefined) return -1;
      return recA - recB;
    }

    if (a.paused !== b.paused) return a.paused ? 1 : -1;
    return (originalOrder.get(a.workflow_id) ?? 0) - (originalOrder.get(b.workflow_id) ?? 0);
  });
}

/**
 * 为左下浮空快切条分配可见槽位与溢出项：
 * - 优先展示置顶与最近访问的活跃工作流；
 * - 若当前选中项不在前 maxSlots 位内，则替换末尾槽位，确保激活项始终可见。
 */
export function selectDockWorkflows(
  list: Workflow[],
  currentId: string | undefined,
  pinnedIds: readonly string[],
  recentIds: readonly string[],
  maxSlots: number,
): { visible: Workflow[]; overflow: Workflow[] } {
  const ranked = rankWorkflows(list, pinnedIds, recentIds);
  const limit = Math.max(1, maxSlots);
  if (ranked.length <= limit) {
    return { visible: ranked, overflow: [] };
  }

  const visible = ranked.slice(0, limit);
  if (currentId && !visible.some((w) => w.workflow_id === currentId)) {
    const current = ranked.find((w) => w.workflow_id === currentId);
    if (current) {
      visible[visible.length - 1] = current;
    }
  }

  const visibleIds = new Set(visible.map((w) => w.workflow_id));
  const overflow = ranked.filter((w) => !visibleIds.has(w.workflow_id));
  return { visible, overflow };
}
