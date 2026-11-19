import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";

import type { CombinationConfiguration, PoolDetail } from "../api";
import { operationKey } from "../combinations";
import { pendingKey } from "../data";
import { listing, overview, pool } from "../test-fixtures";
import { jsonResponse, mockRoutes } from "../test-mock";
import { installMemoryStorage } from "../test-storage";
import Screening from "./Screening";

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
  if (detail.batch) detail.batch = { ...detail.batch, batch_id: `batch-${id}` };
  if (detail.screening) detail.screening = { ...detail.screening, operation_id: `op-${id}`, batch_id: `batch-${id}` };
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

function operationTask(body: OperationBody, status: "completed" | "queued" = "completed") {
  return {
    operation_id: `op-${body.target_id ?? "none"}-${body.combination_id ?? "legacy"}`,
    request_id: body.request_id,
    action: "pull_and_screen",
    trigger: "manual",
    configuration_version: 7,
    combination_id: body.combination_id ?? null,
    target_id: body.target_id ?? null,
    status,
    error_code: null,
    message: status === "queued" ? "等待执行。" : "筛选已完成。",
    created_at: "2026-11-18T01:25:12+00:00",
    updated_at: "2026-11-18T01:25:12+00:00",
  };
}

function completedTask(operationId: string, combinationId: string) {
  return {
    ...operationTask({
      request_id: `${operationId}-request`,
      action: "pull_and_screen",
      target_id: "pool-1",
      combination_id: combinationId,
    }),
    operation_id: operationId,
    screening: combinationDetail(combinationId).screening,
    configuration_snapshot: combinationDetail(combinationId).configuration,
  };
}

function installRoutes(
  pools: PoolDetail[],
  details: Record<string, unknown>,
  operationStatus: "completed" | "queued" = "completed",
) {
  const posts: OperationBody[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = typeof input === "string" ? input : String(input);
    if (path === "/api/operations" && init?.method === "POST") {
      const body = JSON.parse(String(init.body)) as OperationBody;
      posts.push(body);
      return jsonResponse(operationTask(body, operationStatus));
    }
    if (path in details) return jsonResponse(details[path]);
    if (path === "/api/pools") return jsonResponse({ ...listing(pools[0]), pools });
    if (path === "/api/overview") return jsonResponse(overview);
    return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, posts };
}

beforeEach(() => {
  installMemoryStorage();
  window.history.replaceState({}, "", "/screen");
});

it("回放候选并仅按筛选因子计数", async () => {
  mockRoutes({ "/api/pools": listing(), "/api/overview": overview });
  render(<Screening />);

  const stages = await screen.findByLabelText("流程阶段");
  const stage = (label: string) => within(stages).getByText(label).parentElement as HTMLElement;
  expect(within(stage("候选")).getByText("3")).toBeInTheDocument();
  expect(within(stage("因子")).getByText("3")).toBeInTheDocument();
  expect(within(stage("条件")).getByText("1")).toBeInTheDocument();
  expect(within(stage("排序")).getByText("开盘涨幅降序")).toBeInTheDocument();
  expect(within(stage("有序")).getByText("1")).toBeInTheDocument();

  const rowFor = (code: string) => {
    const row = screen
      .getAllByText(code)
      .map((cell) => cell.closest("tr"))
      .find((value): value is HTMLTableRowElement => value !== null);
    expect(row).toBeDefined();
    return row!;
  };

  const passedRow = rowFor("002371");
  expect(within(passedRow).getByText("1/1")).toBeInTheDocument();

  const rejectedRow = rowFor("600584");
  expect(within(rejectedRow).getByText("1/3")).toBeInTheDocument();

  const missingRow = rowFor("688981");
  expect(within(missingRow).getByText(/2\/3/)).toBeInTheDocument();
  expect(within(missingRow).getByText(/缺测 1/)).toBeInTheDocument();
});

it("按组合详情回放并在完成后把组合写回导航", async () => {
  const routes = installRoutes(
    [parent(combinations)],
    {
      "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
      "/api/pools/pool-1/combinations/beta": combinationDetail("beta"),
      "/api/pools/pool-1/combinations/alpha?operation_id=op-pool-1-alpha": combinationDetail("alpha"),
      "/api/operations/op-pool-1-alpha": completedTask("op-pool-1-alpha", "alpha"),
    },
  );
  render(<Screening />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("alpha");
  const stages = await screen.findByLabelText("流程阶段");
  expect(within(stages).getByText("batch-alpha")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "开始本轮筛选" }));
  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(routes.posts[0]).toMatchObject({
    action: "pull_and_screen",
    target_id: "pool-1",
    combination_id: "alpha",
  });
  await waitFor(() => expect(window.location.search).toContain("combination=alpha"));
  expect(window.location.search).toContain("operation=op-pool-1-alpha");
  await waitFor(() =>
    expect(routes.fetchMock).toHaveBeenCalledWith(
      "/api/pools/pool-1/combinations/alpha?operation_id=op-pool-1-alpha",
      expect.anything(),
    ),
  );
});

it("待重请求键按组合隔离，不复用其他组合的 request_id", async () => {
  const alphaKey = pendingKey(operationKey("pool-1", "alpha"));
  const betaKey = pendingKey(operationKey("pool-1", "beta"));
  const unknownKey = "trading-pending-pool-pool-1";
  window.localStorage.setItem(unknownKey, "legacy-request");
  window.localStorage.setItem(alphaKey, "alpha-request");
  window.history.replaceState({}, "", "/screen?pool=pool-1&combination=beta");
  const routes = installRoutes(
    [parent(combinations)],
    {
      "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
      "/api/pools/pool-1/combinations/beta": combinationDetail("beta"),
    },
    "queued",
  );
  render(<Screening />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("beta");
  await screen.findByLabelText("流程阶段");
  fireEvent.click(screen.getByRole("button", { name: "开始本轮筛选" }));
  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(routes.posts[0].combination_id).toBe("beta");
  expect(routes.posts[0].request_id).not.toBe("alpha-request");
  expect(routes.posts[0].request_id).not.toBe("legacy-request");
  expect(window.localStorage.getItem(betaKey)).toBe(routes.posts[0].request_id);
  expect(window.localStorage.getItem(alphaKey)).toBe("alpha-request");
  expect(window.localStorage.getItem(unknownKey)).toBe("legacy-request");
});

it("运行查询不属于当前组合时归位到原组合", async () => {
  window.history.replaceState({}, "", "/screen?pool=pool-1&combination=beta&operation=op-alpha");
  installRoutes([parent(combinations)], {
    "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
    "/api/pools/pool-1/combinations/beta": combinationDetail("beta"),
    "/api/operations/op-alpha": completedTask("op-alpha", "alpha"),
  });
  render(<Screening />);

  await waitFor(() => expect(window.location.search).toContain("combination=alpha"));
  expect(window.location.search).toContain("operation=op-alpha");
  await waitFor(() => expect(screen.getByLabelText("轮询组合")).toHaveValue("alpha"));
});

it("显式运行回放用运行所属批次补齐名称，不读当前批次", async () => {
  const historical = combinationDetail("alpha");
  historical.batch = historical.batch
    ? {
        ...historical.batch,
        candidates: historical.batch.candidates.map((item) =>
          item.stock_code === "002371" ? { ...item, stock_name: "历史名称" } : item,
        ),
      }
    : null;
  window.history.replaceState({}, "", "/screen?pool=pool-1&combination=alpha&operation=op-alpha");
  installRoutes([parent(combinations)], {
    "/api/pools/pool-1/combinations/alpha?operation_id=op-alpha": historical,
    "/api/operations/op-alpha": completedTask("op-alpha", "alpha"),
  });
  render(<Screening />);

  expect((await screen.findAllByText("历史名称")).length).toBeGreaterThan(0);
  expect(await screen.findByText(/批次 batch-alpha/)).toBeInTheDocument();
  expect(screen.queryByText("北方华创")).not.toBeInTheDocument();
});

it("切换股池清除组合与运行参数", async () => {
  const second = parent(null, "pool-2", "第二股池");
  window.history.replaceState({}, "", "/screen?pool=pool-1&combination=alpha&operation=op-alpha");
  installRoutes([parent(combinations), second], {
    "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
    "/api/operations/op-alpha": completedTask("op-alpha", "alpha"),
  });
  render(<Screening />);

  const poolSelect = await screen.findByLabelText("股池");
  fireEvent.change(poolSelect, { target: { value: "pool-2" } });
  await waitFor(() => expect(window.location.search).toBe("?pool=pool-2"));
});

it("显式空组合禁用运行且不渲染选择器", async () => {
  const routes = installRoutes([parent([])], {});
  render(<Screening />);

  expect(await screen.findByText("未配置轮询组合")).toBeInTheDocument();
  expect(screen.queryByLabelText("轮询组合")).not.toBeInTheDocument();
  const runs = screen.getAllByRole("button", { name: "开始本轮筛选" });
  for (const run of runs) expect(run).toBeDisabled();
  for (const run of runs) fireEvent.click(run);
  await waitFor(() => expect(routes.posts).toHaveLength(0));
});

it("归档组合禁用运行", async () => {
  installRoutes([parent(combinations)], {
    "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha", true),
  });
  render(<Screening />);

  expect(await screen.findByText("组合已归档")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "开始本轮筛选" })).toBeDisabled();
});

it("从配置删除 A 保留 B 时，A 的历史深链仍读取原组合归档详情且不回退到 B", async () => {
  const routes = installRoutes([parent([combinations[1]])], {
    "/api/pools/pool-1/combinations/alpha?operation_id=op-alpha": combinationDetail("alpha", true),
    "/api/operations/op-alpha": completedTask("op-alpha", "alpha"),
  });
  window.history.replaceState({}, "", "/screen?pool=pool-1&combination=alpha&operation=op-alpha");
  render(<Screening />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("alpha");
  expect(await screen.findByText("组合已归档")).toBeInTheDocument();
  expect(screen.getByText("alpha · 已移除")).toBeInTheDocument();
  expect(window.location.search).toContain("combination=alpha");
  expect(window.location.search).toContain("operation=op-alpha");
  for (const run of screen.getAllByRole("button", { name: "开始本轮筛选" })) expect(run).toBeDisabled();
  expect(routes.fetchMock).toHaveBeenCalledWith(
    "/api/pools/pool-1/combinations/alpha?operation_id=op-alpha",
    expect.anything(),
  );
  expect(routes.fetchMock).not.toHaveBeenCalledWith(
    "/api/pools/pool-1/combinations/beta",
    expect.anything(),
  );
  expect(routes.posts).toHaveLength(0);
});

it("已移除组合的历史深链保留原组合与归档详情，不换成首个可运行组合", async () => {
  const routes = installRoutes([parent(combinations)], {
    "/api/pools/pool-1/combinations/retired?operation_id=op-retired": combinationDetail("retired", true),
    "/api/operations/op-retired": completedTask("op-retired", "retired"),
  });
  window.history.replaceState({}, "", "/screen?pool=pool-1&combination=retired&operation=op-retired");
  render(<Screening />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("retired");
  expect(await screen.findByText("组合已归档")).toBeInTheDocument();
  expect(window.location.search).toContain("combination=retired");
  expect(window.location.search).toContain("operation=op-retired");
  const runs = screen.getAllByRole("button", { name: "开始本轮筛选" });
  expect(runs.length).toBeGreaterThan(0);
  for (const run of runs) expect(run).toBeDisabled();
  expect(routes.fetchMock).toHaveBeenCalledWith(
    "/api/pools/pool-1/combinations/retired?operation_id=op-retired",
    expect.anything(),
  );
  expect(routes.fetchMock).not.toHaveBeenCalledWith(
    "/api/pools/pool-1/combinations/alpha",
    expect.anything(),
  );
  expect(routes.posts).toHaveLength(0);
});

it("无历史的错误组合深链保留提示且不替换成可运行组合", async () => {
  const routes = installRoutes([parent(combinations)], {});
  window.history.replaceState({}, "", "/screen?pool=pool-1&combination=ghost&operation=missing");
  render(<Screening />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("ghost");
  for (const run of screen.getAllByRole("button", { name: "开始本轮筛选" })) expect(run).toBeDisabled();
  expect(window.location.search).toContain("combination=ghost");
  expect(routes.fetchMock).not.toHaveBeenCalledWith("/api/pools/pool-1/combinations/alpha", expect.anything());
  expect(routes.posts).toHaveLength(0);
});
