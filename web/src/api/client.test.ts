// @vitest-environment node
import { ApiError, command, get, write } from "./client";
import { api } from "./resources";

function respond(status: number, body: unknown) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(body === undefined ? "" : JSON.stringify(body), { status }),
  );
}

describe("工作台客户端", () => {
  it("交易命令携带调用方给定的命令身份", async () => {
    const fetch = respond(200, { order_id: "o1" });
    await command("POST", "/plans/p1/confirm", "key-1");
    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe("/api/workbench/plans/p1/confirm");
    expect((init?.headers as Record<string, string>)["Idempotency-Key"]).toBe("key-1");
    expect(init?.body).toBeUndefined();
  });

  it("非交易写请求不带命令身份并发送 JSON 正文", async () => {
    const fetch = respond(200, { unit_id: "u1" });
    await write("POST", "/units", { name: "趋势" });
    const init = fetch.mock.calls[0][1];
    const headers = init?.headers as Record<string, string>;
    expect(headers).not.toHaveProperty("Idempotency-Key");
    expect(headers["Content-Type"]).toBe("application/json");
    expect(init?.body).toBe(JSON.stringify({ name: "趋势" }));
  });

  it("查询参数省略空值", async () => {
    const fetch = respond(200, { items: [], total: 0, refreshed_at: "2026-11-24T01:25:42Z" });
    await get("/plans", { status: "pending", unit_id: undefined, offset: 0 });
    expect(fetch.mock.calls[0][0]).toBe("/api/workbench/plans?status=pending&offset=0");
  });

  it("成员追溯请求只传市场、代码和可选的持仓单元，不回传证券名称", async () => {
    const security = { market: "SZ", code: "000001", name: "平安银行" } as const;
    const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json({}));
    await api.memberTrace("run1", security);
    await api.memberTrace("run1", { unit_id: "u1", security });
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      "/api/workbench/runs/run1/member-trace?market=SZ&code=000001",
      "/api/workbench/runs/run1/member-trace?market=SZ&code=000001&unit_id=u1",
    ]);
  });

  it("错误正文按 Problem 抛出并保留定位字段", async () => {
    respond(409, { code: "revision_conflict", message: "当前修订已改变", current_revision_id: "r2" });
    const error = await get("/workflows/w").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(409);
    expect((error as ApiError).problem.current_revision_id).toBe("r2");
  });

  it("非 Problem 的服务端错误不臆造业务原因", async () => {
    respond(502, undefined);
    const error = (await get("/status").catch((e: unknown) => e)) as ApiError;
    expect(error.problem.code).toBe("read_failed");
  });

  it("带请求身份的命令网络中断视为结果未知", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("network"));
    const error = (await command("POST", "/orders/o1/query", "k").catch((e: unknown) => e)) as ApiError;
    expect(error.problem.code).toBe("commit_unknown");
  });

  it("非交易写请求网络中断返回 read_failed，不伪造 commit_unknown", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("network"));
    const error = (await write("PUT", "/plugins/demo/config", { values: {} }).catch((e: unknown) => e)) as ApiError;
    expect(error.problem.code).toBe("read_failed");
    expect(error.problem.message).not.toContain("原身份");
  });
});
