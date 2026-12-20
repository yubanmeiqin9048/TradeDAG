/**
 * 服务端变更事件合同：命名 change 事件，data 为 JSON 主题数组。
 * 只处理合同声明的主题；其他主题或无法解析的正文一律忽略，避免误刷新。
 */
import { API_BASE } from "./client";

export const CHANGE_TOPICS = ["plans", "orders", "runs", "account", "workflows", "formulas", "watchlists", "status"] as const;

export type ChangeTopic = (typeof CHANGE_TOPICS)[number];

/** SSE 事件流地址，与工作台 HTTP 接口共用 /api/workbench 前缀。 */
export const EVENTS_PATH = `${API_BASE}/events`;

const KNOWN: readonly string[] = CHANGE_TOPICS;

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
  const topics: ChangeTopic[] = [];
  for (const value of parsed) {
    if (typeof value !== "string" || !KNOWN.includes(value)) continue;
    const topic = value as ChangeTopic;
    if (!topics.includes(topic)) topics.push(topic);
  }
  return topics;
}
