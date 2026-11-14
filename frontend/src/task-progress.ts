import { useCallback, useEffect, useState } from "react";
import { api, type TaskProgress } from "./api";
import { changed } from "./ui-state";

export const taskStates: Record<string, string> = { queued: "等待执行", running: "执行中", waiting: "等待当天发布", completed: "已完成", blocked: "已阻止", failed: "执行失败", interrupted: "已中断，待核对" };
export function useTaskProgress(key: string, onRefresh: () => Promise<unknown>, onError: (message: string) => void) {
  const [progress, setProgress] = useState<TaskProgress | null>(null);
  const remember = useCallback((task: TaskProgress) => { window.localStorage.setItem(key, task.operation_id); setProgress(task); }, [key]);
  const query = useCallback(async (operationId: string) => {
    try { const task = await api<TaskProgress>(`/api/operations/${operationId}`); remember(task); await onRefresh(); changed(); return task; }
    catch (reason) { onError(reason instanceof Error ? reason.message : "查询原任务失败，请稍后继续查询。"); }
  }, [remember, onRefresh, onError]);
  useEffect(() => { const id = window.localStorage.getItem(key); if (id) void query(id); }, [key, query]);
  useEffect(() => {
    if (!progress || !["queued", "running"].includes(progress.status)) return;
    const timer = window.setInterval(() => { void query(progress.operation_id); }, 1500);
    return () => window.clearInterval(timer);
  }, [progress, query]);
  return { progress, remember, query };
}
