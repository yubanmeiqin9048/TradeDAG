import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { api, type Definition, type EntryImpact } from "@/api/workbench";
import { FormulasPage } from "./formulas";

afterEach(() => vi.restoreAllMocks());

it("保存共享公式时展示跨工作流的入口预览和本次保存的实际范围", async () => {
  let definition: Definition = {
    formula_id: "price", name: "观察值", text: "值:1;", outputs: [{ name: "值", kind: "number" }],
    parameters: [], archived: false,
  };
  const page = <T,>(items: T[]) => ({ items, total: items.length, refreshed_at: "2026-11-20T10:00:00+08:00" });
  const entries: EntryImpact[] = [
    { workflow_id: "first", workflow_name: "早盘", entry_id: "e", entry_name: "选股", change: "updated" },
    { workflow_id: "second", workflow_name: "盘中", entry_id: "e", entry_name: "检查", change: "updated" },
  ];
  vi.spyOn(api, "formulas").mockImplementation(async () => page([definition]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue(entries);
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "units").mockResolvedValue(page([]));
  const save = vi.spyOn(api, "saveFormula").mockImplementation(async (_key, draft) => {
    definition = draft;
    return { definition, affected_entries: [entries[0]] };
  });
  const confirm = vi.spyOn(window, "confirm");
  render(<FormulasPage />);
  fireEvent.change(await screen.findByRole("textbox", { name: "公式名称" }), { target: { value: "新观察值" } });
  const preview = within(await screen.findByRole("region", { name: "保存影响预览" }));
  expect(preview.getByText("早盘 · 选股")).toBeInTheDocument();
  expect(preview.getByText("盘中 · 检查")).toBeInTheDocument();
  expect(preview.getAllByText(/下一轮生效/)).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "保存公式" }));
  const receipt = within(await screen.findByRole("region", { name: "已保存的入口影响" }));
  expect(receipt.getByText("早盘 · 选股")).toBeInTheDocument();
  expect(receipt.queryByText("盘中 · 检查")).toBeNull();
  expect(receipt.getByText(/已有轮次和计划沿用原修订、公式快照及期限/)).toBeInTheDocument();
  expect(save).toHaveBeenCalledTimes(1);
  expect(confirm).not.toHaveBeenCalled();
});
