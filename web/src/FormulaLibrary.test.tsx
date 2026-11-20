import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";

import FormulaLibrary from "./FormulaLibrary";
import { jsonResponse } from "./test-mock";

it("编辑公式、声明参数输出并试算，保存后重载保留当前定义", async () => {
  let saved: Record<string, unknown> | undefined;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    if (path.includes("?")) return jsonResponse({ items: saved ? [saved] : [], total: saved ? 1 : 0, updated_at: "2026-11-20T01:00:00Z" });
    if (path.endsWith("/validate")) return jsonResponse({ outputs: body.outputs });
    if (path.endsWith("/trial")) {
      expect(body.definition.source).toBe("结果:N*3;");
      expect(body.parameters).toEqual({ N: 4 });
      return jsonResponse({ output: "结果", kind: "number", value: 12, parameters: { N: 4 } });
    }
    if (path.endsWith("/presets") || path.endsWith("/references")) return jsonResponse([]);
    if (init?.method === "PUT") {
      saved = { formula_id: path.split("/").at(-1), definition: body, archived: false };
      return jsonResponse(saved);
    }
    return jsonResponse(saved);
  }));
  const first = render(<FormulaLibrary />);
  await screen.findByText("尚无公式");
  fireEvent.change(screen.getByLabelText("公式名称"), { target: { value: "常量示例" } });
  fireEvent.change(screen.getByLabelText("公式文本"), { target: { value: "结果:N*3;" } });
  fireEvent.click(screen.getByRole("button", { name: "添加参数" }));
  fireEvent.change(screen.getByLabelText("参数名 1"), { target: { value: "N" } });
  fireEvent.change(screen.getByLabelText("默认值 1"), { target: { value: "2" } });
  fireEvent.change(screen.getByLabelText("最小值 1"), { target: { value: "1" } });
  fireEvent.change(screen.getByLabelText("最大值 1"), { target: { value: "10" } });
  fireEvent.click(screen.getByRole("button", { name: "校验草稿" }));
  await screen.findByText("整份公式校验通过。");
  fireEvent.change(screen.getByLabelText("实际参数 N"), { target: { value: "4" } });
  fireEvent.click(screen.getByRole("button", { name: "试算草稿" }));
  await screen.findByText("数值：12");
  fireEvent.click(screen.getByRole("button", { name: "保存当前定义" }));
  await screen.findByRole("button", { name: "常量示例" });
  first.unmount();
  render(<FormulaLibrary />);
  fireEvent.click(await screen.findByRole("button", { name: "常量示例" }));
  await waitFor(() => expect(screen.getByLabelText("公式文本")).toHaveValue("结果:N*3;"));
  expect(screen.getByLabelText("默认值 1")).toHaveValue(2);
});

it("导入可读文本并展示校验错误的行列，不保存失败内容", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => String(input).endsWith("/validate")
    ? jsonResponse({ detail: "不支持", diagnostic: { line: 2, column: 4, message: "当前常量试算尚不支持函数 MA。" } }, 422)
    : jsonResponse({ items: [], total: 0, updated_at: "2026-11-20T01:00:00Z" })));
  render(<FormulaLibrary />);
  await screen.findByText("尚无公式");
  fireEvent.change(screen.getByLabelText("导入 UTF-8 文本"), { target: { files: [new File(["{导入}\n结果:MA(C,5);"], "formula.txt", { type: "text/plain" })] } });
  await waitFor(() => expect(screen.getByLabelText("公式文本")).toHaveValue("{导入}\n结果:MA(C,5);"));
  fireEvent.click(screen.getByRole("button", { name: "校验草稿" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("第 2 行，第 4 列：当前常量试算尚不支持函数 MA。");
});

it("预设应用复制到实际参数，归档可恢复并保留引用查询", async () => {
  let formula = { formula_id: "formula-1", definition: { name: "预设公式", source: "结果:N;", parameters: [{ name: "N", type: "integer", default: 2, minimum: 1, maximum: 10 }], outputs: [{ name: "结果", kind: "signal" }] }, archived: false };
  let copied = { N: 4 };
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.includes("?")) return jsonResponse({ items: [formula], total: 1, updated_at: "2026-11-20T01:00:00Z" });
    if (path.endsWith("/references")) return jsonResponse([]);
    if (path.endsWith("/presets")) return jsonResponse([{ name: "常用", parameters: copied }]);
    if (path.endsWith("/parameters")) return jsonResponse(copied);
    if (init?.method === "PUT") {
      copied = JSON.parse(String(init.body)).parameters;
      return jsonResponse({ name: "常用", parameters: copied });
    }
    if (init?.method === "PATCH") { formula = { ...formula, ...JSON.parse(String(init.body)) }; return jsonResponse(formula); }
    if (path.endsWith("/trial")) return jsonResponse({ output: "结果", kind: "signal", value: 1, parameters: { N: 1 } });
    return jsonResponse(formula);
  }));
  render(<FormulaLibrary />);
  fireEvent.click(await screen.findByRole("button", { name: "预设公式" }));
  fireEvent.click(await screen.findByRole("button", { name: "应用预设 常用" }));
  await waitFor(() => expect(screen.getByLabelText("实际参数 N")).toHaveValue(4));
  fireEvent.change(screen.getByLabelText("实际参数 N"), { target: { value: "1" } });
  fireEvent.change(screen.getByLabelText("预设名称"), { target: { value: "常用" } });
  fireEvent.click(screen.getByRole("button", { name: "保存预设" }));
  await screen.findByText("预设已保存；已应用的参数副本不受影响。");
  fireEvent.click(screen.getByRole("button", { name: "试算草稿" }));
  await screen.findByText("信号：1");
  fireEvent.click(screen.getByRole("button", { name: "查询引用位置" }));
  await screen.findByText("暂无已保存工作流引用。");
  fireEvent.click(screen.getByRole("button", { name: "归档公式" }));
  await screen.findByRole("button", { name: "恢复公式" });
  fireEvent.click(screen.getByRole("button", { name: "恢复公式" }));
  await screen.findByRole("button", { name: "归档公式" });
});
