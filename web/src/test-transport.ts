import { afterEach, vi } from "vitest";
import { verifyExchanges } from "./test-contract";
let exchanges: unknown[] = [];
afterEach(() => {
  const rows = exchanges;
  exchanges = [];
  verifyExchanges(rows);
});
export const at = "2026-11-20T09:30:00+08:00";
export const page = <T>(items: T[], total = items.length) => ({ items, total, refreshed_at: at });
export function transport(
  handle: (method: string, path: string, body: unknown, query: URLSearchParams) => unknown,
) {
  const calls: { method: string; path: string; body: unknown; key: string | null; query: URLSearchParams }[] = [];
  vi.stubGlobal("fetch", async (input: string, init: RequestInit) => {
    const url = new URL(input, "http://localhost");
    if (!url.pathname.startsWith("/api/workbench/")) throw Error(`意外的接口 ${url.pathname}`);
    const path = url.pathname.slice("/api/workbench".length),
      method = init.method!,
      body = init.body ? JSON.parse(String(init.body)) : undefined;
    const key = new Headers(init.headers).get("Idempotency-Key");
    if (method !== "GET" && !key) throw Error("缺少命令身份");
    calls.push({ method, path, body, key, query: url.searchParams });
    const result = await handle(method, path, body, url.searchParams);
    if (result === undefined) throw Error(`未声明的请求 ${method} ${path}`);
    const response = result instanceof Response ? result : Response.json(result);
    exchanges.push({
      method,
      path,
      body,
      query: Object.fromEntries(url.searchParams),
      status: response.status,
      response: await response.clone().json(),
    });
    return response;
  });
  return calls;
}
