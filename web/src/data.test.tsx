import { act, renderHook, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { useResource } from "./data";
import { jsonResponse } from "./test-mock";

interface Payload {
  name: string;
}

function installDeferredFetch() {
  const pending = new Map<string, { resolve: (response: Response) => void; reject: (reason: Error) => void }>();
  const fetchMock = vi.fn(
    (input: RequestInfo | URL) =>
      new Promise<Response>((resolve, reject) => {
        const path = typeof input === "string" ? input : String(input);
        pending.set(path, { resolve, reject });
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return pending;
}

it("切换路径后丢弃旧请求的成功、错误与加载状态", async () => {
  const pending = installDeferredFetch();
  const { result, rerender } = renderHook(({ path }: { path: string | null }) => useResource<Payload>(path), {
    initialProps: { path: "/api/first" as string | null },
  });

  expect(result.current.loading).toBe(true);
  rerender({ path: "/api/second" });
  await act(async () => pending.get("/api/second")?.resolve(jsonResponse({ name: "second" })));
  await waitFor(() => expect(result.current.data).toEqual({ name: "second" }));
  expect(result.current.loading).toBe(false);

  await act(async () => pending.get("/api/first")?.resolve(jsonResponse({ detail: "旧错误" }, 500)));
  await waitFor(() => expect(result.current.data).toEqual({ name: "second" }));
  expect(result.current.error).toBe("");
  expect(result.current.loading).toBe(false);

  rerender({ path: null });
  await waitFor(() => expect(result.current.data).toBeNull());
  expect(result.current.loading).toBe(false);
});

it("同一路径重叠刷新只采用最后一次请求的结果", async () => {
  const payloads: Payload[] = [{ name: "initial" }, { name: "older" }, { name: "newer" }];
  const resolvers: (() => void)[] = [];
  let index = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(
      () =>
        new Promise<Response>((resolve) => {
          const payload = payloads[index++] ?? { name: "unexpected" };
          resolvers.push(() => resolve(jsonResponse(payload)));
        }),
    ),
  );
  const { result } = renderHook(() => useResource<Payload>("/api/same"));
  await waitFor(() => expect(resolvers).toHaveLength(1));

  let older: Promise<Payload | null> = Promise.resolve(null);
  let newer: Promise<Payload | null> = Promise.resolve(null);
  await act(async () => {
    older = result.current.refresh();
    newer = result.current.refresh();
  });
  expect(resolvers).toHaveLength(3);

  await act(async () => {
    resolvers[2]!();
    await newer;
  });
  await waitFor(() => expect(result.current.data).toEqual({ name: "newer" }));

  await act(async () => {
    resolvers[1]!();
    await older;
  });
  expect(result.current.data).toEqual({ name: "newer" });
  expect(result.current.error).toBe("");
  expect(result.current.loading).toBe(false);
});
