import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";

import type { PoolConfiguration } from "../api";
import { library, listing, pool } from "../test-fixtures";
import { jsonResponse } from "../test-mock";
import Factors from "./Factors";

beforeEach(() => {
  window.history.replaceState({}, "", "/factors");
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = typeof input === "string" ? input : String(input);
    if (path === "/api/factors") return jsonResponse(library());
    if (path === "/api/pools") return jsonResponse(listing());
    if (path === "/api/pools/pool-1" && init?.method === "PUT") return jsonResponse(pool);
    return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
});

it("应用预设时把显式参数写入股池并携带版本", async () => {
  const fetchMock = vi.mocked(fetch);
  render(<Factors />);

  expect(await screen.findByText("标准")).toBeInTheDocument();
  expect(screen.getAllByText("1 处匹配").length).toBeGreaterThan(0);

  fireEvent.click(screen.getByRole("button", { name: "应用" }));
  expect(await screen.findByText("确认写入股池配置")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "确认应用" }));
  await screen.findByText(/已写入股池/);

  const put = fetchMock.mock.calls.find(
    ([path, init]) => path === "/api/pools/pool-1" && (init as RequestInit | undefined)?.method === "PUT",
  );
  expect(put).toBeDefined();
  const request = put![1] as RequestInit;
  expect(request.headers).toMatchObject({ "Content-Type": "application/json", "If-Match": "7" });
  const body = JSON.parse(String(request.body)) as PoolConfiguration;
  expect(body.factors?.[0]).toEqual({
    factor_id: "volume_ratio",
    enabled: true,
    parameters: { period: "5", threshold: "1.8" },
  });

  await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/factors", expect.anything()));
});
