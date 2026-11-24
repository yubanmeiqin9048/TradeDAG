import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { components } from "../../api/schema";
import { TerminalPanel } from "./TerminalPanel";

it("按插件字段生成表单并显式连接", async () => {
  const view = {
    configuration: { plugin_id: "demo", values: { venue: "A" } },
    plugins: [{ plugin_id: "demo", name: "测试终端", available: true, reason: null,
      fields: [{ key: "venue", label: "营业部", kind: "text" as const, description: "插件提供的字段", required: true, choices: [] }] }],
    state: "unknown" as const, reason: "请先人工登录", checked_at: null, restart_required: false,
  };
  vi.spyOn(api.admin, "terminal").mockResolvedValue(view);
  const connect = vi.spyOn(api.admin, "connectTerminal").mockResolvedValue({ ...view, state: "available" });
  render(<TerminalPanel />);
  expect(await screen.findByDisplayValue("A")).toBeInTheDocument();
  expect(screen.getByText("营业部")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "连接／重新连接" }));
  expect(await screen.findByText("可用")).toBeInTheDocument();
  expect(connect).toHaveBeenCalledOnce();
});

it("保存未勾选的必填开关并省略已清空的可选值", async () => {
  const view: components["schemas"]["TerminalView"] = {
    configuration: { plugin_id: "demo", values: { count: 3, mode: "A" } },
    plugins: [{ plugin_id: "demo", name: "测试终端", available: true, reason: null, fields: [
      { key: "enabled", label: "开关", kind: "boolean", required: true, description: "", choices: [] },
      { key: "count", label: "次数", kind: "integer", required: false, description: "", choices: [] },
      { key: "mode", label: "模式", kind: "choice", required: false, description: "", choices: ["A"] },
    ] }], state: "unknown", reason: null, checked_at: null, restart_required: false,
  };
  vi.spyOn(api.admin, "terminal").mockResolvedValue(view);
  const save = vi.spyOn(api.admin, "configureTerminal").mockResolvedValue(view);
  render(<TerminalPanel />);
  fireEvent.change(await screen.findByRole("spinbutton", { name: "次数" }), { target: { value: "" } });
  fireEvent.change(screen.getByRole("combobox", { name: "模式" }), { target: { value: "" } });
  fireEvent.click(screen.getByRole("button", { name: "保存配置" }));
  expect(save).toHaveBeenCalledWith({ plugin_id: "demo", values: { enabled: false } });
});
