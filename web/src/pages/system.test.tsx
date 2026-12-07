import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import type {
  Backup,
  BackupEntry,
  Page,
  Restored,
  ServiceStatus,
  TerminalRuntimeView,
} from "@/api/resources";
import { toast } from "@/components/ui/toast";

import { SystemPage } from "./system";

afterEach(() => {
  cleanup();
  toast.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const EMPTY_TERMINAL: TerminalRuntimeView = {
  plugin_id: null,
  plugin_name: null,
  plugin_version: null,
  session_ready: false,
  state: "limited",
  reason: "未选择终端插件，请在插件页面选择兼容终端插件并重启",
  checked_at: null,
  restart_required: false,
};

it("不再展示旧连接卡片，保留交易终端运行区并引导前往插件页配置", async () => {
  const requestedPaths: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string) => {
      const path = new URL(input, "http://localhost").pathname;
      requestedPaths.push(path);
      if (path.endsWith("/terminal")) return new Response(JSON.stringify(EMPTY_TERMINAL));
      return new Response(JSON.stringify([]));
    }),
  );

  render(<SystemPage />);
  expect(await screen.findByText("交易终端运行")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /前往插件页配置/ })).toHaveAttribute("href", "#/plugins");
  expect(screen.queryByRole("textbox", { name: "行情地址" })).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "来源地址" })).not.toBeInTheDocument();
  expect(requestedPaths.some((p) => p.includes("/connections"))).toBe(false);
});

it("备份只在进入、创建及手动刷新时读取，校验失败覆盖成功且重新进入不保留结果", async () => {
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
      } else if (path.endsWith("/terminal")) {
        data = EMPTY_TERMINAL;
      }
      return new Response(JSON.stringify(data), { status });
    }),
  );

  const page = render(<SystemPage />);
  await act(async () => {});
  expect(screen.getByText("未校验")).toBeInTheDocument();
  expect(reads).toBe(1);
  await act(async () => vi.advanceTimersByTime(30000));
  expect(reads).toBe(1);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "刷新列表" })));
  expect(reads).toBe(2);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "创建备份" })));
  expect(reads).toBe(3);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "校验" })));
  expect(screen.getByText(/校验通过 ·/)).toHaveTextContent("10:30:30");
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "校验" })));
  expect(screen.getByText(/校验失败 ·/)).toBeInTheDocument();
  expect(screen.queryByText(/校验通过/)).not.toBeInTheDocument();
  page.unmount();
  render(<SystemPage />);
  await act(async () => {});
  expect(screen.getByText("未校验")).toBeInTheDocument();
  expect(reads).toBe(4);
});

it("隔离恢复通过聚焦弹窗执行，失败时不锁定目标目录且不带幂等键", async () => {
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
      if (path.endsWith("/terminal")) return new Response(JSON.stringify(EMPTY_TERMINAL));
      return new Response(JSON.stringify([]));
    }),
  );

  render(<SystemPage />);
  fireEvent.click(await screen.findByRole("button", { name: "隔离恢复" }));
  expect(await screen.findByText("隔离恢复备份")).toBeInTheDocument();
  expect(screen.getByText("请输入本机尚未使用的空目录路径后再执行恢复。")).toBeInTheDocument();

  const submitBtn = screen.getByRole("button", { name: "开始隔离恢复" });
  expect(submitBtn).toBeDisabled();

  const dirInput = screen.getByLabelText("目标空目录");
  fireEvent.change(dirInput, { target: { value: "D:\\恢复\\2026-12-05" } });
  expect(submitBtn).toBeEnabled();

  fireEvent.click(submitBtn);
  expect(await screen.findByText("本机文件操作未完成")).toBeInTheDocument();
  expect(dirInput).toBeEnabled();

  fireEvent.click(screen.getByRole("button", { name: "开始隔离恢复" }));

  await waitFor(() => expect(restoreAttempts).toBe(2));
  expect(restoreKeys).toEqual(["", ""]);
  expect(restoreDirs).toEqual(["D:\\恢复\\2026-12-05", "D:\\恢复\\2026-12-05"]);
  expect(await screen.findByText("D:\\恢复\\2026-12-05")).toBeInTheDocument();
});

it("服务状态卡支持按需关注筛选并与立即检查联动恢复正常视图", async () => {
  let healthy = false;
  const makeStatus = (): ServiceStatus[] => [
    {
      service: "sources",
      state: healthy ? "available" : "limited",
      checked_at: "2026-12-05T02:15:00Z",
      reason: healthy ? null : "未选择选股来源插件",
      plugin_state: healthy ? "available" : "unselected",
    },
    {
      service: "market",
      state: "available",
      checked_at: "2026-12-05T02:15:00Z",
      reason: null,
      plugin_state: "available",
    },
    {
      service: "terminal",
      state: healthy ? "available" : "failed",
      checked_at: "2026-12-05T02:15:00Z",
      reason: healthy ? null : "终端未登录",
      plugin_state: "available",
    },
    { service: "calendar", state: "open", checked_at: "2026-12-05T02:15:00Z", reason: null, plugin_state: null },
    { service: "scheduler", state: "idle", checked_at: null, reason: null, plugin_state: null },
    { service: "reconciliation", state: "available", checked_at: "2026-12-05T02:15:00Z", reason: null, plugin_state: null },
  ];

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/status/refresh") && options?.method === "POST") {
        healthy = true;
        return new Response(JSON.stringify(makeStatus()));
      }
      if (path.endsWith("/status")) {
        return new Response(JSON.stringify(makeStatus()));
      }
      if (path.endsWith("/terminal")) return new Response(JSON.stringify(EMPTY_TERMINAL));
      return new Response(JSON.stringify([]));
    }),
  );

  render(<SystemPage />);
  expect(await screen.findByText("2 项需关注")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("radio", { name: "需关注 2" }));
  expect(screen.getByText("终端未登录")).toBeInTheDocument();
  expect(screen.queryByText("交易日历")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "立即检查" }));
  expect(await screen.findByText("正常")).toBeInTheDocument();
  expect(screen.getByText("交易日历")).toBeInTheDocument();
});
