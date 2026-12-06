import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

import type {
  Backup,
  BackupEntry,
  ConnectionView,
  Page,
  Restored,
  ServiceStatus,
  TerminalView,
} from "@/api/workbench";
import { toast } from "@/components/ui/toast";

import { SystemPage } from "./system";

afterEach(() => {
  cleanup();
  toast.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const EMPTY_TERMINAL: TerminalView = {
  configuration: { plugin_id: "xiadan", values: {} },
  plugins: [],
  state: "limited",
  reason: "未找到终端插件",
  checked_at: null,
  restart_required: false,
};

it("只为 gushi 显示凭据设置，eltdx 清空地址可恢复 SDK 默认主机", async () => {
  let eltdxEndpoint = "quotes.example.invalid:7709";
  const saved: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      let data: unknown = [];
      if (path.endsWith("/connections/eltdx") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        saved.push(body);
        eltdxEndpoint = body.endpoint;
        data = { connection_id: "eltdx", endpoint: eltdxEndpoint, credential_configured: false } satisfies ConnectionView;
      } else if (path.endsWith("/connections")) {
        data = [
          { connection_id: "gushi", endpoint: "https://source.example.invalid/", credential_configured: false },
          { connection_id: "eltdx", endpoint: eltdxEndpoint, credential_configured: false },
        ] satisfies ConnectionView[];
      } else if (path.endsWith("/terminal")) {
        data = EMPTY_TERMINAL;
      }
      return new Response(JSON.stringify(data));
    }),
  );

  render(<SystemPage />);
  const marketAddress = await screen.findByRole("textbox", { name: "行情地址" });
  const sourceAddress = screen.getByRole("textbox", { name: "来源地址" });
  const [saveSource, saveMarket] = screen.getAllByRole("button", { name: "保存地址" });
  expect(screen.getAllByLabelText("凭据")).toHaveLength(1);
  expect(screen.getAllByText("凭据未配置")).toHaveLength(1);

  fireEvent.change(sourceAddress, { target: { value: "" } });
  expect(saveSource).toBeDisabled();
  fireEvent.change(marketAddress, { target: { value: "" } });
  expect(saveMarket).toBeEnabled();
  await act(async () => fireEvent.click(saveMarket));
  expect(saved).toEqual([{ endpoint: "" }]);
  expect(screen.getByRole("textbox", { name: "行情地址" })).toHaveValue("");
  expect(screen.getAllByRole("button", { name: "保存地址" })[1]).toBeDisabled();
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

it("gushi 凭据支持显隐切换与只写清空，清除使用非阻塞 ConfirmDialog 且不调用 window.confirm", async () => {
  let configured = false;
  const secrets: string[] = [];
  let cleared = 0;
  const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, options?: RequestInit) => {
      const path = new URL(input, "http://localhost").pathname;
      if (path.endsWith("/connections/gushi/credential") && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        secrets.push(body.secret);
        configured = true;
        return new Response(
          JSON.stringify({
            connection_id: "gushi",
            endpoint: "https://source.example.invalid/",
            credential_configured: configured,
          } satisfies ConnectionView),
        );
      }
      if (path.endsWith("/connections/gushi/credential") && options?.method === "DELETE") {
        cleared += 1;
        configured = false;
        return new Response(
          JSON.stringify({
            connection_id: "gushi",
            endpoint: "https://source.example.invalid/",
            credential_configured: configured,
          } satisfies ConnectionView),
        );
      }
      if (path.endsWith("/connections")) {
        return new Response(
          JSON.stringify([
            {
              connection_id: "gushi",
              endpoint: "https://source.example.invalid/",
              credential_configured: configured,
            },
          ] satisfies ConnectionView[]),
        );
      }
      if (path.endsWith("/terminal")) return new Response(JSON.stringify(EMPTY_TERMINAL));
      return new Response(JSON.stringify([]));
    }),
  );

  render(<SystemPage />);
  const secretInput = (await screen.findByLabelText("凭据")) as HTMLInputElement;
  expect(secretInput.type).toBe("password");

  fireEvent.click(screen.getByRole("button", { name: "显示凭据" }));
  expect(secretInput.type).toBe("text");

  fireEvent.change(secretInput, { target: { value: "token-secret-01" } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));

  await waitFor(() => expect(secrets).toEqual(["token-secret-01"]));
  await screen.findByText("凭据已配置");
  expect(secretInput).toHaveValue("");
  expect(secretInput.type).toBe("password");

  fireEvent.click(screen.getByRole("button", { name: "清除" }));
  expect(confirmSpy).not.toHaveBeenCalled();
  expect(await screen.findByText("清除 gushi 凭据？")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "确认清除" }));
  await waitFor(() => expect(cleared).toBe(1));
  await screen.findByText("凭据未配置");
  expect(confirmSpy).not.toHaveBeenCalled();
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
      reason: healthy ? null : "凭据未配置",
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
