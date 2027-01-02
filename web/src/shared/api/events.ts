import { getChangeTopics } from "@/shared/lib/field-catalog";

import { API_BASE } from "./client";
import type { FieldCatalog } from "./resources";

export type ChangeTopic = FieldCatalog["change_topics"][number];

export const EVENTS_PATH = `${API_BASE}/events`;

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
