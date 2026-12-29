import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { renderApp, renderWithQuery as render } from "@/test/router";
import type { Backup, BackupEntry, MarketHistoryCacheStatus, Page, Restored } from "@/shared/api/resources";
import { toast } from "@/shared/ui/toast";
import { TooltipProvider } from "@/shared/ui/tooltip";

import { BackupsPanel } from "./backups-panel";

afterEach(() => {
  cleanup();
  toast.clear();
  window.location.hash = "";
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("备份只在进入、创建及手动刷新时读取，校验失败覆盖成功且重新挂载不保留结果", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-03T02:30:00Z"));
  let reads = 0;
  let verifies = 0;
  const backup = { backup_id: "a".repeat(32), store_id: "store", format: "trading.workbench.backup/1" } satisfies Backup;
  const entry = { ...backup, problem: null } satisfies BackupEntry;

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      let data: unknown = [];
      let status = 200;
      if (path.endsWith("/backups")) {
        if (options?.method === "POST") data = backup;
        else {
          reads += 1;
          data = { items: [entry], total: 1, refreshed_at: new Date().toISOString() } satisfies Page<BackupEntry>;
        }
      } else if (path.endsWith("/verify")) {
        verifies += 1;
        status = verifies === 1 ? 200 : 422;
        data = verifies === 1 ? backup : { code: "format_mismatch", message: "备份内容不完整" };
      }
      return new Response(JSON.stringify(data), { status });
    }),
  );

  const panel = render(
    <TooltipProvider>
      <BackupsPanel />
    </TooltipProvider>,
  );
  await act(async () => {});
  expect(screen.getByText("未校验")).toBeInTheDocument();
  expect(reads).toBe(1);

  await act(async () => vi.advanceTimersByTime(30000));
  expect(reads).toBe(1);

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "刷新列表" }));
    vi.advanceTimersByTime(1100);
  });
  expect(reads).toBe(2);

  await act(async () => fireEvent.click(screen.getByRole("button", { name: "创建备份" })));
  expect(reads).toBe(3);

  await act(async () => fireEvent.click(screen.getByRole("button", { name: "校验" })));
  expect(screen.getByText(/校验通过 ·/)).toBeInTheDocument();

  await act(async () => fireEvent.click(screen.getByRole("button", { name: "校验" })));
  expect(screen.getByText(/校验失败 ·/)).toBeInTheDocument();

  panel.unmount();
  render(
    <TooltipProvider>
      <BackupsPanel />
    </TooltipProvider>,
  );
  await act(async () => {});
  expect(screen.getByText("未校验")).toBeInTheDocument();
  expect(reads).toBe(4);
});

it("隔离恢复通过弹窗执行，失败时不带幂等键，且深链直接落到数据备份切页", async () => {
  const backup: BackupEntry = {
    backup_id: "b".repeat(32),
    store_id: "store-99887766",
    format: "trading.workbench.backup/1",
    problem: null,
  };
  const restoreKeys: string[] = [];
  const restoreDirs: string[] = [];
  let restoreAttempts = 0;

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/backups")) {
        return new Response(
          JSON.stringify({
            items: [backup],
            total: 1,
            refreshed_at: "2026-12-05T02:00:00Z",
          } satisfies Page<BackupEntry>),
        );
      }
      if (path.endsWith("/restore") && options?.method === "POST") {
        restoreAttempts += 1;
        const headers = new Headers(options.headers);
        restoreKeys.push(headers.get("Idempotency-Key") ?? "");
        const body = JSON.parse(String(options.body));
        restoreDirs.push(body.directory);
        if (restoreAttempts === 1) {
          return new Response(JSON.stringify({ code: "read_failed", message: "本机文件操作未完成" }), { status: 503 });
        }
        return new Response(
          JSON.stringify({
            backup_id: backup.backup_id,
            store_id: "store-99887766",
            directory: body.directory,
          } satisfies Restored),
        );
      }
      if (path.endsWith("/plugins")) {
        return new Response(
          JSON.stringify({ plugins: [], capabilities: [], directory_error: null }),
        );
      }
      if (path.endsWith("/plans")) {
        return new Response(JSON.stringify({ items: [], total: 0, refreshed_at: "2026-12-05T02:00:00Z" }));
      }
      return new Response(JSON.stringify([]));
    }),
  );

  window.history.replaceState(null, "", "#/plugins/backups");
  renderApp();

  const restore = await screen.findByRole("button", { name: "隔离恢复" }, { timeout: 5000 });
  fireEvent.click(restore);
  expect(await screen.findByText("隔离恢复备份")).toBeInTheDocument();

  const submitBtn = screen.getByRole("button", { name: "开始隔离恢复" });
  expect(submitBtn).toBeDisabled();

  const dirInput = screen.getByLabelText("目标空目录");
  fireEvent.change(dirInput, { target: { value: "D:\\恢复\\2026-12-05" } });
  expect(submitBtn).toBeEnabled();

  fireEvent.click(submitBtn);
  expect(await screen.findByText("本机文件操作未完成")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "开始隔离恢复" }));
  await waitFor(() => expect(restoreAttempts).toBe(2));
  expect(restoreKeys).toEqual(["", ""]);
  expect(restoreDirs).toEqual(["D:\\恢复\\2026-12-05", "D:\\恢复\\2026-12-05"]);
  expect((await screen.findAllByText("D:\\恢复\\2026-12-05")).length).toBeGreaterThanOrEqual(1);
});

it("支持查看与更新工作台统一的运行明细保留天数及永久保留切换", async () => {
  const savedPayloads: Array<{ detail_retention_days: number | null }> = [];
  let currentDays: number | null = 30;

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/backups")) {
        return new Response(
          JSON.stringify({ items: [], total: 0, refreshed_at: "2026-12-05T02:00:00Z" } satisfies Page<BackupEntry>),
        );
      }
      if (path.endsWith("/settings/retention")) {
        if (options?.method === "PUT") {
          const body = JSON.parse(String(options.body)) as { detail_retention_days: number | null };
          savedPayloads.push(body);
          currentDays = body.detail_retention_days;
        }
        return new Response(JSON.stringify({ detail_retention_days: currentDays }));
      }
      return new Response(JSON.stringify([]));
    }),
  );

  render(
    <TooltipProvider>
      <BackupsPanel />
    </TooltipProvider>,
  );

  const daysInput = (await screen.findByLabelText("运行明细保留天数")) as HTMLInputElement;
  await waitFor(() => expect(daysInput.value).toBe("30"));

  fireEvent.change(daysInput, { target: { value: "14" } });
  fireEvent.click(screen.getByRole("button", { name: "保存保留设置" }));
  await waitFor(() => expect(savedPayloads).toEqual([{ detail_retention_days: 14 }]));
  expect(await screen.findByText("保留 14 天")).toBeInTheDocument();

  const permanentCheckbox = screen.getByLabelText("永久保留运行明细");
  fireEvent.click(permanentCheckbox);
  fireEvent.click(screen.getByRole("button", { name: "保存保留设置" }));
  await waitFor(() =>
    expect(savedPayloads).toEqual([{ detail_retention_days: 14 }, { detail_retention_days: null }]),
  );
  expect((await screen.findAllByText("永久保留")).length).toBeGreaterThanOrEqual(2);
});

it("展示历史行情缓存占用与交易日范围，清理前走危险 ConfirmDialog 并携带幂等键清空", async () => {
  const clearKeys: string[] = [];
  let cacheState: MarketHistoryCacheStatus = {
    size_bytes: 13_107_200,
    security_count: 28,
    day_count: 120,
    min_trading_date: "2025-06-02",
    max_trading_date: "2026-05-20",
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/backups")) {
        return new Response(
          JSON.stringify({ items: [], total: 0, refreshed_at: "2026-12-05T02:00:00Z" } satisfies Page<BackupEntry>),
        );
      }
      if (path.endsWith("/settings/retention")) {
        return new Response(JSON.stringify({ detail_retention_days: 30 }));
      }
      if (path.endsWith("/market/history-cache")) {
        if (options?.method === "DELETE") {
          const headers = new Headers(options.headers);
          clearKeys.push(headers.get("Idempotency-Key") ?? "");
          cacheState = {
            size_bytes: 4096,
            security_count: 0,
            day_count: 0,
            min_trading_date: null,
            max_trading_date: null,
          };
        }
        return new Response(JSON.stringify(cacheState));
      }
      return new Response(JSON.stringify([]));
    }),
  );

  render(
    <TooltipProvider>
      <BackupsPanel />
    </TooltipProvider>,
  );

  expect(await screen.findByText("历史行情缓存")).toBeInTheDocument();
  expect(await screen.findByText("12.50 MB")).toBeInTheDocument();
  expect(screen.getByText("28 只")).toBeInTheDocument();
  expect(screen.getByText("120 天")).toBeInTheDocument();
  expect(screen.getByText("2025-06-02 ~ 2026-05-20")).toBeInTheDocument();
  expect(screen.getByText(/日常业务备份.*自动排除/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "清理缓存" }));
  expect(await screen.findByText("清理本地历史行情缓存")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  await waitFor(() => expect(screen.queryByText("清理本地历史行情缓存")).not.toBeInTheDocument());
  expect(clearKeys).toEqual([]);

  fireEvent.click(screen.getByRole("button", { name: "清理缓存" }));
  expect(await screen.findByText("清理本地历史行情缓存")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "确认清理" }));

  await waitFor(() => expect(clearKeys.length).toBe(1));
  expect(clearKeys[0]).not.toBe("");
  expect(await screen.findByText("4.0 KB")).toBeInTheDocument();
  expect(screen.getByText("0 只")).toBeInTheDocument();
  expect(screen.getByText("0 天")).toBeInTheDocument();
  expect(screen.getByText("—")).toBeInTheDocument();
});

it("备份列表支持切换每页条数、页码直跳并在非首页创建备份后回到第 1 页", async () => {
  const user = userEvent.setup();
  const queries: Array<{ offset: string | null; limit: string | null; order: string | null }> = [];
  const total = 35;

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const url = new URL(input, "http://localhost");
      if (url.pathname.endsWith("/backups")) {
        if (options?.method === "POST") {
          return Response.json({
            backup_id: "c".repeat(32),
            store_id: "store-new",
            format: "trading.workbench.backup/1",
          } satisfies Backup);
        }
        const offset = Number(url.searchParams.get("offset") ?? "0");
        const limit = Number(url.searchParams.get("limit") ?? "20");
        queries.push({
          offset: url.searchParams.get("offset"),
          limit: url.searchParams.get("limit"),
          order: url.searchParams.get("order"),
        });
        const count = Math.max(0, Math.min(limit, total - offset));
        return Response.json({
          items: Array.from({ length: count }, (_, idx) => ({
            backup_id: String(offset + idx + 1).padStart(32, "0"),
            store_id: `store-${offset + idx + 1}`,
            format: "trading.workbench.backup/1",
            problem: null,
          })),
          total,
          refreshed_at: "2026-12-05T02:00:00Z",
        } satisfies Page<BackupEntry>);
      }
      if (url.pathname.endsWith("/settings/retention")) {
        return Response.json({ detail_retention_days: 30 });
      }
      return Response.json({ size_bytes: 0, security_count: 0, day_count: 0, min_trading_date: null, max_trading_date: null });
    }),
  );

  render(
    <TooltipProvider>
      <BackupsPanel />
    </TooltipProvider>,
  );

  expect((await screen.findAllByText("BK-0000")).length).toBeGreaterThan(0);
  expect(queries[0]).toEqual({ offset: "0", limit: "20", order: "asc" });

  await user.click(screen.getByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "10 条/页" }));
  await waitFor(() => expect(queries.at(-1)).toEqual({ offset: "0", limit: "10", order: "asc" }));

  const jump = screen.getByLabelText("跳转页码");
  fireEvent.change(jump, { target: { value: "3" } });
  fireEvent.keyDown(jump, { key: "Enter" });
  await waitFor(() => expect(queries.at(-1)).toEqual({ offset: "20", limit: "10", order: "asc" }));

  await user.click(screen.getByRole("button", { name: "当前编号升序，点击切换为编号降序" }));
  await waitFor(() => expect(queries.at(-1)).toEqual({ offset: "0", limit: "10", order: "desc" }));

  await user.click(screen.getByRole("button", { name: "创建备份" }));
  await waitFor(() => expect(queries.at(-1)).toEqual({ offset: "0", limit: "10", order: "desc" }));
});
