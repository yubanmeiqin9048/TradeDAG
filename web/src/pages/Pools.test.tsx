import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";

import type { CombinationConfiguration, PoolDetail } from "../api";
import { listing, pool } from "../test-fixtures";
import { jsonResponse } from "../test-mock";
import { installMemoryStorage } from "../test-storage";
import Pools from "./Pools";

const combinations: CombinationConfiguration[] = [
  {
    combination_id: "alpha",
    source: "auction_long",
    polling_enabled: true,
    polling_start: "09:20",
    polling_end: "09:35",
    polling_interval_seconds: 30,
    selection_plan: "configured",
  },
  {
    combination_id: "beta",
    source: "morning_star",
    polling_enabled: false,
    polling_start: "09:40",
    polling_end: "10:10",
    polling_interval_seconds: 45,
    selection_plan: "configured",
  },
];

function parent(value: CombinationConfiguration[] | null, poolId = "pool-1", name = "半导体早盘"): PoolDetail {
  const detail = structuredClone(pool);
  detail.pool_id = poolId;
  detail.combination_id = null;
  detail.configuration.name = name;
  detail.configuration.combinations = value;
  detail.batch = null;
  detail.screening = null;
  return detail;
}

function combinationDetail(id: string, archived = false): PoolDetail {
  const detail = structuredClone(pool);
  detail.combination_id = id;
  detail.configuration.combinations = combinations;
  if (detail.batch) {
    detail.batch = {
      ...detail.batch,
      batch_id: `batch-${id}`,
      trading_date: id === "alpha" ? "2026-11-18" : "2026-11-17",
    };
  }
  if (detail.screening) {
    detail.screening = {
      ...detail.screening,
      operation_id: `op-${id}`,
      batch_id: `batch-${id}`,
      trading_date: id === "alpha" ? "2026-11-18" : "2026-11-17",
    };
  }
  if (archived) {
    detail.archived = true;
    detail.stale = true;
  }
  return detail;
}

interface OperationBody {
  request_id: string;
  action: string;
  target_id?: string | null;
  combination_id?: string | null;
}

function operationTask(body: OperationBody) {
  return {
    operation_id: `op-${body.target_id ?? "none"}-${body.combination_id ?? "legacy"}`,
    request_id: body.request_id,
    action: "pull_and_screen",
    trigger: "manual",
    configuration_version: 7,
    combination_id: body.combination_id ?? null,
    target_id: body.target_id ?? null,
    status: "completed",
    error_code: null,
    message: "筛选已完成。",
    created_at: "2026-11-18T01:25:12+00:00",
    updated_at: "2026-11-18T01:25:12+00:00",
  };
}

function installRoutes(pools: PoolDetail[], details: Record<string, PoolDetail>) {
  const posts: OperationBody[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = typeof input === "string" ? input : String(input);
    if (path === "/api/operations" && init?.method === "POST") {
      const body = JSON.parse(String(init.body)) as OperationBody;
      posts.push(body);
      return jsonResponse(operationTask(body));
    }
    if (path in details) return jsonResponse(details[path]);
    if (path === "/api/pools") {
      return jsonResponse({ ...listing(pools[0]), pools });
    }
    return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, posts };
}

beforeEach(() => {
  installMemoryStorage();
  window.history.replaceState({}, "", "/pools");
});

it("默认有效组合并从组合详情展示批次，提交对应组合标识", async () => {
  const routes = installRoutes([parent(combinations)], {
    "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
    "/api/pools/pool-1/combinations/beta": combinationDetail("beta"),
  });
  window.history.replaceState({}, "", "/pools?pool=pool-1&combination=beta");
  render(<Pools />);

  const select = await screen.findByLabelText("轮询组合");
  expect(select).toHaveValue("beta");
  expect(await screen.findByText(/批次 2026-11-17/)).toBeInTheDocument();
  expect(routes.fetchMock).toHaveBeenCalledWith("/api/pools/pool-1/combinations/beta", expect.anything());

  fireEvent.click(screen.getByRole("button", { name: "开始本轮筛选" }));
  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(routes.posts[0]).toMatchObject({
    action: "pull_and_screen",
    target_id: "pool-1",
    combination_id: "beta",
  });
});

it("停用自动轮询的组合仍可手动选择并提交", async () => {
  const routes = installRoutes([parent(combinations)], {
    "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
    "/api/pools/pool-1/combinations/beta": combinationDetail("beta"),
  });
  render(<Pools />);

  const select = await screen.findByLabelText("轮询组合");
  expect(select).toHaveValue("alpha");
  fireEvent.change(select, { target: { value: "beta" } });
  await waitFor(() => expect(window.location.search).toContain("combination=beta"));
  await waitFor(() => expect(screen.getByLabelText("轮询组合")).toHaveValue("beta"));

  fireEvent.click(screen.getByRole("button", { name: "开始本轮筛选" }));
  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(routes.posts[0].combination_id).toBe("beta");
});

it("显式空组合不退回单组合且禁用运行", async () => {
  const routes = installRoutes([parent([])], {});
  render(<Pools />);

  expect(await screen.findByText("未配置轮询组合")).toBeInTheDocument();
  expect(screen.queryByLabelText("轮询组合")).not.toBeInTheDocument();
  const run = screen.getByRole("button", { name: "开始本轮筛选" });
  expect(run).toBeDisabled();
  fireEvent.click(run);
  await waitFor(() => expect(routes.posts).toHaveLength(0));
});

it("legacy 空值继续按单组合提交空组合标识", async () => {
  const routes = installRoutes([parent(null)], {});
  render(<Pools />);

  await waitFor(() => expect(screen.queryByLabelText("轮询组合")).not.toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "开始本轮筛选" }));
  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(routes.posts[0]).toMatchObject({ target_id: "pool-1", combination_id: null });
});

it("失效组合退回首个组合，切换股池清除旧组合", async () => {
  const second = parent(null, "pool-2", "第二股池");
  const routes = installRoutes([parent(combinations), second], {
    "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
    "/api/pools/pool-1/combinations/beta": combinationDetail("beta"),
  });
  window.history.replaceState({}, "", "/pools?pool=pool-1&combination=deleted");
  render(<Pools />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("alpha");
  expect(routes.fetchMock).not.toHaveBeenCalledWith("/api/pools/pool-1/combinations/deleted", expect.anything());

  fireEvent.click(screen.getByText("第二股池").closest("button")!);
  await waitFor(() => expect(window.location.search).toBe("?pool=pool-2"));
  await waitFor(() => expect(screen.queryByLabelText("轮询组合")).not.toBeInTheDocument());

  fireEvent.click(screen.getByRole("button", { name: "开始本轮筛选" }));
  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(routes.posts[0]).toMatchObject({ target_id: "pool-2", combination_id: null });
});

it("刷新与运行账目使用所选组合详情", async () => {
  const base = parent(combinations);
  base.last_success = null;
  base.last_attempt = null;
  const detail = combinationDetail("alpha");
  detail.last_success = "2026-11-18T02:30:00+00:00";
  detail.last_attempt = "2026-11-18T02:40:00+00:00";
  const routes = installRoutes([base], {
    "/api/pools/pool-1/combinations/alpha": detail,
  });
  render(<Pools />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("alpha");
  expect(await screen.findByText("2026/11/18 10:30:00")).toBeInTheDocument();
  const ledger = screen.getByText("最近成功").closest("dl")!;
  expect(within(ledger).getByText("2026/11/18 10:30:00")).toBeInTheDocument();

  const detailPath = "/api/pools/pool-1/combinations/alpha";
  const calls = () => routes.fetchMock.mock.calls.filter(([path]) => path === detailPath).length;
  const before = calls();
  fireEvent.click(screen.getByRole("button", { name: "刷新" }));
  await waitFor(() => expect(calls()).toBeGreaterThan(before));
});
