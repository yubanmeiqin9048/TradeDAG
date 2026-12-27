/**
 * 服务端变更事件合同：命名 change 事件，data 为 JSON 主题数组。
 * 只处理后端目录声明的主题；其他主题或无法解析的正文一律忽略，避免误刷新。
 */
import { getChangeTopics } from "@/shared/lib/field-catalog";

import { API_BASE } from "./client";
import type { FieldCatalog } from "./resources";

export type ChangeTopic = FieldCatalog["change_topics"][number];

/** SSE 事件流地址，与工作台 HTTP 接口共用 /api/workbench 前缀。 */
export const EVENTS_PATH = `${API_BASE}/events`;

/**
 * 解析一条 change 事件正文，返回其中的合同主题（去重、保持出现顺序）。
 * 正文不是 JSON 数组、主题未知或元素不是字符串时按无变更处理。
 */
export function parseChangeTopics(data: string): ChangeTopic[] {
  let parsed: unknown;
  try {
    parsed = JSON.parse(data);
  } catch {
    return [];
  }
  if (!Array.isArray(parsed)) return [];
  const known: readonly string[] = getChangeTopics();
  const topics: ChangeTopic[] = [];
  for (const value of parsed) {
    if (typeof value !== "string" || !known.includes(value)) continue;
    const topic = value as ChangeTopic;
    if (!topics.includes(topic)) topics.push(topic);
  }
  return topics;
}
