import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";

import type { CombinationConfiguration, PoolDetail } from "../api";
import { listing, overview, pool } from "../test-fixtures";
import { jsonResponse, mockRoutes } from "../test-mock";
import { installMemoryStorage } from "../test-storage";
import Overview from "./Overview";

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
    if (path === "/api/pools") return jsonResponse({ ...listing(pools[0]), pools });
    if (path === "/api/overview") return jsonResponse(overview);
    return jsonResponse({ detail: `未模拟的请求：${path}` }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, posts };
}

beforeEach(() => {
  installMemoryStorage();
  window.history.replaceState({}, "", "/");
});

it("按批次展示候选、因子汇总与单股指标", async () => {
  mockRoutes({ "/api/pools": listing(), "/api/overview": overview });
  render(<Overview />);

  expect(await screen.findByText("3 只候选，1 只通过，1 只淘汰，1 只待复查。")).toBeInTheDocument();

  const summary = await screen.findByLabelText("报告摘要");
  expect(within(summary).getByText("候选")).toBeInTheDocument();
  expect(within(summary).getByText("3")).toBeInTheDocument();
  expect(within(summary).getAllByText("1")).toHaveLength(3);

  const factors = screen.getByLabelText("逐因子指标单");
  expect(within(factors).getByText("量比")).toBeInTheDocument();
  expect(within(factors).getByText("昨日涨幅")).toBeInTheDocument();
  expect(within(factors).getByText("开盘涨幅")).toBeInTheDocument();
  expect(within(factors).getByText("1/1")).toBeInTheDocument();

  expect(screen.getByText("002371 北方华创")).toBeInTheDocument();
});

it("使用组合详情展示批次与结果，并按所选组合提交", async () => {
  const routes = installRoutes([parent(combinations)], {
    "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
    "/api/pools/pool-1/combinations/beta": combinationDetail("beta"),
  });
  window.history.replaceState({}, "", "/?pool=pool-1&combination=deleted");
  render(<Overview />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("alpha");
  expect(await screen.findByText("3 只候选，1 只通过，1 只淘汰，1 只待复查。")).toBeInTheDocument();
  expect(routes.fetchMock).toHaveBeenCalledWith("/api/pools/pool-1/combinations/alpha", expect.anything());
  expect(routes.fetchMock).not.toHaveBeenCalledWith("/api/pools/pool-1/combinations/deleted", expect.anything());
  expect(screen.getByRole("link", { name: "查看筛选流程" })).toHaveAttribute(
    "href",
    "/screen?pool=pool-1&combination=alpha",
  );

  fireEvent.click(screen.getByRole("button", { name: "开始本轮筛选" }));
  await waitFor(() => expect(routes.posts).toHaveLength(1));
  expect(routes.posts[0]).toMatchObject({
    action: "pull_and_screen",
    target_id: "pool-1",
    combination_id: "alpha",
  });
});

it("切换股池链接不携带原组合参数", async () => {
  const second = parent(null, "pool-2", "第二股池");
  installRoutes([parent(combinations), second], {
    "/api/pools/pool-1/combinations/alpha": combinationDetail("alpha"),
  });
  render(<Overview />);

  const select = await screen.findByLabelText("轮询组合");
  expect(select).toHaveValue("alpha");
  const secondLink = screen.getByRole("link", { name: /第二股池/ });
  expect(secondLink).toHaveAttribute("href", "/?pool=pool-2");
});

it("显式空组合禁用全部运行入口", async () => {
  const routes = installRoutes([parent([])], {});
  render(<Overview />);

  expect(await screen.findByText("未配置轮询组合")).toBeInTheDocument();
  expect(screen.queryByLabelText("轮询组合")).not.toBeInTheDocument();
  const runs = screen.getAllByRole("button", { name: "开始本轮筛选" });
  expect(runs.length).toBeGreaterThan(0);
  for (const run of runs) expect(run).toBeDisabled();
  for (const run of runs) fireEvent.click(run);
  await waitFor(() => expect(routes.posts).toHaveLength(0));
});

it("归档组合显示历史但禁用运行", async () => {
  const archived = combinationDetail("alpha", true);
  const routes = installRoutes([parent(combinations)], {
    "/api/pools/pool-1/combinations/alpha": archived,
  });
  render(<Overview />);

  expect(await screen.findByText("组合已归档")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "开始本轮筛选" })).toBeDisabled();
  expect(within(screen.getByLabelText("报告摘要")).getByText("3")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "开始本轮筛选" }));
  await waitFor(() => expect(routes.posts).toHaveLength(0));
});

it("最近成功与尝试使用所选组合详情时间", async () => {
  const base = parent(combinations);
  base.last_success = null;
  base.last_attempt = null;
  const detail = combinationDetail("alpha");
  detail.last_success = "2026-11-18T02:30:00+00:00";
  detail.last_attempt = "2026-11-18T02:40:00+00:00";
  installRoutes([base], {
    "/api/pools/pool-1/combinations/alpha": detail,
  });
  render(<Overview />);

  expect(await screen.findByLabelText("轮询组合")).toHaveValue("alpha");
  expect(await screen.findByText("2026/11/18 10:30:00")).toBeInTheDocument();
  const ledger = screen.getByText("最近成功").closest("dl")!;
  expect(within(ledger).getByText("2026/11/18 10:30:00")).toBeInTheDocument();
  expect(within(ledger).getByText("2026/11/18 10:40:00")).toBeInTheDocument();
});
