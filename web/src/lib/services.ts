import type { ServiceName, ServiceStatus } from "../api/types";
import type { Tone } from "../components/ui";
import { formatDateTime } from "./format";

export const SERVICE_ORDER: ServiceName[] = [
  "gushi",
  "eltdx",
  "terminal",
  "calendar",
  "scheduler",
  "reconciliation",
];

export const SERVICE_LABELS: Record<ServiceName, string> = {
  gushi: "来源",
  eltdx: "行情",
  terminal: "终端",
  calendar: "日历",
  scheduler: "调度",
  reconciliation: "核对",
};

export const SERVICE_STATE_LABELS: Record<ServiceStatus["state"], string> = {
  available: "可用",
  limited: "受限",
  failed: "失败",
  unknown: "未知",
  open: "开市",
  closed: "休市",
};

export const SERVICE_TONES: Record<ServiceStatus["state"], Tone> = {
  available: "success",
  limited: "warning",
  failed: "danger",
  unknown: "muted",
  open: "info",
  closed: "neutral",
};

export function serviceTitle(status: ServiceStatus | undefined): string {
  if (!status) return "尚未读取服务状态";
  const parts = [SERVICE_STATE_LABELS[status.state]];
  if (status.checked_at) parts.push(formatDateTime(status.checked_at));
  if (status.reason) parts.push(status.reason);
  return parts.join(" · ");
}
