import { afterEach, describe, expect, it, vi } from "vitest";
import { api, newKey, ProblemError } from "./client";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

function fetchMock() {
  const mock = vi.fn();
  vi.stubGlobal("fetch", mock);
  return mock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("workbench API client", () => {
  it("读取分页参数且不为 GET 加幂等键", async () => {
    const mock = fetchMock();
    mock.mockResolvedValue(
      json({ items: [], total: 0, refreshed_at: "2026-11-22T00:00:00Z" }),
    );

    await api.formulas.list({ offset: 10, limit: 5 });

    const [path, init] = mock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/workbench/formulas?offset=10&limit=5");
    expect(init.method).toBe("GET");
    const headers = init.headers as Record<string, string>;
    expect(headers.Accept).toBe("application/json");
    expect(headers["Idempotency-Key"]).toBeUndefined();
  });

  it("写入请求带幂等键与 JSON 正文", async () => {
    const mock = fetchMock();
    mock.mockResolvedValue(
      json({
        workflow_id: "w1",
        name: "演示",
        revision_id: "r1",
        paused: true,
        authorized: false,
        archived: false,
        created_at: "2026-11-22T00:00:00Z",
        updated_at: "2026-11-22T00:00:00Z",
      }),
    );

    await api.workflows.create("演示");

    const [path, init] = mock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/workbench/workflows");
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ name: "演示" }));
    const headers = init.headers as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");
    expect(headers["Idempotency-Key"]).toBeTruthy();
  });

  it("保留 Problem 状态与定位字段", async () => {
    const mock = fetchMock();
    mock.mockResolvedValue(
      json(
        {
          code: "revision_conflict",
          message: "修订已变化",
          expected_revision_id: "r1",
          current_revision_id: "r2",
        },
        409,
      ),
    );

    const error = await api.workflows
      .validate("w1", {
        nodes: [],
        edges: [],
        windows: [],
        interval_seconds: null,
        daily_times: [],
        run_seconds: 300,
        result_seconds: 60,
        plan_seconds: 60,
      })
      .catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ProblemError);
    const problem = error as ProblemError;
    expect(problem.status).toBe(409);
    expect(problem.problem.code).toBe("revision_conflict");
    expect(problem.problem.current_revision_id).toBe("r2");
  });

  it("网络不可达转为可读的读取失败", async () => {
    const mock = fetchMock();
    mock.mockRejectedValue(new TypeError("network down"));

    await expect(api.admin.status()).rejects.toMatchObject({
      status: 0,
      problem: { code: "read_failed" },
    });
  });

  it("非 JSON 错误体不泄露实现细节", async () => {
    const mock = fetchMock();
    mock.mockResolvedValue(new Response("bad gateway", { status: 503 }));

    await expect(api.admin.backups()).rejects.toMatchObject({
      status: 503,
      problem: { code: "read_failed", message: "请求未完成（HTTP 503）" },
    });
  });

  it("路径段统一编码", async () => {
    const mock = fetchMock();
    mock.mockResolvedValue(
      json({
        workflow_id: "a b",
        name: "x",
        revision_id: "r",
        paused: true,
        authorized: false,
        archived: false,
        created_at: "2026-11-22T00:00:00Z",
        updated_at: "2026-11-22T00:00:00Z",
      }),
    );

    await api.workflows.get("a b");

    const [path] = mock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/workbench/workflows/a%20b");
  });

  it("幂等键每次生成", () => {
    expect(newKey()).not.toBe(newKey());
  });
});
