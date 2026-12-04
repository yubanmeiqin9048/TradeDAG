import { act, fireEvent, render, screen } from "@testing-library/react";

import type { Backup, BackupEntry, ConnectionView, Page, TerminalView } from "@/api/workbench";

import { SystemPage } from "./system";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("只为 gushi 显示凭据设置，eltdx 清空地址可恢复 SDK 默认主机", async () => {
  let eltdxEndpoint = "quotes.example.invalid:7709";
  const saved: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: string, options?: RequestInit) => {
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
      data = {
        configuration: { plugin_id: "xiadan", values: {} }, plugins: [], state: "limited",
        reason: "未找到终端插件", checked_at: null, restart_required: false,
      } satisfies TerminalView;
    }
    return new Response(JSON.stringify(data));
  }));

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
  vi.stubGlobal("fetch", vi.fn(async (input: string, options?: RequestInit) => {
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
      data = {
        configuration: { plugin_id: "xiadan", values: {} }, plugins: [], state: "limited",
        reason: "未找到终端插件", checked_at: null, restart_required: false,
      } satisfies TerminalView;
    }
    return new Response(JSON.stringify(data), { status });
  }));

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
