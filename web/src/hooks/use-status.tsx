/**
 * 全站共享服务状态查询：避免 Shell、待处理首屏与系统设置页重复请求 /status。
 * 未挂载 StatusProvider 时（如独立单测）自动回退到组件本地的 SSE 驱动读取。
 */
import { createContext, useContext, type ReactNode } from "react";

import { api, type ServiceStatus } from "@/api/workbench";

import { usePoll, type Poll } from "./use-poll";

const STATUS_CHANGES = { topics: ["status", "runs"] } as const;

const StatusContext = createContext<Poll<ServiceStatus[]> | null>(null);

export function StatusProvider({ children }: { children: ReactNode }) {
  const status = usePoll((signal) => api.status(signal), [], STATUS_CHANGES);
  return <StatusContext.Provider value={status}>{children}</StatusContext.Provider>;
}

/** 读取共享服务状态；独立渲染未包裹 StatusProvider 时自动退回本地查询。 */
export function useWorkbenchStatus(): Poll<ServiceStatus[]> {
  const shared = useContext(StatusContext);
  const local = usePoll(
    (signal) => (shared ? Promise.resolve(undefined as unknown as ServiceStatus[]) : api.status(signal)),
    [shared !== null],
    shared ? { polling: false } : STATUS_CHANGES,
  );
  return shared ?? local;
}
