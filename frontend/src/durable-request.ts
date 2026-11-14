import { useState } from "react";
import { api, ApiError } from "./api";
import { changed } from "./ui-state";

export type SavedRequest = { path: string; payload: Record<string, unknown> & { request_id: string } };
export function savedRequest(key: string): SavedRequest | null {
  try { return JSON.parse(window.localStorage.getItem(key) ?? "null"); } catch { return null; }
}
export function useDurableRequest(key: string) {
  const [pending, setPending] = useState<SavedRequest | null>(() => savedRequest(key));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  async function send(path: string, payload: Record<string, unknown>) {
    if (busy) return;
    const request = pending ?? { path, payload: { ...payload, request_id: crypto.randomUUID() } };
    window.localStorage.setItem(key, JSON.stringify(request)); setPending(request); setBusy(true);
    try {
      const result = await api<{ status: string; message: string }>(request.path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request.payload) });
      window.localStorage.removeItem(key); setPending(null); setMessage(result.message); changed();
      return result;
    } catch (reason) {
      if (reason instanceof ApiError && reason.status < 500) { window.localStorage.removeItem(key); setPending(null); }
      setMessage(`${reason instanceof Error ? reason.message : "操作未完成。"}${reason instanceof ApiError && reason.status < 500 ? " 请修正后重新提交。" : " 请求结果待核实；原证据已保留，请查询原请求。"}`);
    } finally { setBusy(false); }
  }
  return { pending, busy, message, send };
}
